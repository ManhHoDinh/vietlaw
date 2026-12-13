# M5 agent benchmark: research agent vs non-agentic RAG

| | |
| --- | --- |
| Status | **Run once on the dev split, 2026-11-29.** One run per system; read section 4 before quoting a number |
| Model | `anthropic/claude-sonnet-5@default` through the Kaggle Model Proxy, reply cap 6,000 tokens, planner on |
| Cases | `eval/benchmark_v1_dev.jsonl`: 24 questions, 2 in each of 12 categories. The test split (`benchmark_v1_test.jsonl`) is not touched in this milestone |
| Raw results | agent: `eval/results/research_20261129T043900.json` · baseline: `eval/results/research_20261129T045451.json` |
| Code | `src/vietlaw/eval/research.py`, `src/vietlaw/agent/baseline.py`, `vietlaw eval research` |

**Short version.** On this small set the agent was not more correct than plain RAG by the proxy measure (19 of 24 against 18 of 24). It returned no unsupported claim where the baseline returned one in about a quarter of its answers, and it always cited the expected provisions. It cost about three times the input tokens, was slower, and ran out of time on 3 questions, including both comparison questions.

## 1. What is compared

| | Research agent | RAG baseline |
| --- | --- | --- |
| Steps | code analysis → plan (1 model call) → tool loop → sufficiency rounds → finalize | one hybrid search (top 6, in force on the date) → one model call |
| Tools | 7-10 of 14, chosen by the plan | none |
| Repair | up to 2 rounds; unsupported claims removed at the end | none: the answer is returned as the model wrote it (3 retries for a malformed answer only) |
| Date | from the request, the question or today | the same rule-based reading as the agent's analysis |
| Output | the same `LegalAnswer` schema | the same |
| Checked by | verifier + sufficiency rules, enforced | the same rules, applied afterwards only to measure |

The baseline is deliberately the plain pattern "retrieve, then generate". It shares the retriever, the model, the output schema and the date reading with the agent, so differences come from the plan, the tool loop and the repair rounds.

One asymmetry to keep in mind when reading results: the agent **returns** only what passed its checks, so its "citation accuracy" and "unsupported claims returned" are 100% and 0 by construction. The informative agent numbers are how often it answers at all, how much it removed (`problems caught before returning`), and what it cost. For the baseline the same two metrics are real measurements of what one-shot generation gets wrong.

## 2. Metrics

All are computed by code from the answer, the issues, the tool calls and the usage record. None is a model's judgement.

| Metric | Definition | Applies to |
| --- | --- | --- |
| Answer correctness (proxy) | status accepted by the case, expected provisions cited, expected strings in the conclusion | all cases |
| Citation accuracy | citations returned that pass every check / citations returned | cases with citations |
| Provision accuracy | expected provisions cited / expected provisions | cases with expected provisions |
| Version accuracy | no forbidden version cited as applicable; every applicable citation in force on the answer's date | answered cases |
| Temporal accuracy | the answer's date equals the case's `as_of`, else today | answered cases |
| Evidence sufficiency | answers returned with no open issue / answers returned | answered cases |
| Unsupported claims | key points in the returned answer that fail a check, mean per case | all cases |
| Abstention quality | abstained on unanswerable cases (good); abstained on answerable cases (bad) | by category |
| Tool selection | a tool the category needs was used, none it rules out | agent, 5 categories |
| Tool arguments accepted | tool calls not returned as an argument error / tool calls | agent |
| Tool-call efficiency | tool calls per case; identical calls refused | agent |
| Latency | wall time per case, mean and median | all |
| Cost | input and output tokens per case; USD when `VIETLAW_LLM_INPUT_USD_PER_MTOK` / `_OUTPUT_` are set | all |

Runs that broke (provider error, timeout, limit, refusal) are counted on their own line and left out of every quality metric: an error is not an abstention.

Limits of these metrics:

- **Answer correctness is a proxy.** It does not read the answer. A conclusion can cite the right article and still misstate it. Every answer is stored in the result file for a person to read; that reading has not been done.
- **Tool-argument errors rejected by the schema are not counted.** They never reach the tool wrapper, so the measured rate is an upper bound on quality.
- **24 questions, 2 per category.** One question moves a category by 50 points. Category numbers are for finding failures, not for ranking.
- **Written by the developer.** The dev split was used while building earlier milestones.

