"""FastAPI dependencies for user identity, admin RBAC, and session ownership."""

import uuid

from fastapi import Depends, Request, WebSocket
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.models.session_model import Session
from atoms_backend.db.models.user_model import UserRole
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.auth import AuthenticatedUser
from atoms_backend.services.workspace import InvalidSessionIdError, parse_session_id

_ADMIN_ERROR_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


def get_current_user(request: Request) -> AuthenticatedUser:
    """Return the validated AuthenticatedUser attached by AuthMiddleware."""
    auth_user = getattr(request.state, "auth_user", None)
    if not isinstance(auth_user, AuthenticatedUser):
        raise ApiError(
            401,
            ErrorCode.NOT_AUTHENTICATED,
            "Authentication required.",
            headers=_ADMIN_ERROR_HEADERS,
        )
    return auth_user


def get_current_ws_user(websocket: WebSocket) -> tuple[AuthenticatedUser, str]:
    """Return the validated ``(AuthenticatedUser, token_hash)`` for a WebSocket."""
    state = websocket.scope.get("state")
    auth_user = state.get("auth_user") if isinstance(state, dict) else None
    token_hash = state.get("auth_token_hash") if isinstance(state, dict) else None
    if not isinstance(auth_user, AuthenticatedUser) or not isinstance(token_hash, str):
        raise ApiError(
            401,
            ErrorCode.NOT_AUTHENTICATED,
            "Authentication required.",
            headers=_ADMIN_ERROR_HEADERS,
        )
    return auth_user, token_hash


def require_admin(
    current_user: AuthenticatedUser = Depends(get_current_user),
) -> AuthenticatedUser:
    """Require ``role == 'admin'`` or raise ``403 forbidden``."""
    if current_user.role != UserRole.ADMIN:
        raise ApiError(
            403,
            ErrorCode.FORBIDDEN,
            "Admin access required.",
            headers=_ADMIN_ERROR_HEADERS,
        )
    return current_user


def parse_uuid_or_404(
    raw_value: str,
    *,
    code: ErrorCode = ErrorCode.SESSION_NOT_FOUND,
    message: str = "Session not found.",
    headers: dict[str, str] | None = None,
) -> uuid.UUID:
    """Parse a UUID path parameter or raise a 404 ApiError."""
    try:
        return parse_session_id(raw_value)
    except InvalidSessionIdError as exc:
        raise ApiError(404, code, message, headers=headers) from exc


async def get_owned_session_or_404(
    db_session: AsyncSession,
    session_id: uuid.UUID,
    current_user: AuthenticatedUser,
    *,
    headers: dict[str, str] | None = None,
) -> Session:
    """Load a session owned by ``current_user`` or raise 404 session_not_found."""
    session = await db_session.get(Session, session_id)
    if session is None or session.owner_id != current_user.id:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
            headers=headers,
        )
    return session
