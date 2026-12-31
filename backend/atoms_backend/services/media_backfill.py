"""Zero-downtime BlobStore backfill (local_fs <-> aliyun_oss) and reconciliation."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.models.media_model import (
    AssetBinding,
    AssetBindingScope,
    AssetBindingStatus,
    MediaBlob,
    MediaStorageBackend,
    MediaVariant,
    MediaVariantName,
)
from atoms_backend.services.media_storage import (
    BlobStore,
    BlobStoreRouter,
    LocalFSBlobStore,
    S3CompatibleBlobStore,
    StoredBlobRef,
)

MIME_TO_PUBLIC_EXT: dict[str, str] = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
    "video/mp4": "mp4",
}


def public_variant_filename(
    variant_name: MediaVariantName,
    mime_type: str,
) -> str | None:
    """Return the canonical published filename for a variant, or None if internal."""
    if variant_name == MediaVariantName.AGENT_PREVIEW:
        return None
    ext = MIME_TO_PUBLIC_EXT.get(mime_type)
    if ext is None:
        return None
    return f"{variant_name.value}.{ext}"


@dataclass(slots=True)
class BackfillReport:
    """Summary of one idempotent BlobStore migration backfill run."""

    migrated_blobs: int = 0
    skipped_blobs: int = 0
    synced_public_objects: int = 0
    errors: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ReconcileReport:
    """Summary of DB <-> physical BlobStore integrity verification."""

    checked_blobs: int = 0
    missing_in_storage: list[str] = field(default_factory=list)
    orphan_in_storage: list[str] = field(default_factory=list)
    zero_refcount_blobs: list[str] = field(default_factory=list)
    deleted_orphans: int = 0


async def backfill_blobs(
    db: AsyncSession,
    router: BlobStoreRouter,
    *,
    target_backend: MediaStorageBackend,
    verify_sha256: bool = True,
    sync_active_published: bool = True,
) -> BackfillReport:
    """Copy blobs on another backend to ``target_backend`` with SHA-256 verification.

    Updates each ``media_blobs`` row atomically only after the target write and
    digest verification succeed, so dual-read remains consistent throughout.
    """
    report = BackfillReport()
    target_store = router.store_for(target_backend)

    rows = (
        await db.scalars(
            select(MediaBlob).order_by(MediaBlob.created_at.asc(), MediaBlob.id.asc()),
        )
    ).all()
    for blob in rows:
        if blob.storage_backend == target_backend:
            report.skipped_blobs += 1
            continue
        source_store = router.store_for(blob.storage_backend)
        try:
            stored = await _copy_single_blob(
                source_store=source_store,
                target_store=target_store,
                blob=blob,
                verify_sha256=verify_sha256,
            )
            blob.storage_backend = stored.storage_backend
            blob.storage_key = stored.storage_key
            await db.commit()
            report.migrated_blobs += 1
        except Exception as exc:
            await db.rollback()
            report.errors.append(f"blob {blob.id}: {exc}")

    if sync_active_published:
        await _sync_active_published_objects(db, router, target_backend, report)

    return report


def _write_all_fd(fd: int, data: bytes) -> None:
    """Write all bytes to a file descriptor, handling POSIX short writes."""
    view = memoryview(data)
    written = 0
    while written < len(view):
        written += os.write(fd, view[written:])


async def _copy_single_blob(
    *,
    source_store: BlobStore,
    target_store: BlobStore,
    blob: MediaBlob,
    verify_sha256: bool,
) -> StoredBlobRef:
    """Stream one blob through a secure temp file, verify SHA-256, and upload."""
    tmp_fd, tmp_name = tempfile.mkstemp(prefix="atoms-backfill-")
    tmp_path = Path(tmp_name)
    hasher = hashlib.sha256()
    size_bytes = 0
    try:
        try:
            async for chunk in source_store.open_private_stream(blob.storage_key):
                hasher.update(chunk)
                size_bytes += len(chunk)
                await asyncio.to_thread(_write_all_fd, tmp_fd, chunk)
        finally:
            with contextlib.suppress(OSError):
                await asyncio.to_thread(os.close, tmp_fd)
        digest = hasher.hexdigest()
        if verify_sha256 and digest != blob.sha256:
            raise ValueError(
                f"SHA-256 mismatch during backfill for blob {blob.id}.",
            )
        return await target_store.put_private_blob(
            sha256=blob.sha256,
            source_path=tmp_path,
            mime_type=blob.mime_type,
            size_bytes=size_bytes,
        )
    finally:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)


async def _sync_active_published_objects(
    db: AsyncSession,
    router: BlobStoreRouter,
    target_backend: MediaStorageBackend,
    report: BackfillReport,
) -> None:
    """Ensure active ``published_snapshot`` bindings exist on ``target_backend``."""
    target_store = router.store_for(target_backend)
    bindings = (
        await db.scalars(
            select(AssetBinding).where(
                AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                AssetBinding.status == AssetBindingStatus.ACTIVE,
                AssetBinding.public_token.is_not(None),
            ),
        )
    ).all()
    for binding in bindings:
        if binding.public_token is None:
            continue
        variants = (
            await db.scalars(
                select(MediaVariant).where(MediaVariant.asset_id == binding.asset_id),
            )
        ).all()
        for variant in variants:
            filename = public_variant_filename(variant.variant_name, variant.mime_type)
            if filename is None:
                continue
            blob = await db.get(MediaBlob, variant.blob_id)
            if blob is None:
                continue
            source_store = router.store_for(blob.storage_backend)
            try:
                await target_store.publish_public_object(
                    private_key=blob.storage_key,
                    public_token=binding.public_token,
                    filename=filename,
                    mime_type=variant.mime_type,
                    source_store=source_store,
                )
                report.synced_public_objects += 1
            except Exception as exc:
                report.errors.append(
                    f"public {binding.public_token}/{filename}: {exc}",
                )


async def reconcile_storage(
    db: AsyncSession,
    router: BlobStoreRouter,
    *,
    delete_orphans: bool = False,
) -> ReconcileReport:
    """Compare DB ``media_blobs`` rows against physical objects in storage."""
    report = ReconcileReport()
    blobs = (await db.scalars(select(MediaBlob))).all()
    known_by_backend: dict[MediaStorageBackend, set[str]] = {
        MediaStorageBackend.LOCAL_FS: set(),
        MediaStorageBackend.ALIYUN_OSS: set(),
    }
    for blob in blobs:
        report.checked_blobs += 1
        known_by_backend[blob.storage_backend].add(blob.storage_key)
        if blob.ref_count == 0:
            report.zero_refcount_blobs.append(str(blob.id))
        store = router.store_for(blob.storage_backend)
        if not await store.blob_exists(blob.storage_key):
            report.missing_in_storage.append(blob.storage_key)

    for store in router.all_configured_stores():
        physical_keys: list[str] = []
        if isinstance(store, LocalFSBlobStore):
            physical_keys = await asyncio.to_thread(store.list_private_keys)
        elif isinstance(store, S3CompatibleBlobStore):
            prefix = f"{store._private_prefix}/blobs/sha256/"  # noqa: SLF001
            physical_keys = await store.list_prefix_keys(prefix)
        known = known_by_backend[store.backend]
        for key in physical_keys:
            if key not in known:
                report.orphan_in_storage.append(key)
                if delete_orphans:
                    await store.delete_private_blob(key)
                    report.deleted_orphans += 1
    return report
