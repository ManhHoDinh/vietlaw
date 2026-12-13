# M7 Learning Notes: Evaluating an AI System You Want to Trust

Read alongside [../EVALUATION.md](../EVALUATION.md) (reference), [../eval/M7_evaluation_and_ablation.md](../eval/M7_evaluation_and_ablation.md) (the numbers) and `src/vietlaw/eval/`. Everything below can be reproduced:

```bash
uv run vietlaw quality check                 # benchmark pins, gold vs the store, question overlap
uv run vietlaw quality run --split dev       # 7 deterministic suites, no model call (~1 minute)
uv run vietlaw quality ladder --split dev    # ablation arms A0-A7
uv run vietlaw quality answers --split dev   # live agent: spends model quota
uv run vietlaw quality gate                  # compare with the baseline; exit 1 on a regression
uv run vietlaw quality report                # docs/eval/m7_dashboard.html + Markdown summary
uv run vietlaw trace --last 5                # recent runs; `vietlaw trace <run_id>` for one
uv run pytest tests/unit/test_m7_eval.py tests/integration/test_m7_suites.py -q
```

## 1. Why AI evaluation is difficult

Ordinary software has a specification, and a test checks the output against it. An AI system fails that model in five ways. Each one shaped a design choice here.

| Difficulty | What it looks like in VietLaw | What we do about it |
| --- | --- | --- |
| **No single right output.** | "Người lao động được nghỉ 12 ngày" and "12 ngày làm việc mỗi năm" are both right. | Check *facts* (any accepted wording) and *citations* (which provision), never the whole string. |
| **The answer can be right for the wrong reason.** | The agent says "45 ngày" and cites an article about something else. | Score the answer and its evidence separately: fact recall, citation precision, citation recall. |
| **Output is not repeatable.** | The same question passed and failed on different runs in M5. | Deterministic suites for everything that does not need a model; wide tolerances and intervals for what does. |
| **The benchmark leaks.** | Fix a failure you saw on the test set, and the test set now measures your memory of it. | Dev / test split, pinned by hash, every test run logged in the manifest. |
| **The metric is a proxy.** | "Expected provision cited" is not "the legal reasoning is correct". | Say what each metric cannot see, next to the metric. Store every answer so a person can read it. |

A sixth difficulty is specific to law: **the truth moves**. A correct answer about annual leave in 2018 is a wrong answer in 2022. So every example carries the date it is about, and "today" is frozen at `REFERENCE_DATE` (2026-11-29). Without that, the benchmark would silently change meaning on the day Law 24/2026 takes effect.

## 2. How to build a trustworthy benchmark

A benchmark is trustworthy when three claims can be checked by someone else. `src/vietlaw/eval/benchmark.py` has one function per claim.

**Claim 1: "this is exactly what was measured."** `eval/benchmark_v3/manifest.json` pins every benchmark file by SHA-256. Each result file records the manifest digest. Edit one gold id and `verify()` fails:

```
eval/benchmark_v3/test.jsonl: content differs from the frozen manifest (re-freeze as a new version)
```

Changing gold is allowed. Doing it without a new version is not.

**Claim 2: "the gold is right."** `validate_against_store` checks that every gold provision id exists and that every `expected_evidence` quote is verbatim in the stored text. This catches the most common benchmark bug: a label that was right when written and is wrong now, because the corpus was re-parsed.

**Claim 3: "the system has not seen the answers."** Three mechanisms:

- *Order of work.* The 42 examples were written from the legal text before any M7 code ran on them. `make_benchmark.py` is committed so the authoring is visible.
- *Exposure labels.* Each file is `dev` (look freely, tune on it), `test` (held out) or `gold` (labelled facts with nothing to tune). `benchmark_v1_test` is honestly labelled `dev`: it guided fixes in an earlier milestone, so it is no longer a test set.
- *Overlap check.* `contamination_report` compares every question with every question in every other file. While writing the benchmark it caught a real leak: an out-of-scope question I wrote from memory was word for word the one already in `agent_demo_v0`. It also found 9 overlaps among the older files, for example `retrieval_v2/test:test-hist-07` is identical to `retrieval_smoke_v0:lookup-09`. Those are reported, not hidden.

