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
from vietlaw.agent.plan import ResearchPlan
from vietlaw.agent.verifier import VerificationIssue
from vietlaw.retrieval.search import Retriever


class OfficialDocumentRef(BaseModel):
    title: str
    url: str
    in_verified_store: bool


# (keywords, category) -> recent documents listed by an official source. Injected so tests never touch the network.
OfficialSearch = Callable[[list[str], str], list[OfficialDocumentRef]]


class Permission:
    """What a tool may touch. A run carries the set it was granted; a tool outside it is never offered or run."""

    READ_STORE = "read:store"  # the verified legal store (PostgreSQL + the released index)
    READ_WEB = "read:web"  # allowlisted official hosts, listings only
    READ_UPDATES = "read:updates"  # update jobs and their impact reports (no approvals, no admin fields)


DEFAULT_PERMISSIONS = frozenset({Permission.READ_STORE, Permission.READ_UPDATES})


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

    # --- research workflow (M5) ---
    question: str = ""
    plan: ResearchPlan | None = None
    permissions: frozenset[str] = DEFAULT_PERMISSIONS
    # Names of the tools this run offers (chosen from the plan); None offers every permitted tool.
    offered_tools: frozenset[str] | None = None
    tool_timeout_seconds: float = 20.0
    # Stopping: identical calls, searches that add nothing, tools that keep failing.
    seen_calls: set[str] = field(default_factory=set[str])
    repeated_calls: int = 0
    max_repeated_calls: int = 2
    stalled_searches: int = 0
    max_stalled_searches: int = 3
    failures: dict[str, int] = field(default_factory=dict[str, int])
    max_tool_failures: int = 2
    stop_reason: str | None = None
    # Rounds in which the draft answer was sent back for more evidence or a fix.
    research_rounds: int = 0
    max_research_rounds: int = 2
    # time.perf_counter() value after which no tool is offered; None means no time-based cut-off.
    tool_deadline: float | None = None
    rounds: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    @property
    def default_date(self) -> dt.date:
        """The date this research is about: tools use it when the model gives no date."""
        return self.plan.temporal.date if self.plan is not None else self.today

    def stop(self, reason: str) -> None:
        """No more tool calls in this run: the model can only answer or abstain. The first reason is kept."""
        if self.stop_reason is None:
            self.stop_reason = reason

    def record(
        self, tool: str, args: dict[str, Any], summary: dict[str, Any], started: float, error: str | None
    ) -> None:
        self.steps.append(
            TraceStep(len(self.steps) + 1, tool, args, summary, round((time.perf_counter() - started) * 1000, 1), error)
        )
