"""UTC timestamp helpers for API and persistence layers."""

from datetime import UTC, datetime, timedelta


def utc_now() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def format_iso_utc(value: datetime) -> str:
    """Format a datetime as an ISO 8601 UTC string with a trailing ``Z``."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return (
        value.astimezone(UTC)
        .isoformat(timespec="microseconds")
        .replace(
            "+00:00",
            "Z",
        )
    )


def parse_iso_utc(value: str) -> datetime:
    """Parse an ISO 8601 UTC timestamp string into an aware UTC datetime."""
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    parsed = datetime.fromisoformat(candidate)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def next_after(
    previous: datetime | None,
    candidate: datetime | None = None,
) -> datetime:
    """Return a UTC timestamp strictly newer than ``previous`` when provided."""
    now = candidate if candidate is not None else utc_now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    now = now.astimezone(UTC)
    if previous is None:
        return now
    previous_utc = (
        previous if previous.tzinfo is not None else previous.replace(tzinfo=UTC)
    )
    previous_utc = previous_utc.astimezone(UTC)
    if now <= previous_utc:
        return previous_utc + timedelta(microseconds=1)
    return now
