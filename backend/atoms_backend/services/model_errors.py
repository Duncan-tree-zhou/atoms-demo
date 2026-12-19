"""Safe user-facing mapping for model gateway request-size failures (#93)."""

import re
from typing import Any

MODEL_REQUEST_TOO_LARGE_CODE = "model_error"
MODEL_REQUEST_TOO_LARGE_MESSAGE = (
    "The model request grew too large to process. Please retry or start a new session."
)

# Specific raw gateway wording or explicit HTTP-413 token: safe as a
# phrase-only signal even without an error status/code.
_SPECIFIC_TOO_LARGE_PHRASES = (
    "the request body is too large",
    "request body is too large",
    "http_413",
    "http 413",
)
# Generic English phrases require an explicit 413 status/code, a numeric 413
# token in the message, or model/provider gateway context so unrelated tool or
# agent errors quoting similar words are never reclassified (#93 review P2).
_GENERIC_TOO_LARGE_PHRASES = (
    "payload_too_large",
    "payload too large",
    "request entity too large",
    "content too large",
    "request too large",
    "request is too large",
)
_MODEL_CONTEXT_KEYWORDS = (
    "model",
    "provider",
    "gateway",
    "llm",
    "deepseek",
    "anthropic",
    "upstream",
)
_413_TOKEN = re.compile(r"(?<!\d)413(?!\d)")


def _is_status_413(status: object) -> bool:
    """Return whether an HTTP status value represents 413."""
    if isinstance(status, bool):
        return False
    if isinstance(status, int):
        return status == 413
    if isinstance(status, str):
        return status.strip() == "413"
    return False


def _safe_attribute(obj: object, name: str) -> object | None:
    """Read an attribute defensively from arbitrary SDK exception objects."""
    try:
        return getattr(obj, name, None)
    except Exception:
        return None


def is_model_request_too_large(
    *,
    code: str | None = None,
    message: str | None = None,
    status: object = None,
) -> bool:
    """Return whether a model-path failure means the request body was too big.

    Always matches HTTP 413 status (integer or string) and explicit
    413/payload error codes. Phrase-only matching accepts specific raw gateway
    wording (``The request body is too large.``) or explicit HTTP 413 wording
    by itself; generic phrases such as ``content too large`` additionally
    require a numeric 413 token or model/provider/gateway context. Only used
    for model-gateway/turn error paths; public API 413 envelopes keep their
    frozen message unchanged.
    """
    if _is_status_413(status):
        return True
    if code:
        lowered_code = code.strip().lower()
        if lowered_code in {"payload_too_large", "http_413", "413"}:
            return True
    normalized = " ".join((message or "").split()).lower()
    if any(phrase in normalized for phrase in _SPECIFIC_TOO_LARGE_PHRASES):
        return True
    if not any(phrase in normalized for phrase in _GENERIC_TOO_LARGE_PHRASES):
        return False
    context = f"{code or ''} {normalized}".lower()
    return bool(
        _413_TOKEN.search(normalized)
        or any(keyword in context for keyword in _MODEL_CONTEXT_KEYWORDS)
    )


def normalize_model_failure(
    code: str | None,
    message: str | None,
    *,
    status: object = None,
) -> tuple[str | None, str | None]:
    """Map an oversized model request failure to model_error + friendly text."""
    if not is_model_request_too_large(code=code, message=message, status=status):
        return code, message
    return MODEL_REQUEST_TOO_LARGE_CODE, MODEL_REQUEST_TOO_LARGE_MESSAGE


def exception_is_model_too_large(exc: BaseException) -> bool:
    """Inspect an SDK/runtime exception for oversized model request signals."""
    code = _safe_attribute(exc, "code")
    status: Any = None
    for attribute in ("status_code", "status"):
        candidate = _safe_attribute(exc, attribute)
        if candidate is not None:
            status = candidate
            break
    if status is None:
        response = _safe_attribute(exc, "response")
        if response is not None:
            status = _safe_attribute(response, "status_code")
    return is_model_request_too_large(
        code=code if isinstance(code, str) else None,
        message=str(exc),
        status=status,
    )
