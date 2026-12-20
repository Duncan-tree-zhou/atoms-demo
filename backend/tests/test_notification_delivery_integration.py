"""Integration tests for public submission notification delivery (issue #140)."""

import asyncio
import json
import logging
import time
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from pytest import MonkeyPatch
from redis import Redis as SyncRedis

from atoms_backend.db.models.session_model import (
    Session,
    SessionNotificationSettings,
    SessionStatus,
)
from atoms_backend.services import notification_delivery, session_data_storage
from atoms_backend.services.notification_delivery import (
    EmailSmtpConfig,
    NotificationDeliveryEngine,
    NotificationEvent,
    TelegramHttpRequest,
    TelegramHttpResponse,
    WebhookHttpRequest,
)
from atoms_backend.settings import settings
from atoms_backend.web.lifespan import lifespan_setup
from tests.feature_helpers import feature_client, make_feature_app

SESSION_TITLE = "Petal & Pine"
DATA_MARKER = "DATA_VALUE_MARKER_140"
WEBHOOK_QUERY_MARKER = "WEBHOOK_QUERY_MARKER_140"
SMTP_PASSWORD_MARKER = "SMTP_PASSWORD_MARKER_140"  # noqa: S105
TG_TOKEN_MARKER = "TG_TOKEN_MARKER_140"  # noqa: S105


@pytest.fixture(autouse=True)
def _notification_env_defaults(monkeypatch: MonkeyPatch) -> None:
    """Reset optional notification env settings and rate-limit keys."""
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_port", 587)
    monkeypatch.setattr(settings, "smtp_username", "")
    monkeypatch.setattr(settings, "smtp_password", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    monkeypatch.setattr(settings, "smtp_starttls", True)
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    monkeypatch.setattr(settings, "telegram_api_base", "https://api.telegram.org")
    monkeypatch.setattr(settings, "data_rate_limit_per_minute", 60)
    client = SyncRedis.from_url(str(settings.redis_url), decode_responses=True)
    try:
        keys = list(client.scan_iter("ratelimit:data*"))
        if keys:
            client.delete(*keys)
    finally:
        client.close()


async def _create_session(client: AsyncClient, title: str = SESSION_TITLE) -> str:
    """Create a session over REST and return its UUID."""
    response = await client.post("/api/sessions", json={"title": title})
    assert response.status_code == 201, response.text
    session_id: str = response.json()["id"]
    return session_id


async def _put_notifications(
    client: AsyncClient,
    session_id: str,
    payload: dict[str, Any],
) -> Any:
    """PUT notification settings over REST."""
    return await client.put(
        f"/api/sessions/{session_id}/notifications",
        json=payload,
    )


async def _post_data(
    client: AsyncClient,
    session_id: str,
    *,
    collection: str = "submissions",
    data: dict[str, Any] | None = None,
    raw: bytes | None = None,
    content_type: str | None = "application/json",
) -> Any:
    """POST one public data submission."""
    body = raw if raw is not None else json.dumps(data or {}).encode("utf-8")
    headers = {}
    if content_type is not None:
        headers["Content-Type"] = content_type
    return await client.post(
        f"/api/public/sessions/{session_id}/data/{collection}",
        content=body,
        headers=headers,
    )


class WebhookRecorder:
    """Injectable webhook transport that records and routes scripted results."""

    def __init__(self, handler: Any | None = None) -> None:
        self.handler = handler
        self.requests: list[WebhookHttpRequest] = []

    async def __call__(self, request: WebhookHttpRequest) -> int:
        """Record one webhook request and return handler status or 200."""
        self.requests.append(request)
        if self.handler is None:
            return 200
        result = self.handler(request)
        if asyncio.iscoroutine(result):
            return int(await result)
        return int(result)


class EmailRecorder:
    """Injectable SMTP sender that records message attempts."""

    def __init__(self, handler: Any | None = None) -> None:
        self.handler = handler
        self.calls: list[tuple[Any, EmailSmtpConfig, float]] = []

    async def __call__(
        self,
        message: Any,
        config: EmailSmtpConfig,
        timeout: float,
    ) -> None:
        """Record one SMTP attempt and optionally fail it."""
        self.calls.append((message, config, timeout))
        if self.handler is not None:
            result = self.handler(message, config)
            if asyncio.iscoroutine(result):
                await result


class TelegramRecorder:
    """Injectable Telegram HTTP transport that records message attempts."""

    def __init__(self, handler: Any | None = None) -> None:
        self.handler = handler
        self.requests: list[TelegramHttpRequest] = []

    async def __call__(
        self,
        request: TelegramHttpRequest,
    ) -> TelegramHttpResponse:
        """Record one Telegram request and return handler response."""
        self.requests.append(request)
        if self.handler is None:
            return TelegramHttpResponse(200, b'{"ok":true}')
        result = self.handler(request)
        if asyncio.iscoroutine(result):
            return await result
        return result


def _install_fakes(
    app: FastAPI,
    *,
    webhook: WebhookRecorder | None = None,
    email: EmailRecorder | None = None,
    telegram: TelegramRecorder | None = None,
) -> tuple[
    NotificationDeliveryEngine,
    list[float],
    WebhookRecorder,
    EmailRecorder,
    TelegramRecorder,
]:
    """Install deterministic delivery fakes and a no-wait recording sleep."""
    engine: NotificationDeliveryEngine = app.state.notification_delivery
    sleeps: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    engine.sleep = _fake_sleep
    engine.resolver = lambda host: ["93.184.216.34"]
    webhook_recorder = webhook or WebhookRecorder()
    email_recorder = email or EmailRecorder()
    telegram_recorder = telegram or TelegramRecorder()
    engine.send_webhook_http = webhook_recorder
    engine.smtp_send = email_recorder
    engine.telegram_transport = telegram_recorder
    return (
        engine,
        sleeps,
        webhook_recorder,
        email_recorder,
        telegram_recorder,
    )


def _enable_all_channels(monkeypatch: MonkeyPatch) -> None:
    """Configure availability for email and Telegram channels."""
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "noreply@example.com")
    monkeypatch.setattr(settings, "smtp_username", "smtp-user")
    monkeypatch.setattr(settings, "smtp_password", SMTP_PASSWORD_MARKER)
    monkeypatch.setattr(settings, "telegram_bot_token", TG_TOKEN_MARKER)


