# M0 — Repository Audit

> Historical: written when `D:\Rag` was empty. The current audit is [REPOSITORY_AUDIT.md](REPOSITORY_AUDIT.md).

Date: 2026-11-22
Scope: read-only inspection. Nothing in the existing embedding repository was modified.

## 1. Workspace state

| Location | State |
| --- | --- |
| `D:\Rag` (VietLaw Agent target) | Empty; no git repository, no code. Greenfield. |
| `D:\Meddies\meddies-embedding` | Existing embedding fine-tuning project. Git repo, `origin` = `meddies-ai/meddies-embedding`. |

Host toolchain: Python 3.13.1 / 3.14.2, `uv` 0.9.26, Docker 27.3.1 + Compose v2.30.3, Node 24.13.0, git 2.35.1. No NVIDIA GPU detected (`nvidia-smi` absent), so local embedding inference runs on CPU.

## 2. Existing embedding project (`meddies-embedding`)

### 2.1 Identity and licensing

- Package `meddies-embedding` 0.1.0, author "Meddies AI", **license: Proprietary**.
- Depends on a private git dependency `meddies-llm-runtime` (pinned SHA).
- Python `>=3.12,<3.14`. Tooling: `uv`, `ruff`, `ty`, `pytest`, `typos`.
- Working tree has uncommitted changes by someone else in `commands/training.py`, `train/hard_negative_finetune.py`, `train/mining.py` and three test files. **VietLaw must not touch this repo.**

### 2.2 Layout

```
src/meddies_embedding/
  artifacts/   identity (stable_id, stable_fingerprint, normalize_text), ledger, lineage, records
  commands/    Typer CLI (ingestion, generation, training, evaluation, publishing, quality)
  corpus/      chunking, chunk filters, data quality, sampling
  evaluate/    BEIR-format I/O, lexical (BM25-lite), dense, metrics (Recall/MRR/nDCG)
  generate/    MiMo-based query generation, legal template pairs, cross-lingual pipeline
  ingest/      legal.py (HoangHa/vietnamese-legal-documents), external sources, meddies_qa
  publish/     HF hub release, seed corpora
  runtime/     settings, Modal, optional-dependency guards
  train/       dense, hard-negative fine-tune, mining, mix
configs/stage1_lite_mix.json
ops/         Modal / launchd / recovery scripts
tests/       mirrors src/
```

### 2.3 Model and checkpoints

| Item | Finding |
| --- | --- |
| Current base model | `google/embeddinggemma-2` (latest commit `33755f4` switched to it); earlier `google/embeddinggemma-300m`, and TRAINING.md still describes `Alibaba-NLP/gte-multilingual-base` as the original plan. |
| Local checkpoint | `artifacts/hosted/kaggle/embeddinggemma-smoke/output/embeddinggemma-smoke/checkpoint-50` (2.3 GB). **A 50-step smoke run on 5,000 pairs**, not a production model. The top-level output dir holds only the head modules (Pooling/Dense/Normalize), no transformer weights; the complete model is `checkpoint-50`. |
| Architecture | `gemma3_text`, 24 layers, hidden 768 → Pooling → Dense 768→3072 → Dense 3072→768 → Normalize. Output dim **768**, cosine similarity. |
| Prompts (must be preserved) | query: `"task: search result \| query: "`; document: `"title: none \| text: "` (`prompt_name="query"` / `"document"`). |
| Normalization | Built into the model (`4_Normalize`); callers also pass `normalize_embeddings=True` in `evaluate/dense.py`. |
| Runtime versions in checkpoint | sentence-transformers 6.0.0, transformers 5.15.1, torch 2.11. |
| HF cache present | `google/embeddinggemma-2`, `BAAI/bge-m3`. |

No benchmark results are recorded locally: `BENCHMARK.md` is a plan ("no full benchmark run has been launched"). The smoke checkpoint has no reported eval metrics.

### 2.4 Datasets and evaluation

- Legal source used for training: `HoangHa/vietnamese-legal-documents` (gated). `ingest/legal.py` converts rows to `RawCorpusRecord`, strips HTML, keeps metadata (number, title, type, authority, status where present). It chunks by size, **not** by Điều/Khoản/Điểm structure.
- Public legal benchmarks named in BENCHMARK.md: `GreenNode/TVPL-Retrieval-VN`, `GreenNode/zalo-ai-legal-text-retrieval-vn`, ALQAC.
- Eval code: BEIR-style corpus/queries/qrels, Recall@K, MRR@K, nDCG@K (`evaluate/metrics.py`).

### 2.5 What VietLaw can reuse, and how

| Reuse | Approach |
| --- | --- |
| Model inference | Load the checkpoint path (or HF id) with `sentence-transformers`, using the **same** `prompt_name="query"` / `"document"` and normalization. No import of `meddies_embedding` at runtime: avoids the private `meddies-llm-runtime` dependency and the proprietary package. |
| Model version id | Derive from checkpoint path + `config_sentence_transformers.json` hash + base model id. |
| Metrics | Re-implement Recall/MRR/nDCG in VietLaw (small, standard) rather than importing proprietary code; cross-check numbers against `meddies_embedding.evaluate.metrics` once. |
| Legal dataset | Use `HoangHa/vietnamese-legal-documents` only if the user has access and its terms allow redistribution of derived indexes; otherwise use official sources (vbpl.vn, congbao.chinhphu.vn) with manual seeding. |

## 3. Risks and open questions

1. **Public portfolio vs proprietary model.** The PRD targets a public GitHub repo; the embedding project and its weights are Meddies-proprietary. VietLaw should ship with a public default model (`google/embeddinggemma-2` or `BAAI/bge-m3`) and load the Meddies checkpoint only via a local path in `.env`, never vendored.
2. **No production fine-tuned checkpoint exists locally.** Only a 50-step smoke run. Claims about "fine-tuned model gains" need a real checkpoint plus the ablation (base vs fine-tuned) in M7.
3. **Python version.** Checkpoint stack needs sentence-transformers 6 / transformers 5 (Python ≤3.13 in the source repo). VietLaw will pin Python 3.12 or 3.13 via `uv`.
4. **CPU-only inference.** A 300M-class Gemma encoder on CPU is fine for an MVP corpus (thousands of provisions) but bulk indexing of a large corpus would be slow; incremental indexing (FR-20) matters more here.
5. **Legal data access.** Official portals have no stable public API; source monitoring will need per-source adapters and polite rate limits. Crawling policy must be confirmed per source.
6. **LLM provider** for PydanticAI is unspecified.
