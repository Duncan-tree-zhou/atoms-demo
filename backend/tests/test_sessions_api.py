"""REST contract tests for session endpoints and the error envelope."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.dependencies import get_db_session
from atoms_backend.db.models.session_model import (
    Message,
    MessageRole,
    Session,
    SessionStatus,
    TitleSource,
)
from atoms_backend.services.serialization import render_session_transcript_markdown
from atoms_backend.settings import settings
from tests.auth_helpers import (
    authenticated_async_client,
    authenticated_test_client,
    current_test_account,
)
from tests.ws_helpers import (
    create_ws_session,
    get_session,
    get_session_row,
    make_ws_app,
    prepare_test_database,
    recv_status,
)


def _parse_iso_utc(value: str) -> datetime:
    """Parse a contract ISO 8601 UTC timestamp."""
    assert value.endswith("Z")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo == UTC
    return parsed


_DEEP_NESTING = 20000
_DEEP_NESTED_ARRAY = "[" * _DEEP_NESTING + "]" * _DEEP_NESTING
_DEEP_NESTED_EXTRA_FIELD = f'{{"title":"Valid","ignored":{_DEEP_NESTED_ARRAY}}}'


class _StubDbSession:
    """Minimal DB session double for unexpected-error response tests."""

    def __init__(
        self,
        *,
        session: Session | None = None,
        fail_get: bool = False,
        fail_execute: bool = False,
        fail_commit: bool = False,
    ) -> None:
        """Configure the returned session row and which operations fail."""
        self._session = session
        self._fail_get = fail_get
        self._fail_execute = fail_execute
        self._fail_commit = fail_commit
        self.rollback_calls = 0

    async def get(self, *_args: object, **_kwargs: object) -> Session | None:
        """Return the configured row or simulate a DB read failure."""
        if self._fail_get:
            raise RuntimeError("db unavailable")
        return self._session

    async def execute(self, *_args: object, **_kwargs: object) -> object:
        """Simulate a DB query failure for transcript message loading."""
        if self._fail_execute:
            raise RuntimeError("db unavailable")
        raise AssertionError("unexpected execute call")

    async def rollback(self) -> None:
        """Record rollback calls for 500-path assertions."""
        self.rollback_calls += 1

    async def commit(self) -> None:
        """Simulate a DB commit failure when configured."""
        if self._fail_commit:
            raise RuntimeError("db unavailable")


async def test_create_session_defaults_and_workspace(
    client: AsyncClient,
    isolated_data_dir: Path,
) -> None:
    """POST /api/sessions with no body creates a default session and workspace."""
    response = await client.post("/api/sessions")

    assert response.status_code == 201
    assert response.headers["content-type"].startswith("application/json")
    data = response.json()
    session_id = uuid.UUID(data["id"])
    assert str(session_id) == data["id"]
    assert data["title"] == "New session"
    assert data["status"] == "idle"
    assert data["published_url"] is None
    assert data["published_at"] is None
    assert data["last_error"] is None
    created = _parse_iso_utc(data["created_at"])
    updated = _parse_iso_utc(data["updated_at"])
    assert created == updated

    workspace = isolated_data_dir / "workspaces" / str(session_id)
    assert (workspace / "requirements.md").is_file()
    assert (workspace / "logs").is_dir()
    assert (workspace / "app" / "package.json").is_file()
    assert (workspace / "app" / ".gitignore").is_file()
    publish = json.loads((workspace / "publish.json").read_text(encoding="utf-8"))
    assert publish == {
        "session_id": str(session_id),
        "published_url": None,
        "published_at": None,
        "version": None,
    }
    assert not (workspace / ".dsh-home").exists()


async def test_create_session_accepts_empty_object_and_titles(
    client: AsyncClient,
) -> None:
    """Empty body, {}, trimmed titles, whitespace titles, and 200-char titles work."""
    empty_body = await client.post("/api/sessions", content=b"")
    assert empty_body.status_code == 201
    assert empty_body.json()["title"] == "New session"

    empty_object = await client.post("/api/sessions", json={})
    assert empty_object.status_code == 201
    assert empty_object.json()["title"] == "New session"

    whitespace = await client.post("/api/sessions", json={"title": "   \t  "})
    assert whitespace.status_code == 201
    assert whitespace.json()["title"] == "New session"

    trimmed = await client.post("/api/sessions", json={"title": "  My Site  "})
    assert trimmed.status_code == 201
    assert trimmed.json()["title"] == "My Site"

    long_title = "a" * 200
    max_title = await client.post("/api/sessions", json={"title": f"  {long_title}  "})
    assert max_title.status_code == 201
    assert max_title.json()["title"] == long_title


@pytest.mark.parametrize(
    "content",
    [
        b"{",
        b"not json",
        b"[]",
        b'"text"',
        b"123",
        b'{"title": 123}',
        b'{"title": null}',
        b'{"title": ["x"]}',
    ],
)
async def test_create_session_rejects_invalid_bodies(
    client: AsyncClient,
    content: bytes,
) -> None:
    """Malformed JSON, non-object bodies, and invalid titles return 400 envelope."""
    response = await client.post(
        "/api/sessions",
        content=content,
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 400
    data = response.json()
    assert set(data) == {"error"}
    assert data["error"]["code"] == "invalid_request"
    assert isinstance(data["error"]["message"], str)
    assert data["error"]["message"]


async def test_create_session_rejects_title_longer_than_200(
    client: AsyncClient,
) -> None:
    """A title longer than 200 characters after trimming is invalid."""
    response = await client.post("/api/sessions", json={"title": "x" * 201})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


async def test_list_sessions_orders_by_updated_at_desc(
    client: AsyncClient,
    dbsession: AsyncSession,
) -> None:
    """GET /api/sessions returns sessions ordered newest updated_at first."""
    first = (await client.post("/api/sessions", json={"title": "First"})).json()
    second = (await client.post("/api/sessions", json={"title": "Second"})).json()

    response = await client.get("/api/sessions")
    assert response.status_code == 200
    body = response.json()
    assert body["limit"] == 10
    sessions = body["sessions"]
    assert [item["id"] for item in sessions] == [second["id"], first["id"]]

    base = datetime.now(UTC)
    first_row = await dbsession.get(Session, uuid.UUID(first["id"]))
    second_row = await dbsession.get(Session, uuid.UUID(second["id"]))
    assert first_row is not None
    assert second_row is not None
    second_row.updated_at = base + timedelta(minutes=1)
    first_row.updated_at = base + timedelta(minutes=2)
    await dbsession.flush()

    reordered = (await client.get("/api/sessions")).json()["sessions"]
    assert [item["id"] for item in reordered] == [first["id"], second["id"]]


async def test_get_session_and_unknown_ids(client: AsyncClient) -> None:
    """GET /api/sessions/{id} returns the session or 404 session_not_found."""
    created = (await client.post("/api/sessions", json={"title": "Detail"})).json()
    response = await client.get(f"/api/sessions/{created['id']}")
    assert response.status_code == 200
    assert response.json() == created

    missing = await client.get(f"/api/sessions/{uuid.uuid4()}")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "session_not_found"

    malformed = await client.get("/api/sessions/not-a-uuid")
    assert malformed.status_code == 404
    assert malformed.json()["error"]["code"] == "session_not_found"

    traversal = await client.get("/api/sessions/..%2F..%2Fetc%2Fpasswd")
    assert traversal.status_code == 404
    assert traversal.json()["error"]["code"] in {"not_found", "session_not_found"}


async def test_get_messages_oldest_first_and_not_found(
    client: AsyncClient,
    dbsession: AsyncSession,
) -> None:
    """GET /api/sessions/{id}/messages returns persisted messages oldest first."""
    created = (await client.post("/api/sessions")).json()
    session_id = uuid.UUID(created["id"])
    base = datetime.now(UTC)
    dbsession.add_all(
        [
            Message(
                id=uuid.uuid4(),
                session_id=session_id,
                role=MessageRole.USER,
                content="first",
                created_at=base,
            ),
            Message(
                id=uuid.uuid4(),
                session_id=session_id,
                role=MessageRole.ASSISTANT,
                content="second",
                created_at=base + timedelta(seconds=1),
            ),
        ],
    )
    await dbsession.flush()

    response = await client.get(f"/api/sessions/{created['id']}/messages")
    assert response.status_code == 200
    messages = response.json()["messages"]
    assert [item["role"] for item in messages] == ["user", "assistant"]
    assert [item["content"] for item in messages] == ["first", "second"]
    assert messages[0]["id"] != messages[1]["id"]
    assert _parse_iso_utc(messages[0]["created_at"]) <= _parse_iso_utc(
        messages[1]["created_at"],
    )

    missing = await client.get(f"/api/sessions/{uuid.uuid4()}/messages")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "session_not_found"

    malformed = await client.get("/api/sessions/nope/messages")
    assert malformed.status_code == 404
    assert malformed.json()["error"]["code"] == "session_not_found"


async def test_unknown_route_and_method_not_allowed_envelopes(
    client: AsyncClient,
) -> None:
    """Unknown /api routes use 404 not_found; unsupported methods use 405."""
    missing = await client.get("/api/does-not-exist")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"

    method = await client.delete("/api/sessions")
    assert method.status_code == 405
    assert method.json()["error"]["code"] == "method_not_allowed"

    method_detail = await client.put(f"/api/sessions/{uuid.uuid4()}")
    assert method_detail.status_code == 405
    assert method_detail.json()["error"]["code"] == "method_not_allowed"


async def test_validation_error_uses_error_envelope(
    fastapi_app: FastAPI,
) -> None:
    """FastAPI/Pydantic validation errors are 400 with the envelope, not 422."""
    from pydantic import BaseModel

    class _Payload(BaseModel):
        required_name: str

    @fastapi_app.post("/api/_test_validation")
    async def _validate(payload: _Payload) -> dict[str, str]:
        return {"name": payload.required_name}

    transport = ASGITransport(fastapi_app)
    async with authenticated_async_client(
        transport=transport,
        base_url="http://test",
    ) as ac:
        response = await ac.post("/api/_test_validation", json={})
    assert response.status_code == 400
    data = response.json()
    assert set(data) == {"error"}
    assert data["error"]["code"] == "invalid_request"


async def test_payload_too_large_envelope(
    client: AsyncClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """Bodies over the configured limit return 413 payload_too_large."""
    monkeypatch.setattr(settings, "max_request_body_bytes", 64)
    response = await client.post(
        "/api/sessions",
        content=json.dumps({"title": "x" * 200}).encode(),
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"


async def test_internal_error_envelope_hides_details(
    fastapi_app: FastAPI,
) -> None:
    """Unexpected exceptions return 500 internal_error without details."""
    detail = "do-not-leak-internal-detail"

    @fastapi_app.get("/api/_test_boom")
    async def _boom() -> None:
        raise RuntimeError(detail)

    transport = ASGITransport(fastapi_app, raise_app_exceptions=False)
    async with authenticated_async_client(
        transport=transport, base_url="http://test"
    ) as ac:
        response = await ac.get("/api/_test_boom")
    assert response.status_code == 500
    body = response.json()
    assert body["error"]["code"] == "internal_error"
    assert detail not in response.text
    assert "RuntimeError" not in response.text


async def test_existing_health_and_removed_scaffold_routes(
    client: AsyncClient,
) -> None:
    """Health keeps responding while removed scaffold routes return 404."""
    health = await client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    for method, path in (
        ("PUT", "/api/dummy/"),
        ("GET", "/api/dummy/"),
        ("POST", "/api/echo/"),
        ("GET", "/api/redis/?key=x"),
        ("PUT", "/api/redis/"),
    ):
        response = await client.request(method, path)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"


async def test_session_status_enum_values_round_trip(
    client: AsyncClient,
    dbsession: AsyncSession,
) -> None:
    """Published/failed session states serialize with contract field names."""
    created = (await client.post("/api/sessions")).json()
    row = await dbsession.get(Session, uuid.UUID(created["id"]))
    assert row is not None
    published_at = datetime.now(UTC)
    row.status = SessionStatus.FAILED
    row.published_url = f"https://atoms.treezh.com/p/{created['id']}/"
    row.published_at = published_at
    row.last_error = "boom"
    await dbsession.flush()
    await dbsession.refresh(row)

    response = await client.get(f"/api/sessions/{created['id']}")
    data = response.json()
    assert data["status"] == "failed"
    assert data["last_error"] == "boom"
    assert data["published_url"] == f"https://atoms.treezh.com/p/{created['id']}/"
    assert _parse_iso_utc(data["published_at"]) == published_at


async def test_patch_session_rename_success(
    client: AsyncClient,
    dbsession: AsyncSession,
) -> None:
    """PATCH trims the title, stores caller provenance, and bumps updated_at."""
    created = (await client.post("/api/sessions", json={"title": "Old title"})).json()
    session_id = uuid.UUID(created["id"])
    original_updated = _parse_iso_utc(created["updated_at"])

    response = await client.patch(
        f"/api/sessions/{created['id']}",
        content=json.dumps({"title": "  Test Bakery Site  ", "ignored": True}).encode(),
        headers={"content-type": "application/json; charset=utf-8"},
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/json")
    data = response.json()
    assert set(data) == set(created)
    assert data["id"] == created["id"]
    assert data["title"] == "Test Bakery Site"
    assert data["status"] == created["status"]
    assert data["published_url"] is None
    assert data["published_at"] is None
    assert data["last_error"] is None
    assert data["created_at"] == created["created_at"]
    renamed_updated = _parse_iso_utc(data["updated_at"])
    assert renamed_updated > original_updated

    row = await dbsession.get(Session, session_id)
    assert row is not None
    assert row.title == "Test Bakery Site"
    assert row.title_source == TitleSource.CALLER
    assert row.updated_at == renamed_updated

    fetched = await client.get(f"/api/sessions/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == data


async def test_patch_session_rename_accepts_200_char_trimmed_title(
    client: AsyncClient,
) -> None:
    """A title trimmed to exactly MAX_TITLE_LENGTH characters is accepted."""
    created = (await client.post("/api/sessions")).json()
    max_title = "a" * 200
    response = await client.patch(
        f"/api/sessions/{created['id']}",
        json={"title": f"  {max_title}  "},
    )
    assert response.status_code == 200
    assert response.json()["title"] == max_title


async def test_patch_session_rename_accepts_valid_unicode_pair(
    client: AsyncClient,
) -> None:
    """Valid Unicode and paired UTF-16 escapes remain accepted titles."""
    created = (await client.post("/api/sessions")).json()
    response = await client.patch(
        f"/api/sessions/{created['id']}",
        content=b'{"title": "Caf\\u00e9 \\ud83d\\ude00"}',
        headers={"content-type": "application/json"},
    )
    assert response.status_code == 200
    assert response.json()["title"] == "Café 😀"


@pytest.mark.parametrize(
    ("content_type", "content"),
    [
        (None, b'{"title": "Valid"}'),
        ("text/plain", b'{"title": "Valid"}'),
        ("application/x-www-form-urlencoded", b"title=Valid"),
        ("application/json", b""),
        ("application/json", b"{"),
        ("application/json", b"not json"),
        ("application/json", b'{"title": NaN}'),
        ("application/json", b'{"title": Infinity}'),
        ("application/json", b'{"title": -Infinity}'),
        ("application/json", b"[]"),
        ("application/json", b'"text"'),
        ("application/json", b"123"),
        ("application/json", b"null"),
        ("application/json", b"true"),
        ("application/json", b"{}"),
        ("application/json", b'{"title": null}'),
        ("application/json", b'{"title": 123}'),
        ("application/json", b'{"title": ["x"]}'),
        ("application/json", b'{"title": true}'),
        ("application/json", b'{"title": ""}'),
        ("application/json", b'{"title": "   \\t\\n  "}'),
        ("application/json", b'{"title": "\\ud800"}'),
        ("application/json", b'{"title": "\\udfff"}'),
        ("application/json", b'{"title": "a\\u0000b"}'),
        ("application/json", b'{"title": "a\x00b"}'),
        ("application/json", json.dumps({"title": "x" * 201}).encode()),
        ("application/json", b'{"title": "\xff"}'),
        ("application/json", _DEEP_NESTED_ARRAY.encode()),
        ("application/json", _DEEP_NESTED_EXTRA_FIELD.encode()),
    ],
)
async def test_patch_session_rename_rejects_invalid_requests(
    client: AsyncClient,
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
    content_type: str | None,
    content: bytes,
) -> None:
    """Invalid Content-Type, JSON, and title bodies return 400 and change nothing."""
    created = (await client.post("/api/sessions", json={"title": "Keep"})).json()
    broadcast_calls: list[tuple[str, dict[str, object]]] = []

    async def _record_broadcast(
        session_id: str,
        frame: dict[str, object],
    ) -> None:
        broadcast_calls.append((session_id, frame))

    monkeypatch.setattr(
        fastapi_app.state.session_hub,
        "broadcast",
        _record_broadcast,
    )
    headers = {} if content_type is None else {"content-type": content_type}
    response = await client.patch(
        f"/api/sessions/{created['id']}",
        content=content,
        headers=headers,
    )
    assert response.status_code == 400
    data = response.json()
    assert set(data) == {"error"}
    assert data["error"]["code"] == "invalid_request"
    assert isinstance(data["error"]["message"], str)
    assert data["error"]["message"]
    assert "internal_error" not in response.text
    fetched = await client.get(f"/api/sessions/{created['id']}")
    assert fetched.json() == created
    assert broadcast_calls == []


async def test_patch_session_rename_not_found_and_error_precedence(
    client: AsyncClient,
) -> None:
    """Invalid/unknown ids return 404 even when the body is also invalid."""
    for session_id in ("not-a-uuid", str(uuid.uuid4())):
        response = await client.patch(
            f"/api/sessions/{session_id}",
            content=b"not-json",
            headers={"content-type": "text/plain"},
        )
        assert response.status_code == 404
        data = response.json()
        assert set(data) == {"error"}
        assert data["error"]["code"] == "session_not_found"

        transcript = await client.get(f"/api/sessions/{session_id}/transcript.md")
        assert transcript.status_code == 404
        assert transcript.json()["error"]["code"] == "session_not_found"


@pytest.mark.parametrize(
    "status",
    [
        SessionStatus.DELETING,
        SessionStatus.DELETE_READY,
        SessionStatus.DELETE_FAILED,
    ],
)
async def test_patch_session_rename_rejects_deletion_statuses(
    client: AsyncClient,
    dbsession: AsyncSession,
    status: SessionStatus,
) -> None:
    """Rename returns 409 session_deleting before body validation."""
    created = (await client.post("/api/sessions", json={"title": "Keep"})).json()
    row = await dbsession.get(Session, uuid.UUID(created["id"]))
    assert row is not None
    row.status = status
    await dbsession.flush()

    invalid_body = await client.patch(
        f"/api/sessions/{created['id']}",
        content=b"not-json",
        headers={"content-type": "text/plain"},
    )
    assert invalid_body.status_code == 409
    data = invalid_body.json()
    assert set(data) == {"error"}
    assert data["error"]["code"] == "session_deleting"

    fetched = await client.get(f"/api/sessions/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["title"] == "Keep"
    assert fetched.json()["status"] == status.value


async def test_patch_and_transcript_reject_unauthenticated_requests(
    fastapi_app: FastAPI,
) -> None:
    """Both endpoints return 401 not_authenticated without a valid cookie."""
    transport = ASGITransport(fastapi_app, raise_app_exceptions=False)
    session_id = uuid.uuid4()
    async with AsyncClient(transport=transport, base_url="http://test") as anon:
        patch_response = await anon.patch(
            f"/api/sessions/{session_id}",
            json={"title": "No auth"},
        )
        assert patch_response.status_code == 401
        patch_body = patch_response.json()
        assert set(patch_body) == {"error"}
        assert patch_body["error"]["code"] == "not_authenticated"

        transcript_response = await anon.get(
            f"/api/sessions/{session_id}/transcript.md",
        )
        assert transcript_response.status_code == 401
        transcript_body = transcript_response.json()
        assert set(transcript_body) == {"error"}
        assert transcript_body["error"]["code"] == "not_authenticated"


async def test_patch_rename_maps_unexpected_db_errors_to_500(
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """Unexpected DB errors during load or commit map to 500 internal_error."""
    transport = ASGITransport(fastapi_app, raise_app_exceptions=False)
    load_stub = _StubDbSession(fail_get=True)
    fastapi_app.dependency_overrides[get_db_session] = lambda: load_stub
    async with authenticated_async_client(
        transport=transport,
        base_url="http://test",
    ) as ac:
        load_failure = await ac.patch(
            f"/api/sessions/{uuid.uuid4()}",
            json={"title": "New"},
        )
        assert load_failure.status_code == 500
        assert load_failure.json()["error"]["code"] == "internal_error"
        assert "db unavailable" not in load_failure.text
    assert load_stub.rollback_calls == 1

    now = datetime.now(UTC)
    session_row = Session(
        id=uuid.uuid4(),
        owner_id=current_test_account().id,
        title="Original",
        title_source=TitleSource.CALLER,
        status=SessionStatus.IDLE,
        published_url=None,
        published_at=None,
        last_error=None,
        created_at=now,
        updated_at=now,
    )
    broadcast_calls: list[tuple[str, dict[str, object]]] = []

    async def _record_broadcast(
        session_id: str,
        frame: dict[str, object],
    ) -> None:
        broadcast_calls.append((session_id, frame))

    monkeypatch.setattr(
        fastapi_app.state.session_hub,
        "broadcast",
        _record_broadcast,
    )
    commit_stub = _StubDbSession(session=session_row, fail_commit=True)
    fastapi_app.dependency_overrides[get_db_session] = lambda: commit_stub
    async with authenticated_async_client(
        transport=transport,
        base_url="http://test",
    ) as ac:
        commit_failure = await ac.patch(
            f"/api/sessions/{session_row.id}",
            json={"title": "New"},
        )
        assert commit_failure.status_code == 500
        assert commit_failure.json()["error"]["code"] == "internal_error"
        assert "db unavailable" not in commit_failure.text
    assert broadcast_calls == []
    assert commit_stub.rollback_calls == 1


async def test_transcript_maps_unexpected_db_errors_to_500(
    fastapi_app: FastAPI,
) -> None:
    """Unexpected session/message DB failures map to 500 internal_error."""
    transport = ASGITransport(fastapi_app, raise_app_exceptions=False)
    session_id = uuid.uuid4()
    load_stub = _StubDbSession(fail_get=True)
    fastapi_app.dependency_overrides[get_db_session] = lambda: load_stub
    async with authenticated_async_client(
        transport=transport,
        base_url="http://test",
    ) as ac:
        load_failure = await ac.get(f"/api/sessions/{session_id}/transcript.md")
        assert load_failure.status_code == 500
        assert load_failure.json()["error"]["code"] == "internal_error"
        assert "db unavailable" not in load_failure.text
    assert load_stub.rollback_calls == 1

    now = datetime.now(UTC)
    session_row = Session(
        id=session_id,
        owner_id=current_test_account().id,
        title="Original",
        title_source=TitleSource.CALLER,
        status=SessionStatus.IDLE,
        published_url=None,
        published_at=None,
        last_error=None,
        created_at=now,
        updated_at=now,
    )
    query_stub = _StubDbSession(session=session_row, fail_execute=True)
    fastapi_app.dependency_overrides[get_db_session] = lambda: query_stub
    async with authenticated_async_client(
        transport=transport,
        base_url="http://test",
    ) as ac:
        query_failure = await ac.get(f"/api/sessions/{session_id}/transcript.md")
        assert query_failure.status_code == 500
        assert query_failure.json()["error"]["code"] == "internal_error"
        assert "db unavailable" not in query_failure.text
    assert query_stub.rollback_calls == 1


async def test_transcript_markdown_format_and_assistant_sanitization(
    client: AsyncClient,
    dbsession: AsyncSession,
    isolated_data_dir: Path,
) -> None:
    """Transcript renders deterministic Markdown matching sanitized messages."""
    created = (
        await client.post("/api/sessions", json={"title": "  Petal & Pine  "})
    ).json()
    session_id = uuid.UUID(created["id"])
    workspace_path = isolated_data_dir / "workspaces" / str(session_id)
    raw_assistant = (
        f"Built the page in {workspace_path}/app/src/App.jsx and "
        f"/opt/atoms-demo/data/workspaces/{session_id}/app/package.json."
    )
    base = datetime.now(UTC)
    dbsession.add_all(
        [
            Message(
                id=uuid.uuid4(),
                session_id=session_id,
                role=MessageRole.ASSISTANT,
                content=raw_assistant,
                created_at=base + timedelta(seconds=1),
            ),
            Message(
                id=uuid.uuid4(),
                session_id=session_id,
                role=MessageRole.USER,
                content="Build a bakery site.",
                created_at=base,
            ),
            Message(
                id=uuid.uuid4(),
                session_id=session_id,
                role=MessageRole.ASSISTANT,
                content="Second answer.",
                created_at=base + timedelta(seconds=3),
            ),
            Message(
                id=uuid.uuid4(),
                session_id=session_id,
                role=MessageRole.USER,
                content="Add a menu section.",
                created_at=base + timedelta(seconds=2),
            ),
        ],
    )
    await dbsession.flush()

    messages_response = await client.get(
        f"/api/sessions/{created['id']}/messages",
    )
    assert messages_response.status_code == 200
    messages = messages_response.json()["messages"]
    assert [message["role"] for message in messages] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert messages[0]["content"] == "Build a bakery site."
    assert messages[1]["content"] != raw_assistant
    assert str(workspace_path) not in messages[1]["content"]
    assert messages[2]["content"] == "Add a menu section."
    assert messages[3]["content"] == "Second answer."

    response = await client.get(f"/api/sessions/{created['id']}/transcript.md")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    assert response.headers["content-disposition"] == (
        f'attachment; filename="aether-{str(session_id)[:8]}-transcript.md"'
    )
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"

    body = response.content.decode("utf-8")
    lines = body.splitlines()
    assert lines[0] == "# Petal & Pine"
    assert lines[1] == ""
    metadata_prefix = f"> Session {session_id} · Exported "
    assert lines[2].startswith(metadata_prefix)
    exported = lines[2][len(metadata_prefix) :]
    assert exported.endswith("Z")
    _parse_iso_utc(exported)
    expected = (
        "# Petal & Pine\n\n"
        f"> Session {session_id} · Exported {exported}\n\n"
        f"## You\n\n_{messages[0]['created_at']}_\n\n"
        f"{messages[0]['content']}\n\n"
        f"## Aether\n\n_{messages[1]['created_at']}_\n\n"
        f"{messages[1]['content']}\n\n"
        f"## You\n\n_{messages[2]['created_at']}_\n\n"
        f"{messages[2]['content']}\n\n"
        f"## Aether\n\n_{messages[3]['created_at']}_\n\n"
        f"{messages[3]['content']}\n\n"
    )
    assert body == expected


async def test_transcript_orders_equal_timestamp_messages_by_id_asc(
    client: AsyncClient,
    dbsession: AsyncSession,
) -> None:
    """Messages with equal created_at render in ascending message-id order."""
    created = (await client.post("/api/sessions", json={"title": "Ties"})).json()
    session_id = uuid.UUID(created["id"])
    same_time = datetime.now(UTC)
    low_id = uuid.UUID("00000000-0000-4000-8000-000000000001")
    high_id = uuid.UUID("00000000-0000-4000-8000-000000000002")
    dbsession.add_all(
        [
            Message(
                id=high_id,
                session_id=session_id,
                role=MessageRole.USER,
                content="Higher id inserted first.",
                created_at=same_time,
            ),
            Message(
                id=low_id,
                session_id=session_id,
                role=MessageRole.USER,
                content="Lower id inserted second.",
                created_at=same_time,
            ),
        ],
    )
    await dbsession.flush()

    messages_response = await client.get(
        f"/api/sessions/{created['id']}/messages",
    )
    assert messages_response.status_code == 200
    assert [item["id"] for item in messages_response.json()["messages"]] == [
        str(low_id),
        str(high_id),
    ]
    response = await client.get(f"/api/sessions/{created['id']}/transcript.md")
    assert response.status_code == 200
    body = response.content.decode("utf-8")
    assert body.index("Lower id inserted second.") < body.index(
        "Higher id inserted first."
    )


async def test_transcript_empty_session_and_control_char_title(
    client: AsyncClient,
    dbsession: AsyncSession,
) -> None:
    """Empty session transcript has exact format and a single-line title."""
    created = (await client.post("/api/sessions", json={"title": "Fresh"})).json()
    response = await client.get(f"/api/sessions/{created['id']}/transcript.md")
    assert response.status_code == 200
    assert response.content == b"# Fresh\n\n_No messages yet._\n"

    row = await dbsession.get(Session, uuid.UUID(created["id"]))
    assert row is not None
    row.title = "Line1\r\nLine2\t\u2028Line3"
    await dbsession.flush()
    multiline = await client.get(f"/api/sessions/{created['id']}/transcript.md")
    assert multiline.status_code == 200
    assert multiline.content == b"# Line1 Line2 Line3\n\n_No messages yet._\n"


def test_render_session_transcript_markdown_preserves_ordinary_spaces() -> None:
    """Only CR/LF/control line breaks collapse; ordinary spaces are preserved."""
    now = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)
    for raw_title, expected_heading in [
        ("Foo  Bar", "# Foo  Bar"),
        ("  Foo  Bar  ", "# Foo  Bar"),
        ("A\r\nB\x07C", "# A B C"),
    ]:
        session = Session(
            id=uuid.UUID("8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f"),
            owner_id=uuid.uuid4(),
            title=raw_title,
            title_source=TitleSource.DEFAULT,
            status=SessionStatus.IDLE,
            published_url=None,
            published_at=None,
            last_error=None,
            created_at=now,
            updated_at=now,
        )
        rendered = render_session_transcript_markdown(
            session,
            [],
            exported_at=now,
        )
        assert rendered.decode("utf-8").splitlines()[0] == expected_heading


def test_render_session_transcript_markdown_strips_control_characters() -> None:
    """Pure renderer collapses control line breaks and is deterministic."""
    now = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)
    session = Session(
        id=uuid.UUID("8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f"),
        owner_id=uuid.uuid4(),
        title="Line1\r\nLine2\x07\u2028Line3",
        title_source=TitleSource.DEFAULT,
        status=SessionStatus.IDLE,
        published_url=None,
        published_at=None,
        last_error=None,
        created_at=now,
        updated_at=now,
    )
    first = render_session_transcript_markdown(session, [], exported_at=now)
    second = render_session_transcript_markdown(session, [], exported_at=now)
    expected = b"# Line1 Line2 Line3\n\n_No messages yet._\n"
    assert first == second
    assert first == expected


@pytest.mark.parametrize(
    "status",
    [
        SessionStatus.DELETING,
        SessionStatus.DELETE_READY,
        SessionStatus.DELETE_FAILED,
    ],
)
async def test_transcript_allowed_in_deletion_statuses(
    client: AsyncClient,
    dbsession: AsyncSession,
    status: SessionStatus,
) -> None:
    """Transcript export is allowed for every deletion status."""
    created = (await client.post("/api/sessions", json={"title": "Deleting"})).json()
    row = await dbsession.get(Session, uuid.UUID(created["id"]))
    assert row is not None
    row.status = status
    await dbsession.flush()
    response = await client.get(f"/api/sessions/{created['id']}/transcript.md")
    assert response.status_code == 200
    assert response.content == b"# Deleting\n\n_No messages yet._\n"


def test_patch_rename_broadcasts_session_frame_once_per_connected_client() -> None:
    """PATCH broadcasts one session frame to each client of that session only."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        first = create_ws_session(client, title="First")
        second = create_ws_session(client, title="Second")
        with (
            client.websocket_connect(f"/api/sessions/{first['id']}/ws") as ws_a,
            client.websocket_connect(f"/api/sessions/{first['id']}/ws") as ws_b,
            client.websocket_connect(f"/api/sessions/{second['id']}/ws") as ws_other,
        ):
            assert ws_a.receive_json()["type"] == "ready"
            assert ws_b.receive_json()["type"] == "ready"
            assert ws_other.receive_json()["type"] == "ready"

            first_rename = client.patch(
                f"/api/sessions/{first['id']}",
                json={"title": "  Renamed First  "},
            )
            assert first_rename.status_code == 200
            first_payload = first_rename.json()
            assert first_payload["title"] == "Renamed First"
            for websocket in (ws_a, ws_b):
                frame = websocket.receive_json()
                assert frame == {"type": "session", "session": first_payload}

            second_rename = client.patch(
                f"/api/sessions/{first['id']}",
                json={"title": "Renamed Again"},
            )
            assert second_rename.status_code == 200
            second_payload = second_rename.json()
            for websocket in (ws_a, ws_b):
                frame = websocket.receive_json()
                assert frame == {"type": "session", "session": second_payload}

            other_rename = client.patch(
                f"/api/sessions/{second['id']}",
                json={"title": "Other Renamed"},
            )
            assert other_rename.status_code == 200
            other_frame = ws_other.receive_json()
            assert other_frame == {
                "type": "session",
                "session": other_rename.json(),
            }


def test_patch_rename_prevents_first_message_auto_title() -> None:
    """Caller rename provenance survives the first user message auto-title."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        rename = client.patch(
            f"/api/sessions/{sid}",
            json={"title": "  My Bakery  "},
        )
        assert rename.status_code == 200
        assert rename.json()["title"] == "My Bakery"
        assert get_session_row(sid)["title_source"] == "caller"

        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready"
            assert ready["session"]["title"] == "My Bakery"
            ws.send_json(
                {"type": "user_message", "text": "Build a coffee shop landing page"},
            )
            recv_status(ws, "awaiting_plan")

        fetched = get_session(client, sid)
        assert fetched["title"] == "My Bakery"
        row = get_session_row(sid)
        assert row["title"] == "My Bakery"
        assert row["title_source"] == "caller"
