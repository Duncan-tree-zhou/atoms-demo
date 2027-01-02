"""Add invite_codes table, user lifetime token budget columns, and lower(username) unique index (issue #225).

Revision ID: f9c3b1e5a8d2
Revises: e4a7c9d2f1b8
Create Date: 2027-01-02 20:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "f9c3b1e5a8d2"
down_revision = "e4a7c9d2f1b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create invite_codes, add user token budget/invite columns, backfill, and index."""
    bind = op.get_bind()

    op.create_table(
        "invite_codes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.Text(), nullable=False),
        sa.Column("code_prefix", sa.String(length=16), nullable=False),
        sa.Column(
            "note",
            sa.String(length=200),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("max_uses", sa.Integer(), nullable=False),
        sa.Column(
            "used_count",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "default_max_retained_sessions",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("3"),
        ),
        sa.Column(
            "default_max_total_tokens",
            sa.BigInteger(),
            nullable=True,
            server_default=sa.text("5000000"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code_hash", name="uq_invite_codes_code_hash"),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_invite_codes_created_by",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "max_uses >= 1 AND max_uses <= 1000",
            name="ck_invite_codes_max_uses_bounds",
        ),
        sa.CheckConstraint(
            "used_count >= 0 AND used_count <= max_uses",
            name="ck_invite_codes_used_count_bounds",
        ),
        sa.CheckConstraint(
            "default_max_retained_sessions >= 1 AND default_max_retained_sessions <= 100",
            name="ck_invite_codes_default_max_sessions_bounds",
        ),
        sa.CheckConstraint(
            "default_max_total_tokens IS NULL OR default_max_total_tokens > 0",
            name="ck_invite_codes_default_max_tokens_pos",
        ),
    )
    op.create_index(
        "ix_invite_codes_created_at",
        "invite_codes",
        [sa.text("created_at DESC"), sa.text("id DESC")],
    )

    op.add_column("users", sa.Column("max_total_tokens", sa.BigInteger(), nullable=True))
    op.add_column(
        "users",
        sa.Column(
            "lifetime_tokens_used",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column("users", sa.Column("invited_by_code_id", sa.Uuid(), nullable=True))

    op.create_check_constraint(
        "ck_users_max_total_tokens_pos",
        "users",
        "max_total_tokens IS NULL OR max_total_tokens > 0",
    )
    op.create_check_constraint(
        "ck_users_lifetime_tokens_used_nonneg",
        "users",
        "lifetime_tokens_used >= 0",
    )
    op.create_foreign_key(
        "fk_users_invited_by_code_id",
        "users",
        "invite_codes",
        ["invited_by_code_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_users_invited_by_code_id", "users", ["invited_by_code_id"])

    # Backfill users.lifetime_tokens_used from existing session_usage totals.
    # Existing users keep max_total_tokens = NULL (unlimited).
    bind.execute(
        sa.text(
            "UPDATE users "
            "SET lifetime_tokens_used = COALESCE("
            "(SELECT SUM(su.input_tokens + su.output_tokens) "
            "FROM sessions s "
            "JOIN session_usage su ON su.session_id = s.id "
            "WHERE s.owner_id = users.id), 0)",
        ),
    )

    # Verify zero case-insensitive username collisions before creating unique index.
    duplicate_groups = int(
        bind.execute(
            sa.text(
                "SELECT count(*) FROM ("
                "SELECT lower(username) FROM users "
                "GROUP BY lower(username) HAVING count(*) > 1"
                ") AS dupes",
            ),
        ).scalar()
        or 0,
    )
    if duplicate_groups > 0:
        raise RuntimeError(
            "Cannot create uq_users_username_lower: "
            f"{duplicate_groups} case-insensitive duplicate username group(s) "
            "exist in users. Resolve duplicate accounts before migrating.",
        )

    op.execute(
        sa.text(
            "CREATE UNIQUE INDEX uq_users_username_lower ON users (lower(username))",
        ),
    )


def downgrade() -> None:
    """Drop lower-username index, user token/invite columns, and invite_codes table."""
    op.execute(sa.text("DROP INDEX IF EXISTS uq_users_username_lower"))
    op.drop_index("ix_users_invited_by_code_id", table_name="users")
    op.drop_constraint("fk_users_invited_by_code_id", "users", type_="foreignkey")
    op.drop_constraint(
        "ck_users_lifetime_tokens_used_nonneg",
        "users",
        type_="check",
    )
    op.drop_constraint("ck_users_max_total_tokens_pos", "users", type_="check")
    op.drop_column("users", "invited_by_code_id")
    op.drop_column("users", "lifetime_tokens_used")
    op.drop_column("users", "max_total_tokens")
    op.drop_index("ix_invite_codes_created_at", table_name="invite_codes")
    op.drop_table("invite_codes")
