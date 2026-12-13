# Changelog

Reconstructed from git history for releases before 2026-11-28; newest first. The project has not been tagged, so entries are grouped by milestone.

## Unreleased: M8 portfolio release and productionisation (2026-11-29 to 2026-11-30)

### Added
- **API hardening** (`src/vietlaw/api/security.py`): per-client rate limits (10/min on endpoints that spend model budget, 240/min otherwise), 1 MB JSON body cap, security headers, optional access token (`VIETLAW_API_ACCESS_TOKEN`); 13 tests.
- **Production configuration guards**: `VIETLAW_ENV=prod` refuses an admin token under 24 characters, the development database password and wildcard CORS.
- **Deployment**: `deploy/docker-compose.prod.yml` (no published database ports, secrets required, Caddy proxy, web UI), `web/Dockerfile`, `scripts/backup.sh`, `scripts/restore.sh`, `scripts/smoke.sh`.
- **CI** (`.github/workflows/ci.yml`): migration validation, skipped-test check, update scenarios, dependency audits, image build with a stack smoke test, and image publishing gated on all of them. Not yet run: no remote.
- **Docs**: README rewritten; `ARCHITECTURE.md` rewritten as built; new `ONTOLOGY.md`, `DEPLOYMENT.md`, `LIMITATIONS.md`, `PRODUCTION_READINESS.md`, `FINAL_REPORT.md`; `docs/demo/`, `docs/portfolio/`; `LICENSE`.
- **Scripts**: `scripts/citation_trace.py` (answer → source chain), `scripts/make_charts.py` (charts from stored results).

### Changed
- `docs/UPDATE.md` renamed `docs/UPDATE_PIPELINE.md`.
- The API image now contains `data/seed` and `data/sample`; `.dockerignore` excludes `web/`.
- uvicorn runs with trusted-proxy handling (`VIETLAW_FORWARDED_ALLOW_IPS`) and a shutdown grace period.

### Fixed
- Lint, format and type checks were failing on the working tree (115 ruff findings, 3 unformatted files, 10 pyright errors); all green.

## Unreleased: M7 evaluation, observability, feedback and reliability (2026-11-29)

### Added
- **Versioned benchmark** `vietlaw-bench 3.0.0` (`eval/benchmark_v3/`): 42 end-to-end examples in 14 categories (dev 14, held-out test 28) with expected entities, documents, versions, provisions, temporal scope, verbatim evidence, answer facts, citation requirements and expected abstention; 21 temporal cases; 15 relationship cases. `manifest.json` pins every benchmark file (old sets included) by SHA-256, labels its exposure (`dev` / `test` / `gold`) and logs each run on the held-out split.
- **Evaluation framework** (`src/vietlaw/eval/{metrics,benchmark,suites,faults,regression,framework,dashboard}.py`, command `vietlaw quality`): eight suites with one result shape: data quality, ontology quality, citation grounding, retrieval, temporal reasoning, update pipeline, agent, end-to-end; plus verifier fault injection.
- **Ablation ladder A0–A7** (`vietlaw quality ladder`) with paired bootstrap differences; A6/A7 at answer level are measured by fault injection.
- **Regression gate** (`vietlaw quality gate`, baseline `eval/baselines/m7_baseline.json`): fails on a metric below baseline minus tolerance and on a metric that is no longer computed.
- **Error analysis**: one failure label per case (`retrieval_*`, `entity_resolution`, `relationship_missing`, `answered_unanswerable`, `abstained_wrongly:*`, `missing_fact`, …) and a failure distribution in the report.
- **Trace export** (`vietlaw trace`, `GET /runs/{run_id}/trace?format=json|markdown`, `src/vietlaw/traces.py`): 11 sections from request to outcome, with redaction on by default (`src/vietlaw/redaction.py`).
- **Feedback loop** (`src/vietlaw/feedback/`, migration `0008_feedback`, `vietlaw feedback`, `/feedback` API): 10 feedback kinds generate reviewable proposals of 8 kinds. Approval records a decision and never changes the legal store.
- **Dashboard / report** (`vietlaw quality report` → `docs/eval/m7_dashboard.html` and a Markdown summary).
- Docs: [M7 evaluation and ablation report](eval/M7_evaluation_and_ablation.md), [learning notes](learning/M7_LEARNING_NOTES.md), D-025.

