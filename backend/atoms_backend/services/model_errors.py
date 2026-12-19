"""Safe user-facing mapping for model gateway request-size failures (#93)."""

from typing import Any

MODEL_REQUEST_TOO_LARGE_CODE = "model_error"
MODEL_REQUEST_TOO_LARGE_MESSAGE = (
    "The model request grew too large to process. Please retry or start a new session."
)

_TOO_LARGE_PHRASES = (
    "the request body is too large",
    "request body is too large",
    "payload_too_large",
    "payload too large",
    "request entity too large",
    "content too large",
    "request too large",
    "request is too large",
    "http_413",
    "http 413",
)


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

    Matches HTTP 413 (integer or string), explicit 413/payload error codes, and
    the backend/upstream raw wording. Only used for model-gateway/turn error
    paths; public API 413 envelopes keep their frozen message unchanged.
    """
    if _is_status_413(status):
        return True
    if code:
        lowered_code = code.strip().lower()
        if lowered_code in {"payload_too_large", "http_413", "413"}:
            return True
    normalized = " ".join((message or "").split()).lower()
    return any(phrase in normalized for phrase in _TOO_LARGE_PHRASES)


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
