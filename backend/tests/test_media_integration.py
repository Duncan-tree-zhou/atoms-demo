"""Integration tests for media workspace sync, publish, deletion, and sanitizer."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import uuid
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
)

from atoms_backend.db.models.media_model import (
    AssetBinding,
    AssetBindingScope,
    AssetBindingStatus,
    MediaAsset,
    MediaBlob,
    MediaVariant,
)
from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.services.deletion import DeletionCoordinator
from atoms_backend.services.media_service import MediaAssetService
from atoms_backend.services.media_storage import BlobStoreRouter, LocalFSBlobStore
from atoms_backend.services.media_workspace import (
    AETHER_PREVIEWS_DIRNAME,
    sync_workspace_media,
)
from atoms_backend.services.path_sanitizer import AssistantPathSanitizer
from atoms_backend.services.publish import (
    PublishBuildOutcome,
    PublishCoordinator,
    PublishMetadata,
    WorkerPublishClient,
)
from atoms_backend.services.publish_meta import normalize_publish_file
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.task_context import (
    STATIC_TASK_CONTEXT_HEADER,
    TASK_DATA_END,
    TASK_DATA_FENCE,
    build_execution_task_context,
    build_planning_task_context,
)
from atoms_backend.services.turn_coordinator import TurnCoordinator
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.settings import DEFAULT_TEMPLATE_DIR, settings
from atoms_backend.time_utils import utc_now
from atoms_backend.worker.isolation import (
    AGENT_INSTRUCTION_PREFIX,
    MEDIA_ASSETS_GUIDANCE,
    PLANNING_INSTRUCTION_PREFIX,
)
from atoms_backend.worker.publish import (
    _restore_draft_manifest_sync,
    _swap_in_publish_manifest_sync,
)
from tests.fakes import FakeEngine


def _make_jpeg_bytes(width: int = 160, height: int = 100) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (90, 160, 110)).save(buf, format="JPEG")
    return buf.getvalue()


def test_path_sanitizer_preserves_published_m_urls_while_redacting_media() -> None:
    """Published /m/<token>/<variant> URLs MUST NOT be redacted by path_sanitizer."""
    sanitizer = AssistantPathSanitizer.for_workspace(
        workspace_path=Path(
            "/opt/atoms-demo/data/workspaces/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f",
        ),
    )
    published_url = "/m/AbCdEf0123456789_-AbCdEf/web.webp"
    text = f"Use {published_url} for the hero and never /media/secret/file.png."
    sanitized = sanitizer.sanitize(text)
    assert published_url in sanitized
    assert "/media/secret/file.png" not in sanitized


def test_task_context_assets_and_static_isolation_guidance() -> None:
    """Task context injects sorted assets with escaping; static prefix unchanged."""
    assets = [
        {
            "asset_id": "4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d",
            "kind": "image",
            "display_name": "Hero <script>",
            "alt_text": "Alt >>>",
            "tags": ["hero"],
            "width": 1200,
            "height": 800,
            "duration_ms": None,
            "preview_path": ".aether-previews/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d.jpg",
        },
    ]
    planning = build_planning_task_context(["Build site"], assets=assets)
    execution = build_execution_task_context(
        ["Build site"],
        {"plan_id": "p1", "title": "Plan", "summary": "Sum", "steps": []},
        assets=assets,
    )
    for prompt in (planning, execution):
        assert prompt.startswith(STATIC_TASK_CONTEXT_HEADER)
        start = prompt.index(TASK_DATA_FENCE) + len(TASK_DATA_FENCE)
        end = prompt.index(TASK_DATA_END)
        raw_json = prompt[start:end].strip()
        assert "<script>" not in raw_json
        assert "\\u003cscript\\u003e" in raw_json
        parsed = json.loads(raw_json)
        assert parsed["assets"] == assets

    assert MEDIA_ASSETS_GUIDANCE in AGENT_INSTRUCTION_PREFIX
    assert MEDIA_ASSETS_GUIDANCE in PLANNING_INSTRUCTION_PREFIX


def test_publish_meta_resolves_own_session_m_og_image_and_rejects_foreign(
    tmp_path: Path,
) -> None:
    """Root-relative /m/<token>/... og:image resolves only for session-owned tokens."""
    own_pub_id = "OwnToken0123456789_-OwnT"
    foreign_pub_id = "ForeignToken0123456789_X"

    snap_own = tmp_path / "snap-own"
    snap_own.mkdir()
    idx_own = snap_own / "index.html"
    idx_own.write_text(
        f"<html><head><title>Coffee</title>"
        f'<meta property="og:image" content="/m/{own_pub_id}/web.webp">'
        f"</head><body></body></html>",
        encoding="utf-8",
    )
    normalize_publish_file(
        idx_own,
        session_id=str(uuid.uuid4()),
        session_title="Coffee",
        public_origin="https://aether.treezh.com",
        allowed_media_tokens={own_pub_id},
    )
    assert (
        f'content="https://aether.treezh.com/m/{own_pub_id}/web.webp"'
        in idx_own.read_text(encoding="utf-8")
    )

    snap_foreign = tmp_path / "snap-foreign"
    snap_foreign.mkdir()
    idx_foreign = snap_foreign / "index.html"
    idx_foreign.write_text(
        f"<html><head><title>Coffee</title>"
        f'<meta property="og:image" content="/m/{foreign_pub_id}/web.webp">'
        f"</head><body></body></html>",
        encoding="utf-8",
    )
    normalize_publish_file(
        idx_foreign,
        session_id=str(uuid.uuid4()),
        session_title="Coffee",
        public_origin="https://aether.treezh.com",
        allowed_media_tokens={own_pub_id},
    )
    rendered = idx_foreign.read_text(encoding="utf-8")
    assert foreign_pub_id not in rendered
    assert "/share-card.png" in rendered


class _FakePublishClient(WorkerPublishClient):
    """Fake worker publish client that records manifest swaps and stages index.html."""

    def __init__(
        self,
        workspace_service: WorkspaceService,
        *,
        should_fail: bool = False,
    ) -> None:
        super().__init__()
        self._ws = workspace_service
        self.should_fail = should_fail
        self.seen_manifests: list[dict[str, Any] | None] = []

    async def build(self, metadata: PublishMetadata) -> PublishBuildOutcome:
        self.seen_manifests.append(metadata.assets_manifest)
        parsed = uuid.UUID(metadata.session_id)
        ws = self._ws.workspace_path(parsed)
        prev = None
        if metadata.assets_manifest is not None:
            prev = _swap_in_publish_manifest_sync(
                ws,
                metadata.assets_manifest,
                self._ws.template_dir,
            )
            # Verify published mode manifest was written for the build.
            during = json.loads(
                (ws / "app" / "src" / "lib" / "aetherAssets.json").read_text(
                    encoding="utf-8",
                ),
            )
            assert during["mode"] == "published"
        try:
            if self.should_fail:
                return PublishBuildOutcome(
                    succeeded=False,
                    code="build_error",
                    message="Simulated build failure.",
                )
            staging = self._ws.staging_path(parsed)
            staging.mkdir(parents=True, exist_ok=True)
            (staging / "index.html").write_text(
                "<html><head><title>Built Site</title></head><body>ok</body></html>",
                encoding="utf-8",
            )
            return PublishBuildOutcome(succeeded=True, log_file="publish.log")
        finally:
            if metadata.assets_manifest is not None:
                _restore_draft_manifest_sync(ws, prev)

    async def finalize(self, metadata: PublishMetadata) -> PublishBuildOutcome:
        del metadata
        return PublishBuildOutcome(succeeded=True)

    async def restore(self, metadata: PublishMetadata) -> PublishBuildOutcome:
        del metadata
        return PublishBuildOutcome(succeeded=True, restored=True)


async def _seed_ready_image_asset(
    media_service: MediaAssetService,
    session_factory: async_sessionmaker[AsyncSession],
    session_id: uuid.UUID,
) -> str:
    jpeg = _make_jpeg_bytes(160, 100)
    sha = hashlib.sha256(jpeg).hexdigest()
    async with session_factory() as db:
        init_payload = json.dumps(
            {
                "filename": "hero.jpg",
                "size_bytes": len(jpeg),
                "declared_mime": "image/jpeg",
                "sha256": sha,
            },
        ).encode("utf-8")
        # Bypass rate limiter in direct service setup by injecting dummy pool?
        # Easier: use real Redis pool from settings.
        from redis.asyncio import ConnectionPool

        pool = ConnectionPool.from_url(str(settings.redis_url))
        try:
            init = await media_service.init_upload(
                db,
                str(session_id),
                init_payload,
                content_type="application/json",
                client_ip="127.0.0.1",
                redis_pool=pool,
            )
            upload_id = init["upload_id"]
            upload_dir = settings.media_uploads_path / str(session_id) / upload_id
            upload_dir.mkdir(parents=True, exist_ok=True)
            (upload_dir / "part-1.bin").write_bytes(jpeg)
            from atoms_backend.db.models.media_model import MediaUpload

            upload = await db.get(MediaUpload, uuid.UUID(upload_id))
            assert upload is not None
            upload.parts_json = {"1": {"size_bytes": len(jpeg), "sha256": sha}}
            await db.commit()
            status, asset = await media_service.complete_upload(
                db,
                str(session_id),
                upload_id,
                b"{}",
                content_type="application/json",
                client_ip="127.0.0.1",
                redis_pool=pool,
            )
            assert status == 201
            return str(asset["id"])
        finally:
            await pool.disconnect()


@pytest.mark.anyio
async def test_workspace_sync_symlink_safety_publish_isolation_and_3step_deletion(  # noqa: PLR0915
    _engine: AsyncEngine,
    isolated_data_dir: Path,
) -> None:
    """Verify workspace sync, publish isolation, 0-asset republish, and deletion."""
    session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    ws_service = WorkspaceService(
        data_dir=isolated_data_dir,
        template_dir=DEFAULT_TEMPLATE_DIR,
    )
    hub = SessionHub()
    blob_router = BlobStoreRouter(
        local_store=LocalFSBlobStore(
            blobs_root=isolated_data_dir / "media-blobs",
            published_root=isolated_data_dir / "published-media",
        ),
    )
    media_service = MediaAssetService(
        hub=hub,
        workspace_service=ws_service,
        blob_router=blob_router,
        get_session_factory=lambda: session_factory,
    )
    turn_coordinator = TurnCoordinator(
        hub=hub,
        workspace_service=ws_service,
        get_engine=FakeEngine,
        get_session_factory=lambda: session_factory,
        media_service=media_service,
    )
    fake_pub_client = _FakePublishClient(ws_service)
    publish_coordinator = PublishCoordinator(
        hub=hub,
        workspace_service=ws_service,
        turn_coordinator=turn_coordinator,
        get_publish_client=lambda: fake_pub_client,
        get_session_factory=lambda: session_factory,
        media_service=media_service,
    )
    deletion_coordinator = DeletionCoordinator(
        hub=hub,
        workspace_service=ws_service,
        turn_coordinator=turn_coordinator,
        get_session_factory=lambda: session_factory,
        media_service=media_service,
    )

    session_id = uuid.uuid4()
    ws_path = ws_service.create_session_workspace(session_id)
    now = utc_now()
    async with session_factory() as db:
        db.add(
            Session(
                id=session_id,
                title="Media Publish Test",
                status=SessionStatus.IDLE,
                created_at=now,
                updated_at=now,
            ),
        )
        await db.commit()

    asset_id = await _seed_ready_image_asset(media_service, session_factory, session_id)

    # Plant a symlink at .aether-previews/<asset_id>.jpg pointing outside workspace;
    # sync MUST unlink the symlink without modifying the outside file!
    outside_secret = isolated_data_dir / "outside-secret.txt"
    outside_secret.write_text("do-not-overwrite", encoding="utf-8")
    previews_dir = ws_path / AETHER_PREVIEWS_DIRNAME
    previews_dir.mkdir(exist_ok=True)
    planted = previews_dir / f"{asset_id}.jpg"
    if planted.exists() or planted.is_symlink():
        planted.unlink()
    planted.symlink_to(outside_secret)

    async with session_factory() as db:
        bundles = await media_service.load_ready_asset_bundles(db, session_id)
    await sync_workspace_media(ws_service, session_id, bundles, blob_router)

    assert not planted.is_symlink()
    assert planted.is_file()
    assert outside_secret.read_text(encoding="utf-8") == "do-not-overwrite"
    manifest_path = ws_path / "app" / "src" / "lib" / "aetherAssets.json"
    draft_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert draft_manifest["mode"] == "draft"
    assert asset_id in draft_manifest["assets"]
    assert "agent_preview" not in draft_manifest["assets"][asset_id]["variants"]

    # 1. Publish #1 succeeds -> published_snapshot active, /m/<token>/web.webp created,
    #    workspace restored back to mode: "draft"!
    await publish_coordinator.request_publish(str(session_id))
    while publish_coordinator._active_job is not None:  # noqa: SLF001
        await asyncio.sleep(0.02)

    after_pub1_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert after_pub1_manifest["mode"] == "draft"

    async with session_factory() as db:
        active_bindings = (
            await db.scalars(
                select(AssetBinding).where(
                    AssetBinding.session_id == session_id,
                    AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                    AssetBinding.status == AssetBindingStatus.ACTIVE,
                ),
            )
        ).all()
    assert len(active_bindings) == 1
    token_v1 = active_bindings[0].public_token
    assert token_v1 is not None
    pub_web_v1 = isolated_data_dir / "published-media" / "m" / token_v1 / "web.webp"
    assert pub_web_v1.is_file()
    assert not (
        isolated_data_dir / "published-media" / "m" / token_v1 / "agent_preview.jpg"
    ).exists()

    # 2. Failed publish #2 rolls back ONLY staging bindings and keeps v1 live intact!
    fake_pub_client.should_fail = True
    await publish_coordinator.request_publish(str(session_id))
    while publish_coordinator._active_job is not None:  # noqa: SLF001
        await asyncio.sleep(0.02)
    assert pub_web_v1.is_file()
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["mode"] == "draft"

    # 3. Soft-deleting draft while v1 is live returns still_used_by_published=True.
    #    and keeps v1 /m/... intact!
    async with session_factory() as db:
        del_result = await media_service.delete_asset(db, str(session_id), asset_id)
    assert del_result["still_used_by_published"] is True
    assert pub_web_v1.is_file()

    # 4. Republish with 0 ready assets flips v1 active -> revoked and GCs blobs.
    #    and GCs unreferenced blobs!
    fake_pub_client.should_fail = False
    await publish_coordinator.request_publish(str(session_id))
    while publish_coordinator._active_job is not None:  # noqa: SLF001
        await asyncio.sleep(0.02)
    assert not (isolated_data_dir / "published-media" / "m" / token_v1).exists()
    async with session_factory() as db:
        remaining_blobs = (await db.scalars(select(MediaBlob))).all()
        assert remaining_blobs == []

    # 5. Seed another asset, publish it, then run 3-step deletion + final DELETE.
    asset_id_2 = await _seed_ready_image_asset(
        media_service, session_factory, session_id
    )
    await publish_coordinator.request_publish(str(session_id))
    while publish_coordinator._active_job is not None:  # noqa: SLF001
        await asyncio.sleep(0.02)
    async with session_factory() as db:
        b2 = await db.scalar(
            select(AssetBinding).where(
                AssetBinding.session_id == session_id,
                AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                AssetBinding.status == AssetBindingStatus.ACTIVE,
            ),
        )
        assert b2 is not None and b2.public_token is not None
        token_v2 = b2.public_token
    assert (
        isolated_data_dir / "published-media" / "m" / token_v2 / "web.webp"
    ).is_file()

    # Plant stray upload temp dir to verify clean_files sweeps it.
    stray_upload = isolated_data_dir / "media-uploads" / str(session_id) / "stray"
    stray_upload.mkdir(parents=True, exist_ok=True)
    (stray_upload / "part-1.bin").write_bytes(b"leftover")

    await deletion_coordinator.request_delete(str(session_id))
    while deletion_coordinator._has_live_task(str(session_id)):  # noqa: SLF001
        await asyncio.sleep(0.02)

    assert not (isolated_data_dir / "published-media" / "m" / token_v2).exists()
    assert not (isolated_data_dir / "media-uploads" / str(session_id)).exists()
    assert not ws_path.exists()

    await deletion_coordinator.delete_session(str(session_id))
    async with session_factory() as db:
        assert (await db.scalars(select(MediaAsset))).all() == []
        assert (await db.scalars(select(MediaVariant))).all() == []
        assert (await db.scalars(select(MediaBlob))).all() == []
        assert (await db.scalars(select(AssetBinding))).all() == []
    del asset_id_2

    await publish_coordinator.shutdown()
    await deletion_coordinator.shutdown()
    await media_service.shutdown()
    await turn_coordinator.shutdown()
    await hub.shutdown()


@pytest.mark.anyio
async def test_async_202_processing_and_deletion_race_suppression(
    _engine: AsyncEngine,
    isolated_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Async mode returns 202 and broadcasts ready once processing finishes."""
    session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    ws_service = WorkspaceService(
        data_dir=isolated_data_dir,
        template_dir=DEFAULT_TEMPLATE_DIR,
    )
    hub = SessionHub()
    frames: list[dict[str, Any]] = []
    orig_broadcast = hub.broadcast

    async def _capture(session_id: str, frame: dict[str, Any]) -> None:
        frames.append(frame)
        await orig_broadcast(session_id, frame)

    monkeypatch.setattr(hub, "broadcast", _capture)
    blob_router = BlobStoreRouter(
        local_store=LocalFSBlobStore(
            blobs_root=isolated_data_dir / "media-blobs",
            published_root=isolated_data_dir / "published-media",
        ),
    )
    media_service = MediaAssetService(
        hub=hub,
        workspace_service=ws_service,
        blob_router=blob_router,
        get_session_factory=lambda: session_factory,
        sync_complete_wait_seconds=0.0,
    )

    session_id = uuid.uuid4()
    ws_service.create_session_workspace(session_id)
    now = utc_now()
    async with session_factory() as db:
        db.add(
            Session(
                id=session_id,
                title="Async 202 Test",
                status=SessionStatus.IDLE,
                created_at=now,
                updated_at=now,
            ),
        )
        await db.commit()

    from redis.asyncio import ConnectionPool

    pool = ConnectionPool.from_url(str(settings.redis_url))
    try:
        jpeg = _make_jpeg_bytes(90, 90)
        sha = hashlib.sha256(jpeg).hexdigest()
        async with session_factory() as db:
            init = await media_service.init_upload(
                db,
                str(session_id),
                json.dumps(
                    {
                        "filename": "async.jpg",
                        "size_bytes": len(jpeg),
                        "declared_mime": "image/jpeg",
                        "sha256": sha,
                    },
                ).encode("utf-8"),
                content_type="application/json",
                client_ip="127.0.0.1",
                redis_pool=pool,
            )
            upload_id = init["upload_id"]
            asset_id = init["asset_id"]
            upload_dir = settings.media_uploads_path / str(session_id) / upload_id
            upload_dir.mkdir(parents=True, exist_ok=True)
            (upload_dir / "part-1.bin").write_bytes(jpeg)
            from atoms_backend.db.models.media_model import MediaUpload

            upload = await db.get(MediaUpload, uuid.UUID(upload_id))
            assert upload is not None
            upload.parts_json = {"1": {"size_bytes": len(jpeg), "sha256": sha}}
            await db.commit()

            status_code, body = await media_service.complete_upload(
                db,
                str(session_id),
                upload_id,
                b"{}",
                content_type="application/json",
                client_ip="127.0.0.1",
                redis_pool=pool,
            )
            assert status_code == 202
            assert body["status"] == "processing"

        # Wait for background processing task to finish and broadcast ready.
        for _ in range(100):
            if any(
                f.get("type") == "asset_updated"
                and f.get("asset", {}).get("id") == asset_id
                and f.get("asset", {}).get("status") == "ready"
                for f in frames
            ):
                break
            await asyncio.sleep(0.02)
        assert any(
            f.get("type") == "asset_updated"
            and f.get("asset", {}).get("id") == asset_id
            and f.get("asset", {}).get("status") == "ready"
            for f in frames
        )
    finally:
        await pool.disconnect()
        await media_service.shutdown()
        await hub.shutdown()
