"""Plan-first coordinator flow, approval, revision, and abnormal-path tests."""

import asyncio
import contextlib
import json
import time
import uuid
from typing import Any

from fastapi.testclient import TestClient
from httpx import ASGITransport
from pytest import MonkeyPatch

from atoms_backend.db.models.session_model import SessionStatus
from atoms_backend.services.task_context import TASK_DATA_END, TASK_DATA_FENCE
from atoms_backend.settings import settings
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import (
    authenticated_async_client,
    authenticated_test_client,
    current_admin_account,
    mint_session_for_user,
)
from tests.ws_helpers import (
    create_ws_session,
    get_messages,
    get_session,
    get_session_row,
    make_ws_app,
    prepare_test_database,
    prepare_test_database_async,
    recv_status,
    recv_until,
    seed_pending_plan_async,
)

PLAN_MISSING_MESSAGE = "The agent did not propose a plan. Please try again."
GUARD_UNAVAILABLE_MESSAGE = "Planning mode is unavailable. Please try again."


def _task_data(prompt: str) -> dict[str, Any]:
    """Extract the JSON task data block from a composed prompt."""
    assert TASK_DATA_FENCE in prompt
    assert TASK_DATA_END in prompt
    start = prompt.index(TASK_DATA_FENCE) + len(TASK_DATA_FENCE)
    end = prompt.index(TASK_DATA_END, start)
    data: dict[str, Any] = json.loads(prompt[start:end].strip())
    return data


def _progress_frames(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return progress frames from a list."""
    return [frame for frame in frames if frame.get("type") == "progress"]


def _frame_index(
    frames: list[dict[str, Any]],
    predicate: Any,
) -> int:
    """Return first index matching a frame predicate."""
    return next(index for index, frame in enumerate(frames) if predicate(frame))


def _get_turns(client: TestClient, session_id: str) -> list[dict[str, Any]]:
    """Fetch persisted turns via the public endpoint."""
    response = client.get(f"/api/sessions/{session_id}/turns")
    assert response.status_code == 200
    turns: list[dict[str, Any]] = response.json()["turns"]
    return turns


def test_planning_happy_path_approval_and_turn_history() -> None:  # noqa: PLR0915
    """Initial planning -> awaiting_plan -> approve -> execution -> idle."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json(
                {
                    "type": "user_message",
                    "text": "plan-happy",
                    "client_message_id": "cid-plan",
                },
            )
            planning_frames = recv_status(ws, "awaiting_plan")
            assert [frame["type"] for frame in planning_frames] == [
                "user_message",
                "session",
                "status",
                "progress",
                "plan",
                "progress",
                "assistant_message",
                "progress",
                "turn_finished",
                "session",
                "status",
            ]
            assert planning_frames[0]["turn_kind"] == "planning"
            assert planning_frames[0]["client_message_id"] == "cid-plan"
            assert (
                planning_frames[0]["message"]["turn_id"]
                == planning_frames[0]["turn_id"]
            )
            plan_frame = planning_frames[4]
            plan = plan_frame["plan"]
            assert plan_frame["turn_id"] == plan["turn_id"]
            assert plan["status"] == "pending"
            assert plan["decided_at"] is None
            assert plan["title"] == "Cozy tea shop landing page"
            assert [step["id"] for step in plan["steps"]] == ["inspect", "build"]
            finished = planning_frames[8]
            assert finished == {
                "type": "turn_finished",
                "turn_id": plan["turn_id"],
                "turn_kind": "planning",
                "finish_reason": "completed",
            }
            progress = _progress_frames(planning_frames)
            assert [frame["seq"] for frame in progress] == [1, 2, 3]
            assert progress[-1]["progress"]["status"] == "done"
            assert max(
                idx
                for idx, frame in enumerate(planning_frames)
                if frame["type"] == "progress"
            ) < _frame_index(
                planning_frames,
                lambda frame: frame["type"] == "turn_finished",
            )

            stored = get_session(client, sid)
            assert stored["status"] == "awaiting_plan"
            assert stored["last_error"] is None
            messages = get_messages(client, sid)
            assert [message["role"] for message in messages] == [
                "user",
                "assistant",
            ]
            assert messages[0]["turn_id"] == plan["turn_id"]
            assert messages[1]["turn_id"] == plan["turn_id"]
            turns = _get_turns(client, sid)
            assert len(turns) == 1
            assert turns[0]["kind"] == "planning"
            assert turns[0]["status"] == "completed"
            assert turns[0]["plan"]["status"] == "pending"
            assert turns[0]["progress"]["status"] == "done"
            assert turns[0]["activity"] == []
            assert turns[0]["truncated"] is False
            assert "requirement_history" not in turns[0]

            approval = client.post(
                f"/api/sessions/{sid}/plans/{plan['plan_id']}/approve",
            )
            assert approval.status_code == 202
            approval_session = approval.json()
            assert approval_session["status"] in {"generating", "queued"}
            assert approval_session["last_error"] is None
            execution_frames = recv_status(ws, "idle")
            assert [frame["type"] for frame in execution_frames] == [
                "plan",
                "user_message",
                "session",
                "status",
                "progress",
                "assistant_delta",
                "progress",
                "assistant_message",
                "progress",
                "turn_finished",
                "session",
                "status",
            ]
            approved_plan = execution_frames[0]["plan"]
            assert approved_plan["status"] == "approved"
            assert approved_plan["decided_at"] is not None
            assert execution_frames[1]["turn_kind"] == "execution"
            assert execution_frames[1]["message"]["role"] == "user"
            assert (
                execution_frames[1]["message"]["content"]
                == "Approve plan: Cozy tea shop landing page"
            )
            exec_turn_id = execution_frames[1]["turn_id"]
            assert execution_frames[1]["message"]["turn_id"] == exec_turn_id
            assert execution_frames[9]["turn_kind"] == "execution"
            assert execution_frames[9]["finish_reason"] == "completed"
            assert execution_frames[-1]["status"] == "idle"

            turns = _get_turns(client, sid)
            assert len(turns) == 2
            assert turns[0]["plan"]["status"] == "approved"
            assert turns[1]["kind"] == "execution"
            assert turns[1]["plan"] is None
            assert turns[1]["status"] == "completed"
            assert turns[1]["progress"]["status"] == "done"
            messages = get_messages(client, sid)
            assert [m["role"] for m in messages] == [
                "user",
                "assistant",
                "user",
                "assistant",
            ]
            assert messages[2]["content"] == (
                "Approve plan: Cozy tea shop landing page"
            )
            assert messages[2]["turn_id"] == exec_turn_id
            assert messages[3]["turn_id"] == exec_turn_id

            second = client.post(
                f"/api/sessions/{sid}/plans/{plan['plan_id']}/approve",
            )
            assert second.status_code == 409
            assert second.json()["error"]["code"] == "plan_not_pending"


