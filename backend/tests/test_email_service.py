"""Unit tests for shared official email service (services/email.py, issue #232)."""

from __future__ import annotations

import asyncio
import smtplib
import threading
from datetime import UTC, datetime

import pytest
from pytest import MonkeyPatch

from atoms_backend.services import email as email_service
from atoms_backend.services.email import (
    INVITE_EMAIL_SUBJECT,
    SMTP_AUTH_ERROR,
    SMTP_INVALID_HEADERS_ERROR,
    SMTP_REFUSED_ERROR,
    SMTP_TIMEOUT_ERROR,
    SMTP_TRANSPORT_ERROR,
    EmailSmtpConfig,
    SmtpDeliveryRefusedError,
    build_invite_email_message,
    build_invite_url,
    email_config_from_settings,
    is_smtp_configured,
    redact_smtp_error,
    send_email_async,
    strip_header_controls,
)
from atoms_backend.settings import settings


def _smtp_config(
    *,
    from_addr: str = "no-reply@mail.treezh.com",
    password: str = "super-secret-smtp-pass",  # noqa: S107
) -> EmailSmtpConfig:
    return EmailSmtpConfig(
        host="smtpdm.aliyun.com",
        port=80,
        username="no-reply@mail.treezh.com",
        password=password,
        from_addr=from_addr,
        starttls=True,
    )


def test_smtp_config_helpers_and_url_builder(monkeypatch: MonkeyPatch) -> None:
    """is_smtp_configured and build_invite_url read existing settings cleanly."""
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    assert is_smtp_configured() is False

    monkeypatch.setattr(settings, "smtp_host", "smtpdm.aliyun.com")
    assert is_smtp_configured() is False

    monkeypatch.setattr(settings, "smtp_from", "no-reply@mail.treezh.com")
    assert is_smtp_configured() is True

    monkeypatch.setattr(settings, "smtp_port", 80)
    monkeypatch.setattr(settings, "smtp_username", "no-reply@mail.treezh.com")
    monkeypatch.setattr(settings, "smtp_password", "top-secret-pw")
    monkeypatch.setattr(settings, "smtp_starttls", True)
    cfg = email_config_from_settings()
    assert cfg.host == "smtpdm.aliyun.com"
    assert cfg.port == 80
    assert cfg.from_addr == "no-reply@mail.treezh.com"
    assert "top-secret-pw" not in repr(cfg)

    monkeypatch.setattr(settings, "public_origin", "https://aether.treezh.com///")
    assert (
        build_invite_url("AETH-9K2MP-4P7QR-8R3XT-6V5NW")
        == "https://aether.treezh.com/register?invite=AETH-9K2MP-4P7QR-8R3XT-6V5NW"
    )


def test_build_invite_email_multipart_html_escaping_and_headers() -> None:
    """Invite email builds UTF-8 multipart with escaped HTML and safe headers."""
    code = "AETH-9K2MP-4P7QR-8R3XT-6V5NW"
    invite_url = f"https://aether.treezh.com/register?invite={code}"
    expires_at = datetime(2027, 1, 9, 12, 0, 0, tzinfo=UTC)
    message = build_invite_email_message(
        recipient="Ada@Example.com",
        applicant_name='Ada <script>alert("xss")</script> & Co',
        invite_code=code,
        invite_url=invite_url,
        expires_at=expires_at,
        max_retained_sessions=3,
        max_total_tokens=5_000_000,
        admin_note='Welcome <b>"beta"</b> & friends',
        config=_smtp_config(),
    )

    assert message["To"] == "ada@example.com"
    assert message["From"] == "no-reply@mail.treezh.com"
    assert message["Subject"] == INVITE_EMAIL_SUBJECT
    assert message.is_multipart()
    assert message.get_content_subtype() == "alternative"

    plain_part = message.get_body(preferencelist=("plain",))
    html_part = message.get_body(preferencelist=("html",))
    assert plain_part is not None
    assert html_part is not None

    plain_text = plain_part.get_content()
    html_text = html_part.get_content()
    assert code in plain_text
    assert invite_url in plain_text
    assert "2027-01-09T12:00:00.000000Z" in plain_text
    assert "3 sessions" in plain_text
    assert "5,000,000 lifetime tokens" in plain_text

    # Raw HTML tags from applicant_name / admin_note MUST be escaped in HTML body.
    assert "<script>" not in html_text
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt; &amp; Co" in html_text
    assert "<b>" not in html_text
    assert "&lt;b&gt;&quot;beta&quot;&lt;/b&gt; &amp; friends" in html_text
    assert code in html_text
    assert invite_url in html_text

    # Unlimited tokens & never-expiring invite formatting.
    unlimited_msg = build_invite_email_message(
        recipient="user@example.com",
        applicant_name="Grace",
        invite_code=code,
        invite_url=invite_url,
        expires_at=None,
        max_retained_sessions=1,
        max_total_tokens=None,
        admin_note=None,
        config=_smtp_config(),
    )
    unlimited_plain = unlimited_msg.get_body(preferencelist=("plain",))
    assert unlimited_plain is not None
    text_body = unlimited_plain.get_content()
    assert "Never" in text_body
    assert "1 session · Unlimited tokens" in text_body


