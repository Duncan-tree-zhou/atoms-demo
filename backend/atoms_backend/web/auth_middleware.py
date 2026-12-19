"""Fail-closed HTTP and WebSocket authentication gate for /api/* routes."""

import contextlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import unquote

from atoms_backend.errors import ErrorCode, error_payload
from atoms_backend.services.auth import (
    AuthStoreUnavailableError,
    extract_session_tokens,
    get_auth_session_username,
)
from atoms_backend.web.middleware import ASGIApp

logger = logging.getLogger(__name__)

PUBLIC_DATA_PATH_PATTERN = re.compile(
    r"^/api/public/sessions/[^/]+/data/[^/]+$",
)

_HTTP_ALLOWLIST = frozenset(
    {
        ("GET", "/api/health"),
        ("POST", "/api/auth/login"),
        ("POST", "/api/auth/logout"),
        ("GET", "/api/auth/me"),
    },
)


def normalize_path_for_auth(path: str) -> str:
    """Collapse slashes and resolve dot segments for security decisions."""
    candidate = path if path.startswith("/") else f"/{path}"
    segments: list[str] = []
    for segment in candidate.split("/"):
        if segment in {"", "."}:
            continue
        if segment == "..":
            if segments:
                segments.pop()
            continue
        segments.append(segment)
    return "/" + "/".join(segments)


def _is_canonical_path(path: str) -> bool:
    """Return whether path is exact, normalized, and free of encoded tricks."""
    if not isinstance(path, str) or not path.startswith("/"):
        return False
    if path != "/" and path.endswith("/"):
        return False
    if "//" in path or "\\" in path or "%" in path:
        return False
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in path):
        return False
    return normalize_path_for_auth(path) == path


def _path_candidates(scope: dict[str, Any]) -> list[str]:
    """Return decoded and raw/unquoted path variants for fail-closed checks."""
    candidates: list[str] = []
    path = scope.get("path")
    if isinstance(path, str):
        candidates.append(path)
    raw_path = scope.get("raw_path")
    raw_text: str | None = None
    if isinstance(raw_path, bytes | bytearray) and raw_path:
        raw_text = bytes(raw_path).decode("latin-1", errors="replace")
        candidates.append(raw_text)
    if raw_text is not None:
        decoded = raw_text
        for _ in range(2):
            next_value = unquote(decoded, errors="replace")
            if next_value == decoded:
                break
            candidates.append(next_value)
            decoded = next_value
    if isinstance(path, str):
        decoded = path
        for _ in range(2):
            next_value = unquote(decoded, errors="replace")
            if next_value == decoded:
                break
            candidates.append(next_value)
            decoded = next_value
    return candidates


def _candidate_is_api(candidate: str) -> bool:
    """Return whether one path variant falls in the protected /api namespace."""
    for variant in (candidate, candidate.replace("\\", "/")):
        normalized_input = variant if variant.startswith("/") else f"/{variant}"
        lower = normalized_input.lower()
        if lower == "/api" or lower.startswith("/api/"):
            return True
        normalized = normalize_path_for_auth(normalized_input).lower()
        if normalized == "/api" or normalized.startswith("/api/"):
            return True
    return False


def _is_api_scope(scope: dict[str, Any]) -> bool:
    """Return whether any path variant targets the /api namespace."""
    return any(_candidate_is_api(candidate) for candidate in _path_candidates(scope))


def _candidate_is_auth(candidate: str) -> bool:
    """Return whether any path variant targets the /api/auth namespace."""
    for variant in (candidate, candidate.replace("\\", "/")):
        normalized_input = variant if variant.startswith("/") else f"/{variant}"
        lower = normalized_input.lower()
        if lower == "/api/auth" or lower.startswith("/api/auth/"):
            return True
        normalized = normalize_path_for_auth(normalized_input).lower()
        if normalized == "/api/auth" or normalized.startswith("/api/auth/"):
            return True
    return False


def _is_auth_namespace(scope: dict[str, Any]) -> bool:
    """Return whether responses must carry Cache-Control: no-store."""
    return any(_candidate_is_auth(candidate) for candidate in _path_candidates(scope))


def _is_canonical_request_path(scope: dict[str, Any]) -> bool:
    """Return whether the decoded path equals the raw path and is canonical."""
    path = scope.get("path")
    if not isinstance(path, str) or not _is_canonical_path(path):
        return False
    raw_path = scope.get("raw_path")
    if isinstance(raw_path, bytes | bytearray) and raw_path:
        try:
            raw_text = bytes(raw_path).decode("ascii")
        except UnicodeDecodeError:
            return False
        if raw_text != path:
            return False
    return True


def is_public_allowlisted(scope: dict[str, Any]) -> bool:
    """Return whether an HTTP request exactly matches the public allowlist."""
    if scope.get("type") != "http":
        return False
    if not _is_canonical_request_path(scope):
        return False
    method = scope.get("method")
    path = scope.get("path")
    if not isinstance(method, str) or not isinstance(path, str):
        return False
    if (method, path) in _HTTP_ALLOWLIST:
        return True
    return method == "POST" and PUBLIC_DATA_PATH_PATTERN.fullmatch(path) is not None


