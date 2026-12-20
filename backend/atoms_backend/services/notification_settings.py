"""Validation, serialization, and persistence for per-session notifications.

All validation failures are generic and never echo submitted values. Platform
SMTP/Telegram credentials are read from settings only when computing channel
availability/delivery and are never persisted, returned, or logged.
"""

import json
import math
import re
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from atoms_backend.db.models.session_model import SessionNotificationSettings
from atoms_backend.settings import settings

WEBHOOK_MAX_ENTRIES = 3
WEBHOOK_URL_MAX_LENGTH = 512
EMAIL_MAX_RECIPIENTS = 3
EMAIL_MAX_LENGTH = 254
TELEGRAM_MAX_CHAT_IDS = 3
EMAIL_UNAVAILABLE_MESSAGE = "Email notifications are not configured on this deployment."
TELEGRAM_UNAVAILABLE_MESSAGE = (
    "Telegram notifications are not configured on this deployment."
)

TELEGRAM_CHAT_ID_PATTERN = re.compile(r"^-?[0-9]{5,20}$")
_EMAIL_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_EMAIL_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
EMAIL_PATTERN = re.compile(
    rf"^{_EMAIL_ATOM}(?:\.{_EMAIL_ATOM})*@{_EMAIL_LABEL}(?:\.{_EMAIL_LABEL})+$",
)


class NotificationSettingsValidationError(ValueError):
    """A safe validation failure mapped to ``400 invalid_request``."""

    def __init__(self, message: str = "The request is invalid.") -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True, slots=True)
class WebhookConfig:
    """One normalized webhook target."""

    url: str
    enabled: bool

    def to_dict(self) -> dict[str, Any]:
        """Return the persisted/API shape of one webhook entry."""
        return {"url": self.url, "enabled": self.enabled}


@dataclass(frozen=True, slots=True)
class EmailConfig:
    """Normalized email notification configuration."""

    enabled: bool
    recipients: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return the persisted/API shape of the email channel."""
        return {"enabled": self.enabled, "recipients": list(self.recipients)}


@dataclass(frozen=True, slots=True)
class TelegramConfig:
    """Normalized Telegram notification configuration."""

    enabled: bool
    chat_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        """Return the persisted/API shape of the Telegram channel."""
        return {"enabled": self.enabled, "chat_ids": list(self.chat_ids)}


@dataclass(frozen=True, slots=True)
class NormalizedNotificationSettings:
    """Validated full replacement payload for a session's notification config."""

    webhooks: tuple[WebhookConfig, ...]
    email: EmailConfig
    telegram: TelegramConfig


def default_notification_settings() -> NormalizedNotificationSettings:
    """Return the contract defaults for a session with no saved settings."""
    return NormalizedNotificationSettings(
        webhooks=(),
        email=EmailConfig(enabled=False, recipients=()),
        telegram=TelegramConfig(enabled=False, chat_ids=()),
    )


def _reject_constant(value: str) -> Any:
    """Reject non-standard JSON NaN/Infinity constants."""
    raise NotificationSettingsValidationError from None


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate JSON object keys at every nesting level."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise NotificationSettingsValidationError
        result[key] = value
    return result


def _has_unpaired_surrogate(value: str) -> bool:
    """Return whether a string contains a lone UTF-16 surrogate code point."""
    return any(0xD800 <= ord(char) <= 0xDFFF for char in value)


def _check_json_clean(value: Any) -> None:
    """Reject unpaired surrogates/non-finite numbers anywhere in a payload.

    Traversal is iterative so valid deeply nested ignored fields can never
    trigger a Python ``RecursionError`` (which would otherwise become a 500).
    """
    stack: list[Any] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, str):
            if _has_unpaired_surrogate(current):
                raise NotificationSettingsValidationError
            continue
        if isinstance(current, dict):
            for key, item in current.items():
                if not isinstance(key, str) or _has_unpaired_surrogate(key):
                    raise NotificationSettingsValidationError
                stack.append(item)
            continue
        if isinstance(current, list):
            stack.extend(current)
            continue
        if isinstance(current, float) and not math.isfinite(current):
            raise NotificationSettingsValidationError


