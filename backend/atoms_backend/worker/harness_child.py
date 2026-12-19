"""Isolated DeepSeek Harness child process for one generation turn."""

import contextlib
import json
import logging
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from deepseek_harness import DeepSeekHarness

from atoms_backend.services.activity_sanitize import (
    ActivitySanitizer,
    build_path_rules,
    clean_secrets,
    encode_json_utf8_safe,
    has_unpaired_surrogate,
    is_non_text_stream_entry,
    sanitize_json_encoding,
    sanitize_text_encoding,
    valid_step,
)
from atoms_backend.services.progress import CONTROL_TOOL_NAME
from atoms_backend.worker.isolation import (
    build_harness_env,
    build_harness_prompt,
)
from atoms_backend.worker.progress_plugin import (
    cleanup_progress_patch,
    resolve_progress_patch,
)

_EMIT_LOCK = threading.Lock()
_SESSION_MARKER = ".atoms-session"
_FORCE_EXIT_GRACE_SECONDS = 5.0


def emit_line(line: dict[str, object]) -> None:
    """Write one encoding-safe protocol line to stdout and flush it."""
    safe_line = sanitize_json_encoding(line)
    payload = encode_json_utf8_safe(safe_line) + "\n"
    with _EMIT_LOCK:
        try:
            sys.stdout.write(payload)
            sys.stdout.flush()
        except UnicodeEncodeError:
            fallback = (
                json.dumps(safe_line, ensure_ascii=True, separators=(",", ":")) + "\n"
            )
            sys.stdout.write(fallback)
            sys.stdout.flush()


def _chunk_text(value: dict[str, Any]) -> str | None:
    """Extract text from a streaming chunk entry when present."""
    if is_non_text_stream_entry(value):
        return None
    chunk_type = value.get("type")
    if chunk_type not in {"text-delta", "text", "text_chunk"}:
        return None
    raw = value.get("text", value.get("delta"))
    if isinstance(raw, str) and raw:
        return raw
    if isinstance(raw, dict):
        nested = raw.get("text")
        if isinstance(nested, str) and nested:
            return nested
    return None


def _stream_entry_texts(entry: object) -> list[str]:
    """Extract final-answer text chunks from one assistant/message stream entry."""
    if not isinstance(entry, dict) or is_non_text_stream_entry(entry):
        return []
    entry_type = entry.get("type")
    if entry_type == "text-chunks":
        raw_texts = entry.get("texts")
        if not isinstance(raw_texts, list):
            return []
        return [raw for raw in raw_texts if isinstance(raw, str) and raw]
    if entry_type == "chunk":
        chunk = entry.get("chunk")
        if not isinstance(chunk, dict) or is_non_text_stream_entry(chunk):
            return []
        text = _chunk_text(chunk)
        return [text] if text else []
    text = _chunk_text(entry)
    return [text] if text else []


def _assistant_message_texts(data: dict[str, Any]) -> list[str]:
    """Extract streamed text from an assistant/message event data payload."""
    texts: list[str] = []
    stream = data.get("stream")
    if isinstance(stream, list):
        for entry in stream:
            texts.extend(_stream_entry_texts(entry))
    return texts


def _assistant_message_reasoning_texts(data: dict[str, Any]) -> list[str]:
    """Extract ordered reasoning-chunks texts from assistant/message data."""
    texts: list[str] = []
    stream = data.get("stream")
    if not isinstance(stream, list):
        return texts
    for entry in stream:
        if not isinstance(entry, dict) or entry.get("type") != "reasoning-chunks":
            continue
        raw_texts = entry.get("texts")
        if not isinstance(raw_texts, list):
            continue
        texts.extend(raw for raw in raw_texts if isinstance(raw, str) and raw)
    return texts


