"""Session REST and WebSocket API routes."""

from fastapi import APIRouter

from atoms_backend.web.api.sessions.assets import router as assets_router
from atoms_backend.web.api.sessions.config import router as config_router
from atoms_backend.web.api.sessions.data import router as data_router
from atoms_backend.web.api.sessions.deletion import router as deletion_router
from atoms_backend.web.api.sessions.notifications import (
    router as notifications_router,
)
from atoms_backend.web.api.sessions.publish import router as publish_router
from atoms_backend.web.api.sessions.rest import router as rest_router
from atoms_backend.web.api.sessions.share import router as share_router
from atoms_backend.web.api.sessions.ws import router as ws_router

router = APIRouter()
router.include_router(rest_router)
router.include_router(assets_router)
router.include_router(publish_router)
router.include_router(deletion_router)
router.include_router(data_router)
router.include_router(notifications_router)
router.include_router(config_router)
router.include_router(share_router)
router.include_router(ws_router)
