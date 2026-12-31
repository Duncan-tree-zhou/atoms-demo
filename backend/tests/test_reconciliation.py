"""Tests for restart/shutdown status reconciliation and persistence fallbacks."""

import contextlib
from datetime import UTC, datetime
from typing import Any

from pytest import MonkeyPatch

from atoms_backend.db.models.session_model import SessionStatus
from tests.auth_helpers import (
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
    recv_status,
    recv_until,
    set_session_status,
    start_pending_execution,
)


def _session_frame(
    frames: list[dict[str, Any]], status: str | None = None
) -> dict[str, Any]:
    """Return the first session frame matching an optional status."""
    for frame in frames:
        if frame.get("type") != "session":
            continue
        if status is None or frame["session"]["status"] == status:
            return frame
    raise AssertionError("session frame not found")


def _parse_ts(value: str) -> datetime:
    """Parse a contract ISO UTC timestamp."""
    assert value.endswith("Z")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def test_startup_reconciles_non_terminal_sessions() -> None:
    """Sessions left queued/generating/publishing become failed on startup."""
    prepare_test_database()
    first_app, _first_fake = make_ws_app()
    with authenticated_test_client(first_app) as client:
        queued = create_ws_session(client, title="queued")
        generating = create_ws_session(client, title="generating")
        publishing = create_ws_session(client, title="publishing")
    for session, status in (
        (queued, SessionStatus.QUEUED),
        (generating, SessionStatus.GENERATING),
        (publishing, SessionStatus.PUBLISHING),
    ):
        set_session_status(session["id"], status)
    before = {
        session["id"]: get_session_row(session["id"])
        for session in (queued, generating, publishing)
    }
    for row in before.values():
        assert row["status"] in {"queued", "generating", "publishing"}

    restarted_app, _restarted_fake = make_ws_app()
    with authenticated_test_client(restarted_app) as client:
        for session in (queued, generating, publishing):
            stored = get_session(client, session["id"])
            assert stored["status"] == "failed"
            assert stored["last_error"]
            assert "server restart" in stored["last_error"]
            row = get_session_row(session["id"])
            assert row["status"] == "failed"
            assert row["updated_at"] > before[session["id"]]["updated_at"]

        with client.websocket_connect(
            f"/api/sessions/{generating['id']}/ws",
        ) as ws:
            ready = ws.receive_json()
            assert ready["session"]["status"] == "failed"
            ws.send_json({"type": "user_message", "text": "hello"})
            frames = recv_status(ws, "awaiting_plan")
            assert _session_frame(frames)["session"]["last_error"] is None
            assert any(
                frame.get("type") == "turn_finished"
                and frame.get("finish_reason") == "completed"
                for frame in frames
            )
        asserted = get_session(client, generating["id"])
        assert asserted["status"] == "awaiting_plan"
        assert asserted["last_error"] is None


def test_shutdown_reconciles_active_turn_status() -> None:
    """A graceful API shutdown marks an in-flight turn failed, not stuck."""
    prepare_test_database()
    app, fake = make_ws_app()
    session_id = ""
    before_updated_at: datetime | None = None
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        session_id = session["id"]
        with client.websocket_connect(f"/api/sessions/{session_id}/ws") as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "gate-shutdown"})
            recv_status(ws, "generating")
            assert fake.wait_started("gate-shutdown")
            before_updated_at = _parse_ts(
                get_session(client, session_id)["updated_at"],
            )
        assert get_session_row(session_id)["status"] == "generating"

    row = get_session_row(session_id)
    assert row["status"] == "failed"
    assert row["last_error"]
    assert "server shutdown" in row["last_error"]
    assert before_updated_at is not None
    assert row["updated_at"] > before_updated_at


