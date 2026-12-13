# Retrieval

How VietLaw finds the provisions that answer a question, as of the right date. Code: `src/vietlaw/retrieval/`, `src/vietlaw/legal/`.

Two entry points exist:

- **`Retriever.search`** (`retrieval/search.py`, `POST /search`, `vietlaw search`): the M3 hybrid search described in the second half of this page. The research agent still uses it; it is unchanged.
- **`RetrievalPipeline.retrieve`** (`retrieval/pipeline.py`, `POST /retrieve`, `vietlaw retrieve`): the M4 ontology-grounded pipeline, below. It reuses the M3 lexical and dense retrievers and adds the stages around them. Measured in [eval/M4_retrieval_ablation.md](eval/M4_retrieval_ablation.md).

## M4 pipeline

```
query
 → analysis         dates in the text, intent (applicable / change / original), numbers, cues        query.py
 → temporal scope   which date(s) decide applicability: fact_date > as_of > date in text > today
 → entities         works (number, short number, title+year, title+"cũ/mới", title+date), implementing
                    decrees, authorities, defined terms                                               entities.py
 → citations        exact references pinned at the top; a bare "Điều N" lists every applicable candidate
 → retrieval runs   lexical (PG FTS + BM25) and dense (Qdrant) per date, plus scoped runs:
                    named works, a named old/future version, generic document types                  pipeline.py
 → fusion           RRF (default) or calibrated score fusion (min-max, z-score)                       fusion.py
 → temporal check   chunks whose provisions all start after the date are dropped (unless named)
 → graph expansion  ≤ 5 neighbours of the top 5 hits, one hop, reason-tagged                          graph.py
 → reranking        optional cross-encoder over the top 20                                            rerank.py
 → evidence         one item per article: identity, version, dates, status, passages, provenance     evidence.py
```

Every stage is a switch in `PipelineConfig`; `PRESETS` holds the ablation ladder R0–R5 and every run returns a `trace` (stage, enabled, duration, details; also OTel spans `retrieval.<stage>`).

| Preset | Adds |
| --- | --- |
| R0 | Dense only (EmbeddingGemma 2 through the adapter, query prompt), temporal filter on |
| R1 | + lexical BM25, fused with RRF (k = 60) |
| R2 | + query dates, entity resolution, citation pins, named-version widening |
| R3 | + ontology lists (scoped runs for named works / types), concept expansion, definitions |
| R4 | + bounded graph expansion |
| R5 | + cross-encoder reranking (`BAAI/bge-reranker-v2-m3`) |

### Rules worth knowing

- **The latest document is never assumed applicable.** Applicability is computed from version intervals on the scope date. A law the question names explicitly but that is not in force (replaced, or promulgated but not yet effective) is still searched, and every item from it is labelled `no_longer_in_force` / `not_yet_in_force` with what ended it or when it starts.
- **Change questions** ("thay đổi giữa năm 2020 và 2022", "so với hiện nay", "trước và sau ngày …") search once over every version applicable on any of the dates. One run per date would double-count law in force on both dates.
- **A year after a law title is not a date**: "Bộ luật Lao động năm 2012" names a law; "nghỉ lễ, tết năm 2020" is a moment; "Luật BHXH, vào năm 2020" is a moment.
- **Entity ambiguity is returned, not guessed.** A title shared by two works is decided by a year, a cue ("cũ", "mới", "hiện hành"), or the scope date, and the method and confidence are in the trace.
- **Definitions** come from "Giải thích từ ngữ" articles (or `legal_terms` when it has rows) and are used only when the term is the subject of the question ("X là gì", "thế nào là X").
- **Graph expansion is bounded**: top 5 seeds, ≤ 2 neighbours each, ≤ 5 in total, one hop, validated or structural edges only by default; neighbours rank below their seed (× 0.5), except the lineage counterpart in a change question (× 0.99).
- **The reranker never moves an exact citation** and never adds candidates.

### Evidence item

`legal_work_id`, `document_id`, `document_number`, `document_type`, `title`, `issuing_authority`, `version_id`, `version_valid_from/to`, `provision_id`, `path`, `label`, `article` / `clause` / `point`, `heading`, `effective_from/to`, `text` (exact), `passages` (the clauses most likely to hold the answer, with the reason: `cited`, `definition`, `best_match`), `retrieval` (methods, rank in each list, fused and rerank scores, reasons), `temporal` (status on the date, explanation, dates it applies on, late provisions, recorded replacements), `provenance` (source, URL, raw and content hashes, chunk ids, index version, embedding model, chunking version).

### Commands

```bash
uv run vietlaw retrieve "khoản 2 Điều 98 Bộ luật Lao động" --trace
uv run vietlaw retrieve "Bộ luật Lao động 2012 quy định tuổi nghỉ hưu thế nào?" --preset R4 --json
uv run vietlaw eval ablation --queries eval/retrieval_v2/dev.jsonl --configs R0,R1,R2,R3,R4,R5
```

HTTP: `POST /retrieve` with `query`, `as_of`, `fact_date`, `include_history`, `top_k`, `preset` (R0–R5), optional `rerank` / `graph` overrides, filters, `include_trace`.

## M3 search (`Retriever.search`)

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
- **The reranker is off by default.** `BAAI/bge-reranker-v2-m3` is available as preset R5; it showed no dev gain and takes about 30 s per query on CPU ([eval/M4_retrieval_ablation.md](eval/M4_retrieval_ablation.md)).
