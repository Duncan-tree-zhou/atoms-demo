"""Tests for the decoupled per-connection WebSocket hub and cross-session locks."""

import asyncio
import json
from collections.abc import Callable
from typing import Any, cast

import pytest
from httpx import ASGITransport
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.websockets import WebSocket, WebSocketDisconnect

from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.turn_coordinator import TurnCoordinator
from atoms_backend.settings import settings
from atoms_backend.web.application import get_app
from tests.auth_helpers import authenticated_async_client, authenticated_test_client
from tests.fakes import FakeEngine
from tests.ws_helpers import (
    create_ws_session,
    make_ws_app,
    prepare_test_database,
    prepare_test_database_async,
)


class FakeWebSocket:
    """Minimal WebSocket double with optional stalled sends."""

    def __init__(self, *, stall: bool = False, fail_send: bool = False) -> None:
        self.sent: list[str] = []
        self._stall = stall
        self._fail_send = fail_send
        self.unblock = asyncio.Event()
        self.send_started = asyncio.Event()
        self.closed = False
        self.close_calls = 0

    async def send_text(self, text: str) -> None:
        """Record a sent frame, optionally blocking or failing."""
        self.send_started.set()
        if self._fail_send:
            raise RuntimeError("fake websocket send failure")
        if self._stall:
            await self.unblock.wait()
        self.sent.append(text)

    async def close(self) -> None:
        """Mark the fake socket closed and count close attempts."""
        self.close_calls += 1
        self.closed = True


