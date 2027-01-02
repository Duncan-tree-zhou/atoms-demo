import asyncio
import contextlib
import os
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
from atoms_backend.db.models.user_model import UserRole
from atoms_backend.db.utils import create_database, drop_database
from atoms_backend.services.redis.dependency import get_redis_pool
from atoms_backend.settings import settings
from atoms_backend.web.application import get_app
from tests.auth_helpers import (
    TestAuthAccount,
    authenticate_client,
    clear_auth_redis_keys,
    close_sync_redis,
    default_test_accounts,
    ensure_default_users_in_engine,
    make_test_account,
    mint_session_for_user,
    new_test_session_token,
    seed_test_session,
    set_current_test_session_token,
    set_default_test_accounts,
)


@pytest.fixture(scope="session")
def auth_test_account() -> TestAuthAccount:
    """Create one session-scoped standard user test account with random password."""
    return make_test_account(prefix="test", role=UserRole.USER)


@pytest.fixture(scope="session")
def admin_test_account() -> TestAuthAccount:
    """Create one session-scoped admin test account with random password."""
    return make_test_account(prefix="admin", role=UserRole.ADMIN)


@pytest.fixture(scope="session", autouse=True)
def _register_default_test_accounts(
    auth_test_account: TestAuthAccount,
    admin_test_account: TestAuthAccount,
) -> Generator[None, None, None]:
    """Expose session-scoped test accounts to DB bootstrap helpers."""
    set_default_test_accounts(auth_test_account, admin_test_account)
    yield
    _close_cleanup_runner()
    close_sync_redis()
    set_default_test_accounts(None, None)


@pytest.fixture(scope="session")
def anyio_backend() -> str:
    """
    Backend for anyio pytest plugin.

    :return: backend name.
    """
    return "asyncio"


@pytest.fixture(scope="session")
async def _engine(
    anyio_backend: Any,
    auth_test_account: TestAuthAccount,
    admin_test_account: TestAuthAccount,
) -> AsyncGenerator[AsyncEngine, None]:
    """
    Create engine and databases.

    :yield: new engine.
    """
    from atoms_backend.db.meta import meta
    from atoms_backend.db.models import load_all_models

    load_all_models()
    set_default_test_accounts(auth_test_account, admin_test_account)

    await create_database()

    engine = create_async_engine(str(settings.db_url))
    async with engine.begin() as conn:
        await conn.run_sync(meta.create_all)
    await ensure_default_users_in_engine(engine)

    try:
        yield engine
    finally:
        _close_cleanup_runner()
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
    Get instance of a Redis connection pool for tests.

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
    application.state.redis_pool = test_redis_pool
    application.dependency_overrides[get_db_session] = lambda: dbsession
    application.dependency_overrides[get_redis_pool] = lambda: test_redis_pool
    return application


@pytest.fixture
async def client(
    fastapi_app: FastAPI, anyio_backend: Any
) -> AsyncGenerator[AsyncClient, None]:
    """
    Fixture that creates authenticated standard-user client for requesting server.

    :param fastapi_app: the application.
    :yield: client for the app.
    """
    async with AsyncClient(
        transport=ASGITransport(fastapi_app), base_url="http://test", timeout=2.0
    ) as ac:
        authenticate_client(ac)
        yield ac


@pytest.fixture
async def admin_client(
    fastapi_app: FastAPI,
    admin_test_account: TestAuthAccount,
    anyio_backend: Any,
) -> AsyncGenerator[AsyncClient, None]:
    """Fixture that creates an authenticated admin client for requesting server."""
    token = mint_session_for_user(admin_test_account)
    async with AsyncClient(
        transport=ASGITransport(fastapi_app), base_url="http://test", timeout=2.0
    ) as ac:
        authenticate_client(ac, token=token)
        yield ac


@pytest.fixture(autouse=True)
def auth_test_session(
    auth_test_account: TestAuthAccount,
) -> Generator[None, None, None]:
    """Seed a fresh synthetic Redis auth session for the default test account."""
    token = new_test_session_token()
    clear_auth_redis_keys()
    seed_test_session(
        token,
        username=auth_test_account.username,
        user_id=auth_test_account.id,
        role=auth_test_account.role,
        auth_version=auth_test_account.auth_version,
        is_active=auth_test_account.is_active,
    )
    set_current_test_session_token(token)
    yield
    clear_auth_redis_keys()
    set_current_test_session_token(None)


