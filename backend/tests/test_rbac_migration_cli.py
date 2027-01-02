"""Alembic RBAC migration (e4a7c9d2f1b8) and management CLI tests (issue #199)."""

from __future__ import annotations

import asyncio
import io
import json
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from redis.asyncio import ConnectionPool, Redis
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    async_sessionmaker,
    create_async_engine,
)

from atoms_backend import cli as cli_module
from atoms_backend.constants import UNINITIALIZED_PASSWORD_HASH_SENTINEL
from atoms_backend.db.models.media_model import (
    AssetBinding,
    AssetBindingScope,
    AssetBindingStatus,
    MediaAsset,
    MediaAssetKind,
    MediaAssetStatus,
)
from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.db.models.user_model import User, UserRole
from atoms_backend.services.auth import (
    user_state_redis_key,
    verify_user_password,
)
from atoms_backend.settings import settings
from atoms_backend.time_utils import utc_now
from tests.auth_helpers import create_committed_user
from tests.test_deletion import (
    _create_scratch_database,
    _drop_scratch_database,
    _run_alembic,
    _scratch_db_url,
)
from tests.ws_helpers import prepare_test_database

PREVIOUS_HEAD_REVISION = "c8e2a4f1b6d9"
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


async def _scalar(engine_url: str, statement: str, params: dict[str, Any]) -> Any:
    engine = create_async_engine(engine_url)
    try:
        async with engine.connect() as conn:
            return await conn.scalar(text(statement), params)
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


def test_rbac_migration_single_head_chained_after_c8e2() -> None:
    """Exactly one Alembic head exists and chains directly after c8e2a4f1b6d9."""
    heads = _run_alembic("atoms_unused_heads_199", "heads")
    assert heads.returncode == 0, heads.stderr
    lines = [line for line in heads.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    assert LATEST_HEAD_REVISION in lines[0]

    history = _run_alembic("atoms_unused_heads_199", "history")
    assert history.returncode == 0, history.stderr
    assert f"{PREVIOUS_HEAD_REVISION} -> {RBAC_HEAD_REVISION}" in history.stdout
    assert f"{RBAC_HEAD_REVISION} -> {INVITE_HEAD_REVISION}" in history.stdout
    assert f"{INVITE_HEAD_REVISION} -> {LATEST_HEAD_REVISION}" in history.stdout


def test_rbac_migration_empty_db_enforces_not_null_with_zero_seeded_users() -> None:
    """Empty DB upgrade creates users/columns/constraints and seeds 0 accounts."""
    db_name = "atoms_rbac_migration_199_empty"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    now = datetime.now(UTC)
    try:
        up = _run_alembic(db_name, "upgrade", RBAC_HEAD_REVISION)
        assert up.returncode == 0, up.stderr
        assert RBAC_HEAD_REVISION in _run_alembic(db_name, "current").stdout

        # Zero accounts seeded on an empty database.
        assert asyncio.run(_scalar(url, "SELECT count(*) FROM users", {})) == 0

        # NOT NULL enforced on sessions.owner_id and media_assets.owner_id.
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO sessions (id, title, status, created_at, updated_at) "
                "VALUES (:id, 'NoOwner', 'idle', :now, :now)",
                {"id": str(uuid.uuid4()), "now": now},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO media_assets (id, kind, status, display_name, "
                "original_filename, mime_type, size_bytes, created_at, updated_at) "
                "VALUES (:id, 'image', 'ready', 'X', 'x.jpg', 'image/jpeg', 1, "
                ":now, :now)",
                {"id": str(uuid.uuid4()), "now": now},
            ),
        )

        # CHECK constraints on users.max_retained_sessions and auth_version.
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO users (id, username, password_hash, "
                "max_retained_sessions) VALUES (:id, 'bad-max', 'x', 0)",
                {"id": str(uuid.uuid4())},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO users (id, username, password_hash, "
                "max_retained_sessions) VALUES (:id, 'bad-max2', 'x', 101)",
                {"id": str(uuid.uuid4())},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO users (id, username, password_hash, auth_version) "
                "VALUES (:id, 'bad-ver', 'x', 0)",
                {"id": str(uuid.uuid4())},
            ),
        )

        # Downgrade to c8e2a4f1b6d9 drops users table, enum, and owner_id columns.
        down = _run_alembic(db_name, "downgrade", "-1")
        assert down.returncode == 0, down.stderr
        assert PREVIOUS_HEAD_REVISION in _run_alembic(db_name, "current").stdout
        assert (
            asyncio.run(
                _scalar(url, "SELECT to_regclass('users') IS NOT NULL", {}),
            )
            is False
        )
        # Re-upgrade cleanly succeeds.
        reup = _run_alembic(db_name, "upgrade", RBAC_HEAD_REVISION)
        assert reup.returncode == 0, reup.stderr
        assert RBAC_HEAD_REVISION in _run_alembic(db_name, "current").stdout
    finally:
        _drop_scratch_database(db_name)


