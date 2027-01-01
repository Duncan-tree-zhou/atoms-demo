"""Cross-tenant 30-route 404 matrix, Admin RBAC 403 matrix, P0 hardening, quotas."""

from __future__ import annotations

import asyncio
import hashlib
import io
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
from pytest import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from starlette.testclient import WebSocketDenialResponse

from atoms_backend.db.models.media_model import MediaBlob
from atoms_backend.db.models.user_model import UserRole
from atoms_backend.settings import settings
from atoms_backend.web.application import get_app
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import (
    authenticated_async_client,
    authenticated_test_client,
    create_committed_user,
    current_admin_account,
    mint_session_for_user,
    session_cookie_header_value,
)
from tests.feature_helpers import make_feature_app
from tests.ws_helpers import (
    create_ws_session,
    make_ws_app,
    prepare_test_database,
    seed_pending_plan,
)


def _make_png_bytes(width: int = 32, height: int = 32) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (40, 120, 200)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.anyio
async def test_cross_tenant_404_anti_enumeration_matrix_all_30_session_routes() -> None:
    """All 29 HTTP routes + 1 WS under /api/sessions/* return 404 for non-owners.

    Verifies strict anti-enumeration for BOTH another standard user AND an admin
    account (Builder workspace is strictly personal).
    """
    app, _publish = await make_feature_app()
    async with lifespan_setup(app):
        user_a, _ = await create_committed_user(role=UserRole.USER)
        user_b, _ = await create_committed_user(role=UserRole.USER)
        admin = current_admin_account()
        token_a = mint_session_for_user(user_a)
        token_b = mint_session_for_user(user_b)
        token_admin = mint_session_for_user(admin)

        async with (
            authenticated_async_client(
                token=token_a,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_a,
            authenticated_async_client(
                token=token_b,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_b,
            authenticated_async_client(
                token=token_admin,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_admin,
        ):
            # User A creates a session + upload + ready asset + pending plan.
            created = await client_a.post("/api/sessions", json={"title": "User A App"})
            assert created.status_code == 201
            sid = created.json()["id"]

            # Seed one open upload and one ready asset on User A's session.
            png = _make_png_bytes()
            sha = hashlib.sha256(png).hexdigest()
            init_ready = await client_a.post(
                f"/api/sessions/{sid}/assets/uploads",
                json={
                    "filename": "a.png",
                    "size_bytes": len(png),
                    "declared_mime": "image/png",
                    "sha256": sha,
                },
            )
            assert init_ready.status_code == 201
            ready_upload_id = init_ready.json()["upload_id"]
            asset_id = init_ready.json()["asset_id"]
            part = await client_a.put(
                f"/api/sessions/{sid}/assets/uploads/{ready_upload_id}/parts/1",
                content=png,
                headers={"content-type": "application/octet-stream"},
            )
            assert part.status_code == 200
            done = await client_a.post(
                f"/api/sessions/{sid}/assets/uploads/{ready_upload_id}/complete",
                json={},
            )
            assert done.status_code in {201, 202}

            init_open = await client_a.post(
                f"/api/sessions/{sid}/assets/uploads",
                json={
                    "filename": "open.png",
                    "size_bytes": len(png),
                    "declared_mime": "image/png",
                },
            )
            assert init_open.status_code == 201
            open_upload_id = init_open.json()["upload_id"]

            plan_id = str(uuid.uuid4())

            # 1) GET /api/sessions lists ONLY caller's own sessions (including admin).
            list_a = await client_a.get("/api/sessions")
            assert [s["id"] for s in list_a.json()["sessions"]] == [sid]
            list_b = await client_b.get("/api/sessions")
            assert list_b.json()["sessions"] == []
            list_admin = await client_admin.get("/api/sessions")
            assert list_admin.json()["sessions"] == []

            # 2) All 27 session-scoped /api/sessions/{id}/* HTTP routes -> 404!
            #    (Combined with POST /api/sessions & GET /api/sessions = 29 HTTP routes)
            session_routes: list[tuple[str, str, dict[str, Any]]] = [
                ("GET", f"/api/sessions/{sid}", {}),
                ("PATCH", f"/api/sessions/{sid}", {"json": {"title": "Hijacked"}}),
                ("DELETE", f"/api/sessions/{sid}", {}),
                ("GET", f"/api/sessions/{sid}/messages", {}),
                ("GET", f"/api/sessions/{sid}/transcript.md", {}),
                ("GET", f"/api/sessions/{sid}/turns", {}),
                ("POST", f"/api/sessions/{sid}/plans/{plan_id}/approve", {}),
                ("POST", f"/api/sessions/{sid}/publish", {}),
                ("POST", f"/api/sessions/{sid}/delete", {}),
                ("GET", f"/api/sessions/{sid}/config", {}),
                (
                    "PUT",
                    f"/api/sessions/{sid}/config",
                    {"json": {"route_names": ["hijack"]}},
                ),
                ("GET", f"/api/sessions/{sid}/share", {}),
                ("GET", f"/api/sessions/{sid}/share/qr", {}),
                ("GET", f"/api/sessions/{sid}/notifications", {}),
                (
                    "PUT",
                    f"/api/sessions/{sid}/notifications",
                    {
                        "json": {
                            "webhooks": [],
                            "email": {"enabled": False, "recipients": []},
                        },
                    },
                ),
                ("GET", f"/api/sessions/{sid}/data", {}),
                ("GET", f"/api/sessions/{sid}/data/stats", {}),
                ("GET", f"/api/sessions/{sid}/data/export.csv", {}),
                ("GET", f"/api/sessions/{sid}/assets", {}),
                (
                    "POST",
                    f"/api/sessions/{sid}/assets/uploads",
                    {
                        "json": {
                            "filename": "x.png",
                            "size_bytes": 10,
                            "declared_mime": "image/png",
                        },
                    },
                ),
                (
                    "PUT",
                    f"/api/sessions/{sid}/assets/uploads/{open_upload_id}/parts/1",
                    {
                        "content": b"1234",
                        "headers": {"content-type": "application/octet-stream"},
                    },
                ),
                (
                    "POST",
                    f"/api/sessions/{sid}/assets/uploads/{open_upload_id}/complete",
                    {"json": {}},
                ),
                (
                    "DELETE",
                    f"/api/sessions/{sid}/assets/uploads/{open_upload_id}",
                    {},
                ),
                ("GET", f"/api/sessions/{sid}/assets/{asset_id}", {}),
                (
                    "PATCH",
                    f"/api/sessions/{sid}/assets/{asset_id}",
                    {"json": {"display_name": "Hijacked"}},
                ),
                ("DELETE", f"/api/sessions/{sid}/assets/{asset_id}", {}),
                ("GET", f"/api/sessions/{sid}/assets/{asset_id}/content", {}),
            ]
            assert len(session_routes) == 27

            for caller_name, caller in (("user_b", client_b), ("admin", client_admin)):
                for method, path, kwargs in session_routes:
                    resp = await caller.request(method, path, **kwargs)
                    assert resp.status_code == 404, (
                        caller_name,
                        method,
                        path,
                        resp.status_code,
                        resp.text,
                    )
                    assert resp.json()["error"]["code"] == "session_not_found", (
                        caller_name,
                        method,
                        path,
                        resp.json(),
                    )

            # Verify User A's session is completely untouched.
            still_ok = await client_a.get(f"/api/sessions/{sid}")
            assert still_ok.status_code == 200
            assert still_ok.json()["title"] == "User A App"


def test_cross_tenant_websocket_upgrade_denied_404_before_accept() -> None:
    """Route 30: WS /api/sessions/{id}/ws returns HTTP 404 for non-owners & admin."""
    prepare_test_database()
    app, _fake = make_ws_app()
    user_a, _ = asyncio.run(create_committed_user(role=UserRole.USER))
    user_b, _ = asyncio.run(create_committed_user(role=UserRole.USER))
    token_a = mint_session_for_user(user_a)
    token_b = mint_session_for_user(user_b)
    token_admin = mint_session_for_user(current_admin_account())

    with authenticated_test_client(app, token=token_a) as client_a:
        session = create_ws_session(client_a, "Owner A WS")
        sid = session["id"]
        with client_a.websocket_connect(f"/api/sessions/{sid}/ws") as ws_a:
            ready = ws_a.receive_json()
            assert ready["type"] == "ready"
            assert ready["session"]["id"] == sid

    for intruder_token in (token_b, token_admin):
        with authenticated_test_client(app, token=intruder_token) as intruder:
            with (
                pytest.raises(WebSocketDenialResponse) as exc_info,
                intruder.websocket_connect(f"/api/sessions/{sid}/ws") as ws,
            ):
                ws.receive_json()
            denial = exc_info.value
            assert denial.status_code == 404
            assert denial.json()["error"]["code"] == "session_not_found"


@pytest.mark.anyio
async def test_admin_rbac_401_and_403_matrix_across_all_admin_routes() -> None:
    """Every /api/admin/* and /api/usage/sessions enforces 401 -> 403 -> handler."""
    app, _publish = await make_feature_app()
    async with lifespan_setup(app):
        user_a, _ = await create_committed_user(role=UserRole.USER)
        token_a = mint_session_for_user(user_a)
        invalid_uuid = "not-a-uuid"
        admin_routes: list[tuple[str, str, dict[str, Any]]] = [
            ("GET", "/api/usage/sessions?owner_id=bad", {}),
            ("GET", "/api/admin/usage/sessions?owner_id=bad", {}),
            ("GET", "/api/admin/overview", {}),
            ("GET", "/api/admin/sessions?status=invalid", {}),
            ("GET", f"/api/admin/sessions/{invalid_uuid}", {}),
            ("GET", f"/api/admin/sessions/{invalid_uuid}/messages", {}),
            ("GET", f"/api/admin/sessions/{invalid_uuid}/transcript.md", {}),
            ("GET", f"/api/admin/sessions/{invalid_uuid}/data?limit=bad", {}),
            ("GET", f"/api/admin/sessions/{invalid_uuid}/data/stats", {}),
            (
                "GET",
                f"/api/admin/sessions/{invalid_uuid}/data/export.csv?collection=BAD",
                {},
            ),
            ("POST", f"/api/admin/sessions/{invalid_uuid}/delete", {}),
            ("DELETE", f"/api/admin/sessions/{invalid_uuid}", {}),
            ("GET", "/api/admin/users", {}),
            (
                "POST",
                "/api/admin/users",
                {"content": b"{invalid", "headers": {"content-type": "text/plain"}},
            ),
            (
                "PATCH",
                f"/api/admin/users/{invalid_uuid}",
                {"content": b"{invalid", "headers": {"content-type": "text/plain"}},
            ),
            (
                "POST",
                f"/api/admin/users/{invalid_uuid}/reset-password",
                {"content": b"{invalid", "headers": {"content-type": "text/plain"}},
            ),
            (
                "POST",
                f"/api/admin/users/{invalid_uuid}/revoke-sessions",
                {"content": b"{invalid", "headers": {"content-type": "text/plain"}},
            ),
            ("DELETE", f"/api/admin/users/{invalid_uuid}", {}),
        ]

        async with (
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=5.0,
            ) as anon,
            authenticated_async_client(
                token=token_a,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=5.0,
            ) as std_user,
        ):
            for method, path, kwargs in admin_routes:
                unauth = await anon.request(method, path, **kwargs)
                assert unauth.status_code == 401, (method, path, unauth.status_code)
                assert unauth.json()["error"]["code"] == "not_authenticated"
                assert unauth.headers.get("cache-control") == "no-store"
                assert unauth.headers.get("x-content-type-options") == "nosniff"

                # 403 MUST take precedence over invalid UUIDs, bad queries, bad bodies.
                forbid = await std_user.request(method, path, **kwargs)
                assert forbid.status_code == 403, (method, path, forbid.status_code)
                assert forbid.json() == {
                    "error": {
                        "code": "forbidden",
                        "message": "Admin access required.",
                    },
                }
                assert forbid.headers.get("cache-control") == "no-store"
                assert forbid.headers.get("x-content-type-options") == "nosniff"


@pytest.mark.anyio
async def test_p0_scaffold_removed_and_production_openapi_disabled(
    monkeypatch: MonkeyPatch,
    test_redis_pool: Any,
    dbsession: Any,
) -> None:
    """Scaffold routes are gone and /api/docs|/redoc|/openapi.json off in prod."""
    from atoms_backend.db.dependencies import get_db_session
    from atoms_backend.services.redis.dependency import get_redis_pool

    # Non-production: docs/openapi enabled (still auth-gated).
    monkeypatch.setattr(settings, "environment", "pytest")
    dev_app: FastAPI = get_app()
    dev_app.state.redis_pool = test_redis_pool
    dev_app.dependency_overrides[get_db_session] = lambda: dbsession
    dev_app.dependency_overrides[get_redis_pool] = lambda: test_redis_pool
    async with authenticated_async_client(
        transport=ASGITransport(app=dev_app),
        base_url="http://test",
    ) as ac:
        assert (await ac.get("/api/openapi.json")).status_code == 200
        assert (await ac.get("/api/docs")).status_code == 200
        assert (await ac.get("/api/redoc")).status_code == 200
        for method, path in (
            ("GET", "/api/redis/?key=auth:session:x"),
            ("PUT", "/api/redis/"),
            ("GET", "/api/dummy/"),
            ("PUT", "/api/dummy/"),
            ("POST", "/api/echo/"),
        ):
            res = await ac.request(method, path)
            assert res.status_code == 404
            assert res.json()["error"]["code"] == "not_found"

    # Production: docs/redoc/openapi disabled -> 401 unauth, 404 auth.
    monkeypatch.setattr(settings, "environment", "production")
    prod_app: FastAPI = get_app()
    prod_app.state.redis_pool = test_redis_pool
    prod_app.dependency_overrides[get_db_session] = lambda: dbsession
    prod_app.dependency_overrides[get_redis_pool] = lambda: test_redis_pool
    async with (
        AsyncClient(
            transport=ASGITransport(app=prod_app),
            base_url="http://test",
        ) as anon,
        authenticated_async_client(
            transport=ASGITransport(app=prod_app),
            base_url="http://test",
        ) as authed,
    ):
        for path in ("/api/docs", "/api/redoc", "/api/openapi.json"):
            unauth = await anon.get(path)
            assert unauth.status_code == 401
            assert unauth.json()["error"]["code"] == "not_authenticated"
            auth_resp = await authed.get(path)
            assert auth_resp.status_code == 404
            assert auth_resp.json()["error"]["code"] == "not_found"


@pytest.mark.anyio
async def test_per_user_session_limits_and_global_platform_cap(
    monkeypatch: MonkeyPatch,
) -> None:
    """Per-user quota isolates users; global cap blocks when platform is full."""
    from atoms_backend.web.api.sessions import rest as rest_module

    app, _publish = await make_feature_app()
    async with lifespan_setup(app):
        user_a, _ = await create_committed_user(
            role=UserRole.USER,
            max_retained_sessions=2,
        )
        user_b, _ = await create_committed_user(
            role=UserRole.USER,
            max_retained_sessions=5,
        )
        token_a = mint_session_for_user(user_a)
        token_b = mint_session_for_user(user_b)

        async with (
            authenticated_async_client(
                token=token_a,
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as client_a,
            authenticated_async_client(
                token=token_b,
                transport=ASGITransport(app=app),
                base_url="http://test",
            ) as client_b,
        ):
            assert (await client_a.get("/api/sessions")).json() == {
                "sessions": [],
                "limit": 2,
            }
            assert (await client_a.post("/api/sessions", json={})).status_code == 201
            assert (await client_a.post("/api/sessions", json={})).status_code == 201
            third_a = await client_a.post("/api/sessions", json={})
            assert third_a.status_code == 409
            assert third_a.json() == {
                "error": {
                    "code": "session_limit_reached",
                    "message": (
                        "Session limit reached (2). "
                        "Delete a session before creating a new one."
                    ),
                },
            }

            # User B is unaffected by User A hitting their personal cap.
            first_b = await client_b.post("/api/sessions", json={})
            assert first_b.status_code == 201

            # Lower global cap to current global count (3): User B now hits global cap.
            monkeypatch.setattr(rest_module, "GLOBAL_MAX_RETAINED_SESSIONS", 3)
            blocked_global = await client_b.post("/api/sessions", json={})
            assert blocked_global.status_code == 409
            assert blocked_global.json() == {
                "error": {
                    "code": "session_limit_reached",
                    "message": (
                        "Platform session capacity reached. "
                        "Please contact an administrator or delete unused sessions."
                    ),
                },
            }


def test_per_user_inflight_turn_cap_on_ws_and_plan_approve_and_admin_exempt() -> None:
    """role=user capped at 2 in-flight turns (WS + plan approve); admin exempt."""
    prepare_test_database()
    app, fake = make_ws_app()

    user_a, _ = asyncio.run(create_committed_user(role=UserRole.USER))
    token_a = mint_session_for_user(user_a)
    token_admin = mint_session_for_user(current_admin_account())

    try:
        with authenticated_test_client(app, token=token_a) as client_a:
            s1 = create_ws_session(client_a, "S1")["id"]
            s2 = create_ws_session(client_a, "S2")["id"]
            s3 = create_ws_session(client_a, "S3")["id"]
            s4 = create_ws_session(client_a, "S4")["id"]
            plan_s4 = seed_pending_plan(s4, "exec-gate")

            with (
                client_a.websocket_connect(f"/api/sessions/{s1}/ws") as ws1,
                client_a.websocket_connect(f"/api/sessions/{s2}/ws") as ws2,
                client_a.websocket_connect(f"/api/sessions/{s3}/ws") as ws3,
            ):
                assert ws1.receive_json()["type"] == "ready"
                assert ws2.receive_json()["type"] == "ready"
                assert ws3.receive_json()["type"] == "ready"

                # Start 2 gated turns for User A -> both accepted.
                ws1.send_json({"type": "user_message", "text": "plan-gate"})
                while ws1.receive_json()["type"] != "status":
                    pass
                ws2.send_json({"type": "user_message", "text": "plan-gate"})
                while ws2.receive_json()["type"] != "status":
                    pass

                # 3rd WS turn for User A -> user_turn_limit_reached!
                ws3.send_json({"type": "user_message", "text": "plan-gate"})
                err = ws3.receive_json()
                assert err["type"] == "error"
                assert err["code"] == "user_turn_limit_reached"

                # Plan approve for User A's 4th session -> 409 user_turn_limit_reached!
                approve_resp = client_a.post(
                    f"/api/sessions/{s4}/plans/{plan_s4}/approve",
                )
                assert approve_resp.status_code == 409
                assert approve_resp.json()["error"]["code"] == "user_turn_limit_reached"
                assert approve_resp.headers.get("cache-control") == "no-store"

                # Admin is exempt from the 2-turn per-user cap (uses 3rd global slot).
                admin_headers = {"Cookie": session_cookie_header_value(token_admin)}
                sa_resp = client_a.post(
                    "/api/sessions",
                    json={"title": "A1"},
                    headers=admin_headers,
                )
                assert sa_resp.status_code == 201
                sa1 = sa_resp.json()["id"]
                with client_a.websocket_connect(
                    f"/api/sessions/{sa1}/ws",
                    headers=admin_headers,
                ) as wsa:
                    assert wsa.receive_json()["type"] == "ready"
                    wsa.send_json({"type": "user_message", "text": "plan-gate"})
                    frame = wsa.receive_json()
                    assert frame["type"] == "user_message"
    finally:
        fake.release("plan-gate")


@pytest.mark.anyio
async def test_cross_user_media_blob_dedup_and_gc_isolation(
    _engine: AsyncEngine,
) -> None:
    """Deleting User A's identical image never deletes User B's shared MediaBlob."""
    app, _publish = await make_feature_app()
    async with lifespan_setup(app):
        user_a, _ = await create_committed_user(role=UserRole.USER)
        user_b, _ = await create_committed_user(role=UserRole.USER)
        token_a = mint_session_for_user(user_a)
        token_b = mint_session_for_user(user_b)
        png = _make_png_bytes(64, 48)
        sha = hashlib.sha256(png).hexdigest()

        async def _upload(client: AsyncClient, sid: str) -> str:
            init = await client.post(
                f"/api/sessions/{sid}/assets/uploads",
                json={
                    "filename": "shared.png",
                    "size_bytes": len(png),
                    "declared_mime": "image/png",
                    "sha256": sha,
                },
            )
            assert init.status_code == 201
            uid = init.json()["upload_id"]
            aid = init.json()["asset_id"]
            put = await client.put(
                f"/api/sessions/{sid}/assets/uploads/{uid}/parts/1",
                content=png,
                headers={"content-type": "application/octet-stream"},
            )
            assert put.status_code == 200
            done = await client.post(
                f"/api/sessions/{sid}/assets/uploads/{uid}/complete",
                json={},
            )
            assert done.status_code == 201
            return str(aid)

        async with (
            authenticated_async_client(
                token=token_a,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_a,
            authenticated_async_client(
                token=token_b,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_b,
        ):
            sid_a = (await client_a.post("/api/sessions", json={})).json()["id"]
            sid_b = (await client_b.post("/api/sessions", json={})).json()["id"]
            aid_a = await _upload(client_a, sid_a)
            aid_b = await _upload(client_b, sid_b)

            # Blobs are deduplicated across users (each blob ref_count >= 2).
            factory = async_sessionmaker(_engine, expire_on_commit=False)
            async with factory() as db:
                blobs_before = list((await db.scalars(select(MediaBlob))).all())
                assert blobs_before
                assert all(b.ref_count >= 2 for b in blobs_before)

            # User A deletes their asset.
            deleted = await client_a.delete(f"/api/sessions/{sid_a}/assets/{aid_a}")
            assert deleted.status_code == 200

            # User B can still stream every variant of their asset cleanly!
            content_b = await client_b.get(
                f"/api/sessions/{sid_b}/assets/{aid_b}/content?variant=web",
            )
            assert content_b.status_code == 200
            assert len(content_b.content) > 0
            async with factory() as db:
                blobs_after = list((await db.scalars(select(MediaBlob))).all())
                assert len(blobs_after) == len(blobs_before)
                assert all(b.ref_count >= 1 for b in blobs_after)


@pytest.mark.anyio
async def test_per_user_aggregate_media_rate_limit_across_sessions() -> None:
    """Per-user media rate limit prevents multi-session burst amplification."""
    from atoms_backend.services.media_rate_limit import MediaRateLimiter

    app, _publish = await make_feature_app()
    async with lifespan_setup(app):
        # Tighten limiter to per-session=2, per-user=3 to test aggregate cap fast.
        app.state.media_service._rate_limiter = MediaRateLimiter(  # noqa: SLF001
            limits={"init": 2, "part": 2, "complete": 2, "content": 2},
            user_limits={"init": 3, "part": 3, "complete": 3, "content": 3},
        )
        user_a, _ = await create_committed_user(role=UserRole.USER)
        tok_a = mint_session_for_user(user_a)
        payload = {
            "filename": "a.png",
            "size_bytes": 100,
            "declared_mime": "image/png",
        }
        async with authenticated_async_client(
            token=tok_a,
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client_a:
            s1 = (await client_a.post("/api/sessions", json={})).json()["id"]
            s2 = (await client_a.post("/api/sessions", json={})).json()["id"]

            # 2 inits on s1 -> allowed (session1=2/2, user=2/3)
            assert (
                await client_a.post(f"/api/sessions/{s1}/assets/uploads", json=payload)
            ).status_code == 201
            assert (
                await client_a.post(f"/api/sessions/{s1}/assets/uploads", json=payload)
            ).status_code == 201
            # 1 init on s2 -> allowed (session2=1/2, user=3/3)
            assert (
                await client_a.post(f"/api/sessions/{s2}/assets/uploads", json=payload)
            ).status_code == 201
            # 2nd init on s2 -> session2=2/2 OK, but user=4/3 -> 429 rate_limited!
            blocked = await client_a.post(
                f"/api/sessions/{s2}/assets/uploads",
                json=payload,
            )
            assert blocked.status_code == 429
            assert blocked.json()["error"]["code"] == "rate_limited"
            assert "retry-after" in blocked.headers
