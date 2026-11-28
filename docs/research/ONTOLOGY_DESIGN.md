# Ontology Design: VietLaw v2

Status: **accepted** (v2 M0, approved 2026-11-28; decisions recorded as D-016…D-018 in [../DECISIONS.md](../DECISIONS.md)). Nothing here has been implemented yet. It extends the existing schema (`src/vietlaw/db/models.py`, described in [../DATA_MODEL.md](../DATA_MODEL.md)) instead of replacing it.

The sources behind it:

- [NVIDIA_AUTO_ONTOLOGY.md](NVIDIA_AUTO_ONTOLOGY.md): the stage vocabulary, evidence on every edge, deterministic `supersedes`.
- [VLO_PAPER_REVIEW.md](VLO_PAPER_REVIEW.md): status tiers, citation resolution cascades, terms as SKOS concepts.
- [VLOnto_REVIEW.md](VLOnto_REVIEW.md): reified change events, ELI alignment, status-vs-text conflict.

## 1. Why the ontology is core, not metadata

In conventional RAG, the vector index is the system and metadata is a filter on it. Legal questions break that model:

- "Which rule applied on 2018-03-01?" is a question about **versions and intervals**, not about similarity.
- "Clause 3, Article 101 of this Code" is a **reference to resolve** (which code, which version, which provision), not a phrase to embed.
- Two near-identical articles from different versions are **different answers**. Vector similarity treats them as duplicates.
- "Is this still in force?" is a **graph question**: replaced, repealed, amended in part.

So the ontology decides *which text may be used*, and retrieval only ranks *within* what the ontology allows. Every answer cites provisions, and those provisions are nodes with versions, intervals and evidence.

**Concept: FRBR layering.** Library science separates a *Work* (the abstract creation), an *Expression* (one realisation of it, e.g. a translation or an edition) and a *Manifestation* (one physical or digital form). ELI, the European Legislation Identifier, applies this to law. Our four layers map onto it:

| VietLaw | Example | FRBR / ELI analogue |
| --- | --- | --- |
| **LegalWork** | "Bộ luật Lao động", across 2012 → 2019 → future amendments (if treated as one work, see §4.1) | Work / `eli:LegalResource` |
| **LegalDocument** | The gazette publication of Law 45/2019/QH14; an amending law; an official consolidated text (văn bản hợp nhất) | Manifestation of an expression / `eli:Format` + source record |
| **LegalVersion** | "Labour Code as in force from 2021-01-01 until the next amendment", built from the original + amendments applied | Expression at a point in time / `eli:LegalExpression` (point-in-time) |
| **LegalProvision** | Điều 113 khoản 2 *of that version* | `eli:LegalResourceSubdivision` |

**Rule:** nothing is ever overwritten. A change creates new rows and closes old intervals.

## 2. Design principles

1. **Ontology in PostgreSQL, vectors in Qdrant.** RDF is an export, not the store (§8; storage comparison in [../architecture/03_storage_comparison.md](../architecture/03_storage_comparison.md)).
2. **Every fact has provenance:** source document, evidence span, extraction method and version, confidence, and a status.
3. **Facts have status tiers.** `candidate`, `validated`, `structural`, `flagged`, `rejected`. Only `validated` and `structural` facts drive answers. Nothing is promoted silently (from the VLO paper).
4. **Deterministic first.** Rules and parsers ground facts. An LLM may *propose* `candidate` facts only where rules run out, and only with its own evaluation set (D-009).
5. **Time is explicit, not inferred.** Each kind of date is a separate field. None is derived from another without recording the evidence.
6. **Report, don't repair.** Validation failures go to review queues, and nothing is deleted automatically.

## 3. The five stages

| Stage | Question it answers | Inputs → outputs | VietLaw today | v2 additions |
| --- | --- | --- | --- | --- |
| **Discover** | What exists, what is new, what changed? | Source listings → `source_observations`, raw files, candidate documents | Monitor, polite fetcher, raw store with hashes, change kinds | Append-only observation log (seen at / fetched at / HTTP status / hash); second source (vbpl.vn) |
| **Ground** | What does this text *mean* in ontology terms? | Raw text → documents, works, versions, provisions, relationships, citations, terms, evidence spans | Parser, metadata, effective dates, amendment instructions → consolidation, citation resolver | Evidence spans; citation mention / resolution split with resolution method; term + definition extraction; issuer-qualified identity; persisted provision lineage |
| **Validate** | Is the graph consistent and is each fact supported? | Graph + evidence → validation report, status changes, review queue | Update gates (consistency, smoke, citation, temporal, regression), `needs_review` | Named integrity rules (§7) run after every ingestion and before release; evidence check "quote occurs in the cited unit"; status tiers |
| **Expose** | How do agents and people use it? | Graph → tools, API, UI, RDF export | 13 agent tools, REST, UI | 5 new tools; JSON-LD / Turtle export aligned to ELI, with optional SHACL check |
| **Learn** | What should improve, and in what order? | Failures, abstentions, review outcomes, eval misses → prioritised queues, new rules, new gold items | Eval reports, verifier issues in run traces | Review queues ranked by payoff (e.g. "certifying this alias resolves N citations"); misses become benchmark items. **Never** automatic retraining or automatic fact promotion |

