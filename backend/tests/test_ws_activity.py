"""WebSocket activity streaming integration tests with real PostgreSQL."""

import json
from typing import Any

from pytest import MonkeyPatch

from atoms_backend.services.activity_sanitize import (
    MAX_ARGUMENTS_CHARS,
    MAX_SUMMARY_CHARS,
    TRUNCATION_MARKER,
)
from atoms_backend.settings import settings
from tests.auth_helpers import authenticated_test_client
from tests.fakes import ACTIVITY_BACKEND_SECRETS
from tests.ws_helpers import (
    create_ws_session,
    get_messages,
    get_session,
    get_session_row,
    make_ws_app,
    prepare_test_database,
    recv_status,
    recv_until,
    seed_pending_plan,
    start_pending_execution,
)


def _user_turn_id(frames: list[dict[str, Any]]) -> str:
    """Return the execution turn id from the approval user_message frame."""
    frame = next(frame for frame in frames if frame.get("type") == "user_message")
    value = frame["turn_id"]
    assert isinstance(value, str)
    return value


def test_ws_activity_frames_order_broadcast_once_and_transient() -> None:
    """Activity frames broadcast once per client in order before turn_finished."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        first = create_ws_session(client)
        other = create_ws_session(client)
        with (
            client.websocket_connect(f"/api/sessions/{first['id']}/ws") as ws_a,
            client.websocket_connect(f"/api/sessions/{first['id']}/ws") as ws_b,
            client.websocket_connect(
                f"/api/sessions/{other['id']}/ws",
            ) as ws_other,
        ):
            ready_a = ws_a.receive_json()
            ready_b = ws_b.receive_json()
            ready_other = ws_other.receive_json()
            assert ready_a["session"]["id"] == first["id"]
            assert ready_b["session"]["id"] == first["id"]
            assert ready_other["session"]["id"] == other["id"]

            start_pending_execution(client, first["id"], "activity")
            frames_a = recv_status(ws_a, "idle")
            frames_b = recv_status(ws_b, "idle")

            assert frames_a == frames_b
            assert [frame["type"] for frame in frames_a] == [
                "plan",
                "user_message",
                "session",
                "status",
                "progress",
                "thinking_delta",
                "thinking_delta",
                "thinking_end",
                "tool_call",
                "progress",
                "tool_result",
                "assistant_delta",
                "progress",
                "assistant_message",
                "progress",
                "turn_finished",
                "session",
                "status",
            ]
            turn_id = _user_turn_id(frames_a)
            assert frames_a[5] == {
                "type": "thinking_delta",
                "turn_id": turn_id,
                "step": 1,
                "text": "plan ",
            }
            assert frames_a[6] == {
                "type": "thinking_delta",
                "turn_id": turn_id,
                "step": 1,
                "text": "more",
            }
            assert frames_a[7] == {
                "type": "thinking_end",
                "turn_id": turn_id,
                "step": 1,
            }
            assert frames_a[8] == {
                "type": "tool_call",
                "turn_id": turn_id,
                "step": 1,
                "call_id": "toolu_1",
                "name": "read",
                "arguments": '{"file_path": "requirements.md"}',
            }
            assert frames_a[9]["progress"]["stage"] == "planning"
            assert frames_a[10] == {
                "type": "tool_result",
                "turn_id": turn_id,
                "step": 1,
                "call_id": "toolu_1",
                "name": "read",
                "is_error": False,
                "summary": "requirements text",
            }
            assert frames_a[11] == {
                "type": "assistant_delta",
                "turn_id": turn_id,
                "text": "Answer ",
            }
            assert frames_a[15] == {
                "type": "turn_finished",
                "turn_id": turn_id,
                "turn_kind": "execution",
                "finish_reason": "completed",
            }

            # Activity appears exactly once per connection and is ordered
            # before final answer/turn_finished.
            activity_types = [
                "thinking_delta",
                "thinking_end",
                "tool_call",
                "tool_result",
            ]
            assert [frame["type"] for frame in frames_a].count("thinking_delta") == 2
            assert [frame["type"] for frame in frames_a].count("thinking_end") == 1
            assert [frame["type"] for frame in frames_a].count("tool_call") == 1
            assert [frame["type"] for frame in frames_a].count("tool_result") == 1
            last_activity = max(
                index
                for index, frame in enumerate(frames_a)
                if frame["type"] in activity_types
            )
            assert last_activity < [f["type"] for f in frames_a].index(
                "assistant_message",
            )
            assert last_activity < [f["type"] for f in frames_a].index(
                "turn_finished",
            )
            finite_reasons = [
                frame for frame in frames_a if frame["type"] == "turn_finished"
            ]
            assert finite_reasons == [
                {
                    "type": "turn_finished",
                    "turn_id": turn_id,
                    "turn_kind": "execution",
                    "finish_reason": "completed",
                },
            ]

            # Messages endpoint/persistence unchanged: no activity rows/text.
            messages = get_messages(client, first["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "assistant",
            ]
            assert messages[-1]["content"] == "Answer text"
            assert get_session(client, first["id"])["status"] == "idle"

            # A turn with no activity and another session stay unchanged.
            start_pending_execution(client, other["id"], "hello")
            other_frames = recv_status(ws_other, "idle")
            assert [frame["type"] for frame in other_frames] == [
                "plan",
                "user_message",
                "session",
                "status",
                "progress",
                "assistant_delta",
                "assistant_delta",
                "progress",
                "assistant_message",
                "progress",
                "turn_finished",
                "session",
                "status",
            ]
            assert all(
                frame.get("session_id") != first["id"]
                and frame.get("session", {}).get("id") != first["id"]
                and frame.get("turn_id") != turn_id
                for frame in other_frames
            )


def test_ws_activity_error_and_cancel_turns() -> None:
    """Error and cancelled turns broadcast activity before their terminal frames."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        errored = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{errored['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, errored["id"], "activity-error")
            frames = recv_status(ws, "failed")
            assert [frame["type"] for frame in frames] == [
                "plan",
                "user_message",
                "session",
                "status",
                "progress",
                "thinking_delta",
                "thinking_end",
                "tool_call",
                "tool_result",
                "progress",
                "turn_finished",
                "session",
                "status",
            ]
            turn_id = _user_turn_id(frames)
            assert frames[5] == {
                "type": "thinking_delta",
                "turn_id": turn_id,
                "step": 1,
                "text": "hmm",
            }
            assert frames[7]["type"] == "tool_call"
            assert frames[7]["call_id"] == "toolu_e"
            assert frames[8] == {
                "type": "tool_result",
                "turn_id": turn_id,
                "step": 1,
                "call_id": "toolu_e",
                "name": "bash",
                "is_error": True,
                "summary": "boom",
            }
            assert frames[9]["progress"]["status"] == "error"
            assert frames[10] == {
                "type": "turn_finished",
                "turn_id": turn_id,
                "turn_kind": "execution",
                "finish_reason": "error",
                "error": {
                    "code": "model_error",
                    "message": "Activity failed.",
                },
            }
            assert [m["role"] for m in get_messages(client, errored["id"])] == [
                "user",
            ]
            assert get_session(client, errored["id"])["status"] == "failed"

        cancelled = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{cancelled['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, cancelled["id"], "gate-activity")
            initial = recv_status(ws, "generating")
            turn_id = _user_turn_id(initial)
            assert fake.wait_started("gate-activity")
            activity = recv_until(
                ws,
                lambda frame: frame.get("type") == "tool_result",
            )
            assert [frame["type"] for frame in activity] == [
                "progress",
                "assistant_delta",
                "thinking_delta",
                "thinking_end",
                "tool_call",
                "progress",
                "tool_result",
            ]

            ws.send_json({"type": "cancel"})
            rest = recv_status(ws, "idle")
            assert [frame["type"] for frame in rest] == [
                "progress",
                "turn_finished",
                "session",
                "status",
            ]
            assert rest[0]["progress"]["status"] == "cancelled"
            finished = next(frame for frame in rest if frame["type"] == "turn_finished")
            assert finished == {
                "type": "turn_finished",
                "turn_id": turn_id,
                "turn_kind": "execution",
                "finish_reason": "cancelled",
            }
            activity_after_terminal = [
                frame
                for index, frame in enumerate(rest)
                if index > rest.index(finished)
                and frame["type"]
                in {"thinking_delta", "thinking_end", "tool_call", "tool_result"}
            ]
            assert activity_after_terminal == []
            assert "assistant_message" not in [frame["type"] for frame in rest]
            assert turn_id in fake.cancel_calls
            assert [m["role"] for m in get_messages(client, cancelled["id"])] == [
                "user",
            ]
            assert get_session(client, cancelled["id"])["status"] == "idle"


def test_ws_activity_multi_step_ordering() -> None:
    """Multi-step/multi-chunk activity keeps exact arrival order."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "activity-multistep")
            frames = recv_status(ws, "idle")
            assert [frame["type"] for frame in frames] == [
                "plan",
                "user_message",
                "session",
                "status",
                "progress",
                "thinking_delta",
                "thinking_delta",
                "thinking_end",
                "tool_call",
                "progress",
                "tool_result",
                "thinking_delta",
                "thinking_end",
                "tool_call",
                "tool_result",
                "assistant_delta",
                "progress",
                "assistant_message",
                "progress",
                "turn_finished",
                "session",
                "status",
            ]
            turn_id = _user_turn_id(frames)
            activity = [
                frame
                for frame in frames
                if frame["type"]
                in {"thinking_delta", "thinking_end", "tool_call", "tool_result"}
            ]
            assert activity == [
                {
                    "type": "thinking_delta",
                    "turn_id": turn_id,
                    "step": 1,
                    "text": "step one ",
                },
                {
                    "type": "thinking_delta",
                    "turn_id": turn_id,
                    "step": 1,
                    "text": "think",
                },
                {"type": "thinking_end", "turn_id": turn_id, "step": 1},
                {
                    "type": "tool_call",
                    "turn_id": turn_id,
                    "step": 1,
                    "call_id": "toolu_a",
                    "name": "read",
                    "arguments": '{"file_path": "a"}',
                },
                {
                    "type": "tool_result",
                    "turn_id": turn_id,
                    "step": 1,
                    "call_id": "toolu_a",
                    "name": "read",
                    "is_error": False,
                    "summary": "a text",
                },
                {
                    "type": "thinking_delta",
                    "turn_id": turn_id,
                    "step": 2,
                    "text": "step two think",
                },
                {"type": "thinking_end", "turn_id": turn_id, "step": 2},
                {
                    "type": "tool_call",
                    "turn_id": turn_id,
                    "step": 2,
                    "call_id": "toolu_b",
                    "name": "bash",
                    "arguments": '{"command": "ls"}',
                },
                {
                    "type": "tool_result",
                    "turn_id": turn_id,
                    "step": 2,
                    "call_id": "toolu_b",
                    "name": "bash",
                    "is_error": True,
                    "summary": "oops",
                },
            ]
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "assistant",
            ]
            assert messages[-1]["content"] == "Final answer"


def test_ws_activity_redaction_json_headers_in_public_frames() -> None:
    """JSON-quoted credential headers and escaped values are redacted end-to-end."""
    prepare_test_database()
    app, _fake = make_ws_app()
    secret_values = (
        "dXNlcjpwYXNz",
        "token-abc-123",
        "pw-abc",
        "def-tail",
        "sk-live-secret123456",
    )
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "activity-redaction-json")
            frames = recv_status(ws, "idle")
            raw_frames = json.dumps(frames)
            for leaked in secret_values:
                assert leaked not in raw_frames
            tool_call = next(frame for frame in frames if frame["type"] == "tool_call")
            arguments = tool_call["arguments"]
            assert len(arguments) == MAX_ARGUMENTS_CHARS
            assert arguments.endswith(TRUNCATION_MARKER)
            assert '"Authorization": "[redacted]"' in arguments
            assert '"Proxy-Authorization": "[redacted]"' in arguments
            assert '"password": "[redacted]"' in arguments
            assert '"api_key": "[redacted]"' in arguments
            assert '"pad"' in arguments
            assert "P" * 100 in arguments
            assert arguments.count("[redacted]") == 4
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "assistant",
            ]


def test_ws_activity_redaction_folded_headers_in_public_frames() -> None:
    """Folded Authorization/Proxy-Authorization headers are redacted end-to-end."""
    prepare_test_database()
    app, _fake = make_ws_app()
    secret_values = (
        "Mufasa",
        "deadbeef",
        "AKIA123",
        "aws-signature-xyz",
        "eyJpart1",
        "eyJpart2",
        "eyJpart3",
    )
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "activity-redaction-folded")
            frames = recv_status(ws, "idle")
            raw_frames = json.dumps(frames)
            for leaked in secret_values:
                assert leaked not in raw_frames
            tool_call = next(frame for frame in frames if frame["type"] == "tool_call")
            arguments = tool_call["arguments"]
            assert len(arguments) == MAX_ARGUMENTS_CHARS
            assert arguments.endswith(TRUNCATION_MARKER)
            assert arguments.startswith(
                "Authorization: [redacted]\n"
                "Proxy-Authorization: [redacted]\n"
                "Authorization: [redacted]\n"
                "pad: ",
            )
            assert arguments.count("[redacted]") == 3
            assert "P" * 100 in arguments
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "assistant",
            ]


def test_ws_activity_redaction_wrapped_summary_in_public_frames() -> None:
    """Wrapped summary credentials are redacted; diagnostics and padding remain."""
    prepare_test_database()
    app, _fake = make_ws_app()
    secret_values = (
        "eyJwrap1",
        "eyJwrap2",
        "klmnopqrst",
        "retvalue",
        "def456",
        "dXNlcjpwYXNz",
        "token-wrapped-123",
        "Mufasa",
        "deadbeef",
    )
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "activity-redaction-summary")
            frames = recv_status(ws, "idle")
            raw_frames = json.dumps(frames)
            for leaked in secret_values:
                assert leaked not in raw_frames
            tool_result = next(
                frame for frame in frames if frame["type"] == "tool_result"
            )
            summary = tool_result["summary"]
            assert len(summary) == MAX_SUMMARY_CHARS
            assert summary.endswith(TRUNCATION_MARKER)
            assert summary.startswith(
                "Bearer [redacted] [redacted] password=[redacted] "
                "token=[redacted] Authorization: [redacted] "
                "Authorization: [redacted] Authorization: [redacted] "
                "diagnostic line kept ",
            )
            assert summary.count("[redacted]") == 7
            assert "S" * 100 in summary
            assert "\n" not in summary
            assert "\t" not in summary
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "assistant",
            ]


def test_ws_activity_redaction_json_nonstring_values_in_public_frames() -> None:
    """Non-string JSON Authorization values stay valid and keep later fields."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(
                client, session["id"], "activity-redaction-nonstring"
            )
            frames = recv_status(ws, "idle")
            tool_call = next(frame for frame in frames if frame["type"] == "tool_call")
            assert json.loads(tool_call["arguments"]) == {
                "Authorization": "[redacted]",
                "Proxy-Authorization": "[redacted]",
                "after": 1,
            }
            assert "bearer" not in tool_call["arguments"]
            assert "scheme" not in tool_call["arguments"]
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "assistant",
            ]