def test_revision_supersedes_plan_and_preserves_requirement_history() -> None:
    """Revision supersedes the old plan and reaches the execution prompt."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json(
                {"type": "user_message", "text": "Build a tea shop page"},
            )
            first_frames = recv_status(ws, "awaiting_plan")
            first_plan = next(
                frame["plan"] for frame in first_frames if frame["type"] == "plan"
            )
            first_data = _task_data(fake.run_requests[0].prompt)
            assert first_data["mode"] == "initial"
            assert first_data["pending_plan"] is None
            assert first_data["requirement_history"] == [
                {"index": 0, "text": "Build a tea shop page"},
            ]

            ws.send_json(
                {"type": "user_message", "text": "make the hero bright blue"},
            )
            revision_frames = recv_status(ws, "awaiting_plan")
            assert revision_frames[0]["type"] == "plan"
            superseded = revision_frames[0]["plan"]
            assert superseded["plan_id"] == first_plan["plan_id"]
            assert superseded["status"] == "superseded"
            assert superseded["decided_at"] is not None
            assert revision_frames[1]["type"] == "user_message"
            assert revision_frames[1]["turn_kind"] == "planning"
            revision_plan = next(
                frame["plan"]
                for frame in revision_frames
                if frame["type"] == "plan" and frame["plan"]["status"] == "pending"
            )
            assert revision_plan["plan_id"] != first_plan["plan_id"]
            revision_data = _task_data(fake.run_requests[1].prompt)
            assert revision_data["mode"] == "revision"
            assert revision_data["requirement_history"] == [
                {"index": 0, "text": "Build a tea shop page"},
                {"index": 1, "text": "make the hero bright blue"},
            ]
            assert revision_data["pending_plan"]["title"] == first_plan["title"]
            assert revision_data["pending_plan"]["summary"] == first_plan["summary"]
            assert revision_data["pending_plan"]["steps"] == first_plan["steps"]

            approval = client.post(
                f"/api/sessions/{sid}/plans/{revision_plan['plan_id']}/approve",
            )
            assert approval.status_code == 202
            recv_status(ws, "idle")
            exec_data = _task_data(fake.run_requests[2].prompt)
            assert exec_data["requirement_history"] == [
                {"index": 0, "text": "Build a tea shop page"},
                {"index": 1, "text": "make the hero bright blue"},
            ]
            assert exec_data["approved_plan"]["plan_id"] == (revision_plan["plan_id"])
            assert exec_data["approved_plan"]["title"] == revision_plan["title"]
            assert "make the hero bright blue" in fake.run_requests[2].prompt

            turns = _get_turns(client, sid)
            assert [turn["kind"] for turn in turns] == [
                "planning",
                "planning",
                "execution",
            ]
            assert turns[0]["plan"]["status"] == "superseded"
            assert turns[0]["plan"]["decided_at"] is not None
            assert turns[1]["plan"]["status"] == "approved"
            assert turns[2]["plan"] is None

            old_approval = client.post(
                f"/api/sessions/{sid}/plans/{first_plan['plan_id']}/approve",
            )
            assert old_approval.status_code == 409
            assert old_approval.json()["error"]["code"] == "plan_not_pending"


def test_same_turn_latest_plan_replaces_earlier_without_superseded_frame() -> None:
    """Only the latest accepted same-turn plan is stored and exposed."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "plan-two"})
            frames = recv_status(ws, "awaiting_plan")
            plan_frames = [frame for frame in frames if frame["type"] == "plan"]
            assert len(plan_frames) == 2
            assert all(frame["plan"]["status"] == "pending" for frame in plan_frames)
            assert (
                plan_frames[0]["plan"]["plan_id"] != plan_frames[1]["plan"]["plan_id"]
            )
            assert not any(
                frame["plan"]["status"] == "superseded" for frame in plan_frames
            )
            turns = _get_turns(client, sid)
            assert turns[0]["plan"]["title"] == "Second plan"
            assert turns[0]["plan"]["plan_id"] == plan_frames[1]["plan"]["plan_id"]


