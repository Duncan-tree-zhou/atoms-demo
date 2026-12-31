"""Validation, magic-byte inspection, and RFC 9110 Range helpers for media assets."""

from __future__ import annotations

import json
import math
import re
from typing import Any

from atoms_backend.db.models.media_model import MediaAssetKind, MediaVariantName
from atoms_backend.errors import ApiError, ErrorCode
from atoms_backend.services.data_validation import (
    DataValidationError,
    validate_content_type,
)

MAX_IMAGE_BYTES = 15 * 1024 * 1024  # 15 MiB
MAX_VIDEO_BYTES = 100 * 1024 * 1024  # 100 MiB
MAX_IMAGE_PIXELS = 40_000_000  # 40 MP
MAX_VIDEO_DURATION_MS = 300_000  # 5 minutes
MAX_PART_BYTES = 8 * 1024 * 1024  # 8 MiB
DEFAULT_PART_SIZE_BYTES = 4 * 1024 * 1024  # 4 MiB
MAX_UPLOAD_PARTS = 64
UPLOAD_TTL_SECONDS = 3600
SESSION_QUOTA_BYTES = 300 * 1024 * 1024  # 300 MiB
SESSION_MAX_ASSETS = 100

AGENT_PREVIEW_MAX_EDGE = 1024
AGENT_PREVIEW_MAX_BYTES = 150 * 1024  # 150 KiB
IMAGE_WEB_MAX_EDGE = 2560
ANIMATED_IMAGE_MAX_EDGE = 1280
THUMB_MAX_EDGE = 480
VIDEO_POSTER_MAX_EDGE = 1280

MAX_FILENAME_LENGTH = 255
MAX_DISPLAY_NAME_LENGTH = 200
MAX_ALT_TEXT_LENGTH = 500
MAX_TAGS_COUNT = 16
MAX_TAG_LENGTH = 32

ALLOWED_IMAGE_MIMES = frozenset(
    {"image/jpeg", "image/png", "image/webp", "image/gif"},
)
ALLOWED_VIDEO_MIMES = frozenset({"video/mp4"})
ALLOWED_MEDIA_MIMES = ALLOWED_IMAGE_MIMES | ALLOWED_VIDEO_MIMES

IMAGE_VARIANTS_ORDER = (
    MediaVariantName.THUMB,
    MediaVariantName.WEB,
    MediaVariantName.SOURCE,
    MediaVariantName.AGENT_PREVIEW,
)
VIDEO_VARIANTS_ORDER = (
    MediaVariantName.THUMB,
    MediaVariantName.POSTER,
    MediaVariantName.SOURCE,
    MediaVariantName.AGENT_PREVIEW,
)
VARIANT_DISPLAY_ORDER = (
    MediaVariantName.THUMB,
    MediaVariantName.POSTER,
    MediaVariantName.WEB,
    MediaVariantName.SOURCE,
    MediaVariantName.AGENT_PREVIEW,
)

_MIME_SYNTAX_RE = re.compile(
    r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,63}/[a-z0-9][a-z0-9!#$&^_.+-]{0,63}$",
)
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_RANGE_SPEC_RE = re.compile(r"^bytes=([0-9]*)-([0-9]*)$", re.ASCII)
_MAX_JSON_DEPTH = 64

# Recognized MP4 ISO BMFF major/compatible brands (excluding pure MOV 'qt  ').
_MP4_FTYP_BRANDS = frozenset(
    {
        b"isom",
        b"iso2",
        b"iso3",
        b"iso4",
        b"iso5",
        b"iso6",
        b"mp41",
        b"mp42",
        b"avc1",
        b"M4V ",
        b"M4A ",
        b"dash",
        b"msdh",
        b"msix",
        b"f4v ",
    },
)


class RangeNotSatisfiableError(ValueError):
    """Raised when an HTTP Range header is invalid, multi-range, or out of bounds."""


def has_ascii_control_chars(value: str) -> bool:
    """Return True if ``value`` contains any ASCII control char (<0x20 or 0x7F)."""
    return any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value)


def _has_unpaired_surrogate(value: str) -> bool:
    """Return True if ``value`` contains a lone UTF-16 surrogate code point."""
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in value)


def _reject_constant(_value: str) -> Any:
    raise ApiError(400, ErrorCode.INVALID_REQUEST, "Malformed JSON payload.")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Duplicate JSON object keys are not allowed.",
            )
        result[key] = value
    return result


def _validate_json_scalar(value: Any) -> None:
    if isinstance(value, str):
        if _has_unpaired_surrogate(value):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Invalid Unicode string in JSON payload.",
            )
    elif isinstance(value, float) and not math.isfinite(value):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Non-finite numbers are not allowed in JSON.",
        )


