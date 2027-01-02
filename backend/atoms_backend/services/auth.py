"""Multi-account RBAC auth, PBKDF2 hashing, Redis sessions, and rate limiting.

Password hashes, plaintext passwords, cookies, and session tokens are never
logged or returned in error messages.
"""

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import math
import re
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Any, cast

from redis.asyncio import ConnectionPool, Redis
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.models.user_model import User, UserRole

SESSION_COOKIE_NAME = "atoms_session"
AUTH_SESSION_KEY_PREFIX = "auth:session:"
AUTH_SESSION_TTL_SECONDS = 604800
AUTH_USER_STATE_KEY_PREFIX = "auth:user_state:"
AUTH_USER_STATE_TTL_SECONDS = 60
AUTH_REDIS_TIMEOUT_SECONDS = 2.0

AUTH_RATE_LIMIT_KEY_PREFIX = "ratelimit:auth:login:"
AUTH_RATE_LIMIT_WINDOW_SECONDS = 60
AUTH_RATE_LIMIT_MAX_ATTEMPTS = 20
AUTH_RATE_LIMIT_KEY_TTL_SECONDS = 2 * AUTH_RATE_LIMIT_WINDOW_SECONDS

AUTH_CHANGE_PASSWORD_RATE_LIMIT_KEY_PREFIX = "ratelimit:auth:change_password:"  # noqa: S105
AUTH_CHANGE_PASSWORD_RATE_LIMIT_MAX_ATTEMPTS = 10

AUTH_REGISTER_RATE_LIMIT_MIN_KEY_PREFIX = "ratelimit:auth:register:min:"
AUTH_REGISTER_RATE_LIMIT_MIN_WINDOW_SECONDS = 60
AUTH_REGISTER_RATE_LIMIT_MIN_MAX_ATTEMPTS = 5
AUTH_REGISTER_RATE_LIMIT_MIN_KEY_TTL_SECONDS = 120
AUTH_REGISTER_RATE_LIMIT_HR_KEY_PREFIX = "ratelimit:auth:register:hr:"
AUTH_REGISTER_RATE_LIMIT_HR_WINDOW_SECONDS = 3600
AUTH_REGISTER_RATE_LIMIT_HR_MAX_ATTEMPTS = 10
AUTH_REGISTER_RATE_LIMIT_HR_KEY_TTL_SECONDS = 7200

AUTH_INVITE_REQUEST_RATE_LIMIT_HR_KEY_PREFIX = "ratelimit:auth:invite_request:hr:"
AUTH_INVITE_REQUEST_RATE_LIMIT_HR_WINDOW_SECONDS = 3600
AUTH_INVITE_REQUEST_RATE_LIMIT_HR_MAX_ATTEMPTS = 3
AUTH_INVITE_REQUEST_RATE_LIMIT_HR_KEY_TTL_SECONDS = 7200
AUTH_INVITE_REQUEST_RATE_LIMIT_DAY_KEY_PREFIX = "ratelimit:auth:invite_request:day:"
AUTH_INVITE_REQUEST_RATE_LIMIT_DAY_WINDOW_SECONDS = 86400
AUTH_INVITE_REQUEST_RATE_LIMIT_DAY_MAX_ATTEMPTS = 5
AUTH_INVITE_REQUEST_RATE_LIMIT_DAY_KEY_TTL_SECONDS = 172800

PBKDF2_SCHEME = "pbkdf2_sha256"
DEFAULT_PBKDF2_ITERATIONS = 600_000
MIN_PBKDF2_ITERATIONS = 600_000
MAX_PBKDF2_ITERATIONS = 5_000_000
MAX_PBKDF2_ITERATION_DIGITS = len(str(MAX_PBKDF2_ITERATIONS))
MIN_SALT_BYTES = 16
MIN_DERIVED_KEY_BYTES = 32
MAX_USERNAME_LENGTH = 128
MAX_PASSWORD_LENGTH = 256
MIN_WEB_PASSWORD_LENGTH = 8
MAX_WEB_PASSWORD_LENGTH = 128
ADMIN_USERNAME_PATTERN = re.compile(r"\A[a-z0-9][a-z0-9._-]{1,63}\Z", re.ASCII)
# Fixed, non-secret dummy parameters used only to equalize unknown-user /
# locked-sentinel login timing. Never accepted as credentials.
DUMMY_PBKDF2_SALT = b"atoms-demo-dummy"

