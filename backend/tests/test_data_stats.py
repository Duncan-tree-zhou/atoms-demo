"""Contract tests for GET /api/sessions/{id}/data/stats (issue #140)."""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.services import session_data_storage as storage_module
from atoms_backend.services.data_validation import serialize_stored_line
from atoms_backend.services.session_data_storage import SESSION_STORAGE_MAX_BYTES
from atoms_backend.time_utils import format_iso_utc
from tests.test_data_api import _create_session, _seed_file

FIXED_NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
DELETION_STATUSES = (
    SessionStatus.DELETING,
    SessionStatus.DELETE_READY,
    SessionStatus.DELETE_FAILED,
)


@pytest.fixture(autouse=True)
def fixed_stats_clock(monkeypatch: MonkeyPatch) -> None:
    """Freeze the stats clock for deterministic UTC window assertions."""
    monkeypatch.setattr(storage_module, "utc_now", lambda: FIXED_NOW)


def _line(
    collection: str,
    submitted_at: datetime,
    data: dict[str, Any] | None = None,
    *,
    record_id: str | None = None,
) -> bytes:
    """Build one deterministic valid stored record line."""
    return serialize_stored_line(
        record_id=record_id or str(uuid.uuid4()),
        collection=collection,
        submitted_at=format_iso_utc(submitted_at),
        data=data or {"value": "x"},
    )


def _assert_error(response: Any, status: int, code: str) -> None:
    """Assert an error envelope plus no-store caching."""
    assert response.status_code == status, response.text
    assert response.headers.get("cache-control") == "no-store"
    payload = response.json()
    assert set(payload) == {"error"}
    assert payload["error"]["code"] == code
    assert isinstance(payload["error"]["message"], str)


