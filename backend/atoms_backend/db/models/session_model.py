"""SQLAlchemy models for sessions and messages."""

import enum
import uuid
from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from atoms_backend.constants import DEFAULT_SESSION_TITLE
from atoms_backend.db.base import Base
from atoms_backend.time_utils import utc_now


class SessionStatus(enum.StrEnum):
    """Lifecycle status of a session."""

    IDLE = "idle"
    QUEUED = "queued"
    GENERATING = "generating"
    PUBLISHING = "publishing"
    FAILED = "failed"
    DELETING = "deleting"
    DELETE_READY = "delete_ready"
    DELETE_FAILED = "delete_failed"


class MessageRole(enum.StrEnum):
    """Persistable message roles exposed by the public API."""

    USER = "user"
    ASSISTANT = "assistant"


class TitleSource(enum.StrEnum):
    """Where a session's title came from (controls first-message auto-title)."""

    DEFAULT = "default"
    CALLER = "caller"
    AUTO = "auto"


def _enum_values(enum_cls: type[enum.StrEnum]) -> list[str]:
    """Return the string values stored in PostgreSQL enums."""
    return [member.value for member in enum_cls]


class Session(Base):
    """A chat session that owns a workspace and conversation."""

    __tablename__ = "sessions"
    __table_args__ = (sa.Index("ix_sessions_updated_at", "updated_at"),)

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    title: Mapped[str] = mapped_column(
        sa.String(length=200),
        nullable=False,
        default=DEFAULT_SESSION_TITLE,
        server_default=sa.text(f"'{DEFAULT_SESSION_TITLE}'"),
    )
    title_source: Mapped[TitleSource] = mapped_column(
        sa.Enum(
            TitleSource,
            name="session_title_source",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
        default=TitleSource.DEFAULT,
        server_default=sa.text("'default'"),
    )
    status: Mapped[SessionStatus] = mapped_column(
        sa.Enum(
            SessionStatus,
            name="session_status",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
        default=SessionStatus.IDLE,
        server_default=sa.text("'idle'"),
    )
    published_url: Mapped[str | None] = mapped_column(sa.Text(), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=True,
    )
    last_error: Mapped[str | None] = mapped_column(sa.Text(), nullable=True)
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


class Message(Base):
    """A persisted user or assistant message in a session."""

    __tablename__ = "messages"
    __table_args__ = (
        sa.Index("ix_messages_session_id_created_at", "session_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    role: Mapped[MessageRole] = mapped_column(
        sa.Enum(
            MessageRole,
            name="message_role",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
    )
    content: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )
