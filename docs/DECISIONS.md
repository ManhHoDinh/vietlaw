# Architecture Decision Log

Short records: problem, alternatives, choice, trade-offs, consequences. Newest last. Status: **accepted**, **proposed** (needs sign-off), or **superseded**.

## D-001 Modular monolith, not services — accepted (2026-11-23)

- Problem: many concerns (ingestion, retrieval, agent, updates, eval) but one developer and one small corpus.
- Alternatives: microservices per concern; monolith.
- Choice: one Python package `vietlaw` with internal modules, one FastAPI app, one CLI.
- Trade-offs: no independent scaling or deploys; in exchange, one transaction can cover ingestion + versions + index metadata, which the update pipeline relies on (dry run inside a savepoint).
- Consequence: module boundaries are enforced by convention, not by network calls.

## D-002 Protected embedding project, accessed through an adapter — accepted (2026-11-23)

- Problem: the fine-tuned model lives in a proprietary repo with a private dependency; VietLaw is a public portfolio project.
- Alternatives: import `meddies_embedding`; vendor the checkpoint; load the model by path with the same contract.
- Choice: `retrieval/embedding.py` loads a Sentence Transformers model (hub id by default, local path optionally) with the checkpoint's own `prompt_name` and `normalize_embeddings=True`. Never import or write to the protected repo.
- Trade-offs: the adapter must track the checkpoint's contract by convention (prompt names) instead of sharing code.
- Consequence: swapping models is configuration only; the embedding cache is keyed by model version, so models never mix.

## D-003 Public default embedding model — accepted (2026-11-23)

- Choice: `google/embeddinggemma-2`. The Meddies checkpoint is a local plug-in only.
- Why: the only local fine-tuned checkpoint is a 50-step smoke run; no gain can be claimed.

## D-004 Default LLM: Claude via PydanticAI, provider by env — accepted (2026-11-23)

- Choice: `anthropic:claude-sonnet-5-5` (fast: `anthropic:claude-haiku-5-5`), any PydanticAI `"<provider>:<model>"` string accepted.
- Consequence: deterministic tests use scripted models; live runs need credentials (or the Kaggle Model Proxy for development).

## D-005 Relational ontology in PostgreSQL, no graph database — accepted (2026-11-23)

- Problem: legal relationships (AMENDS, REPLACES, …) form a graph.
- Alternatives: Neo4j; PG edge table.
- Choice: `legal_relationships` edge table with `evidence`, `confidence`, `source_document_id`, `effective_date`.
- Why: queries are one or two hops (which version applies, what amended this); SQL handles them and keeps one transactional store.
- Revisit when: multi-hop traversals (amendment chains across implementing decrees) become slow or awkward in SQL.

## D-006 Work / Document / Version / Provision identity — accepted (2026-11-23)

- Versions are never overwritten, only closed (`valid_to`) and superseded. Provision IDs are `version_id#path`; content hashes detect unchanged provisions across versions.
- Consequence: historical answers stay reproducible; storage grows with every version.

## D-007 Hybrid retrieval baseline: PG FTS + Qdrant + RRF — accepted (2026-11-23)

- Alternatives considered for later: cross-encoder reranking, weighted fusion, query rewriting, graph expansion.
- Choice: RRF (k=60) plus an exact-citation fast path; nothing advanced until measured.
- Status of evidence: on 21 scorable queries per split, no mode wins consistently (see `docs/eval/M7_evaluation_report.md`). A larger benchmark is needed before choosing a reranker.

## D-008 Index versions and alias release — accepted (2026-11-23)

- One Qdrant collection per build, production reads through an alias. Release = alias swap; rollback = swap back. Unchanged chunks reuse cached vectors.

## D-009 Single research agent, deterministic update workflow — accepted (2026-11-23)

- Problem: the master prompt allows LLMs in relationship extraction and change classification.
- Choice: the update workflow is fully deterministic today; the LLM is used only by the research agent.
- Why: deterministic steps are testable and reproducible; LLM steps would need their own eval set first.

## D-010 Citations are verified by code, not by the model — accepted (2026-11-23)

- The verifier checks every cited provision was retrieved in the run, is in force (or labelled historical), and that quotes appear word for word. One repair round, then abstention.
- Consequence: the agent can be wrong by omission (abstains) more often than by fabrication. That is the intended bias for legal answers.

