"""Test-only helpers for authenticating backend tests with PostgreSQL users."""

import json
import secrets
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import AsyncClient
from redis import Redis as SyncRedis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from atoms_backend.constants import DEFAULT_MAX_RETAINED_SESSIONS
from atoms_backend.db.models.user_model import User, UserRole
from atoms_backend.services.auth import (
    AUTH_SESSION_TTL_SECONDS,
    AUTH_USER_STATE_TTL_SECONDS,
    SESSION_COOKIE_NAME,
    hash_password,
    session_redis_key,
    user_state_redis_key,
)
from atoms_backend.settings import settings
from atoms_backend.time_utils import utc_now


@dataclass(frozen=True)
class TestAuthAccount:
    """Synthetic PostgreSQL test account with runtime-generated password."""

    __test__ = False

    id: uuid.UUID
    username: str
    password: str = field(repr=False)
    password_hash: str = field(repr=False)
    role: UserRole = UserRole.USER
    max_retained_sessions: int = DEFAULT_MAX_RETAINED_SESSIONS
    auth_version: int = 1
    is_active: bool = True


_STATE: dict[str, Any] = {
    "token": None,
    "account": None,
    "admin_account": None,
    "sync_redis": None,
    "sync_redis_url": None,
}


def _get_sync_redis() -> SyncRedis:
    """Return a reused synchronous Redis client for test auth helpers."""
    url = str(settings.redis_url)
    client: SyncRedis | None = _STATE.get("sync_redis")
    if client is None or _STATE.get("sync_redis_url") != url:
        if client is not None:
            client.close()
        client = SyncRedis.from_url(url, decode_responses=True)
        _STATE["sync_redis"] = client
        _STATE["sync_redis_url"] = url
    return client


def close_sync_redis() -> None:
    """Close the cached synchronous Redis client at test-session teardown."""
    client: SyncRedis | None = _STATE.get("sync_redis")
    if client is not None:
        client.close()
        _STATE["sync_redis"] = None
        _STATE["sync_redis_url"] = None


def make_test_account(
    *,
    prefix: str = "test",
    role: UserRole = UserRole.USER,
    max_retained_sessions: int = DEFAULT_MAX_RETAINED_SESSIONS,
    is_active: bool = True,
    auth_version: int = 1,
) -> TestAuthAccount:
    """Create an in-memory synthetic test account with random credentials."""
    username = f"{prefix}-{secrets.token_hex(4)}"
    password = secrets.token_urlsafe(32)
    return TestAuthAccount(
        id=uuid.uuid4(),
        username=username,
        password=password,
        password_hash=hash_password(password),
        role=role,
        max_retained_sessions=max_retained_sessions,
        auth_version=auth_version,
        is_active=is_active,
    )


def set_default_test_accounts(
    user_account: TestAuthAccount | None,
    admin_account: TestAuthAccount | None = None,
) -> None:
    """Register the session-scoped default user and admin test accounts."""
    _STATE["account"] = user_account
    _STATE["admin_account"] = admin_account


def current_test_account() -> TestAuthAccount:
    """Return the active default standard-user test account."""
    account: TestAuthAccount | None = _STATE["account"]
    if account is None:
        raise RuntimeError("default test account is not installed")
    return account


def current_admin_account() -> TestAuthAccount:
    """Return the active default admin test account."""
    account: TestAuthAccount | None = _STATE["admin_account"]
    if account is None:
        raise RuntimeError("default admin test account is not installed")
    return account


def default_test_accounts() -> list[TestAuthAccount]:
    """Return all registered default test accounts."""
    accounts: list[TestAuthAccount] = []
    for key in ("account", "admin_account"):
        acct: TestAuthAccount | None = _STATE.get(key)
        if acct is not None:
            accounts.append(acct)
    return accounts


def new_test_session_token() -> str:
    """Return a fresh random synthetic test session token."""
    return secrets.token_urlsafe(32)


def set_current_test_session_token(token: str | None) -> None:
    """Install the synthetic session token used by authenticated test clients."""
    _STATE["token"] = token


def current_test_session_token() -> str:
    """Return the installed synthetic test session token."""
    token: str | None = _STATE["token"]
    if token is None:
        raise RuntimeError("test session token is not installed")
    return token


def session_cookie_header_value(token: str | None = None) -> str:
    """Return an atoms_session Cookie header value for the test token."""
    return f"{SESSION_COOKIE_NAME}={token or current_test_session_token()}"


def authenticate_client(client: Any, token: str | None = None) -> Any:
    """Attach the synthetic test session cookie to an httpx client."""
    client.cookies.set(SESSION_COOKIE_NAME, token or current_test_session_token())
    return client


def authenticated_test_client(
    app: FastAPI,
    *,
    token: str | None = None,
    **kwargs: Any,
) -> TestClient:
    """Build a Starlette TestClient carrying a valid synthetic session cookie."""
    client = TestClient(app, **kwargs)
    authenticate_client(client, token=token)
    return client


def authenticated_async_client(
    *,
    token: str | None = None,
    **kwargs: Any,
) -> AsyncClient:
    """Build an AsyncClient carrying a valid synthetic session cookie."""
    client = AsyncClient(**kwargs)
    authenticate_client(client, token=token)
    return client


