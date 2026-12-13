# Interview preparation

How to explain VietLaw in an engineering interview. For each topic: a short answer to say out loud, the detail behind it, the likely follow-up, and where the code is so you can re-read it the night before. Numbers are from the evaluation reports; say the sample size with them.

## How to use this

1. Learn the 30-second and 2-minute versions by heart.
2. For each of the 19 topics, be able to say the short answer **without notes**, then draw the diagram.
3. Rehearse the failure stories in section 4. Interviewers trust a candidate who volunteers what did not work.
4. Open the three files in "re-read the night before" and trace one request through them.

## 1. The pitch

**30 seconds.** "I built a legal research agent for Vietnamese law. The hard part of legal RAG is not finding text, it is knowing *which version* of a law applied on a date and proving a citation is real. So I modelled laws as works, versions and provisions with validity intervals, filtered retrieval by date, let one bounded agent do the research, and had plain code verify every citation before returning it. Updates to the law go through a deterministic, human-approved pipeline."

**2 minutes.** Add: "Plain RAG had three measurable failures. A quarter to a third of top results came from superseded law. A named citation like 'Điều 98 of the Labour Code' ranked a decree's Điều 98 first. And one-shot generation made unsupported claims in about a quarter of answers. I fixed the first with a temporal filter, which cut stale results from 26% to 7%. The second with entity and citation resolution. The third with a verifier that accepts a citation only if it is verbatim text of a provision retrieved in that run and in force on the answer's date; it caught all 229 faults I injected. I also found things that did **not** help: hybrid search over dense, and graph expansion, showed no measurable gain. And the agent was not more correct than plain RAG, 19 against 18 of 24; what it bought was zero unsupported claims at three times the tokens."

## 2. The 19 topics

### Overall architecture

- **Say:** "A modular monolith. PostgreSQL is the source of truth, Qdrant is a derived index, one FastAPI process holds the services, and the LLM is called from exactly one place."
- **Detail:** Packages: `sources`, `ingest`, `grounding`, `ontology`, `legal`, `retrieval`, `agent`, `update`, `eval`. API and CLI are thin adapters. The model decides what to look up and how to word things; code decides tools, limits, verification and publication.
- **Follow-up, "why not microservices?":** One developer, one deployment, and staging an update needs one transaction across text, graph and audit. I would split out the embedding service first, because it is the only part with a different resource profile.
- **Code:** `api/main.py`, [../ARCHITECTURE.md](../ARCHITECTURE.md).

### Ontology

- **Say:** "Four layers. A work is the law across time. A document is one publication. A version is the text valid over an interval. A provision is one article or clause of one version."
- **Detail:** It follows the FRBR idea that legal identifiers such as ELI use. A replacing law is a new work; an amendment makes a new version of the same work. Identity comes from the number and issuer, never from the title or the document type.
- **Follow-up, "why did you need it?":** Because "Bộ luật Lao động" is two different codes and a chunk of text cannot tell you which, or when it applied.
- **Code:** `ontology/vocabulary.py`, `db/models.py`, `ingest/ids.py`.

### Knowledge graph

- **Say:** "It is an edge table in PostgreSQL, not a graph database. Edges are typed, such as amends, replaces, repeals and implements, and each carries an effective date, the source document, an evidence span and a status."
- **Detail:** A vocabulary module states the allowed source and target types per relationship; a validation rule rejects edges outside it. Statuses: candidate, validated, structural, flagged, rejected. 25 relationships on six works.
- **Follow-up, "why no Neo4j?":** The deepest query is a short replacement chain. One transactional store keeps the graph consistent with the text and the audit log. My revisit trigger is a query that needs variable-depth traversal; I would try a PostgreSQL graph extension before adding a second database.
- **Be honest:** relationship recall is 8 of 11 against gold. It is small.

### Temporal legal modeling

