"""Website data submission and console read endpoints (issue #62)."""

import contextlib
import logging
import re
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from redis.asyncio import ConnectionPool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.dependencies import get_db_session
from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.db.models.user_model import User
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.auth import AuthenticatedUser
from atoms_backend.services.data_rate_limit import (
    DataRateLimiter,
    RateLimiterUnavailableError,
)
from atoms_backend.services.data_validation import (
    MAX_RAW_BODY_BYTES,
    DataValidationError,
    parse_data_payload,
    validate_collection_slug,
    validate_content_type,
)
from atoms_backend.services.notification_delivery import (
    NotificationEvent,
    schedule_submission_notification,
)
from atoms_backend.services.redis.dependency import get_redis_pool
from atoms_backend.services.session_data_storage import (
    SessionDataStore,
    SessionStorageError,
    StorageQuotaExceededError,
)
from atoms_backend.services.trusted_proxy import resolve_client_ip
from atoms_backend.services.workspace import InvalidSessionIdError, parse_session_id
from atoms_backend.settings import settings
from atoms_backend.web.auth_deps import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter()

_DELETION_STATUSES = frozenset(
    {
        SessionStatus.DELETING,
        SessionStatus.DELETE_READY,
        SessionStatus.DELETE_FAILED,
    },
)
_LIMIT_PATTERN = re.compile(r"^[0-9]{1,3}$")


def _get_data_store(request: Request) -> SessionDataStore:
    """Return the application's platform session data store."""
    store: SessionDataStore = request.app.state.session_data_store
    return store


def _parse_session_id(raw_session_id: str) -> uuid.UUID:
    """Parse a session id path parameter or raise 404 session_not_found."""
    try:
        return parse_session_id(raw_session_id)
    except InvalidSessionIdError as exc:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
        ) from exc


def _rate_limit_session_component(raw_session_id: str) -> str:
    """Return a bounded canonical rate-limit session key component."""
    try:
        return str(parse_session_id(raw_session_id))
    except InvalidSessionIdError:
        return "invalid"


def _validation_to_api_error(exc: DataValidationError) -> ApiError:
    """Map a safe validation failure to the contract error envelope."""
    return ApiError(
        exc.status_code,
        exc.code,
        exc.message,
    )


async def _ensure_session_writable(
    db_session: AsyncSession,
    parsed_session: uuid.UUID,
) -> None:
    """Re-check session existence, deletion state, and active owner under lock."""
    try:
        row = (
            await db_session.execute(
                select(Session.status, User.is_active)
                .join(User, User.id == Session.owner_id)
                .where(Session.id == parsed_session),
            )
        ).first()
    except Exception as exc:
        logger.error("Failed to recheck session status for data submission")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    if row is None or row[0] in _DELETION_STATUSES or not bool(row[1]):
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
        )


async def _read_limited_body(request: Request) -> bytes:
    """Read a request body bounded to 16 KiB without buffering larger bodies."""
    buffer = bytearray()
    stream = request.stream()
    try:
        async for chunk in stream:
            if not chunk:
                continue
            if len(buffer) + len(chunk) > MAX_RAW_BODY_BYTES:
                raise ApiError(
                    413,
                    ErrorCode.PAYLOAD_TOO_LARGE,
                    "The request body is too large.",
                )
            buffer.extend(chunk)
    finally:
        with contextlib.suppress(Exception):
            await stream.aclose()
    return bytes(buffer)


def _schedule_submission_notifications(
    request: Request,
    *,
    session: Session,
    envelope: Any,
    data_payload: dict[str, Any],
    parsed_session: uuid.UUID,
) -> None:
    """Schedule best-effort notifications without awaiting any work."""
    try:
        schedule_submission_notification(
            request.app,
            NotificationEvent(
                session_id=str(parsed_session),
                session_title=session.title,
                collection=envelope.collection,
                record_id=envelope.id,
                submitted_at=envelope.submitted_at,
                data=data_payload,
            ),
        )
    except Exception:
        logger.warning(
            "Notification scheduling failed: event=notification_schedule_failed",
        )


