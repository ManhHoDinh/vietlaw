# Review: NVIDIA Auto-Ontology

| | |
| --- | --- |
| Repository | https://github.com/NVIDIA/auto-ontology, `main` at commit `086b25e`, read 2026-11-28 via `gh api` |
| Licence | **Apache-2.0** (`LICENSE`; per-file `SPDX-License-Identifier: Apache-2.0`). DCO sign-off for contributions. No datasets or weights bundled |
| Maturity | Created 2026-04-27, last push 2026-11-26; ~16k stars; 14 Alembic migrations; ~190 test files; CI workflows; Helm chart |
| Benchmarks | In a separate repo, `NVIDIA/auto-ontology-eval` (Apache-2.0), not read |

"Verified" means a reviewer read the file. Lines marked **our view** are our inference.

## 1. Headline: it is not a document ontology tool

Auto-Ontology builds a **semantic layer for text-to-SQL agents** from relational database metadata. It has:

- no RDF or OWL;
- no graph database;
- no document, citation or legal handling.

It is still worth studying, for three things:

- how it frames the workflow (Discover / Ground / Validate / Expose / Learn), which the VLO paper adopts;
- how it keeps provenance on extracted facts;
- its conversation-memory graph, which handles "this fact superseded that one" deterministically.

## 2. Problem and motivation (verified, `README.md`)

Agentic analytics fails when the numbers are wrong. To get them right, an agent needs governed context:

- what a business concept means;
- where it lives and how it joins;
- how to compute it;
- whether to trust it.

The tool builds that context automatically from database metadata and serves it to agents. The README claims first place on the BIRD-Interact and BEAVER leaderboards; we did not check this.

## 3. Architecture (verified, `README.md`, `docs/architecture.md`)

| Part | What it is |
| --- | --- |
| Backend | Python 3.12, FastAPI, LangChain (`auto_ontology/server/`), hosting a ReAct text-to-SQL agent (`retrieval/text_to_sql/react/`) |
| Semantic compilation | Separate FastAPI ingestion service (`ingestion_service/`, `semantic/compile.py`) |
| Storage | **PostgreSQL 17 + pgvector only.** Ontology in relational tables, vectors in a `vdb` schema, trigram indexes |
| Sources | 11 SQL connectors, parsed with sqlglot |
| Models | Four roles (reasoning, non-reasoning, embed, rerank), NVIDIA NIM by default, any OpenAI-compatible endpoint |
| Interfaces | Next.js frontend, FastMCP read-only server (`mcp/`), CLI, REST |
| LLM output | Constrained by Pydantic DTOs with `extra="forbid"` |

## 4. Ontology and graph model (verified, `alembic/versions/c778a7d94c20_*.py`, `semantic/models.py`)

- **Nodes** are plain tables: `term`, `column_attribute`, `sql_attribute`, `custom_analysis`, catalog tables, `sql_query`, `tag`, `zone`, `rule`.
- **Edges** are join tables with names like `table__term` and `column__semantic_fk`.
- A `term` has `name`, `description`, `synonyms[]`, `source`, **`name_certified`** and **`description_certified`** (per-field certification), and `imported_id`, which makes import idempotent.
- The ontology is exchanged as YAML (Apache Ossie format), imported in one transaction.
- A **second graph**, for conversation memory (`conversation_node`, `conversation_edge`, `conversations/semantic/`), is the part closest to legal temporality (§7).

**Our view:** this is the same choice as our decision D-005, an ontology kept as relational tables and edge tables in PostgreSQL next to the vectors. A large, active project made it at scale, which supports keeping PostgreSQL rather than adding a graph database.

## 5. Discover / Ground / Validate / Expose / Learn

The five names appear only as README capability headings (and in `skills/nvidia-ontology-query/`). They are **not pipeline stages or code identifiers**.

| Name | README meaning | What the code does |
| --- | --- | --- |
| Discover | Generate ontologies from metadata; connect existing semantic models | Catalog ingest → per-table pass → cross-table pass (`semantic/compile.py`) |
| Ground | Give agents trusted business meaning; reconcile inconsistent definitions | Terms linked to columns and SQL attributes; retrieval surfaces them to the agent |
| Validate | Test a draft with real questions before experts certify it; check generated queries against the catalog | `run_sql` / `submit` reject tables that `retrieve` never surfaced; semantic foreign keys kept only if the join returns rows; answerability check (`retrieval/entity_coverage/`) |
| Expose | Serve context through MCP, CLI and API | FastMCP server, REST, CLI |
| Learn | Fold certified corrections and usage back in | No dedicated module found. Certified edits survive recompiles; the docs say usage ranking "isn't active yet" |

