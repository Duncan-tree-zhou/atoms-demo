"""Redis fixed-window rate limiter for public website data submissions.

Two atomic counters are incremented for every attempt reaching the rate step:
``ratelimit:data:<session>:<ip>:<window>`` (contract per IP+session budget) and
``ratelimit:data-ip:<ip>:<window>`` (global per-IP hard cap bounding random
session UUID key cardinality). Both keys always receive a TTL inside one Lua
script so no counter can live without expiry. Any Redis failure fails closed.
"""

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

from redis.asyncio import ConnectionPool, Redis

DATA_RATE_WINDOW_SECONDS = 60
DATA_RATE_KEY_TTL_SECONDS = 2 * DATA_RATE_WINDOW_SECONDS
DATA_RATE_REDIS_TIMEOUT_SECONDS = 2.0


def _now() -> float:
    """Return the current epoch time (indirection for deterministic tests)."""
    return time.time()


_RATE_LIMIT_LUA = """
local function bump(key, ttl)
  local count = redis.call('INCR', key)
  if count == 1 or redis.call('TTL', key) < 0 then
    redis.call('EXPIRE', key, ttl)
  end
  return count
end
local ip_count = bump(KEYS[2], ARGV[1])
if ip_count > tonumber(ARGV[2]) then
  return {0, ip_count}
end
local session_count = bump(KEYS[1], ARGV[1])
return {session_count, ip_count}
"""


class RateLimiterUnavailableError(RuntimeError):
    """Raised when the Redis limiter store cannot be reached safely."""


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    """Result of one fixed-window check/increment attempt."""

    allowed: bool
    retry_after: int


def build_rate_limit_keys(
    *,
    client_ip: str,
    session_key: str,
    window: int,
) -> tuple[str, str]:
    """Return the (session, global-IP) Redis keys for a fixed window."""
    safe_ip = client_ip or "unknown"
    safe_session = session_key or "invalid"
    session_redis_key = f"ratelimit:data:{safe_session}:{safe_ip}:{window}"
    global_redis_key = f"ratelimit:data-ip:{safe_ip}:{window}"
    return session_redis_key, global_redis_key


class DataRateLimiter:
    """Atomic fixed-window limiter with a per-IP global bucket."""

    def __init__(
        self,
        *,
        session_limit: int,
        global_limit: int,
        window_seconds: int = DATA_RATE_WINDOW_SECONDS,
        key_ttl_seconds: int = DATA_RATE_KEY_TTL_SECONDS,
        redis_timeout_seconds: float = DATA_RATE_REDIS_TIMEOUT_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._session_limit = max(1, session_limit)
        self._global_limit = max(1, global_limit)
        self._window_seconds = max(1, window_seconds)
        self._key_ttl_seconds = max(1, key_ttl_seconds)
        self._redis_timeout_seconds = redis_timeout_seconds
        self._clock = clock if clock is not None else _now

    def compute_window(self, now: float | None = None) -> tuple[int, int]:
        """Return the fixed window index and positive Retry-After seconds."""
        current = self._clock() if now is None else now
        window = int(current // self._window_seconds)
        reset_at = (window + 1) * self._window_seconds
        retry_after = max(1, math.ceil(reset_at - current))
        return window, retry_after

    async def check_and_increment(
        self,
        pool: ConnectionPool,
        *,
        client_ip: str,
        session_key: str,
    ) -> RateLimitDecision:
        """Atomically increment both buckets or raise unavailable."""
        window, retry_after = self.compute_window()
        session_key_name, global_key_name = build_rate_limit_keys(
            client_ip=client_ip,
            session_key=session_key,
            window=window,
        )
        try:
            async with asyncio.timeout(self._redis_timeout_seconds):
                async with Redis(connection_pool=pool) as redis:
                    evaluation = redis.eval(
                        _RATE_LIMIT_LUA,
                        2,
                        session_key_name,
                        global_key_name,
                        str(self._key_ttl_seconds),
                        str(self._global_limit),
                    )
                    result: Any = await cast("Awaitable[Any]", evaluation)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise RateLimiterUnavailableError("Rate limiter unavailable.") from exc
        if not isinstance(result, list | tuple) or len(result) != 2:
            raise RateLimiterUnavailableError("Rate limiter returned invalid data.")
        try:
            session_count = int(result[0])
            ip_count = int(result[1])
        except (TypeError, ValueError) as exc:
            raise RateLimiterUnavailableError(
                "Rate limiter returned invalid data.",
            ) from exc
        allowed = (
            session_count > 0
            and session_count <= self._session_limit
            and ip_count <= self._global_limit
        )
        return RateLimitDecision(allowed=allowed, retry_after=retry_after)
