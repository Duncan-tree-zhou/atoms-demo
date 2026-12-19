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
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from atoms_backend.constants import (
    DEFAULT_SESSION_TITLE,
    MAX_AUTO_TITLE_LENGTH,
)
from atoms_backend.db.models.session_model import (
    Message,
    MessageRole,
    Session,
    SessionStatus,
    TitleSource,
)
from atoms_backend.errors import ErrorCode
from atoms_backend.services.activity_sanitize import (
    ActivitySanitizer,
    build_path_rules,
    clean_secrets,
    sanitize_text_encoding,
    valid_step,
)
from atoms_backend.services.engine import (
    ALLOWED_ENGINE_ERROR_CODES,
    EngineActivity,
    EngineCancelled,
    EngineCompleted,
    EngineDelta,
    EngineError,
    EngineProgress,
    EngineThinkingDelta,
    EngineThinkingEnd,
    EngineToolCall,
    EngineToolResult,
    TurnEngine,
    TurnRequest,
)
from atoms_backend.services.progress import (
    CONTROL_TOOL_NAME,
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
    serialize_session,
)
from atoms_backend.services.session_hub import SessionHub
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
    ) -> None:
        self._hub = hub
        self._workspace = workspace_service
        self._get_engine = get_engine
        self._get_session_factory = get_session_factory
        self._sched_lock = asyncio.Lock()
        self._scheduler_lock = asyncio.Lock()
        self._accept_lock = asyncio.Lock()
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._session_lock_users: dict[str, int] = {}
        self._active: dict[str, ActiveTurn] = {}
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

    async def handle_user_message(
        self,
        session_id: str,
        text: str,
        client_message_id: str | None,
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
            )
        finally:
            async with self._sched_lock:
                self._accepting = max(0, self._accepting - 1)
                if self._accepting == 0:
                    self._accept_idle.set()

    async def _accept_message_impl(
        self,
        session_id: str,
        text: str,
        client_message_id: str | None,
    ) -> tuple[str, str] | None:
        """Validate, persist, reserve, and broadcast an accepted message."""
        now = utc_now()
        turn = ActiveTurn(
            session_id=session_id,
            turn_id=str(uuid.uuid4()),
            prompt=text,
            state="queued",
            pending=True,
        )
        reserved_generating = False
        queued_reserved = False
        is_generating = False
        async with self._hub.locked(session_id):
            async with self._accept_lock:
                try:
                    async with self._db() as db:
                        session = await db.get(Session, uuid.UUID(session_id))
                        if session is None:
                            return (
                                ErrorCode.SESSION_NOT_FOUND.value,
                                "Session not found.",
                            )
                        rejection = self._validate_session_accept(session)
                        if rejection is not None:
                            return rejection
                        user_message = await self._build_user_message(
                            db,
                            session,
                            text,
                            now,
                        )
                        db.add(user_message)
                        self._apply_title_and_clear_error(session, text, now)
                        async with self._sched_lock:
                            if self._shutting_down:
                                return (
                                    ErrorCode.INTERNAL_ERROR.value,
                                    "The server is shutting down.",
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
                        await db.commit()
                        user_message_json = serialize_message(user_message)
                        session_json = serialize_session(session)
                    async with self._sched_lock:
                        turn.pending = False
                        self._active[session_id] = turn
                except BaseException:
                    await self._release_accept_reservation(
                        turn,
                        reserved_generating=reserved_generating,
                        queued_reserved=queued_reserved,
                    )
                    raise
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
            if self._active.get(turn.session_id) is turn:
                self._active.pop(turn.session_id, None)

    async def _broadcast_accept(
        self,
        session_id: str,
        turn: ActiveTurn,
        user_message_json: dict[str, object],
        session_json: dict[str, object],
        client_message_id: str | None,
    ) -> None:
        """Broadcast accepted-message frames in contract order."""
        ack_frame: dict[str, object] = {
            "type": "user_message",
            "turn_id": turn.turn_id,
            "message": user_message_json,
        }
        if client_message_id is not None:
            ack_frame["client_message_id"] = client_message_id
        async with self._hub.locked(session_id) as scope:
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
            progress = self._initial_progress(turn)
            await scope.publish_progress(
                make_progress_frame(
                    session_id=session_id,
                    turn_id=turn.turn_id,
                    seq=turn.progress_seq,
                    progress=progress,
                ),
            )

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
            status_value = (
                SessionStatus.FAILED.value if db_failed else SessionStatus.IDLE.value
            )
            frames: list[dict[str, object]] = [
                {
                    "type": "turn_finished",
                    "turn_id": turn.turn_id,
                    "finish_reason": "cancelled",
                },
            ]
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
        # Drain in-flight accepts (including their broadcasts/start attempts)
        # before taking the task snapshot used for cancellation.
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
        """Persist failed/delete_failed status for all non-terminal sessions."""
        async with self._db() as db:
            rows = await db.execute(
                select(Session).where(Session.status.in_(NON_TERMINAL_STATUSES)),
            )
            sessions = list(rows.scalars().fetchall())
            if not sessions:
                return []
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
            created_at=timestamp,
        )

    async def _start_task(self, turn: ActiveTurn) -> bool:
        """Create a turn task unless shutdown has begun."""
        async with self._sched_lock:
            if self._shutting_down:
                return False
            task = asyncio.create_task(self._run_turn(turn))
            turn.task = task
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return True

    async def _run_turn(self, turn: ActiveTurn) -> None:
        """Execute one generating turn and finalize its outcome."""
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
        )
        raw = _RawEngineResult()
        sanitizer = self._activity_sanitizer(turn)
        try:
            async with asyncio.timeout(settings.turn_timeout_seconds):
                async for event in engine.run_turn(request):
                    await self._handle_engine_event(turn, raw, event, sanitizer)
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
        try:
            if cut == len(frames) and final_frame is not None:
                await scope.finalize_progress(final_frame)
                final_frame = None
            for index, frame in enumerate(frames):
                if index == cut and final_frame is not None:
                    await scope.finalize_progress(final_frame)
                    final_frame = None
                await scope.broadcast(frame)
            if final_frame is not None:
                await scope.finalize_progress(final_frame)
        finally:
            scope.clear_progress()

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

    async def _handle_engine_event(
        self,
        turn: ActiveTurn,
        raw: _RawEngineResult,
        event: object,
        sanitizer: ActivitySanitizer,
    ) -> None:
        """Broadcast deltas/activity and record terminal engine signals."""
        if isinstance(event, EngineDelta):
            if event.text:
                await self._hub.broadcast(
                    turn.session_id,
                    {
                        "type": "assistant_delta",
                        "turn_id": turn.turn_id,
                        "text": event.text,
                    },
                )
            return
        if isinstance(event, EngineProgress):
            await self._handle_model_progress(turn, event, sanitizer)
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
            raw.completed = event
            if not turn.cancel_requested:
                await self._emit_derived_progress(turn, "wrapping_up")
        elif isinstance(event, EngineCancelled):
            raw.cancelled = True
        elif isinstance(event, EngineError):
            raw.error = event

    async def _handle_activity_event(  # noqa: C901
        self,
        turn: ActiveTurn,
        event: EngineActivity,
        sanitizer: ActivitySanitizer,
    ) -> None:
        """Broadcast one engine activity event as its frozen public frame(s)."""
        if isinstance(event, EngineThinkingDelta):
            await self._broadcast_thinking_delta(turn, event, sanitizer)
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
            if event.name == CONTROL_TOOL_NAME:
                call_id = sanitizer.call_id(event.call_id)
                if call_id:
                    turn.control_call_ids.add(call_id)
                return
            await self._broadcast_tool_call(turn, event, sanitizer)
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
            if event.name == CONTROL_TOOL_NAME or (
                call_id and call_id in turn.control_call_ids
            ):
                turn.control_call_ids.discard(call_id)
                return
            await self._broadcast_tool_result(turn, event, sanitizer)

    async def _broadcast_thinking_delta(
        self,
        turn: ActiveTurn,
        event: EngineThinkingDelta,
        sanitizer: ActivitySanitizer,
    ) -> None:
        """Broadcast bounded sanitized thinking delta frames in order."""
        step = valid_step(event.step)
        if step is None or not isinstance(event.text, str):
            return
        for text in sanitizer.thinking_frames(event.text):
            await self._hub.broadcast(
                turn.session_id,
                {
                    "type": "thinking_delta",
                    "turn_id": turn.turn_id,
                    "step": step,
                    "text": text,
                },
            )

    async def _broadcast_tool_call(
        self,
        turn: ActiveTurn,
        event: EngineToolCall,
        sanitizer: ActivitySanitizer,
    ) -> None:
        """Broadcast one sanitized bounded tool_call frame."""
        step = valid_step(event.step)
        if (
            step is None
            or not isinstance(event.call_id, str)
            or not isinstance(event.name, str)
            or not isinstance(event.arguments, str)
        ):
            return
        call_id = sanitizer.call_id(event.call_id)
        if not call_id:
            return
        name = sanitizer.tool_name(event.name) or "unknown"
        await self._hub.broadcast(
            turn.session_id,
            {
                "type": "tool_call",
                "turn_id": turn.turn_id,
                "step": step,
                "call_id": call_id,
                "name": name,
                "arguments": sanitizer.tool_arguments(event.arguments),
            },
        )

    async def _broadcast_tool_result(
        self,
        turn: ActiveTurn,
        event: EngineToolResult,
        sanitizer: ActivitySanitizer,
    ) -> None:
        """Broadcast one sanitized bounded tool_result frame."""
        step = valid_step(event.step)
        if (
            step is None
            or not isinstance(event.call_id, str)
            or not isinstance(event.name, str)
            or not isinstance(event.is_error, bool)
            or not isinstance(event.summary, str)
        ):
            return
        call_id = sanitizer.call_id(event.call_id)
        if not call_id:
            return
        name = sanitizer.tool_name(event.name) or "unknown"
        await self._hub.broadcast(
            turn.session_id,
            {
                "type": "tool_result",
                "turn_id": turn.turn_id,
                "step": step,
                "call_id": call_id,
                "name": name,
                "is_error": event.is_error,
                "summary": sanitizer.tool_summary(event.summary),
            },
        )

    def _normalize_outcome(
        self,
        raw: _RawEngineResult,
        turn: ActiveTurn,
    ) -> TurnOutcome:
        """Resolve raw engine signals into the contract turn outcome."""
        if raw.timed_out:
            return TurnOutcome(
                kind="error",
                error_code="timeout",
                error_message="The generation timed out.",
            )
        if raw.completed is not None and not turn.cancel_requested:
            return TurnOutcome(kind="completed", final_text=raw.completed.final_text)
        if raw.cancelled or turn.cancel_requested:
            return TurnOutcome(kind="cancelled")
        if raw.error is not None:
            return TurnOutcome(
                kind="error",
                error_code=self._valid_error_code(raw.error.code),
                error_message=raw.error.message,
            )
        return TurnOutcome(
            kind="error",
            error_code=ErrorCode.INTERNAL_ERROR.value,
            error_message="The agent turn ended without a result.",
        )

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
            session_json = await self._try_mark_session_failed(
                turn.session_id,
                "The turn result could not be saved.",
            )
            frames: list[dict[str, object]] = [
                {
                    "type": "turn_finished",
                    "turn_id": turn.turn_id,
                    "finish_reason": "error",
                    "error": {
                        "code": ErrorCode.INTERNAL_ERROR.value,
                        "message": "The turn result could not be saved.",
                    },
                },
            ]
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
        assistant_json: dict[str, object] | None = None
        async with self._db() as db:
            session = await db.get(Session, uuid.UUID(turn.session_id))
            if session is None:
                raise RuntimeError("Session disappeared during turn")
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
                    created_at=next_after(last_at, now),
                )
                db.add(assistant_message)
                assistant_json = serialize_message(assistant_message)
            session.status = SessionStatus.IDLE
            session.last_error = None
            session.updated_at = next_after(session.updated_at, now)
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
        frames.extend(
            [
                {
                    "type": "turn_finished",
                    "turn_id": turn.turn_id,
                    "finish_reason": "completed",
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

    async def _persist_cancelled(self, turn: ActiveTurn) -> list[dict[str, object]]:
        """Persist a running turn cancelled mid-flight."""
        async with self._db() as db:
            session = await db.get(Session, uuid.UUID(turn.session_id))
            if session is None:
                raise RuntimeError("Session disappeared during turn")
            session.status = SessionStatus.IDLE
            session.last_error = None
            session.updated_at = next_after(session.updated_at, utc_now())
            await db.commit()
            session_json = serialize_session(session)
        return [
            {
                "type": "turn_finished",
                "turn_id": turn.turn_id,
                "finish_reason": "cancelled",
            },
            {"type": "session", "session": session_json},
            {
                "type": "status",
                "session_id": turn.session_id,
                "status": SessionStatus.IDLE.value,
            },
        ]

    async def _persist_error(
        self,
        turn: ActiveTurn,
        outcome: TurnOutcome,
    ) -> list[dict[str, object]]:
        """Persist a failed turn's session state and error frames."""
        code = self._valid_error_code(outcome.error_code or "internal_error")
        message = sanitize_error_message(outcome.error_message)
        async with self._db() as db:
            session = await db.get(Session, uuid.UUID(turn.session_id))
            if session is None:
                raise RuntimeError("Session disappeared during turn")
            session.status = SessionStatus.FAILED
            session.last_error = message
            session.updated_at = next_after(session.updated_at, utc_now())
            await db.commit()
            session_json = serialize_session(session)
        return [
            {
                "type": "turn_finished",
                "turn_id": turn.turn_id,
                "finish_reason": "error",
                "error": {"code": code, "message": message},
            },
            {"type": "session", "session": session_json},
            {
                "type": "status",
                "session_id": turn.session_id,
                "status": SessionStatus.FAILED.value,
            },
        ]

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
        async with self._hub.locked(turn.session_id) as scope:
            session_json = await self._try_mark_session_failed(
                turn.session_id,
                message,
            )
            frames: list[dict[str, object]] = [
                {
                    "type": "turn_finished",
                    "turn_id": turn.turn_id,
                    "finish_reason": "error",
                    "error": {
                        "code": ErrorCode.INTERNAL_ERROR.value,
                        "message": message,
                    },
                },
            ]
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
