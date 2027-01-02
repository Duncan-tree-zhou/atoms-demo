"""Worker supervisor: spawn isolated Harness children and stream turn results."""

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import sys
import threading
import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from atoms_backend.constants import (
    SESSION_TOKEN_LIMIT_MESSAGE,
    USER_TOKEN_LIMIT_MESSAGE,
)
from atoms_backend.errors import ErrorCode
from atoms_backend.services.activity_sanitize import (
    encode_json_escape_safe,
    has_unpaired_surrogate,
    sanitize_text_encoding,
    valid_step,
)
from atoms_backend.services.engine import ALLOWED_ENGINE_ERROR_CODES
from atoms_backend.services.model_errors import (
    MODEL_REQUEST_TOO_LARGE_MESSAGE,
    is_model_request_too_large,
    normalize_model_failure,
)
from atoms_backend.services.path_sanitizer import (
    AssistantPathSanitizer,
    StreamingAssistantPathSanitizer,
)
from atoms_backend.services.plan import PLANNING_GUARD_UNAVAILABLE_MESSAGE
from atoms_backend.services.session_limit import (
    SESSION_TOKEN_LIMIT_CODE,
    USER_TOKEN_LIMIT_CODE,
    is_session_token_limit_error,
    is_user_token_limit_error,
)
from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    WorkspaceError,
    WorkspaceService,
    parse_session_id,
)
from atoms_backend.settings import settings
from atoms_backend.worker.context_guard import (
    cleanup_session_harness_tmp,
    prepare_execution_turn_state,
)
from atoms_backend.worker.context_guard import (
    sweep_stale_harness_tmp as sweep_workspace_harness_tmp,
)
from atoms_backend.worker.context_guard_plugin import (
    cleanup_context_guard_patch,
    create_context_guard_patch,
)
from atoms_backend.worker.isolation import (
    build_harness_env,
    cleanup_planning_workspace_copy,
    gateway_base_url,
    prepare_planning_isolation,
    prepare_session_isolation,
    subprocess_privileges,
)
from atoms_backend.worker.plan_plugin import (
    cleanup_plan_patch,
    create_plan_patch,
)
from atoms_backend.worker.planning_guard import (
    cleanup_planning_guard_patch,
    create_planning_guard_patch,
)
from atoms_backend.worker.progress_plugin import (
    cleanup_progress_patch,
    create_progress_patch,
)

logger = logging.getLogger(__name__)

