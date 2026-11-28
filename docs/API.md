# API

FastAPI app (`src/vietlaw/api/`). Interactive docs at `http://localhost:8000/docs`; the OpenAPI spec at `/openapi.json` is the authoritative contract. The table below is generated from that spec.

## Conventions

- **Dates** are ISO `YYYY-MM-DD`. A missing `as_of` means *today*: replaced and not-yet-effective law is excluded.
- **IDs are stable strings**: `work:45-2019-qh14`, `doc:congbao:45-2019-qh14`, `ver:45-2019-qh14:2021-01-01`, `ver:…#dieu-113/khoan-1` (provision = version id + structural path). URL-encode them in paths (`#` → `%23`).
- **Admin endpoints** (`/admin/...`) need `Authorization: Bearer <VIETLAW_ADMIN_API_TOKEN>`. Without a configured token they return 503; with a wrong one, 401. Every admin action is written to `audit_log`.
- **Request IDs**: send `X-Request-ID` (≤ 64 printable chars) or one is generated; it is echoed back and bound to every log line.
- **Degradation**: search reports a `degraded` list instead of failing when the vector store or embedding model is unavailable.

## Endpoints

| Method | Path | Admin | Summary — description |
| --- | --- | --- | --- |
| GET | `/health` |  | Liveness —  |
| GET | `/health/ready` |  | Readiness —  |
| GET | `/versions/resolve` |  | Resolve — Which version of a legal work applied on a date, with the evidence and anything uncertain about it. |
| GET | `/compare/provisions` |  | Compare Two Provisions — Word-level diff of two provisions, with their clauses and points paired and diffed as well. |
| GET | `/compare/versions` |  | Compare Two Versions — Every article of the old version paired with its counterpart in the new one (no diffs). |
| GET | `/compare/counterpart` |  | Counterpart — The provision that corresponds to this one in the previous (or next) version of the law. |
| POST | `/admin/documents` | yes | Upload Document — Manual upload. The file is untrusted data: it is parsed, never executed, and kept for inspection. |
| GET | `/documents` |  | List Documents —  |
| GET | `/documents/{document_id}` |  | Get Document —  |
| GET | `/provisions/{provision_id}` |  | Get Provision —  |
| GET | `/versions/{version_id}/provisions` |  | List Version Provisions — Outline of one version: parts, chapters, sections and articles in document order (clauses via the article). |
| POST | `/search` |  | Search — Hybrid search. Without ``as_of`` it answers for today: replaced or not-yet-effective law is excluded. |
| GET | `/citations/resolve` |  | Resolve — Resolve references like 'điểm a khoản 1 Điều 113 Bộ luật Lao động'. Ambiguity returns all candidates. |
| POST | `/chat` |  | Chat — Ask a legal question. Every citation in the answer has been checked against retrieved provision text. |
| GET | `/runs` |  | List Runs — Most recent agent runs first. |
| GET | `/runs/stats` |  | Run Stats — Aggregates over the most recent runs: outcomes, evidence grades, latency, tool calls, tokens and cost. |
| GET | `/runs/{run_id}` |  | Get Run — The full trace of one agent run: tool calls in order, verification result, usage, timing. |
| GET | `/sources` |  | List Sources —  |
| POST | `/admin/sources/{source_id}/check` | yes | Check Source — Read the source's listings now and turn each new document into an update proposal. |
| POST | `/admin/updates` | yes | Propose Upload — Propose an update from an uploaded document. Nothing changes until the proposal is approved. |
| GET | `/updates` |  | List Updates —  |
| GET | `/updates/{job_id}` |  | Get Update — A proposal with its diff, impact report, gate results and audit trail. |
| POST | `/admin/updates/{job_id}/approve` | yes | Approve Update — Apply the proposal, re-run the release gates, and release the new index if they pass. |
| POST | `/admin/updates/{job_id}/reject` | yes | Reject Update —  |
| POST | `/admin/updates/{job_id}/rollback` | yes | Rollback Update — Put the previous index back in production and reopen the versions this update had ended. |
| GET | `/index/versions` |  | List Index Versions —  |
| GET | `/eval/datasets` |  | List Datasets —  |
| GET | `/eval/runs` |  | List Runs —  |
| GET | `/eval/runs/{filename}` |  | Get Run —  |

## `POST /chat` response (abridged)

```json
{
  "run_id": "…",
  "status": "answered | partial | abstained | abstained_unverified | refused | timeout | limit_exceeded | error",
  "answer": { "status": "answered", "conclusion": "…", "applicable_date": "2026-11-28",
              "key_points": [{"statement": "…", "basis": [0], "is_interpretation": false}],
              "legal_basis": [{"provision_id": "ver:…#dieu-113/khoan-1", "citation": "Khoản 1 Điều 113 …",
                               "evidence_text": "verbatim quote", "role": "applicable"}],
              "assumptions": [], "uncertainties": [], "conflicts": [], "confidence": "high",
              "needs_professional_review": false },
  "evidence": { "status": "confirmed | inferred | conflicting | unknown", "reason": "…",
                "claims": [{"statement": "…", "support": "confirmed | inferred", "basis": [0]}],
                "conflicts": [], "assumptions": [] },
  "verification_issues": [],
  "usage": { "requests": 3, "tool_calls": 2, "input_tokens": 12000, "output_tokens": 900, "cost_usd": null },
  "duration_ms": 8400.0,
  "disclaimer": "…"
}
```

`status` is the run outcome; `evidence.status` grades how well a returned answer is supported (see [AGENT.md](AGENT.md#evidence-grade)). Every `legal_basis` item has passed the citation verifier; an answer that cannot pass becomes an abstention.
