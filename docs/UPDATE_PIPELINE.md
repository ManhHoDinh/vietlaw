# Legal Update Pipeline (M6)

A controlled workflow that detects legal changes, grounds new documents, finds what they affect and updates the retrieval index incrementally. Nothing reaches production users until a person approves it.

```
Monitor → Discover → Fetch → Parse → Ground → Validate → Detect changes → Impact analysis
        → Stage → Incremental indexing → Evaluate → [human approval] → Publish │ Rollback
```

It is a **deterministic state machine**, not an agent. Every transition is checked against a table (`TRANSITIONS` in `src/vietlaw/update/workflow.py`). Parsing, grounding, change classification, impact, indexing and the gates are ordinary code, and no model call decides anything. The ingestion layer can use bounded LLM extraction, but the update flow does not call it.

The learning notes are in [learning/M6_LEARNING_NOTES.md](learning/M6_LEARNING_NOTES.md) and the benchmark in [eval/M6_update_benchmark.md](eval/M6_update_benchmark.md).

## Code map

| Module | Role |
| --- | --- |
| `sources/adapters.py` | `SourceAdapter` interface; `CongBaoAdapter` (official gazette), `DirectoryAdapter` (a local folder of official files); `adapter_for(source)` builds one from the source's configuration |
| `update/workflow.py` | the engine: events, idempotency, stages, transitions, retries, leases, checkpoints, trace, approval, publish, rollback |
| `update/parsing.py` | parse completeness report (coverage, structure counts, gaps) |
| `update/changes.py` | change classes at every level |
| `update/impact.py` | predicted impact (before staging) and exact impact (on the staged store) |
| `retrieval/incremental.py` | incremental index builds, chunk/metadata hashes, consistency check |
| `update/gates.py` | the 11 release gates |
| `update/retry.py` | transient vs permanent failures, bounded backoff |
| `update/monitor.py` | `run_source` (adapter-backed manual or scheduled pass), `check_source` (gazette, kept for the API and scheduler) |
| `update/scheduler.py` | optional periodic worker (proposals only) |
| `update/demo.py`, `update/scenarios.py`, `update/sandbox.py` | demo and benchmark scenarios on a throwaway database |
| `update/service.py` | `UpdateService`, the stable name for the engine |

## Stages

| Stage | What it does | Fails permanently when |
| --- | --- | --- |
| **Discover** | records an append-only `source_observations` row (identifier, URL, listing metadata, trigger) | the source is disabled |
| **Fetch** | downloads through the source's adapter (allowlist, robots.txt, rate limit), or verifies bytes already submitted; raw files go to the content-addressed raw store with their SHA-256 | the source refuses (robots, allowlist) or offers no parseable file |
| **Parse** | text extraction and structure (Phần, Chương, Mục, Điều, Khoản, Điểm, Phụ lục); the parse report stores coverage and structure counts, plus the parser version | no text, no article, or less than 98% of the text placed in the structure (content would be dropped) |
| **Ground** | the M3 grounding pipeline (normalise, ground, resolve citations, layered validation) in memory | number/type unreadable, or identity uncertain (e.g. a local number without an issuer): held, never merged |
| **Validate** | blocking issues from the layered validation; an effective date is required | any blocking issue; no effective date (a date is never guessed) |
| **Detect changes** | classifies the document (below). Unchanged → `skipped_duplicate`; same number with different text → `proposed` for a reviewer | — |
| **Impact analysis** | predicted impact from the document's own statements | — |
| **Stage + Index + Evaluate** | one transactional unit: apply the update inside a savepoint (ingest, consolidate, resolve citations), build a staged index incrementally, run the gates, fingerprint the plan, then **roll everything back** and drop the staged collection | the store refuses the document (needs review) |
| **Approval** | a person approves or rejects | — |
| **Publish** | re-applies the update for real, re-runs the gates, checks the fingerprint, swaps the production alias, records a publication event | — |

Stage + Index + Evaluate is one unit because staging is a dry run of the final change: everything it writes is rolled back. Embeddings computed during the dry run are kept, because they depend only on the text. Publishing therefore encodes nothing again.

## State machine

`update_jobs.status` is the last checkpoint reached and `update_jobs.stage` is the next stage to run.

```
queued → discovered → fetched → parsed → grounded → validated ─┬→ diffed → impact_analyzed → staged → indexed → evaluated ─┬→ awaiting_approval ─┬→ released → rolled_back
                                                                ├→ skipped_duplicate (unchanged text)                          └→ rejected (gates)    ├→ rejected (reviewer or gates at publish)
                                                                └→ proposed (same number, different text) → rejected           (approval)            └→ impact_analyzed (stale plan: staged again)
any running state ─→ failed (permanent) │ retry_wait (transient, deferred) │ dead_letter (retries exhausted)
retry_wait / dead_letter ─→ the checkpoint status (resume) │ rejected
```