def test_plan_invalid_or_missing_fails_plan_missing() -> None:
    """Invalid proposals are ignored and completion without a plan fails."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "plan-invalid"})
            frames = recv_status(ws, "failed")
            assert [frame["type"] for frame in frames if frame["type"] == "plan"] == []
            finished = next(
                frame for frame in frames if frame["type"] == "turn_finished"
            )
            assert finished == {
                "type": "turn_finished",
                "turn_id": finished["turn_id"],
                "turn_kind": "planning",
                "finish_reason": "error",
                "error": {
                    "code": "plan_missing",
                    "message": PLAN_MISSING_MESSAGE,
                },
            }
            progress = _progress_frames(frames)
            assert progress[-1]["progress"]["status"] == "error"
            assert frames.index(progress[-1]) < frames.index(finished)
            session_row = get_session(client, sid)
            assert session_row["status"] == "failed"
            assert session_row["last_error"] == PLAN_MISSING_MESSAGE
            messages = get_messages(client, sid)
            assert [m["role"] for m in messages] == ["user"]
            turns = _get_turns(client, sid)
            assert turns[0]["status"] == "error"
            assert turns[0]["plan"] is None
            assert turns[0]["progress"]["status"] == "error"


def test_planning_guard_unavailable_fails_closed_with_exact_frames() -> None:
    """Guard failure fails before plan with deterministic error frames."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json(
                {"type": "user_message", "text": "plan-guard-unavailable"},
            )
            frames = recv_status(ws, "failed")
            finished = next(
                frame for frame in frames if frame["type"] == "turn_finished"
            )
            assert finished["turn_kind"] == "planning"
            assert finished["finish_reason"] == "error"
            assert finished["error"] == {
                "code": "planning_guard_unavailable",
                "message": GUARD_UNAVAILABLE_MESSAGE,
            }
            progress = _progress_frames(frames)
            assert progress[-1]["progress"]["status"] == "error"
            assert frames.index(progress[-1]) < frames.index(finished)
            session_row = get_session(client, sid)
            assert session_row["status"] == "failed"
            assert session_row["last_error"] == GUARD_UNAVAILABLE_MESSAGE
            assert [m["role"] for m in get_messages(client, sid)] == ["user"]
            assert _get_turns(client, sid)[0]["plan"] is None


