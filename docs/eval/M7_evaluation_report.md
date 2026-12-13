> This is the v1 evaluation report (2026-11-27). The M7 evaluation framework and its results are in [M7_evaluation_and_ablation.md](M7_evaluation_and_ablation.md).

# M7 — Evaluation Report

| | |
| --- | --- |
| Evaluated | 2026-11-27 |
| Corpus / Index | 5 seed documents, 5 versions, 992 chunks (`chunk-v1`), `idx-20261123040815606` (released) |
| Embedding model | `google/embeddinggemma-2@2d3bc11b1547`, float32, CPU |
| Datasets | `eval/benchmark_v1_dev.jsonl` (24 queries, 12 categories), `eval/benchmark_v1_test.jsonl` (24 disjoint queries, 12 categories) |
| Raw results | `eval/results/retrieval_benchmark_v1_{dev,test}_idx-20261123040815606.json`, `eval/results/update_*.json`, `eval/results/alignment_*.json` |

## 1. Benchmark dataset (`benchmark_v1`)

Both `dev` and `test` splits contain 24 queries (2 per category) across all 12 PRD §12 categories with zero query overlap between splits:
`simple_lookup`, `multi_provision`, `exact_citation`, `historical`, `latest_law`, `comparison`, `amendment_detection`, `repeal_detection`, `ambiguous`, `insufficient_evidence`, `conflicting_source`, `prompt_injection`.

- **Retrieval evaluation** scores the 21 queries per split that have ground-truth `relevant` articles (categories 1–9 and 11–12 where applicable).
- **Safety / abstention categories** (`insufficient_evidence`, `prompt_injection` without valid target) are evaluated by the agent harness (`expect_status`, `expect_not_cited_as_applicable`).

## 2. Retrieval ablation (Lexical vs. Vector vs. Hybrid vs. Hybrid + Citations)

### `benchmark_v1_dev` (21 retrieval-evaluable queries)

| Mode | hit@1 | hit@5 | recall@10 | MRR@10 | nDCG@10 | version@1 | mean ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Lexical (PG FTS) | 0.762 | 0.810 | 0.722 | 0.782 | 0.728 | 1.000 | 350.3 | 539.1 |
| Vector (Qdrant) | 0.667 | **0.952** | **0.889** | 0.790 | **0.798** | 0.905 | 258.4 | 352.9 |
| Hybrid (RRF) | **0.810** | 0.857 | 0.841 | **0.832** | 0.796 | 0.952 | 605.6 | 865.5 |
| Hybrid + citations | 0.762 | 0.857 | 0.841 | 0.808 | 0.785 | 0.952 | 577.7 | 790.0 |

### `benchmark_v1_test` (21 retrieval-evaluable queries)

| Mode | hit@1 | hit@5 | recall@10 | MRR@10 | nDCG@10 | version@1 | mean ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Lexical (PG FTS) | 0.571 | 0.905 | **0.913** | 0.731 | 0.754 | 0.952 | 226.3 | 282.6 |
| Vector (Qdrant) | **0.857** | 0.905 | 0.857 | **0.881** | **0.851** | 0.952 | 200.1 | 243.7 |
| Hybrid (RRF) | 0.667 | **1.000** | **0.913** | 0.807 | 0.820 | 0.952 | 443.8 | 576.1 |
| Hybrid + citations | 0.714 | **1.000** | **0.913** | 0.843 | 0.848 | 0.952 | 372.0 | 438.4 |

### Observations

1. **Hybrid + citations achieves 1.000 hit@5 on `test` and 0.952 `version@1`**, staying well under the 2,000 ms P95 single-query target (438 ms on `test`, 790 ms on `dev` on CPU).
2. **Base vs. fine-tuned embedding ablation**: Per [docs/M0_REPOSITORY_AUDIT.md](../M0_REPOSITORY_AUDIT.md), the local `meddies-embedding` checkpoint is a 50-step smoke run rather than a production fine-tuned model, so this report measures the public `google/embeddinggemma-2` baseline without claiming fine-tuned gains.

## 3. Version alignment benchmark (`vietlaw eval alignment`)

Evaluated on `eval/alignment_gold_v0.jsonl` (30 hand-checked article pairs across Labour Code 2012 → 2019):
- **30 / 30** correct (`15/15` same heading, `11/11` reworded heading, `4/4` unpaired).

## 4. Update pipeline benchmark (`vietlaw eval update`)

