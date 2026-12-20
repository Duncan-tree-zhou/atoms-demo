"""Contract tests for GET/PUT /api/sessions/{id}/notifications (issue #140)."""

import copy
import json
import logging
import uuid
from typing import Any

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.models.session_model import (
    Session,
    SessionNotificationSettings,
    SessionStatus,
)
from atoms_backend.services import notification_settings as ns_module
from atoms_backend.services.notification_settings import (
    EMAIL_UNAVAILABLE_MESSAGE,
    TELEGRAM_UNAVAILABLE_MESSAGE,
    NotificationSettingsValidationError,
    normalize_webhook_url,
    parse_notification_settings_payload,
)
from atoms_backend.settings import settings
from atoms_backend.web.api.sessions import notifications as notifications_api
from tests.feature_helpers import feature_client

DELETION_STATUSES = (
    SessionStatus.DELETING,
    SessionStatus.DELETE_READY,
    SessionStatus.DELETE_FAILED,
)
SECRET_MARKERS = (
    "SMTP_SECRET_TOKEN_140",
    "TG_SECRET_BOT_TOKEN_140",
    "webhook-secret-query-140",
    "PII_RECIPIENT_140@example.com",
    "98765432109876543210",
    "SESSION_TITLE_SECRET_140",
)


def _valid_payload() -> dict[str, Any]:
    """Return a valid full replacement body with all channels disabled."""
    return {
        "webhooks": [
            {
                "url": "https://hooks.example.com/aether-submissions",
                "enabled": True,
            },
        ],
        "email": {"enabled": False, "recipients": ["owner@example.com"]},
        "telegram": {"enabled": False, "chat_ids": ["123456789"]},
    }


def _assert_error(
    response: Any,
    status: int,
    code: str,
    *,
    message: str | None = None,
) -> dict[str, Any]:
    """Assert a contract error envelope plus no-store caching."""
    assert response.status_code == status, response.text
    assert response.headers.get("cache-control") == "no-store"
    payload = response.json()
    assert set(payload) == {"error"}
    assert set(payload["error"]) == {"code", "message"}
    assert payload["error"]["code"] == code
    assert isinstance(payload["error"]["message"], str) and payload["error"]["message"]
    if message is not None:
        assert payload["error"]["message"] == message
    return payload


async def _create_session(client: AsyncClient, title: str = "Notify test") -> str:
    """Create a session over REST and return its UUID string."""
    response = await client.post("/api/sessions", json={"title": title})
    assert response.status_code == 201, response.text
    session_id: str = response.json()["id"]
    return session_id


async def _put(
    client: AsyncClient,
    session_id: str,
    payload: Any = None,
    *,
    raw: bytes | None = None,
) -> Any:
    """PUT a notification settings payload as JSON or raw bytes."""
    if raw is not None:
        return await client.put(
            f"/api/sessions/{session_id}/notifications",
            content=raw,
            headers={"Content-Type": "application/json"},
        )
    return await client.put(
        f"/api/sessions/{session_id}/notifications",
        json=payload,
    )


def _unauth_client(app: FastAPI) -> AsyncClient:
    """Build an unauthenticated client for the given app."""
    return AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        timeout=5.0,
    )


async def _set_status(
    dbsession: AsyncSession,
    session_id: str,
    status: SessionStatus,
) -> None:
    """Set a session status in the shared test session and flush."""
    session = await dbsession.get(Session, uuid.UUID(session_id))
    assert session is not None
    session.status = status
    await dbsession.flush()


async def _set_status_committed(
    app: FastAPI,
    session_id: str,
    status: SessionStatus,
) -> None:
    """Set a session status in PostgreSQL via the app session factory."""
    async with app.state.db_session_factory() as db:
        row = await db.get(Session, uuid.UUID(session_id))
        assert row is not None
        row.status = status
        await db.commit()