def _all_channel_payload() -> dict[str, Any]:
    """Return a settings payload enabling all three channels."""
    return {
        "webhooks": [
            {
                "url": (f"https://hooks.example.com/hook?token={WEBHOOK_QUERY_MARKER}"),
                "enabled": True,
            },
            {
                "url": "https://hooks.example.com/disabled",
                "enabled": False,
            },
        ],
        "email": {
            "enabled": True,
            "recipients": ["owner@example.com", "second@example.com"],
        },
        "telegram": {
            "enabled": True,
            "chat_ids": ["123456", "-987654321"],
        },
    }


async def test_public_post_201_schedules_enabled_channels_and_payloads(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Successful 201 triggers enabled targets only with exact payloads."""
    _enable_all_channels(monkeypatch)
    caplog.set_level(logging.DEBUG)
    async with feature_client() as (app, client, _publish):
        (
            engine,
            sleeps,
            webhook,
            email,
            telegram,
        ) = _install_fakes(app)
        session_id = await _create_session(client)
        put = await _put_notifications(
            client,
            session_id,
            _all_channel_payload(),
        )
        assert put.status_code == 200, put.text

        payload = {
            "name": "Ada",
            "nested": {"x": [1, 2]},
            "marker": DATA_MARKER,
        }
        started = time.monotonic()
        response = await _post_data(client, session_id, data=payload)
        elapsed = time.monotonic() - started
        assert response.status_code == 201, response.text
        assert elapsed < 1.0
        body = response.json()
        assert set(body) == {"ok", "id", "collection", "submitted_at"}
        assert body["ok"] is True
        assert body["collection"] == "submissions"
        assert response.headers.get("cache-control") == "no-store"
        assert response.headers.get("content-type", "").startswith(
            "application/json",
        )
        for marker in (DATA_MARKER, WEBHOOK_QUERY_MARKER, SMTP_PASSWORD_MARKER):
            assert marker not in response.text
            assert marker not in caplog.text

        await engine.drain(timeout_seconds=2.0)
        assert sleeps == []

        assert len(webhook.requests) == 1
        request = webhook.requests[0]
        assert request.request_target.startswith("/hook?token=")
        assert dict(request.headers)["Content-Type"] == "application/json"
        assert dict(request.headers)["User-Agent"] == "Aether-Notify/1.0"
        assert request.pinned_ip == "93.184.216.34"
        webhook_payload = json.loads(request.body.decode("utf-8"))
        assert webhook_payload == {
            "event": "data.submitted",
            "session_id": session_id,
            "session_title": SESSION_TITLE,
            "collection": "submissions",
            "record": {
                "id": body["id"],
                "collection": "submissions",
                "submitted_at": body["submitted_at"],
                "data": payload,
            },
        }

        assert len(email.calls) == 2
        recipients = sorted(str(call[0]["To"]) for call in email.calls)
        assert recipients == ["owner@example.com", "second@example.com"]
        for message, config, timeout in email.calls:
            assert message["From"] == "noreply@example.com"
            assert message["Subject"] == (
                "[Aether] New submission: Petal & Pine (submissions)"
            )
            assert message.get_content_type() == "text/plain"
            text = message.get_content()
            assert isinstance(text, str)
            assert SESSION_TITLE in text
            assert "Collection: submissions" in text
            assert f"Submitted at: {body['submitted_at']}" in text
            assert f"Record ID: {body['id']}" in text
            assert f"marker: {DATA_MARKER}" in text
            assert 'nested: {"x":[1,2]}' in text
            assert config.host == "smtp.example.com"
            assert config.port == 587
            assert config.starttls is True
            assert timeout == 10.0

        assert len(telegram.requests) == 2
        telegram_bodies = [
            json.loads(request.body.decode("utf-8")) for request in telegram.requests
        ]
        assert sorted(item["chat_id"] for item in telegram_bodies) == [
            "-987654321",
            "123456",
        ]
        for telegram_request in telegram.requests:
            assert telegram_request.url == (
                f"https://api.telegram.org/bot{TG_TOKEN_MARKER}/sendMessage"
            )
            assert telegram_request.timeout == 5.0
            body_text = json.loads(telegram_request.body.decode("utf-8"))
            assert set(body_text) == {"chat_id", "text"}
            assert "parse_mode" not in body_text
            assert SESSION_TITLE in body_text["text"]
            assert f"marker: {DATA_MARKER}" in body_text["text"]

        # Record is persisted and visible through the existing data API.
        stored = await client.get(f"/api/sessions/{session_id}/data")
        assert stored.status_code == 200
        assert stored.json()["total_records"] == 1
        assert stored.json()["records"][0]["data"] == payload

        # Settings changes apply to subsequent submissions; disabled channels
        # are not sent.
        updated = await _put_notifications(
            client,
            session_id,
            {
                "webhooks": [
                    {
                        "url": "https://hooks.example.com/new",
                        "enabled": False,
                    },
                ],
                "email": {
                    "enabled": True,
                    "recipients": ["new@example.com"],
                },
                "telegram": {
                    "enabled": False,
                    "chat_ids": ["123456"],
                },
            },
        )
        assert updated.status_code == 200, updated.text
        webhook.requests.clear()
        email.calls.clear()
        telegram.requests.clear()
        second = await _post_data(
            client,
            session_id,
            data={"marker": "SECOND_SUBMISSION_140"},
        )
        assert second.status_code == 201
        await engine.drain(timeout_seconds=2.0)
        assert webhook.requests == []
        assert telegram.requests == []
        assert [str(call[0]["To"]) for call in email.calls] == [
            "new@example.com",
        ]

        # Delivery logs contain only sanitized summaries, never markers/PII.
        for marker in (
            DATA_MARKER,
            WEBHOOK_QUERY_MARKER,
            SMTP_PASSWORD_MARKER,
            TG_TOKEN_MARKER,
            "owner@example.com",
            "second@example.com",
            "new@example.com",
            "123456",
            "-987654321",
            SESSION_TITLE,
        ):
            assert marker not in caplog.text
        assert "channel=webhook attempt=1 outcome=success" in caplog.text
        assert "channel=email attempt=1 outcome=success" in caplog.text
        assert "channel=telegram attempt=1 outcome=success" in caplog.text


async def test_public_post_201_not_blocked_by_settings_load_or_slow_delivery(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """201 returns promptly while background settings read/delivery is blocked."""
    _enable_all_channels(monkeypatch)
    async with feature_client() as (app, client, _publish):
        engine, _sleeps, webhook, _email, _telegram = _install_fakes(app)
        session_id = await _create_session(client)
        put = await _put_notifications(
            client,
            session_id,
            {
                "webhooks": [
                    {
                        "url": "https://hooks.example.com/slow",
                        "enabled": True,
                    },
                ],
                "email": {"enabled": False, "recipients": []},
                "telegram": {"enabled": False, "chat_ids": []},
            },
        )
        assert put.status_code == 200, put.text

        original_load = engine.load_snapshot
        load_started = asyncio.Event()
        release_load = asyncio.Event()

        async def _blocked_load(session_id_arg: str) -> Any:
            load_started.set()
            await release_load.wait()
            return await original_load(session_id_arg)

        monkeypatch.setattr(engine, "load_snapshot", _blocked_load)
        started = time.monotonic()
        response = await _post_data(
            client,
            session_id,
            data={"marker": "BLOCKED_LOAD_140"},
        )
        elapsed = time.monotonic() - started
        assert response.status_code == 201
        assert elapsed < 1.0
        body = response.json()
        assert set(body) == {"ok", "id", "collection", "submitted_at"}
        assert "BLOCKED_LOAD_140" not in response.text
        assert webhook.requests == []
        await asyncio.wait_for(load_started.wait(), timeout=1.0)
        # Record is already persisted even though background delivery waits.
        stored = await client.get(f"/api/sessions/{session_id}/data")
        assert stored.status_code == 200
        assert stored.json()["total_records"] == 1
        assert stored.json()["records"][0]["data"] == {
            "marker": "BLOCKED_LOAD_140",
        }
        release_load.set()
        await engine.drain(timeout_seconds=2.0)
        assert len(webhook.requests) == 1
        assert json.loads(webhook.requests[0].body.decode())["record"]["data"] == {
            "marker": "BLOCKED_LOAD_140"
        }

        # Slow delivery after settings load also does not delay 201.
        monkeypatch.setattr(engine, "load_snapshot", original_load)
        delivery_started = asyncio.Event()
        release_delivery = asyncio.Event()

        slow_calls: list[WebhookHttpRequest] = []

        async def _slow_sender_recording(
            request: WebhookHttpRequest,
        ) -> int:
            slow_calls.append(request)
            delivery_started.set()
            await release_delivery.wait()
            return 200

        engine.send_webhook_http = _slow_sender_recording
        started = time.monotonic()
        second = await _post_data(
            client,
            session_id,
            data={"marker": "SLOW_DELIVERY_140"},
        )
        elapsed = time.monotonic() - started
        assert second.status_code == 201
        assert elapsed < 1.0
        assert set(second.json()) == {"ok", "id", "collection", "submitted_at"}
        await asyncio.wait_for(delivery_started.wait(), timeout=1.0)
        stored_second = await client.get(f"/api/sessions/{session_id}/data")
        assert stored_second.json()["total_records"] == 2
        release_delivery.set()
        await engine.drain(timeout_seconds=2.0)
        assert len(slow_calls) == 1


async def test_failed_public_posts_and_deletion_trigger_no_notifications(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """Validation/rate-limit/quota/404/deletion failures trigger no delivery."""
    _enable_all_channels(monkeypatch)
    async with feature_client() as (app, client, _publish):
        engine, _sleeps, webhook, email, telegram = _install_fakes(app)
        session_id = await _create_session(client)
        put = await _put_notifications(
            client,
            session_id,
            _all_channel_payload(),
        )
        assert put.status_code == 200

        failures: list[Any] = [
            await _post_data(
                client,
                session_id,
                collection="Bad",
                data={"marker": "BAD_COLLECTION_140"},
            ),
            await _post_data(
                client,
                session_id,
                raw=b'{"marker":"BAD_JSON_140",',
            ),
            await _post_data(
                client,
                session_id,
                raw=b'{"marker":"BAD_TYPE_140"}',
                content_type="text/plain",
            ),
            await _post_data(
                client,
                session_id,
                raw=b'{"big":"' + b"x" * 17000 + b'"}',
            ),
            await _post_data(
                client,
                str(uuid.uuid4()),
                data={"marker": "UNKNOWN_140"},
            ),
            await _post_data(
                client,
                session_id,
                raw=b'{"a":1}',
                content_type=None,
            ),
        ]
        assert [response.status_code for response in failures] == [
            400,
            400,
            400,
            413,
            404,
            400,
        ]
        await engine.drain(timeout_seconds=0.2)
        assert webhook.requests == []
        assert email.calls == []
        assert telegram.requests == []

        # Deletion status: public POST 404; GET still works; PUT 409.
        async with app.state.db_session_factory() as db:
            row = await db.get(Session, uuid.UUID(session_id))
            assert row is not None
            row.status = SessionStatus.DELETE_READY
            await db.commit()
        deleting = await _post_data(
            client,
            session_id,
            data={"marker": "DELETING_140"},
        )
        assert deleting.status_code == 404
        assert deleting.json()["error"]["code"] == "session_not_found"
        await engine.drain(timeout_seconds=0.2)
        assert webhook.requests == []
        assert email.calls == []
        assert telegram.requests == []
        got = await client.get(f"/api/sessions/{session_id}/notifications")
        assert got.status_code == 200
        assert got.json()["webhooks"][0]["enabled"] is True
        rejected = await _put_notifications(
            client,
            session_id,
            _all_channel_payload(),
        )
        assert rejected.status_code == 409
        assert rejected.json()["error"]["code"] == "session_deleting"

        # Quota failure (413 storage_quota_exceeded) triggers no notifications.
        quota_session = await _create_session(client)
        assert (
            await _put_notifications(
                client,
                quota_session,
                _all_channel_payload(),
            )
        ).status_code == 200
        monkeypatch.setattr(
            session_data_storage,
            "COLLECTION_MAX_RECORDS",
            0,
        )
        quota = await _post_data(
            client,
            quota_session,
            data={"marker": "QUOTA_140"},
        )
        assert quota.status_code == 413
        assert quota.json()["error"]["code"] == "storage_quota_exceeded"
        await engine.drain(timeout_seconds=0.2)
        assert webhook.requests == []
        assert email.calls == []
        assert telegram.requests == []
        monkeypatch.setattr(
            session_data_storage,
            "COLLECTION_MAX_RECORDS",
            1000,
        )

        # Rate-limit failure (429) triggers no notifications.
        rate_session = await _create_session(client)
        assert (
            await _put_notifications(
                client,
                rate_session,
                _all_channel_payload(),
            )
        ).status_code == 200
        monkeypatch.setattr(settings, "data_rate_limit_per_minute", 1)
        first = await _post_data(
            client,
            rate_session,
            data={"marker": "FIRST_140"},
        )
        assert first.status_code == 201
        await engine.drain(timeout_seconds=2.0)
        assert len(webhook.requests) == 1
        assert len(email.calls) == 2
        assert len(telegram.requests) == 2
        webhook.requests.clear()
        email.calls.clear()
        telegram.requests.clear()
        limited = await _post_data(
            client,
            rate_session,
            data={"marker": "LIMITED_140"},
        )
        assert limited.status_code == 429
        assert limited.headers.get("cache-control") == "no-store"
        assert limited.headers.get("retry-after") is not None
        await engine.drain(timeout_seconds=0.2)
        assert webhook.requests == []
        assert email.calls == []
        assert telegram.requests == []
        stored = await client.get(f"/api/sessions/{rate_session}/data")
        assert stored.json()["total_records"] == 1


async def test_delivery_failures_isolated_and_logs_have_no_pii(
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Failures isolate per target with bounded retries and sanitized logs."""
    _enable_all_channels(monkeypatch)

    def _webhook_result(request: WebhookHttpRequest) -> int:
        if "/fail" in request.request_target:
            return 500
        if "/timeout" in request.request_target:
            raise TimeoutError
        return 200

    async def _email_result(message: Any, config: EmailSmtpConfig) -> None:
        del config
        if str(message["To"]) == "bad@example.com":
            raise ConnectionError("EMAIL_EXCEPTION_SECRET_140")

    def _telegram_result(
        request: TelegramHttpRequest,
    ) -> TelegramHttpResponse:
        chat_id = json.loads(request.body.decode())["chat_id"]
        if chat_id == "11111":
            return TelegramHttpResponse(500, b"error")
        return TelegramHttpResponse(200, b'{"ok":true}')

    webhook = WebhookRecorder(_webhook_result)
    email = EmailRecorder(_email_result)
    telegram = TelegramRecorder(_telegram_result)
    caplog.set_level(logging.DEBUG)
    async with feature_client() as (app, client, _publish):
        engine, sleeps, _, _, _ = _install_fakes(
            app,
            webhook=webhook,
            email=email,
            telegram=telegram,
        )
        session_id = await _create_session(client, title="TITLE_SECRET_140")
        payload = {
            "webhooks": [
                {
                    "url": "https://hooks.example.com/ok?token=Q_SECRET_OK",
                    "enabled": True,
                },
                {
                    "url": "https://hooks.example.com/fail?token=Q_SECRET_FAIL",
                    "enabled": True,
                },
                {
                    "url": ("https://hooks.example.com/timeout?token=Q_SECRET_TIMEOUT"),
                    "enabled": True,
                },
            ],
            "email": {
                "enabled": True,
                "recipients": ["good@example.com", "bad@example.com"],
            },
            "telegram": {
                "enabled": True,
                "chat_ids": ["22222", "11111"],
            },
        }
        put = await _put_notifications(client, session_id, payload)
        assert put.status_code == 200, put.text
        response = await _post_data(
            client,
            session_id,
            data={"marker": "BODY_SECRET_140"},
        )
        assert response.status_code == 201
        await engine.drain(timeout_seconds=2.0)

        targets = [request.request_target for request in webhook.requests]
        assert sum(url.startswith("/ok") for url in targets) == 1
        assert sum(url.startswith("/fail") for url in targets) == 3
        assert sum(url.startswith("/timeout") for url in targets) == 3

        email_recipients = [str(call[0]["To"]) for call in email.calls]
        assert email_recipients.count("good@example.com") == 1
        assert email_recipients.count("bad@example.com") == 3

        telegram_chats = [
            json.loads(request.body.decode())["chat_id"]
            for request in telegram.requests
        ]
        assert telegram_chats.count("22222") == 1
        assert telegram_chats.count("11111") == 3

        # 4 failing units * 2 backoff waits each = 8 sleeps (0.5 then 2.0).
        assert sorted(sleeps) == [0.5, 0.5, 0.5, 0.5, 2.0, 2.0, 2.0, 2.0]

        forbidden_markers = (
            "BODY_SECRET_140",
            "TITLE_SECRET_140",
            "good@example.com",
            "bad@example.com",
            "22222",
            "11111",
            TG_TOKEN_MARKER,
            SMTP_PASSWORD_MARKER,
            "smtp-user",
            "Q_SECRET_OK",
            "Q_SECRET_FAIL",
            "Q_SECRET_TIMEOUT",
            "EMAIL_EXCEPTION_SECRET_140",
            "hooks.example.com",
        )
        for marker in forbidden_markers:
            assert marker not in caplog.text
        assert "channel=webhook" in caplog.text
        assert "channel=email" in caplog.text
        assert "channel=telegram" in caplog.text
        assert "outcome=timeout" in caplog.text

        stored = await client.get(f"/api/sessions/{session_id}/data")
        assert stored.status_code == 200
        assert stored.json()["total_records"] == 1


async def test_scheduling_failure_never_breaks_public_201(
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Scheduling failure/missing engine still returns unchanged 201 and stores."""
    _enable_all_channels(monkeypatch)
    caplog.set_level(logging.DEBUG)
    async with feature_client() as (app, client, _publish):
        engine, _sleeps, _webhook, _email, _telegram = _install_fakes(app)
        session_id = await _create_session(client)
        put = await _put_notifications(
            client,
            session_id,
            _all_channel_payload(),
        )
        assert put.status_code == 200

        original_schedule = engine.schedule

        def _failing_schedule(event: NotificationEvent) -> None:
            del event
            raise RuntimeError("SCHEDULE_EXCEPTION_SECRET_140")

        monkeypatch.setattr(engine, "schedule", _failing_schedule)
        response = await _post_data(
            client,
            session_id,
            data={"marker": "AFTER_SCHEDULE_FAILURE_140"},
        )
        assert response.status_code == 201
        assert set(response.json()) == {"ok", "id", "collection", "submitted_at"}
        assert response.headers.get("cache-control") == "no-store"
        assert "SCHEDULE_EXCEPTION_SECRET_140" not in response.text
        assert "SCHEDULE_EXCEPTION_SECRET_140" not in caplog.text
        assert "event=notification_schedule_failed" in caplog.text
        stored = await client.get(f"/api/sessions/{session_id}/data")
        assert stored.json()["total_records"] == 1
        assert stored.json()["records"][0]["data"] == {
            "marker": "AFTER_SCHEDULE_FAILURE_140",
        }

        # Missing delivery engine is also safe and leaves 201 unchanged.
        monkeypatch.setattr(engine, "schedule", original_schedule)
        original_engine = app.state.notification_delivery
        app.state.notification_delivery = None
        missing = await _post_data(
            client,
            session_id,
            data={"marker": "AFTER_ENGINE_MISSING_140"},
        )
        assert missing.status_code == 201
        assert set(missing.json()) == {
            "ok",
            "id",
            "collection",
            "submitted_at",
        }
        app.state.notification_delivery = original_engine
        stored_again = await client.get(f"/api/sessions/{session_id}/data")
        assert stored_again.json()["total_records"] == 2


async def test_lifespan_shutdown_cancels_pending_notification_tasks(
    monkeypatch: MonkeyPatch,
) -> None:
    """Shutdown drains/cancels stuck notification tasks without warnings."""
    monkeypatch.setattr(
        notification_delivery,
        "NOTIFICATION_SHUTDOWN_DRAIN_TIMEOUT_SECONDS",
        0.05,
    )
    app, publish_client = await make_feature_app()
    engine: NotificationDeliveryEngine = app.state.notification_delivery
    started = asyncio.Event()
    gate = asyncio.Event()

    async def _stuck(_request: WebhookHttpRequest) -> int:
        started.set()
        await gate.wait()
        return 200

    engine.resolver = lambda host: ["93.184.216.34"]
    engine.send_webhook_http = _stuck
    event = NotificationEvent(
        session_id=str(uuid.uuid4()),
        session_title="Shutdown",
        collection="submissions",
        record_id=str(uuid.uuid4()),
        submitted_at="2026-12-20T12:00:00Z",
        data={"marker": "SHUTDOWN_140"},
    )
    started_at = time.monotonic()
    async with lifespan_setup(app):
        task = asyncio.create_task(
            engine.run_unit(
                "webhook",
                "https://hooks.example.com/shutdown",
                event,
            ),
        )
        engine.track_task(task)
        await asyncio.wait_for(started.wait(), timeout=1.0)
    elapsed = time.monotonic() - started_at
    assert elapsed < 1.5
    assert task.cancelled() or task.done()
    assert engine.pending_task_count == 0
    assert publish_client is not None
    assert isinstance(app, FastAPI)


async def test_direct_empty_enabled_lists_trigger_no_delivery(
    monkeypatch: MonkeyPatch,
) -> None:
    """Corrupt/directly enabled channels with empty target lists send nothing."""
    _enable_all_channels(monkeypatch)
    async with feature_client() as (app, client, _publish):
        engine, _sleeps, webhook, email, telegram = _install_fakes(app)
        session_id = await _create_session(client)
        async with app.state.db_session_factory() as db:
            db.add(
                SessionNotificationSettings(
                    session_id=uuid.UUID(session_id),
                    webhooks=[],
                    email_enabled=True,
                    email_recipients=[],
                    telegram_enabled=True,
                    telegram_chat_ids=[],
                ),
            )
            await db.commit()
        response = await _post_data(
            client,
            session_id,
            data={"marker": "EMPTY_LISTS_140"},
        )
        assert response.status_code == 201
        await engine.drain(timeout_seconds=2.0)
        assert webhook.requests == []
        assert email.calls == []
        assert telegram.requests == []