def _validate_json_clean(value: Any) -> None:
    """Reject deep nesting, NaN/Infinity floats, and unpaired surrogates iteratively."""
    stack: list[tuple[Any, int]] = [(value, 0)]
    while stack:
        current, depth = stack.pop()
        if depth > _MAX_JSON_DEPTH:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "JSON payload nesting depth exceeds limit.",
            )
        if isinstance(current, dict):
            for key, item in current.items():
                if not isinstance(key, str) or _has_unpaired_surrogate(key):
                    raise ApiError(
                        400,
                        ErrorCode.INVALID_REQUEST,
                        "Invalid JSON key.",
                    )
                stack.append((item, depth + 1))
        elif isinstance(current, list):
            for item in current:
                stack.append((item, depth + 1))
        else:
            _validate_json_scalar(current)


def parse_strict_json_object(
    raw: bytes,
    *,
    content_type: str | None,
    allow_empty: bool = False,
) -> dict[str, Any]:
    """Parse a strict JSON object body (rejecting duplicate keys/NaN/surrogates)."""
    if allow_empty and not raw.strip():
        return {}
    try:
        validate_content_type(content_type)
    except DataValidationError as exc:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Content-Type must be application/json.",
        ) from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Request body must be valid UTF-8 JSON.",
        ) from exc
    try:
        parsed = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except ApiError:
        raise
    except (json.JSONDecodeError, TypeError, ValueError, RecursionError) as exc:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Request body must be valid JSON.",
        ) from exc
    if not isinstance(parsed, dict):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "Request body must be a JSON object.",
        )
    _validate_json_clean(parsed)
    return parsed


def sanitize_original_filename(raw: object) -> str:
    """Extract a safe basename (no separators, null/control chars, 1..255 chars)."""
    if not isinstance(raw, str):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "filename must be a non-empty string.",
        )
    stripped_controls = "".join(ch for ch in raw if ord(ch) >= 0x20 and ord(ch) != 0x7F)
    parts = [part for part in re.split(r"[/\\]+", stripped_controls) if part]
    basename = parts[-1].strip() if parts else ""
    if not basename or basename in {".", ".."} or len(basename) > MAX_FILENAME_LENGTH:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "filename must be a valid basename between 1 and 255 characters.",
        )
    return basename


def derive_display_name(original_filename: str) -> str:
    """Derive a clean default display_name from a sanitized filename stem."""
    stem = (
        original_filename.rsplit(".", 1)[0].strip() if "." in original_filename else ""
    )
    candidate = stem or original_filename.strip()
    if not candidate:
        return "Media asset"
    return candidate[:MAX_DISPLAY_NAME_LENGTH]


def validate_display_name(
    raw: object,
    *,
    allow_null_or_empty: bool,
) -> str | None:
    """Validate display_name (1..200 code points, no ASCII control chars)."""
    if raw is None:
        if allow_null_or_empty:
            return None
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "display_name must be a non-empty string.",
        )
    if not isinstance(raw, str):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "display_name must be a string.",
        )
    if has_ascii_control_chars(raw):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "display_name must not contain control characters.",
        )
    trimmed = raw.strip()
    if not trimmed:
        if allow_null_or_empty:
            return None
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "display_name must be between 1 and 200 characters.",
        )
    if len(trimmed) > MAX_DISPLAY_NAME_LENGTH:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "display_name must be at most 200 characters.",
        )
    return trimmed


def validate_alt_text(raw: object) -> str | None:
    """Validate alt_text (<=500 code points, no control chars; empty -> None)."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "alt_text must be a string or null.",
        )
    if has_ascii_control_chars(raw):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "alt_text must not contain control characters.",
        )
    trimmed = raw.strip()
    if not trimmed:
        return None
    if len(trimmed) > MAX_ALT_TEXT_LENGTH:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "alt_text must be at most 500 characters.",
        )
    return trimmed


def validate_tags(raw: object) -> list[str]:
    """Validate and deduplicate tags (<=16 items before dedup, 1..32 chars each)."""
    if not isinstance(raw, list):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "tags must be an array of strings.",
        )
    if len(raw) > MAX_TAGS_COUNT:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "tags must contain at most 16 items.",
        )
    seen_lower: set[str] = set()
    normalized: list[str] = []
    for item in raw:
        if not isinstance(item, str) or has_ascii_control_chars(item):
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Each tag must be a plain-text string without control characters.",
            )
        collapsed = " ".join(item.strip().split())
        if not collapsed or len(collapsed) > MAX_TAG_LENGTH:
            raise ApiError(
                400,
                ErrorCode.INVALID_REQUEST,
                "Each tag must be between 1 and 32 characters.",
            )
        lowered = collapsed.casefold()
        if lowered not in seen_lower:
            seen_lower.add(lowered)
            normalized.append(collapsed)
    return normalized


def validate_sha256_optional(raw: object, *, field_name: str = "sha256") -> str | None:
    """Validate an optional lowercase 64-hex SHA-256 string."""
    if raw is None:
        return None
    if not isinstance(raw, str) or not _SHA256_RE.fullmatch(raw):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            f"{field_name} must be a 64-character lowercase hex SHA-256 digest.",
        )
    return raw


def validate_declared_mime(raw: object) -> tuple[str, MediaAssetKind]:
    """Validate declared_mime syntax (400) then MVP allowlist (415)."""
    if not isinstance(raw, str):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "declared_mime must be a string.",
        )
    normalized = raw.strip().lower()
    if not _MIME_SYNTAX_RE.fullmatch(normalized):
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "declared_mime must be a valid MIME type without parameters.",
        )
    if normalized in ALLOWED_IMAGE_MIMES:
        return normalized, MediaAssetKind.IMAGE
    if normalized in ALLOWED_VIDEO_MIMES:
        return normalized, MediaAssetKind.VIDEO
    raise ApiError(
        415,
        ErrorCode.UNSUPPORTED_MEDIA_TYPE,
        "Unsupported media type. Allowed types: JPEG, PNG, WebP, GIF, and MP4.",
    )


def validate_positive_size_bytes(raw: object) -> int:
    """Validate declared size_bytes is a positive integer (not a bool)."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ApiError(
            400,
            ErrorCode.INVALID_REQUEST,
            "size_bytes must be a positive integer.",
        )
    return raw


