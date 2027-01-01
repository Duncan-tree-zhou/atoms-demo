"""Auth endpoints: login, logout, me, and self-service change-password."""

import asyncio
import contextlib
import json
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, NoReturn

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from redis.asyncio import ConnectionPool
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.dependencies import get_db_session
from atoms_backend.db.models.user_model import User
from atoms_backend.errors import ApiError, ErrorCode, error_payload
from atoms_backend.services.auth import (
    MAX_PASSWORD_LENGTH,
    MAX_USERNAME_LENGTH,
    AuthenticatedUser,
    AuthStoreUnavailableError,
    check_auth_change_password_rate_limit,
    check_auth_login_rate_limit,
    clear_session_cookie_header,
    create_auth_session,
    delete_auth_session,
    delete_auth_session_by_hash,
    extract_session_tokens,
    hash_password,
    hash_session_token,
    resolve_authenticated_session,
    serialize_auth_user,
    session_cookie_header,
    validate_web_password,
    verify_user_password,
    write_user_state_cache_if_fresh,
)
from atoms_backend.services.redis.dependency import get_redis_pool
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.trusted_proxy import resolve_client_ip
from atoms_backend.settings import settings
from atoms_backend.time_utils import next_after, utc_now
from atoms_backend.web.auth_deps import get_current_user, parse_strict_json_object

logger = logging.getLogger(__name__)

router = APIRouter()

_INVALID_REQUEST_MESSAGE = "The request is invalid."
_UNAVAILABLE_MESSAGE = "The service is temporarily unavailable."
_INVALID_CREDENTIALS_MESSAGE = "Invalid username or password."
_INVALID_CURRENT_PASSWORD_MESSAGE = "Current password is incorrect."  # noqa: S105
_PASSWORD_UNCHANGED_MESSAGE = (
    "New password must be different from your current password."  # noqa: S105
)
_NOT_AUTHENTICATED_MESSAGE = "Authentication required."
_RATE_LIMITED_MESSAGE = "Too many login attempts. Please try again later."
_CHANGE_PASSWORD_RATE_LIMITED_MESSAGE = (
    "Too many password change attempts. Please try again later."  # noqa: S105
)
_AUTH_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


def _raise_auth_error(
    status_code: int,
    code: ErrorCode,
    message: str,
    headers: dict[str, str] | None = None,
) -> NoReturn:
    """Raise an auth error carrying Cache-Control: no-store and nosniff."""
    merged = dict(_AUTH_HEADERS)
    if headers:
        merged.update(headers)
    raise ApiError(status_code, code, message, headers=merged)


async def _parse_login_body(request: Request) -> tuple[str, str]:
    """Validate the login body without echoing submitted values."""
    raw_body = await request.body()
    try:
        payload: Any = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            _INVALID_REQUEST_MESSAGE,
            headers=dict(_AUTH_HEADERS),
        ) from exc
    if not isinstance(payload, dict):
        _raise_auth_error(400, ErrorCode.INVALID_REQUEST, _INVALID_REQUEST_MESSAGE)
    username = payload.get("username")
    password = payload.get("password")
    if (
        not isinstance(username, str)
        or not username
        or len(username) > MAX_USERNAME_LENGTH
    ):
        _raise_auth_error(400, ErrorCode.INVALID_REQUEST, _INVALID_REQUEST_MESSAGE)
    if (
        not isinstance(password, str)
        or not password
        or len(password) > MAX_PASSWORD_LENGTH
    ):
        _raise_auth_error(400, ErrorCode.INVALID_REQUEST, _INVALID_REQUEST_MESSAGE)
    try:
        username.encode("utf-8")
        password.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            _INVALID_REQUEST_MESSAGE,
            headers=dict(_AUTH_HEADERS),
        ) from exc
    return username, password


def _client_ip(request: Request) -> str:
    """Resolve the client IP with the contract trusted-proxy rule."""
    peer_host = request.client.host if request.client is not None else None
    return resolve_client_ip(
        peer_host=peer_host,
        x_real_ip_values=request.headers.getlist("x-real-ip"),
        trusted_proxy_cidrs=settings.trusted_proxy_cidrs,
    )