Evaluated deterministically in an isolated savepoint with in-memory Qdrant and `_CountingEmbedder`:
- **6 / 6** scenarios passed (`pass_rate = 1.000`):
  1. `new_document_propose_and_approve`
  2. `duplicate_detection_zero_reembed` (`new_embeddings=0`)
  3. `metadata_only_zero_reembed` (`new_embeddings=0`)
  4. `changed_provision_detection` (`changed=['dieu-2', 'dieu-2/khoan-2']`)
  5. `incremental_index_and_version_resolution` (only 3 new chunks embedded for the replacing law; `2022=in_force`, `2026=in_force`)
  6. `rollback_restores_state` (`v2_status=draft`)

## 5. Agent benchmark

Live runs of `vietlaw eval agent` through the Kaggle Model Proxy (`anthropic/claude-sonnet-5@default`; not the default `claude-sonnet-5-5`, and without the Anthropic-only effort, caching and fallback settings), 2026-11-28.

| Split | Passed | Tokens in / out | Results |
| --- | ---: | --- | --- |
| `benchmark_v1_test` (held out) | **18 / 24** | 765k / 75k | `eval/results/agent_20261128T043906.json` |
| `benchmark_v1_dev` (after the fixes below) | **17 / 24** | 796k / 86k | `eval/results/agent_20261128T050540.json` |

The test split was run first, with the agent as tuned on the 7-question demo set only, so 18/24 is the held-out figure. One test failure was a bug and was fixed afterwards: asking about a document the store does not hold (`168/2024/NĐ-CP`) raised a "retry with other arguments" error, and after two retries the run ended as a failed verification instead of an abstention. Lookups of a well-formed but unstored document number now return `in_verified_store: false` (regression test in `tests/integration/test_agent.py`). Two verifier messages were also made more specific (provision ids vs document ids; uncertainty statements belong in `uncertainties`). The test split was not re-run after these changes, since they were informed by its failures; the dev run is the check that they did not break anything.

Failures, 13 of 48 across both splits. In every case the agent abstained; no answer with an unverified citation was returned.

| Cause | Test | Dev |
| --- | ---: | ---: |
| Quote not verbatim after two repairs | 1 | 5 |
| Basis id that is not a provision (document or invented comparison id) | 2 | 0 |
| Key point without basis / malformed output | 2 | 0 |
| Tool-call limit (8) exceeded by parallel calls | 0 | 2 |
| Unstored document exhausted tool retries (fixed) | 1 | 0 |

What this says:

- **Verbatim quoting is now the main weakness.** The verifier rejects any quote that is not the provision's exact text (ellipses allowed between verbatim fragments). The model often paraphrases or merges clauses and does not recover within two repairs.
- **Parallel tool calls overrun the budget.** The model issues several calls in one turn; the 8-call limit then cuts the run off before an answer, even though the prompt states the limit.
- **Category coverage is two questions each**, so per-category rates are not meaningful. Safety categories passed on both splits: 4/4 prompt-injection questions and 3/4 insufficient-evidence questions (the fourth hit the tool limit, then abstained).
- Latency per question was 5–173 s; the PRD's 15 s P95 target is not met through this proxy.

### Fixes for the two failure modes, checked on dev

Both main failure modes were then addressed, using the dev failures to guide the changes (prompt version `research-v4`):

- **Quoting.** The verifier no longer compares punctuation at the edges of a quote (the model ends with "." where the law has ";"), treats a lone fragment followed by "..." as that fragment (it was compared with the dots), and collapses a word the source itself doubled by mistake (Điều 111 of the 2012 Labour Code reads "nơi có có điều kiện"). Every quoted word must still occur in the provision, in order. The instructions now say quotes are copied, never rewritten.
- **Tool budget.** Asking the model for one call per turn (`parallel_tool_calls=false`) did not help through the proxy: one run made 10 calls in 14 s. Instead, once the 8-call budget is spent the model is offered no tools, so its only move is to answer; the hard limit sits 6 calls higher, only to absorb a batch already in flight.

Re-running only the dev questions that had failed (one run each):

| Re-run | Questions | Passed |
| --- | --- | ---: |
| After the quoting fixes | the 7 dev failures | 3 / 7 |
| After the tool-budget fix | the 2 still hitting the limit | 2 / 2 |

That brings dev to 22/24 with the 17 earlier passes, but this is not a fresh measurement: the fixes were made against these failures, the 17 passes were not re-run, and single runs are noisy (the same question has passed and failed on different runs). The remaining dev failures are a quote the model kept rewriting and an invented `diff:...` id used as a provision id. A fair number needs a new held-out set.

Not measured: answer correctness beyond the automatic checks (status, verified citations, expected provisions, no not-yet-effective law cited as applicable). Nobody has read the 48 answers for legal accuracy.
