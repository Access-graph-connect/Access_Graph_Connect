"""Local accounts, tenant memberships and authenticated sessions.

Revision ID: 2ee39bd1c112
Revises: 78ce6b12705a
"""

from alembic import op
import sqlalchemy as sa

revision = "2ee39bd1c112"
down_revision = "78ce6b12705a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tenants",
        sa.Column("is_demo", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.create_table(
        "user_accounts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("username", sa.String(200), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(512), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("is_demo", sa.Boolean(), nullable=False),
        sa.Column("selected_tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id")),
        sa.Column("failed_logins", sa.Integer(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "tenant_memberships",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("user_accounts.id"), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), primary_key=True),
    )
    op.create_table(
        "user_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("user_accounts.id"), nullable=False),
        sa.Column("selected_tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id")),
        sa.Column("csrf_token", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    op.create_table(
        "oauth_attempts",
        sa.Column("state_hash", sa.String(64), primary_key=True),
        sa.Column(
            "session_hash", sa.String(64),
            sa.ForeignKey("user_sessions.token_hash", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("installation_id", sa.String(200)),
        sa.Column("pkce_verifier", sa.String(128)),
    )
    op.create_table(
        "github_installation_assignments",
        sa.Column("installation_id", sa.String(200), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id"), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("github_installation_assignments")
    op.drop_table("oauth_attempts")
    op.drop_index("ix_user_sessions_user_id", table_name="user_sessions")
    op.drop_table("user_sessions")
    op.drop_table("tenant_memberships")
    op.drop_table("user_accounts")
    op.drop_column("tenants", "is_demo")