async def _wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    """Poll a synchronous predicate on the event loop."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.01)


async def test_hub_stalled_client_does_not_block_other_session() -> None:
    """A stalled send on session A cannot block ready/broadcast for session B."""
    hub = SessionHub(send_timeout=0.05, queue_maxsize=8)
    stalled = FakeWebSocket(stall=True)
    fast = FakeWebSocket()
    try:
        await asyncio.wait_for(
            hub.connect(
                "session-a",
                cast(WebSocket, stalled),
                {"type": "ready", "session": {"id": "session-a"}},
            ),
            timeout=0.3,
        )
        await asyncio.wait_for(
            hub.connect(
                "session-b",
                cast(WebSocket, fast),
                {"type": "ready", "session": {"id": "session-b"}},
            ),
            timeout=0.3,
        )
        await _wait_until(lambda: len(fast.sent) == 1)
        assert json.loads(fast.sent[0])["type"] == "ready"

        await asyncio.wait_for(
            hub.broadcast(
                "session-a",
                {"type": "status", "session_id": "session-a", "status": "generating"},
            ),
            timeout=0.2,
        )
        await asyncio.wait_for(
            hub.broadcast(
                "session-b",
                {"type": "status", "session_id": "session-b", "status": "generating"},
            ),
            timeout=0.2,
        )
        await _wait_until(lambda: len(fast.sent) == 2)
        assert [json.loads(raw)["type"] for raw in fast.sent] == ["ready", "status"]
        assert stalled.sent == []

        # The stalled connection is timed out, removed, and closed.
        await _wait_until(lambda: hub.connection_count("session-a") == 0, timeout=1.0)
        assert stalled.closed
        assert stalled.close_calls == 1
        assert hub.connection_count("session-b") == 1
    finally:
        stalled.unblock.set()
        await hub.disconnect("session-a", cast(WebSocket, stalled))
        await hub.disconnect("session-b", cast(WebSocket, fast))


async def test_hub_broadcasts_once_per_connection() -> None:
    """Each connection receives exactly one copy of a broadcast frame."""
    hub = SessionHub()
    first = FakeWebSocket()
    second = FakeWebSocket()
    try:
        for ws in (first, second):
            await hub.connect(
                "session-1",
                cast(WebSocket, ws),
                {"type": "ready", "session": {"id": "session-1"}},
            )
        await _wait_until(lambda: len(first.sent) == 1 and len(second.sent) == 1)
        await hub.broadcast(
            "session-1",
            {"type": "status", "session_id": "session-1", "status": "idle"},
        )
        await _wait_until(lambda: len(first.sent) == 2 and len(second.sent) == 2)
        assert first.sent[1] == second.sent[1]
        assert json.loads(first.sent[1])["type"] == "status"
        assert hub.connection_count("session-1") == 2
    finally:
        await hub.disconnect("session-1", cast(WebSocket, first))
        await hub.disconnect("session-1", cast(WebSocket, second))


async def test_hub_ready_provider_ordering_does_not_miss_broadcasts() -> None:
    """Connect snapshots under the session lock and receives later broadcasts."""
    hub = SessionHub()
    ws = FakeWebSocket()
    provider_entered = asyncio.Event()
    release_provider = asyncio.Event()

    async def ready_provider() -> dict[str, Any]:
        provider_entered.set()
        await release_provider.wait()
        return {"type": "ready", "session": {"id": "session-x"}}

    other = FakeWebSocket()
    try:
        connect_task = asyncio.create_task(
            hub.connect(
                "session-x",
                cast(WebSocket, ws),
                ready_provider=ready_provider,
            ),
        )
        await asyncio.wait_for(provider_entered.wait(), timeout=0.5)

        # Another session must not be blocked while X is loading its snapshot.
        await asyncio.wait_for(
            hub.connect(
                "session-y",
                cast(WebSocket, other),
                {"type": "ready", "session": {"id": "session-y"}},
            ),
            timeout=0.3,
        )
        await _wait_until(lambda: len(other.sent) == 1)

        broadcast_task = asyncio.create_task(
            hub.broadcast(
                "session-x",
                {"type": "status", "session_id": "session-x", "status": "generating"},
            ),
        )
        await asyncio.sleep(0.05)
        assert ws.sent == []
        assert not broadcast_task.done()

        release_provider.set()
        await asyncio.wait_for(
            asyncio.gather(connect_task, broadcast_task),
            timeout=1.0,
        )
        await _wait_until(lambda: len(ws.sent) == 2)
        assert json.loads(ws.sent[0])["type"] == "ready"
        assert json.loads(ws.sent[1]) == {
            "type": "status",
            "session_id": "session-x",
            "status": "generating",
        }
        assert hub.connection_count("session-x") == 1
    finally:
        release_provider.set()
        await hub.disconnect("session-x", cast(WebSocket, ws))
        await hub.disconnect("session-y", cast(WebSocket, other))


async def test_stalled_client_does_not_block_other_session_turns() -> None:
    """Session B turn handling/ready/broadcast proceeds while A is stalled."""
    await prepare_test_database_async()
    app = get_app()
    fake = FakeEngine()
    db_engine = create_async_engine(str(settings.db_url))
    app.state.db_session_factory = async_sessionmaker(
        db_engine,
        expire_on_commit=False,
    )
    hub = SessionHub(send_timeout=0.05)
    coordinator = TurnCoordinator(
        hub=hub,
        workspace_service=app.state.workspace_service,
        get_engine=lambda: fake,
        get_session_factory=lambda: app.state.db_session_factory,
    )
    stalled = FakeWebSocket(stall=True)
    fast = FakeWebSocket()
    session_a: dict[str, Any] = {}
    session_b: dict[str, Any] = {}
    try:
        async with authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            session_a = (await client.post("/api/sessions", json={})).json()
            session_b = (await client.post("/api/sessions", json={})).json()
            await asyncio.wait_for(
                hub.connect(
                    session_a["id"],
                    cast(WebSocket, stalled),
                    {"type": "ready", "session": session_a},
                ),
                timeout=0.3,
            )
            await asyncio.wait_for(
                hub.connect(
                    session_b["id"],
                    cast(WebSocket, fast),
                    {"type": "ready", "session": session_b},
                ),
                timeout=0.3,
            )
            await _wait_until(lambda: len(fast.sent) == 1)
            await asyncio.wait_for(
                hub.broadcast(
                    session_a["id"],
                    {
                        "type": "status",
                        "session_id": session_a["id"],
                        "status": "generating",
                    },
                ),
                timeout=0.2,
            )
            rejection = await asyncio.wait_for(
                coordinator.handle_user_message(session_b["id"], "hello", None),
                timeout=0.5,
            )
            assert rejection is None

            def b_turn_finished() -> bool:
                return any(
                    json.loads(raw).get("type") == "status"
                    and json.loads(raw).get("status") == "awaiting_plan"
                    for raw in fast.sent
                )

            await _wait_until(b_turn_finished, timeout=2.0)
            frame_types = [json.loads(raw)["type"] for raw in fast.sent]
            assert frame_types[0] == "ready"
            assert "assistant_message" in frame_types
            assert "turn_finished" in frame_types
            stored = (await client.get(f"/api/sessions/{session_b['id']}")).json()
            assert stored["status"] == "awaiting_plan"
            messages = (
                await client.get(f"/api/sessions/{session_b['id']}/messages")
            ).json()["messages"]
            assert [message["role"] for message in messages] == ["user", "assistant"]
            await _wait_until(
                lambda: hub.connection_count(session_a["id"]) == 0,
                timeout=1.0,
            )
    finally:
        stalled.unblock.set()
        if session_a:
            await hub.disconnect(session_a["id"], cast(WebSocket, stalled))
        if session_b:
            await hub.disconnect(session_b["id"], cast(WebSocket, fast))
        await coordinator.shutdown()
        await db_engine.dispose()


async def test_hub_queue_full_evicts_unhealthy_connection() -> None:
    """A full outgoing queue evicts the connection instead of blocking senders."""
    hub = SessionHub(queue_maxsize=1)
    ws = FakeWebSocket(stall=True)
    try:
        await hub.connect(
            "session-full",
            cast(WebSocket, ws),
            {"type": "ready", "session": {"id": "session-full"}},
        )
        await asyncio.wait_for(ws.send_started.wait(), timeout=0.5)
        sender_task = hub._by_websocket[cast(WebSocket, ws)].sender_task  # noqa: SLF001
        await hub.broadcast(
            "session-full",
            {"type": "assistant_delta", "turn_id": "t", "text": "one"},
        )
        await hub.broadcast(
            "session-full",
            {"type": "assistant_delta", "turn_id": "t", "text": "two"},
        )
        assert hub.connection_count("session-full") == 0
        assert hub._connections == {}  # noqa: SLF001
        assert hub._by_websocket == {}  # noqa: SLF001
        assert hub._session_locks == {}  # noqa: SLF001
        assert ws.closed
        assert ws.close_calls == 1
        assert sender_task is not None and sender_task.done()

        # Shutdown after eviction must not double-close the removed socket.
        await hub.shutdown()
        assert ws.close_calls == 1
    finally:
        ws.unblock.set()
        await hub.disconnect("session-full", cast(WebSocket, ws))


async def test_hub_shutdown_cancels_senders_and_closes_connections() -> None:
    """Shutdown deterministically cancels sender tasks, closes sockets, clears locks."""
    hub = SessionHub(send_timeout=5.0)
    stalled = FakeWebSocket(stall=True)
    fast = FakeWebSocket()
    try:
        await hub.connect(
            "shutdown-a",
            cast(WebSocket, stalled),
            {"type": "ready", "session": {"id": "shutdown-a"}},
        )
        await hub.connect(
            "shutdown-b",
            cast(WebSocket, fast),
            {"type": "ready", "session": {"id": "shutdown-b"}},
        )
        await _wait_until(lambda: len(fast.sent) == 1)
        await asyncio.wait_for(stalled.send_started.wait(), timeout=0.5)
        stalled_conn = hub._by_websocket[cast(WebSocket, stalled)]  # noqa: SLF001
        fast_conn = hub._by_websocket[cast(WebSocket, fast)]  # noqa: SLF001
        sender_tasks = [stalled_conn.sender_task, fast_conn.sender_task]

        await asyncio.wait_for(hub.shutdown(), timeout=1.0)

        assert hub.connection_count("shutdown-a") == 0
        assert hub.connection_count("shutdown-b") == 0
        assert hub._connections == {}  # noqa: SLF001
        assert hub._by_websocket == {}  # noqa: SLF001
        assert hub._session_locks == {}  # noqa: SLF001
        assert stalled.closed
        assert fast.closed
        assert all(task is not None and task.done() for task in sender_tasks)
    finally:
        stalled.unblock.set()
        await hub.shutdown()


async def test_hub_and_coordinator_evict_idle_session_locks() -> None:
    """Idle per-session lock entries do not accumulate across sessions."""
    await prepare_test_database_async()
    app = get_app()
    fake = FakeEngine()
    db_engine = create_async_engine(str(settings.db_url))
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    app.state.db_session_factory = factory
    hub = SessionHub(send_timeout=0.05)
    coordinator = TurnCoordinator(
        hub=hub,
        workspace_service=app.state.workspace_service,
        get_engine=lambda: fake,
        get_session_factory=lambda: factory,
    )
    session: dict[str, Any] = {}
    try:
        async with authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            session = (await client.post("/api/sessions", json={})).json()
        assert (
            await coordinator.handle_user_message(session["id"], "hello", None) is None
        )
        await _wait_until(
            lambda: (
                not coordinator._active  # noqa: SLF001
                and not coordinator._session_locks  # noqa: SLF001
                and not hub._session_locks  # noqa: SLF001
            ),
            timeout=2.0,
        )
        assert coordinator._session_locks == {}  # noqa: SLF001
        assert hub._session_locks == {}  # noqa: SLF001
        assert (
            await coordinator.handle_user_message(session["id"], "hello", None) is None
        )
        await _wait_until(
            lambda: (
                not coordinator._active  # noqa: SLF001
                and not coordinator._session_locks  # noqa: SLF001
            ),
            timeout=2.0,
        )
    finally:
        await coordinator.shutdown()
        await db_engine.dispose()


async def _connect_ready(
    hub: SessionHub,
    session_id: str,
    ws: FakeWebSocket,
) -> None:
    """Connect a fake socket and wait until its ready frame is delivered."""
    await hub.connect(
        session_id,
        cast(WebSocket, ws),
        {"type": "ready", "session": {"id": session_id}},
    )
    await _wait_until(lambda: len(ws.sent) == 1)


async def test_hub_send_to_queue_full_evicts_and_closes_connection() -> None:
    """send_to queue overflow evicts, closes once, and clears state."""
    hub = SessionHub(queue_maxsize=1)
    ws = FakeWebSocket(stall=True)
    try:
        await hub.connect(
            "send-full",
            cast(WebSocket, ws),
            {"type": "ready", "session": {"id": "send-full"}},
        )
        await asyncio.wait_for(ws.send_started.wait(), timeout=0.5)
        sender_task = hub._by_websocket[cast(WebSocket, ws)].sender_task  # noqa: SLF001
        await hub.send_to(
            "send-full",
            cast(WebSocket, ws),
            {"type": "status", "session_id": "send-full", "status": "idle"},
        )
        await hub.send_to(
            "send-full",
            cast(WebSocket, ws),
            {"type": "trace", "text": "overflow"},
        )
        assert hub.connection_count("send-full") == 0
        assert hub._connections == {}  # noqa: SLF001
        assert hub._by_websocket == {}  # noqa: SLF001
        assert hub._session_locks == {}  # noqa: SLF001
        assert ws.closed
        assert ws.close_calls == 1
        assert sender_task is not None and sender_task.done()
    finally:
        ws.unblock.set()
        await hub.shutdown()


async def test_hub_sender_failure_closes_and_removes_connection() -> None:
    """A send exception evicts the connection, closes it, and clears locks."""
    hub = SessionHub()
    ws = FakeWebSocket(fail_send=True)
    await hub.connect(
        "send-error",
        cast(WebSocket, ws),
        {"type": "ready", "session": {"id": "send-error"}},
    )
    await _wait_until(lambda: hub.connection_count("send-error") == 0)
    assert ws.closed
    assert ws.close_calls == 1
    assert hub._connections == {}  # noqa: SLF001
    assert hub._by_websocket == {}  # noqa: SLF001
    assert hub._session_locks == {}  # noqa: SLF001


async def test_hub_failed_connect_closes_socket_and_evicts_lock() -> None:
    """ready_provider failure closes the socket and leaks no session lock."""
    hub = SessionHub()
    ws = FakeWebSocket()

    async def failing_provider() -> dict[str, Any]:
        raise RuntimeError("ready provider failed")

    with pytest.raises(RuntimeError, match="ready provider failed"):
        await hub.connect(
            "connect-fail",
            cast(WebSocket, ws),
            ready_provider=failing_provider,
        )
    assert ws.closed
    assert ws.close_calls == 1
    assert hub.connection_count("connect-fail") == 0
    assert hub._connections == {}  # noqa: SLF001
    assert hub._by_websocket == {}  # noqa: SLF001
    assert hub._session_locks == {}  # noqa: SLF001
    assert hub._session_lock_users == {}  # noqa: SLF001


async def test_hub_ready_enqueue_failure_closes_socket_and_evicts_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ready-enqueue failure unregisters the connection, closes it, leaks no lock."""
    hub = SessionHub()
    ws = FakeWebSocket()

    def failing_put_nowait(_queue: asyncio.Queue[str], _item: str) -> None:
        raise asyncio.QueueFull

    monkeypatch.setattr(asyncio.Queue, "put_nowait", failing_put_nowait)
    with pytest.raises(asyncio.QueueFull):
        await hub.connect(
            "ready-fail",
            cast(WebSocket, ws),
            {"type": "ready", "session": {"id": "ready-fail"}},
        )
    assert ws.closed
    assert ws.close_calls == 1
    assert hub.connection_count("ready-fail") == 0
    assert hub._connections == {}  # noqa: SLF001
    assert hub._by_websocket == {}  # noqa: SLF001
    assert hub._session_locks == {}  # noqa: SLF001
    assert hub._session_lock_users == {}  # noqa: SLF001


