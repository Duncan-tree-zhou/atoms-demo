"""Contract tests for the fixed 100M per-session token limit (#168)."""

import asyncio
import uuid
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from atoms_backend.constants import (
    SESSION_TOKEN_LIMIT_MESSAGE,
    SESSION_TOKEN_LIMIT_TOKENS,
)
from atoms_backend.db.models.session_model import (
    Plan,
    PlanStatus,
    Session,
    SessionStatus,
    SessionUsage,
)
from atoms_backend.errors import ErrorCode
from atoms_backend.services.session_limit import (
    SESSION_TOKEN_LIMIT_CODE,
    is_session_token_limit_error,
)
from atoms_backend.services.usage import (
    get_session_total_tokens,
    is_session_token_limit_reached,
)
from atoms_backend.settings import Settings, settings
from atoms_backend.time_utils import utc_now
from tests.auth_helpers import (
    authenticated_test_client,
    current_admin_account,
    mint_session_for_user,
)
from tests.feature_helpers import feature_client, poll_until_async
from tests.ws_helpers import (
    create_ws_session,
    get_messages,
    get_session,
    make_ws_app,
    prepare_test_database,
    recv_status,
    recv_until,
    seed_pending_plan,
    set_session_status,
)

MODEL_CALL_FAILED = {
    "code": SESSION_TOKEN_LIMIT_CODE,
    "message": SESSION_TOKEN_LIMIT_MESSAGE,
}


async def _open_session_status(client: Any, session_id: str, status: str) -> Any:
    """Poll the session endpoint until it reaches ``status``."""
    return await poll_until_async(
        lambda: _session_with_status(client, session_id, status),
    )


async def _session_with_status(
    client: Any,
    session_id: str,
    status: str,
) -> dict[str, Any] | None:
    """Return the session payload when its status matches, else None."""
    response = await client.get(f"/api/sessions/{session_id}")
    assert response.status_code == 200
    payload: dict[str, Any] = response.json()
    return payload if payload["status"] == status else None


async def _create_session_async(client: Any, json: Any = None) -> str:
    """Create one session via the public API and return its id."""
    response = await client.post("/api/sessions", json=json or {})
    assert response.status_code == 201
    return str(response.json()["id"])


async def _seed_usage_factory(
    factory: Any,
    session_id: str,
    rows: list[tuple[str, int, int, int, int]],
) -> None:
    """Insert seeded usage rows through an existing session factory."""
    async with factory() as db:
        for provider, input_tokens, output_tokens, cached, request_count in rows:
            db.add(
                SessionUsage(
                    session_id=uuid.UUID(session_id),
                    provider=provider,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cached_input_tokens=cached,
                    request_count=request_count,
                    last_used_at=utc_now(),
                ),
            )
        await db.commit()


