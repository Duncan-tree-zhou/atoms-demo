"""Invite-request validation, serialization, admin workflow & startup recovery (#232).

Implements two-phase concurrency-safe approval and reissue/resend (committing Phase 1
under ``FOR UPDATE`` before off-loop SMTP delivery, followed by cancellation-safe
compare-and-set Phase 2 finalization), runtime 60-second stale-``sending`` recovery,
and API startup stale-``sending`` reconciliation. Raw invite codes, SMTP credentials,
and applicant PII are never logged.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import sqlalchemy as sa
from sqlalchemy import func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.constants import (
    DEFAULT_INVITE_MAX_RETAINED_SESSIONS,
    DEFAULT_INVITE_MAX_TOTAL_TOKENS,
    DEFAULT_INVITE_REQUEST_EXPIRES_IN_DAYS,
    MAX_INVITE_NOTE_LENGTH,
    MAX_INVITE_REQUEST_ADMIN_NOTE_LENGTH,
    MAX_INVITE_REQUEST_EMAIL_LENGTH,
    MAX_INVITE_REQUEST_EMAIL_LOCAL_LENGTH,
    MAX_INVITE_REQUEST_NAME_LENGTH,
    MAX_INVITE_REQUEST_REASON_LENGTH,
    STALE_EMAIL_SENDING_SECONDS,
)
from atoms_backend.db.models.user_model import (
    EmailDeliveryStatus,
    InviteCode,
    InviteRequest,
    InviteRequestStatus,
    User,
)
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.activity_sanitize import has_unpaired_surrogate
from atoms_backend.services.auth import AuthenticatedUser
from atoms_backend.services.email import (
    INVITE_EMAIL_TIMEOUT_SECONDS,
    SMTP_INTERRUPTED_ERROR,
    SMTP_NOT_CONFIGURED_ERROR,
    SMTP_RESTART_INTERRUPTED_ERROR,
    InviteEmailSender,
    build_invite_email_message,
    build_invite_url,
    email_config_from_settings,
    has_ascii_control_chars,
    is_smtp_configured,
    redact_smtp_error,
    send_email_async,
    strip_header_controls,
)
from atoms_backend.services.invite import (
    compute_invite_status,
    generate_invite_code,
    serialize_admin_invite_summary,
)
from atoms_backend.services.notification_settings import EMAIL_PATTERN
from atoms_backend.time_utils import format_iso_utc, next_after, utc_now

logger = logging.getLogger(__name__)

_ADMIN_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}

VALID_INVITE_REQUEST_FILTERS = frozenset({"all", "pending", "approved", "rejected"})


def validate_applicant_name(raw: object) -> str | None:
    """Validate and trim ``applicant_name`` (1..80 chars, no ASCII control chars)."""
    if (
        not isinstance(raw, str)
        or has_unpaired_surrogate(raw)
        or has_ascii_control_chars(raw)
    ):
        return None
    trimmed = raw.strip()
    if not (1 <= len(trimmed) <= MAX_INVITE_REQUEST_NAME_LENGTH):
        return None
    try:
        trimmed.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return trimmed


def validate_applicant_email(raw: object) -> str | None:
    """Validate, trim, and lowercase an applicant email address."""
    if (
        not isinstance(raw, str)
        or has_unpaired_surrogate(raw)
        or has_ascii_control_chars(raw)
    ):
        return None
    normalized = raw.strip().lower()
    if (
        not normalized
        or len(normalized) > MAX_INVITE_REQUEST_EMAIL_LENGTH
        or EMAIL_PATTERN.fullmatch(normalized) is None
    ):
        return None
    local_part = normalized.partition("@")[0]
    if len(local_part) > MAX_INVITE_REQUEST_EMAIL_LOCAL_LENGTH:
        return None
    return normalized


def validate_applicant_reason(raw: object) -> str | None:
    """Normalize line endings and validate ``reason`` (1..500 chars)."""
    if not isinstance(raw, str) or has_unpaired_surrogate(raw):
        return None
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    if any(
        (ord(ch) < 0x20 and ch not in "\n\t") or ord(ch) == 0x7F for ch in normalized
    ):
        return None
    trimmed = normalized.strip()
    if not (1 <= len(trimmed) <= MAX_INVITE_REQUEST_REASON_LENGTH):
        return None
    try:
        trimmed.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return trimmed


def validate_admin_note(raw: object) -> tuple[bool, str | None]:
    """Validate optional ``admin_note`` (null or 0..300 chars, no control chars)."""
    if raw is None:
        return True, None
    if (
        not isinstance(raw, str)
        or has_unpaired_surrogate(raw)
        or has_ascii_control_chars(raw)
    ):
        return False, None
    trimmed = raw.strip()
    if len(trimmed) > MAX_INVITE_REQUEST_ADMIN_NOTE_LENGTH:
        return False, None
    try:
        trimmed.encode("utf-8")
    except UnicodeEncodeError:
        return False, None
    return True, (trimmed or None)


def derive_invite_code_note(admin_note: str | None, applicant_name: str) -> str:
    """Derive ``invite_codes.note`` unconditionally truncated to <= 200 code points."""
    base = admin_note if admin_note else f"Invite request: {applicant_name}"
    cleaned = strip_header_controls(base).strip()
    return cleaned[:MAX_INVITE_NOTE_LENGTH]


def is_actively_sending(req: InviteRequest, *, now: datetime) -> bool:
    """Return whether ``req`` is inside the active 60-second sending window."""
    if req.email_delivery_status != EmailDeliveryStatus.SENDING.value:
        return False
    cutoff = now - timedelta(seconds=STALE_EMAIL_SENDING_SECONDS)
    return req.updated_at > cutoff


def serialize_issued_invite(
    invite: InviteCode | None,
    *,
    now: datetime,
) -> dict[str, Any] | None:
    """Serialize ``AdminInviteRequestIssuedInvite`` (never raw code or hash)."""
    if invite is None:
        return None
    return {
        "id": str(invite.id),
        "code_prefix": invite.code_prefix,
        "status": compute_invite_status(invite, now=now),
        "used_count": int(invite.used_count),
        "max_uses": int(invite.max_uses),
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
    }


def serialize_invite_request(
    req: InviteRequest,
    *,
    issued_invite: InviteCode | None,
    reviewed_by_username: str | None,
    now: datetime,
) -> dict[str, Any]:
    """Serialize one ``AdminInviteRequestSummary`` object matching API_CONTRACT.md."""
    return {
        "id": str(req.id),
        "applicant_name": req.applicant_name,
        "email": req.email,
        "reason": req.reason,
        "status": req.status,
        "admin_note": req.admin_note,
        "issued_invite_id": (
            str(req.issued_invite_id) if req.issued_invite_id is not None else None
        ),
        "issued_invite": serialize_issued_invite(issued_invite, now=now),
        "email_delivery_status": req.email_delivery_status,
        "email_sent_at": (
            format_iso_utc(req.email_sent_at) if req.email_sent_at is not None else None
        ),
        "email_error": req.email_error,
        "reviewed_by_username": reviewed_by_username,
        "reviewed_at": (
            format_iso_utc(req.reviewed_at) if req.reviewed_at is not None else None
        ),
        "created_at": format_iso_utc(req.created_at),
        "updated_at": format_iso_utc(req.updated_at),
    }


async def list_admin_invite_requests(
    db: AsyncSession,
    *,
    status_filter: str,
) -> tuple[list[dict[str, Any]], int, bool]:
    """List invite requests with contract ordering, pending_count, and SMTP flag."""
    query = (
        select(InviteRequest, InviteCode, User.username)
        .outerjoin(InviteCode, InviteRequest.issued_invite_id == InviteCode.id)
        .outerjoin(User, InviteRequest.reviewed_by == User.id)
    )
    if status_filter == "all":
        status_rank = sa.case(
            (InviteRequest.status == InviteRequestStatus.PENDING.value, 0),
            (InviteRequest.status == InviteRequestStatus.APPROVED.value, 1),
            else_=2,
        )
        query = query.order_by(
            status_rank.asc(),
            InviteRequest.created_at.desc(),
            InviteRequest.id.desc(),
        )
    else:
        query = query.where(InviteRequest.status == status_filter).order_by(
            InviteRequest.created_at.desc(),
            InviteRequest.id.desc(),
        )

    rows = (await db.execute(query)).all()
    pending_count = int(
        await db.scalar(
            select(func.count(InviteRequest.id)).where(
                InviteRequest.status == InviteRequestStatus.PENDING.value,
            ),
        )
        or 0,
    )
    now = utc_now()
    serialized = [
        serialize_invite_request(
            req,
            issued_invite=invite,
            reviewed_by_username=reviewer_username,
            now=now,
        )
        for req, invite, reviewer_username in rows
    ]
    return serialized, pending_count, is_smtp_configured()


@dataclass(frozen=True, slots=True)
class _Phase1DeliverySnapshot:
    """Detached Phase 1 state carried safely across the off-loop SMTP send."""

    request_id: uuid.UUID
    applicant_name: str
    email: str
    reason: str
    status: str
    admin_note: str | None
    issued_invite_id: uuid.UUID
    reviewed_by_username: str | None
    reviewed_at: datetime | None
    created_at: datetime
    phase1_updated_at: datetime
    invite_summary: dict[str, Any]
    issued_invite_summary: dict[str, Any]
    invite_expires_at: datetime | None
    max_retained_sessions: int
    max_total_tokens: int | None
    raw_code: str


async def _run_uncancellable[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run ``coro`` to completion even if the caller task receives CancelledError."""
    task: asyncio.Task[T] = asyncio.create_task(coro)
    deferred_cancel: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError as exc:
            deferred_cancel = exc
    if deferred_cancel is not None:
        with contextlib.suppress(Exception):
            task.result()
        raise deferred_cancel
    return task.result()


