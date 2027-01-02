"""Alembic migration tests for invite_codes & per-user token budget (f9c3b1e5a8d2)."""

from __future__ import annotations

import asyncio
import hashlib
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

PREVIOUS_HEAD_REVISION = "e4a7c9d2f1b8"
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


def test_invite_migration_single_head_chained_after_e4a7() -> None:
    """Exactly one Alembic head exists and chains directly after e4a7c9d2f1b8."""
    heads = _run_alembic("atoms_unused_heads_225", "heads")
    assert heads.returncode == 0, heads.stderr
    lines = [line for line in heads.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    assert LATEST_HEAD_REVISION in lines[0]

    history = _run_alembic("atoms_unused_heads_225", "history")
    assert history.returncode == 0, history.stderr
    assert f"{PREVIOUS_HEAD_REVISION} -> {INVITE_HEAD_REVISION}" in history.stdout
    assert f"{INVITE_HEAD_REVISION} -> {LATEST_HEAD_REVISION}" in history.stdout


def test_invite_migration_empty_db_constraints_and_roundtrip() -> None:
    """Empty DB upgrade -> downgrade -> upgrade verifies tables, constraints & FKs."""
    db_name = "atoms_invite_migration_225_empty"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    try:
        up = _run_alembic(db_name, "upgrade", INVITE_HEAD_REVISION)
        assert up.returncode == 0, up.stderr
        assert INVITE_HEAD_REVISION in _run_alembic(db_name, "current").stdout

        # Table and index exist.
        assert asyncio.run(
            _scalar(url, "SELECT to_regclass('invite_codes') IS NOT NULL", {}),
        )
        assert asyncio.run(
            _scalar(
                url, "SELECT to_regclass('uq_users_username_lower') IS NOT NULL", {}
            ),
        )

        # CHECK constraints on invite_codes.
        code_hash = hashlib.sha256(b"AETH-AAAAA-BBBBB-CCCCC-DDDDD").hexdigest()
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO invite_codes (id, code_hash, code_prefix, max_uses) "
                "VALUES (:id, :h, 'AETH-AAAAA', 0)",
                {"id": str(uuid.uuid4()), "h": code_hash},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO invite_codes (id, code_hash, code_prefix, max_uses) "
                "VALUES (:id, :h, 'AETH-AAAAA', 1001)",
                {"id": str(uuid.uuid4()), "h": code_hash},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO invite_codes "
                "(id, code_hash, code_prefix, max_uses, used_count) "
                "VALUES (:id, :h, 'AETH-AAAAA', 2, 3)",
                {"id": str(uuid.uuid4()), "h": code_hash},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO invite_codes "
                "(id, code_hash, code_prefix, max_uses, default_max_total_tokens) "
                "VALUES (:id, :h, 'AETH-AAAAA', 1, 0)",
                {"id": str(uuid.uuid4()), "h": code_hash},
            ),
        )

        # CHECK constraints on users + case-insensitive unique index.
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO users (id, username, password_hash, max_total_tokens) "
                "VALUES (:id, 'bad-cap', 'x', 0)",
                {"id": str(uuid.uuid4())},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO users (id, username, password_hash, lifetime_tokens_used) "
                "VALUES (:id, 'bad-neg', 'x', -1)",
                {"id": str(uuid.uuid4())},
            ),
        )
        admin_id = str(uuid.uuid4())
        invite_id = str(uuid.uuid4())
        user_id = str(uuid.uuid4())
        asyncio.run(
            _execute(
                url,
                "INSERT INTO users (id, username, password_hash, role) "
                "VALUES (:id, 'AdminUser', 'x', 'admin')",
                {"id": admin_id},
            ),
        )
        # Case-insensitive duplicate blocked by uq_users_username_lower.
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO users (id, username, password_hash, role) "
                "VALUES (:id, 'adminuser', 'x', 'user')",
                {"id": str(uuid.uuid4())},
            ),
        )
        # ON DELETE SET NULL on both FKs.
        asyncio.run(
            _execute(
                url,
                "INSERT INTO invite_codes "
                "(id, code_hash, code_prefix, max_uses, created_by) "
                "VALUES (:id, :h, 'AETH-AAAAA', 2, :creator)",
                {"id": invite_id, "h": code_hash, "creator": admin_id},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO users "
                "(id, username, password_hash, invited_by_code_id) "
                "VALUES (:id, 'invited_user', 'x', :iid)",
                {"id": user_id, "iid": invite_id},
            ),
        )
        asyncio.run(
            _execute(url, "DELETE FROM users WHERE id = :id", {"id": admin_id}),
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT created_by FROM invite_codes WHERE id = :id",
                    {"id": invite_id},
                ),
            )
            is None
        )
        asyncio.run(
            _execute(
                url,
                "DELETE FROM invite_codes WHERE id = :id",
                {"id": invite_id},
            ),
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT invited_by_code_id FROM users WHERE id = :id",
                    {"id": user_id},
                ),
            )
            is None
        )

        # Clean downgrade to e4a7c9d2f1b8.
        down = _run_alembic(db_name, "downgrade", PREVIOUS_HEAD_REVISION)
        assert down.returncode == 0, down.stderr
        assert PREVIOUS_HEAD_REVISION in _run_alembic(db_name, "current").stdout
        assert (
            asyncio.run(
                _scalar(url, "SELECT to_regclass('invite_codes') IS NOT NULL", {}),
            )
            is False
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT to_regclass('uq_users_username_lower') IS NOT NULL",
                    {},
                ),
            )
            is False
        )

        # Clean re-upgrade to invite revision.
        reup = _run_alembic(db_name, "upgrade", INVITE_HEAD_REVISION)
        assert reup.returncode == 0, reup.stderr
        assert INVITE_HEAD_REVISION in _run_alembic(db_name, "current").stdout
    finally:
        _drop_scratch_database(db_name)


