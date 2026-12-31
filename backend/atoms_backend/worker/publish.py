"""Worker publish supervisor: isolated site build, staging copy, publish metadata."""

import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import signal
import stat
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import urlparse

from atoms_backend.constants import (
    APP_DIRNAME,
    LOGS_DIRNAME,
    PUBLISH_BUILD_HOME_DIRNAME,
    PUBLISH_LOG_PREFIX,
    PUBLISH_METADATA_FILENAME,
)
from atoms_backend.errors import ErrorCode
from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    WorkspaceError,
    WorkspaceService,
    encode_publish_metadata,
    parse_session_id,
)
from atoms_backend.settings import publish_registry_host, settings
from atoms_backend.time_utils import utc_now
from atoms_backend.worker.isolation import (
    IsolationContext,
    build_publish_env,
    handoff_workspace_to_session,
    prepare_session_isolation,
    reclaim_workspace_for_supervisor,
    session_pnpm_store_dir,
    subprocess_privileges,
)

logger = logging.getLogger(__name__)


def _stage_marker(stage: str, event: str) -> str:
    """Return one stdout marker line emitted around a default build stage."""
    return f"[atoms-publish-stage] {stage} {event}"


STAGE_MARKER_INSTALL_START = _stage_marker("install", "start")
STAGE_MARKER_INSTALL_DONE = _stage_marker("install", "done")
STAGE_MARKER_BUILD_START = _stage_marker("build", "start")
STAGE_MARKER_BUILD_DONE = _stage_marker("build", "done")
DEFAULT_BUILD_SCRIPT = (
    'set -eu\ncd -- "$1"\n'
    f"printf '%s\\n' '{STAGE_MARKER_INSTALL_START}'\n"
    'pnpm install --frozen-lockfile --prefer-offline --registry "$2" '
    '--store-dir "$3"\n'
    f"printf '%s\\n' '{STAGE_MARKER_INSTALL_DONE}'\n"
    f"printf '%s\\n' '{STAGE_MARKER_BUILD_START}'\n"
    "pnpm build\n"
    f"printf '%s\\n' '{STAGE_MARKER_BUILD_DONE}'\n"
)
PUBLISH_SLOW_STAGE_SECONDS = 60.0
STAGE_MARKER_MAX_BUFFER_BYTES = 512
_STAGE_START_MARKERS = {
    STAGE_MARKER_INSTALL_START.encode("utf-8"): "install",
    STAGE_MARKER_BUILD_START.encode("utf-8"): "build",
}
_STAGE_DONE_MARKERS = {
    STAGE_MARKER_INSTALL_DONE.encode("utf-8"): "install",
    STAGE_MARKER_BUILD_DONE.encode("utf-8"): "build",
}
PUBLISH_LOG_MAX_BYTES = 10 * 1024 * 1024
PUBLISH_DIST_MAX_BYTES = 100 * 1024 * 1024
PUBLISH_DIST_MAX_FILES = 2000
PUBLISH_JSON_MAX_BYTES = 1024 * 1024
PUBLISH_BACKUP_DIRNAME = ".publish-backups"
APP_REQUIRED_FILENAMES = ("package.json", "pnpm-lock.yaml", "index.html")
VERSION_PATTERN = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
LOG_TOKEN_BYTES = 3
READ_CHUNK_SIZE = 65_536
DEFAULT_GRACE_SECONDS = 2.0
SHUTDOWN_WAIT_SECONDS = 5.0


class WorkerPublishError(Exception):
    """An error raised before a worker publish or finalize starts."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class _PublishSetupError(RuntimeError):
    """A safe internal setup error that maps to a publish failure summary."""


class _PublishStageError(RuntimeError):
    """A safe validation/staging error with a contract result code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class PublishMetadata:
    """Publish metadata supplied by the backend API."""

    session_id: str
    published_url: str
    published_at: str
    version: str
    assets_manifest: dict[str, Any] | None = None


@dataclass(slots=True)
class ActivePublish:
    """Runtime state for the single active worker publish build."""

    session_id: str
    process: asyncio.subprocess.Process | None = None
    cancel_requested: bool = False
    finished: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(slots=True)
class _CopyBudget:
    """Track bounded copy size/file count while staging a built site."""

    max_bytes: int
    max_files: int
    total_bytes: int = 0
    total_files: int = 0


@dataclass(frozen=True, slots=True)
class _PublishBuildConfig:
    """Safe publish-only build environment and log metadata."""

    env: dict[str, str]
    registry_url: str
    registry_host: str
    store_dir: str
    store_source: str = "session"
    store_status: str = "empty"
    config_line: str = ""


@dataclass(slots=True)
class _BuildStageTracker:
    """Track build stage markers and their wall-clock durations."""

    started_at: float
    current_stage: str = "starting"
    stage_started_at: float = 0.0
    completed: dict[str, float] = field(default_factory=dict)
    _stage_seen: dict[str, float] = field(default_factory=dict)
    _buffer: bytearray = field(default_factory=bytearray)

    def __post_init__(self) -> None:
        """Start the first stage clock at the overall build start."""
        self.stage_started_at = self.started_at

    def feed(self, chunk: bytes) -> None:
        """Consume build output chunks and update stage timestamps."""
        if not chunk:
            return
        self._buffer.extend(chunk)
        while True:
            newline = self._buffer.find(b"\n")
            if newline < 0:
                break
            line = bytes(self._buffer[:newline]).rstrip(b"\r")
            del self._buffer[: newline + 1]
            self._observe_line(line)
        if len(self._buffer) > STAGE_MARKER_MAX_BUFFER_BYTES:
            self._buffer.clear()

    def _observe_line(self, line: bytes) -> None:
        """Apply one complete output line if it is a known stage marker."""
        stage = _STAGE_START_MARKERS.get(line)
        if stage is not None:
            now = time.monotonic()
            self.current_stage = stage
            self.stage_started_at = now
            self._stage_seen[stage] = now
            return
        done_stage = _STAGE_DONE_MARKERS.get(line)
        if done_stage is not None:
            now = time.monotonic()
            started = self._stage_seen.pop(done_stage, None)
            if started is not None:
                self.completed[done_stage] = max(0.0, now - started)
            self.current_stage = "finishing"
            self.stage_started_at = now


def _is_real_directory(path: Path) -> bool:
    """Return True only for an existing non-symlink directory."""
    try:
        info = path.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode)


def _swap_in_publish_manifest_sync(
    workspace: Path,
    published_manifest: dict[str, Any],
    template_dir: Path | None,
) -> bytes | None:
    """Save existing draft manifest bytes and write published-mode aetherAssets.json."""
    from atoms_backend.services.media_workspace import (  # noqa: PLC0415
        read_workspace_manifest_bytes_safe,
        write_workspace_manifest_sync,
    )

    previous = read_workspace_manifest_bytes_safe(
        workspace,
        max_bytes=PUBLISH_JSON_MAX_BYTES,
    )
    write_workspace_manifest_sync(
        workspace,
        published_manifest,
        template_dir=template_dir,
    )
    return previous