def extract_delta_texts(method: str, payload: dict[str, Any]) -> list[str]:
    """Extract assistant text chunks from a Harness notification.

    DeepSeek Harness 0.3.0rc2 commits streamed model text inside the durable
    ``session.event`` ``assistant/message`` event's ``data.stream`` entries
    (``text-chunks`` groups). We also accept direct delta event shapes for
    forward compatibility.
    """
    if method != "session.event" or not isinstance(payload, dict):
        return []
    event = payload.get("event")
    if not isinstance(event, dict):
        return []
    data = event.get("data")
    if not isinstance(data, dict):
        return []
    event_type = event.get("type")
    if event_type == "assistant/message":
        return _assistant_message_texts(data)
    if event_type in {"assistant/delta", "assistant/text-delta"}:
        raw = data.get("text", data.get("delta"))
        return [raw] if isinstance(raw, str) and raw else []
    return []


class HarnessActivityMapper:
    """Map one Harness turn's notifications to internal worker NDJSON lines.

    The mapper keeps per-turn tool call name correlation state and applies the
    shared activity sanitizer (secret redaction, server path normalization, and
    frame bounds) before lines are emitted to stdout.
    """

    def __init__(
        self,
        *,
        workspace_path: Path | None = None,
        session_id: str | None = None,
        secrets: tuple[str, ...] = (),
    ) -> None:
        self._sanitizer = ActivitySanitizer(
            secrets=clean_secrets(secrets),
            path_rules=build_path_rules(
                workspace_path=workspace_path,
                session_id=session_id,
            ),
        )
        self._tool_names: dict[str, str] = {}
        self._session_id = session_id

    def lines_for(
        self,
        method: str,
        payload: dict[str, Any],
    ) -> list[dict[str, object]]:
        """Return encoding-safe ordered internal NDJSON lines for a notification."""
        try:
            lines = self._lines_for(method, payload)
            return [
                cast(dict[str, object], sanitize_json_encoding(line)) for line in lines
            ]
        except Exception:
            return []

    def _lines_for(  # noqa: PLR0911
        self,
        method: str,
        payload: dict[str, Any],
    ) -> list[dict[str, object]]:
        """Map recognized notifications; unknown or malformed shapes yield []."""
        if not isinstance(payload, dict):
            return []
        if method == "atoms.progress":
            return self._progress_lines(payload)
        if method != "session.event":
            return []
        event = payload.get("event")
        if not isinstance(event, dict):
            return []
        data = event.get("data")
        if not isinstance(data, dict):
            return []
        event_type = event.get("type")
        if event_type in {"assistant/delta", "assistant/text-delta"}:
            texts = extract_delta_texts(method, payload)
            return [{"type": "delta", "text": text} for text in texts]
        handlers = {
            "assistant/message": self._assistant_message_lines,
            "tool/call": self._tool_call_lines,
            "tool/result": self._tool_result_lines,
        }
        if isinstance(event_type, str):
            handler = handlers.get(event_type)
            if handler is not None:
                return handler(data)
        return []

    def _progress_lines(  # noqa: PLR0911
        self,
        payload: dict[str, Any],
    ) -> list[dict[str, object]]:
        """Map a root-session progress notification to one internal line."""
        if payload.get("sessionId") != self._session_id:
            return []
        stage = payload.get("stage")
        title = payload.get("title")
        detail = payload.get("detail")
        raw_plan = payload.get("plan")
        if (
            not isinstance(stage, str)
            or not isinstance(title, str)
            or (detail is not None and not isinstance(detail, str))
        ):
            return []
        if (
            has_unpaired_surrogate(stage)
            or has_unpaired_surrogate(title)
            or (isinstance(detail, str) and has_unpaired_surrogate(detail))
        ):
            return []
        plan: list[dict[str, str]] = []
        if raw_plan is not None:
            if not isinstance(raw_plan, list):
                return []
            for entry in raw_plan:
                if not isinstance(entry, dict):
                    return []
                item_id = entry.get("id")
                label = entry.get("label")
                status = entry.get("status")
                if (
                    not isinstance(item_id, str)
                    or not isinstance(label, str)
                    or not isinstance(status, str)
                ):
                    return []
                if (
                    has_unpaired_surrogate(item_id)
                    or has_unpaired_surrogate(label)
                    or has_unpaired_surrogate(status)
                ):
                    return []
                plan.append(
                    {"id": item_id, "label": label, "status": status},
                )
        return [
            {
                "type": "progress",
                "stage": stage,
                "title": title,
                "detail": detail,
                "plan": plan,
            },
        ]

    def _assistant_message_lines(
        self,
        data: dict[str, Any],
    ) -> list[dict[str, object]]:
        """Emit thinking frames then text deltas from one assistant/message."""
        lines: list[dict[str, object]] = []
        step = valid_step(data.get("step"))
        reasoning_texts = _assistant_message_reasoning_texts(data)
        if step is not None and reasoning_texts:
            frames = self._sanitizer.thinking_frames("".join(reasoning_texts))
            for frame_text in frames:
                lines.append(
                    {
                        "type": "thinking_delta",
                        "step": step,
                        "text": frame_text,
                    },
                )
            if frames:
                lines.append({"type": "thinking_end", "step": step})
        for text in _assistant_message_texts(data):
            lines.append({"type": "delta", "text": text})
        return lines

    def _tool_call_lines(self, data: dict[str, Any]) -> list[dict[str, object]]:
        """Map a tool/call event, recording call_id -> name for tool/result."""
        step = valid_step(data.get("step"))
        if step is None:
            return []
        raw_call_id = data.get("callId")
        if not isinstance(raw_call_id, str) or not raw_call_id.strip():
            return []
        raw_arguments = data.get("arguments")
        if raw_arguments is None:
            raw_arguments = ""
        if not isinstance(raw_arguments, str):
            return []
        call_id = self._sanitizer.call_id(raw_call_id.strip())
        if not call_id:
            return []
        raw_name = data.get("name")
        if raw_name == CONTROL_TOOL_NAME:
            self._tool_names[call_id] = CONTROL_TOOL_NAME
            return []
        if isinstance(raw_name, str) and raw_name.strip():
            name = self._sanitizer.tool_name(raw_name.strip()) or "unknown"
        else:
            name = "unknown"
        self._tool_names[call_id] = name
        return [
            {
                "type": "tool_call",
                "step": step,
                "call_id": call_id,
                "name": name,
                "arguments": self._sanitizer.tool_arguments(raw_arguments),
            },
        ]

    def _tool_result_lines(  # noqa: C901
        self,
        data: dict[str, Any],
    ) -> list[dict[str, object]]:
        """Map a tool/result event with correlated name and safe summary."""
        step = valid_step(data.get("step"))
        if step is None:
            return []
        message = data.get("message")
        if not isinstance(message, dict):
            return []
        raw_call_id = message.get("toolCallId")
        if not (isinstance(raw_call_id, str) and raw_call_id.strip()):
            source = message.get("source")
            raw_call_id = source.get("callId") if isinstance(source, dict) else None
        if not (isinstance(raw_call_id, str) and raw_call_id.strip()):
            return []
        call_id = self._sanitizer.call_id(raw_call_id.strip())
        if not call_id:
            return []
        name = self._tool_names.get(call_id, "unknown")
        if name == CONTROL_TOOL_NAME:
            return []
        is_error = message.get("isError") is True or bool(data.get("error"))
        text_parts: list[str] = []
        content = message.get("content")
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict) or block.get("type") != "text":
                    continue
                block_text = block.get("text")
                if isinstance(block_text, str) and block_text:
                    text_parts.append(block_text)
        return [
            {
                "type": "tool_result",
                "step": step,
                "call_id": call_id,
                "name": name,
                "is_error": is_error,
                "summary": self._sanitizer.tool_summary(" ".join(text_parts)),
            },
        ]


