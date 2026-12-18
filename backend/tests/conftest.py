import asyncio
import contextlib
from collections.abc import AsyncGenerator, Generator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from redis.asyncio import ConnectionPool
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from atoms_backend.db.dependencies import get_db_session
from atoms_backend.db.utils import create_database, drop_database
from atoms_backend.services.redis.dependency import get_redis_pool
from atoms_backend.settings import settings
from atoms_backend.web.application import get_app


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    """
    Backend for anyio pytest plugin.

    :return: backend name.
    """
    return "asyncio"


@pytest.fixture(scope="session")
async def _engine(anyio_backend: Any) -> AsyncGenerator[AsyncEngine, None]:
    """
    Create engine and databases.

    :yield: new engine.
    """
    from atoms_backend.db.meta import meta
    from atoms_backend.db.models import load_all_models

    load_all_models()

    await create_database()

    engine = create_async_engine(str(settings.db_url))
    async with engine.begin() as conn:
        await conn.run_sync(meta.create_all)

    try:
        yield engine
    finally:
        await engine.dispose()
        await drop_database()


@pytest.fixture
async def dbsession(
    _engine: AsyncEngine,
) -> AsyncGenerator[AsyncSession, None]:
    """
    Get session to database.

    Fixture that returns a SQLAlchemy session with a SAVEPOINT, and the rollback to it
    after the test completes.

    :param _engine: current engine.
    :yields: async session.
    """
    connection = await _engine.connect()
    trans = await connection.begin()

    session_maker = async_sessionmaker(
        connection,
        expire_on_commit=False,
    )
    session = session_maker()

    try:
        yield session
    finally:
        await session.close()
        await trans.rollback()
        await connection.close()


@pytest.fixture
async def test_redis_pool() -> AsyncGenerator[ConnectionPool, None]:
    """
    Get instance of a fake redis.

    :yield: ConnectionPool instance.
    """
    pool = ConnectionPool.from_url(str(settings.redis_url))

    yield pool

    await pool.disconnect()


@pytest.fixture
def fastapi_app(
    dbsession: AsyncSession,
    test_redis_pool: ConnectionPool,
) -> FastAPI:
    """
    Fixture for creating FastAPI app.

    :return: fastapi app with mocked dependencies.
    """
    application = get_app()
    application.dependency_overrides[get_db_session] = lambda: dbsession
    application.dependency_overrides[get_redis_pool] = lambda: test_redis_pool
    return application


@pytest.fixture
async def client(
    fastapi_app: FastAPI, anyio_backend: Any
) -> AsyncGenerator[AsyncClient, None]:
    """
    Fixture that creates client for requesting server.

    :param fastapi_app: the application.
    :yield: client for the app.
    """
    async with AsyncClient(
        transport=ASGITransport(fastapi_app), base_url="http://test", timeout=2.0
    ) as ac:
        yield ac


@pytest.fixture(autouse=True)
def isolated_data_dir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """
    Point runtime data at a temporary directory for every test.

    :param tmp_path: pytest temporary directory.
    :param monkeypatch: pytest monkeypatch fixture.
    :return: isolated data directory.
    """
    data_dir = tmp_path / "atoms-data"
    monkeypatch.setattr(settings, "data_dir", data_dir)
    return data_dir


async def _truncate_committed_rows() -> None:
    """Remove rows committed by real-database WebSocket tests."""
    engine = create_async_engine(str(settings.db_url))
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text("TRUNCATE TABLE messages, sessions RESTART IDENTITY CASCADE"),
            )
    finally:
        await engine.dispose()


@pytest.fixture(autouse=True)
def cleanup_committed_rows() -> Generator[None, None, None]:
    """
    Truncate committed session/message rows after each test.

    Existing scaffold/REST tests use savepoint rollback while WebSocket tests
    commit real rows; cleaning up keeps test ordering independent.
    """
    yield
    with contextlib.suppress(Exception):
        asyncio.run(_truncate_committed_rows())
