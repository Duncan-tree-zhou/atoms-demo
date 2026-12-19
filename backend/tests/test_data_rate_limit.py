"""Real-Redis tests for the public website-data fixed-window rate limiter."""

import asyncio
import uuid
from typing import Any, Self

import pytest
from pytest import MonkeyPatch
from redis.asyncio import ConnectionPool, Redis

from atoms_backend.services.data_rate_limit import (
    DATA_RATE_KEY_TTL_SECONDS,
    DataRateLimiter,
    RateLimiterUnavailableError,
    build_rate_limit_keys,
)

FIXED_NOW = 1_000_000_000.0


def _unique_session() -> str:
    """Return a unique session component for one limiter test."""
    return str(uuid.uuid4())


def _unique_ip() -> str:
    """Return a unique documentation-range test client IP."""
    tail = int(uuid.uuid4().hex[:6], 16) % 250 + 1
    return f"198.51.100.{tail}"


async def test_fixed_window_alignment_and_retry_after_rounding() -> None:
    """Windows align to epoch minutes and Retry-After ceils to >=1 second."""
    limiter = DataRateLimiter(session_limit=60, global_limit=300)
    assert limiter.compute_window(0.0) == (0, 60)
    assert limiter.compute_window(59.0) == (0, 1)
    assert limiter.compute_window(59.2) == (0, 1)
    assert limiter.compute_window(60.0) == (1, 60)
    assert limiter.compute_window(1000.0) == (16, 20)
    assert limiter.compute_window(1019.01) == (16, 1)


async def test_real_redis_enforces_session_limit_and_sets_ttls(
    test_redis_pool: ConnectionPool,
) -> None:
    """The 60/min IP+session budget is atomic, counted, and every key has TTL."""
    client_ip = _unique_ip()
    session_key = _unique_session()
    limiter = DataRateLimiter(
        session_limit=60,
        global_limit=300,
        clock=lambda: FIXED_NOW,
    )
    decisions = [
        await limiter.check_and_increment(
            test_redis_pool,
            client_ip=client_ip,
            session_key=session_key,
        )
        for _ in range(61)
    ]
    assert all(decision.allowed for decision in decisions[:60])
    assert decisions[60].allowed is False
    assert decisions[60].retry_after == 20

    window, _ = limiter.compute_window(FIXED_NOW)
    session_name, global_name = build_rate_limit_keys(
        client_ip=client_ip,
        session_key=session_key,
        window=window,
    )
    assert session_name == f"ratelimit:data:{session_key}:{client_ip}:{window}"
    assert global_name == f"ratelimit:data-ip:{client_ip}:{window}"
    async with Redis(connection_pool=test_redis_pool) as redis:
        session_count = await redis.get(session_name)
        global_count = await redis.get(global_name)
        session_ttl = await redis.ttl(session_name)
        global_ttl = await redis.ttl(global_name)
        assert int(session_count or 0) == 61
        assert int(global_count or 0) == 61
        assert 0 < session_ttl <= DATA_RATE_KEY_TTL_SECONDS
        assert 0 < global_ttl <= DATA_RATE_KEY_TTL_SECONDS


async def test_global_per_ip_cap_blocks_random_session_uuid_abuse(
    test_redis_pool: ConnectionPool,
) -> None:
    """A global per-IP bucket caps new session keys and unknown-session floods."""
    client_ip = _unique_ip()
    limiter = DataRateLimiter(
        session_limit=60,
        global_limit=3,
        clock=lambda: FIXED_NOW,
    )
    decisions = [
        await limiter.check_and_increment(
            test_redis_pool,
            client_ip=client_ip,
            session_key=_unique_session(),
        )
        for _ in range(4)
    ]
    assert [decision.allowed for decision in decisions] == [True, True, True, False]
    assert all(decision.retry_after >= 1 for decision in decisions)
    window, _ = limiter.compute_window(FIXED_NOW)
    global_name = f"ratelimit:data-ip:{client_ip}:{window}"
    async with Redis(connection_pool=test_redis_pool) as redis:
        assert int(await redis.get(global_name) or 0) == 4
        assert 0 < await redis.ttl(global_name) <= DATA_RATE_KEY_TTL_SECONDS
        # Only the 3 attempts admitted by the global bucket create session
        # keys; blocked attempts never grow per-session key cardinality.
        keys = [key async for key in redis.scan_iter(f"ratelimit:data:*:{client_ip}:*")]
        assert len(keys) == 3
        for key in keys:
            assert 0 < await redis.ttl(key) <= DATA_RATE_KEY_TTL_SECONDS


