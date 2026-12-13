# Project description and resume material

Every number here is measured and has a source in [../eval/](../eval/). Where a number needs a caveat to be honest, the caveat is part of the line. Do not shorten it away.

## One line

A Vietnamese legal research agent that cites the exact provision and the version of the law in force on a given date, verifies every citation in code, and updates its index through a human-approved pipeline.

## Short description (about 60 words)

VietLaw Agent answers Vietnamese labour and social-insurance law questions with citations to the exact Điều / Khoản / Điểm. A legal ontology in PostgreSQL models works, versions and amendments over time; hybrid retrieval is filtered by the date the question is about; one bounded LLM agent researches with read-only tools; plain code verifies every citation; a deterministic pipeline ingests legal updates behind human approval.

## Medium description (about 150 words)

Generic RAG fails on law in ways that are invisible in the answer: it cites the right article from a superseded version, or a quote that exists nowhere. VietLaw stores the facts that prevent this. Laws are modelled as works, documents, versions and provisions with typed, evidenced relationships, and history is immutable in the database. Retrieval combines PostgreSQL full-text search and Qdrant dense search, resolves the law a question names, and returns only text in force on the relevant date. A single PydanticAI agent with 14 read-only tools plans and researches under hard budgets; a deterministic verifier then accepts a citation only if it is verbatim text of a provision retrieved in that run and in force on the answer's date. Legal updates flow through an idempotent state machine with release gates, human approval, incremental indexing and rollback. A versioned benchmark with a held-out split and an ablation ladder reports what worked and what did not.

**Stack:** Python 3.12, FastAPI, PydanticAI, PostgreSQL 16, SQLAlchemy + Alembic, Qdrant, sentence-transformers (EmbeddingGemma), Next.js, Docker Compose, GitHub Actions, OpenTelemetry.

**Scale, stated plainly:** six legal works, 5,035 provisions, 995 indexed chunks; about 31,000 lines of Python; 590 tests. Local and production-style Docker deployment; not publicly hosted.

## Resume bullets

Pick three or four. Each is true as written.

**Retrieval and data modelling**

- Designed a temporal legal ontology in PostgreSQL (work / document / version / provision, typed relationships with evidence, immutable history enforced by triggers, 23 integrity rules); version-as-of-date resolution was correct on 21 of 21 gold cases.
- Built a date-aware hybrid retrieval pipeline (PostgreSQL full-text + Qdrant, RRF fusion, entity and citation resolution); the temporal filter cut superseded law in the top 5 results from 26% to 7% on a held-out set, and entity resolution raised entity accuracy by 0.38 (95% interval 0.19–0.58).
- Ran a staged ablation with paired bootstrap intervals and reported negative results: hybrid search, ontology list expansion and graph expansion showed no measurable gain over the simpler configuration.

**Agent and verification**

- Built a bounded LLM research agent (PydanticAI, 14 typed read-only tools, budgets on tool calls, time and tokens) whose citations are verified by deterministic code; the verifier caught 229 of 229 injected citation faults with no false rejection of 32 correct answers.
- Benchmarked the agent against a plain RAG baseline on 24 questions: equal on the correctness proxy (19 vs 18), with no unsupported claims returned against about a quarter of baseline answers, at roughly three times the input tokens.
- Traced three of five held-out agent failures to one design defect in the answer contract (abstaining on questions about repealed law) through per-failure analysis.

**Pipeline and reliability**

- Implemented a deterministic legal-update workflow as a persisted state machine: idempotent events, savepoint-scoped stages, retry with backoff and dead-letter resume, 11 release gates, approval bound to a plan fingerprint, alias-swap release and rollback; 15 of 15 failure and recovery scenarios pass.
- Made indexing incremental with copy-on-write index versions and a content-hash embedding cache, so metadata-only changes re-embed nothing and publishing re-encodes nothing.

**Engineering practice**

- Shipped a typed, tested codebase (590 tests against real PostgreSQL and Qdrant, pyright strict, migrations validated up and down) with a CI pipeline that publishes images only after lint, types, migrations, tests, dependency audits and a container smoke test pass.
- Hardened the API (per-client rate limits, request-size caps, constant-time admin auth, SSRF-guarded fetching, production configuration guards) and wrote an evidence-based readiness checklist that states what was not verified.
- Built an evaluation framework with a hash-pinned benchmark manifest, eight suites, fault injection and a 62-metric regression gate; all metrics computed by code, no LLM judge.

## Lines to avoid

These would be false or misleading.

| Do not say | Why | Say instead |
| --- | --- | --- |
| "Production system" / "deployed" | Never hosted publicly; CI never ran | "Production-style Docker deployment, verified locally" |
| "0% hallucination" | True only because unverified citations are withheld | "Citations are verified by code before being returned" |
| "The agent outperforms RAG" | 19 vs 18 of 24 is not a difference | "No unsupported claims returned; equal on correctness" |
| "94% recall" | An optimistic earlier set; the independent set gives 0.72 recall@5 | "Recall@5 0.72 on a held-out set of 23 questions" |
| "Fine-tuned embedding model" | No fine-tuned checkpoint was evaluated | "Pluggable embedding adapter; public model used" |
| "Knowledge graph" without context | It is an edge table in PostgreSQL, 25 relationships | "Relational legal ontology with typed edges" |
| "Legally accurate" | No lawyer reviewed anything | "Grounded in official texts; not legally reviewed" |
| "77% accuracy" alone | 22 of 28 questions ran; 61% over all 28 | Give both, and the sample size |

## Portfolio page outline

1. One line, then the screenshot of an agent trace ([../portfolio/screenshots/agent_trace.png](screenshots/agent_trace.png)).
2. The problem in three bullets (which provision, which version, from where).
3. Architecture diagram ([../ARCHITECTURE.md](../ARCHITECTURE.md) §2).
4. The two ablation charts ([charts/](charts/)) with the sentence "two stages matter, three do not".
5. The citation graph trace from demo 4.
6. Limitations, in the open.
7. Links: repository, technical write-up, demo script.