**What makes an example useful.** Each row answers "what would a correct answer have to contain?":

| Field | Example (`his-01`) |
| --- | --- |
| query, category | "Thời gian thử việc tối đa với công việc cần trình độ cao đẳng trở lên…", `historical_as_of` |
| as_of / expected_temporal_scope | 2018-06-01, top result must be `in_force` on that day |
| expected_versions / documents | `ver:10-2012-qh13:2013-05-01`, 10/2012/QH13 |
| expected_provisions (graded) | Điều 27 of the 2012 code: 2 |
| expected_evidence | the verbatim sentence "Không quá 60 ngày đối với công việc…" |
| expected_answer_facts | `[["60 ngày"]]` |
| citation_requirements | must cite Điều 27; must **not** cite the 2019 code as applicable |
| expected_abstention | false |

The "must not cite" field matters most. Điều 25 of the 2019 code also says 60 days for this job type, so an answer from the wrong law gets the number right. Only the citation requirement catches it.

**Limits of this benchmark.** One author. Three examples per category (1 dev, 2 test), so a category result is an anecdote. Six documents. The Wilson interval for 2 of 2 is 34% to 100%: the framework prints it so that nobody reads "100%" as certainty.

## 3. Retrieval metrics versus answer metrics

They answer different questions, and a system can be good at one and bad at the other.

| | Retrieval metric | Answer metric |
| --- | --- | --- |
| Question | Did the right provision come back, near the top? | Is what the user reads correct and supported? |
| Needs a model | No | Yes |
| Repeatable | Exactly | No |
| Cost | Milliseconds | Seconds and money per case |
| Examples | Recall@K, MRR, nDCG, leakage@5 | fact recall, citation precision, abstention quality |

- **Recall@K**: of the provisions that answer the question, how many are in the top K. It is the ceiling for a single-shot RAG: a provision that was not retrieved cannot be cited.
- **MRR@10**: 1 / rank of the first right provision. It rewards putting one right thing first.
- **nDCG@10**: like recall, but graded (2 = answers, 1 = useful) and discounted by rank.
- **Leakage@5** (ours): share of the top 5 that comes from a version not in force on the question's date. This is the metric that plain RAG does not know it needs.

Why keep both kinds? Because they localise failures. If recall@5 is 1.0 and the answer is wrong, the fault is in reading or reasoning. If recall@5 is 0, no prompt change will help. The `research_completeness` metric connects them for the agent: it checks whether some tool call actually returned the answering provision.

## 4. Citation precision versus citation recall

Both are computed at article level in `metrics.citation_scores`.

- **Recall** = required provisions that were cited / required provisions. Low recall means the answer is unsupported or incomplete.
- **Precision** = cited provisions that are gold / cited provisions. Low precision means the answer pads itself with provisions that do not bear on the question.

They pull in opposite directions. An agent that cites ten articles has high recall and low precision. An agent that cites one has high precision and may miss the decree that qualifies the law. The unit test shows the two cases side by side:

```python
citation_scores(["dieu-1/khoan-2", "dieu-9"], gold, required=["dieu-1"])  # (0.5, 1.0): complete, padded
citation_scores(["dieu-2"], gold, required=["dieu-1"])  # (1.0, 0.0): tidy, misses the point
```

For legal work, recall failures are the dangerous ones (a missing exception), and precision failures are the costly ones (the reader must check every citation). A third number is separate from both: the **hallucinated citation rate**, citations that fail verification (unknown id, text never retrieved, quote not in the text). Precision asks "is this citation relevant?". Hallucination asks "is this citation real?".

## 5. Ablation methodology

An ablation answers "what does this component buy?". The rules that make the answer believable:

1. **One change per arm.** A0 dense → A1 + lexical → A2 + entity/citation resolution → A3 + ontology lists → A4 + graph → A6 + temporal filter. If two things change at once, the difference belongs to neither.
2. **Same questions, same index, same model.** Every arm runs the same split in one process.
3. **Paired comparison.** Each question is scored under both arms and the differences are resampled (bootstrap, fixed seed). Pairing removes the variation between easy and hard questions, which is larger than the effect being measured.
4. **Report the interval and the win/loss count.** "+0.11 MRR [+0.02, +0.24] (7/3)" says more than "+0.11".
5. **A difference whose interval includes 0 is "no measurable difference".** It is not a small win.
6. **A component that shows no benefit is a candidate for removal**, not a feature to describe.

Two arms cannot be measured by retrieval metrics at all, because they act on the answer: A6 (is the cited version in force?) and A7 (is the citation real and the quote exact?). Counting how often they fire on live runs measures the model's error rate that day, not the check. So `eval/faults.py` uses **fault injection**: build answers that are correct by construction, break each in one known way, and see whether the verifier notices. Result: the detection rate per fault type and the false-alarm rate, exactly repeatable and free.

What the ladder showed on the held-out split is in the report. The short version: entity resolution and the temporal filter have intervals clear of zero; hybrid, ontology lists and graph expansion do not, on 23 ranked questions.

## 6. Agent evaluation

An agent adds a trajectory to the answer, so it adds metrics about the trajectory.

| Layer | Metrics | Read from |
| --- | --- | --- |
| Outcome | answer correctness (facts), end-to-end pass | the answer |
| Grounding | citation precision / recall, provision and version accuracy, unsupported claims, hallucinated citations | the answer + the verifier |
| Judgement | abstention precision / recall, clarification on ambiguous questions | status vs `expected_abstention` |
| Trajectory | tool selection, tool argument correctness, research completeness, repeated calls, tool-call count | `agent_steps` |
| Economics | latency p50 / p95, tokens, cost | `usage` |

**Abstention is a two-sided metric.** An agent that always abstains never hallucinates. So abstention is scored like a classifier: *recall* = unanswerable questions it declined; *precision* = declined questions that really were unanswerable. The M7 suite shows both, plus `answered_unanswerable_rate`, which is the number a user would care about.

**Failed runs are not answers.** A timeout or a provider error is counted on its own line and excluded from quality means. Otherwise an outage looks like a drop in legal accuracy.

**One label per failure.** `suites.failure_kind` assigns each failed case the most specific cause: `answered_unanswerable`, `ambiguity_not_flagged`, `abstained_wrongly:<stop reason>`, `wrong_version_cited`, `missing_required_citation`, `missing_fact`, `unverified:<code>`. A pass rate tells you how often; the distribution tells you what to fix first.

## 7. Regression testing

A regression is a quality drop that nobody chose. Three layers stop it.

| Layer | Runs | Catches |
| --- | --- | --- |
| Unit + integration tests (`pytest`) | every change | broken code, a changed metric formula, a suite that scores differently on the synthetic corpus |
| `vietlaw quality gate` | before merging a change to retrieval, ontology, agent or update code | a metric below baseline minus tolerance; a metric that stopped being computed |
| Update-pipeline gates (M6) | before every index release | retrieval regression on the staged index, ontology and citation gates |

Design points of the gate (`eval/regression.py`):

- **The baseline is a file in git** (`eval/baselines/m7_baseline.json`). Changing it is a reviewed diff with a reason.
- **Tolerance follows sample size.** A metric on 14 cases moves in steps of 0.07, so the default tolerance for deterministic suites is one case. Agent suites get 0.10 because identical runs differ. A gate tighter than the noise fails at random, and a gate that fails at random gets switched off.
- **A missing metric fails the gate.** The easiest way to "fix" a regression is to stop measuring it.
- **Timings and costs are compared but never gated.** They depend on the machine and the provider.

Which regression suite applies to which change:

| Change | Run |
| --- | --- |
| Chunking, fusion, entity resolution, graph, reranker | `quality run --suites retrieval,ontology,temporal` + gate |
| Citation parser / resolver | `--suites citation,ontology` + gate |
| Version logic, effectivity | `--suites temporal,retrieval,verifier` + gate |
| Agent prompt, tools, verifier | `--suites verifier` + gate, then `quality answers --split dev` |
| Update workflow | `--suites update` + gate |

