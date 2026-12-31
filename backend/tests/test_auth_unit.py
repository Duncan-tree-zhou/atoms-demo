"""Unit tests for PostgreSQL RBAC auth helpers, PBKDF2, Redis JSON sessions."""

import base64
import hashlib
import hmac
import json
import secrets
import statistics
import time
import uuid
from typing import Any

import pytest
from redis.asyncio import ConnectionPool, Redis

from atoms_backend.constants import UNINITIALIZED_PASSWORD_HASH_SENTINEL
from atoms_backend.db.models.user_model import User, UserRole
from atoms_backend.services import auth as auth_module
from atoms_backend.services.auth import (
    AUTH_RATE_LIMIT_WINDOW_SECONDS,
    AUTH_SESSION_TTL_SECONDS,
    DEFAULT_PBKDF2_ITERATIONS,
    MAX_PBKDF2_ITERATIONS,
    MIN_PBKDF2_ITERATIONS,
    AuthConfigError,
    ParsedPasswordHash,
    auth_login_rate_limit_key,
    clear_session_cookie_header,
    compute_auth_rate_window,
    create_auth_session,
    delete_auth_session,
    encode_redis_auth_session,
    extract_session_tokens,
    get_auth_session,
    hash_password,
    hash_session_token,
    parse_password_hash,
    parse_redis_auth_session,
    parse_user_state_cache,
    session_cookie_header,
    session_redis_key,
    verify_password,
    verify_user_password,
)
from atoms_backend.time_utils import utc_now
from atoms_backend.web.middleware import DataNoStoreMiddleware
from atoms_backend.web.request_paths import (
    canonical_route_path,
    is_admin_namespace,
    is_api_scope,
    is_auth_namespace,
    is_canonical_path,
    is_data_endpoint_path,
    is_data_endpoint_scope,
    is_public_data_submit_path,
    is_public_data_submit_scope,
    is_usage_endpoint_scope,
)
from tests.auth_helpers import TestAuthAccount


def _user_from_account(
    account: TestAuthAccount,
    *,
    is_active: bool = True,
    password_hash: str | None = None,
) -> User:
    now = utc_now()
    return User(
        id=account.id,
        username=account.username,
        password_hash=(
            password_hash if password_hash is not None else account.password_hash
        ),
        role=account.role,
        is_active=is_active,
        max_retained_sessions=account.max_retained_sessions,
        auth_version=account.auth_version,
        password_updated_at=now,
        last_login_at=None,
        created_at=now,
        updated_at=now,
    )


def test_hash_password_roundtrip_format_and_parameters() -> None:
    """The helper emits contract-format hashes and verifies constant-time."""
    password = secrets.token_urlsafe(24)
    first = hash_password(password)
    second = hash_password(password)
    assert first != second
    parsed = parse_password_hash(first)
    assert parsed.iterations >= 600000
    assert len(parsed.salt) >= 16
    assert len(parsed.derived_key) == 32
    assert verify_password(password, parsed)
    assert not verify_password(secrets.token_urlsafe(24), parsed)
    assert hash_session_token("token") == hashlib.sha256(b"token").hexdigest()

    with pytest.raises(ValueError):
        hash_password(password, iterations=599999)
    with pytest.raises(ValueError):
        hash_password(password, iterations=MAX_PBKDF2_ITERATIONS + 1)
    with pytest.raises(ValueError):
        hash_password(password, salt=b"short")
    explicit = hash_password(password, salt=b"x" * 16, iterations=600000)
    assert parse_password_hash(explicit).salt == b"x" * 16


