# M3 retrieval baseline

| | |
| --- | --- |
| Evaluated | 2026-11-23, index `idx-20261123040815606` (released) |
| Corpus | 5 seed documents, 5 versions, 992 chunks (`chunk-v1`) |
| Model | `google/embeddinggemma-2@2d3bc11b1547`, float32, CPU |
| Queries | `eval/retrieval_smoke_v0.jsonl`, 30 queries |
| Raw results | `eval/results/retrieval_idx-20261123040815606.json` |

**Read this as a smoke test, not a benchmark.**
- I wrote the 30 queries during development and graded relevance against article headings and text. They are not independent, and they are small enough that one query moves a metric by 0.03.
- Queries without a date are answered as of the evaluation day, so the "latest law" results depend on when the evaluation runs.
- The proper versioned dataset with dev/test splits is M7.

## Overall

Ranking is at article level: several chunks of one article count once. hit@k means a grade-2 (answering) article is in the top k.

| Mode | hit@1 | hit@5 | recall@10 | MRR@10 | nDCG@10 | version@1 | p95 latency |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Lexical (FTS + BM25) | 0.533 | 0.833 | 0.889 | 0.661 | 0.712 | 0.767 | 162 ms |
| Vector | 0.667 | 0.833 | 0.867 | 0.748 | 0.782 | 0.933 | 181 ms |
| Hybrid (RRF) | 0.667 | 0.900 | 0.967 | 0.770 | 0.822 | 0.867 | 392 ms |
| Hybrid + citation fast path | **0.767** | **0.933** | **1.000** | **0.846** | **0.888** | 0.900 | 389 ms |

Latency is per query on a laptop CPU with a warm model; the query embedding dominates. It is under the PRD's 2 s retrieval target, but that target is for P95 under load, which was not measured.

## By category (hit@1 / hit@5)

| Category (n) | Lexical | Vector | Hybrid | Hybrid + citations |
| --- | --- | --- | --- | --- |
| Lookup, natural question (15) | 0.53 / 0.93 | **0.93 / 1.00** | 0.73 / 1.00 | 0.73 / 1.00 |
| Latest law (5) | 0.60 / 0.80 | 0.60 / 1.00 | 0.60 / 0.80 | 0.60 / 0.80 |
| Historical, as-of date (4) | 1.00 / 1.00 | 0.75 / 1.00 | 1.00 / 1.00 | 1.00 / 1.00 |
| Exact citation (4) | 0.00 / 0.50 | 0.00 / 0.00 | 0.25 / 0.75 | **1.00 / 1.00** |
| No diacritics (2) | 0.50 / 0.50 | 0.00 / 0.50 | 0.50 / 0.50 | 0.50 / 0.50 |

## What the numbers say

1. **Temporal filtering works.** Every historical query returns the version in force on its date (2012 Labour Code in 2019, 2014 Social Insurance Law in 2020). On 2025-06-30, a pension query returns only the 2014 law: the 2024 law was already promulgated but not yet effective.
2. **The citation fast path is essential for exact references.** Without it, "Điều 113 Bộ luật Lao động" ranks the wrong articles; with it, all four citation queries are correct at rank 1.
3. **Hybrid improves recall but costs precision at rank 1 on natural questions.** Vector alone gets 14 of 15 lookups right at rank 1, hybrid gets 11. Lexical favors implementing-decree articles that repeat the law's wording (e.g. Nghị định 145 Điều 66 "cách tính ngày nghỉ hằng năm…" over Bộ luật Lao động Điều 113), and RRF lifts them above vector's answer. Most of these rank-1 misses are defensible neighbors (the decree detail, or the employer-side Điều 36 next to the employee-side Điều 35), and the right article is still in the top 3.
4. **Accent-free queries are the clear weakness.** "thoi gian thu viec toi da bao lau" fails in both modes: accent-free syllables are highly ambiguous for BM25, and the embedding model was not trained on unaccented Vietnamese.

## Hypotheses for M7 ablations (not tuned here, to avoid fitting 30 self-written queries)

- Weighted fusion, or vector-first with lexical as a tie-breaker, for natural-language questions.
- Down-weight implementing documents when the parent law is also retrieved (or group them under it).
- Bigram phrase matching on accent-free text (`thu viec`, `nghi phep`).
- A cross-encoder reranker on the top 20.
- The fine-tuned Meddies checkpoint vs this public base model, same index and queries.

## Gate

`vietlaw eval retrieval --min-hit-at-5 0.85` exits non-zero below the gate. The M6 update workflow will use it before releasing an index.
