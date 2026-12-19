"""HTTP contract tests for public data submission and console data reading."""

import asyncio
import json
import logging
import stat
import time
import uuid
from collections.abc import AsyncIterator, MutableMapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch
from redis import Redis as SyncRedis
from redis.asyncio import ConnectionPool, Redis
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.services import data_rate_limit
from atoms_backend.services.data_validation import serialize_stored_line
from atoms_backend.services.redis.dependency import get_redis_pool
from atoms_backend.services.session_data_storage import (
    COLLECTION_MAX_RECORDS,
    SESSION_STORAGE_MAX_BYTES,
)
from atoms_backend.settings import settings
from atoms_backend.time_utils import format_iso_utc
from atoms_backend.web.application import get_app
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import authenticated_async_client, authenticated_test_client
from tests.ws_helpers import (
    make_ws_app,
    prepare_test_database,
    prepare_test_database_async,
)

FIXED_NOW = 1_000_000_000.0
FIXED_WINDOW = int(FIXED_NOW // 60)
FIXED_RETRY_AFTER = "20"
DELETION_STATUSES = (
    SessionStatus.DELETING,
    SessionStatus.DELETE_READY,
    SessionStatus.DELETE_FAILED,
)


@pytest.fixture(autouse=True)
def fixed_rate_clock(monkeypatch: MonkeyPatch) -> None:
    """Pin the fixed window so Retry-After and Redis keys are deterministic."""
    monkeypatch.setattr(data_rate_limit, "_now", lambda: FIXED_NOW)


@pytest.fixture(autouse=True)
def clean_rate_limit_keys() -> Any:
    """Clear only website-data rate-limit keys before/after every test."""

    def clear() -> None:
        client = SyncRedis.from_url(str(settings.redis_url), decode_responses=True)
        try:
            keys = list(client.scan_iter("ratelimit:*"))
            if keys:
                client.delete(*keys)
        finally:
            client.close()

    clear()
    yield
    clear()


@asynccontextmanager
async def _http_client(
    app: FastAPI,
    *,
    peer: str = "127.0.0.1",
) -> AsyncIterator[AsyncClient]:
    """Create an AsyncClient with a deterministic direct ASGI peer address."""
    transport = ASGITransport(app=app, client=(peer, 45678))
    async with authenticated_async_client(
        transport=transport,
        base_url="http://test",
        timeout=10.0,
    ) as client:
        yield client


async def _create_session(client: AsyncClient, title: str = "Data test") -> str:
    """Create a session over the public API and return its UUID string."""
    response = await client.post("/api/sessions", json={"title": title})
    assert response.status_code == 201
    session_id: str = response.json()["id"]
    return session_id


def _record_line(
    collection: str,
    data: dict[str, Any],
    *,
    submitted_at: datetime | None = None,
) -> bytes:
    """Serialize one valid stored record line for test seeding."""
    return serialize_stored_line(
        record_id=str(uuid.uuid4()),
        collection=collection,
        submitted_at=format_iso_utc(
            submitted_at or datetime(2026, 12, 19, 8, 0, tzinfo=UTC),
        ),
        data=data,
    )


def _seed_file(
    data_dir: Path,
    session_id: str,
    collection: str,
    content: bytes,
) -> Path:
    """Seed one 0600 collection file under 0700 storage directories."""
    root = data_dir / "session-storage"
    root.mkdir(parents=True, exist_ok=True)
    root.chmod(0o700)
    session_dir = root / session_id
    session_dir.mkdir(exist_ok=True)
    session_dir.chmod(0o700)
    path = session_dir / f"{collection}.jsonl"
    path.write_bytes(content)
    path.chmod(0o600)
    return path


def _seed_records(
    data_dir: Path,
    session_id: str,
    collection: str,
    count: int,
    *,
    start: int = 0,
) -> Path:
    """Seed valid records into one collection file."""
    lines = b"".join(
        _record_line(collection, {"index": index})
        for index in range(start, start + count)
    )
    return _seed_file(data_dir, session_id, collection, lines)


async def _post_data(
    client: AsyncClient,
    session_id: str,
    collection: str,
    data: dict[str, Any] | None = None,
    *,
    raw: bytes | None = None,
    content_type: str | None = "application/json",
    headers: dict[str, str] | list[tuple[str, str]] | None = None,
) -> Any:
    """POST one data submission with configurable raw body/content type."""
    body = raw if raw is not None else json.dumps(data or {}).encode("utf-8")
    request_headers: dict[str, str] = {}
    if content_type is not None:
        request_headers["Content-Type"] = content_type
    if isinstance(headers, dict):
        request_headers.update(headers)
    elif headers is not None:
        return await client.post(
            f"/api/public/sessions/{session_id}/data/{collection}",
            content=body,
            headers=[*request_headers.items(), *headers],
        )
    return await client.post(
        f"/api/public/sessions/{session_id}/data/{collection}",
        content=body,
        headers=request_headers,
    )


def _assert_error(
    response: Any,
    status: int,
    code: str,
) -> dict[str, Any]:
    """Assert a contract error envelope and no-store caching."""
    assert response.status_code == status
    assert response.headers.get("cache-control") == "no-store"
    payload = response.json()
    assert set(payload) == {"error"}
    assert set(payload["error"]) == {"code", "message"}
    assert payload["error"]["code"] == code
    assert isinstance(payload["error"]["message"], str) and payload["error"]["message"]
    return payload


async def _rate_keys(redis_pool: ConnectionPool) -> list[str]:
    """List all website-data rate-limit Redis keys sorted and decoded."""
    async with Redis(connection_pool=redis_pool) as redis:
        keys = [key async for key in redis.scan_iter("ratelimit:*")]
    return sorted(
        key.decode("utf-8") if isinstance(key, bytes) else str(key) for key in keys
    )


async def test_public_submit_and_console_read_round_trip(
    fastapi_app: FastAPI,
    test_redis_pool: ConnectionPool,
    isolated_data_dir: Path,
) -> None:
    """A valid public POST returns 201/no-store, appends JSONL, and GET reads it."""
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        response = await _post_data(
            client,
            session_id,
            "submissions",
            {"name": "Ada", "email": "ada@example.com", "message": "Hello!"},
        )
        assert response.status_code == 201
        assert response.headers.get("cache-control") == "no-store"
        payload = response.json()
        assert set(payload) == {"ok", "id", "collection", "submitted_at"}
        assert payload["ok"] is True
        assert uuid.UUID(payload["id"]).version == 4
        assert payload["collection"] == "submissions"
        assert payload["submitted_at"].endswith("Z")
        datetime.fromisoformat(payload["submitted_at"].replace("Z", "+00:00"))

        file_path = (
            isolated_data_dir / "session-storage" / session_id / "submissions.jsonl"
        )
        assert file_path.is_file()
        assert stat.S_IMODE(file_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(file_path.parent.stat().st_mode) == 0o700
        lines = file_path.read_bytes().split(b"\n")
        assert lines[-1] == b""
        assert len(lines) == 2
        stored = json.loads(lines[0])
        assert stored == {
            "id": payload["id"],
            "collection": "submissions",
            "submitted_at": payload["submitted_at"],
            "data": {
                "name": "Ada",
                "email": "ada@example.com",
                "message": "Hello!",
            },
        }

        read_response = await client.get(f"/api/sessions/{session_id}/data")
        assert read_response.status_code == 200
        assert read_response.headers.get("cache-control") == "no-store"
        read = read_response.json()
        assert set(read) == {"collections", "records", "total_records", "truncated"}
        assert read["collections"] == [
            {
                "name": "submissions",
                "file": "submissions.jsonl",
                "record_count": 1,
                "size_bytes": len(lines[0]) + 1,
                "updated_at": read["collections"][0]["updated_at"],
            },
        ]
        assert read["collections"][0]["updated_at"].endswith("Z")
        assert read["records"] == [
            {
                "collection": "submissions",
                "file": "submissions.jsonl",
                "line": 1,
                "id": payload["id"],
                "submitted_at": payload["submitted_at"],
                "data": {
                    "name": "Ada",
                    "email": "ada@example.com",
                    "message": "Hello!",
                },
            },
        ]
        assert read["total_records"] == 1
        assert read["truncated"] is False

        filtered = await client.get(
            f"/api/sessions/{session_id}/data",
            params={"collection": "submissions"},
        )
        assert filtered.status_code == 200
        assert filtered.json()["total_records"] == 1
        assert len(filtered.json()["records"]) == 1

        other = await client.get(
            f"/api/sessions/{session_id}/data",
            params={"collection": "contact"},
        )
        assert other.status_code == 200
        assert other.json()["records"] == []
        assert other.json()["total_records"] == 0
        assert other.json()["truncated"] is False
        assert [item["name"] for item in other.json()["collections"]] == [
            "submissions",
        ]


async def test_public_submit_unicode_uses_ensure_ascii_false(
    fastapi_app: FastAPI,
    isolated_data_dir: Path,
) -> None:
    """Unicode is stored/read as UTF-8 without ASCII escapes."""
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        data = {"name": "José 你好", "message": "line1\nline2"}
        response = await _post_data(client, session_id, "submissions", data)
        assert response.status_code == 201
        raw_line = (
            isolated_data_dir / "session-storage" / session_id / "submissions.jsonl"
        ).read_bytes()
        assert "José 你好".encode() in raw_line
        assert b"\\u" not in raw_line
        assert json.loads(raw_line)["data"] == data

        read_response = await client.get(f"/api/sessions/{session_id}/data")
        assert read_response.status_code == 200
        assert "José 你好".encode() in read_response.content
        assert read_response.json()["records"][0]["data"] == data


async def test_strict_processing_order_collection_rate_session_body(
    fastapi_app: FastAPI,
    test_redis_pool: ConnectionPool,
    isolated_data_dir: Path,
    dbsession: AsyncSession,
) -> None:
    """Collection syntax → rate → session status → body validation order holds."""
    async with _http_client(fastapi_app) as client:
        # (1) Invalid collection syntax is rejected before Redis/DB work.
        invalid_collection = await _post_data(
            client,
            str(uuid.uuid4()),
            "BadSlug",
            {"a": 1},
        )
        _assert_error(invalid_collection, 400, "invalid_request")
        assert await _rate_keys(test_redis_pool) == []
        traversal_session = str(uuid.uuid4())
        for traversal_path in (
            f"/api/public/sessions/{traversal_session}/data/..%2Fetc",
            f"/api/public/sessions/..%2F{traversal_session}/data/submissions",
        ):
            traversal = await client.post(
                traversal_path,
                content=b'{"a":1}',
                headers={"Content-Type": "application/json"},
            )
            assert traversal.status_code in {400, 404}
        assert not (isolated_data_dir / "session-storage" / traversal_session).exists()

        # (2) Rate step counts before the session lookup (malformed UUID uses
        # the bounded "invalid" session bucket).
        malformed_session = await _post_data(
            client,
            "not-a-uuid",
            "submissions",
            {"a": 1},
        )
        _assert_error(malformed_session, 404, "session_not_found")
        assert await _rate_keys(test_redis_pool) == [
            f"ratelimit:data-ip:127.0.0.1:{FIXED_WINDOW}",
            f"ratelimit:data:invalid:127.0.0.1:{FIXED_WINDOW}",
        ]
        async with Redis(connection_pool=test_redis_pool) as redis:
            for key in (
                f"ratelimit:data-ip:127.0.0.1:{FIXED_WINDOW}",
                f"ratelimit:data:invalid:127.0.0.1:{FIXED_WINDOW}",
            ):
                assert int(await redis.get(key) or 0) == 1
                assert 0 < await redis.ttl(key) <= 120

        unknown_session_id = str(uuid.uuid4())
        unknown = await _post_data(
            client,
            unknown_session_id,
            "submissions",
            {"a": 1},
        )
        _assert_error(unknown, 404, "session_not_found")
        assert (
            f"ratelimit:data:{unknown_session_id}:127.0.0.1:{FIXED_WINDOW}"
            in await _rate_keys(test_redis_pool)
        )

        # (3) Session existence/deletion status precedes body/size validation.
        session_id = await _create_session(client)
        missing_content_type_unknown = await _post_data(
            client,
            str(uuid.uuid4()),
            "submissions",
            raw=b"{not json",
            content_type=None,
        )
        _assert_error(missing_content_type_unknown, 404, "session_not_found")

        session = await dbsession.get(Session, uuid.UUID(session_id))
        assert session is not None
        session.status = SessionStatus.DELETE_READY
        await dbsession.flush()
        oversized_deleting = await _post_data(
            client,
            session_id,
            "submissions",
            raw=b"x" * (17 * 1024),
            headers={"Content-Type": "application/json"},
        )
        _assert_error(oversized_deleting, 404, "session_not_found")
        storage_file = (
            isolated_data_dir / "session-storage" / session_id / "submissions.jsonl"
        )
        assert not storage_file.exists()

        # (4) On a live session, content-type/body validation precedes quota/write.
        session.status = SessionStatus.IDLE
        await dbsession.flush()
        invalid_body = await _post_data(
            client,
            session_id,
            "submissions",
            raw=b"{not json",
            headers={"Content-Type": "application/json"},
        )
        _assert_error(invalid_body, 400, "invalid_request")
        assert not storage_file.exists()


async def test_rate_limit_60_per_minute_contract_retry_after_and_no_write(
    fastapi_app: FastAPI,
    test_redis_pool: ConnectionPool,
    isolated_data_dir: Path,
) -> None:
    """The 61st POST in the window gets 429 + Retry-After and writes nothing."""
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        file_path = (
            isolated_data_dir / "session-storage" / session_id / "submissions.jsonl"
        )
        for index in range(60):
            response = await _post_data(
                client,
                session_id,
                "submissions",
                {"index": index},
            )
            assert response.status_code == 201
        assert len(file_path.read_bytes().split(b"\n")) - 1 == 60
        before = file_path.read_bytes()

        limited = await _post_data(
            client,
            session_id,
            "submissions",
            {"secret_marker": "SHOULD_NOT_APPEAR"},
        )
        error = _assert_error(limited, 429, "rate_limited")
        assert limited.headers.get("retry-after") == FIXED_RETRY_AFTER
        assert "SHOULD_NOT_APPEAR" not in json.dumps(error)
        assert file_path.read_bytes() == before

        session_key = f"ratelimit:data:{session_id}:127.0.0.1:{FIXED_WINDOW}"
        global_key = f"ratelimit:data-ip:127.0.0.1:{FIXED_WINDOW}"
        async with Redis(connection_pool=test_redis_pool) as redis:
            assert int(await redis.get(session_key) or 0) == 61
            assert int(await redis.get(global_key) or 0) == 61
            for key in (session_key, global_key):
                assert 0 < await redis.ttl(key) <= 120


async def test_global_ip_cap_bounds_unknown_session_attempts_and_keys(
    fastapi_app: FastAPI,
    test_redis_pool: ConnectionPool,
    monkeypatch: MonkeyPatch,
) -> None:
    """A global per-IP cap stops random-session UUID floods and key growth."""
    monkeypatch.setattr(settings, "data_global_rate_limit_per_minute", 3)
    async with _http_client(fastapi_app) as client:
        attempts = [
            await _post_data(client, str(uuid.uuid4()), "submissions", {"a": 1})
            for _ in range(4)
        ]
        for response in attempts[:3]:
            _assert_error(response, 404, "session_not_found")
        limited = attempts[3]
        _assert_error(limited, 429, "rate_limited")
        assert limited.headers.get("retry-after") == FIXED_RETRY_AFTER
        keys = await _rate_keys(test_redis_pool)
        global_key = f"ratelimit:data-ip:127.0.0.1:{FIXED_WINDOW}"
        assert global_key in keys
        session_keys = [key for key in keys if key.startswith("ratelimit:data:")]
        assert len(session_keys) == 3
        async with Redis(connection_pool=test_redis_pool) as redis:
            assert int(await redis.get(global_key) or 0) == 4
            for key in keys:
                assert 0 < await redis.ttl(key) <= 120


async def test_rate_limit_counts_invalid_body_and_oversized_attempts(
    fastapi_app: FastAPI,
    test_redis_pool: ConnectionPool,
    monkeypatch: MonkeyPatch,
) -> None:
    """Every attempt reaching the rate step counts, even invalid/oversized ones."""
    monkeypatch.setattr(settings, "data_rate_limit_per_minute", 2)
    monkeypatch.setattr(settings, "data_global_rate_limit_per_minute", 100)
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        first = await _post_data(
            client,
            session_id,
            "submissions",
            raw=b"{bad",
            headers={"Content-Type": "application/json"},
        )
        second = await _post_data(
            client,
            session_id,
            "submissions",
            raw=b"x" * (17 * 1024),
            headers={"Content-Type": "application/json"},
        )
        third = await _post_data(
            client,
            session_id,
            "submissions",
            {"valid": True},
        )
        _assert_error(first, 400, "invalid_request")
        _assert_error(second, 413, "payload_too_large")
        _assert_error(third, 429, "rate_limited")
        assert third.headers.get("retry-after") == FIXED_RETRY_AFTER
        session_key = f"ratelimit:data:{session_id}:127.0.0.1:{FIXED_WINDOW}"
        async with Redis(connection_pool=test_redis_pool) as redis:
            assert int(await redis.get(session_key) or 0) == 3


async def test_body_size_content_type_and_strict_json_validation_matrix(
    fastapi_app: FastAPI,
    isolated_data_dir: Path,
) -> None:
    """Oversized/type/invalid JSON cases return contract errors, never 500."""
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        file_path = (
            isolated_data_dir / "session-storage" / session_id / "submissions.jsonl"
        )

        # Raw body size boundary: exactly 16 KiB passes size then fails the
        # compact serialized-data 8 KiB limit with 400; 17 KiB is 413.
        raw_16k = b'{"s":"' + b"a" * (16 * 1024 - 8) + b'"}'
        assert len(raw_16k) == 16 * 1024
        too_big_data = await _post_data(
            client,
            session_id,
            "submissions",
            raw=raw_16k,
            headers={"Content-Type": "application/json"},
        )
        _assert_error(too_big_data, 400, "invalid_request")

        raw_16k_plus = raw_16k + b" "
        raw_too_large = await _post_data(
            client,
            session_id,
            "submissions",
            raw=raw_16k_plus,
            headers={"Content-Type": "application/json"},
        )
        _assert_error(raw_too_large, 413, "payload_too_large")
        assert not file_path.exists()

        # Global request-body middleware rejects >1 MiB with no-store too.
        middleware_large = await _post_data(
            client,
            session_id,
            "submissions",
            raw=b"x" * (settings.max_request_body_bytes + 1),
            headers={"Content-Type": "application/json"},
        )
        _assert_error(middleware_large, 413, "payload_too_large")

        # Content-Type handling.
        for bad_type in (
            None,
            "text/plain",
            "application/json; charset=iso-8859-1",
            "application/json; foo=bar",
            "application/json; charset=utf-8; charset=utf-8",
        ):
            response = await _post_data(
                client,
                session_id,
                "submissions",
                raw=b'{"a":1}',
                content_type=bad_type,
            )
            _assert_error(response, 400, "invalid_request")
        accepted = await _post_data(
            client,
            session_id,
            "submissions",
            raw=b'{"a":1}',
            content_type='APPLICATION/JSON; Charset="UTF-8"',
        )
        assert accepted.status_code == 201
        assert accepted.headers.get("cache-control") == "no-store"

        # Strict JSON body matrix: all 400 invalid_request, never 500.
        fifty_keys = {f"k{index}": index for index in range(50)}
        fifty_one_keys = {f"k{index}": index for index in range(51)}
        depth4 = {"a": {"b": {"c": {"d": 1}}}}
        depth5 = {"a": {"b": {"c": {"d": {"e": 1}}}}}
        exact_8k = b'{"s":"' + b"b" * (8 * 1024 - 8) + b'"}'
        assert len(exact_8k) == 8 * 1024
        over_8k = b'{"s":"' + b"b" * (8 * 1024 - 7) + b'"}'

        valid_cases: list[tuple[bytes, str]] = [
            (json.dumps(fifty_keys).encode(), "application/json"),
            (json.dumps(depth4).encode(), "application/json"),
            (exact_8k, "application/json"),
            (b'{"n":1.5,"b":true,"z":null,"arr":[1,"x"]}', "application/json"),
        ]
        for raw, good_content_type in valid_cases:
            response = await _post_data(
                client,
                session_id,
                "submissions",
                raw=raw,
                content_type=good_content_type,
            )
            assert response.status_code == 201, raw[:80]

        invalid_cases: list[tuple[bytes, str | None]] = [
            (b"", "application/json"),
            (b"{", "application/json"),
            (b"[]", "application/json"),
            (b"null", "application/json"),
            (b'"text"', "application/json"),
            (b"123", "application/json"),
            (b"true", "application/json"),
            (b'{"a":1,"a":2}', "application/json"),
            (b'{"a":{"b":1,"b":2}}', "application/json"),
            (b'{"n":NaN}', "application/json"),
            (b'{"n":Infinity}', "application/json"),
            (b'{"n":-Infinity}', "application/json"),
            (b'{"n":1e400}', "application/json"),
            (b'{"a":"\\ud800"}', "application/json"),
            (b'{"\\udc00":1}', "application/json"),
            (b'{"a":"\xff"}', "application/json"),
            (b'{"a":' * 900 + b"1" + b"}" * 900, "application/json"),
            (b"[" * 2000 + b"]" * 2000, "application/json"),
            (json.dumps(fifty_one_keys).encode(), "application/json"),
            (json.dumps(depth5).encode(), "application/json"),
            (over_8k, "application/json"),
        ]
        for raw, content_type in invalid_cases:
            response = await _post_data(
                client,
                session_id,
                "submissions",
                raw=raw,
                content_type=content_type,
            )
            error = _assert_error(response, 400, "invalid_request")
            assert len(error["error"]["message"]) < 200
        assert len(file_path.read_bytes().split(b"\n")) - 1 == len(valid_cases) + 1


async def test_trailing_slash_data_paths_include_no_store_and_redirects(
    fastapi_app: FastAPI,
    test_redis_pool: ConnectionPool,
    isolated_data_dir: Path,
) -> None:
    """Trailing-slash GET/POST redirects and oversize 413 include no-store."""
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        for path in (
            f"/api/sessions/{session_id}/data/",
            f"/api/sessions/{session_id}/data//",
        ):
            response = await client.get(path)
            assert response.status_code in {307, 308}
            assert response.headers.get("cache-control") == "no-store"
        for path in (
            f"/api/public/sessions/{session_id}/data/submissions/",
            f"/api/public/sessions/{session_id}/data/submissions//",
        ):
            response = await client.post(
                path,
                content=b'{"name":"Ada"}',
                headers={"Content-Type": "application/json"},
            )
            assert response.status_code in {307, 308}
            assert response.headers.get("cache-control") == "no-store"
        # Redirects never reach rate counting or storage writes.
        assert await _rate_keys(test_redis_pool) == []
        assert not (
            isolated_data_dir / "session-storage" / session_id / "submissions.jsonl"
        ).exists()

        huge = b"x" * (settings.max_request_body_bytes + 1)
        for path in (
            f"/api/public/sessions/{session_id}/data/submissions/",
            f"/api/public/sessions/{session_id}/data/submissions",
        ):
            response = await client.post(
                path,
                content=huge,
                headers={"Content-Type": "application/json"},
            )
            _assert_error(response, 413, "payload_too_large")


async def test_large_public_post_aborts_early_without_buffering(
    fastapi_app: FastAPI,
    isolated_data_dir: Path,
) -> None:
    """A 900 KiB public POST returns 413 early and aborts streaming receive."""
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        response = await client.post(
            f"/api/public/sessions/{session_id}/data/submissions",
            content=b"x" * (900 * 1024),
            headers={"Content-Type": "application/json"},
        )
        _assert_error(response, 413, "payload_too_large")
        assert not (
            isolated_data_dir / "session-storage" / session_id / "submissions.jsonl"
        ).exists()

        # Direct ASGI streaming probe: only the first chunk is read before the
        # 413 response is produced (never buffering the remaining chunks).
        chunks = [b"x" * 20000, *([b"y" * 20000] * 10)]
        state = {"calls": 0, "index": 0}
        total = sum(len(chunk) for chunk in chunks)

        async def receive() -> dict[str, Any]:
            state["calls"] += 1
            if state["index"] < len(chunks):
                chunk = chunks[state["index"]]
                state["index"] += 1
                return {
                    "type": "http.request",
                    "body": chunk,
                    "more_body": True,
                }
            return {"type": "http.request", "body": b"", "more_body": False}

        messages: list[dict[str, Any]] = []

        async def send(message: MutableMapping[str, Any]) -> None:
            messages.append(dict(message))

        path = f"/api/public/sessions/{session_id}/data/submissions"
        scope: dict[str, Any] = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"test"),
                (b"content-type", b"application/json"),
                (b"content-length", str(total).encode()),
            ],
            "client": ("127.0.0.1", 45678),
            "server": ("test", 80),
            "state": {},
        }
        await fastapi_app(scope, receive, send)
        start = next(
            message
            for message in messages
            if message.get("type") == "http.response.start"
        )
        assert start["status"] == 413
        header_map = {name.lower(): value for name, value in start.get("headers", [])}
        assert header_map.get(b"cache-control") == b"no-store"
        body = b"".join(
            message.get("body", b"")
            for message in messages
            if message.get("type") == "http.response.body"
        )
        assert json.loads(body)["error"]["code"] == "payload_too_large"
        assert state["index"] == 1
        assert state["calls"] <= 2