@pytest.mark.parametrize(
    "bad_recipient",
    [
        "ada@example.com\r\nBcc: evil@example.com",
        "ada@example.com\nSubject: Hijack",
        "ada\x00@example.com",
        "not-an-email",
        f"{'a' * 65}@example.com",
        f"{'a' * 60}@{'b' * 60}.{'c' * 60}.{'d' * 60}.example.com",
    ],
)
def test_build_invite_email_rejects_header_injection_and_bad_recipients(
    bad_recipient: str,
) -> None:
    """Strict CRLF/control/format validation rejects header injection in recipient."""
    with pytest.raises(ValueError, match="recipient"):
        build_invite_email_message(
            recipient=bad_recipient,
            applicant_name="Ada",
            invite_code="AETH-9K2MP-4P7QR-8R3XT-6V5NW",
            invite_url="https://aether.treezh.com/register?invite=AETH-9K2MP-4P7QR-8R3XT-6V5NW",
            expires_at=None,
            max_retained_sessions=3,
            max_total_tokens=5_000_000,
            admin_note=None,
            config=_smtp_config(),
        )


@pytest.mark.parametrize(
    "bad_name",
    [
        "Ada\r\nBcc: evil@example.com",
        "Ada\nLine2",
        "Ada\x00Lovelace",
        "   ",
    ],
)
def test_build_invite_email_rejects_control_chars_in_name(bad_name: str) -> None:
    """Strict CRLF/control validation rejects control chars in applicant_name."""
    with pytest.raises(ValueError, match="applicant name"):
        build_invite_email_message(
            recipient="ada@example.com",
            applicant_name=bad_name,
            invite_code="AETH-9K2MP-4P7QR-8R3XT-6V5NW",
            invite_url="https://aether.treezh.com/register?invite=AETH-9K2MP-4P7QR-8R3XT-6V5NW",
            expires_at=None,
            max_retained_sessions=3,
            max_total_tokens=5_000_000,
            admin_note=None,
            config=_smtp_config(),
        )


def test_strip_header_controls_and_redact_smtp_error_never_leak_secrets() -> None:
    """strip_header_controls removes CRLF/CTL; redact_smtp_error leaks zero secrets."""
    assert strip_header_controls("a\r\nb\x00\x7fc") == "abc"
    secret_code = "AETH-9K2MP-4P7QR-8R3XT-6V5NW"  # noqa: S105
    secret_pw = "smtp-super-secret-password-999"  # noqa: S105

    cases: list[tuple[BaseException, str]] = [
        (TimeoutError(f"timed out sending {secret_code}"), SMTP_TIMEOUT_ERROR),
        (SmtpDeliveryRefusedError(secret_code), SMTP_REFUSED_ERROR),
        (
            smtplib.SMTPRecipientsRefused({"a@b.com": (550, secret_code.encode())}),
            SMTP_REFUSED_ERROR,
        ),
        (
            smtplib.SMTPSenderRefused(550, secret_pw.encode(), "from@x.com"),
            SMTP_REFUSED_ERROR,
        ),
        (
            smtplib.SMTPAuthenticationError(535, f"auth failed {secret_pw}".encode()),
            SMTP_AUTH_ERROR,
        ),
        (ValueError(f"bad header {secret_code}"), SMTP_INVALID_HEADERS_ERROR),
        (
            smtplib.SMTPConnectError(421, f"connect fail {secret_pw}".encode()),
            SMTP_TRANSPORT_ERROR,
        ),
        (OSError(f"network fail {secret_code} {secret_pw}"), SMTP_TRANSPORT_ERROR),
    ]
    for exc, expected in cases:
        redacted = redact_smtp_error(exc)
        assert redacted == expected
        assert len(redacted) <= 300
        assert secret_code not in redacted
        assert secret_pw not in redacted


async def test_send_email_async_offloads_to_thread_and_enforces_timeout(
    monkeypatch: MonkeyPatch,
) -> None:
    """Default async sender offloads blocking SMTP to worker thread and times out."""
    msg = build_invite_email_message(
        recipient="ada@example.com",
        applicant_name="Ada",
        invite_code="AETH-9K2MP-4P7QR-8R3XT-6V5NW",
        invite_url="https://aether.treezh.com/register?invite=AETH-9K2MP-4P7QR-8R3XT-6V5NW",
        expires_at=None,
        max_retained_sessions=3,
        max_total_tokens=5_000_000,
        admin_note=None,
        config=_smtp_config(),
    )
    thread_ids: list[int] = []

    def _fake_blocking(
        message: object,
        config: EmailSmtpConfig,
        timeout: float,
    ) -> None:
        del message, config, timeout
        thread_ids.append(threading.get_ident())

    monkeypatch.setattr(email_service, "smtp_send_blocking", _fake_blocking)
    await send_email_async(msg, _smtp_config(), timeout=1.0)
    assert len(thread_ids) == 1
    assert thread_ids[0] != threading.get_ident()

    async def _hang(
        message: object,
        config: EmailSmtpConfig,
        timeout: float,
    ) -> None:
        del message, config, timeout
        await asyncio.sleep(5.0)

    with pytest.raises(TimeoutError):
        await send_email_async(msg, _smtp_config(), timeout=0.05, sender=_hang)
