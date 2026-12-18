"""Per-session WebSocket connection registry and ordered broadcaster."""

import asyncio
import json
from typing import Any

from starlette.websockets import WebSocket


def encode_frame(frame: dict[str, Any]) -> str:
    """Encode a server frame as compact UTF-8 JSON text."""
    return json.dumps(frame, ensure_ascii=False, separators=(",", ":"))


class SessionHub:
    """Track connected clients per session and broadcast each frame once."""

    def __init__(self) -> None:
        self._connections: dict[str, list[WebSocket]] = {}
        self._lock = asyncio.Lock()

    async def connect(
        self,
        session_id: str,
        websocket: WebSocket,
        ready_frame: dict[str, Any],
    ) -> None:
        """Register a connection and send its ``ready`` frame in order."""
        async with self._lock:
            self._connections.setdefault(session_id, []).append(websocket)
            try:
                await websocket.send_text(encode_frame(ready_frame))
            except Exception:
                self._remove_locked(session_id, websocket)
                raise

    async def disconnect(self, session_id: str, websocket: WebSocket) -> None:
        """Remove a disconnected connection."""
        async with self._lock:
            self._remove_locked(session_id, websocket)

    async def send_to(
        self,
        session_id: str,
        websocket: WebSocket,
        frame: dict[str, Any],
    ) -> None:
        """Send a frame to one connection while serializing sends."""
        text = encode_frame(frame)
        async with self._lock:
            try:
                await websocket.send_text(text)
            except Exception:
                self._remove_locked(session_id, websocket)

    async def broadcast(self, session_id: str, frame: dict[str, Any]) -> None:
        """Send a frame exactly once to every client connected to a session."""
        text = encode_frame(frame)
        async with self._lock:
            for websocket in list(self._connections.get(session_id, [])):
                try:
                    await websocket.send_text(text)
                except Exception:
                    self._remove_locked(session_id, websocket)

    def connection_count(self, session_id: str) -> int:
        """Return the number of registered connections for a session."""
        return len(self._connections.get(session_id, []))

    def _remove_locked(self, session_id: str, websocket: WebSocket) -> None:
        """Remove a connection while the hub lock is held."""
        connections = self._connections.get(session_id)
        if connections is None:
            return
        if websocket in connections:
            connections.remove(websocket)
        if not connections:
            self._connections.pop(session_id, None)
