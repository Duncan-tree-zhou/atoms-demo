"""Per-session WebSocket connection registry and ordered broadcaster."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from starlette.websockets import WebSocket

from atoms_backend.services.activity_sanitize import encode_json_utf8_safe

DEFAULT_SEND_TIMEOUT_SECONDS = 5.0
DEFAULT_QUEUE_MAXSIZE = 1024


def encode_frame(frame: dict[str, Any]) -> str:
    """Encode a server frame as compact encoding-safe UTF-8 JSON text."""
    return encode_json_utf8_safe(frame)


@dataclass(slots=True)
class _FlushBarrier:
    """Queue marker resolved once every earlier frame was sent."""

    future: asyncio.Future[bool]


@dataclass(slots=True)
class _LockedSession:
    """Per-session operations performed while holding the hub ordering lock."""

    hub: "SessionHub"
    session_id: str

    async def broadcast(self, frame: dict[str, Any]) -> None:
        """Enqueue one frame to every current connection without relocking."""
        await self.hub._broadcast_locked(  # noqa: SLF001
            self.session_id,
            encode_frame(frame),
        )

    async def publish_progress(self, frame: dict[str, Any]) -> None:
        """Store the running snapshot and broadcast its frame atomically."""
        self.hub._progress_snapshots[self.session_id] = frame  # noqa: SLF001
        await self.broadcast(frame)

    async def finalize_progress(self, frame: dict[str, Any]) -> None:
        """Broadcast a terminal progress frame and remove the snapshot atomically."""
        try:
            await self.broadcast(frame)
        finally:
            self.hub._progress_snapshots.pop(self.session_id, None)  # noqa: SLF001

    def clear_progress(self) -> None:
        """Remove the active progress snapshot for this session."""
        self.hub._progress_snapshots.pop(self.session_id, None)  # noqa: SLF001

    def begin_turn(self, turn_id: str) -> None:
        """Register an active turn and its initial empty activity snapshot."""
        self.hub._active_turn_ids[self.session_id] = turn_id  # noqa: SLF001
        self.hub._activity_snapshots[self.session_id] = {  # noqa: SLF001
            "type": "activity_snapshot",
            "session_id": self.session_id,
            "turn_id": turn_id,
            "activity": [],
            "truncated": False,
        }

    def set_activity(self, snapshot: dict[str, Any]) -> None:
        """Store the active turn's retained activity snapshot."""
        self.hub._activity_snapshots[self.session_id] = snapshot  # noqa: SLF001

    def clear_activity(self) -> None:
        """Remove the active turn's activity snapshot."""
        self.hub._activity_snapshots.pop(self.session_id, None)  # noqa: SLF001

    def clear_active_turn(self) -> None:
        """Remove the active turn identifier for this session."""
        self.hub._active_turn_ids.pop(self.session_id, None)  # noqa: SLF001