## 4. Entities

The "Today" column names the existing table. **New** means a new table; **Δ** means columns added to an existing table.

### 4.1 LegalWork (`legal_works`, Δ)

The canonical instrument across its lifecycle.

- Identity:
  - Central documents: (type, number root).
  - **Local documents: (issuer, type, number root).** Without the issuer, `01/2024/QĐ-UBND` collides across 72 provinces (VLO §3).
- Δ: `identity_key` (the normalised key), `identity_method`.
- **Open decision O-1.** Is a replacing law a new work (Labour Code 2019 *replaces* Labour Code 2012), or a new version of the same work?
  - Recommendation: **a new work linked by REPLACES**, which is what the system does today. A replacement has a new number, a new structure, and transition rules.
  - Amendments (the work stays, its text changes) create new **versions**.

### 4.2 LegalDocument (`legal_documents`, unchanged)

One concrete source record: an original, an amending law, a consolidated text, or a translation.

- It keeps the publication facts (number, title, dates, issuer) and the raw provenance (source URL, raw hash, raw URI, observed at).
- `document_role` already distinguishes original / amendment / consolidated / replacement.

### 4.3 LegalVersion (`legal_versions`, Δ)

The content state of a work over `[valid_from, valid_to)`. It is built from documents listed in `legal_version_documents`.

- Δ:
  - `recorded_at`: when we created it (transaction time).
  - `superseded_record_id`: if a corrected rebuild replaces this row as a *record*, as opposed to legal succession.
  - `build_method`, e.g. `consolidate:v3` or `official_consolidation`.
- It is never updated in place, except to close `valid_to` or change `status`. Both are logged in `audit_log`.

### 4.4 LegalProvision (`legal_provisions`, unchanged) + ProvisionLineage (**new**)

The provision stays version-scoped (`version_id#path`). What is new is a **persisted lineage**:

```
provision_lineage(old_provision_id, new_provision_id, kind, similarity, method, status, evidence_span_id)
kind ∈ {unchanged, amended, renumbered, split, merged, inserted, removed}
```

Why: `legal/alignment.py` already pairs provisions (30/30 on the alignment gold set), but it recomputes the pairing every time and keeps nothing. Stored lineage makes these one indexed query each:

- "history of this provision";
- compare old vs. new;
- impact analysis.

It also survives renumbering: in the Labour Code 2012 → 2019, the same number usually means different text.

### 4.5 LegalSource (`legal_sources`) and SourceObservation (**new**)

A source keeps its trust level and allowlist. A new **append-only** table records each time a source was looked at:

```
source_observations(id, source_id, url, observed_at, fetched_at, http_status, raw_hash, listing_payload, monitor_run_id)
```

It separates the times the brief lists: **observation time** (`observed_at`, when the listing showed it) vs. **retrieval time** (`fetched_at`, when the bytes came). **Ingestion time** is the document's `created_at`.

### 4.6 IssuingAuthority (`legal_authorities`, Δ)

- Δ: `authority_level` (central / provincial / district) and `parent_authority_id`.
- Validate rules need these: "a repeal by a lower-ranked authority is rejected" (VLO §3).

### 4.7 CitationMention (**new**, split from `citations`)

A string in a provision's text that refers to law.

```
citation_mentions(id, from_provision_id, char_start, char_end, raw_text, parser_version, context_kind)
context_kind ∈ {explicit_number, law_name, anaphora ("Luật này", "Nghị định nêu trên"), relative ("khoản 2 Điều này")}
```

### 4.8 ResolvedCitation (**new**, split from `citations`)

What a mention resolves to. There can be several candidate rows per mention, ranked, with at most one `selected`.

```
citation_resolutions(id, mention_id, target_entity_type, target_entity_id, target_path,
                     version_policy, resolved_as_of, method, confidence, status, rank, selected)
version_policy ∈ {static, dynamic}
method ∈ {exact_number, prefix, fuzzy_name, anaphora, adjacent_number, sole_reference, relative_path, manual}
```

