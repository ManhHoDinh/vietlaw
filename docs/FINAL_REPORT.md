# M8 final report

Date: 2026-11-29. Branch `feat/close-master-prompt-gaps`, nothing committed. Every result below was produced on one developer machine (Windows 11, Docker Desktop) on 2026-11-29; the portfolio documents were finished on 2026-11-30. Open items are in section 4.

## 1. Final checks (actual results)

| Check | Command | Result |
| --- | --- | --- |
| Lint | `uv run ruff check .` | Pass. Was failing at the start of M8 (115 findings); fixed |
| Format | `uv run ruff format --check .` | Pass, 247 files. Was failing (3 files) |
| Types | `uv run pyright` (strict) | 0 errors. Was failing (10 errors) |
| Tests | `uv run pytest` | **590 passed, 0 skipped**, 380 s (577 before M8, 13 new security tests) |
| Migrations | upgrade → `alembic check` → downgrade base → upgrade, scratch database | Pass, one head (`0008_feedback`), no drift |
| Update scenarios | `uv run vietlaw eval update` | 15 / 15 |
| Ontology rules | `uv run vietlaw validate` | 0 blocking, 22 warnings (known, see [ONTOLOGY.md](ONTOLOGY.md)) |
| Benchmark integrity | `uv run vietlaw quality check` | 0 problems, 0 leaks into the held-out split, 9 overlaps among older files |
| Regression gate | `uv run vietlaw quality gate` on the dev run | 62 metrics, 0 failing |
| Python dependencies | `pip-audit` over the lock file, all extras | No known vulnerabilities |
| Web dependencies | `npm audit --omit=dev` | 2 findings (PostCSS via Next.js 15, build-time); accepted, documented |
| Web | `npx tsc --noEmit`; `next build` inside the image | Pass |
| Images | `docker compose … build` | API 741 MB, web 307 MB |
| Production-style stack | `up -d --wait` on an empty database, `scripts/smoke.sh` through the proxy | Pass: migrated to 0008, API and UI healthy, admin without token → 401, 11th `/chat` call in a minute → 429 |
| Backup / restore | `scripts/backup.sh`, simulated loss, `scripts/restore.sh` | Lost rows restored; two script bugs found and fixed. Qdrant snapshot restore not drilled |

**Not run:** the GitHub Actions workflow (no remote), any public deployment, any load test, any new LLM run (the daily model quota was spent before M8 started: $0.07 left).

## 2. What M8 added

- **Security:** `api/security.py` (per-client rate limits, 1 MB JSON cap, security headers, optional access token), production configuration guards in `config.py`, trusted-proxy handling, tests. Review written up in [SECURITY.md](SECURITY.md).
- **Deployment:** `deploy/docker-compose.prod.yml`, `deploy/Caddyfile`, `deploy/.env.prod.example`, `web/Dockerfile`, `scripts/backup.sh`, `restore.sh`, `smoke.sh`; [DEPLOYMENT.md](DEPLOYMENT.md).
- **CI/CD:** `.github/workflows/ci.yml` with five jobs; images are published only after all checks pass.
- **Docs:** README rewritten (20 sections); new [ARCHITECTURE.md](ARCHITECTURE.md) (as built, five diagrams), [ONTOLOGY.md](ONTOLOGY.md), [DEPLOYMENT.md](DEPLOYMENT.md), [LIMITATIONS.md](LIMITATIONS.md); `UPDATE.md` renamed [UPDATE_PIPELINE.md](UPDATE_PIPELINE.md); SECURITY.md extended.
- **Demos (real output captured):** `docs/demo/recorded/` (agent traces for demos 1, 2 and 6, plus a prompt-injection run and an abstention), `docs/demo/output/` (demo 3 comparison, demo 4 citation graph, demo 5 update with retry and rollback), `scripts/citation_trace.py`.
- **Demo script:** [demo/DEMO_SCRIPT.md](demo/DEMO_SCRIPT.md), six scenarios tied to the captured output.
- **Portfolio writing:** [portfolio/TECHNICAL_WRITEUP.md](portfolio/TECHNICAL_WRITEUP.md), [portfolio/PROJECT_DESCRIPTION.md](portfolio/PROJECT_DESCRIPTION.md) (descriptions, resume bullets, lines to avoid), [portfolio/INTERVIEW_PREP.md](portfolio/INTERVIEW_PREP.md).
- **Readiness:** [PRODUCTION_READINESS.md](PRODUCTION_READINESS.md), verdict: not production-ready. `LICENSE` (MIT) added.
- **Portfolio visuals:** `docs/portfolio/charts/` (drawn from the stored ablation results by `scripts/make_charts.py`), `docs/portfolio/screenshots/` (four UI pages on the real corpus).

