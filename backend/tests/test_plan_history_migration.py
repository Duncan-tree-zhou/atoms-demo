"""Alembic migration and cascade tests for plan-first turn history."""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.test_deletion import (
    _create_scratch_database,
    _drop_scratch_database,
    _enum_labels,
    _run_alembic,
    _scratch_db_url,
)

HEAD_REVISION = "d7f1a3c5e9b2"
PREVIOUS_REVISION = "c3d5e7f9a1b2"
NEW_HEAD_REVISION = "f2b8c4e6d1a9"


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
    """Return whether a table exists in public schema."""
    result = await _scalar(
        engine_url,
        "SELECT to_regclass(:name) IS NOT NULL",
        {"name": table},
    )
    return bool(result)


async def _column_exists(engine_url: str, table: str, column: str) -> bool:
    """Return whether a column exists on a table."""
    result = await _scalar(
        engine_url,
        "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
        "WHERE table_name = :table AND column_name = :column)",
        {"table": table, "column": column},
    )
    return bool(result)


def test_plan_history_migration_upgrade_downgrade_and_legacy_rows() -> None:  # noqa: PLR0915
    """Existing-schema upgrade preserves legacy messages; downgrade is clean."""
    db_name = "atoms_plan_history_migration_57"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    legacy_session_id = str(uuid.uuid4())
    legacy_message_id = str(uuid.uuid4())
    awaiting_session_id = str(uuid.uuid4())
    awaiting_turn_id = str(uuid.uuid4())
    awaiting_plan_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    try:
        baseline = _run_alembic(db_name, "upgrade", PREVIOUS_REVISION)
        assert baseline.returncode == 0, baseline.stderr
        assert "awaiting_plan" not in asyncio.run(_enum_labels(url))
        asyncio.run(
            _execute(
                url,
                "INSERT INTO sessions (id, title, status, created_at, updated_at) "
                "VALUES (:id, 'Legacy', 'idle', :now, :now)",
                {"id": legacy_session_id, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO messages (id, session_id, role, content, created_at) "
                "VALUES (:id, :sid, 'user', 'legacy message', :now)",
                {
                    "id": legacy_message_id,
                    "sid": legacy_session_id,
                    "now": now,
                },
            ),
        )
        upgrade = _run_alembic(db_name, "upgrade", HEAD_REVISION)
        assert upgrade.returncode == 0, upgrade.stderr
        current = _run_alembic(db_name, "current")
        assert current.returncode == 0
        assert HEAD_REVISION in current.stdout
        assert "awaiting_plan" in asyncio.run(_enum_labels(url))
        for table in ("turns", "plans", "turn_progress", "turn_activity"):
            assert asyncio.run(_table_exists(url, table))
        assert asyncio.run(_column_exists(url, "messages", "turn_id"))
        legacy_row = asyncio.run(
            _scalar(
                url,
                "SELECT turn_id IS NULL AND content = 'legacy message' "
                "FROM messages WHERE id = :id",
                {"id": legacy_message_id},
            ),
        )
        assert legacy_row is True
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT count(*) FROM messages WHERE session_id = :sid",
                    {"sid": legacy_session_id},
                ),
            )
            == 1
        )

        # Seed an awaiting_plan session with turn/plan/progress/activity rows.
        asyncio.run(
            _execute(
                url,
                "INSERT INTO sessions (id, title, status, created_at, updated_at) "
                "VALUES (:id, 'Awaiting', 'awaiting_plan', :now, :now)",
                {"id": awaiting_session_id, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO turns (turn_id, session_id, kind, status, "
                "requirement_history, created_at, updated_at) VALUES "
                "(:tid, :sid, 'planning', 'completed', CAST(:history AS jsonb), "
                ":now, :now)",
                {
                    "tid": awaiting_turn_id,
                    "sid": awaiting_session_id,
                    "history": '["build a page"]',
                    "now": now,
                },
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO plans (plan_id, turn_id, session_id, title, summary, "
                "steps, status, created_at) VALUES "
                "(:pid, :tid, :sid, 'Plan', 'Summary', CAST(:steps AS jsonb), "
                "'pending', :now)",
                {
                    "pid": awaiting_plan_id,
                    "tid": awaiting_turn_id,
                    "sid": awaiting_session_id,
                    "steps": '[{"id":"a","title":"A","detail":null}]',
                    "now": now,
                },
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO turn_progress (turn_id, progress, updated_at) "
                "VALUES (:tid, CAST(:progress AS jsonb), :now)",
                {
                    "tid": awaiting_turn_id,
                    "progress": '{"status":"running"}',
                    "now": now,
                },
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO turn_activity (turn_id, position, kind, step, text) "
                "VALUES (:tid, 0, 'thinking', 1, 't')",
                {"tid": awaiting_turn_id},
            ),
        )

        downgrade = _run_alembic(db_name, "downgrade", "-1")
        assert downgrade.returncode == 0, downgrade.stderr
        current_after = _run_alembic(db_name, "current")
        assert current_after.returncode == 0
        assert PREVIOUS_REVISION in current_after.stdout
        assert "awaiting_plan" not in asyncio.run(_enum_labels(url))
        for table in ("turns", "plans", "turn_progress", "turn_activity"):
            assert not asyncio.run(_table_exists(url, table))
        assert not asyncio.run(_column_exists(url, "messages", "turn_id"))
        mapped = asyncio.run(
            _scalar(
                url,
                "SELECT status::text || '|' || COALESCE(last_error, '') "
                "FROM sessions WHERE id = :id",
                {"id": awaiting_session_id},
            ),
        )
        assert mapped.startswith("failed|")
        assert "migration downgrade" in mapped
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT content FROM messages WHERE id = :id",
                    {"id": legacy_message_id},
                ),
            )
            == "legacy message"
        )

        reupgrade = _run_alembic(db_name, "upgrade", NEW_HEAD_REVISION)
        assert reupgrade.returncode == 0, reupgrade.stderr
        assert NEW_HEAD_REVISION in _run_alembic(db_name, "current").stdout
        assert "awaiting_plan" in asyncio.run(_enum_labels(url))
        assert asyncio.run(_table_exists(url, "turn_activity"))
    finally:
        _drop_scratch_database(db_name)


