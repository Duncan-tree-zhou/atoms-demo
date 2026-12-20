"""Simple login-gate users file, password hashing, sessions, and rate limit.

All helpers are stdlib/Redis only. Password hashes and plaintext passwords are
never logged or returned in error messages; configuration errors expose only a
fixed, non-secret reason code.
"""

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import math
import secrets
import time
from collections.abc import Awaitable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from redis.asyncio import ConnectionPool, Redis

from atoms_backend.settings import REPO_ROOT

SESSION_COOKIE_NAME = "atoms_session"
AUTH_SESSION_KEY_PREFIX = "auth:session:"
AUTH_SESSION_TTL_SECONDS = 604800
AUTH_REDIS_TIMEOUT_SECONDS = 2.0

AUTH_RATE_LIMIT_KEY_PREFIX = "ratelimit:auth:login:"
AUTH_RATE_LIMIT_WINDOW_SECONDS = 60
AUTH_RATE_LIMIT_MAX_ATTEMPTS = 20
AUTH_RATE_LIMIT_KEY_TTL_SECONDS = 2 * AUTH_RATE_LIMIT_WINDOW_SECONDS

PBKDF2_SCHEME = "pbkdf2_sha256"
DEFAULT_PBKDF2_ITERATIONS = 600_000
MIN_PBKDF2_ITERATIONS = 600_000
# Hard upper bound on PBKDF2 iteration counts. The current contract hash uses
# 600k iterations; 5M leaves hardening headroom (~0.5 s single-threaded) while
# ensuring a malformed/typo'd users file cannot pin the event loop.
MAX_PBKDF2_ITERATIONS = 5_000_000
MAX_PBKDF2_ITERATION_DIGITS = len(str(MAX_PBKDF2_ITERATIONS))
MIN_SALT_BYTES = 16
MIN_DERIVED_KEY_BYTES = 32
MAX_USERNAME_LENGTH = 128
MAX_PASSWORD_LENGTH = 256
# Fixed, non-secret dummy parameters used only to equalize unknown-user login
# timing. They are never accepted as credentials.
DUMMY_PBKDF2_SALT = b"atoms-demo-dummy"

_AUTH_RATE_LIMIT_LUA = """
local count = redis.call('INCR', KEYS[1])
if count == 1 or redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""


class AuthConfigError(Exception):
    """Users-file configuration error with a safe non-secret reason code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class AuthStoreUnavailableError(RuntimeError):
    """Raised when the Redis auth/session/rate-limit store cannot be used."""


@dataclass(frozen=True, slots=True)
class ParsedPasswordHash:
    """Validated PBKDF2 password hash parameters."""

    iterations: int
    salt: bytes
    derived_key: bytes


@dataclass(frozen=True, slots=True)
class LoginRateLimitDecision:
    """Result of one login fixed-window attempt."""

    allowed: bool
    retry_after: int


def _decode_standard_base64(value: str) -> bytes | None:
    """Decode canonical standard base64 or return None."""
    if not value or not value.isascii():
        return None
    try:
        decoded = base64.b64decode(value.encode("ascii"), validate=True)
    except (binascii.Error, ValueError):
        return None
    if base64.b64encode(decoded).decode("ascii") != value:
        return None
    return decoded


def hash_password(
    password: str,
    *,
    iterations: int = DEFAULT_PBKDF2_ITERATIONS,
    salt: bytes | None = None,
) -> str:
    """Compute a contract-format PBKDF2-HMAC-SHA256 hash string.

    Pure helper suitable for out-of-band users-file generation. Uses a random
    salt of at least 16 bytes by default and a 32-byte derived key.
    """
    if not isinstance(password, str):
        raise TypeError("password must be a string")
    if iterations < MIN_PBKDF2_ITERATIONS:
        raise ValueError("iterations below supported minimum")
    if iterations > MAX_PBKDF2_ITERATIONS:
        raise ValueError("iterations above supported maximum")
    salt_bytes = secrets.token_bytes(MIN_SALT_BYTES) if salt is None else salt
    if len(salt_bytes) < MIN_SALT_BYTES:
        raise ValueError("salt too short")
    derived_key = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt_bytes,
        iterations,
        dklen=MIN_DERIVED_KEY_BYTES,
    )
    salt_b64 = base64.b64encode(salt_bytes).decode("ascii")
    hash_b64 = base64.b64encode(derived_key).decode("ascii")
    return f"{PBKDF2_SCHEME}${iterations}${salt_b64}${hash_b64}"