**Our view:** the names make a useful vocabulary for an ontology lifecycle. Our use of them in [ONTOLOGY_DESIGN.md](ONTOLOGY_DESIGN.md) §3 is our own design, not something taken from this code.

## 6. Citation and provenance (verified)

- **SQL answers** (`react/provenance.py`). Each saved analysis shown to the model is graded `retrieved`, `reference` or `executed`, using sqlglot-normalised comparison and a SHA-256 fingerprint. The code says this is a heuristic, "not proof".
- **Conversation graph.**
  - Every node and edge stores `turn_indexes[]` and a verbatim `evidence` quote of at most 200 characters (`extract.py`).
  - `verify.py` re-reads each edge against **only its cited turns** and returns `supported`, `unsupported` or `absent`. `absent` (the claim is not in the cited source) is a misattribution, kept separate from a false claim.
  - By default it reports; it deletes only with `apply=True`.
- **Retrieval-gated generation.** The agent cannot use what retrieval did not surface. This is the same rule as our verifier's "cited provision must be in the evidence ledger".

## 7. Temporal handling (verified, conversation graph only)

The ontology itself has no validity intervals or version history. The conversation-memory graph does handle time:

- Nodes carry `time_anchor` and `occurred_on`.
- Edge roles: `supersedes`, `contradicts`, `precedes`, `refines`, `unrelated`.
- **`supersedes` is derived deterministically:** same subject and `attribute_key` with a different value, ordered by turn, chained (not all-pairs). A conflict within one turn becomes `contradicts`. Proposed or target values are kept out of revision chains.
- Event ordering uses date arithmetic, not an LLM. A code comment reports 0.193 for the LLM approach against 0.788 for the deterministic one.

**Our view:** this matches legal versioning closely.

| Conversation graph | VietLaw |
| --- | --- |
| subject | LegalWork |
| attribute key | provision path, after alignment |
| `supersedes` | a new version closes the old one |
| `contradicts` | two sources disagree about the same fact; we must surface the disagreement, not resolve it silently |
| proposed values kept out of chains | staged versions never take part in as-of resolution until approved, as our `draft` status already does |

## 8. Evaluation

- Unit and golden-snapshot tests in the repo.
- With and without-ontology benchmark runs (BIRD and others) in `NVIDIA/auto-ontology-eval`.

The pattern worth copying is to **measure the ontology's contribution as an ablation**, the same agent with and without it. That is what our ablation A2 does ([../architecture/07_evaluation_plan.md](../architecture/07_evaluation_plan.md)).

## 9. What we can reuse (ideas)

| Idea | Use in VietLaw |
| --- | --- |
| Verbatim evidence + source-unit ids on every extracted edge; verify against only the cited unit; tell `absent` (misattributed) apart from `unsupported` | `evidence_spans` + `GROUNDED_BY`; Validate rule "evidence quote occurs in the cited provision" |
| Report first, delete only on explicit apply | Learn-stage review queues; no automatic deletion |
| Per-field certification that survives recompiles | `status` + `reviewed_by` on relationships, terms and resolutions; re-extraction must not overwrite a reviewed fact |
| Idempotent import keyed by an external id | Already ours: content hashes, unique edge constraint |
| Deterministic `supersedes` / `contradicts` | Version succession and cross-source conflict records |
| Answerability / entity-coverage check before answering | The agent's evidence checklist ([../architecture/05_agent_and_tools.md](../architecture/05_agent_and_tools.md) §4) |
| Ontology + vectors in one PostgreSQL | Supports D-005 |
| Ablation with and without the ontology | Evaluation plan A0–A6 |

## 10. What not to copy

- The generation pipeline (schemas, foreign keys, SQL). It does not transfer to legal text.
- LLM-proposed ontology elements as a default. Our legal structure (Điều / Khoản / Điểm, amendment instructions) can be parsed deterministically. LLM proposals belong only where rules run out, and then as `candidate` facts with their own evaluation set (D-009).
- The NIM model defaults. They are irrelevant to us and come under separate NVIDIA terms.

## 11. Licence implications

Apache-2.0 allows copying and modifying the code, commercially too, provided we keep the copyright and licence notices and mark changes; it includes a patent grant. **We copy no code**, only ideas, which need no attribution, though we credit the project here. If code is ever copied, it must keep its header and be listed in a NOTICE file.
