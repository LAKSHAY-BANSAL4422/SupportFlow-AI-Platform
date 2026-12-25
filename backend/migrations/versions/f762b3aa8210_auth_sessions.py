"""Revocable browser sessions and staff TOTP enrollment."""

import sqlalchemy as sa
from alembic import op

revision = "f762b3aa8210"
down_revision = "6dcfa6c5c04e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("mfa_secret", sa.String(256)))
    op.add_column("users", sa.Column("mfa_last_step", sa.BigInteger()))
    op.create_table(
        "auth_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("role", sa.String(40), nullable=False),
        sa.Column("refresh_digest", sa.String(64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False, index=True),
    )


def downgrade() -> None:
    op.drop_table("auth_sessions")
    op.drop_column("users", "mfa_last_step")
    op.drop_column("users", "mfa_secret")