_AUTH_RATE_LIMIT_LUA = """
local count = redis.call('INCR', KEYS[1])
if count == 1 or redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""

_AUTH_DUAL_RATE_LIMIT_LUA = """
local c1 = redis.call('INCR', KEYS[1])
if c1 == 1 or redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
local c2 = redis.call('INCR', KEYS[2])
if c2 == 1 or redis.call('TTL', KEYS[2]) < 0 then
  redis.call('EXPIRE', KEYS[2], ARGV[2])
end
return {c1, c2}
"""


class AuthConfigError(Exception):
    """Password-hash format error with a safe non-secret reason code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class AuthStoreUnavailableError(RuntimeError):
    """Raised when the Redis or PostgreSQL auth store cannot be used."""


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


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    """Immutable authenticated user identity attached to request/WS scope."""

    id: uuid.UUID
    username: str
    role: UserRole
    auth_version: int


@dataclass(frozen=True, slots=True)
class RedisAuthSession:
    """Validated JSON session payload stored under ``auth:session:<hash>``."""

    user_id: uuid.UUID
    username: str
    role: UserRole
    auth_version: int


@dataclass(frozen=True, slots=True)
class CachedUserState:
    """Authoritative live user state cached at ``auth:user_state:<user_id>``."""

    user_id: uuid.UUID
    username: str
    role: UserRole
    is_active: bool
    auth_version: int


_DEFAULT_DUMMY_HASH = ParsedPasswordHash(
    iterations=DEFAULT_PBKDF2_ITERATIONS,
    salt=DUMMY_PBKDF2_SALT,
    derived_key=bytes(MIN_DERIVED_KEY_BYTES),
)


def serialize_auth_user(
    user: User | AuthenticatedUser,
    *,
    lifetime_tokens_used: int | None = None,
    max_total_tokens: int | None = None,
) -> dict[str, Any]:
    """Serialize an AuthUser dict matching docs/API_CONTRACT.md."""
    if isinstance(user, User):
        resolved_lifetime = (
            int(user.lifetime_tokens_used or 0)
            if lifetime_tokens_used is None
            else int(lifetime_tokens_used)
        )
        resolved_max = (
            (int(user.max_total_tokens) if user.max_total_tokens is not None else None)
            if max_total_tokens is None
            else int(max_total_tokens)
        )
    else:
        resolved_lifetime = int(lifetime_tokens_used or 0)
        resolved_max = int(max_total_tokens) if max_total_tokens is not None else None
    return {
        "id": str(user.id),
        "username": user.username,
        "role": user.role.value,
        "lifetime_tokens_used": resolved_lifetime,
        "max_total_tokens": resolved_max,
    }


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
    """Compute a contract-format PBKDF2-HMAC-SHA256 hash string."""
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


def verify_user_password(user: User | None, password: str) -> bool:
    """Verify credentials with constant-time PBKDF2 regardless of user state.

    Unknown users, unbootstrapped sentinel hashes, wrong passwords, and
    disabled accounts (``is_active == False``) all run a full PBKDF2 derivation
    and ``hmac.compare_digest`` before returning ``False``.
    """
    if user is None:
        verify_password(password, _DEFAULT_DUMMY_HASH)
        return False
    try:
        parsed = parse_password_hash(user.password_hash)
    except AuthConfigError:
        verify_password(password, _DEFAULT_DUMMY_HASH)
        return False
    matched = verify_password(password, parsed)
    return bool(matched and user.is_active)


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


def user_state_redis_key(user_id: uuid.UUID | str) -> str:
    """Return the Redis key for one user's live auth state cache."""
    return f"{AUTH_USER_STATE_KEY_PREFIX}{user_id}"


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