def _serialize_from_snapshot(
    snapshot: _Phase1DeliverySnapshot,
    *,
    email_delivery_status: str,
    email_sent_at: datetime | None,
    email_error: str | None,
    updated_at: datetime,
) -> dict[str, Any]:
    """Build ``AdminInviteRequestSummary`` from a detached Phase 1 snapshot."""
    return {
        "id": str(snapshot.request_id),
        "applicant_name": snapshot.applicant_name,
        "email": snapshot.email,
        "reason": snapshot.reason,
        "status": snapshot.status,
        "admin_note": snapshot.admin_note,
        "issued_invite_id": str(snapshot.issued_invite_id),
        "issued_invite": snapshot.issued_invite_summary,
        "email_delivery_status": email_delivery_status,
        "email_sent_at": (
            format_iso_utc(email_sent_at) if email_sent_at is not None else None
        ),
        "email_error": email_error,
        "reviewed_by_username": snapshot.reviewed_by_username,
        "reviewed_at": (
            format_iso_utc(snapshot.reviewed_at)
            if snapshot.reviewed_at is not None
            else None
        ),
        "created_at": format_iso_utc(snapshot.created_at),
        "updated_at": format_iso_utc(updated_at),
    }


async def _execute_phase2_email_and_cas(  # noqa: PLR0915
    snapshot: _Phase1DeliverySnapshot,
    *,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    email_sender: InviteEmailSender | None = None,
) -> dict[str, Any]:
    """Run off-loop SMTP delivery and cancellation-safe Phase 2 CAS finalization."""
    invite_url = build_invite_url(snapshot.raw_code)
    delivery_status = EmailDeliveryStatus.FAILED.value
    email_sent_at: datetime | None = None
    email_error: str | None = None
    email_sent = False
    cancelled_exc: asyncio.CancelledError | None = None

    try:
        if not is_smtp_configured():
            delivery_status = EmailDeliveryStatus.FAILED.value
            email_sent_at = None
            email_error = SMTP_NOT_CONFIGURED_ERROR
            email_sent = False
            logger.info(
                "Invite email skipped: request_id=%s outcome=smtp_unconfigured",
                snapshot.request_id,
            )
        else:
            smtp_config = email_config_from_settings()
            message = build_invite_email_message(
                recipient=snapshot.email,
                applicant_name=snapshot.applicant_name,
                invite_code=snapshot.raw_code,
                invite_url=invite_url,
                expires_at=snapshot.invite_expires_at,
                max_retained_sessions=snapshot.max_retained_sessions,
                max_total_tokens=snapshot.max_total_tokens,
                admin_note=snapshot.admin_note,
                config=smtp_config,
            )
            await send_email_async(
                message,
                smtp_config,
                timeout=INVITE_EMAIL_TIMEOUT_SECONDS,
                sender=email_sender,
            )
            delivery_status = EmailDeliveryStatus.SENT.value
            email_sent_at = utc_now()
            email_error = None
            email_sent = True
            logger.info(
                "Invite email delivered: request_id=%s outcome=sent",
                snapshot.request_id,
            )
    except asyncio.CancelledError as exc:
        delivery_status = EmailDeliveryStatus.FAILED.value
        email_sent_at = None
        email_error = SMTP_INTERRUPTED_ERROR
        email_sent = False
        cancelled_exc = exc
        logger.warning(
            "Invite email delivery interrupted: request_id=%s outcome=cancelled",
            snapshot.request_id,
        )
    except Exception as exc:
        delivery_status = EmailDeliveryStatus.FAILED.value
        email_sent_at = None
        email_error = redact_smtp_error(exc)
        email_sent = False
        logger.warning(
            "Invite email delivery failed: request_id=%s outcome=failed error_type=%s",
            snapshot.request_id,
            type(exc).__name__,
        )

    final_updated_at = next_after(snapshot.phase1_updated_at, utc_now())

    async def _persist_cas() -> InviteRequest | None:
        async with db_factory() as db:
            updated = await db.scalar(
                update(InviteRequest)
                .where(
                    InviteRequest.id == snapshot.request_id,
                    InviteRequest.issued_invite_id == snapshot.issued_invite_id,
                    InviteRequest.email_delivery_status
                    == EmailDeliveryStatus.SENDING.value,
                )
                .values(
                    email_delivery_status=delivery_status,
                    email_sent_at=email_sent_at,
                    email_error=email_error,
                    updated_at=final_updated_at,
                )
                .returning(InviteRequest),
                execution_options={"populate_existing": True},
            )
            await db.commit()
            return updated

    updated_row: InviteRequest | None = None
    try:
        updated_row = await _run_uncancellable(_persist_cas())
    except asyncio.CancelledError as exc:
        if cancelled_exc is None:
            cancelled_exc = exc
    except Exception as exc:
        logger.warning(
            "Invite email Phase 2 CAS persistence failed: "
            "request_id=%s outcome=cas_db_error error_type=%s",
            snapshot.request_id,
            type(exc).__name__,
        )

    if cancelled_exc is not None:
        raise cancelled_exc

    if updated_row is not None:
        request_summary = _serialize_from_snapshot(
            snapshot,
            email_delivery_status=updated_row.email_delivery_status,
            email_sent_at=updated_row.email_sent_at,
            email_error=updated_row.email_error,
            updated_at=updated_row.updated_at,
        )
    else:
        request_summary = _serialize_from_snapshot(
            snapshot,
            email_delivery_status=delivery_status,
            email_sent_at=email_sent_at,
            email_error=email_error,
            updated_at=final_updated_at,
        )

    return {
        "request": request_summary,
        "invite": snapshot.invite_summary,
        "code": snapshot.raw_code,
        "invite_url": invite_url,
        "email_sent": email_sent,
        "email_error": email_error,
    }