async def test_get_defaults_env_availability_auth_and_unknown(
    fastapi_app: FastAPI,
    client: AsyncClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """GET returns defaults, computed availability, auth, no-store, and 404s."""
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    async with _unauth_client(fastapi_app) as unauth:
        unauth_get = await unauth.get(
            f"/api/sessions/{uuid.uuid4()}/notifications",
        )
        _assert_error(
            unauth_get,
            401,
            "not_authenticated",
            message="Authentication required.",
        )
        unauth_put = await unauth.put(
            f"/api/sessions/{uuid.uuid4()}/notifications",
            json=_valid_payload(),
        )
        _assert_error(
            unauth_put,
            401,
            "not_authenticated",
            message="Authentication required.",
        )

    session_id = await _create_session(client)
    response = await client.get(f"/api/sessions/{session_id}/notifications")
    assert response.status_code == 200
    assert response.headers.get("cache-control") == "no-store"
    assert response.json() == {
        "session_id": session_id,
        "webhooks": [],
        "email": {"enabled": False, "recipients": []},
        "telegram": {"enabled": False, "chat_ids": []},
        "available": {"webhook": True, "email": False, "telegram": False},
    }

    unknown = await client.get(f"/api/sessions/{uuid.uuid4()}/notifications")
    _assert_error(unknown, 404, "session_not_found")
    invalid_id = await client.get("/api/sessions/not-a-uuid/notifications")
    _assert_error(invalid_id, 404, "session_not_found")

    combos = [
        ("smtp.example.com", "", "", False, False),
        ("", "noreply@example.com", "", False, False),
        ("smtp.example.com", "noreply@example.com", "", True, False),
        ("  smtp.example.com  ", "  noreply@example.com ", "", True, False),
        ("   ", "noreply@example.com", "", False, False),
        ("smtp.example.com", "noreply@example.com", "tg-token", True, True),
        ("smtp.example.com", "noreply@example.com", "   ", True, False),
        ("", "", "tg-token", False, True),
    ]
    for host, sender, token, email_ok, telegram_ok in combos:
        monkeypatch.setattr(settings, "smtp_host", host)
        monkeypatch.setattr(settings, "smtp_from", sender)
        monkeypatch.setattr(settings, "telegram_bot_token", token)
        combo = await client.get(f"/api/sessions/{session_id}/notifications")
        assert combo.status_code == 200
        assert combo.json()["available"] == {
            "webhook": True,
            "email": email_ok,
            "telegram": telegram_ok,
        }


async def test_put_valid_normalization_idempotence_persistence_and_metadata(
    fastapi_app: FastAPI,
    client: AsyncClient,
    dbsession: AsyncSession,
    monkeypatch: MonkeyPatch,
) -> None:
    """Valid PUT normalizes/persists, is idempotent, and never touches session."""
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "noreply@example.com")
    monkeypatch.setattr(settings, "telegram_bot_token", "tg-token-value")
    session_id = await _create_session(client)
    before = await client.get(f"/api/sessions/{session_id}")
    assert before.status_code == 200
    before_json = before.json()
    before_row = await dbsession.get(Session, uuid.UUID(session_id))
    assert before_row is not None
    before_updated_at = before_row.updated_at

    payload = {
        "webhooks": [
            {"url": "  https://hooks.example.com/one?x=1  ", "enabled": True},
            {"url": "https://hooks.example.com/two", "enabled": False},
            {"url": "https://hooks.example.com/three", "enabled": True},
        ],
        "email": {
            "enabled": True,
            "recipients": [
                "  Owner@Example.com ",
                "second@example.com",
                "third@example.com",
            ],
        },
        "telegram": {
            "enabled": True,
            "chat_ids": ["12345", "-12345678901234567890", "999999999999"],
        },
        "extra_top_level_ignored": {"anything": [1, 2, 3]},
    }
    first = await _put(client, session_id, payload)
    assert first.status_code == 200, first.text
    assert first.headers.get("cache-control") == "no-store"
    expected: dict[str, Any] = {
        "session_id": session_id,
        "webhooks": [
            {"url": "https://hooks.example.com/one?x=1", "enabled": True},
            {"url": "https://hooks.example.com/two", "enabled": False},
            {"url": "https://hooks.example.com/three", "enabled": True},
        ],
        "email": {
            "enabled": True,
            "recipients": [
                "Owner@Example.com",
                "second@example.com",
                "third@example.com",
            ],
        },
        "telegram": {
            "enabled": True,
            "chat_ids": ["12345", "-12345678901234567890", "999999999999"],
        },
        "available": {"webhook": True, "email": True, "telegram": True},
    }
    assert first.json() == expected
    second = await _put(client, session_id, payload)
    assert second.status_code == 200
    assert second.json() == expected
    got = await client.get(f"/api/sessions/{session_id}/notifications")
    assert got.status_code == 200
    assert got.json() == expected
    stored = await dbsession.scalar(
        select(SessionNotificationSettings).where(
            SessionNotificationSettings.session_id == uuid.UUID(session_id),
        ),
    )
    assert stored is not None
    assert stored.webhooks == expected["webhooks"]
    assert stored.email_enabled is True
    assert stored.email_recipients == expected["email"]["recipients"]
    assert stored.telegram_enabled is True
    assert stored.telegram_chat_ids == expected["telegram"]["chat_ids"]

    after = await client.get(f"/api/sessions/{session_id}")
    assert after.status_code == 200
    after_json = after.json()
    assert after_json == before_json
    after_row = await dbsession.get(Session, uuid.UUID(session_id))
    assert after_row is not None
    assert after_row.updated_at == before_updated_at
    assert after_row.status == before_row.status
    assert after_row.published_url == before_row.published_url
    assert after_row.published_at == before_row.published_at


