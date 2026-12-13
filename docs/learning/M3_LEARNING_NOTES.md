# M3 Learning Notes: grounding, citation resolution, validation

Read alongside [../architecture/10_grounding.md](../architecture/10_grounding.md) and `src/vietlaw/grounding/`. The examples are real citations from the stored corpus (labour and social insurance laws) unless marked synthetic.

Try it:

```bash
uv run vietlaw ground some_law.pdf --url https://…        # dry run: every stage, nothing stored
uv run vietlaw citations resolve                          # parse + resolve + store for every version
uv run vietlaw citations metrics                          # coverage, and accuracy on eval/citations/gold.jsonl
uv run vietlaw review list                                # what a person needs to decide
uv run vietlaw validate                                   # all rules, by layer
```

## Part 1: concepts

### Data grounding

Grounding ties raw data to **canonical entities that already have meaning in your model**. "Luật số 3/2015/QH13" in a PDF becomes `work:3-2015-qh13`. "khoản 2 Điều này" in clause 1 of Article 16 becomes `ver:10-2012-qh13:2013-05-01#dieu-16/khoan-2`.

Until text is grounded, a system can only match strings. After grounding it can ask the ontology questions such as "was this in force on that date?" or "what cites this?".

### Entity resolution

Deciding whether two records denote the same real-world thing, and which existing entity a new mention denotes. The strategies used here, in order of trust:

1. **Exact canonical key**: the identity key of a number (`vn:45-2019-qh14`). Deterministic, cheap, auditable.
2. **Structural context**: "Điều này" denotes the citing article; "Luật này" the citing law.
3. **Normalised title**: accent-free, lower-case comparison. Weaker, because titles repeat: both Labour Codes are titled "Bộ luật Lao động".
4. **Disambiguation by time**: among same-titled works, the one in force on the date.
5. **Context inference**: the law named in the enclosing sentence.
6. **Human decision**: the review queue.

Each step down is less certain. The resolver records which step was used (`method`) and lowers confidence accordingly. It stops at "ambiguous" rather than guessing.

### Citation parsing

Turning a phrase into structure: instrument (type, number, name, date), article, clause, point, plus lists and chains. Vietnamese citations are written smallest unit first ("điểm a khoản 2 Điều 15 của Luật X"). Lists bind modifiers to their first item; a chain shares its final qualifier.

The parser was built from a survey of the real corpus (the counts are in the architecture doc), not from the brief's examples alone. Running it on real text found three rules the examples did not show.

### Canonicalization

One spelling per thing:
- `num:105/2020/NĐ-CP|dieu-10` for every way of writing that citation;
- `dieu-23/khoan-1/diem-đ` as the path;
- `normalize_title("Bộ luật  Lao động") == "bo luat lao dong"`.

Canonical forms make comparison, deduplication and grouping possible: the review queue groups the 236 "title:bo luat lao dong" mentions so that one decision covers them all. The raw string is still kept beside the canonical form.

### Provenance

For every resolution you can say:
- where the source bytes came from and when (observation, URL, hash);
- which parser and resolver versions produced it;
- how it was resolved (method and reasons), and how confident that method is;
- what text it rests on (evidence);
- whether a person checked it (reviewer, note, audit log).

Without that, a wrong answer cannot be traced back to its cause, and a right one cannot be defended.

### Validation pipelines

Checks arranged in **layers**, cheapest and most certain first:

1. structural: is the record well formed?
2. referential: do its IDs point at things that exist?
3. temporal: are its dates consistent?
4. citation: does each citation point at exactly what it names?
5. semantic: does it make sense? Only here might an LLM help.

A later layer never overrides an earlier one. If a provision does not exist (structural/referential), no model judgement can make the citation right.

### Confidence and uncertainty

Confidence here is a **score for how the answer was reached**, not a calibrated probability. A relative reference scores 1.0, a title picked by date 0.75, a context inference 0.6.

Uncertainty is represented explicitly, not just as a low number:
- `partially_resolved`, `ambiguous` and `unresolved` are outcomes, not failures;
- candidates carry reasons;
- nothing below the auto-validate threshold is certified.

### Deterministic checks vs. LLM judgement

| | Deterministic | LLM |
| --- | --- | --- |
| Good for | Existence, structure, dates, exact matches, invariants | Fuzzy questions: "is this the provision the sentence relies on?" |
| Repeatable | Yes | No: answers vary |
| Auditable | The rule is the explanation | A rationale, which may itself be wrong |
| Cost | Microseconds | A model call |
| In M3 | Decides outcomes, certification, blocking rules | Advises reviewers on uncertain candidates (`semantic.py`); never changes a decision |

## Part 2: mentoring questions

### 1. Why is parsing not resolving?

Parsing answers "**what does this phrase say?**": "khoản 9 Điều 2 của Luật số 3/2015/QH13" says *clause 9 of article 2 of law 3/2015*. Resolving answers "**what does it refer to, on this date?**". That needs the corpus and time:

- Is law 3/2015 stored?
- Which version was in force?
- Does that version have a clause 9 in Article 2?

The synthetic test decree parses perfectly and resolves to `partially_resolved`: the law and article exist, the clause does not.

The same parsed phrase can resolve differently on two dates. "khoản 1 Điều 2 của Luật số 3/2015/QH13" resolves to the original text in 2020 and to the amended text in 2028 (`test_historical_amended_and_repealed_citations`). And the same words can refer to different laws: "Điều 169 của Bộ luật Lao động" is the 2012 code in 2015 and the 2019 code in 2022.

### 2. Why is grounding not simply string matching?