def test_turn_history_fk_cascade_removes_child_rows() -> None:
    """Deleting a session row cascades messages/turns/plans/history rows."""
    db_name = "atoms_plan_history_cascade_57"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    session_id = str(uuid.uuid4())
    message_id = str(uuid.uuid4())
    turn_id = str(uuid.uuid4())
    plan_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    try:
        upgrade = _run_alembic(db_name, "upgrade", "head")
        assert upgrade.returncode == 0, upgrade.stderr
        owner_id = str(uuid.uuid4())
        asyncio.run(
            _execute(
                url,
                "INSERT INTO users (id, username, password_hash) "
                "VALUES (:uid, 'turn-cascade-owner', '!uninitialized')",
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
                "INSERT INTO messages (id, session_id, role, content, turn_id, "
                "created_at) VALUES (:mid, :sid, 'user', 'hello', NULL, :now)",
                {"mid": message_id, "sid": session_id, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO turns (turn_id, session_id, kind, status, "
                "requirement_history, created_at, updated_at) VALUES "
                "(:tid, :sid, 'planning', 'running', CAST(:history AS jsonb), "
                ":now, :now)",
                {
                    "tid": turn_id,
                    "sid": session_id,
                    "history": '["hello"]',
                    "now": now,
                },
            ),
        )
        asyncio.run(
            _execute(
                url,
                "UPDATE messages SET turn_id = :tid WHERE id = :mid",
                {"tid": turn_id, "mid": message_id},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO plans (plan_id, turn_id, session_id, title, summary, "
                "steps, status, created_at) VALUES "
                "(:pid, :tid, :sid, 'Plan', 'Summary', CAST(:steps AS jsonb), "
                "'pending', :now)",
                {
                    "pid": plan_id,
                    "tid": turn_id,
                    "sid": session_id,
                    "steps": '[{"id":"a","title":"A","detail":null}]',
                    "now": now,
                },
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO turn_progress (turn_id, progress, updated_at) "
                "VALUES (:tid, CAST(:progress AS jsonb), :now)",
                {
                    "tid": turn_id,
                    "progress": '{"status":"running"}',
                    "now": now,
                },
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO turn_activity (turn_id, position, kind, step, text) "
                "VALUES (:tid, 0, 'thinking', 1, 't')",
                {"tid": turn_id},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "DELETE FROM sessions WHERE id = :id",
                {"id": session_id},
            ),
        )
        for table in (
            "sessions",
            "messages",
            "turns",
            "plans",
            "turn_progress",
            "turn_activity",
        ):
            query = f"SELECT count(*) FROM {table}"  # noqa: S608
            count = asyncio.run(_scalar(url, query, {}))
            assert count == 0, table
    finally:
        _drop_scratch_database(db_name)
