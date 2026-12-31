"""Session share kit and QR endpoints (issue #138)."""

import contextlib
import logging
import re
import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.dependencies import get_db_session
from atoms_backend.db.models.session_model import Session
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.auth import AuthenticatedUser
from atoms_backend.services.route_config import load_route_names
from atoms_backend.services.share_kit import (
    QR_DEFAULT_FORMAT,
    QR_DEFAULT_SIZE,
    QR_FORMATS,
    QR_MAX_SIZE,
    QR_MIN_SIZE,
    SHARE_UNAVAILABLE_MESSAGE,
    build_share_kit,
    render_share_qr,
    select_share_route,
)
from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    WorkspaceService,
    parse_session_id,
)
from atoms_backend.settings import settings
from atoms_backend.web.auth_deps import get_current_user

logger = logging.getLogger(__name__)

router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store"}
_SIZE_PATTERN = re.compile(r"^[0-9]{1,4}$")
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


def _get_workspace_service(request: Request) -> WorkspaceService:
    """Return the application workspace service."""
    service: WorkspaceService = request.app.state.workspace_service
    return service


def _invalid_request() -> ApiError:
    """Return the contract 400 invalid_request error."""
    return ApiError(
        400,
        ErrorCode.INVALID_REQUEST,
        _INVALID_REQUEST_MESSAGE,
        headers=_NO_STORE,
    )


def _not_found() -> ApiError:
    """Return the contract 404 session_not_found error."""
    return ApiError(
        404,
        ErrorCode.SESSION_NOT_FOUND,
        "Session not found.",
        headers=_NO_STORE,
    )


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
        logger.error("Failed to load session for share request")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=_NO_STORE,
        ) from exc


async def _load_routes(
    db_session: AsyncSession,
    session_id: uuid.UUID,
) -> list[str]:
    """Load saved custom route names, mapping DB errors to 500."""
    try:
        return await load_route_names(db_session, session_id)
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to load session route config for share request")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=_NO_STORE,
        ) from exc


def _single_query_value(
    request: Request,
    name: str,
) -> tuple[bool, str]:
    """Return whether a query parameter is present and its single value."""
    if name not in request.query_params:
        return False, ""
    values = request.query_params.getlist(name)
    if len(values) != 1:
        raise _invalid_request()
    return True, values[0]


def _parse_qr_query(request: Request) -> tuple[str | None, str, int]:
    """Validate optional route/format/size QR query parameters."""
    present, raw_format = _single_query_value(request, "format")
    if present:
        if raw_format not in QR_FORMATS:
            raise _invalid_request()
        image_format = raw_format
    else:
        image_format = QR_DEFAULT_FORMAT
    present, raw_size = _single_query_value(request, "size")
    if present:
        if _SIZE_PATTERN.fullmatch(raw_size) is None:
            raise _invalid_request()
        size = int(raw_size)
        if size < QR_MIN_SIZE or size > QR_MAX_SIZE:
            raise _invalid_request()
    else:
        size = QR_DEFAULT_SIZE
    present, raw_route = _single_query_value(request, "route")
    route = raw_route if present else None
    return route, image_format, size


@router.get("/sessions/{session_id}/share")
async def get_session_share(
    session_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Return an owned session's Site share kit object."""
    parsed = _parse_session_id_or_404(session_id)
    session = await _load_session(db_session, parsed)
    if session is None or session.owner_id != current_user.id:
        raise _not_found()
    route_names = await _load_routes(db_session, parsed)
    payload = build_share_kit(
        session,
        route_names,
        _get_workspace_service(request),
        settings.public_origin_normalized,
    )
    return JSONResponse(
        status_code=200,
        content=payload,
        headers=_NO_STORE,
    )


@router.get("/sessions/{session_id}/share/qr")
async def get_session_share_qr(
    session_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> Response:
    """Return a QR code image for one current shareable owned session URL."""
    parsed = _parse_session_id_or_404(session_id)
    session = await _load_session(db_session, parsed)
    if session is None or session.owner_id != current_user.id:
        raise _not_found()
    route, image_format, size = _parse_qr_query(request)
    route_names = await _load_routes(db_session, parsed)
    selected = select_share_route(
        session,
        route_names,
        settings.public_origin_normalized,
        route,
    )
    if selected is None:
        raise ApiError(
            409,
            ErrorCode.SHARE_UNAVAILABLE,
            SHARE_UNAVAILABLE_MESSAGE,
            headers=_NO_STORE,
        )
    image = render_share_qr(
        selected.url,
        route_name=selected.name,
        image_format=image_format,
        size=size,
    )
    return Response(
        content=image.content,
        media_type=image.media_type,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": (f'inline; filename="{image.filename}"'),
        },
    )