async def test_quota_boundaries_via_api_and_concurrent_atomic_appends(
    fastapi_app: FastAPI,
    isolated_data_dir: Path,
) -> None:
    """1000th record succeeds, 1001st is 413; concurrent appends stay atomic."""
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        file_path = _seed_records(
            isolated_data_dir,
            session_id,
            "submissions",
            COLLECTION_MAX_RECORDS - 1,
        )
        ok = await _post_data(client, session_id, "submissions", {"n": 1000})
        assert ok.status_code == 201
        over = await _post_data(client, session_id, "submissions", {"n": 1001})
        _assert_error(over, 413, "storage_quota_exceeded")
        lines = file_path.read_bytes().split(b"\n")
        assert lines[-1] == b""
        assert len(lines) - 1 == COLLECTION_MAX_RECORDS

        concurrent_session = await _create_session(client)
        concurrent_path = _seed_records(
            isolated_data_dir,
            concurrent_session,
            "submissions",
            COLLECTION_MAX_RECORDS - 5,
        )
        responses = await asyncio.gather(
            *(
                _post_data(
                    client,
                    concurrent_session,
                    "submissions",
                    {"concurrent": index},
                )
                for index in range(10)
            ),
        )
        statuses = sorted(response.status_code for response in responses)
        assert statuses == [201] * 5 + [413] * 5
        for response in responses:
            if response.status_code == 413:
                _assert_error(response, 413, "storage_quota_exceeded")
        concurrent_lines = concurrent_path.read_bytes().split(b"\n")
        assert concurrent_lines[-1] == b""
        assert len(concurrent_lines) - 1 == COLLECTION_MAX_RECORDS
        for raw in concurrent_lines[:-1]:
            parsed = json.loads(raw)
            assert set(parsed) == {"id", "collection", "submitted_at", "data"}

        # Session byte quota through the API (exact 5 MiB then 413).
        byte_session = await _create_session(client)
        sample_line = serialize_stored_line(
            record_id="00000000-0000-4000-8000-000000000000",
            collection="submissions",
            submitted_at=format_iso_utc(datetime(2026, 12, 19, 8, 0, tzinfo=UTC)),
            data={"a": 1},
        )
        _seed_file(
            isolated_data_dir,
            byte_session,
            "filler",
            b"x" * (SESSION_STORAGE_MAX_BYTES - len(sample_line)),
        )
        first = await _post_data(client, byte_session, "submissions", {"a": 1})
        assert first.status_code == 201
        second = await _post_data(client, byte_session, "submissions", {"a": 1})
        _assert_error(second, 413, "storage_quota_exceeded")


