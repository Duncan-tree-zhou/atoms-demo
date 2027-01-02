"""Staged session deletion, WS frames, final delete, and hub close tests."""

import asyncio
import functools
import json
import logging
import os
import subprocess
import sys
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch
from sqlalchemy import func, insert, select, text, update
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    create_async_engine,
)
from starlette.testclient import WebSocketDenialResponse
from starlette.websockets import WebSocket, WebSocketDisconnect

from atoms_backend.db.models.session_model import (
    Message,
    MessageRole,
    Session,
    SessionStatus,
)
from atoms_backend.services import deletion_storage
from atoms_backend.services.deletion import (
    DELETE_STEP_ERROR_MESSAGES,
    DELETE_STEP_IDS,
    DeletionCoordinator,
)
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.settings import settings
from atoms_backend.web.application import get_app
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import authenticated_async_client, authenticated_test_client
from tests.fakes import FakeEngine
from tests.test_publish import FakePublishClient
from tests.ws_helpers import (
    create_ws_session,
    get_messages,
    get_session,
    get_session_row,
    make_ws_app,
    poll_until,
    prepare_test_database,
    prepare_test_database_async,
    recv_status,
    recv_until,
    seed_pending_plan,
    start_pending_execution,
)

LEAK_PATH = "/srv/atoms-secret-dir/private/session"
LEAK_TOKEN = "placeholder-token-123"  # noqa: S105
EXPECTED_LABELS = {
    "take_site_offline": "Take website offline",
    "clean_files": "Clean session files",
    "remove_config": "Remove publication config",
}


def _parse_ts(value: str) -> datetime:
    """Parse a contract ISO UTC timestamp."""
    assert value.endswith("Z")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


async def _run_db(operation: Any) -> Any:
    """Run one short-lived database operation on a fresh async engine."""
    engine = create_async_engine(str(settings.db_url))
    try:
        async with engine.begin() as conn:
            return await operation(conn)
    finally:
        await engine.dispose()


async def _read_db(operation: Any) -> Any:
    """Run one short-lived read-only database operation."""
    engine = create_async_engine(str(settings.db_url))
    try:
        async with engine.connect() as conn:
            return await operation(conn)
    finally:
        await engine.dispose()


def set_session_fields(session_id: str, **values: Any) -> None:
    """Update raw session fields directly in the test database."""

    async def _op(conn: Any) -> None:
        await conn.execute(
            update(Session).where(Session.id == uuid.UUID(session_id)).values(**values),
        )

    asyncio.run(_run_db(_op))


def session_exists(session_id: str) -> bool:
    """Return whether a session row still exists."""

    async def _op(conn: Any) -> bool:
        return (
            await conn.scalar(
                select(func.count())
                .select_from(Session)
                .where(Session.id == uuid.UUID(session_id)),
            )
            == 1
        )

    result: bool = asyncio.run(_read_db(_op))
    return result


def count_messages(session_id: str) -> int:
    """Count message rows still stored for a session."""

    async def _op(conn: Any) -> int:
        count = await conn.scalar(
            select(func.count())
            .select_from(Message)
            .where(Message.session_id == uuid.UUID(session_id)),
        )
        return int(count or 0)

    result: int = asyncio.run(_read_db(_op))
    return result


def insert_message(session_id: str, content: str, role: str = "user") -> None:
    """Insert one message row directly for final-delete assertions."""
    parsed = uuid.UUID(session_id)

    async def _op(conn: Any) -> None:
        await conn.execute(
            insert(Message).values(
                id=uuid.uuid4(),
                session_id=parsed,
                role=MessageRole(role),
                content=content,
                created_at=datetime.now(UTC),
            ),
        )

    asyncio.run(_run_db(_op))


def _pages(data_dir: Path, session_id: str) -> dict[str, Path]:
    """Return all per-session deletion artifact paths."""
    sid = session_id
    return {
        "published": data_dir / "published" / sid,
        "workspace": data_dir / "workspaces" / sid,
        "staging": data_dir / "staging" / sid,
        "backup": data_dir / "staging" / ".publish-backups" / f"{sid}.json",
        "temp_a": data_dir / "staging" / ".publish-backups" / f".{sid}.json.tmp-abc",
        "temp_b": data_dir / "staging" / ".publish-backups" / f".{sid}.json.tmp-def",
        "old": data_dir / "published" / f".{sid}.old-cafe",
    }


def seed_artifacts(data_dir: Path, session_id: str) -> dict[str, Path]:
    """Create all artifacts that staged cleanup must remove for a session."""
    paths = _pages(data_dir, session_id)
    published = paths["published"]
    (published / "assets").mkdir(parents=True, exist_ok=True)
    (published / "index.html").write_text("<html>site</html>", encoding="utf-8")
    (published / "assets" / "app.js").write_text("console.log(1);", encoding="utf-8")
    workspace = paths["workspace"]
    (workspace / ".dsh-home").mkdir(mode=0o700, exist_ok=True)
    (workspace / ".dsh-home" / "state.json").write_text("{}", encoding="utf-8")
    (workspace / "logs").mkdir(exist_ok=True)
    (workspace / "logs" / "publish-1.log").write_text("log", encoding="utf-8")
    (workspace / "app" / "dist").mkdir(exist_ok=True)
    (workspace / "app" / "dist" / "index.html").write_text("built", encoding="utf-8")
    workspace.chmod(0o700)
    staging = paths["staging"]
    (staging / "assets").mkdir(parents=True, exist_ok=True)
    (staging / "index.html").write_text("staged", encoding="utf-8")
    paths["backup"].parent.mkdir(parents=True, exist_ok=True)
    paths["backup"].write_text('{"version":"1"}', encoding="utf-8")
    paths["temp_a"].write_text("tmp-a", encoding="utf-8")
    paths["temp_b"].write_text("tmp-b", encoding="utf-8")
    paths["old"].mkdir(parents=True, exist_ok=True)
    (paths["old"] / "old.html").write_text("old", encoding="utf-8")
    return paths


def assert_consistent_delete_progress(frame: dict[str, Any]) -> None:
    """Validate delete_progress shape and cross-field consistency."""
    assert frame["type"] == "delete_progress"
    steps = frame["steps"]
    assert [step["id"] for step in steps] == list(DELETE_STEP_IDS)
    assert [step["label"] for step in steps] == [
        EXPECTED_LABELS[step_id] for step_id in DELETE_STEP_IDS
    ]
    for step in steps:
        assert step["status"] in {"pending", "active", "done", "error"}
        if "error" in step:
            assert step["status"] == "error"
            assert isinstance(step["error"], str) and step["error"].strip()
    error_steps = [step for step in steps if step["status"] == "error"]
    status = frame["status"]
    if status == "deleting":
        assert "error" not in frame
        assert error_steps == []
        assert frame["current_step"] in DELETE_STEP_IDS
        active = [step for step in steps if step["status"] == "active"]
        assert len(active) == 1
        assert active[0]["id"] == frame["current_step"]
        index = DELETE_STEP_IDS.index(frame["current_step"])
        expected = [
            "done" if i < index else "active" if i == index else "pending"
            for i in range(len(DELETE_STEP_IDS))
        ]
        assert [step["status"] for step in steps] == expected
    elif status == "delete_ready":
        assert frame["current_step"] is None
        assert "error" not in frame
        assert all(step["status"] == "done" for step in steps)
    else:
        assert status == "delete_failed"
        assert frame["current_step"] in DELETE_STEP_IDS
        top_error = frame["error"]
        assert top_error["step"] == frame["current_step"]
        assert top_error["message"].strip()
        assert len(error_steps) == 1
        assert error_steps[0]["id"] == frame["current_step"]
        assert error_steps[0]["error"] == top_error["message"]
        index = DELETE_STEP_IDS.index(frame["current_step"])
        expected = [
            "done" if i < index else "error" if i == index else "pending"
            for i in range(len(DELETE_STEP_IDS))
        ]
        assert [step["status"] for step in steps] == expected


def _deletion_frames_until_status(
    ws: Any,
    status: str,
) -> list[dict[str, Any]]:
    """Read frames until the final status frame for a deletion attempt."""
    return recv_until(
        ws,
        lambda frame: frame.get("type") == "status" and frame.get("status") == status,
    )


def _open_ws(client: TestClient, session_id: str) -> Any:
    """Open a WebSocket and consume its ready frame."""
    return client.websocket_connect(f"/api/sessions/{session_id}/ws")


def _assert_no_leak(text_value: str) -> None:
    """Assert injected secret/path markers never appear in output."""
    assert LEAK_PATH not in text_value
    assert LEAK_TOKEN not in text_value


# ---------------------------------------------------------------------------
# Statuses, serialization, and migration
# ---------------------------------------------------------------------------


def test_session_status_enum_and_deletion_status_serialization() -> None:
    """New deletion statuses exist in the enum and serialize over REST."""
    assert {status.value for status in SessionStatus} == {
        "idle",
        "queued",
        "generating",
        "awaiting_plan",
        "publishing",
        "failed",
        "deleting",
        "delete_ready",
        "delete_failed",
    }
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client, title="deletion-statuses")
        sid = session["id"]
        published_at = datetime(2026, 12, 19, 0, 0, tzinfo=UTC)
        for status in (
            SessionStatus.DELETING,
            SessionStatus.DELETE_READY,
            SessionStatus.DELETE_FAILED,
        ):
            set_session_fields(
                sid,
                status=status,
                published_url=f"https://atoms.treezh.com/p/{sid}/",
                published_at=published_at,
                last_error="status check",
            )
            response = client.get(f"/api/sessions/{sid}")
            assert response.status_code == 200
            data = response.json()
            assert data["status"] == status.value
            assert data["published_url"] == f"https://atoms.treezh.com/p/{sid}/"
            assert _parse_ts(data["published_at"]) == published_at
            assert data["last_error"] == "status check"
            listed = client.get("/api/sessions").json()["sessions"]
            assert any(
                item["id"] == sid and item["status"] == status.value for item in listed
            )
            messages = client.get(f"/api/sessions/{sid}/messages")
            assert messages.status_code == 200
            assert messages.json() == {"messages": []}


def _create_scratch_database(name: str) -> None:
    """Create an empty scratch database for migration smoke tests."""

    async def _op() -> None:
        admin_url = str(settings.db_url.with_path("/postgres"))
        engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as conn:
                await conn.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = :name AND pid <> pg_backend_pid()",
                    ),
                    {"name": name},
                )
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
                await conn.execute(
                    text(
                        f'CREATE DATABASE "{name}" ENCODING "utf8" TEMPLATE template1'
                    ),
                )
        finally:
            await engine.dispose()

    asyncio.run(_op())


def _drop_scratch_database(name: str) -> None:
    """Drop a scratch database after a migration smoke test."""

    async def _op() -> None:
        admin_url = str(settings.db_url.with_path("/postgres"))
        engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as conn:
                await conn.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = :name AND pid <> pg_backend_pid()",
                    ),
                    {"name": name},
                )
                await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
        finally:
            await engine.dispose()

    asyncio.run(_op())


def _scratch_db_url(name: str) -> str:
    """Return the async URL for a scratch database."""
    return str(settings.db_url.with_path(f"/{name}"))


