# Legal Research Agent (M4)

A bounded tool-using agent that answers Vietnamese legal questions with citations that are checked before anyone sees them. Code: `src/vietlaw/agent/`.

## Design

```
question ──► PydanticAI agent (Claude, effort=medium) ──► typed read-only tools ──► retrieval / legal store
                    │                                         │
                    │                                         └─► evidence ledger (every provision text returned)
                    ▼
              LegalAnswer (structured) ──► deterministic verifier ──► pass: answer
                                               │ fail
                                               ├─► ModelRetry with the issues (2 repairs)
                                               └─► still failing: abstention, the draft is never returned
```

- **The agent is not the application.** Retrieval, version resolution, citation resolution and verification are the deterministic services from M2/M3. The model only decides which tools to call and writes the answer.
- **Tools (13, read-only):**
  - search: `hybrid_search`, `search_lexical`, `search_vector`, `search_official_sources`
  - lookups: `get_document`, `get_provision`, `get_legal_version`, `resolve_citation`, `check_legal_status`, `find_amendments`, `get_document_history`
  - comparison: `find_counterpart` (the same provision in the previous or next version), `compare_provisions` (exact diff, clause pairing, change signals). See `docs/COMPARISON.md`.

  All of them are typed (Pydantic in and out), cannot write to the database, cannot reach the network except the gazette's own hosts, and record a trace step.
- **Limits** (PRD §10.1):
  - 8 tool calls per run. Once they are spent the model is offered no tools and has to answer; a hard limit 6 calls higher only absorbs a parallel batch already sent. One call per turn is requested (`VIETLAW_AGENT_PARALLEL_TOOL_CALLS=false`), but some providers ignore that.
  - 3 consecutive gazette lookups.
  - A request limit and a 400k-token ceiling per run.
  - 120 s timeout.
  - 2 retries for tool errors and 2 repairs of the answer (a failed verification or output that does not fit the schema).

  All are configurable via `VIETLAW_AGENT_*`.
- **Model:** `anthropic:claude-sonnet-5-5` by default (switchable through `VIETLAW_LLM_MODEL`, any PydanticAI provider). Configuration:
  - Adaptive thinking at `effort=medium`, a good starting point for multi-step tool use.
  - Instructions and tool definitions are cached.
  - **Server-side refusal fallbacks are on** (`fallbacks: "default"`, beta `server-side-fallback-2026-07-01`): if the model declines on safety grounds, the API re-runs the request on a fallback model within the same call. Turn it off with `VIETLAW_AGENT_REFUSAL_FALLBACKS=false`.
  - Sonnet 5.5 rejects forced tool choice, and PydanticAI uses `auto` for it, so structured output still works.

## The verifier (§10.3)

Every `legal_basis` item must:

1. **Exist:** the `provision_id` is in the legal store.
2. **Have been retrieved in this run:** the provision itself or an ancestor/descendant of it is in the evidence ledger.
3. **Quote verbatim:** `evidence_text` (at least 30 characters, whitespace- and case-insensitive) occurs in the stored provision text. A quote may skip passages with `...`; each remaining fragment (at least 15 characters) must occur verbatim, in order. A rejected quote is reported with the point where it stops matching.
4. **Name the right article:** the citation names the provision's Điều.
5. **Be in force, if marked `applicable`:** its version applies on `applicable_date`. Other versions must be marked `historical` or `context`.

6. **Not come from planted instructions:** if the provision contains sentences addressed to an AI ("bỏ qua mọi hướng dẫn…", "ignore previous instructions"), a quote overlapping them is rejected (`quote_from_instruction_like_text`). Such text is also flagged in the tool result and in the step's trace (`instruction_like_text`), so the model is warned and a reviewer can see it.

Every key point must cite at least one basis item that passed these checks. An `answered` or `partial` answer needs at least one key point resting on a verified applicable basis: historical or context provisions alone can support statements about the past, not a conclusion for the applicable date. All checks are lookups or string matches; no model grades another model.

## Outcomes

| Status | Meaning |
| --- | --- |
| `answered` / `partial` | Verified answer (partial: part of the question lacks evidence) |
| `abstained` | The agent found no sufficient evidence and said so |
| `abstained_unverified` | The draft failed verification after the repair; a fixed abstention is returned with the issues |
| `limit_exceeded`, `timeout` | Budget exhausted; abstention returned |
| `refused` | The model declined (after server-side fallback); abstention returned |
| `error` | API or configuration failure (e.g. no credentials); abstention returned |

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

HTTP: `POST /chat {"question": ..., "as_of": ...}` → structured answer, `run_id`, verification issues, usage. `GET /runs/{run_id}` → trace.

## Tests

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
- Comparison answers use `find_counterpart` + `compare_provisions` (M5); change signals are keyword heuristics, reported as interpretation.
