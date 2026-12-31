"""WebSocket and coordinator tests for progress derivation and finalization."""

import contextlib
import uuid
from typing import Any

from pytest import MonkeyPatch, raises

from atoms_backend.db.models.session_model import SessionStatus
from atoms_backend.services.activity_sanitize import TRUNCATION_MARKER
from atoms_backend.settings import settings
from tests.auth_helpers import (
    authenticated_test_client,
    current_admin_account,
    mint_session_for_user,
)
from tests.fakes import ACTIVITY_BACKEND_SECRETS
from tests.ws_helpers import (
    create_ws_session,
    get_messages,
    get_session,
    make_ws_app,
    prepare_test_database,
    recv_status,
    recv_until,
    seed_pending_plan,
    start_pending_execution,
)

TERMINAL_PROGRESS_STATUSES = {"done", "cancelled", "error"}


def _user_turn_id(frames: list[dict[str, Any]]) -> str:
    """Return the execution turn id from the approval user_message frame."""
    frame = next(frame for frame in frames if frame.get("type") == "user_message")
    value = frame["turn_id"]
    assert isinstance(value, str)
    return value


def _progress_frames(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return only progress frames from an ordered frame list."""
    return [frame for frame in frames if frame.get("type") == "progress"]


def _frame_index(frames: list[dict[str, Any]], frame: dict[str, Any]) -> int:
    """Return the first index of an exact frame object in the frame list."""
    for index, candidate in enumerate(frames):
        if candidate is frame:
            return index
    raise AssertionError("frame not found in list")


def _assert_progress_frame_shape(
    frame: dict[str, Any],
    *,
    session_id: str,
    turn_id: str,
) -> None:
    """Assert the frozen public progress frame shape and value bounds."""
    assert set(frame) == {"type", "session_id", "turn_id", "seq", "progress"}
    assert frame["type"] == "progress"
    assert frame["session_id"] == session_id
    assert frame["turn_id"] == turn_id
    assert isinstance(frame["seq"], int) and frame["seq"] >= 1
    progress = frame["progress"]
    assert isinstance(progress, dict)
    assert set(progress) == {
        "stage",
        "title",
        "detail",
        "plan",
        "status",
        "source",
        "updated_at",
    }
    assert progress["stage"] in {
        "analyzing",
        "planning",
        "building",
        "checking",
        "wrapping_up",
    }
    assert isinstance(progress["title"], str)
    assert 1 <= len(progress["title"]) <= 80
    assert progress["detail"] is None or (
        isinstance(progress["detail"], str) and 1 <= len(progress["detail"]) <= 240
    )
    assert progress["status"] in {"running", "done", "error", "cancelled"}
    assert progress["source"] in {"model", "derived"}
    assert isinstance(progress["plan"], list)
    assert len(progress["plan"]) <= 6
    assert isinstance(progress["updated_at"], str)
    assert progress["updated_at"].endswith("Z")
    in_progress = 0
    for item in progress["plan"]:
        assert isinstance(item, dict)
        assert 1 <= len(item["label"]) <= 60
        assert item["status"] in {"pending", "in_progress", "done"}
        if item["status"] == "in_progress":
            in_progress += 1
    assert in_progress <= 1


def _is_canonical_uuid_text(value: str) -> bool:
    """Return whether a frame string is a canonical random UUID value."""
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError, TypeError):
        return False
    return str(parsed) == value


def _assert_marker_in_no_frame_text(value: Any, marker: str) -> None:
    """Assert marker is absent from all frame text except random UUID values.

    Session/turn UUIDs are random hex and can legitimately contain a marker
    such as ``bad``; skipping exact canonical UUID strings keeps the assertion
    deterministic without weakening checks on progress/assistant/user payloads.
    """
    if isinstance(value, dict):
        for key, child in value.items():
            _assert_marker_in_no_frame_text(key, marker)
            _assert_marker_in_no_frame_text(child, marker)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _assert_marker_in_no_frame_text(child, marker)
    elif isinstance(value, str):
        if _is_canonical_uuid_text(value):
            return
        assert marker not in value, value


def _assert_ordering(frames: list[dict[str, Any]]) -> None:
    """Assert final progress precedes turn_finished and no progress follows."""
    progress_positions = [
        index for index, frame in enumerate(frames) if frame.get("type") == "progress"
    ]
    finished_position = next(
        index
        for index, frame in enumerate(frames)
        if frame.get("type") == "turn_finished"
    )
    assert progress_positions
    assert max(progress_positions) < finished_position
    assert all(position < finished_position for position in progress_positions)


def test_completed_turn_derived_stages_no_spam_and_final_ordering() -> None:
    """Completed derived progress is monotonic, friendly, and finalized first."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "progress-mixed")
            frames = recv_status(ws, "idle")
            turn_id = _user_turn_id(frames)
            progress = _progress_frames(frames)
            assert [frame["seq"] for frame in progress] == [1, 2, 3, 4, 5, 6]
            assert [frame["progress"]["stage"] for frame in progress] == [
                "analyzing",
                "planning",
                "building",
                "checking",
                "wrapping_up",
                "wrapping_up",
            ]
            assert [frame["progress"]["status"] for frame in progress] == [
                "running"
            ] * 5 + ["done"]
            assert all(frame["progress"]["source"] == "derived" for frame in progress)
            assert all(frame["progress"]["plan"] == [] for frame in progress)
            for frame in progress:
                _assert_progress_frame_shape(
                    frame,
                    session_id=session["id"],
                    turn_id=turn_id,
                )
            serialized = str(progress)
            for forbidden in (
                "requirements.md",
                "pnpm",
                "bash",
                "toolu_",
                "app/src",
                "write",
                "read",
            ):
                assert forbidden not in serialized
            _assert_ordering(frames)
            assert [frame["type"] for frame in frames].count("turn_finished") == 1
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "assistant",
            ]
            assert "progress" not in messages[1]["content"]


