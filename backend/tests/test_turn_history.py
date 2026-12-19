"""Turn persistence, activity bounds, turns API, legacy, and reconciliation tests."""

import asyncio
import json
import time
import uuid
from typing import Any, cast

from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from sqlalchemy import Table, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from atoms_backend.db.models.session_model import (
    Message,
    MessageRole,
    Plan,
    PlanStatus,
    Session,
    SessionStatus,
    Turn,
    TurnActivity,
    TurnKind,
    TurnProgress,
    TurnStatus,
)
from atoms_backend.services.activity_sanitize import TRUNCATION_MARKER
from atoms_backend.settings import settings
from tests.auth_helpers import authenticated_test_client
from tests.fakes import ACTIVITY_BACKEND_SECRETS
from tests.ws_helpers import (
    create_ws_session,
    get_messages,
    get_session,
    make_ws_app,
    prepare_test_database,
    recv_status,
    recv_until,
)


def _get_turns(client: TestClient, session_id: str) -> list[dict[str, Any]]:
    """Fetch a session's persisted turns."""
    response = client.get(f"/api/sessions/{session_id}/turns")
    assert response.status_code == 200
    turns: list[dict[str, Any]] = response.json()["turns"]
    return turns


def _plan_session(client: TestClient, text: str) -> tuple[str, list[dict[str, Any]]]:
    """Run one planning turn to awaiting_plan and return session id + frames."""
    session = create_ws_session(client)
    sid = session["id"]
    with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
        ws.receive_json()
        ws.send_json({"type": "user_message", "text": text})
        frames = recv_status(ws, "awaiting_plan")
    return sid, frames


def test_activity_persistence_order_and_exact_shapes() -> None:
    """Persisted activity keeps arrival order and exact item shapes."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid, _frames = _plan_session(client, "activity-plan")
        turns = _get_turns(client, sid)
        activity = turns[0]["activity"]
        assert turns[0]["truncated"] is False
        assert activity == [
            {"kind": "thinking", "step": 1, "text": "planning thought"},
            {
                "kind": "tool_call",
                "step": 1,
                "call_id": "act_r",
                "name": "read",
                "arguments": '{"file_path":"requirements.md"}',
            },
            {
                "kind": "tool_result",
                "step": 1,
                "call_id": "act_r",
                "name": "read",
                "is_error": False,
                "summary": "requirements",
            },
            {
                "kind": "tool_call",
                "step": 2,
                "call_id": "act_g",
                "name": "glob",
                "arguments": '{"pattern":"*"}',
            },
            {
                "kind": "tool_result",
                "step": 2,
                "call_id": "act_g",
                "name": "glob",
                "is_error": False,
                "summary": "files",
            },
        ]


def test_thinking_bounds_freeze_marker_and_truncated_flag() -> None:
    """Aggregated thinking freezes at 8000 code points with marker/truncated."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid, _frames = _plan_session(client, "think-long")
        turns = _get_turns(client, sid)
        activity = turns[0]["activity"]
        assert turns[0]["truncated"] is True
        assert [item["kind"] for item in activity] == ["thinking", "thinking"]
        first = activity[0]
        assert first["step"] == 1
        assert len(first["text"]) == 8000
        assert first["text"].endswith(TRUNCATION_MARKER)
        assert activity[1] == {"kind": "thinking", "step": 2, "text": "short thought"}


def test_tool_argument_and_summary_bounds_do_not_set_truncated() -> None:
    """Per-item argument/summary truncation markers alone keep truncated false."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid, _frames = _plan_session(client, "args-long")
        turns = _get_turns(client, sid)
        activity = turns[0]["activity"]
        assert turns[0]["truncated"] is False
        tool_call = activity[0]
        tool_result = activity[1]
        assert tool_call["kind"] == "tool_call"
        assert len(tool_call["arguments"]) == 4000
        assert tool_call["arguments"].endswith(TRUNCATION_MARKER)
        assert tool_result["kind"] == "tool_result"
        assert len(tool_result["summary"]) == 1000
        assert tool_result["summary"].endswith(TRUNCATION_MARKER)


def test_activity_cap_200_orphan_tool_call_and_duplicate_thinking_position() -> None:
    """200-item cap sets truncated and may leave an unmatched tool_call."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid, _frames = _plan_session(client, "orphan-cap")
        turns = _get_turns(client, sid)
        activity = turns[0]["activity"]
        assert turns[0]["truncated"] is True
        assert len(activity) == 200
        assert activity[0] == {
            "kind": "thinking",
            "step": 1,
            "text": "one thinking item",
        }
        assert activity[-1] == {
            "kind": "tool_call",
            "step": 1,
            "call_id": "orbit_orphan",
            "name": "read",
            "arguments": '{"file_path":"b"}',
        }
        assert not any(
            item.get("kind") == "tool_result" and item.get("call_id") == "orbit_orphan"
            for item in activity
        )


