"""End-to-end API tests for all 9 custom session media asset endpoints & middleware."""

from __future__ import annotations

import hashlib
import io
import uuid
from collections.abc import AsyncGenerator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
from redis.asyncio import ConnectionPool
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from atoms_backend.db.dependencies import get_db_session
from atoms_backend.db.models.media_model import (
    AssetBinding,
    AssetBindingScope,
    AssetBindingStatus,
    MediaAsset,
    MediaAssetKind,
    MediaAssetStatus,
    MediaBlob,
    MediaStorageBackend,
    MediaUpload,
    MediaVariant,
    MediaVariantName,
)
from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.services.media_storage import (
    BlobStoreRouter,
    FreeSpaceStatus,
    LocalFSBlobStore,
    S3CompatibleBlobStore,
)
from atoms_backend.services.redis.dependency import get_redis_pool
from atoms_backend.time_utils import utc_now
from atoms_backend.web.application import get_app
from tests.auth_helpers import authenticate_client, current_test_account


@pytest.fixture
async def dbsession(
    _engine: AsyncEngine,
) -> AsyncGenerator[AsyncSession, None]:
    """Provide a real committed DB session so background media tasks share DB state."""
    session_maker = async_sessionmaker(_engine, expire_on_commit=False)
    async with session_maker() as session:
        yield session
    async with _engine.begin() as conn:
        await conn.execute(
            text(
                "TRUNCATE TABLE media_uploads, asset_bindings, media_variants, "
                "media_assets, media_blobs, messages, sessions CASCADE",
            ),
        )


@pytest.fixture
async def fastapi_app(
    _engine: AsyncEngine,
    test_redis_pool: ConnectionPool,
) -> AsyncGenerator[FastAPI, None]:
    """Build FastAPI app with real per-request sessions and db_session_factory."""
    session_maker = async_sessionmaker(_engine, expire_on_commit=False)
    application = get_app()
    application.state.db_session_factory = session_maker
    application.state.redis_pool = test_redis_pool

    async def _override_db() -> AsyncGenerator[AsyncSession, None]:
        async with session_maker() as session:
            yield session

    application.dependency_overrides[get_db_session] = _override_db
    application.dependency_overrides[get_redis_pool] = lambda: test_redis_pool
    try:
        yield application
    finally:
        await application.state.media_service.shutdown()
        async with _engine.begin() as conn:
            await conn.execute(
                text(
                    "TRUNCATE TABLE media_uploads, asset_bindings, media_variants, "
                    "media_assets, media_blobs, messages, sessions CASCADE",
                ),
            )


@pytest.fixture
async def client(
    fastapi_app: FastAPI,
    anyio_backend: Any,
) -> AsyncGenerator[AsyncClient, None]:
    """Authenticated httpx AsyncClient against the real-session FastAPI app."""
    async with AsyncClient(
        transport=ASGITransport(fastapi_app),
        base_url="http://test",
        timeout=5.0,
    ) as ac:
        authenticate_client(ac)
        yield ac


def _make_png_bytes(width: int = 80, height: int = 60) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (40, 120, 200)).save(buf, format="PNG")
    return buf.getvalue()


def _make_jpeg_bytes(width: int = 120, height: int = 80) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (220, 140, 50)).save(buf, format="JPEG")
    return buf.getvalue()


async def _create_session(client: AsyncClient, title: str = "Media Test") -> str:
    res = await client.post("/api/sessions", json={"title": title})
    assert res.status_code == 201, res.text
    return str(res.json()["id"])


