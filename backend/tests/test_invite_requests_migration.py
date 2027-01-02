"""Alembic migration tests for invite_requests table (a7d4e8c2b9f1, issue #232)."""

from __future__ import annotations

import asyncio
import hashlib
import uuid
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

PREVIOUS_HEAD_REVISION = "f9c3b1e5a8d2"
INVITE_REQUESTS_HEAD_REVISION = "a7d4e8c2b9f1"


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


def test_invite_requests_migration_single_head_chained_after_f9c3() -> None:
    """Exactly one Alembic head exists and chains directly after f9c3b1e5a8d2."""
    heads = _run_alembic("atoms_unused_heads_232", "heads")
    assert heads.returncode == 0, heads.stderr
    lines = [line for line in heads.stdout.splitlines() if line.strip()]
    assert len(lines) == 1
    assert INVITE_REQUESTS_HEAD_REVISION in lines[0]

    history = _run_alembic("atoms_unused_heads_232", "history")
    assert history.returncode == 0, history.stderr
    assert (
        f"{PREVIOUS_HEAD_REVISION} -> {INVITE_REQUESTS_HEAD_REVISION}" in history.stdout
    )


def test_invite_requests_migration_constraints_fks_indexes_and_roundtrip() -> None:
    """Roundtrip upgrade -> downgrade -> upgrade verifies constraints, indexes & FKs."""
    db_name = "atoms_invite_requests_migration_232"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    try:
        up = _run_alembic(db_name, "upgrade", "head")
        assert up.returncode == 0, up.stderr
        assert (
            f"{INVITE_REQUESTS_HEAD_REVISION} (head)"
            in _run_alembic(db_name, "current").stdout
        )

        # Table and all 4 contract indexes exist.
        for obj in (
            "invite_requests",
            "ix_invite_requests_status_created_at",
            "ix_invite_requests_email_lower",
            "uq_invite_requests_pending_email",
            "ix_invite_requests_issued_invite_id",
        ):
            assert asyncio.run(
                _scalar(url, "SELECT to_regclass(:name) IS NOT NULL", {"name": obj}),
            ), f"missing {obj}"

        # CHECK constraints: blank applicant_name, uppercase email, blank reason,
        # invalid status, invalid email_delivery_status.
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO invite_requests (id, applicant_name, email, reason) "
                "VALUES (:id, '   ', 'ada@example.com', 'Building a site')",
                {"id": str(uuid.uuid4())},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO invite_requests (id, applicant_name, email, reason) "
                "VALUES (:id, 'Ada', 'Ada@Example.com', 'Building a site')",
                {"id": str(uuid.uuid4())},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO invite_requests (id, applicant_name, email, reason) "
                "VALUES (:id, 'Ada', 'a', 'Building a site')",
                {"id": str(uuid.uuid4())},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO invite_requests (id, applicant_name, email, reason) "
                "VALUES (:id, 'Ada', 'ada@example.com', '   ')",
                {"id": str(uuid.uuid4())},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO invite_requests "
                "(id, applicant_name, email, reason, status) "
                "VALUES (:id, 'Ada', 'ada@example.com', 'Reason', 'unknown')",
                {"id": str(uuid.uuid4())},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO invite_requests "
                "(id, applicant_name, email, reason, email_delivery_status) "
                "VALUES (:id, 'Ada', 'ada@example.com', 'Reason', 'queued')",
                {"id": str(uuid.uuid4())},
            ),
        )

        # Partial unique index uq_invite_requests_pending_email:
        # blocks second pending row for same email, allows re-apply after approval.
        req_id = str(uuid.uuid4())
        asyncio.run(
            _execute(
                url,
                "INSERT INTO invite_requests (id, applicant_name, email, reason) "
                "VALUES (:id, 'Ada Lovelace', 'ada@example.com', 'Portfolio')",
                {"id": req_id},
            ),
        )
        assert asyncio.run(
            _fails_integrity(
                url,
                "INSERT INTO invite_requests (id, applicant_name, email, reason) "
                "VALUES (:id, 'Ada 2', 'ada@example.com', 'Duplicate')",
                {"id": str(uuid.uuid4())},
            ),
        )

        # FKs ON DELETE SET NULL for reviewed_by -> users.id and
        # issued_invite_id -> invite_codes.id.
        admin_id = str(uuid.uuid4())
        invite_id = str(uuid.uuid4())
        code_hash = hashlib.sha256(b"AETH-23456-789AB-CDEFG-HJKMN").hexdigest()
        asyncio.run(
            _execute(
                url,
                "INSERT INTO users (id, username, password_hash, role) "
                "VALUES (:id, 'admin_232', 'x', 'admin')",
                {"id": admin_id},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "INSERT INTO invite_codes "
                "(id, code_hash, code_prefix, max_uses, created_by) "
                "VALUES (:id, :h, 'AETH-23456', 1, :creator)",
                {"id": invite_id, "h": code_hash, "creator": admin_id},
            ),
        )
        asyncio.run(
            _execute(
                url,
                "UPDATE invite_requests "
                "SET status = 'approved', issued_invite_id = :iid, reviewed_by = :aid "
                "WHERE id = :rid",
                {"iid": invite_id, "aid": admin_id, "rid": req_id},
            ),
        )

        # Now that the prior row is 'approved', a fresh pending row for the same
        # email is permitted by the partial unique index.
        second_req_id = str(uuid.uuid4())
        asyncio.run(
            _execute(
                url,
                "INSERT INTO invite_requests (id, applicant_name, email, reason) "
                "VALUES (:id, 'Ada Again', 'ada@example.com', 'Second request')",
                {"id": second_req_id},
            ),
        )

        # Deleting reviewer sets reviewed_by = NULL; deleting invite sets
        # issued_invite_id = NULL without deleting invite_requests.
        asyncio.run(
            _execute(url, "DELETE FROM users WHERE id = :id", {"id": admin_id}),
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT reviewed_by FROM invite_requests WHERE id = :id",
                    {"id": req_id},
                ),
            )
            is None
        )
        asyncio.run(
            _execute(url, "DELETE FROM invite_codes WHERE id = :id", {"id": invite_id}),
        )
        assert (
            asyncio.run(
                _scalar(
                    url,
                    "SELECT issued_invite_id FROM invite_requests WHERE id = :id",
                    {"id": req_id},
                ),
            )
            is None
        )

        # Clean downgrade to f9c3b1e5a8d2 removes table & all indexes while keeping
        # users / invite_codes intact.
        down = _run_alembic(db_name, "downgrade", PREVIOUS_HEAD_REVISION)
        assert down.returncode == 0, down.stderr
        assert PREVIOUS_HEAD_REVISION in _run_alembic(db_name, "current").stdout
        for obj in (
            "invite_requests",
            "ix_invite_requests_status_created_at",
            "ix_invite_requests_email_lower",
            "uq_invite_requests_pending_email",
            "ix_invite_requests_issued_invite_id",
        ):
            assert not asyncio.run(
                _scalar(url, "SELECT to_regclass(:name) IS NOT NULL", {"name": obj}),
            ), f"{obj} was not dropped on downgrade"
        assert asyncio.run(
            _scalar(url, "SELECT to_regclass('invite_codes') IS NOT NULL", {}),
        )

        # Clean re-upgrade back to head.
        reup = _run_alembic(db_name, "upgrade", "head")
        assert reup.returncode == 0, reup.stderr
        assert (
            f"{INVITE_REQUESTS_HEAD_REVISION} (head)"
            in _run_alembic(db_name, "current").stdout
        )
        assert asyncio.run(
            _scalar(url, "SELECT to_regclass('invite_requests') IS NOT NULL", {}),
        )
    finally:
        _drop_scratch_database(db_name)
