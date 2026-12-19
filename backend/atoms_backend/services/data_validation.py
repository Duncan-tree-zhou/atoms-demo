"""Validation helpers for public website data submissions and stored records.

All validation failure messages are generic and never echo submitted values.
"""

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from atoms_backend.time_utils import parse_iso_utc

COLLECTION_SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
MAX_RAW_BODY_BYTES = 16 * 1024
MAX_DATA_TOP_LEVEL_KEYS = 50
MAX_DATA_DEPTH = 4
MAX_SERIALIZED_DATA_BYTES = 8 * 1024
_STORED_ENVELOPE_KEYS = frozenset({"id", "collection", "submitted_at", "data"})


class DataValidationError(ValueError):
    """A safe validation failure mapped to a contract error response."""

    def __init__(
        self,
        message: str = "The request is invalid.",
        *,
        status_code: int = 400,
        code: str = "invalid_request",
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class StoredRecord:
    """One valid stored record parsed from a JSONL line."""

    id: str
    collection: str
    submitted_at: str
    submitted_at_dt: datetime
    data: dict[str, Any]


def validate_collection_slug(value: str) -> str:
    """Validate a collection slug or raise ``DataValidationError``."""
    if not isinstance(value, str) or not COLLECTION_SLUG_PATTERN.fullmatch(value):
        raise DataValidationError
    return value


def validate_content_type(header: str | None) -> None:
    """Require ``application/json`` with an optional UTF-8 charset parameter."""
    if not isinstance(header, str):
        raise DataValidationError
    parts = header.split(";")
    if not parts or parts[0].strip().lower() != "application/json":
        raise DataValidationError
    seen_charset = False
    for raw_param in parts[1:]:
        param = raw_param.strip()
        if not param:
            continue
        if "=" not in param:
            raise DataValidationError
        name, raw_value = param.split("=", 1)
        if name.strip().lower() != "charset":
            raise DataValidationError
        if seen_charset:
            raise DataValidationError
        seen_charset = True
        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] == '"':
            value = value[1:-1]
        if value.strip().lower() != "utf-8":
            raise DataValidationError


def _has_unpaired_surrogate(value: str) -> bool:
    """Return whether a string contains a lone UTF-16 surrogate code point."""
    return any(0xD800 <= ord(char) <= 0xDFFF for char in value)


def _reject_constant(_value: str) -> Any:
    """Reject JSON NaN/Infinity/-Infinity constants."""
    raise DataValidationError


def _object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject duplicate object keys at every nesting level."""
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DataValidationError
        result[key] = value
    return result


def _check_json_clean(value: Any) -> None:  # noqa: C901
    """Reject non-finite numbers and unpaired surrogates in a JSON value."""
    if isinstance(value, str):
        if _has_unpaired_surrogate(value):
            raise DataValidationError
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or _has_unpaired_surrogate(key):
                raise DataValidationError
            _check_json_clean(item)
        return
    if isinstance(value, list):
        for item in value:
            _check_json_clean(item)
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise DataValidationError
        return
    if value is not None and not isinstance(value, bool | int):
        raise DataValidationError


def _check_depth(value: Any, depth: int) -> None:
    """Enforce the nesting depth limit (top-level object is depth 1)."""
    if isinstance(value, dict):
        if depth > MAX_DATA_DEPTH:
            raise DataValidationError
        for item in value.values():
            if isinstance(item, dict | list):
                _check_depth(item, depth + 1)
        return
    if isinstance(value, list):
        if depth > MAX_DATA_DEPTH:
            raise DataValidationError
        for item in value:
            if isinstance(item, dict | list):
                _check_depth(item, depth + 1)


def compact_json(value: Any) -> str:
    """Serialize a JSON value compactly with ``ensure_ascii=False``."""
    return json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def _parse_strict_json(text: str) -> Any:
    """Parse strict JSON, rejecting duplicates, constants, and bad numbers."""
    try:
        return json.loads(
            text,
            object_pairs_hook=_object_pairs,
            parse_constant=_reject_constant,
        )
    except DataValidationError:
        raise
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError) as exc:
        raise DataValidationError from exc


def parse_data_payload(raw: bytes) -> dict[str, Any]:
    """Validate a public submission body and return the normalized data object."""
    if len(raw) > MAX_RAW_BODY_BYTES:
        raise DataValidationError(
            "The request body is too large.",
            status_code=413,
            code="payload_too_large",
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise DataValidationError from exc
    payload = _parse_strict_json(text)
    if not isinstance(payload, dict):
        raise DataValidationError
    if len(payload) > MAX_DATA_TOP_LEVEL_KEYS:
        raise DataValidationError
    try:
        _check_depth(payload, 1)
        _check_json_clean(payload)
        serialized = compact_json(payload).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise DataValidationError from exc
    if len(serialized) > MAX_SERIALIZED_DATA_BYTES:
        raise DataValidationError
    return payload


def serialize_stored_line(
    *,
    record_id: str,
    collection: str,
    submitted_at: str,
    data: dict[str, Any],
) -> bytes:
    """Serialize one newline-terminated JSONL envelope line as UTF-8 bytes."""
    envelope = {
        "id": record_id,
        "collection": collection,
        "submitted_at": submitted_at,
        "data": data,
    }
    return (compact_json(envelope) + "\n").encode("utf-8")


def parse_stored_record_line(  # noqa: PLR0911
    raw_line: bytes,
    expected_collection: str,
) -> StoredRecord | None:
    """Parse and validate one stored JSONL line, returning None when malformed."""
    try:
        text = raw_line.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text.strip():
        return None
    try:
        payload = _parse_strict_json(text)
    except DataValidationError:
        return None
    if not isinstance(payload, dict):
        return None
    if set(payload.keys()) != _STORED_ENVELOPE_KEYS:
        return None
    try:
        _check_json_clean(payload)
    except DataValidationError:
        return None
    record_id = payload.get("id")
    collection = payload.get("collection")
    submitted_at = payload.get("submitted_at")
    data = payload.get("data")
    if (
        not isinstance(record_id, str)
        or not record_id
        or not isinstance(collection, str)
        or collection != expected_collection
        or not isinstance(submitted_at, str)
        or not isinstance(data, dict)
    ):
        return None
    try:
        submitted_dt = parse_iso_utc(submitted_at)
    except (TypeError, ValueError):
        return None
    return StoredRecord(
        id=record_id,
        collection=collection,
        submitted_at=submitted_at,
        submitted_at_dt=submitted_dt,
        data=data,
    )
