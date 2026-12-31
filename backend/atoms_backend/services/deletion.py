"""Staged session deletion coordinator: admission, cleanup steps, and final delete."""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from atoms_backend.db.models.session_model import (
    Message,
    Plan,
    PlanStatus,
    Session,
    SessionNotificationSettings,
    SessionRouteName,
    SessionStatus,
    SessionUsage,
    Turn,
    TurnActivity,
    TurnProgress,
)
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services import deletion_storage
from atoms_backend.services.media_service import remove_session_uploads_dir_sync
from atoms_backend.services.route_config import load_route_names

if TYPE_CHECKING:
    from atoms_backend.services.media_gc import BlobGcTarget
    from atoms_backend.services.media_service import MediaAssetService
from atoms_backend.services.serialization import serialize_plan, serialize_session
from atoms_backend.services.session_data_storage import SessionDataStore
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.turn_coordinator import TurnCoordinator
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.time_utils import next_after, utc_now

logger = logging.getLogger(__name__)

STEP_TAKE_SITE_OFFLINE = "take_site_offline"
STEP_CLEAN_FILES = "clean_files"
STEP_REMOVE_CONFIG = "remove_config"

DELETE_STEP_IDS = (
    STEP_TAKE_SITE_OFFLINE,
    STEP_CLEAN_FILES,
    STEP_REMOVE_CONFIG,
)
DELETE_STEP_LABELS = {
    STEP_TAKE_SITE_OFFLINE: "Take website offline",
    STEP_CLEAN_FILES: "Clean session files",
    STEP_REMOVE_CONFIG: "Remove publication config",
}
DELETE_STEP_ERROR_MESSAGES = {
    STEP_TAKE_SITE_OFFLINE: "Could not remove the published site.",
    STEP_CLEAN_FILES: "Could not remove the session files.",
    STEP_REMOVE_CONFIG: "Could not remove the publication configuration.",
}

FAILURE_PERSIST_ATTEMPTS = 3
FAILURE_PERSIST_BACKOFF_SECONDS = 0.05


@dataclass(slots=True)
class _DeleteProgress:
    """Transient in-memory deletion progress state (never persisted)."""

    status: SessionStatus
    steps: list[dict[str, str]]
    current_step: str | None
    error_step: str | None = None
    error_message: str | None = None


@dataclass(slots=True)
class _FailurePersistOutcome:
    """Result of persisting delete_failed while respecting landed delete_ready."""

    session_json: dict[str, Any] | None
    already_ready: bool = False


class _AdmissionCommitError(Exception):
    """Internal signal that the admission commit may have landed ambiguously."""


def _build_step(step_id: str, status: str) -> dict[str, str]:
    """Build one delete_progress step entry with its stable label."""
    return {
        "id": step_id,
        "label": DELETE_STEP_LABELS[step_id],
        "status": status,
    }


def _steps_for_active(active_index: int) -> list[dict[str, str]]:
    """Return step states with prior steps done, current active, rest pending."""
    steps: list[dict[str, str]] = []
    for index, step_id in enumerate(DELETE_STEP_IDS):
        if index < active_index:
            steps.append(_build_step(step_id, "done"))
        elif index == active_index:
            steps.append(_build_step(step_id, "active"))
        else:
            steps.append(_build_step(step_id, "pending"))
    return steps


def _steps_for_done() -> list[dict[str, str]]:
    """Return all steps marked done for cleanup completion."""
    return [_build_step(step_id, "done") for step_id in DELETE_STEP_IDS]


def _steps_for_error(error_index: int, message: str) -> list[dict[str, str]]:
    """Return prior steps done, failing step error, remaining steps pending."""
    steps: list[dict[str, str]] = []
    for index, step_id in enumerate(DELETE_STEP_IDS):
        if index < error_index:
            steps.append(_build_step(step_id, "done"))
        elif index == error_index:
            failing = _build_step(step_id, "error")
            failing["error"] = message
            steps.append(failing)
        else:
            steps.append(_build_step(step_id, "pending"))
    return steps


