"""End-to-end API, concurrency, SMTP, CAS, and startup recovery tests (issue #232)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import smtplib
import uuid
from collections.abc import AsyncGenerator
from datetime import timedelta
from email.message import EmailMessage
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch
from redis.asyncio import ConnectionPool
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from atoms_backend.db.models.user_model import (
    EmailDeliveryStatus,
    InviteCode,
    InviteRequest,
    InviteRequestStatus,
    User,
)
from atoms_backend.services import auth as auth_service
from atoms_backend.services import email as email_service
from atoms_backend.services.email import (
    SMTP_AUTH_ERROR,
    SMTP_INTERRUPTED_ERROR,
    SMTP_NOT_CONFIGURED_ERROR,
    SMTP_REFUSED_ERROR,
    SMTP_RESTART_INTERRUPTED_ERROR,
    SMTP_TIMEOUT_ERROR,
    EmailSmtpConfig,
    SmtpDeliveryRefusedError,
)
from atoms_backend.services.invite_requests import (
    approve_admin_invite_request,
    reconcile_stale_invite_emails_on_startup,
)
from atoms_backend.settings import settings
from atoms_backend.time_utils import utc_now
from atoms_backend.web.application import get_app
from tests.auth_helpers import (
    TestAuthAccount,
    authenticate_client,
    clear_auth_redis_keys,
    mint_session_for_user,
)


def _anon_client(app: FastAPI) -> AsyncClient:
    return AsyncClient(
        transport=ASGITransport(app),
        base_url="http://test",
        timeout=5.0,
    )


def _configure_smtp(monkeypatch: MonkeyPatch, *, enabled: bool = True) -> None:
    if enabled:
        monkeypatch.setattr(settings, "smtp_host", "smtpdm.aliyun.com")
        monkeypatch.setattr(settings, "smtp_port", 80)
        monkeypatch.setattr(settings, "smtp_username", "no-reply@mail.treezh.com")
        monkeypatch.setattr(settings, "smtp_password", "super-secret-smtp-password")
        monkeypatch.setattr(settings, "smtp_from", "no-reply@mail.treezh.com")
        monkeypatch.setattr(settings, "smtp_starttls", True)
    else:
        monkeypatch.setattr(settings, "smtp_host", "")
        monkeypatch.setattr(settings, "smtp_port", 587)
        monkeypatch.setattr(settings, "smtp_username", "")
        monkeypatch.setattr(settings, "smtp_password", "")
        monkeypatch.setattr(settings, "smtp_from", "")
        monkeypatch.setattr(settings, "smtp_starttls", True)


@pytest.fixture(autouse=True)
def _reset_invite_request_settings(monkeypatch: MonkeyPatch) -> None:
    """Keep registration mode, pending cap, public origin, and SMTP deterministic."""
    monkeypatch.setattr(settings, "registration_mode", "invite_only")
    monkeypatch.setattr(settings, "max_pending_invite_requests", 200)
    monkeypatch.setattr(settings, "public_origin", "https://aether.treezh.com")
    monkeypatch.setattr(settings, "trusted_proxy_cidrs", "")
    _configure_smtp(monkeypatch, enabled=False)


@pytest.fixture
async def real_db_app(
    _engine: AsyncEngine,
    test_redis_pool: ConnectionPool,
) -> AsyncGenerator[tuple[FastAPI, async_sessionmaker[AsyncSession]], None]:
    """App backed by real async_sessionmaker for true concurrent/multi-tx tests."""
    factory = async_sessionmaker(_engine, expire_on_commit=False)
    app = get_app()
    app.state.db_session_factory = factory
    app.state.redis_pool = test_redis_pool
    try:
        yield app, factory
    finally:
        async with factory() as db:
            await db.execute(delete(InviteRequest))
            await db.execute(delete(InviteCode))
            await db.execute(
                delete(User).where(User.username.like("req_test_%")),
            )
            await db.commit()
        clear_auth_redis_keys()


async def test_public_invite_request_submission_validation_honeypot_and_dedup(  # noqa: PLR0915
    fastapi_app: FastAPI,
    dbsession: AsyncSession,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Public invite-request POST validates, drops honeypot, deduplicates, 0 emails."""
    caplog.set_level(logging.DEBUG)
    _configure_smtp(monkeypatch, enabled=True)
    smtp_calls: list[EmailMessage] = []

    def _forbidden_smtp(
        message: EmailMessage,
        config: EmailSmtpConfig,
        timeout: float,
    ) -> None:
        del config, timeout
        smtp_calls.append(message)
        raise AssertionError("Public invite submission must NEVER send SMTP email")

    monkeypatch.setattr(email_service, "smtp_send_blocking", _forbidden_smtp)

    async with _anon_client(fastapi_app) as anon:
        # 1. Mode disabled -> 403 BEFORE rate limit or body parsing.
        monkeypatch.setattr(settings, "registration_mode", "disabled")
        r_disabled = await anon.post("/api/auth/invite-requests", content=b"not-json")
        assert r_disabled.status_code == 403
        assert r_disabled.json()["error"]["code"] == "registration_disabled"
        assert r_disabled.headers["cache-control"] == "no-store"
        assert r_disabled.headers["x-content-type-options"] == "nosniff"
        monkeypatch.setattr(settings, "registration_mode", "invite_only")

        # 2. Validation errors (400 invalid_request).
        # Use distinct client IPs via trusted proxy to avoid hitting 3/hr limit.
        monkeypatch.setattr(settings, "trusted_proxy_cidrs", "127.0.0.1/32")
        bad_payloads: list[tuple[dict[str, str], bytes]] = [
            ({"content-type": "text/plain"}, b"{}"),
            ({"content-type": "application/json"}, b"[]"),
            (
                {"content-type": "application/json"},
                b'{"applicant_name":"A","applicant_name":"B","email":"a@b.com","reason":"hi"}',
            ),
            (
                {"content-type": "application/json"},
                b'{"applicant_name":"   ","email":"a@b.com","reason":"hi"}',
            ),
            (
                {"content-type": "application/json"},
                b'{"applicant_name":"Ada\\r\\nBcc:x","email":"a@b.com","reason":"hi"}',
            ),
            (
                {"content-type": "application/json"},
                b'{"applicant_name":"Ada","email":"not-an-email","reason":"hi"}',
            ),
            (
                {"content-type": "application/json"},
                b'{"applicant_name":"Ada","email":"a@b.com\\r\\n","reason":"hi"}',
            ),
            (
                {"content-type": "application/json"},
                b'{"applicant_name":"Ada","email":"a@b.com","reason":"   "}',
            ),
            (
                {"content-type": "application/json"},
                b'{"applicant_name":"Ada","email":"a@b.com","reason":"bad\\u0000nul"}',
            ),
            (
                {"content-type": "application/json"},
                b'{"applicant_name":"Ada","email":"a@b.com","reason":"ok","website":123}',
            ),
        ]
        for idx, (hdrs, body) in enumerate(bad_payloads):
            res = await anon.post(
                "/api/auth/invite-requests",
                headers={**hdrs, "X-Real-IP": f"198.51.100.{idx + 1}"},
                content=body,
            )
            assert res.status_code == 400, (idx, res.status_code, res.text)
            assert res.json()["error"]["code"] == "invalid_request"
            assert res.headers["cache-control"] == "no-store"
            assert res.headers["x-content-type-options"] == "nosniff"

        # 3. Honeypot drop -> neutral 201, 0 DB rows, 0 emails.
        r_hp = await anon.post(
            "/api/auth/invite-requests",
            headers={"X-Real-IP": "198.51.100.50"},
            json={
                "applicant_name": "Spam Bot",
                "email": "spam@example.com",
                "reason": "Buy now",
                "website": "https://spam.example",
            },
        )
        assert r_hp.status_code == 201
        assert r_hp.json() == {"status": "submitted"}
        assert r_hp.headers["cache-control"] == "no-store"
        assert await dbsession.scalar(select(func.count(InviteRequest.id))) == 0

        # 4. Valid submission with CRLF in reason (normalized) and uppercase email.
        r_ok = await anon.post(
            "/api/auth/invite-requests",
            headers={"X-Real-IP": "198.51.100.51"},
            json={
                "applicant_name": "  Ada Lovelace  ",
                "email": "  ADA@EXAMPLE.COM  ",
                "reason": "Line 1\r\nLine 2\twith tab",
                "website": "",
                "ignored_extra": "ok",
            },
        )
        assert r_ok.status_code == 201
        assert r_ok.json() == {"status": "submitted"}
        assert r_ok.headers["cache-control"] == "no-store"
        assert r_ok.headers["x-content-type-options"] == "nosniff"

        rows = (await dbsession.scalars(select(InviteRequest))).all()
        assert len(rows) == 1
        assert rows[0].applicant_name == "Ada Lovelace"
        assert rows[0].email == "ada@example.com"
        assert rows[0].reason == "Line 1\nLine 2\twith tab"
        assert rows[0].status == "pending"
        assert rows[0].email_delivery_status == "not_sent"

        # 5. Case-insensitive duplicate pending email -> neutral 201, still 1 row.
        r_dup = await anon.post(
            "/api/auth/invite-requests",
            headers={"X-Real-IP": "198.51.100.52"},
            json={
                "applicant_name": "Ada Second",
                "email": "Ada@Example.com",
                "reason": "Second submit while pending",
            },
        )
        assert r_dup.status_code == 201
        assert r_dup.json() == {"status": "submitted"}
        assert await dbsession.scalar(select(func.count(InviteRequest.id))) == 1

        # 6. Global pending cap checked BEFORE per-email dedup (no oracle).
        monkeypatch.setattr(settings, "max_pending_invite_requests", 1)
        # Even for the ALREADY-PENDING email, returns 503 invite_request_queue_full!
        r_full_existing = await anon.post(
            "/api/auth/invite-requests",
            headers={"X-Real-IP": "198.51.100.53"},
            json={
                "applicant_name": "Ada Lovelace",
                "email": "ada@example.com",
                "reason": "Checking queue full before dedup",
            },
        )
        assert r_full_existing.status_code == 503
        assert r_full_existing.json()["error"]["code"] == "invite_request_queue_full"
        r_full_new = await anon.post(
            "/api/auth/invite-requests",
            headers={"X-Real-IP": "198.51.100.54"},
            json={
                "applicant_name": "Grace Hopper",
                "email": "grace@example.com",
                "reason": "New applicant while full",
            },
        )
        assert r_full_new.status_code == 503
        assert r_full_new.json()["error"]["code"] == "invite_request_queue_full"

        # 7. Zero SMTP calls and zero PII in logs.
        assert smtp_calls == []
        log_blob = "\n".join(rec.getMessage() for rec in caplog.records)
        assert "Ada Lovelace" not in log_blob
        assert "ada@example.com" not in log_blob
        assert "Line 1" not in log_blob