async def _record_verified_login(
    request: Request,
    db_session: AsyncSession,
    *,
    user_id: Any,
    expected_auth_version: int,
) -> User:
    """Serialize last_login_at update against concurrent disable/auth_version bumps."""
    try:
        updated_user = await db_session.scalar(
            update(User)
            .where(
                User.id == user_id,
                User.is_active.is_(True),
                User.auth_version == expected_auth_version,
            )
            .values(last_login_at=utc_now())
            .returning(User),
            execution_options={"populate_existing": True},
        )
        if updated_user is None:
            if getattr(request.app.state, "db_session_factory", None) is not None:
                with contextlib.suppress(Exception):
                    await db_session.rollback()
            _raise_auth_error(
                401,
                ErrorCode.INVALID_CREDENTIALS,
                _INVALID_CREDENTIALS_MESSAGE,
            )
        await db_session.commit()
    except ApiError:
        raise
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Authentication database unavailable updating last_login_at")
        raise ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            _UNAVAILABLE_MESSAGE,
            headers=dict(_AUTH_HEADERS),
        ) from exc
    return updated_user


@router.post("/login")
async def login(
    request: Request,
    db_session: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
) -> JSONResponse:
    """Validate credentials against PostgreSQL users and start a Redis session."""
    username, password = await _parse_login_body(request)

    try:
        decision = await check_auth_login_rate_limit(
            redis_pool,
            client_ip=_client_ip(request),
        )
    except AuthStoreUnavailableError as exc:
        logger.error("Login rate limiter unavailable")
        raise ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            _UNAVAILABLE_MESSAGE,
            headers=dict(_AUTH_HEADERS),
        ) from exc
    if not decision.allowed:
        return JSONResponse(
            status_code=429,
            content=error_payload(
                ErrorCode.RATE_LIMITED,
                _RATE_LIMITED_MESSAGE,
            ),
            headers={
                "Retry-After": str(decision.retry_after),
                **_AUTH_HEADERS,
            },
        )

    try:
        user = await db_session.scalar(
            select(User).where(User.username == username),
        )
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Authentication database unavailable on login")
        raise ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            _UNAVAILABLE_MESSAGE,
            headers=dict(_AUTH_HEADERS),
        ) from exc

    # Materialize scalar columns on the event-loop thread before offloading
    # 600k-round PBKDF2 to a worker thread so SQLAlchemy state is never touched
    # across threads and the single-worker asyncio loop never stalls.
    expected_user_id = user.id if user is not None else None
    expected_auth_version = int(user.auth_version) if user is not None else None
    if user is not None:
        _ = (user.password_hash, user.is_active)

    verified = await asyncio.to_thread(verify_user_password, user, password)
    if not verified or expected_user_id is None or expected_auth_version is None:
        _raise_auth_error(
            401,
            ErrorCode.INVALID_CREDENTIALS,
            _INVALID_CREDENTIALS_MESSAGE,
        )

    updated_user = await _record_verified_login(
        request,
        db_session,
        user_id=expected_user_id,
        expected_auth_version=expected_auth_version,
    )

    try:
        written, _effective_state = await write_user_state_cache_if_fresh(
            redis_pool,
            updated_user,
        )
        if not written:
            _raise_auth_error(
                401,
                ErrorCode.INVALID_CREDENTIALS,
                _INVALID_CREDENTIALS_MESSAGE,
            )
        token = await create_auth_session(redis_pool, updated_user)
    except ApiError:
        raise
    except AuthStoreUnavailableError as exc:
        logger.error("Authentication session store unavailable on login")
        raise ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            _UNAVAILABLE_MESSAGE,
            headers=dict(_AUTH_HEADERS),
        ) from exc

    return JSONResponse(
        status_code=200,
        content={"user": serialize_auth_user(updated_user)},
        headers={
            "Set-Cookie": session_cookie_header(
                token,
                secure=settings.is_production,
            ),
            **_AUTH_HEADERS,
        },
    )


@router.post("/logout", status_code=204)
async def logout(
    request: Request,
    redis_pool: ConnectionPool = Depends(get_redis_pool),
) -> Response:
    """Revoke present session tokens, close bound WebSockets (1008), clear cookie."""
    tokens = list(
        dict.fromkeys(extract_session_tokens(request.headers.getlist("cookie"))),
    )
    if tokens:
        try:
            for token in tokens:
                await delete_auth_session(redis_pool, token)
        except AuthStoreUnavailableError as exc:
            logger.error("Authentication session store unavailable on logout")
            raise ApiError(
                503,
                ErrorCode.SERVICE_UNAVAILABLE,
                _UNAVAILABLE_MESSAGE,
                headers=dict(_AUTH_HEADERS),
            ) from exc
        hub: SessionHub | None = getattr(request.app.state, "session_hub", None)
        if hub is not None:
            for token in tokens:
                await hub.disconnect_by_token(hash_session_token(token), code=1008)
    return Response(
        status_code=204,
        headers={
            "Set-Cookie": clear_session_cookie_header(secure=settings.is_production),
            **_AUTH_HEADERS,
        },
    )


