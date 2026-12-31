"""WebSocket turn lifecycle, queueing, cancellation, and broadcast tests."""

import contextlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from pytest import MonkeyPatch
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.testclient import WebSocketDenialResponse

from atoms_backend.db.models.session_model import SessionStatus
from atoms_backend.settings import settings
from tests.auth_helpers import (
    authenticated_test_client,
    current_admin_account,
    mint_session_for_user,
    session_cookie_header_value,
)
from tests.ws_helpers import (
    create_ws_session,
    get_messages,
    get_session,
    get_session_row,
    make_ws_app,
    poll_until,
    prepare_test_database,
    recv_status,
    recv_until,
    set_session_status,
    start_pending_execution,
)


def _user_turn_id(frames: list[dict[str, Any]]) -> str:
    """Return the execution turn id from the approval user_message frame."""
    frame = next(frame for frame in frames if frame.get("type") == "user_message")
    value = frame["turn_id"]
    assert isinstance(value, str)
    return value


def _user_turn_frame(frames: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the approval user_message frame."""
    return next(frame for frame in frames if frame.get("type") == "user_message")


def _session_frame(
    frames: list[dict[str, Any]], status: str | None = None
) -> dict[str, Any]:
    """Return the first (or status-matching) session frame."""
    for frame in frames:
        if frame.get("type") != "session":
            continue
        if status is None or frame["session"]["status"] == status:
            return frame
    raise AssertionError("session frame not found")


def _parse_ts(value: str) -> datetime:
    """Parse an ISO 8601 UTC timestamp."""
    assert value.endswith("Z")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


class _SessionContext:
    """Async context manager exposing an existing test session."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def __aenter__(self) -> AsyncSession:
        return self._session

    async def __aexit__(self, *_args: object) -> bool:
        return False


async def _run_raw_handshake(
    app: FastAPI,
    path: str,
) -> list[dict[str, Any]]:
    """Call the ASGI app directly with a WebSocket connect scope."""
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "websocket.connect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope: dict[str, Any] = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "ws",
        "server": ("test", 80),
        "client": ("test", 1234),
        "root_path": "",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [
            (b"cookie", session_cookie_header_value().encode("ascii")),
        ],
        "subprotocols": [],
        "state": {},
        "extensions": {"websocket.http.response": {}},
        "app": app,
    }
    await app(scope, receive, send)  # type: ignore[arg-type]
    return sent


async def test_ws_unknown_and_malformed_session_raw_asgi_handshake(
    fastapi_app: FastAPI,
    dbsession: AsyncSession,
) -> None:
    """Unknown/malformed sessions are denied at the raw ASGI handshake level."""

    def factory() -> _SessionContext:
        return _SessionContext(dbsession)

    fastapi_app.state.db_session_factory = factory

    for path in (
        f"/api/sessions/{uuid.uuid4()}/ws",
        "/api/sessions/not-a-uuid/ws",
    ):
        sent = await _run_raw_handshake(fastapi_app, path)
        assert sent[0]["type"] == "websocket.http.response.start"
        assert sent[0]["status"] == 404
        body = b"".join(
            message.get("body", b"")
            for message in sent
            if message["type"] == "websocket.http.response.body"
        )
        payload = json.loads(body)
        assert payload["error"]["code"] == "session_not_found"
        assert all(message["type"] != "websocket.accept" for message in sent)