def _extract_turn_end_error(
    events: list[dict[str, Any]],
) -> tuple[str | None, str | None, int | None]:
    """Return the last turn/end error code, message, and HTTP status if any."""
    for event in reversed(events):
        if event.get("type") != "turn/end":
            continue
        data = event.get("data")
        if not isinstance(data, dict):
            return None, None, None
        reason = data.get("reason")
        if not isinstance(reason, dict):
            return None, None, None
        error = reason.get("error")
        if not isinstance(error, dict):
            return None, None, None
        raw_code = error.get("code")
        raw_message = error.get("message")
        raw_status = error.get("status")
        code = raw_code if isinstance(raw_code, str) else None
        message = raw_message if isinstance(raw_message, str) else None
        status = raw_status if isinstance(raw_status, int) else None
        return code, message, status
    return None, None, None


def sanitize_child_message(message: str | None, secrets: tuple[str, ...] = ()) -> str:
    """Collapse and bound an error message and redact known secret values."""
    raw = sanitize_text_encoding(message or "")
    for secret in secrets:
        if secret:
            raw = raw.replace(secret, "[redacted]")
    single_line = " ".join(raw.split())
    return single_line[:500]


def _classify_failure(
    error_code: str | None,
    error_message: str | None,
    error_status: int | None,
) -> str:
    """Map a Harness turn failure to the contract error code enum."""
    combined = f"{error_code or ''} {error_message or ''}".lower()
    if "timeout" in combined:
        return "timeout"
    if (
        (error_code is not None and error_code.startswith("HTTP_"))
        or error_status is not None
        or any(
            keyword in combined
            for keyword in (
                "http",
                "api key",
                "unauthorized",
                "forbidden",
                "rate limit",
                "quota",
                "provider",
                "model",
            )
        )
    ):
        return "model_error"
    return "agent_error"


