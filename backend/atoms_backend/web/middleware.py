"""ASGI middleware for the request body size limit."""

import json
from collections.abc import Awaitable, Callable
from typing import Any

from atoms_backend.errors import (
    ErrorCode,
    error_payload,
    is_data_endpoint_path,
    is_public_data_submit_path,
)
from atoms_backend.settings import settings

ASGIApp = Callable[
    [
        dict[str, Any],
        Callable[[], Awaitable[dict[str, Any]]],
        Callable[[dict[str, Any]], Awaitable[None]],
    ],
    Awaitable[None],
]


class BodySizeLimitMiddleware:
    """Reject HTTP requests whose body exceeds the configured limit."""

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

        limit = settings.max_request_body_bytes
        path = str(scope.get("path", ""))
        no_store = is_data_endpoint_path(path)
        content_length = self._content_length(scope)
        if content_length is not None and content_length > limit:
            await self._send_too_large(send, no_store=no_store)
            return
        # Public website-data POSTs enforce their exact 16 KiB raw-body limit
        # with a bounded streaming read after strict processing-order checks,
        # so do not buffer 16 KiB..1 MiB bodies here.
        if str(
            scope.get("method", "")
        ).upper() == "POST" and is_public_data_submit_path(path):
            await self.app(scope, receive, send)
            return

        buffered = bytearray()
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                return
            body = message.get("body", b"")
            if isinstance(body, bytes | bytearray):
                buffered.extend(body)
            if len(buffered) > limit:
                await self._send_too_large(send, no_store=no_store)
                return
            if not message.get("more_body", False):
                break

        body_bytes = bytes(buffered)
        delivered = False

        async def buffered_receive() -> dict[str, Any]:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return await receive()

        await self.app(scope, buffered_receive, send)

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
    async def _send_too_large(
        send: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        no_store: bool = False,
    ) -> None:
        """Send a 413 error-envelope response."""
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
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": headers,
            },
        )
        await send({"type": "http.response.body", "body": payload, "more_body": False})


class DataNoStoreMiddleware:
    """Attach ``Cache-Control: no-store`` to every website-data response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        """Wrap response-start messages for data paths/redirects/errors."""
        if scope.get("type") != "http" or not is_data_endpoint_path(
            str(scope.get("path", "")),
        ):
            await self.app(scope, receive, send)
            return

        async def send_with_no_store(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers", []))
                if not any(name.lower() == b"cache-control" for name, _ in headers):
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_no_store)
