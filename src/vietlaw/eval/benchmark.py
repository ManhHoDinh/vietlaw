"""The versioned benchmark (M7): one manifest that names every evaluation file, its hash and how exposed it is.

A benchmark is only worth something if three things can be shown:

1. **What exactly was measured.** ``manifest.json`` pins each file by SHA-256. A run records the manifest hash; a
   file edited after freezing fails ``verify`` instead of quietly changing every number.
2. **That the gold is right.** ``validate_against_store`` checks every gold id exists and every expected quote is
   verbatim in the stored text.
3. **That the system has not seen the answers.** Each file has an ``exposure``: ``dev`` (looked at freely, used for
   tuning), ``test`` (held out; every run on it is counted in the manifest) or ``gold`` (labelled facts with no
   tunable system behind them). ``contamination_report`` finds questions repeated across files.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any, Literal

import sqlalchemy as sa
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from vietlaw.db import models as m

ROOT = Path(__file__).resolve().parents[3]
BENCHMARK_DIR = ROOT / "eval" / "benchmark_v3"
MANIFEST = "manifest.json"
NAME, VERSION = "vietlaw-bench", "3.0.0"
REFERENCE_DATE = dt.date(2026, 11, 29)  # "today" for questions without a date, so results do not drift

CATEGORIES = (
    "exact_citation", "semantic_search", "current_status", "historical_as_of", "version_comparison",
    "amendment_history", "repeal_replacement", "cross_document", "definition", "multi_provision", "ambiguous",
    "insufficient_evidence", "conflicting_sources", "out_of_scope",
)  # fmt: skip

# Files that make up the benchmark. `role` says which suite reads the file. Older sets stay as they are (their
# numbers are already published) and are registered here so they are pinned too.
FILES: dict[str, dict[str, str]] = {
    "eval/benchmark_v3/dev.jsonl": {"role": "end_to_end", "exposure": "dev"},
    "eval/benchmark_v3/test.jsonl": {"role": "end_to_end", "exposure": "test"},
    "eval/benchmark_v3/temporal.jsonl": {"role": "temporal", "exposure": "gold"},
    "eval/benchmark_v3/relationships.jsonl": {"role": "relationships", "exposure": "gold"},
    "eval/citations/gold.jsonl": {"role": "citation_resolution", "exposure": "gold"},
    "eval/retrieval_v2/dev.jsonl": {"role": "retrieval", "exposure": "dev"},
    "eval/retrieval_v2/test.jsonl": {"role": "retrieval", "exposure": "test"},
    "eval/retrieval_v2/change_v2.jsonl": {"role": "retrieval", "exposure": "dev"},
    "eval/benchmark_v1_dev.jsonl": {"role": "agent_v1", "exposure": "dev"},
    "eval/benchmark_v1_test.jsonl": {"role": "agent_v1", "exposure": "dev"},  # used to guide fixes in M7 (v1)
    "eval/alignment_gold_v0.jsonl": {"role": "alignment", "exposure": "gold"},
    "eval/retrieval_smoke_v0.jsonl": {"role": "retrieval_gate", "exposure": "dev"},
    "eval/agent_demo_v0.jsonl": {"role": "agent_gate", "exposure": "dev"},
}


class TemporalExpectation(BaseModel):
    basis: Literal["current", "as_of", "date_in_question", "named_version", "two_versions"] = "current"
    date: dt.date | None = None
    top_status: str | None = None  # status the best retrieval result must carry, when the case fixes one


class EvidenceExpectation(BaseModel):
    provision_id: str
    quote: str


class CitationRequirements(BaseModel):
    must_cite: list[str] = Field(default_factory=list[str])
    must_not_cite_as_applicable: list[str] = Field(default_factory=list[str])


class Example(BaseModel):
    """One benchmark question with everything a correct answer needs (the fields the M7 brief lists)."""

    id: str
    split: Literal["dev", "test"]
    category: str
    query: str
    as_of: dt.date | None = None
    text_date: dt.date | None = None  # the date written in the question: ground truth, never passed to the system
    expected_entities: list[str] = Field(default_factory=list[str])
    expected_documents: list[str] = Field(default_factory=list[str])
    expected_versions: list[str] = Field(default_factory=list[str])
    expected_provisions: dict[str, int] = Field(default_factory=dict[str, int])
    expected_clauses: list[str] = Field(default_factory=list[str])
    expected_temporal_scope: TemporalExpectation = Field(default_factory=TemporalExpectation)
    expected_evidence: list[EvidenceExpectation] = Field(default_factory=list[EvidenceExpectation])
    expected_answer_facts: list[list[str]] = Field(default_factory=list[list[str]])
    citation_requirements: CitationRequirements = Field(default_factory=CitationRequirements)
    expected_abstention: bool = False
    expected_clarification: bool = False
    expect_status: list[str] = Field(default_factory=list[str])
    note: str | None = None

    @property
    def truth_date(self) -> dt.date:
        return self.as_of or self.text_date or REFERENCE_DATE


def sha256(path: Path) -> str:
    """Hash of the file's bytes with line endings normalised, so a checkout on Windows hashes the same."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_examples(split: str | None = None, *, directory: Path = BENCHMARK_DIR) -> list[Example]:
    """The end-to-end examples of one split, or of both. Raises on a malformed row or a duplicate id."""
    rows: list[Example] = []
    for name in ("dev", "test") if split is None else (split,):
        rows.extend(Example.model_validate(row) for row in read_jsonl(directory / f"{name}.jsonl"))
    duplicates = [key for key, count in Counter(row.id for row in rows).items() if count > 1]
    if duplicates:
        raise ValueError(f"duplicate example ids: {duplicates}")
    unknown = sorted({row.category for row in rows} - set(CATEGORIES))
    if unknown:
        raise ValueError(f"unknown categories: {unknown}")
    return rows