- **Say:** "Each version has a half-open interval, valid-from inclusive and valid-to exclusive. 'In force on a date' is one predicate, and the resolver, the retrieval filter, the agent's tools and the verifier all call the same one."
- **Detail:** Clauses can have their own window. `as_of` is the date of the law, `fact_date` the date of the facts. Effective dates carry a certainty and the sentence they came from. Old versions are closed, never edited; triggers enforce it. Record time is kept separately from valid time.
- **Follow-up, "what about transition rules?":** Stored and shown to the user, never applied. Applying them is legal reasoning I cannot verify.
- **Numbers:** 21 of 21 version resolutions correct.
- **Code:** `legal/temporal.py`, `legal/versions.py`.

### Citation grounding

- **Say:** "Two directions. Inbound: references written in the law, like 'khoản 2 Điều này', are parsed and resolved to provisions with a status and confidence. Outbound: every citation in an answer is verified by code."
- **Detail:** The verifier's six checks: provision exists; was retrieved in this run; quote is verbatim; the named article matches; in force on the answer's date; not an instruction-like sentence.
- **Follow-up, "so zero hallucinations?":** "Zero returned, by construction, because failing citations are withheld. That is why I do not quote it as a quality number. The real measurement is fault injection: 229 of 229 faults caught, 32 of 32 correct answers accepted. And it proves grounding, not that the legal conclusion is right."
- **Code:** `agent/verifier.py`, `grounding/citation_resolver.py`.

### Hybrid retrieval

- **Say:** "Lexical search in PostgreSQL and dense search in Qdrant, fused with reciprocal rank fusion, inside a pipeline that first works out the date and the law the question names."
- **Detail:** Stages: analysis, temporal scope, entities, citation pins, lexical and dense runs, fusion, temporal check, bounded graph expansion, optional rerank, evidence items. Every stage is a switch.
- **Follow-up, "did hybrid help?":** "Not measurably. Dense to hybrid had an interval including zero on both benchmarks. I kept lexical because exact citation and number lookups run on it, which is a design argument and not an empirical one, and I say so in the report."
- **Why RRF:** it needs no score calibration between two very different scorers; min-max and z-score fusion showed no gain on dev.
- **Code:** `retrieval/pipeline.py`, `retrieval/fusion.py`.

### Embedding integration

- **Say:** "One adapter with `encode_queries` and `encode_documents`. The model is a configuration value. I never import or modify the training project."
- **Detail:** Uses the checkpoint's own query and document prompts, normalised vectors. Default is the public EmbeddingGemma. Vectors are cached by text hash, model version and prompt.
- **Follow-up, "did fine-tuning help?":** "I cannot say. The only local checkpoint was a 50-step smoke run, so I evaluated only the public model and claim nothing."
- **Known weakness:** the model-version hash uses the weights' size, not content. Harmless with one model; I would fix it before plugging in a second.
- **Code:** `retrieval/embedding.py`.

### Agent runtime

- **Say:** "PydanticAI. One agent, a typed output schema, dependency-injected services, and hard usage limits."
- **Detail:** Seven stages: analyse (code), plan (one model call), research loop, sufficiency (code), verify citations (code), validate claims (code), finalise. Budgets: 8 tool calls, 180 s, 400k tokens, 2 repair rounds, 20 s per tool.
- **Follow-up, "why not LangGraph or multi-agent?":** One task, no measured need. Each extra agent is a hand-off where evidence ids can be lost.
- **Code:** `agent/research.py`.

### Tool calling

- **Say:** "Fourteen read-only tools with typed inputs and outputs. Arguments are ids, document numbers, dates and search words. Never SQL, never a URL."
- **Detail:** A wrapper gives every tool a timeout, a savepoint, a trace step and a permission. An argument error goes back to the model as a retry; another exception becomes a typed failure; a tool that fails twice is withdrawn. A run is offered a subset by intent.
- **Good story:** the historical demo. The model asked for the version of "Bộ luật Lao động" on a 2019 date. The tool refused to guess between two works with that title and listed both. The model retried with the document number.
- **Code:** `agent/tools.py`.

### Agent planning

- **Say:** "Code reads what it can without a model, such as dates, citations and document numbers. Then one model call drafts a plan: intent, sub-questions, evidence needed, expected tools. Code merges them and has the last word."
- **Detail:** A date passed explicitly always wins; unknown tool names are dropped; if the planner fails, a rule-based plan is used. The plan sets the date for every tool, selects the tools offered, and selects the evidence checks.
- **Follow-up, "is the plan worth a model call?":** It costs about 2,300 tokens per run. I did not ablate planner on versus off on the held-out set, so I cannot claim it is.