### Found by the new suites (not fixed in M7)
- Three relationships stated in the text are not recorded: 45/2019/QH14 amends 58/2014/QH13 (Điều 219), and Decree 145/2020 repeals Decrees 03/2014 and 44/2013 (Điều 114).
- A document number does not pin its work when the title is shared: "Luật Bảo hiểm xã hội số 58/2014/QH13" resolves to both the 2014 and the 2024 law.
- Nine question overlaps among the older benchmark files (for example `retrieval_v2/test:test-hist-07` equals `retrieval_smoke_v0:lookup-09`).

## Unreleased: M6 Legal update pipeline and incremental indexing (2026-11-29)

- **Deterministic update workflow** (`update/workflow.py`): Discover → Fetch → Parse → Ground → Validate → Detect changes → Impact analysis → Stage → Incremental indexing → Evaluate → approval → Publish / Rollback. Explicit, table-checked transitions (`TRANSITIONS`); no model decides a step. `UpdateService` is now the same engine, so the API, CLI, monitor and scheduler keep their entry points.
- **Reliability:**
  - idempotency keys on events (duplicates return the existing job and are traced);
  - one savepoint per stage;
  - checkpoints with per-stage outputs;
  - transient vs permanent failures (`update/retry.py`);
  - bounded exponential backoff with deterministic jitter, in process or deferred to `retry_wait`;
  - `dead_letter` and `resume`;
  - per-job leases;
  - alias compensation when a commit fails after a release;
  - an append-only event trace with OTel trace ids.
- **Source adapters** (`sources/adapters.py`): a `SourceAdapter` interface, the gazette adapter (allowlist, robots.txt, rate limit from the source configuration) and a directory adapter (complete listing, sidecar metadata). `run_source` is the manual trigger and records `removed_from_source` observations without touching versions.
- **Raw source preservation:** observations now carry the source identifier, status, raw URI, raw and content hashes and fetch errors; the job keeps the parser version and the raw-file hashes, which are re-checked when the job is applied.
- **Parse completeness** (`update/parsing.py`): coverage of the text by the parsed structure, counts per provision type, article gaps. Under 98% coverage the job fails rather than dropping content.
- **Change detection** (`update/changes.py`) at the source, document, metadata, version, provision, text and structure levels, with the classes new, modified, unchanged, removed_from_source, replaced, amended, repealed and unknown. A missing provision is `unknown` unless an applied amendment repealed it.
- **Impact analysis:** predicted (before staging) plus exact. New fields: citation resolutions and relationships into changed versions and works, retrieval results that came from ended versions, the index delta.
- **Incremental indexing** (`retrieval/incremental.py`): per-member `content_hash`, `metadata_hash` and `change` (`unchanged`, `payload_updated`, `added_reused`, `added_encoded`). Vectors are copied from the parent index; metadata-only changes are never re-embedded; draft versions are deactivated. A consistency check compares Postgres and Qdrant.
- **Gates:** 11 (added `parsing`, `ontology_validation`, `grounding`, `citation_validation`, `change_review`, `agent_regression`; `consistency` rewritten on the new check).
- **Approval** is bound to a plan fingerprint (a stale plan is re-staged and needs a new approval). Approval history goes to `update_reviews`, publication history to `publication_events`.
- **Migration 0007:** tables `update_job_events`, `update_reviews`, `publication_events`; workflow columns on `update_jobs`; raw-source columns on `source_observations`; hash columns on `index_version_chunks`; new job statuses `queued`, `grounded`, `validated`, `indexed`, `retry_wait`, `dead_letter`.
- **API:** `POST /admin/sources/{id}/run`, `POST /admin/updates/{id}/resume`, `POST /admin/updates/process`, `GET /updates/{id}/trace`, `GET /updates/{id}/preview`, `GET /publications`; `GET /updates/{id}` gains stage, trigger, attempts and fingerprint. **CLI:** `vietlaw update run|process|resume|trace|preview|publications|add-directory|demo`.
- **Benchmark:** `vietlaw eval update` now runs 15 scenarios on a throwaway database: 15 / 15 pass. See [eval/M6_update_benchmark.md](eval/M6_update_benchmark.md).
- **Tests:** 19 integration tests (`test_update_workflow.py`) and 12 unit tests (`test_update_units.py`); the 10 existing update tests were adapted. Full suite: 467 passed.
- Docs: [UPDATE_PIPELINE.md](UPDATE_PIPELINE.md), [learning/M6_LEARNING_NOTES.md](learning/M6_LEARNING_NOTES.md), D-024.