async def test_public_invite_request_rate_limit_dual_window_and_fail_closed(
    fastapi_app: FastAPI,
    dbsession: AsyncSession,
    monkeypatch: MonkeyPatch,
) -> None:
    """Per-IP 3/hr and 5/day Lua limiter runs before DB and fails closed 503."""
    monkeypatch.setattr(settings, "trusted_proxy_cidrs", "127.0.0.1/32")
    base_time = 1_800_000_000.0
    monkeypatch.setattr(auth_service, "_now", lambda: base_time)

    async with _anon_client(fastapi_app) as anon:
        # 3 requests within hour 0 succeed; 4th -> 429 rate_limited + Retry-After.
        for i in range(3):
            res = await anon.post(
                "/api/auth/invite-requests",
                headers={"X-Real-IP": "203.0.113.10"},
                json={
                    "applicant_name": f"User {i}",
                    "email": f"u{i}@example.com",
                    "reason": "Testing hourly cap",
                },
            )
            assert res.status_code == 201
        r_4th = await anon.post(
            "/api/auth/invite-requests",
            headers={"X-Real-IP": "203.0.113.10"},
            json={
                "applicant_name": "Blocked User",
                "email": "blocked@example.com",
                "reason": "Should be rate limited before DB",
            },
        )
        assert r_4th.status_code == 429
        assert r_4th.json()["error"]["code"] == "rate_limited"
        assert int(r_4th.headers["retry-after"]) >= 1
        assert await dbsession.scalar(select(func.count(InviteRequest.id))) == 3

        # Advance 1 hour (same 24h day window): hour-0 had 4 attempts counted
        # against the daily bucket (3 succeeded + 1 hourly-blocked), so 1 more
        # attempt succeeds (5th in day) and the 6th daily attempt -> 429!
        monkeypatch.setattr(auth_service, "_now", lambda: base_time + 3600.0)
        res_5th = await anon.post(
            "/api/auth/invite-requests",
            headers={"X-Real-IP": "203.0.113.10"},
            json={
                "applicant_name": "User 4",
                "email": "u4@example.com",
                "reason": "Testing daily cap",
            },
        )
        assert res_5th.status_code == 201
        r_6th = await anon.post(
            "/api/auth/invite-requests",
            headers={"X-Real-IP": "203.0.113.10"},
            json={
                "applicant_name": "Day Blocked",
                "email": "dayblocked@example.com",
                "reason": "Exceeds 5/day",
            },
        )
        assert r_6th.status_code == 429
        assert r_6th.json()["error"]["code"] == "rate_limited"
        assert int(r_6th.headers["retry-after"]) > 3600

        # Fail closed 503 when Redis is unavailable.
        async def _broken_limiter(
            pool: ConnectionPool,
            *,
            client_ip: str,
        ) -> Any:
            del pool, client_ip
            raise auth_service.AuthStoreUnavailableError("redis down")

        monkeypatch.setattr(
            "atoms_backend.web.api.auth.views.check_auth_invite_request_rate_limit",
            _broken_limiter,
        )
        r_503 = await anon.post(
            "/api/auth/invite-requests",
            headers={"X-Real-IP": "203.0.113.99"},
            json={
                "applicant_name": "Fail Closed",
                "email": "fail@example.com",
                "reason": "Redis down",
            },
        )
        assert r_503.status_code == 503
        assert r_503.json()["error"]["code"] == "service_unavailable"


