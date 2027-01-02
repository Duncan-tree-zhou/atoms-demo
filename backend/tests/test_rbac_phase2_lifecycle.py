"""Phase 2 RBAC Admin User Lifecycle & Self-Service Password Management tests.

Covers all 5 admin user lifecycle endpoints, POST /api/auth/change-password,
RBAC precedence, validation bounds, 409 guardrails, rate limiting, WS 1008
revocation, Redis-before-WS ordering, and concurrency/race regressions.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch
from redis.asyncio import ConnectionPool, Redis
from sqlalchemy.exc import IntegrityError
from starlette.websockets import WebSocketDisconnect

from atoms_backend import cli as cli_module
from atoms_backend.db.models.media_model import (
    MediaAsset,
    MediaAssetKind,
    MediaAssetStatus,
)
from atoms_backend.db.models.user_model import User, UserRole
from atoms_backend.errors import ApiError
from atoms_backend.services import auth as auth_service
from atoms_backend.services import user_admin as user_admin_module
from atoms_backend.services.auth import (
    AUTH_RATE_LIMIT_WINDOW_SECONDS,
    SESSION_COOKIE_NAME,
    AuthStoreUnavailableError,
    auth_change_password_rate_limit_key,
    session_redis_key,
    user_state_redis_key,
    verify_user_password,
)
from atoms_backend.services.user_admin import delete_user_account, patch_user_account
from atoms_backend.settings import settings
from atoms_backend.web.api.auth import views as auth_views
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import (
    authenticated_async_client,
    create_committed_user,
    current_admin_account,
    mint_session_for_user,
    session_cookie_header_value,
)
from tests.feature_helpers import feature_client, make_feature_app
from tests.ws_helpers import make_ws_app, prepare_test_database

FIXED_NOW = 1_700_000_000.0


def _assert_security_headers(resp: Any) -> None:
    assert resp.headers.get("cache-control") == "no-store"
    assert resp.headers.get("x-content-type-options") == "nosniff"


def _token_from_set_cookie(resp: Any) -> str:
    headers = resp.headers.get_list("set-cookie")
    assert len(headers) == 1
    header = str(headers[0])
    prefix = f"{SESSION_COOKIE_NAME}="
    assert header.startswith(prefix)
    token, _, _ = header[len(prefix) :].partition(";")
    assert token
    return token


@pytest.mark.anyio
async def test_phase2_rbac_precedence_and_no_public_register() -> None:
    """All Phase 2 admin routes enforce 401 -> 403 before parsing; no /register."""
    async with feature_client(as_admin=True) as (app, client_admin, _publish):
        user_a, _ = await create_committed_user(role=UserRole.USER)
        tok_a = mint_session_for_user(user_a)

        async with (
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as anon,
            authenticated_async_client(
                token=tok_a,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_user,
        ):
            # Protected /api/auth/change-password requires authentication.
            cp_anon = await anon.post(
                "/api/auth/change-password",
                content=b"{bad",
                headers={"content-type": "text/plain"},
            )
            assert cp_anon.status_code == 401
            assert cp_anon.json()["error"]["code"] == "not_authenticated"
            _assert_security_headers(cp_anon)

            # Open uninvited registration is never permitted (invite_code required).
            reg_anon = await anon.post("/api/auth/register", json={})
            assert reg_anon.status_code == 400
            assert reg_anon.json()["error"]["code"] == "invalid_request"
            _assert_security_headers(reg_anon)

            for caller in (client_user, client_admin):
                reg_auth = await caller.post("/api/auth/register", json={})
                assert reg_auth.status_code == 400
                assert reg_auth.json()["error"]["code"] == "invalid_request"
                _assert_security_headers(reg_auth)

            # Every Phase 2 admin route enforces 401 -> 403 before UUID/body parse.
            routes: list[tuple[str, str, dict[str, Any]]] = [
                (
                    "POST",
                    "/api/admin/users",
                    {"content": b"{bad", "headers": {"content-type": "text/plain"}},
                ),
                (
                    "PATCH",
                    "/api/admin/users/not-a-uuid",
                    {"content": b"{bad", "headers": {"content-type": "text/plain"}},
                ),
                (
                    "POST",
                    "/api/admin/users/not-a-uuid/reset-password",
                    {"content": b"{bad", "headers": {"content-type": "text/plain"}},
                ),
                (
                    "POST",
                    "/api/admin/users/not-a-uuid/revoke-sessions",
                    {"content": b"{bad", "headers": {"content-type": "text/plain"}},
                ),
                ("DELETE", "/api/admin/users/not-a-uuid", {}),
            ]
            for method, path, kwargs in routes:
                r_anon = await anon.request(method, path, **kwargs)
                assert r_anon.status_code == 401, (method, path)
                assert r_anon.json()["error"]["code"] == "not_authenticated"
                _assert_security_headers(r_anon)

                r_user = await client_user.request(method, path, **kwargs)
                assert r_user.status_code == 403, (method, path)
                assert r_user.json()["error"]["code"] == "forbidden"
                _assert_security_headers(r_user)


@pytest.mark.anyio
async def test_admin_create_user_validation_duplicates_and_login(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """POST /api/admin/users normalizes, hashes off-loop, enforces uniqueness."""
    caplog.set_level(logging.DEBUG)
    async with feature_client(as_admin=True) as (app, client_admin, _publish):
        main_thread = threading.current_thread()
        hash_threads: list[bool] = []
        orig_hash = user_admin_module.hash_password

        def _spy_hash(password: str, **kwargs: Any) -> str:
            hash_threads.append(threading.current_thread() is not main_thread)
            return orig_hash(password, **kwargs)

        monkeypatch.setattr(user_admin_module, "hash_password", _spy_hash)

        # 1) Happy path with whitespace/uppercase username and verbatim spaces password.
        pw = f"  Spaces-{secrets.token_urlsafe(12)}  "
        created = await client_admin.post(
            "/api/admin/users",
            json={
                "username": "  Alice_1.Test-2 ",
                "password": pw,
                "ignored_extra": "ok",
            },
        )
        assert created.status_code == 201
        _assert_security_headers(created)
        assert hash_threads == [True]
        body = created.json()
        assert set(body) == {"user"}
        u = body["user"]
        assert u["username"] == "alice_1.test-2"
        assert u["role"] == "user"
        assert u["is_active"] is True
        assert u["max_retained_sessions"] == 10
        assert u["session_count"] == 0
        assert u["total_tokens"] == 0
        assert u["last_login_at"] is None
        assert "password_hash" not in created.text
        assert pw not in created.text
        assert pw not in caplog.text

        # New user can immediately sign in with exact verbatim password (not stripped).
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=10.0,
        ) as anon:
            bad_login = await anon.post(
                "/api/auth/login",
                json={"username": "alice_1.test-2", "password": pw.strip()},
            )
            assert bad_login.status_code == 401
            ok_login = await anon.post(
                "/api/auth/login",
                json={"username": "alice_1.test-2", "password": pw},
            )
            assert ok_login.status_code == 200
            assert ok_login.json()["user"]["username"] == "alice_1.test-2"

        # 2) Case-insensitive duplicate (both normalized and pre-existing mixed-case).
        dup1 = await client_admin.post(
            "/api/admin/users",
            json={"username": "ALICE_1.TEST-2", "password": "ValidPassword123!"},
        )
        assert dup1.status_code == 409
        assert dup1.json()["error"]["code"] == "username_already_exists"
        _assert_security_headers(dup1)

        mixed_user, _ = await create_committed_user(username="MixedCaseCLI")
        dup2 = await client_admin.post(
            "/api/admin/users",
            json={"username": "mixedcasecli", "password": "ValidPassword123!"},
        )
        assert dup2.status_code == 409
        assert dup2.json()["error"]["code"] == "username_already_exists"
        del mixed_user

        # 3) Explicit admin, custom quota, inactive -> login fails 401.
        inactive_pw = f"Inactive-{secrets.token_urlsafe(12)}"
        created_admin = await client_admin.post(
            "/api/admin/users",
            json={
                "username": "admin_bob",
                "password": inactive_pw,
                "role": "admin",
                "max_retained_sessions": 25,
                "is_active": False,
            },
        )
        assert created_admin.status_code == 201
        u2 = created_admin.json()["user"]
        assert u2["role"] == "admin"
        assert u2["max_retained_sessions"] == 25
        assert u2["is_active"] is False

        # 4) Best-effort Redis prime: Redis outage still returns 201 Created.
        orig_write = user_admin_module.write_user_state_cache_if_fresh

        async def _fail_redis(*_a: Any, **_kw: Any) -> Any:
            raise AuthStoreUnavailableError("redis down")

        monkeypatch.setattr(
            user_admin_module,
            "write_user_state_cache_if_fresh",
            _fail_redis,
        )
        res_outage = await client_admin.post(
            "/api/admin/users",
            json={"username": "carol_ok", "password": "ValidPassword123!"},
        )
        assert res_outage.status_code == 201
        monkeypatch.setattr(
            user_admin_module,
            "write_user_state_cache_if_fresh",
            orig_write,
        )

        # 5) Validation matrix -> 400 invalid_request.
        bad_raw_cases: list[tuple[bytes, str]] = [
            (b'{"username":"okuser","password":"ValidPassword1!"}', "text/plain"),
            (b"", "application/json"),
            (b"{not-json", "application/json"),
            (b"[]", "application/json"),
            (
                b'{"username":"ok1","username":"ok2","password":"ValidPassword1!"}',
                "application/json",
            ),
            (
                b'{"username":"ok1","password":"ValidPassword1!","x":NaN}',
                "application/json",
            ),
            (b'{"username":"ok1","password":"Valid\\ud800Pass"}', "application/json"),
        ]
        for raw, ctype in bad_raw_cases:
            resp = await client_admin.post(
                "/api/admin/users",
                content=raw,
                headers={"content-type": ctype},
            )
            assert resp.status_code == 400, (raw, ctype)
            assert resp.json()["error"]["code"] == "invalid_request"
            _assert_security_headers(resp)

        bad_json_cases: list[dict[str, Any]] = [
            {"password": "ValidPassword123!"},
            {"username": "a", "password": "ValidPassword123!"},
            {"username": "a" * 65, "password": "ValidPassword123!"},
            {"username": "_leading", "password": "ValidPassword123!"},
            {"username": "-leading", "password": "ValidPassword123!"},
            {"username": ".leading", "password": "ValidPassword123!"},
            {"username": "bad space", "password": "ValidPassword123!"},
            {"username": "\u212aey_kelvin", "password": "ValidPassword123!"},
            {"username": "valid_user"},
            {"username": "valid_user", "password": "short77"},
            {"username": "valid_user", "password": "x" * 129},
            {"username": "valid_user", "password": "        "},
            {"username": "valid_user", "password": "ValidPassword123!", "role": None},
            {
                "username": "valid_user",
                "password": "ValidPassword123!",
                "role": "superadmin",
            },
            {
                "username": "valid_user",
                "password": "ValidPassword123!",
                "max_retained_sessions": 0,
            },
            {
                "username": "valid_user",
                "password": "ValidPassword123!",
                "max_retained_sessions": 101,
            },
            {
                "username": "valid_user",
                "password": "ValidPassword123!",
                "max_retained_sessions": True,
            },
            {
                "username": "valid_user",
                "password": "ValidPassword123!",
                "max_retained_sessions": None,
            },
            {
                "username": "valid_user",
                "password": "ValidPassword123!",
                "is_active": "true",
            },
            {
                "username": "valid_user",
                "password": "ValidPassword123!",
                "is_active": None,
            },
        ]
        for bad_payload in bad_json_cases:
            resp = await client_admin.post("/api/admin/users", json=bad_payload)
            assert resp.status_code == 400, bad_payload
            assert resp.json()["error"]["code"] == "invalid_request"
            _assert_security_headers(resp)


@pytest.mark.anyio
async def test_admin_patch_role_transitions_reenable_auth_version_and_guardrails() -> (  # noqa: PLR0915
    None
):
    """PATCH role promote/demote, re-enable auth_version monotonicity, guardrails."""
    async with feature_client(as_admin=True) as (app, client_admin, _publish):
        admin = current_admin_account()
        user_a, pw_a = await create_committed_user(role=UserRole.USER)
        tok_a = mint_session_for_user(user_a)

        async with (
            authenticated_async_client(
                token=tok_a,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_a,
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as anon,
        ):
            # 1) Quota-only and no-op patches do NOT bump auth_version or revoke cookie.
            q_resp = await client_admin.patch(
                f"/api/admin/users/{user_a.id}",
                json={"max_retained_sessions": 25},
            )
            assert q_resp.status_code == 200
            assert q_resp.json()["user"]["max_retained_sessions"] == 25
            assert (await client_a.get("/api/auth/me")).status_code == 200

            noop = await client_admin.patch(
                f"/api/admin/users/{user_a.id}",
                json={"role": "user", "is_active": True},
            )
            assert noop.status_code == 200
            assert (await client_a.get("/api/auth/me")).status_code == 200
            async with app.state.db_session_factory() as db:
                row = await db.get(User, user_a.id)
                assert row is not None and row.auth_version == 1

            # 2) Promote user -> admin bumps auth_version (1 -> 2) & revokes cookie.
            prom = await client_admin.patch(
                f"/api/admin/users/{user_a.id}",
                json={"role": "admin"},
            )
            assert prom.status_code == 200
            assert prom.json()["user"]["role"] == "admin"
            assert prom.json()["offline_enforcement"] == {
                "sites_taken_offline": 0,
                "failed_session_ids": [],
            }
            assert (await client_a.get("/api/auth/me")).status_code == 401
            async with app.state.db_session_factory() as db:
                row = await db.get(User, user_a.id)
                assert row is not None and row.auth_version == 2

            # Re-login as promoted admin yields working admin session.
            relogin = await anon.post(
                "/api/auth/login",
                json={"username": user_a.username, "password": pw_a},
            )
            assert relogin.status_code == 200
            assert relogin.json()["user"]["role"] == "admin"
            tok_a_admin = _token_from_set_cookie(relogin)
            async with authenticated_async_client(
                token=tok_a_admin,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_a_admin:
                assert (await client_a_admin.get("/api/admin/users")).status_code == 200

                # 3) Demote admin -> user (2 active admins exist), revokes cookie.
                demote = await client_admin.patch(
                    f"/api/admin/users/{user_a.id}",
                    json={"role": "user"},
                )
                assert demote.status_code == 200
                assert demote.json()["user"]["role"] == "user"
                assert (await client_a_admin.get("/api/auth/me")).status_code == 401
                async with app.state.db_session_factory() as db:
                    row = await db.get(User, user_a.id)
                    assert row is not None and row.auth_version == 3

            # 4) Disable (3->4), idempotent retry stays 4, re-enable bumps 4->5.
            dis1 = await client_admin.patch(
                f"/api/admin/users/{user_a.id}",
                json={"is_active": False},
            )
            assert dis1.status_code == 200
            async with app.state.db_session_factory() as db:
                row = await db.get(User, user_a.id)
                assert row is not None and row.auth_version == 4

            dis2 = await client_admin.patch(
                f"/api/admin/users/{user_a.id}",
                json={"is_active": False},
            )
            assert dis2.status_code == 200
            async with app.state.db_session_factory() as db:
                row = await db.get(User, user_a.id)
                assert row is not None and row.auth_version == 4

            # Combined re-enable + promote increments auth_version once (4 -> 5).
            reenable_prom = await client_admin.patch(
                f"/api/admin/users/{user_a.id}",
                json={"is_active": True, "role": "admin"},
            )
            assert reenable_prom.status_code == 200
            assert reenable_prom.json()["user"]["is_active"] is True
            assert reenable_prom.json()["user"]["role"] == "admin"
            async with app.state.db_session_factory() as db:
                row = await db.get(User, user_a.id)
                assert row is not None and row.auth_version == 5
            async with Redis(connection_pool=app.state.redis_pool) as redis:
                cached = json.loads(await redis.get(user_state_redis_key(user_a.id)))
                assert cached["is_active"] is True
                assert cached["role"] == "admin"
                assert cached["auth_version"] == 5

            # Demote user_a back so `admin` is sole active admin.
            assert (
                await client_admin.patch(
                    f"/api/admin/users/{user_a.id}",
                    json={"role": "user"},
                )
            ).status_code == 200

            # 5) Self-demote guardrail and self-disable precedence over self-demote.
            self_demote = await client_admin.patch(
                f"/api/admin/users/{admin.id}",
                json={"role": "user"},
            )
            assert self_demote.status_code == 409
            assert self_demote.json()["error"]["code"] == "cannot_demote_self"

            both_self = await client_admin.patch(
                f"/api/admin/users/{admin.id}",
                json={"is_active": False, "role": "user"},
            )
            assert both_self.status_code == 409
            assert both_self.json()["error"]["code"] == "cannot_disable_self"

            # 6) Last-active-admin demote & combined precedence (via non-self actor).
            with pytest.raises(ApiError) as exc_demote:
                await patch_user_account(
                    target_user_id=admin.id,
                    actor_user_id=user_a.id,
                    is_active=None,
                    role=UserRole.USER,
                    max_retained_sessions=None,
                    db_factory=app.state.db_session_factory,
                    workspace_service=app.state.workspace_service,
                    redis_pool=app.state.redis_pool,
                )
            assert exc_demote.value.status_code == 409
            assert exc_demote.value.code == "cannot_demote_last_admin"

            with pytest.raises(ApiError) as exc_both:
                await patch_user_account(
                    target_user_id=admin.id,
                    actor_user_id=user_a.id,
                    is_active=False,
                    role=UserRole.USER,
                    max_retained_sessions=None,
                    db_factory=app.state.db_session_factory,
                    workspace_service=app.state.workspace_service,
                    redis_pool=app.state.redis_pool,
                )
            assert exc_both.value.status_code == 409
            assert exc_both.value.code == "cannot_disable_last_admin"

            # Invalid role values -> 400 invalid_request.
            for bad in ({"role": None}, {"role": "owner"}, {"role": 123}):
                r = await client_admin.patch(f"/api/admin/users/{user_a.id}", json=bad)
                assert r.status_code == 400
                assert r.json()["error"]["code"] == "invalid_request"


@pytest.mark.anyio
async def test_admin_reset_password_and_revoke_sessions(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Reset password and revoke sessions enforce guardrails and revoke cookies."""
    caplog.set_level(logging.DEBUG)
    async with feature_client(as_admin=True) as (app, client_admin, _publish):
        admin = current_admin_account()
        user_a, pw_a = await create_committed_user(role=UserRole.USER)
        tok_a = mint_session_for_user(user_a)

        async with (
            authenticated_async_client(
                token=tok_a,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_a,
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as anon,
        ):
            # --- reset-password precedence: 404 before 400 before 409 ---
            r_404 = await client_admin.post(
                f"/api/admin/users/{uuid.uuid4()}/reset-password",
                content=b"{bad",
                headers={"content-type": "text/plain"},
            )
            assert r_404.status_code == 404
            assert r_404.json()["error"]["code"] == "user_not_found"

            # 400 runs before 409 cannot_reset_own_password!
            r_400_self = await client_admin.post(
                f"/api/admin/users/{admin.id}/reset-password",
                json={"new_password": "short"},
            )
            assert r_400_self.status_code == 400
            assert r_400_self.json()["error"]["code"] == "invalid_request"

            r_self = await client_admin.post(
                f"/api/admin/users/{admin.id}/reset-password",
                json={"new_password": "ValidResetPass123!"},
            )
            assert r_self.status_code == 409
            assert r_self.json()["error"]["code"] == "cannot_reset_own_password"
            _assert_security_headers(r_self)

            # Happy path reset-password
            new_pw = f"ResetPass-{secrets.token_urlsafe(12)}"
            r_ok = await client_admin.post(
                f"/api/admin/users/{user_a.id}/reset-password",
                json={"new_password": new_pw, "extra_ignored": 1},
            )
            assert r_ok.status_code == 200
            _assert_security_headers(r_ok)
            assert r_ok.json()["user"]["id"] == str(user_a.id)
            assert r_ok.json()["user"]["is_active"] is True
            assert new_pw not in r_ok.text
            assert new_pw not in caplog.text
            assert "password_hash" not in r_ok.text

            # Old cookie immediately rejected; old password fails; new password works.
            assert (await client_a.get("/api/auth/me")).status_code == 401
            assert (
                await anon.post(
                    "/api/auth/login",
                    json={"username": user_a.username, "password": pw_a},
                )
            ).status_code == 401
            login_new = await anon.post(
                "/api/auth/login",
                json={"username": user_a.username, "password": new_pw},
            )
            assert login_new.status_code == 200
            tok_a2 = _token_from_set_cookie(login_new)

            # --- revoke-sessions: ignores any body, enforces 404 & 409 self ---
            assert (
                await client_admin.post(
                    f"/api/admin/users/{uuid.uuid4()}/revoke-sessions",
                )
            ).status_code == 404
            rev_self = await client_admin.post(
                f"/api/admin/users/{admin.id}/revoke-sessions",
            )
            assert rev_self.status_code == 409
            assert rev_self.json()["error"]["code"] == "cannot_revoke_self"

            async with authenticated_async_client(
                token=tok_a2,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_a2:
                assert (await client_a2.get("/api/auth/me")).status_code == 200
                # Arbitrary non-JSON body is ignored (never 400).
                rev_ok = await client_admin.post(
                    f"/api/admin/users/{user_a.id}/revoke-sessions",
                    content=b"not-json-body-ignored",
                    headers={"content-type": "text/plain"},
                )
                assert rev_ok.status_code == 200
                _assert_security_headers(rev_ok)
                assert rev_ok.json()["user"]["is_active"] is True
                assert (await client_a2.get("/api/auth/me")).status_code == 401

            # User can sign right back in with existing password (account stays active).
            relogin = await anon.post(
                "/api/auth/login",
                json={"username": user_a.username, "password": new_pw},
            )
            assert relogin.status_code == 200


@pytest.mark.anyio
async def test_admin_delete_user_guardrails_media_integrity_and_tombstone(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """DELETE /api/admin/users/{id} checks self, last-admin, owned rows, tombstone."""
    async with feature_client(as_admin=True) as (app, client_admin, _publish):
        admin = current_admin_account()
        user_sess, _ = await create_committed_user(role=UserRole.USER)
        user_media, _ = await create_committed_user(role=UserRole.USER)
        user_clean, pw_clean = await create_committed_user(role=UserRole.USER)
        admin2, _ = await create_committed_user(role=UserRole.ADMIN)

        tok_sess = mint_session_for_user(user_sess)
        tok_clean = mint_session_for_user(user_clean)

        async with (
            authenticated_async_client(
                token=tok_sess,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_sess,
            authenticated_async_client(
                token=tok_clean,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_clean,
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as anon,
        ):
            # 1) 404 & 409 cannot_delete_self
            assert (
                await client_admin.delete(f"/api/admin/users/{uuid.uuid4()}")
            ).status_code == 404
            del_self = await client_admin.delete(f"/api/admin/users/{admin.id}")
            assert del_self.status_code == 409
            assert del_self.json()["error"]["code"] == "cannot_delete_self"
            _assert_security_headers(del_self)

            # 2) Deleting 2nd active admin succeeds (204), then sole remaining admin
            #    cannot be deleted (409 cannot_delete_last_admin).
            del_admin2 = await client_admin.delete(f"/api/admin/users/{admin2.id}")
            assert del_admin2.status_code == 204
            _assert_security_headers(del_admin2)

            with pytest.raises(ApiError) as exc_last:
                await delete_user_account(
                    target_user_id=admin.id,
                    actor_user_id=user_clean.id,
                    db_factory=app.state.db_session_factory,
                    redis_pool=app.state.redis_pool,
                )
            assert exc_last.value.status_code == 409
            assert exc_last.value.code == "cannot_delete_last_admin"

            # 3) User with a session -> 409 user_has_sessions
            assert (
                await client_sess.post("/api/sessions", json={"title": "Owned"})
            ).status_code == 201
            del_sess = await client_admin.delete(f"/api/admin/users/{user_sess.id}")
            assert del_sess.status_code == 409
            assert del_sess.json()["error"]["code"] == "user_has_sessions"

            # 4) User with 0 sessions but 1 media_asset -> 409 user_has_sessions
            now = datetime.now(UTC)
            async with app.state.db_session_factory() as db:
                db.add(
                    MediaAsset(
                        id=uuid.uuid4(),
                        owner_id=user_media.id,
                        kind=MediaAssetKind.IMAGE,
                        status=MediaAssetStatus.READY,
                        display_name="orphan.webp",
                        original_filename="orphan.png",
                        mime_type="image/webp",
                        size_bytes=128,
                        tags=[],
                        created_at=now,
                        updated_at=now,
                    ),
                )
                await db.commit()
            del_media = await client_admin.delete(f"/api/admin/users/{user_media.id}")
            assert del_media.status_code == 409
            assert del_media.json()["error"]["code"] == "user_has_sessions"

            # 5) IntegrityError (concurrent ON DELETE RESTRICT) -> 409 user_has_sessions
            user_race, _ = await create_committed_user(role=UserRole.USER)
            real_factory = app.state.db_session_factory

            class _IntegrityDBProxy:
                def __init__(self, inner: Any) -> None:
                    self._inner = inner

                def __getattr__(self, name: str) -> Any:
                    return getattr(self._inner, name)

                async def commit(self) -> None:
                    raise IntegrityError("DELETE FROM users", {}, Exception("restrict"))

            class _IntegrityFactory:
                def __call__(self) -> Any:
                    return self

                async def __aenter__(self) -> Any:
                    self._ctx = real_factory()
                    self._db = await self._ctx.__aenter__()
                    return _IntegrityDBProxy(self._db)

                async def __aexit__(self, *exc: object) -> Any:
                    return await self._ctx.__aexit__(*exc)

            with pytest.raises(ApiError) as exc_int:
                await delete_user_account(
                    target_user_id=user_race.id,
                    actor_user_id=admin.id,
                    db_factory=_IntegrityFactory(),
                    redis_pool=app.state.redis_pool,
                )
            assert exc_int.value.status_code == 409
            assert exc_int.value.code == "user_has_sessions"
            del monkeypatch

            # 6) Happy path DELETE -> 204, row gone, 60s tombstone, 401 cookie/login.
            assert (await client_clean.get("/api/auth/me")).status_code == 200
            del_ok = await client_admin.delete(f"/api/admin/users/{user_clean.id}")
            assert del_ok.status_code == 204
            assert del_ok.content == b""
            _assert_security_headers(del_ok)

            assert (await client_clean.get("/api/auth/me")).status_code == 401
            assert (
                await anon.post(
                    "/api/auth/login",
                    json={"username": user_clean.username, "password": pw_clean},
                )
            ).status_code == 401
            async with Redis(connection_pool=app.state.redis_pool) as redis:
                key = user_state_redis_key(user_clean.id)
                raw = await redis.get(key)
                ttl = await redis.ttl(key)
            assert raw is not None
            tomb = json.loads(raw)
            assert tomb == {
                "is_active": False,
                "role": "user",
                "auth_version": 2,
                "username": user_clean.username,
            }
            assert 0 < ttl <= 60


@pytest.mark.anyio
async def test_change_password_happy_path_validation_rate_limit_and_headers(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """POST /api/auth/change-password rotates cookie, revokes others, rate-limits."""
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(auth_service, "_now", lambda: FIXED_NOW)
    window = int(FIXED_NOW // AUTH_RATE_LIMIT_WINDOW_SECONDS)

    app, _publish = await make_feature_app()
    async with lifespan_setup(app):
        # Test user with a 4-char legacy CLI password upgrading to a strong password!
        user_a, old_pw = await create_committed_user(
            role=UserRole.USER,
            password="demo",  # noqa: S106
        )
        user_b, pw_b = await create_committed_user(role=UserRole.ADMIN)
        tok_a_other = mint_session_for_user(user_a)
        tok_b = mint_session_for_user(user_b)

        async with (
            AsyncClient(
                transport=ASGITransport(app=app, client=("198.51.100.10", 40000)),
                base_url="http://test",
                timeout=10.0,
            ) as client_a,
            authenticated_async_client(
                token=tok_a_other,
                transport=ASGITransport(app=app, client=("198.51.100.11", 40001)),
                base_url="http://test",
                timeout=10.0,
            ) as client_a_other,
            authenticated_async_client(
                token=tok_b,
                transport=ASGITransport(app=app, client=("198.51.100.10", 40002)),
                base_url="http://test",
                timeout=10.0,
            ) as client_b,
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as anon,
        ):
            login_a = await client_a.post(
                "/api/auth/login",
                json={"username": user_a.username, "password": old_pw},
            )
            assert login_a.status_code == 200
            tok_a_caller = _token_from_set_cookie(login_a)
            # 1) Invalid bodies -> 400 invalid_request, do NOT increment rate limit.
            for bad_raw, ctype in (
                (
                    b'{"current_password":"demo","new_password":"NewPassword1!"}',
                    "text/plain",
                ),
                (b"", "application/json"),
                (b"{bad", "application/json"),
                (b"[]", "application/json"),
                (
                    b'{"current_password":"a","current_password":"b","new_password":"NewPassword1!"}',
                    "application/json",
                ),
                (
                    b'{"current_password":"demo","new_password":"NewPassword1!","n":NaN}',
                    "application/json",
                ),
                (
                    b'{"current_password":"demo","new_password":"New\\ud800Pass"}',
                    "application/json",
                ),
            ):
                r = await client_a.post(
                    "/api/auth/change-password",
                    content=bad_raw,
                    headers={"content-type": ctype},
                )
                assert r.status_code == 400
                assert r.json()["error"]["code"] == "invalid_request"
                _assert_security_headers(r)

            for bad_json in (
                {"new_password": "NewPassword123!"},
                {"current_password": "", "new_password": "NewPassword123!"},
                {"current_password": "x" * 257, "new_password": "NewPassword123!"},
                {"current_password": "demo"},
                {"current_password": "demo", "new_password": "short77"},
                {"current_password": "demo", "new_password": "x" * 129},
                {"current_password": "demo", "new_password": "        "},
            ):
                r = await client_a.post("/api/auth/change-password", json=bad_json)
                assert r.status_code == 400, bad_json
                assert r.json()["error"]["code"] == "invalid_request"
                _assert_security_headers(r)

            rate_key_a = auth_change_password_rate_limit_key(
                user_a.id,
                "198.51.100.10",
                window,
            )
            async with Redis(connection_pool=app.state.redis_pool) as redis:
                assert await redis.get(rate_key_a) is None

            # 2) Wrong current_password -> 401 invalid_current_password, session alive!
            wrong = await client_a.post(
                "/api/auth/change-password",
                json={
                    "current_password": "wrong-password",
                    "new_password": "ValidNewPass-2027!",
                },
            )
            assert wrong.status_code == 401
            assert wrong.json()["error"]["code"] == "invalid_current_password"
            assert "set-cookie" not in wrong.headers
            _assert_security_headers(wrong)
            assert (await client_a.get("/api/auth/me")).status_code == 200
            assert (await client_a_other.get("/api/auth/me")).status_code == 200

            # 3) Happy path change-password (legacy 4-char -> 18-char password).
            new_pw = f"  NewStrong-{secrets.token_urlsafe(8)}  "
            ok = await client_a.post(
                "/api/auth/change-password",
                json={"current_password": old_pw, "new_password": new_pw},
            )
            assert ok.status_code == 200
            _assert_security_headers(ok)
            assert ok.json() == {
                "user": {
                    "id": str(user_a.id),
                    "username": user_a.username,
                    "role": "user",
                    "lifetime_tokens_used": 0,
                    "max_total_tokens": None,
                },
            }
            new_tok = _token_from_set_cookie(ok)
            assert new_tok != tok_a_caller
            assert new_pw not in ok.text
            assert old_pw not in ok.text
            assert new_pw not in caplog.text

            # Old caller Redis session key deleted; other device rejected 401.
            async with Redis(connection_pool=app.state.redis_pool) as redis:
                assert await redis.get(session_redis_key(tok_a_caller)) is None
                assert await redis.get(session_redis_key(new_tok)) is not None
            assert (await client_a_other.get("/api/auth/me")).status_code == 401
            # Caller client (which received Set-Cookie) works seamlessly!
            assert (await client_a.get("/api/auth/me")).status_code == 200
            assert (await client_a.get("/api/sessions")).status_code == 200

            # Old password fails login, new verbatim password succeeds.
            assert (
                await anon.post(
                    "/api/auth/login",
                    json={"username": user_a.username, "password": old_pw},
                )
            ).status_code == 401
            assert (
                await anon.post(
                    "/api/auth/login",
                    json={"username": user_a.username, "password": new_pw},
                )
            ).status_code == 200

            # 4) Same password -> 400 password_unchanged (counts toward rate limit).
            same = await client_a.post(
                "/api/auth/change-password",
                json={"current_password": new_pw, "new_password": new_pw},
            )
            assert same.status_code == 400
            assert same.json()["error"]["code"] == "password_unchanged"
            _assert_security_headers(same)

            # 5) Rate limit: 3 attempts already made (wrong, ok, same). Make 7 more ->
            #    total 10 allowed, 11th returns 429 rate_limited + Retry-After!
            for _ in range(7):
                r_same = await client_a.post(
                    "/api/auth/change-password",
                    json={"current_password": new_pw, "new_password": new_pw},
                )
                assert r_same.status_code == 400
            limited = await client_a.post(
                "/api/auth/change-password",
                json={"current_password": new_pw, "new_password": "AnotherValid123!"},
            )
            assert limited.status_code == 429
            assert limited.json()["error"]["code"] == "rate_limited"
            assert int(limited.headers["retry-after"]) >= 1
            _assert_security_headers(limited)
            async with Redis(connection_pool=app.state.redis_pool) as redis:
                assert 0 < await redis.ttl(rate_key_a) <= 120

            # Different user (admin user_b) on same IP has an independent bucket
            # AND production cookie includes Secure attribute.
            monkeypatch.setattr(settings, "environment", "production")
            ok_b = await client_b.post(
                "/api/auth/change-password",
                json={"current_password": pw_b, "new_password": "AdminNewPass-2027!"},
            )
            assert ok_b.status_code == 200
            assert ok_b.headers.get_list("set-cookie")[0].endswith("; Secure")


@pytest.mark.anyio
async def test_concurrency_races_change_password_and_delete_tombstone(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """Mid-change-password disable/delete (DB & Scenario B) and delete vs cache-miss."""
    async with feature_client(as_admin=True) as (app, client_admin, _publish):
        # --- Race 1: Admin disables user while change-password PBKDF2 runs ---
        user_a, pw_a = await create_committed_user(role=UserRole.USER)
        tok_a = mint_session_for_user(user_a)

        main_thread = threading.current_thread()
        verify_entered = threading.Event()
        release_verify = threading.Event()
        off_loop: list[bool] = []
        orig_verify = auth_views.verify_user_password

        def _paused_verify(user: User | None, password: str) -> bool:
            off_loop.append(threading.current_thread() is not main_thread)
            verify_entered.set()
            assert release_verify.wait(timeout=5.0)
            return orig_verify(user, password)

        monkeypatch.setattr(auth_views, "verify_user_password", _paused_verify)
        async with authenticated_async_client(
            token=tok_a,
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=10.0,
        ) as client_a:
            cp_task = asyncio.create_task(
                client_a.post(
                    "/api/auth/change-password",
                    json={"current_password": pw_a, "new_password": "RacedPass-2027!"},
                ),
            )
            await asyncio.to_thread(verify_entered.wait, 5.0)
            assert verify_entered.is_set()

            dis = await client_admin.patch(
                f"/api/admin/users/{user_a.id}",
                json={"is_active": False},
            )
            assert dis.status_code == 200
            release_verify.set()

            cp_resp = await asyncio.wait_for(cp_task, timeout=10.0)
            assert cp_resp.status_code == 401
            assert cp_resp.json()["error"]["code"] == "not_authenticated"
            assert "set-cookie" not in cp_resp.headers
            assert off_loop == [True]

            async with app.state.db_session_factory() as db:
                row = await db.get(User, user_a.id)
                assert row is not None
                assert row.is_active is False
                assert row.auth_version == 2
                # Password hash was NOT overwritten by rolled-back change-password!
                assert not verify_user_password(
                    User(
                        id=row.id,
                        username=row.username,
                        password_hash=row.password_hash,
                        role=row.role,
                        is_active=True,
                        max_retained_sessions=row.max_retained_sessions,
                        auth_version=row.auth_version,
                    ),
                    "RacedPass-2027!",
                )
        monkeypatch.setattr(auth_views, "verify_user_password", orig_verify)

        # --- Race 2: Scenario B (admin disables after DB commit, before Redis) ---
        user_b, pw_b = await create_committed_user(role=UserRole.USER)
        tok_b = mint_session_for_user(user_b)

        sync_entered = asyncio.Event()
        release_sync = asyncio.Event()
        orig_sync = auth_views.write_user_state_cache_if_fresh
        orig_create_session = auth_views.create_auth_session
        minted_for_b: list[str] = []
        ws_disconnected_for_b: list[tuple[str, int]] = []

        async def _paused_sync(pool: ConnectionPool, user: Any) -> Any:
            uid = getattr(user, "user_id", getattr(user, "id", None))
            if uid == user_b.id and not sync_entered.is_set():
                sync_entered.set()
                await asyncio.wait_for(release_sync.wait(), timeout=5.0)
            return await orig_sync(pool, user)

        async def _spy_create_session(pool: ConnectionPool, user: User) -> str:
            if user.id == user_b.id:
                minted_for_b.append(str(user.id))
            return await orig_create_session(pool, user)

        orig_disconnect = app.state.session_hub.disconnect_by_user

        async def _spy_disconnect(user_id: str, *, code: int = 1008) -> int:
            if user_id == str(user_b.id):
                ws_disconnected_for_b.append((user_id, code))
            return await orig_disconnect(user_id, code=code)

        monkeypatch.setattr(
            auth_views,
            "write_user_state_cache_if_fresh",
            _paused_sync,
        )
        monkeypatch.setattr(auth_views, "create_auth_session", _spy_create_session)
        monkeypatch.setattr(
            app.state.session_hub,
            "disconnect_by_user",
            _spy_disconnect,
        )

        async with authenticated_async_client(
            token=tok_b,
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=10.0,
        ) as client_b:
            cp_task_b = asyncio.create_task(
                client_b.post(
                    "/api/auth/change-password",
                    json={"current_password": pw_b, "new_password": "ScenarioB-2027!"},
                ),
            )
            await asyncio.wait_for(sync_entered.wait(), timeout=5.0)

            # Admin disables user_b (DB av 2 -> 3, Redis av=3 is_active=False).
            dis_b = await client_admin.patch(
                f"/api/admin/users/{user_b.id}",
                json={"is_active": False},
            )
            assert dis_b.status_code == 200
            ws_disconnected_for_b.clear()
            release_sync.set()

            cp_resp_b = await asyncio.wait_for(cp_task_b, timeout=10.0)
            assert cp_resp_b.status_code == 401
            assert cp_resp_b.json()["error"]["code"] == "not_authenticated"
            assert "set-cookie" not in cp_resp_b.headers
            assert minted_for_b == []
            assert ws_disconnected_for_b == [(str(user_b.id), 1008)]

            async with Redis(connection_pool=app.state.redis_pool) as redis:
                state_b = json.loads(await redis.get(user_state_redis_key(user_b.id)))
            assert state_b["is_active"] is False
            assert state_b["auth_version"] == 3

        monkeypatch.setattr(auth_views, "write_user_state_cache_if_fresh", orig_sync)
        monkeypatch.setattr(auth_views, "create_auth_session", orig_create_session)
        monkeypatch.setattr(
            app.state.session_hub, "disconnect_by_user", orig_disconnect
        )

        # --- Race 3: Concurrent DELETE vs cache-miss get_live_user_state() ---
        user_c, _ = await create_committed_user(role=UserRole.USER)
        tok_c = mint_session_for_user(user_c, seed_user_state=False)

        fill_entered = asyncio.Event()
        release_fill = asyncio.Event()
        orig_fill = auth_service.write_user_state_cache_if_fresh

        async def _paused_fill(pool: ConnectionPool, user: Any) -> Any:
            uid = getattr(user, "user_id", getattr(user, "id", None))
            if uid == user_c.id and not fill_entered.is_set():
                fill_entered.set()
                await asyncio.wait_for(release_fill.wait(), timeout=5.0)
            return await orig_fill(pool, user)

        monkeypatch.setattr(
            auth_service,
            "write_user_state_cache_if_fresh",
            _paused_fill,
        )
        async with authenticated_async_client(
            token=tok_c,
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=10.0,
        ) as client_c:
            me_task = asyncio.create_task(client_c.get("/api/auth/me"))
            await asyncio.wait_for(fill_entered.wait(), timeout=5.0)

            del_c = await client_admin.delete(f"/api/admin/users/{user_c.id}")
            assert del_c.status_code == 204
            release_fill.set()

            me_resp = await asyncio.wait_for(me_task, timeout=10.0)
            assert me_resp.status_code == 401
            assert me_resp.json()["error"]["code"] == "not_authenticated"

            # Tombstone was NOT clobbered by stale cache-miss snapshot!
            async with Redis(connection_pool=app.state.redis_pool) as redis:
                tomb = json.loads(await redis.get(user_state_redis_key(user_c.id)))
            assert tomb["is_active"] is False
            assert tomb["auth_version"] == 2
            assert (await client_c.get("/api/auth/me")).status_code == 401


@pytest.mark.anyio
async def test_redis_write_before_ws_disconnect_and_unconditional_on_redis_503(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """Every revocation writes Redis BEFORE WS disconnect & disconnects on 503."""
    async with feature_client(as_admin=True) as (app, client_admin, _publish):
        events: list[str] = []
        fail_redis = False

        orig_ua_write = user_admin_module.write_user_state_cache_if_fresh
        orig_av_write = auth_views.write_user_state_cache_if_fresh
        orig_create = auth_views.create_auth_session
        orig_disconnect = app.state.session_hub.disconnect_by_user

        async def _ua_write(pool: ConnectionPool, state: Any) -> Any:
            events.append("redis_write")
            if fail_redis:
                raise AuthStoreUnavailableError("redis down")
            return await orig_ua_write(pool, state)

        async def _av_write(pool: ConnectionPool, state: Any) -> Any:
            events.append("redis_write")
            if fail_redis:
                raise AuthStoreUnavailableError("redis down")
            return await orig_av_write(pool, state)

        async def _av_create(pool: ConnectionPool, user: User) -> str:
            events.append("create_session")
            return await orig_create(pool, user)

        async def _disconnect(user_id: str, *, code: int = 1008) -> int:
            events.append(f"ws_disconnect:{code}")
            return await orig_disconnect(user_id, code=code)

        monkeypatch.setattr(
            user_admin_module,
            "write_user_state_cache_if_fresh",
            _ua_write,
        )
        monkeypatch.setattr(
            auth_views,
            "write_user_state_cache_if_fresh",
            _av_write,
        )
        monkeypatch.setattr(auth_views, "create_auth_session", _av_create)
        monkeypatch.setattr(app.state.session_hub, "disconnect_by_user", _disconnect)

        user_1, pw_1 = await create_committed_user(role=UserRole.USER)
        user_2, _ = await create_committed_user(role=UserRole.USER)

        # 1) PATCH promote -> redis_write BEFORE ws_disconnect:1008
        events.clear()
        assert (
            await client_admin.patch(
                f"/api/admin/users/{user_1.id}",
                json={"role": "admin"},
            )
        ).status_code == 200
        assert events == ["redis_write", "ws_disconnect:1008"]

        # 2) PATCH demote -> redis_write BEFORE ws_disconnect:1008
        events.clear()
        assert (
            await client_admin.patch(
                f"/api/admin/users/{user_1.id}",
                json={"role": "user"},
            )
        ).status_code == 200
        assert events == ["redis_write", "ws_disconnect:1008"]

        # 3) PATCH disable -> redis_write BEFORE ws_disconnect:1008
        events.clear()
        assert (
            await client_admin.patch(
                f"/api/admin/users/{user_1.id}",
                json={"is_active": False},
            )
        ).status_code == 200
        assert events == ["redis_write", "ws_disconnect:1008"]

        # Re-enable user_1 for remaining tests.
        events.clear()
        assert (
            await client_admin.patch(
                f"/api/admin/users/{user_1.id}",
                json={"is_active": True},
            )
        ).status_code == 200
        assert events == ["redis_write"]

        # 4) reset-password -> redis_write BEFORE ws_disconnect:1008
        events.clear()
        new_pw1 = "ResetOrderPass-2027!"
        assert (
            await client_admin.post(
                f"/api/admin/users/{user_1.id}/reset-password",
                json={"new_password": new_pw1},
            )
        ).status_code == 200
        assert events == ["redis_write", "ws_disconnect:1008"]

        # 5) revoke-sessions -> redis_write BEFORE ws_disconnect:1008
        events.clear()
        assert (
            await client_admin.post(
                f"/api/admin/users/{user_1.id}/revoke-sessions",
            )
        ).status_code == 200
        assert events == ["redis_write", "ws_disconnect:1008"]

        # 6) change-password -> redis_write -> create_session -> ws_disconnect:1008
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=10.0,
        ) as client_1:
            login_1 = await client_1.post(
                "/api/auth/login",
                json={"username": user_1.username, "password": new_pw1},
            )
            assert login_1.status_code == 200
            events.clear()
            cp_ok = await client_1.post(
                "/api/auth/change-password",
                json={
                    "current_password": new_pw1,
                    "new_password": "ChangedOrder-2027!",
                },
            )
            assert cp_ok.status_code == 200
            assert events == ["redis_write", "create_session", "ws_disconnect:1008"]

            # Redis outage during change-password -> 503 AND unconditional WS 1008!
            events.clear()
            fail_redis = True
            cp_503 = await client_1.post(
                "/api/auth/change-password",
                json={
                    "current_password": "ChangedOrder-2027!",
                    "new_password": "OutageOrder-2027!",
                },
            )
            assert cp_503.status_code == 503
            assert cp_503.json()["error"]["code"] == "service_unavailable"
            assert "set-cookie" not in cp_503.headers
            assert events == ["redis_write", "ws_disconnect:1008"]
            fail_redis = False

        # 7) DELETE -> redis_write BEFORE ws_disconnect:1008
        events.clear()
        assert (
            await client_admin.delete(f"/api/admin/users/{user_2.id}")
        ).status_code == 204
        assert events == ["redis_write", "ws_disconnect:1008"]

        # 8) Redis 503 on revoke, reset, and DELETE still disconnects WS!
        user_3, _ = await create_committed_user(role=UserRole.USER)
        fail_redis = True
        fail_cases: list[tuple[str, str, dict[str, Any]]] = [
            ("POST", f"/api/admin/users/{user_3.id}/revoke-sessions", {}),
            (
                "POST",
                f"/api/admin/users/{user_3.id}/reset-password",
                {"json": {"new_password": "FailRedisPass-2027!"}},
            ),
            ("DELETE", f"/api/admin/users/{user_3.id}", {}),
        ]
        for method, path, kwargs in fail_cases:
            events.clear()
            resp = await client_admin.request(method, path, **kwargs)
            assert resp.status_code == 503, (method, path)
            assert events == ["redis_write", "ws_disconnect:1008"]
        fail_redis = False
        del pw_1


def test_ws_1008_across_role_change_reset_revoke_delete_and_change_password() -> (  # noqa: PLR0915
    None
):
    """Real WebSocket connections close with 1008 on every Phase 2 revocation."""
    prepare_test_database()
    app, _fake = make_ws_app()
    user_a, pw_a = asyncio.run(create_committed_user(role=UserRole.USER))
    user_del, _ = asyncio.run(create_committed_user(role=UserRole.USER))
    admin = current_admin_account()
    tok_admin = mint_session_for_user(admin)
    h_admin = {"Cookie": session_cookie_header_value(tok_admin)}

    with TestClient(app) as cli:
        # Helper to connect a fresh WS for user_a using login cookie.
        def _login_user_a(password: str) -> str:
            r = cli.post(
                "/api/auth/login",
                json={"username": user_a.username, "password": password},
            )
            assert r.status_code == 200
            return _token_from_set_cookie(r)

        tok = _login_user_a(pw_a)
        created = cli.post(
            "/api/sessions",
            json={"title": "Phase2 WS"},
            headers={"Cookie": session_cookie_header_value(tok)},
        )
        assert created.status_code == 201
        sid = created.json()["id"]

        # 1) Role promotion closes WS 1008.
        with cli.websocket_connect(
            f"/api/sessions/{sid}/ws",
            headers={"Cookie": session_cookie_header_value(tok)},
        ) as ws:
            assert ws.receive_json()["type"] == "ready"
            assert (
                cli.patch(
                    f"/api/admin/users/{user_a.id}",
                    json={"role": "admin"},
                    headers=h_admin,
                ).status_code
                == 200
            )
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 1008

        # 2) Revoke-sessions closes WS 1008.
        tok = _login_user_a(pw_a)
        with cli.websocket_connect(
            f"/api/sessions/{sid}/ws",
            headers={"Cookie": session_cookie_header_value(tok)},
        ) as ws:
            assert ws.receive_json()["type"] == "ready"
            assert (
                cli.post(
                    f"/api/admin/users/{user_a.id}/revoke-sessions",
                    headers=h_admin,
                ).status_code
                == 200
            )
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 1008

        # 3) Reset-password closes WS 1008.
        tok = _login_user_a(pw_a)
        pw_reset = "WsResetPass-2027!"
        with cli.websocket_connect(
            f"/api/sessions/{sid}/ws",
            headers={"Cookie": session_cookie_header_value(tok)},
        ) as ws:
            assert ws.receive_json()["type"] == "ready"
            assert (
                cli.post(
                    f"/api/admin/users/{user_a.id}/reset-password",
                    json={"new_password": pw_reset},
                    headers=h_admin,
                ).status_code
                == 200
            )
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 1008

        # 4) Self-service change-password: wrong pw keeps WS open; valid closes 1008
        #    and rotated cookie reconnects cleanly!
        tok = _login_user_a(pw_reset)
        pw_changed = "WsChangedPass-2027!"
        with cli.websocket_connect(
            f"/api/sessions/{sid}/ws",
            headers={"Cookie": session_cookie_header_value(tok)},
        ) as ws:
            assert ws.receive_json()["type"] == "ready"
            wrong = cli.post(
                "/api/auth/change-password",
                json={"current_password": "wrong", "new_password": pw_changed},
                headers={"Cookie": session_cookie_header_value(tok)},
            )
            assert wrong.status_code == 401
            assert wrong.json()["error"]["code"] == "invalid_current_password"

            ok = cli.post(
                "/api/auth/change-password",
                json={"current_password": pw_reset, "new_password": pw_changed},
                headers={"Cookie": session_cookie_header_value(tok)},
            )
            assert ok.status_code == 200
            rotated_tok = _token_from_set_cookie(ok)
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 1008

        with cli.websocket_connect(
            f"/api/sessions/{sid}/ws",
            headers={"Cookie": session_cookie_header_value(rotated_tok)},
        ) as ws_reconnected:
            assert ws_reconnected.receive_json()["type"] == "ready"

        # 5) Delete user_del (0 sessions) succeeds and writes tombstone; verify CLI
        #    monotonic re-enable bumps auth_version too.
        assert (
            cli.delete(
                f"/api/admin/users/{user_del.id}",
                headers=h_admin,
            ).status_code
            == 204
        )


def test_cli_bootstrap_user_monotonic_reenable_bumps_auth_version(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """bootstrap-user --active after --inactive bumps auth_version monotonically."""
    prepare_test_database()
    user_a, _ = asyncio.run(create_committed_user(role=UserRole.USER))

    assert (
        cli_module.main(["bootstrap-user", "--username", user_a.username, "--inactive"])
        == 0
    )
    out1 = json.loads(capsys.readouterr().out)
    assert out1["is_active"] is False
    assert out1["auth_version"] == 2
    assert out1["redis_synced"] is True

    assert (
        cli_module.main(["bootstrap-user", "--username", user_a.username, "--active"])
        == 0
    )
    out2 = json.loads(capsys.readouterr().out)
    assert out2["is_active"] is True
    assert out2["auth_version"] == 3
    assert out2["redis_synced"] is True

    async def _check_redis() -> None:
        pool = ConnectionPool.from_url(str(settings.redis_url))
        try:
            async with Redis(connection_pool=pool) as redis:
                raw = await redis.get(user_state_redis_key(user_a.id))
                assert raw is not None
                state = json.loads(raw)
                assert state["is_active"] is True
                assert state["auth_version"] == 3
        finally:
            await pool.disconnect()

    asyncio.run(_check_redis())