async def test_get_query_validation_defaults_truncation_and_malformed(
    fastapi_app: FastAPI,
    isolated_data_dir: Path,
) -> None:
    """GET validates query params, supports filter/limit, and skips bad lines."""
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        t8 = datetime(2026, 12, 19, 8, 0, tzinfo=UTC)
        t9 = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)
        submissions = (
            _record_line("submissions", {"n": "A"}, submitted_at=t8)
            + b"not-json\n"
            + _record_line("submissions", {"n": "B"}, submitted_at=t9)
            + _record_line("submissions", {"n": "B2"}, submitted_at=t9)
            + b'{"id":"torn"'
        )
        contact = _record_line("contact", {"n": "C"}, submitted_at=t9)
        _seed_file(isolated_data_dir, session_id, "submissions", submissions)
        _seed_file(isolated_data_dir, session_id, "contact", contact)

        default_read = await client.get(f"/api/sessions/{session_id}/data")
        assert default_read.status_code == 200
        assert default_read.headers.get("cache-control") == "no-store"
        payload = default_read.json()
        assert [item["name"] for item in payload["collections"]] == [
            "contact",
            "submissions",
        ]
        assert [item["record_count"] for item in payload["collections"]] == [1, 3]
        assert [
            (record["collection"], record["line"], record["data"]["n"])
            for record in payload["records"]
        ] == [
            ("submissions", 4, "B2"),
            ("submissions", 3, "B"),
            ("contact", 1, "C"),
            ("submissions", 1, "A"),
        ]
        assert payload["total_records"] == 4
        assert payload["truncated"] is False
        for record in payload["records"]:
            assert set(record) == {
                "collection",
                "file",
                "line",
                "id",
                "submitted_at",
                "data",
            }

        filtered = await client.get(
            f"/api/sessions/{session_id}/data",
            params={"collection": "contact"},
        )
        assert filtered.status_code == 200
        filtered_payload = filtered.json()
        assert [record["collection"] for record in filtered_payload["records"]] == [
            "contact",
        ]
        assert filtered_payload["total_records"] == 1
        assert [item["name"] for item in filtered_payload["collections"]] == [
            "contact",
            "submissions",
        ]

        limited = await client.get(
            f"/api/sessions/{session_id}/data",
            params={"collection": "submissions", "limit": "2"},
        )
        assert limited.status_code == 200
        limited_payload = limited.json()
        assert [
            (record["collection"], record["line"])
            for record in limited_payload["records"]
        ] == [("submissions", 4), ("submissions", 3)]
        assert limited_payload["total_records"] == 3
        assert limited_payload["truncated"] is True

        max_limit = await client.get(
            f"/api/sessions/{session_id}/data",
            params={"limit": "500"},
        )
        assert max_limit.status_code == 200
        min_limit = await client.get(
            f"/api/sessions/{session_id}/data",
            params={"limit": "1"},
        )
        assert min_limit.status_code == 200
        assert len(min_limit.json()["records"]) == 1
        assert min_limit.json()["truncated"] is True

        for params in (
            {"limit": "0"},
            {"limit": "501"},
            {"limit": "-1"},
            {"limit": "abc"},
            {"limit": "1.5"},
            {"limit": ""},
            {"collection": "Bad"},
            {"collection": "a.b"},
            {"collection": ""},
            {"collection": "a" * 33},
        ):
            response = await client.get(
                f"/api/sessions/{session_id}/data",
                params=params,
            )
            _assert_error(response, 400, "invalid_request")

        for query in (
            "collection=contact&collection=submissions",
            "limit=1&limit=2",
        ):
            response = await client.get(
                f"/api/sessions/{session_id}/data?{query}",
            )
            _assert_error(response, 400, "invalid_request")

        unknown = await client.get(f"/api/sessions/{uuid.uuid4()}/data")
        _assert_error(unknown, 404, "session_not_found")
        malformed = await client.get("/api/sessions/not-a-uuid/data")
        _assert_error(malformed, 404, "session_not_found")