def test_derived_repeat_calls_do_not_spam() -> None:
    """Repeated same-stage tool calls emit no duplicate derived frames."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "progress-repeat")
            frames = recv_status(ws, "idle")
            progress = _progress_frames(frames)
            assert [frame["progress"]["stage"] for frame in progress] == [
                "analyzing",
                "planning",
                "building",
                "checking",
                "wrapping_up",
                "wrapping_up",
            ]
            assert [frame["seq"] for frame in progress] == [1, 2, 3, 4, 5, 6]
            tool_calls = [frame for frame in frames if frame.get("type") == "tool_call"]
            assert len(tool_calls) == 6


def test_derived_text_before_tool_call_does_not_promote_wrapping_up() -> None:
    """Intermediate assistant text before a write does not lock wrapping_up."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "progress-text-write")
            frames = recv_status(ws, "idle")
            progress = _progress_frames(frames)
            assert [frame["progress"]["stage"] for frame in progress] == [
                "analyzing",
                "building",
                "wrapping_up",
                "wrapping_up",
            ]
            assert [frame["progress"]["status"] for frame in progress] == [
                "running",
                "running",
                "running",
                "done",
            ]
            assert [frame["seq"] for frame in progress] == [1, 2, 3, 4]
            _assert_ordering(frames)