async def _get_session_or_404(
    db_session: AsyncSession,
    raw_session_id: str,
    *,
    owner_id: uuid.UUID | None = None,
) -> Session:
    """Load a session row (optionally owner-scoped) or raise 404 session_not_found."""
    parsed = _parse_session_id(raw_session_id)
    try:
        session = await db_session.get(Session, parsed)
    except Exception as exc:
        logger.error("Failed to load session for data request")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    if session is None or (owner_id is not None and session.owner_id != owner_id):
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
        )
    return session


async def _get_public_writable_session_or_404(
    db_session: AsyncSession,
    raw_session_id: str,
) -> Session:
    """Load a non-deleting session whose owner has ``is_active=True``."""
    parsed = _parse_session_id(raw_session_id)
    try:
        row = (
            await db_session.execute(
                select(Session, User.is_active)
                .join(User, User.id == Session.owner_id)
                .where(Session.id == parsed),
            )
        ).first()
    except Exception as exc:
        logger.error("Failed to load session for public data submission")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    if row is None:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
        )
    session, owner_active = row
    if session.status in _DELETION_STATUSES or not bool(owner_active):
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
        )
    return session


@router.post("/public/sessions/{session_id}/data/{collection}", status_code=201)
async def submit_public_data(
    session_id: str,
    collection: str,
    request: Request,
    db_session: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
) -> JSONResponse:
    """Accept one public website data submission per the frozen contract."""
    # (1) Collection slug syntax before any rate-limit/session work.
    try:
        validate_collection_slug(collection)
    except DataValidationError as exc:
        raise _validation_to_api_error(exc) from exc

    # (2) Trusted client IP + Redis fixed-window rate limit/increment.
    peer_host = request.client.host if request.client is not None else None
    client_ip = resolve_client_ip(
        peer_host=peer_host,
        x_real_ip_values=request.headers.getlist("x-real-ip"),
        trusted_proxy_cidrs=settings.trusted_proxy_cidrs,
    )
    limiter = DataRateLimiter(
        session_limit=settings.data_rate_limit_per_minute,
        global_limit=settings.data_global_rate_limit_per_minute,
    )
    try:
        decision = await limiter.check_and_increment(
            redis_pool,
            client_ip=client_ip,
            session_key=_rate_limit_session_component(session_id),
        )
    except RateLimiterUnavailableError as exc:
        logger.error("Website data rate limiter unavailable")
        raise ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            "The service is temporarily unavailable.",
        ) from exc
    if not decision.allowed:
        raise ApiError(
            429,
            ErrorCode.RATE_LIMITED,
            "Too many submissions. Please try again later.",
            headers={"Retry-After": str(decision.retry_after)},
        )

    # (3) Session existence, deletion status, and active owner check.
    parsed_session = _parse_session_id(session_id)
    session = await _get_public_writable_session_or_404(db_session, session_id)

    # (4) Raw body size, content type, strict JSON object and data limits.
    # The body is read with a bounded stream so >16 KiB aborts immediately
    # instead of buffering up to the global 1 MiB middleware limit.
    raw_body = await _read_limited_body(request)
    try:
        validate_content_type(request.headers.get("content-type"))
        data_payload = parse_data_payload(raw_body)
    except DataValidationError as exc:
        raise _validation_to_api_error(exc) from exc

    # (5) Atomic quota check + path-safe append under per-session lock.
    store = _get_data_store(request)
    try:
        envelope = await store.append_record(
            session_id=str(parsed_session),
            collection=collection,
            data=data_payload,
            before_write=lambda: _ensure_session_writable(
                db_session,
                parsed_session,
            ),
        )
    except StorageQuotaExceededError as exc:
        raise ApiError(
            413,
            ErrorCode.STORAGE_QUOTA_EXCEEDED,
            "Website data storage quota exceeded.",
        ) from exc
    except SessionStorageError as exc:
        logger.error("Website data append failed (%s)", exc.code)
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    except ApiError:
        raise
    except Exception as exc:
        logger.error("Website data append failed (%s)", type(exc).__name__)
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc

    # (6) Best-effort asynchronous notification scheduling after the append.
    _schedule_submission_notifications(
        request,
        session=session,
        envelope=envelope,
        data_payload=data_payload,
        parsed_session=parsed_session,
    )

    # (7) 201 contract envelope with no-store caching.
    return JSONResponse(
        status_code=201,
        content={
            "ok": True,
            "id": envelope.id,
            "collection": envelope.collection,
            "submitted_at": envelope.submitted_at,
        },
        headers={"Cache-Control": "no-store"},
    )