def encode_redis_auth_session(user: User | AuthenticatedUser) -> str:
    """Encode the compact JSON Redis value for an active login session."""
    return json.dumps(
        {
            "user_id": str(user.id),
            "username": user.username,
            "role": user.role.value,
            "auth_version": int(user.auth_version),
        },
        separators=(",", ":"),
    )


def normalize_admin_username(raw: object) -> str | None:
    """Normalize and validate an admin-created username per API_CONTRACT.md."""
    if not isinstance(raw, str):
        return None
    trimmed = raw.strip()
    if not trimmed or not trimmed.isascii():
        return None
    normalized = trimmed.lower()
    if ADMIN_USERNAME_PATTERN.match(normalized) is None:
        return None
    return normalized


def validate_web_password(raw: object) -> str | None:
    """Validate a Web API password (8..128 UTF-8 code points, non-blank)."""
    if not isinstance(raw, str):
        return None
    if not (MIN_WEB_PASSWORD_LENGTH <= len(raw) <= MAX_WEB_PASSWORD_LENGTH):
        return None
    if raw.strip() == "":
        return None
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return raw


def encode_user_state_cache(user: User | CachedUserState) -> str:
    """Encode the compact JSON Redis value for ``auth:user_state:<user_id>``."""
    return json.dumps(
        {
            "is_active": bool(user.is_active),
            "role": user.role.value,
            "auth_version": int(user.auth_version),
            "username": user.username,
        },
        separators=(",", ":"),
    )


def _parse_positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _decode_json_dict(raw: object) -> dict[str, Any] | None:
    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    elif isinstance(raw, str):
        text = raw
    else:
        return None
    if not text or not text.startswith("{"):
        return None
    try:
        payload: Any = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def parse_redis_auth_session(raw: object) -> RedisAuthSession | None:
    """Parse a Redis session value; legacy plain strings fail closed (None)."""
    payload = _decode_json_dict(raw)
    if payload is None:
        return None
    raw_user_id = payload.get("user_id")
    username = payload.get("username")
    raw_role = payload.get("role")
    auth_version = _parse_positive_int(payload.get("auth_version"))
    if (
        not isinstance(raw_user_id, str)
        or not isinstance(username, str)
        or not username
        or len(username) > MAX_USERNAME_LENGTH
        or not isinstance(raw_role, str)
        or auth_version is None
    ):
        return None
    try:
        user_id = uuid.UUID(raw_user_id)
        role = UserRole(raw_role)
    except ValueError:
        return None
    return RedisAuthSession(
        user_id=user_id,
        username=username,
        role=role,
        auth_version=auth_version,
    )


def parse_user_state_cache(
    user_id: uuid.UUID,
    raw: object,
) -> CachedUserState | None:
    """Parse a cached ``auth:user_state:<user_id>`` JSON value."""
    payload = _decode_json_dict(raw)
    if payload is None:
        return None
    is_active = payload.get("is_active")
    raw_role = payload.get("role")
    auth_version = _parse_positive_int(payload.get("auth_version"))
    username = payload.get("username")
    if (
        not isinstance(is_active, bool)
        or not isinstance(raw_role, str)
        or auth_version is None
        or not isinstance(username, str)
        or not username
    ):
        return None
    try:
        role = UserRole(raw_role)
    except ValueError:
        return None
    return CachedUserState(
        user_id=user_id,
        username=username,
        role=role,
        is_active=is_active,
        auth_version=auth_version,
    )


async def create_auth_session(pool: ConnectionPool, user: User) -> str:
    """Create a random >=256-bit session token and store its JSON payload in Redis."""
    token = secrets.token_urlsafe(32)
    key = session_redis_key(token)
    payload = encode_redis_auth_session(user)
    try:
        async with asyncio.timeout(AUTH_REDIS_TIMEOUT_SECONDS):
            async with Redis(connection_pool=pool) as redis:
                stored: Any = await cast(
                    "Awaitable[Any]",
                    redis.set(key, payload, ex=AUTH_SESSION_TTL_SECONDS),
                )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError("Session store unavailable.") from exc
    if not stored:
        raise AuthStoreUnavailableError("Session store unavailable.")
    return token


