"""In-process best-effort new-submission notification delivery (issue #140).

Delivery is scheduled asynchronously after a successful public submission,
bounded to 10 active delivery units (one per webhook/email recipient), with
isolated failures, per-attempt timeouts, at most 3 attempts, and 0.5 s / 2 s
backoff between attempts. Webhook delivery uses HTTPS only with DNS resolution
validation, address pinning/re-checking (SSRF/DNS-rebinding protection), and
no redirects or proxy environment usage. No record data, recipient address,
webhook URL/query, SMTP credential, subject, or notification body is
ever logged: only sanitized channel/attempt/outcome/status-class summaries.
"""

import asyncio
import contextlib
import inspect
import ipaddress
import logging
import re
import smtplib
import socket
import ssl
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from atoms_backend.db.models.session_model import (
    Session,
    SessionStatus,
)
from atoms_backend.services.data_validation import compact_json
from atoms_backend.services.notification_settings import (
    NormalizedNotificationSettings,
    NotificationSettingsValidationError,
    build_channel_availability,
    load_notification_settings,
    normalize_webhook_url,
)
from atoms_backend.settings import settings

logger = logging.getLogger(__name__)

WEBHOOK_TIMEOUT_SECONDS = 5.0
EMAIL_TIMEOUT_SECONDS = 10.0
MAX_DELIVERY_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = (0.5, 2.0)
MAX_ACTIVE_DELIVERY_UNITS = 10
WEBHOOK_USER_AGENT = "Aether-Notify/1.0"
EMAIL_SUBJECT_MAX_LENGTH = 200
EMAIL_BODY_MAX_LENGTH = 8000
TRUNCATION_MARKER = "\n...[truncated]"
NOTIFICATION_SHUTDOWN_DRAIN_TIMEOUT_SECONDS = 2.0
NOTIFICATION_SHUTDOWN_CANCEL_GRACE_SECONDS = 1.0
_HTTP_STATUS_LINE = re.compile(r"^HTTP/\d(?:\.\d)?\s+(\d{3})(?:\s+.*)?$")
_NETWORK_MAX_HEADER_BYTES = 65536
_DEPRECATED_SPECIAL_USE_IPV4 = ipaddress.IPv4Network("192.88.99.0/24")
_DELETION_STATUSES = frozenset(
    {
        SessionStatus.DELETING,
        SessionStatus.DELETE_READY,
        SessionStatus.DELETE_FAILED,
    },
)


@dataclass(frozen=True, slots=True)
class NotificationEvent:
    """One successfully stored submission eligible for notifications."""

    session_id: str
    session_title: str
    collection: str
    record_id: str
    submitted_at: str
    data: dict[str, Any]


@dataclass(frozen=True, slots=True)
class WebhookHttpRequest:
    """One pinned HTTPS POST attempt request for the injectable transport."""

    pinned_ip: str
    host: str
    port: int
    request_target: str
    headers: tuple[tuple[str, str], ...]
    body: bytes
    timeout: float


@dataclass(frozen=True, slots=True)
class EmailSmtpConfig:
    """SMTP transport configuration read from platform settings."""

    host: str
    port: int
    username: str
    password: str = field(repr=False)
    from_addr: str
    starttls: bool