async def test_concurrent_duplicate_public_submissions_produce_one_row(
    real_db_app: tuple[FastAPI, async_sessionmaker[AsyncSession]],
    monkeypatch: MonkeyPatch,
) -> None:
    """Concurrent duplicate pending submissions both return 201 and insert 1 row."""
    app, factory = real_db_app
    monkeypatch.setattr(settings, "trusted_proxy_cidrs", "127.0.0.1/32")

    async with _anon_client(app) as anon:
        results = await asyncio.gather(
            anon.post(
                "/api/auth/invite-requests",
                headers={"X-Real-IP": "198.51.100.201"},
                json={
                    "applicant_name": "Concurrent Ada 1",
                    "email": "race-ada@example.com",
                    "reason": "First concurrent submit",
                },
            ),
            anon.post(
                "/api/auth/invite-requests",
                headers={"X-Real-IP": "198.51.100.202"},
                json={
                    "applicant_name": "Concurrent Ada 2",
                    "email": "RACE-ADA@EXAMPLE.COM",
                    "reason": "Second concurrent submit",
                },
            ),
        )
    assert [r.status_code for r in results] == [201, 201]
    assert [r.json() for r in results] == [
        {"status": "submitted"},
        {"status": "submitted"},
    ]
    async with factory() as db:
        count = await db.scalar(
            select(func.count(InviteRequest.id)).where(
                InviteRequest.email == "race-ada@example.com",
            ),
        )
    assert count == 1


