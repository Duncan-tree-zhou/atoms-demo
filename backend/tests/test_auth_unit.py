"""Unit tests for the simple login-gate auth helpers and users file."""

import base64
import hashlib
import hmac
import json
import secrets
import statistics
import time
from pathlib import Path
from typing import Any

import pytest
from redis.asyncio import ConnectionPool, Redis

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
    authenticate_user,
    clear_session_cookie_header,
    compute_auth_rate_window,
    create_auth_session,
    delete_auth_session,
    extract_session_tokens,
    get_auth_session_username,
    hash_password,
    hash_session_token,
    load_users_file,
    parse_password_hash,
    resolve_auth_users_file,
    session_cookie_header,
    session_redis_key,
    verify_password,
)
from atoms_backend.settings import DEFAULT_AUTH_USERS_FILE, REPO_ROOT
from atoms_backend.web.middleware import DataNoStoreMiddleware
from atoms_backend.web.request_paths import (
    canonical_route_path,
    is_api_scope,
    is_auth_namespace,
    is_canonical_path,
    is_data_endpoint_path,
    is_data_endpoint_scope,
    is_public_data_submit_path,
    is_public_data_submit_scope,
)
from tests.conftest import TemporaryAuthAccount


def test_seeded_auth_users_file_format_and_hash_only() -> None:
    """The committed seeded file has exactly one username and hash only."""
    path = REPO_ROOT / "backend" / "auth_users.json"
    assert path.is_file()
    assert path == DEFAULT_AUTH_USERS_FILE
    assert resolve_auth_users_file(Path("backend/auth_users.json")) == path
    raw = path.read_text(encoding="utf-8")
    assert '"password"' not in raw
    payload = json.loads(raw)
    assert set(payload) == {"users"}
    assert isinstance(payload["users"], list)
    assert len(payload["users"]) == 1
    entry = payload["users"][0]
    assert set(entry) == {"username", "password_hash"}
    assert entry["username"] == "tester"
    password_hash = entry["password_hash"]
    assert isinstance(password_hash, str)
    assert password_hash != entry["username"]
    parsed = parse_password_hash(password_hash)
    assert parsed.iterations >= 600000
    assert len(parsed.salt) >= 16
    assert len(parsed.derived_key) == 32
    users = load_users_file(path)
    assert set(users) == {"tester"}
    assert users["tester"] == parsed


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


