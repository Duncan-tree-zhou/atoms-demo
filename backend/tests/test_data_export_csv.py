"""Contract tests for GET /api/sessions/{id}/data/export.csv (issue #140)."""

import csv
import io
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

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
BOM = b"\xef\xbb\xbf"
BASE_HEADER = b"collection,id,submitted_at\r\n"
DELETION_STATUSES = (
    SessionStatus.DELETING,
    SessionStatus.DELETE_READY,
    SessionStatus.DELETE_FAILED,
)


@pytest.fixture(autouse=True)
def fixed_export_clock(monkeypatch: MonkeyPatch) -> None:
    """Keep clock helpers deterministic for storage scans."""
    monkeypatch.setattr(storage_module, "utc_now", lambda: FIXED_NOW)


def _line(
    collection: str,
    submitted_at: datetime,
    data: dict[str, object],
    *,
    record_id: str | None = None,
) -> bytes:
    """Build one deterministic valid stored JSONL line."""
    return serialize_stored_line(
        record_id=record_id or str(uuid.uuid4()),
        collection=collection,
        submitted_at=format_iso_utc(submitted_at),
        data=data,
    )


def _assert_error(response: object, status: int, code: str) -> None:
    """Assert error envelope and no-store caching."""
    assert response.status_code == status  # type: ignore[attr-defined]
    assert response.headers.get("cache-control") == "no-store"  # type: ignore[attr-defined]
    payload = response.json()  # type: ignore[attr-defined]
    assert set(payload) == {"error"}
    assert payload["error"]["code"] == code
    assert isinstance(payload["error"]["message"], str)


def _assert_csv_headers(
    response: object,
    session_id: str,
    filter_part: str,
) -> None:
    """Assert exact CSV response headers including filename."""
    short = session_id.replace("-", "")[:8]
    assert response.headers.get("content-type") == "text/csv; charset=utf-8"  # type: ignore[attr-defined]
    assert (
        response.headers.get("content-disposition")  # type: ignore[attr-defined]
        == f'attachment; filename="aether-{short}-{filter_part}.csv"'
    )
    assert response.headers.get("cache-control") == "no-store"  # type: ignore[attr-defined]
    assert response.headers.get("x-content-type-options") == "nosniff"  # type: ignore[attr-defined]


def _parse_csv(content: bytes) -> list[list[str]]:
    """Decode a BOM CSV body and parse it with Python's RFC 4180 reader."""
    assert content[:3] == BOM
    text = content[3:].decode("utf-8")
    return list(csv.reader(io.StringIO(text, newline="")))


async def test_csv_empty_auth_404_invalid_filter_and_headers(
    fastapi_app: FastAPI,
    client: AsyncClient,
) -> None:
    """Empty export returns BOM+header; auth/404/400 and headers are exact."""
    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app),
        base_url="http://test",
        timeout=5.0,
    ) as unauth:
        unauthorized = await unauth.get(
            f"/api/sessions/{uuid.uuid4()}/data/export.csv",
        )
        _assert_error(unauthorized, 401, "not_authenticated")

    unknown = await client.get(f"/api/sessions/{uuid.uuid4()}/data/export.csv")
    _assert_error(unknown, 404, "session_not_found")
    invalid_uuid = await client.get("/api/sessions/not-a-uuid/data/export.csv")
    _assert_error(invalid_uuid, 404, "session_not_found")

    session_id = await _create_session(client)
    empty = await client.get(f"/api/sessions/{session_id}/data/export.csv")
    assert empty.status_code == 200
    assert empty.content == BOM + BASE_HEADER
    _assert_csv_headers(empty, session_id, "all")

    invalid_slug = await client.get(
        f"/api/sessions/{session_id}/data/export.csv",
        params={"collection": "Bad"},
    )
    _assert_error(invalid_slug, 400, "invalid_request")
    duplicate_param = await client.get(
        f"/api/sessions/{session_id}/data/export.csv?collection=a&collection=b",
    )
    _assert_error(duplicate_param, 400, "invalid_request")
    # An invalid filter precedes the session-existence check.
    invalid_unknown = await client.get(
        f"/api/sessions/{uuid.uuid4()}/data/export.csv",
        params={"collection": "Bad"},
    )
    _assert_error(invalid_unknown, 400, "invalid_request")


