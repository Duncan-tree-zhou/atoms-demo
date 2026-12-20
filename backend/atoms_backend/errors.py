"""API error envelope helpers and exception handlers."""

import enum
import re
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from atoms_backend.web.request_paths import is_auth_namespace


class ErrorCode(enum.StrEnum):
    """Stable API error codes from docs/API_CONTRACT.md."""

    INVALID_REQUEST = "invalid_request"
    NOT_AUTHENTICATED = "not_authenticated"
    INVALID_CREDENTIALS = "invalid_credentials"
    SESSION_NOT_FOUND = "session_not_found"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    TURN_IN_PROGRESS = "turn_in_progress"
    PUBLISH_IN_PROGRESS = "publish_in_progress"
    PUBLISH_BUSY = "publish_busy"
    SESSION_LIMIT_REACHED = "session_limit_reached"
    SESSION_DELETING = "session_deleting"
    DELETE_IN_PROGRESS = "delete_in_progress"
    CLEANUP_REQUIRED = "cleanup_required"
    CLEANUP_ALREADY_COMPLETE = "cleanup_already_complete"
    PLAN_PENDING = "plan_pending"
    PLAN_NOT_PENDING = "plan_not_pending"
    PLAN_NOT_FOUND = "plan_not_found"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    STORAGE_QUOTA_EXCEEDED = "storage_quota_exceeded"
    RATE_LIMITED = "rate_limited"
    INTERNAL_ERROR = "internal_error"
    SERVICE_UNAVAILABLE = "service_unavailable"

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


_SESSION_ID_PATTERN = re.compile(r"^/api/sessions/[^/]+/data$")
_PUBLIC_DATA_PATTERN = re.compile(
    r"^/api/public/sessions/[^/]+/data/[^/]+$",
)
_INTERNAL_LLM_PREFIX = "/internal/llm"


def _normalized_request_path(path: str) -> str:
    """Normalize duplicate/trailing slashes for data-endpoint matching."""
    normalized = re.sub(r"/{2,}", "/", path)
    return normalized.rstrip("/") or "/"


def is_data_endpoint_path(path: str) -> bool:
    """Return whether a path is a website-data read/write endpoint."""
    normalized = _normalized_request_path(path)
    return bool(
        _SESSION_ID_PATTERN.match(normalized) or _PUBLIC_DATA_PATTERN.match(normalized),
    )


def is_public_data_submit_path(path: str) -> bool:
    """Return whether a path is the public website-data submit endpoint."""
    return bool(_PUBLIC_DATA_PATTERN.match(_normalized_request_path(path)))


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
    """Add ``Cache-Control: no-store`` for website-data and auth responses."""
    if not (
        is_data_endpoint_path(request.url.path) or is_auth_namespace(request.scope)
    ):
        return headers
    merged = dict(headers) if headers else {}
    if not any(key.lower() == "cache-control" for key in merged):
        merged["Cache-Control"] = "no-store"
    return merged


_HTTP_STATUS_CODES: dict[int, ErrorCode] = {
    400: ErrorCode.INVALID_REQUEST,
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
