"""Tests for per-user lifetime token hard cap & mid-turn propagation (#225)."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from pytest import MonkeyPatch
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from atoms_backend.constants import (
    SESSION_TOKEN_LIMIT_MESSAGE,
    USER_TOKEN_LIMIT_MESSAGE,
)
from atoms_backend.db.models.session_model import (
    SessionUsage,
)
from atoms_backend.db.models.user_model import User
from atoms_backend.services.engine import (
    ALLOWED_ENGINE_ERROR_CODES,
    EngineError,
    EngineEvent,
    TurnRequest,
    WorkerTurnEngine,
)
from atoms_backend.services.session_limit import (
    SESSION_TOKEN_LIMIT_CODE,
    USER_TOKEN_LIMIT_CODE,
    SessionGatewayLimiter,
    is_user_token_limit_error,
)
from atoms_backend.services.usage import (
    TokenUsage,
    drain_usage_tasks,
    record_usage,
)
from atoms_backend.settings import settings
from atoms_backend.time_utils import utc_now
from atoms_backend.worker import harness_child
from atoms_backend.worker.supervisor import ActiveWorkerTurn, TurnSupervisor
from tests.auth_helpers import (
    authenticated_test_client,
    current_admin_account,
    current_test_account,
    mint_session_for_user,
)
from tests.fakes import FakeEngine
from tests.feature_helpers import (
    WORKER_TOKEN,
    configure_gateway,
    feature_client,
    install_upstream,
)
from tests.ws_helpers import (
    create_ws_session,
    make_ws_app,
    prepare_test_database,
    recv_status,
    seed_pending_plan,
)


def _worker_headers() -> dict[str, str]:
    return {
        "content-type": "application/json",
        "x-api-key": WORKER_TOKEN,
    }


async def _set_user_budget_async(
    user_id: uuid.UUID,
    *,
    lifetime_tokens_used: int,
    max_total_tokens: int | None,
) -> None:
    engine = create_async_engine(str(settings.db_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            user = await db.get(User, user_id)
            assert user is not None
            user.lifetime_tokens_used = lifetime_tokens_used
            user.max_total_tokens = max_total_tokens
            await db.commit()
    finally:
        await engine.dispose()


def _set_user_budget_sync(
    user_id: uuid.UUID,
    *,
    lifetime_tokens_used: int,
    max_total_tokens: int | None,
) -> None:
    asyncio.run(
        _set_user_budget_async(
            user_id,
            lifetime_tokens_used=lifetime_tokens_used,
            max_total_tokens=max_total_tokens,
        ),
    )


async def _set_user_budget(
    app: FastAPI,
    user_id: uuid.UUID,
    *,
    lifetime_tokens_used: int,
    max_total_tokens: int | None,
) -> None:
    async with app.state.db_session_factory() as db:
        user = await db.get(User, user_id)
        assert user is not None
        user.lifetime_tokens_used = lifetime_tokens_used
        user.max_total_tokens = max_total_tokens
        await db.commit()


class _UserCapErrorEngine(FakeEngine):
    """FakeEngine subclass that yields a mid-turn user_token_limit_reached error."""

    async def run_turn(self, request: TurnRequest) -> AsyncIterator[EngineEvent]:
        if self.prompt_key(request.prompt) == "trigger-user-cap-error":
            with self._lock:
                self._run_requests.append(request)
            yield EngineError(USER_TOKEN_LIMIT_CODE, USER_TOKEN_LIMIT_MESSAGE)
            return
        async for event in super().run_turn(request):
            yield event


@pytest.mark.anyio
async def test_record_usage_atomic_increment_and_survives_session_deletion() -> None:
    """record_usage increments users.lifetime_tokens_used and survives DELETE."""
    async with feature_client() as (app, client, _publish):
        account = current_test_account()
        s1_res = await client.post("/api/sessions", json={"title": "Session 1"})
        assert s1_res.status_code == 201
        s1_id = uuid.UUID(s1_res.json()["id"])

        async with app.state.db_session_factory() as db:
            await record_usage(
                db,
                session_id=s1_id,
                provider="deepseek",
                usage=TokenUsage(
                    input_tokens=4_000,
                    output_tokens=1_000,
                    cached_input_tokens=1_500,
                ),
            )

        # Verify record_usage incremented users.lifetime_tokens_used atomically.
        async with app.state.db_session_factory() as db:
            user = await db.get(User, account.id)
            assert user is not None
            assert user.lifetime_tokens_used == 5_000
            user.max_total_tokens = 5_000
            await db.commit()

        me1 = await client.get("/api/auth/me")
        assert me1.status_code == 200
        assert me1.json()["user"]["lifetime_tokens_used"] == 5_000
        assert me1.json()["user"]["max_total_tokens"] == 5_000

        # Complete staged + final DELETE of Session 1 (cascading session_usage).
        del_start = await client.post(f"/api/sessions/{s1_id}/delete")
        assert del_start.status_code == 202
        for _ in range(60):
            st = (await client.get(f"/api/sessions/{s1_id}")).json()["status"]
            if st == "delete_ready":
                break
            await asyncio.sleep(0.05)
        del_final = await client.delete(f"/api/sessions/{s1_id}")
        assert del_final.status_code == 204

        # session_usage rows are gone, yet users.lifetime_tokens_used is UNCHANGED!
        async with app.state.db_session_factory() as db:
            remaining_usage = list(
                (
                    await db.scalars(
                        select(SessionUsage).where(SessionUsage.session_id == s1_id),
                    )
                ).all(),
            )
            assert remaining_usage == []
            user = await db.get(User, account.id)
            assert user is not None
            assert user.lifetime_tokens_used == 5_000

        # GET /api/auth/me, login, and change-password all return fresh lifetime
        # token fields (_detach_user_snapshot included).
        me2 = await client.get("/api/auth/me")
        assert me2.status_code == 200
        assert me2.json()["user"]["lifetime_tokens_used"] == 5_000
        assert me2.json()["user"]["max_total_tokens"] == 5_000

        new_pw = "Updated-Strong-Pass-2027!"
        changed = await client.post(
            "/api/auth/change-password",
            json={"current_password": account.password, "new_password": new_pw},
        )
        assert changed.status_code == 200
        assert changed.json()["user"]["lifetime_tokens_used"] == 5_000
        assert changed.json()["user"]["max_total_tokens"] == 5_000

        logged_in = await client.post(
            "/api/auth/login",
            json={"username": account.username, "password": new_pw},
        )
        assert logged_in.status_code == 200
        assert logged_in.json()["user"]["lifetime_tokens_used"] == 5_000
        assert logged_in.json()["user"]["max_total_tokens"] == 5_000


@pytest.mark.anyio
async def test_gateway_enforces_user_cap_owner_floor_and_unknown_uuid_bypass(
    monkeypatch: MonkeyPatch,
) -> None:
    """Gateway enforces user cap, shares owner floor, and skips unknown UUID."""
    configure_gateway(monkeypatch)
    async with feature_client() as (app, client, _publish):
        account = current_test_account()
        captured: list[httpx.Request] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=json.dumps(
                    {
                        "id": "chatcmpl-u",
                        "choices": [],
                        "usage": {
                            "prompt_tokens": 60,
                            "completion_tokens": 40,
                        },
                    },
                ).encode(),
            )

        install_upstream(app, handler)
        s1 = (await client.post("/api/sessions", json={})).json()["id"]
        s2 = (await client.post("/api/sessions", json={})).json()["id"]

        # 1. Unknown session UUID (no sessions row) skips user cap.
        unknown_sid = str(uuid.uuid4())
        unknown_res = await client.post(
            f"/internal/llm/sessions/{unknown_sid}/v1/chat/completions",
            content=b'{"model":"deepseek-flash","stream":false}',
            headers=_worker_headers(),
        )
        assert unknown_res.status_code == 200
        assert len(captured) == 1

        # 2. Below cap (950/1000): s1 consumes 100 -> crosses cap via in-process floor.
        # Even if DB write lags/fails, s2 is immediately rejected with 409!
        await _set_user_budget(
            app,
            account.id,
            lifetime_tokens_used=950,
            max_total_tokens=1_000,
        )
        import atoms_backend.services.usage as usage_service

        async def failing_record(*_a: object, **_k: object) -> None:
            raise RuntimeError("delayed-db-write")

        monkeypatch.setattr(usage_service, "record_usage", failing_record)
        r1 = await client.post(
            f"/internal/llm/sessions/{s1}/v1/chat/completions",
            content=b'{"model":"deepseek-flash","stream":false}',
            headers=_worker_headers(),
        )
        assert r1.status_code == 200
        assert len(captured) == 2
        await drain_usage_tasks(app)

        # Second session of same owner blocked immediately by in-process owner floor!
        r2 = await client.post(
            f"/internal/llm/sessions/{s2}/v1/messages",
            content=b'{"model":"deepseek-flash","stream":false}',
            headers=_worker_headers(),
        )
        assert r2.status_code == 409
        assert r2.json() == {
            "error": {
                "code": USER_TOKEN_LIMIT_CODE,
                "message": USER_TOKEN_LIMIT_MESSAGE,
            },
        }
        assert r2.headers.get("cache-control") == "no-store"
        assert len(captured) == 2

        # 3. Fixed 100M session cap takes precedence over user cap when both reached.
        async with app.state.db_session_factory() as db:
            db.add(
                SessionUsage(
                    session_id=uuid.UUID(s2),
                    provider="deepseek",
                    input_tokens=100_000_000,
                    output_tokens=0,
                    cached_input_tokens=0,
                    request_count=1,
                    last_used_at=utc_now(),
                ),
            )
            await db.commit()
        r3 = await client.post(
            f"/internal/llm/sessions/{s2}/v1/messages",
            content=b'{"model":"deepseek-flash","stream":false}',
            headers=_worker_headers(),
        )
        assert r3.status_code == 409
        assert r3.json() == {
            "error": {
                "code": SESSION_TOKEN_LIMIT_CODE,
                "message": SESSION_TOKEN_LIMIT_MESSAGE,
            },
        }


def test_turn_coordinator_admission_plan_approval_and_unblock() -> None:
    """TurnCoordinator enforces user cap across admission, approval, and floor."""
    prepare_test_database()
    account = current_test_account()
    app, fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())

    with authenticated_test_client(app) as client:
        session = create_ws_session(client, title="Budget Session")
        session_id = session["id"]
        plan_id = seed_pending_plan(session_id, "Build a site", title="Site Plan")
        _set_user_budget_sync(
            account.id,
            lifetime_tokens_used=10_000,
            max_total_tokens=10_000,
        )

        # 1. WS user_message admission blocked; connection stays open; plan intact.
        with client.websocket_connect(f"/api/sessions/{session_id}/ws") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready"
            plan_frame = ws.receive_json()
            assert plan_frame["type"] == "plan"

            ws.send_json({"type": "user_message", "text": "Revise the plan"})
            err = ws.receive_json()
            assert err == {
                "type": "error",
                "code": USER_TOKEN_LIMIT_CODE,
                "message": USER_TOKEN_LIMIT_MESSAGE,
            }
            st = client.get(f"/api/sessions/{session_id}").json()
            assert st["status"] == "awaiting_plan"

        # 2. Plan approval blocked 409 user_token_limit_reached; plan stays pending.
        approve_blocked = client.post(
            f"/api/sessions/{session_id}/plans/{plan_id}/approve",
        )
        assert approve_blocked.status_code == 409
        assert approve_blocked.json() == {
            "error": {
                "code": USER_TOKEN_LIMIT_CODE,
                "message": USER_TOKEN_LIMIT_MESSAGE,
            },
        }
        assert approve_blocked.headers.get("cache-control") == "no-store"
        assert fake.run_requests == []

        # 3. In-process SessionGatewayLimiter owner floor also blocks admission!
        _set_user_budget_sync(
            account.id,
            lifetime_tokens_used=10_000,
            max_total_tokens=10_500,
        )
        app.state.session_gateway_limiter.account_owner_provider_usage(
            account.id,
            10_000,
            600,
        )
        floor_blocked = client.post(
            f"/api/sessions/{session_id}/plans/{plan_id}/approve",
        )
        assert floor_blocked.status_code == 409
        assert floor_blocked.json()["error"]["code"] == USER_TOKEN_LIMIT_CODE

        # 4. Clearing cap via PATCH /api/admin/users/{id} unblocks immediately!
        unblocked = client.patch(
            f"/api/admin/users/{account.id}",
            json={"max_total_tokens": None},
            headers={"cookie": f"atoms_session={admin_token}"},
        )
        assert unblocked.status_code == 200
        assert unblocked.json()["user"]["max_total_tokens"] is None

        with client.websocket_connect(f"/api/sessions/{session_id}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            assert ws.receive_json()["type"] == "plan"
            approve_ok = client.post(
                f"/api/sessions/{session_id}/plans/{plan_id}/approve",
            )
            assert approve_ok.status_code == 202
            recv_status(ws, "idle")


def test_queued_turn_start_gate_and_mid_turn_engine_error_propagation(
    monkeypatch: MonkeyPatch,
) -> None:
    """Queued turn hitting cap fails deterministically; mid-turn keeps code."""
    prepare_test_database()
    monkeypatch.setattr(settings, "max_concurrent_turns", 1)
    account = current_test_account()
    app, _ = make_ws_app()
    fake = _UserCapErrorEngine()
    app.state.turn_engine = fake

    with authenticated_test_client(app) as client:
        s1 = create_ws_session(client, title="Blocker")["id"]
        s2 = create_ws_session(client, title="Queued")["id"]

        # Start gated turn on s1 to fill the single global concurrency slot.
        with (
            client.websocket_connect(f"/api/sessions/{s1}/ws") as ws1,
            client.websocket_connect(f"/api/sessions/{s2}/ws") as ws2,
        ):
            assert ws1.receive_json()["type"] == "ready"
            assert ws2.receive_json()["type"] == "ready"

            ws1.send_json({"type": "user_message", "text": "gate-hold-slot"})
            assert fake.wait_started("gate-hold-slot", timeout=5.0)
            recv_status(ws1, "generating")

            # Queue turn on s2 while user is still below cap.
            _set_user_budget_sync(
                account.id,
                lifetime_tokens_used=900,
                max_total_tokens=1_000,
            )
            ws2.send_json({"type": "user_message", "text": "queued-turn-prompt"})
            recv_status(ws2, "queued")

            # Now user hits cap BEFORE s2 starts!
            _set_user_budget_sync(
                account.id,
                lifetime_tokens_used=1_000,
                max_total_tokens=1_000,
            )
            fake.release("gate-hold-slot")

            frames = recv_status(ws2, "failed")
            finished = next(f for f in frames if f.get("type") == "turn_finished")
            assert finished["finish_reason"] == "error"
            assert finished["error"] == {
                "code": USER_TOKEN_LIMIT_CODE,
                "message": USER_TOKEN_LIMIT_MESSAGE,
            }
            assert "queued-turn-prompt" not in fake.run_keys
            assert client.get(f"/api/sessions/{s2}").json()["last_error"] == (
                USER_TOKEN_LIMIT_MESSAGE
            )

        # Clear cap and verify mid-turn engine error carrying user_token_limit_reached
        # is NOT downgraded to model_error or internal_error.
        _set_user_budget_sync(
            account.id,
            lifetime_tokens_used=0,
            max_total_tokens=None,
        )
        s3 = create_ws_session(client, title="Mid-turn Session")["id"]
        with client.websocket_connect(f"/api/sessions/{s3}/ws") as ws3:
            assert ws3.receive_json()["type"] == "ready"
            ws3.send_json({"type": "user_message", "text": "trigger-user-cap-error"})
            frames = recv_status(ws3, "failed")
            finished = next(f for f in frames if f.get("type") == "turn_finished")
            assert finished["finish_reason"] == "error"
            assert finished["error"] == {
                "code": USER_TOKEN_LIMIT_CODE,
                "message": USER_TOKEN_LIMIT_MESSAGE,
            }
            s3_state = client.get(f"/api/sessions/{s3}").json()
            assert s3_state["status"] == "failed"
            assert s3_state["last_error"] == USER_TOKEN_LIMIT_MESSAGE


def test_full_worker_to_coordinator_user_token_limit_propagation_chain() -> None:
    """Full worker-to-coordinator chain preserves user_token_limit_reached."""
    # 1. Exact matcher vs generic quota error.
    assert is_user_token_limit_error(code="user_token_limit_reached")
    assert is_user_token_limit_error(message=USER_TOKEN_LIMIT_MESSAGE)
    assert is_user_token_limit_error(
        code="HTTP_409",
        message=f"gateway: {USER_TOKEN_LIMIT_MESSAGE}",
    )
    assert not is_user_token_limit_error(
        code="HTTP_429",
        message="Upstream provider quota exceeded",
    )

    # 2. harness_child.result_from_run takes precedence over status=409 & "quota"!
    turn_end_event = {
        "type": "turn/end",
        "data": {
            "turn": 1,
            "reason": {
                "kind": "error",
                "error": {
                    "code": "HTTP_409",
                    "message": USER_TOKEN_LIMIT_MESSAGE,
                    "status": 409,
                },
            },
        },
    }
    mapped = harness_child.result_from_run("", "error", [turn_end_event])
    assert mapped == {
        "type": "result",
        "outcome": "error",
        "code": USER_TOKEN_LIMIT_CODE,
        "message": USER_TOKEN_LIMIT_MESSAGE,
    }

    # Generic quota message still classifies as model_error (not user cap).
    generic_quota = harness_child.result_from_run(
        "",
        "error",
        [
            {
                "type": "turn/end",
                "data": {
                    "turn": 1,
                    "reason": {
                        "kind": "error",
                        "error": {
                            "code": "HTTP_429",
                            "message": "Provider quota exhausted",
                            "status": 429,
                        },
                    },
                },
            },
        ],
    )
    assert generic_quota["code"] == "model_error"

    # 3. harness_child.result_from_exception preserves user_token_limit_reached.
    class GatewayUserLimitError(Exception):
        code = "HTTP_409"

    exc = GatewayUserLimitError(f"gateway rejected: {USER_TOKEN_LIMIT_MESSAGE}")
    assert harness_child.result_from_exception(exc) == {
        "type": "result",
        "outcome": "error",
        "code": USER_TOKEN_LIMIT_CODE,
        "message": USER_TOKEN_LIMIT_MESSAGE,
    }

    # 4. supervisor._normalize_result preserves user_token_limit_reached.
    from atoms_backend.services.workspace import WorkspaceService

    supervisor = TurnSupervisor(WorkspaceService())
    dummy_active = ActiveWorkerTurn(
        session_id=str(uuid.uuid4()),
        turn_id=str(uuid.uuid4()),
        process=None,  # type: ignore[arg-type]
    )
    sup_result = supervisor._normalize_result(  # noqa: SLF001
        {
            "type": "result",
            "outcome": "error",
            "code": "model_error",
            "message": f"wrapped {USER_TOKEN_LIMIT_CODE}",
        },
        dummy_active,
    )
    assert sup_result == {
        "type": "result",
        "outcome": "error",
        "code": USER_TOKEN_LIMIT_CODE,
        "message": USER_TOKEN_LIMIT_MESSAGE,
    }

    # 5. ALLOWED_ENGINE_ERROR_CODES & WorkerTurnEngine._parse_result preserve it.
    assert USER_TOKEN_LIMIT_CODE in ALLOWED_ENGINE_ERROR_CODES
    parsed = WorkerTurnEngine._parse_result(  # noqa: SLF001
        {
            "type": "result",
            "outcome": "error",
            "code": USER_TOKEN_LIMIT_CODE,
            "message": USER_TOKEN_LIMIT_MESSAGE,
        },
    )
    assert isinstance(parsed, EngineError)
    assert parsed.code == USER_TOKEN_LIMIT_CODE
    assert parsed.message == USER_TOKEN_LIMIT_MESSAGE


def test_session_gateway_limiter_owner_floor_monotonic_across_concurrent_sessions() -> (
    None
):
    """Per-owner floor adds concurrent calls without undercounting delayed DB writes."""
    limiter = SessionGatewayLimiter()
    owner_id = uuid.uuid4()
    limiter.account_owner_provider_usage(owner_id, 4_999_000, 600)
    assert limiter.effective_owner_total(owner_id, 4_999_000) == 4_999_600
    limiter.account_owner_provider_usage(owner_id, 4_999_000, 600)
    assert limiter.effective_owner_total(owner_id, 4_999_000) == 5_000_200