async def test_trusted_proxy_and_spoofed_headers_select_rate_limit_ip(
    fastapi_app: FastAPI,
    test_redis_pool: ConnectionPool,
    monkeypatch: MonkeyPatch,
) -> None:
    """X-Real-IP is used only from trusted peers; XFF is never parsed."""
    monkeypatch.setattr(settings, "trusted_proxy_cidrs", "")
    async with _http_client(fastapi_app, peer="10.0.0.5") as untrusted:
        session_id = await _create_session(untrusted)
        response = await _post_data(
            untrusted,
            session_id,
            "submissions",
            {"a": 1},
            headers=[
                ("X-Real-IP", "203.0.113.9"),
                ("X-Forwarded-For", "198.51.100.7"),
                ("Forwarded", "for=198.51.100.7"),
            ],
        )
        assert response.status_code == 201
        keys = await _rate_keys(test_redis_pool)
        assert keys == [
            f"ratelimit:data-ip:10.0.0.5:{FIXED_WINDOW}",
            f"ratelimit:data:{session_id}:10.0.0.5:{FIXED_WINDOW}",
        ]
        assert not any("203.0.113.9" in key for key in keys)
        assert not any("198.51.100.7" in key for key in keys)

    # Clean keys between peer scenarios.
    async with Redis(connection_pool=test_redis_pool) as redis:
        for key in await _rate_keys(test_redis_pool):
            await redis.delete(key)

    monkeypatch.setattr(settings, "trusted_proxy_cidrs", " 172.30.0.2/32 ")
    async with _http_client(fastapi_app, peer="172.30.0.2") as trusted:
        session_id = await _create_session(trusted)
        response = await _post_data(
            trusted,
            session_id,
            "submissions",
            {"a": 1},
            headers=[
                ("X-Real-IP", "203.0.113.9"),
                ("X-Forwarded-For", "198.51.100.7"),
                ("Forwarded", "for=198.51.100.7"),
            ],
        )
        assert response.status_code == 201
        keys = await _rate_keys(test_redis_pool)
        assert f"ratelimit:data:{session_id}:203.0.113.9:{FIXED_WINDOW}" in keys
        assert not any("198.51.100.7" in key for key in keys)
        assert not any("172.30.0.2" in key for key in keys)

        # Missing / malformed / duplicated X-Real-IP falls back to the peer.
        for index, header_values in enumerate(
            (
                [],
                [("X-Real-IP", "203.0.113.9:8080")],
                [("X-Real-IP", "203.0.113.9, 198.51.100.4")],
                [
                    ("X-Real-IP", "203.0.113.9"),
                    ("X-Real-IP", "198.51.100.4"),
                ],
            ),
        ):
            peer_session = await _create_session(trusted, f"fallback-{index}")
            result = await _post_data(
                trusted,
                peer_session,
                "submissions",
                {"a": 1},
                headers=header_values or None,
            )
            assert result.status_code == 201
            assert (
                f"ratelimit:data:{peer_session}:172.30.0.2:{FIXED_WINDOW}"
                in await _rate_keys(test_redis_pool)
            )

    # A non-allowlisted backend/loopback peer ignores X-Real-IP.
    async with _http_client(fastapi_app, peer="172.30.0.3") as other_peer:
        session_id = await _create_session(other_peer)
        response = await _post_data(
            other_peer,
            session_id,
            "submissions",
            {"a": 1},
            headers={"X-Real-IP": "203.0.113.9"},
        )
        assert response.status_code == 201
        assert (
            f"ratelimit:data:{session_id}:172.30.0.3:{FIXED_WINDOW}"
            in await _rate_keys(test_redis_pool)
        )