@router.get("/me")
async def me(
    request: Request,
    db_session: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
) -> JSONResponse:
    """Return the signed-in user id, username, and role for a valid active session."""
    tokens = extract_session_tokens(request.headers.getlist("cookie"))
    if len(tokens) != 1:
        _raise_auth_error(
            401,
            ErrorCode.NOT_AUTHENTICATED,
            _NOT_AUTHENTICATED_MESSAGE,
        )
    db_session_factory = getattr(request.app.state, "db_session_factory", None)
    try:
        resolved = await resolve_authenticated_session(
            redis_pool,
            db_session_factory,
            tokens[0],
            db_session=db_session,
        )
    except AuthStoreUnavailableError as exc:
        logger.error("Authentication session store unavailable on /me")
        raise ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            _UNAVAILABLE_MESSAGE,
            headers=dict(_AUTH_HEADERS),
        ) from exc
    if resolved is None:
        _raise_auth_error(
            401,
            ErrorCode.NOT_AUTHENTICATED,
            _NOT_AUTHENTICATED_MESSAGE,
        )
    auth_user, _token_hash = resolved
    return JSONResponse(
        status_code=200,
        content={"user": serialize_auth_user(auth_user)},
        headers=dict(_AUTH_HEADERS),
    )


def _db_factory_from_request(
    request: Request,
    fallback_db: AsyncSession,
) -> Callable[[], AbstractAsyncContextManager[AsyncSession]]:
    factory = getattr(request.app.state, "db_session_factory", None)
    if factory is not None:
        return factory

    @asynccontextmanager
    async def _borrow() -> Any:
        yield fallback_db

    return _borrow


async def _parse_change_password_body(request: Request) -> tuple[str, str]:
    """Validate strict JSON body for ``POST /api/auth/change-password``."""
    payload = await parse_strict_json_object(request, headers=_AUTH_HEADERS)
    current_password = payload.get("current_password")
    if (
        not isinstance(current_password, str)
        or not current_password
        or len(current_password) > MAX_PASSWORD_LENGTH
    ):
        _raise_auth_error(400, ErrorCode.INVALID_REQUEST, _INVALID_REQUEST_MESSAGE)
    try:
        current_password.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            _INVALID_REQUEST_MESSAGE,
            headers=dict(_AUTH_HEADERS),
        ) from exc
    new_password = validate_web_password(payload.get("new_password"))
    if new_password is None:
        _raise_auth_error(
            400,
            ErrorCode.INVALID_REQUEST,
            "New password must be 8-128 non-blank characters.",
        )
    return current_password, new_password


def _detach_user_snapshot(user: User) -> User:
    """Copy scalar user columns into a detached User for off-loop PBKDF2 / Redis."""
    return User(
        id=user.id,
        username=user.username,
        password_hash=user.password_hash,
        role=user.role,
        is_active=bool(user.is_active),
        max_retained_sessions=int(user.max_retained_sessions),
        auth_version=int(user.auth_version),
    )


