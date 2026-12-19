"""Retained-session limit contract tests (POST/GET /api/sessions)."""

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from atoms_backend.constants import (
    MAX_RETAINED_SESSIONS,
    SESSION_CREATION_ADVISORY_LOCK_KEY,
)
from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.services import deletion_storage
from atoms_backend.services.workspace import WorkspaceError
from atoms_backend.settings import settings
from atoms_backend.web.application import get_app
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import authenticated_async_client
from tests.ws_helpers import prepare_test_database_async

LIMIT_ERROR = {
    "error": {
        "code": "session_limit_reached",
        "message": (
            "Session limit reached (10). Delete a session before creating a new one."
        ),
    },
}


@asynccontextmanager
async def _app_client() -> AsyncIterator[tuple[FastAPI, AsyncClient]]:
    """Build the real application with lifespan and an async HTTP client."""
    app = get_app()
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=15.0,
        ) as client,
    ):
        yield app, client


async def _seed_sessions(client: AsyncClient, count: int) -> list[dict[str, Any]]:
    """Create ``count`` sessions through POST /api/sessions."""
    sessions: list[dict[str, Any]] = []
    for index in range(count):
        response = await client.post(
            "/api/sessions",
            json={"title": f"Seed {index}"},
        )
        assert response.status_code == 201
        sessions.append(response.json())
    return sessions


async def _count_session_rows() -> int:
    """Count every retained sessions row directly in the test database."""
    engine = create_async_engine(str(settings.db_url))
    try:
        async with engine.connect() as conn:
            count = await conn.scalar(select(func.count()).select_from(Session))
            return int(count or 0)
    finally:
        await engine.dispose()


async def _set_status(
    session_id: str,
    status: SessionStatus,
    *,
    last_error: str | None = None,
) -> None:
    """Set one session row status directly for staged-deletion assertions."""
    engine = create_async_engine(str(settings.db_url))
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(Session)
                .where(Session.id == uuid.UUID(session_id))
                .values(status=status, last_error=last_error),
            )
    finally:
        await engine.dispose()


async def _wait_status(client: AsyncClient, session_id: str, status: str) -> None:
    """Poll GET /api/sessions/{id} until the expected status is visible."""
    deadline = time.monotonic() + 5.0
    last: Any = None
    while time.monotonic() < deadline:
        response = await client.get(f"/api/sessions/{session_id}")
        last = response
        if response.status_code == 200 and response.json()["status"] == status:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"status {status} not reached; last={last!r}")


def _workspace_entries(data_dir: Path) -> set[str]:
    """Return the session ids present as workspace directories."""
    root = data_dir / "workspaces"
    if not root.is_dir():
        return set()
    return {entry.name for entry in root.iterdir()}


def _data_tree_snapshot(data_dir: Path) -> list[str]:
    """Return every path under the isolated data directory for side-effect checks."""
    if not data_dir.exists():
        return []
    return sorted(str(path.relative_to(data_dir)) for path in data_dir.rglob("*"))


async def _count_waiting_advisory_locks() -> int:
    """Count ungranted PostgreSQL advisory locks currently waiting."""
    engine = create_async_engine(str(settings.db_url))
    try:
        async with engine.connect() as conn:
            count = await conn.scalar(
                text(
                    "SELECT count(*) FROM pg_locks "
                    "WHERE locktype = 'advisory' AND NOT granted",
                ),
            )
            return int(count or 0)
    finally:
        await engine.dispose()


async def _wait_for_waiting_advisory_lock(task: asyncio.Task[Any]) -> None:
    """Wait until a request is blocked on an advisory lock (or fail if it finishes)."""
    deadline = time.monotonic() + 5.0
    while True:
        assert not task.done(), (
            "request completed while another transaction held the creation "
            "advisory lock"
        )
        if await _count_waiting_advisory_locks() >= 1:
            return
        assert time.monotonic() < deadline, (
            "request neither completed nor blocked on the creation advisory lock"
        )
        await asyncio.sleep(0.01)


async def _advisory_lock_is_free() -> bool:
    """Return whether the creation advisory lock is currently free."""
    engine = create_async_engine(str(settings.db_url))
    try:
        async with engine.connect() as conn:
            acquired = await conn.scalar(
                text("SELECT pg_try_advisory_lock(:lock_key)"),
                {"lock_key": SESSION_CREATION_ADVISORY_LOCK_KEY},
            )
            if acquired:
                await conn.execute(
                    text("SELECT pg_advisory_unlock(:lock_key)"),
                    {"lock_key": SESSION_CREATION_ADVISORY_LOCK_KEY},
                )
            return bool(acquired)
    finally:
        await engine.dispose()