def test_planning_blocked_tools_and_control_tools_excluded_and_no_derived_stage() -> (
    None
):
    """Blocked/control tools never appear publicly, in history, or as stages."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid = create_ws_session(client)["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json(
                {"type": "user_message", "text": "planning-blocked-tools"},
            )
            frames = recv_status(ws, "awaiting_plan")
        public_tools = [
            frame for frame in frames if frame["type"] in {"tool_call", "tool_result"}
        ]
        assert [frame["name"] for frame in public_tools] == ["read", "read"]
        stages = {
            frame["progress"]["stage"]
            for frame in frames
            if frame["type"] == "progress"
        }
        assert "building" not in stages
        assert "checking" not in stages
        turns = _get_turns(client, sid)
        assert [item["kind"] for item in turns[0]["activity"]] == [
            "tool_call",
            "tool_result",
        ]

        sid2, frames2 = _plan_session(client, "activity-control")
        public2 = [
            frame for frame in frames2 if frame["type"] in {"tool_call", "tool_result"}
        ]
        assert [frame["name"] for frame in public2] == ["read", "read"]
        activity2 = _get_turns(client, sid2)[0]["activity"]
        assert [item["name"] for item in activity2] == ["read", "read"]
        assert all(
            item["name"] not in {"report_progress", "propose_plan"}
            for item in activity2
        )


def test_planning_padded_tool_names_never_become_public_or_persisted() -> None:
    """Whitespace-padded blocked names leak to no frames, stages, or activity."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid, frames = _plan_session(client, "planning-padded-tools")
        assert not any(
            frame["type"] in {"tool_call", "tool_result"} for frame in frames
        )
        stages = {
            frame["progress"]["stage"]
            for frame in frames
            if frame["type"] == "progress"
        }
        assert stages.isdisjoint({"planning", "building", "checking"})
        turns = _get_turns(client, sid)
        assert turns[0]["status"] == "completed"
        assert turns[0]["activity"] == []
        assert turns[0]["truncated"] is False


def test_message_model_declares_turn_id_index() -> None:
    """ORM metadata matches migration ix_messages_turn_id to avoid drift."""
    table = cast(Table, Message.__table__)
    index_names = {index.name for index in table.indexes}
    assert "ix_messages_turn_id" in index_names


def test_activity_and_plan_sanitization_persisted(
    monkeypatch: MonkeyPatch,
) -> None:
    """Persisted activity and plan redact known secrets and server paths."""
    monkeypatch.setattr(
        settings,
        "deepseek_api_key",
        ACTIVITY_BACKEND_SECRETS[0],
    )
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid, _frames = _plan_session(client, "activity-sanitize")
        turns = _get_turns(client, sid)
        serialized = json.dumps(turns)
        secret = ACTIVITY_BACKEND_SECRETS[0]
        assert secret not in serialized
        assert "/opt/atoms-demo" not in serialized
        assert "[redacted]" in serialized
        assert "workspaces/" in serialized
        activity = turns[0]["activity"]
        assert activity[0]["kind"] == "thinking"
        assert "[redacted]" in activity[0]["text"]
        assert turns[0]["plan"]["title"].startswith("Sanitized [redacted]")


