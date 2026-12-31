"""Internal HTTP API for the generation worker service."""

import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, field_validator

from atoms_backend.errors import (
    ApiError,
    ErrorCode,
    register_exception_handlers,
)
from atoms_backend.internal_auth import tokens_match
from atoms_backend.services.activity_sanitize import encode_json_escape_safe
from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    WorkspaceService,
    parse_session_id,
)
from atoms_backend.settings import settings
from atoms_backend.worker.publish import (
    PublishMetadata,
    PublishSupervisor,
    WorkerPublishError,
    validate_publish_url,
    validate_published_at,
    validate_session_id,
    validate_version,
)
from atoms_backend.worker.supervisor import TurnSupervisor, WorkerTurnError


class TurnRequestPayload(BaseModel):
    """Internal request body to run one generation turn."""

    session_id: str
    turn_id: str
    prompt: str
    turn_kind: str = "execution"


class PublishMetadataPayload(BaseModel):
    """API-supplied publish metadata shared by build and finalize calls."""

    published_url: str
    published_at: str
    version: str

    @field_validator("published_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        return validate_publish_url(value)

    @field_validator("published_at")
    @classmethod
    def _check_published_at(cls, value: str) -> str:
        return validate_published_at(value)

    @field_validator("version")
    @classmethod
    def _check_version(cls, value: str) -> str:
        return validate_version(value)


class PublishRequestPayload(PublishMetadataPayload):
    """Internal request body to build and stage one session site."""

    session_id: str
    assets_manifest: dict[str, Any] | None = None

    @field_validator("session_id")
    @classmethod
    def _check_session_id(cls, value: str) -> str:
        return validate_session_id(value)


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


def get_publish_supervisor(request: Request) -> PublishSupervisor:
    """Return the worker application's publish supervisor."""
    supervisor: PublishSupervisor = request.app.state.publish_supervisor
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
            turn_kind=payload.turn_kind,
        )
    except WorkerTurnError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message) from exc

    async def ndjson_body() -> AsyncIterator[bytes]:
        async for frame in stream:
            line = encode_json_escape_safe(frame) + "\n"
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


@router.post("/publish")
async def publish_worker_site(
    payload: PublishRequestPayload,
    supervisor: PublishSupervisor = Depends(get_publish_supervisor),
    _: None = Depends(require_internal_token),
) -> dict[str, Any]:
    """Run the isolated site build and stage dist for the backend API."""
    metadata = PublishMetadata(
        session_id=payload.session_id,
        published_url=payload.published_url,
        published_at=payload.published_at,
        version=payload.version,
        assets_manifest=payload.assets_manifest,
    )
    try:
        return await supervisor.publish(metadata)
    except WorkerPublishError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message) from exc


@router.post("/publish/{session_id}/finalize")
async def finalize_worker_publish(
    session_id: str,
    payload: PublishMetadataPayload,
    supervisor: PublishSupervisor = Depends(get_publish_supervisor),
    _: None = Depends(require_internal_token),
) -> dict[str, Any]:
    """Atomically write publish.json as the supervisor after API validation."""
    metadata = PublishMetadata(
        session_id=session_id,
        published_url=payload.published_url,
        published_at=payload.published_at,
        version=payload.version,
    )
    try:
        return await supervisor.finalize(session_id, metadata)
    except WorkerPublishError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message) from exc


@router.post("/publish/{session_id}/restore")
async def restore_worker_publish(
    session_id: str,
    payload: PublishMetadataPayload,
    supervisor: PublishSupervisor = Depends(get_publish_supervisor),
    _: None = Depends(require_internal_token),
) -> dict[str, Any]:
    """Restore the previous publish.json snapshot after ambiguous finalize."""
    metadata = PublishMetadata(
        session_id=session_id,
        published_url=payload.published_url,
        published_at=payload.published_at,
        version=payload.version,
    )
    try:
        return await supervisor.restore(session_id, metadata)
    except WorkerPublishError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message) from exc


@router.post("/publish/{session_id}/cancel")
async def cancel_worker_publish(
    session_id: str,
    supervisor: PublishSupervisor = Depends(get_publish_supervisor),
    _: None = Depends(require_internal_token),
) -> dict[str, bool]:
    """Request cancellation of an active publish build."""
    try:
        cancelled = await supervisor.cancel(session_id)
    except WorkerPublishError as exc:
        raise ApiError(exc.status_code, exc.code, exc.message) from exc
    return {"cancelled": cancelled}


@asynccontextmanager
async def worker_lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Sweep stale spills and shut down active children on worker exit."""
    supervisor: TurnSupervisor = app.state.supervisor
    publish_supervisor: PublishSupervisor = app.state.publish_supervisor
    with contextlib.suppress(Exception):
        await supervisor.sweep_stale_harness_tmp()
    try:
        yield
    finally:
        await asyncio.gather(
            supervisor.shutdown(),
            publish_supervisor.shutdown(),
            return_exceptions=True,
        )
        with contextlib.suppress(Exception):
            await supervisor.sweep_stale_harness_tmp()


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
    app.state.publish_supervisor = PublishSupervisor(workspace_service)
    app.include_router(router, prefix="/internal/worker")
    return app