Strings are ambiguous, unstable and context-dependent:

- **Same string, different things.** "Bộ luật Lao động" is two works. "Điều 1" is a different provision in every version. "01/2024/QĐ-UBND" exists in every province.
- **Different strings, same thing.** "Luật này", "Luật Bảo hiểm xã hội", "Luật số 41/2024/QH15".
- **Meaning depends on position.**
  - "khoản này" depends on where it is written.
  - "Luật này" inside quoted amending text means another law.
  - A bare "khoản 5 Điều 107" in Decree 145 means the Labour Code because of the sentence above it.
- **Meaning depends on time.** A citation means the law as it applies on the relevant date.

Grounding uses the ontology (identity keys, versions, intervals, hierarchy) to decide, and records how sure it is.

### 3. Canonical IDs

There is one stable identifier per entity, built by one function (`ingest/ids.py`), readable, and never derived from content. In M3 the IDs are what make resolution checkable:

- A resolution points at `ver:45-2019-qh14:2021-01-01#dieu-169/khoan-2`, not at "Điều 169", so V-C2 can verify it is exactly what the mention named.
- V-C3 can verify the evidence is that provision's text.
- V-C4 can verify that version was in force on the citing date.

Canonical *keys* (`num:…|path`) do the same for mentions: they make lists, duplicates and review groups manageable.

### 4. Entity resolution strategies

See Part 1. In practice:
- **blocking**: narrow the candidates by a cheap key (number, normalised title);
- **matching**: an exact key match beats a fuzzy one;
- **disambiguation** by context and time;
- **abstention** when the evidence runs out;
- **human review** for what remains.

Rank the strategies by trust, record which one fired, and never let a weak strategy silently override a strong one. That is why a bare reference that fits both the citing decree and the law it details becomes `ambiguous` instead of being given to either.

### 5. Confidence vs. correctness

They are different things, and you have to **measure** how they relate.

| Confidence bucket (gold set) | n | accuracy |
| --- | ---: | ---: |
| ≥ 0.9 | 14 | 100% |
| ≥ 0.75 | 3 | 100% |
| ≥ 0.5 | 4 | 100% |
| < 0.5 (mostly unresolved: no candidate) | 6 | 83% |

On this small set high confidence was always right. That is evidence the score is meaningful, not proof.

Two traps:
- **A confident wrong answer.** The method can be deterministic and the data wrong, e.g. a mis-parsed provision.
- **A correct answer from a weak method.** Decree 145's bare references are right, but inferred from context, so they stay candidates until reviewed.

Certification therefore depends on the *method* and the score together, and correctness is checked against a gold set labelled independently of the resolver.

### 6. Provenance

Provenance belongs in the data model (M2); M3 fills it for every resolution:
- source observation;
- parser and resolver versions;
- method, reasons, confidence;
- evidence;
- review fields and audit log.

It lets you:
- reproduce a resolution;
- explain it ("version: … in force on 2021-02-01; provision: dieu-130/khoan-2 exists");
- re-run it when the parser improves without losing human decisions (reviewed mentions are skipped);
- find everything a bad parser version touched (`parser_version`).

### 7. Why should validation be layered?

1. **Cheap and certain first.** Structural and referential checks are fast and exact. Running a model on a citation to a provision that does not exist wastes money and can produce a confident wrong verdict.
2. **Clear blame.** A failure is reported at the layer that caused it: a missing field is a parse problem, a dangling ID is a resolution problem, a remapped citation is a correctness bug.
3. **No override.** A later, softer layer cannot certify what an earlier, harder one rejected. The LLM layer is advisory by construction.
4. **Before and after storage.** The same layers run on the pipeline state (before Store) and over stored data (`vietlaw validate`), so a bug in one path is caught by the other.

### 8. How do you handle uncertainty safely?

- **Name it.** Use the outcome statuses, not one "failed" bucket.
- **Keep the candidates and the reasons**, so a reviewer starts from the evidence.
- **Never select what was not named.** A partial resolution offers the nearest provision but does not select it (V-C2).
- **Never certify a weak method automatically.** Only deterministic methods with confidence ≥ 0.9 are certified (V-C5 enforces it).
- **Never merge uncertain identities.** A local number without an issuer is stored without a work.
- **Keep human decisions.** Re-resolution skips reviewed mentions; the audit log records who decided what and why.
- **Measure.** Coverage and gold-set accuracy are reported separately, with the gold set's limits stated.

## Where each concept lives

| Concept | Code / test |
| --- | --- |
| Pipeline stages, dry run, decisions | `grounding/pipeline.py`; `test_dry_run_runs_every_stage_and_writes_nothing`, `test_uncertain_identity_is_never_merged` |
| Parsing | `grounding/citation_parser.py`; `tests/unit/test_citation_parser.py` |
| Resolution workflow, statuses, confidence | `grounding/citation_resolver.py`; `test_resolution_outcomes`, `test_confidence_and_certification` |
| Temporal resolution | `test_historical_amended_and_repealed_citations`, `test_shared_titles_resolve_by_date_or_stay_ambiguous` |
| No silent remapping | `test_missing_clause_is_never_silently_mapped`; rule V-C2 |
| Layered validation | `grounding/layers.py`, `ontology/validation.py`; `test_citation_rules_pass_on_the_corpus_and_catch_tampering` |
| LLM advisory | `grounding/semantic.py`; `test_semantic_advice_never_changes_a_decision` |
| Review and audit | `grounding/review.py`; `test_review_approve_reject_correct_with_audit` |
| Metrics | `grounding/metrics.py`, `eval/citations/gold.jsonl` |