def test_turn_outcome_persistence_failure_marks_session_failed(
    monkeypatch: MonkeyPatch,
) -> None:
    """A failing outcome DB write still fails/broadcasts the session safely."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        coordinator = app.state.turn_coordinator
        original = coordinator._persist_completed  # noqa: SLF001

        async def failing_persist(
            _turn: Any,
            _final_text: str,
        ) -> list[dict[str, object]]:
            raise RuntimeError("simulated persistence failure")

        monkeypatch.setattr(
            coordinator,
            "_persist_completed",
            failing_persist,
        )
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "hello")
            frames = recv_status(ws, "failed")
            assert "assistant_message" not in [frame["type"] for frame in frames]
            finished = next(
                frame for frame in frames if frame["type"] == "turn_finished"
            )
            assert finished["finish_reason"] == "error"
            assert finished["error"]["code"] == "internal_error"
            assert finished["error"]["message"] == (
                "The turn result could not be saved."
            )
            failed_snapshot = next(
                frame["session"]
                for frame in frames
                if frame["type"] == "session" and frame["session"]["status"] == "failed"
            )
            assert failed_snapshot["last_error"] == (
                "The turn result could not be saved."
            )
            assert frames[-1]["status"] == "failed"
            stored = get_session(client, session["id"])
            assert stored["status"] == "failed"
            assert stored["last_error"] == "The turn result could not be saved."
            assert [m["role"] for m in get_messages(client, session["id"])] == [
                "user",
            ]

            monkeypatch.setattr(
                coordinator,
                "_persist_completed",
                original,
            )
            start_pending_execution(client, session["id"], "hello")
            recovered = recv_status(ws, "idle")
            assert (
                _session_frame(recovered, "generating")["session"]["last_error"] is None
            )
            assert any(frame["type"] == "assistant_message" for frame in recovered)
            assert get_session(client, session["id"])["status"] == "idle"


def test_queued_start_db_failure_fails_session_instead_of_sticking(
    monkeypatch: MonkeyPatch,
) -> None:
    """A queued-start DB error attempts safe failure persistence and unblocks."""
    prepare_test_database()
    app, fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with (
        authenticated_test_client(app, token=admin_token) as client,
        contextlib.ExitStack() as stack,
    ):
        sessions = [create_ws_session(client) for _ in range(4)]
        sockets = [
            stack.enter_context(
                client.websocket_connect(f"/api/sessions/{session['id']}/ws"),
            )
            for session in sessions
        ]
        for ws in sockets:
            ws.receive_json()
        for index in range(3):
            start_pending_execution(client, sessions[index]["id"], f"gate-f{index + 1}")
            recv_status(sockets[index], "generating")
            assert fake.wait_started(f"gate-f{index + 1}")

        target_session_id = sessions[3]["id"]
        start_pending_execution(client, target_session_id, "gate-target")
        recv_until(
            sockets[3],
            lambda frame: (
                frame.get("type") == "status" and frame.get("status") == "queued"
            ),
        )
        coordinator = app.state.turn_coordinator
        original_update = coordinator._update_session_status  # noqa: SLF001
        remaining_failures = {"count": 1}

        async def flaky_update(
            session_id: str,
            status: SessionStatus,
            last_error: str | None,
        ) -> dict[str, object] | None:
            if session_id == target_session_id and remaining_failures["count"] > 0:
                remaining_failures["count"] -= 1
                raise RuntimeError("simulated queued-start DB failure")
            return await original_update(session_id, status, last_error)

        monkeypatch.setattr(
            coordinator,
            "_update_session_status",
            flaky_update,
        )
        fake.release("gate-f1")
        failed_frames = recv_status(sockets[3], "failed")
        assert [frame["type"] for frame in failed_frames] == [
            "progress",
            "progress",
            "turn_finished",
            "session",
            "status",
        ]
        assert failed_frames[0]["progress"]["status"] == "running"
        assert failed_frames[1]["progress"]["status"] == "error"
        assert failed_frames[1]["seq"] == 2
        finished = failed_frames[2]
        assert finished["finish_reason"] == "error"
        assert finished["error"]["message"] == ("The queued turn could not be started.")
        assert failed_frames[3]["session"]["status"] == "failed"
        assert failed_frames[3]["session"]["last_error"] == (
            "The queued turn could not be started."
        )
        stored = get_session(client, target_session_id)
        assert stored["status"] == "failed"
        assert stored["last_error"] == "The queued turn could not be started."

        monkeypatch.setattr(
            coordinator,
            "_update_session_status",
            original_update,
        )
        for index in range(3):
            fake.release(f"gate-f{index + 1}")
        for index in range(3):
            recv_status(sockets[index], "idle")

        start_pending_execution(client, target_session_id, "hello")
        recovered = recv_status(sockets[3], "idle")
        assert _session_frame(recovered, "generating")["session"]["last_error"] is None
        assert any(frame["type"] == "assistant_message" for frame in recovered)
        assert get_session(client, target_session_id)["status"] == "idle"


def test_queued_cancel_db_failure_falls_back_to_failed_status(
    monkeypatch: MonkeyPatch,
) -> None:
    """A queued-cancel DB error attempts safe failed persistence and broadcasts."""
    prepare_test_database()
    app, fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with (
        authenticated_test_client(app, token=admin_token) as client,
        contextlib.ExitStack() as stack,
    ):
        sessions = [create_ws_session(client) for _ in range(4)]
        sockets = [
            stack.enter_context(
                client.websocket_connect(f"/api/sessions/{session['id']}/ws"),
            )
            for session in sessions
        ]
        for ws in sockets:
            ws.receive_json()
        for index in range(3):
            start_pending_execution(client, sessions[index]["id"], f"gate-f{index + 1}")
            recv_status(sockets[index], "generating")
            assert fake.wait_started(f"gate-f{index + 1}")

        target_session_id = sessions[3]["id"]
        start_pending_execution(client, target_session_id, "gate-cancel-target")
        recv_until(
            sockets[3],
            lambda frame: (
                frame.get("type") == "status" and frame.get("status") == "queued"
            ),
        )
        before_updated_at = _parse_ts(
            get_session(client, target_session_id)["updated_at"],
        )
        coordinator = app.state.turn_coordinator
        original_update = coordinator._update_session_status  # noqa: SLF001
        remaining_failures = {"count": 1}

        async def flaky_update(
            session_id: str,
            status: SessionStatus,
            last_error: str | None,
        ) -> dict[str, object] | None:
            if (
                session_id == target_session_id
                and status == SessionStatus.IDLE
                and remaining_failures["count"] > 0
            ):
                remaining_failures["count"] -= 1
                raise RuntimeError("simulated queued-cancel DB failure")
            return await original_update(session_id, status, last_error)

        monkeypatch.setattr(
            coordinator,
            "_update_session_status",
            flaky_update,
        )
        sockets[3].send_json({"type": "cancel"})
        frames = recv_status(sockets[3], "failed")
        assert [frame["type"] for frame in frames] == [
            "progress",
            "progress",
            "turn_finished",
            "session",
            "status",
        ]
        assert frames[0]["progress"]["status"] == "running"
        assert frames[1]["progress"]["status"] == "cancelled"
        assert frames[1]["seq"] == 2
        assert frames[2]["finish_reason"] == "cancelled"
        assert frames[3]["session"]["status"] == "failed"
        assert frames[3]["session"]["last_error"] == (
            "The cancelled turn status could not be saved."
        )
        assert frames[4]["status"] == "failed"
        stored = get_session(client, target_session_id)
        assert stored["status"] == "failed"
        assert stored["last_error"] == ("The cancelled turn status could not be saved.")
        row = get_session_row(target_session_id)
        assert row["status"] == "failed"
        assert row["updated_at"] > before_updated_at

        monkeypatch.setattr(
            coordinator,
            "_update_session_status",
            original_update,
        )
        for index in range(3):
            fake.release(f"gate-f{index + 1}")
        for index in range(3):
            recv_status(sockets[index], "idle")
