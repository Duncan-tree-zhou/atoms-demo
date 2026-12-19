from fastapi import FastAPI
from redis.asyncio import ConnectionPool

from atoms_backend.settings import settings


def init_redis(app: FastAPI) -> None:  # pragma: no cover
    """
    Creates connection pool for redis when one is not already configured.

    :param app: current fastapi application.
    """
    if getattr(app.state, "redis_pool", None) is None:
        app.state.redis_pool = ConnectionPool.from_url(
            str(settings.redis_url),
        )


async def shutdown_redis(app: FastAPI) -> None:  # pragma: no cover
    """
    Closes redis connection pool.

    :param app: current FastAPI app.
    """
    await app.state.redis_pool.disconnect()