def normalize_webhook_url(value: Any) -> str:
    """Validate/trim one absolute ASCII HTTPS webhook URL without credentials.

    Only printable ASCII URLs are accepted so the raw Host/server_hostname and
    request target are always well-formed and consistent (IDNA/unicode hosts
    and non-ASCII paths/queries are rejected; clients must use punycode/percent
    encoding).
    """
    if not isinstance(value, str):
        raise NotificationSettingsValidationError
    candidate = value.strip()
    if not candidate or len(candidate) > WEBHOOK_URL_MAX_LENGTH:
        raise NotificationSettingsValidationError
    if "\\" in candidate or any(
        ord(char) < 0x20 or ord(char) > 0x7E or char.isspace() for char in candidate
    ):
        raise NotificationSettingsValidationError
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError as exc:
        raise NotificationSettingsValidationError from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or "@" in parsed.netloc
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise NotificationSettingsValidationError
    return candidate


def _validate_webhooks(value: Any) -> tuple[WebhookConfig, ...]:
    """Validate and normalize the required ``webhooks`` list."""
    if not isinstance(value, list) or len(value) > WEBHOOK_MAX_ENTRIES:
        raise NotificationSettingsValidationError
    webhooks: list[WebhookConfig] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise NotificationSettingsValidationError
        if "url" not in item or "enabled" not in item:
            raise NotificationSettingsValidationError
        url = normalize_webhook_url(item["url"])
        enabled = item["enabled"]
        if not isinstance(enabled, bool):
            raise NotificationSettingsValidationError
        if url in seen:
            raise NotificationSettingsValidationError
        seen.add(url)
        webhooks.append(WebhookConfig(url=url, enabled=enabled))
    return tuple(webhooks)


def _validate_email(value: Any) -> EmailConfig:
    """Validate and normalize the required ``email`` object."""
    if not isinstance(value, dict):
        raise NotificationSettingsValidationError
    if "enabled" not in value or "recipients" not in value:
        raise NotificationSettingsValidationError
    enabled = value["enabled"]
    raw_recipients = value["recipients"]
    if not isinstance(enabled, bool) or not isinstance(raw_recipients, list):
        raise NotificationSettingsValidationError
    if len(raw_recipients) > EMAIL_MAX_RECIPIENTS:
        raise NotificationSettingsValidationError
    recipients: list[str] = []
    seen: set[str] = set()
    for raw in raw_recipients:
        if not isinstance(raw, str):
            raise NotificationSettingsValidationError
        recipient = raw.strip()
        if (
            not recipient
            or len(recipient) > EMAIL_MAX_LENGTH
            or not EMAIL_PATTERN.fullmatch(recipient)
        ):
            raise NotificationSettingsValidationError
        key = recipient.lower()
        if key in seen:
            raise NotificationSettingsValidationError
        seen.add(key)
        recipients.append(recipient)
    if enabled and not recipients:
        raise NotificationSettingsValidationError
    return EmailConfig(enabled=enabled, recipients=tuple(recipients))


def _validate_telegram(value: Any) -> TelegramConfig:
    """Validate and normalize the required ``telegram`` object."""
    if not isinstance(value, dict):
        raise NotificationSettingsValidationError
    if "enabled" not in value or "chat_ids" not in value:
        raise NotificationSettingsValidationError
    enabled = value["enabled"]
    raw_chat_ids = value["chat_ids"]
    if not isinstance(enabled, bool) or not isinstance(raw_chat_ids, list):
        raise NotificationSettingsValidationError
    if len(raw_chat_ids) > TELEGRAM_MAX_CHAT_IDS:
        raise NotificationSettingsValidationError
    chat_ids: list[str] = []
    seen: set[str] = set()
    for raw in raw_chat_ids:
        if not isinstance(raw, str) or not TELEGRAM_CHAT_ID_PATTERN.fullmatch(raw):
            raise NotificationSettingsValidationError
        if raw in seen:
            raise NotificationSettingsValidationError
        seen.add(raw)
        chat_ids.append(raw)
    if enabled and not chat_ids:
        raise NotificationSettingsValidationError
    return TelegramConfig(enabled=enabled, chat_ids=tuple(chat_ids))