def test_verify_password_uses_compare_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verification must call hmac.compare_digest."""
    password = secrets.token_urlsafe(24)
    parsed = parse_password_hash(hash_password(password))
    calls: list[tuple[bytes, bytes]] = []
    original = hmac.compare_digest

    def spy(left: bytes, right: bytes) -> bool:
        calls.append((left, right))
        return original(left, right)

    monkeypatch.setattr(auth_module.hmac, "compare_digest", spy)
    assert verify_password(password, parsed)
    assert calls


def test_verify_user_password_constant_time_across_unknown_sentinel_disabled(
    auth_test_account: TestAuthAccount,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unknown, sentinel-locked, disabled, and wrong-password all run PBKDF2."""
    parsed = parse_password_hash(auth_test_account.password_hash)
    salt_b64, digest_b64 = auth_test_account.password_hash.split("$")[2:]
    assert base64.b64encode(parsed.salt).decode("ascii") == salt_b64
    assert base64.b64encode(parsed.derived_key).decode("ascii") == digest_b64

    active_user = _user_from_account(auth_test_account, is_active=True)
    disabled_user = _user_from_account(auth_test_account, is_active=False)
    sentinel_user = _user_from_account(
        auth_test_account,
        is_active=True,
        password_hash=UNINITIALIZED_PASSWORD_HASH_SENTINEL,
    )
    wrong_password = secrets.token_urlsafe(24)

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

    # 1. Unknown user -> dummy PBKDF2
    assert not verify_user_password(None, wrong_password)
    assert len(pbkdf2_calls) == 1
    assert len(compare_calls) == 1
    unknown_pbkdf2 = pbkdf2_calls.pop()
    compare_calls.pop()
    assert unknown_pbkdf2[2] == DEFAULT_PBKDF2_ITERATIONS
    assert unknown_pbkdf2[3] == 32

    # 2. Unbootstrapped sentinel hash -> dummy PBKDF2, returns False (no error)
    assert not verify_user_password(sentinel_user, auth_test_account.password)
    assert len(pbkdf2_calls) == 1
    assert len(compare_calls) == 1
    pbkdf2_calls.pop()
    compare_calls.pop()

    # 3. Disabled user with CORRECT password -> still runs full PBKDF2, returns False
    assert not verify_user_password(disabled_user, auth_test_account.password)
    assert len(pbkdf2_calls) == 1
    assert len(compare_calls) == 1
    disabled_pbkdf2 = pbkdf2_calls.pop()
    compare_calls.pop()
    assert disabled_pbkdf2[1:] == (parsed.salt, parsed.iterations, 32)

    # 4. Active user with wrong password -> False
    assert not verify_user_password(active_user, wrong_password)
    assert len(pbkdf2_calls) == 1
    assert len(compare_calls) == 1
    pbkdf2_calls.pop()
    compare_calls.pop()

    # 5. Active user with correct password -> True
    assert verify_user_password(active_user, auth_test_account.password)
    assert len(pbkdf2_calls) == 1
    assert len(compare_calls) == 1


def test_unknown_vs_known_wrong_and_disabled_timing_tolerance(
    auth_test_account: TestAuthAccount,
) -> None:
    """Unknown, disabled, and known-wrong PBKDF2 timings stay within ratio."""
    active_user = _user_from_account(auth_test_account, is_active=True)
    disabled_user = _user_from_account(auth_test_account, is_active=False)
    wrong_password = secrets.token_urlsafe(24)
    unknown_times: list[int] = []
    known_times: list[int] = []
    disabled_times: list[int] = []
    for _ in range(5):
        started = time.perf_counter_ns()
        assert not verify_user_password(None, wrong_password)
        unknown_times.append(time.perf_counter_ns() - started)

        started = time.perf_counter_ns()
        assert not verify_user_password(active_user, wrong_password)
        known_times.append(time.perf_counter_ns() - started)

        started = time.perf_counter_ns()
        assert not verify_user_password(disabled_user, auth_test_account.password)
        disabled_times.append(time.perf_counter_ns() - started)

    ratio_unknown = statistics.median(unknown_times) / statistics.median(known_times)
    ratio_disabled = statistics.median(disabled_times) / statistics.median(known_times)
    assert 0.25 <= ratio_unknown <= 4.0, f"unknown/known ratio {ratio_unknown:.3f}"
    assert 0.25 <= ratio_disabled <= 4.0, f"disabled/known ratio {ratio_disabled:.3f}"


def test_parse_password_hash_iteration_bounds_and_safe_rejection(
    auth_test_account: TestAuthAccount,
) -> None:
    """Huge/malformed/out-of-range iterations are rejected fast as config error."""
    parts = auth_test_account.password_hash.split("$")
    salt_b64, digest_b64 = parts[2], parts[3]
    huge_digits = "9" * 5000
    long_non_digits = "a" * 5000
    invalid_iterations = [
        huge_digits,
        "9" * 100_000,
        long_non_digits,
        "a" * 100_000,
        str(MAX_PBKDF2_ITERATIONS + 1),
        "9" * 8,
        "0",
        "-1",
        "-600000",
        "",
        "abc",
        "600000x",
        "1.5",
        "+600000",
        " 600000",
        str(MIN_PBKDF2_ITERATIONS - 1),
    ]
    for iterations_text in invalid_iterations:
        candidate = f"pbkdf2_sha256${iterations_text}${salt_b64}${digest_b64}"
        started = time.perf_counter()
        with pytest.raises(AuthConfigError) as exc_info:
            parse_password_hash(candidate)
        elapsed = time.perf_counter() - started
        assert elapsed < 0.25, f"iteration parse too slow: {elapsed:.3f}s"
        message = str(exc_info.value)
        assert candidate not in message
        assert digest_b64 not in message
        assert auth_test_account.password not in message

    for valid_boundary in (MIN_PBKDF2_ITERATIONS, MAX_PBKDF2_ITERATIONS):
        parsed = parse_password_hash(
            f"pbkdf2_sha256${valid_boundary}${salt_b64}${digest_b64}",
        )
        assert parsed.iterations == valid_boundary


