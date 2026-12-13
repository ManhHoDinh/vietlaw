# Deployment

How to run VietLaw outside a development checkout: what gets deployed, how to configure it, how to check it, and how to back up, restore and roll back.

**What has been verified, and what has not.** The production-style stack below was built and started on a developer machine (Docker Desktop, Windows 11) on 2026-11-29: migrations ran on an empty database, the API and UI came up healthy behind the proxy, the smoke test passed, and a backup → data loss → restore drill returned the lost rows. It has **not** been deployed to a public host, has not served real traffic, and has not been load-tested. See [PRODUCTION_READINESS.md](PRODUCTION_READINESS.md) for the full list.

## 1. What is deployed

```mermaid
flowchart LR
  user([Browser / API client]) -->|80 / 443| proxy[Caddy<br/>TLS, /api → API, / → UI]
  subgraph host[One host, one compose project]
    proxy --> web[web<br/>Next.js standalone]
    proxy --> api[api<br/>FastAPI + uvicorn]
    migrate[migrate<br/>alembic upgrade head<br/>runs once, then exits] --> pg
    api --> pg[(postgres 16<br/>source of truth)]
    api --> qd[(qdrant<br/>derived vector index)]
    api --> raw[(raw_store volume<br/>original source files)]
    monitor[monitor<br/>optional profile<br/>proposes updates only] --> pg & qd & raw
  end
  api -->|HTTPS| llm[LLM provider]
```

Only the proxy publishes a port. PostgreSQL and Qdrant are reachable only on the compose network.

| Service | Image | State | Notes |
| --- | --- | --- | --- |
| `proxy` | `caddy:2.10-alpine` | certificates (`caddy_data`) | One origin for UI and API; automatic TLS when `SITE_ADDRESS` is a domain |
| `web` | `web/Dockerfile` (307 MB) | none | `NEXT_PUBLIC_API_BASE_URL=/api` is compiled in |
| `api` | `Dockerfile` (741 MB with `agent otel`) | none of its own | Runs as uid 10001; one uvicorn worker |
| `migrate` | same as `api` | — | The API starts only after it exits 0 |
| `postgres` | `postgres:16.6-bookworm` | `postgres_data` | **Back this up** |
| `qdrant` | `qdrant/qdrant:v1.20.0` | `qdrant_data`, `qdrant_snapshots` | Rebuildable from PostgreSQL |
| `monitor` | `Dockerfile` with `embed` (about 3.3 GB) | — | `--profile monitor`; never approves anything |

## 2. Hosting choice

One small virtual machine running Docker Compose.

| Option | Monthly cost (order of magnitude) | Verdict |
| --- | --- | --- |
| **One VM, 2 vCPU / 4 GB, compose** | about the price of a small VPS | **Chosen.** The system is a modular monolith with two stateful stores and no traffic; one host keeps PostgreSQL, Qdrant and the raw store on local volumes and makes backup one script. More memory if the `embed` extra runs in the API (not measured) |
| Managed PostgreSQL + Qdrant Cloud + a container platform | several times more, three vendors | Not justified without users. The code needs no change to move there: every dependency is a URL in the environment |
| Kubernetes | more again, plus operations time | Solves problems this project does not have (many services, autoscaling) |
| Serverless functions | low | An agent run takes 30–180 s and the embedding model has to stay loaded in memory: a poor fit |

The costs are estimates from public price lists, not bills: nothing has been rented.

## 3. Configuration

Everything is an environment variable (`src/vietlaw/config.py`); nothing is read from files inside the image.

1. Copy `deploy/.env.prod.example` to `deploy/.env.prod` (gitignored) and fill it in. Generate each secret with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
2. Compose refuses to start when `POSTGRES_PASSWORD`, `QDRANT_API_KEY` or `VIETLAW_ADMIN_API_TOKEN` is empty.
3. With `VIETLAW_ENV=prod` (set by the overlay) the API refuses to start when the admin token is missing or shorter than 24 characters, when the database URL still has the development password, or when CORS allows `*`.

