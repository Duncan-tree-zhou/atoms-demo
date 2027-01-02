"""Alembic migration tests for notification settings persistence (issue #140)."""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.test_deletion import (
    _create_scratch_database,
    _drop_scratch_database,
    _run_alembic,
    _scratch_db_url,
)

PREVIOUS_HEAD_REVISION = "f2b8c4e6d1a9"
NEW_HEAD_REVISION = "a3c9e5f7b2d4"
MEDIA_HEAD_REVISION = "c8e2a4f1b6d9"
RBAC_HEAD_REVISION = "e4a7c9d2f1b8"
INVITE_HEAD_REVISION = "f9c3b1e5a8d2"
LATEST_HEAD_REVISION = "a7d4e8c2b9f1"


async def _execute(engine_url: str, statement: str, params: dict[str, Any]) -> None:
    """Execute one SQL statement against a scratch database."""
    engine = create_async_engine(engine_url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text(statement), params)
    finally:
        await engine.dispose()


async def _scalar(engine_url: str, statement: str, params: dict[str, Any]) -> Any:
    """Return one scalar SQL result from a scratch database."""
    engine = create_async_engine(engine_url)
    try:
        async with engine.connect() as conn:
            return await conn.scalar(text(statement), params)
    finally:
        await engine.dispose()


async def _table_exists(engine_url: str, table: str) -> bool:
    """Return whether a table exists in the public schema."""
    result = await _scalar(
        engine_url,
        "SELECT to_regclass(:name) IS NOT NULL",
        {"name": table},
    )
    return bool(result)


async def _columns(engine_url: str, table: str) -> list[str]:
    """Return column names of a table in ordinal order."""
    engine = create_async_engine(engine_url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_name = :table ORDER BY ordinal_position",
                ),
                {"table": table},
            )
            return [str(row[0]) for row in rows]
    finally:
        await engine.dispose()


def test_notification_settings_migration_single_head_after_f2b8() -> None:
    """There is exactly one Alembic head and a3c9e5f7b2d4 follows f2b8."""
    heads = _run_alembic("atoms_unused_heads_140", "heads")
    assert heads.returncode == 0, heads.stderr
    lines = [line for line in heads.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    assert LATEST_HEAD_REVISION in lines[0]
    history = _run_alembic("atoms_unused_heads_140", "history")
    assert history.returncode == 0, history.stderr
    assert f"{PREVIOUS_HEAD_REVISION} -> {NEW_HEAD_REVISION}" in history.stdout
    assert f"{NEW_HEAD_REVISION} -> {MEDIA_HEAD_REVISION}" in history.stdout
    assert f"{MEDIA_HEAD_REVISION} -> {RBAC_HEAD_REVISION}" in history.stdout
    assert f"{RBAC_HEAD_REVISION} -> {INVITE_HEAD_REVISION}" in history.stdout
    assert f"{INVITE_HEAD_REVISION} -> {LATEST_HEAD_REVISION}" in history.stdout


def test_fresh_upgrade_downgrade_roundtrip_and_legacy_data_preserved() -> None:
    """Upgrade creates settings storage; downgrade drops only it, keeping data."""
    db_name = "atoms_notification_migration_140_legacy"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    session_id = str(uuid.uuid4())
    message_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    try:
        baseline = _run_alembic(db_name, "upgrade", PREVIOUS_HEAD_REVISION)
        assert baseline.returncode == 0, baseline.stderr
        assert not asyncio.run(_table_exists(url, "session_notification_settings"))
        asyncio.run(
            _execute(
                url,
                "INSERT INTO sessions (id, title, status, created_at, updated_at) "
                "VALUES (:id, 'Legacy session', 'idle', :now, :now)",
                {"id": session_id, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO messages (id, session_id, role, content, created_at) "
                "VALUES (:mid, :sid, 'user', 'legacy message', :now)",
                {"mid": message_id, "sid": session_id, "now": now},
            ),
        )

        upgrade = _run_alembic(db_name, "upgrade", NEW_HEAD_REVISION)
        assert upgrade.returncode == 0, upgrade.stderr
        current = _run_alembic(db_name, "current")
        assert current.returncode == 0
        assert NEW_HEAD_REVISION in current.stdout
        assert asyncio.run(_table_exists(url, "session_notification_settings"))
        assert asyncio.run(_columns(url, "session_notification_settings")) == [
            "session_id",
            "webhooks",
            "email_enabled",
            "email_recipients",
            "telegram_enabled",
            "telegram_chat_ids",
        ]
        # Existing data is untouched after upgrade.
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT title || '|' || status::text FROM sessions WHERE id = :sid",
                    {"sid": session_id},
                ),
            )
            == "Legacy session|idle"
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT content FROM messages WHERE id = :mid",
                    {"mid": message_id},
                ),
            )
            == "legacy message"
        )

        # Downgrade drops only notification settings; all existing data remains.
        downgrade = _run_alembic(db_name, "downgrade", "-1")
        assert downgrade.returncode == 0, downgrade.stderr
        after_down = _run_alembic(db_name, "current")
        assert after_down.returncode == 0
        assert PREVIOUS_HEAD_REVISION in after_down.stdout
        assert not asyncio.run(_table_exists(url, "session_notification_settings"))
        for table in (
            "sessions",
            "messages",
            "session_usage",
            "session_route_names",
        ):
            assert asyncio.run(_table_exists(url, table))
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT count(*) FROM messages WHERE id = :mid",
                    {"mid": message_id},
                ),
            )
            == 1
        )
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

        reupgrade = _run_alembic(db_name, "upgrade", NEW_HEAD_REVISION)
        assert reupgrade.returncode == 0, reupgrade.stderr
        assert asyncio.run(_table_exists(url, "session_notification_settings"))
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
    finally:
        _drop_scratch_database(db_name)