def test_abnormal_planning_error_and_timeout_supersede_pending_plan(
    monkeypatch: MonkeyPatch,
) -> None:
    """Error/timeout after a plan broadcast supersede before final frames."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "plan-then-error"})
            frames = recv_status(ws, "failed")
            plan_frames = [frame for frame in frames if frame["type"] == "plan"]
            assert [frame["plan"]["status"] for frame in plan_frames] == [
                "pending",
                "superseded",
            ]
            assert plan_frames[1]["plan"]["decided_at"] is not None
            final_progress = _progress_frames(frames)[-1]
            finished = next(
                frame for frame in frames if frame["type"] == "turn_finished"
            )
            assert frames.index(plan_frames[1]) < frames.index(final_progress)
            assert frames.index(final_progress) < frames.index(finished)
            assert finished["turn_kind"] == "planning"
            assert finished["error"]["code"] == "model_error"
            assert get_session(client, sid)["status"] == "failed"
            turns = _get_turns(client, sid)
            assert turns[0]["status"] == "error"
            assert turns[0]["plan"]["status"] == "superseded"
            assert turns[0]["plan"]["decided_at"] is not None

        monkeypatch.setattr(settings, "turn_timeout_seconds", 0.25)
        timeout_session = create_ws_session(client)
        tsid = timeout_session["id"]
        with client.websocket_connect(f"/api/sessions/{tsid}/ws") as ws:
            ws.receive_json()
            ws.send_json(
                {"type": "user_message", "text": "plan-then-timeout"},
            )
            frames = recv_status(ws, "failed")
            plan_frames = [frame for frame in frames if frame["type"] == "plan"]
            assert [frame["plan"]["status"] for frame in plan_frames] == [
                "pending",
                "superseded",
            ]
            finished = next(
                frame for frame in frames if frame["type"] == "turn_finished"
            )
            assert finished["error"]["code"] == "timeout"
            final_progress = _progress_frames(frames)[-1]
            assert frames.index(plan_frames[1]) < frames.index(final_progress)
            assert frames.index(final_progress) < frames.index(finished)
            turns = _get_turns(client, tsid)
            assert turns[0]["plan"]["status"] == "superseded"


def test_running_cancel_planning_supersedes_pending_plan_before_final_frames() -> None:
    """Running cancel after propose_plan supersedes the pending plan."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "plan-then-cancel"})
            recv_until(
                ws,
                lambda frame: (
                    frame.get("type") == "plan" and frame["plan"]["status"] == "pending"
                ),
            )
            assert fake.wait_started("plan-then-cancel")
            ws.send_json({"type": "cancel"})
            frames = recv_status(ws, "idle")
            plan_frames = [frame for frame in frames if frame["type"] == "plan"]
            assert len(plan_frames) == 1
            assert plan_frames[0]["plan"]["status"] == "superseded"
            progress = _progress_frames(frames)
            assert progress[-1]["progress"]["status"] == "cancelled"
            finished = next(
                frame for frame in frames if frame["type"] == "turn_finished"
            )
            assert finished["finish_reason"] == "cancelled"
            assert finished["turn_kind"] == "planning"
            assert frames.index(plan_frames[0]) < frames.index(progress[-1])
            assert frames.index(progress[-1]) < frames.index(finished)
            assert get_session(client, sid)["status"] == "idle"
            turns = _get_turns(client, sid)
            assert turns[0]["status"] == "cancelled"
            assert turns[0]["plan"]["status"] == "superseded"
            assert get_messages(client, sid)[-1]["role"] == "user"
            assert "pending" not in [f["plan"]["status"] for f in plan_frames]


