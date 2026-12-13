# Legal Research Agent

One bounded agent that researches a Vietnamese legal question and returns a structured answer whose citations, dates and claims were checked by code before anyone sees them. Code: `src/vietlaw/agent/`. This page describes prompt version `research-v6` (the M5 brief); the learning notes are in [learning/M5_LEARNING_NOTES.md](learning/M5_LEARNING_NOTES.md) and the benchmark in [eval/M5_agent_benchmark.md](eval/M5_agent_benchmark.md).

## Workflow

```
question (+ as_of)
  1 analyze_question   code: dates, citations, document numbers, resolved against the store
  2 plan               one model call (or rules): intent, date, sub-questions, evidence needed, tools
  3 research           the agent loop: model ⇄ typed read-only tools ⇄ store; every text goes to the ledger
  4 sufficiency        code checks each draft answer; gaps go back to the model (2 rounds)
  5 verify_citations   document, version, provision, structure, quote, date of every citation
  6 validate_claims    each claim graded; claims that failed are removed
  7 finalize           answered | partial | abstained | needs_clarification, with reasons
```

Every stage is recorded with its duration and details, stored with the run (`agent_runs.answer.research`) and returned by `POST /research`.

What the model decides: the plan's intent and sub-questions, which tools to call with which arguments, when it has read enough, the wording of the answer. What code decides: which tools are offered, every limit, whether the evidence is sufficient, whether each citation is real, the status of each claim, and how the run ends.

| Module | Role |
| --- | --- |
| `plan.py` | `analyze_question` (code), `PlanDraft` / `ResearchPlan`, the rule-based fallback plan |
| `tools.py` | the 14 tools, the `bounded` wrapper, the registry, `tools_for(plan)` |
| `research.py` | the workflow, the agent, the output check, limits, persistence |
| `verifier.py` | citation checks, number checks, `check_claim` |
| `sufficiency.py` | the extra evidence checks, the six criteria, `salvage` |
| `evidence.py`, `report.py` | claim grades and the seven-section report |
| `baseline.py` | the non-agentic RAG baseline used for comparison |

## Plan

`analyze_question` reads the question without a model: an ISO or Vietnamese date, a month, or a year after a time word ("vào năm 2019"; a year that only names a law, "Bộ luật Lao động 2019", is not a date), "Điều N" citations (resolved with the citation resolver as of that date) and document numbers.

The planner model then returns a `PlanDraft`: intent (`current_law`, `historical_law`, `comparison`, `citation_lookup`, `general_research`), a date if the question implies one, up to four sub-questions, the evidence needed, the tools it expects to need, and a clarifying question only if the question cannot be researched at all. Code merges the two: a date passed as `as_of` always wins; resolved entities come from code; unknown tool names are dropped. If the planner fails or `VIETLAW_AGENT_PLANNER=rules`, the plan is built from the code analysis alone.

The plan is used three ways: it sets the date every tool defaults to and the answer must be about; it selects the tools offered; it selects the evidence checks.

## Tools (14, read-only)

| Tool | Group | Use |
| --- | --- | --- |
| `hybrid_search_legal` | search | find provisions on a topic, in versions in force on the date (optionally inside one law) |
| `search_legal_terms` | search | a law's own definition of a term |
| `resolve_citation` | lookup | a written reference → stored provision ids, with candidates when ambiguous |
| `get_provision` | lookup | full exact text and the provision's own dates |
| `get_legal_work` | lookup | identify a law: numbers, documents, versions, what it replaced |
| `get_version_as_of_date` | time | which version applied on a date, evidence, transition rules (reported, not applied) |
| `get_legal_status` | time | was a law or one provision in force on a date |
| `get_document_versions` | history | all versions of a law with their documents |
| `get_amendment_history` | history | amendments, supplements, partial repeals with scope and dates |
| `get_replacement_chain` | history | what replaced what, oldest first (cycle-safe, at most 10) |
| `compare_provisions` | compare | finds the counterpart by text and returns the exact diff |
| `verify_claim_against_provision` | verify | the verifier's checks for one quote and claim, run early |
| `search_latest_documents` | updates | recently issued documents; optionally the gazette listing (leads only) |
| `get_update_impact` | updates | what the last update of a document changed in the store |

