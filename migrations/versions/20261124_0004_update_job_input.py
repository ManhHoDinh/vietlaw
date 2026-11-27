"""update job input

Revision ID: 0004_update_input
Revises: 0003_agent
Create Date: 2026-11-24 00:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0004_update_input'
down_revision: str | None = '0003_agent'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Where the discovered document's raw files are kept, so an approved proposal can be applied later.
    op.add_column('update_jobs', sa.Column('input', postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    op.drop_column('update_jobs', 'input')
