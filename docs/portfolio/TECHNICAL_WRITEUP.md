# VietLaw Agent: technical write-up

A Vietnamese legal research system built over eight milestones in November 2026. This is the engineering story: what was tried, what the measurements said, and what is still wrong. Numbers are from [../eval/M7_evaluation_and_ablation.md](../eval/M7_evaluation_and_ablation.md), [../eval/M4_retrieval_ablation.md](../eval/M4_retrieval_ablation.md) and [../eval/M5_agent_benchmark.md](../eval/M5_agent_benchmark.md) unless stated. **Measured results and hypotheses are marked as such.**

## 1. The problem

A legal answer has to survive one question from the reader: *"where does it say that?"* For Vietnamese law that question has three parts.

- **Which provision?** A citation is to a Điều, Khoản or Điểm.
- **Which version?** The retirement age on 15 March 2019 comes from the 2012 Labour Code, not the 2019 one that replaced it in 2021.
- **From where?** The text has to trace back to an official publication.

The target was narrow on purpose: every citation the system returns is verbatim text of a stored provision that was in force on the date the answer is about. When that cannot be shown, it declines.

## 2. Why basic RAG was not enough

The first working version was the standard pattern: chunk, embed, retrieve the top results, generate. Three failures showed up, and each one was then measured.

| Failure | Measurement |
| --- | --- |
| **Stale law is retrieved.** Two codes with the same title cover the same topics in similar words; the embedding model has no notion of "in force" | Without a date filter, 26–35% of the top-5 results came from versions not in force on the question's date (held-out: 0.267 for dense-only; M4 set: 0.30–0.35) |
| **Names are not resolved.** "Điều 98 Bộ luật Lao động" ranked a decree's Điều 98 above the code's | Exact-citation accuracy: 1 of 10 for hybrid search without entity resolution (M4 test) |
| **Nothing checks the answer.** One-shot generation states things its retrieved text does not support | The plain-RAG baseline returned an unsupported claim in about a quarter of its answers (M5, 24 dev questions) |

None of these is fixed by a better embedding model or a longer prompt. They are missing *facts*: which law a name refers to, when a text applied, and whether a quote exists.

## 3. Why an ontology

Those facts need somewhere to live. The ontology is four layers and a set of typed, evidenced edges:

```
LegalWork      the law across time            work:45-2019-qh14
LegalDocument  one publication                doc:congbao:45-2019-qh14
LegalVersion   text valid over an interval    ver:45-2019-qh14:2021-01-01
LegalProvision one Điều / Khoản / Điểm        ver:45-2019-qh14:2021-01-01#dieu-113/khoan-1
```

Design choices worth defending:

- **A replacing law is a new work; an amendment is a new version of the same work.** It matches how the law is cited and keeps each work's versions on one non-overlapping timeline.
- **Identity never comes from text.** A work's key is built from its number (and issuer, for local numbers that repeat across provinces). The document type is left out because the gazette labelled the 2019 Labour Code a "Nghị quyết".
- **Every edge has a status and a source.** `candidate` edges are extracted but unreviewed; retrieval follows only `validated` and `structural` ones by default.
- **History is immutable in the database.** Triggers reject an edit to a provision's text. An update has to build a new version.
- **Relational storage, not a graph database.** The deepest query is a short replacement chain; keeping graph, text and audit in one transactional store was worth more than traversal syntax.

**Measured:** 0 blocking integrity violations on the real data; relationship precision 8 of 8 judged; relationship recall 8 of 11. **Known defect:** the three missing relationships sit in prose the extraction rules do not cover.

## 4. How temporal modeling gives version correctness

A version holds a half-open interval. "In force on *d*" is one predicate:

```
valid_from <= d AND (valid_to IS NULL OR valid_to > d) AND status <> 'draft'
```

The design decision is not the predicate. It is that **the same predicate is used in four places**: the version resolver, the retrieval filter, the agent's status tool, and the answer verifier. They cannot disagree, because there is only one implementation.