def test_derived_text_with_tool_call_after_building_reaches_checking() -> None:
    """Text before a bash check stays in building until the check, then wraps up."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "progress-text-check")
            frames = recv_status(ws, "idle")
            progress = _progress_frames(frames)
            assert [frame["progress"]["stage"] for frame in progress] == [
                "analyzing",
                "building",
                "checking",
                "wrapping_up",
                "wrapping_up",
            ]
            assert [frame["progress"]["status"] for frame in progress] == [
                "running",
                "running",
                "running",
                "running",
                "done",
            ]
            assert [frame["seq"] for frame in progress] == [1, 2, 3, 4, 5]
            checking_indexes = [
                index
                for index, frame in enumerate(progress)
                if frame["progress"]["stage"] == "checking"
            ]
            wrapping_indexes = [
                index
                for index, frame in enumerate(progress)
                if frame["progress"]["stage"] == "wrapping_up"
            ]
            assert min(wrapping_indexes) > max(checking_indexes)
            _assert_ordering(frames)


def test_surrogate_marker_assertion_ignores_uuid_hex_only() -> None:
    """A random UUID containing 'bad' is ignored; payload text still fails."""
    bad_uuid_frame = {
        "type": "progress",
        "session_id": "00000000-0000-4000-8000-000000000bad",
        "turn_id": "11111111-1111-4111-8111-111111111bad",
        "progress": {"title": "Building", "detail": None},
    }
    _assert_marker_in_no_frame_text([bad_uuid_frame], "bad")
    leaked = {
        "type": "progress",
        "session_id": "00000000-0000-4000-8000-000000000bad",
        "progress": {"title": "badtitle"},
    }
    with raises(AssertionError):
        _assert_marker_in_no_frame_text([leaked], "bad")
    for leaked_value in (
        {"badkey": "ok"},
        {"outer": {"badkey": "ok"}},
        ("ok", "baditem"),
        {"tuple": ("ok", "baditem")},
    ):
        with raises(AssertionError):
            _assert_marker_in_no_frame_text([leaked_value], "bad")
    _assert_marker_in_no_frame_text(
        [("00000000-0000-4000-8000-000000000bad",)],
        "bad",
    )


def test_surrogate_model_progress_and_text_never_fail_turn() -> None:
    """Lone-surrogate progress is ignored; surrogate text is neutralized safely."""
    prepare_test_database()
    app, _fake = make_ws_app()
    high = chr(0xD800)
    low = chr(0xDC00)
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "progress-surrogate")
            frames = recv_status(ws, "idle")
            progress = _progress_frames(frames)
            assert all(frame["progress"]["source"] == "derived" for frame in progress)
            assert progress[-1]["progress"]["status"] == "done"
            serialized = str(frames)
            assert high not in serialized
            assert low not in serialized
            _assert_marker_in_no_frame_text(frames, "bad")
            for progress_frame in progress:
                assert "bad" not in str(progress_frame["progress"])
            _assert_ordering(frames)

            start_pending_execution(client, session["id"], "surrogate-text")
            frames = recv_status(ws, "idle")
            delta = next(
                frame for frame in frames if frame.get("type") == "assistant_delta"
            )
            assert high not in str(delta)
            assert chr(0xFFFD) in str(delta)
            assistant = next(
                frame for frame in frames if frame.get("type") == "assistant_message"
            )
            content = assistant["message"]["content"]
            assert low not in content
            assert chr(0xFFFD) in content
            messages = get_messages(client, session["id"])
            assert low not in str(messages)
            assert get_session(client, session["id"])["status"] == "idle"


def test_surrogate_activity_frames_never_fail_turn() -> None:
    """Surrogate tool activity is neutralized in frames and turn still completes."""
    prepare_test_database()
    app, _fake = make_ws_app()
    high = chr(0xD800)
    low = chr(0xDC00)
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "surrogate-activity")
            frames = recv_status(ws, "idle")
            assert any(frame.get("type") == "tool_call" for frame in frames)
            assert any(frame.get("type") == "tool_result" for frame in frames)
            assert high not in str(frames)
            assert low not in str(frames)
            assert chr(0xFFFD) in str(frames)
            assert any(
                frame.get("type") == "turn_finished"
                and frame.get("finish_reason") == "completed"
                for frame in frames
            )
            assert get_session(client, session["id"])["status"] == "idle"
            _assert_ordering(frames)


def test_malformed_coordinator_activity_events_ignored_safely() -> None:
    """Malformed tool call/result shapes never fail the turn via sanitizer guard."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "malformed-control-events")
            frames = recv_status(ws, "idle")
            assert all(
                frame.get("type") not in {"tool_call", "tool_result"}
                for frame in frames
            )
            assert "report_progress" not in str(frames)
            assert any(
                frame.get("type") == "turn_finished"
                and frame.get("finish_reason") == "completed"
                for frame in frames
            )
            assert not any(
                frame.get("type") == "turn_finished"
                and frame.get("finish_reason") == "error"
                for frame in frames
            )
            assistant = next(
                frame for frame in frames if frame.get("type") == "assistant_message"
            )
            assert assistant["message"]["content"] == "Malformed final"
            _assert_ordering(frames)