def test_approval_precedence_and_second_approve() -> None:  # noqa: PLR0915
    """Approval errors follow the deterministic contract precedence."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        missing = client.post(
            f"/api/sessions/{uuid.uuid4()}/plans/{uuid.uuid4()}/approve",
        )
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "session_not_found"

        session = create_ws_session(client)
        sid = session["id"]
        # Status conflicts precede plan existence checks.
        for status, code in (
            (SessionStatus.DELETING, "session_deleting"),
            (SessionStatus.DELETE_READY, "session_deleting"),
            (SessionStatus.DELETE_FAILED, "session_deleting"),
            (SessionStatus.PUBLISHING, "publish_in_progress"),
            (SessionStatus.QUEUED, "turn_in_progress"),
            (SessionStatus.GENERATING, "turn_in_progress"),
        ):
            row = get_session_row(sid)
            assert row["status"] in {"idle", "failed"}
            # Use direct DB update helper from ws_helpers.
            from tests.ws_helpers import set_session_status

            set_session_status(sid, status)
            response = client.post(
                f"/api/sessions/{sid}/plans/{uuid.uuid4()}/approve",
            )
            assert response.status_code == 409
            assert response.json()["error"]["code"] == code
            set_session_status(sid, SessionStatus.IDLE)

        # Plan not found (including malformed id) on an idle session.
        not_found = client.post(
            f"/api/sessions/{sid}/plans/{uuid.uuid4()}/approve",
        )
        assert not_found.status_code == 404
        assert not_found.json()["error"]["code"] == "plan_not_found"
        malformed_plan = client.post(
            f"/api/sessions/{sid}/plans/not-a-uuid/approve",
        )
        assert malformed_plan.status_code == 404
        assert malformed_plan.json()["error"]["code"] == "plan_not_found"

        # Create a pending plan through the real planning turn flow.
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "plan-happy"})
            frames = recv_status(ws, "awaiting_plan")
            plan = next(frame["plan"] for frame in frames if frame["type"] == "plan")
            assert plan["status"] == "pending"
            # Non-pending/superseded plan id returns plan_not_pending after
            # status checks (plan exists but is not the current pending plan).
            # First approve normally; execution is gated so a second approve
            # hits turn_in_progress.
        # Prepare a gated execution: approve and immediately approve again.
        # The default execution script completes quickly, so instead use a
        # gated prompt for a separate session.
        gate_session = create_ws_session(client)
        gsid = gate_session["id"]
        with client.websocket_connect(f"/api/sessions/{gsid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "exec-gate"})
            frames = recv_status(ws, "awaiting_plan")
            gplan = next(frame["plan"] for frame in frames if frame["type"] == "plan")
            first = client.post(
                f"/api/sessions/{gsid}/plans/{gplan['plan_id']}/approve",
            )
            assert first.status_code == 202
            import time

            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                requests = fake.run_requests
                if len(requests) >= 2 and requests[-1].turn_kind == "execution":
                    break
                time.sleep(0.01)
            assert fake.run_requests[-1].turn_kind == "execution"
            second = client.post(
                f"/api/sessions/{gsid}/plans/{gplan['plan_id']}/approve",
            )
            assert second.status_code == 409
            assert second.json()["error"]["code"] == "turn_in_progress"
            fake.release("exec-gate")
            recv_status(ws, "idle")

        # After completion the already-approved plan is plan_not_pending.
        done = client.post(
            f"/api/sessions/{gsid}/plans/{gplan['plan_id']}/approve",
        )
        assert done.status_code == 409
        assert done.json()["error"]["code"] == "plan_not_pending"


def test_publish_plan_pending_and_delete_from_awaiting_plan() -> None:
    """awaiting_plan blocks publish and delete supersedes the pending plan."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "plan-happy"})
            recv_status(ws, "awaiting_plan")
            publish = client.post(f"/api/sessions/{sid}/publish")
            assert publish.status_code == 409
            assert publish.json()["error"]["code"] == "plan_pending"

            delete = client.post(f"/api/sessions/{sid}/delete")
            assert delete.status_code == 202
            assert delete.json()["status"] == "deleting"
            deletion_frames = recv_until(
                ws,
                lambda frame: (
                    frame.get("type") == "status" and frame.get("status") == "deleting"
                ),
            )
            assert deletion_frames[0]["type"] == "plan"
            assert deletion_frames[0]["plan"]["status"] == "superseded"
            assert deletion_frames[0]["plan"]["decided_at"] is not None
            assert deletion_frames[1]["type"] == "delete_progress"

            # Wait for delete_ready then verify history is retained.
            def _ready() -> bool:
                return get_session(client, sid)["status"] == "delete_ready"

            import time

            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not _ready():
                time.sleep(0.02)
            assert _ready()
            turns = _get_turns(client, sid)
            assert len(turns) == 1
            assert turns[0]["plan"]["status"] == "superseded"
            final = client.delete(f"/api/sessions/{sid}")
            assert final.status_code == 204
            assert client.get(f"/api/sessions/{sid}").status_code == 404
            assert client.get(f"/api/sessions/{sid}/turns").status_code == 404
            assert client.get(f"/api/sessions/{sid}/messages").status_code == 404


