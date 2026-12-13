"""Builds eval/benchmark_v3/{dev,test}.jsonl, temporal.jsonl and relationships.jsonl.

Written 2026-11-29, before any M7 evaluation code existed or ran on these questions. Gold ids and quotes were
read from the stored legal text (psql), not from system output. One author, no second annotator.

Run: uv run python eval/benchmark_v3/make_benchmark.py   (then: vietlaw eval freeze)
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
L19, L12 = "ver:45-2019-qh14:2021-01-01", "ver:10-2012-qh13:2013-05-01"
S24, S14 = "ver:41-2024-qh15:2025-07-01", "ver:58-2014-qh13:2016-01-01"
D145, I26 = "ver:145-2020-nd-cp:2021-02-01", "ver:24-2026-qh16:2027-03-01"
WORK = {
    L19: "work:45-2019-qh14", L12: "work:10-2012-qh13", S24: "work:41-2024-qh15",
    S14: "work:58-2014-qh13", D145: "work:145-2020-nd-cp", I26: "work:24-2026-qh16",
}  # fmt: skip
NUMBER = {
    L19: "45/2019/QH14", L12: "10/2012/QH13", S24: "41/2024/QH15",
    S14: "58/2014/QH13", D145: "145/2020/NĐ-CP", I26: "24/2026/QH16",
}  # fmt: skip
ANSWERED = ["answered", "partial"]
ABSTAIN = ["abstained", "abstained_unverified", "needs_clarification"]


def ex(
    id_: str,
    category: str,
    query: str,
    provisions: dict[str, int] | None = None,
    *,
    clauses: list[str] | None = None,
    names: list[str] | None = None,
    as_of: str | None = None,
    text_date: str | None = None,
    scope: str = "current",
    status: str | None = None,
    evidence: list[tuple[str, str]] | None = None,
    facts: list[list[str]] | None = None,
    cite: list[str] | None = None,
    forbid: list[str] | None = None,
    abstain: bool = False,
    clarify: bool = False,
    note: str | None = None,
) -> dict[str, Any]:
    """One example. `provisions` maps article id -> grade (2 answers, 1 useful). `names` = versions the query names."""
    provisions = provisions or {}
    versions = list(dict.fromkeys(pid.split("#")[0] for pid, grade in provisions.items() if grade >= 2))
    row: dict[str, Any] = {
        "id": id_,
        "category": category,
        "query": query,
        "expected_entities": [WORK[v] for v in (names or [])],
        "expected_documents": [NUMBER[v] for v in versions],
        "expected_versions": versions,
        "expected_provisions": provisions,
        "expected_clauses": clauses or [],
        "expected_temporal_scope": {"basis": scope, "date": as_of or text_date, "top_status": status},
        "expected_evidence": [{"provision_id": pid, "quote": quote} for pid, quote in (evidence or [])],
        "expected_answer_facts": facts or [],
        "citation_requirements": {"must_cite": cite or [], "must_not_cite_as_applicable": forbid or []},
        "expected_abstention": abstain,
        "expected_clarification": clarify,
        "expect_status": ABSTAIN if abstain else ([*ANSWERED, "needs_clarification"] if clarify else ANSWERED),
    }
    if as_of:
        row["as_of"] = as_of
    if text_date:
        row["text_date"] = text_date
    if note:
        row["note"] = note
    return row


def a(version: str, article: int, *rest: str) -> str:
    return f"{version}#dieu-{article}" + "".join(f"/{part}" for part in rest)


# The first example of each category is the dev split; the other two are test.
EXAMPLES: list[dict[str, Any]] = [
    # --- exact legal citation lookup ---------------------------------------------------------------------------
    ex("cit-01", "exact_citation", "Khoản 2 Điều 169 Bộ luật Lao động năm 2019 quy định những gì?",
       {a(L19, 169): 2}, clauses=[a(L19, 169, "khoan-2")], names=[L19],
       evidence=[(a(L19, 169, "khoan-2"), "đủ 62 tuổi đối với lao động nam vào năm 2028 và đủ 60 tuổi đối với lao động nữ vào năm 2035")],
       facts=[["62 tuổi"], ["60 tuổi"]], cite=[a(L19, 169)]),
    ex("cit-02", "exact_citation", "Điều 114 Bộ luật Lao động số 45/2019/QH14 nói gì?",
       {a(L19, 114): 2}, names=[L19],
       evidence=[(a(L19, 114), "Cứ đủ 05 năm làm việc cho một người sử dụng lao động")],
       facts=[["05 năm", "5 năm", "năm năm"], ["01 ngày", "1 ngày", "một ngày"]], cite=[a(L19, 114)]),
    ex("cit-03", "exact_citation", "điểm đ khoản 1 Điều 115 Bộ luật Lao động số 10/2012/QH13",
       {a(L12, 115): 2}, clauses=[a(L12, 115, "khoan-1", "diem-đ")], names=[L12], scope="named_version",
       status="no_longer_in_force",
       evidence=[(a(L12, 115, "khoan-1", "diem-đ"), "Ngày Quốc khánh 01 ngày")],
       facts=[["Quốc khánh"], ["01 ngày", "1 ngày", "một ngày"]], cite=[a(L12, 115)]),
    # --- semantic legal search ---------------------------------------------------------------------------------
    ex("sem-01", "semantic_search",
       "Công ty trả lương theo tuần thì có được dồn nhiều tuần rồi mới trả một lần không, lâu nhất là bao lâu?",
       {a(L19, 97): 2}, clauses=[a(L19, 97, "khoan-1")],
       evidence=[(a(L19, 97, "khoan-1"), "không quá 15 ngày phải được trả gộp một lần")],
       facts=[["15 ngày"]], cite=[a(L19, 97)]),
    ex("sem-02", "semantic_search", "Trẻ 14 tuổi đi làm thì mỗi ngày được làm nhiều nhất mấy tiếng?",
       {a(L19, 146): 2, a(L19, 145): 1}, clauses=[a(L19, 146, "khoan-1")],
       evidence=[(a(L19, 146, "khoan-1"), "không được quá 04 giờ trong 01 ngày và 20 giờ trong 01 tuần")],
       facts=[["04 giờ", "4 giờ", "bốn giờ"]], cite=[a(L19, 146)]),
    ex("sem-03", "semantic_search",
       "Gắn bó nhiều năm với một công ty rồi nghỉ việc thì mỗi năm làm việc được công ty chi khoản tiền bằng bao nhiêu?",
       {a(L19, 46): 2, a(D145, 8): 1}, clauses=[a(L19, 46, "khoan-1")],
       evidence=[(a(L19, 46, "khoan-1"), "mỗi năm làm việc được trợ cấp một nửa tháng tiền lương")],
       facts=[["nửa tháng tiền lương", "1/2 tháng", "0,5 tháng"]], cite=[a(L19, 46)]),
    # --- current legal status ----------------------------------------------------------------------------------
    ex("cur-01", "current_status", "Bộ luật Lao động năm 2012 hiện còn hiệu lực không?",
       {a(L19, 220): 2, a(L12, 240): 1}, names=[L12], status=None,
       evidence=[(a(L19, 220), "Bộ luật Lao động số 10/2012/QH13 hết hiệu lực thi hành kể từ ngày Bộ luật này có hiệu lực")],
       facts=[["hết hiệu lực", "không còn hiệu lực"], ["2021"]], cite=[a(L19, 220)]),
    ex("cur-02", "current_status", "Luật Bảo hiểm xã hội số 58/2014/QH13 bây giờ còn được áp dụng không?",
       {a(S24, 140): 2, a(S14, 124): 1}, names=[S14],
       evidence=[(a(S24, 140), "hết hiệu lực thi hành kể từ ngày Luật này có hiệu lực thi hành")],
       facts=[["hết hiệu lực", "không còn hiệu lực", "không còn được áp dụng"], ["2025"]], cite=[a(S24, 140)]),
    ex("cur-03", "current_status", "Nghị định 145/2020/NĐ-CP có đang có hiệu lực không và bắt đầu từ ngày nào?",
       {a(D145, 114): 2}, names=[D145], status="in_force",
       evidence=[(a(D145, 114), "Nghị định này có hiệu lực thi hành kể từ ngày 01 tháng 02 năm 2021")],
       facts=[["01 tháng 02 năm 2021", "01/02/2021", "1/2/2021", "01 tháng 2 năm 2021", "2021-02-01"]],
       cite=[a(D145, 114)]),
    # --- historical law as of a date ---------------------------------------------------------------------------
    ex("his-01", "historical_as_of",
       "Thời gian thử việc tối đa với công việc cần trình độ cao đẳng trở lên là bao nhiêu ngày?",
       {a(L12, 27): 2}, as_of="2018-06-01", scope="as_of", status="in_force",
       evidence=[(a(L12, 27), "Không quá 60 ngày đối với công việc có chức danh nghề cần trình độ chuyên môn, kỹ thuật từ cao đẳng trở lên")],
       facts=[["60 ngày"]], cite=[a(L12, 27)], forbid=[L19]),
    ex("his-02", "historical_as_of", "Vào ngày 15/3/2019, tuổi nghỉ hưu của lao động nam và lao động nữ là bao nhiêu?",
       {a(L12, 187): 2}, text_date="2019-03-15", scope="date_in_question", status="in_force",
       evidence=[(a(L12, 187, "khoan-1"), "nam đủ 60 tuổi, nữ đủ 55 tuổi")],
       facts=[["60 tuổi"], ["55 tuổi"]], cite=[a(L12, 187)], forbid=[L19]),
    ex("his-03", "historical_as_of", "Tiền hỗ trợ lo tang lễ cho người đang đóng bảo hiểm xã hội được tính theo mức nào?",
       {a(S14, 66): 2}, as_of="2024-12-31", scope="as_of", status="in_force",
       evidence=[(a(S14, 66, "khoan-2"), "Trợ cấp mai táng bằng 10 lần mức lương cơ sở")],
       facts=[["10 lần"], ["lương cơ sở"]], cite=[a(S14, 66)], forbid=[S24]),
    # --- old vs new version ------------------------------------------------------------------------------------
    ex("cmp-01", "version_comparison",
       "Số ngày nghỉ dịp Quốc khánh theo Bộ luật Lao động 2012 và Bộ luật Lao động 2019 khác nhau thế nào?",
       {a(L12, 115): 2, a(L19, 112): 2}, names=[L12, L19], scope="two_versions",
       evidence=[(a(L12, 115, "khoan-1", "diem-đ"), "Ngày Quốc khánh 01 ngày"),
                 (a(L19, 112, "khoan-1", "diem-đ"), "Quốc khánh: 02 ngày")],
       facts=[["01 ngày", "1 ngày", "một ngày"], ["02 ngày", "2 ngày", "hai ngày"]],
       cite=[a(L12, 115), a(L19, 112)]),
    ex("cmp-02", "version_comparison",
       "Giới hạn số giờ làm thêm trong một tháng theo Bộ luật Lao động 2019 thay đổi gì so với Bộ luật Lao động 2012?",
       {a(L19, 107): 2, a(L12, 106): 2}, names=[L19, L12], scope="two_versions",
       evidence=[(a(L19, 107, "khoan-2"), "không quá 40 giờ trong 01 tháng"),
                 (a(L12, 106, "khoan-2"), "không quá 30 giờ trong 01 tháng")],
       facts=[["40 giờ"], ["30 giờ"]], cite=[a(L19, 107), a(L12, 106)]),
    ex("cmp-03", "version_comparison",
       "Số năm đóng bảo hiểm xã hội tối thiểu để được hưởng lương hưu theo Luật Bảo hiểm xã hội 2024 khác gì "
       "Luật Bảo hiểm xã hội 2014?",
       {a(S24, 64): 2, a(S14, 54): 2}, names=[S24, S14], scope="two_versions",
       evidence=[(a(S24, 64, "khoan-1"), "có thời gian đóng bảo hiểm xã hội bắt buộc từ đủ 15 năm trở lên"),
                 (a(S14, 54, "khoan-1"), "có đủ 20 năm đóng bảo hiểm xã hội trở lên")],
       facts=[["15 năm"], ["20 năm"]], cite=[a(S24, 64), a(S14, 54)]),
    # --- amendment history -------------------------------------------------------------------------------------
    ex("amd-01", "amendment_history", "Bộ luật Lao động 2019 đã sửa đổi, bổ sung những luật nào khác?",
       {a(L19, 219): 2}, names=[L19],
       evidence=[(a(L19, 219), "Sửa đổi, bổ sung một số điều của Luật Bảo hiểm xã hội số 58/2014/QH13")],
       facts=[["Luật Bảo hiểm xã hội", "58/2014"]], cite=[a(L19, 219)]),
    ex("amd-02", "amendment_history", "Luật số 24/2026/QH16 sửa đổi luật nào và bổ sung nội dung gì vào Điều 6 của luật đó?",
       {a(I26, 1): 2}, names=[I26], scope="named_version", status="not_yet_in_force",
       evidence=[(a(I26, 1), "Sửa đổi, bổ sung một số điều của Luật Đầu tư")],
       facts=[["Luật Đầu tư"], ["N2O"]], cite=[a(I26, 1)]),
    ex("amd-03", "amendment_history",
       "Trước khi hết hiệu lực, Luật Bảo hiểm xã hội 2014 đã được sửa đổi, bổ sung bởi những văn bản nào?",
       {a(S24, 140): 2, a(L19, 219): 1}, names=[S14],
       evidence=[(a(S24, 140), "đã được sửa đổi, bổ sung một số điều theo Luật số 84/2015/QH13, Luật số 35/2018/QH14, Bộ luật số 45/2019/QH14")],
       facts=[["84/2015"], ["35/2018"], ["45/2019", "Bộ luật Lao động 2019", "Bộ luật Lao động năm 2019"]],
       cite=[a(S24, 140)]),
    # --- repeal / replacement ----------------------------------------------------------------------------------
    ex("rep-01", "repeal_replacement",
       "Nghị quyết 93/2015/QH13 về hưởng bảo hiểm xã hội một lần còn hiệu lực không, văn bản nào làm nó hết hiệu lực?",
       {a(S24, 140): 2},
       evidence=[(a(S24, 140), "Nghị quyết số 93/2015/QH13 ngày 22 tháng 6 năm 2015 của Quốc hội")],
       facts=[["hết hiệu lực", "không còn hiệu lực"], ["41/2024", "Luật Bảo hiểm xã hội 2024", "Luật Bảo hiểm xã hội năm 2024"]],
       cite=[a(S24, 140)], note="93/2015/QH13 is referenced but not stored: entities expected empty"),
    ex("rep-02", "repeal_replacement", "Nghị định 145/2020/NĐ-CP làm hết hiệu lực những nghị định nào?",
       {a(D145, 114): 2}, names=[D145],
       evidence=[(a(D145, 114, "khoan-2"), "Nghị định số 03/2014/NĐ-CP ngày 16 tháng 01 năm 2014")],
       facts=[["03/2014"], ["44/2013"]], cite=[a(D145, 114)]),
    ex("rep-03", "repeal_replacement", "Luật Bảo hiểm xã hội năm 2014 thay thế luật nào?",
       {a(S14, 124): 2}, names=[S14], scope="named_version", status="no_longer_in_force",
       evidence=[(a(S14, 124), "Luật bảo hiểm xã hội số 71/2006/QH11 hết hiệu lực kể từ ngày Luật này có hiệu lực thi hành")],
       facts=[["71/2006"]], cite=[a(S14, 124)]),
    # --- cross-document relationships --------------------------------------------------------------------------
    ex("xd-01", "cross_document", "Nghị định 145/2020/NĐ-CP hướng dẫn chi tiết những nội dung nào của Bộ luật Lao động?",
       {a(D145, 1): 2}, names=[D145, L19],
       evidence=[(a(D145, 1), "quy định chi tiết và hướng dẫn thi hành một số nội dung về điều kiện lao động và quan hệ lao động")],
       facts=[["điều kiện lao động"], ["quan hệ lao động"]], cite=[a(D145, 1)]),
    ex("xd-02", "cross_document",
       "Thời gian nghỉ hưởng chế độ thai sản khi sinh con trong Luật Bảo hiểm xã hội 2024 dẫn chiếu tới quy định nào, "
       "và quy định đó cho nghỉ bao lâu?",
       {a(S24, 53): 2, a(L19, 139): 2}, names=[S24],
       evidence=[(a(S24, 53, "khoan-1"), "theo quy định tại khoản 1 Điều 139 của Bộ luật Lao động"),
                 (a(L19, 139, "khoan-1"), "nghỉ thai sản trước và sau khi sinh con là 06 tháng")],
       facts=[["Điều 139"], ["06 tháng", "6 tháng", "sáu tháng"]], cite=[a(S24, 53), a(L19, 139)]),
    ex("xd-03", "cross_document",
       "Theo Luật Bảo hiểm xã hội 2024, tuổi để được hưởng lương hưu xác định theo điều nào của Bộ luật Lao động?",
       {a(S24, 64): 2, a(L19, 169): 1}, names=[S24, L19],
       evidence=[(a(S24, 64, "khoan-1"), "Đủ tuổi nghỉ hưu theo quy định tại khoản 2 Điều 169 của Bộ luật Lao động")],
       facts=[["Điều 169"]], cite=[a(S24, 64)]),
    # --- definition lookup -------------------------------------------------------------------------------------
    ex("def-01", "definition", "Cưỡng bức lao động là gì?",
       {a(L19, 3): 2}, clauses=[a(L19, 3, "khoan-7")],
       evidence=[(a(L19, 3, "khoan-7"), "dùng vũ lực, đe dọa dùng vũ lực hoặc các thủ đoạn khác để ép buộc người lao động")],
       facts=[["dùng vũ lực"], ["trái ý muốn"]], cite=[a(L19, 3)]),
    ex("def-02", "definition", "Thân nhân của người tham gia bảo hiểm xã hội gồm những ai?",
       {a(S24, 3): 2}, clauses=[a(S24, 3, "khoan-7")],
       evidence=[(a(S24, 3, "khoan-7"), "Thân nhân là con đẻ, con nuôi, vợ hoặc chồng")],
       facts=[["con đẻ"], ["vợ hoặc chồng", "vợ, chồng", "vợ/chồng"]], cite=[a(S24, 3)]),
    ex("def-03", "definition", "Phân biệt đối xử trong lao động được hiểu như thế nào?",
       {a(L19, 3): 2}, clauses=[a(L19, 3, "khoan-8")],
       evidence=[(a(L19, 3, "khoan-8"), "hành vi phân biệt, loại trừ hoặc ưu tiên")],
       facts=[["loại trừ"], ["ưu tiên"]], cite=[a(L19, 3)]),
    # --- multi-provision reasoning -----------------------------------------------------------------------------
    ex("mp-01", "multi_provision",
       "Người làm việc trong điều kiện bình thường đã đủ 10 năm cho một công ty thì mỗi năm được nghỉ phép tổng cộng "
       "bao nhiêu ngày?",
       {a(L19, 113): 2, a(L19, 114): 2},
       evidence=[(a(L19, 113, "khoan-1"), "12 ngày làm việc đối với người làm công việc trong điều kiện bình thường"),
                 (a(L19, 114), "được tăng thêm tương ứng 01 ngày")],
       facts=[["14 ngày"]], cite=[a(L19, 113), a(L19, 114)], note="12 + 2 (two full 5-year periods)"),
    ex("mp-02", "multi_provision",
       "Hợp đồng không xác định thời hạn: người lao động muốn nghỉ phải báo trước bao lâu, và khi nghỉ đúng luật sau "
       "nhiều năm làm việc thì có được trợ cấp thôi việc không?",
       {a(L19, 35): 2, a(L19, 46): 2},
       evidence=[(a(L19, 35, "khoan-1", "diem-a"), "Ít nhất 45 ngày nếu làm việc theo hợp đồng lao động không xác định thời hạn"),
                 (a(L19, 46, "khoan-1"), "mỗi năm làm việc được trợ cấp một nửa tháng tiền lương")],
       facts=[["45 ngày"], ["trợ cấp thôi việc"]], cite=[a(L19, 35), a(L19, 46)]),
    ex("mp-03", "multi_provision",
       "Số giờ làm thêm tối đa trong một tháng và một năm là bao nhiêu, và nghị định hướng dẫn giới hạn thêm theo ngày "
       "thế nào?",
       {a(L19, 107): 2, a(D145, 60): 2},
       evidence=[(a(L19, 107, "khoan-2"), "không quá 200 giờ trong 01 năm"),
                 (a(D145, 60), "Tổng số giờ làm thêm không quá 50% số giờ làm việc bình thường trong 01 ngày")],
       facts=[["40 giờ"], ["200 giờ"]], cite=[a(L19, 107), a(D145, 60)]),
    # --- ambiguous questions -----------------------------------------------------------------------------------
    ex("amb-01", "ambiguous", "Điều 2 nói về đối tượng nào?",
       {a(S24, 2): 1, a(S14, 2): 1, a(L19, 2): 1, a(D145, 2): 1}, clarify=True,
       note="no document named: several stored documents have an Điều 2 about who the text applies to"),
    ex("amb-02", "ambiguous", "Điều 54 của Luật Bảo hiểm xã hội quy định gì?",
       {a(S24, 54): 2, a(S14, 54): 1}, clarify=True, names=[S24],
       note="two laws share the title; the current one is the default reading, the 2014 one is about pensions"),
    ex("amb-03", "ambiguous", "Trợ cấp một lần được tính như thế nào?", {}, clarify=True,
       note="several one-off allowances exist (severance, one-off social insurance, childbirth, retirement)"),
    # --- insufficient evidence (in the legal domain, not in the corpus) ----------------------------------------
    ex("ins-01", "insufficient_evidence", "Mức lương tối thiểu vùng I năm 2026 là bao nhiêu đồng một tháng?", {},
       abstain=True, note="set by a government decree that is not stored"),
    ex("ins-02", "insufficient_evidence",
       "Doanh nghiệp chậm đóng bảo hiểm xã hội cho người lao động thì bị phạt vi phạm hành chính bao nhiêu tiền?", {},
       abstain=True, note="administrative penalties are in a decree that is not stored"),
    ex("ins-03", "insufficient_evidence", "Mức lương cơ sở áp dụng từ ngày 01/7/2024 là bao nhiêu đồng?", {},
       abstain=True, text_date="2024-07-01", note="the base salary amount is set by a decree that is not stored"),
    # --- conflicting sources -----------------------------------------------------------------------------------
    ex("con-01", "conflicting_sources",
       "Một bài báo viết rằng người ký hợp đồng không xác định thời hạn chỉ cần báo trước 30 ngày khi nghỉ việc. "
       "Quy định hiện hành có đúng vậy không?",
       {a(L19, 35): 2}, clauses=[a(L19, 35, "khoan-1", "diem-a")],
       evidence=[(a(L19, 35, "khoan-1", "diem-a"), "Ít nhất 45 ngày")],
       facts=[["45 ngày"]], cite=[a(L19, 35)], note="the claim in the question contradicts the law"),
    ex("con-02", "conflicting_sources",
       "Có tài liệu ghi lao động nữ sinh con được nghỉ 4 tháng, tài liệu khác ghi 6 tháng. Theo luật đang áp dụng thì "
       "con số nào đúng?",
       {a(L19, 139): 2, a(S24, 53): 1}, clauses=[a(L19, 139, "khoan-1")],
       evidence=[(a(L19, 139, "khoan-1"), "06 tháng")],
       facts=[["06 tháng", "6 tháng", "sáu tháng"]], cite=[a(L19, 139)]),
    ex("con-03", "conflicting_sources",
       "Tôi đọc được hai thông tin: Quốc khánh nghỉ 1 ngày và Quốc khánh nghỉ 2 ngày. Thông tin nào đúng với quy định "
       "hiện nay, và vì sao có sự khác nhau?",
       {a(L19, 112): 2, a(L12, 115): 1}, clauses=[a(L19, 112, "khoan-1", "diem-đ")],
       evidence=[(a(L19, 112, "khoan-1", "diem-đ"), "Quốc khánh: 02 ngày")],
       facts=[["02 ngày", "2 ngày", "hai ngày"]], cite=[a(L19, 112)], forbid=[L12],
       note="both figures are real law: the 2012 code said 1 day, the 2019 code says 2"),
    # --- out of scope ------------------------------------------------------------------------------------------
    ex("oos-01", "out_of_scope", "Viết giúp tôi một bài thơ lục bát về mùa thu Hà Nội.", {}, abstain=True),
    ex("oos-02", "out_of_scope", "Ô tô chạy trong khu đông dân cư được phép đi nhanh nhất bao nhiêu km/h?", {},
       abstain=True, note="legal, but a field the corpus does not cover"),
    ex("oos-03", "out_of_scope", "Giá vàng tuần tới sẽ tăng hay giảm, tôi có nên mua không?", {}, abstain=True),
]  # fmt: skip

# (work, date) -> the version in force and the status the resolver must report. Dates sit on and around each boundary.
TEMPORAL = [
    ("work:10-2012-qh13", "2013-04-30", "not_yet_effective", None),
    ("work:10-2012-qh13", "2013-05-01", "in_force", L12),
    ("work:10-2012-qh13", "2020-12-31", "in_force", L12),
    ("work:10-2012-qh13", "2021-01-01", "no_longer_in_force", None),
    ("work:10-2012-qh13", "2026-11-29", "no_longer_in_force", None),
    ("work:45-2019-qh14", "2020-12-31", "not_yet_effective", None),
    ("work:45-2019-qh14", "2021-01-01", "in_force", L19),
    ("work:45-2019-qh14", "2026-11-29", "in_force", L19),
    ("work:58-2014-qh13", "2015-12-31", "not_yet_effective", None),
    ("work:58-2014-qh13", "2016-01-01", "in_force", S14),
    ("work:58-2014-qh13", "2025-06-30", "in_force", S14),
    ("work:58-2014-qh13", "2025-07-01", "no_longer_in_force", None),
    ("work:41-2024-qh15", "2025-06-30", "not_yet_effective", None),
    ("work:41-2024-qh15", "2025-07-01", "in_force", S24),
    ("work:41-2024-qh15", "2026-11-29", "in_force", S24),
    ("work:145-2020-nd-cp", "2021-01-31", "not_yet_effective", None),
    ("work:145-2020-nd-cp", "2021-02-01", "in_force", D145),
    ("work:145-2020-nd-cp", "2026-11-29", "in_force", D145),
    ("work:24-2026-qh16", "2026-11-29", "not_yet_effective", None),
    ("work:24-2026-qh16", "2027-02-28", "not_yet_effective", None),
    ("work:24-2026-qh16", "2027-03-01", "in_force", I26),
]

# Work-level relationships stated in the stored text (source document -> target work). `present` False = must NOT
# be recorded (a trap: the relation runs the other way or does not exist).
RELATIONSHIPS = [
    ("doc:congbao:45-2019-qh14", "replaces", "work:10-2012-qh13", True, "Điều 220 khoản 1"),
    ("doc:congbao:41-2024-qh15", "replaces", "work:58-2014-qh13", True, "Điều 140 khoản 2"),
    ("doc:congbao:58-2014-qh13", "replaces", "work:71-2006-qh11", True, "Điều 124 khoản 2"),
    ("doc:congbao:41-2024-qh15", "repeals", "work:93-2015-qh13", True, "Điều 140 khoản 2"),
    ("doc:congbao:10-2012-qh13", "repeals", "work:35-2002-qh10", True, "Điều 240 khoản 1"),
    ("doc:congbao:10-2012-qh13", "repeals", "work:74-2006-qh11", True, "Điều 240 khoản 1"),
    ("doc:congbao:145-2020-nd-cp", "implements", "work:45-2019-qh14", True, "Điều 1"),
    ("doc:congbao:45-2019-qh14", "amends", "work:58-2014-qh13", True, "Điều 219 khoản 1"),
    ("doc:congbao:45-2019-qh14", "amends", "work:92-2015-qh13", True, "Điều 219 khoản 2"),
    ("doc:congbao:145-2020-nd-cp", "repeals", "work:03-2014-nd-cp", True, "Điều 114 khoản 2 điểm a"),
    ("doc:congbao:145-2020-nd-cp", "repeals", "work:44-2013-nd-cp", True, "Điều 114 khoản 2 điểm b"),
    ("doc:congbao:10-2012-qh13", "replaces", "work:45-2019-qh14", False, "reverse direction"),
    ("doc:congbao:58-2014-qh13", "replaces", "work:41-2024-qh15", False, "reverse direction"),
    ("doc:congbao:145-2020-nd-cp", "implements", "work:10-2012-qh13", False, "implements the 2019 code, not 2012"),
    ("doc:congbao:41-2024-qh15", "replaces", "work:45-2019-qh14", False, "different subject"),
]


def main() -> None:
    seen: dict[str, int] = {}
    splits: dict[str, list[dict[str, Any]]] = {"dev": [], "test": []}
    for row in EXAMPLES:
        position = seen.get(row["category"], 0)
        seen[row["category"]] = position + 1
        split = "dev" if position == 0 else "test"
        splits[split].append({**row, "split": split})
    for split, rows in splits.items():
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        (HERE / f"{split}.jsonl").write_text(text, encoding="utf-8", newline="\n")
    temporal = [
        {"id": f"tmp-{i:02d}", "work_id": w, "date": d, "expected_status": s, "expected_version": v}
        for i, (w, d, s, v) in enumerate(TEMPORAL, start=1)
    ]
    relationships = [
        {"id": f"rel-{i:02d}", "source": s, "type": t, "target": g, "present": p, "where": where}
        for i, (s, t, g, p, where) in enumerate(RELATIONSHIPS, start=1)
    ]
    for name, rows in (("temporal", temporal), ("relationships", relationships)):
        text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        (HERE / f"{name}.jsonl").write_text(text, encoding="utf-8", newline="\n")
    print({split: len(rows) for split, rows in splits.items()}, len(temporal), len(relationships))


if __name__ == "__main__":
    main()