async def get_auth_session(
    pool: ConnectionPool,
    token: str,
) -> RedisAuthSession | None:
    """Return the parsed JSON session, None when absent/invalid/legacy, or raise."""
    key = session_redis_key(token)
    try:
        async with asyncio.timeout(AUTH_REDIS_TIMEOUT_SECONDS):
            async with Redis(connection_pool=pool) as redis:
                value: Any = await cast("Awaitable[Any]", redis.get(key))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError("Session store unavailable.") from exc
    return parse_redis_auth_session(value)


async def delete_auth_session_by_hash(pool: ConnectionPool, token_hash: str) -> None:
    """Delete one Redis session key by SHA-256 token hash; raise if unavailable."""
    key = f"{AUTH_SESSION_KEY_PREFIX}{token_hash}"
    try:
        async with asyncio.timeout(AUTH_REDIS_TIMEOUT_SECONDS):
            async with Redis(connection_pool=pool) as redis:
                await cast("Awaitable[Any]", redis.delete(key))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError("Session store unavailable.") from exc


async def delete_auth_session(pool: ConnectionPool, token: str) -> None:
    """Delete one Redis session key; raise when the store is unavailable."""
    await delete_auth_session_by_hash(pool, hash_session_token(token))


_CONDITIONAL_SET_USER_STATE_LUA = """
local existing = redis.call('GET', KEYS[1])
local new_payload = ARGV[1]
local new_av = tonumber(ARGV[2])
local new_active = (ARGV[3] == '1')
local ttl = tonumber(ARGV[4])
if existing then
    local ok, parsed = pcall(cjson.decode, existing)
    if ok and type(parsed) == 'table' then
        local cur_av = tonumber(parsed['auth_version'])
        local cur_active = parsed['is_active']
        if cur_av ~= nil and type(cur_active) == 'boolean' then
            if cur_av > new_av then
                return {0, existing}
            end
            if cur_av == new_av and (not cur_active) and new_active then
                return {0, existing}
            end
        end
    end
end
redis.call('SET', KEYS[1], new_payload, 'EX', ttl)
return {1, new_payload}
"""


async def write_user_state_cache_if_fresh(
    pool: ConnectionPool,
    user: User | CachedUserState,
) -> tuple[bool, CachedUserState]:
    """Atomically write ``auth:user_state:<user_id>`` unless Redis has newer state.

    Used by all Redis user-state and tombstone writers (cache-miss fills,
    login priming, self-service password change, admin user lifecycle routes,
    and out-of-process CLI) so a stale DB snapshot can never overwrite a
    higher ``auth_version`` or flip ``is_active: false`` back to ``true`` at
    an equal version.

    Returns ``(written, effective_state)``. When ``written`` is ``False``,
    ``effective_state`` is the newer/revoked state already stored in Redis.
    """
    user_id = user.user_id if isinstance(user, CachedUserState) else user.id
    key = user_state_redis_key(user_id)
    payload = encode_user_state_cache(user)
    new_av = str(int(user.auth_version))
    new_active = "1" if user.is_active else "0"
    ttl = str(AUTH_USER_STATE_TTL_SECONDS)
    try:
        async with asyncio.timeout(AUTH_REDIS_TIMEOUT_SECONDS):
            async with Redis(connection_pool=pool) as redis:
                result: Any = await cast(
                    "Awaitable[Any]",
                    redis.eval(
                        _CONDITIONAL_SET_USER_STATE_LUA,
                        1,
                        key,
                        payload,
                        new_av,
                        new_active,
                        ttl,
                    ),
                )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError("User state store unavailable.") from exc

    if not isinstance(result, (list, tuple)) or len(result) != 2:
        raise AuthStoreUnavailableError("User state store unavailable.")
    written = int(result[0]) == 1
    if written:
        return (
            True,
            CachedUserState(
                user_id=user_id,
                username=user.username,
                role=user.role,
                is_active=bool(user.is_active),
                auth_version=int(user.auth_version),
            ),
        )
    existing_state = parse_user_state_cache(user_id, result[1])
    if existing_state is None:
        raise AuthStoreUnavailableError("User state store unavailable.")
    return False, existing_state


