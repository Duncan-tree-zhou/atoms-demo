"""Validation and normalization rules for custom published-site route names."""

import re

from atoms_backend.constants import MAX_ROUTE_NAME_LENGTH, MAX_ROUTE_NAMES

ROUTE_NAME_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
UUID_ROUTE_NAME_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
)
CANONICAL_SESSION_ID_PATTERN = UUID_ROUTE_NAME_PATTERN
_ASCII_LOWER_TABLE = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "abcdefghijklmnopqrstuvwxyz",
)
# Match the frontend JS String.prototype.trim() whitespace set (ECMAScript
# WhiteSpace + LineTerminator) so client/server normalization rejects and
# accepts the same padded route names. Notably this trims NBSP/U+3000/BOM but
# not U+0085 NEL or C0 separators that Python's str.strip() would trim.
JS_TRIM_WHITESPACE = (
    "\t\n\v\f\r \u00a0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)


class RouteNameValidationError(ValueError):
    """A field-level route-name validation failure for 400 invalid_request."""


def normalize_route_name(value: str) -> str:
    """Trim JS-compatible whitespace and ASCII-lowercase a route name."""
    return value.strip(JS_TRIM_WHITESPACE).translate(_ASCII_LOWER_TABLE)


def is_uuid_format_name(value: str) -> bool:
    """Return whether a value has the reserved 8-4-4-4-12 hex UUID format."""
    return UUID_ROUTE_NAME_PATTERN.fullmatch(value) is not None


def is_canonical_session_id(value: str) -> bool:
    """Return whether a value is a canonical lowercase UUID string."""
    return CANONICAL_SESSION_ID_PATTERN.fullmatch(value) is not None


def is_route_name_style(value: str) -> bool:
    """Return whether a filesystem entry name is a valid non-UUID route name."""
    return ROUTE_NAME_PATTERN.fullmatch(value) is not None and not is_uuid_format_name(
        value
    )


def validate_route_names(raw: object) -> list[str]:
    """Validate a submitted route_names array and return normalized names."""
    if not isinstance(raw, list):
        raise RouteNameValidationError("route_names must be an array.")
    if len(raw) > MAX_ROUTE_NAMES:
        item_label = "item" if MAX_ROUTE_NAMES == 1 else "items"
        raise RouteNameValidationError(
            f"route_names must contain at most {MAX_ROUTE_NAMES} {item_label}.",
        )
    names: list[str] = []
    for index, item in enumerate(raw):
        field_name = f"route_names[{index}]"
        if not isinstance(item, str):
            raise RouteNameValidationError(f"{field_name} must be a string.")
        normalized = normalize_route_name(item)
        if not normalized:
            raise RouteNameValidationError(f"{field_name} must not be empty.")
        if len(normalized) > MAX_ROUTE_NAME_LENGTH:
            raise RouteNameValidationError(
                f"{field_name} must be at most {MAX_ROUTE_NAME_LENGTH} characters.",
            )
        if is_uuid_format_name(normalized):
            raise RouteNameValidationError(
                f"{field_name} must not be a UUID.",
            )
        if ROUTE_NAME_PATTERN.fullmatch(normalized) is None:
            raise RouteNameValidationError(
                f"{field_name} must contain only ASCII letters, digits, and "
                "hyphens and start and end with a letter or digit.",
            )
        names.append(normalized)
    return names
