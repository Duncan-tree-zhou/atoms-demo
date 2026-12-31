"""Session REST endpoints."""

import contextlib
import hashlib
import json
import logging
import shutil
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.constants import (
    DEFAULT_MAX_RETAINED_SESSIONS,
    DEFAULT_SESSION_TITLE,
    GLOBAL_MAX_RETAINED_SESSIONS,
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
from atoms_backend.db.models.user_model import User
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.activity_sanitize import has_unpaired_surrogate
from atoms_backend.services.auth import AuthenticatedUser
from atoms_backend.services.path_sanitizer import AssistantPathSanitizer
from atoms_backend.services.serialization import (
    render_session_transcript_markdown,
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
from atoms_backend.time_utils import next_after, utc_now
from atoms_backend.web.auth_deps import get_current_user, get_owned_session_or_404

logger = logging.getLogger(__name__)

router = APIRouter()

_MISSING = object()
_DELETION_STATUSES = frozenset(
    {
        SessionStatus.DELETING,
        SessionStatus.DELETE_READY,
        SessionStatus.DELETE_FAILED,
    },
)
_DELETING_MESSAGE = "This session is being deleted."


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


def _reject_json_constant(value: str) -> Any:
    """Reject non-standard JSON NaN/Infinity constants."""
    raise ValueError(value)


def _is_json_content_type(content_type: str | None) -> bool:
    """Return whether Content-Type is application/json (charset allowed)."""
    if not content_type:
        return False
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json"


async def _parse_rename_body(request: Request) -> str:
    """Parse and validate the PATCH /api/sessions/{id} rename title."""
    if not _is_json_content_type(request.headers.get("content-type")):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Content-Type must be application/json.",
        )
    raw_body = await request.body()
    if not raw_body:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Request body must be valid JSON.",
        )
    try:
        payload: Any = json.loads(
            raw_body,
            parse_constant=_reject_json_constant,
        )
    except (
        json.JSONDecodeError,
        UnicodeDecodeError,
        ValueError,
        RecursionError,
    ) as exc:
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
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "title is required.",
        )
    if not isinstance(raw_title, str):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "title must be a string.",
        )
    title = raw_title.strip()
    if not title:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "title must not be empty.",
        )
    if has_unpaired_surrogate(title) or "\x00" in title:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "title contains invalid characters.",
        )
    if len(title) > MAX_TITLE_LENGTH:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"title must be at most {MAX_TITLE_LENGTH} characters.",
        )
    return title


