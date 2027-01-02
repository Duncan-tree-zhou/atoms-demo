"""Per-session turn coordinator: queueing, cancellation, persistence, and broadcasts."""

import asyncio
import contextlib
import logging
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from atoms_backend.services.media_service import MediaAssetService

from sqlalchemy import delete as sa_delete
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from atoms_backend.constants import (
    DEFAULT_SESSION_TITLE,
    MAX_AUTO_TITLE_LENGTH,
    SESSION_TOKEN_LIMIT_MESSAGE,
    SESSION_TOKEN_LIMIT_UNAVAILABLE_MESSAGE,
    USER_MAX_INFLIGHT_TURNS,
    USER_TOKEN_LIMIT_MESSAGE,
    USER_TOKEN_LIMIT_UNAVAILABLE_MESSAGE,
)
from atoms_backend.db.models.session_model import (
    Message,
    MessageRole,
    Plan,
    PlanStatus,
    Session,
    SessionStatus,
    TitleSource,
    Turn,
    TurnActivity,
    TurnKind,
    TurnProgress,
    TurnStatus,
)
from atoms_backend.db.models.user_model import User, UserRole
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.activity_sanitize import (
    ActivitySanitizer,
    build_path_rules,
    clean_secrets,
    sanitize_text_encoding,
    truncate_with_marker,
    valid_step,
)
from atoms_backend.services.engine import (
    ALLOWED_ENGINE_ERROR_CODES,
    EngineActivity,
    EngineCancelled,
    EngineCompleted,
    EngineDelta,
    EngineError,
    EnginePlan,
    EngineProgress,
    EngineThinkingDelta,
    EngineThinkingEnd,
    EngineToolCall,
    EngineToolResult,
    TurnEngine,
    TurnRequest,
)
from atoms_backend.services.model_errors import (
    MODEL_REQUEST_TOO_LARGE_CODE,
    MODEL_REQUEST_TOO_LARGE_MESSAGE,
    is_model_request_too_large,
)
from atoms_backend.services.path_sanitizer import (
    AssistantPathSanitizer,
    StreamingAssistantPathSanitizer,
)
from atoms_backend.services.plan import (
    CONTROL_TOOL_NAMES,
    PLAN_MISSING_MESSAGE,
    PLANNING_GUARD_UNAVAILABLE_MESSAGE,
    PLANNING_TOOL_ALLOWLIST,
    build_approval_message_content,
    sanitize_plan_payload,
)
from atoms_backend.services.progress import (
    PROGRESS_SOURCES,
    PROGRESS_STAGES,
    classify_derived_tool_trigger,
    derived_final_fallback_text,
    derived_progress_text,
    make_progress_frame,
    promote_derived_stage,
    sanitize_progress_payload,
)
from atoms_backend.services.serialization import (
    serialize_message,
    serialize_plan,
    serialize_session,
)
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.session_limit import (
    SESSION_TOKEN_LIMIT_CODE,
    USER_TOKEN_LIMIT_CODE,
    SessionGatewayLimiter,
    is_session_token_limit_error,
    is_user_token_limit_error,
)
from atoms_backend.services.task_context import (
    build_execution_task_context,
    build_planning_task_context,
    extract_requirement_history,
)
from atoms_backend.services.usage import (
    get_session_owner_token_budget,
    get_user_token_budget,
    is_session_token_limit_reached,
)
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.settings import settings
from atoms_backend.time_utils import format_iso_utc, next_after, utc_now

logger = logging.getLogger(__name__)

NON_TERMINAL_STATUSES = (
    SessionStatus.QUEUED,
    SessionStatus.GENERATING,
    SessionStatus.PUBLISHING,
    SessionStatus.DELETING,
)

RECONCILED_STATUS = {
    SessionStatus.QUEUED: SessionStatus.FAILED,
    SessionStatus.GENERATING: SessionStatus.FAILED,
    SessionStatus.PUBLISHING: SessionStatus.FAILED,
    SessionStatus.DELETING: SessionStatus.DELETE_FAILED,
}

DELETION_STATUSES = {
    SessionStatus.DELETING,
    SessionStatus.DELETE_READY,
    SessionStatus.DELETE_FAILED,
}
MAX_ACTIVITY_ITEMS = 200
MAX_THINKING_CODE_POINTS = 8000


def auto_title_for_message(text: str) -> str:
    """Derive the first-message title: first 60 chars of trimmed single-line text."""
    single_line = " ".join(text.split())
    title = single_line[:MAX_AUTO_TITLE_LENGTH]
    return title if title else DEFAULT_SESSION_TITLE


def sanitize_error_message(message: str | None) -> str:
    """Return a short single-line error summary with secrets redacted."""
    raw = sanitize_text_encoding(message or "")
    for secret in (
        settings.deepseek_api_key,
        settings.worker_token,
        settings.internal_token,
    ):
        if secret:
            raw = raw.replace(secret, "[redacted]")
    single_line = " ".join(raw.split())
    if not single_line:
        return "The agent turn failed."
    return single_line[:500]


def _interruption_message(status: SessionStatus, reason: str) -> str:
    """Build a short error summary for a reconciled non-terminal session."""
    if status == SessionStatus.DELETING:
        return f"The previous deletion cleanup was interrupted by {reason}."
    kind = "publish" if status == SessionStatus.PUBLISHING else "turn"
    return f"The previous {kind} was interrupted by {reason}."


@dataclass(slots=True)
class ActiveTurn:
    """In-memory state for the single active turn of a session."""

    session_id: str
    turn_id: str
    prompt: str
    state: str
    kind: str = "planning"
    owner_id: uuid.UUID | None = None
    requirement_history: list[str] = field(default_factory=list)
    cancel_requested: bool = False
    pending: bool = False
    task: asyncio.Task[None] | None = None
    progress: dict[str, object] | None = None
    progress_seq: int = 0
    model_progress: bool = False
    derived_stage: str = "analyzing"
    mutation_seen: bool = False
    final_progress_done: bool = False
    control_call_ids: set[str] = field(default_factory=set)
    suppressed_call_ids: set[str] = field(default_factory=set)
    tool_call_names: dict[str, str] = field(default_factory=dict)
    pending_plan: dict[str, object] | None = None
    approval_message_id: uuid.UUID | None = None
    approved_plan_id: uuid.UUID | None = None
    activity_items: list[dict[str, object]] = field(default_factory=list)
    activity_truncated: bool = False
    activity_thinking_positions: dict[int, int] = field(default_factory=dict)
    activity_thinking_frozen: set[int] = field(default_factory=set)
    activity_thinking_omitted: set[int] = field(default_factory=set)


@dataclass(slots=True)
class TurnOutcome:
    """Normalized terminal outcome for a turn."""

    kind: str
    final_text: str = ""
    error_code: str | None = None
    error_message: str | None = None


@dataclass(slots=True)
class _RawEngineResult:
    """Raw terminal signals collected from the engine event stream."""

    completed: EngineCompleted | None = None
    error: EngineError | None = None
    cancelled: bool = False
    timed_out: bool = False


