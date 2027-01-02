"""Admin user management and account disable-offline enforcement service.

Shared by ``PATCH /api/admin/users/{user_id}`` and ``python -m atoms_backend.cli
set-user-active`` so both paths execute identical guardrails and offline teardown.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import stat
import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa
from redis.asyncio import ConnectionPool
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.constants import PUBLISH_METADATA_FILENAME
from atoms_backend.db.models.media_model import (
    AssetBinding,
    AssetBindingScope,
    AssetBindingStatus,
    MediaAsset,
)
from atoms_backend.db.models.session_model import (
    Session,
    SessionStatus,
    SessionUsage,
)
from atoms_backend.db.models.user_model import InviteCode, User, UserRole
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services import deletion_storage
from atoms_backend.services.auth import (
    AuthStoreUnavailableError,
    CachedUserState,
    hash_password,
    write_user_state_cache_if_fresh,
)
from atoms_backend.services.route_config import load_route_names
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.time_utils import format_iso_utc, next_after, utc_now

if TYPE_CHECKING:
    from atoms_backend.services.media_service import MediaAssetService
    from atoms_backend.services.publish import PublishCoordinator
    from atoms_backend.services.session_hub import SessionHub
    from atoms_backend.services.turn_coordinator import TurnCoordinator

logger = logging.getLogger(__name__)

_DELETION_STATUSES = frozenset(
    {
        SessionStatus.DELETING,
        SessionStatus.DELETE_READY,
        SessionStatus.DELETE_FAILED,
    },
)
_ADMIN_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


@dataclass(frozen=True, slots=True)
class OfflineEnforcementResult:
    """Summary of published-site offline enforcement during account disable."""

    sites_taken_offline: int
    failed_session_ids: list[str]

    def to_dict(self) -> dict[str, Any]:
        """Serialize to contract ``offline_enforcement`` JSON object."""
        return {
            "sites_taken_offline": self.sites_taken_offline,
            "failed_session_ids": list(self.failed_session_ids),
        }


def serialize_admin_user_summary(
    user: User,
    *,
    session_count: int,
    total_tokens: int,
    invited_by_code_prefix: str | None = None,
) -> dict[str, Any]:
    """Serialize one ``AdminUserSummary`` object matching docs/API_CONTRACT.md."""
    return {
        "id": str(user.id),
        "username": user.username,
        "role": user.role.value,
        "is_active": bool(user.is_active),
        "max_retained_sessions": int(user.max_retained_sessions),
        "session_count": int(session_count),
        "total_tokens": int(total_tokens),
        "lifetime_tokens_used": int(user.lifetime_tokens_used or 0),
        "max_total_tokens": (
            int(user.max_total_tokens) if user.max_total_tokens is not None else None
        ),
        "invited_by_code_prefix": invited_by_code_prefix,
        "last_login_at": (
            format_iso_utc(user.last_login_at)
            if user.last_login_at is not None
            else None
        ),
        "created_at": format_iso_utc(user.created_at),
        "updated_at": format_iso_utc(user.updated_at),
    }


async def load_admin_user_summaries(
    db: AsyncSession,
    *,
    user_ids: Sequence[uuid.UUID] | None = None,
) -> list[dict[str, Any]]:
    """Load ordered ``AdminUserSummary`` dicts with session & token aggregates."""
    role_rank = sa.case((User.role == UserRole.ADMIN, 0), else_=1)
    stmt = (
        select(User, InviteCode.code_prefix)
        .outerjoin(InviteCode, User.invited_by_code_id == InviteCode.id)
        .order_by(role_rank.asc(), User.username.asc(), User.id.asc())
    )
    if user_ids is not None:
        if not user_ids:
            return []
        stmt = stmt.where(User.id.in_(user_ids))
    user_rows = (await db.execute(stmt)).all()
    if not user_rows:
        return []
    ids = [user.id for user, _prefix in user_rows]

    count_rows = (
        await db.execute(
            select(Session.owner_id, func.count(Session.id))
            .where(Session.owner_id.in_(ids))
            .group_by(Session.owner_id),
        )
    ).all()
    counts_by_user = {row[0]: int(row[1]) for row in count_rows}

    token_rows = (
        await db.execute(
            select(
                Session.owner_id,
                func.coalesce(
                    func.sum(SessionUsage.input_tokens + SessionUsage.output_tokens),
                    0,
                ),
            )
            .join(SessionUsage, SessionUsage.session_id == Session.id)
            .where(Session.owner_id.in_(ids))
            .group_by(Session.owner_id),
        )
    ).all()
    tokens_by_user = {row[0]: int(row[1]) for row in token_rows}

    return [
        serialize_admin_user_summary(
            user,
            session_count=counts_by_user.get(user.id, 0),
            total_tokens=tokens_by_user.get(user.id, 0),
            invited_by_code_prefix=code_prefix,
        )
        for user, code_prefix in user_rows
    ]


def _reset_publish_json_sync(  # noqa: C901
    workspace_service: WorkspaceService,
    session_id: uuid.UUID,
) -> None:
    """Symlink-safely reset ``workspaces/<id>/publish.json`` iff workspace exists.

    Never recreates a missing workspace directory (avoiding races with
    ``DeletionCoordinator.clean_files``) and uses ``O_NOFOLLOW`` + ``fstat``
    inside the session-writable directory.
    """
    workspaces_root = workspace_service.workspaces_root()
    try:
        root_info = workspaces_root.lstat()
    except OSError:
        return
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        return
    workspace_dir = workspaces_root / str(session_id)
    open_dir_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    try:
        dir_fd = os.open(workspace_dir, open_dir_flags)
    except OSError:
        return
    try:
        dir_info = os.fstat(dir_fd)
        if not stat.S_ISDIR(dir_info.st_mode):
            return
        payload = (
            json.dumps(
                {
                    "session_id": str(session_id),
                    "published_url": None,
                    "published_at": None,
                    "version": None,
                },
                indent=2,
            )
            + "\n"
        ).encode("utf-8")
        # If publish.json is a symlink, unlink the symlink itself without following.
        with contextlib.suppress(FileNotFoundError):
            existing = os.lstat(PUBLISH_METADATA_FILENAME, dir_fd=dir_fd)
            if stat.S_ISLNK(existing.st_mode):
                os.unlink(PUBLISH_METADATA_FILENAME, dir_fd=dir_fd)
        tmp_name = f".{PUBLISH_METADATA_FILENAME}.tmp-{secrets.token_hex(6)}"
        flags = (
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
        )
        file_fd = os.open(tmp_name, flags, 0o644, dir_fd=dir_fd)
        try:
            os.fchmod(file_fd, 0o644)
            if os.geteuid() == 0:
                with contextlib.suppress(OSError):
                    os.fchown(file_fd, dir_info.st_uid, dir_info.st_gid)
            view = memoryview(payload)
            written = 0
            while written < len(view):
                written += os.write(file_fd, view[written:])
            os.fsync(file_fd)
        except BaseException:
            os.close(file_fd)
            with contextlib.suppress(OSError):
                os.unlink(tmp_name, dir_fd=dir_fd)
            raise
        else:
            os.close(file_fd)
        try:
            os.replace(
                tmp_name,
                PUBLISH_METADATA_FILENAME,
                src_dir_fd=dir_fd,
                dst_dir_fd=dir_fd,
            )
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name, dir_fd=dir_fd)
            raise
    except OSError:
        logger.warning(
            "Best-effort publish.json reset skipped for session %s",
            session_id,
        )
    finally:
        os.close(dir_fd)


def _has_published_artifacts_sync(
    workspace_service: WorkspaceService,
    session_id: uuid.UUID,
    route_names: Sequence[str],
) -> bool:
    """Return whether ``published/<id>`` or any alias mapping exists on disk."""
    published_root = workspace_service.published_root()
    try:
        root_info = published_root.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        return False
    for name in (str(session_id), *route_names):
        if not name or "/" in name or "\\" in name or name in {".", ".."}:
            continue
        candidate = published_root / name
        try:
            candidate.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            return True
        return True
    return False


async def _take_single_session_offline(
    *,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    workspace_service: WorkspaceService,
    media_service: MediaAssetService | None,
    session_id: uuid.UUID,
) -> bool:
    """Check and take one session offline; return True if a site was taken offline."""
    async with db_factory() as db:
        session = await db.get(Session, session_id)
        if session is None:
            return False
        route_names = await load_route_names(db, session_id)
        has_pub_bindings = bool(
            await db.scalar(
                select(AssetBinding.id)
                .where(
                    AssetBinding.session_id == session_id,
                    AssetBinding.scope == AssetBindingScope.PUBLISHED_SNAPSHOT,
                    AssetBinding.status.in_(
                        (AssetBindingStatus.ACTIVE, AssetBindingStatus.STAGING),
                    ),
                )
                .limit(1),
            ),
        )
        has_published_url = session.published_url is not None
        session_status = session.status

    has_disk_site = await asyncio.to_thread(
        _has_published_artifacts_sync,
        workspace_service,
        session_id,
        route_names,
    )
    if not (has_published_url or has_pub_bindings or has_disk_site):
        return False

    # 1) Remove published/<id>/ and all custom route alias filesystem mappings.
    await asyncio.to_thread(
        deletion_storage.remove_published_site,
        workspace_service,
        session_id,
        route_names=route_names,
    )
    # 2) Revoke all active/staging published_snapshot media bindings & /m/... objects
    #    while preserving session_draft bindings and draft assets.
    if media_service is not None:
        await media_service.revoke_session_published_media(
            session_id,
            schedule_blob_gc=True,
        )
    # 3) Clear published_url/published_at only AFTER offline teardown succeeds.
    async with db_factory() as db:
        fresh = await db.get(Session, session_id)
        if fresh is not None:
            fresh.published_url = None
            fresh.published_at = None
            fresh.updated_at = next_after(fresh.updated_at, utc_now())
            await db.commit()
            session_status = fresh.status
    # 4) Best-effort symlink-safe publish.json reset when not deleting.
    if session_status not in _DELETION_STATUSES:
        await asyncio.to_thread(_reset_publish_json_sync, workspace_service, session_id)
    return True


async def _enforce_user_sites_offline(
    *,
    target_user_id: uuid.UUID,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    workspace_service: WorkspaceService,
    turn_coordinator: TurnCoordinator | None,
    media_service: MediaAssetService | None,
) -> OfflineEnforcementResult:
    """Take every published/publishing session of ``target_user_id`` offline."""
    async with db_factory() as db:
        session_ids = list(
            (
                await db.scalars(
                    select(Session.id)
                    .where(Session.owner_id == target_user_id)
                    .order_by(Session.updated_at.desc(), Session.id.desc()),
                )
            ).all(),
        )
    sites_taken_offline = 0
    failed_session_ids: list[str] = []
    for session_id in session_ids:
        try:
            if turn_coordinator is not None:
                async with turn_coordinator.session_order_lock(str(session_id)):
                    taken = await _take_single_session_offline(
                        db_factory=db_factory,
                        workspace_service=workspace_service,
                        media_service=media_service,
                        session_id=session_id,
                    )
            else:
                taken = await _take_single_session_offline(
                    db_factory=db_factory,
                    workspace_service=workspace_service,
                    media_service=media_service,
                    session_id=session_id,
                )
            if taken:
                sites_taken_offline += 1
        except Exception:
            logger.error(
                "Offline enforcement failed for session %s of disabled user %s",
                session_id,
                target_user_id,
            )
            failed_session_ids.append(str(session_id))
    return OfflineEnforcementResult(
        sites_taken_offline=sites_taken_offline,
        failed_session_ids=failed_session_ids,
    )


async def _sync_redis_then_disconnect_ws(
    *,
    user_id: uuid.UUID,
    state: User | CachedUserState,
    redis_pool: ConnectionPool | None,
    session_hub: SessionHub | None,
    disconnect_ws: bool,
    fail_on_redis_error: bool,
    log_context: str,
) -> None:
    """Write monotonic Redis user state FIRST, then unconditionally disconnect WS."""
    try:
        if redis_pool is not None:
            try:
                await write_user_state_cache_if_fresh(redis_pool, state)
            except AuthStoreUnavailableError as exc:
                logger.error(
                    "Failed to update Redis user state during %s",
                    log_context,
                )
                if fail_on_redis_error:
                    raise ApiError(
                        503,
                        ErrorCode.SERVICE_UNAVAILABLE,
                        "The service is temporarily unavailable.",
                        headers=dict(_ADMIN_HEADERS),
                    ) from exc
    finally:
        if disconnect_ws and session_hub is not None:
            with contextlib.suppress(Exception):
                await session_hub.disconnect_by_user(str(user_id), code=1008)


async def create_user_account(
    *,
    username: str,
    password: str,
    role: UserRole,
    max_retained_sessions: int,
    is_active: bool,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    max_total_tokens: int | None = None,
    redis_pool: ConnectionPool | None = None,
) -> dict[str, Any]:
    """Create a new user account with case-insensitive uniqueness and off-loop hash."""
    async with db_factory() as db:
        duplicate_id = await db.scalar(
            select(User.id).where(func.lower(User.username) == username).limit(1),
        )
        if duplicate_id is not None:
            raise ApiError(
                409,
                ErrorCode.USERNAME_ALREADY_EXISTS,
                "A user with this username already exists.",
                headers=dict(_ADMIN_HEADERS),
            )

    password_hash = await asyncio.to_thread(hash_password, password)

    async with db_factory() as db:
        duplicate_id = await db.scalar(
            select(User.id).where(func.lower(User.username) == username).limit(1),
        )
        if duplicate_id is not None:
            raise ApiError(
                409,
                ErrorCode.USERNAME_ALREADY_EXISTS,
                "A user with this username already exists.",
                headers=dict(_ADMIN_HEADERS),
            )
        now = utc_now()
        user = User(
            id=uuid.uuid4(),
            username=username,
            password_hash=password_hash,
            role=role,
            is_active=is_active,
            max_retained_sessions=max_retained_sessions,
            max_total_tokens=max_total_tokens,
            lifetime_tokens_used=0,
            invited_by_code_id=None,
            auth_version=1,
            password_updated_at=now,
            last_login_at=None,
            created_at=now,
            updated_at=now,
        )
        db.add(user)
        try:
            await db.commit()
        except IntegrityError as exc:
            with contextlib.suppress(Exception):
                await db.rollback()
            raise ApiError(
                409,
                ErrorCode.USERNAME_ALREADY_EXISTS,
                "A user with this username already exists.",
                headers=dict(_ADMIN_HEADERS),
            ) from exc
        created_state = CachedUserState(
            user_id=user.id,
            username=user.username,
            role=user.role,
            is_active=bool(user.is_active),
            auth_version=int(user.auth_version),
        )
        summary = serialize_admin_user_summary(
            user,
            session_count=0,
            total_tokens=0,
            invited_by_code_prefix=None,
        )

    if redis_pool is not None:
        try:
            await write_user_state_cache_if_fresh(redis_pool, created_state)
        except AuthStoreUnavailableError:
            logger.warning(
                "Best-effort Redis user-state prime skipped on user create",
            )

    return summary


async def patch_user_account(  # noqa: C901, PLR0912, PLR0915
    *,
    target_user_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    is_active: bool | None,
    max_retained_sessions: int | None,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    workspace_service: WorkspaceService,
    role: UserRole | None = None,
    update_max_total_tokens: bool = False,
    max_total_tokens: int | None = None,
    redis_pool: ConnectionPool | None = None,
    session_hub: SessionHub | None = None,
    turn_coordinator: TurnCoordinator | None = None,
    publish_coordinator: PublishCoordinator | None = None,
    media_service: MediaAssetService | None = None,
    fail_on_redis_error: bool = True,
) -> tuple[dict[str, Any], OfflineEnforcementResult]:
    """Apply user active/role/quota update with guardrails & offline teardown."""
    # Step 1: Authoritative DB lock-out under FOR UPDATE row locks.
    # Lock target + active admins in deterministic User.id ASC order whenever
    # disabling or demoting so concurrent disable/demote/delete never deadlock.
    needs_admin_lock = (is_active is False) or (role == UserRole.USER)
    async with db_factory() as db:
        if needs_admin_lock:
            locked_users = list(
                (
                    await db.scalars(
                        select(User)
                        .where(
                            sa.or_(
                                User.id == target_user_id,
                                sa.and_(
                                    User.role == UserRole.ADMIN,
                                    User.is_active.is_(True),
                                ),
                            ),
                        )
                        .order_by(User.id.asc())
                        .with_for_update(),
                        execution_options={"populate_existing": True},
                    )
                ).all(),
            )
            target = next(
                (row for row in locked_users if row.id == target_user_id),
                None,
            )
            active_admins = [
                row
                for row in locked_users
                if row.role == UserRole.ADMIN and bool(row.is_active)
            ]
        else:
            target = await db.scalar(
                select(User).where(User.id == target_user_id).with_for_update(),
                execution_options={"populate_existing": True},
            )
            active_admins = []
        if target is None:
            raise ApiError(
                404,
                ErrorCode.USER_NOT_FOUND,
                "User not found.",
                headers=dict(_ADMIN_HEADERS),
            )
        # Guardrails in exact contract precedence order:
        # self-disable -> self-demote -> last-admin disable -> last-admin demote.
        if (
            is_active is False
            and actor_user_id is not None
            and target.id == actor_user_id
        ):
            raise ApiError(
                409,
                ErrorCode.CANNOT_DISABLE_SELF,
                "You cannot disable your own account.",
                headers=dict(_ADMIN_HEADERS),
            )
        if (
            role == UserRole.USER
            and actor_user_id is not None
            and target.id == actor_user_id
            and target.role == UserRole.ADMIN
        ):
            raise ApiError(
                409,
                ErrorCode.CANNOT_DEMOTE_SELF,
                "You cannot demote your own admin account.",
                headers=dict(_ADMIN_HEADERS),
            )
        if (
            is_active is False
            and target.role == UserRole.ADMIN
            and target.is_active
            and len(active_admins) <= 1
        ):
            raise ApiError(
                409,
                ErrorCode.CANNOT_DISABLE_LAST_ADMIN,
                "Cannot disable the last active admin account.",
                headers=dict(_ADMIN_HEADERS),
            )
        if (
            role == UserRole.USER
            and target.role == UserRole.ADMIN
            and target.is_active
            and len(active_admins) <= 1
        ):
            raise ApiError(
                409,
                ErrorCode.CANNOT_DEMOTE_LAST_ADMIN,
                "Cannot demote the last active admin account.",
                headers=dict(_ADMIN_HEADERS),
            )

        active_changed = is_active is not None and bool(is_active) != bool(
            target.is_active,
        )
        role_changed = role is not None and role != target.role
        if active_changed and is_active is not None:
            target.is_active = is_active
        if role_changed and role is not None:
            target.role = role
        if active_changed or role_changed:
            target.auth_version = int(target.auth_version) + 1
        if max_retained_sessions is not None:
            target.max_retained_sessions = max_retained_sessions
        if update_max_total_tokens:
            target.max_total_tokens = max_total_tokens

        target.updated_at = next_after(target.updated_at, utc_now())
        await db.commit()
        updated_state = CachedUserState(
            user_id=target.id,
            username=target.username,
            role=target.role,
            is_active=bool(target.is_active),
            auth_version=int(target.auth_version),
        )

    # Step 2: Monotonic Redis state sync FIRST, followed by unconditional WS 1008
    # disconnect in try/finally, plus in-flight turn/publish cancellation on disable.
    needs_ws_disconnect = (is_active is False) or role_changed
    needs_redis_sync = needs_ws_disconnect or active_changed
    if needs_redis_sync:
        await _sync_redis_then_disconnect_ws(
            user_id=target_user_id,
            state=updated_state,
            redis_pool=redis_pool,
            session_hub=session_hub,
            disconnect_ws=needs_ws_disconnect,
            fail_on_redis_error=fail_on_redis_error,
            log_context="user patch",
        )
    if is_active is False:
        if turn_coordinator is not None:
            with contextlib.suppress(Exception):
                await turn_coordinator.cancel_user_turns(target_user_id)
        if publish_coordinator is not None:
            with contextlib.suppress(Exception):
                await publish_coordinator.cancel_user_publish(target_user_id)

    # Step 3: Take all published sites & published media offline when disabling.
    if is_active is False:
        offline = await _enforce_user_sites_offline(
            target_user_id=target_user_id,
            db_factory=db_factory,
            workspace_service=workspace_service,
            turn_coordinator=turn_coordinator,
            media_service=media_service,
        )
    else:
        offline = OfflineEnforcementResult(
            sites_taken_offline=0,
            failed_session_ids=[],
        )

    async with db_factory() as db:
        summaries = await load_admin_user_summaries(db, user_ids=[target_user_id])
        if not summaries:
            raise ApiError(
                404,
                ErrorCode.USER_NOT_FOUND,
                "User not found.",
                headers=dict(_ADMIN_HEADERS),
            )
        user_summary = summaries[0]

    return user_summary, offline


async def reset_user_password(
    *,
    target_user_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    new_password: str,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    redis_pool: ConnectionPool | None = None,
    session_hub: SessionHub | None = None,
    fail_on_redis_error: bool = True,
) -> dict[str, Any]:
    """Admin password reset: off-loop PBKDF2, FOR UPDATE bump, Redis -> WS 1008."""
    if actor_user_id is not None and target_user_id == actor_user_id:
        raise ApiError(
            409,
            ErrorCode.CANNOT_RESET_OWN_PASSWORD,
            "Use Change Password in account settings to update your own password.",
            headers=dict(_ADMIN_HEADERS),
        )

    new_password_hash = await asyncio.to_thread(hash_password, new_password)

    async with db_factory() as db:
        target = await db.scalar(
            select(User).where(User.id == target_user_id).with_for_update(),
            execution_options={"populate_existing": True},
        )
        if target is None:
            raise ApiError(
                404,
                ErrorCode.USER_NOT_FOUND,
                "User not found.",
                headers=dict(_ADMIN_HEADERS),
            )
        if actor_user_id is not None and target.id == actor_user_id:
            raise ApiError(
                409,
                ErrorCode.CANNOT_RESET_OWN_PASSWORD,
                "Use Change Password in account settings to update your own password.",
                headers=dict(_ADMIN_HEADERS),
            )
        now = utc_now()
        target.password_hash = new_password_hash
        target.password_updated_at = now
        target.auth_version = int(target.auth_version) + 1
        target.updated_at = next_after(target.updated_at, now)
        await db.commit()
        updated_state = CachedUserState(
            user_id=target.id,
            username=target.username,
            role=target.role,
            is_active=bool(target.is_active),
            auth_version=int(target.auth_version),
        )

    await _sync_redis_then_disconnect_ws(
        user_id=target_user_id,
        state=updated_state,
        redis_pool=redis_pool,
        session_hub=session_hub,
        disconnect_ws=True,
        fail_on_redis_error=fail_on_redis_error,
        log_context="password reset",
    )

    async with db_factory() as db:
        summaries = await load_admin_user_summaries(db, user_ids=[target_user_id])
        if not summaries:
            raise ApiError(
                404,
                ErrorCode.USER_NOT_FOUND,
                "User not found.",
                headers=dict(_ADMIN_HEADERS),
            )
        return summaries[0]


async def revoke_user_sessions(
    *,
    target_user_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    redis_pool: ConnectionPool | None = None,
    session_hub: SessionHub | None = None,
    fail_on_redis_error: bool = True,
) -> dict[str, Any]:
    """Force sign-out for another user by bumping auth_version, Redis -> WS 1008."""
    async with db_factory() as db:
        target = await db.scalar(
            select(User).where(User.id == target_user_id).with_for_update(),
            execution_options={"populate_existing": True},
        )
        if target is None:
            raise ApiError(
                404,
                ErrorCode.USER_NOT_FOUND,
                "User not found.",
                headers=dict(_ADMIN_HEADERS),
            )
        if actor_user_id is not None and target.id == actor_user_id:
            raise ApiError(
                409,
                ErrorCode.CANNOT_REVOKE_SELF,
                "Use Sign out to end your own session.",
                headers=dict(_ADMIN_HEADERS),
            )
        target.auth_version = int(target.auth_version) + 1
        target.updated_at = next_after(target.updated_at, utc_now())
        await db.commit()
        updated_state = CachedUserState(
            user_id=target.id,
            username=target.username,
            role=target.role,
            is_active=bool(target.is_active),
            auth_version=int(target.auth_version),
        )

    await _sync_redis_then_disconnect_ws(
        user_id=target_user_id,
        state=updated_state,
        redis_pool=redis_pool,
        session_hub=session_hub,
        disconnect_ws=True,
        fail_on_redis_error=fail_on_redis_error,
        log_context="session revoke",
    )

    async with db_factory() as db:
        summaries = await load_admin_user_summaries(db, user_ids=[target_user_id])
        if not summaries:
            raise ApiError(
                404,
                ErrorCode.USER_NOT_FOUND,
                "User not found.",
                headers=dict(_ADMIN_HEADERS),
            )
        return summaries[0]


async def delete_user_account(
    *,
    target_user_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    redis_pool: ConnectionPool | None = None,
    session_hub: SessionHub | None = None,
    fail_on_redis_error: bool = True,
) -> None:
    """Safely delete a user owning 0 sessions and 0 media assets, then tombstone."""
    async with db_factory() as db:
        locked_users = list(
            (
                await db.scalars(
                    select(User)
                    .where(
                        sa.or_(
                            User.id == target_user_id,
                            sa.and_(
                                User.role == UserRole.ADMIN,
                                User.is_active.is_(True),
                            ),
                        ),
                    )
                    .order_by(User.id.asc())
                    .with_for_update(),
                    execution_options={"populate_existing": True},
                )
            ).all(),
        )
        target = next(
            (row for row in locked_users if row.id == target_user_id),
            None,
        )
        active_admins = [
            row
            for row in locked_users
            if row.role == UserRole.ADMIN and bool(row.is_active)
        ]
        if target is None:
            raise ApiError(
                404,
                ErrorCode.USER_NOT_FOUND,
                "User not found.",
                headers=dict(_ADMIN_HEADERS),
            )
        if actor_user_id is not None and target.id == actor_user_id:
            raise ApiError(
                409,
                ErrorCode.CANNOT_DELETE_SELF,
                "You cannot delete your own account.",
                headers=dict(_ADMIN_HEADERS),
            )
        if (
            target.role == UserRole.ADMIN
            and target.is_active
            and len(active_admins) <= 1
        ):
            raise ApiError(
                409,
                ErrorCode.CANNOT_DELETE_LAST_ADMIN,
                "Cannot delete the last active admin account.",
                headers=dict(_ADMIN_HEADERS),
            )

        has_sessions = await db.scalar(
            select(Session.id).where(Session.owner_id == target.id).limit(1),
        )
        has_media = (
            None
            if has_sessions is not None
            else await db.scalar(
                select(MediaAsset.id).where(MediaAsset.owner_id == target.id).limit(1),
            )
        )
        if has_sessions is not None or has_media is not None:
            raise ApiError(
                409,
                ErrorCode.USER_HAS_SESSIONS,
                "Cannot delete a user who still owns sessions or media assets. "
                "Delete their sessions first.",
                headers=dict(_ADMIN_HEADERS),
            )

        tombstone = CachedUserState(
            user_id=target.id,
            username=target.username,
            role=target.role,
            is_active=False,
            auth_version=int(target.auth_version) + 1,
        )
        try:
            await db.delete(target)
            await db.commit()
        except IntegrityError as exc:
            with contextlib.suppress(Exception):
                await db.rollback()
            raise ApiError(
                409,
                ErrorCode.USER_HAS_SESSIONS,
                "Cannot delete a user who still owns sessions or media assets. "
                "Delete their sessions first.",
                headers=dict(_ADMIN_HEADERS),
            ) from exc

    await _sync_redis_then_disconnect_ws(
        user_id=target_user_id,
        state=tombstone,
        redis_pool=redis_pool,
        session_hub=session_hub,
        disconnect_ws=True,
        fail_on_redis_error=fail_on_redis_error,
        log_context="user delete",
    )
