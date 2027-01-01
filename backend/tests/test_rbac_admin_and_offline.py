"""Admin Console functional tests, WS 1008 revocation, and disable-offline tests."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from PIL import Image
from pytest import MonkeyPatch
from redis.asyncio import ConnectionPool, Redis
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from atoms_backend.constants import PUBLISH_METADATA_FILENAME
from atoms_backend.db.models.media_model import (
    AssetBinding,
    AssetBindingScope,
    AssetBindingStatus,
    MediaAsset,
)
from atoms_backend.db.models.session_model import (
    Message,
    MessageRole,
    Session,
    SessionRouteName,
    SessionUsage,
)
from atoms_backend.db.models.user_model import User, UserRole
from atoms_backend.services import deletion_storage
from atoms_backend.services.auth import user_state_redis_key
from atoms_backend.services.publish import PublishCoordinator
from atoms_backend.settings import settings
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import (
    authenticated_async_client,
    create_committed_user,
    current_admin_account,
    mint_session_for_user,
    session_cookie_header_value,
)
from tests.feature_helpers import feature_client, make_feature_app, poll_until_async
from tests.ws_helpers import (
    make_ws_app,
    prepare_test_database,
)


def _make_png_bytes(width: int = 40, height: int = 30) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), (220, 90, 60)).save(buf, format="PNG")
    return buf.getvalue()


async def _wait_publish_done(client: AsyncClient, session_id: str) -> dict[str, Any]:
    async def _done() -> Any:
        resp = await client.get(f"/api/sessions/{session_id}")
        if resp.status_code != 200:
            return None
        body = resp.json()
        return body if body["status"] in {"idle", "failed"} else None

    result: dict[str, Any] = await poll_until_async(_done, timeout=10.0)
    return result


@pytest.mark.anyio
async def test_admin_overview_sessions_inspect_usage_and_cross_user_delete(  # noqa: PLR0915
    isolated_data_dir: Path,
) -> None:
    """Admin endpoints inspect all users' sessions, filter/sort, and force-delete."""
    app, _publish = await make_feature_app()
    async with lifespan_setup(app):
        user_a, _ = await create_committed_user(role=UserRole.USER)
        user_b, _ = await create_committed_user(role=UserRole.USER)
        admin = current_admin_account()
        tok_a = mint_session_for_user(user_a)
        tok_b = mint_session_for_user(user_b)
        tok_admin = mint_session_for_user(admin)

        async with (
            authenticated_async_client(
                token=tok_a,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_a,
            authenticated_async_client(
                token=tok_b,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_b,
            authenticated_async_client(
                token=tok_admin,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_admin,
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as anon,
        ):
            sa = (
                await client_a.post("/api/sessions", json={"title": "Coffee Shop"})
            ).json()["id"]
            sb = (
                await client_b.post("/api/sessions", json={"title": "Bakery Site"})
            ).json()["id"]
            assert (
                await client_a.put(
                    f"/api/sessions/{sa}/config",
                    json={"route_names": ["coffee-shop"]},
                )
            ).status_code == 200

            # Seed chat messages, token usage, and public form submission on sa.
            now = datetime.now(UTC)
            async with app.state.db_session_factory() as db:
                db.add_all(
                    [
                        Message(
                            id=uuid.uuid4(),
                            session_id=uuid.UUID(sa),
                            role=MessageRole.USER,
                            content="Build a coffee shop site.",
                            created_at=now,
                        ),
                        Message(
                            id=uuid.uuid4(),
                            session_id=uuid.UUID(sa),
                            role=MessageRole.ASSISTANT,
                            content="Built the coffee shop site.",
                            created_at=now,
                        ),
                        SessionUsage(
                            session_id=uuid.UUID(sa),
                            provider="deepseek",
                            input_tokens=800,
                            output_tokens=200,
                            cached_input_tokens=100,
                            request_count=2,
                            last_used_at=now,
                        ),
                    ],
                )
                await db.commit()

            sub = await anon.post(
                f"/api/public/sessions/{sa}/data/contact",
                json={"name": "Ada", "note": "=SUM(A1)"},
                headers={"content-type": "application/json"},
            )
            assert sub.status_code == 201

            # 1) GET /api/admin/overview
            overview = await client_admin.get("/api/admin/overview")
            assert overview.status_code == 200
            assert overview.headers["cache-control"] == "no-store"
            assert overview.headers["x-content-type-options"] == "nosniff"
            ov = overview.json()
            assert set(ov) == {"users", "sessions", "runtime", "usage", "storage"}
            assert ov["users"]["total"] >= 4
            assert ov["users"]["admins"] >= 1
            assert ov["users"]["active_admins"] >= 1
            assert ov["sessions"]["total"] == 2
            assert ov["sessions"]["global_limit"] == 100
            assert ov["usage"]["total_tokens"] == 1000
            assert ov["usage"]["session_token_limit"] == 100_000_000
            assert ov["storage"]["media_backend"] == "local_fs"

            # 2) GET /api/admin/sessions with filters/sort
            all_sess = await client_admin.get("/api/admin/sessions")
            assert all_sess.status_code == 200
            assert all_sess.json()["total"] == 2
            by_owner = await client_admin.get(
                f"/api/admin/sessions?owner_id={user_a.id}",
            )
            assert by_owner.status_code == 200
            assert [s["id"] for s in by_owner.json()["sessions"]] == [sa]
            by_q = await client_admin.get("/api/admin/sessions?q=coffee-shop")
            assert by_q.status_code == 200
            assert [s["id"] for s in by_q.json()["sessions"]] == [sa]
            by_tokens = await client_admin.get(
                "/api/admin/sessions?sort=tokens_desc",
            )
            assert by_tokens.status_code == 200
            assert [s["id"] for s in by_tokens.json()["sessions"]] == [sa, sb]
            # Bad query params -> 400
            assert (
                await client_admin.get("/api/admin/sessions?status=bogus")
            ).status_code == 400
            assert (
                await client_admin.get("/api/admin/sessions?sort=bogus")
            ).status_code == 400
            assert (
                await client_admin.get("/api/admin/sessions?owner_id=not-uuid")
            ).status_code == 400

            # 3) Admin read-only inspection across another user's session
            detail = await client_admin.get(f"/api/admin/sessions/{sa}")
            assert detail.status_code == 200
            d = detail.json()
            assert d["owner_id"] == str(user_a.id)
            assert d["owner_username"] == user_a.username
            assert d["owner_is_active"] is True
            assert d["route_names"] == ["coffee-shop"]
            assert d["total_tokens"] == 1000
            assert d["submission_count"] == 1

            msgs = await client_admin.get(f"/api/admin/sessions/{sa}/messages")
            assert msgs.status_code == 200
            assert len(msgs.json()["messages"]) == 2

            transcript = await client_admin.get(
                f"/api/admin/sessions/{sa}/transcript.md",
            )
            assert transcript.status_code == 200
            assert transcript.headers["content-type"] == "text/markdown; charset=utf-8"
            assert "Coffee Shop" in transcript.text

            data = await client_admin.get(f"/api/admin/sessions/{sa}/data")
            assert data.status_code == 200
            assert data.json()["total_records"] == 1

            stats = await client_admin.get(f"/api/admin/sessions/{sa}/data/stats")
            assert stats.status_code == 200
            assert stats.json()["total_records"] == 1

            csv_resp = await client_admin.get(
                f"/api/admin/sessions/{sa}/data/export.csv",
            )
            assert csv_resp.status_code == 200
            assert csv_resp.content.startswith(b"\xef\xbb\xbf")
            assert "'=SUM(A1)" in csv_resp.content.decode("utf-8-sig")

            # 4) Usage alias + owner_id filter
            u1 = await client_admin.get(f"/api/usage/sessions?owner_id={user_a.id}")
            u2 = await client_admin.get(
                f"/api/admin/usage/sessions?owner_id={user_a.id}",
            )
            assert u1.status_code == 200
            assert u2.status_code == 200
            assert u1.json() == u2.json()
            assert [row["session_id"] for row in u1.json()["sessions"]] == [sa]
            assert u1.json()["sessions"][0]["session_title"] == "Coffee Shop"
            assert u1.json()["sessions"][0]["owner_username"] == user_a.username

            # 5) Admin cross-user staged + final delete
            start_del = await client_admin.post(f"/api/admin/sessions/{sa}/delete")
            assert start_del.status_code == 202

            async def _delete_ready() -> Any:
                g = await client_admin.get(f"/api/admin/sessions/{sa}")
                return g.json() if g.json()["status"] == "delete_ready" else None

            await poll_until_async(_delete_ready, timeout=10.0)
            final_del = await client_admin.delete(f"/api/admin/sessions/{sa}")
            assert final_del.status_code == 204
            assert (
                await client_admin.get(f"/api/admin/sessions/{sa}")
            ).status_code == (404)


@pytest.mark.anyio
async def test_admin_users_list_and_patch_guardrails() -> None:
    """GET /api/admin/users orders admin-first; PATCH enforces all guardrails."""
    app, _publish = await make_feature_app()
    async with lifespan_setup(app):
        user_a, _ = await create_committed_user(role=UserRole.USER)
        admin = current_admin_account()
        tok_admin = mint_session_for_user(admin)

        async with authenticated_async_client(
            token=tok_admin,
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client_admin:
            listed = await client_admin.get("/api/admin/users")
            assert listed.status_code == 200
            users = listed.json()["users"]
            assert listed.json()["total"] == len(users)
            # Admins appear before standard users.
            roles = [u["role"] for u in users]
            assert roles[0] == "admin"
            assert "password_hash" not in listed.text

            # 404 user_not_found runs BEFORE body validation!
            missing = await client_admin.patch(
                f"/api/admin/users/{uuid.uuid4()}",
                content=b"{bad-json",
                headers={"content-type": "text/plain"},
            )
            assert missing.status_code == 404
            assert missing.json()["error"]["code"] == "user_not_found"

            # 400 validation errors
            for bad_body in (
                {},
                {"is_active": "yes"},
                {"max_retained_sessions": 0},
                {"max_retained_sessions": 101},
                {"max_retained_sessions": True},
            ):
                resp = await client_admin.patch(
                    f"/api/admin/users/{user_a.id}",
                    json=bad_body,
                )
                assert resp.status_code == 400, bad_body
                assert resp.json()["error"]["code"] == "invalid_request"

            # Self-disable guardrail -> 409 cannot_disable_self
            self_disable = await client_admin.patch(
                f"/api/admin/users/{admin.id}",
                json={"is_active": False},
            )
            assert self_disable.status_code == 409
            assert self_disable.json()["error"]["code"] == "cannot_disable_self"

            # Last-active-admin guardrail -> create a 2nd admin, disable it, then
            # verify disabling sole remaining admin (via another admin's perspective
            # or direct service call) returns 409 cannot_disable_last_admin.
            admin2, _ = await create_committed_user(role=UserRole.ADMIN)
            tok_admin2 = mint_session_for_user(admin2)
            # With 2 active admins, admin can disable admin2.
            disable_a2 = await client_admin.patch(
                f"/api/admin/users/{admin2.id}",
                json={"is_active": False},
            )
            assert disable_a2.status_code == 200
            assert disable_a2.json()["user"]["is_active"] is False

            # Now only `admin` is active. Using a service call with actor != admin
            # must reject with 409 cannot_disable_last_admin!
            from atoms_backend.errors import ApiError
            from atoms_backend.services.user_admin import patch_user_account

            with pytest.raises(ApiError) as exc_info:
                await patch_user_account(
                    target_user_id=admin.id,
                    actor_user_id=admin2.id,
                    is_active=False,
                    max_retained_sessions=None,
                    db_factory=app.state.db_session_factory,
                    workspace_service=app.state.workspace_service,
                    redis_pool=app.state.redis_pool,
                )
            assert exc_info.value.status_code == 409
            assert exc_info.value.code == "cannot_disable_last_admin"
            del tok_admin2


def test_ws_immediate_1008_on_logout_disable_and_out_of_process_revocation() -> (  # noqa: PLR0915
    None
):
    """Logout, admin disable, and out-of-process revocation close WS with 1008."""
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    prepare_test_database()
    app, _fake = make_ws_app()
    user_a, _ = asyncio.run(create_committed_user(role=UserRole.USER))
    token_a1 = mint_session_for_user(user_a)
    token_a2 = mint_session_for_user(user_a)
    token_admin = mint_session_for_user(current_admin_account())
    h_a1 = {"Cookie": session_cookie_header_value(token_a1)}
    h_a2 = {"Cookie": session_cookie_header_value(token_a2)}
    h_admin = {"Cookie": session_cookie_header_value(token_admin)}

    with TestClient(app) as cli:
        created = cli.post(
            "/api/sessions",
            json={"title": "WS Revocation"},
            headers=h_a1,
        )
        assert created.status_code == 201
        sid = created.json()["id"]

        # 1) Logout token_a1 closes ws_a1 with 1008 while leaving ws_a2 open!
        with (
            cli.websocket_connect(f"/api/sessions/{sid}/ws", headers=h_a1) as ws1,
            cli.websocket_connect(f"/api/sessions/{sid}/ws", headers=h_a2) as ws2,
        ):
            assert ws1.receive_json()["type"] == "ready"
            assert ws2.receive_json()["type"] == "ready"

            assert cli.post("/api/auth/logout", headers=h_a1).status_code == 204
            with pytest.raises(WebSocketDisconnect) as exc1:
                ws1.receive_json()
            assert exc1.value.code == 1008

            # ws2 (different token) is still alive and accepts cancel no-op.
            ws2.send_json({"type": "cancel"})

            # 2) Admin disables user_a -> ws2 closes immediately with 1008!
            dis = cli.patch(
                f"/api/admin/users/{user_a.id}",
                json={"is_active": False},
                headers=h_admin,
            )
            assert dis.status_code == 200
            with pytest.raises(WebSocketDisconnect) as exc2:
                ws2.receive_json()
            assert exc2.value.code == 1008

        # 3) Re-enable user_a, connect WS, then simulate out-of-process CLI
        #    auth_version bump in Redis: inbound user_message AND cancel -> 1008!
        assert (
            cli.patch(
                f"/api/admin/users/{user_a.id}",
                json={"is_active": True},
                headers=h_admin,
            ).status_code
            == 200
        )

        async def _get_version() -> int:
            engine = create_async_engine(str(settings.db_url))
            factory = async_sessionmaker(engine, expire_on_commit=False)
            try:
                async with factory() as db:
                    row = await db.get(User, user_a.id)
                    assert row is not None
                    return int(row.auth_version)
            finally:
                await engine.dispose()

        ver = asyncio.run(_get_version())
        user_a.auth_version = ver
        tok_msg = mint_session_for_user(user_a)
        tok_cancel = mint_session_for_user(user_a)

        async def _bump_state_in_redis() -> None:
            pool = ConnectionPool.from_url(str(settings.redis_url))
            try:
                async with Redis(connection_pool=pool) as redis:
                    await redis.set(
                        user_state_redis_key(user_a.id),
                        json.dumps(
                            {
                                "is_active": True,
                                "role": "user",
                                "auth_version": ver + 1,
                                "username": user_a.username,
                            },
                        ),
                        ex=60,
                    )
            finally:
                await pool.disconnect()

        for frame_payload, tok in (
            ({"type": "user_message", "text": "should reject"}, tok_msg),
            ({"type": "cancel"}, tok_cancel),
        ):
            user_a.auth_version = ver
            mint_session_for_user(user_a)
            with cli.websocket_connect(
                f"/api/sessions/{sid}/ws",
                headers={"Cookie": session_cookie_header_value(tok)},
            ) as ws:
                assert ws.receive_json()["type"] == "ready"
                asyncio.run(_bump_state_in_redis())
                ws.send_json(frame_payload)
                with pytest.raises(WebSocketDisconnect) as exc:
                    ws.receive_json()
                assert exc.value.code == 1008


@pytest.mark.anyio
async def test_disable_user_takes_sites_aliases_media_offline_and_blocks_public_forms(  # noqa: PLR0915
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Disable takes site/alias/media offline, keeps drafts, blocks public forms."""
    app, _publish = await make_feature_app()
    async with lifespan_setup(app):
        user_a, pw_a = await create_committed_user(role=UserRole.USER)
        tok_a = mint_session_for_user(user_a)
        tok_admin = mint_session_for_user(current_admin_account())

        async with (
            authenticated_async_client(
                token=tok_a,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_a,
            authenticated_async_client(
                token=tok_admin,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_admin,
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as anon,
        ):
            sid = (
                await client_a.post("/api/sessions", json={"title": "Published Site"})
            ).json()["id"]
            assert (
                await client_a.put(
                    f"/api/sessions/{sid}/config",
                    json={"route_names": ["user-a-shop"]},
                )
            ).status_code == 200

            # Upload one ready image asset before publish.
            png = _make_png_bytes()
            sha = hashlib.sha256(png).hexdigest()
            init = await client_a.post(
                f"/api/sessions/{sid}/assets/uploads",
                json={
                    "filename": "hero.png",
                    "size_bytes": len(png),
                    "declared_mime": "image/png",
                    "sha256": sha,
                },
            )
            assert init.status_code == 201
            uid = init.json()["upload_id"]
            aid = init.json()["asset_id"]
            assert (
                await client_a.put(
                    f"/api/sessions/{sid}/assets/uploads/{uid}/parts/1",
                    content=png,
                    headers={"content-type": "application/octet-stream"},
                )
            ).status_code == 200
            assert (
                await client_a.post(
                    f"/api/sessions/{sid}/assets/uploads/{uid}/complete",
                    json={},
                )
            ).status_code == 201

            # Publish and verify site, alias, published /m/ media, and public form work.
            assert (
                await client_a.post(f"/api/sessions/{sid}/publish")
            ).status_code == (202)
            pub_state = await _wait_publish_done(client_a, sid)
            assert pub_state["status"] == "idle"
            assert pub_state["published_url"] is not None

            published_root = isolated_data_dir / "published"
            assert (published_root / sid / "index.html").is_file()
            assert (published_root / "user-a-shop").is_symlink()

            # Locate published /m/<token>/ objects on LocalFS.
            async with app.state.db_session_factory() as db:
                pub_binding = await db.scalar(
                    select(AssetBinding).where(
                        AssetBinding.session_id == uuid.UUID(sid),
                        AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                        AssetBinding.status == AssetBindingStatus.ACTIVE,
                    ),
                )
                assert pub_binding is not None
                assert pub_binding.public_token is not None
                pub_token = pub_binding.public_token
            pub_media_dir = settings.published_media_path / "m" / pub_token
            assert pub_media_dir.is_dir()

            # Public form submit succeeds while owner is active.
            sub_ok = await anon.post(
                f"/api/public/sessions/{sid}/data/submissions",
                json={"name": "Before Disable"},
                headers={"content-type": "application/json"},
            )
            assert sub_ok.status_code == 201

            # 1) Simulate transient failure on first disable attempt -> partial failure!
            original_remove = deletion_storage.remove_published_site

            def _fail_once(*_args: Any, **_kwargs: Any) -> None:
                raise OSError("transient fs error")

            monkeypatch.setattr(
                deletion_storage,
                "remove_published_site",
                _fail_once,
            )
            first_dis = await client_admin.patch(
                f"/api/admin/users/{user_a.id}",
                json={"is_active": False},
            )
            assert first_dis.status_code == 200
            assert first_dis.json()["user"]["is_active"] is False
            assert first_dis.json()["offline_enforcement"] == {
                "sites_taken_offline": 0,
                "failed_session_ids": [sid],
            }
            # published_url stayed non-null on the failed session so retry finds it!
            async with app.state.db_session_factory() as db:
                row_mid = await db.get(Session, uuid.UUID(sid))
                assert row_mid is not None
                assert row_mid.published_url is not None

            # 2) Restore filesystem and retry PATCH {"is_active": false} (idempotent!)
            monkeypatch.setattr(
                deletion_storage,
                "remove_published_site",
                original_remove,
            )
            retry_dis = await client_admin.patch(
                f"/api/admin/users/{user_a.id}",
                json={"is_active": False},
            )
            assert retry_dis.status_code == 200
            assert retry_dis.json()["offline_enforcement"] == {
                "sites_taken_offline": 1,
                "failed_session_ids": [],
            }

            # Verify ALL offline guarantees:
            assert not (published_root / sid).exists()
            assert not (published_root / "user-a-shop").exists()
            assert not pub_media_dir.exists()

            # Public form submit immediately returns 404 session_not_found!
            sub_blocked = await anon.post(
                f"/api/public/sessions/{sid}/data/submissions",
                json={"name": "After Disable"},
                headers={"content-type": "application/json"},
            )
            assert sub_blocked.status_code == 404
            assert sub_blocked.json()["error"]["code"] == "session_not_found"

            # User A's active cookie -> 401; login -> 401 invalid_credentials.
            assert (await client_a.get("/api/auth/me")).status_code == 401
            assert (await client_a.get("/api/sessions")).status_code == 401
            login_blocked = await anon.post(
                "/api/auth/login",
                json={"username": user_a.username, "password": pw_a},
            )
            assert login_blocked.status_code == 401
            assert login_blocked.json()["error"]["code"] == "invalid_credentials"

            # Verify publish.json reset and draft workspace/storage/routes intact.
            pub_json = json.loads(
                (
                    isolated_data_dir / "workspaces" / sid / PUBLISH_METADATA_FILENAME
                ).read_text(encoding="utf-8"),
            )
            assert pub_json["published_url"] is None
            assert pub_json["published_at"] is None
            assert pub_json["version"] is None
            assert (isolated_data_dir / "workspaces" / sid / "app").is_dir()
            assert (
                isolated_data_dir / "session-storage" / sid / "submissions.jsonl"
            ).is_file()
            async with app.state.db_session_factory() as db:
                sess_row = await db.get(Session, uuid.UUID(sid))
                assert sess_row is not None
                assert sess_row.published_url is None
                assert sess_row.published_at is None
                route_row = await db.scalar(
                    select(SessionRouteName).where(
                        SessionRouteName.session_id == uuid.UUID(sid),
                    ),
                )
                assert route_row is not None
                assert route_row.route_name == "user-a-shop"
                draft_asset = await db.get(MediaAsset, uuid.UUID(aid))
                assert draft_asset is not None
                assert draft_asset.status.value == "ready"

            # Re-enabling restores login WITHOUT auto-republishing!
            reenable = await client_admin.patch(
                f"/api/admin/users/{user_a.id}",
                json={"is_active": True},
            )
            assert reenable.status_code == 200
            assert reenable.json()["user"]["is_active"] is True
            assert reenable.json()["offline_enforcement"] == {
                "sites_taken_offline": 0,
                "failed_session_ids": [],
            }
            assert not (published_root / sid).exists()
            relogin = await anon.post(
                "/api/auth/login",
                json={"username": user_a.username, "password": pw_a},
            )
            assert relogin.status_code == 200


@pytest.mark.anyio
async def test_concurrent_publish_vs_disable_race_leaves_zero_zombie_site(
    isolated_data_dir: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Disabling mid-publish right before FOR SHARE commit leaves no zombie site."""
    app, publish_client = await make_feature_app()
    async with lifespan_setup(app):
        user_a, _ = await create_committed_user(role=UserRole.USER)
        tok_a = mint_session_for_user(user_a)
        tok_admin = mint_session_for_user(current_admin_account())

        async with (
            authenticated_async_client(
                token=tok_a,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_a,
            authenticated_async_client(
                token=tok_admin,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_admin,
        ):
            sid = (
                await client_a.post("/api/sessions", json={"title": "Race Site"})
            ).json()["id"]
            assert (
                await client_a.put(
                    f"/api/sessions/{sid}/config",
                    json={"route_names": ["race-alias"]},
                )
            ).status_code == 200

            # Intercept right inside _persist_success (AFTER filesystem swap, BEFORE
            # FOR SHARE check) so admin disables the user in the exact critical window!
            original_persist_success = PublishCoordinator._persist_success  # noqa: SLF001
            swap_reached = asyncio.Event()
            proceed_commit = asyncio.Event()

            async def _hooked_persist_success(
                self: PublishCoordinator,
                session_id: str,
                metadata: Any,
            ) -> Any:
                swap_reached.set()
                await proceed_commit.wait()
                return await original_persist_success(self, session_id, metadata)

            monkeypatch.setattr(
                PublishCoordinator,
                "_persist_success",
                _hooked_persist_success,
            )

            start = await client_a.post(f"/api/sessions/{sid}/publish")
            assert start.status_code == 202

            await asyncio.wait_for(swap_reached.wait(), timeout=5.0)

            # Admin disables user_a concurrently while publish is paused right
            # before the FOR SHARE commit check!
            disable_task = asyncio.create_task(
                client_admin.patch(
                    f"/api/admin/users/{user_a.id}",
                    json={"is_active": False},
                ),
            )
            # Yield briefly so Step 1 commits is_active=False in Postgres.
            await asyncio.sleep(0.15)
            proceed_commit.set()

            disable_resp = await asyncio.wait_for(disable_task, timeout=10.0)
            assert disable_resp.status_code == 200
            assert disable_resp.json()["user"]["is_active"] is False
            assert (
                disable_resp.json()["offline_enforcement"]["failed_session_ids"] == []
            )

            # Wait for publish task to settle.
            async def _settled() -> Any:
                g = await client_admin.get(f"/api/admin/sessions/{sid}")
                body = g.json()
                return body if body["status"] != "publishing" else None

            final_state = await poll_until_async(_settled, timeout=10.0)
            assert final_state["status"] == "failed"
            assert final_state["published_url"] is None
            assert final_state["published_at"] is None

            published_root = isolated_data_dir / "published"
            assert not (published_root / sid).exists()
            assert not (published_root / "race-alias").exists()
            del publish_client


def test_disable_disconnects_ws_unconditionally_even_when_redis_fails() -> None:
    """In-memory SessionHub.disconnect_by_user(1008) runs even on Redis 503."""
    from atoms_backend.services import user_admin as user_admin_module
    from atoms_backend.services.auth import AuthStoreUnavailableError

    prepare_test_database()
    app, _fake = make_ws_app()
    user_a, _ = asyncio.run(create_committed_user(role=UserRole.USER))
    tok_a = mint_session_for_user(user_a)
    tok_admin = mint_session_for_user(current_admin_account())

    original_write = user_admin_module.write_user_state_cache_if_fresh

    async def _broken_write(*_args: Any, **_kwargs: Any) -> Any:
        raise AuthStoreUnavailableError("redis down")

    h_a = {"Cookie": session_cookie_header_value(tok_a)}
    h_admin = {"Cookie": session_cookie_header_value(tok_admin)}

    with TestClient(app) as cli:
        created = cli.post(
            "/api/sessions",
            json={"title": "Redis Down WS"},
            headers=h_a,
        )
        assert created.status_code == 201
        sid = created.json()["id"]
        with cli.websocket_connect(f"/api/sessions/{sid}/ws", headers=h_a) as ws:
            assert ws.receive_json()["type"] == "ready"
            user_admin_module.write_user_state_cache_if_fresh = _broken_write  # type: ignore[assignment]
            try:
                resp = cli.patch(
                    f"/api/admin/users/{user_a.id}",
                    json={"is_active": False},
                    headers=h_admin,
                )
            finally:
                user_admin_module.write_user_state_cache_if_fresh = original_write
            assert resp.status_code == 503
            assert resp.json()["error"]["code"] == "service_unavailable"
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 1008


@pytest.mark.anyio
async def test_p1_concurrent_login_vs_admin_disable_never_clobbers_redis(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """Concurrent login vs admin disable returns 401 and never clobbers Redis."""
    import threading

    from atoms_backend.web.api.auth import views as auth_views

    async with feature_client(as_admin=True) as (app, client_admin, _publish):
        # --- Scenario A: Admin disables user while PBKDF2 runs in worker thread ---
        user_a, pw_a = await create_committed_user(role=UserRole.USER)
        old_tok_a = mint_session_for_user(user_a)

        main_thread = threading.current_thread()
        verify_entered = threading.Event()
        release_verify = threading.Event()
        ran_in_worker_thread: list[bool] = []
        original_verify = auth_views.verify_user_password

        def _paused_verify(user: User | None, password: str) -> bool:
            ran_in_worker_thread.append(threading.current_thread() is not main_thread)
            verify_entered.set()
            assert release_verify.wait(timeout=5.0)
            return original_verify(user, password)

        monkeypatch.setattr(auth_views, "verify_user_password", _paused_verify)

        async with (
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as anon,
            authenticated_async_client(
                token=old_tok_a,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_old_a,
        ):
            login_task = asyncio.create_task(
                anon.post(
                    "/api/auth/login",
                    json={"username": user_a.username, "password": pw_a},
                ),
            )
            await asyncio.to_thread(verify_entered.wait, 5.0)
            assert verify_entered.is_set()

            disable_resp = await client_admin.patch(
                f"/api/admin/users/{user_a.id}",
                json={"is_active": False},
            )
            assert disable_resp.status_code == 200
            assert disable_resp.json()["user"]["is_active"] is False

            release_verify.set()
            login_resp = await asyncio.wait_for(login_task, timeout=10.0)
            assert login_resp.status_code == 401
            assert login_resp.json()["error"]["code"] == "invalid_credentials"
            assert "set-cookie" not in login_resp.headers
            assert ran_in_worker_thread == [True]

            redis_pool: ConnectionPool = app.state.redis_pool
            async with Redis(connection_pool=redis_pool) as redis:
                raw_state = await redis.get(user_state_redis_key(user_a.id))
            assert raw_state is not None
            parsed_state = json.loads(raw_state)
            assert parsed_state["is_active"] is False
            assert parsed_state["auth_version"] == 2

            assert (await client_old_a.get("/api/auth/me")).status_code == 401
            assert (await client_old_a.get("/api/sessions")).status_code == 401

        monkeypatch.setattr(auth_views, "verify_user_password", original_verify)

        # Scenario B: Admin disables user after login DB commit, before Redis prime.
        user_b, pw_b = await create_committed_user(role=UserRole.USER)
        old_tok_b = mint_session_for_user(user_b)

        prime_entered = asyncio.Event()
        release_prime = asyncio.Event()
        original_prime = auth_views.write_user_state_cache_if_fresh

        async def _paused_prime(pool: ConnectionPool, user: User) -> Any:
            if user.id == user_b.id:
                prime_entered.set()
                await asyncio.wait_for(release_prime.wait(), timeout=5.0)
            return await original_prime(pool, user)

        monkeypatch.setattr(
            auth_views,
            "write_user_state_cache_if_fresh",
            _paused_prime,
        )

        async with (
            AsyncClient(
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as anon,
            authenticated_async_client(
                token=old_tok_b,
                transport=ASGITransport(app=app),
                base_url="http://test",
                timeout=10.0,
            ) as client_old_b,
        ):
            login_task_b = asyncio.create_task(
                anon.post(
                    "/api/auth/login",
                    json={"username": user_b.username, "password": pw_b},
                ),
            )
            await asyncio.wait_for(prime_entered.wait(), timeout=5.0)

            disable_b = await client_admin.patch(
                f"/api/admin/users/{user_b.id}",
                json={"is_active": False},
            )
            assert disable_b.status_code == 200
            assert disable_b.json()["user"]["is_active"] is False

            release_prime.set()
            login_resp_b = await asyncio.wait_for(login_task_b, timeout=10.0)
            assert login_resp_b.status_code == 401
            assert login_resp_b.json()["error"]["code"] == "invalid_credentials"
            assert "set-cookie" not in login_resp_b.headers

            redis_pool = app.state.redis_pool
            async with Redis(connection_pool=redis_pool) as redis:
                raw_state_b = await redis.get(user_state_redis_key(user_b.id))
            assert raw_state_b is not None
            parsed_state_b = json.loads(raw_state_b)
            assert parsed_state_b["is_active"] is False
            assert parsed_state_b["auth_version"] == 2

            assert (await client_old_b.get("/api/auth/me")).status_code == 401
            assert (await client_old_b.get("/api/sessions")).status_code == 401


@pytest.mark.anyio
async def test_p1_cache_miss_user_state_vs_admin_disable_never_resurrects(
    monkeypatch: MonkeyPatch,
) -> None:
    """Stale cache-miss snapshot never clobbers Redis auth_version or active flag."""
    from atoms_backend.services import auth as auth_service

    async with feature_client(as_admin=True) as (app, client_admin, _publish):
        user_a, _ = await create_committed_user(role=UserRole.USER)
        tok_a = mint_session_for_user(user_a, seed_user_state=False)

        fill_entered = asyncio.Event()
        release_fill = asyncio.Event()
        original_fill = auth_service.write_user_state_cache_if_fresh

        async def _paused_fill(pool: ConnectionPool, user: User) -> Any:
            if user.id == user_a.id and not fill_entered.is_set():
                fill_entered.set()
                await asyncio.wait_for(release_fill.wait(), timeout=5.0)
            return await original_fill(pool, user)

        monkeypatch.setattr(
            auth_service,
            "write_user_state_cache_if_fresh",
            _paused_fill,
        )

        async with authenticated_async_client(
            token=tok_a,
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=10.0,
        ) as client_a:
            me_task = asyncio.create_task(client_a.get("/api/auth/me"))
            await asyncio.wait_for(fill_entered.wait(), timeout=5.0)

            disable_resp = await client_admin.patch(
                f"/api/admin/users/{user_a.id}",
                json={"is_active": False},
            )
            assert disable_resp.status_code == 200
            assert disable_resp.json()["user"]["is_active"] is False

            release_fill.set()
            me_resp = await asyncio.wait_for(me_task, timeout=10.0)
            assert me_resp.status_code == 401
            assert me_resp.json()["error"]["code"] == "not_authenticated"

            redis_pool: ConnectionPool = app.state.redis_pool
            async with Redis(connection_pool=redis_pool) as redis:
                raw_state = await redis.get(user_state_redis_key(user_a.id))
            assert raw_state is not None
            parsed_state = json.loads(raw_state)
            assert parsed_state["is_active"] is False
            assert parsed_state["auth_version"] == 2

            # Previously revoked cookie remains immediately rejected on all endpoints.
            assert (await client_a.get("/api/auth/me")).status_code == 401
            assert (await client_a.get("/api/sessions")).status_code == 401

            # Direct check: equal auth_version cannot flip is_active=false back to true.
            monkeypatch.setattr(
                auth_service,
                "write_user_state_cache_if_fresh",
                original_fill,
            )
            stale_same_version = User(
                id=user_a.id,
                username=user_a.username,
                password_hash=user_a.password_hash,
                role=user_a.role,
                is_active=True,
                max_retained_sessions=user_a.max_retained_sessions,
                auth_version=2,
            )
            written, effective = await original_fill(redis_pool, stale_same_version)
            assert written is False
            assert effective.is_active is False
            assert effective.auth_version == 2


@pytest.mark.anyio
async def test_p2_polish_auth_file_publish_mode_expired_uploads_fail_closed(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
    isolated_data_dir: Path,
) -> None:
    """Verify P2-2 (retired file), P2-3 (0644), P2-4 (fail-closed), P2-5 (expired)."""
    import os
    import stat
    from datetime import timedelta

    from atoms_backend.db.models.media_model import (
        MediaAssetKind,
        MediaAssetStatus,
        MediaUpload,
        MediaUploadStatus,
    )
    from atoms_backend.services.turn_coordinator import ActiveTurn
    from atoms_backend.services.user_admin import _reset_publish_json_sync
    from atoms_backend.services.workspace import WorkspaceService
    from atoms_backend.settings import BACKEND_DIR, Settings

    # --- P2-2: retired backend/auth_users.json removed & extra env ignored ---
    assert not (BACKEND_DIR / "auth_users.json").exists()
    assert not hasattr(Settings, "auth_users_file")
    monkeypatch.setenv("ATOMS_BACKEND_AUTH_USERS_FILE", "/legacy/auth_users.json")
    fresh_settings = Settings()
    assert fresh_settings.environment == settings.environment

    # --- P2-3: _reset_publish_json_sync forces 0o644 regardless of umask ---
    ws_service = WorkspaceService(isolated_data_dir)
    test_sid = uuid.uuid4()
    ws_dir = ws_service.workspaces_root() / str(test_sid)
    ws_dir.mkdir(parents=True, exist_ok=True)
    old_umask = os.umask(0o077)
    try:
        _reset_publish_json_sync(ws_service, test_sid)
    finally:
        os.umask(old_umask)
    publish_json = ws_dir / PUBLISH_METADATA_FILENAME
    assert publish_json.exists()
    assert stat.S_IMODE(publish_json.stat().st_mode) == 0o644

    # P2-5 & P2-4: expired unpruned uploads excluded + fail-closed _is_owner_active.
    async with feature_client(as_admin=True) as (app, client_admin, _publish):
        user_a, _ = await create_committed_user(role=UserRole.USER)
        tok_a = mint_session_for_user(user_a)
        async with authenticated_async_client(
            token=tok_a,
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=10.0,
        ) as client_a:
            created = await client_a.post(
                "/api/sessions",
                json={"title": "Expired Upload Filter"},
            )
            assert created.status_code == 201
            sid = created.json()["id"]
            sid_uuid = uuid.UUID(sid)

        now = datetime.now(UTC)
        expired_asset_id = uuid.uuid4()
        active_asset_id = uuid.uuid4()
        async with app.state.db_session_factory() as db:
            db.add_all(
                [
                    MediaAsset(
                        id=expired_asset_id,
                        owner_id=user_a.id,
                        kind=MediaAssetKind.IMAGE,
                        status=MediaAssetStatus.UPLOADING,
                        display_name="expired.png",
                        original_filename="expired.png",
                        mime_type="image/png",
                        size_bytes=4096,
                        tags=[],
                        created_at=now - timedelta(hours=2),
                        updated_at=now - timedelta(hours=2),
                    ),
                    MediaAsset(
                        id=active_asset_id,
                        owner_id=user_a.id,
                        kind=MediaAssetKind.IMAGE,
                        status=MediaAssetStatus.UPLOADING,
                        display_name="active.png",
                        original_filename="active.png",
                        mime_type="image/png",
                        size_bytes=1024,
                        tags=[],
                        created_at=now,
                        updated_at=now,
                    ),
                ],
            )
            await db.flush()
            db.add_all(
                [
                    AssetBinding(
                        id=uuid.uuid4(),
                        session_id=sid_uuid,
                        asset_id=expired_asset_id,
                        scope=AssetBindingScope.SESSION_DRAFT,
                        status=AssetBindingStatus.ACTIVE,
                        created_at=now - timedelta(hours=2),
                    ),
                    AssetBinding(
                        id=uuid.uuid4(),
                        session_id=sid_uuid,
                        asset_id=active_asset_id,
                        scope=AssetBindingScope.SESSION_DRAFT,
                        status=AssetBindingStatus.ACTIVE,
                        created_at=now,
                    ),
                    MediaUpload(
                        upload_id=uuid.uuid4(),
                        session_id=sid_uuid,
                        asset_id=expired_asset_id,
                        status=MediaUploadStatus.OPEN,
                        declared_size_bytes=4096,
                        declared_mime="image/png",
                        part_size_bytes=1024,
                        max_parts=4,
                        parts_json={},
                        expires_at=now - timedelta(minutes=5),
                        created_at=now - timedelta(hours=2),
                        updated_at=now - timedelta(hours=2),
                    ),
                    MediaUpload(
                        upload_id=uuid.uuid4(),
                        session_id=sid_uuid,
                        asset_id=active_asset_id,
                        status=MediaUploadStatus.OPEN,
                        declared_size_bytes=1024,
                        declared_mime="image/png",
                        part_size_bytes=1024,
                        max_parts=1,
                        parts_json={},
                        expires_at=now + timedelta(hours=1),
                        created_at=now,
                        updated_at=now,
                    ),
                ],
            )
            await db.commit()

        admin_sessions = await client_admin.get(
            f"/api/admin/sessions?owner_id={user_a.id}",
        )
        assert admin_sessions.status_code == 200
        rows = admin_sessions.json()["sessions"]
        assert len(rows) == 1
        assert rows[0]["media_count"] == 1
        assert rows[0]["media_bytes"] == 1024

        overview = await client_admin.get("/api/admin/overview")
        assert overview.status_code == 200
        assert overview.json()["storage"]["media_asset_count"] == 1

        # P2-4: _run_turn fails closed on _is_owner_active DB error without engine.
        coordinator = app.state.turn_coordinator
        finished_outcomes: list[Any] = []

        async def _boom(_session_id: str) -> bool:
            raise RuntimeError("db unavailable")

        async def _capture_finish(_turn: ActiveTurn, outcome: Any) -> None:
            finished_outcomes.append(outcome)

        monkeypatch.setattr(coordinator, "_is_owner_active", _boom)
        monkeypatch.setattr(coordinator, "_finish_turn", _capture_finish)
        await coordinator._run_turn(  # noqa: SLF001
            ActiveTurn(
                session_id=sid,
                turn_id=str(uuid.uuid4()),
                prompt="hello",
                state="generating",
                owner_id=user_a.id,
            ),
        )
        assert len(finished_outcomes) == 1
        assert finished_outcomes[0].kind == "error"
        assert finished_outcomes[0].error_code == "internal_error"
