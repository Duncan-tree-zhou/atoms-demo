"""Constant-time internal token comparison helpers."""

import hmac
from collections.abc import Iterable


def extract_internal_token_from_headers(
    headers: Iterable[tuple[str, str]],
) -> str | None:
    """Extract the worker token from supported internal auth headers.

    Precedence matches the gateway dependency: ``x-api-key``,
    ``x-internal-token``, then ``Authorization: Bearer <token>``. Only header
    names/values needed for authentication are inspected, and tokens are never
    logged.
    """
    values: dict[str, str] = {}
    for name, value in headers:
        lowered = name.lower()
        if (
            lowered in {"x-api-key", "x-internal-token", "authorization"}
            and lowered not in values
        ):
            values[lowered] = value
    for header in ("x-api-key", "x-internal-token"):
        header_value = values.get(header)
        if header_value:
            return header_value.strip()
    authorization = values.get("authorization")
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def tokens_match(provided: str | None, expected: str) -> bool:
    """Compare internal tokens in constant time, safely rejecting non-ASCII."""
    if not expected or provided is None:
        return False
    try:
        provided_bytes = provided.encode("utf-8")
        expected_bytes = expected.encode("utf-8")
    except (UnicodeEncodeError, AttributeError):
        return False
    return hmac.compare_digest(provided_bytes, expected_bytes)