## 8. Feedback versus ground truth

User feedback is evidence. It is not a label.

| | Ground truth | Feedback |
| --- | --- | --- |
| Who | someone who checked the legal text | whoever was using the product |
| Coverage | chosen to cover categories | skewed to what annoyed people |
| Reliability | verified | a "wrong answer" report is sometimes itself wrong |
| Use | scores the system | proposes where to look |

So the feedback loop (`src/vietlaw/feedback/`) never changes the system by itself. Each of the 10 feedback kinds maps to reviewable **proposals**:

```
wrong_legal_version  →  version_correction + benchmark_addition
wrong_provision      →  citation_correction + retrieval_tuning
parsing_error        →  parser_fix
ontology_issue       →  alias / entity-resolution / relationship correction (by aspect)
```

A reviewer approves or rejects. Approval records the decision and writes an audit row with `applied: false`. It does not edit the ontology, the index or any benchmark file. The integration test hashes 13 legal tables before and after approving every proposal kind and asserts they are identical.

Two reasons for this strictness. First, a legal store that changes because a user clicked "wrong" cannot be audited. Second, feedback that flows straight into the benchmark makes the benchmark measure agreement with users, not correctness. The path from feedback to ground truth is: proposal → a person checks the legal text → a new benchmark example in the next benchmark *version*.

## 9. Observability

A metric says *that* something failed. A trace says *where*. `vietlaw trace <run_id>` (or `GET /runs/{id}/trace`) renders one run as 11 sections: request, classification, plan, tool calls, retrieval, ontology lookups, citation verification, answer generation, validation, retries, outcome.

- **It is built from what is stored**, not from logs, so it works for any past run.
- **Redaction is on by default.** API keys, tokens, emails, phone numbers and ID numbers are masked. Document numbers, dates, provision ids and run ids are not: a redactor that masks `45/2019/QH14` is useless for legal traces, so those negatives are unit-tested.
- **It says what is missing.** The current agent stores candidate ids in rank order but no scores, tool outputs cut to 300 characters, and no per-citation pass record. The export marks these (`scores_recorded: false`) instead of guessing.

## 10. Quality, cost and latency

Every component costs something. The ablation table has a latency column for that reason.

| Component | Quality effect (held-out) | Cost |
| --- | --- | --- |
| Lexical search | not measurable on this set | +220 ms p50 |
| Entity / citation resolution | entity accuracy +0.38, citations 0 → 1.0 | +60 ms |
| Temporal filter | leakage 0.26 → 0.07, MRR +0.11 | none (a filter) |
| Graph expansion | none measured | +150 ms |
| Reranker (M4 measurement) | no dev gain | +30 s per query on CPU |
| Agent loop vs single-shot RAG (M5) | 19 / 24 vs 18 / 24 | several model calls instead of one |
| Verifier | 100% of injected faults caught | none (code) |

How to use such a table:

1. **Set the budget first.** "p95 under 2 s for retrieval" removes the reranker before any quality argument starts.
2. **Buy the cheap, large effects.** The temporal filter costs nothing and removes most stale law from the results.
3. **Prefer checks in code to checks by model.** The verifier adds no latency and no cost, and its behaviour is testable.
4. **Keep a component with no measured benefit only with a stated reason**, and write the reason down. Graph expansion stays for change questions (M4 found one case); that is a judgement, and the report says so.
5. **Measure cost per correct answer**, not per answer. A cheaper model that abstains twice as often is not cheaper.

## 11. What I would do next

- A second annotator on the 42 examples, and a lawyer's read of the stored answers. Every agent metric here is a proxy until then.
- More examples per category (10+), so a category result has an interval worth printing.
- Run the agent suite three times and report agreement per question.
- Store retrieval scores and full tool outputs in `agent_steps`, so traces can explain ranking.
- Fix the three ontology gaps the relationship gold found (section 3 of the report).