def result_from_run(
    final_response: str,
    finish_reason: str | None,
    events: list[dict[str, Any]],
    *,
    secrets: tuple[str, ...] = (),
) -> dict[str, object]:
    """Map SDK run metadata to the worker child result line."""
    if finish_reason == "completed":
        return {
            "type": "result",
            "outcome": "completed",
            "final_text": (
                sanitize_text_encoding(final_response)
                if isinstance(final_response, str)
                else ""
            ),
        }
    if finish_reason in {"aborted", "cancelled"}:
        return {"type": "result", "outcome": "cancelled"}

    if finish_reason == "max-tokens":
        return {
            "type": "result",
            "outcome": "error",
            "code": "agent_error",
            "message": "The turn stopped before completion (max-tokens).",
        }
    if finish_reason is None:
        return {
            "type": "result",
            "outcome": "error",
            "code": "agent_error",
            "message": "The agent turn ended without a result.",
        }

    error_code, error_message, error_status = _extract_turn_end_error(events)
    code = _classify_failure(error_code, error_message, error_status)
    message = sanitize_child_message(
        error_message or error_code or "The agent turn failed.",
        secrets=secrets,
    )
    return {
        "type": "result",
        "outcome": "error",
        "code": code,
        "message": message or "The agent turn failed.",
    }


def _classify_exception(
    exc: BaseException, secrets: tuple[str, ...]
) -> tuple[str, str]:
    """Return a contract error code and safe message for an exception."""
    if isinstance(exc, TimeoutError):
        return "timeout", "The model request timed out."
    class_name = type(exc).__name__
    raw_message = sanitize_child_message(str(exc), secrets=secrets)
    runtime_messages = {
        "TransportClosedError": "The agent runtime stopped unexpectedly.",
        "SdkProtocolError": "The agent runtime returned an invalid response.",
    }
    generic = runtime_messages.get(class_name)
    if generic is not None:
        return "internal_error", generic
    if class_name == "JsonRpcError":
        lowered = raw_message.lower()
        if any(
            keyword in lowered
            for keyword in ("model", "provider", "auth", "api key", "http")
        ):
            return (
                "model_error",
                raw_message or "The model provider rejected the request.",
            )
        return "internal_error", "The agent runtime rejected the request."
    if isinstance(exc, FileNotFoundError):
        return "internal_error", "The agent runtime could not be started."
    return "internal_error", "The agent turn failed."


