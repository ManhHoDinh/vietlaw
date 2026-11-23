"""The evidence ledger: every provision text a tool returned during one agent run.

Citations are only accepted if they point at text that was actually retrieved, so the model cannot cite a
provision it never saw (FR-16, §10.3).
"""

from __future__ import annotations

import datetime as dt
import threading
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    provision_id: str
    version_id: str
    text: str
    label: str
    valid_from: dt.date | None
    valid_to: dt.date | None
    tool: str


@dataclass(slots=True)
class EvidenceLedger:
    records: dict[str, EvidenceRecord] = field(default_factory=dict[str, EvidenceRecord])
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, record: EvidenceRecord) -> None:
        with self._lock:
            existing = self.records.get(record.provision_id)
            # Keep the longest text seen for a provision (a full article beats one chunk of it).
            if existing is None or len(record.text) > len(existing.text):
                self.records[record.provision_id] = record

    def covering(self, provision_id: str) -> list[EvidenceRecord]:
        """Records for this provision or any ancestor/descendant of it in the same version."""
        version, _, path = provision_id.partition("#")
        found: list[EvidenceRecord] = []
        for record in self.records.values():
            other_version, _, other_path = record.provision_id.partition("#")
            if other_version != version:
                continue
            if other_path == path or path.startswith(other_path + "/") or other_path.startswith(path + "/"):
                found.append(record)
        return found
