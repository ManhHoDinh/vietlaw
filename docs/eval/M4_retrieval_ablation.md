# M4 retrieval ablation

| | |
| --- | --- |
| Evaluated | 2026-11-29, released index `idx-20261128061909650` (995 chunks, `chunk-v1`) |
| Model | `google/embeddinggemma-2@2d3bc11b1547`, float32, CPU, through the existing adapter (query prompt, normalised) |
| Corpus | 6 works, 6 versions: Labour Codes 2012 and 2019, Social Insurance Laws 2014 and 2024, Decree 145/2020, Law 24/2026 (not yet in force) |
| Queries | [`eval/retrieval_v2`](../../eval/retrieval_v2/README.md): dev 40, test 96, 15 categories, written before any M4 code ran |
| Reference date | 2026-11-29 for queries without a date |
| Raw results | dev `eval/results/ablation_dev_20261129T071104.json` (variants), `…T080934.json` (ladder after dev fixes); test `eval/results/ablation_test_20261129T082945.json`, R5 `eval/results/ablation_test_20261129T092025.json` |
| Statistics | Paired bootstrap over queries, 10,000 resamples, 95% interval; (wins/losses) = queries that moved |

**How to read this.** Every design choice was made on dev. The test split was run once on the final code. One defect was found on test. The §1 numbers are from before its fix; the fix was then measured on fresh questions, and a labelled post-fix re-run is in §5.1. The benchmark has one author and 96 test queries, so a single query moves a mean by about 0.01. Treat differences whose interval includes 0 as "no measurable difference".

## 1. The ladder on test

| Config | recall@5 | recall@10 | MRR@10 | nDCG@10 | hit@1 | provision recall@5 | citation acc | temporal acc | leakage@5 | entity acc | p50 ms | p95 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| R0 dense | 0.711 | 0.747 | 0.646 | 0.668 | 0.559 | 0.594 | 0.200 | 0.500 | 0.034 | 0.552 | 214 | 263 |
| R1 + lexical (hybrid, RRF) | 0.746 | 0.782 | 0.643 | 0.677 | 0.538 | 0.625 | 0.100 | 0.500 | 0.034 | 0.552 | 413 | 588 |
| R2 + entities / citations / query dates | **0.945** | **0.981** | 0.821 | 0.867 | 0.731 | 0.781 | **1.000** | **0.867** | 0.011 | **1.000** | 493 | 748 |
| R3 + ontology lists, expansion, definitions | 0.939 | 0.968 | **0.850** | **0.880** | **0.774** | **0.875** | 1.000 | 0.800 | 0.011 | 1.000 | 515 | 752 |
| R4 + graph expansion (default) | 0.939 | 0.962 | 0.849 | 0.878 | 0.774 | 0.875 | 1.000 | 0.833 | 0.011 | 1.000 | 581 | 920 |
| R5 + reranking (separate run, §4) | 0.953 | 0.973 | 0.891 | 0.913 | 0.828 | 0.922 | 1.000 | 0.833 | 0.009 | 1.000 | 30,594 | 39,012 |

Metric definitions are in `src/vietlaw/eval/retrieval_ablation.py`. Citation accuracy is computed on 10 queries, temporal accuracy on 30, provision recall on 32, and entity accuracy on 96.

### Step by step (paired bootstrap, test)

| Step | recall@10 | MRR@10 | nDCG@10 | provision recall@5 | temporal acc | entity acc |
| --- | --- | --- | --- | --- | --- | --- |
| R0 → R1 | +0.035 [−0.009, +0.083] (7/2) | −0.002 [−0.064, +0.059] (14/10) | +0.009 [−0.042, +0.058] | +0.031 [−0.094, +0.156] | 0 | 0 |
| R1 → R2 | **+0.199 [+0.124, +0.280] (21/0)** | **+0.177 [+0.107, +0.254] (20/1)** | **+0.189 [+0.118, +0.265]** | **+0.156 [+0.031, +0.281]** | **+0.367 [+0.200, +0.533]** | **+0.448 [+0.344, +0.552]** |
| R2 → R3 | −0.013 [−0.032, +0.003] (1/3) | **+0.029 [+0.004, +0.063] (5/2)** | +0.014 [−0.009, +0.041] | +0.094 [+0.000, +0.219] (3/0) | −0.067 [−0.167, +0.000] (0/2) | 0 |
| R3 → R4 | −0.005 [−0.016, +0.000] (0/1) | −0.001 [−0.003, +0.000] | −0.002 | 0 | +0.033 [+0.000, +0.100] (1/0) | 0 |
| plain RAG (R1, no temporal filter) → R4 | **+0.099 [+0.038, +0.166]** | **+0.220 [+0.154, +0.290] (39/3)** | **+0.190 [+0.132, +0.254]** | **+0.188 [+0.062, +0.344]** | **+0.367 [+0.133, +0.567]** | **+0.448** |

