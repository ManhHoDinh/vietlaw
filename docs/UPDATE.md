# Legal Update Pipeline (M6)

Source monitoring, change detection, impact analysis, staged indexing, release gates, human approval, and rollback. Every step is deterministic Python (`src/vietlaw/update/{monitor,impact,gates,service}.py`); no LLM is involved.

## Source monitoring

`monitor.check_source` reads the listing pages configured in `legal_sources.monitoring_strategy` (for `congbao.chinhphu.vn`) through the allowlisted `CongBaoClient`.

- URLs already present in `legal_documents.source_url` or `update_jobs.discovered_url` are skipped.
- At most `VIETLAW_UPDATE_MAX_NEW_PER_CHECK` new documents are fetched and proposed per check; any remainder is reported in `left_for_next_check`.
- Fetch/listing errors increment `consecutive_failures` and record `last_error` on the source; after 3 consecutive failures the source's `monitoring_status` becomes `failing`. One bad document does not abort the rest of a pass.
- The fetcher reads each host's robots.txt once and obeys it (disallowed paths, Crawl-delay); a server error on robots.txt stops fetching from that host.

### Scheduled checks

`vietlaw update schedule --every 6h` runs a worker (`update/scheduler.py`) that wakes every `--tick` (default 5 minutes) and checks each source whose last check is older than its interval. `--once` runs a single pass, for cron. In Docker: `docker compose --profile monitor up -d` starts the `monitor` service, built with the embedding model so it can stage proposals.

- **Proposals only.** The worker calls the same `check_source` as the CLI; releasing still needs the gates and an admin's approval.
- **Back-off.** A source with failures waits `interval × 2^failures` (at most 16×) before the next check; paused or disabled sources and sources without a listing strategy (manual upload) are never polled.
- **One worker at a time.** Each pass holds a transaction-scoped PostgreSQL advisory lock; a second worker skips the pass. The "already known URL" check keeps a pass idempotent anyway.
- **Failures contained.** Each source is checked in its own transaction; an exception is logged and retried on the next tick.

Tests: `tests/integration/test_scheduler.py` (due/back-off rules, failure containment, the lock).

## Update job state machine

Nothing in a proposal reaches production users until a human approves it:

1. **`propose`**:
   - Stores raw parts in `RawStore` and computes `new_hash`.
   - **Same hash** (`skipped_duplicate`): classified as `duplicate_document` or `metadata_only` (when source-page hints changed) with `embeddings_generated: 0`.
   - **Same document number, different text** (`proposed`, `changed_document`): computes provision-level `changed`/`added`/`removed` paths and affected chunk counts; not applied automatically—requires manual review.
   - **New document** (`new_document`): runs ingestion, incremental index build (reusing existing chunk embeddings), impact analysis, and release gates **inside a SQL savepoint**. The savepoint is then rolled back and the staged Qdrant collection is dropped, leaving the legal store and released index untouched. Only the proposal (`diff`, `impact_report`, `validation_report`) is saved on the `UpdateJob` (`awaiting_approval` if gates passed, `rejected` if they failed).
2. **`approve`**:
   - Re-runs ingestion, staged index build, and release gates for real.
   - If all gates pass, swaps the production Qdrant alias to the new index and marks the job `released`. If any gate fails, rolls back and marks the job `rejected`.
3. **`reject`**:
   - Transitions `awaiting_approval` or `proposed` to `rejected` with an optional reviewer note.
4. **`rollback`**:
   - Points the production Qdrant alias back to the previous index, reopens any `LegalVersion` rows that the update had ended, and marks the new version as `draft` (ignored by temporal resolution). Nothing is deleted.

Every `propose`, `skip`, `approve`, `reject`, and `rollback` writes a row to `audit_logs`.

## Impact analysis

`build_impact` records a conservative summary on the job:

- Closed versions (count of provisions and chunks) and documents citing those works.
- Article-level alignment diff (M5) between each closed version and the new version (`needs_review`, `removed`, `added`).
- Unpinned evaluation queries in `eval/` whose expected provisions belong to a closed version.
- Recent `agent_runs` answers citing a now-ended version as `applicable`.
- Incremental index stats (reused vs. newly embedded chunks).

## Release gates

`run_gates` checks a staged index before release (`passed`, `failed`, or `skipped`):

| Gate | What it checks |
| --- | --- |
| `consistency` | `legal_chunks` count == `index_version_chunks` == Qdrant collection points, and 0 article-bearing versions without chunks |
| `smoke_retrieval` | Lexical search on the new document's first article returns that version |
| `citation_lookup` | `resolve_citations` resolves `Điều <n> của văn bản số <number>` to the new article |
| `temporal` | `version_in_force` returns the new version when it is already effective on `today` |
| `regression` | Compares `hit@5` and `mrr@10` of `hybrid+citations` on `VIETLAW_UPDATE_REGRESSION_QUERIES` against the currently released index (skipped if no released index or query file) |

## Interfaces

Admin endpoints require `Authorization: Bearer <token>`, where the token is `VIETLAW_ADMIN_API_TOKEN`.

| Interface | Endpoint / Command |
| --- | --- |
| List sources | `GET /sources` |
| Check a source (admin) | `POST /admin/sources/{source_id}/check` |
| Propose upload (admin) | `POST /admin/updates` |
| List update jobs | `GET /updates?status=&limit=` |
| Get job detail & audit | `GET /updates/{job_id}` |
| Approve / reject / rollback (admin) | `POST /admin/updates/{job_id}/{approve,reject,rollback}` |
| List index versions | `GET /index/versions` |
| CLI | `vietlaw update check\|propose\|list\|show\|approve\|reject\|rollback\|schedule` |
