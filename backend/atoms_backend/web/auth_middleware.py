"""Fail-closed HTTP and WebSocket authentication gate for /api/* routes."""

import contextlib
import inspect
import json
import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

from atoms_backend.db.dependencies import get_db_session
from atoms_backend.errors import ErrorCode, error_payload
from atoms_backend.services.auth import (
    AuthStoreUnavailableError,
    extract_session_tokens,
    resolve_authenticated_session,
)
from atoms_backend.web.middleware import ASGIApp
from atoms_backend.web.request_paths import (
    canonical_route_path,
    is_admin_namespace,
    is_api_scope,
    is_auth_namespace,
    is_usage_endpoint_scope,
)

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
        ("GET", "/api/auth/registration-config"),
        ("POST", "/api/auth/register"),
        ("POST", "/api/auth/invite-requests"),
    },
)


def is_public_allowlisted(scope: dict[str, Any]) -> bool:
    """Return whether an HTTP request exactly matches the public allowlist."""
    if scope.get("type") != "http":
        return False
    route_path = canonical_route_path(scope)
    if route_path is None:
        return False
    method = scope.get("method")
    if not isinstance(method, str):
        return False
    if (method, route_path) in _HTTP_ALLOWLIST:
        return True
    return (
        method == "POST" and PUBLIC_DATA_PATH_PATTERN.fullmatch(route_path) is not None
    )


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
    """Build denial/error response headers with no-store and nosniff."""
    return [
        (b"content-type", b"application/json"),
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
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


def _security_headers_send(
    send: Callable[[dict[str, Any]], Awaitable[None]],
) -> Callable[[dict[str, Any]], Awaitable[None]]:
    """Wrap an ASGI send callable to add Cache-Control: no-store and nosniff."""

    async def wrapper(message: dict[str, Any]) -> None:
        if message.get("type") == "http.response.start":
            headers = list(message.get("headers", []))
            if not any(name.lower() == b"cache-control" for name, _ in headers):
                headers.append((b"cache-control", b"no-store"))
            if not any(
                name.lower() == b"x-content-type-options" for name, _ in headers
            ):
                headers.append((b"x-content-type-options", b"nosniff"))
            message = {**message, "headers": headers}
        await send(message)

    return wrapper


def _resolve_db_override(app: Any) -> Any:
    """Return an overridden AsyncSession for savepoint-based unit tests, if any."""
    overrides = getattr(app, "dependency_overrides", None)
    if not isinstance(overrides, dict):
        return None
    override = overrides.get(get_db_session)
    if override is None:
        return None
    if inspect.iscoroutinefunction(override) or inspect.isasyncgenfunction(override):
        return None
    try:
        candidate = override()
    except TypeError:
        return None
    return candidate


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
        """Allow only exact public routes or requests with a valid active session."""
        scope_type = scope.get("type")
        if scope_type not in {"http", "websocket"} or not is_api_scope(scope):
            await self.app(scope, receive, send)
            return
        add_security_headers = (
            is_auth_namespace(scope)
            or is_admin_namespace(scope)
            or is_usage_endpoint_scope(scope)
        )
        response_send = _security_headers_send(send) if add_security_headers else send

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
        """Validate cookie, Redis JSON session, and live user state cache."""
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
        db_session_factory: Any = getattr(state, "db_session_factory", None)
        db_override = _resolve_db_override(app)
        try:
            resolved = await resolve_authenticated_session(
                pool,
                db_session_factory,
                token,
                db_session=db_override,
            )
        except AuthStoreUnavailableError:
            logger.error("Authentication session store unavailable")
            await self._deny_unavailable(scope, send)
            return False
        if resolved is None:
            await self._deny_not_authenticated(scope, send)
            return False
        auth_user, token_hash = resolved
        scope_state = scope.setdefault("state", {})
        if isinstance(scope_state, dict):
            scope_state["auth_user"] = auth_user
            scope_state["auth_token_hash"] = token_hash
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