### What the numbers support

1. **Entity, citation and date understanding (R2) is where the gain is.** Every metric improves on test, with intervals well above 0 and at most one losing query. Exact citations go from 1 of 10 correct (R1 ranks Decree 145 Điều 98 above Labour Code Điều 98) to 10 of 10, at the cited clause. Entity accuracy reaches 96 / 96. Temporal accuracy rises from 15 to 26 of 30.
2. **Hybrid beats dense only slightly on this set** (R0 → R1: recall@10 +0.035, interval includes 0). On dev the same step was +0.08 recall@10, also not significant. Lexical retrieval matters more as the base for R2: citation pins, number and title lookups are lexical-exact.
3. **The temporal filter is what keeps superseded law out.** Without it, 30–35% of the top 5 comes from versions not in force on the question's date (leakage@5 0.302 for R1, 0.345 for R0), against 1% with it. Raw recall is *higher* without the filter (0.863 vs 0.782 for R1) because questions that name an old law need it, and only R2's named-version widening recovers that without the leakage. Compared with plain hybrid RAG, the full pipeline improves every metric.
4. **R3 was mixed before the §5.1 fix, positive after it.** Definitions are a clear win: 4 of 5 definition questions move to the defining clause at rank 1 (provision recall 0 → 1 on three of them). Before the fix, the soft "named works" lists cost two change questions. After it, R2 → R3 on test is MRR +0.038 [+0.008, +0.073] with no temporal losses. Concept expansion did not change any test ranking.
5. **Graph expansion: no ranking gain is claimed.** On test it fixed temporal accuracy on one change question (the lineage counterpart brought the 2014 law into the top 5) and cost one recall item elsewhere. It stays in the default preset for the change-question case, its reasons in the trace, and its low cost (~70 ms p50).

## 2. Design choices made on dev (n = 38 ranked queries)

| Choice | Compared | Dev result | Decision | Checked on test |
| --- | --- | --- | --- | --- |
| Fusion | RRF k = 60 vs min-max, z-score, k = 20, vector × 2, lexical × 2 | min-max MRR +0.019 [−0.024, +0.068]; z-score, k = 20 no difference; vector × 2 recall@10 −0.075 [−0.158, −0.009]; lexical × 2 nDCG −0.035 [−0.072, −0.003] | RRF k = 60 | — |
| Syllable bigram bonus | 0.5 vs none | MRR +0.017 [+0.001, +0.046] (4/0) | on | MRR +0.010 [−0.000, +0.025] (6/2): same direction, not significant |
| Ontology lists | soft vs hard vs off | within noise; a decree-only type scope dropped the law from dev-multi-01 | soft, no type scope with an implementing cue | soft vs off: recall@10 −0.013, temporal −0.067 (2 losses, §5.1) |
| Definitions | on vs off | MRR +0.026 [−0.013, +0.079] (2/1), provision recall +0.048 | on, subject rule added | +4 definition queries (above) |
| Concept expansion | on vs off | one query, one rank | on (cheap) | no change |
| Graph | default vs candidate edges vs budget 10 | no difference at any setting | default (validated/structural, budget 5) | — |
| Passage scoring | BM25 vs distinct-term coverage | provision recall@5 0.881 → 0.952 | coverage | +0.031 [−0.062, +0.156] (2/1): not significant |
| Reranker | off vs depth 20, depth 10, blended 0.5 | no gain: MRR −0.015 [−0.069, +0.035], hit@1 0.816 → 0.737; p50 32 s per query | off | §4 |

Defects found and fixed on dev (each visible only in the traces, not the averages):
- Change questions ran one search per date. Law in force on both dates got two RRF votes and pushed out the versions being compared. Now one search runs over the union of applicable versions.
- "xử lý **kỷ luật lao động**" was resolved as the Labour Code ("luật lao động"). A title right after "kỷ" or "pháp" is now refused.
- Definitions fired for any defined term anywhere in a "… là gì" question. The term must now be the subject of the question.
- A generic "nghị định" scope crowded the law out of a law + decree question.
- Lineage neighbours lost the graph budget to citation neighbours; they now come first (only admitted when the other version is applicable).
- "Luật Đầu tư năm 2026": accent-free "tư" equals the time word "từ", so the law's year was read as a date. This one was found by a unit test.

