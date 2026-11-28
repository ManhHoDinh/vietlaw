# Version Resolution and Comparison (M5)

Which version of a law applied on a date, why, and how a provision changed between versions. Everything here is deterministic Python; no model is involved. Code: `src/vietlaw/legal/{versions,alignment,textdiff,compare}.py`.

## Version resolver (FR-12)

`resolve_version(work, as_of)` returns more than a version id:

| Field | Content |
| --- | --- |
| `status` | `in_force`, `not_yet_effective`, `no_longer_in_force`, or `unknown` |
| `version`, `candidates` | The version that applied (if any) and every stored version of the work |
| `evidence` | The effective-date clause of the version, and the clause of the document that replaced or repealed it, each with document id and provision path |
| `related` | Laws this one replaced (`predecessor`) or was replaced by (`successor`), with the version of each that applied on `as_of` |
| `uncertainties` | Unreviewed or low-confidence versions, overlapping versions, unreviewed relationships, missing evidence, partial amendments stored as relationships but not yet merged into the text, and provisions with their own effective date when the asked date falls between that date and the version's start (named with their ids; quoted from the effectivity clause when the provisions could not be identified) |

### Provisions with their own effective date

A law can put some provisions in force on another day: "Khoản 1 Điều 1 và khoản 1 Điều 3 của Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2027" while the rest starts on 01/03/2027. At ingestion (`legal/effective_scope.py`, `ingest/effective.py`) the clause is parsed into provision paths and the date is stored on those provisions and their children (`legal_provisions.effective_from`). Parsing is strict: a trailing "Điều N" applies to every reference before it ("điểm b khoản 1 và khoản 2 Điều 2"), "Điều này" is the effectivity article, and references to another document or that cannot be placed under an article are dropped rather than guessed. Documents stored earlier are dated with `vietlaw provisions backfill-effective` (idempotent).

