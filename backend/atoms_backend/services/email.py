"""Shared official SMTP email transport and invite-code email builder (issue #232).

Centralizes platform SMTP delivery reusing existing ``ATOMS_SMTP_*`` settings
and ``settings.public_origin_normalized``. Raw invite codes, SMTP credentials,
and raw protocol transcripts are NEVER logged or placed in redacted error strings.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import smtplib
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from email.message import EmailMessage

from atoms_backend.constants import (
    MAX_INVITE_REQUEST_EMAIL_ERROR_LENGTH,
    MAX_INVITE_REQUEST_EMAIL_LENGTH,
    MAX_INVITE_REQUEST_EMAIL_LOCAL_LENGTH,
)
from atoms_backend.services.notification_settings import EMAIL_PATTERN
from atoms_backend.settings import settings
from atoms_backend.time_utils import format_iso_utc

INVITE_EMAIL_TIMEOUT_SECONDS = 15.0
INVITE_EMAIL_SUBJECT = "[Aether] Your Aether Invite Code / 你的 Aether 邀请码"
SMTP_NOT_CONFIGURED_ERROR = (
    "Official email (SMTP) is not configured on this deployment."
)
SMTP_INTERRUPTED_ERROR = "Email delivery was interrupted before completion."
SMTP_RESTART_INTERRUPTED_ERROR = "Email delivery interrupted by server restart."
SMTP_TIMEOUT_ERROR = "Email delivery timed out."
SMTP_REFUSED_ERROR = "SMTP server refused the recipient."
SMTP_AUTH_ERROR = "SMTP authentication failed."
SMTP_INVALID_HEADERS_ERROR = "Email delivery failed due to invalid message headers."
SMTP_TRANSPORT_ERROR = "Email delivery failed due to an SMTP transport error."

InviteEmailSender = Callable[[EmailMessage, "EmailSmtpConfig", float], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class EmailSmtpConfig:
    """SMTP transport configuration read from platform settings."""

    host: str
    port: int
    username: str
    password: str = field(repr=False)
    from_addr: str
    starttls: bool


class SmtpDeliveryRefusedError(Exception):
    """The SMTP server refused the recipient/message."""


def strip_header_controls(value: str) -> str:
    """Strip CR/LF and other ASCII control characters from header values."""
    return "".join(
        char
        for char in value
        if char not in "\r\n" and ord(char) >= 0x20 and ord(char) != 0x7F
    )


def has_ascii_control_chars(value: str) -> bool:
    """Return whether ``value`` contains any ASCII control character."""
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def is_smtp_configured() -> bool:
    """Return whether platform SMTP host and sender address are configured."""
    return bool(settings.smtp_host.strip() and settings.smtp_from.strip())


def email_config_from_settings() -> EmailSmtpConfig:
    """Build the current platform SMTP config (never logged)."""
    return EmailSmtpConfig(
        host=settings.smtp_host.strip(),
        port=settings.smtp_port,
        username=settings.smtp_username,
        password=settings.smtp_password,
        from_addr=settings.smtp_from.strip(),
        starttls=settings.smtp_starttls,
    )


def build_invite_url(raw_code: str) -> str:
    """Build the canonical absolute invite registration URL."""
    return f"{settings.public_origin_normalized}/register?invite={raw_code}"


def smtp_send_blocking(
    message: EmailMessage,
    config: EmailSmtpConfig,
    timeout: float,
) -> None:
    """Send one email synchronously via platform SMTP (called in a thread)."""
    smtp = smtplib.SMTP(config.host, config.port, timeout=timeout)
    try:
        smtp.ehlo_or_helo_if_needed()
        if config.starttls:
            smtp.starttls(context=ssl.create_default_context())
            smtp.ehlo_or_helo_if_needed()
        if config.username:
            smtp.login(config.username, config.password)
        refused = smtp.send_message(message)
        if refused:
            raise SmtpDeliveryRefusedError
    finally:
        with contextlib.suppress(Exception):
            smtp.quit()
        with contextlib.suppress(Exception):
            smtp.close()


def redact_smtp_error(exc: BaseException) -> str:
    """Map an SMTP delivery exception to a short, strictly redacted message.

    Never echoes ``str(exc)``, raw invite codes, SMTP credentials, or protocol
    transcripts. Guaranteed <= 300 characters.
    """
    if isinstance(exc, TimeoutError):
        reason = SMTP_TIMEOUT_ERROR
    elif isinstance(
        exc,
        (
            SmtpDeliveryRefusedError,
            smtplib.SMTPRecipientsRefused,
            smtplib.SMTPSenderRefused,
        ),
    ):
        reason = SMTP_REFUSED_ERROR
    elif isinstance(exc, smtplib.SMTPAuthenticationError):
        reason = SMTP_AUTH_ERROR
    elif isinstance(exc, ValueError):
        reason = SMTP_INVALID_HEADERS_ERROR
    else:
        reason = SMTP_TRANSPORT_ERROR
    return reason[:MAX_INVITE_REQUEST_EMAIL_ERROR_LENGTH]


def _validate_recipient_header(recipient: str) -> str:
    """Reject CR/LF, control chars, or non-canonical email addresses."""
    if (
        not isinstance(recipient, str)
        or has_ascii_control_chars(recipient)
        or len(recipient) > MAX_INVITE_REQUEST_EMAIL_LENGTH
    ):
        raise ValueError("Invalid recipient email address.")
    normalized = recipient.strip().lower()
    if (
        not normalized
        or len(normalized) > MAX_INVITE_REQUEST_EMAIL_LENGTH
        or EMAIL_PATTERN.fullmatch(normalized) is None
    ):
        raise ValueError("Invalid recipient email address.")
    local_part = normalized.partition("@")[0]
    if len(local_part) > MAX_INVITE_REQUEST_EMAIL_LOCAL_LENGTH:
        raise ValueError("Invalid recipient email address.")
    return normalized


def _validate_applicant_name_for_email(applicant_name: str) -> str:
    """Reject CR/LF or ASCII control chars in applicant names."""
    if not isinstance(applicant_name, str) or has_ascii_control_chars(applicant_name):
        raise ValueError("Invalid applicant name.")
    trimmed = applicant_name.strip()
    if not trimmed:
        raise ValueError("Invalid applicant name.")
    return trimmed


def _format_quota_summary(
    *,
    max_retained_sessions: int,
    max_total_tokens: int | None,
) -> str:
    """Format the account quota summary line for plain-text and HTML bodies."""
    sessions_label = (
        f"{max_retained_sessions} session"
        if max_retained_sessions == 1
        else f"{max_retained_sessions} sessions"
    )
    tokens_label = (
        "Unlimited tokens"
        if max_total_tokens is None
        else f"{max_total_tokens:,} lifetime tokens"
    )
    return f"{sessions_label} · {tokens_label}"


def build_invite_email_message(
    *,
    recipient: str,
    applicant_name: str,
    invite_code: str,
    invite_url: str,
    expires_at: datetime | None,
    max_retained_sessions: int,
    max_total_tokens: int | None,
    admin_note: str | None,
    config: EmailSmtpConfig,
) -> EmailMessage:
    """Build a multipart/alternative (text/plain + escaped text/html) invite email."""
    validated_recipient = _validate_recipient_header(recipient)
    validated_name = _validate_applicant_name_for_email(applicant_name)
    if has_ascii_control_chars(invite_code) or has_ascii_control_chars(invite_url):
        raise ValueError("Invalid invite code or URL.")
    sanitized_from = strip_header_controls(config.from_addr).strip()
    if not sanitized_from:
        raise ValueError("Invalid SMTP From address.")
    sanitized_subject = strip_header_controls(INVITE_EMAIL_SUBJECT)
    sanitized_note = (
        strip_header_controls(admin_note).strip() if admin_note is not None else ""
    )

    expires_display = format_iso_utc(expires_at) if expires_at is not None else "Never"
    quota_summary = _format_quota_summary(
        max_retained_sessions=max_retained_sessions,
        max_total_tokens=max_total_tokens,
    )

    plain_lines = [
        f"Hello {validated_name},",
        "",
        "Your invite request for Aether has been approved.",
        "",
        f"Registration link: {invite_url}",
        f"Single-use invite code: {invite_code}",
        f"Expires (UTC): {expires_display}",
        f"Account quota: {quota_summary}",
    ]
    if sanitized_note:
        plain_lines.extend(["", f"Note from the team: {sanitized_note}"])
    plain_lines.extend(
        [
            "",
            "This invite code is single-use. Open the link above to sign up.",
            "",
            "— The Aether Team",
        ],
    )
    plain_body = "\n".join(plain_lines)

    esc_name = html.escape(validated_name, quote=True)
    esc_url = html.escape(invite_url, quote=True)
    esc_code = html.escape(invite_code, quote=True)
    esc_expires = html.escape(expires_display, quote=True)
    esc_quota = html.escape(quota_summary, quote=True)
    note_html = ""
    if sanitized_note:
        esc_note = html.escape(sanitized_note, quote=True)
        note_html = (
            f'<p style="margin:16px 0;color:#374151;">'
            f"<strong>Note from the team:</strong> {esc_note}</p>"
        )

    html_body = (
        "<!DOCTYPE html>"
        '<html lang="en">'
        '<body style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,'
        "sans-serif;color:#111827;line-height:1.5;max-width:560px;margin:0 auto;"
        'padding:24px;">'
        f"<p>Hello {esc_name},</p>"
        "<p>Your invite request for <strong>Aether</strong> has been approved.</p>"
        f'<p style="margin:20px 0;">'
        f'<a href="{esc_url}" style="display:inline-block;padding:10px 18px;'
        "background:#111827;color:#ffffff;text-decoration:none;border-radius:6px;"
        'font-weight:600;">Create your Aether account</a></p>'
        f'<p style="margin:12px 0;">Or copy this registration link:<br>'
        f'<a href="{esc_url}">{esc_url}</a></p>'
        f'<p style="margin:12px 0;"><strong>Single-use invite code:</strong> '
        f'<code style="background:#f3f4f6;padding:2px 6px;border-radius:4px;">'
        f"{esc_code}</code></p>"
        f'<p style="margin:8px 0;color:#4b5563;">'
        f"<strong>Expires (UTC):</strong> {esc_expires}<br>"
        f"<strong>Account quota:</strong> {esc_quota}</p>"
        f"{note_html}"
        '<p style="margin-top:24px;color:#6b7280;font-size:13px;">'
        "This invite code is single-use. &mdash; The Aether Team</p>"
        "</body></html>"
    )

    message = EmailMessage()
    message["From"] = sanitized_from
    message["To"] = validated_recipient
    message["Subject"] = sanitized_subject
    message.set_content(plain_body, subtype="plain", charset="utf-8")
    message.add_alternative(html_body, subtype="html", charset="utf-8")
    return message


async def send_email_async(
    message: EmailMessage,
    config: EmailSmtpConfig,
    timeout: float = INVITE_EMAIL_TIMEOUT_SECONDS,
    *,
    sender: InviteEmailSender | None = None,
) -> None:
    """Send one email asynchronously off the event loop with explicit timeout."""
    if sender is not None:
        await asyncio.wait_for(sender(message, config, timeout), timeout=timeout)
        return
    await asyncio.wait_for(
        asyncio.to_thread(smtp_send_blocking, message, config, timeout),
        timeout=timeout,
    )


__all__ = [
    "INVITE_EMAIL_SUBJECT",
    "INVITE_EMAIL_TIMEOUT_SECONDS",
    "SMTP_AUTH_ERROR",
    "SMTP_INTERRUPTED_ERROR",
    "SMTP_INVALID_HEADERS_ERROR",
    "SMTP_NOT_CONFIGURED_ERROR",
    "SMTP_REFUSED_ERROR",
    "SMTP_RESTART_INTERRUPTED_ERROR",
    "SMTP_TIMEOUT_ERROR",
    "SMTP_TRANSPORT_ERROR",
    "EmailSmtpConfig",
    "InviteEmailSender",
    "SmtpDeliveryRefusedError",
    "build_invite_email_message",
    "build_invite_url",
    "email_config_from_settings",
    "has_ascii_control_chars",
    "is_smtp_configured",
    "redact_smtp_error",
    "send_email_async",
    "smtp_send_blocking",
    "strip_header_controls",
]
