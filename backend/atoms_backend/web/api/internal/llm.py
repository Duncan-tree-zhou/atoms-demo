"""Internal OpenAI/Anthropic-compatible model gateway used only by the worker."""

import asyncio
import codecs
import contextlib
import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from atoms_backend.constants import (
    MODEL_PROVIDER_DEEPSEEK,
    SESSION_TOKEN_LIMIT_MESSAGE,
    SESSION_TOKEN_LIMIT_TOKENS,
    USER_TOKEN_LIMIT_MESSAGE,
)
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.internal_auth import (
    extract_internal_token_from_headers,
    tokens_match,
)
from atoms_backend.services.session_limit import SessionGatewayLimiter
from atoms_backend.services.usage import (
    TokenUsage,
    get_session_owner_token_budget,
    get_session_total_tokens,
    merge_usage_fields,
    normalize_usage,
    schedule_usage_persistence,
)
from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    parse_session_id,
)
from atoms_backend.settings import settings

logger = logging.getLogger(__name__)

router = APIRouter()

_HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    },
)
_DROP_REQUEST_HEADERS = (
    frozenset(
        {
            "host",
            "content-length",
            "x-api-key",
            "x-internal-token",
            "authorization",
            "connection",
        },
    )
    | _HOP_BY_HOP_HEADERS
)
_DROP_RESPONSE_HEADERS = (
    frozenset(
        {
            "content-length",
            "content-encoding",
            "transfer-encoding",
            "connection",
            "keep-alive",
        },
    )
    | _HOP_BY_HOP_HEADERS
)
_MAX_SSE_EVENT_CHARS = 4 * 1024 * 1024
_MAX_JSON_RESPONSE_BYTES = 16 * 1024 * 1024
_MAX_SSE_LINE_CHARS = 4 * 1024 * 1024


def extract_internal_token(request: Request) -> str | None:
    """Extract the worker token from supported internal auth headers."""
    return extract_internal_token_from_headers(request.headers.items())


def require_worker_token(request: Request) -> None:
    """Require the worker-scoped gateway token, failing closed when unset."""
    provided = extract_internal_token(request)
    if not tokens_match(provided, settings.worker_token):
        raise ApiError(
            401,
            ErrorCode.UNAUTHORIZED,
            "Invalid or missing internal token.",
        )


def _parse_session_id_or_400(raw_session_id: str) -> str:
    """Validate a canonical lowercase session UUID path segment."""
    try:
        parsed = parse_session_id(raw_session_id)
    except InvalidSessionIdError as exc:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "session_id must be a valid UUID.",
        ) from exc
    canonical = str(parsed)
    if canonical != raw_session_id:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "session_id must be a valid UUID.",
        )
    return canonical


def _real_api_key() -> str:
    """Return the real provider key or fail closed when it is not configured."""
    key = settings.deepseek_api_key
    if not key:
        raise ApiError(
            503,
            ErrorCode.MODEL_GATEWAY_NOT_CONFIGURED,
            "Model gateway is not configured.",
        )
    return key


def _filtered_request_headers(request: Request) -> dict[str, str]:
    """Copy client headers while stripping credentials and hop-by-hop headers."""
    headers: dict[str, str] = {}
    for name, value in request.headers.items():
        lower = name.lower()
        if lower in _DROP_REQUEST_HEADERS:
            continue
        headers[name] = value
    return headers


def _filtered_response_headers(response: httpx.Response) -> dict[str, str]:
    """Copy upstream headers while stripping framing and encoding headers."""
    headers: dict[str, str] = {}
    for name, value in response.headers.items():
        if name.lower() in _DROP_RESPONSE_HEADERS or name.lower() == "content-type":
            continue
        headers[name] = value
    return headers