async def approve_admin_invite_request(
    *,
    request_id: uuid.UUID,
    max_retained_sessions: int,
    max_total_tokens: int | None,
    expires_in_days: int | None,
    admin_note: str | None,
    send_email: bool,
    admin: AuthenticatedUser,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    email_sender: InviteEmailSender | None = None,
) -> dict[str, Any]:
    """Approve a pending invite request in two concurrency-safe phases."""
    async with db_factory() as db:
        req = await db.scalar(
            select(InviteRequest)
            .where(InviteRequest.id == request_id)
            .with_for_update(),
            execution_options={"populate_existing": True},
        )
        if req is None:
            raise ApiError(
                404,
                ErrorCode.INVITE_REQUEST_NOT_FOUND,
                "Invite request not found.",
                headers=dict(_ADMIN_HEADERS),
            )
        if req.status != InviteRequestStatus.PENDING.value:
            raise ApiError(
                409,
                ErrorCode.REQUEST_ALREADY_REVIEWED,
                "This invite request has already been reviewed.",
                headers=dict(_ADMIN_HEADERS),
            )

        raw_code, code_prefix, code_hash = generate_invite_code()
        now = utc_now()
        invite_note = derive_invite_code_note(admin_note, req.applicant_name)
        expires_at = (
            now + timedelta(days=expires_in_days)
            if expires_in_days is not None
            else None
        )
        invite_id = uuid.uuid4()
        # Explicit Core INSERT so default_max_total_tokens=None writes SQL NULL.
        invite = (
            await db.scalars(
                insert(InviteCode)
                .values(
                    id=invite_id,
                    code_hash=code_hash,
                    code_prefix=code_prefix,
                    note=invite_note,
                    max_uses=1,
                    used_count=0,
                    default_max_retained_sessions=max_retained_sessions,
                    default_max_total_tokens=max_total_tokens,
                    expires_at=expires_at,
                    revoked_at=None,
                    created_by=admin.id,
                    created_at=now,
                )
                .returning(InviteCode),
            )
        ).one()

        phase1_updated_at = next_after(req.updated_at, now)
        req.status = InviteRequestStatus.APPROVED.value
        req.issued_invite_id = invite.id
        req.reviewed_by = admin.id
        req.reviewed_at = now
        req.admin_note = admin_note
        req.email_delivery_status = (
            EmailDeliveryStatus.SENDING.value
            if send_email
            else EmailDeliveryStatus.NOT_SENT.value
        )
        req.email_sent_at = None
        req.email_error = None
        req.updated_at = phase1_updated_at
        await db.commit()

        invite_summary = serialize_admin_invite_summary(
            invite,
            created_by_username=admin.username,
            now=now,
        )
        issued_invite_summary = serialize_issued_invite(invite, now=now)
        assert issued_invite_summary is not None  # noqa: S101
        snapshot = _Phase1DeliverySnapshot(
            request_id=req.id,
            applicant_name=req.applicant_name,
            email=req.email,
            reason=req.reason,
            status=req.status,
            admin_note=req.admin_note,
            issued_invite_id=invite.id,
            reviewed_by_username=admin.username,
            reviewed_at=now,
            created_at=req.created_at,
            phase1_updated_at=phase1_updated_at,
            invite_summary=invite_summary,
            issued_invite_summary=issued_invite_summary,
            invite_expires_at=expires_at,
            max_retained_sessions=max_retained_sessions,
            max_total_tokens=max_total_tokens,
            raw_code=raw_code,
        )

    if not send_email:
        return {
            "request": _serialize_from_snapshot(
                snapshot,
                email_delivery_status=EmailDeliveryStatus.NOT_SENT.value,
                email_sent_at=None,
                email_error=None,
                updated_at=snapshot.phase1_updated_at,
            ),
            "invite": snapshot.invite_summary,
            "code": snapshot.raw_code,
            "invite_url": build_invite_url(snapshot.raw_code),
            "email_sent": False,
            "email_error": None,
        }

    return await _execute_phase2_email_and_cas(
        snapshot,
        db_factory=db_factory,
        email_sender=email_sender,
    )


