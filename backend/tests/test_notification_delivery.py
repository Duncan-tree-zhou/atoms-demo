"""Unit tests for the in-process notification delivery engine (issue #140)."""

import asyncio
import email
import json
import logging
import ssl
import threading
import time
from typing import Any, ClassVar

import pytest
from pytest import MonkeyPatch

from atoms_backend.services import notification_delivery as delivery
from atoms_backend.services.data_validation import compact_json
from atoms_backend.services.notification_delivery import (
    DEFAULT_TELEGRAM_API_BASE,
    EMAIL_BODY_MAX_LENGTH,
    EMAIL_SUBJECT_MAX_LENGTH,
    EMAIL_TIMEOUT_SECONDS,
    MAX_ACTIVE_DELIVERY_UNITS,
    MAX_DELIVERY_ATTEMPTS,
    RETRY_BACKOFF_SECONDS,
    TELEGRAM_TEXT_MAX_LENGTH,
    TELEGRAM_TIMEOUT_SECONDS,
    TRUNCATION_MARKER,
    WEBHOOK_TIMEOUT_SECONDS,
    EmailSmtpConfig,
    NotificationDeliveryEngine,
    NotificationEvent,
    TelegramHttpRequest,
    TelegramHttpResponse,
    WebhookHttpRequest,
    WebhookSecurityError,
    build_delivery_units,
    build_email_message,
    build_email_subject,
    build_notification_text,
    build_webhook_payload,
    is_public_ip,
    schedule_submission_notification,
    smtp_send_blocking,
)
from atoms_backend.services.notification_settings import (
    NormalizedNotificationSettings,
    TelegramConfig,
    default_notification_settings,
)
from atoms_backend.settings import settings

SESSION_ID = "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f"
RECORD_ID = "7c1e8a52-9d3b-4f0a-8c2e-1a5b6c7d8e9f"
SUBMITTED_AT = "2026-12-20T12:00:00Z"
PUBLIC_IP = "93.184.216.34"
SECOND_PUBLIC_IP = "93.184.216.35"


@pytest.fixture(autouse=True)
def _notification_settings_defaults(monkeypatch: MonkeyPatch) -> None:
    """Reset optional notification env settings for each test."""
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_port", 587)
    monkeypatch.setattr(settings, "smtp_username", "")
    monkeypatch.setattr(settings, "smtp_password", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    monkeypatch.setattr(settings, "smtp_starttls", True)
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    monkeypatch.setattr(settings, "telegram_api_base", "https://api.telegram.org")


def _event(
    data: dict[str, Any] | None = None,
    *,
    title: str = "Petal & Pine",
    collection: str = "submissions",
) -> NotificationEvent:
    """Build a deterministic submission event."""
    return NotificationEvent(
        session_id=SESSION_ID,
        session_title=title,
        collection=collection,
        record_id=RECORD_ID,
        submitted_at=SUBMITTED_AT,
        data={"name": "Ada", "email": "ada@example.com"} if data is None else data,
    )


def _engine(**kwargs: Any) -> tuple[NotificationDeliveryEngine, list[float]]:
    """Build an engine with a recording no-wait sleep injectable."""
    sleeps: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    engine = NotificationDeliveryEngine(sleep=_fake_sleep, **kwargs)
    return engine, sleeps


def _public_resolver(host: str) -> list[str]:
    """Resolve every hostname to one deterministic public address."""
    del host
    return [PUBLIC_IP]


class FakeWebhookSender:
    """Injectable webhook transport recording requests and scripted results."""

    def __init__(self, results: list[int | BaseException]) -> None:
        self.results = results
        self.requests: list[WebhookHttpRequest] = []

    async def __call__(self, request: WebhookHttpRequest) -> int:
        """Record one request and return/raise the scripted result."""
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.results) - 1)
        result = self.results[index]
        if isinstance(result, BaseException):
            raise result
        return result


class FakeReader:
    """Minimal asyncio.StreamReader double over scripted response bytes."""

    def __init__(self, lines: list[bytes]) -> None:
        self._buffer = bytearray(b"".join(lines))

    async def readline(self, limit: int = -1) -> bytes:
        """Return the next newline-terminated chunk (or remaining bytes)."""
        del limit
        if not self._buffer:
            return b""
        newline_index = self._buffer.find(b"\n")
        if newline_index < 0:
            line = bytes(self._buffer)
            self._buffer.clear()
            return line
        line = bytes(self._buffer[: newline_index + 1])
        del self._buffer[: newline_index + 1]
        return line

    async def readexactly(self, n: int) -> bytes:
        """Return exactly n bytes or raise IncompleteReadError."""
        if len(self._buffer) < n:
            partial = bytes(self._buffer)
            self._buffer.clear()
            raise asyncio.IncompleteReadError(partial, n)
        data = bytes(self._buffer[:n])
        del self._buffer[:n]
        return data

    async def read(self, n: int = -1) -> bytes:
        """Return up to n buffered bytes (all when n < 0)."""
        if n < 0 or n >= len(self._buffer):
            data = bytes(self._buffer)
            self._buffer.clear()
            return data
        data = bytes(self._buffer[:n])
        del self._buffer[:n]
        return data


class FakeWriter:
    """Minimal asyncio.StreamWriter double capturing written bytes."""

    def __init__(self) -> None:
        self.data = bytearray()
        self.closed = False
        self.waited = False

    def write(self, data: bytes) -> None:
        """Capture written request bytes."""
        self.data.extend(data)

    async def drain(self) -> None:
        """Complete a no-op drain."""
        return

    def close(self) -> None:
        """Mark the writer closed."""
        self.closed = True

    async def wait_closed(self) -> None:
        """Mark wait_closed as called."""
        self.waited = True