class _UsageStreamAccumulator:
    """Accumulate provider usage from Anthropic/OpenAI-compatible SSE events."""

    def __init__(self) -> None:
        self._fields: dict[str, Any] = {}
        self._saw_message_stop = False
        self._saw_done = False
        self._stream_error = False

    def handle_event(self, event_name: str | None, data: str) -> None:  # noqa: C901, PLR0911
        """Process one dispatched SSE event's event name and data text."""
        stripped = data.strip()
        if not stripped:
            return
        if stripped == "[DONE]":
            self._saw_done = True
            return
        if event_name is not None and event_name.strip().lower() == "error":
            self._stream_error = True
            return
        try:
            payload: Any = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return
        if not isinstance(payload, dict):
            return
        event_type = payload.get("type")
        if event_type is None and event_name is not None:
            event_type = event_name.strip().lower()
        if event_type == "error" or payload.get("error") is not None:
            self._stream_error = True
            return
        if event_type == "message_start":
            message = payload.get("message")
            if isinstance(message, dict):
                merge_usage_fields(self._fields, message.get("usage"))
            return
        if event_type == "message_delta":
            merge_usage_fields(self._fields, payload.get("usage"))
            return
        if event_type == "message_stop":
            self._saw_message_stop = True
            return
        if "usage" in payload:
            merge_usage_fields(self._fields, payload.get("usage"))

    def finish(self) -> TokenUsage | None:
        """Return normalized usage only for a completed, non-error stream."""
        if self._stream_error:
            return None
        if not (self._saw_message_stop or self._saw_done):
            return None
        return normalize_usage(self._fields)


class _SSEParser:
    """Incremental SSE framing parser resilient to arbitrary chunk splits."""

    def __init__(self, accumulator: _UsageStreamAccumulator) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._accumulator = accumulator
        self._buffer = ""
        self._event_name: str | None = None
        self._data_lines: list[str] = []
        self._data_length = 0
        self._event_overflow = False
        self._dropping_line = False
        self._disabled = False

    def feed(self, chunk: bytes) -> None:
        """Feed response bytes without ever raising into the proxy stream."""
        if self._disabled or not chunk:
            return
        try:
            text = self._decoder.decode(chunk, final=False)
            self._feed_text(text)
        except Exception:
            self._disabled = True

    def finish(self) -> None:
        """Flush incremental decoder, final pending line, and pending event."""
        if self._disabled:
            return
        try:
            tail = self._decoder.decode(b"", final=True)
            if tail:
                self._feed_text(tail)
            if self._dropping_line:
                self._dropping_line = False
                self._buffer = ""
                self._reset_event()
            elif self._buffer:
                line = self._buffer
                self._buffer = ""
                if line.endswith("\r"):
                    line = line[:-1]
                self._process_line(line)
            self._dispatch()
        except Exception:
            return

    def _feed_text(self, text: str) -> None:
        """Split decoded text into SSE lines with bounded buffering."""
        if not text:
            return
        if self._dropping_line:
            newline = text.find("\n")
            if newline < 0:
                return
            text = text[newline + 1 :]
            self._dropping_line = False
            self._event_overflow = True
            self._reset_event()
        self._buffer += text
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            if line.endswith("\r"):
                line = line[:-1]
            self._process_line(line)
        if len(self._buffer) > _MAX_SSE_LINE_CHARS:
            self._buffer = ""
            self._dropping_line = True
            self._event_overflow = True
            self._reset_event()

    def _reset_event(self) -> None:
        """Clear the pending SSE event fields."""
        self._event_name = None
        self._data_lines = []
        self._data_length = 0

    def _process_line(self, line: str) -> None:
        """Process one SSE line according to the framing rules."""
        if self._event_overflow:
            if line == "":
                self._event_overflow = False
                self._reset_event()
            return
        if line == "":
            self._dispatch()
            return
        if line.startswith(":"):
            return
        field_name, separator, value = line.partition(":")
        if separator and value.startswith(" "):
            value = value[1:]
        if field_name == "event":
            self._event_name = value
        elif field_name == "data":
            self._data_length += len(value) + 1
            if self._data_length > _MAX_SSE_EVENT_CHARS:
                self._event_overflow = True
                self._data_lines = []
                return
            self._data_lines.append(value)

    def _dispatch(self) -> None:
        """Dispatch the pending SSE event, if any, then reset state."""
        if self._event_overflow:
            self._event_overflow = False
            self._reset_event()
            return
        event_name = self._event_name
        data = "\n".join(self._data_lines)
        had_event = bool(self._data_lines) or self._event_name is not None
        self._reset_event()
        if not had_event:
            return
        try:
            self._accumulator.handle_event(event_name, data)
        except Exception:
            return


class _JSONUsageAccumulator:
    """Bounded buffer for a non-streaming JSON response's usage object."""

    def __init__(self) -> None:
        self._buffer = bytearray()
        self._overflow = False

    def feed(self, chunk: bytes) -> None:
        """Accumulate response bytes up to the bounded cap."""
        if self._overflow or not chunk:
            return
        if len(self._buffer) + len(chunk) > _MAX_JSON_RESPONSE_BYTES:
            self._overflow = True
            self._buffer.clear()
            return
        self._buffer.extend(chunk)

    def finish(self) -> TokenUsage | None:
        """Parse the buffered JSON object and normalize its usage."""
        if self._overflow or not self._buffer:
            return None
        try:
            payload: Any = json.loads(bytes(self._buffer))
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return None
        if not isinstance(payload, dict) or payload.get("error") is not None:
            return None
        return normalize_usage(payload.get("usage"))


