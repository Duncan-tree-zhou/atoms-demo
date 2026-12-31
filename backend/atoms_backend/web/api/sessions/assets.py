"""HTTP endpoints for custom session image and MP4 media assets (9 endpoints)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from redis.asyncio import ConnectionPool
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.dependencies import get_db_session
from atoms_backend.services.auth import AuthenticatedUser
from atoms_backend.services.media_service import (
    MediaAssetService,
    PresignedContentRedirect,
)
from atoms_backend.services.redis.dependency import get_redis_pool
from atoms_backend.services.trusted_proxy import resolve_client_ip
from atoms_backend.settings import settings
from atoms_backend.web.auth_deps import get_current_user

router = APIRouter()

_JSON_MEDIA_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


def _client_ip_from_request(request: Request) -> str:
    """Resolve client IP from ASGI peer and trusted proxy X-Real-IP."""
    peer_host = request.client.host if request.client is not None else None
    x_real_ip_values = [
        value for name, value in request.headers.items() if name.lower() == "x-real-ip"
    ]
    return resolve_client_ip(
        peer_host=peer_host,
        x_real_ip_values=x_real_ip_values,
        trusted_proxy_cidrs=settings.trusted_proxy_cidrs,
    )


def get_media_service(request: Request) -> MediaAssetService:
    """Return the application's :class:`MediaAssetService`."""
    service: MediaAssetService = request.app.state.media_service
    return service


@router.get("/sessions/{session_id}/assets")
async def list_session_assets(
    session_id: str,
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    media_service: MediaAssetService = Depends(get_media_service),
) -> JSONResponse:
    """List active session media assets and current quota."""
    kind = request.query_params.get("kind")
    status = request.query_params.get("status")
    payload = await media_service.list_assets(
        db,
        session_id,
        owner_id=current_user.id,
        kind=kind,
        status=status,
    )
    return JSONResponse(status_code=200, content=payload, headers=_JSON_MEDIA_HEADERS)


@router.post("/sessions/{session_id}/assets/uploads")
async def init_media_upload(
    session_id: str,
    request: Request,
    *,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
    media_service: MediaAssetService = Depends(get_media_service),
) -> JSONResponse:
    """Initialize a chunked binary upload and reserve per-session quota."""
    raw_body = await request.body()
    client_ip = _client_ip_from_request(request)
    payload = await media_service.init_upload(
        db,
        session_id,
        raw_body,
        owner_id=current_user.id,
        content_type=request.headers.get("content-type"),
        client_ip=client_ip,
        redis_pool=redis_pool,
    )
    return JSONResponse(status_code=201, content=payload, headers=_JSON_MEDIA_HEADERS)


@router.put("/sessions/{session_id}/assets/uploads/{upload_id}/parts/{part_no}")
async def upload_media_part(
    session_id: str,
    upload_id: str,
    part_no: str,
    request: Request,
    *,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
    media_service: MediaAssetService = Depends(get_media_service),
) -> JSONResponse:
    """Stream one binary chunk (<=8 MiB) directly to temp disk."""
    client_ip = _client_ip_from_request(request)
    payload = await media_service.upload_part(
        db,
        session_id,
        upload_id,
        part_no,
        request,
        owner_id=current_user.id,
        client_ip=client_ip,
        redis_pool=redis_pool,
    )
    return JSONResponse(status_code=200, content=payload, headers=_JSON_MEDIA_HEADERS)


@router.post("/sessions/{session_id}/assets/uploads/{upload_id}/complete")
async def complete_media_upload(
    session_id: str,
    upload_id: str,
    request: Request,
    *,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
    media_service: MediaAssetService = Depends(get_media_service),
) -> JSONResponse:
    """Finalize a chunked upload and trigger bounded media processing."""
    raw_body = await request.body()
    client_ip = _client_ip_from_request(request)
    status_code, payload = await media_service.complete_upload(
        db,
        session_id,
        upload_id,
        raw_body,
        owner_id=current_user.id,
        content_type=request.headers.get("content-type"),
        client_ip=client_ip,
        redis_pool=redis_pool,
    )
    return JSONResponse(
        status_code=status_code,
        content=payload,
        headers=_JSON_MEDIA_HEADERS,
    )


@router.delete("/sessions/{session_id}/assets/uploads/{upload_id}")
async def abort_media_upload(
    session_id: str,
    upload_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    media_service: MediaAssetService = Depends(get_media_service),
) -> Response:
    """Abort an open upload, clean temp parts, and free reserved quota."""
    await media_service.abort_upload(
        db,
        session_id,
        upload_id,
        owner_id=current_user.id,
    )
    return Response(status_code=204, headers=_JSON_MEDIA_HEADERS)


@router.get("/sessions/{session_id}/assets/{asset_id}")
async def get_media_asset(
    session_id: str,
    asset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    media_service: MediaAssetService = Depends(get_media_service),
) -> JSONResponse:
    """Fetch a single active MediaAsset and its variants."""
    payload = await media_service.get_asset(
        db,
        session_id,
        asset_id,
        owner_id=current_user.id,
    )
    return JSONResponse(status_code=200, content=payload, headers=_JSON_MEDIA_HEADERS)


@router.patch("/sessions/{session_id}/assets/{asset_id}")
async def patch_media_asset(
    session_id: str,
    asset_id: str,
    request: Request,
    *,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    media_service: MediaAssetService = Depends(get_media_service),
) -> JSONResponse:
    """Update editable metadata (display_name, alt_text, tags)."""
    raw_body = await request.body()
    payload = await media_service.patch_asset(
        db,
        session_id,
        asset_id,
        raw_body,
        owner_id=current_user.id,
        content_type=request.headers.get("content-type"),
    )
    return JSONResponse(status_code=200, content=payload, headers=_JSON_MEDIA_HEADERS)


@router.delete("/sessions/{session_id}/assets/{asset_id}")
async def delete_media_asset(
    session_id: str,
    asset_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    media_service: MediaAssetService = Depends(get_media_service),
) -> JSONResponse:
    """Soft-delete a media asset from the session draft library."""
    payload = await media_service.delete_asset(
        db,
        session_id,
        asset_id,
        owner_id=current_user.id,
    )
    return JSONResponse(status_code=200, content=payload, headers=_JSON_MEDIA_HEADERS)


@router.get("/sessions/{session_id}/assets/{asset_id}/content")
async def get_media_asset_content(
    session_id: str,
    asset_id: str,
    request: Request,
    *,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
    media_service: MediaAssetService = Depends(get_media_service),
) -> Any:
    """Authenticated draft preview/playback with RFC 9110 Range or 302 OSS presign."""
    variant = request.query_params.get("variant")
    range_headers = request.headers.getlist("range")
    client_ip = _client_ip_from_request(request)
    delivery = await media_service.prepare_content_delivery(
        db,
        session_id,
        asset_id,
        owner_id=current_user.id,
        variant_param=variant,
        range_headers=range_headers,
        client_ip=client_ip,
        redis_pool=redis_pool,
    )
    if isinstance(delivery, PresignedContentRedirect):
        return RedirectResponse(
            url=delivery.location,
            status_code=302,
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            },
        )
    content_length = (
        (delivery.end - delivery.start + 1) if delivery.total_size > 0 else 0
    )
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(content_length),
        "Content-Disposition": f'inline; filename="{delivery.disposition_filename}"',
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    if delivery.status_code == 206:
        headers["Content-Range"] = (
            f"bytes {delivery.start}-{delivery.end}/{delivery.total_size}"
        )
    return StreamingResponse(
        delivery.stream,
        status_code=delivery.status_code,
        media_type=delivery.mime_type,
        headers=headers,
    )
