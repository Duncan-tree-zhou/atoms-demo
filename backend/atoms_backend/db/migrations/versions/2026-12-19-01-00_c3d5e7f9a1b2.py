"""Add staged deletion statuses to the session_status enum.

Revision ID: c3d5e7f9a1b2
Revises: b7e4c2d91f03
Create Date: 2026-12-19 01:00:00.000000

"""

from alembic import op

# revision identifiers, used by Alembic.
revision = "c3d5e7f9a1b2"
down_revision = "b7e4c2d91f03"
branch_labels = None
depends_on = None

ADDED_STATUSES = ("deleting", "delete_ready", "delete_failed")
ORIGINAL_STATUSES = ("idle", "queued", "generating", "publishing", "failed")


def upgrade() -> None:
    """Add deleting, delete_ready, and delete_failed to session_status.

    PostgreSQL 12+ allows ``ALTER TYPE ... ADD VALUE`` inside a transaction, but
    a value added in a transaction cannot be used until that transaction
    commits. This migration only adds the values and never references them, so
    the existing rows and their statuses stay untouched.
    """
    for value in ADDED_STATUSES:
        op.execute(f"ALTER TYPE session_status ADD VALUE IF NOT EXISTS '{value}'")


def downgrade() -> None:
    """Restore the original session_status enum values.

    PostgreSQL has no ``DROP VALUE`` for enums, so rows in a deletion status are
    first mapped back to ``failed`` (with a short fallback ``last_error``) and
    the enum type is recreated with only the original five values.
    """
    op.execute(
        "UPDATE sessions "
        "SET status = 'failed', "
        "last_error = COALESCE(last_error, "
        "'Deletion cleanup state was reverted by a migration downgrade.') "
        "WHERE status IN ('deleting', 'delete_ready', 'delete_failed')",
    )
    op.execute("ALTER TYPE session_status RENAME TO session_status_old")
    values = ", ".join(f"'{value}'" for value in ORIGINAL_STATUSES)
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