async def test_redis_unavailable_fails_closed_503(
    fastapi_app: FastAPI,
    isolated_data_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A failing Redis limiter store fails closed with 503 service_unavailable."""
    bad_pool = ConnectionPool.from_url(
        "redis://127.0.0.1:1/0",
        socket_connect_timeout=0.2,
        socket_timeout=0.2,
    )
    fastapi_app.dependency_overrides[get_redis_pool] = lambda: bad_pool
    try:
        caplog.set_level(logging.DEBUG)
        async with _http_client(fastapi_app) as client:
            session_id = await _create_session(client)
            response = await _post_data(
                client,
                session_id,
                "submissions",
                {"secret_marker": "NO_LOG_THIS_VALUE"},
            )
            error = _assert_error(response, 503, "service_unavailable")
            assert "NO_LOG_THIS_VALUE" not in json.dumps(error)
            file_path = (
                isolated_data_dir / "session-storage" / session_id / "submissions.jsonl"
            )
            assert not file_path.exists()
            assert "NO_LOG_THIS_VALUE" not in caplog.text
    finally:
        await bad_pool.disconnect()


async def test_no_pii_values_in_logs_or_errors_and_safe_internal_errors(
    fastapi_app: FastAPI,
    isolated_data_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Submitted values/PII never appear in logs/error messages; 500 stays safe."""
    marker = "SECRET_PII_MARKER_42"
    email = "ada@example.com"
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        caplog.set_level(logging.DEBUG)
        response = await _post_data(
            client,
            session_id,
            "submissions",
            {"name": marker, "email": email, "phone": "+15550100"},
        )
        assert response.status_code == 201
        assert marker not in response.text
        assert email not in response.text
        assert marker not in caplog.text
        assert email not in caplog.text
        assert "127.0.0.1" not in caplog.text

        # Invalid JSON with a secret marker yields a generic 400, no value log.
        invalid = await _post_data(
            client,
            session_id,
            "submissions",
            raw=f'{{"name":"{marker}",'.encode(),
            headers={"Content-Type": "application/json"},
        )
        error = _assert_error(invalid, 400, "invalid_request")
        assert marker not in json.dumps(error)
        assert marker not in caplog.text

        # Data submission never creates messages/turns/activity or WS frames.
        messages = await client.get(f"/api/sessions/{session_id}/messages")
        turns = await client.get(f"/api/sessions/{session_id}/turns")
        assert messages.status_code == 200
        assert messages.json() == {"messages": []}
        assert turns.status_code == 200
        assert turns.json() == {"turns": []}
        assert marker not in messages.text
        assert marker not in turns.text

        # Corrupt storage permissions -> generic 500 with no path/data leaks.
        session_dir = isolated_data_dir / "session-storage" / session_id
        session_dir.chmod(0o755)
        failed = await _post_data(
            client,
            session_id,
            "submissions",
            {"name": marker},
        )
        _assert_error(failed, 500, "internal_error")
        assert marker not in failed.text
        assert str(isolated_data_dir) not in failed.text
        assert "unsafe_storage" not in failed.text
        assert marker not in caplog.text
        assert str(isolated_data_dir) not in caplog.text
        session_dir.chmod(0o700)


async def test_get_storage_safety_error_is_safe_500(
    fastapi_app: FastAPI,
    isolated_data_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """GET path-safety failures return generic 500 without paths or data."""
    caplog.set_level(logging.DEBUG)
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        session_dir = isolated_data_dir / "session-storage" / session_id
        session_dir.mkdir(parents=True)
        (isolated_data_dir / "session-storage").chmod(0o700)
        session_dir.chmod(0o755)
        response = await client.get(f"/api/sessions/{session_id}/data")
        _assert_error(response, 500, "internal_error")
        assert str(isolated_data_dir) not in response.text
        assert str(isolated_data_dir) not in caplog.text
        assert "unsafe_session_dir" in caplog.text


async def test_get_many_tiny_collections_response_and_latency(
    fastapi_app: FastAPI,
    isolated_data_dir: Path,
) -> None:
    """Many tiny collections GET lists all sorted collections within a bound."""
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        count = 150
        for index in range(count):
            collection = f"c{index:03d}"
            _seed_file(
                isolated_data_dir,
                session_id,
                collection,
                _record_line(collection, {"index": index}),
            )
        started = time.monotonic()
        response = await client.get(
            f"/api/sessions/{session_id}/data",
            params={"limit": "500"},
        )
        elapsed = time.monotonic() - started
        assert response.status_code == 200
        assert elapsed < 5.0
        payload = response.json()
        assert len(payload["collections"]) == count
        assert [item["name"] for item in payload["collections"]] == sorted(
            item["name"] for item in payload["collections"]
        )
        assert payload["total_records"] == count
        assert len(payload["records"]) == count
        assert payload["truncated"] is False


async def test_storage_missing_for_existing_session_returns_200_empty(
    fastapi_app: FastAPI,
    dbsession: AsyncSession,
) -> None:
    """GET during deletion statuses returns 200 empty when storage is missing."""
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        session = await dbsession.get(Session, uuid.UUID(session_id))
        assert session is not None
        for status in DELETION_STATUSES:
            session.status = status
            await dbsession.flush()
            response = await client.get(f"/api/sessions/{session_id}/data")
            assert response.status_code == 200
            assert response.headers.get("cache-control") == "no-store"
            assert response.json() == {
                "collections": [],
                "records": [],
                "total_records": 0,
                "truncated": False,
            }
            post = await _post_data(client, session_id, "submissions", {"a": 1})
            _assert_error(post, 404, "session_not_found")


async def _set_session_status_committed(
    session_id: str,
    status: SessionStatus,
) -> None:
    """Update session status in a committed transaction (real DB tests)."""
    engine = create_async_engine(str(settings.db_url))
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(Session)
                .where(Session.id == uuid.UUID(session_id))
                .values(status=status),
            )
    finally:
        await engine.dispose()


async def _wait_status(client: AsyncClient, session_id: str, status: str) -> None:
    """Poll GET /sessions/{id} until the expected status appears."""
    deadline = time.monotonic() + 5.0
    last: Any = None
    while time.monotonic() < deadline:
        response = await client.get(f"/api/sessions/{session_id}")
        last = response
        if response.status_code == 200 and response.json()["status"] == status:
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"status {status} not reached; last={last!r}")


