# Risks, Assumptions and Decisions (v2 M0)

## 1. Decisions (approved as recommended on 2026-11-28, except L1 and G1, which stay open)

| ID | Decision | Options | Recommendation |
| --- | --- | --- | --- |
| D1 | Treat this M0 as a re-plan on top of the built system, not a restart | (a) build v2 on the existing code; (b) start again | **(a).** Everything in the brief's "do not implement yet" list already exists and is tested; restarting would throw away tested temporal logic |
| D2 | Corpus scope for v2-M1 | labour + social insurance + enterprise; or one area deeper | **Labour + social insurance** (connected: codes, decrees, amending laws, existing seed). Add enterprise only if time allows |
| D3 | Milestone naming | v2-M1…M8, or reuse M1…M8 | **v2-M***: the old M1–M8 are recorded as done in commit messages and docs |
| O-1…O-6 | Ontology decisions | see [../research/ONTOLOGY_DESIGN.md](../research/ONTOLOGY_DESIGN.md) §10 | as recommended there |
| E1 | Strengthen the embedding model-version hash (re-keys the cache, one re-encode) | now / when a real checkpoint arrives | **When a real fine-tuned checkpoint is first plugged in.** No risk with the public model alone |
| L1 | Project licence | README declares MIT; `pyproject.toml` lacks the field | Add `license = "MIT"` to `pyproject.toml` (correction: the M0 review missed the README line) |
| G1 | Git remote | create / not yet | Create it: no remote means no CI and no backup |

## 2. Risks

| Risk | Likelihood | Impact | Mitigation |
| --- | --- | --- | --- |
| Benchmark written after seeing system output (leakage) | Medium | Results not credible | Write and commit gold sets before runs; freeze test; record which split informed which fix |
| Benchmark still too small for significance | Medium | Ablations inconclusive | Paired bootstrap; report "no measurable difference" honestly; grow dev first |
| Gold labels wrong (no lawyer involved) | Medium | Wrong conclusions | Every label points to official text; record who checked it; a sample re-checked by a second reader where possible |
| Parsing gaps on older or scanned documents | High | Missing provisions, wrong lineage | `needs_review` + issues; Validate V-P1/V-L1; choose a corpus with DOCX/HTML originals first |
| vbpl.vn access policy or structure blocks automation | Medium | v2-M4 slips | Check terms and robots first; fixtures-based tests; manual upload path exists |
| Citation anaphora rules over-resolve | Medium | Wrong REFERENCES edges, bad graph expansion | Status tiers: only `validated` edges expand; per-method accuracy reported |
| Graph expansion adds noise, raises cost | Medium | Lower precision, more tokens | Hard budget, tagged reasons, measured as A4; off by default unless it wins |
| Tool count growth hurts agent tool choice | Medium | More budget exhaustion | Hide ablation tools; measure tool efficiency; drop tools that are not used |
| Schema changes break existing readers | Low | Regressions | Additive migrations; `citations` view; JSON evidence kept until backfill is verified |
| Concurrent uncommitted work (DOCX numbering, torch index) conflicts with v2 changes | Medium | Merge pain | Land or shelve it before v2-M1 starts |
| Protected repo moving (new HEAD, uncommitted work) | Low for VietLaw | — | Read-only; adapter by contract; no imports |
| CPU embedding time grows with corpus (992 chunks ≈ 20 min) | High at 300 documents | Slow iteration | Embedding cache; batch overnight builds; optional GPU / Kaggle for one-off builds (no change to the model contract) |
| LLM proxy limits ($10/day) | Medium | Fewer agent runs | 3× runs only on test; scripted models for deterministic tests |

## 3. Assumptions

- Official sources (the gazette, vbpl.vn) are allowed to be fetched politely for this purpose. To be confirmed per source.
- Vietnamese statutory texts are not protected by copyright (Law on IP Art. 15). Editorial content of commercial sites is out of scope.
- The public `google/embeddinggemma-2` stays the default model (D-003). No fine-tuning gain is claimed.
- A single maintainer reviews each milestone. Human approval of releases stays manual.
- The corpus stays in the hundreds of documents during v2. The storage choice is revisited if it grows by orders of magnitude.

## 4. Unresolved questions

1. Should Q&A-style data (answers that cite laws) ever enter the system, e.g. from official government Q&A portals? It would enable the VLO paper's "answers citing repealed law" analysis, but it needs a source with clear terms.
2. Are official English translations in scope (`LegalDocument` of kind translation)?
3. How deep should local (provincial) documents go? Issuer-qualified identity is designed in either way.
4. Who, if anyone, can do a legal-accuracy read of agent answers?
