"""SQLAlchemy models for sessions and messages."""

import enum
import uuid
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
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
    AWAITING_PLAN = "awaiting_plan"


class MessageRole(enum.StrEnum):
    """Persistable message roles exposed by the public API."""

    USER = "user"
    ASSISTANT = "assistant"


class TurnKind(enum.StrEnum):
    """Whether a turn plans work for approval or executes an approved plan."""

    PLANNING = "planning"
    EXECUTION = "execution"


class TurnStatus(enum.StrEnum):
    """Lifecycle status of a persisted turn record."""

    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    ERROR = "error"


class PlanStatus(enum.StrEnum):
    """Decision status of a proposed plan."""

    PENDING = "pending"
    APPROVED = "approved"
    SUPERSEDED = "superseded"


class TitleSource(enum.StrEnum):
    """Where a session's title came from (controls first-message auto-title)."""

    DEFAULT = "default"
    CALLER = "caller"
    AUTO = "auto"


def _enum_values(enum_cls: type[enum.StrEnum]) -> list[str]:
    """Return the string values stored in PostgreSQL enums."""
    return [member.value for member in enum_cls]


def _json_type() -> sa.types.TypeEngine[Any]:
    """Return a JSON column type using JSONB on PostgreSQL."""
    return sa.JSON().with_variant(
        postgresql.JSONB(astext_type=sa.Text()),
        "postgresql",
    )


