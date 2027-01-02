from fastapi import FastAPI
from redis.asyncio import ConnectionPool

from atoms_backend.errors import register_exception_handlers
from atoms_backend.services.deletion import DeletionCoordinator
from atoms_backend.services.engine import WorkerTurnEngine
from atoms_backend.services.media_service import MediaAssetService
from atoms_backend.services.media_storage import BlobStoreRouter
from atoms_backend.services.notification_delivery import (
    NotificationDeliveryEngine,
)
from atoms_backend.services.publish import PublishCoordinator, WorkerPublishClient
from atoms_backend.services.session_data_storage import SessionDataStore
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.session_limit import SessionGatewayLimiter
from atoms_backend.services.turn_coordinator import TurnCoordinator
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.settings import settings
from atoms_backend.web.api.internal import router as internal_router
from atoms_backend.web.api.router import api_router
from atoms_backend.web.auth_middleware import AuthMiddleware
from atoms_backend.web.lifespan import lifespan_setup
from atoms_backend.web.middleware import (
    BodySizeLimitMiddleware,
    DataNoStoreMiddleware,
)


def get_app() -> FastAPI:
    """
    Get FastAPI application.

    This is the main constructor of an application.

    :return: application.
    """
    docs_url = None if settings.is_production else "/api/docs"
    redoc_url = None if settings.is_production else "/api/redoc"
    openapi_url = None if settings.is_production else "/api/openapi.json"
    app = FastAPI(
        title="atoms-backend",
        version="0.0.0",
        lifespan=lifespan_setup,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
    )

    register_exception_handlers(app)
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(DataNoStoreMiddleware)
    # Outermost: reject unauthenticated /api/* requests before body handling,
    # route matching, DB access, or WebSocket accept.
    app.add_middleware(AuthMiddleware)

    app.state.session_hub = SessionHub()
    # Default Redis pool for middleware (lifespan reuses it or tests override).
    app.state.redis_pool = ConnectionPool.from_url(str(settings.redis_url))
    app.state.workspace_service = WorkspaceService()
    app.state.blob_router = BlobStoreRouter()
    app.state.media_service = MediaAssetService(
        hub=app.state.session_hub,
        workspace_service=app.state.workspace_service,
        blob_router=app.state.blob_router,
        get_session_factory=lambda: app.state.db_session_factory,
    )
    app.state.session_data_store = SessionDataStore(
        workspace_service=app.state.workspace_service,
    )
    app.state.notification_delivery = NotificationDeliveryEngine(
        get_session_factory=lambda: app.state.db_session_factory,
    )
    app.state.session_gateway_limiter = SessionGatewayLimiter()
    app.state.turn_engine = WorkerTurnEngine()
    app.state.turn_coordinator = TurnCoordinator(
        hub=app.state.session_hub,
        workspace_service=app.state.workspace_service,
        get_engine=lambda: app.state.turn_engine,
        get_session_factory=lambda: app.state.db_session_factory,
        media_service=app.state.media_service,
        gateway_limiter=app.state.session_gateway_limiter,
    )
    app.state.publish_client = WorkerPublishClient()
    app.state.publish_coordinator = PublishCoordinator(
        hub=app.state.session_hub,
        workspace_service=app.state.workspace_service,
        turn_coordinator=app.state.turn_coordinator,
        get_publish_client=lambda: app.state.publish_client,
        get_session_factory=lambda: app.state.db_session_factory,
        media_service=app.state.media_service,
    )
    app.state.deletion_coordinator = DeletionCoordinator(
        hub=app.state.session_hub,
        workspace_service=app.state.workspace_service,
        turn_coordinator=app.state.turn_coordinator,
        get_session_factory=lambda: app.state.db_session_factory,
        data_store=app.state.session_data_store,
        media_service=app.state.media_service,
    )

    # Public API prefix.
    app.include_router(router=api_router, prefix="/api")
    # Internal backend<->worker trust boundary; never routed by the public proxy.
    app.include_router(router=internal_router, prefix="/internal")

    return app
