"""Generation engine interface and the internal worker HTTP client engine."""

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from atoms_backend.errors import ErrorCode
from atoms_backend.services.activity_sanitize import (
    has_unpaired_surrogate,
    valid_step,
)
from atoms_backend.settings import settings

ALLOWED_ENGINE_ERROR_CODES = frozenset(
    {
        "agent_error",
        "model_error",
        "timeout",
        "internal_error",
        "plan_missing",
        "planning_guard_unavailable",
        "session_token_limit_reached",
        "user_token_limit_reached",
    },
)


@dataclass(slots=True)
class TurnRequest:
    """Data needed by an engine to execute one generation turn."""

    session_id: str
    turn_id: str
    prompt: str
    turn_kind: str = "planning"


@dataclass(slots=True)
class EngineDelta:
    """A transient streamed assistant text chunk."""

    text: str


@dataclass(slots=True)
class EngineThinkingDelta:
    """A transient streamed reasoning text chunk for one Harness step."""

    step: int
    text: str


@dataclass(slots=True)
class EngineThinkingEnd:
    """Marks the end of a step's reasoning segment."""

    step: int


@dataclass(slots=True)
class EngineToolCall:
    """A transient tool dispatch for one Harness step."""

    step: int
    call_id: str
    name: str
    arguments: str


@dataclass(slots=True)
class EngineToolResult:
    """A transient tool settlement paired by call_id with an earlier call."""

    step: int
    call_id: str
    name: str
    is_error: bool
    summary: str


@dataclass(slots=True)
class EngineProgress:
    """A raw progress update reported by the worker control tool."""

    stage: str
    title: str
    detail: str | None = None
    plan: list[dict[str, str]] = field(default_factory=list)


@dataclass(slots=True)
class EnginePlan:
    """A raw plan proposal reported by the worker control tool."""

    title: str
    summary: str
    steps: list[dict[str, object]] = field(default_factory=list)


@dataclass(slots=True)
class EngineCompleted:
    """The turn completed with authoritative final assistant text."""

    final_text: str


@dataclass(slots=True)
class EngineCancelled:
    """The turn was cancelled before or during generation."""


@dataclass(slots=True)
class EngineError:
    """The turn failed with a contract error code and safe message."""

    code: str
    message: str


EngineActivity = (
    EngineThinkingDelta | EngineThinkingEnd | EngineToolCall | EngineToolResult
)
EngineEvent = (
    EngineDelta
    | EngineActivity
    | EngineProgress
    | EnginePlan
    | EngineCompleted
    | EngineCancelled
    | EngineError
)


@dataclass(frozen=True, slots=True)
class _SkippedLine:
    """Marker for a malformed recognized activity line that is ignored."""


_SKIPPED_LINE = _SkippedLine()


class TurnEngine(Protocol):
    """Interface implemented by the real worker engine and test fakes."""

    def run_turn(self, request: TurnRequest) -> AsyncIterator[EngineEvent]:
        """Yield streamed deltas followed by exactly one terminal event."""
        ...

    async def cancel(self, turn_id: str) -> None:
        """Best-effort cancellation of an in-flight turn."""
        ...