def test_planning_outcome_persistence_failure_supersedes_plan(
    monkeypatch: MonkeyPatch,
) -> None:
    """A planning persistence failure supersedes pending plan before error."""
    prepare_test_database()
    app, _fake = make_ws_app()
    coordinator = app.state.turn_coordinator

    async def failing_persist(
        _turn: Any,
        _final_text: str,
    ) -> list[dict[str, object]]:
        raise RuntimeError("simulated outcome persistence failure")

    monkeypatch.setattr(coordinator, "_persist_completed", failing_persist)
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "plan-happy"})
            frames = recv_status(ws, "failed")
            plan_frames = [frame for frame in frames if frame["type"] == "plan"]
            assert [frame["plan"]["status"] for frame in plan_frames] == [
                "pending",
                "superseded",
            ]
            final_progress = _progress_frames(frames)[-1]
            finished = next(
                frame for frame in frames if frame["type"] == "turn_finished"
            )
            assert frames.index(plan_frames[1]) < frames.index(final_progress)
            assert frames.index(final_progress) < frames.index(finished)
            assert finished["turn_kind"] == "planning"
            assert finished["error"]["code"] == "internal_error"
            assert finished["error"]["message"] == (
                "The turn result could not be saved."
            )
            stored = get_session(client, sid)
            assert stored["status"] == "failed"
            assert stored["last_error"] == "The turn result could not be saved."
            assert [m["role"] for m in get_messages(client, sid)] == ["user"]
            turns = _get_turns(client, sid)
            assert turns[0]["status"] == "error"
            assert turns[0]["plan"]["status"] == "superseded"
            assert turns[0]["progress"]["status"] == "error"