async def _upload_image_end_to_end(
    client: AsyncClient,
    session_id: str,
    data: bytes,
    *,
    filename: str = "hero.jpg",
    declared_mime: str = "image/jpeg",
    display_name: str | None = "Hero Image",
    split_parts: int = 1,
) -> dict[str, Any]:
    sha = hashlib.sha256(data).hexdigest()
    init_body: dict[str, Any] = {
        "filename": filename,
        "size_bytes": len(data),
        "declared_mime": declared_mime,
        "sha256": sha,
    }
    if display_name is not None:
        init_body["display_name"] = display_name
    init_res = await client.post(
        f"/api/sessions/{session_id}/assets/uploads",
        json=init_body,
    )
    assert init_res.status_code == 201, init_res.text
    assert init_res.headers["cache-control"] == "no-store"
    assert init_res.headers["x-content-type-options"] == "nosniff"
    upload_id = init_res.json()["upload_id"]

    parts_payload = []
    chunk_size = max(1, (len(data) + split_parts - 1) // split_parts)
    for idx in range(split_parts):
        chunk = data[idx * chunk_size : (idx + 1) * chunk_size]
        if not chunk:
            continue
        part_no = idx + 1
        part_sha = hashlib.sha256(chunk).hexdigest()
        part_res = await client.put(
            f"/api/sessions/{session_id}/assets/uploads/{upload_id}/parts/{part_no}",
            content=chunk,
            headers={
                "Content-Type": "application/octet-stream",
                "X-Part-Sha256": part_sha,
            },
        )
        assert part_res.status_code == 200, part_res.text
        assert part_res.json() == {
            "part_no": part_no,
            "size_bytes": len(chunk),
            "sha256": part_sha,
        }
        parts_payload.append({"part_no": part_no, "sha256": part_sha})

    complete_res = await client.post(
        f"/api/sessions/{session_id}/assets/uploads/{upload_id}/complete",
        json={"parts": parts_payload, "sha256": sha},
    )
    assert complete_res.status_code == 201, complete_res.text
    return dict(complete_res.json())


@pytest.mark.anyio
async def test_unauthenticated_requests_denied_with_401_on_all_media_routes(
    fastapi_app: FastAPI,
) -> None:
    """Outermost AuthMiddleware blocks unauthenticated requests including part PUT."""
    sid = str(uuid.uuid4())
    uid = str(uuid.uuid4())
    aid = str(uuid.uuid4())
    async with AsyncClient(
        transport=ASGITransport(fastapi_app),
        base_url="http://test",
    ) as anon:
        for method, path in (
            ("GET", f"/api/sessions/{sid}/assets"),
            ("POST", f"/api/sessions/{sid}/assets/uploads"),
            ("PUT", f"/api/sessions/{sid}/assets/uploads/{uid}/parts/1"),
            ("POST", f"/api/sessions/{sid}/assets/uploads/{uid}/complete"),
            ("DELETE", f"/api/sessions/{sid}/assets/uploads/{uid}"),
            ("GET", f"/api/sessions/{sid}/assets/{aid}"),
            ("PATCH", f"/api/sessions/{sid}/assets/{aid}"),
            ("DELETE", f"/api/sessions/{sid}/assets/{aid}"),
            ("GET", f"/api/sessions/{sid}/assets/{aid}/content"),
        ):
            res = await anon.request(method, path)
            assert res.status_code == 401
            assert res.json()["error"]["code"] == "not_authenticated"
            assert res.headers["cache-control"] == "no-store"
            assert res.headers["x-content-type-options"] == "nosniff"


@pytest.mark.anyio
async def test_full_multipart_upload_list_patch_content_range_and_delete(  # noqa: PLR0915
    client: AsyncClient,
) -> None:
    """Verify multi-part upload, idempotent part retry, list, patch, range, delete."""
    sid = await _create_session(client)

    empty = await client.get(f"/api/sessions/{sid}/assets")
    assert empty.status_code == 200
    assert empty.json() == {
        "assets": [],
        "quota": {
            "used_bytes": 0,
            "limit_bytes": 314_572_800,
            "asset_count": 0,
            "max_assets": 100,
        },
    }

    jpeg = _make_jpeg_bytes(200, 120)
    asset = await _upload_image_end_to_end(
        client,
        sid,
        jpeg,
        filename="coffee/pour.jpg",
        display_name=None,
        split_parts=1,
    )
    aid = asset["id"]
    assert asset["status"] == "ready"
    assert asset["kind"] == "image"
    assert asset["original_filename"] == "pour.jpg"
    assert asset["display_name"] == "pour"
    assert asset["mime_type"] == "image/webp"
    assert asset["width"] == 200
    assert asset["height"] == 120
    assert [v["name"] for v in asset["variants"]] == [
        "thumb",
        "web",
        "source",
        "agent_preview",
    ]
    variants_by_name = {v["name"]: v for v in asset["variants"]}
    assert variants_by_name["source"]["mime_type"] == "image/webp"
    assert variants_by_name["web"]["mime_type"] == "image/webp"
    assert (
        variants_by_name["source"]["size_bytes"]
        == variants_by_name["web"]["size_bytes"]
    )
    assert asset["size_bytes"] == variants_by_name["source"]["size_bytes"]

    # GET single asset and list filtering.
    fetched = await client.get(f"/api/sessions/{sid}/assets/{aid}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == aid

    listed = await client.get(f"/api/sessions/{sid}/assets?kind=image&status=ready")
    assert listed.status_code == 200
    assert len(listed.json()["assets"]) == 1
    assert listed.json()["quota"]["asset_count"] == 1
    assert listed.json()["quota"]["used_bytes"] == asset["size_bytes"]

    bad_filter = await client.get(f"/api/sessions/{sid}/assets?kind=audio")
    assert bad_filter.status_code == 400
    assert bad_filter.json()["error"]["code"] == "invalid_request"

    # PATCH metadata (tags dedup case-insensitively, empty {} rejected).
    bad_patch = await client.patch(f"/api/sessions/{sid}/assets/{aid}", json={})
    assert bad_patch.status_code == 400
    patched = await client.patch(
        f"/api/sessions/{sid}/assets/{aid}",
        json={
            "display_name": "  Latte Pour Hero  ",
            "alt_text": "Barista pouring milk",
            "tags": ["Hero", "hero", "  coffee   shop  "],
        },
    )
    assert patched.status_code == 200
    assert patched.json()["display_name"] == "Latte Pour Hero"
    assert patched.json()["alt_text"] == "Barista pouring milk"
    assert patched.json()["tags"] == ["Hero", "coffee shop"]
    assert patched.json()["updated_at"] > asset["updated_at"]

    # GET /content: full 200, Range 206 (closed, open-ended, suffix), 416, 404 variant.
    full_res = await client.get(f"/api/sessions/{sid}/assets/{aid}/content?variant=web")
    assert full_res.status_code == 200
    assert full_res.headers["content-type"] == "image/webp"
    assert full_res.headers["accept-ranges"] == "bytes"
    assert full_res.headers["cache-control"] == "private, no-store"
    assert full_res.headers["x-content-type-options"] == "nosniff"
    assert full_res.headers["content-security-policy"] == "default-src 'none'; sandbox"
    web_bytes = full_res.content

    r1 = await client.get(
        f"/api/sessions/{sid}/assets/{aid}/content?variant=web",
        headers={"Range": "bytes=0-15"},
    )
    assert r1.status_code == 206
    assert r1.headers["content-range"] == f"bytes 0-15/{len(web_bytes)}"
    assert r1.content == web_bytes[:16]

    r2 = await client.get(
        f"/api/sessions/{sid}/assets/{aid}/content?variant=web",
        headers={"Range": f"bytes={len(web_bytes) - 10}-"},
    )
    assert r2.status_code == 206
    assert r2.content == web_bytes[-10:]

    r3 = await client.get(
        f"/api/sessions/{sid}/assets/{aid}/content?variant=web",
        headers={"Range": "bytes=-12"},
    )
    assert r3.status_code == 206
    assert r3.content == web_bytes[-12:]

    r_multi = await client.get(
        f"/api/sessions/{sid}/assets/{aid}/content?variant=web",
        headers={"Range": "bytes=0-5, 10-15"},
    )
    assert r_multi.status_code == 416
    assert r_multi.json()["error"]["code"] == "range_not_satisfiable"
    assert r_multi.headers["content-range"] == f"bytes */{len(web_bytes)}"

    # Inapplicable variant (poster on image) -> 404 asset_not_found.
    bad_var = await client.get(
        f"/api/sessions/{sid}/assets/{aid}/content?variant=poster",
    )
    assert bad_var.status_code == 404
    assert bad_var.json()["error"]["code"] == "asset_not_found"

    # Cross-session isolation -> 404 asset_not_found.
    other_sid = await _create_session(client, "Other")
    cross = await client.get(f"/api/sessions/{other_sid}/assets/{aid}")
    assert cross.status_code == 404
    assert cross.json()["error"]["code"] == "asset_not_found"

    # Soft-delete unpublished asset frees quota immediately.
    deleted = await client.delete(f"/api/sessions/{sid}/assets/{aid}")
    assert deleted.status_code == 200
    assert deleted.json() == {
        "deleted": True,
        "asset_id": aid,
        "still_used_by_published": False,
    }
    assert (await client.get(f"/api/sessions/{sid}/assets/{aid}")).status_code == 404
    after_list = await client.get(f"/api/sessions/{sid}/assets")
    assert after_list.json()["quota"]["asset_count"] == 0
    assert after_list.json()["quota"]["used_bytes"] == 0


@pytest.mark.anyio
async def test_streaming_part_bypass_1mib_limit_and_idempotent_retry(
    client: AsyncClient,
) -> None:
    """PUT .../parts/{part_no} bypasses 1 MiB middleware and allows >1 MiB chunks."""
    sid = await _create_session(client)
    # 1.5 MiB payload (exceeds global 1 MiB BodySizeLimitMiddleware limit!).
    part_payload = b"\x00" * (1_500_000)
    init = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        json={
            "filename": "clip.mp4",
            "size_bytes": len(part_payload),
            "declared_mime": "video/mp4",
        },
    )
    assert init.status_code == 201
    upload_id = init.json()["upload_id"]

    # First upload of 1.5 MiB part succeeds (bypassing 1 MiB middleware!).
    put1 = await client.put(
        f"/api/sessions/{sid}/assets/uploads/{upload_id}/parts/1",
        content=part_payload,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert put1.status_code == 200, put1.text
    assert put1.json()["size_bytes"] == len(part_payload)

    # Idempotent re-upload of part 1 succeeds even though total == declared_size!
    put2 = await client.put(
        f"/api/sessions/{sid}/assets/uploads/{upload_id}/parts/1",
        content=part_payload,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert put2.status_code == 200, put2.text

    # >8 MiB Content-Length rejected immediately with 413 payload_too_large.
    oversized = await client.put(
        f"/api/sessions/{sid}/assets/uploads/{upload_id}/parts/1",
        content=b"x",
        headers={
            "Content-Type": "application/octet-stream",
            "Content-Length": str(8 * 1024 * 1024 + 1),
        },
    )
    assert oversized.status_code == 413
    assert oversized.json()["error"]["code"] == "payload_too_large"

    # Abort upload cleans temp parts and frees quota.
    abort = await client.delete(f"/api/sessions/{sid}/assets/uploads/{upload_id}")
    assert abort.status_code == 204
    assert (
        await client.delete(f"/api/sessions/{sid}/assets/uploads/{upload_id}")
    ).status_code == 404

    # Real 2-part upload (> 4 MiB -> max_parts == 2) + missing part 2 -> 409.
    large_size = 4_500_000
    init_mp = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        json={
            "filename": "multi.mp4",
            "size_bytes": large_size,
            "declared_mime": "video/mp4",
        },
    )
    assert init_mp.status_code == 201
    assert init_mp.json()["max_parts"] == 2
    mp_uid = init_mp.json()["upload_id"]
    p1 = await client.put(
        f"/api/sessions/{sid}/assets/uploads/{mp_uid}/parts/1",
        content=b"\x00" * 4_194_304,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert p1.status_code == 200
    incomplete = await client.post(
        f"/api/sessions/{sid}/assets/uploads/{mp_uid}/complete",
    )
    assert incomplete.status_code == 409
    assert incomplete.json()["error"]["code"] == "upload_incomplete"
    p2 = await client.put(
        f"/api/sessions/{sid}/assets/uploads/{mp_uid}/parts/2",
        content=b"\x00" * (large_size - 4_194_304),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert p2.status_code == 200
    # Clean up the synthetic MP4 upload via abort.
    assert (
        await client.delete(f"/api/sessions/{sid}/assets/uploads/{mp_uid}")
    ).status_code == 204


@pytest.mark.anyio
async def test_validation_svg_rejection_disk_watermark_quota_and_deleting_status(
    client: AsyncClient,
    fastapi_app: FastAPI,
    dbsession: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enforce SVG 415, per-file 413, 507 disk watermark, 409 quota, 409 deleting."""
    sid = await _create_session(client)

    # SVG rejected with 415 at upload init.
    svg_init = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        json={
            "filename": "logo.svg",
            "size_bytes": 128,
            "declared_mime": "image/svg+xml",
        },
    )
    assert svg_init.status_code == 415
    assert svg_init.json()["error"]["code"] == "unsupported_media_type"

    # Image > 15 MiB rejected with 413.
    big_img = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        json={
            "filename": "huge.png",
            "size_bytes": 15 * 1024 * 1024 + 1,
            "declared_mime": "image/png",
        },
    )
    assert big_img.status_code == 413
    assert big_img.json()["error"]["code"] == "payload_too_large"

    # SVG disguised as PNG rejected synchronously at complete with 415.
    svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'
    init_fake = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        json={
            "filename": "icon.png",
            "size_bytes": len(svg_bytes),
            "declared_mime": "image/png",
        },
    )
    assert init_fake.status_code == 201
    fake_uid = init_fake.json()["upload_id"]
    fake_aid = init_fake.json()["asset_id"]
    await client.put(
        f"/api/sessions/{sid}/assets/uploads/{fake_uid}/parts/1",
        content=svg_bytes,
        headers={"Content-Type": "application/octet-stream"},
    )
    comp = await client.post(
        f"/api/sessions/{sid}/assets/uploads/{fake_uid}/complete",
    )
    assert comp.status_code == 415
    assert comp.json()["error"]["code"] == "unsupported_media_type"
    # Uncommitted asset was removed immediately so quota is 0.
    assert (
        await client.get(f"/api/sessions/{sid}/assets/{fake_aid}")
    ).status_code == 404
    assert (await client.get(f"/api/sessions/{sid}/assets")).json()["quota"][
        "asset_count"
    ] == 0

    # Disk watermark < 20% returns 507 insufficient_storage.
    async def _low_disk(*_args: Any, **_kwargs: Any) -> FreeSpaceStatus:
        return FreeSpaceStatus(
            free_bytes=100, total_bytes=1000, free_pct=10.0, ok=False
        )

    monkeypatch.setattr(LocalFSBlobStore, "check_free_space", _low_disk)
    low_res = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        json={
            "filename": "ok.png",
            "size_bytes": 100,
            "declared_mime": "image/png",
        },
    )
    assert low_res.status_code == 507
    assert low_res.json()["error"]["code"] == "insufficient_storage"
    monkeypatch.undo()

    # Quota exceeded (300 MiB): reserve 3x 100 MiB MP4s -> 4th fails with 409.
    for idx in range(3):
        res = await client.post(
            f"/api/sessions/{sid}/assets/uploads",
            json={
                "filename": f"v{idx}.mp4",
                "size_bytes": 100 * 1024 * 1024,
                "declared_mime": "video/mp4",
            },
        )
        assert res.status_code == 201
    over_quota = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        json={
            "filename": "extra.png",
            "size_bytes": 1024,
            "declared_mime": "image/png",
        },
    )
    assert over_quota.status_code == 409
    assert over_quota.json()["error"]["code"] == "asset_quota_exceeded"

    # Expire those open uploads -> pruning restores quota!
    uploads = (
        await dbsession.scalars(
            select(MediaUpload).where(MediaUpload.session_id == uuid.UUID(sid)),
        )
    ).all()
    for u in uploads:
        u.expires_at = utc_now() - timedelta(seconds=10)
    await dbsession.commit()

    after_expire = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        json={
            "filename": "fresh.png",
            "size_bytes": 1024,
            "declared_mime": "image/png",
        },
    )
    assert after_expire.status_code == 201

    # Deleting session rejects upload init with 409 session_deleting.
    session_row = await dbsession.get(Session, uuid.UUID(sid))
    assert session_row is not None
    session_row.status = SessionStatus.DELETING
    await dbsession.commit()
    del_res = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        json={
            "filename": "blocked.png",
            "size_bytes": 100,
            "declared_mime": "image/png",
        },
    )
    assert del_res.status_code == 409
    assert del_res.json()["error"]["code"] == "session_deleting"
    del fastapi_app


@pytest.mark.anyio
async def test_content_oss_presigned_302_and_range_416_before_redirect(
    client: AsyncClient,
    fastapi_app: FastAPI,
    dbsession: AsyncSession,
    tmp_path: Path,
) -> None:
    """Aliyun OSS /content returns 302 presigned GET and checks 416 Range BEFORE 302."""
    sid = await _create_session(client)
    png = _make_png_bytes(40, 40)
    asset = await _upload_image_end_to_end(
        client,
        sid,
        png,
        filename="oss.png",
        declared_mime="image/png",
    )
    aid = asset["id"]

    # Switch backing blobs to ALIYUN_OSS and attach mocked S3CompatibleBlobStore.
    blobs = (await dbsession.scalars(select(MediaBlob))).all()
    for blob in blobs:
        blob.storage_backend = MediaStorageBackend.ALIYUN_OSS
        blob.storage_key = f"private/blobs/{blob.storage_key}"
    await dbsession.commit()

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200)),
    ) as mock_http:
        oss = S3CompatibleBlobStore(
            bucket="aether-priv",
            region="cn-hangzhou",
            access_key_id="AKTEST",
            access_key_secret="SKTEST",  # noqa: S106
            external_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
            internal_endpoint="https://oss-cn-hangzhou-internal.aliyuncs.com",
            http_client=mock_http,
            local_disk_check_path=tmp_path,
        )
        fastapi_app.state.media_service._blobs = BlobStoreRouter(oss_store=oss)  # noqa: SLF001

        # Invalid Range MUST return JSON 416 BEFORE issuing 302 redirect!
        bad_range = await client.get(
            f"/api/sessions/{sid}/assets/{aid}/content?variant=web",
            headers={"Range": "bytes=0-1, 2-3"},
            follow_redirects=False,
        )
        assert bad_range.status_code == 416
        assert bad_range.json()["error"]["code"] == "range_not_satisfiable"

        # Valid request returns 302 Found to external OSS presigned URL.
        redir = await client.get(
            f"/api/sessions/{sid}/assets/{aid}/content?variant=web",
            follow_redirects=False,
        )
        assert redir.status_code == 302
        location = redir.headers["location"]
        assert location.startswith(
            "https://aether-priv.oss-cn-hangzhou.aliyuncs.com/private/blobs/",
        )
        assert "response-cache-control=private%2C%20no-store" in location
        assert "response-content-type" not in location
        assert "response-content-disposition" not in location
        assert redir.headers["cache-control"] == "private, no-store"
        assert redir.headers["x-content-type-options"] == "nosniff"
        assert redir.headers["referrer-policy"] == "no-referrer"


@pytest.mark.anyio
async def test_media_rate_limit_429_and_async_202_ws_frames(
    client: AsyncClient,
    fastapi_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Rate limiter returns 429 + Retry-After, and WS broadcasts asset frames."""
    sid = await _create_session(client)
    received_frames: list[dict[str, Any]] = []

    async def _capture_broadcast(
        session_id: str,
        frame: dict[str, Any],
    ) -> None:
        if session_id == sid:
            received_frames.append(frame)

    monkeypatch.setattr(fastapi_app.state.session_hub, "broadcast", _capture_broadcast)

    # Full upload emits asset_updated (uploading -> processing -> ready), patch emits
    # asset_updated, and delete emits asset_deleted.
    png = _make_png_bytes(48, 48)
    asset = await _upload_image_end_to_end(
        client,
        sid,
        png,
        filename="ws.png",
        declared_mime="image/png",
    )
    aid = asset["id"]
    await client.patch(
        f"/api/sessions/{sid}/assets/{aid}",
        json={"display_name": "Updated"},
    )
    await client.delete(f"/api/sessions/{sid}/assets/{aid}")

    frame_types = [
        (f["type"], f.get("asset", {}).get("status") if "asset" in f else None)
        for f in received_frames
    ]
    assert ("asset_updated", "uploading") in frame_types
    assert ("asset_updated", "processing") in frame_types
    assert ("asset_updated", "ready") in frame_types
    assert ("asset_deleted", None) in frame_types

    # Rate limit enforcement (tighten init limit to 1/min and verify 2nd gets 429).
    fastapi_app.state.media_service.rate_limiter._limits["init"] = 1  # noqa: SLF001
    sid2 = await _create_session(client, "RateLimit")
    first = await client.post(
        f"/api/sessions/{sid2}/assets/uploads",
        json={"filename": "a.png", "size_bytes": 100, "declared_mime": "image/png"},
    )
    assert first.status_code == 201
    second = await client.post(
        f"/api/sessions/{sid2}/assets/uploads",
        json={"filename": "b.png", "size_bytes": 100, "declared_mime": "image/png"},
    )
    assert second.status_code == 429
    assert second.json()["error"]["code"] == "rate_limited"
    assert int(second.headers["retry-after"]) >= 1


@pytest.mark.anyio
async def test_complete_upload_sync_timeout_preserves_upload_dir_and_finishes_ready(
    client: AsyncClient,
    fastapi_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-1: Sync timeout returns 202 and background task finishes ready cleanly."""
    import asyncio
    import time

    from atoms_backend.services import media_service as media_service_mod
    from atoms_backend.settings import settings

    sid = await _create_session(client, "Timeout202")
    orig_runner = media_service_mod._run_media_processor  # noqa: SLF001

    def _slow_runner(*args: Any, **kwargs: Any) -> Any:
        time.sleep(0.25)
        return orig_runner(*args, **kwargs)

    monkeypatch.setattr(media_service_mod, "_run_media_processor", _slow_runner)
    fastapi_app.state.media_service._sync_complete_wait_seconds = 0.05  # noqa: SLF001

    png = _make_png_bytes(64, 64)
    sha = hashlib.sha256(png).hexdigest()
    init_res = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        json={
            "filename": "slow.png",
            "size_bytes": len(png),
            "declared_mime": "image/png",
            "sha256": sha,
        },
    )
    assert init_res.status_code == 201
    upload_id = init_res.json()["upload_id"]
    asset_id = init_res.json()["asset_id"]

    part_res = await client.put(
        f"/api/sessions/{sid}/assets/uploads/{upload_id}/parts/1",
        content=png,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert part_res.status_code == 200

    complete_res = await client.post(
        f"/api/sessions/{sid}/assets/uploads/{upload_id}/complete",
        json={"sha256": sha},
    )
    assert complete_res.status_code == 202, complete_res.text
    assert complete_res.json()["status"] == "processing"

    # Poll until the single background task transitions asset to ready.
    final_body: dict[str, Any] = {}
    for _ in range(100):
        get_res = await client.get(f"/api/sessions/{sid}/assets/{asset_id}")
        assert get_res.status_code == 200
        final_body = get_res.json()
        if final_body["status"] in {"ready", "failed"}:
            break
        await asyncio.sleep(0.03)
    assert final_body["status"] == "ready", final_body
    assert len(final_body["variants"]) == 4

    # upload_dir must be cleaned up after background processing finishes.
    upload_dir = settings.media_uploads_path / sid / upload_id
    for _ in range(20):
        if not upload_dir.exists():
            break
        await asyncio.sleep(0.02)
    assert not upload_dir.exists()


@pytest.mark.anyio
async def test_concurrent_complete_upload_serialized_under_advisory_lock(
    client: AsyncClient,
) -> None:
    """P1-3: Concurrent POST .../complete calls serialize cleanly (one wins, 404)."""
    import asyncio

    sid = await _create_session(client, "ConcurrentComplete")
    png = _make_png_bytes(48, 48)
    sha = hashlib.sha256(png).hexdigest()
    init_res = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        json={
            "filename": "race.png",
            "size_bytes": len(png),
            "declared_mime": "image/png",
            "sha256": sha,
        },
    )
    assert init_res.status_code == 201
    upload_id = init_res.json()["upload_id"]
    asset_id = init_res.json()["asset_id"]

    part_res = await client.put(
        f"/api/sessions/{sid}/assets/uploads/{upload_id}/parts/1",
        content=png,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert part_res.status_code == 200

    res1, res2 = await asyncio.gather(
        client.post(
            f"/api/sessions/{sid}/assets/uploads/{upload_id}/complete",
            json={"sha256": sha},
        ),
        client.post(
            f"/api/sessions/{sid}/assets/uploads/{upload_id}/complete",
            json={"sha256": sha},
        ),
    )
    statuses = sorted([res1.status_code, res2.status_code])
    assert statuses in ([201, 404], [202, 404]), (res1.text, res2.text)

    # Asset reaches ready cleanly with exactly 4 variants and zero 500s.
    for _ in range(50):
        get_res = await client.get(f"/api/sessions/{sid}/assets/{asset_id}")
        if get_res.json()["status"] == "ready":
            break
        await asyncio.sleep(0.02)
    assert get_res.json()["status"] == "ready"
    assert len(get_res.json()["variants"]) == 4


@pytest.mark.anyio
async def test_adversarial_inputs_and_duplicate_or_empty_range_headers(
    client: AsyncClient,
) -> None:
    """P1-4 & P2-2: Deep JSON/Unicode digits -> 400; duplicate/empty Range -> 416."""
    sid = await _create_session(client, "AdversarialHttp")

    # Deeply nested JSON -> 400 (never 500 RecursionError).
    deep_body = b'{"a":' + b"[" * 1200 + b"]" * 1200 + b"}"
    deep_res = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        content=deep_body,
        headers={"Content-Type": "application/json"},
    )
    assert deep_res.status_code == 400
    assert deep_res.json()["error"]["code"] == "invalid_request"

    # Unicode superscript digit part_no -> 400 (never 500 ValueError).
    init_res = await client.post(
        f"/api/sessions/{sid}/assets/uploads",
        json={
            "filename": "u.png",
            "size_bytes": 100,
            "declared_mime": "image/png",
        },
    )
    assert init_res.status_code == 201
    upload_id = init_res.json()["upload_id"]
    bad_part = await client.put(
        f"/api/sessions/{sid}/assets/uploads/{upload_id}/parts/%C2%B2",
        content=b"abc",
        headers={"Content-Type": "application/octet-stream"},
    )
    assert bad_part.status_code == 400
    assert bad_part.json()["error"]["code"] == "invalid_request"

    # Duplicate Range headers and empty Range header -> 416 range_not_satisfiable.
    png = _make_png_bytes(40, 40)
    asset = await _upload_image_end_to_end(
        client,
        sid,
        png,
        filename="range.png",
        declared_mime="image/png",
    )
    aid = asset["id"]
    dup_range = await client.get(
        f"/api/sessions/{sid}/assets/{aid}/content?variant=web",
        headers=[("Range", "bytes=0-1"), ("Range", "bytes=2-3")],
    )
    assert dup_range.status_code == 416
    assert dup_range.json()["error"]["code"] == "range_not_satisfiable"
    assert dup_range.headers["content-range"].startswith("bytes */")

    empty_range = await client.get(
        f"/api/sessions/{sid}/assets/{aid}/content?variant=web",
        headers=[("Range", "")],
    )
    assert empty_range.status_code == 416
    assert empty_range.json()["error"]["code"] == "range_not_satisfiable"

    non_ascii_range = await client.get(
        f"/api/sessions/{sid}/assets/{aid}/content?variant=web",
        headers=[(b"range", "bytes=\u00b2-\u00b3".encode("latin-1"))],
    )
    assert non_ascii_range.status_code == 416
    assert non_ascii_range.json()["error"]["code"] == "range_not_satisfiable"


@pytest.mark.anyio
async def test_option_1a_shared_blob_dedup_put_2560px_and_legacy_source_compat(  # noqa: PLR0915
    client: AsyncClient,
    fastapi_app: FastAPI,
    dbsession: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Option 1A shares source/web blob with 1 put call; legacy JPEG stays readable."""
    sid = await _create_session(client, "Option1A")

    # Create a 3200x1800 textured JPEG so raw upload size != normalized WebP
    # size and thumb (480x270) has a distinct sha256 from shared source/web.
    img = Image.new("RGB", (3200, 1800), (30, 80, 140))
    img.paste(Image.new("RGB", (1600, 900), (220, 120, 40)), (0, 0))
    img.paste(Image.new("RGB", (800, 900), (40, 190, 90)), (1600, 900))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    raw_jpeg = buf.getvalue()

    local_store = fastapi_app.state.media_service.blob_router.primary_store()
    orig_put = LocalFSBlobStore.put_private_blob
    put_shas: list[str] = []

    async def _spy_put(self: LocalFSBlobStore, **kwargs: Any) -> Any:
        put_shas.append(str(kwargs["sha256"]))
        return await orig_put(self, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(LocalFSBlobStore, "put_private_blob", _spy_put)
        asset = await _upload_image_end_to_end(
            client,
            sid,
            raw_jpeg,
            filename="hero-4k.jpg",
            declared_mime="image/jpeg",
            display_name="Hero 4K",
        )

    aid = asset["id"]
    assert asset["status"] == "ready"
    assert asset["original_filename"] == "hero-4k.jpg"
    assert asset["mime_type"] == "image/webp"
    assert (asset["width"], asset["height"]) == (2560, 1440)
    by_name = {v["name"]: v for v in asset["variants"]}
    assert by_name["source"]["mime_type"] == "image/webp"
    assert by_name["web"]["mime_type"] == "image/webp"
    assert by_name["source"]["size_bytes"] == by_name["web"]["size_bytes"]
    assert asset["size_bytes"] == by_name["source"]["size_bytes"]

    # Quota records normalized WebP size rather than raw JPEG upload size.
    listed = await client.get(f"/api/sessions/{sid}/assets")
    assert listed.status_code == 200
    assert listed.json()["quota"]["used_bytes"] == asset["size_bytes"]

    # put_private_blob was called ONCE per unique sha256 (3 calls for 4 variants).
    assert len(put_shas) == len(set(put_shas)) == 3
    assert put_shas.count(asset["sha256"]) == 1

    # DB: source and web MediaVariant rows share the EXACT same blob_id, ref_count == 2.
    db_variants = (
        await dbsession.scalars(
            select(MediaVariant).where(MediaVariant.asset_id == uuid.UUID(aid)),
        )
    ).all()
    var_map = {v.variant_name: v for v in db_variants}
    assert (
        var_map[MediaVariantName.SOURCE].blob_id
        == var_map[MediaVariantName.WEB].blob_id
    )
    shared_blob = await dbsession.get(
        MediaBlob,
        var_map[MediaVariantName.SOURCE].blob_id,
    )
    assert shared_blob is not None
    assert shared_blob.ref_count == 2
    assert shared_blob.mime_type == "image/webp"
    assert shared_blob.sha256 == asset["sha256"]

    # /content?variant=source and ?variant=web stream identical 2560x1440 WebP bytes.
    src_resp = await client.get(
        f"/api/sessions/{sid}/assets/{aid}/content?variant=source"
    )
    web_resp = await client.get(f"/api/sessions/{sid}/assets/{aid}/content?variant=web")
    assert src_resp.status_code == 200
    assert web_resp.status_code == 200
    assert src_resp.headers["content-type"] == "image/webp"
    assert src_resp.content == web_resp.content
    with Image.open(io.BytesIO(src_resp.content)) as streamed:
        assert streamed.format == "WEBP"
        assert streamed.size == (2560, 1440)

    # Backward compatibility: pre-existing legacy asset with distinct JPEG source blob.
    legacy_jpg = _make_jpeg_bytes(320, 200)
    legacy_jpg_sha = hashlib.sha256(legacy_jpg).hexdigest()
    legacy_jpg_path = tmp_path / "legacy_source.jpg"
    legacy_jpg_path.write_bytes(legacy_jpg)
    legacy_ref = await local_store.put_private_blob(
        sha256=legacy_jpg_sha,
        source_path=legacy_jpg_path,
        mime_type="image/jpeg",
        size_bytes=len(legacy_jpg),
    )

    legacy_webp_buf = io.BytesIO()
    Image.new("RGB", (320, 200), (220, 140, 50)).save(legacy_webp_buf, format="WEBP")
    legacy_webp = legacy_webp_buf.getvalue()
    legacy_webp_sha = hashlib.sha256(legacy_webp).hexdigest()
    legacy_webp_path = tmp_path / "legacy_web.webp"
    legacy_webp_path.write_bytes(legacy_webp)
    legacy_web_ref = await local_store.put_private_blob(
        sha256=legacy_webp_sha,
        source_path=legacy_webp_path,
        mime_type="image/webp",
        size_bytes=len(legacy_webp),
    )

    now = utc_now()
    legacy_asset_id = uuid.uuid4()
    legacy_src_blob = MediaBlob(
        id=uuid.uuid4(),
        sha256=legacy_jpg_sha,
        size_bytes=len(legacy_jpg),
        mime_type="image/jpeg",
        storage_backend=legacy_ref.storage_backend,
        storage_key=legacy_ref.storage_key,
        ref_count=1,
        created_at=now,
    )
    legacy_web_blob = MediaBlob(
        id=uuid.uuid4(),
        sha256=legacy_webp_sha,
        size_bytes=len(legacy_webp),
        mime_type="image/webp",
        storage_backend=legacy_web_ref.storage_backend,
        storage_key=legacy_web_ref.storage_key,
        ref_count=1,
        created_at=now,
    )
    dbsession.add_all([legacy_src_blob, legacy_web_blob])
    dbsession.add(
        MediaAsset(
            id=legacy_asset_id,
            owner_id=current_test_account().id,
            kind=MediaAssetKind.IMAGE,
            status=MediaAssetStatus.READY,
            display_name="Legacy Photo",
            original_filename="legacy.jpg",
            mime_type="image/jpeg",
            size_bytes=len(legacy_jpg),
            sha256=legacy_jpg_sha,
            width=320,
            height=200,
            tags=[],
            created_at=now,
            updated_at=now,
        ),
    )
    await dbsession.flush()
    dbsession.add_all(
        [
            AssetBinding(
                id=uuid.uuid4(),
                asset_id=legacy_asset_id,
                session_id=uuid.UUID(sid),
                scope=AssetBindingScope.SESSION_DRAFT,
                status=AssetBindingStatus.ACTIVE,
                created_at=now,
            ),
            MediaVariant(
                id=uuid.uuid4(),
                asset_id=legacy_asset_id,
                blob_id=legacy_src_blob.id,
                variant_name=MediaVariantName.SOURCE,
                mime_type="image/jpeg",
                size_bytes=len(legacy_jpg),
                width=320,
                height=200,
                created_at=now,
            ),
            MediaVariant(
                id=uuid.uuid4(),
                asset_id=legacy_asset_id,
                blob_id=legacy_web_blob.id,
                variant_name=MediaVariantName.WEB,
                mime_type="image/webp",
                size_bytes=len(legacy_webp),
                width=320,
                height=200,
                created_at=now,
            ),
        ],
    )
    await dbsession.commit()

    legacy_get = await client.get(f"/api/sessions/{sid}/assets/{legacy_asset_id}")
    assert legacy_get.status_code == 200
    assert legacy_get.json()["mime_type"] == "image/jpeg"
    legacy_content = await client.get(
        f"/api/sessions/{sid}/assets/{legacy_asset_id}/content?variant=source",
    )
    assert legacy_content.status_code == 200
    assert legacy_content.headers["content-type"] == "image/jpeg"
    assert legacy_content.content == legacy_jpg

    del_legacy = await client.delete(f"/api/sessions/{sid}/assets/{legacy_asset_id}")
    assert del_legacy.status_code == 200
    assert not await local_store.blob_exists(legacy_ref.storage_key)
    assert not await local_store.blob_exists(legacy_web_ref.storage_key)
