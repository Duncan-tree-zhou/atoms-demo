"""SQLAlchemy model for multi-account RBAC users (issue #199)."""

import enum
import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from atoms_backend.constants import (
    DEFAULT_MAX_RETAINED_SESSIONS,
    MAX_USER_MAX_RETAINED_SESSIONS,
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