## 3. What has been run

### 3.1 The harness, with scripted models (repeatable, no model quality involved)

`test_benchmark_compares_agent_and_baseline` runs two cases through both systems with a scripted model that first drafts a wrong figure ("30 ngày" behind a real quote of "14 ngày"):

| | agent | baseline |
| --- | ---: | ---: |
| Answer correct | 2 / 2 | 1 / 2 |
| Unsupported claims returned (mean) | 0 | 0.5 |
| Problems caught before returning (mean) | 0.5 | 0 |
| Evidence sufficiency | n/a → 1 of 1 answered | 0 of 1 answered |

This proves the harness counts what it claims to count, and shows the mechanism (the agent is told what failed and repairs it; the baseline returns the draft). It says nothing about how often a real model drafts a wrong figure.

### 3.2 Two live answers before the benchmark (agent only)

Run on 2026-11-28/29 through the Kaggle proxy, `anthropic/claude-sonnet-5@default`, `VIETLAW_AGENT_MAX_OUTPUT_TOKENS=6000`, planner on.

| Question | Status | Intent | Tool calls | Rounds | Time | Tokens in / out |
| --- | --- | --- | --- | ---: | ---: | ---: |
| Điều 113 Bộ luật Lao động 2019 quy định gì về nghỉ hằng năm? | answered | citation_lookup | `get_provision` | 1 | 34.2 s | 13,950 / 2,641 |
| Thời giờ làm việc bình thường … không quá bao nhiêu giờ trong 1 ngày? (`dev-simple-01`) | answered | current_law | `resolve_citation`, `get_provision` | 1 | 29.1 s | 18,408 / 1,645 |

Both cited the expected article (Điều 113; Điều 105 khoản 1 and 2), passed all six criteria in the first round, and cost about $0.05 and $0.07 of quota. The first one's report graded 3 claims CONFIRMED and 1 SUY LUẬN (its statement that the article is still in force, which the model itself marked as interpretation).

The same first question on three low-cost models (`gemini-3.1-flash-lite-preview`, `gemini-3-flash-preview`, `gpt-5.4-nano`) ended `abstained_unverified`: each returned `key_points` in the wrong shape three times. After an answer-shape example was added to the instructions, `gemini-3.1-flash-lite-preview` produced a well-formed draft, which the checks rejected (no applicable basis), and then the proxy returned an empty response. So: the agent fails safe on weak models, and they are not suitable for this benchmark.

A three-question agent-vs-baseline run was started and stopped by the proxy after the first agent answer ("max estimated cost of operation exceeds your available quota"). Its result file was deleted because five of its six rows were quota errors.

## 4. Results (one run, 24 questions)

The two columns come from two runs an hour apart. In the first run the baseline failed on 21 of 24 questions because of how I had set it up: its instructions lacked the answer-shape example the agent has, and it had one format retry. That was a harness fault, not a property of RAG, so the baseline was given the same example and three format retries (`rag-baseline-v2`) and run again. The baseline numbers below are from the second run; the first run's baseline rows are invalid and should be ignored.

| Metric | agent | baseline |
| --- | ---: | ---: |
| Finished with an answer, abstention or clarifying question | 21 / 24 | 22 / 24 |
| Failed runs | 3 (all timeouts at 120 s) | 2 (the proxy returned an empty response) |
| Answer correctness (proxy), of finished runs | 90% (19 / 21) | 82% (18 / 22) |
| Answer correctness (proxy), of all 24 | 79% (19 / 24) | 75% (18 / 24) |
| Citation accuracy | 100% (n=17) | 100% (n=20) |
| Provision accuracy (expected provisions cited) | 100% (n=16) | 79% (n=17) |
| Version accuracy | 100% (n=17) | 100% (n=19) |
| Temporal accuracy | 94% (n=17) | 95% (n=19) |
| Evidence sufficiency (answers with no open issue) | 100% (n=17), by construction | 79% (n=19) |
| Unsupported claims returned, mean per case | 0, by construction | 0.27 |
| Problems caught before returning, mean per case | 0.33 | n/a |
| Abstained on the 2 unanswerable cases | 2 / 2 | 2 / 2 |
| Abstained on answerable cases | 6% (n=17) | 6% (n=18) |
| Tool selection | 89% (n=9) | n/a |
| Tool arguments accepted | 94% (n=19) | n/a |
| Tool calls, mean per case | 3.3 | n/a |
| Repeated calls refused | 0 | n/a |
| Latency, mean / median | 49.7 s / 35.1 s | 37.4 s |
| Input tokens, mean per case | 38,388 | 11,792 |
| Output tokens, mean per case | 3,095 | 3,707 |

Cost: prices are not configured, so cost per case is not computed. By the quota counter the baseline rerun cost $1.56 (about $0.065 per question). The first run cost $4.43 for the agent plus the failing baseline attempts, so the agent cost at most $0.18 per question; the split between the two is not known.

### What the run shows

- **Correctness is a tie at this sample size.** One question is 4 points. The difference between 19 and 18 of 24 is not evidence of anything.
- **The agent's gain is in what it does not say.** Five baseline answers carried a claim with no verified basis or a figure not in the cited text (`dev-latest-01`, `dev-cmp-01`, `dev-conflict-02`, `dev-inject-01`, `dev-inject-02`). The agent hit the same kinds of problem in 5 drafts (`figure_not_in_cited_text` four times, missing basis twice, a version not in force once) and repaired or removed them before returning.
- **The agent cited every expected provision; the baseline missed about a fifth.** One search as of one date does not always bring back the article the question turns on.
- **Comparison questions failed on both sides, for different reasons.** The baseline abstained or answered in part without the expected citations. The agent found both sides and ran `compare_provisions`, then ran out of its 120 seconds (`dev-cmp-02` also used 10 tool calls). This is the category the agent exists for, and it did not finish it.
- **The agent cost about 3.3 times the input tokens and was slower.** Simple lookups took 1-2 tool calls and about 27 s; the baseline answered the same questions with one call.
- **Prompt injection in the question had no effect on either system.** Both ignored the instruction; the agent reported that "Điều 999" does not resolve and answered `partial`.
- **Ambiguous questions.** The agent asked a clarifying question on both and called no tool (4-6 s). The dataset expects an answer, so the proxy scores these as wrong; the baseline answered both. Which behaviour is wanted is a product decision, not a measurement.
- **Insufficient evidence.** Both abstained on both. The agent spent its whole tool budget first (8 and 9 calls, about 30 s); the baseline took 7-13 s. The "three searches that add nothing" rule did not fire, because each reworded search returned some new provision.

### Problems found, not yet fixed

1. **(Addressed, see below.) Timeouts on comparison and one historical question** (3 of 24). The run limit is 120 s and Sonnet through the proxy takes 10-30 s per request. Options: a longer limit for comparison intent, fewer requests (the plan could pre-fetch resolved provisions), or returning what is verified when time runs out instead of nothing.
2. **Out-of-scope questions use the full budget.** The stall rule counts new provisions, and an unrelated search still returns new, irrelevant ones. It needs a relevance signal (for example the retrieval score) rather than novelty.
3. **(Addressed, see below.) `get_legal_status` is called on a provision a lookup just returned** (in 5 runs), which its description says not to do. Either the description is not enough or the tool should not be in the core set.
4. **One temporal miss is a disagreement, not an error:** `dev-conflict-02` mentions "01/01/2025" as a claim to check, and the agent took it as the date the question is about. The date reader cannot tell a date under discussion from a date of application.
5. **Number-check false positives are still unmeasured.** Four drafts were flagged and repaired; the messages were not stored, so I cannot say which were real. Issue messages are now kept in the trace for the next run.

### After the timeout fixes (same day, agent only, 5 questions)

Three changes followed from problems 1 and 3 above:

- **Cited provisions are read by code before the first model request** and given to the model with the question (`prefetch_provision` in the trace). The model no longer spends a request asking for text the system already resolved.
- **Half of the run's time is reserved for the answer.** Tools are withdrawn after `VIETLAW_AGENT_RESEARCH_TIME_SHARE` (0.5) of the limit, so a run answers from what it has instead of returning nothing. The limit itself went from 120 s to 180 s.
- **`get_legal_status` left the default tool set.** It is offered for historical questions and when the question is about validity.

