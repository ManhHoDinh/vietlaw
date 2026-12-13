"""M6 pure pieces: retry policy, failure classes, parse completeness, provision diff, idempotency keys,
the state machine table and the directory adapter."""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from vietlaw.db.enums import ChangeClass, UpdateJobStatus, WorkflowStage
from vietlaw.ingest.extract import MediaType
from vietlaw.ingest.parser import parse_legal_text
from vietlaw.ingest.service import RawInput, RawPart
from vietlaw.sources.adapters import AdapterError, DirectoryAdapter
from vietlaw.update.changes import ProvisionText, diff_provisions, provisions_of_parsed, summarize_levels
from vietlaw.update.parsing import parse_report
from vietlaw.update.retry import PermanentError, RetryPolicy, TransientError, is_transient
from vietlaw.update.scenarios import LAW_OLD, LAW_REPLACING, NOT_A_LAW
from vietlaw.update.workflow import STAGE_ORDER, STATUS_AFTER, TERMINAL, TRANSITIONS, SourceEvent

S = UpdateJobStatus


# -- retry -------------------------------------------------------------------------------------------------


def test_backoff_grows_is_bounded_and_deterministic() -> None:
    policy = RetryPolicy(max_attempts=6, base_delay=1.0, factor=2.0, max_delay=5.0, jitter=0.1)
    delays = policy.schedule("job-key")
    assert len(delays) == 5  # one wait between each pair of attempts
    assert delays[0] >= 1.0 and delays[1] >= 2.0 and all(d <= 5.0 for d in delays)
    assert delays == policy.schedule("job-key")  # same key, same delays: replayable
    assert delays != policy.schedule("other-job")  # jitter spreads different jobs apart
    with pytest.raises(ValueError, match="invalid retry policy"):
        RetryPolicy(max_attempts=0)


def test_failures_are_classified_transient_or_permanent() -> None:
    request = httpx.Request("GET", "https://example.test")
    assert is_transient(ConnectionError("down")) and is_transient(TimeoutError()) and is_transient(TransientError())
    assert is_transient(httpx.ConnectError("refused", request=request))
    assert is_transient(httpx.HTTPStatusError("busy", request=request, response=httpx.Response(503)))
    assert is_transient(httpx.HTTPStatusError("slow down", request=request, response=httpx.Response(429)))
    assert not is_transient(httpx.HTTPStatusError("gone", request=request, response=httpx.Response(404)))
    assert not is_transient(PermanentError("no articles", code="parse_failed"))
    assert not is_transient(ValueError("a bug is not retried"))


# -- parse completeness ------------------------------------------------------------------------------------


def test_parse_report_counts_structure_and_full_coverage() -> None:
    report = parse_report(LAW_REPLACING, parse_legal_text(LAW_REPLACING))
    assert report.ok and report.coverage == 1.0
    assert report.structure["chapters"] == 1 and report.structure["articles"] == 2
    assert report.structure["clauses"] == 4 and report.structure["preamble"] == 1


def test_parse_report_refuses_text_without_articles() -> None:
    report = parse_report(NOT_A_LAW, parse_legal_text(NOT_A_LAW))
    assert not report.ok and "no article" in report.errors[0]


def test_parse_report_detects_dropped_content() -> None:
    parsed = parse_legal_text(LAW_OLD)
    article = parsed.articles()[0]
    article.lines.clear()  # simulate a parser that loses an article's body
    report = parse_report(LAW_OLD, parsed)
    assert not report.ok and report.coverage < 0.98 and "silently drop" in report.errors[-1]


# -- provision diff ----------------------------------------------------------------------------------------


def _p(text: str, kind: str = "article") -> ProvisionText:
    return ProvisionText(f"h:{text}", text, kind)


def test_missing_provision_is_unknown_unless_an_amendment_repeals_it() -> None:
    old = {"dieu-1": _p("a"), "dieu-2": _p("b"), "dieu-3": _p("c"), "dieu-3/khoan-1": _p("c1", "clause")}
    new = {"dieu-1": _p("a"), "dieu-2": _p("b changed"), "dieu-4": _p("d")}
    diff = diff_provisions(old, new)
    classes = {item["path"]: item["class"] for item in diff.items}
    assert classes == {"dieu-1": "unchanged", "dieu-2": "modified", "dieu-3": "unknown",
                       "dieu-3/khoan-1": "unknown", "dieu-4": "new"}  # fmt: skip
    repealed = diff_provisions(old, new, repealed_paths={"dieu-3"})
    assert {i["path"] for i in repealed.items if i["class"] == ChangeClass.REPEALED.value} == {
        "dieu-3", "dieu-3/khoan-1",
    }  # fmt: skip
    assert diff.counts == {"new": 1, "modified": 1, "unchanged": 1, "unknown": 2}


