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

from atoms_backend.db.models.session_model import (
    Message,
    MessageRole,
    Session,
    SessionStatus,
)
from atoms_backend.settings import settings
from tests.auth_helpers import authenticated_async_client


def _parse_iso_utc(value: str) -> datetime:
    """Parse a contract ISO 8601 UTC timestamp."""
    assert value.endswith("Z")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo == UTC
    return parsed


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
    client: AsyncClient,
) -> None:
    """FastAPI/Pydantic validation errors are 400 with the envelope, not 422."""
    response = await client.post("/api/echo/", json={})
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


async def test_existing_health_and_demo_routes_still_respond(
    client: AsyncClient,
) -> None:
    """Existing scaffold routes keep working after session routes are added."""
    health = await client.get("/api/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok"}

    dummy = await client.put("/api/dummy/", json={"name": "kept"})
    assert dummy.status_code == 200
    assert (await client.get("/api/dummy/")).status_code == 200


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
