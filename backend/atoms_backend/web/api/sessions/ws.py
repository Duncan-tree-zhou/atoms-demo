"""WebSocket session chat endpoint."""

import contextlib
import json
import logging
from typing import Any

from fastapi import APIRouter, WebSocket
from fastapi.responses import JSONResponse
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from atoms_backend.db.models.session_model import Plan, PlanStatus, Session
from atoms_backend.errors import ErrorCode, error_payload
from atoms_backend.services.serialization import serialize_plan, serialize_session
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.turn_coordinator import TurnCoordinator
from atoms_backend.services.workspace import InvalidSessionIdError, parse_session_id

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
    )
    try:
        await websocket.send_denial_response(response)
    except RuntimeError:
        await websocket.close(code=1008)


class _SessionGoneError(Exception):
    """Raised when a session disappears between upgrade check and ready."""


async def _session_exists_for_upgrade(
    websocket: WebSocket,
    parsed_session_id: Any,
) -> bool:
    """Check the session for an upgrade or send the appropriate denial."""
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
    if session is None:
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
    parsed_session_id: Any,
    hub: SessionHub,
    factory: Any,
) -> bool:
    """Attach the connection and load its fresh ready snapshot in order."""

    async def ready_provider() -> dict[str, Any]:
        async with factory() as db_session:
            session = await db_session.get(Session, parsed_session_id)
            if session is None:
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


async def _handle_user_message_frame(
    websocket: WebSocket,
    canonical_id: str,
    hub: SessionHub,
    coordinator: TurnCoordinator,
    data: dict[str, Any],
) -> None:
    """Validate and submit a user_message frame."""
    validated = _validate_user_message(data)
    if validated is None:
        await _send_error(
            hub,
            canonical_id,
            websocket,
            ErrorCode.INVALID_REQUEST,
            "user_message requires non-empty text.",
        )
        return
    text, client_message_id = validated
    try:
        rejection = await coordinator.handle_user_message(
            canonical_id,
            text,
            client_message_id,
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
        return
    if rejection is None:
        return
    code, detail = rejection
    if code == ErrorCode.SESSION_NOT_FOUND.value:
        code = ErrorCode.INTERNAL_ERROR.value
        detail = "Session is no longer available."
    await _send_error(hub, canonical_id, websocket, code, detail)


async def _handle_text_frame(
    websocket: WebSocket,
    canonical_id: str,
    hub: SessionHub,
    coordinator: TurnCoordinator,
    raw_text: str,
) -> None:
    """Parse and dispatch one client JSON text frame."""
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
        return
    if not isinstance(data, dict):
        await _send_error(
            hub,
            canonical_id,
            websocket,
            ErrorCode.INVALID_REQUEST,
            "Frames must be JSON objects.",
        )
        return
    frame_type = data.get("type")
    if frame_type == "user_message":
        await _handle_user_message_frame(
            websocket,
            canonical_id,
            hub,
            coordinator,
            data,
        )
    elif frame_type == "cancel":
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
    else:
        await _send_error(
            hub,
            canonical_id,
            websocket,
            ErrorCode.INVALID_REQUEST,
            "Unsupported frame type.",
        )


@router.websocket("/sessions/{session_id}/ws")
async def session_websocket(websocket: WebSocket, session_id: str) -> None:
    """Live chat and session event stream for one session."""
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
    if not await _session_exists_for_upgrade(websocket, parsed):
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
            await _handle_text_frame(
                websocket,
                canonical_id,
                hub,
                coordinator,
                raw_text,
            )
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.error("Unexpected WebSocket session error")
    finally:
        await hub.disconnect(canonical_id, websocket)
