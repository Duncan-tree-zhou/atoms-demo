"""Add provider-aware token usage and session route-name persistence.

Revision ID: f2b8c4e6d1a9
Revises: d7f1a3c5e9b2
Create Date: 2026-12-20 06:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "f2b8c4e6d1a9"
down_revision = "d7f1a3c5e9b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add per-session/provider usage and custom route-name tables."""
    op.create_table(
        "session_usage",
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column(
            "input_tokens",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "output_tokens",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "cached_input_tokens",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "request_count",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "last_used_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint("input_tokens >= 0", name="ck_session_usage_input_nonneg"),
        sa.CheckConstraint(
            "output_tokens >= 0",
            name="ck_session_usage_output_nonneg",
        ),
        sa.CheckConstraint(
            "cached_input_tokens >= 0",
            name="ck_session_usage_cached_nonneg",
        ),
        sa.CheckConstraint(
            "cached_input_tokens <= input_tokens",
            name="ck_session_usage_cached_subset",
        ),
        sa.CheckConstraint(
            "request_count >= 0",
            name="ck_session_usage_request_nonneg",
        ),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("session_id", "provider"),
    )
    op.create_table(
        "session_route_names",
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("route_name", sa.String(length=64), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint(
            "position >= 0 AND position < 5",
            name="ck_session_route_names_position",
        ),
        sa.CheckConstraint(
            "char_length(route_name) BETWEEN 1 AND 64",
            name="ck_session_route_names_length",
        ),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("session_id", "position"),
        sa.UniqueConstraint(
            "route_name",
            name="uq_session_route_names_route_name",
        ),
    )


def downgrade() -> None:
    """Remove the usage and custom route-name tables (session data intact)."""
    op.drop_table("session_route_names")
    op.drop_table("session_usage")
