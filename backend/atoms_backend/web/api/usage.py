"""Admin-only token-usage monitoring endpoint (GET /api/usage/sessions)."""

import contextlib
import logging
import uuid

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.constants import (
    CONFIGURED_MODEL_PROVIDERS,
    SESSION_TOKEN_LIMIT_TOKENS,
)
from atoms_backend.db.dependencies import get_db_session
from atoms_backend.db.models.session_model import Session
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.auth import AuthenticatedUser
from atoms_backend.services.usage import list_session_usage_rows
from atoms_backend.services.workspace import InvalidSessionIdError, parse_session_id
from atoms_backend.web.auth_deps import require_admin

logger = logging.getLogger(__name__)

router = APIRouter()

_ADMIN_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


def parse_optional_owner_id_query(request: Request) -> uuid.UUID | None:
    """Validate optional single ``owner_id`` UUID query parameter."""
    params = request.query_params
    if "owner_id" not in params:
        return None
    values = params.getlist("owner_id")
    if len(values) != 1 or not values[0]:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "owner_id must be a valid UUID.",
            headers=dict(_ADMIN_HEADERS),
        )
    try:
        return parse_session_id(values[0])
    except InvalidSessionIdError as exc:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "owner_id must be a valid UUID.",
            headers=dict(_ADMIN_HEADERS),
        ) from exc


async def build_usage_sessions_response(
    request: Request,
    db_session: AsyncSession,
) -> JSONResponse:
    """Shared handler for ``GET /api/usage/sessions`` and admin alias."""
    owner_filter = parse_optional_owner_id_query(request)
    try:
        stmt = select(Session)
        if owner_filter is not None:
            stmt = stmt.where(Session.owner_id == owner_filter)
        stmt = stmt.order_by(Session.updated_at.desc(), Session.id.desc())
        rows = await db_session.execute(stmt)
        sessions = list(rows.scalars().fetchall())
        session_usage = await list_session_usage_rows(db_session, sessions)
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to load session usage")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=dict(_ADMIN_HEADERS),
        ) from exc
    return JSONResponse(
        status_code=200,
        content={
            "providers": list(CONFIGURED_MODEL_PROVIDERS),
            "session_token_limit": SESSION_TOKEN_LIMIT_TOKENS,
            "sessions": session_usage,
        },
        headers=dict(_ADMIN_HEADERS),
    )


@router.get("/usage/sessions")
async def get_usage_sessions(
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Return provider-aware token usage for retained sessions (admin only)."""
    return await build_usage_sessions_response(request, db_session)
