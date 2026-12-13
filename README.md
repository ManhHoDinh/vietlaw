# VietLaw Agent

A Vietnamese legal research system that answers with citations to the exact Điều / Khoản / Điểm, knows which version of a law applied on a given date, checks every citation in code before returning it, and keeps its index current through an auditable update pipeline that publishes nothing without a person's approval.

> **Not legal advice.** A research and portfolio project. No lawyer has reviewed its answers. It covers six legal works in labour and social-insurance law. Read [docs/LIMITATIONS.md](docs/LIMITATIONS.md) before trusting an answer or a number.

| | |
| --- | --- |
| Status | Milestones M0–M8 complete (2026-11-29). Runs locally and as a production-style Docker stack; **not deployed publicly**; CI written but never run (no git remote yet) |
| Stack | Python 3.12, FastAPI, PydanticAI, PostgreSQL 16, Qdrant, sentence-transformers, Next.js 15, Docker Compose |
| Size | about 31,000 lines of Python, 590 tests, 8 migrations, 10 UI pages |
| Final checks | [docs/FINAL_REPORT.md](docs/FINAL_REPORT.md) |

**Contents:** [1 Overview](#1-project-overview) · [2 Problem](#2-problem-statement) · [3 Why it is hard](#3-why-vietnamese-legal-research-is-difficult) · [4 Architecture](#4-architecture) · [5 Ontology](#5-ontology) · [6 Temporal modeling](#6-temporal-modeling) · [7 Retrieval](#7-retrieval) · [8 Agent](#8-legal-research-agent) · [9 Update pipeline](#9-legal-update-pipeline) · [10 Evaluation method](#10-evaluation-methodology) · [11 Benchmark results](#11-benchmark-results) · [12 Ablation](#12-ablation-results) · [13 Setup](#13-setup) · [14 Local development](#14-local-development) · [15 Deployment](#15-deployment) · [16 API](#16-api-usage) · [17 Limitations](#17-limitations) · [18 Roadmap](#18-future-roadmap) · [19 Data and licences](#19-data-sources-and-licenses) · [20 Demo](#20-demo)

## 1. Project overview

VietLaw has four parts:

1. **A legal knowledge store.** Laws are stored as works, documents, versions and provisions with typed relationships (amends, replaces, repeals, implements), each backed by the sentence that states it.
2. **Temporal retrieval.** Hybrid lexical and dense search that only returns text in force on the date the question is about.
3. **One research agent.** An LLM with 14 read-only tools plans, looks things up and drafts an answer. Code then checks every citation and removes what it cannot verify.
4. **A deterministic update pipeline.** New documents are detected, parsed, validated, diffed and staged; a person approves; the index is updated incrementally and can be rolled back.

## 2. Problem statement

Ask a general chatbot "what was the retirement age on 15 March 2019?" and three things can go wrong, none of them visible in the answer: it cites an article that does not say that, it cites the right article from the wrong version of the law, or it cites text that exists nowhere. For legal research an answer is only useful if a reader can check **which provision**, **which version**, and **where the text came from**.

The goal: every returned citation is verbatim text of a stored provision that was in force on the date the answer is about, traceable to an official source file. When that cannot be shown, the system says so instead of answering.

## 3. Why Vietnamese legal research is difficult

- **The same title names different laws.** "Bộ luật Lao động" is the 2012 code (10/2012/QH13) or the 2019 code (45/2019/QH14). "Điều 54 của Luật Bảo hiểm xã hội" exists in both the 2014 and the 2024 law and says different things.
- **Law changes by amendment, not by replacement of files.** An amending law rewrites clauses of another; the text in force is a consolidation that no single gazette file contains.
- **Dates are layered.** Promulgation, publication and effective dates differ; a single clause can take effect on its own date; a law can be promulgated and not yet in force (24/2026/QH16).
- **Old law still governs old facts.** Transition clauses decide which version applies to something that started under the previous law.
- **Structure matters.** A citation is to Điều → Khoản → Điểm. Chunking by token count cuts across exactly the unit a lawyer cites.
- **References are relative.** "Khoản 2 Điều này", "Bộ luật này", "luật này" must be resolved against the citing document.
- **Sources disagree in form.** The gazette labelled the 2019 Labour Code "Nghị quyết"; local document numbers repeat across provinces.
- **Language.** Diacritics carry meaning ("hàng năm" / "hằng năm" are both used across versions), and users often type without them.

## 4. Architecture

A modular monolith: one Python process, PostgreSQL as the source of truth, Qdrant as a derived vector index.

```mermaid
flowchart LR
  UI[Next.js UI] & CLI[CLI] --> API[FastAPI]
  API --> Agent[Research agent<br/>14 read-only tools]
  API --> Update[Update workflow<br/>deterministic]
  Agent --> Retrieval[Retrieval pipeline]
  Agent --> Legal[Version resolver<br/>citation resolver · diff]
  Agent --> Verifier[Citation verifier<br/>plain code]
  Retrieval --> Embed[Embedding adapter]
  Update --> Ground[Parse · ground · validate]
  Retrieval & Legal & Ground & Update --> PG[(PostgreSQL<br/>ontology · versions · FTS · audit)]
  Retrieval & Update --> QD[(Qdrant<br/>index version = collection)]
  Agent --> LLM[LLM provider]
  Gazette[Official gazette] --> Update
```

The model decides what to look up and how to word the answer. Code decides which tools exist, every limit, whether each citation is real, and what gets published. Full description with all diagrams: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md); decisions: [docs/DECISIONS.md](docs/DECISIONS.md).

