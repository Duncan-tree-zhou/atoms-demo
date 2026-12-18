from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter()


class HealthResponse(BaseModel):
    """Health check response payload."""

    status: str = "ok"


@router.get("/health", response_model=HealthResponse)
def health_check() -> HealthResponse:
    """
    Check the health of the service.

    Returns HTTP 200 with {"status": "ok"} when the service is healthy.
    """
    return HealthResponse(status="ok")
