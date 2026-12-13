# M6 Learning Notes: a Legal Update Pipeline You Can Trust

Read alongside [../UPDATE_PIPELINE.md](../UPDATE_PIPELINE.md) (reference) and `src/vietlaw/update/`. Every example below can be reproduced:

```bash
uv run vietlaw update demo                                   # narrated walkthrough, throwaway database
uv run vietlaw eval update                                   # 15 scenarios, written to eval/results/
uv run pytest tests/integration/test_update_workflow.py -q   # 19 integration tests
uv run pytest tests/unit/test_update_units.py -q             # 12 unit tests
```

## 1. Why ingestion is a pipeline

A legal update goes through the same steps every time, in the same order:

1. find the record;
2. get the bytes;
3. read the structure;
4. decide which law it is;
5. check it;
6. compare it with what we have;
7. work out what it touches;
8. try it out;
9. ask a person;
10. publish.

Each step needs the previous step's output and nothing else. That is the definition of a pipeline, and writing it as one has concrete benefits:

- **Each stage can be tested alone.** `parse_report` is a pure function (`tests/unit/test_update_units.py`), and so are `diff_provisions` and `RetryPolicy`.
- **Each stage has its own failure mode and its own policy.** A parse failure is permanent and an embedding outage is transient. Lumped together, you would either retry a hopeless document forever or give up on a two-second network blip.
- **Progress is visible.** The trace of a real job, from `vietlaw update demo`:

  ```
   17 stage   failed            -> impact_analyzed  {"error": "ConnectionError: embedding service unavailable (injected)"}
   18 stage   retry_scheduled   -> impact_analyzed  {"delay_seconds": 0.0}
   20 stage   completed         -> staged
   21 index   completed         -> indexed
   22 evaluate completed        -> evaluated
  ```

  You can see where the job was, what went wrong, what the system did about it, and the status after each event.

## 2. Why the research agent must not control ingestion

The M5 research agent is allowed to choose its own next step, because its output is checked before anyone sees it and it can only *read*. Ingestion *writes* the law that every later answer depends on. Putting a model in charge of it would mean:

| Risk | What could happen |
| --- | --- |
| non-determinism | the same gazette file is classified as "amends" one day and "replaces" the next |
| unbounded actions | an agent "helpfully" closes a version because a page vanished from a listing |
| unauditable decisions | "the model thought so" is not a reason a reviewer can check |
| prompt injection | a document's text is instructions to whoever reads it, and a gazette PDF is untrusted input |

So the update workflow is a **state machine** whose transitions are a table in code (`TRANSITIONS`). Where judgement is needed (is this a correction or a new version?), the workflow stops and asks a person: the `proposed` status. An LLM may help with bounded extraction tasks inside a stage, and its output is validated like any other parser's. It never decides the next state.

## 3. Event-driven processing

The monitor does not "process the gazette". It turns what it sees into **events**: "source S lists record R, with content tag T and metadata M" (`SourceEvent`). Each event becomes at most one job, and jobs run independently.

- **Triggers are interchangeable.** A CLI upload, a manual source run, the scheduler and the API all produce the same events and go through the same `submit` → `run` code.
- **Work can be deferred.** `run_source(..., run=False)` only accepts events, and `vietlaw update process` runs them later. That is the producer/consumer split of an event-driven system, here with Postgres as the queue (status `queued`, `next_attempt_at`, leases).
- **Back-pressure is explicit.** `limit` bounds new events per pass, and the rest is reported as `left_for_next_check`.

## 4. State machines

A state machine has a finite set of states and an explicit list of allowed moves between them. Ours is `TRANSITIONS` in `update/workflow.py`. Every status change goes through `_set_status`, which raises `IllegalTransitionError` for anything not in the table.

This buys guarantees you can read off the table and test (`test_transitions_table_is_complete_and_terminal_states_are_final`):

- `evaluated → released` is not in the table, so **nothing can be published without passing `awaiting_approval`**;
- `released` has a single exit, `rolled_back`;
- `failed`, `rejected`, `skipped_duplicate` and `rolled_back` have no exits: a finished job never silently restarts.