## 3. Review findings

| Area | Verdict | Main open issue |
| --- | --- | --- |
| Architecture | Sound for one host and one developer | Single process; in-memory rate limiter |
| Code quality | Lint, strict types and tests green | `scripts/` is linted but not type-checked |
| Reliability | Update pipeline: retries, resume, rollback tested on synthetic scenarios | No load test; no alerting |
| Legal data correctness | 0 blocking violations | 3 missing relationships; a number does not always pin its work |
| Temporal correctness | 21 / 21 version resolutions | 4 clauses of 24/2026/QH16 invisible for two months of 2027 (V-T2) |
| Citation correctness | Verifier caught 229 / 229 injected faults, 0 false alarms | Proves grounding, not legal correctness; no lawyer review |
| Security | Mitigations added and tested | No user accounts; one database role; no image scan |
| Evaluation validity | Held-out discipline kept | Small, single-author; agent run incomplete (6 of 28 lost to quota) |
| Documentation | Written and cross-linked; 0 broken relative links | Three M7-era docs read but not rewritten (below) |
| Portfolio quality | Every claim has a measured source; a "lines to avoid" list is included | No live demo recording; no public URL |

## 4. Open items

1. **Commit and push.** Nothing from M2–M8 is committed, and there is no git remote. Until a push, CI has never run and the `publish` job is untested.
2. **Live re-runs** once the model quota allows: demos 1, 2 and 6 (their output here is recorded from real runs on 2026-11-29), and the six unanswered held-out questions (`vietlaw quality answers --split test --ids amb-03,ins-02,ins-03,con-02,con-03,oos-02`).
3. **Docs only lightly touched in M8:** `EVALUATION.md`, `AGENT.md` and `DATA_MODEL.md` were read and found current through M7, not rewritten; `RETRIEVAL.md` had one stale line ("no reranker yet"), now corrected.
4. **The licence holder name** in `LICENSE` is the git user name; change it if the copyright holder should be written differently.
5. **Engineering follow-ups** (none started): the list in the [README roadmap](../README.md#18-future-roadmap).

## 5. Portfolio checklist

| | Item | Where |
| --- | --- | --- |
| ✅ | Deployable application, verified locally | [DEPLOYMENT.md](DEPLOYMENT.md) |
| ✅ | Reproducible environment (locked dependencies, compose, migrations) | `uv.lock`, `docker-compose.yml`, `deploy/` |
| ◐ | CI/CD | Written; never run (no remote) |
| ✅ | README with the 20 sections | [../README.md](../README.md) |
| ✅ | ARCHITECTURE, DATA_MODEL, ONTOLOGY, RETRIEVAL, AGENT, UPDATE_PIPELINE, EVALUATION, SECURITY, DEPLOYMENT, LIMITATIONS | `docs/` |
| ✅ | Six demo scenarios with real output | [demo/DEMO_SCRIPT.md](demo/DEMO_SCRIPT.md) |
| ◐ | Demos 1, 2, 6 live | Recorded runs; re-run needs model quota |
| ✅ | Evaluation report and ablation results | [eval/M7_evaluation_and_ablation.md](eval/M7_evaluation_and_ablation.md) |
| ✅ | Architecture, ontology, retrieval, agent and update diagrams | [ARCHITECTURE.md](ARCHITECTURE.md), [ONTOLOGY.md](ONTOLOGY.md) |
| ✅ | Evaluation charts | `docs/portfolio/charts/` |
| ◐ | Screenshots | Four pages; chat, search and compare pages not captured |
| ✅ | Short description, technical write-up, resume bullets | `docs/portfolio/` |
| ✅ | Interview preparation notes | [portfolio/INTERVIEW_PREP.md](portfolio/INTERVIEW_PREP.md) |
| ✅ | Limitations and roadmap | [LIMITATIONS.md](LIMITATIONS.md), README §18 |
| ❌ | Public repository URL and a hosted demo | Needs a remote and a host |
| ❌ | A recorded walkthrough video | Not made |
| ❌ | Legal review of sample answers | Not done |
