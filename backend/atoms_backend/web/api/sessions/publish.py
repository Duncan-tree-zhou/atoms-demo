"""Session publish REST endpoint."""

import uuid

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.publish import PublishCoordinator
from atoms_backend.services.workspace import InvalidSessionIdError, parse_session_id

router = APIRouter()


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


@router.post("/sessions/{session_id}/publish", status_code=202)
async def publish_session(session_id: str, request: Request) -> JSONResponse:
    """Manually build and publish a session's site asynchronously."""
    parsed = _parse_session_id_or_404(session_id)
    coordinator: PublishCoordinator = request.app.state.publish_coordinator
    session_json = await coordinator.request_publish(str(parsed))
    return JSONResponse(status_code=202, content=session_json)