def test_ws_activity_redaction_multiline_quoted_in_public_frames() -> None:
    """Multiline quoted credential/Authorization values redact in public frames."""
    prepare_test_database()
    app, _fake = make_ws_app()
    secret_values = (
        "secret",
        "two words",
        "dXNlcjpwYXNz",
        "dGFpbA==",
        "alpha",
        "beta",
        "gamma",
        "Mufasa",
        "deadbeef",
    )
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(
                client, session["id"], "activity-redaction-multiline"
            )
            frames = recv_status(ws, "idle")
            raw_frames = json.dumps(frames)
            for leaked in secret_values:
                assert leaked not in raw_frames
            tool_call = next(frame for frame in frames if frame["type"] == "tool_call")
            arguments = tool_call["arguments"]
            assert len(arguments) == MAX_ARGUMENTS_CHARS
            assert arguments.endswith(TRUNCATION_MARKER)
            assert arguments.startswith(
                'password="[redacted]"\n"Authorization": "[redacted]"\npad: ',
            )
            assert arguments.count("[redacted]") == 2
            assert "P" * 100 in arguments
            tool_result = next(
                frame for frame in frames if frame["type"] == "tool_result"
            )
            summary = tool_result["summary"]
            assert len(summary) == MAX_SUMMARY_CHARS
            assert summary.endswith(TRUNCATION_MARKER)
            assert summary.startswith(
                "password=\"[redacted]\" 'Authorization': '[redacted]' "
                "diagnostic line kept ",
            )
            assert summary.count("[redacted]") == 2
            assert "S" * 100 in summary
            assert "\n" not in summary
            assert "\t" not in summary
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "assistant",
            ]