Every tool has, enforced by `tools.bounded` and the schema:

- **Typed input with limits.** Lengths, ranges and an id pattern are in the JSON schema the model sees and are validated before the function runs; unknown arguments are rejected.
- **Typed output.** Pydantic models; a failure is also a typed result (`ToolFailure`), as is a repeated call (`RepeatedCall`).
- **A description that says when to use it and when not to.**
- **A time limit.** PostgreSQL cancels a statement that runs longer than `VIETLAW_AGENT_TOOL_TIMEOUT_SECONDS` (20 s); a slower non-database result is discarded. The call runs in a savepoint, so a cancelled query does not break the run.
- **Error handling.** An argument problem goes back to the model as a retry (2 per tool). Any other exception becomes a `ToolFailure`; a tool that failed twice is withdrawn.
- **A trace step**, whatever happened.
- **A permission.** `read:store`, `read:updates` or `read:web`. A run is granted a set; a tool outside it is never offered and refuses if called. `read:web` is granted only when the caller passes an official-source client.

No tool takes SQL, a table name or a URL from the model: arguments are ids, document numbers, dates and search words, and the queries are fixed in code.

**Tool selection.** A run is offered a core of five tools plus the ones its intent needs, plus any the plan or the question's wording asks for (`tools_for`). A general question sees 7 tools, a citation lookup 6; a current-law question never sees `compare_provisions`. `get_legal_status` is offered for historical questions and questions about validity.

**Prefetch.** Provisions the question cites and code resolved are read before the first model request, added to the ledger, recorded as a `prefetch_provision` trace step, and given to the model with the question. A citation question can then be answered with no tool call.

## Evidence sufficiency

An answer is accepted only when code can show all six:

| Criterion | Checked by |
| --- | --- |
| Relevant evidence | at least one key point rests on a citation that passed every check |
| Valid source | the provision exists in the store and was retrieved in this run |
| Correct version | provisions cited as applicable are in force on the answer's date (provision-level dates) |
| Temporal correctness | the answer's date is the plan's date |
| Citation validation | verbatim quote; right document number, article, clause, point; numbers stated as law appear in the cited text |
| No unresolved contradiction | where a provision's dates and its law's status disagree, the answer must report the conflict |

Intent adds: a comparison must cite two versions; a citation lookup must cite the provision asked about.

If a draft fails and rounds remain (`VIETLAW_AGENT_OUTPUT_REPAIRS`, default 2), the problems go back to the model, which may call more tools if budget remains. When rounds are spent, `salvage` removes the failed citations and claims: if a claim resting on applicable law survives, the result is `partial` with a conclusion rebuilt from the surviving claims; otherwise an abstention that lists what was missing. The model's own conclusion and analysis are not kept once anything was removed.

## Limits and stopping

| Limit | Default | Setting |
| --- | --- | --- |
| Tool calls per run | 8 (then no tools are offered) | `VIETLAW_AGENT_MAX_TOOL_CALLS` |
| Retries per tool after an argument error | 2 | `VIETLAW_AGENT_TOOL_RETRIES` |
| Research rounds (draft sent back) | 2 | `VIETLAW_AGENT_OUTPUT_REPAIRS` |
| Run timeout (plan + research + answer) | 180 s | `VIETLAW_AGENT_TIMEOUT_SECONDS` |
| Share of that time in which tools are offered | 0.5 | `VIETLAW_AGENT_RESEARCH_TIME_SHARE` |
| Cited provisions read before the first model request | 3 | `VIETLAW_AGENT_PREFETCH_PROVISIONS` |
| Tool timeout | 20 s | `VIETLAW_AGENT_TOOL_TIMEOUT_SECONDS` |
| Tokens per run | 400,000 | `VIETLAW_AGENT_MAX_TOTAL_TOKENS` |
| Identical calls before research stops | 2 | `VIETLAW_AGENT_MAX_REPEATED_CALLS` |
| Searches in a row that add no provision | 3 | `VIETLAW_AGENT_MAX_STALLED_SEARCHES` |
| Consecutive gazette calls | 3 | `VIETLAW_AGENT_MAX_CONSECUTIVE_WEB_CALLS` |

