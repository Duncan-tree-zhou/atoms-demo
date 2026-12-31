"""Progress snapshot replay, atomicity, and connect/finalize race tests."""

import asyncio
import contextlib
import json
import uuid
from collections.abc import Callable
from typing import Any, cast

from httpx import ASGITransport
from pytest import MonkeyPatch
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from starlette.websockets import WebSocket

from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.services.serialization import serialize_session
from atoms_backend.services.session_hub import SessionHub, encode_frame
from atoms_backend.services.turn_coordinator import TurnCoordinator
from atoms_backend.settings import settings
from atoms_backend.web.application import get_app
from tests.auth_helpers import (
    authenticated_async_client,
    authenticated_test_client,
    current_admin_account,
    mint_session_for_user,
)
from tests.fakes import FakeEngine
from tests.ws_helpers import (
    create_ws_session,
    get_messages,
    get_session,
    make_ws_app,
    prepare_test_database,
    prepare_test_database_async,
    recv_status,
    recv_until,
    seed_pending_plan_async,
    start_pending_execution,
)

ACTIVE_STATUSES = {"queued", "generating"}


class FakeWebSocket:
    """Minimal async WebSocket double recording sent frame text."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.closed = False

    async def send_text(self, text: str) -> None:
        """Record one sent frame."""
        self.sent.append(text)

    async def close(self) -> None:
        """Mark the socket closed."""
        self.closed = True

    def frames(self) -> list[dict[str, Any]]:
        """Return decoded frames sent so far."""
        return [json.loads(raw) for raw in self.sent]


async def _wait_until(predicate: Callable[[], bool], timeout: float = 3.0) -> None:
    """Poll a synchronous predicate on the running event loop."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.01)


def _ready_provider(
    parsed_session_id: Any,
    factory: Any,
) -> Callable[[], Any]:
    """Build the same DB-backed ready provider used by the WS endpoint."""

    async def ready_provider() -> dict[str, Any]:
        async with factory() as db_session:
            session = await db_session.get(Session, parsed_session_id)
            assert session is not None
            return {"type": "ready", "session": serialize_session(session)}

    return ready_provider


async def _build_async_coordinator() -> tuple[
    Any,
    FakeEngine,
    SessionHub,
    TurnCoordinator,
    Any,
    AsyncEngine,
]:
    """Create an app, hub, and coordinator wired to the real test database."""
    await prepare_test_database_async()
    app = get_app()
    db_engine = create_async_engine(str(settings.db_url))
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    app.state.db_session_factory = factory
    fake = FakeEngine()
    hub = SessionHub(send_timeout=0.05)
    coordinator = TurnCoordinator(
        hub=hub,
        workspace_service=app.state.workspace_service,
        get_engine=lambda: fake,
        get_session_factory=lambda: factory,
    )
    return app, fake, hub, coordinator, factory, db_engine


