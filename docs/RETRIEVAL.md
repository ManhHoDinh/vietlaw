# Retrieval (M3)

How VietLaw finds the provisions that answer a question, as of the right date. Code: `src/vietlaw/retrieval/`, `src/vietlaw/legal/`.

## Pipeline

```
query ──┬─► citation resolver ──► exact provision (pinned at rank 1 when resolved)
        ├─► lexical: Postgres FTS candidates (OR of terms) ──► BM25 re-score ──┐
        └─► vector: EmbeddingGemma 2 query embedding ──► Qdrant ───────────────┴─► RRF (k=60) ──► top-k
              both filtered by the as-of date and optional document type / work
```

- **Default date:** with no date given, search answers "what applies today". A version is in force on day *d* when `valid_from ≤ d < valid_to` (`legal/temporal.py`). A law that is promulgated but not yet effective is excluded. `include_history` turns the filter off.
- **Chunking** (`chunk-v1`): one chunk per Điều. Long articles are split at Khoản, then Điểm, then sentence windows (≤ 380 syllables). Each chunk starts with its article label. The embedded text adds a breadcrumb (document, chapter, section), and the chunk records which provision paths it covers.
- **Lexical:** a generated `tsvector` holds both the accented text and an accent-free copy (`'simple'` config, GIN index). Postgres returns candidates, which are then re-scored with BM25 using that index version's document frequencies. `ts_rank` has no IDF, so on Vietnamese text common syllables would otherwise dominate. Accented query terms count fully; their accent-free forms count 0.3, or fully when the user typed without accents.
- **Vector:** `google/embeddinggemma-2`, with its own `query` / `document` prompts, normalized, 768 dimensions, cosine distance. Any Sentence Transformers checkpoint can replace it (`VIETLAW_EMBEDDING_BACKEND=local`).
- **Citations:** "điểm a khoản 1 Điều 113 BLLĐ" resolves by document number, short number ("Nghị định 145"), or title, with abbreviations and accent-free input accepted. A year or the as-of date picks between same-titled works. If nothing decides, every candidate is returned (`legal/citations.py`).
- **Degradation:** without the `embed` extra, the model, or Qdrant, search runs lexical-only and reports this in `degraded`.

## Index versions

Each build is a new Qdrant collection plus a chunk membership table in Postgres, so lexical and vector search always read the same index. Release swaps the alias `vietlaw_chunks_prod` in one request; rollback is releasing an earlier build. Embeddings are cached by `(text hash, model version, prompt)`.

| Build | Chunks | Encoded | Reused | Time (CPU) |
| --- | ---: | ---: | ---: | ---: |
| First build | 992 | 992 | 0 | 1,087 s |
| Rebuild, no text changed | 992 | 0 | 992 | 23 s |

## Baseline metrics

See [eval/M3_retrieval_baseline.md](eval/M3_retrieval_baseline.md).

## Commands

```bash
uv sync --extra embed                 # model runtime (torch CPU, sentence-transformers)
uv run vietlaw index build            # staged build
uv run vietlaw index release <id>     # alias swap (production)
uv run vietlaw search "Thời gian thử việc tối đa?" --as-of 2019-06-01
uv run vietlaw eval retrieval --min-hit-at-5 0.85
```

HTTP: `POST /search` (`query`, `as_of`, `include_history`, `mode`, `top_k`, filters) and `GET /citations/resolve?text=…&as_of=…`.

## Known limits

- **Accent-free queries are weak** in both lexical and vector modes. See the baseline report.
- **CPU indexing is about 1 s per chunk.** Only new or changed text is ever re-encoded.
- **The Docker API image ships without the embedding runtime**, so it serves lexical-only search until an embedding service exists.
- **No reranker yet.** Fusion is plain RRF. Weighted fusion and reranking are M7 ablations, measured against this baseline.
