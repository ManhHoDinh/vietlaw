# Security

Threat model for a single-tenant, self-hosted legal research tool. What is implemented is marked as such; known gaps are listed at the end.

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

## Agent autonomy bounds

Tool-call budget (default 8; tools are hidden once spent), request limit, per-run token ceiling (400k), wall-clock timeout (120 s), tool retries (2), output repairs (2) then abstention. Settings in `config.py` (`agent_*`). Every run and step is persisted.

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

## Known gaps

- No user accounts or per-user authorisation: one admin token for all admin actions, and read endpoints are open. Fine for a local tool; put an authenticating proxy in front for anything shared.
- No rate limiting on `/chat` (each call spends LLM budget). Add it at the proxy.
- The admin token is typed into the web UI and kept in page state only; there is no session or CSRF protection because there are no cookies.
- Dependency vulnerability scanning is not set up in CI.
- Legal answers are not legal advice; the UI and API say so on every answer.

## Reporting

This is a portfolio project. Report security issues privately to the repository owner rather than in a public issue.