def _parse_iterations(iterations_text: str) -> int:
    """Validate decimal iteration digits/bounds before any int conversion DoS."""
    if not iterations_text:
        raise AuthConfigError("invalid_password_hash")
    if len(iterations_text) > MAX_PBKDF2_ITERATION_DIGITS:
        raise AuthConfigError("unsupported_password_hash_parameters")
    if not iterations_text.isascii() or not iterations_text.isdigit():
        raise AuthConfigError("invalid_password_hash")
    try:
        iterations = int(iterations_text)
    except (ValueError, OverflowError) as exc:
        raise AuthConfigError("invalid_password_hash") from exc
    if iterations < MIN_PBKDF2_ITERATIONS or iterations > MAX_PBKDF2_ITERATIONS:
        raise AuthConfigError("unsupported_password_hash_parameters")
    return iterations


def parse_password_hash(password_hash: str) -> ParsedPasswordHash:
    """Validate and parse one contract password-hash string."""
    if not isinstance(password_hash, str):
        raise AuthConfigError("invalid_password_hash")
    parts = password_hash.split("$")
    if len(parts) != 4:
        raise AuthConfigError("invalid_password_hash")
    scheme, iterations_text, salt_text, hash_text = parts
    if scheme != PBKDF2_SCHEME:
        raise AuthConfigError("unsupported_password_hash_scheme")
    iterations = _parse_iterations(iterations_text)
    salt = _decode_standard_base64(salt_text)
    derived_key = _decode_standard_base64(hash_text)
    if salt is None or derived_key is None:
        raise AuthConfigError("invalid_password_hash")
    if len(salt) < MIN_SALT_BYTES or len(derived_key) < MIN_DERIVED_KEY_BYTES:
        raise AuthConfigError("unsupported_password_hash_parameters")
    return ParsedPasswordHash(
        iterations=iterations,
        salt=salt,
        derived_key=derived_key,
    )


def verify_password(password: str, parsed_hash: ParsedPasswordHash) -> bool:
    """Verify a password against a parsed hash using constant-time compare."""
    try:
        password_bytes = password.encode("utf-8")
    except UnicodeEncodeError:
        return False
    derived_key = hashlib.pbkdf2_hmac(
        "sha256",
        password_bytes,
        parsed_hash.salt,
        parsed_hash.iterations,
        dklen=len(parsed_hash.derived_key),
    )
    return hmac.compare_digest(derived_key, parsed_hash.derived_key)


def _dummy_password_hash(
    users: Mapping[str, ParsedPasswordHash],
) -> ParsedPasswordHash:
    """Return non-secret dummy parameters matching the dominant credential.

    A single dummy verification cannot exactly match every entry when a users
    file mixes PBKDF2 parameters (iterations, salt length, derived-key length).
    Select the most common (dominant) parameter tuple across configured
    entries; deterministic ties pick the highest iteration count and lengths,
    independent of mapping order. The seeded/current single-config users file
    is uniform (600000/16/32), so behavior is unchanged there; heterogeneous
    files normalize unknown-user timing to the dominant account class instead
    of whichever account happens to be listed first.
    """
    counts: dict[tuple[int, int, int], int] = {}
    for parsed_hash in users.values():
        key = (
            parsed_hash.iterations,
            len(parsed_hash.salt),
            len(parsed_hash.derived_key),
        )
        counts[key] = counts.get(key, 0) + 1
    if not counts:
        return ParsedPasswordHash(
            iterations=DEFAULT_PBKDF2_ITERATIONS,
            salt=DUMMY_PBKDF2_SALT,
            derived_key=bytes(MIN_DERIVED_KEY_BYTES),
        )
    iterations, salt_length, key_length = max(
        counts,
        key=lambda item: (counts[item], item[0], item[1], item[2]),
    )
    return ParsedPasswordHash(
        iterations=iterations,
        salt=DUMMY_PBKDF2_SALT[:salt_length].ljust(salt_length, b"\x00"),
        derived_key=bytes(key_length),
    )


def authenticate_user(
    users: Mapping[str, ParsedPasswordHash],
    username: str,
    password: str,
) -> bool:
    """Return whether username/password matches one loaded users entry.

    Unknown usernames still run a dummy PBKDF2 verification with configured
    parameters and ``hmac.compare_digest`` so login timing does not reveal
    whether a username exists; the result is always rejected.
    """
    parsed_hash = users.get(username)
    if parsed_hash is None:
        verify_password(password, _dummy_password_hash(users))
        return False
    return verify_password(password, parsed_hash)


def resolve_auth_users_file(configured: Path) -> Path:
    """Resolve the configured users file; relative paths use the repo root."""
    return configured if configured.is_absolute() else REPO_ROOT / configured


def _parse_user_entry(entry: Any) -> tuple[str, ParsedPasswordHash]:
    """Validate one users-file entry without exposing its contents."""
    if not isinstance(entry, dict) or set(entry) != {
        "username",
        "password_hash",
    }:
        raise AuthConfigError("users_file_invalid_entry")
    username = entry.get("username")
    password_hash = entry.get("password_hash")
    if (
        not isinstance(username, str)
        or not username.strip()
        or len(username) > MAX_USERNAME_LENGTH
    ):
        raise AuthConfigError("users_file_invalid_username")
    try:
        username.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise AuthConfigError("users_file_invalid_username") from exc
    if not isinstance(password_hash, str):
        raise AuthConfigError("users_file_invalid_password_hash")
    return username, parse_password_hash(password_hash)


def load_users_file(path: Path) -> dict[str, ParsedPasswordHash]:
    """Read and validate the users file on every call.

    Raises :class:`AuthConfigError` with only a safe reason code; file
    contents, usernames, and hashes are never included.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise AuthConfigError("users_file_unreadable") from exc
    try:
        payload: Any = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        raise AuthConfigError("users_file_invalid_json") from exc
    if not isinstance(payload, dict) or set(payload) != {"users"}:
        raise AuthConfigError("users_file_invalid_shape")
    entries = payload.get("users")
    if not isinstance(entries, list):
        raise AuthConfigError("users_file_invalid_shape")
    users: dict[str, ParsedPasswordHash] = {}
    for entry in entries:
        username, parsed_hash = _parse_user_entry(entry)
        if username in users:
            raise AuthConfigError("users_file_duplicate_username")
        users[username] = parsed_hash
    return users


def extract_session_tokens(cookie_header_values: list[str]) -> list[str]:
    """Return non-empty atoms_session cookie values from Cookie headers."""
    tokens: list[str] = []
    for header in cookie_header_values:
        if not isinstance(header, str):
            continue
        for part in header.split(";"):
            name, separator, value = part.partition("=")
            if not separator or name.strip() != SESSION_COOKIE_NAME:
                continue
            token = value.strip()
            if len(token) >= 2 and token[0] == token[-1] == '"':
                token = token[1:-1]
            if token:
                tokens.append(token)
    return tokens


def hash_session_token(token: str) -> str:
    """Return the SHA-256 hex digest used as the Redis session key suffix."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_redis_key(token: str) -> str:
    """Return the Redis key for one opaque session token."""
    return f"{AUTH_SESSION_KEY_PREFIX}{hash_session_token(token)}"