def test_notification_settings_fk_cascade_removes_row_on_session_delete() -> None:
    """Deleting a session row cascades its notification settings row."""
    db_name = "atoms_notification_migration_140_cascade"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    session_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    try:
        upgrade = _run_alembic(db_name, "upgrade", "head")
        assert upgrade.returncode == 0, upgrade.stderr
        owner_id = str(uuid.uuid4())
        asyncio.run(
            _execute(
                url,
                "INSERT INTO users (id, username, password_hash) "
                "VALUES (:uid, 'cascade-owner', '!uninitialized')",
                {"uid": owner_id},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO sessions "
                "(id, owner_id, title, status, created_at, updated_at) "
                "VALUES (:id, :oid, 'Cascade', 'idle', :now, :now)",
                {"id": session_id, "oid": owner_id, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO session_notification_settings "
                "(session_id, webhooks, email_enabled, email_recipients, "
                "telegram_enabled, telegram_chat_ids) VALUES "
                "(:sid, CAST(:webhooks AS jsonb), true, CAST(:recipients AS jsonb), "
                "false, CAST('[]' AS jsonb))",
                {
                    "sid": session_id,
                    "webhooks": '[{"url":"https://hooks.example.com/a","enabled":true}]',
                    "recipients": '["owner@example.com"]',
                },
            ),
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT count(*) FROM session_notification_settings "
                    "WHERE session_id = :sid",
                    {"sid": session_id},
                ),
            )
            == 1
        )
        asyncio.run(
            _execute(
                url,
                "DELETE FROM sessions WHERE id = :sid",
                {"sid": session_id},
            ),
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT count(*) FROM session_notification_settings "
                    "WHERE session_id = :sid",
                    {"sid": session_id},
                ),
            )
            == 0
        )
    finally:
        _drop_scratch_database(db_name)