## 5. Ontology

| Entity | Meaning | Example id |
| --- | --- | --- |
| LegalWork | The law across time | `work:45-2019-qh14` |
| LegalDocument | One publication (original, amending) | `doc:congbao:45-2019-qh14` |
| LegalVersion | The text valid over `[valid_from, valid_to)` | `ver:45-2019-qh14:2021-01-01` |
| LegalProvision | One Điều / Khoản / Điểm of one version, exact text | `ver:45-2019-qh14:2021-01-01#dieu-113/khoan-1` |

Plus citation mentions and their resolutions, evidence spans, legal terms, transition rules, and typed relationships with a status (`candidate`, `validated`, …). History is immutable: database triggers reject edits to stored text. 23 validation rules (`vietlaw validate`) guard identity, hierarchy, time and evidence. It is stored relationally in PostgreSQL; there is no graph database, because no query is deeper than a short replacement chain.

Details and diagrams: [docs/ONTOLOGY.md](docs/ONTOLOGY.md), [docs/DATA_MODEL.md](docs/DATA_MODEL.md).

## 6. Temporal modeling

- A version is in force on date *d* when `valid_from ≤ d < valid_to`. One predicate implements this and is shared by the resolver, the retrieval filter, the agent's tools and the verifier.
- A clause can carry its own effective window.
- `as_of` (the date of the law) and `fact_date` (the date of the facts) are separate inputs.
- Old versions are closed, never overwritten. A rollback reopens them.
- Effective dates carry a certainty (`stated`, `derived`, `reported`, `conflicting`, `unresolved`) and the sentence they came from.
- Transition rules are shown to the user and never applied automatically.

```bash
uv run vietlaw resolve 45/2019/QH14 --as-of 2019-03-15
# Bộ luật Lao động (work:45-2019-qh14) on 2019-03-15: not_yet_effective
#   predecessor: work:10-2012-qh13 (replaces from 2021-01-01); applied on 2019-03-15: ver:10-2012-qh13:2013-05-01
```

Details: [docs/COMPARISON.md](docs/COMPARISON.md).

## 7. Retrieval

Query analysis (dates, intent) → temporal scope → entity resolution → exact-citation pins → lexical (PostgreSQL full-text) and dense (Qdrant) runs → RRF fusion → temporal check → bounded graph expansion → optional reranking → evidence items carrying identity, version, dates, passages and provenance. Every stage is a switch and every run returns a stage trace.

The embedding model is used through one adapter. The default is the public `google/embeddinggemma-2`; a fine-tuned checkpoint is a configuration change and is never committed. Vectors are cached by text hash, so unchanged text is never encoded twice.

```bash
uv run vietlaw retrieve "Bộ luật Lao động 2012 quy định tuổi nghỉ hưu thế nào?" --trace
```

Details: [docs/RETRIEVAL.md](docs/RETRIEVAL.md).

## 8. Legal Research Agent

One bounded agent (PydanticAI). Workflow: analyse the question in code → plan (one model call) → research loop over typed, read-only tools → sufficiency check → citation verification → claim validation → finalise as `answered`, `partial`, `abstained` or `needs_clarification`.

Limits: 8 tool calls, 180 s, 400k tokens, 2 repair rounds, per-tool timeout, stops on repeated or stalled calls. The verifier accepts a citation only if the provision exists, was retrieved in this run, the quote is verbatim, the named article is right, and the provision was in force on the answer's date. Every step is stored and exportable.