There are two fields because there are two questions. `status` answers "what has been achieved?" and `stage` answers "what runs next?". A job in `retry_wait` has `status = retry_wait` and `stage = stage`, so a worker knows exactly where to resume.

## 5. Idempotency

An operation is idempotent if doing it twice has the same effect as doing it once. In a pipeline that retries, resumes and re-polls sources, this is what keeps the system correct. Ours has it at two levels.

**The job level: the idempotency key.** `sha256(source, identifier, content tag, metadata)` is unique on `update_jobs`.

- The same event submitted twice returns the same job (`test_duplicate_event_returns_the_same_job`).
- A gazette page re-listed on every check is counted as already known and costs one indexed lookup.
- A changed file (new bytes, so a new tag) or a changed source-page title (new metadata) is a new event, as it should be.
- If two workers race, the unique constraint decides and the loser gets the winner's job (`IntegrityError` handling in `submit`).

**The write level: every write is naturally idempotent.**

| What | Why a second write is harmless |
| --- | --- |
| raw files | content-addressed: the path is the SHA-256 |
| documents | unique `(source, text hash)` |
| relationships | unique edge constraint, `ON CONFLICT DO NOTHING` |
| chunks, Qdrant points | ids derived from provision ids, so an upsert overwrites the same point |
| embeddings | primary key `(text hash, model version, prompt)`, `ON CONFLICT DO NOTHING` |

`test_transient_embedding_failure_is_retried_without_duplicates` checks this: after a failure and a retry there are exactly 4 cache rows for 4 distinct texts.

## 6. Retry and backoff

Retry only what can succeed later. `update/retry.py` sorts failures:

- **transient:** `ConnectionError`, timeouts, `httpx` transport errors, HTTP 5xx/429, a dropped DB connection, Qdrant 5xx;
- **permanent:** `PermanentError` and any other exception (a bug does not fix itself on the third try).

Transient failures are retried with **exponential backoff**: `base × factor^(n-1)`, capped at `max_delay`. Waiting longer each time gives a struggling service room to recover instead of hammering it. **Jitter** spreads many jobs' retries apart so they don't all hit the recovering service in the same second. Ours is derived from the job key rather than a random number, so tests and replays see the same delays (`test_backoff_grows_is_bounded_and_deterministic`).

Retries are **bounded**. After `max_attempts` the job goes to `dead_letter`: parked, visible, untouched until an operator resumes or rejects it. An unbounded retry loop is an outage you don't notice.

## 7. Checkpointing and resume

After each unit commits, the job records:

- what completed (`checkpoint.completed`);
- each stage's output (`checkpoint.artifacts`);
- the status to resume from (`resume_status`).

`resume` restarts at the failed stage and nowhere else. `test_index_failure_dead_letters_then_resumes_from_the_checkpoint` shows what that saves:

- the vector store fails twice and the job is dead-lettered at `stage`;
- after `resume`, **fetch and parse ran exactly once** in the whole history;
- the 2 embeddings computed before the failure were kept, so resuming encoded **0** texts (`added_reused: 2`).

The second point is subtle. Staging runs inside a savepoint that is rolled back, so the cache rows written there would vanish with it. The workflow collects freshly encoded vectors in memory and writes them back after the rollback. That is safe because an embedding depends only on the text, the model and the prompt.

## 8. Transactional boundaries

A unit of work should either happen completely or not at all. Each stage runs in a **savepoint** and commits as one unit. If a stage fails halfway, its partial writes are undone and the job's status returns to its last checkpoint. The trace still shows what was attempted: events from the failed unit are written after the rollback, marked `undone`.

There is one boundary we cannot make transactional: Postgres and Qdrant are two systems. Publishing swaps the Qdrant alias, then commits Postgres. If that commit fails, the workflow **compensates** by swapping the alias back (`_restore_alias`). That is the classic saga pattern: when you cannot have one transaction, have an undo for each step.

