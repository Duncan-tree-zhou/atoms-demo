"""ASGI middleware for the request body size limit."""

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from atoms_backend.errors import (
    ErrorCode,
    error_payload,
    is_internal_llm_path,
)
from atoms_backend.internal_auth import (
    extract_internal_token_from_headers,
    tokens_match,
)
from atoms_backend.settings import settings
from atoms_backend.web.request_paths import (
    is_admin_namespace,
    is_data_endpoint_scope,
    is_media_assets_endpoint_scope,
    is_media_upload_part_scope,
    is_public_data_submit_scope,
    is_usage_endpoint_scope,
)

logger = logging.getLogger(__name__)

ASGIApp = Callable[
    [
        dict[str, Any],
        Callable[[], Awaitable[dict[str, Any]]],
        Callable[[dict[str, Any]], Awaitable[None]],
    ],
    Awaitable[None],
]

_AUTH_HEADER_NAMES = frozenset({"x-api-key", "x-internal-token", "authorization"})


def _safe_log_text(value: str, *, max_length: int) -> str:
    """Bound a log field and neutralize control characters for one-line logs."""
    cleaned = "".join(
        char if 0x20 <= ord(char) < 0x7F else "?" for char in value[:max_length]
    )
    return cleaned or "unknown"


class BodySizeLimitMiddleware:
    """Reject HTTP requests whose body exceeds the applicable configured limit.

    Public/other paths use the 1 MiB ``max_request_body_bytes`` cap. The
    trusted internal model gateway (``/internal/llm`` and ``/internal/llm/*``)
    uses the separate bounded ``max_llm_request_body_bytes`` cap, and its
    worker token is validated before any body bytes are buffered so
    unauthenticated callers cannot trigger the larger buffer. Oversized bodies
    are rejected with 413 without reading beyond the limit and before the
    gateway route can forward anything to the model provider.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(  # noqa: C901
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        """Buffer request bodies up to the limit and reject oversized ones."""
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", ""))
        method = _safe_log_text(str(scope.get("method", "")), max_length=16)
        # Canonical chunked media part uploads (PUT .../assets/uploads/.../parts/...)
        # bypass the 1 MiB in-memory buffer and stream directly to temp disk with
        # an 8 MiB per-part cap enforced in the route handler. AuthMiddleware runs
        # outermost, so unauthenticated requests are rejected before reaching here.
        if is_media_upload_part_scope(scope):
            await self.app(scope, receive, send)
            return
        is_llm = is_internal_llm_path(path)
        if is_llm:
            provided = self._extract_worker_token(scope)
            if not tokens_match(provided, settings.worker_token):
                await self._send_unauthorized(send)
                return
            limit = settings.max_llm_request_body_bytes
            request_scope = "internal_llm"
        else:
            limit = settings.max_request_body_bytes
            request_scope = "public"
        is_media = is_media_assets_endpoint_scope(scope)
        is_admin = is_admin_namespace(scope)
        is_usage = is_usage_endpoint_scope(scope)
        needs_nosniff = is_media or is_admin or is_usage
        no_store = is_data_endpoint_scope(scope) or needs_nosniff
        content_length = self._content_length(scope)
        if content_length is not None and content_length > limit:
            await self._send_too_large(
                send,
                no_store=no_store,
                nosniff=needs_nosniff,
                method=method,
                path=path,
                limit=limit,
                content_length=content_length,
                observed_bytes=0,
                reason="content_length",
                request_scope=request_scope,
            )
            return
        # Public website-data POSTs enforce their exact 16 KiB raw-body limit
        # with a bounded streaming read after strict processing-order checks,
        # so do not buffer 16 KiB..1 MiB bodies here.
        if method.upper() == "POST" and is_public_data_submit_scope(scope):
            await self.app(scope, receive, send)
            return

        body_bytes, observed_bytes, read_reason = await self._read_body_bounded(
            receive,
            limit=limit,
        )
        if body_bytes is None:
            if read_reason == "stream_limit":
                await self._send_too_large(
                    send,
                    no_store=no_store,
                    nosniff=needs_nosniff,
                    method=method,
                    path=path,
                    limit=limit,
                    content_length=content_length,
                    observed_bytes=observed_bytes,
                    reason="stream_limit",
                    request_scope=request_scope,
                )
            return
        delivered = False

        async def buffered_receive() -> dict[str, Any]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return await receive()

        await self.app(scope, buffered_receive, send)

    @staticmethod
    async def _read_body_bounded(  # noqa: C901
        receive: Callable[[], Awaitable[dict[str, Any]]],
        *,
        limit: int,
    ) -> tuple[bytes | None, int, str]:
        """Read a request body up to ``limit`` without per-chunk object growth.

        The first chunk is kept as the no-copy single-chunk fast path. On a
        second chunk the buffered data coalesces into one ``bytearray`` (and is
        converted to ``bytes`` once at the end), so memory stays bounded by a
        constant multiple of ``limit`` regardless of how many tiny ASGI chunks
        a client sends. Returns ``(body, observed_bytes, reason)`` where body is
        ``None`` on disconnect or when the stream exceeds ``limit``.
        """
        first_chunk: bytes | None = None
        buffer: bytearray | None = None
        total = 0
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return None, total, "disconnect"
            raw_body = message.get("body", b"")
            chunk: bytes | None = None
            if isinstance(raw_body, bytes):
                chunk = raw_body
            elif isinstance(raw_body, bytearray):
                chunk = bytes(raw_body)
            if chunk:
                total += len(chunk)
                if total > limit:
                    return None, total, "stream_limit"
                if buffer is not None:
                    buffer.extend(chunk)
                elif first_chunk is None:
                    first_chunk = chunk
                else:
                    buffer = bytearray(first_chunk)
                    buffer.extend(chunk)
                    first_chunk = None
            if not message.get("more_body", False):
                break
        if buffer is not None:
            return bytes(buffer), total, ""
        return first_chunk or b"", total, ""

    @staticmethod
    def _extract_worker_token(scope: dict[str, Any]) -> str | None:
        """Extract only internal auth headers from the raw ASGI scope."""
        pairs: list[tuple[str, str]] = []
        for raw_name, raw_value in scope.get("headers", []):
            name = (
                raw_name.decode("latin-1").lower()
                if isinstance(raw_name, bytes | bytearray)
                else str(raw_name).lower()
            )
            if name not in _AUTH_HEADER_NAMES:
                continue
            value = (
                bytes(raw_value).decode("latin-1")
                if isinstance(raw_value, bytes | bytearray)
                else str(raw_value)
            )
            pairs.append((name, value))
        return extract_internal_token_from_headers(pairs)

    @staticmethod
    def _content_length(scope: dict[str, Any]) -> int | None:
        """Parse the Content-Length header when present and valid."""
        for raw_name, raw_value in scope.get("headers", []):
            if raw_name.lower() == b"content-length":
                try:
                    return int(raw_value)
                except (ValueError, TypeError):
                    return None
        return None

    @staticmethod
    async def _send_unauthorized(
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        """Send the internal 401 envelope before reading/buffering any body."""
        payload = json.dumps(
            error_payload(
                ErrorCode.UNAUTHORIZED,
                "Invalid or missing internal token.",
            ),
            separators=(",", ":"),
        ).encode("utf-8")
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode("ascii")),
        ]
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": headers,
            },
        )
        await send({"type": "http.response.body", "body": payload, "more_body": False})

    @staticmethod
    async def _send_too_large(
        send: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        no_store: bool,
        nosniff: bool = False,
        method: str,
        path: str,
        limit: int,
        content_length: int | None,
        observed_bytes: int,
        reason: str,
        request_scope: str,
    ) -> None:
        """Log safe rejection fields and send a 413 error-envelope response."""
        safe_path = _safe_log_text(path, max_length=512)
        size = observed_bytes if observed_bytes else (content_length or 0)
        logger.warning(
            "Request body rejected: event=request_body_rejected status=413 "
            "method=%s path=%s scope=%s limit=%d content_length=%s "
            "observed_bytes=%d size=%d reason=%s",
            method,
            safe_path,
            request_scope,
            limit,
            content_length if content_length is not None else "unknown",
            observed_bytes,
            size,
            reason,
            extra={
                "event": "request_body_rejected",
                "status": 413,
                "method": method,
                "path": safe_path,
                "request_scope": request_scope,
                "limit": limit,
                "content_length": content_length,
                "observed_bytes": observed_bytes,
                "size": size,
                "reason": reason,
            },
        )
        payload = json.dumps(
            error_payload(
                ErrorCode.PAYLOAD_TOO_LARGE, "The request body is too large."
            ),
            separators=(",", ":"),
        ).encode("utf-8")
        headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode("ascii")),
        ]
        if no_store:
            headers.append((b"cache-control", b"no-store"))
        if nosniff:
            headers.append((b"x-content-type-options", b"nosniff"))
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": headers,
            },
        )
        await send({"type": "http.response.body", "body": payload, "more_body": False})


class DataNoStoreMiddleware:
    """Attach ``Cache-Control: no-store`` (and ``nosniff`` for media assets)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        """Wrap response-start messages for data and media-asset paths."""
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        is_media = is_media_assets_endpoint_scope(scope)
        is_admin = is_admin_namespace(scope)
        is_usage = is_usage_endpoint_scope(scope)
        is_data = is_data_endpoint_scope(scope)
        needs_nosniff = is_media or is_admin or is_usage
        if not (needs_nosniff or is_data):
            await self.app(scope, receive, send)
            return

        async def send_with_no_store(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers", []))
                if not any(name.lower() == b"cache-control" for name, _ in headers):
                    headers.append((b"cache-control", b"no-store"))
                if needs_nosniff and not any(
                    name.lower() == b"x-content-type-options" for name, _ in headers
                ):
                    headers.append((b"x-content-type-options", b"nosniff"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_no_store)