def build_manifest(root: Path = ROOT, *, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    files: dict[str, Any] = {}
    for relative, info in FILES.items():
        path = root / relative
        if not path.is_file():
            continue
        rows = read_jsonl(path)
        categories = Counter(str(row.get("category") or row.get("use_case") or "") for row in rows)
        files[relative] = {
            **info,
            "sha256": sha256(path),
            "rows": len(rows),
            "categories": {k: v for k, v in sorted(categories.items()) if k},
        }
    old = previous or {}
    return {
        "name": NAME,
        "version": VERSION,
        "created": old.get("created") or dt.date.today().isoformat(),
        "reference_date": REFERENCE_DATE.isoformat(),
        "files": files,
        # Appended by `record_test_run`: a held-out split that has been run many times is no longer held out.
        "test_runs": old.get("test_runs", []),
    }


def manifest_path(directory: Path = BENCHMARK_DIR) -> Path:
    return directory / MANIFEST


def load_manifest(directory: Path = BENCHMARK_DIR) -> dict[str, Any]:
    return json.loads(manifest_path(directory).read_text(encoding="utf-8"))


def freeze(root: Path = ROOT, directory: Path = BENCHMARK_DIR) -> dict[str, Any]:
    """Write the manifest from the files on disk, keeping the creation date and the test-run log."""
    path = manifest_path(directory)
    previous = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    manifest = build_manifest(root, previous=previous)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return manifest


def manifest_digest(manifest: dict[str, Any]) -> str:
    """One short hash for the whole benchmark content (file hashes only; the run log does not change it)."""
    body = json.dumps({k: v["sha256"] for k, v in sorted(manifest["files"].items())}, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()[:16]


def verify(root: Path = ROOT, directory: Path = BENCHMARK_DIR) -> list[str]:
    """Problems that make a run meaningless: a pinned file is missing or differs from the manifest."""
    manifest = load_manifest(directory)
    problems: list[str] = []
    for relative, info in manifest["files"].items():
        path = root / relative
        if not path.is_file():
            problems.append(f"{relative}: missing")
        elif sha256(path) != info["sha256"]:
            problems.append(f"{relative}: content differs from the frozen manifest (re-freeze as a new version)")
    return problems


def record_test_run(purpose: str, result_file: str, *, directory: Path = BENCHMARK_DIR) -> int:
    """Log one run on a held-out split. Returns how many runs the test split has now had."""
    manifest = load_manifest(directory)
    manifest["test_runs"].append(
        {"at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "purpose": purpose, "result": result_file}
    )
    manifest_path(directory).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    return len(manifest["test_runs"])


def _key(text: str) -> str:
    plain = "".join(c for c in unicodedata.normalize("NFD", text.casefold()) if unicodedata.category(c) != "Mn")
    return " ".join(re.findall(r"[a-z0-9đ]+", plain))


def contamination_report(root: Path = ROOT, *, threshold: float = 0.8) -> list[dict[str, Any]]:
    """Questions that appear, exactly or nearly (token Jaccard >= threshold), in more than one benchmark file.

    A held-out question that also sits in a tuning file is not held out. This check runs in the test suite.
    """
    seen: list[tuple[str, str, str, frozenset[str]]] = []
    for relative in FILES:
        path = root / relative
        if not path.is_file():
            continue
        for row in read_jsonl(path):
            question = row.get("query") or row.get("question")
            if question:
                key = _key(str(question))
                seen.append((relative, str(row.get("id")), key, frozenset(key.split())))
    clashes: list[dict[str, Any]] = []
    for i, (file_a, id_a, key_a, tokens_a) in enumerate(seen):
        for file_b, id_b, key_b, tokens_b in seen[i + 1 :]:
            if file_a == file_b:
                continue
            union = len(tokens_a | tokens_b)
            overlap = len(tokens_a & tokens_b) / union if union else 0.0
            if key_a == key_b or overlap >= threshold:
                clashes.append({"a": f"{file_a}:{id_a}", "b": f"{file_b}:{id_b}", "jaccard": round(overlap, 2)})
    return clashes


def _squash(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", text)).strip()


def validate_against_store(session: Session, examples: list[Example]) -> list[str]:
    """Gold that does not match the stored corpus: unknown ids, quotes that are not verbatim, bad windows."""
    problems: list[str] = []
    works = set(session.scalars(sa.select(m.LegalWork.id)))
    versions = {
        vid: (start, end)
        for vid, start, end in session.execute(
            sa.select(m.LegalVersion.id, m.LegalVersion.valid_from, m.LegalVersion.valid_to)
        )
    }
    for example in examples:
        ids = [*example.expected_provisions, *example.expected_clauses, *example.citation_requirements.must_cite]
        for provision_id in dict.fromkeys(ids):
            if session.get(m.LegalProvision, provision_id) is None:
                problems.append(f"{example.id}: no provision {provision_id}")
        for work_id in example.expected_entities:
            if work_id not in works:
                problems.append(f"{example.id}: no work {work_id}")
        for version_id in [*example.expected_versions, *example.citation_requirements.must_not_cite_as_applicable]:
            if version_id not in versions:
                problems.append(f"{example.id}: no version {version_id}")
        for item in example.expected_evidence:
            provision = session.get(m.LegalProvision, item.provision_id)
            if provision is None:
                problems.append(f"{example.id}: evidence provision {item.provision_id} not stored")
            elif _squash(item.quote) not in _squash(provision.exact_text):
                problems.append(f"{example.id}: quote not verbatim in {item.provision_id}: {item.quote[:50]!r}")
        if example.expected_abstention and (example.expected_provisions or example.expected_answer_facts):
            problems.append(f"{example.id}: expects abstention but lists gold provisions or facts")
        if not example.expected_abstention and not example.expected_clarification and not example.expected_provisions:
            problems.append(f"{example.id}: answerable but has no gold provision")
    return problems


def split_summary(examples: list[Example]) -> dict[str, dict[str, int]]:
    table: dict[str, dict[str, int]] = {}
    for example in examples:
        table.setdefault(example.category, {"dev": 0, "test": 0})[example.split] += 1
    return table