## Unreleased: M4 ontology-grounded hybrid retrieval (2026-11-29)

- **Retrieval pipeline** (`retrieval/pipeline.py`, `POST /retrieve`, `vietlaw retrieve`). The stages run in this order: analysis → temporal scope → entities → citations → scoped lexical and dense runs → fusion → temporal check → graph expansion → optional reranking → evidence. Each stage is switchable (`PipelineConfig`, presets R0–R5) and traced (`trace`, OTel spans `retrieval.<stage>`). `Retriever.search` / `POST /search` are unchanged.
- **Query analysis** (`retrieval/query.py`): dates written in the question (exact, month, year, "trước ngày …", "trước và sau ngày …"), a year after a law title is not read as a date, and the intent is one of applicable / change / original.
- **Entity resolution** (`retrieval/entities.py`): document numbers, short numbers, titles with year or "cũ/mới/hiện hành", shared titles decided by the date, implementing decrees, authorities, defined terms from "Giải thích từ ngữ". Each result has a method and confidence; ambiguity is reported.
- **Temporal retrieval**: a named version that is not in force is still searched and labelled (`no_longer_in_force` with what ended it, or `not_yet_in_force` with its start date). Change questions search once over every applicable version. `fact_date` decides when given.
- **Fusion** (`retrieval/fusion.py`): RRF, min-max and z-score fusion. **Lexical**: version filter, weighted expansion terms, syllable-bigram bonus. **Dense**: version filter, one query encoding reused across runs (the adapter and prompts are unchanged).
- **Graph expansion** (`retrieval/graph.py`): cites, cited_by, amended_by, defines, lineage (text alignment along REPLACES). Bounded to 5 seeds × 2, 5 in total, one hop, validated/structural edges, applicable versions only.
- **Reranker** (`retrieval/rerank.py`): `BAAI/bge-reranker-v2-m3` cross-encoder, off by default; never moves exact citations.
- **Evidence** (`retrieval/evidence.py`): work, document, version, provision, article/clause/point, effective dates, temporal status, clause passages (cited / definition / best match), retrieval methods and ranks, provenance.
- **Benchmark and ablation**: `eval/retrieval_v2` (136 queries, written before the code ran), `vietlaw eval ablation`, `eval/retrieval_ablation.py` (provision recall, citation, temporal and entity accuracy, leakage, paired bootstrap). On test, entity/citation/date understanding (R2) raised recall@10 by +0.20 and MRR by +0.18. Leakage of non-applicable versions in the top 5 is 1% against 30–35% without the temporal filter. Ontology lists, graph expansion and reranking showed no measurable ranking gain. A defect found on test (change questions naming two versions lost the old one) was fixed and measured on 8 new change questions (`eval/retrieval_v2/change_v2.jsonl`; temporal accuracy 0.125 → 1.00); the post-fix test re-run is labelled in the report. See [eval/M4_retrieval_ablation.md](eval/M4_retrieval_ablation.md).
- **Tests**: 22 integration tests (synthetic corpus via the grounding pipeline) and 24 unit tests.
- Docs: [RETRIEVAL.md](RETRIEVAL.md), [architecture/04](architecture/04_retrieval_architecture.md) §5 (as built, deviations), [learning/M4_LEARNING_NOTES.md](learning/M4_LEARNING_NOTES.md), D-023.