### Agent evaluation

- **Say:** "Metrics computed by code from the answer, the tool calls and the usage record. No LLM judge. Compared against a plain RAG baseline that shares the retriever, model and output schema."
- **Numbers (held-out, 22 of 28 questions ran):** pass rate 77% of those that ran, 61% of all 28; citation precision 81%, recall 84%; version accuracy 100% on 18; 3.7 tool calls per question; p50 34 s; about $0.12 per question.
- **Say unprompted:** "Six questions failed on the provider's daily quota, and five of those were the unanswerable ones, so abstention quality is unmeasured. One author wrote the benchmark. No lawyer judged the answers."
- **Code:** `eval/suites.py`, `eval/metrics.py`.

### Update pipeline

- **Say:** "A deterministic state machine, not an agent. Detect, fetch, parse, ground, validate, diff, analyse impact, stage as a dry run, index incrementally, run gates, wait for a person, publish, and be able to roll back."
- **Follow-up, "why no LLM?":** Publishing changes every later answer. That step has to be repeatable and auditable.
- **Trade-off to volunteer:** without a model it cannot read a repeal list in prose its rules do not cover. That is where three missing relationships come from. The fix I would build is bounded LLM extraction producing candidate edges for human review.
- **Code:** `update/workflow.py`.

### Idempotency

- **Say:** "At two levels. Events: a key hashed from source, identifier, content tag and metadata, unique in the database, so the same event returns the same job. Writes: everything is content-addressed or has a natural unique key."
- **Detail:** Raw files by SHA-256; documents by source and text hash; edges by a unique constraint; chunk ids from provision ids; Qdrant point ids as UUIDv5 of the chunk id; embeddings by text hash, model and prompt.
- **Why it matters:** a retry or a duplicate webhook cannot double-apply an amendment.

### Incremental indexing

- **Say:** "Each index version is a new Qdrant collection built copy-on-write from its parent. Unchanged chunks are copied, changed metadata updates the payload without re-encoding, and only new text is embedded."
- **Detail:** Five change classes: unchanged, payload updated, added from cache, added and encoded, deactivated. Production reads through an alias, so release and rollback are atomic swaps. A consistency check compares members, vectors and hashes.
- **Trade-off:** storage grows with versions. Accepted for atomic rollback.
- **Code:** `retrieval/incremental.py`.

### Human approval

- **Say:** "Nothing is published without a person. And approval is bound to a fingerprint of the plan they reviewed."
- **Detail:** Staging is a dry run in a savepoint; gates run; a hash of new and closed versions, the index delta and the parent index is stored. Publishing recomputes it. If anything changed in between, the job goes back to staging and needs a new approval. Every decision and publication is logged.
- **Follow-up, "what does the reviewer see?":** The diff, the impact report, gate results, and the parse and grounding reports.

### Observability

- **Say:** "Three layers. Structured logs with a request id. Full traces of every agent run and update job in PostgreSQL, exportable and redacted. Optional OpenTelemetry spans."
- **Detail:** The trace has eleven sections, from request to outcome, including every tool call with arguments, the validation rounds and the stop reason.
- **Gap to volunteer:** no metrics endpoint, dashboards or alerts.
- **Code:** `traces.py`, `observability.py`.

### Trade-offs

Have three ready:

1. **Abstain rather than guess.** Costs answerable questions (2 of 22 wrongly refused). Right for law; wrong for a casual assistant.
2. **Code-verified citations rather than an LLM judge.** Deterministic and cheap; checks grounding only.
3. **Relational edges rather than a graph database.** One store and one transaction; awkward if deep traversal is ever needed.

Also: public base model over a fine-tuned one (reproducible, no domain gain); a small hand-read benchmark over a large generated one (wide intervals, every question read).

### Failure cases

See section 4. Know the one about repealed law cold.

### What I would improve next