async def resend_admin_invite_request(  # noqa: C901
    *,
    request_id: uuid.UUID,
    expires_in_days_provided: bool,
    expires_in_days: int | None,
    admin: AuthenticatedUser,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
    email_sender: InviteEmailSender | None = None,
) -> dict[str, Any]:
    """Reissue a fresh single-use invite code and resend the official email."""
    async with db_factory() as db:
        # Fixed deadlock-free lock order: invite_requests FIRST, then invite_codes.
        req = await db.scalar(
            select(InviteRequest)
            .where(InviteRequest.id == request_id)
            .with_for_update(),
            execution_options={"populate_existing": True},
        )
        if req is None:
            raise ApiError(
                404,
                ErrorCode.INVITE_REQUEST_NOT_FOUND,
                "Invite request not found.",
                headers=dict(_ADMIN_HEADERS),
            )
        if req.status != InviteRequestStatus.APPROVED.value:
            raise ApiError(
                409,
                ErrorCode.REQUEST_NOT_APPROVED,
                "Only approved invite requests can be resent.",
                headers=dict(_ADMIN_HEADERS),
            )
        now = utc_now()
        if is_actively_sending(req, now=now):
            raise ApiError(
                409,
                ErrorCode.EMAIL_SEND_IN_PROGRESS,
                "An email delivery is already in progress for this request.",
                headers=dict(_ADMIN_HEADERS),
            )

        inherited_sessions = DEFAULT_INVITE_MAX_RETAINED_SESSIONS
        inherited_tokens: int | None = DEFAULT_INVITE_MAX_TOTAL_TOKENS
        inherited_note = derive_invite_code_note(req.admin_note, req.applicant_name)
        prior_had_no_expiry = False

        if req.issued_invite_id is not None:
            old_invite = await db.scalar(
                select(InviteCode)
                .where(InviteCode.id == req.issued_invite_id)
                .with_for_update(),
                execution_options={"populate_existing": True},
            )
            if old_invite is not None:
                if int(old_invite.used_count) > 0:
                    raise ApiError(
                        409,
                        ErrorCode.INVITE_ALREADY_USED,
                        "The issued invite code has already been used "
                        "to register an account.",
                        headers=dict(_ADMIN_HEADERS),
                    )
                if old_invite.revoked_at is None:
                    old_invite.revoked_at = now
                inherited_sessions = int(old_invite.default_max_retained_sessions)
                inherited_tokens = (
                    int(old_invite.default_max_total_tokens)
                    if old_invite.default_max_total_tokens is not None
                    else None
                )
                inherited_note = old_invite.note
                prior_had_no_expiry = old_invite.expires_at is None

        if expires_in_days_provided:
            new_expires_at = (
                now + timedelta(days=expires_in_days)
                if expires_in_days is not None
                else None
            )
        elif prior_had_no_expiry:
            new_expires_at = None
        else:
            new_expires_at = now + timedelta(
                days=DEFAULT_INVITE_REQUEST_EXPIRES_IN_DAYS,
            )

        raw_code, code_prefix, code_hash = generate_invite_code()
        new_invite_id = uuid.uuid4()
        new_invite = (
            await db.scalars(
                insert(InviteCode)
                .values(
                    id=new_invite_id,
                    code_hash=code_hash,
                    code_prefix=code_prefix,
                    note=inherited_note,
                    max_uses=1,
                    used_count=0,
                    default_max_retained_sessions=inherited_sessions,
                    default_max_total_tokens=inherited_tokens,
                    expires_at=new_expires_at,
                    revoked_at=None,
                    created_by=admin.id,
                    created_at=now,
                )
                .returning(InviteCode),
            )
        ).one()

        phase1_updated_at = next_after(req.updated_at, now)
        req.issued_invite_id = new_invite.id
        req.email_delivery_status = EmailDeliveryStatus.SENDING.value
        req.email_error = None
        req.updated_at = phase1_updated_at

        reviewed_by_username: str | None = None
        if req.reviewed_by is not None:
            reviewed_by_username = await db.scalar(
                select(User.username).where(User.id == req.reviewed_by),
            )

        await db.commit()

        invite_summary = serialize_admin_invite_summary(
            new_invite,
            created_by_username=admin.username,
            now=now,
        )
        issued_invite_summary = serialize_issued_invite(new_invite, now=now)
        assert issued_invite_summary is not None  # noqa: S101
        snapshot = _Phase1DeliverySnapshot(
            request_id=req.id,
            applicant_name=req.applicant_name,
            email=req.email,
            reason=req.reason,
            status=req.status,
            admin_note=req.admin_note,
            issued_invite_id=new_invite.id,
            reviewed_by_username=reviewed_by_username,
            reviewed_at=req.reviewed_at,
            created_at=req.created_at,
            phase1_updated_at=phase1_updated_at,
            invite_summary=invite_summary,
            issued_invite_summary=issued_invite_summary,
            invite_expires_at=new_expires_at,
            max_retained_sessions=inherited_sessions,
            max_total_tokens=inherited_tokens,
            raw_code=raw_code,
        )

    return await _execute_phase2_email_and_cas(
        snapshot,
        db_factory=db_factory,
        email_sender=email_sender,
    )


