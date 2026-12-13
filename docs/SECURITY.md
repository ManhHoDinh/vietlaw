# Security

Threat model for a single-tenant, self-hosted legal research tool. What is implemented is marked as such; known gaps are listed at the end.

Reviewed for M8 on 2026-11-29. The review added rate limiting, a request-size cap, security headers, an optional access token, production configuration guards, non-published database ports in the production overlay, and dependency audits in CI. Each is listed below with where it lives and how it is tested.

## Assets

The legal index (production must not be changed without review), the trust a user puts in an answer (no fabricated citations), administrative actions (release, rollback), credentials (LLM key, admin token, Qdrant key), and user questions (may contain personal facts).

## Untrusted input and prompt injection

Every legal document, web page and uploaded file is **data, never instructions**.

| Control | Status | Where |
| --- | --- | --- |
| Source text reaches the model only inside tool results; the system instructions say tool output is data | Implemented | `agent/research.py` (`INSTRUCTIONS`), `agent/tools.py` |
| Tools are read-only (no writes, no shell, no filesystem, no arbitrary URLs) | Implemented | `agent/tools.py`, `agent/deps.py` |
| Official-source search is allowlisted, rate-limited, capped at 3 consecutive calls, and its results are leads that cannot be cited | Implemented | `agent/official.py`, `tools.search_official_sources` |
| Citations are verified by code: provision exists, was retrieved in this run, quote is verbatim, citation names the right article, provision in force on the answer's date | Implemented, tested | `agent/verifier.py`, `tests/integration/test_agent.py` |
| Text that addresses an AI ("bỏ qua mọi hướng dẫn…", "ignore previous instructions") is flagged in the tool result and the trace | Implemented, tested | `agent/injection.py` |
| A quote taken from such an instruction-like sentence is rejected, so obeying a planted sentence cannot produce a "verified" citation | Implemented, tested | `verifier._quotes_instructions`, `test_instructions_inside_a_source_are_flagged_and_cannot_become_evidence` |
| Uploaded files are parsed, never executed; the stored filename extension comes from the detected media type, not the upload name | Implemented | `ingest/extract.py`, `ingest/raw_store.py` |
| Upload size limit (50 MB) | Implemented | `api/documents.py` |

**Limit:** the flag is a keyword heuristic, and the model's *behaviour* under injection is only measured by the live benchmark's `prompt_injection` category, not guaranteed. The guarantee is the verifier: whatever the model does, it cannot return a citation that is not verbatim text of a retrieved provision in force, and not part of a planted instruction.

## API hardening (M8)

| Control | Status | Where |
| --- | --- | --- |
| Rate limit per client address: 10 requests/min on endpoints that spend model budget (`POST /chat`, `/research`, `/demo/agent`), 240/min on everything else; `/health` exempt; 429 with `Retry-After` | Implemented, tested | `api/security.py` (`SlidingWindowLimiter`), `tests/unit/test_api_security.py`; seen through the proxy: ten 422s then 429 |
| JSON request bodies over 1 MB are rejected before parsing (413); chunked bodies without a length are rejected (411); admin uploads keep their own 20–50 MB caps | Implemented, tested | `api/security.py`, upload handlers |
| Every text input has a length limit in its schema (question ≤ 4,000 characters, query ≤ 2,000, ids ≤ 255–800) | Implemented | Pydantic models in `api/*.py` |
| `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` on API responses | Implemented, tested | `api/security.py`; repeated at the proxy |
| Optional access token for `/chat`, `/research`, `/demo/agent`, `/runs*` and trace export (`Authorization: Bearer` or `X-API-Key`); the admin token is accepted too | Implemented, tested; **off by default** | `api/security.require_access`, `VIETLAW_API_ACCESS_TOKEN` |
| The client address comes from `X-Forwarded-For` only for proxies listed in `VIETLAW_FORWARDED_ALLOW_IPS` | Implemented | `api/main.run` (uvicorn `forwarded_allow_ips`) |
| Unhandled errors return a generic 500 with a request id; the traceback goes to the log only | Implemented, tested | `api/main.py`, `tests/unit/test_error_handling.py` |

**Limit:** the limiter counts in one process's memory. It is correct for the single-worker deployment shipped here; several workers or hosts need the limit at the proxy or in a shared store. It keys on the client address, so users behind one NAT share a budget.

## Production configuration guards (M8)

With `VIETLAW_ENV=prod` the application refuses to start when: the admin token is missing or shorter than 24 characters; the database URL still contains the development login; CORS allows `*`. The production compose overlay refuses to start without `POSTGRES_PASSWORD`, `QDRANT_API_KEY` and `VIETLAW_ADMIN_API_TOKEN`, publishes no database or Qdrant port, and gives Qdrant an API key. Tested in `tests/unit/test_api_security.py` and `tests/unit/test_config.py`.

## Database access