async def _create_async_session(app: Any) -> dict[str, Any]:
    """Create one session through the real REST endpoint."""
    async with authenticated_async_client(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post("/api/sessions", json={})
        assert response.status_code == 201
        result: dict[str, Any] = response.json()
        return result


def test_ws_snapshot_replay_mid_turn_and_no_replay_after_finish() -> None:
    """Reconnect gets one current snapshot; finished turns replay nothing."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        ws_url = f"/api/sessions/{session['id']}/ws"
        with client.websocket_connect(ws_url) as ws_a:
            ws_a.receive_json()
            start_pending_execution(client, session["id"], "progress-gate")
            a_progress = recv_until(
                ws_a,
                lambda frame: (
                    frame.get("type") == "progress"
                    and frame["progress"]["source"] == "model"
                ),
            )
            model_frame = a_progress[-1]
            assert model_frame["seq"] == 2
            assert fake.wait_started("progress-gate")
            with client.websocket_connect(ws_url) as ws_b:
                ready_b = ws_b.receive_json()
                assert ready_b["type"] == "ready"
                assert ready_b["session"]["status"] == "generating"
                snapshot = ws_b.receive_json()
                assert snapshot == model_frame
                assert snapshot["seq"] == 2
                assert snapshot["progress"]["source"] == "model"
                assert snapshot["progress"]["plan"][0]["id"] == "analyze"
                activity_snapshot = ws_b.receive_json()
                assert activity_snapshot["type"] == "activity_snapshot"
                assert activity_snapshot["activity"] == []
                assert activity_snapshot["truncated"] is False
                fake.release("progress-gate")
                a_done = recv_status(ws_a, "idle")
                b_done = recv_status(ws_b, "idle")
            assert [
                frame["seq"]
                for frame in [*a_progress, *a_done]
                if frame.get("type") == "progress"
            ] == [1, 2, 3]
            b_progress = [
                frame
                for frame in [snapshot, *b_done]
                if frame.get("type") == "progress"
            ]
            assert [frame["seq"] for frame in b_progress] == [2, 3]
            assert b_progress[-1]["progress"]["status"] == "done"
            assert b_progress[-1]["progress"]["stage"] == "planning"
            assert b_progress[-1]["progress"]["source"] == "model"
            assert b_progress[-1]["progress"]["plan"] == model_frame["progress"]["plan"]
            assert (
                b_progress[-1]["progress"]["detail"]
                == model_frame["progress"]["detail"]
            )
            b_progress_positions = [
                index
                for index, frame in enumerate([snapshot, *b_done])
                if frame.get("type") == "progress"
            ]
            b_finished_position = next(
                index
                for index, frame in enumerate([snapshot, *b_done])
                if frame.get("type") == "turn_finished"
            )
            assert max(b_progress_positions) < b_finished_position

            with client.websocket_connect(ws_url) as ws_c:
                ready_c = ws_c.receive_json()
                assert ready_c["type"] == "ready"
                assert ready_c["session"]["status"] == "idle"
                ws_c.send_json({"type": "unknown"})
                error_frame = ws_c.receive_json()
                assert error_frame["type"] == "error"
                assert error_frame["code"] == "invalid_request"


def test_ws_derived_snapshot_replay_and_no_duplicate_seq() -> None:
    """Derived progress snapshots replay current seq once and never duplicate."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        ws_url = f"/api/sessions/{session['id']}/ws"
        with client.websocket_connect(ws_url) as ws_a:
            ws_a.receive_json()
            start_pending_execution(client, session["id"], "gate-activity")
            a_progress = recv_until(
                ws_a,
                lambda frame: frame.get("type") == "progress" and frame["seq"] == 2,
            )
            assert fake.wait_started("gate-activity")
            assert a_progress[-1]["progress"]["source"] == "derived"
            assert a_progress[-1]["progress"]["stage"] == "planning"
            with client.websocket_connect(ws_url) as ws_b:
                assert ws_b.receive_json()["session"]["status"] == "generating"
                snapshot = ws_b.receive_json()
                assert snapshot == a_progress[-1]
                activity_snapshot = ws_b.receive_json()
                assert activity_snapshot["type"] == "activity_snapshot"
                assert [item["kind"] for item in activity_snapshot["activity"]] == [
                    "thinking",
                    "tool_call",
                    "tool_result",
                ]
                fake.release("gate-activity")
                a_done = recv_status(ws_a, "idle")
                b_done = recv_status(ws_b, "idle")
            a_seqs = [
                frame["seq"]
                for frame in [*a_progress, *a_done]
                if frame.get("type") == "progress"
            ]
            b_seqs = [
                frame["seq"]
                for frame in [snapshot, *b_done]
                if frame.get("type") == "progress"
            ]
            assert a_seqs == [1, 2, 3, 4]
            assert b_seqs == [2, 3, 4]
            assert len(set(a_seqs)) == len(a_seqs)
            assert len(set(b_seqs)) == len(b_seqs)


def test_ws_queued_snapshot_replay_and_cancel_clear() -> None:
    """Queued turns replay their queued snapshot while active and clear on cancel."""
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
            prompt = f"gate-qs{index + 1}"
            start_pending_execution(client, sessions[index]["id"], prompt)
            recv_until(
                opened[index],
                lambda frame: frame.get("type") == "progress" and frame.get("seq") == 1,
            )
            assert fake.wait_started(prompt)
        start_pending_execution(client, sessions[3]["id"], "gate-qs4")
        recv_until(
            opened[3],
            lambda frame: frame.get("type") == "progress" and frame.get("seq") == 1,
        )
        queued_url = f"/api/sessions/{sessions[3]['id']}/ws"
        with client.websocket_connect(queued_url) as replay_ws:
            ready = replay_ws.receive_json()
            assert ready["type"] == "ready"
            assert ready["session"]["status"] == "queued"
            snapshot = replay_ws.receive_json()
            assert snapshot["type"] == "progress"
            assert snapshot["seq"] == 1
            assert snapshot["progress"]["source"] == "derived"
            assert snapshot["progress"]["stage"] == "analyzing"
            assert "Waiting" in snapshot["progress"]["title"]
            queued_activity_snapshot = replay_ws.receive_json()
            assert queued_activity_snapshot["type"] == "activity_snapshot"
            assert queued_activity_snapshot["activity"] == []
            assert queued_activity_snapshot["truncated"] is False
            opened[3].send_json({"type": "cancel"})
            replay_frames = recv_status(replay_ws, "idle")
            original_frames = recv_status(opened[3], "idle")
            for frames in (replay_frames, original_frames):
                progress = [
                    frame for frame in frames if frame.get("type") == "progress"
                ]
                assert [frame["seq"] for frame in progress] == [2]
                assert progress[0]["progress"]["status"] == "cancelled"
                assert [frame.get("type") for frame in frames] == [
                    "progress",
                    "turn_finished",
                    "session",
                    "status",
                ]
        with client.websocket_connect(queued_url) as after_ws:
            after_ready = after_ws.receive_json()
            assert after_ready["session"]["status"] == "idle"
            after_ws.send_json({"type": "unknown"})
            assert after_ws.receive_json()["type"] == "error"
        for index in range(3):
            fake.release(f"gate-qs{index + 1}")
            recv_status(opened[index], "idle")


def test_no_progress_replay_after_api_restart() -> None:
    """Restart reconciliation clears/replays no previous active progress."""
    prepare_test_database()
    first_app, _first_fake = make_ws_app()
    session_id = ""
    with authenticated_test_client(first_app) as client:
        session = create_ws_session(client)
        session_id = session["id"]
        with client.websocket_connect(f"/api/sessions/{session_id}/ws") as ws:
            ws.receive_json()
            start_pending_execution(client, session_id, "progress-gate")
            recv_until(
                ws,
                lambda frame: (
                    frame.get("type") == "progress"
                    and frame["progress"]["source"] == "model"
                ),
            )
    restarted_app, _restarted_fake = make_ws_app()
    with authenticated_test_client(restarted_app) as client:
        assert get_session(client, session_id)["status"] == "failed"
        with client.websocket_connect(f"/api/sessions/{session_id}/ws") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready"
            assert ready["session"]["status"] == "failed"
            ws.send_json({"type": "unknown"})
            assert ws.receive_json()["type"] == "error"
        assert [m["role"] for m in get_messages(client, session_id)] == ["user"]


async def test_hub_snapshot_broadcast_and_connect_serialization() -> None:
    """Hub snapshot publish and connect replay are atomic with no duplicates."""
    hub = SessionHub()
    socket_a = FakeWebSocket()
    socket_b = FakeWebSocket()
    entered = asyncio.Event()
    release = asyncio.Event()
    frame1: dict[str, Any] = {
        "type": "progress",
        "session_id": "session-atomic",
        "turn_id": "turn-1",
        "seq": 1,
        "progress": {
            "stage": "analyzing",
            "title": "Analyzing",
            "detail": None,
            "plan": [],
            "status": "running",
            "source": "derived",
            "updated_at": "2026-01-01T00:00:00.000000Z",
        },
    }
    frame2: dict[str, Any] = {
        **frame1,
        "seq": 2,
        "progress": {**frame1["progress"], "title": "Building"},
    }
    frame3: dict[str, Any] = {
        **frame1,
        "seq": 3,
        "progress": {**frame1["progress"], "status": "done", "title": "Done"},
    }

    async def publish_first() -> None:
        async with hub.locked("session-atomic") as scope:
            await scope.publish_progress(frame1)
            entered.set()
            await release.wait()

    publisher = asyncio.create_task(publish_first())
    try:
        await entered.wait()
        connector = asyncio.create_task(
            hub.connect(
                "session-atomic",
                cast(WebSocket, socket_a),
                ready_provider=lambda: asyncio.sleep(
                    0,
                    result={
                        "type": "ready",
                        "session": {
                            "id": "session-atomic",
                            "status": "generating",
                        },
                    },
                ),
            ),
        )
        await asyncio.sleep(0.05)
        assert not connector.done()
        assert socket_a.sent == []
        release.set()
        await publisher
        await connector
        await _wait_until(lambda: len(socket_a.sent) == 3)
        assert socket_a.frames() == [
            {
                "type": "ready",
                "session": {"id": "session-atomic", "status": "generating"},
            },
            frame1,
            {
                "type": "activity_snapshot",
                "session_id": "session-atomic",
                "turn_id": "turn-1",
                "activity": [],
                "truncated": False,
            },
        ]

        async with hub.locked("session-atomic") as scope:
            await scope.publish_progress(frame2)
        await _wait_until(lambda: len(socket_a.sent) == 4)
        assert socket_a.frames()[-1] == frame2
        assert [
            frame.get("seq")
            for frame in socket_a.frames()[1:]
            if frame.get("type") == "progress"
        ] == [1, 2]

        # A connection whose ready status is not active never gets the snapshot.
        await hub.connect(
            "session-atomic",
            cast(WebSocket, socket_b),
            {
                "type": "ready",
                "session": {"id": "session-atomic", "status": "idle"},
            },
        )
        await _wait_until(lambda: len(socket_b.sent) == 1)
        assert socket_b.frames() == [
            {
                "type": "ready",
                "session": {"id": "session-atomic", "status": "idle"},
            },
        ]

        async with hub.locked("session-atomic") as scope:
            await scope.finalize_progress(frame3)
        await _wait_until(lambda: len(socket_a.sent) == 5)
        assert socket_a.frames()[-1] == frame3
        assert "session-atomic" not in hub._progress_snapshots  # noqa: SLF001
    finally:
        release.set()
        if not publisher.done():
            await publisher
        with contextlib.suppress(Exception):
            await hub.disconnect("session-atomic", cast(WebSocket, socket_a))
        with contextlib.suppress(Exception):
            await hub.disconnect("session-atomic", cast(WebSocket, socket_b))
        await hub.shutdown()


async def test_accept_connect_race_snapshot_once_and_serialized(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """Connect waits for accept atomicity, then receives active snapshot once."""
    app, fake, hub, coordinator, factory, db_engine = await _build_async_coordinator()
    entered = asyncio.Event()
    release = asyncio.Event()
    original_broadcast = coordinator._broadcast_accept  # noqa: SLF001
    socket = FakeWebSocket()
    accept_task: asyncio.Task[tuple[str, str] | None] | None = None
    connect_task: asyncio.Task[None] | None = None
    try:
        session = await _create_async_session(app)
        session_id = session["id"]

        async def gated_broadcast(
            target_session_id: str,
            turn: Any,
            user_message_json: dict[str, object],
            session_json: dict[str, object],
            client_message_id: str | None,
        ) -> None:
            entered.set()
            await release.wait()
            await original_broadcast(
                target_session_id,
                turn,
                user_message_json,
                session_json,
                client_message_id,
            )

        monkeypatch.setattr(
            coordinator,
            "_broadcast_accept",
            gated_broadcast,
        )
        accept_task = asyncio.create_task(
            coordinator.handle_user_message(session_id, "gate-run", None),
        )
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        connect_task = asyncio.create_task(
            hub.connect(
                session_id,
                cast(WebSocket, socket),
                ready_provider=_ready_provider(
                    uuid.UUID(session_id),
                    factory,
                ),
            ),
        )
        await asyncio.sleep(0.05)
        assert not connect_task.done()
        assert socket.sent == []
        release.set()
        assert await asyncio.wait_for(accept_task, timeout=3.0) is None
        await asyncio.wait_for(connect_task, timeout=3.0)
        await _wait_until(lambda: len(socket.sent) >= 2)
        frames = socket.frames()
        assert frames[0]["type"] == "ready"
        assert frames[0]["session"]["status"] == "generating"
        assert frames[1]["type"] == "progress"
        assert frames[1]["seq"] == 1
        assert frames[1]["progress"]["source"] == "derived"
        assert frames[1]["progress"]["stage"] == "analyzing"
        assert "Waiting" not in frames[1]["progress"]["title"]
        assert await asyncio.to_thread(fake.wait_started, "gate-run", 5.0)

        await coordinator.cancel(session_id)
        await _wait_until(
            lambda: any(
                frame.get("type") == "turn_finished" for frame in socket.frames()
            ),
        )
        progress_frames = [
            frame for frame in socket.frames() if frame.get("type") == "progress"
        ]
        assert [frame["seq"] for frame in progress_frames] == [1, 2]
        assert progress_frames[-1]["progress"]["status"] == "cancelled"
        assert [frame["type"] for frame in socket.frames()].count("progress") == 2
    finally:
        release.set()
        for task in (accept_task, connect_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        with contextlib.suppress(Exception):
            await hub.disconnect(
                session_id if "session_id" in locals() else "",
                cast(WebSocket, socket),
            )
        await coordinator.shutdown()
        await hub.shutdown()
        await db_engine.dispose()


async def test_finalize_connect_race_blocks_and_replays_no_snapshot(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """Connect during finalization waits; terminal ready never gets progress."""
    app, fake, hub, coordinator, factory, db_engine = await _build_async_coordinator()
    entered = asyncio.Event()
    release = asyncio.Event()
    original_persist = coordinator._persist_completed  # noqa: SLF001
    active_socket = FakeWebSocket()
    terminal_socket = FakeWebSocket()
    turn_task: asyncio.Task[None] | None = None
    connect_task: asyncio.Task[None] | None = None
    session_id = ""
    try:
        session = await _create_async_session(app)
        session_id = session["id"]
        await hub.connect(
            session_id,
            cast(WebSocket, active_socket),
            ready_provider=_ready_provider(
                uuid.UUID(session_id),
                factory,
            ),
        )
        plan_id = await seed_pending_plan_async(session_id, "progress-gate")
        await coordinator.approve_plan(session_id, plan_id)
        await _wait_until(
            lambda: any(
                frame.get("type") == "progress"
                and frame["progress"]["source"] == "model"
                for frame in active_socket.frames()
            ),
        )
        assert fake.wait_started("progress-gate")

        async def gated_persist(
            turn: Any,
            final_text: str,
        ) -> list[dict[str, object]]:
            entered.set()
            await release.wait()
            return await original_persist(turn, final_text)

        monkeypatch.setattr(coordinator, "_persist_completed", gated_persist)
        active_turn = coordinator._active[session_id]  # noqa: SLF001
        turn_task = active_turn.task
        fake.release("progress-gate")
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        connect_task = asyncio.create_task(
            hub.connect(
                session_id,
                cast(WebSocket, terminal_socket),
                ready_provider=_ready_provider(
                    uuid.UUID(session_id),
                    factory,
                ),
            ),
        )
        await asyncio.sleep(0.05)
        assert not connect_task.done()
        assert terminal_socket.sent == []
        release.set()
        await asyncio.wait_for(connect_task, timeout=3.0)
        if turn_task is not None:
            await asyncio.wait_for(turn_task, timeout=3.0)
        await _wait_until(
            lambda: any(
                frame.get("type") == "turn_finished" for frame in active_socket.frames()
            ),
        )
        await _wait_until(lambda: len(terminal_socket.sent) >= 1)
        terminal_frames = terminal_socket.frames()
        assert len(terminal_frames) == 1
        assert terminal_frames[0]["type"] == "ready"
        assert terminal_frames[0]["session"]["status"] == "idle"
        active_frames = active_socket.frames()
        progress = [frame for frame in active_frames if frame.get("type") == "progress"]
        assert [frame["seq"] for frame in progress] == [1, 2, 3]
        assert progress[-1]["progress"]["status"] == "done"
        finished_index = next(
            index
            for index, frame in enumerate(active_frames)
            if frame.get("type") == "turn_finished"
        )
        progress_indexes = [
            index
            for index, frame in enumerate(active_frames)
            if frame.get("type") == "progress"
        ]
        assert max(progress_indexes) < finished_index
        assert session_id not in hub._progress_snapshots  # noqa: SLF001
    finally:
        release.set()
        if connect_task is not None and not connect_task.done():
            connect_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await connect_task
        for sock in (active_socket, terminal_socket):
            with contextlib.suppress(Exception):
                await hub.disconnect(session_id, cast(WebSocket, sock))
        await coordinator.shutdown()
        await hub.shutdown()
        await db_engine.dispose()


async def test_many_reconnects_during_turn_never_duplicate_seq(  # noqa: C901, PLR0915
) -> None:
    """Connections during a progress-emitting turn get each seq at most once."""
    app, _fake, hub, coordinator, factory, db_engine = await _build_async_coordinator()
    observer = FakeWebSocket()
    sockets: list[FakeWebSocket] = []
    connector_tasks: list[asyncio.Task[None]] = []
    session_id = ""
    try:
        session = await _create_async_session(app)
        session_id = session["id"]
        parsed = uuid.UUID(session_id)
        await hub.connect(
            session_id,
            cast(WebSocket, observer),
            ready_provider=_ready_provider(parsed, factory),
        )

        async def connect_later(delay: float) -> None:
            await asyncio.sleep(delay)
            socket = FakeWebSocket()
            sockets.append(socket)
            await hub.connect(
                session_id,
                cast(WebSocket, socket),
                ready_provider=_ready_provider(parsed, factory),
            )

        plan_id = await seed_pending_plan_async(session_id, "progress-repeat")
        accept = asyncio.create_task(
            coordinator.approve_plan(session_id, plan_id),
        )
        connector_tasks = [
            asyncio.create_task(connect_later(delay))
            for delay in (0.0, 0.0, 0.001, 0.002, 0.003, 0.004)
        ]
        await asyncio.wait_for(accept, timeout=3.0)
        await asyncio.gather(*connector_tasks)
        await _wait_until(
            lambda: any(
                frame.get("type") == "turn_finished" for frame in observer.frames()
            ),
            timeout=5.0,
        )
        observer_progress = {
            frame["seq"]: frame
            for frame in observer.frames()
            if frame.get("type") == "progress"
        }
        assert sorted(observer_progress) == [1, 2, 3, 4, 5, 6]
        for socket in sockets:
            frames = socket.frames()
            if not frames:
                # The connection completed after finalization; wait briefly.
                deadline = asyncio.get_running_loop().time() + 2.0
                while not socket.sent:
                    if asyncio.get_running_loop().time() > deadline:
                        raise AssertionError("connection did not receive ready")
                    await asyncio.sleep(0.01)
                frames = socket.frames()
            assert frames[0]["type"] == "ready"
            ready_status = frames[0]["session"]["status"]
            progress = [frame for frame in frames if frame.get("type") == "progress"]
            seqs = [frame["seq"] for frame in progress]
            assert seqs == sorted(seqs)
            assert len(seqs) == len(set(seqs))
            for frame in progress:
                assert frame["seq"] in observer_progress
                assert frame["progress"] == observer_progress[frame["seq"]]["progress"]
            if ready_status == "generating":
                assert seqs, "active ready must receive snapshot or live progress"
        progress_frames = [
            frame for frame in observer.frames() if frame.get("type") == "progress"
        ]
        assert [frame["seq"] for frame in progress_frames] == [1, 2, 3, 4, 5, 6]
    finally:
        for task in connector_tasks:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        for sock in [observer, *sockets]:
            with contextlib.suppress(Exception):
                await hub.disconnect(session_id, cast(WebSocket, sock))
        await coordinator.shutdown()
        await hub.shutdown()
        await db_engine.dispose()


async def test_encode_frame_and_hub_broadcast_neutralize_surrogates() -> None:
    """WS frame encoding and hub broadcast handle lone surrogates without raising."""
    hub = SessionHub()
    socket = FakeWebSocket()
    high = chr(0xD800)
    low = chr(0xDC00)
    frame: dict[str, Any] = {
        "type": "tool_call",
        "turn_id": "turn-surrogate",
        "text": f"bad{high}value{low}",
        "nested": {"labels": [f"item{high}", "😀"]},
        "emoji": "😀",
    }
    encoded = encode_frame(frame)
    encoded.encode("utf-8")
    parsed = json.loads(encoded)
    assert high not in parsed["text"]
    assert low not in parsed["text"]
    assert chr(0xFFFD) in parsed["text"]
    assert high not in parsed["nested"]["labels"][0]
    assert parsed["nested"]["labels"][1] == "😀"
    assert parsed["emoji"] == "😀"
    assert "😀" in encoded
    try:
        await hub.connect(
            "session-surrogate",
            cast(WebSocket, socket),
            {
                "type": "ready",
                "session": {"id": "session-surrogate", "status": "generating"},
            },
        )
        await hub.broadcast("session-surrogate", frame)
        await _wait_until(lambda: len(socket.sent) >= 2)
        received = json.loads(socket.sent[1])
        assert high not in json.dumps(received, ensure_ascii=False)
        assert low not in json.dumps(received, ensure_ascii=False)
        assert chr(0xFFFD) in received["text"]
    finally:
        with contextlib.suppress(Exception):
            await hub.disconnect("session-surrogate", cast(WebSocket, socket))
        await hub.shutdown()


async def test_connect_during_queued_cancel_serialized(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """A connect racing queued cancel waits and sees terminal ready only."""
    monkeypatch.setattr(settings, "max_concurrent_turns", 1)
    app, fake, hub, coordinator, factory, db_engine = await _build_async_coordinator()
    observer = FakeWebSocket()
    cancel_socket = FakeWebSocket()
    entered = asyncio.Event()
    release = asyncio.Event()
    cancel_task: asyncio.Task[None] | None = None
    connect_task: asyncio.Task[None] | None = None
    session_a = ""
    session_b = ""
    try:
        session_a = (await _create_async_session(app))["id"]
        session_b = (await _create_async_session(app))["id"]
        parsed_b = uuid.UUID(session_b)
        await hub.connect(
            session_b,
            cast(WebSocket, observer),
            ready_provider=_ready_provider(parsed_b, factory),
        )
        assert (
            await coordinator.handle_user_message(
                session_a,
                "gate-run",
                None,
            )
            is None
        )
        assert await asyncio.to_thread(fake.wait_started, "gate-run", 5.0)
        assert (
            await coordinator.handle_user_message(
                session_b,
                "queued-cancel",
                None,
            )
            is None
        )
        await _wait_until(
            lambda: any(
                frame.get("type") == "progress" and frame.get("seq") == 1
                for frame in observer.frames()
            ),
        )
        original_update = coordinator._update_session_status  # noqa: SLF001

        async def gated_update(
            session_id: str,
            status: SessionStatus,
            last_error: str | None,
        ) -> dict[str, object] | None:
            if session_id == session_b and status == SessionStatus.IDLE:
                entered.set()
                await release.wait()
            return await original_update(session_id, status, last_error)

        monkeypatch.setattr(
            coordinator,
            "_update_session_status",
            gated_update,
        )
        cancel_task = asyncio.create_task(coordinator.cancel(session_b))
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        connect_task = asyncio.create_task(
            hub.connect(
                session_b,
                cast(WebSocket, cancel_socket),
                ready_provider=_ready_provider(parsed_b, factory),
            ),
        )
        await asyncio.sleep(0.05)
        assert not connect_task.done()
        assert cancel_socket.sent == []
        release.set()
        await asyncio.wait_for(cancel_task, timeout=3.0)
        await asyncio.wait_for(connect_task, timeout=3.0)
        await _wait_until(lambda: len(cancel_socket.sent) >= 1)
        observer_frames = observer.frames()
        progress = [
            frame for frame in observer_frames if frame.get("type") == "progress"
        ]
        assert [frame["seq"] for frame in progress] == [1, 2]
        assert [frame["progress"]["status"] for frame in progress] == [
            "running",
            "cancelled",
        ]
        turn_finished_index = next(
            index
            for index, frame in enumerate(observer_frames)
            if frame.get("type") == "turn_finished"
        )
        progress_indexes = [
            index
            for index, frame in enumerate(observer_frames)
            if frame.get("type") == "progress"
        ]
        assert max(progress_indexes) < turn_finished_index
        assert observer_frames[-1]["type"] == "status"
        assert observer_frames[-1]["status"] == "idle"
        connect_frames = cancel_socket.frames()
        assert len(connect_frames) == 1
        assert connect_frames[0]["type"] == "ready"
        assert connect_frames[0]["session"]["status"] == "idle"
    finally:
        release.set()
        for task in (cancel_task, connect_task):
            if task is not None and not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        if session_b:
            with contextlib.suppress(Exception):
                await coordinator.cancel(session_b)
        if session_a:
            with contextlib.suppress(Exception):
                await coordinator.cancel(session_a)
        for sock in (observer, cancel_socket):
            with contextlib.suppress(Exception):
                await hub.disconnect(session_b, cast(WebSocket, sock))
        await coordinator.shutdown()
        await hub.shutdown()
        await db_engine.dispose()


async def test_connect_during_queued_start_serialized(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
) -> None:
    """A connect racing queued->generating start waits for working snapshot."""
    monkeypatch.setattr(settings, "max_concurrent_turns", 1)
    app, fake, hub, coordinator, factory, db_engine = await _build_async_coordinator()
    connect_socket = FakeWebSocket()
    entered = asyncio.Event()
    release = asyncio.Event()
    connect_task: asyncio.Task[None] | None = None
    session_a = ""
    session_b = ""
    try:
        session_a = (await _create_async_session(app))["id"]
        session_b = (await _create_async_session(app))["id"]
        parsed_b = uuid.UUID(session_b)
        assert (
            await coordinator.handle_user_message(
                session_a,
                "gate-run",
                None,
            )
            is None
        )
        assert await asyncio.to_thread(fake.wait_started, "gate-run", 5.0)
        assert (
            await coordinator.handle_user_message(
                session_b,
                "gate-second",
                None,
            )
            is None
        )
        original_update = coordinator._update_session_status  # noqa: SLF001

        async def gated_update(
            session_id: str,
            status: SessionStatus,
            last_error: str | None,
        ) -> dict[str, object] | None:
            if session_id == session_b and status == SessionStatus.GENERATING:
                entered.set()
                await release.wait()
            return await original_update(session_id, status, last_error)

        monkeypatch.setattr(
            coordinator,
            "_update_session_status",
            gated_update,
        )
        fake.release("gate-run")
        await asyncio.wait_for(entered.wait(), timeout=3.0)
        connect_task = asyncio.create_task(
            hub.connect(
                session_b,
                cast(WebSocket, connect_socket),
                ready_provider=_ready_provider(parsed_b, factory),
            ),
        )
        await asyncio.sleep(0.05)
        assert not connect_task.done()
        assert connect_socket.sent == []
        release.set()
        await asyncio.wait_for(connect_task, timeout=3.0)
        await _wait_until(lambda: len(connect_socket.sent) >= 2)
        frames = connect_socket.frames()
        assert frames[0]["type"] == "ready"
        assert frames[0]["session"]["status"] == "generating"
        assert frames[1]["type"] == "progress"
        assert frames[1]["seq"] == 2
        assert frames[1]["progress"]["status"] == "running"
        assert frames[1]["progress"]["source"] == "derived"
        assert frames[1]["progress"]["stage"] == "analyzing"
        assert "Waiting" not in frames[1]["progress"]["title"]
        assert [
            frame["seq"] for frame in frames if frame.get("type") == "progress"
        ] == [
            2,
        ]
        assert await asyncio.to_thread(fake.wait_started, "gate-second", 2.0)
    finally:
        release.set()
        if connect_task is not None and not connect_task.done():
            connect_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await connect_task
        if session_b:
            with contextlib.suppress(Exception):
                await coordinator.cancel(session_b)
        if session_a:
            with contextlib.suppress(Exception):
                await coordinator.cancel(session_a)
        with contextlib.suppress(Exception):
            await hub.disconnect(session_b, cast(WebSocket, connect_socket))
        await coordinator.shutdown()
        await hub.shutdown()
        await db_engine.dispose()