async def test_csv_empty_filter_and_all_exports(
    fastapi_app: FastAPI,
    client: AsyncClient,
    isolated_data_dir: Path,
) -> None:
    """Omitted collection exports all; filter exports one with exact filename."""
    session_id = await _create_session(client)
    _seed_file(
        isolated_data_dir,
        session_id,
        "submissions",
        _line(
            "submissions",
            FIXED_NOW,
            {"name": "Ada"},
            record_id="11111111-1111-4111-8111-111111111111",
        ),
    )
    _seed_file(
        isolated_data_dir,
        session_id,
        "contact",
        _line(
            "contact",
            FIXED_NOW + timedelta(seconds=1),
            {"email": "a@b.co"},
            record_id="22222222-2222-4222-8222-222222222222",
        ),
    )
    all_export = await client.get(f"/api/sessions/{session_id}/data/export.csv")
    assert all_export.status_code == 200
    _assert_csv_headers(all_export, session_id, "all")
    rows = _parse_csv(all_export.content)
    assert rows[0] == ["collection", "id", "submitted_at", "name", "email"]
    assert rows[1][0] == "submissions"
    assert rows[1][3] == "Ada"
    assert rows[2][0] == "contact"
    assert rows[2][3] == ""
    assert rows[2][4] == "a@b.co"

    filtered = await client.get(
        f"/api/sessions/{session_id}/data/export.csv",
        params={"collection": "submissions"},
    )
    assert filtered.status_code == 200
    _assert_csv_headers(filtered, session_id, "submissions")
    filtered_rows = _parse_csv(filtered.content)
    assert filtered_rows == [
        ["collection", "id", "submitted_at", "name"],
        [
            "submissions",
            "11111111-1111-4111-8111-111111111111",
            format_iso_utc(FIXED_NOW),
            "Ada",
        ],
    ]


async def test_csv_empty_and_deletion_statuses_and_final_delete(
    fastapi_app: FastAPI,
    client: AsyncClient,
    dbsession: AsyncSession,
) -> None:
    """Deletion statuses with missing storage return 200 BOM+header; gone 404."""
    session_id = await _create_session(client)
    row = await dbsession.get(Session, uuid.UUID(session_id))
    assert row is not None
    for status in DELETION_STATUSES:
        row.status = status
        await dbsession.flush()
        response = await client.get(f"/api/sessions/{session_id}/data/export.csv")
        assert response.status_code == 200
        assert response.content == BOM + BASE_HEADER
        _assert_csv_headers(response, session_id, "all")
    row.status = SessionStatus.IDLE
    await dbsession.flush()

    deleted_id = await _create_session(client)
    deleted_row = await dbsession.get(Session, uuid.UUID(deleted_id))
    assert deleted_row is not None
    await dbsession.delete(deleted_row)
    await dbsession.flush()
    gone = await client.get(f"/api/sessions/{deleted_id}/data/export.csv")
    _assert_error(gone, 404, "session_not_found")


async def test_csv_ordering_ties_union_headers_collisions_and_value_formatting(
    fastapi_app: FastAPI,
    client: AsyncClient,
    isolated_data_dir: Path,
) -> None:
    """Oldest-first tie ordering, first-seen union/collision headers, values."""
    session_id = await _create_session(client)
    t0 = FIXED_NOW - timedelta(minutes=10)
    t1 = FIXED_NOW - timedelta(minutes=5)
    id_a1 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1"
    id_a2 = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2"
    id_b1 = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1"
    lines_a = _line(
        "a",
        t0,
        {
            "collection": "reserved",
            "data_collection": "literal",
            "id": "reserved-id",
            "data_collection_2": "literal-2",
            "submitted_at": "reserved-time",
            "data_id": "literal-id",
            "text": "héllo, 世界",
            "num": -12.5,
            "count": 7,
            "flag": True,
            "off": False,
            "nothing": None,
            "obj": {"k": 1, "u": "é"},
            "arr": [1, "x", None],
            "empty": "",
        },
        record_id=id_a1,
    ) + _line("a", t1, {"later": "z"}, record_id=id_a2)
    lines_b = _line(
        "b",
        t0,
        {"extra": "b-value", "text": "from-b"},
        record_id=id_b1,
    )
    _seed_file(isolated_data_dir, session_id, "a", lines_a)
    _seed_file(isolated_data_dir, session_id, "b", lines_b)

    response = await client.get(f"/api/sessions/{session_id}/data/export.csv")
    assert response.status_code == 200
    assert response.content.endswith(b"\r\n")
    rows = _parse_csv(response.content)
    expected_columns = [
        "collection",
        "id",
        "submitted_at",
        "data_collection",
        "data_collection_2",
        "data_id",
        "data_collection_2_2",
        "data_submitted_at",
        "data_id_2",
        "text",
        "num",
        "count",
        "flag",
        "off",
        "nothing",
        "obj",
        "arr",
        "empty",
        "extra",
        "later",
    ]
    assert rows[0] == expected_columns
    assert len(expected_columns) == len(set(expected_columns))
    assert len(rows) == 4
    assert rows[1] == [
        "a",
        id_a1,
        format_iso_utc(t0),
        "reserved",
        "literal",
        "reserved-id",
        "literal-2",
        "reserved-time",
        "literal-id",
        "héllo, 世界",
        "'-12.5",
        "7",
        "true",
        "false",
        "",
        '{"k":1,"u":"é"}',
        '[1,"x",null]',
        "",
        "",
        "",
    ]
    # Tie at t0: collection name ascending puts a line 1 before b line 1.
    assert rows[2][0:3] == ["b", id_b1, format_iso_utc(t0)]
    assert rows[2][9] == "from-b"
    assert rows[2][18] == "b-value"
    assert rows[3][0:3] == ["a", id_a2, format_iso_utc(t1)]
    assert rows[3][19] == "z"


