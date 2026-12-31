from fastapi.routing import APIRouter

from atoms_backend.web.api import admin, auth, monitoring, sessions, usage

api_router = APIRouter()
api_router.include_router(monitoring.router)
api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(sessions.router)
api_router.include_router(usage.router)
api_router.include_router(admin.router, prefix="/admin", tags=["admin"])
