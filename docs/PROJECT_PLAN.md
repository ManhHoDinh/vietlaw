# VietLaw Agent — Project Plan

Built from the PRD milestones M0–M8 and the M0 audit. Each milestone ends with tests passing and a short verification note.

## Seed corpus (proposed)

Start narrow so temporal features can be tested end-to-end on real amendment chains:

| Legal work | Why |
| --- | --- |
| Bộ luật Lao động 2012 (10/2012/QH13) → 2019 (45/2019/QH14) | UC1 (annual leave) and UC3/UC4 old-vs-new; clean replacement at 01/01/2021. |
| Luật Bảo hiểm xã hội 2014 (58/2014/QH13) → 2024 (41/2024/QH15) | UC2 latest-law; future-effective-date trap (promulgated 2024, effective 01/07/2025). |
| One decree implementing the Labour Code (e.g. Nghị định 145/2020/NĐ-CP) | IMPLEMENTS relationship, multi-document answers. |
| One amending law with partial amendments | AMENDS at Khoản/Điểm level, consolidated-version building. Luật 24/2026/QH16 is stored; the laws it amends are not, so consolidation is tested on synthetic laws. |

Documents are loaded from official portals (vbpl.vn / congbao.chinhphu.vn) or manual upload, keeping the raw file and source URL.

## Milestones

| # | Deliverable | Exit criteria |
| --- | --- | --- |
| M0 | Audit, architecture, plan | Done: `docs/M0_REPOSITORY_AUDIT.md`, `docs/ARCHITECTURE.md`, this file. |
| M1 | Repo skeleton: `uv` project, config (pydantic-settings), structured logging, SQLAlchemy models + Alembic migration for the §9 data model, Docker Compose (Postgres, Qdrant, API), health endpoint, CI-style `make check` (ruff, pyright, pytest). | `docker compose up` gives healthy API/PG/Qdrant; migration applies; tests green. |
| M2 | Parser for Vietnamese legal structure (Chương/Mục/Điều/Khoản/Điểm), metadata extraction, hashing, provenance, work/document/version builder, manual upload + one source adapter. | Done: seed corpus ingested (5 documents, 5,016 provisions); golden tests on real text; re-ingest is a no-op. See `docs/INGESTION.md`. |
| M3 | EmbeddingService, Qdrant indexer with embedding cache, PG FTS, RRF hybrid, citation resolver, as-of temporal filter, `/search` API. | Done: hybrid hit@5 0.93 and exact citations 4/4 on the 30-query smoke set; incremental rebuild reuses all embeddings. See `docs/RETRIEVAL.md`, `docs/eval/M3_retrieval_baseline.md`. |
| M4 | PydanticAI research agent, 12 tools, `LegalAnswer` schema, verifier, abstention, traces persisted, `/chat` API. | Built and tested with a scripted model (verifier, repairs, abstention, limits, traces). Live demo: 7/7 on the demo set after four fix-and-rerun rounds on those same questions, through the Kaggle Model Proxy. See `docs/AGENT.md`. |
| M5 | Version resolver evidence, provision alignment across versions, diff + change classification, `/compare` API. | Done: resolver returns evidence, uncertainties and the law that applied instead; alignment 30/30 on a hand-checked (not blind) gold set; UC3/UC4 pass with a scripted model and in the live demo run (see `docs/AGENT.md` for its limits). See `docs/COMPARISON.md`. |
| M6 | Source monitor, change detection, update job state machine, impact analysis, staged index, regression gates, approval, alias release/rollback. | Done: propose (dry run in a savepoint), approve (gates re-run, alias swap), reject, rollback (alias back, versions reopened, new version kept as draft); API under `/updates`, `/admin/updates`, CLI `vietlaw update`; 9 integration tests on synthetic laws (only new chunks embedded); `docs/UPDATE_PIPELINE.md`. Live gazette check (2026-11-28): the first pass failed on a DOCX whose header table was read after the body (fixed: tables now read in body order); re-run, Luật 24/2026/QH16 was proposed with all five gates passing and only its 3 new chunks embedded (992 reused). Approved by a human reviewer and released the same day (idx-20261128041602728). Consolidation of amending laws into new versions of the amended law (`ingest/consolidate.py`) runs in the same dry run, is listed in the impact report, and is undone by rollback. |
| M7 | Versioned eval dataset (12 categories, dev/test split), retrieval/agent/update benchmarks, ablations: lexical vs dense vs hybrid; base vs fine-tuned embedding (if a real checkpoint exists). | Done: `eval/benchmark_v1_{dev,test}.jsonl` (48 queries, 12 categories, disjoint splits), `vietlaw eval update`, `GET /eval/{datasets,runs}`, and `docs/eval/M7_evaluation_report.md`. Live agent on the benchmark: 18/24 held-out test, 17/24 dev; after fixes for quoting and the tool budget, the dev failures re-run went to 22/24 (not a fresh measurement). |
| M8 | Next.js UI (10 pages), README, diagrams, demo scripts, known limitations, security notes. | Done: Next.js App Router UI (`web/`) with all 10 PRD pages, updated `README.md` & docs. |

After M8, the repository was re-audited against the master prompt and its gaps closed; see [ROADMAP.md](ROADMAP.md) and [CHANGELOG.md](CHANGELOG.md).

## Working rules

- `D:\Meddies\meddies-embedding` is read-only for this project (AC-1).
- No performance or quality claims without measurements (NFR-3).
- Production index release always goes through staging + gates + human approval (AC-4, AC-5).
