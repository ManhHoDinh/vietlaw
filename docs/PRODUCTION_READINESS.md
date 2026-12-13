# Production-readiness checklist

Reviewed 2026-11-29. **Verdict: not production-ready.** It is a reproducible, locally verified system with honest gaps. Each row says what the evidence is; "none" means the claim cannot be made.

Legend: ✅ done with evidence · ◐ partly · ❌ not done.

## Summary

| Area | State | Blocking a real launch? |
| --- | --- | --- |
| Architecture | ✅ | No |
| Data integrity | ◐ | Yes, for legal use: known data defects, no legal review |
| Reliability | ◐ | Yes: single host, no alerting, no load test |
| Security | ◐ | Yes for anything shared: no user accounts |
| Observability | ◐ | Yes: no alerts |
| API | ✅ | No |
| Database migrations | ✅ | No |
| Configuration and secrets | ◐ | No for one host; no rotation |
| Error handling | ✅ | No |
| Performance, latency, cost | ◐ | Unknown under load |
| Testing | ✅ | No |
| Deployment | ◐ | Yes: never deployed, CI never run |

## Checklist

### Architecture

| | Item | Evidence |
| --- | --- | --- |
| ✅ | Module boundaries with one direction of dependency; API and CLI hold no business logic | [ARCHITECTURE.md](ARCHITECTURE.md) §2 |
| ✅ | Decisions recorded with reasons (D-001 … D-025) | [DECISIONS.md](DECISIONS.md) |
| ✅ | Stateless API process; all state in PostgreSQL, Qdrant and one volume | compose files |
| ◐ | Horizontal scaling | One worker assumed; the rate limiter is per process |

### Data integrity

| | Item | Evidence |
| --- | --- | --- |
| ✅ | Legal history cannot be edited | Database triggers (migration 0005), tested |
| ✅ | 23 integrity rules; 0 blocking on the real data | `vietlaw validate`: 0 blocking, 22 warnings |
| ✅ | Raw source files content-addressed, with URL and hash | `ingest/raw_store.py`; demo 4 |
| ✅ | Index and store stay consistent | `consistency` release gate; `check_consistency` tests |
| ◐ | Extracted relationships complete | Recall 72.7% (8 of 11) against gold; three known missing |
| ❌ | Legal content reviewed by a lawyer | None |
| ❌ | Consolidated versions compared with official consolidated texts | None |

### Reliability

| | Item | Evidence |
| --- | --- | --- |
| ✅ | Update pipeline: idempotent events, retries, dead letter, resume, rollback | 15 / 15 scenarios; `tests/integration/test_update_workflow.py` |
| ✅ | Degraded modes: no vector store → lexical-only with a note; planner failure → rule plan | `tests/integration/test_retrieval.py`, agent tests |
| ✅ | Agent bounded: tool, time and token budgets; abstains rather than guesses | Config and tests; recorded traces |
| ✅ | Backup and restore procedure, drilled once | [DEPLOYMENT.md](DEPLOYMENT.md) §6 |
| ◐ | Graceful shutdown | uvicorn grace period set (20 s); an agent run can be longer and is cut |
| ❌ | High availability, failover | One host |
| ❌ | Load or soak test | None |
| ❌ | Qdrant snapshot restore drilled | Not drilled; the index is rebuildable |
| ❌ | Automated, off-site backups | Script only |

### Security

| | Item | Evidence |
| --- | --- | --- |
| ✅ | Source text treated as data; tools read-only; no SQL or URL arguments | [SECURITY.md](SECURITY.md) |
| ✅ | Citations verified by code; planted instructions cannot become evidence | Fault injection 229 / 229; injection tests |
| ✅ | Admin endpoints behind a constant-time bearer check; refused in prod without a strong token | Tests |
| ✅ | Rate limits, body-size cap, security headers | `tests/unit/test_api_security.py`; observed through the proxy |
| ✅ | SSRF guards on fetching: allowlist per hop, HTTPS only, size and time caps, robots.txt | `tests/unit/test_congbao.py` |
| ✅ | Python dependencies audited, clean | `pip-audit`, 2026-11-29 |
| ◐ | Web dependencies | PostCSS advisory via Next.js 15, build-time; accepted |
| ◐ | Prompt-injection detection | Keyword heuristic; missed one of the recorded examples (the verifier still held) |
| ❌ | User accounts, per-user authorisation and audit identity | None |
| ❌ | Least-privilege database roles | One role |
| ❌ | Image scanning, digest pinning, secret rotation | None |
| ❌ | Retention and deletion for stored questions | None |
| ❌ | External security review | None |