def session_cookie_header(token: str, *, secure: bool) -> str:
    """Build the contract Set-Cookie value for a new session."""
    cookie = (
        f"{SESSION_COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; "
        f"Max-Age={AUTH_SESSION_TTL_SECONDS}"
    )
    return f"{cookie}; Secure" if secure else cookie


def clear_session_cookie_header(*, secure: bool) -> str:
    """Build the contract Set-Cookie value clearing the session cookie."""
    cookie = f"{SESSION_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
    return f"{cookie}; Secure" if secure else cookie


async def create_auth_session(pool: ConnectionPool, username: str) -> str:
    """Create a random >=256-bit session token and store it in Redis."""
    token = secrets.token_urlsafe(32)
    key = session_redis_key(token)
    try:
        async with asyncio.timeout(AUTH_REDIS_TIMEOUT_SECONDS):
            async with Redis(connection_pool=pool) as redis:
                stored: Any = await cast(
                    "Awaitable[Any]",
                    redis.set(key, username, ex=AUTH_SESSION_TTL_SECONDS),
                )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError("Session store unavailable.") from exc
    if not stored:
        raise AuthStoreUnavailableError("Session store unavailable.")
    return token


async def get_auth_session_username(
    pool: ConnectionPool,
    token: str,
) -> str | None:
    """Return the session username, None when absent/invalid, or raise."""
    key = session_redis_key(token)
    try:
        async with asyncio.timeout(AUTH_REDIS_TIMEOUT_SECONDS):
            async with Redis(connection_pool=pool) as redis:
                value: Any = await cast("Awaitable[Any]", redis.get(key))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError("Session store unavailable.") from exc
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if not isinstance(value, str) or not value:
        return None
    return value


async def delete_auth_session(pool: ConnectionPool, token: str) -> None:
    """Delete one Redis session key; raise when the store is unavailable."""
    key = session_redis_key(token)
    try:
        async with asyncio.timeout(AUTH_REDIS_TIMEOUT_SECONDS):
            async with Redis(connection_pool=pool) as redis:
                await cast("Awaitable[Any]", redis.delete(key))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError("Session store unavailable.") from exc


def _now() -> float:
    """Return current epoch seconds (indirection for deterministic tests)."""
    return time.time()


def compute_auth_rate_window(now: float | None = None) -> tuple[int, int]:
    """Return the fixed window index and positive Retry-After seconds."""
    current = _now() if now is None else now
    window = int(current // AUTH_RATE_LIMIT_WINDOW_SECONDS)
    reset_at = (window + 1) * AUTH_RATE_LIMIT_WINDOW_SECONDS
    retry_after = max(1, math.ceil(reset_at - current))
    return window, retry_after


def auth_login_rate_limit_key(client_ip: str, window: int) -> str:
    """Return the contract-style per-IP login rate-limit Redis key."""
    return f"{AUTH_RATE_LIMIT_KEY_PREFIX}{client_ip or 'unknown'}:{window}"


async def check_auth_login_rate_limit(
    pool: ConnectionPool,
    *,
    client_ip: str,
) -> LoginRateLimitDecision:
    """Atomically increment the per-IP login fixed-window counter."""
    window, retry_after = compute_auth_rate_window()
    key = auth_login_rate_limit_key(client_ip, window)
    try:
        async with asyncio.timeout(AUTH_REDIS_TIMEOUT_SECONDS):
            async with Redis(connection_pool=pool) as redis:
                evaluation = redis.eval(
                    _AUTH_RATE_LIMIT_LUA,
                    1,
                    key,
                    str(AUTH_RATE_LIMIT_KEY_TTL_SECONDS),
                )
                result: Any = await cast("Awaitable[Any]", evaluation)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError("Login rate limiter unavailable.") from exc
    try:
        count = int(result)
    except (TypeError, ValueError) as exc:
        raise AuthStoreUnavailableError(
            "Login rate limiter returned invalid data.",
        ) from exc
    return LoginRateLimitDecision(
        allowed=count <= AUTH_RATE_LIMIT_MAX_ATTEMPTS,
        retry_after=retry_after,
    )