async def test_deletion_cleans_storage_during_deletion_and_final_delete_404(
    isolated_data_dir: Path,
) -> None:
    """Staged cleanup removes storage; GET stays 200 until final DELETE 404."""
    await prepare_test_database_async()
    app = get_app()
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=10.0,
        ) as client,
    ):
        session_id = await _create_session(client)
        created = await _post_data(client, session_id, "submissions", {"a": 1})
        assert created.status_code == 201
        storage_dir = isolated_data_dir / "session-storage" / session_id
        assert storage_dir.is_dir()

        delete = await client.post(f"/api/sessions/{session_id}/delete")
        assert delete.status_code == 202
        assert delete.json()["status"] == "deleting"
        await _wait_status(client, session_id, "delete_ready")
        assert not storage_dir.exists()

        during = await client.get(f"/api/sessions/{session_id}/data")
        assert during.status_code == 200
        assert during.headers.get("cache-control") == "no-store"
        assert during.json() == {
            "collections": [],
            "records": [],
            "total_records": 0,
            "truncated": False,
        }
        post_during = await _post_data(client, session_id, "submissions", {"a": 2})
        _assert_error(post_during, 404, "session_not_found")
        assert not storage_dir.exists()

        final_delete = await client.delete(f"/api/sessions/{session_id}")
        assert final_delete.status_code == 204
        after = await client.get(f"/api/sessions/{session_id}/data")
        _assert_error(after, 404, "session_not_found")
        post_after = await _post_data(client, session_id, "submissions", {"a": 3})
        _assert_error(post_after, 404, "session_not_found")


