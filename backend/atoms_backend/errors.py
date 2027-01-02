"""API error envelope helpers and exception handlers."""

import enum
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from atoms_backend.web.request_paths import (
    is_admin_namespace,
    is_auth_namespace,
    is_data_endpoint_scope,
    is_media_assets_endpoint_scope,
    is_usage_endpoint_scope,
)


class ErrorCode(enum.StrEnum):
    """Stable API error codes from docs/API_CONTRACT.md."""

    INVALID_REQUEST = "invalid_request"
    INVALID_INVITE_CODE = "invalid_invite_code"
    PASSWORD_UNCHANGED = "password_unchanged"  # noqa: S105
    NOT_AUTHENTICATED = "not_authenticated"
    INVALID_CREDENTIALS = "invalid_credentials"
    INVALID_CURRENT_PASSWORD = "invalid_current_password"  # noqa: S105
    FORBIDDEN = "forbidden"
    REGISTRATION_DISABLED = "registration_disabled"
    SESSION_NOT_FOUND = "session_not_found"
    USER_NOT_FOUND = "user_not_found"
    INVITE_NOT_FOUND = "invite_not_found"
    INVITE_REQUEST_NOT_FOUND = "invite_request_not_found"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    TURN_IN_PROGRESS = "turn_in_progress"
    USER_TURN_LIMIT_REACHED = "user_turn_limit_reached"
    PUBLISH_IN_PROGRESS = "publish_in_progress"
    PUBLISH_BUSY = "publish_busy"
    SESSION_LIMIT_REACHED = "session_limit_reached"
    SESSION_TOKEN_LIMIT_REACHED = "session_token_limit_reached"  # noqa: S105
    USER_TOKEN_LIMIT_REACHED = "user_token_limit_reached"  # noqa: S105
    USERNAME_ALREADY_EXISTS = "username_already_exists"
    REGISTRATION_CAPACITY_REACHED = "registration_capacity_reached"
    REQUEST_ALREADY_REVIEWED = "request_already_reviewed"
    REQUEST_NOT_APPROVED = "request_not_approved"
    EMAIL_SEND_IN_PROGRESS = "email_send_in_progress"
    INVITE_ALREADY_USED = "invite_already_used"
    CANNOT_DISABLE_SELF = "cannot_disable_self"
    CANNOT_DISABLE_LAST_ADMIN = "cannot_disable_last_admin"
    CANNOT_DEMOTE_SELF = "cannot_demote_self"
    CANNOT_DEMOTE_LAST_ADMIN = "cannot_demote_last_admin"
    CANNOT_RESET_OWN_PASSWORD = "cannot_reset_own_password"  # noqa: S105
    CANNOT_REVOKE_SELF = "cannot_revoke_self"
    CANNOT_DELETE_SELF = "cannot_delete_self"
    CANNOT_DELETE_LAST_ADMIN = "cannot_delete_last_admin"
    USER_HAS_SESSIONS = "user_has_sessions"
    SESSION_DELETING = "session_deleting"
    ROUTE_NAME_CONFLICT = "route_name_conflict"
    NOTIFICATION_CHANNEL_UNAVAILABLE = "notification_channel_unavailable"
    SHARE_UNAVAILABLE = "share_unavailable"
    DELETE_IN_PROGRESS = "delete_in_progress"
    CLEANUP_REQUIRED = "cleanup_required"
    CLEANUP_ALREADY_COMPLETE = "cleanup_already_complete"
    PLAN_PENDING = "plan_pending"
    PLAN_NOT_PENDING = "plan_not_pending"
    PLAN_NOT_FOUND = "plan_not_found"
    ASSET_NOT_FOUND = "asset_not_found"
    UPLOAD_NOT_FOUND = "upload_not_found"
    ASSET_QUOTA_EXCEEDED = "asset_quota_exceeded"
    ASSET_NOT_READY = "asset_not_ready"
    UPLOAD_INCOMPLETE = "upload_incomplete"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    STORAGE_QUOTA_EXCEEDED = "storage_quota_exceeded"
    UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
    RANGE_NOT_SATISFIABLE = "range_not_satisfiable"
    MEDIA_VALIDATION_FAILED = "media_validation_failed"
    RATE_LIMITED = "rate_limited"
    INTERNAL_ERROR = "internal_error"
    INVITE_REQUEST_QUEUE_FULL = "invite_request_queue_full"
    SERVICE_UNAVAILABLE = "service_unavailable"
    INSUFFICIENT_STORAGE = "insufficient_storage"

    # Internal trust-boundary codes (never used by the public contract).
    UNAUTHORIZED = "unauthorized"
    UPSTREAM_UNAVAILABLE = "upstream_unavailable"
    MODEL_GATEWAY_NOT_CONFIGURED = "model_gateway_not_configured"
    WORKSPACE_NOT_FOUND = "workspace_not_found"
    WORKER_BUSY = "worker_busy"