async def test_put_boundary_values_valid_and_invalid(
    client: AsyncClient,
    monkeypatch: MonkeyPatch,
) -> None:
    """Validate all exact limits and normalization/duplicate rules."""
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "noreply@example.com")
    monkeypatch.setattr(settings, "telegram_bot_token", "tg-token")
    session_id = await _create_session(client)
    seeded = _valid_payload()
    seeded_response = await _put(client, session_id, seeded)
    assert seeded_response.status_code == 200
    assert (await _put(client, session_id, seeded)).status_code == 200

    base_url = "https://hooks.example.com/"
    exact_512_url = base_url + "a" * (512 - len(base_url))
    assert len(exact_512_url) == 512
    exact_254_email = "a" * (254 - len("@example.com")) + "@example.com"
    assert len(exact_254_email) == 254

    valid_cases: list[dict[str, Any]] = [
        {
            "webhooks": [{"url": exact_512_url, "enabled": True}],
            "email": {"enabled": True, "recipients": [exact_254_email]},
            "telegram": {"enabled": True, "chat_ids": ["12345"]},
        },
        {
            "webhooks": [],
            "email": {"enabled": True, "recipients": [exact_254_email]},
            "telegram": {
                "enabled": True,
                "chat_ids": ["-12345678901234567890"],
            },
        },
        {
            "webhooks": [{"url": "https://h.example.com/a/../b?q=1", "enabled": False}],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": ["a@b.co"]},
            "telegram": {"enabled": False, "chat_ids": ["00000"]},
        },
    ]
    for case in valid_cases:
        response = await _put(client, session_id, case)
        assert response.status_code == 200, (case, response.text)
        assert response.headers.get("cache-control") == "no-store"

    # Restore a known saved state before invalid cases.
    assert (await _put(client, session_id, seeded)).status_code == 200
    previous = (await client.get(f"/api/sessions/{session_id}/notifications")).json()

    too_long_url = base_url + "a" * (513 - len(base_url))
    too_long_email = "a" * (255 - len("@example.com")) + "@example.com"
    invalid_payloads: list[Any] = [
        {
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {"webhooks": [], "telegram": {"enabled": False, "chat_ids": []}},
        {"webhooks": [], "email": {"enabled": False, "recipients": []}},
        {
            "webhooks": {},
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": "x",
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [{"url": "http://hooks.example.com/a", "enabled": True}],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [{"url": "ftp://hooks.example.com/a", "enabled": True}],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [{"url": "https://", "enabled": True}],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [{"url": "https:///path", "enabled": True}],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [
                {"url": "https://user:pass@hooks.example.com/a", "enabled": True}
            ],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [{"url": "https://@hooks.example.com/a", "enabled": True}],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [{"url": too_long_url, "enabled": True}],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [{"url": "https://hooks.example.com/a b", "enabled": True}],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [{"url": "https://hooks.example.com/a\nb", "enabled": True}],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [{"url": "https://hooks.example.com/a", "enabled": 1}],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [{"url": "https://hooks.example.com/a"}],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [
                {"url": "https://hooks.example.com/a", "enabled": True},
                {"url": "  https://hooks.example.com/a ", "enabled": False},
            ],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [
                {"url": f"https://hooks.example.com/{i}", "enabled": True}
                for i in range(4)
            ],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": 1, "recipients": ["a@b.co"]},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": "a@b.co"},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": [123]},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": ["not-an-email"]},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": ["a@b"]},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": ["@b.co"]},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": ["a@.co"]},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": ["a b@c.co"]},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": ["a..b@c.co"]},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": [too_long_email]},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": ["A@B.co", " a@b.co "]},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": [f"u{i}@b.co" for i in range(4)]},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": True, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": "12345"},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": [12345]},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": ["1234"]},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": ["123456789012345678901"]},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": ["+12345"]},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": ["--12345"]},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": ["1234a"]},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": [" 12345"]},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": ["12345", "12345"]},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False, "chat_ids": [f"{i}12345" for i in range(4)]},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": True, "chat_ids": []},
        },
        {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": False},
        },
        {
            "webhooks": [{"url": "https://x.example.com/a", "enabled": True}],
            "email": None,
            "telegram": {"enabled": False, "chat_ids": []},
        },
    ]
    for payload in invalid_payloads:
        response = await _put(client, session_id, payload)
        _assert_error(response, 400, "invalid_request")
        assert response.json()["error"]["message"] == "The request is invalid."
        unchanged = await client.get(f"/api/sessions/{session_id}/notifications")
        assert unchanged.json() == previous

    for raw in (
        b"{",
        b"null",
        b"[]",
        b'"str"',
        b"not json",
        b'{"webhooks":[],"email":{"enabled":false,"recipients":[]},"telegram":{"enabled":false,"chat_ids":[]},"webhooks":[]}',
        (
            b'{"webhooks": NaN, "email": {"enabled": false, "recipients": []}, '
            b'"telegram": {"enabled": false, "chat_ids": []}}'
        ),
    ):
        response = await _put(client, session_id, raw=raw)
        _assert_error(response, 400, "invalid_request")