## D-011 Keep existing module names; map master-prompt modules in docs — accepted (2026-11-28)

- Problem: the master prompt names modules (`legal_data`, `temporal_resolution`, …) that differ from the repository's (`ingest`, `legal/versions.py`, …).
- Choice: no renames. `docs/REPOSITORY_AUDIT.md` §4 holds the mapping.
- Why: renames would touch every import and test for no behavioural change.

## D-012 Answer status taxonomy — accepted (2026-11-28)

- Problem: the master prompt wants CONFIRMED / INFERRED / CONFLICTING / UNKNOWN and claims separated into fact, interpretation, inference, assumption. The system has `answered` / `partial` / `abstained` + confidence + basis roles.
- Options:
  1. Replace the current statuses (breaking change for API, UI, eval results).
  2. Add a per-claim `support` field (`confirmed` = quoted from a verified applicable provision, `inferred`, `assumption`) and an answer-level `conflicting` flag listing the conflicting sources, keeping `answered/partial/abstained` as the run outcome. `UNKNOWN` maps to `abstained`.
- Choice: option 2, computed by code after verification (`agent/evidence.py`), not filled in by the model: a model asked to grade itself tends to say CONFIRMED. The model's `is_interpretation` and `conflicts` are taken at its word because they can only lower the grade.
- Trade-offs: the grade measures support, not correctness; an answer can be `confirmed` and still misread the law. Old runs have no grade (`not_recorded` in `/runs/stats`).
- Implemented without explicit sign-off: the user set the goal "complete all M0–M8" without choosing, so the recommended, non-breaking option was taken. Reversible: it adds fields and changes no existing ones.

## D-013 Observability: OpenTelemetry spans alongside PG traces — accepted (2026-11-28)

- Problem: traces exist only as `agent_runs` / `agent_steps` rows; there are no metrics and no standard export.
- Recommendation: PydanticAI's built-in OpenTelemetry instrumentation plus FastAPI instrumentation, exported over OTLP only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set; keep the PG trace tables as the product-facing trace (the UI reads them).
- Trade-off: one more optional dependency group; no vendor lock-in.
- Implemented in `observability.py`. Content (questions, legal text) is excluded from spans by default for privacy. Cost per run is computed only from prices the operator configures; no price table is baked into the code.

## D-014 Scheduled monitoring as a worker with an advisory lock — accepted (2026-11-28)

- Problem: the monitor only ran when someone called it.
- Alternatives: APScheduler inside the API process; OS cron calling `vietlaw update check`; a dedicated worker loop.
- Choice: a small worker loop (`vietlaw update schedule`, compose profile `monitor`) with per-source intervals and back-off, plus `--once` for cron. A transaction-scoped PostgreSQL advisory lock keeps two workers from running the same pass.
- Why not in the API: proposing loads the embedding model and can take minutes; the API image stays light and stateless.
- The worker can only propose; release still needs gates and approval (AC-4, AC-5).

## D-015 Defence against instructions planted in sources — accepted (2026-11-28)

- Problem: the verifier guaranteed quotes were verbatim source text, but a planted sentence *is* verbatim source text.
- Choice: flag instruction-like sentences (keyword heuristic, accent-insensitive) in tool results and traces, and reject quotes that overlap them.
- Trade-off: a heuristic misses novel phrasings (the note is then missing, nothing else changes) and could in principle reject a legitimate quote from a provision that happens to match; legal texts do not address AI assistants, so that has not been seen.

## D-016 v2 is a re-plan on top of the built system — accepted (2026-11-28)

- Problem: the v2 brief (ontology-first M0) assumed a greenfield repository; M0–M8 were already built and tested.
- Choice: build v2 on the existing code; new milestones are named v2-M1 … v2-M8 ([roadmap/ROADMAP_V2.md](roadmap/ROADMAP_V2.md)). R5 becomes v2-M1, R6 becomes v2-M4.
- v2-M1 corpus: labour + social insurance (codes, decrees, amending laws); enterprise only if time allows.

## D-017 Ontology decisions O-1 … O-6 — accepted (2026-11-28)

Details in [research/ONTOLOGY_DESIGN.md](research/ONTOLOGY_DESIGN.md) §10.

