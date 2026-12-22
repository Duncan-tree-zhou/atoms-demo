"""Fixed per-session token limit helpers, classification, and gateway accounting."""

import asyncio
from dataclasses import dataclass, field

from atoms_backend.constants import SESSION_TOKEN_LIMIT_MESSAGE
from atoms_backend.errors import ErrorCode

SESSION_TOKEN_LIMIT_CODE = ErrorCode.SESSION_TOKEN_LIMIT_REACHED.value


def is_session_token_limit_error(
    *,
    code: str | None = None,
    message: str | None = None,
) -> bool:
    """Return whether a model/turn failure signal means the fixed session cap.

    Only the exact contract error code or the exact contract message (or the
    exact code token embedded in a wrapped error payload/message) is matched;
    generic phrases such as "session token limit reached" are intentionally not
    reclassified so unrelated agent/model errors keep their original code and
    message.
    """
    if code is not None and code.strip().lower() == SESSION_TOKEN_LIMIT_CODE:
        return True
    normalized = " ".join((message or "").split()).lower()
    if not normalized:
        return False
    return (
        SESSION_TOKEN_LIMIT_MESSAGE.lower() in normalized
        or SESSION_TOKEN_LIMIT_CODE in normalized
    )


@dataclass(slots=True)
class SessionGatewayLimiter:
    """Process-local per-session gateway serialization + pending usage floor.

    The backend API runs as a single process (``workers_count=1``; the turn
    coordinator is also in-memory), so one asyncio lock per session serializes
    session-attributed upstream model calls. ``_reported_totals`` keeps the
    highest cumulative usage this process has accounted for from
    provider-reported completed calls, so a delayed or failed best-effort
    usage write cannot let the next upstream call pass the fixed cap check and
    cannot silently undercount inside this process lifetime.
    """

    _locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    _reported_totals: dict[str, int] = field(default_factory=dict)

    def lock_for(self, session_id: str) -> asyncio.Lock:
        """Return the per-session in-process serialization lock."""
        lock = self._locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[session_id] = lock
        return lock

    def effective_total(self, session_id: str, recorded_total: int) -> int:
        """Return max of persisted usage and the in-process accounted floor."""
        return max(recorded_total, self._reported_totals.get(session_id, 0))

    def account_provider_usage(
        self,
        session_id: str,
        base_total: int,
        tokens: int,
    ) -> None:
        """Raise the conservative in-process usage floor for one completed call."""
        if tokens <= 0:
            return
        prior = self._reported_totals.get(session_id, 0)
        self._reported_totals[session_id] = max(prior, base_total + tokens)