async def test_put_error_precedence_and_availability_messages(
    monkeypatch: MonkeyPatch,
) -> None:
    """Precedence: 404 -> 409 deleting -> 400 -> 409 unavailable -> 500."""
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    async with feature_client() as (app, client, _publish):
        unknown = await _put(client, str(uuid.uuid4()), raw=b"{bad")
        _assert_error(unknown, 404, "session_not_found")
        invalid_id = await _put(client, "not-a-uuid", raw=b"{bad")
        _assert_error(invalid_id, 404, "session_not_found")

        session_id = await _create_session(client)
        for status in DELETION_STATUSES:
            await _set_status_committed(app, session_id, status)
            deleting = await _put(client, session_id, raw=b"{bad")
            _assert_error(
                deleting,
                409,
                "session_deleting",
                message="This session is being deleted.",
            )
        await _set_status_committed(app, session_id, SessionStatus.IDLE)

        # Validation precedes unavailable-channel checks.
        invalid_with_unavailable = {
            "webhooks": [{"url": "http://hooks.example.com/x", "enabled": True}],
            "email": {"enabled": True, "recipients": ["a@b.co"]},
            "telegram": {"enabled": True, "chat_ids": ["12345"]},
        }
        invalid = await _put(client, session_id, invalid_with_unavailable)
        _assert_error(invalid, 400, "invalid_request")

        both_unavailable = {
            "webhooks": [],
            "email": {"enabled": True, "recipients": ["a@b.co"]},
            "telegram": {"enabled": True, "chat_ids": ["12345"]},
        }
        email_first = await _put(client, session_id, both_unavailable)
        _assert_error(
            email_first,
            409,
            "notification_channel_unavailable",
            message=EMAIL_UNAVAILABLE_MESSAGE,
        )
        assert (
            email_first.json()["error"]["message"]
            == "Email notifications are not configured on this deployment."
        )

        telegram_only = {
            "webhooks": [],
            "email": {"enabled": False, "recipients": []},
            "telegram": {"enabled": True, "chat_ids": ["12345"]},
        }
        telegram_response = await _put(client, session_id, telegram_only)
        _assert_error(
            telegram_response,
            409,
            "notification_channel_unavailable",
            message=TELEGRAM_UNAVAILABLE_MESSAGE,
        )
        assert (
            telegram_response.json()["error"]["message"]
            == "Telegram notifications are not configured on this deployment."
        )

        monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
        monkeypatch.setattr(settings, "smtp_from", "noreply@example.com")
        email_only = {
            "webhooks": [],
            "email": {"enabled": True, "recipients": ["a@b.co"]},
            "telegram": {"enabled": False, "chat_ids": []},
        }
        seeded = await _put(client, session_id, email_only)
        assert seeded.status_code == 200, seeded.text
        assert seeded.json()["available"] == {
            "webhook": True,
            "email": True,
            "telegram": False,
        }
        previous = (
            await client.get(f"/api/sessions/{session_id}/notifications")
        ).json()
        mixed_unavailable = await _put(client, session_id, both_unavailable)
        _assert_error(
            mixed_unavailable,
            409,
            "notification_channel_unavailable",
            message=TELEGRAM_UNAVAILABLE_MESSAGE,
        )
        assert (
            await client.get(f"/api/sessions/{session_id}/notifications")
        ).json() == previous

        # Unexpected persistence error -> 500 and previous settings unchanged.
        original_replace = notifications_api.replace_notification_settings

        async def _failing_replace(db: Any, sid: Any, cfg: Any) -> None:
            await original_replace(db, sid, cfg)
            raise RuntimeError("persistence exploded with secret marker")

        monkeypatch.setattr(
            notifications_api,
            "replace_notification_settings",
            _failing_replace,
        )
        replacement = {
            "webhooks": [],
            "email": {"enabled": False, "recipients": ["new@b.co"]},
            "telegram": {"enabled": False, "chat_ids": []},
        }
        failed = await _put(client, session_id, replacement)
        _assert_error(failed, 500, "internal_error")
        assert "secret marker" not in failed.text
        monkeypatch.setattr(
            notifications_api,
            "replace_notification_settings",
            original_replace,
        )
        assert (
            await client.get(f"/api/sessions/{session_id}/notifications")
        ).json() == previous


