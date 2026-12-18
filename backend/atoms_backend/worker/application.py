"""Internal HTTP API for the generation worker service."""

import json
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from atoms_backend.errors import (
    ApiError,
    ErrorCode,
    register_exception_handlers,
)
from atoms_backend.internal_auth import tokens_match
from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    WorkspaceService,
    parse_session_id,
)
from atoms_backend.settings import settings
from atoms_backend.worker.supervisor import TurnSupervisor, WorkerTurnError


class TurnRequestPayload(BaseModel):
    """Internal request body to run one generation turn."""

    session_id: str
    turn_id: str
    prompt: str


def _extract_token(request: Request) -> str | None:
    """Extract the shared internal token from supported headers."""
    header_token = request.headers.get("x-internal-token")
    if header_token:
        return header_token.strip()
    authorization = request.headers.get("authorization")
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def require_internal_token(request: Request) -> None:
    """Require the shared internal backend-to-worker token."""
    provided = _extract_token(request)
    if not tokens_match(provided, settings.internal_token):
        raise ApiError(
            401,
            ErrorCode.UNAUTHORIZED,
            "Invalid or missing internal token.",
        )


def get_supervisor(request: Request) -> TurnSupervisor:
    """Return the worker application's turn supervisor."""
    supervisor: TurnSupervisor = request.app.state.supervisor
    return supervisor


router = APIRouter()


@router.get("/health")
async def worker_health(
    _: None = Depends(require_internal_token),
) -> dict[str, str]:
    """Liveness check for the private worker service."""
    return {"status": "ok"}


@router.post("/turns")
async def start_worker_turn(
    payload: TurnRequestPayload,
    supervisor: TurnSupervisor = Depends(get_supervisor),
    _: None = Depends(require_internal_token),
) -> StreamingResponse:
    """Start a turn and stream NDJSON delta/result frames."""
    try:
        stream = await supervisor.start_turn(
            payload.session_id,
            payload.turn_id,
            payload.prompt,
        )
    except WorkerTurnError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message) from exc

    async def ndjson_body() -> AsyncIterator[bytes]:
        async for frame in stream:
            line = json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n"
            yield line.encode("utf-8")

    return StreamingResponse(ndjson_body(), media_type="application/x-ndjson")


@router.post("/turns/{turn_id}/cancel")
async def cancel_worker_turn(
    turn_id: str,
    supervisor: TurnSupervisor = Depends(get_supervisor),
    _: None = Depends(require_internal_token),
) -> dict[str, bool]:
    """Request cancellation of an active worker turn."""
    try:
        parsed = parse_session_id(turn_id)
    except InvalidSessionIdError as exc:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "turn_id must be a valid UUID.",
        ) from exc
    cancelled = await supervisor.cancel(str(parsed))
    return {"cancelled": cancelled}


@asynccontextmanager
async def worker_lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Shut down and reap all active child process groups on worker exit."""
    yield
    supervisor: TurnSupervisor = app.state.supervisor
    await supervisor.shutdown()


def get_app() -> FastAPI:
    """Build the private worker FastAPI application."""
    app = FastAPI(
        title="atoms-backend-worker",
        version="0.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=worker_lifespan,
    )
    register_exception_handlers(app)
    workspace_service = WorkspaceService()
    app.state.workspace_service = workspace_service
    app.state.supervisor = TurnSupervisor(workspace_service)
    app.include_router(router, prefix="/internal/worker")
    return app
