# Limitations

What this system does not do, does badly, or has not been shown to do. Each item says where the evidence is. Read this before trusting a number or an answer.

**This is a research and portfolio system, not a legal service. Nothing it returns is legal advice.**

## 1. Coverage

| Limit | Detail |
| --- | --- |
| **Six legal works** | Labour Codes 10/2012/QH13 and 45/2019/QH14, Social Insurance Laws 58/2014/QH13 and 41/2024/QH15, Decree 145/2020/NĐ-CP, Law 24/2026/QH16. 6 versions, 5,035 provisions, 995 chunks |
| **Two legal areas** | Labour and social insurance. A question outside them should be refused; that behaviour is barely measured (below) |
| **One live source** | The official gazette (congbao.chinhphu.vn). The national legal database (vbpl.vn), which has consolidated texts and status labels, has no adapter |
| **No circulars, no court practice, no local regulations** | Local document identity is modelled (issuer in the key) but no local document is ingested |
| **No official consolidated texts** | Versions are consolidated by this system from amending documents. That consolidation has not been compared with an official "văn bản hợp nhất" |
| **Scanned PDFs** | Text is extracted from the gazette's files; OCR fidelity against the printed page was never measured |

## 2. Legal correctness

- **No lawyer has reviewed any answer.** Every answer metric is a proxy computed by code: expected provisions cited, expected strings present, citations verbatim, dates in range. A conclusion can pass all of them and still misstate the law.
- **The verifier proves grounding, not truth.** It guarantees that each returned citation is verbatim text of a provision that was retrieved in that run and was in force on the answer's date. It does not check that the conclusion follows from the quote.
- **Transition rules are shown, never applied.** If an old version still governs facts that began under it, the system says a rule exists and leaves the reasoning to the reader.
- **Questions about a repealed or not-yet-effective text often fail.** The verifier requires a provision in force on the answer's date. That is right for "what is the law?" and wrong for "what did Điều 115 of the 2012 code say?". Three of five held-out agent failures have this one cause ([eval/M7_evaluation_and_ablation.md](eval/M7_evaluation_and_ablation.md) §6). Not fixed.
- **Ambiguity is sometimes not flagged.** "Điều 54 của Luật Bảo hiểm xã hội" was answered from the 2024 law without saying the 2014 law has a different Điều 54.
- **Known data defects:** three stated relationships are not recorded; a document number does not always pin its work; four clauses of Law 24/2026 are invisible for two months of 2027 ([ONTOLOGY.md](ONTOLOGY.md)).

## 3. Evaluation validity

- **Small samples.** The held-out end-to-end set has 28 questions, 2 per category; 23 are ranked for retrieval. One question moves a category by 50 points. Intervals are printed for that reason and most of them are wide.
- **One author, no second annotator.** The person who wrote the system wrote the questions and the gold answers.
- **The held-out agent run is incomplete.** 6 of 28 questions failed on the model provider's daily quota and were never answered; 5 of those 6 are the unanswerable ones. **Abstention quality is therefore unmeasured.** The reported pass rate is 77.3% over the 22 that ran and 60.7% over all 28.
- **One run per configuration.** Agent results have not been repeated, so run-to-run variance is unknown.
- **Leakage between older benchmark files.** Nine overlaps exist among pre-M7 files; one M4 "held-out" question is also an update-pipeline gate query. M4's 0.94 recall@5 is optimistic; the independent M7 set gives 0.72.
- **The agent is not shown to beat plain RAG on correctness.** On 24 dev questions: agent 19, baseline 18. What the agent adds is measured differently: no unsupported claim returned (the baseline returned one in about a quarter of its answers), at about three times the input tokens.
- **Several components show no measurable benefit** on the held-out set: hybrid over dense, ontology lists, graph expansion. They are still on by default. Reranking was not re-measured.
- **Update-pipeline scenarios are synthetic** (a 3-article law in a local directory). 15 of 15 pass, which shows the workflow logic holds; it says nothing about parsing real gazette files at volume or about network failures.
- **No online evaluation.** There are no users.

## 4. Model and embedding

- **Live runs used one model through one gateway**: `anthropic/claude-sonnet-5@default` via the Kaggle Model Proxy. The default configuration (Anthropic API directly) has not been measured. Cheaper models on that gateway could not fill the answer schema.
- **The embedding model is the public `google/embeddinggemma-2`.** A fine-tuned checkpoint can be plugged in by configuration, but none was evaluated: the only local one is a 50-step smoke run. **No fine-tuning gain is claimed.**
- **The model-version hash is weak** (D-019): it hashes the weights' size, not content, so two same-size checkpoints could share cached vectors. Harmless while only the public model is used.
- **Accent-free queries are weak** in both lexical and dense search.

## 5. Performance and cost

Measured on one developer machine (CPU only), not on a server.

| | Measured |
| --- | --- |
| Retrieval latency | p50 466 ms, p95 775 ms (28 queries) |
| Agent latency | p50 33.9 s, p95 127 s; 1 of 22 runs hit the 180 s limit |
| Agent cost | about $0.12 per question (gateway quota spent ÷ questions); 47k input and 4.3k output tokens per question |
| First index build | about 18 min for 992 chunks on CPU; later builds reuse cached embeddings |
| Reranker | about 30 s per query on CPU: off |

Not measured: concurrent load, throughput, memory, behaviour with a corpus 10× or 100× larger. PostgreSQL full-text search and a 995-point Qdrant collection say nothing about scale.

## 6. Production readiness

Full checklist: [PRODUCTION_READINESS.md](PRODUCTION_READINESS.md). The short version:

- **Never deployed to a public host.** The production-style stack was started and smoke-tested locally only.
- **CI has never run.** The repository has no remote; every CI step was run by hand.
- **No user accounts**, one admin token, no login in the UI, no per-user audit identity.
- **Single process, single host**: in-memory rate limiter, no high availability, no automated off-site backup, no alerting.
- **Stored questions have no retention policy.**
- **Web dependency advisory open**: PostCSS via Next.js 15 (build-time only; fix is a major upgrade).

## 7. Design limits that are deliberate

| Choice | Consequence |
| --- | --- |
| One bounded agent, no multi-agent orchestration | Long comparison questions can run out of time |
| The update pipeline has no LLM step | It cannot read a repeal list written in prose that the rules do not cover (the three missing relationships) |
| Nothing is published without a person | Updates wait for review; there is no automatic freshness |
| Abstain rather than guess | The system refuses some answerable questions (2 of 22 on the held-out run) |

## 8. What would change these

See the roadmap in the [README](../README.md#18-future-roadmap). The three items that would move the most: let an answer about a named old text rest on a historical basis; a second annotator and a legal reviewer on a larger benchmark; the vbpl.vn adapter for official consolidated texts and status.