Around it: clauses can carry their own window; the date of the law (`as_of`) and the date of the facts (`fact_date`) are separate inputs; effective dates carry a certainty and the sentence they came from; transition rules are stored and shown, never applied.

**Measured:** version resolution 21 of 21 on a gold set; adding the temporal filter to the full pipeline cut stale results in the top 5 from 26% to 7% and raised MRR@10 by 0.11 (interval +0.02 to +0.24) on the held-out set.

**The cost, also measured:** a question about a law no longer in force ("which law did the 2014 Social Insurance Law replace?") is found only *without* the filter. Correctness for the common case was bought with a failure on a rarer one.

## 5. Why citation grounding matters

The verifier is ordinary code that runs after the model. A citation is accepted only if:

1. the provision id exists in the store;
2. the provision was retrieved by a tool **in this run** (the model cannot cite from memory);
3. the quote is verbatim in the provision's text;
4. the citation names the article the provision actually is;
5. the provision was in force on the answer's date;
6. the quote is not an instruction-like sentence planted in a source.

A claim whose basis fails is removed. An answer with nothing left becomes an abstention.

This moves trust from the model to a check anyone can read. It is also why the agent's "0% hallucinated citations" is not a boast: it is true **by construction**, since failing citations are never returned. The informative numbers are elsewhere: how often the agent answers at all, and what the verifier's own error rate is.

**Measured:** on 32 correct answers and 229 injected faults (fabricated quotes, unknown provisions, never-retrieved provisions, wrong article, out-of-date citations), the verifier accepted all 32 and caught all 229.

**What it does not show:** that conclusions are legally right. The faults are single and synthetic. No lawyer has read the answers.

## 6. Why one bounded agent

The agent plans, calls tools and writes. It has 14 read-only tools, of which 6 to 10 are offered per question depending on intent; a budget of 8 tool calls, 180 seconds and 400k tokens; and two repair rounds.

The split between model and code is the design:

| The model decides | Code decides |
| --- | --- |
| The plan's sub-questions | Which tools are offered |
| Which tool to call, with which arguments | Every limit and timeout |
| When it has read enough | Whether the evidence is sufficient |
| The wording of the answer | Whether each citation is real, and how the run ends |

**Why not several agents.** There is one task. A second agent adds a hand-off where evidence ids can be dropped, and no benchmark result asked for it.

**The honest result:** on 24 dev questions the agent scored 19 on the correctness proxy and plain RAG scored 18. That is not a measurable difference. What the agent bought was different: it returned no unsupported claim, and it handled comparisons and history through tools. It cost about three times the input tokens and timed out on 3 questions.

**The main finding of the held-out run:** three of five failures had one cause. The verifier's rule "an answer needs a provision in force on the answer's date" is right for "what is the law?" and wrong for "what did this repealed article say?". The agent abstains on those. It was invisible on the earlier benchmark, which had few such questions. That is a design defect in the answer contract, found by evaluation, and not yet fixed.

## 7. Why the update pipeline is deterministic

Publishing a legal update changes what every later answer says. That step must be repeatable, reviewable and reversible. So the pipeline is a state machine with a transition table, and no model call decides anything:

`Discover → Fetch → Parse → Ground → Validate → Detect changes → Impact → Stage → Index → Evaluate → approval → Publish | Rollback`

- **Idempotency.** An event's key is a hash of source, identifier, content tag and metadata. The same event returns the same job. Writes below it are idempotent too: content-addressed files, unique edges, chunk ids derived from provision ids, embeddings keyed by text hash.
- **Staging is a dry run.** The update is applied inside a savepoint, an index is built, gates run, a fingerprint of the plan is stored, and everything is rolled back except the computed embeddings.
- **Approval binds to the fingerprint.** If the corpus changed between review and publish, nothing is released and the job is staged again.
- **Incremental indexing.** Each index version is its own Qdrant collection; unchanged chunks are copied, changed payloads are updated without re-encoding, only new text is embedded. Release and rollback are alias swaps.
- **Failures are classified.** Transient ones retry with backoff, then go to a dead letter and can be resumed; permanent ones fail at once with a report.

