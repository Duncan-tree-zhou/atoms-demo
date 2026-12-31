"""Manual publish coordinator: worker handshake, atomic swap, DB, broadcasts."""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from atoms_backend.db.models.media_model import (
    AssetBinding,
    AssetBindingScope,
    AssetBindingStatus,
)
from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.db.models.user_model import User

if TYPE_CHECKING:
    from atoms_backend.services.media_service import (
        MediaAssetService,
        PublishMediaActivationCleanup,
    )
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services import deletion_storage
from atoms_backend.services.publish_meta import (
    PublishMetaError,
    inject_session_meta_file,
)
from atoms_backend.services.publish_storage import (
    PublishedSwap,
    PublishStorageError,
    cleanup_staging_path,
    commit_published_swap,
    replace_published_from_staging,
    rollback_published_swap,
    verify_staged_site,
)
from atoms_backend.services.published_aliases import (
    ALIAS_CANCEL_WAIT_SECONDS,
    AliasSyncRollback,
    PublishedAliasError,
    await_task_cancellation_safe,
    rollback_alias_changes_cancellation_safe,
    sync_alias_mappings,
)
from atoms_backend.services.route_config import load_route_names
from atoms_backend.services.serialization import serialize_session
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.turn_coordinator import TurnCoordinator
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.settings import settings
from atoms_backend.time_utils import format_iso_utc, next_after, parse_iso_utc, utc_now

logger = logging.getLogger(__name__)

API_TIMEOUT_GRACE_SECONDS = 30.0
FINALIZE_TIMEOUT_SECONDS = 30.0
CANCEL_TIMEOUT_SECONDS = 5.0
ERROR_SUMMARY_MAX_LENGTH = 500
SHUTDOWN_CANCEL_WAIT_SECONDS = 5.0
RESTORE_TIMEOUT_SECONDS = 10.0
RESTORE_ATTEMPTS = 3
RESTORE_BACKOFF_SECONDS = 0.05
RESTORE_CANCEL_WAIT_SECONDS = 12.0
FAILURE_PERSIST_ATTEMPTS = 3
FAILURE_PERSIST_BACKOFF_SECONDS = 0.05
VALID_VERSION_FORMAT = "%Y%m%dT%H%M%SZ"


@dataclass(frozen=True, slots=True)
class PublishMetadata:
    """API-supplied publish metadata for the worker handshake."""

    session_id: str
    published_url: str
    published_at: str
    version: str
    assets_manifest: dict[str, Any] | None = None

    def build_payload(self) -> dict[str, Any]:
        """Return the JSON payload for the worker build endpoint."""
        payload: dict[str, Any] = {
            "session_id": self.session_id,
            "published_url": self.published_url,
            "published_at": self.published_at,
            "version": self.version,
        }
        if self.assets_manifest is not None:
            payload["assets_manifest"] = self.assets_manifest
        return payload

    def finalize_payload(self) -> dict[str, str]:
        """Return the JSON payload for the worker finalize endpoint."""
        return {
            "published_url": self.published_url,
            "published_at": self.published_at,
            "version": self.version,
        }


@dataclass(slots=True)
class PublishBuildOutcome:
    """Result of a worker build, finalize, or restore call."""

    succeeded: bool
    code: str | None = None
    message: str | None = None
    log_file: str | None = None
    restored: bool | None = None


@dataclass(slots=True)
class PublishJob:
    """In-memory state for the single active API publish job."""

    session_id: str
    owner_id: uuid.UUID | None = None
    task: asyncio.Task[None] | None = None


@dataclass(frozen=True, slots=True)
class _PreviousPublication:
    """Previous session publication fields restored after a failed publish."""

    published_url: str | None
    published_at: datetime | None
    session_title: str
    owner_id: uuid.UUID | None = None


@dataclass(slots=True)
class _PublishAttempt:
    """Publish metadata generated for a job and its build outcome."""

    metadata: PublishMetadata
    build: PublishBuildOutcome
    media_tokens: tuple[str, ...] = ()


@dataclass(slots=True)
class _ReconcileState:
    """Track whether ambiguous-finalize metadata restore completed."""

    completed: bool = False


