# Roadmap

> **v2 (approved 2026-11-28):** an ontology-first re-plan, v2-M1…v2-M8, is in [roadmap/ROADMAP_V2.md](roadmap/ROADMAP_V2.md). It folds in R5 (as v2-M1) and R6 (as v2-M4). It was approved on 2026-11-28 (D-016); this R-track stays the record of what was done.

The original milestones M0–M8 are done; their record is [PROJECT_PLAN.md](PROJECT_PLAN.md). This roadmap covers the gaps found when the repository was re-audited against the master prompt ([REPOSITORY_AUDIT.md](REPOSITORY_AUDIT.md) §5). Each milestone is small, ends with tests run and reported, and pauses for review.

Order is by risk: first protect what exists, then fix correctness gaps, then widen coverage.

**Status (2026-11-28, end of day):** R0, R2, R3, R4, R7 and R8 are done; R1 is done except the remote (the workflow file exists, but the repository has no remote to run it on). R5 and R6 remain. See [CHANGELOG.md](CHANGELOG.md).

| # | Milestone | Why now | Exit criteria |
| --- | --- | --- | --- |
| R0 ✅ | **Land the consolidation work** (uncommitted amendment → consolidated version) | It changes `resolve_version`, which every temporal answer uses; other temporal work would conflict with it. | Reviewed, full suite green, committed on its own. `docs/COMPARISON.md` / `docs/UPDATE_PIPELINE.md` describe it. |
| R1 ◐ | **Safety net**: git remote + CI (ruff, pyright, unit tests; integration tests with Postgres/Qdrant service containers) | Today no check runs unless someone runs it. | CI green on a PR. |
| R2 ✅ | **Missing required tests** from master prompt §16 | Cheap, and they protect R3/R4. | Deterministic tests for: prompt injection inside a source document (agent must not follow it, must not cite it as applicable); LLM timeout → `timeout` run recorded; Qdrant down at query time → lexical-only with `degraded`; conflicting sources reach the answer. |
| R3 ✅ | **Answer taxonomy** (decision D-012) | Master prompt §12: separate confirmed facts, inference, assumptions, conflicts. | Per-claim `support`, answer-level `conflicts`; verifier checks `confirmed` claims; UI shows them; agent eval scores them. Needs sign-off on D-012 first. |
| R4 ✅ | **Observability** (decision D-013) | Master prompt §7 and §15 (latency, cost). | OTel spans for API, agent runs and tool calls when an OTLP endpoint is configured; token usage and cost per run stored and shown on `/runs`. |
| R5 | **Bigger, blinder benchmark** | 21 scorable queries per split cannot rank retrieval methods. | ≥150 queries written before running the system on them, frozen test split, per-category confidence intervals in the report. |
| R6 | **Second source: vbpl.vn** (consolidated texts, validity status) | Status and consolidated text from a second official source; enables cross-source conflict detection. | Adapter on `PoliteFetcher` with allowlist; site access policy checked and recorded; ingestion tests on saved fixtures. |
| R7 ✅ | **Scheduled monitoring** | Master prompt §13 step 1. | A scheduled run of the monitor (cron container or APScheduler in a worker), idempotent, proposals still need approval. |
| R8 ✅ | **Docs to the master prompt's list** | Rule 8. | `API.md`, `DATA_MODEL.md`, `SECURITY.md`, `EVALUATION.md` (living), `CHANGELOG.md`. Some can be written alongside R1–R4. |
| Later | Reranking (only if R5 shows a gap), LLM-assisted relationship extraction with its own eval set, transition rules, fine-tuned vs base embedding ablation (needs a real checkpoint), deployment. | Measured need first. | — |

## Not planned

- Multi-agent orchestration: no measured need.
- Graph database: see D-005.
- Fine-tuning inside ingestion: forbidden by design (master prompt §14).