class ApiError(Exception):
    """An error that maps directly to the JSON error envelope."""

    def __init__(
        self,
        status_code: int,
        code: ErrorCode | str,
        message: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code.value if isinstance(code, ErrorCode) else code
        self.message = message
        self.headers = headers


def error_payload(code: ErrorCode | str, message: str) -> dict[str, Any]:
    """Build the documented error envelope payload."""
    return {
        "error": {
            "code": code.value if isinstance(code, ErrorCode) else code,
            "message": message,
        },
    }


def error_response(
    status_code: int,
    code: ErrorCode | str,
    message: str,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build a JSON error response using the documented envelope."""
    return JSONResponse(
        status_code=status_code,
        content=error_payload(code, message),
        headers=headers,
    )


_INTERNAL_LLM_PREFIX = "/internal/llm"


def is_internal_llm_path(path: str) -> bool:
    """Return whether a path canonically targets the internal model gateway.

    Matches exact ``/internal/llm`` (and the bare ``/internal/llm/``) or
    canonical ``/internal/llm/<segments>`` strings on the ASGI path without
    slash/dot normalization. Noncanonical variants, double/backslash/percent
    segments, dot segments, trailing slashes on subpaths, and lookalikes such
    as ``/internal/llm-evil`` stay on the public limit/fail-closed scope.
    """
    if path in {_INTERNAL_LLM_PREFIX, f"{_INTERNAL_LLM_PREFIX}/"}:
        return True
    prefix = f"{_INTERNAL_LLM_PREFIX}/"
    if not path.startswith(prefix):
        return False
    if "//" in path or "\\" in path or "%" in path:
        return False
    remainder = path[len(prefix) :]
    return all(segment not in {"", ".", ".."} for segment in remainder.split("/"))


def data_endpoint_headers(
    request: Request,
    headers: dict[str, str] | None,
) -> dict[str, str] | None:
    """Add ``Cache-Control: no-store`` (and ``nosniff`` for media/auth/admin/usage)."""
    is_media = is_media_assets_endpoint_scope(request.scope)
    is_auth = is_auth_namespace(request.scope)
    is_admin = is_admin_namespace(request.scope)
    is_usage = is_usage_endpoint_scope(request.scope)
    needs_nosniff = is_media or is_auth or is_admin or is_usage
    if not (needs_nosniff or is_data_endpoint_scope(request.scope)):
        return headers
    merged = dict(headers) if headers else {}
    if not any(key.lower() == "cache-control" for key in merged):
        merged["Cache-Control"] = "no-store"
    if needs_nosniff and not any(
        key.lower() == "x-content-type-options" for key in merged
    ):
        merged["X-Content-Type-Options"] = "nosniff"
    return merged


_HTTP_STATUS_CODES: dict[int, ErrorCode] = {
    400: ErrorCode.INVALID_REQUEST,
    401: ErrorCode.NOT_AUTHENTICATED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    413: ErrorCode.PAYLOAD_TOO_LARGE,
    500: ErrorCode.INTERNAL_ERROR,
    503: ErrorCode.SERVICE_UNAVAILABLE,
}


def _http_error_code(status_code: int) -> ErrorCode:
    """Map an HTTP status code to a stable API error code."""
    mapped = _HTTP_STATUS_CODES.get(status_code)
    if mapped is not None:
        return mapped
    if 400 <= status_code < 500:
        return ErrorCode.INVALID_REQUEST
    return ErrorCode.INTERNAL_ERROR


async def api_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Render an :class:`ApiError` using the error envelope."""
    if not isinstance(exc, ApiError):
        headers = data_endpoint_headers(request, None)
        return error_response(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=headers,
        )
    return error_response(
        exc.status_code,
        exc.code,
        exc.message,
        headers=data_endpoint_headers(request, exc.headers),
    )


async def validation_error_handler(
    request: Request,
    _exc: Exception,
) -> JSONResponse:
    """Render FastAPI/Pydantic validation errors as 400 invalid_request."""
    return error_response(
        400,
        ErrorCode.INVALID_REQUEST,
        "The request is invalid.",
        headers=data_endpoint_headers(request, None),
    )


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Render Starlette/FastAPI HTTP exceptions using the error envelope."""
    if not isinstance(exc, StarletteHTTPException):
        return error_response(500, ErrorCode.INTERNAL_ERROR, "Internal server error.")
    status_code = exc.status_code
    if request.url.path == "/api/health" and status_code == 503:
        return JSONResponse(status_code=503, content={"status": "error"})
    messages = {
        400: "The request is invalid.",
        404: "The requested resource was not found.",
        405: "The method is not allowed for this route.",
        413: "The request body is too large.",
        500: "Internal server error.",
        503: "The service is temporarily unavailable.",
    }
    message = messages.get(status_code, "The request could not be completed.")
    headers = getattr(exc, "headers", None)
    return error_response(
        status_code,
        _http_error_code(status_code),
        message,
        headers=data_endpoint_headers(
            request,
            dict(headers) if headers else None,
        ),
    )


async def unhandled_exception_handler(
    request: Request,
    _exc: Exception,
) -> JSONResponse:
    """Render unexpected errors as a generic 500 envelope without details."""
    return error_response(
        500,
        ErrorCode.INTERNAL_ERROR,
        "Internal server error.",
        headers=data_endpoint_headers(request, None),
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Install the error-envelope exception handlers on a FastAPI app."""
    app.add_exception_handler(ApiError, api_error_handler)
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