```bash
uv run vietlaw research "Vào ngày 15/3/2019, tuổi nghỉ hưu của lao động nam và lao động nữ là bao nhiêu?" --trace
uv run vietlaw trace --last 5
```

Details: [docs/AGENT.md](docs/AGENT.md).

## 9. Legal Update Pipeline

`Monitor → Discover → Fetch → Parse → Ground → Validate → Detect changes → Impact → Stage → Incremental index → Evaluate → human approval → Publish | Rollback`

A deterministic state machine, not an agent: idempotent events, savepoint per unit, retries with backoff, dead-letter and resume, 11 release gates, approval bound to a fingerprint of the reviewed plan, alias-swap release and rollback. Only new or changed text is embedded.

```bash
uv run vietlaw update demo            # narrated walkthrough on a throwaway database
```

Details: [docs/UPDATE_PIPELINE.md](docs/UPDATE_PIPELINE.md).

## 10. Evaluation methodology

- **A versioned benchmark** (`vietlaw-bench 3.0.0`) with a manifest that pins every file by hash and marks each as dev, test or gold.
- **Questions were written before the code ran on them.** The dev split (14) was used to debug; the held-out split (28) was run once per suite. No code changed after seeing held-out results.
- **Eight suites:** data quality, ontology, citation grounding, temporal reasoning, answer verifier (fault injection), retrieval, update pipeline, agent / end-to-end.
- **All metrics are computed by code.** No LLM judge.
- **Ablation ladder** with paired bootstrap intervals; a difference whose interval includes zero is reported as "no measurable difference".
- **A regression gate** compares a run with a stored baseline of 62 metrics.

Details: [docs/EVALUATION.md](docs/EVALUATION.md).

## 11. Benchmark results

Measured on 2026-11-29 on a developer machine. Full report: [docs/eval/M7_evaluation_and_ablation.md](docs/eval/M7_evaluation_and_ablation.md).

| Suite | Metric | Value | n | 95% interval |
| --- | --- | ---: | ---: | --- |
| Temporal reasoning | (work, date) → right version | 100% | 21 | 85–100% |
| Citation grounding | resolved to the labelled target | 95.2% | 27 | |
| Answer verifier | clean answers accepted / injected faults caught | 100% / 100% | 32 / 229 | |
| Ontology | validation rules with no violation (0 blocking, 22 warnings) | 86.7% | 30 | 70–95% |
| Retrieval, held-out | recall@5 / MRR@10 | 0.717 / 0.778 | 23 | 0.57–0.85 / 0.63–0.91 |
| Retrieval, held-out | stale law in the top 5 | 6.7% | 21 | 0–17% |
| Update pipeline | synthetic scenarios passed | 15 / 15 | 15 | |
| Agent, held-out | citation precision / recall | 80.6% / 84.2% | 18 / 19 | |
| Agent, held-out | hallucinated citations returned | 0% | 18 | |
| End-to-end, held-out | pass rate over the 22 questions that ran | 77.3% | 22 | 57–90% |
| End-to-end, held-out | pass rate over all 28 | 60.7% | 28 | 42–76% |

Read these with three facts in mind:

- **The agent run is incomplete.** 6 of 28 questions failed on the model provider's daily quota. Five of them are the unanswerable ones, so abstention quality is not measured.
- **The agent was not shown to be more correct than plain RAG.** On 24 dev questions the proxy score was 19 (agent) to 18 (baseline). The agent returned no unsupported claim; the baseline did in about a quarter of its answers. The agent used about three times the input tokens ([docs/eval/M5_agent_benchmark.md](docs/eval/M5_agent_benchmark.md)).
- **Samples are small, one author wrote them, and no lawyer judged the answers.**

Cost and latency (measured): retrieval p50 466 ms; agent p50 33.9 s, about $0.12 per question.

## 12. Ablation results

![Ablation ladder](docs/portfolio/charts/ablation_ladder.png)

![Effect of each step](docs/portfolio/charts/ablation_steps.png)

Held-out split, 23 ranked questions. Charts are drawn by `scripts/make_charts.py` from `eval/results/m7_ladder_test_20261129T102410.json`.

| Step | Finding |
| --- | --- |
| Dense → hybrid (A1) | **No measurable difference**; recall@5 was lower on this set |
| + entity and citation resolution (A2) | **Measurable**: entity accuracy +0.38 [+0.19, +0.58], no losing question; both exact-citation questions go from wrong to right |
| + ontology lists (A3), + graph expansion (A4) | **No measurable benefit** here; graph expansion adds about 150 ms |
| + temporal filter (A6, the default) | **Measurable**: stale law in the top 5 falls from 26% to 7%, MRR +0.11 [+0.02, +0.24] |
| + reranking (A5) | Not re-run: about 30 s per query on CPU, no dev gain in M4 |

