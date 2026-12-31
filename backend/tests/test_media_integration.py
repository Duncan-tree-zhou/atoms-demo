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
from tests.auth_helpers import current_test_account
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
                owner_id=current_test_account().id,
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
                owner_id=current_test_account().id,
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


@pytest.mark.anyio
async def test_publish_activation_failure_preserves_prior_published_media(  # noqa: PLR0915
    _engine: AsyncEngine,
    isolated_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P1-2: DB activation/commit failure never revokes prior /m/ media or swallows."""
    session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    hub = SessionHub()
    ws_service = WorkspaceService(
        data_dir=isolated_data_dir,
        template_dir=DEFAULT_TEMPLATE_DIR,
    )
    local_store = LocalFSBlobStore(
        blobs_root=isolated_data_dir / "media-blobs",
        published_root=isolated_data_dir / "published-media",
    )
    router = BlobStoreRouter(local_store=local_store)
    media_service = MediaAssetService(
        hub=hub,
        workspace_service=ws_service,
        blob_router=router,
        get_session_factory=lambda: session_factory,
    )
    turn_coord = TurnCoordinator(
        hub=hub,
        workspace_service=ws_service,
        get_engine=FakeEngine,
        get_session_factory=lambda: session_factory,
        media_service=media_service,
    )

    session_id = uuid.uuid4()
    ws_service.create_session_workspace(session_id)
    now = utc_now()
    async with session_factory() as db:
        db.add(
            Session(
                id=session_id,
                owner_id=current_test_account().id,
                title="Publish Rollback Test",
                status=SessionStatus.IDLE,
                created_at=now,
                updated_at=now,
            ),
        )
        await db.commit()

    from redis.asyncio import ConnectionPool

    pool = ConnectionPool.from_url(str(settings.redis_url))
    try:
        jpeg = _make_jpeg_bytes(100, 80)
        sha = hashlib.sha256(jpeg).hexdigest()
        async with session_factory() as db:
            init = await media_service.init_upload(
                db,
                str(session_id),
                json.dumps(
                    {
                        "filename": "v1.jpg",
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
            upload_dir = settings.media_uploads_path / str(session_id) / upload_id
            upload_dir.mkdir(parents=True, exist_ok=True)
            (upload_dir / "part-1.bin").write_bytes(jpeg)
            from atoms_backend.db.models.media_model import MediaUpload

            upload = await db.get(MediaUpload, uuid.UUID(upload_id))
            assert upload is not None
            upload.parts_json = {"1": {"size_bytes": len(jpeg), "sha256": sha}}
            await db.commit()
            status_code, _ = await media_service.complete_upload(
                db,
                str(session_id),
                upload_id,
                b"{}",
                content_type="application/json",
                client_ip="127.0.0.1",
                redis_pool=pool,
            )
            assert status_code == 201

        class _FakeWorkerClient(WorkerPublishClient):
            def __init__(self) -> None:
                self.version_count = 0

            async def build(self, metadata: PublishMetadata) -> PublishBuildOutcome:
                self.version_count += 1
                staging = ws_service.staging_path(session_id)
                staging.mkdir(parents=True, exist_ok=True)
                (staging / "index.html").write_text(
                    f"<html><head></head><body>v{self.version_count}</body></html>",
                    encoding="utf-8",
                )
                return PublishBuildOutcome(succeeded=True)

            async def finalize(self, metadata: PublishMetadata) -> PublishBuildOutcome:
                return PublishBuildOutcome(succeeded=True)

            async def restore(self, metadata: PublishMetadata) -> PublishBuildOutcome:
                return PublishBuildOutcome(succeeded=True)

            async def cancel(self, sid: str) -> None:
                return None

        fake_client = _FakeWorkerClient()
        publish_coord = PublishCoordinator(
            hub=hub,
            workspace_service=ws_service,
            turn_coordinator=turn_coord,
            get_publish_client=lambda: fake_client,
            get_session_factory=lambda: session_factory,
            media_service=media_service,
        )

        # Publish v1 succeeds cleanly.
        await publish_coord.request_publish(str(session_id))
        while publish_coord._active_job is not None:  # noqa: SLF001
            await asyncio.sleep(0.02)
        async with session_factory() as db:
            v1_bindings = (
                await db.scalars(
                    select(AssetBinding).where(
                        AssetBinding.session_id == session_id,
                        AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                        AssetBinding.status == AssetBindingStatus.ACTIVE,
                    ),
                )
            ).all()
        assert len(v1_bindings) == 1
        v1_pub_id = v1_bindings[0].public_token
        assert v1_pub_id is not None
        v1_file = isolated_data_dir / "published-media" / "m" / v1_pub_id / "web.webp"
        assert v1_file.is_file()

        # Simulate DB failure during v2 activation inside _persist_success.
        async def _boom_activate(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("simulated DB failure during activation")

        monkeypatch.setattr(
            media_service,
            "activate_publish_snapshot_in_tx",
            _boom_activate,
        )
        await publish_coord.request_publish(str(session_id))
        while publish_coord._active_job is not None:  # noqa: SLF001
            await asyncio.sleep(0.02)

        async with session_factory() as db:
            row = await db.get(Session, session_id)
            assert row is not None
            assert row.status == SessionStatus.FAILED
            assert row.published_url is not None
            still_active = (
                await db.scalars(
                    select(AssetBinding).where(
                        AssetBinding.session_id == session_id,
                        AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                        AssetBinding.status == AssetBindingStatus.ACTIVE,
                    ),
                )
            ).all()
            remaining_staging = (
                await db.scalars(
                    select(AssetBinding).where(
                        AssetBinding.session_id == session_id,
                        AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                        AssetBinding.status == AssetBindingStatus.STAGING,
                    ),
                )
            ).all()
        # Prior v1 binding AND physical /m/<v1>/ file MUST still be intact;
        # failed v2 staging binding MUST be rolled back!
        assert len(still_active) == 1
        assert still_active[0].public_token == v1_pub_id
        assert remaining_staging == []
        assert v1_file.is_file()
        assert (ws_service.published_path(session_id) / "index.html").read_text(
            encoding="utf-8",
        ).find("v1") != -1
        await publish_coord.shutdown()
        await turn_coord.shutdown()
    finally:
        await pool.disconnect()
        await media_service.shutdown()
        await hub.shutdown()


@pytest.mark.anyio
async def test_gc_physical_blobs_preserves_reinserted_sha256_and_workspace_dir_recovery(  # noqa: PLR0915
    _engine: AsyncEngine,
    tmp_path: Path,
) -> None:
    """P1-3 & P1-5: GC checks DB under sha256 lock; workspace handles dir & symlink."""
    from atoms_backend.db.models.media_model import MediaStorageBackend
    from atoms_backend.services.media_gc import BlobGcTarget, gc_physical_blobs
    from atoms_backend.services.media_workspace import (
        EMPTY_DRAFT_MANIFEST,
        write_workspace_manifest_sync,
    )

    session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    local_store = LocalFSBlobStore(
        blobs_root=tmp_path / "media-blobs",
        published_root=tmp_path / "published-media",
    )
    router = BlobStoreRouter(local_store=local_store)

    # Seed a physical blob + live media_blobs row with matching sha256.
    blob_bytes = b"shared-content-addressed-blob"
    sha = hashlib.sha256(blob_bytes).hexdigest()
    src_file = tmp_path / "src.bin"
    src_file.write_bytes(blob_bytes)
    ref = await local_store.put_private_blob(
        sha256=sha,
        source_path=src_file,
        mime_type="image/png",
        size_bytes=len(blob_bytes),
    )
    blob_id = uuid.uuid4()
    async with session_factory() as db:
        db.add(
            MediaBlob(
                id=blob_id,
                sha256=sha,
                size_bytes=len(blob_bytes),
                mime_type="image/png",
                storage_backend=MediaStorageBackend.LOCAL_FS,
                storage_key=ref.storage_key,
                ref_count=1,
                created_at=utc_now(),
            ),
        )
        await db.commit()

    target = BlobGcTarget(
        storage_backend=MediaStorageBackend.LOCAL_FS,
        storage_key=ref.storage_key,
        sha256=sha,
    )
    # Concurrent re-insertion exists in DB -> GC MUST NOT delete physical file!
    await gc_physical_blobs(
        router,
        [target],
        get_session_factory=lambda: session_factory,
    )
    assert await local_store.blob_exists(ref.storage_key)

    # Once DB row is gone -> GC deletes physical file cleanly!
    async with session_factory() as db:
        row = await db.get(MediaBlob, blob_id)
        assert row is not None
        await db.delete(row)
        await db.commit()
    await gc_physical_blobs(
        router,
        [target],
        get_session_factory=lambda: session_factory,
    )
    assert not await local_store.blob_exists(ref.storage_key)

    # P1-5: Real directory planted at app/src/lib/aetherAssets.json must be
    # cleanly replaced without crashing (PermissionError / IsADirectoryError).
    workspace = tmp_path / "ws"
    manifest_dir = workspace / "app" / "src" / "lib" / "aetherAssets.json"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "nested.txt").write_text("hostile", encoding="utf-8")

    write_workspace_manifest_sync(
        workspace,
        dict(EMPTY_DRAFT_MANIFEST),
        template_dir=DEFAULT_TEMPLATE_DIR,
    )
    manifest_file = workspace / "app" / "src" / "lib" / "aetherAssets.json"
    assert manifest_file.is_file()
    assert not manifest_file.is_dir()
    assert json.loads(manifest_file.read_text(encoding="utf-8"))["mode"] == "draft"

    # P1-5: Symlinked app/src/lib in _swap_in_publish_manifest_sync must NOT
    # read external target file before replacing the symlink directory.
    outside_dir = tmp_path / "outside_secret"
    outside_dir.mkdir()
    outside_secret = outside_dir / "aetherAssets.json"
    outside_secret.write_text('{"mode":"draft","secret":"leaked"}', encoding="utf-8")

    import shutil

    lib_path = workspace / "app" / "src" / "lib"
    shutil.rmtree(lib_path)
    lib_path.symlink_to(outside_dir)

    previous = _swap_in_publish_manifest_sync(
        workspace,
        {"version": 1, "mode": "published", "assets": {}},
        DEFAULT_TEMPLATE_DIR,
    )
    assert previous is None
    assert not lib_path.is_symlink()
    assert lib_path.is_dir()
    assert outside_secret.read_text(encoding="utf-8") == (
        '{"mode":"draft","secret":"leaked"}'
    )

    # P1-5: Real directory planted at .aether-previews/<id>.jpg is cleanly replaced.
    from atoms_backend.services.media_workspace import _sync_previews_dir_sync

    preview_dir_attack = workspace / AETHER_PREVIEWS_DIRNAME / "fake-id.jpg"
    preview_dir_attack.mkdir(parents=True)
    (preview_dir_attack / "trap").write_text("x", encoding="utf-8")
    _sync_previews_dir_sync(workspace, {"fake-id.jpg": b"\xff\xd8\xff\xd9"})
    assert preview_dir_attack.is_file()
    assert not preview_dir_attack.is_dir()
    assert preview_dir_attack.read_bytes() == b"\xff\xd8\xff\xd9"


@pytest.mark.anyio
async def test_persist_processed_result_cleans_orphan_blobs_on_concurrent_delete(
    _engine: AsyncEngine,
    tmp_path: Path,
) -> None:
    """P1-3: Blobs uploaded before concurrent delete are GC'd on early abort."""
    from atoms_backend.db.models.media_model import (
        MediaAssetKind,
        MediaAssetStatus,
        MediaVariantName,
    )
    from atoms_backend.services.media_processor import (
        ProcessedMediaResult,
        ProcessedVariant,
    )

    session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    hub = SessionHub()
    ws_service = WorkspaceService(
        data_dir=tmp_path,
        template_dir=DEFAULT_TEMPLATE_DIR,
    )
    local_store = LocalFSBlobStore(
        blobs_root=tmp_path / "media-blobs",
        published_root=tmp_path / "published-media",
    )
    router = BlobStoreRouter(local_store=local_store)
    media_service = MediaAssetService(
        hub=hub,
        workspace_service=ws_service,
        blob_router=router,
        get_session_factory=lambda: session_factory,
    )

    session_id = uuid.uuid4()
    asset_id = uuid.uuid4()
    now = utc_now()
    async with session_factory() as db:
        owner_id = current_test_account().id
        db.add(
            Session(
                id=session_id,
                owner_id=owner_id,
                title="Orphan Cleanup Race",
                status=SessionStatus.IDLE,
                created_at=now,
                updated_at=now,
            ),
        )
        db.add(
            MediaAsset(
                id=asset_id,
                owner_id=owner_id,
                kind=MediaAssetKind.IMAGE,
                status=MediaAssetStatus.PROCESSING,
                display_name="Race",
                original_filename="race.jpg",
                mime_type="image/jpeg",
                size_bytes=16,
                created_at=now,
                updated_at=now,
            ),
        )
        await db.flush()
        db.add(
            AssetBinding(
                id=uuid.uuid4(),
                asset_id=asset_id,
                session_id=session_id,
                scope=AssetBindingScope.SESSION_DRAFT,
                status=AssetBindingStatus.ACTIVE,
                created_at=now,
            ),
        )
        await db.commit()

    variant_path = tmp_path / "v.jpg"
    variant_bytes = _make_jpeg_bytes(32, 32)
    variant_path.write_bytes(variant_bytes)
    variant_sha = hashlib.sha256(variant_bytes).hexdigest()
    result = ProcessedMediaResult(
        mime_type="image/jpeg",
        source_size_bytes=len(variant_bytes),
        source_sha256=variant_sha,
        width=32,
        height=32,
        duration_ms=None,
        variants=(
            ProcessedVariant(
                variant_name=MediaVariantName.SOURCE,
                mime_type="image/jpeg",
                path=variant_path,
                size_bytes=len(variant_bytes),
                sha256=variant_sha,
                width=32,
                height=32,
            ),
        ),
    )

    # Intercept put_private_blob so right after physical upload, another tx
    # marks the session DELETING (simulating concurrent delete before lock).
    orig_put = local_store.put_private_blob
    uploaded_key: list[str] = []

    async def _put_then_mark_deleting(**kwargs: Any) -> Any:
        ref = await orig_put(**kwargs)
        uploaded_key.append(ref.storage_key)
        async with session_factory() as other_db:
            row = await other_db.get(Session, session_id)
            assert row is not None
            row.status = SessionStatus.DELETING
            await other_db.commit()
        return ref

    local_store.put_private_blob = _put_then_mark_deleting  # type: ignore[method-assign]
    try:
        async with session_factory() as db:
            outcome = await media_service._persist_processed_result(  # noqa: SLF001
                db,
                session_id=session_id,
                asset_id=asset_id,
                result=result,
            )
        assert outcome is None
        assert len(uploaded_key) == 1
        # Newly uploaded unreferenced blob MUST be cleaned up, not orphaned!
        assert not await local_store.blob_exists(uploaded_key[0])
    finally:
        await media_service.shutdown()
        await hub.shutdown()


@pytest.mark.anyio
async def test_worker_publish_preserves_assets_manifest_roundtrip_and_restore(  # noqa: PLR0915
    isolated_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #188: _validate_metadata & worker HTTP preserve assets_manifest."""
    import httpx
    from httpx import ASGITransport

    from atoms_backend.worker.application import get_app as get_worker_app
    from atoms_backend.worker.publish import (
        PublishMetadata as WorkerPublishMetadata,
    )
    from atoms_backend.worker.publish import (
        PublishSupervisor,
        WorkerPublishError,
        _validate_metadata,
    )

    ws_service = WorkspaceService(
        data_dir=isolated_data_dir,
        template_dir=DEFAULT_TEMPLATE_DIR,
    )
    session_id = uuid.uuid4()
    ws_path = ws_service.create_session_workspace(session_id)
    lib_dir = ws_path / "app" / "src" / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    manifest_file = lib_dir / "aetherAssets.json"
    asset_id = str(uuid.uuid4())
    draft_manifest = {
        "version": 1,
        "mode": "draft",
        "assets": {
            asset_id: {
                "id": asset_id,
                "kind": "image",
                "display_name": "Hero",
                "variants": {
                    "web": {
                        "url": (
                            f"/api/sessions/{session_id}/assets/{asset_id}"
                            "/content?variant=web"
                        ),
                        "mime_type": "image/webp",
                    },
                },
            },
        },
    }
    manifest_file.write_text(json.dumps(draft_manifest, indent=2), encoding="utf-8")

    pub_cdn_url = (
        "https://assets.aether.treezh.com/m/PubTokenExample1234567890/web.webp"
    )
    published_manifest: dict[str, Any] = {
        "version": 1,
        "mode": "published",
        "assets": {
            asset_id: {
                "id": asset_id,
                "kind": "image",
                "display_name": "Hero",
                "variants": {
                    "web": {
                        "url": pub_cdn_url,
                        "mime_type": "image/webp",
                    },
                },
            },
        },
    }

    published_url = f"https://aether.treezh.com/p/{session_id}/"

    # 1. Direct _validate_metadata preserves assets_manifest and rejects invalid shapes.
    validated = _validate_metadata(
        WorkerPublishMetadata(
            session_id=str(session_id),
            published_url=published_url,
            published_at="2026-12-31T08:00:00Z",
            version="20261231T080000Z",
            assets_manifest=published_manifest,
        ),
    )
    assert validated.assets_manifest == published_manifest
    assert validated.assets_manifest is not published_manifest

    with pytest.raises(WorkerPublishError) as bad_mode_exc:
        _validate_metadata(
            WorkerPublishMetadata(
                session_id=str(session_id),
                published_url=published_url,
                published_at="2026-12-31T08:00:00Z",
                version="20261231T080000Z",
                assets_manifest={"version": 1, "mode": "bogus", "assets": {}},
            ),
        )
    assert bad_mode_exc.value.status_code == 400

    with pytest.raises(WorkerPublishError) as bad_assets_exc:
        _validate_metadata(
            WorkerPublishMetadata(
                session_id=str(session_id),
                published_url=published_url,
                published_at="2026-12-31T08:00:00Z",
                version="20261231T080000Z",
                assets_manifest={"version": 1, "mode": "published", "assets": []},
            ),
        )
    assert bad_assets_exc.value.status_code == 400

    # 2. Full HTTP/JSON round-trip: WorkerPublishClient -> Worker FastAPI ->
    # PublishSupervisor._validate_metadata() -> _swap_in_publish_manifest_sync() ->
    # build reads published CDN URLs into dist/index.html -> restores draft manifest.
    build_script = (
        'set -eu\ncd -- "$1"\n'
        "mkdir -p dist\n"
        "cat src/lib/aetherAssets.json > dist/index.html\n"
    )
    internal_tok = "issue-188-worker-test-secret"
    monkeypatch.setattr(settings, "internal_token", internal_tok)
    worker_app = get_worker_app()
    worker_app.state.workspace_service = ws_service
    worker_app.state.publish_supervisor = PublishSupervisor(
        ws_service,
        build_script=build_script,
    )
    async with httpx.AsyncClient(
        transport=ASGITransport(worker_app),
        base_url="http://worker.test",
    ) as worker_http:
        client = WorkerPublishClient(
            base_url="http://worker.test",
            token=internal_tok,
            http_client=worker_http,
        )
        outcome = await client.build(
            PublishMetadata(
                session_id=str(session_id),
                published_url=published_url,
                published_at="2026-12-31T08:00:00Z",
                version="20261231T080000Z",
                assets_manifest=published_manifest,
            ),
        )
        assert outcome.succeeded, outcome.message

        staged_html = (ws_service.staging_path(session_id) / "index.html").read_text(
            encoding="utf-8",
        )
        assert pub_cdn_url in staged_html
        assert '"mode": "published"' in staged_html
        assert f"/api/sessions/{session_id}/assets/" not in staged_html

        # Workspace draft manifest MUST be restored after build succeeds.
        restored = json.loads(manifest_file.read_text(encoding="utf-8"))
        assert restored == draft_manifest

        # 3. On build failure after swap, draft manifest MUST STILL be restored.
        seen_during_failed_build = isolated_data_dir / "seen-during-fail.json"
        fail_script = (
            'set -eu\ncd -- "$1"\n'
            f'cp src/lib/aetherAssets.json "{seen_during_failed_build}"\n'
            "exit 1\n"
        )
        worker_app.state.publish_supervisor = PublishSupervisor(
            ws_service,
            build_script=fail_script,
        )
        fail_outcome = await client.build(
            PublishMetadata(
                session_id=str(session_id),
                published_url=published_url,
                published_at="2026-12-31T08:01:00Z",
                version="20261231T080100Z",
                assets_manifest=published_manifest,
            ),
        )
        assert not fail_outcome.succeeded
        assert pub_cdn_url in seen_during_failed_build.read_text(encoding="utf-8")
        restored_after_fail = json.loads(manifest_file.read_text(encoding="utf-8"))
        assert restored_after_fail == draft_manifest


@pytest.mark.anyio
async def test_option_1a_shared_blob_full_lifecycle_publish_delete_and_gc(  # noqa: PLR0915
    _engine: AsyncEngine,
    isolated_data_dir: Path,
) -> None:
    """Option 1A lifecycle: shared blob (ref_count==2) -> publish -> delete -> GC."""
    from atoms_backend.db.models.media_model import MediaVariantName

    session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    ws_service = WorkspaceService(
        data_dir=isolated_data_dir,
        template_dir=DEFAULT_TEMPLATE_DIR,
    )
    hub = SessionHub()
    local_store = LocalFSBlobStore(
        blobs_root=isolated_data_dir / "media-blobs",
        published_root=isolated_data_dir / "published-media",
    )
    blob_router = BlobStoreRouter(local_store=local_store)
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
    ws_service.create_session_workspace(session_id)
    now = utc_now()
    async with session_factory() as db:
        db.add(
            Session(
                id=session_id,
                owner_id=current_test_account().id,
                title="Option 1A GC Lifecycle",
                status=SessionStatus.IDLE,
                created_at=now,
                updated_at=now,
            ),
        )
        await db.commit()

    def _make_textured_jpeg(
        width: int, height: int, color: tuple[int, int, int]
    ) -> bytes:
        im = Image.new("RGB", (width, height), color)
        im.paste(Image.new("RGB", (width // 2, height // 2), (240, 210, 60)), (0, 0))
        out = io.BytesIO()
        im.save(out, format="JPEG", quality=92)
        return out.getvalue()

    async def _upload_bytes(data: bytes, filename: str) -> str:
        from redis.asyncio import ConnectionPool

        from atoms_backend.db.models.media_model import MediaUpload

        sha = hashlib.sha256(data).hexdigest()
        pool = ConnectionPool.from_url(str(settings.redis_url))
        try:
            async with session_factory() as db:
                init = await media_service.init_upload(
                    db,
                    str(session_id),
                    json.dumps(
                        {
                            "filename": filename,
                            "size_bytes": len(data),
                            "declared_mime": "image/jpeg",
                            "sha256": sha,
                        },
                    ).encode("utf-8"),
                    content_type="application/json",
                    client_ip="127.0.0.1",
                    redis_pool=pool,
                )
                upload_id = init["upload_id"]
                upload_dir = settings.media_uploads_path / str(session_id) / upload_id
                upload_dir.mkdir(parents=True, exist_ok=True)
                (upload_dir / "part-1.bin").write_bytes(data)
                upload = await db.get(MediaUpload, uuid.UUID(upload_id))
                assert upload is not None
                upload.parts_json = {"1": {"size_bytes": len(data), "sha256": sha}}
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
                assert status_code == 201
                return str(body["id"])
        finally:
            await pool.disconnect()

    try:
        # 1. Upload 640x480 static JPEG -> source & web share blob_id (ref_count==2).
        asset1_id = await _upload_bytes(
            _make_textured_jpeg(640, 480, (40, 110, 180)),
            "hero1.jpg",
        )
        async with session_factory() as db:
            v1_rows = (
                await db.scalars(
                    select(MediaVariant).where(
                        MediaVariant.asset_id == uuid.UUID(asset1_id),
                    ),
                )
            ).all()
            v1_map = {v.variant_name: v for v in v1_rows}
            assert (
                v1_map[MediaVariantName.SOURCE].blob_id
                == v1_map[MediaVariantName.WEB].blob_id
            )
            shared_blob_1 = await db.get(
                MediaBlob,
                v1_map[MediaVariantName.SOURCE].blob_id,
            )
            assert shared_blob_1 is not None
            assert shared_blob_1.ref_count == 2
            shared_key_1 = shared_blob_1.storage_key
        assert await local_store.blob_exists(shared_key_1)

        # 2. Publish v1 -> both /m/<token>/web.webp and /m/<token>/source.webp exist.
        await publish_coordinator.request_publish(str(session_id))
        while publish_coordinator._active_job is not None:  # noqa: SLF001
            await asyncio.sleep(0.02)
        async with session_factory() as db:
            pub1 = await db.scalar(
                select(AssetBinding).where(
                    AssetBinding.session_id == session_id,
                    AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                    AssetBinding.status == AssetBindingStatus.ACTIVE,
                ),
            )
            assert pub1 is not None and pub1.public_token is not None
            token_v1 = pub1.public_token
        pub_web_1 = isolated_data_dir / "published-media" / "m" / token_v1 / "web.webp"
        pub_src_1 = (
            isolated_data_dir / "published-media" / "m" / token_v1 / "source.webp"
        )
        assert pub_web_1.is_file()
        assert pub_src_1.is_file()
        assert pub_web_1.read_bytes() == pub_src_1.read_bytes()

        # 3. Soft-delete draft -> still_used_by_published=True; ref_count stays 2.
        async with session_factory() as db:
            del_res = await media_service.delete_asset(db, str(session_id), asset1_id)
        assert del_res["still_used_by_published"] is True
        async with session_factory() as db:
            still_blob_1 = await db.get(MediaBlob, shared_blob_1.id)
            assert still_blob_1 is not None
            assert still_blob_1.ref_count == 2
        assert await local_store.blob_exists(shared_key_1)

        # 4. Republish with 0 assets -> revokes v1, ref_count 2->0, deletes blob!
        await publish_coordinator.request_publish(str(session_id))
        while publish_coordinator._active_job is not None:  # noqa: SLF001
            await asyncio.sleep(0.02)
        assert not (isolated_data_dir / "published-media" / "m" / token_v1).exists()
        assert not await local_store.blob_exists(shared_key_1)
        async with session_factory() as db:
            assert (await db.scalars(select(MediaBlob))).all() == []

        # 5. Upload 2nd JPEG (ref_count==2), publish, then 3-step delete -> GC!
        asset2_id = await _upload_bytes(
            _make_textured_jpeg(800, 600, (170, 50, 90)),
            "hero2.jpg",
        )
        async with session_factory() as db:
            v2_rows = (
                await db.scalars(
                    select(MediaVariant).where(
                        MediaVariant.asset_id == uuid.UUID(asset2_id),
                    ),
                )
            ).all()
            v2_map = {v.variant_name: v for v in v2_rows}
            assert (
                v2_map[MediaVariantName.SOURCE].blob_id
                == v2_map[MediaVariantName.WEB].blob_id
            )
            shared_blob_2 = await db.get(
                MediaBlob,
                v2_map[MediaVariantName.SOURCE].blob_id,
            )
            assert shared_blob_2 is not None
            assert shared_blob_2.ref_count == 2
            shared_key_2 = shared_blob_2.storage_key

        await publish_coordinator.request_publish(str(session_id))
        while publish_coordinator._active_job is not None:  # noqa: SLF001
            await asyncio.sleep(0.02)

        await deletion_coordinator.request_delete(str(session_id))
        while deletion_coordinator._has_live_task(str(session_id)):  # noqa: SLF001
            await asyncio.sleep(0.02)
        await deletion_coordinator.delete_session(str(session_id))

        assert not await local_store.blob_exists(shared_key_2)
        async with session_factory() as db:
            assert (await db.scalars(select(MediaAsset))).all() == []
            assert (await db.scalars(select(MediaVariant))).all() == []
            assert (await db.scalars(select(MediaBlob))).all() == []
            assert (await db.scalars(select(AssetBinding))).all() == []
    finally:
        await publish_coordinator.shutdown()
        await deletion_coordinator.shutdown()
        await media_service.shutdown()
        await turn_coordinator.shutdown()
        await hub.shutdown()
