"""Per-session WebSocket connection registry and ordered broadcaster."""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from starlette.websockets import WebSocket

DEFAULT_SEND_TIMEOUT_SECONDS = 5.0
DEFAULT_QUEUE_MAXSIZE = 1024


def encode_frame(frame: dict[str, Any]) -> str:
    """Encode a server frame as compact UTF-8 JSON text."""
    return json.dumps(frame, ensure_ascii=False, separators=(",", ":"))


@dataclass(slots=True)
class HubConnection:
    """A registered WebSocket connection with its own outgoing queue/task."""

    session_id: str
    websocket: WebSocket
    queue: asyncio.Queue[str]
    sender_task: asyncio.Task[None] | None = None
    closed: bool = False


class SessionHub:
    """Track connected clients per session and broadcast each frame once.

    Network sends happen only in per-connection sender tasks with a bounded
    send timeout. Broadcasts take a snapshot of recipients under a short
    registry lock, then enqueue the already-encoded text once per connection
    while holding only that session's ordering lock. A stalled client can
    therefore never block another session (or another connection's) ready or
    broadcast path, and a stalled connection is removed after the timeout.
    """

    def __init__(
        self,
        *,
        send_timeout: float = DEFAULT_SEND_TIMEOUT_SECONDS,
        queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE,
    ) -> None:
        self._send_timeout = send_timeout
        self._queue_maxsize = queue_maxsize
        self._connections: dict[str, list[HubConnection]] = {}
        self._by_websocket: dict[WebSocket, HubConnection] = {}
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._session_lock_users: dict[str, int] = {}
        self._registry_lock = asyncio.Lock()

    @contextlib.asynccontextmanager
    async def _session_lock_guard(
        self,
        session_id: str,
    ) -> AsyncIterator[asyncio.Lock]:
        """Hold a per-session ordering lock and track all waiters/users."""
        lock = self._session_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._session_locks[session_id] = lock
        self._session_lock_users[session_id] = (
            self._session_lock_users.get(session_id, 0) + 1
        )
        try:
            async with lock:
                yield lock
        finally:
            remaining = self._session_lock_users.get(session_id, 1) - 1
            if remaining <= 0:
                self._session_lock_users.pop(session_id, None)
            else:
                self._session_lock_users[session_id] = remaining

    def _evict_session_lock_if_idle(self, session_id: str) -> None:
        """Drop an unused per-session lock once its session has no clients."""
        if self._session_lock_users.get(session_id, 0) > 0:
            return
        if self._connections.get(session_id):
            return
        lock = self._session_locks.get(session_id)
        if lock is not None and not lock.locked():
            self._session_locks.pop(session_id, None)

    async def connect(
        self,
        session_id: str,
        websocket: WebSocket,
        ready_frame: dict[str, Any] | None = None,
        *,
        ready_provider: Callable[[], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        """Register a connection and enqueue its ``ready`` frame first.

        The per-session lock is held while loading the ready snapshot (if a
        provider is supplied) and attaching the connection, so broadcasts for
        this session cannot slip between snapshot load and registration.
        """
        async with self._session_lock_guard(session_id):
            if ready_provider is not None:
                ready = await ready_provider()
            elif ready_frame is not None:
                ready = ready_frame
            else:
                raise ValueError("connect requires ready_frame or ready_provider")
            connection = HubConnection(
                session_id=session_id,
                websocket=websocket,
                queue=asyncio.Queue(maxsize=self._queue_maxsize),
            )
            async with self._registry_lock:
                self._connections.setdefault(session_id, []).append(connection)
                self._by_websocket[websocket] = connection
            connection.queue.put_nowait(encode_frame(ready))
            connection.sender_task = asyncio.create_task(
                self._sender_loop(connection),
                name=f"ws-sender-{session_id}",
            )

    async def disconnect(self, session_id: str, websocket: WebSocket) -> None:
        """Remove a disconnected connection and cancel its sender task."""
        connection = self._by_websocket.get(websocket)
        if connection is None or connection.session_id != session_id:
            return
        await self._remove_connection(connection)

    async def send_to(
        self,
        session_id: str,
        websocket: WebSocket,
        frame: dict[str, Any],
    ) -> None:
        """Queue a frame for one connection in per-session order."""
        text = encode_frame(frame)
        connection: HubConnection | None = None
        async with self._session_lock_guard(session_id):
            async with self._registry_lock:
                candidate = self._by_websocket.get(websocket)
                if candidate is not None and candidate.session_id == session_id:
                    connection = candidate
            if connection is None:
                fallback_direct = True
            else:
                fallback_direct = False
                enqueued = self._enqueue(connection, text)
        self._evict_session_lock_if_idle(session_id)
        if fallback_direct:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    websocket.send_text(text),
                    timeout=self._send_timeout,
                )
            return
        if connection is not None and not enqueued:
            await self._remove_connection(connection)

    async def broadcast(self, session_id: str, frame: dict[str, Any]) -> None:
        """Send a frame exactly once to every client connected to a session."""
        text = encode_frame(frame)
        dead: list[HubConnection] = []
        async with self._session_lock_guard(session_id):
            async with self._registry_lock:
                connections = list(self._connections.get(session_id, []))
            for connection in connections:
                if not self._enqueue(connection, text):
                    dead.append(connection)
        for connection in dead:
            await self._remove_connection(connection)
        self._evict_session_lock_if_idle(session_id)

    def connection_count(self, session_id: str) -> int:
        """Return the number of registered connections for a session."""
        return len(self._connections.get(session_id, []))

    @staticmethod
    def _enqueue(connection: HubConnection, text: str) -> bool:
        """Enqueue one frame without blocking; return False if unhealthy."""
        if connection.closed:
            return False
        try:
            connection.queue.put_nowait(text)
        except asyncio.QueueFull:
            connection.closed = True
            return False
        return True

    async def _sender_loop(self, connection: HubConnection) -> None:
        """Deliver queued frames serially with a per-frame send timeout."""
        try:
            while True:
                text = await connection.queue.get()
                if connection.closed:
                    return
                try:
                    await asyncio.wait_for(
                        connection.websocket.send_text(text),
                        timeout=self._send_timeout,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    await self._remove_connection(connection)
                    await self._close_quietly(connection.websocket)
                    return
        except asyncio.CancelledError:
            raise

    async def _remove_connection(self, connection: HubConnection) -> None:
        """Unregister a connection and stop its sender task."""
        connection.closed = True
        async with self._registry_lock:
            current = self._by_websocket.get(connection.websocket)
            if current is connection:
                self._by_websocket.pop(connection.websocket, None)
            connections = self._connections.get(connection.session_id)
            if connections is not None:
                with contextlib.suppress(ValueError):
                    connections.remove(connection)
                if not connections:
                    self._connections.pop(connection.session_id, None)
        task = connection.sender_task
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        while not connection.queue.empty():
            with contextlib.suppress(asyncio.QueueEmpty):
                connection.queue.get_nowait()
        self._evict_session_lock_if_idle(connection.session_id)

    async def shutdown(self) -> None:
        """Deterministically cancel sender tasks and close all connections."""
        async with self._registry_lock:
            connections = [
                connection
                for session_connections in self._connections.values()
                for connection in session_connections
            ]
        for connection in connections:
            await self._remove_connection(connection)
            await self._close_quietly(connection.websocket)
        async with self._registry_lock:
            self._connections.clear()
            self._by_websocket.clear()
            for session_id, lock in list(self._session_locks.items()):
                if (
                    self._session_lock_users.get(session_id, 0) == 0
                    and not lock.locked()
                ):
                    self._session_locks.pop(session_id, None)
            for session_id in list(self._session_lock_users):
                if self._session_lock_users.get(session_id, 0) <= 0:
                    self._session_lock_users.pop(session_id, None)

    @staticmethod
    async def _close_quietly(websocket: WebSocket) -> None:
        """Best-effort bounded close for a failed connection."""
        with contextlib.suppress(Exception):
            await asyncio.wait_for(websocket.close(), timeout=1.0)