## 9. Incremental processing and change detection

Re-embedding a whole corpus for one new law is slow and wasteful, and it risks changing vectors nobody meant to change. Incremental processing needs three things:

1. **Stable identity:** a chunk id derived from its provision and position, the same in every build.
2. **Content hash:** the hash of the exact text that gets embedded. Same hash, same vector.
3. **Metadata hash:** the hash of the payload (validity dates, work, type). Same text with a new payload means a payload update, not an encode.

For the replacing law in the demo:

```
incremental index: {'unchanged': 0, 'payload_updated': 2, 'added_reused': 0, 'added_encoded': 2}
```

The old law's 2 chunks did not change text. Their version now *ends* on 2021-01-01, so only their payload (`valid_to`) changed: vectors copied, nothing encoded. The new law's 2 chunks were encoded. On a real corpus of tens of thousands of chunks, an update touches a few dozen.

Change detection is the same idea applied to law, at several levels (document, metadata, version, provision, text, structure). Two rules keep it honest:

- **Absence is not evidence.** A record that disappears from a listing is `removed_from_source`, never `repealed` (`test_directory_source_detects_new_unchanged_and_removed_records`). Sources reorganise pages; only a legal act repeals a law.
- **A missing provision is `unknown`** unless an applied amendment instruction repealed it.

## 10. Change impact

Before a reviewer approves, they need to know what the update touches. Impact is computed twice:

- **predicted**, from the text alone: "this law says it replaces 1/2010/QH12, which has 4 provisions, 2 chunks, N citation resolutions pointing at it, M evaluation questions and K saved answers";
- **exact**, on the staged store: the versions actually closed, the article alignment, the index delta, the regression queries whose released results came from the ended version.

Impact is deliberately conservative. Anything that *might* be affected is listed, and what was not checked is named (`not_checked`).

## 11. Staging and rollback

**Staging** answers "what would happen?" without letting it happen. The update is applied inside a savepoint: ingested, consolidated, indexed into a new collection, evaluated by 11 gates. Then all of it is rolled back. Production never saw it.

**Approval binds to the plan.** Evaluation stores a fingerprint of exactly what would be published. If the world moves between review and approval (`test_approval_publishes_only_the_reviewed_plan`: another update was published in between), publication refuses, re-stages and asks again. A reviewer never approves one thing and gets another.

**Rollback** is cheap and non-destructive because nothing was ever overwritten:

- old index collections are kept, so rollback is an alias swap;
- versions are only ever closed (`valid_to`), so rollback reopens them;
- new versions become `draft`, which temporal resolution ignores.

`publication_events` keeps the full history of what production served.

## 12. Human in the loop

The MVP requires a person for every publication. The point of all the machinery above is to make that person's job **small and well-informed**:

| The reviewer gets | From |
| --- | --- |
| one line per level ("version: replaced, provision: modified") | `diff.levels` |
| the exact provisions that changed, with word diffs and keyword signals | `diff.provision_changes` |
| what else is affected | `impact_report` |
| 11 gate results, with `change_review` listing exactly what to read | `validation_report` |
| the history of decisions on this job | `update_reviews` |

The machine does the mechanical checking, and the human makes the judgement calls the machine is not allowed to make. Deciding whether a changed text is a correction or a new version is one of them, which is why that case stops at `proposed`.

## 13. Reliability engineering: what to measure

The update benchmark (`vietlaw eval update`, [../eval/M6_update_benchmark.md](../eval/M6_update_benchmark.md)) checks the failure modes, not just the happy path:

- duplicates;
- metadata-only changes;
- parse and grounding failures;
- an embedding outage;
- a vector-store outage with dead-lettering and resume;
- a stale plan;
- rollback;
- a removed record.

In production you would also watch:

- jobs per status (a growing `dead_letter` is an incident);
- age of the oldest `retry_wait`;
- time from discovery to approval;
- encoded vs. reused embeddings per update;
- consistency-gate failures.

All of these are queries over `update_jobs`, `update_job_events` and `index_version_chunks`.