class WebhookSecurityError(Exception):
    """A safe SSRF/URL validation failure (never includes the URL or IP)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class WebhookProtocolError(Exception):
    """A safe malformed HTTP response error."""


class SmtpDeliveryRefusedError(Exception):
    """The SMTP server refused the recipient/message."""


def _strip_header_controls(value: str) -> str:
    """Strip CR/LF and other control characters from header values."""
    return "".join(
        char
        for char in value
        if char not in "\r\n" and ord(char) >= 0x20 and ord(char) != 0x7F
    )


def truncate_text(value: str, max_length: int) -> str:
    """Truncate text to at most ``max_length`` characters with a marker."""
    if len(value) <= max_length:
        return value
    if max_length <= len(TRUNCATION_MARKER):
        return value[:max_length]
    return value[: max_length - len(TRUNCATION_MARKER)] + TRUNCATION_MARKER


def _format_field_value(value: Any) -> str:
    """Format one submitted data value for plain-text notifications."""
    if isinstance(value, str):
        return value
    return compact_json(value)


def build_notification_text(event: NotificationEvent, *, max_length: int) -> str:
    """Build the plain-text notification body shared by email delivery."""
    lines = [
        "New form submission",
        f"Session: {event.session_title}",
        f"Collection: {event.collection}",
        f"Submitted at: {event.submitted_at}",
        f"Record ID: {event.record_id}",
        "",
        "Fields:",
    ]
    for key, value in event.data.items():
        lines.append(f"{key}: {_format_field_value(value)}")
    return truncate_text("\n".join(lines), max_length)


def build_email_subject(event: NotificationEvent) -> str:
    """Build the contract email subject with CR/LF stripped and length capped."""
    title = _strip_header_controls(event.session_title)
    collection = _strip_header_controls(event.collection)
    subject = f"[Aether] New submission: {title} ({collection})"
    return subject[:EMAIL_SUBJECT_MAX_LENGTH]


def build_email_message(
    event: NotificationEvent,
    recipient: str,
    config: EmailSmtpConfig,
) -> EmailMessage:
    """Build one plain-text email message for a single recipient."""
    message = EmailMessage()
    message["From"] = config.from_addr
    message["To"] = recipient
    message["Subject"] = build_email_subject(event)
    body = build_notification_text(
        event,
        max_length=EMAIL_BODY_MAX_LENGTH - 1,
    )
    message.set_content(body, subtype="plain", charset="utf-8")
    return message


def build_webhook_payload(event: NotificationEvent) -> bytes:
    """Build the exact compact JSON webhook payload bytes."""
    payload = {
        "event": "data.submitted",
        "session_id": event.session_id,
        "session_title": event.session_title,
        "collection": event.collection,
        "record": {
            "id": event.record_id,
            "collection": event.collection,
            "submitted_at": event.submitted_at,
            "data": event.data,
        },
    }
    return compact_json(payload).encode("utf-8")


def is_public_ip(address: str) -> bool:
    """Return whether a resolved address is a public unicast address."""
    if "%" in address:
        return False
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.is_site_local:
        return False
    if (
        isinstance(parsed, ipaddress.IPv4Address)
        and parsed in _DEPRECATED_SPECIAL_USE_IPV4
    ):
        return False
    if not parsed.is_global:
        return False
    return not (
        parsed.is_private
        or parsed.is_loopback
        or parsed.is_link_local
        or parsed.is_multicast
        or parsed.is_reserved
        or parsed.is_unspecified
    )


async def _default_resolve_host(host: str) -> list[str]:
    """Resolve a hostname to addresses using the running event loop."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4]
        if isinstance(sockaddr, tuple) and sockaddr:
            addresses.append(str(sockaddr[0]))
    return addresses


def _format_host_header(host: str, port: int, *, explicit_port: bool) -> str:
    """Build the Host header preserving the original host and non-443 port."""
    display_host = f"[{host}]" if ":" in host else host
    if explicit_port and port != 443:
        return f"{display_host}:{port}"
    return display_host


async def _read_http_status(reader: asyncio.StreamReader) -> int:
    """Read and parse an HTTP response status line, consuming headers."""
    for _ in range(5):
        status_line = await reader.readline()
        if not status_line or len(status_line) > _NETWORK_MAX_HEADER_BYTES:
            raise WebhookProtocolError("invalid_response")
        decoded = status_line.decode("latin-1").strip()
        match = _HTTP_STATUS_LINE.fullmatch(decoded)
        if match is None:
            raise WebhookProtocolError("invalid_response")
        status = int(match.group(1))
        header_bytes = 0
        while True:
            line = await reader.readline()
            if not line:
                break
            header_bytes += len(line)
            if header_bytes > _NETWORK_MAX_HEADER_BYTES:
                raise WebhookProtocolError("invalid_response")
            if line in (b"\r\n", b"\n"):
                break
        if 100 <= status < 200:
            continue
        return status
    raise WebhookProtocolError("invalid_response")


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


