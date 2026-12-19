"""Add plan-first turn history, plans, progress, and activity persistence.

Revision ID: d7f1a3c5e9b2
Revises: c3d5e7f9a1b2
Create Date: 2026-12-19 04:00:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "d7f1a3c5e9b2"
down_revision = "c3d5e7f9a1b2"
branch_labels = None
depends_on = None

CURRENT_SESSION_STATUSES = (
    "idle",
    "queued",
    "generating",
    "publishing",
    "failed",
    "deleting",
    "delete_ready",
    "delete_failed",
)
PREVIOUS_SESSION_STATUSES = CURRENT_SESSION_STATUSES

turn_kind_enum = postgresql.ENUM(
    "planning",
    "execution",
    name="turn_kind",
    create_type=False,
)
turn_status_enum = postgresql.ENUM(
    "running",
    "completed",
    "cancelled",
    "error",
    name="turn_status",
    create_type=False,
)
plan_status_enum = postgresql.ENUM(
    "pending",
    "approved",
    "superseded",
    name="plan_status",
    create_type=False,
)


def upgrade() -> None:
    """Run the upgrade migrations."""
    op.execute(
        "ALTER TYPE session_status ADD VALUE IF NOT EXISTS 'awaiting_plan'",
    )
    bind = op.get_bind()
    turn_kind_enum.create(bind, checkfirst=True)
    turn_status_enum.create(bind, checkfirst=True)
    plan_status_enum.create(bind, checkfirst=True)

    op.add_column(
        "messages",
        sa.Column("turn_id", sa.Uuid(), nullable=True),
    )
    op.create_index("ix_messages_turn_id", "messages", ["turn_id"], unique=False)

    op.create_table(
        "turns",
        sa.Column("turn_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("kind", turn_kind_enum, nullable=False),
        sa.Column(
            "status",
            turn_status_enum,
            nullable=False,
            server_default="running",
        ),
        sa.Column(
            "requirement_history",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column(
            "activity_truncated",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("turn_id"),
    )
    op.create_index(
        "ix_turns_session_id_created_at",
        "turns",
        ["session_id", "created_at"],
        unique=False,
    )

    op.create_table(
        "plans",
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("turn_id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column(
            "steps",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "status",
            plan_status_enum,
            nullable=False,
            server_default="pending",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["turn_id"], ["turns.turn_id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["session_id"], ["sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("plan_id"),
    )
    op.create_index("ix_plans_turn_id", "plans", ["turn_id"], unique=False)
    op.create_index(
        "ix_plans_session_id_status",
        "plans",
        ["session_id", "status"],
        unique=False,
    )
    op.create_index(
        "uq_plans_pending_session",
        "plans",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        "turn_progress",
        sa.Column("turn_id", sa.Uuid(), nullable=False),
        sa.Column(
            "progress",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(["turn_id"], ["turns.turn_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("turn_id"),
    )

    op.create_table(
        "turn_activity",
        sa.Column("turn_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("call_id", sa.Text(), nullable=True),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("arguments", sa.Text(), nullable=True),
        sa.Column("is_error", sa.Boolean(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "kind IN ('thinking', 'tool_call', 'tool_result')",
            name="ck_turn_activity_kind",
        ),
        sa.ForeignKeyConstraint(["turn_id"], ["turns.turn_id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("turn_id", "position"),
    )


def downgrade() -> None:
    """Run the downgrade migrations."""
    op.drop_table("turn_activity")
    op.drop_table("turn_progress")
    op.drop_index("uq_plans_pending_session", table_name="plans")
    op.drop_index("ix_plans_session_id_status", table_name="plans")
    op.drop_index("ix_plans_turn_id", table_name="plans")
    op.drop_table("plans")
    op.drop_index("ix_turns_session_id_created_at", table_name="turns")
    op.drop_table("turns")
    op.drop_index("ix_messages_turn_id", table_name="messages")
    op.drop_column("messages", "turn_id")

    bind = op.get_bind()
    plan_status_enum.drop(bind, checkfirst=True)
    turn_status_enum.drop(bind, checkfirst=True)
    turn_kind_enum.drop(bind, checkfirst=True)

    op.execute(
        "UPDATE sessions SET status = 'failed', "
        "last_error = COALESCE(last_error, "
        "'Plan approval state was reverted by a migration downgrade.') "
        "WHERE status = 'awaiting_plan'",
    )
    op.execute("ALTER TYPE session_status RENAME TO session_status_old")
    values = ", ".join(f"'{value}'" for value in PREVIOUS_SESSION_STATUSES)
    op.execute(f"CREATE TYPE session_status AS ENUM ({values})")
    op.execute("ALTER TABLE sessions ALTER COLUMN status DROP DEFAULT")
    op.execute(
        "ALTER TABLE sessions ALTER COLUMN status TYPE session_status "
        "USING status::text::session_status",
    )
    op.execute(
        "ALTER TABLE sessions ALTER COLUMN status SET DEFAULT "
        "'idle'::session_status",
    )
    op.execute("DROP TYPE session_status_old")