async def _seed_usage_db(
    session_id: str,
    rows: list[tuple[str, int, int, int, int]],
) -> None:
    """Insert seeded usage rows using a fresh temporary engine."""
    engine = create_async_engine(str(settings.db_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        await _seed_usage_factory(factory, session_id, rows)
    finally:
        await engine.dispose()


def _seed_usage(
    session_id: str,
    rows: list[tuple[str, int, int, int, int]],
) -> None:
    """Synchronous wrapper for seeding usage rows in TestClient tests."""
    asyncio.run(_seed_usage_db(session_id, rows))


async def _set_session_fields_db(
    session_id: str,
    *,
    status: SessionStatus | None = None,
    last_error: str | None = None,
    set_last_error: bool = False,
) -> None:
    """Update persisted session status/last_error for precedence tests."""
    engine = create_async_engine(str(settings.db_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            row = await db.get(Session, uuid.UUID(session_id))
            assert row is not None
            if status is not None:
                row.status = status
            if set_last_error:
                row.last_error = last_error
            await db.commit()
    finally:
        await engine.dispose()


async def _set_plan_status_db(
    plan_id: str,
    status: PlanStatus,
) -> None:
    """Set one persisted plan's decision status."""
    engine = create_async_engine(str(settings.db_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            row = await db.get(Plan, uuid.UUID(plan_id))
            assert row is not None
            row.status = status
            row.decided_at = utc_now() if status != PlanStatus.PENDING else None
            await db.commit()
    finally:
        await engine.dispose()


def _snapshot(client: Any, session_id: str) -> dict[str, Any]:
    """Capture session/messages/turns JSON for no-side-effect assertions."""
    turns_response = client.get(f"/api/sessions/{session_id}/turns")
    assert turns_response.status_code == 200
    return {
        "session": get_session(client, session_id),
        "messages": get_messages(client, session_id),
        "turns": turns_response.json()["turns"],
    }


def _frame_index(frames: list[dict[str, Any]], frame_type: str) -> int:
    """Return the index of the last frame of a type."""
    return max(
        index for index, frame in enumerate(frames) if frame.get("type") == frame_type
    )


def test_fixed_limit_constant_and_not_configurable(monkeypatch: MonkeyPatch) -> None:
    """The cap is a fixed constant with no env/settings override knob."""
    assert SESSION_TOKEN_LIMIT_TOKENS == 100_000_000
    assert type(SESSION_TOKEN_LIMIT_TOKENS) is int
    expected_message = (
        "This session has reached its 100M token limit. "
        "Start a new session to continue."
    )
    assert expected_message == SESSION_TOKEN_LIMIT_MESSAGE
    assert ErrorCode.SESSION_TOKEN_LIMIT_REACHED.value == "session_token_limit_reached"
    for name in (
        "ATOMS_BACKEND_SESSION_TOKEN_LIMIT_TOKENS",
        "ATOMS_BACKEND_SESSION_TOKEN_LIMIT",
        "ATOMS_SESSION_TOKEN_LIMIT_TOKENS",
        "ATOMS_SESSION_TOKEN_LIMIT",
        "SESSION_TOKEN_LIMIT_TOKENS",
    ):
        monkeypatch.setenv(name, "5")
    fresh = Settings()
    dumped = fresh.model_dump()
    assert not any("session_token" in key for key in dumped)
    assert not any("token_limit" in key for key in dumped)
    assert getattr(fresh, "session_token_limit_tokens", None) is None
    assert getattr(settings, "session_token_limit_tokens", None) is None
    assert SESSION_TOKEN_LIMIT_TOKENS == 100_000_000


@pytest.mark.parametrize(
    ("code", "message", "expected"),
    [
        ("session_token_limit_reached", None, True),
        (None, SESSION_TOKEN_LIMIT_MESSAGE, True),
        ("HTTP_409", "HTTP 409: session_token_limit_reached", True),
        ("HTTP_409", f"HTTP 409: {SESSION_TOKEN_LIMIT_MESSAGE}", True),
        ("model_error", "The request body is too large.", False),
        ("agent_error", "User wrote 100M token limit? no", False),
        (
            "agent_error",
            "provider error: session token limit reached",
            False,
        ),
        (None, None, False),
    ],
)
def test_session_token_limit_error_detection(
    code: str | None,
    message: str | None,
    expected: bool,
) -> None:
    """Detection matches the frozen code/message without broad reclassification."""
    assert is_session_token_limit_error(code=code, message=message) is expected


@pytest.mark.anyio
async def test_usage_helper_sums_providers_at_boundary() -> None:
    """Helper sums recorded input+output across providers, cached not added."""
    async with feature_client() as (app, client, _publish):
        session_id = await _create_session_async(client)
        await _seed_usage_factory(
            app.state.db_session_factory,
            session_id,
            [
                ("deepseek", 60_000_000, 25_000_000, 40_000_000, 4),
                ("future-provider", 9_999_999, 4_999_999, 1_000_000, 2),
            ],
        )
        parsed = uuid.UUID(session_id)
        async with app.state.db_session_factory() as db:
            assert await get_session_total_tokens(db, parsed) == 99_999_998
            assert await is_session_token_limit_reached(db, parsed) is False
            future = await db.get(SessionUsage, (parsed, "future-provider"))
            assert future is not None
            future.output_tokens += 1
            await db.commit()
            assert await get_session_total_tokens(db, parsed) == 99_999_999
            assert await is_session_token_limit_reached(db, parsed) is False
            future = await db.get(SessionUsage, (parsed, "future-provider"))
            assert future is not None
            future.input_tokens += 1
            await db.commit()
            assert await get_session_total_tokens(db, parsed) == 100_000_000
            assert await is_session_token_limit_reached(db, parsed) is True
            future = await db.get(SessionUsage, (parsed, "future-provider"))
            assert future is not None
            future.output_tokens += 1
            await db.commit()
            assert await get_session_total_tokens(db, parsed) == 100_000_001
            assert await is_session_token_limit_reached(db, parsed) is True


@pytest.mark.anyio
async def test_usage_sessions_always_exposes_fixed_limit() -> None:
    """GET /api/usage/sessions always carries the read-only fixed integer cap."""
    async with feature_client(as_admin=True) as (app, client, _publish):
        empty = await client.get("/api/usage/sessions")
        assert empty.status_code == 200
        assert empty.headers["cache-control"] == "no-store"
        empty_payload = empty.json()
        assert set(empty_payload) == {"providers", "session_token_limit", "sessions"}
        assert empty_payload["session_token_limit"] == 100_000_000
        assert type(empty_payload["session_token_limit"]) is int
        assert empty_payload["sessions"] == []

        session_id = await _create_session_async(client)
        await _seed_usage_factory(
            app.state.db_session_factory,
            session_id,
            [
                ("deepseek", 10, 20, 5, 1),
                ("future-provider", 30, 40, 10, 1),
            ],
        )
        response = await client.get("/api/usage/sessions")
        assert response.status_code == 200
        payload = response.json()
        assert set(payload) == {"providers", "session_token_limit", "sessions"}
        assert payload["session_token_limit"] == 100_000_000
        assert type(payload["session_token_limit"]) is int
        entry = payload["sessions"][0]
        assert entry["total_tokens"] == 100
        assert [item["provider"] for item in entry["by_provider"]] == [
            "deepseek",
            "future-provider",
        ]


@pytest.mark.parametrize(
    "rows",
    [
        [
            ("deepseek", 60_000_000, 25_000_000, 40_000_000, 4),
            ("future-provider", 10_000_000, 5_000_000, 3_000_000, 2),
        ],
        [("deepseek", 100_000_001, 0, 0, 1)],
    ],
)
def test_ws_user_message_at_cap_rejected_without_side_effects(
    rows: list[tuple[str, int, int, int, int]],
) -> None:
    """At/above 100M WS user_message returns cap error, persists nothing."""
    prepare_test_database()
    app, _fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with authenticated_test_client(app, token=admin_token) as client:
        session = create_ws_session(client, title="Keep title")
        sid = session["id"]
        _seed_usage(sid, rows)
        before = _snapshot(client, sid)
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready"
            ws.send_json(
                {
                    "type": "user_message",
                    "text": "blocked message",
                    "client_message_id": "cid-blocked",
                },
            )
            assert ws.receive_json() == {
                "type": "error",
                **MODEL_CALL_FAILED,
            }
            # Connection stays open and keeps rejecting; validation still first.
            ws.send_json({"type": "user_message", "text": "blocked again"})
            assert ws.receive_json() == {"type": "error", **MODEL_CALL_FAILED}
            ws.send_json({"type": "user_message", "text": "   "})
            assert ws.receive_json() == {
                "type": "error",
                "code": "invalid_request",
                "message": "user_message requires non-empty text.",
            }
            ws.send_json(
                {
                    "type": "user_message",
                    "text": "ok",
                    "client_message_id": 123,
                },
            )
            assert ws.receive_json() == {
                "type": "error",
                "code": "invalid_request",
                "message": "user_message requires non-empty text.",
            }
        assert _snapshot(client, sid) == before
        assert get_session(client, sid)["status"] == "idle"


def test_ws_user_message_below_cap_accepted_with_cached_subset() -> None:
    """Below 100M accepts; large cached input is not double counted."""
    prepare_test_database()
    app, _fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with authenticated_test_client(app, token=admin_token) as client:
        session = create_ws_session(client)
        sid = session["id"]
        _seed_usage(
            sid,
            [
                ("deepseek", 60_000_000, 25_000_000, 50_000_000, 4),
                ("future-provider", 10_000_000, 4_999_999, 1_000_000, 2),
            ],
        )
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json(
                {
                    "type": "user_message",
                    "text": "hello",
                    "session_token_limit": 1,
                    "session_token_limit_tokens": 1,
                },
            )
            frames = recv_status(ws, "awaiting_plan")
        assert any(
            frame.get("type") == "user_message"
            and frame["message"]["content"] == "hello"
            for frame in frames
        )
        assert not any(frame.get("type") == "error" for frame in frames)
        stored = get_session(client, sid)
        assert stored["status"] == "awaiting_plan"
        assert stored["title"] == "hello"
        messages = get_messages(client, sid)
        assert [message["role"] for message in messages] == ["user", "assistant"]
        assert messages[0]["content"] == "hello"


def test_ws_rejects_at_cap_from_failed_and_awaiting_plan_preserves_state() -> None:
    """Rejected messages leave failed/awaiting_plan state and plan unchanged."""
    prepare_test_database()
    app, _fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with authenticated_test_client(app, token=admin_token) as client:
        failed = create_ws_session(client, title="Failed title")
        failed_id = failed["id"]
        set_session_status(failed_id, SessionStatus.FAILED)
        asyncio.run(
            _set_session_fields_db(
                failed_id,
                status=SessionStatus.FAILED,
                last_error="Previous failure.",
                set_last_error=True,
            ),
        )
        _seed_usage(failed_id, [("deepseek", 100_000_000, 0, 0, 1)])
        failed_before = _snapshot(client, failed_id)
        with client.websocket_connect(f"/api/sessions/{failed_id}/ws") as ws:
            ready = ws.receive_json()
            assert ready["session"]["status"] == "failed"
            ws.send_json({"type": "user_message", "text": "retry after fail"})
            assert ws.receive_json() == {"type": "error", **MODEL_CALL_FAILED}
        failed_after = _snapshot(client, failed_id)
        assert failed_after == failed_before
        assert failed_after["session"]["status"] == "failed"
        assert failed_after["session"]["last_error"] == "Previous failure."

        awaiting = create_ws_session(client, title="Awaiting title")
        awaiting_id = awaiting["id"]
        plan_id = seed_pending_plan(
            awaiting_id,
            "old requirement",
            title="Old pending plan",
        )
        _seed_usage(awaiting_id, [("deepseek", 100_000_000, 0, 0, 1)])
        awaiting_before = _snapshot(client, awaiting_id)
        with client.websocket_connect(f"/api/sessions/{awaiting_id}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            snapshot_plan = ws.receive_json()
            assert snapshot_plan["type"] == "plan"
            assert snapshot_plan["plan"]["plan_id"] == plan_id
            assert snapshot_plan["plan"]["status"] == "pending"
            ws.send_json({"type": "user_message", "text": "make it simpler"})
            assert ws.receive_json() == {"type": "error", **MODEL_CALL_FAILED}
            # No superseded plan or turn/status frame preceded/followed it.
            ws.send_json({"type": "user_message", "text": " "})
            assert ws.receive_json() == {
                "type": "error",
                "code": "invalid_request",
                "message": "user_message requires non-empty text.",
            }
        awaiting_after = _snapshot(client, awaiting_id)
        assert awaiting_after == awaiting_before
        assert awaiting_after["session"]["status"] == "awaiting_plan"
        assert awaiting_after["turns"][0]["plan"]["status"] == "pending"


def test_ws_user_message_precedence_before_cap() -> None:
    """Validation/status conflicts keep precedence over the cap rejection."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        validating = create_ws_session(client)
        _seed_usage(validating["id"], [("deepseek", 100_000_000, 0, 0, 1)])
        with client.websocket_connect(
            f"/api/sessions/{validating['id']}/ws",
        ) as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "user_message", "text": ""})
            assert ws.receive_json()["code"] == "invalid_request"
            ws.send_json({"type": "user_message", "text": "ok", "client_message_id": 1})
            assert ws.receive_json()["code"] == "invalid_request"

        publishing = create_ws_session(client)
        _seed_usage(publishing["id"], [("deepseek", 100_000_000, 0, 0, 1)])
        set_session_status(publishing["id"], SessionStatus.PUBLISHING)
        with client.websocket_connect(
            f"/api/sessions/{publishing['id']}/ws",
        ) as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "user_message", "text": "while publishing"})
            assert ws.receive_json()["code"] == "publish_in_progress"

        for status in (
            SessionStatus.DELETING,
            SessionStatus.DELETE_READY,
            SessionStatus.DELETE_FAILED,
        ):
            deleting = create_ws_session(client)
            _seed_usage(deleting["id"], [("deepseek", 100_000_000, 0, 0, 1)])
            set_session_status(deleting["id"], status)
            with client.websocket_connect(
                f"/api/sessions/{deleting['id']}/ws",
            ) as ws:
                assert ws.receive_json()["type"] == "ready"
                ws.send_json({"type": "user_message", "text": "while deleting"})
                assert ws.receive_json()["code"] == "session_deleting"

        gated = create_ws_session(client)
        try:
            with client.websocket_connect(
                f"/api/sessions/{gated['id']}/ws",
            ) as ws:
                assert ws.receive_json()["type"] == "ready"
                ws.send_json({"type": "user_message", "text": "gate-hold"})
                assert fake.wait_started("gate-hold", timeout=5.0)
                _seed_usage(gated["id"], [("deepseek", 100_000_000, 0, 0, 1)])
                ws.send_json({"type": "user_message", "text": "second message"})
                frame = recv_until(
                    ws,
                    lambda item: item.get("type") == "error",
                )[-1]
                assert frame["code"] == "turn_in_progress"
        finally:
            fake.release("gate-hold")


@pytest.mark.parametrize(
    "rows",
    [
        [
            ("deepseek", 60_000_000, 25_000_000, 40_000_000, 4),
            ("future-provider", 10_000_000, 5_000_000, 3_000_000, 2),
        ],
        [("deepseek", 100_000_001, 0, 0, 1)],
    ],
)
def test_approve_plan_at_cap_rejected_without_side_effects(
    rows: list[tuple[str, int, int, int, int]],
) -> None:
    """Approve at/above 100M returns 409 cap, no-store, plan stays pending."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client, title="Awaiting title")
        sid = session["id"]
        plan_id = seed_pending_plan(
            sid,
            "approval requirement",
            title="Pending approval plan",
        )
        _seed_usage(sid, rows)
        before = _snapshot(client, sid)
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            assert ws.receive_json()["plan"]["status"] == "pending"
            response = client.post(
                f"/api/sessions/{sid}/plans/{plan_id}/approve",
            )
            assert response.status_code == 409
            assert response.headers["cache-control"] == "no-store"
            assert response.json() == {"error": MODEL_CALL_FAILED}
            # No approval broadcast occurred: next frame is our invalid frame.
            ws.send_json({"type": "user_message", "text": ""})
            assert ws.receive_json()["code"] == "invalid_request"
        assert _snapshot(client, sid) == before
        assert get_session(client, sid)["status"] == "awaiting_plan"
        assert fake.run_requests == []


def test_approve_plan_below_cap_accepted_with_extra_fields_ignored() -> None:
    """Approve below 100M succeeds; extra limit-like body fields are ignored."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        plan_id = seed_pending_plan(sid, "approval below", title="Below cap plan")
        _seed_usage(sid, [("deepseek", 60_000_000, 39_999_999, 20_000_000, 3)])
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            assert ws.receive_json()["plan"]["status"] == "pending"
            response = client.post(
                f"/api/sessions/{sid}/plans/{plan_id}/approve",
                json={
                    "session_token_limit": 1,
                    "session_token_limit_tokens": 1,
                    "token_limit": 1,
                },
            )
            assert response.status_code == 202
            assert response.json()["status"] in {"generating", "queued"}
            recv_status(ws, "idle")
        stored = get_session(client, sid)
        assert stored["status"] == "idle"
        assert stored["last_error"] is None
        turns = client.get(f"/api/sessions/{sid}/turns").json()["turns"]
        assert turns[0]["plan"]["status"] == "approved"
        messages = get_messages(client, sid)
        assert messages[0]["role"] == "user"
        assert messages[0]["content"] == "Approve plan: Below cap plan"
        assert fake.run_requests[-1].turn_kind == "execution"


@pytest.mark.anyio
async def test_approve_precedence_and_cap_after_plan_state() -> None:
    """Existing auth/404/status/plan-state errors precede the cap check."""
    async with feature_client() as (app, client, _publish):
        sid = await _create_session_async(client)
        from tests.ws_helpers import seed_pending_plan_async

        plan_id = await seed_pending_plan_async(sid, "precedence")
        await _seed_usage_factory(
            app.state.db_session_factory,
            sid,
            [("deepseek", 100_000_000, 0, 0, 1)],
        )
        path = f"/api/sessions/{sid}/plans/{plan_id}/approve"
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as anonymous:
            unauthenticated = await anonymous.post(path)
        assert unauthenticated.status_code == 401
        assert unauthenticated.json()["error"]["code"] == "not_authenticated"

        missing = await client.post(
            f"/api/sessions/{uuid.uuid4()}/plans/{plan_id}/approve",
        )
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "session_not_found"

        missing_plan = await client.post(
            f"/api/sessions/{sid}/plans/{uuid.uuid4()}/approve",
        )
        assert missing_plan.status_code == 404
        assert missing_plan.json()["error"]["code"] == "plan_not_found"
        malformed_plan = await client.post(
            f"/api/sessions/{sid}/plans/not-a-uuid/approve",
        )
        assert malformed_plan.status_code == 404
        assert malformed_plan.json()["error"]["code"] == "plan_not_found"

        for status, code in (
            (SessionStatus.DELETING, "session_deleting"),
            (SessionStatus.DELETE_READY, "session_deleting"),
            (SessionStatus.DELETE_FAILED, "session_deleting"),
            (SessionStatus.PUBLISHING, "publish_in_progress"),
            (SessionStatus.QUEUED, "turn_in_progress"),
            (SessionStatus.GENERATING, "turn_in_progress"),
        ):
            await _set_session_fields_db(sid, status=status)
            response = await client.post(path)
            assert response.status_code == 409
            assert response.json()["error"]["code"] == code

        await _set_session_fields_db(sid, status=SessionStatus.AWAITING_PLAN)
        await _set_plan_status_db(plan_id, PlanStatus.SUPERSEDED)
        not_pending = await client.post(path)
        assert not_pending.status_code == 409
        assert not_pending.json()["error"]["code"] == "plan_not_pending"

        await _set_plan_status_db(plan_id, PlanStatus.PENDING)
        capped = await client.post(path)
        assert capped.status_code == 409
        assert capped.headers["cache-control"] == "no-store"
        assert capped.json() == {"error": MODEL_CALL_FAILED}

        turns = (await client.get(f"/api/sessions/{sid}/turns")).json()["turns"]
        assert turns[0]["plan"]["status"] == "pending"
        session = (await client.get(f"/api/sessions/{sid}")).json()
        assert session["status"] == "awaiting_plan"
        messages = (await client.get(f"/api/sessions/{sid}/messages")).json()
        assert messages["messages"] == []


def test_cap_mid_turn_execution_failure_semantics_and_post_failure_reject() -> None:  # noqa: PLR0915
    """A mid-turn cap error ends error/retains tools and keeps session failed."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client, title="Mid-turn limit")
        sid = session["id"]
        plan_id = seed_pending_plan(
            sid,
            "token-limit-mid-turn",
            title="Mid-turn plan",
        )
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            assert ws.receive_json()["plan"]["status"] == "pending"
            approved = client.post(f"/api/sessions/{sid}/plans/{plan_id}/approve")
            assert approved.status_code == 202
            frames = recv_status(ws, "failed")
        finished = next(
            frame for frame in frames if frame.get("type") == "turn_finished"
        )
        assert finished["turn_kind"] == "execution"
        assert finished["finish_reason"] == "error"
        assert finished["error"] == MODEL_CALL_FAILED
        progress_frames = [frame for frame in frames if frame.get("type") == "progress"]
        assert progress_frames[-1]["progress"]["status"] == "error"
        assert frames.index(progress_frames[-1]) < frames.index(finished)
        assert not any(frame.get("type") == "assistant_message" for frame in frames)
        final_session = [
            frame["session"] for frame in frames if frame.get("type") == "session"
        ][-1]
        assert final_session["status"] == "failed"
        assert final_session["last_error"] == SESSION_TOKEN_LIMIT_MESSAGE

        stored = get_session(client, sid)
        assert stored["status"] == "failed"
        assert stored["last_error"] == SESSION_TOKEN_LIMIT_MESSAGE
        messages = get_messages(client, sid)
        assert [message["role"] for message in messages] == ["user"]
        assert messages[0]["content"] == "Approve plan: Mid-turn plan"
        turns = client.get(f"/api/sessions/{sid}/turns").json()["turns"]
        assert [turn["kind"] for turn in turns] == ["planning", "execution"]
        execution = turns[1]
        assert execution["status"] == "error"
        assert execution["progress"]["status"] == "error"
        activity = execution["activity"]
        assert [item["kind"] for item in activity] == [
            "thinking",
            "tool_call",
            "tool_result",
        ]
        assert fake.run_requests[-1].turn_kind == "execution"

        _seed_usage(sid, [("deepseek", 100_000_000, 0, 0, 1)])
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ready = ws.receive_json()
            assert ready["session"]["status"] == "failed"
            ws.send_json({"type": "user_message", "text": "retry"})
            assert ws.receive_json() == {"type": "error", **MODEL_CALL_FAILED}
        after = get_session(client, sid)
        assert after["status"] == "failed"
        assert after["last_error"] == SESSION_TOKEN_LIMIT_MESSAGE
        assert len(get_messages(client, sid)) == 1
        # Approval follows plan-state precedence over cap on a failed session.
        decided = client.post(f"/api/sessions/{sid}/plans/{plan_id}/approve")
        assert decided.status_code == 409
        assert decided.json()["error"]["code"] == "plan_not_pending"


def test_cap_planning_failure_supersedes_pending_plan() -> None:
    """Planning mid-turn cap failure supersedes plan, no assistant/mutation."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "user_message", "text": "token-limit-plan"})
            frames = recv_status(ws, "failed")
        plan_frames = [frame for frame in frames if frame.get("type") == "plan"]
        assert [frame["plan"]["status"] for frame in plan_frames] == [
            "pending",
            "superseded",
        ]
        finished = next(
            frame for frame in frames if frame.get("type") == "turn_finished"
        )
        assert finished["turn_kind"] == "planning"
        assert finished["error"] == MODEL_CALL_FAILED
        progress_frames = [frame for frame in frames if frame.get("type") == "progress"]
        assert progress_frames[-1]["progress"]["status"] == "error"
        assert frames.index(plan_frames[-1]) < frames.index(progress_frames[-1])
        assert frames.index(progress_frames[-1]) < frames.index(finished)
        assert not any(frame.get("type") == "assistant_message" for frame in frames)
        stored = get_session(client, sid)
        assert stored["status"] == "failed"
        assert stored["last_error"] == SESSION_TOKEN_LIMIT_MESSAGE
        messages = get_messages(client, sid)
        assert [message["role"] for message in messages] == ["user"]
        assert messages[0]["content"] == "token-limit-plan"
        turns = client.get(f"/api/sessions/{sid}/turns").json()["turns"]
        assert turns[0]["status"] == "error"
        assert turns[0]["progress"]["status"] == "error"
        assert turns[0]["plan"]["status"] == "superseded"
        assert turns[0]["activity"] == []
        assert fake.run_requests[-1].turn_kind == "planning"

        _seed_usage(sid, [("deepseek", 100_000_000, 0, 0, 1)])
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["session"]["status"] == "failed"
            ws.send_json({"type": "user_message", "text": "another try"})
            assert ws.receive_json() == {"type": "error", **MODEL_CALL_FAILED}
        after = get_session(client, sid)
        assert after["status"] == "failed"
        assert after["last_error"] == SESSION_TOKEN_LIMIT_MESSAGE
        assert len(get_messages(client, sid)) == 1


def test_queued_turn_start_gate_fails_without_engine_execution(
    monkeypatch: MonkeyPatch,
) -> None:
    """A queued turn that starts at/above the cap fails before model/tool code."""
    prepare_test_database()
    monkeypatch.setattr(settings, "max_concurrent_turns", 1)
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        gated = create_ws_session(client)
        queued = create_ws_session(client)
        try:
            with (
                client.websocket_connect(f"/api/sessions/{gated['id']}/ws") as ws_a,
                client.websocket_connect(f"/api/sessions/{queued['id']}/ws") as ws_b,
            ):
                assert ws_a.receive_json()["type"] == "ready"
                assert ws_b.receive_json()["type"] == "ready"
                ws_a.send_json({"type": "user_message", "text": "gate-hold"})
                assert fake.wait_started("gate-hold", timeout=5.0)
                ws_b.send_json({"type": "user_message", "text": "hello-queued"})
                recv_status(ws_b, "queued")
                _seed_usage(queued["id"], [("deepseek", 100_000_000, 0, 0, 1)])
                fake.release("gate-hold")
                frames = recv_status(ws_b, "failed")
        finally:
            fake.release("gate-hold")
        finished = next(
            frame for frame in frames if frame.get("type") == "turn_finished"
        )
        assert finished["turn_kind"] == "planning"
        assert finished["error"] == MODEL_CALL_FAILED
        progress_frames = [frame for frame in frames if frame.get("type") == "progress"]
        assert progress_frames[-1]["progress"]["status"] == "error"
        assert not any(frame.get("type") == "assistant_message" for frame in frames)
        stored = get_session(client, queued["id"])
        assert stored["status"] == "failed"
        assert stored["last_error"] == SESSION_TOKEN_LIMIT_MESSAGE
        assert "hello-queued" not in fake.run_keys
        assert [r.turn_kind for r in fake.run_requests] == ["planning"]
        assert [m["role"] for m in get_messages(client, queued["id"])] == ["user"]


def test_turn_start_usage_check_db_error_fails_closed(
    monkeypatch: MonkeyPatch,
) -> None:
    """Turn start fails closed before engine execution if usage cannot be read."""
    prepare_test_database()
    app, fake = make_ws_app()
    coordinator = app.state.turn_coordinator

    async def broken_check(_session_id: str) -> bool:
        raise RuntimeError("db-secret-turn-start")

    monkeypatch.setattr(
        coordinator,
        "_session_token_limit_reached",
        broken_check,
    )
    with authenticated_test_client(app) as client:
        session = create_ws_session(client, title="Turn start fail closed")
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "user_message", "text": "should not run"})
            frames = recv_status(ws, "failed")
        finished = next(
            frame for frame in frames if frame.get("type") == "turn_finished"
        )
        assert finished["finish_reason"] == "error"
        assert finished["error"] == {
            "code": "internal_error",
            "message": "The session token limit could not be verified.",
        }
        progress_frames = [frame for frame in frames if frame.get("type") == "progress"]
        assert progress_frames[-1]["progress"]["status"] == "error"
        assert not any(frame.get("type") == "assistant_message" for frame in frames)
        stored = get_session(client, sid)
        assert stored["status"] == "failed"
        assert stored["last_error"] == (
            "The session token limit could not be verified."
        )
        assert [m["role"] for m in get_messages(client, sid)] == ["user"]
        turns = client.get(f"/api/sessions/{sid}/turns").json()["turns"]
        assert turns[0]["status"] == "error"
        assert turns[0]["progress"]["status"] == "error"
        assert fake.run_requests == []
        assert fake.run_keys == []


def test_new_session_has_fresh_cap_unaffected_by_capped_session() -> None:
    """Another capped session never blocks a brand-new session's own 100M cap."""
    prepare_test_database()
    app, _fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with authenticated_test_client(app, token=admin_token) as client:
        capped = create_ws_session(client)
        _seed_usage(capped["id"], [("deepseek", 100_000_000, 0, 0, 1)])
        fresh = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{fresh['id']}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "user_message", "text": "fresh session"})
            frames = recv_status(ws, "awaiting_plan")
        assert not any(frame.get("type") == "error" for frame in frames)
        assert get_session(client, fresh["id"])["status"] == "awaiting_plan"
        assert [m["role"] for m in get_messages(client, fresh["id"])] == [
            "user",
            "assistant",
        ]
        usage = client.get("/api/usage/sessions").json()
        entries = {item["session_id"]: item for item in usage["sessions"]}
        assert entries[capped["id"]]["total_tokens"] == 100_000_000
        assert entries[fresh["id"]]["total_tokens"] == 0
        assert usage["session_token_limit"] == 100_000_000


def test_create_session_ignores_extra_limit_like_fields() -> None:
    """POST /api/sessions ignores extra limit-like fields and keeps shape."""
    prepare_test_database()
    app, _fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with authenticated_test_client(app, token=admin_token) as client:
        response = client.post(
            "/api/sessions",
            json={
                "title": "Extra ignored",
                "session_token_limit": 1,
                "session_token_limit_tokens": 1,
                "token_limit": 1,
            },
        )
        assert response.status_code == 201
        payload = response.json()
        assert payload["title"] == "Extra ignored"
        assert set(payload) == {
            "id",
            "title",
            "status",
            "published_url",
            "published_at",
            "last_error",
            "created_at",
            "updated_at",
        }
        assert "session_token_limit" not in payload


@pytest.mark.anyio
async def test_non_model_operations_allowed_at_cap() -> None:
    """Read/config/share/notifications/publish/delete stay allowed at 100M."""
    async with feature_client(as_admin=True) as (app, client, publish):
        sid = await _create_session_async(client)
        await _seed_usage_factory(
            app.state.db_session_factory,
            sid,
            [("deepseek", 100_000_000, 0, 0, 1)],
        )
        sessions = await client.get("/api/sessions")
        assert sessions.status_code == 200
        assert any(item["id"] == sid for item in sessions.json()["sessions"])
        assert (await client.get(f"/api/sessions/{sid}")).status_code == 200
        assert (await client.get(f"/api/sessions/{sid}/messages")).status_code == 200
        assert (await client.get(f"/api/sessions/{sid}/turns")).status_code == 200
        usage = await client.get("/api/usage/sessions")
        assert usage.status_code == 200
        assert usage.json()["session_token_limit"] == 100_000_000

        config = await client.put(
            f"/api/sessions/{sid}/config",
            json={"route_names": ["cap-alias"]},
        )
        assert config.status_code == 200
        assert config.json()["route_names"] == ["cap-alias"]
        assert (await client.get(f"/api/sessions/{sid}/config")).status_code == 200

        notifications = await client.put(
            f"/api/sessions/{sid}/notifications",
            json={
                "webhooks": [],
                "email": {"enabled": False, "recipients": []},
            },
        )
        assert notifications.status_code == 200
        assert (
            await client.get(f"/api/sessions/{sid}/notifications")
        ).status_code == 200

        published = await client.post(f"/api/sessions/{sid}/publish")
        assert published.status_code == 202
        finished = await _open_session_status(client, sid, "idle")
        assert finished["published_url"] is not None
        assert len(publish.build_calls) == 1
        assert (await client.get(f"/api/sessions/{sid}/share")).status_code == 200
        qr = await client.get(
            f"/api/sessions/{sid}/share/qr?format=svg&size=256",
        )
        assert qr.status_code == 200

        started_delete = await client.post(f"/api/sessions/{sid}/delete")
        assert started_delete.status_code == 202
        await _open_session_status(client, sid, "delete_ready")
        final_delete = await client.delete(f"/api/sessions/{sid}")
        assert final_delete.status_code == 204
        assert (await client.get(f"/api/sessions/{sid}")).status_code == 404
        assert app.state.turn_engine.run_requests == []