def result_from_exception(
    exc: BaseException,
    *,
    secrets: tuple[str, ...] = (),
) -> dict[str, object]:
    """Map an exception raised by the SDK or runtime to a safe error result."""
    code, message = _classify_exception(exc, secrets)
    return {
        "type": "result",
        "outcome": "error",
        "code": code,
        "message": message,
    }


def write_session_marker(dsh_home: Path, session_id: str) -> None:
    """Record that this Harness home has used the given session id."""
    with contextlib.suppress(OSError):
        (dsh_home / _SESSION_MARKER).write_text(session_id, encoding="utf-8")


def has_session_marker(dsh_home: Path, session_id: str) -> bool:
    """Return whether the Harness home already used this session id."""
    try:
        return (dsh_home / _SESSION_MARKER).read_text(
            encoding="utf-8"
        ).strip() == session_id
    except OSError:
        return False


def _arm_force_exit_timer() -> None:
    """Schedule a hard process exit if cooperative shutdown exceeds grace."""

    def _force_exit() -> None:
        os._exit(1)

    timer = threading.Timer(_FORCE_EXIT_GRACE_SECONDS, _force_exit)
    timer.daemon = True
    timer.start()


def _read_cancel_commands(
    cancel_event: threading.Event,
    close_harness: Any,
    done_event: threading.Event,
) -> None:
    """Read control commands from stdin and cooperatively cancel the turn.

    A child that cannot close the Harness runtime within the grace window is
    forced to exit so a capability-restricted root supervisor (which has no
    CAP_KILL for the session uid) never leaves an orphaned turn behind.
    """
    force_armed = False

    def _cancel_now() -> None:
        nonlocal force_armed
        cancel_event.set()
        if not force_armed:
            force_armed = True
            _arm_force_exit_timer()
        close_harness()

    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                command = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(command, dict) and command.get("type") == "cancel":
                _cancel_now()
    finally:
        if not done_event.is_set():
            _cancel_now()


@dataclass(frozen=True, slots=True)
class ChildConfig:
    """Validated start configuration passed over stdin by the supervisor."""

    session_id: str
    prompt: str
    model: str
    workspace_path: Path
    gateway_base_url: str
    gateway_token: str
    progress_patch_path: Path | None = None


def parse_child_config(config: dict[str, Any]) -> ChildConfig | None:
    """Validate the Harness child start payload."""
    names = (
        "session_id",
        "prompt",
        "model",
        "workspace_path",
        "gateway_base_url",
        "gateway_token",
    )
    values = [config.get(name) for name in names]
    if not all(isinstance(value, str) and value for value in values):
        return None
    typed = cast(
        "tuple[str, str, str, str, str, str]",
        tuple(values),
    )
    raw_patch = config.get("progress_patch_path")
    progress_patch_path = (
        Path(raw_patch) if isinstance(raw_patch, str) and raw_patch else None
    )
    return ChildConfig(
        session_id=typed[0],
        prompt=typed[1],
        model=typed[2],
        workspace_path=Path(typed[3]),
        gateway_base_url=typed[4],
        gateway_token=typed[5],
        progress_patch_path=progress_patch_path,
    )