Those dates are used by the citation verifier (a provision cited as applicable must apply on the answer's date by its own window), by `get_provision`, by the resolver's uncertainty note, and by search (`retrieval/early.py`): on a given day a chunk is searchable when its version is in force **or** it covers a provision already in force although its version starts later. Keyword search checks this in SQL; vector search uses an `early_from` payload field, so it needs an index built after this change. Such hits carry `early_from`, and the agent's search tool notes that only the early provisions apply. On the seed store, Điều 1 and Điều 3 of Luật 24/2026/QH16 are found on 15/01/2027 and not on 31/12/2026; the retrieval smoke set scores the same as before, and the extra SQL condition costs no measurable latency (137 vs 144 ms median over 90 queries).

The opposite case is a provision that starts *later* than its version (điểm b khoản 1 and khoản 2 Điều 2 of Luật 58/2014/QH13, from 2018, in a law in force from 2016). It is handled after ranking, so it needs no new index. A chunk whose covered provisions all start after the search date is dropped. A chunk that is only partly late is kept, and its hit lists the late provisions in `not_yet_in_force` (also returned by `POST /search`). The agent's search tool adds a note not to cite those, and the verifier refuses to cite them as applicable before their date. On the seed store, searching on 01/01/2017 returns Điều 2 of the 2014 law with both late provisions named.

`related` is what answers a historical question asked about the wrong law. The 2019 Labour Code on 2020-06-01:

```
$ vietlaw resolve 45/2019/QH14 --as-of 2020-06-01
Bộ luật Lao động (work:45-2019-qh14) on 2020-06-01: not_yet_effective
  Not yet effective on 2020-06-01; takes effect on 2021-01-01.
  evidence [effective_date] doc:congbao:45-2019-qh14 dieu-220: Điều 220. Hiệu lực thi hành 1. Bộ luật này có hiệu lực …
  predecessor: work:10-2012-qh13 (replaces from 2021-01-01); applied on 2020-06-01: ver:10-2012-qh13:2013-05-01
```

## Provision alignment

Two cases, because Vietnamese law is usually replaced rather than amended in place:

- **Same legal work** (a later version of the same document): provisions pair by number. Numbers that exist on one side only fall through to text matching.
- **Replacing law** (a different work): articles are renumbered, so they pair by text. Điều 111 of the 2012 Labour Code is Điều 113 of the 2019 one.

Text matching:

1. Each provision becomes a TF-IDF vector over accent-free words, so "hàng năm" and "hằng năm" are the same token. Its own number is stripped first.
2. Score = 0.75 × cosine + 0.25 × heading word overlap (cosine alone below article level, where there are no headings).
3. Pairs are taken one-to-one from the best score down. Pairs scoring under 0.35 are not made.
4. Every text-matched pair keeps its `score` and `margin` (its lead over the strongest rival candidate; negative when a rival scored higher but was itself paired elsewhere). A pair is flagged `needs_review` when the score is under 0.5 or the margin under 0.05.

Splits and merges are not modelled. A provision folded into another one comes out unpaired (`removed` / `added`) with its closest candidate and that candidate's score, and it is never silently attached to it. Example: khoản 2 and khoản 3 of Điều 111 (2012) both became khoản 4 of Điều 113 (2019); one of them is paired and flagged, the other is reported unpaired with khoản 4 as its closest candidate.

Clauses and points are aligned the same way inside an already-paired parent, so the counterpart of a point is found article → clause → point. When a level has no counterpart, the result is the deepest paired ancestor plus a note.

## Diff and change classification (FR-13)

- **Diff:** exact, word level. Each segment is `unchanged`, `added`, `removed` or `modified` and carries the old and new wording. Joining the old (or new) sides reproduces the stored text.
- **Status per pair:** `identical`, `modified`, `added`, `removed`. A provision that only changed its own number is `identical`.
- **Classification:** keyword rules over the changed words, producing signals with the words that triggered them:

| Category | Fires when the changed words contain |
| --- | --- |
| `wording_change` | Nothing but spelling, punctuation or capitalisation differs |
| `changed_deadline` | A different time quantity ("12 ngày → 14 ngày"), or "thời hạn", "chậm nhất", … |
| `added_obligation` / `removed_obligation` | "phải", "có trách nhiệm", "không được", … on one side only |
| `changed_right` | "có quyền", "được hưởng", "được nghỉ", … |
| `changed_condition` | "nếu", "trường hợp", "điều kiện", … |
| `changed_scope` | "áp dụng", "đối tượng", "phạm vi", … |
| `changed_penalty` | "phạt", "kỷ luật", "sa thải", "bồi thường", … |
| `changed_authority` | "Chính phủ", "Bộ trưởng", "Tòa án", "thẩm quyền", … |
| `unclear` | No rule matched, or most of the text was rewritten (then `needs_review` is set) |

The signals say what kind of wording changed. They are not a statement of legal effect: "changed_deadline" on Điều 113 means a day count differs between the two texts, not that anyone's deadline moved. The API returns that caveat with every classification, and the agent is instructed to report the changed wording as fact and its meaning as interpretation.

## Interfaces

| | |
| --- | --- |
| `GET /versions/resolve?work=&as_of=` | Version resolution with evidence |
| `GET /compare/counterpart?provision_id=&direction=previous\|next` | The same provision in the neighbouring version |
| `GET /compare/provisions?old=&new=` | Diff of two provisions, recursively over clauses and points |
| `GET /compare/versions?old=&new=` | Every article of two versions paired (references and scores, no texts) |
| CLI | `vietlaw resolve`, `vietlaw compare counterpart\|provisions\|versions`, `vietlaw eval alignment` |
| Agent tools | `find_counterpart` (new), `compare_provisions`, `get_legal_version`, `check_legal_status` |

Provision ids contain `#`, so encode it as `%23` in URLs.

## Measurements (seed corpus, this machine)

Run with `vietlaw eval alignment`; results are written to `eval/results/`.

| Version pair | Old × new articles | Paired | Flagged for review | Unpaired old / new |
| --- | --- | --- | --- | --- |
| Labour Code 2012 → 2019 | 242 × 220 | 205 | 21 | 37 / 15 |
| Social Insurance Law 2014 → 2024 | 125 × 141 | 110 | 24 | 15 / 31 |

Gold set `eval/alignment_gold_v0.jsonl` (30 article pairs):

| Category | Correct |
| --- | --- |
| Same heading in both laws | 15 / 15 |
| Heading reworded | 11 / 11 |
| No single counterpart (dropped, moved, or merged) | 4 / 4 |

Read these numbers with care:

- The gold pairs were chosen after looking at the aligner's output and then checked against the stored texts. They are not a blind sample, so 30/30 is an upper bound on real accuracy, and the set is small.
- Among the pairs flagged for review in the Labour Code run, several are visibly wrong (for example Điều 145 of 2012, on work-accident rights, paired with the 2019 article that amends other laws). That is what the flag is for; unflagged pairs have not been audited beyond the gold set.
- Aligning the two Labour Codes takes about 0.7 s, and a counterpart lookup about 1 s, because the article alignment is recomputed on every call. Nothing is cached. An alignment of more than 1,000,000 old × new pairs is refused (HTTP 422), so one request cannot tie up a worker; the endpoints have no rate limit yet.

## Known limits

- One-to-one pairing only: splits and merges surface as unpaired provisions with a closest candidate.
- Consolidated versions are built from amending documents when the amended law is stored (`docs/INGESTION.md`). The seed corpus has no such pair, so same-work comparisons are tested on synthetic laws. The resolver still lists amendments that are not merged into the applicable version under `uncertainties`.
- Classification rules are a fixed Vietnamese keyword list tuned on labour and social-insurance law. Other areas will hit `unclear` more often.
- Parser artefacts in the source text (a stray space inside a word from PDF extraction) show up as wording changes.