def _parse_iso_utc(value: str) -> datetime:
    """Parse a contract ISO 8601 UTC timestamp."""
    assert value.endswith("Z")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


async def test_create_at_nine_succeeds_at_ten_returns_exact_409(
    isolated_data_dir: Path,
) -> None:
    """9 retained -> 201; 10 retained -> exact 409 with no row/workspace/artifact."""
    await prepare_test_database_async()
    async with _app_client() as (_app, client):
        empty = await client.get("/api/sessions")
        assert empty.status_code == 200
        assert empty.json() == {"sessions": [], "limit": 10}

        seeded = await _seed_sessions(client, 9)
        assert len(seeded) == 9

        tenth = await client.post("/api/sessions", json={"title": "  Tenth  "})
        assert tenth.status_code == 201
        tenth_body = tenth.json()
        tenth_id = tenth_body["id"]
        assert tenth_body["title"] == "Tenth"
        assert tenth_body["status"] == "idle"
        assert (
            isolated_data_dir / "workspaces" / tenth_id / "requirements.md"
        ).is_file()
        assert (
            isolated_data_dir / "workspaces" / tenth_id / "app" / "package.json"
        ).is_file()
        assert await _count_session_rows() == 10

        before_tree = _data_tree_snapshot(isolated_data_dir)
        before_workspaces = _workspace_entries(isolated_data_dir)
        blocked = await client.post("/api/sessions", json={"title": "Eleventh"})
        assert blocked.status_code == 409
        assert blocked.json() == LIMIT_ERROR
        assert set(blocked.json()) == {"error"}
        assert set(blocked.json()["error"]) == {"code", "message"}

        blocked_empty = await client.post("/api/sessions")
        assert blocked_empty.status_code == 409
        assert blocked_empty.json() == LIMIT_ERROR

        assert await _count_session_rows() == 10
        assert _workspace_entries(isolated_data_dir) == before_workspaces
        assert _data_tree_snapshot(isolated_data_dir) == before_tree

        listed = await client.get("/api/sessions")
        assert listed.status_code == 200
        listed_body = listed.json()
        assert set(listed_body) == {"sessions", "limit"}
        assert listed_body["limit"] == 10
        assert len(listed_body["sessions"]) == 10


async def test_validation_400_precedes_limit_at_ten(isolated_data_dir: Path) -> None:
    """Malformed JSON/non-object/invalid title return 400 even at 10 retained."""
    await prepare_test_database_async()
    async with _app_client() as (_app, client):
        await _seed_sessions(client, 10)
        before_tree = _data_tree_snapshot(isolated_data_dir)
        before_workspaces = _workspace_entries(isolated_data_dir)
        invalid_bodies = [
            b"{",
            b"not json",
            b"\xff\xfe",
            b"[]",
            b'"text"',
            b"123",
            b"null",
            b'{"title": 123}',
            b'{"title": null}',
            b'{"title": ["x"]}',
            json.dumps({"title": "x" * 201}).encode(),
        ]
        for content in invalid_bodies:
            response = await client.post(
                "/api/sessions",
                content=content,
                headers={"content-type": "application/json"},
            )
            assert response.status_code == 400, content
            payload = response.json()
            assert set(payload) == {"error"}
            assert set(payload["error"]) == {"code", "message"}
            assert payload["error"]["code"] == "invalid_request"
            assert payload["error"]["code"] != "session_limit_reached"
            assert "session_limit_reached" not in response.text
            assert await _count_session_rows() == 10
            assert _workspace_entries(isolated_data_dir) == before_workspaces
        assert _data_tree_snapshot(isolated_data_dir) == before_tree


