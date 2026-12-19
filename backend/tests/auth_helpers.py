"""Test-only helpers for authenticating existing backend tests."""

import secrets
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import AsyncClient
from redis import Redis as SyncRedis

from atoms_backend.services.auth import SESSION_COOKIE_NAME, session_redis_key
from atoms_backend.settings import settings

_STATE: dict[str, str | None] = {"token": None}


def new_test_session_token() -> str:
    """Return a fresh random synthetic test session token."""
    return secrets.token_urlsafe(32)


def set_current_test_session_token(token: str | None) -> None:
    """Install the synthetic session token used by authenticated test clients."""
    _STATE["token"] = token


def current_test_session_token() -> str:
    """Return the installed synthetic test session token."""
    token = _STATE["token"]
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


def authenticated_test_client(app: FastAPI, **kwargs: Any) -> TestClient:
    """Build a Starlette TestClient carrying a valid synthetic session cookie."""
    client = TestClient(app, **kwargs)
    authenticate_client(client)
    return client


def authenticated_async_client(**kwargs: Any) -> AsyncClient:
    """Build an AsyncClient carrying a valid synthetic session cookie."""
    client = AsyncClient(**kwargs)
    authenticate_client(client)
    return client


def clear_auth_redis_keys() -> None:
    """Delete auth session and login rate-limit Redis keys (tests only)."""
    client = SyncRedis.from_url(str(settings.redis_url), decode_responses=True)
    try:
        keys: list[str] = []
        for pattern in ("auth:session:*", "ratelimit:auth:*"):
            keys.extend(client.scan_iter(pattern))
        if keys:
            client.delete(*keys)
    finally:
        client.close()


def seed_test_session(token: str, username: str) -> None:
    """Store one synthetic test session key in real Redis."""
    client = SyncRedis.from_url(str(settings.redis_url), decode_responses=True)
    try:
        client.set(session_redis_key(token), username, ex=604800)
    finally:
        client.close()