async def test_get_and_load_errors_return_500(
    monkeypatch: MonkeyPatch,
) -> None:
    """Unexpected DB/service errors on GET return 500 internal_error."""
    async with feature_client() as (_app, client, _publish):
        session_id = await _create_session(client)

        async def _boom(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("secret db failure")

        original_load = notifications_api.load_notification_settings
        monkeypatch.setattr(notifications_api, "load_notification_settings", _boom)
        failed = await client.get(f"/api/sessions/{session_id}/notifications")
        _assert_error(failed, 500, "internal_error")
        assert "secret" not in failed.text
        monkeypatch.setattr(
            notifications_api,
            "load_notification_settings",
            original_load,
        )
        # Request body read failure maps to 400.
        from starlette.requests import Request as StarletteRequest

        original_body = StarletteRequest.body

        async def _body_boom(self: Any) -> bytes:
            raise RuntimeError("body read failure")

        monkeypatch.setattr(StarletteRequest, "body", _body_boom)
        body_failed = await _put(client, session_id, _valid_payload())
        _assert_error(body_failed, 400, "invalid_request")
        assert "body read failure" not in body_failed.text
        monkeypatch.setattr(StarletteRequest, "body", original_body)


async def test_deletion_statuses_get_readable_put_rejected(
    client: AsyncClient,
    dbsession: AsyncSession,
    monkeypatch: MonkeyPatch,
) -> None:
    """Saved settings remain GET-readable while deletion statuses reject PUT."""
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    session_id = await _create_session(client)
    payload = _valid_payload()
    saved = await _put(client, session_id, payload)
    assert saved.status_code == 200
    saved_json = saved.json()
    for status in DELETION_STATUSES:
        await _set_status(dbsession, session_id, status)
        got = await client.get(f"/api/sessions/{session_id}/notifications")
        assert got.status_code == 200
        assert got.headers.get("cache-control") == "no-store"
        assert got.json() == saved_json
        rejected = await _put(client, session_id, payload)
        _assert_error(
            rejected,
            409,
            "session_deleting",
            message="This session is being deleted.",
        )
        assert (
            await client.get(f"/api/sessions/{session_id}/notifications")
        ).json() == saved_json


async def test_settings_survive_new_app_instance_and_logs_have_no_pii(
    monkeypatch: MonkeyPatch,
    caplog: Any,
) -> None:
    """Committed settings persist across app instances; no PII/tokens in logs."""
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "noreply@example.com")
    monkeypatch.setattr(settings, "smtp_password", SECRET_MARKERS[0])
    monkeypatch.setattr(settings, "smtp_username", "smtp-user-140")
    monkeypatch.setattr(settings, "telegram_bot_token", SECRET_MARKERS[1])
    payload = {
        "webhooks": [
            {
                "url": "https://hooks.example.com/path?token=webhook-secret-query-140",
                "enabled": True,
            },
        ],
        "email": {
            "enabled": True,
            "recipients": ["PII_RECIPIENT_140@example.com"],
        },
        "telegram": {"enabled": True, "chat_ids": ["98765432109876543210"]},
    }
    caplog.set_level(logging.DEBUG)
    async with feature_client() as (_app, client, _publish):
        session_id = await _create_session(client, title="SESSION_TITLE_SECRET_140")
        response = await _put(client, session_id, payload)
        assert response.status_code == 200, response.text
        assert SECRET_MARKERS[0] not in response.text
        assert SECRET_MARKERS[1] not in response.text
        assert "smtp-user-140" not in response.text
    # Simulate a fresh app instance against the same committed PostgreSQL data.
    from atoms_backend.web.application import get_app
    from atoms_backend.web.lifespan import lifespan_setup
    from tests.auth_helpers import authenticate_client

    app2 = get_app()
    async with (
        lifespan_setup(app2),
        AsyncClient(
            transport=ASGITransport(app=app2),
            base_url="http://test",
            timeout=5.0,
        ) as client2,
    ):
        authenticate_client(client2)
        got = await client2.get(f"/api/sessions/{session_id}/notifications")
        assert got.status_code == 200, got.text
        assert got.json()["webhooks"] == payload["webhooks"]
        assert got.json()["email"] == payload["email"]
        assert got.json()["telegram"] == payload["telegram"]
        assert got.json()["available"] == {
            "webhook": True,
            "email": True,
            "telegram": True,
        }
    captured = caplog.text
    for marker in SECRET_MARKERS:
        assert marker not in captured
    assert "smtp-user-140" not in captured


