"""Alembic migration tests for custom session media assets (issue #181)."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from tests.test_deletion import (
    _create_scratch_database,
    _drop_scratch_database,
    _run_alembic,
    _scratch_db_url,
)

PREVIOUS_HEAD_REVISION = "a3c9e5f7b2d4"
NEW_HEAD_REVISION = "c8e2a4f1b6d9"
RBAC_HEAD_REVISION = "e4a7c9d2f1b8"
INVITE_HEAD_REVISION = "f9c3b1e5a8d2"
LATEST_HEAD_REVISION = "a7d4e8c2b9f1"


async def _execute(engine_url: str, statement: str, params: dict[str, Any]) -> None:
    engine = create_async_engine(engine_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(statement), params)
    finally:
        await engine.dispose()


async def _fails_integrity(
    engine_url: str,
    statement: str,
    params: dict[str, Any],
) -> bool:
    engine = create_async_engine(engine_url)
    try:
        try:
            async with engine.begin() as conn:
                await conn.execute(text(statement), params)
        except IntegrityError:
            return True
        return False
    finally:
        await engine.dispose()


async def _scalar(engine_url: str, statement: str, params: dict[str, Any]) -> Any:
    engine = create_async_engine(engine_url)
    try:
        async with engine.connect() as conn:
            return await conn.scalar(text(statement), params)
    finally:
        await engine.dispose()


async def _table_exists(engine_url: str, table: str) -> bool:
    result = await _scalar(
        engine_url,
        "SELECT to_regclass(:name) IS NOT NULL",
        {"name": table},
    )
    return bool(result)


def test_media_migration_single_head_directly_after_a3c9() -> None:
    """There is exactly one Alembic head and it chains directly after a3c9e5f7b2d4."""
    heads = _run_alembic("atoms_unused_heads_181", "heads")
    assert heads.returncode == 0, heads.stderr
    lines = [line for line in heads.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    assert LATEST_HEAD_REVISION in lines[0]
    history = _run_alembic("atoms_unused_heads_181", "history")
    assert history.returncode == 0, history.stderr
    assert f"{PREVIOUS_HEAD_REVISION} -> {NEW_HEAD_REVISION}" in history.stdout
    assert f"{NEW_HEAD_REVISION} -> {RBAC_HEAD_REVISION}" in history.stdout
    assert f"{RBAC_HEAD_REVISION} -> {INVITE_HEAD_REVISION}" in history.stdout
    assert f"{INVITE_HEAD_REVISION} -> {LATEST_HEAD_REVISION}" in history.stdout


def test_media_migration_upgrade_downgrade_and_constraints() -> None:
    """Upgrade creates 5 tables + constraints; downgrade drops only them."""
    db_name = "atoms_media_migration_181_roundtrip"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    session_id = str(uuid.uuid4())
    blob_id = str(uuid.uuid4())
    asset_id = str(uuid.uuid4())
    variant_id = str(uuid.uuid4())
    binding_id = str(uuid.uuid4())
    upload_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    media_tables = (
        "media_blobs",
        "media_assets",
        "media_variants",
        "asset_bindings",
        "media_uploads",
    )
    try:
        baseline = _run_alembic(db_name, "upgrade", PREVIOUS_HEAD_REVISION)
        assert baseline.returncode == 0, baseline.stderr
        for table in media_tables:
            assert not asyncio.run(_table_exists(url, table))

        asyncio.run(
            _execute(
                url,
                "INSERT INTO sessions (id, title, status, created_at, updated_at) "
                "VALUES (:id, 'Existing', 'idle', :now, :now)",
                {"id": session_id, "now": now},
            ),
        )

        upgrade = _run_alembic(db_name, "upgrade", NEW_HEAD_REVISION)
        assert upgrade.returncode == 0, upgrade.stderr
        assert NEW_HEAD_REVISION in _run_alembic(db_name, "current").stdout
        for table in media_tables:
            assert asyncio.run(_table_exists(url, table))

        # Seed rows and verify unique constraints + FKs.
        sha = "a" * 64
        asyncio.run(
            _execute(
                url,
                "INSERT INTO media_blobs "
                "(id, sha256, size_bytes, mime_type, storage_backend, storage_key, "
                "ref_count, created_at) "
                "VALUES (:id, :sha, 1024, 'image/jpeg', 'local_fs', :key, 1, :now)",
                {
                    "id": blob_id,
                    "sha": sha,
                    "key": f"sha256/aa/aa/{sha}",
                    "now": now,
                },
            ),
        )
        # Duplicate sha256 fails unique constraint.
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO media_blobs "
                "(id, sha256, size_bytes, mime_type, storage_backend, storage_key, "
                "ref_count, created_at) "
                "VALUES (:id, :sha, 1024, 'image/jpeg', 'local_fs', 'x', 1, :now)",
                {"id": str(uuid.uuid4()), "sha": sha, "now": now},
            ),
        )

        asyncio.run(
            _execute(
                url,
                "INSERT INTO media_assets "
                "(id, kind, status, display_name, original_filename, mime_type, "
                "size_bytes, created_at, updated_at) "
                "VALUES (:id, 'image', 'ready', 'Hero', 'hero.jpg', 'image/jpeg', "
                "1024, :now, :now)",
                {"id": asset_id, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO media_variants "
                "(id, asset_id, blob_id, variant_name, mime_type, size_bytes, "
                "width, height, created_at) "
                "VALUES (:id, :aid, :bid, 'source', 'image/jpeg', 1024, "
                "100, 100, :now)",
                {"id": variant_id, "aid": asset_id, "bid": blob_id, "now": now},
            ),
        )
        # ON DELETE RESTRICT prevents deleting a referenced media_blob.
        assert asyncio.run(
            _fails_integrity(
                url,
                "DELETE FROM media_blobs WHERE id = :bid",
                {"bid": blob_id},
            ),
        )
        # Duplicate (asset_id, variant_name) fails unique constraint.
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO media_variants "
                "(id, asset_id, blob_id, variant_name, mime_type, size_bytes, "
                "created_at) "
                "VALUES (:id, :aid, :bid, 'source', 'image/jpeg', 1024, :now)",
                {
                    "id": str(uuid.uuid4()),
                    "aid": asset_id,
                    "bid": blob_id,
                    "now": now,
                },
            ),
        )

        asyncio.run(
            _execute(
                url,
                "INSERT INTO asset_bindings "
                "(id, asset_id, session_id, scope, status, created_at) "
                "VALUES (:id, :aid, :sid, 'session_draft', 'active', :now)",
                {"id": binding_id, "aid": asset_id, "sid": session_id, "now": now},
            ),
        )
        # Partial unique index prevents duplicate active draft binding.
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO asset_bindings "
                "(id, asset_id, session_id, scope, status, created_at) "
                "VALUES (:id, :aid, :sid, 'session_draft', 'active', :now)",
                {
                    "id": str(uuid.uuid4()),
                    "aid": asset_id,
                    "sid": session_id,
                    "now": now,
                },
            ),
        )
        # Published staging + active bindings with distinct tokens succeed.
        asyncio.run(
            _execute(
                url,
                "INSERT INTO asset_bindings "
                "(id, asset_id, session_id, scope, publish_version, public_token, "
                "status, created_at) "
                "VALUES (:id, :aid, :sid, 'published_snapshot', '20261230T100000Z', "
                ":tok, 'staging', :now)",
                {
                    "id": str(uuid.uuid4()),
                    "aid": asset_id,
                    "sid": session_id,
                    "tok": "Tok1234567890123456789012",
                    "now": now,
                },
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO media_uploads "
                "(upload_id, session_id, asset_id, declared_size_bytes, declared_mime, "
                "part_size_bytes, max_parts, status, expires_at, created_at, "
                "updated_at) "
                "VALUES (:uid, :sid, :aid, 1024, 'image/jpeg', 4194304, 1, 'open', "
                ":now, :now, :now)",
                {"uid": upload_id, "sid": session_id, "aid": asset_id, "now": now},
            ),
        )

        # Downgrade drops only media tables & enums, preserving sessions.
        down = _run_alembic(db_name, "downgrade", "-1")
        assert down.returncode == 0, down.stderr
        assert PREVIOUS_HEAD_REVISION in _run_alembic(db_name, "current").stdout
        for table in media_tables:
            assert not asyncio.run(_table_exists(url, table))
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT count(*) FROM sessions WHERE id = :sid",
                    {"sid": session_id},
                ),
            )
            == 1
        )

        # Re-upgrade cleanly recreates everything.
        reup = _run_alembic(db_name, "upgrade", NEW_HEAD_REVISION)
        assert reup.returncode == 0, reup.stderr
        for table in media_tables:
            assert asyncio.run(_table_exists(url, table))
    finally:
        _drop_scratch_database(db_name)
