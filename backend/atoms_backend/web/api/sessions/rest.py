"""Session REST endpoints."""

import contextlib
import json
import shutil
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.constants import (
    DEFAULT_SESSION_TITLE,
    MAX_RETAINED_SESSIONS,
    MAX_TITLE_LENGTH,
    SESSION_CREATION_ADVISORY_LOCK_KEY,
)
from atoms_backend.db.dependencies import get_db_session
from atoms_backend.db.models.session_model import (
    Message,
    Plan,
    Session,
    SessionStatus,
    TitleSource,
    Turn,
    TurnActivity,
    TurnProgress,
)
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.path_sanitizer import AssistantPathSanitizer
from atoms_backend.services.serialization import (
    serialize_message,
    serialize_session,
    serialize_turn,
)
from atoms_backend.services.turn_coordinator import TurnCoordinator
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


def _session_limit_message() -> str:
    """Return the exact contract message for the retained-session limit."""
    return (
        f"Session limit reached ({MAX_RETAINED_SESSIONS}). "
        "Delete a session before creating a new one."
    )


@router.post("/sessions", status_code=201)
async def create_session(
    request: Request,
    db_session: AsyncSession = Depends(get_db_session),
    workspace_service: WorkspaceService = Depends(get_workspace_service),
) -> JSONResponse:
    """Create a new session and initialize its workspace."""
    title = await _parse_create_body(request)
    await db_session.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"),
        {"lock_key": SESSION_CREATION_ADVISORY_LOCK_KEY},
    )
    retained_count = await db_session.scalar(select(func.count()).select_from(Session))
    if int(retained_count or 0) >= MAX_RETAINED_SESSIONS:
        await db_session.rollback()
        raise ApiError(
            409,
            ErrorCode.SESSION_LIMIT_REACHED,
            _session_limit_message(),
        )
    session_id = uuid.uuid4()
    try:
        workspace = workspace_service.create_session_workspace(session_id)
    except WorkspaceError as exc:
        await db_session.rollback()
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
    return {
        "sessions": [serialize_session(session) for session in sessions],
        "limit": MAX_RETAINED_SESSIONS,
    }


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
    workspace_service: WorkspaceService = Depends(get_workspace_service),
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
    workspace_path: Path | None = None
    with contextlib.suppress(Exception):
        workspace_path = workspace_service.workspace_path(parsed)
    assistant_sanitizer = AssistantPathSanitizer.for_workspace(
        workspace_path=workspace_path,
        session_id=str(parsed),
        data_dir=workspace_service.data_dir,
    )
    return {
        "messages": [
            serialize_message(
                message,
                assistant_path_sanitizer=assistant_sanitizer,
            )
            for message in messages
        ],
    }


@router.get("/sessions/{session_id}/turns")
async def list_session_turns(
    session_id: str,
    db_session: AsyncSession = Depends(get_db_session),
) -> dict[str, object]:
    """Return a session's persisted turn history oldest first."""
    parsed = _parse_session_id_or_404(session_id)
    session = await db_session.get(Session, parsed)
    if session is None:
        raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
    rows = await db_session.execute(
        select(Turn)
        .where(Turn.session_id == parsed)
        .order_by(Turn.created_at.asc(), Turn.turn_id.asc()),
    )
    turns = list(rows.scalars().fetchall())
    if not turns:
        return {"turns": []}
    turn_ids = [turn.turn_id for turn in turns]
    plan_rows = await db_session.execute(
        select(Plan)
        .where(Plan.session_id == parsed)
        .order_by(Plan.created_at.asc(), Plan.plan_id.asc()),
    )
    plans_by_turn: dict[Any, Any] = {}
    for plan in plan_rows.scalars().fetchall():
        plans_by_turn[plan.turn_id] = plan
    progress_rows = await db_session.execute(
        select(TurnProgress).where(TurnProgress.turn_id.in_(turn_ids)),
    )
    progress_by_turn = {
        row.turn_id: row.progress for row in progress_rows.scalars().fetchall()
    }
    activity_rows = await db_session.execute(
        select(TurnActivity)
        .where(TurnActivity.turn_id.in_(turn_ids))
        .order_by(TurnActivity.turn_id.asc(), TurnActivity.position.asc()),
    )
    activity_by_turn: dict[Any, list[dict[str, object]]] = {}
    for row in activity_rows.scalars().fetchall():
        item: dict[str, object]
        if row.kind == "thinking":
            item = {
                "kind": "thinking",
                "step": row.step,
                "text": row.text or "",
            }
        elif row.kind == "tool_call":
            item = {
                "kind": "tool_call",
                "step": row.step,
                "call_id": row.call_id or "",
                "name": row.name or "unknown",
                "arguments": row.arguments or "",
            }
        else:
            item = {
                "kind": "tool_result",
                "step": row.step,
                "call_id": row.call_id or "",
                "name": row.name or "unknown",
                "is_error": bool(row.is_error),
                "summary": row.summary or "",
            }
        activity_by_turn.setdefault(row.turn_id, []).append(item)
    now = utc_now()
    return {
        "turns": [
            serialize_turn(
                turn,
                plan=plans_by_turn.get(turn.turn_id),
                progress=progress_by_turn.get(turn.turn_id),
                activity=activity_by_turn.get(turn.turn_id, []),
                truncated=turn.activity_truncated,
                now=now,
            )
            for turn in turns
        ],
    }


@router.post("/sessions/{session_id}/plans/{plan_id}/approve", status_code=202)
async def approve_plan(
    session_id: str,
    plan_id: str,
    request: Request,
) -> JSONResponse:
    """Approve the current pending plan and start an execution turn."""
    parsed = _parse_session_id_or_404(session_id)
    coordinator: TurnCoordinator = request.app.state.turn_coordinator
    session_json = await coordinator.approve_plan(str(parsed), plan_id)
    return JSONResponse(status_code=202, content=session_json)