async def test_hub_connect_after_shutdown_closes_socket_and_evicts_lock() -> None:
    """Connecting after shutdown is refused, closing the socket and leaking no lock."""
    hub = SessionHub()
    await hub.shutdown()
    ws = FakeWebSocket()
    with pytest.raises(RuntimeError, match="shutting down"):
        await hub.connect(
            "after-shutdown",
            cast(WebSocket, ws),
            {"type": "ready", "session": {"id": "after-shutdown"}},
        )
    assert ws.closed
    assert ws.close_calls == 1
    assert hub._connections == {}  # noqa: SLF001
    assert hub._session_locks == {}  # noqa: SLF001


async def test_hub_concurrent_queue_full_and_shutdown_closes_once() -> None:
    """Concurrent overflow eviction and shutdown close the socket exactly once."""
    hub = SessionHub(queue_maxsize=1)
    ws = FakeWebSocket(stall=True)
    try:
        await hub.connect(
            "race-full",
            cast(WebSocket, ws),
            {"type": "ready", "session": {"id": "race-full"}},
        )
        await asyncio.wait_for(ws.send_started.wait(), timeout=0.5)
        await hub.broadcast(
            "race-full",
            {"type": "assistant_delta", "turn_id": "t", "text": "one"},
        )
        await asyncio.gather(
            hub.broadcast(
                "race-full",
                {"type": "assistant_delta", "turn_id": "t", "text": "two"},
            ),
            hub.shutdown(),
        )
        assert hub.connection_count("race-full") == 0
        assert hub._connections == {}  # noqa: SLF001
        assert hub._by_websocket == {}  # noqa: SLF001
        assert hub._session_locks == {}  # noqa: SLF001
        assert ws.closed
        assert ws.close_calls == 1
    finally:
        ws.unblock.set()
        await hub.shutdown()


