"""Admin Console endpoints (/api/admin/*).

Every route enforces ``require_admin`` (401 not_authenticated -> 403 forbidden)
before query/body parsing or resource lookup, and returns ``Cache-Control: no-store``
and ``X-Content-Type-Options: nosniff`` on all success and error responses.
"""

from __future__ import annotations

import contextlib
import logging
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from redis.asyncio import ConnectionPool
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.constants import (
    DEFAULT_MAX_RETAINED_SESSIONS,
    GLOBAL_MAX_RETAINED_SESSIONS,
    MAX_USER_MAX_RETAINED_SESSIONS,
    MIN_USER_MAX_RETAINED_SESSIONS,
    SESSION_TOKEN_LIMIT_TOKENS,
)
from atoms_backend.db.dependencies import get_db_session
from atoms_backend.db.models.media_model import (
    AssetBinding,
    AssetBindingScope,
    AssetBindingStatus,
    MediaAsset,
    MediaAssetStatus,
    MediaBlob,
    MediaUpload,
    MediaUploadStatus,
    MediaVariant,
)
from atoms_backend.db.models.session_model import (
    Message,
    Session,
    SessionRouteName,
    SessionStatus,
    SessionUsage,
)
from atoms_backend.db.models.user_model import User, UserRole
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.auth import (
    AuthenticatedUser,
    normalize_admin_username,
    validate_web_password,
)
from atoms_backend.services.deletion import DeletionCoordinator
from atoms_backend.services.media_storage import (
    BlobStoreUnavailableError,
    check_filesystem_free_space,
)
from atoms_backend.services.path_sanitizer import AssistantPathSanitizer
from atoms_backend.services.publish import PublishCoordinator
from atoms_backend.services.redis.dependency import get_redis_pool
from atoms_backend.services.serialization import (
    render_session_transcript_markdown,
    serialize_message,
    serialize_session,
)
from atoms_backend.services.session_data_storage import (
    SessionDataStore,
    SessionStorageError,
)
from atoms_backend.services.turn_coordinator import TurnCoordinator
from atoms_backend.services.user_admin import (
    create_user_account,
    delete_user_account,
    load_admin_user_summaries,
    patch_user_account,
    reset_user_password,
    revoke_user_sessions,
)
from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    WorkspaceService,
    parse_session_id,
)
from atoms_backend.settings import settings
from atoms_backend.time_utils import utc_now
from atoms_backend.web.api.sessions.data import (
    _parse_export_collection,
    _parse_read_query,
)
from atoms_backend.web.api.usage import (
    build_usage_sessions_response,
    parse_optional_owner_id_query,
)
from atoms_backend.web.auth_deps import parse_strict_json_object, require_admin

logger = logging.getLogger(__name__)

router = APIRouter()

_ADMIN_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}
_DELETION_STATUSES = (
    SessionStatus.DELETING,
    SessionStatus.DELETE_READY,
    SessionStatus.DELETE_FAILED,
)
_ACTIVE_MEDIA_STATUSES = (
    MediaAssetStatus.UPLOADING,
    MediaAssetStatus.PROCESSING,
    MediaAssetStatus.READY,
    MediaAssetStatus.FAILED,
)
_VALID_SORTS = frozenset(
    {
        "updated_at_desc",
        "created_at_desc",
        "tokens_desc",
        "media_bytes_desc",
    },
)
_MAX_SEARCH_QUERY_LEN = 128


def _parse_session_id_or_404(raw_session_id: str) -> uuid.UUID:
    try:
        return parse_session_id(raw_session_id)
    except InvalidSessionIdError as exc:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
            headers=dict(_ADMIN_HEADERS),
        ) from exc


def _parse_user_id_or_404(raw_user_id: str) -> uuid.UUID:
    try:
        return parse_session_id(raw_user_id)
    except InvalidSessionIdError as exc:
        raise ApiError(
            404,
            ErrorCode.USER_NOT_FOUND,
            "User not found.",
            headers=dict(_ADMIN_HEADERS),
        ) from exc


def _get_workspace_service(request: Request) -> WorkspaceService:
    service: WorkspaceService = request.app.state.workspace_service
    return service


def _get_data_store(request: Request) -> SessionDataStore:
    store: SessionDataStore = request.app.state.session_data_store
    return store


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


def _parse_user_role(raw_role: object) -> UserRole:
    if not isinstance(raw_role, str):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "role must be 'user' or 'admin'.",
            headers=dict(_ADMIN_HEADERS),
        )
    try:
        return UserRole(raw_role)
    except ValueError as exc:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "role must be 'user' or 'admin'.",
            headers=dict(_ADMIN_HEADERS),
        ) from exc


def _parse_max_retained_sessions(raw_limit: object) -> int:
    if (
        isinstance(raw_limit, bool)
        or not isinstance(raw_limit, int)
        or raw_limit < MIN_USER_MAX_RETAINED_SESSIONS
        or raw_limit > MAX_USER_MAX_RETAINED_SESSIONS
    ):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"max_retained_sessions must be an integer between "
            f"{MIN_USER_MAX_RETAINED_SESSIONS} and "
            f"{MAX_USER_MAX_RETAINED_SESSIONS}.",
            headers=dict(_ADMIN_HEADERS),
        )
    return raw_limit


async def _parse_create_user_body(
    request: Request,
) -> tuple[str, str, UserRole, int, bool]:
    """Parse strict JSON body for ``POST /api/admin/users``."""
    payload = await parse_strict_json_object(request, headers=_ADMIN_HEADERS)
    username = normalize_admin_username(payload.get("username"))
    if username is None:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Username must be 2-64 lowercase letters, digits, '.', '_', or '-', "
            "starting with a letter or digit.",
            headers=dict(_ADMIN_HEADERS),
        )
    password = validate_web_password(payload.get("password"))
    if password is None:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Password must be 8-128 non-blank characters.",
            headers=dict(_ADMIN_HEADERS),
        )
    role = _parse_user_role(payload["role"]) if "role" in payload else UserRole.USER
    max_retained_sessions = (
        _parse_max_retained_sessions(payload["max_retained_sessions"])
        if "max_retained_sessions" in payload
        else DEFAULT_MAX_RETAINED_SESSIONS
    )
    is_active = True
    if "is_active" in payload:
        raw_active = payload["is_active"]
        if not isinstance(raw_active, bool):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "is_active must be a boolean.",
                headers=dict(_ADMIN_HEADERS),
            )
        is_active = raw_active
    return username, password, role, max_retained_sessions, is_active


async def _parse_patch_user_body(
    request: Request,
) -> tuple[bool | None, UserRole | None, int | None]:
    """Parse strict JSON body for ``PATCH /api/admin/users/{user_id}``."""
    payload = await parse_strict_json_object(request, headers=_ADMIN_HEADERS)

    has_is_active = "is_active" in payload
    has_role = "role" in payload
    has_max_sessions = "max_retained_sessions" in payload
    if not has_is_active and not has_role and not has_max_sessions:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "At least one of is_active, role, or max_retained_sessions must be "
            "provided.",
            headers=dict(_ADMIN_HEADERS),
        )

    is_active: bool | None = None
    if has_is_active:
        raw_active = payload["is_active"]
        if not isinstance(raw_active, bool):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "is_active must be a boolean.",
                headers=dict(_ADMIN_HEADERS),
            )
        is_active = raw_active

    role: UserRole | None = None
    if has_role:
        role = _parse_user_role(payload["role"])

    max_retained_sessions: int | None = None
    if has_max_sessions:
        max_retained_sessions = _parse_max_retained_sessions(
            payload["max_retained_sessions"],
        )

    return is_active, role, max_retained_sessions


async def _parse_reset_password_body(request: Request) -> str:
    """Parse strict JSON body for ``POST /api/admin/users/{user_id}/reset-password``."""
    payload = await parse_strict_json_object(request, headers=_ADMIN_HEADERS)
    new_password = validate_web_password(payload.get("new_password"))
    if new_password is None:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "New password must be 8-128 non-blank characters.",
            headers=dict(_ADMIN_HEADERS),
        )
    return new_password


async def _load_admin_session_summaries(
    db: AsyncSession,
    data_store: SessionDataStore,
    sessions: list[Session],
) -> list[dict[str, Any]]:
    """Build ``AdminSessionSummary`` dicts for a list of sessions."""
    if not sessions:
        return []
    session_ids = [s.id for s in sessions]
    owner_ids = list({s.owner_id for s in sessions})

    owners = (await db.scalars(select(User).where(User.id.in_(owner_ids)))).all()
    owners_by_id = {u.id: u for u in owners}

    route_rows = (
        await db.execute(
            select(SessionRouteName.session_id, SessionRouteName.route_name)
            .where(SessionRouteName.session_id.in_(session_ids))
            .order_by(
                SessionRouteName.session_id.asc(), SessionRouteName.position.asc()
            ),
        )
    ).all()
    routes_by_session: dict[uuid.UUID, list[str]] = {}
    for sid, rname in route_rows:
        routes_by_session.setdefault(sid, []).append(rname)

    token_rows = (
        await db.execute(
            select(
                SessionUsage.session_id,
                func.coalesce(
                    func.sum(SessionUsage.input_tokens + SessionUsage.output_tokens),
                    0,
                ),
            )
            .where(SessionUsage.session_id.in_(session_ids))
            .group_by(SessionUsage.session_id),
        )
    ).all()
    tokens_by_session = {row[0]: int(row[1]) for row in token_rows}

    now = utc_now()
    expired_upload_exists = sa.exists(
        select(1).where(
            MediaUpload.asset_id == MediaAsset.id,
            MediaUpload.status == MediaUploadStatus.OPEN,
            MediaUpload.expires_at <= now,
        ),
    )
    media_rows = (
        await db.execute(
            select(
                AssetBinding.session_id,
                func.count(MediaAsset.id),
                func.coalesce(
                    func.sum(
                        sa.case(
                            (
                                MediaAsset.status != MediaAssetStatus.FAILED,
                                MediaAsset.size_bytes,
                            ),
                            else_=0,
                        ),
                    ),
                    0,
                ),
            )
            .join(MediaAsset, MediaAsset.id == AssetBinding.asset_id)
            .where(
                AssetBinding.session_id.in_(session_ids),
                AssetBinding.scope == AssetBindingScope.SESSION_DRAFT,
                AssetBinding.status == AssetBindingStatus.ACTIVE,
                MediaAsset.status.in_(_ACTIVE_MEDIA_STATUSES),
                sa.not_(
                    sa.and_(
                        MediaAsset.status == MediaAssetStatus.UPLOADING,
                        expired_upload_exists,
                    ),
                ),
            )
            .group_by(AssetBinding.session_id),
        )
    ).all()
    media_by_session = {row[0]: (int(row[1]), int(row[2])) for row in media_rows}

    summaries: list[dict[str, Any]] = []
    for session in sessions:
        owner = owners_by_id.get(session.owner_id)
        media_count, media_bytes = media_by_session.get(session.id, (0, 0))
        submission_count = 0
        try:
            stats = await data_store.read_session_stats(session_id=str(session.id))
            submission_count = int(stats.get("total_records", 0))
        except (SessionStorageError, Exception):
            submission_count = 0
        base = serialize_session(session)
        base.update(
            {
                "owner_id": str(session.owner_id),
                "owner_username": owner.username if owner is not None else "",
                "owner_is_active": bool(owner.is_active)
                if owner is not None
                else False,
                "route_names": routes_by_session.get(session.id, []),
                "total_tokens": tokens_by_session.get(session.id, 0),
                "media_count": media_count,
                "media_bytes": media_bytes,
                "submission_count": submission_count,
            },
        )
        summaries.append(base)
    return summaries


@router.get("/overview")
async def get_admin_overview(
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Return global platform health, capacity, usage, and storage metrics."""
    try:
        user_stats = (
            await db_session.execute(
                select(
                    func.count(User.id),
                    func.coalesce(
                        func.sum(sa.case((User.is_active.is_(True), 1), else_=0)),
                        0,
                    ),
                    func.coalesce(
                        func.sum(
                            sa.case((User.role == UserRole.ADMIN, 1), else_=0),
                        ),
                        0,
                    ),
                    func.coalesce(
                        func.sum(
                            sa.case(
                                (
                                    sa.and_(
                                        User.role == UserRole.ADMIN,
                                        User.is_active.is_(True),
                                    ),
                                    1,
                                ),
                                else_=0,
                            ),
                        ),
                        0,
                    ),
                ),
            )
        ).one()

        session_stats = (
            await db_session.execute(
                select(
                    func.count(Session.id),
                    func.coalesce(
                        func.sum(
                            sa.case(
                                (
                                    sa.and_(
                                        Session.published_url.is_not(None),
                                        Session.status.not_in(_DELETION_STATUSES),
                                    ),
                                    1,
                                ),
                                else_=0,
                            ),
                        ),
                        0,
                    ),
                    func.coalesce(
                        func.sum(
                            sa.case(
                                (Session.status.in_(_DELETION_STATUSES), 1),
                                else_=0,
                            ),
                        ),
                        0,
                    ),
                ),
            )
        ).one()

        usage_stats = (
            await db_session.execute(
                select(
                    func.coalesce(func.sum(SessionUsage.input_tokens), 0),
                    func.coalesce(func.sum(SessionUsage.output_tokens), 0),
                    func.coalesce(func.sum(SessionUsage.cached_input_tokens), 0),
                    func.coalesce(func.sum(SessionUsage.request_count), 0),
                ),
            )
        ).one()

        blob_stats = (
            await db_session.execute(
                select(
                    func.count(MediaBlob.id),
                    func.coalesce(func.sum(MediaBlob.size_bytes), 0),
                ).where(MediaBlob.ref_count > 0),
            )
        ).one()

        logical_bytes = await db_session.scalar(
            select(func.coalesce(func.sum(MediaVariant.size_bytes), 0))
            .join(MediaBlob, MediaBlob.id == MediaVariant.blob_id)
            .where(MediaBlob.ref_count > 0),
        )

        now = utc_now()
        expired_upload_exists = sa.exists(
            select(1).where(
                MediaUpload.asset_id == MediaAsset.id,
                MediaUpload.status == MediaUploadStatus.OPEN,
                MediaUpload.expires_at <= now,
            ),
        )
        media_asset_count = await db_session.scalar(
            select(func.count(MediaAsset.id))
            .join(AssetBinding, AssetBinding.asset_id == MediaAsset.id)
            .where(
                AssetBinding.scope == AssetBindingScope.SESSION_DRAFT,
                AssetBinding.status == AssetBindingStatus.ACTIVE,
                MediaAsset.status.in_(_ACTIVE_MEDIA_STATUSES),
                sa.not_(
                    sa.and_(
                        MediaAsset.status == MediaAssetStatus.UPLOADING,
                        expired_upload_exists,
                    ),
                ),
            ),
        )
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to build admin overview metrics")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=dict(_ADMIN_HEADERS),
        ) from exc

    turn_coordinator: TurnCoordinator = request.app.state.turn_coordinator
    publish_coordinator: PublishCoordinator = request.app.state.publish_coordinator
    generating_turns, queued_turns = turn_coordinator.runtime_snapshot()
    publish_busy, publishing_session_id = publish_coordinator.runtime_snapshot()

    host_free_pct: float | None = None
    host_free_bytes: int | None = None
    host_total_bytes: int | None = None
    try:
        fs = check_filesystem_free_space(settings.data_dir)
        host_free_pct = round(fs.free_pct, 1)
        host_free_bytes = fs.free_bytes
        host_total_bytes = fs.total_bytes
    except (BlobStoreUnavailableError, OSError):
        pass

    input_tokens = int(usage_stats[0] or 0)
    output_tokens = int(usage_stats[1] or 0)
    cached_input_tokens = int(usage_stats[2] or 0)
    request_count = int(usage_stats[3] or 0)

    return JSONResponse(
        status_code=200,
        content={
            "users": {
                "total": int(user_stats[0] or 0),
                "active": int(user_stats[1] or 0),
                "admins": int(user_stats[2] or 0),
                "active_admins": int(user_stats[3] or 0),
            },
            "sessions": {
                "total": int(session_stats[0] or 0),
                "published": int(session_stats[1] or 0),
                "deleting": int(session_stats[2] or 0),
                "global_limit": GLOBAL_MAX_RETAINED_SESSIONS,
            },
            "runtime": {
                "generating_turns": generating_turns,
                "queued_turns": queued_turns,
                "max_concurrent_turns": max(1, settings.max_concurrent_turns),
                "publish_busy": publish_busy,
                "publishing_session_id": publishing_session_id,
            },
            "usage": {
                "total_tokens": input_tokens + output_tokens,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cached_input_tokens": cached_input_tokens,
                "request_count": request_count,
                "session_token_limit": SESSION_TOKEN_LIMIT_TOKENS,
            },
            "storage": {
                "host_disk_free_pct": host_free_pct,
                "host_disk_free_bytes": host_free_bytes,
                "host_disk_total_bytes": host_total_bytes,
                "host_disk_min_free_pct": float(settings.media_disk_min_free_pct),
                "media_backend": settings.media_storage_backend,
                "media_blob_count": int(blob_stats[0] or 0),
                "media_physical_bytes": int(blob_stats[1] or 0),
                "media_logical_bytes": int(logical_bytes or 0),
                "media_asset_count": int(media_asset_count or 0),
            },
        },
        headers=dict(_ADMIN_HEADERS),
    )


@router.get("/usage/sessions")
async def get_admin_usage_sessions(
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Canonical /api/admin/* alias of GET /api/usage/sessions."""
    return await build_usage_sessions_response(request, db_session)


def _parse_admin_sessions_query(  # noqa: C901
    request: Request,
) -> tuple[uuid.UUID | None, SessionStatus | None, str | None, str]:
    """Validate optional owner_id, status, q, and sort query parameters."""
    params = request.query_params
    owner_id = parse_optional_owner_id_query(request)

    status_filter: SessionStatus | None = None
    if "status" in params:
        values = params.getlist("status")
        if len(values) != 1:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Invalid status filter.",
                headers=dict(_ADMIN_HEADERS),
            )
        try:
            status_filter = SessionStatus(values[0])
        except ValueError as exc:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Invalid status filter.",
                headers=dict(_ADMIN_HEADERS),
            ) from exc

    search_q: str | None = None
    if "q" in params:
        values = params.getlist("q")
        if len(values) != 1:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Invalid search query.",
                headers=dict(_ADMIN_HEADERS),
            )
        raw_q = values[0]
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_q):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Search query contains invalid control characters.",
                headers=dict(_ADMIN_HEADERS),
            )
        trimmed = raw_q.strip()
        if len(trimmed) > _MAX_SEARCH_QUERY_LEN:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                f"Search query must be at most {_MAX_SEARCH_QUERY_LEN} characters.",
                headers=dict(_ADMIN_HEADERS),
            )
        if trimmed:
            search_q = trimmed.lower()

    sort_key = "updated_at_desc"
    if "sort" in params:
        values = params.getlist("sort")
        if len(values) != 1 or values[0] not in _VALID_SORTS:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Invalid sort parameter.",
                headers=dict(_ADMIN_HEADERS),
            )
        sort_key = values[0]

    return owner_id, status_filter, search_q, sort_key


@router.get("/sessions")
async def list_admin_sessions(
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """List all retained sessions across all users with filters and stats."""
    owner_id, status_filter, search_q, sort_key = _parse_admin_sessions_query(request)
    try:
        stmt = select(Session)
        if owner_id is not None:
            stmt = stmt.where(Session.owner_id == owner_id)
        if status_filter is not None:
            stmt = stmt.where(Session.status == status_filter)
        stmt = stmt.order_by(Session.updated_at.desc(), Session.id.desc())
        sessions = list((await db_session.scalars(stmt)).all())
        summaries = await _load_admin_session_summaries(
            db_session,
            _get_data_store(request),
            sessions,
        )
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to list admin sessions")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=dict(_ADMIN_HEADERS),
        ) from exc

    if search_q is not None:
        summaries = [
            item
            for item in summaries
            if (
                search_q in str(item["title"]).lower()
                or search_q in str(item["owner_username"]).lower()
                or search_q in str(item["id"]).lower()
                or any(search_q in r.lower() for r in item["route_names"])
            )
        ]

    if sort_key == "created_at_desc":
        summaries.sort(key=lambda x: (x["created_at"], x["id"]), reverse=True)
    elif sort_key == "tokens_desc":
        summaries.sort(key=lambda x: (int(x["total_tokens"]), x["id"]), reverse=True)
    elif sort_key == "media_bytes_desc":
        summaries.sort(key=lambda x: (int(x["media_bytes"]), x["id"]), reverse=True)
    else:
        summaries.sort(key=lambda x: (x["updated_at"], x["id"]), reverse=True)

    return JSONResponse(
        status_code=200,
        content={"sessions": summaries, "total": len(summaries)},
        headers=dict(_ADMIN_HEADERS),
    )