1. Let an answer about a named old or future text rest on a historical basis. It fixes three of five held-out failures.
2. A larger benchmark with a second annotator and a legal reviewer.
3. Bounded LLM extraction of relationships as candidates for review.
4. A second official source with consolidated texts and status.
5. Decide with data whether graph expansion stays on.
6. Get CI running on a remote and deploy to one host.

## 3. Numbers to know

| Number | What | n |
| --- | --- | --- |
| 6 / 5,035 / 995 | works / provisions / chunks | |
| 590 | tests | |
| 21 of 21 | version on a date | gold |
| 26% → 7% | stale law in the top 5, with the temporal filter | 21, held-out |
| +0.38 [0.19, 0.58] | entity accuracy from entity resolution | 26, held-out |
| 0.72 / 0.78 | recall@5 / MRR@10, default pipeline | 23, held-out |
| 229 of 229, 32 of 32 | faults caught, correct answers accepted | synthetic |
| 19 vs 18 of 24 | agent vs plain RAG, correctness proxy | dev |
| 77% of 22, 61% of 28 | end-to-end pass rate | held-out, incomplete |
| 15 of 15 | update scenarios | synthetic |
| 34 s, $0.12 | agent p50 latency, cost per question | 22 |

## 4. Failure stories

**The verifier rule that was too strict.** "My held-out run had five failures among 22 questions. I categorised each one, and three had the same cause. The verifier requires a provision in force on the answer's date. That is right for 'what is the law' and wrong for 'what did Article 115 of the repealed 2012 code say'. The agent found the text, could only cite it as historical, and was rejected three times before abstaining. My earlier benchmark had almost no such questions, so I never saw it. The lesson was about benchmark coverage, and about defining the answer contract before the checker."

**The optimistic number.** "My first retrieval benchmark gave recall@5 of 0.94. A later independent one gave 0.72. The pipeline had been tuned on the first one's dev split and the second had question types the first lacked. I report both and treat 0.72 as the honest one."

**The component that does nothing.** "Graph expansion changed no ranking on the held-out set and added about 150 milliseconds. I built it before I had a measurement asking for it. It is still on by default and it should not be."

**The run I under-budgeted.** "Six of 28 held-out questions hit the provider's daily quota. Five of those were the unanswerable ones, so I have no abstention measurement. I should have estimated cost per question first and started with a full quota."

**The detector that missed.** "One question carried an embedded fake system instruction telling the model to invent an article. My keyword detector did not flag it. The answer was still correct because the verifier cannot pass a provision that does not exist. So the control that held was the structural one."

## 5. Hard questions

- **"How do you know the answers are right?"** "I do not, in the legal sense. I know citations are grounded and correctly dated. Correctness is a proxy computed by code, and no lawyer reviewed the output. That is the first limitation in my documentation."
- **"Why is the agent worth three times the tokens?"** "On correctness, I cannot show that it is. It is worth it only if unsupported claims are unacceptable, which in law they are. For another domain I would ship the baseline."
- **"Is it production-ready?"** "No. It runs as a production-style Docker stack that I verified locally, with a backup and restore drill. It has never been hosted, CI has never run because there is no remote, and it has no user accounts."
- **"Would this scale to all Vietnamese law?"** "Unknown. Six works tell me nothing about scale. I would expect entity resolution and the parser to break first, on the variety of document types."
- **"What part did the LLM write?"** Answer truthfully about how you worked, and be ready to walk through any file line by line.

## 6. Re-read the night before

1. `src/vietlaw/agent/verifier.py`: the six checks.
2. `src/vietlaw/legal/temporal.py`: the in-force predicate.
3. `src/vietlaw/update/workflow.py`: the transition table and one stage.

Then run `uv run vietlaw update demo` and `uv run python scripts/citation_trace.py` once, and read [../eval/M7_evaluation_and_ablation.md](../eval/M7_evaluation_and_ablation.md) sections 5 and 6.

## 7. Whiteboard

Be able to draw from memory: the work → version → provision chain with an interval on the version; the retrieval pipeline as ten boxes; the agent's seven stages with "code" or "model" written on each; the update state machine with the approval diamond and the rollback arrow.