def test_ws_activity_redaction_round5_shapes_in_public_frames() -> None:
    """Embedded quotes, qualified chains, and quoted-key Digest redact in WS."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "activity-redaction-round5")
            frames = recv_status(ws, "idle")
            raw_frames = json.dumps(frames)
            assert "S3CR3T" not in raw_frames
            tool_call = next(frame for frame in frames if frame["type"] == "tool_call")
            assert json.loads(tool_call["arguments"]) == {
                "command": "password=[redacted]",
                "env": "API_KEY=[redacted]",
                "chain": 'config["db"].password="[redacted]"',
                "quote": "password=[redacted]",
                "after": 7,
            }
            tool_result = next(
                frame for frame in frames if frame["type"] == "tool_result"
            )
            assert tool_result["summary"] == (
                "password=[redacted] "
                'config["db"].password="[redacted]" '
                '"Authorization": [redacted] diagnostic line kept'
            )
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "assistant",
            ]


def test_ws_activity_reconnect_mid_turn_continues_without_replay() -> None:
    """Reconnect mid-turn misses past activity and receives future frames."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws_one:
            ws_one.receive_json()
            start_pending_execution(client, session["id"], "gate-activity")
            initial = recv_status(ws_one, "generating")
            turn_id = _user_turn_id(initial)
            assert fake.wait_started("gate-activity")
            past = recv_until(
                ws_one,
                lambda frame: frame.get("type") == "tool_result",
            )
            assert [frame["type"] for frame in past] == [
                "progress",
                "assistant_delta",
                "thinking_delta",
                "thinking_end",
                "tool_call",
                "progress",
                "tool_result",
            ]

        row = get_session_row(session["id"])
        assert row["status"] == "generating"
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws_two:
            ready = ws_two.receive_json()
            assert ready["type"] == "ready"
            assert ready["session"]["status"] == "generating"
            progress_snapshot = ws_two.receive_json()
            assert progress_snapshot["type"] == "progress"
            assert progress_snapshot["seq"] == 2
            assert progress_snapshot["progress"]["source"] == "derived"
            assert progress_snapshot["progress"]["stage"] == "planning"
            activity_snapshot = ws_two.receive_json()
            assert activity_snapshot["type"] == "activity_snapshot"
            assert activity_snapshot["turn_id"] == turn_id
            assert [item["kind"] for item in activity_snapshot["activity"]] == [
                "thinking",
                "tool_call",
                "tool_result",
            ]
            assert activity_snapshot["truncated"] is False
            fake.release("gate-activity")
            frames = recv_status(ws_two, "idle")
            assert [frame["type"] for frame in frames] == [
                "thinking_delta",
                "thinking_end",
                "assistant_delta",
                "progress",
                "assistant_message",
                "progress",
                "turn_finished",
                "session",
                "status",
            ]
            assert frames[0] == {
                "type": "thinking_delta",
                "turn_id": turn_id,
                "step": 2,
                "text": "after reconnect",
            }
            assert frames[1] == {
                "type": "thinking_end",
                "turn_id": turn_id,
                "step": 2,
            }
            assert frames[2] == {
                "type": "assistant_delta",
                "turn_id": turn_id,
                "text": "done",
            }
            assert frames[6] == {
                "type": "turn_finished",
                "turn_id": turn_id,
                "turn_kind": "execution",
                "finish_reason": "completed",
            }
            assert all(
                frame.get("type") not in {"tool_call", "tool_result"}
                and frame.get("step") != 1
                for frame in frames
            )
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "assistant",
            ]
            assert messages[-1]["content"] == "Released: gate-activity"