class _HarnessCloser:
    """Close the Harness instance at most once from any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._harness: Any = None
        self._closed = False

    def set_harness(self, harness: Any) -> None:
        """Register the Harness instance to close."""
        with self._lock:
            self._harness = harness

    def clear_harness(self, harness: Any) -> None:
        """Forget a specific Harness instance that was closed for fallback."""
        with self._lock:
            if self._harness is harness:
                self._harness = None

    def close(self) -> None:
        """Close the registered Harness instance once."""
        with self._lock:
            harness = self._harness
            if harness is None or self._closed:
                return
            self._closed = True
        with contextlib.suppress(Exception):
            harness.close()


def _prepare_workspace(workspace: Path) -> Path | None:
    """Enter the session workspace and ensure its Harness home directories."""
    dsh_home = workspace / ".dsh-home"
    try:
        os.chdir(workspace)
        dsh_home.mkdir(mode=0o700, exist_ok=True)
        (dsh_home / "tmp").mkdir(mode=0o700, exist_ok=True)
        (dsh_home / ".cache").mkdir(mode=0o700, exist_ok=True)
    except OSError:
        emit_line(
            {
                "type": "result",
                "outcome": "error",
                "code": "internal_error",
                "message": "Could not prepare the session Harness home.",
            },
        )
        return None
    return dsh_home


def _select_session(harness: Any, dsh_home: Path, session_id: str) -> Any:
    """Resume a durable Harness session or start a fresh one for the UUID."""
    if has_session_marker(dsh_home, session_id):
        try:
            return harness.resume_session(
                session_id,
                {"permission_mode": "workspace-write"},
            )
        except Exception:
            write_session_marker(dsh_home, session_id)
            return harness.start_session(session_id)
    write_session_marker(dsh_home, session_id)
    return harness.start_session(session_id)


def _create_harness(
    config: ChildConfig,
    dsh_home: Path,
    workspace: Path,
    patch_path: Path | None,
) -> DeepSeekHarness:
    """Construct one Harness instance with or without the progress plugin patch."""
    patches: tuple[str, ...] = (str(patch_path),) if patch_path is not None else ()
    return DeepSeekHarness(
        dsh_home=str(dsh_home),
        cwd=str(workspace),
        provider="deepseek-official",
        model=config.model,
        base_url=config.gateway_base_url,
        api_key=config.gateway_token,
        env={"DSH_HOME": str(dsh_home)},
        patches=patches,
    )


def _start_harness(
    config: ChildConfig,
    dsh_home: Path,
    workspace: Path,
    patch_path: Path | None,
    closer: _HarnessCloser,
) -> Any:
    """Create and start one Harness runtime, closing a failed instance."""
    harness = _create_harness(config, dsh_home, workspace, patch_path)
    closer.set_harness(harness)
    try:
        harness.start()
    except BaseException:
        closer.clear_harness(harness)
        with contextlib.suppress(Exception):
            harness.close()
        raise
    return harness


def _run_harness_attempts(  # noqa: PLR0912
    *,
    config: ChildConfig,
    dsh_home: Path,
    workspace: Path,
    closer: _HarnessCloser,
    cancel_event: threading.Event,
    done_event: threading.Event,
    on_notification: Any,
    secrets: tuple[str, ...],
    patch_path: Path | None,
    owns_patch: bool,
) -> dict[str, object]:
    """Run one turn, retrying without the progress patch on startup failure."""
    attempts: list[Path | None] = (
        [patch_path, None] if patch_path is not None else [None]
    )
    final_line: dict[str, object] = {
        "type": "result",
        "outcome": "error",
        "code": "internal_error",
        "message": "The agent turn failed.",
    }
    try:
        for attempt_patch in attempts:
            if cancel_event.is_set():
                done_event.set()
                final_line = {"type": "result", "outcome": "cancelled"}
                break
            try:
                harness = _start_harness(
                    config,
                    dsh_home,
                    workspace,
                    attempt_patch,
                    closer,
                )
            except BaseException as exc:
                if attempt_patch is not None and not cancel_event.is_set():
                    logging.getLogger(__name__).warning(
                        "Progress plugin runtime startup failed; retrying without it",
                    )
                    continue
                done_event.set()
                if cancel_event.is_set():
                    final_line = {"type": "result", "outcome": "cancelled"}
                else:
                    final_line = result_from_exception(exc, secrets=secrets)
                break
            try:
                session = _select_session(harness, dsh_home, config.session_id)
                result = session.run(
                    build_harness_prompt(config.prompt),
                    on_notification=on_notification,
                )
                done_event.set()
                if cancel_event.is_set():
                    final_line = {"type": "result", "outcome": "cancelled"}
                else:
                    final_line = result_from_run(
                        result.final_response,
                        result.finish_reason,
                        result.events,
                        secrets=secrets,
                    )
            except BaseException as exc:
                done_event.set()
                if cancel_event.is_set():
                    final_line = {"type": "result", "outcome": "cancelled"}
                else:
                    final_line = result_from_exception(exc, secrets=secrets)
            break
    finally:
        done_event.set()
        closer.close()
        if owns_patch:
            cleanup_progress_patch(patch_path)
    return final_line


def _make_notification_callback(activity_mapper: HarnessActivityMapper) -> Any:
    """Return a callback that can never raise into the SDK turn loop."""

    def on_notification(notification: Any) -> None:
        try:
            payload = notification.payload
            if not isinstance(payload, dict):
                return
            for line in activity_mapper.lines_for(notification.method, payload):
                emit_line(line)
        except Exception:
            return

    return on_notification


def _run_child(config: ChildConfig) -> int:
    """Run one Harness turn from the start configuration and emit results."""
    workspace = config.workspace_path
    dsh_home = _prepare_workspace(workspace)
    if dsh_home is None:
        return 0

    clean_env = build_harness_env(
        dsh_home,
        config.gateway_base_url,
        config.gateway_token,
    )
    os.environ.clear()
    os.environ.update(clean_env)

    secrets = (config.gateway_token,)
    activity_mapper = HarnessActivityMapper(
        workspace_path=workspace,
        session_id=config.session_id,
        secrets=secrets,
    )
    cancel_event = threading.Event()
    done_event = threading.Event()
    closer = _HarnessCloser()
    reader = threading.Thread(
        target=_read_cancel_commands,
        args=(cancel_event, closer.close, done_event),
        name="atoms-harness-cancel-reader",
        daemon=True,
    )
    reader.start()

    on_notification = _make_notification_callback(activity_mapper)

    resolved = resolve_progress_patch(
        config.progress_patch_path,
        workspace_path=workspace,
    )
    patch_path: Path | None = None
    owns_patch = False
    if resolved is not None:
        patch_path, owns_patch = resolved
    final_line = _run_harness_attempts(
        config=config,
        dsh_home=dsh_home,
        workspace=workspace,
        closer=closer,
        cancel_event=cancel_event,
        done_event=done_event,
        on_notification=on_notification,
        secrets=secrets,
        patch_path=patch_path,
        owns_patch=owns_patch,
    )
    # Close the Harness runtime before emitting the terminal line so the child
    # exits immediately after result handoff and the supervisor never has to
    # retain active tracking on normal completion.
    emit_line(final_line)
    return 0


def main() -> None:
    """Entrypoint for the isolated Harness child process."""
    os.umask(0o077)
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    logging.getLogger("deepseek_harness.runtime").setLevel(logging.ERROR)
    try:
        first_line = sys.stdin.readline()
        raw_config = json.loads(first_line) if first_line.strip() else {}
    except (json.JSONDecodeError, OSError):
        raw_config = {}
    if not isinstance(raw_config, dict) or raw_config.get("type") != "start":
        emit_line(
            {
                "type": "result",
                "outcome": "error",
                "code": "internal_error",
                "message": "Invalid Harness child start message.",
            },
        )
        return
    config = parse_child_config(raw_config)
    if config is None:
        emit_line(
            {
                "type": "result",
                "outcome": "error",
                "code": "internal_error",
                "message": "Invalid Harness child configuration.",
            },
        )
        return
    _run_child(config)


if __name__ == "__main__":
    main()