async def test_final_delete_removes_settings_and_get_404(
    monkeypatch: MonkeyPatch,
) -> None:
    """Final DELETE cascades notification settings; GET then returns 404."""
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    async with feature_client() as (app, client, _publish):
        session_id = await _create_session(client)
        saved = await _put(client, session_id, _valid_payload())
        assert saved.status_code == 200
        # Directly mark cleanup complete, then use the real final DELETE route.
        async with app.state.db_session_factory() as db:
            row = await db.get(Session, uuid.UUID(session_id))
            assert row is not None
            row.status = SessionStatus.DELETE_READY
            await db.commit()
        deleted = await client.delete(f"/api/sessions/{session_id}")
        assert deleted.status_code == 204, deleted.text
        gone = await client.get(f"/api/sessions/{session_id}/notifications")
        _assert_error(gone, 404, "session_not_found")
        for path in (
            f"/api/sessions/{session_id}/data/stats",
            f"/api/sessions/{session_id}/data/export.csv",
        ):
            assert (await client.get(path)).status_code == 404
        row_exists = await _settings_row_exists(session_id)
        assert row_exists is False


async def _settings_row_exists(session_id: str) -> bool:
    """Check directly in PostgreSQL whether a notification settings row exists."""
    from sqlalchemy.ext.asyncio import create_async_engine

    from atoms_backend.settings import settings as app_settings

    engine = create_async_engine(str(app_settings.db_url))
    try:
        from sqlalchemy import text

        async with engine.connect() as conn:
            count = await conn.scalar(
                text(
                    "SELECT count(*) FROM session_notification_settings "
                    "WHERE session_id = :sid",
                ),
                {"sid": uuid.UUID(session_id)},
            )
            return bool(count)
    finally:
        await engine.dispose()


async def test_put_rejects_unpaired_surrogates_with_400_and_previous_unchanged(
    monkeypatch: MonkeyPatch,
) -> None:
    """Unpaired surrogates anywhere in the PUT body return 400, never 500."""
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    async with feature_client() as (_app, client, _publish):
        session_id = await _create_session(client)
        seeded = await _put(client, session_id, _valid_payload())
        assert seeded.status_code == 200, seeded.text
        previous = (
            await client.get(f"/api/sessions/{session_id}/notifications")
        ).json()
        raw_cases = [
            (
                b'{"webhooks":[{"url":"https://example.com/\\ud800",'
                b'"enabled":true}],"email":{"enabled":false,"recipients":[]},'
                b'"telegram":{"enabled":false,"chat_ids":[]}}'
            ),
            (
                b'{"webhooks":[{"url":"https://exa\\ud800mple.com/hook",'
                b'"enabled":true}],"email":{"enabled":false,"recipients":[]},'
                b'"telegram":{"enabled":false,"chat_ids":[]}}'
            ),
            (
                b'{"webhooks":[],"email":{"enabled":false,'
                b'"recipients":["owner\\ud800@example.com"]},'
                b'"telegram":{"enabled":false,"chat_ids":[]}}'
            ),
            (
                b'{"webhooks":[],"email":{"enabled":false,"recipients":[]},'
                b'"telegram":{"enabled":false,"chat_ids":["12\\ud800345"]}}'
            ),
            (
                b'{"webhooks":[],"email":{"enabled":false,"recipients":[]},'
                b'"telegram":{"enabled":false,"chat_ids":[]},'
                b'"extra":"\\ud800"}'
            ),
            (
                b'{"webhooks":[],"email":{"enabled":false,"recipients":[]},'
                b'"telegram":{"enabled":false,"chat_ids":[]},'
                b'"extra":{"nested":["\\ud800"]}}'
            ),
            (
                b'{"webhooks":[],"email":{"enabled":false,"recipients":[]},'
                b'"telegram":{"enabled":false,"chat_ids":[]},'
                b'"\\ud800":1}'
            ),
        ]
        for raw in raw_cases:
            response = await _put(client, session_id, raw=raw)
            _assert_error(response, 400, "invalid_request")
            assert response.json()["error"]["message"] == "The request is invalid."
            assert "internal_error" not in response.text
            assert (
                await client.get(f"/api/sessions/{session_id}/notifications")
            ).json() == previous
        # Paired UTF-16 escapes are valid JSON (a real astral character) and
        # remain accepted in ignored extra fields; webhook URLs are ASCII-only.
        paired = (
            b'{"webhooks":[],"email":{"enabled":false,"recipients":[]},'
            b'"telegram":{"enabled":false,"chat_ids":[]},'
            b'"extra":"\\ud83d\\ude00"}'
        )
        accepted = await _put(client, session_id, raw=paired)
        assert accepted.status_code == 200, accepted.text
        accepted_json = accepted.json()
        assert "extra" not in accepted_json
        assert (
            await client.get(f"/api/sessions/{session_id}/notifications")
        ).json() == accepted_json