@dataclass(slots=True)
class HubConnection:
    """A registered WebSocket connection with its own outgoing queue/task."""

    session_id: str
    websocket: WebSocket
    queue: asyncio.Queue[str | _FlushBarrier]
    user_id: str | None = None
    token_hash: str | None = None
    auth_version: int | None = None
    sender_task: asyncio.Task[None] | None = None
    closed: bool = False
    finalizing: bool = False
    removed: bool = False
    remove_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class SessionHub:
    """Track connected clients per session and broadcast each frame once.

    Network sends happen only in per-connection sender tasks with a bounded
    send timeout. Broadcasts take a snapshot of recipients under a short
    registry lock, then enqueue the already-encoded text once per connection
    while holding only that session's ordering lock. A stalled client can
    therefore never block another session (or another connection's) ready or
    broadcast path, and a stalled connection is removed after the timeout.

    Every removal path (queue-full, send failure/timeout, disconnect, shutdown,
    and failed setup) is serialized per connection, unregisters it, stops its
    sender task, drains pending frames, bounded-closes the WebSocket once, and
    evicts idle per-session locks.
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
        self._closing_websockets: set[WebSocket] = set()
        self._session_locks: dict[str, asyncio.Lock] = {}
        self._session_lock_users: dict[str, int] = {}
        self._registry_lock = asyncio.Lock()
        self._connecting = 0
        self._connect_idle = asyncio.Event()
        self._connect_idle.set()
        self._progress_snapshots: dict[str, dict[str, Any]] = {}
        self._activity_snapshots: dict[str, dict[str, Any]] = {}
        self._active_turn_ids: dict[str, str] = {}
        self._lock_owners: dict[str, asyncio.Task[Any]] = {}
        self._lock_depths: dict[str, int] = {}
        self._shutting_down = False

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

    @contextlib.asynccontextmanager
    async def locked(self, session_id: str) -> AsyncIterator[_LockedSession]:
        """Hold the session ordering lock and yield atomic snapshot helpers.

        Calls are reentrant for the same task so coordinator code can compose
        a session-scoped state transition with nested broadcast helpers while
        still serializing against ``connect`` and ordinary broadcasts.
        """
        task = asyncio.current_task()
        if task is not None and self._lock_owners.get(session_id) is task:
            depth = self._lock_depths.get(session_id, 1)
            self._lock_depths[session_id] = depth + 1
            try:
                yield _LockedSession(self, session_id)
            finally:
                remaining = self._lock_depths.get(session_id, depth + 1) - 1
                if remaining <= 0:
                    self._lock_depths.pop(session_id, None)
                else:
                    self._lock_depths[session_id] = remaining
            return
        try:
            async with self._session_lock_guard(session_id):
                if task is not None:
                    self._lock_owners[session_id] = task
                    self._lock_depths[session_id] = 1
                try:
                    yield _LockedSession(self, session_id)
                finally:
                    self._lock_owners.pop(session_id, None)
                    self._lock_depths.pop(session_id, None)
        finally:
            self._evict_session_lock_if_idle(session_id)

    async def _broadcast_locked(self, session_id: str, text: str) -> None:
        """Enqueue already-encoded text once per connection under the lock."""
        dead: list[HubConnection] = []
        async with self._registry_lock:
            connections = list(self._connections.get(session_id, []))
        for connection in connections:
            if connection.finalizing:
                continue
            if not self._enqueue(connection, text):
                dead.append(connection)
        for connection in dead:
            await self._remove_connection(connection)

    async def connect(  # noqa: C901, PLR0912, PLR0915
        self,
        session_id: str,
        websocket: WebSocket,
        ready_frame: dict[str, Any] | None = None,
        *,
        ready_provider: Callable[[], Awaitable[dict[str, Any]]] | None = None,
        snapshot_provider: (
            Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]]]] | None
        ) = None,
        user_id: str | None = None,
        token_hash: str | None = None,
        auth_version: int | None = None,
    ) -> None:
        """Register a connection and enqueue its ``ready`` frame first.

        The per-session lock is held while loading the ready snapshot (if a
        provider is supplied) and attaching the connection, so broadcasts for
        this session cannot slip between snapshot load and registration. Any
        failure closes the socket, cleans tracking/sender state, and evicts an
        unused per-session lock.
        """
        async with self._registry_lock:
            if self._shutting_down:
                shutting_down = True
            else:
                shutting_down = False
                self._connecting += 1
                self._connect_idle.clear()
        if shutting_down:
            await self._close_quietly(websocket)
            raise RuntimeError("SessionHub is shutting down")
        connection: HubConnection | None = None
        try:
            async with self._session_lock_guard(session_id):
                if ready_provider is not None:
                    ready = await ready_provider()
                elif ready_frame is not None:
                    ready = ready_frame
                else:
                    raise ValueError("connect requires ready_frame or ready_provider")
                snapshots: list[dict[str, Any]] = []
                progress_snapshot = self._snapshot_for_ready(session_id, ready)
                if progress_snapshot is not None:
                    snapshots.append(progress_snapshot)
                if snapshot_provider is not None:
                    snapshots.extend(await snapshot_provider(ready))
                activity_snapshot = self._activity_snapshot_for_ready(
                    session_id,
                    ready,
                    progress_snapshot,
                )
                if activity_snapshot is not None:
                    snapshots.append(activity_snapshot)
                connection = HubConnection(
                    session_id=session_id,
                    websocket=websocket,
                    queue=asyncio.Queue(maxsize=self._queue_maxsize),
                    user_id=user_id,
                    token_hash=token_hash,
                    auth_version=auth_version,
                )
                async with self._registry_lock:
                    if self._shutting_down:
                        raise RuntimeError("SessionHub is shutting down")
                    self._connections.setdefault(session_id, []).append(connection)
                    self._by_websocket[websocket] = connection
                    connection.queue.put_nowait(encode_frame(ready))
                    for snapshot in snapshots:
                        connection.queue.put_nowait(encode_frame(snapshot))
                    connection.sender_task = asyncio.create_task(
                        self._sender_loop(connection),
                        name=f"ws-sender-{session_id}",
                    )
        except BaseException:
            if connection is not None:
                with contextlib.suppress(Exception):
                    await self._remove_connection(connection)
            else:
                await self._close_quietly(websocket)
            raise
        finally:
            self._evict_session_lock_if_idle(session_id)
            async with self._registry_lock:
                self._connecting = max(0, self._connecting - 1)
                if self._connecting == 0:
                    self._connect_idle.set()

    async def clear_all_progress_snapshots(self) -> None:
        """Drop every active snapshot during shutdown/reconciliation."""
        for session_id in (
            list(self._progress_snapshots)
            + list(self._activity_snapshots)
            + list(self._active_turn_ids)
        ):
            async with self._session_lock_guard(session_id):
                self._progress_snapshots.pop(session_id, None)
                self._activity_snapshots.pop(session_id, None)
                self._active_turn_ids.pop(session_id, None)
            self._evict_session_lock_if_idle(session_id)

    def _snapshot_for_ready(
        self,
        session_id: str,
        ready: object,
    ) -> dict[str, Any] | None:
        """Return the active progress snapshot only for an active ready status."""
        if not isinstance(ready, dict) or ready.get("type") != "ready":
            return None
        session = ready.get("session")
        if not isinstance(session, dict):
            return None
        if session.get("status") not in {"queued", "generating"}:
            return None
        snapshot = self._progress_snapshots.get(session_id)
        if not isinstance(snapshot, dict):
            return None
        progress = snapshot.get("progress")
        if not isinstance(progress, dict) or progress.get("status") != "running":
            return None
        return snapshot

    def _activity_snapshot_for_ready(
        self,
        session_id: str,
        ready: object,
        progress_snapshot: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Return one connection-only activity snapshot for an active turn."""
        if not isinstance(ready, dict) or ready.get("type") != "ready":
            return None
        session = ready.get("session")
        if not isinstance(session, dict):
            return None
        if session.get("status") not in {"queued", "generating"}:
            return None
        stored = self._activity_snapshots.get(session_id)
        if isinstance(stored, dict):
            return stored
        turn_id = self._active_turn_ids.get(session_id)
        if turn_id is None and isinstance(progress_snapshot, dict):
            raw_turn_id = progress_snapshot.get("turn_id")
            if isinstance(raw_turn_id, str):
                turn_id = raw_turn_id
        if turn_id is None:
            return None
        return {
            "type": "activity_snapshot",
            "session_id": session_id,
            "turn_id": turn_id,
            "activity": [],
            "truncated": False,
        }

    async def disconnect(
        self,
        session_id: str,
        websocket: WebSocket,
        *,
        code: int | None = None,
    ) -> None:
        """Remove a disconnected connection, stop its sender, and close it."""
        connection = self._by_websocket.get(websocket)
        if connection is None or connection.session_id != session_id:
            if code is not None:
                await self._close_quietly(websocket, code=code)
            return
        await self._remove_connection(connection, close_code=code)

    async def disconnect_by_token(
        self,
        token_hash: str,
        *,
        code: int = 1008,
    ) -> int:
        """Immediately disconnect all active connections matching ``token_hash``."""
        async with self._registry_lock:
            targets = [
                conn
                for conns in self._connections.values()
                for conn in conns
                if conn.token_hash == token_hash
            ]
        for connection in targets:
            await self._remove_connection(connection, close_code=code)
        return len(targets)

    async def disconnect_by_user(
        self,
        user_id: str,
        *,
        code: int = 1008,
    ) -> int:
        """Immediately disconnect all active connections matching ``user_id``."""
        async with self._registry_lock:
            targets = [
                conn
                for conns in self._connections.values()
                for conn in conns
                if conn.user_id == user_id
            ]
        for connection in targets:
            await self._remove_connection(connection, close_code=code)
        return len(targets)

    async def disconnect_user(
        self,
        user_id: str,
        *,
        code: int = 1008,
    ) -> int:
        """Alias for :meth:`disconnect_by_user`."""
        return await self.disconnect_by_user(user_id, code=code)

    async def send_to(
        self,
        session_id: str,
        websocket: WebSocket,
        frame: dict[str, Any],
    ) -> None:
        """Queue a frame for one connection in per-session order."""
        text = encode_frame(frame)
        connection: HubConnection | None = None
        fallback_direct = False
        enqueued = False
        skipped = False
        async with self._session_lock_guard(session_id):
            async with self._registry_lock:
                candidate = self._by_websocket.get(websocket)
                if candidate is not None and candidate.session_id == session_id:
                    connection = candidate
            if connection is None:
                fallback_direct = True
            elif connection.finalizing:
                skipped = True
            else:
                enqueued = self._enqueue(connection, text)
        self._evict_session_lock_if_idle(session_id)
        if skipped:
            return
        if fallback_direct:
            if websocket in self._closing_websockets:
                return
            try:
                await asyncio.wait_for(
                    websocket.send_text(text),
                    timeout=self._send_timeout,
                )
            except Exception:
                await self._close_quietly(websocket)
            return
        if connection is not None and not enqueued:
            await self._remove_connection(connection)

    async def broadcast(self, session_id: str, frame: dict[str, Any]) -> None:
        """Send a frame exactly once to every client connected to a session."""
        text = encode_frame(frame)
        async with self._session_lock_guard(session_id):
            await self._broadcast_locked(session_id, text)
        self._evict_session_lock_if_idle(session_id)

    async def broadcast_and_close_session(
        self,
        session_id: str,
        frame: dict[str, Any],
    ) -> None:
        """Enqueue one final frame, wait until flushed, then close sockets.

        The frame is enqueued once per connection and marked ``finalizing`` so
        no later broadcast or direct send can add frames after it. A queue
        barrier resolves only after the sender task has awaited
        ``send_text`` for every earlier frame, so the WebSocket is closed only
        after the final frame was handed to the transport (no close-race loss).
        """
        text = encode_frame(frame)
        dead: list[HubConnection] = []
        marked: list[HubConnection] = []
        waiters: list[asyncio.Future[bool]] = []
        async with self._session_lock_guard(session_id):
            async with self._registry_lock:
                connections = list(self._connections.get(session_id, []))
            for connection in connections:
                if connection.finalizing:
                    continue
                if connection.closed or not self._enqueue(connection, text):
                    dead.append(connection)
                    continue
                future: asyncio.Future[bool] = (
                    asyncio.get_running_loop().create_future()
                )
                try:
                    connection.queue.put_nowait(_FlushBarrier(future))
                except asyncio.QueueFull:
                    connection.closed = True
                    dead.append(connection)
                    continue
                connection.finalizing = True
                marked.append(connection)
                waiters.append(future)
            self._progress_snapshots.pop(session_id, None)
            self._activity_snapshots.pop(session_id, None)
            self._active_turn_ids.pop(session_id, None)
        try:
            for connection in dead:
                await self._remove_connection(connection)
            if waiters:
                await self._wait_for_flushes(waiters)
        finally:
            for connection in marked:
                await self._remove_connection(connection)
            self._evict_session_lock_if_idle(session_id)

    async def _wait_for_flushes(
        self,
        waiters: list[asyncio.Future[bool]],
    ) -> None:
        """Wait for sender flush barriers with a bounded deadline."""
        try:
            _, pending = await asyncio.wait(
                waiters,
                timeout=self._send_timeout + 1.0,
            )
        except asyncio.CancelledError:
            for waiter in waiters:
                if not waiter.done():
                    waiter.cancel()
            raise
        for waiter in pending:
            waiter.cancel()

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
                item = await connection.queue.get()
                if isinstance(item, _FlushBarrier):
                    if not item.future.done():
                        item.future.set_result(True)
                    continue
                if connection.closed:
                    await self._remove_connection(connection)
                    return
                try:
                    await asyncio.wait_for(
                        connection.websocket.send_text(item),
                        timeout=self._send_timeout,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception:
                    await self._remove_connection(connection)
                    return
        except asyncio.CancelledError:
            raise

    async def _remove_connection(
        self,
        connection: HubConnection,
        *,
        close_code: int | None = None,
    ) -> None:
        """Unregister, stop sender, drain queue, and bounded-close the socket."""
        async with connection.remove_lock:
            if connection.removed:
                return
            connection.closed = True
            self._closing_websockets.add(connection.websocket)
            try:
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
                if (
                    task is not None
                    and not task.done()
                    and task is not asyncio.current_task()
                ):
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
                while not connection.queue.empty():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        item = connection.queue.get_nowait()
                        if isinstance(item, _FlushBarrier) and not item.future.done():
                            item.future.set_result(False)
                self._evict_session_lock_if_idle(connection.session_id)
                await self._close_quietly(connection.websocket, code=close_code)
            finally:
                self._closing_websockets.discard(connection.websocket)
                connection.removed = True

    async def shutdown(self) -> None:
        """Deterministically cancel sender tasks and close all connections."""
        async with self._registry_lock:
            self._shutting_down = True
        while True:
            async with self._registry_lock:
                if self._connecting == 0:
                    break
            await self._connect_idle.wait()
        async with self._registry_lock:
            connections = [
                connection
                for session_connections in self._connections.values()
                for connection in session_connections
            ]
        for connection in connections:
            await self._remove_connection(connection)
        async with self._registry_lock:
            self._connections.clear()
            self._by_websocket.clear()
            self._progress_snapshots.clear()
            self._activity_snapshots.clear()
            self._active_turn_ids.clear()
            self._lock_owners.clear()
            self._lock_depths.clear()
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
    async def _close_quietly(
        websocket: WebSocket,
        *,
        code: int | None = None,
    ) -> None:
        """Idempotent best-effort bounded close for a closing connection."""
        with contextlib.suppress(Exception):
            if code is not None:
                await asyncio.wait_for(websocket.close(code=code), timeout=1.0)
            else:
                await asyncio.wait_for(websocket.close(), timeout=1.0)
