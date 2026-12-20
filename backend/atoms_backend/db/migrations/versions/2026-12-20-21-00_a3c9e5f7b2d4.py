"""Add per-session notification settings persistence (issue #140).

Revision ID: a3c9e5f7b2d4
Revises: f2b8c4e6d1a9
Create Date: 2026-12-20 21:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "a3c9e5f7b2d4"
down_revision = "f2b8c4e6d1a9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the per-session notification settings table."""
    op.create_table(
        "session_notification_settings",
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column(
            "webhooks",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "email_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "email_recipients",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "telegram_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "telegram_chat_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["sessions.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("session_id"),
    )


def downgrade() -> None:
    """Drop only the notification settings table (session data preserved)."""
    op.drop_table("session_notification_settings")
