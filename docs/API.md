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
| POST | `/retrieve` |  | Retrieve (M4) — Ontology-grounded hybrid retrieval: `query`, `as_of`, `fact_date`, `include_history`, `top_k`, `preset` (R0–R5), optional `rerank` / `graph` overrides, filters. Returns structured evidence (work, document, version, provision, dates, temporal status, passages, retrieval method and ranks, provenance) and the stage trace. See [RETRIEVAL.md](RETRIEVAL.md). |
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
| POST | `/admin/updates/{job_id}/resume` | yes | Resume Update — Restart a dead-lettered or parked job at the stage that failed (fetched bytes and embeddings are reused). |
| GET | `/updates/{job_id}/trace` |  | Get Update Trace — Every stage event of the job: start, completion, failure, retry, decision (oldest first). |
| GET | `/updates/{job_id}/preview` |  | Get Update Preview — What a reviewer reads before deciding: change levels, diff, impact, evaluation, approvals, publications. |
| GET | `/publications` |  | List Publications — History of what production served: every publish and rollback. |
| POST | `/admin/sources/{source_id}/run` | yes | Run Source — Manual trigger for an adapter-backed source: discover, submit idempotent events, stage what is new. |
| POST | `/admin/updates/process` | yes | Process Updates — Worker step: run queued jobs and parked retries whose time has come. |
| GET | `/index/versions` |  | List Index Versions —  |
| GET | `/eval/datasets` |  | List Datasets —  |
| GET | `/eval/runs` |  | List Runs —  |
| GET | `/eval/runs/{filename}` |  | Get Run —  |
| GET | `/ontology/work?ref=` |  | Work — by id, document id or number (`45/2019/QH14`); `/ontology/work/documents`, `/ontology/work/versions` list its documents and versions |
| GET | `/ontology/document?id=` |  | Document — publication facts, dates with certainty, provenance |
| GET | `/ontology/version?id=` |  | Version — interval, status, temporal certainty, build method |
| GET | `/ontology/provision?id=` or `?version=&path=` |  | Provision — with ancestors and children |
| GET | `/ontology/as-of?work=&as_of=&fact_date=` |  | Version as of a date — `fact_date` decides when given; uncertainties and transition rules listed |
| GET | `/ontology/relationships?entity_type=&entity_id=&direction=&type=` |  | Relationships — typed edges with status, scope and dates |
| GET | `/ontology/cited-by?entity_type=&entity_id=` |  | CITED_BY — derived from selected citation resolutions |
| GET | `/ontology/validation?rule=` |  | Validation report — integrity rules with violations and fix hints |
| GET | `/citations/mentions?provision_id=` |  | Citations in a provision — outcome, candidates, reasons, evidence, versions |
| GET | `/citations/metrics` |  | Citation coverage — outcomes, methods, certified share |
| GET | `/review/citations` |  | Review queue — grouped by instrument, lowest confidence first |
| POST | `/admin/review/approve` | yes | Approve a candidate resolution (`resolution_id`, `note` in the body) |
| POST | `/admin/review/reject` | yes | Reject a candidate resolution |
| POST | `/admin/review/corrections` | yes | Manual correction (target must exist; note required) |
| POST | `/admin/ground` | yes | Run the grounding pipeline on an upload; dry run by default |
| GET | `/ontology/vocabulary` |  | Vocabulary — relationship types, allowed source/target types, storage |

## Observability and feedback (M7)

| Method | Path | Auth | What |
| --- | --- | --- | --- |
| GET | `/runs/{run_id}/trace?format=json\|markdown` | | Readable trace of one agent run in 11 sections (request, classification, plan, tool calls, retrieval, ontology lookups, citation verification, answer generation, validation, retries, outcome). Redaction is always on. |
| POST | `/feedback` | | Record feedback (`kind` is one of 10: `correct_answer`, `incorrect_answer`, `missing_citation`, `wrong_legal_version`, `wrong_provision`, `missing_document`, `outdated_source`, `retrieval_failure`, `parsing_error`, `ontology_issue`). Returns the generated proposals. Free text is redacted before it is stored. |
| GET | `/feedback/proposals` | | List proposals; filters `status`, `kind`, `feedback_id`. |
| GET | `/feedback/summary` | | Counts by feedback kind, proposal kind and status. |
| POST | `/feedback/proposals/{id}/review` | admin | `{"decision": "approved"\|"rejected", "note": "…"}`. Records the decision and an audit row; changes nothing in the legal store. |

## Research agent (M5)

| Method | Path | Admin | Summary |
| --- | --- | --- | --- |
| POST | `/research` |  | Research a legal question: structured report, plan, evidence, trace. Always 200; the outcome is in `status` |
| GET | `/research/tools` |  | The agent's 14 tools with group and permission |

Request: `{"question": "...", "as_of": "2025-06-30", "include_trace": true, "use_official_listing": false}`. Only `question` (3-4000 characters) is required.

Response (abridged):

```json
{
  "run_id": "…",
  "status": "answered",
  "report": {
    "conclusion": "…",
    "legal_basis": [{"index": 0, "provision_id": "ver:45-2019-qh14:2021-01-01#dieu-113", "citation": "…",
                     "quote": "…", "role": "applicable", "document_number": "45/2019/QH14",
                     "applies_from": "2021-01-01", "applies_to": null, "in_force_on_applicable_date": true}],
    "claims": [{"statement": "…", "status": "confirmed", "kind": "legal_text", "evidence": [0]}],
    "analysis": "…",
    "effectivity": {"applicable_date": "2026-11-29", "date_basis": "today", "date_note": "…", "versions": ["…"]},
    "caveats": ["…"],
    "sources": [{"document_number": "45/2019/QH14", "title": "Bộ luật Lao động", "source_url": "https://…"}],
    "verification": {"level": "confirmed", "criteria": {"relevant_evidence": true, "valid_source": true,
                     "correct_version": true, "temporal_correctness": true, "citation_validation": true,
                     "no_unresolved_contradiction": true}, "claims_by_status": {"confirmed": 3}, "missing": []},
    "markdown": "## Kết luận ngắn\n…"
  },
  "plan": {"intent": "citation_lookup", "temporal": {"date": "2026-11-29", "basis": "today"}, "entities": ["…"]},
  "abstention": null,
  "trace": {"stages": [{"name": "analyze_question", "status": "ok", "duration_ms": 56.0, "detail": {}}],
            "tool_calls": [{"seq": 1, "tool": "get_provision", "args": {}, "summary": {}, "duration_ms": 14.0}],
            "stop_reason": null},
  "usage": {"requests": 3, "tool_calls": 1, "input_tokens": 13950, "output_tokens": 2641}
}
```

`status` is one of `answered`, `partial`, `abstained`, `abstained_unverified`, `needs_clarification`, `refused`, `timeout`, `limit_exceeded`, `error`. For every status except the first two, `abstention` holds the reason and what was missing. `error` in the body is shortened to the error type; the full text stays in the stored run (`GET /runs/{run_id}`). Streaming is not implemented.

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
