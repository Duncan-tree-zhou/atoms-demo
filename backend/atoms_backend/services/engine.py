"""Generation engine interface and the internal worker HTTP client engine."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol

import httpx

from atoms_backend.errors import ErrorCode
from atoms_backend.settings import settings

ALLOWED_ENGINE_ERROR_CODES = frozenset(
    {"agent_error", "model_error", "timeout", "internal_error"},
)


@dataclass(slots=True)
class TurnRequest:
    """Data needed by an engine to execute one generation turn."""

    session_id: str
    turn_id: str
    prompt: str


@dataclass(slots=True)
class EngineDelta:
    """A transient streamed assistant text chunk."""

    text: str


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


EngineEvent = EngineDelta | EngineCompleted | EngineCancelled | EngineError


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
            if event is None:
                yield EngineError(
                    ErrorCode.INTERNAL_ERROR.value,
                    "The generation worker sent an invalid response.",
                )
                return
            yield event
            if not isinstance(event, EngineDelta):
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
    def _parse_line(line: str) -> EngineEvent | None:
        """Parse one worker NDJSON line into an engine event."""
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
        if frame_type != "result":
            return None
        return WorkerTurnEngine._parse_result(data)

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
