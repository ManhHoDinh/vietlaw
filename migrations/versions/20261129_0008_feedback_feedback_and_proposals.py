"""Feedback loop (M7): user feedback on answers and the reviewable improvement proposals generated from it.

Additive only: two new tables, nothing existing is altered. Approving a proposal records a decision; it never
edits the legal store, so there is nothing here that touches ontology, citation or index tables.

Revision ID: 0008_feedback
Revises: 0007_update_workflow
Create Date: 2026-11-29 16:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_feedback"
down_revision: str | None = "0007_update_workflow"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

FEEDBACK_KINDS = [
    "correct_answer",
    "incorrect_answer",
    "missing_citation",
    "wrong_legal_version",
    "wrong_provision",
    "missing_document",
    "outdated_source",
    "retrieval_failure",
    "parsing_error",
    "ontology_issue",
]
PROPOSAL_KINDS = [
    "alias_correction",
    "entity_resolution_correction",
    "citation_correction",
    "version_correction",
    "relationship_correction",
    "parser_fix",
    "retrieval_tuning",
    "benchmark_addition",
]
PROPOSAL_STATUSES = ["proposed", "approved", "rejected"]


def _enum(values: list[str], name: str) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True, length=40)


def _jsonb() -> postgresql.JSONB:
    return postgresql.JSONB(none_as_null=True, astext_type=sa.Text())


def upgrade() -> None:
    op.create_table(
        "feedback",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("actor", sa.String(length=255), nullable=False),
        sa.Column("kind", _enum(FEEDBACK_KINDS, "feedbackkind"), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("question", sa.Text(), nullable=True),
        sa.Column("as_of", sa.Date(), nullable=True),
        sa.Column("provision_id", sa.String(length=255), nullable=True),
        sa.Column("version_id", sa.String(length=255), nullable=True),
        sa.Column("document_number", sa.String(length=255), nullable=True),
        sa.Column("expected", sa.Text(), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("details", _jsonb(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"], ["agent_runs.id"], name=op.f("fk_feedback_run_id_agent_runs"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_feedback")),
    )
    op.create_index("ix_feedback_created_at", "feedback", ["created_at"], unique=False)
    op.create_index(op.f("ix_feedback_run_id"), "feedback", ["run_id"], unique=False)
    op.create_table(
        "improvement_proposals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("feedback_id", sa.Uuid(), nullable=False),
        sa.Column("kind", _enum(PROPOSAL_KINDS, "proposalkind"), nullable=False),
        sa.Column("status", _enum(PROPOSAL_STATUSES, "proposalstatus"), server_default="proposed", nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("payload", _jsonb(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("reviewed_by", sa.String(length=255), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["feedback_id"],
            ["feedback.id"],
            name=op.f("fk_improvement_proposals_feedback_id_feedback"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_improvement_proposals")),
    )
    op.create_index(
        op.f("ix_improvement_proposals_feedback_id"), "improvement_proposals", ["feedback_id"], unique=False
    )
    op.create_index("ix_improvement_proposals_status", "improvement_proposals", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_improvement_proposals_status", table_name="improvement_proposals")
    op.drop_index(op.f("ix_improvement_proposals_feedback_id"), table_name="improvement_proposals")
    op.drop_table("improvement_proposals")
    op.drop_index(op.f("ix_feedback_run_id"), table_name="feedback")
    op.drop_index("ix_feedback_created_at", table_name="feedback")
    op.drop_table("feedback")