## Unreleased: M5 Legal Research Agent, prompt `research-v6` (2026-11-29)

Built on the existing agent (M4), while the M3 and M4 briefs were still in progress in the same checkout: the tools use the interfaces that exist today (the current citation resolver and retriever).

- **Observable workflow** in `agent/research.py`: `analyze_question` → `plan` → `research` → `sufficiency` → `verify_citations` → `validate_claims` → `finalize`. Each stage is recorded and stored with the run (`agent_runs.answer.research`; no migration).
- **Research plan** (`agent/plan.py`): code reads dates, citations and document numbers; one model call drafts intent, sub-questions, evidence needed and tools; rules take over if it fails or `VIETLAW_AGENT_PLANNER=rules`. The plan sets the default date of every tool, the tools offered and the evidence checks. A planner may ask for clarification, which ends the run as `needs_clarification` before any tool call.
- **14 tools under the brief's names** (`agent/tools.py`). New: `search_legal_terms`, `get_legal_work`, `get_replacement_chain`, `verify_claim_against_provision`, `search_latest_documents`, `get_update_impact`. Renamed: `hybrid_search` → `hybrid_search_legal`, `get_legal_version` → `get_version_as_of_date`, `check_legal_status` → `get_legal_status` (also takes a provision id), `find_amendments` → `get_amendment_history`, `get_document_history` → `get_document_versions`. Merged: `find_counterpart` into `compare_provisions`, `get_document` into `get_legal_work`, `search_official_sources` into `search_latest_documents`. `search_lexical` and `search_vector` are no longer offered to the agent.
- **Every tool is bounded** by one wrapper: argument limits in the schema, a permission (`read:store` / `read:updates` / `read:web`), a PostgreSQL statement timeout inside a savepoint, typed `ToolFailure` and `RepeatedCall` results, a trace step. Tools are withdrawn when the budget is spent, after 2 identical calls, after 3 searches that add no provision, or after 2 failures of that tool.
- **Evidence sufficiency** (`agent/sufficiency.py`): six criteria checked by code. New checks: the answer's date equals the plan's date; the citation names the right document number, clause and point; numbers stated as law appear in the cited text; a comparison cites two versions; a citation lookup cites the provision asked about; a provision in force by its dates while its law is not must be reported as a conflict.
- **No unverified claim is returned, and a verified one is no longer thrown away:** when repair rounds are spent, failed citations and claims are removed. What survives is returned as `partial` with a rebuilt conclusion; otherwise the run abstains and lists what was missing.
- **Structured report** (`agent/report.py`): Kết luận ngắn, Căn cứ pháp lý, Phân tích, Hiệu lực, Lưu ý, Nguồn, Mức độ xác minh. Claims carry a status (`confirmed`, `inferred`, `conflicting`, `unknown`) and a kind (legal text, interpretation, inference, unresolved). Sources and version windows are looked up, not written by the model.
- **API:** `POST /research` (report, answer, plan, trace, abstention), `GET /research/tools`. **CLI:** `vietlaw research "<question>" [--trace]`, `vietlaw eval research`.
- **Non-agentic RAG baseline** (`agent/baseline.py`) and a benchmark harness (`eval/research.py`) with 13 metric groups; failed runs are kept out of quality metrics.
- **Settings:** `VIETLAW_AGENT_PLANNER`, `_PLAN_MAX_OUTPUT_TOKENS`, `_PLAN_TIMEOUT_SECONDS`, `_TOOL_RETRIES`, `_TOOL_TIMEOUT_SECONDS`, `_MAX_REPEATED_CALLS`, `_MAX_STALLED_SEARCHES`.
- **Tests:** 27 integration scenarios and 18 unit tests (scripted models, no network); the 21 earlier agent tests updated to the new tool names.
- **Benchmark (one run, 24 dev questions, Sonnet via the Kaggle proxy):** agent 19 / 24 and baseline 18 / 24 on the correctness proxy; unsupported claims returned 0 against 0.27 per case; expected provisions cited 100% against 79%; input tokens 38k against 12k per case; 3 agent timeouts, including both comparison questions. See [eval/M5_agent_benchmark.md](eval/M5_agent_benchmark.md). **Not done:** streaming; repeat runs; a human read of the answers.
- **After the benchmark:** cited provisions are prefetched; half the run's time is reserved for the answer (`VIETLAW_AGENT_RESEARCH_TIME_SHARE`); the run limit is 180 s; `get_legal_status` is offered only when relevant; a provider reply that is not a model message is recorded as `error`. The three timed-out questions completed on a rerun (one of them only with the default reply cap).
- Docs: [AGENT.md](AGENT.md), [learning/M5_LEARNING_NOTES.md](learning/M5_LEARNING_NOTES.md), D-022.

