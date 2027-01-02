"""Tests for public invite registration, kill-switch, and admin invite/user APIs."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from pytest import MonkeyPatch
from redis.asyncio import ConnectionPool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.constants import MAX_TOTAL_TOKENS_LIMIT
from atoms_backend.db.models.user_model import InviteCode, User, UserRole
from atoms_backend.services import auth as auth_module
from atoms_backend.services.invite import hash_invite_code
from atoms_backend.settings import Settings, settings
from atoms_backend.time_utils import utc_now
from atoms_backend.web.api.auth import views as auth_views
from tests.auth_helpers import (
    TestAuthAccount,
    authenticate_client,
    create_committed_user,
    mint_session_for_user,
)
from tests.feature_helpers import feature_client

pytestmark = pytest.mark.anyio

FIXED_NOW = 1_700_000_000.0
INVITE_CODE_REGEX = re.compile(
    r"^AETH-[2-9A-HJKMNP-TV-Z]{5}(?:-[2-9A-HJKMNP-TV-Z]{5}){3}$",
)


@asynccontextmanager
async def _anon_client(
    app: FastAPI,
    *,
    peer: str = "127.0.0.1",
) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app, client=(peer, 54321))
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        timeout=10.0,
    ) as client:
        yield client


def test_settings_registration_mode_validation() -> None:
    """Only 'invite_only' and 'disabled' are accepted for registration_mode."""
    assert Settings(registration_mode="invite_only").registration_mode == "invite_only"
    assert Settings(registration_mode=" DISABLED ").registration_mode == "disabled"
    with pytest.raises(ValidationError):
        Settings(registration_mode="open")
    with pytest.raises(ValidationError):
        Settings(max_total_users=0)


async def test_registration_config_endpoint_modes_and_headers(
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """GET /api/auth/registration-config is public and reflects kill-switch mode."""
    monkeypatch.setattr(settings, "registration_mode", "invite_only")
    async with _anon_client(fastapi_app) as anon:
        res = await anon.get("/api/auth/registration-config")
        assert res.status_code == 200
        assert res.json() == {
            "mode": "invite_only",
            "invite_required": True,
            "invite_requests_enabled": True,
        }
        assert res.headers["cache-control"] == "no-store"
        assert res.headers["x-content-type-options"] == "nosniff"

        monkeypatch.setattr(settings, "registration_mode", "disabled")
        res2 = await anon.get("/api/auth/registration-config")
        assert res2.status_code == 200
        assert res2.json() == {
            "mode": "disabled",
            "invite_required": False,
            "invite_requests_enabled": False,
        }
        assert res2.headers["cache-control"] == "no-store"
        assert res2.headers["x-content-type-options"] == "nosniff"


async def test_admin_invites_rbac_precedence_and_crud(  # noqa: PLR0915, PLR0917
    fastapi_app: FastAPI,
    client: AsyncClient,
    admin_client: AsyncClient,
    dbsession: AsyncSession,
    admin_test_account: TestAuthAccount,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """RBAC 401->403 runs before UUID/body parsing; create/list/revoke work cleanly."""
    caplog.set_level(logging.DEBUG)

    # 1. Unauthenticated -> 401 on all 3 invite endpoints.
    async with _anon_client(fastapi_app) as anon:
        for method, path in (
            ("GET", "/api/admin/invites"),
            ("POST", "/api/admin/invites"),
            ("POST", "/api/admin/invites/not-a-uuid/revoke"),
        ):
            r = await anon.request(method, path)
            assert r.status_code == 401
            assert r.json()["error"]["code"] == "not_authenticated"
            assert r.headers["cache-control"] == "no-store"
            assert r.headers["x-content-type-options"] == "nosniff"

    # 2. Standard user -> 403 BEFORE invalid JSON / invalid UUID parsing.
    r_list = await client.get("/api/admin/invites")
    assert r_list.status_code == 403
    assert r_list.json()["error"]["code"] == "forbidden"

    r_create = await client.post(
        "/api/admin/invites",
        content=b"{not-valid-json",
        headers={"content-type": "text/plain"},
    )
    assert r_create.status_code == 403
    assert r_create.json()["error"]["code"] == "forbidden"

    r_revoke = await client.post("/api/admin/invites/not-a-uuid/revoke")
    assert r_revoke.status_code == 403
    assert r_revoke.json()["error"]["code"] == "forbidden"

    # 3. Admin create with empty body (defaults).
    created_empty = await admin_client.post("/api/admin/invites")
    assert created_empty.status_code == 201
    assert created_empty.headers["cache-control"] == "no-store"
    assert created_empty.headers["x-content-type-options"] == "nosniff"
    body1 = created_empty.json()
    raw_code1 = body1["code"]
    assert INVITE_CODE_REGEX.fullmatch(raw_code1) is not None
    assert body1["invite_path"] == f"/register?invite={raw_code1}"
    inv1 = body1["invite"]
    assert inv1["code_prefix"] == raw_code1[:10]
    assert inv1["note"] == ""
    assert inv1["status"] == "active"
    assert inv1["max_uses"] == 1
    assert inv1["used_count"] == 0
    assert inv1["default_max_retained_sessions"] == 3
    assert inv1["default_max_total_tokens"] == 5_000_000
    assert inv1["expires_at"] is not None
    assert inv1["revoked_at"] is None
    assert inv1["created_by_username"] == admin_test_account.username
    assert "code_hash" not in inv1
    assert raw_code1 not in caplog.text

    # DB stores only SHA-256 hash + prefix, never raw code.
    row1 = await dbsession.get(InviteCode, uuid.UUID(inv1["id"]))
    assert row1 is not None
    assert row1.code_hash == hashlib.sha256(raw_code1.encode("utf-8")).hexdigest()
    assert row1.code_prefix == raw_code1[:10]

    # 4. Create with explicit nulls (never expires, unlimited tokens) + custom note.
    created_custom = await admin_client.post(
        "/api/admin/invites",
        json={
            "note": "  VIP cohort  ",
            "max_uses": 5,
            "expires_in_hours": None,
            "default_max_retained_sessions": 8,
            "default_max_total_tokens": None,
            "extra_ignored": True,
        },
    )
    assert created_custom.status_code == 201
    body2 = created_custom.json()
    inv2 = body2["invite"]
    assert inv2["note"] == "VIP cohort"
    assert inv2["max_uses"] == 5
    assert inv2["expires_at"] is None
    assert inv2["default_max_retained_sessions"] == 8
    assert inv2["default_max_total_tokens"] is None

    # 5. Validation errors on create.
    for bad_payload in (
        {"note": None},
        {"note": "bad\nline"},
        {"note": "x" * 201},
        {"max_uses": 0},
        {"max_uses": 1001},
        {"max_uses": True},
        {"expires_in_hours": 0},
        {"expires_in_hours": 8761},
        {"expires_in_hours": True},
        {"default_max_retained_sessions": 0},
        {"default_max_retained_sessions": 101},
        {"default_max_total_tokens": 0},
        {"default_max_total_tokens": True},
        {"default_max_total_tokens": MAX_TOTAL_TOKENS_LIMIT + 1},
    ):
        bad = await admin_client.post("/api/admin/invites", json=bad_payload)
        assert bad.status_code == 400, bad_payload
        assert bad.json()["error"]["code"] == "invalid_request"

    # 6. GET /api/admin/invites never returns raw code or code_hash; newest-first.
    listed = await admin_client.get("/api/admin/invites")
    assert listed.status_code == 200
    assert listed.json()["total"] == 2
    invites = listed.json()["invites"]
    assert [item["id"] for item in invites] == [inv2["id"], inv1["id"]]
    assert raw_code1 not in listed.text
    assert body2["code"] not in listed.text
    assert "code_hash" not in listed.text

    # 7. Idempotent revoke (ignores arbitrary body) + 404 on invalid/unknown UUID.
    bad_uuid = await admin_client.post("/api/admin/invites/not-a-uuid/revoke")
    assert bad_uuid.status_code == 404
    assert bad_uuid.json()["error"]["code"] == "invite_not_found"

    unknown_uuid = await admin_client.post(f"/api/admin/invites/{uuid.uuid4()}/revoke")
    assert unknown_uuid.status_code == 404
    assert unknown_uuid.json()["error"]["code"] == "invite_not_found"

    rev1 = await admin_client.post(
        f"/api/admin/invites/{inv1['id']}/revoke",
        content=b"not even json",
        headers={"content-type": "text/plain"},
    )
    assert rev1.status_code == 200
    revoked_at_1 = rev1.json()["invite"]["revoked_at"]
    assert rev1.json()["invite"]["status"] == "revoked"
    assert revoked_at_1 is not None

    rev2 = await admin_client.post(f"/api/admin/invites/{inv1['id']}/revoke")
    assert rev2.status_code == 200
    assert rev2.json()["invite"]["status"] == "revoked"
    assert rev2.json()["invite"]["revoked_at"] == revoked_at_1


async def test_invite_status_precedence_and_on_delete_set_null() -> None:
    """Status precedence is revoked > exhausted > expired > active; delete safe."""
    async with feature_client(as_admin=True) as (app, admin_client, _publish):
        # Create a second admin who creates an invite, then delete that admin.
        creator, _pw = await create_committed_user(
            username="temp_invite_admin",
            role=UserRole.ADMIN,
        )
        creator_token = mint_session_for_user(creator)
        async with _anon_client(app) as creator_client:
            authenticate_client(creator_client, token=creator_token)
            res = await creator_client.post(
                "/api/admin/invites", json={"note": "By temp"}
            )
            assert res.status_code == 201
            invite_id = uuid.UUID(res.json()["invite"]["id"])

        deleted = await admin_client.delete(f"/api/admin/users/{creator.id}")
        assert deleted.status_code == 204

        listed = await admin_client.get("/api/admin/invites")
        assert listed.status_code == 200
        item = next(i for i in listed.json()["invites"] if i["id"] == str(invite_id))
        assert item["created_by_username"] is None

        # Verify status precedence: expired -> exhausted -> revoked.
        now = utc_now()
        async with app.state.db_session_factory() as db:
            row = await db.get(InviteCode, invite_id)
            assert row is not None
            row.expires_at = now - timedelta(hours=1)
            await db.commit()
        item = (await admin_client.get("/api/admin/invites")).json()["invites"][0]
        assert item["status"] == "expired"

        async with app.state.db_session_factory() as db:
            row = await db.get(InviteCode, invite_id)
            assert row is not None
            row.used_count = row.max_uses
            await db.commit()
        item = (await admin_client.get("/api/admin/invites")).json()["invites"][0]
        assert item["status"] == "exhausted"

        rev = await admin_client.post(f"/api/admin/invites/{invite_id}/revoke")
        assert rev.status_code == 200
        assert rev.json()["invite"]["status"] == "revoked"


async def test_register_happy_path_anti_enumeration_and_no_secret_logs(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: MonkeyPatch,
) -> None:
    """Happy path creates user with invite defaults, sets cookie, never logs secrets."""
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(settings, "registration_mode", "invite_only")

    async with feature_client(as_admin=True) as (app, admin_client, _publish):
        created = await admin_client.post(
            "/api/admin/invites",
            json={
                "note": "Wave 1",
                "max_uses": 1,
                "default_max_retained_sessions": 4,
                "default_max_total_tokens": 2_500_000,
            },
        )
        assert created.status_code == 201
        raw_code = created.json()["code"]
        invite_id = created.json()["invite"]["id"]
        password = "Register-Secret-Pass-2027!"  # noqa: S105

        async with _anon_client(app, peer="10.0.0.10") as anon:
            # Lowercase + surrounding spaces canonicalize properly; role extra ignored.
            reg = await anon.post(
                "/api/auth/register",
                json={
                    "username": "  Alice_One ",
                    "password": password,
                    "invite_code": f"  {raw_code.lower()}  ",
                    "role": "admin",
                },
            )
            assert reg.status_code == 201
            assert reg.headers["cache-control"] == "no-store"
            assert reg.headers["x-content-type-options"] == "nosniff"
            assert "atoms_session=" in reg.headers.get("set-cookie", "")
            user_data = reg.json()["user"]
            assert user_data["username"] == "alice_one"
            assert user_data["role"] == "user"
            assert user_data["lifetime_tokens_used"] == 0
            assert user_data["max_total_tokens"] == 2_500_000
            assert password not in reg.text
            assert raw_code not in reg.text

            # Auto-signed in via Set-Cookie: GET /api/auth/me & GET /api/sessions work!
            me = await anon.get("/api/auth/me")
            assert me.status_code == 200
            assert me.json() == {"user": user_data}

            sessions = await anon.get("/api/sessions")
            assert sessions.status_code == 200
            assert sessions.json() == {"sessions": [], "limit": 4}

        # Admin users list shows invited_by_code_prefix & quota fields.
        users_res = await admin_client.get("/api/admin/users")
        assert users_res.status_code == 200
        alice = next(
            u for u in users_res.json()["users"] if u["username"] == "alice_one"
        )
        assert alice["invited_by_code_prefix"] == raw_code[:10]
        assert alice["max_retained_sessions"] == 4
        assert alice["max_total_tokens"] == 2_500_000
        assert alice["lifetime_tokens_used"] == 0

        # Invite is now exhausted.
        inv_res = await admin_client.get("/api/admin/invites")
        inv = next(i for i in inv_res.json()["invites"] if i["id"] == invite_id)
        assert inv["used_count"] == 1
        assert inv["status"] == "exhausted"

        assert password not in caplog.text
        assert raw_code not in caplog.text
        assert raw_code.lower() not in caplog.text


async def test_register_kill_switch_and_dual_window_rate_limit_before_pbkdf2(
    fastapi_app: FastAPI,
    monkeypatch: MonkeyPatch,
) -> None:
    """Kill-switch runs first (403); dual-window 5/min & 10/hr run before PBKDF2."""
    pbkdf2_calls = 0
    real_hash = auth_views.hash_password

    def tracked_hash(password: str, **kwargs: Any) -> str:
        nonlocal pbkdf2_calls
        pbkdf2_calls += 1
        return real_hash(password, **kwargs)

    monkeypatch.setattr(auth_views, "hash_password", tracked_hash)

    # 1. Kill-switch returns 403 even before Redis rate-limit check!
    monkeypatch.setattr(settings, "registration_mode", "disabled")
    bad_pool = ConnectionPool.from_url("redis://127.0.0.1:1/0")
    original_pool = fastapi_app.state.redis_pool
    from atoms_backend.services.redis.dependency import get_redis_pool

    original_override = fastapi_app.dependency_overrides.get(get_redis_pool)
    fastapi_app.dependency_overrides[get_redis_pool] = lambda: bad_pool
    try:
        async with _anon_client(fastapi_app, peer="10.0.0.21") as anon:
            disabled_res = await anon.post(
                "/api/auth/register",
                json={
                    "username": "bob",
                    "password": "Password123!",
                    "invite_code": "X",
                },
            )
            assert disabled_res.status_code == 403
            assert disabled_res.json() == {
                "error": {
                    "code": "registration_disabled",
                    "message": "Registration is currently disabled.",
                },
            }
            assert pbkdf2_calls == 0

            # 2. With mode=invite_only and Redis down -> fail closed 503.
            monkeypatch.setattr(settings, "registration_mode", "invite_only")
            down_res = await anon.post(
                "/api/auth/register",
                json={
                    "username": "bob",
                    "password": "Password123!",
                    "invite_code": "X",
                },
            )
            assert down_res.status_code == 503
            assert down_res.json()["error"]["code"] == "service_unavailable"
            assert pbkdf2_calls == 0
    finally:
        if original_override is not None:
            fastapi_app.dependency_overrides[get_redis_pool] = original_override
        fastapi_app.state.redis_pool = original_pool
        await bad_pool.disconnect()

    # 3. Dual-window rate limit: 5/60s burst AND 10/3600s sustained, BEFORE body/PBKDF2.
    current_time = [FIXED_NOW]
    monkeypatch.setattr(auth_module, "_now", lambda: current_time[0])
    async with _anon_client(fastapi_app, peer="10.0.0.22") as anon:
        for _ in range(5):
            r = await anon.post(
                "/api/auth/register",
                json={
                    "username": "newuser",
                    "password": "ValidPassword123!",
                    "invite_code": "AETH-XXXXX-XXXXX-XXXXX-XXXXX",
                },
            )
            assert r.status_code == 400
            assert r.json()["error"]["code"] == "invalid_invite_code"
        # 6th attempt in same minute -> 429 BEFORE body parsing!
        sixth = await anon.post(
            "/api/auth/register",
            content=b"not-json",
            headers={"content-type": "text/plain"},
        )
        assert sixth.status_code == 429
        assert sixth.json()["error"]["code"] == "rate_limited"
        retry_burst = int(sixth.headers["retry-after"])
        assert 1 <= retry_burst <= 60

        # Advance past 60s window (same 3600s hour): 4 more attempts hit 10/hr.
        current_time[0] += 61.0
        for _ in range(4):
            r = await anon.post(
                "/api/auth/register",
                json={
                    "username": "newuser",
                    "password": "ValidPassword123!",
                    "invite_code": "AETH-XXXXX-XXXXX-XXXXX-XXXXX",
                },
            )
            assert r.status_code == 400
        # 11th attempt in same hour (only 5th in this minute!) -> 429 hourly cap!
        eleventh = await anon.post(
            "/api/auth/register",
            json={
                "username": "newuser",
                "password": "ValidPassword123!",
                "invite_code": "AETH-XXXXX-XXXXX-XXXXX-XXXXX",
            },
        )
        assert eleventh.status_code == 429
        assert eleventh.json()["error"]["code"] == "rate_limited"
        retry_hr = int(eleventh.headers["retry-after"])
        assert retry_hr > 60
        assert pbkdf2_calls == 0


async def test_register_anti_enumeration_and_duplicate_username_rollback(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """Unusable invites return identical 400; 409 rolls back used_count."""
    monkeypatch.setattr(settings, "registration_mode", "invite_only")
    pbkdf2_calls = 0
    real_hash = auth_views.hash_password

    def tracked_hash(password: str, **kwargs: Any) -> str:
        nonlocal pbkdf2_calls
        pbkdf2_calls += 1
        return real_hash(password, **kwargs)

    monkeypatch.setattr(auth_views, "hash_password", tracked_hash)

    async with feature_client(as_admin=True) as (app, admin_client, _publish):
        # Create existing user.
        existing_user, _ = await create_committed_user(username="taken_user")

        # Create expired, revoked, exhausted, and active invites.
        expired_res = await admin_client.post(
            "/api/admin/invites", json={"max_uses": 1}
        )
        expired_code = expired_res.json()["code"]
        expired_id = uuid.UUID(expired_res.json()["invite"]["id"])

        revoked_res = await admin_client.post(
            "/api/admin/invites", json={"max_uses": 1}
        )
        revoked_code = revoked_res.json()["code"]
        revoked_id = revoked_res.json()["invite"]["id"]
        await admin_client.post(f"/api/admin/invites/{revoked_id}/revoke")

        exhausted_res = await admin_client.post(
            "/api/admin/invites", json={"max_uses": 1}
        )
        exhausted_code = exhausted_res.json()["code"]
        exhausted_id = uuid.UUID(exhausted_res.json()["invite"]["id"])

        active_res = await admin_client.post("/api/admin/invites", json={"max_uses": 1})
        active_code = active_res.json()["code"]
        active_id = uuid.UUID(active_res.json()["invite"]["id"])

        async with app.state.db_session_factory() as db:
            exp_row = await db.get(InviteCode, expired_id)
            assert exp_row is not None
            exp_row.expires_at = utc_now() - timedelta(minutes=5)
            exh_row = await db.get(InviteCode, exhausted_id)
            assert exh_row is not None
            exh_row.used_count = 1
            await db.commit()

        # All 4 unusable invite states return IDENTICAL 400 invalid_invite_code
        # even when submitting an already-taken username, with ZERO PBKDF2 calls!
        envelopes = []
        for idx, bad_code in enumerate(
            (
                "AETH-22222-33333-44444-55555",
                expired_code,
                revoked_code,
                exhausted_code,
            ),
        ):
            async with _anon_client(app, peer=f"10.1.0.{idx + 1}") as anon:
                r = await anon.post(
                    "/api/auth/register",
                    json={
                        "username": existing_user.username,
                        "password": "ValidPassword123!",
                        "invite_code": bad_code,
                    },
                )
                assert r.status_code == 400
                envelopes.append(r.json())
        assert all(
            env
            == {
                "error": {
                    "code": "invalid_invite_code",
                    "message": "Invalid or expired invite code.",
                },
            }
            for env in envelopes
        )
        assert pbkdf2_calls == 0

        # Valid invite + taken username (case-insensitive) -> 409, no used_count bump.
        async with _anon_client(app, peer="10.1.0.50") as anon:
            dup = await anon.post(
                "/api/auth/register",
                json={
                    "username": "TAKEN_USER",
                    "password": "ValidPassword123!",
                    "invite_code": active_code,
                },
            )
            assert dup.status_code == 409
            assert dup.json()["error"]["code"] == "username_already_exists"
        assert pbkdf2_calls == 0

        # Simulate race between Step 4 pre-check and Step 6 INSERT IntegrityError:
        # insert colliding user during PBKDF2 so Step 6 hits IntegrityError and
        # MUST roll back invite_codes.used_count!
        race_user_created = False

        def race_hash(password: str, **kwargs: Any) -> str:
            nonlocal race_user_created
            race_user_created = True
            return real_hash(password, **kwargs)

        # Actually test by monkeypatching asyncio.to_thread to insert the colliding
        # user right before Step 6 runs!
        real_to_thread = asyncio.to_thread

        async def colliding_to_thread(fn: Any, *args: Any, **kwargs: Any) -> Any:
            result = await real_to_thread(fn, *args, **kwargs)
            await create_committed_user(username="raced_name")
            return result

        monkeypatch.setattr(auth_views.asyncio, "to_thread", colliding_to_thread)
        try:
            async with _anon_client(app, peer="10.1.0.51") as anon:
                raced = await anon.post(
                    "/api/auth/register",
                    json={
                        "username": "RACED_NAME",
                        "password": "ValidPassword123!",
                        "invite_code": active_code,
                    },
                )
                assert raced.status_code == 409
                assert raced.json()["error"]["code"] == "username_already_exists"
        finally:
            monkeypatch.setattr(auth_views.asyncio, "to_thread", real_to_thread)

        # Verify invite_codes.used_count was rolled back to 0!
        async with app.state.db_session_factory() as db:
            refreshed = await db.get(InviteCode, active_id)
            assert refreshed is not None
            assert refreshed.used_count == 0


async def test_register_concurrent_redemption_and_capacity_cap(
    monkeypatch: MonkeyPatch,
) -> None:
    """Concurrent redemption never exceeds max_uses; MAX_TOTAL_USERS cap holds."""
    monkeypatch.setattr(settings, "registration_mode", "invite_only")

    async with feature_client(as_admin=True) as (app, admin_client, _publish):
        # 1. Race 4 callers on a max_uses=2 invite -> exactly 2 succeed, 2 get 400.
        inv_res = await admin_client.post("/api/admin/invites", json={"max_uses": 2})
        assert inv_res.status_code == 201
        code = inv_res.json()["code"]
        invite_id = uuid.UUID(inv_res.json()["invite"]["id"])

        async def attempt(i: int) -> int:
            async with _anon_client(app, peer=f"10.2.0.{i + 1}") as anon:
                res = await anon.post(
                    "/api/auth/register",
                    json={
                        "username": f"racer_{i}",
                        "password": "ValidPassword123!",
                        "invite_code": code,
                    },
                )
                return res.status_code

        statuses = await asyncio.gather(*(attempt(i) for i in range(4)))
        assert sorted(statuses) == [201, 201, 400, 400]

        async with app.state.db_session_factory() as db:
            row = await db.get(InviteCode, invite_id)
            assert row is not None
            assert row.used_count == 2
            users_count = len(list((await db.scalars(select(User))).all()))

        # 2. Capacity cap at users_count + 1: 3 racers -> 1 gets 201, 2 get 409.
        monkeypatch.setattr(settings, "max_total_users", users_count + 1)
        cap_inv = await admin_client.post("/api/admin/invites", json={"max_uses": 5})
        cap_code = cap_inv.json()["code"]

        async def cap_attempt(i: int) -> tuple[int, str | None]:
            async with _anon_client(app, peer=f"10.3.0.{i + 1}") as anon:
                res = await anon.post(
                    "/api/auth/register",
                    json={
                        "username": f"cap_user_{i}",
                        "password": "ValidPassword123!",
                        "invite_code": cap_code,
                    },
                )
                err_code = (
                    res.json().get("error", {}).get("code")
                    if res.status_code != 201
                    else None
                )
                return res.status_code, err_code

        cap_results = await asyncio.gather(*(cap_attempt(i) for i in range(3)))
        assert sorted(cap_results) == [
            (201, None),
            (409, "registration_capacity_reached"),
            (409, "registration_capacity_reached"),
        ]

        # 3. Admin POST /api/admin/users bypasses MAX_TOTAL_USERS & registration_mode.
        monkeypatch.setattr(settings, "registration_mode", "disabled")
        admin_created = await admin_client.post(
            "/api/admin/users",
            json={
                "username": "admin_bypass_user",
                "password": "ValidPassword123!",
                "max_total_tokens": 9_000_000,
            },
        )
        assert admin_created.status_code == 201
        assert admin_created.json()["user"]["max_total_tokens"] == 9_000_000


async def test_register_post_commit_stale_redis_write_returns_401_no_cookie(
    monkeypatch: MonkeyPatch,
) -> None:
    """When write_user_state_cache_if_fresh returns False -> 401 with no cookie."""
    monkeypatch.setattr(settings, "registration_mode", "invite_only")

    async with feature_client(as_admin=True) as (app, admin_client, _publish):
        inv_res = await admin_client.post("/api/admin/invites", json={"max_uses": 1})
        code = inv_res.json()["code"]

        async def fake_write_stale(_pool: Any, user: Any) -> tuple[bool, Any]:
            return False, auth_module.CachedUserState(
                user_id=user.id,
                username=user.username,
                role=user.role,
                is_active=False,
                auth_version=user.auth_version + 1,
            )

        monkeypatch.setattr(
            auth_views,
            "write_user_state_cache_if_fresh",
            fake_write_stale,
        )
        async with _anon_client(app, peer="10.4.0.1") as anon:
            res = await anon.post(
                "/api/auth/register",
                json={
                    "username": "revoked_fast",
                    "password": "ValidPassword123!",
                    "invite_code": code,
                },
            )
            assert res.status_code == 401
            assert res.json()["error"]["code"] == "not_authenticated"
            assert "set-cookie" not in res.headers


async def test_admin_user_patch_max_total_tokens_omitted_vs_null_vs_numeric(
    admin_client: AsyncClient,
    dbsession: AsyncSession,
) -> None:
    """PATCH /api/admin/users/{id} distinguishes omitted vs explicit null vs numeric."""
    created = await admin_client.post(
        "/api/admin/users",
        json={
            "username": "quota_user",
            "password": "ValidPassword123!",
            "max_total_tokens": 3_000_000,
        },
    )
    assert created.status_code == 201
    uid = created.json()["user"]["id"]
    assert created.json()["user"]["max_total_tokens"] == 3_000_000
    assert created.json()["user"]["lifetime_tokens_used"] == 0
    assert created.json()["user"]["invited_by_code_prefix"] is None

    # 1. Omitting max_total_tokens leaves it unchanged.
    p1 = await admin_client.patch(
        f"/api/admin/users/{uid}",
        json={"max_retained_sessions": 5},
    )
    assert p1.status_code == 200
    assert p1.json()["user"]["max_retained_sessions"] == 5
    assert p1.json()["user"]["max_total_tokens"] == 3_000_000

    # 2. Numeric update changes cap without bumping auth_version.
    p2 = await admin_client.patch(
        f"/api/admin/users/{uid}",
        json={"max_total_tokens": 7_500_000},
    )
    assert p2.status_code == 200
    assert p2.json()["user"]["max_total_tokens"] == 7_500_000

    # 3. Explicit null clears cap to Unlimited (NULL) even as sole field.
    p3 = await admin_client.patch(
        f"/api/admin/users/{uid}",
        json={"max_total_tokens": None},
    )
    assert p3.status_code == 200
    assert p3.json()["user"]["max_total_tokens"] is None

    user_row = await dbsession.get(User, uuid.UUID(uid))
    assert user_row is not None
    assert user_row.auth_version == 1

    # 4. Empty {} and invalid values rejected with 400 invalid_request.
    for bad in (
        {},
        {"max_total_tokens": 0},
        {"max_total_tokens": -10},
        {"max_total_tokens": True},
        {"max_total_tokens": "5000"},
        {"max_total_tokens": MAX_TOTAL_TOKENS_LIMIT + 1},
    ):
        r = await admin_client.patch(f"/api/admin/users/{uid}", json=bad)
        assert r.status_code == 400, bad
        assert r.json()["error"]["code"] == "invalid_request"


async def test_hash_invite_code_deterministic() -> None:
    """hash_invite_code matches lowercase 64-hex SHA-256."""
    sample = "AETH-9K2MP-4P7QR-8R3XT-6V5NW"
    digest = hash_invite_code(sample)
    assert len(digest) == 64
    assert digest == hashlib.sha256(sample.encode("utf-8")).hexdigest()
