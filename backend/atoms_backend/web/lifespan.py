from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from atoms_backend.services.invite_requests import (
    reconcile_stale_invite_emails_on_startup,
)
from atoms_backend.services.notification_delivery import (
    drain_notification_tasks,
)
from atoms_backend.services.redis.lifespan import init_redis, shutdown_redis
from atoms_backend.services.usage import drain_usage_tasks
from atoms_backend.settings import settings


def _setup_db(app: FastAPI) -> None:  # pragma: no cover
    """
    Creates connection to the database.

    This function creates SQLAlchemy engine instance,
    session_factory for creating sessions
    and stores them in the application's state property.

    :param app: fastAPI application.
    """
    engine = create_async_engine(str(settings.db_url), echo=settings.db_echo)
    session_factory = async_sessionmaker(
        engine,
        expire_on_commit=False,
    )
    app.state.db_engine = engine
    app.state.db_session_factory = session_factory


@asynccontextmanager
async def lifespan_setup(
    app: FastAPI,
) -> AsyncGenerator[None, None]:  # pragma: no cover
    """
    Actions to run on application startup.

    This function uses fastAPI app to store data
    in the state, such as db_engine.

    :param app: the fastAPI application.
    :return: function that actually performs actions.
    """

    app.middleware_stack = None
    _setup_db(app)
    reconciled = await app.state.turn_coordinator.reconcile_on_startup()
    app.state.publish_coordinator.reconcile_on_startup(reconciled)
    await app.state.publish_coordinator.reconcile_media_on_startup(reconciled)
    await reconcile_stale_invite_emails_on_startup(app.state.db_session_factory)
    init_redis(app)
    app.middleware_stack = app.build_middleware_stack()

    yield
    await app.state.publish_coordinator.shutdown()
    await app.state.deletion_coordinator.shutdown()
    await app.state.media_service.shutdown()
    await app.state.turn_coordinator.shutdown()
    await app.state.session_hub.shutdown()
    await drain_notification_tasks(app)
    await drain_usage_tasks(app)
    await app.state.db_engine.dispose()

    await shutdown_redis(app)
