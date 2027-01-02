"""Invite-code generation, validation, status calculation, and admin CRUD (#225).

Raw plaintext invite codes are NEVER stored in PostgreSQL or written to logs.
Only SHA-256 ``code_hash`` and the short non-secret ``code_prefix`` are stored.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.constants import MAX_INVITE_CODE_INPUT_LENGTH
from atoms_backend.db.models.user_model import InviteCode, User
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.activity_sanitize import has_unpaired_surrogate
from atoms_backend.time_utils import format_iso_utc, utc_now

# 30-character unambiguous uppercase alphabet (omits 0/O/1/I/L/U).
# 20 random characters => ~98.1 bits of CSPRNG entropy (>= 96 bits).
INVITE_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTVWXYZ"
INVITE_CODE_RANDOM_LENGTH = 20
INVITE_CODE_GROUP_SIZE = 5
INVITE_CODE_PREFIX_LENGTH = 10

_ADMIN_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


def hash_invite_code(canonical_code: str) -> str:
    """Return lowercase 64-hex SHA-256 digest of a canonical uppercase invite code."""
    return hashlib.sha256(canonical_code.encode("utf-8")).hexdigest()


def generate_invite_code() -> tuple[str, str, str]:
    """Generate one CSPRNG invite code and return ``(raw_code, prefix, hash)``."""
    chars = "".join(
        secrets.choice(INVITE_CODE_ALPHABET) for _ in range(INVITE_CODE_RANDOM_LENGTH)
    )
    groups = [
        chars[i : i + INVITE_CODE_GROUP_SIZE]
        for i in range(0, INVITE_CODE_RANDOM_LENGTH, INVITE_CODE_GROUP_SIZE)
    ]
    raw_code = "AETH-" + "-".join(groups)
    code_prefix = raw_code[:INVITE_CODE_PREFIX_LENGTH]
    return raw_code, code_prefix, hash_invite_code(raw_code)


def canonicalize_invite_code(raw: object) -> str | None:
    """Trim, validate bounds/control chars, and ASCII-uppercase an invite code."""
    if not isinstance(raw, str) or has_unpaired_surrogate(raw):
        return None
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return None
    trimmed = raw.strip()
    if not trimmed or len(trimmed) > MAX_INVITE_CODE_INPUT_LENGTH:
        return None
    try:
        trimmed.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return "".join(ch.upper() if "a" <= ch <= "z" else ch for ch in trimmed)


def compute_invite_status(invite: InviteCode, *, now: datetime) -> str:
    """Compute invite status in exact contract precedence order."""
    if invite.revoked_at is not None:
        return "revoked"
    if int(invite.used_count) >= int(invite.max_uses):
        return "exhausted"
    if invite.expires_at is not None and invite.expires_at <= now:
        return "expired"
    return "active"


def serialize_admin_invite_summary(
    invite: InviteCode,
    *,
    created_by_username: str | None,
    now: datetime,
) -> dict[str, Any]:
    """Serialize one ``AdminInviteSummary`` object matching docs/API_CONTRACT.md."""
    return {
        "id": str(invite.id),
        "code_prefix": invite.code_prefix,
        "note": invite.note,
        "status": compute_invite_status(invite, now=now),
        "max_uses": int(invite.max_uses),
        "used_count": int(invite.used_count),
        "default_max_retained_sessions": int(invite.default_max_retained_sessions),
        "default_max_total_tokens": (
            int(invite.default_max_total_tokens)
            if invite.default_max_total_tokens is not None
            else None
        ),
        "expires_at": (
            format_iso_utc(invite.expires_at) if invite.expires_at is not None else None
        ),
        "revoked_at": (
            format_iso_utc(invite.revoked_at) if invite.revoked_at is not None else None
        ),
        "created_by_username": created_by_username,
        "created_at": format_iso_utc(invite.created_at),
    }


async def list_admin_invites(db: AsyncSession) -> list[dict[str, Any]]:
    """List all invite codes ordered ``created_at DESC, id DESC``."""
    rows = (
        await db.execute(
            select(InviteCode, User.username)
            .outerjoin(User, InviteCode.created_by == User.id)
            .order_by(InviteCode.created_at.desc(), InviteCode.id.desc()),
        )
    ).all()
    now = utc_now()
    return [
        serialize_admin_invite_summary(
            invite,
            created_by_username=creator_username,
            now=now,
        )
        for invite, creator_username in rows
    ]


async def create_admin_invite(
    *,
    note: str,
    max_uses: int,
    expires_in_hours: int | None,
    default_max_retained_sessions: int,
    default_max_total_tokens: int | None,
    created_by: uuid.UUID,
    created_by_username: str,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
) -> tuple[dict[str, Any], str, str]:
    """Create a new invite code (hash-only in DB) and return one-time plaintext."""
    raw_code, code_prefix, code_hash = generate_invite_code()
    now = utc_now()
    expires_at = (
        now + timedelta(hours=expires_in_hours)
        if expires_in_hours is not None
        else None
    )
    invite_id = uuid.uuid4()
    async with db_factory() as db:
        # Use Core INSERT ... VALUES explicitly so default_max_total_tokens=None
        # writes SQL NULL rather than triggering the column server_default (5000000).
        invite = (
            await db.scalars(
                insert(InviteCode)
                .values(
                    id=invite_id,
                    code_hash=code_hash,
                    code_prefix=code_prefix,
                    note=note,
                    max_uses=max_uses,
                    used_count=0,
                    default_max_retained_sessions=default_max_retained_sessions,
                    default_max_total_tokens=default_max_total_tokens,
                    expires_at=expires_at,
                    revoked_at=None,
                    created_by=created_by,
                    created_at=now,
                )
                .returning(InviteCode),
            )
        ).one()
        await db.commit()
        summary = serialize_admin_invite_summary(
            invite,
            created_by_username=created_by_username,
            now=now,
        )
    return summary, raw_code, f"/register?invite={raw_code}"


async def revoke_admin_invite(
    *,
    invite_id: uuid.UUID,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
) -> dict[str, Any]:
    """Idempotently revoke an invite code under a ``FOR UPDATE`` row lock."""
    async with db_factory() as db:
        invite = await db.scalar(
            select(InviteCode).where(InviteCode.id == invite_id).with_for_update(),
            execution_options={"populate_existing": True},
        )
        if invite is None:
            raise ApiError(
                404,
                ErrorCode.INVITE_NOT_FOUND,
                "Invite code not found.",
                headers=dict(_ADMIN_HEADERS),
            )
        now = utc_now()
        if invite.revoked_at is None:
            invite.revoked_at = now
            await db.commit()
        created_by_username: str | None = None
        if invite.created_by is not None:
            created_by_username = await db.scalar(
                select(User.username).where(User.id == invite.created_by),
            )
        return serialize_admin_invite_summary(
            invite,
            created_by_username=created_by_username,
            now=utc_now(),
        )