def test_model_progress_is_authoritative_and_invalid_events_ignored() -> None:
    """Accepted model progress wins; invalid model events are ignored safely."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "progress-model")
            frames = recv_status(ws, "idle")
            turn_id = _user_turn_id(frames)
            progress = _progress_frames(frames)
            assert [frame["seq"] for frame in progress] == [1, 2, 3, 4, 5]
            assert [frame["progress"]["source"] for frame in progress] == [
                "derived",
                "derived",
                "model",
                "model",
                "model",
            ]
            assert [frame["progress"]["stage"] for frame in progress] == [
                "analyzing",
                "planning",
                "planning",
                "building",
                "building",
            ]
            assert progress[2]["progress"] == {
                "stage": "planning",
                "title": "Planning the page",
                "detail": "Drafting the layout",
                "plan": [
                    {
                        "id": "analyze",
                        "label": "Understand request",
                        "status": "done",
                    },
                    {
                        "id": "build",
                        "label": "Generate pages",
                        "status": "in_progress",
                    },
                ],
                "status": "running",
                "source": "model",
                "updated_at": progress[2]["progress"]["updated_at"],
            }
            assert progress[3]["progress"]["title"] == "Building the pages"
            assert progress[3]["progress"]["detail"] is None
            assert progress[3]["progress"]["plan"] == []
            final = progress[-1]["progress"]
            assert final["status"] == "done"
            assert final["stage"] == "building"
            assert final["title"] == "Building the pages"
            assert final["detail"] is None
            assert final["source"] == "model"
            for frame in progress:
                _assert_progress_frame_shape(
                    frame,
                    session_id=session["id"],
                    turn_id=turn_id,
                )
            _assert_ordering(frames)
            tool_calls = [frame for frame in frames if frame.get("type") == "tool_call"]
            assert all(frame["name"] not in {"report_progress"} for frame in tool_calls)
            assert "not_a_stage" not in str(frames)
            assert "Two active steps" not in str(frames)


def test_invalid_model_progress_only_turn_still_completes_derived() -> None:
    """Only invalid internal model progress leaves derived fallback active."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "progress-invalid")
            frames = recv_status(ws, "idle")
            progress = _progress_frames(frames)
            assert all(frame["progress"]["source"] == "derived" for frame in progress)
            assert progress[-1]["progress"]["status"] == "done"
            assert any(
                frame.get("type") == "turn_finished"
                and frame.get("finish_reason") == "completed"
                for frame in frames
            )
            assert any(frame.get("type") == "assistant_message" for frame in frames)
            assert "Bad" not in str(progress)


def test_model_progress_sanitizes_secrets_and_known_paths(
    monkeypatch: MonkeyPatch,
) -> None:
    """Progress frames redact known secrets and replace server paths."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        plan_id = seed_pending_plan(session["id"], "progress-model-sensitive")
        with (
            monkeypatch.context() as patch,
            client.websocket_connect(
                f"/api/sessions/{session['id']}/ws",
            ) as ws,
        ):
            for name, value in zip(
                (
                    "deepseek_api_key",
                    "worker_token",
                    "internal_token",
                    "db_pass",
                    "redis_pass",
                ),
                ACTIVITY_BACKEND_SECRETS,
                strict=True,
            ):
                patch.setattr(settings, name, value)
            ws.receive_json()
            approve = client.post(
                f"/api/sessions/{session['id']}/plans/{plan_id}/approve",
            )
            assert approve.status_code == 202
            frames = recv_status(ws, "idle")
            progress = _progress_frames(frames)
            model_frames = [
                frame for frame in progress if frame["progress"]["source"] == "model"
            ]
            assert len(model_frames) == 2
            running = model_frames[0]["progress"]
            assert "<server>" in running["title"]
            assert "/opt/atoms-demo" not in str(progress)
            assert "workspaces/" + session["id"] in str(running["detail"])
            serialized = str(progress)
            for secret in ACTIVITY_BACKEND_SECRETS:
                assert secret not in serialized
            assert str(settings.data_dir) not in serialized
            assert "[redacted]" in serialized
            for frame in progress:
                _assert_progress_frame_shape(
                    frame,
                    session_id=session["id"],
                    turn_id=_user_turn_id(frames),
                )
            final = model_frames[-1]["progress"]
            assert final["status"] == "done"
            assert final["source"] == "model"
            _assert_ordering(frames)


def test_model_progress_redaction_expansion_truncates_with_marker(
    monkeypatch: MonkeyPatch,
) -> None:
    """Post-redaction expansion is truncated with marker inside the bound."""
    monkeypatch.setattr(settings, "deepseek_api_key", "S3CR3T")
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "progress-model-expansion")
            frames = recv_status(ws, "idle")
            progress = _progress_frames(frames)
            model_frames = [
                frame for frame in progress if frame["progress"]["source"] == "model"
            ]
            assert model_frames
            running = model_frames[0]["progress"]
            assert running["title"].endswith(TRUNCATION_MARKER)
            assert len(running["title"]) == 80
            assert running["detail"] is not None
            assert running["detail"].endswith(TRUNCATION_MARKER)
            assert len(running["detail"]) == 240
            assert running["plan"][0]["label"].endswith(TRUNCATION_MARKER)
            assert len(running["plan"][0]["label"]) == 60
            assert "S3CR3T" not in str(progress)
            final = model_frames[-1]["progress"]
            assert final["status"] == "done"
            assert final["source"] == "model"
            assert final["title"] == running["title"]
            assert final["detail"] == running["detail"]
            _assert_ordering(frames)


def test_control_tool_frames_suppressed_from_public_activity_and_messages() -> None:
    """report_progress calls/results never become public frames or messages."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "progress-control-tool")
            frames = recv_status(ws, "idle")
            assert all(
                frame.get("type") not in {"tool_call", "tool_result"}
                for frame in frames
            )
            assert "report_progress" not in str(frames)
            progress = _progress_frames(frames)
            assert [frame["progress"]["source"] for frame in progress] == [
                "derived",
                "model",
                "model",
            ]
            assert progress[1]["progress"]["title"] == "Planning the page"
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "assistant",
            ]
            assert "report_progress" not in str(messages)
            _assert_ordering(frames)