def test_rbac_migration_prepopulated_db_backfills_locked_tester_sentinel() -> None:
    """Pre-RBAC rows backfill to locked sentinel 'tester' with zero real secrets."""
    db_name = "atoms_rbac_migration_199_prepop"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    session_id = str(uuid.uuid4())
    asset_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    try:
        base = _run_alembic(db_name, "upgrade", PREVIOUS_HEAD_REVISION)
        assert base.returncode == 0, base.stderr

        asyncio.run(
            _execute(
                url,
                "INSERT INTO sessions (id, title, status, created_at, updated_at) "
                "VALUES (:sid, 'Pre-RBAC Session', 'idle', :now, :now)",
                {"sid": session_id, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO media_assets (id, kind, status, display_name, "
                "original_filename, mime_type, size_bytes, created_at, updated_at) "
                "VALUES (:aid, 'image', 'ready', 'Pre-RBAC Img', 'img.jpg', "
                "'image/jpeg', 128, :now, :now)",
                {"aid": asset_id, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO asset_bindings "
                "(id, asset_id, session_id, scope, status, created_at) "
                "VALUES (:bid, :aid, :sid, 'session_draft', 'active', :now)",
                {
                    "bid": str(uuid.uuid4()),
                    "aid": asset_id,
                    "sid": session_id,
                    "now": now,
                },
            ),
        )

        up = _run_alembic(db_name, "upgrade", RBAC_HEAD_REVISION)
        assert up.returncode == 0, up.stderr

        # Locked sentinel tester row created with zero real passwords/hashes.
        tester_id = asyncio.run(
            _scalar(
                url,
                "SELECT id FROM users WHERE username = 'tester'",
                {},
            ),
        )
        assert tester_id is not None
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT is_active FROM users WHERE id = :tid",
                    {"tid": tester_id},
                ),
            )
            is False
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT role::text FROM users WHERE id = :tid",
                    {"tid": tester_id},
                ),
            )
            == "user"
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT password_hash FROM users WHERE id = :tid",
                    {"tid": tester_id},
                ),
            )
            == UNINITIALIZED_PASSWORD_HASH_SENTINEL
        )

        # Existing sessions and media_assets backfilled to tester_id.
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT owner_id FROM sessions WHERE id = :sid",
                    {"sid": session_id},
                ),
            )
            == tester_id
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT owner_id FROM media_assets WHERE id = :aid",
                    {"aid": asset_id},
                ),
            )
            == tester_id
        )

        # ON DELETE RESTRICT prevents deleting a user who owns sessions.
        assert asyncio.run(
            _fails_integrity(
                url,
                "DELETE FROM users WHERE id = :tid",
                {"tid": tester_id},
            ),
        )

        # Downgrade preserves existing session and media_asset rows.
        down = _run_alembic(db_name, "downgrade", "-1")
        assert down.returncode == 0, down.stderr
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
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT count(*) FROM media_assets WHERE id = :aid",
                    {"aid": asset_id},
                ),
            )
            == 1
        )
    finally:
        _drop_scratch_database(db_name)


