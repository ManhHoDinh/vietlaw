"""Update pipeline benchmark (FR-21): deterministic evaluation of change detection, identity,
version resolution, provision diffing, index consistency, incremental embedding reuse, and rollback.

Runs inside an isolated savepoint / temporary raw store / in-memory Qdrant so it never mutates
production data.
"""

from __future__ import annotations

import datetime as dt
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from qdrant_client import QdrantClient
from sqlalchemy.orm import Session

from vietlaw.config import Settings
from vietlaw.db import models as m
from vietlaw.db.enums import ChangeKind, UpdateJobStatus, VersionStatus
from vietlaw.ingest.extract import MediaType
from vietlaw.ingest.raw_store import RawStore
from vietlaw.ingest.service import RawInput, RawPart
from vietlaw.legal.versions import resolve_version
from vietlaw.retrieval.embedding import HashingEmbedder, Vector
from vietlaw.sources.registry import MANUAL_SOURCE_ID, ensure_default_sources
from vietlaw.update.service import UpdateService


class _CountingEmbedder(HashingEmbedder):
    """Deterministic lightweight embedder for benchmarking update pipeline mechanics."""

    def __init__(self) -> None:
        super().__init__()
        self.embedded_texts = 0

    def encode(self, texts: Sequence[str], *, prompt_name: str) -> list[Vector]:
        if prompt_name == "document":
            self.embedded_texts += len(texts)
        return super().encode(texts, prompt_name=prompt_name)


@dataclass(frozen=True, slots=True)
class UpdateCaseResult:
    name: str
    passed: bool
    detail: str


_LAW_V1 = """QUỐC HỘI
-------
Luật số: 99/2020/QH14

LUẬT THỬ NGHIỆM
Nghị định/Luật mẫu phục vụ đánh giá hệ thống cập nhật.

Điều 1. Phạm vi điều chỉnh
Luật này quy định về thử nghiệm cập nhật văn bản pháp luật.

Điều 2. Quyền và nghĩa vụ
1. Người tham gia có quyền tiếp cận thông tin.
2. Cơ quan quản lý phải công bố công khai.

Điều 3. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2021.
"""

_LAW_V1_CHANGED = _LAW_V1.replace(
    "2. Cơ quan quản lý phải công bố công khai.",
    "2. Cơ quan quản lý phải công bố công khai trong thời hạn 05 ngày.",
)

_LAW_V2 = """QUỐC HỘI
-------
Luật số: 88/2025/QH15

LUẬT THỬ NGHIỆM (MỚI)
Thay thế Luật số 99/2020/QH14.

Điều 1. Phạm vi điều chỉnh
Luật này quy định về thử nghiệm cập nhật văn bản pháp luật.

Điều 2. Quyền và nghĩa vụ mới
1. Người tham gia có quyền tiếp cận thông tin và phản hồi.
2. Cơ quan quản lý phải công bố công khai trong thời hạn 03 ngày.

Điều 3. Hiệu lực thi hành
Luật này có hiệu lực thi hành từ ngày 01 tháng 01 năm 2026.
Luật số 99/2020/QH14 hết hiệu lực kể từ ngày Luật này có hiệu lực.
"""


