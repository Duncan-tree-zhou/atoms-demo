"""Per-session custom published-site route config endpoints (issue #121)."""

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.dependencies import get_db_session
from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.auth import AuthenticatedUser
from atoms_backend.services.published_aliases import (
    ALIAS_CANCEL_WAIT_SECONDS,
    AliasSyncRollback,
    PublishedAliasConflictError,
    PublishedAliasError,
    await_task_cancellation_safe,
    rollback_alias_changes_cancellation_safe,
    rollback_session_cancellation_safe,
    sync_alias_mappings,
)
from atoms_backend.services.route_config import (
    RouteNameConflictError,
    build_route_config,
    ensure_unique_request_names,
    load_route_names,
    replace_route_names,
    validate_config_route_names,
)
from atoms_backend.services.route_names import RouteNameValidationError
from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    WorkspaceService,
    parse_session_id,
)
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
_CONFLICT_MESSAGE = "Route name is already in use."
_DELETING_MESSAGE = "This session is being deleted."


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


def _get_workspace_service(request: Request) -> WorkspaceService:
    """Return the application workspace service."""
    service: WorkspaceService = request.app.state.workspace_service
    return service


def _conflict_error() -> ApiError:
    """Return the exact contract route-name conflict error."""
    return ApiError(409, ErrorCode.ROUTE_NAME_CONFLICT, _CONFLICT_MESSAGE)


def _reject_json_constant(value: str) -> Any:
    """Reject non-standard JSON NaN/Infinity constants."""
    raise ValueError(value)


def _is_json_content_type(content_type: str | None) -> bool:
    """Return whether Content-Type is application/json (charset allowed)."""
    if not content_type:
        return False
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json"


async def _parse_route_names_body(request: Request) -> object:
    """Parse the PUT config JSON body and return the raw route_names value."""
    if not _is_json_content_type(request.headers.get("content-type")):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Content-Type must be application/json.",
        )
    raw_body = await request.body()
    if not raw_body:
        raise ApiError(
            400, ErrorCode.INVALID_REQUEST, "Request body must be valid JSON."
        )
    try:
        payload: Any = json.loads(
            raw_body,
            parse_constant=_reject_json_constant,
        )
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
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
    if "route_names" not in payload:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "route_names is required.",
        )
    return payload["route_names"]


@contextlib.asynccontextmanager
async def _session_config_lock(
    request: Request,
    session_id: uuid.UUID,
) -> AsyncIterator[None]:
    """Serialize config updates with publish/deletion for one session."""
    coordinator = request.app.state.turn_coordinator
    async with coordinator.session_order_lock(str(session_id)):
        yield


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
        logger.error("Failed to load session for route config")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc


@router.get("/sessions/{session_id}/config")
async def get_session_config(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Return an owned session's route configuration object."""
    parsed = _parse_session_id_or_404(session_id)
    session = await _load_session(db_session, parsed)
    if session is None or session.owner_id != current_user.id:
        raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
    try:
        route_names = await load_route_names(db_session, parsed)
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to load session route config")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    return JSONResponse(
        status_code=200,
        content=build_route_config(
            str(parsed),
            route_names,
            settings.public_origin_normalized,
        ),
        headers={"Cache-Control": "no-store"},
    )


async def _parse_and_validate_route_names(request: Request) -> list[str]:
    """Parse the request body and validate/normalize submitted route names."""
    raw_names = await _parse_route_names_body(request)
    try:
        normalized_names = validate_config_route_names(raw_names)
    except RouteNameValidationError as exc:
        raise ApiError(400, ErrorCode.INVALID_REQUEST, str(exc)) from exc
    # validate_config_route_names enforces max 1 name, so repeated names in
    # one request are necessarily more than 1 item and already rejected as
    # 400 invalid_request before this uniqueness check can raise 409.
    try:
        ensure_unique_request_names(normalized_names)
    except RouteNameConflictError as exc:
        raise _conflict_error() from exc
    return normalized_names


async def _apply_config_change(
    *,
    db_session: AsyncSession,
    workspace_service: WorkspaceService,
    parsed: uuid.UUID,
    normalized_names: list[str],
) -> None:
    """Persist route names, sync alias mappings, and roll back on failure."""
    alias_rollback: AliasSyncRollback | None = None
    try:
        await replace_route_names(db_session, parsed, normalized_names)
    except asyncio.CancelledError:
        await rollback_session_cancellation_safe(db_session)
        raise
    except RouteNameConflictError as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        raise _conflict_error() from exc
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to persist session route config")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    sync_task: asyncio.Task[AliasSyncRollback] = asyncio.create_task(
        asyncio.to_thread(
            sync_alias_mappings,
            workspace_service.published_root(),
            str(parsed),
            normalized_names,
        ),
    )
    try:
        alias_rollback = await asyncio.shield(sync_task)
    except PublishedAliasConflictError as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        raise _conflict_error() from exc
    except PublishedAliasError as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to sync published route aliases")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc
    except asyncio.CancelledError:
        completed, result = await await_task_cancellation_safe(
            sync_task,
            timeout_seconds=ALIAS_CANCEL_WAIT_SECONDS,
            timeout_event=(
                "Route config alias sync did not finish after cancellation: "
                "event=alias_sync_cancel_timeout"
            ),
        )
        await rollback_session_cancellation_safe(db_session)
        if completed and isinstance(result, AliasSyncRollback):
            await rollback_alias_changes_cancellation_safe(result)
        raise
    try:
        await db_session.commit()
    except asyncio.CancelledError:
        await rollback_session_cancellation_safe(db_session)
        await rollback_alias_changes_cancellation_safe(alias_rollback)
        raise
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        await rollback_alias_changes_cancellation_safe(alias_rollback)
        logger.error("Failed to commit session route config")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        ) from exc


@router.put("/sessions/{session_id}/config")
async def put_session_config(
    session_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Atomically replace an owned session's custom route aliases."""
    parsed = _parse_session_id_or_404(session_id)
    workspace_service = _get_workspace_service(request)
    async with _session_config_lock(request, parsed):
        session = await _load_session(db_session, parsed)
        if session is None or session.owner_id != current_user.id:
            raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
        if session.status in _DELETION_STATUSES:
            raise ApiError(409, ErrorCode.SESSION_DELETING, _DELETING_MESSAGE)
        normalized_names = await _parse_and_validate_route_names(request)
        await _apply_config_change(
            db_session=db_session,
            workspace_service=workspace_service,
            parsed=parsed,
            normalized_names=normalized_names,
        )
        return JSONResponse(
            status_code=200,
            content=build_route_config(
                str(parsed),
                normalized_names,
                settings.public_origin_normalized,
            ),
            headers={"Cache-Control": "no-store"},
        )
