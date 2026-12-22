"""Authenticated token-usage monitoring endpoint (issue #121)."""

import contextlib
import logging

from fastapi import APIRouter, Depends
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
from atoms_backend.services.usage import list_session_usage_rows

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/usage/sessions")
async def get_usage_sessions(
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Return provider-aware token usage for every existing session."""
    try:
        rows = await db_session.execute(
            select(Session).order_by(
                Session.updated_at.desc(),
                Session.id.desc(),
            ),
        )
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
        ) from exc
    return JSONResponse(
        status_code=200,
        content={
            "providers": list(CONFIGURED_MODEL_PROVIDERS),
            "session_token_limit": SESSION_TOKEN_LIMIT_TOKENS,
            "sessions": session_usage,
        },
        headers={"Cache-Control": "no-store"},
    )