class Session(Base):
    """A chat session that owns a workspace and conversation."""

    __tablename__ = "sessions"
    __table_args__ = (
        sa.Index("ix_sessions_updated_at", "updated_at"),
        sa.Index(
            "ix_sessions_owner_id_updated_at",
            "owner_id",
            sa.text("updated_at DESC"),
            sa.text("id DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="RESTRICT"),
        nullable=False,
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
        sa.Index("ix_messages_turn_id", "turn_id"),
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
    turn_id: Mapped[uuid.UUID | None] = mapped_column(
        sa.Uuid(as_uuid=True),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )


class Turn(Base):
    """A persisted planning or execution turn in a session."""

    __tablename__ = "turns"
    __table_args__ = (
        sa.Index("ix_turns_session_id_created_at", "session_id", "created_at"),
    )

    turn_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[TurnKind] = mapped_column(
        sa.Enum(
            TurnKind,
            name="turn_kind",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
    )
    status: Mapped[TurnStatus] = mapped_column(
        sa.Enum(
            TurnStatus,
            name="turn_status",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
        default=TurnStatus.RUNNING,
        server_default=sa.text("'running'"),
    )
    requirement_history: Mapped[Any] = mapped_column(
        _json_type(),
        nullable=False,
        default=list,
        server_default=sa.text("'[]'::jsonb"),
    )
    activity_truncated: Mapped[bool] = mapped_column(
        sa.Boolean(),
        nullable=False,
        default=False,
        server_default=sa.text("false"),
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
    finished_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=True,
    )


class Plan(Base):
    """A plan proposed by a planning turn and approved or superseded later."""

    __tablename__ = "plans"
    __table_args__ = (
        sa.Index("ix_plans_turn_id", "turn_id"),
        sa.Index("ix_plans_session_id_status", "session_id", "status"),
        sa.Index(
            "uq_plans_pending_session",
            "session_id",
            unique=True,
            postgresql_where=sa.text("status = 'pending'"),
        ),
    )

    plan_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )
    turn_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("turns.turn_id", ondelete="CASCADE"),
        nullable=False,
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    summary: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    steps: Mapped[Any] = mapped_column(_json_type(), nullable=False)
    status: Mapped[PlanStatus] = mapped_column(
        sa.Enum(
            PlanStatus,
            name="plan_status",
            values_callable=_enum_values,
            native_enum=True,
            create_constraint=False,
        ),
        nullable=False,
        default=PlanStatus.PENDING,
        server_default=sa.text("'pending'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )
    decided_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=True,
    )


class TurnProgress(Base):
    """Latest or final persisted progress snapshot for one turn."""

    __tablename__ = "turn_progress"

    turn_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("turns.turn_id", ondelete="CASCADE"),
        primary_key=True,
    )
    progress: Mapped[Any] = mapped_column(_json_type(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )


class TurnActivity(Base):
    """One bounded, sanitized persisted activity item in arrival order."""

    __tablename__ = "turn_activity"
    __table_args__ = (
        sa.PrimaryKeyConstraint("turn_id", "position"),
        sa.CheckConstraint(
            "kind IN ('thinking', 'tool_call', 'tool_result')",
            name="ck_turn_activity_kind",
        ),
    )

    turn_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("turns.turn_id", ondelete="CASCADE"),
        nullable=False,
    )
    position: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    kind: Mapped[str] = mapped_column(sa.String(length=16), nullable=False)
    step: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    call_id: Mapped[str | None] = mapped_column(sa.Text(), nullable=True)
    name: Mapped[str | None] = mapped_column(sa.Text(), nullable=True)
    text: Mapped[str | None] = mapped_column(sa.Text(), nullable=True)
    arguments: Mapped[str | None] = mapped_column(sa.Text(), nullable=True)
    is_error: Mapped[bool | None] = mapped_column(sa.Boolean(), nullable=True)
    summary: Mapped[str | None] = mapped_column(sa.Text(), nullable=True)


class SessionUsage(Base):
    """Aggregated provider-reported token usage for one session/provider."""

    __tablename__ = "session_usage"
    __table_args__ = (
        sa.PrimaryKeyConstraint("session_id", "provider"),
        sa.CheckConstraint("input_tokens >= 0", name="ck_session_usage_input_nonneg"),
        sa.CheckConstraint(
            "output_tokens >= 0",
            name="ck_session_usage_output_nonneg",
        ),
        sa.CheckConstraint(
            "cached_input_tokens >= 0",
            name="ck_session_usage_cached_nonneg",
        ),
        sa.CheckConstraint(
            "cached_input_tokens <= input_tokens",
            name="ck_session_usage_cached_subset",
        ),
        sa.CheckConstraint(
            "request_count >= 0",
            name="ck_session_usage_request_nonneg",
        ),
    )

    session_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    provider: Mapped[str] = mapped_column(sa.String(length=64), nullable=False)
    input_tokens: Mapped[int] = mapped_column(
        sa.BigInteger(),
        nullable=False,
        default=0,
        server_default=sa.text("0"),
    )
    output_tokens: Mapped[int] = mapped_column(
        sa.BigInteger(),
        nullable=False,
        default=0,
        server_default=sa.text("0"),
    )
    cached_input_tokens: Mapped[int] = mapped_column(
        sa.BigInteger(),
        nullable=False,
        default=0,
        server_default=sa.text("0"),
    )
    request_count: Mapped[int] = mapped_column(
        sa.BigInteger(),
        nullable=False,
        default=0,
        server_default=sa.text("0"),
    )
    last_used_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        server_default=sa.func.now(),
    )


class SessionNotificationSettings(Base):
    """Per-session new-submission notification configuration.

    The historical `session_notification_settings` table created by migration
    `a3c9e5f7b2d4` retains two unmapped legacy channel columns. They are left
    unused: database NOT NULL defaults satisfy inserts, updates preserve any
    legacy stored values, and they are never read, returned, or acted on.
    Re-enabling that channel later therefore needs no schema change.
    """

    __tablename__ = "session_notification_settings"

    session_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("sessions.id", ondelete="CASCADE"),
        primary_key=True,
    )
    webhooks: Mapped[Any] = mapped_column(
        _json_type(),
        nullable=False,
        default=list,
        server_default=sa.text("'[]'::jsonb"),
    )
    email_enabled: Mapped[bool] = mapped_column(
        sa.Boolean(),
        nullable=False,
        default=False,
        server_default=sa.text("false"),
    )
    email_recipients: Mapped[Any] = mapped_column(
        _json_type(),
        nullable=False,
        default=list,
        server_default=sa.text("'[]'::jsonb"),
    )


class SessionRouteName(Base):
    """One saved custom published-site route alias for a session."""

    __tablename__ = "session_route_names"
    __table_args__ = (
        sa.PrimaryKeyConstraint("session_id", "position"),
        sa.UniqueConstraint(
            "route_name",
            name="uq_session_route_names_route_name",
        ),
        sa.CheckConstraint(
            "position >= 0 AND position < 5",
            name="ck_session_route_names_position",
        ),
        sa.CheckConstraint(
            "char_length(route_name) BETWEEN 1 AND 64",
            name="ck_session_route_names_length",
        ),
    )

    session_id: Mapped[uuid.UUID] = mapped_column(
        sa.Uuid(as_uuid=True),
        sa.ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    route_name: Mapped[str] = mapped_column(sa.String(length=64), nullable=False)
    position: Mapped[int] = mapped_column(sa.SmallInteger(), nullable=False)
