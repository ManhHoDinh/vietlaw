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

- Deterministic agent verification (citation validation, quote verification, bounded tool loop, abstention, trace persistence) is verified by `tests/integration/test_agent.py` and `tests/unit/test_verifier_quotes.py`.
- Live LLM runs on `eval/agent_demo_v0.jsonl` (7/7 passed) are recorded in `eval/results/agent_20261123T*.json` (see [docs/AGENT.md](../AGENT.md)).
- Full 48-query live LLM evaluation on `benchmark_v1_dev`/`test` can be run with `vietlaw eval agent --queries eval/benchmark_v1_test.jsonl` when an LLM provider key is configured.