@router.post("/change-password")
async def change_password(  # noqa: C901, PLR0912, PLR0915
    request: Request,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db_session: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
) -> JSONResponse:
    """Change the signed-in user's password, rotate their session, and revoke others."""
    current_password, new_password = await _parse_change_password_body(request)

    try:
        decision = await check_auth_change_password_rate_limit(
            redis_pool,
            user_id=current_user.id,
            client_ip=_client_ip(request),
        )
    except AuthStoreUnavailableError as exc:
        logger.error("Change-password rate limiter unavailable")
        raise ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            _UNAVAILABLE_MESSAGE,
            headers=dict(_AUTH_HEADERS),
        ) from exc
    if not decision.allowed:
        return JSONResponse(
            status_code=429,
            content=error_payload(
                ErrorCode.RATE_LIMITED,
                _CHANGE_PASSWORD_RATE_LIMITED_MESSAGE,
            ),
            headers={
                "Retry-After": str(decision.retry_after),
                **_AUTH_HEADERS,
            },
        )

    if new_password == current_password:
        _raise_auth_error(
            400,
            ErrorCode.PASSWORD_UNCHANGED,
            _PASSWORD_UNCHANGED_MESSAGE,
        )

    has_db_factory = getattr(request.app.state, "db_session_factory", None) is not None
    db_factory = _db_factory_from_request(request, db_session)

    # Step 5: Load current user snapshot and verify current_password off event loop.
    try:
        async with db_factory() as db:
            user = await db.get(User, current_user.id)
            if user is None or not user.is_active:
                _raise_auth_error(
                    401,
                    ErrorCode.NOT_AUTHENTICATED,
                    _NOT_AUTHENTICATED_MESSAGE,
                )
            snapshot_user = _detach_user_snapshot(user)
    except ApiError:
        raise
    except Exception as exc:
        logger.error("Authentication database unavailable on change-password")
        raise ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            _UNAVAILABLE_MESSAGE,
            headers=dict(_AUTH_HEADERS),
        ) from exc

    verified = await asyncio.to_thread(
        verify_user_password,
        snapshot_user,
        current_password,
    )
    if not verified:
        _raise_auth_error(
            401,
            ErrorCode.INVALID_CURRENT_PASSWORD,
            _INVALID_CURRENT_PASSWORD_MESSAGE,
        )

    # Step 6: Hash new password off the event loop BEFORE acquiring FOR UPDATE lock.
    new_password_hash = await asyncio.to_thread(hash_password, new_password)

    # Step 7: Atomic FOR UPDATE re-verification & commit.
    try:
        async with db_factory() as db:
            locked_user = await db.scalar(
                select(User).where(User.id == current_user.id).with_for_update(),
                execution_options={"populate_existing": True},
            )
            if (
                locked_user is None
                or not bool(locked_user.is_active)
                or int(locked_user.auth_version) != current_user.auth_version
            ):
                if has_db_factory:
                    with contextlib.suppress(Exception):
                        await db.rollback()
                _raise_auth_error(
                    401,
                    ErrorCode.NOT_AUTHENTICATED,
                    _NOT_AUTHENTICATED_MESSAGE,
                )
            now = utc_now()
            locked_user.password_hash = new_password_hash
            locked_user.password_updated_at = now
            locked_user.auth_version = int(locked_user.auth_version) + 1
            locked_user.updated_at = next_after(locked_user.updated_at, now)
            await db.commit()
            updated_user = _detach_user_snapshot(locked_user)
    except ApiError:
        raise
    except Exception as exc:
        logger.error("Authentication database unavailable committing change-password")
        raise ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            _UNAVAILABLE_MESSAGE,
            headers=dict(_AUTH_HEADERS),
        ) from exc

    # Step 8: Exact post-commit ordering:
    # (1) monotonic write_user_state_cache_if_fresh (False -> 401, no cookie)
    # (2) best-effort delete old auth:session:<old_token_hash>
    # (3) create_auth_session (Redis failure -> 503, no cookie)
    # (4) unconditional SessionHub.disconnect_by_user(user_id, code=1008) in finally
    # (5) 200 OK + fresh Set-Cookie
    old_token_hash = getattr(request.state, "auth_token_hash", None)
    hub: SessionHub | None = getattr(request.app.state, "session_hub", None)
    try:
        written, _effective_state = await write_user_state_cache_if_fresh(
            redis_pool,
            updated_user,
        )
        if not written:
            _raise_auth_error(
                401,
                ErrorCode.NOT_AUTHENTICATED,
                _NOT_AUTHENTICATED_MESSAGE,
            )
        if isinstance(old_token_hash, str) and old_token_hash:
            with contextlib.suppress(AuthStoreUnavailableError):
                await delete_auth_session_by_hash(redis_pool, old_token_hash)
        new_token = await create_auth_session(redis_pool, updated_user)
    except ApiError:
        raise
    except AuthStoreUnavailableError as exc:
        logger.error("Authentication store unavailable during change-password")
        raise ApiError(
            503,
            ErrorCode.SERVICE_UNAVAILABLE,
            _UNAVAILABLE_MESSAGE,
            headers=dict(_AUTH_HEADERS),
        ) from exc
    finally:
        if hub is not None:
            with contextlib.suppress(Exception):
                await hub.disconnect_by_user(str(updated_user.id), code=1008)

    return JSONResponse(
        status_code=200,
        content={"user": serialize_auth_user(updated_user)},
        headers={
            "Set-Cookie": session_cookie_header(
                new_token,
                secure=settings.is_production,
            ),
            **_AUTH_HEADERS,
        },
    )