@pytest.fixture(autouse=True)
def isolated_data_dir(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """
    Point runtime data at a temporary directory for every test.

    Uses a dedicated directory outside ``tmp_path`` so tests inspecting
    ``tmp_path.iterdir()`` never observe an unexpected ``atoms-data`` entry.

    :param tmp_path_factory: pytest temporary path factory.
    :param monkeypatch: pytest monkeypatch fixture.
    :return: isolated data directory.
    """
    data_dir = tmp_path_factory.mktemp("atoms-data")
    with contextlib.suppress(OSError):
        os.chown(data_dir, -1, os.getegid())
    monkeypatch.setattr(settings, "data_dir", data_dir)
    return data_dir


_CLEANUP_STATE: dict[str, Any] = {
    "runner": None,
    "engine": None,
    "url": None,
}


def _close_cleanup_runner() -> None:
    """Dispose the persistent cleanup engine and event-loop runner cleanly."""
    runner: asyncio.Runner | None = _CLEANUP_STATE.get("runner")
    engine: AsyncEngine | None = _CLEANUP_STATE.get("engine")
    _CLEANUP_STATE["runner"] = None
    _CLEANUP_STATE["engine"] = None
    _CLEANUP_STATE["url"] = None
    if runner is not None:
        if engine is not None:
            with contextlib.suppress(Exception):
                runner.run(engine.dispose())
        with contextlib.suppress(Exception):
            runner.close()


async def _truncate_committed_rows_on_engine(engine: AsyncEngine) -> None:
    """Remove committed rows and re-seed default test accounts only when dirty."""
    defaults = default_test_accounts()
    default_ids = [acct.id for acct in defaults]
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL lock_timeout = '5s'"))
        dirty = await conn.scalar(
            text(
                "SELECT ("
                "EXISTS (SELECT 1 FROM sessions) "
                "OR EXISTS (SELECT 1 FROM media_assets) "
                "OR EXISTS (SELECT 1 FROM media_blobs) "
                "OR EXISTS (SELECT 1 FROM messages) "
                "OR EXISTS (SELECT 1 FROM invite_codes) "
                "OR (SELECT count(*) FROM users) <> :expected_users "
                "OR EXISTS ("
                "  SELECT 1 FROM users "
                "  WHERE NOT (id = ANY(:default_ids)) "
                "     OR is_active = false "
                "     OR max_retained_sessions <> 10 "
                "     OR max_total_tokens IS NOT NULL "
                "     OR lifetime_tokens_used <> 0 "
                "     OR invited_by_code_id IS NOT NULL "
                "     OR auth_version <> 1 "
                "     OR last_login_at IS NOT NULL "
                "     OR updated_at <> created_at"
                "))",
            ),
            {
                "expected_users": len(default_ids),
                "default_ids": default_ids,
            },
        )
        if not dirty:
            return
        # Use row-level DELETE instead of TRUNCATE ... CASCADE to avoid
        # ACCESS EXCLUSIVE table locks that can stall behind leaked/lingering
        # reader transactions.
        for stmt in (
            "DELETE FROM turn_progress",
            "DELETE FROM turn_activity",
            "DELETE FROM plans",
            "DELETE FROM turns",
            "DELETE FROM session_usage",
            "DELETE FROM session_route_names",
            "DELETE FROM session_notification_settings",
            "DELETE FROM messages",
            "DELETE FROM media_variants",
            "DELETE FROM media_uploads",
            "DELETE FROM asset_bindings",
            "DELETE FROM media_assets",
            "DELETE FROM media_blobs",
            "DELETE FROM sessions",
            "DELETE FROM users",
            "DELETE FROM invite_codes",
        ):
            await conn.execute(text(stmt))
    await ensure_default_users_in_engine(engine)


def _run_cleanup_committed_rows() -> None:
    """Run dirty-check/truncate on a reused session-level runner and engine."""
    url = str(settings.db_url)
    runner: asyncio.Runner | None = _CLEANUP_STATE.get("runner")
    engine: AsyncEngine | None = _CLEANUP_STATE.get("engine")
    if runner is None or engine is None or _CLEANUP_STATE.get("url") != url:
        _close_cleanup_runner()
        runner = asyncio.Runner()
        engine = create_async_engine(url, pool_size=1, max_overflow=0)
        _CLEANUP_STATE["runner"] = runner
        _CLEANUP_STATE["engine"] = engine
        _CLEANUP_STATE["url"] = url
    try:
        runner.run(_truncate_committed_rows_on_engine(engine))
    except Exception:
        # Reset cached engine on connection/DB-missing errors so later tests recover.
        _close_cleanup_runner()


@pytest.fixture(autouse=True)
def cleanup_committed_rows() -> Generator[None, None, None]:
    """
    Truncate committed rows after each test and restore default test users.

    Savepoint tests roll back automatically while WebSocket/real-lifespan tests
    commit real rows; cleaning up keeps test ordering independent.
    """
    yield
    with contextlib.suppress(Exception):
        _run_cleanup_committed_rows()