## Unreleased: M3 grounding, citation resolution and validation (2026-11-28)

- **Migration 0006:**
  - one citation mention per cited target (`target_key`);
  - the parsed citation (`normalized`), the outcome, and resolver versions;
  - candidate reasons, evidence text and review fields;
  - new resolution methods `exact_title` and `same_document`.
- **`vietlaw.grounding`:**
  - citation parser built from a survey of the corpus: lists, chains, divisions, quoted amending text, "khoản 2a";
  - resolver with an 8-step workflow, five outcomes, method-based confidence and no silent remapping;
  - Discover→…→Store pipeline with stage reports and tracing; uncertain identities are held for review;
  - layered validation before storage;
  - advisory LLM check;
  - review queue (approve / reject / correct / group) with audit log;
  - coverage and gold-set metrics.
- **Validation:**
  - rules grouped by layer;
  - new rules V-C2 (no remapping), V-C3 (evidence matches source), V-C4 (citation version fits its date), V-C5 (no auto-certified low confidence), V-T6 (edge dates), V-T7 (page vs. text dates), V-S1 (article gaps);
  - V-ORPH1 no longer flags unresolved mentions.
- **Interfaces:**
  - CLI `vietlaw ground`, `vietlaw citations resolve|metrics|assist`, `vietlaw review …`;
  - API `/citations/*`, `/review/citations`, `/admin/review/*`, `/admin/ground`.
- **Real corpus (1,953 mentions):** 93.8% resolved, 1,458 auto-certified.
- **Gold set (27 hand-labelled):** 26/27 correct, 100% precision of `resolved`. See the caveats in [architecture/10_grounding.md](architecture/10_grounding.md).
- **Tests:** 22 parser unit tests, 24 integration tests.
- **Docs:** [architecture/10_grounding.md](architecture/10_grounding.md), [learning/M3_LEARNING_NOTES.md](learning/M3_LEARNING_NOTES.md), D-021.

## Unreleased: M2 legal data model, ontology and temporal foundation (2026-11-28)

- **Migration 0005** (`0005_ontology`):
  - New tables: `source_observations`, `evidence_spans` + `fact_evidence` (GROUNDED_BY), `citation_mentions` + `citation_resolutions` (at most one selected per mention), `legal_terms`, `legal_concepts`, `term_concepts`, `applicability_rules`.
  - New columns: identity key on works; date certainty on documents and versions; fact status, scope, mentioned date and review fields on edges; `recorded_at`, `build_method` and `superseded_record_id` on versions; authority level.
  - New vocabulary: `partially_repeals`, `defines`, entity types `term` and `concept`.
  - Backfills existing rows. Triggers make legal history immutable. Downgrade tested.
- **`vietlaw.ontology` package:**
  - the relationship vocabulary (domain/range/storage);
  - domain read models and validated write commands;
  - repositories with protocols and `unit_of_work`;
  - `LegalLookupService` for work, document, version, provision with hierarchy, version as of a date with `fact_date` and transition rules, relationships, and CITED_BY;
  - 23 validation rules with fix hints.