- O-1: a replacing law is a new LegalWork linked by REPLACES; amendments create new versions of the same work.
- O-2: LegalConcepts are populated from legal definitions only; LLM-proposed clusters wait for the term benchmark.
- O-3: light bitemporality — `recorded_at` + record supersession on versions, relationships and citation resolutions; `audit_log` for the rest.
- O-4: transition rules are surfaced to the user, never applied automatically, in v2.
- O-5: RDF / JSON-LD export aligned to ELI, generated on release, never read back (v2-M7).
- O-6: `fact_date` is a separate optional input; `as_of` keeps its meaning when it is absent.

## D-018 Storage stays PostgreSQL + Qdrant, plus a generated RDF export — accepted (2026-11-28)

- Confirms D-005 with the v2 query list ([architecture/03_storage_comparison.md](architecture/03_storage_comparison.md)): no query is deeper than a short REPLACES chain. Revisit trigger unchanged; try Apache AGE before a separate graph database.

## D-019 Embedding model-version hash — deferred (2026-11-28)

- Finding E1 ([architecture/02_embedding_integration_audit.md](architecture/02_embedding_integration_audit.md)): the version string hashes the weights' size, not content, so two same-size checkpoints could share cached vectors.
- Choice: strengthen the hash when the first real fine-tuned checkpoint is plugged in (it re-keys the cache). No risk while only the public model is used.

## D-020 Ontology foundation implementation choices — accepted pending M2 review (2026-11-28)