async def test_hub_disconnect_closes_socket_idempotently() -> None:
    """Disconnect closes the socket once and repeated disconnect is a no-op."""
    hub = SessionHub()
    ws = FakeWebSocket()
    await _connect_ready(hub, "disconnect-close", ws)
    await hub.disconnect("disconnect-close", cast(WebSocket, ws))
    assert ws.closed
    assert ws.close_calls == 1
    assert hub._connections == {}  # noqa: SLF001
    assert hub._session_locks == {}  # noqa: SLF001
    await hub.disconnect("disconnect-close", cast(WebSocket, ws))
    assert ws.close_calls == 1


async def test_hub_shutdown_waits_for_inflight_connect_and_closes_socket() -> None:
    """Shutdown waits for a slow ready_provider connect, then closes its socket."""
    hub = SessionHub()
    ws = FakeWebSocket()
    provider_entered = asyncio.Event()
    release_provider = asyncio.Event()

    async def slow_provider() -> dict[str, Any]:
        provider_entered.set()
        await release_provider.wait()
        return {"type": "ready", "session": {"id": "connect-race"}}

    connect_task = asyncio.create_task(
        hub.connect(
            "connect-race",
            cast(WebSocket, ws),
            ready_provider=slow_provider,
        ),
    )
    await asyncio.wait_for(provider_entered.wait(), timeout=0.5)
    shutdown_task = asyncio.create_task(hub.shutdown())
    await asyncio.sleep(0.05)
    assert not shutdown_task.done()
    assert not connect_task.done()

    release_provider.set()
    results = await asyncio.wait_for(
        asyncio.gather(connect_task, shutdown_task, return_exceptions=True),
        timeout=2.0,
    )
    assert isinstance(results[0], RuntimeError)
    assert results[1] is None
    assert ws.closed
    assert ws.close_calls == 1
    assert hub.connection_count("connect-race") == 0
    assert hub._connections == {}  # noqa: SLF001
    assert hub._by_websocket == {}  # noqa: SLF001
    assert hub._session_locks == {}  # noqa: SLF001
    assert hub._connecting == 0  # noqa: SLF001