@router.get("/sessions/{session_id}")
async def get_admin_session(
    session_id: str,
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Return full AdminSessionSummary for any retained session."""
    parsed = _parse_session_id_or_404(session_id)
    try:
        session = await db_session.get(Session, parsed)
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to load session for admin inspect")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=dict(_ADMIN_HEADERS),
        ) from exc
    if session is None:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
            headers=dict(_ADMIN_HEADERS),
        )
    summaries = await _load_admin_session_summaries(
        db_session,
        _get_data_store(request),
        [session],
    )
    return JSONResponse(
        status_code=200,
        content=summaries[0],
        headers=dict(_ADMIN_HEADERS),
    )


@router.get("/sessions/{session_id}/messages")
async def get_admin_session_messages(
    session_id: str,
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Read-only cross-user chat message history inspection."""
    parsed = _parse_session_id_or_404(session_id)
    session = await db_session.get(Session, parsed)
    if session is None:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
            headers=dict(_ADMIN_HEADERS),
        )
    rows = await db_session.execute(
        select(Message)
        .where(Message.session_id == parsed)
        .order_by(Message.created_at.asc(), Message.id.asc()),
    )
    messages = list(rows.scalars().fetchall())
    workspace_service = _get_workspace_service(request)
    workspace_path: Path | None = None
    with contextlib.suppress(Exception):
        workspace_path = workspace_service.workspace_path(parsed)
    assistant_sanitizer = AssistantPathSanitizer.for_workspace(
        workspace_path=workspace_path,
        session_id=str(parsed),
        data_dir=workspace_service.data_dir,
    )
    return JSONResponse(
        status_code=200,
        content={
            "messages": [
                serialize_message(
                    message,
                    assistant_path_sanitizer=assistant_sanitizer,
                )
                for message in messages
            ],
        },
        headers=dict(_ADMIN_HEADERS),
    )


@router.get("/sessions/{session_id}/transcript.md")
async def export_admin_session_transcript(
    session_id: str,
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> Response:
    """Read-only cross-user Markdown transcript download."""
    parsed = _parse_session_id_or_404(session_id)
    session = await db_session.get(Session, parsed)
    if session is None:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
            headers=dict(_ADMIN_HEADERS),
        )
    rows = await db_session.execute(
        select(Message)
        .where(Message.session_id == parsed)
        .order_by(Message.created_at.asc(), Message.id.asc()),
    )
    messages = list(rows.scalars().fetchall())
    workspace_service = _get_workspace_service(request)
    workspace_path: Path | None = None
    with contextlib.suppress(Exception):
        workspace_path = workspace_service.workspace_path(parsed)
    assistant_sanitizer = AssistantPathSanitizer.for_workspace(
        workspace_path=workspace_path,
        session_id=str(parsed),
        data_dir=workspace_service.data_dir,
    )
    content = render_session_transcript_markdown(
        session,
        messages,
        assistant_path_sanitizer=assistant_sanitizer,
    )
    return Response(
        content=content,
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": (
                f'attachment; filename="aether-{str(parsed)[:8]}-transcript.md"'
            ),
            **_ADMIN_HEADERS,
        },
    )


