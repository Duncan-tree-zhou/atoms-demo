"""Isolated DeepSeek Harness child process for one generation turn."""

import contextlib
import json
import logging
import os
import shutil
import stat
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from deepseek_harness import DeepSeekHarness

from atoms_backend.constants import (
    SESSION_TOKEN_LIMIT_MESSAGE,
    USER_TOKEN_LIMIT_MESSAGE,
)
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
from atoms_backend.services.model_errors import (
    MODEL_REQUEST_TOO_LARGE_CODE,
    MODEL_REQUEST_TOO_LARGE_MESSAGE,
    exception_is_model_too_large,
    is_model_request_too_large,
)
from atoms_backend.services.path_sanitizer import (
    AssistantPathSanitizer,
    StreamingAssistantPathSanitizer,
)
from atoms_backend.services.plan import (
    CONTROL_TOOL_NAMES,
    PLANNING_GUARD_UNAVAILABLE_MESSAGE,
    PLANNING_TOOL_ALLOWLIST,
)
from atoms_backend.services.session_limit import (
    SESSION_TOKEN_LIMIT_CODE,
    USER_TOKEN_LIMIT_CODE,
    is_session_token_limit_error,
    is_user_token_limit_error,
)
from atoms_backend.settings import settings
from atoms_backend.worker.context_guard import (
    clean_dsh_home_for_turn,
    cleanup_harness_tmp,
)
from atoms_backend.worker.context_guard_plugin import (
    cleanup_context_guard_patch,
    resolve_context_guard_patch,
)
from atoms_backend.worker.isolation import (
    build_harness_env,
    build_harness_prompt,
)
from atoms_backend.worker.plan_plugin import (
    cleanup_plan_patch,
    resolve_plan_patch,
)
from atoms_backend.worker.planning_guard import (
    PLANNING_ALLOWLIST as GUARD_PLANNING_ALLOWLIST,
)
from atoms_backend.worker.planning_guard import (
    cleanup_planning_guard_patch,
    resolve_planning_guard_patch,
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
        turn_kind: str = "execution",
    ) -> None:
        self._sanitizer = ActivitySanitizer(
            secrets=clean_secrets(secrets),
            path_rules=build_path_rules(
                workspace_path=workspace_path,
                session_id=session_id,
            ),
        )
        self._assistant_sanitizer = AssistantPathSanitizer.for_workspace(
            workspace_path=workspace_path,
            session_id=session_id,
            data_dir=settings.data_dir,
        )
        self._delta_stream = StreamingAssistantPathSanitizer(
            self._assistant_sanitizer,
        )
        self._tool_names: dict[str, str] = {}
        self._suppressed_call_ids: set[str] = set()
        self._session_id = session_id
        self._planning_mode = turn_kind == "planning"

    @property
    def assistant_sanitizer(self) -> AssistantPathSanitizer:
        """Return the assistant chat text path sanitizer for this turn."""
        return self._assistant_sanitizer

    def _delta_lines(self, texts: list[str]) -> list[dict[str, object]]:
        """Sanitize streamed assistant text chunks into delta lines."""
        lines: list[dict[str, object]] = []
        for text in texts:
            emitted = self._delta_stream.feed(text)
            if emitted:
                lines.append({"type": "delta", "text": emitted})
        return lines

    def flush_deltas(self) -> list[dict[str, object]]:
        """Flush any held-back suffix as final streamed delta lines."""
        emitted = self._delta_stream.flush()
        return [{"type": "delta", "text": emitted}] if emitted else []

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
        if method == "atoms.plan":
            return self._plan_lines(payload)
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
            return self._delta_lines(texts)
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

    def _plan_lines(  # noqa: PLR0911
        self,
        payload: dict[str, Any],
    ) -> list[dict[str, object]]:
        """Map a root-session plan notification to one internal line."""
        if payload.get("sessionId") != self._session_id:
            return []
        title = payload.get("title")
        summary = payload.get("summary")
        raw_steps = payload.get("steps")
        if (
            not isinstance(title, str)
            or not isinstance(summary, str)
            or not isinstance(raw_steps, list)
        ):
            return []
        if has_unpaired_surrogate(title) or has_unpaired_surrogate(summary):
            return []
        steps: list[dict[str, object]] = []
        for entry in raw_steps:
            if not isinstance(entry, dict):
                return []
            step_id = entry.get("id")
            step_title = entry.get("title")
            detail = entry.get("detail")
            if (
                not isinstance(step_id, str)
                or not isinstance(step_title, str)
                or (detail is not None and not isinstance(detail, str))
            ):
                return []
            if (
                has_unpaired_surrogate(step_id)
                or has_unpaired_surrogate(step_title)
                or (isinstance(detail, str) and has_unpaired_surrogate(detail))
            ):
                return []
            steps.append({"id": step_id, "title": step_title, "detail": detail})
        return [
            {
                "type": "plan",
                "title": title,
                "summary": summary,
                "steps": steps,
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
        lines.extend(self._delta_lines(_assistant_message_texts(data)))
        return lines

    def _tool_call_lines(  # noqa: C901, PLR0911, PLR0912
        self, data: dict[str, Any]
    ) -> list[dict[str, object]]:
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
        if self._planning_mode:
            if isinstance(raw_name, str) and raw_name in CONTROL_TOOL_NAMES:
                self._tool_names[call_id] = raw_name
                return []
            if not isinstance(raw_name, str) or raw_name not in PLANNING_TOOL_ALLOWLIST:
                self._tool_names[call_id] = (
                    raw_name if isinstance(raw_name, str) and raw_name else "unknown"
                )
                self._suppressed_call_ids.add(call_id)
                return []
            sanitized_name = self._sanitizer.tool_name(raw_name)
            if sanitized_name != raw_name:
                self._tool_names[call_id] = raw_name
                self._suppressed_call_ids.add(call_id)
                return []
            name = sanitized_name
        else:
            if isinstance(raw_name, str) and raw_name.strip() in CONTROL_TOOL_NAMES:
                self._tool_names[call_id] = raw_name.strip()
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

    def _tool_result_lines(  # noqa: C901, PLR0911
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
        if call_id in self._suppressed_call_ids:
            return []
        name = self._tool_names.get(call_id, "unknown")
        if name in CONTROL_TOOL_NAMES:
            return []
        if self._planning_mode and (
            name not in PLANNING_TOOL_ALLOWLIST
            or self._sanitizer.tool_name(name) != name
        ):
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
        status: int | None = None
        if isinstance(raw_status, int) and not isinstance(raw_status, bool):
            status = raw_status
        elif isinstance(raw_status, str) and raw_status.strip().isdigit():
            status = int(raw_status.strip())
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
    if is_session_token_limit_error(code=error_code, message=error_message):
        return SESSION_TOKEN_LIMIT_CODE
    if is_user_token_limit_error(code=error_code, message=error_message):
        return USER_TOKEN_LIMIT_CODE
    if is_model_request_too_large(
        code=error_code,
        message=error_message,
        status=error_status,
    ):
        return MODEL_REQUEST_TOO_LARGE_CODE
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
    assistant_path_sanitizer: AssistantPathSanitizer | None = None,
) -> dict[str, object]:
    """Map SDK run metadata to the worker child result line."""
    if finish_reason == "completed":
        final_text = (
            sanitize_text_encoding(final_response)
            if isinstance(final_response, str)
            else ""
        )
        if assistant_path_sanitizer is not None:
            final_text = assistant_path_sanitizer.sanitize(final_text)
        return {
            "type": "result",
            "outcome": "completed",
            "final_text": final_text,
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
    if is_session_token_limit_error(code=error_code, message=error_message):
        code = SESSION_TOKEN_LIMIT_CODE
        message = SESSION_TOKEN_LIMIT_MESSAGE
    elif is_user_token_limit_error(code=error_code, message=error_message):
        code = USER_TOKEN_LIMIT_CODE
        message = USER_TOKEN_LIMIT_MESSAGE
    elif is_model_request_too_large(
        code=error_code,
        message=error_message,
        status=error_status,
    ):
        # Raw gateway/provider 413 text reads like the user's chat was too
        # long; map it to a clear, sanitized user-facing message (#93).
        code = MODEL_REQUEST_TOO_LARGE_CODE
        message = MODEL_REQUEST_TOO_LARGE_MESSAGE
    else:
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


def _classify_exception(  # noqa: PLR0911
    exc: BaseException, secrets: tuple[str, ...]
) -> tuple[str, str]:
    """Return a contract error code and safe message for an exception."""
    if isinstance(exc, TimeoutError):
        return "timeout", "The model request timed out."
    class_name = type(exc).__name__
    raw_message = sanitize_child_message(str(exc), secrets=secrets)
    raw_code = getattr(exc, "code", None)
    if is_session_token_limit_error(
        code=raw_code if isinstance(raw_code, str) else None,
        message=str(exc),
    ):
        return SESSION_TOKEN_LIMIT_CODE, SESSION_TOKEN_LIMIT_MESSAGE
    if is_user_token_limit_error(
        code=raw_code if isinstance(raw_code, str) else None,
        message=str(exc),
    ):
        return USER_TOKEN_LIMIT_CODE, USER_TOKEN_LIMIT_MESSAGE
    runtime_messages = {
        "TransportClosedError": "The agent runtime stopped unexpectedly.",
        "SdkProtocolError": "The agent runtime returned an invalid response.",
    }
    generic = runtime_messages.get(class_name)
    if generic is not None:
        return "internal_error", generic
    if exception_is_model_too_large(exc):
        return MODEL_REQUEST_TOO_LARGE_CODE, MODEL_REQUEST_TOO_LARGE_MESSAGE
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
    plan_patch_path: Path | None = None
    context_guard_patch_path: Path | None = None
    planning_guard_patch_path: Path | None = None
    planning_home_path: Path | None = None
    turn_kind: str = "execution"
    guard_nonce: str | None = None
    turn_id: str | None = None
    harness_durable_state_max_bytes: int | None = None
    harness_tmp_max_bytes: int | None = None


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
    raw_plan_patch = config.get("plan_patch_path")
    plan_patch_path = (
        Path(raw_plan_patch)
        if isinstance(raw_plan_patch, str) and raw_plan_patch
        else None
    )
    raw_context_patch = config.get("context_guard_patch_path")
    context_guard_patch_path = (
        Path(raw_context_patch)
        if isinstance(raw_context_patch, str) and raw_context_patch
        else None
    )
    raw_guard_patch = config.get("planning_guard_patch_path")
    planning_guard_patch_path = (
        Path(raw_guard_patch)
        if isinstance(raw_guard_patch, str) and raw_guard_patch
        else None
    )
    raw_planning_home = config.get("planning_home_path")
    planning_home_path = (
        Path(raw_planning_home)
        if isinstance(raw_planning_home, str) and raw_planning_home
        else None
    )
    raw_turn_kind = config.get("turn_kind", "execution")
    if raw_turn_kind not in {"planning", "execution"}:
        return None
    raw_nonce = config.get("guard_nonce")
    guard_nonce = raw_nonce if isinstance(raw_nonce, str) and raw_nonce else None
    raw_turn_id = config.get("turn_id")
    turn_id = raw_turn_id if isinstance(raw_turn_id, str) and raw_turn_id else None
    max_durable = _positive_int_config(
        config.get("harness_durable_state_max_bytes"),
    )
    max_tmp = _positive_int_config(config.get("harness_tmp_max_bytes"))
    return ChildConfig(
        session_id=typed[0],
        prompt=typed[1],
        model=typed[2],
        workspace_path=Path(typed[3]),
        gateway_base_url=typed[4],
        gateway_token=typed[5],
        progress_patch_path=progress_patch_path,
        plan_patch_path=plan_patch_path,
        context_guard_patch_path=context_guard_patch_path,
        planning_guard_patch_path=planning_guard_patch_path,
        planning_home_path=planning_home_path,
        turn_kind=cast(str, raw_turn_kind),
        guard_nonce=guard_nonce,
        turn_id=turn_id,
        harness_durable_state_max_bytes=max_durable,
        harness_tmp_max_bytes=max_tmp,
    )


def _positive_int_config(raw: object) -> int | None:
    """Validate an optional positive integer start-config bound."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        return None
    return raw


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


def _snapshot_workspace_home(workspace: Path) -> tuple[bool, set[Path]]:
    """Record whether ``.dsh-home`` exists and its relative paths before setup."""
    dsh_home = workspace / ".dsh-home"
    try:
        dsh_info = os.lstat(dsh_home)
    except OSError:
        return False, set()
    if not stat.S_ISDIR(dsh_info.st_mode) or stat.S_ISLNK(dsh_info.st_mode):
        return False, set()
    existing: set[Path] = set()
    for root, dir_names, file_names in os.walk(
        dsh_home,
        topdown=True,
        followlinks=False,
    ):
        root_path = Path(root)
        dir_names[:] = [
            name for name in dir_names if not (root_path / name).is_symlink()
        ]
        for name in dir_names:
            existing.add((root_path / name).relative_to(dsh_home))
        for name in file_names:
            existing.add((root_path / name).relative_to(dsh_home))
    return True, existing


def _cleanup_planning_workspace_home(
    workspace: Path,
    home_existed: bool,
    existing_paths: set[Path],
) -> None:
    """Remove workspace Harness-home artifacts created before guard readiness failed."""
    dsh_home = workspace / ".dsh-home"
    if dsh_home.is_symlink() or not dsh_home.is_dir():
        return
    if not home_existed:
        shutil.rmtree(dsh_home, ignore_errors=True)
        return
    current: list[Path] = []
    for root, dir_names, file_names in os.walk(
        dsh_home,
        topdown=True,
        followlinks=False,
    ):
        root_path = Path(root)
        dir_names[:] = [
            name for name in dir_names if not (root_path / name).is_symlink()
        ]
        for name in dir_names:
            current.append((root_path / name).relative_to(dsh_home))
        for name in file_names:
            current.append((root_path / name).relative_to(dsh_home))
    for relative in sorted(
        (path for path in current if path not in existing_paths),
        key=lambda path: len(path.parts),
        reverse=True,
    ):
        target = dsh_home / relative
        try:
            if target.is_symlink() or target.is_file():
                target.unlink()
            elif target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
        except OSError:
            continue


def _ensure_harness_home_dir(path: Path, *, replace_non_dir: bool) -> None:
    """Ensure a Harness home directory is a real 0700 directory.

    Symlinks are never followed: ``tmp``/``.cache`` symlinks or other
    non-directory entries are unlinked as entries only (never their targets)
    before creating a real directory. The Harness home root itself must already
    be a real directory (or missing) and is never replaced when it is a symlink
    or another non-directory entry.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        info = None
    if info is not None:
        if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
            path.chmod(0o700)
            return
        if not replace_non_dir:
            raise OSError("The Harness home path is not a real directory.")
        path.unlink()
    path.mkdir(mode=0o700, exist_ok=False)
    path.chmod(0o700)


def _prepare_planning_home(home: Path, workspace: Path) -> Path | None:
    """Enter the workspace using an external disposable Harness home."""
    try:
        _ensure_harness_home_dir(home, replace_non_dir=False)
        _ensure_harness_home_dir(home / "tmp", replace_non_dir=True)
        _ensure_harness_home_dir(home / ".cache", replace_non_dir=True)
        os.chdir(workspace)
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
    return home


def _prepare_workspace(workspace: Path) -> Path | None:
    """Enter the session workspace and ensure its Harness home directories."""
    dsh_home = workspace / ".dsh-home"
    try:
        os.chdir(workspace)
        _ensure_harness_home_dir(dsh_home, replace_non_dir=False)
        _ensure_harness_home_dir(dsh_home / "tmp", replace_non_dir=True)
        _ensure_harness_home_dir(dsh_home / ".cache", replace_non_dir=True)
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


class _PlanningGuardUnavailableError(RuntimeError):
    """Raised when the mandatory planning guard cannot be installed/verified."""


def _create_harness(
    config: ChildConfig,
    dsh_home: Path,
    workspace: Path,
    patch_paths: tuple[Path, ...],
    *,
    guard_nonce: str | None = None,
) -> DeepSeekHarness:
    """Construct one Harness instance with the requested Cordis patches."""
    patches = tuple(str(path) for path in patch_paths)
    harness_env: dict[str, str] = {
        "DSH_HOME": str(dsh_home),
        "ATOMS_TURN_MODE": config.turn_kind,
    }
    if config.turn_kind == "planning":
        harness_env["ATOMS_PLANNING_GUARD_NONCE"] = guard_nonce or ""
    return DeepSeekHarness(
        dsh_home=str(dsh_home),
        cwd=str(workspace),
        provider="deepseek-official",
        model=config.model,
        base_url=config.gateway_base_url,
        api_key=config.gateway_token,
        env=harness_env,
        patches=patches,
    )


def _wait_for_guard_ready(
    subscription: Any,
    nonce: str,
    timeout_seconds: float = 5.0,
) -> bool:
    """Verify the trusted guard plugin emitted its readiness handshake."""
    if subscription is None:
        return False
    deadline = time.monotonic() + timeout_seconds
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        try:
            notification = subscription.next(
                timeout_seconds=min(remaining, 0.2),
            )
        except TimeoutError:
            continue
        payload = notification.payload
        if not isinstance(payload, dict):
            continue
        allowlist = payload.get("allowlist")
        if (
            payload.get("nonce") == nonce
            and payload.get("version") == 1
            and allowlist == list(GUARD_PLANNING_ALLOWLIST)
        ):
            return True


def _start_harness(
    config: ChildConfig,
    dsh_home: Path,
    workspace: Path,
    patch_path: Path | None,
    closer: _HarnessCloser,
    *,
    extra_patch_paths: tuple[Path, ...] = (),
    verify_guard: bool = False,
    guard_nonce: str | None = None,
) -> Any:
    """Create and start one Harness runtime, closing a failed instance."""
    patch_paths = tuple(
        path for path in (patch_path, *extra_patch_paths) if path is not None
    )
    harness = _create_harness(
        config,
        dsh_home,
        workspace,
        patch_paths,
        guard_nonce=guard_nonce,
    )
    closer.set_harness(harness)
    guard_subscription: Any = None
    try:
        if verify_guard:
            client = getattr(harness, "client", None)
            if client is not None and hasattr(
                client,
                "subscribe_notifications",
            ):
                guard_subscription = client.subscribe_notifications(
                    lambda notification: notification.method == "atoms.planning_guard",
                )
            if guard_subscription is None:
                raise _PlanningGuardUnavailableError(
                    "planning guard readiness channel is unavailable",
                )
        harness.start()
        if verify_guard and not _wait_for_guard_ready(
            guard_subscription,
            guard_nonce or "",
        ):
            raise _PlanningGuardUnavailableError(
                "planning guard plugin did not report readiness",
            )
    except BaseException:
        closer.clear_harness(harness)
        with contextlib.suppress(Exception):
            harness.close()
        raise
    finally:
        if guard_subscription is not None:
            guard_subscription.close()
    return harness


def _planning_guard_failure_line() -> dict[str, object]:
    """Return the fail-closed planning guard unavailable result line."""
    return {
        "type": "result",
        "outcome": "error",
        "code": "planning_guard_unavailable",
        "message": PLANNING_GUARD_UNAVAILABLE_MESSAGE,
    }


def _optional_patch_combos(
    plan_patch_path: Path | None,
    progress_patch_path: Path | None,
    context_guard_patch_path: Path | None = None,
) -> list[tuple[Path, ...]]:
    """Return optional plugin patch combinations from fullest to none.

    The context guard is attempted first with the fullest combination and is
    the first optional patch dropped on startup failure, so a guard runtime
    incompatibility falls back to the remaining control-tool plugins (or none)
    without ever dropping the mandatory planning guard.
    """
    combos: list[tuple[Path, ...]] = []
    if plan_patch_path is not None and progress_patch_path is not None:
        combos.append((plan_patch_path, progress_patch_path))
    if plan_patch_path is not None:
        combos.append((plan_patch_path,))
    if progress_patch_path is not None:
        combos.append((progress_patch_path,))
    combos.append(())
    if context_guard_patch_path is None:
        return combos
    full = combos[0]
    with_guard = (context_guard_patch_path, *full)
    return [with_guard, *combos]


def _emit_mapper_flush(activity_mapper: HarnessActivityMapper | None) -> None:
    """Emit any streamed assistant text held back by the path sanitizer."""
    if activity_mapper is None:
        return
    try:
        lines = activity_mapper.flush_deltas()
    except Exception:
        return
    for line in lines:
        emit_line(line)


def _run_harness_attempts(  # noqa: C901, PLR0912, PLR0915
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
    plan_patch_path: Path | None = None,
    owns_plan_patch: bool = False,
    context_guard_patch_path: Path | None = None,
    owns_context_guard_patch: bool = False,
    guard_patch_path: Path | None = None,
    owns_guard_patch: bool = False,
    guard_nonce: str | None = None,
    activity_mapper: HarnessActivityMapper | None = None,
    assistant_path_sanitizer: AssistantPathSanitizer | None = None,
) -> dict[str, object]:
    """Run one turn, retrying without optional plugin patches on startup failure.

    Planning turns always keep the mandatory planning guard patch in every
    attempt. If the guard cannot be resolved, installed, or verified, the turn
    fails closed with ``planning_guard_unavailable`` before any model/tool run.
    Optional report_progress/propose_plan/context_guard patches are retried
    without them and never disable the guard.
    """
    planning = config.turn_kind == "planning"
    final_line: dict[str, object] = {
        "type": "result",
        "outcome": "error",
        "code": "internal_error",
        "message": "The agent turn failed.",
    }
    try:
        if planning and guard_patch_path is None:
            done_event.set()
            return _planning_guard_failure_line()
        planning_nonce = guard_nonce or uuid.uuid4().hex
        optional_combos = _optional_patch_combos(
            plan_patch_path,
            patch_path,
            context_guard_patch_path,
        )
        for optional_paths in optional_combos:
            if cancel_event.is_set():
                done_event.set()
                final_line = {"type": "result", "outcome": "cancelled"}
                break
            primary_patch: Path | None
            extra_patches: tuple[Path, ...]
            if planning:
                primary_patch = guard_patch_path
                extra_patches = optional_paths
            else:
                primary_patch = optional_paths[0] if optional_paths else None
                extra_patches = optional_paths[1:] if optional_paths else ()
            try:
                if planning or extra_patches:
                    harness = _start_harness(
                        config,
                        dsh_home,
                        workspace,
                        primary_patch,
                        closer,
                        extra_patch_paths=extra_patches,
                        verify_guard=planning,
                        guard_nonce=planning_nonce if planning else None,
                    )
                else:
                    harness = _start_harness(
                        config,
                        dsh_home,
                        workspace,
                        primary_patch,
                        closer,
                    )
            except _PlanningGuardUnavailableError:
                done_event.set()
                final_line = _planning_guard_failure_line()
                break
            except BaseException as exc:
                if optional_paths and not cancel_event.is_set():
                    logging.getLogger(__name__).warning(
                        "Optional worker plugin runtime startup failed; "
                        "retrying without it",
                    )
                    _emit_mapper_flush(activity_mapper)
                    continue
                done_event.set()
                if cancel_event.is_set():
                    final_line = {"type": "result", "outcome": "cancelled"}
                elif planning:
                    final_line = _planning_guard_failure_line()
                else:
                    final_line = result_from_exception(exc, secrets=secrets)
                break
            try:
                session = _select_session(harness, dsh_home, config.session_id)
                result = session.run(
                    build_harness_prompt(
                        config.prompt,
                        turn_kind=config.turn_kind,
                    ),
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
                        assistant_path_sanitizer=assistant_path_sanitizer,
                    )
            except BaseException as exc:
                done_event.set()
                if cancel_event.is_set():
                    final_line = {"type": "result", "outcome": "cancelled"}
                elif isinstance(exc, _PlanningGuardUnavailableError):
                    final_line = _planning_guard_failure_line()
                else:
                    final_line = result_from_exception(exc, secrets=secrets)
            break
    finally:
        done_event.set()
        _emit_mapper_flush(activity_mapper)
        closer.close()
        if owns_patch:
            cleanup_progress_patch(patch_path)
        if owns_plan_patch:
            cleanup_plan_patch(plan_patch_path)
        if owns_context_guard_patch:
            cleanup_context_guard_patch(context_guard_patch_path)
        if owns_guard_patch:
            cleanup_planning_guard_patch(guard_patch_path)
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


def _run_child(config: ChildConfig) -> int:  # noqa: C901, PLR0912, PLR0915
    """Run one Harness turn from the start configuration and emit results."""
    workspace = config.workspace_path
    turn_kind = config.turn_kind
    guard_patch: Path | None = None
    owns_guard = False
    plan_patch: Path | None = None
    owns_plan = False
    progress_patch: Path | None = None
    owns_progress = False
    context_guard_patch: Path | None = None
    owns_context_guard = False
    dsh_home: Path | None = None
    effective_tmp_max = config.harness_tmp_max_bytes or settings.harness_tmp_max_bytes
    effective_durable_max = (
        config.harness_durable_state_max_bytes
        or settings.harness_durable_state_max_bytes
    )
    try:
        if turn_kind == "planning":
            resolved_guard = resolve_planning_guard_patch(
                config.planning_guard_patch_path,
                workspace_path=workspace,
            )
            if resolved_guard is None:
                emit_line(_planning_guard_failure_line())
                return 0
            guard_patch, owns_guard = resolved_guard
        resolved_plan = resolve_plan_patch(
            config.plan_patch_path,
            workspace_path=workspace,
        )
        if resolved_plan is not None:
            plan_patch, owns_plan = resolved_plan
        resolved_progress = resolve_progress_patch(
            config.progress_patch_path,
            workspace_path=workspace,
        )
        if resolved_progress is not None:
            progress_patch, owns_progress = resolved_progress
        resolved_context_guard = resolve_context_guard_patch(
            config.context_guard_patch_path,
            workspace_path=workspace,
        )
        if resolved_context_guard is not None:
            context_guard_patch, owns_context_guard = resolved_context_guard

        planning_home = config.planning_home_path if turn_kind == "planning" else None
        if planning_home is not None:
            dsh_home = _prepare_planning_home(planning_home, workspace)
        else:
            home_existed, existing_home_paths = _snapshot_workspace_home(workspace)
            dsh_home = _prepare_workspace(workspace)
        if dsh_home is None:
            return 0
        with contextlib.suppress(Exception):
            if turn_kind == "planning":
                cleanup_harness_tmp(dsh_home, max_bytes=effective_tmp_max)
            else:
                clean_dsh_home_for_turn(
                    dsh_home,
                    session_id=config.session_id,
                    turn_id=config.turn_id,
                    max_tmp_bytes=effective_tmp_max,
                    max_durable_state_bytes=effective_durable_max,
                )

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
            turn_kind=turn_kind,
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

        final_line = _run_harness_attempts(
            config=config,
            dsh_home=dsh_home,
            workspace=workspace,
            closer=closer,
            cancel_event=cancel_event,
            done_event=done_event,
            on_notification=on_notification,
            secrets=secrets,
            patch_path=progress_patch,
            owns_patch=owns_progress,
            plan_patch_path=plan_patch,
            owns_plan_patch=owns_plan,
            context_guard_patch_path=context_guard_patch,
            owns_context_guard_patch=owns_context_guard,
            guard_patch_path=guard_patch,
            owns_guard_patch=owns_guard,
            guard_nonce=config.guard_nonce,
            activity_mapper=activity_mapper,
            assistant_path_sanitizer=activity_mapper.assistant_sanitizer,
        )
        if (
            turn_kind == "planning"
            and planning_home is None
            and final_line.get("code") == "planning_guard_unavailable"
        ):
            _cleanup_planning_workspace_home(
                workspace,
                home_existed,
                existing_home_paths,
            )
        if dsh_home is not None:
            with contextlib.suppress(Exception):
                cleanup_harness_tmp(dsh_home, max_bytes=effective_tmp_max)
        # Close the Harness runtime before emitting the terminal line so the
        # child exits immediately after result handoff and the supervisor never
        # has to retain active tracking on normal completion.
        emit_line(final_line)
        return 0
    finally:
        if dsh_home is not None:
            with contextlib.suppress(Exception):
                cleanup_harness_tmp(dsh_home, max_bytes=effective_tmp_max)
        if owns_guard:
            cleanup_planning_guard_patch(guard_patch)
        if owns_plan:
            cleanup_plan_patch(plan_patch)
        if owns_context_guard:
            cleanup_context_guard_patch(context_guard_patch)
        if owns_progress:
            cleanup_progress_patch(progress_patch)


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