def build_delete_progress_frame(
    session_id: str,
    progress: _DeleteProgress,
) -> dict[str, Any]:
    """Build a contract delete_progress WebSocket frame."""
    frame: dict[str, Any] = {
        "type": "delete_progress",
        "session_id": session_id,
        "status": progress.status.value,
        "steps": progress.steps,
        "current_step": progress.current_step,
    }
    if progress.error_step is not None and progress.error_message is not None:
        frame["error"] = {
            "step": progress.error_step,
            "message": progress.error_message,
        }
    return frame


def _deleting_progress(session_id: str, active_index: int) -> dict[str, Any]:
    """Build the delete_progress frame for one active cleanup step."""
    return build_delete_progress_frame(
        session_id,
        _DeleteProgress(
            status=SessionStatus.DELETING,
            steps=_steps_for_active(active_index),
            current_step=DELETE_STEP_IDS[active_index],
        ),
    )


def _completion_progress(session_id: str) -> dict[str, Any]:
    """Build the all-done delete_progress frame for delete_ready."""
    return build_delete_progress_frame(
        session_id,
        _DeleteProgress(
            status=SessionStatus.DELETE_READY,
            steps=_steps_for_done(),
            current_step=None,
        ),
    )


def _failure_progress(
    session_id: str,
    failing_index: int,
    message: str,
) -> dict[str, Any]:
    """Build the delete_failed delete_progress frame for a failing step."""
    failing_step = DELETE_STEP_IDS[failing_index]
    return build_delete_progress_frame(
        session_id,
        _DeleteProgress(
            status=SessionStatus.DELETE_FAILED,
            steps=_steps_for_error(failing_index, message),
            current_step=failing_step,
            error_step=failing_step,
            error_message=message,
        ),
    )


