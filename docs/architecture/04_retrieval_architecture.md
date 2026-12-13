# Retrieval Architecture (v2)

The current pipeline is described in [../RETRIEVAL.md](../RETRIEVAL.md): exact-citation fast path → PG full-text + Qdrant → RRF (k=60) → as-of filter → hydrate. v2 adds ontology stages around it.

**Every new stage sits behind a flag**, so each can be measured as an ablation step ([07_evaluation_plan.md](07_evaluation_plan.md)). Nothing is turned on by default until it wins on the benchmark.

## 1. Pipeline

```mermaid
flowchart TB
  Q[Question + fact_date / as_of] --> QU[1. Query understanding<br/>dates, document numbers, Điều/Khoản refs,<br/>law names, candidate terms]
  QU --> ER[2. Entity resolution<br/>work aliases, issuer-qualified ids,<br/>LegalTerm / LegalConcept lookup]
  QU --> CR[3. Citation resolution<br/>mention → work → version as of date → provision]
  ER --> OF[4. Ontology + temporal filter<br/>allowed versions on date,<br/>work / type / authority constraints]
  CR --> FAST[Exact provisions<br/>fast path]
  OF --> HY[5. Hybrid retrieval<br/>PG FTS ∥ Qdrant with payload filter<br/>→ RRF]
  FAST --> MERGE
  HY --> MERGE[Candidate set]
  MERGE --> GX[6. Graph expansion, budgeted<br/>DEFINES terms in hits · selected REFERENCES ·<br/>IMPLEMENTS decrees · AMENDS of hit provisions · lineage]
  GX --> RR[7. Reranking, optional<br/>cross-encoder over provision text]
  RR --> EP[8. Evidence pack<br/>provision text + version + interval + status +<br/>provenance + why-included]
  EP --> AG[Agent / API]
  AG --> VER[9. Citation and claim verification<br/>existing verifier + claim checks]
```

## 2. Stages

| # | Stage | Exists? | Design | Failure mode to guard against |
| --- | --- | --- | --- | --- |
| 0 | **Embedding adapter** | ✅ `retrieval/embedding.py` | Unchanged. `prompt_name="query"` for queries, `"document"` for chunks, normalised; cache by (hash, model version, prompt) | Prompt omitted → silent mismatch. Keep a single entry point |
| 1 | Query understanding | ◐ citation regex in `retrieval/early.py` / `legal/citations.py` | Deterministic extractor: dates ("ngày 1/7/2018", "năm 2019", "trước khi BLLĐ 2019 có hiệu lực"), document numbers, structural refs, law names, quoted terms. An LLM rewrite is not in v2 | Relative dates. Ask, or abstain, when the fact date is unclear and the answer depends on it |
| 2 | Entity resolution | ◐ `find_work` matches aliases | Ranked candidates with method + confidence: exact number → alias → issuer-qualified → fuzzy name (rapidfuzz ≥ 92, as in VLO) → term dictionary. Ambiguity is returned, not guessed | Two works match: ask, or keep both and let the agent disambiguate |
| 3 | Citation resolution | ✅ resolver | Moves to mention / resolution tables with `version_policy` and `method` ([ONTOLOGY_DESIGN.md](../research/ONTOLOGY_DESIGN.md) §4.8); anaphora rules for "Luật này", "Nghị định nêu trên" | "Latest version" fallback: forbidden. Resolve as of the date |
| 4 | Ontology + temporal filter | ✅ as-of SQL + `early.py` | Allowed set = provisions whose version applies on the date (and own window), plus constraints from stage 2. Pushed to Qdrant as payload filters and to PG as WHERE clauses | Over-filtering when the entity resolution is wrong. Fall back to unfiltered retrieval and mark the result `entity_unconfirmed` |
| 5 | Hybrid retrieval | ✅ | Unchanged baseline | — |
| 6 | Graph expansion | ✗ | Add at most N (default 5) neighbours per query, each tagged with *why* (`defines_term_in_hit`, `cited_by_hit`, `implements_hit`, `amended_by`). Only `validated` / `structural` edges, only provisions applicable on the date | Topic drift and context bloat. Hard budget; neighbours rank below direct hits unless reranked |
| 7 | Reranking | ✗ | Optional cross-encoder (multilingual, permissive licence), top-50 → top-10. Choose only if v2-M1 shows a top-1 gap that hybrid cannot close | Latency on CPU (measure); licence |
| 8 | Evidence pack | ◐ tool results | Uniform structure: provision id, path label, exact text, version interval, status on the date, source URL + hash, inclusion reason, instruction-like-text flags | — |
| 9 | Verification | ✅ verifier (D-010) | Plus claim checks exposed as a tool ([05_agent_and_tools.md](05_agent_and_tools.md)) | Quote verbatim ≠ claim correct. Keep that distinction in grades (D-012) |

## 3. Temporal rules in retrieval

- The filter date is `fact_date` if given, else `as_of`, else today, and the response says which one was used.
- A future-effective provision is **never** returned as applicable. It may come back as `context` with its effective date (this behaviour exists today).
- A historical question gets the version valid on that date. If a transition rule may extend the old law, the evidence pack carries it as a separate item (`applicability_rule`), never silently merged.

## 4. Latency budget (CPU, single query)

Current p95 for hybrid + citations: 438–790 ms. Target with all stages: **p95 < 1.5 s** without a reranker, **< 2.5 s** with one. Each stage's time is recorded in the response and in OTel spans.

## 5. As built in M4, and where it deviates

Implemented in `retrieval/pipeline.py` and its stage modules (see [../RETRIEVAL.md](../RETRIEVAL.md)); measured in [../eval/M4_retrieval_ablation.md](../eval/M4_retrieval_ablation.md).

| Planned (brief / §1) | Built | Why |
| --- | --- | --- |
| Query analysis → entity resolution → temporal scope | Analysis → **temporal scope → entities** | A shared title ("Bộ luật Lao động") is decided by the date, so the date must be known first. |
| Ontology filtering as a stage after retrieval | Filters **pushed into the retrieval runs** (PG `WHERE`, Qdrant payload filter), as extra scoped lists (`soft`) or replacing the unscoped ones (`hard`) | Post-filtering a top-100 list loses candidates that a filtered search would have found. |
| Temporal filter in stage 4 | Same, plus **named-version widening** | A question that names a replaced or not-yet-effective law must still find it; its items are labelled with their status instead of being hidden. |
| One run per date for change questions | **One run over the union** of versions applicable on any date | Per-date runs gave law in force on both dates two votes in RRF (found on dev). |
| Graph expansion: DEFINES, REFERENCES, IMPLEMENTS, AMENDS, lineage | `defines`, `cites`, `cited_by`, `amended_by`, `lineage` | IMPLEMENTS is reached through the decree's citations of the law article (`cited_by`), which is article-level; the work-level edge is used in entity resolution instead. |
| Evidence pack incl. `applicability_rule` items | Not added | `applicability_rules` has no rows yet; `ontology/services.version_as_of` already surfaces them. |
| `entity_unconfirmed` fallback marker | `hard` mode falls back to unscoped runs and records `fallback` in the trace | Same effect, visible in the trace. |
