"""Everything a research run's tools may use. Injected per run (FR-14: dependency injection)."""

from __future__ import annotations

import datetime as dt
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel
from sqlalchemy.orm import Session

from vietlaw.agent.ledger import EvidenceLedger
from vietlaw.agent.verifier import VerificationIssue
from vietlaw.retrieval.search import Retriever


class OfficialDocumentRef(BaseModel):
    title: str
    url: str
    in_verified_store: bool


# (keywords, category) -> recent documents listed by an official source. Injected so tests never touch the network.
OfficialSearch = Callable[[list[str], str], list[OfficialDocumentRef]]


@dataclass(slots=True)
class TraceStep:
    seq: int
    tool: str
    args: dict[str, Any]
    summary: dict[str, Any]
    duration_ms: float
    error: str | None = None


@dataclass(slots=True)
class AgentDeps:
    session: Session
    retriever: Retriever
    today: dt.date
    official_search: OfficialSearch | None = None
    max_consecutive_web_calls: int = 3
    # Tool calls the model may make; after that it is offered no tools and must answer.
    max_tool_calls: int = 8
    ledger: EvidenceLedger = field(default_factory=EvidenceLedger)
    steps: list[TraceStep] = field(default_factory=list[TraceStep])
    consecutive_web_calls: int = 0
    last_issues: list[VerificationIssue] = field(default_factory=list[VerificationIssue])
    lock: threading.RLock = field(default_factory=threading.RLock)

    def record(
        self, tool: str, args: dict[str, Any], summary: dict[str, Any], started: float, error: str | None
    ) -> None:
        self.steps.append(
            TraceStep(len(self.steps) + 1, tool, args, summary, round((time.perf_counter() - started) * 1000, 1), error)
        )
