"""Per-session turn coordinator: queueing, cancellation, persistence, and broadcasts."""

import asyncio
import contextlib
import logging
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime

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
)
from atoms_backend.errors import ErrorCode
from atoms_backend.services.engine import (
    ALLOWED_ENGINE_ERROR_CODES,
    EngineCancelled,
    EngineCompleted,
    EngineDelta,
    EngineError,
    TurnEngine,
    TurnRequest,
)
from atoms_backend.services.serialization import (
    serialize_message,
    serialize_session,
)
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.settings import settings
from atoms_backend.time_utils import next_after, utc_now

logger = logging.getLogger(__name__)


def auto_title_for_message(text: str) -> str:
    """Derive the first-message title: first 60 chars of trimmed single-line text."""
    single_line = " ".join(text.split())
    title = single_line[:MAX_AUTO_TITLE_LENGTH]
    return title if title else DEFAULT_SESSION_TITLE


def sanitize_error_message(message: str | None) -> str:
    """Return a short single-line error summary with secrets redacted."""
    raw = message or ""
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


@dataclass(slots=True)
class ActiveTurn:
    """In-memory state for the single active turn of a session."""

    session_id: str
    turn_id: str
    prompt: str
    state: str
    cancel_requested: bool = False
    task: asyncio.Task[None] | None = None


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
    """Coordinate turn acceptance, FIFO queueing, execution, and broadcasting."""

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
        self._lock = asyncio.Lock()
        self._active: dict[str, ActiveTurn] = {}
        self._queue: deque[ActiveTurn] = deque()
        self._generating_count = 0
        self._tasks: set[asyncio.Task[None]] = set()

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
        async with self._lock:
            now = utc_now()
            async with self._db() as db:
                session = await db.get(Session, uuid.UUID(session_id))
                if session is None:
                    return (
                        ErrorCode.SESSION_NOT_FOUND.value,
                        "Session not found.",
                    )
                if session_id in self._active or session.status in {
                    SessionStatus.QUEUED,
                    SessionStatus.GENERATING,
                }:
                    return (
                        ErrorCode.TURN_IN_PROGRESS.value,
                        "A turn is already in progress for this session.",
                    )
                if session.status == SessionStatus.PUBLISHING:
                    return (
                        ErrorCode.PUBLISH_IN_PROGRESS.value,
                        "A publish is in progress for this session.",
                    )

                user_message = await self._build_user_message(db, session, text, now)
                db.add(user_message)
                if session.title == DEFAULT_SESSION_TITLE:
                    session.title = auto_title_for_message(text)
                session.last_error = None
                session.updated_at = next_after(session.updated_at, now)

                turn = ActiveTurn(
                    session_id=session_id,
                    turn_id=str(uuid.uuid4()),
                    prompt=text,
                    state="queued",
                )
                is_generating = self._generating_count < self._max_concurrent_turns()
                if is_generating:
                    turn.state = "generating"
                    session.status = SessionStatus.GENERATING
                else:
                    session.status = SessionStatus.QUEUED
                await db.commit()
                user_message_json = serialize_message(user_message)
                session_json = serialize_session(session)

            if is_generating:
                self._generating_count += 1
            else:
                self._queue.append(turn)
            self._active[session_id] = turn

            ack_frame: dict[str, object] = {
                "type": "user_message",
                "turn_id": turn.turn_id,
                "message": user_message_json,
            }
            if client_message_id is not None:
                ack_frame["client_message_id"] = client_message_id
            await self._hub.broadcast(session_id, ack_frame)
            await self._hub.broadcast(
                session_id,
                {"type": "session", "session": session_json},
            )
            await self._hub.broadcast(
                session_id,
                {
                    "type": "status",
                    "session_id": session_id,
                    "status": turn.state,
                },
            )
            if is_generating:
                self._start_task_locked(turn)
            return None

    async def cancel(self, session_id: str) -> None:
        """Best-effort cancel this session's queued or generating turn."""
        engine: TurnEngine | None = None
        turn_id: str | None = None
        async with self._lock:
            turn = self._active.get(session_id)
            if turn is None:
                return
            if turn.cancel_requested:
                return
            if turn.state == "queued":
                self._remove_from_queue_locked(turn)
                self._active.pop(session_id, None)
                await self._finish_queued_cancel_locked(turn)
                return
            turn.cancel_requested = True
            engine = self._get_engine()
            turn_id = turn.turn_id
        if engine is not None and turn_id is not None:
            await self._safe_cancel(engine, turn_id)

    async def shutdown(self) -> None:
        """Cancel any in-flight coordinator tasks during application shutdown."""
        async with self._lock:
            tasks = [
                turn.task
                for turn in self._active.values()
                if turn.task is not None and not turn.task.done()
            ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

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

    def _start_task_locked(self, turn: ActiveTurn) -> None:
        """Create the asyncio task for a generating turn (coordinator lock held)."""
        task = asyncio.create_task(self._run_turn(turn))
        turn.task = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _remove_from_queue_locked(self, turn: ActiveTurn) -> None:
        """Remove a queued turn from the FIFO queue (coordinator lock held)."""
        with contextlib.suppress(ValueError):
            self._queue.remove(turn)

    async def _finish_queued_cancel_locked(self, turn: ActiveTurn) -> None:
        """Persist and broadcast a queued turn cancelled before start."""
        session_frame: dict[str, object] | None = None
        try:
            async with self._db() as db:
                session = await db.get(Session, uuid.UUID(turn.session_id))
                if session is not None:
                    session.status = SessionStatus.IDLE
                    session.updated_at = next_after(session.updated_at, utc_now())
                    await db.commit()
                    session_frame = serialize_session(session)
        except Exception:
            logger.error("Failed to persist queued turn cancellation")
        await self._broadcast_cancelled(turn, session_frame)

    async def _broadcast_cancelled(
        self,
        turn: ActiveTurn,
        session_frame: dict[str, object] | None,
    ) -> None:
        """Broadcast the cancelled outcome frames in contract order."""
        await self._hub.broadcast(
            turn.session_id,
            {
                "type": "turn_finished",
                "turn_id": turn.turn_id,
                "finish_reason": "cancelled",
            },
        )
        if session_frame is not None:
            await self._hub.broadcast(
                turn.session_id,
                {"type": "session", "session": session_frame},
            )
        await self._hub.broadcast(
            turn.session_id,
            {
                "type": "status",
                "session_id": turn.session_id,
                "status": SessionStatus.IDLE.value,
            },
        )

    async def _run_turn(self, turn: ActiveTurn) -> None:
        """Execute one generating turn and finalize its outcome."""
        outcome = TurnOutcome(kind="error", error_code="internal_error")
        try:
            await self._workspace_ready(turn)
        except Exception:
            outcome = TurnOutcome(
                kind="error",
                error_code=ErrorCode.INTERNAL_ERROR.value,
                error_message="Could not prepare the session workspace.",
            )
            await self._finish_turn(turn, outcome)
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
        try:
            async with asyncio.timeout(settings.turn_timeout_seconds):
                async for event in engine.run_turn(request):
                    await self._handle_engine_event(turn, raw, event)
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

    async def _handle_engine_event(
        self,
        turn: ActiveTurn,
        raw: _RawEngineResult,
        event: object,
    ) -> None:
        """Broadcast deltas and record terminal engine signals."""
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
        elif isinstance(event, EngineCompleted):
            raw.completed = event
        elif isinstance(event, EngineCancelled):
            raw.cancelled = True
        elif isinstance(event, EngineError):
            raw.error = event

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
        async with self._lock:
            frames = await self._persist_and_build_frames(turn, outcome)
            for frame in frames:
                await self._hub.broadcast(turn.session_id, frame)
            if turn.state == "generating":
                self._generating_count = max(0, self._generating_count - 1)
            if self._active.get(turn.session_id) is turn:
                self._active.pop(turn.session_id, None)
            await self._start_queued_locked()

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
            return [
                {
                    "type": "turn_finished",
                    "turn_id": turn.turn_id,
                    "finish_reason": "error",
                    "error": {
                        "code": ErrorCode.INTERNAL_ERROR.value,
                        "message": "The turn result could not be saved.",
                    },
                },
                {
                    "type": "status",
                    "session_id": turn.session_id,
                    "status": SessionStatus.FAILED.value,
                },
            ]

    async def _persist_completed(
        self,
        turn: ActiveTurn,
        final_text: str,
    ) -> list[dict[str, object]]:
        """Persist a completed turn (assistant row only for non-empty text)."""
        now = utc_now()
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

    async def _start_queued_locked(self) -> None:
        """Start queued turns in FIFO order while generation slots are free."""
        while self._generating_count < self._max_concurrent_turns() and self._queue:
            turn = self._queue.popleft()
            try:
                async with self._db() as db:
                    session = await db.get(Session, uuid.UUID(turn.session_id))
                    if session is None:
                        if self._active.get(turn.session_id) is turn:
                            self._active.pop(turn.session_id, None)
                        continue
                    session.status = SessionStatus.GENERATING
                    session.updated_at = next_after(session.updated_at, utc_now())
                    await db.commit()
                    session_json = serialize_session(session)
            except Exception:
                logger.error("Failed to start queued turn")
                if self._active.get(turn.session_id) is turn:
                    self._active.pop(turn.session_id, None)
                await self._hub.broadcast(
                    turn.session_id,
                    {
                        "type": "turn_finished",
                        "turn_id": turn.turn_id,
                        "finish_reason": "error",
                        "error": {
                            "code": ErrorCode.INTERNAL_ERROR.value,
                            "message": "The queued turn could not be started.",
                        },
                    },
                )
                await self._hub.broadcast(
                    turn.session_id,
                    {
                        "type": "status",
                        "session_id": turn.session_id,
                        "status": SessionStatus.FAILED.value,
                    },
                )
                continue
            turn.state = "generating"
            self._generating_count += 1
            await self._hub.broadcast(
                turn.session_id,
                {"type": "session", "session": session_json},
            )
            await self._hub.broadcast(
                turn.session_id,
                {
                    "type": "status",
                    "session_id": turn.session_id,
                    "status": SessionStatus.GENERATING.value,
                },
            )
            self._start_task_locked(turn)
