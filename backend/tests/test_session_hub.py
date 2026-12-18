"""Tests for the decoupled per-connection WebSocket hub and cross-session locks."""

import asyncio
import json
from collections.abc import Callable
from typing import Any, cast

from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.websockets import WebSocket

from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.turn_coordinator import TurnCoordinator
from atoms_backend.settings import settings
from atoms_backend.web.application import get_app
from tests.fakes import FakeEngine
from tests.ws_helpers import prepare_test_database_async


class FakeWebSocket:
    """Minimal WebSocket double with optional stalled sends."""

    def __init__(self, *, stall: bool = False) -> None:
        self.sent: list[str] = []
        self._stall = stall
        self.unblock = asyncio.Event()
        self.closed = False

    async def send_text(self, text: str) -> None:
        """Record a sent frame, optionally blocking until released."""
        if self._stall:
            await self.unblock.wait()
        self.sent.append(text)

    async def close(self) -> None:
        """Mark the fake socket closed."""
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

        # The stalled connection is timed out and removed.
        await _wait_until(lambda: hub.connection_count("session-a") == 0, timeout=1.0)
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
        async with AsyncClient(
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
                    and json.loads(raw).get("status") == "idle"
                    for raw in fast.sent
                )

            await _wait_until(b_turn_finished, timeout=2.0)
            frame_types = [json.loads(raw)["type"] for raw in fast.sent]
            assert frame_types[0] == "ready"
            assert "assistant_message" in frame_types
            assert "turn_finished" in frame_types
            stored = (await client.get(f"/api/sessions/{session_b['id']}")).json()
            assert stored["status"] == "idle"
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