def _owner_session_lock_key(owner_id: uuid.UUID) -> int:
    """Derive a deterministic signed 64-bit PostgreSQL advisory lock key per owner."""
    digest = hashlib.sha256(f"atoms-owner-sessions:{owner_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _session_limit_message(limit: int) -> str:
    """Return the exact contract message for a per-user retained-session limit."""
    return (
        f"Session limit reached ({limit}). Delete a session before creating a new one."
    )


def _global_session_limit_message() -> str:
    """Return the exact contract message for the global platform session cap."""
    return (
        "Platform session capacity reached. "
        "Please contact an administrator or delete unused sessions."
    )


@router.post("/sessions", status_code=201)
async def create_session(
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    workspace_service: WorkspaceService = Depends(get_workspace_service),
) -> JSONResponse:
    """Create a new owner-scoped session and initialize its workspace."""
    title = await _parse_create_body(request)
    # Fixed deadlock-free lock order: per-owner advisory lock -> global advisory lock.
    await db_session.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"),
        {"lock_key": _owner_session_lock_key(current_user.id)},
    )
    user_row = await db_session.get(User, current_user.id)
    if user_row is None or not user_row.is_active:
        await db_session.rollback()
        raise ApiError(
            401,
            ErrorCode.NOT_AUTHENTICATED,
            "Authentication required.",
            headers={"Cache-Control": "no-store"},
        )
    owner_limit = int(user_row.max_retained_sessions)
    owner_count = await db_session.scalar(
        select(func.count())
        .select_from(Session)
        .where(Session.owner_id == current_user.id),
    )
    if int(owner_count or 0) >= owner_limit:
        await db_session.rollback()
        raise ApiError(
            409,
            ErrorCode.SESSION_LIMIT_REACHED,
            _session_limit_message(owner_limit),
        )
    await db_session.execute(
        text("SELECT pg_advisory_xact_lock(:lock_key)"),
        {"lock_key": SESSION_CREATION_ADVISORY_LOCK_KEY},
    )
    global_count = await db_session.scalar(select(func.count()).select_from(Session))
    if int(global_count or 0) >= GLOBAL_MAX_RETAINED_SESSIONS:
        await db_session.rollback()
        raise ApiError(
            409,
            ErrorCode.SESSION_LIMIT_REACHED,
            _global_session_limit_message(),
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
        owner_id=current_user.id,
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
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict[str, object]:
    """List the caller's own sessions ordered by updated_at descending."""
    user_row = await db_session.get(User, current_user.id)
    limit = (
        int(user_row.max_retained_sessions)
        if user_row is not None
        else DEFAULT_MAX_RETAINED_SESSIONS
    )
    rows = await db_session.execute(
        select(Session)
        .where(Session.owner_id == current_user.id)
        .order_by(Session.updated_at.desc(), Session.id.desc()),
    )
    sessions = list(rows.scalars().fetchall())
    return {
        "sessions": [serialize_session(session) for session in sessions],
        "limit": limit,
    }


@router.get("/sessions/{session_id}")
async def get_session(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict[str, object]:
    """Return one owned session's current state."""
    parsed = _parse_session_id_or_404(session_id)
    session = await get_owned_session_or_404(db_session, parsed, current_user)
    return serialize_session(session)


@router.patch("/sessions/{session_id}")
async def rename_session(
    session_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Rename an owned session and broadcast the updated Session frame."""
    parsed = _parse_session_id_or_404(session_id)
    coordinator: TurnCoordinator = request.app.state.turn_coordinator
    session_hub = request.app.state.session_hub
    async with coordinator.session_order_lock(str(parsed)):
        try:
            session = await db_session.get(Session, parsed)
        except Exception as exc:
            with contextlib.suppress(Exception):
                await db_session.rollback()
            logger.error("Failed to load session for rename")
            raise ApiError(
                500,
                ErrorCode.INTERNAL_ERROR,
                "Internal server error.",
            ) from exc
        if session is None or session.owner_id != current_user.id:
            raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
        if session.status in _DELETION_STATUSES:
            raise ApiError(409, ErrorCode.SESSION_DELETING, _DELETING_MESSAGE)
        title = await _parse_rename_body(request)
        session.title = title
        session.title_source = TitleSource.CALLER
        session.updated_at = next_after(session.updated_at, utc_now())
        payload = serialize_session(session)
        try:
            await db_session.commit()
        except Exception as exc:
            with contextlib.suppress(Exception):
                await db_session.rollback()
            logger.error("Failed to commit session rename")
            raise ApiError(
                500,
                ErrorCode.INTERNAL_ERROR,
                "Internal server error.",
            ) from exc
        await session_hub.broadcast(
            str(parsed),
            {"type": "session", "session": payload},
        )
    return JSONResponse(
        status_code=200,
        content=payload,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/sessions/{session_id}/messages")
async def list_session_messages(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    workspace_service: WorkspaceService = Depends(get_workspace_service),
) -> dict[str, object]:
    """Return an owned session's message history oldest first."""
    parsed = _parse_session_id_or_404(session_id)
    await get_owned_session_or_404(db_session, parsed, current_user)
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


@router.get("/sessions/{session_id}/transcript.md")
async def export_session_transcript(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    workspace_service: WorkspaceService = Depends(get_workspace_service),
) -> Response:
    """Download an owned session's conversation as a Markdown attachment."""
    parsed = _parse_session_id_or_404(session_id)
    try:
        session = await db_session.get(Session, parsed)
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to load session for transcript export")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    if session is None or session.owner_id != current_user.id:
        raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
    try:
        rows = await db_session.execute(
            select(Message)
            .where(Message.session_id == parsed)
            .order_by(Message.created_at.asc(), Message.id.asc()),
        )
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to load messages for transcript export")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    messages = list(rows.scalars().fetchall())
    workspace_path: Path | None = None
    with contextlib.suppress(Exception):
        workspace_path = workspace_service.workspace_path(parsed)
    assistant_sanitizer = AssistantPathSanitizer.for_workspace(
        workspace_path=workspace_path,
        session_id=str(parsed),
        data_dir=workspace_service.data_dir,
    )
    content = render_session_transcript_markdown(
        session,
        messages,
        assistant_path_sanitizer=assistant_sanitizer,
    )
    return Response(
        content=content,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="aether-{str(parsed)[:8]}-transcript.md"'
            ),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/sessions/{session_id}/turns")
async def list_session_turns(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> dict[str, object]:
    """Return an owned session's persisted turn history oldest first."""
    parsed = _parse_session_id_or_404(session_id)
    await get_owned_session_or_404(db_session, parsed, current_user)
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
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> JSONResponse:
    """Approve the current pending plan and start an execution turn."""
    parsed = _parse_session_id_or_404(session_id)
    coordinator: TurnCoordinator = request.app.state.turn_coordinator
    session_json = await coordinator.approve_plan(
        str(parsed),
        plan_id,
        owner_id=current_user.id,
        user_role=current_user.role,
    )
    return JSONResponse(status_code=202, content=session_json)