async def test_staged_delete_statuses_still_count_and_final_delete_frees_slot(
    isolated_data_dir: Path,
) -> None:
    """All staged deletion statuses count; only successful final DELETE frees."""
    await prepare_test_database_async()
    async with _app_client() as (_app, client):
        sessions = await _seed_sessions(client, 10)
        deleting_session, ready_session, failed_session, flow_session = sessions[:4]
        await _set_status(deleting_session["id"], SessionStatus.DELETING)
        await _set_status(ready_session["id"], SessionStatus.DELETE_READY)
        await _set_status(
            failed_session["id"],
            SessionStatus.DELETE_FAILED,
            last_error="Could not remove the session files.",
        )

        blocked = await client.post("/api/sessions", json={})
        assert blocked.status_code == 409
        assert blocked.json() == LIMIT_ERROR

        listed = await client.get("/api/sessions")
        assert listed.status_code == 200
        listed_body = listed.json()
        assert listed_body["limit"] == 10
        by_id = {item["id"]: item for item in listed_body["sessions"]}
        assert len(by_id) == 10
        assert by_id[deleting_session["id"]]["status"] == "deleting"
        assert by_id[ready_session["id"]]["status"] == "delete_ready"
        assert by_id[failed_session["id"]]["status"] == "delete_failed"

        started = await client.post(f"/api/sessions/{flow_session['id']}/delete")
        assert started.status_code == 202
        await _wait_status(client, flow_session["id"], "delete_ready")
        still_blocked = await client.post("/api/sessions", json={})
        assert still_blocked.status_code == 409
        assert still_blocked.json() == LIMIT_ERROR
        assert await _count_session_rows() == 10

        final = await client.delete(f"/api/sessions/{flow_session['id']}")
        assert final.status_code == 204
        assert await _count_session_rows() == 9
        assert not (isolated_data_dir / "workspaces" / flow_session["id"]).exists()

        created = await client.post("/api/sessions", json={"title": "Replacement"})
        assert created.status_code == 201
        created_body = created.json()
        assert created_body["title"] == "Replacement"
        assert await _count_session_rows() == 10
        assert (
            isolated_data_dir / "workspaces" / created_body["id"] / "requirements.md"
        ).is_file()


async def test_delete_failed_row_counts_until_final_delete_retry_succeeds() -> None:
    """A delete_failed row still counts; retry cleanup/final DELETE frees slot."""
    await prepare_test_database_async()
    async with _app_client() as (_app, client):
        sessions = await _seed_sessions(client, 10)
        target = sessions[0]
        await _set_status(
            target["id"],
            SessionStatus.DELETE_FAILED,
            last_error="Could not remove the session files.",
        )

        blocked = await client.post("/api/sessions", json={})
        assert blocked.status_code == 409
        assert blocked.json() == LIMIT_ERROR

        rejected_final = await client.delete(f"/api/sessions/{target['id']}")
        assert rejected_final.status_code == 409
        assert rejected_final.json()["error"]["code"] == "cleanup_required"
        assert await _count_session_rows() == 10
        still_blocked = await client.post("/api/sessions", json={})
        assert still_blocked.status_code == 409
        assert still_blocked.json() == LIMIT_ERROR

        retry = await client.post(f"/api/sessions/{target['id']}/delete")
        assert retry.status_code == 202
        await _wait_status(client, target["id"], "delete_ready")
        assert await _count_session_rows() == 10
        blocked_ready = await client.post("/api/sessions", json={})
        assert blocked_ready.status_code == 409
        assert blocked_ready.json() == LIMIT_ERROR

        final = await client.delete(f"/api/sessions/{target['id']}")
        assert final.status_code == 204
        assert await _count_session_rows() == 9
        created = await client.post("/api/sessions", json={"title": "After retry"})
        assert created.status_code == 201
        assert await _count_session_rows() == 10