def parse_notification_settings_payload(raw: bytes) -> NormalizedNotificationSettings:
    """Parse and validate a PUT notifications JSON body strictly."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise NotificationSettingsValidationError from exc
    try:
        payload = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except NotificationSettingsValidationError:
        raise
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError) as exc:
        raise NotificationSettingsValidationError from exc
    if not isinstance(payload, dict):
        raise NotificationSettingsValidationError
    try:
        _check_json_clean(payload)
    except RecursionError as exc:
        raise NotificationSettingsValidationError from exc
    for field_name in ("webhooks", "email", "telegram"):
        if field_name not in payload:
            raise NotificationSettingsValidationError
    return NormalizedNotificationSettings(
        webhooks=_validate_webhooks(payload["webhooks"]),
        email=_validate_email(payload["email"]),
        telegram=_validate_telegram(payload["telegram"]),
    )


def build_channel_availability() -> dict[str, bool]:
    """Compute channel availability from platform config for this request."""
    smtp_host = (settings.smtp_host or "").strip()
    smtp_from = (settings.smtp_from or "").strip()
    telegram_token = (settings.telegram_bot_token or "").strip()
    return {
        "webhook": True,
        "email": bool(smtp_host and smtp_from),
        "telegram": bool(telegram_token),
    }


def unavailable_channel_message(
    config: NormalizedNotificationSettings,
    *,
    availability: dict[str, bool] | None = None,
) -> str | None:
    """Return the deterministic unavailable-channel error message if any.

    Precedence when multiple enabled channels are unavailable is email first,
    then Telegram (matching the contract field order).
    """
    available = (
        availability if availability is not None else build_channel_availability()
    )
    if config.email.enabled and not available["email"]:
        return EMAIL_UNAVAILABLE_MESSAGE
    if config.telegram.enabled and not available["telegram"]:
        return TELEGRAM_UNAVAILABLE_MESSAGE
    return None


def serialize_notification_settings(
    session_id: str | uuid.UUID,
    config: NormalizedNotificationSettings,
) -> dict[str, Any]:
    """Serialize stored settings plus computed availability for API responses."""
    return {
        "session_id": str(session_id),
        "webhooks": [webhook.to_dict() for webhook in config.webhooks],
        "email": config.email.to_dict(),
        "telegram": config.telegram.to_dict(),
        "available": build_channel_availability(),
    }


def _webhook_from_stored(item: Any) -> WebhookConfig | None:
    """Normalize one stored webhook entry, ignoring corrupt entries."""
    if not isinstance(item, dict):
        return None
    url = item.get("url")
    enabled = item.get("enabled")
    if not isinstance(url, str) or not isinstance(enabled, bool):
        return None
    return WebhookConfig(url=url, enabled=enabled)


def _string_list(value: Any, limit: int) -> tuple[str, ...]:
    """Normalize a stored JSON string list defensively."""
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value[:limit] if isinstance(item, str))


def config_from_stored_row(
    row: SessionNotificationSettings,
) -> NormalizedNotificationSettings:
    """Build normalized settings from a persisted database row."""
    raw_webhooks = row.webhooks if isinstance(row.webhooks, list) else []
    webhooks = tuple(
        webhook
        for webhook in (
            _webhook_from_stored(item) for item in raw_webhooks[:WEBHOOK_MAX_ENTRIES]
        )
        if webhook is not None
    )
    return NormalizedNotificationSettings(
        webhooks=webhooks,
        email=EmailConfig(
            enabled=bool(row.email_enabled),
            recipients=_string_list(row.email_recipients, EMAIL_MAX_RECIPIENTS),
        ),
        telegram=TelegramConfig(
            enabled=bool(row.telegram_enabled),
            chat_ids=_string_list(row.telegram_chat_ids, TELEGRAM_MAX_CHAT_IDS),
        ),
    )


async def load_notification_settings(
    db_session: AsyncSession,
    session_id: uuid.UUID,
) -> NormalizedNotificationSettings:
    """Load a session's saved settings or defaults when none are saved."""
    row = await db_session.get(SessionNotificationSettings, session_id)
    if row is None:
        return default_notification_settings()
    return config_from_stored_row(row)


async def replace_notification_settings(
    db_session: AsyncSession,
    session_id: uuid.UUID,
    config: NormalizedNotificationSettings,
) -> None:
    """Atomically upsert the session's full settings row in PostgreSQL."""
    insert_stmt = postgresql.insert(SessionNotificationSettings).values(
        session_id=session_id,
        webhooks=[webhook.to_dict() for webhook in config.webhooks],
        email_enabled=config.email.enabled,
        email_recipients=list(config.email.recipients),
        telegram_enabled=config.telegram.enabled,
        telegram_chat_ids=list(config.telegram.chat_ids),
    )
    statement = insert_stmt.on_conflict_do_update(
        index_elements=[SessionNotificationSettings.session_id],
        set_={
            "webhooks": insert_stmt.excluded.webhooks,
            "email_enabled": insert_stmt.excluded.email_enabled,
            "email_recipients": insert_stmt.excluded.email_recipients,
            "telegram_enabled": insert_stmt.excluded.telegram_enabled,
            "telegram_chat_ids": insert_stmt.excluded.telegram_chat_ids,
        },
    )
    await db_session.execute(statement)