class TurnCoordinator:
    """Coordinate turn acceptance, FIFO queueing, execution, and broadcasting.

    Coordination uses per-session locks for ordering a session's frames and a
    short global scheduling lock only for in-memory queue/counter state. No
    lock is held across WebSocket network I/O; the hub only enqueues frames.
    """

    def __init__(
        self,
        *,
        hub: SessionHub,
        workspace_service: WorkspaceService,
        get_engine: Callable[[], TurnEngine],
        get_session_factory: Callable[[], async_sessionmaker[AsyncSession]],
        media_service: "MediaAssetService | None" = None,
        gateway_limiter: SessionGatewayLimiter | None = None,
    ) -> None:
        self._hub = hub
        self._workspace = workspace_service
        self._get_engine = get_engine
        self._get_session_factory = get_session_factory
        self._media_service = media_service
        self._gateway_limiter = gateway_limiter
        self._sched_lock = asyncio.Lock()
        self._scheduler_lock = asyncio.Lock()
        self._accept_lock = asyncio.Lock()
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._session_lock_users: dict[str, int] = {}
        self._active: dict[str, ActiveTurn] = {}
        self._reserved: dict[str, ActiveTurn] = {}
        self._queue: deque[ActiveTurn] = deque()
        self._generating_count = 0
        self._tasks: set[asyncio.Task[None]] = set()
        self._accepting = 0
        self._accept_idle = asyncio.Event()
        self._accept_idle.set()
        self._shutting_down = False

    @contextlib.asynccontextmanager
    async def _db(self) -> AsyncIterator[AsyncSession]:
        """Open a short-lived database session for one coordinator operation."""
        factory = self._get_session_factory()
        async with factory() as session:
            try:
                yield session
            except BaseException:
                await session.rollback()
                raise

    @contextlib.asynccontextmanager
    async def _session_lock_guard(
        self,
        session_id: str,
    ) -> AsyncIterator[asyncio.Lock]:
        """Hold a per-session ordering lock and track all waiters/users."""
        lock = self._session_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[session_id] = lock
        self._session_lock_users[session_id] = (
            self._session_lock_users.get(session_id, 0) + 1
        )
        try:
            async with lock:
                yield lock
        finally:
            remaining = self._session_lock_users.get(session_id, 1) - 1
            if remaining <= 0:
                self._session_lock_users.pop(session_id, None)
            else:
                self._session_lock_users[session_id] = remaining

    @contextlib.asynccontextmanager
    async def _admission(self) -> AsyncIterator[bool]:
        """Track an approval admission so shutdown waits before reconciling."""
        async with self._sched_lock:
            if self._shutting_down:
                yield False
                return
            self._accepting += 1
            self._accept_idle.clear()
        try:
            yield True
        finally:
            async with self._sched_lock:
                self._accepting = max(0, self._accepting - 1)
                if self._accepting == 0:
                    self._accept_idle.set()

    async def _shutdown_requested(self) -> bool:
        """Read the shutdown flag under the scheduler lock."""
        async with self._sched_lock:
            return self._shutting_down

    async def _rollback_committed_approval(
        self,
        session_id: str,
        execution_turn_id: uuid.UUID,
        plan_id: uuid.UUID,
        approval_message_id: uuid.UUID,
    ) -> None:
        """Compensate an approval committed just as shutdown began."""
        try:
            async with self._db() as db:
                await db.execute(
                    sa_delete(Message).where(Message.id == approval_message_id),
                )
                await db.execute(
                    sa_delete(Turn).where(Turn.turn_id == execution_turn_id),
                )
                plan = await db.get(Plan, plan_id)
                if plan is not None and plan.status == PlanStatus.APPROVED:
                    plan.status = PlanStatus.PENDING
                    plan.decided_at = None
                session = await db.get(Session, uuid.UUID(session_id))
                if session is not None:
                    session.status = SessionStatus.AWAITING_PLAN
                    session.last_error = None
                    session.updated_at = next_after(session.updated_at, utc_now())
                await db.commit()
        except Exception:
            logger.error("Failed to roll back a plan approval during shutdown")

    async def _compensate_approval_shutdown(
        self,
        session_id: str,
        turn: ActiveTurn,
    ) -> ApiError:
        """Undo an approved turn when shutdown prevents starting its task."""
        async with self._hub.locked(session_id) as scope:
            scope.clear_progress()
            scope.clear_activity()
            scope.clear_active_turn()
        if turn.approved_plan_id is not None and turn.approval_message_id is not None:
            await self._rollback_committed_approval(
                session_id,
                uuid.UUID(turn.turn_id),
                turn.approved_plan_id,
                turn.approval_message_id,
            )
        await self._release_accept_reservation(
            turn,
            reserved_generating=turn.state == "generating",
            queued_reserved=turn.state == "queued",
        )
        return ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "The server is shutting down.",
        )

    @contextlib.asynccontextmanager
    async def session_order_lock(
        self,
        session_id: str,
    ) -> AsyncIterator[None]:
        """Hold a session's ordering lock and evict it when idle."""
        try:
            async with self._session_lock_guard(session_id):
                yield
        finally:
            self._evict_session_lock_if_idle(session_id)

    def _evict_session_lock_if_idle(self, session_id: str) -> None:
        """Drop an unused per-session lock once the session has no active turn."""
        if self._session_lock_users.get(session_id, 0) > 0:
            return
        if session_id in self._active:
            return
        lock = self._session_locks.get(session_id)
        if lock is not None and not lock.locked():
            self._session_locks.pop(session_id, None)

    def _max_concurrent_turns(self) -> int:
        """Read the current global generation concurrency limit."""
        return max(1, settings.max_concurrent_turns)

    def runtime_snapshot(self) -> tuple[int, int]:
        """Return live ``(generating_turns, queued_turns)`` counts."""
        return self._generating_count, len(self._queue)

    def _count_owner_inflight_locked(self, owner_id: uuid.UUID) -> int:
        """Count distinct sessions with an in-flight turn for ``owner_id``."""
        seen: set[str] = set()
        for session_id, active_turn in self._active.items():
            if active_turn.owner_id == owner_id:
                seen.add(session_id)
        for session_id, reserved_turn in self._reserved.items():
            if reserved_turn.owner_id == owner_id:
                seen.add(session_id)
        for queued_turn in self._queue:
            if queued_turn.owner_id == owner_id:
                seen.add(queued_turn.session_id)
        return len(seen)

    async def cancel_user_turns(self, user_id: uuid.UUID) -> None:
        """Best-effort cancel every queued or generating turn owned by ``user_id``."""
        async with self._sched_lock:
            target_sessions = sorted(
                {
                    turn.session_id
                    for turn in (*self._active.values(), *self._queue)
                    if turn.owner_id == user_id
                },
            )
        for session_id in target_sessions:
            with contextlib.suppress(Exception):
                await self.cancel(session_id)

    async def _is_owner_active(self, session_id: str) -> bool:
        """Return whether the session exists and its owner has ``is_active=True``."""
        async with self._db() as db:
            is_active = await db.scalar(
                select(User.is_active)
                .join(Session, Session.owner_id == User.id)
                .where(Session.id == uuid.UUID(session_id)),
            )
            return bool(is_active)

    async def handle_user_message(
        self,
        session_id: str,
        text: str,
        client_message_id: str | None,
        *,
        owner_id: uuid.UUID | None = None,
        user_role: UserRole | None = None,
    ) -> tuple[str, str] | None:
        """Accept a user message and start or queue its turn.

        Returns ``None`` on acceptance or an ``(error_code, message)`` tuple
        when the session cannot accept a turn.
        """
        text = text.strip()
        if not text:
            return (
                ErrorCode.INVALID_REQUEST.value,
                "Message text must not be empty.",
            )
        try:
            async with self._session_lock_guard(session_id):
                rejection = await self._accept_message_locked(
                    session_id,
                    text,
                    client_message_id,
                    owner_id=owner_id,
                    user_role=user_role,
                )
        finally:
            self._evict_session_lock_if_idle(session_id)
        if rejection is not None:
            return rejection
        await self._schedule_queued()
        return None

    async def _accept_message_locked(
        self,
        session_id: str,
        text: str,
        client_message_id: str | None,
        *,
        owner_id: uuid.UUID | None = None,
        user_role: UserRole | None = None,
    ) -> tuple[str, str] | None:
        """Reject early and track admission so shutdown can drain accepts."""
        if session_id in self._active:
            return (
                ErrorCode.TURN_IN_PROGRESS.value,
                "A turn is already in progress for this session.",
            )
        async with self._sched_lock:
            if self._shutting_down:
                return (
                    ErrorCode.INTERNAL_ERROR.value,
                    "The server is shutting down.",
                )
            self._accepting += 1
            self._accept_idle.clear()
        try:
            return await self._accept_message_impl(
                session_id,
                text,
                client_message_id,
                owner_id=owner_id,
                user_role=user_role,
            )
        finally:
            async with self._sched_lock:
                self._accepting = max(0, self._accepting - 1)
                if self._accepting == 0:
                    self._accept_idle.set()

    async def _accept_message_impl(  # noqa: C901, PLR0911, PLR0912, PLR0915
        self,
        session_id: str,
        text: str,
        client_message_id: str | None,
        *,
        owner_id: uuid.UUID | None = None,
        user_role: UserRole | None = None,
    ) -> tuple[str, str] | None:
        """Validate, persist, reserve, and broadcast an accepted message."""
        now = utc_now()
        turn_uuid = uuid.uuid4()
        turn = ActiveTurn(
            session_id=session_id,
            turn_id=str(turn_uuid),
            prompt="",
            state="queued",
            kind="planning",
            owner_id=owner_id,
            pending=True,
        )
        reserved_generating = False
        queued_reserved = False
        is_generating = False
        superseded_plan_frame: dict[str, object] | None = None
        async with self._hub.locked(session_id):
            async with self._accept_lock:
                try:
                    async with self._db() as db:
                        if owner_id is not None:
                            owner_active = await db.scalar(
                                select(User.is_active).where(User.id == owner_id),
                            )
                            if not bool(owner_active):
                                return (
                                    ErrorCode.NOT_AUTHENTICATED.value,
                                    "Authentication required.",
                                )
                        session = await db.get(Session, uuid.UUID(session_id))
                        if session is None or (
                            owner_id is not None and session.owner_id != owner_id
                        ):
                            return (
                                ErrorCode.SESSION_NOT_FOUND.value,
                                "Session not found.",
                            )
                        turn.owner_id = session.owner_id
                        rejection = self._validate_session_accept(session)
                        if rejection is not None:
                            return rejection
                        if await is_session_token_limit_reached(db, session.id):
                            return (
                                ErrorCode.SESSION_TOKEN_LIMIT_REACHED.value,
                                SESSION_TOKEN_LIMIT_MESSAGE,
                            )
                        if await self._is_user_token_limit_reached_in_tx(
                            db,
                            session.owner_id,
                        ):
                            return (
                                ErrorCode.USER_TOKEN_LIMIT_REACHED.value,
                                USER_TOKEN_LIMIT_MESSAGE,
                            )
                        if owner_id is not None and user_role == UserRole.USER:
                            async with self._sched_lock:
                                if (
                                    self._count_owner_inflight_locked(owner_id)
                                    >= USER_MAX_INFLIGHT_TURNS
                                ):
                                    return (
                                        ErrorCode.USER_TURN_LIMIT_REACHED.value,
                                        (
                                            f"You already have "
                                            f"{USER_MAX_INFLIGHT_TURNS} "
                                            "active turns in progress. Wait for one to "
                                            "finish before starting another."
                                        ),
                                    )
                        pending_plan = await db.scalar(
                            select(Plan)
                            .where(
                                Plan.session_id == session.id,
                                Plan.status == PlanStatus.PENDING,
                            )
                            .with_for_update(),
                        )
                        pending_plan_context: dict[str, object] | None = None
                        pending_history: list[str] = []
                        if pending_plan is not None:
                            if session.status == SessionStatus.AWAITING_PLAN:
                                pending_turn = await db.get(
                                    Turn,
                                    pending_plan.turn_id,
                                )
                                pending_history = extract_requirement_history(
                                    pending_turn.requirement_history
                                    if pending_turn is not None
                                    else [],
                                )
                                pending_plan_context = serialize_plan(pending_plan)
                            pending_plan.status = PlanStatus.SUPERSEDED
                            pending_plan.decided_at = now
                            superseded_plan_frame = {
                                "type": "plan",
                                "session_id": session_id,
                                "turn_id": str(pending_plan.turn_id),
                                "plan": serialize_plan(pending_plan),
                            }
                        last_turn_at = await db.scalar(
                            select(func.max(Turn.created_at)).where(
                                Turn.session_id == session.id,
                            ),
                        )
                        turn_created_at = next_after(last_turn_at, now)
                        requirement_history = [*pending_history, text]
                        turn_assets = (
                            await self._media_service.sync_and_build_turn_assets(
                                session.id,
                                db=db,
                            )
                            if self._media_service is not None
                            else []
                        )
                        prompt = build_planning_task_context(
                            requirement_history,
                            pending_plan_context,
                            assets=turn_assets,
                        )
                        turn.prompt = prompt
                        turn.requirement_history = requirement_history
                        planning_turn = Turn(
                            turn_id=turn_uuid,
                            session_id=session.id,
                            kind=TurnKind.PLANNING,
                            status=TurnStatus.RUNNING,
                            requirement_history=requirement_history,
                            activity_truncated=False,
                            created_at=turn_created_at,
                            updated_at=turn_created_at,
                            finished_at=None,
                        )
                        db.add(planning_turn)
                        user_message = await self._build_user_message(
                            db,
                            session,
                            text,
                            now,
                            turn_id=turn_uuid,
                        )
                        db.add(user_message)
                        self._apply_title_and_clear_error(session, text, now)
                        async with self._sched_lock:
                            if self._shutting_down:
                                return (
                                    ErrorCode.INTERNAL_ERROR.value,
                                    "The server is shutting down.",
                                )
                            if (
                                owner_id is not None
                                and user_role == UserRole.USER
                                and self._count_owner_inflight_locked(owner_id)
                                >= USER_MAX_INFLIGHT_TURNS
                            ):
                                return (
                                    ErrorCode.USER_TURN_LIMIT_REACHED.value,
                                    (
                                        f"You already have {USER_MAX_INFLIGHT_TURNS} "
                                        "active turns in progress. Wait for one to "
                                        "finish before starting another."
                                    ),
                                )
                            # FIFO admission: never bypass older queued turns
                            # that wait for a freed generation slot.
                            is_generating = (
                                self._generating_count < self._max_concurrent_turns()
                                and not self._queue
                            )
                            if is_generating:
                                self._generating_count += 1
                                reserved_generating = True
                                turn.state = "generating"
                                session.status = SessionStatus.GENERATING
                            else:
                                self._queue.append(turn)
                                queued_reserved = True
                                turn.state = "queued"
                                session.status = SessionStatus.QUEUED
                            self._reserved[session_id] = turn
                        await db.commit()
                        user_message_json = serialize_message(user_message)
                        session_json = serialize_session(session)
                    async with self._sched_lock:
                        if self._reserved.get(session_id) is turn:
                            self._reserved.pop(session_id, None)
                        turn.pending = False
                        self._active[session_id] = turn
                except BaseException:
                    await self._release_accept_reservation(
                        turn,
                        reserved_generating=reserved_generating,
                        queued_reserved=queued_reserved,
                    )
                    raise
            if superseded_plan_frame is not None:
                await self._broadcast_accept(
                    session_id,
                    turn,
                    user_message_json,
                    session_json,
                    client_message_id,
                    superseded_plan_frame=superseded_plan_frame,
                )
            else:
                await self._broadcast_accept(
                    session_id,
                    turn,
                    user_message_json,
                    session_json,
                    client_message_id,
                )
        if is_generating:
            await self._start_task(turn)
        return None

    @staticmethod
    def _validate_session_accept(session: Session) -> tuple[str, str] | None:
        """Return a conflict rejection for the session status, if any."""
        if session.status in {SessionStatus.QUEUED, SessionStatus.GENERATING}:
            return (
                ErrorCode.TURN_IN_PROGRESS.value,
                "A turn is already in progress for this session.",
            )
        if session.status == SessionStatus.PUBLISHING:
            return (
                ErrorCode.PUBLISH_IN_PROGRESS.value,
                "A publish is in progress for this session.",
            )
        if session.status in DELETION_STATUSES:
            return (
                ErrorCode.SESSION_DELETING.value,
                "This session is being deleted.",
            )
        return None

    def _apply_title_and_clear_error(
        self,
        session: Session,
        text: str,
        now: datetime,
    ) -> None:
        """Apply once-only auto-title provenance and clear stale failures."""
        if session.title_source == TitleSource.DEFAULT:
            session.title = auto_title_for_message(text)
            session.title_source = TitleSource.AUTO
        session.last_error = None
        session.updated_at = next_after(session.updated_at, now)

    async def _release_accept_reservation(
        self,
        turn: ActiveTurn,
        *,
        reserved_generating: bool,
        queued_reserved: bool,
    ) -> None:
        """Roll back an in-memory slot/queue reservation after a DB failure."""
        async with self._sched_lock:
            if reserved_generating:
                self._generating_count = max(0, self._generating_count - 1)
            if queued_reserved:
                with contextlib.suppress(ValueError):
                    self._queue.remove(turn)
            turn.pending = False
            if self._reserved.get(turn.session_id) is turn:
                self._reserved.pop(turn.session_id, None)
            if self._active.get(turn.session_id) is turn:
                self._active.pop(turn.session_id, None)

    async def _broadcast_accept(
        self,
        session_id: str,
        turn: ActiveTurn,
        user_message_json: dict[str, object],
        session_json: dict[str, object],
        client_message_id: str | None,
        *,
        superseded_plan_frame: dict[str, object] | None = None,
    ) -> None:
        """Broadcast accepted-message frames in contract order."""
        ack_frame: dict[str, object] = {
            "type": "user_message",
            "turn_id": turn.turn_id,
            "turn_kind": turn.kind,
            "message": user_message_json,
        }
        if client_message_id is not None:
            ack_frame["client_message_id"] = client_message_id
        async with self._hub.locked(session_id) as scope:
            if superseded_plan_frame is not None:
                await scope.broadcast(superseded_plan_frame)
            await scope.broadcast(ack_frame)
            await scope.broadcast(
                {"type": "session", "session": session_json},
            )
            await scope.broadcast(
                {
                    "type": "status",
                    "session_id": session_id,
                    "status": turn.state,
                },
            )
            turn_progress = self._initial_progress(turn)
            await self._persist_progress_best_effort(turn, turn_progress)
            scope.begin_turn(turn.turn_id)
            await scope.publish_progress(
                make_progress_frame(
                    session_id=session_id,
                    turn_id=turn.turn_id,
                    seq=turn.progress_seq,
                    progress=turn_progress,
                ),
            )

    async def approve_plan(
        self,
        session_id: str,
        plan_id: str,
        *,
        owner_id: uuid.UUID | None = None,
        user_role: UserRole | None = None,
    ) -> dict[str, object]:
        """Approve the current pending plan and accept an execution turn.

        Deterministic error precedence: not_authenticated, session_not_found,
        session_deleting, publish_in_progress, turn_in_progress, plan_not_found,
        plan_not_pending, session_token_limit_reached, user_turn_limit_reached,
        then internal_error. Per-session serialization makes the approval atomic.
        """
        start_task: ActiveTurn | None = None
        reserved_generating = False
        approval_failed = False
        try:
            async with (
                self._session_lock_guard(session_id),
                self._admission() as admitted,
            ):
                if not admitted:
                    raise ApiError(
                        500,
                        ErrorCode.INTERNAL_ERROR,
                        "The server is shutting down.",
                    )
                async with self._hub.locked(session_id) as scope:
                    (
                        session_json,
                        start_task,
                        reserved_generating,
                    ) = await self._approve_plan_locked(
                        session_id,
                        plan_id,
                        scope,
                        owner_id=owner_id,
                        user_role=user_role,
                    )
                if start_task is not None and await self._shutdown_requested():
                    raise await self._compensate_approval_shutdown(
                        session_id,
                        start_task,
                    )
                if (
                    reserved_generating
                    and start_task is not None
                    and start_task.state == "generating"
                    and not await self._start_task(start_task)
                ):
                    raise await self._compensate_approval_shutdown(
                        session_id,
                        start_task,
                    )
        except BaseException:
            approval_failed = True
            raise
        finally:
            self._evict_session_lock_if_idle(session_id)
            if approval_failed or (start_task is not None and not reserved_generating):
                # The approval cleared pending (or released a slot/queue entry
                # on failure) while holding the session lock; if a slot freed
                # or a pending head disappeared during that window the earlier
                # scheduler pass could not start later queued work. Run a pass
                # now that the session/hub/admission locks are released
                # (starting inside the session lock would deadlock against
                # _start_queued_turn).
                try:
                    await self._schedule_queued()
                except Exception:
                    if not approval_failed:
                        raise
                    logger.error("Failed to schedule queued turns after approval")
        return session_json

    async def _approve_plan_locked(  # noqa: C901, PLR0912, PLR0915
        self,
        session_id: str,
        plan_id: str,
        scope: Any,
        *,
        owner_id: uuid.UUID | None = None,
        user_role: UserRole | None = None,
    ) -> tuple[dict[str, object], ActiveTurn, bool]:
        """Validate, persist, and broadcast one plan approval under locks.

        Returns ``(session_json, turn, reserved_generating)``; queued approvals
        set ``reserved_generating=False`` and are started exclusively by the
        FIFO scheduler once a generation slot is reserved.
        """
        now = utc_now()
        exec_turn_uuid = uuid.uuid4()
        turn = ActiveTurn(
            session_id=session_id,
            turn_id=str(exec_turn_uuid),
            prompt="",
            state="queued",
            kind="execution",
            owner_id=owner_id,
            pending=True,
        )
        reserved_generating = False
        queued_reserved = False
        try:
            async with self._db() as db:
                if owner_id is not None:
                    owner_active = await db.scalar(
                        select(User.is_active).where(User.id == owner_id),
                    )
                    if not bool(owner_active):
                        raise ApiError(
                            401,
                            ErrorCode.NOT_AUTHENTICATED,
                            "Authentication required.",
                            headers={"Cache-Control": "no-store"},
                        )
                session = await db.get(Session, uuid.UUID(session_id))
                if session is None or (
                    owner_id is not None and session.owner_id != owner_id
                ):
                    raise ApiError(
                        404,
                        ErrorCode.SESSION_NOT_FOUND,
                        "Session not found.",
                    )
                turn.owner_id = session.owner_id
                if session.status in DELETION_STATUSES:
                    raise ApiError(
                        409,
                        ErrorCode.SESSION_DELETING,
                        "This session is being deleted.",
                    )
                if session.status == SessionStatus.PUBLISHING:
                    raise ApiError(
                        409,
                        ErrorCode.PUBLISH_IN_PROGRESS,
                        "A publish is in progress for this session.",
                    )
                if (
                    session.status in {SessionStatus.QUEUED, SessionStatus.GENERATING}
                    or session_id in self._active
                ):
                    raise ApiError(
                        409,
                        ErrorCode.TURN_IN_PROGRESS,
                        "A turn is already in progress for this session.",
                    )
                try:
                    parsed_plan_id = uuid.UUID(plan_id)
                except (ValueError, AttributeError, TypeError) as exc:
                    raise ApiError(
                        404,
                        ErrorCode.PLAN_NOT_FOUND,
                        "Plan not found.",
                    ) from exc
                plan = await db.scalar(
                    select(Plan)
                    .where(
                        Plan.plan_id == parsed_plan_id,
                        Plan.session_id == session.id,
                    )
                    .with_for_update(),
                )
                if plan is None:
                    raise ApiError(
                        404,
                        ErrorCode.PLAN_NOT_FOUND,
                        "Plan not found.",
                    )
                if (
                    session.status != SessionStatus.AWAITING_PLAN
                    or plan.status != PlanStatus.PENDING
                ):
                    raise ApiError(
                        409,
                        ErrorCode.PLAN_NOT_PENDING,
                        "The plan is not awaiting approval.",
                    )
                if await is_session_token_limit_reached(db, session.id):
                    raise ApiError(
                        409,
                        ErrorCode.SESSION_TOKEN_LIMIT_REACHED,
                        SESSION_TOKEN_LIMIT_MESSAGE,
                        headers={"Cache-Control": "no-store"},
                    )
                if await self._is_user_token_limit_reached_in_tx(
                    db,
                    session.owner_id,
                ):
                    raise ApiError(
                        409,
                        ErrorCode.USER_TOKEN_LIMIT_REACHED,
                        USER_TOKEN_LIMIT_MESSAGE,
                        headers={"Cache-Control": "no-store"},
                    )
                if owner_id is not None and user_role == UserRole.USER:
                    async with self._sched_lock:
                        if (
                            self._count_owner_inflight_locked(owner_id)
                            >= USER_MAX_INFLIGHT_TURNS
                        ):
                            raise ApiError(
                                409,
                                ErrorCode.USER_TURN_LIMIT_REACHED,
                                f"You already have {USER_MAX_INFLIGHT_TURNS} "
                                "active turns in progress. Wait for one to "
                                "finish before starting another.",
                                headers={"Cache-Control": "no-store"},
                            )
                planning_turn = await db.get(Turn, plan.turn_id)
                history = extract_requirement_history(
                    planning_turn.requirement_history
                    if planning_turn is not None
                    else [],
                )
                steps = plan.steps if isinstance(plan.steps, list) else []
                approved_plan = {
                    "plan_id": str(plan.plan_id),
                    "title": plan.title,
                    "summary": plan.summary,
                    "steps": steps,
                }
                turn_assets = (
                    await self._media_service.sync_and_build_turn_assets(
                        session.id,
                        db=db,
                    )
                    if self._media_service is not None
                    else []
                )
                prompt = build_execution_task_context(
                    history,
                    approved_plan,
                    assets=turn_assets,
                )
                plan.status = PlanStatus.APPROVED
                plan.decided_at = now
                plan_json = serialize_plan(plan)
                execution_history = {
                    "requirement_history": history,
                    "plan": {
                        "title": plan.title,
                        "summary": plan.summary,
                        "steps": steps,
                    },
                }
                last_turn_at = await db.scalar(
                    select(func.max(Turn.created_at)).where(
                        Turn.session_id == session.id,
                    ),
                )
                turn_created_at = next_after(last_turn_at, now)
                execution_turn = Turn(
                    turn_id=exec_turn_uuid,
                    session_id=session.id,
                    kind=TurnKind.EXECUTION,
                    status=TurnStatus.RUNNING,
                    requirement_history=execution_history,
                    activity_truncated=False,
                    created_at=turn_created_at,
                    updated_at=turn_created_at,
                    finished_at=None,
                )
                db.add(execution_turn)
                last_at = await db.scalar(
                    select(func.max(Message.created_at)).where(
                        Message.session_id == session.id,
                    ),
                )
                approval_message = Message(
                    id=uuid.uuid4(),
                    session_id=session.id,
                    role=MessageRole.USER,
                    content=build_approval_message_content(plan.title),
                    turn_id=exec_turn_uuid,
                    created_at=next_after(last_at, now),
                )
                db.add(approval_message)
                turn.prompt = prompt
                turn.requirement_history = history
                turn.approval_message_id = approval_message.id
                turn.approved_plan_id = parsed_plan_id
                session.last_error = None
                async with self._sched_lock:
                    if self._shutting_down:
                        raise ApiError(
                            500,
                            ErrorCode.INTERNAL_ERROR,
                            "The server is shutting down.",
                        )
                    if (
                        owner_id is not None
                        and user_role == UserRole.USER
                        and self._count_owner_inflight_locked(owner_id)
                        >= USER_MAX_INFLIGHT_TURNS
                    ):
                        raise ApiError(
                            409,
                            ErrorCode.USER_TURN_LIMIT_REACHED,
                            f"You already have {USER_MAX_INFLIGHT_TURNS} "
                            "active turns in progress. Wait for one to "
                            "finish before starting another.",
                            headers={"Cache-Control": "no-store"},
                        )
                    is_generating = (
                        self._generating_count < self._max_concurrent_turns()
                        and not self._queue
                    )
                    if is_generating:
                        self._generating_count += 1
                        reserved_generating = True
                        turn.state = "generating"
                        session.status = SessionStatus.GENERATING
                    else:
                        self._queue.append(turn)
                        queued_reserved = True
                        turn.state = "queued"
                        session.status = SessionStatus.QUEUED
                    self._reserved[session_id] = turn
                session.updated_at = next_after(session.updated_at, now)
                async with self._sched_lock:
                    if self._shutting_down:
                        raise ApiError(
                            500,
                            ErrorCode.INTERNAL_ERROR,
                            "The server is shutting down.",
                        )
                await db.commit()
                session_json = serialize_session(session)
                message_json = serialize_message(approval_message)
                approval_message_id = approval_message.id
            if await self._shutdown_requested():
                await self._rollback_committed_approval(
                    session_id,
                    exec_turn_uuid,
                    parsed_plan_id,
                    approval_message_id,
                )
                raise ApiError(
                    500,
                    ErrorCode.INTERNAL_ERROR,
                    "The server is shutting down.",
                )
            await scope.broadcast(
                {
                    "type": "plan",
                    "session_id": session_id,
                    "turn_id": str(plan.turn_id),
                    "plan": plan_json,
                },
            )
            await scope.broadcast(
                {
                    "type": "user_message",
                    "turn_id": turn.turn_id,
                    "turn_kind": "execution",
                    "message": message_json,
                },
            )
            await scope.broadcast({"type": "session", "session": session_json})
            await scope.broadcast(
                {
                    "type": "status",
                    "session_id": session_id,
                    "status": turn.state,
                },
            )
            turn_progress = self._initial_progress(turn)
            await self._persist_progress_best_effort(turn, turn_progress)
            scope.begin_turn(turn.turn_id)
            await scope.publish_progress(
                make_progress_frame(
                    session_id=session_id,
                    turn_id=turn.turn_id,
                    seq=turn.progress_seq,
                    progress=turn_progress,
                ),
            )
            async with self._sched_lock:
                shutdown_during_broadcast = self._shutting_down
                if not shutdown_during_broadcast:
                    if self._reserved.get(session_id) is turn:
                        self._reserved.pop(session_id, None)
                    turn.pending = False
                    self._active[session_id] = turn
            if shutdown_during_broadcast:
                scope.clear_progress()
                scope.clear_activity()
                scope.clear_active_turn()
                await self._rollback_committed_approval(
                    session_id,
                    exec_turn_uuid,
                    parsed_plan_id,
                    approval_message_id,
                )
                raise ApiError(
                    500,
                    ErrorCode.INTERNAL_ERROR,
                    "The server is shutting down.",
                )
            return session_json, turn, reserved_generating
        except ApiError:
            await self._release_accept_reservation(
                turn,
                reserved_generating=reserved_generating,
                queued_reserved=queued_reserved,
            )
            raise
        except Exception as exc:
            await self._release_accept_reservation(
                turn,
                reserved_generating=reserved_generating,
                queued_reserved=queued_reserved,
            )
            logger.error("Failed to approve plan")
            raise ApiError(
                500,
                ErrorCode.INTERNAL_ERROR,
                "The plan could not be approved.",
            ) from exc
        except BaseException:
            await self._release_accept_reservation(
                turn,
                reserved_generating=reserved_generating,
                queued_reserved=queued_reserved,
            )
            raise

    async def cancel(self, session_id: str) -> None:
        """Best-effort cancel this session's queued or generating turn."""
        engine: TurnEngine | None = None
        turn_id: str | None = None
        try:
            async with self._session_lock_guard(session_id):
                turn = self._active.get(session_id)
                if turn is None or turn.cancel_requested:
                    return
                if turn.state == "queued":
                    await self._cancel_queued_locked(session_id, turn)
                    return
                async with self._sched_lock:
                    turn.cancel_requested = True
                engine = self._get_engine()
                turn_id = turn.turn_id
        finally:
            self._evict_session_lock_if_idle(session_id)
        if engine is not None and turn_id is not None:
            await self._safe_cancel(engine, turn_id)

    async def _cancel_queued_locked(
        self,
        session_id: str,
        turn: ActiveTurn,
    ) -> None:
        """Remove a queued turn before start and broadcast its cancellation."""
        removed = False
        async with self._sched_lock:
            if (
                self._active.get(session_id) is turn
                and turn.state == "queued"
                and not turn.pending
            ):
                self._active.pop(session_id, None)
                with contextlib.suppress(ValueError):
                    self._queue.remove(turn)
                removed = True
        if not removed:
            return
        await self._finish_queued_cancel_locked(turn)

    async def _finish_queued_cancel_locked(self, turn: ActiveTurn) -> None:
        """Persist and broadcast a queued turn cancelled before start."""
        session_frame: dict[str, object] | None = None
        db_failed = False
        now = utc_now()
        async with self._hub.locked(turn.session_id) as scope:
            try:
                session_frame = await self._update_session_status(
                    turn.session_id,
                    SessionStatus.IDLE,
                    None,
                )
            except Exception:
                logger.error("Failed to persist queued turn cancellation")
                db_failed = True
                session_frame = await self._try_mark_session_failed(
                    turn.session_id,
                    "The cancelled turn status could not be saved.",
                )
            plan_json = await self._try_supersede_turn_plan(turn, now)
            await self._try_persist_turn_terminal(
                turn,
                TurnStatus.CANCELLED,
                now,
            )
            status_value = (
                SessionStatus.FAILED.value if db_failed else SessionStatus.IDLE.value
            )
            frames: list[dict[str, object]] = []
            plan_frame = self._plan_superseded_frame(turn, plan_json)
            if plan_frame is not None:
                frames.append(plan_frame)
            frames.append(
                {
                    "type": "turn_finished",
                    "turn_id": turn.turn_id,
                    "turn_kind": turn.kind,
                    "finish_reason": "cancelled",
                },
            )
            if session_frame is not None:
                frames.append({"type": "session", "session": session_frame})
            frames.append(
                {
                    "type": "status",
                    "session_id": turn.session_id,
                    "status": status_value,
                },
            )
            await self._broadcast_final_frames_locked(scope, turn, frames)

    async def shutdown(self) -> None:
        """Quiesce admission/scheduling, cancel tasks, and reconcile statuses."""
        async with self._sched_lock:
            self._shutting_down = True
        # Drain in-flight admissions (accepts and plan approvals, including
        # their broadcasts/start attempts) before taking the task snapshot.
        while True:
            async with self._sched_lock:
                if self._accepting == 0:
                    break
            await self._accept_idle.wait()
        # Drain any in-flight queued-start critical section; its shutdown
        # checks prevent it from broadcasting or starting a turn after this.
        async with self._scheduler_lock:
            pass
        async with self._sched_lock:
            pending_tasks = {task for task in self._tasks if not task.done()}
            for turn in self._active.values():
                if turn.task is not None and not turn.task.done():
                    pending_tasks.add(turn.task)
        tasks = list(pending_tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self.reconcile_non_terminal(reason="a server shutdown")
        async with self._sched_lock:
            self._active.clear()
            self._reserved.clear()
            self._queue.clear()
            self._generating_count = 0
        await self._hub.clear_all_progress_snapshots()
        for session_id in list(self._session_locks):
            self._evict_session_lock_if_idle(session_id)

    async def reconcile_on_startup(self) -> list[str]:
        """Reconcile sessions left non-terminal by a previous process."""
        return await self.reconcile_non_terminal(reason="a server restart")

    async def reconcile_non_terminal(self, *, reason: str) -> list[str]:
        """Mark non-terminal sessions failed/delete_failed and broadcast."""
        try:
            updated = await self._mark_non_terminal_failed(reason)
        except Exception:
            logger.error("Failed to reconcile non-terminal session statuses")
            return []
        for session_id, session_json, target_status in updated:
            async with self._hub.locked(session_id) as scope:
                scope.clear_progress()
                scope.clear_activity()
                scope.clear_active_turn()
                await scope.broadcast(
                    {"type": "session", "session": session_json},
                )
                await scope.broadcast(
                    {
                        "type": "status",
                        "session_id": session_id,
                        "status": target_status.value,
                    },
                )
        return [session_id for session_id, _, _ in updated]

    async def _mark_non_terminal_failed(
        self,
        reason: str,
    ) -> list[tuple[str, dict[str, object], SessionStatus]]:
        """Persist reconciled statuses, turns, progress, and pending plans."""
        async with self._db() as db:
            rows = await db.execute(
                select(Session).where(Session.status.in_(NON_TERMINAL_STATUSES)),
            )
            sessions = list(rows.scalars().fetchall())
            now = utc_now()
            messages: list[str] = []
            targets: list[SessionStatus] = []
            for session in sessions:
                messages.append(_interruption_message(session.status, reason))
                targets.append(RECONCILED_STATUS[session.status])
            for session, message, target in zip(
                sessions,
                messages,
                targets,
                strict=True,
            ):
                session.status = target
                session.last_error = message
                session.updated_at = next_after(session.updated_at, now)

            turn_rows = await db.execute(
                select(Turn).where(Turn.status == TurnStatus.RUNNING),
            )
            running_turns = list(turn_rows.scalars().fetchall())
            reconciled_turn_ids: set[uuid.UUID] = set()
            for turn_row in running_turns:
                turn_row.status = TurnStatus.ERROR
                turn_row.updated_at = next_after(turn_row.updated_at, now)
                if turn_row.finished_at is None:
                    turn_row.finished_at = now
                reconciled_turn_ids.add(turn_row.turn_id)
                progress_row = await db.get(TurnProgress, turn_row.turn_id)
                if progress_row is not None and isinstance(
                    progress_row.progress,
                    dict,
                ):
                    progress = dict(progress_row.progress)
                    fallback_title, fallback_detail = derived_final_fallback_text(
                        "error",
                    )
                    progress["status"] = "error"
                    if not isinstance(progress.get("title"), str) or not progress.get(
                        "title",
                    ):
                        progress["title"] = fallback_title
                        if progress.get("detail") is None:
                            progress["detail"] = fallback_detail
                    progress["updated_at"] = format_iso_utc(now)
                    progress_row.progress = progress
                    progress_row.updated_at = now

            plan_rows = await db.execute(
                select(Plan).where(Plan.status == PlanStatus.PENDING),
            )
            pending_plans = list(plan_rows.scalars().fetchall())
            for plan in pending_plans:
                plan_session = await db.get(Session, plan.session_id)
                plan_turn = await db.get(Turn, plan.turn_id)
                keep_pending = (
                    plan_session is not None
                    and plan_session.status == SessionStatus.AWAITING_PLAN
                    and plan_turn is not None
                    and plan_turn.status == TurnStatus.COMPLETED
                    and plan.turn_id not in reconciled_turn_ids
                )
                if not keep_pending:
                    plan.status = PlanStatus.SUPERSEDED
                    plan.decided_at = now

            await db.commit()
            return [
                (str(session.id), serialize_session(session), target)
                for session, target in zip(sessions, targets, strict=True)
            ]

    async def _update_session_status(
        self,
        session_id: str,
        status: SessionStatus,
        last_error: str | None,
    ) -> dict[str, object] | None:
        """Update and persist one session status, returning its snapshot."""
        async with self._db() as db:
            session = await db.get(Session, uuid.UUID(session_id))
            if session is None:
                return None
            session.status = status
            session.last_error = last_error
            session.updated_at = next_after(session.updated_at, utc_now())
            await db.commit()
            return serialize_session(session)

    async def _try_mark_session_failed(
        self,
        session_id: str,
        message: str,
    ) -> dict[str, object] | None:
        """Best-effort safe failure status update after a persistence error."""
        safe_message = sanitize_error_message(message)
        try:
            return await self._update_session_status(
                session_id,
                SessionStatus.FAILED,
                safe_message,
            )
        except Exception:
            logger.error("Failed to persist failed session status")
            return None

    async def _build_user_message(
        self,
        db: AsyncSession,
        session: Session,
        text: str,
        now: datetime,
        *,
        turn_id: uuid.UUID | None = None,
    ) -> Message:
        """Create a user Message with a timestamp newer than prior messages."""
        last_at = await db.scalar(
            select(func.max(Message.created_at)).where(
                Message.session_id == session.id,
            ),
        )
        timestamp = next_after(last_at, now)
        return Message(
            id=uuid.uuid4(),
            session_id=session.id,
            role=MessageRole.USER,
            content=text,
            turn_id=turn_id,
            created_at=timestamp,
        )

    async def _start_task(self, turn: ActiveTurn) -> bool:
        """Create a turn task once unless shutdown has begun."""
        async with self._sched_lock:
            if self._shutting_down:
                return False
            if turn.task is not None:
                return True
            task = asyncio.create_task(self._run_turn(turn))
            turn.task = task
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return True

    async def _is_user_token_limit_reached_in_tx(
        self,
        db: AsyncSession,
        owner_id: uuid.UUID,
    ) -> bool:
        """Check owner lifetime token usage against max_total_tokens + floor."""
        budget = await get_user_token_budget(db, owner_id)
        if budget is None:
            return False
        lifetime_used, max_total_tokens = budget
        if max_total_tokens is None:
            return False
        effective = (
            self._gateway_limiter.effective_owner_total(owner_id, lifetime_used)
            if self._gateway_limiter is not None
            else lifetime_used
        )
        return effective >= max_total_tokens

    async def _session_token_limit_reached(self, session_id: str) -> bool:
        """Check the recorded cumulative token usage before turn execution."""
        async with self._db() as db:
            return await is_session_token_limit_reached(
                db,
                uuid.UUID(session_id),
            )

    async def _user_token_limit_reached(self, session_id: str) -> bool:
        """Check the session owner's lifetime token usage before turn execution."""
        async with self._db() as db:
            budget = await get_session_owner_token_budget(
                db,
                uuid.UUID(session_id),
            )
            if budget is None:
                return False
            owner_id, lifetime_used, max_total_tokens = budget
            if max_total_tokens is None:
                return False
            effective = (
                self._gateway_limiter.effective_owner_total(owner_id, lifetime_used)
                if self._gateway_limiter is not None
                else lifetime_used
            )
            return effective >= max_total_tokens

    async def _run_turn(self, turn: ActiveTurn) -> None:  # noqa: PLR0911
        """Execute one generating turn and finalize its outcome."""
        try:
            owner_active = await self._is_owner_active(turn.session_id)
        except Exception:
            logger.error("Failed to verify session owner status before turn")
            await self._finish_turn(
                turn,
                TurnOutcome(
                    kind="error",
                    error_code=ErrorCode.INTERNAL_ERROR.value,
                    error_message="The agent turn could not be started.",
                ),
            )
            return
        if not owner_active:
            await self._finish_turn(turn, TurnOutcome(kind="cancelled"))
            return
        try:
            token_limit_reached = await self._session_token_limit_reached(
                turn.session_id,
            )
        except Exception:
            # Fail closed: if usage cannot be verified, do not start any
            # workspace/model/tool execution for this turn.
            logger.error("Failed to check session token limit before turn")
            await self._finish_turn(
                turn,
                TurnOutcome(
                    kind="error",
                    error_code=ErrorCode.INTERNAL_ERROR.value,
                    error_message=SESSION_TOKEN_LIMIT_UNAVAILABLE_MESSAGE,
                ),
            )
            return
        if token_limit_reached:
            await self._finish_turn(
                turn,
                TurnOutcome(
                    kind="error",
                    error_code=SESSION_TOKEN_LIMIT_CODE,
                    error_message=SESSION_TOKEN_LIMIT_MESSAGE,
                ),
            )
            return
        try:
            user_limit_reached = await self._user_token_limit_reached(
                turn.session_id,
            )
        except Exception:
            logger.error("Failed to check user token limit before turn")
            await self._finish_turn(
                turn,
                TurnOutcome(
                    kind="error",
                    error_code=ErrorCode.INTERNAL_ERROR.value,
                    error_message=USER_TOKEN_LIMIT_UNAVAILABLE_MESSAGE,
                ),
            )
            return
        if user_limit_reached:
            await self._finish_turn(
                turn,
                TurnOutcome(
                    kind="error",
                    error_code=USER_TOKEN_LIMIT_CODE,
                    error_message=USER_TOKEN_LIMIT_MESSAGE,
                ),
            )
            return
        if turn.kind != "planning":
            try:
                await self._workspace_ready(turn)
            except Exception:
                await self._finish_turn(
                    turn,
                    TurnOutcome(
                        kind="error",
                        error_code=ErrorCode.INTERNAL_ERROR.value,
                        error_message="Could not prepare the session workspace.",
                    ),
                )
                return
        outcome = await self._collect_outcome(turn)
        await self._finish_turn(turn, outcome)

    async def _workspace_ready(self, turn: ActiveTurn) -> None:
        """Initialize the per-session Harness home when the turn starts."""
        await asyncio.to_thread(
            self._workspace.ensure_dsh_home,
            uuid.UUID(turn.session_id),
        )

    async def _collect_outcome(self, turn: ActiveTurn) -> TurnOutcome:
        """Consume engine events, broadcast deltas, and normalize the outcome."""
        if turn.cancel_requested:
            return TurnOutcome(kind="cancelled")
        engine = self._get_engine()
        request = TurnRequest(
            session_id=turn.session_id,
            turn_id=turn.turn_id,
            prompt=turn.prompt,
            turn_kind=turn.kind,
        )
        raw = _RawEngineResult()
        sanitizer = self._activity_sanitizer(turn)
        assistant_stream = StreamingAssistantPathSanitizer(
            self._assistant_path_sanitizer(turn),
        )
        try:
            async with asyncio.timeout(settings.turn_timeout_seconds):
                async for event in engine.run_turn(request):
                    await self._handle_engine_event(
                        turn,
                        raw,
                        event,
                        sanitizer,
                        assistant_stream,
                    )
        except TimeoutError:
            raw.timed_out = True
            await self._safe_cancel(engine, turn.turn_id)
        except asyncio.CancelledError:
            await self._safe_cancel(engine, turn.turn_id)
            raise
        except Exception:
            logger.error("Generation engine raised an unexpected error")
            raw.error = EngineError(
                ErrorCode.INTERNAL_ERROR.value,
                "The agent turn failed unexpectedly.",
            )
        await self._flush_assistant_deltas(turn, assistant_stream)
        return self._normalize_outcome(raw, turn)

    def _activity_sanitizer(self, turn: ActiveTurn) -> ActivitySanitizer:
        """Build defense-in-depth sanitizer for one turn's public activity frames."""
        workspace_path: Path | None = None
        with contextlib.suppress(Exception):
            workspace_path = self._workspace.workspace_path(
                uuid.UUID(turn.session_id),
            )
        return ActivitySanitizer(
            secrets=clean_secrets(
                (
                    settings.deepseek_api_key,
                    settings.worker_token,
                    settings.internal_token,
                    settings.db_pass,
                    settings.redis_pass,
                ),
            ),
            path_rules=build_path_rules(
                workspace_path=workspace_path,
                session_id=turn.session_id,
                data_dir=self._workspace.data_dir,
            ),
        )

    def _assistant_path_sanitizer(
        self,
        turn: ActiveTurn,
    ) -> AssistantPathSanitizer:
        """Build assistant chat text path rules for one session turn."""
        workspace_path: Path | None = None
        with contextlib.suppress(Exception):
            workspace_path = self._workspace.workspace_path(
                uuid.UUID(turn.session_id),
            )
        return AssistantPathSanitizer.for_workspace(
            workspace_path=workspace_path,
            session_id=turn.session_id,
            data_dir=self._workspace.data_dir,
        )

    async def _flush_assistant_deltas(
        self,
        turn: ActiveTurn,
        assistant_stream: StreamingAssistantPathSanitizer,
    ) -> None:
        """Broadcast any assistant suffix held back by the stream sanitizer."""
        emitted = assistant_stream.flush()
        if not emitted:
            return
        await self._hub.broadcast(
            turn.session_id,
            {
                "type": "assistant_delta",
                "turn_id": turn.turn_id,
                "text": emitted,
            },
        )

    @staticmethod
    def _progress_object(
        *,
        stage: str,
        title: str,
        detail: str | None,
        plan: list[dict[str, str]],
        status: str,
        source: str,
        now: datetime,
    ) -> dict[str, object]:
        """Build one progress snapshot payload without sequence metadata."""
        return {
            "stage": stage,
            "title": title,
            "detail": detail,
            "plan": [dict(item) for item in plan],
            "status": status,
            "source": source,
            "updated_at": format_iso_utc(now),
        }

    def _initial_progress(self, turn: ActiveTurn) -> dict[str, object]:
        """Create and store the initial derived progress snapshot (seq 1)."""
        queued = turn.state == "queued"
        title, detail = derived_progress_text("analyzing", queued=queued)
        progress = self._progress_object(
            stage="analyzing",
            title=title,
            detail=detail,
            plan=[],
            status="running",
            source="derived",
            now=utc_now(),
        )
        turn.progress = progress
        turn.progress_seq = 1
        turn.derived_stage = "analyzing"
        return progress

    async def _persist_progress_best_effort(
        self,
        turn: ActiveTurn,
        progress: dict[str, object],
    ) -> None:
        """Upsert the turn's latest/final progress; failures never fail the turn."""
        try:
            async with self._db() as db:
                row = await db.get(TurnProgress, uuid.UUID(turn.turn_id))
                now = utc_now()
                if row is None:
                    db.add(
                        TurnProgress(
                            turn_id=uuid.UUID(turn.turn_id),
                            progress=dict(progress),
                            updated_at=now,
                        ),
                    )
                else:
                    row.progress = dict(progress)
                    row.updated_at = now
                turn_row = await db.get(Turn, uuid.UUID(turn.turn_id))
                if turn_row is not None:
                    turn_row.updated_at = next_after(turn_row.updated_at, now)
                await db.commit()
        except Exception:
            logger.error("Failed to persist turn progress")

    async def _persist_turn_activity_new(
        self,
        turn: ActiveTurn,
        position: int,
        item: dict[str, object],
    ) -> bool:
        """Insert one retained activity item; return False on persistence error."""
        try:
            async with self._db() as db:
                now = utc_now()
                raw_step = item.get("step", 0)
                step_value = raw_step if isinstance(raw_step, int) else 0
                db.add(
                    TurnActivity(
                        turn_id=uuid.UUID(turn.turn_id),
                        position=position,
                        kind=str(item.get("kind", "")),
                        step=step_value,
                        call_id=item.get("call_id")
                        if isinstance(item.get("call_id"), str)
                        else None,
                        name=(
                            item.get("name")
                            if isinstance(item.get("name"), str)
                            else None
                        ),
                        text=(
                            item.get("text")
                            if isinstance(item.get("text"), str)
                            else None
                        ),
                        arguments=(
                            item.get("arguments")
                            if isinstance(item.get("arguments"), str)
                            else None
                        ),
                        is_error=(
                            item.get("is_error")
                            if isinstance(item.get("is_error"), bool)
                            else None
                        ),
                        summary=(
                            item.get("summary")
                            if isinstance(item.get("summary"), str)
                            else None
                        ),
                    ),
                )
                turn_row = await db.get(Turn, uuid.UUID(turn.turn_id))
                if turn_row is not None:
                    turn_row.updated_at = next_after(turn_row.updated_at, now)
                await db.commit()
            return True
        except Exception:
            logger.error("Failed to persist turn activity")
            return False

    async def _persist_turn_activity_thinking(
        self,
        turn: ActiveTurn,
        position: int,
        text: str,
    ) -> bool:
        """Update one persisted thinking item; return False on persistence error."""
        try:
            async with self._db() as db:
                row = await db.get(
                    TurnActivity,
                    (uuid.UUID(turn.turn_id), position),
                )
                if row is None:
                    return False
                now = utc_now()
                row.text = text
                turn_row = await db.get(Turn, uuid.UUID(turn.turn_id))
                if turn_row is not None:
                    turn_row.updated_at = next_after(turn_row.updated_at, now)
                await db.commit()
            return True
        except Exception:
            logger.error("Failed to update persisted thinking activity")
            return False

    async def _persist_activity_truncated(self, turn: ActiveTurn) -> None:
        """Persist the turn's activity_truncated flag best effort."""
        try:
            async with self._db() as db:
                turn_row = await db.get(Turn, uuid.UUID(turn.turn_id))
                if turn_row is None:
                    return
                now = utc_now()
                turn_row.activity_truncated = True
                turn_row.updated_at = next_after(turn_row.updated_at, now)
                await db.commit()
        except Exception:
            logger.error("Failed to persist activity truncation flag")

    async def _handle_plan_event(
        self,
        turn: ActiveTurn,
        event: EnginePlan,
        sanitizer: ActivitySanitizer,
    ) -> None:
        """Validate, persist, and broadcast one accepted propose_plan event."""
        if turn.kind != "planning":
            return
        sanitized = sanitize_plan_payload(
            {
                "title": event.title,
                "summary": event.summary,
                "steps": event.steps,
            },
            sanitizer,
        )
        if sanitized is None:
            logger.info("Ignored an invalid internal plan event")
            return
        async with (
            self._session_lock_guard(turn.session_id),
            self._hub.locked(turn.session_id) as scope,
        ):
            if turn.final_progress_done:
                return
            now = utc_now()
            plan_uuid = uuid.uuid4()
            plan_json: dict[str, object] | None = None
            try:
                async with self._db() as db:
                    await db.execute(
                        sa_delete(Plan).where(
                            Plan.turn_id == uuid.UUID(turn.turn_id),
                            Plan.status == PlanStatus.PENDING,
                        ),
                    )
                    plan = Plan(
                        plan_id=plan_uuid,
                        turn_id=uuid.UUID(turn.turn_id),
                        session_id=uuid.UUID(turn.session_id),
                        title=str(sanitized["title"]),
                        summary=str(sanitized["summary"]),
                        steps=list(sanitized["steps"])
                        if isinstance(sanitized["steps"], list)
                        else [],
                        status=PlanStatus.PENDING,
                        created_at=now,
                        decided_at=None,
                    )
                    db.add(plan)
                    turn_row = await db.get(Turn, uuid.UUID(turn.turn_id))
                    if turn_row is not None:
                        turn_row.updated_at = next_after(turn_row.updated_at, now)
                    plan_json = serialize_plan(plan)
                    await db.commit()
            except Exception:
                logger.error("Failed to persist accepted plan")
                return
            if plan_json is None:
                return
            turn.pending_plan = plan_json
            await scope.broadcast(
                {
                    "type": "plan",
                    "session_id": turn.session_id,
                    "turn_id": turn.turn_id,
                    "plan": plan_json,
                },
            )

    async def _publish_derived_progress_locked(
        self,
        turn: ActiveTurn,
        target_stage: str | None = None,
    ) -> None:
        """Update derived progress under the session lock without spam."""
        async with self._hub.locked(turn.session_id) as scope:
            if turn.model_progress or turn.final_progress_done:
                return
            if target_stage is not None:
                turn.derived_stage = promote_derived_stage(
                    turn.derived_stage,
                    target_stage,
                )
            stage = turn.derived_stage
            title, detail = derived_progress_text(
                stage,
                queued=turn.state == "queued" and stage == "analyzing",
            )
            existing = turn.progress
            if (
                existing is not None
                and existing.get("stage") == stage
                and existing.get("title") == title
                and existing.get("detail") == detail
                and existing.get("plan") == []
                and existing.get("status") == "running"
                and existing.get("source") == "derived"
            ):
                return
            progress = self._progress_object(
                stage=stage,
                title=title,
                detail=detail,
                plan=[],
                status="running",
                source="derived",
                now=utc_now(),
            )
            turn.progress_seq += 1
            turn.progress = progress
            await self._persist_progress_best_effort(turn, progress)
            frame = make_progress_frame(
                session_id=turn.session_id,
                turn_id=turn.turn_id,
                seq=turn.progress_seq,
                progress=progress,
            )
            await scope.publish_progress(frame)

    async def _emit_derived_progress(
        self,
        turn: ActiveTurn,
        target_stage: str | None = None,
    ) -> None:
        """Serialize one derived update with acceptance and finalization."""
        async with self._session_lock_guard(turn.session_id):
            await self._publish_derived_progress_locked(turn, target_stage)

    async def _handle_model_progress(
        self,
        turn: ActiveTurn,
        event: EngineProgress,
        sanitizer: ActivitySanitizer,
    ) -> None:
        """Validate, sanitize, and publish one report_progress update."""
        raw = {
            "stage": event.stage,
            "title": event.title,
            "detail": event.detail,
            "plan": event.plan,
        }
        sanitized = sanitize_progress_payload(raw, sanitizer)
        if sanitized is None:
            logger.info("Ignored an invalid internal progress event")
            return
        async with (
            self._session_lock_guard(turn.session_id),
            self._hub.locked(turn.session_id) as scope,
        ):
            if turn.final_progress_done:
                return
            turn.model_progress = True
            progress = self._progress_object(
                stage=str(sanitized["stage"]),
                title=str(sanitized["title"]),
                detail=(
                    str(sanitized["detail"])
                    if isinstance(sanitized["detail"], str)
                    else None
                ),
                plan=list(sanitized["plan"])
                if isinstance(sanitized["plan"], list)
                else [],
                status="running",
                source="model",
                now=utc_now(),
            )
            turn.progress_seq += 1
            turn.progress = progress
            await self._persist_progress_best_effort(turn, progress)
            frame = make_progress_frame(
                session_id=turn.session_id,
                turn_id=turn.turn_id,
                seq=turn.progress_seq,
                progress=progress,
            )
            await scope.publish_progress(frame)

    @staticmethod
    def _final_status_from_frames(frames: list[dict[str, object]]) -> str:
        """Map the turn_finished reason in frames to a final progress status."""
        for frame in frames:
            if frame.get("type") != "turn_finished":
                continue
            reason = frame.get("finish_reason")
            if reason == "completed":
                return "done"
            if reason == "cancelled":
                return "cancelled"
            return "error"
        return "error"

    def _final_progress_frame(
        self,
        turn: ActiveTurn,
        final_status: str,
    ) -> dict[str, object]:
        """Create the terminal progress frame, keeping the latest snapshot state."""
        existing = turn.progress
        stage = "analyzing"
        title = ""
        detail: str | None = None
        plan: list[dict[str, str]] = []
        source = "derived"
        if existing is not None:
            raw_stage = existing.get("stage")
            if isinstance(raw_stage, str) and raw_stage in PROGRESS_STAGES:
                stage = raw_stage
            raw_title = existing.get("title")
            if isinstance(raw_title, str):
                title = raw_title
            raw_detail = existing.get("detail")
            if isinstance(raw_detail, str):
                detail = raw_detail
            raw_plan = existing.get("plan")
            if isinstance(raw_plan, list):
                plan = [dict(item) for item in raw_plan if isinstance(item, dict)]
            raw_source = existing.get("source")
            if isinstance(raw_source, str) and raw_source in PROGRESS_SOURCES:
                source = raw_source
        if not title:
            title, fallback_detail = derived_final_fallback_text(final_status)
            if detail is None:
                detail = fallback_detail
        progress = self._progress_object(
            stage=stage,
            title=title,
            detail=detail,
            plan=plan,
            status=final_status,
            source=source,
            now=utc_now(),
        )
        turn.progress_seq += 1
        turn.progress = progress
        turn.final_progress_done = True
        return make_progress_frame(
            session_id=turn.session_id,
            turn_id=turn.turn_id,
            seq=turn.progress_seq,
            progress=progress,
        )

    async def _broadcast_final_frames_locked(
        self,
        scope: Any,
        turn: ActiveTurn,
        frames: list[dict[str, object]],
    ) -> None:
        """Broadcast frames with final progress immediately before turn_finished."""
        final_status = self._final_status_from_frames(frames)
        if not turn.final_progress_done:
            final_frame = self._final_progress_frame(turn, final_status)
        else:
            final_frame = None
        cut = next(
            (
                index
                for index, frame in enumerate(frames)
                if frame.get("type") == "turn_finished"
            ),
            len(frames),
        )

        async def _finalize_progress(
            frame: dict[str, object],
        ) -> None:
            if isinstance(turn.progress, dict):
                await self._persist_progress_best_effort(turn, turn.progress)
            await scope.finalize_progress(frame)

        try:
            if cut == len(frames) and final_frame is not None:
                await _finalize_progress(final_frame)
                final_frame = None
            for index, frame in enumerate(frames):
                if index == cut and final_frame is not None:
                    await _finalize_progress(final_frame)
                    final_frame = None
                await scope.broadcast(frame)
            if final_frame is not None:
                await _finalize_progress(final_frame)
        finally:
            scope.clear_progress()
            scope.clear_activity()
            scope.clear_active_turn()

    async def _handle_tool_progress_trigger(
        self,
        turn: ActiveTurn,
        name: str,
        arguments: str,
    ) -> None:
        """Derive a progress stage trigger from one public tool call."""
        trigger = classify_derived_tool_trigger(name, arguments)
        if trigger == "planning" and turn.mutation_seen:
            return
        if trigger == "building":
            turn.mutation_seen = True
        if trigger is not None:
            await self._emit_derived_progress(turn, trigger)

    async def _handle_engine_event(  # noqa: C901
        self,
        turn: ActiveTurn,
        raw: _RawEngineResult,
        event: object,
        sanitizer: ActivitySanitizer,
        assistant_stream: StreamingAssistantPathSanitizer,
    ) -> None:
        """Broadcast deltas/activity and record terminal engine signals."""
        if isinstance(event, EngineDelta):
            if event.text:
                emitted = assistant_stream.feed(
                    sanitize_text_encoding(event.text),
                )
                if emitted:
                    await self._hub.broadcast(
                        turn.session_id,
                        {
                            "type": "assistant_delta",
                            "turn_id": turn.turn_id,
                            "text": emitted,
                        },
                    )
            return
        if isinstance(event, EngineProgress):
            await self._handle_model_progress(turn, event, sanitizer)
            return
        if isinstance(event, EnginePlan):
            await self._handle_plan_event(turn, event, sanitizer)
            return
        if isinstance(
            event,
            (
                EngineThinkingDelta,
                EngineThinkingEnd,
                EngineToolCall,
                EngineToolResult,
            ),
        ):
            await self._handle_activity_event(turn, event, sanitizer)
            return
        if isinstance(event, EngineCompleted):
            await self._flush_assistant_deltas(turn, assistant_stream)
            raw.completed = event
            if not turn.cancel_requested:
                await self._emit_derived_progress(turn, "wrapping_up")
        elif isinstance(event, EngineCancelled):
            raw.cancelled = True
        elif isinstance(event, EngineError):
            raw.error = event

    async def _handle_activity_event(  # noqa: C901, PLR0911, PLR0912
        self,
        turn: ActiveTurn,
        event: EngineActivity,
        sanitizer: ActivitySanitizer,
    ) -> None:
        """Broadcast one engine activity event as its frozen public frame(s)."""
        if isinstance(event, EngineThinkingDelta):
            await self._handle_thinking_delta(turn, event, sanitizer)
        elif isinstance(event, EngineThinkingEnd):
            if valid_step(event.step) is not None:
                await self._hub.broadcast(
                    turn.session_id,
                    {
                        "type": "thinking_end",
                        "turn_id": turn.turn_id,
                        "step": event.step,
                    },
                )
        elif isinstance(event, EngineToolCall):
            if (
                valid_step(event.step) is None
                or not isinstance(event.call_id, str)
                or not isinstance(event.name, str)
                or not isinstance(event.arguments, str)
            ):
                return
            call_id = sanitizer.call_id(event.call_id)
            if not call_id:
                return
            normalized_name = sanitizer.tool_name(event.name) or "unknown"
            if (
                event.name in CONTROL_TOOL_NAMES
                or normalized_name in CONTROL_TOOL_NAMES
            ):
                turn.control_call_ids.add(call_id)
                return
            if turn.kind == "planning" and (
                event.name not in PLANNING_TOOL_ALLOWLIST
                or normalized_name != event.name
                or event.name.strip() != event.name
            ):
                turn.suppressed_call_ids.add(call_id)
                return
            turn.tool_call_names[call_id] = event.name
            await self._persist_and_broadcast_tool_call(
                turn,
                event,
                sanitizer,
                call_id,
            )
            await self._handle_tool_progress_trigger(
                turn,
                event.name,
                event.arguments,
            )
        elif isinstance(event, EngineToolResult):
            if (
                valid_step(event.step) is None
                or not isinstance(event.call_id, str)
                or not isinstance(event.name, str)
                or not isinstance(event.is_error, bool)
                or not isinstance(event.summary, str)
            ):
                return
            call_id = sanitizer.call_id(event.call_id)
            if not call_id:
                return
            normalized_name = sanitizer.tool_name(event.name) or "unknown"
            if (
                event.name in CONTROL_TOOL_NAMES
                or normalized_name in CONTROL_TOOL_NAMES
                or call_id in turn.control_call_ids
            ):
                turn.control_call_ids.discard(call_id)
                turn.tool_call_names.pop(call_id, None)
                return
            if call_id in turn.suppressed_call_ids:
                turn.suppressed_call_ids.discard(call_id)
                turn.tool_call_names.pop(call_id, None)
                return
            correlated_name = turn.tool_call_names.get(call_id)
            if correlated_name is not None and correlated_name != event.name:
                return
            if turn.kind == "planning" and (
                event.name not in PLANNING_TOOL_ALLOWLIST
                or normalized_name != event.name
                or event.name.strip() != event.name
            ):
                return
            turn.tool_call_names.pop(call_id, None)
            await self._persist_and_broadcast_tool_result(
                turn,
                event,
                sanitizer,
                call_id,
            )

    async def _set_activity_truncated(self, turn: ActiveTurn) -> None:
        """Mark activity truncated and persist the flag best effort."""
        if turn.activity_truncated:
            return
        turn.activity_truncated = True
        await self._persist_activity_truncated(turn)

    @staticmethod
    def _set_activity_snapshot(scope: Any, turn: ActiveTurn) -> None:
        """Store the active turn's retained activity snapshot under the lock."""
        scope.set_activity(
            {
                "type": "activity_snapshot",
                "session_id": turn.session_id,
                "turn_id": turn.turn_id,
                "activity": [dict(item) for item in turn.activity_items],
                "truncated": turn.activity_truncated,
            },
        )

    async def _handle_thinking_delta(  # noqa: C901, PLR0912
        self,
        turn: ActiveTurn,
        event: EngineThinkingDelta,
        sanitizer: ActivitySanitizer,
    ) -> None:
        """Persist bounded thinking aggregation and broadcast live frames."""
        step = valid_step(event.step)
        if step is None or not isinstance(event.text, str):
            return
        frames = sanitizer.thinking_frames(event.text)
        if not frames:
            return
        chunk_text = "".join(frames)
        async with (
            self._session_lock_guard(turn.session_id),
            self._hub.locked(turn.session_id) as scope,
        ):
            snapshot_dirty = False
            position = turn.activity_thinking_positions.get(step)
            if step in turn.activity_thinking_omitted:
                pass
            elif position is not None:
                if step not in turn.activity_thinking_frozen:
                    existing = turn.activity_items[position]
                    raw_old_text = existing.get("text")
                    old_text = raw_old_text if isinstance(raw_old_text, str) else ""
                    combined = old_text + chunk_text
                    exceeded = len(combined) > MAX_THINKING_CODE_POINTS
                    new_text = (
                        truncate_with_marker(combined, MAX_THINKING_CODE_POINTS)
                        if exceeded
                        else combined
                    )
                    if await self._persist_turn_activity_thinking(
                        turn,
                        position,
                        new_text,
                    ):
                        existing["text"] = new_text
                        snapshot_dirty = True
                        if exceeded:
                            turn.activity_thinking_frozen.add(step)
                            await self._set_activity_truncated(turn)
                            snapshot_dirty = True
                    else:
                        turn.activity_thinking_omitted.add(step)
            elif step not in turn.activity_thinking_omitted:
                if len(turn.activity_items) >= MAX_ACTIVITY_ITEMS:
                    await self._set_activity_truncated(turn)
                    snapshot_dirty = True
                else:
                    exceeded = len(chunk_text) > MAX_THINKING_CODE_POINTS
                    new_text = (
                        truncate_with_marker(chunk_text, MAX_THINKING_CODE_POINTS)
                        if exceeded
                        else chunk_text
                    )
                    item: dict[str, object] = {
                        "kind": "thinking",
                        "step": step,
                        "text": new_text,
                    }
                    new_position = len(turn.activity_items)
                    if await self._persist_turn_activity_new(
                        turn,
                        new_position,
                        item,
                    ):
                        turn.activity_items.append(item)
                        turn.activity_thinking_positions[step] = new_position
                        snapshot_dirty = True
                        if exceeded:
                            turn.activity_thinking_frozen.add(step)
                            await self._set_activity_truncated(turn)
                    else:
                        turn.activity_thinking_omitted.add(step)
            if snapshot_dirty:
                self._set_activity_snapshot(scope, turn)
            for text in frames:
                await scope.broadcast(
                    {
                        "type": "thinking_delta",
                        "turn_id": turn.turn_id,
                        "step": step,
                        "text": text,
                    },
                )

    async def _persist_and_broadcast_tool_call(
        self,
        turn: ActiveTurn,
        event: EngineToolCall,
        sanitizer: ActivitySanitizer,
        call_id: str,
    ) -> None:
        """Persist and broadcast one sanitized bounded tool_call frame."""
        step = valid_step(event.step)
        if (
            step is None
            or not isinstance(event.name, str)
            or not isinstance(event.arguments, str)
        ):
            return
        name = sanitizer.tool_name(event.name) or "unknown"
        arguments = sanitizer.tool_arguments(event.arguments)
        frame: dict[str, object] = {
            "type": "tool_call",
            "turn_id": turn.turn_id,
            "step": step,
            "call_id": call_id,
            "name": name,
            "arguments": arguments,
        }
        async with (
            self._session_lock_guard(turn.session_id),
            self._hub.locked(turn.session_id) as scope,
        ):
            snapshot_dirty = False
            if len(turn.activity_items) >= MAX_ACTIVITY_ITEMS:
                await self._set_activity_truncated(turn)
                snapshot_dirty = True
            else:
                item: dict[str, object] = {
                    "kind": "tool_call",
                    "step": step,
                    "call_id": call_id,
                    "name": name,
                    "arguments": arguments,
                }
                new_position = len(turn.activity_items)
                if await self._persist_turn_activity_new(
                    turn,
                    new_position,
                    item,
                ):
                    turn.activity_items.append(item)
                    snapshot_dirty = True
            if snapshot_dirty:
                self._set_activity_snapshot(scope, turn)
            await scope.broadcast(frame)

    async def _persist_and_broadcast_tool_result(
        self,
        turn: ActiveTurn,
        event: EngineToolResult,
        sanitizer: ActivitySanitizer,
        call_id: str,
    ) -> None:
        """Persist and broadcast one sanitized bounded tool_result frame."""
        step = valid_step(event.step)
        if (
            step is None
            or not isinstance(event.name, str)
            or not isinstance(event.is_error, bool)
            or not isinstance(event.summary, str)
        ):
            return
        name = sanitizer.tool_name(event.name) or "unknown"
        summary = sanitizer.tool_summary(event.summary)
        frame: dict[str, object] = {
            "type": "tool_result",
            "turn_id": turn.turn_id,
            "step": step,
            "call_id": call_id,
            "name": name,
            "is_error": event.is_error,
            "summary": summary,
        }
        async with (
            self._session_lock_guard(turn.session_id),
            self._hub.locked(turn.session_id) as scope,
        ):
            snapshot_dirty = False
            if len(turn.activity_items) >= MAX_ACTIVITY_ITEMS:
                await self._set_activity_truncated(turn)
                snapshot_dirty = True
            else:
                item: dict[str, object] = {
                    "kind": "tool_result",
                    "step": step,
                    "call_id": call_id,
                    "name": name,
                    "is_error": event.is_error,
                    "summary": summary,
                }
                new_position = len(turn.activity_items)
                if await self._persist_turn_activity_new(
                    turn,
                    new_position,
                    item,
                ):
                    turn.activity_items.append(item)
                    snapshot_dirty = True
            if snapshot_dirty:
                self._set_activity_snapshot(scope, turn)
            await scope.broadcast(frame)

    def _normalize_outcome(
        self,
        raw: _RawEngineResult,
        turn: ActiveTurn,
    ) -> TurnOutcome:
        """Resolve raw engine signals into the contract turn outcome."""
        outcome: TurnOutcome
        if raw.timed_out:
            outcome = TurnOutcome(
                kind="error",
                error_code="timeout",
                error_message="The generation timed out.",
            )
        elif raw.completed is not None and not turn.cancel_requested:
            outcome = TurnOutcome(kind="completed", final_text=raw.completed.final_text)
        elif raw.cancelled or turn.cancel_requested:
            outcome = TurnOutcome(kind="cancelled")
        elif raw.error is not None:
            code = self._valid_error_code(raw.error.code)
            if is_session_token_limit_error(
                code=raw.error.code,
                message=raw.error.message,
            ):
                code = SESSION_TOKEN_LIMIT_CODE
                message = SESSION_TOKEN_LIMIT_MESSAGE
            elif is_user_token_limit_error(
                code=raw.error.code,
                message=raw.error.message,
            ):
                code = USER_TOKEN_LIMIT_CODE
                message = USER_TOKEN_LIMIT_MESSAGE
            elif is_model_request_too_large(
                code=raw.error.code,
                message=raw.error.message,
            ):
                # Defense in depth: never expose raw model-gateway 413 text
                # ("The request body is too large.") as a user-facing turn
                # error / session.last_error (#93).
                logger.warning(
                    "Mapped oversized model request error: "
                    "event=model_error_mapped status=413 session_id=%s "
                    "turn_id=%s error_code=%s original_code=%s",
                    turn.session_id,
                    turn.turn_id,
                    MODEL_REQUEST_TOO_LARGE_CODE,
                    raw.error.code,
                )
                code = MODEL_REQUEST_TOO_LARGE_CODE
                message = MODEL_REQUEST_TOO_LARGE_MESSAGE
            elif code == "planning_guard_unavailable":
                message = PLANNING_GUARD_UNAVAILABLE_MESSAGE
            else:
                message = raw.error.message
            outcome = TurnOutcome(
                kind="error",
                error_code=code,
                error_message=message,
            )
        else:
            outcome = TurnOutcome(
                kind="error",
                error_code=ErrorCode.INTERNAL_ERROR.value,
                error_message="The agent turn ended without a result.",
            )
        if (
            turn.kind == "planning"
            and outcome.kind == "completed"
            and turn.pending_plan is None
        ):
            return TurnOutcome(
                kind="error",
                error_code="plan_missing",
                error_message=PLAN_MISSING_MESSAGE,
            )
        return outcome

    @staticmethod
    def _valid_error_code(code: str) -> str:
        """Normalize engine error codes to the contract enum."""
        return code if code in ALLOWED_ENGINE_ERROR_CODES else "internal_error"

    async def _safe_cancel(self, engine: TurnEngine, turn_id: str) -> None:
        """Cancel an engine turn without masking the original outcome."""
        try:
            await engine.cancel(turn_id)
        except Exception:
            logger.error("Failed to request engine cancellation")

    async def _finish_turn(self, turn: ActiveTurn, outcome: TurnOutcome) -> None:
        """Persist and broadcast the outcome, then start the next queued turn."""
        try:
            async with self._session_lock_guard(turn.session_id):
                async with self._hub.locked(turn.session_id) as scope:
                    frames = await self._persist_and_build_frames(turn, outcome)
                    await self._broadcast_final_frames_locked(
                        scope,
                        turn,
                        frames,
                    )
                async with self._sched_lock:
                    if turn.state == "generating":
                        self._generating_count = max(0, self._generating_count - 1)
                    if self._active.get(turn.session_id) is turn:
                        self._active.pop(turn.session_id, None)
        finally:
            self._evict_session_lock_if_idle(turn.session_id)
        await self._schedule_queued()

    async def _supersede_turn_plan_in_tx(
        self,
        db: AsyncSession,
        turn: ActiveTurn,
        now: datetime,
    ) -> dict[str, object] | None:
        """Supersede an active planning turn's pending plan in one transaction."""
        if turn.kind != "planning":
            return None
        plan = await db.scalar(
            select(Plan)
            .where(
                Plan.turn_id == uuid.UUID(turn.turn_id),
                Plan.status == PlanStatus.PENDING,
            )
            .with_for_update(),
        )
        if plan is None:
            return None
        plan.status = PlanStatus.SUPERSEDED
        plan.decided_at = now
        return serialize_plan(plan)

    @staticmethod
    def _plan_superseded_frame(
        turn: ActiveTurn,
        plan_json: dict[str, object] | None,
    ) -> dict[str, object] | None:
        """Build a plan superseded frame for an active turn's pending plan."""
        if plan_json is None:
            return None
        return {
            "type": "plan",
            "session_id": turn.session_id,
            "turn_id": str(plan_json.get("turn_id", turn.turn_id)),
            "plan": plan_json,
        }

    async def _try_supersede_turn_plan(
        self,
        turn: ActiveTurn,
        now: datetime,
    ) -> dict[str, object] | None:
        """Best-effort plan supersede for abnormal persistence failure paths."""
        if turn.kind != "planning":
            return None
        try:
            async with self._db() as db:
                plan_json = await self._supersede_turn_plan_in_tx(db, turn, now)
                await db.commit()
                return plan_json
        except Exception:
            logger.error("Failed to supersede pending plan")
            return None

    async def _try_persist_turn_terminal(
        self,
        turn: ActiveTurn,
        status: TurnStatus,
        now: datetime,
    ) -> None:
        """Best-effort terminal turn status persistence for failure paths."""
        try:
            async with self._db() as db:
                turn_row = await db.get(Turn, uuid.UUID(turn.turn_id))
                if turn_row is None:
                    return
                turn_row.status = status
                turn_row.updated_at = next_after(turn_row.updated_at, now)
                if turn_row.finished_at is None:
                    turn_row.finished_at = now
                await db.commit()
        except Exception:
            logger.error("Failed to persist terminal turn status")

    async def _persist_and_build_frames(
        self,
        turn: ActiveTurn,
        outcome: TurnOutcome,
    ) -> list[dict[str, object]]:
        """Persist the outcome and return the ordered frames to broadcast."""
        try:
            if outcome.kind == "completed":
                return await self._persist_completed(turn, outcome.final_text)
            if outcome.kind == "cancelled":
                return await self._persist_cancelled(turn)
            return await self._persist_error(turn, outcome)
        except Exception:
            logger.error("Failed to persist turn outcome")
            now = utc_now()
            plan_json = await self._try_supersede_turn_plan(turn, now)
            await self._try_persist_turn_terminal(turn, TurnStatus.ERROR, now)
            message = "The turn result could not be saved."
            session_json = await self._try_mark_session_failed(
                turn.session_id,
                message,
            )
            frames: list[dict[str, object]] = []
            plan_frame = self._plan_superseded_frame(turn, plan_json)
            if plan_frame is not None:
                frames.append(plan_frame)
            frames.append(
                {
                    "type": "turn_finished",
                    "turn_id": turn.turn_id,
                    "turn_kind": turn.kind,
                    "finish_reason": "error",
                    "error": {
                        "code": ErrorCode.INTERNAL_ERROR.value,
                        "message": message,
                    },
                },
            )
            if session_json is not None:
                frames.append({"type": "session", "session": session_json})
            frames.append(
                {
                    "type": "status",
                    "session_id": turn.session_id,
                    "status": SessionStatus.FAILED.value,
                },
            )
            return frames

    async def _persist_completed(
        self,
        turn: ActiveTurn,
        final_text: str,
    ) -> list[dict[str, object]]:
        """Persist a completed turn (assistant row only for non-empty text)."""
        now = utc_now()
        final_text = sanitize_text_encoding(final_text)
        assistant_sanitizer = self._assistant_path_sanitizer(turn)
        final_text = assistant_sanitizer.sanitize(final_text)
        assistant_json: dict[str, object] | None = None
        async with self._db() as db:
            session = await db.get(Session, uuid.UUID(turn.session_id))
            if session is None:
                raise RuntimeError("Session disappeared during turn")
            turn_row = await db.get(Turn, uuid.UUID(turn.turn_id))
            if turn_row is None:
                raise RuntimeError("Turn record disappeared during turn")
            if final_text and final_text.strip():
                last_at = await db.scalar(
                    select(func.max(Message.created_at)).where(
                        Message.session_id == session.id,
                    ),
                )
                assistant_message = Message(
                    id=uuid.uuid4(),
                    session_id=session.id,
                    role=MessageRole.ASSISTANT,
                    content=final_text,
                    turn_id=uuid.UUID(turn.turn_id),
                    created_at=next_after(last_at, now),
                )
                db.add(assistant_message)
                assistant_json = serialize_message(
                    assistant_message,
                    assistant_path_sanitizer=assistant_sanitizer,
                )
            if turn.kind == "planning":
                pending_plan = await db.scalar(
                    select(Plan).where(
                        Plan.turn_id == uuid.UUID(turn.turn_id),
                        Plan.status == PlanStatus.PENDING,
                    ),
                )
                if pending_plan is None:
                    raise RuntimeError("Planning turn completed without a plan")
                session.status = SessionStatus.AWAITING_PLAN
            else:
                session.status = SessionStatus.IDLE
            session.last_error = None
            session.updated_at = next_after(session.updated_at, now)
            turn_row.status = TurnStatus.COMPLETED
            turn_row.updated_at = next_after(turn_row.updated_at, now)
            turn_row.finished_at = now
            await db.commit()
            session_json = serialize_session(session)
        return self._completed_frames(turn, assistant_json, session_json)

    @staticmethod
    def _completed_frames(
        turn: ActiveTurn,
        assistant_json: dict[str, object] | None,
        session_json: dict[str, object],
    ) -> list[dict[str, object]]:
        """Build ordered completed-turn frames."""
        frames: list[dict[str, object]] = []
        if assistant_json is not None:
            frames.append(
                {
                    "type": "assistant_message",
                    "turn_id": turn.turn_id,
                    "message": assistant_json,
                },
            )
        session_status = str(session_json.get("status", SessionStatus.IDLE.value))
        frames.extend(
            [
                {
                    "type": "turn_finished",
                    "turn_id": turn.turn_id,
                    "turn_kind": turn.kind,
                    "finish_reason": "completed",
                },
                {"type": "session", "session": session_json},
                {
                    "type": "status",
                    "session_id": turn.session_id,
                    "status": session_status,
                },
            ],
        )
        return frames

    async def _persist_cancelled(self, turn: ActiveTurn) -> list[dict[str, object]]:
        """Persist a running turn cancelled mid-flight."""
        now = utc_now()
        async with self._db() as db:
            session = await db.get(Session, uuid.UUID(turn.session_id))
            if session is None:
                raise RuntimeError("Session disappeared during turn")
            turn_row = await db.get(Turn, uuid.UUID(turn.turn_id))
            if turn_row is None:
                raise RuntimeError("Turn record disappeared during turn")
            plan_json = await self._supersede_turn_plan_in_tx(db, turn, now)
            session.status = SessionStatus.IDLE
            session.last_error = None
            session.updated_at = next_after(session.updated_at, now)
            turn_row.status = TurnStatus.CANCELLED
            turn_row.updated_at = next_after(turn_row.updated_at, now)
            turn_row.finished_at = now
            await db.commit()
            session_json = serialize_session(session)
        frames: list[dict[str, object]] = []
        plan_frame = self._plan_superseded_frame(turn, plan_json)
        if plan_frame is not None:
            frames.append(plan_frame)
        frames.extend(
            [
                {
                    "type": "turn_finished",
                    "turn_id": turn.turn_id,
                    "turn_kind": turn.kind,
                    "finish_reason": "cancelled",
                },
                {"type": "session", "session": session_json},
                {
                    "type": "status",
                    "session_id": turn.session_id,
                    "status": SessionStatus.IDLE.value,
                },
            ],
        )
        return frames

    async def _persist_error(
        self,
        turn: ActiveTurn,
        outcome: TurnOutcome,
    ) -> list[dict[str, object]]:
        """Persist a failed turn's session state and error frames."""
        code = self._valid_error_code(outcome.error_code or "internal_error")
        if is_session_token_limit_error(
            code=code,
            message=outcome.error_message,
        ):
            code = SESSION_TOKEN_LIMIT_CODE
            message = SESSION_TOKEN_LIMIT_MESSAGE
        elif is_user_token_limit_error(
            code=code,
            message=outcome.error_message,
        ):
            code = USER_TOKEN_LIMIT_CODE
            message = USER_TOKEN_LIMIT_MESSAGE
        elif code == "planning_guard_unavailable":
            message = PLANNING_GUARD_UNAVAILABLE_MESSAGE
        elif code == "plan_missing":
            message = PLAN_MISSING_MESSAGE
        else:
            message = sanitize_error_message(outcome.error_message)
            if is_model_request_too_large(message=message):
                # Defense in depth if an outcome bypassed _normalize_outcome.
                logger.warning(
                    "Mapped oversized model request error: "
                    "event=model_error_mapped status=413 session_id=%s "
                    "turn_id=%s error_code=%s original_code=%s",
                    turn.session_id,
                    turn.turn_id,
                    MODEL_REQUEST_TOO_LARGE_CODE,
                    code,
                )
                code = MODEL_REQUEST_TOO_LARGE_CODE
                message = MODEL_REQUEST_TOO_LARGE_MESSAGE
        now = utc_now()
        async with self._db() as db:
            session = await db.get(Session, uuid.UUID(turn.session_id))
            if session is None:
                raise RuntimeError("Session disappeared during turn")
            turn_row = await db.get(Turn, uuid.UUID(turn.turn_id))
            if turn_row is None:
                raise RuntimeError("Turn record disappeared during turn")
            plan_json = await self._supersede_turn_plan_in_tx(db, turn, now)
            session.status = SessionStatus.FAILED
            session.last_error = message
            session.updated_at = next_after(session.updated_at, now)
            turn_row.status = TurnStatus.ERROR
            turn_row.updated_at = next_after(turn_row.updated_at, now)
            turn_row.finished_at = now
            await db.commit()
            session_json = serialize_session(session)
        frames: list[dict[str, object]] = []
        plan_frame = self._plan_superseded_frame(turn, plan_json)
        if plan_frame is not None:
            frames.append(plan_frame)
        frames.extend(
            [
                {
                    "type": "turn_finished",
                    "turn_id": turn.turn_id,
                    "turn_kind": turn.kind,
                    "finish_reason": "error",
                    "error": {"code": code, "message": message},
                },
                {"type": "session", "session": session_json},
                {
                    "type": "status",
                    "session_id": turn.session_id,
                    "status": SessionStatus.FAILED.value,
                },
            ],
        )
        return frames

    async def _schedule_queued(self) -> None:
        """Start queued turns in FIFO order while generation slots are free."""
        async with self._scheduler_lock:
            while True:
                turn = await self._reserve_next_queued_turn()
                if turn is None:
                    return
                await self._start_queued_turn(turn)

    async def _reserve_next_queued_turn(self) -> ActiveTurn | None:
        """Reserve a generation slot for the next ready FIFO queued turn."""
        async with self._sched_lock:
            if self._shutting_down:
                return None
            if (
                self._generating_count >= self._max_concurrent_turns()
                or not self._queue
            ):
                return None
            turn = self._queue[0]
            if turn.pending:
                return None
            self._queue.popleft()
            self._generating_count += 1
            turn.state = "generating"
            self._active[turn.session_id] = turn
            return turn

    async def _start_queued_turn(self, turn: ActiveTurn) -> None:
        """Transition a reserved queued turn to generating and start it."""
        try:
            async with self._session_lock_guard(turn.session_id):
                async with self._sched_lock:
                    if self._shutting_down:
                        return
                try:
                    owner_active = await self._is_owner_active(turn.session_id)
                except Exception:
                    logger.error(
                        "Failed to verify session owner status before queued start",
                    )
                    await self._fail_queued_start_locked(turn)
                    return
                if not owner_active:
                    await self._finish_queued_cancel_locked(turn)
                    async with self._sched_lock:
                        self._generating_count = max(0, self._generating_count - 1)
                        if self._active.get(turn.session_id) is turn:
                            self._active.pop(turn.session_id, None)
                    return
                async with self._hub.locked(turn.session_id) as scope:
                    session_json: dict[str, object] | None = None
                    try:
                        session_json = await self._update_session_status(
                            turn.session_id,
                            SessionStatus.GENERATING,
                            None,
                        )
                        if session_json is None:
                            raise RuntimeError(
                                "Session disappeared before queued start",
                            )
                    except Exception:
                        logger.error("Failed to start queued turn")
                        await self._fail_queued_start_locked(turn)
                        return
                    await scope.broadcast(
                        {"type": "session", "session": session_json},
                    )
                    await scope.broadcast(
                        {
                            "type": "status",
                            "session_id": turn.session_id,
                            "status": SessionStatus.GENERATING.value,
                        },
                    )
                    await self._publish_derived_progress_locked(turn, "analyzing")
                async with self._sched_lock:
                    if self._shutting_down:
                        return
                await self._start_task(turn)
        finally:
            self._evict_session_lock_if_idle(turn.session_id)

    async def _fail_queued_start_locked(self, turn: ActiveTurn) -> None:
        """Attempt safe failure persistence/broadcast for a queued start error."""
        message = "The queued turn could not be started."
        now = utc_now()
        async with self._hub.locked(turn.session_id) as scope:
            plan_json = await self._try_supersede_turn_plan(turn, now)
            await self._try_persist_turn_terminal(turn, TurnStatus.ERROR, now)
            session_json = await self._try_mark_session_failed(
                turn.session_id,
                message,
            )
            frames: list[dict[str, object]] = []
            plan_frame = self._plan_superseded_frame(turn, plan_json)
            if plan_frame is not None:
                frames.append(plan_frame)
            frames.append(
                {
                    "type": "turn_finished",
                    "turn_id": turn.turn_id,
                    "turn_kind": turn.kind,
                    "finish_reason": "error",
                    "error": {
                        "code": ErrorCode.INTERNAL_ERROR.value,
                        "message": message,
                    },
                },
            )
            if session_json is not None:
                frames.append({"type": "session", "session": session_json})
            frames.append(
                {
                    "type": "status",
                    "session_id": turn.session_id,
                    "status": SessionStatus.FAILED.value,
                },
            )
            await self._broadcast_final_frames_locked(scope, turn, frames)
            async with self._sched_lock:
                self._generating_count = max(0, self._generating_count - 1)
                if self._active.get(turn.session_id) is turn:
                    self._active.pop(turn.session_id, None)