def test_ws_unknown_session_denial_via_testclient() -> None:
    """WebSocket clients observe HTTP 404 with the JSON error envelope."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        with (
            pytest.raises(WebSocketDenialResponse) as exc_info,
            client.websocket_connect(f"/api/sessions/{uuid.uuid4()}/ws") as ws,
        ):
            ws.receive_json()
        denial = exc_info.value
        assert denial.status_code == 404
        assert denial.json()["error"]["code"] == "session_not_found"


def test_ws_complete_turn_frames_persistence_and_broadcast(  # noqa: PLR0915
    isolated_data_dir: Path,
) -> None:
    """A completed turn broadcasts exact ordered frames once per connection."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        first = create_ws_session(client)
        other_session = create_ws_session(client)
        with (
            client.websocket_connect(f"/api/sessions/{first['id']}/ws") as ws_a,
            client.websocket_connect(f"/api/sessions/{first['id']}/ws") as ws_b,
            client.websocket_connect(
                f"/api/sessions/{other_session['id']}/ws",
            ) as ws_other,
        ):
            ready_a = ws_a.receive_json()
            ready_b = ws_b.receive_json()
            ready_other = ws_other.receive_json()
            assert ready_a == {"type": "ready", "session": first}
            assert ready_b == ready_a
            assert ready_other["session"]["id"] == other_session["id"]

            ws_a.send_json(
                {
                    "type": "user_message",
                    "text": "hello",
                    "client_message_id": "cid-1",
                },
            )
            frames_a = recv_status(ws_a, "awaiting_plan")
            frames_b = recv_status(ws_b, "awaiting_plan")

            assert frames_a == frames_b
            assert [frame["type"] for frame in frames_a] == [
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
            (
                ack,
                session_gen,
                status_gen,
                initial_progress,
                plan_frame,
                wrapping_progress,
                assistant,
                final_progress,
                finished,
                session_awaiting,
                status_awaiting,
            ) = frames_a
            assert initial_progress["seq"] == 1
            assert initial_progress["progress"]["status"] == "running"
            assert initial_progress["progress"]["source"] == "derived"
            assert plan_frame["plan"]["status"] == "pending"
            assert wrapping_progress["seq"] == 2
            assert wrapping_progress["progress"]["stage"] == "wrapping_up"
            assert final_progress["seq"] == 3
            assert final_progress["progress"]["status"] == "done"
            assert final_progress["progress"]["stage"] == "wrapping_up"
            turn_id = ack["turn_id"]
            uuid.UUID(turn_id)
            assert ack["turn_kind"] == "planning"
            assert ack["client_message_id"] == "cid-1"
            assert ack["message"]["role"] == "user"
            assert ack["message"]["content"] == "hello"
            assert _parse_ts(ack["message"]["created_at"]).tzinfo == UTC

            assert session_gen["session"]["id"] == first["id"]
            assert session_gen["session"]["title"] == "hello"
            assert session_gen["session"]["status"] == "generating"
            assert session_gen["session"]["last_error"] is None
            assert _parse_ts(session_gen["session"]["updated_at"]) > _parse_ts(
                first["updated_at"],
            )
            assert session_gen["session"]["created_at"] == first["created_at"]
            assert status_gen == {
                "type": "status",
                "session_id": first["id"],
                "status": "generating",
            }

            assistant_message = assistant["message"]
            assert assistant["turn_id"] == turn_id
            assert assistant_message["role"] == "assistant"
            assert assistant_message["content"] == "Planned: hello"
            assert finished == {
                "type": "turn_finished",
                "turn_id": turn_id,
                "turn_kind": "planning",
                "finish_reason": "completed",
            }

            final_session = session_awaiting["session"]
            assert final_session["status"] == "awaiting_plan"
            assert final_session["last_error"] is None
            assert final_session["title"] == "hello"
            assert _parse_ts(final_session["updated_at"]) > _parse_ts(
                session_gen["session"]["updated_at"],
            )
            assert status_awaiting == {
                "type": "status",
                "session_id": first["id"],
                "status": "awaiting_plan",
            }

            messages = get_messages(client, first["id"])
            assert [message["role"] for message in messages] == ["user", "assistant"]
            assert messages[0]["id"] == ack["message"]["id"]
            assert messages[0]["content"] == "hello"
            assert messages[1]["id"] == assistant_message["id"]
            assert messages[1]["content"] == "Planned: hello"
            assert _parse_ts(messages[0]["created_at"]) < _parse_ts(
                messages[1]["created_at"],
            )
            assert get_session(client, first["id"]) == final_session

            requests = fake.run_requests
            assert len(requests) == 1
            assert requests[0].session_id == first["id"]
            assert requests[0].turn_id == turn_id
            assert requests[0].turn_kind == "planning"
            assert fake.run_keys == ["hello"]

            workspace = isolated_data_dir / "workspaces" / first["id"]
            assert workspace.is_dir()

            ws_other.send_json({"type": "user_message", "text": "hello"})
            other_frames = recv_status(ws_other, "awaiting_plan")
            assert other_frames[0]["type"] == "user_message"
            assert other_frames[0]["turn_id"] != turn_id
            assert all(
                frame.get("session_id") != first["id"]
                and frame.get("session", {}).get("id") != first["id"]
                for frame in other_frames
            )


def test_ws_auto_title_rules_and_caller_title() -> None:
    """Auto-title applies only to the default title and never overrides caller."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        default_session = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{default_session['id']}/ws",
        ) as ws:
            ws.receive_json()
            message_text = "  " + "A" * 30 + "\n" + "B" * 40 + "  "
            expected_title = ("A" * 30 + " " + "B" * 40)[:60]
            ws.send_json({"type": "user_message", "text": message_text})
            frames = recv_status(ws, "awaiting_plan")
            assert frames[0]["message"]["content"] == message_text.strip()
            assert _session_frame(frames)["session"]["title"] == expected_title
            assert get_session(client, default_session["id"])["title"] == expected_title
            assert get_session_row(default_session["id"])["title_source"] == "auto"

            ws.send_json({"type": "user_message", "text": "hello"})
            frames = recv_status(ws, "awaiting_plan")
            assert _session_frame(frames)["session"]["title"] == expected_title
            assert get_session(client, default_session["id"])["title"] == expected_title

        titled_session = create_ws_session(client, title="Caller Title")
        with client.websocket_connect(
            f"/api/sessions/{titled_session['id']}/ws",
        ) as ws:
            ready = ws.receive_json()
            assert ready["session"]["title"] == "Caller Title"
            ws.send_json({"type": "user_message", "text": "hello"})
            frames = recv_status(ws, "awaiting_plan")
            assert _session_frame(frames)["session"]["title"] == "Caller Title"
            assert get_session(client, titled_session["id"])["title"] == "Caller Title"
            assert get_session_row(titled_session["id"])["title_source"] == "caller"

        # A caller title that literally equals the default label is still a
        # caller title and must never be auto-overwritten.
        literal_caller = create_ws_session(client, title="New session")
        with client.websocket_connect(
            f"/api/sessions/{literal_caller['id']}/ws",
        ) as ws:
            ws.receive_json()
            for message in ("hello", "another message"):
                ws.send_json({"type": "user_message", "text": message})
                frames = recv_status(ws, "awaiting_plan")
                assert _session_frame(frames)["session"]["title"] == "New session"
                assert get_session(client, literal_caller["id"])["title"] == (
                    "New session"
                )
            assert get_session_row(literal_caller["id"])["title_source"] == "caller"

        # A default session whose first message auto-titles to the same literal
        # text must not auto-title a second time on a later message.
        default_literal = create_ws_session(client)
        with client.websocket_connect(
            f"/api/sessions/{default_literal['id']}/ws",
        ) as ws:
            ws.receive_json()
            ws.send_json({"type": "user_message", "text": "New session"})
            frames = recv_status(ws, "awaiting_plan")
            assert _session_frame(frames)["session"]["title"] == "New session"
            ws.send_json({"type": "user_message", "text": "hello later"})
            frames = recv_status(ws, "awaiting_plan")
            assert _session_frame(frames)["session"]["title"] == "New session"
            assert get_session(client, default_literal["id"])["title"] == (
                "New session"
            )
            assert get_session_row(default_literal["id"])["title_source"] == "auto"


def test_ws_completed_empty_has_no_assistant_message() -> None:
    """Empty or whitespace-only final text persists no assistant row."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "empty")
            frames = recv_status(ws, "idle")
            ack = _user_turn_frame(frames)
            assert "client_message_id" not in ack
            assert [frame["type"] for frame in frames] == [
                "plan",
                "user_message",
                "session",
                "status",
                "progress",
                "assistant_delta",
                "progress",
                "progress",
                "turn_finished",
                "session",
                "status",
            ]
            assert frames[8] == {
                "type": "turn_finished",
                "turn_id": ack["turn_id"],
                "turn_kind": "execution",
                "finish_reason": "completed",
            }
            assert frames[9]["session"]["status"] == "idle"
            assert frames[9]["session"]["last_error"] is None

            start_pending_execution(client, session["id"], "whitespace")
            frames = recv_status(ws, "idle")
            assert "assistant_message" not in [frame["type"] for frame in frames]
            assert [frame["type"] for frame in frames] == [
                "plan",
                "user_message",
                "session",
                "status",
                "progress",
                "progress",
                "progress",
                "turn_finished",
                "session",
                "status",
            ]
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == ["user", "user"]
            assert [message["content"] for message in messages] == [
                "Approve plan: Plan for empty",
                "Approve plan: Plan for whitespace",
            ]


def test_ws_error_outcomes_and_clearing_failed_state() -> None:
    """Error outcomes fail the session, persist only user rows, and clear next."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            cases = [
                ("error:model_error:Upstream model failed.", "model_error"),
                ("error:agent_error:Agent failure.", "agent_error"),
                ("error:bogus:Unknown failure.", "internal_error"),
            ]
            for prompt, expected_code in cases:
                start_pending_execution(client, session["id"], prompt)
                frames = recv_status(ws, "failed")
                assert "assistant_message" not in [frame["type"] for frame in frames]
                finished = next(
                    frame for frame in frames if frame["type"] == "turn_finished"
                )
                assert finished["finish_reason"] == "error"
                assert finished["error"]["code"] == expected_code
                assert finished["error"]["message"]
                session_failed = next(
                    frame["session"]
                    for frame in frames
                    if frame["type"] == "session"
                    and frame["session"]["status"] == "failed"
                )
                assert session_failed["last_error"] == finished["error"]["message"]
                assert frames[-1]["type"] == "status"
                assert frames[-1]["status"] == "failed"
                stored = get_session(client, session["id"])
                assert stored["status"] == "failed"
                assert stored["last_error"] == finished["error"]["message"]

            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == ["user"] * 3

            start_pending_execution(client, session["id"], "hello")
            frames = recv_status(ws, "idle")
            generating_snapshot = _session_frame(frames, "generating")["session"]
            assert generating_snapshot["status"] == "generating"
            assert generating_snapshot["last_error"] is None
            final_session = frames[-2]["session"]
            assert final_session["status"] == "idle"
            assert final_session["last_error"] is None
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "user",
                "user",
                "user",
                "assistant",
            ]
            assert messages[-1]["content"] == "Hello world"


def test_ws_running_cancel_and_cancel_noop() -> None:
    """Cancelling a running turn emits cancelled outcome; idle cancel is a no-op."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "gate-run")
            initial = recv_status(ws, "generating")
            turn_id = _user_turn_id(initial)
            assert fake.wait_started("gate-run")

            ws.send_json({"type": "cancel"})
            frames = recv_status(ws, "idle")
            assert "assistant_message" not in [frame["type"] for frame in frames]
            finished = next(
                frame for frame in frames if frame["type"] == "turn_finished"
            )
            assert finished["turn_id"] == turn_id
            assert finished["finish_reason"] == "cancelled"
            assert frames[-1] == {
                "type": "status",
                "session_id": session["id"],
                "status": "idle",
            }
            assert turn_id in fake.cancel_calls
            assert [m["role"] for m in get_messages(client, session["id"])] == ["user"]
            assert get_session(client, session["id"])["status"] == "idle"

            ws.send_json({"type": "cancel"})
            start_pending_execution(client, session["id"], "hello")
            frames = recv_status(ws, "idle")
            assert _user_turn_frame(frames)["message"]["content"] == (
                "Approve plan: Plan for hello"
            )
            assert [frame["type"] for frame in frames] == [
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
            messages = get_messages(client, session["id"])
            assert [message["role"] for message in messages] == [
                "user",
                "user",
                "assistant",
            ]


def test_ws_queued_cancel_before_start() -> None:
    """Cancelling a queued turn removes it before start and emits cancelled."""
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
                client.websocket_connect(f"/api/sessions/{session['id']}/ws"),
            )
            for session in sessions
        ]
        for ws in opened:
            ws.receive_json()
        for index in range(3):
            prompt = f"gate-q{index + 1}"
            start_pending_execution(client, sessions[index]["id"], prompt)
            frames = recv_status(opened[index], "generating")
            assert frames[-1]["status"] == "generating"
            assert fake.wait_started(prompt)

        start_pending_execution(client, sessions[3]["id"], "gate-q4")
        frames = recv_until(
            opened[3],
            lambda frame: (
                frame.get("type") == "status" and frame.get("status") == "queued"
            ),
        )
        assert [frame["type"] for frame in frames] == [
            "plan",
            "user_message",
            "session",
            "status",
        ]
        assert frames[2]["session"]["status"] == "queued"
        queued_turn_id = frames[1]["turn_id"]
        assert not fake.wait_started("gate-q4", timeout=0.2)
        assert "gate-q4" not in fake.run_keys

        opened[3].send_json({"type": "cancel"})
        cancelled_frames = recv_status(opened[3], "idle")
        assert [frame["type"] for frame in cancelled_frames] == [
            "progress",
            "progress",
            "turn_finished",
            "session",
            "status",
        ]
        assert cancelled_frames[0]["seq"] == 1
        assert cancelled_frames[0]["progress"]["status"] == "running"
        assert cancelled_frames[1]["seq"] == 2
        assert cancelled_frames[1]["progress"]["status"] == "cancelled"
        assert cancelled_frames[2] == {
            "type": "turn_finished",
            "turn_id": queued_turn_id,
            "turn_kind": "execution",
            "finish_reason": "cancelled",
        }
        assert cancelled_frames[3]["session"]["status"] == "idle"
        assert [m["role"] for m in get_messages(client, sessions[3]["id"])] == [
            "user",
        ]
        assert "gate-q4" not in fake.run_keys

        for index in range(3):
            fake.release(f"gate-q{index + 1}")
        for index in range(3):
            done = recv_status(opened[index], "idle")
            assert any(
                frame.get("type") == "turn_finished"
                and frame.get("finish_reason") == "completed"
                for frame in done
            )


