"""Provider-aware token usage normalization, persistence, and API helpers."""

import asyncio
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from atoms_backend.constants import (
    CONFIGURED_MODEL_PROVIDERS,
    SESSION_TOKEN_LIMIT_TOKENS,
)
from atoms_backend.db.models.session_model import Session, SessionUsage
from atoms_backend.db.models.user_model import User
from atoms_backend.time_utils import format_iso_utc, utc_now

logger = logging.getLogger(__name__)

USAGE_SHUTDOWN_DRAIN_TIMEOUT_SECONDS = 5.0
USAGE_SHUTDOWN_CANCEL_GRACE_SECONDS = 1.0

_USAGE_TOKEN_FIELDS = (
    "prompt_tokens",
    "completion_tokens",
    "prompt_cache_hit_tokens",
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


@dataclass(frozen=True, slots=True)
class TokenUsage:
    """Normalized provider-reported token counts for one upstream call."""

    input_tokens: int
    output_tokens: int
    cached_input_tokens: int


def _nonnegative_int(value: object) -> int | None:
    """Return a non-negative integer token count, rejecting bools/floats."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def normalize_usage(usage: object) -> TokenUsage | None:
    """Normalize DeepSeek OpenAI/Anthropic usage shapes to contract counts.

    ``input_tokens`` includes cached input tokens so ``cached_input_tokens`` is
    always a subset of ``input_tokens`` and totals never double count cache.
    Returns ``None`` when the provider payload has no usable usage.
    """
    if not isinstance(usage, Mapping):
        return None
    if "prompt_tokens" in usage or "completion_tokens" in usage:
        return _normalize_openai_usage(usage)
    if "input_tokens" in usage or "output_tokens" in usage:
        return _normalize_anthropic_usage(usage)
    return None


def _normalize_openai_usage(usage: Mapping[str, Any]) -> TokenUsage | None:
    """Normalize OpenAI-compatible prompt/completion/cache usage fields."""
    input_tokens = _nonnegative_int(usage.get("prompt_tokens"))
    output_tokens = _nonnegative_int(usage.get("completion_tokens"))
    if input_tokens is None or output_tokens is None:
        return None
    cached_input_tokens = 0
    if "prompt_cache_hit_tokens" in usage:
        cached = _nonnegative_int(usage.get("prompt_cache_hit_tokens"))
        if cached is None:
            return None
        cached_input_tokens = cached
    else:
        details = usage.get("prompt_tokens_details")
        if isinstance(details, Mapping) and "cached_tokens" in details:
            cached = _nonnegative_int(details.get("cached_tokens"))
            if cached is None:
                return None
            cached_input_tokens = cached
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=min(cached_input_tokens, input_tokens),
    )


def _normalize_anthropic_usage(usage: Mapping[str, Any]) -> TokenUsage | None:
    """Normalize Anthropic-compatible usage fields to total-input semantics.

    Anthropic-compatible ``input_tokens`` excludes cache reads/creations, so
    total input = input + cache_read + cache_creation; cache reads remain the
    cached subset of that total.
    """
    uncached_input = _nonnegative_int(usage.get("input_tokens"))
    output_tokens = _nonnegative_int(usage.get("output_tokens"))
    if uncached_input is None or output_tokens is None:
        return None
    cache_read = 0
    if "cache_read_input_tokens" in usage:
        parsed_read = _nonnegative_int(usage.get("cache_read_input_tokens"))
        if parsed_read is None:
            return None
        cache_read = parsed_read
    cache_creation = 0
    if "cache_creation_input_tokens" in usage:
        parsed_creation = _nonnegative_int(
            usage.get("cache_creation_input_tokens"),
        )
        if parsed_creation is None:
            return None
        cache_creation = parsed_creation
    total_input = uncached_input + cache_read + cache_creation
    return TokenUsage(
        input_tokens=total_input,
        output_tokens=output_tokens,
        cached_input_tokens=min(cache_read, total_input),
    )


def merge_usage_fields(target: dict[str, Any], usage: object) -> None:
    """Merge recognized usage fields from one streamed event into ``target``.

    Provider streaming events may repeat partial/cumulative usage snapshots; we
    keep the latest values per field (never sum across events for one call).
    """
    if not isinstance(usage, Mapping):
        return
    for field in _USAGE_TOKEN_FIELDS:
        if field in usage:
            value = usage.get(field)
            if _nonnegative_int(value) is not None:
                target[field] = value
    details = usage.get("prompt_tokens_details")
    if isinstance(details, Mapping) and "cached_tokens" in details:
        target["prompt_tokens_details"] = {
            "cached_tokens": details.get("cached_tokens"),
        }


def serialize_provider_usage(
    provider: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int,
    request_count: int,
    last_used_at: datetime | None,
) -> dict[str, Any]:
    """Serialize one by_provider usage entry in contract shape."""
    return {
        "provider": provider,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cached_input_tokens": cached_input_tokens,
        "total_tokens": input_tokens + output_tokens,
        "request_count": request_count,
        "last_used_at": (
            format_iso_utc(last_used_at) if last_used_at is not None else None
        ),
    }


def serialize_session_usage(
    session_id: uuid.UUID,
    rows: list[SessionUsage],
    *,
    session_title: str | None = None,
    owner_id: uuid.UUID | None = None,
    owner_username: str | None = None,
    provider_order: tuple[str, ...] = CONFIGURED_MODEL_PROVIDERS,
) -> dict[str, Any]:
    """Serialize one session's usage totals plus ordered by_provider entries."""
    rows_by_provider = {row.provider: row for row in rows}
    ordered_providers = [
        provider for provider in provider_order if provider in rows_by_provider
    ]
    ordered_providers.extend(
        sorted(
            provider for provider in rows_by_provider if provider not in provider_order
        ),
    )
    by_provider = [
        serialize_provider_usage(
            provider,
            input_tokens=rows_by_provider[provider].input_tokens,
            output_tokens=rows_by_provider[provider].output_tokens,
            cached_input_tokens=rows_by_provider[provider].cached_input_tokens,
            request_count=rows_by_provider[provider].request_count,
            last_used_at=rows_by_provider[provider].last_used_at,
        )
        for provider in ordered_providers
    ]
    input_tokens = sum(int(entry["input_tokens"]) for entry in by_provider)
    output_tokens = sum(int(entry["output_tokens"]) for entry in by_provider)
    cached_input_tokens = sum(
        int(entry["cached_input_tokens"]) for entry in by_provider
    )
    request_count = sum(int(entry["request_count"]) for entry in by_provider)
    last_used_values = [
        rows_by_provider[provider].last_used_at
        for provider in ordered_providers
        if rows_by_provider[provider].last_used_at is not None
    ]
    last_used_at = max(last_used_values) if last_used_values else None
    payload: dict[str, Any] = {
        "session_id": str(session_id),
    }
    if session_title is not None:
        payload["session_title"] = session_title
    if owner_id is not None:
        payload["owner_id"] = str(owner_id)
    if owner_username is not None:
        payload["owner_username"] = owner_username
    payload.update(
        {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cached_input_tokens": cached_input_tokens,
            "total_tokens": input_tokens + output_tokens,
            "request_count": request_count,
            "last_used_at": (
                format_iso_utc(last_used_at) if last_used_at is not None else None
            ),
            "by_provider": by_provider,
        },
    )
    return payload


async def get_session_total_tokens(
    db_session: AsyncSession,
    session_id: uuid.UUID,
) -> int:
    """Return recorded cumulative total_tokens summed across all providers.

    Uses the same persisted provider-reported rows exposed by
    ``GET /api/usage/sessions``: per-provider total_tokens is input + output,
    and cached input is a subset of input so it is never double counted.
    """
    result = await db_session.execute(
        sa.select(
            sa.func.coalesce(
                sa.func.sum(SessionUsage.input_tokens + SessionUsage.output_tokens),
                0,
            ),
        ).where(SessionUsage.session_id == session_id),
    )
    return int(result.scalar_one())


async def is_session_token_limit_reached(
    db_session: AsyncSession,
    session_id: uuid.UUID,
) -> bool:
    """Return whether recorded cumulative usage is at or above the fixed cap."""
    total = await get_session_total_tokens(db_session, session_id)
    return total >= SESSION_TOKEN_LIMIT_TOKENS


async def get_user_token_budget(
    db_session: AsyncSession,
    user_id: uuid.UUID,
) -> tuple[int, int | None] | None:
    """Return ``(lifetime_tokens_used, max_total_tokens)`` for one user, or None."""
    row = (
        await db_session.execute(
            sa.select(User.lifetime_tokens_used, User.max_total_tokens).where(
                User.id == user_id,
            ),
        )
    ).one_or_none()
    if row is None:
        return None
    lifetime_used = int(row[0] or 0)
    max_total = int(row[1]) if row[1] is not None else None
    return lifetime_used, max_total


async def get_session_owner_token_budget(
    db_session: AsyncSession,
    session_id: uuid.UUID,
) -> tuple[uuid.UUID, int, int | None] | None:
    """Return ``(owner_id, lifetime_tokens_used, max_total_tokens)`` for a session."""
    row = (
        await db_session.execute(
            sa.select(
                User.id,
                User.lifetime_tokens_used,
                User.max_total_tokens,
            )
            .join(Session, Session.owner_id == User.id)
            .where(Session.id == session_id),
        )
    ).one_or_none()
    if row is None:
        return None
    owner_id: uuid.UUID = row[0]
    lifetime_used = int(row[1] or 0)
    max_total = int(row[2]) if row[2] is not None else None
    return owner_id, lifetime_used, max_total


async def record_usage(
    db_session: AsyncSession,
    *,
    session_id: uuid.UUID,
    provider: str,
    usage: TokenUsage,
) -> None:
    """Atomically increment ``(session_id, provider)`` usage and user lifetime total."""
    insert_stmt = postgresql.insert(SessionUsage).values(
        session_id=session_id,
        provider=provider,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_input_tokens=usage.cached_input_tokens,
        request_count=1,
        last_used_at=utc_now(),
    )
    statement = insert_stmt.on_conflict_do_update(
        index_elements=[SessionUsage.session_id, SessionUsage.provider],
        set_={
            "input_tokens": SessionUsage.input_tokens
            + insert_stmt.excluded.input_tokens,
            "output_tokens": (
                SessionUsage.output_tokens + insert_stmt.excluded.output_tokens
            ),
            "cached_input_tokens": (
                SessionUsage.cached_input_tokens
                + insert_stmt.excluded.cached_input_tokens
            ),
            "request_count": (
                SessionUsage.request_count + insert_stmt.excluded.request_count
            ),
            "last_used_at": sa.func.greatest(
                SessionUsage.last_used_at,
                insert_stmt.excluded.last_used_at,
            ),
        },
    )
    await db_session.execute(statement)
    delta = usage.input_tokens + usage.output_tokens
    if delta > 0:
        owner_subquery = (
            sa.select(Session.owner_id)
            .where(Session.id == session_id)
            .scalar_subquery()
        )
        await db_session.execute(
            sa.update(User)
            .where(User.id == owner_subquery)
            .values(lifetime_tokens_used=User.lifetime_tokens_used + delta),
        )
    await db_session.commit()


async def persist_usage_best_effort(
    session_factory: Callable[[], async_sessionmaker[AsyncSession]],
    *,
    session_id: str,
    provider: str,
    usage: TokenUsage,
) -> None:
    """Persist one usage record, swallowing all failures safely."""
    try:
        parsed_session = uuid.UUID(session_id)
    except (ValueError, AttributeError, TypeError):
        return
    try:
        factory = session_factory()
        async with factory() as db_session:
            await record_usage(
                db_session,
                session_id=parsed_session,
                provider=provider,
                usage=usage,
            )
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(
            "Usage persistence failed: event=usage_persist_failed error_type=%s",
            type(exc).__name__,
        )


def schedule_usage_persistence(
    app: Any,
    *,
    session_id: str,
    provider: str,
    usage: TokenUsage,
) -> None:
    """Schedule best-effort usage persistence without awaiting or raising."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    state = getattr(app, "state", None)
    if state is None:
        return
    factory = getattr(state, "db_session_factory", None)
    if factory is None:
        logger.warning(
            "Usage persistence skipped: event=usage_store_unavailable",
        )
        return
    try:
        task = loop.create_task(
            persist_usage_best_effort(
                lambda: factory,
                session_id=session_id,
                provider=provider,
                usage=usage,
            ),
        )
    except RuntimeError:
        return
    tasks: set[asyncio.Task[None]] | None = getattr(state, "usage_tasks", None)
    if tasks is None:
        tasks = set()
        state.usage_tasks = tasks
    tasks.add(task)
    task.add_done_callback(tasks.discard)


async def drain_usage_tasks(
    app: Any,
    *,
    timeout_seconds: float | None = None,
) -> None:
    """Drain scheduled usage writes with a bounded wait, cancelling leftovers."""
    state = getattr(app, "state", None)
    tasks = list(getattr(state, "usage_tasks", ()) or ())
    if not tasks:
        return
    timeout = (
        USAGE_SHUTDOWN_DRAIN_TIMEOUT_SECONDS
        if timeout_seconds is None
        else timeout_seconds
    )
    done, pending = await asyncio.wait(tasks, timeout=max(0.0, timeout))
    if done:
        await asyncio.gather(*done, return_exceptions=True)
    if not pending:
        return
    for task in pending:
        task.cancel()
    cancelled_done, still_pending = await asyncio.wait(
        pending,
        timeout=max(0.0, USAGE_SHUTDOWN_CANCEL_GRACE_SECONDS),
    )
    if cancelled_done:
        await asyncio.gather(*cancelled_done, return_exceptions=True)
    if still_pending:
        logger.warning(
            "Usage persistence shutdown timed out: event=usage_shutdown_timeout",
        )


async def list_session_usage_rows(
    db_session: AsyncSession,
    sessions: list[Session],
) -> list[dict[str, Any]]:
    """Build the GET /api/usage/sessions session entries in input order."""
    if not sessions:
        return []
    session_ids = [session.id for session in sessions]
    owner_ids = list({session.owner_id for session in sessions})
    owner_rows = await db_session.execute(
        sa.select(User.id, User.username).where(User.id.in_(owner_ids)),
    )
    usernames_by_owner = {row[0]: row[1] for row in owner_rows.fetchall()}
    result = await db_session.execute(
        sa.select(SessionUsage).where(SessionUsage.session_id.in_(session_ids)),
    )
    rows = result.scalars().fetchall()
    rows_by_session: dict[uuid.UUID, list[SessionUsage]] = {}
    for row in rows:
        rows_by_session.setdefault(row.session_id, []).append(row)
    return [
        serialize_session_usage(
            session.id,
            rows_by_session.get(session.id, []),
            session_title=session.title,
            owner_id=session.owner_id,
            owner_username=usernames_by_owner.get(session.owner_id, ""),
        )
        for session in sessions
    ]