async def test_concurrent_increments_are_atomic(
    test_redis_pool: ConnectionPool,
) -> None:
    """Concurrent limiter calls cannot exceed the fixed-window budget."""
    client_ip = _unique_ip()
    session_key = _unique_session()
    limiter = DataRateLimiter(
        session_limit=10,
        global_limit=1000,
        clock=lambda: FIXED_NOW,
    )
    decisions = await asyncio.gather(
        *(
            limiter.check_and_increment(
                test_redis_pool,
                client_ip=client_ip,
                session_key=session_key,
            )
            for _ in range(100)
        ),
    )
    assert sum(1 for decision in decisions if decision.allowed) == 10
    window, _ = limiter.compute_window(FIXED_NOW)
    session_name, _ = build_rate_limit_keys(
        client_ip=client_ip,
        session_key=session_key,
        window=window,
    )
    async with Redis(connection_pool=test_redis_pool) as redis:
        assert int(await redis.get(session_name) or 0) == 100
        assert 0 < await redis.ttl(session_name) <= DATA_RATE_KEY_TTL_SECONDS


async def test_existing_keys_without_ttl_are_repaired(
    test_redis_pool: ConnectionPool,
) -> None:
    """Every counter touched by the Lua script ends with a positive TTL."""
    client_ip = _unique_ip()
    session_key = _unique_session()
    limiter = DataRateLimiter(
        session_limit=60,
        global_limit=300,
        clock=lambda: FIXED_NOW,
    )
    window, _ = limiter.compute_window(FIXED_NOW)
    session_name, global_name = build_rate_limit_keys(
        client_ip=client_ip,
        session_key=session_key,
        window=window,
    )
    async with Redis(connection_pool=test_redis_pool) as redis:
        await redis.set(session_name, "1")
        await redis.set(global_name, "1")
        assert await redis.ttl(session_name) == -1
    decision = await limiter.check_and_increment(
        test_redis_pool,
        client_ip=client_ip,
        session_key=session_key,
    )
    assert decision.allowed is True
    async with Redis(connection_pool=test_redis_pool) as redis:
        assert 0 < await redis.ttl(session_name) <= DATA_RATE_KEY_TTL_SECONDS
        assert 0 < await redis.ttl(global_name) <= DATA_RATE_KEY_TTL_SECONDS


async def test_limiter_state_survives_an_api_restart(
    test_redis_pool: ConnectionPool,
) -> None:
    """A fresh limiter/API process sees the Redis counter, not a new budget."""
    client_ip = _unique_ip()
    session_key = _unique_session()
    first_limiter = DataRateLimiter(
        session_limit=1,
        global_limit=10,
        clock=lambda: FIXED_NOW,
    )
    assert (
        await first_limiter.check_and_increment(
            test_redis_pool,
            client_ip=client_ip,
            session_key=session_key,
        )
    ).allowed is True
    restarted_limiter = DataRateLimiter(
        session_limit=1,
        global_limit=10,
        clock=lambda: FIXED_NOW,
    )
    decision = await restarted_limiter.check_and_increment(
        test_redis_pool,
        client_ip=client_ip,
        session_key=session_key,
    )
    assert decision.allowed is False
    assert decision.retry_after == 20


class _FailingRedis:
    """Fake Redis client whose eval fails or times out."""

    def __init__(self, mode: str) -> None:
        self._mode = mode

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def eval(self, *args: Any, **kwargs: Any) -> Any:
        if self._mode == "error":
            raise ConnectionError("redis down")
        await asyncio.sleep(0.5)
        return [1, 1]


async def test_limiter_unavailable_error_and_timeout_fail_closed(
    monkeypatch: MonkeyPatch,
) -> None:
    """Redis errors and slow timeouts raise RateLimiterUnavailableError."""
    for mode in ("error", "timeout"):
        monkeypatch.setattr(
            "atoms_backend.services.data_rate_limit.Redis",
            lambda *args, _mode=mode, **kwargs: _FailingRedis(_mode),
        )
        limiter = DataRateLimiter(
            session_limit=60,
            global_limit=300,
            redis_timeout_seconds=0.05,
        )
        with pytest.raises(RateLimiterUnavailableError):
            await limiter.check_and_increment(
                ConnectionPool.from_url("redis://127.0.0.1:1/0"),
                client_ip="203.0.113.1",
                session_key="s",
            )