def test_invite_migration_prepopulated_backfills_lifetime_tokens() -> None:
    """Pre-populated DB backfills lifetime_tokens_used from session_usage accurately."""
    db_name = "atoms_invite_migration_225_prepop"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    now = datetime.now(UTC)
    duncan_id = str(uuid.uuid4())
    tester_id = str(uuid.uuid4())
    s1_id = str(uuid.uuid4())
    s2_id = str(uuid.uuid4())
    try:
        base = _run_alembic(db_name, "upgrade", PREVIOUS_HEAD_REVISION)
        assert base.returncode == 0, base.stderr

        asyncio.run(
            _execute(
                url,
                "INSERT INTO users (id, username, password_hash, role) "
                "VALUES (:id, 'duncan', 'x', 'admin')",
                {"id": duncan_id},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO users (id, username, password_hash, role) "
                "VALUES (:id, 'tester', 'x', 'user')",
                {"id": tester_id},
            ),
        )
        for sid in (s1_id, s2_id):
            asyncio.run(
                _execute(
                    url,
                    "INSERT INTO sessions (id, owner_id, title, status, "
                    "created_at, updated_at) "
                    "VALUES (:sid, :uid, 'Session', 'idle', :now, :now)",
                    {"sid": sid, "uid": tester_id, "now": now},
                ),
            )
        # Cached input tokens are a subset of input_tokens and must NOT double-count.
        asyncio.run(
            _execute(
                url,
                "INSERT INTO session_usage "
                "(session_id, provider, input_tokens, output_tokens, "
                "cached_input_tokens, request_count, last_used_at) "
                "VALUES (:sid, 'deepseek', 1000, 250, 400, 2, :now)",
                {"sid": s1_id, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO session_usage "
                "(session_id, provider, input_tokens, output_tokens, "
                "cached_input_tokens, request_count, last_used_at) "
                "VALUES (:sid, 'deepseek', 3000, 750, 1000, 3, :now)",
                {"sid": s2_id, "now": now},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO session_usage "
                "(session_id, provider, input_tokens, output_tokens, "
                "cached_input_tokens, request_count, last_used_at) "
                "VALUES (:sid, 'other', 500, 100, 0, 1, :now)",
                {"sid": s2_id, "now": now},
            ),
        )

        up = _run_alembic(db_name, "upgrade", "head")
        assert up.returncode == 0, up.stderr

        # Backfilled totals: tester = (1000+250) + (3000+750) + (500+100) = 5600.
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT lifetime_tokens_used FROM users WHERE id = :id",
                    {"id": tester_id},
                ),
            )
            == 5600
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT max_total_tokens FROM users WHERE id = :id",
                    {"id": tester_id},
                ),
            )
            is None
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT lifetime_tokens_used FROM users WHERE id = :id",
                    {"id": duncan_id},
                ),
            )
            == 0
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT max_total_tokens FROM users WHERE id = :id",
                    {"id": duncan_id},
                ),
            )
            is None
        )

        # Downgrade preserves existing data; re-upgrade re-backfills identically.
        down = _run_alembic(db_name, "downgrade", PREVIOUS_HEAD_REVISION)
        assert down.returncode == 0, down.stderr
        assert asyncio.run(_scalar(url, "SELECT count(*) FROM session_usage", {})) == 3
        reup = _run_alembic(db_name, "upgrade", "head")
        assert reup.returncode == 0, reup.stderr
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT lifetime_tokens_used FROM users WHERE id = :id",
                    {"id": tester_id},
                ),
            )
            == 5600
        )
    finally:
        _drop_scratch_database(db_name)


def test_invite_migration_fails_clearly_on_legacy_case_duplicate_usernames() -> None:
    """Migration refuses mixed-case duplicate usernames with a non-PII error."""
    db_name = "atoms_invite_migration_225_dupes"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    try:
        base = _run_alembic(db_name, "upgrade", PREVIOUS_HEAD_REVISION)
        assert base.returncode == 0, base.stderr

        asyncio.run(
            _execute(
                url,
                "INSERT INTO users (id, username, password_hash) "
                "VALUES (:id, 'MixedDupUser', 'x')",
                {"id": str(uuid.uuid4())},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO users (id, username, password_hash) "
                "VALUES (:id, 'mixeddupuser', 'x')",
                {"id": str(uuid.uuid4())},
            ),
        )
        failed = _run_alembic(db_name, "upgrade", "head")
        assert failed.returncode != 0
        combined = f"{failed.stdout}\n{failed.stderr}"
        assert "uq_users_username_lower" in combined
        assert "MixedDupUser" not in combined
        assert "mixeddupuser" not in combined
    finally:
        _drop_scratch_database(db_name)