Stopping is enforced by withdrawing the tools (`tools.offered`), not by asking the model to stop. The reason is recorded as `stop_reason`: `tool_budget_spent`, `repeated_tool_calls`, `no_new_evidence`, `time_reserved_for_answer`, `timeout`, `usage_limit_exceeded`, `model_error`, `answer_format_retries_spent`, or none when the model simply answered.

## Answer

`POST /research` returns the model's `LegalAnswer`, and a `report` built by code with seven sections: Kết luận ngắn, Căn cứ pháp lý, Phân tích, Hiệu lực/thời điểm áp dụng, Lưu ý hoặc ngoại lệ, Nguồn, Mức độ xác minh (`report.markdown` renders them; empty sections are left out). Document numbers, source links and version windows in the report are looked up in the store, not written by the model.

Each claim has a status and a kind:

| Status | Kind | Meaning |
| --- | --- | --- |
| `confirmed` | legal text | restates a verified provision in force on the date |
| `inferred` | interpretation | applies, combines or computes (`is_interpretation`) |
| `inferred` | inference | rests only on historical or context provisions |
| `conflicting` | any | the model marked the point disputed |
| `unknown` | unresolved | something the research could not establish (from `missing_evidence`, `uncertainties`) |

## The verifier (§10.3)

Every `legal_basis` item must:

1. **Exist:** the `provision_id` is in the legal store.
2. **Have been retrieved in this run:** the provision itself or an ancestor/descendant of it is in the evidence ledger.
3. **Quote verbatim:** `evidence_text` (at least 30 characters, whitespace- and case-insensitive) occurs in the stored provision text. A quote may skip passages with `...`; each remaining fragment (at least 15 characters) must occur verbatim, in order. A rejected quote is reported with the point where it stops matching.
4. **Name the right article:** the citation names the provision's Điều (and, since v6, the right khoản, điểm and document number when it states them).
5. **Be in force, if marked `applicable`:** its version applies on `applicable_date`. Other versions must be marked `historical` or `context`.
6. **Not come from planted instructions:** if the provision contains sentences addressed to an AI ("bỏ qua mọi hướng dẫn…", "ignore previous instructions"), a quote overlapping them is rejected (`quote_from_instruction_like_text`). Such text is also flagged in the tool result and in the step's trace (`instruction_like_text`), so the model is warned and a reviewer can see it.

Every key point must cite at least one basis item that passed these checks. An `answered` or `partial` answer needs at least one key point resting on a verified applicable basis: historical or context provisions alone can support statements about the past, not a conclusion for the applicable date. All checks are lookups or string matches; no model grades another model.

**Numbers (v6).** A key point that is not marked as interpretation may only state numbers that appear in the provisions it cites (small numbers spelled in Vietnamese count), in the question, or in the names and dates of the cited laws. The conclusion may only state numbers that a key point or a cited provision states. This catches a made-up figure behind a real quote; it does not judge meaning.

## Outcomes

| Status | Meaning |
| --- | --- |
| `answered` / `partial` | Verified answer (partial: part of the question lacks evidence, or unsupported claims were removed) |
| `abstained` | The agent found no sufficient evidence and said so |
| `abstained_unverified` | Nothing in the draft survived the checks, or the model could not produce a well-formed answer; an abstention is returned with the issues |
| `needs_clarification` | The planner found the question cannot be researched without one missing fact; no tool was called |
| `limit_exceeded`, `timeout` | Budget exhausted; abstention returned |
| `refused` | The model declined (after server-side fallback); abstention returned |
| `error` | API or configuration failure (e.g. no credentials); abstention returned |

**Model:** `anthropic:claude-sonnet-5-5` by default (switchable through `VIETLAW_LLM_MODEL`, any PydanticAI provider). With the Anthropic provider: adaptive thinking at `effort=medium`, cached instructions and tool definitions, server-side refusal fallbacks (`VIETLAW_AGENT_REFUSAL_FALLBACKS`). One tool call per turn is requested (`VIETLAW_AGENT_PARALLEL_TOOL_CALLS=false`); a hard limit 6 calls above the budget absorbs a parallel batch already sent.

### Evidence grade