def _email_config_from_settings() -> EmailSmtpConfig:
    """Build the current platform SMTP config (never logged)."""
    return EmailSmtpConfig(
        host=settings.smtp_host.strip(),
        port=settings.smtp_port,
        username=settings.smtp_username,
        password=settings.smtp_password,
        from_addr=settings.smtp_from.strip(),
        starttls=settings.smtp_starttls,
    )


def build_delivery_units(
    config: NormalizedNotificationSettings,
) -> list[tuple[str, str]]:
    """Build independent (channel, target) delivery units for enabled channels."""
    availability = build_channel_availability()
    units: list[tuple[str, str]] = []
    for webhook in config.webhooks:
        if webhook.enabled:
            units.append(("webhook", webhook.url))
    if config.email.enabled and config.email.recipients and availability["email"]:
        units.extend(("email", recipient) for recipient in config.email.recipients)
    return units


class NotificationDeliveryEngine:
    """Bounded in-process async notification delivery with injectable I/O."""

    def __init__(
        self,
        *,
        get_session_factory: (
            Callable[[], async_sessionmaker[AsyncSession]] | None
        ) = None,
        max_active_units: int = MAX_ACTIVE_DELIVERY_UNITS,
        max_attempts: int = MAX_DELIVERY_ATTEMPTS,
        backoff_seconds: tuple[float, ...] = RETRY_BACKOFF_SECONDS,
        webhook_timeout: float = WEBHOOK_TIMEOUT_SECONDS,
        email_timeout: float = EMAIL_TIMEOUT_SECONDS,
        sleep: Callable[[float], Awaitable[Any]] | None = None,
    ) -> None:
        self.get_session_factory = get_session_factory
        self.max_active_units = max_active_units
        self.max_attempts = max_attempts
        self.backoff_seconds = backoff_seconds
        self.webhook_timeout = webhook_timeout
        self.email_timeout = email_timeout
        if sleep is None:

            async def _default_sleep(delay: float) -> None:
                await asyncio.sleep(delay)

            sleep = _default_sleep
        self.sleep = sleep
        # Injectable I/O for tests (None uses production defaults).
        self.resolver: Callable[[str], Any] | None = None
        self.send_webhook_http: (
            Callable[[WebhookHttpRequest], Awaitable[int]] | None
        ) = None
        self.smtp_send: (
            Callable[[EmailMessage, EmailSmtpConfig, float], Awaitable[None]] | None
        ) = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._semaphore: asyncio.Semaphore | None = None
        self._semaphore_loop: asyncio.AbstractEventLoop | None = None

    def get_semaphore(self) -> asyncio.Semaphore:
        """Return the concurrency semaphore for the current running loop."""
        loop = asyncio.get_running_loop()
        if self._semaphore is None or self._semaphore_loop is not loop:
            self._semaphore = asyncio.Semaphore(self.max_active_units)
            self._semaphore_loop = loop
        return self._semaphore

    @property
    def pending_task_count(self) -> int:
        """Return the number of tracked tasks that have not finished."""
        return len(self._tasks)

    def track_task(self, task: asyncio.Task[Any]) -> None:
        """Track a background task until completion."""
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def schedule(self, event: NotificationEvent) -> None:
        """Schedule submission notifications without awaiting any work."""
        try:
            loop = asyncio.get_running_loop()
            task = loop.create_task(self.run_submission(event))
        except Exception as exc:
            logger.warning(
                "Notification scheduling failed: "
                "event=notification_schedule_failed error_type=%s",
                type(exc).__name__,
            )
            return
        self.track_task(task)

    def _log_attempt(
        self,
        *,
        channel: str,
        attempt: int,
        outcome: str,
        status_class: str = "none",
    ) -> None:
        """Emit a sanitized delivery-attempt summary (no URLs/data/PII)."""
        logger.info(
            "Notification delivery attempt: channel=%s attempt=%d outcome=%s "
            "status_class=%s",
            channel,
            attempt,
            outcome,
            status_class,
        )

    async def load_snapshot(
        self,
        session_id: str,
    ) -> NormalizedNotificationSettings | None:
        """Load notification settings for one submission in a fresh DB session."""
        parsed = uuid.UUID(session_id)
        factory = self.get_session_factory() if self.get_session_factory else None
        if factory is None:
            return None
        async with factory() as db:
            session = await db.get(Session, parsed)
            if session is None or session.status in _DELETION_STATUSES:
                return None
            return await load_notification_settings(db, parsed)

    async def run_submission(self, event: NotificationEvent) -> None:
        """Load settings, fan out independent units, and await them safely."""
        try:
            config = await self.load_snapshot(event.session_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Notification settings load failed: "
                "event=notification_settings_load_failed error_type=%s",
                type(exc).__name__,
            )
            return
        if config is None:
            return
        units = build_delivery_units(config)
        if not units:
            return
        loop = asyncio.get_running_loop()
        child_tasks: list[asyncio.Task[Any]] = []
        for channel, target in units:
            try:
                child = loop.create_task(self.run_unit(channel, target, event))
            except Exception as exc:
                logger.warning(
                    "Notification unit scheduling failed: "
                    "event=notification_unit_schedule_failed channel=%s "
                    "error_type=%s",
                    channel,
                    type(exc).__name__,
                )
                continue
            self.track_task(child)
            child_tasks.append(child)
        if child_tasks:
            await asyncio.gather(*child_tasks, return_exceptions=True)

    async def run_unit(
        self,
        channel: str,
        target: str,
        event: NotificationEvent,
    ) -> None:
        """Run one delivery unit under the global concurrency semaphore."""
        try:
            async with self.get_semaphore():
                if channel == "webhook":
                    await self.deliver_webhook(event, target)
                elif channel == "email":
                    await self.deliver_email(event, target)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Notification delivery unit failed: "
                "event=notification_unit_failed channel=%s error_type=%s",
                channel,
                type(exc).__name__,
            )

    async def _sleep_before_retry(self, attempt: int) -> None:
        """Wait the configured backoff before the next attempt."""
        index = attempt - 1
        if index < len(self.backoff_seconds):
            await self.sleep(self.backoff_seconds[index])

    async def resolve_and_validate(self, host: str) -> tuple[str, ...]:
        """Resolve a host and require every address to be public."""
        resolver = self.resolver or _default_resolve_host
        try:
            resolved = resolver(host)
            if inspect.isawaitable(resolved):
                resolved = await resolved
        except Exception as exc:
            raise WebhookSecurityError("dns_error") from exc
        if not isinstance(resolved, list | tuple) or not resolved:
            raise WebhookSecurityError("dns_error")
        addresses: list[str] = []
        for item in resolved:
            if not isinstance(item, str) or not is_public_ip(item):
                raise WebhookSecurityError("unsafe_address")
            if item not in addresses:
                addresses.append(item)
        if not addresses:
            raise WebhookSecurityError("dns_error")
        return tuple(addresses)

    async def webhook_http_attempt(
        self,
        url: str,
        body: bytes,
    ) -> int:
        """Resolve, re-check, pin, and POST one webhook attempt."""
        try:
            candidate = normalize_webhook_url(url)
        except NotificationSettingsValidationError as exc:
            raise WebhookSecurityError("invalid_url") from exc
        parsed = urlsplit(candidate)
        host = parsed.hostname
        if host is None:
            raise WebhookSecurityError("invalid_url")
        port = parsed.port or 443
        request_target = parsed.path or "/"
        if parsed.query:
            request_target = f"{request_target}?{parsed.query}"
        first = await self.resolve_and_validate(host)
        second = await self.resolve_and_validate(host)
        if set(first) != set(second):
            raise WebhookSecurityError("dns_changed")
        headers = (
            (
                "Host",
                _format_host_header(
                    host,
                    port,
                    explicit_port=parsed.port is not None,
                ),
            ),
            ("Content-Type", "application/json"),
            ("User-Agent", WEBHOOK_USER_AGENT),
        )
        request = WebhookHttpRequest(
            pinned_ip=first[0],
            host=host,
            port=port,
            request_target=request_target,
            headers=headers,
            body=body,
            timeout=self.webhook_timeout,
        )
        sender = (
            self.send_webhook_http
            if self.send_webhook_http is not None
            else self.default_send_webhook_http
        )
        return await sender(request)

    async def default_send_webhook_http(self, request: WebhookHttpRequest) -> int:
        """Connect to the pinned IP with SNI/Host set to the validated host."""
        context = ssl.create_default_context()
        writer: asyncio.StreamWriter | None = None

        async def _send() -> int:
            nonlocal writer
            _reader, writer = await asyncio.open_connection(
                request.pinned_ip,
                request.port,
                ssl=context,
                server_hostname=request.host,
            )
            try:
                header_lines = [f"POST {request.request_target} HTTP/1.1"]
                for name, value in request.headers:
                    header_lines.append(f"{name}: {value}")
                header_lines.append(f"Content-Length: {len(request.body)}")
                header_lines.append("Connection: close")
                head = ("\r\n".join(header_lines) + "\r\n\r\n").encode("latin-1")
                writer.write(head + request.body)
                await writer.drain()
                return await _read_http_status(_reader)
            finally:
                if writer is not None:
                    with contextlib.suppress(Exception):
                        writer.close()
                        await writer.wait_closed()

        return await asyncio.wait_for(_send(), timeout=request.timeout)

    async def deliver_webhook(self, event: NotificationEvent, url: str) -> None:
        """Deliver one webhook target with retries/backoff and safe logging."""
        body = build_webhook_payload(event)
        for attempt in range(1, self.max_attempts + 1):
            status_class = "none"
            try:
                status = await asyncio.wait_for(
                    self.webhook_http_attempt(url, body),
                    timeout=self.webhook_timeout,
                )
                status_class = f"{status // 100}xx"
                if 200 <= status < 300:
                    self._log_attempt(
                        channel="webhook",
                        attempt=attempt,
                        outcome="success",
                        status_class=status_class,
                    )
                    return
                outcome = "http_non_2xx"
            except TimeoutError:
                outcome = "timeout"
            except WebhookSecurityError as exc:
                outcome = f"blocked_{exc.reason}"
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                outcome = (
                    "network_error"
                    if isinstance(
                        exc,
                        WebhookProtocolError,
                    )
                    else "error"
                )
            self._log_attempt(
                channel="webhook",
                attempt=attempt,
                outcome=outcome,
                status_class=status_class,
            )
            if attempt < self.max_attempts:
                await self._sleep_before_retry(attempt)
        return

    async def deliver_email(self, event: NotificationEvent, recipient: str) -> None:
        """Send one plain-text email per recipient with isolated retries."""
        config = _email_config_from_settings()
        if not config.host.strip() or not config.from_addr:
            return
        message = build_email_message(event, recipient, config)
        for attempt in range(1, self.max_attempts + 1):
            try:
                await asyncio.wait_for(
                    self.smtp_send_message(message, config),
                    timeout=self.email_timeout,
                )
                self._log_attempt(
                    channel="email",
                    attempt=attempt,
                    outcome="success",
                )
                return
            except TimeoutError:
                outcome = "timeout"
            except SmtpDeliveryRefusedError:
                outcome = "refused"
            except asyncio.CancelledError:
                raise
            except Exception:
                outcome = "error"
            self._log_attempt(
                channel="email",
                attempt=attempt,
                outcome=outcome,
            )
            if attempt < self.max_attempts:
                await self._sleep_before_retry(attempt)
        return

    async def smtp_send_message(
        self,
        message: EmailMessage,
        config: EmailSmtpConfig,
    ) -> None:
        """Run one SMTP attempt using the injectable sender or thread offload."""
        sender = (
            self.smtp_send if self.smtp_send is not None else self.default_smtp_send
        )
        await sender(message, config, self.email_timeout)

    async def default_smtp_send(
        self,
        message: EmailMessage,
        config: EmailSmtpConfig,
        timeout: float,
    ) -> None:
        """Send email in a worker thread so the event loop never blocks."""
        await asyncio.to_thread(smtp_send_blocking, message, config, timeout)

    async def drain(self, *, timeout_seconds: float | None = None) -> None:
        """Drain tracked work with a bounded wait, cancelling leftovers."""
        timeout = (
            NOTIFICATION_SHUTDOWN_DRAIN_TIMEOUT_SECONDS
            if timeout_seconds is None
            else timeout_seconds
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        while True:
            tasks = [task for task in list(self._tasks) if not task.done()]
            if not tasks:
                return
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            done, _pending = await asyncio.wait(tasks, timeout=remaining)
            if done:
                await asyncio.gather(*done, return_exceptions=True)
        remaining_tasks = [task for task in list(self._tasks) if not task.done()]
        for task in remaining_tasks:
            task.cancel()
        if not remaining_tasks:
            return
        done, pending = await asyncio.wait(
            remaining_tasks,
            timeout=max(0.0, NOTIFICATION_SHUTDOWN_CANCEL_GRACE_SECONDS),
        )
        if done:
            await asyncio.gather(*done, return_exceptions=True)
        if pending:
            logger.warning(
                "Notification delivery shutdown timed out: "
                "event=notification_shutdown_timeout",
            )
        self._tasks.clear()


def schedule_submission_notification(app: Any, event: NotificationEvent) -> None:
    """Schedule best-effort delivery for one successful submission."""
    try:
        state = getattr(app, "state", None)
        engine = getattr(state, "notification_delivery", None)
        if engine is None:
            return
        engine.schedule(event)
    except Exception as exc:
        logger.warning(
            "Notification scheduling failed: "
            "event=notification_schedule_failed error_type=%s",
            type(exc).__name__,
        )


async def drain_notification_tasks(
    app: Any,
    *,
    timeout_seconds: float | None = None,
) -> None:
    """Best-effort drain of all pending notification delivery tasks."""
    try:
        state = getattr(app, "state", None)
        engine = getattr(state, "notification_delivery", None)
        if engine is None:
            return
        await engine.drain(timeout_seconds=timeout_seconds)
    except Exception as exc:
        logger.warning(
            "Notification delivery drain failed: "
            "event=notification_drain_failed error_type=%s",
            type(exc).__name__,
        )


__all__ = [
    "EMAIL_BODY_MAX_LENGTH",
    "EMAIL_SUBJECT_MAX_LENGTH",
    "EMAIL_TIMEOUT_SECONDS",
    "MAX_ACTIVE_DELIVERY_UNITS",
    "MAX_DELIVERY_ATTEMPTS",
    "RETRY_BACKOFF_SECONDS",
    "WEBHOOK_TIMEOUT_SECONDS",
    "NotificationDeliveryEngine",
    "NotificationEvent",
    "build_delivery_units",
    "build_email_message",
    "build_email_subject",
    "build_notification_text",
    "build_webhook_payload",
    "drain_notification_tasks",
    "is_public_ip",
    "schedule_submission_notification",
    "truncate_text",
]