@pytest.mark.parametrize("error_type", [ValueError, OverflowError])
def test_parse_password_hash_maps_int_conversion_errors(
    error_type: type[Exception],
    auth_test_account: TestAuthAccount,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Int conversion errors are mapped to safe AuthConfigError, not 500."""
    parts = auth_test_account.password_hash.split("$")
    salt_b64, digest_b64 = parts[2], parts[3]
    candidate = f"pbkdf2_sha256$600000${salt_b64}${digest_b64}"

    def failing_int(_value: object) -> int:
        raise error_type("synthetic")

    caught: BaseException | None = None
    with monkeypatch.context() as mp:
        mp.setattr("builtins.int", failing_int)
        try:
            parse_password_hash(candidate)
        except Exception as exc:
            caught = exc
    assert isinstance(caught, AuthConfigError)


def test_request_paths_data_endpoint_scope_is_root_path_aware() -> None:
    """Data-endpoint classifiers strip root_path for prefixed and stripped paths."""
    assert is_data_endpoint_path("/api/sessions/s1/data")
    assert is_data_endpoint_path("/api/sessions/s1/data/")
    assert is_data_endpoint_path("/api//sessions//s1//data")
    assert is_data_endpoint_path("/api/public/sessions/s1/data/submissions")
    assert is_public_data_submit_path("/api/public/sessions/s1/data/submissions")
    assert not is_public_data_submit_path("/api/sessions/s1/data")
    assert not is_data_endpoint_path("/api/sessions/s1/data/extra")
    assert not is_data_endpoint_path("/api/health")

    assert is_admin_namespace({"path": "/api/admin/users"})
    assert is_admin_namespace({"path": "/api/admin/overview"})
    assert not is_admin_namespace({"path": "/api/sessions"})
    assert is_usage_endpoint_scope({"path": "/api/usage/sessions"})
    assert not is_usage_endpoint_scope({"path": "/api/sessions"})

    for scope in (
        {
            "root_path": "/prefix",
            "path": "/prefix/api/sessions/s1/data",
            "raw_path": b"/prefix/api/sessions/s1/data",
        },
        {
            "root_path": "/prefix",
            "path": "/api/sessions/s1/data",
            "raw_path": b"/api/sessions/s1/data",
        },
    ):
        assert is_data_endpoint_scope(scope)
    public_scope = {
        "root_path": "/prefix",
        "path": "/prefix/api/public/sessions/s1/data/submissions",
    }
    assert is_data_endpoint_scope(public_scope)
    assert is_public_data_submit_scope(public_scope)
    assert not is_data_endpoint_scope(
        {"root_path": "/prefix", "path": "/prefix/api/health"}
    )
    assert not is_public_data_submit_scope(
        {"root_path": "/prefix", "path": "/prefix/api/sessions/s1/data"},
    )
    assert not is_data_endpoint_scope(
        {"root_path": "/prefix", "path": "/prefix/api/sessions/s1/data/extra"},
    )


async def test_data_no_store_middleware_is_root_path_aware() -> None:
    """DataNoStoreMiddleware adds no-store for root-prefixed data endpoints."""

    async def downstream(
        scope: dict[str, Any],
        receive: Any,
        send: Any,
    ) -> None:
        del scope, receive
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            },
        )
        await send({"type": "http.response.body", "body": b"{}", "more_body": False})

    wrapped = DataNoStoreMiddleware(downstream)

    async def _call(path: str, root_path: str) -> dict[str, str]:
        messages: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            messages.append(dict(message))

        scope: dict[str, Any] = {
            "type": "http",
            "method": "GET",
            "path": path,
            "root_path": root_path,
            "headers": [],
        }
        await wrapped(scope, receive, send)
        start = next(
            message
            for message in messages
            if message.get("type") == "http.response.start"
        )
        return {
            str(name.decode("latin-1")).lower(): str(value.decode("latin-1"))
            for name, value in start["headers"]
        }

    assert (await _call("/prefix/api/sessions/s1/data", "/prefix")).get(
        "cache-control",
    ) == "no-store"
    assert (await _call("/api/sessions/s1/data", "/prefix")).get(
        "cache-control",
    ) == "no-store"
    assert (
        await _call(
            "/prefix/api/public/sessions/s1/data/submissions",
            "/prefix",
        )
    ).get("cache-control") == "no-store"
    assert "cache-control" not in await _call("/prefix/api/health", "/prefix")


@pytest.mark.parametrize(
    ("root_path", "path", "expected_api", "expected_auth"),
    [
        ("", "/api/sessions", True, False),
        ("", "/api/auth/login", True, True),
        ("", "/prefix/api/sessions", False, False),
        ("/prefix", "/api/sessions", True, False),
        ("/prefix", "/api/auth/login", True, True),
        ("/prefix", "/prefix/api/sessions", True, False),
        ("/prefix", "/prefix/api/auth/login", True, True),
        ("/prefix", "/prefix/api/health", True, False),
        ("/prefix", "/prefix//api/sessions", True, False),
        ("/prefix", "/prefix/%61pi/sessions", True, False),
        ("/prefix", "/prefix/api/authx", True, False),
        ("/prefix", "/prefixfoo/api/sessions", False, False),
        ("/prefix", "/prefix/prefix/api/sessions", False, False),
        ("/prefix/api", "/prefix/api/sessions", False, False),
        ("/prefix", "/prefix", False, False),
        ("/api", "/api/foo", False, False),
        ("/api", "/api/auth/login", False, False),
        ("/api", "/api/api/sessions", True, False),
        ("/api", "/api/api/auth/login", True, True),
    ],
)
def test_request_paths_root_path_scope_classification(
    root_path: str,
    path: str,
    expected_api: bool,
    expected_auth: bool,
) -> None:
    """Route-relative root_path stripping mirrors Starlette fail-closed scope."""
    scope = {
        "type": "http",
        "path": path,
        "raw_path": path.encode("latin-1"),
        "root_path": root_path,
        "method": "GET",
    }
    assert is_api_scope(scope) is expected_api
    assert is_auth_namespace(scope) is expected_auth
    if root_path and is_canonical_path(path) and path.startswith(f"{root_path}/"):
        assert canonical_route_path(scope) == path[len(root_path) :]


def test_cookie_headers_and_extraction() -> None:
    """Cookie builders/parser match the frozen attributes and edge cases."""
    assert (
        session_cookie_header("opaque", secure=False)
        == "atoms_session=opaque; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800"
    )
    assert (
        session_cookie_header("opaque", secure=True)
        == "atoms_session=opaque; Path=/; HttpOnly; SameSite=Lax; "
        "Max-Age=604800; Secure"
    )
    assert (
        clear_session_cookie_header(secure=False)
        == "atoms_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
    )
    assert (
        clear_session_cookie_header(secure=True)
        == "atoms_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0; Secure"
    )
    assert extract_session_tokens([]) == []
    assert extract_session_tokens(["other=1"]) == []
    assert extract_session_tokens(["atoms_session="]) == []
    assert extract_session_tokens(["foo=1; atoms_session=tok; bar=2"]) == ["tok"]
    assert extract_session_tokens(['atoms_session="quoted"']) == ["quoted"]
    assert extract_session_tokens(["atoms_session=a; atoms_session=b"]) == ["a", "b"]


def test_parse_password_hash_rejects_unsupported_formats(
    auth_test_account: TestAuthAccount,
) -> None:
    """Unknown schemes, weak parameters, and non-base64 are rejected."""
    parts = auth_test_account.password_hash.split("$")
    salt_b64, digest_b64 = parts[2], parts[3]
    short_salt = base64.b64encode(b"s" * 15).decode("ascii")
    short_digest = base64.b64encode(b"d" * 31).decode("ascii")
    cases = [
        "not-a-hash",
        UNINITIALIZED_PASSWORD_HASH_SENTINEL,
        f"pbkdf2_sha256$600000${salt_b64}${digest_b64}$extra",
        f"bcrypt$600000${salt_b64}${digest_b64}",
        f"pbkdf2_sha256$abc${salt_b64}${digest_b64}",
        f"pbkdf2_sha256$599999${salt_b64}${digest_b64}",
        f"pbkdf2_sha256$600000$!!!${digest_b64}",
        f"pbkdf2_sha256$600000$notb64${digest_b64}",
        f"pbkdf2_sha256$600000$@@@@${digest_b64}",
        f"pbkdf2_sha256$600000${salt_b64}${digest_b64}extra",
        f"pbkdf2_sha256$600000${short_salt}${digest_b64}",
        f"pbkdf2_sha256$600000${salt_b64}${short_digest}",
        f"pbkdf2_sha256$600000${salt_b64}${salt_b64}",
    ]
    for candidate in cases:
        with pytest.raises(AuthConfigError):
            parse_password_hash(candidate)


def test_parse_redis_auth_session_rejects_legacy_plain_strings_and_malformed() -> None:
    """Legacy plain-string Redis sessions and bad JSON payloads fail closed."""
    uid = uuid.uuid4()
    valid = json.dumps(
        {
            "user_id": str(uid),
            "username": "tester",
            "role": "user",
            "auth_version": 1,
        },
        separators=(",", ":"),
    )
    parsed = parse_redis_auth_session(valid.encode("utf-8"))
    assert parsed is not None
    assert parsed.user_id == uid
    assert parsed.username == "tester"
    assert parsed.role == UserRole.USER
    assert parsed.auth_version == 1

    for bad in (
        None,
        b"tester",
        "tester",
        b"",
        b"{not-json",
        b"[]",
        json.dumps(
            {
                "user_id": "not-a-uuid",
                "username": "tester",
                "role": "user",
                "auth_version": 1,
            },
        ),
        json.dumps(
            {
                "user_id": str(uid),
                "username": "tester",
                "role": "superadmin",
                "auth_version": 1,
            },
        ),
        json.dumps(
            {
                "user_id": str(uid),
                "username": "tester",
                "role": "user",
                "auth_version": 0,
            },
        ),
        json.dumps(
            {
                "user_id": str(uid),
                "username": "tester",
                "role": "user",
                "auth_version": True,
            },
        ),
        json.dumps(
            {
                "user_id": str(uid),
                "username": "",
                "role": "user",
                "auth_version": 1,
            },
        ),
    ):
        assert parse_redis_auth_session(bad) is None

    assert parse_user_state_cache(uid, b"tester") is None
    assert (
        parse_user_state_cache(
            uid,
            json.dumps(
                {
                    "is_active": "yes",
                    "role": "user",
                    "auth_version": 1,
                    "username": "tester",
                },
            ),
        )
        is None
    )


def test_rate_window_and_cookie_helper_constants() -> None:
    """Fixed-window math and key naming follow the contract shape."""
    now = 1_000_000_000.0
    window, retry_after = compute_auth_rate_window(now)
    assert window == int(now // AUTH_RATE_LIMIT_WINDOW_SECONDS)
    assert retry_after == 20
    assert (
        auth_login_rate_limit_key("203.0.113.9", window)
        == f"ratelimit:auth:login:203.0.113.9:{window}"
    )
    assert auth_login_rate_limit_key("", window).endswith(f":unknown:{window}")


async def test_session_store_hashes_token_stores_json_ttl_and_deletes(
    test_redis_pool: ConnectionPool,
    auth_test_account: TestAuthAccount,
) -> None:
    """Session tokens are opaque, hashed in Redis, compact JSON, 7-day TTL."""
    pool = test_redis_pool
    user = _user_from_account(auth_test_account)
    token_a = await create_auth_session(pool, user)
    token_b = await create_auth_session(pool, user)
    assert token_a != token_b
    assert len(token_a) >= 43
    key = session_redis_key(token_a)
    assert key == f"auth:session:{hashlib.sha256(token_a.encode()).hexdigest()}"
    assert token_a not in key
    async with Redis(connection_pool=pool) as redis:
        value = await redis.get(key)
        assert isinstance(value, bytes)
        assert value.decode("utf-8") == encode_redis_auth_session(user)
        decoded = json.loads(value.decode("utf-8"))
        assert decoded == {
            "user_id": str(user.id),
            "username": user.username,
            "role": user.role.value,
            "auth_version": user.auth_version,
        }
        ttl = await redis.ttl(key)
        assert AUTH_SESSION_TTL_SECONDS - 60 <= ttl <= AUTH_SESSION_TTL_SECONDS
        assert await redis.get(f"auth:session:{token_a}") is None
    loaded = await get_auth_session(pool, token_a)
    assert loaded is not None
    assert loaded.user_id == user.id
    assert loaded.username == user.username
    assert loaded.role == user.role
    assert loaded.auth_version == user.auth_version
    await delete_auth_session(pool, token_a)
    assert await get_auth_session(pool, token_a) is None
    await delete_auth_session(pool, "unknown-token")
    assert await get_auth_session(pool, "unknown-token") is None
    parsed: ParsedPasswordHash = parse_password_hash(auth_test_account.password_hash)
    assert parsed.iterations >= 600000
