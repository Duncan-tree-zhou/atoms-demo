"""Constant-time internal token comparison helpers."""

import hmac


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
