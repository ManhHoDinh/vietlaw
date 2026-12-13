# M4 Learning Notes: ontology-grounded hybrid retrieval

Read alongside [../RETRIEVAL.md](../RETRIEVAL.md) (how it works), [../eval/M4_retrieval_ablation.md](../eval/M4_retrieval_ablation.md) (what it measured) and `src/vietlaw/retrieval/`. Examples are real queries and provisions from the stored corpus (two Labour Codes, two Social Insurance Laws, Decree 145, an amending law not yet in force) unless marked synthetic.

Try it:

```bash
uv run vietlaw retrieve "khoản 2 Điều 98 Bộ luật Lao động" --trace          # citation pinned, clause passage
uv run vietlaw retrieve "Bộ luật Lao động 2012 quy định tuổi nghỉ hưu thế nào?"  # old law named: labelled, not hidden
uv run vietlaw retrieve "Tuổi nghỉ hưu thay đổi thế nào giữa năm 2020 và năm 2022?" --trace
uv run vietlaw retrieve "Người lao động là gì?" --preset R2                   # compare with --preset R3
uv run vietlaw eval ablation --queries eval/retrieval_v2/dev.jsonl --configs R0,R1,R2,R3,R4
```

## 1. Information retrieval in one page

A retrieval system takes a **query** and a **collection** and returns a **ranked list**. Everything downstream (the agent, the answer, its citations) can only use what is in that list. Three ideas carry most of the field:

- **Index** ahead of time so the query side is cheap: an inverted index (word → documents) for lexical search, a vector index (document → embedding) for dense search.
- **Score** each candidate for the query, then **rank**. The score only has to order candidates well; its absolute value rarely means anything, which is why mixing scores from two systems is tricky (§4).
- **Measure** with judgements: which items are relevant to which query, ideally written before looking at the system's output (`eval/retrieval_v2` was written before any M4 code ran).

The ranking unit matters. VietLaw indexes **chunks** (one per Điều, split if long), ranks **articles** (the best chunk of each article counts), and then selects **clauses** inside each article as passages (§9). Gold labels follow the same three levels.

## 2. Sparse (lexical) vs dense retrieval

**Lexical (sparse).** Represent text as the words it contains; score by overlap, weighting rare words more. BM25:

```
score(q, d) = Σ_t∈q  idf(t) · tf(t,d)·(k1+1) / (tf(t,d) + k1·(1 − b + b·|d|/avgdl))
```

`idf` rewards rare words ("thử", "mai táng"), `k1` saturates repetition, `b` normalises for length. It is exact and explainable: "Điều 98", "145/2020/NĐ-CP" and "mức tham chiếu" either occur or not. It fails on **vocabulary mismatch**: "nghỉ phép" vs the law's "nghỉ hằng năm", "công ty" vs "người sử dụng lao động".

**Dense.** Encode query and document into vectors with a trained model and score by cosine similarity. It handles paraphrase ("bị ốm phải nghỉ việc" finds "chế độ ốm đau") but is fuzzy on exact identifiers and numbers, and it has to be used exactly as trained. Here: EmbeddingGemma 2 through the adapter, `prompt_name="query"` for the question and `"document"` for chunks (the same prompts the model was trained with), normalised vectors, cosine distance. M4 never re-encodes documents; it encodes each query once (`encode_query`) and reuses the vector for every filtered run.

**Vietnamese specifics.** Vietnamese is written in syllables separated by spaces; words are often two syllables ("thử việc", "nghỉ hưu"). VietLaw tokenizes by syllable, which is simple and robust, and adds an **accent-free copy** of each chunk so "thu viec" matches "thử việc". M4 measured one cheap step towards word segmentation: a bonus for adjacent syllable pairs of the query that occur in the chunk (`bigram_weight`). It helped a little on dev (MRR +0.017, 4 wins / 0 losses), so it is on from R1; on test the effect pointed the same way but was not significant (MRR +0.010, interval −0.000 to +0.025). A real segmenter (VnCoreNLP, pyvi) was not tried: it would change the index, and the bigram result suggests the remaining headroom on this corpus is small.