### Observability

| | Item | Evidence |
| --- | --- | --- |
| ✅ | Structured JSON logs with a request id on every line and response | `logs.py`, `api/main.py` |
| ✅ | Liveness and per-component readiness | `GET /health`, `/health/ready`; tests |
| ✅ | Full agent trace and update trace stored and exportable, redacted on export | `vietlaw trace`, `update trace` |
| ✅ | Optional OpenTelemetry spans; content excluded by default | `observability.py`, tests |
| ◐ | Cost tracking | Tokens always; USD only when prices are configured (they were not for the gateway used) |
| ❌ | Metrics endpoint, dashboards, alert rules | None |

### API

| | Item | Evidence |
| --- | --- | --- |
| ✅ | Typed request and response models; length limits on every text input | `api/*.py`, OpenAPI at `/docs` |
| ✅ | Errors: 4xx for known failures, generic 500 with request id otherwise | `tests/unit/test_error_handling.py` |
| ◐ | Versioning | No `/v1` prefix; breaking changes would break clients |
| ❌ | Pagination on list endpoints reviewed for large data | Not reviewed |

### Database migrations

| | Item | Evidence |
| --- | --- | --- |
| ✅ | One head; upgrade from empty; no drift against models; downgrade to base; upgrade again | Run locally 2026-11-29; in CI |
| ✅ | Migrations run before the API starts | `migrate` service |
| ◐ | Zero-downtime discipline | 0005–0008 are additive; no written rule enforced by tooling |

### Configuration and secrets

| | Item | Evidence |
| --- | --- | --- |
| ✅ | All configuration from the environment, typed and validated at start | `config.py`, tests |
| ✅ | Secrets never logged or shown in `repr` | `tests/unit/test_config.py` |
| ✅ | `.env` files ignored; examples hold no values | `.gitignore` |
| ◐ | Secret storage | Environment variables on the host |

### Performance, latency, cost

| | Item | Evidence |
| --- | --- | --- |
| ✅ | Retrieval latency measured | p50 466 ms, p95 775 ms, 28 queries, one machine |
| ✅ | Agent latency and tokens measured | p50 33.9 s, p95 127 s; 47k in / 4.3k out per question |
| ◐ | Cost per question | About $0.12, inferred from gateway quota, not from a bill |
| ❌ | Throughput, concurrency, memory | None |
| ❌ | Behaviour at 10× or 100× corpus size | None |

### Testing

| | Item | Evidence |
| --- | --- | --- |
| ✅ | 590 tests pass; none skipped | `uv run pytest`, 2026-11-29 |
| ✅ | Strict type checking and lint clean | `pyright`, `ruff` |
| ✅ | Integration tests against real PostgreSQL and Qdrant | `tests/integration/` |
| ✅ | No test calls an LLM; scripted models | Test fixtures |
| ✅ | Regression gate on 62 metrics | `vietlaw quality gate`: 0 failing |
| ◐ | Agent quality regression | Not in the baseline; one incomplete held-out run |
| ❌ | Coverage measured | Not measured |
| ❌ | UI tests | Type-check and build only |

### Deployment

| | Item | Evidence |
| --- | --- | --- |
| ✅ | Reproducible images; locked dependencies; non-root users | `Dockerfile`, `web/Dockerfile`, `uv.lock` |
| ✅ | Production-style stack starts from an empty database and passes a smoke test | Local run, 2026-11-29 |
| ✅ | Rollback paths documented for code, legal update, index and data | [DEPLOYMENT.md](DEPLOYMENT.md) §7 |
| ◐ | CI pipeline | Written; **never executed** (no remote) |
| ❌ | Deployed to a host; TLS issuance; DNS | None |
| ❌ | Staging environment | None |

## What it would take

In order: push to a remote and get CI green; deploy to one host and run the smoke test there; add an external uptime probe and a backup schedule; add user accounts or proxy authentication; set a retention policy for stored questions; have a lawyer review a sample of answers and the consolidated texts; run a load test. Until the legal review, the system should stay labelled as research.