def test_running_cancel_final_progress_before_turn_finished() -> None:
    """Cancelled running turns broadcast final progress before turn_finished."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "gate-run")
            initial = recv_status(ws, "generating")
            turn_id = _user_turn_id(initial)
            _ = recv_until(
                ws,
                lambda frame: frame.get("type") == "progress" and frame.get("seq") == 1,
            )
            assert fake.wait_started("gate-run")
            ws.send_json({"type": "cancel"})
            frames = recv_status(ws, "idle")
            progress = _progress_frames(frames)
            assert [frame["progress"]["status"] for frame in progress] == [
                "cancelled",
            ]
            assert progress[0]["seq"] == 2
            assert progress[0]["progress"]["source"] == "derived"
            assert progress[0]["progress"]["stage"] == "analyzing"
            _assert_progress_frame_shape(
                progress[0],
                session_id=session["id"],
                turn_id=turn_id,
            )
            _assert_ordering(frames)
            finished = next(
                frame for frame in frames if frame.get("type") == "turn_finished"
            )
            assert finished["finish_reason"] == "cancelled"


def test_queued_cancel_initial_queued_progress_and_final_order() -> None:
    """Queued cancel keeps queued initial progress then final cancelled."""
    prepare_test_database()
    app, fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with (
        authenticated_test_client(app, token=admin_token) as client,
        contextlib.ExitStack() as stack,
    ):
        sessions = [create_ws_session(client) for _ in range(4)]
        opened = [
            stack.enter_context(
                client.websocket_connect(f"/api/sessions/{row['id']}/ws"),
            )
            for row in sessions
        ]
        for ws in opened:
            ws.receive_json()
        for index in range(3):
            prompt = f"gate-q{index + 1}"
            start_pending_execution(client, sessions[index]["id"], prompt)
            recv_until(
                opened[index],
                lambda frame: frame.get("type") == "progress" and frame.get("seq") == 1,
            )
            assert fake.wait_started(prompt)
        start_pending_execution(client, sessions[3]["id"], "gate-q4")
        queued_frames = recv_until(
            opened[3],
            lambda frame: frame.get("type") == "progress" and frame.get("seq") == 1,
        )
        assert [frame["type"] for frame in queued_frames] == [
            "plan",
            "user_message",
            "session",
            "status",
            "progress",
        ]
        initial_progress = queued_frames[-1]
        queued_turn_id = _user_turn_id(queued_frames)
        assert initial_progress["progress"]["status"] == "running"
        assert initial_progress["progress"]["source"] == "derived"
        assert initial_progress["progress"]["stage"] == "analyzing"
        assert "Waiting" in initial_progress["progress"]["title"]
        _assert_progress_frame_shape(
            initial_progress,
            session_id=sessions[3]["id"],
            turn_id=queued_turn_id,
        )
        opened[3].send_json({"type": "cancel"})
        cancelled_frames = recv_status(opened[3], "idle")
        assert [frame["type"] for frame in cancelled_frames] == [
            "progress",
            "turn_finished",
            "session",
            "status",
        ]
        final_progress = cancelled_frames[0]
        assert final_progress["seq"] == 2
        assert final_progress["progress"]["status"] == "cancelled"
        assert final_progress["progress"]["source"] == "derived"
        assert (
            final_progress["progress"]["title"]
            == (initial_progress["progress"]["title"])
        )
        assert cancelled_frames[1] == {
            "type": "turn_finished",
            "turn_id": queued_turn_id,
            "turn_kind": "execution",
            "finish_reason": "cancelled",
        }
        assert cancelled_frames[2]["session"]["status"] == "idle"
        assert cancelled_frames[3]["status"] == "idle"
        for index in range(3):
            fake.release(f"gate-q{index + 1}")
            done = recv_status(opened[index], "idle")
            assert any(
                frame.get("type") == "progress"
                and frame["progress"]["status"] == "done"
                for frame in done
            )


def test_queued_start_failure_final_progress_after_initial_queued(
    monkeypatch: MonkeyPatch,
) -> None:
    """Queued-start DB failure emits final error progress before turn_finished."""
    prepare_test_database()
    app, fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with (
        authenticated_test_client(app, token=admin_token) as client,
        contextlib.ExitStack() as stack,
    ):
        sessions = [create_ws_session(client) for _ in range(4)]
        opened = [
            stack.enter_context(
                client.websocket_connect(f"/api/sessions/{row['id']}/ws"),
            )
            for row in sessions
        ]
        for ws in opened:
            ws.receive_json()
        for index in range(3):
            prompt = f"gate-f{index + 1}"
            start_pending_execution(client, sessions[index]["id"], prompt)
            recv_until(
                opened[index],
                lambda frame: frame.get("type") == "progress" and frame.get("seq") == 1,
            )
            assert fake.wait_started(prompt)
        target_session_id = sessions[3]["id"]
        start_pending_execution(client, sessions[3]["id"], "gate-target")
        queued_frames = recv_until(
            opened[3],
            lambda frame: frame.get("type") == "progress" and frame.get("seq") == 1,
        )
        assert [frame["type"] for frame in queued_frames] == [
            "plan",
            "user_message",
            "session",
            "status",
            "progress",
        ]
        assert queued_frames[2]["session"]["status"] == "queued"
        assert queued_frames[3]["status"] == "queued"
        assert queued_frames[4]["progress"]["status"] == "running"
        assert queued_frames[4]["progress"]["source"] == "derived"
        assert "Waiting" in queued_frames[4]["progress"]["title"]
        coordinator = app.state.turn_coordinator
        original_update = coordinator._update_session_status  # noqa: SLF001
        failures = {"remaining": 1}

        async def flaky_update(
            session_id: str,
            status: SessionStatus,
            last_error: str | None,
        ) -> dict[str, object] | None:
            if (
                session_id == target_session_id
                and status == SessionStatus.GENERATING
                and failures["remaining"] > 0
            ):
                failures["remaining"] -= 1
                raise RuntimeError("simulated queued-start failure")
            return await original_update(session_id, status, last_error)

        monkeypatch.setattr(coordinator, "_update_session_status", flaky_update)
        fake.release("gate-f1")
        failed_frames = recv_status(opened[3], "failed")
        progress = _progress_frames(failed_frames)
        assert [frame["seq"] for frame in progress] == [2]
        assert progress[0]["progress"]["status"] == "error"
        assert progress[0]["progress"]["source"] == "derived"
        assert progress[0]["progress"]["title"] == "Waiting to start"
        _assert_ordering(failed_frames)
        assert [frame["type"] for frame in failed_frames] == [
            "progress",
            "turn_finished",
            "session",
            "status",
        ]
        all_queue_frames = [*queued_frames, *failed_frames]
        assert not any(
            frame.get("type") == "progress"
            and frame["progress"]["status"] == "running"
            and frame["seq"] != 1
            for frame in all_queue_frames
        )
        assert not any(
            frame.get("type") == "status" and frame.get("status") == "generating"
            for frame in all_queue_frames
        )
        assert not any(
            frame.get("type") == "session"
            and frame["session"]["status"] == "generating"
            for frame in all_queue_frames
        )
        finished = failed_frames[1]
        assert finished["finish_reason"] == "error"
        assert finished["error"]["message"] == ("The queued turn could not be started.")
        assert failed_frames[2]["session"]["status"] == "failed"
        assert failed_frames[3]["status"] == "failed"
        for session in sessions[:3]:
            ws = opened[sessions.index(session)]
            fake.release(f"gate-f{sessions.index(session) + 1}")
            recv_status(ws, "idle")


def test_queued_start_failure_after_working_progress(
    monkeypatch: MonkeyPatch,
) -> None:
    """Workspace failure after queued start keeps working progress sequence."""
    prepare_test_database()
    app, fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with (
        authenticated_test_client(app, token=admin_token) as client,
        contextlib.ExitStack() as stack,
    ):
        sessions = [create_ws_session(client) for _ in range(4)]
        opened = [
            stack.enter_context(
                client.websocket_connect(f"/api/sessions/{row['id']}/ws"),
            )
            for row in sessions
        ]
        for ws in opened:
            ws.receive_json()
        for index in range(3):
            prompt = f"gate-w{index + 1}"
            start_pending_execution(client, sessions[index]["id"], prompt)
            recv_until(
                opened[index],
                lambda frame: frame.get("type") == "progress" and frame.get("seq") == 1,
            )
            assert fake.wait_started(prompt)
        target_session_id = sessions[3]["id"]
        start_pending_execution(client, sessions[3]["id"], "gate-w4")
        recv_until(
            opened[3],
            lambda frame: frame.get("type") == "progress" and frame.get("seq") == 1,
        )
        coordinator = app.state.turn_coordinator
        original_workspace_ready = coordinator._workspace_ready  # noqa: SLF001

        async def failing_workspace_ready(turn: Any) -> None:
            if turn.session_id == target_session_id:
                raise RuntimeError("simulated workspace failure")
            await original_workspace_ready(turn)

        monkeypatch.setattr(
            coordinator,
            "_workspace_ready",
            failing_workspace_ready,
        )
        try:
            fake.release("gate-w1")
            frames = recv_status(opened[3], "failed")
            progress = _progress_frames(frames)
            assert [frame["seq"] for frame in progress] == [2, 3]
            assert progress[0]["progress"]["status"] == "running"
            assert progress[0]["progress"]["source"] == "derived"
            assert progress[0]["progress"]["stage"] == "analyzing"
            assert "Waiting" not in progress[0]["progress"]["title"]
            assert progress[1]["progress"]["status"] == "error"
            assert (
                progress[1]["progress"]["title"] == (progress[0]["progress"]["title"])
            )
            session_generating_index = next(
                index
                for index, frame in enumerate(frames)
                if frame.get("type") == "session"
                and frame["session"]["status"] == "generating"
            )
            status_generating_index = next(
                index
                for index, frame in enumerate(frames)
                if frame.get("type") == "status" and frame.get("status") == "generating"
            )
            working_index = next(
                index
                for index, frame in enumerate(frames)
                if frame.get("type") == "progress" and frame["seq"] == 2
            )
            assert session_generating_index < status_generating_index < working_index
            _assert_ordering(frames)
            assert any(
                frame.get("type") == "turn_finished"
                and frame.get("finish_reason") == "error"
                for frame in frames
            )
            assert get_session(client, target_session_id)["status"] == "failed"
        finally:
            for index in range(3):
                fake.release(f"gate-w{index + 1}")
                recv_status(opened[index], "idle")


def test_error_turn_final_progress_before_turn_finished() -> None:
    """Error outcomes broadcast final error progress before turn_finished."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "error:model_error:Boom")
            frames = recv_status(ws, "failed")
            progress = _progress_frames(frames)
            assert progress[-1]["progress"]["status"] == "error"
            assert progress[-1]["progress"]["source"] == "derived"
            _assert_ordering(frames)
            assert "assistant_message" not in [frame.get("type") for frame in frames]
            assert frames[-1]["status"] == "failed"


