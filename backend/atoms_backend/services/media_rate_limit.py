"""Redis fixed-window rate limiter for media asset upload and preview endpoints.

Enforces contract buckets per ``(client IP, session)``:
- ``init``: 30 / 60s (``ratelimit:media:init:<session>:<ip>:<window>``)
- ``part``: 120 / 60s (``ratelimit:media:part:<session>:<ip>:<window>``)
- ``complete``: 30 / 60s (``ratelimit:media:complete:<session>:<ip>:<window>``)
- ``content``: 300 / 60s (``ratelimit:media:content:<session>:<ip>:<window>``)

Fails closed with ``503 service_unavailable`` when Redis is unavailable.
"""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

from redis.asyncio import ConnectionPool, Redis

from atoms_backend.errors import ApiError, ErrorCode

MEDIA_RATE_WINDOW_SECONDS = 60
MEDIA_RATE_KEY_TTL_SECONDS = 2 * MEDIA_RATE_WINDOW_SECONDS
MEDIA_RATE_REDIS_TIMEOUT_SECONDS = 2.0

MEDIA_RATE_LIMITS: dict[str, int] = {
    "init": 30,
    "part": 120,
    "complete": 30,
    "content": 300,
}

_MEDIA_RATE_LIMIT_LUA = """
local count = redis.call('INCR', KEYS[1])
if count == 1 or redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return count
"""


def _now() -> float:
    return time.time()


@dataclass(frozen=True, slots=True)
class MediaRateLimitDecision:
    """Result of one media rate-limit check."""

    allowed: bool
    retry_after: int


class MediaRateLimiter:
    """Per-(client IP, session) Redis fixed-window limiter for media routes."""

    def __init__(
        self,
        *,
        limits: dict[str, int] | None = None,
        window_seconds: int = MEDIA_RATE_WINDOW_SECONDS,
        key_ttl_seconds: int = MEDIA_RATE_KEY_TTL_SECONDS,
        redis_timeout_seconds: float = MEDIA_RATE_REDIS_TIMEOUT_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._limits = dict(MEDIA_RATE_LIMITS if limits is None else limits)
        self._window_seconds = max(1, window_seconds)
        self._key_ttl_seconds = max(1, key_ttl_seconds)
        self._redis_timeout_seconds = redis_timeout_seconds
        self._clock = clock if clock is not None else _now

    def compute_window(self, now: float | None = None) -> tuple[int, int]:
        """Return ``(window_index, retry_after_seconds)``."""
        current = self._clock() if now is None else now
        window = int(current // self._window_seconds)
        reset_at = (window + 1) * self._window_seconds
        retry_after = max(1, math.ceil(reset_at - current))
        return window, retry_after

    def build_key(
        self,
        *,
        action: str,
        session_id: str,
        client_ip: str,
        window: int,
    ) -> str:
        """Build the exact contract Redis key for a media action."""
        safe_ip = client_ip or "unknown"
        return f"ratelimit:media:{action}:{session_id}:{safe_ip}:{window}"

    async def check_and_increment(
        self,
        pool: ConnectionPool | None,
        *,
        action: str,
        session_id: str,
        client_ip: str,
    ) -> MediaRateLimitDecision:
        """Increment the action bucket or raise ``ApiError(503)`` on Redis error."""
        if pool is None:
            raise ApiError(
                503,
                ErrorCode.SERVICE_UNAVAILABLE,
                "The service is temporarily unavailable.",
            )
        limit = self._limits[action]
        window, retry_after = self.compute_window()
        redis_key = self.build_key(
            action=action,
            session_id=session_id,
            client_ip=client_ip,
            window=window,
        )
        try:
            async with asyncio.timeout(self._redis_timeout_seconds):
                async with Redis(connection_pool=pool) as redis:
                    evaluation = redis.eval(
                        _MEDIA_RATE_LIMIT_LUA,
                        1,
                        redis_key,
                        str(self._key_ttl_seconds),
                    )
                    raw_count: Any = await cast("Awaitable[Any]", evaluation)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise ApiError(
                503,
                ErrorCode.SERVICE_UNAVAILABLE,
                "The service is temporarily unavailable.",
            ) from exc
        try:
            count = int(raw_count)
        except (TypeError, ValueError) as exc:
            raise ApiError(
                503,
                ErrorCode.SERVICE_UNAVAILABLE,
                "The service is temporarily unavailable.",
            ) from exc
        return MediaRateLimitDecision(
            allowed=count <= limit,
            retry_after=retry_after,
        )

    async def enforce(
        self,
        pool: ConnectionPool | None,
        *,
        action: str,
        session_id: str,
        client_ip: str,
    ) -> None:
        """Enforce the media rate limit, raising 429 with Retry-After or 503."""
        decision = await self.check_and_increment(
            pool,
            action=action,
            session_id=session_id,
            client_ip=client_ip,
        )
        if not decision.allowed:
            raise ApiError(
                429,
                ErrorCode.RATE_LIMITED,
                "Rate limit exceeded. Please retry later.",
                headers={"Retry-After": str(decision.retry_after)},
            )
