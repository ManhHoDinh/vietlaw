"""CLI for the feedback loop (M7): ``vietlaw feedback add|list|proposals|review`` (wired in vietlaw.cli).

Reviewing a proposal records the decision and an audit row; it changes nothing in the legal store.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import uuid
from typing import Any

from vietlaw.config import Settings
from vietlaw.db.enums import FeedbackKind, ProposalKind, ProposalStatus

CLI_ACTOR = "cli"


def add_feedback_parser(commands: Any) -> None:
    """Register ``vietlaw feedback``; ``commands`` is the top-level argparse subparsers action."""
    feedback = commands.add_parser("feedback", help="record feedback and review the proposals it generates (M7)")
    actions = feedback.add_subparsers(dest="action", required=True)

    add = actions.add_parser("add", help="record feedback on an answer; prints the generated proposals")
    add.add_argument("kind", choices=[k.value for k in FeedbackKind])
    add.add_argument("--run", type=uuid.UUID, default=None, help="agent run id the feedback is about")
    add.add_argument("--question", default=None, help="the question (copied from the run when --run is given)")
    add.add_argument("--as-of", type=dt.date.fromisoformat, default=None)
    add.add_argument("--provision", default=None, help="provision id the feedback points at")
    add.add_argument("--version", default=None, help="version id the feedback points at")
    add.add_argument("--document-number", default=None, help="document number, e.g. 45/2019/QH14")
    add.add_argument("--expected", default=None, help="what the right answer, citation or version is")
    add.add_argument("--comment", default=None)
    add.add_argument("--aspect", choices=["alias", "entity", "relationship"], default=None, help="ontology_issue only")
    add.add_argument("--actor", default=CLI_ACTOR)

    listing = actions.add_parser("list", help="recent feedback")
    listing.add_argument("--kind", choices=[k.value for k in FeedbackKind], default=None)
    listing.add_argument("--limit", type=int, default=20)

    proposals = actions.add_parser("proposals", help="improvement proposals, newest first")
    proposals.add_argument("--status", choices=[s.value for s in ProposalStatus], default=None)
    proposals.add_argument("--kind", choices=[k.value for k in ProposalKind], default=None)
    proposals.add_argument("--limit", type=int, default=20)
    proposals.add_argument("--json", action="store_true", help="print the proposals with their payload as JSON")

    review = actions.add_parser("review", help="approve or reject a proposal (records the decision, applies nothing)")
    review.add_argument("proposal_id", type=uuid.UUID)
    review.add_argument("decision", choices=["approve", "reject"])
    review.add_argument("--note", default=None, help="required when rejecting")
    review.add_argument("--actor", default=CLI_ACTOR)


def feedback_command(args: argparse.Namespace, settings: Settings) -> int:
    del settings  # same signature as the other command handlers; the database comes from session_scope
    from vietlaw.db.session import session_scope
    from vietlaw.feedback import service

    with session_scope() as session:
        try:
            if args.action == "add":
                details: dict[str, Any] = {"aspect": args.aspect} if args.aspect else {}
                feedback, proposals = service.record_feedback(
                    session,
                    kind=FeedbackKind(args.kind),
                    actor=args.actor,
                    run_id=args.run,
                    question=args.question,
                    as_of=args.as_of,
                    provision_id=args.provision,
                    version_id=args.version,
                    document_number=args.document_number,
                    expected=args.expected,
                    comment=args.comment,
                    details=details,
                )
                print(f"feedback {feedback.id} ({feedback.kind.value})")
                for proposal in proposals:
                    print(f"  proposal {proposal.id}  {proposal.kind.value:28} {proposal.title}")
                    print(f"    -> {proposal.payload['suggested_action']}")
            elif args.action == "list":
                kind = FeedbackKind(args.kind) if args.kind else None
                for row in service.list_feedback(session, kind=kind, limit=args.limit):
                    subject = row.provision_id or row.version_id or row.document_number or (row.question or "")[:60]
                    print(f"{row.created_at:%Y-%m-%d %H:%M}  {row.id}  {row.kind.value:20} {row.actor:12} {subject}")
            elif args.action == "proposals":
                rows = service.list_proposals(
                    session,
                    status=ProposalStatus(args.status) if args.status else None,
                    kind=ProposalKind(args.kind) if args.kind else None,
                    limit=args.limit,
                )
                if args.json:
                    out = [
                        {
                            "id": str(p.id),
                            "feedback_id": str(p.feedback_id),
                            "kind": p.kind.value,
                            "status": p.status.value,
                            "title": p.title,
                            "payload": p.payload,
                            "reviewed_by": p.reviewed_by,
                            "reviewed_at": p.reviewed_at,
                            "review_note": p.review_note,
                        }
                        for p in rows
                    ]
                    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
                else:
                    for p in rows:
                        reviewer = f"  by {p.reviewed_by}" if p.reviewed_by else ""
                        print(f"{p.status.value:9} {p.id}  {p.kind.value:28} {p.title}{reviewer}")
            else:
                done = service.review_proposal(session, args.proposal_id, args.decision, args.actor, args.note)
                print(f"{done.status.value} {done.id} (decision recorded; nothing was applied)")
                print(f"  next: {done.payload.get('suggested_action', '')}")
        except service.FeedbackError as exc:
            session.rollback()
            print(f"error: {exc}")
            return 1
    return 0