async def test_approval_concurrent_single_winner_and_internal_error(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """Concurrent approvals have one winner; unexpected DB error is 500."""
    await prepare_test_database_async()
    app, fake = make_ws_app()
    async with (
        lifespan_setup(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        session = (await client.post("/api/sessions", json={})).json()
        sid = session["id"]
        plan_id = await seed_pending_plan_async(
            sid,
            "gate-run",
            title="Plan for gate-run",
        )
        first, second = await asyncio.gather(
            client.post(f"/api/sessions/{sid}/plans/{plan_id}/approve"),
            client.post(f"/api/sessions/{sid}/plans/{plan_id}/approve"),
        )
        response_codes = sorted([first.status_code, second.status_code])
        assert response_codes == [202, 409]
        conflict = first if first.status_code == 409 else second
        assert conflict.json()["error"]["code"] == "turn_in_progress"
        assert await asyncio.to_thread(fake.wait_started, "gate-run", 5.0)
        messages = (await client.get(f"/api/sessions/{sid}/messages")).json()[
            "messages"
        ]
        assert [m["role"] for m in messages] == ["user"]
        assert messages[0]["content"] == "Approve plan: Plan for gate-run"
        turns = (await client.get(f"/api/sessions/{sid}/turns")).json()["turns"]
        assert [t["kind"] for t in turns] == ["planning", "execution"]
        assert turns[0]["plan"]["status"] == "approved"
        assert turns[1]["plan"] is None
        fake.release("gate-run")
        deadline = time.monotonic() + 5
        current: dict[str, Any] = {}
        while time.monotonic() < deadline:
            current = (await client.get(f"/api/sessions/{sid}")).json()
            if current["status"] == "idle":
                break
            await asyncio.sleep(0.02)
        assert current["status"] == "idle"

        # Unexpected DB error maps to 500 internal_error with no state change.
        session2 = (await client.post("/api/sessions", json={})).json()
        sid2 = session2["id"]
        plan2 = await seed_pending_plan_async(sid2, "hello")
        coordinator = app.state.turn_coordinator

        @contextlib.asynccontextmanager
        async def failing_db() -> Any:
            raise RuntimeError("database unavailable")
            yield  # pragma: no cover

        original_db = coordinator._db  # noqa: SLF001
        coordinator._db = failing_db  # type: ignore[method-assign]  # noqa: SLF001
        try:
            failed = await client.post(
                f"/api/sessions/{sid2}/plans/{plan2}/approve",
            )
        finally:
            coordinator._db = original_db  # type: ignore[method-assign]  # noqa: SLF001
        assert failed.status_code == 500
        assert failed.json()["error"]["code"] == "internal_error"
        session2_after = (await client.get(f"/api/sessions/{sid2}")).json()
        assert session2_after["status"] == "awaiting_plan"
        turns2 = (await client.get(f"/api/sessions/{sid2}/turns")).json()["turns"]
        assert len(turns2) == 1
        assert turns2[0]["plan"]["plan_id"] == plan2
        assert turns2[0]["plan"]["status"] == "pending"
        messages2 = (await client.get(f"/api/sessions/{sid2}/messages")).json()[
            "messages"
        ]
        assert messages2 == []


def test_planning_turns_share_fifo_queue_and_queued_cancel_has_no_plan() -> None:
    """Planning turns follow global max-3 FIFO; queued cancel emits no plan."""
    prepare_test_database()
    app, fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with (
        authenticated_test_client(app, token=admin_token) as client,
        contextlib.ExitStack() as stack,
    ):
        sessions = [create_ws_session(client) for _ in range(5)]
        opened = [
            stack.enter_context(
                client.websocket_connect(f"/api/sessions/{row['id']}/ws"),
            )
            for row in sessions
        ]
        for ws in opened:
            assert ws.receive_json()["type"] == "ready"
        for index in range(3):
            prompt = f"gate-p{index + 1}"
            opened[index].send_json({"type": "user_message", "text": prompt})
            frames = recv_status(opened[index], "generating")
            assert any(
                frame["type"] == "user_message" and frame["turn_kind"] == "planning"
                for frame in frames
            )
            assert fake.wait_started(prompt)
        for index in range(3, 5):
            prompt = f"gate-p{index + 1}"
            opened[index].send_json({"type": "user_message", "text": prompt})
            frames = recv_until(
                opened[index],
                lambda frame: (
                    frame.get("type") == "status" and frame.get("status") == "queued"
                ),
            )
            assert frames[0]["type"] == "user_message"
            assert frames[0]["turn_kind"] == "planning"
            assert not fake.wait_started(prompt, timeout=0.1)
        assert fake.run_keys == ["gate-p1", "gate-p2", "gate-p3"]

        opened[4].send_json({"type": "cancel"})
        cancelled = recv_status(opened[4], "idle")
        assert not any(frame.get("type") == "plan" for frame in cancelled)
        finished = next(
            frame for frame in cancelled if frame["type"] == "turn_finished"
        )
        assert finished["finish_reason"] == "cancelled"
        assert finished["turn_kind"] == "planning"
        assert get_session(client, sessions[4]["id"])["status"] == "idle"
        assert [m["role"] for m in get_messages(client, sessions[4]["id"])] == [
            "user",
        ]

        fake.release("gate-p1")
        assert fake.wait_started("gate-p4", timeout=5.0)
        start_p4 = recv_until(
            opened[3],
            lambda frame: frame.get("type") == "progress" and frame["seq"] == 2,
        )
        assert any(
            frame["type"] == "session" and frame["session"]["status"] == "generating"
            for frame in start_p4
        )
        done_p1 = recv_status(opened[0], "awaiting_plan")
        assert any(
            frame["type"] == "turn_finished"
            and frame["finish_reason"] == "completed"
            and frame["turn_kind"] == "planning"
            for frame in done_p1
        )
        fake.release("gate-p2")
        fake.release("gate-p3")
        fake.release("gate-p4")
        for index in (1, 2, 3):
            done = recv_status(opened[index], "awaiting_plan")
            assert any(
                frame["type"] == "turn_finished"
                and frame["finish_reason"] == "completed"
                for frame in done
            )
        assert fake.run_keys == ["gate-p1", "gate-p2", "gate-p3", "gate-p4"]
