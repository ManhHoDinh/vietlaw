"""Extract document metadata and legal relationships from the text itself.

Text-derived facts take priority over source-page metadata, which is known to be wrong at times (the official
gazette lists Law 41/2024/QH15 as effective 29/06/2024; its own Article 141 says 01/07/2025). Every extracted
fact carries the snippet it came from, and no date is ever inferred from another (FR-5).
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from vietlaw.db.enums import DocumentRole, DocumentType, RelationshipType
from vietlaw.ingest.parser import ParsedDocument, ProvisionNode

# "45/2019/QH14", "145/2020/NĐ-CP", "10/2020/TT-BLĐTBXH", "01/2021/TTLT-BTC-BYT"
DOC_NUMBER = re.compile(r"\b(\d{1,4}/\d{4}/[A-ZĐ][A-ZĐ0-9]*(?:-[A-ZĐ0-9]+)*)\b")
# Older numbering without a year segment, e.g. "2156/QĐ-TTg" is not used for normative documents we parse.

_DATE_WORDS = r"ngày\s+(\d{1,2})\s+tháng\s+(\d{1,2})\s+năm\s+(\d{4})"
_DATE = re.compile(_DATE_WORDS)
_PLACE_DATE = re.compile(r"^[\wÀ-ỹ .]+,\s*" + _DATE_WORDS)
_ADOPTED = re.compile(r"thông qua\s+" + _DATE_WORDS)
_EFFECTIVE = re.compile(r"có hiệu lực(?: thi hành)?(?: kể)? từ ngày\s+(\d{1,2}) tháng (\d{1,2}) năm (\d{4})")
_EFFECTIVE_ON_SIGNING = re.compile(r"có hiệu lực(?: thi hành)?(?: kể)? từ ngày ký")
_NUM = r"\d{1,4}/\d{4}/[A-ZĐ][A-ZĐ0-9]*(?:-[A-ZĐ0-9]+)*"
_KINDS = r"(?:Bộ luật|Luật|Pháp lệnh|Nghị định|Nghị quyết|Thông tư liên tịch|Thông tư|Quyết định)"
# Split after ". " or "; " when the next sentence starts with a capital, a clause number, or a point letter.
_SENTENCE_SPLIT = re.compile(r"(?<=[.;])\s+(?=\d+\.\s|[a-zđ]\)\s|[A-ZĐÀ-Ỹ“])")
_CEASES = re.compile(r"\bhết hiệu lực\b")
_TYPED_NUMBER = re.compile(rf"(?P<what>{_KINDS}\b[^,;()]{{0,160}}?)\s+số\s+(?P<number>{_NUM})")
# "... số 58/2014/QH13 đã được sửa đổi, bổ sung một số điều theo Luật số 84/2015/QH13, ..." names the amending
# laws only to identify the text; they are not themselves the subject of the repeal.
_AMENDED_BY = re.compile(rf"đã được sửa đổi,? bổ sung.*?(?=\(|\s+và\s+{_KINDS}\b(?![^()]*\))|$)", re.DOTALL)
_PARENTHETICAL = re.compile(r"\([^()]*\)")
_PROVISION_SCOPE = r"(?:điểm|khoản|Điều|điều|tên|các|Chương|Mục|Phụ lục)[^.;“”]{0,160}?"
_PROVISION_REPEAL = re.compile(
    rf"\bBãi bỏ\s+(?P<scope>{_PROVISION_SCOPE})\s+(?:của|tại)\s+{_KINDS}\b[^.;“”]{{0,160}}?\s+số\s+(?P<number>{_NUM})"
)
_PROVISION_AMEND = re.compile(
    rf"\b(?:Sửa đổi, bổ sung|Sửa đổi|Bổ sung)\s+(?P<scope>{_PROVISION_SCOPE})\s+(?:của|tại)\s+"
    rf"{_KINDS}\b[^.;“”]{{0,160}}?\s+số\s+(?P<number>{_NUM})"
)
_WITH_THIS = re.compile(r"(Bộ luật|Luật|Nghị định|Thông tư|Nghị quyết|Pháp lệnh) này có hiệu lực")
_AMENDS_TITLE = re.compile(
    r"sửa đổi,? bổ sung (?:một số điều )?(?:của )?(?P<target>.{0,200}?)\bsố\s+"
    r"(?P<number>\d{1,4}/\d{4}/[A-ZĐ][A-ZĐ0-9]*(?:-[A-ZĐ0-9]+)*)",
    re.IGNORECASE,  # titles of amending laws are often printed in capitals
)
_IMPLEMENTS_TITLE = re.compile(
    r"(?:quy định chi tiết|hướng dẫn thi hành)[^.]{0,120}?(?:của|thi hành)\s+(?P<target>(?:Bộ luật|Luật) [^,.;]+?)"
    r"(?:\s+về\b|\s+số\b|,|\.|$)"
)

_TITLE_TYPES: list[tuple[str, DocumentType]] = [
    ("BỘ LUẬT", DocumentType.BO_LUAT),
    ("HIẾN PHÁP", DocumentType.HIEN_PHAP),
    ("THÔNG TƯ LIÊN TỊCH", DocumentType.THONG_TU_LIEN_TICH),
    ("THÔNG TƯ", DocumentType.THONG_TU),
    ("NGHỊ ĐỊNH", DocumentType.NGHI_DINH),
    ("NGHỊ QUYẾT", DocumentType.NGHI_QUYET),
    ("QUYẾT ĐỊNH", DocumentType.QUYET_DINH),
    ("PHÁP LỆNH", DocumentType.PHAP_LENH),
    ("VĂN BẢN HỢP NHẤT", DocumentType.VAN_BAN_HOP_NHAT),
    ("LUẬT", DocumentType.LUAT),
]
TYPE_NAMES: dict[DocumentType, str] = {
    DocumentType.BO_LUAT: "Bộ luật",
    DocumentType.HIEN_PHAP: "Hiến pháp",
    DocumentType.THONG_TU_LIEN_TICH: "Thông tư liên tịch",
    DocumentType.THONG_TU: "Thông tư",
    DocumentType.NGHI_DINH: "Nghị định",
    DocumentType.NGHI_QUYET: "Nghị quyết",
    DocumentType.QUYET_DINH: "Quyết định",
    DocumentType.PHAP_LENH: "Pháp lệnh",
    DocumentType.VAN_BAN_HOP_NHAT: "Văn bản hợp nhất",
    DocumentType.LUAT: "Luật",
}
_AUTHORITY = re.compile(
    r"^(QUỐC HỘI|ỦY BAN THƯỜNG VỤ QUỐC HỘI|CHÍNH PHỦ|THỦ TƯỚNG CHÍNH PHỦ|CHỦ TỊCH NƯỚC|"
    r"BỘ [A-ZÀ-ỸĐ ,]+|NGÂN HÀNG NHÀ NƯỚC(?: VIỆT NAM)?|TÒA ÁN NHÂN DÂN TỐI CAO|VIỆN KIỂM SÁT NHÂN DÂN TỐI CAO|"
    r"KIỂM TOÁN NHÀ NƯỚC|HỘI ĐỒNG THẨM PHÁN TÒA ÁN NHÂN DÂN TỐI CAO)$"
)
# The "Số: 45/2019/QH14" header line (with a colon), as opposed to a title that mentions a number.
_NUMBER_LINE = re.compile(r"(?:^|\s)[Ss]ố\s*:")
_NATIONAL_MOTTO = {"CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM", "Độc lập - Tự do - Hạnh phúc"}


@dataclass(frozen=True, slots=True)
class Evidence:
    """Where an extracted fact came from: the provision path (or 'header'/'closing') and the matching text."""

    location: str
    snippet: str


@dataclass(frozen=True, slots=True)
class ExtractedDate:
    value: dt.date
    evidence: Evidence


@dataclass(frozen=True, slots=True)
class RelationshipCandidate:
    relationship_type: RelationshipType
    target_document_number: str | None  # when the text names a number
    target_title: str | None  # when it names a work by title only ("Bộ luật Lao động")
    effective_date: dt.date | None
    effective_with_this_document: bool  # "hết hiệu lực kể từ ngày Bộ luật này có hiệu lực"
    confidence: float
    evidence: Evidence
    # Set for provision-level changes ("khoản 2 Điều 17"); None means the whole target document is affected.
    scope: str | None = None


@dataclass(slots=True)
class DocumentMetadata:
    document_number: str | None = None
    document_type: DocumentType | None = None
    title: str | None = None
    issuing_authority: str | None = None
    promulgation_date: ExtractedDate | None = None
    effective_date: ExtractedDate | None = None
    effective_on_signing: bool = False
    partial_effective_dates: list[ExtractedDate] = field(default_factory=list[ExtractedDate])
    document_role: DocumentRole = DocumentRole.ORIGINAL
    relationships: list[RelationshipCandidate] = field(default_factory=list[RelationshipCandidate])
    referenced_numbers: list[str] = field(default_factory=list[str])
    issues: list[str] = field(default_factory=list[str])


def _date(match: re.Match[str], offset: int = 1) -> dt.date | None:
    day, month, year = (int(match.group(offset + i)) for i in range(3))
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _snippet(text: str, match: re.Match[str], pad: int = 60) -> str:
    return text[max(0, match.start() - pad) : match.end() + pad].replace("\n", " ").strip()


def _title_case_subject(words: str) -> str:
    """'LAO ĐỘNG' -> 'Lao động', 'BẢO HIỂM XÃ HỘI' -> 'Bảo hiểm xã hội'."""
    lowered = words.lower().strip()
    # Document numbers keep their capitals: "số 58/2014/qh13" -> "số 58/2014/QH13".
    lowered = re.sub(r"\b\d{1,4}/\d{4}/[a-zđ0-9-]+", lambda m: m.group(0).upper(), lowered)
    return lowered[:1].upper() + lowered[1:]


def _extract_type_and_title(header: list[str]) -> tuple[DocumentType | None, str | None]:
    for index, line in enumerate(header):
        for marker, doc_type in _TITLE_TYPES:
            if line == marker or (line.startswith(marker + " ") and line.isupper()):
                rest = line[len(marker) :].strip()
                subject_lines = [rest] if rest else []
                for following in header[index + 1 : index + 5]:
                    if (
                        following in _NATIONAL_MOTTO
                        or _AUTHORITY.match(following)
                        or _PLACE_DATE.match(following)
                        or _NUMBER_LINE.search(following)
                    ):
                        break
                    subject_lines.append(following)
                subject = " ".join(subject_lines).strip()
                name = TYPE_NAMES[doc_type]
                if not subject:
                    return doc_type, name
                if subject.isupper():  # "LAO ĐỘNG" -> "Lao động"
                    subject = _title_case_subject(subject)
                if doc_type not in {DocumentType.BO_LUAT, DocumentType.LUAT, DocumentType.PHAP_LENH}:
                    subject = subject[:1].lower() + subject[1:]  # "Nghị định quy định chi tiết ..."
                return doc_type, f"{name} {subject}"
    return None, None


def _type_from_number(number: str) -> DocumentType | None:
    suffix = number.split("/")[-1]
    if suffix.startswith("NĐ-"):
        return DocumentType.NGHI_DINH
    if suffix.startswith("TTLT-"):
        return DocumentType.THONG_TU_LIEN_TICH
    if suffix.startswith("TT-"):
        return DocumentType.THONG_TU
    if suffix.startswith("NQ-"):
        return DocumentType.NGHI_QUYET
    if suffix.startswith("QĐ-"):
        return DocumentType.QUYET_DINH
    return None  # "QH14" alone can be a Luật, Bộ luật, or Nghị quyết: only the title decides


def _effective_article(parsed: ParsedDocument) -> ProvisionNode | None:
    for article in reversed(parsed.articles()):
        if article.heading and "hiệu lực" in article.heading.lower():
            return article
    return None


def extract_metadata(parsed: ParsedDocument, *, preamble_text: str = "") -> DocumentMetadata:
    meta = DocumentMetadata()
    header = parsed.header_lines
    header_text = parsed.header_text

    number = DOC_NUMBER.search(header_text)
    if number:
        meta.document_number = number.group(1)
    else:
        meta.issues.append("document number not found in header")

    meta.document_type, meta.title = _extract_type_and_title(header)
    if meta.document_type is None and meta.document_number:
        meta.document_type = _type_from_number(meta.document_number)
    if meta.document_type is None:
        meta.issues.append("document type not found")

    meta.issuing_authority = next((line for line in header if _AUTHORITY.match(line)), None)

    # Promulgation: "Hà Nội, ngày ... " in the header (decrees, circulars) or the adoption date in the
    # closing formula ("... thông qua ngày ...") for laws and resolutions of the National Assembly.
    for line in header:
        match = _PLACE_DATE.match(line)
        if match and (value := _date(match)):
            meta.promulgation_date = ExtractedDate(value, Evidence("header", line))
            break
    if meta.promulgation_date is None:
        closing = parsed.closing_text.replace("\n", " ")
        match = _ADOPTED.search(closing)
        if match and (value := _date(match)):
            meta.promulgation_date = ExtractedDate(value, Evidence("closing", _snippet(closing, match)))
    if meta.promulgation_date is None:
        meta.issues.append("promulgation date not found")

    _extract_effective(parsed, meta)
    _extract_relationships(parsed, meta, preamble_text)
    return meta


def _extract_effective(parsed: ParsedDocument, meta: DocumentMetadata) -> None:
    article = _effective_article(parsed)
    candidates = [article] if article else []
    candidates += [a for a in parsed.articles() if a is not article]  # fall back to any article
    for node in candidates:
        text = node.full_text.replace("\n", " ")
        matches = list(_EFFECTIVE.finditer(text))
        for match in matches:
            value = _date(match)
            if value is None:
                continue
            extracted = ExtractedDate(value, Evidence(node.path, _snippet(text, match)))
            if meta.effective_date is None:
                meta.effective_date = extracted
            elif value != meta.effective_date.value:
                meta.partial_effective_dates.append(extracted)
        on_signing = _EFFECTIVE_ON_SIGNING.search(text)
        if meta.effective_date is None and on_signing:
            meta.effective_on_signing = True
            if meta.promulgation_date is not None:
                # Explicitly stated by the text, not assumed: "có hiệu lực từ ngày ký".
                meta.effective_date = ExtractedDate(
                    meta.promulgation_date.value, Evidence(node.path, _snippet(text, on_signing))
                )
        if meta.effective_date is not None and node is article:
            break
    if meta.effective_date is None:
        meta.issues.append("effective date not found")


def _sentences(text: str) -> list[str]:
    flat = " ".join(text.split())
    return [part for part in _SENTENCE_SPLIT.split(flat) if part]


def _whole_document_ceases(sentence: str, location: str, own: str | None, title: str, meta: DocumentMetadata) -> None:
    """'<Văn bản> số X ... hết hiệu lực <khi>' -> REPLACES / REPEALS edges for every document named as subject."""
    if "“" in sentence:  # quoted new wording inside an amendment, not a statement of this document
        return
    ceases = _CEASES.search(sentence)
    if not ceases:
        return
    subject = _PARENTHETICAL.sub(" ", sentence[: ceases.start()])
    subject = _AMENDED_BY.sub(" ", subject)
    # Keep "Luật sửa đổi, bổ sung một số điều của Bộ luật X số N" as one noun phrase: it names an amending law,
    # not Bộ luật X itself.
    subject = re.sub(r"sửa đổi,\s*bổ sung", "sửa đổi bổ sung", subject)
    when = sentence[ceases.end() :]
    date_match = _DATE.search(when)
    with_this = bool(_WITH_THIS.search(when))
    for match in _TYPED_NUMBER.finditer(subject):
        target = match.group("number")
        if target == own:
            continue
        # Repealing a same-named predecessor ("Bộ luật Lao động số 10/2012/QH13" in the new Bộ luật Lao động)
        # is a replacement; repealing anything else is a plain repeal.
        what = " ".join(match.group("what").lower().split())
        same_work_name = bool(title) and what.startswith(title.lower())
        meta.relationships.append(
            RelationshipCandidate(
                RelationshipType.REPLACES if same_work_name else RelationshipType.REPEALS,
                target,
                None,
                _date(date_match) if date_match else None,
                with_this and not date_match,
                0.95 if (date_match or with_this) else 0.7,
                Evidence(location, sentence[:400]),
            )
        )


def _provision_level_changes(sentence: str, location: str, own: str | None, meta: DocumentMetadata) -> None:
    """'Bãi bỏ khoản 2 Điều 17 của Luật ... số X' / 'Sửa đổi, bổ sung khoản 1 Điều 2 của Luật ... số X'."""
    for pattern, kind in (
        (_PROVISION_REPEAL, RelationshipType.PARTIALLY_REPEALS),
        (_PROVISION_AMEND, RelationshipType.AMENDS),
    ):
        for match in pattern.finditer(sentence):
            if match.group("number") == own:
                continue
            meta.relationships.append(
                RelationshipCandidate(
                    kind,
                    match.group("number"),
                    None,
                    None,
                    True,
                    0.85,
                    Evidence(location, sentence[:400]),
                    scope=" ".join(match.group("scope").split()),
                )
            )


def _extract_relationships(parsed: ParsedDocument, meta: DocumentMetadata, preamble_text: str) -> None:
    own = meta.document_number
    title_line = meta.title or ""
    title_source = " ".join(parsed.header_lines)

    amends = _AMENDS_TITLE.search(title_source)
    if amends and amends.group("number") != own:
        meta.document_role = DocumentRole.AMENDMENT
        meta.relationships.append(
            RelationshipCandidate(
                RelationshipType.AMENDS,
                amends.group("number"),
                None,
                None,
                True,
                0.9,
                Evidence("header", _snippet(title_source, amends)),
            )
        )
    implements = _IMPLEMENTS_TITLE.search(title_source)
    if implements:
        meta.relationships.append(
            RelationshipCandidate(
                RelationshipType.IMPLEMENTS,
                None,
                implements.group("target").strip(),
                None,
                False,
                0.8,
                Evidence("header", _snippet(title_source, implements)),
            )
        )
    if meta.document_type is DocumentType.VAN_BAN_HOP_NHAT:
        meta.document_role = DocumentRole.CONSOLIDATED

    for article in parsed.articles():
        for node in article.walk():
            for sentence in _sentences(node.own_text):
                _whole_document_ceases(sentence, node.path, own, title_line, meta)
                _provision_level_changes(sentence, node.path, own, meta)

    seen = {own} | {r.target_document_number for r in meta.relationships}
    body = preamble_text + "\n" + "\n".join(a.full_text for a in parsed.articles())
    for match in DOC_NUMBER.finditer(body):
        number = match.group(1)
        if number not in seen:
            seen.add(number)
            meta.referenced_numbers.append(number)
