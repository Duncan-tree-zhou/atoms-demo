"""Add PostgreSQL users table and owner_id columns for multi-account RBAC (issue #199).

Revision ID: e4a7c9d2f1b8
Revises: c8e2a4f1b6d9
Create Date: 2026-12-31 23:00:00.000000

"""

import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision = "e4a7c9d2f1b8"
down_revision = "c8e2a4f1b6d9"
branch_labels = None
depends_on = None

user_role_enum = postgresql.ENUM(
    "user",
    "admin",
    name="user_role",
    create_type=False,
)

UNINITIALIZED_SENTINEL = "!uninitialized_bootstrap_required"  # noqa: S105


def upgrade() -> None:
    """Create users table, add owner_id to sessions/media_assets, and backfill."""
    bind = op.get_bind()
    user_role_enum.create(bind, checkfirst=True)

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column(
            "role",
            user_role_enum,
            nullable=False,
            server_default=sa.text("'user'"),
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "max_retained_sessions",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("10"),
        ),
        sa.Column(
            "auth_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "password_updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.UniqueConstraint("username", name="uq_users_username"),
        sa.CheckConstraint(
            "max_retained_sessions >= 1 AND max_retained_sessions <= 100",
            name="ck_users_max_retained_sessions_bounds",
        ),
        sa.CheckConstraint("auth_version >= 1", name="ck_users_auth_version_pos"),
        sa.CheckConstraint(
            "char_length(username) >= 1 AND char_length(username) <= 128",
            name="ck_users_username_length",
        ),
    )

    op.add_column("sessions", sa.Column("owner_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_sessions_owner_id",
        "sessions",
        "users",
        ["owner_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    op.add_column("media_assets", sa.Column("owner_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_media_assets_owner_id",
        "media_assets",
        "users",
        ["owner_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # Zero-secret backfill for pre-RBAC databases that already have rows.
    # On empty databases (fresh dev/test), zero accounts are seeded.
    has_unowned_sessions = bool(
        bind.execute(
            sa.text("SELECT EXISTS (SELECT 1 FROM sessions WHERE owner_id IS NULL)"),
        ).scalar(),
    )
    has_unowned_assets = bool(
        bind.execute(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM media_assets WHERE owner_id IS NULL)",
            ),
        ).scalar(),
    )
    if has_unowned_sessions or has_unowned_assets:
        tester_id = bind.execute(
            sa.text("SELECT id FROM users WHERE username = 'tester'"),
        ).scalar()
        if tester_id is None:
            tester_id = uuid.uuid4()
            bind.execute(
                sa.text(
                    "INSERT INTO users "
                    "(id, username, password_hash, role, is_active, "
                    "max_retained_sessions, auth_version, password_updated_at, "
                    "last_login_at, created_at, updated_at) "
                    "VALUES (:id, 'tester', :sentinel, 'user', false, 10, 1, "
                    "now(), NULL, now(), now())",
                ),
                {"id": tester_id, "sentinel": UNINITIALIZED_SENTINEL},
            )
        bind.execute(
            sa.text(
                "UPDATE sessions SET owner_id = :tester_id WHERE owner_id IS NULL",
            ),
            {"tester_id": tester_id},
        )
        bind.execute(
            sa.text(
                "UPDATE media_assets ma "
                "SET owner_id = COALESCE("
                "(SELECT s.owner_id FROM asset_bindings ab "
                "JOIN sessions s ON s.id = ab.session_id "
                "WHERE ab.asset_id = ma.id "
                "ORDER BY ab.created_at ASC LIMIT 1), "
                ":tester_id) "
                "WHERE ma.owner_id IS NULL",
            ),
            {"tester_id": tester_id},
        )

    op.alter_column("sessions", "owner_id", existing_type=sa.Uuid(), nullable=False)
    op.alter_column("media_assets", "owner_id", existing_type=sa.Uuid(), nullable=False)

    op.create_index(
        "ix_sessions_owner_id_updated_at",
        "sessions",
        ["owner_id", sa.text("updated_at DESC"), sa.text("id DESC")],
    )
    op.create_index("ix_media_assets_owner_id", "media_assets", ["owner_id"])


def downgrade() -> None:
    """Remove owner_id columns, indexes, users table, and user_role enum."""
    op.drop_index("ix_media_assets_owner_id", table_name="media_assets")
    op.drop_constraint("fk_media_assets_owner_id", "media_assets", type_="foreignkey")
    op.drop_column("media_assets", "owner_id")

    op.drop_index("ix_sessions_owner_id_updated_at", table_name="sessions")
    op.drop_constraint("fk_sessions_owner_id", "sessions", type_="foreignkey")
    op.drop_column("sessions", "owner_id")

    op.drop_table("users")
    bind = op.get_bind()
    user_role_enum.drop(bind, checkfirst=True)
