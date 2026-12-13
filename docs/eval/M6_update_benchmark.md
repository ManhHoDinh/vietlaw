# M6 Update Pipeline Benchmark

**Run:** `uv run vietlaw eval update`, 2026-11-29, result file [`eval/results/update_20261129T070815.json`](../../eval/results/update_20261129T070815.json).

**Setup:**

- a throwaway Postgres database at migration head (`update/sandbox.py`) and an in-memory Qdrant;
- the deterministic hashing embedder, which only counts work;
- synthetic laws (`update/scenarios.py`): Luật 1/2010/QH12 in force, then documents that replace, amend or repeal it, and some that should fail;
- a fresh store for every scenario.

The run is deterministic: the same code gives the same result. It measures the **mechanics** of the pipeline (classification, idempotency, failure handling, incremental work). It does **not** measure retrieval quality (`vietlaw eval retrieval`), and it uses no real legal documents.

## Result: 15 / 15 scenarios pass

| # | Scenario | What is checked | Result |
| --- | --- | --- | --- |
| 1 | new document | staged → approved → released; only its 3 articles encoded | pass |
| 2 | duplicate event | the same event twice → the same job, 1 job row, 0 new embeddings | pass |
| 3 | duplicate source | the stored text from another file name → `duplicate_document`, 0 embeddings | pass |
| 4 | metadata-only change | source-page title changed, text not → `metadata_only`, 0 embeddings | pass |
| 5 | changed provision | same number, one word changed → `proposed`, provisions `[dieu-1: modified]` | pass |
| 6 | replacement | old version `replaced`; index: 2 `payload_updated`, 2 `added_encoded`; 2 texts encoded | pass |
| 7 | partial amendment | old version `amended`, consolidated version `new`, `dieu-1: modified` | pass |
| 8 | repeal | version level `repealed` | pass |
| 9 | parsing failure | `failed` at parse, code `parse_failed`, 1 attempt (never retried) | pass |
| 10 | grounding failure | local number without issuer → `failed`, `grounding_failed`, nothing merged | pass |
| 11 | embedding failure | one injected outage → retried once → `awaiting_approval`; 4 cache rows for 4 texts | pass |
| 12 | index failure + resume | 2 injected vector-store failures → `dead_letter`; `resume` → `awaiting_approval`; parse ran once; 2 texts encoded in total | pass |
| 13 | stale plan | another update published between review and approval → re-staged, approved again, released | pass |
| 14 | rollback | previous index back in production, old version reopened, new version `draft` | pass |
| 15 | removed from source | a record deleted from a directory source → `removed_from_source`; no version changed | pass |

## Incremental indexing (scenario 6)

| | Chunks |
| --- | --- |
| in the new index | 4 |
| vectors copied from the parent index | 2 (`payload_updated`: their version now ends on 2021-01-01) |
| encoded | 2 (the new law's articles) |
| a full rebuild without the cache would encode | 4 |

On this toy corpus the saving is 2 of 4. On the dev corpus (≈ 10⁴ chunks) a typical update touches tens of chunks, but that ratio has **not been measured**: the dev database was not migrated during this milestone (see below).

## The same scenarios as tests

`tests/integration/test_update_workflow.py` has 19 tests: the scenarios above with stricter assertions, plus a deferred retry handled by the worker, leases, rejection and the API endpoints. `tests/unit/test_update_units.py` has 12 tests: retry policy, failure classes, parse completeness, provision diff, idempotency keys, the transitions table and the directory adapter. The 10 existing tests in `tests/integration/test_update.py` were updated to the new engine. The full suite passed: 467 tests.

## Not measured

- Throughput and latency on the real corpus: the dev database is still at migration 0006.
- The live `agent_regression` gate on the M5 cases (`eval/agent_demo_v0.jsonl`): it runs only where the cited laws are stored, so in the benchmark it is skipped.
- Real gazette fetching: the gazette adapter is exercised through a fake client in `tests/integration/test_update.py`. No network calls were made.