def _run_alembic(db_name: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Run alembic against a scratch database and return its result."""
    env = dict(os.environ)
    env["ATOMS_BACKEND_DB_BASE"] = db_name
    backend_root = Path(__file__).resolve().parents[1]
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "alembic", *args],
        cwd=backend_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )


async def _enum_labels(engine_url: str) -> list[str]:
    """Return session_status enum labels in sort order."""
    engine = create_async_engine(engine_url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT e.enumlabel FROM pg_enum e "
                    "JOIN pg_type t ON e.enumtypid = t.oid "
                    "WHERE t.typname = 'session_status' "
                    "ORDER BY e.enumsortorder",
                ),
            )
            return [str(row[0]) for row in rows]
    finally:
        await engine.dispose()


async def _seed_migration_rows(
    engine_url: str,
    rows: list[dict[str, Any]],
) -> None:
    """Insert raw Session rows into a pre-RBAC scratch migration database."""
    engine = create_async_engine(engine_url)
    try:
        async with engine.begin() as conn:
            now = datetime.now(UTC)
            for row in rows:
                status_val = (
                    row["status"].value
                    if isinstance(row["status"], SessionStatus)
                    else str(row["status"])
                )
                await conn.execute(
                    text(
                        "INSERT INTO sessions "
                        "(id, title, status, published_url, published_at, "
                        "last_error, created_at, updated_at) "
                        "VALUES (:id, :title, :status, :published_url, "
                        ":published_at, :last_error, :created_at, :updated_at)",
                    ),
                    {
                        "id": uuid.UUID(str(row["id"])),
                        "title": str(row.get("title", "migration")),
                        "status": status_val,
                        "published_url": row.get("published_url"),
                        "published_at": row.get("published_at"),
                        "last_error": row.get("last_error"),
                        "created_at": now,
                        "updated_at": now,
                    },
                )
    finally:
        await engine.dispose()


async def _read_migration_rows(
    engine_url: str,
    ids: list[str],
) -> dict[str, dict[str, Any]]:
    """Read Session fields back from a scratch migration database."""
    engine = create_async_engine(engine_url)
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT id, status::text, last_error, published_url, "
                        "published_at, updated_at FROM sessions "
                        "WHERE id = ANY(:ids)",
                    ),
                    {"ids": [uuid.UUID(item) for item in ids]},
                )
            ).all()
            return {
                str(row[0]): {
                    "status": str(row[1]),
                    "last_error": row[2],
                    "published_url": row[3],
                    "published_at": row[4],
                    "updated_at": row[5],
                }
                for row in rows
            }
    finally:
        await engine.dispose()


def test_alembic_migration_upgrade_downgrade_smoke() -> None:  # noqa: PLR0915
    """Deletion enum migration upgrades, maps all deletion rows, and re-upgrades."""
    db_name = "atoms_backend_migration_test_39"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    deleting_id = str(uuid.uuid4())
    ready_id = str(uuid.uuid4())
    failed_delete_id = str(uuid.uuid4())
    failed_control_id = str(uuid.uuid4())
    idle_control_id = str(uuid.uuid4())
    published_at = datetime(2026, 12, 19, 8, 0, 0, tzinfo=UTC)
    published_url = f"https://atoms.treezh.com/p/{deleting_id}/"
    try:
        upgrade = _run_alembic(db_name, "upgrade", "c3d5e7f9a1b2")
        assert upgrade.returncode == 0, upgrade.stderr
        labels = asyncio.run(_enum_labels(url))
        assert labels == [
            "idle",
            "queued",
            "generating",
            "publishing",
            "failed",
            "deleting",
            "delete_ready",
            "delete_failed",
        ]
        current = _run_alembic(db_name, "current")
        assert current.returncode == 0
        assert "c3d5e7f9a1b2" in current.stdout

        rows: list[dict[str, Any]] = [
            {
                "id": deleting_id,
                "status": SessionStatus.DELETING,
                "last_error": None,
                "published_url": published_url,
                "published_at": published_at,
            },
            {
                "id": ready_id,
                "status": SessionStatus.DELETE_READY,
                "last_error": "existing ready error",
            },
            {
                "id": failed_delete_id,
                "status": SessionStatus.DELETE_FAILED,
                "last_error": None,
            },
            {
                "id": failed_control_id,
                "status": SessionStatus.FAILED,
                "last_error": "existing failure",
                "published_url": "https://atoms.treezh.com/p/control/",
            },
            {
                "id": idle_control_id,
                "status": SessionStatus.IDLE,
                "last_error": None,
            },
        ]
        asyncio.run(_seed_migration_rows(url, rows))
        ids = [str(row["id"]) for row in rows]

        downgrade = _run_alembic(db_name, "downgrade", "-1")
        assert downgrade.returncode == 0, downgrade.stderr
        assert asyncio.run(_enum_labels(url)) == [
            "idle",
            "queued",
            "generating",
            "publishing",
            "failed",
        ]
        after = asyncio.run(_read_migration_rows(url, ids))
        assert after[deleting_id]["status"] == "failed"
        assert after[deleting_id]["last_error"]
        assert after[deleting_id]["published_url"] == published_url
        assert after[deleting_id]["published_at"] == published_at
        assert after[ready_id]["status"] == "failed"
        assert after[ready_id]["last_error"] == "existing ready error"
        assert after[failed_delete_id]["status"] == "failed"
        assert after[failed_delete_id]["last_error"]
        assert after[failed_control_id]["status"] == "failed"
        assert after[failed_control_id]["last_error"] == "existing failure"
        assert after[idle_control_id]["status"] == "idle"
        assert after[idle_control_id]["last_error"] is None

        reupgrade = _run_alembic(db_name, "upgrade", "c3d5e7f9a1b2")
        assert reupgrade.returncode == 0, reupgrade.stderr
        assert "delete_ready" in asyncio.run(_enum_labels(url))
        current_after = _run_alembic(db_name, "current")
        assert current_after.returncode == 0
        assert "c3d5e7f9a1b2" in current_after.stdout
        after_reupgrade = asyncio.run(_read_migration_rows(url, ids))
        assert after_reupgrade[ready_id]["status"] == "failed"
        assert after_reupgrade[ready_id]["last_error"] == "existing ready error"
        assert after_reupgrade[idle_control_id]["status"] == "idle"
    finally:
        _drop_scratch_database(db_name)


def test_alembic_upgrade_preserves_rows_from_b7e4c2d91f03() -> None:
    """Upgrading an existing original-head DB leaves original-status rows intact."""
    db_name = "atoms_backend_migration_upgrade_test_39"
    _create_scratch_database(db_name)
    url = _scratch_db_url(db_name)
    row_ids = [str(uuid.uuid4()) for _ in range(5)]
    published_at = datetime(2026, 12, 19, 9, 0, 0, tzinfo=UTC)
    try:
        baseline = _run_alembic(db_name, "upgrade", "b7e4c2d91f03")
        assert baseline.returncode == 0, baseline.stderr
        base_current = _run_alembic(db_name, "current")
        assert base_current.returncode == 0
        assert "b7e4c2d91f03" in base_current.stdout
        assert asyncio.run(_enum_labels(url)) == [
            "idle",
            "queued",
            "generating",
            "publishing",
            "failed",
        ]
        rows: list[dict[str, Any]] = [
            {
                "id": row_ids[0],
                "status": SessionStatus.IDLE,
                "last_error": None,
                "published_url": f"https://atoms.treezh.com/p/{row_ids[0]}/",
                "published_at": published_at,
            },
            {
                "id": row_ids[1],
                "status": SessionStatus.FAILED,
                "last_error": "existing failure",
                "published_url": f"https://atoms.treezh.com/p/{row_ids[1]}/",
                "published_at": published_at,
            },
            {
                "id": row_ids[2],
                "status": SessionStatus.PUBLISHING,
                "last_error": None,
                "published_url": f"https://atoms.treezh.com/p/{row_ids[2]}/",
                "published_at": published_at,
            },
            {
                "id": row_ids[3],
                "status": SessionStatus.QUEUED,
                "last_error": None,
            },
            {
                "id": row_ids[4],
                "status": SessionStatus.GENERATING,
                "last_error": None,
            },
        ]
        asyncio.run(_seed_migration_rows(url, rows))
        before = asyncio.run(_read_migration_rows(url, row_ids))
        upgrade = _run_alembic(db_name, "upgrade", "head")
        assert upgrade.returncode == 0, upgrade.stderr
        assert "f9c3b1e5a8d2 (head)" in _run_alembic(db_name, "current").stdout
        assert asyncio.run(_enum_labels(url)) == [
            "idle",
            "queued",
            "generating",
            "publishing",
            "failed",
            "deleting",
            "delete_ready",
            "delete_failed",
            "awaiting_plan",
        ]
        after = asyncio.run(_read_migration_rows(url, row_ids))
        assert after == before
        assert [after[item]["status"] for item in row_ids] == [
            "idle",
            "failed",
            "publishing",
            "queued",
            "generating",
        ]
    finally:
        _drop_scratch_database(db_name)


# ---------------------------------------------------------------------------
# POST /delete admission, success, failures, retries
# ---------------------------------------------------------------------------


def test_post_delete_404_and_conflict_precedence(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """POST /delete returns contract 404/409 envelopes by status precedence."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        malformed = client.post("/api/sessions/not-a-uuid/delete")
        assert malformed.status_code == 404
        assert malformed.json()["error"]["code"] == "session_not_found"
        unknown = client.post(f"/api/sessions/{uuid.uuid4()}/delete")
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "session_not_found"

        session = create_ws_session(client)
        sid = session["id"]
        cases = (
            (SessionStatus.QUEUED, "turn_in_progress"),
            (SessionStatus.GENERATING, "turn_in_progress"),
            (SessionStatus.PUBLISHING, "publish_in_progress"),
            (SessionStatus.DELETE_READY, "cleanup_already_complete"),
        )
        for status, error_code in cases:
            set_session_fields(
                sid,
                status=status,
                published_url=f"https://atoms.treezh.com/p/{sid}/",
                last_error="keep",
            )
            response = client.post(f"/api/sessions/{sid}/delete")
            assert response.status_code == 409
            assert response.json()["error"]["code"] == error_code
            row = get_session_row(sid)
            assert row["status"] == status.value
            assert row["last_error"] == "keep"

        # A genuine live cleanup (tracked task) still rejects retry POSTs.
        live = create_ws_session(client)
        live_id = live["id"]
        coordinator: DeletionCoordinator = app.state.deletion_coordinator
        original_run_step = coordinator._run_step  # noqa: SLF001
        entered = threading.Event()
        release = threading.Event()

        async def gated_step(*args: Any, **kwargs: Any) -> None:
            entered.set()
            await asyncio.to_thread(release.wait)
            await original_run_step(*args, **kwargs)

        monkeypatch.setattr(coordinator, "_run_step", gated_step)
        try:
            started = client.post(f"/api/sessions/{live_id}/delete")
            assert started.status_code == 202
            assert entered.wait(5.0)
            conflict = client.post(f"/api/sessions/{live_id}/delete")
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "delete_in_progress"
            release.set()
            poll_until(
                lambda: get_session(client, live_id)["status"] == "delete_ready",
                lambda done: done,
            )
        finally:
            release.set()
            monkeypatch.setattr(coordinator, "_run_step", original_run_step)

        for status in (
            SessionStatus.IDLE,
            SessionStatus.FAILED,
            SessionStatus.DELETE_FAILED,
        ):
            set_session_fields(sid, status=status, last_error="stale error")
            response = client.post(f"/api/sessions/{sid}/delete")
            assert response.status_code == 202
            data = response.json()
            assert data["status"] == "deleting"
            assert data["last_error"] is None
            poll_until(
                lambda: get_session(client, sid)["status"] == "delete_ready",
                lambda ready: ready,
            )
            set_session_fields(sid, status=status, last_error="stale error")


def test_staged_deletion_success_frames_files_and_retained_messages(  # noqa: PLR0915
    isolated_data_dir: Path,
) -> None:
    """Full cleanup removes all artifacts and broadcasts exact ordered frames."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client, title="to-delete")
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, sid, "hello")
            recv_status(ws, "idle")
        messages_before = get_messages(client, sid)
        assert [message["role"] for message in messages_before] == ["user", "assistant"]

        published_at = datetime(2026, 12, 19, 1, 2, 3, tzinfo=UTC)
        published_url = f"https://atoms.treezh.com/p/{sid}/"
        set_session_fields(
            sid,
            status=SessionStatus.FAILED,
            published_url=published_url,
            published_at=published_at,
            last_error="stale error",
        )
        seed_artifacts(isolated_data_dir, sid)
        other = create_ws_session(client, title="other")
        other_id = other["id"]
        other_paths = seed_artifacts(isolated_data_dir, other_id)

        before = get_session(client, sid)
        with (
            client.websocket_connect(f"/api/sessions/{sid}/ws") as ws_a,
            client.websocket_connect(f"/api/sessions/{sid}/ws") as ws_b,
            client.websocket_connect(f"/api/sessions/{other_id}/ws") as ws_other,
        ):
            assert ws_a.receive_json()["session"]["status"] == "failed"
            assert ws_b.receive_json()["session"]["status"] == "failed"
            ws_other.receive_json()

            response = client.post(f"/api/sessions/{sid}/delete")
            assert response.status_code == 202
            body = response.json()
            assert body["id"] == sid
            assert body["status"] == "deleting"
            assert body["last_error"] is None
            assert body["published_url"] == published_url
            assert _parse_ts(body["published_at"]) == published_at
            assert _parse_ts(body["updated_at"]) > _parse_ts(before["updated_at"])

            frames_a = _deletion_frames_until_status(ws_a, "delete_ready")
            frames_b = _deletion_frames_until_status(ws_b, "delete_ready")
            assert frames_a == frames_b
            assert messages_before

            assert [frame["type"] for frame in frames_a] == [
                "delete_progress",
                "session",
                "status",
                "delete_progress",
                "delete_progress",
                "delete_progress",
                "session",
                "status",
            ]
            progress_frames = [
                frame for frame in frames_a if frame["type"] == "delete_progress"
            ]
            for frame in progress_frames:
                assert_consistent_delete_progress(frame)
            assert [frame["current_step"] for frame in progress_frames] == [
                "take_site_offline",
                "clean_files",
                "remove_config",
                None,
            ]
            assert [frame["status"] for frame in progress_frames] == [
                "deleting",
                "deleting",
                "deleting",
                "delete_ready",
            ]
            start_snapshot = frames_a[1]["session"]
            assert start_snapshot["status"] == "deleting"
            assert start_snapshot["last_error"] is None
            assert start_snapshot["published_url"] == published_url
            final_snapshot = frames_a[6]["session"]
            assert final_snapshot["status"] == "delete_ready"
            assert final_snapshot["published_url"] is None
            assert final_snapshot["published_at"] is None
            assert final_snapshot["last_error"] is None
            assert _parse_ts(final_snapshot["updated_at"]) > _parse_ts(
                start_snapshot["updated_at"],
            )
            assert frames_a[2] == {
                "type": "status",
                "session_id": sid,
                "status": "deleting",
            }
            assert frames_a[7] == {
                "type": "status",
                "session_id": sid,
                "status": "delete_ready",
            }

            assert get_session(client, sid) == final_snapshot
            assert get_messages(client, sid) == messages_before
            listed = client.get("/api/sessions").json()["sessions"]
            assert any(item["id"] == sid for item in listed)

            for path in _pages(isolated_data_dir, sid).values():
                assert not path.exists() and not path.is_symlink()
            for path in other_paths.values():
                assert path.exists()
            backups = isolated_data_dir / "staging" / ".publish-backups"
            assert (backups / f"{other_id}.json").exists()
            assert not any(sid in entry.name for entry in backups.iterdir())
            assert app.state.deletion_coordinator._tasks == {}  # noqa: SLF001

            start_pending_execution(client, other_id, "hello")
            other_frames = recv_status(ws_other, "idle")
            assert all(frame["type"] != "session_deleted" for frame in other_frames)
            assert get_session(client, other_id)["status"] == "idle"


def test_staged_deletion_unpublished_missing_paths_succeeds(
    isolated_data_dir: Path,
) -> None:
    """Missing published/staging/backup paths are idempotent success."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        assert not (isolated_data_dir / "published").exists()
        response = client.post(f"/api/sessions/{sid}/delete")
        assert response.status_code == 202
        assert response.json()["published_url"] is None
        ready = poll_until(
            lambda: get_session(client, sid),
            lambda item: item["status"] == "delete_ready",
        )
        assert ready["published_url"] is None
        assert ready["published_at"] is None
        assert ready["last_error"] is None
        assert not (isolated_data_dir / "workspaces" / sid).exists()


def test_deletion_progress_is_transient_and_not_replayed_on_reconnect(
    monkeypatch: MonkeyPatch,
) -> None:
    """Reconnect mid-cleanup gets only a ready snapshot, never delete_progress."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        insert_message(sid, "retained")
        set_session_fields(sid, status=SessionStatus.FAILED)
        coordinator: DeletionCoordinator = app.state.deletion_coordinator
        original = coordinator._run_step  # noqa: SLF001
        entered = threading.Event()
        release = threading.Event()

        async def gated_step(*args: Any, **kwargs: Any) -> None:
            entered.set()
            await asyncio.to_thread(release.wait)
            await original(*args, **kwargs)

        monkeypatch.setattr(coordinator, "_run_step", gated_step)
        try:
            with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
                ws.receive_json()
                response = client.post(f"/api/sessions/{sid}/delete")
                assert response.status_code == 202
                start_frames = _deletion_frames_until_status(ws, "deleting")
                assert [frame["type"] for frame in start_frames] == [
                    "delete_progress",
                    "session",
                    "status",
                ]
                assert entered.wait(5.0)
            assert get_session(client, sid)["status"] == "deleting"
            assert get_messages(client, sid)[0]["content"] == "retained"

            with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
                ready = ws.receive_json()
                assert ready["type"] == "ready"
                assert ready["session"]["status"] == "deleting"
                release.set()
                remaining = _deletion_frames_until_status(ws, "delete_ready")
                assert [frame["type"] for frame in remaining] == [
                    "delete_progress",
                    "delete_progress",
                    "delete_progress",
                    "session",
                    "status",
                ]
                progress = [
                    frame for frame in remaining if frame["type"] == "delete_progress"
                ]
                for frame in progress:
                    assert_consistent_delete_progress(frame)
                assert [frame["current_step"] for frame in progress] == [
                    "clean_files",
                    "remove_config",
                    None,
                ]
                assert progress[-1]["status"] == "delete_ready"
                assert still_messages(client, sid) == ["retained"]
        finally:
            release.set()
            monkeypatch.setattr(coordinator, "_run_step", original)


def still_messages(client: TestClient, session_id: str) -> list[str]:
    """Return retained message contents via the REST endpoint."""
    return [message["content"] for message in get_messages(client, session_id)]


@pytest.mark.parametrize(
    ("failing_step", "fail_index", "expected_message"),
    [
        ("take_site_offline", 0, DELETE_STEP_ERROR_MESSAGES["take_site_offline"]),
        ("clean_files", 1, DELETE_STEP_ERROR_MESSAGES["clean_files"]),
        ("remove_config", 2, DELETE_STEP_ERROR_MESSAGES["remove_config"]),
    ],
)
def test_deletion_step_failure_state_frames_retry_and_sanitization(  # noqa: C901, PLR0915, PLR0917
    failing_step: str,
    fail_index: int,
    expected_message: str,
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failure at each step stops remaining work, sanitizes, and retries clean."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client, title=f"fail-{failing_step}")
        sid = session["id"]
        insert_message(sid, "keep me")
        published_at = datetime(2026, 12, 19, 2, 0, 0, tzinfo=UTC)
        published_url = f"https://atoms.treezh.com/p/{sid}/"
        set_session_fields(
            sid,
            status=SessionStatus.FAILED,
            published_url=published_url,
            published_at=published_at,
            last_error="stale error",
        )
        paths = seed_artifacts(isolated_data_dir, sid)
        coordinator: DeletionCoordinator = app.state.deletion_coordinator

        original_fs: Any = None
        original_ready: Any = None
        if fail_index == 0:
            original_fs = deletion_storage.remove_published_site

            def failing_published(_workspace: Any, _parsed: Any) -> None:
                raise OSError(f"{LEAK_PATH} token={LEAK_TOKEN}")

            monkeypatch.setattr(
                deletion_storage,
                "remove_published_site",
                failing_published,
            )
        elif fail_index == 1:
            original_fs = deletion_storage.remove_session_files

            def failing_files(_workspace: Any, _parsed: Any) -> None:
                raise OSError(f"{LEAK_PATH} token={LEAK_TOKEN}")

            monkeypatch.setattr(
                deletion_storage,
                "remove_session_files",
                failing_files,
            )
        else:
            original_ready = coordinator._persist_delete_ready  # noqa: SLF001

            async def failing_ready(_session_id: str) -> dict[str, Any]:
                raise RuntimeError(f"{LEAK_PATH} token={LEAK_TOKEN}")

            monkeypatch.setattr(coordinator, "_persist_delete_ready", failing_ready)

        with (
            caplog.at_level(logging.ERROR),
            client.websocket_connect(f"/api/sessions/{sid}/ws") as ws,
        ):
            assert ws.receive_json()["session"]["status"] == "failed"
            before = get_session(client, sid)
            response = client.post(f"/api/sessions/{sid}/delete")
            assert response.status_code == 202
            body = response.json()
            assert body["status"] == "deleting"
            assert body["last_error"] is None
            assert body["published_url"] == published_url
            assert _parse_ts(body["published_at"]) == published_at
            assert _parse_ts(body["updated_at"]) > _parse_ts(before["updated_at"])
            _assert_no_leak(response.text)

            frames = _deletion_frames_until_status(ws, "delete_failed")
            expected_types = (
                ["delete_progress", "session", "status"]
                + ["delete_progress"] * fail_index
                + ["delete_progress", "session", "status"]
            )
            assert [frame["type"] for frame in frames] == expected_types
            progress_frames = [
                frame for frame in frames if frame["type"] == "delete_progress"
            ]
            for frame in progress_frames:
                assert_consistent_delete_progress(frame)
                _assert_no_leak(json.dumps(frame))
            failure_progress = progress_frames[-1]
            assert failure_progress["status"] == "delete_failed"
            assert failure_progress["current_step"] == failing_step
            assert failure_progress["error"] == {
                "step": failing_step,
                "message": expected_message,
            }
            failed_step_entry = failure_progress["steps"][fail_index]
            assert failed_step_entry["status"] == "error"
            assert failed_step_entry["error"] == expected_message
            failure_session = frames[-2]["session"]
            assert failure_session["status"] == "delete_failed"
            assert failure_session["last_error"] == expected_message
            assert failure_session["published_url"] == published_url
            assert _parse_ts(failure_session["published_at"]) == published_at
            assert _parse_ts(failure_session["updated_at"]) > _parse_ts(
                body["updated_at"],
            )
            assert frames[-1] == {
                "type": "status",
                "session_id": sid,
                "status": "delete_failed",
            }
            _assert_no_leak(json.dumps(frames))

            row = get_session_row(sid)
            assert row["status"] == "delete_failed"
            assert row["last_error"] == expected_message
            assert row["published_url"] == published_url
            assert row["published_at"] == published_at

            if fail_index == 0:
                assert all(path.exists() for path in paths.values())
            elif fail_index == 1:
                assert not paths["published"].exists()
                assert paths["workspace"].exists()
                assert paths["staging"].exists()
                assert paths["backup"].exists()
                assert paths["old"].exists()
            else:
                assert all(not path.exists() for path in paths.values())

            _assert_no_leak(caplog.text)

            if original_fs is not None:
                if fail_index == 0:
                    monkeypatch.setattr(
                        deletion_storage,
                        "remove_published_site",
                        original_fs,
                    )
                else:
                    monkeypatch.setattr(
                        deletion_storage,
                        "remove_session_files",
                        original_fs,
                    )
            if original_ready is not None:
                monkeypatch.setattr(
                    coordinator,
                    "_persist_delete_ready",
                    original_ready,
                )

            retry = client.post(f"/api/sessions/{sid}/delete")
            assert retry.status_code == 202
            retry_body = retry.json()
            assert retry_body["status"] == "deleting"
            assert retry_body["last_error"] is None
            assert retry_body["published_url"] == published_url

            retry_frames = _deletion_frames_until_status(ws, "delete_ready")
            assert [frame["type"] for frame in retry_frames] == [
                "delete_progress",
                "session",
                "status",
                "delete_progress",
                "delete_progress",
                "delete_progress",
                "session",
                "status",
            ]
            retry_progress = [
                frame for frame in retry_frames if frame["type"] == "delete_progress"
            ]
            for frame in retry_progress:
                assert_consistent_delete_progress(frame)
                _assert_no_leak(json.dumps(frame))
            first_retry = retry_progress[0]
            assert first_retry["status"] == "deleting"
            assert first_retry["current_step"] == "take_site_offline"
            assert [step["status"] for step in first_retry["steps"]] == [
                "active",
                "pending",
                "pending",
            ]
            assert all("error" not in step for step in first_retry["steps"])
            done = get_session(client, sid)
            assert done["status"] == "delete_ready"
            assert done["published_url"] is None
            assert done["published_at"] is None
            assert done["last_error"] is None
            assert all(not path.exists() for path in paths.values())
            assert count_messages(sid) == 1
            assert coordinator._tasks == {}  # noqa: SLF001


def test_deletion_failure_persist_retries_transient_db_error(
    monkeypatch: MonkeyPatch,
) -> None:
    """A transient DB error while recording failure is retried and broadcast."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        coordinator: DeletionCoordinator = app.state.deletion_coordinator
        original_fs = deletion_storage.remove_published_site
        original_persist = coordinator._persist_delete_failed  # noqa: SLF001
        attempts = {"count": 0}

        def failing_step(_workspace: Any, _parsed: Any) -> None:
            raise OSError("simulated filesystem error")

        async def flaky_persist(
            session_id: str,
            message: str,
        ) -> Any:
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("simulated transient DB error")
            return await original_persist(session_id, message)

        monkeypatch.setattr(deletion_storage, "remove_published_site", failing_step)
        monkeypatch.setattr(coordinator, "_persist_delete_failed", flaky_persist)
        try:
            with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
                ws.receive_json()
                response = client.post(f"/api/sessions/{sid}/delete")
                assert response.status_code == 202
                frames = _deletion_frames_until_status(ws, "delete_failed")
                assert frames[-1]["status"] == "delete_failed"
                assert (
                    frames[-2]["session"]["last_error"]
                    == (DELETE_STEP_ERROR_MESSAGES["take_site_offline"])
                )
                assert attempts["count"] >= 2
                assert get_session(client, sid)["status"] == "delete_failed"
        finally:
            monkeypatch.setattr(deletion_storage, "remove_published_site", original_fs)
            monkeypatch.setattr(coordinator, "_persist_delete_failed", original_persist)


def test_deletion_failure_persist_prolonged_outage_broadcasts_and_reconciles(
    monkeypatch: MonkeyPatch,
) -> None:
    """A prolonged failure-persistence outage broadcasts status and reconciles."""
    prepare_test_database()
    app, _fake = make_ws_app()
    attempts = {"count": 0}
    runtime: dict[str, Any] = {}
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        coordinator: DeletionCoordinator = app.state.deletion_coordinator
        original_fs = deletion_storage.remove_published_site
        original_persist = coordinator._persist_delete_failed  # noqa: SLF001

        def failing_step(_workspace: Any, _parsed: Any) -> None:
            raise OSError("simulated filesystem error")

        async def always_fail(_session_id: str, _message: str) -> Any:
            attempts["count"] += 1
            raise RuntimeError("simulated prolonged DB outage")

        monkeypatch.setattr(deletion_storage, "remove_published_site", failing_step)
        monkeypatch.setattr(coordinator, "_persist_delete_failed", always_fail)
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            response = client.post(f"/api/sessions/{sid}/delete")
            assert response.status_code == 202
            frames = _deletion_frames_until_status(ws, "delete_failed")
            assert [frame["type"] for frame in frames] == [
                "delete_progress",
                "session",
                "status",
                "delete_progress",
                "status",
            ]
            progress = [f for f in frames if f["type"] == "delete_progress"]
            for frame in progress:
                assert_consistent_delete_progress(frame)
            assert progress[-1]["current_step"] == "take_site_offline"
            assert frames[-1] == {
                "type": "status",
                "session_id": sid,
                "status": "delete_failed",
            }
            assert attempts["count"] == 3
            assert get_session_row(sid)["status"] == "deleting"
        runtime["original_fs"] = original_fs
        runtime["original_persist"] = original_persist
        monkeypatch.setattr(
            deletion_storage,
            "remove_published_site",
            runtime["original_fs"],
        )
        monkeypatch.setattr(
            coordinator,
            "_persist_delete_failed",
            runtime["original_persist"],
        )
    row = get_session_row(sid)
    assert row["status"] == "delete_failed"
    assert row["last_error"]
    assert "server shutdown" in row["last_error"]


def test_deletion_remove_config_ambiguous_commit_is_treated_as_ready(
    monkeypatch: MonkeyPatch,
) -> None:
    """If the delete_ready commit landed but raised, completion is broadcast."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        coordinator: DeletionCoordinator = app.state.deletion_coordinator
        original = coordinator._persist_delete_ready  # noqa: SLF001

        async def commit_then_raise(session_id: str) -> dict[str, Any]:
            await original(session_id)
            raise RuntimeError("lost acknowledgement after commit")

        monkeypatch.setattr(coordinator, "_persist_delete_ready", commit_then_raise)
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            response = client.post(f"/api/sessions/{sid}/delete")
            assert response.status_code == 202
            frames = _deletion_frames_until_status(ws, "delete_ready")
            assert [frame["type"] for frame in frames] == [
                "delete_progress",
                "session",
                "status",
                "delete_progress",
                "delete_progress",
                "delete_progress",
                "session",
                "status",
            ]
            assert frames[-2]["session"]["status"] == "delete_ready"
            assert get_session(client, sid)["status"] == "delete_ready"


def test_admission_commit_ack_loss_recovers_and_completes(  # noqa: PLR0915
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A lost ack on POST /delete admission still starts cleanup and returns 202."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        published_at = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)
        published_url = f"https://atoms.treezh.com/p/{sid}/"
        set_session_fields(
            sid,
            status=SessionStatus.FAILED,
            published_url=published_url,
            published_at=published_at,
            last_error="stale error",
        )
        paths = seed_artifacts(isolated_data_dir, sid)
        coordinator: DeletionCoordinator = app.state.deletion_coordinator
        original_commit = AsyncSession.commit
        calls = {"count": 0}

        async def landed_then_raise(_self: AsyncSession) -> None:
            calls["count"] += 1
            await original_commit(_self)
            if calls["count"] == 1:
                raise RuntimeError(f"{LEAK_PATH} token={LEAK_TOKEN}")

        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "commit", landed_then_raise)
            with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
                assert ws.receive_json()["session"]["status"] == "failed"
                response = client.post(f"/api/sessions/{sid}/delete")
                assert response.status_code == 202
                body = response.json()
                assert body["status"] == "deleting"
                assert body["last_error"] is None
                assert body["published_url"] == published_url
                assert _parse_ts(body["published_at"]) == published_at
                _assert_no_leak(response.text)

                frames = _deletion_frames_until_status(ws, "delete_ready")
                assert [frame["type"] for frame in frames] == [
                    "delete_progress",
                    "session",
                    "status",
                    "delete_progress",
                    "delete_progress",
                    "delete_progress",
                    "session",
                    "status",
                ]
                progress = [
                    frame for frame in frames if frame["type"] == "delete_progress"
                ]
                for frame in progress:
                    assert_consistent_delete_progress(frame)
                assert [frame["current_step"] for frame in progress] == [
                    "take_site_offline",
                    "clean_files",
                    "remove_config",
                    None,
                ]
                assert frames[1]["session"]["status"] == "deleting"
                assert frames[1]["session"]["published_url"] == published_url
                assert frames[-2]["session"]["status"] == "delete_ready"
                assert frames[-2]["session"]["published_url"] is None
                assert frames[-2]["session"]["published_at"] is None
                assert frames[-2]["session"]["last_error"] is None
                _assert_no_leak(json.dumps(frames))
        assert calls["count"] >= 2
        assert AsyncSession.commit is original_commit
        poll_until(lambda: coordinator._tasks == {}, lambda done: done)  # noqa: SLF001
        stored = get_session(client, sid)
        assert stored["status"] == "delete_ready"
        assert stored["published_url"] is None
        assert stored["published_at"] is None
        assert stored["last_error"] is None
        assert all(not path.exists() for path in paths.values())
        retry = client.post(f"/api/sessions/{sid}/delete")
        assert retry.status_code == 409
        assert retry.json()["error"]["code"] == "cleanup_already_complete"
        final = client.delete(f"/api/sessions/{sid}")
        assert final.status_code == 204
        assert not session_exists(sid)


def test_orphaned_deleting_row_self_heals_on_post_delete(
    isolated_data_dir: Path,
) -> None:
    """A deleting row with no live cleanup task restarts cleanup on retry POST."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        published_at = datetime(2026, 12, 19, 11, 0, 0, tzinfo=UTC)
        published_url = f"https://atoms.treezh.com/p/{sid}/"
        set_session_fields(
            sid,
            status=SessionStatus.DELETING,
            published_url=published_url,
            published_at=published_at,
            last_error="stale orphan error",
        )
        paths = seed_artifacts(isolated_data_dir, sid)
        coordinator: DeletionCoordinator = app.state.deletion_coordinator
        assert coordinator._tasks == {}  # noqa: SLF001
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["session"]["status"] == "deleting"
            response = client.post(f"/api/sessions/{sid}/delete")
            assert response.status_code == 202
            body = response.json()
            assert body["status"] == "deleting"
            assert body["last_error"] is None
            assert body["published_url"] == published_url
            assert _parse_ts(body["published_at"]) == published_at

            frames = _deletion_frames_until_status(ws, "delete_ready")
            assert [frame["type"] for frame in frames] == [
                "delete_progress",
                "session",
                "status",
                "delete_progress",
                "delete_progress",
                "delete_progress",
                "session",
                "status",
            ]
            progress = [frame for frame in frames if frame["type"] == "delete_progress"]
            for frame in progress:
                assert_consistent_delete_progress(frame)
            assert progress[0]["current_step"] == "take_site_offline"
            assert frames[1]["session"]["last_error"] is None
            assert frames[-2]["session"]["status"] == "delete_ready"
            assert frames[-2]["session"]["published_url"] is None
        poll_until(lambda: coordinator._tasks == {}, lambda done: done)  # noqa: SLF001
        stored = get_session(client, sid)
        assert stored["status"] == "delete_ready"
        assert stored["last_error"] is None
        assert all(not path.exists() for path in paths.values())
        final = client.delete(f"/api/sessions/{sid}")
        assert final.status_code == 204
        assert not session_exists(sid)


def test_deletion_remove_config_landed_commit_with_failed_snapshot_read_stays_ready(  # noqa: PLR0915
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A landed delete_ready commit is not overwritten when observation read fails."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        insert_message(sid, "keep")
        published_at = datetime(2026, 12, 19, 12, 0, 0, tzinfo=UTC)
        published_url = f"https://atoms.treezh.com/p/{sid}/"
        set_session_fields(
            sid,
            status=SessionStatus.FAILED,
            published_url=published_url,
            published_at=published_at,
            last_error="stale error",
        )
        paths = seed_artifacts(isolated_data_dir, sid)
        coordinator: DeletionCoordinator = app.state.deletion_coordinator
        original_ready = coordinator._persist_delete_ready  # noqa: SLF001
        original_persist_failed = coordinator._persist_delete_failed  # noqa: SLF001
        observed: list[Any] = []

        async def landed_then_raise(session_id: str) -> dict[str, Any]:
            await original_ready(session_id)
            raise RuntimeError(f"{LEAK_PATH} token={LEAK_TOKEN}")

        async def failed_snapshot(_session_id: str) -> dict[str, Any] | None:
            return None

        async def spy_persist_failed(session_id: str, message: str) -> Any:
            outcome = await original_persist_failed(session_id, message)
            observed.append(outcome)
            return outcome

        monkeypatch.setattr(coordinator, "_persist_delete_ready", landed_then_raise)
        monkeypatch.setattr(
            coordinator,
            "_load_delete_ready_snapshot",
            failed_snapshot,
        )
        monkeypatch.setattr(
            coordinator,
            "_persist_delete_failed",
            spy_persist_failed,
        )
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            response = client.post(f"/api/sessions/{sid}/delete")
            assert response.status_code == 202
            frames = _deletion_frames_until_status(ws, "delete_ready")
            assert [frame["type"] for frame in frames] == [
                "delete_progress",
                "session",
                "status",
                "delete_progress",
                "delete_progress",
                "delete_progress",
                "session",
                "status",
            ]
            progress = [frame for frame in frames if frame["type"] == "delete_progress"]
            for frame in progress:
                assert_consistent_delete_progress(frame)
            assert [frame["status"] for frame in progress] == [
                "deleting",
                "deleting",
                "deleting",
                "delete_ready",
            ]
            assert progress[-1]["current_step"] is None
            assert frames[-2]["session"]["status"] == "delete_ready"
            assert frames[-2]["session"]["published_url"] is None
            assert frames[-2]["session"]["published_at"] is None
            assert frames[-2]["session"]["last_error"] is None
            assert all(
                not (
                    frame["type"] == "delete_progress"
                    and frame["status"] == "delete_failed"
                )
                for frame in frames
            )
            assert all(
                not (frame["type"] == "status" and frame["status"] == "delete_failed")
                for frame in frames
            )
            _assert_no_leak(json.dumps(frames))
        poll_until(lambda: coordinator._tasks == {}, lambda done: done)  # noqa: SLF001
        assert observed
        assert observed[0].already_ready is True
        assert observed[0].session_json is not None
        row = get_session_row(sid)
        assert row["status"] == "delete_ready"
        assert row["published_url"] is None
        assert row["published_at"] is None
        assert row["last_error"] is None
        assert count_messages(sid) == 1
        assert all(not path.exists() for path in paths.values())


def test_deletion_remove_config_commit_failure_rolls_back_fields(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A real commit failure at step 3 rolls back and keeps publication fields."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        insert_message(sid, "retained")
        published_at = datetime(2026, 12, 19, 2, 30, 0, tzinfo=UTC)
        published_url = f"https://atoms.treezh.com/p/{sid}/"
        set_session_fields(
            sid,
            status=SessionStatus.FAILED,
            published_url=published_url,
            published_at=published_at,
            last_error="stale error",
        )
        paths = seed_artifacts(isolated_data_dir, sid)
        original_commit = AsyncSession.commit
        calls = {"count": 0}

        async def fail_second_commit(_self: AsyncSession) -> None:
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError(f"{LEAK_PATH} token={LEAK_TOKEN}")
            await original_commit(_self)

        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "commit", fail_second_commit)
            with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
                ws.receive_json()
                response = client.post(f"/api/sessions/{sid}/delete")
                assert response.status_code == 202
                frames = _deletion_frames_until_status(ws, "delete_failed")
                progress = [
                    frame for frame in frames if frame["type"] == "delete_progress"
                ]
                for frame in progress:
                    assert_consistent_delete_progress(frame)
                assert progress[-1]["current_step"] == "remove_config"
                assert frames[-2]["session"]["status"] == "delete_failed"
                assert (
                    frames[-2]["session"]["last_error"]
                    == (DELETE_STEP_ERROR_MESSAGES["remove_config"])
                )
                assert frames[-2]["session"]["published_url"] == published_url
                assert _parse_ts(frames[-2]["session"]["published_at"]) == published_at
                _assert_no_leak(json.dumps(frames))
                _assert_no_leak(response.text)
        assert AsyncSession.commit is original_commit
        row = get_session_row(sid)
        assert row["status"] == "delete_failed"
        assert row["last_error"] == DELETE_STEP_ERROR_MESSAGES["remove_config"]
        assert row["published_url"] == published_url
        assert row["published_at"] == published_at
        assert all(not path.exists() for path in paths.values())
        assert count_messages(sid) == 1


def test_deletion_cleanup_symlink_file_safety_and_other_sessions(
    isolated_data_dir: Path,
) -> None:
    """Symlinks/files at artifact paths are unlinked, never followed."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        set_session_fields(sid, status=SessionStatus.FAILED)
        paths = _pages(isolated_data_dir, sid)
        outside = isolated_data_dir.parent / "outside-39"
        outside_dir = outside / "dir"
        outside_dir.mkdir(parents=True)
        (outside_dir / "sentinel.txt").write_text("keep", encoding="utf-8")
        outside_file = outside / "keep.json"
        outside_file.write_text("keep", encoding="utf-8")
        outside_old = outside / "old-dir"
        outside_old.mkdir()
        (outside_old / "sentinel.html").write_text("keep", encoding="utf-8")
        published_root = isolated_data_dir / "published"
        published_root.mkdir(parents=True, exist_ok=True)
        staging_root = isolated_data_dir / "staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        backups_root = staging_root / ".publish-backups"
        backups_root.mkdir(parents=True)
        paths["published"].symlink_to(outside_dir)
        paths["staging"].symlink_to(outside_dir)
        paths["backup"].symlink_to(outside_file)
        paths["temp_a"].symlink_to(outside_file)
        paths["temp_b"].write_text("regular temp", encoding="utf-8")
        paths["old"].symlink_to(outside_old)
        (published_root / f".{sid}.old-file").write_text(
            "regular old", encoding="utf-8"
        )
        other = create_ws_session(client)
        other_id = other["id"]
        other_paths = seed_artifacts(isolated_data_dir, other_id)

        response = client.post(f"/api/sessions/{sid}/delete")
        assert response.status_code == 202
        ready = poll_until(
            lambda: get_session(client, sid),
            lambda item: item["status"] == "delete_ready",
        )
        assert ready["status"] == "delete_ready"
        for path in _pages(isolated_data_dir, sid).values():
            assert not path.exists() and not path.is_symlink()
        assert not (published_root / f".{sid}.old-file").exists()
        assert (outside_dir / "sentinel.txt").read_text(encoding="utf-8") == "keep"
        assert outside_file.read_text(encoding="utf-8") == "keep"
        assert (outside_old / "sentinel.html").read_text(encoding="utf-8") == "keep"
        for path in other_paths.values():
            assert path.exists()
        assert get_session(client, other_id)["status"] == "idle"


@pytest.mark.parametrize(
    ("root_name", "failing_step", "fail_index", "expected_message"),
    [
        (
            "published",
            "take_site_offline",
            0,
            DELETE_STEP_ERROR_MESSAGES["take_site_offline"],
        ),
        (
            "workspaces",
            "clean_files",
            1,
            DELETE_STEP_ERROR_MESSAGES["clean_files"],
        ),
        (
            "staging",
            "clean_files",
            1,
            DELETE_STEP_ERROR_MESSAGES["clean_files"],
        ),
    ],
)
def test_deletion_cleanup_refuses_symlinked_root_and_preserves_outside(  # noqa: PLR0915
    root_name: str,
    failing_step: str,
    fail_index: int,
    expected_message: str,
    isolated_data_dir: Path,
) -> None:
    """A symlinked data root fails safely and retry succeeds after root restore."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        published_at = datetime(2026, 12, 19, 3, 0, 0, tzinfo=UTC)
        published_url = f"https://atoms.treezh.com/p/{sid}/"
        set_session_fields(
            sid,
            status=SessionStatus.FAILED,
            published_url=published_url,
            published_at=published_at,
        )
        paths = seed_artifacts(isolated_data_dir, sid)
        outside = isolated_data_dir.parent / f"outside-root-{root_name}"
        decoy = outside / sid
        decoy.mkdir(parents=True)
        (decoy / "sentinel.txt").write_text("keep", encoding="utf-8")
        (outside / "sentinel.txt").write_text("keep", encoding="utf-8")
        root = isolated_data_dir / root_name
        saved_root = isolated_data_dir / f"{root_name}-saved"
        root.rename(saved_root)
        root.symlink_to(outside)
        coordinator: DeletionCoordinator = app.state.deletion_coordinator

        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            response = client.post(f"/api/sessions/{sid}/delete")
            assert response.status_code == 202
            frames = _deletion_frames_until_status(ws, "delete_failed")
            expected_types = (
                ["delete_progress", "session", "status"]
                + ["delete_progress"] * fail_index
                + ["delete_progress", "session", "status"]
            )
            assert [frame["type"] for frame in frames] == expected_types
            progress = [frame for frame in frames if frame["type"] == "delete_progress"]
            for frame in progress:
                assert_consistent_delete_progress(frame)
            assert progress[-1]["current_step"] == failing_step
            assert progress[-1]["error"] == {
                "step": failing_step,
                "message": expected_message,
            }
            assert frames[-2]["session"]["status"] == "delete_failed"
            assert frames[-2]["session"]["last_error"] == expected_message
            assert frames[-2]["session"]["published_url"] == published_url
            assert _parse_ts(frames[-2]["session"]["published_at"]) == published_at
        poll_until(lambda: coordinator._tasks == {}, lambda done: done)  # noqa: SLF001
        row = get_session_row(sid)
        assert row["status"] == "delete_failed"
        assert row["published_url"] == published_url
        assert (decoy / "sentinel.txt").read_text(encoding="utf-8") == "keep"
        assert (outside / "sentinel.txt").read_text(encoding="utf-8") == "keep"
        assert root.is_symlink()
        if root_name == "published":
            assert (saved_root / sid / "index.html").exists()
        else:
            assert not paths["published"].exists()
        if root_name == "workspaces":
            assert (saved_root / sid).exists()
        if root_name == "staging":
            assert (saved_root / sid).exists()
            assert not paths["workspace"].exists()

        # Retry while the symlinked root remains is safe and preserves outside.
        retry_failed = client.post(f"/api/sessions/{sid}/delete")
        assert retry_failed.status_code == 202
        poll_until(
            lambda: (
                get_session(client, sid)["status"] == "delete_failed"
                and coordinator._tasks == {}  # noqa: SLF001
            ),
            lambda done: done,
        )
        assert (decoy / "sentinel.txt").read_text(encoding="utf-8") == "keep"
        assert (outside / "sentinel.txt").read_text(encoding="utf-8") == "keep"

        # Restoring the real root makes the next retry succeed cleanly.
        root.unlink()
        saved_root.rename(root)
        final_retry = client.post(f"/api/sessions/{sid}/delete")
        assert final_retry.status_code == 202
        ready = poll_until(
            lambda: get_session(client, sid),
            lambda item: item["status"] == "delete_ready",
        )
        assert ready["status"] == "delete_ready"
        assert ready["published_url"] is None
        assert ready["published_at"] is None
        assert ready["last_error"] is None
        assert all(
            not path.exists() and not path.is_symlink() for path in paths.values()
        )
        assert (decoy / "sentinel.txt").read_text(encoding="utf-8") == "keep"
        assert (outside / "sentinel.txt").read_text(encoding="utf-8") == "keep"
        poll_until(lambda: coordinator._tasks == {}, lambda done: done)  # noqa: SLF001


# ---------------------------------------------------------------------------
# Final DELETE
# ---------------------------------------------------------------------------


def test_final_delete_404_and_status_conflicts() -> None:
    """DELETE /sessions/{id} enforces 404/409 precedence and delete_ready only."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        malformed = client.delete("/api/sessions/not-a-uuid")
        assert malformed.status_code == 404
        assert malformed.json()["error"]["code"] == "session_not_found"
        unknown = client.delete(f"/api/sessions/{uuid.uuid4()}")
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "session_not_found"

        session = create_ws_session(client)
        sid = session["id"]
        for status in (
            SessionStatus.IDLE,
            SessionStatus.FAILED,
            SessionStatus.QUEUED,
            SessionStatus.GENERATING,
            SessionStatus.PUBLISHING,
            SessionStatus.DELETE_FAILED,
        ):
            set_session_fields(sid, status=status)
            response = client.delete(f"/api/sessions/{sid}")
            assert response.status_code == 409
            assert response.json()["error"]["code"] == "cleanup_required"
            assert session_exists(sid)

        set_session_fields(sid, status=SessionStatus.DELETING)
        deleting = client.delete(f"/api/sessions/{sid}")
        assert deleting.status_code == 409
        assert deleting.json()["error"]["code"] == "delete_in_progress"
        assert session_exists(sid)

        set_session_fields(sid, status=SessionStatus.DELETE_READY)
        done = client.delete(f"/api/sessions/{sid}")
        assert done.status_code == 204
        assert done.content == b""
        assert not session_exists(sid)
        missing_again = client.delete(f"/api/sessions/{sid}")
        assert missing_again.status_code == 404
        assert missing_again.json()["error"]["code"] == "session_not_found"


def test_final_delete_204_broadcast_flush_close_and_other_session(
    isolated_data_dir: Path,
) -> None:
    """Final delete removes residuals, commits, flushes then closes sockets."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client, title="final")
        sid = session["id"]
        insert_message(sid, "first message")
        insert_message(sid, "assistant reply", role="assistant")
        set_session_fields(
            sid,
            status=SessionStatus.DELETE_READY,
            published_url=None,
            published_at=None,
        )
        paths = seed_artifacts(isolated_data_dir, sid)
        other = create_ws_session(client)
        other_id = other["id"]
        other_paths = seed_artifacts(isolated_data_dir, other_id)

        with (
            client.websocket_connect(f"/api/sessions/{sid}/ws") as ws_a,
            client.websocket_connect(f"/api/sessions/{sid}/ws") as ws_b,
            client.websocket_connect(f"/api/sessions/{other_id}/ws") as ws_other,
        ):
            assert ws_a.receive_json()["session"]["status"] == "delete_ready"
            assert ws_b.receive_json()["session"]["status"] == "delete_ready"
            ws_other.receive_json()

            response = client.delete(f"/api/sessions/{sid}")
            assert response.status_code == 204
            assert response.content == b""

            for ws in (ws_a, ws_b):
                frame = ws.receive_json()
                assert frame == {"type": "session_deleted", "session_id": sid}
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_json()

            assert not session_exists(sid)
            assert count_messages(sid) == 0
            for path in paths.values():
                assert not path.exists() and not path.is_symlink()
            for path in other_paths.values():
                assert path.exists()

            for endpoint in (
                f"/api/sessions/{sid}",
                f"/api/sessions/{sid}/messages",
            ):
                missing = client.get(endpoint)
                assert missing.status_code == 404
                assert missing.json()["error"]["code"] == "session_not_found"
            listed = client.get("/api/sessions").json()["sessions"]
            assert all(item["id"] != sid for item in listed)
            with (
                pytest.raises(WebSocketDenialResponse) as exc_info,
                client.websocket_connect(f"/api/sessions/{sid}/ws") as ws_gone,
            ):
                ws_gone.receive_json()
            assert exc_info.value.status_code == 404
            assert exc_info.value.json()["error"]["code"] == "session_not_found"

            start_pending_execution(client, other_id, "hello")
            other_frames = recv_status(ws_other, "idle")
            assert all(frame["type"] != "session_deleted" for frame in other_frames)
            assert get_session(client, other_id)["status"] == "idle"
            assert app.state.session_hub.connection_count(sid) == 0


def test_final_delete_residual_failure_returns_500_and_keeps_ready(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A residual cleanup failure returns 500 and keeps the session delete_ready."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        insert_message(sid, "still here")
        set_session_fields(sid, status=SessionStatus.DELETE_READY)
        seed_artifacts(isolated_data_dir, sid)
        original = deletion_storage.remove_residual_files

        def failing_residual(_workspace: Any, _parsed: Any) -> None:
            raise OSError(f"{LEAK_PATH} token={LEAK_TOKEN}")

        monkeypatch.setattr(deletion_storage, "remove_residual_files", failing_residual)
        try:
            response = client.delete(f"/api/sessions/{sid}")
            assert response.status_code == 500
            data = response.json()
            assert data["error"]["code"] == "internal_error"
            _assert_no_leak(response.text)
            assert session_exists(sid)
            stored = get_session(client, sid)
            assert stored["status"] == "delete_ready"
            assert count_messages(sid) == 1
        finally:
            monkeypatch.setattr(deletion_storage, "remove_residual_files", original)

        retry = client.delete(f"/api/sessions/{sid}")
        assert retry.status_code == 204
        assert retry.content == b""
        assert not session_exists(sid)
        assert count_messages(sid) == 0


def test_final_delete_db_failure_rolls_back_and_keeps_ready(
    monkeypatch: MonkeyPatch,
) -> None:
    """A DB commit failure rolls back both deletes and keeps delete_ready."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        insert_message(sid, "row")
        set_session_fields(sid, status=SessionStatus.DELETE_READY)
        original_commit = AsyncSession.commit

        async def failing_commit(_self: AsyncSession) -> None:
            raise RuntimeError(f"{LEAK_PATH} token={LEAK_TOKEN}")

        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "commit", failing_commit)
            response = client.delete(f"/api/sessions/{sid}")
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "internal_error"
        _assert_no_leak(response.text)
        assert session_exists(sid)
        assert get_session(client, sid)["status"] == "delete_ready"
        assert count_messages(sid) == 1
        assert AsyncSession.commit is original_commit

        retry = client.delete(f"/api/sessions/{sid}")
        assert retry.status_code == 204
        assert not session_exists(sid)
        assert count_messages(sid) == 0


def test_final_delete_while_deleting_conflicts_until_ready(
    monkeypatch: MonkeyPatch,
) -> None:
    """Final DELETE is 409 delete_in_progress during cleanup and 204 after."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        coordinator: DeletionCoordinator = app.state.deletion_coordinator
        original = coordinator._run_step  # noqa: SLF001
        entered = threading.Event()
        release = threading.Event()

        async def gated_step(*args: Any, **kwargs: Any) -> None:
            entered.set()
            await asyncio.to_thread(release.wait)
            await original(*args, **kwargs)

        monkeypatch.setattr(coordinator, "_run_step", gated_step)
        try:
            response = client.post(f"/api/sessions/{sid}/delete")
            assert response.status_code == 202
            assert entered.wait(5.0)
            conflict = client.delete(f"/api/sessions/{sid}")
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "delete_in_progress"
            release.set()
            poll_until(
                lambda: get_session(client, sid)["status"] == "delete_ready",
                lambda ready: ready,
            )
            final = client.delete(f"/api/sessions/{sid}")
            assert final.status_code == 204
        finally:
            release.set()
            monkeypatch.setattr(coordinator, "_run_step", original)


# ---------------------------------------------------------------------------
# Gating: WS chat/cancel and publish
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "status",
    [
        SessionStatus.DELETING,
        SessionStatus.DELETE_READY,
        SessionStatus.DELETE_FAILED,
    ],
)
def test_ws_user_message_rejected_and_cancel_noop_for_deletion_statuses(
    status: SessionStatus,
) -> None:
    """Chat is rejected with session_deleting and cancel is a silent no-op."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        set_session_fields(sid, status=status, last_error="stale")
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ready = ws.receive_json()
            assert ready["session"]["status"] == status.value
            ws.send_json({"type": "cancel"})
            ws.send_json({"type": "user_message", "text": "hello"})
            frame = ws.receive_json()
            assert frame == {
                "type": "error",
                "code": "session_deleting",
                "message": "This session is being deleted.",
            }
            assert get_messages(client, sid) == []
            stored = get_session(client, sid)
            assert stored["status"] == status.value
            assert stored["last_error"] == "stale"
            ws.send_json({"type": "cancel"})
            ws.send_json({"type": "user_message", "text": "again"})
            again = ws.receive_json()
            assert again == frame
            assert get_messages(client, sid) == []


def test_publish_rejected_session_deleting_before_publish_busy() -> None:
    """Publish rejects deletion statuses with 409 session_deleting first."""
    prepare_test_database()
    app, _fake = make_ws_app()
    fake_publish = FakePublishClient(app.state.workspace_service)
    app.state.publish_client = fake_publish
    with authenticated_test_client(app) as client:
        busy_session = create_ws_session(client)
        busy_id = busy_session["id"]
        fake_publish.set_block(busy_id)
        try:
            started = client.post(f"/api/sessions/{busy_id}/publish")
            assert started.status_code == 202
            assert started.json()["status"] == "publishing"
            assert fake_publish.wait_started(busy_id)

            for status in (
                SessionStatus.DELETING,
                SessionStatus.DELETE_READY,
                SessionStatus.DELETE_FAILED,
            ):
                blocked = create_ws_session(client)
                set_session_fields(blocked["id"], status=status)
                response = client.post(f"/api/sessions/{blocked['id']}/publish")
                assert response.status_code == 409
                assert response.json()["error"]["code"] == "session_deleting"
                assert get_session(client, blocked["id"])["status"] == status.value

            cleanup = create_ws_session(client)
            cleanup_id = cleanup["id"]
            delete_response = client.post(f"/api/sessions/{cleanup_id}/delete")
            assert delete_response.status_code == 202
            ready = poll_until(
                lambda: get_session(client, cleanup_id)["status"] == "delete_ready",
                lambda done: done,
            )
            assert ready is True
            assert get_session(client, busy_id)["status"] == "publishing"
            assert [call.session_id for call in fake_publish.build_calls] == [busy_id]
        finally:
            fake_publish.release(busy_id)
        poll_until(
            lambda: get_session(client, busy_id)["status"] == "idle",
            lambda done: done,
        )


# ---------------------------------------------------------------------------
# Reconciliation: startup, shutdown, and broadcast
# ---------------------------------------------------------------------------


def test_startup_reconciles_deleting_and_preserves_ready_and_failed() -> None:
    """Startup maps deleting -> delete_failed but leaves ready/failed intact."""
    prepare_test_database()
    first_app, _first_fake = make_ws_app()
    with authenticated_test_client(first_app) as client:
        deleting = create_ws_session(client, title="deleting")
        ready = create_ws_session(client, title="ready")
        failed = create_ws_session(client, title="failed")
    published_at = datetime(2026, 12, 19, 4, 0, 0, tzinfo=UTC)
    published_url = f"https://atoms.treezh.com/p/{deleting['id']}/"
    set_session_fields(
        deleting["id"],
        status=SessionStatus.DELETING,
        last_error="stale cleanup error",
        published_url=published_url,
        published_at=published_at,
    )
    set_session_fields(
        ready["id"],
        status=SessionStatus.DELETE_READY,
        last_error=None,
        published_url=None,
        published_at=None,
    )
    set_session_fields(
        failed["id"],
        status=SessionStatus.DELETE_FAILED,
        last_error="previous failure",
    )
    before = {
        session["id"]: get_session_row(session["id"])
        for session in (deleting, ready, failed)
    }

    restarted_app, _fake = make_ws_app()
    with authenticated_test_client(restarted_app) as client:
        reconciled = get_session(client, deleting["id"])
        assert reconciled["status"] == "delete_failed"
        assert "server restart" in reconciled["last_error"]
        assert "deletion cleanup" in reconciled["last_error"]
        assert reconciled["published_url"] == published_url
        assert _parse_ts(reconciled["published_at"]) == published_at
        assert (
            _parse_ts(reconciled["updated_at"]) > before[deleting["id"]]["updated_at"]
        )

        ready_after = get_session(client, ready["id"])
        assert ready_after["status"] == "delete_ready"
        assert ready_after["last_error"] is None
        assert (
            get_session_row(ready["id"])["updated_at"]
            == before[ready["id"]]["updated_at"]
        )

        failed_after = get_session(client, failed["id"])
        assert failed_after["status"] == "delete_failed"
        assert failed_after["last_error"] == "previous failure"
        assert (
            get_session_row(failed["id"])["updated_at"]
            == before[failed["id"]]["updated_at"]
        )

        listed = {
            item["id"]: item for item in client.get("/api/sessions").json()["sessions"]
        }
        assert listed[deleting["id"]]["status"] == "delete_failed"
        assert listed[ready["id"]]["status"] == "delete_ready"

        retry = client.post(f"/api/sessions/{deleting['id']}/delete")
        assert retry.status_code == 202
        poll_until(
            lambda: get_session(client, deleting["id"])["status"] == "delete_ready",
            lambda done: done,
        )
        final = client.delete(f"/api/sessions/{deleting['id']}")
        assert final.status_code == 204
        ready_final = client.delete(f"/api/sessions/{ready['id']}")
        assert ready_final.status_code == 204


def test_shutdown_cancels_deletion_task_and_reconciles_to_delete_failed(
    monkeypatch: MonkeyPatch,
) -> None:
    """Graceful shutdown cancels cleanup and marks deleting delete_failed."""
    prepare_test_database()
    app, _fake = make_ws_app()
    entered = threading.Event()
    published_at = datetime(2026, 12, 19, 5, 0, 0, tzinfo=UTC)
    sid = ""
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        published_url = f"https://atoms.treezh.com/p/{sid}/"
        set_session_fields(
            sid,
            status=SessionStatus.FAILED,
            published_url=published_url,
            published_at=published_at,
        )
        coordinator: DeletionCoordinator = app.state.deletion_coordinator

        async def stalled_step(*_args: Any, **_kwargs: Any) -> None:
            entered.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(coordinator, "_run_step", stalled_step)
        response = client.post(f"/api/sessions/{sid}/delete")
        assert response.status_code == 202
        assert entered.wait(5.0)
        started_row = get_session_row(sid)
        assert started_row["status"] == "deleting"
        started_updated_at = started_row["updated_at"]

    row = get_session_row(sid)
    assert row["status"] == "delete_failed"
    assert row["last_error"]
    assert "server shutdown" in row["last_error"]
    assert "deletion cleanup" in row["last_error"]
    assert row["published_url"] == f"https://atoms.treezh.com/p/{sid}/"
    assert row["published_at"] == published_at
    assert row["updated_at"] > started_updated_at
    assert app.state.deletion_coordinator._tasks == {}  # noqa: SLF001


def test_reconcile_non_terminal_broadcasts_delete_failed_frames() -> None:
    """Reconciliation broadcasts session then status delete_failed for deleting."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        published_at = datetime(2026, 12, 19, 6, 0, 0, tzinfo=UTC)
        published_url = f"https://atoms.treezh.com/p/{sid}/"
        set_session_fields(
            sid,
            status=SessionStatus.DELETING,
            published_url=published_url,
            published_at=published_at,
        )
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["session"]["status"] == "deleting"
            assert client.portal is not None
            client.portal.call(
                functools.partial(
                    app.state.turn_coordinator.reconcile_non_terminal,
                    reason="a server restart",
                ),
            )
            session_frame = ws.receive_json()
            status_frame = ws.receive_json()
            assert session_frame["type"] == "session"
            assert session_frame["session"]["status"] == "delete_failed"
            assert "server restart" in session_frame["session"]["last_error"]
            assert session_frame["session"]["published_url"] == published_url
            assert status_frame == {
                "type": "status",
                "session_id": sid,
                "status": "delete_failed",
            }
            ws.send_json({"type": "user_message", "text": "hello"})
            error = ws.receive_json()
            assert error["type"] == "error"
            assert error["code"] == "session_deleting"
        assert get_session(client, sid)["status"] == "delete_failed"


# ---------------------------------------------------------------------------
# Concurrency and races
# ---------------------------------------------------------------------------


async def _make_lifespan_app() -> tuple[FastAPI, Any]:
    """Create an app with real lifespan and fake engine/publish dependencies."""
    await prepare_test_database_async()
    app = get_app()
    fake_engine = FakeEngine()
    fake_publish = FakePublishClient(app.state.workspace_service)
    app.state.turn_engine = fake_engine
    app.state.publish_client = fake_publish
    return app, (fake_engine, fake_publish)


async def _wait_until_async(predicate: Any, timeout: float = 5.0) -> None:
    """Poll an async predicate until it returns True."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if await predicate():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not met before timeout")


async def _wait_status(client: AsyncClient, session_id: str, status: str) -> None:
    """Wait until GET /sessions/{id} reports the expected status."""

    async def _check() -> bool:
        response = await client.get(f"/api/sessions/{session_id}")
        return bool(response.status_code == 200 and response.json()["status"] == status)

    await _wait_until_async(_check)


async def test_async_turn_and_delete_admission_race(
    monkeypatch: MonkeyPatch,
) -> None:
    """Turn acceptance and deletion serialize per session in both orders."""
    app, (fake_engine, _fake_publish) = await _make_lifespan_app()
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        turn_first = (await client.post("/api/sessions", json={})).json()
        sid_a = turn_first["id"]
        coordinator = app.state.turn_coordinator
        assert await coordinator.handle_user_message(sid_a, "gate-race", None) is None
        assert await asyncio.to_thread(fake_engine.wait_started, "gate-race", 5.0)
        conflict = await client.post(f"/api/sessions/{sid_a}/delete")
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == "turn_in_progress"
        fake_engine.release("gate-race")
        await _wait_status(client, sid_a, "awaiting_plan")

        delete_first = (await client.post("/api/sessions", json={})).json()
        sid_b = delete_first["id"]
        deletion = app.state.deletion_coordinator
        original_start = deletion._broadcast_delete_start  # noqa: SLF001
        entered = asyncio.Event()
        release = asyncio.Event()

        async def gated_start(*args: Any, **kwargs: Any) -> None:
            entered.set()
            await release.wait()
            await original_start(*args, **kwargs)

        monkeypatch.setattr(deletion, "_broadcast_delete_start", gated_start)
        delete_task = asyncio.create_task(
            client.post(f"/api/sessions/{sid_b}/delete"),
        )
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        turn_task = asyncio.create_task(
            coordinator.handle_user_message(sid_b, "hello", None),
        )
        await asyncio.sleep(0.05)
        release.set()
        rejection = await turn_task
        assert rejection == (
            "session_deleting",
            "This session is being deleted.",
        )
        messages = (await client.get(f"/api/sessions/{sid_b}/messages")).json()
        assert messages["messages"] == []
        delete_response = await delete_task
        assert delete_response.status_code == 202
        assert delete_response.json()["status"] == "deleting"
        await _wait_status(client, sid_b, "delete_ready")


async def test_async_publish_and_delete_admission_race(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """Publish admission and deletion serialize per session in both orders."""
    app, (_fake_engine, fake_publish) = await _make_lifespan_app()
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        publish_first = (await client.post("/api/sessions", json={})).json()
        sid_a = publish_first["id"]
        publish_coordinator = app.state.publish_coordinator
        fake_publish.set_block(sid_a)
        original_publish_start = publish_coordinator._broadcast_start  # noqa: SLF001
        entered = asyncio.Event()
        release = asyncio.Event()

        async def gated_publish_start(*args: Any, **kwargs: Any) -> None:
            entered.set()
            await release.wait()
            await original_publish_start(*args, **kwargs)

        monkeypatch.setattr(
            publish_coordinator,
            "_broadcast_start",
            gated_publish_start,
        )
        publish_task = asyncio.create_task(
            client.post(f"/api/sessions/{sid_a}/publish"),
        )
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        delete_task = asyncio.create_task(
            client.post(f"/api/sessions/{sid_a}/delete"),
        )
        await asyncio.sleep(0.05)
        release.set()
        publish_response = await publish_task
        delete_response = await delete_task
        assert publish_response.status_code == 202
        assert publish_response.json()["status"] == "publishing"
        assert delete_response.status_code == 409
        assert delete_response.json()["error"]["code"] == "publish_in_progress"
        assert await asyncio.to_thread(fake_publish.wait_started, sid_a, 5.0)
        fake_publish.release(sid_a)
        await _wait_status(client, sid_a, "idle")

        delete_first = (await client.post("/api/sessions", json={})).json()
        sid_b = delete_first["id"]
        deletion = app.state.deletion_coordinator
        original_delete_start = deletion._broadcast_delete_start  # noqa: SLF001
        delete_entered = asyncio.Event()
        delete_release = asyncio.Event()

        async def gated_delete_start(*args: Any, **kwargs: Any) -> None:
            delete_entered.set()
            await delete_release.wait()
            await original_delete_start(*args, **kwargs)

        monkeypatch.setattr(
            deletion,
            "_broadcast_delete_start",
            gated_delete_start,
        )
        delete_task_b = asyncio.create_task(
            client.post(f"/api/sessions/{sid_b}/delete"),
        )
        await asyncio.wait_for(delete_entered.wait(), timeout=5.0)
        publish_b = asyncio.create_task(
            client.post(f"/api/sessions/{sid_b}/publish"),
        )
        await asyncio.sleep(0.05)
        delete_release.set()
        delete_response_b = await delete_task_b
        publish_response_b = await publish_b
        assert delete_response_b.status_code == 202
        assert delete_response_b.json()["status"] == "deleting"
        assert publish_response_b.status_code == 409
        assert publish_response_b.json()["error"]["code"] == "session_deleting"
        await _wait_status(client, sid_b, "delete_ready")


async def test_async_concurrent_post_delete_yields_single_202(
    monkeypatch: MonkeyPatch,
) -> None:
    """Concurrent POST /delete requests serialize to one 202 and one 409."""
    app, _fakes = await _make_lifespan_app()
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session = (await client.post("/api/sessions", json={})).json()
        sid = session["id"]
        deletion = app.state.deletion_coordinator
        original_start = deletion._broadcast_delete_start  # noqa: SLF001
        entered = asyncio.Event()
        release = asyncio.Event()

        async def gated_start(*args: Any, **kwargs: Any) -> None:
            entered.set()
            await release.wait()
            await original_start(*args, **kwargs)

        monkeypatch.setattr(deletion, "_broadcast_delete_start", gated_start)
        first_task = asyncio.create_task(client.post(f"/api/sessions/{sid}/delete"))
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        second_task = asyncio.create_task(client.post(f"/api/sessions/{sid}/delete"))
        await asyncio.sleep(0.05)
        release.set()
        first, second = await asyncio.gather(first_task, second_task)
        statuses = sorted([first.status_code, second.status_code])
        assert statuses == [202, 409]
        conflict = first if first.status_code == 409 else second
        assert conflict.json()["error"]["code"] == "delete_in_progress"
        await _wait_status(client, sid, "delete_ready")


async def test_async_different_sessions_delete_concurrently(
    monkeypatch: MonkeyPatch,
) -> None:
    """Cleanup for one session does not block another session's deletion."""
    app, _fakes = await _make_lifespan_app()
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session_a = (await client.post("/api/sessions", json={})).json()
        session_b = (await client.post("/api/sessions", json={})).json()
        sid_a = session_a["id"]
        sid_b = session_b["id"]
        deletion = app.state.deletion_coordinator
        original_run_step = deletion._run_step  # noqa: SLF001
        entered = asyncio.Event()
        release = asyncio.Event()

        async def gated_run_step(
            parsed: Any,
            session_id: str,
            index: int,
            step_id: str,
        ) -> None:
            if session_id == sid_a and not entered.is_set():
                entered.set()
                await release.wait()
            await original_run_step(parsed, session_id, index, step_id)

        monkeypatch.setattr(deletion, "_run_step", gated_run_step)
        task_a = asyncio.create_task(client.post(f"/api/sessions/{sid_a}/delete"))
        await asyncio.wait_for(entered.wait(), timeout=5.0)
        response_b = await client.post(f"/api/sessions/{sid_b}/delete")
        assert response_b.status_code == 202
        await _wait_status(client, sid_b, "delete_ready")
        a_state = (await client.get(f"/api/sessions/{sid_a}")).json()
        assert a_state["status"] == "deleting"
        release.set()
        response_a = await task_a
        assert response_a.status_code == 202
        await _wait_status(client, sid_a, "delete_ready")


async def test_async_concurrent_final_deletes_yield_204_and_404() -> None:
    """Concurrent final DELETEs serialize to one 204 and one 404."""
    app, _fakes = await _make_lifespan_app()
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session = (await client.post("/api/sessions", json={})).json()
        sid = session["id"]
        await asyncio.to_thread(
            set_session_fields,
            sid,
            status=SessionStatus.DELETE_READY,
        )
        first, second = await asyncio.gather(
            client.delete(f"/api/sessions/{sid}"),
            client.delete(f"/api/sessions/{sid}"),
        )
        assert sorted([first.status_code, second.status_code]) == [204, 404]
        conflict = first if first.status_code == 404 else second
        assert conflict.json()["error"]["code"] == "session_not_found"
        assert not await asyncio.to_thread(session_exists, sid)


# ---------------------------------------------------------------------------
# SessionHub flush-before-close unit tests
# ---------------------------------------------------------------------------


class _HubSocket:
    """Fake WebSocket recording send/close ordering and gating."""

    def __init__(self, *, stall: bool = False, fail: bool = False) -> None:
        self.sent: list[str] = []
        self.events: list[str] = []
        self.closed = False
        self.close_calls = 0
        self._stall = stall
        self._fail = fail
        self.unblock = asyncio.Event()
        self.send_started = asyncio.Event()
        self.pause_next: asyncio.Event | None = None
        self.pause_entered = asyncio.Event()

    async def send_text(self, text: str) -> None:
        """Record and optionally stall/pause/fail a frame send."""
        self.send_started.set()
        if self._fail:
            raise RuntimeError("fake send failure")
        if self._stall:
            await self.unblock.wait()
        if self.pause_next is not None:
            pause = self.pause_next
            self.pause_next = None
            self.pause_entered.set()
            await pause.wait()
        self.sent.append(text)
        self.events.append(f"sent:{json.loads(text)['type']}")

    async def close(self) -> None:
        """Record one bounded close."""
        self.close_calls += 1
        self.closed = True
        self.events.append("close")


async def _hub_wait_ready(*sockets: _HubSocket) -> None:
    """Wait until each fake socket has received its queued ready frame."""
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        if all(len(socket.sent) >= 1 for socket in sockets):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("ready frames were not sent before timeout")


async def test_hub_broadcast_and_close_flushes_once_then_closes() -> None:
    """Final frame is delivered once to every connection before close."""
    hub = SessionHub()
    ws_a = _HubSocket()
    ws_b = _HubSocket()
    other = _HubSocket()
    try:
        await hub.connect(
            "s1",
            cast(WebSocket, ws_a),
            {"type": "ready", "session": {"id": "s1"}},
        )
        await hub.connect(
            "s1",
            cast(WebSocket, ws_b),
            {"type": "ready", "session": {"id": "s1"}},
        )
        await hub.connect(
            "s2",
            cast(WebSocket, other),
            {"type": "ready", "session": {"id": "s2"}},
        )
        await _hub_wait_ready(ws_a, ws_b, other)
        await hub.broadcast("s1", {"type": "status", "session_id": "s1", "status": "x"})
        await hub.broadcast_and_close_session(
            "s1",
            {"type": "session_deleted", "session_id": "s1"},
        )
        for socket in (ws_a, ws_b):
            assert [json.loads(raw)["type"] for raw in socket.sent] == [
                "ready",
                "status",
                "session_deleted",
            ]
            assert socket.closed
            assert socket.close_calls == 1
            assert socket.events[-2:] == ["sent:session_deleted", "close"]
        assert hub.connection_count("s1") == 0
        assert hub.connection_count("s2") == 1
        assert not other.closed
        assert hub._by_websocket == {  # noqa: SLF001
            cast(WebSocket, other): hub._connections["s2"][0],  # noqa: SLF001
        }
        await hub.broadcast("s2", {"type": "status", "session_id": "s2", "status": "y"})
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(other.sent) < 2:
            await asyncio.sleep(0.01)
        assert json.loads(other.sent[-1])["type"] == "status"
    finally:
        await hub.disconnect("s1", cast(WebSocket, ws_a))
        await hub.disconnect("s1", cast(WebSocket, ws_b))
        await hub.disconnect("s2", cast(WebSocket, other))


async def test_hub_broadcast_and_close_handles_stalled_and_failing_clients() -> None:
    """Stalled/failing clients are closed once without blocking healthy clients."""
    hub = SessionHub(send_timeout=0.05)
    stalled = _HubSocket(stall=True)
    failing = _HubSocket(fail=True)
    healthy = _HubSocket()
    try:
        await hub.connect(
            "race",
            cast(WebSocket, stalled),
            {"type": "ready", "session": {"id": "race"}},
        )
        await hub.connect(
            "race",
            cast(WebSocket, failing),
            {"type": "ready", "session": {"id": "race"}},
        )
        await hub.connect(
            "race",
            cast(WebSocket, healthy),
            {"type": "ready", "session": {"id": "race"}},
        )
        await _hub_wait_ready(healthy)
        await asyncio.wait_for(
            hub.broadcast_and_close_session(
                "race",
                {"type": "session_deleted", "session_id": "race"},
            ),
            timeout=2.0,
        )
        assert [json.loads(raw)["type"] for raw in healthy.sent] == [
            "ready",
            "session_deleted",
        ]
        assert healthy.closed and healthy.close_calls == 1
        assert stalled.closed and stalled.close_calls == 1
        assert failing.closed and failing.close_calls == 1
        assert hub.connection_count("race") == 0
        assert hub._connections == {}  # noqa: SLF001
        assert hub._session_locks == {}  # noqa: SLF001
    finally:
        stalled.unblock.set()


async def test_hub_broadcast_and_close_is_not_lost_behind_paused_send() -> None:
    """Close waits for the sender to flush a paused final frame first."""
    hub = SessionHub()
    ws = _HubSocket()
    try:
        await hub.connect(
            "paused",
            cast(WebSocket, ws),
            {"type": "ready", "session": {"id": "paused"}},
        )
        await _hub_wait_ready(ws)
        pause = asyncio.Event()
        ws.pause_next = pause
        close_task = asyncio.create_task(
            hub.broadcast_and_close_session(
                "paused",
                {"type": "session_deleted", "session_id": "paused"},
            ),
        )
        await asyncio.wait_for(ws.pause_entered.wait(), timeout=2.0)
        assert not ws.closed
        assert ws.close_calls == 0
        assert not close_task.done()
        pause.set()
        await asyncio.wait_for(close_task, timeout=2.0)
        assert [json.loads(raw)["type"] for raw in ws.sent] == [
            "ready",
            "session_deleted",
        ]
        assert ws.events[-2:] == ["sent:session_deleted", "close"]
    finally:
        await hub.disconnect("paused", cast(WebSocket, ws))


async def test_hub_broadcast_and_close_drops_later_frames_while_finalizing() -> None:
    """Broadcasts/direct sends after the final frame are dropped before close."""
    hub = SessionHub()
    ws = _HubSocket()
    try:
        await hub.connect(
            "finalizing",
            cast(WebSocket, ws),
            {"type": "ready", "session": {"id": "finalizing"}},
        )
        await _hub_wait_ready(ws)
        pause = asyncio.Event()
        ws.pause_next = pause
        close_task = asyncio.create_task(
            hub.broadcast_and_close_session(
                "finalizing",
                {"type": "session_deleted", "session_id": "finalizing"},
            ),
        )
        await asyncio.wait_for(ws.pause_entered.wait(), timeout=2.0)
        connection = hub._connections["finalizing"][0]  # noqa: SLF001
        assert connection.finalizing
        await hub.broadcast(
            "finalizing",
            {"type": "status", "session_id": "finalizing", "status": "late"},
        )
        await hub.send_to(
            "finalizing",
            cast(WebSocket, ws),
            {"type": "error", "code": "internal_error", "message": "late"},
        )
        pause.set()
        await asyncio.wait_for(close_task, timeout=2.0)
        assert [json.loads(raw)["type"] for raw in ws.sent] == [
            "ready",
            "session_deleted",
        ]
        assert ws.closed and ws.close_calls == 1
        assert hub.connection_count("finalizing") == 0
        assert hub._connections == {}  # noqa: SLF001
        assert hub._session_locks == {}  # noqa: SLF001
    finally:
        pass


def test_failed_deletion_admission_does_not_broadcast_stale_plan_frame(
    monkeypatch: MonkeyPatch,
) -> None:
    """A rolled-back deletion admission never replays an old superseded plan."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        plan_id = seed_pending_plan(sid, "Keep this plan pending until approved")
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"

            async def fail_commit(_self: AsyncSession) -> None:
                raise RuntimeError("deletion admission commit failed before landing")

            with monkeypatch.context() as patch:
                patch.setattr(AsyncSession, "commit", fail_commit)
                failed = client.post(f"/api/sessions/{sid}/delete")
            assert failed.status_code == 500
            assert failed.json()["error"]["code"] == "internal_error"
            assert get_session(client, sid)["status"] == "awaiting_plan"

            approve = client.post(f"/api/sessions/{sid}/plans/{plan_id}/approve")
            assert approve.status_code == 202
            frames = recv_status(ws, "idle")
            plan_frames = [frame for frame in frames if frame["type"] == "plan"]
            assert [frame["plan"]["status"] for frame in plan_frames] == [
                "pending",
                "approved",
            ]
            assert all(frame["plan"]["plan_id"] == plan_id for frame in plan_frames)

            deleted = client.post(f"/api/sessions/{sid}/delete")
            assert deleted.status_code == 202
            delete_frames = _deletion_frames_until_status(ws, "delete_ready")
            assert delete_frames[0]["type"] == "delete_progress"
            assert not any(frame["type"] == "plan" for frame in delete_frames)
            final = client.delete(f"/api/sessions/{sid}")
            assert final.status_code == 204


def test_ambiguous_deletion_landed_broadcasts_current_superseded_plan_once(
    monkeypatch: MonkeyPatch,
) -> None:
    """A landed-but-unacknowledged admission broadcasts its own plan frame once."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        original_commit = AsyncSession.commit
        armed = True

        async def commit_then_raise(self: AsyncSession) -> None:
            nonlocal armed
            await original_commit(self)
            if armed:
                armed = False
                raise RuntimeError("lost admission commit acknowledgement")

        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            plan_id = seed_pending_plan(sid, "Plan superseded by landed delete")
            with monkeypatch.context() as patch:
                patch.setattr(AsyncSession, "commit", commit_then_raise)
                deleted = client.post(f"/api/sessions/{sid}/delete")
            assert deleted.status_code == 202
            assert deleted.json()["status"] == "deleting"
            frames = _deletion_frames_until_status(ws, "delete_ready")
            plan_frames = [frame for frame in frames if frame["type"] == "plan"]
            assert len(plan_frames) == 1
            assert plan_frames[0]["plan"]["plan_id"] == plan_id
            assert plan_frames[0]["plan"]["status"] == "superseded"
            assert frames[0]["type"] == "plan"
            final = client.delete(f"/api/sessions/{sid}")
            assert final.status_code == 204