class _UsageCapture:
    """Best-effort usage capture tee for one successful upstream response."""

    def __init__(self, *, content_type: str | None, status_code: int) -> None:
        self._enabled = 200 <= status_code < 300
        self._finished = False
        self._sse_accumulator: _UsageStreamAccumulator | None = None
        self._sse_parser: _SSEParser | None = None
        self._json_accumulator: _JSONUsageAccumulator | None = None
        content_type_lower = (content_type or "").lower()
        if not self._enabled:
            return
        if "text/event-stream" in content_type_lower:
            self._sse_accumulator = _UsageStreamAccumulator()
            self._sse_parser = _SSEParser(self._sse_accumulator)
        else:
            self._json_accumulator = _JSONUsageAccumulator()

    def feed(self, chunk: bytes) -> None:
        """Tee response bytes into the parser without affecting pass-through."""
        if not self._enabled or self._finished or not chunk:
            return
        try:
            if self._sse_parser is not None:
                self._sse_parser.feed(chunk)
            elif self._json_accumulator is not None:
                self._json_accumulator.feed(chunk)
        except Exception:
            self._enabled = False

    def finish_completed(self) -> TokenUsage | None:
        """Return usage only after a normally-completed response stream."""
        if not self._enabled or self._finished:
            return None
        self._finished = True
        try:
            if self._sse_parser is not None and self._sse_accumulator is not None:
                self._sse_parser.finish()
                return self._sse_accumulator.finish()
            if self._json_accumulator is not None:
                return self._json_accumulator.finish()
        except Exception:
            return None
        return None


def _prepare_upstream_body(  # noqa: PLR0911
    body: bytes,
    *,
    session_id: str | None,
    stream_capture: bool,
) -> bytes:
    """Transparently request final usage for captured OpenAI-compatible streams."""
    if session_id is None or not stream_capture or not body:
        return body
    try:
        payload: Any = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return body
    if not isinstance(payload, dict) or payload.get("stream") is not True:
        return body
    stream_options = payload.get("stream_options")
    if isinstance(stream_options, dict):
        if stream_options.get("include_usage") is True:
            return body
        updated_options = dict(stream_options)
        updated_options["include_usage"] = True
    elif stream_options is None or "stream_options" not in payload:
        updated_options = {"include_usage": True}
    else:
        return body
    payload["stream_options"] = updated_options
    try:
        return json.dumps(
            payload,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    except (TypeError, ValueError):
        return body


def _session_gateway_limiter(request: Request) -> SessionGatewayLimiter:
    """Return the app's process-local per-session gateway limiter."""
    limiter = getattr(request.app.state, "session_gateway_limiter", None)
    if not isinstance(limiter, SessionGatewayLimiter):
        limiter = SessionGatewayLimiter()
        request.app.state.session_gateway_limiter = limiter
    return limiter


async def _enforce_session_token_limit(
    request: Request,
    session_id: str,
    limiter: SessionGatewayLimiter,
) -> tuple[int, str | None, int | None]:
    """Check fixed session cap + per-user lifetime cap and return accounting base.

    Returns ``(effective_session_total, owner_id_str, pre_call_db_owner_lifetime)``.
    When ``sessions.owner_id`` lookup returns ``None`` (no matching ``sessions``
    row, preserving isolated unknown-UUID gateway tests), the per-user cap check
    is skipped while DB connection/query failures still fail closed with 503.
    """
    factory = getattr(request.app.state, "db_session_factory", None)
    if factory is None:
        logger.error("Model gateway token-limit check unavailable")
        raise ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            "The model gateway is unavailable.",
        )
    parsed_session_id = uuid.UUID(session_id)
    try:
        async with factory() as db_session:
            recorded_total = await get_session_total_tokens(
                db_session,
                parsed_session_id,
            )
            owner_budget = await get_session_owner_token_budget(
                db_session,
                parsed_session_id,
            )
    except Exception as exc:
        logger.error("Model gateway token-limit check failed")
        raise ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            "The model gateway is unavailable.",
        ) from exc
    effective_total = limiter.effective_total(session_id, recorded_total)
    if effective_total >= SESSION_TOKEN_LIMIT_TOKENS:
        logger.warning(
            "Session token limit reached before model call: "
            "event=session_token_limit_blocked session_id=%s",
            session_id,
        )
        raise ApiError(
            409,
            ErrorCode.SESSION_TOKEN_LIMIT_REACHED,
            SESSION_TOKEN_LIMIT_MESSAGE,
            headers={"Cache-Control": "no-store"},
        )
    owner_id_str: str | None = None
    db_owner_lifetime: int | None = None
    if owner_budget is not None:
        owner_id, db_owner_lifetime, max_total_tokens = owner_budget
        owner_id_str = str(owner_id)
        effective_owner_total = limiter.effective_owner_total(
            owner_id_str,
            db_owner_lifetime,
        )
        if max_total_tokens is not None and effective_owner_total >= max_total_tokens:
            logger.warning(
                "User lifetime token limit reached before model call: "
                "event=user_token_limit_blocked session_id=%s owner_id=%s",
                session_id,
                owner_id_str,
            )
            raise ApiError(
                409,
                ErrorCode.USER_TOKEN_LIMIT_REACHED,
                USER_TOKEN_LIMIT_MESSAGE,
                headers={"Cache-Control": "no-store"},
            )
    return effective_total, owner_id_str, db_owner_lifetime