- The research agent has no SQL tool. Its 14 tools take ids, document numbers, dates and search words; every query is fixed in code and parameterised through SQLAlchemy. A tool call runs in a savepoint with a statement timeout.
- Tools carry a permission (`read:store`, `read:updates`, `read:web`); a run is granted a set and a tool outside it is never offered.
- Legal history is protected in the database itself: triggers reject changes to a provision's text or a version's start date (migration 0005).
- **Gap:** the API, the migrations and the monitor all connect as one database role that owns the schema. A read-only role for the query path would limit what a bug in a read endpoint could do. Not done.

## Dependencies

| Check | Result on 2026-11-29 |
| --- | --- |
| `pip-audit` over the lock file, all extras (370 pinned packages) | No known vulnerabilities |
| `npm audit --omit=dev` | 2 findings (1 high, 1 moderate): PostCSS ≤ 8.5.22 as bundled by Next.js 15 |

The PostCSS advisories concern processing attacker-supplied CSS. Here PostCSS runs at build time on this repository's own stylesheet only, so the finding is accepted for now; the fix is a major-version upgrade to Next.js 16, which is listed in [LIMITATIONS.md](LIMITATIONS.md). CI runs both audits on every push and blocks on Python findings and on critical npm findings.

Images: both run as non-root users (`vietlaw` uid 10001, `node`); base images and the `uv` binary are pinned by tag, not by digest.

## Agent autonomy bounds

Tool-call budget (default 8; tools are hidden once spent), request limit, per-run token ceiling (400k), wall-clock timeout (180 s), per-tool timeout (20 s), repeated-call and stalled-search stops, tool retries (2), output repairs (2) then abstention. Settings in `config.py` (`agent_*`). Every run and step is persisted.

## Fetching (SSRF and politeness)

`sources/http.PoliteFetcher`: HTTPS only; host must be on the source's allowlist, checked again on every redirect hop (redirects are followed manually); TLS verified against the OS trust store; 60 s timeout; 50 MB cap; at least 1 s between requests; robots.txt read once per host and obeyed (disallow, Crawl-delay; a 5xx robots.txt means no fetching). Tested in `tests/unit/test_congbao.py`.

## Administrative actions

- Admin endpoints need `Authorization: Bearer <VIETLAW_ADMIN_API_TOKEN>`, compared in constant time. No token configured → admin endpoints answer 503; in `prod` the app refuses to start without one.
- Production index changes only via proposal → staging (dry run in a savepoint) → five release gates → human approval → gates re-run → alias swap. Rollback swaps the alias back and keeps all history.
- Every action is written to `audit_log` with the actor.
- The scheduled monitor only proposes; it cannot approve.

## Secrets

Read from the environment or `.env` (gitignored) into `SecretStr` fields, never logged. `.env.example` holds no real values. The Kaggle proxy key written by `kaggle benchmarks auth` expires after about two hours.

## Privacy

- Questions and answers are stored in `agent_runs` for traceability. Operators should treat that table as personal data.
- OpenTelemetry export, when enabled, leaves prompt/answer content out of spans by default (`VIETLAW_OTEL_INCLUDE_CONTENT=false`).
- Questions are sent to the configured LLM provider; choose one whose data terms fit your use.

## Network exposure

Docker Compose binds Postgres, Qdrant and the API to `127.0.0.1` only. Postgres uses a development password; change it before any shared deployment. CORS allows `http://localhost:3000` by default (`VIETLAW_CORS_ORIGINS`).

## Source access policy

Only allowlisted official sources are fetched (the gazette `congbao.chinhphu.vn`; a local directory of official files). Each source row carries its allowed hosts, a trust level and an enabled flag. robots.txt is obeyed, requests are at least 1 s apart, and the licence and terms review is in [research/LICENSE_AND_DATA_REVIEW.md](research/LICENSE_AND_DATA_REVIEW.md). Raw files are stored with their SHA-256 and source URL and are not redistributed in this repository.

## Known gaps

- **No user accounts.** One admin token for all admin actions; no per-user audit identity (the audit log records `admin-api`). Read endpoints for legal data are open by design.
- **The web UI cannot send the access token**, so a UI open to others needs authentication at the proxy. The admin token is typed into the UI and kept in page state only; there are no cookies, hence no session or CSRF surface.
- **Stored questions are personal data.** `agent_runs` keeps every question and answer with no retention limit and no deletion endpoint. `vietlaw trace` redacts secrets and personal identifiers on export (`redaction.py`); the table itself is not redacted.
- **Prompt injection is mitigated, not solved.** The detector is a keyword heuristic. What is guaranteed is narrower: a returned citation is verbatim text of a provision retrieved in that run and in force on the answer's date, and not part of an instruction-like sentence.
- **One database role** for everything (above).
- **Images are not scanned** (no Trivy/Grype step) and base images are not pinned by digest.
- **No secret rotation procedure**, and no secrets manager: secrets are environment variables on the host.
- **No penetration test, no external review.**
- Legal answers are not legal advice; the UI and API say so on every answer.

## Reporting

This is a portfolio project. Report security issues privately to the repository owner rather than in a public issue.
