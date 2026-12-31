"""Per-session new-submission notification configuration endpoints (#140)."""

import asyncio
import contextlib
import logging
import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.dependencies import get_db_session
from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.auth import AuthenticatedUser
from atoms_backend.services.notification_settings import (
    NotificationSettingsValidationError,
    load_notification_settings,
    parse_notification_settings_payload,
    replace_notification_settings,
    serialize_notification_settings,
    unavailable_channel_message,
)
from atoms_backend.services.workspace import InvalidSessionIdError, parse_session_id
from atoms_backend.web.auth_deps import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter()

_NO_STORE = {"Cache-Control": "no-store"}
_DELETION_STATUSES = frozenset(
    {
        SessionStatus.DELETING,
        SessionStatus.DELETE_READY,
        SessionStatus.DELETE_FAILED,
    },
)
_DELETING_MESSAGE = "This session is being deleted."
_INVALID_REQUEST_MESSAGE = "The request is invalid."


def _parse_session_id_or_404(raw_session_id: str) -> uuid.UUID:
    """Parse a session id path parameter or raise 404 session_not_found."""
    try:
        return parse_session_id(raw_session_id)
    except InvalidSessionIdError as exc:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
            headers=_NO_STORE,
        ) from exc


async def _load_session(
    db_session: AsyncSession,
    session_id: uuid.UUID,
) -> Session | None:
    """Load a session row, mapping unexpected DB errors to 500."""
    try:
        return await db_session.get(Session, session_id)
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to load session for notification settings")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=_NO_STORE,
        ) from exc


@router.get("/sessions/{session_id}/notifications")
async def get_session_notifications(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Return an owned session's notification configuration plus availability."""
    parsed = _parse_session_id_or_404(session_id)
    session = await _load_session(db_session, parsed)
    if session is None or session.owner_id != current_user.id:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
            headers=_NO_STORE,
        )
    try:
        config = await load_notification_settings(db_session, parsed)
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to load session notification settings")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=_NO_STORE,
        ) from exc
    return JSONResponse(
        status_code=200,
        content=serialize_notification_settings(parsed, config),
        headers=_NO_STORE,
    )


def _is_json_content_type(content_type: str | None) -> bool:
    """Return whether Content-Type is application/json (charset allowed)."""
    if not content_type:
        return False
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json"


async def _read_request_body(request: Request) -> bytes:
    """Read the request body, mapping read failures to 400 invalid_request."""
    try:
        raw_body = await request.body()
    except Exception as exc:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            _INVALID_REQUEST_MESSAGE,
            headers=_NO_STORE,
        ) from exc
    return raw_body


@router.put("/sessions/{session_id}/notifications")
async def put_session_notifications(
    session_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Atomically replace an owned session's notification configuration."""
    parsed = _parse_session_id_or_404(session_id)
    coordinator = request.app.state.turn_coordinator
    async with coordinator.session_order_lock(str(parsed)):
        session = await _load_session(db_session, parsed)
        if session is None or session.owner_id != current_user.id:
            raise ApiError(
                404,
                ErrorCode.SESSION_NOT_FOUND,
                "Session not found.",
                headers=_NO_STORE,
            )
        if session.status in _DELETION_STATUSES:
            raise ApiError(
                409,
                ErrorCode.SESSION_DELETING,
                _DELETING_MESSAGE,
                headers=_NO_STORE,
            )
        if not _is_json_content_type(request.headers.get("content-type")):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Content-Type must be application/json.",
                headers=_NO_STORE,
            )
        raw_body = await _read_request_body(request)
        try:
            config = parse_notification_settings_payload(raw_body)
        except NotificationSettingsValidationError as exc:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                _INVALID_REQUEST_MESSAGE,
                headers=_NO_STORE,
            ) from exc
        unavailable_message = unavailable_channel_message(config)
        if unavailable_message is not None:
            raise ApiError(
                409,
                ErrorCode.NOTIFICATION_CHANNEL_UNAVAILABLE,
                unavailable_message,
                headers=_NO_STORE,
            )
        try:
            await replace_notification_settings(db_session, parsed, config)
            await db_session.commit()
        except asyncio.CancelledError:
            with contextlib.suppress(Exception):
                await db_session.rollback()
            raise
        except Exception as exc:
            with contextlib.suppress(Exception):
                await db_session.rollback()
            logger.error("Failed to persist session notification settings")
            raise ApiError(
                500,
                ErrorCode.INTERNAL_ERROR,
                "Internal server error.",
                headers=_NO_STORE,
            ) from exc
        return JSONResponse(
            status_code=200,
            content=serialize_notification_settings(parsed, config),
            headers=_NO_STORE,
        )