async def test_webhook_payload_headers_pin_and_success_logs_safe(
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Webhook request uses exact payload/headers, pinned IP, and safe logs."""
    caplog.set_level(logging.DEBUG)
    engine, sleeps = _engine()
    engine.resolver = _public_resolver
    sender = FakeWebhookSender([204])
    engine.send_webhook_http = sender
    event = _event()
    url = (
        "https://hooks.example.com:8443/aether-submissions"
        "?token=QUERY_SECRET_140#fragment"
    )
    await engine.deliver_webhook(event, url)
    assert sleeps == []
    assert len(sender.requests) == 1
    request = sender.requests[0]
    assert request.pinned_ip == PUBLIC_IP
    assert request.host == "hooks.example.com"
    assert request.port == 8443
    assert request.request_target == "/aether-submissions?token=QUERY_SECRET_140"
    assert request.timeout == WEBHOOK_TIMEOUT_SECONDS
    headers = dict(request.headers)
    assert headers["Host"] == "hooks.example.com:8443"
    assert headers["Content-Type"] == "application/json"
    assert headers["User-Agent"] == "Aether-Notify/1.0"
    expected_payload = compact_json(
        {
            "event": "data.submitted",
            "session_id": SESSION_ID,
            "session_title": "Petal & Pine",
            "collection": "submissions",
            "record": {
                "id": RECORD_ID,
                "collection": "submissions",
                "submitted_at": SUBMITTED_AT,
                "data": {"name": "Ada", "email": "ada@example.com"},
            },
        },
    ).encode()
    assert request.body == expected_payload
    assert request.body == build_webhook_payload(event)
    assert b"QUERY_SECRET_140" not in caplog.text.encode()
    assert b"Ada" not in caplog.text.encode()
    assert "channel=webhook attempt=1 outcome=success status_class=2xx" in caplog.text
    # Default port omits the port from Host.
    sender.requests.clear()
    engine.resolver = lambda host: [PUBLIC_IP]
    await engine.deliver_webhook(event, "https://hooks.example.com/hook")
    assert dict(sender.requests[0].headers)["Host"] == "hooks.example.com"
    assert sender.requests[0].request_target == "/hook"


async def test_default_send_webhook_http_pins_ip_host_sni_and_parses_status(
    monkeypatch: MonkeyPatch,
) -> None:
    """Production sender connects to pinned IP with SNI/Host and reads status."""
    engine, _sleeps = _engine()
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    readers = [
        FakeReader([b"HTTP/1.1 204 No Content\r\n", b"Content-Length: 0\r\n", b"\r\n"]),
        FakeReader(
            [b"HTTP/1.1 302 Found\r\n", b"Location: https://evil.example/\r\n", b"\r\n"]
        ),
    ]
    writers: list[FakeWriter] = []

    async def _fake_open_connection(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        writer = FakeWriter()
        writers.append(writer)
        return readers.pop(0), writer

    monkeypatch.setattr(delivery.asyncio, "open_connection", _fake_open_connection)
    request = WebhookHttpRequest(
        pinned_ip=PUBLIC_IP,
        host="hooks.example.com",
        port=443,
        request_target="/hook?x=1",
        headers=(
            ("Host", "hooks.example.com"),
            ("Content-Type", "application/json"),
            ("User-Agent", "Aether-Notify/1.0"),
        ),
        body=b'{"a":1}',
        timeout=5.0,
    )
    status = await engine.default_send_webhook_http(request)
    assert status == 204
    assert calls[0][0] == (PUBLIC_IP, 443)
    assert calls[0][1]["server_hostname"] == "hooks.example.com"
    assert isinstance(calls[0][1]["ssl"], ssl.SSLContext)
    sent = bytes(writers[0].data)
    assert sent.startswith(
        b"POST /hook?x=1 HTTP/1.1\r\n"
        b"Host: hooks.example.com\r\n"
        b"Content-Type: application/json\r\n"
        b"User-Agent: Aether-Notify/1.0\r\n"
        b"Content-Length: 7\r\n"
        b"Connection: close\r\n\r\n"
        b'{"a":1}',
    )
    assert writers[0].closed is True
    assert writers[0].waited is True

    # 3xx is returned as-is and never followed (single connection/request).
    redirect_status = await engine.default_send_webhook_http(request)
    assert redirect_status == 302
    assert len(calls) == 2
    assert b"GET /" not in bytes(writers[1].data)

    # Malformed responses are safe protocol errors.
    readers.append(FakeReader([b"not-http\r\n"]))
    with pytest.raises(delivery.WebhookProtocolError):
        await engine.default_send_webhook_http(request)

    # Connection timeout surfaces as TimeoutError without leaking the URL.
    async def _slow_open(*args: Any, **kwargs: Any) -> Any:
        del args, kwargs
        await asyncio.sleep(1)
        return FakeReader([]), FakeWriter()

    monkeypatch.setattr(delivery.asyncio, "open_connection", _slow_open)
    timed_request = WebhookHttpRequest(
        pinned_ip=PUBLIC_IP,
        host="hooks.example.com",
        port=443,
        request_target="/slow",
        headers=(("Host", "hooks.example.com"),),
        body=b"{}",
        timeout=0.02,
    )
    with pytest.raises(TimeoutError):
        await engine.default_send_webhook_http(timed_request)


async def test_default_sender_ascii_percent_and_ipv6_urls_no_unicode_error(
    monkeypatch: MonkeyPatch,
) -> None:
    """Accepted ASCII percent/IPv6 URLs never raise in the raw sender."""
    connections: list[tuple[tuple[Any, ...], dict[str, Any], FakeWriter]] = []

    async def _fake_open_connection(*args: Any, **kwargs: Any) -> Any:
        writer = FakeWriter()
        connections.append((args, kwargs, writer))
        reader = FakeReader(
            [b"HTTP/1.1 204 No Content\r\n", b"Content-Length: 0\r\n", b"\r\n"],
        )
        return reader, writer

    monkeypatch.setattr(delivery.asyncio, "open_connection", _fake_open_connection)
    engine, _sleeps = _engine()
    engine.resolver = lambda host: [PUBLIC_IP]
    encoded_path = "/%E8%B7%AF%E5%BE%84?q=%E4%B8%96%E7%95%8C"
    status = await engine.webhook_http_attempt(
        f"https://hooks.example.com{encoded_path}",
        b"{}",
    )
    assert status == 204
    args, kwargs, writer = connections[-1]
    written = bytes(writer.data)
    assert args == (PUBLIC_IP, 443)
    assert kwargs["server_hostname"] == "hooks.example.com"
    assert written.startswith(
        f"POST {encoded_path} HTTP/1.1\r\nHost: hooks.example.com\r\n".encode(),
    )
    assert all(byte < 0x80 for byte in written)

    ipv6_host = "2001:4860:4860::8888"
    engine.resolver = lambda host: [ipv6_host]
    status = await engine.webhook_http_attempt(
        f"https://[{ipv6_host}]:8443/hook?x=1",
        b"{}",
    )
    assert status == 204
    args, kwargs, writer = connections[-1]
    written = bytes(writer.data)
    assert args == (ipv6_host, 8443)
    assert kwargs["server_hostname"] == ipv6_host
    assert written.startswith(
        f"POST /hook?x=1 HTTP/1.1\r\nHost: [{ipv6_host}]:8443\r\n".encode(),
    )
    assert all(byte < 0x80 for byte in written)


async def test_webhook_ssrf_blocks_unsafe_ipv4_ipv6_and_mapped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Every loopback/private/link-local/multicast/reserved/unspecified blocks."""
    caplog.set_level(logging.DEBUG)
    unsafe_addresses = [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.1.1",
        "224.0.0.1",
        "240.0.0.1",
        "0.0.0.0",  # noqa: S104
        "::1",
        "fc00::1",
        "fe80::1",
        "ff02::1",
        "fec0::1",
        "fec0:ffff::1",
        "192.88.99.1",
        "192.88.99.2",
        "::",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "::ffff:169.254.169.254",
    ]
    for address in unsafe_addresses:
        assert is_public_ip(address) is False, address
    for address in (PUBLIC_IP, "8.8.8.8", "1.1.1.1", "2001:4860:4860::8888"):
        assert is_public_ip(address) is True, address
    assert is_public_ip("::ffff:8.8.8.8") is True

    engine, _sleeps = _engine()
    sender = FakeWebhookSender([200])
    engine.send_webhook_http = sender
    for address in unsafe_addresses:
        engine.resolver = lambda host, addr=address: [addr]
        with pytest.raises(WebhookSecurityError) as excinfo:
            await engine.webhook_http_attempt(
                "https://hooks.example.com/hook",
                b"{}",
            )
        assert excinfo.value.reason == "unsafe_address"
    # Any unsafe address in a multi-address resolution rejects all.
    engine.resolver = lambda host: [PUBLIC_IP, "127.0.0.1"]
    with pytest.raises(WebhookSecurityError) as mixed:
        await engine.webhook_http_attempt("https://hooks.example.com/hook", b"{}")
    assert mixed.value.reason == "unsafe_address"
    assert sender.requests == []

    async def _failing_resolver(host: str) -> list[str]:
        raise OSError("dns secret host failure")

    engine.resolver = _failing_resolver
    with pytest.raises(WebhookSecurityError) as dns_error:
        await engine.webhook_http_attempt("https://hooks.example.com/hook", b"{}")
    assert dns_error.value.reason == "dns_error"
    engine.resolver = lambda host: []
    with pytest.raises(WebhookSecurityError) as empty_dns:
        await engine.webhook_http_attempt("https://hooks.example.com/hook", b"{}")
    assert empty_dns.value.reason == "dns_error"

    # Full delivery retries SSRF failures up to 3 attempts and never connects.
    sleeps: list[float] = []
    engine2 = NotificationDeliveryEngine(
        sleep=lambda delay: _record_sleep(sleeps, delay),
    )
    engine2.send_webhook_http = sender
    engine2.resolver = lambda host: ["127.0.0.1"]
    caplog.clear()
    await engine2.deliver_webhook(_event(), "https://hooks.example.com/hook")
    assert sleeps == [0.5, 2.0]
    assert sender.requests == []
    assert "blocked_unsafe_address" in caplog.text
    assert "127.0.0.1" not in caplog.text
    assert "hooks.example.com" not in caplog.text


async def _record_sleep(sleeps: list[float], delay: float) -> None:
    """Append one backoff delay without waiting."""
    sleeps.append(delay)


async def test_webhook_dns_rebind_recheck_and_url_validation() -> None:
    """Re-resolution catches DNS rebinding/change; invalid URLs block."""
    engine, _sleeps = _engine()
    sender = FakeWebhookSender([200])
    engine.send_webhook_http = sender

    calls: list[str] = []
    sequence = [[PUBLIC_IP], ["10.0.0.1"]]

    async def _rebinding(host: str) -> list[str]:
        calls.append(host)
        return sequence[min(len(calls) - 1, len(sequence) - 1)]

    engine.resolver = _rebinding
    with pytest.raises(WebhookSecurityError) as rebind:
        await engine.webhook_http_attempt("https://hooks.example.com/hook", b"{}")
    assert rebind.value.reason == "unsafe_address"
    assert calls == ["hooks.example.com", "hooks.example.com"]
    assert sender.requests == []

    calls.clear()
    sequence[:] = [[PUBLIC_IP], [SECOND_PUBLIC_IP]]

    async def _changed(host: str) -> list[str]:
        calls.append(host)
        return sequence[min(len(calls) - 1, len(sequence) - 1)]

    engine.resolver = _changed
    with pytest.raises(WebhookSecurityError) as changed:
        await engine.webhook_http_attempt("https://hooks.example.com/hook", b"{}")
    assert changed.value.reason == "dns_changed"
    assert sender.requests == []

    calls.clear()
    sequence[:] = [[PUBLIC_IP, SECOND_PUBLIC_IP], [SECOND_PUBLIC_IP, PUBLIC_IP]]

    async def _same_set(host: str) -> list[str]:
        calls.append(host)
        return sequence[min(len(calls) - 1, len(sequence) - 1)]

    engine.resolver = _same_set
    status = await engine.webhook_http_attempt(
        "https://hooks.example.com/hook",
        b"{}",
    )
    assert status == 200
    assert len(sender.requests) == 1
    assert sender.requests[0].pinned_ip == PUBLIC_IP

    for bad_url in (
        "http://hooks.example.com/hook",
        "https://user:pass@hooks.example.com/hook",
        "https:///hook",
        "https://hooks.example.com:0/hook",
    ):
        engine.resolver = _public_resolver
        with pytest.raises(WebhookSecurityError) as invalid:
            await engine.webhook_http_attempt(bad_url, b"{}")
        assert invalid.value.reason == "invalid_url"


async def test_webhook_retries_backoff_statuses_and_timeouts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Max 3 attempts with 0.5/2 backoff, 2xx success, failures retried."""
    caplog.set_level(logging.DEBUG)
    engine, sleeps = _engine()
    engine.resolver = _public_resolver
    sender = FakeWebhookSender([500, 503, 200])
    engine.send_webhook_http = sender
    caplog.clear()
    await engine.deliver_webhook(_event(), "https://hooks.example.com/hook?q=SECRET")
    assert len(sender.requests) == 3
    assert sleeps == [0.5, 2.0]
    assert "attempt=3 outcome=success status_class=2xx" in caplog.text
    assert "SECRET" not in caplog.text

    for status in (201, 204, 299):
        engine2, sleeps2 = _engine()
        engine2.resolver = _public_resolver
        sender2 = FakeWebhookSender([status])
        engine2.send_webhook_http = sender2
        await engine2.deliver_webhook(_event(), "https://hooks.example.com/hook")
        assert len(sender2.requests) == 1
        assert sleeps2 == []

    for status, expected_class in (
        (300, "3xx"),
        (302, "3xx"),
        (400, "4xx"),
        (500, "5xx"),
    ):
        engine3, sleeps3 = _engine()
        engine3.resolver = _public_resolver
        sender3 = FakeWebhookSender([status])
        engine3.send_webhook_http = sender3
        caplog.clear()
        await engine3.deliver_webhook(_event(), "https://hooks.example.com/hook")
        assert len(sender3.requests) == 3
        assert sleeps3 == [0.5, 2.0]
        assert f"status_class={expected_class}" in caplog.text

    for failure in (ConnectionError("network secret"), TimeoutError()):
        engine4, sleeps4 = _engine()
        engine4.resolver = _public_resolver
        sender4 = FakeWebhookSender([failure])
        engine4.send_webhook_http = sender4
        caplog.clear()
        await engine4.deliver_webhook(_event(), "https://hooks.example.com/hook")
        assert len(sender4.requests) == 3
        assert sleeps4 == [0.5, 2.0]
        assert "secret" not in caplog.text

    # Per-attempt timeout covers a stuck transport; retries still bounded.
    engine5, sleeps5 = _engine(webhook_timeout=0.02)
    engine5.resolver = _public_resolver

    async def _stuck(_request: WebhookHttpRequest) -> int:
        await asyncio.sleep(1)
        return 200

    engine5.send_webhook_http = _stuck
    started = time.monotonic()
    await engine5.deliver_webhook(_event(), "https://hooks.example.com/hook")
    elapsed = time.monotonic() - started
    assert elapsed < 0.5
    assert sleeps5 == [0.5, 2.0]


async def test_webhook_non_ascii_and_surrogate_urls_blocked_safely(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Corrupt non-ASCII/surrogate URLs revalidate as blocked, never UnicodeError."""
    caplog.set_level(logging.DEBUG)
    for index, bad_url in enumerate(
        (
            "https://例え.テスト/hook",
            "https://bücher.example/hook",
            "https://example.com/路径?q=世界",
            "https://example.com/\ud800",
            "https://example.com/hook#世界",
        ),
    ):
        engine, sleeps = _engine()
        engine.resolver = lambda host: [PUBLIC_IP]
        sender = FakeWebhookSender([200])
        engine.send_webhook_http = sender
        caplog.clear()
        await engine.deliver_webhook(_event(), bad_url)
        assert sender.requests == []
        assert sleeps == [0.5, 2.0], index
        assert "blocked_invalid_url" in caplog.text
        assert "UnicodeEncodeError" not in caplog.text
        assert "hooks.example.com" not in caplog.text

    # Accepted ASCII forms (percent-encoding and IPv6 literal) deliver with
    # ASCII-only request-target/Host headers and exact pinned address.
    engine, sleeps = _engine()
    engine.resolver = lambda host: [PUBLIC_IP]
    sender = FakeWebhookSender([200])
    engine.send_webhook_http = sender
    encoded_url = "https://hooks.example.com/%E8%B7%AF%E5%BE%84?q=%E4%B8%96%E7%95%8C"
    await engine.deliver_webhook(_event(), encoded_url)
    assert sleeps == []
    assert sender.requests[0].request_target == (
        "/%E8%B7%AF%E5%BE%84?q=%E4%B8%96%E7%95%8C"
    )
    for _name, value in sender.requests[0].headers:
        assert value.encode("latin-1")
    assert dict(sender.requests[0].headers)["Host"] == "hooks.example.com"

    ipv6_engine, ipv6_sleeps = _engine()
    ipv6_host = "2001:4860:4860::8888"
    ipv6_engine.resolver = lambda host: [ipv6_host]
    ipv6_sender = FakeWebhookSender([200])
    ipv6_engine.send_webhook_http = ipv6_sender
    await ipv6_engine.deliver_webhook(
        _event(),
        f"https://[{ipv6_host}]:8443/hook?x=1",
    )
    assert ipv6_sleeps == []
    ipv6_request = ipv6_sender.requests[0]
    assert ipv6_request.pinned_ip == ipv6_host
    assert ipv6_request.host == ipv6_host
    assert ipv6_request.port == 8443
    assert ipv6_request.request_target == "/hook?x=1"
    assert dict(ipv6_request.headers)["Host"] == f"[{ipv6_host}]:8443"
    for _name, value in ipv6_request.headers:
        assert value.encode("latin-1")
    assert ipv6_request.headers[0][1].isascii()


def _smtp_config(
    *,
    username: str = "",
    password: str = "",
    starttls: bool = True,
) -> EmailSmtpConfig:
    """Build a deterministic SMTP config for tests."""
    return EmailSmtpConfig(
        host="smtp.example.com",
        port=587,
        username=username,
        password=password,
        from_addr="noreply@example.com",
        starttls=starttls,
    )


def test_email_subject_body_formatting_crlf_cap_and_plain_text() -> None:
    """Email subject/body are exact, CRLF-safe, capped, and plain text."""
    event = _event(title="Petal\r\nBcc: evil@example.com & Pine")
    subject = build_email_subject(event)
    assert "\r" not in subject and "\n" not in subject
    assert subject.startswith("[Aether] New submission: ")
    assert subject.endswith("(submissions)")
    long_subject = build_email_subject(_event(title="A" * 400))
    assert len(long_subject) == EMAIL_SUBJECT_MAX_LENGTH
    assert "\r" not in long_subject and "\n" not in long_subject

    config = _smtp_config()
    rich_event = _event(
        data={
            "name": "Ada",
            "nested": {"a": 1, "b": ["x", None]},
            "count": 3,
            "flag": True,
            "nothing": None,
            "unicode": "héllo 世界",
        },
    )
    message = build_email_message(rich_event, "owner@example.com", config)
    assert message["From"] == "noreply@example.com"
    assert message["To"] == "owner@example.com"
    assert message["Subject"] == ("[Aether] New submission: Petal & Pine (submissions)")
    assert message.get_content_type() == "text/plain"
    assert message.get_body(("html",)) is None
    body = message.get_content()
    assert isinstance(body, str)
    assert "Session: Petal & Pine" in body
    assert "Collection: submissions" in body
    assert f"Submitted at: {SUBMITTED_AT}" in body
    assert f"Record ID: {RECORD_ID}" in body
    assert "name: Ada" in body
    assert 'nested: {"a":1,"b":["x",null]}' in body
    assert "count: 3" in body
    assert "flag: true" in body
    assert "nothing: null" in body
    assert "unicode: héllo 世界" in body
    assert "<html" not in body.lower()

    serialized = message.as_bytes()
    parsed = email.message_from_bytes(serialized)
    assert parsed.get_all("Subject") == [
        "[Aether] New submission: Petal & Pine (submissions)",
    ]
    assert parsed.get_all("To") == ["owner@example.com"]
    assert parsed.get("Bcc") is None

    huge_event = _event(data={"blob": "x" * 20000})
    huge_message = build_email_message(huge_event, "owner@example.com", config)
    huge_body = huge_message.get_content()
    assert isinstance(huge_body, str)
    assert len(huge_body) <= EMAIL_BODY_MAX_LENGTH
    assert TRUNCATION_MARKER in huge_body
    tiny_text = build_notification_text(_event(), max_length=10)
    assert len(tiny_text) <= 10


class FakeSmtp:
    """Injectable smtplib.SMTP double recording protocol calls."""

    instances: ClassVar[list["FakeSmtp"]] = []
    refused: ClassVar[dict[str, str]] = {}

    def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
        """Record connection parameters."""
        self.host = host
        self.port = port
        self.timeout = timeout
        self.calls: list[tuple[str, Any]] = []
        FakeSmtp.instances.append(self)

    def ehlo_or_helo_if_needed(self) -> None:
        """Record EHLO."""
        self.calls.append(("ehlo", None))

    def starttls(self, *, context: ssl.SSLContext | None = None) -> None:
        """Record STARTTLS."""
        self.calls.append(("starttls", context))

    def login(self, username: str, password: str) -> None:
        """Record login credentials."""
        self.calls.append(("login", (username, password)))

    def send_message(self, message: Any) -> dict[str, str]:
        """Record the message and return the configured refused map."""
        self.calls.append(("send", message))
        return FakeSmtp.refused

    def quit(self) -> None:
        """Record QUIT."""
        self.calls.append(("quit", None))

    def close(self) -> None:
        """Record close."""
        self.calls.append(("close", None))


def test_email_smtp_blocking_starttls_login_refused_and_thread(
    monkeypatch: MonkeyPatch,
) -> None:
    """SMTP sender honors STARTTLS/auth config, refused recipients, thread."""
    message = build_email_message(
        _event(),
        "owner@example.com",
        _smtp_config(),
    )
    FakeSmtp.instances = []
    FakeSmtp.refused = {}
    monkeypatch.setattr(delivery.smtplib, "SMTP", FakeSmtp)
    smtp_send_blocking(
        message,
        _smtp_config(username="user", password="pass"),  # noqa: S106
        10.0,
    )
    instance = FakeSmtp.instances[0]
    assert instance.host == "smtp.example.com"
    assert instance.port == 587
    assert instance.timeout == 10.0
    names = [name for name, _value in instance.calls]
    assert names == ["ehlo", "starttls", "ehlo", "login", "send", "quit", "close"]
    starttls_value = dict(instance.calls)["starttls"]
    assert isinstance(starttls_value, ssl.SSLContext)
    assert dict(instance.calls)["login"] == ("user", "pass")

    # No credentials configured -> no login; STARTTLS false -> no starttls.
    FakeSmtp.instances = []
    smtp_send_blocking(message, _smtp_config(starttls=False), 10.0)
    no_tls = FakeSmtp.instances[0]
    assert [name for name, _ in no_tls.calls] == ["ehlo", "send", "quit", "close"]
    # A password without a username does not attempt login.
    FakeSmtp.instances = []
    smtp_send_blocking(
        message,
        _smtp_config(username="", password="password-only"),  # noqa: S106
        10.0,
    )
    assert "login" not in [name for name, _ in FakeSmtp.instances[0].calls]

    # Refused recipient surfaces as a retryable refusal.
    FakeSmtp.instances = []
    FakeSmtp.refused = {"owner@example.com": "550 refused"}
    with pytest.raises(delivery.SmtpDeliveryRefusedError):
        smtp_send_blocking(message, _smtp_config(), 10.0)
    assert "quit" in [name for name, _ in FakeSmtp.instances[0].calls]

    # Default async sender runs the blocking SMTP work off the event loop.
    thread_ids: list[int] = []

    def _fake_blocking(msg: Any, config: EmailSmtpConfig, timeout: float) -> None:
        del msg, config, timeout
        thread_ids.append(threading.get_ident())

    monkeypatch.setattr(delivery, "smtp_send_blocking", _fake_blocking)
    engine, _sleeps = _engine()
    asyncio.run(
        engine.default_smtp_send(message, _smtp_config(), 10.0),
    )
    assert thread_ids == [thread_ids[0]]
    assert thread_ids[0] != threading.get_ident()


async def test_email_delivery_retries_isolation_disabled_and_logs_safe(  # noqa: PLR0915
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Email retries/backoff, per-recipient isolation, no send when disabled."""
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "noreply@example.com")
    monkeypatch.setattr(settings, "smtp_username", "smtp-user-secret")
    monkeypatch.setattr(settings, "smtp_password", "SMTP_PASSWORD_MARKER")
    event = _event(data={"name": "EMAIL_BODY_MARKER_140"})
    engine, sleeps = _engine()
    calls: list[tuple[str, Any]] = []

    async def _fake_smtp(
        message: Any,
        config: EmailSmtpConfig,
        timeout: float,
    ) -> None:
        del timeout
        recipient = str(message["To"])
        calls.append((recipient, config))
        if recipient == "bad@example.com":
            raise ConnectionError("SMTP error with EMAIL_BODY_MARKER_140")

    engine.smtp_send = _fake_smtp
    caplog.set_level(logging.DEBUG)
    await asyncio.gather(
        engine.run_unit("email", "bad@example.com", event),
        engine.run_unit("email", "good@example.com", event),
    )
    assert [recipient for recipient, _ in calls].count("bad@example.com") == 3
    assert [recipient for recipient, _ in calls].count("good@example.com") == 1
    assert sleeps == [0.5, 2.0]
    assert calls[0][1].host == "smtp.example.com"
    assert calls[0][1].username == "smtp-user-secret"
    assert calls[0][1].password == "SMTP_PASSWORD_MARKER"  # noqa: S105
    assert calls[0][1].starttls is True
    for marker in (
        "bad@example.com",
        "good@example.com",
        "EMAIL_BODY_MARKER_140",
        "SMTP_PASSWORD_MARKER",
        "smtp-user-secret",
    ):
        assert marker not in caplog.text
    assert "channel=email attempt=1 outcome=success" in caplog.text
    assert "channel=email attempt=3 outcome=error" in caplog.text

    # Retry success on the third attempt.
    engine2, sleeps2 = _engine()
    attempts: list[str] = []

    async def _flaky(message: Any, config: EmailSmtpConfig, timeout: float) -> None:
        del message, config, timeout
        attempts.append("x")
        if len(attempts) < 3:
            raise TimeoutError

    engine2.smtp_send = _flaky
    await engine2.deliver_email(event, "owner@example.com")
    assert len(attempts) == 3
    assert sleeps2 == [0.5, 2.0]

    # Timeout per attempt is bounded and retried.
    engine3, sleeps3 = _engine(email_timeout=0.02)

    async def _stuck(message: Any, config: EmailSmtpConfig, timeout: float) -> None:
        del message, config, timeout
        await asyncio.sleep(1)

    engine3.smtp_send = _stuck
    started = time.monotonic()
    await engine3.deliver_email(event, "owner@example.com")
    assert time.monotonic() - started < 0.5
    assert sleeps3 == [0.5, 2.0]

    # Unavailable email does not call SMTP at all.
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "smtp_from", "")
    never_called: list[str] = []

    async def _never(message: Any, config: EmailSmtpConfig, timeout: float) -> None:
        del message, config, timeout
        never_called.append("x")

    engine4, _sleeps4 = _engine()
    engine4.smtp_send = _never
    await engine4.deliver_email(event, "owner@example.com")
    assert never_called == []
    assert build_delivery_units(default_notification_settings()) == []


class FakeTelegramTransport:
    """Injectable Telegram HTTP transport with scripted responses."""

    def __init__(self, responses: list[tuple[int, bytes | dict[str, Any]]]) -> None:
        self.responses = responses
        self.requests: list[TelegramHttpRequest] = []

    async def __call__(self, request: TelegramHttpRequest) -> TelegramHttpResponse:
        """Record one request and return the scripted status/body."""
        self.requests.append(request)
        index = min(len(self.requests) - 1, len(self.responses) - 1)
        status, body = self.responses[index]
        raw = json.dumps(body).encode("utf-8") if isinstance(body, dict) else body
        return TelegramHttpResponse(status_code=status, body=raw)


async def test_telegram_url_payload_text_truncation_and_success(
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Telegram URL/body/text exact, no parse_mode, truncation, no secret logs."""
    monkeypatch.setattr(settings, "telegram_bot_token", "TG_TOKEN_SECRET_140")
    monkeypatch.setattr(settings, "telegram_api_base", "https://tg.example/api/")
    transport = FakeTelegramTransport([(200, {"ok": True})])
    engine, sleeps = _engine()
    engine.telegram_transport = transport
    caplog.set_level(logging.DEBUG)
    event = _event(
        data={
            "name": "Ada",
            "nested": {"a": 1, "b": ["x", None]},
            "unicode": "héllo 世界",
        },
    )
    await engine.deliver_telegram(event, "-123456789")
    assert len(transport.requests) == 1
    assert sleeps == []
    request = transport.requests[0]
    assert request.url == ("https://tg.example/api/botTG_TOKEN_SECRET_140/sendMessage")
    assert request.request_target == ("/api/botTG_TOKEN_SECRET_140/sendMessage")
    assert request.host == "tg.example"
    assert request.port == 443
    headers = dict(request.headers)
    assert headers["Content-Type"] == "application/json"
    assert headers["User-Agent"] == "Aether-Notify/1.0"
    assert headers["Host"] == "tg.example"
    payload = json.loads(request.body.decode("utf-8"))
    assert set(payload) == {"chat_id", "text"}
    assert "parse_mode" not in payload
    assert payload["chat_id"] == "-123456789"
    text = payload["text"]
    assert "Session: Petal & Pine" in text
    assert "Collection: submissions" in text
    assert f"Submitted at: {SUBMITTED_AT}" in text
    assert f"Record ID: {RECORD_ID}" in text
    assert "name: Ada" in text
    assert 'nested: {"a":1,"b":["x",null]}' in text
    assert "unicode: héllo 世界" in text
    assert len(text) <= TELEGRAM_TEXT_MAX_LENGTH
    for marker in ("TG_TOKEN_SECRET_140", "-123456789", "Ada", "Petal & Pine"):
        assert marker not in caplog.text
    assert "channel=telegram attempt=1 outcome=success status_class=2xx" in caplog.text

    # Default API base when setting is empty.
    monkeypatch.setattr(settings, "telegram_api_base", "")
    transport.requests.clear()
    await engine.deliver_telegram(event, "12345")
    assert transport.requests[0].url == (
        f"{DEFAULT_TELEGRAM_API_BASE}/botTG_TOKEN_SECRET_140/sendMessage"
    )

    # Oversized text is truncated to <=4096 with marker.
    huge_transport = FakeTelegramTransport([(200, {"ok": True})])
    engine.telegram_transport = huge_transport
    await engine.deliver_telegram(_event(data={"blob": "y" * 10000}), "12345")
    huge_text = json.loads(huge_transport.requests[0].body.decode())["text"]
    assert len(huge_text) == TELEGRAM_TEXT_MAX_LENGTH
    assert huge_text.endswith(TRUNCATION_MARKER)


async def test_default_send_telegram_http_uses_direct_https_no_redirect(
    monkeypatch: MonkeyPatch,
) -> None:
    """Production Telegram sender posts directly, parses JSON, no redirects."""
    engine, _sleeps = _engine()
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    writers: list[FakeWriter] = []
    body = b'{"ok":true}'
    response_payloads = [
        (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        ),
        (
            b"HTTP/1.1 302 Found\r\n"
            b"Location: https://evil.example/\r\n"
            b"Content-Length: 0\r\n\r\n"
        ),
    ]

    async def _fake_open_connection(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        writer = FakeWriter()
        writers.append(writer)
        payload = response_payloads.pop(0)
        return FakeReader([payload]), writer

    monkeypatch.setattr(delivery.asyncio, "open_connection", _fake_open_connection)
    request = TelegramHttpRequest(
        url="https://api.telegram.org/botTOKEN/sendMessage",
        scheme="https",
        host="api.telegram.org",
        port=443,
        request_target="/botTOKEN/sendMessage",
        headers=(
            ("Host", "api.telegram.org"),
            ("Content-Type", "application/json"),
            ("User-Agent", "Aether-Notify/1.0"),
        ),
        body=b'{"chat_id":"12345","text":"x"}',
        timeout=5.0,
    )
    response = await engine.default_send_telegram_http(request)
    assert response.status_code == 200
    assert response.body == body
    assert calls[0][0] == ("api.telegram.org", 443)
    assert calls[0][1]["server_hostname"] == "api.telegram.org"
    assert isinstance(calls[0][1]["ssl"], ssl.SSLContext)
    sent = bytes(writers[0].data)
    assert sent.startswith(
        b"POST /botTOKEN/sendMessage HTTP/1.1\r\n"
        b"Host: api.telegram.org\r\n"
        b"Content-Type: application/json\r\n"
        b"User-Agent: Aether-Notify/1.0\r\n"
        b"Content-Length: 30\r\n"
        b"Connection: close\r\n\r\n"
        b'{"chat_id":"12345","text":"x"}',
    )
    redirect_response = await engine.default_send_telegram_http(request)
    assert redirect_response.status_code == 302
    assert len(calls) == 2
    assert b"GET /" not in bytes(writers[1].data)


async def test_telegram_responses_retries_backoff_no_redirects_and_timeouts(
    monkeypatch: MonkeyPatch,
) -> None:
    """Telegram success requires 2xx + ok:true; failures retry without redirect."""
    monkeypatch.setattr(settings, "telegram_bot_token", "token")
    event = _event()

    async def _run(
        responses: list[tuple[int, bytes | dict[str, Any]]],
        *,
        timeout: float = TELEGRAM_TIMEOUT_SECONDS,
    ) -> tuple[list[TelegramHttpRequest], list[float]]:
        transport = FakeTelegramTransport(responses)
        engine, sleeps = _engine(telegram_timeout=timeout)
        engine.telegram_transport = transport
        await engine.deliver_telegram(event, "12345")
        return transport.requests, sleeps

    failure_cases: list[list[tuple[int, bytes | dict[str, Any]]]] = [
        [(200, {"ok": False})],
        [(200, b"not-json")],
        [(200, {"ok": 1})],
        [(400, b"")],
        [(302, b"")],
        [(500, b"")],
    ]
    for responses in failure_cases:
        requests, sleeps = await _run(responses)
        assert len(requests) == 3
        assert sleeps == [0.5, 2.0]

    # 302 redirect target is never requested; only original URL per attempt.
    transport = FakeTelegramTransport([(302, b"")])
    engine, sleeps = _engine()
    engine.telegram_transport = transport
    await engine.deliver_telegram(event, "12345")
    assert len(transport.requests) == 3
    assert sleeps == [0.5, 2.0]
    assert all(
        request.url == "https://api.telegram.org/bottoken/sendMessage"
        for request in transport.requests
    )
    assert all("evil.example" not in request.url for request in transport.requests)

    # Success on a later attempt stops retrying.
    requests, sleeps = await _run([(500, b""), (200, {"ok": True})])
    assert len(requests) == 2
    assert sleeps == [0.5]

    # Per-attempt timeout with tiny allowed timeout and fake backoff sleep.
    class _SlowTransport:
        async def __call__(
            self,
            request: TelegramHttpRequest,
        ) -> TelegramHttpResponse:
            del request
            await asyncio.sleep(1)
            return TelegramHttpResponse(200, b'{"ok":true}')

    timeout_engine, timeout_sleeps = _engine(telegram_timeout=0.02)
    timeout_engine.telegram_transport = _SlowTransport()
    started = time.monotonic()
    await timeout_engine.deliver_telegram(event, "12345")
    assert time.monotonic() - started < 0.5
    assert timeout_sleeps == [0.5, 2.0]


async def test_telegram_per_chat_isolation_disabled_and_logs_safe(
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One failing chat does not stop others; configured targets only."""
    monkeypatch.setattr(settings, "telegram_bot_token", "TG_TOKEN_MARKER_140")
    event = _event(data={"name": "TG_BODY_MARKER_140"})
    caplog.set_level(logging.DEBUG)
    calls: list[str] = []

    class _PerChatTransport:
        async def __call__(
            self,
            request: TelegramHttpRequest,
        ) -> TelegramHttpResponse:
            payload = json.loads(request.body.decode())
            chat_id = str(payload["chat_id"])
            calls.append(chat_id)
            if chat_id == "11111":
                return TelegramHttpResponse(500, b"error")
            return TelegramHttpResponse(200, b'{"ok":true}')

    engine, sleeps = _engine()
    engine.telegram_transport = _PerChatTransport()
    await asyncio.gather(
        engine.run_unit("telegram", "11111", event),
        engine.run_unit("telegram", "22222", event),
    )
    assert calls.count("11111") == 3
    assert calls.count("22222") == 1
    assert sleeps == [0.5, 2.0]
    for marker in (
        "TG_TOKEN_MARKER_140",
        "11111",
        "22222",
        "TG_BODY_MARKER_140",
    ):
        assert marker not in caplog.text
    assert "channel=telegram attempt=3 outcome=http_non_2xx" in caplog.text

    # Unavailable Telegram produces no delivery units and no HTTP call.
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    disabled = default_notification_settings()
    assert build_delivery_units(disabled) == []
    enabled_but_unavailable = NormalizedNotificationSettings(
        webhooks=(),
        email=disabled.email,
        telegram=TelegramConfig(enabled=True, chat_ids=("12345",)),
    )
    assert build_delivery_units(enabled_but_unavailable) == []
    engine2, _sleeps2 = _engine()
    no_requests: list[TelegramHttpRequest] = []

    class _NeverTransport:
        async def __call__(
            self,
            request: TelegramHttpRequest,
        ) -> TelegramHttpResponse:
            no_requests.append(request)
            return TelegramHttpResponse(200, b'{"ok":true}')

    engine2.telegram_transport = _NeverTransport()
    await engine2.deliver_telegram(event, "12345")
    assert no_requests == []


async def test_bounded_concurrency_max_ten_active_units() -> None:
    """At most 10 delivery units run concurrently; all eventually complete."""
    assert MAX_ACTIVE_DELIVERY_UNITS == 10
    engine, sleeps = _engine()
    engine.resolver = _public_resolver
    gate = asyncio.Event()
    active = 0
    peak = 0

    async def _sender(request: WebhookHttpRequest) -> int:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await gate.wait()
        active -= 1
        return 200

    engine.send_webhook_http = _sender
    event = _event()
    tasks = [
        asyncio.create_task(
            engine.run_unit("webhook", f"https://hooks.example.com/{i}", event),
        )
        for i in range(25)
    ]
    for _ in range(50):
        if active == 10:
            break
        await asyncio.sleep(0)
    assert active == 10
    assert peak == 10
    gate.set()
    await asyncio.gather(*tasks)
    assert peak <= 10
    assert peak == 10
    assert active == 0
    assert sleeps == []
    assert engine.pending_task_count == 0


def test_constants_and_schedule_failures_are_safe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Timeout/retry constants match the contract; scheduling never raises."""
    assert WEBHOOK_TIMEOUT_SECONDS == 5.0
    assert EMAIL_TIMEOUT_SECONDS == 10.0
    assert TELEGRAM_TIMEOUT_SECONDS == 5.0
    assert MAX_DELIVERY_ATTEMPTS == 3
    assert RETRY_BACKOFF_SECONDS == (0.5, 2.0)
    assert EMAIL_BODY_MAX_LENGTH == 8000
    assert TELEGRAM_TEXT_MAX_LENGTH == 4096
    assert EMAIL_SUBJECT_MAX_LENGTH == 200
    engine, _sleeps = _engine()
    assert engine.webhook_timeout == 5.0
    assert engine.email_timeout == 10.0
    assert engine.telegram_timeout == 5.0
    assert engine.max_attempts == 3
    assert engine.backoff_seconds == (0.5, 2.0)
    assert engine.max_active_units == 10

    # Calling schedule outside a running loop is a safe no-op.
    engine.schedule(_event())
    assert engine.pending_task_count == 0

    class _ExplodingEngine:
        def schedule(self, event: NotificationEvent) -> None:
            del event
            raise RuntimeError("SCHEDULE_SECRET_140")

    class _State:
        notification_delivery = _ExplodingEngine()

    class _App:
        state = _State()

    caplog.set_level(logging.DEBUG)
    schedule_submission_notification(_App(), _event())
    assert "SCHEDULE_SECRET_140" not in caplog.text
    assert "event=notification_schedule_failed" in caplog.text
    schedule_submission_notification(object(), _event())


async def test_settings_load_failure_and_missing_factory_are_safe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Background settings load errors are caught and never leak details."""
    caplog.set_level(logging.DEBUG)

    class _ExplodingFactory:
        def __call__(self) -> Any:
            raise RuntimeError("DB_SECRET_MARKER_140")

    engine, _sleeps = _engine(
        get_session_factory=_ExplodingFactory,
    )
    await engine.run_submission(_event())
    assert "DB_SECRET_MARKER_140" not in caplog.text
    assert "event=notification_settings_load_failed error_type=RuntimeError" in (
        caplog.text
    )
    # Missing factory returns without delivery or raising.
    engine2, _sleeps2 = _engine()
    await engine2.run_submission(_event())


async def test_drain_cancels_stuck_tasks_and_is_bounded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Shutdown drain cancels stuck deliveries promptly and safely."""
    engine, _sleeps = _engine()
    engine.resolver = _public_resolver
    started = asyncio.Event()
    gate = asyncio.Event()

    async def _stuck(_request: WebhookHttpRequest) -> int:
        started.set()
        await gate.wait()
        return 200

    engine.send_webhook_http = _stuck
    task = asyncio.create_task(
        engine.run_unit("webhook", "https://hooks.example.com/x", _event()),
    )
    engine.track_task(task)
    await asyncio.wait_for(started.wait(), timeout=1)
    started_at = time.monotonic()
    await engine.drain(timeout_seconds=0.05)
    assert time.monotonic() - started_at < 1.0
    assert task.cancelled() or task.done()
    assert engine.pending_task_count == 0
    assert "event=notification_shutdown_timeout" not in caplog.text
    # Draining an idle/safe app state is a no-op.
    await delivery.drain_notification_tasks(object(), timeout_seconds=0.01)
