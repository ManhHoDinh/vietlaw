# Changelog

Reconstructed from git history for releases before 2026-11-28; newest first. The project has not been tagged, so entries are grouped by milestone.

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