@router.get("/sessions/{session_id}/data")
async def get_admin_session_data(
    session_id: str,
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Read-only cross-user form submission inspection."""
    parsed = _parse_session_id_or_404(session_id)
    session = await db_session.get(Session, parsed)
    if session is None:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
            headers=dict(_ADMIN_HEADERS),
        )
    collection, limit = _parse_read_query(request)
    store = _get_data_store(request)
    try:
        payload: dict[str, Any] = await store.read_session_data(
            session_id=str(parsed),
            collection=collection,
            limit=limit,
        )
    except (SessionStorageError, Exception) as exc:
        logger.error("Admin website data read failed (%s)", type(exc).__name__)
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=dict(_ADMIN_HEADERS),
        ) from exc
    return JSONResponse(status_code=200, content=payload, headers=dict(_ADMIN_HEADERS))


@router.get("/sessions/{session_id}/data/stats")
async def get_admin_session_data_stats(
    session_id: str,
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """Read-only cross-user form submission statistics."""
    parsed = _parse_session_id_or_404(session_id)
    session = await db_session.get(Session, parsed)
    if session is None:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
            headers=dict(_ADMIN_HEADERS),
        )
    store = _get_data_store(request)
    try:
        payload: dict[str, Any] = await store.read_session_stats(
            session_id=str(parsed),
        )
    except (SessionStorageError, Exception) as exc:
        logger.error("Admin website data stats failed (%s)", type(exc).__name__)
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=dict(_ADMIN_HEADERS),
        ) from exc
    return JSONResponse(status_code=200, content=payload, headers=dict(_ADMIN_HEADERS))


@router.get("/sessions/{session_id}/data/export.csv")
async def export_admin_session_data_csv(
    session_id: str,
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> Response:
    """Read-only cross-user form submission CSV export."""
    parsed = _parse_session_id_or_404(session_id)
    session = await db_session.get(Session, parsed)
    if session is None:
        raise ApiError(
            404,
            ErrorCode.SESSION_NOT_FOUND,
            "Session not found.",
            headers=dict(_ADMIN_HEADERS),
        )
    collection = _parse_export_collection(request)
    store = _get_data_store(request)
    try:
        content = await store.export_session_csv(
            session_id=str(parsed),
            collection=collection,
        )
    except (SessionStorageError, Exception) as exc:
        logger.error("Admin website data CSV export failed (%s)", type(exc).__name__)
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=dict(_ADMIN_HEADERS),
        ) from exc
    short_id = parsed.hex[:8]
    filter_part = collection if collection is not None else "all"
    filename = f"aether-{short_id}-{filter_part}.csv"
    return Response(
        content=content,
        status_code=200,
        headers={
            "Content-Type": "text/csv; charset=utf-8",
            "Content-Disposition": f'attachment; filename="{filename}"',
            **_ADMIN_HEADERS,
        },
    )


@router.post("/sessions/{session_id}/delete", status_code=202)
async def admin_start_session_deletion(
    session_id: str,
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
) -> JSONResponse:
    """Initiate or retry 3-step staged deletion cleanup for any user's session."""
    parsed = _parse_session_id_or_404(session_id)
    coordinator: DeletionCoordinator = request.app.state.deletion_coordinator
    session_json = await coordinator.request_delete(str(parsed), owner_id=None)
    return JSONResponse(
        status_code=202,
        content=session_json,
        headers=dict(_ADMIN_HEADERS),
    )


@router.delete("/sessions/{session_id}", status_code=204)
async def admin_delete_session(
    session_id: str,
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
) -> Response:
    """Permanently delete any user's delete_ready session."""
    parsed = _parse_session_id_or_404(session_id)
    coordinator: DeletionCoordinator = request.app.state.deletion_coordinator
    await coordinator.delete_session(str(parsed), owner_id=None)
    return Response(status_code=204, headers=dict(_ADMIN_HEADERS))


@router.get("/users")
async def list_admin_users(
    _admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
) -> JSONResponse:
    """List all user accounts ordered admin-first, then username ascending."""
    try:
        users = await load_admin_user_summaries(db_session)
    except Exception as exc:
        with contextlib.suppress(Exception):
            await db_session.rollback()
        logger.error("Failed to list admin users")
        raise ApiError(
            500,
            ErrorCode.INTERNAL_ERROR,
            "Internal server error.",
            headers=dict(_ADMIN_HEADERS),
        ) from exc
    return JSONResponse(
        status_code=200,
        content={"users": users, "total": len(users)},
        headers=dict(_ADMIN_HEADERS),
    )


@router.post("/users", status_code=201)
async def create_admin_user(
    request: Request,
    _admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
) -> JSONResponse:
    """Create a new user account in PostgreSQL users (admin-only)."""
    (
        username,
        password,
        role,
        max_retained_sessions,
        is_active,
    ) = await _parse_create_user_body(request)
    if getattr(request.app.state, "db_session_factory", None) is not None:
        await db_session.rollback()
    db_factory = _db_factory_from_request(request, db_session)
    user_summary = await create_user_account(
        username=username,
        password=password,
        role=role,
        max_retained_sessions=max_retained_sessions,
        is_active=is_active,
        db_factory=db_factory,
        redis_pool=redis_pool,
    )
    return JSONResponse(
        status_code=201,
        content={"user": user_summary},
        headers=dict(_ADMIN_HEADERS),
    )


@router.patch("/users/{user_id}")
async def patch_admin_user(
    user_id: str,
    request: Request,
    admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
) -> JSONResponse:
    """Enable/disable a user, change role, and/or update session quota."""
    target_user_id = _parse_user_id_or_404(user_id)
    # Verify target exists BEFORE body validation (contract step 3 -> step 4).
    existing = await db_session.get(User, target_user_id)
    if existing is None:
        raise ApiError(
            404,
            ErrorCode.USER_NOT_FOUND,
            "User not found.",
            headers=dict(_ADMIN_HEADERS),
        )
    is_active, role, max_retained_sessions = await _parse_patch_user_body(request)
    # Release read snapshot before FOR UPDATE transaction when using a separate
    # DB session factory; never roll back a borrowed savepoint session in tests.
    if getattr(request.app.state, "db_session_factory", None) is not None:
        await db_session.rollback()

    db_factory = _db_factory_from_request(request, db_session)
    user_summary, offline = await patch_user_account(
        target_user_id=target_user_id,
        actor_user_id=admin.id,
        is_active=is_active,
        role=role,
        max_retained_sessions=max_retained_sessions,
        db_factory=db_factory,
        workspace_service=_get_workspace_service(request),
        redis_pool=redis_pool,
        session_hub=getattr(request.app.state, "session_hub", None),
        turn_coordinator=getattr(request.app.state, "turn_coordinator", None),
        publish_coordinator=getattr(request.app.state, "publish_coordinator", None),
        media_service=getattr(request.app.state, "media_service", None),
        fail_on_redis_error=True,
    )
    return JSONResponse(
        status_code=200,
        content={
            "user": user_summary,
            "offline_enforcement": offline.to_dict(),
        },
        headers=dict(_ADMIN_HEADERS),
    )


@router.post("/users/{user_id}/reset-password")
async def reset_admin_user_password(
    user_id: str,
    request: Request,
    admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
) -> JSONResponse:
    """Admin resets another user's password and revokes their active sessions."""
    target_user_id = _parse_user_id_or_404(user_id)
    existing = await db_session.get(User, target_user_id)
    if existing is None:
        raise ApiError(
            404,
            ErrorCode.USER_NOT_FOUND,
            "User not found.",
            headers=dict(_ADMIN_HEADERS),
        )
    new_password = await _parse_reset_password_body(request)
    if getattr(request.app.state, "db_session_factory", None) is not None:
        await db_session.rollback()

    db_factory = _db_factory_from_request(request, db_session)
    user_summary = await reset_user_password(
        target_user_id=target_user_id,
        actor_user_id=admin.id,
        new_password=new_password,
        db_factory=db_factory,
        redis_pool=redis_pool,
        session_hub=getattr(request.app.state, "session_hub", None),
        fail_on_redis_error=True,
    )
    return JSONResponse(
        status_code=200,
        content={"user": user_summary},
        headers=dict(_ADMIN_HEADERS),
    )


@router.post("/users/{user_id}/revoke-sessions")
async def revoke_admin_user_sessions(
    user_id: str,
    request: Request,
    admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
) -> JSONResponse:
    """Force sign-out for another user across all sessions and WebSockets."""
    target_user_id = _parse_user_id_or_404(user_id)
    if getattr(request.app.state, "db_session_factory", None) is not None:
        await db_session.rollback()

    db_factory = _db_factory_from_request(request, db_session)
    user_summary = await revoke_user_sessions(
        target_user_id=target_user_id,
        actor_user_id=admin.id,
        db_factory=db_factory,
        redis_pool=redis_pool,
        session_hub=getattr(request.app.state, "session_hub", None),
        fail_on_redis_error=True,
    )
    return JSONResponse(
        status_code=200,
        content={"user": user_summary},
        headers=dict(_ADMIN_HEADERS),
    )


@router.delete("/users/{user_id}", status_code=204)
async def delete_admin_user(
    user_id: str,
    request: Request,
    admin: AuthenticatedUser = Depends(require_admin),
    db_session: AsyncSession = Depends(get_db_session),
    redis_pool: ConnectionPool = Depends(get_redis_pool),
) -> Response:
    """Permanently delete a user owning 0 retained sessions and 0 media assets."""
    target_user_id = _parse_user_id_or_404(user_id)
    if getattr(request.app.state, "db_session_factory", None) is not None:
        await db_session.rollback()

    db_factory = _db_factory_from_request(request, db_session)
    await delete_user_account(
        target_user_id=target_user_id,
        actor_user_id=admin.id,
        db_factory=db_factory,
        redis_pool=redis_pool,
        session_hub=getattr(request.app.state, "session_hub", None),
        fail_on_redis_error=True,
    )
    return Response(status_code=204, headers=dict(_ADMIN_HEADERS))
