# M5 Learning Notes: the Legal Research Agent

Read alongside [../AGENT.md](../AGENT.md) (reference) and the code under `src/vietlaw/agent/`. Every example below is from this repository: either a test in `tests/integration/test_research_agent.py` (scripted model, repeatable) or a live run recorded in [../eval/M5_agent_benchmark.md](../eval/M5_agent_benchmark.md).

Try it:

```bash
uv run vietlaw research "Điều 113 Bộ luật Lao động 2019 quy định gì về nghỉ hằng năm?" --trace
uv run pytest tests/integration/test_research_agent.py -q     # 27 scenarios, no API calls
curl -s localhost:8000/research -H 'content-type: application/json' \
     -d '{"question": "Vào năm 2019, người lao động được nghỉ hằng năm bao nhiêu ngày?"}'
```

## 1. What makes this system an agent

A program is an agent when **the model decides the control flow**: what to do next depends on what the model just saw, and the number of steps is not fixed in code.

Compare the two systems in this repository:

| | RAG baseline (`agent/baseline.py`) | Research agent (`agent/research.py`) |
| --- | --- | --- |
| Who chooses the steps | code: search once, generate once | the model: which tool, which arguments, again or stop |
| Number of model calls | 1 | 1 plan + as many as it needs, up to the limits |
| Can it look again after reading | no | yes |
| Can it compare two versions | only if both happened to be retrieved | yes: it asks for the counterpart |

The live run for "Điều 113 Bộ luật Lao động 2019 quy định gì?" took one tool call (`get_provision`) because code had already resolved the citation. A comparison question takes a search, then `compare_provisions`. Nobody wrote those two paths; the model chose them from the same tool set.

It is still a **bounded** agent. The model chooses among 7-10 read-only tools and cannot do anything else. Everything that decides whether an answer is acceptable is code.

**What an agent is not.** It is not "an LLM with a long prompt", and it is not more accurate by nature. Each extra model call is another chance to go wrong. The agent earns its place only where one retrieval is not enough: follow-up lookups, version checks, comparisons.

## 2. The agent loop

```
            ┌────────────────────────────────────────────────────┐
            ▼                                                    │
   model request ──► tool call(s)? ──yes──► run tool ──► result ─┘
            │
            no: a structured answer
            ▼
     output check (code) ──problems, rounds left──► feedback ──► back to the model
            │
            ok, or rounds spent
            ▼
          finalize
```

In PydanticAI terms (`build_agent`): `Agent(output_type=LegalAnswer, tools=ALL_TOOLS)` runs this loop. Each iteration is one model request. The model either calls tools (results are appended to the conversation) or produces the output. `@agent.output_validator` is the output check: raising `ModelRetry` sends its message back and the loop continues.

State lives in three places, on purpose:

| State | Where | Who writes it |
| --- | --- | --- |
| Conversation (messages, tool results) | the framework | the loop |
| Evidence ledger: every provision text returned | `AgentDeps.ledger` | tools |
| Run control: seen calls, failures, stalled searches, rounds, stop reason | `AgentDeps` | the `bounded` wrapper and the output check |

The model sees only the conversation. It cannot see or change the ledger or the counters. That is why "the model said it retrieved it" is never accepted: the verifier asks the ledger.

**Context management.** A tool result enters the conversation and stays, so it is paid for on every later request. Results are therefore kept small: search hits are cut at 1,500 characters, a provision at 8,000, long unchanged runs in a diff collapse to "… [N words unchanged] …", lists are capped (10 results, 20 documents, 40 relationships). The full text is still in the ledger for verification. This is the main cost lever: the live citation question used 13,950 input tokens over 3 requests.

## 3. Planning vs reactive tool calling

A **reactive** agent starts calling tools at once and decides each step from the last result. A **planning** agent first writes down what it is trying to find out.

This agent plans lightly, in two layers:

1. **Code** (`analyze_question`): finds the date and resolves citations. Free, and it cannot hallucinate. "Vào năm 2015" becomes 2015-12-31; "Bộ luật Lao động 2019" does not become a date.
2. **Model** (`PlanDraft`): intent, sub-questions, evidence needed, tools. One call, about 2,000 tokens in the live run.

The plan matters only because **code uses it afterwards**:

- The plan's date becomes the default date of every tool. In `test_historical_question` the scripted model never passes a date, yet the search runs as of 2015-12-31 and returns only the 2010 law.
- The plan's intent selects the tools offered (7 for a general question, 6 for a citation lookup).
- The plan's intent selects evidence checks: a comparison must cite two versions.
- The plan's date is checked against the answer's date (`answer_not_about_the_planned_date`).

A plan that nothing reads is decoration. That is the test to apply to any "planning" feature.