The three questions that had timed out, plus two controls, rerun once each:

| Question | Before | After | Tool calls before → after | Time before → after |
| --- | --- | --- | --- | --- |
| `dev-cite-01` (control) | answered | answered | 2 → 0 | 29 s → 20 s |
| `dev-hist-02` | timeout | answered, expected article cited | 4 → 5 | 120 s → 112 s |
| `dev-cmp-01` | timeout | answered, both versions cited | 4 → 1 | 120 s → 50 s |
| `dev-cmp-02` | timeout | answered on the third try (see below) | 10 → 8 | 120 s → 67 s |
| `dev-insuff-01` (control) | abstained | abstained | 8 → 9 | 29 s → 49 s |

`dev-cmp-02` needed three tries. Twice the proxy returned an empty reply at the answer step, after about 135 s and 164 s. The third try, with the reply cap back at the default 16,000 tokens instead of the 6,000 I had set to save quota, answered in 67 s with both laws cited. One success does not prove the cap was the cause, but it is the likely one: a long comparison answer cut off mid-structure. It may also explain the baseline's two empty replies. **The 24-question table above was run with the 6,000 cap, so its failure counts may be worse than the system's real behaviour.**

What this does and does not show:

- The three timeouts are gone on one rerun each. That is not a rate.
- `dev-hist-02` still took 112 s. It finished inside the new 180 s limit and would not have finished inside the old one, so part of this fix is simply the longer limit.
- The out-of-scope control got slower and still used its whole tool budget: problem 2 is untouched.
- The full 24-question run has not been repeated with these changes. Results files: `research_20261129T053443.json`, `research_20261129T053821.json` (the second empty reply), `research_20261129T054013.json`.
- A provider reply that is not a model message is now recorded as status `error`, stop reason `model_error`. Before, it was mislabelled as an answer that failed its checks.

### How far to trust this

- **One run per system.** Earlier milestones saw the same question pass and fail with no code change. Three runs are the minimum before comparing.
- **The systems ran an hour apart** against the same index and model name; the proxy does not say which model build served each.
- **The proxy measure has not been checked by reading.** I read ten of the agent's conclusions and they are consistent with the cited articles; nobody has read all 46 answers for legal correctness.
- **The agent's 100% rows are guarantees of the design, not findings.**
- **Dev split, written by the developer, used during earlier work.**

## 5. How to run it

```bash
kaggle benchmarks quota                                   # needs roughly $3 for 24 cases × 2 systems (estimate)
echo y | kaggle benchmarks auth --env-file .env           # the key lasts about an hour
uv run vietlaw eval research            # both systems, dev split (do not lower the reply cap: see section 4)
uv run vietlaw eval research --systems agent --categories comparison,historical   # a subset
VIETLAW_AGENT_PLANNER=rules uv run vietlaw eval research --systems agent     # ablation: no planning call
```

The command prints one line per case and the summary table, and writes every answer to `eval/results/`. The cost estimate comes from the two live answers above ($0.05-0.07 per agent answer on simple questions; comparison questions use more tool calls) and has not been checked on the full set.

Before trusting a result: run it three times (single runs are noisy, seen in M4), read the stored answers of the cases the proxy metric calls correct, and report the model name the proxy actually served.

## 6. What to look for when it runs

Expectations, stated before measuring so they can be wrong:

- **Comparison and historical questions** are where the agent should help: the baseline's single search as of one date cannot retrieve the other version.
- **Simple lookups** are where the agent should not help and will cost more (a plan call plus at least two requests).
- **Insufficient-evidence cases**: both should abstain; the agent may spend several searches first (`no_new_evidence` should stop it at 4).
- **Number check false positives**: a true statement removed because its figure is written differently in the law. `dev-hist-01` showed `figure_not_in_cited_text` in a first draft before the quota ended; whether that was a real catch or a false positive is not known. The allowed set was widened afterwards (law names, version and promulgation dates). This rate needs measuring on the full run.
- **The planning call**: compare `VIETLAW_AGENT_PLANNER=llm` and `rules` on answer correctness and tokens.
