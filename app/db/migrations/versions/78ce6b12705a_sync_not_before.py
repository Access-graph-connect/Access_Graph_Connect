"""Persist provider rate-limit retry time.

Revision ID: 78ce6b12705a
Revises: 4f52c9a1d837
"""

from alembic import op
import sqlalchemy as sa

revision = "78ce6b12705a"
down_revision = "4f52c9a1d837"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "provider_connections",
        sa.Column("sync_not_before", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("provider_connections", "sync_not_before")