**Costs and limits of planning.** It adds one model call to every question, including the easy ones. A wrong plan steers the whole run wrong: so the plan is small, a date passed by the caller cannot be overridden by the planner, and a planner failure falls back to rules (`test_planner_failure_falls_back_to_rules`). Whether the plan pays for itself is an ablation, not an assumption: `VIETLAW_AGENT_PLANNER=rules` runs the same agent without the planning call.

## 4. How tool schemas affect model behaviour

The model never sees the Python function. It sees a name, a description and a JSON schema. Those three are the tool's whole interface, and they are prompt text.

| Choice in `tools.py` | Effect on the model |
| --- | --- |
| Name says the action and the object (`get_version_as_of_date`) | picked for the right job without reading further |
| Description says when **not** to use it | fewer wasted calls; "Do NOT use it to find rules" keeps `search_legal_terms` for definitions |
| One tool finds the counterpart **and** diffs it (`compare_provisions`) | one call instead of two, and no chance to pass the two ids in the wrong order |
| Limits in the schema (`top_k` 1-10, `ProvisionId` pattern) | a bad value is refused before the function runs and the model is told what was wrong |
| A missing document number returns `NotInStore`, not an error | the model reports "not in the store" instead of retrying variations until the budget is gone |
| Notes inside results ("Only versions in force on 2019-06-01 were searched") | the model learns what the result does *not* contain |
| Fewer tools offered | fewer wrong choices; the model cannot call what it cannot see |

Two things learned the hard way in this milestone:

- **The output schema is a tool schema too.** Three low-cost models returned `key_points` as a list of strings or numbers, three times in a row, and the run ended with no answer. The schema was correct; it was not enough. A short example of the answer's shape in the instructions fixed the format on the next try. When a structure is nested, show it once.
- **Renaming a tool is a behaviour change.** The tool names changed to the ones in the M5 brief, so results from prompt `research-v5` are not comparable with `research-v6`.

## 5. Why agents need budgets

A loop whose exit is decided by a model has no natural end. Three things go wrong without limits:

- **It does not stop.** A model unsure of its answer searches again. An earlier live run of this project hit the tool limit on three of seven questions.
- **It costs more each step.** The conversation grows with every result, so request N pays for the results of requests 1 to N-1.
- **It hides failure.** A run that times out returns nothing, which is worse than a small honest answer.

So every dimension has a ceiling: tool calls (8), retries per tool (2), research rounds (2), run time (120 s), tool time (20 s), tokens (400,000). See the table in [../AGENT.md](../AGENT.md).

The important design point: **limits are enforced by removing the tools, not by asking.** `tools.offered` runs before every model request and returns `None` for a tool that should not be available. With no tools on offer, the only thing the model can do is answer (`test_spent_tool_budget_leaves_the_model_only_the_answer` shows the offered count going 7, 7, 7, 0). The prompt also states the budget, because a model that knows it has 8 calls plans for 8.

## 6. Evidence sufficiency

The question "do I have enough?" must not be answered by the model's confidence. Models are confident about wrong answers, and the confidence is not a measurement of anything.

Here "enough" is six checks done by code (`agent/sufficiency.py`): relevant evidence, valid source, correct version, temporal correctness, citation validation, no unresolved contradiction. Each is a lookup or a string comparison.

Three examples from the tests:

- **Incorrect version** (`test_incorrect_version_is_rejected_then_repaired`). A 2015 question answered with today's law fails twice: first the date (`answer_not_about_the_planned_date`), then, with the date fixed, the version (`version_not_in_force_on_date`). The third draft cites the 2010 law and passes. The trace shows the three rounds.
- **Hallucinated claim** (`test_hallucinated_claim_is_removed_and_the_rest_is_kept`). The model cites a real provision with a real quote, then claims "30 ngày lương". The quote check passes. The number check does not: 30 is not in the cited text. The claim is removed and the answer becomes `partial`.
- **Inference labelled as inference** (`test_derived_number_is_accepted_only_as_interpretation`). "14 ngày, tức 2 tuần" is acceptable only when the point is marked `is_interpretation`; it is then reported as SUY LUẬN, not as the text of the law.

**What the checks cannot do.** They show that an answer is *grounded*: every citation is real, dated correctly and quoted exactly, and stated figures come from the cited text. They do not show that the conclusion is *legally right*. A model can quote the right clause and misread it. That gap is why the claim kinds exist (legal text / interpretation / inference / unresolved) and why answers are stored for human reading.

## 7. Stopping criteria

A run stops researching for one of these reasons, recorded as `stop_reason`:

| Reason | Trigger | Why it is right to stop |
| --- | --- | --- |
| (none) | the model answered and the checks passed | sufficient evidence |
| `tool_budget_spent` | 8 tool calls | cost ceiling |
| `repeated_tool_calls` | 2 identical calls | an identical call cannot return anything new |
| `no_new_evidence` | 3 searches in a row added no new provision | searching is not resolving the uncertainty |
| `time_reserved_for_answer` | half the run's time is used | researching until the clock runs out returns nothing; the first live benchmark lost 3 of 24 runs that way |
| `timeout`, `usage_limit_exceeded` | time or tokens | cost ceiling |
| `model_error`, `answer_format_retries_spent` | the provider failed, or the answer never fit the schema | nothing more can be done in this run |

"Stop when sufficient" and "stop when stuck" are different rules and both are needed. Without the first the agent over-researches. Without the second it burns its budget rephrasing a search for a law the store does not hold.

After stopping, the run still **finalizes**: verified claims are kept (`partial`), or the run abstains and lists what was missing. A stop is never a silent failure.

## 8. Agent reliability

Reliability here does not come from a better prompt. It comes from where the guarantees are placed.

| Risk | Guarantee | Where |
| --- | --- | --- |
| Made-up citation | provision must exist and be in this run's ledger | `verify_answer` |
| Misquoted law | verbatim match, whitespace-insensitive | `quote_problem` |
| Wrong version | provision-level dates checked against the answer's date | `provision_applies` |
| Made-up figure | numbers stated as law must be in the cited text | `sufficiency_issues` |
| Instructions planted in a source, the question or a web listing | text reaches the model only as data, with a warning note; a quote from such a sentence is refused; tools are read-only, so obeying it changes nothing | `injection.py`, `bounded` |
| A tool breaks | typed `ToolFailure`, savepoint rollback, tool withdrawn after 2 failures | `bounded` |
| The model loops | tools withdrawn | `offered` |
| The provider fails | `error` status with an abstention; the caller never gets an exception | `run_research` |
| The planner fails | rule-based plan | `make_plan` |

The pattern: **let the model propose, let code dispose.** The model is good at reading a question and choosing a next step. It is not a reliable judge of its own output, so it is never asked to be one.

Reliability still has to be measured, because single runs are noisy: the same question can pass and fail across runs with no code change (seen in M4). The benchmark therefore reports rates over a set of questions, and should be run several times before a number is trusted.

## 9. Agent trace analysis

A trace answers "why did the run end this way?" without rerunning it. This agent records two levels:

- **Stages** (7): name, status, duration, details. The plan, the sufficiency rounds, the final criteria.
- **Tool calls**: sequence, tool, arguments, a summary of the result, duration, error.

How to read one, using the live run on record:

```
analyze_question   ok        56 ms     'Điều 113 Bộ luật Lao động 2019' → resolved
plan               ok      4655 ms     intent, tools offered
research           ok     29525 ms
 1. get_provision  14 ms   {"provision_id": "ver:45-2019-qh14:2021-01-01#dieu-113"}
sufficiency                            1 round, sufficient
finalize                               answered; 3 claims confirmed, 1 inferred
```

Things to look for:

| Symptom in the trace | Likely cause | Where to fix |
| --- | --- | --- |
| Tool time is milliseconds, the run is 30 s | the time is model latency, not retrieval | model, effort, fewer requests |
| Several searches with reworded queries | the store lacks the topic, or the description invites it | corpus; search description |
| `repeated: true` steps | the model lost track of what it has | shorter results; clearer notes |
| A tool called that the question did not need | description too broad, or too many tools offered | description; `tools_for` |
| Rounds > 1 with the same issue code | the feedback message does not tell the model how to fix it | the issue's message |
| `ModelRetry` errors on one tool | its arguments are easy to get wrong | the schema: fewer, clearer arguments |
| `stop_reason: no_new_evidence` then `abstained` | correct behaviour for an out-of-scope question | nothing |
| Plan intent wrong for the question | cue words, or the planner prompt | `plan.py` |

One such reading already paid off. On "Điều 113…" a low-cost model made 8 calls, including `get_provision` twice with the same id; the trace showed `repeated_tool_calls` and the two refused calls costing 0 ms. The stronger model made 1 call. The difference was the model, not the tools, and the limit contained it.

## Questions to check your understanding

1. Why does the verifier ask the ledger, not the conversation, whether a provision was retrieved?
2. The model answers a 2015 question correctly but sets `applicable_date` to today. Which check fails, and what would be lost if the check were removed?
3. A search returns the same five provisions for three different queries. What happens next, and why is that better than letting the model decide?
4. Why is "30 ngày" caught when its quote is verbatim? What kind of wrong claim would this check miss?
5. What would you measure to decide whether the planning call is worth its cost?
