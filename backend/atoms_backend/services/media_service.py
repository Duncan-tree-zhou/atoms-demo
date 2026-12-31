"""Core media assets service: uploads, processing, content, publish, and deletion."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import secrets
import shutil
import stat
import tempfile
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import Request
from redis.asyncio import ConnectionPool
from sqlalchemy import delete as sa_delete
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from atoms_backend.db.models.media_model import (
    AssetBinding,
    AssetBindingScope,
    AssetBindingStatus,
    MediaAsset,
    MediaAssetKind,
    MediaAssetStatus,
    MediaBlob,
    MediaUpload,
    MediaUploadStatus,
    MediaVariant,
    MediaVariantName,
)
from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.media_backfill import public_variant_filename
from atoms_backend.services.media_gc import (
    BlobGcTarget,
    acquire_blob_sha256_advisory_lock,
    acquire_session_media_advisory_lock,
    gc_physical_blobs,
    release_unreferenced_assets,
    upsert_media_blob,
)
from atoms_backend.services.media_processor import (
    MediaProcessingError,
    ProcessedMediaResult,
    ProcessedVariant,
    probe_mp4_video,
    process_image_file,
    process_video_file,
    validate_image_file_sync,
)
from atoms_backend.services.media_rate_limit import MediaRateLimiter
from atoms_backend.services.media_storage import (
    BlobNotFoundError,
    BlobStoreError,
    BlobStoreRouter,
    BlobStoreUnavailableError,
    StoredBlobRef,
    sanitize_disposition_filename,
)
from atoms_backend.services.media_validation import (
    DEFAULT_PART_SIZE_BYTES,
    MAX_PART_BYTES,
    SESSION_MAX_ASSETS,
    SESSION_QUOTA_BYTES,
    UPLOAD_TTL_SECONDS,
    VARIANT_DISPLAY_ORDER,
    RangeNotSatisfiableError,
    compute_max_parts,
    default_variant_for_kind,
    is_variant_applicable,
    max_file_size_for_kind,
    parse_http_range,
    parse_strict_json_object,
    sanitize_original_filename,
    validate_alt_text,
    validate_declared_mime,
    validate_display_name,
    validate_positive_size_bytes,
    validate_sha256_optional,
    validate_tags,
)
from atoms_backend.services.media_workspace import (
    EMPTY_PUBLISHED_MANIFEST,
    ReadyAssetBundle,
    build_published_manifest,
    build_task_context_assets,
    sync_workspace_media,
)
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    WorkspaceService,
    parse_session_id,
)
from atoms_backend.settings import settings
from atoms_backend.time_utils import format_iso_utc, next_after, utc_now

logger = logging.getLogger(__name__)

_DELETING_STATUSES = frozenset(
    {
        SessionStatus.DELETING,
        SessionStatus.DELETE_READY,
        SessionStatus.DELETE_FAILED,
    },
)
_QUIET_SYNC_STATUSES = frozenset(
    {
        SessionStatus.IDLE,
        SessionStatus.FAILED,
        SessionStatus.AWAITING_PLAN,
    },
)
_UPLOAD_DIR_MODE = 0o700
_UPLOAD_FILE_MODE = 0o600
_INSUFFICIENT_STORAGE_MSG = (
    "Server media storage is temporarily full. Please try again later."
)


@dataclass(frozen=True, slots=True)
class PresignedContentRedirect:
    """Short-lived private OSS presigned GET redirect for ``GET .../content``."""

    location: str


@dataclass(frozen=True, slots=True)
class StreamedContent:
    """Direct streaming delivery descriptor for ``GET .../content``."""

    status_code: int
    mime_type: str
    total_size: int
    start: int
    end: int
    disposition_filename: str
    stream: AsyncIterator[bytes]


@dataclass(frozen=True, slots=True)
class PublishMediaStage:
    """Staged published-snapshot manifest and tokens prepared before build."""

    publish_version: str
    manifest: dict[str, Any]
    public_tokens: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PublishMediaActivationCleanup:
    """Post-commit physical revocation and blob GC work from publish activation."""

    revoked_tokens: tuple[str, ...] = ()
    gc_targets: tuple[BlobGcTarget, ...] = ()

    @property
    def has_work(self) -> bool:
        """Return True if there are revoked public tokens or blobs to clean up."""
        return bool(self.revoked_tokens or self.gc_targets)


def serialize_media_variant(
    session_id: str,
    asset_id: str,
    variant: MediaVariant,
) -> dict[str, Any]:
    """Serialize one MediaAssetVariant matching docs/API_CONTRACT.md."""
    return {
        "name": variant.variant_name.value,
        "mime_type": variant.mime_type,
        "size_bytes": int(variant.size_bytes),
        "width": variant.width,
        "height": variant.height,
        "duration_ms": variant.duration_ms,
        "content_url": (
            f"/api/sessions/{session_id}/assets/{asset_id}"
            f"/content?variant={variant.variant_name.value}"
        ),
    }


def serialize_media_asset(
    session_id: str,
    asset: MediaAsset,
    variants: Sequence[MediaVariant] = (),
) -> dict[str, Any]:
    """Serialize one MediaAsset matching docs/API_CONTRACT.md."""
    asset_id = str(asset.id)
    ordered_variants: list[dict[str, Any]] = []
    if asset.status == MediaAssetStatus.READY:
        by_name = {v.variant_name: v for v in variants}
        for name in VARIANT_DISPLAY_ORDER:
            variant = by_name.get(name)
            if variant is not None:
                ordered_variants.append(
                    serialize_media_variant(session_id, asset_id, variant),
                )
    tags = list(asset.tags) if isinstance(asset.tags, list) else []
    return {
        "id": asset_id,
        "session_id": session_id,
        "kind": asset.kind.value,
        "status": asset.status.value,
        "display_name": asset.display_name,
        "original_filename": asset.original_filename,
        "mime_type": asset.mime_type,
        "size_bytes": int(asset.size_bytes),
        "sha256": asset.sha256,
        "width": asset.width,
        "height": asset.height,
        "duration_ms": asset.duration_ms,
        "alt_text": asset.alt_text,
        "tags": tags,
        "error_code": asset.error_code,
        "error_message": asset.error_message,
        "variants": ordered_variants,
        "created_at": format_iso_utc(asset.created_at),
        "updated_at": format_iso_utc(asset.updated_at),
    }


def _parse_uuid_or_404(raw: str, code: ErrorCode, message: str) -> uuid.UUID:
    try:
        return parse_session_id(raw)
    except InvalidSessionIdError as exc:
        raise ApiError(404, code, message) from exc


def _require_not_deleting(session: Session) -> None:
    if session.status in _DELETING_STATUSES:
        raise ApiError(
            409,
            ErrorCode.SESSION_DELETING,
            "This session is being deleted.",
        )


def _ensure_uploads_dir(path: Path) -> None:
    if path.exists() or path.is_symlink():
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise OSError("Upload directory path is not a real directory.")
        return
    path.mkdir(mode=_UPLOAD_DIR_MODE, parents=True, exist_ok=True)


def _remove_path_safe(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
        shutil.rmtree(path, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)


def remove_session_uploads_dir_sync(session_id: uuid.UUID) -> None:
    """Remove ``data/media-uploads/<session_id>/`` safely without following links."""
    root = settings.media_uploads_path
    try:
        root_info = root.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        return
    _remove_path_safe(root / str(session_id))


def _upload_dir_for(session_id: uuid.UUID, upload_id: uuid.UUID) -> Path:
    return settings.media_uploads_path / str(session_id) / str(upload_id)


def _assemble_parts_sync(
    upload_dir: Path,
    part_count: int,
    dest_path: Path,
) -> tuple[int, str]:
    """Concatenate ``part-1.bin..part-N.bin`` into ``dest_path`` computing SHA-256."""
    hasher = hashlib.sha256()
    total = 0
    fd = os.open(
        dest_path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        _UPLOAD_FILE_MODE,
    )
    try:
        for part_no in range(1, part_count + 1):
            part_path = upload_dir / f"part-{part_no}.bin"
            src_fd = os.open(
                part_path,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            )
            try:
                info = os.fstat(src_fd)
                if not stat.S_ISREG(info.st_mode):
                    raise OSError("Part file is not regular.")
                while True:
                    chunk = os.read(src_fd, 65_536)
                    if not chunk:
                        break
                    hasher.update(chunk)
                    view = memoryview(chunk)
                    written = 0
                    while written < len(view):
                        written += os.write(fd, view[written:])
                    total += len(chunk)
            finally:
                os.close(src_fd)
    finally:
        os.close(fd)
    return total, hasher.hexdigest()


def _quick_sync_validate_media(
    assembled_path: Path,
    *,
    kind: MediaAssetKind,
    declared_mime: str,
) -> None:
    """Perform fast synchronous validation (steps 8-9 of POST .../complete)."""
    if kind == MediaAssetKind.IMAGE:
        validate_image_file_sync(assembled_path, declared_mime=declared_mime)
    else:
        from atoms_backend.services.media_processor import (  # noqa: PLC0415
            validate_magic_bytes_match,
        )

        validate_magic_bytes_match(assembled_path, declared_mime)
        probe_mp4_video(assembled_path)


class MediaAssetService:
    """Orchestrate media uploads, processing, delivery, publish, and deletion."""

    def __init__(
        self,
        *,
        hub: SessionHub,
        workspace_service: WorkspaceService,
        blob_router: BlobStoreRouter,
        get_session_factory: Callable[[], async_sessionmaker[AsyncSession]],
        rate_limiter: MediaRateLimiter | None = None,
        sync_complete_wait_seconds: float = 5.0,
    ) -> None:
        self._hub = hub
        self._workspace = workspace_service
        self._blobs = blob_router
        self._get_session_factory = get_session_factory
        self._rate_limiter = (
            rate_limiter if rate_limiter is not None else MediaRateLimiter()
        )
        self._sync_complete_wait_seconds = sync_complete_wait_seconds
        self._semaphore = asyncio.Semaphore(settings.media_max_concurrent_jobs)
        self._asset_tasks: dict[str, asyncio.Task[dict[str, Any] | None]] = {}
        self._session_assets: dict[str, set[str]] = {}
        self._cancelled_assets: set[str] = set()
        self._suppressed_sessions: set[str] = set()
        self._bg_tasks: set[asyncio.Task[None]] = set()

    @property
    def blob_router(self) -> BlobStoreRouter:
        """Return the active BlobStoreRouter."""
        return self._blobs

    @property
    def rate_limiter(self) -> MediaRateLimiter:
        """Return the media rate limiter."""
        return self._rate_limiter

    @contextlib.asynccontextmanager
    async def _db(self) -> AsyncIterator[AsyncSession]:
        factory = self._get_session_factory()
        async with factory() as db:
            try:
                yield db
            except BaseException:
                await db.rollback()
                raise

    async def _safe_broadcast(self, session_id: str, frame: dict[str, Any]) -> None:
        try:
            await self._hub.broadcast(session_id, frame)
        except Exception:
            logger.warning("Failed to broadcast media frame for session %s", session_id)

    async def _load_session_or_404(
        self,
        db: AsyncSession,
        session_id_raw: str,
        *,
        owner_id: uuid.UUID | None = None,
    ) -> Session:
        parsed = _parse_uuid_or_404(
            session_id_raw,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
        )
        session = await db.get(Session, parsed)
        if session is None or (owner_id is not None and session.owner_id != owner_id):
            raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
        return session

    async def prune_expired_uploads(
        self,
        db: AsyncSession,
        session_id: uuid.UUID,
    ) -> int:
        """Mark expired open uploads as expired and free their reserved quota."""
        now = utc_now()
        expired = (
            await db.scalars(
                select(MediaUpload).where(
                    MediaUpload.session_id == session_id,
                    MediaUpload.status == MediaUploadStatus.OPEN,
                    MediaUpload.expires_at <= now,
                ),
            )
        ).all()
        if not expired:
            return 0
        for upload in expired:
            upload.status = MediaUploadStatus.EXPIRED
            upload.updated_at = now
            binding = await db.scalar(
                select(AssetBinding).where(
                    AssetBinding.session_id == session_id,
                    AssetBinding.asset_id == upload.asset_id,
                    AssetBinding.scope == AssetBindingScope.SESSION_DRAFT,
                    AssetBinding.status == AssetBindingStatus.ACTIVE,
                ),
            )
            if binding is not None:
                binding.status = AssetBindingStatus.DELETED
                binding.deleted_at = now
            asset = await db.get(MediaAsset, upload.asset_id)
            if asset is not None and asset.status == MediaAssetStatus.UPLOADING:
                asset.status = MediaAssetStatus.DELETED
                asset.size_bytes = 0
                asset.updated_at = now
            upload_dir = _upload_dir_for(session_id, upload.upload_id)
            await asyncio.to_thread(_remove_path_safe, upload_dir)
        await db.flush()
        return len(expired)

    async def compute_quota(
        self,
        db: AsyncSession,
        session_id: uuid.UUID,
    ) -> dict[str, int]:
        """Compute current per-session ``MediaQuota`` across all active draft assets."""
        rows = (
            await db.scalars(
                select(MediaAsset)
                .join(
                    AssetBinding,
                    AssetBinding.asset_id == MediaAsset.id,
                )
                .where(
                    AssetBinding.session_id == session_id,
                    AssetBinding.scope == AssetBindingScope.SESSION_DRAFT,
                    AssetBinding.status == AssetBindingStatus.ACTIVE,
                ),
            )
        ).all()
        used_bytes = 0
        asset_count = 0
        for asset in rows:
            if asset.status in {
                MediaAssetStatus.UPLOADING,
                MediaAssetStatus.PROCESSING,
                MediaAssetStatus.READY,
                MediaAssetStatus.FAILED,
            }:
                asset_count += 1
                if asset.status != MediaAssetStatus.FAILED:
                    used_bytes += max(0, int(asset.size_bytes))
        return {
            "used_bytes": used_bytes,
            "limit_bytes": SESSION_QUOTA_BYTES,
            "asset_count": asset_count,
            "max_assets": SESSION_MAX_ASSETS,
        }

    async def _load_variants_map(
        self,
        db: AsyncSession,
        asset_ids: Sequence[uuid.UUID],
    ) -> dict[uuid.UUID, list[MediaVariant]]:
        if not asset_ids:
            return {}
        variants = (
            await db.scalars(
                select(MediaVariant).where(MediaVariant.asset_id.in_(asset_ids)),
            )
        ).all()
        grouped: dict[uuid.UUID, list[MediaVariant]] = {}
        for variant in variants:
            grouped.setdefault(variant.asset_id, []).append(variant)
        return grouped

    async def list_assets(
        self,
        db: AsyncSession,
        session_id_raw: str,
        *,
        owner_id: uuid.UUID | None = None,
        kind: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        """Handle ``GET /api/sessions/{id}/assets``."""
        session = await self._load_session_or_404(
            db,
            session_id_raw,
            owner_id=owner_id,
        )
        kind_filter: MediaAssetKind | None = None
        status_filter: MediaAssetStatus | None = None
        if kind is not None:
            try:
                kind_filter = MediaAssetKind(kind)
            except ValueError as exc:
                raise ApiError(
                    400,
                    ErrorCode.INVALID_REQUEST,
                    "kind must be 'image' or 'video'.",
                ) from exc
        if status is not None:
            if status not in {"uploading", "processing", "ready", "failed"}:
                raise ApiError(
                    400,
                    ErrorCode.INVALID_REQUEST,
                    "status must be uploading, processing, ready, or failed.",
                )
            status_filter = MediaAssetStatus(status)

        pruned = await self.prune_expired_uploads(db, session.id)
        if pruned:
            await db.commit()

        quota = await self.compute_quota(db, session.id)
        stmt = (
            select(MediaAsset)
            .join(AssetBinding, AssetBinding.asset_id == MediaAsset.id)
            .where(
                AssetBinding.session_id == session.id,
                AssetBinding.scope == AssetBindingScope.SESSION_DRAFT,
                AssetBinding.status == AssetBindingStatus.ACTIVE,
                MediaAsset.status.in_(
                    (
                        MediaAssetStatus.UPLOADING,
                        MediaAssetStatus.PROCESSING,
                        MediaAssetStatus.READY,
                        MediaAssetStatus.FAILED,
                    ),
                ),
            )
            .order_by(MediaAsset.created_at.desc(), MediaAsset.id.desc())
        )
        if kind_filter is not None:
            stmt = stmt.where(MediaAsset.kind == kind_filter)
        if status_filter is not None:
            stmt = stmt.where(MediaAsset.status == status_filter)
        assets = (await db.scalars(stmt)).all()
        variants_map = await self._load_variants_map(db, [a.id for a in assets])
        sid = str(session.id)
        return {
            "assets": [
                serialize_media_asset(sid, a, variants_map.get(a.id, ()))
                for a in assets
            ],
            "quota": quota,
        }

    async def init_upload(
        self,
        db: AsyncSession,
        session_id_raw: str,
        raw_body: bytes,
        *,
        owner_id: uuid.UUID | None = None,
        content_type: str | None,
        client_ip: str,
        redis_pool: ConnectionPool | None,
    ) -> dict[str, Any]:
        """Handle ``POST /api/sessions/{id}/assets/uploads``."""
        session = await self._load_session_or_404(
            db,
            session_id_raw,
            owner_id=owner_id,
        )
        sid = str(session.id)
        await self._rate_limiter.enforce(
            redis_pool,
            action="init",
            session_id=sid,
            client_ip=client_ip,
            user_id=str(owner_id) if owner_id is not None else str(session.owner_id),
        )
        _require_not_deleting(session)

        payload = parse_strict_json_object(raw_body, content_type=content_type)
        original_filename = sanitize_original_filename(payload.get("filename"))
        size_bytes = validate_positive_size_bytes(payload.get("size_bytes"))
        if "declared_mime" not in payload:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "declared_mime is required.",
            )
        # Validate display_name, alt_text, sha256 syntax BEFORE mime allowlist.
        raw_display = payload.get("display_name")
        display_name = validate_display_name(raw_display, allow_null_or_empty=True)
        alt_text = validate_alt_text(payload.get("alt_text"))
        expected_sha256 = validate_sha256_optional(payload.get("sha256"))
        declared_mime, kind = validate_declared_mime(payload.get("declared_mime"))

        if size_bytes > max_file_size_for_kind(kind):
            raise ApiError(
                413,
                ErrorCode.PAYLOAD_TOO_LARGE,
                "File size exceeds the maximum limit for this media type.",
            )

        free_status = await self._blobs.primary_store().check_free_space()
        if not free_status.ok:
            raise ApiError(
                507,
                ErrorCode.INSUFFICIENT_STORAGE,
                _INSUFFICIENT_STORAGE_MSG,
            )

        session_uuid = session.id
        await db.rollback()
        await acquire_session_media_advisory_lock(db, session_uuid)
        fresh_session = await db.get(Session, session_uuid)
        if fresh_session is None or (
            owner_id is not None and fresh_session.owner_id != owner_id
        ):
            raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
        _require_not_deleting(fresh_session)
        if sid in self._suppressed_sessions:
            raise ApiError(
                409,
                ErrorCode.SESSION_DELETING,
                "This session is being deleted and media cannot be modified.",
            )
        await self.prune_expired_uploads(db, session_uuid)
        quota = await self.compute_quota(db, session_uuid)
        if (
            quota["asset_count"] + 1 > SESSION_MAX_ASSETS
            or quota["used_bytes"] + size_bytes > SESSION_QUOTA_BYTES
        ):
            raise ApiError(
                409,
                ErrorCode.ASSET_QUOTA_EXCEEDED,
                "Session media quota exceeded (300 MiB or 100 assets).",
            )

        now = utc_now()
        expires_at = now + timedelta(seconds=UPLOAD_TTL_SECONDS)
        part_size = DEFAULT_PART_SIZE_BYTES
        max_parts = compute_max_parts(size_bytes, part_size)
        from atoms_backend.services.media_validation import derive_display_name  # noqa: PLC0415

        final_display_name = display_name or derive_display_name(original_filename)
        asset = MediaAsset(
            id=uuid.uuid4(),
            owner_id=fresh_session.owner_id,
            kind=kind,
            status=MediaAssetStatus.UPLOADING,
            display_name=final_display_name,
            original_filename=original_filename,
            mime_type=declared_mime,
            size_bytes=size_bytes,
            sha256=None,
            width=None,
            height=None,
            duration_ms=None,
            alt_text=alt_text,
            tags=[],
            error_code=None,
            error_message=None,
            created_at=now,
            updated_at=now,
        )
        binding = AssetBinding(
            id=uuid.uuid4(),
            asset_id=asset.id,
            session_id=session_uuid,
            scope=AssetBindingScope.SESSION_DRAFT,
            publish_version=None,
            public_token=None,
            status=AssetBindingStatus.ACTIVE,
            created_at=now,
            deleted_at=None,
        )
        upload = MediaUpload(
            upload_id=uuid.uuid4(),
            session_id=session_uuid,
            asset_id=asset.id,
            declared_size_bytes=size_bytes,
            declared_mime=declared_mime,
            expected_sha256=expected_sha256,
            part_size_bytes=part_size,
            max_parts=max_parts,
            parts_json={},
            status=MediaUploadStatus.OPEN,
            expires_at=expires_at,
            created_at=now,
            updated_at=now,
        )
        db.add(asset)
        await db.flush()
        db.add(binding)
        db.add(upload)
        await db.commit()

        await self._safe_broadcast(
            sid,
            {
                "type": "asset_updated",
                "session_id": sid,
                "asset": serialize_media_asset(sid, asset),
            },
        )
        return {
            "upload_id": str(upload.upload_id),
            "asset_id": str(asset.id),
            "part_size_bytes": part_size,
            "max_parts": max_parts,
            "expires_at": format_iso_utc(expires_at),
        }

    async def _load_open_upload(
        self,
        db: AsyncSession,
        session_id: uuid.UUID,
        upload_id_raw: str,
    ) -> MediaUpload:
        parsed = _parse_uuid_or_404(
            upload_id_raw,
            ErrorCode.UPLOAD_NOT_FOUND,
            "Upload not found.",
        )
        upload = await db.get(MediaUpload, parsed)
        if (
            upload is None
            or upload.session_id != session_id
            or upload.status != MediaUploadStatus.OPEN
        ):
            raise ApiError(404, ErrorCode.UPLOAD_NOT_FOUND, "Upload not found.")
        if upload.expires_at <= utc_now():
            await self.prune_expired_uploads(db, session_id)
            await db.commit()
            raise ApiError(404, ErrorCode.UPLOAD_NOT_FOUND, "Upload has expired.")
        return upload

    async def upload_part(  # noqa: C901, PLR0912, PLR0915
        self,
        db: AsyncSession,
        session_id_raw: str,
        upload_id_raw: str,
        part_no_raw: str,
        request: Request,
        *,
        owner_id: uuid.UUID | None = None,
        client_ip: str,
        redis_pool: ConnectionPool | None,
    ) -> dict[str, Any]:
        """Handle ``PUT .../assets/uploads/{upload_id}/parts/{part_no}``."""
        session = await self._load_session_or_404(
            db,
            session_id_raw,
            owner_id=owner_id,
        )
        sid = str(session.id)
        await self._rate_limiter.enforce(
            redis_pool,
            action="part",
            session_id=sid,
            client_ip=client_ip,
            user_id=str(owner_id) if owner_id is not None else str(session.owner_id),
        )
        _require_not_deleting(session)
        upload = await self._load_open_upload(db, session.id, upload_id_raw)

        # Step 6: part_no, Content-Type, Content-Length syntax, X-Part-Sha256 format.
        part_no = _parse_part_no(part_no_raw, upload.max_parts)
        raw_ct = (
            (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
        )
        if raw_ct != "application/octet-stream":
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Content-Type must be application/octet-stream.",
            )
        content_length = _parse_optional_content_length(
            request.headers.get("content-length"),
        )
        raw_part_sha = request.headers.get("x-part-sha256")
        expected_part_sha = (
            validate_sha256_optional(raw_part_sha, field_name="X-Part-Sha256")
            if raw_part_sha is not None
            else None
        )

        # Step 7: Header size checks before disk I/O or streaming.
        parts_map = (
            dict(upload.parts_json) if isinstance(upload.parts_json, dict) else {}
        )
        other_bytes = _sum_other_parts_bytes(parts_map, exclude_part_no=part_no)
        declared_size = int(upload.declared_size_bytes)
        if content_length is not None and (
            content_length > MAX_PART_BYTES
            or other_bytes + content_length > declared_size
        ):
            raise ApiError(
                413,
                ErrorCode.PAYLOAD_TOO_LARGE,
                "Upload part exceeds maximum part or declared file size.",
            )

        # Step 8: Host disk free space >= 20% before opening temp file.
        free_status = await self._blobs.primary_store().check_free_space()
        if not free_status.ok:
            raise ApiError(
                507,
                ErrorCode.INSUFFICIENT_STORAGE,
                _INSUFFICIENT_STORAGE_MSG,
            )

        # Step 9: Stream ASGI chunks directly to temp disk with incremental SHA-256.
        upload_dir = _upload_dir_for(session.id, upload.upload_id)
        await asyncio.to_thread(_ensure_uploads_dir, upload_dir)
        tmp_path = upload_dir / f".part-{part_no}.tmp-{secrets.token_hex(8)}"
        fd = await asyncio.to_thread(
            os.open,
            tmp_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            _UPLOAD_FILE_MODE,
        )
        hasher = hashlib.sha256()
        streamed = 0
        try:
            try:
                async for chunk in request.stream():
                    if not chunk:
                        continue
                    streamed += len(chunk)
                    if (
                        streamed > MAX_PART_BYTES
                        or other_bytes + streamed > declared_size
                    ):
                        raise ApiError(
                            413,
                            ErrorCode.PAYLOAD_TOO_LARGE,
                            "Upload part exceeds maximum part or declared file size.",
                        )
                    hasher.update(chunk)
                    await asyncio.to_thread(_write_all_fd, fd, chunk)
            finally:
                with contextlib.suppress(OSError):
                    await asyncio.to_thread(os.close, fd)

            if streamed == 0:
                raise ApiError(
                    400,
                    ErrorCode.INVALID_REQUEST,
                    "Upload part body must not be empty.",
                )
            digest = hasher.hexdigest()
            if expected_part_sha is not None and digest != expected_part_sha:
                raise ApiError(
                    400,
                    ErrorCode.INVALID_REQUEST,
                    "Part SHA-256 checksum mismatch.",
                )

            # Re-verify upload row under lock before atomically replacing part.
            session_uuid = session.id
            upload_uuid = upload.upload_id
            await db.rollback()
            await acquire_session_media_advisory_lock(db, session_uuid)
            fresh_session = await db.get(Session, session_uuid)
            if fresh_session is None:
                raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
            _require_not_deleting(fresh_session)
            fresh_upload = await db.get(MediaUpload, upload_uuid)
            if (
                fresh_upload is None
                or fresh_upload.status != MediaUploadStatus.OPEN
                or fresh_upload.expires_at <= utc_now()
            ):
                raise ApiError(404, ErrorCode.UPLOAD_NOT_FOUND, "Upload not found.")
            fresh_parts = (
                dict(fresh_upload.parts_json)
                if isinstance(fresh_upload.parts_json, dict)
                else {}
            )
            fresh_other = _sum_other_parts_bytes(fresh_parts, exclude_part_no=part_no)
            if fresh_other + streamed > int(fresh_upload.declared_size_bytes):
                raise ApiError(
                    413,
                    ErrorCode.PAYLOAD_TOO_LARGE,
                    "Cumulative uploaded bytes exceed declared file size.",
                )
            dest_path = upload_dir / f"part-{part_no}.bin"
            await asyncio.to_thread(tmp_path.replace, dest_path)
            fresh_parts[str(part_no)] = {
                "size_bytes": streamed,
                "sha256": digest,
            }
            fresh_upload.parts_json = fresh_parts
            fresh_upload.updated_at = utc_now()
            await db.commit()
            return {
                "part_no": part_no,
                "size_bytes": streamed,
                "sha256": digest,
            }
        except BaseException:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)
            raise

    async def complete_upload(  # noqa: C901, PLR0915
        self,
        db: AsyncSession,
        session_id_raw: str,
        upload_id_raw: str,
        raw_body: bytes,
        *,
        owner_id: uuid.UUID | None = None,
        content_type: str | None,
        client_ip: str,
        redis_pool: ConnectionPool | None,
    ) -> tuple[int, dict[str, Any]]:
        """Handle ``POST /api/sessions/{id}/assets/uploads/{upload_id}/complete``."""
        session = await self._load_session_or_404(
            db,
            session_id_raw,
            owner_id=owner_id,
        )
        sid = str(session.id)
        await self._rate_limiter.enforce(
            redis_pool,
            action="complete",
            session_id=sid,
            client_ip=client_ip,
            user_id=str(owner_id) if owner_id is not None else str(session.owner_id),
        )
        _require_not_deleting(session)
        upload = await self._load_open_upload(db, session.id, upload_id_raw)

        payload = parse_strict_json_object(
            raw_body,
            content_type=content_type,
            allow_empty=True,
        )
        body_parts = _parse_complete_parts(payload.get("parts"))
        body_sha256 = validate_sha256_optional(payload.get("sha256"))

        persisted_parts = (
            dict(upload.parts_json) if isinstance(upload.parts_json, dict) else {}
        )
        part_count = _validate_contiguous_parts(
            persisted_parts=persisted_parts,
            declared_size_bytes=int(upload.declared_size_bytes),
            body_parts=body_parts,
        )

        upload_dir = _upload_dir_for(session.id, upload.upload_id)
        assembled_path = upload_dir / f"assembled-{secrets.token_hex(6)}.bin"
        try:
            total_bytes, assembled_sha = await asyncio.to_thread(
                _assemble_parts_sync,
                upload_dir,
                part_count,
                assembled_path,
            )
        except OSError as exc:
            with contextlib.suppress(OSError):
                assembled_path.unlink(missing_ok=True)
            raise ApiError(
                409,
                ErrorCode.UPLOAD_INCOMPLETE,
                "Upload parts are incomplete or missing.",
            ) from exc

        expected_sha = body_sha256 or upload.expected_sha256
        if (
            total_bytes != int(upload.declared_size_bytes)
            or (expected_sha is not None and assembled_sha != expected_sha)
            or (
                body_sha256 is not None
                and upload.expected_sha256 is not None
                and body_sha256 != upload.expected_sha256
            )
        ):
            with contextlib.suppress(OSError):
                assembled_path.unlink(missing_ok=True)
            raise ApiError(
                409,
                ErrorCode.UPLOAD_INCOMPLETE,
                "Upload size or SHA-256 checksum does not match declared upload.",
            )

        asset = await db.get(MediaAsset, upload.asset_id)
        if asset is None:
            with contextlib.suppress(OSError):
                assembled_path.unlink(missing_ok=True)
            raise ApiError(404, ErrorCode.UPLOAD_NOT_FOUND, "Upload not found.")

        session_uuid = session.id
        upload_uuid = upload.upload_id
        asset_uuid = asset.id
        declared_mime = upload.declared_mime
        asset_kind = asset.kind

        # Steps 8-9: synchronous magic-byte + decode/probe validation.
        try:
            await asyncio.to_thread(
                _quick_sync_validate_media,
                assembled_path,
                kind=asset_kind,
                declared_mime=declared_mime,
            )
        except MediaProcessingError as exc:
            should_broadcast = await self._abort_validation_failure_locked(
                db,
                session_id=session_uuid,
                upload_id=upload_uuid,
                asset_id=asset_uuid,
                assembled_path=assembled_path,
            )
            if should_broadcast:
                await self._safe_broadcast(
                    sid,
                    {
                        "type": "asset_deleted",
                        "session_id": sid,
                        "asset_id": str(asset_uuid),
                    },
                )
            raise ApiError(exc.status_code, exc.code, exc.message) from exc

        # Serialize OPEN -> COMPLETED transition & deletion re-check under lock.
        try:
            fresh_asset = await self._commit_complete_transition(
                db,
                session_id=session_uuid,
                upload_id=upload_uuid,
                expected_parts=persisted_parts,
            )
        except BaseException:
            with contextlib.suppress(OSError):
                assembled_path.unlink(missing_ok=True)
            raise

        processing_json = serialize_media_asset(sid, fresh_asset)
        await self._safe_broadcast(
            sid,
            {"type": "asset_updated", "session_id": sid, "asset": processing_json},
        )

        # Launch a single background task owning work_dir/upload_dir cleanup,
        # then optionally await it via asyncio.shield() for the sync fast path.
        should_wait_sync = (
            self._sync_complete_wait_seconds > 0 and not self._semaphore.locked()
        )
        task = self._launch_processing_task(
            session_id=session_uuid,
            asset_id=fresh_asset.id,
            upload_id=upload_uuid,
            assembled_path=assembled_path,
            kind=fresh_asset.kind,
            declared_mime=declared_mime,
        )
        if should_wait_sync:
            try:
                result_json = await asyncio.wait_for(
                    asyncio.shield(task),
                    timeout=self._sync_complete_wait_seconds,
                )
            except TimeoutError:
                return 202, processing_json
            except asyncio.CancelledError:
                if not task.cancelled():
                    raise
                return 202, processing_json
            if result_json is not None:
                if result_json.get("status") == MediaAssetStatus.READY.value:
                    return 201, result_json
                return 202, result_json
        return 202, processing_json

    async def _abort_validation_failure_locked(
        self,
        db: AsyncSession,
        *,
        session_id: uuid.UUID,
        upload_id: uuid.UUID,
        asset_id: uuid.UUID,
        assembled_path: Path,
    ) -> bool:
        """Abort an OPEN upload on sync validation failure under advisory lock."""
        try:
            await db.rollback()
            await acquire_session_media_advisory_lock(db, session_id)
            fresh_upload = await db.get(MediaUpload, upload_id)
            fresh_asset = await db.get(MediaAsset, asset_id)
            if (
                fresh_upload is None
                or fresh_upload.session_id != session_id
                or fresh_upload.status != MediaUploadStatus.OPEN
                or fresh_asset is None
            ):
                return False
            await self._abort_uncommitted_upload(
                db,
                session_id,
                fresh_upload,
                fresh_asset,
            )
            return True
        finally:
            with contextlib.suppress(OSError):
                assembled_path.unlink(missing_ok=True)

    async def _commit_complete_transition(
        self,
        db: AsyncSession,
        *,
        session_id: uuid.UUID,
        upload_id: uuid.UUID,
        expected_parts: dict[str, Any],
    ) -> MediaAsset:
        """Atomically transition OPEN upload -> COMPLETED and asset -> PROCESSING."""
        sid = str(session_id)
        await db.rollback()
        await acquire_session_media_advisory_lock(db, session_id)
        fresh_session = await db.get(Session, session_id)
        if fresh_session is None:
            raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
        _require_not_deleting(fresh_session)
        if sid in self._suppressed_sessions:
            raise ApiError(
                409,
                ErrorCode.SESSION_DELETING,
                "This session is being deleted and media cannot be modified.",
            )
        fresh_upload = await db.get(MediaUpload, upload_id)
        if (
            fresh_upload is None
            or fresh_upload.session_id != session_id
            or fresh_upload.status != MediaUploadStatus.OPEN
            or fresh_upload.expires_at <= utc_now()
        ):
            raise ApiError(404, ErrorCode.UPLOAD_NOT_FOUND, "Upload not found.")
        current_parts = (
            dict(fresh_upload.parts_json)
            if isinstance(fresh_upload.parts_json, dict)
            else {}
        )
        if current_parts != expected_parts:
            raise ApiError(
                409,
                ErrorCode.UPLOAD_INCOMPLETE,
                "Upload parts changed concurrently; retry completion.",
            )
        fresh_asset = await db.get(MediaAsset, fresh_upload.asset_id)
        active_binding = await db.scalar(
            select(AssetBinding.id).where(
                AssetBinding.session_id == session_id,
                AssetBinding.asset_id == fresh_upload.asset_id,
                AssetBinding.scope == AssetBindingScope.SESSION_DRAFT,
                AssetBinding.status == AssetBindingStatus.ACTIVE,
            ),
        )
        if fresh_asset is None or active_binding is None:
            raise ApiError(404, ErrorCode.UPLOAD_NOT_FOUND, "Upload not found.")

        now = utc_now()
        fresh_upload.status = MediaUploadStatus.COMPLETED
        fresh_upload.updated_at = now
        fresh_asset.status = MediaAssetStatus.PROCESSING
        fresh_asset.updated_at = next_after(fresh_asset.updated_at, now)
        await db.commit()
        return fresh_asset

    async def _abort_uncommitted_upload(
        self,
        db: AsyncSession,
        session_id: uuid.UUID,
        upload: MediaUpload,
        asset: MediaAsset,
    ) -> None:
        """Abort upload, remove uncommitted asset/binding, and clean temp files."""
        now = utc_now()
        upload.status = MediaUploadStatus.ABORTED
        upload.updated_at = now
        await db.execute(
            sa_delete(AssetBinding).where(
                AssetBinding.session_id == session_id,
                AssetBinding.asset_id == asset.id,
                AssetBinding.scope == AssetBindingScope.SESSION_DRAFT,
            ),
        )
        await db.execute(
            sa_delete(MediaUpload).where(MediaUpload.upload_id == upload.upload_id),
        )
        await db.delete(asset)
        await db.commit()
        upload_dir = _upload_dir_for(session_id, upload.upload_id)
        await asyncio.to_thread(_remove_path_safe, upload_dir)

    async def _process_and_commit_in_session(
        self,
        *,
        db: AsyncSession,
        session_id: uuid.UUID,
        asset_id: uuid.UUID,
        upload_id: uuid.UUID,
        assembled_path: Path,
        kind: MediaAssetKind,
        declared_mime: str,
    ) -> dict[str, Any] | None:
        """Run bounded processing and commit ``ready``/``failed`` using ``db``."""
        sid = str(session_id)
        aid = str(asset_id)
        work_dir = Path(tempfile.mkdtemp(prefix="atoms-media-work-"))
        upload_dir = _upload_dir_for(session_id, upload_id)
        try:
            async with self._semaphore:
                if aid in self._cancelled_assets or sid in self._suppressed_sessions:
                    return None
                try:
                    result = await asyncio.to_thread(
                        _run_media_processor,
                        assembled_path,
                        kind=kind,
                        declared_mime=declared_mime,
                        work_dir=work_dir,
                    )
                except MediaProcessingError as exc:
                    return await self._commit_failed_asset(
                        db,
                        session_id=session_id,
                        asset_id=asset_id,
                        error_code=exc.code.value,
                        error_message=exc.message,
                    )
                except Exception:
                    logger.exception("Unexpected error processing asset %s", asset_id)
                    return await self._commit_failed_asset(
                        db,
                        session_id=session_id,
                        asset_id=asset_id,
                        error_code=ErrorCode.INTERNAL_ERROR.value,
                        error_message="Media processing failed.",
                    )
                return await self._persist_processed_result(
                    db,
                    session_id=session_id,
                    asset_id=asset_id,
                    result=result,
                )
        finally:
            await asyncio.to_thread(_remove_path_safe, work_dir)
            await asyncio.to_thread(_remove_path_safe, upload_dir)

    def _launch_processing_task(
        self,
        *,
        session_id: uuid.UUID,
        asset_id: uuid.UUID,
        upload_id: uuid.UUID,
        assembled_path: Path,
        kind: MediaAssetKind,
        declared_mime: str,
    ) -> asyncio.Task[dict[str, Any] | None]:
        sid = str(session_id)
        aid = str(asset_id)

        async def _runner() -> dict[str, Any] | None:
            try:
                async with self._db() as bg_db:
                    return await self._process_and_commit_in_session(
                        db=bg_db,
                        session_id=session_id,
                        asset_id=asset_id,
                        upload_id=upload_id,
                        assembled_path=assembled_path,
                        kind=kind,
                        declared_mime=declared_mime,
                    )
            except asyncio.CancelledError:
                await asyncio.to_thread(
                    _remove_path_safe,
                    _upload_dir_for(session_id, upload_id),
                )
                raise
            except Exception:
                logger.exception(
                    "Background media processing task failed for asset %s",
                    aid,
                )
                await asyncio.to_thread(
                    _remove_path_safe,
                    _upload_dir_for(session_id, upload_id),
                )
                try:
                    async with self._db() as fail_db:
                        return await self._commit_failed_asset(
                            fail_db,
                            session_id=session_id,
                            asset_id=asset_id,
                            error_code=ErrorCode.INTERNAL_ERROR.value,
                            error_message="Media processing failed.",
                        )
                except Exception:
                    logger.exception(
                        "Failed to mark asset %s as failed after background error",
                        aid,
                    )
                    return None

        task: asyncio.Task[dict[str, Any] | None] = asyncio.create_task(
            _runner(),
            name=f"media-process-{aid}",
        )
        self._asset_tasks[aid] = task
        self._session_assets.setdefault(sid, set()).add(aid)

        def _cleanup(done_task: asyncio.Task[dict[str, Any] | None]) -> None:
            if self._asset_tasks.get(aid) is done_task:
                del self._asset_tasks[aid]
            asset_set = self._session_assets.get(sid)
            if asset_set is not None:
                asset_set.discard(aid)
                if not asset_set:
                    self._session_assets.pop(sid, None)
            self._cancelled_assets.discard(aid)

        task.add_done_callback(_cleanup)
        return task

    async def _is_asset_processing_still_live(
        self,
        db: AsyncSession,
        *,
        session_id: uuid.UUID,
        asset_id: uuid.UUID,
    ) -> tuple[Session, MediaAsset] | None:
        """Return ``(session, asset)`` if processing is not cancelled or deleted."""
        sid = str(session_id)
        aid = str(asset_id)
        if aid in self._cancelled_assets or sid in self._suppressed_sessions:
            return None
        session = await db.get(Session, session_id)
        if session is None or session.status in _DELETING_STATUSES:
            return None
        binding = await db.scalar(
            select(AssetBinding.id).where(
                AssetBinding.session_id == session_id,
                AssetBinding.asset_id == asset_id,
                AssetBinding.scope == AssetBindingScope.SESSION_DRAFT,
                AssetBinding.status == AssetBindingStatus.ACTIVE,
            ),
        )
        asset = await db.get(MediaAsset, asset_id)
        if binding is None or asset is None:
            return None
        return session, asset

    async def _upload_unique_variant_blobs(
        self,
        variants: Sequence[ProcessedVariant],
        uploaded_targets: list[BlobGcTarget],
    ) -> list[tuple[ProcessedVariant, StoredBlobRef]]:
        """Upload each unique variant ``sha256`` once to the primary BlobStore."""
        store = self._blobs.primary_store()
        stored_refs: list[tuple[ProcessedVariant, StoredBlobRef]] = []
        refs_by_sha: dict[str, StoredBlobRef] = {}
        for variant in variants:
            ref = refs_by_sha.get(variant.sha256)
            if ref is None:
                ref = await store.put_private_blob(
                    sha256=variant.sha256,
                    source_path=variant.path,
                    mime_type=variant.mime_type,
                    size_bytes=variant.size_bytes,
                )
                refs_by_sha[variant.sha256] = ref
                uploaded_targets.append(
                    BlobGcTarget(
                        storage_backend=ref.storage_backend,
                        storage_key=ref.storage_key,
                        sha256=ref.sha256,
                    ),
                )
            stored_refs.append((variant, ref))
        return stored_refs

    async def _persist_processed_result(  # noqa: PLR0915
        self,
        db: AsyncSession,
        *,
        session_id: uuid.UUID,
        asset_id: uuid.UUID,
        result: ProcessedMediaResult,
    ) -> dict[str, Any] | None:
        """Store variant blobs, check deletion race, commit ready, sync, broadcast."""
        sid = str(session_id)
        # Fast pre-upload cancellation/deletion guard so we avoid uploading
        # blobs for an already-cancelled asset or deleting session.
        pre_live = await self._is_asset_processing_still_live(
            db,
            session_id=session_id,
            asset_id=asset_id,
        )
        if pre_live is None:
            return None
        # Release any read snapshot before uploading blobs and acquiring locks.
        await db.rollback()

        store = self._blobs.primary_store()
        uploaded_targets: list[BlobGcTarget] = []
        committed = False
        try:
            stored_refs = await self._upload_unique_variant_blobs(
                result.variants,
                uploaded_targets,
            )

            await acquire_session_media_advisory_lock(db, session_id)
            live = await self._is_asset_processing_still_live(
                db,
                session_id=session_id,
                asset_id=asset_id,
            )
            if live is None:
                await db.rollback()
                return None
            session, asset = live

            # Lock all blob sha256s in deterministic sorted order to serialize
            # against concurrent post-commit physical blob GC on identical hashes.
            unique_shas = sorted({processed.sha256 for processed, _ in stored_refs})
            for sha in unique_shas:
                await acquire_blob_sha256_advisory_lock(db, sha)

            now = utc_now()
            verified_refs_by_sha: dict[str, StoredBlobRef] = {}
            persisted_variants: list[MediaVariant] = []
            for processed, stored_ref in sorted(
                stored_refs,
                key=lambda item: (item[0].sha256, item[0].variant_name.value),
            ):
                # Guard once per unique sha256 against a concurrent GC deleting
                # the physical blob before we acquired the sha256 lock.
                active_ref = verified_refs_by_sha.get(processed.sha256)
                if active_ref is None:
                    active_ref = stored_ref
                    if not await store.blob_exists(active_ref.storage_key):
                        active_ref = await store.put_private_blob(
                            sha256=processed.sha256,
                            source_path=processed.path,
                            mime_type=processed.mime_type,
                            size_bytes=processed.size_bytes,
                        )
                    verified_refs_by_sha[processed.sha256] = active_ref
                blob = await upsert_media_blob(
                    db,
                    blob_ref=active_ref,
                    mime_type=processed.mime_type,
                )
                variant_row = MediaVariant(
                    id=uuid.uuid4(),
                    asset_id=asset.id,
                    blob_id=blob.id,
                    variant_name=processed.variant_name,
                    mime_type=processed.mime_type,
                    size_bytes=processed.size_bytes,
                    width=processed.width,
                    height=processed.height,
                    duration_ms=processed.duration_ms,
                    created_at=now,
                )
                db.add(variant_row)
                persisted_variants.append(variant_row)

            asset.status = MediaAssetStatus.READY
            asset.mime_type = result.mime_type
            asset.size_bytes = result.source_size_bytes
            asset.sha256 = result.source_sha256
            asset.width = result.width
            asset.height = result.height
            asset.duration_ms = result.duration_ms
            asset.error_code = None
            asset.error_message = None
            asset.updated_at = next_after(asset.updated_at, now)
            await db.commit()
            committed = True
        except BaseException:
            with contextlib.suppress(Exception):
                await db.rollback()
            raise
        finally:
            if not committed and uploaded_targets:
                await gc_physical_blobs(
                    self._blobs,
                    uploaded_targets,
                    get_session_factory=self._get_session_factory,
                )

        if session.status in _QUIET_SYNC_STATUSES:
            await self._best_effort_sync_workspace(db, session_id)

        asset_json = serialize_media_asset(sid, asset, persisted_variants)
        await self._safe_broadcast(
            sid,
            {"type": "asset_updated", "session_id": sid, "asset": asset_json},
        )
        return asset_json

    async def _commit_failed_asset(
        self,
        db: AsyncSession,
        *,
        session_id: uuid.UUID,
        asset_id: uuid.UUID,
        error_code: str,
        error_message: str,
    ) -> dict[str, Any] | None:
        sid = str(session_id)
        aid = str(asset_id)
        await acquire_session_media_advisory_lock(db, session_id)
        if aid in self._cancelled_assets or sid in self._suppressed_sessions:
            return None
        session = await db.get(Session, session_id)
        if session is None or session.status in _DELETING_STATUSES:
            return None
        binding = await db.scalar(
            select(AssetBinding).where(
                AssetBinding.session_id == session_id,
                AssetBinding.asset_id == asset_id,
                AssetBinding.scope == AssetBindingScope.SESSION_DRAFT,
                AssetBinding.status == AssetBindingStatus.ACTIVE,
            ),
        )
        asset = await db.get(MediaAsset, asset_id)
        if binding is None or asset is None:
            return None
        now = utc_now()
        asset.status = MediaAssetStatus.FAILED
        asset.size_bytes = 0
        asset.error_code = error_code[:64]
        asset.error_message = error_message[:300]
        asset.updated_at = next_after(asset.updated_at, now)
        await db.commit()
        asset_json = serialize_media_asset(sid, asset)
        await self._safe_broadcast(
            sid,
            {"type": "asset_updated", "session_id": sid, "asset": asset_json},
        )
        return asset_json

    async def abort_upload(
        self,
        db: AsyncSession,
        session_id_raw: str,
        upload_id_raw: str,
        *,
        owner_id: uuid.UUID | None = None,
    ) -> None:
        """Handle ``DELETE /api/sessions/{id}/assets/uploads/{upload_id}``."""
        session = await self._load_session_or_404(
            db,
            session_id_raw,
            owner_id=owner_id,
        )
        _require_not_deleting(session)
        session_uuid = session.id
        await db.rollback()
        await acquire_session_media_advisory_lock(db, session_uuid)
        fresh_session = await db.get(Session, session_uuid)
        if fresh_session is None or (
            owner_id is not None and fresh_session.owner_id != owner_id
        ):
            raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
        _require_not_deleting(fresh_session)
        upload = await self._load_open_upload(db, fresh_session.id, upload_id_raw)
        asset = await db.get(MediaAsset, upload.asset_id)
        sid = str(fresh_session.id)
        asset_id_str = str(upload.asset_id)
        if asset is not None:
            await self._abort_uncommitted_upload(db, fresh_session.id, upload, asset)
        else:
            upload.status = MediaUploadStatus.ABORTED
            upload.updated_at = utc_now()
            await db.commit()
            await asyncio.to_thread(
                _remove_path_safe,
                _upload_dir_for(fresh_session.id, upload.upload_id),
            )
        await self._safe_broadcast(
            sid,
            {
                "type": "asset_deleted",
                "session_id": sid,
                "asset_id": asset_id_str,
            },
        )

    async def _load_active_draft_asset(
        self,
        db: AsyncSession,
        session_id: uuid.UUID,
        asset_id_raw: str,
    ) -> tuple[MediaAsset, AssetBinding]:
        parsed_asset = _parse_uuid_or_404(
            asset_id_raw,
            ErrorCode.ASSET_NOT_FOUND,
            "Asset not found.",
        )
        row = (
            await db.execute(
                select(MediaAsset, AssetBinding)
                .join(AssetBinding, AssetBinding.asset_id == MediaAsset.id)
                .where(
                    AssetBinding.session_id == session_id,
                    AssetBinding.asset_id == parsed_asset,
                    AssetBinding.scope == AssetBindingScope.SESSION_DRAFT,
                    AssetBinding.status == AssetBindingStatus.ACTIVE,
                    MediaAsset.status.in_(
                        (
                            MediaAssetStatus.UPLOADING,
                            MediaAssetStatus.PROCESSING,
                            MediaAssetStatus.READY,
                            MediaAssetStatus.FAILED,
                        ),
                    ),
                ),
            )
        ).first()
        if row is None:
            raise ApiError(404, ErrorCode.ASSET_NOT_FOUND, "Asset not found.")
        return row[0], row[1]

    async def get_asset(
        self,
        db: AsyncSession,
        session_id_raw: str,
        asset_id_raw: str,
        *,
        owner_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        """Handle ``GET /api/sessions/{id}/assets/{asset_id}``."""
        session = await self._load_session_or_404(
            db,
            session_id_raw,
            owner_id=owner_id,
        )
        asset, _ = await self._load_active_draft_asset(db, session.id, asset_id_raw)
        variants = (
            await db.scalars(
                select(MediaVariant).where(MediaVariant.asset_id == asset.id),
            )
        ).all()
        return serialize_media_asset(str(session.id), asset, variants)

    async def patch_asset(
        self,
        db: AsyncSession,
        session_id_raw: str,
        asset_id_raw: str,
        raw_body: bytes,
        *,
        owner_id: uuid.UUID | None = None,
        content_type: str | None,
    ) -> dict[str, Any]:
        """Handle ``PATCH /api/sessions/{id}/assets/{asset_id}``."""
        session = await self._load_session_or_404(
            db,
            session_id_raw,
            owner_id=owner_id,
        )
        _require_not_deleting(session)
        asset, _ = await self._load_active_draft_asset(db, session.id, asset_id_raw)

        payload = parse_strict_json_object(raw_body, content_type=content_type)
        mutable_keys = {"display_name", "alt_text", "tags"}
        provided = mutable_keys.intersection(payload.keys())
        if not provided:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "At least one of display_name, alt_text, or tags must be provided.",
            )
        if "display_name" in payload:
            validated_name = validate_display_name(
                payload["display_name"],
                allow_null_or_empty=False,
            )
            assert validated_name is not None  # noqa: S101
            asset.display_name = validated_name
        if "alt_text" in payload:
            asset.alt_text = validate_alt_text(payload["alt_text"])
        if "tags" in payload:
            asset.tags = validate_tags(payload["tags"])

        asset.updated_at = next_after(asset.updated_at, utc_now())
        await db.commit()

        if session.status in _QUIET_SYNC_STATUSES:
            await self._best_effort_sync_workspace(db, session.id)

        variants = (
            await db.scalars(
                select(MediaVariant).where(MediaVariant.asset_id == asset.id),
            )
        ).all()
        sid = str(session.id)
        asset_json = serialize_media_asset(sid, asset, variants)
        await self._safe_broadcast(
            sid,
            {"type": "asset_updated", "session_id": sid, "asset": asset_json},
        )
        return asset_json

    async def delete_asset(
        self,
        db: AsyncSession,
        session_id_raw: str,
        asset_id_raw: str,
        *,
        owner_id: uuid.UUID | None = None,
    ) -> dict[str, Any]:
        """Handle ``DELETE /api/sessions/{id}/assets/{asset_id}``."""
        session = await self._load_session_or_404(
            db,
            session_id_raw,
            owner_id=owner_id,
        )
        _require_not_deleting(session)
        session_uuid = session.id
        pre_asset, _ = await self._load_active_draft_asset(
            db,
            session_uuid,
            asset_id_raw,
        )
        sid = str(session_uuid)
        aid = str(pre_asset.id)
        # Release any read transaction and cancel in-flight processing BEFORE
        # acquiring the DB advisory lock so a background job waiting on the
        # lock cannot deadlock with cancel_asset_processing().
        await db.rollback()
        await self.cancel_asset_processing(aid)

        await acquire_session_media_advisory_lock(db, session_uuid)
        fresh_session = await db.get(Session, session_uuid)
        if fresh_session is None or (
            owner_id is not None and fresh_session.owner_id != owner_id
        ):
            raise ApiError(404, ErrorCode.SESSION_NOT_FOUND, "Session not found.")
        _require_not_deleting(fresh_session)
        asset, binding = await self._load_active_draft_asset(
            db,
            fresh_session.id,
            asset_id_raw,
        )

        now = utc_now()
        binding.status = AssetBindingStatus.DELETED
        binding.deleted_at = now

        # Abort any open uploads for this asset and clean temp upload dirs.
        open_uploads = (
            await db.scalars(
                select(MediaUpload).where(
                    MediaUpload.session_id == fresh_session.id,
                    MediaUpload.asset_id == asset.id,
                    MediaUpload.status == MediaUploadStatus.OPEN,
                ),
            )
        ).all()
        upload_dirs_to_remove: list[Path] = []
        for upload in open_uploads:
            upload.status = MediaUploadStatus.ABORTED
            upload.updated_at = now
            upload_dirs_to_remove.append(
                _upload_dir_for(fresh_session.id, upload.upload_id),
            )

        # Check live published snapshot binding (explicitly excluding staging).
        live_pub = await db.scalar(
            select(AssetBinding.id).where(
                AssetBinding.session_id == fresh_session.id,
                AssetBinding.asset_id == asset.id,
                AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                AssetBinding.status == AssetBindingStatus.ACTIVE,
            ),
        )
        still_used_by_published = live_pub is not None

        await db.flush()
        gc_targets = await release_unreferenced_assets(db, [asset.id])
        await db.commit()
        for upload_dir in upload_dirs_to_remove:
            await asyncio.to_thread(_remove_path_safe, upload_dir)
        if gc_targets:
            await gc_physical_blobs(
                self._blobs,
                gc_targets,
                get_session_factory=self._get_session_factory,
            )

        if fresh_session.status in _QUIET_SYNC_STATUSES:
            await self._best_effort_sync_workspace(db, fresh_session.id)

        await self._safe_broadcast(
            sid,
            {"type": "asset_deleted", "session_id": sid, "asset_id": aid},
        )
        return {
            "deleted": True,
            "asset_id": aid,
            "still_used_by_published": still_used_by_published,
        }

    async def prepare_content_delivery(  # noqa: C901
        self,
        db: AsyncSession,
        session_id_raw: str,
        asset_id_raw: str,
        *,
        owner_id: uuid.UUID | None = None,
        variant_param: str | None,
        range_header: str | None = None,
        range_headers: Sequence[str] | None = None,
        client_ip: str,
        redis_pool: ConnectionPool | None,
    ) -> PresignedContentRedirect | StreamedContent:
        """Handle ``GET /api/sessions/{id}/assets/{asset_id}/content``."""
        session = await self._load_session_or_404(
            db,
            session_id_raw,
            owner_id=owner_id,
        )
        sid = str(session.id)
        await self._rate_limiter.enforce(
            redis_pool,
            action="content",
            session_id=sid,
            client_ip=client_ip,
            user_id=str(owner_id) if owner_id is not None else str(session.owner_id),
        )

        # Step 4: invalid variant query enum -> 400.
        requested_variant: MediaVariantName | None = None
        if variant_param is not None:
            try:
                requested_variant = MediaVariantName(variant_param)
            except ValueError as exc:
                raise ApiError(
                    400,
                    ErrorCode.INVALID_REQUEST,
                    "Invalid variant parameter.",
                ) from exc

        # Step 5: asset existence + variant applicability -> 404.
        asset, _ = await self._load_active_draft_asset(db, session.id, asset_id_raw)
        chosen_variant = (
            requested_variant
            if requested_variant is not None
            else default_variant_for_kind(asset.kind)
        )
        if not is_variant_applicable(asset.kind, chosen_variant):
            raise ApiError(404, ErrorCode.ASSET_NOT_FOUND, "Asset variant not found.")

        # Step 6: asset readiness -> 409.
        if asset.status != MediaAssetStatus.READY:
            raise ApiError(
                409,
                ErrorCode.ASSET_NOT_READY,
                "Media asset is not ready yet.",
            )

        variant = await db.scalar(
            select(MediaVariant).where(
                MediaVariant.asset_id == asset.id,
                MediaVariant.variant_name == chosen_variant,
            ),
        )
        if variant is None:
            raise ApiError(404, ErrorCode.ASSET_NOT_FOUND, "Asset variant not found.")
        blob = await db.get(MediaBlob, variant.blob_id)
        if blob is None:
            raise ApiError(
                503,
                ErrorCode.SERVICE_UNAVAILABLE,
                "Media storage object is unavailable.",
            )

        total_size = int(variant.size_bytes)
        # Step 7: Range validation BEFORE both direct streaming and 302 presign.
        start, end, is_partial = _resolve_requested_range(
            total_size=total_size,
            range_header=range_header,
            range_headers=range_headers,
        )

        # Step 8: Store lookup & presign vs direct stream.
        try:
            store = self._blobs.store_for(blob.storage_backend)
        except BlobStoreUnavailableError as exc:
            raise ApiError(
                503,
                ErrorCode.SERVICE_UNAVAILABLE,
                "Media object storage is temporarily unavailable.",
            ) from exc

        safe_name = _content_disposition_name(
            asset.original_filename, chosen_variant, variant.mime_type
        )
        presigned = store.presign_private_get(
            blob.storage_key,
            mime_type=variant.mime_type,
            filename=safe_name,
            ttl_seconds=settings.media_presign_ttl_seconds,
        )
        if presigned is not None:
            return PresignedContentRedirect(location=presigned)

        try:
            exists = await store.blob_exists(blob.storage_key)
        except BlobStoreError as exc:
            raise ApiError(
                503,
                ErrorCode.SERVICE_UNAVAILABLE,
                "Media object storage is temporarily unavailable.",
            ) from exc
        if not exists:
            raise ApiError(
                503,
                ErrorCode.SERVICE_UNAVAILABLE,
                "Media object storage is temporarily unavailable.",
            )

        stream = store.open_private_stream(
            blob.storage_key,
            start=start,
            end=end if total_size > 0 else None,
        )
        return StreamedContent(
            status_code=206 if is_partial else 200,
            mime_type=variant.mime_type,
            total_size=total_size,
            start=start,
            end=end,
            disposition_filename=safe_name,
            stream=stream,
        )

    async def load_ready_asset_bundles(
        self,
        db: AsyncSession,
        session_id: uuid.UUID,
    ) -> list[ReadyAssetBundle]:
        """Load all ready active draft assets with their variants and blobs."""
        assets = (
            await db.scalars(
                select(MediaAsset)
                .join(AssetBinding, AssetBinding.asset_id == MediaAsset.id)
                .where(
                    AssetBinding.session_id == session_id,
                    AssetBinding.scope == AssetBindingScope.SESSION_DRAFT,
                    AssetBinding.status == AssetBindingStatus.ACTIVE,
                    MediaAsset.status == MediaAssetStatus.READY,
                )
                .order_by(MediaAsset.created_at.asc(), MediaAsset.id.asc()),
            )
        ).all()
        if not assets:
            return []
        variants_map = await self._load_variants_map(db, [a.id for a in assets])
        blob_ids = {v.blob_id for vlist in variants_map.values() for v in vlist}
        blobs = (
            await db.scalars(select(MediaBlob).where(MediaBlob.id.in_(blob_ids)))
        ).all()
        blobs_by_id = {b.id: b for b in blobs}
        return [
            ReadyAssetBundle(
                asset=a,
                variants=tuple(variants_map.get(a.id, ())),
                blobs_by_id=blobs_by_id,
            )
            for a in assets
        ]

    async def _best_effort_sync_workspace(
        self,
        db: AsyncSession,
        session_id: uuid.UUID,
    ) -> None:
        try:
            bundles = await self.load_ready_asset_bundles(db, session_id)
            await sync_workspace_media(
                self._workspace,
                session_id,
                bundles,
                self._blobs,
            )
        except Exception:
            logger.warning(
                "Best-effort workspace media sync failed for session %s",
                session_id,
            )

    async def sync_and_build_turn_assets(
        self,
        session_id: uuid.UUID,
        *,
        db: AsyncSession | None = None,
    ) -> list[dict[str, Any]]:
        """Sync workspace manifest/previews before a turn and return context assets."""
        if db is not None:
            bundles = await self.load_ready_asset_bundles(db, session_id)
        else:
            async with self._db() as own_db:
                bundles = await self.load_ready_asset_bundles(own_db, session_id)
        await sync_workspace_media(self._workspace, session_id, bundles, self._blobs)
        return build_task_context_assets(bundles)

    async def restore_draft_manifest(self, session_id: uuid.UUID) -> None:
        """Restore ``mode: "draft"`` manifest in the session workspace (best-effort)."""
        try:
            async with self._db() as db:
                await self._best_effort_sync_workspace(db, session_id)
        except Exception:
            logger.warning(
                "Failed to restore draft media manifest for session %s",
                session_id,
            )

    async def prepare_publish_snapshot(
        self,
        session_id: uuid.UUID,
        publish_version: str,
    ) -> PublishMediaStage:
        """Create ``staging`` published bindings and public objects for ready assets."""
        async with self._db() as db:
            bundles = await self.load_ready_asset_bundles(db, session_id)
            if not bundles:
                return PublishMediaStage(
                    publish_version=publish_version,
                    manifest=dict(EMPTY_PUBLISHED_MANIFEST),
                    public_tokens=(),
                )
            now = utc_now()
            entries: list[tuple[ReadyAssetBundle, str]] = []
            created_tokens: list[str] = []
            primary_store = self._blobs.primary_store()
            try:
                for bundle in bundles:
                    token = secrets.token_urlsafe(24)
                    binding = AssetBinding(
                        id=uuid.uuid4(),
                        asset_id=bundle.asset.id,
                        session_id=session_id,
                        scope=AssetBindingScope.PUBLISHED_SNAPSHOT,
                        publish_version=publish_version,
                        public_token=token,
                        status=AssetBindingStatus.STAGING,
                        created_at=now,
                        deleted_at=None,
                    )
                    db.add(binding)
                    entries.append((bundle, token))
                    created_tokens.append(token)
                await db.commit()

                for bundle, token in entries:
                    for variant in bundle.variants:
                        filename = public_variant_filename(
                            variant.variant_name,
                            variant.mime_type,
                        )
                        if filename is None:
                            continue
                        blob = bundle.blobs_by_id.get(variant.blob_id)
                        if blob is None:
                            raise BlobNotFoundError(
                                "Media blob missing during publish."
                            )
                        src_store = self._blobs.store_for(blob.storage_backend)
                        await primary_store.publish_public_object(
                            private_key=blob.storage_key,
                            public_token=token,
                            filename=filename,
                            mime_type=variant.mime_type,
                            source_store=src_store,
                        )
            except BaseException:
                await self.rollback_publish_staging(
                    session_id,
                    publish_version=publish_version,
                )
                raise

            manifest = build_published_manifest(
                entries,
                public_url_for=self._blobs.public_url_for,
            )
            return PublishMediaStage(
                publish_version=publish_version,
                manifest=manifest,
                public_tokens=tuple(created_tokens),
            )

    async def activate_publish_snapshot_in_tx(
        self,
        db: AsyncSession,
        session_id: uuid.UUID,
        publish_version: str,
    ) -> PublishMediaActivationCleanup:
        """Flip ``staging -> active`` and prior ``active -> revoked`` inside ``db``.

        Does NOT commit ``db`` and does NOT delete physical ``/m/`` objects;
        the caller commits atomically with the ``sessions`` row and then invokes
        :meth:`finalize_publish_media_cleanup` only after commit + swap succeed.
        """
        now = utc_now()
        revoked_tokens: list[str] = []
        revoked_asset_ids: list[uuid.UUID] = []
        gc_targets: list[BlobGcTarget] = []
        await acquire_session_media_advisory_lock(db, session_id)
        prior_active = (
            await db.scalars(
                select(AssetBinding).where(
                    AssetBinding.session_id == session_id,
                    AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                    AssetBinding.status == AssetBindingStatus.ACTIVE,
                ),
            )
        ).all()
        staged = (
            await db.scalars(
                select(AssetBinding).where(
                    AssetBinding.session_id == session_id,
                    AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                    AssetBinding.publish_version == publish_version,
                    AssetBinding.status == AssetBindingStatus.STAGING,
                ),
            )
        ).all()
        if not prior_active and not staged:
            return PublishMediaActivationCleanup()
        for binding in prior_active:
            binding.status = AssetBindingStatus.REVOKED
            binding.deleted_at = now
            if binding.public_token:
                revoked_tokens.append(binding.public_token)
            revoked_asset_ids.append(binding.asset_id)
        for binding in staged:
            binding.status = AssetBindingStatus.ACTIVE
        await db.flush()
        if revoked_asset_ids:
            gc_targets = await release_unreferenced_assets(db, revoked_asset_ids)
        return PublishMediaActivationCleanup(
            revoked_tokens=tuple(revoked_tokens),
            gc_targets=tuple(gc_targets),
        )

    async def finalize_publish_media_cleanup(
        self,
        cleanup: PublishMediaActivationCleanup,
    ) -> None:
        """Best-effort revoke superseded physical ``/m/`` prefixes and GC blobs."""
        if not cleanup.has_work:
            return
        try:
            await self._revoke_tokens_all_stores(cleanup.revoked_tokens)
        except Exception:
            logger.warning("Post-commit public media revocation encountered an error")
        if cleanup.gc_targets:
            try:
                await gc_physical_blobs(
                    self._blobs,
                    cleanup.gc_targets,
                    get_session_factory=self._get_session_factory,
                )
            except Exception:
                logger.warning("Post-commit media blob GC encountered an error")

    async def activate_publish_snapshot(
        self,
        session_id: uuid.UUID,
        publish_version: str,
    ) -> None:
        """Atomically activate ``staging`` bindings and revoke prior ``active`` ones."""
        async with self._db() as db:
            cleanup = await self.activate_publish_snapshot_in_tx(
                db,
                session_id,
                publish_version,
            )
            await db.commit()
        await self.finalize_publish_media_cleanup(cleanup)

    async def rollback_publish_staging(
        self,
        session_id: uuid.UUID,
        *,
        publish_version: str | None = None,
    ) -> None:
        """Revoke and clean up only ``staging`` published_snapshot bindings."""
        now = utc_now()
        tokens: list[str] = []
        asset_ids: list[uuid.UUID] = []
        gc_targets: list[BlobGcTarget] = []
        try:
            async with self._db() as db:
                await acquire_session_media_advisory_lock(db, session_id)
                stmt = select(AssetBinding).where(
                    AssetBinding.session_id == session_id,
                    AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                    AssetBinding.status == AssetBindingStatus.STAGING,
                )
                if publish_version is not None:
                    stmt = stmt.where(AssetBinding.publish_version == publish_version)
                staged = (await db.scalars(stmt)).all()
                if not staged:
                    return
                for binding in staged:
                    binding.status = AssetBindingStatus.REVOKED
                    binding.deleted_at = now
                    if binding.public_token:
                        tokens.append(binding.public_token)
                    asset_ids.append(binding.asset_id)
                await db.flush()
                if asset_ids:
                    gc_targets = await release_unreferenced_assets(db, asset_ids)
                await db.commit()
        except Exception:
            logger.warning(
                "Could not rollback staging media bindings for session %s",
                session_id,
            )
        await self._revoke_tokens_all_stores(tokens)
        if gc_targets:
            await gc_physical_blobs(
                self._blobs,
                gc_targets,
                get_session_factory=self._get_session_factory,
            )

    async def load_session_public_tokens(
        self,
        session_id: uuid.UUID,
        *,
        publish_version: str | None = None,
    ) -> set[str]:
        """Return active/staging ``public_token``s belonging to ``session_id``."""
        async with self._db() as db:
            stmt = select(AssetBinding.public_token).where(
                AssetBinding.session_id == session_id,
                AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                AssetBinding.public_token.is_not(None),
                AssetBinding.status.in_(
                    (AssetBindingStatus.ACTIVE, AssetBindingStatus.STAGING),
                ),
            )
            if publish_version is not None:
                stmt = stmt.where(AssetBinding.publish_version == publish_version)
            rows = (await db.scalars(stmt)).all()
            return {token for token in rows if isinstance(token, str) and token}

    async def _revoke_tokens_all_stores(self, tokens: Sequence[str]) -> None:
        if not tokens:
            return
        stores = self._blobs.all_configured_stores()
        for token in tokens:
            for store in stores:
                try:
                    await store.revoke_public_prefix(token)
                except Exception:
                    logger.warning(
                        "Failed to revoke public media prefix %s on %s",
                        token,
                        store.backend.value,
                    )

    async def revoke_session_published_media(
        self,
        session_id: uuid.UUID,
        *,
        schedule_blob_gc: bool = False,
    ) -> None:
        """Revoke non-revoked published media for one session (preserving drafts)."""
        now = utc_now()
        tokens: list[str] = []
        asset_ids: list[uuid.UUID] = []
        gc_targets: list[BlobGcTarget] = []
        async with self._db() as db:
            await acquire_session_media_advisory_lock(db, session_id)
            bindings = (
                await db.scalars(
                    select(AssetBinding).where(
                        AssetBinding.session_id == session_id,
                        AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                        AssetBinding.status.in_(
                            (AssetBindingStatus.ACTIVE, AssetBindingStatus.STAGING),
                        ),
                    ),
                )
            ).all()
            if not bindings:
                return
            for binding in bindings:
                if binding.public_token:
                    tokens.append(binding.public_token)
                asset_ids.append(binding.asset_id)
            # Revoke physical objects BEFORE marking bindings revoked so retries
            # remain idempotent if a store call fails.
            stores = self._blobs.all_configured_stores()
            for token in tokens:
                for store in stores:
                    await store.revoke_public_prefix(token)
            for binding in bindings:
                binding.status = AssetBindingStatus.REVOKED
                binding.deleted_at = now
            await db.flush()
            if schedule_blob_gc and asset_ids:
                gc_targets = await release_unreferenced_assets(db, asset_ids)
            await db.commit()
        if schedule_blob_gc and gc_targets:
            self.schedule_gc_blobs(gc_targets)

    async def clean_session_media_files(self, session_id: uuid.UUID) -> None:
        """DeletionCoordinator step 2: cancel jobs, wipe uploads, release bindings."""
        await self.cancel_session_processing(str(session_id))
        await asyncio.to_thread(remove_session_uploads_dir_sync, session_id)
        now = utc_now()
        gc_targets: list[BlobGcTarget] = []
        async with self._db() as db:
            await acquire_session_media_advisory_lock(db, session_id)
            uploads = (
                await db.scalars(
                    select(MediaUpload).where(
                        MediaUpload.session_id == session_id,
                        MediaUpload.status == MediaUploadStatus.OPEN,
                    ),
                )
            ).all()
            bindings = (
                await db.scalars(
                    select(AssetBinding).where(AssetBinding.session_id == session_id),
                )
            ).all()
            if not uploads and not bindings:
                return
            for upload in uploads:
                upload.status = MediaUploadStatus.ABORTED
                upload.updated_at = now
            asset_ids: list[uuid.UUID] = []
            for binding in bindings:
                asset_ids.append(binding.asset_id)
                if binding.status in {
                    AssetBindingStatus.ACTIVE,
                    AssetBindingStatus.STAGING,
                }:
                    binding.status = (
                        AssetBindingStatus.DELETED
                        if binding.scope == AssetBindingScope.SESSION_DRAFT
                        else AssetBindingStatus.REVOKED
                    )
                    binding.deleted_at = now
            await db.flush()
            if asset_ids:
                gc_targets = await release_unreferenced_assets(db, asset_ids)
            await db.commit()
        if gc_targets:
            await gc_physical_blobs(
                self._blobs,
                gc_targets,
                get_session_factory=self._get_session_factory,
            )

    async def finalize_session_media_delete(
        self,
        db: AsyncSession,
        session_id: uuid.UUID,
    ) -> list[BlobGcTarget]:
        """Final DELETE transaction hook: remove bindings/uploads and orphan assets."""
        asset_ids = list(
            (
                await db.scalars(
                    select(AssetBinding.asset_id)
                    .where(AssetBinding.session_id == session_id)
                    .distinct(),
                )
            ).all(),
        )
        await db.execute(
            sa_delete(MediaUpload).where(MediaUpload.session_id == session_id),
        )
        await db.execute(
            sa_delete(AssetBinding).where(AssetBinding.session_id == session_id),
        )
        await db.flush()
        if not asset_ids:
            return []
        return await release_unreferenced_assets(
            db,
            asset_ids,
            delete_orphan_asset_rows=True,
        )

    def schedule_gc_blobs(self, targets: Sequence[BlobGcTarget]) -> None:
        """Schedule post-commit physical blob GC without blocking response."""
        if not targets:
            return
        copied = list(targets)
        task = asyncio.create_task(
            gc_physical_blobs(
                self._blobs,
                copied,
                get_session_factory=self._get_session_factory,
            ),
            name="media-blob-gc",
        )
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def cancel_asset_processing(self, asset_id: str) -> None:
        """Cancel and suppress an in-flight background job for one asset."""
        self._cancelled_assets.add(asset_id)
        task = self._asset_tasks.get(asset_id)
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def cancel_session_processing(self, session_id: str) -> None:
        """Cancel and suppress all in-flight background jobs for one session."""
        self._suppressed_sessions.add(session_id)
        asset_ids = list(self._session_assets.get(session_id, ()))
        tasks = [
            self._asset_tasks[aid]
            for aid in asset_ids
            if aid in self._asset_tasks and not self._asset_tasks[aid].done()
        ]
        for aid in asset_ids:
            self._cancelled_assets.add(aid)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def forget_session(self, session_id: str) -> None:
        """Release in-memory suppression state after final session deletion."""
        self._suppressed_sessions.discard(session_id)
        self._session_assets.pop(session_id, None)

    async def shutdown(self) -> None:
        """Cancel active media processing and GC tasks on application shutdown."""
        tasks = [
            *[t for t in self._asset_tasks.values() if not t.done()],
            *[t for t in self._bg_tasks if not t.done()],
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._asset_tasks.clear()
        self._session_assets.clear()
        self._bg_tasks.clear()


def _raise_range_not_satisfiable(total_size: int) -> None:
    raise ApiError(
        416,
        ErrorCode.RANGE_NOT_SATISFIABLE,
        "Requested byte range is not satisfiable.",
        headers={
            "Content-Range": f"bytes */{total_size}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


def _resolve_requested_range(
    *,
    total_size: int,
    range_header: str | None,
    range_headers: Sequence[str] | None,
) -> tuple[int, int, bool]:
    """Validate single RFC 9110 Range header, rejecting duplicates and empty values."""
    if range_headers is not None:
        if len(range_headers) == 0:
            return 0, max(0, total_size - 1), False
        if len(range_headers) > 1:
            _raise_range_not_satisfiable(total_size)
        raw_range = range_headers[0]
    elif range_header is None:
        return 0, max(0, total_size - 1), False
    else:
        raw_range = range_header
    if not raw_range.strip():
        _raise_range_not_satisfiable(total_size)
    try:
        start, end = parse_http_range(raw_range, total_size)
    except RangeNotSatisfiableError:
        _raise_range_not_satisfiable(total_size)
    return start, end, True


def _parse_part_no(raw: str, max_parts: int) -> int:
    if not raw or not raw.isascii() or not raw.isdigit():
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "part_no must be a positive integer.",
        )
    part_no = int(raw)
    if part_no < 1 or part_no > max_parts:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"part_no must be between 1 and {max_parts}.",
        )
    return part_no


def _parse_optional_content_length(raw: str | None) -> int | None:
    if raw is None:
        return None
    stripped = raw.strip()
    if not stripped or not stripped.isascii() or not stripped.isdigit():
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Invalid Content-Length header.",
        )
    value = int(stripped)
    if value == 0:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Upload part body must not be empty.",
        )
    return value


def _sum_other_parts_bytes(
    parts_map: dict[str, Any],
    *,
    exclude_part_no: int,
) -> int:
    total = 0
    exclude_key = str(exclude_part_no)
    for key, meta in parts_map.items():
        if key == exclude_key:
            continue
        if isinstance(meta, dict):
            size = meta.get("size_bytes")
            if isinstance(size, int) and size > 0:
                total += size
    return total


def _write_all_fd(fd: int, data: bytes) -> None:
    view = memoryview(data)
    written = 0
    while written < len(view):
        written += os.write(fd, view[written:])


def _parse_complete_parts(raw: object) -> list[tuple[int, str | None]] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "parts must be an array of part descriptors.",
        )
    parsed: list[tuple[int, str | None]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Each parts entry must be an object.",
            )
        part_no = entry.get("part_no")
        if isinstance(part_no, bool) or not isinstance(part_no, int) or part_no < 1:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Each part_no must be a positive integer.",
            )
        sha = validate_sha256_optional(entry.get("sha256"), field_name="parts.sha256")
        parsed.append((part_no, sha))
    return parsed


def _validate_contiguous_parts(  # noqa: C901
    *,
    persisted_parts: dict[str, Any],
    declared_size_bytes: int,
    body_parts: list[tuple[int, str | None]] | None,
) -> int:
    if not persisted_parts:
        raise ApiError(
            409,
            ErrorCode.UPLOAD_INCOMPLETE,
            "No upload parts have been received.",
        )
    persisted_indices: dict[int, tuple[int, str]] = {}
    for key, meta in persisted_parts.items():
        if not key.isascii() or not key.isdigit() or not isinstance(meta, dict):
            raise ApiError(
                409,
                ErrorCode.UPLOAD_INCOMPLETE,
                "Upload parts metadata is incomplete.",
            )
        idx = int(key)
        size = meta.get("size_bytes")
        sha = meta.get("sha256")
        if not isinstance(size, int) or size < 1 or not isinstance(sha, str):
            raise ApiError(
                409,
                ErrorCode.UPLOAD_INCOMPLETE,
                "Upload parts metadata is incomplete.",
            )
        persisted_indices[idx] = (size, sha)

    expected_count = (
        len(body_parts) if body_parts is not None else len(persisted_indices)
    )
    if expected_count < 1 or set(persisted_indices.keys()) != set(
        range(1, expected_count + 1),
    ):
        raise ApiError(
            409,
            ErrorCode.UPLOAD_INCOMPLETE,
            "Upload parts must form a contiguous 1..N sequence.",
        )

    if body_parts is not None:
        seen: set[int] = set()
        for part_no, expected_sha in body_parts:
            if part_no in seen or part_no not in persisted_indices:
                raise ApiError(
                    409,
                    ErrorCode.UPLOAD_INCOMPLETE,
                    "Submitted parts do not match uploaded parts.",
                )
            seen.add(part_no)
            if (
                expected_sha is not None
                and persisted_indices[part_no][1] != expected_sha
            ):
                raise ApiError(
                    409,
                    ErrorCode.UPLOAD_INCOMPLETE,
                    "Submitted part SHA-256 does not match uploaded part.",
                )
        if seen != set(persisted_indices.keys()):
            raise ApiError(
                409,
                ErrorCode.UPLOAD_INCOMPLETE,
                "Submitted parts do not match uploaded parts.",
            )

    total_size = sum(size for size, _ in persisted_indices.values())
    if total_size != declared_size_bytes:
        raise ApiError(
            409,
            ErrorCode.UPLOAD_INCOMPLETE,
            "Total uploaded bytes do not match declared file size.",
        )
    return expected_count


def _run_media_processor(
    assembled_path: Path,
    *,
    kind: MediaAssetKind,
    declared_mime: str,
    work_dir: Path,
) -> ProcessedMediaResult:
    if kind == MediaAssetKind.IMAGE:
        return process_image_file(
            assembled_path,
            declared_mime=declared_mime,
            work_dir=work_dir,
        )
    return process_video_file(
        assembled_path,
        declared_mime=declared_mime,
        work_dir=work_dir,
    )


def _content_disposition_name(
    original_filename: str,
    variant_name: MediaVariantName,
    mime_type: str,
) -> str:
    ext = {
        "image/jpeg": "jpg",
        "image/png": "png",
        "image/webp": "webp",
        "image/gif": "gif",
        "video/mp4": "mp4",
    }.get(mime_type, "bin")
    stem = (
        original_filename.rsplit(".", 1)[0]
        if "." in original_filename
        else original_filename
    )
    safe_stem = sanitize_disposition_filename(stem, fallback="asset")
    if variant_name == MediaVariantName.SOURCE:
        return f"{safe_stem}.{ext}"
    return f"{safe_stem}-{variant_name.value}.{ext}"
