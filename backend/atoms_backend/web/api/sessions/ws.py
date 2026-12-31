"""WebSocket session chat endpoint (owner-scoped with active auth revocation)."""

import contextlib
import json
import logging
import uuid
from typing import Any

from fastapi import APIRouter, WebSocket
from fastapi.responses import JSONResponse
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from atoms_backend.db.models.session_model import Plan, PlanStatus, Session
from atoms_backend.errors import ApiError, ErrorCode, error_payload
from atoms_backend.services.auth import (
    AuthenticatedUser,
    AuthStoreUnavailableError,
    validate_active_user_state,
)
from atoms_backend.services.serialization import serialize_plan, serialize_session
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.turn_coordinator import TurnCoordinator
from atoms_backend.services.workspace import InvalidSessionIdError, parse_session_id
from atoms_backend.web.auth_deps import get_current_ws_user

logger = logging.getLogger(__name__)

router = APIRouter()


def _error_frame(code: str, message: str) -> dict[str, Any]:
    """Build a WebSocket error frame."""
    return {"type": "error", "code": code, "message": message}


def _validate_user_message(data: dict[str, Any]) -> tuple[str, str | None] | None:
    """Validate a user_message frame, returning trimmed text and client id."""
    raw_text = data.get("text")
    if not isinstance(raw_text, str):
        return None
    text = raw_text.strip()
    if not text:
        return None
    client_message_id: str | None = None
    if "client_message_id" in data:
        raw_client_id = data["client_message_id"]
        if not isinstance(raw_client_id, str):
            return None
        client_message_id = raw_client_id
    return text, client_message_id


async def _deny_upgrade(
    websocket: WebSocket,
    status_code: int,
    code: ErrorCode,
    message: str,
) -> None:
    """Reject a WebSocket upgrade with an HTTP JSON error response."""
    response = JSONResponse(
        status_code=status_code,
        content=error_payload(code, message),
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )
    try:
        await websocket.send_denial_response(response)
    except RuntimeError:
        await websocket.close(code=1008)


class _SessionGoneError(Exception):
    """Raised when a session disappears between upgrade check and ready."""


async def _session_owned_for_upgrade(
    websocket: WebSocket,
    parsed_session_id: uuid.UUID,
    owner_id: uuid.UUID,
) -> bool:
    """Verify the session exists and is owned by ``owner_id`` BEFORE accept()."""
    factory = websocket.app.state.db_session_factory
    try:
        async with factory() as db_session:
            session = await db_session.get(Session, parsed_session_id)
    except Exception:
        logger.error("Failed to load session for WebSocket upgrade")
        await _deny_upgrade(
            websocket,
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        )
        return False
    if session is None or session.owner_id != owner_id:
        await _deny_upgrade(
            websocket,
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
        )
        return False
    return True


async def _close_socket(websocket: WebSocket, code: int) -> None:
    """Best-effort WebSocket close."""
    with contextlib.suppress(Exception):
        await websocket.close(code=code)


async def _register_connection(
    websocket: WebSocket,
    canonical_id: str,
    parsed_session_id: uuid.UUID,
    hub: SessionHub,
    factory: Any,
    *,
    auth_user: AuthenticatedUser,
    token_hash: str,
) -> bool:
    """Attach the connection and load its fresh ready snapshot in order."""

    async def ready_provider() -> dict[str, Any]:
        async with factory() as db_session:
            session = await db_session.get(Session, parsed_session_id)
            if session is None or session.owner_id != auth_user.id:
                raise _SessionGoneError
            return {"type": "ready", "session": serialize_session(session)}

    async def snapshot_provider(
        ready: dict[str, Any],
    ) -> list[dict[str, Any]]:
        session = ready.get("session")
        status = session.get("status") if isinstance(session, dict) else None
        if status not in {"awaiting_plan", "generating", "queued"}:
            return []
        async with factory() as db_session:
            plan = await db_session.scalar(
                select(Plan)
                .where(
                    Plan.session_id == parsed_session_id,
                    Plan.status == PlanStatus.PENDING,
                )
                .order_by(Plan.created_at.desc())
                .limit(1),
            )
            if plan is None:
                return []
            return [
                {
                    "type": "plan",
                    "session_id": canonical_id,
                    "turn_id": str(plan.turn_id),
                    "plan": serialize_plan(plan),
                },
            ]

    try:
        await hub.connect(
            canonical_id,
            websocket,
            ready_provider=ready_provider,
            snapshot_provider=snapshot_provider,
            user_id=str(auth_user.id),
            token_hash=token_hash,
            auth_version=auth_user.auth_version,
        )
    except _SessionGoneError:
        await _close_socket(websocket, 1008)
        return False
    except Exception:
        logger.error("Failed to register WebSocket session")
        await _close_socket(websocket, 1011)
        return False
    return True


async def _send_error(
    hub: SessionHub,
    session_id: str,
    websocket: WebSocket,
    code: str | ErrorCode,
    message: str,
) -> None:
    """Send an error frame to the requesting connection."""
    code_value = code.value if isinstance(code, ErrorCode) else code
    await hub.send_to(session_id, websocket, _error_frame(code_value, message))


async def _recheck_ws_auth_state(
    websocket: WebSocket,
    canonical_id: str,
    hub: SessionHub,
    auth_user: AuthenticatedUser,
) -> str:
    """Re-verify ``auth:user_state:<user_id>`` on inbound client frames.

    Returns ``"ok"``, ``"revoked"`` (socket closed with 1008), or
    ``"unavailable"`` (error frame sent, no mutation).
    """
    state = websocket.app.state
    pool = getattr(state, "redis_pool", None)
    factory = getattr(state, "db_session_factory", None)
    if pool is None:
        await _send_error(
            hub,
            canonical_id,
            websocket,
            ErrorCode.SERVICE_UNAVAILABLE,
            "The service is temporarily unavailable.",
        )
        return "unavailable"
    try:
        active = await validate_active_user_state(
            pool,
            factory,
            user_id=auth_user.id,
            role=auth_user.role,
            auth_version=auth_user.auth_version,
        )
    except AuthStoreUnavailableError:
        await _send_error(
            hub,
            canonical_id,
            websocket,
            ErrorCode.SERVICE_UNAVAILABLE,
            "The service is temporarily unavailable.",
        )
        return "unavailable"
    if not active:
        await hub.disconnect(canonical_id, websocket, code=1008)
        return "revoked"
    return "ok"


async def _handle_user_message_frame(  # noqa: PLR0911
    websocket: WebSocket,
    canonical_id: str,
    *,
    hub: SessionHub,
    coordinator: TurnCoordinator,
    auth_user: AuthenticatedUser,
    data: dict[str, Any],
) -> bool:
    """Validate and submit a user_message frame; return False to close loop."""
    auth_status = await _recheck_ws_auth_state(websocket, canonical_id, hub, auth_user)
    if auth_status == "revoked":
        return False
    if auth_status != "ok":
        return True

    validated = _validate_user_message(data)
    if validated is None:
        await _send_error(
            hub,
            canonical_id,
            websocket,
            ErrorCode.INVALID_REQUEST,
            "user_message requires non-empty text.",
        )
        return True
    text, client_message_id = validated
    try:
        rejection = await coordinator.handle_user_message(
            canonical_id,
            text,
            client_message_id,
            owner_id=auth_user.id,
            user_role=auth_user.role,
        )
    except Exception:
        logger.error("Failed to accept WebSocket user message")
        await _send_error(
            hub,
            canonical_id,
            websocket,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
        )
        return True
    if rejection is None:
        return True
    code, detail = rejection
    if code == ErrorCode.NOT_AUTHENTICATED.value:
        await hub.disconnect(canonical_id, websocket, code=1008)
        return False
    if code == ErrorCode.SESSION_NOT_FOUND.value:
        code = ErrorCode.INTERNAL_ERROR.value
        detail = "Session is no longer available."
    await _send_error(hub, canonical_id, websocket, code, detail)
    return True


async def _handle_text_frame(  # noqa: PLR0911
    websocket: WebSocket,
    canonical_id: str,
    *,
    hub: SessionHub,
    coordinator: TurnCoordinator,
    auth_user: AuthenticatedUser,
    raw_text: str,
) -> bool:
    """Parse and dispatch one client JSON text frame; return False if closed."""
    try:
        data: Any = json.loads(raw_text)
    except json.JSONDecodeError:
        await _send_error(
            hub,
            canonical_id,
            websocket,
            ErrorCode.INVALID_REQUEST,
            "Frames must be valid JSON.",
        )
        return True
    if not isinstance(data, dict):
        await _send_error(
            hub,
            canonical_id,
            websocket,
            ErrorCode.INVALID_REQUEST,
            "Frames must be JSON objects.",
        )
        return True
    frame_type = data.get("type")
    if frame_type == "user_message":
        return await _handle_user_message_frame(
            websocket,
            canonical_id,
            hub=hub,
            coordinator=coordinator,
            auth_user=auth_user,
            data=data,
        )
    if frame_type == "cancel":
        auth_status = await _recheck_ws_auth_state(
            websocket,
            canonical_id,
            hub,
            auth_user,
        )
        if auth_status == "revoked":
            return False
        if auth_status != "ok":
            return True
        try:
            await coordinator.cancel(canonical_id)
        except Exception:
            logger.error("Failed to cancel WebSocket turn")
            await _send_error(
                hub,
                canonical_id,
                websocket,
                ErrorCode.INTERNAL_ERROR,
                "Internal server error.",
            )
        return True
    await _send_error(
        hub,
        canonical_id,
        websocket,
        ErrorCode.INVALID_REQUEST,
        "Unsupported frame type.",
    )
    return True


@router.websocket("/sessions/{session_id}/ws")
async def session_websocket(  # noqa: C901
    websocket: WebSocket,
    session_id: str,
) -> None:
    """Live chat and session event stream for one owner-scoped session."""
    try:
        auth_user, token_hash = get_current_ws_user(websocket)
    except ApiError:
        await _deny_upgrade(
            websocket,
            401,
            ErrorCode.NOT_AUTHENTICATED,
            "Authentication required.",
        )
        return

    try:
        parsed = parse_session_id(session_id)
    except InvalidSessionIdError:
        await _deny_upgrade(
            websocket,
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
        )
        return
    canonical_id = str(parsed)
    if not await _session_owned_for_upgrade(websocket, parsed, auth_user.id):
        return

    await websocket.accept()
    app_state = websocket.app.state
    hub: SessionHub = app_state.session_hub
    coordinator: TurnCoordinator = app_state.turn_coordinator
    if not await _register_connection(
        websocket,
        canonical_id,
        parsed,
        hub,
        app_state.db_session_factory,
        auth_user=auth_user,
        token_hash=token_hash,
    ):
        return

    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break
            if message["type"] != "websocket.receive":
                continue
            raw_text = message.get("text")
            if raw_text is None:
                await _send_error(
                    hub,
                    canonical_id,
                    websocket,
                    ErrorCode.INVALID_REQUEST,
                    "Only JSON text frames are supported.",
                )
                continue
            keep_open = await _handle_text_frame(
                websocket,
                canonical_id,
                hub=hub,
                coordinator=coordinator,
                auth_user=auth_user,
                raw_text=raw_text,
            )
            if not keep_open:
                break
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.error("Unexpected WebSocket session error")
    finally:
        await hub.disconnect(canonical_id, websocket)