async def test_stats_multiple_collections_windows_malformed_and_totals(
    fastapi_app: FastAPI,
    client: AsyncClient,
    isolated_data_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Stats counts valid records, skips malformed/torn, and computes windows."""
    session_id = await _create_session(client)
    marker = "STATS_PII_SECRET_140"
    t_now = FIXED_NOW
    t_24h_exact = FIXED_NOW - timedelta(hours=24)
    t_25h = FIXED_NOW - timedelta(hours=25)
    t_7d_exact = FIXED_NOW - timedelta(days=7)
    t_8d = FIXED_NOW - timedelta(days=8)
    contact_bytes = (
        _line("contact", t_25h, {"name": marker})
        + _line("contact", t_24h_exact, {"name": "boundary"})
        + _line("contact", t_8d, {"name": "old"})
        + b"not-json\n"
        + b'{"id":"torn"'
    )
    submissions_bytes = (
        _line("submissions", t_now, {"name": "newest"})
        + _line("submissions", t_7d_exact, {"name": "week-boundary"})
        + _line("submissions", t_7d_exact - timedelta(seconds=1), {"name": "older"})
        + _line("submissions", t_now - timedelta(hours=1), {"name": "recent"})
        + b"\n"
    )
    contact_path = _seed_file(
        isolated_data_dir,
        session_id,
        "contact",
        contact_bytes,
    )
    submissions_path = _seed_file(
        isolated_data_dir,
        session_id,
        "submissions",
        submissions_bytes,
    )
    empty_path = _seed_file(isolated_data_dir, session_id, "empty", b"")
    _seed_file(
        isolated_data_dir,
        session_id,
        "broken",
        b"bad-line\n" + b'{"id":"torn"',
    )

    caplog.set_level(logging.DEBUG)
    response = await client.get(f"/api/sessions/{session_id}/data/stats")
    assert response.status_code == 200, response.text
    assert response.headers.get("cache-control") == "no-store"
    payload = response.json()
    assert set(payload) == {
        "session_id",
        "total_records",
        "total_last_24h",
        "total_last_7d",
        "last_submitted_at",
        "collections",
    }
    assert payload["session_id"] == session_id
    names = [entry["name"] for entry in payload["collections"]]
    assert names == ["broken", "contact", "empty", "submissions"]
    by_name = {entry["name"]: entry for entry in payload["collections"]}
    assert by_name["broken"] == {
        "name": "broken",
        "record_count": 0,
        "size_bytes": len(b"bad-line\n" + b'{"id":"torn"'),
        "last_submitted_at": None,
        "last_24h": 0,
        "last_7d": 0,
    }
    assert by_name["empty"] == {
        "name": "empty",
        "record_count": 0,
        "size_bytes": 0,
        "last_submitted_at": None,
        "last_24h": 0,
        "last_7d": 0,
    }
    assert by_name["contact"] == {
        "name": "contact",
        "record_count": 3,
        "size_bytes": contact_path.stat().st_size,
        "last_submitted_at": format_iso_utc(t_24h_exact),
        "last_24h": 1,
        "last_7d": 2,
    }
    assert by_name["submissions"] == {
        "name": "submissions",
        "record_count": 4,
        "size_bytes": submissions_path.stat().st_size,
        "last_submitted_at": format_iso_utc(t_now),
        "last_24h": 2,
        "last_7d": 3,
    }
    assert len(empty_path.read_bytes()) == 0
    assert payload["total_records"] == 7
    assert payload["total_last_24h"] == 3
    assert payload["total_last_7d"] == 5
    assert payload["last_submitted_at"] == format_iso_utc(t_now)
    assert marker not in response.text
    assert marker not in caplog.text


async def test_stats_exact_24h_and_7d_inclusive_boundaries(
    fastapi_app: FastAPI,
    client: AsyncClient,
    isolated_data_dir: Path,
) -> None:
    """Records exactly 24h/7d old count; one second older is excluded."""
    session_id = await _create_session(client)
    lines = [
        _line("submissions", FIXED_NOW),
        _line("submissions", FIXED_NOW - timedelta(hours=24)),
        _line("submissions", FIXED_NOW - timedelta(hours=24, seconds=1)),
        _line("submissions", FIXED_NOW - timedelta(days=7)),
        _line("submissions", FIXED_NOW - timedelta(days=7, seconds=1)),
    ]
    _seed_file(isolated_data_dir, session_id, "submissions", b"".join(lines))
    response = await client.get(f"/api/sessions/{session_id}/data/stats")
    assert response.status_code == 200
    entry = response.json()["collections"][0]
    assert entry["record_count"] == 5
    assert entry["last_24h"] == 2
    assert entry["last_7d"] == 4
    assert entry["last_submitted_at"] == format_iso_utc(FIXED_NOW)


async def test_stats_missing_empty_deletion_statuses_auth_and_404(
    fastapi_app: FastAPI,
    client: AsyncClient,
    dbsession: AsyncSession,
) -> None:
    """Missing/empty/deletion statuses return zeros; auth/unknown/delete 404."""
    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app),
        base_url="http://test",
        timeout=5.0,
    ) as unauth:
        unauthorized = await unauth.get(
            f"/api/sessions/{uuid.uuid4()}/data/stats",
        )
        _assert_error(unauthorized, 401, "not_authenticated")

    unknown = await client.get(f"/api/sessions/{uuid.uuid4()}/data/stats")
    _assert_error(unknown, 404, "session_not_found")
    invalid = await client.get("/api/sessions/not-a-uuid/data/stats")
    _assert_error(invalid, 404, "session_not_found")

    session_id = await _create_session(client)
    empty = await client.get(f"/api/sessions/{session_id}/data/stats")
    assert empty.status_code == 200
    assert empty.json() == {
        "session_id": session_id,
        "total_records": 0,
        "total_last_24h": 0,
        "total_last_7d": 0,
        "last_submitted_at": None,
        "collections": [],
    }

    row = await dbsession.get(Session, uuid.UUID(session_id))
    assert row is not None
    for status in DELETION_STATUSES:
        row.status = status
        await dbsession.flush()
        response = await client.get(f"/api/sessions/{session_id}/data/stats")
        assert response.status_code == 200
        assert response.headers.get("cache-control") == "no-store"
        assert response.json() == {
            "session_id": session_id,
            "total_records": 0,
            "total_last_24h": 0,
            "total_last_7d": 0,
            "last_submitted_at": None,
            "collections": [],
        }
    row.status = SessionStatus.IDLE
    await dbsession.flush()

    # After a session row is deleted (final DELETE), stats returns 404.
    deleted_id = await _create_session(client)
    deleted_row = await dbsession.get(Session, uuid.UUID(deleted_id))
    assert deleted_row is not None
    await dbsession.delete(deleted_row)
    await dbsession.flush()
    gone = await client.get(f"/api/sessions/{deleted_id}/data/stats")
    _assert_error(gone, 404, "session_not_found")


async def test_stats_read_budget_matches_five_mib_scan(
    fastapi_app: FastAPI,
    client: AsyncClient,
    isolated_data_dir: Path,
) -> None:
    """Stats scans at most the 5 MiB read budget consistently with GET /data."""
    session_id = await _create_session(client)
    fixed_id = "00000000-0000-4000-8000-000000000000"
    line_a = serialize_stored_line(
        record_id=fixed_id,
        collection="a",
        submitted_at=format_iso_utc(FIXED_NOW),
        data={"v": "x"},
    )
    line_b = serialize_stored_line(
        record_id=fixed_id,
        collection="b",
        submitted_at=format_iso_utc(FIXED_NOW),
        data={"v": "x"},
    )
    count_a = 3 * 1024 * 1024 // len(line_a)
    size_a = count_a * len(line_a)
    count_b_total = 3 * 1024 * 1024 // len(line_b)
    size_b = count_b_total * len(line_b)
    _seed_file(isolated_data_dir, session_id, "a", line_a * count_a)
    _seed_file(isolated_data_dir, session_id, "b", line_b * count_b_total)
    remaining = SESSION_STORAGE_MAX_BYTES - size_a
    expected_b = remaining // len(line_b)

    response = await client.get(f"/api/sessions/{session_id}/data/stats")
    assert response.status_code == 200
    payload = response.json()
    assert [entry["name"] for entry in payload["collections"]] == ["a", "b"]
    entry_a, entry_b = payload["collections"]
    assert entry_a["record_count"] == count_a
    assert entry_a["size_bytes"] == size_a
    assert entry_b["record_count"] == expected_b
    assert entry_b["size_bytes"] == size_b
    assert payload["total_records"] == count_a + expected_b
    # The existing GET /data read returns the same record count within budget.
    read = await client.get(f"/api/sessions/{session_id}/data", params={"limit": 1})
    assert read.status_code == 200
    assert read.json()["total_records"] == count_a + expected_b
    assert read.json()["truncated"] is True


async def test_stats_storage_error_is_safe_500(
    fastapi_app: FastAPI,
    client: AsyncClient,
    isolated_data_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unsafe storage permissions return a generic 500 with no paths/PII."""
    session_id = await _create_session(client)
    _seed_file(
        isolated_data_dir,
        session_id,
        "submissions",
        _line("submissions", FIXED_NOW, {"marker": "STATS_SECRET_140"}),
    )
    session_dir = isolated_data_dir / "session-storage" / session_id
    session_dir.chmod(0o755)
    caplog.set_level(logging.DEBUG)
    response = await client.get(f"/api/sessions/{session_id}/data/stats")
    _assert_error(response, 500, "internal_error")
    assert "STATS_SECRET_140" not in response.text
    assert "STATS_SECRET_140" not in caplog.text
    assert str(isolated_data_dir) not in response.text