**Measured:** 15 of 15 scenarios pass, including a duplicate event, a metadata-only change with zero re-embedding, an injected embedding outage, a stale plan and a rollback.

**What that does not show:** the scenarios use a 3-article synthetic law from a local folder. Real gazette files at volume and real network failures are untested.

The trade-off accepted: with no LLM in the loop, the pipeline cannot read a repeal list written in prose its rules do not cover. A bounded LLM extraction step that produces *candidate* edges for review is the natural next step; it was not built.

## 8. How the existing embedding model is reused

The project came with a separate embedding fine-tuning codebase that had to stay untouched. The integration is one adapter:

- `encode_queries` and `encode_documents`, using the checkpoint's own `query` and `document` prompts and normalised vectors;
- backend chosen by configuration: the public `google/embeddinggemma-2` by default, or a local checkpoint directory loaded read-only;
- no import from the training project, no writes to a checkpoint, no fine-tuning inside ingestion;
- vectors cached in PostgreSQL by `(text hash, model version, prompt)`.

**What can be claimed:** all results use the public model. **What cannot:** any benefit from fine-tuning. The only local checkpoint is a 50-step smoke run, so no comparison was run.

## 9. What the evaluation shows

Method: questions written before the code ran on them; a held-out split run once; metrics computed by code, no LLM judge; paired bootstrap intervals; a manifest that pins every benchmark file by hash.

| Finding | Evidence | Strength |
| --- | --- | --- |
| Entity and citation resolution is where retrieval gains come from | Entity accuracy +0.38 [+0.19, +0.58], no losing question (held-out); recall@10 +0.20 [+0.12, +0.28] on 96 M4 queries | Strong |
| The temporal filter keeps stale law out | Leakage 26% → 7%; MRR +0.11 [+0.02, +0.24] | Strong |
| Hybrid search beats dense search | No measurable difference on two benchmarks | **Not supported** |
| Ontology lists and graph expansion help ranking | No measurable benefit on the held-out set | **Not supported** |
| The verifier catches faulty citations | 229 of 229 synthetic faults, 0 false alarms | Strong, for synthetic single faults |
| The agent is more correct than plain RAG | 19 vs 18 of 24 | **Not supported** |
| The agent returns fewer unsupported claims | 0 vs about a quarter of baseline answers | Supported, partly by construction |
| End-to-end quality | 77% of 22 held-out questions that ran; 61% of all 28 | Weak: small, one run, 6 lost to quota |

Two results changed my view of my own earlier numbers. The M4 retrieval set gave recall@5 of 0.94; the independent M7 set gave 0.72, because it had question types M4 did not. And nine overlaps were found among older benchmark files. Both are reported rather than removed.

By the rule "do not keep what does not show a benefit", graph expansion should be the first thing switched off. It is still on. That decision is open.

## 10. Productionisation

What was done and verified locally: strict typing and lint, 590 tests, migrations validated up and down, a production-style Docker stack that starts from an empty database behind a reverse proxy, health and readiness probes, rate limits, a backup and restore drill, and a CI pipeline that publishes images only when every check passes.

What was not: a public deployment, a CI run (the repository has no remote), load testing, user accounts, alerting. The system is labelled not production-ready in [../PRODUCTION_READINESS.md](../PRODUCTION_READINESS.md).

## 11. What remains wrong

1. Questions about repealed or future texts end in abstention.
2. A document number does not always pin its work when two laws share a title.
3. Three stated relationships are missing.
4. Abstention quality is unmeasured; the held-out agent run is incomplete.
5. No lawyer has reviewed anything.
6. Six legal works, one source.

## 12. What I would do differently

- **Write the benchmark first, and larger.** The most useful finding came from questions the earlier benchmark did not contain.
- **Budget the evaluation runs.** Losing 6 of 28 held-out questions to a daily quota cost the abstention measurement.
- **Define the answer contract before the verifier.** "What is the law" and "what did this text say" needed different rules from the start.
- **Ablate before adding.** Graph expansion was built before there was a measurement asking for it.