def clear_auth_redis_keys() -> None:
    """Delete auth session, user-state, and rate-limit Redis keys (tests only)."""
    client = _get_sync_redis()
    keys: list[str] = []
    for pattern in (
        "auth:session:*",
        "auth:user_state:*",
        "ratelimit:auth:*",
        "ratelimit:media:*",
    ):
        keys.extend(client.scan_iter(pattern))
    if keys:
        client.delete(*keys)


def seed_test_session(
    token: str,
    username: str | None = None,
    *,
    user_id: uuid.UUID | str | None = None,
    role: str | UserRole | None = None,
    auth_version: int | None = None,
    is_active: bool = True,
    seed_user_state: bool = True,
) -> None:
    """Store one synthetic JSON auth session (and optional user_state) in Redis."""
    default_acct: TestAuthAccount | None = _STATE.get("account")
    resolved_uid = (
        uuid.UUID(str(user_id))
        if user_id is not None
        else (default_acct.id if default_acct is not None else uuid.uuid4())
    )
    resolved_username = (
        username
        if username is not None
        else (default_acct.username if default_acct is not None else "tester")
    )
    if isinstance(role, UserRole):
        resolved_role = role.value
    elif isinstance(role, str):
        resolved_role = role
    else:
        resolved_role = (
            default_acct.role.value if default_acct is not None else UserRole.USER.value
        )
    resolved_version = (
        auth_version
        if auth_version is not None
        else (default_acct.auth_version if default_acct is not None else 1)
    )
    session_payload = json.dumps(
        {
            "user_id": str(resolved_uid),
            "username": resolved_username,
            "role": resolved_role,
            "auth_version": resolved_version,
        },
        separators=(",", ":"),
    )
    user_state_payload = json.dumps(
        {
            "is_active": bool(is_active),
            "role": resolved_role,
            "auth_version": resolved_version,
            "username": resolved_username,
        },
        separators=(",", ":"),
    )
    client = _get_sync_redis()
    pipe = client.pipeline(transaction=False)
    pipe.set(
        session_redis_key(token),
        session_payload,
        ex=AUTH_SESSION_TTL_SECONDS,
    )
    if seed_user_state:
        pipe.set(
            user_state_redis_key(resolved_uid),
            user_state_payload,
            ex=AUTH_USER_STATE_TTL_SECONDS,
        )
    pipe.execute()


def mint_session_for_user(
    user: User | TestAuthAccount,
    *,
    seed_user_state: bool = True,
) -> str:
    """Mint a random session token and store it in Redis for the given user."""
    token = new_test_session_token()
    seed_test_session(
        token,
        username=user.username,
        user_id=user.id,
        role=user.role,
        auth_version=int(user.auth_version),
        is_active=bool(user.is_active),
        seed_user_state=seed_user_state,
    )
    return token


def _account_to_user(account: TestAuthAccount) -> User:
    now = utc_now()
    return User(
        id=account.id,
        username=account.username,
        password_hash=account.password_hash,
        role=account.role,
        is_active=account.is_active,
        max_retained_sessions=account.max_retained_sessions,
        auth_version=account.auth_version,
        password_updated_at=now,
        last_login_at=None,
        created_at=now,
        updated_at=now,
    )


async def ensure_default_users_in_engine(engine: AsyncEngine) -> None:
    """Ensure registered default test accounts exist in the PostgreSQL users table."""
    accounts = default_test_accounts()
    if not accounts:
        return
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        for account in accounts:
            existing = await db.get(User, account.id)
            if existing is None:
                by_name = await db.scalar(
                    select(User).where(User.username == account.username),
                )
                if by_name is None:
                    db.add(_account_to_user(account))
        await db.commit()


async def create_db_user(
    db: AsyncSession,
    *,
    username: str | None = None,
    password: str | None = None,
    role: UserRole = UserRole.USER,
    is_active: bool = True,
    max_retained_sessions: int = DEFAULT_MAX_RETAINED_SESSIONS,
    auth_version: int = 1,
) -> tuple[User, str]:
    """Insert a synthetic User into an open AsyncSession (flush only)."""
    resolved_username = username or f"user-{secrets.token_hex(4)}"
    resolved_password = password or secrets.token_urlsafe(24)
    now = utc_now()
    user = User(
        id=uuid.uuid4(),
        username=resolved_username,
        password_hash=hash_password(resolved_password),
        role=role,
        is_active=is_active,
        max_retained_sessions=max_retained_sessions,
        auth_version=auth_version,
        password_updated_at=now,
        last_login_at=None,
        created_at=now,
        updated_at=now,
    )
    db.add(user)
    await db.flush()
    return user, resolved_password


async def create_committed_user(
    *,
    username: str | None = None,
    password: str | None = None,
    role: UserRole = UserRole.USER,
    is_active: bool = True,
    max_retained_sessions: int = DEFAULT_MAX_RETAINED_SESSIONS,
    auth_version: int = 1,
) -> tuple[User, str]:
    """Insert and commit a synthetic User row directly in the test PostgreSQL DB."""
    engine = create_async_engine(str(settings.db_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            user, resolved_password = await create_db_user(
                db,
                username=username,
                password=password,
                role=role,
                is_active=is_active,
                max_retained_sessions=max_retained_sessions,
                auth_version=auth_version,
            )
            await db.commit()
            return user, resolved_password
    finally:
        await engine.dispose()