async def reject_admin_invite_request(
    *,
    request_id: uuid.UUID,
    admin_note: str | None,
    admin: AuthenticatedUser,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
) -> dict[str, Any]:
    """Reject a pending invite request under ``FOR UPDATE`` (zero emails sent)."""
    async with db_factory() as db:
        req = await db.scalar(
            select(InviteRequest)
            .where(InviteRequest.id == request_id)
            .with_for_update(),
            execution_options={"populate_existing": True},
        )
        if req is None:
            raise ApiError(
                404,
                ErrorCode.INVITE_REQUEST_NOT_FOUND,
                "Invite request not found.",
                headers=dict(_ADMIN_HEADERS),
            )
        if req.status != InviteRequestStatus.PENDING.value:
            raise ApiError(
                409,
                ErrorCode.REQUEST_ALREADY_REVIEWED,
                "This invite request has already been reviewed.",
                headers=dict(_ADMIN_HEADERS),
            )
        now = utc_now()
        req.status = InviteRequestStatus.REJECTED.value
        req.admin_note = admin_note
        req.reviewed_by = admin.id
        req.reviewed_at = now
        req.updated_at = next_after(req.updated_at, now)
        await db.commit()
        return serialize_invite_request(
            req,
            issued_invite=None,
            reviewed_by_username=admin.username,
            now=now,
        )