**Concept: static vs. dynamic references.**

- A citation *inside a law* normally means the cited law **as in force when the citing provision applies**. So it is resolved against the date in question, not "latest". That is the dynamic reading.
- Some references are explicitly frozen to one version ("theo Luật X số 10/2012/QH13"). That is the static reading: the number pins the version.
- Recording `version_policy` lets the resolver answer correctly for any as-of date. The VLO paper's cascade (explicit number → explicit year → in force on date → only version) becomes the `method` column.

The existing `citations` table becomes a **view** over mention + selected resolution, so current code keeps working during the migration (v2-M3).

### 4.9 LegalRelationship (`legal_relationships`, Δ)

The typed edge between entities. It is our *reified change event* (VLOnto's `LegalChange`).

- Δ:
  - `status` (tier, §2.3);
  - `mentioned_date` (the date written in the text, which may differ from the effective date);
  - `scope` (structured: which provision paths, "in part");
  - `recorded_at`;
  - `reviewed_by` / `reviewed_at`.
- Re-extraction **must not overwrite** a reviewed edge. It may only add a candidate that conflicts with it.

### 4.10 LegalTerm (**new**)

A term defined in a specific provision. Usually it comes from the "Giải thích từ ngữ" article: "Trong Luật này, các từ ngữ dưới đây được hiểu như sau: 1. *Người lao động* là …".

```
legal_terms(id, label, normalized_label, definition_text, defining_provision_id, scope_kind, scope_entity_id,
            status, method, evidence_span_id)
scope_kind ∈ {document ("Trong Luật này"), chapter, article, unspecified}
```

The same label is often defined differently by different laws: 63% of defined terms are defined in more than one document (VLO §6). So a term is **(label, defining provision)**, never the label alone. Because the defining provision belongs to a version, terms are temporal for free.

### 4.11 LegalConcept (**new**; the `topics` table becomes concepts)

A cross-document concept that groups terms with the same meaning, e.g. "hợp đồng lao động" across the Labour Code and its implementing decrees. It is SKOS-like:

```
legal_concepts(id, pref_label, alt_labels[], broader_concept_id, legal_area, status)
term_concepts(term_id, concept_id, match_kind ∈ {exact, close, broader, narrower, related}, status, method)
```

It is used for query expansion, entity resolution ("Bộ luật Lao động" vs. "BLLĐ") and term search.

**Open decision O-2.** Populate concepts only from definitions (deterministic, small), or also with LLM-proposed clusters (`candidate`, reviewed)? Recommendation: **definitions only** until the term benchmark exists.

### 4.12 LegalChunk (`legal_chunks`, unchanged)

The retrieval unit derived from provisions. It is not an ontology fact. It carries the provision path(s) and version, so every hit maps back to the graph.

### 4.13 Evidence (**new**: `evidence_spans` + `fact_evidence`)

A pointer to the exact source text that supports a fact.

```
evidence_spans(id, legal_document_id, raw_hash, provision_id NULL, char_start, char_end, quote, quote_hash,
               extractor, extracted_at)
fact_evidence(fact_type, fact_id, evidence_span_id, role ∈ {primary, supporting, contradicting})   -- GROUNDED_BY
```

`fact_type` ∈ {relationship, version_boundary, document_date, term_definition, citation_resolution, provision_effective_date, lineage}.

Today, evidence lives as JSON in four places. A single table enables one Validate rule for all of them: "the quote occurs at the offsets in the raw text whose hash matches". It also enables the "contradicting" role, which is how cross-source conflicts are recorded (Auto-Ontology's `contradicts`).

**Runtime answer evidence** (the agent's ledger) is a separate thing. It stays in `agent_runs` / `agent_steps` and refers to provision IDs.

### 4.14 UpdateEvent (`update_jobs` + `audit_log`, Δ)

An update job is the update event for one discovered document. Δ: `source_observation_id` and `validation_rules_report`. The `audit_log` stays the append-only record of human and system actions.

## 5. Temporal model

| Time | Meaning | Field |
| --- | --- | --- |
| Promulgation date (ngày ban hành) | Signed / passed | `legal_documents.promulgation_date` |
| Publication date (ngày đăng công báo) | Published in the gazette | `legal_documents.publication_date` |
| Effective date (ngày có hiệu lực) | Takes legal effect (document level) | `legal_documents.effective_date` |
| Provision effective window | A clause that takes effect on its own date | `legal_provisions.effective_from/_to` |
| Expiration date (ngày hết hiệu lực) | Stops having effect | `legal_documents.expiration_date`; versions closed by `valid_to` |
| Version validity | When this consolidated text is the law | `legal_versions.valid_from/_to` |
| Relationship effect | When an amendment or repeal takes effect | `legal_relationships.effective_date` |
| **Applicability period** | To *which facts* the provision applies (transition rules) | **new** `applicability_rules` (below) |
| Source observation time | Listing seen | `source_observations.observed_at` |
| Retrieval time | Bytes fetched | `source_observations.fetched_at` |
| Ingestion time | Row created | `created_at` / `recorded_at` |

**Concept: valid time vs. transaction time (bitemporality).**

- *Valid time* is when something is true in the law: the intervals above.
- *Transaction time* is when our database believed it: `recorded_at`, closed when a corrected record replaces the row.

Full bitemporality, with every fact having both intervals, is heavy. The recommendation (**open decision O-3**) is light bitemporality:

- `recorded_at` plus a record-supersession pointer on versions, relationships and citation resolutions;
- `audit_log` for everything else.

This lets us answer "what did the system say on 2026-12-01, and why?", which matters for reproducing an old answer.

**Three dates in a question.** The agent and the retrieval API should distinguish:

1. `fact_date`: when the legal fact happened (the contract was signed, the violation occurred). It decides the applicable version.
2. `as_of`: the date the question is about, if no fact date is given. Today this one field plays both roles.
3. `knowledge_date`: what the system knew at a given time. Defaults to now; used only for audits.

**Transition rules (applicability).** "Hợp đồng lao động đã giao kết trước ngày Bộ luật này có hiệu lực thì tiếp tục thực hiện…" means the *old* law may still govern old facts after it expires. Proposal:

```
applicability_rules(id, provision_id, applies_to_work_id, condition_kind, condition_text,
                    fact_date_before, fact_date_from, governing_version_id NULL, status, evidence_span_id)
```

- They are extracted as `candidate` from "Điều khoản chuyển tiếp" articles.
- The agent **surfaces** them ("a transition rule may apply: …"). It does not apply them automatically until they are validated.
- **Open decision O-4.** Is automatic application in scope for v2? Recommendation: surface-only in v2.

**Invariant (unchanged):** the latest published document is never assumed to apply. A document applies on day *d* only if its version's interval contains *d*, its own window (if any) contains *d*, and no validated repeal or expiry closes it before *d*.

## 6. Relationship types

All of them live in `legal_relationships` unless noted. Domain → range use E = entity type.

| Type | Domain → Range | Notes |
| --- | --- | --- |
| CONTAINS | Version → Provision, Provision → Provision | Stored as FK (`parent_provision_id`); edge only in the export |
| AMENDS | Document → Work / Provision | Scope = paths; effective date; creates a new version via consolidation |
| SUPPLEMENTS | Document → Work / Provision | Inserted provisions (bổ sung) |
| REPLACES | Document / Work → Work | Whole instrument replaced (thay thế) |
| REPEALS | Document → Work | Whole instrument repealed (bãi bỏ) |
| PARTIALLY_REPEALS | Document → Provision / Work + scope | **New.** Never collapses into REPEALS |
| IMPLEMENTS | Document → Work / Provision | Decree / circular guiding a law (quy định chi tiết, hướng dẫn) |
| REFERENCES | Provision → Provision / Work | Materialised from *selected* citation resolutions |
| CITED_BY | inverse of REFERENCES | **Not stored**: a view |
| DEFINES | Provision → LegalTerm | **New** |
| ISSUED_BY | Document → Authority | FK + export edge |
| GROUNDED_BY | any fact → Evidence | **`fact_evidence` table**, not an edge row |
| VALID_DURING | Version / Provision / Relationship → interval | **Columns**, exported as `eli:first_date_entry_in_force` / `date_no_longer_in_force` or an OWL-Time interval |
| HAS_VERSION, RELATED_TO | existing | keep |

Every edge row keeps `source_document_id`, `confidence`, `status`, `extracted_by` (method + rule version), `recorded_at`, and evidence in `fact_evidence`.

## 7. Validation rules (the Validate stage)

These run as SQL / Python checks after ingestion and as release gates. Each rule has an ID, a severity (`block` stops a release; `warn` goes to the review queue) and a test fixture.

| ID | Rule | Severity |
| --- | --- | --- |
| V-T1 | Versions of one work do not overlap in valid time (among `active`) | block |
| V-T2 | `valid_to > valid_from`; provision window inside or explicitly overriding the version's | block (already a CHECK) |
| V-T3 | Every `active` version has at least one source document, and its `valid_from` equals an effective date in evidence | block |
| V-T4 | A document cannot be effective before it is promulgated | warn |
| V-R1 | REPEALS / REPLACES target exists and the source document's authority is not lower-ranked than the target's | warn → `flagged` |
| V-R2 | REPLACES has no cycles (recursive CTE) | block |
| V-R3 | Text-derived status vs. source-reported status: disagreement creates a conflict record, never an overwrite | warn |
| V-R4 | PARTIALLY_REPEALS has a non-empty scope | block |
| V-C1 | A selected citation resolution points to an existing provision path in the version valid at `resolved_as_of` | warn |
| V-E1 | Every `validated` fact has ≥1 primary evidence span; the span's quote occurs at its offsets in the raw text with matching hash | block for releases |
| V-E2 | No fact is `validated` with only `contradicting` evidence | block |
| V-P1 | Provision IDs unique; paths unique per version; no orphan children | block (partly constraints today) |
| V-L1 | Lineage: every provision of a new version has a lineage row from the previous version, or `inserted` | warn |
| V-D1 | Defined term's `defining_provision` exists and the label occurs in its text | warn |
| V-I1 | Identity: no two works share an `identity_key` | block |

## 8. Expose: RDF / JSON-LD export (optional, read-only)

The export is generated from PostgreSQL on release, as Turtle and JSON-LD files, with an optional SHACL check (pySHACL) in CI. It is not a second store and nothing reads it back.

| VietLaw | Export as |
| --- | --- |
| LegalWork | `eli:LegalResource` |
| LegalVersion | `eli:LegalExpression` (+ `eli:first_date_entry_in_force` / `eli:date_no_longer_in_force`) |
| LegalDocument | `eli:Format` / `prov:Entity` with `dcterms:source` |
| LegalProvision | `eli:LegalResourceSubdivision` (`eli:is_part_of`) |
| AMENDS / REPEALS / REPLACES / IMPLEMENTS / REFERENCES | `eli:amends` / `eli:repeals` / `eli:replaces`* / `eli:implements`† / `eli:cites` |
| IssuingAuthority | `org:Organization`, `eli:passed_by` |
| LegalTerm / LegalConcept | `skos:Concept`, `skos:definition`, `skos:exactMatch` … |
| Evidence, extraction | `prov:wasDerivedFrom`, `prov:wasGeneratedBy` |

\* and † are to be checked against the current ELI ontology release when this is implemented. Where ELI has no exact property, we use a `vl:` sub-property.

**Why export at all:**

- It is the standard interface for legal-informatics tools.
- It is a portfolio signal.
- It gives a second, independent integrity check (SHACL).
- It costs one module and no runtime dependency.

**Open decision O-5.** Include the export in v2 at all? Recommendation: yes, late (v2-M7).

## 9. Schema delta summary (for v2 migrations; not written yet)

| Change | Kind | Breaking? |
| --- | --- | --- |
| `source_observations` | new table | no |
| `evidence_spans`, `fact_evidence` | new tables + backfill from JSON evidence | no (JSON kept until backfill is verified) |
| `citation_mentions`, `citation_resolutions`; `citations` → view | new + view | no for readers; writers move |
| `provision_lineage` | new, backfilled from the aligner | no |
| `legal_terms`, `legal_concepts`, `term_concepts` (retire empty `topics`) | new | no (topics unused) |
| `applicability_rules` | new | no |
| `legal_relationships` + `status`, `mentioned_date`, `scope`, `recorded_at`, `reviewed_*` | columns | no (defaults) |
| `RelationshipType` + `partially_repeals`, `defines` | enum values (CHECK) | no |
| `legal_works.identity_key`, `identity_method` | columns + unique | **yes for local documents**: identity rule changes, backfill needed |
| `legal_versions.recorded_at`, `build_method`, `superseded_record_id` | columns | no |
| `legal_authorities.authority_level`, `parent_authority_id` | columns | no |

## 10. Decisions (approved as recommended, 2026-11-28)

| ID | Decision | Recommendation |
| --- | --- | --- |
| O-1 | Replacing law = new work (REPLACES) or new version of the same work | New work (current behaviour) |
| O-2 | Concepts: definitions only, or also LLM-proposed clusters | Definitions only until the term benchmark exists |
| O-3 | Full vs. light bitemporality | Light: `recorded_at` + record supersession + audit log |
| O-4 | Transition rules: surface only, or apply automatically | Surface only in v2 |
| O-5 | RDF / JSON-LD export | Yes, late, generated, never read back |
| O-6 | `fact_date` as a separate input from `as_of` in API and agent | Yes (additive field; `as_of` keeps its meaning when `fact_date` is absent) |