| Variable | Purpose |
| --- | --- |
| `POSTGRES_PASSWORD`, `QDRANT_API_KEY` | Store credentials |
| `VIETLAW_ADMIN_API_TOKEN` | Bearer token for every `/admin/*` endpoint |
| `VIETLAW_API_ACCESS_TOKEN` | Optional token for `/chat`, `/research`, `/demo/agent`, `/runs`, traces (API clients) |
| `SITE_ADDRESS`, `PUBLIC_ORIGIN`, `PROXY_BIND`, `PROXY_TLS_BIND` | Proxy address, CORS origin, host ports |
| `ANTHROPIC_API_KEY` or `VIETLAW_LLM_BASE_URL` + `VIETLAW_LLM_API_KEY` | LLM provider |
| `VIETLAW_RATE_LIMIT_LLM_PER_MINUTE` | Per-client cap on requests that spend model budget (default 10) |
| `VIETLAW_EXTRAS` | Image contents: `agent otel` (default, lexical-only search) or `agent embed otel` (hybrid search) |
| `VIETLAW_API_IMAGE`, `VIETLAW_WEB_IMAGE` | Run registry images by tag instead of building |

**Search quality depends on `VIETLAW_EXTRAS`.** The default image has no embedding runtime, so `/search` and `/retrieve` answer from lexical search only and say so in `degraded`. Every retrieval number in [EVALUATION.md](EVALUATION.md) was measured with the embedding model loaded. For the measured behaviour, build with `VIETLAW_EXTRAS="agent embed otel"` and size the host for the model in memory (not measured in a container; the image grows to about 3.3 GB); the model (`google/embeddinggemma-2`) is downloaded from the Hugging Face hub on first use.

## 4. Deploy

```bash
COMPOSE="docker compose --env-file deploy/.env.prod -f docker-compose.yml -f deploy/docker-compose.prod.yml"

$COMPOSE build                       # or: set VIETLAW_API_IMAGE / VIETLAW_WEB_IMAGE and `$COMPOSE pull`
$COMPOSE up -d --wait                # postgres → migrate → api → web → proxy
bash scripts/smoke.sh http://127.0.0.1:8080/api
```

First data load (once):

```bash
$COMPOSE exec api vietlaw seed                        # official gazette seed corpus (needs outbound HTTPS)
$COMPOSE exec api vietlaw index build                 # needs the `embed` extra; about 20 min on CPU for 995 chunks
$COMPOSE exec api vietlaw index release <index-id>
$COMPOSE exec api vietlaw validate                    # ontology integrity rules
```

Optional scheduled monitoring: `$COMPOSE --profile monitor up -d monitor`.

### Database migrations

- The `migrate` service runs `alembic upgrade head` before the API starts; a failed migration stops the deploy with the old API containers still running.
- Migrations are tested in CI on an empty database: one head, upgrade, no drift against the ORM models (`alembic check`), downgrade to base, upgrade again.
- Migrations 0005–0008 add tables and columns and are backwards-compatible with the previous code, so an API rollback does not need a schema downgrade. A future migration that drops or renames something must ship in two releases (add, then remove).
- On a busy database run migrations with `PGOPTIONS="-c lock_timeout=5000"` so a blocked `ALTER TABLE` fails fast instead of queueing behind a long transaction. This was needed once in development.

## 5. Health, readiness and monitoring

| Check | Endpoint | Meaning | Used by |
| --- | --- | --- | --- |
| Liveness | `GET /health` | The process answers | Docker `HEALTHCHECK` (a dependency outage must not restart the API) |
| Readiness | `GET /health/ready` (`/healthz` on the proxy) | PostgreSQL and Qdrant each answer within 2 s; per-component status and latency; 503 if any is down | Smoke test, an external uptime monitor |

```json
{"status":"ok","version":"0.1.0","components":[{"name":"postgres","status":"ok","latency_ms":2.4,"error":null},{"name":"qdrant","status":"ok","latency_ms":29.1,"error":null}]}
```

**Logging.** JSON lines on stdout (structlog), one `request_id` per request, returned as `X-Request-ID` and present in the 500 body. Docker rotates them (10 MB × 5 per service). Ship them with whatever the host already uses.

**Tracing.** Set `VIETLAW_OTEL_ENDPOINT` to an OTLP/HTTP collector for spans on requests, agent runs, model calls, tool calls, retrieval stages and update stages. Question and answer text stay out of spans unless `VIETLAW_OTEL_INCLUDE_CONTENT=true`.

**Application metrics** live in the database, not in a metrics server:

| Question | Where |
| --- | --- |
| Are agent runs failing, slow or expensive? | `GET /runs/stats` (status counts, latency, tokens, cost when prices are set) |
| What happened in one run? | `GET /runs/{id}`, `vietlaw trace <id>` |
| Is source monitoring working? | `GET /sources` (`last_checked_at`, `consecutive_failures`, `last_error`) |
| Is an update stuck? | `GET /updates`, `vietlaw update trace <job-id>` |
| Did data quality regress? | `vietlaw validate`, `vietlaw quality gate` |

