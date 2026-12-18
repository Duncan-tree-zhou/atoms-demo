"""Staged session deletion and final delete REST endpoints."""

import uuid

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.deletion import DeletionCoordinator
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


@router.post("/sessions/{session_id}/delete", status_code=202)
async def start_session_deletion(
    session_id: str,
    request: Request,
) -> JSONResponse:
    """Start or retry staged deletion cleanup for a session asynchronously."""
    parsed = _parse_session_id_or_404(session_id)
    coordinator: DeletionCoordinator = request.app.state.deletion_coordinator
    session_json = await coordinator.request_delete(str(parsed))
    return JSONResponse(status_code=202, content=session_json)


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(session_id: str, request: Request) -> Response:
    """Permanently delete a delete_ready session after residual cleanup."""
    parsed = _parse_session_id_or_404(session_id)
    coordinator: DeletionCoordinator = request.app.state.deletion_coordinator
    await coordinator.delete_session(str(parsed))
    return Response(status_code=204)
