"""Track session title provenance for auto-title semantics.

Revision ID: b7e4c2d91f03
Revises: 9f3c2a7b1d4e
Create Date: 2026-12-19 00:15:00.000000

"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "b7e4c2d91f03"
down_revision = "9f3c2a7b1d4e"
branch_labels = None
depends_on = None

title_source_enum = postgresql.ENUM(
    "default",
    "caller",
    "auto",
    name="session_title_source",
    create_type=False,
)


def upgrade() -> None:
    """Run the upgrade migrations."""
    bind = op.get_bind()
    title_source_enum.create(bind, checkfirst=True)
    op.add_column(
        "sessions",
        sa.Column(
            "title_source",
            title_source_enum,
            nullable=False,
            server_default="default",
        ),
    )
    # Existing non-default titles were caller-provided or already auto-titled;
    # mark them non-default so they are never auto-rewritten on later messages.
    # Backfill caveat: a pre-existing caller title literally "New session" is
    # indistinguishable from the default and becomes "default" (would be
    # auto-titled on its next message). No production DB exists yet for this
    # first deployment; unlike this backfill, future migrations cannot recover
    # lost provenance.
    op.execute(
        "UPDATE sessions SET title_source = 'caller' WHERE title <> 'New session'",
    )


def downgrade() -> None:
    """Run the downgrade migrations."""
    op.drop_column("sessions", "title_source")
    bind = op.get_bind()
    title_source_enum.drop(bind, checkfirst=True)