_CHILD_SOFT_RESET_PREFIX = (
    "Harness durable state soft reset: event=harness_state_soft_reset "
)
_CHILD_UNREADABLE_PREFIX = (
    "Harness durable state inspection incomplete: event=harness_state_unreadable "
)
_SAFE_ID_PATTERN = (
    r"(?:unknown|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)
_CHILD_SOFT_RESET_RE = re.compile(
    r"Harness durable state soft reset: event=harness_state_soft_reset "
    rf"session_id=({_SAFE_ID_PATTERN}) turn_id=({_SAFE_ID_PATTERN}) "
    r"durable_bytes=([0-9]+) threshold_bytes=([0-9]+) removed_files=([0-9]+)",
)
_CHILD_UNREADABLE_RE = re.compile(
    r"Harness durable state inspection incomplete: "
    r"event=harness_state_unreadable "
    rf"session_id=({_SAFE_ID_PATTERN}) turn_id=({_SAFE_ID_PATTERN}) "
    r"unreadable_dirs=([0-9]+) threshold_bytes=([0-9]+)",
)


def _expected_child_ids_match(
    session_id: str,
    turn_id: str,
    expected_session_id: str | None,
    expected_turn_id: str | None,
) -> bool:
    """Return whether allowlisted child ids match the active turn when known."""
    if expected_session_id is not None and (
        session_id.lower() != expected_session_id.lower()
    ):
        return False
    return not (
        expected_turn_id is not None and turn_id.lower() != expected_turn_id.lower()
    )


def _forward_child_stderr_line(
    line: str,
    *,
    expected_session_id: str | None = None,
    expected_turn_id: str | None = None,
) -> None:
    """Log only the child's known-safe structured durable-state events.

    Arbitrary child stderr is intentionally dropped by the supervisor so raw
    runtime diagnostics/prompts/secrets can never enter worker logs. The
    context-guard soft-reset and unreadable-dir warnings are the only
    allowlisted structured events forwarded for root-branch visibility; their
    ``session_id``/``turn_id`` fields must be strict UUID (or literal
    ``unknown``) forms and, when available, match the active session/turn
    exactly (no arbitrary tokens or control characters).
    """
    index = line.find(_CHILD_SOFT_RESET_PREFIX)
    if index >= 0:
        match = _CHILD_SOFT_RESET_RE.fullmatch(line[index:].strip())
        if match is None:
            return
        session_id, turn_id, durable_bytes, threshold_bytes, removed_files = (
            match.groups()
        )
        if not _expected_child_ids_match(
            session_id,
            turn_id,
            expected_session_id,
            expected_turn_id,
        ):
            return
        logger.warning(
            "Harness durable state soft reset: event=harness_state_soft_reset "
            "session_id=%s turn_id=%s durable_bytes=%s threshold_bytes=%s "
            "removed_files=%s",
            session_id,
            turn_id,
            durable_bytes,
            threshold_bytes,
            removed_files,
        )
        return
    unreadable_index = line.find(_CHILD_UNREADABLE_PREFIX)
    if unreadable_index < 0:
        return
    match = _CHILD_UNREADABLE_RE.fullmatch(line[unreadable_index:].strip())
    if match is None:
        return
    session_id, turn_id, unreadable_dirs, threshold_bytes = match.groups()
    if not _expected_child_ids_match(
        session_id,
        turn_id,
        expected_session_id,
        expected_turn_id,
    ):
        return
    logger.warning(
        "Harness durable state inspection incomplete: "
        "event=harness_state_unreadable session_id=%s turn_id=%s "
        "unreadable_dirs=%s threshold_bytes=%s",
        session_id,
        turn_id,
        unreadable_dirs,
        threshold_bytes,
    )


def _signal_process_group(
    process: asyncio.subprocess.Process,
    sig: signal.Signals,
) -> bool:
    """Signal the child's dedicated process group when permitted."""
    try:
        os.killpg(process.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        return False
    return True


_CHILD_BOOTSTRAP = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from atoms_backend.worker.harness_child import main; main()"
)


async def _planning_guard_unavailable_stream() -> AsyncIterator[dict[str, Any]]:
    """Yield the fail-closed planning guard result without touching the workspace."""
    yield {
        "type": "result",
        "outcome": "error",
        "code": "planning_guard_unavailable",
        "message": PLANNING_GUARD_UNAVAILABLE_MESSAGE,
    }


class WorkerTurnError(Exception):
    """An error raised before a worker turn stream starts."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(slots=True)
class ActiveWorkerTurn:
    """Runtime state for one spawned Harness child process."""

    session_id: str
    turn_id: str
    process: asyncio.subprocess.Process
    cancel_requested: bool = False
    retained: bool = False
    progress_patch_path: Path | None = None
    plan_patch_path: Path | None = None
    context_guard_patch_path: Path | None = None
    planning_guard_patch_path: Path | None = None
    planning_cleanup_path: Path | None = None
    turn_kind: str = "execution"
    stdin_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cleanup_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    stderr_task: asyncio.Task[None] | None = None
    cancel_task: asyncio.Task[None] | None = None


def default_child_command() -> list[str]:
    """Build the isolated Python child command that imports harness_child."""
    backend_root = Path(__file__).resolve().parents[2]
    return [sys.executable, "-I", "-c", _CHILD_BOOTSTRAP, str(backend_root)]


def _sanitize_worker_message(message: str | None) -> str:
    """Shorten and redact internal tokens from a worker error summary."""
    raw = sanitize_text_encoding(message or "")
    for secret in (settings.worker_token, settings.internal_token):
        if secret:
            raw = raw.replace(secret, "[redacted]")
    single_line = " ".join(raw.split())
    return single_line[:500]


class TurnSupervisor:
    """Spawn one isolated Harness child per turn and stream its NDJSON output."""

    def __init__(
        self,
        workspace_service: WorkspaceService,
        *,
        child_command: list[str] | None = None,
        max_concurrent_turns: int | None = None,
        turn_timeout_seconds: float | None = None,
        exit_grace_seconds: float = 3.0,
        kill_grace_seconds: float = 2.0,
        cancel_grace_seconds: float = 5.0,
    ) -> None:
        self._workspace_service = workspace_service
        self._child_command = child_command or default_child_command()
        self._max_concurrent_turns = max_concurrent_turns
        self._turn_timeout_seconds = turn_timeout_seconds
        self._exit_grace_seconds = exit_grace_seconds
        self._kill_grace_seconds = kill_grace_seconds
        self._cancel_grace_seconds = cancel_grace_seconds
        self._lock = asyncio.Lock()
        self._active: dict[str, ActiveWorkerTurn] = {}
        self._session_active: dict[str, str] = {}
        self._background_tasks: set[asyncio.Task[None]] = set()

    def _max_turns(self) -> int:
        """Return the configured worker-side concurrency cap."""
        if self._max_concurrent_turns is not None:
            return max(1, self._max_concurrent_turns)
        return max(1, settings.max_concurrent_turns)

    def _timeout(self) -> float:
        """Return the configured per-turn timeout."""
        if self._turn_timeout_seconds is not None:
            return self._turn_timeout_seconds
        return settings.turn_timeout_seconds

    async def start_turn(  # noqa: C901
        self,
        session_id: str,
        turn_id: str,
        prompt: str,
        *,
        turn_kind: str = "execution",
    ) -> AsyncIterator[dict[str, Any]]:
        """Validate, isolate, spawn, and return a streaming turn iterator."""
        try:
            parsed_session = parse_session_id(session_id)
            parsed_turn = parse_session_id(turn_id)
        except InvalidSessionIdError as exc:
            raise WorkerTurnError(
                400,
                ErrorCode.INVALID_REQUEST.value,
                "session_id and turn_id must be valid UUIDs.",
            ) from exc
        canonical_session = str(parsed_session)
        canonical_turn = str(parsed_turn)
        if not prompt.strip():
            raise WorkerTurnError(
                400,
                ErrorCode.INVALID_REQUEST.value,
                "prompt must not be empty.",
            )
        if turn_kind not in {"planning", "execution"}:
            raise WorkerTurnError(
                400,
                ErrorCode.INVALID_REQUEST.value,
                "turn_kind must be planning or execution.",
            )

        workspace = self._workspace_service.workspace_path(parsed_session)
        if not workspace.is_dir() or workspace.is_symlink():
            raise WorkerTurnError(
                404,
                ErrorCode.WORKSPACE_NOT_FOUND.value,
                "Session workspace not found.",
            )

        async with self._lock:
            if canonical_session in self._session_active:
                raise WorkerTurnError(
                    409,
                    ErrorCode.TURN_IN_PROGRESS.value,
                    "A turn is already running for this session.",
                )
            if len(self._active) >= self._max_turns():
                raise WorkerTurnError(
                    409,
                    ErrorCode.WORKER_BUSY.value,
                    "The worker concurrency limit is reached.",
                )
            guard_patch_path: Path | None = None
            if turn_kind == "planning":
                guard_patch_path, _guard_reason = create_planning_guard_patch(
                    workspace_path=workspace,
                )
                if guard_patch_path is None:
                    return _planning_guard_unavailable_stream()
            try:
                active = await self._spawn_turn(
                    parsed_session,
                    canonical_session,
                    canonical_turn,
                    prompt.strip(),
                    turn_kind=turn_kind,
                    planning_guard_patch_path=guard_patch_path,
                )
            except BaseException:
                if guard_patch_path is not None:
                    cleanup_planning_guard_patch(guard_patch_path)
                raise
            self._active[canonical_turn] = active
            self._session_active[canonical_session] = canonical_turn
        return self._stream_turn(active)

    @staticmethod
    async def _cleanup_cancelled_preparation(path: Path) -> None:
        """Remove one materialized planning temp path even during teardown."""
        loop = asyncio.get_running_loop()
        cleanup_future = loop.run_in_executor(
            None,
            cleanup_planning_workspace_copy,
            path,
        )
        while True:
            try:
                await asyncio.shield(cleanup_future)
                return
            except asyncio.CancelledError:
                if cleanup_future.cancelled():
                    return
                continue
            except BaseException:
                return

    async def _prepare_planning_isolation_safely(  # noqa: C901
        self,
        session_id: str,
    ) -> Any:
        """Prepare planning isolation in an executor future and clean on cancel."""
        loop = asyncio.get_running_loop()
        cancelled = threading.Event()
        state_lock = threading.Lock()
        materialized: dict[str, Any] = {"context": None}

        def prepare_worker() -> Any:
            context = prepare_planning_isolation(
                self._workspace_service,
                session_id,
            )
            cleanup_path = context.planning_cleanup_path
            with state_lock:
                if cancelled.is_set():
                    result_context = None
                else:
                    materialized["context"] = context
                    result_context = context
            if result_context is None and cleanup_path is not None:
                cleanup_planning_workspace_copy(cleanup_path)
            return result_context

        future = loop.run_in_executor(None, prepare_worker)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            with state_lock:
                cancelled.set()
                owned_context = materialized["context"]
                materialized["context"] = None
            if owned_context is not None:
                cleanup_path = owned_context.planning_cleanup_path
                if cleanup_path is not None:
                    await self._cleanup_cancelled_preparation(cleanup_path)
            result_context: Any = None
            while True:
                try:
                    result_context = await asyncio.shield(future)
                    break
                except asyncio.CancelledError:
                    if future.cancelled():
                        break
                    continue
                except BaseException:
                    break
            if result_context is not None:
                cleanup_path = result_context.planning_cleanup_path
                if cleanup_path is not None:
                    await self._cleanup_cancelled_preparation(cleanup_path)
            raise

    @staticmethod
    async def _cleanup_spawn_artifacts(
        progress_patch_path: Path | None,
        plan_patch_path: Path | None,
        planning_guard_patch_path: Path | None,
        planning_cleanup_path: Path | None,
        context_guard_patch_path: Path | None = None,
    ) -> None:
        """Remove temporary patches and planning temp paths after a failed spawn."""
        cleanup_progress_patch(progress_patch_path)
        cleanup_plan_patch(plan_patch_path)
        cleanup_context_guard_patch(context_guard_patch_path)
        cleanup_planning_guard_patch(planning_guard_patch_path)
        if planning_cleanup_path is not None:
            await asyncio.to_thread(
                cleanup_planning_workspace_copy,
                planning_cleanup_path,
            )

    async def _spawn_turn(  # noqa: C901, PLR0912, PLR0915
        self,
        parsed_session: uuid.UUID,
        session_id: str,
        turn_id: str,
        prompt: str,
        *,
        turn_kind: str = "execution",
        planning_guard_patch_path: Path | None = None,
    ) -> ActiveWorkerTurn:
        """Prepare confinement and spawn the Harness child process."""
        planning_cleanup_path: Path | None = None
        try:
            if turn_kind == "planning":
                context = await self._prepare_planning_isolation_safely(
                    session_id,
                )
                planning_cleanup_path = context.planning_cleanup_path
            else:
                context = await asyncio.to_thread(
                    prepare_session_isolation,
                    self._workspace_service,
                    session_id,
                    ensure_app_writable=True,
                )
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(
                        prepare_execution_turn_state,
                        context.workspace_path,
                        session_id=session_id,
                        turn_id=turn_id,
                    )
        except WorkspaceError as exc:
            raise WorkerTurnError(
                500,
                ErrorCode.INTERNAL_ERROR.value,
                "Could not prepare session isolation.",
            ) from exc
        session_gateway_base_url = gateway_base_url(session_id)
        env = build_harness_env(
            context.dsh_home,
            session_gateway_base_url,
            settings.worker_token,
        )
        privileges = subprocess_privileges(context)
        progress_patch_path, _reason = create_progress_patch(
            workspace_path=context.workspace_path,
        )
        plan_patch_path, _plan_reason = create_plan_patch(
            workspace_path=context.workspace_path,
        )
        context_guard_patch_path, _context_reason = create_context_guard_patch(
            workspace_path=context.workspace_path,
        )
        guard_patch_path = planning_guard_patch_path
        # Always spawn from the workspaces root: the capability-restricted root
        # supervisor must chdir here before dropping to the session uid, then
        # the child chdirs into its (possibly session-uid-owned 0700) workspace
        # after privilege drop.
        spawn_cwd = self._workspace_service.workspaces_root()
        spawn_kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "cwd": str(spawn_cwd),
            "env": env,
            "limit": 8 * 1024 * 1024,
            # Own process group so cancel/timeout can kill the child and any
            # Harness/tool descendants together (CAP_KILL is granted per PO).
            "start_new_session": True,
        }
        if privileges.user is not None:
            spawn_kwargs["user"] = privileges.user
            spawn_kwargs["group"] = privileges.group
            spawn_kwargs["extra_groups"] = list(privileges.extra_groups or ())
        spawn_task = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *self._child_command,
                **spawn_kwargs,
            ),
        )
        process: asyncio.subprocess.Process | None = None
        try:
            process = await asyncio.shield(spawn_task)
        except asyncio.CancelledError:
            spawn_task.cancel()
            with contextlib.suppress(BaseException):
                process = await spawn_task
            if process is not None:
                _signal_process_group(process, signal.SIGKILL)
                with contextlib.suppress(Exception):
                    process.kill()
                await self._wait_returncode(process, self._kill_grace_seconds)
                with contextlib.suppress(Exception):
                    if process.stdin is not None:
                        process.stdin.close()
            await self._cleanup_spawn_artifacts(
                progress_patch_path,
                plan_patch_path,
                guard_patch_path,
                planning_cleanup_path,
                context_guard_patch_path,
            )
            raise
        except BaseException as exc:
            await self._cleanup_spawn_artifacts(
                progress_patch_path,
                plan_patch_path,
                guard_patch_path,
                planning_cleanup_path,
                context_guard_patch_path,
            )
            if isinstance(exc, OSError):
                raise WorkerTurnError(
                    500,
                    ErrorCode.INTERNAL_ERROR.value,
                    "Could not start the worker Harness process.",
                ) from exc
            raise
        if process is None:
            raise WorkerTurnError(
                500,
                ErrorCode.INTERNAL_ERROR.value,
                "Could not start the worker Harness process.",
            )

        active = ActiveWorkerTurn(
            session_id=session_id,
            turn_id=turn_id,
            process=process,
            progress_patch_path=progress_patch_path,
            plan_patch_path=plan_patch_path,
            context_guard_patch_path=context_guard_patch_path,
            planning_guard_patch_path=guard_patch_path,
            planning_cleanup_path=planning_cleanup_path,
            turn_kind=turn_kind,
        )
        active.stderr_task = asyncio.create_task(
            self._drain_stderr(
                process,
                expected_session_id=active.session_id,
                expected_turn_id=active.turn_id,
            ),
        )
        start_message: dict[str, object] = {
            "type": "start",
            "session_id": str(parsed_session),
            "turn_id": turn_id,
            "prompt": prompt,
            "turn_kind": turn_kind,
            "model": settings.deepseek_model,
            "workspace_path": str(context.workspace_path),
            "gateway_base_url": session_gateway_base_url,
            "gateway_token": settings.worker_token,
            "harness_durable_state_max_bytes": settings.harness_durable_state_max_bytes,
            "harness_tmp_max_bytes": settings.harness_tmp_max_bytes,
        }
        if progress_patch_path is not None:
            start_message["progress_patch_path"] = str(progress_patch_path)
        if plan_patch_path is not None:
            start_message["plan_patch_path"] = str(plan_patch_path)
        if context_guard_patch_path is not None:
            start_message["context_guard_patch_path"] = str(context_guard_patch_path)
        if guard_patch_path is not None:
            start_message["planning_guard_patch_path"] = str(guard_patch_path)
        if turn_kind == "planning":
            start_message["guard_nonce"] = uuid.uuid4().hex
            start_message["planning_home_path"] = str(context.dsh_home)
        try:
            await self._write_stdin(active, start_message)
        except BaseException as exc:
            exited = await self._terminate_process(active)
            if not exited:
                self._retain_alive_child(active)
            else:
                await self._cleanup_active_artifacts(active)
            if isinstance(exc, OSError):
                raise WorkerTurnError(
                    500,
                    ErrorCode.INTERNAL_ERROR.value,
                    "Could not start the worker Harness process.",
                ) from exc
            raise
        return active

    @staticmethod
    async def _drain_stderr(
        process: asyncio.subprocess.Process,
        *,
        expected_session_id: str | None = None,
        expected_turn_id: str | None = None,
    ) -> None:
        """Drain child stderr and forward only safe expected-id soft-reset events."""
        if process.stderr is None:
            return
        try:
            while True:
                raw_line = await process.stderr.readline()
                if not raw_line:
                    break
                if isinstance(raw_line, bytes):
                    text = raw_line.decode("utf-8", errors="replace")
                else:
                    text = str(raw_line)
                _forward_child_stderr_line(
                    text,
                    expected_session_id=expected_session_id,
                    expected_turn_id=expected_turn_id,
                )
        except (asyncio.CancelledError, ValueError):
            pass

    @staticmethod
    async def _write_stdin(
        active: ActiveWorkerTurn,
        message: Mapping[str, object],
    ) -> None:
        """Write one JSON control line to the child stdin."""
        stdin = active.process.stdin
        if stdin is None or stdin.is_closing():
            raise OSError("Child stdin is closed")
        payload = (encode_json_escape_safe(message) + "\n").encode()
        async with active.stdin_lock:
            stdin.write(payload)
            await stdin.drain()

    async def _watch_child_exit(self, active: ActiveWorkerTurn) -> None:
        """Kill residual group members and release tracking once leader exits.

        ``Process.wait()`` only completes after all inherited pipe handles
        close, which a descendant can hold open; polling ``returncode``
        detects leader exit independently of pipe lifetime.
        """
        while active.process.returncode is None:
            await asyncio.sleep(0.02)
        _signal_process_group(active.process, signal.SIGKILL)
        await self._unregister_active(active)

    async def _stream_turn(
        self,
        active: ActiveWorkerTurn,
    ) -> AsyncIterator[dict[str, Any]]:
        """Read child output and emit normalized protocol frames."""
        terminal_emitted = False
        exit_watcher = asyncio.create_task(self._watch_child_exit(active))
        self._background_tasks.add(exit_watcher)
        exit_watcher.add_done_callback(self._background_tasks.discard)
        try:
            async with asyncio.timeout(self._timeout()):
                async for frame in self._iter_child_frames(active):
                    if frame.get("type") == "result":
                        terminal_emitted = True
                    yield frame
            if terminal_emitted:
                return
            if active.cancel_requested:
                terminal_emitted = True
                yield {"type": "result", "outcome": "cancelled"}
            else:
                await self._wait_process(active.process)
                terminal_emitted = True
                yield self._error_frame(
                    "internal_error",
                    "The Harness process ended without a result.",
                )
        except TimeoutError:
            active.cancel_requested = True
            await self._terminate_process(active)
            terminal_emitted = True
            yield self._error_frame("timeout", "The generation timed out.")
        except asyncio.CancelledError:
            active.cancel_requested = True
            await self._terminate_process(active)
            raise
        finally:
            await self._cleanup(active, terminal_emitted)

    def _assistant_path_sanitizer(
        self,
        active: ActiveWorkerTurn,
    ) -> AssistantPathSanitizer:
        """Build defense-in-depth assistant path rules for an active turn."""
        workspace_path: Path | None = None
        with contextlib.suppress(Exception):
            workspace_path = self._workspace_service.workspace_path(
                uuid.UUID(active.session_id),
            )
        return AssistantPathSanitizer.for_workspace(
            workspace_path=workspace_path,
            session_id=active.session_id,
            data_dir=self._workspace_service.data_dir,
        )

    async def _iter_child_frames(  # noqa: C901, PLR0912
        self,
        active: ActiveWorkerTurn,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield delta, activity, and the normalized result from child stdout."""
        stdout = active.process.stdout
        if stdout is None:
            yield self._error_frame(
                "internal_error",
                "The Harness process has no output.",
            )
            return
        assistant_sanitizer = self._assistant_path_sanitizer(active)
        assistant_stream = StreamingAssistantPathSanitizer(assistant_sanitizer)
        while True:
            raw_line = await stdout.readline()
            if not raw_line:
                flushed = assistant_stream.flush()
                if flushed:
                    yield {"type": "delta", "text": flushed}
                return
            data = self._decode_child_line(raw_line)
            if data is None:
                continue
            frame_type = data.get("type")
            if frame_type == "delta":
                text = data.get("text")
                if isinstance(text, str) and text:
                    emitted = assistant_stream.feed(sanitize_text_encoding(text))
                    if emitted:
                        yield {"type": "delta", "text": emitted}
            elif frame_type in {
                "thinking_delta",
                "thinking_end",
                "tool_call",
                "tool_result",
            }:
                activity = self._normalize_activity(frame_type, data)
                if activity is not None:
                    yield activity
            elif frame_type == "progress":
                progress = self._normalize_progress(data)
                if progress is not None:
                    yield progress
            elif frame_type == "plan":
                plan = self._normalize_plan(data)
                if plan is not None:
                    yield plan
            elif frame_type == "result":
                flushed = assistant_stream.flush()
                if flushed:
                    yield {"type": "delta", "text": flushed}
                yield self._normalize_result(
                    data,
                    active,
                    assistant_sanitizer=assistant_sanitizer,
                )
                return

    @staticmethod
    def _normalize_activity(
        frame_type: str,
        data: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Validate and relay one child activity line, skipping malformed lines."""
        step = valid_step(data.get("step"))
        if step is None:
            return None
        frame: dict[str, Any] | None = None
        if frame_type == "thinking_delta":
            text = data.get("text")
            if isinstance(text, str) and text:
                frame = {
                    "type": "thinking_delta",
                    "step": step,
                    "text": sanitize_text_encoding(text),
                }
        elif frame_type == "thinking_end":
            frame = {"type": "thinking_end", "step": step}
        elif frame_type == "tool_call":
            call_id = data.get("call_id")
            name = data.get("name")
            arguments = data.get("arguments")
            if (
                isinstance(call_id, str)
                and call_id
                and isinstance(name, str)
                and name
                and isinstance(arguments, str)
            ):
                frame = {
                    "type": "tool_call",
                    "step": step,
                    "call_id": sanitize_text_encoding(call_id),
                    "name": sanitize_text_encoding(name),
                    "arguments": sanitize_text_encoding(arguments),
                }
        elif frame_type == "tool_result":
            call_id = data.get("call_id")
            name = data.get("name")
            is_error = data.get("is_error")
            summary = data.get("summary")
            if (
                isinstance(call_id, str)
                and call_id
                and isinstance(name, str)
                and name
                and isinstance(is_error, bool)
                and isinstance(summary, str)
            ):
                frame = {
                    "type": "tool_result",
                    "step": step,
                    "call_id": sanitize_text_encoding(call_id),
                    "name": sanitize_text_encoding(name),
                    "is_error": is_error,
                    "summary": sanitize_text_encoding(summary),
                }
        return frame

    @staticmethod
    def _normalize_progress(  # noqa: PLR0911
        data: dict[str, Any],
    ) -> dict[str, Any] | None:
        """Validate and relay one child progress line, skipping malformed lines."""
        stage = data.get("stage")
        title = data.get("title")
        detail = data.get("detail")
        raw_plan = data.get("plan")
        if (
            not isinstance(stage, str)
            or not isinstance(title, str)
            or (detail is not None and not isinstance(detail, str))
        ):
            return None
        if (
            has_unpaired_surrogate(stage)
            or has_unpaired_surrogate(title)
            or (isinstance(detail, str) and has_unpaired_surrogate(detail))
        ):
            return None
        plan: list[dict[str, str]] = []
        if raw_plan is not None:
            if not isinstance(raw_plan, list):
                return None
            for entry in raw_plan:
                if not isinstance(entry, dict):
                    return None
                item_id = entry.get("id")
                label = entry.get("label")
                status = entry.get("status")
                if (
                    not isinstance(item_id, str)
                    or not isinstance(label, str)
                    or not isinstance(status, str)
                ):
                    return None
                if (
                    has_unpaired_surrogate(item_id)
                    or has_unpaired_surrogate(label)
                    or has_unpaired_surrogate(status)
                ):
                    return None
                plan.append({"id": item_id, "label": label, "status": status})
        return {
            "type": "progress",
            "stage": stage,
            "title": title,
            "detail": detail,
            "plan": plan,
        }

    @staticmethod
    def _normalize_plan(data: dict[str, Any]) -> dict[str, Any] | None:
        """Validate and relay one child plan line, skipping malformed lines."""
        title = data.get("title")
        summary = data.get("summary")
        raw_steps = data.get("steps")
        if (
            not isinstance(title, str)
            or not isinstance(summary, str)
            or not isinstance(raw_steps, list)
        ):
            return None
        if has_unpaired_surrogate(title) or has_unpaired_surrogate(summary):
            return None
        steps: list[dict[str, object]] = []
        for entry in raw_steps:
            if not isinstance(entry, dict):
                return None
            step_id = entry.get("id")
            step_title = entry.get("title")
            detail = entry.get("detail")
            if (
                not isinstance(step_id, str)
                or not isinstance(step_title, str)
                or (detail is not None and not isinstance(detail, str))
            ):
                return None
            if (
                has_unpaired_surrogate(step_id)
                or has_unpaired_surrogate(step_title)
                or (isinstance(detail, str) and has_unpaired_surrogate(detail))
            ):
                return None
            steps.append(
                {
                    "id": sanitize_text_encoding(step_id),
                    "title": sanitize_text_encoding(step_title),
                    "detail": (
                        sanitize_text_encoding(detail)
                        if isinstance(detail, str)
                        else None
                    ),
                },
            )
        return {
            "type": "plan",
            "title": sanitize_text_encoding(title),
            "summary": sanitize_text_encoding(summary),
            "steps": steps,
        }

    @staticmethod
    def _decode_child_line(raw_line: bytes) -> dict[str, Any] | None:
        """Decode one child stdout line as a JSON object if valid."""
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            return None
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None

    def _normalize_result(
        self,
        data: dict[str, Any],
        active: ActiveWorkerTurn,
        *,
        assistant_sanitizer: AssistantPathSanitizer | None = None,
    ) -> dict[str, Any]:
        """Normalize a child result line into the worker result protocol."""
        outcome = data.get("outcome")
        if active.cancel_requested and outcome != "completed":
            return {"type": "result", "outcome": "cancelled"}
        if outcome == "completed":
            final_text = data.get("final_text")
            normalized = (
                sanitize_text_encoding(final_text)
                if isinstance(final_text, str)
                else ""
            )
            if assistant_sanitizer is not None:
                normalized = assistant_sanitizer.sanitize(normalized)
            return {
                "type": "result",
                "outcome": "completed",
                "final_text": normalized,
            }
        if outcome == "cancelled":
            return {"type": "result", "outcome": "cancelled"}
        if outcome == "error":
            raw_code = data.get("code")
            code = (
                raw_code
                if isinstance(raw_code, str) and raw_code in ALLOWED_ENGINE_ERROR_CODES
                else "internal_error"
            )
            raw_message = data.get("message")
            message = _sanitize_worker_message(
                raw_message if isinstance(raw_message, str) else None,
            )
            message = message or "The agent turn failed."
            if is_session_token_limit_error(code=code, message=message):
                code = SESSION_TOKEN_LIMIT_CODE
                message = SESSION_TOKEN_LIMIT_MESSAGE
            elif is_user_token_limit_error(code=code, message=message):
                code = USER_TOKEN_LIMIT_CODE
                message = USER_TOKEN_LIMIT_MESSAGE
            elif is_model_request_too_large(code=code, message=message):
                # Defense in depth: a child result with raw gateway 413 text
                # is still mapped to the friendly user-facing error (#93).
                logger.warning(
                    "Mapped oversized model request error: "
                    "event=model_error_mapped status=413 session_id=%s "
                    "turn_id=%s error_code=model_error original_code=%s",
                    active.session_id,
                    active.turn_id,
                    code,
                )
                mapped_code, mapped_message = normalize_model_failure(
                    code,
                    message,
                )
                code = mapped_code or code
                message = mapped_message or MODEL_REQUEST_TOO_LARGE_MESSAGE
            return {
                "type": "result",
                "outcome": "error",
                "code": code,
                "message": message,
            }
        return self._error_frame(
            "internal_error", "The Harness process returned an invalid result."
        )

    @staticmethod
    def _error_frame(code: str, message: str) -> dict[str, Any]:
        """Build a worker error result frame."""
        return {
            "type": "result",
            "outcome": "error",
            "code": code,
            "message": message,
        }

    async def cancel(self, turn_id: str) -> bool:
        """Request cooperative cancellation with a timed group-kill escalation."""
        async with self._lock:
            active = self._active.get(turn_id)
            if active is None:
                return False
            active.cancel_requested = True
            if active.cancel_task is None or active.cancel_task.done():
                task = asyncio.create_task(self._escalate_cancel(active))
                active.cancel_task = task
                self._background_tasks.add(task)
                task.add_done_callback(self._background_tasks.discard)
        try:
            await self._write_stdin(active, {"type": "cancel"})
        except OSError:
            if active.process.stdin is not None:
                with contextlib.suppress(Exception):
                    active.process.stdin.close()
        return True

    async def _escalate_cancel(self, active: ActiveWorkerTurn) -> None:
        """Kill the child process group if cooperative cancel exceeds grace."""
        try:
            await asyncio.sleep(self._cancel_grace_seconds)
        except asyncio.CancelledError:
            return
        if active.process.returncode is not None:
            return
        logger.warning(
            "Harness child pid %s ignored cooperative cancel for %.1fs; "
            "terminating process group",
            active.process.pid,
            self._cancel_grace_seconds,
        )
        exited = await self._terminate_process(active)
        if not exited:
            self._retain_alive_child(active)

    async def shutdown(self) -> None:
        """Terminate all active child process groups and wait/reap cleanly."""
        async with self._lock:
            active_turns = list(self._active.values())
            for turn in active_turns:
                turn.cancel_requested = True
                if turn.cancel_task is not None and not turn.cancel_task.done():
                    turn.cancel_task.cancel()
        if active_turns:
            await asyncio.gather(
                *(self._terminate_process(turn) for turn in active_turns),
                return_exceptions=True,
            )
        for turn in active_turns:
            exited = turn.process.returncode is not None
            if exited:
                _signal_process_group(turn.process, signal.SIGKILL)
                await self._unregister_active(turn)
            else:
                self._retain_alive_child(turn)
            if turn.process.stdin is not None and not turn.process.stdin.is_closing():
                with contextlib.suppress(Exception):
                    turn.process.stdin.close()
            if turn.stderr_task is not None:
                turn.stderr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await turn.stderr_task
        if not self._active:
            await self.sweep_stale_harness_tmp()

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

    async def _wait_process(self, process: asyncio.subprocess.Process) -> bool:
        """Wait briefly for the child process to exit; return whether it exited."""
        return await self._wait_returncode(process, self._exit_grace_seconds)

    async def _terminate_process(self, active: ActiveWorkerTurn) -> bool:
        """Stop the child's process group; return whether it actually exited."""
        process = active.process
        if process.stdin is not None and not process.stdin.is_closing():
            with contextlib.suppress(Exception):
                process.stdin.close()
        if process.returncode is not None:
            _signal_process_group(process, signal.SIGKILL)
            return True
        _signal_process_group(process, signal.SIGTERM)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            process.terminate()
        if await self._wait_returncode(process, self._exit_grace_seconds):
            _signal_process_group(process, signal.SIGKILL)
            return True
        _signal_process_group(process, signal.SIGKILL)
        with contextlib.suppress(ProcessLookupError, PermissionError):
            process.kill()
        if await self._wait_returncode(process, self._kill_grace_seconds):
            _signal_process_group(process, signal.SIGKILL)
            return True
        return False

    async def _cleanup_active_artifacts(self, active: ActiveWorkerTurn) -> None:
        """Cleanup one active turn's patch/temp artifacts, serialized per turn."""
        async with active.cleanup_lock:
            cleanup_progress_patch(active.progress_patch_path)
            active.progress_patch_path = None
            cleanup_plan_patch(active.plan_patch_path)
            active.plan_patch_path = None
            cleanup_context_guard_patch(active.context_guard_patch_path)
            active.context_guard_patch_path = None
            cleanup_planning_guard_patch(active.planning_guard_patch_path)
            active.planning_guard_patch_path = None
            planning_cleanup_path = active.planning_cleanup_path
            active.planning_cleanup_path = None
            if planning_cleanup_path is not None:
                await asyncio.to_thread(
                    cleanup_planning_workspace_copy,
                    planning_cleanup_path,
                )
            if active.turn_kind != "planning":
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(
                        cleanup_session_harness_tmp,
                        self._workspace_service,
                        active.session_id,
                    )

    async def _unregister_active(self, active: ActiveWorkerTurn) -> None:
        """Remove active/session tracking for a finished child."""
        async with self._lock:
            self._active.pop(active.turn_id, None)
            if self._session_active.get(active.session_id) == active.turn_id:
                self._session_active.pop(active.session_id, None)
        await self._cleanup_active_artifacts(active)

    async def _reap_retained_turn(self, active: ActiveWorkerTurn) -> None:
        """Wait for a retained child to exit, then release its tracking."""
        while active.process.returncode is None:
            await asyncio.sleep(0.02)
        _signal_process_group(active.process, signal.SIGKILL)
        await self._unregister_active(active)
        logger.warning(
            "Retained Harness child pid %s exited",
            active.process.pid,
        )

    def _retain_alive_child(self, active: ActiveWorkerTurn) -> None:
        """Keep tracking an alive child until a reaper observes its exit."""
        if active.retained:
            return
        active.retained = True
        logger.error(
            "Harness child pid %s did not exit after cancel/cleanup; "
            "retaining active tracking so another turn cannot overlap",
            active.process.pid,
        )
        task = asyncio.create_task(self._reap_retained_turn(active))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _complete_cancelled_cleanup(self, active: ActiveWorkerTurn) -> None:
        """Detached cancellation cleanup: terminate or retain, then release."""
        for _ in range(3):
            if active.process.returncode is not None:
                break
            try:
                await self._terminate_process(active)
                break
            except asyncio.CancelledError:
                continue
        if active.process.returncode is not None:
            _signal_process_group(active.process, signal.SIGKILL)
            await self._unregister_active(active)
        else:
            self._retain_alive_child(active)

    async def _cleanup(
        self,
        active: ActiveWorkerTurn,
        terminal_emitted: bool,
    ) -> None:
        """Remove active state and reap the child process group."""
        cancelled = False
        try:
            if not terminal_emitted:
                active.cancel_requested = True
                await self._terminate_process(active)
            elif not await self._wait_process(active.process):
                await self._terminate_process(active)
        except asyncio.CancelledError:
            cancelled = True
            # A disconnecting HTTP client may cancel the response generator
            # after the terminal result was already produced. Starlette/anyio
            # cancellation is level-triggered, so finish termination/reaping in
            # a detached task and keep tracking until the exit is observed.
            task = asyncio.create_task(self._complete_cancelled_cleanup(active))
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
        finally:
            if (
                active.cancel_task is not None
                and not active.cancel_task.done()
                and active.cancel_task is not asyncio.current_task()
            ):
                active.cancel_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await active.cancel_task
            if (
                active.process.stdin is not None
                and not active.process.stdin.is_closing()
            ):
                with contextlib.suppress(Exception):
                    active.process.stdin.close()
            if active.stderr_task is not None:
                active.stderr_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await active.stderr_task
            if not cancelled:
                exited = active.process.returncode is not None
                if exited:
                    # Clean any lingering Harness/tool descendants in the
                    # child's dedicated process group before releasing.
                    _signal_process_group(active.process, signal.SIGKILL)
                    await self._unregister_active(active)
                else:
                    self._retain_alive_child(active)
        if cancelled:
            raise asyncio.CancelledError

    async def sweep_stale_harness_tmp(self) -> int:
        """Remove stale .dsh-home/tmp spill artifacts for retained workspaces."""
        try:
            async with self._lock:
                active_session_ids = frozenset(self._session_active)
            return await asyncio.to_thread(
                sweep_workspace_harness_tmp,
                self._workspace_service,
                exclude_session_ids=active_session_ids,
            )
        except Exception:
            logger.warning(
                "Harness tmp sweep skipped: event=harness_tmp_sweep_failed",
            )
            return 0

    def active_count(self) -> int:
        """Return the number of active worker turns."""
        return len(self._active)

    def is_session_active(self, session_id: str) -> bool:
        """Return whether a worker turn is active for a session."""
        return session_id in self._session_active