class _ReleasingStreamingResponse(StreamingResponse):
    """StreamingResponse that releases the session gate even on disconnect."""

    def __init__(
        self,
        content: AsyncIterator[bytes],
        *,
        on_close: Callable[[], None],
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        media_type: str | None = None,
    ) -> None:
        super().__init__(
            content,
            status_code=status_code,
            headers=headers,
            media_type=media_type,
        )
        self._on_close = on_close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Run the response and always invoke the idempotent cleanup callback."""
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._on_close()


async def _proxy(  # noqa: C901, PLR0915
    request: Request,
    *,
    method: str,
    upstream_url: str,
    provider_headers: Callable[[str], dict[str, str]],
    session_id: str | None = None,
    stream_capture: bool = False,
    enforce_token_limit: bool = False,
) -> StreamingResponse:
    """Forward a request to the provider with the real API key.

    Session-attributed model calls are serialized per session by an in-process
    asyncio lock held until the upstream response stream finishes and its
    provider-reported usage is added to the conservative in-memory floor. The
    next call's pre-check therefore sees at least the previous call's recorded
    usage even if the best-effort DB write is delayed or fails; the current
    response is never delayed waiting for that write.
    """
    limiter: SessionGatewayLimiter | None = None
    lock: asyncio.Lock | None = None
    usage_base_total: int | None = None
    owner_id_str: str | None = None
    db_owner_lifetime: int | None = None
    released = False

    def release_lock() -> None:
        nonlocal released
        if lock is not None and not released:
            released = True
            lock.release()

    if session_id is not None and enforce_token_limit:
        limiter = _session_gateway_limiter(request)
        lock = limiter.lock_for(session_id)
        await lock.acquire()
    try:
        if session_id is not None and enforce_token_limit and limiter is not None:
            (
                usage_base_total,
                owner_id_str,
                db_owner_lifetime,
            ) = await _enforce_session_token_limit(
                request,
                session_id,
                limiter,
            )
        api_key = _real_api_key()
        body = await request.body()
        upstream_body = _prepare_upstream_body(
            body,
            session_id=session_id,
            stream_capture=stream_capture,
        )
        headers = _filtered_request_headers(request)
        headers.update(provider_headers(api_key))

        transport: httpx.AsyncBaseTransport | None = getattr(
            request.app.state,
            "llm_transport",
            None,
        )
        client = httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(connect=10.0, read=None, write=30.0, pool=10.0),
            follow_redirects=False,
            trust_env=False,
        )
        try:
            upstream_request = client.build_request(
                method,
                upstream_url,
                headers=headers,
                content=upstream_body if upstream_body else None,
            )
            upstream_response = await client.send(upstream_request, stream=True)
        except httpx.HTTPError as exc:
            await client.aclose()
            raise ApiError(
                502,
                ErrorCode.UPSTREAM_UNAVAILABLE,
                "The model provider is unavailable.",
            ) from exc

        capture = _UsageCapture(
            content_type=upstream_response.headers.get("content-type"),
            status_code=upstream_response.status_code,
        )

        async def stream_body() -> AsyncIterator[bytes]:
            completed_normally = False
            try:
                async for chunk in upstream_response.aiter_bytes():
                    if chunk:
                        capture.feed(chunk)
                        yield chunk
                completed_normally = True
            finally:
                try:
                    usage = capture.finish_completed() if completed_normally else None
                    if usage is not None and session_id is not None:
                        call_tokens = usage.input_tokens + usage.output_tokens
                        if limiter is not None and usage_base_total is not None:
                            limiter.account_provider_usage(
                                session_id,
                                usage_base_total,
                                call_tokens,
                            )
                        if (
                            limiter is not None
                            and owner_id_str is not None
                            and db_owner_lifetime is not None
                        ):
                            limiter.account_owner_provider_usage(
                                owner_id_str,
                                db_owner_lifetime,
                                call_tokens,
                            )
                        with contextlib.suppress(Exception):
                            schedule_usage_persistence(
                                request.app,
                                session_id=session_id,
                                provider=MODEL_PROVIDER_DEEPSEEK,
                                usage=usage,
                            )
                finally:
                    try:
                        await upstream_response.aclose()
                    finally:
                        await client.aclose()

        response_headers = _filtered_response_headers(upstream_response)
        return _ReleasingStreamingResponse(
            stream_body(),
            on_close=release_lock,
            status_code=upstream_response.status_code,
            headers=response_headers,
            media_type=upstream_response.headers.get("content-type"),
        )
    except BaseException:
        release_lock()
        raise


@router.post("/v1/messages")
async def proxy_messages(
    request: Request,
    _: None = Depends(require_worker_token),
) -> StreamingResponse:
    """Proxy Anthropic-compatible Messages API requests with the real key."""
    return await _proxy(
        request,
        method="POST",
        upstream_url=settings.deepseek_messages_url,
        provider_headers=lambda api_key: {"x-api-key": api_key},
    )


@router.post("/sessions/{session_id}/v1/messages")
async def proxy_session_messages(
    session_id: str,
    request: Request,
    _: None = Depends(require_worker_token),
) -> StreamingResponse:
    """Proxy session-attributed Anthropic Messages API requests."""
    canonical_session_id = _parse_session_id_or_400(session_id)
    return await _proxy(
        request,
        method="POST",
        upstream_url=settings.deepseek_messages_url,
        provider_headers=lambda api_key: {"x-api-key": api_key},
        session_id=canonical_session_id,
        enforce_token_limit=True,
    )


@router.post("/v1/chat/completions")
async def proxy_chat_completions(
    request: Request,
    _: None = Depends(require_worker_token),
) -> StreamingResponse:
    """Proxy OpenAI-compatible chat completion requests with the real key."""
    return await _proxy(
        request,
        method="POST",
        upstream_url=settings.deepseek_chat_completions_url,
        provider_headers=lambda api_key: {"Authorization": f"Bearer {api_key}"},
    )


@router.post("/sessions/{session_id}/v1/chat/completions")
async def proxy_session_chat_completions(
    session_id: str,
    request: Request,
    _: None = Depends(require_worker_token),
) -> StreamingResponse:
    """Proxy session-attributed OpenAI-compatible chat completion requests."""
    canonical_session_id = _parse_session_id_or_400(session_id)
    return await _proxy(
        request,
        method="POST",
        upstream_url=settings.deepseek_chat_completions_url,
        provider_headers=lambda api_key: {"Authorization": f"Bearer {api_key}"},
        session_id=canonical_session_id,
        stream_capture=True,
        enforce_token_limit=True,
    )


@router.get("/v1/models")
async def proxy_models(
    request: Request,
    _: None = Depends(require_worker_token),
) -> StreamingResponse:
    """Proxy OpenAI-compatible model listing requests with the real key."""
    return await _proxy(
        request,
        method="GET",
        upstream_url=settings.deepseek_models_url,
        provider_headers=lambda api_key: {"Authorization": f"Bearer {api_key}"},
    )


@router.get("/sessions/{session_id}/v1/models")
async def proxy_session_models(
    session_id: str,
    request: Request,
    _: None = Depends(require_worker_token),
) -> StreamingResponse:
    """Proxy session-scoped model listing requests."""
    canonical_session_id = _parse_session_id_or_400(session_id)
    return await _proxy(
        request,
        method="GET",
        upstream_url=settings.deepseek_models_url,
        provider_headers=lambda api_key: {"Authorization": f"Bearer {api_key}"},
        session_id=canonical_session_id,
    )
