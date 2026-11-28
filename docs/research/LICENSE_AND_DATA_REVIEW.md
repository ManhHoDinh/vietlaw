# Licence and Data Review

Date: 2026-11-28. This is an engineering review of reuse constraints, **not legal advice**. Items marked "check" need confirming before public release.

## 1. Research sources

| Source | Code | Docs / ontology / data | What we take | Obligations |
| --- | --- | --- | --- | --- |
| NVIDIA Auto-Ontology | Apache-2.0 | no datasets or weights; default model endpoints under NVIDIA terms | Ideas only | None for ideas. If code were copied: keep notices, mark changes, add NOTICE |
| VLOnto | Apache-2.0 | Ontology and docs CC BY 4.0; records derived from Q&A, terms and news "remain subject to the terms of thuvienphapluat.vn" | Ideas only; possibly ELI mapping choices (facts, not expression) | If we ever reuse `vlonto.ttl` text or docs: CC BY attribution |
| VLO paper (arXiv 2611.11426) | No code licence or repository URL given | Paper CC BY 4.0 | Ideas, cited figures | Cite the paper when quoting its numbers (our review does) |

**No code from any of the three was copied into VietLaw.**

## 2. Legal texts

- **Statutory texts are not protected by copyright in Vietnam.** Law on Intellectual Property, Article 15 lists, among works not protected: "văn bản quy phạm pháp luật, văn bản hành chính, văn bản khác thuộc lĩnh vực tư pháp và bản dịch chính thức của văn bản đó". Our corpus (laws, decrees and circulars from the official gazette) falls under this.
- **Compilations and editorial work can still be protected, or restricted by terms of use**, even when the underlying text is free. This includes:
  - unofficial consolidations;
  - status labels ("Còn hiệu lực" / "Hết hiệu lực");
  - summaries, Q&A answers, term glossaries, English translations that are not official;
  - the database as a whole.
- **Site terms are separate from copyright.** A site's terms of use and robots.txt govern *access* (scraping), whatever the copyright status of the text.

| Source | Status for VietLaw |
| --- | --- |
| congbao.chinhphu.vn (official gazette) | **In use.** Official publication. Polite fetcher with allowlist, robots.txt respected (`sources/http.py`). Keep that |
| vbpl.vn (national legal database, Ministry of Justice) | **Planned (v2-M4).** Official. Check its terms and robots.txt before the adapter is written, and record the result in the adapter's docstring and `docs/INGESTION.md` |
| thuvienphapluat.vn (commercial) | **Do not use as a source.** Article bodies and editorial content are © the site; the Hugging Face dataset cards say "no open grant" for bodies (VLOnto `NOTICE.md`) |
| `tmquan/thuvienphapluat-vn-*` (HF) | Tagged `cc-by-4.0` on the hub, but the card restricts that to metadata; bodies © thuvienphapluat.vn. **Do not ingest bodies.** Metadata could be used for evaluation cross-checks only after confirming the card's exact wording |

## 3. Evaluation datasets (if we use public benchmarks)

| Dataset | Hub licence tag | Caveat |
| --- | --- | --- |
| `GreenNode/TVPL-Retrieval-VN` | CC BY-SA 4.0 | Built from thuvienphapluat.vn content. The tag does not settle upstream rights. Usable for **private** evaluation; do not redistribute derived copies. ShareAlike applies to adaptations |
| `GreenNode/zalo-ai-legal-text-retrieval-vn` | MIT | Zalo AI Challenge data; check the original challenge terms before publishing results that include its text |

Recommendation: our own benchmark (v2-M1) uses **official texts only**, with questions written by us. Public datasets are an optional, clearly labelled extra.

## 4. Models

| Model | Licence | Note |
| --- | --- | --- |
| `google/embeddinggemma-2` (default) | Apache-2.0 per hub tag (checked 2026-11-28 via the HF API) | Fine for a public repo. Weights are not committed; they are downloaded at runtime |
| Meddies fine-tuned checkpoint | Proprietary (Meddies) | **Never committed or published.** Local plug-in only (D-003). Benchmark results obtained with it must state that the model is not public |
| LLM (Claude via API, or the Kaggle Model Proxy for development) | Provider terms | No training on outputs is implied. Questions and legal text are sent to the provider; content is excluded from OTel spans by default (D-013) |
| Possible reranker (e.g. a multilingual cross-encoder) | check per model | Prefer Apache-2.0 / MIT; record in DECISIONS when chosen |

## 5. What VietLaw may publish

- Code: our own, MIT (declared in the README; `pyproject.toml` should carry the same `license` field).
- Legal texts from the official gazette: yes; they are not protected. Keep the source URL and hash on every document.
- The derived graph (relationships, citations, terms extracted by us from official texts): yes. If exported as RDF, consider CC BY 4.0 for the export.
- Evaluation sets: our own questions + official text IDs, yes. Nothing derived from thuvienphapluat.vn content.
- Eval results that used the proprietary Meddies checkpoint: numbers may be published if the Meddies owner agrees. The checkpoint itself may not be published.