async def test_get_during_deletion_returns_remaining_storage_and_rejects_post(
    fastapi_app: FastAPI,
    dbsession: AsyncSession,
    isolated_data_dir: Path,
) -> None:
    """GET during deletion statuses returns remaining records; POST stays 404."""
    async with _http_client(fastapi_app) as client:
        session_id = await _create_session(client)
        created = await _post_data(
            client,
            session_id,
            "submissions",
            {"name": "still-here"},
        )
        assert created.status_code == 201
        storage_dir = isolated_data_dir / "session-storage" / session_id
        session = await dbsession.get(Session, uuid.UUID(session_id))
        assert session is not None
        for status in DELETION_STATUSES:
            session.status = status
            await dbsession.flush()
            response = await client.get(f"/api/sessions/{session_id}/data")
            assert response.status_code == 200
            assert response.headers.get("cache-control") == "no-store"
            payload = response.json()
            assert payload["total_records"] == 1
            assert payload["records"][0]["data"] == {"name": "still-here"}
            rejected = await _post_data(
                client,
                session_id,
                "submissions",
                {"name": "rejected"},
            )
            _assert_error(rejected, 404, "session_not_found")
        file_path = storage_dir / "submissions.jsonl"
        assert len(file_path.read_bytes().split(b"\n")) - 1 == 1