def run_update_benchmark(session: Session, settings: Settings) -> dict[str, Any]:
    """Run 6 deterministic update-pipeline scenarios inside an isolated savepoint."""
    results: list[UpdateCaseResult] = []
    outer = session.begin_nested()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            bench_settings = Settings(  # pyright: ignore[reportCallIssue]
                _env_file=None,  # pyright: ignore[reportCallIssue]
                qdrant_collection_prefix="bench_chunks",
                qdrant_production_alias="bench_prod",
                update_impact_eval_files=[],
                update_regression_queries=Path(tmp) / "none.jsonl",
            )
            raw_store = RawStore(Path(tmp) / "raw")
            qdrant = QdrantClient(":memory:")
            embedder = _CountingEmbedder()
            ensure_default_sources(session)
            svc = UpdateService(
                session, raw_store, qdrant, embedder, bench_settings, today=dt.date(2026, 2, 1), regression_queries=[]
            )

            # 1. New document propose + approve
            raw1 = RawInput(MANUAL_SOURCE_ID, [RawPart(_LAW_V1.encode("utf-8"), MediaType.TEXT, "law99.txt")])
            job1 = svc.propose(raw1, actor="bench")
            gates_ok = bool((job1.validation_report or {}).get("passed"))
            svc.approve(job1.id, actor="bench", note="approve v1")
            embedded_v1 = embedder.embedded_texts
            results.append(
                UpdateCaseResult(
                    "new_document_propose_and_approve",
                    job1.change_kind is ChangeKind.NEW_DOCUMENT and gates_ok and embedded_v1 > 0,
                    f"change_kind={job1.change_kind}, embedded_chunks={embedded_v1}",
                )
            )

            # 2. Duplicate detection (0 embeddings)
            before_dup = embedder.embedded_texts
            job_dup = svc.propose(raw1, actor="bench")
            results.append(
                UpdateCaseResult(
                    "duplicate_detection_zero_reembed",
                    job_dup.status is UpdateJobStatus.SKIPPED_DUPLICATE
                    and job_dup.change_kind is ChangeKind.DUPLICATE_DOCUMENT
                    and embedder.embedded_texts == before_dup,
                    f"status={job_dup.status.value}, new_embeddings={embedder.embedded_texts - before_dup}",
                )
            )

            # 3. Metadata-only change (0 embeddings)
            raw_meta = RawInput(
                MANUAL_SOURCE_ID,
                [RawPart(_LAW_V1.encode("utf-8"), MediaType.TEXT, "law99.txt")],
                hints={"title": "Updated portal title"},
            )
            before_meta = embedder.embedded_texts
            job_meta = svc.propose(raw_meta, actor="bench")
            results.append(
                UpdateCaseResult(
                    "metadata_only_zero_reembed",
                    job_meta.status is UpdateJobStatus.SKIPPED_DUPLICATE
                    and job_meta.change_kind is ChangeKind.METADATA_ONLY
                    and embedder.embedded_texts == before_meta,
                    f"change_kind={job_meta.change_kind}, new_embeddings={embedder.embedded_texts - before_meta}",
                )
            )

            # 4. Changed provision detection under same document number
            raw_chg = RawInput(
                MANUAL_SOURCE_ID, [RawPart(_LAW_V1_CHANGED.encode("utf-8"), MediaType.TEXT, "law99_fix.txt")]
            )
            job_chg = svc.propose(raw_chg, actor="bench")
            changed_paths = (job_chg.diff or {}).get("changed", [])
            results.append(
                UpdateCaseResult(
                    "changed_provision_detection",
                    job_chg.change_kind is ChangeKind.CHANGED_DOCUMENT
                    and "dieu-2" in changed_paths
                    and "dieu-1" not in changed_paths,
                    f"changed={changed_paths}",
                )
            )

            # 5. Replacing law + incremental embedding reuse + version resolution
            raw2 = RawInput(MANUAL_SOURCE_ID, [RawPart(_LAW_V2.encode("utf-8"), MediaType.TEXT, "law88.txt")])
            job2 = svc.propose(raw2, actor="bench")
            before_v2_approve = embedder.embedded_texts
            svc.approve(job2.id, actor="bench", note="approve v2")
            added_v2 = embedder.embedded_texts - before_v2_approve
            work1 = session.get(m.LegalWork, "work:99-2020-qh14")
            work2 = session.get(m.LegalWork, "work:88-2025-qh15")
            res_2022 = resolve_version(session, work1, dt.date(2022, 1, 1)) if work1 else None
            res_2026 = resolve_version(session, work2, dt.date(2026, 2, 1)) if work2 else None
            results.append(
                UpdateCaseResult(
                    "incremental_index_and_version_resolution",
                    added_v2 > 0
                    and res_2022 is not None
                    and res_2022.version is not None
                    and res_2026 is not None
                    and res_2026.version is not None,
                    f"added_v2_embeddings={added_v2}, 2022={res_2022.status.value if res_2022 else None}, "
                    f"2026={res_2026.status.value if res_2026 else None}",
                )
            )

            # 6. Rollback correctness
            svc.rollback(job2.id, actor="bench", note="rollback v2")
            v2 = session.get(m.LegalVersion, job2.proposed_version_id) if job2.proposed_version_id else None
            results.append(
                UpdateCaseResult(
                    "rollback_restores_state",
                    v2 is not None and v2.status is VersionStatus.DRAFT,
                    f"v2_status={v2.status.value if v2 else None}",
                )
            )
    finally:
        outer.rollback()

    passed = sum(1 for r in results if r.passed)
    return {
        "summary": {
            "total": len(results),
            "passed": passed,
            "pass_rate": round(passed / len(results), 3) if results else 0.0,
        },
        "cases": [{"name": r.name, "passed": r.passed, "detail": r.detail} for r in results],
    }
