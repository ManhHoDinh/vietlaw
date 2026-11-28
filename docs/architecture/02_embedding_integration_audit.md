# Embedding Integration Audit

Date: 2026-11-28. Read-only inspection of `D:\Meddies\meddies-embedding` (protected) and `src/vietlaw/retrieval/embedding.py` (the adapter). Nothing was modified in either.

## 1. Protected subsystem: current state

| Item | Finding |
| --- | --- |
| Repository | Separate git repo, **proprietary**, private dependency `meddies-llm-runtime`. HEAD is now `f9fd5e4` (2026-11-28 16:22, "complete the factory setup…"). The audit earlier today saw `1ddb4af`, so the project is moving |
| Uncommitted work | 6 modified files (`commands/training.py`, `train/hard_negative_finetune.py`, `train/mining.py`, 3 tests), plus untracked `.omc/` and `npm-cache/`. This is someone's in-progress work: **do not touch** |
| Base model | `google/embeddinggemma-2`, 768-d, cosine, normalisation built in |
| Prompts | The checkpoint's `config_sentence_transformers.json` defines `query` = `"task: search result \| query: "` and `document` = `"title: none \| text: "`, plus MTEB task prompts. `default_prompt_name` is null, so **a caller that omits `prompt_name` gets no prompt**, a silent mismatch with training |
| Checkpoints on disk | Only `artifacts/hosted/kaggle/embeddinggemma-smoke/.../checkpoint-50` (a 50-step smoke run) |
| Data factory | New since the last audit: `artifacts/factory/` (pilot_v1/v2, run_e2e, quality_v3, ablations). Synthetic query generation, teacher scoring, hard-negative mining, held-out pools |
| Ablation results | `artifacts/factory/ablation_gemma/analysis.json`: on 172 held-out queries the **base model already scores nDCG@10 0.969** (recall@1 0.898). The best fine-tuned arm (naive, 1 epoch) reaches 0.974, and verified-vs-naive differs by −0.0008 (95% CI [−0.003, 0.001]). For `multilingual-e5` the gain is large (0.765 → 0.895), but that model is not ours |

### What this means for VietLaw

- **There is still no fine-tuned EmbeddingGemma checkpoint whose gain over the base model is outside the noise**, on the factory's own held-out set. That set is near ceiling for the base model, so it cannot show gains on hard legal queries either way.
- Keep D-003: the public base model stays the default, the fine-tuned model is a local plug-in, and **no fine-tuning claim is made** in VietLaw docs until our own legal benchmark (v2-M1) shows one.
- The factory's evaluation contract (held-out pools, contamination masks, paired CIs) is good practice. Our evaluation plan copies the *practice* (paired bootstrap CIs, frozen test split), not the code or data.

## 2. The adapter: `src/vietlaw/retrieval/embedding.py`

| Contract item | How it is preserved | Status |
| --- | --- | --- |
| No import of `meddies_embedding` | Loads via `sentence_transformers.SentenceTransformer` by hub id or local path | ✅ |
| Read-only | Never writes to the model directory; no training code in VietLaw | ✅ |
| Query and document prompts | `encode(texts, prompt_name=...)` always passes a name. `_load()` **fails fast** if the model lacks the configured prompt names | ✅ |
| Normalisation | `normalize_embeddings=True` on every call (the model's own `Normalize` module makes this a no-op, but it guards models without one) | ✅ |
| Max length, dtype, device | From settings (`VIETLAW_EMBEDDING_*`) | ✅ |
| Model identity | `model_version` = id + hash of `config_sentence_transformers.json`, `modules.json`, `config.json` + weights size | ◐ see §3 |
| No mixing of vectors across models | `embedding_cache` keyed by `(content_hash, model_version, prompt_name)`; `index_versions.embedding_model_version` | ✅ |
| Incremental: re-embed only changed text | `encode_with_cache` encodes only missing hashes | ✅ |
| Test double | `HashingEmbedder` (deterministic, not semantic) | ✅ |
| sentence-transformers 6 | Uncommitted shim for the `get_embedding_dimension` rename | ◐ pending commit |

## 3. Findings and recommendations

| # | Finding | Risk | Recommendation (needs approval where marked) |
| --- | --- | --- | --- |
| E1 | `model_version` hashes the weights' **size**, not their content. Two checkpoints of the same architecture (e.g. `checkpoint-50` and `checkpoint-100`) have equal size and usually equal configs, so they **would share a version string and reuse each other's cached vectors** | Medium once real fine-tuned checkpoints arrive; none today | Hash the first and last 1 MB of `model.safetensors` plus its size, or read the safetensors header (it is cheap and changes with the tensors' metadata only). A full-file SHA-256 (~1.2 GB) is also acceptable once per load. **Approval needed:** it changes the version string, so the existing cache is re-keyed (one re-encode of 992 chunks, ~20 min on CPU) |
| E2 | Sub-module weights (`2_Dense/`, `3_Dense/`) are not part of the identity | Low (same as E1) | Include them in the same hash |
| E3 | Chunk text sent to the model is `embedding_text` = breadcrumb header + exact text. The document prompt is `title: none \| text: `, but our breadcrumb contains a title | Unmeasured | EmbeddingGemma's documented document format is `title: {title} \| text: {text}`. Try `title: <document title>` in an **ablation only**; never change the default prompt without evidence. The trained Meddies prompt stays as-is |
| E4 | Queries: rewritten queries (if added later) must still go through `prompt_name="query"` | Low | Keep one entry point (`Retriever` → `Embedder.encode`) and test it |
| E5 | Max sequence length vs. long articles | Known | Chunking already splits long Điều by Khoản |

## 4. Stable adapter contract for v2 (no code change proposed in M0)

v2 features that touch embeddings:

- **Term and concept embeddings** (search_legal_terms). The term label + definition is encoded with `prompt_name="document"`, and the query with `"query"`. Same model, same cache, separate Qdrant collection or a `kind` payload field.
- **Graph expansion and reranking** do not need new embeddings.
- **Fine-tuned model ablation.** `VIETLAW_EMBEDDING_BACKEND=local` + path builds a separate index version; the alias is never switched without the gates.

None of these needs a change to the protected repository, its prompts, its training data or its evaluation pipeline.