async def test_delete_failed_residual_storage_and_final_delete_removes_rest(
    isolated_data_dir: Path,
) -> None:
    """delete_failed shows remaining storage; retry/final delete removes rest."""
    await prepare_test_database_async()
    app = get_app()
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=10.0,
        ) as client,
    ):
        session_id = await _create_session(client)
        created = await _post_data(
            client,
            session_id,
            "submissions",
            {"name": "remaining"},
        )
        assert created.status_code == 201
        storage_dir = isolated_data_dir / "session-storage" / session_id
        assert storage_dir.is_dir()

        await _set_session_status_committed(session_id, SessionStatus.DELETE_FAILED)
        remaining = await client.get(f"/api/sessions/{session_id}/data")
        assert remaining.status_code == 200
        assert remaining.headers.get("cache-control") == "no-store"
        assert remaining.json()["total_records"] == 1
        assert remaining.json()["records"][0]["data"] == {"name": "remaining"}
        rejected_post = await _post_data(
            client,
            session_id,
            "submissions",
            {"a": 2},
        )
        _assert_error(rejected_post, 404, "session_not_found")
        cannot_finalize = await client.delete(f"/api/sessions/{session_id}")
        assert cannot_finalize.status_code == 409
        assert cannot_finalize.json()["error"]["code"] == "cleanup_required"

        # Simulate cleanup completing but leaving residual files, then final
        # DELETE's residual best-effort cleanup removes the storage folder.
        await _set_session_status_committed(session_id, SessionStatus.DELETE_READY)
        final_delete = await client.delete(f"/api/sessions/{session_id}")
        assert final_delete.status_code == 204
        assert not storage_dir.exists()
        after = await client.get(f"/api/sessions/{session_id}/data")
        _assert_error(after, 404, "session_not_found")


def test_submitted_values_not_in_ws_snapshots_messages_turns_or_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Data submission does not leak values into WS frames, messages, turns, logs."""
    prepare_test_database()
    app, _fake = make_ws_app()
    marker = "WS_SECRET_VALUE_99"
    with authenticated_test_client(app) as client:
        caplog.set_level(logging.DEBUG)
        created = client.post("/api/sessions", json={"title": "WS privacy"})
        assert created.status_code == 201
        session_id = created.json()["id"]
        response = client.post(
            f"/api/public/sessions/{session_id}/data/submissions",
            headers={"Content-Type": "application/json"},
            content=json.dumps(
                {"name": marker, "email": "pii@example.com"},
            ).encode(),
        )
        assert response.status_code == 201
        assert marker not in response.text

        with client.websocket_connect(
            f"/api/sessions/{session_id}/ws",
        ) as websocket:
            ready = websocket.receive_json()
            assert ready["type"] == "ready"
            assert marker not in json.dumps(ready)
            websocket.send_json({"type": "user_message", "text": "plan-happy"})
            frames: list[dict[str, Any]] = []
            for _ in range(50):
                frame = websocket.receive_json()
                frames.append(frame)
                if frame.get("type") == "status" and frame.get("status") in {
                    "awaiting_plan",
                    "idle",
                    "failed",
                }:
                    break
            assert any(
                frame.get("type") == "status" and frame.get("status") == "awaiting_plan"
                for frame in frames
            )
            joined = json.dumps(frames)
            assert marker not in joined
            assert "pii@example.com" not in joined

        messages = client.get(f"/api/sessions/{session_id}/messages")
        turns = client.get(f"/api/sessions/{session_id}/turns")
        assert messages.status_code == 200
        assert turns.status_code == 200
        assert marker not in messages.text
        assert "pii@example.com" not in messages.text
        assert marker not in turns.text
        assert marker not in caplog.text
        assert "pii@example.com" not in caplog.text
