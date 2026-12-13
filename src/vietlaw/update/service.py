"""The update service used by the API, the CLI, the monitor and the benchmark (FR-17, AC-3, AC-4, AC-5).

Since M6 it is the workflow engine itself (``update/workflow.py``): ``propose`` submits a document as an event
and runs the deterministic stages up to the approval gate; ``approve`` publishes exactly the evaluated plan;
``reject``, ``rollback`` and ``resume`` are the other human decisions. Nothing a proposal contains reaches users
before a person approves it, and nothing is ever deleted.
"""

from __future__ import annotations

from vietlaw.update.workflow import UpdateError, UpdateWorkflow, WorkflowBusyError


class UpdateService(UpdateWorkflow):
    """Kept as the stable name callers import; all behaviour lives in ``UpdateWorkflow``."""


__all__ = ["UpdateError", "UpdateService", "WorkflowBusyError"]
