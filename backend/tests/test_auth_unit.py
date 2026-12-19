"""Unit tests for the simple login-gate auth helpers and users file."""

import base64
import hashlib
import hmac
import json
import secrets
from pathlib import Path

import pytest
from redis.asyncio import ConnectionPool, Redis

from atoms_backend.services import auth as auth_module
from atoms_backend.services.auth import (
    AUTH_RATE_LIMIT_WINDOW_SECONDS,
    AUTH_SESSION_TTL_SECONDS,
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