def _restore_draft_manifest_sync(
    workspace: Path,
    previous_bytes: bytes | None,
) -> None:
    """Restore previous draft aetherAssets.json (or empty draft) after build."""
    from atoms_backend.services.media_workspace import (  # noqa: PLC0415
        EMPTY_DRAFT_MANIFEST,
        write_workspace_manifest_sync,
    )

    manifest: dict[str, Any] = dict(EMPTY_DRAFT_MANIFEST)
    if previous_bytes is not None:
        try:
            parsed: Any = json.loads(previous_bytes.decode("utf-8"))
            if isinstance(parsed, dict) and parsed.get("mode") == "draft":
                manifest = parsed
        except (UnicodeDecodeError, ValueError):
            manifest = dict(EMPTY_DRAFT_MANIFEST)
    write_workspace_manifest_sync(workspace, manifest, template_dir=None)


def _directory_has_entries(path: Path) -> bool:
    """Return whether a real directory has at least one entry."""
    if not _is_real_directory(path):
        return False
    try:
        with os.scandir(path) as entries:
            return next(entries, None) is not None
    except OSError:
        return False


def _read_modules_store_dir(modules_file: Path) -> str | None:
    """Safely read the recorded pnpm storeDir from node_modules/.modules.yaml."""
    try:
        fd = os.open(
            modules_file,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
        )
    except OSError:
        return None
    result: str | None = None
    try:
        info = os.fstat(fd)
        if stat.S_ISREG(info.st_mode) and info.st_size <= PUBLISH_JSON_MAX_BYTES:
            data = os.read(fd, PUBLISH_JSON_MAX_BYTES + 1)
            if len(data) <= PUBLISH_JSON_MAX_BYTES:
                payload: Any = json.loads(data.decode("utf-8"))
                store_dir = (
                    payload.get("storeDir") if isinstance(payload, dict) else None
                )
                if isinstance(store_dir, str) and store_dir:
                    result = store_dir
    except (OSError, ValueError, UnicodeDecodeError):
        result = None
    finally:
        os.close(fd)
    return result


def _store_matches(recorded_store_dir: str, store_dir: Path) -> bool:
    """Return whether a recorded pnpm storeDir is the session store path."""
    try:
        recorded = Path(recorded_store_dir)
    except (TypeError, ValueError):
        return False
    if not recorded.is_absolute():
        return False
    return recorded == store_dir or store_dir in recorded.parents


def inspect_publish_store_status(workspace: Path, dsh_home: Path) -> str:
    """Classify publish pnpm store reuse without reading untrusted symlinks."""
    store_dir = session_pnpm_store_dir(dsh_home)
    node_modules = workspace / APP_DIRNAME / "node_modules"
    if _is_real_directory(node_modules):
        recorded = _read_modules_store_dir(node_modules / ".modules.yaml")
        if recorded is None:
            return "unknown"
        return "reuse" if _store_matches(recorded, store_dir) else "mismatch"
    if _directory_has_entries(store_dir):
        return "cached"
    return "empty"


def _format_ms(seconds: float | None) -> str:
    """Format a fractional duration as integer milliseconds or 'na'."""
    if seconds is None:
        return "na"
    return str(max(0, round(seconds * 1000)))


def validate_session_id(value: str) -> str:
    """Validate and canonicalize a session UUID string."""
    try:
        return str(parse_session_id(value))
    except InvalidSessionIdError as exc:
        raise ValueError("session_id must be a valid UUID.") from exc


def validate_publish_url(value: str) -> str:
    """Validate the published URL supplied by the backend API."""
    candidate = value.strip()
    if not candidate or len(candidate) > 1000 or any(ch.isspace() for ch in value):
        raise ValueError("published_url is invalid.")
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("published_url is invalid.")
    return candidate


def validate_published_at(value: str) -> str:
    """Validate an ISO 8601 UTC published_at timestamp."""
    candidate = value.strip()
    if not candidate.endswith("Z") or len(candidate) > 64:
        raise ValueError("published_at must be an ISO 8601 UTC timestamp.")
    try:
        parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("published_at must be an ISO 8601 UTC timestamp.") from exc
    if parsed.tzinfo is None:
        raise ValueError("published_at must be an ISO 8601 UTC timestamp.")
    return candidate


def validate_version(value: str) -> str:
    """Validate the UTC build timestamp version (YYYYMMDDTHHMMSSZ)."""
    candidate = value.strip()
    if not VERSION_PATTERN.fullmatch(candidate):
        raise ValueError("version must match YYYYMMDDTHHMMSSZ.")
    return candidate