def test_persistence_failure_final_progress_before_turn_finished(
    monkeypatch: MonkeyPatch,
) -> None:
    """Persistence failure still emits final error progress before turn_finished."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        coordinator = app.state.turn_coordinator

        async def failing_persist(
            _turn: Any,
            _final_text: str,
        ) -> list[dict[str, object]]:
            raise RuntimeError("simulated persistence failure")

        monkeypatch.setattr(coordinator, "_persist_completed", failing_persist)
        with client.websocket_connect(
            f"/api/sessions/{session['id']}/ws",
        ) as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "hello")
            frames = recv_status(ws, "failed")
            progress = _progress_frames(frames)
            assert progress[-1]["progress"]["status"] == "error"
            assert progress[-1]["progress"]["source"] == "derived"
            _assert_ordering(frames)
            assert "assistant_message" not in [frame.get("type") for frame in frames]
            finished = next(
                frame for frame in frames if frame.get("type") == "turn_finished"
            )
            assert finished["finish_reason"] == "error"
            assert finished["error"]["code"] == "internal_error"
            assert finished["error"]["message"] == (
                "The turn result could not be saved."
            )
            assert get_session(client, session["id"])["status"] == "failed"
            assert [m["role"] for m in get_messages(client, session["id"])] == [
                "user",
            ]


def test_queued_to_generating_working_progress_and_model_progress() -> None:
    """Queued turns replace queued wording with working progress on start."""
    prepare_test_database()
    app, fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with (
        authenticated_test_client(app, token=admin_token) as client,
        contextlib.ExitStack() as stack,
    ):
        sessions = [create_ws_session(client) for _ in range(4)]
        opened = [
            stack.enter_context(
                client.websocket_connect(f"/api/sessions/{row['id']}/ws"),
            )
            for row in sessions
        ]
        for ws in opened:
            ws.receive_json()
        for index in range(3):
            prompt = f"gate-s{index + 1}"
            start_pending_execution(client, sessions[index]["id"], prompt)
            recv_until(
                opened[index],
                lambda frame: frame.get("type") == "progress" and frame.get("seq") == 1,
            )
            assert fake.wait_started(prompt)
        start_pending_execution(client, sessions[3]["id"], "progress-gate")
        queued_frames = recv_until(
            opened[3],
            lambda frame: frame.get("type") == "progress" and frame.get("seq") == 1,
        )
        assert "Waiting" in queued_frames[-1]["progress"]["title"]
        fake.release("gate-s1")
        start_frames = recv_until(
            opened[3],
            lambda frame: frame.get("type") == "progress" and frame.get("seq") == 2,
        )
        types = [frame["type"] for frame in start_frames]
        assert types[-3:] == ["session", "status", "progress"]
        assert start_frames[-3]["session"]["status"] == "generating"
        assert start_frames[-2]["status"] == "generating"
        working = start_frames[-1]
        assert working["seq"] == 2
        assert working["progress"]["status"] == "running"
        assert working["progress"]["source"] == "derived"
        assert working["progress"]["stage"] == "analyzing"
        assert "Waiting" not in working["progress"]["title"]
        assert working["progress"]["detail"]
        assert fake.wait_started("progress-gate")
        model_frames = recv_until(
            opened[3],
            lambda frame: (
                frame.get("type") == "progress"
                and frame["progress"]["source"] == "model"
            ),
        )
        model_frame = model_frames[-1]
        assert model_frame["seq"] == 3
        assert model_frame["progress"]["status"] == "running"
        assert model_frame["progress"]["stage"] == "planning"
        fake.release("progress-gate")
        done_frames = recv_status(opened[3], "idle")
        progress = _progress_frames(done_frames)
        assert progress[-1]["progress"]["status"] == "done"
        assert progress[-1]["progress"]["source"] == "model"
        assert progress[-1]["progress"]["stage"] == "planning"
        assert progress[-1]["seq"] == 4
        _assert_ordering(done_frames)
        for index in (1, 2):
            fake.release(f"gate-s{index + 1}")
            recv_status(opened[index], "idle")
