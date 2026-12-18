"""Helpers for real-database WebSocket and turn tests."""

import asyncio
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from atoms_backend.db.meta import meta
from atoms_backend.db.models import load_all_models
from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.settings import settings
from atoms_backend.web.application import get_app
from tests.fakes import FakeEngine


def prepare_test_database() -> None:
    """Ensure the isolated test database exists, has tables, and is empty."""
    asyncio.run(prepare_test_database_async())


async def prepare_test_database_async() -> None:
    """Async implementation of test database preparation."""
    load_all_models()
    admin_url = str(settings.db_url.with_path("/postgres"))
    admin = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        async with admin.connect() as conn:
            exists = await conn.scalar(
                text(
                    "SELECT 1 FROM pg_database WHERE datname = :name",
                ),
                {"name": settings.db_base},
            )
            if not exists:
                create_sql = (
                    f'CREATE DATABASE "{settings.db_base}" '
                    'ENCODING "utf8" TEMPLATE template1'
                )
                await conn.execute(text(create_sql))
    finally:
        await admin.dispose()

    engine = create_async_engine(str(settings.db_url))
    try:
        async with engine.begin() as conn:
            await conn.run_sync(meta.create_all)
            await conn.execute(
                text("TRUNCATE TABLE messages, sessions RESTART IDENTITY CASCADE"),
            )
    finally:
        await engine.dispose()


def make_ws_app() -> tuple[FastAPI, FakeEngine]:
    """Build the real application with an injected fake engine."""
    fake = FakeEngine()
    app = get_app()
    app.state.turn_engine = fake
    return app, fake


def create_ws_session(
    client: TestClient,
    title: str | None = None,
) -> dict[str, Any]:
    """Create a session over the real REST endpoint."""
    payload: dict[str, Any] = {} if title is None else {"title": title}
    response = client.post("/api/sessions", json=payload)
    assert response.status_code == 201
    result: dict[str, Any] = response.json()
    return result


def recv_until(
    websocket: Any,
    predicate: Callable[[dict[str, Any]], bool],
) -> list[dict[str, Any]]:
    """Receive JSON frames until the predicate matches, including that frame."""
    frames: list[dict[str, Any]] = []
    while True:
        frame: dict[str, Any] = websocket.receive_json()
        frames.append(frame)
        if predicate(frame):
            return frames


def recv_status(websocket: Any, status: str) -> list[dict[str, Any]]:
    """Receive frames until a status frame with the given value arrives."""
    return recv_until(
        websocket,
        lambda frame: frame.get("type") == "status" and frame.get("status") == status,
    )


def poll_until(
    fetch: Callable[[], Any],
    predicate: Callable[[Any], bool],
    timeout: float = 5.0,
    interval: float = 0.02,
) -> Any:
    """Poll a function until its result satisfies the predicate."""
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        last = fetch()
        if predicate(last):
            return last
        time.sleep(interval)
    raise AssertionError(f"Condition not met before timeout; last={last!r}")


def get_session(client: TestClient, session_id: str) -> dict[str, Any]:
    """Fetch a session via the REST endpoint."""
    response = client.get(f"/api/sessions/{session_id}")
    assert response.status_code == 200
    result: dict[str, Any] = response.json()
    return result


def get_messages(client: TestClient, session_id: str) -> list[dict[str, Any]]:
    """Fetch a session's messages via the REST endpoint."""
    response = client.get(f"/api/sessions/{session_id}/messages")
    assert response.status_code == 200
    messages: list[dict[str, Any]] = response.json()["messages"]
    return messages


def set_session_status(session_id: str, status: SessionStatus) -> None:
    """Set a session status directly in the test database."""
    asyncio.run(_set_session_status(uuid.UUID(session_id), status))


async def _set_session_status(session_id: uuid.UUID, status: SessionStatus) -> None:
    """Async implementation for direct status updates."""
    engine = create_async_engine(str(settings.db_url))
    try:
        async with engine.begin() as conn:
            await conn.execute(
                update(Session)
                .where(Session.id == session_id)
                .values(status=status, updated_at=datetime.now(UTC)),
            )
    finally:
        await engine.dispose()


def get_session_row(session_id: str) -> dict[str, Any]:
    """Read raw session fields directly from the test database."""
    return asyncio.run(_get_session_row(uuid.UUID(session_id)))


async def get_session_row_async(session_id: str) -> dict[str, Any]:
    """Async implementation of direct session inspection."""
    return await _get_session_row(uuid.UUID(session_id))


async def _get_session_row(session_id: uuid.UUID) -> dict[str, Any]:
    """Query session row status/error/timestamps for assertions."""
    engine = create_async_engine(str(settings.db_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            session = await db.get(Session, session_id)
            assert session is not None
            return {
                "status": session.status.value,
                "last_error": session.last_error,
                "title": session.title,
                "title_source": session.title_source.value,
                "published_url": session.published_url,
                "published_at": session.published_at,
                "created_at": session.created_at,
                "updated_at": session.updated_at,
            }
    finally:
        await engine.dispose()