def validate_assets_manifest(
    value: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Validate and clone an optional published ``aetherAssets.json`` manifest."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("assets_manifest must be a JSON object.")
    if "version" in value:
        raw_version = value["version"]
        if (
            isinstance(raw_version, bool)
            or not isinstance(raw_version, int)
            or raw_version < 1
        ):
            raise ValueError("assets_manifest.version must be a positive integer.")
    if "mode" in value and value["mode"] not in {"draft", "published"}:
        raise ValueError("assets_manifest.mode must be 'draft' or 'published'.")
    if "assets" in value and not isinstance(value["assets"], dict):
        raise ValueError("assets_manifest.assets must be a JSON object.")
    try:
        encoded = json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("assets_manifest must be valid JSON.") from exc
    if len(encoded) > PUBLISH_JSON_MAX_BYTES:
        raise ValueError("assets_manifest exceeds maximum allowed size.")
    parsed: dict[str, Any] = json.loads(encoded.decode("utf-8"))
    return parsed


def _validate_metadata(metadata: PublishMetadata) -> PublishMetadata:
    """Validate all metadata fields, raising WorkerPublishError on bad input."""
    try:
        return PublishMetadata(
            session_id=validate_session_id(metadata.session_id),
            published_url=validate_publish_url(metadata.published_url),
            published_at=validate_published_at(metadata.published_at),
            version=validate_version(metadata.version),
            assets_manifest=validate_assets_manifest(metadata.assets_manifest),
        )
    except ValueError as exc:
        raise WorkerPublishError(
            400,
            ErrorCode.INVALID_REQUEST.value,
            str(exc),
        ) from exc


def _metadata_fields(metadata: PublishMetadata) -> dict[str, str]:
    """Return the three API-supplied metadata fields for comparisons."""
    return {
        "published_url": metadata.published_url,
        "published_at": metadata.published_at,
        "version": metadata.version,
    }


def _sanitize_summary(message: str) -> str:
    """Return a short single-line error summary with internal tokens redacted."""
    raw = message
    for secret in (settings.worker_token, settings.internal_token):
        if secret:
            raw = raw.replace(secret, "[redacted]")
    single_line = " ".join(raw.split())
    return single_line[:500] or "Publish failed."


def _signal_process_group(
    process: asyncio.subprocess.Process,
    sig: signal.Signals,
) -> bool:
    """Signal the build child's dedicated process group when permitted."""
    try:
        os.killpg(process.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        return False
    return True


def _write_all(fd: int, content: bytes) -> None:
    """Write all bytes to a file descriptor, handling partial writes."""
    view = memoryview(content)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write")
        view = view[written:]


def _failure(
    session_id: str,
    code: str,
    message: str,
    log_file: str | None = None,
) -> dict[str, Any]:
    """Build a structured failed publish result."""
    result: dict[str, Any] = {
        "outcome": "failed",
        "session_id": session_id,
        "code": code,
        "message": _sanitize_summary(message),
    }
    if log_file is not None:
        result["log_file"] = log_file
    return result


class PublishSupervisor:
    """Run one isolated site build at a time and write publish metadata."""

    def __init__(
        self,
        workspace_service: WorkspaceService,
        *,
        build_script: str | None = None,
        timeout_seconds: float | None = None,
        exit_grace_seconds: float = DEFAULT_GRACE_SECONDS,
        kill_grace_seconds: float = DEFAULT_GRACE_SECONDS,
        slow_log_seconds: float | None = None,
    ) -> None:
        self._workspace_service = workspace_service
        self._build_script = build_script or DEFAULT_BUILD_SCRIPT
        self._timeout_seconds = timeout_seconds
        self._exit_grace_seconds = exit_grace_seconds
        self._kill_grace_seconds = kill_grace_seconds
        self._slow_log_threshold = slow_log_seconds
        self._lock = asyncio.Lock()
        self._metadata_lock = asyncio.Lock()
        self._active: ActivePublish | None = None

    def timeout_seconds(self) -> float:
        """Return the configured bounded build timeout."""
        if self._timeout_seconds is not None:
            return self._timeout_seconds
        return settings.publish_timeout_seconds

    def is_building(self, session_id: str) -> bool:
        """Return whether a build is active for the session."""
        active = self._active
        return active is not None and active.session_id == session_id

    async def publish(self, metadata: PublishMetadata) -> dict[str, Any]:
        """Build and stage one session's site, returning a result dictionary."""
        validated = _validate_metadata(metadata)
        parsed = uuid.UUID(validated.session_id)
        workspace = self._workspace_service.workspace_path(parsed)
        if not workspace.is_dir() or workspace.is_symlink():
            raise WorkerPublishError(
                404,
                ErrorCode.WORKSPACE_NOT_FOUND.value,
                "Session workspace not found.",
            )
        async with self._lock:
            if self._active is not None:
                raise WorkerPublishError(
                    409,
                    ErrorCode.PUBLISH_BUSY.value,
                    "Another publish build is already running.",
                )
            active = ActivePublish(session_id=validated.session_id)
            self._active = active
        result: dict[str, Any] = _failure(
            validated.session_id,
            "worker_error",
            "Publish failed: an unexpected error occurred (see logs).",
        )
        try:
            result = await self._execute_publish(active, validated, parsed, workspace)
        except asyncio.CancelledError:
            active.cancel_requested = True
            if active.process is not None:
                await self._terminate_process(active.process)
            await self._cleanup_staging_async(parsed)
            raise
        except WorkerPublishError:
            await self._cleanup_staging_async(parsed)
            raise
        except Exception:
            logger.error("Unexpected worker publish error")
            await self._cleanup_staging_async(parsed)
            result = _failure(
                validated.session_id,
                "worker_error",
                "Publish failed: the build could not be completed (see logs).",
            )
        finally:
            async with self._lock:
                if self._active is active:
                    self._active = None
            active.finished.set()
        if result.get("outcome") != "succeeded":
            await self._cleanup_staging_async(parsed)
        return result

    async def _execute_publish(  # noqa: C901, PLR0911, PLR0912
        self,
        active: ActivePublish,
        metadata: PublishMetadata,
        parsed: uuid.UUID,
        workspace: Path,
    ) -> dict[str, Any]:
        """Execute one build: prepare workspace, run script, and stage dist."""
        try:
            context = await asyncio.to_thread(
                prepare_session_isolation,
                self._workspace_service,
                metadata.session_id,
            )
        except WorkspaceError as exc:
            raise WorkerPublishError(
                500,
                ErrorCode.INTERNAL_ERROR.value,
                "Could not prepare session isolation.",
            ) from exc
        log_handle: BinaryIO | None = None
        log_name: str | None = None
        claimed = False
        manifest_swapped = False
        previous_manifest_bytes: bytes | None = None
        try:
            await asyncio.to_thread(
                reclaim_workspace_for_supervisor,
                context,
                self._workspace_service,
            )
            claimed = context.is_root_uid_isolation
            try:
                log_handle, log_name, build_home = self._prepare_build_paths(
                    workspace,
                    metadata,
                )
            except _PublishSetupError as exc:
                return _failure(
                    metadata.session_id,
                    "worker_error",
                    str(exc),
                )
            if active.cancel_requested:
                return _failure(
                    metadata.session_id,
                    "cancelled",
                    "Publish failed: the build was cancelled (see logs).",
                    log_name,
                )
            # Validate app/ while the supervisor still owns and can traverse
            # the workspace: after handoff the 0700 session-owned workspace is
            # unreadable to a root supervisor without CAP_DAC_OVERRIDE.
            invalid_app = self._validate_app_dir(
                workspace / APP_DIRNAME,
                log_handle,
                metadata.session_id,
                log_name,
            )
            if invalid_app is not None:
                return invalid_app
            if active.cancel_requested:
                return _failure(
                    metadata.session_id,
                    "cancelled",
                    "Publish failed: the build was cancelled (see logs).",
                    log_name,
                )
            if metadata.assets_manifest is not None:
                previous_manifest_bytes = await asyncio.to_thread(
                    _swap_in_publish_manifest_sync,
                    workspace,
                    metadata.assets_manifest,
                    self._workspace_service.template_dir,
                )
                manifest_swapped = True
            try:
                build_config = await asyncio.to_thread(
                    self._prepare_build_config,
                    context,
                    workspace,
                    build_home,
                )
            except _PublishSetupError as exc:
                logger.warning("publish failed outcome=worker_error stage=setup")
                return _failure(
                    metadata.session_id,
                    "worker_error",
                    str(exc),
                    log_name,
                )
            self._write_config_log(log_handle, build_config)
            if active.cancel_requested:
                return _failure(
                    metadata.session_id,
                    "cancelled",
                    "Publish failed: the build was cancelled (see logs).",
                    log_name,
                )
            await asyncio.to_thread(
                handoff_workspace_to_session,
                context,
                self._workspace_service,
            )
            claimed = False
            return await self._run_build_and_stage(
                active=active,
                metadata=metadata,
                parsed=parsed,
                context=context,
                workspace=workspace,
                build_config=build_config,
                log_handle=log_handle,
                log_name=log_name,
            )
        finally:
            if log_handle is not None:
                with contextlib.suppress(OSError):
                    log_handle.close()
            active.process = None
            if manifest_swapped:
                with contextlib.suppress(Exception):
                    if not claimed and context.is_root_uid_isolation:
                        await asyncio.to_thread(
                            reclaim_workspace_for_supervisor,
                            context,
                            self._workspace_service,
                        )
                        claimed = True
                    await asyncio.to_thread(
                        _restore_draft_manifest_sync,
                        workspace,
                        previous_manifest_bytes,
                    )
            if claimed:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(
                        handoff_workspace_to_session,
                        context,
                        self._workspace_service,
                    )

    async def _run_build_and_stage(
        self,
        *,
        active: ActivePublish,
        metadata: PublishMetadata,
        parsed: uuid.UUID,
        context: IsolationContext,
        workspace: Path,
        build_config: _PublishBuildConfig,
        log_handle: BinaryIO,
        log_name: str,
    ) -> dict[str, Any]:
        """Spawn the build script, wait for it, and stage a successful dist."""
        app_path = workspace / APP_DIRNAME
        if active.cancel_requested:
            return _failure(
                metadata.session_id,
                "cancelled",
                "Publish failed: the build was cancelled (see logs).",
                log_name,
            )
        tracker = _BuildStageTracker(started_at=time.monotonic())
        try:
            process = await self._spawn_build(context, app_path, build_config)
        except _PublishSetupError as exc:
            self._emit_build_timing(
                log_handle,
                tracker,
                build_config,
                "worker_error",
                stage_override="spawn",
            )
            return _failure(metadata.session_id, "worker_error", str(exc), log_name)
        active.process = process
        if active.cancel_requested:
            await self._terminate_process(process)
            self._emit_build_timing(log_handle, tracker, build_config, "cancelled")
            return _failure(
                metadata.session_id,
                "cancelled",
                "Publish failed: the build was cancelled (see logs).",
                log_name,
            )
        failure = await self._wait_for_build(
            active,
            process,
            log_handle,
            metadata.session_id,
            log_name,
            tracker=tracker,
            build_config=build_config,
        )
        if failure is not None:
            return failure
        if active.cancel_requested:
            return _failure(
                metadata.session_id,
                "cancelled",
                "Publish failed: the build was cancelled (see logs).",
                log_name,
            )
        return await self._reclaim_and_stage(
            active=active,
            metadata=metadata,
            parsed=parsed,
            context=context,
            workspace=workspace,
            log_name=log_name,
        )

    async def _reclaim_and_stage(
        self,
        *,
        active: ActivePublish,
        metadata: PublishMetadata,
        parsed: uuid.UUID,
        context: IsolationContext,
        workspace: Path,
        log_name: str,
    ) -> dict[str, Any]:
        """Reclaim the workspace for staging and stage the built site."""
        claimed = False
        try:
            await asyncio.to_thread(
                reclaim_workspace_for_supervisor,
                context,
                self._workspace_service,
            )
            claimed = context.is_root_uid_isolation
            if active.cancel_requested:
                await self._cleanup_staging_async(parsed)
                return _failure(
                    metadata.session_id,
                    "cancelled",
                    "Publish failed: the build was cancelled (see logs).",
                    log_name,
                )
            return await self._stage_build(
                metadata,
                parsed,
                workspace,
                log_name,
                active,
            )
        finally:
            if claimed:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(
                        handoff_workspace_to_session,
                        context,
                        self._workspace_service,
                    )

    def _prepare_build_config(
        self,
        context: IsolationContext,
        workspace: Path,
        build_home: Path,
    ) -> _PublishBuildConfig:
        """Build publish-only env config and classify store reuse safely.

        Runs in a worker thread and never touches the publish log handle, so a
        cancelled publish task may close the log while this thread finishes.
        """
        registry = settings.publish_npm_registry
        try:
            env = build_publish_env(
                build_home,
                dsh_home=context.dsh_home,
                registry=registry,
            )
        except ValueError as exc:
            logger.error("Publish registry configuration is invalid")
            raise _PublishSetupError(
                "Publish failed: the publish registry configuration is invalid "
                "(see logs).",
            ) from exc
        registry_host = publish_registry_host(registry)
        store_status = inspect_publish_store_status(workspace, context.dsh_home)
        store_dir = session_pnpm_store_dir(context.dsh_home)
        timeout_text = self._format_timeout()
        config_line = (
            f"publish config registry_host={registry_host} store_source=session "
            f"store_status={store_status} timeout_seconds={timeout_text}\n"
        )
        logger.info(
            "publish config registry_host=%s store_source=session "
            "store_status=%s timeout_seconds=%s",
            registry_host,
            store_status,
            timeout_text,
        )
        return _PublishBuildConfig(
            env=env,
            registry_url=registry,
            registry_host=registry_host,
            store_dir=str(store_dir),
            store_source="session",
            store_status=store_status,
            config_line=config_line,
        )

    @staticmethod
    def _write_config_log(
        log_handle: BinaryIO,
        build_config: _PublishBuildConfig,
    ) -> None:
        """Write the config line on the event loop, safe if the log closed."""
        with contextlib.suppress(OSError, ValueError):
            log_handle.write(build_config.config_line.encode("utf-8"))
            log_handle.flush()

    def _slow_log_seconds(self) -> float:
        """Return the slow-build warning threshold in seconds."""
        if self._slow_log_threshold is not None:
            return self._slow_log_threshold
        return PUBLISH_SLOW_STAGE_SECONDS

    def _emit_build_timing(
        self,
        log_handle: BinaryIO,
        tracker: _BuildStageTracker,
        build_config: _PublishBuildConfig,
        outcome: str,
        *,
        stage_override: str | None = None,
    ) -> None:
        """Write safe timing fields to the log and structured worker logs."""
        now = time.monotonic()
        total_seconds = max(0.0, now - tracker.started_at)
        total_ms = _format_ms(total_seconds)
        if outcome == "succeeded":
            stage = "complete"
            stage_elapsed_ms = "na"
        else:
            stage = stage_override or tracker.current_stage
            stage_elapsed_ms = _format_ms(
                max(0.0, now - tracker.stage_started_at),
            )
        install_ms = _format_ms(tracker.completed.get("install"))
        build_ms = _format_ms(tracker.completed.get("build"))
        timeout_text = self._format_timeout()
        line = (
            f"publish timing outcome={outcome} stage={stage} total_ms={total_ms} "
            f"stage_elapsed_ms={stage_elapsed_ms} install_ms={install_ms} "
            f"build_ms={build_ms} registry_host={build_config.registry_host} "
            f"store_source={build_config.store_source} "
            f"store_status={build_config.store_status} "
            f"timeout_seconds={timeout_text}\n"
        )
        with contextlib.suppress(OSError):
            log_handle.write(line.encode("utf-8"))
            log_handle.flush()
        logger.info(
            "publish timing outcome=%s stage=%s total_ms=%s "
            "stage_elapsed_ms=%s install_ms=%s build_ms=%s registry_host=%s "
            "store_source=%s store_status=%s timeout_seconds=%s",
            outcome,
            stage,
            total_ms,
            stage_elapsed_ms,
            install_ms,
            build_ms,
            build_config.registry_host,
            build_config.store_source,
            build_config.store_status,
            timeout_text,
        )
        slow_threshold = self._slow_log_seconds()
        slow = total_seconds >= slow_threshold or any(
            duration >= slow_threshold for duration in tracker.completed.values()
        )
        if outcome != "succeeded":
            logger.warning(
                "publish failed outcome=%s stage=%s total_ms=%s "
                "stage_elapsed_ms=%s install_ms=%s build_ms=%s "
                "registry_host=%s store_source=%s store_status=%s "
                "timeout_seconds=%s",
                outcome,
                stage,
                total_ms,
                stage_elapsed_ms,
                install_ms,
                build_ms,
                build_config.registry_host,
                build_config.store_source,
                build_config.store_status,
                timeout_text,
            )
        elif slow:
            logger.warning(
                "publish build slow outcome=%s stage=%s total_ms=%s "
                "stage_elapsed_ms=%s install_ms=%s build_ms=%s "
                "registry_host=%s store_source=%s store_status=%s "
                "timeout_seconds=%s",
                outcome,
                stage,
                total_ms,
                stage_elapsed_ms,
                install_ms,
                build_ms,
                build_config.registry_host,
                build_config.store_source,
                build_config.store_status,
                timeout_text,
            )

    def _prepare_build_paths(
        self,
        workspace: Path,
        metadata: PublishMetadata,
    ) -> tuple[BinaryIO, str, Path]:
        """Create the build home/log file as supervisor and return handles."""
        logs_dir = workspace / LOGS_DIRNAME
        if logs_dir.is_symlink():
            raise _PublishSetupError(
                "Publish failed: the build log directory is invalid (see logs).",
            )
        logs_dir.mkdir(mode=0o700, exist_ok=True)
        if not logs_dir.is_dir():
            raise _PublishSetupError(
                "Publish failed: the build log directory is invalid (see logs).",
            )
        build_home = workspace / PUBLISH_BUILD_HOME_DIRNAME
        if build_home.is_symlink():
            raise _PublishSetupError(
                "Publish failed: the build workspace is invalid (see logs).",
            )
        build_home.mkdir(mode=0o700, exist_ok=True)
        tmp_dir = build_home / "tmp"
        if tmp_dir.is_symlink():
            raise _PublishSetupError(
                "Publish failed: the build workspace is invalid (see logs).",
            )
        tmp_dir.mkdir(mode=0o700, exist_ok=True)
        stamp = utc_now().strftime("%Y%m%dT%H%M%S%fZ")
        token = secrets.token_hex(LOG_TOKEN_BYTES)
        log_name = f"{PUBLISH_LOG_PREFIX}{stamp}-{token}.log"
        log_path = logs_dir / log_name
        try:
            fd = os.open(
                log_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
            )
            log_handle = os.fdopen(fd, "wb")
        except OSError as exc:
            raise _PublishSetupError(
                "Publish failed: the build log could not be opened (see logs).",
            ) from exc
        try:
            header = (
                f"publish start session={metadata.session_id} "
                f"version={metadata.version} started_at={utc_now().isoformat()}\n"
            )
            log_handle.write(header.encode("utf-8"))
            log_handle.flush()
        except OSError:
            with contextlib.suppress(OSError):
                log_handle.close()
            raise _PublishSetupError(
                "Publish failed: the build log could not be written (see logs).",
            ) from None
        return log_handle, log_name, build_home

    @staticmethod
    def _validate_app_dir(
        app_path: Path,
        log_handle: BinaryIO,
        session_id: str,
        log_name: str,
    ) -> dict[str, Any] | None:
        """Verify app/ and its starter files before the untrusted build spawns."""
        try:
            app_stat = app_path.lstat()
        except OSError:
            app_stat = None
        invalid = (
            app_stat is None
            or not stat.S_ISDIR(app_stat.st_mode)
            or app_path.is_symlink()
        )
        if not invalid:
            invalid = not all(
                PublishSupervisor._is_real_file(app_path / name)
                for name in APP_REQUIRED_FILENAMES
            )
        if invalid:
            with contextlib.suppress(OSError):
                log_handle.write(b"app directory is missing or invalid\n")
                log_handle.flush()
            return _failure(
                session_id,
                "build_error",
                "Publish failed: the site app directory is missing or invalid "
                "(see logs).",
                log_name,
            )
        return None

    async def _spawn_build(
        self,
        context: IsolationContext,
        app_path: Path,
        build_config: _PublishBuildConfig,
    ) -> asyncio.subprocess.Process:
        """Spawn the build shell command as the per-session uid."""
        privileges = subprocess_privileges(context)
        spawn_kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.DEVNULL,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.STDOUT,
            "cwd": str(self._workspace_service.workspaces_root()),
            "env": build_config.env,
            "limit": 8 * 1024 * 1024,
            "start_new_session": True,
        }
        if privileges.user is not None:
            spawn_kwargs["user"] = privileges.user
            spawn_kwargs["group"] = privileges.group
            spawn_kwargs["extra_groups"] = list(privileges.extra_groups or ())
        command = [
            "/bin/sh",
            "-c",
            self._build_script,
            "atoms-publish",
            str(app_path),
            build_config.registry_url,
            build_config.store_dir,
        ]
        try:
            return await asyncio.create_subprocess_exec(*command, **spawn_kwargs)
        except OSError as exc:
            raise _PublishSetupError(
                "Publish failed: the build process could not be started (see logs).",
            ) from exc

    async def _wait_for_build(
        self,
        active: ActivePublish,
        process: asyncio.subprocess.Process,
        log_handle: BinaryIO,
        session_id: str,
        log_name: str,
        *,
        tracker: _BuildStageTracker,
        build_config: _PublishBuildConfig,
    ) -> dict[str, Any] | None:
        """Wait for the build with a bounded timeout and capture its output."""
        pump_task = asyncio.create_task(
            self._pump_output(process, log_handle, tracker),
        )
        timed_out = False
        failure: dict[str, Any] | None = None
        try:
            try:
                await asyncio.wait_for(
                    process.wait(),
                    timeout=self.timeout_seconds(),
                )
            except TimeoutError:
                timed_out = True
                await self._terminate_process(process)
                await self._wait_returncode(process, self._kill_grace_seconds)
                failure = _failure(
                    session_id,
                    "timeout",
                    "Publish failed: the build timed out after "
                    f"{self._format_timeout()} seconds (see logs).",
                    log_name,
                )
            else:
                failure = self._exit_failure(
                    active,
                    process,
                    session_id,
                    log_name,
                )
            _signal_process_group(process, signal.SIGKILL)
            await self._finish_pump(pump_task)
            self._write_footer(log_handle, process.returncode, timed_out, failure)
            outcome = "succeeded" if failure is None else str(failure.get("code"))
            self._emit_build_timing(
                log_handle,
                tracker,
                build_config,
                outcome,
            )
            return failure
        except asyncio.CancelledError:
            active.cancel_requested = True
            await self._terminate_process(process)
            pump_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pump_task
            raise
        except _PublishSetupError:
            raise
        finally:
            if not pump_task.done():
                pump_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await pump_task

    def _exit_failure(
        self,
        active: ActivePublish,
        process: asyncio.subprocess.Process,
        session_id: str,
        log_name: str,
    ) -> dict[str, Any] | None:
        """Map a finished build process to a safe failure summary."""
        if active.cancel_requested:
            return _failure(
                session_id,
                "cancelled",
                "Publish failed: the build was cancelled (see logs).",
                log_name,
            )
        if process.returncode == 0:
            return None
        code = process.returncode if process.returncode is not None else -1
        if code < 0:
            message = "Publish failed: the build was terminated (see logs)."
        else:
            message = f"Publish failed: build exited with code {code} (see logs)."
        return _failure(session_id, "build_error", message, log_name)

    def _format_timeout(self) -> str:
        """Format the timeout seconds compactly for error summaries."""
        timeout = self.timeout_seconds()
        if timeout.is_integer():
            return str(int(timeout))
        return f"{timeout:g}"

    @staticmethod
    def _write_footer(
        log_handle: BinaryIO,
        returncode: int | None,
        timed_out: bool,
        failure: dict[str, Any] | None,
    ) -> None:
        """Write a final build outcome line to the log without secrets."""
        outcome = "succeeded" if failure is None else str(failure.get("code"))
        line = (
            f"publish finished exit_code={returncode} timed_out={timed_out} "
            f"outcome={outcome}\n"
        )
        with contextlib.suppress(OSError):
            log_handle.write(line.encode("utf-8"))
            log_handle.flush()

    async def _pump_output(
        self,
        process: asyncio.subprocess.Process,
        log_handle: BinaryIO,
        tracker: _BuildStageTracker | None = None,
    ) -> None:
        """Copy build stdout/stderr into the log file with a size cap."""
        stdout = process.stdout
        if stdout is None:
            return
        written = 0
        truncated = False
        try:
            while True:
                chunk = await stdout.read(READ_CHUNK_SIZE)
                if not chunk:
                    return
                if tracker is not None:
                    tracker.feed(chunk)
                if written >= PUBLISH_LOG_MAX_BYTES:
                    if not truncated:
                        self._write_truncation(log_handle)
                        truncated = True
                    continue
                remaining = PUBLISH_LOG_MAX_BYTES - written
                data = chunk[:remaining]
                with contextlib.suppress(OSError):
                    log_handle.write(data)
                    log_handle.flush()
                written += len(data)
                if len(chunk) > remaining and not truncated:
                    self._write_truncation(log_handle)
                    truncated = True
        except (asyncio.CancelledError, OSError, ValueError):
            return

    @staticmethod
    def _write_truncation(log_handle: BinaryIO) -> None:
        """Append a truncation marker when build output exceeds the cap."""
        with contextlib.suppress(OSError):
            log_handle.write(b"\n[publish log truncated]\n")
            log_handle.flush()

    @staticmethod
    async def _finish_pump(pump_task: asyncio.Task[None]) -> None:
        """Wait briefly for log capture to drain, then cancel it."""
        if not pump_task.done():
            try:
                await asyncio.wait_for(pump_task, timeout=2.0)
            except (TimeoutError, asyncio.CancelledError, Exception):
                if not pump_task.done():
                    pump_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await pump_task

    async def _stage_build(
        self,
        metadata: PublishMetadata,
        parsed: uuid.UUID,
        workspace: Path,
        log_name: str,
        active: ActivePublish,
    ) -> dict[str, Any]:
        """Validate the built dist and copy it into supervisor-owned staging."""
        try:
            await self._run_stage_thread(parsed, workspace)
        except _PublishStageError as exc:
            await self._cleanup_staging_async(parsed)
            return _failure(metadata.session_id, exc.code, exc.message, log_name)
        if active.cancel_requested:
            await self._cleanup_staging_async(parsed)
            return _failure(
                metadata.session_id,
                "cancelled",
                "Publish failed: the build was cancelled (see logs).",
                log_name,
            )
        return {
            "outcome": "succeeded",
            "session_id": metadata.session_id,
            "published_url": metadata.published_url,
            "published_at": metadata.published_at,
            "version": metadata.version,
            "log_file": log_name,
        }

    async def _run_stage_thread(
        self,
        parsed: uuid.UUID,
        workspace: Path,
    ) -> None:
        """Run the staging copy off the event loop, waiting safely on cancel."""
        task = asyncio.create_task(
            asyncio.to_thread(self._stage_build_sync, parsed, workspace),
        )
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await task
            raise

    def _stage_build_sync(
        self,
        parsed: uuid.UUID,
        workspace: Path,
    ) -> None:
        """Synchronously validate dist/index.html and copy dist to staging."""
        app_path = workspace / APP_DIRNAME
        dist_path = app_path / "dist"
        if not self._is_real_dir(app_path) or not self._is_real_dir(dist_path):
            raise _PublishStageError(
                "missing_dist",
                "Publish failed: the build did not produce app/dist/index.html "
                "(see logs).",
            )
        index_path = dist_path / "index.html"
        if not self._is_real_file(index_path):
            raise _PublishStageError(
                "missing_dist",
                "Publish failed: the build did not produce app/dist/index.html "
                "(see logs).",
            )
        staging_path = self._workspace_service.staging_path(parsed)
        self._cleanup_staging(parsed)
        budget = _CopyBudget(
            max_bytes=PUBLISH_DIST_MAX_BYTES,
            max_files=PUBLISH_DIST_MAX_FILES,
        )
        try:
            staging_path.mkdir(mode=0o700, parents=False, exist_ok=False)
            self._copy_tree(dist_path, staging_path, budget)
        except _PublishStageError:
            raise
        except OSError as exc:
            raise _PublishStageError(
                "worker_error",
                "Publish failed: the built site could not be staged (see logs).",
            ) from exc
        if not self._is_real_file(staging_path / "index.html"):
            raise _PublishStageError(
                "missing_dist",
                "Publish failed: the staged site is missing index.html (see logs).",
            )

    @staticmethod
    def _is_real_dir(path: Path) -> bool:
        """Return whether path is a real directory (not a symlink)."""
        try:
            info = path.lstat()
        except OSError:
            return False
        return stat.S_ISDIR(info.st_mode)

    @staticmethod
    def _is_real_file(path: Path) -> bool:
        """Return whether path is a regular file (not a symlink)."""
        try:
            info = path.lstat()
        except OSError:
            return False
        return stat.S_ISREG(info.st_mode)

    def _copy_tree(
        self,
        source: Path,
        destination: Path,
        budget: _CopyBudget,
    ) -> None:
        """Copy a dist tree rejecting symlinks, special files, and oversize."""
        with os.scandir(source) as entries:
            children = list(entries)
        for entry in children:
            src = Path(entry.path)
            dst = destination / entry.name
            if entry.is_symlink():
                raise _PublishStageError(
                    "validation_error",
                    "Publish failed: the build output contains symlinks (see logs).",
                )
            if entry.is_dir(follow_symlinks=False):
                dst.mkdir(mode=0o755, exist_ok=False)
                self._copy_tree(src, dst, budget)
            elif entry.is_file(follow_symlinks=False):
                budget.total_files += 1
                if budget.total_files > budget.max_files:
                    raise _PublishStageError(
                        "validation_error",
                        "Publish failed: the build output is too large (see logs).",
                    )
                self._copy_file(src, dst, budget)
            else:
                raise _PublishStageError(
                    "validation_error",
                    "Publish failed: the build output contains unsupported "
                    "files (see logs).",
                )

    @staticmethod
    def _copy_file(
        source: Path,
        destination: Path,
        budget: _CopyBudget,
    ) -> None:
        """Copy one regular file without following symlinks within the cap."""
        src_fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(src_fd)
            if not stat.S_ISREG(info.st_mode):
                raise _PublishStageError(
                    "validation_error",
                    "Publish failed: the build output contains unsupported "
                    "files (see logs).",
                )
            dst_fd = os.open(
                destination,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o644,
            )
            try:
                while True:
                    chunk = os.read(src_fd, READ_CHUNK_SIZE)
                    if not chunk:
                        break
                    budget.total_bytes += len(chunk)
                    if budget.total_bytes > budget.max_bytes:
                        raise _PublishStageError(
                            "validation_error",
                            "Publish failed: the build output is too large (see logs).",
                        )
                    _write_all(dst_fd, chunk)
                os.fchmod(dst_fd, 0o644)
            finally:
                os.close(dst_fd)
        finally:
            os.close(src_fd)

    def _cleanup_staging(self, parsed: uuid.UUID) -> None:
        """Remove a session's staging snapshot if present (safe cleanup)."""
        staging_root = self._workspace_service.staging_root()
        if staging_root.is_symlink():
            return
        staging_path = self._workspace_service.staging_path(parsed)
        try:
            if staging_path.is_symlink() or staging_path.is_file():
                staging_path.unlink(missing_ok=True)
            elif staging_path.is_dir():
                shutil.rmtree(staging_path, ignore_errors=True)
        except OSError:
            logger.warning("Could not clean publish staging for session %s", parsed)

    async def _cleanup_staging_async(self, parsed: uuid.UUID) -> None:
        """Remove staging off the worker event loop."""
        try:
            await asyncio.to_thread(self._cleanup_staging, parsed)
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                self._cleanup_staging(parsed)
            raise

    def _prepare_metadata_request(
        self,
        session_id: str,
        metadata: PublishMetadata,
    ) -> tuple[str, PublishMetadata, uuid.UUID, Path]:
        """Validate a finalize/restore request and resolve workspace paths."""
        try:
            canonical = validate_session_id(session_id)
        except ValueError as exc:
            raise WorkerPublishError(
                400,
                ErrorCode.INVALID_REQUEST.value,
                str(exc),
            ) from exc
        if metadata.session_id != canonical:
            raise WorkerPublishError(
                400,
                ErrorCode.INVALID_REQUEST.value,
                "session_id must match the metadata session_id.",
            )
        validated = _validate_metadata(metadata)
        parsed = uuid.UUID(canonical)
        workspace = self._workspace_service.workspace_path(parsed)
        if not workspace.is_dir() or workspace.is_symlink():
            raise WorkerPublishError(
                404,
                ErrorCode.WORKSPACE_NOT_FOUND.value,
                "Session workspace not found.",
            )
        return canonical, validated, parsed, workspace

    async def finalize(
        self, session_id: str, metadata: PublishMetadata
    ) -> dict[str, Any]:
        """Atomically write publish.json with snapshot backup for rollback."""
        canonical, validated, parsed, workspace = self._prepare_metadata_request(
            session_id,
            metadata,
        )
        async with self._metadata_lock:
            return await self._finalize_locked(
                canonical,
                validated,
                parsed,
                workspace,
            )

    async def _finalize_locked(
        self,
        canonical: str,
        validated: PublishMetadata,
        parsed: uuid.UUID,
        workspace: Path,
    ) -> dict[str, Any]:
        """Run one serialized metadata finalize operation."""
        try:
            context = await asyncio.to_thread(
                prepare_session_isolation,
                self._workspace_service,
                canonical,
            )
        except WorkspaceError:
            logger.error("Failed to prepare session isolation for publish finalize")
            return _failure(
                canonical,
                "metadata_error",
                "Publish failed: the publish metadata could not be saved.",
            )
        claimed = False
        try:
            await asyncio.to_thread(
                reclaim_workspace_for_supervisor,
                context,
                self._workspace_service,
            )
            claimed = context.is_root_uid_isolation
            await asyncio.to_thread(
                self._finalize_sync,
                parsed,
                workspace,
                validated,
            )
        except _PublishStageError as exc:
            return _failure(canonical, exc.code, exc.message)
        except (OSError, WorkspaceError):
            logger.error("Failed to finalize publish metadata")
            return _failure(
                canonical,
                "metadata_error",
                "Publish failed: the publish metadata could not be saved.",
            )
        finally:
            if claimed:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(
                        handoff_workspace_to_session,
                        context,
                        self._workspace_service,
                    )
        return {
            "outcome": "ok",
            "session_id": canonical,
            "published_url": validated.published_url,
            "published_at": validated.published_at,
            "version": validated.version,
        }

    async def restore(
        self, session_id: str, metadata: PublishMetadata
    ) -> dict[str, Any]:
        """Restore the previous publish.json snapshot after ambiguous finalize."""
        canonical, validated, parsed, workspace = self._prepare_metadata_request(
            session_id,
            metadata,
        )
        async with self._metadata_lock:
            return await self._restore_locked(
                canonical,
                validated,
                parsed,
                workspace,
            )

    async def _restore_locked(
        self,
        canonical: str,
        validated: PublishMetadata,
        parsed: uuid.UUID,
        workspace: Path,
    ) -> dict[str, Any]:
        """Run one serialized metadata restore operation."""
        try:
            context = await asyncio.to_thread(
                prepare_session_isolation,
                self._workspace_service,
                canonical,
            )
        except WorkspaceError:
            logger.error("Failed to prepare session isolation for publish restore")
            return _failure(
                canonical,
                "metadata_error",
                "Publish failed: the publish metadata could not be restored.",
            )
        claimed = False
        try:
            await asyncio.to_thread(
                reclaim_workspace_for_supervisor,
                context,
                self._workspace_service,
            )
            claimed = context.is_root_uid_isolation
            restored = await asyncio.to_thread(
                self._restore_sync,
                parsed,
                workspace,
                validated,
            )
        except _PublishStageError as exc:
            return _failure(canonical, exc.code, exc.message)
        except (OSError, WorkspaceError):
            logger.error("Failed to restore publish metadata")
            return _failure(
                canonical,
                "metadata_error",
                "Publish failed: the publish metadata could not be restored.",
            )
        finally:
            if claimed:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(
                        handoff_workspace_to_session,
                        context,
                        self._workspace_service,
                    )
        return {
            "outcome": "ok",
            "session_id": canonical,
            "restored": restored,
            "published_url": validated.published_url,
            "published_at": validated.published_at,
            "version": validated.version,
        }

    def _backup_root(self) -> Path:
        """Return the supervisor-only directory that stores metadata backups."""
        staging_root = self._workspace_service.staging_root()
        if staging_root.is_symlink():
            raise _PublishStageError(
                "metadata_error",
                "Publish failed: the publish metadata could not be saved.",
            )
        try:
            staging_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise _PublishStageError(
                "metadata_error",
                "Publish failed: the publish metadata could not be saved.",
            ) from exc
        if not staging_root.is_dir():
            raise _PublishStageError(
                "metadata_error",
                "Publish failed: the publish metadata could not be saved.",
            )
        backup_root = staging_root / PUBLISH_BACKUP_DIRNAME
        if backup_root.is_symlink():
            raise _PublishStageError(
                "metadata_error",
                "Publish failed: the publish metadata could not be saved.",
            )
        try:
            backup_root.mkdir(mode=0o700, exist_ok=True)
        except OSError as exc:
            raise _PublishStageError(
                "metadata_error",
                "Publish failed: the publish metadata could not be saved.",
            ) from exc
        if not backup_root.is_dir():
            raise _PublishStageError(
                "metadata_error",
                "Publish failed: the publish metadata could not be saved.",
            )
        return backup_root

    def _backup_path(self, parsed: uuid.UUID) -> Path:
        """Return the backup snapshot path for one session."""
        return self._backup_root() / f"{parsed}.json"

    def _finalize_sync(
        self,
        parsed: uuid.UUID,
        workspace: Path,
        metadata: PublishMetadata,
    ) -> None:
        """Snapshot previous publish.json, then atomically write the new one."""
        new_content = self._encode_metadata(metadata)
        backup_path = self._backup_path(parsed)
        existing = self._read_backup_file(backup_path)
        fields = _metadata_fields(metadata)
        if (
            isinstance(existing, dict)
            and existing.get("session_id") == metadata.session_id
            and existing.get("applied") == fields
        ):
            current = self._read_publish_bytes(workspace)
            if current == new_content:
                return
            # The backup already holds the previous snapshot for this exact
            # metadata; finish an interrupted/retried write idempotently.
            self._write_publish_bytes_atomic(workspace, new_content)
            return
        previous = self._read_publish_bytes(workspace)
        self._write_backup_file(backup_path, metadata, previous)
        self._write_publish_bytes_atomic(workspace, new_content)

    def _restore_sync(
        self,
        parsed: uuid.UUID,
        workspace: Path,
        metadata: PublishMetadata,
    ) -> bool:
        """Restore the previous publish.json snapshot when one matches."""
        backup_path = self._backup_path(parsed)
        backup = self._read_backup_file(backup_path)
        if backup is None:
            return False
        if backup.get("session_id") != metadata.session_id or backup.get(
            "applied"
        ) != _metadata_fields(metadata):
            raise _PublishStageError(
                "metadata_error",
                "Publish failed: the publish metadata snapshot does not match.",
            )
        previous_existed = backup.get("previous_existed")
        if previous_existed is True:
            encoded = backup.get("previous_b64")
            if not isinstance(encoded, str):
                raise _PublishStageError(
                    "metadata_error",
                    "Publish failed: the publish metadata snapshot is invalid.",
                )
            try:
                previous = base64.b64decode(encoded, validate=True)
            except (ValueError, TypeError) as exc:
                raise _PublishStageError(
                    "metadata_error",
                    "Publish failed: the publish metadata snapshot is invalid.",
                ) from exc
            self._write_publish_bytes_atomic(workspace, previous)
        elif previous_existed is False:
            publish_path = workspace / PUBLISH_METADATA_FILENAME
            with contextlib.suppress(FileNotFoundError):
                publish_path.unlink()
        else:
            raise _PublishStageError(
                "metadata_error",
                "Publish failed: the publish metadata snapshot is invalid.",
            )
        self._remove_backup_file(backup_path)
        return True

    def _write_backup_file(
        self,
        backup_path: Path,
        metadata: PublishMetadata,
        previous: bytes | None,
    ) -> None:
        """Atomically persist the previous publish.json snapshot."""
        payload = {
            "session_id": metadata.session_id,
            "applied": _metadata_fields(metadata),
            "previous_existed": previous is not None,
            "previous_b64": (
                base64.b64encode(previous).decode("ascii")
                if previous is not None
                else None
            ),
        }
        content = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        temp_path = backup_path.parent / f".{backup_path.name}.tmp-{uuid.uuid4().hex}"
        try:
            fd = os.open(
                temp_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
            )
            try:
                _write_all(fd, content)
                os.fsync(fd)
            finally:
                os.close(fd)
            temp_path.replace(backup_path)
        except OSError:
            with contextlib.suppress(OSError):
                temp_path.unlink(missing_ok=True)
            raise

    @staticmethod
    def _read_backup_file(backup_path: Path) -> dict[str, Any] | None:
        """Read a backup snapshot JSON object, or return None if absent."""
        try:
            fd = os.open(
                backup_path,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            )
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise _PublishStageError(
                "metadata_error",
                "Publish failed: the publish metadata snapshot is unreadable.",
            ) from exc
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_size > PUBLISH_JSON_MAX_BYTES * 2
            ):
                raise _PublishStageError(
                    "metadata_error",
                    "Publish failed: the publish metadata snapshot is invalid.",
                )
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, READ_CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > PUBLISH_JSON_MAX_BYTES * 2:
                    raise _PublishStageError(
                        "metadata_error",
                        "Publish failed: the publish metadata snapshot is invalid.",
                    )
                chunks.append(chunk)
            data: Any = json.loads(b"".join(chunks).decode("utf-8"))
            if not isinstance(data, dict):
                raise _PublishStageError(
                    "metadata_error",
                    "Publish failed: the publish metadata snapshot is invalid.",
                )
            return data
        except _PublishStageError:
            raise
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            raise _PublishStageError(
                "metadata_error",
                "Publish failed: the publish metadata snapshot is invalid.",
            ) from exc
        finally:
            os.close(fd)

    @staticmethod
    def _remove_backup_file(backup_path: Path) -> None:
        """Best-effort remove a consumed backup snapshot."""
        try:
            backup_path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove publish metadata backup snapshot")

    @staticmethod
    def _read_publish_bytes(workspace: Path) -> bytes | None:
        """Read the current publish.json bytes without following symlinks."""
        publish_path = workspace / PUBLISH_METADATA_FILENAME
        try:
            fd = os.open(
                publish_path,
                os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            )
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise _PublishStageError(
                "metadata_error",
                "Publish failed: the publish metadata is unreadable.",
            ) from exc
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > PUBLISH_JSON_MAX_BYTES:
                raise _PublishStageError(
                    "metadata_error",
                    "Publish failed: the publish metadata is invalid.",
                )
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(fd, READ_CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > PUBLISH_JSON_MAX_BYTES:
                    raise _PublishStageError(
                        "metadata_error",
                        "Publish failed: the publish metadata is invalid.",
                    )
                chunks.append(chunk)
            return b"".join(chunks)
        except _PublishStageError:
            raise
        except OSError as exc:
            raise _PublishStageError(
                "metadata_error",
                "Publish failed: the publish metadata is unreadable.",
            ) from exc
        finally:
            os.close(fd)

    @staticmethod
    def _encode_metadata(metadata: PublishMetadata) -> bytes:
        """Encode publish.json content for the supplied metadata."""
        return encode_publish_metadata(
            session_id=metadata.session_id,
            published_url=metadata.published_url,
            published_at=metadata.published_at,
            version=metadata.version,
        ).encode("utf-8")

    @staticmethod
    def _write_publish_bytes_atomic(workspace: Path, content: bytes) -> None:
        """Write publish.json via a temporary file and atomic replace."""
        temp_path = workspace / f".publish.json.tmp-{uuid.uuid4().hex}"
        try:
            fd = os.open(
                temp_path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o644,
            )
            try:
                _write_all(fd, content)
                os.fsync(fd)
            finally:
                os.close(fd)
            temp_path.replace(workspace / PUBLISH_METADATA_FILENAME)
        except OSError:
            with contextlib.suppress(OSError):
                temp_path.unlink(missing_ok=True)
            raise

    async def cancel(self, session_id: str) -> bool:
        """Request cancellation of an active publish build for a session."""
        try:
            canonical = validate_session_id(session_id)
        except ValueError as exc:
            raise WorkerPublishError(
                400,
                ErrorCode.INVALID_REQUEST.value,
                str(exc),
            ) from exc
        async with self._lock:
            active = self._active
            if active is None or active.session_id != canonical:
                return False
            active.cancel_requested = True
            process = active.process
        if process is not None:
            await self._terminate_process(process)
        return True

    async def shutdown(self) -> None:
        """Terminate any active build process group and wait for it to end."""
        async with self._lock:
            active = self._active
        if active is None:
            return
        active.cancel_requested = True
        process = active.process
        if process is not None:
            await self._terminate_process(process)
        try:
            await asyncio.wait_for(
                active.finished.wait(), timeout=SHUTDOWN_WAIT_SECONDS
            )
        except TimeoutError:
            logger.warning("Publish build did not finish before worker shutdown")
        async with self._lock:
            if self._active is active:
                self._active = None

    @staticmethod
    async def _wait_returncode(
        process: asyncio.subprocess.Process,
        timeout: float,
    ) -> bool:
        """Poll returncode up to timeout, independent of inherited pipes."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while process.returncode is None and loop.time() < deadline:
            await asyncio.sleep(0.02)
        return process.returncode is not None

    async def _terminate_process(
        self,
        process: asyncio.subprocess.Process,
    ) -> bool:
        """Stop the build process group with SIGTERM then SIGKILL escalation."""
        if process.returncode is not None:
            _signal_process_group(process, signal.SIGKILL)
            return True
        _signal_process_group(process, signal.SIGTERM)
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            process.terminate()
        if await self._wait_returncode(process, self._exit_grace_seconds):
            _signal_process_group(process, signal.SIGKILL)
            return True
        _signal_process_group(process, signal.SIGKILL)
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            process.kill()
        if await self._wait_returncode(process, self._kill_grace_seconds):
            _signal_process_group(process, signal.SIGKILL)
            return True
        return False