def test_ws_global_max_three_fifo_queue() -> None:
    """Only three turns generate concurrently; queued turns start FIFO."""
    prepare_test_database()
    app, fake = make_ws_app()
    admin_token = mint_session_for_user(current_admin_account())
    with (
        authenticated_test_client(app, token=admin_token) as client,
        contextlib.ExitStack() as stack,
    ):
        sessions = [create_ws_session(client) for _ in range(5)]
        websockets = [
            stack.enter_context(
                client.websocket_connect(f"/api/sessions/{session['id']}/ws"),
            )
            for session in sessions
        ]
        for ws in websockets:
            ws.receive_json()
        for index in range(3):
            start_pending_execution(client, sessions[index]["id"], f"gate-f{index + 1}")
            frames = recv_status(websockets[index], "generating")
            assert _session_frame(frames)["session"]["status"] == "generating"
            assert fake.wait_started(f"gate-f{index + 1}")
        for index in range(3, 5):
            start_pending_execution(client, sessions[index]["id"], f"gate-f{index + 1}")
            frames = recv_until(
                websockets[index],
                lambda frame: (
                    frame.get("type") == "status" and frame.get("status") == "queued"
                ),
            )
            assert _session_frame(frames)["session"]["status"] == "queued"
            assert not fake.wait_started(f"gate-f{index + 1}", timeout=0.2)
        assert fake.run_keys == [
            "gate-f1",
            "gate-f2",
            "gate-f3",
        ]

        fake.release("gate-f1")
        assert fake.wait_started("gate-f4", timeout=5.0)
        assert not fake.wait_started("gate-f5", timeout=0.2)
        start_frames_4 = recv_status(websockets[3], "generating")
        assert [frame["type"] for frame in start_frames_4] == [
            "progress",
            "session",
            "status",
        ]
        assert start_frames_4[1]["session"]["status"] == "generating"
        done_1 = recv_status(websockets[0], "idle")
        assert any(
            frame.get("type") == "turn_finished"
            and frame.get("finish_reason") == "completed"
            for frame in done_1
        )

        fake.release("gate-f2")
        assert fake.wait_started("gate-f5", timeout=5.0)
        start_frames_5 = recv_status(websockets[4], "generating")
        assert [frame["type"] for frame in start_frames_5] == [
            "progress",
            "session",
            "status",
        ]
        done_2 = recv_status(websockets[1], "idle")
        assert any(
            frame.get("type") == "turn_finished"
            and frame.get("finish_reason") == "completed"
            for frame in done_2
        )

        fake.release("gate-f3")
        fake.release("gate-f4")
        fake.release("gate-f5")
        for index in range(2, 5):
            done = recv_status(websockets[index], "idle")
            assert any(
                frame.get("type") == "turn_finished"
                and frame.get("finish_reason") == "completed"
                for frame in done
            )
        assert fake.run_keys == [
            "gate-f1",
            "gate-f2",
            "gate-f3",
            "gate-f4",
            "gate-f5",
        ]