**On dev (R0 dense vs lexical-only vs R1 hybrid):** dense alone recall@10 0.72, lexical alone 0.73, hybrid 0.80. Neither single method dominates; they fail on different queries, which is exactly when fusion pays.

## 3. Why hybrid search helps legal retrieval

Legal questions mix two kinds of signal in one sentence: **identifiers** ("khoản 2 Điều 98", "Nghị định 145", "Luật BHXH 2014") that lexical matching gets exactly right and embeddings blur, and **concepts** ("bù thiệt hại", "nghỉ giữa giờ") that embeddings bridge and BM25 misses. A hybrid keeps both candidate lists and merges them. Every R1 → R5 configuration in the ablation is hybrid; turning lexical off (R1 → "lexical only" in reverse) cost recall@10 −0.075 with a CI excluding zero on dev.

## 4. Reciprocal Rank Fusion, and when to fuse scores instead

RRF ignores scores and uses only positions:

```
RRF(d) = Σ_lists  w_list / (k + rank_list(d))        k = 60 by default
```

A document ranked 1st by one list and 3rd by another gets 1/61 + 1/63. Being near the top of *several* lists beats being first in one. `k` flattens the curve: with k = 60 the gap between rank 1 and rank 10 is small, so agreement matters more than any single list's opinion.

**Score fusion** (CombSUM) adds scores, which needs them on one scale. BM25 is unbounded and grows with query length; cosine here sits around 0.3–0.8. Adding them raw lets BM25 decide everything. Two calibrations are implemented: **min-max** per list (best = 1, worst = 0) and **z-score** per list. Both were compared on dev: min-max was +0.019 MRR over RRF with a CI from −0.024 to +0.068: no measurable difference. RRF stays the default because it needs no calibration and does not break when one list's score distribution shifts (a new embedding model, a different query length).

Weighted RRF (vector × 2, lexical × 2) was worse on dev in both directions: each list contributes something the other lacks.

## 5. Query understanding

Before searching, read what the question says about **time** and **instruments**:

- **Dates.** "Vào ngày 15/3/2020", "năm 2019", "trước ngày 01/01/2021" (→ 31/12/2020), "trước và sau ngày 01/7/2025" (both days). A year means its last day.
- **A year is not always a date.** "Bộ luật Lao động năm 2012" names a law; "nghỉ lễ, tết năm 2020" is a moment. The rule: a law word within the previous six words makes it a law's year, unless an unambiguous time word ("vào", "trong", "giữa") is right before "năm". A unit test caught the first version of this rule failing on "Luật Đầu tư năm 2026": accent-free "tư" (đầu tư) equals "từ" (from), which the rule treated as a time word.
- **Intent.** `change` ("thay đổi thế nào giữa …", "so với hiện nay"), `original` ("bản gốc"), else `applicable`. A change question needs *both* versions; an applicable question needs exactly one.
- **Cues.** Definition ("là gì", "thế nào là"), effectivity, implementing ("nghị định hướng dẫn"), current ("hiện hành").

Everything is a rule so it can be traced and tested. The cost is coverage: phrasings the rules do not know fall back to "today".

## 6. Entity-aware retrieval

An **entity** here is a legal work (or authority, or defined term). Resolution turns words in the query into ids, with a method and a confidence: exact number (1.0) → short number "Nghị định 145" (0.95) → title + year "Luật BHXH 2014" (0.95) → title + cue "Bộ luật Lao động cũ" (0.85) → title + the date (0.8) → implementing decree of a named law (0.7). Abbreviations (BLLĐ, BHXH) and informal names ("luật lao động") are expanded first.

What it buys: R1 → R2 (entities, citations and query dates together) is the largest step of the ladder. On test: recall@10 +0.20, MRR +0.18, temporal accuracy +0.37, all with intervals well above zero and at most one losing query. Three things happen in that step:

1. **Citation pinning.** "khoản 2 Điều 98 Bộ luật Lao động": R1 ranked Decree 145 Điều 98 first (same number, wrong instrument); R2 pins the Labour Code's Điều 98 and shows khoản 2 as the passage.
2. **Named-version widening.** "Bộ luật Lao động 2012 quy định tuổi nghỉ hưu thế nào?": the 2012 Code is not in force, so a date-filtered search can never find it. Resolution names it, the pipeline searches that version too, and labels every item from it `no_longer_in_force: ended 2021-01-01 (replaced by 45/2019/QH14 from 2021-01-01)`. The law is never *presented* as current.
3. **Dates in the text.** "Vào năm 2019, … kết hôn được nghỉ mấy ngày?" is answered from the 2012 Code (Điều 116), not today's.