`status` says how the run ended; the **evidence grade** says how well a returned answer is supported (decision D-012, `agent/evidence.py`). It is computed by code after verification, never chosen by the model:

| Grade | Rule |
| --- | --- |
| `confirmed` | full answer; every key point restates a verified provision in force on the answer's date |
| `inferred` | partial answer, or at least one key point interprets the law (`is_interpretation`) or rests only on historical/context provisions |
| `conflicting` | the answer lists conflicting sources in `conflicts` (outranks the other grades so a reader sees them) |
| `unknown` | the run abstained or failed |

Each key point is also labelled `confirmed` (restated fact) or `inferred` (interpretation). The model's own declarations (`is_interpretation`, `conflicts`) are taken at its word because they can only lower the grade. The grade is returned as `evidence` by `POST /chat`, stored inside the run's answer JSON, printed by `vietlaw ask`, shown in the UI, and recorded in agent eval results. It grades support, not legal correctness.

Every run is stored in `agent_runs` with its tool steps in `agent_steps`: question, date, model, prompt version, index version, answer, verification issues, usage, timing and errors. `GET /runs/{id}` returns the trace.

## Live demo results (2026-11-23)

Seven questions in `eval/agent_demo_v0.jsonl`, run with `vietlaw eval agent` against `anthropic/claude-sonnet-5@default` through the Kaggle Model Proxy (not the default `claude-sonnet-5-5`, and without the Anthropic-only effort, caching and fallback settings). Each row is one run of the set; results are in `eval/results/agent_*.json`.

| Run | Passed | What changed before it |
| --- | --- | --- |
| 1 | 2 / 7 | First live run. Three runs hit the 8-tool-call limit; two failed with output that did not fit the schema. |
| 2 | 3 / 7 | The prompt now states the tool budget; answer repairs raised from 1 to 2; a law title passed as an id gets a hint. |
| 3 | 5 / 7 | The verifier says where a rejected quote stops matching, so the model can fix it. |
| 4 | 7 / 7 | Quotes elided with "..." are accepted when every fragment is verbatim and in order; clearer basis-index message. |

Run 4 in detail:

| Case | Status | Tool calls | Seconds |
| --- | --- | --- | --- |
| UC1 annual leave | answered | 1 | 66 |
| UC2 latest pension rules | partial | 7 | 161 |
| UC2 not-yet-effective trap (as of 2025-06-30) | answered | 5 | 76 |
| UC3 old vs new annual leave | answered | 5 | 154 |
| UC4 law applicable in 2019 | answered | 1 | 23 |
| UC5 verify a citation | answered | 2 | 23 |
| Out of scope (corporate tax) | abstained | 6 | 24 |

Run 4 used 558,922 input and 51,031 output tokens. The four runs plus a few single questions cost $4.14 of Kaggle's free quota.

How far to trust this:

- **The fixes were made against these same seven questions.** 7/7 shows the agent can do each use case, not how often it will. A held-out set is M7's job.
- **One run per configuration.** The same question passed and failed across runs with no code change (UC4 failed in runs 1 and 2 and passed alone in between), so single results are noisy.
- **The checks are narrow:** run status, citations verified, expected provisions cited, nothing from a not-yet-effective version cited as applicable, expected strings in the conclusion. Nobody has read the seven answers for legal correctness.
- **Latency is far from the PRD's 15 s target:** 23-161 s per question here, through a proxy and with the first question paying for the embedding model load.

## Using it

```bash
# credentials, resolved by the Anthropic SDK: ANTHROPIC_API_KEY (environment or .env), ANTHROPIC_AUTH_TOKEN,
# or an `ant auth login` profile (Anthropic Console account; API usage, not a Claude Pro/Max subscription)
uv sync --extra embed --extra agent
uv run vietlaw ask "Người lao động làm việc đủ một năm được nghỉ phép bao nhiêu ngày?"
uv run vietlaw ask "Điều kiện hưởng lương hưu?" --as-of 2025-06-30
uv run vietlaw eval agent             # demo set: UC1, UC2 (incl. not-yet-effective trap), UC4, UC5, abstention
uv run vietlaw research "Điều 113 Bộ luật Lao động 2019 quy định gì?" --trace   # sectioned answer + workflow
uv run vietlaw eval research          # agent vs non-agentic RAG baseline on eval/benchmark_v1_dev.jsonl
```