## 3. By category on test (R4)

| Category | n | recall@10 | MRR@10 | provision recall@5 | temporal acc | citation acc | leakage@5 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| semantic | 15 | 1.00 | 0.88 | | | | 0.00 |
| exact_citation | 10 | 1.00 | 1.00 | 1.00 | | 1.00 | 0.04 |
| historical (date given) | 10 | 1.00 | 0.77 | 0.83 | 0.90 | | 0.00 |
| current (older version exists) | 8 | 1.00 | 0.76 | 0.88 | 0.88 | | 0.00 |
| entity_alias | 8 | 0.94 | 1.00 | 0.50 | | | 0.00 |
| document_number | 6 | 1.00 | 0.92 | | | | 0.00 |
| named_old_law | 5 | 1.00 | 0.85 | 0.50 | 0.80 | | 0.00 |
| temporal_change | 5 | 0.60 | 0.52 | | 0.60 | | |
| amend_repeal | 5 | 1.00 | 0.85 | | | | 0.12 |
| definition | 5 | 1.00 | 1.00 | 1.00 | | | 0.00 |
| multi_provision | 5 | 1.00 | 1.00 | 1.00 | | | 0.00 |
| no_accent | 5 | 0.80 | 0.44 | | | | 0.00 |
| ambiguous | 4 | 1.00 | 0.79 | | | | 0.00 |
| not_yet_effective | 2 | 1.00 | 1.00 | | 1.00 | | 0.00 |
| out_of_corpus | 3 | not ranked: nothing relevant exists | | | | | |

The weak spots are **change questions** (0.60), **accent-free queries** (MRR 0.44) and **near-duplicate articles**.

## 4. Reranking (R5)

`BAAI/bge-reranker-v2-m3` (multilingual, Apache-2.0, loaded from the local Hugging Face cache, offline) over the top 20 fused articles. Exact citations are never moved.

| Split | Config | recall@10 | MRR@10 | nDCG@10 | hit@1 | provision recall@5 | p50 ms | p95 ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| dev | R4 | 0.969 | 0.867 | 0.900 | 0.816 | 0.952 | 579 | 816 |
| dev | R5 (depth 20) | 0.974 | 0.851 | 0.900 | 0.737 | — | 32,180 | 37,382 |
| test | R4 | 0.962 | 0.849 | 0.878 | 0.774 | 0.875 | 554 | 875 |
| test | R5 (depth 20) | 0.973 | 0.891 | 0.913 | 0.828 | 0.922 | 30,594 | 39,012 |

Paired bootstrap R4 → R5. On dev: MRR −0.015 [−0.069, +0.035] (4/4). On test: MRR +0.042 [−0.017, +0.104] (16/10), nDCG +0.035 [−0.006, +0.077], recall@10 +0.011 [+0.000, +0.027] (2/0). The two splits point in opposite directions and neither interval excludes 0 for MRR. Depth 10 and a 0.5 blend with the fused score were tried on dev and did not help either.

**Decision: off by default.** It is available per request (`"rerank": true`, `vietlaw retrieve --rerank`). With p50 latency around 30 s on this CPU, it is far outside the 2.5 s budget. Its ranking effect is not measurable: slightly negative on dev, slightly positive on test. A GPU, a smaller cross-encoder, or reranking only the top 5 would change the latency side. The quality side would need a reranker that knows Vietnamese legal structure, where the heading carries most of the signal.

## 5. Error analysis (test, R4; gold not in the top 5)

