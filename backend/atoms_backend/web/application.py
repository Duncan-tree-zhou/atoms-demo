from fastapi import FastAPI

from atoms_backend.errors import register_exception_handlers
from atoms_backend.services.deletion import DeletionCoordinator
from atoms_backend.services.engine import WorkerTurnEngine
from atoms_backend.services.publish import PublishCoordinator, WorkerPublishClient
from atoms_backend.services.session_data_storage import SessionDataStore
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.turn_coordinator import TurnCoordinator
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.web.api.internal import router as internal_router
from atoms_backend.web.api.router import api_router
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
    app = FastAPI(
        title="atoms-backend",
        version="0.0.0",
        lifespan=lifespan_setup,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
    )

    register_exception_handlers(app)
    app.add_middleware(BodySizeLimitMiddleware)
    app.add_middleware(DataNoStoreMiddleware)

    app.state.session_hub = SessionHub()
    app.state.workspace_service = WorkspaceService()
    app.state.session_data_store = SessionDataStore(
        workspace_service=app.state.workspace_service,
    )
    app.state.turn_engine = WorkerTurnEngine()
    app.state.turn_coordinator = TurnCoordinator(
        hub=app.state.session_hub,
        workspace_service=app.state.workspace_service,
        get_engine=lambda: app.state.turn_engine,
        get_session_factory=lambda: app.state.db_session_factory,
    )
    app.state.publish_client = WorkerPublishClient()
    app.state.publish_coordinator = PublishCoordinator(
        hub=app.state.session_hub,
        workspace_service=app.state.workspace_service,
        turn_coordinator=app.state.turn_coordinator,
        get_publish_client=lambda: app.state.publish_client,
        get_session_factory=lambda: app.state.db_session_factory,
    )
    app.state.deletion_coordinator = DeletionCoordinator(
        hub=app.state.session_hub,
        workspace_service=app.state.workspace_service,
        turn_coordinator=app.state.turn_coordinator,
        get_session_factory=lambda: app.state.db_session_factory,
        data_store=app.state.session_data_store,
    )

    # Public API prefix.
    app.include_router(router=api_router, prefix="/api")
    # Internal backend<->worker trust boundary; never routed by the public proxy.
    app.include_router(router=internal_router, prefix="/internal")

    return app