async def delete_user_state_cache(
    pool: ConnectionPool,
    user_id: uuid.UUID | str,
) -> None:
    """Delete ``auth:user_state:<user_id>`` from Redis."""
    key = user_state_redis_key(user_id)
    try:
        async with asyncio.timeout(AUTH_REDIS_TIMEOUT_SECONDS):
            async with Redis(connection_pool=pool) as redis:
                await cast("Awaitable[Any]", redis.delete(key))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError("User state store unavailable.") from exc


async def get_live_user_state(
    pool: ConnectionPool,
    db_session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None,
    user_id: uuid.UUID,
    *,
    db_session: AsyncSession | None = None,
) -> CachedUserState | None:
    """Load live user state from Redis, falling back to PostgreSQL on miss."""
    key = user_state_redis_key(user_id)
    try:
        async with asyncio.timeout(AUTH_REDIS_TIMEOUT_SECONDS):
            async with Redis(connection_pool=pool) as redis:
                raw: Any = await cast("Awaitable[Any]", redis.get(key))
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError("User state store unavailable.") from exc

    cached = parse_user_state_cache(user_id, raw)
    if cached is not None:
        return cached

    user: User | None
    try:
        if db_session is not None:
            user = await db_session.get(User, user_id)
        elif db_session_factory is not None:
            async with db_session_factory() as db:
                user = await db.get(User, user_id)
        else:
            raise AuthStoreUnavailableError("Database store unavailable.")
    except AuthStoreUnavailableError:
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError("Database store unavailable.") from exc

    if user is None:
        return None
    _written, effective_state = await write_user_state_cache_if_fresh(pool, user)
    return effective_state


async def resolve_authenticated_session(
    pool: ConnectionPool,
    db_session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None,
    token: str,
    *,
    db_session: AsyncSession | None = None,
) -> tuple[AuthenticatedUser, str] | None:
    """Validate cookie token against Redis session AND live user state cache."""
    session = await get_auth_session(pool, token)
    if session is None:
        return None
    state = await get_live_user_state(
        pool,
        db_session_factory,
        session.user_id,
        db_session=db_session,
    )
    if (
        state is None
        or not state.is_active
        or state.auth_version != session.auth_version
        or state.role != session.role
    ):
        return None
    auth_user = AuthenticatedUser(
        id=state.user_id,
        username=state.username,
        role=state.role,
        auth_version=state.auth_version,
    )
    return auth_user, hash_session_token(token)


async def validate_active_user_state(
    pool: ConnectionPool,
    db_session_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]] | None,
    *,
    user_id: uuid.UUID,
    role: UserRole,
    auth_version: int,
) -> bool:
    """Re-verify live user state for active WebSocket inbound frames."""
    state = await get_live_user_state(pool, db_session_factory, user_id)
    return bool(
        state is not None
        and state.is_active
        and state.auth_version == auth_version
        and state.role == role,
    )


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


def auth_change_password_rate_limit_key(
    user_id: uuid.UUID | str,
    client_ip: str,
    window: int,
) -> str:
    """Return the contract-style per-(user, IP) change-password rate-limit key."""
    return (
        f"{AUTH_CHANGE_PASSWORD_RATE_LIMIT_KEY_PREFIX}"
        f"{user_id}:{client_ip or 'unknown'}:{window}"
    )


async def _check_auth_rate_limit(
    pool: ConnectionPool,
    *,
    key: str,
    max_attempts: int,
    retry_after: int,
    label: str,
) -> LoginRateLimitDecision:
    """Atomically increment an auth fixed-window counter via Lua."""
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
        raise AuthStoreUnavailableError(f"{label} rate limiter unavailable.") from exc
    try:
        count = int(result)
    except (TypeError, ValueError) as exc:
        raise AuthStoreUnavailableError(
            f"{label} rate limiter returned invalid data.",
        ) from exc
    return LoginRateLimitDecision(
        allowed=count <= max_attempts,
        retry_after=retry_after,
    )