def test_renumbered_article_is_reported_as_moved() -> None:
    old = {"dieu-5": _p("same text"), "dieu-6": _p("other")}
    new = {"dieu-6": _p("same text"), "dieu-7": _p("other")}
    moved = diff_provisions(old, new).moved
    assert {"from": "dieu-5", "to": "dieu-6"} in moved and {"from": "dieu-6", "to": "dieu-7"} in moved


def test_parsed_provisions_hash_like_ingestion() -> None:
    provisions = provisions_of_parsed(parse_legal_text(LAW_OLD))
    assert set(provisions) == {"chuong-i", "dieu-1", "dieu-2"}  # the preamble is not a provision to diff
    assert provisions["chuong-i"].text.startswith("Chương I")


def test_levels_summary() -> None:
    change_set: dict[str, Any] = {
        "source": {"class": "new"}, "document": {"class": "new"}, "metadata": {"class": "unchanged"},
        "versions": [{"class": "new"}, {"class": "replaced"}],
        "provision_changes": [{"counts": {"modified": 2, "unchanged": 1}, "structure": {"moved": []}}],
    }  # fmt: skip
    assert summarize_levels(change_set) == {
        "source": "new", "document": "new", "metadata": "unchanged", "version": "replaced",
        "provision": "modified", "structure": "unchanged",
    }  # fmt: skip


# -- idempotency keys --------------------------------------------------------------------------------------


def _raw(text: str, *, name: str = "a.txt", hints: dict[str, str] | None = None) -> RawInput:
    return RawInput("manual", [RawPart(text.encode(), MediaType.TEXT, name)], hints=hints or {})


def test_idempotency_key_depends_on_source_identifier_content_and_metadata() -> None:
    key = SourceEvent.from_raw(_raw(LAW_OLD)).idempotency_key()
    assert key == SourceEvent.from_raw(_raw(LAW_OLD)).idempotency_key()
    assert key != SourceEvent.from_raw(_raw(LAW_OLD + " ")).idempotency_key()  # new bytes
    assert key != SourceEvent.from_raw(_raw(LAW_OLD, name="b.txt")).idempotency_key()  # another record
    assert key != SourceEvent.from_raw(_raw(LAW_OLD, hints={"title": "x"})).idempotency_key()  # new metadata


# -- the state machine table -------------------------------------------------------------------------------


def test_transitions_table_is_complete_and_terminal_states_are_final() -> None:
    assert set(TRANSITIONS) >= set(S) - {S.IDENTIFIED}  # IDENTIFIED is a legacy status no new job reaches
    for status in TERMINAL - {S.RELEASED}:
        assert TRANSITIONS[status] == frozenset(), status
    assert TRANSITIONS[S.RELEASED] == frozenset({S.ROLLED_BACK})  # the only way out of production is a rollback
    assert S.RELEASED not in TRANSITIONS[S.EVALUATED]  # no publication without approval
    chain = [S.QUEUED, *(STATUS_AFTER[stage] for stage in STAGE_ORDER)]
    for before, after in itertools.pairwise(chain):
        assert after in TRANSITIONS[before], (before, after)
    assert STAGE_ORDER[0] is WorkflowStage.DISCOVER and STAGE_ORDER[-1] is WorkflowStage.EVALUATE


# -- directory adapter -------------------------------------------------------------------------------------


def test_directory_adapter_lists_files_with_metadata_and_fetches_bytes(tmp_path: Path) -> None:
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "luat.txt").write_bytes(LAW_OLD.encode())
    (tmp_path / "sub" / "luat.txt.meta.json").write_text(json.dumps({"effective_date": "01/01/2011"}), encoding="utf-8")
    (tmp_path / "notes.xyz").write_text("ignored", encoding="utf-8")
    adapter = DirectoryAdapter("inbox", tmp_path)
    [item] = adapter.discover()
    assert adapter.complete_listing and item.identifier == "sub/luat.txt"
    assert item.metadata == {"effective_date": "01/01/2011"} and item.version_tag
    fetched = adapter.fetch(item)
    assert fetched.raw.parts[0].data == LAW_OLD.encode() and fetched.raw.hints == item.metadata
    with pytest.raises(AdapterError):
        adapter.fetch(type(item)("inbox", "../outside.txt", None))
    with pytest.raises(AdapterError):
        DirectoryAdapter("inbox", tmp_path / "missing")
