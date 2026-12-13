# Roadmap v2: ontology-first temporal legal RAG

Status: **accepted** (approved 2026-11-28, D-016). The user's milestone briefs set the order: the M1 brief (application skeleton) was delivered as a gap-fill on 2026-11-28 ([../learning/M1_LEARNING_NOTES.md](../learning/M1_LEARNING_NOTES.md)). The M2 brief (legal data model, ontology, temporal foundation) delivered most of the schema part of v2-M2 and parts of v2-M3 on 2026-11-28 ([../architecture/09_ontology_and_data_model.md](../architecture/09_ontology_and_data_model.md)); not yet done from those rows: evidence backfill from JSON, the citation resolver writing mentions/resolutions, provision lineage. The corpus + benchmark work below (v2-M1) has not started. The original M1–M8 are complete ([../PROJECT_PLAN.md](../PROJECT_PLAN.md)); the R-track gap list is [../ROADMAP.md](../ROADMAP.md). To avoid confusion, the new milestones are **v2-M1 … v2-M8**. They fold in the two open R items: R5 (benchmark) becomes v2-M1 and R6 (vbpl.vn) becomes v2-M4.

Order is by dependency and risk:

1. measure first;
2. then make facts traceable;
3. then add ontology features one ablation step at a time;
4. expose last.

Every milestone ends with tests run and reported, an ablation or gate result where it applies, docs updated, and a pause for review.

| # | Milestone | Scope | Exit criteria | Depends on |
| --- | --- | --- | --- | --- |
| **v2-M1** | **Corpus + benchmark** | Ingest ~100–300 connected official documents (2–3 legal areas: labour, enterprise, social insurance; codes + decrees + amending laws). Write the retrieval, temporal, citation and entity gold sets **before** running them. Ablation harness with paired bootstrap | Sizes in the eval plan §1 met; frozen test split committed; A0/A1/A3 numbers with CIs, incl. "wrong-version rate of plain vector RAG" | Decision D2 (corpus areas) |
| **v2-M2** | **Provenance foundation** | `source_observations`; `evidence_spans` + `fact_evidence` with backfill from JSON evidence; `status` tiers + `recorded_at` + review fields on relationships; Validate rules V-T*, V-E*, V-P*, V-R2 as a runnable check and release gate | Every `validated` fact has a primary span (V-E1 = 0 violations on the corpus); rules have positive and negative fixtures; no change in retrieval metrics (regression check) | M1 |
| **v2-M3** | **Citations, identity, terms** | Mention / resolution split (`citations` becomes a view); resolution cascade with `method` + `version_policy`; anaphora rules; issuer-qualified work identity; `legal_terms` from "Giải thích từ ngữ"; DEFINES; PARTIALLY_REPEALS | Citation accuracy and entity accuracy reported per method on the gold sets; term set built; no regression on A1/A3 | M1, M2 |
| **v2-M4** | **Second source: vbpl.vn** | Adapter (terms and robots checked first and recorded); status and official consolidated texts; cross-source conflict records (`contradicting` evidence, V-R3) | Ingestion tests on saved fixtures; conflicts surfaced in the agent answer (`conflicts`) and the UI | M2 |
| **v2-M5** | **Ontology-aware retrieval** | Query understanding (dates, refs, names); entity resolution stage; ontology filter; graph expansion (budgeted, tagged); `fact_date` input (O-6) | A2 and A4 measured against A1/A3 with CIs; each stage flag-controlled; p95 within budget | M1, M3 |
| **v2-M6** | **Agent v2** | New tools: `get_legal_work`, `get_replacement_chain`, `search_legal_terms`, `verify_claim`, `search_recent_documents`, `get_update_impact`; hide ablation-only search tools; evidence checklist; `date_basis`, `evidence_gaps`, `transition_notes` (surface-only, O-4); `provision_lineage` persisted and used by compare | Agent test split run 3× before and after: pass rate, abstention quality, tool efficiency, unsupported claims; human accuracy read of a sample | M3, M5 |
| **v2-M7** | **Update pipeline v2 + Expose** | Ground / Validate steps inside the update flow; lineage-based change kinds; impact via CITED_BY, terms, IMPLEMENTS; v2 gates (temporal and citation subsets); RDF / JSON-LD export aligned to ELI + SHACL check in CI (O-5) | Update eval scenarios extended (term change, renumbering, partial repeal, conflicting source) all pass; export validates; idempotency test (re-run produces 0 new rows) | M2, M3, M6 |
| **v2-M8** | **Evaluation report + reranking decision + hardening** | Full ablation A0–A6 on the frozen test split; reranker only if A1→A5 shows a significant gap; optional fine-tuned embedding arm (if a real checkpoint exists and the Meddies owner agrees); latency / cost report; remote + CI green | Report with CIs, error analysis, limitations; decisions recorded | all |

## Not planned (unless the measurements say otherwise)

- Multi-agent orchestration.
- A dedicated graph database (see [../architecture/03_storage_comparison.md](../architecture/03_storage_comparison.md)).
- LLM-proposed ontology facts as `validated` (they may come later only as `candidate`, with their own eval set).
- Automatic application of transition rules.
- Any change to the protected embedding project; any automatic fine-tuning.

Risks, assumptions and the decisions needed before v2-M1 are in [RISKS_AND_DECISIONS.md](RISKS_AND_DECISIONS.md).