| Query | What happened | Bucket |
| --- | --- | --- |
| test-cur-03 "Phải đóng BHXH bao nhiêu năm thì được hưởng lương hưu?" | Gold Điều 64 (compulsory insurance) at rank 7. Điều 68 (lump sum at retirement), Điều 100 and Điều 98 (the same rules for voluntary insurance) rank above. | Near-duplicate provisions: two chapters with the same headings |
| test-noacc-05 "dieu kien huong luong huu" | Accent-free: lexical matches every "luong"/"huu"; the embedding model handles unaccented Vietnamese poorly; procedural articles win. | Accent-free query |
| test-amb-03 "Quy định về trợ cấp một lần" | Six articles pay some "trợ cấp một lần"; the gold set picks two, the system ranks four others first. | Underspecified query (label is a judgement call) |
| test-chg-03 "Số năm đóng … năm 2024 và năm 2026 khác nhau thế nào?" | Both versions are present after graph expansion (temporal correct), but as transition articles (41#141, 58#123), not the conditions articles. | Change question; see §5.1 |
| test-chg-01, test-chg-05 (R3 regression, fixed) | "Bộ luật Lao động 2012 và 2019 …": the 2019 Code got a base list plus a scoped list, the 2012 Code only its named-version list, so the 2012 article fell out of the top 5. | Defect, fixed in §5.1 |

### 5.1 Defect found on test, then fixed against fresh questions

**Defect.** When a question named two versions of a law ("Bộ luật Lao động 2012 và 2019 …"), the soft ontology stage added a scoped list for the version in force but not for the old one. The new version got one more RRF vote and the old article dropped out of the top 5 (test-chg-01, test-chg-05). It was the same kind of double counting as the per-date runs fixed on dev.

**Fix.** One scoped list (`@works@named`) now covers every named work, over its applicable versions plus the named version. In `hard` mode it replaces the separate named-version list instead of adding to it. There is a regression test in `tests/integration/test_retrieval_pipeline.py`.

**Measured on new questions, not on test.** Because the defect was found on test, the fix was judged on 8 new change questions written for it before any run ([`eval/retrieval_v2/change_v2.jsonl`](../../eval/retrieval_v2/change_v2.jsonl)):

| change_v2 (8 queries) | recall@10 | MRR@10 | temporal acc |
| --- | ---: | ---: | ---: |
| R2 | 0.875 | 0.792 | 1.000 |
| R3 soft, before fix | 0.438 | 0.812 | 0.125 |
| R3 soft, after fix | 0.875 | 0.719 | 1.000 |
| R3 hard, before fix | 0.438 | 0.719 | 0.125 |
| R3 hard, after fix | 0.812 | 0.713 | 0.875 |

After the fix, soft scoping no longer loses a version on change questions. It still ranks one gold article second instead of first compared with R2 (MRR 0.72 vs 0.79), so on comparisons it is neutral at best.

**Post-fix re-run of dev and test** (labelled as such; this test run is informed by the earlier test result):

| | recall@10 | MRR@10 | nDCG@10 | temporal acc | leakage@5 |
| --- | ---: | ---: | ---: | ---: | ---: |
| test R3 before → after | 0.968 → 0.978 | 0.850 → 0.858 | 0.880 → 0.890 | 0.800 → 0.867 | 0.011 → 0.011 |
| test R4 before → after | 0.962 → 0.973 | 0.849 → 0.857 | 0.878 → 0.889 | 0.833 → 0.900 | 0.011 → 0.011 |
| dev R4 before → after | 0.969 → 0.969 | 0.867 → 0.867 | 0.900 → 0.900 | 1.000 → 1.000 | 0.000 → 0.016 |

On test after the fix, R2 → R3 is MRR +0.038 [+0.008, +0.073] (6/1) and nDCG +0.024 [+0.004, +0.049], with no temporal losses. The definitions account for most of it. R2 → R4 is MRR +0.036 [+0.007, +0.072]. The dev leakage increase is one query (dev-rep-02), which names the 2012 Code: its articles now appear, labelled `no_longer_in_force`, as intended.

Results: `eval/results/ablation_change_v2_20261129T092341.json` (before), `…T092543.json` (after), `ablation_dev_20261129T092858.json`, `ablation_test_20261129T093153.json`.

### 5.2 Other limits

- **Accent-free queries** are the weakest category (MRR 0.44). Bigrams help a little. A diacritic-restoration step before search is the obvious next experiment.
- **Near-duplicate articles** (Social Insurance Law 2024 repeats "điều kiện hưởng lương hưu" for compulsory and voluntary insurance) need either the chapter in the ranking signal or a clarifying question.
- **Graph edges.** The 223 citations from Decree 145 to the Labour Code are still `candidate` (unreviewed), so the default graph does not use them. Reviewing them (M3 review queue) is a precondition for testing `cited_by` expansion fairly.
- **Out-of-corpus questions** always return something; retrieval has no "nothing relevant" signal. The agent's sufficiency check handles this today.
- **Benchmark.** Single author, 96 test queries, small categories (2–5 queries). A second annotator and 3–5× more change and accent-free questions are the next most useful additions.

## 6. Reproduce

```bash
uv run vietlaw eval ablation --queries eval/retrieval_v2/dev.jsonl  --configs R0,R1,R2,R3,R4,R1-minmax,R1-unigram,R3-off
uv run vietlaw eval ablation --queries eval/retrieval_v2/test.jsonl --configs R0,R1,R2,R3,R4,R0-notemporal,R1-notemporal
HF_HUB_OFFLINE=1 uv run vietlaw eval ablation --queries eval/retrieval_v2/test.jsonl --configs R4,R5
```