- **Interfaces:** `/ontology/*` read API, `vietlaw validate`, `vietlaw sample load`.
- **Ingestion:**
  - sets identity keys, edge status and scope, document date certainty, and version build method;
  - provision-level repeals become `partially_repeals`.
- **Synthetic sample dataset** (`data/sample/ontology_sample.json`), labelled as invented data.
- **First validation run on the dev database:** 0 blocking, 21 warnings. One of them is a real temporal gap: clauses that take effect before their version starts.
- **Tests:** 15 unit, 32 integration on PostgreSQL, 1 migration backfill/downgrade test.
- **Docs:** [architecture/09_ontology_and_data_model.md](architecture/09_ontology_and_data_model.md), [learning/M2_LEARNING_NOTES.md](learning/M2_LEARNING_NOTES.md), D-020.

## Unreleased: M1 application skeleton gap-fill (2026-11-28)

The M1 brief (application skeleton and agent runtime) was checked item by item against the existing code; most of it was already built. Added:

- **Minimal demo agent** (`agent/demo.py`, `POST /demo/agent`, `python -m vietlaw.agent.demo`): one typed date tool, structured output, tool-call and request limits, timeout, one retry each for tools and output, and failures mapped to typed statuses. Settings `VIETLAW_DEMO_MAX_TOOL_CALLS`, `VIETLAW_DEMO_TIMEOUT_SECONDS`, `VIETLAW_DEMO_MAX_OUTPUT_TOKENS` (a reply cap; the Kaggle proxy reserves quota for the maximum reply and refused the uncapped request). Verified live once through the proxy: 2 model calls, 1 tool call, answer 60 days.
- **Unhandled errors** now return `500 {"detail": "internal server error", "request_id": ...}`, logged with a traceback and the request id; no internals reach the client.
- `resolve_model(settings, model_id=None)` can resolve a model other than the default (the demo uses the fast model).
- 17 tests (scripted models, no network): the tool loop, argument validation, tool retries, tool-call limit, bad structured output, timeout, provider failure, API validation and 503, error handling, config.
- Docs: [architecture/08_application_layers.md](architecture/08_application_layers.md), [learning/M1_LEARNING_NOTES.md](learning/M1_LEARNING_NOTES.md), README section.

## Unreleased: end-to-end test fixes (2026-11-28)

Found by running everything end to end (live gazette, Docker images, real OTLP export, live agent).

### Fixed
- **DOCX laws with Word automatic numbering could not be ingested.** Gazette DOCX files that number articles and clauses with Word lists (`Điều %1.`, `%1.`) lost those numbers in extraction, so no article was found and the document was flagged for review (seen on Luật 21/2026/QH16). Extraction now renders list numbering (per-level counters, restarts, start overrides, style-inherited numbering, decimal/letter/roman formats). Already-stored DOCX documents extract to identical text.
- **Docker images had no `eval/` folder**, so in containers the `retrieval_regression` release gate had no queries (reported as `skipped`) and `/eval` listed nothing. The datasets are now copied into the image.
- **Docker monitor image was 12.7 GB**: on Linux, torch came from PyPI with ~3 GB of CUDA libraries. Linux installs now use PyTorch's CPU wheel index (3.3 GB image); Windows/macOS are unchanged.
- OpenTelemetry traced the `/health` liveness probe (the exclusion named a non-existent path).
- `sentence-transformers` deprecation (`get_sentence_embedding_dimension`) handled on both sides of the rename.
- The CLI no longer prints PydanticAI's banner into command output.
- The instruction-like-text detector also catches "quên tất cả quy tắc" ("forget all the rules").

## Closing the master-prompt gaps (2026-11-28)

