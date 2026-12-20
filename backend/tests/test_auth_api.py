"""API, middleware, WebSocket, and security tests for issue #81 auth gate."""

import hashlib
import hmac
import json
import logging
import secrets
import statistics
import time
import uuid
from collections.abc import AsyncIterator, MutableMapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch
from redis import Redis as SyncRedis
from redis.asyncio import ConnectionPool, Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.testclient import WebSocketDenialResponse

from atoms_backend.db.models.session_model import Session
from atoms_backend.services import auth as auth_module
from atoms_backend.services.auth import (
    AUTH_RATE_LIMIT_WINDOW_SECONDS,
    MAX_PBKDF2_ITERATIONS,
    SESSION_COOKIE_NAME,
    hash_session_token,
    parse_password_hash,
    session_redis_key,
)
from atoms_backend.services.redis.dependency import get_redis_pool
from atoms_backend.settings import settings
from atoms_backend.web import auth_middleware as auth_middleware_module
from tests.auth_helpers import (
    authenticate_client,
    authenticated_test_client,
    current_test_session_token,
)
from tests.conftest import TemporaryAuthAccount
from tests.ws_helpers import make_ws_app, prepare_test_database

FIXED_NOW = 1_000_000_000.0


def _sync_redis() -> SyncRedis:
    return SyncRedis.from_url(str(settings.redis_url), decode_responses=True)


def _keys(pattern: str) -> list[str]:
    client = _sync_redis()
    try:
        return sorted(str(key) for key in client.scan_iter(pattern))
    finally:
        client.close()


def _clear_login_rate_keys() -> None:
    client = _sync_redis()
    try:
        keys = list(client.scan_iter("ratelimit:auth:*"))
        if keys:
            client.delete(*keys)
    finally:
        client.close()


def _rate_value(key: str) -> int:
    client = _sync_redis()
    try:
        return int(str(client.get(key) or 0))
    finally:
        client.close()


def _rate_ttl(key: str) -> int:
    client = _sync_redis()
    try:
        return int(str(client.ttl(key)))
    finally:
        client.close()


async def _login(
    client: AsyncClient,
    username: str,
    password: str,
    *,
    extra: dict[str, object] | None = None,
) -> Any:
    payload: dict[str, object] = {"username": username, "password": password}
    if extra:
        payload.update(extra)
    return await client.post("/api/auth/login", json=payload)


def _login_body(username: str, password: str) -> bytes:
    return json.dumps({"username": username, "password": password}).encode()


def _set_cookie_header(response: Any) -> str:
    headers = response.headers.get_list("set-cookie")
    assert len(headers) == 1
    return str(headers[0])


def _token_from_set_cookie(header: str) -> str:
    prefix = f"{SESSION_COOKIE_NAME}="
    assert header.startswith(prefix)
    token, _, _ = header[len(prefix) :].partition(";")
    assert token
    return token


def _write_users(path: Path, entries: list[dict[str, str]]) -> Path:
    path.write_text(
        json.dumps({"users": entries}),
        encoding="utf-8",
    )
    return path


def _assert_auth_error(
    response: Any,
    status_code: int,
    code: str,
    *,
    message: str | None = None,
) -> None:
    assert response.status_code == status_code
    payload = response.json()
    assert set(payload) == {"error"}
    assert payload["error"]["code"] == code
    assert isinstance(payload["error"]["message"], str)
    if message is not None:
        assert payload["error"]["message"] == message
    assert response.headers.get("cache-control") == "no-store"
    assert "set-cookie" not in response.headers


@asynccontextmanager
async def _client(
    app: FastAPI,
    *,
    peer: str = "127.0.0.1",
    cookie: str | None = None,
    raise_app_exceptions: bool = True,
) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(
        app=app,
        client=(peer, 45678),
        raise_app_exceptions=raise_app_exceptions,
    )
    async with AsyncClient(
        transport=transport,
        base_url="http://test",
        timeout=10.0,
    ) as client:
        if cookie is not None:
            client.cookies.set(SESSION_COOKIE_NAME, cookie)
        yield client


