"""Session REST endpoints."""

import json
import shutil
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.constants import (
    DEFAULT_SESSION_TITLE,
    MAX_TITLE_LENGTH,
)
from atoms_backend.db.dependencies import get_db_session
from atoms_backend.db.models.session_model import (
    Message,
    Session,
    SessionStatus,
    TitleSource,
)
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.serialization import (
    serialize_message,
    serialize_session,
)
from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    WorkspaceError,
    WorkspaceService,
    parse_session_id,
)
from atoms_backend.time_utils import utc_now

router = APIRouter()

_MISSING = object()


def get_workspace_service(request: Request) -> WorkspaceService:
    """Return the application workspace service."""
    service: WorkspaceService = request.app.state.workspace_service
    return service


def _parse_session_id_or_404(raw_session_id: str) -> uuid.UUID:
    """Parse a session id path parameter or raise 404 session_not_found."""
    try:
        return parse_session_id(raw_session_id)
    except InvalidSessionIdError as exc:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
        ) from exc


async def _parse_create_body(request: Request) -> str | None:
    """Parse and validate the optional POST /api/sessions body title."""
    raw_body = await request.body()
    if not raw_body.strip():
        return None
    try:
        payload: Any = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Request body must be valid JSON.",
        ) from exc
    if not isinstance(payload, dict):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Request body must be a JSON object.",
        )
    raw_title = payload.get("title", _MISSING)
    if raw_title is _MISSING:
        return None
    if not isinstance(raw_title, str):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "title must be a string.",
        )
    title = raw_title.strip()
    if not title:
        return None
    if len(title) > MAX_TITLE_LENGTH:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"title must be at most {MAX_TITLE_LENGTH} characters.",
        )
    return title


@router.post("/sessions", status_code=201)
async def create_session(
    request: Request,
    db_session: AsyncSession = Depends(get_db_session),
    workspace_service: WorkspaceService = Depends(get_workspace_service),
) -> JSONResponse:
    """Create a new session and initialize its workspace."""
    title = await _parse_create_body(request)
    session_id = uuid.uuid4()
    try:
        workspace = workspace_service.create_session_workspace(session_id)
    except WorkspaceError as exc:
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Could not create the session workspace.",
        ) from exc

    now = utc_now()
    session = Session(
        id=session_id,
        title=title if title is not None else DEFAULT_SESSION_TITLE,
        title_source=(TitleSource.CALLER if title is not None else TitleSource.DEFAULT),
        status=SessionStatus.IDLE,
        published_url=None,
        published_at=None,
        last_error=None,
        created_at=now,
        updated_at=now,
    )
    try:
        db_session.add(session)
        await db_session.commit()
        payload = serialize_session(session)
    except Exception as exc:
        await db_session.rollback()
        shutil.rmtree(workspace, ignore_errors=True)
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Could not create the session.",
        ) from exc
    return JSONResponse(status_code=201, content=payload)


@router.get("/sessions")
async def list_sessions(
    db_session: AsyncSession = Depends(get_db_session),
) -> dict[str, object]:
    """List all sessions ordered by updated_at descending."""
    rows = await db_session.execute(
        select(Session).order_by(Session.updated_at.desc(), Session.id.desc()),
    )
    sessions = list(rows.scalars().fetchall())
    return {"sessions": [serialize_session(session) for session in sessions]}


@router.get("/sessions/{session_id}")
async def get_session(
    session_id: str,
    db_session: AsyncSession = Depends(get_db_session),
) -> dict[str, object]:
    """Return one session's current state."""
    parsed = _parse_session_id_or_404(session_id)
    session = await db_session.get(Session, parsed)
    if session is None:
        raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
    return serialize_session(session)


@router.get("/sessions/{session_id}/messages")
async def list_session_messages(
    session_id: str,
    db_session: AsyncSession = Depends(get_db_session),
) -> dict[str, object]:
    """Return a session's message history oldest first."""
    parsed = _parse_session_id_or_404(session_id)
    session = await db_session.get(Session, parsed)
    if session is None:
        raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
    rows = await db_session.execute(
        select(Message)
        .where(Message.session_id == parsed)
        .order_by(Message.created_at.asc(), Message.id.asc()),
    )
    messages = list(rows.scalars().fetchall())
    return {"messages": [serialize_message(message) for message in messages]}