async def test_failed_final_delete_keeps_row_counting_until_retry_succeeds(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A failed final DELETE leaves the row counted; retry frees the slot."""
    await prepare_test_database_async()
    async with _app_client() as (_app, client):
        sessions = await _seed_sessions(client, 10)
        target = sessions[0]
        await _set_status(target["id"], SessionStatus.DELETE_READY)
        original_residual = deletion_storage.remove_residual_files

        def _fail_residual(_workspace: Any, _parsed: Any) -> None:
            raise OSError("simulated residual cleanup failure")

        monkeypatch.setattr(
            deletion_storage,
            "remove_residual_files",
            _fail_residual,
        )
        try:
            failed = await client.delete(f"/api/sessions/{target['id']}")
            assert failed.status_code == 500
            assert failed.json()["error"]["code"] == "internal_error"
            assert await _count_session_rows() == 10
            blocked = await client.post("/api/sessions", json={})
            assert blocked.status_code == 409
            assert blocked.json() == LIMIT_ERROR
        finally:
            monkeypatch.setattr(
                deletion_storage,
                "remove_residual_files",
                original_residual,
            )

        retry = await client.delete(f"/api/sessions/{target['id']}")
        assert retry.status_code == 204
        assert await _count_session_rows() == 9
        created = await client.post(
            "/api/sessions",
            json={"title": "After final retry"},
        )
        assert created.status_code == 201
        assert await _count_session_rows() == 10


async def test_get_sessions_always_exposes_limit_and_lists_all_statuses() -> None:
    """GET /api/sessions always has limit=10 and includes every retained status."""
    await prepare_test_database_async()
    async with _app_client() as (_app, client):
        empty = await client.get("/api/sessions")
        assert empty.status_code == 200
        assert empty.headers["content-type"].startswith("application/json")
        assert empty.json() == {"sessions": [], "limit": 10}

        sessions = await _seed_sessions(client, 9)
        statuses = list(SessionStatus)
        assert len(statuses) == 9
        for session, status in zip(sessions, statuses, strict=True):
            await _set_status(session["id"], status)

        listed = await client.get("/api/sessions")
        assert listed.status_code == 200
        body = listed.json()
        assert set(body) == {"sessions", "limit"}
        assert body["limit"] == MAX_RETAINED_SESSIONS == 10
        items = body["sessions"]
        assert len(items) == 9
        assert {item["id"] for item in items} == {item["id"] for item in sessions}
        assert {item["status"] for item in items} == {
            status.value for status in statuses
        }
        updated_values = [_parse_iso_utc(item["updated_at"]) for item in items]
        assert updated_values == sorted(updated_values, reverse=True)


async def test_concurrent_creates_at_nine_serialize_to_exactly_one_success(
    isolated_data_dir: Path,
) -> None:
    """N concurrent creates at 9 yield exactly one 201, rest 409, max 10 rows."""
    await prepare_test_database_async()
    async with _app_client() as (_app, client):
        seeded = await _seed_sessions(client, 9)
        seeded_ids = {item["id"] for item in seeded}
        assert _workspace_entries(isolated_data_dir) == seeded_ids

        concurrent = 8
        responses = await asyncio.gather(
            *[
                client.post("/api/sessions", json={"title": f"Race {index}"})
                for index in range(concurrent)
            ],
        )
        codes = [response.status_code for response in responses]
        assert codes.count(201) == 1, codes
        assert codes.count(409) == concurrent - 1, codes
        success = next(
            response for response in responses if response.status_code == 201
        )
        created_id = success.json()["id"]
        for response in responses:
            if response.status_code == 409:
                assert response.json() == LIMIT_ERROR

        assert await _count_session_rows() == 10
        listed = await client.get("/api/sessions")
        assert listed.status_code == 200
        listed_body = listed.json()
        assert listed_body["limit"] == 10
        assert len(listed_body["sessions"]) == 10
        retained_ids = {item["id"] for item in listed_body["sessions"]}
        assert retained_ids == seeded_ids | {created_id}
        assert _workspace_entries(isolated_data_dir) == retained_ids
        assert (
            isolated_data_dir / "workspaces" / created_id / "requirements.md"
        ).is_file()


async def test_concurrent_create_blocks_on_advisory_lock_until_holder_commits(  # noqa: PLR0915
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A second create at 9 blocks on the xact lock until the first commits."""
    await prepare_test_database_async()
    async with _app_client() as (_app, client):
        seeded = await _seed_sessions(client, 9)
        seeded_ids = {item["id"] for item in seeded}
        original_commit = AsyncSession.commit
        first_commit_entered = asyncio.Event()
        release_first_commit = asyncio.Event()
        first_commit_gated = False

        async def _gated_commit(session: AsyncSession) -> None:
            nonlocal first_commit_gated
            if not first_commit_gated:
                first_commit_gated = True
                first_commit_entered.set()
                await release_first_commit.wait()
            await original_commit(session)

        first_response: Any = None
        second_response: Any = None
        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "commit", _gated_commit)
            first_task = asyncio.create_task(
                client.post("/api/sessions", json={"title": "Winner"}),
            )
            second_task: asyncio.Task[Any] | None = None
            try:
                await asyncio.wait_for(first_commit_entered.wait(), timeout=5.0)
                second_task = asyncio.create_task(
                    client.post("/api/sessions", json={"title": "Runner up"}),
                )
                await _wait_for_waiting_advisory_lock(second_task)
                assert not second_task.done()
                assert await _count_session_rows() == 9
                release_first_commit.set()
                first_response, second_response = await asyncio.gather(
                    first_task,
                    second_task,
                )
            finally:
                release_first_commit.set()
                tasks = [first_task]
                if second_task is not None:
                    tasks.append(second_task)
                await asyncio.gather(*tasks, return_exceptions=True)

        assert first_response.status_code == 201
        first_body = first_response.json()
        assert second_response.status_code == 409
        assert second_response.json() == LIMIT_ERROR
        assert await _count_session_rows() == 10
        listed = await client.get("/api/sessions")
        assert listed.status_code == 200
        listed_body = listed.json()
        assert listed_body["limit"] == 10
        retained_ids = {item["id"] for item in listed_body["sessions"]}
        assert retained_ids == seeded_ids | {first_body["id"]}
        assert _workspace_entries(isolated_data_dir) == retained_ids
        assert (
            isolated_data_dir / "workspaces" / first_body["id"] / "requirements.md"
        ).is_file()
        assert await _advisory_lock_is_free()