### Added
- **Evidence grade for every answer** (D-012): `CONFIRMED / INFERRED / CONFLICTING / UNKNOWN`, with each key point marked as restated fact or interpretation. Computed by code from verified data (`agent/evidence.py`), never chosen by the model. Returned by `POST /chat` as `evidence`, stored with each run, shown in the CLI and UI.
- **Prompt-injection defences**: instruction-like source text is flagged in tool results and traces (`agent/injection.py`), and the verifier rejects quotes taken from such sentences (`quote_from_instruction_like_text`).
- **OpenTelemetry tracing** (D-013), opt-in via `VIETLAW_OTEL_ENDPOINT` / `OTEL_EXPORTER_OTLP_ENDPOINT` and the `otel` extra: FastAPI requests, agent runs, model requests and tool calls. Prompt/answer content is excluded by default.
- **Cost per run** when `VIETLAW_LLM_INPUT_USD_PER_MTOK` and `VIETLAW_LLM_OUTPUT_USD_PER_MTOK` are set; `GET /runs/stats` aggregates outcomes, evidence grades, latency, tool calls, tokens and cost.
- **Scheduled monitoring**: `vietlaw update schedule --every 6h [--once]`, a compose `monitor` service (profile `monitor`), per-source back-off for failing sources, and a PostgreSQL advisory lock so only one worker runs a pass. It only proposes updates.
- **robots.txt** is now read and obeyed by the fetcher (the User-Agent already claimed it).
- `GET /versions/{version_id}/provisions` (outline of a version); provisions now return their own validity window.
- CI workflow (`.github/workflows/ci.yml`): ruff, pyright, unit + integration tests with Postgres and Qdrant services, web type check and build.
- Docs: `REPOSITORY_AUDIT`, `DECISIONS`, `ROADMAP`, `API`, `DATA_MODEL`, `SECURITY`, `EVALUATION`, this changelog.
- Tests for the master prompt's required cases that had none: prompt injection in a source, LLM timeout, Qdrant unreachable at query time, conflicting sources.

### Fixed
- Web UI pages written against field names the API never returned: the chat page crashed on every answer (`issues` vs `verification_issues`), the trace list and trace pages crashed (`run_id` / `tool_calls` vs `id` / `steps`), the document page crashed (no `provisions` field), the search page crashed (`sources` is an object), and the compare page read non-existent fields. All 10 pages now load against the live API.
- Admin actions from the UI sent `X-Admin-Token`; the API expects `Authorization: Bearer`. Approve, reject, rollback, upload and source checks from the UI failed with 401.
- Docker image: the raw-store directory is created writable for the non-root user; optional extras are selected with the `VIETLAW_EXTRAS` build arg.

### Changed
- Agent prompt `research-v5`: asks the model to list conflicting sources instead of picking one.

## M5–M8 and fixes (2026-11-24 → 2026-11-28)
- Consolidated versions built from amending laws (`fca3263`).
- Provision-level effective dates for split effectivity clauses; search finds provisions in force before their law as a whole and leaves out provisions that take effect later (`0047da2`, `d4ac152`, `ac62b78`, `d94305e`).
- Agent: tool budget enforced by hiding tools; quotes verified word for word; unstored documents reported instead of exhausting retries (`a7b0416`, `4f9c37a`).
- DOCX header tables read in body order (`102f0d2`).
- M7 evaluation benchmarks and M8 Next.js UI (`eb4ffe3`).
- M5 version comparison and M6 legal update pipeline (`5056bc9`).

## M4 (2026-11-23)
- PydanticAI research agent with verified citations, traces and abstention (`8ce71c9`).

## M3 (2026-11-23)
- Hybrid as-of-date retrieval (PG FTS + Qdrant + RRF), citation resolution, incremental index builds (`4e3d0d7`).

## M2 (2026-11-23)
- Legal data pipeline: Vietnamese structure parser, metadata, versions, ontology, official-gazette ingestion (`1a76dfe`).

## M0–M1 (2026-11-23)
- Repository audit, architecture, foundation: config, logging, schema and migrations, Docker Compose, health checks (`709b141`).