def test_unknown_user_runs_dummy_pbkdf2_with_configured_parameters(
    auth_test_account: TemporaryAuthAccount,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unknown-user login runs PBKDF2 + compare_digest like known wrong."""
    parsed = parse_password_hash(auth_test_account.password_hash)
    users = {auth_test_account.username: parsed}
    salt_b64, digest_b64 = auth_test_account.password_hash.split("$")[2:]
    assert base64.b64encode(parsed.salt).decode("ascii") == salt_b64
    assert base64.b64encode(parsed.derived_key).decode("ascii") == digest_b64
    password = secrets.token_urlsafe(24)
    unknown = "unknown-" + secrets.token_hex(4)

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

    assert not authenticate_user(users, unknown, password)
    assert len(pbkdf2_calls) == 1
    assert len(compare_calls) == 1
    unknown_pbkdf2 = pbkdf2_calls.pop()
    unknown_compare = compare_calls.pop()
    assert unknown_pbkdf2[0] == password.encode("utf-8")
    assert unknown_pbkdf2[2] == parsed.iterations
    assert unknown_pbkdf2[3] == len(parsed.derived_key)
    assert len(unknown_pbkdf2[1]) == len(parsed.salt)
    assert unknown_pbkdf2[1] != parsed.salt
    assert unknown_compare[1] == bytes(len(parsed.derived_key))
    assert len(unknown_compare[0]) == len(parsed.derived_key)
    assert unknown_compare[0] != parsed.derived_key

    assert not authenticate_user(users, auth_test_account.username, password)
    assert len(pbkdf2_calls) == 1
    assert len(compare_calls) == 1
    known_pbkdf2 = pbkdf2_calls.pop()
    known_compare = compare_calls.pop()
    assert known_pbkdf2[1:] == (parsed.salt, parsed.iterations, 32)
    assert known_pbkdf2[2] == unknown_pbkdf2[2]
    assert known_pbkdf2[3] == unknown_pbkdf2[3]
    assert known_compare[1] == parsed.derived_key


def test_unknown_user_with_empty_users_uses_default_pbkdf2_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty users file still performs default-policy dummy verification."""
    pbkdf2_calls: list[tuple[int, int]] = []
    original_pbkdf2 = auth_module.hashlib.pbkdf2_hmac

    def pbkdf2_spy(
        name: str,
        password_bytes: bytes,
        salt: bytes,
        iterations: int,
        dklen: int | None = None,
    ) -> bytes:
        pbkdf2_calls.append((iterations, int(dklen or 0)))
        return original_pbkdf2(name, password_bytes, salt, iterations, dklen=dklen)

    monkeypatch.setattr(auth_module.hashlib, "pbkdf2_hmac", pbkdf2_spy)
    assert not authenticate_user(
        {},
        "unknown-" + secrets.token_hex(4),
        secrets.token_urlsafe(16),
    )
    assert pbkdf2_calls == [(DEFAULT_PBKDF2_ITERATIONS, 32)]


def test_unknown_user_dummy_parameters_follow_dominant_heterogeneous_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Heterogeneous users files select dominant parameters, not entry order."""
    minority = ParsedPasswordHash(
        iterations=700_000,
        salt=b"m" * 20,
        derived_key=b"k" * 40,
    )
    dominant = ParsedPasswordHash(
        iterations=DEFAULT_PBKDF2_ITERATIONS,
        salt=b"d" * 16,
        derived_key=b"z" * 32,
    )
    users = {
        "minority-first": minority,
        "dominant-a": dominant,
        "dominant-b": ParsedPasswordHash(
            iterations=DEFAULT_PBKDF2_ITERATIONS,
            salt=b"e" * 16,
            derived_key=b"y" * 32,
        ),
    }
    dummy = auth_module._dummy_password_hash(users)  # noqa: SLF001
    assert dummy.iterations == dominant.iterations == DEFAULT_PBKDF2_ITERATIONS
    assert len(dummy.salt) == len(dominant.salt) == 16
    assert dummy.salt != dominant.salt
    assert len(dummy.derived_key) == len(dominant.derived_key) == 32
    assert dummy.derived_key == bytes(32)

    # A tie is resolved deterministically toward the larger iteration config,
    # independent of insertion order.
    tied_a = {
        "low": ParsedPasswordHash(
            iterations=MIN_PBKDF2_ITERATIONS,
            salt=b"a" * 16,
            derived_key=bytes(32),
        ),
        "high": ParsedPasswordHash(
            iterations=MAX_PBKDF2_ITERATIONS,
            salt=b"b" * 16,
            derived_key=bytes(32),
        ),
    }
    tied_b = dict(reversed(list(tied_a.items())))
    assert auth_module._dummy_password_hash(tied_a).iterations == (  # noqa: SLF001
        MAX_PBKDF2_ITERATIONS
    )
    assert auth_module._dummy_password_hash(tied_b).iterations == (  # noqa: SLF001
        MAX_PBKDF2_ITERATIONS
    )

    password = secrets.token_urlsafe(24)
    pbkdf2_calls: list[tuple[bytes, int, int]] = []
    compare_calls: list[tuple[bytes, bytes]] = []
    original_compare = hmac.compare_digest

    def pbkdf2_spy(
        name: str,
        candidate_bytes: bytes,
        salt: bytes,
        iterations: int,
        dklen: int | None = None,
    ) -> bytes:
        del name, candidate_bytes
        pbkdf2_calls.append((salt, iterations, int(dklen or 0)))
        return b"Z" * int(dklen or 0)

    def compare_spy(left: bytes, right: bytes) -> bool:
        compare_calls.append((left, right))
        return original_compare(left, right)

    monkeypatch.setattr(auth_module.hashlib, "pbkdf2_hmac", pbkdf2_spy)
    monkeypatch.setattr(auth_module.hmac, "compare_digest", compare_spy)
    assert not authenticate_user(users, "unknown-" + secrets.token_hex(4), password)
    assert pbkdf2_calls == [
        (dummy.salt, DEFAULT_PBKDF2_ITERATIONS, 32),
    ]
    assert len(compare_calls) == 1
    assert compare_calls[0][0] == b"Z" * 32
    assert compare_calls[0][1] == bytes(32)
    assert compare_calls[0][0] != dummy.derived_key


def test_unknown_user_heterogeneous_timing_matches_dominant_tolerance(
    auth_test_account: TemporaryAuthAccount,
) -> None:
    """Unknown-user timing tracks the dominant entry in a mixed users file.

    The known-wrong account is present in ``users`` so its branch performs a
    real password verification. The first-listed minority uses the maximum
    iteration cap: first-entry dummy selection would make the unknown branch
    roughly 8x slower and exceed the 4.0x upper bound, while dominant selection
    keeps the ratio near 1x.
    """
    dominant = parse_password_hash(auth_test_account.password_hash)
    minority = ParsedPasswordHash(
        iterations=MAX_PBKDF2_ITERATIONS,
        salt=b"m" * 20,
        derived_key=b"k" * 32,
    )
    users = {
        "minority-first": minority,
        auth_test_account.username: dominant,
        "dominant-b": dominant,
    }
    wrong_password = secrets.token_urlsafe(24)
    unknown = "unknown-" + secrets.token_hex(4)
    unknown_times: list[int] = []
    known_times: list[int] = []
    for _ in range(5):
        started = time.perf_counter_ns()
        assert not authenticate_user(users, unknown, wrong_password)
        unknown_times.append(time.perf_counter_ns() - started)
        started = time.perf_counter_ns()
        assert not authenticate_user(
            users,
            auth_test_account.username,
            wrong_password,
        )
        known_times.append(time.perf_counter_ns() - started)
    ratio = statistics.median(unknown_times) / statistics.median(known_times)
    assert 0.25 <= ratio <= 4.0, f"heterogeneous timing ratio {ratio:.3f}"


def test_unknown_user_dummy_verification_timing_tolerance(
    auth_test_account: TemporaryAuthAccount,
) -> None:
    """Unknown and known-wrong PBKDF2 timings stay within a tolerant ratio.

    Five alternating in-process samples (no HTTP/rate-limit/Redis noise)
    keep the median stable on slow CI; the old early-return path was >1000x
    faster, so the 0.25..4.0 ratio window is meaningful and non-flaky.
    """
    parsed = parse_password_hash(auth_test_account.password_hash)
    users = {auth_test_account.username: parsed}
    wrong_password = secrets.token_urlsafe(24)
    unknown = "unknown-" + secrets.token_hex(4)
    unknown_times: list[int] = []
    known_times: list[int] = []
    for _ in range(5):
        started = time.perf_counter_ns()
        assert not authenticate_user(users, unknown, wrong_password)
        unknown_times.append(time.perf_counter_ns() - started)
        started = time.perf_counter_ns()
        assert not authenticate_user(
            users,
            auth_test_account.username,
            wrong_password,
        )
        known_times.append(time.perf_counter_ns() - started)
    ratio = statistics.median(unknown_times) / statistics.median(known_times)
    assert 0.25 <= ratio <= 4.0, f"unknown/known timing ratio {ratio:.3f}"


def test_parse_password_hash_iteration_bounds_and_safe_rejection(
    auth_test_account: TemporaryAuthAccount,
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
    auth_test_account: TemporaryAuthAccount,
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


def test_users_file_with_huge_iteration_digits_is_safe_config_error(
    tmp_path: Path,
    auth_test_account: TemporaryAuthAccount,
) -> None:
    """Huge iteration digits in users-file map to AuthConfigError with no leak."""
    parts = auth_test_account.password_hash.split("$")
    salt_b64, digest_b64 = parts[2], parts[3]
    path = tmp_path / "huge-iterations.json"
    marker = "9" * 5000
    path.write_text(
        json.dumps(
            {
                "users": [
                    {
                        "username": auth_test_account.username,
                        "password_hash": (
                            f"pbkdf2_sha256${marker}${salt_b64}${digest_b64}"
                        ),
                    },
                ],
            },
        ),
        encoding="utf-8",
    )
    with pytest.raises(AuthConfigError) as exc_info:
        load_users_file(path)
    message = str(exc_info.value)
    assert marker not in message
    assert digest_b64 not in message
    assert auth_test_account.password not in message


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
    tmp_path: Path,
    auth_test_account: TemporaryAuthAccount,
) -> None:
    """Unknown schemes, weak parameters, and non-base64 are rejected."""
    parts = auth_test_account.password_hash.split("$")
    salt_b64, digest_b64 = parts[2], parts[3]
    short_salt = base64.b64encode(b"s" * 15).decode("ascii")
    short_digest = base64.b64encode(b"d" * 31).decode("ascii")
    cases = [
        "not-a-hash",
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


def _invalid_content(
    case: str,
    password_hash: str,
) -> str | None:
    """Build a malformed users-file payload for a named validation case."""
    parts = password_hash.split("$")
    salt_b64, digest_b64 = parts[2], parts[3]
    short_salt = base64.b64encode(b"s" * 15).decode("ascii")
    short_digest = base64.b64encode(b"d" * 31).decode("ascii")
    marker = "CONFIG_MARKER_DO_NOT_LOG"
    entries: dict[str, str | int | list[object]] = {
        "missing": "",
        "invalid_json": f'{{"users": [ "{marker}"',
        "non_object_array": f'["{marker}"]',
        "non_object_string": f'"{marker}"',
        "missing_users": f'{{"extra": "{marker}"}}',
        "extra_top_key": f'{{"users": [], "extra": "{marker}"}}',
        "users_not_list": '{"users": {}}',
        "entry_not_object": f'{{"users": ["{marker}"]}}',
        "missing_password_hash": '{"users": [{"username": "u"}]}',
        "missing_username": f'{{"users": [{{"password_hash": "{password_hash}"}}]}}',
        "extra_entry_key": (
            '{"users": [{"username": "u", "password_hash": "'
            + password_hash
            + '", "extra": "'
            + marker
            + '"}]}'
        ),
        "empty_username": (
            f'{{"users": [{{"username": "", "password_hash": "{password_hash}"}}]}}'
        ),
        "long_username": (
            '{"users": [{"username": "'
            + "a" * 129
            + f'", "password_hash": "{password_hash}"}}]'
        ),
        "whitespace_username": (
            f'{{"users": [{{"username": "   ", "password_hash": "{password_hash}"}}]}}'
        ),
        "nonstring_username": (
            f'{{"users": [{{"username": 5, "password_hash": "{password_hash}"}}]}}'
        ),
        "nonstring_password_hash": (
            '{"users": [{"username": "u", "password_hash": 123}]}'
        ),
        "duplicate_username": (
            f'{{"users": [{{"username": "dup", "password_hash": "{password_hash}"}}, '
            f'{{"username": "dup", "password_hash": "{password_hash}"}}]}}'
        ),
        "wrong_scheme": (
            f'{{"users": [{{"username": "u", "password_hash": '
            f'"bcrypt$600000${salt_b64}${digest_b64}"}}]}}'
        ),
        "low_iterations": (
            f'{{"users": [{{"username": "u", "password_hash": '
            f'"pbkdf2_sha256$599999${salt_b64}${digest_b64}"}}]}}'
        ),
        "bad_base64": (
            f'{{"users": [{{"username": "u", "password_hash": '
            f'"pbkdf2_sha256$600000$***${digest_b64}"}}]}}'
        ),
        "short_salt": (
            f'{{"users": [{{"username": "u", "password_hash": '
            f'"pbkdf2_sha256$600000${short_salt}${digest_b64}"}}]}}'
        ),
        "short_digest": (
            f'{{"users": [{{"username": "u", "password_hash": '
            f'"pbkdf2_sha256$600000${salt_b64}${short_digest}"}}]}}'
        ),
        "surrogate_username": (
            f'{{"users": [{{"username": "\\ud800", '
            f'"password_hash": "{password_hash}"}}]}}'
        ),
    }
    if case in {"missing", "directory"}:
        return None
    if case == "invalid_json":
        return json.dumps({"users": [marker]})[:-2]
    if case == "non_object_array":
        return json.dumps([marker])
    if case == "non_object_string":
        return json.dumps(marker)
    return str(entries[case])


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "directory",
        "invalid_json",
        "non_object_array",
        "non_object_string",
        "missing_users",
        "extra_top_key",
        "users_not_list",
        "entry_not_object",
        "missing_password_hash",
        "missing_username",
        "extra_entry_key",
        "empty_username",
        "long_username",
        "whitespace_username",
        "nonstring_username",
        "nonstring_password_hash",
        "duplicate_username",
        "wrong_scheme",
        "low_iterations",
        "bad_base64",
        "short_salt",
        "short_digest",
        "surrogate_username",
    ],
)
def test_users_file_validation_rejects_bad_config(
    case: str,
    tmp_path: Path,
    auth_test_account: TemporaryAuthAccount,
) -> None:
    """Every malformed users-file shape raises a safe config error."""
    path = tmp_path / "auth_users.json"
    if case == "directory":
        path.mkdir()
    elif case != "missing":
        content = _invalid_content(
            case,
            auth_test_account.password_hash,
        )
        assert content is not None
        path.write_text(content, encoding="utf-8")
    with pytest.raises(AuthConfigError) as exc_info:
        load_users_file(path)
    assert auth_test_account.username not in str(exc_info.value)
    assert auth_test_account.password_hash not in str(exc_info.value)
    assert "CONFIG_MARKER_DO_NOT_LOG" not in str(exc_info.value)


def test_users_file_valid_empty_and_multiple_users(
    tmp_path: Path,
    auth_test_account: TemporaryAuthAccount,
) -> None:
    """Empty lists are valid; multiple unique users load for verification."""
    empty_path = tmp_path / "empty.json"
    empty_path.write_text('{"users": []}', encoding="utf-8")
    assert load_users_file(empty_path) == {}

    multi_path = tmp_path / "multi.json"
    other = "second-" + secrets.token_hex(4)
    multi_path.write_text(
        json.dumps(
            {
                "users": [
                    {
                        "username": auth_test_account.username,
                        "password_hash": auth_test_account.password_hash,
                    },
                    {
                        "username": other,
                        "password_hash": auth_test_account.password_hash,
                    },
                ],
            },
        ),
        encoding="utf-8",
    )
    users = load_users_file(multi_path)
    assert set(users) == {auth_test_account.username, other}
    assert authenticate_user(
        users,
        other,
        auth_test_account.password,
    )
    assert not authenticate_user(
        users,
        other,
        secrets.token_urlsafe(24),
    )
    assert not authenticate_user(
        users,
        "missing-" + secrets.token_hex(4),
        auth_test_account.password,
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


async def test_session_store_hashes_token_sets_ttl_and_deletes(
    test_redis_pool: ConnectionPool,
    auth_test_account: TemporaryAuthAccount,
) -> None:
    """Session tokens are opaque, hashed in Redis, 7-day TTL, revocable."""
    pool = test_redis_pool
    token_a = await create_auth_session(pool, auth_test_account.username)
    token_b = await create_auth_session(pool, auth_test_account.username)
    assert token_a != token_b
    assert len(token_a) >= 43
    key = session_redis_key(token_a)
    assert key == f"auth:session:{hashlib.sha256(token_a.encode()).hexdigest()}"
    assert token_a not in key
    async with Redis(connection_pool=pool) as redis:
        value = await redis.get(key)
        assert isinstance(value, bytes)
        assert value.decode("utf-8") == auth_test_account.username
        ttl = await redis.ttl(key)
        assert AUTH_SESSION_TTL_SECONDS - 60 <= ttl <= AUTH_SESSION_TTL_SECONDS
        assert await redis.get(f"auth:session:{token_a}") is None
    assert await get_auth_session_username(pool, token_a) == auth_test_account.username
    await delete_auth_session(pool, token_a)
    assert await get_auth_session_username(pool, token_a) is None
    await delete_auth_session(pool, "unknown-token")
    assert await get_auth_session_username(pool, "unknown-token") is None
    parsed: ParsedPasswordHash = parse_password_hash(auth_test_account.password_hash)
    assert parsed.iterations >= 600000