**Not built:** a Prometheus endpoint, dashboards and alert rules. For a real deployment the minimum is an external probe on `/healthz` and an alert on container restarts.

## 6. Backup and restore

| Data | Rebuildable? | Backup |
| --- | --- | --- |
| PostgreSQL | **No.** Legal graph, versions, citations, update jobs, approvals, audit log, agent runs, feedback | `pg_dump` custom format |
| Raw store | Only by re-fetching from the gazette | tar of the volume |
| Qdrant | Yes: `vietlaw index build` re-embeds from PostgreSQL (embeddings are also cached in PostgreSQL, so a rebuild encodes nothing new) | Snapshot per collection, for speed |

```bash
export COMPOSE="docker compose --env-file deploy/.env.prod -f docker-compose.yml -f deploy/docker-compose.prod.yml"
bash scripts/backup.sh /var/backups/vietlaw            # writes <dir>/<UTC timestamp>/ with a checksum
bash scripts/restore.sh /var/backups/vietlaw/<timestamp> --yes
$COMPOSE up -d --wait && bash scripts/smoke.sh http://127.0.0.1:8080/api
```

`restore.sh` verifies the checksum, stops the API and the monitor, drops and recreates the database, restores the dump and the raw files, and refuses to run without `--yes`. After a restore: `alembic upgrade head` runs automatically through `migrate`; then either recover the Qdrant snapshots or rebuild and release the index.

**Drill run on 2026-11-29** (throwaway stack, synthetic sample): 7 documents, 39 provisions, 2 terms before; backup; `TRUNCATE legal_terms CASCADE` (0 terms); restore; 2 terms again; smoke test passed. The drill found and fixed two script bugs (a wrong import, and Git Bash rewriting container paths on Windows). Restoring a Qdrant snapshot was not drilled.

Schedule the backup with cron on the host and copy the directory off the machine. Retention and off-site copies are the operator's decision; nothing here automates them.

## 7. Rollback

There are three different things to roll back, and they are independent.

| What went wrong | Roll back | How |
| --- | --- | --- |
| A bad **release of the code** | The images | Set `VIETLAW_API_IMAGE` / `VIETLAW_WEB_IMAGE` to the previous tag (CI pushes one tag per commit SHA), `$COMPOSE up -d --wait`, smoke test. No schema change is needed for migrations up to 0008 |
| A bad **legal update** reached the index | The publication | `vietlaw update rollback <job-id>` or `POST /admin/updates/{id}/rollback`: the production alias points back at the previous index, versions the update closed are reopened, its new versions become `draft`. Nothing is deleted. Latest publication only |
| A bad **index build** was released | The index | `vietlaw index release <previous-index-id>`: an alias swap |
| **Data corruption** | The database | `scripts/restore.sh` from the last good backup, then re-release the index |

A migration is rolled back with `alembic downgrade <revision>` only after restoring the previous images, and only when the data written since can be lost; restoring a backup is usually the safer path.

## 8. CI/CD

`.github/workflows/ci.yml`:

| Job | Checks |
| --- | --- |
| `python` | ruff lint and format, pyright strict, migration validation, the whole pytest suite against PostgreSQL and Qdrant service containers (fails if any test was skipped), the 15 update-pipeline scenarios |
| `audit` | `pip-audit` over the lock file (all extras), `npm audit` (critical) |
| `web` | `tsc --noEmit`, `next build` |
| `images` | Builds both images, starts the production overlay on an empty database, smoke test through the proxy |
| `publish` | **Only after all four pass**, and only on `main` or a `v*` tag: pushes `…-api` and `…-web` to GHCR tagged with the commit SHA |

Delivery stops at the registry. Rolling an image out to a host is a manual `pull` + `up -d` by tag, on purpose: with one host and no staging environment, an automatic rollout would be a deploy without a second look.

**Status: the workflow has never run.** The repository has no git remote, so every step was run locally instead (results in [FINAL_REPORT.md](FINAL_REPORT.md)). The `publish` job and the GitHub service-container wiring are untested until the first push.

## 9. Known gaps

- One uvicorn worker. The rate limiter and the agent's concurrency assumptions are per process; more workers need a shared limiter.
- No high availability: one host, one PostgreSQL. A host failure is an outage until a restore.
- The UI has no login. For a UI open to others, add authentication at the proxy (Caddy `basic_auth` or an identity-aware proxy).
- No automated off-site backup, no alerting, no load test.