async def test_admin_invite_requests_rbac_and_list_ordering(  # noqa: PLR0917
    fastapi_app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    dbsession: AsyncSession,
    admin_test_account: TestAuthAccount,
    monkeypatch: MonkeyPatch,
) -> None:
    """RBAC 401->403 runs before parsing; list ordering and counts match contract."""
    # 1. Unauthenticated -> 401 on all 5 admin endpoints.
    async with _anon_client(fastapi_app) as anon:
        for method, path in (
            ("GET", "/api/admin/invite-requests"),
            ("POST", "/api/admin/invite-requests/not-a-uuid/approve"),
            ("POST", "/api/admin/invite-requests/not-a-uuid/resend"),
            ("POST", "/api/admin/invite-requests/not-a-uuid/reject"),
            ("DELETE", "/api/admin/invite-requests/not-a-uuid"),
        ):
            r = await anon.request(method, path)
            assert r.status_code == 401
            assert r.json()["error"]["code"] == "not_authenticated"
            assert r.headers["cache-control"] == "no-store"
            assert r.headers["x-content-type-options"] == "nosniff"

    # 2. Standard user -> 403 BEFORE invalid query/UUID/body parsing.
    for method, path, body in (
        ("GET", "/api/admin/invite-requests?status=bogus", None),
        ("POST", "/api/admin/invite-requests/not-a-uuid/approve", b"not-json"),
        ("POST", "/api/admin/invite-requests/not-a-uuid/resend", b"not-json"),
        ("POST", "/api/admin/invite-requests/not-a-uuid/reject", b"not-json"),
        ("DELETE", "/api/admin/invite-requests/not-a-uuid", None),
    ):
        r = await client.request(method, path, content=body)
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "forbidden"
        assert r.headers["cache-control"] == "no-store"
        assert r.headers["x-content-type-options"] == "nosniff"

    # 3. Admin invalid status query & invalid UUID.
    r_bad_status = await admin_client.get("/api/admin/invite-requests?status=bogus")
    assert r_bad_status.status_code == 400
    assert r_bad_status.json()["error"]["code"] == "invalid_request"

    r_bad_uuid = await admin_client.post(
        "/api/admin/invite-requests/not-a-uuid/approve",
    )
    assert r_bad_uuid.status_code == 404
    assert r_bad_uuid.json()["error"]["code"] == "invite_request_not_found"

    # 4. Seed pending, approved, rejected requests to verify deterministic ordering,
    # pending_count independent of status filter, and smtp_configured flag.
    now = utc_now()
    r_rej = InviteRequest(
        id=uuid.uuid4(),
        applicant_name="Rejected User",
        email="rej@example.com",
        reason="Rejected",
        status=InviteRequestStatus.REJECTED.value,
        reviewed_by=admin_test_account.id,
        reviewed_at=now,
        created_at=now,
        updated_at=now,
    )
    r_app = InviteRequest(
        id=uuid.uuid4(),
        applicant_name="Approved User",
        email="app@example.com",
        reason="Approved",
        status=InviteRequestStatus.APPROVED.value,
        reviewed_by=admin_test_account.id,
        reviewed_at=now,
        created_at=now - timedelta(minutes=5),
        updated_at=now,
    )
    r_pend_old = InviteRequest(
        id=uuid.uuid4(),
        applicant_name="Pending Old",
        email="p1@example.com",
        reason="Pending 1",
        status=InviteRequestStatus.PENDING.value,
        created_at=now - timedelta(minutes=20),
        updated_at=now - timedelta(minutes=20),
    )
    r_pend_new = InviteRequest(
        id=uuid.uuid4(),
        applicant_name="Pending New",
        email="p2@example.com",
        reason="Pending 2",
        status=InviteRequestStatus.PENDING.value,
        created_at=now - timedelta(minutes=10),
        updated_at=now - timedelta(minutes=10),
    )
    dbsession.add_all([r_rej, r_app, r_pend_old, r_pend_new])
    await dbsession.flush()

    _configure_smtp(monkeypatch, enabled=False)
    res_all = await admin_client.get("/api/admin/invite-requests")
    assert res_all.status_code == 200
    body_all = res_all.json()
    assert body_all["total"] == 4
    assert body_all["pending_count"] == 2
    assert body_all["smtp_configured"] is False
    assert [item["email"] for item in body_all["requests"]] == [
        "p2@example.com",
        "p1@example.com",
        "app@example.com",
        "rej@example.com",
    ]

    _configure_smtp(monkeypatch, enabled=True)
    res_rej = await admin_client.get("/api/admin/invite-requests?status=rejected")
    assert res_rej.status_code == 200
    body_rej = res_rej.json()
    assert body_rej["total"] == 1
    assert body_rej["pending_count"] == 2
    assert body_rej["smtp_configured"] is True
    assert (
        body_rej["requests"][0]["reviewed_by_username"] == admin_test_account.username
    )


