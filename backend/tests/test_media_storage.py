"""Unit tests for LocalFSBlobStore, S3CompatibleBlobStore, backfill, and reconcile."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.models.media_model import (
    AssetBinding,
    AssetBindingScope,
    AssetBindingStatus,
    MediaAsset,
    MediaAssetKind,
    MediaAssetStatus,
    MediaBlob,
    MediaStorageBackend,
    MediaVariant,
    MediaVariantName,
)
from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.services.media_backfill import backfill_blobs, reconcile_storage
from atoms_backend.services.media_storage import (
    BlobStoreError,
    BlobStoreRouter,
    LocalFSBlobStore,
    S3CompatibleBlobStore,
)
from tests.auth_helpers import current_test_account


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.mark.anyio
async def test_local_fs_blob_store_roundtrip_range_publish_and_revoke(
    tmp_path: Path,
) -> None:
    """LocalFSBlobStore stores content-addressed blobs, ranges, and /m/ snapshots."""
    blobs_dir = tmp_path / "media-blobs"
    published_dir = tmp_path / "published-media"
    store = LocalFSBlobStore(blobs_root=blobs_dir, published_root=published_dir)

    payload = b"0123456789abcdefghijklmnopqrstuvwxyz"
    sha = _sha256_bytes(payload)
    src = tmp_path / "input.bin"
    src.write_bytes(payload)

    ref = await store.put_private_blob(
        sha256=sha,
        source_path=src,
        mime_type="image/jpeg",
        size_bytes=len(payload),
    )
    assert ref.storage_backend == MediaStorageBackend.LOCAL_FS
    assert ref.storage_key == f"sha256/{sha[:2]}/{sha[2:4]}/{sha}"
    assert (blobs_dir / ref.storage_key).is_file()
    assert await store.blob_exists(ref.storage_key)

    # Byte-range streaming [4, 13] inclusive.
    chunks = [
        c async for c in store.open_private_stream(ref.storage_key, start=4, end=13)
    ]
    assert b"".join(chunks) == payload[4:14]

    # Publish under published-media/m/<public_token>/web.webp.
    pub_id = "AbCdEf0123456789_-AbCdEf"
    pub_rel = await store.publish_public_object(
        private_key=ref.storage_key,
        public_token=pub_id,
        filename="web.webp",
        mime_type="image/webp",
    )
    assert pub_rel == f"m/{pub_id}/web.webp"
    pub_file = published_dir / "m" / pub_id / "web.webp"
    assert pub_file.is_file()
    assert pub_file.read_bytes() == payload

    # Revoke removes the entire token prefix safely.
    await store.revoke_public_prefix(pub_id)
    assert not (published_dir / "m" / pub_id).exists()
    # Second revoke is idempotent.
    await store.revoke_public_prefix(pub_id)

    # Delete private blob idempotently.
    await store.delete_private_blob(ref.storage_key)
    assert not await store.blob_exists(ref.storage_key)
    await store.delete_private_blob(ref.storage_key)

    # Check free space returns valid percentages.
    free = await store.check_free_space(min_free_pct=0.0)
    assert free.total_bytes > 0
    assert free.ok is True


@pytest.mark.anyio
async def test_local_fs_blob_store_rejects_symlink_escape(tmp_path: Path) -> None:
    """LocalFSBlobStore refuses symlinked blob targets without following them."""
    blobs_dir = tmp_path / "media-blobs"
    secret = tmp_path / "secret.txt"
    secret.write_text("top-secret", encoding="utf-8")
    sha = _sha256_bytes(b"hello")
    key = LocalFSBlobStore.storage_key_for(sha)
    target = blobs_dir / key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(secret)

    store = LocalFSBlobStore(
        blobs_root=blobs_dir,
        published_root=tmp_path / "published-media",
    )
    assert not await store.blob_exists(key)
    with pytest.raises(BlobStoreError):
        await store.read_private_bytes(key, max_bytes=1024)
    with pytest.raises(BlobStoreError):
        await store.delete_private_blob(key)
    assert secret.read_text(encoding="utf-8") == "top-secret"


@pytest.mark.anyio
async def test_s3_compatible_blob_store_internal_and_presign(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """S3CompatibleBlobStore routes I/O to internal endpoint and presigns external."""
    objects: dict[str, tuple[bytes, dict[str, str]]] = {}
    seen_requests: list[tuple[str, str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:  # noqa: PLR0911
        seen_requests.append((request.method, str(request.url), dict(request.headers)))
        key = request.url.path.lstrip("/")
        if request.method == "GET" and request.url.params.get("list-type") == "2":
            prefix = request.url.params.get("prefix", "")
            matched = [k for k in sorted(objects.keys()) if k.startswith(prefix)]
            contents = "".join(f"<Contents><Key>{k}</Key></Contents>" for k in matched)
            xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                "<ListBucketResult><IsTruncated>false</IsTruncated>"
                f"{contents}</ListBucketResult>"
            )
            return httpx.Response(200, content=xml.encode("utf-8"))
        if request.method == "PUT":
            copy_src = request.headers.get("x-amz-copy-source")
            if copy_src:
                # /<bucket>/<src_key>
                _, _, src_key = copy_src.lstrip("/").partition("/")
                src_bytes, _ = objects[src_key]
                objects[key] = (src_bytes, dict(request.headers))
                return httpx.Response(200)
            objects[key] = (request.read(), dict(request.headers))
            return httpx.Response(200)
        if request.method == "HEAD":
            return httpx.Response(200 if key in objects else 404)
        if request.method == "GET":
            if key not in objects:
                return httpx.Response(404)
            data, _ = objects[key]
            range_hdr = request.headers.get("range")
            if range_hdr and range_hdr.startswith("bytes="):
                spec = range_hdr[len("bytes=") :]
                s_str, e_str = spec.split("-", 1)
                start = int(s_str)
                end = int(e_str) if e_str else len(data) - 1
                return httpx.Response(206, content=data[start : end + 1])
            return httpx.Response(200, content=data)
        if request.method == "DELETE":
            objects.pop(key, None)
            return httpx.Response(204)
        return httpx.Response(405)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        oss = S3CompatibleBlobStore(
            bucket="aether-private",
            region="cn-hangzhou",
            access_key_id="AKIDTEST123",
            access_key_secret="SECRETKEYTEST456",  # noqa: S106
            external_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
            internal_endpoint="https://oss-cn-hangzhou-internal.aliyuncs.com",
            http_client=client,
            local_disk_check_path=tmp_path,
        )
        payload = b"hello-oss-media-payload"
        sha = _sha256_bytes(payload)
        src = tmp_path / "sample.jpg"
        src.write_bytes(payload)

        ref = await oss.put_private_blob(
            sha256=sha,
            source_path=src,
            mime_type="image/jpeg",
            size_bytes=len(payload),
        )
        assert ref.storage_backend == MediaStorageBackend.ALIYUN_OSS
        assert ref.storage_key == f"private/blobs/sha256/{sha[:2]}/{sha[2:4]}/{sha}"
        # Server-side PUT used internal endpoint with SigV4 Authorization and
        # canonical object metadata (Content-Type + Cache-Control).
        assert "oss-cn-hangzhou-internal.aliyuncs.com" in seen_requests[-1][1]
        assert seen_requests[-1][2]["authorization"].startswith("AWS4-HMAC-SHA256 ")
        assert seen_requests[-1][2]["content-type"] == "image/jpeg"
        assert seen_requests[-1][2]["cache-control"] == "private, no-store"

        # Range GET streams exact slice via internal endpoint.
        sliced = b"".join(
            [c async for c in oss.open_private_stream(ref.storage_key, start=6, end=8)],
        )
        assert sliced == b"oss"

        # Presigned GET targets EXTERNAL endpoint with TTL<=300, keeping
        # response-cache-control and omitting OSS-disallowed header overrides.
        presigned = oss.presign_private_get(
            ref.storage_key,
            mime_type="image/jpeg",
            filename="hero.jpg",
            ttl_seconds=999,
        )
        assert presigned is not None
        parsed = urlsplit(presigned)
        assert parsed.netloc == "aether-private.oss-cn-hangzhou.aliyuncs.com"
        params = parse_qs(parsed.query)
        assert params["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
        assert params["X-Amz-Expires"] == ["300"]
        assert params["response-cache-control"] == ["private, no-store"]
        assert "response-content-type" not in params
        assert "response-content-disposition" not in params
        assert "X-Amz-Signature" in params

        # Publish uses server-side CopyObject into public/m/<token>/...
        pub_id = "ZyXwVu0123456789_-ZyXwVu"
        pub_key = await oss.publish_public_object(
            private_key=ref.storage_key,
            public_token=pub_id,
            filename="web.webp",
            mime_type="image/webp",
        )
        assert pub_key == f"public/m/{pub_id}/web.webp"
        assert pub_key in objects
        assert objects[pub_key][0] == payload
        assert (
            objects[pub_key][1]["cache-control"]
            == "public, max-age=31536000, immutable"
        )

        # Revoke lists & deletes public prefix.
        await oss.revoke_public_prefix(pub_id)
        assert pub_key not in objects


@pytest.mark.anyio
async def test_backfill_local_to_oss_and_reconcile(  # noqa: PLR0915
    dbsession: AsyncSession,
    tmp_path: Path,
) -> None:
    """Backfill migrates LocalFS blobs and active /m/ objects to OSS."""
    oss_objects: dict[str, bytes] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.path.lstrip("/")
        if request.method == "GET" and request.url.params.get("list-type") == "2":
            prefix = request.url.params.get("prefix", "")
            matched = [k for k in sorted(oss_objects.keys()) if k.startswith(prefix)]
            contents = "".join(f"<Contents><Key>{k}</Key></Contents>" for k in matched)
            xml = (
                "<ListBucketResult><IsTruncated>false</IsTruncated>"
                f"{contents}</ListBucketResult>"
            )
            return httpx.Response(200, content=xml.encode("utf-8"))
        if request.method == "PUT":
            copy_src = request.headers.get("x-amz-copy-source")
            if copy_src:
                _, _, src_key = copy_src.lstrip("/").partition("/")
                oss_objects[key] = oss_objects[src_key]
            else:
                oss_objects[key] = request.read()
            return httpx.Response(200)
        if request.method == "HEAD":
            return httpx.Response(200 if key in oss_objects else 404)
        if request.method == "DELETE":
            oss_objects.pop(key, None)
            return httpx.Response(204)
        return httpx.Response(404)

    local = LocalFSBlobStore(
        blobs_root=tmp_path / "media-blobs",
        published_root=tmp_path / "published-media",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        oss = S3CompatibleBlobStore(
            bucket="aether-bucket",
            region="cn-hangzhou",
            access_key_id="AK",
            access_key_secret="SK",  # noqa: S106
            external_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
            internal_endpoint="https://oss-cn-hangzhou-internal.aliyuncs.com",
            http_client=client,
            local_disk_check_path=tmp_path,
        )
        router = BlobStoreRouter(local_store=local, oss_store=oss)

        payload = b"backfill-image-bytes"
        sha = _sha256_bytes(payload)
        src = tmp_path / "b.webp"
        src.write_bytes(payload)
        local_ref = await local.put_private_blob(
            sha256=sha,
            source_path=src,
            mime_type="image/webp",
            size_bytes=len(payload),
        )
        now = datetime.now(UTC)
        owner_id = current_test_account().id
        session = Session(
            id=uuid.uuid4(),
            owner_id=owner_id,
            title="Backfill test",
            status=SessionStatus.IDLE,
            created_at=now,
            updated_at=now,
        )
        blob = MediaBlob(
            id=uuid.uuid4(),
            sha256=sha,
            size_bytes=len(payload),
            mime_type="image/webp",
            storage_backend=MediaStorageBackend.LOCAL_FS,
            storage_key=local_ref.storage_key,
            ref_count=1,
            created_at=now,
        )
        asset = MediaAsset(
            id=uuid.uuid4(),
            owner_id=owner_id,
            kind=MediaAssetKind.IMAGE,
            status=MediaAssetStatus.READY,
            display_name="Backfill",
            original_filename="b.webp",
            mime_type="image/webp",
            size_bytes=len(payload),
            sha256=sha,
            width=10,
            height=10,
            created_at=now,
            updated_at=now,
        )
        variant = MediaVariant(
            id=uuid.uuid4(),
            asset_id=asset.id,
            blob_id=blob.id,
            variant_name=MediaVariantName.WEB,
            mime_type="image/webp",
            size_bytes=len(payload),
            width=10,
            height=10,
            created_at=now,
        )
        pub_id = "BackfillToken01234567890"
        binding = AssetBinding(
            id=uuid.uuid4(),
            asset_id=asset.id,
            session_id=session.id,
            scope=AssetBindingScope.PUBLISHED_SNAPSHOT,
            publish_version="20261230T100000Z",
            public_token=pub_id,
            status=AssetBindingStatus.ACTIVE,
            created_at=now,
        )
        dbsession.add_all([session, blob, asset])
        await dbsession.flush()
        dbsession.add_all([variant, binding])
        await dbsession.flush()

        report = await backfill_blobs(
            dbsession,
            router,
            target_backend=MediaStorageBackend.ALIYUN_OSS,
        )
        assert report.errors == []
        assert report.migrated_blobs == 1
        assert report.synced_public_objects == 1
        assert blob.storage_backend == MediaStorageBackend.ALIYUN_OSS
        assert f"public/m/{pub_id}/web.webp" in oss_objects

        # Verify reconciliation catches and deletes the local orphan blob.
        reconcile = await reconcile_storage(dbsession, router, delete_orphans=True)
        assert reconcile.checked_blobs == 1
        assert reconcile.missing_in_storage == []
        assert local_ref.storage_key in reconcile.orphan_in_storage
        assert reconcile.deleted_orphans == 1
        assert not await local.blob_exists(local_ref.storage_key)


@pytest.mark.anyio
async def test_dual_read_publish_local_to_oss_streams_via_temp_file(
    tmp_path: Path,
) -> None:
    """Dual-read publish from LocalFS -> OSS streams chunks without RAM buffering."""
    local = LocalFSBlobStore(
        blobs_root=tmp_path / "blobs",
        published_root=tmp_path / "published",
    )
    payload = b"streaming-mp4-chunk-" * 10_000
    sha = hashlib.sha256(payload).hexdigest()
    src = tmp_path / "sample.mp4"
    src.write_bytes(payload)
    local_ref = await local.put_private_blob(
        sha256=sha,
        source_path=src,
        mime_type="video/mp4",
        size_bytes=len(payload),
    )

    uploaded: dict[str, tuple[bytes, dict[str, str]]] = {}

    def _handler(request: httpx.Request) -> httpx.Response:
        key = request.url.path.lstrip("/")
        if request.method == "PUT":
            uploaded[key] = (request.read(), dict(request.headers))
            return httpx.Response(200)
        return httpx.Response(404)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(_handler),
    ) as mock_http:
        oss = S3CompatibleBlobStore(
            bucket="aether-priv",
            region="cn-hangzhou",
            access_key_id="AKID",
            access_key_secret="SKSECRET",  # noqa: S106
            external_endpoint="https://oss-cn-hangzhou.aliyuncs.com",
            internal_endpoint="https://oss-cn-hangzhou-internal.aliyuncs.com",
            http_client=mock_http,
            local_disk_check_path=tmp_path,
        )
        pub_id = "DualReadStreamToken123456"
        dest_key = await oss.publish_public_object(
            private_key=local_ref.storage_key,
            public_token=pub_id,
            filename="source.mp4",
            mime_type="video/mp4",
            source_store=local,
        )
        assert dest_key == f"public/m/{pub_id}/source.mp4"
        body, headers = uploaded[dest_key]
        assert body == payload
        assert headers["content-length"] == str(len(payload))
        assert headers["x-amz-content-sha256"] == sha
        assert headers["cache-control"] == "public, max-age=31536000, immutable"
