"""Add invite_requests table for public invite requests & manual official email (issue #232).

Revision ID: a7d4e8c2b9f1
Revises: f9c3b1e5a8d2
Create Date: 2027-01-02 22:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "a7d4e8c2b9f1"
down_revision = "f9c3b1e5a8d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create invite_requests table, check constraints, FKs, and indexes."""
    op.create_table(
        "invite_requests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("applicant_name", sa.String(length=80), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column(
            "status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("admin_note", sa.String(length=300), nullable=True),
        sa.Column("issued_invite_id", sa.Uuid(), nullable=True),
        sa.Column(
            "email_delivery_status",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'not_sent'"),
        ),
        sa.Column("email_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("email_error", sa.String(length=300), nullable=True),
        sa.Column("reviewed_by", sa.Uuid(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["issued_invite_id"],
            ["invite_codes.id"],
            name="fk_invite_requests_issued_invite_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reviewed_by"],
            ["users.id"],
            name="fk_invite_requests_reviewed_by",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "char_length(btrim(applicant_name)) >= 1 "
            "AND char_length(applicant_name) <= 80",
            name="ck_invite_requests_applicant_name_nonempty",
        ),
        sa.CheckConstraint(
            "char_length(btrim(email)) >= 3 "
            "AND char_length(email) <= 254 "
            "AND email = lower(email)",
            name="ck_invite_requests_email_lower",
        ),
        sa.CheckConstraint(
            "char_length(btrim(reason)) >= 1 AND char_length(reason) <= 500",
            name="ck_invite_requests_reason_nonempty",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected')",
            name="ck_invite_requests_status_valid",
        ),
        sa.CheckConstraint(
            "email_delivery_status IN ('not_sent', 'sending', 'sent', 'failed')",
            name="ck_invite_requests_email_delivery_status_valid",
        ),
    )
    op.create_index(
        "ix_invite_requests_status_created_at",
        "invite_requests",
        ["status", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.execute(
        sa.text(
            "CREATE INDEX ix_invite_requests_email_lower "
            "ON invite_requests (lower(email))",
        ),
    )
    op.execute(
        sa.text(
            "CREATE UNIQUE INDEX uq_invite_requests_pending_email "
            "ON invite_requests (lower(email)) WHERE status = 'pending'",
        ),
    )
    op.create_index(
        "ix_invite_requests_issued_invite_id",
        "invite_requests",
        ["issued_invite_id"],
    )


def downgrade() -> None:
    """Drop invite_requests indexes and table."""
    op.drop_index("ix_invite_requests_issued_invite_id", table_name="invite_requests")
    op.execute(sa.text("DROP INDEX IF EXISTS uq_invite_requests_pending_email"))
    op.execute(sa.text("DROP INDEX IF EXISTS ix_invite_requests_email_lower"))
    op.drop_index(
        "ix_invite_requests_status_created_at",
        table_name="invite_requests",
    )
    op.drop_table("invite_requests")