class DeletionCoordinator:
    """Coordinate staged deletion admission, cleanup, frames, and final delete.

    Admission and every Session status transition serialize with turns and
    publish through the turn coordinator's per-session ordering lock. No lock
    is held across slow filesystem work, and there is no global cleanup limit
    or lock: session cleanup runs as an independent tracked background task per
    session, so different sessions can clean up concurrently.
    """

    def __init__(
        self,
        *,
        hub: SessionHub,
        workspace_service: WorkspaceService,
        turn_coordinator: TurnCoordinator,
        get_session_factory: Callable[[], async_sessionmaker[AsyncSession]],
        data_store: SessionDataStore | None = None,
        media_service: "MediaAssetService | None" = None,
    ) -> None:
        self._hub = hub
        self._workspace = workspace_service
        self._turn_coordinator = turn_coordinator
        self._get_session_factory = get_session_factory
        self._data_store = data_store
        self._media_service = media_service
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._admitting = 0
        self._admit_idle = asyncio.Event()
        self._admit_idle.set()
        self._shutting_down = False

    @contextlib.asynccontextmanager
    async def _db(self) -> AsyncIterator[AsyncSession]:
        """Open a short-lived database session for one deletion operation."""
        factory = self._get_session_factory()
        async with factory() as session:
            try:
                yield session
            except BaseException:
                await session.rollback()
                raise

    async def request_delete(
        self,
        session_id: str,
        *,
        owner_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        """Start or retry staged cleanup, broadcast start frames, return 202 data."""
        if self._shutting_down:
            raise ApiError(
                500,
                ErrorCode.INTERNAL_ERROR,
                "The server is shutting down.",
            )
        self._admitting += 1
        self._admit_idle.clear()
        try:
            async with self._turn_coordinator.session_order_lock(session_id):
                async with self._hub.locked(session_id) as scope:
                    session_json, plan_frame = await self._admit_delete_locked(
                        session_id,
                        owner_id=owner_id,
                    )
                    if plan_frame is not None:
                        await scope.broadcast(plan_frame)
                await self._broadcast_delete_start(session_id, session_json)
                self._start_cleanup_task(session_id)
            return session_json
        finally:
            self._admitting = max(0, self._admitting - 1)
            if self._admitting == 0:
                self._admit_idle.set()

    def _done_callback(
        self,
        session_id: str,
    ) -> Callable[[asyncio.Task[None]], None]:
        """Build a done callback that releases per-session task state."""

        def _done(task: asyncio.Task[None]) -> None:
            if self._tasks.get(session_id) is task:
                del self._tasks[session_id]
            if not task.cancelled():
                with contextlib.suppress(Exception):
                    task.exception()

        return _done

    def _has_live_task(self, session_id: str) -> bool:
        """Return whether a cleanup task is currently tracked and running."""
        task = self._tasks.get(session_id)
        return task is not None and not task.done()

    def _start_cleanup_task(self, session_id: str) -> None:
        """Create and register the tracked cleanup task for one session."""
        task = asyncio.create_task(
            self._run_delete(session_id),
            name=f"delete-{session_id}",
        )
        self._tasks[session_id] = task
        task.add_done_callback(self._done_callback(session_id))

    @staticmethod
    def _apply_deleting_state(session: Session) -> None:
        """Apply the admission fields for a deleting transition."""
        session.status = SessionStatus.DELETING
        session.last_error = None
        session.updated_at = next_after(session.updated_at, utc_now())

    async def _admit_delete_locked(
        self,
        session_id: str,
        *,
        owner_id: uuid.UUID | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Validate state, persist deleting atomically, and heal orphan rows."""
        ambiguous = False
        initial_plan_frame: dict[str, Any] | None = None
        try:
            async with self._db() as db:
                session = await db.get(Session, uuid.UUID(session_id))
                if session is None or (
                    owner_id is not None and session.owner_id != owner_id
                ):
                    raise ApiError(
                        404, ErrorCode.SESSION_NOT_FOUND, "Session not found."
                    )
                plan_frame: dict[str, Any] | None = None
                if session.status == SessionStatus.DELETING:
                    if self._has_live_task(session_id):
                        raise ApiError(
                            409,
                            ErrorCode.DELETE_IN_PROGRESS,
                            "Deletion cleanup is already in progress for this session.",
                        )
                    # Orphaned deleting row (lost admission ack, failed
                    # observation, or an earlier failure-persistence outage):
                    # restart the idempotent cleanup from the first step.
                    self._apply_deleting_state(session)
                else:
                    self._validate_delete_admission(session)
                    pending_plan = await db.scalar(
                        select(Plan)
                        .where(
                            Plan.session_id == session.id,
                            Plan.status == PlanStatus.PENDING,
                        )
                        .with_for_update(),
                    )
                    if pending_plan is not None:
                        pending_plan.status = PlanStatus.SUPERSEDED
                        pending_plan.decided_at = utc_now()
                        plan_frame = {
                            "type": "plan",
                            "session_id": session_id,
                            "turn_id": str(pending_plan.turn_id),
                            "plan": serialize_plan(pending_plan),
                        }
                        initial_plan_frame = plan_frame
                    self._apply_deleting_state(session)
                try:
                    await db.commit()
                except Exception as exc:
                    ambiguous = True
                    raise _AdmissionCommitError from exc
                return serialize_session(session), plan_frame
        except _AdmissionCommitError:
            return await self._recover_ambiguous_admission(
                session_id,
                initial_plan_frame,
            )
        except ApiError:
            raise
        except Exception as exc:
            if ambiguous:
                return await self._recover_ambiguous_admission(
                    session_id,
                    initial_plan_frame,
                )
            logger.error("Failed to start session deletion")
            raise ApiError(
                500,
                ErrorCode.INTERNAL_ERROR,
                "The deletion could not be started.",
            ) from exc

    async def _recover_ambiguous_admission(
        self,
        session_id: str,
        plan_frame: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Continue admission if a failed commit actually landed as deleting."""
        try:
            async with self._db() as db:
                session = await db.get(Session, uuid.UUID(session_id))
                if session is None:
                    raise ApiError(
                        404, ErrorCode.SESSION_NOT_FOUND, "Session not found."
                    )
                if session.status == SessionStatus.DELETING:
                    if (
                        not self._has_live_task(session_id)
                        and session.last_error is None
                    ):
                        return serialize_session(session), plan_frame
                    raise ApiError(
                        409,
                        ErrorCode.DELETE_IN_PROGRESS,
                        "Deletion cleanup is already in progress for this session.",
                    )
        except ApiError:
            raise
        except Exception:
            logger.error("Failed to verify ambiguous session deletion admission")
        logger.error("Failed to start session deletion")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "The deletion could not be started.",
        )

    @staticmethod
    def _validate_delete_admission(session: Session) -> None:
        """Raise the contract 409 for a status that cannot start cleanup."""
        if session.status in {SessionStatus.QUEUED, SessionStatus.GENERATING}:
            raise ApiError(
                409,
                ErrorCode.TURN_IN_PROGRESS,
                "A turn is in progress for this session.",
            )
        if session.status == SessionStatus.PUBLISHING:
            raise ApiError(
                409,
                ErrorCode.PUBLISH_IN_PROGRESS,
                "A publish is in progress for this session.",
            )
        if session.status == SessionStatus.DELETING:
            raise ApiError(
                409,
                ErrorCode.DELETE_IN_PROGRESS,
                "Deletion cleanup is already in progress for this session.",
            )
        if session.status == SessionStatus.DELETE_READY:
            raise ApiError(
                409,
                ErrorCode.CLEANUP_ALREADY_COMPLETE,
                "Deletion cleanup is already complete. Delete the session to finalize.",
            )

    async def _broadcast_delete_start(
        self,
        session_id: str,
        session_json: dict[str, Any],
    ) -> None:
        """Broadcast delete_progress, session, and status for cleanup start."""
        await self._safe_broadcast(session_id, _deleting_progress(session_id, 0))
        await self._safe_broadcast(
            session_id,
            {"type": "session", "session": session_json},
        )
        await self._safe_broadcast(
            session_id,
            {
                "type": "status",
                "session_id": session_id,
                "status": SessionStatus.DELETING.value,
            },
        )

    async def _safe_broadcast(
        self,
        session_id: str,
        frame: dict[str, Any],
    ) -> None:
        """Broadcast a deletion frame without letting a hub error abort cleanup."""
        try:
            await self._hub.broadcast(session_id, frame)
        except Exception:
            logger.error(
                "Failed to broadcast a session deletion frame for session %s",
                session_id,
            )

    async def _run_delete(self, session_id: str) -> None:
        """Run one cleanup attempt without leaking unhandled task exceptions."""
        try:
            await self._execute_delete(session_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error(
                "Unexpected session deletion failure for session %s",
                session_id,
            )
            await self._handle_step_failure(session_id, 0)

    async def _execute_delete(self, session_id: str) -> None:
        """Execute the fixed ordered cleanup steps with progress frames."""
        parsed = uuid.UUID(session_id)
        for index, step_id in enumerate(DELETE_STEP_IDS):
            try:
                await self._run_step(parsed, session_id, index, step_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.error(
                    "Session deletion step %s failed for session %s",
                    step_id,
                    session_id,
                )
                await self._handle_step_failure(session_id, index)
                return

    async def _run_step(
        self,
        parsed: uuid.UUID,
        session_id: str,
        index: int,
        step_id: str,
    ) -> None:
        """Run one step; filesystem steps run off the event loop."""
        if step_id == STEP_TAKE_SITE_OFFLINE:
            route_names = await self._load_route_names(parsed)
            await asyncio.to_thread(
                deletion_storage.remove_published_site,
                self._workspace,
                parsed,
                route_names=route_names,
            )
            if self._media_service is not None:
                await self._media_service.revoke_session_published_media(parsed)
            await self._safe_broadcast(session_id, _deleting_progress(session_id, 1))
            return
        if step_id == STEP_CLEAN_FILES:
            if self._media_service is not None:
                await self._media_service.clean_session_media_files(parsed)
            else:
                await asyncio.to_thread(remove_session_uploads_dir_sync, parsed)
            await self._remove_session_cleanup_files(parsed)
            await self._safe_broadcast(session_id, _deleting_progress(session_id, 2))
            return
        await self._run_remove_config_step(session_id)

    async def _run_remove_config_step(self, session_id: str) -> None:
        """Clear publication DB fields and broadcast completion under the lock."""
        async with self._turn_coordinator.session_order_lock(session_id):
            session_json = await self._persist_delete_ready(session_id)
            await self._broadcast_completion(session_id, session_json)

    async def _broadcast_completion(
        self,
        session_id: str,
        session_json: dict[str, Any],
    ) -> None:
        """Broadcast completion delete_progress, session, and status frames."""
        await self._safe_broadcast(session_id, _completion_progress(session_id))
        await self._safe_broadcast(
            session_id,
            {"type": "session", "session": session_json},
        )
        await self._safe_broadcast(
            session_id,
            {
                "type": "status",
                "session_id": session_id,
                "status": SessionStatus.DELETE_READY.value,
            },
        )

    async def _handle_step_failure(self, session_id: str, index: int) -> None:
        """Serialize failure persistence and broadcasts with retries."""
        try:
            async with self._turn_coordinator.session_order_lock(session_id):
                await self._record_failure_locked(session_id, index)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error(
                "Failed to record deletion failure for session %s",
                session_id,
            )

    async def _record_failure_locked(self, session_id: str, index: int) -> None:
        """Persist delete_failed and broadcast failure frames in contract order."""
        step_id = DELETE_STEP_IDS[index]
        message = DELETE_STEP_ERROR_MESSAGES[step_id]
        if step_id == STEP_REMOVE_CONFIG:
            committed = await self._load_delete_ready_snapshot(session_id)
            if committed is not None:
                await self._broadcast_completion(session_id, committed)
                return
        outcome = await self._persist_delete_failed_with_retry(
            session_id,
            message,
        )
        if (
            outcome is not None
            and outcome.already_ready
            and outcome.session_json is not None
        ):
            await self._broadcast_completion(session_id, outcome.session_json)
            return
        session_json = None if outcome is None else outcome.session_json
        await self._safe_broadcast(
            session_id,
            _failure_progress(session_id, index, message),
        )
        if session_json is not None:
            await self._safe_broadcast(
                session_id,
                {"type": "session", "session": session_json},
            )
        await self._safe_broadcast(
            session_id,
            {
                "type": "status",
                "session_id": session_id,
                "status": SessionStatus.DELETE_FAILED.value,
            },
        )

    async def _load_delete_ready_snapshot(
        self,
        session_id: str,
    ) -> dict[str, Any] | None:
        """Return the session snapshot if the delete_ready commit landed."""
        try:
            async with self._db() as db:
                session = await db.get(Session, uuid.UUID(session_id))
                if session is None or session.status != SessionStatus.DELETE_READY:
                    return None
                return serialize_session(session)
        except Exception:
            return None

    async def _persist_delete_ready(self, session_id: str) -> dict[str, Any]:
        """Clear publication fields and mark delete_ready in one transaction."""
        async with self._db() as db:
            session = await db.get(Session, uuid.UUID(session_id))
            if session is None:
                raise RuntimeError("Session disappeared during deletion")
            session.published_url = None
            session.published_at = None
            session.last_error = None
            session.status = SessionStatus.DELETE_READY
            session.updated_at = next_after(session.updated_at, utc_now())
            await db.commit()
            return serialize_session(session)

    async def _persist_delete_failed_with_retry(
        self,
        session_id: str,
        message: str,
    ) -> _FailurePersistOutcome | None:
        """Persist delete_failed with bounded retries for transient DB errors."""
        for attempt in range(FAILURE_PERSIST_ATTEMPTS):
            try:
                return await self._persist_delete_failed(session_id, message)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.error(
                    "Failed to persist deletion failure (attempt %d/%d)",
                    attempt + 1,
                    FAILURE_PERSIST_ATTEMPTS,
                )
                if attempt + 1 < FAILURE_PERSIST_ATTEMPTS:
                    await asyncio.sleep(FAILURE_PERSIST_BACKOFF_SECONDS)
        return None

    async def _persist_delete_failed(
        self,
        session_id: str,
        message: str,
    ) -> _FailurePersistOutcome:
        """Persist delete_failed unless the row already reached delete_ready."""
        async with self._db() as db:
            session = await db.get(Session, uuid.UUID(session_id))
            if session is None:
                return _FailurePersistOutcome(session_json=None)
            if session.status == SessionStatus.DELETE_READY:
                return _FailurePersistOutcome(
                    session_json=serialize_session(session),
                    already_ready=True,
                )
            session.status = SessionStatus.DELETE_FAILED
            session.last_error = message
            session.updated_at = next_after(session.updated_at, utc_now())
            await db.commit()
            return _FailurePersistOutcome(session_json=serialize_session(session))

    async def delete_session(
        self,
        session_id: str,
        *,
        owner_id: uuid.UUID | None = None,
    ) -> None:
        """Permanently delete a delete_ready session and close its sockets."""
        if self._shutting_down:
            raise ApiError(
                500,
                ErrorCode.INTERNAL_ERROR,
                "The server is shutting down.",
            )
        parsed = uuid.UUID(session_id)
        await self._check_final_delete_ready(session_id, owner_id=owner_id)
        await self._remove_residual_files(parsed)
        async with self._turn_coordinator.session_order_lock(session_id):
            gc_targets = await self._delete_session_rows_locked(
                session_id,
                owner_id=owner_id,
            )
        if self._media_service is not None and gc_targets:
            self._media_service.schedule_gc_blobs(gc_targets)
        await self._hub.broadcast_and_close_session(
            session_id,
            {"type": "session_deleted", "session_id": session_id},
        )
        self._forget_session(session_id)
        if self._media_service is not None:
            self._media_service.forget_session(session_id)

    async def _check_final_delete_ready(
        self,
        session_id: str,
        *,
        owner_id: uuid.UUID | None = None,
    ) -> None:
        """Validate session existence and delete_ready before residual cleanup."""
        try:
            async with (
                self._turn_coordinator.session_order_lock(session_id),
                self._db() as db,
            ):
                session = await db.get(Session, uuid.UUID(session_id))
                if session is None or (
                    owner_id is not None and session.owner_id != owner_id
                ):
                    raise ApiError(
                        404,
                        ErrorCode.SESSION_NOT_FOUND,
                        "Session not found.",
                    )
                self._validate_final_delete(session.status)
        except ApiError:
            raise
        except Exception as exc:
            logger.error("Failed to validate session for final delete")
            raise ApiError(
                500,
                ErrorCode.INTERNAL_ERROR,
                "Internal server error.",
            ) from exc

    @staticmethod
    def _validate_final_delete(status: SessionStatus) -> None:
        """Raise the contract 409 unless the session is delete_ready."""
        if status == SessionStatus.DELETING:
            raise ApiError(
                409,
                ErrorCode.DELETE_IN_PROGRESS,
                "Deletion cleanup is still in progress for this session.",
            )
        if status != SessionStatus.DELETE_READY:
            raise ApiError(
                409,
                ErrorCode.CLEANUP_REQUIRED,
                "Staged cleanup must complete before the session can be deleted.",
            )

    async def _load_route_names(self, session_id: uuid.UUID) -> list[str]:
        """Load configured route aliases for filesystem mapping cleanup."""
        async with self._db() as db:
            return await load_route_names(db, session_id)

    async def _remove_session_cleanup_files(self, parsed: uuid.UUID) -> None:
        """Remove session files plus storage under the per-session data lock."""
        route_names = await self._load_route_names(parsed)
        if self._data_store is None:
            await asyncio.to_thread(
                deletion_storage.remove_session_files,
                self._workspace,
                parsed,
                route_names=route_names,
            )
            return
        async with self._data_store.session_lock(str(parsed)):
            await asyncio.to_thread(
                deletion_storage.remove_session_files,
                self._workspace,
                parsed,
                route_names=route_names,
            )

    async def _remove_residual_files(self, parsed: uuid.UUID) -> None:
        """Run the residual artifact safety check before deleting DB rows."""
        try:
            route_names = await self._load_route_names(parsed)
            await asyncio.to_thread(remove_session_uploads_dir_sync, parsed)
            if self._data_store is None:
                await asyncio.to_thread(
                    deletion_storage.remove_residual_files,
                    self._workspace,
                    parsed,
                    route_names=route_names,
                )
            else:
                async with self._data_store.session_lock(str(parsed)):
                    await asyncio.to_thread(
                        deletion_storage.remove_residual_files,
                        self._workspace,
                        parsed,
                        route_names=route_names,
                    )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("Failed to remove residual session files for final delete")
            raise ApiError(
                500,
                ErrorCode.INTERNAL_ERROR,
                "The session files could not be cleaned up.",
            ) from exc

    async def _delete_session_rows_locked(
        self,
        session_id: str,
        *,
        owner_id: uuid.UUID | None = None,
    ) -> "list[BlobGcTarget]":
        """Delete the session row and its messages in one transaction."""
        gc_targets: list[BlobGcTarget] = []
        try:
            async with self._db() as db:
                session = await db.get(Session, uuid.UUID(session_id))
                if session is None or (
                    owner_id is not None and session.owner_id != owner_id
                ):
                    raise ApiError(
                        404,
                        ErrorCode.SESSION_NOT_FOUND,
                        "Session not found.",
                    )
                self._validate_final_delete(session.status)
                turn_ids = select(Turn.turn_id).where(
                    Turn.session_id == session.id,
                )
                await db.execute(
                    sa_delete(TurnActivity).where(
                        TurnActivity.turn_id.in_(turn_ids),
                    ),
                )
                await db.execute(
                    sa_delete(TurnProgress).where(
                        TurnProgress.turn_id.in_(turn_ids),
                    ),
                )
                await db.execute(
                    sa_delete(Plan).where(Plan.session_id == session.id),
                )
                await db.execute(
                    sa_delete(Turn).where(Turn.session_id == session.id),
                )
                await db.execute(
                    sa_delete(SessionRouteName).where(
                        SessionRouteName.session_id == session.id,
                    ),
                )
                await db.execute(
                    sa_delete(SessionUsage).where(
                        SessionUsage.session_id == session.id,
                    ),
                )
                await db.execute(
                    sa_delete(SessionNotificationSettings).where(
                        SessionNotificationSettings.session_id == session.id,
                    ),
                )
                await db.execute(
                    sa_delete(Message).where(Message.session_id == session.id),
                )
                if self._media_service is not None:
                    gc_targets = (
                        await self._media_service.finalize_session_media_delete(
                            db,
                            session.id,
                        )
                    )
                await db.delete(session)
                await db.commit()
                return gc_targets
        except ApiError:
            raise
        except Exception as exc:
            logger.error("Failed to delete session record")
            raise ApiError(
                500,
                ErrorCode.INTERNAL_ERROR,
                "Internal server error.",
            ) from exc

    def _forget_session(self, session_id: str) -> None:
        """Release per-session task state after the session was deleted."""
        task = self._tasks.get(session_id)
        if task is not None and task.done():
            del self._tasks[session_id]

    async def shutdown(self) -> None:
        """Quiesce admission, cancel tracked deletion tasks, and clear state."""
        self._shutting_down = True
        while self._admitting > 0:
            await self._admit_idle.wait()
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