On the earlier, larger M4 set (96 held-out queries) entity, citation and date understanding moved recall@10 by +0.20 [+0.12, +0.28] ([docs/eval/M4_retrieval_ablation.md](docs/eval/M4_retrieval_ablation.md)). That set's recall@5 of 0.94 is optimistic for question types it did not contain; the independent M7 set gives 0.72.

## 13. Setup

Requirements: Docker with Compose v2, [uv](https://docs.astral.sh/uv/), Node 22 for the UI.

```bash
cp .env.example .env
docker compose up -d --build          # postgres, qdrant, migrations, api
curl http://localhost:8000/health/ready
```

Load data and build the index (once):

```bash
uv sync --extra embed --extra agent
uv run vietlaw seed                   # 5 documents from the official gazette; re-running is a no-op
uv run vietlaw index build            # about 20 min on CPU the first time; later builds reuse embeddings
uv run vietlaw index release <index-id>
uv run vietlaw validate               # ontology rules
```

The agent needs an LLM: `ANTHROPIC_API_KEY`, or any OpenAI-compatible endpoint through `VIETLAW_LLM_BASE_URL` / `VIETLAW_LLM_API_KEY` (see `.env.example`). Everything else works without one.

## 14. Local development

```bash
uv sync --extra agent --extra otel
docker compose up -d postgres qdrant
uv run alembic upgrade head
uv run vietlaw-api                    # http://localhost:8000, OpenAPI at /docs
cd web && npm install && npm run dev  # http://localhost:3000

uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run pytest                         # 590 tests; scripted models, no LLM calls
uv run vietlaw eval update            # 15 update-pipeline scenarios on a throwaway database
uv run vietlaw quality check          # benchmark manifest and gold checks
```

Integration tests create and drop their own databases and skip when PostgreSQL or Qdrant is not running. `vietlaw sample load` loads a synthetic sample (every title marked "[MẪU]") for trying the ontology without real documents.

## 15. Deployment

A production-style overlay adds the web UI and a reverse proxy, takes secrets from the environment, publishes no database port, and makes the API refuse weak settings.

```bash
cp deploy/.env.prod.example deploy/.env.prod      # fill in secrets
COMPOSE="docker compose --env-file deploy/.env.prod -f docker-compose.yml -f deploy/docker-compose.prod.yml"
$COMPOSE up -d --build --wait
bash scripts/smoke.sh http://127.0.0.1:8080/api
bash scripts/backup.sh backups                     # and scripts/restore.sh <dir> --yes
```

Verified locally on 2026-11-29: clean-database migration, health and readiness, smoke test through the proxy, and a backup → loss → restore drill. **Not verified:** a public host, TLS issuance, load. Health checks, logging, monitoring, backup, restore, rollback and CI/CD are in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md); the evidence-based checklist is [docs/PRODUCTION_READINESS.md](docs/PRODUCTION_READINESS.md).

## 16. API usage

```bash
# Which version applied on a date
curl 'http://localhost:8000/versions/resolve?work=10/2012/QH13&as_of=2019-03-15'

# Retrieval with evidence and a stage trace
curl -X POST http://localhost:8000/retrieve -H 'content-type: application/json' \
  -d '{"query":"Tuổi nghỉ hưu của lao động nữ","as_of":"2019-03-15","top_k":5,"include_trace":true}'

# Research agent (needs an LLM key); the response has the answer, its citations and the workflow stages
curl -X POST http://localhost:8000/research -H 'content-type: application/json' \
  -d '{"question":"Điều 113 Bộ luật Lao động 2019 quy định gì về nghỉ hằng năm?"}'

# Compare an old and a new provision
curl 'http://localhost:8000/compare/provisions?old=ver:10-2012-qh13:2013-05-01%23dieu-111&new=ver:45-2019-qh14:2021-01-01%23dieu-113'

# Admin: approve a staged update
curl -X POST http://localhost:8000/admin/updates/<job-id>/approve \
  -H "Authorization: Bearer $VIETLAW_ADMIN_API_TOKEN" -H 'content-type: application/json' -d '{"note":"reviewed"}'
```

Full list: [docs/API.md](docs/API.md) and `/docs` on a running server. Admin endpoints need a bearer token; requests are rate-limited ([docs/SECURITY.md](docs/SECURITY.md)).

## 17. Limitations

The ones that matter most ([all of them](docs/LIMITATIONS.md)):