def _single_session_token(scope: dict[str, Any]) -> str | None:
    """Return the single atoms_session token, or None when missing/ambiguous."""
    cookie_values: list[str] = []
    for raw_name, raw_value in scope.get("headers", []):
        if raw_name.lower() != b"cookie":
            continue
        cookie_values.append(bytes(raw_value).decode("latin-1"))
    tokens = extract_session_tokens(cookie_values)
    if len(tokens) != 1:
        return None
    return tokens[0]


def _error_headers(payload: bytes) -> list[tuple[bytes, bytes]]:
    """Build denial/error response headers with no-store caching."""
    return [
        (b"content-type", b"application/json"),
        (b"cache-control", b"no-store"),
        (b"content-length", str(len(payload)).encode("ascii")),
    ]


def _encoded_error(code: ErrorCode, message: str) -> bytes:
    """Encode the contract error envelope for middleware responses."""
    return json.dumps(
        error_payload(code, message),
        separators=(",", ":"),
    ).encode("utf-8")


async def _send_http_denial(
    send: Callable[[dict[str, Any]], Awaitable[None]],
    status_code: int,
    code: ErrorCode,
    message: str,
) -> None:
    """Send an HTTP JSON denial response."""
    payload = _encoded_error(code, message)
    await send(
        {
            "type": "http.response.start",
            "status": status_code,
            "headers": _error_headers(payload),
        },
    )
    await send(
        {
            "type": "http.response.body",
            "body": payload,
            "more_body": False,
        },
    )


async def _send_websocket_denial(
    scope: dict[str, Any],
    send: Callable[[dict[str, Any]], Awaitable[None]],
    status_code: int,
    code: ErrorCode,
    message: str,
) -> None:
    """Deny a WebSocket upgrade before accept() with 401/503 JSON or close."""
    payload = _encoded_error(code, message)
    extensions = scope.get("extensions")
    denial_sent = False
    if isinstance(extensions, dict) and "websocket.http.response" in extensions:
        try:
            await send(
                {
                    "type": "websocket.http.response.start",
                    "status": status_code,
                    "headers": _error_headers(payload),
                },
            )
            await send(
                {
                    "type": "websocket.http.response.body",
                    "body": payload,
                    "more_body": False,
                },
            )
            denial_sent = True
        except Exception:
            logger.warning("WebSocket denial response could not be sent")
    if not denial_sent:
        with contextlib.suppress(Exception):
            await send({"type": "websocket.close", "code": 1008})


def _no_store_send(
    send: Callable[[dict[str, Any]], Awaitable[None]],
) -> Callable[[dict[str, Any]], Awaitable[None]]:
    """Wrap an ASGI send callable to add Cache-Control: no-store."""

    async def wrapper(message: dict[str, Any]) -> None:
        if message.get("type") == "http.response.start":
            headers = list(message.get("headers", []))
            if not any(name.lower() == b"cache-control" for name, _ in headers):
                headers.append((b"cache-control", b"no-store"))
            message = {**message, "headers": headers}
        await send(message)

    return wrapper


class AuthMiddleware:
    """Fail-closed login gate for every /api/* HTTP and WebSocket request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        """Allow only exact public routes or requests with a valid session."""
        scope_type = scope.get("type")
        if scope_type not in {"http", "websocket"} or not _is_api_scope(scope):
            await self.app(scope, receive, send)
            return
        add_no_store = _is_auth_namespace(scope)
        response_send = _no_store_send(send) if add_no_store else send

        if scope_type == "http" and is_public_allowlisted(scope):
            await self.app(scope, receive, response_send)
            return
        if not await self._validate_session(scope, send):
            return
        await self.app(scope, receive, response_send)

    async def _validate_session(
        self,
        scope: dict[str, Any],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> bool:
        """Validate the session cookie or send a fail-closed denial."""
        token = _single_session_token(scope)
        if token is None:
            await self._deny_not_authenticated(scope, send)
            return False
        app = scope.get("app")
        state = getattr(app, "state", None)
        pool: Any = getattr(state, "redis_pool", None)
        if pool is None:
            logger.error("Authentication session store unavailable")
            await self._deny_unavailable(scope, send)
            return False
        try:
            username = await get_auth_session_username(pool, token)
        except AuthStoreUnavailableError:
            logger.error("Authentication session store unavailable")
            await self._deny_unavailable(scope, send)
            return False
        if username is None:
            await self._deny_not_authenticated(scope, send)
            return False
        return True

    @classmethod
    async def _deny_not_authenticated(
        cls,
        scope: dict[str, Any],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        """Send a 401 not_authenticated HTTP/WebSocket denial."""
        await cls._deny(
            scope,
            send,
            status_code=401,
            code=ErrorCode.NOT_AUTHENTICATED,
            message="Authentication required.",
        )

    @classmethod
    async def _deny_unavailable(
        cls,
        scope: dict[str, Any],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        """Send a 503 service_unavailable HTTP/WebSocket denial."""
        await cls._deny(
            scope,
            send,
            status_code=503,
            code=ErrorCode.SERVICE_UNAVAILABLE,
            message="The service is temporarily unavailable.",
        )

    @staticmethod
    async def _deny(
        scope: dict[str, Any],
        send: Callable[[dict[str, Any]], Awaitable[None]],
        *,
        status_code: int,
        code: ErrorCode,
        message: str,
    ) -> None:
        """Send an HTTP or WebSocket denial without invoking the app."""
        if scope.get("type") == "websocket":
            await _send_websocket_denial(
                scope,
                send,
                status_code,
                code,
                message,
            )
            return
        await _send_http_denial(send, status_code, code, message)