async def test_csv_formula_neutralization_and_rfc4180_quoting(
    fastapi_app: FastAPI,
    client: AsyncClient,
    isolated_data_dir: Path,
) -> None:
    """Header/data formula triggers are prefixed before CSV quoting."""
    session_id = await _create_session(client)
    record_id = "cccccccc-cccc-4ccc-8ccc-ccccccccccc1"
    data: dict[str, object] = {
        "=SUM(A1)": "=1+1",
        "+plus": "+1",
        "-minus": "-1",
        "@at": "@cmd",
        "\ttab": "\ttab-value",
        "\rcr": "\rcr-value",
        "comma": 'Liu, "Mei"',
        "cr": "a\rb",
        "lf": "a\nb",
        "tabmid": "x\ty",
    }
    _seed_file(
        isolated_data_dir,
        session_id,
        "submissions",
        _line("submissions", FIXED_NOW, data, record_id=record_id),
    )
    response = await client.get(f"/api/sessions/{session_id}/data/export.csv")
    assert response.status_code == 200
    rows = _parse_csv(response.content)
    assert rows[0] == [
        "collection",
        "id",
        "submitted_at",
        "'=SUM(A1)",
        "'+plus",
        "'-minus",
        "'@at",
        "'\ttab",
        "'\rcr",
        "comma",
        "cr",
        "lf",
        "tabmid",
    ]
    assert rows[1] == [
        "submissions",
        record_id,
        format_iso_utc(FIXED_NOW),
        "'=1+1",
        "'+1",
        "'-1",
        "'@cmd",
        "'\ttab-value",
        "'\rcr-value",
        'Liu, "Mei"',
        "a\rb",
        "a\nb",
        "x\ty",
    ]
    body = response.content[3:].decode("utf-8")
    assert body.endswith("\r\n")
    # RFC 4180 serialization specifics on the raw bytes.
    assert '"Liu, ""Mei"""' in body
    assert '"a\rb"' in body
    assert '"a\nb"' in body
    assert '"\'=1+1"' not in body  # no comma/quote/CR/LF -> no quotes
    assert ",'=1+1," in body
    assert '"\'a\rb"' not in body
    assert '"a\rb"' in body


async def test_csv_malformed_torn_skipped_logs_clean_and_budget(
    fastapi_app: FastAPI,
    client: AsyncClient,
    isolated_data_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Malformed/torn lines are skipped; logs contain no PII; 5 MiB budget."""
    session_id = await _create_session(client)
    marker = "CSV_PII_SECRET_140"
    good = _line("submissions", FIXED_NOW, {"name": marker})
    malformed = b"not-json\n"
    torn = b'{"id":"torn"'
    _seed_file(isolated_data_dir, session_id, "submissions", good + malformed + torn)
    caplog.set_level(logging.DEBUG)
    response = await client.get(f"/api/sessions/{session_id}/data/export.csv")
    assert response.status_code == 200
    assert marker.encode() in response.content
    assert b"not-json" not in response.content
    assert marker not in caplog.text
    assert _parse_csv(response.content)[0] == [
        "collection",
        "id",
        "submitted_at",
        "name",
    ]

    # 5 MiB read-budget behavior matches stats scanning.
    budget_session = await _create_session(client)
    line_a = serialize_stored_line(
        record_id="00000000-0000-4000-8000-000000000000",
        collection="a",
        submitted_at=format_iso_utc(FIXED_NOW),
        data={"v": "x"},
    )
    line_b = serialize_stored_line(
        record_id="00000000-0000-4000-8000-000000000000",
        collection="b",
        submitted_at=format_iso_utc(FIXED_NOW),
        data={"v": "x"},
    )
    count_a = 3 * 1024 * 1024 // len(line_a)
    size_a = count_a * len(line_a)
    count_b_total = 3 * 1024 * 1024 // len(line_b)
    _seed_file(isolated_data_dir, budget_session, "a", line_a * count_a)
    _seed_file(isolated_data_dir, budget_session, "b", line_b * count_b_total)
    expected_b = (SESSION_STORAGE_MAX_BYTES - size_a) // len(line_b)
    budget_export = await client.get(
        f"/api/sessions/{budget_session}/data/export.csv",
    )
    assert budget_export.status_code == 200
    text = budget_export.content[3:].decode("utf-8")
    rows = [line for line in text.split("\r\n") if line]
    assert len(rows) == 1 + count_a + expected_b
    assert rows[0] == "collection,id,submitted_at,v"
