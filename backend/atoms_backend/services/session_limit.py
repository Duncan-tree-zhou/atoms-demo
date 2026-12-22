"""Fixed per-session token limit constants and error classification."""

from atoms_backend.constants import SESSION_TOKEN_LIMIT_MESSAGE
from atoms_backend.errors import ErrorCode

SESSION_TOKEN_LIMIT_CODE = ErrorCode.SESSION_TOKEN_LIMIT_REACHED.value
SESSION_TOKEN_LIMIT_PHRASE_HINTS = (
    SESSION_TOKEN_LIMIT_CODE,
    "session token limit reached",
    SESSION_TOKEN_LIMIT_MESSAGE.lower(),
)


def is_session_token_limit_error(
    *,
    code: str | None = None,
    message: str | None = None,
) -> bool:
    """Return whether a model/turn failure signal means the fixed session cap.

    The fixed error code or exact contract message is carried through the
    internal gateway, Harness child, worker supervisor, and turn coordinator
    even when the upstream SDK wraps the gateway error in a generic status
    string (for example ``HTTP 409``).
    """
    if code is not None and code.strip().lower() == SESSION_TOKEN_LIMIT_CODE:
        return True
    normalized = " ".join((message or "").split()).lower()
    if not normalized:
        return False
    return any(hint in normalized for hint in SESSION_TOKEN_LIMIT_PHRASE_HINTS)