**Failure mode to remember:** false positives. "xử lý **kỷ luật lao động**" contains "luật lao động" and was first resolved as the Labour Code (dev-sem-06). Fixed by refusing a title right after "kỷ" or "pháp". Entity accuracy on test went from 0.55 (no resolution: correct only when the gold set is empty) to 1.00.

## 7. Ontology filtering and query expansion

Once the works are known, the search can be **scoped** to them. Two modes:

- **soft**: keep the unscoped lists and add lists searched only inside the named works (or a named document type, or authority). Items in scope get more RRF votes; nothing is excluded.
- **hard**: search only inside the scope; fall back to the unscoped search if the scope returns nothing.

Over-filtering is the risk. "Tiền lương làm thêm giờ … và cách tính theo nghị định hướng dẫn" names a document *type*; a decree-only scope crowded the Labour Code article out of the top 10 (dev-multi-01). The fix: no generic-type scope when the question asks for implementing detail, because it wants the law *and* the decree. On dev, soft and hard scoping were within noise of no scoping: the entity stage had already put the named works on top. The test split then exposed a second over-weighting case: "Bộ luật Lao động 2012 và 2019 …" gives the 2019 Code an extra scoped list but not the 2012 one, and the old article drops out (two change questions). Soft scoping is still a vote, and uneven votes are a bias. Because it was found on test, the fix (one scoped list for every named work) was judged on 8 new change questions written for it: temporal accuracy 0.125 → 1.00. Only then was test re-run, and that re-run is labelled as post-fix in the report.

**Concept expansion** adds the law's wording for everyday words ("nghỉ phép" → "nghỉ hằng năm", "tăng ca" → "làm thêm giờ") to the lexical query at half weight. On dev it changed one query by one rank. Dense retrieval already bridges most of these; expansion matters more when the embedding model is weak on a register (accent-free text, slang).

**Definitions.** "Người lao động là gì?" should return the clause that defines it (Điều 3 khoản 1), not an article that uses the phrase. Terms are read from "Giải thích từ ngữ" articles and used only when the term is the *subject* of the definition question. The first version used any term anywhere in the question, so "điều kiện hưởng lương hưu theo Luật Bảo hiểm xã hội 2014 **là gì**" pulled in the definition of "bảo hiểm xã hội" at rank 1.

## 8. Graph expansion

The ontology is a graph: provisions cite provisions, decrees implement laws, laws replace laws, terms are defined in clauses. **Graph retrieval** adds neighbours of good hits that the query never mentions: the decree article that details a law article, the clause a hit cites, the counterpart of an old article in the law that replaced it.

It must be **bounded**. The Labour Code's provisions cite each other hundreds of times; two hops from any article reaches most of the Code. Here: top 5 seeds, ≤ 2 neighbours each, ≤ 5 in total, one hop, only validated or structural edges, only versions applicable on the date (or named), and each neighbour ranks below its seed (score × 0.5) with its reason and edge id in the trace.

**What M4 measured:** no ranking change on dev at any budget, with or without unreviewed (`candidate`) edges; on test, one change question gained the other version (temporal accuracy) and one query lost a recall item. Reasons, from the trace: (1) the citation edges that would help most (Decree 145 → Labour Code, 223 of them) are still `candidate` status, so the default excludes them; (2) when included, the neighbours they add are mostly already in the top 10 from direct retrieval; (3) the corpus is small and dense, so direct retrieval rarely misses a neighbour. One case where it matters by construction is a **change question**: the lineage edge (old article ↔ new article, via text alignment along the REPLACES edge) brings the other version's counterpart next to its seed. Graph expansion stays on in the default preset because it is cheap (~80 ms) and its additions are visible and reasoned, but no improvement is claimed.

## 9. Reranking