async def delete_admin_invite_request(
    *,
    request_id: uuid.UUID,
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
) -> None:
    """Hard-delete an invite request while leaving linked invite codes intact."""
    async with db_factory() as db:
        req = await db.scalar(
            select(InviteRequest)
            .where(InviteRequest.id == request_id)
            .with_for_update(),
            execution_options={"populate_existing": True},
        )
        if req is None:
            raise ApiError(
                404,
                ErrorCode.INVITE_REQUEST_NOT_FOUND,
                "Invite request not found.",
                headers=dict(_ADMIN_HEADERS),
            )
        if is_actively_sending(req, now=utc_now()):
            raise ApiError(
                409,
                ErrorCode.EMAIL_SEND_IN_PROGRESS,
                "An email delivery is already in progress for this request.",
                headers=dict(_ADMIN_HEADERS),
            )
        await db.delete(req)
        await db.commit()


async def reconcile_stale_invite_emails_on_startup(
    db_factory: Callable[[], AbstractAsyncContextManager[AsyncSession]],
) -> int:
    """Mark orphaned ``sending`` invite requests failed on single-worker startup."""
    async with db_factory() as db:
        rows = (
            await db.scalars(
                select(InviteRequest)
                .where(
                    InviteRequest.email_delivery_status
                    == EmailDeliveryStatus.SENDING.value,
                )
                .with_for_update(),
            )
        ).all()
        if not rows:
            return 0
        now = utc_now()
        for row in rows:
            row.email_delivery_status = EmailDeliveryStatus.FAILED.value
            row.email_error = SMTP_RESTART_INTERRUPTED_ERROR
            row.updated_at = next_after(row.updated_at, now)
        await db.commit()
        logger.warning(
            "Reconciled stale sending invite email requests on startup: count=%d",
            len(rows),
        )
        return len(rows)