def test_ws_invalid_frames_turn_in_progress_and_publish_in_progress() -> None:
    """Invalid frames and conflict errors keep the connection open."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            invalid_payloads: list[Any] = [
                "not json",
                [1, 2],
                {"type": "unknown"},
                {"type": "user_message", "text": ""},
                {"type": "user_message", "text": "   "},
                {"type": "user_message", "text": 123},
                {
                    "type": "user_message",
                    "text": "ok",
                    "client_message_id": 123,
                },
            ]
            for payload in invalid_payloads:
                if isinstance(payload, str):
                    ws.send_text(payload)
                else:
                    ws.send_json(payload)
                frame = ws.receive_json()
                assert frame["type"] == "error"
                assert frame["code"] == "invalid_request"
                assert frame["message"]
            ws.send_bytes(b"binary-frame")
            binary_error = ws.receive_json()
            assert binary_error["type"] == "error"
            assert binary_error["code"] == "invalid_request"

            start_pending_execution(client, session["id"], "gate-active")
            recv_status(ws, "generating")
            assert fake.wait_started("gate-active")
            ws.send_json({"type": "user_message", "text": "second"})
            conflict_frames = recv_until(
                ws,
                lambda frame: frame.get("type") == "error",
            )
            assert conflict_frames[-1] == {
                "type": "error",
                "code": "turn_in_progress",
                "message": "A turn is already in progress for this session.",
            }
            assert all(
                frame.get("type") in {"assistant_delta", "progress"}
                for frame in conflict_frames[:-1]
            )
            assert [m["content"] for m in get_messages(client, session["id"])] == [
                "Approve plan: Plan for gate-active",
            ]

            fake.release("gate-active")
            finished = recv_status(ws, "idle")
            assert any(
                frame.get("type") == "turn_finished"
                and frame.get("finish_reason") == "completed"
                for frame in finished
            )
            assert [m["role"] for m in get_messages(client, session["id"])] == [
                "user",
                "assistant",
            ]

        publishing_session = create_ws_session(client)
        set_session_status(publishing_session["id"], SessionStatus.PUBLISHING)
        with client.websocket_connect(
            f"/api/sessions/{publishing_session['id']}/ws",
        ) as ws:
            ready = ws.receive_json()
            assert ready["session"]["status"] == "publishing"
            ws.send_json({"type": "user_message", "text": "hello"})
            frame = ws.receive_json()
            assert frame == {
                "type": "error",
                "code": "publish_in_progress",
                "message": "A publish is in progress for this session.",
            }
            assert get_messages(client, publishing_session["id"]) == []
            assert (
                get_session(client, publishing_session["id"])["status"] == "publishing"
            )


def test_ws_disconnect_turn_continues_and_reconnect_recovers() -> None:
    """Accepted turns continue after disconnect; reconnect gets current state."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "gate-disconnect")
            initial = recv_status(ws, "generating")
            old_turn_id = _user_turn_id(initial)
            assert fake.wait_started("gate-disconnect")

        fake.release("gate-disconnect")
        messages = poll_until(
            lambda: get_messages(client, session["id"]),
            lambda rows: len(rows) == 2 and rows[-1]["role"] == "assistant",
        )
        assert messages[0]["content"] == "Approve plan: Plan for gate-disconnect"
        assert messages[1]["content"] == "Released: gate-disconnect"
        session_state = poll_until(
            lambda: get_session(client, session["id"]),
            lambda item: item["status"] == "idle",
        )
        assert session_state["last_error"] is None

        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready"
            assert ready["session"]["id"] == session["id"]
            assert ready["session"]["status"] == "idle"
            start_pending_execution(client, session["id"], "hello")
            plan_frame = ws.receive_json()
            assert plan_frame["type"] == "plan"
            first_frame = ws.receive_json()
            assert first_frame["type"] == "user_message"
            assert first_frame["turn_id"] != old_turn_id
            remaining = recv_status(ws, "idle")
            assert any(
                frame.get("type") == "turn_finished"
                and frame.get("finish_reason") == "completed"
                for frame in remaining
            )
            messages = get_messages(client, session["id"])
            assert [m["content"] for m in messages] == [
                "Approve plan: Plan for gate-disconnect",
                "Released: gate-disconnect",
                "Approve plan: Plan for hello",
                "Hello world",
            ]


def test_ws_timeout_outcome(
    monkeypatch: MonkeyPatch,
) -> None:
    """A turn exceeding the timeout emits a timeout error and failed session."""
    monkeypatch.setattr(settings, "turn_timeout_seconds", 0.15)
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, session["id"], "slow")
            frames = recv_status(ws, "failed")
            finished = next(
                frame for frame in frames if frame["type"] == "turn_finished"
            )
            assert finished["finish_reason"] == "error"
            assert finished["error"]["code"] == "timeout"
            assert finished["error"]["message"] == "The generation timed out."
            assert "assistant_message" not in [frame["type"] for frame in frames]
            assert finished["turn_id"] in fake.cancel_calls
            stored = get_session(client, session["id"])
            assert stored["status"] == "failed"
            assert stored["last_error"] == "The generation timed out."
            assert [m["role"] for m in get_messages(client, session["id"])] == [
                "user",
            ]


def test_ws_ready_frame_is_sent_before_broadcasts() -> None:
    """The first frame on a connection is always ready."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        with client.websocket_connect(f"/api/sessions/{session['id']}/ws") as ws:
            frame = ws.receive_json()
            assert frame["type"] == "ready"
            assert frame["session"]["id"] == session["id"]