Any other change raises `IllegalTransitionError`. `rejected`, `failed`, `skipped_duplicate` and `rolled_back` are final; `released` can only be rolled back.

## Reliability

| Concern | How |
| --- | --- |
| **Idempotency key** | `sha256(source, identifier, content tag, metadata)`, unique on `update_jobs`. The same event again returns the same job and appends a `duplicate_event`. The monitor checks keys in bulk, so already-known records are just counted |
| **Idempotent writes** | raw files are content-addressed; documents are unique by `(source, text hash)`; relationships by a unique edge constraint; chunk ids and Qdrant point ids derive from provision ids; embeddings are keyed by `(text hash, model, prompt)` |
| **Transactional boundaries** | each unit runs in a savepoint and commits as a whole. Events recorded inside a failed unit are kept, marked `undone` |
| **Checkpoints** | `checkpoint.completed`, per-stage outputs in `checkpoint.artifacts` (parse report, grounding summary, failure report), and `resume_status` |
| **Retry** | transient errors (network, DB connection, Qdrant 5xx/429, embedding outage) are retried `VIETLAW_UPDATE_RETRY_ATTEMPTS` times with exponential delays, capped and with deterministic jitter. In process by default; with `VIETLAW_UPDATE_RETRY_IN_PROCESS=false` the job is parked in `retry_wait` until `next_attempt_at` |
| **Dead letter** | after the last attempt the job is `dead_letter`; `resume` restarts it at the failed stage with a fresh budget. Fetched bytes and computed embeddings are reused |
| **Permanent failures** | fail at once, without retry, with a report (`checkpoint.artifacts.failure`: stage, code, message, report) |
| **Leases** | `lease_owner` / `lease_until`: one worker per job; a second gets `WorkflowBusyError` |
| **Compensation** | if the commit after an alias swap fails, the alias is swapped back |
| **Trace** | `update_job_events` (seq, stage, event, attempt, status after, duration, detail, OTel trace id); spans `update.<stage>` when tracing is on |

## Change detection

| Level | Classes | Notes |
| --- | --- | --- |
| source | `new`, `modified`, `removed_from_source` | removal is detected only for complete listings (directory sources). It is recorded as an observation and **never read as a repeal** |
| document | `new`, `unchanged`, `modified` | by text hash under the source, then by document number |
| metadata | `unchanged`, `modified` | source-page fields compared with what was stored. The text stays the authority; the diff is kept for review |
| version | `new`, `replaced`, `repealed`, `amended`, `unknown` | predicted from the text before staging, exact after staging (classified by the edge that closed the version, or by consolidation) |
| provision | `new`, `modified`, `unchanged`, `repealed`, `unknown` | path-aligned diff. A missing provision is `repealed` only if an applied amendment repealed it; otherwise `unknown` |
| text | word diff, similarity, keyword signals | for each modified provision (`legal/textdiff.py`) |
| structure | moved (renumbered) articles, counts per type | an article's exact text found under another number |

## Impact analysis

**Predicted** (`impact_report.predicted`, before staging) covers the target works and their open versions, provisions, chunks, citation resolutions into them, relationships into them, benchmark questions and saved agent answers.

**Exact** (on the staged store) covers:

- closed and consolidated versions, with provision counts;
- the article alignment between the old and new versions;
- citations into replaced documents;
- citation resolutions into changed versions;
- relationships into changed works;
- partial changes that could not be consolidated;
- the index delta: chunks, embeddings and deactivations;
- regression queries whose released results came from ended versions;
- evaluation queries and saved answers to revisit;
- what was not checked.

## Incremental indexing

A new index version is still its own Qdrant collection (copy-on-write), so release and rollback stay atomic alias swaps. Only affected chunks are processed:

| Chunk vs. parent index | Change class | Encoded |
| --- | --- | --- |
| same text, same payload | `unchanged`: vector + payload copied | no |
| same text, new payload (e.g. its version now ends) | `payload_updated` | no |
| new to the index, text embedded before | `added_reused` (cache) | no |
| new text | `added_encoded` | yes |
| no longer wanted (draft or rolled-back version) | deactivated: left out; the parent keeps it | — |

Each member of `index_version_chunks` records `content_hash`, `metadata_hash` and `change`. A metadata-only change never re-embeds text. Vectors always come from the configured model with its document prompt, and nothing is retrained. If the parent was built with another model, nothing is copied: every chunk goes through the cache for the current model.

The consistency check (`check_consistency`, also the `consistency` gate) verifies:

- member count equals vector count, with the same chunk ids on both sides;
- each payload hashes to the member's metadata hash;
- each member's content hash equals its chunk's;
- no member belongs to a draft version;
- every version with articles has members;
- sampled vectors have the configured dimension.

## Release gates

`parsing`, `ontology_validation` (no new blocking V-* violation; runs every rule before and after, `VIETLAW_UPDATE_ONTOLOGY_GATE`), `grounding`, `citation_validation` (invalid share ≤ `VIETLAW_UPDATE_MAX_INVALID_CITATION_SHARE`), `citation_lookup`, `temporal`, `change_review` (never fails; lists what the reviewer must read), `consistency`, `smoke_retrieval`, `retrieval_regression` (hit@5 / MRR@10 against the released index), `agent_regression`.

The `agent_regression` gate is deterministic: it checks that the provisions each agent eval case expects still exist and apply. It does not re-run the LLM agent. A skipped gate is reported as skipped, never as passed.

## Approval, publication and rollback

- **Preview:** `GET /updates/{id}/preview` or `vietlaw update preview <id>` returns change levels, diff, impact, gate results, parse and grounding reports, approval history and publications.
- **Approval binds to the reviewed plan.** Evaluation stores `plan_fingerprint`, a hash of the new and closed versions, the consolidations, the index delta and the parent index. Publishing recomputes it. If the corpus or the released index changed meanwhile, nothing is released: the job goes back to staging (`stale_plan`, review `superseded`) and needs a new approval.
- **History:** `update_reviews` records every decision (approve, reject, rollback, resume) with the fingerprint and a digest of the evaluation shown. `publication_events` records every publish and rollback with the dataset changes.
- **Rollback** points the alias back at the previous index, reopens the versions the update had closed and marks its new versions `draft`, which temporal resolution and new index builds ignore. Nothing is deleted. Only the latest publication can be rolled back.

## Automation

The manual trigger is the default: `vietlaw update run <source>`, `vietlaw update propose <file|url>`, `POST /admin/sources/{id}/run`. The scheduler (`vietlaw update schedule --every 6h`) is optional and configurable. It is observable through `last_checked_at`, failures and back-off on the source, and it only ever proposes; approval is always a person. `vietlaw update process` runs queued jobs and due retries (a cron-friendly worker step).

## Interfaces

Admin endpoints require `Authorization: Bearer <VIETLAW_ADMIN_API_TOKEN>`.

| Interface | Endpoint / command |
| --- | --- |
| Run an adapter-backed source (manual trigger) | `POST /admin/sources/{source_id}/run?run=true`, `vietlaw update run <source> [--no-run]` |
| Check the gazette (legacy pass) | `POST /admin/sources/{source_id}/check`, `vietlaw update check` |
| Propose an upload | `POST /admin/updates`, `vietlaw update propose <file|url>` |
| List / show jobs | `GET /updates`, `GET /updates/{id}`, `vietlaw update list|show` |
| Trace | `GET /updates/{id}/trace`, `vietlaw update trace <id>` |
| Preview | `GET /updates/{id}/preview`, `vietlaw update preview <id>` |
| Approve / reject / rollback / resume | `POST /admin/updates/{id}/{approve,reject,rollback,resume}`, `vietlaw update approve|reject|rollback|resume <id>` |
| Worker step | `POST /admin/updates/process`, `vietlaw update process` |
| Publication history | `GET /publications`, `vietlaw update publications` |
| Configure a directory source | `vietlaw update add-directory <id> <path>` |
| Demo | `vietlaw update demo` (throwaway database, in-memory Qdrant) |
| Benchmark | `vietlaw eval update` (throwaway database) |

Settings: `VIETLAW_UPDATE_RETRY_ATTEMPTS`, `_RETRY_BASE_SECONDS`, `_RETRY_MAX_SECONDS`, `_RETRY_IN_PROCESS`, `_LEASE_SECONDS`, `_PARSE_MIN_COVERAGE`, `_MAX_INVALID_CITATION_SHARE`, `_AGENT_REGRESSION_CASES`, `_ONTOLOGY_GATE`, plus the earlier `_REGRESSION_QUERIES`, `_REGRESSION_TOLERANCE`, `_IMPACT_EVAL_FILES` and `_MAX_NEW_PER_CHECK`.

## Known limits

- **Staging is a dry run that is replayed at publication**, not a persistent draft area. A persistent area would need ingestion to defer version closures; the fingerprint check makes the replay safe instead.
- **One update is applied at a time.** A second proposal staged against the same parent becomes stale when the first is published, and is staged again automatically.
- **A same-number text change stops at `proposed`.** Deciding between a correction and a new version is left to a person.
- **Rollback covers the latest publication only.**
- **The vbpl.vn adapter is not built.** The gazette and directory adapters are the approved sources today.
