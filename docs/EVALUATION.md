# Evaluation

How VietLaw is measured, how to run each evaluation, and what the current numbers are. Detailed write-ups: [M3 retrieval baseline](eval/M3_retrieval_baseline.md) and [M7 evaluation report](eval/M7_evaluation_report.md). Raw results are JSON files in `eval/results/` and are listed in the UI at `/eval`.

**Rule:** no claim without a run behind it. Every number below names its dataset and results file.

## Datasets (`eval/`)

| File | Size | Used for |
| --- | --- | --- |
| `retrieval_smoke_v0.jsonl` | 30 queries | retrieval smoke test; also the update pipeline's `retrieval_regression` release gate |
| `benchmark_v1_dev.jsonl` / `benchmark_v1_test.jsonl` | 24 + 24 queries, 12 categories × 2, disjoint | retrieval and agent benchmarks; `test` is held out |
| `alignment_gold_v0.jsonl` | 30 article pairs | provision alignment across Labour Code 2012 → 2019 (hand-checked, not blind) |
| `agent_demo_v0.jsonl` | 7 questions | demo use cases UC1–UC5 |

Categories: simple lookup, multi-provision, exact citation, historical, latest law, comparison, amendment detection, repeal detection, ambiguous, insufficient evidence, conflicting source, prompt injection.

## How to run

```bash
uv run vietlaw eval retrieval --queries eval/benchmark_v1_test.jsonl   # needs a released index + embed extra
uv run vietlaw eval alignment
uv run vietlaw eval update                                             # synthetic, isolated, no network
uv run vietlaw eval agent --queries eval/benchmark_v1_dev.jsonl        # live LLM, spends quota
```

Deterministic tests (no LLM, no network) run with `uv run pytest`; integration tests need `docker compose up -d postgres qdrant`.

## Metrics

| Area | Metrics |
| --- | --- |
| Retrieval | hit@1, hit@5, recall@10, MRR@10, nDCG@10, `version@1` (top hit is from the version in force on the query date), mean and p95 latency; ablation lexical / vector / hybrid / hybrid + citation pinning |
| Agent | per question: run status as expected, no verifier issues, expected provisions cited, nothing from a forbidden version cited as applicable, expected strings in the conclusion; plus tokens, tool calls, latency. From prompt `research-v5` each result also records the computed evidence grade (`confirmed / inferred / conflicting / unknown`). |
| Alignment | correct counterpart (or correctly unpaired) per gold pair |
| Update pipeline | scenario pass rate: new document, duplicate (0 re-embeds), metadata-only (0 re-embeds), changed provision detection, incremental index + version resolution, rollback |
| Operations | `GET /runs/stats`: outcomes, evidence grades, latency p50/p95, mean tool calls, tokens, cost (when prices are configured) |

## Current results

| What | Result | Source |
| --- | --- | --- |
| Retrieval, `benchmark_v1_test`, hybrid + citations | hit@5 1.000, MRR@10 0.843, nDCG@10 0.848, version@1 0.952, p95 438 ms (CPU) | `eval/results/retrieval_benchmark_v1_test_idx-20261123040815606.json` |
| Retrieval, `benchmark_v1_dev`, hybrid + citations | hit@5 0.857, MRR@10 0.808, version@1 0.952 | `…_dev_idx-20261123040815606.json` |
| Alignment | 30 / 30 | `eval/results/alignment_20261127T034138.json` |
| Update pipeline | 6 / 6 scenarios | `eval/results/update_20261127T034134.json` |
| Agent, held-out `test` (one run, before the quoting and budget fixes) | 18 / 24; every failure was an abstention, no unverified citation returned | `eval/results/agent_20261128T043906.json` |
| Agent, `dev` (one run) | 17 / 24 | `eval/results/agent_20261128T050540.json` |

## How to read these numbers

- **Too small to rank methods.** 21 scorable retrieval queries per split: one query moves hit@1 by about 0.05. Lexical, vector and hybrid each win on some metric, and the order flips between splits.
- **The agent was tuned on dev.** Fixes after the test run used dev failures; a fresh held-out set is needed for a fair post-fix number.
- **Single runs are noisy.** The same question has passed and failed on different runs.
- **Through a proxy.** Agent runs used the Kaggle Model Proxy (`anthropic/claude-sonnet-5@default`), without Anthropic-specific settings; latency (5–173 s per question) reflects that.
- **No fine-tuned embedding comparison.** The only local fine-tuned checkpoint is a 50-step smoke run.

## Not measured

- Legal correctness of answers beyond the automatic checks: nobody has read the 48 answers for accuracy.
- Evidence-grade accuracy (whether `confirmed` answers are actually right) needs human labels.
- Cost per question on the default Anthropic configuration (prices are not configured for the proxy runs).
- Scale: the corpus is 6 documents and about 1,000 chunks.

## Next

A benchmark of 150+ queries written before running the system on them, with a frozen test split and per-category confidence intervals (roadmap R5).