def max_file_size_for_kind(kind: MediaAssetKind) -> int:
    """Return the per-file size cap in bytes for an image or video asset."""
    return MAX_IMAGE_BYTES if kind == MediaAssetKind.IMAGE else MAX_VIDEO_BYTES


def compute_max_parts(
    size_bytes: int, part_size_bytes: int = DEFAULT_PART_SIZE_BYTES
) -> int:
    """Return max_parts: min(64, max(1, ceil(size_bytes / part_size_bytes)))."""
    needed = math.ceil(size_bytes / part_size_bytes)
    return min(MAX_UPLOAD_PARTS, max(1, needed))


def detect_magic_mime(header: bytes) -> str | None:  # noqa: PLR0911
    """Inspect leading file bytes and return canonical MVP MIME, or None."""
    if not header:
        return None
    sample_lstrip = header[:512].lstrip().lower()
    if (
        sample_lstrip.startswith((b"<svg", b"<?xml", b"<!doctype", b"<html"))
        or b"<svg" in sample_lstrip
    ):
        return None
    if len(header) >= 3 and header[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if len(header) >= 8 and header[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if len(header) >= 6 and header[:6] in {b"GIF87a", b"GIF89a"}:
        return "image/gif"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    if _is_mp4_ftyp(header):
        return "video/mp4"
    return None


def _is_mp4_ftyp(header: bytes) -> bool:
    """Return True if the leading ISO BMFF ftyp box advertises an MP4 brand."""
    if len(header) < 12 or header[4:8] != b"ftyp":
        return False
    box_size = int.from_bytes(header[:4], "big")
    if box_size < 12:
        return False
    inspect_end = min(len(header), box_size, 64)
    major = header[8:12]
    if major in _MP4_FTYP_BRANDS:
        return True
    offset = 16
    while offset + 4 <= inspect_end:
        brand = header[offset : offset + 4]
        if brand in _MP4_FTYP_BRANDS:
            return True
        offset += 4
    return False


def is_variant_applicable(kind: MediaAssetKind, variant: MediaVariantName) -> bool:
    """Return whether ``variant`` applies to an image or video asset."""
    if kind == MediaAssetKind.IMAGE:
        return variant in IMAGE_VARIANTS_ORDER
    return variant in VIDEO_VARIANTS_ORDER


def default_variant_for_kind(kind: MediaAssetKind) -> MediaVariantName:
    """Return default variant for GET /content when query param is omitted."""
    return (
        MediaVariantName.WEB
        if kind == MediaAssetKind.IMAGE
        else MediaVariantName.SOURCE
    )


def parse_http_range(header: str, total_size: int) -> tuple[int, int]:
    """Parse a single RFC 9110 byte range against ``total_size``.

    Supports ``bytes=start-end``, open-ended ``bytes=start-``, and suffix
    ``bytes=-suffix``. Multi-range, malformed, or out-of-bounds ranges raise
    :class:`RangeNotSatisfiableError`.
    """
    if total_size <= 0 or not isinstance(header, str):
        raise RangeNotSatisfiableError("Empty or invalid range.")
    trimmed = header.strip()
    if "," in trimmed:
        raise RangeNotSatisfiableError("Multi-range requests are not supported.")
    match = _RANGE_SPEC_RE.fullmatch(trimmed)
    if match is None:
        raise RangeNotSatisfiableError("Invalid Range header syntax.")
    start_str, end_str = match.group(1), match.group(2)
    if not start_str and not end_str:
        raise RangeNotSatisfiableError("Empty byte range.")
    if not start_str:
        suffix = int(end_str)
        if suffix <= 0:
            raise RangeNotSatisfiableError("Suffix length must be positive.")
        start = max(0, total_size - suffix)
        return start, total_size - 1
    start = int(start_str)
    if start >= total_size:
        raise RangeNotSatisfiableError("Range start is beyond end of resource.")
    if not end_str:
        return start, total_size - 1
    end = int(end_str)
    if end < start:
        raise RangeNotSatisfiableError("Range end is before range start.")
    return start, min(end, total_size - 1)