def test_activity_persistence_failure_omits_rows_without_failing_turn(
    monkeypatch: MonkeyPatch,
) -> None:
    """Activity persistence failure omits rows and keeps live frames flowing."""
    prepare_test_database()
    app, _fake = make_ws_app()
    coordinator = app.state.turn_coordinator

    async def _fail_new(*_args: Any, **_kwargs: Any) -> bool:
        return False

    monkeypatch.setattr(
        coordinator,
        "_persist_turn_activity_new",
        _fail_new,
    )
    with authenticated_test_client(app) as client:
        sid = create_ws_session(client)["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "activity-plan"})
            frames = recv_status(ws, "awaiting_plan")
            live = [
                frame
                for frame in frames
                if frame["type"] in {"thinking_delta", "tool_call", "tool_result"}
            ]
            assert live
            session = get_session(client, sid)
            assert session["status"] == "awaiting_plan"
            assert session["last_error"] is None
            turns = _get_turns(client, sid)
            assert turns[0]["status"] == "completed"
            assert turns[0]["activity"] == []
            assert turns[0]["truncated"] is False


def test_progress_persistence_missing_and_terminal_synthesis() -> None:
    """Missing progress stays null; stale running progress is synthesized."""
    prepare_test_database()
    app, _fake = make_ws_app()
    coordinator = app.state.turn_coordinator
    original = coordinator._persist_progress_best_effort  # noqa: SLF001

    async def _noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    with authenticated_test_client(app) as client:
        coordinator._persist_progress_best_effort = _noop  # noqa: SLF001
        try:
            sid = create_ws_session(client)["id"]
            with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
                ws.receive_json()
                ws.send_json({"type": "user_message", "text": "plan-happy"})
                recv_status(ws, "awaiting_plan")
        finally:
            coordinator._persist_progress_best_effort = original  # noqa: SLF001
        turns = _get_turns(client, sid)
        assert turns[0]["status"] == "completed"
        assert turns[0]["progress"] is None

        sid2 = create_ws_session(client)["id"]
        with client.websocket_connect(f"/api/sessions/{sid2}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "plan-happy"})
            recv_status(ws, "awaiting_plan")

    async def _make_stale() -> dict[str, Any]:
        engine = create_async_engine(str(settings.db_url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            turn = await db.scalar(
                select(Turn).where(Turn.session_id == uuid.UUID(sid2)),
            )
            assert turn is not None
            progress = await db.get(TurnProgress, turn.turn_id)
            assert progress is not None
            stale = dict(progress.progress)
            stale["status"] = "running"
            progress.progress = stale
            await db.commit()
        await engine.dispose()
        return stale

    stale = asyncio.run(_make_stale())
    with authenticated_test_client(app) as client:
        turns = _get_turns(client, sid2)
        synth = turns[0]["progress"]
        assert synth["status"] == "done"
        assert synth["stage"] == stale["stage"]
        assert synth["title"] == stale["title"]
        assert synth["plan"] == stale["plan"]
        assert synth["source"] == stale["source"]
        assert synth["updated_at"] != stale["updated_at"]


def test_legacy_session_empty_turns_and_null_turn_id_messages() -> None:
    """Legacy sessions have no fabricated turns and null message turn_ids."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]

        async def _insert_legacy() -> None:
            engine = create_async_engine(str(settings.db_url))
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as db:
                db.add(
                    Message(
                        id=uuid.uuid4(),
                        session_id=uuid.UUID(sid),
                        role=MessageRole.USER,
                        content="legacy message",
                        turn_id=None,
                    ),
                )
                await db.commit()
            await engine.dispose()

        asyncio.run(_insert_legacy())
        turns = _get_turns(client, sid)
        assert turns == []
        messages = get_messages(client, sid)
        assert messages[0]["content"] == "legacy message"
        assert messages[0]["turn_id"] is None

        missing = client.get(f"/api/sessions/{uuid.uuid4()}/turns")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "session_not_found"
        malformed = client.get("/api/sessions/not-a-uuid/turns")
        assert malformed.status_code == 404
        assert malformed.json()["error"]["code"] == "session_not_found"


def test_startup_reconciliation_marks_turns_progress_error_and_supersedes_plan() -> (
    None
):
    """Restart reconcile marks running turn/progress error and supersedes plan."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid = create_ws_session(client)["id"]

    async def _seed_interrupted() -> tuple[str, str]:
        engine = create_async_engine(str(settings.db_url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            session = await db.get(Session, uuid.UUID(sid))
            assert session is not None
            turn_id = uuid.uuid4()
            plan_id = uuid.uuid4()
            session.status = SessionStatus.GENERATING
            db.add(
                Turn(
                    turn_id=turn_id,
                    session_id=session.id,
                    kind=TurnKind.PLANNING,
                    status=TurnStatus.RUNNING,
                    requirement_history=["interrupted"],
                    activity_truncated=False,
                ),
            )
            await db.flush()
            db.add(
                TurnProgress(
                    turn_id=turn_id,
                    progress={
                        "stage": "analyzing",
                        "title": "Analyzing your request",
                        "detail": "Understanding what you need.",
                        "plan": [],
                        "status": "running",
                        "source": "derived",
                        "updated_at": "2026-12-19T00:00:00.000000Z",
                    },
                ),
            )
            db.add(
                Plan(
                    plan_id=plan_id,
                    turn_id=turn_id,
                    session_id=session.id,
                    title="Interrupted plan",
                    summary="Should be superseded.",
                    steps=[{"id": "a", "title": "A", "detail": None}],
                    status=PlanStatus.PENDING,
                ),
            )
            await db.commit()
            await engine.dispose()
            return str(turn_id), str(plan_id)

    _turn_id, plan_id = asyncio.run(_seed_interrupted())
    restarted_app, _restarted_fake = make_ws_app()
    with authenticated_test_client(restarted_app) as client:
        session = get_session(client, sid)
        assert session["status"] == "failed"
        assert session["last_error"]
        turns = _get_turns(client, sid)
        assert turns[0]["status"] == "error"
        assert turns[0]["progress"]["status"] == "error"
        assert turns[0]["progress"]["title"]
        assert turns[0]["plan"]["plan_id"] == plan_id
        assert turns[0]["plan"]["status"] == "superseded"
        assert turns[0]["plan"]["decided_at"] is not None
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready"
            assert ready["session"]["status"] == "failed"


def test_mid_turn_connect_snapshots_plan_activity_and_no_duplicates() -> None:  # noqa: PLR0915
    """Connect while active gets progress, pending plan, then activity snapshot."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws_a:
            ws_a.receive_json()
            ws_a.send_json({"type": "user_message", "text": "plan-mid-gate"})
            recv_until(
                ws_a,
                lambda frame: (
                    frame.get("type") == "plan" and frame["plan"]["status"] == "pending"
                ),
            )
            # Wait until both activity items have been persisted.
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                turns = _get_turns(client, sid)
                if len(turns[0]["activity"]) >= 3:
                    break
                time.sleep(0.01)
            assert turns[0]["status"] == "running"
            assert [item["kind"] for item in turns[0]["activity"]] == [
                "thinking",
                "tool_call",
                "tool_result",
            ]

            with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws_b:
                ready = ws_b.receive_json()
                assert ready["type"] == "ready"
                assert ready["session"]["status"] == "generating"
                progress = ws_b.receive_json()
                assert progress["type"] == "progress"
                assert progress["progress"]["status"] == "running"
                plan = ws_b.receive_json()
                assert plan["type"] == "plan"
                assert plan["plan"]["status"] == "pending"
                activity = ws_b.receive_json()
                assert activity["type"] == "activity_snapshot"
                assert activity["turn_id"] == plan["turn_id"]
                assert activity["truncated"] is False
                assert activity["activity"] == turns[0]["activity"]

                fake.release("plan-mid-gate")
                frames_b = recv_status(ws_b, "awaiting_plan")
                frames_a = recv_status(ws_a, "awaiting_plan")
                live_types_b = [
                    frame["type"]
                    for frame in frames_b
                    if frame["type"] in {"thinking_delta", "tool_call", "tool_result"}
                ]
                assert live_types_b == [
                    "thinking_delta",
                    "tool_call",
                    "tool_result",
                ]
                new_calls_b = [
                    frame["call_id"]
                    for frame in frames_b
                    if frame["type"] == "tool_call"
                ]
                assert new_calls_b == ["mid_2"]
                frames_a_calls = [
                    frame["call_id"]
                    for frame in frames_a
                    if frame["type"] == "tool_call"
                ]
                assert frames_a_calls == ["mid_2"]

            with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws_c:
                ready_c = ws_c.receive_json()
                assert ready_c["type"] == "ready"
                assert ready_c["session"]["status"] == "awaiting_plan"
                plan_c = ws_c.receive_json()
                assert plan_c["type"] == "plan"
                assert plan_c["plan"]["status"] == "pending"
                # No active-turn progress/activity snapshots after finish.
                ws_c.send_json({"type": "unknown"})
                error = ws_c.receive_json()
                assert error["type"] == "error"

            final_turns = _get_turns(client, sid)
            assert final_turns[0]["status"] == "completed"
            calls = [
                item["call_id"]
                for item in final_turns[0]["activity"]
                if item["kind"] == "tool_call"
            ]
            assert calls == ["mid_1", "mid_2"]
            thinking = final_turns[0]["activity"][0]
            assert thinking["text"] == "first second"


def test_final_delete_removes_all_turn_history_rows_in_one_cascade() -> None:
    """Final DELETE removes messages/turns/plans/progress/activity rows."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        sid, _frames = _plan_session(client, "activity-plan")
        assert client.post(f"/api/sessions/{sid}/delete").status_code == 202
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if get_session(client, sid)["status"] == "delete_ready":
                break
            time.sleep(0.02)
        assert get_session(client, sid)["status"] == "delete_ready"
        assert client.delete(f"/api/sessions/{sid}").status_code == 204

    # The session rows are already gone; verify no orphan references remain.
    async def _orphans() -> int:
        engine = create_async_engine(str(settings.db_url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            total = 0
            for model in (
                Session,
                Message,
                Turn,
                Plan,
                TurnProgress,
                TurnActivity,
            ):
                rows = await db.execute(select(model))
                total += len(rows.scalars().fetchall())
            await engine.dispose()
            return total

    assert asyncio.run(_orphans()) == 0
