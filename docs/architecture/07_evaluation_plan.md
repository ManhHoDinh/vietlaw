# Evaluation and Ablation Plan (v2)

The current state is in [../EVALUATION.md](../EVALUATION.md) and [../eval/M7_evaluation_report.md](../eval/M7_evaluation_report.md): 21 scorable retrieval queries per split, and agent runs of 18/24 (test) and 17/24 (dev). That is too small to tell methods apart. **The benchmark comes before any v2 feature** (v2-M1).

The protected Meddies evaluation pipeline and its baseline metrics are not touched. VietLaw's evaluation is separate and only *loads* models through the adapter.

## 1. Benchmark (v2-M1)

| Set | Size target | Gold label | Who writes / checks |
| --- | --- | --- | --- |
| Retrieval QA | ≥ 150 queries (dev 50 / test 100, test frozen) | Relevant provision IDs (version-specific) | Written by us **before** running the system; each checked against the official text |
| Temporal | ≥ 60 (same split rule) | (work, date) → version / provision; includes not-yet-effective, repealed, gap, split-effectivity, transition cases | Same |
| Citation resolution | ≥ 150 mentions from real provisions | mention → target provision (+ version policy) | Same, sampled across types (explicit, anaphora, relative) |
| Entity resolution | ≥ 100 references | string → work id (aliases, abbreviations "BLLĐ", local numbers) | Same |
| Terms | ≥ 60 | query → term + defining provision | After term extraction exists |
| Agent end-to-end | ≥ 60 questions | expected status, required provisions, forbidden citations (not-yet-effective / repealed as applicable) | Same; plus a human legal-accuracy read of a sample (who read it is recorded) |

Discipline:

- The test split is frozen and run **once per milestone**. Fixes are guided by dev only. Every report states which split informed which change (the M7 report already does this).
- Queries are stored with the date they were written and the commit they were written at, so it can be shown that they came before the system was run on them.
- Corpus first: the benchmark needs ~100–300 connected official documents (codes + their decrees + amending laws), ingested in v2-M1.

## 2. Ablation ladder

Each step adds one component to the previous one. All are run on the same frozen test split, with the same index and embedding model.

| Arm | Adds | Main metrics |
| --- | --- | --- |
| A0 | Vector only (Qdrant, as-of filter **off**) | Recall@K, MRR, nDCG@10 |
| A1 | Hybrid (FTS + vector, RRF) | same |
| A2 | + Entity resolution and ontology filtering | same + entity resolution accuracy |
| A3 | + Temporal filtering (as-of / fact date) | + **version accuracy, temporal accuracy** |
| A4 | + Graph expansion | same + context precision (fraction of the evidence pack actually cited) |
| A5 | + Reranking | same + latency |
| A6 | + Citation / claim verification (agent level) | citation accuracy, unsupported claims, abstention quality |
| E-ft | A3 with the fine-tuned embedding (local plug-in), if a real checkpoint exists | Retrieval metrics; reported as "proprietary model" |
| E-prompt | A3 with `title: <document title>` in the document prompt | Retrieval metrics (adapter finding E3) |

A0 with the temporal filter off is deliberate: it shows how often plain RAG returns the wrong version. That is the core claim of the project, and today it is unmeasured.

## 3. Metrics

| Metric | Definition |
| --- | --- |
| Recall@K, MRR@10, nDCG@10 | Over gold provision IDs; a hit on an ancestor or descendant path counts as partial (graded relevance: exact 2, overlapping 1) |
| Version accuracy | Top-1 hit is in the gold version (not just the gold article number) |
| Temporal accuracy | Agent / tool states the correct status on the date (in force / not yet / repealed / gap) |
| Provision accuracy | Cited provision = gold provision (path and version) |
| Citation accuracy | Fraction of mentions resolved to the gold target (top-1), per method |
| Entity resolution accuracy | Top-1 work = gold; ambiguity correctly reported counts as correct |
| Evidence sufficiency | Answered questions whose ledger satisfies the checklist and contains all required gold provisions |
| Unsupported claims | Key points with no verified basis (should stay 0 after the verifier) + human-found misreadings in the sample |
| Abstention quality | Precision / recall of abstention against questions labelled unanswerable from the corpus |
| Latency | p50 / p95 per stage and end to end |
| Cost | Tokens in/out per question, cost if priced (D-013) |
| Tool efficiency | Tool calls per answered question; redundant calls (same tool + same args); budget exhaustion rate |

## 4. Statistics

- **Paired bootstrap** (10k resamples) for differences between arms on the same queries, with a 95% CI reported. A difference whose CI includes 0 is reported as "no measurable difference".
- Per-category results are shown with counts, so small categories are visible as small.
- Agent runs are noisy: each question is run 3 times on test, and both the pass rate and the per-question agreement are reported.

## 5. Gates in the update pipeline

The v2 release gates use the dev subsets: retrieval regression (Recall@10 not lower than released − tolerance), temporal subset 100%, citation subset not lower than released.
