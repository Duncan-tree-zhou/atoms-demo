"""Secure server-side management CLI for multi-account RBAC (issue #199).

Usage:
  python -m atoms_backend.cli bootstrap-user --username <name> [--role user|admin]
      [--max-retained-sessions 1..100] [--active|--inactive]
      [--password-stdin | --password-env <VAR>]
  python -m atoms_backend.cli backfill-sessions --username <name>
  python -m atoms_backend.cli set-user-active --username <name> (--active|--inactive)

Passwords are NEVER accepted via command-line arguments and are never echoed
or written to stdout/stderr/logs.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import sys
import uuid
from typing import Any

from redis.asyncio import ConnectionPool
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from atoms_backend.constants import (
    DEFAULT_MAX_RETAINED_SESSIONS,
    MAX_USER_MAX_RETAINED_SESSIONS,
    MIN_USER_MAX_RETAINED_SESSIONS,
)
from atoms_backend.db.models.media_model import AssetBinding, MediaAsset
from atoms_backend.db.models.session_model import Session
from atoms_backend.db.models.user_model import User, UserRole
from atoms_backend.errors import ApiError
from atoms_backend.services.auth import (
    DEFAULT_PBKDF2_ITERATIONS,
    MAX_PASSWORD_LENGTH,
    MAX_USERNAME_LENGTH,
    AuthStoreUnavailableError,
    hash_password,
    write_user_state_cache,
)
from atoms_backend.services.media_service import MediaAssetService
from atoms_backend.services.media_storage import BlobStoreRouter
from atoms_backend.services.session_hub import SessionHub
from atoms_backend.services.user_admin import patch_user_account
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.settings import settings
from atoms_backend.time_utils import next_after, utc_now


def _validate_username(raw: str) -> str:
    username = raw.strip()
    if (
        not username
        or username != raw
        or len(username) > MAX_USERNAME_LENGTH
        or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in username)
    ):
        raise ValueError(
            f"username must be 1..{MAX_USERNAME_LENGTH} printable chars "
            "without leading/trailing whitespace.",
        )
    return username


def _read_password(args: argparse.Namespace, *, required: bool) -> str | None:
    if getattr(args, "password_stdin", False) and getattr(args, "password_env", None):
        raise ValueError("Specify at most one of --password-stdin or --password-env.")
    password: str | None = None
    if getattr(args, "password_stdin", False):
        line = sys.stdin.readline()
        password = line.rstrip("\r\n")
    elif getattr(args, "password_env", None):
        env_var = str(args.password_env)
        if env_var not in os.environ:
            raise ValueError(f"Environment variable {env_var} is not set.")
        password = os.environ[env_var]
    elif required:
        if not sys.stdin.isatty():
            raise ValueError(
                "Password required: supply --password-stdin, "
                "--password-env, or run interactively.",
            )
        first = getpass.getpass("Password: ")
        second = getpass.getpass("Confirm password: ")
        if first != second:
            raise ValueError("Passwords do not match.")
        password = first
    if password is None:
        return None
    if not password or len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"Password must be 1..{MAX_PASSWORD_LENGTH} characters.")
    password.encode("utf-8")
    return password


async def _bootstrap_user_async(  # noqa: C901, PLR0912, PLR0915
    args: argparse.Namespace,
) -> dict[str, Any]:
    username = _validate_username(args.username)
    max_sessions: int | None = args.max_retained_sessions
    if max_sessions is not None and not (
        MIN_USER_MAX_RETAINED_SESSIONS <= max_sessions <= MAX_USER_MAX_RETAINED_SESSIONS
    ):
        raise ValueError(
            f"max-retained-sessions must be between {MIN_USER_MAX_RETAINED_SESSIONS} "
            f"and {MAX_USER_MAX_RETAINED_SESSIONS}.",
        )
    desired_role = UserRole(args.role) if args.role is not None else None
    desired_active: bool | None = None
    if args.active:
        desired_active = True
    elif args.inactive:
        desired_active = False

    engine = create_async_engine(str(settings.db_url))
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    redis_pool = ConnectionPool.from_url(str(settings.redis_url))
    try:
        async with session_factory() as db:
            existing = await db.scalar(
                select(User).where(User.username == username).with_for_update(),
            )
            password = _read_password(args, required=existing is None)
            now = utc_now()
            if existing is None:
                assert password is not None  # noqa: S101
                user = User(
                    id=uuid.uuid4(),
                    username=username,
                    password_hash=hash_password(
                        password,
                        iterations=DEFAULT_PBKDF2_ITERATIONS,
                    ),
                    role=desired_role if desired_role is not None else UserRole.USER,
                    is_active=True if desired_active is None else desired_active,
                    max_retained_sessions=(
                        max_sessions
                        if max_sessions is not None
                        else DEFAULT_MAX_RETAINED_SESSIONS
                    ),
                    auth_version=1,
                    password_updated_at=now,
                    last_login_at=None,
                    created_at=now,
                    updated_at=now,
                )
                db.add(user)
                action = "created"
            else:
                user = existing
                bump_version = False
                if password is not None:
                    user.password_hash = hash_password(
                        password,
                        iterations=DEFAULT_PBKDF2_ITERATIONS,
                    )
                    user.password_updated_at = now
                    bump_version = True
                if desired_role is not None and desired_role != user.role:
                    user.role = desired_role
                    bump_version = True
                if desired_active is not None and desired_active != user.is_active:
                    if not desired_active:
                        bump_version = True
                    user.is_active = desired_active
                if max_sessions is not None:
                    user.max_retained_sessions = max_sessions
                if bump_version:
                    user.auth_version = int(user.auth_version) + 1
                user.updated_at = next_after(user.updated_at, now)
                action = "updated"
            await db.commit()

        redis_synced = False
        try:
            await write_user_state_cache(redis_pool, user)
            redis_synced = True
        except AuthStoreUnavailableError:
            redis_synced = False

        return {
            "action": action,
            "user_id": str(user.id),
            "username": user.username,
            "role": user.role.value,
            "is_active": bool(user.is_active),
            "max_retained_sessions": int(user.max_retained_sessions),
            "auth_version": int(user.auth_version),
            "redis_synced": redis_synced,
        }
    finally:
        await redis_pool.disconnect()
        await engine.dispose()


async def _backfill_sessions_async(args: argparse.Namespace) -> dict[str, Any]:
    target_username = _validate_username(args.username)
    engine = create_async_engine(str(settings.db_url))
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as db:
            user = await db.scalar(
                select(User).where(User.username == target_username),
            )
            if user is None:
                raise ValueError(f"User {target_username!r} does not exist.")
            # Align media_assets whose owner_id differs from bound session.
            aligned_result = await db.execute(
                text(
                    "UPDATE media_assets ma "
                    "SET owner_id = s.owner_id "
                    "FROM asset_bindings ab "
                    "JOIN sessions s ON s.id = ab.session_id "
                    "WHERE ab.asset_id = ma.id "
                    "AND ma.owner_id IS DISTINCT FROM s.owner_id",
                ),
            )
            media_aligned = int(getattr(aligned_result, "rowcount", 0) or 0)
            await db.commit()

            total_sessions = len(
                (await db.scalars(select(Session.id))).all(),
            )
            owner_sessions = len(
                (
                    await db.scalars(
                        select(Session.id).where(Session.owner_id == user.id),
                    )
                ).all(),
            )
            total_assets = len((await db.scalars(select(MediaAsset.id))).all())
            bound_mismatches = len(
                (
                    await db.execute(
                        select(MediaAsset.id)
                        .join(AssetBinding, AssetBinding.asset_id == MediaAsset.id)
                        .join(Session, Session.id == AssetBinding.session_id)
                        .where(MediaAsset.owner_id != Session.owner_id),
                    )
                ).all(),
            )
        return {
            "owner_username": user.username,
            "owner_id": str(user.id),
            "sessions_backfilled": 0,
            "media_assets_aligned": media_aligned,
            "owner_sessions": owner_sessions,
            "total_sessions": total_sessions,
            "total_media_assets": total_assets,
            "remaining_owner_mismatches": bound_mismatches,
        }
    finally:
        await engine.dispose()


async def _set_user_active_async(args: argparse.Namespace) -> dict[str, Any]:
    desired_active = bool(args.active)
    engine = create_async_engine(str(settings.db_url))
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    redis_pool = ConnectionPool.from_url(str(settings.redis_url))
    workspace_service = WorkspaceService()
    blob_router = BlobStoreRouter()
    hub = SessionHub()
    media_service = MediaAssetService(
        hub=hub,
        workspace_service=workspace_service,
        blob_router=blob_router,
        get_session_factory=lambda: session_factory,
    )
    try:
        async with session_factory() as db:
            if args.user_id:
                user = await db.get(User, uuid.UUID(args.user_id))
            else:
                username = _validate_username(args.username)
                user = await db.scalar(select(User).where(User.username == username))
            if user is None:
                raise ValueError("Target user not found.")
            target_id = user.id

        user_summary, offline = await patch_user_account(
            target_user_id=target_id,
            actor_user_id=None,
            is_active=desired_active,
            max_retained_sessions=None,
            db_factory=session_factory,
            workspace_service=workspace_service,
            redis_pool=redis_pool,
            session_hub=None,
            turn_coordinator=None,
            publish_coordinator=None,
            media_service=media_service,
            fail_on_redis_error=False,
        )
        return {
            "user": user_summary,
            "offline_enforcement": offline.to_dict(),
        }
    finally:
        await media_service.shutdown()
        await hub.shutdown()
        await redis_pool.disconnect()
        await engine.dispose()


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="python -m atoms_backend.cli",
        description="Atoms multi-account RBAC management CLI (zero secrets in argv).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_boot = sub.add_parser(
        "bootstrap-user",
        help="Idempotently create or update a user in PostgreSQL.",
    )
    p_boot.add_argument(
        "--username", required=True, help="Unique username (1..128 chars)."
    )
    p_boot.add_argument(
        "--role",
        choices=["user", "admin"],
        default=None,
        help="Account role (defaults to 'user' on create).",
    )
    p_boot.add_argument(
        "--max-retained-sessions",
        type=int,
        default=None,
        help="Per-user retained session quota (1..100).",
    )
    active_group = p_boot.add_mutually_exclusive_group()
    active_group.add_argument(
        "--active", action="store_true", help="Mark account active."
    )
    active_group.add_argument(
        "--inactive", action="store_true", help="Mark account inactive."
    )
    p_boot.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read password line from stdin.",
    )
    p_boot.add_argument(
        "--password-env",
        default=None,
        help="Name of environment variable holding the password.",
    )

    p_backfill = sub.add_parser(
        "backfill-sessions",
        help="Verify/align sessions and media_assets ownership.",
    )
    p_backfill.add_argument(
        "--username",
        "--owner",
        dest="username",
        required=True,
        help="Target owner username.",
    )

    p_active = sub.add_parser(
        "set-user-active",
        help="Enable or disable a user (exercising disable-offline enforcement).",
    )
    target_group = p_active.add_mutually_exclusive_group(required=True)
    target_group.add_argument("--username", default=None, help="Target username.")
    target_group.add_argument("--user-id", default=None, help="Target user UUID.")
    state_group = p_active.add_mutually_exclusive_group(required=True)
    state_group.add_argument("--active", action="store_true", help="Enable account.")
    state_group.add_argument(
        "--inactive", action="store_true", help="Disable account & take sites offline."
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point returning exit status."""
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "bootstrap-user":
            result = asyncio.run(_bootstrap_user_async(args))
        elif args.command == "backfill-sessions":
            result = asyncio.run(_backfill_sessions_async(args))
        elif args.command == "set-user-active":
            result = asyncio.run(_set_user_active_async(args))
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2
    except ApiError as exc:
        sys.stderr.write(
            json.dumps({"error": {"code": exc.code, "message": exc.message}}) + "\n",
        )
        return 1
    except Exception as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1
    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
