"""Internal trust-boundary API routes (never publicly routed)."""

from fastapi import APIRouter

from atoms_backend.web.api.internal.llm import router as llm_router

router = APIRouter()
router.include_router(llm_router, prefix="/llm")