class WorkerTurnEngine:
    """Engine that executes turns through the worker's internal HTTP API."""

    def __init__(
        self,
        *,
        base_url: str | None = None,
        token: str | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url
        self._token = token
        self._http_client = http_client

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

    def _headers(self, *, accept: str | None = None) -> dict[str, str]:
        """Build internal authentication headers without logging the token."""
        headers = {"Authorization": f"Bearer {self.internal_token}"}
        if accept is not None:
            headers["Accept"] = accept
        return headers

    async def run_turn(self, request: TurnRequest) -> AsyncIterator[EngineEvent]:
        """Stream a turn from the worker and map NDJSON events to engine events."""
        client = self._http_client
        owns_client = client is None
        if client is None:
            client = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0),
                trust_env=False,
            )
        url = f"{self.base_url}/internal/worker/turns"
        payload = {
            "session_id": request.session_id,
            "turn_id": request.turn_id,
            "prompt": request.prompt,
            "turn_kind": request.turn_kind,
        }
        try:
            async with client.stream(
                "POST",
                url,
                json=payload,
                headers=self._headers(accept="application/x-ndjson"),
            ) as response:
                if response.status_code != 200:
                    await response.aread()
                    yield EngineError(
                        ErrorCode.INTERNAL_ERROR.value,
                        "The generation worker rejected the turn.",
                    )
                    return
                async for event in self._iter_events(response):
                    yield event
        except httpx.TimeoutException:
            yield EngineError("timeout", "The generation timed out.")
        except httpx.HTTPError:
            yield EngineError(
                ErrorCode.INTERNAL_ERROR.value,
                "The generation worker is unavailable.",
            )
        finally:
            if owns_client:
                await client.aclose()

    async def _iter_events(
        self,
        response: httpx.Response,
    ) -> AsyncIterator[EngineEvent]:
        """Yield events from a worker NDJSON response until a terminal event."""
        async for line in response.aiter_lines():
            if not line.strip():
                continue
            event = self._parse_line(line)
            if isinstance(event, _SkippedLine):
                continue
            if event is None:
                yield EngineError(
                    ErrorCode.INTERNAL_ERROR.value,
                    "The generation worker sent an invalid response.",
                )
                return
            yield event
            if isinstance(event, (EngineCompleted, EngineCancelled, EngineError)):
                return
        yield EngineError(
            ErrorCode.INTERNAL_ERROR.value,
            "The generation worker ended the turn without a result.",
        )

    async def cancel(self, turn_id: str) -> None:
        """Ask the worker to cancel an in-flight turn, ignoring transport failures."""
        client = self._http_client
        owns_client = client is None
        if client is None:
            client = httpx.AsyncClient(timeout=httpx.Timeout(5.0), trust_env=False)
        url = f"{self.base_url}/internal/worker/turns/{turn_id}/cancel"
        try:
            await client.post(url, headers=self._headers())
        except httpx.HTTPError:
            pass
        finally:
            if owns_client:
                await client.aclose()

    @staticmethod
    def _parse_line(line: str) -> EngineEvent | _SkippedLine | None:
        """Parse one worker NDJSON line into an engine event.

        Malformed recognized activity lines return ``_SKIPPED_LINE`` so they
        are tolerated without failing the turn. Unknown frame types and
        malformed delta/result lines still return ``None`` (invalid response).
        """
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(data, dict):
            return None
        frame_type = data.get("type")
        if frame_type == "delta":
            text = data.get("text")
            return EngineDelta(text) if isinstance(text, str) and text else None
        activity_parsers: dict[
            str,
            Callable[[dict[str, object]], EngineEvent | _SkippedLine],
        ] = {
            "thinking_delta": WorkerTurnEngine._parse_thinking_delta,
            "thinking_end": WorkerTurnEngine._parse_thinking_end,
            "tool_call": WorkerTurnEngine._parse_tool_call,
            "tool_result": WorkerTurnEngine._parse_tool_result,
            "progress": WorkerTurnEngine._parse_progress,
            "plan": WorkerTurnEngine._parse_plan,
        }
        parser = (
            activity_parsers.get(frame_type) if isinstance(frame_type, str) else None
        )
        if parser is not None:
            return parser(data)
        if frame_type == "result":
            return WorkerTurnEngine._parse_result(data)
        return None

    @staticmethod
    def _parse_thinking_delta(
        data: dict[str, object],
    ) -> EngineThinkingDelta | _SkippedLine:
        """Parse one thinking_delta line strictly, skipping malformed lines."""
        step = valid_step(data.get("step"))
        text = data.get("text")
        if step is None or not isinstance(text, str) or not text:
            return _SKIPPED_LINE
        return EngineThinkingDelta(step=step, text=text)

    @staticmethod
    def _parse_thinking_end(
        data: dict[str, object],
    ) -> EngineThinkingEnd | _SkippedLine:
        """Parse one thinking_end line strictly, skipping malformed lines."""
        step = valid_step(data.get("step"))
        if step is None:
            return _SKIPPED_LINE
        return EngineThinkingEnd(step=step)

    @staticmethod
    def _parse_tool_call(
        data: dict[str, object],
    ) -> EngineToolCall | _SkippedLine:
        """Parse one tool_call line strictly, skipping malformed lines."""
        step = valid_step(data.get("step"))
        call_id = data.get("call_id")
        name = data.get("name")
        arguments = data.get("arguments")
        if (
            step is None
            or not isinstance(call_id, str)
            or not call_id.strip()
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(arguments, str)
        ):
            return _SKIPPED_LINE
        return EngineToolCall(
            step=step,
            call_id=call_id,
            name=name,
            arguments=arguments,
        )

    @staticmethod
    def _parse_tool_result(
        data: dict[str, object],
    ) -> EngineToolResult | _SkippedLine:
        """Parse one tool_result line strictly, skipping malformed lines."""
        step = valid_step(data.get("step"))
        call_id = data.get("call_id")
        name = data.get("name")
        is_error = data.get("is_error")
        summary = data.get("summary")
        if (
            step is None
            or not isinstance(call_id, str)
            or not call_id.strip()
            or not isinstance(name, str)
            or not name.strip()
            or not isinstance(is_error, bool)
            or not isinstance(summary, str)
        ):
            return _SKIPPED_LINE
        return EngineToolResult(
            step=step,
            call_id=call_id,
            name=name,
            is_error=is_error,
            summary=summary,
        )

    @staticmethod
    def _parse_progress(  # noqa: PLR0911
        data: dict[str, object],
    ) -> EngineProgress | _SkippedLine:
        """Parse one progress line strictly, skipping malformed lines."""
        stage = data.get("stage")
        title = data.get("title")
        detail = data.get("detail")
        raw_plan = data.get("plan")
        if (
            not isinstance(stage, str)
            or not isinstance(title, str)
            or (detail is not None and not isinstance(detail, str))
        ):
            return _SKIPPED_LINE
        if (
            has_unpaired_surrogate(stage)
            or has_unpaired_surrogate(title)
            or (isinstance(detail, str) and has_unpaired_surrogate(detail))
        ):
            return _SKIPPED_LINE
        plan: list[dict[str, str]] = []
        if raw_plan is not None:
            if not isinstance(raw_plan, list):
                return _SKIPPED_LINE
            for entry in raw_plan:
                if not isinstance(entry, dict):
                    return _SKIPPED_LINE
                item_id = entry.get("id")
                label = entry.get("label")
                status = entry.get("status")
                if (
                    not isinstance(item_id, str)
                    or not isinstance(label, str)
                    or not isinstance(status, str)
                ):
                    return _SKIPPED_LINE
                if (
                    has_unpaired_surrogate(item_id)
                    or has_unpaired_surrogate(label)
                    or has_unpaired_surrogate(status)
                ):
                    return _SKIPPED_LINE
                plan.append(
                    {"id": item_id, "label": label, "status": status},
                )
        return EngineProgress(
            stage=stage,
            title=title,
            detail=detail,
            plan=plan,
        )

    @staticmethod
    def _parse_plan(data: dict[str, object]) -> EnginePlan | _SkippedLine:
        """Parse one plan line strictly, skipping malformed lines."""
        title = data.get("title")
        summary = data.get("summary")
        raw_steps = data.get("steps")
        if (
            not isinstance(title, str)
            or not isinstance(summary, str)
            or not isinstance(raw_steps, list)
        ):
            return _SKIPPED_LINE
        if has_unpaired_surrogate(title) or has_unpaired_surrogate(summary):
            return _SKIPPED_LINE
        steps: list[dict[str, object]] = []
        for entry in raw_steps:
            if not isinstance(entry, dict):
                return _SKIPPED_LINE
            step_id = entry.get("id")
            step_title = entry.get("title")
            detail = entry.get("detail")
            if (
                not isinstance(step_id, str)
                or not isinstance(step_title, str)
                or (detail is not None and not isinstance(detail, str))
            ):
                return _SKIPPED_LINE
            if (
                has_unpaired_surrogate(step_id)
                or has_unpaired_surrogate(step_title)
                or (isinstance(detail, str) and has_unpaired_surrogate(detail))
            ):
                return _SKIPPED_LINE
            steps.append(
                {"id": step_id, "title": step_title, "detail": detail},
            )
        return EnginePlan(title=title, summary=summary, steps=steps)

    @staticmethod
    def _parse_result(data: dict[str, object]) -> EngineEvent | None:
        """Parse a worker result frame into a terminal engine event."""
        outcome = data.get("outcome")
        if outcome == "completed":
            final_text = data.get("final_text")
            return EngineCompleted(final_text if isinstance(final_text, str) else "")
        if outcome == "cancelled":
            return EngineCancelled()
        if outcome == "error":
            code = data.get("code")
            message = data.get("message")
            safe_code = (
                code
                if isinstance(code, str) and code in ALLOWED_ENGINE_ERROR_CODES
                else ErrorCode.INTERNAL_ERROR.value
            )
            safe_message = (
                message.strip()[:500]
                if isinstance(message, str) and message.strip()
                else "The agent turn failed."
            )
            return EngineError(safe_code, safe_message)
        return None
