"""Contract tests for GET /api/usage/sessions."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch

from atoms_backend.db.models.session_model import (
    Session,
    SessionStatus,
    SessionUsage,
)
from atoms_backend.time_utils import format_iso_utc
from tests.auth_helpers import current_admin_account
from tests.feature_helpers import feature_client

SESSION_KEYS = {
    "session_id",
    "session_title",
    "owner_id",
    "owner_username",
    "input_tokens",
    "output_tokens",
    "cached_input_tokens",
    "total_tokens",
    "request_count",
    "last_used_at",
    "by_provider",
}
PROVIDER_KEYS = {
    "provider",
    "input_tokens",
    "output_tokens",
    "cached_input_tokens",
    "total_tokens",
    "request_count",
    "last_used_at",
}


@pytest.mark.anyio
async def test_usage_sessions_contract_shape_order_and_deletion_statuses() -> None:
    """Usage lists every retained session in session-list order with totals."""
    async with feature_client(as_admin=True) as (app, client, _publish):
        admin_acct = current_admin_account()
        created = []
        for title in ("first", "second", "deleting", "ready", "failed"):
            response = await client.post("/api/sessions", json={"title": title})
            assert response.status_code == 201
            created.append(response.json()["id"])

        base = datetime(2026, 12, 20, 8, 0, 0, tzinfo=UTC)
        times = {
            created[0]: base + timedelta(minutes=4),
            created[1]: base + timedelta(minutes=2),
            created[2]: base + timedelta(minutes=5),
            created[3]: base + timedelta(minutes=1),
            created[4]: base + timedelta(minutes=3),
        }
        statuses = {
            created[2]: SessionStatus.DELETING,
            created[3]: SessionStatus.DELETE_READY,
            created[4]: SessionStatus.DELETE_FAILED,
        }
        used_at = datetime(2026, 12, 20, 9, 15, 30, 123456, tzinfo=UTC)
        async with app.state.db_session_factory() as db:
            for session_id, updated_at in times.items():
                row = await db.get(Session, uuid.UUID(session_id))
                assert row is not None
                row.updated_at = updated_at
                if session_id in statuses:
                    row.status = statuses[session_id]
            db.add(
                SessionUsage(
                    session_id=uuid.UUID(created[0]),
                    provider="deepseek",
                    input_tokens=1000,
                    output_tokens=250,
                    cached_input_tokens=400,
                    request_count=3,
                    last_used_at=used_at,
                ),
            )
            await db.commit()

        before_order = [
            item["id"]
            for item in (await client.get("/api/sessions")).json()["sessions"]
        ]
        response = await client.get("/api/usage/sessions")
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-type"].startswith("application/json")
        payload = response.json()
        assert set(payload) == {"providers", "sessions", "session_token_limit"}
        assert payload["providers"] == ["deepseek"]
        assert payload["session_token_limit"] == 100_000_000
        assert type(payload["session_token_limit"]) is int
        sessions = payload["sessions"]
        assert [item["session_id"] for item in sessions] == before_order
        assert before_order == [
            created[2],
            created[0],
            created[4],
            created[1],
            created[3],
        ]
        for item in sessions:
            assert set(item) == SESSION_KEYS
            assert isinstance(item["by_provider"], list)
            for provider_entry in item["by_provider"]:
                assert set(provider_entry) == PROVIDER_KEYS

        used = next(item for item in sessions if item["session_id"] == created[0])
        assert used == {
            "session_id": created[0],
            "session_title": "first",
            "owner_id": str(admin_acct.id),
            "owner_username": admin_acct.username,
            "input_tokens": 1000,
            "output_tokens": 250,
            "cached_input_tokens": 400,
            "total_tokens": 1250,
            "request_count": 3,
            "last_used_at": format_iso_utc(used_at),
            "by_provider": [
                {
                    "provider": "deepseek",
                    "input_tokens": 1000,
                    "output_tokens": 250,
                    "cached_input_tokens": 400,
                    "total_tokens": 1250,
                    "request_count": 3,
                    "last_used_at": format_iso_utc(used_at),
                },
            ],
        }
        titles = {
            created[1]: "second",
            created[2]: "deleting",
            created[3]: "ready",
            created[4]: "failed",
        }
        for session_id in created[1:]:
            empty = next(item for item in sessions if item["session_id"] == session_id)
            assert empty == {
                "session_id": session_id,
                "session_title": titles[session_id],
                "owner_id": str(admin_acct.id),
                "owner_username": admin_acct.username,
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_input_tokens": 0,
                "total_tokens": 0,
                "request_count": 0,
                "last_used_at": None,
                "by_provider": [],
            }

        # Reading usage must not alter session ordering/updated_at.
        after_order = [
            item["id"]
            for item in (await client.get("/api/sessions")).json()["sessions"]
        ]
        assert after_order == before_order
        async with app.state.db_session_factory() as db:
            first_row = await db.get(Session, uuid.UUID(created[0]))
            assert first_row is not None
            await db.refresh(first_row)
            assert first_row.updated_at == times[created[0]]
            assert first_row.status == SessionStatus.IDLE


@pytest.mark.anyio
async def test_usage_sessions_requires_auth_and_no_store() -> None:
    """Unauthenticated usage reads return 401 with no-store caching."""
    async with (
        feature_client() as (app, _client, _publish),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=2.0,
        ) as anonymous,
    ):
        response = await anonymous.get("/api/usage/sessions")
    assert response.status_code == 401
    assert response.json() == {
        "error": {
            "code": "not_authenticated",
            "message": "Authentication required.",
        },
    }
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-type"].startswith("application/json")


@pytest.mark.anyio
async def test_usage_sessions_internal_error_is_safe_and_no_store(
    monkeypatch: MonkeyPatch,
) -> None:
    """Unexpected usage query errors return a generic 500 without details."""
    import atoms_backend.web.api.usage as usage_api

    async def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("usage-db-secret-detail")

    monkeypatch.setattr(usage_api, "list_session_usage_rows", _boom)
    async with feature_client(as_admin=True) as (_app, client, _publish):
        response = await client.get("/api/usage/sessions")
    assert response.status_code == 500
    assert response.json() == {
        "error": {
            "code": "internal_error",
            "message": "Internal server error.",
        },
    }
    assert response.headers["cache-control"] == "no-store"
    assert "usage-db-secret-detail" not in response.text