- Work identity key = number root, plus the issuer for local numbers (`…/QĐ-UBND`, `…/NQ-HĐND`); the document type is left out because source pages mislabel it. A local number without a known issuer gets a provisional key and is listed by V-I2, never guessed.
- Legal history is immutable **in the database**: triggers reject changes to provision text/place and to a version's work, start, label, evidence and build method, and deletion of non-draft versions. Allowed changes are listed (closing/reopening `valid_to`, status, certainty, review fields, `superseded_record_id`). Trade-off: a mistaken text needs a new version record instead of an edit; that is the point.
- PARTIALLY_REPEALS is its own relationship type with a required scope (V-R4); provision-level repeals already stored as REPEALS + `evidence.scope` were migrated, and every reader of repeals handles both.
- Fact status (`candidate` / `validated` / `structural` / `flagged` / `rejected`) on edges, resolutions, terms, concepts and rules. Backfill: structural for HAS_VERSION / ISSUED_BY, candidate when `needs_review`, otherwise validated.
- Dates carry a certainty (`stated` / `derived` / `reported` / `conflicting` / `unresolved`); the text is the authority, so a date it states stays `stated` even when the source page disagrees (the conflict stays in the document's issues).
- `fact_date` decides the version when given (O-6); if `as_of` would give a different answer, both are reported.
- The `citations` table keeps being written by ingestion; `citation_mentions` / `citation_resolutions` coexist until the resolver moves to them (with retrieval work). Provision lineage and the RDF export are not part of M2.
- Validation is a registry of named read-only rules (23) with severity and fix hint, run by `vietlaw validate` and `/ontology/validation`; nothing is repaired automatically.

## D-021 Grounding and citation resolution choices — accepted pending M3 review (2026-11-28)

- Parser and resolver are separate (`grounding/citation_parser.py`, `citation_resolver.py`): parsing needs no database; resolution is always relative to a date.
- One mention row per cited target; the full surface string is kept in `raw_text`. Canonical target key `<instrument>|<path>`.
- Five outcomes (resolved, partially_resolved, ambiguous, unresolved, invalid). Only `resolved` selects a candidate; a partial resolution keeps the nearest existing provision as an unselected candidate, so a citation is never silently remapped (V-C2).
- Citations are read dynamically: the cited law as in force on the citing version's start date (`version_policy = dynamic`). Static pinning is left to manual corrections.
- Bare references default to the citing document (drafting convention, confidence 0.85, not certified); when they do not fit it, the law named by the enclosing provisions is used (0.6); when they fit both, the mention is ambiguous.
- Auto-certification only for `resolved` outcomes from deterministic methods (relative, self, number) with confidence ≥ 0.9. Title-based and inferred resolutions are candidates for review.
- LLM validation is advisory: verdicts are appended to reasons, never change status or selection, and run only on uncertain candidates.
- The pipeline's Store stage reuses `IngestionService` (tested) instead of a second writer; identity uncertainty is passed as `hold_identity`, so the document is stored without a work.
- The v1 `citations` table and resolver stay in use by the agent and update gates until M4/M5 move them.

## D-022 Research agent workflow choices — accepted pending M5 review (2026-11-29)

- **One agent, explicit stages.** The stages are code around a single PydanticAI tool loop, not a graph or planning framework: the only part with model-driven control flow is the loop itself.
- **A plan is a small typed object that code reads**, not a free-text scratchpad. It costs one model call per question; `VIETLAW_AGENT_PLANNER=rules` removes the call and is the ablation. A date passed by the caller cannot be changed by the planner.
- **Tools are selected per run from the plan** (a core of 5 plus intent-specific ones). Trade-off: a wrong intent can hide a tool the question needs; the plan and the question's wording can add tools back, and the tool list offered is in the trace.
- **Tool names follow the M5 brief**, which supersedes the earlier "keep existing names" note in `architecture/05_agent_and_tools.md`. Consequence: `research-v5` results are not comparable with `research-v6`.
- **Sufficiency is decided by code**, in the output check. A model-graded "is the evidence enough?" step was rejected: it adds a call and replaces a measurement with an opinion.
- **Numbers stated as law must appear in the cited text.** A deliberately mechanical hallucination check. Trade-off: false positives when the law writes the figure differently; the model can mark the point as interpretation. Entailment (does the provision *mean* this?) is not checked by any model.
- **Salvage instead of all-or-nothing.** When repairs are spent, failed claims are dropped and the rest returned as `partial` with a rebuilt conclusion. Before, one bad citation discarded a whole answer. The model's conclusion and analysis are discarded in that case, because they may rest on what was removed.
- **Stopping by withdrawing tools**, with three triggers beyond the call budget: identical calls, searches that add no provision, repeated tool failures.
- **Tool timeouts are database statement timeouts inside savepoints**, plus discarding late results. The framework's own tool timeout is not used: it stops waiting for a thread that keeps holding the session lock.
- **Permissions are declared per tool and granted per run.** Web access is granted only when the caller supplies an official-source client. Database-level read-only transactions were not used: the same session stores the run afterwards.
- **No migration.** The plan and stage trace are stored inside `agent_runs.answer`. A dedicated table is worth adding only if traces need querying.
- **Dependencies on unfinished milestones.** `resolve_citation` uses the v1 resolver and `hybrid_search_legal` the current retriever; `search_legal_terms` reads `legal_terms`, which is empty until term extraction runs. Each is a single function to repoint when M3 and M4 are approved.
- **Streaming not implemented:** the answer is only meaningful after the final checks, so partial text would show unverified claims. Stage-level progress events would be the useful form.

## D-023 Ontology-grounded retrieval choices — accepted (2026-11-29)

- **A new pipeline beside the M3 search, not a rewrite of it.** `RetrievalPipeline` (`POST /retrieve`, `vietlaw retrieve`) reuses the M3 lexical and dense retrievers; `Retriever.search` and `POST /search` are unchanged, because the M5 agent and the update gates depend on them. Moving the agent to the pipeline is a one-function change for after review.
- **The embedding model is used only through the adapter.** One query encoding per question with the model's `query` prompt, reused by every filtered run; documents are never re-encoded; nothing about the model, prompts or normalisation changes.
- **Every stage is a switch** (`PipelineConfig`), with the R0–R5 ladder as presets and single-change variants for each design choice. Choices were made on the dev split; the test split was run once per configuration for the report.
- **RRF stays the fusion method.** Min-max and z-score fusion were implemented and compared; neither differed measurably from RRF on dev, and RRF needs no score calibration.
- **Syllable-bigram bonus (0.5) in the lexical score**, as a cheap proxy for word segmentation. Weak evidence on dev (MRR +0.017, CI [+0.001, +0.046]); re-checked on test with a unigram variant.
- **Temporal scope before entity resolution**, because the date decides shared titles. A work named explicitly but not applicable on the date is still searched, and every item from it is labelled with its status; the latest version is never assumed applicable.
- **Change questions search once over the union** of versions applicable on any of their dates (per-date runs double-counted law in force on both dates).
- **Ontology scoping is soft by default** (extra scoped lists in fusion; `hard` is available), and never scopes to a generic document type when the question asks for implementing detail. Every named work, applicable or not, shares one scoped list, so no version gets an extra vote (defect found on test, fixed and measured on `eval/retrieval_v2/change_v2.jsonl`).
- **Graph expansion is bounded and on in the default preset** (5 seeds, ≤ 2 each, ≤ 5 total, one hop, validated/structural edges, applicable versions only, × 0.5 below the seed; lineage × 0.99 in change questions). No retrieval gain is claimed for it: none was measured.
- **Definitions are read from "Giải thích từ ngữ" articles** while `legal_terms` is empty, and used only when the term is the subject of the question.
- **Reranker off by default.** `BAAI/bge-reranker-v2-m3` over the top 20: MRR −0.015 on dev, +0.042 on test, neither interval excluding 0; ~30 s per query on CPU against a 2.5 s budget. Available per request (`rerank: true`).
- **Evidence selection is lexical** (clause-level, accent-insensitive), so it costs no model call; clauses are ranked by distinct query words (idf) with ties to the earlier clause (dev provision recall@5 0.88 → 0.95); the cited or defining clause is always first.

## D-024 Update pipeline choices — accepted pending M6 review (2026-11-29)

- **A state machine in code, not an agent.** Transitions are a table checked on every status change. LLM help is allowed only as validated extraction inside a stage; the update flow uses none today.
- **Postgres is the queue.** Jobs, leases (`lease_owner` / `lease_until`), retry times and the event trace live in Postgres. No broker was added: the volume is a handful of documents a day, and one store keeps job state and legal state in the same transaction.
- **Idempotency key = (source, identifier, content tag, metadata).** Metadata is part of the key, so a source-page change is a new event; a gazette URL without a content tag maps to one job per URL, as before.
- **Staging is a rolled-back dry run, replayed at publication, with a plan fingerprint.** A persistent draft area was rejected for now: it would need ingestion to defer version closures and consolidation. The fingerprint makes the replay safe: a different plan is never released, and the job is re-staged instead.
- **Embeddings survive rollbacks.** Vectors computed during staging, or before a failure, are written back after the rollback. They are pure functions of text, model and prompt, so keeping them is always correct and makes publication and resume encode nothing.
- **Copy-on-write collections for incremental builds.** Each index version is still its own collection (atomic alias release and rollback); "incremental" means only changed chunks are encoded or re-payloaded, and unchanged vectors are copied from the parent. One shared collection with per-version membership was rejected: rollback would then mutate production data.
- **Absence is never repeal.** `removed_from_source` is recorded only for complete listings, and never changes a version. A missing provision is `unknown` unless an applied amendment repealed it.
- **Same number, different text stops at `proposed`.** Deciding between a correction and a new version is a legal judgement.
- **The agent regression gate is deterministic.** It checks that the expected cited provisions of the agent eval cases still exist and apply. Re-running the LLM agent on every update would cost model calls and add non-determinism to a release gate.
- **The ontology gate compares before and after** (new blocking violations fail), so known violations in the corpus do not block unrelated updates. It runs every V-* rule twice; `VIETLAW_UPDATE_ONTOLOGY_GATE=false` turns it off for very large stores.
- **The demo and the benchmark run on a throwaway database**, so they never read the dev corpus or its released index.

## D-025 Evaluation framework choices — accepted pending M7 review (2026-11-29)

- **One manifest pins every benchmark file.** Older sets keep their content and their published numbers; the manifest adds a hash and an exposure label. `benchmark_v1_test` is labelled `dev` because it guided fixes.
- **Deterministic suites are separate from live ones.** `quality run` makes no model call and gates at one case of tolerance. `quality answers` spends quota and gates at 0.10.
- **Verifier contribution is measured by fault injection**, not by how often checks fire on live runs (that measures the model's error rate on the day).
- **The ladder's temporal arm comes last (A6).** A0–A4 run without the date filter so the filter's effect is isolated on the full pipeline.
- **A missing metric fails the gate; timings and costs never do.**
- **Feedback never changes the store.** Approval is a recorded decision with `applied: false`; the change itself goes through the existing review, update or benchmark-version paths.
- **The dashboard is a generated static HTML file**, not a service. The Next.js UI's `/eval` page still lists raw result files.
- **Trace export reads stored runs** (`agent_runs`, `agent_steps`); it adds no new logging. Gaps in what is stored (no retrieval scores, outputs cut to 300 characters) are marked in the export, and closing them is future work.

Still open (not decided by the approval): creating a git remote (G1). Licence (L1): the README already declares MIT; `pyproject.toml` should get the matching `license` field.