def test_fresh_database_upgrade_and_downgrade_no_data_loss() -> None:
    """Fresh head upgrade then downgrade leaves pre-existing session rows intact."""
    db_name = "atoms_notification_migration_140_fresh"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    session_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    try:
        upgrade = _run_alembic(db_name, "upgrade", NEW_HEAD_REVISION)
        assert upgrade.returncode == 0, upgrade.stderr
        asyncio.run(
            _execute(
                url,
                "INSERT INTO sessions (id, title, status, created_at, updated_at) "
                "VALUES (:id, 'Fresh', 'idle', :now, :now)",
                {"id": session_id, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO session_notification_settings (session_id) VALUES (:sid)",
                {"sid": session_id},
            ),
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT webhooks = CAST('[]' AS jsonb) AND email_enabled = false "
                    "AND telegram_enabled = false "
                    "FROM session_notification_settings WHERE session_id = :sid",
                    {"sid": session_id},
                ),
            )
            is True
        )
        downgrade = _run_alembic(db_name, "downgrade", "-1")
        assert downgrade.returncode == 0, downgrade.stderr
        assert not asyncio.run(_table_exists(url, "session_notification_settings"))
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
        reupgrade = _run_alembic(db_name, "upgrade", NEW_HEAD_REVISION)
        assert reupgrade.returncode == 0, reupgrade.stderr
        assert asyncio.run(_table_exists(url, "session_notification_settings"))
    finally:
        _drop_scratch_database(db_name)


def test_orm_writes_safely_omit_and_preserve_legacy_columns() -> None:
    """No-migration ORM writes rely on legacy DB defaults and preserve values."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from atoms_backend.services.notification_settings import (
        parse_notification_settings_payload,
        replace_notification_settings,
    )

    db_name = "atoms_notification_migration_162_legacy"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    session_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    try:
        upgrade = _run_alembic(db_name, "upgrade", "head")
        assert upgrade.returncode == 0, upgrade.stderr
        owner_id = str(uuid.uuid4())
        asyncio.run(
            _execute(
                url,
                "INSERT INTO users (id, username, password_hash) "
                "VALUES (:uid, 'legacy-owner', '!uninitialized')",
                {"uid": owner_id},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO sessions "
                "(id, owner_id, title, status, created_at, updated_at) "
                "VALUES (:id, :oid, 'Legacy columns', 'idle', :now, :now)",
                {"id": session_id, "oid": owner_id, "now": now},
            ),
        )
        first = parse_notification_settings_payload(
            b'{"webhooks":[{"url":"https://hooks.example.com/a","enabled":true}],'
            b'"email":{"enabled":false,"recipients":["owner@example.com"]}}',
        )
        second = parse_notification_settings_payload(
            b'{"webhooks":[{"url":"https://hooks.example.com/b","enabled":false}],'
            b'"email":{"enabled":false,"recipients":[]}}',
        )

        async def _write(config: Any) -> None:
            engine = create_async_engine(url)
            try:
                factory = async_sessionmaker(engine, expire_on_commit=False)
                async with factory() as db:
                    await replace_notification_settings(
                        db,
                        uuid.UUID(session_id),
                        config,
                    )
                    await db.commit()
            finally:
                await engine.dispose()

        asyncio.run(_write(first))
        defaults = asyncio.run(
            _scalar(
                url,
                "SELECT telegram_enabled = false "
                "AND telegram_chat_ids = CAST('[]' AS jsonb) "
                "FROM session_notification_settings WHERE session_id = :sid",
                {"sid": session_id},
            ),
        )
        assert defaults is True

        # Seed legacy stored values directly, then update through the ORM path.
        asyncio.run(
            _execute(
                url,
                "UPDATE session_notification_settings SET "
                "telegram_enabled = true, "
                "telegram_chat_ids = CAST('[\"12345\"]' AS jsonb) "
                "WHERE session_id = :sid",
                {"sid": session_id},
            ),
        )
        asyncio.run(_write(second))
        preserved = asyncio.run(
            _scalar(
                url,
                "SELECT telegram_enabled = true "
                "AND telegram_chat_ids = CAST('[\"12345\"]' AS jsonb) "
                "AND webhooks = CAST(:webhooks AS jsonb) "
                "FROM session_notification_settings WHERE session_id = :sid",
                {
                    "sid": session_id,
                    "webhooks": (
                        '[{"url":"https://hooks.example.com/b","enabled":false}]'
                    ),
                },
            ),
        )
        assert preserved is True
    finally:
        _drop_scratch_database(db_name)