def _parse_read_query(request: Request) -> tuple[str | None, int]:
    """Validate optional ``collection`` and ``limit`` query parameters."""
    params = request.query_params
    collection: str | None = None
    if "collection" in params:
        values = params.getlist("collection")
        if len(values) != 1:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "The request is invalid.",
            )
        try:
            collection = validate_collection_slug(values[0])
        except DataValidationError as exc:
            raise _validation_to_api_error(exc) from exc
    limit = 200
    if "limit" in params:
        values = params.getlist("limit")
        if len(values) != 1:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "The request is invalid.",
            )
        raw_limit = values[0]
        if not _LIMIT_PATTERN.fullmatch(raw_limit):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "The request is invalid.",
            )
        parsed_limit = int(raw_limit)
        if parsed_limit < 1 or parsed_limit > 500:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "The request is invalid.",
            )
        limit = parsed_limit
    return collection, limit


@router.get("/sessions/{session_id}/data")
async def read_session_data(
    session_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Return collection summaries and newest-first stored records (owner-scoped)."""
    parsed_session = _parse_session_id(session_id)
    collection, limit = _parse_read_query(request)
    await _get_session_or_404(db_session, session_id, owner_id=current_user.id)
    store = _get_data_store(request)
    try:
        payload: dict[str, Any] = await store.read_session_data(
            session_id=str(parsed_session),
            collection=collection,
            limit=limit,
        )
    except SessionStorageError as exc:
        logger.error("Website data read failed (%s)", exc.code)
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    except Exception as exc:
        logger.error("Website data read failed (%s)", type(exc).__name__)
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    return JSONResponse(
        status_code=200,
        content=payload,
        headers={"Cache-Control": "no-store"},
    )


def _parse_export_collection(request: Request) -> str | None:
    """Validate the optional single ``collection`` export query parameter."""
    params = request.query_params
    if "collection" not in params:
        return None
    values = params.getlist("collection")
    if len(values) != 1:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "The request is invalid.",
        )
    try:
        return validate_collection_slug(values[0])
    except DataValidationError as exc:
        raise _validation_to_api_error(exc) from exc


@router.get("/sessions/{session_id}/data/stats")
async def read_session_data_stats(
    session_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Return compact submission statistics for an owned session's storage."""
    parsed_session = _parse_session_id(session_id)
    await _get_session_or_404(db_session, session_id, owner_id=current_user.id)
    store = _get_data_store(request)
    try:
        payload: dict[str, Any] = await store.read_session_stats(
            session_id=str(parsed_session),
        )
    except SessionStorageError as exc:
        logger.error("Website data stats failed (%s)", exc.code)
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    except Exception as exc:
        logger.error("Website data stats failed (%s)", type(exc).__name__)
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    return JSONResponse(
        status_code=200,
        content=payload,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/sessions/{session_id}/data/export.csv")
async def export_session_data_csv(
    session_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> Response:
    """Export valid stored submissions as a UTF-8 BOM RFC 4180 CSV file."""
    parsed_session = _parse_session_id(session_id)
    collection = _parse_export_collection(request)
    await _get_session_or_404(db_session, session_id, owner_id=current_user.id)
    store = _get_data_store(request)
    try:
        content = await store.export_session_csv(
            session_id=str(parsed_session),
            collection=collection,
        )
    except SessionStorageError as exc:
        logger.error("Website data CSV export failed (%s)", exc.code)
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    except Exception as exc:
        logger.error("Website data CSV export failed (%s)", type(exc).__name__)
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    short_id = parsed_session.hex[:8]
    filter_part = collection if collection is not None else "all"
    filename = f"aether-{short_id}-{filter_part}.csv"
    return Response(
        content=content,
        status_code=200,
        headers={
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