def test_ws_activity_shutdown_during_active_turn() -> None:
    """Shutdown during an activity-emitting turn fails the session cleanly."""
    prepare_test_database()
    app, fake = make_ws_app()
    session_id = ""
    turn_id = ""
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        session_id = session["id"]
        with client.websocket_connect(f"/api/sessions/{session_id}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "gate-activity")
            initial = recv_status(ws, "generating")
            turn_id = _user_turn_id(initial)
            assert fake.wait_started("gate-activity")
            activity = recv_until(
                ws,
                lambda frame: frame.get("type") == "tool_result",
            )
            assert [frame["type"] for frame in activity] == [
                "progress",
                "assistant_delta",
                "thinking_delta",
                "thinking_end",
                "tool_call",
                "progress",
                "tool_result",
            ]
            assert [m["role"] for m in get_messages(client, session_id)] == [
                "user",
            ]
        assert get_session_row(session_id)["status"] == "generating"

    row = get_session_row(session_id)
    assert row["status"] == "failed"
    assert row["last_error"]
    assert "server shutdown" in row["last_error"]
    assert turn_id in fake.cancel_calls


def test_ws_activity_backend_defense_in_depth_sanitization(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """Coordinator re-sanitizes/bounds activity from an untrusted engine."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        # Seed before patching db_pass so helper connections keep real credentials.
        plan_id = seed_pending_plan(session["id"], "activity-secret")
        frames: list[dict[str, Any]] = []
        with monkeypatch.context() as patch:
            patch.setattr(settings, "deepseek_api_key", ACTIVITY_BACKEND_SECRETS[0])
            patch.setattr(settings, "worker_token", ACTIVITY_BACKEND_SECRETS[1])
            patch.setattr(settings, "internal_token", ACTIVITY_BACKEND_SECRETS[2])
            patch.setattr(settings, "db_pass", ACTIVITY_BACKEND_SECRETS[3])
            patch.setattr(settings, "redis_pass", ACTIVITY_BACKEND_SECRETS[4])
            with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
                ws.receive_json()
                approve = client.post(
                    f"/api/sessions/{session['id']}/plans/{plan_id}/approve",
                )
                assert approve.status_code == 202
                frames = recv_status(ws, "idle")
        turn_id = _user_turn_id(frames)

        thinking = [frame for frame in frames if frame["type"] == "thinking_delta"]
        assert len(thinking) >= 2
        for frame in thinking:
            assert frame["turn_id"] == turn_id
            assert frame["step"] == 1
            assert 0 < len(frame["text"]) <= 4000
        joined_thinking = "".join(frame["text"] for frame in thinking)
        assert joined_thinking.startswith("T" * 3990)
        assert "TAIL" in joined_thinking
        assert "[redacted]" in joined_thinking
        for secret in ACTIVITY_BACKEND_SECRETS:
            assert secret not in joined_thinking
        assert "/opt/atoms-demo" not in joined_thinking

        ends = [frame for frame in frames if frame["type"] == "thinking_end"]
        assert ends == [
            {"type": "thinking_end", "turn_id": turn_id, "step": 1},
        ]

        tool_call = next(frame for frame in frames if frame["type"] == "tool_call")
        assert tool_call["step"] == 1
        assert tool_call["call_id"] == "toolu_secret"
        assert tool_call["name"] == "read"
        arguments = tool_call["arguments"]
        assert len(arguments) == MAX_ARGUMENTS_CHARS
        assert arguments.endswith(TRUNCATION_MARKER)
        workspace_relative = f"workspaces/{session['id']}/app/src/main.tsx"
        assert workspace_relative in arguments
        assert "/opt/atoms-demo" not in arguments
        for secret in ACTIVITY_BACKEND_SECRETS:
            assert secret not in arguments

        tool_result = next(frame for frame in frames if frame["type"] == "tool_result")
        assert tool_result["step"] == 1
        assert tool_result["call_id"] == "toolu_secret"
        assert tool_result["name"] == "read"
        assert tool_result["is_error"] is True
        summary = tool_result["summary"]
        assert len(summary) == MAX_SUMMARY_CHARS
        assert summary.endswith(TRUNCATION_MARKER)
        assert workspace_relative in summary
        assert "<server>/.env" in summary
        assert "/opt/atoms-demo" not in summary
        for secret in ACTIVITY_BACKEND_SECRETS:
            assert secret not in summary

        raw_frames = json.dumps(frames)
        for secret in ACTIVITY_BACKEND_SECRETS:
            assert secret not in raw_frames

        messages = get_messages(client, session["id"])
        assert [message["role"] for message in messages] == [
            "user",
            "assistant",
        ]
        assert messages[-1]["content"] == "Done"
