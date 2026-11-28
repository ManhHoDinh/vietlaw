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

## Consolidated versions

An amending law ("Luật sửa đổi, bổ sung một số điều của Luật …") changes another law by instructions. When such a document is ingested and the law it amends is stored, the instructions are applied to the version in force the day before they take effect, giving a new version of the amended law from that day (`ingest/consolidate.py`, instructions read by `legal/amendments.py`).

| Instruction | Read as |
| --- | --- |
| "Sửa đổi, bổ sung khoản 1 và khoản 2 Điều 88 như sau: “1. …” “2. …”" | Replace those provisions with the quoted text (adds them if they do not exist) |
| "Bổ sung điểm m vào sau điểm l khoản 1 như sau: “m) …”", "Bổ sung Điều 10a vào sau Điều 10" | Insert after the anchor, or at the end of the parent ("vào khoản 2") |
| "Bãi bỏ điểm a, điểm b khoản 1 và khoản 3 Điều 5" | Remove those provisions |
| "Thay thế cụm từ “A” bằng cụm từ “B” tại …", "Bỏ cụm từ “A” tại …" | Replace or delete the phrase inside the named provisions |
| "Bổ sung một số điểm, khoản của Điều 6 như sau:" followed by lettered instructions | Context: the points below refer to Điều 6 |

How it works and what it refuses:

- **Strict reading.** The amended law is the one named in the instruction, else the one in the document's own "sửa đổi, bổ sung một số điều của Luật … số N" line. An instruction that cannot be read exactly (several verbs in one sentence, a title change, an appendix) is `unsupported` and never guessed.
- **Exact application.** A target that does not exist, a phrase that is not in the text, or quoted text that does not match the targets (wrong numbers, missing provision) fails that instruction only. The version is still built from the instructions that applied; it is marked `needs_review` with confidence 0.5, and every instruction is recorded on it (`version_evidence[kind=consolidation]`, applied and failed, with the reason).
- **Split dates.** Instructions whose own provision of the amending law takes effect earlier (khoản 1 Điều 1 from 01/01/2027, the rest from 01/07/2027) give one version per date, chained without gaps.
- **Provenance.** Unchanged provisions keep their stored text and point at the original document. Changed ones point at the amending document and the instruction (`provenance.instruction`). The version lists both documents in `legal_version_documents`.
- **Oversight.** Consolidation runs inside ingestion, so in the update workflow it happens in the dry run. The impact report lists `consolidated_versions` (instructions applied and not applied). The gates run, nothing is released before approval, and a rollback reopens the base version and sets the consolidated one to draft.
- **Order.** A law is only amended at its latest version. If a later version is already stored, the amendment is reported and not applied out of order.

On the real store, the reader finds 5 instructions in Luật 24/2026/QH16: two insertions into Luật Đầu tư 143/2025/QH15, one amendment of Luật Xây dựng 135/2025/QH15, one repeal in Luật Đường bộ 35/2024/QH15, and one unsupported appendix replacement. None of those three laws is stored, so no consolidated version is built from it. The fixture tests check the mechanics on synthetic laws.

## Known limits (next milestones)

- Amendments are applied when the amended law is stored (see "Consolidated versions" below). Instructions the reader does not handle (appendices, title changes, several verbs in one sentence) are left out and put the version under review.
- Partial effective dates are mapped to provisions when the clause names them exactly (`vietlaw provisions backfill-effective` for documents stored earlier).
- Legacy `.doc` files are skipped (no converter in the image), and the PDF is used instead.
- Monitoring of new documents is wired as a listing parser but not scheduled (M6).