class _PublishFailureError(RuntimeError):
    """A safe publish failure with an optional DB publication restore."""

    def __init__(
        self,
        message: str,
        *,
        previous_publication: _PreviousPublication | None = None,
        owner_disabled: bool = False,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.previous_publication = previous_publication
        self.owner_disabled = owner_disabled


def sanitize_publish_error(message: str | None) -> str:
    """Return a short single-line publish error summary with secrets redacted."""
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
        return "Publish failed."
    return single_line[:ERROR_SUMMARY_MAX_LENGTH]


class WorkerPublishClient:
    """HTTP client for the worker's internal publish build/finalize endpoints."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self._base_url = base_url
        self._token = token
        self._http_client = http_client
        self._timeout_seconds = timeout_seconds

    @property
    def base_url(self) -> str:
        """Return the configured worker API base URL."""
        base = (
            self._base_url
            if self._base_url is not None
            else settings.worker_api_base_url
        )
        return base.rstrip("/")

    @property
    def internal_token(self) -> str:
        """Return the shared internal token used for worker calls."""
        return self._token if self._token is not None else settings.internal_token

    def timeout_seconds(self) -> float:
        """Return the configured publish build timeout in seconds."""
        if self._timeout_seconds is not None:
            return self._timeout_seconds
        return settings.publish_timeout_seconds

    def _headers(self) -> dict[str, str]:
        """Build internal authentication headers without logging the token."""
        return {"Authorization": f"Bearer {self.internal_token}"}

    def _make_client(self) -> tuple[httpx.AsyncClient, bool]:
        """Return an injected client or create an owned one."""
        if self._http_client is not None:
            return self._http_client, False
        read_timeout = self.timeout_seconds() + API_TIMEOUT_GRACE_SECONDS
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=10.0,
                read=read_timeout,
                write=30.0,
                pool=10.0,
            ),
            trust_env=False,
        )
        return client, True

    async def build(self, metadata: PublishMetadata) -> PublishBuildOutcome:
        """Call the worker build+stage endpoint and normalize its result."""
        client, owns_client = self._make_client()
        url = f"{self.base_url}/internal/worker/publish"
        try:
            response = await client.post(
                url,
                json=metadata.build_payload(),
                headers=self._headers(),
            )
        except httpx.TimeoutException:
            return PublishBuildOutcome(
                succeeded=False,
                code="timeout",
                message="Publish failed: the build timed out (see logs).",
            )
        except httpx.HTTPError:
            return PublishBuildOutcome(
                succeeded=False,
                code="worker_unavailable",
                message="Publish failed: the generation worker is unavailable.",
            )
        finally:
            if owns_client:
                await client.aclose()
        return self._parse_build_response(response)

    async def finalize(self, metadata: PublishMetadata) -> PublishBuildOutcome:
        """Call the worker finalize endpoint to atomically write publish.json."""
        client, owns_client = self._make_client()
        url = f"{self.base_url}/internal/worker/publish/{metadata.session_id}/finalize"
        try:
            response = await client.post(
                url,
                json=metadata.finalize_payload(),
                headers=self._headers(),
                timeout=httpx.Timeout(
                    connect=10.0,
                    read=FINALIZE_TIMEOUT_SECONDS,
                    write=30.0,
                    pool=10.0,
                ),
            )
        except httpx.TimeoutException:
            return PublishBuildOutcome(
                succeeded=False,
                code="finalize_timeout",
                message="Publish failed: the publish metadata update timed out.",
            )
        except httpx.HTTPError:
            return PublishBuildOutcome(
                succeeded=False,
                code="worker_unavailable",
                message="Publish failed: the generation worker is unavailable.",
            )
        finally:
            if owns_client:
                await client.aclose()
        return self._parse_finalize_response(response)

    async def restore(self, metadata: PublishMetadata) -> PublishBuildOutcome:
        """Ask the worker to restore the previous publish.json snapshot."""
        client, owns_client = self._make_client()
        url = f"{self.base_url}/internal/worker/publish/{metadata.session_id}/restore"
        try:
            response = await client.post(
                url,
                json=metadata.finalize_payload(),
                headers=self._headers(),
                timeout=httpx.Timeout(
                    connect=10.0,
                    read=RESTORE_TIMEOUT_SECONDS,
                    write=30.0,
                    pool=10.0,
                ),
            )
        except httpx.TimeoutException:
            return PublishBuildOutcome(
                succeeded=False,
                code="restore_timeout",
                message="Publish failed: the publish metadata restore timed out.",
            )
        except httpx.HTTPError:
            return PublishBuildOutcome(
                succeeded=False,
                code="worker_unavailable",
                message="Publish failed: the generation worker is unavailable.",
            )
        finally:
            if owns_client:
                await client.aclose()
        return self._parse_restore_response(response)

    async def cancel(self, session_id: str) -> None:
        """Ask the worker to cancel an active build, ignoring transport errors."""
        if self._http_client is not None:
            try:
                await self._http_client.post(
                    f"{self.base_url}/internal/worker/publish/{session_id}/cancel",
                    headers=self._headers(),
                )
            except httpx.HTTPError:
                return
            return
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(CANCEL_TIMEOUT_SECONDS),
            trust_env=False,
        )
        try:
            await client.post(
                f"{self.base_url}/internal/worker/publish/{session_id}/cancel",
                headers=self._headers(),
            )
        except httpx.HTTPError:
            pass
        finally:
            await client.aclose()

    def _parse_build_response(self, response: httpx.Response) -> PublishBuildOutcome:
        """Map a worker build HTTP response to a normalized outcome."""
        if response.status_code != 200:
            return PublishBuildOutcome(
                succeeded=False,
                code=self._response_error_code(response),
                message=self._rejected_message(response),
            )
        data = self._response_json(response)
        if data is None:
            return self._invalid_worker_response()
        outcome = data.get("outcome")
        log_file = data.get("log_file")
        safe_log = log_file if isinstance(log_file, str) else None
        if outcome == "succeeded":
            return PublishBuildOutcome(succeeded=True, log_file=safe_log)
        if outcome == "failed":
            return self._worker_failed_outcome(data, safe_log)
        return self._invalid_worker_response()

    def _parse_finalize_response(self, response: httpx.Response) -> PublishBuildOutcome:
        """Map a worker finalize HTTP response to a normalized outcome."""
        if response.status_code != 200:
            return PublishBuildOutcome(
                succeeded=False,
                code=self._response_error_code(response),
                message="Publish failed: the publish metadata could not be saved.",
            )
        data = self._response_json(response)
        if data is None:
            return self._invalid_worker_response()
        if data.get("outcome") == "ok":
            return PublishBuildOutcome(succeeded=True)
        if data.get("outcome") == "failed":
            raw_message = data.get("message")
            message = (
                sanitize_publish_error(raw_message)
                if isinstance(raw_message, str)
                else "Publish failed: the publish metadata could not be saved."
            )
            return PublishBuildOutcome(
                succeeded=False,
                code="metadata_error",
                message=message,
            )
        return self._invalid_worker_response()

    def _parse_restore_response(
        self,
        response: httpx.Response,
    ) -> PublishBuildOutcome:
        """Map a worker restore HTTP response to a normalized outcome."""
        if response.status_code != 200:
            return PublishBuildOutcome(
                succeeded=False,
                code=self._response_error_code(response),
                message="Publish failed: the publish metadata could not be restored.",
            )
        data = self._response_json(response)
        if data is None:
            return self._invalid_worker_response()
        if data.get("outcome") == "ok":
            restored = data.get("restored")
            return PublishBuildOutcome(
                succeeded=True,
                restored=restored if isinstance(restored, bool) else False,
            )
        if data.get("outcome") == "failed":
            raw_message = data.get("message")
            message = (
                sanitize_publish_error(raw_message)
                if isinstance(raw_message, str)
                else "Publish failed: the publish metadata could not be restored."
            )
            return PublishBuildOutcome(
                succeeded=False,
                code="metadata_error",
                message=message,
            )
        return self._invalid_worker_response()

    @staticmethod
    def _response_json(response: httpx.Response) -> dict[str, Any] | None:
        """Decode a JSON object response, or return None when invalid."""
        try:
            data: Any = response.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def _response_error_code(self, response: httpx.Response) -> str:
        """Extract a safe error code from a worker error envelope."""
        data = self._response_json(response)
        if data is None:
            return "worker_error"
        error = data.get("error")
        if isinstance(error, dict):
            code = error.get("code")
            if isinstance(code, str) and code:
                return code
        return "worker_error"

    def _rejected_message(self, response: httpx.Response) -> str:
        """Return a safe summary for a non-200 worker build rejection."""
        code = self._response_error_code(response)
        if code == ErrorCode.PUBLISH_BUSY.value:
            return "Publish failed: the generation worker is busy."
        if code == ErrorCode.PUBLISH_IN_PROGRESS.value:
            return "Publish failed: a publish is already running."
        return "Publish failed: the generation worker rejected the build."

    def _worker_failed_outcome(
        self,
        data: dict[str, Any],
        log_file: str | None,
    ) -> PublishBuildOutcome:
        """Build a failed outcome from a structured worker result."""
        raw_code = data.get("code")
        code = raw_code if isinstance(raw_code, str) and raw_code else "build_error"
        raw_message = data.get("message")
        message = (
            sanitize_publish_error(raw_message)
            if isinstance(raw_message, str) and raw_message.strip()
            else "Publish failed: the build failed (see logs)."
        )
        return PublishBuildOutcome(
            succeeded=False,
            code=code,
            message=message,
            log_file=log_file,
        )

    @staticmethod
    def _invalid_worker_response() -> PublishBuildOutcome:
        """Return the safe failure for an invalid worker response body."""
        return PublishBuildOutcome(
            succeeded=False,
            code="worker_error",
            message=(
                "Publish failed: the generation worker returned an invalid response."
            ),
        )


class PublishCoordinator:
    """Coordinate publish admission, async execution, persistence, and frames."""

    def __init__(
        self,
        *,
        hub: SessionHub,
        workspace_service: WorkspaceService,
        turn_coordinator: TurnCoordinator,
        get_publish_client: Callable[[], WorkerPublishClient],
        get_session_factory: Callable[[], async_sessionmaker[AsyncSession]],
        media_service: "MediaAssetService | None" = None,
    ) -> None:
        self._hub = hub
        self._workspace = workspace_service
        self._turn_coordinator = turn_coordinator
        self._get_publish_client = get_publish_client
        self._get_session_factory = get_session_factory
        self._media_service = media_service
        self._admit_lock = asyncio.Lock()
        self._active_job: PublishJob | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._shutting_down = False

    @contextlib.asynccontextmanager
    async def _db(self) -> AsyncIterator[AsyncSession]:
        """Open a short-lived database session for one publish operation."""
        factory = self._get_session_factory()
        async with factory() as session:
            try:
                yield session
            except BaseException:
                await session.rollback()
                raise

    def runtime_snapshot(self) -> tuple[bool, str | None]:
        """Return live ``(publish_busy, publishing_session_id)`` status."""
        job = self._active_job
        if job is None:
            return False, None
        return True, job.session_id

    async def cancel_user_publish(self, user_id: uuid.UUID) -> None:
        """Best-effort cancel any in-flight publish build owned by ``user_id``."""
        job = self._active_job
        if job is None or job.owner_id != user_id:
            return
        task = job.task
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(asyncio.shield(task), timeout=2.0)

    async def _is_owner_active(self, session_id: str) -> bool:
        """Return whether the session exists and its owner has ``is_active=True``."""
        async with self._db() as db:
            is_active = await db.scalar(
                select(User.is_active)
                .join(Session, Session.owner_id == User.id)
                .where(Session.id == uuid.UUID(session_id)),
            )
            return bool(is_active)

    async def request_publish(
        self,
        session_id: str,
        *,
        owner_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        """Admit a publish request, broadcast start frames, and return 202 data."""
        async with self._admit_lock:
            if self._shutting_down:
                raise ApiError(
                    500,
                    ErrorCode.INTERNAL_ERROR,
                    "The server is shutting down.",
                )
            async with self._turn_coordinator.session_order_lock(session_id):
                session_json, job = await self._admit_publish_locked(
                    session_id,
                    owner_id=owner_id,
                )
                await self._broadcast_start(session_id, session_json, job)
            return session_json

    async def _admit_publish_locked(
        self,
        session_id: str,
        *,
        owner_id: uuid.UUID | None = None,
    ) -> tuple[dict[str, Any], PublishJob]:
        """Validate session state, reserve the global slot, and persist status."""
        job = PublishJob(session_id=session_id, owner_id=owner_id)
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
                job.owner_id = session.owner_id
                self._validate_admission(session)
                if self._active_job is not None:
                    raise ApiError(
                        409,
                        ErrorCode.PUBLISH_BUSY,
                        "Another publish build is in progress. Retry after it "
                        "finishes.",
                    )
                self._active_job = job
                try:
                    session.status = SessionStatus.PUBLISHING
                    session.last_error = None
                    session.updated_at = next_after(session.updated_at, utc_now())
                    await db.commit()
                except BaseException:
                    self._release_job(job)
                    raise
                session_json = serialize_session(session)
        except ApiError:
            raise
        except Exception as exc:
            logger.error("Failed to start publish")
            raise ApiError(
                500,
                ErrorCode.INTERNAL_ERROR,
                "The publish could not be started.",
            ) from exc
        return session_json, job

    @staticmethod
    def _validate_admission(session: Session) -> None:
        """Raise the contract 409 for a session that cannot start publishing."""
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
        if session.status in {
            SessionStatus.DELETING,
            SessionStatus.DELETE_READY,
            SessionStatus.DELETE_FAILED,
        }:
            raise ApiError(
                409,
                ErrorCode.SESSION_DELETING,
                "This session is being deleted and cannot be published.",
            )
        if session.status == SessionStatus.AWAITING_PLAN:
            raise ApiError(
                409,
                ErrorCode.PLAN_PENDING,
                "Approve or revise the pending plan before publishing.",
            )

    async def _broadcast_start(
        self,
        session_id: str,
        session_json: dict[str, Any],
        job: PublishJob,
    ) -> None:
        """Broadcast start frames and launch the background publish task."""
        try:
            await self._hub.broadcast(
                session_id,
                {
                    "type": "status",
                    "session_id": session_id,
                    "status": SessionStatus.PUBLISHING.value,
                },
            )
            await self._hub.broadcast(
                session_id,
                {"type": "session", "session": session_json},
            )
            task = asyncio.create_task(
                self._run_publish(job),
                name=f"publish-{session_id}",
            )
            job.task = task
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        except BaseException:
            self._release_job(job)
            raise

    def _release_job(self, job: PublishJob) -> None:
        """Release the global publish slot if this job still owns it."""
        if self._active_job is job:
            self._active_job = None

    async def _run_publish(self, job: PublishJob) -> None:
        """Execute and finalize one publish job without raising unhandled."""
        try:
            try:
                attempt = await self._build_for_job(job.session_id)
            except asyncio.CancelledError:
                await self._handle_cancelled(job.session_id)
                raise
            except Exception:
                logger.error("Unexpected publish build error")
                attempt = self._failed_attempt(
                    job.session_id,
                    "Publish failed: an unexpected error occurred (see logs).",
                )
            try:
                await self._finish_publish(job.session_id, attempt)
            except asyncio.CancelledError:
                await self._handle_cancelled(job.session_id)
                raise
            except Exception:
                logger.error("Unexpected publish finalization error")
                await self._backstop_failure(
                    job.session_id,
                    "Publish failed: an unexpected error occurred.",
                )
        finally:
            self._release_job(job)

    async def _build_for_job(self, session_id: str) -> _PublishAttempt:
        """Stage published media snapshot and call the worker build endpoint."""
        metadata = self._make_metadata(session_id)
        media_tokens: tuple[str, ...] = ()
        if self._media_service is not None:
            stage = await self._media_service.prepare_publish_snapshot(
                uuid.UUID(session_id),
                metadata.version,
            )
            metadata = PublishMetadata(
                session_id=metadata.session_id,
                published_url=metadata.published_url,
                published_at=metadata.published_at,
                version=metadata.version,
                assets_manifest=stage.manifest,
            )
            media_tokens = stage.public_tokens
        client = self._get_publish_client()
        timeout = settings.publish_timeout_seconds + API_TIMEOUT_GRACE_SECONDS
        try:
            async with asyncio.timeout(timeout):
                outcome = await client.build(metadata)
        except TimeoutError:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    client.cancel(session_id),
                    timeout=CANCEL_TIMEOUT_SECONDS,
                )
            outcome = PublishBuildOutcome(
                succeeded=False,
                code="timeout",
                message="Publish failed: the build timed out (see logs).",
            )
        return _PublishAttempt(
            metadata=metadata,
            build=outcome,
            media_tokens=media_tokens,
        )

    def _failed_attempt(self, session_id: str, message: str) -> _PublishAttempt:
        """Build a failure attempt with generated metadata."""
        return _PublishAttempt(
            metadata=self._make_metadata(session_id),
            build=PublishBuildOutcome(
                succeeded=False,
                code="internal_error",
                message=message,
            ),
        )

    @staticmethod
    def _make_metadata(session_id: str) -> PublishMetadata:
        """Generate publish metadata (URL, ISO time, compact version)."""
        now = utc_now()
        return PublishMetadata(
            session_id=session_id,
            published_url=settings.published_url_for(session_id),
            published_at=format_iso_utc(now),
            version=now.strftime(VALID_VERSION_FORMAT),
        )

    async def _finish_publish(
        self,
        session_id: str,
        attempt: _PublishAttempt,
    ) -> None:
        """Apply success or failure and broadcast frames in contract order."""
        async with self._turn_coordinator.session_order_lock(session_id):
            if not attempt.build.succeeded:
                message = sanitize_publish_error(attempt.build.message)
                await self._rollback_publish_media(session_id, attempt.metadata.version)
                await self._apply_failure_locked(session_id, message)
                return
            try:
                session_json = await self._apply_success_locked(
                    session_id,
                    attempt.metadata,
                    allowed_media_tokens=set(attempt.media_tokens),
                )
            except _PublishFailureError as exc:
                await self._rollback_publish_media(session_id, attempt.metadata.version)
                try:
                    await self._apply_failure_locked(
                        session_id,
                        exc.message,
                        exc.previous_publication,
                    )
                except asyncio.CancelledError:
                    if exc.previous_publication is not None:
                        await self._restore_publication_after_cancel_shielded(
                            session_id,
                            exc.previous_publication,
                        )
                    raise
                return
            await self._broadcast_success(
                session_id,
                attempt.metadata,
                session_json,
            )
            if self._media_service is not None and attempt.media_tokens:
                await self._media_service.restore_draft_manifest(uuid.UUID(session_id))

    async def _apply_success_locked(
        self,
        session_id: str,
        metadata: PublishMetadata,
        *,
        allowed_media_tokens: set[str] | None = None,
    ) -> dict[str, Any]:
        """Swap, finalize publish.json, then commit DB success/idle fields.

        The Session row intentionally stays ``publishing`` with its previous
        ``published_url``/``published_at`` until worker finalize succeeds, so
        a failure or DB outage during post-swap/finalize handling can never
        leave the row ``idle`` (or failed) with a failed attempt's publication
        fields while the old published snapshot/publish.json are served.
        """
        parsed = uuid.UUID(session_id)
        staging_path = self._workspace.staging_path(parsed)
        published_path = self._workspace.published_path(parsed)
        published_root = self._workspace.published_root()
        try:
            verify_staged_site(staging_path)
        except PublishStorageError as exc:
            raise _PublishFailureError(
                "Publish failed: the built site is missing index.html (see logs).",
            ) from exc
        previous = await self._load_previous_publication(session_id)
        try:
            inject_session_meta_file(
                staging_path / "index.html",
                session_id,
                session_title=previous.session_title,
                public_origin=settings.public_origin_normalized,
                allowed_media_tokens=allowed_media_tokens,
            )
        except PublishMetaError as exc:
            raise _PublishFailureError(
                "Publish failed: the published site could not be updated.",
            ) from exc
        route_names = await self._load_route_names(session_id)
        # Pre-swap disabled-owner check (under session_order_lock).
        if not await self._is_owner_active(session_id):
            raise _PublishFailureError(
                "Publish failed: the owning account is disabled.",
                owner_disabled=True,
            )
        try:
            swap = replace_published_from_staging(
                staging_path=staging_path,
                published_path=published_path,
                published_root=published_root,
            )
        except PublishStorageError as exc:
            raise _PublishFailureError(
                "Publish failed: the published site could not be updated.",
            ) from exc
        sync_task: asyncio.Task[AliasSyncRollback] = asyncio.create_task(
            asyncio.to_thread(
                sync_alias_mappings,
                published_root,
                session_id,
                route_names,
            ),
        )
        try:
            alias_rollback = await asyncio.shield(sync_task)
        except asyncio.CancelledError:
            completed, result = await await_task_cancellation_safe(
                sync_task,
                timeout_seconds=ALIAS_CANCEL_WAIT_SECONDS,
                timeout_event=(
                    "Published alias sync did not finish after publish "
                    "cancellation: event=alias_sync_cancel_timeout"
                ),
            )
            if completed and isinstance(result, AliasSyncRollback):
                await rollback_alias_changes_cancellation_safe(result)
            self._rollback_swap(swap, staging_path)
            await self._restore_publication_after_cancel_shielded(
                session_id,
                previous,
            )
            raise
        except PublishedAliasError as exc:
            self._rollback_swap(swap, staging_path)
            raise _PublishFailureError(
                "Publish failed: the published site could not be updated.",
            ) from exc
        return await self._run_finalize_and_commit(
            session_id,
            metadata,
            swap,
            staging_path,
            previous,
            alias_rollback=alias_rollback,
        )

    async def _run_finalize_and_commit(
        self,
        session_id: str,
        metadata: PublishMetadata,
        swap: PublishedSwap,
        staging_path: Path,
        previous: _PreviousPublication,
        *,
        alias_rollback: AliasSyncRollback | None = None,
    ) -> dict[str, Any]:
        """Run worker finalize then commit DB success/idle and remove backup."""
        finalize_started = False
        reconcile_state = _ReconcileState()
        try:
            finalize_started = True
            outcome = await self._request_finalize(metadata)
            if not outcome.succeeded:
                await self._reconcile_finalize(metadata, reconcile_state)
                raise _PublishFailureError(
                    sanitize_publish_error(
                        outcome.message
                        or "Publish failed: the publish metadata could not be saved.",
                    ),
                    previous_publication=previous,
                )
            session_json, media_cleanup = await self._persist_success_for_swap(
                session_id,
                metadata,
                previous,
            )
            commit_published_swap(swap)
            cleanup_staging_path(staging_path)
            if (
                self._media_service is not None
                and media_cleanup is not None
                and media_cleanup.has_work
            ):
                await self._media_service.finalize_publish_media_cleanup(media_cleanup)
            return session_json
        except asyncio.CancelledError:
            if finalize_started and not reconcile_state.completed:
                await self._reconcile_finalize_during_cancel(
                    metadata,
                    reconcile_state,
                )
            await self._rollback_alias_changes(alias_rollback)
            self._rollback_swap(swap, staging_path)
            await self._restore_publication_after_cancel_shielded(
                session_id,
                previous,
            )
            raise
        except _PublishFailureError as exc:
            await self._reconcile_for_failure(
                metadata,
                finalize_started,
                reconcile_state,
            )
            await self._rollback_alias_changes(alias_rollback)
            self._rollback_swap(swap, staging_path)
            if exc.owner_disabled:
                # Ensure disabled owner's site is never left online after rollback.
                with contextlib.suppress(Exception):
                    route_names = await self._load_route_names(session_id)
                    await asyncio.to_thread(
                        deletion_storage.remove_published_site,
                        self._workspace,
                        uuid.UUID(session_id),
                        route_names=route_names,
                    )
            raise
        except Exception as exc:
            await self._reconcile_for_failure(
                metadata,
                finalize_started,
                reconcile_state,
            )
            await self._rollback_alias_changes(alias_rollback)
            self._rollback_swap(swap, staging_path)
            logger.error("Unexpected publish success finalization error")
            raise _PublishFailureError(
                "Publish failed: the publish result could not be saved.",
                previous_publication=previous,
            ) from exc

    @staticmethod
    async def _rollback_alias_changes(
        alias_rollback: AliasSyncRollback | None,
    ) -> None:
        """Undo alias mapping changes made for an unsuccessful publish."""
        await rollback_alias_changes_cancellation_safe(alias_rollback)

    async def _load_route_names(self, session_id: str) -> list[str]:
        """Load the session's configured route aliases for publish mapping."""
        try:
            async with self._db() as db:
                return await load_route_names(db, uuid.UUID(session_id))
        except Exception as exc:
            logger.error("Failed to load route config for publish")
            raise _PublishFailureError(
                "Publish failed: the publish result could not be saved.",
            ) from exc

    async def _reconcile_for_failure(
        self,
        metadata: PublishMetadata,
        finalize_started: bool,
        reconcile_state: _ReconcileState,
    ) -> None:
        """Finish publish.json reconciliation before rolling back a failure."""
        if finalize_started and not reconcile_state.completed:
            await self._reconcile_finalize_during_cancel(
                metadata,
                reconcile_state,
            )

    @staticmethod
    def _rollback_swap(swap: PublishedSwap, staging_path: Path) -> None:
        """Roll back the published snapshot and clean staging/temp."""
        rollback_published_swap(swap)
        cleanup_staging_path(staging_path)

    async def _load_previous_publication(
        self,
        session_id: str,
    ) -> _PreviousPublication:
        """Load previous session publication fields before swapping files."""
        try:
            async with self._db() as db:
                session = await db.get(Session, uuid.UUID(session_id))
                if session is None:
                    raise _PublishFailureError(
                        "Publish failed: the session is no longer available.",
                    )
                return _PreviousPublication(
                    published_url=session.published_url,
                    published_at=session.published_at,
                    session_title=session.title,
                    owner_id=session.owner_id,
                )
        except _PublishFailureError:
            raise
        except Exception as exc:
            logger.error("Failed to load previous publish state")
            raise _PublishFailureError(
                "Publish failed: the publish result could not be saved.",
            ) from exc

    async def _persist_success_for_swap(
        self,
        session_id: str,
        metadata: PublishMetadata,
        previous: _PreviousPublication,
    ) -> tuple[dict[str, Any], "PublishMediaActivationCleanup | None"]:
        """Persist success fields with the previous snapshot on ambiguity.

        If the success COMMIT actually landed but the API sees an exception
        (lost acknowledgement/connection drop/post-commit error), the failure
        handler must still write the previous ``published_url``/
        ``published_at`` back to the Session row so it can never stay
        ``failed`` with the failed attempt's publication fields while the old
        published snapshot/publish.json are served.
        """
        try:
            return await self._persist_success(session_id, metadata)
        except _PublishFailureError as exc:
            if exc.owner_disabled:
                raise
            if exc.previous_publication is None:
                raise _PublishFailureError(
                    exc.message,
                    previous_publication=previous,
                ) from exc
            raise
        except Exception as exc:
            logger.error("Failed to persist publish success")
            raise _PublishFailureError(
                "Publish failed: the publish result could not be saved.",
                previous_publication=previous,
            ) from exc

    async def _request_finalize(self, metadata: PublishMetadata) -> PublishBuildOutcome:
        """Call the worker finalize endpoint, mapping transport errors to failure."""
        client = self._get_publish_client()
        try:
            return await client.finalize(metadata)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("Failed to finalize publish metadata")
            return PublishBuildOutcome(
                succeeded=False,
                code="metadata_error",
                message="Publish failed: the publish metadata could not be saved.",
            )

    async def _reconcile_finalize(
        self,
        metadata: PublishMetadata,
        state: _ReconcileState,
    ) -> None:
        """Restore worker publish.json, never swallowing cancellation."""
        if state.completed:
            return
        task = asyncio.create_task(
            self._restore_metadata_with_retry(metadata),
            name=f"publish-restore-{metadata.session_id}",
        )
        try:
            restored = await asyncio.shield(task)
        except asyncio.CancelledError:
            await self._wait_task_after_cancel(task)
            state.completed = True
            self._log_restore_result(task)
            raise
        except Exception:
            logger.error("Failed to reconcile publish.json after ambiguous finalize")
            state.completed = True
            return
        state.completed = True
        if not restored:
            logger.error(
                "Publish metadata restore did not complete after ambiguous finalize",
            )

    async def _reconcile_finalize_during_cancel(
        self,
        metadata: PublishMetadata,
        state: _ReconcileState,
    ) -> None:
        """Finish metadata restore uninterruptibly while already cancelling."""
        if state.completed:
            return
        task = asyncio.create_task(
            self._restore_metadata_with_retry(metadata),
            name=f"publish-restore-cancel-{metadata.session_id}",
        )
        await self._wait_task_after_cancel(task)
        state.completed = True
        self._log_restore_result(task)

    async def _restore_metadata_with_retry(self, metadata: PublishMetadata) -> bool:
        """Call worker restore with a bounded retry for ambiguous finalize."""
        client = self._get_publish_client()
        for attempt in range(RESTORE_ATTEMPTS):
            try:
                result = await client.restore(metadata)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.error(
                    "Failed to reconcile publish.json (attempt %d/%d)",
                    attempt + 1,
                    RESTORE_ATTEMPTS,
                )
            else:
                if result.succeeded:
                    return True
                logger.error(
                    "Publish metadata restore failed (attempt %d/%d)",
                    attempt + 1,
                    RESTORE_ATTEMPTS,
                )
            if attempt + 1 < RESTORE_ATTEMPTS:
                await asyncio.sleep(RESTORE_BACKOFF_SECONDS)
        return False

    @staticmethod
    async def _wait_task_after_cancel(task: asyncio.Task[Any]) -> None:
        """Await a shielded task after cancellation with a bounded deadline."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + RESTORE_CANCEL_WAIT_SECONDS
        while not task.done():
            remaining = deadline - loop.time()
            if remaining <= 0:
                logger.error(
                    "Timed out waiting for publish metadata restore after cancel",
                )
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task
                return
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=remaining)
            except asyncio.CancelledError:
                continue
            except TimeoutError:
                continue
            except Exception:
                return

    @staticmethod
    def _log_restore_result(task: asyncio.Task[bool]) -> None:
        """Log a failed background restore task result without raising."""
        if task.cancelled():
            logger.error("Publish metadata restore was cancelled after timeout")
            return
        try:
            restored = task.result()
        except Exception:
            logger.error("Failed to reconcile publish.json after ambiguous finalize")
            return
        if not restored:
            logger.error(
                "Publish metadata restore did not complete after ambiguous finalize",
            )

    async def _persist_success(
        self,
        session_id: str,
        metadata: PublishMetadata,
    ) -> tuple[dict[str, Any], "PublishMediaActivationCleanup | None"]:
        """Update session success fields and activate media snapshot atomically."""
        parsed = uuid.UUID(session_id)
        media_cleanup: PublishMediaActivationCleanup | None = None
        async with self._db() as db:
            session = await db.get(Session, parsed)
            if session is None:
                raise _PublishFailureError(
                    "Publish failed: the session is no longer available.",
                )
            # Final commit disabled-owner check under FOR SHARE, serializing
            # directly against PATCH /api/admin/users/{id} Step 1's FOR UPDATE.
            owner_active = await db.scalar(
                select(User.is_active)
                .where(User.id == session.owner_id)
                .with_for_update(read=True),
            )
            if not bool(owner_active):
                raise _PublishFailureError(
                    "Publish failed: the owning account is disabled.",
                    owner_disabled=True,
                )
            if self._media_service is not None:
                media_cleanup = (
                    await self._media_service.activate_publish_snapshot_in_tx(
                        db,
                        parsed,
                        metadata.version,
                    )
                )
            session.status = SessionStatus.IDLE
            session.published_url = metadata.published_url
            session.published_at = parse_iso_utc(metadata.published_at)
            session.last_error = None
            session.updated_at = next_after(session.updated_at, utc_now())
            await db.commit()
            return serialize_session(session), media_cleanup

    async def _restore_publication_after_cancel(
        self,
        session_id: str,
        previous: _PreviousPublication,
    ) -> None:
        """Restore publication fields unless the owning account is disabled."""
        try:
            async with self._db() as db:
                session = await db.get(Session, uuid.UUID(session_id))
                if session is None:
                    return
                owner_active = await db.scalar(
                    select(User.is_active).where(User.id == session.owner_id),
                )
                if not bool(owner_active):
                    session.status = SessionStatus.FAILED
                    session.published_url = None
                    session.published_at = None
                    session.last_error = (
                        "Publish failed: the owning account is disabled."
                    )
                else:
                    session.status = SessionStatus.PUBLISHING
                    session.published_url = previous.published_url
                    session.published_at = previous.published_at
                    session.last_error = None
                session.updated_at = next_after(session.updated_at, utc_now())
                await db.commit()
        except BaseException:
            logger.error("Failed to restore publish state after cancellation")

    async def _restore_publication_after_cancel_shielded(
        self,
        session_id: str,
        previous: _PreviousPublication,
    ) -> None:
        """Restore previous publication fields without cancellation interruption."""
        task = asyncio.create_task(
            self._restore_publication_after_cancel(session_id, previous),
            name=f"publish-restore-db-{session_id}",
        )
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await self._wait_task_after_cancel(task)
            raise
        except Exception:
            logger.error("Failed to restore publish state after cancellation")

    async def _broadcast_success(
        self,
        session_id: str,
        metadata: PublishMetadata,
        session_json: dict[str, Any],
    ) -> None:
        """Broadcast published -> session -> status idle frames."""
        await self._hub.broadcast(
            session_id,
            {
                "type": "published",
                "session_id": session_id,
                "published_url": metadata.published_url,
                "published_at": metadata.published_at,
            },
        )
        await self._hub.broadcast(
            session_id,
            {"type": "session", "session": session_json},
        )
        await self._hub.broadcast(
            session_id,
            {
                "type": "status",
                "session_id": session_id,
                "status": SessionStatus.IDLE.value,
            },
        )

    async def _apply_failure_locked(
        self,
        session_id: str,
        message: str,
        previous_publication: _PreviousPublication | None = None,
    ) -> None:
        """Clean staging, persist failed status, and broadcast failure frames."""
        safe_message = sanitize_publish_error(message)
        try:
            await self._cleanup_staging_async(session_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.error("Failed to clean publish staging during failure handling")
        session_json = await self._persist_failure_with_retry(
            session_id,
            safe_message,
            previous_publication,
        )
        if session_json is not None:
            await self._hub.broadcast(
                session_id,
                {"type": "session", "session": session_json},
            )
        await self._hub.broadcast(
            session_id,
            {
                "type": "status",
                "session_id": session_id,
                "status": SessionStatus.FAILED.value,
            },
        )

    async def _persist_failure_with_retry(
        self,
        session_id: str,
        message: str,
        previous_publication: _PreviousPublication | None,
    ) -> dict[str, Any] | None:
        """Persist failed status with a bounded retry for transient DB errors."""
        for attempt in range(FAILURE_PERSIST_ATTEMPTS):
            try:
                return await self._persist_failure(
                    session_id,
                    message,
                    previous_publication,
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.error(
                    "Failed to persist publish failure (attempt %d/%d)",
                    attempt + 1,
                    FAILURE_PERSIST_ATTEMPTS,
                )
                if attempt + 1 < FAILURE_PERSIST_ATTEMPTS:
                    await asyncio.sleep(FAILURE_PERSIST_BACKOFF_SECONDS)
        return None

    async def _persist_failure(
        self,
        session_id: str,
        message: str,
        previous_publication: _PreviousPublication | None,
    ) -> dict[str, Any] | None:
        """Persist failed status, last_error, and restored publication fields.

        Never restores previously cleared ``published_url``/``published_at``
        when the owning account is disabled (``is_active == False``).
        """
        async with self._db() as db:
            session = await db.get(Session, uuid.UUID(session_id))
            if session is None:
                return None
            owner_active = await db.scalar(
                select(User.is_active).where(User.id == session.owner_id),
            )
            session.status = SessionStatus.FAILED
            session.last_error = message
            if not bool(owner_active):
                session.published_url = None
                session.published_at = None
            elif previous_publication is not None:
                session.published_url = previous_publication.published_url
                session.published_at = previous_publication.published_at
            session.updated_at = next_after(session.updated_at, utc_now())
            await db.commit()
            return serialize_session(session)

    async def _backstop_failure(self, session_id: str, message: str) -> None:
        """Attempt a safe failed-status broadcast after an unexpected error."""
        try:
            async with self._turn_coordinator.session_order_lock(session_id):
                await self._apply_failure_locked(session_id, message)
        except Exception:
            logger.error("Failed to record publish failure")

    def _cleanup_staging_sync(self, session_id: str) -> None:
        """Remove a session's staging snapshot synchronously."""
        cleanup_staging_path(self._workspace.staging_path(uuid.UUID(session_id)))

    async def _cleanup_staging_async(self, session_id: str) -> None:
        """Remove a session's staging snapshot off the event loop."""
        try:
            await asyncio.to_thread(self._cleanup_staging_sync, session_id)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                self._cleanup_staging_sync(session_id)
            raise

    async def _session_status(self, session_id: str) -> SessionStatus | None:
        """Read a session's current status for cancellation handling."""
        async with self._db() as db:
            session = await db.get(Session, uuid.UUID(session_id))
            return None if session is None else session.status

    async def _handle_cancelled(self, session_id: str) -> None:
        """Cancel the worker build and reconcile state after task cancellation."""
        await self._cleanup_staging_async(session_id)
        await self._rollback_publish_media(session_id, None)
        client = self._get_publish_client()
        try:
            await asyncio.wait_for(
                client.cancel(session_id),
                timeout=CANCEL_TIMEOUT_SECONDS,
            )
        except (TimeoutError, asyncio.CancelledError, Exception):
            logger.warning("Could not cancel worker publish for session %s", session_id)
        if self._shutting_down:
            return
        try:
            async with self._turn_coordinator.session_order_lock(session_id):
                if await self._session_status(session_id) == SessionStatus.PUBLISHING:
                    await self._apply_failure_locked(
                        session_id,
                        "Publish failed: the publish was cancelled.",
                    )
        except Exception:
            logger.error("Failed to record cancelled publish failure")

    async def shutdown(self) -> None:
        """Cancel active publish tasks, clean staging, and release the slot."""
        async with self._admit_lock:
            self._shutting_down = True
            job = self._active_job
            tasks = [task for task in self._tasks if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if job is not None:
            await self._cleanup_staging_async(job.session_id)
        self._active_job = None

    async def _rollback_publish_media(
        self,
        session_id: str,
        publish_version: str | None,
    ) -> None:
        """Revoke staged published media bindings and restore draft manifest."""
        if self._media_service is None:
            return
        with contextlib.suppress(ValueError, Exception):
            parsed = uuid.UUID(session_id)
            await self._media_service.rollback_publish_staging(
                parsed,
                publish_version=publish_version,
            )
            await self._media_service.restore_draft_manifest(parsed)

    def reconcile_on_startup(self, reconciled_session_ids: list[str]) -> None:
        """Clean stale staging snapshots for sessions reconciled on startup."""
        for session_id in reconciled_session_ids:
            with contextlib.suppress(ValueError):
                self._cleanup_staging_sync(session_id)

    async def reconcile_media_on_startup(
        self,
        reconciled_session_ids: list[str],
    ) -> None:
        """Clean stale staging media bindings and restore draft manifests on boot."""
        if self._media_service is None:
            return
        target_ids: set[uuid.UUID] = set()
        for raw_id in reconciled_session_ids:
            with contextlib.suppress(ValueError):
                target_ids.add(uuid.UUID(raw_id))
        try:
            async with self._db() as db:
                stale_sessions = (
                    await db.scalars(
                        select(AssetBinding.session_id)
                        .where(
                            AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                            AssetBinding.status == AssetBindingStatus.STAGING,
                        )
                        .distinct(),
                    )
                ).all()
                target_ids.update(stale_sessions)
        except Exception:
            logger.warning("Could not query stale staging media bindings on startup")
        for parsed in target_ids:
            await self._media_service.rollback_publish_staging(parsed)
            await self._media_service.restore_draft_manifest(parsed)
