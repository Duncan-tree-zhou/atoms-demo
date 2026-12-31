"""Database refcounting, blob deduplication, and garbage collection helpers."""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy import delete as sa_delete
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.models.media_model import (
    AssetBinding,
    AssetBindingStatus,
    MediaAsset,
    MediaAssetStatus,
    MediaBlob,
    MediaStorageBackend,
    MediaVariant,
)
from atoms_backend.services.media_storage import BlobStoreRouter, StoredBlobRef
from atoms_backend.time_utils import utc_now

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BlobGcTarget:
    """One unreferenced physical blob queued for storage deletion after commit."""

    storage_backend: MediaStorageBackend
    storage_key: str


async def upsert_media_blob(
    db: AsyncSession,
    *,
    blob_ref: StoredBlobRef,
    mime_type: str,
) -> MediaBlob:
    """Insert or deduplicate a ``media_blobs`` row and increment ``ref_count``."""
    stmt = (
        pg_insert(MediaBlob)
        .values(
            id=uuid.uuid4(),
            sha256=blob_ref.sha256,
            size_bytes=blob_ref.size_bytes,
            mime_type=mime_type,
            storage_backend=blob_ref.storage_backend,
            storage_key=blob_ref.storage_key,
            ref_count=1,
            created_at=utc_now(),
        )
        .on_conflict_do_update(
            index_elements=[MediaBlob.sha256],
            set_={"ref_count": MediaBlob.ref_count + 1},
        )
        .returning(MediaBlob.id)
    )
    blob_id = await db.scalar(stmt)
    if blob_id is None:
        raise RuntimeError("Failed to upsert media blob row.")
    blob = await db.get(MediaBlob, blob_id)
    if blob is None:
        raise RuntimeError("Upserted media blob row disappeared.")
    return blob


async def decrement_blob_refcounts(
    db: AsyncSession,
    blob_counts: Counter[uuid.UUID],
) -> list[BlobGcTarget]:
    """Decrement ``media_blobs.ref_count`` safely and return zero-refcount targets.

    Rows reaching ``ref_count == 0`` with zero remaining ``media_variants``
    references are deleted from ``media_blobs`` inside the caller's transaction
    so physical deletion can proceed safely after commit.
    """
    if not blob_counts:
        return []
    targets: list[BlobGcTarget] = []
    # Lock in deterministic UUID order to avoid deadlocks.
    for blob_id in sorted(blob_counts.keys()):
        delta = blob_counts[blob_id]
        blob = await db.scalar(
            select(MediaBlob).where(MediaBlob.id == blob_id).with_for_update(),
        )
        if blob is None:
            continue
        blob.ref_count = max(0, int(blob.ref_count) - delta)
        if blob.ref_count == 0:
            remaining = await db.scalar(
                select(func.count())
                .select_from(MediaVariant)
                .where(MediaVariant.blob_id == blob_id),
            )
            if not remaining:
                targets.append(
                    BlobGcTarget(
                        storage_backend=blob.storage_backend,
                        storage_key=blob.storage_key,
                    ),
                )
                await db.delete(blob)
    return targets


async def release_unreferenced_assets(
    db: AsyncSession,
    asset_ids: Sequence[uuid.UUID],
    *,
    delete_orphan_asset_rows: bool = False,
) -> list[BlobGcTarget]:
    """Release variants and blob refcounts for assets with no live bindings.

    An asset is live if it still has any ``asset_bindings`` row with status
    ``active`` or ``staging`` (draft or published). Unreferenced assets have
    their ``media_variants`` removed, ``media_blobs.ref_count`` decremented,
    and status set to ``deleted`` (or deleted entirely when
    ``delete_orphan_asset_rows`` is True and zero bindings remain).
    """
    unique_ids = sorted(set(asset_ids))
    if not unique_ids:
        return []

    live_rows = (
        await db.scalars(
            select(AssetBinding.asset_id)
            .where(
                AssetBinding.asset_id.in_(unique_ids),
                AssetBinding.status.in_(
                    (AssetBindingStatus.ACTIVE, AssetBindingStatus.STAGING),
                ),
            )
            .distinct(),
        )
    ).all()
    live_set = set(live_rows)
    releasable = [aid for aid in unique_ids if aid not in live_set]
    if not releasable:
        return []

    variants = (
        await db.scalars(
            select(MediaVariant).where(MediaVariant.asset_id.in_(releasable)),
        )
    ).all()
    blob_counts: Counter[uuid.UUID] = Counter(v.blob_id for v in variants)
    if variants:
        await db.execute(
            sa_delete(MediaVariant).where(MediaVariant.asset_id.in_(releasable)),
        )
        await db.flush()

    now = utc_now()
    for asset_id in releasable:
        asset = await db.get(MediaAsset, asset_id)
        if asset is None:
            continue
        if delete_orphan_asset_rows:
            any_binding = await db.scalar(
                select(func.count())
                .select_from(AssetBinding)
                .where(AssetBinding.asset_id == asset_id),
            )
            if not any_binding:
                await db.delete(asset)
                continue
        asset.status = MediaAssetStatus.DELETED
        asset.size_bytes = 0
        asset.updated_at = now

    await db.flush()
    return await decrement_blob_refcounts(db, blob_counts)


async def gc_physical_blobs(
    blob_router: BlobStoreRouter,
    targets: Sequence[BlobGcTarget],
) -> None:
    """Best-effort remove unreferenced physical blobs after DB commit."""
    for target in targets:
        try:
            store = blob_router.store_for(target.storage_backend)
            await store.delete_private_blob(target.storage_key)
        except Exception:
            logger.warning(
                "Could not delete unreferenced media blob key=%s backend=%s",
                target.storage_key,
                target.storage_backend.value,
            )


async def acquire_session_media_advisory_lock(
    db: AsyncSession,
    session_id: uuid.UUID,
) -> None:
    """Acquire a transaction-scoped PG advisory lock keyed on ``session_id``."""
    # Derive a signed 64-bit integer from the session UUID mixed with a fixed tag.
    lock_key = (session_id.int ^ 0x4D454449415F5155) & 0x7FFFFFFFFFFFFFFF
    await db.execute(
        sa.text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": lock_key},
    )