async def check_auth_login_rate_limit(
    pool: ConnectionPool,
    *,
    client_ip: str,
) -> LoginRateLimitDecision:
    """Atomically increment the per-IP login fixed-window counter."""
    window, retry_after = compute_auth_rate_window()
    key = auth_login_rate_limit_key(client_ip, window)
    return await _check_auth_rate_limit(
        pool,
        key=key,
        max_attempts=AUTH_RATE_LIMIT_MAX_ATTEMPTS,
        retry_after=retry_after,
        label="Login",
    )


async def check_auth_change_password_rate_limit(
    pool: ConnectionPool,
    *,
    user_id: uuid.UUID | str,
    client_ip: str,
) -> LoginRateLimitDecision:
    """Atomically increment the per-(user_id, client_ip) change-password counter."""
    window, retry_after = compute_auth_rate_window()
    key = auth_change_password_rate_limit_key(user_id, client_ip, window)
    return await _check_auth_rate_limit(
        pool,
        key=key,
        max_attempts=AUTH_CHANGE_PASSWORD_RATE_LIMIT_MAX_ATTEMPTS,
        retry_after=retry_after,
        label="Change-password",
    )


def compute_register_rate_windows(
    now: float | None = None,
) -> tuple[int, int, int, int]:
    """Return ``(min_window, min_retry_after, hr_window, hr_retry_after)``."""
    current = _now() if now is None else now
    min_window = int(current // AUTH_REGISTER_RATE_LIMIT_MIN_WINDOW_SECONDS)
    min_reset = (min_window + 1) * AUTH_REGISTER_RATE_LIMIT_MIN_WINDOW_SECONDS
    min_retry = max(1, math.ceil(min_reset - current))
    hr_window = int(current // AUTH_REGISTER_RATE_LIMIT_HR_WINDOW_SECONDS)
    hr_reset = (hr_window + 1) * AUTH_REGISTER_RATE_LIMIT_HR_WINDOW_SECONDS
    hr_retry = max(1, math.ceil(hr_reset - current))
    return min_window, min_retry, hr_window, hr_retry


def auth_register_rate_limit_keys(
    client_ip: str,
    min_window: int,
    hr_window: int,
) -> tuple[str, str]:
    """Return the per-IP dual-window registration rate-limit Redis keys."""
    ip = client_ip or "unknown"
    return (
        f"{AUTH_REGISTER_RATE_LIMIT_MIN_KEY_PREFIX}{ip}:{min_window}",
        f"{AUTH_REGISTER_RATE_LIMIT_HR_KEY_PREFIX}{ip}:{hr_window}",
    )


async def check_auth_register_rate_limit(
    pool: ConnectionPool,
    *,
    client_ip: str,
) -> LoginRateLimitDecision:
    """Atomically increment both 1-min (5) and 1-hour (10) registration counters."""
    min_window, min_retry, hr_window, hr_retry = compute_register_rate_windows()
    min_key, hr_key = auth_register_rate_limit_keys(
        client_ip,
        min_window,
        hr_window,
    )
    try:
        async with asyncio.timeout(AUTH_REDIS_TIMEOUT_SECONDS):
            async with Redis(connection_pool=pool) as redis:
                evaluation = redis.eval(
                    _AUTH_DUAL_RATE_LIMIT_LUA,
                    2,
                    min_key,
                    hr_key,
                    str(AUTH_REGISTER_RATE_LIMIT_MIN_KEY_TTL_SECONDS),
                    str(AUTH_REGISTER_RATE_LIMIT_HR_KEY_TTL_SECONDS),
                )
                result: Any = await cast("Awaitable[Any]", evaluation)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError(
            "Registration rate limiter unavailable.",
        ) from exc
    if not isinstance(result, (list, tuple)) or len(result) != 2:
        raise AuthStoreUnavailableError(
            "Registration rate limiter returned invalid data.",
        )
    try:
        min_count = int(result[0])
        hr_count = int(result[1])
    except (TypeError, ValueError) as exc:
        raise AuthStoreUnavailableError(
            "Registration rate limiter returned invalid data.",
        ) from exc
    min_exceeded = min_count > AUTH_REGISTER_RATE_LIMIT_MIN_MAX_ATTEMPTS
    hr_exceeded = hr_count > AUTH_REGISTER_RATE_LIMIT_HR_MAX_ATTEMPTS
    if not min_exceeded and not hr_exceeded:
        return LoginRateLimitDecision(allowed=True, retry_after=0)
    retry_after = max(
        retry
        for exceeded, retry in ((min_exceeded, min_retry), (hr_exceeded, hr_retry))
        if exceeded
    )
    return LoginRateLimitDecision(allowed=False, retry_after=retry_after)


def compute_invite_request_rate_windows(
    now: float | None = None,
) -> tuple[int, int, int, int]:
    """Return ``(hr_window, hr_retry_after, day_window, day_retry_after)``."""
    current = _now() if now is None else now
    hr_window = int(current // AUTH_INVITE_REQUEST_RATE_LIMIT_HR_WINDOW_SECONDS)
    hr_reset = (hr_window + 1) * AUTH_INVITE_REQUEST_RATE_LIMIT_HR_WINDOW_SECONDS
    hr_retry = max(1, math.ceil(hr_reset - current))
    day_window = int(current // AUTH_INVITE_REQUEST_RATE_LIMIT_DAY_WINDOW_SECONDS)
    day_reset = (day_window + 1) * AUTH_INVITE_REQUEST_RATE_LIMIT_DAY_WINDOW_SECONDS
    day_retry = max(1, math.ceil(day_reset - current))
    return hr_window, hr_retry, day_window, day_retry


def auth_invite_request_rate_limit_keys(
    client_ip: str,
    hr_window: int,
    day_window: int,
) -> tuple[str, str]:
    """Return the per-IP dual-window invite-request rate-limit Redis keys."""
    ip = client_ip or "unknown"
    return (
        f"{AUTH_INVITE_REQUEST_RATE_LIMIT_HR_KEY_PREFIX}{ip}:{hr_window}",
        f"{AUTH_INVITE_REQUEST_RATE_LIMIT_DAY_KEY_PREFIX}{ip}:{day_window}",
    )


async def check_auth_invite_request_rate_limit(
    pool: ConnectionPool,
    *,
    client_ip: str,
) -> LoginRateLimitDecision:
    """Atomically increment both 1-hour (3) and 24-hour (5) invite-request counters."""
    hr_window, hr_retry, day_window, day_retry = compute_invite_request_rate_windows()
    hr_key, day_key = auth_invite_request_rate_limit_keys(
        client_ip,
        hr_window,
        day_window,
    )
    try:
        async with asyncio.timeout(AUTH_REDIS_TIMEOUT_SECONDS):
            async with Redis(connection_pool=pool) as redis:
                evaluation = redis.eval(
                    _AUTH_DUAL_RATE_LIMIT_LUA,
                    2,
                    hr_key,
                    day_key,
                    str(AUTH_INVITE_REQUEST_RATE_LIMIT_HR_KEY_TTL_SECONDS),
                    str(AUTH_INVITE_REQUEST_RATE_LIMIT_DAY_KEY_TTL_SECONDS),
                )
                result: Any = await cast("Awaitable[Any]", evaluation)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        raise AuthStoreUnavailableError(
            "Invite request rate limiter unavailable.",
        ) from exc
    if not isinstance(result, (list, tuple)) or len(result) != 2:
        raise AuthStoreUnavailableError(
            "Invite request rate limiter returned invalid data.",
        )
    try:
        hr_count = int(result[0])
        day_count = int(result[1])
    except (TypeError, ValueError) as exc:
        raise AuthStoreUnavailableError(
            "Invite request rate limiter returned invalid data.",
        ) from exc
    hr_exceeded = hr_count > AUTH_INVITE_REQUEST_RATE_LIMIT_HR_MAX_ATTEMPTS
    day_exceeded = day_count > AUTH_INVITE_REQUEST_RATE_LIMIT_DAY_MAX_ATTEMPTS
    if not hr_exceeded and not day_exceeded:
        return LoginRateLimitDecision(allowed=True, retry_after=0)
    retry_after = max(
        retry
        for exceeded, retry in ((hr_exceeded, hr_retry), (day_exceeded, day_retry))
        if exceeded
    )
    return LoginRateLimitDecision(allowed=False, retry_after=retry_after)