def _deep_extra_body(depth: int, kind: str) -> bytes:
    """Build valid JSON with a deeply nested ignored extra field."""
    if kind == "arrays":
        nested = "[" * depth + "]" * depth
    else:
        nested = '{"a":' * depth + "1" + "}" * depth
    base = json.dumps(_valid_payload())[:-1]
    return (base + ',"deep_extra":' + nested + "}").encode("utf-8")


def _deep_known_body(field: str, depth: int, kind: str) -> bytes:
    """Build valid JSON with a deeply nested known channel field."""
    if kind == "arrays":
        nested = "[" * depth + "]" * depth
    else:
        nested = '{"a":' * depth + "1" + "}" * depth
    fields = {
        "webhooks": "[]",
        "email": '{"enabled":false,"recipients":[]}',
        "telegram": '{"enabled":false,"chat_ids":[]}',
    }
    fields[field] = nested
    body_fields = ",".join(f'"{name}":{value}' for name, value in fields.items())
    template = "{" + body_fields + "}"
    return template.encode("utf-8")


async def test_put_deeply_nested_json_never_500_and_previous_state_safe(
    monkeypatch: MonkeyPatch,
) -> None:
    """Deeply nested valid JSON returns deterministic 200/400, never 500."""
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    async with feature_client() as (_app, client, _publish):
        session_id = await _create_session(client)
        seeded = await _put(client, session_id, _valid_payload())
        assert seeded.status_code == 200, seeded.text
        seeded_json = seeded.json()
        path = f"/api/sessions/{session_id}/notifications"

        # Deeply nested ignored extra fields: accepted (200) and never 500.
        for kind in ("arrays", "dicts"):
            for depth in (960, 970, 1000, 1200, 2000):
                response = await _put(
                    client,
                    session_id,
                    raw=_deep_extra_body(depth, kind),
                )
                assert response.status_code == 200, (
                    kind,
                    depth,
                    response.status_code,
                    response.text[:200],
                )
                assert response.json() == seeded_json
                assert (await client.get(path)).json() == seeded_json

        # Deeply nested known channel fields: invalid types -> 400, never 500.
        for field in ("webhooks", "email", "telegram"):
            for kind in ("arrays", "dicts"):
                for depth in (960, 1000, 1200, 2000):
                    response = await _put(
                        client,
                        session_id,
                        raw=_deep_known_body(field, depth, kind),
                    )
                    _assert_error(response, 400, "invalid_request")
                    assert response.json()["error"]["message"] == (
                        "The request is invalid."
                    )
                    assert (await client.get(path)).json() == seeded_json


def test_parse_deeply_nested_json_iterative_and_no_recursion_error() -> None:
    """Direct parser handles deep ignored fields and rejects deep known fields."""
    for depth in (970, 1200, 2000):
        parsed = parse_notification_settings_payload(
            _deep_extra_body(depth, "arrays"),
        )
        assert parsed.webhooks[0].url == (
            "https://hooks.example.com/aether-submissions"
        )
        parsed_dict = parse_notification_settings_payload(
            _deep_extra_body(depth, "dicts"),
        )
        assert parsed_dict.email.enabled is False
        for field in ("webhooks", "email", "telegram"):
            for kind in ("arrays", "dicts"):
                try:
                    parse_notification_settings_payload(
                        _deep_known_body(field, depth, kind),
                    )
                except NotificationSettingsValidationError:
                    pass
                else:
                    raise AssertionError(
                        f"expected validation error for {field}/{kind}/{depth}",
                    )


async def test_put_rejects_non_ascii_webhook_urls_and_accepts_ascii_forms(
    monkeypatch: MonkeyPatch,
) -> None:
    """Non-ASCII/IDN webhook URLs are rejected; ASCII encoded forms work."""
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    invalid_urls = [
        "https://例え.テスト/hook",
        "https://example.com/路径?q=世界",
        "https://bücher.example/hook",
        "https://example.com/hook#世界",
        "https://example.com/a世界b?q=é",
        "https://example.com/emoji/😀",
        "https://user:pass@例え.テスト/hook",
    ]
    async with feature_client() as (_app, client, _publish):
        session_id = await _create_session(client)
        assert (await _put(client, session_id, _valid_payload())).status_code == 200
        previous = (
            await client.get(f"/api/sessions/{session_id}/notifications")
        ).json()
        for url in invalid_urls:
            payload = _valid_payload()
            payload["webhooks"] = [{"url": url, "enabled": True}]
            response = await _put(client, session_id, payload)
            _assert_error(response, 400, "invalid_request")
            assert response.json()["error"]["message"] == "The request is invalid."
            assert (
                await client.get(f"/api/sessions/{session_id}/notifications")
            ).json() == previous

        valid_urls = [
            "https://example.com/%E8%B7%AF%E5%BE%84?q=%E4%B8%96%E7%95%8C",
            "https://example.com/a%20b?x=1",
            "https://[2001:4860:4860::8888]:8443/hook",
            "https://EXAMPLE.com/Path",
        ]
        for url in valid_urls:
            payload = _valid_payload()
            payload["webhooks"] = [{"url": url, "enabled": True}]
            response = await _put(client, session_id, payload)
            assert response.status_code == 200, (url, response.text)
            expected = payload["webhooks"]
            assert response.json()["webhooks"] == expected
            got = await client.get(f"/api/sessions/{session_id}/notifications")
            assert got.json()["webhooks"] == expected