### Without an Anthropic key: the Kaggle Model Proxy

Kaggle Benchmarks gives each account a free inference quota behind an OpenAI-compatible proxy, and the Kaggle CLI issues a short-lived key for local use:

```bash
kaggle benchmarks quota                 # remaining free spend (USD)
kaggle benchmarks auth --env-file .env  # writes MODEL_PROXY_URL, MODEL_PROXY_API_KEY, LLMS_AVAILABLE, ...
```

Then add two lines to `.env`, using a model listed in `LLMS_AVAILABLE` and the proxy URL plus `/openapi`:

```
VIETLAW_LLM_MODEL=openai:anthropic/claude-sonnet-5@default
VIETLAW_LLM_BASE_URL=https://mp-staging.kaggle.net/models/openapi
```

VietLaw reads the key from `MODEL_PROXY_API_KEY` (or `VIETLAW_LLM_API_KEY`). The key expires after a few hours; run `kaggle benchmarks auth` again when requests start failing with 401. The same two settings work for any other OpenAI-compatible endpoint.

Through this path the Anthropic-only request settings (effort, prompt caching, server-side refusal fallbacks) are not sent, and the model is whatever the proxy offers, so results must be reported under that model's name.

HTTP: `POST /research {"question": ..., "as_of": ...}` → report, answer, plan, trace, evidence, usage (see [API.md](API.md)). `POST /chat` runs the same agent and returns the bare answer. `GET /runs/{run_id}` → stored trace. `GET /research/tools` → the tool list with permissions.

## Tests

`tests/integration/test_research_agent.py` (27 tests) covers the M5 scenarios with scripted models: citation, general, current-law and historical questions, old vs new law, an ambiguous question, insufficient and conflicting evidence, tool failure, tool and run timeouts, budget exhaustion and repeated calls, prompt injection in the question and in a web listing, invalid citations, an incorrect version, a hallucinated claim, the permission boundary, the API, the baseline and the benchmark. `tests/unit/test_research_units.py` covers date reading, plans, tool selection, the tool schemas, number checks and `salvage`.

`tests/integration/test_agent.py` drives the agent with a scripted model, so it makes no API calls. It covers:
- a verified answer
- a repaired fabricated quote
- an unrepaired answer becoming an abstention
- citations that were never retrieved, or not in force on the answer date
- explicit abstention
- the tool-call limit and the web-call cap
- a refusal and a tool error
- missing credentials
- instructions planted in a source: flagged, and a model that obeys them still cannot cite them
- an LLM that never answers (timeout run, abstention)
- conflicting sources graded `conflicting`

`tests/unit/test_evidence_and_injection.py` covers the grading rules and the instruction-like-text detector.

## Known limits

- Live runs go through the Kaggle Model Proxy (results in [EVALUATION.md](EVALUATION.md)); the default Anthropic configuration has not been measured.
- The injection detector is a keyword heuristic; the model's behaviour under injection is measured only by the live benchmark's `prompt_injection` category.
- The verifier checks that citations are grounded and correctly dated, not that the conclusion is legally right. That needs human review (the demo runner stores every answer) and the M7 agent benchmark.
- Comparison answers use `compare_provisions`, which finds the counterpart itself; change signals are keyword heuristics, reported as interpretation.
- `search_legal_terms` reads `legal_terms`, which is empty until term extraction (M3) has run on the corpus; the tool then says so.
- The number check can reject a true statement whose figure is written differently in the law (a large number in words, a fraction). The model is told to mark such a point as interpretation; how often this happens is not measured yet.
- Tool timeouts are enforced by PostgreSQL and by discarding late results; a non-database call that hangs is bounded by its own HTTP timeout and by the run timeout, not interrupted mid-call.
- `research-v6` was benchmarked once against plain RAG on 24 dev questions: equal on the correctness proxy, no unsupported claims returned, about 3 times the input tokens, and 3 timeouts including both comparison questions. See [eval/M5_agent_benchmark.md](eval/M5_agent_benchmark.md).