@pytest.fixture
def login_clock(monkeypatch: MonkeyPatch) -> tuple[int, int]:
    """Freeze the login rate-limit clock to a deterministic window."""
    monkeypatch.setattr(auth_module, "_now", lambda: FIXED_NOW)
    window = int(FIXED_NOW // AUTH_RATE_LIMIT_WINDOW_SECONDS)
    return window, 20


async def test_login_success_cookie_session_ttl_and_no_secret_leaks(
    fastapi_app: FastAPI,
    test_redis_pool: ConnectionPool,
    auth_test_account: TemporaryAuthAccount,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: MonkeyPatch,
) -> None:
    """Login returns user JSON, exact cookie, hashed Redis session, no leaks."""
    monkeypatch.setattr(settings, "environment", "pytest")
    caplog.set_level(logging.DEBUG)
    password = auth_test_account.password
    password_hash = auth_test_account.password_hash
    async with _client(fastapi_app) as client:
        response = await _login(
            client,
            auth_test_account.username,
            password,
            extra={"ignored": "extra-value"},
        )
        assert response.status_code == 200
        assert response.json() == {
            "user": {"username": auth_test_account.username},
        }
        assert response.headers["cache-control"] == "no-store"
        assert not response.headers.get_list("set-cookie")[0].endswith("; Secure")
        header = _set_cookie_header(response)
        token = _token_from_set_cookie(header)
        assert header == (
            f"atoms_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800"
        )
        assert len(token) >= 43
        assert token not in response.text
        assert password not in response.text
        assert password_hash not in response.text

        key = session_redis_key(token)
        assert key == f"auth:session:{hashlib.sha256(token.encode()).hexdigest()}"
        assert token not in key
        async with Redis(connection_pool=test_redis_pool) as redis:
            stored = await redis.get(key)
            assert isinstance(stored, bytes)
            assert stored.decode("utf-8") == auth_test_account.username
            ttl = await redis.ttl(key)
            assert 604700 <= ttl <= 604800
            assert await redis.get(f"auth:session:{token}") is None

        sessions = await client.get("/api/sessions")
        assert sessions.status_code == 200
        assert sessions.json() == {"sessions": [], "limit": 10}
        assert token not in caplog.text
        assert password not in caplog.text
        assert password_hash not in caplog.text
        assert hash_session_token(token) not in caplog.text


async def test_login_production_cookie_has_secure_flag(
    fastapi_app: FastAPI,
    auth_test_account: TemporaryAuthAccount,
    monkeypatch: MonkeyPatch,
) -> None:
    """Production login cookies add the exact Secure attribute."""
    monkeypatch.setattr(settings, "environment", "production")
    async with _client(fastapi_app) as client:
        response = await _login(
            client,
            auth_test_account.username,
            auth_test_account.password,
        )
        assert response.status_code == 200
        header = _set_cookie_header(response)
        token = _token_from_set_cookie(header)
        assert header == (
            f"atoms_session={token}; Path=/; HttpOnly; SameSite=Lax; "
            "Max-Age=604800; Secure"
        )


async def test_login_validation_matrix_400_no_rate_count_no_echo(
    fastapi_app: FastAPI,
    auth_test_account: TemporaryAuthAccount,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Malformed/invalid login bodies are 400, not counted, and never echoed."""
    caplog.set_level(logging.DEBUG)
    marker = "LOGIN_VALIDATION_MARKER"
    cases: list[bytes] = [
        b"",
        b"{",
        b"not json",
        b"[]",
        b"null",
        b'"text"',
        b"123",
        json.dumps({"password": marker}).encode(),
        json.dumps({"username": marker}).encode(),
        json.dumps({"username": 123, "password": marker}).encode(),
        json.dumps({"username": marker, "password": None}).encode(),
        json.dumps({"username": "", "password": marker}).encode(),
        json.dumps({"username": marker, "password": ""}).encode(),
        json.dumps({"username": marker + "a" * 129, "password": "x"}).encode(),
        json.dumps({"username": marker, "password": marker + "p" * 257}).encode(),
        b'{"username":"u","password":"\\ud800"}',
    ]
    async with _client(fastapi_app, peer="127.0.0.2") as client:
        for content in cases:
            response = await client.post(
                "/api/auth/login",
                content=content,
                headers={"content-type": "application/json"},
            )
            _assert_auth_error(response, 400, "invalid_request")
            assert marker not in response.text
            assert auth_test_account.password not in response.text
        assert _keys("ratelimit:auth:*") == []
        assert _keys("auth:session:*") == [
            session_redis_key(current_test_session_token()),
        ]

        boundary = await _login(
            client,
            "a" * 128,
            "b" * 256,
        )
        _assert_auth_error(
            boundary,
            401,
            "invalid_credentials",
            message="Invalid username or password.",
        )
        assert marker not in caplog.text
        assert auth_test_account.password not in caplog.text
        assert auth_test_account.password_hash not in caplog.text


async def test_login_wrong_password_and_unknown_user_identical_401(
    fastapi_app: FastAPI,
    auth_test_account: TemporaryAuthAccount,
    login_clock: tuple[int, int],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unknown user and wrong password produce the identical 401 envelope."""
    caplog.set_level(logging.DEBUG)
    window, _retry_after = login_clock
    wrong_password = secrets.token_urlsafe(24)
    unknown_user = "unknown-" + secrets.token_hex(5)
    async with _client(fastapi_app, peer="127.0.0.3") as client:
        wrong = await _login(client, auth_test_account.username, wrong_password)
        unknown = await _login(client, unknown_user, wrong_password)
    _assert_auth_error(wrong, 401, "invalid_credentials")
    _assert_auth_error(unknown, 401, "invalid_credentials")
    assert wrong.json() == {
        "error": {
            "code": "invalid_credentials",
            "message": "Invalid username or password.",
        },
    }
    assert unknown.json() == wrong.json()
    assert {name.lower(): value for name, value in wrong.headers.items()} == {
        name.lower(): value for name, value in unknown.headers.items()
    }
    rate_key = f"ratelimit:auth:login:127.0.0.3:{window}"
    assert _keys("ratelimit:auth:*") == [rate_key]
    assert _rate_value(rate_key) == 2
    assert _keys("auth:session:*") == [session_redis_key(current_test_session_token())]
    assert wrong_password not in wrong.text + unknown.text + caplog.text
    assert auth_test_account.password not in caplog.text
    assert auth_test_account.password_hash not in caplog.text


async def test_login_rate_limit_20_per_window_order_and_retry_after(  # noqa: PLR0917
    fastapi_app: FastAPI,
    test_redis_pool: ConnectionPool,
    auth_test_account: TemporaryAuthAccount,
    login_clock: tuple[int, int],
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Body-invalid does not count; 20 body-valid count; 21st is 429."""
    caplog.set_level(logging.DEBUG)
    window, retry_after = login_clock
    key = f"ratelimit:auth:login:127.0.0.1:{window}"
    async with _client(fastapi_app, peer="127.0.0.1") as client:
        for _ in range(3):
            invalid = await client.post(
                "/api/auth/login",
                content=b"{bad",
                headers={"content-type": "application/json"},
            )
            _assert_auth_error(invalid, 400, "invalid_request")
        assert _keys("ratelimit:auth:*") == []

        for _ in range(19):
            attempt = await _login(
                client,
                "unknown-" + secrets.token_hex(4),
                secrets.token_urlsafe(16),
            )
            _assert_auth_error(attempt, 401, "invalid_credentials")
        success = await _login(
            client,
            auth_test_account.username,
            auth_test_account.password,
        )
        assert success.status_code == 200
        assert _rate_value(key) == 20
        assert 0 < _rate_ttl(key) <= 120
        sessions_before = sorted(_keys("auth:session:*"))

        limited = await _login(
            client,
            auth_test_account.username,
            auth_test_account.password,
        )
        _assert_auth_error(limited, 429, "rate_limited")
        assert limited.headers.get("retry-after") == str(retry_after)
        assert _rate_value(key) == 21
        assert sorted(_keys("auth:session:*")) == sessions_before

        monkeypatch.setattr(auth_module, "_now", lambda: FIXED_NOW + 60.0)
        next_window = int((FIXED_NOW + 60.0) // AUTH_RATE_LIMIT_WINDOW_SECONDS)
        allowed = await _login(
            client,
            "unknown-" + secrets.token_hex(4),
            secrets.token_urlsafe(16),
        )
        _assert_auth_error(allowed, 401, "invalid_credentials")
        next_key = f"ratelimit:auth:login:127.0.0.1:{next_window}"
        assert _rate_value(next_key) == 1
    assert auth_test_account.password not in caplog.text
    assert auth_test_account.password_hash not in caplog.text


async def test_login_rate_limit_trusted_proxy_and_xff_ignored(
    fastapi_app: FastAPI,
    login_clock: tuple[int, int],
    monkeypatch: MonkeyPatch,
) -> None:
    """Trusted X-Real-IP selects the bucket; XFF and untrusted headers do not."""
    window, _retry_after = login_clock
    username = "unknown-" + secrets.token_hex(4)
    password = secrets.token_urlsafe(16)
    monkeypatch.setattr(settings, "trusted_proxy_cidrs", "")
    spoof_headers = {
        "X-Real-IP": "203.0.113.9",
        "X-Forwarded-For": "198.51.100.7",
        "Forwarded": "for=198.51.100.7",
    }
    async with _client(fastapi_app, peer="10.0.0.5") as untrusted:
        response = await untrusted.post(
            "/api/auth/login",
            json={"username": username, "password": password},
            headers=spoof_headers,
        )
        _assert_auth_error(response, 401, "invalid_credentials")
        keys = _keys("ratelimit:auth:*")
        assert keys == [f"ratelimit:auth:login:10.0.0.5:{window}"]
        assert not any("203.0.113.9" in key or "198.51.100.7" in key for key in keys)

    _clear_login_rate_keys()
    monkeypatch.setattr(settings, "trusted_proxy_cidrs", " 172.30.0.2/32 ")
    async with _client(fastapi_app, peer="172.30.0.2") as trusted:
        response = await trusted.post(
            "/api/auth/login",
            json={"username": username, "password": password},
            headers=spoof_headers,
        )
        _assert_auth_error(response, 401, "invalid_credentials")
        keys = _keys("ratelimit:auth:*")
        assert f"ratelimit:auth:login:203.0.113.9:{window}" in keys
        assert not any("198.51.100.7" in key or "172.30.0.2" in key for key in keys)

        _clear_login_rate_keys()
        for header_values in (
            {},
            {"X-Real-IP": "203.0.113.9:8080"},
            {"X-Real-IP": "203.0.113.9, 198.51.100.4"},
        ):
            fallback = await trusted.post(
                "/api/auth/login",
                json={"username": username, "password": password},
                headers=header_values,
            )
            _assert_auth_error(fallback, 401, "invalid_credentials")
        keys = _keys("ratelimit:auth:*")
        assert f"ratelimit:auth:login:172.30.0.2:{window}" in keys
        assert not any("203.0.113.9" in key for key in keys)


async def test_login_users_file_reloaded_each_login_and_config_errors(
    fastapi_app: FastAPI,
    tmp_path: Path,
    auth_test_account: TemporaryAuthAccount,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Edits apply immediately; invalid/missing files map to safe 503."""
    caplog.set_level(logging.DEBUG)
    users_path = tmp_path / "auth_users.json"
    monkeypatch.setattr(settings, "auth_users_file", users_path)
    _write_users(
        users_path,
        [
            {
                "username": auth_test_account.username,
                "password_hash": auth_test_account.password_hash,
            },
        ],
    )
    second_user = "second-" + secrets.token_hex(4)
    async with _client(fastapi_app, peer="127.0.0.4") as client:
        first = await _login(
            client,
            auth_test_account.username,
            auth_test_account.password,
        )
        assert first.status_code == 200
        _clear_login_rate_keys()

        _write_users(
            users_path,
            [
                {
                    "username": auth_test_account.username,
                    "password_hash": auth_test_account.password_hash,
                },
                {
                    "username": second_user,
                    "password_hash": auth_test_account.password_hash,
                },
            ],
        )
        added = await _login(client, second_user, auth_test_account.password)
        assert added.status_code == 200
        _clear_login_rate_keys()

        _write_users(users_path, [])
        empty = await _login(client, second_user, auth_test_account.password)
        _assert_auth_error(empty, 401, "invalid_credentials")
        _clear_login_rate_keys()

        _write_users(
            users_path,
            [
                {
                    "username": auth_test_account.username,
                    "password_hash": auth_test_account.password_hash,
                },
            ],
        )
        removed = await _login(client, second_user, auth_test_account.password)
        _assert_auth_error(removed, 401, "invalid_credentials")
        _clear_login_rate_keys()

        bad_body = await client.post(
            "/api/auth/login",
            content=b"{not-json",
            headers={"content-type": "application/json"},
        )
        _assert_auth_error(bad_body, 400, "invalid_request")

        users_path.unlink()
        marker = "USERS_FILE_MARKER_DO_NOT_LOG"
        missing = await _login(
            client,
            auth_test_account.username,
            auth_test_account.password,
        )
        _assert_auth_error(missing, 503, "service_unavailable")
        assert marker not in caplog.text
        assert auth_test_account.password not in caplog.text
        assert auth_test_account.password_hash not in caplog.text
        assert "Authentication configuration error" in caplog.text
        _clear_login_rate_keys()

        users_path.write_text(f'{{"users":[ "{marker}"', encoding="utf-8")
        malformed = await _login(
            client,
            auth_test_account.username,
            auth_test_account.password,
        )
        _assert_auth_error(malformed, 503, "service_unavailable")
        assert marker not in malformed.text
        assert marker not in caplog.text
        assert auth_test_account.password not in caplog.text
        assert auth_test_account.password_hash not in caplog.text
        _clear_login_rate_keys()

        _write_users(
            users_path,
            [
                {
                    "username": auth_test_account.username,
                    "password_hash": auth_test_account.password_hash,
                },
                {
                    "username": auth_test_account.username,
                    "password_hash": auth_test_account.password_hash,
                },
            ],
        )
        duplicate = await _login(
            client,
            auth_test_account.username,
            auth_test_account.password,
        )
        _assert_auth_error(duplicate, 503, "service_unavailable")
        assert auth_test_account.password not in caplog.text
        assert auth_test_account.password_hash not in caplog.text


async def test_login_rate_limit_precedes_users_file_config_error(
    fastapi_app: FastAPI,
    tmp_path: Path,
    auth_test_account: TemporaryAuthAccount,
    login_clock: tuple[int, int],
    monkeypatch: MonkeyPatch,
) -> None:
    """Rate limit runs before users-file load (21st attempt is 429, not 503)."""
    _window, _retry_after = login_clock
    users_path = tmp_path / "missing-users.json"
    monkeypatch.setattr(settings, "auth_users_file", users_path)
    async with _client(fastapi_app, peer="127.0.0.5") as client:
        for _ in range(20):
            response = await _login(
                client,
                auth_test_account.username,
                auth_test_account.password,
            )
            _assert_auth_error(response, 503, "service_unavailable")
        limited = await _login(
            client,
            auth_test_account.username,
            auth_test_account.password,
        )
        _assert_auth_error(limited, 429, "rate_limited")


async def test_login_redis_unavailable_fails_closed_503_before_users_file(
    fastapi_app: FastAPI,
    tmp_path: Path,
    auth_test_account: TemporaryAuthAccount,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Redis errors fail closed 503 after body validation, before users file."""
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(settings, "auth_users_file", tmp_path / "missing.json")
    bad_pool = ConnectionPool.from_url(
        "redis://127.0.0.1:1/0",
        socket_connect_timeout=0.1,
        socket_timeout=0.1,
    )
    original_override = fastapi_app.dependency_overrides[get_redis_pool]
    fastapi_app.dependency_overrides[get_redis_pool] = lambda: bad_pool
    try:
        async with _client(fastapi_app, peer="127.0.0.6") as client:
            invalid = await client.post(
                "/api/auth/login",
                content=b"{bad",
                headers={"content-type": "application/json"},
            )
            _assert_auth_error(invalid, 400, "invalid_request")
            response = await _login(
                client,
                auth_test_account.username,
                auth_test_account.password,
            )
            _assert_auth_error(response, 503, "service_unavailable")
            assert auth_test_account.password not in response.text
            assert auth_test_account.password_hash not in response.text
            assert "Login rate limiter unavailable" in caplog.text
            assert "Authentication configuration error" not in caplog.text
            assert auth_test_account.password not in caplog.text
            assert auth_test_account.password_hash not in caplog.text
    finally:
        fastapi_app.dependency_overrides[get_redis_pool] = original_override
        await bad_pool.disconnect()


async def test_logout_revocation_idempotent_and_cookie_clearing(
    fastapi_app: FastAPI,
    auth_test_account: TemporaryAuthAccount,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: MonkeyPatch,
) -> None:
    """Logout revokes immediately, is idempotent, and clears the cookie."""
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(settings, "environment", "pytest")
    async with _client(fastapi_app, peer="127.0.0.7") as login_client:
        login_response = await _login(
            login_client,
            auth_test_account.username,
            auth_test_account.password,
        )
        assert login_response.status_code == 200
        token = _token_from_set_cookie(_set_cookie_header(login_response))
        assert (await login_client.get("/api/sessions")).status_code == 200

        logout_response = await login_client.post("/api/auth/logout")
        assert logout_response.status_code == 204
        assert logout_response.content == b""
        assert logout_response.headers["cache-control"] == "no-store"
        assert _set_cookie_header(logout_response) == (
            "atoms_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        )
        assert (await login_client.get("/api/sessions")).status_code == 401

    async with _client(fastapi_app, cookie=token) as old_client:
        old_sessions = await old_client.get("/api/sessions")
        _assert_auth_error(
            old_sessions,
            401,
            "not_authenticated",
            message="Authentication required.",
        )
        assert (await old_client.get("/api/auth/me")).status_code == 401
        second_logout = await old_client.post("/api/auth/logout")
        assert second_logout.status_code == 204
        assert _set_cookie_header(second_logout) == (
            "atoms_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        )

    async with _client(fastapi_app) as anonymous:
        no_cookie_logout = await anonymous.post("/api/auth/logout")
        assert no_cookie_logout.status_code == 204
        assert no_cookie_logout.headers["cache-control"] == "no-store"
        assert _set_cookie_header(no_cookie_logout) == (
            "atoms_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        )

        invalid_cookie_logout = await anonymous.post(
            "/api/auth/logout",
            headers={"cookie": f"{SESSION_COOKIE_NAME}=invalid-token"},
        )
        assert invalid_cookie_logout.status_code == 204
        assert _set_cookie_header(invalid_cookie_logout) == (
            "atoms_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
        )

    monkeypatch.setattr(settings, "environment", "production")
    async with _client(fastapi_app) as production_client:
        secure_logout = await production_client.post("/api/auth/logout")
        assert secure_logout.status_code == 204
        assert _set_cookie_header(secure_logout) == (
            "atoms_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0; Secure"
        )
    assert token not in caplog.text
    assert auth_test_account.password not in caplog.text
    assert auth_test_account.password_hash not in caplog.text


async def test_logout_redis_unavailable_503_keeps_cookie(
    fastapi_app: FastAPI,
    test_redis_pool: ConnectionPool,
    auth_test_account: TemporaryAuthAccount,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Logout Redis failure returns 503 and leaves the session/cookie valid."""
    caplog.set_level(logging.DEBUG)
    async with _client(fastapi_app, peer="127.0.0.8") as login_client:
        login_response = await _login(
            login_client,
            auth_test_account.username,
            auth_test_account.password,
        )
        assert login_response.status_code == 200
        token = _token_from_set_cookie(_set_cookie_header(login_response))
    bad_pool = ConnectionPool.from_url(
        "redis://127.0.0.1:1/0",
        socket_connect_timeout=0.1,
        socket_timeout=0.1,
    )
    original_override = fastapi_app.dependency_overrides[get_redis_pool]
    fastapi_app.dependency_overrides[get_redis_pool] = lambda: bad_pool
    try:
        async with _client(fastapi_app, cookie=token) as logged_in:
            response = await logged_in.post("/api/auth/logout")
            _assert_auth_error(response, 503, "service_unavailable")
            assert token not in caplog.text
            assert auth_test_account.password not in caplog.text
            assert auth_test_account.password_hash not in caplog.text
            assert "Authentication session store unavailable on logout" in caplog.text
            async with Redis(connection_pool=test_redis_pool) as redis:
                assert await redis.get(session_redis_key(token)) is not None
            assert (await logged_in.get("/api/sessions")).status_code == 200
            fastapi_app.dependency_overrides[get_redis_pool] = original_override
            assert (await logged_in.get("/api/auth/me")).status_code == 200
            restored = await logged_in.post("/api/auth/logout")
            assert restored.status_code == 204
    finally:
        fastapi_app.dependency_overrides[get_redis_pool] = original_override
        await bad_pool.disconnect()


async def test_me_states_expiry_logout_ambiguity_and_redis_down(  # noqa: PLR0915
    fastapi_app: FastAPI,
    test_redis_pool: ConnectionPool,
    auth_test_account: TemporaryAuthAccount,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """/me covers valid, missing, invalid, expired, logged-out, and 503."""
    caplog.set_level(logging.DEBUG)
    async with _client(fastapi_app, peer="127.0.0.9") as anonymous:
        missing = await anonymous.get("/api/auth/me")
        _assert_auth_error(
            missing,
            401,
            "not_authenticated",
            message="Authentication required.",
        )
        assert missing.json() == {
            "error": {
                "code": "not_authenticated",
                "message": "Authentication required.",
            },
        }

    async with _client(
        fastapi_app,
        cookie=secrets.token_urlsafe(32),
    ) as invalid:
        invalid_response = await invalid.get("/api/auth/me")
        _assert_auth_error(invalid_response, 401, "not_authenticated")

    async with _client(fastapi_app) as multi:
        multi_response = await multi.get(
            "/api/auth/me",
            headers={
                "cookie": (
                    f"{SESSION_COOKIE_NAME}=first-token; "
                    f"{SESSION_COOKIE_NAME}=second-token"
                ),
            },
        )
        _assert_auth_error(multi_response, 401, "not_authenticated")

    async with _client(fastapi_app, peer="127.0.0.9") as login_client:
        login_response = await _login(
            login_client,
            auth_test_account.username,
            auth_test_account.password,
        )
        assert login_response.status_code == 200
        token = _token_from_set_cookie(_set_cookie_header(login_response))
        me = await login_client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json() == {"user": {"username": auth_test_account.username}}
        assert me.headers["cache-control"] == "no-store"
        assert not me.headers.get_list("set-cookie")

        async with Redis(connection_pool=test_redis_pool) as redis:
            await redis.delete(session_redis_key(token))
        expired = await login_client.get("/api/auth/me")
        _assert_auth_error(expired, 401, "not_authenticated")
        protected_expired = await login_client.get("/api/sessions")
        _assert_auth_error(protected_expired, 401, "not_authenticated")

    async with _client(fastapi_app, peer="127.0.0.9") as login_client:
        relogin = await _login(
            login_client,
            auth_test_account.username,
            auth_test_account.password,
        )
        assert relogin.status_code == 200
        token = _token_from_set_cookie(_set_cookie_header(relogin))
        assert (await login_client.post("/api/auth/logout")).status_code == 204
    async with _client(fastapi_app, cookie=token) as logged_out:
        after_logout = await logged_out.get("/api/auth/me")
        _assert_auth_error(after_logout, 401, "not_authenticated")

    async with _client(fastapi_app, peer="127.0.0.9") as login_client:
        relogin = await _login(
            login_client,
            auth_test_account.username,
            auth_test_account.password,
        )
        assert relogin.status_code == 200
        valid_token = _token_from_set_cookie(_set_cookie_header(relogin))
    bad_pool = ConnectionPool.from_url(
        "redis://127.0.0.1:1/0",
        socket_connect_timeout=0.1,
        socket_timeout=0.1,
    )
    original_override = fastapi_app.dependency_overrides[get_redis_pool]
    fastapi_app.dependency_overrides[get_redis_pool] = lambda: bad_pool
    try:
        async with _client(fastapi_app, cookie=valid_token) as valid:
            unavailable = await valid.get("/api/auth/me")
            _assert_auth_error(unavailable, 503, "service_unavailable")
            assert valid_token not in caplog.text
            assert auth_test_account.password not in caplog.text
            assert auth_test_account.password_hash not in caplog.text
    finally:
        fastapi_app.dependency_overrides[get_redis_pool] = original_override
        await bad_pool.disconnect()


async def test_protected_rest_401_without_cookie_and_authenticated_ok(
    fastapi_app: FastAPI,
    dbsession: AsyncSession,
    isolated_data_dir: Path,
) -> None:
    """Every /api/* method needs auth; authenticated requests still work."""
    async with _client(fastapi_app, peer="127.0.0.10") as anonymous:
        before = int(
            await dbsession.scalar(select(func.count()).select_from(Session)) or 0,
        )
        protected = [
            ("GET", "/api/sessions"),
            ("POST", "/api/sessions"),
            ("PUT", "/api/sessions"),
            ("PATCH", "/api/sessions/x"),
            ("DELETE", "/api/sessions/x"),
            ("OPTIONS", "/api/sessions"),
            ("HEAD", "/api/sessions"),
            ("GET", "/api/sessions/not-a-uuid"),
            ("GET", f"/api/sessions/{uuid.uuid4()}/messages"),
            ("GET", f"/api/sessions/{uuid.uuid4()}/turns"),
            ("GET", f"/api/sessions/{uuid.uuid4()}/data"),
            ("POST", f"/api/sessions/{uuid.uuid4()}/publish"),
            ("POST", f"/api/sessions/{uuid.uuid4()}/delete"),
            ("POST", f"/api/sessions/{uuid.uuid4()}/plans/{uuid.uuid4()}/approve"),
            ("GET", "/api/echo/"),
            ("POST", "/api/echo/"),
            ("GET", "/api/dummy/"),
            ("GET", "/api/redis/?key=x"),
            ("GET", "/api/docs"),
            ("GET", "/api/openapi.json"),
            ("GET", "/api/_unknown"),
            ("GET", "/api/auth/login"),
            ("POST", "/api/auth/me"),
            ("GET", "/api/auth/logout"),
            ("POST", "/api/health"),
            ("HEAD", "/api/health"),
            ("GET", f"/api/public/sessions/{uuid.uuid4()}/data/submissions"),
        ]
        for method, path in protected:
            response = await anonymous.request(method, path)
            if method == "HEAD":
                assert response.status_code == 401
                assert response.headers["cache-control"] == "no-store"
                assert response.headers["content-type"].startswith(
                    "application/json",
                )
                assert "set-cookie" not in response.headers
            else:
                _assert_auth_error(
                    response,
                    401,
                    "not_authenticated",
                    message="Authentication required.",
                )
                assert "sessions" not in response.json()
        after = int(
            await dbsession.scalar(select(func.count()).select_from(Session)) or 0,
        )
        assert after == before == 0
        assert not (isolated_data_dir / "workspaces").exists()

        health = await anonymous.get("/api/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        internal = await anonymous.get("/internal/llm/v1/models")
        assert internal.status_code == 401
        assert internal.json()["error"]["code"] == "unauthorized"
        assert internal.json()["error"]["code"] != "not_authenticated"
        non_api = await anonymous.get("/p/nonexistent/")
        assert non_api.status_code == 404
        assert non_api.json()["error"]["code"] != "not_authenticated"

    async with _client(fastapi_app, cookie=current_test_session_token()) as authed:
        sessions = await authed.get("/api/sessions")
        assert sessions.status_code == 200
        assert sessions.json() == {"sessions": [], "limit": 10}
        created = await authed.post("/api/sessions", json={})
        assert created.status_code == 201
        session_id = created.json()["id"]
        assert (await authed.get(f"/api/sessions/{session_id}")).status_code == 200
        unknown_auth = await authed.get("/api/auth/does-not-exist")
        assert unknown_auth.status_code == 404
        assert unknown_auth.json()["error"]["code"] == "not_found"
        assert unknown_auth.headers["cache-control"] == "no-store"
        wrong_method = await authed.put("/api/auth/login", json={})
        assert wrong_method.status_code == 405
        assert wrong_method.json()["error"]["code"] == "method_not_allowed"
        assert wrong_method.headers["cache-control"] == "no-store"


async def test_public_health_and_data_post_unauthenticated_unchanged(
    fastapi_app: FastAPI,
    isolated_data_dir: Path,
) -> None:
    """Public health and canonical data POST remain usable without a cookie."""
    async with _client(
        fastapi_app,
        cookie=current_test_session_token(),
    ) as authed:
        created = await authed.post("/api/sessions", json={"title": "Public"})
        assert created.status_code == 201
        session_id = created.json()["id"]

    async with _client(fastapi_app, peer="127.0.0.11") as anonymous:
        health = await anonymous.get("/api/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        submitted = await anonymous.post(
            f"/api/public/sessions/{session_id}/data/submissions",
            json={"name": "public visitor"},
            headers={"content-type": "application/json"},
        )
        assert submitted.status_code == 201
        payload = submitted.json()
        assert set(payload) == {"ok", "id", "collection", "submitted_at"}
        assert payload["ok"] is True
        assert payload["collection"] == "submissions"
        assert submitted.headers["cache-control"] == "no-store"
        assert "set-cookie" not in submitted.headers
        storage_file = (
            isolated_data_dir / "session-storage" / session_id / "submissions.jsonl"
        )
        assert storage_file.is_file()

        bad_slug = await anonymous.post(
            f"/api/public/sessions/{session_id}/data/BadSlug",
            json={"a": 1},
            headers={"content-type": "application/json"},
        )
        _assert_auth_error(bad_slug, 400, "invalid_request")

        unknown_session = await anonymous.post(
            f"/api/public/sessions/{uuid.uuid4()}/data/submissions",
            json={"a": 1},
            headers={"content-type": "application/json"},
        )
        _assert_auth_error(unknown_session, 404, "session_not_found")


async def _raw_http(
    app: FastAPI,
    method: str,
    path: str,
    *,
    raw_path: str | None = None,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
    root_path: str = "",
) -> tuple[int, dict[str, str], bytes, list[dict[str, Any]]]:
    """Invoke the ASGI app directly with an exact decoded/raw path."""
    sent: list[dict[str, Any]] = []
    delivered = False

    async def receive() -> dict[str, Any]:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(dict(message))

    request_headers: list[tuple[bytes, bytes]] = [(b"host", b"test")]
    if body:
        request_headers.append((b"content-length", str(len(body)).encode()))
        request_headers.append((b"content-type", b"application/json"))
    for name, value in (headers or {}).items():
        request_headers.append((name.lower().encode(), value.encode("latin-1")))
    raw_bytes = (path if raw_path is None else raw_path).encode("latin-1")
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": raw_bytes,
        "query_string": b"",
        "root_path": root_path,
        "headers": request_headers,
        "client": ("127.0.0.1", 45678),
        "server": ("test", 80),
        "state": {},
        "app": app,
    }
    await app(scope, receive, send)
    start = next(
        message for message in sent if message["type"] == "http.response.start"
    )
    header_map = {
        name.decode("latin-1").lower(): value.decode("latin-1")
        for name, value in start.get("headers", [])
    }
    response_body = b"".join(
        message.get("body", b"")
        for message in sent
        if message["type"] == "http.response.body"
    )
    return int(start["status"]), header_map, response_body, sent


async def test_bypass_path_and_method_variants_are_denied(
    fastapi_app: FastAPI,
    dbsession: AsyncSession,
    isolated_data_dir: Path,
) -> None:
    """Non-canonical, encoded, slash/dot, and method variants never bypass."""
    session_id = str(uuid.uuid4())
    body = _login_body("unknown-" + secrets.token_hex(3), secrets.token_urlsafe(12))
    variants: list[tuple[str, str, str | None, bytes]] = [
        ("GET", "/api/sessions", None, b""),
        ("POST", "/api/sessions", None, b""),
        ("HEAD", "/api/sessions", None, b""),
        ("DELETE", f"/api/sessions/{session_id}", None, b""),
        ("OPTIONS", "/api/sessions", None, b""),
        ("GET", "/api//sessions", None, b""),
        ("GET", "/api///sessions", None, b""),
        ("GET", "/api/./sessions", None, b""),
        ("GET", "/api/health/../sessions", None, b""),
        ("GET", "/api/public/../sessions", None, b""),
        ("GET", "/api/../api/sessions", None, b""),
        ("GET", "//api/sessions", None, b""),
        ("GET", "/foo/../api/sessions", None, b""),
        ("GET", "/api/sessions/", None, b""),
        ("GET", "/api/sessions//", None, b""),
        ("GET", "/api/health/", None, b""),
        ("POST", "/api/auth/login/", None, body),
        ("POST", "/api/auth/logout/", None, b""),
        ("GET", "/api/auth/me/", None, b""),
        ("HEAD", "/api/health", None, b""),
        ("OPTIONS", "/api/health", None, b""),
        ("POST", "/api/health", None, b""),
        ("GET", "/api/auth/login", None, b""),
        ("POST", "/api/auth/me", None, b""),
        ("GET", "/api/auth/logout", None, b""),
        ("PUT", "/api/auth/login", None, body),
        ("DELETE", "/api/auth/me", None, b""),
        ("GET", f"/api/public/sessions/{session_id}/data/submissions", None, b""),
        ("POST", "/api/public/sessions/x/data/y/", None, b""),
        ("POST", "/api/public/sessions//data/y", None, b""),
        ("POST", "/api/public/../public/sessions/x/data/y", None, b""),
        ("GET", "/api/%2e%2e/sessions", None, b""),
        ("GET", "/api/health%2f..%2fsessions", None, b""),
        ("GET", "/api/public/%2e%2e/sessions", None, b""),
        ("GET", "/%61pi/sessions", None, b""),
        ("GET", "/api\\sessions", None, b""),
        ("POST", "/api//auth/login", None, body),
        ("GET", "/api/health/../api/health", None, b""),
        (
            "GET",
            "/api/health/../sessions",
            "/api/health%2F..%2Fsessions",
            b"",
        ),
    ]
    rows_before = int(
        await dbsession.scalar(select(func.count()).select_from(Session)) or 0,
    )
    for method, path, raw_path, request_body in variants:
        status, headers, response_body, sent = await _raw_http(
            fastapi_app,
            method,
            path,
            raw_path=raw_path,
            body=request_body,
        )
        assert status == 401, (method, path, status, response_body)
        assert headers.get("content-type", "").startswith("application/json")
        assert headers.get("cache-control") == "no-store"
        assert "set-cookie" not in headers
        payload = json.loads(response_body)
        assert payload == {
            "error": {
                "code": "not_authenticated",
                "message": "Authentication required.",
            },
        }
        assert all(
            message["type"] in {"http.response.start", "http.response.body"}
            for message in sent
        )
    rows_after = int(
        await dbsession.scalar(select(func.count()).select_from(Session)) or 0,
    )
    assert rows_after == rows_before == 0
    assert not (isolated_data_dir / "workspaces").exists()
    assert _keys("auth:session:*") == [session_redis_key(current_test_session_token())]

    status, headers, response_body, _sent = await _raw_http(
        fastapi_app,
        "GET",
        "/api/health",
    )
    assert status == 200
    assert json.loads(response_body) == {"status": "ok"}

    status, headers, response_body, _sent = await _raw_http(
        fastapi_app,
        "POST",
        "/api/public/sessions/x/data/y",
        body=b'{"a":1}',
    )
    assert status == 404
    assert json.loads(response_body)["error"]["code"] == "session_not_found"
    assert headers.get("cache-control") == "no-store"


async def _raw_ws(
    app: FastAPI,
    path: str,
    *,
    cookie: str | None = None,
    support_denial_extension: bool = True,
    root_path: str = "",
) -> list[dict[str, Any]]:
    """Invoke the ASGI app directly with an exact WebSocket scope."""
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "websocket.connect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(dict(message))

    headers = [(b"host", b"test")]
    if cookie is not None:
        headers.append((b"cookie", f"{SESSION_COOKIE_NAME}={cookie}".encode()))
    scope: dict[str, Any] = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "ws",
        "server": ("test", 80),
        "client": ("127.0.0.1", 1234),
        "root_path": root_path,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers,
        "subprotocols": [],
        "state": {},
        "extensions": (
            {"websocket.http.response": {}} if support_denial_extension else {}
        ),
        "app": app,
    }
    await app(scope, receive, send)
    return sent


def _ws_denial_payload(sent: list[dict[str, Any]]) -> tuple[int, dict[str, str], Any]:
    assert sent[0]["type"] == "websocket.http.response.start"
    status = int(sent[0]["status"])
    headers = {
        name.decode("latin-1").lower(): value.decode("latin-1")
        for name, value in sent[0].get("headers", [])
    }
    body = b"".join(
        message.get("body", b"")
        for message in sent
        if message["type"] == "websocket.http.response.body"
    )
    return status, headers, json.loads(body)


async def test_unauthenticated_websocket_denied_before_accept(
    fastapi_app: FastAPI,
) -> None:
    """Unauthenticated WS upgrades get HTTP 401 JSON before accept/no frames."""
    session_id = str(uuid.uuid4())
    paths = [
        f"/api/sessions/{session_id}/ws",
        f"/api//sessions/{session_id}/ws",
        f"/api/health/../sessions/{session_id}/ws",
        f"/api/public/../sessions/{session_id}/ws",
    ]
    for path in paths:
        sent = await _raw_ws(fastapi_app, path)
        status, headers, payload = _ws_denial_payload(sent)
        assert status == 401
        assert headers.get("cache-control") == "no-store"
        assert headers.get("content-type", "").startswith("application/json")
        assert payload == {
            "error": {
                "code": "not_authenticated",
                "message": "Authentication required.",
            },
        }
        assert all(
            message["type"]
            in {"websocket.http.response.start", "websocket.http.response.body"}
            for message in sent
        )

    sent = await _raw_ws(fastapi_app, paths[0], cookie=secrets.token_urlsafe(32))
    status, _headers, payload = _ws_denial_payload(sent)
    assert status == 401
    assert payload["error"]["code"] == "not_authenticated"

    fallback = await _raw_ws(
        fastapi_app,
        paths[0],
        support_denial_extension=False,
    )
    assert fallback == [{"type": "websocket.close", "code": 1008}]

    bad_pool = ConnectionPool.from_url(
        "redis://127.0.0.1:1/0",
        socket_connect_timeout=0.1,
        socket_timeout=0.1,
    )
    original_pool = fastapi_app.state.redis_pool
    fastapi_app.state.redis_pool = bad_pool
    try:
        sent = await _raw_ws(
            fastapi_app,
            paths[0],
            cookie=current_test_session_token(),
        )
    finally:
        fastapi_app.state.redis_pool = original_pool
        await bad_pool.disconnect()
    status, headers, payload = _ws_denial_payload(sent)
    assert status == 503
    assert headers.get("cache-control") == "no-store"
    assert payload["error"]["code"] == "service_unavailable"


def test_unauthenticated_websocket_denial_via_testclient() -> None:
    """TestClient observes HTTP 401 denial before upgrade for no-cookie WS."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with TestClient(app) as client:
        with (
            pytest.raises(WebSocketDenialResponse) as exc_info,
            client.websocket_connect(
                f"/api/sessions/{uuid.uuid4()}/ws",
            ) as websocket,
        ):
            websocket.receive_json()
        denial = exc_info.value
        assert denial.status_code == 401
        assert denial.json()["error"]["code"] == "not_authenticated"
        assert denial.headers.get("cache-control") == "no-store"


def test_authenticated_websocket_upgrade_still_works() -> None:
    """A valid session cookie still upgrades and receives the ready snapshot."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        created = client.post("/api/sessions", json={"title": "WS auth"})
        assert created.status_code == 201
        session_id = created.json()["id"]
        with client.websocket_connect(f"/api/sessions/{session_id}/ws") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready"
            assert ready["session"]["id"] == session_id


async def test_middleware_redis_unavailable_fails_closed_503(
    fastapi_app: FastAPI,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Protected HTTP requests fail closed 503 when middleware Redis is down."""
    caplog.set_level(logging.DEBUG)
    bad_pool = ConnectionPool.from_url(
        "redis://127.0.0.1:1/0",
        socket_connect_timeout=0.1,
        socket_timeout=0.1,
    )
    original_pool = fastapi_app.state.redis_pool
    fastapi_app.state.redis_pool = bad_pool
    try:
        async with _client(
            fastapi_app,
            cookie=current_test_session_token(),
        ) as client:
            response = await client.get("/api/sessions")
            _assert_auth_error(response, 503, "service_unavailable")
            assert current_test_session_token() not in caplog.text
            assert "Authentication session store unavailable" in caplog.text
    finally:
        fastapi_app.state.redis_pool = original_pool
        await bad_pool.disconnect()


async def test_login_unknown_and_known_wrong_same_pbkdf2_and_compare_paths(
    fastapi_app: FastAPI,
    auth_test_account: TemporaryAuthAccount,
    login_clock: tuple[int, int],
    monkeypatch: MonkeyPatch,
) -> None:
    """HTTP login runs PBKDF2 + compare_digest for unknown and wrong paths."""
    window, _retry_after = login_clock
    parsed = parse_password_hash(auth_test_account.password_hash)
    wrong_password = secrets.token_urlsafe(24)
    unknown_user = "unknown-" + secrets.token_hex(4)
    pbkdf2_calls: list[tuple[bytes, bytes, int, int]] = []
    original_pbkdf2 = auth_module.hashlib.pbkdf2_hmac

    def pbkdf2_spy(
        name: str,
        password_bytes: bytes,
        salt: bytes,
        iterations: int,
        dklen: int | None = None,
    ) -> bytes:
        pbkdf2_calls.append((password_bytes, salt, iterations, int(dklen or 0)))
        return original_pbkdf2(name, password_bytes, salt, iterations, dklen=dklen)

    compare_calls: list[tuple[bytes, bytes]] = []
    original_compare = hmac.compare_digest

    def compare_spy(left: bytes, right: bytes) -> bool:
        compare_calls.append((left, right))
        return original_compare(left, right)

    monkeypatch.setattr(auth_module.hashlib, "pbkdf2_hmac", pbkdf2_spy)
    monkeypatch.setattr(auth_module.hmac, "compare_digest", compare_spy)
    async with _client(fastapi_app, peer="127.0.0.20") as client:
        wrong = await _login(client, auth_test_account.username, wrong_password)
        assert wrong.status_code == 401
        wrong_pbkdf2 = pbkdf2_calls.pop()
        wrong_compare = compare_calls.pop()
        assert pbkdf2_calls == []
        assert compare_calls == []
        unknown = await _login(client, unknown_user, wrong_password)
        assert unknown.status_code == 401
        unknown_pbkdf2 = pbkdf2_calls.pop()
        unknown_compare = compare_calls.pop()
        assert pbkdf2_calls == []
        assert compare_calls == []
    assert wrong.json() == unknown.json()
    assert {name.lower(): value for name, value in wrong.headers.items()} == {
        name.lower(): value for name, value in unknown.headers.items()
    }
    assert wrong_pbkdf2[2] == unknown_pbkdf2[2] == parsed.iterations
    assert wrong_pbkdf2[3] == unknown_pbkdf2[3] == len(parsed.derived_key)
    assert len(wrong_pbkdf2[1]) == len(unknown_pbkdf2[1]) == len(parsed.salt)
    assert wrong_pbkdf2[1] == parsed.salt
    assert unknown_pbkdf2[1] != parsed.salt
    assert wrong_compare[1] == parsed.derived_key
    assert unknown_compare[1] == bytes(len(parsed.derived_key))
    rate_key = f"ratelimit:auth:login:127.0.0.20:{window}"
    assert _keys("ratelimit:auth:*") == [rate_key]
    assert _rate_value(rate_key) == 2


async def test_login_timing_unknown_vs_known_wrong_tolerant(
    fastapi_app: FastAPI,
    auth_test_account: TemporaryAuthAccount,
    login_clock: tuple[int, int],
) -> None:
    """Unknown/known-wrong HTTP login medians stay within a tolerant ratio.

    Five alternating requests from one frozen-window peer (10 attempts below
    the 20 limit, no reset needed) yield a stable median; the tolerance window
    is 0.25..4.0x and both medians must be at least 5 ms, while the legacy
    early return was <0.1 ms.
    """
    _window, _retry_after = login_clock
    wrong_password = secrets.token_urlsafe(24)
    unknown_user = "unknown-" + secrets.token_hex(4)
    unknown_times: list[int] = []
    known_times: list[int] = []
    async with _client(fastapi_app, peer="127.0.0.21") as client:
        for _ in range(5):
            started = time.perf_counter_ns()
            unknown = await _login(client, unknown_user, wrong_password)
            unknown_times.append(time.perf_counter_ns() - started)
            assert unknown.status_code == 401
            started = time.perf_counter_ns()
            known = await _login(
                client,
                auth_test_account.username,
                wrong_password,
            )
            known_times.append(time.perf_counter_ns() - started)
            assert known.status_code == 401
    unknown_median = statistics.median(unknown_times)
    known_median = statistics.median(known_times)
    assert unknown_median >= 5_000_000
    assert known_median >= 5_000_000
    ratio = unknown_median / known_median
    assert 0.25 <= ratio <= 4.0, f"API unknown/known timing ratio {ratio:.3f}"


async def test_login_extreme_iteration_config_returns_503_not_500_fast(
    fastapi_app: FastAPI,
    tmp_path: Path,
    auth_test_account: TemporaryAuthAccount,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Malformed/extreme iteration config maps to safe 503 quickly, never 500."""
    caplog.set_level(logging.DEBUG)
    users_path = tmp_path / "extreme-iterations.json"
    monkeypatch.setattr(settings, "auth_users_file", users_path)
    parts = auth_test_account.password_hash.split("$")
    salt_b64, digest_b64 = parts[2], parts[3]
    huge_digits = "9" * 5000
    cases = [
        huge_digits,
        "9" * 100_000,
        "a" * 5000,
        str(MAX_PBKDF2_ITERATIONS + 1),
        "999999999999",
        "0",
        "-1",
        "abc",
        "",
    ]

    def forbid_pbkdf2(*_args: Any, **_kwargs: Any) -> bytes:
        raise AssertionError("PBKDF2 must not run for invalid iteration config")

    monkeypatch.setattr(auth_module.hashlib, "pbkdf2_hmac", forbid_pbkdf2)
    async with _client(fastapi_app, peer="127.0.0.22") as client:
        for iterations_text in cases:
            _write_users(
                users_path,
                [
                    {
                        "username": auth_test_account.username,
                        "password_hash": (
                            f"pbkdf2_sha256${iterations_text}${salt_b64}${digest_b64}"
                        ),
                    },
                ],
            )
            started = time.perf_counter()
            response = await _login(
                client,
                auth_test_account.username,
                auth_test_account.password,
            )
            elapsed = time.perf_counter() - started
            assert elapsed < 1.0, f"iteration config login too slow: {elapsed:.3f}s"
            _assert_auth_error(
                response,
                503,
                "service_unavailable",
                message="The service is temporarily unavailable.",
            )
            assert "internal_error" not in response.text
            assert auth_test_account.username not in response.text
            assert auth_test_account.password not in response.text
            assert auth_test_account.password_hash not in response.text
            if iterations_text:
                assert iterations_text not in response.text
    assert "Authentication configuration error" in caplog.text
    assert huge_digits not in caplog.text
    assert "a" * 5000 not in caplog.text
    assert "Traceback" not in caplog.text
    assert "ValueError" not in caplog.text
    assert auth_test_account.password not in caplog.text
    assert auth_test_account.password_hash not in caplog.text


async def test_unhandled_500_auth_has_no_store_and_generic_body(  # noqa: PLR0915
    fastapi_app: FastAPI,
    auth_test_account: TemporaryAuthAccount,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: MonkeyPatch,
) -> None:
    """Unhandled route/middleware/dependency 500s on auth paths carry no-store."""
    caplog.set_level(logging.DEBUG)
    marker = "UNHANDLED_AUTH_SECRET_MARKER"
    expected_body = {
        "error": {
            "code": "internal_error",
            "message": "Internal server error.",
        },
    }

    async def auth_boom() -> None:
        raise RuntimeError(marker)

    async def auth_ok() -> dict[str, bool]:
        return {"ok": True}

    async def dummy_boom() -> None:
        raise RuntimeError(marker)

    fastapi_app.add_api_route("/api/auth/boom", auth_boom, methods=["GET"])
    fastapi_app.add_api_route("/api/auth/ok", auth_ok, methods=["GET"])
    fastapi_app.add_api_route("/api/dummy/boom", dummy_boom, methods=["GET"])

    async with _client(
        fastapi_app,
        peer="127.0.0.23",
        cookie=current_test_session_token(),
        raise_app_exceptions=False,
    ) as client:
        route_error = await client.get("/api/auth/boom")
    assert route_error.status_code == 500
    assert route_error.json() == expected_body
    assert route_error.headers.get("cache-control") == "no-store"
    assert "set-cookie" not in route_error.headers
    assert marker not in route_error.text
    assert "Traceback" not in route_error.text

    async def broken_session_lookup(*_args: Any, **_kwargs: Any) -> str | None:
        raise RuntimeError(marker)

    with monkeypatch.context() as mp:
        mp.setattr(
            auth_middleware_module,
            "get_auth_session_username",
            broken_session_lookup,
        )
        async with _client(
            fastapi_app,
            peer="127.0.0.24",
            cookie=current_test_session_token(),
            raise_app_exceptions=False,
        ) as client:
            middleware_error = await client.get("/api/auth/ok")
    assert middleware_error.status_code == 500
    assert middleware_error.json() == expected_body
    assert middleware_error.headers.get("cache-control") == "no-store"
    assert "set-cookie" not in middleware_error.headers
    assert marker not in middleware_error.text
    assert "Traceback" not in middleware_error.text

    def broken_pool() -> Any:
        raise RuntimeError(marker)

    original_override = fastapi_app.dependency_overrides[get_redis_pool]
    fastapi_app.dependency_overrides[get_redis_pool] = broken_pool
    try:
        async with _client(
            fastapi_app,
            peer="127.0.0.25",
            raise_app_exceptions=False,
        ) as client:
            dependency_error = await client.post(
                "/api/auth/login",
                json={
                    "username": auth_test_account.username,
                    "password": auth_test_account.password,
                },
            )
    finally:
        fastapi_app.dependency_overrides[get_redis_pool] = original_override
    assert dependency_error.status_code == 500
    assert dependency_error.json() == expected_body
    assert dependency_error.headers.get("cache-control") == "no-store"
    assert "set-cookie" not in dependency_error.headers
    assert marker not in dependency_error.text
    assert "Traceback" not in dependency_error.text
    assert auth_test_account.password not in dependency_error.text
    assert auth_test_account.password_hash not in dependency_error.text

    async with _client(
        fastapi_app,
        peer="127.0.0.26",
        cookie=current_test_session_token(),
        raise_app_exceptions=False,
    ) as client:
        dummy_error = await client.get("/api/dummy/boom")
    assert dummy_error.status_code == 500
    assert dummy_error.json() == expected_body
    assert "cache-control" not in dummy_error.headers

    async with _client(
        fastapi_app,
        peer="127.0.0.27",
        raise_app_exceptions=False,
    ) as client:
        explicit_error = await client.get("/api/auth/me")
    _assert_auth_error(
        explicit_error,
        401,
        "not_authenticated",
        message="Authentication required.",
    )
    # The app handlers log nothing containing the marker/credentials, including
    # any formatted exc_info tracebacks; a live uvicorn server additionally
    # logs Starlette's re-raised traceback at the server layer (expected;
    # outside these application loggers), while the HTTP response itself stays
    # generic with no traceback/secrets. Emit one positive application log
    # sample so the scoped assertions are exercised even when handlers log
    # nothing on the 500 paths.
    logging.getLogger("atoms_backend.auth_test_probe").info(
        "positive application log sample",
    )
    app_records = [
        record for record in caplog.records if record.name.startswith("atoms_backend")
    ]
    assert app_records
    app_log_text = "\n".join(record.getMessage() for record in app_records)
    assert "positive application log sample" in app_log_text
    app_exception_text = "\n".join(
        logging.Formatter().formatException(record.exc_info)
        for record in app_records
        if record.exc_info is not None
    )
    assert marker not in app_log_text
    assert "Traceback" not in app_log_text
    assert marker not in app_exception_text
    assert "Traceback" not in app_exception_text
    assert all(record.exc_info is None for record in app_records)
    assert marker not in caplog.text
    assert auth_test_account.password not in caplog.text
    assert auth_test_account.password_hash not in caplog.text
    assert current_test_session_token() not in caplog.text
    for error_response in (route_error, middleware_error, dependency_error):
        assert marker not in error_response.text
        assert "Traceback" not in error_response.text
        assert auth_test_account.password not in error_response.text
        assert auth_test_account.password_hash not in error_response.text
        assert current_test_session_token() not in error_response.text


async def test_root_path_public_data_endpoint_keeps_no_store(
    fastapi_app: FastAPI,
) -> None:
    """Root-prefixed public data responses still carry Cache-Control: no-store."""
    session_id = str(uuid.uuid4())
    status, headers, body, _sent = await _raw_http(
        fastapi_app,
        "POST",
        f"/prefix/api/public/sessions/{session_id}/data/submissions",
        root_path="/prefix",
        body=b'{"a":1}',
    )
    assert status == 404
    assert json.loads(body)["error"]["code"] == "session_not_found"
    assert headers.get("cache-control") == "no-store"
    assert headers.get("content-type", "").startswith("application/json")

    status, headers, _body, _sent = await _raw_http(
        fastapi_app,
        "GET",
        f"/prefix/api/public/sessions/{session_id}/data/submissions",
        root_path="/prefix",
        headers={
            "cookie": f"{SESSION_COOKIE_NAME}={current_test_session_token()}",
        },
    )
    assert status == 405
    assert headers.get("cache-control") == "no-store"

    # Non-data root-prefixed paths do not inherit data no-store.
    status, headers, _body, _sent = await _raw_http(
        fastapi_app,
        "GET",
        "/prefix/api/health",
        root_path="/prefix",
    )
    assert status == 200
    assert "cache-control" not in headers


async def test_root_path_api_scope_allowlist_and_lookalikes(
    fastapi_app: FastAPI,
    auth_test_account: TemporaryAuthAccount,
) -> None:
    """Non-empty ASGI root_path keeps /api fail-closed and allowlist working."""
    status, headers, body, _sent = await _raw_http(
        fastapi_app,
        "GET",
        "/api/sessions",
    )
    assert status == 401
    assert headers.get("cache-control") == "no-store"
    assert json.loads(body)["error"]["code"] == "not_authenticated"

    denied_variants: list[tuple[str, str, str | None]] = [
        ("GET", "/prefix/api/sessions", None),
        ("GET", "/prefix/api", None),
        ("GET", "/api/sessions", None),
        ("GET", "/prefix/api/auth/me", None),
        ("OPTIONS", "/prefix/api/sessions", None),
        ("GET", "/prefix//api/sessions", None),
        ("GET", "/prefix/api/healthx", None),
        ("GET", "/prefix/api/auth/login", None),
        ("GET", "/prefix/api/health/../sessions", None),
        ("GET", "/prefix/api/sessions/", None),
        ("GET", "/prefix/%61pi/sessions", None),
        ("GET", "/prefix/api/sessions", "/prefix/%61pi/sessions"),
    ]
    for method, path, raw_path in denied_variants:
        status, headers, body, sent = await _raw_http(
            fastapi_app,
            method,
            path,
            raw_path=raw_path,
            root_path="/prefix",
        )
        assert status == 401, (method, path, status, body)
        assert headers.get("cache-control") == "no-store"
        assert headers.get("content-type", "").startswith("application/json")
        assert "set-cookie" not in headers
        assert json.loads(body) == {
            "error": {
                "code": "not_authenticated",
                "message": "Authentication required.",
            },
        }
        assert all(
            message["type"] in {"http.response.start", "http.response.body"}
            for message in sent
        )

    for path in ("/api/health", "/prefix/api/health"):
        status, headers, body, _sent = await _raw_http(
            fastapi_app,
            "GET",
            path,
            root_path="/prefix",
        )
        assert status == 200
        assert json.loads(body) == {"status": "ok"}

    login_body = _login_body(
        auth_test_account.username,
        auth_test_account.password,
    )
    status, headers, body, _sent = await _raw_http(
        fastapi_app,
        "POST",
        "/prefix/api/auth/login",
        body=login_body,
        root_path="/prefix",
    )
    assert status == 200
    assert json.loads(body) == {"user": {"username": auth_test_account.username}}
    assert headers.get("cache-control") == "no-store"
    assert "set-cookie" in headers

    for lookalike in (
        "/prefixfoo/api/sessions",
        "/prefix/prefix/api/sessions",
    ):
        status, _headers, body, _sent = await _raw_http(
            fastapi_app,
            "GET",
            lookalike,
            root_path="/prefix",
        )
        assert status == 404
        assert json.loads(body)["error"]["code"] == "not_found"


async def test_root_path_websocket_denial(fastapi_app: FastAPI) -> None:
    """WebSocket /api upgrades stay fail-closed under non-empty root_path."""
    session_id = str(uuid.uuid4())
    paths = [
        (f"/prefix/api/sessions/{session_id}/ws", "/prefix"),
        (f"/api/sessions/{session_id}/ws", "/prefix"),
        ("/prefix/api/health", "/prefix"),
    ]
    for path, root_path in paths:
        sent = await _raw_ws(fastapi_app, path, root_path=root_path)
        status, headers, payload = _ws_denial_payload(sent)
        assert status == 401
        assert headers.get("cache-control") == "no-store"
        assert headers.get("content-type", "").startswith("application/json")
        assert payload == {
            "error": {
                "code": "not_authenticated",
                "message": "Authentication required.",
            },
        }
        assert all(
            message["type"]
            in {"websocket.http.response.start", "websocket.http.response.body"}
            for message in sent
        )


def test_authenticated_root_path_websocket_upgrade_still_works() -> None:
    """A valid session still upgrades under non-empty root_path."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with TestClient(app, root_path="/prefix") as client:
        authenticate_client(client)
        created = client.post("/prefix/api/sessions", json={"title": "WS root"})
        assert created.status_code == 201
        session_id = created.json()["id"]
        with client.websocket_connect(
            f"/prefix/api/sessions/{session_id}/ws",
        ) as ws:
            ready = ws.receive_json()
            assert ready["type"] == "ready"
            assert ready["session"]["id"] == session_id
