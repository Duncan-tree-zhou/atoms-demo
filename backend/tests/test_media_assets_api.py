"""End-to-end API tests for all 9 custom session media asset endpoints & middleware."""

from __future__ import annotations

import hashlib
import io
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.models.media_model import (
    MediaBlob,
    MediaStorageBackend,
    MediaUpload,
)
from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.services.media_storage import (
    BlobStoreRouter,
    FreeSpaceStatus,
    LocalFSBlobStore,
    S3CompatibleBlobStore,
)
from atoms_backend.time_utils import utc_now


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
    assert asset["width"] == 200
    assert asset["height"] == 120
    assert [v["name"] for v in asset["variants"]] == [
        "thumb",
        "web",
        "source",
        "agent_preview",
    ]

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
    await dbsession.flush()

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
    await dbsession.flush()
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
    await dbsession.flush()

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
        assert "response-content-type=image%2Fwebp" in location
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