async def test_admin_approve_resend_reject_delete_full_lifecycle(  # noqa: PLR0915
    fastapi_app: FastAPI,
    admin_client: AsyncClient,
    dbsession: AsyncSession,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Full lifecycle: approve (SMTP ok/fail/unconf/skip), resend, reject, delete."""
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(settings, "trusted_proxy_cidrs", "127.0.0.1/32")
    sent_emails: list[EmailMessage] = []

    async def _recording_sender(
        message: EmailMessage,
        config: EmailSmtpConfig,
        timeout: float,
    ) -> None:
        del config, timeout
        sent_emails.append(message)

    fastapi_app.state.invite_email_sender = _recording_sender

    async with _anon_client(fastapi_app) as anon:
        # Submit 4 requests.
        for idx, email_addr in enumerate(
            (
                "alice@example.com",
                "bob@example.com",
                "carol@example.com",
                "dave@example.com",
            ),
        ):
            r = await anon.post(
                "/api/auth/invite-requests",
                headers={"X-Real-IP": f"198.51.100.{idx + 10}"},
                json={
                    "applicant_name": f"Applicant {idx}",
                    "email": email_addr,
                    "reason": f"Reason {idx}",
                },
            )
            assert r.status_code == 201

    listing = (await admin_client.get("/api/admin/invite-requests")).json()
    by_email = {row["email"]: row for row in listing["requests"]}

    # 1. Approve Alice with SMTP configured + 260-char admin_note + unlimited tokens.
    _configure_smtp(monkeypatch, enabled=True)
    long_note = "N" * 260
    r_alice = await admin_client.post(
        f"/api/admin/invite-requests/{by_email['alice@example.com']['id']}/approve",
        json={
            "max_retained_sessions": 5,
            "max_total_tokens": None,
            "expires_in_days": None,
            "admin_note": long_note,
            "send_email": True,
        },
    )
    assert r_alice.status_code == 200
    alice_data = r_alice.json()
    assert alice_data["email_sent"] is True
    assert alice_data["email_error"] is None
    assert alice_data["request"]["status"] == "approved"
    assert alice_data["request"]["admin_note"] == long_note
    assert alice_data["request"]["email_delivery_status"] == "sent"
    assert alice_data["request"]["email_sent_at"] is not None
    assert alice_data["invite"]["max_uses"] == 1
    assert alice_data["invite"]["default_max_retained_sessions"] == 5
    assert alice_data["invite"]["default_max_total_tokens"] is None
    assert alice_data["invite"]["expires_at"] is None
    assert len(alice_data["invite"]["note"]) == 200
    alice_code = alice_data["code"]
    assert (
        alice_data["invite_url"]
        == f"https://aether.treezh.com/register?invite={alice_code}"
    )
    assert len(sent_emails) == 1
    assert sent_emails[0]["To"] == "alice@example.com"

    # GET list NEVER exposes raw plaintext code or code_hash.
    get_after = (await admin_client.get("/api/admin/invite-requests")).json()
    assert alice_code not in str(get_after)
    alice_row = next(
        r for r in get_after["requests"] if r["email"] == "alice@example.com"
    )
    assert alice_row["issued_invite"]["code_prefix"] == alice_code[:10]
    assert "code_hash" not in alice_row["issued_invite"]

    # Double-approve rejected with 409 request_already_reviewed.
    r_alice_again = await admin_client.post(
        f"/api/admin/invite-requests/{by_email['alice@example.com']['id']}/approve",
        json={},
    )
    assert r_alice_again.status_code == 409
    assert r_alice_again.json()["error"]["code"] == "request_already_reviewed"

    # Resend Alice: revokes old code, inherits unlimited tokens & no-expiry.
    r_alice_resend = await admin_client.post(
        f"/api/admin/invite-requests/{by_email['alice@example.com']['id']}/resend",
        json={},
    )
    assert r_alice_resend.status_code == 200
    resend_data = r_alice_resend.json()
    alice_new_code = resend_data["code"]
    assert alice_new_code != alice_code
    assert resend_data["email_sent"] is True
    assert resend_data["invite"]["default_max_retained_sessions"] == 5
    assert resend_data["invite"]["default_max_total_tokens"] is None
    assert resend_data["invite"]["expires_at"] is None
    assert len(sent_emails) == 2

    # Old invite code is revoked and cannot register; new invite code registers a user!
    async with _anon_client(fastapi_app) as anon:
        r_old_reg = await anon.post(
            "/api/auth/register",
            headers={"X-Real-IP": "198.51.100.80"},
            json={
                "username": "req_test_alice_old",
                "password": "StrongPassword123!",
                "invite_code": alice_code,
            },
        )
        assert r_old_reg.status_code == 400
        assert r_old_reg.json()["error"]["code"] == "invalid_invite_code"

        r_new_reg = await anon.post(
            "/api/auth/register",
            headers={"X-Real-IP": "198.51.100.81"},
            json={
                "username": "req_test_alice",
                "password": "StrongPassword123!",
                "invite_code": alice_new_code,
            },
        )
        assert r_new_reg.status_code == 201
        assert r_new_reg.json()["user"]["max_total_tokens"] is None

    # Resend after Alice redeemed the invite -> 409 invite_already_used!
    r_used = await admin_client.post(
        f"/api/admin/invite-requests/{by_email['alice@example.com']['id']}/resend",
        json={},
    )
    assert r_used.status_code == 409
    assert r_used.json()["error"]["code"] == "invite_already_used"

    # 2. Approve Bob with send_email=false -> not_sent, 0 new emails.
    r_bob = await admin_client.post(
        f"/api/admin/invite-requests/{by_email['bob@example.com']['id']}/approve",
        json={"send_email": False},
    )
    assert r_bob.status_code == 200
    bob_data = r_bob.json()
    assert bob_data["email_sent"] is False
    assert bob_data["email_error"] is None
    assert bob_data["request"]["email_delivery_status"] == "not_sent"
    assert len(sent_emails) == 2

    # Resend Bob with SMTP unconfigured -> resilient 200 with SMTP_NOT_CONFIGURED_ERROR.
    _configure_smtp(monkeypatch, enabled=False)
    r_bob_unconf = await admin_client.post(
        f"/api/admin/invite-requests/{by_email['bob@example.com']['id']}/resend",
        json={"expires_in_days": 14},
    )
    assert r_bob_unconf.status_code == 200
    bob_unconf = r_bob_unconf.json()
    assert bob_unconf["email_sent"] is False
    assert bob_unconf["email_error"] == SMTP_NOT_CONFIGURED_ERROR
    assert bob_unconf["request"]["email_delivery_status"] == "failed"
    assert bob_unconf["code"] != bob_data["code"]
    assert bob_unconf["invite"]["expires_at"] is not None

    # 3. Approve Carol on SMTP auth/refused/timeout -> resilient 200 + redacted err.
    _configure_smtp(monkeypatch, enabled=True)

    async def _auth_fail(
        message: EmailMessage,
        config: EmailSmtpConfig,
        timeout: float,
    ) -> None:
        del message, config, timeout
        raise smtplib.SMTPAuthenticationError(
            535,
            b"bad pass super-secret-smtp-password",
        )

    fastapi_app.state.invite_email_sender = _auth_fail
    r_carol = await admin_client.post(
        f"/api/admin/invite-requests/{by_email['carol@example.com']['id']}/approve",
        json={"send_email": True},
    )
    assert r_carol.status_code == 200
    carol_data = r_carol.json()
    assert carol_data["email_sent"] is False
    assert carol_data["email_error"] == SMTP_AUTH_ERROR
    assert carol_data["request"]["email_delivery_status"] == "failed"
    assert "super-secret-smtp-password" not in str(carol_data)

    # Also test SMTP refused and timeout redaction on resend.
    async def _refused(
        message: EmailMessage,
        config: EmailSmtpConfig,
        timeout: float,
    ) -> None:
        del message, config, timeout
        raise SmtpDeliveryRefusedError("refused")

    fastapi_app.state.invite_email_sender = _refused
    r_carol_ref = await admin_client.post(
        f"/api/admin/invite-requests/{by_email['carol@example.com']['id']}/resend",
        json={},
    )
    assert r_carol_ref.status_code == 200
    assert r_carol_ref.json()["email_error"] == SMTP_REFUSED_ERROR

    async def _timed_out(
        message: EmailMessage,
        config: EmailSmtpConfig,
        timeout: float,
    ) -> None:
        del message, config, timeout
        raise TimeoutError("timed out")

    fastapi_app.state.invite_email_sender = _timed_out
    r_carol_to = await admin_client.post(
        f"/api/admin/invite-requests/{by_email['carol@example.com']['id']}/resend",
        json={},
    )
    assert r_carol_to.status_code == 200
    assert r_carol_to.json()["email_error"] == SMTP_TIMEOUT_ERROR

    # 4. Reject Dave -> 200 rejected, 0 emails, 0 invites; cannot approve or resend.
    r_dave_resend_pending = await admin_client.post(
        f"/api/admin/invite-requests/{by_email['dave@example.com']['id']}/resend",
        json={},
    )
    assert r_dave_resend_pending.status_code == 409
    assert r_dave_resend_pending.json()["error"]["code"] == "request_not_approved"

    r_dave = await admin_client.post(
        f"/api/admin/invite-requests/{by_email['dave@example.com']['id']}/reject",
        json={"admin_note": "Outside beta cohort"},
    )
    assert r_dave.status_code == 200
    assert r_dave.json()["request"]["status"] == "rejected"
    assert r_dave.json()["request"]["admin_note"] == "Outside beta cohort"
    assert r_dave.json()["request"]["issued_invite_id"] is None

    r_dave_approve = await admin_client.post(
        f"/api/admin/invite-requests/{by_email['dave@example.com']['id']}/approve",
        json={},
    )
    assert r_dave_approve.status_code == 409
    assert r_dave_approve.json()["error"]["code"] == "request_already_reviewed"

    # Re-applying with Dave's email after rejection succeeds!
    async with _anon_client(fastapi_app) as anon:
        r_dave_reapply = await anon.post(
            "/api/auth/invite-requests",
            headers={"X-Real-IP": "198.51.100.85"},
            json={
                "applicant_name": "Dave Again",
                "email": "dave@example.com",
                "reason": "Reapplying later",
            },
        )
        assert r_dave_reapply.status_code == 201

    # 5. Resend when prior invite_codes row was externally deleted (ON DELETE SET NULL):
    # falls back to default quotas (3 / 5M) and 200-char truncated note.
    bob_req_id = uuid.UUID(by_email["bob@example.com"]["id"])
    bob_invite_id = uuid.UUID(bob_unconf["invite"]["id"])
    await dbsession.execute(
        update(InviteRequest)
        .where(InviteRequest.id == bob_req_id)
        .values(admin_note="Z" * 250),
    )
    await dbsession.execute(delete(InviteCode).where(InviteCode.id == bob_invite_id))
    await dbsession.flush()
    _configure_smtp(monkeypatch, enabled=True)
    fastapi_app.state.invite_email_sender = _recording_sender
    r_bob_fallback = await admin_client.post(
        f"/api/admin/invite-requests/{bob_req_id}/resend",
        json={},
    )
    assert r_bob_fallback.status_code == 200
    fb_data = r_bob_fallback.json()
    assert fb_data["email_sent"] is True
    assert fb_data["invite"]["default_max_retained_sessions"] == 3
    assert fb_data["invite"]["default_max_total_tokens"] == 5_000_000
    assert len(fb_data["invite"]["note"]) == 200

    # 6. DELETE approved Carol request leaves linked invite_codes row intact!
    carol_invite_id = uuid.UUID(r_carol_to.json()["invite"]["id"])
    r_del = await admin_client.delete(
        f"/api/admin/invite-requests/{by_email['carol@example.com']['id']}",
    )
    assert r_del.status_code == 204
    assert await dbsession.get(InviteCode, carol_invite_id) is not None

    # 7. Zero raw invite codes or SMTP password in logs.
    log_blob = "\n".join(rec.getMessage() for rec in caplog.records)
    for secret in (
        alice_code,
        alice_new_code,
        bob_data["code"],
        bob_unconf["code"],
        carol_data["code"],
        "super-secret-smtp-password",
    ):
        assert secret not in log_blob


async def test_concurrent_double_approve_creates_one_invite_and_one_email(
    real_db_app: tuple[FastAPI, async_sessionmaker[AsyncSession]],
    admin_test_account: TestAuthAccount,
    monkeypatch: MonkeyPatch,
) -> None:
    """Two concurrent approve requests yield exactly one 200 and one 409."""
    app, factory = real_db_app
    _configure_smtp(monkeypatch, enabled=True)
    email_count = 0

    async def _slow_sender(
        message: EmailMessage,
        config: EmailSmtpConfig,
        timeout: float,
    ) -> None:
        nonlocal email_count
        del message, config, timeout
        email_count += 1
        await asyncio.sleep(0.05)

    app.state.invite_email_sender = _slow_sender

    req_id = uuid.uuid4()
    async with factory() as db:
        now = utc_now()
        db.add(
            InviteRequest(
                id=req_id,
                applicant_name="Race Applicant",
                email="double-approve@example.com",
                reason="Testing concurrency",
                status=InviteRequestStatus.PENDING.value,
                email_delivery_status=EmailDeliveryStatus.NOT_SENT.value,
                created_at=now,
                updated_at=now,
            ),
        )
        await db.commit()

    admin_token = mint_session_for_user(admin_test_account)
    async with AsyncClient(
        transport=ASGITransport(app),
        base_url="http://test",
        timeout=5.0,
    ) as ac:
        authenticate_client(ac, token=admin_token)
        r1, r2 = await asyncio.gather(
            ac.post(f"/api/admin/invite-requests/{req_id}/approve", json={}),
            ac.post(f"/api/admin/invite-requests/{req_id}/approve", json={}),
        )

    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [200, 409]
    conflict = r1 if r1.status_code == 409 else r2
    assert conflict.json()["error"]["code"] == "request_already_reviewed"
    assert email_count == 1
    async with factory() as db:
        invite_count = await db.scalar(select(func.count(InviteCode.id)))
    assert invite_count == 1


async def test_stale_sending_guard_cas_and_cancellation_safe_finalization(  # noqa: PLR0915
    real_db_app: tuple[FastAPI, async_sessionmaker[AsyncSession]],
    admin_test_account: TestAuthAccount,
    monkeypatch: MonkeyPatch,
) -> None:
    """Verify 60s stale-sending guard, cancellation CAS, and zombie CAS isolation."""
    app, factory = real_db_app
    _configure_smtp(monkeypatch, enabled=True)

    # Part A: Cancellation mid-SMTP still persists failed status via shielded CAS.
    req_cancel_id = uuid.uuid4()
    async with factory() as db:
        now = utc_now()
        db.add(
            InviteRequest(
                id=req_cancel_id,
                applicant_name="Cancel Test",
                email="cancel-smtp@example.com",
                reason="Test disconnect",
                status=InviteRequestStatus.PENDING.value,
                email_delivery_status=EmailDeliveryStatus.NOT_SENT.value,
                created_at=now,
                updated_at=now,
            ),
        )
        await db.commit()

    smtp_started = asyncio.Event()

    async def _blocking_sender(
        message: EmailMessage,
        config: EmailSmtpConfig,
        timeout: float,
    ) -> None:
        del message, config, timeout
        smtp_started.set()
        await asyncio.sleep(10.0)

    from atoms_backend.services.auth import AuthenticatedUser

    admin_identity = AuthenticatedUser(
        id=admin_test_account.id,
        username=admin_test_account.username,
        role=admin_test_account.role,
        auth_version=admin_test_account.auth_version,
    )
    task = asyncio.create_task(
        approve_admin_invite_request(
            request_id=req_cancel_id,
            max_retained_sessions=3,
            max_total_tokens=5_000_000,
            expires_in_days=7,
            admin_note=None,
            send_email=True,
            admin=admin_identity,
            db_factory=factory,
            email_sender=_blocking_sender,
        ),
    )
    await smtp_started.wait()

    # While actively sending (< 60s), resend and DELETE both return 409.
    admin_token = mint_session_for_user(admin_test_account)
    async with AsyncClient(
        transport=ASGITransport(app),
        base_url="http://test",
        timeout=5.0,
    ) as ac:
        authenticate_client(ac, token=admin_token)
        r_busy_resend = await ac.post(
            f"/api/admin/invite-requests/{req_cancel_id}/resend",
            json={},
        )
        assert r_busy_resend.status_code == 409
        assert r_busy_resend.json()["error"]["code"] == "email_send_in_progress"
        r_busy_del = await ac.delete(f"/api/admin/invite-requests/{req_cancel_id}")
        assert r_busy_del.status_code == 409
        assert r_busy_del.json()["error"]["code"] == "email_send_in_progress"

        # Cancel mid-SMTP -> shielded Phase 2 CAS marks row failed cleanly!
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

        async with factory() as db:
            row = await db.get(InviteRequest, req_cancel_id)
            assert row is not None
            assert row.email_delivery_status == EmailDeliveryStatus.FAILED.value
            assert row.email_error == SMTP_INTERRUPTED_ERROR

        # Part B: Simulate stale 'sending' (> 60s) + zombie Phase 2 CAS isolation!
        # Age updated_at > 60s ago and put row in 'sending', then start zombie worker
        # that finishes AFTER a newer resend issued a fresh invite and sent it.
        zombie_release = asyncio.Event()
        zombie_started = asyncio.Event()
        req_zombie_id = uuid.uuid4()
        async with factory() as db:
            now = utc_now()
            db.add(
                InviteRequest(
                    id=req_zombie_id,
                    applicant_name="Zombie Guard",
                    email="zombie@example.com",
                    reason="Test CAS",
                    status=InviteRequestStatus.PENDING.value,
                    email_delivery_status=EmailDeliveryStatus.NOT_SENT.value,
                    created_at=now,
                    updated_at=now,
                ),
            )
            await db.commit()

        async def _zombie_sender(
            message: EmailMessage,
            config: EmailSmtpConfig,
            timeout: float,
        ) -> None:
            del message, config, timeout
            zombie_started.set()
            await zombie_release.wait()
            raise TimeoutError("late zombie timeout")

        zombie_task = asyncio.create_task(
            approve_admin_invite_request(
                request_id=req_zombie_id,
                max_retained_sessions=3,
                max_total_tokens=5_000_000,
                expires_in_days=7,
                admin_note=None,
                send_email=True,
                admin=admin_identity,
                db_factory=factory,
                email_sender=_zombie_sender,
            ),
        )
        await zombie_started.wait()

        # Age updated_at to 65 seconds ago so runtime stale guard allows resend.
        async with factory() as db:
            await db.execute(
                update(InviteRequest)
                .where(InviteRequest.id == req_zombie_id)
                .values(updated_at=utc_now() - timedelta(seconds=65)),
            )
            await db.commit()

        async def _fast_ok(
            message: EmailMessage,
            config: EmailSmtpConfig,
            timeout: float,
        ) -> None:
            del message, config, timeout

        app.state.invite_email_sender = _fast_ok
        r_recover = await ac.post(
            f"/api/admin/invite-requests/{req_zombie_id}/resend",
            json={},
        )
        assert r_recover.status_code == 200
        new_invite_id = uuid.UUID(r_recover.json()["invite"]["id"])
        assert r_recover.json()["email_sent"] is True

        # Now release zombie worker: its CAS predicate fails (0 rows updated) and
        # MUST NOT overwrite the newer resend's 'sent' state!
        zombie_release.set()
        await zombie_task

        async with factory() as db:
            final_row = await db.get(InviteRequest, req_zombie_id)
            assert final_row is not None
            assert final_row.issued_invite_id == new_invite_id
            assert final_row.email_delivery_status == EmailDeliveryStatus.SENT.value
            assert final_row.email_error is None

        # Part C: DELETE succeeds on a stale 'sending' row (> 60s).
        async with factory() as db:
            await db.execute(
                update(InviteRequest)
                .where(InviteRequest.id == req_zombie_id)
                .values(
                    email_delivery_status=EmailDeliveryStatus.SENDING.value,
                    updated_at=utc_now() - timedelta(seconds=65),
                ),
            )
            await db.commit()
        r_del_stale = await ac.delete(f"/api/admin/invite-requests/{req_zombie_id}")
        assert r_del_stale.status_code == 204


async def test_startup_reconciliation_marks_orphaned_sending_requests_failed(
    real_db_app: tuple[FastAPI, async_sessionmaker[AsyncSession]],
) -> None:
    """Startup reconciliation marks orphaned sending rows failed cleanly."""
    _app, factory = real_db_app
    now = utc_now()
    sending_approve_id = uuid.uuid4()
    sending_resend_id = uuid.uuid4()
    sent_id = uuid.uuid4()
    not_sent_id = uuid.uuid4()

    async with factory() as db:
        db.add_all(
            [
                InviteRequest(
                    id=sending_approve_id,
                    applicant_name="Sending 1",
                    email="s1@example.com",
                    reason="Approve crashed",
                    status=InviteRequestStatus.APPROVED.value,
                    email_delivery_status=EmailDeliveryStatus.SENDING.value,
                    created_at=now,
                    updated_at=now,
                ),
                InviteRequest(
                    id=sending_resend_id,
                    applicant_name="Sending 2",
                    email="s2@example.com",
                    reason="Resend crashed",
                    status=InviteRequestStatus.APPROVED.value,
                    email_delivery_status=EmailDeliveryStatus.SENDING.value,
                    created_at=now,
                    updated_at=now,
                ),
                InviteRequest(
                    id=sent_id,
                    applicant_name="Sent User",
                    email="sent@example.com",
                    reason="Already sent",
                    status=InviteRequestStatus.APPROVED.value,
                    email_delivery_status=EmailDeliveryStatus.SENT.value,
                    email_sent_at=now,
                    created_at=now,
                    updated_at=now,
                ),
                InviteRequest(
                    id=not_sent_id,
                    applicant_name="Pending User",
                    email="pending@example.com",
                    reason="Still pending",
                    status=InviteRequestStatus.PENDING.value,
                    email_delivery_status=EmailDeliveryStatus.NOT_SENT.value,
                    created_at=now,
                    updated_at=now,
                ),
            ],
        )
        await db.commit()

    count = await reconcile_stale_invite_emails_on_startup(factory)
    assert count == 2

    async with factory() as db:
        for sid in (sending_approve_id, sending_resend_id):
            row = await db.get(InviteRequest, sid)
            assert row is not None
            assert row.email_delivery_status == EmailDeliveryStatus.FAILED.value
            assert row.email_error == SMTP_RESTART_INTERRUPTED_ERROR
            assert row.updated_at > now

        sent_row = await db.get(InviteRequest, sent_id)
        assert sent_row is not None
        assert sent_row.email_delivery_status == EmailDeliveryStatus.SENT.value
        assert sent_row.email_error is None

        pending_row = await db.get(InviteRequest, not_sent_id)
        assert pending_row is not None
        assert pending_row.email_delivery_status == EmailDeliveryStatus.NOT_SENT.value
        assert pending_row.email_error is None