async def test_put_requires_application_json_content_type(
    monkeypatch: MonkeyPatch,
) -> None:
    """PUT matches config conventions: JSON Content-Type required (charset ok)."""
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    async with feature_client() as (_app, client, _publish):
        session_id = await _create_session(client)
        assert (await _put(client, session_id, _valid_payload())).status_code == 200
        previous = (
            await client.get(f"/api/sessions/{session_id}/notifications")
        ).json()
        body = json.dumps(_valid_payload()).encode("utf-8")
        path = f"/api/sessions/{session_id}/notifications"
        for headers in (
            {},
            {"Content-Type": "text/plain"},
            {"Content-Type": "application/jsonx"},
            {"Content-Type": "text/application/json"},
        ):
            response = await client.put(path, content=body, headers=headers)
            _assert_error(response, 400, "invalid_request")
            assert (
                response.json()["error"]["message"]
                == "Content-Type must be application/json."
            )
            assert (await client.get(path)).json() == previous
        for content_type in (
            "application/json",
            "application/json; charset=utf-8",
            "Application/JSON; charset=UTF-8",
        ):
            response = await client.put(
                path,
                content=body,
                headers={"Content-Type": content_type},
            )
            assert response.status_code == 200, (content_type, response.text)
            assert response.json() == previous
        unknown = await client.put(
            f"/api/sessions/{uuid.uuid4()}/notifications",
            content=body,
            headers={"Content-Type": "text/plain"},
        )
        _assert_error(unknown, 404, "session_not_found")


async def test_settings_validation_unit_helpers(monkeypatch: MonkeyPatch) -> None:
    """Normalization helpers enforce exact contract shapes."""
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "noreply@example.com")
    monkeypatch.setattr(settings, "telegram_bot_token", "token")
    parsed = ns_module.parse_notification_settings_payload(
        json.dumps(_valid_payload()).encode(),
    )
    assert parsed.webhooks[0].url == "https://hooks.example.com/aether-submissions"
    assert ns_module.build_channel_availability() == {
        "webhook": True,
        "email": True,
        "telegram": True,
    }
    serialized = ns_module.serialize_notification_settings("sid", parsed)
    assert "token" not in json.dumps(serialized)
    assert "password" not in json.dumps(serialized)
    default = ns_module.default_notification_settings()
    assert ns_module.unavailable_channel_message(default) is None
    assert copy.deepcopy(serialized) == serialized

    assert (
        normalize_webhook_url(
            "https://example.com/%E8%B7%AF%E5%BE%84?q=%E4%B8%96%E7%95%8C",
        )
        == "https://example.com/%E8%B7%AF%E5%BE%84?q=%E4%B8%96%E7%95%8C"
    )
    assert (
        normalize_webhook_url("https://[2001:4860:4860::8888]:8443/hook")
        == "https://[2001:4860:4860::8888]:8443/hook"
    )
    for bad_url in (
        "https://例え.テスト/hook",
        "https://bücher.example/hook",
        "https://example.com/路径?q=世界",
        "https://example.com/\ud800",
        "https://example.com/😀",
    ):
        try:
            normalize_webhook_url(bad_url)
        except NotificationSettingsValidationError:
            pass
        else:
            raise AssertionError(f"expected validation error for {bad_url!r}")
    for raw in (
        b'{"webhooks":[{"url":"https://example.com/\\ud800","enabled":true}],"email":{"enabled":false,"recipients":[]},"telegram":{"enabled":false,"chat_ids":[]}}',
        b'{"webhooks":[],"email":{"enabled":false,"recipients":[]},"telegram":{"enabled":false,"chat_ids":[]},"x":"\\udc00"}',
    ):
        try:
            parse_notification_settings_payload(raw)
        except NotificationSettingsValidationError:
            pass
        else:
            raise AssertionError(f"expected validation error for {raw!r}")
