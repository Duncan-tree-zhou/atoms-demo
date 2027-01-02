"""SQLAlchemy models for multi-account RBAC users and invite codes (#199, #225)."""

import enum
import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from atoms_backend.constants import (
    DEFAULT_INVITE_MAX_RETAINED_SESSIONS,
    DEFAULT_INVITE_MAX_TOTAL_TOKENS,
    DEFAULT_INVITE_MAX_USES,
    DEFAULT_MAX_RETAINED_SESSIONS,
    MAX_INVITE_MAX_USES,
    MAX_INVITE_NOTE_LENGTH,
    MAX_USER_MAX_RETAINED_SESSIONS,
    MIN_INVITE_MAX_USES,
    MIN_USER_MAX_RETAINED_SESSIONS,
)
from atoms_backend.db.base import Base
from atoms_backend.time_utils import utc_now


class UserRole(enum.StrEnum):
    """Account authorization role."""

    USER = "user"
    ADMIN = "admin"


def _enum_values(enum_cls: type[enum.StrEnum]) -> list[str]:
    """Return the string values stored in PostgreSQL enums."""
    return [member.value for member in enum_cls]


class InviteCode(Base):
    """An admin-issued single- or multi-use invite code (hash-only storage)."""

    __tablename__ = "invite_codes"
    __table_args__ = (
        sa.UniqueConstraint("code_hash", name="uq_invite_codes_code_hash"),
        sa.CheckConstraint(
            f"max_uses >= {MIN_INVITE_MAX_USES} AND max_uses <= {MAX_INVITE_MAX_USES}",
            name="ck_invite_codes_max_uses_bounds",
        ),
        sa.CheckConstraint(
            "used_count >= 0 AND used_count <= max_uses",
            name="ck_invite_codes_used_count_bounds",
        ),
        sa.CheckConstraint(
            f"default_max_retained_sessions >= {MIN_USER_MAX_RETAINED_SESSIONS} "
            f"AND default_max_retained_sessions <= {MAX_USER_MAX_RETAINED_SESSIONS}",
            name="ck_invite_codes_default_max_sessions_bounds",
        ),
        sa.CheckConstraint(
            "default_max_total_tokens IS NULL OR default_max_total_tokens > 0",
            name="ck_invite_codes_default_max_tokens_pos",
        ),
        sa.Index(
            "ix_invite_codes_created_at",
            sa.text("created_at DESC"),
            sa.text("id DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    code_hash: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    code_prefix: Mapped[str] = mapped_column(sa.String(length=16), nullable=False)
    note: Mapped[str] = mapped_column(
        sa.String(length=MAX_INVITE_NOTE_LENGTH),
        nullable=False,
        default="",
        server_default=sa.text("''"),
    )
    max_uses: Mapped[int] = mapped_column(
        sa.Integer(),
        nullable=False,
        default=DEFAULT_INVITE_MAX_USES,
    )
    used_count: Mapped[int] = mapped_column(
        sa.Integer(),
        nullable=False,
        default=0,
        server_default=sa.text("0"),
    )
    default_max_retained_sessions: Mapped[int] = mapped_column(
        sa.Integer(),
        nullable=False,
        default=DEFAULT_INVITE_MAX_RETAINED_SESSIONS,
        server_default=sa.text(str(DEFAULT_INVITE_MAX_RETAINED_SESSIONS)),
    )
    default_max_total_tokens: Mapped[int | None] = mapped_column(
        sa.BigInteger(),
        nullable=True,
        server_default=sa.text(str(DEFAULT_INVITE_MAX_TOTAL_TOKENS)),
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=True,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=True,
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey(
            "users.id",
            name="fk_invite_codes_created_by",
            ondelete="SET NULL",
        ),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )


class User(Base):
    """A registered user account backed by PostgreSQL."""

    __tablename__ = "users"
    __table_args__ = (
        sa.UniqueConstraint("username", name="uq_users_username"),
        sa.CheckConstraint(
            f"max_retained_sessions >= {MIN_USER_MAX_RETAINED_SESSIONS} "
            f"AND max_retained_sessions <= {MAX_USER_MAX_RETAINED_SESSIONS}",
            name="ck_users_max_retained_sessions_bounds",
        ),
        sa.CheckConstraint("auth_version >= 1", name="ck_users_auth_version_pos"),
        sa.CheckConstraint(
            "char_length(username) >= 1 AND char_length(username) <= 128",
            name="ck_users_username_length",
        ),
        sa.CheckConstraint(
            "max_total_tokens IS NULL OR max_total_tokens > 0",
            name="ck_users_max_total_tokens_pos",
        ),
        sa.CheckConstraint(
            "lifetime_tokens_used >= 0",
            name="ck_users_lifetime_tokens_used_nonneg",
        ),
        sa.Index("ix_users_invited_by_code_id", "invited_by_code_id"),
        sa.Index(
            "uq_users_username_lower",
            sa.text("lower(username)"),
            unique=True,
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    username: Mapped[str] = mapped_column(sa.String(length=128), nullable=False)
    password_hash: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        sa.Enum(
            UserRole,
            name="user_role",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
        default=UserRole.USER,
        server_default=sa.text("'user'"),
    )
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean(),
        nullable=False,
        default=True,
        server_default=sa.text("true"),
    )
    max_retained_sessions: Mapped[int] = mapped_column(
        sa.Integer(),
        nullable=False,
        default=DEFAULT_MAX_RETAINED_SESSIONS,
        server_default=sa.text(str(DEFAULT_MAX_RETAINED_SESSIONS)),
    )
    max_total_tokens: Mapped[int | None] = mapped_column(
        sa.BigInteger(),
        nullable=True,
        default=None,
    )
    lifetime_tokens_used: Mapped[int] = mapped_column(
        sa.BigInteger(),
        nullable=False,
        default=0,
        server_default=sa.text("0"),
    )
    invited_by_code_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey(
            "invite_codes.id",
            name="fk_users_invited_by_code_id",
            ondelete="SET NULL",
            use_alter=True,
        ),
        nullable=True,
    )
    auth_version: Mapped[int] = mapped_column(
        sa.Integer(),
        nullable=False,
        default=1,
        server_default=sa.text("1"),
    )
    password_updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )
