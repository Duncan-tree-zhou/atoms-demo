"""Alembic migration and constraint tests for usage + session route names."""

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

NEW_HEAD_REVISION = "f2b8c4e6d1a9"
PREVIOUS_HEAD_REVISION = "d7f1a3c5e9b2"
NEXT_HEAD_REVISION = "a3c9e5f7b2d4"
MEDIA_HEAD_REVISION = "c8e2a4f1b6d9"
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


async def _rows(
    engine_url: str,
    statement: str,
    params: dict[str, Any],
) -> list[Any]:
    engine = create_async_engine(engine_url)
    try:
        async with engine.connect() as conn:
            result = await conn.execute(text(statement), params)
            return [tuple(row) for row in result]
    finally:
        await engine.dispose()


async def _table_exists(engine_url: str, table: str) -> bool:
    return bool(
        await _scalar(
            engine_url,
            "SELECT to_regclass(:name) IS NOT NULL",
            {"name": table},
        ),
    )


async def _integrity_error(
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


def test_migration_heads_single_new_revision_after_d7() -> None:
    """There is exactly one Alembic head and it directly follows d7."""
    heads = _run_alembic("atoms_unused_heads_121", "heads")
    assert heads.returncode == 0, heads.stderr
    lines = [line for line in heads.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    assert LATEST_HEAD_REVISION in lines[0]
    history = _run_alembic("atoms_unused_heads_121", "history")
    assert history.returncode == 0, history.stderr
    assert f"{PREVIOUS_HEAD_REVISION} -> {NEW_HEAD_REVISION}" in history.stdout
    assert f"{NEW_HEAD_REVISION} -> {NEXT_HEAD_REVISION}" in history.stdout
    assert f"{NEXT_HEAD_REVISION} -> {MEDIA_HEAD_REVISION}" in history.stdout
    assert f"{MEDIA_HEAD_REVISION} -> {RBAC_HEAD_REVISION}" in history.stdout
    assert f"{RBAC_HEAD_REVISION} -> {INVITE_HEAD_REVISION}" in history.stdout
    assert f"{INVITE_HEAD_REVISION} -> {LATEST_HEAD_REVISION}" in history.stdout


def test_fresh_migration_upgrade_downgrade_constraints_and_cascade() -> None:
    """Fresh upgrade creates constraints, cascades, and downgrade drops tables."""
    db_name = "atoms_usage_route_migration_121_fresh"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    session_a = str(uuid.uuid4())
    session_b = str(uuid.uuid4())
    now = datetime.now(UTC)
    try:
        upgrade = _run_alembic(db_name, "upgrade", NEW_HEAD_REVISION)
        assert upgrade.returncode == 0, upgrade.stderr
        current = _run_alembic(db_name, "current")
        assert current.returncode == 0
        assert NEW_HEAD_REVISION in current.stdout
        for table in ("session_usage", "session_route_names"):
            assert asyncio.run(_table_exists(url, table))
        for column in (
            "session_id",
            "provider",
            "input_tokens",
            "output_tokens",
            "cached_input_tokens",
            "request_count",
            "last_used_at",
        ):
            assert asyncio.run(
                _scalar(
                    url,
                    "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'session_usage' AND column_name = :col)",
                    {"col": column},
                ),
            )
        for column in ("session_id", "route_name", "position"):
            assert asyncio.run(
                _scalar(
                    url,
                    "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = 'session_route_names' "
                    "AND column_name = :col)",
                    {"col": column},
                ),
            )

        for session_id in (session_a, session_b):
            asyncio.run(
                _execute(
                    url,
                    "INSERT INTO sessions (id, title, status, created_at, updated_at) "
                    "VALUES (:id, 'S', 'idle', :now, :now)",
                    {"id": session_id, "now": now},
                ),
            )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO session_route_names (session_id, route_name, position) "
                "VALUES (:sid, 'my-shop', 0), (:sid, 'landing', 1)",
                {"sid": session_a},
            ),
        )
        assert asyncio.run(
            _rows(
                url,
                "SELECT route_name, position FROM session_route_names "
                "WHERE session_id = :sid ORDER BY position",
                {"sid": session_a},
            ),
        ) == [("my-shop", 0), ("landing", 1)]
        assert asyncio.run(
            _integrity_error(
                url,
                "INSERT INTO session_route_names "
                "(session_id, route_name, position) VALUES (:sid, 'my-shop', 0)",
                {"sid": session_b},
            ),
        )
        assert asyncio.run(
            _integrity_error(
                url,
                "INSERT INTO session_route_names "
                "(session_id, route_name, position) VALUES (:sid, 'too-high', 5)",
                {"sid": session_b},
            ),
        )
        assert asyncio.run(
            _integrity_error(
                url,
                "INSERT INTO session_route_names "
                "(session_id, route_name, position) VALUES (:sid, 'x', 0), "
                "(:sid, 'y', 0)",
                {"sid": session_b},
            ),
        )

        asyncio.run(
            _execute(
                url,
                "INSERT INTO session_usage (session_id, provider, input_tokens, "
                "output_tokens, cached_input_tokens, request_count, last_used_at) "
                "VALUES (:sid, 'deepseek', 100, 20, 40, 2, :now), "
                "(:sid, 'future', 5, 1, 0, 1, :now)",
                {"sid": session_a, "now": now},
            ),
        )
        assert asyncio.run(
            _integrity_error(
                url,
                "INSERT INTO session_usage (session_id, provider, input_tokens, "
                "output_tokens, cached_input_tokens, request_count, last_used_at) "
                "VALUES (:sid, 'bad', 10, 1, 11, 1, :now)",
                {"sid": session_b, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO session_usage (session_id, provider, "
                "input_tokens, output_tokens, cached_input_tokens, "
                "request_count, last_used_at) "
                "VALUES (:sid, 'deepseek', 10, 1, 1, 1, :now)",
                {"sid": session_b, "now": now},
            ),
        )
        assert asyncio.run(
            _integrity_error(
                url,
                "INSERT INTO session_usage (session_id, provider, "
                "input_tokens, output_tokens, cached_input_tokens, "
                "request_count, last_used_at) "
                "VALUES (:sid, 'deepseek', 1, 1, 0, 1, :now)",
                {"sid": session_b, "now": now},
            ),
        )

        asyncio.run(
            _execute(url, "DELETE FROM sessions WHERE id = :sid", {"sid": session_a}),
        )
        for table in ("session_usage", "session_route_names"):
            assert (
                asyncio.run(
                    _scalar(
                        url,
                        f"SELECT count(*) FROM {table} WHERE session_id = :sid",  # noqa: S608
                        {"sid": session_a},
                    ),
                )
                == 0
            )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT count(*) FROM sessions WHERE id = :sid",
                    {"sid": session_b},
                ),
            )
            == 1
        )

        downgrade = _run_alembic(db_name, "downgrade", "-1")
        assert downgrade.returncode == 0, downgrade.stderr
        current_after = _run_alembic(db_name, "current")
        assert current_after.returncode == 0
        assert PREVIOUS_HEAD_REVISION in current_after.stdout
        for table in ("session_usage", "session_route_names"):
            assert not asyncio.run(_table_exists(url, table))
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT count(*) FROM sessions WHERE id = :sid",
                    {"sid": session_b},
                ),
            )
            == 1
        )
        reupgrade = _run_alembic(db_name, "upgrade", NEW_HEAD_REVISION)
        assert reupgrade.returncode == 0, reupgrade.stderr
        assert asyncio.run(_table_exists(url, "session_usage"))
        assert asyncio.run(_table_exists(url, "session_route_names"))
    finally:
        _drop_scratch_database(db_name)


def test_migration_preserves_legacy_rows_across_upgrade_and_downgrade() -> None:
    """Legacy sessions/messages/turns/plans survive upgrade and downgrade."""
    db_name = "atoms_usage_route_migration_121_legacy"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    session_id = str(uuid.uuid4())
    message_id = str(uuid.uuid4())
    turn_id = str(uuid.uuid4())
    plan_id = str(uuid.uuid4())
    now = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)
    try:
        baseline = _run_alembic(db_name, "upgrade", PREVIOUS_HEAD_REVISION)
        assert baseline.returncode == 0, baseline.stderr
        asyncio.run(
            _execute(
                url,
                "INSERT INTO sessions (id, title, status, published_url, "
                "published_at, created_at, updated_at) VALUES "
                "(:id, 'Legacy', 'idle', :url, :now, :now, :now)",
                {
                    "id": session_id,
                    "url": f"https://atoms.treezh.com/p/{session_id}/",
                    "now": now,
                },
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
        asyncio.run(
            _execute(
                url,
                "INSERT INTO turns (turn_id, session_id, kind, status, "
                "requirement_history, created_at, updated_at) VALUES "
                "(:tid, :sid, 'planning', 'completed', CAST(:history AS jsonb), "
                ":now, :now)",
                {
                    "tid": turn_id,
                    "sid": session_id,
                    "history": '["legacy"]',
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
                "'approved', :now)",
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
                    "progress": '{"status":"done"}',
                    "now": now,
                },
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO turn_activity (turn_id, position, kind, step, text) "
                "VALUES (:tid, 0, 'thinking', 1, 'legacy thought')",
                {"tid": turn_id},
            ),
        )
        legacy_before = asyncio.run(
            _rows(
                url,
                "SELECT id::text, title, status::text, published_url, created_at, "
                "updated_at, last_error FROM sessions WHERE id = :sid",
                {"sid": session_id},
            ),
        )
        message_before = asyncio.run(
            _rows(
                url,
                "SELECT id::text, content, role::text FROM messages WHERE id = :mid",
                {"mid": message_id},
            ),
        )

        upgrade = _run_alembic(db_name, "upgrade", NEW_HEAD_REVISION)
        assert upgrade.returncode == 0, upgrade.stderr
        assert asyncio.run(_table_exists(url, "session_usage"))
        assert asyncio.run(_table_exists(url, "session_route_names"))
        assert (
            asyncio.run(
                _rows(
                    url,
                    "SELECT id::text, title, status::text, published_url, created_at, "
                    "updated_at, last_error FROM sessions WHERE id = :sid",
                    {"sid": session_id},
                ),
            )
            == legacy_before
        )
        assert (
            asyncio.run(
                _rows(
                    url,
                    "SELECT id::text, content, role::text FROM messages "
                    "WHERE id = :mid",
                    {"mid": message_id},
                ),
            )
            == message_before
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT count(*) FROM plans WHERE plan_id = :pid",
                    {"pid": plan_id},
                ),
            )
            == 1
        )

        asyncio.run(
            _execute(
                url,
                "INSERT INTO session_usage (session_id, provider, input_tokens, "
                "output_tokens, cached_input_tokens, request_count, last_used_at) "
                "VALUES (:sid, 'deepseek', 1, 2, 0, 1, :now)",
                {"sid": session_id, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO session_route_names "
                "(session_id, route_name, position) VALUES (:sid, 'legacy-site', 0)",
                {"sid": session_id},
            ),
        )

        downgrade = _run_alembic(db_name, "downgrade", "-1")
        assert downgrade.returncode == 0, downgrade.stderr
        assert not asyncio.run(_table_exists(url, "session_usage"))
        assert not asyncio.run(_table_exists(url, "session_route_names"))
        assert (
            asyncio.run(
                _rows(
                    url,
                    "SELECT id::text, title, status::text, published_url, created_at, "
                    "updated_at, last_error FROM sessions WHERE id = :sid",
                    {"sid": session_id},
                ),
            )
            == legacy_before
        )
        assert (
            asyncio.run(
                _rows(
                    url,
                    "SELECT id::text, content, role::text FROM messages "
                    "WHERE id = :mid",
                    {"mid": message_id},
                ),
            )
            == message_before
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT count(*) FROM plans WHERE plan_id = :pid",
                    {"pid": plan_id},
                ),
            )
            == 1
        )
        reupgrade = _run_alembic(db_name, "upgrade", NEW_HEAD_REVISION)
        assert reupgrade.returncode == 0, reupgrade.stderr
        assert asyncio.run(_table_exists(url, "session_usage"))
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