- Six legal works, two legal areas, one source. No circulars, no court practice.
- No lawyer reviewed any answer. The verifier proves that citations are grounded and correctly dated, not that the conclusion is right.
- Questions about a repealed or not-yet-effective text often end in abstention (three of five held-out agent failures).
- Small benchmark, one author, one incomplete agent run, abstention quality unmeasured.
- Hybrid search, ontology lists and graph expansion show no measurable benefit on the held-out set.
- Never deployed publicly; CI never run; no user accounts; single process.
- No fine-tuned embedding model was evaluated. No fine-tuning gain is claimed.

## 18. Future roadmap

In order of expected value, none started:

1. Let an answer about a named old or future text rest on a historical basis (fixes three of five held-out agent failures).
2. Re-run the six unanswered held-out questions; run the agent suite three times; add agent metrics to the regression baseline.
3. Make a document number pin its work; extract decree repeal lists (three missing relationships).
4. A larger benchmark with a second annotator and a legal reviewer.
5. A vbpl.vn adapter for official consolidated texts and status labels, after checking its terms.
6. Decide with data whether graph expansion stays on; evaluate a real fine-tuned embedding checkpoint against the public model.
7. Push to a remote, run CI, deploy to one small host; add user accounts and a retention policy for stored questions.

Not planned: multi-agent orchestration, a graph database, autonomous publishing. History: [docs/CHANGELOG.md](docs/CHANGELOG.md), [docs/roadmap/ROADMAP_V2.md](docs/roadmap/ROADMAP_V2.md).

## 19. Data sources and licenses

| Item | Source | Terms |
| --- | --- | --- |
| Legal texts | Official gazette, congbao.chinhphu.vn | Statutory texts are not protected by copyright in Vietnam (Law on Intellectual Property, Article 15). Fetched politely: allowlist, robots.txt, at least 1 s between requests. Raw files are not redistributed here |
| Not used | thuvienphapluat.vn and datasets derived from it | Editorial content is the site's; excluded on purpose |
| Embedding model | `google/embeddinggemma-2` | The model's own licence applies; weights are downloaded, never committed |
| Benchmark questions | Written for this project | MIT, with the code |
| Code | This repository | MIT |
| Research reviewed | NVIDIA Auto-Ontology, VLOnto, a VLO paper | Ideas only; no code copied |

This is an engineering review, not legal advice: [docs/research/LICENSE_AND_DATA_REVIEW.md](docs/research/LICENSE_AND_DATA_REVIEW.md).

## 20. Demo

Six scenarios with real captured output: [docs/demo/DEMO_SCRIPT.md](docs/demo/DEMO_SCRIPT.md).

| # | Scenario | Run it | Needs an LLM |
| --- | --- | --- | --- |
| 1 | Legal research | `vietlaw research "Trẻ 14 tuổi đi làm thì mỗi ngày được làm nhiều nhất mấy tiếng?" --trace` | yes |
| 2 | Historical question | `vietlaw research "Vào ngày 15/3/2019, tuổi nghỉ hưu …" --trace` | yes |
| 3 | Old vs new law | `vietlaw compare provisions <old> <new>` | no |
| 4 | Citation graph trace | `python scripts/citation_trace.py [run-id]` | no |
| 5 | Legal update with rollback | `vietlaw update demo` | no |
| 6 | Agent trace | `vietlaw trace <run-id>` | no (reads a stored run) |

![Agent trace in the UI](docs/portfolio/screenshots/agent_trace.png)

## More

- Docs: [architecture](docs/ARCHITECTURE.md) · [ontology](docs/ONTOLOGY.md) · [data model](docs/DATA_MODEL.md) · [ingestion](docs/INGESTION.md) · [retrieval](docs/RETRIEVAL.md) · [agent](docs/AGENT.md) · [update pipeline](docs/UPDATE_PIPELINE.md) · [evaluation](docs/EVALUATION.md) · [security](docs/SECURITY.md) · [deployment](docs/DEPLOYMENT.md) · [limitations](docs/LIMITATIONS.md) · [API](docs/API.md) · [decisions](docs/DECISIONS.md)
- Portfolio: [technical write-up](docs/portfolio/TECHNICAL_WRITEUP.md) · [project description and resume bullets](docs/portfolio/PROJECT_DESCRIPTION.md) · [interview preparation](docs/portfolio/INTERVIEW_PREP.md)
- Learning notes per milestone: [docs/learning/](docs/learning/)

## License

MIT for VietLaw's code. Legal texts remain subject to their sources' terms; third-party model weights keep their own licences.