A **bi-encoder** (the embedding model) encodes query and document separately, which is what makes indexing possible. A **cross-encoder** reads query and document *together* and outputs one relevance score: much better at "does this provision answer *this* question", and far too slow to run over the collection. So it only reorders the top N of the fused list.

`BAAI/bge-reranker-v2-m3` (multilingual, Apache-2.0, already in the local Hugging Face cache) was evaluated as R5. It never moves an exact citation and never adds candidates. On dev it did not help (MRR −0.015, interval −0.069 to +0.035; hit@1 fell from 0.82 to 0.74); on test it pointed the other way (MRR +0.042, interval −0.017 to +0.104). It took about 30 s per query on this CPU. It is off by default and available per request. Lesson: a strong general-purpose reranker is not automatically better than a hybrid ranking that already uses exact legal identifiers, and its cost has to be measured, not assumed.

## 10. Recall vs precision, and retrieval recall vs answer quality

- **Recall@K**: what fraction of the relevant items is in the top K. The ceiling for the agent: it cannot cite what retrieval did not return.
- **Precision** (MRR, hit@1, nDCG): how high the relevant items sit. It decides what fits in the model's context and what the model reads first.
- They trade off: wider candidate sets and graph expansion raise recall and dilute precision.

High retrieval recall is **necessary, not sufficient** for good answers. The agent can still misread a provision, pick the wrong one of two retrieved versions, or ignore a transition rule. That is why M4 also measures things the agent depends on but recall does not show:

- **leakage@5**: share of the top 5 from a version *not* applicable on the question's date. Plain RAG without the temporal filter: 35% on dev. A model given that list would quote superseded law as current.
- **temporal_acc**: the top item is from the right version and carries the right status.
- **provision_recall@5**: the clause that holds the answer is among the selected passages, not just its article somewhere in the list.

## 11. Reading the metrics

| Metric | Read it as |
| --- | --- |
| recall@10 = 0.93 | 93% of relevant articles (graded ≥ 1) appear in the top 10, averaged over queries |
| MRR@10 = 0.85 | the first answering article is, on average, around rank 1.2 (1 / 0.85) |
| nDCG@10 | rewards answering (grade 2) articles more than context (grade 1), and early ranks more than late |
| hit@1 | the top item answers the question |
| CI [−0.024, +0.068] | the difference could plausibly be zero: report "no measurable difference" |

Small sets move in big steps: on 38 queries one query is 0.026 of a mean. Always look at **wins/losses** next to a difference (a +0.02 that is 1 win and 0 losses is one query) and at the **category counts** (a category of 1 query proves nothing). The paired bootstrap resamples *queries*, keeping each query's pair of scores together, so it measures whether the change helps queries, not whether two averages differ.

## 12. Search error analysis

A method that works:

1. List every query whose gold article is not in the top 5 (`failures` in the report JSON), for the configuration you care about.
2. For each, read the trace: what did analysis, entities and citations decide? Which lists found the gold item, at what rank?
3. Put each failure in **one** bucket: query understanding (date, intent, entity), vocabulary mismatch, near-duplicate provisions (two articles with the same heading), temporal (wrong version), passage selection, gold label error.
4. Fix the bucket with a rule that generalises, on dev only; re-run; check nothing else moved.

The dev round of M4 found four defects this way: per-date runs double-counting law in force on both dates, the "kỷ luật lao động" entity false positive, definitions triggered by any term in the question, and a decree-only scope crowding out the law. None was visible from the averages.

## 13. Exercises

1. Run `vietlaw retrieve "Luật số 24/2026/QH16 có hiệu lực từ ngày nào?" --trace`. Which stage brings the amending law back, and what status does it carry? Run it again with `--as-of 2027-06-01`.
2. In `eval/retrieval_v2/dev.jsonl`, find a query where R0 (dense) beats R1 (hybrid). Read both rankings in the report's `top` field. Why does lexical evidence hurt there?
3. Set `rrf_k=5` and `rrf_k=200` in a variant (`eval/retrieval_ablation.variants`). Predict the effect on MRR before running it on dev.
4. Add one thesaurus entry from your own usage. Show on dev that it changes at least one ranking and breaks none.
5. Write five new test-style queries for a category with one dev query (`temporal_change`). Label them from the text *before* running anything.