async def test_hub_send_to_fallback_failure_closes_socket() -> None:
    """A direct fallback error for an unregistered socket closes it quietly."""
    hub = SessionHub()
    ws = FakeWebSocket(fail_send=True)
    await hub.send_to(
        "fallback-error",
        cast(WebSocket, ws),
        {"type": "error", "code": "internal_error", "message": "failure"},
    )
    assert ws.closed
    assert ws.close_calls == 1
    assert hub._connections == {}  # noqa: SLF001
    assert hub._session_locks == {}  # noqa: SLF001
    assert hub._session_lock_users == {}  # noqa: SLF001


def test_ws_handler_exits_cleanly_when_hub_closes_connection() -> None:
    """Closing an evicted socket wakes the real WS receive loop and cleans up."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        session_id = session["id"]
        with client.websocket_connect(f"/api/sessions/{session_id}/ws") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready"
            hub = app.state.session_hub
            connection = hub._connections[session_id][0]  # noqa: SLF001
            assert client.portal is not None
            client.portal.call(
                hub._remove_connection,  # noqa: SLF001
                connection,
            )
            assert connection.closed
            assert hub.connection_count(session_id) == 0
            with pytest.raises(WebSocketDisconnect):
                ws.receive_json()
        assert hub.connection_count(session_id) == 0
        assert hub._by_websocket == {}  # noqa: SLF001
        assert hub._session_locks == {}  # noqa: SLF001