def test_cli_bootstrap_user_stdin_and_env_zero_secret_output(  # noqa: PLR0915
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """bootstrap-user creates/updates via stdin/env, bumps auth_version, no leaks."""
    prepare_test_database()
    username = f"cli-user-{secrets.token_hex(4)}"
    pw1 = f"CliSecret1-{secrets.token_urlsafe(18)}"
    pw2 = f"CliSecret2-{secrets.token_urlsafe(18)}"

    # 1. Create via --password-stdin.
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{pw1}\n"))
    rc = cli_module.main(
        [
            "bootstrap-user",
            "--username",
            username,
            "--role",
            "user",
            "--max-retained-sessions",
            "15",
            "--active",
            "--password-stdin",
        ],
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert pw1 not in captured.out
    assert pw1 not in captured.err
    assert "pbkdf2_sha256$" not in captured.out
    payload = json.loads(captured.out)
    assert payload["action"] == "created"
    assert payload["username"] == username
    assert payload["role"] == "user"
    assert payload["is_active"] is True
    assert payload["max_retained_sessions"] == 15
    assert payload["auth_version"] == 1
    assert payload["redis_synced"] is True
    user_id = uuid.UUID(payload["user_id"])

    # 2. Update password + role via --password-env; auth_version bumps to 2.
    env_var = "ATOMS_TEST_CLI_PW"
    monkeypatch.setenv(env_var, pw2)
    rc2 = cli_module.main(
        [
            "bootstrap-user",
            "--username",
            username,
            "--role",
            "admin",
            "--max-retained-sessions",
            "25",
            "--password-env",
            env_var,
        ],
    )
    assert rc2 == 0
    captured2 = capsys.readouterr()
    assert pw2 not in captured2.out
    assert pw2 not in captured2.err
    payload2 = json.loads(captured2.out)
    assert payload2["action"] == "updated"
    assert payload2["role"] == "admin"
    assert payload2["max_retained_sessions"] == 25
    assert payload2["auth_version"] == 2

    async def _verify() -> None:
        engine = create_async_engine(str(settings.db_url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory() as db:
                row = await db.get(User, user_id)
                assert row is not None
                assert verify_user_password(row, pw2)
                assert not verify_user_password(row, pw1)
                assert row.role == UserRole.ADMIN
                assert row.auth_version == 2
        finally:
            await engine.dispose()

        pool = ConnectionPool.from_url(str(settings.redis_url))
        try:
            async with Redis(connection_pool=pool) as redis:
                raw = await redis.get(user_state_redis_key(user_id))
                assert isinstance(raw, bytes)
                assert json.loads(raw.decode("utf-8")) == {
                    "is_active": True,
                    "role": "admin",
                    "auth_version": 2,
                    "username": username,
                }
        finally:
            await pool.disconnect()

    asyncio.run(_verify())


def test_cli_backfill_sessions_and_set_user_active(  # noqa: PLR0915
    capsys: pytest.CaptureFixture[str],
) -> None:
    """backfill-sessions aligns asset owner_id; set-user-active disables safely."""
    prepare_test_database()

    async def _seed_mismatch() -> tuple[User, User, uuid.UUID]:
        owner_a, _ = await create_committed_user(role=UserRole.USER)
        owner_b, _ = await create_committed_user(role=UserRole.USER)
        session_id = uuid.uuid4()
        asset_id = uuid.uuid4()
        now = utc_now()
        engine = create_async_engine(str(settings.db_url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory() as db:
                db.add(
                    Session(
                        id=session_id,
                        owner_id=owner_a.id,
                        title="Owned by A",
                        status=SessionStatus.IDLE,
                        created_at=now,
                        updated_at=now,
                    ),
                )
                db.add(
                    MediaAsset(
                        id=asset_id,
                        owner_id=owner_b.id,
                        kind=MediaAssetKind.IMAGE,
                        status=MediaAssetStatus.READY,
                        display_name="Misaligned",
                        original_filename="a.jpg",
                        mime_type="image/jpeg",
                        size_bytes=64,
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
        finally:
            await engine.dispose()
        return owner_a, owner_b, asset_id

    owner_a, _owner_b, asset_id = asyncio.run(_seed_mismatch())

    rc = cli_module.main(["backfill-sessions", "--username", owner_a.username])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["owner_username"] == owner_a.username
    assert out["media_assets_aligned"] == 1
    assert out["remaining_owner_mismatches"] == 0

    async def _check_aligned() -> None:
        engine = create_async_engine(str(settings.db_url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory() as db:
                asset = await db.get(MediaAsset, asset_id)
                assert asset is not None
                assert asset.owner_id == owner_a.id
        finally:
            await engine.dispose()

    asyncio.run(_check_aligned())

    rc_disable = cli_module.main(
        ["set-user-active", "--username", owner_a.username, "--inactive"],
    )
    assert rc_disable == 0
    disabled_out = json.loads(capsys.readouterr().out)
    assert disabled_out["user"]["is_active"] is False
    assert disabled_out["offline_enforcement"] == {
        "sites_taken_offline": 0,
        "failed_session_ids": [],
    }

    async def _check_disabled() -> None:
        engine = create_async_engine(str(settings.db_url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory() as db:
                row = await db.scalar(select(User).where(User.id == owner_a.id))
                assert row is not None
                assert row.is_active is False
                assert row.auth_version == 2
        finally:
            await engine.dispose()

    asyncio.run(_check_disabled())