async def test_external_advisory_lock_blocks_valid_create_but_not_validation(
    isolated_data_dir: Path,
) -> None:
    """Held xact lock blocks valid create until release; malformed POST is 400."""
    await prepare_test_database_async()
    async with _app_client() as (_app, client):
        seeded = await _seed_sessions(client, 9)
        seeded_ids = {item["id"] for item in seeded}
        lock_engine = create_async_engine(str(settings.db_url))
        created: Any = None
        try:
            async with lock_engine.connect() as lock_conn:
                await lock_conn.execute(
                    text("SELECT pg_advisory_xact_lock(:lock_key)"),
                    {"lock_key": SESSION_CREATION_ADVISORY_LOCK_KEY},
                )
                blocked_task = asyncio.create_task(
                    client.post("/api/sessions", json={"title": "Waits"}),
                )
                try:
                    await _wait_for_waiting_advisory_lock(blocked_task)
                    invalid = await client.post(
                        "/api/sessions",
                        content=b"{",
                        headers={"content-type": "application/json"},
                    )
                    assert invalid.status_code == 400
                    assert invalid.json()["error"]["code"] == "invalid_request"
                    assert not blocked_task.done()
                    assert await _count_session_rows() == 9
                    await lock_conn.rollback()
                    created = await blocked_task
                finally:
                    if not blocked_task.done():
                        await lock_conn.rollback()
                    await asyncio.gather(blocked_task, return_exceptions=True)
        finally:
            await lock_engine.dispose()
        assert created is not None
        assert created.status_code == 201
        created_body = created.json()
        assert await _count_session_rows() == 10
        assert _workspace_entries(isolated_data_dir) == seeded_ids | {
            created_body["id"]
        }
        assert await _advisory_lock_is_free()


async def test_commit_failure_rolls_back_workspace_and_releases_creation_lock(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A commit failure returns 500, removes workspace, releases lock, no row."""
    await prepare_test_database_async()
    async with _app_client() as (_app, client):
        seeded = await _seed_sessions(client, 9)
        seeded_ids = {item["id"] for item in seeded}
        original_commit = AsyncSession.commit
        failed_once = False

        async def _fail_commit_once(session: AsyncSession) -> None:
            nonlocal failed_once
            if not failed_once:
                failed_once = True
                raise RuntimeError("simulated commit failure")
            await original_commit(session)

        with monkeypatch.context() as patch:
            patch.setattr(AsyncSession, "commit", _fail_commit_once)
            failed = await client.post(
                "/api/sessions",
                json={"title": "Commit fail"},
            )
        assert failed.status_code == 500
        assert failed.json()["error"]["code"] == "internal_error"
        assert await _count_session_rows() == 9
        assert _workspace_entries(isolated_data_dir) == seeded_ids
        assert await _advisory_lock_is_free()
        recovered = await client.post("/api/sessions", json={"title": "Recovered"})
        assert recovered.status_code == 201
        assert await _count_session_rows() == 10
        assert _workspace_entries(isolated_data_dir) == seeded_ids | {
            recovered.json()["id"]
        }


async def test_workspace_failure_rolls_back_and_releases_creation_lock(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A failed create creates no row/workspace and leaves the next create usable."""
    await prepare_test_database_async()
    async with _app_client() as (app, client):
        seeded = await _seed_sessions(client, 9)
        seeded_ids = {item["id"] for item in seeded}
        workspace_service = app.state.workspace_service
        original_create = workspace_service.create_session_workspace

        def _fail_create(_session_id: Any) -> Any:
            raise WorkspaceError("simulated workspace failure")

        monkeypatch.setattr(
            workspace_service,
            "create_session_workspace",
            _fail_create,
        )
        failed = await client.post("/api/sessions", json={"title": "Will fail"})
        assert failed.status_code == 500
        assert failed.json()["error"]["code"] == "internal_error"
        assert await _count_session_rows() == 9
        assert _workspace_entries(isolated_data_dir) == seeded_ids

        monkeypatch.setattr(
            workspace_service,
            "create_session_workspace",
            original_create,
        )
        recovered = await client.post("/api/sessions", json={"title": "Recovered"})
        assert recovered.status_code == 201
        assert await _count_session_rows() == 10
        assert _workspace_entries(isolated_data_dir) == seeded_ids | {
            recovered.json()["id"]
        }
