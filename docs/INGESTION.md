# Legal data pipeline (M2)

How a document gets from an official source into the versioned legal store, and what the real source data taught us.

## Flow

```
source page ──► fetch (allowlisted, TLS-verified, rate-limited)
            ──► raw bytes stored content-addressed (data/raw/<sha256>)
            ──► text extraction + PDF repairs
            ──► structural parse (Chương / Mục / Điều / Khoản / Điểm)
            ──► metadata + relationship extraction (from the text)
            ──► dedupe by content hash ──► identity ──► work / version / provisions / citations / edges
            ──► close versions replaced by this document ──► audit log
```

Code: `src/vietlaw/sources/` (fetching), `src/vietlaw/ingest/` (everything after).

## Rules the pipeline enforces

| Rule | Where |
| --- | --- |
| The text beats the source page. Page metadata is stored as `extra.source_hints`; disagreements go to `extra.issues`. | `service._hint_conflicts` |
| An effective date is never inferred. No stated date means no version, and the document is flagged `needs_review`. "Có hiệu lực từ ngày ký" counts as stated. | `metadata._extract_effective`, `service._store_identified` |
| IDs are stable and text-independent: `work:45-2019-qh14`, `doc:congbao:45-2019-qh14`, `ver:45-2019-qh14:2021-01-01`, `…#dieu-113/khoan-1/diem-a`. | `ingest/ids.py` |
| Provision paths start at the article, not the chapter, so they align across versions. | `parser.py` |
| Re-ingesting identical text is a no-op. Different text under a known number is a `conflict`, left for the update workflow (M6), and never overwrites anything. | `service.ingest` |
| Only explicit whole-document repeals/replacements with confidence ≥ 0.9 change another work's validity. Each change is written to the audit log. Provision-level changes ("Bãi bỏ khoản 2 Điều 17 …") are recorded with a `scope` and applied later (M5). | `service._apply_closures` |
| Order independence: when the repealing document arrives first, the older work's version is created already closed. | `service._incoming_closure_date` |
| Source content is untrusted data: it is parsed, never executed or followed. | `extract.py`, `http.py` |

## What the official gazette data looks like

Findings from ingesting the seed corpus from congbao.chinhphu.vn (`data/seed/congbao_seed.json`):

- **Page metadata is wrong surprisingly often.**
  - Luật 41/2024/QH15 is listed as effective 29/06/2024; its Điều 140 says 01/07/2025.
  - The Bộ luật Lao động 2019 page is labelled "Nghị quyết".
  - The 2012 code is labelled "Luật".
- **PDF text layers split syllables:** "ng ười", "h ợp", "ti ền" (≈4,000 per long law). The repair merges `X Y` only when `Y` starts with an accented vowel, `XY` has a valid single-syllable shape, and either `X` is a bare consonant onset or `XY` appears intact elsewhere in the same document. Real pairs such as "cho ăn", "lợi ích" or "bản án" are left alone.
- **One 2012 PDF has no hyphen glyph at all:** "-" comes out as "ộ" ("Bộ Lao động ộ Thương binh", "05ộ8ộ2012"). This is repaired only when the text contains no real hyphen.
- **Split document numbers:** "122/2020/N Đ-CP" → "122/2020/NĐ-CP".
- **Long documents span several gazette issues** (Nghị định 145/2020/NĐ-CP is two PDFs). All parts are fetched and joined.
- **Body lines can look like structure.** For example "Chương III và Chương IV của Luật này." or a wrapped "…quy định tại\nĐiều 35.". Structural markers must move their numbering forward and must not continue as a lowercase sentence.
- **Repeal sentences name more than their subject.** The 2024 Social Insurance Law repeals 58/2014/QH13 "đã được sửa đổi, bổ sung … theo … Bộ luật số 45/2019/QH14". The amending laws listed there identify the text and are not repealed. They are stripped before targets are extracted (the Labour Code is *not* marked repealed).
- **TLS:** `g7.cdnchinhphu.vn` serves a chain that the bundled CA list can't complete. The fetcher verifies against the OS trust store (`truststore`). Verification is never disabled.

## Seed corpus result

| Document | Version | Provisions | Notes |
| --- | --- | ---: | --- |
| Bộ luật Lao động 10/2012/QH13 | 2013-05-01 → 2021-01-01 | 1,119 | Closed by 45/2019/QH14 |
| Bộ luật Lao động 45/2019/QH14 | 2021-01-01 → | 1,167 | Page says "Nghị quyết" |
| Luật Bảo hiểm xã hội 58/2014/QH13 | 2016-01-01 → 2025-07-01 | 751 | Partial effective date 2018-01-01 recorded |
| Luật Bảo hiểm xã hội 41/2024/QH15 | 2025-07-01 → | 1,068 | Page's effective date is wrong |
| Nghị định 145/2020/NĐ-CP | 2021-02-01 → | 911 | IMPLEMENTS → Bộ luật Lao động 2019 (title-resolved, needs review) |

## Running it

```bash
uv run vietlaw sources init
uv run vietlaw seed                                   # the five documents above
uv run vietlaw ingest url https://congbao.chinhphu.vn/van-ban/<slug>.htm
uv run vietlaw ingest file path/to/law.pdf --url https://where-it-came-from
```

Upload over HTTP needs `VIETLAW_ADMIN_API_TOKEN`:

```bash
curl -H "Authorization: Bearer $TOKEN" -F file=@law.pdf -F source_url=https://… http://localhost:8000/admin/documents
```

## Known limits (next milestones)

- Amendments are recorded but not yet applied, so there are no consolidated versions (M5).
- Partial effective dates are stored on the document but not yet mapped to provisions (M5).
- Legacy `.doc` files are skipped (no converter in the image), and the PDF is used instead.
- Monitoring of new documents is wired as a listing parser but not scheduled (M6).
