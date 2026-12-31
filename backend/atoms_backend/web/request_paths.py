"""Path classification helpers shared by auth middleware and error handlers."""

import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import unquote

_Scope = Mapping[str, Any]

_SESSION_ID_PATTERN = re.compile(r"^/api/sessions/[^/]+/data$")
_PUBLIC_DATA_PATTERN = re.compile(
    r"^/api/public/sessions/[^/]+/data/[^/]+$",
)
_USAGE_SESSIONS_PATTERN = re.compile(r"^/api/usage/sessions$")
_SESSION_CONFIG_PATTERN = re.compile(r"^/api/sessions/[^/]+/config$")
_SESSION_SHARE_PATTERN = re.compile(r"^/api/sessions/[^/]+/share(?:/qr)?$")
_SESSION_NOTIFICATIONS_PATTERN = re.compile(
    r"^/api/sessions/[^/]+/notifications$",
)
_SESSION_DATA_STATS_PATTERN = re.compile(
    r"^/api/sessions/[^/]+/data/stats$",
)
_SESSION_DATA_EXPORT_PATTERN = re.compile(
    r"^/api/sessions/[^/]+/data/export\.csv$",
)
_SESSION_MEDIA_ASSETS_PATTERN = re.compile(
    r"^/api/sessions/[^/]+/assets(?:/.*)?$",
)
_SESSION_MEDIA_UPLOAD_PART_PATTERN = re.compile(
    r"^/api/sessions/[^/]+/assets/uploads/[^/]+/parts/[^/]+$",
)


def normalize_path_for_auth(path: str) -> str:
    """Collapse slashes and resolve dot segments for security decisions."""
    candidate = path if path.startswith("/") else f"/{path}"
    segments: list[str] = []
    for segment in candidate.split("/"):
        if segment in {"", "."}:
            continue
        if segment == "..":
            if segments:
                segments.pop()
            continue
        segments.append(segment)
    return "/" + "/".join(segments)


def is_canonical_path(path: str) -> bool:
    """Return whether path is exact, normalized, and free of encoded tricks."""
    if not isinstance(path, str) or not path.startswith("/"):
        return False
    if path != "/" and path.endswith("/"):
        return False
    if "//" in path or "\\" in path or "%" in path:
        return False
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in path):
        return False
    return normalize_path_for_auth(path) == path


def strip_root_path(path: str, root_path: str) -> str:
    """Resolve the route-relative path using Starlette's root_path semantics."""
    if not root_path or not path.startswith(root_path):
        return path
    if path == root_path:
        return ""
    if path[len(root_path)] == "/":
        return path[len(root_path) :]
    return path


def _root_path(scope: _Scope) -> str:
    root_path = scope.get("root_path")
    return root_path if isinstance(root_path, str) else ""


def _path_candidates(scope: _Scope) -> list[str]:
    """Return decoded, raw, root-relative, and unquoted path variants."""
    candidates: list[str] = []
    root_path = _root_path(scope)
    base_values: list[str] = []
    path = scope.get("path")
    if isinstance(path, str):
        base_values.append(strip_root_path(path, root_path))
    raw_path = scope.get("raw_path")
    if isinstance(raw_path, bytes | bytearray) and raw_path:
        raw_text = bytes(raw_path).decode("latin-1", errors="replace")
        base_values.append(strip_root_path(raw_text, root_path))
    for value in base_values:
        candidates.append(value)
        decoded = value
        for _ in range(2):
            next_value = unquote(decoded, errors="replace")
            if next_value == decoded:
                break
            candidates.append(next_value)
            decoded = next_value
    return candidates


def _candidate_is_api(candidate: str) -> bool:
    """Return whether one path variant falls in the protected /api namespace."""
    for variant in (candidate, candidate.replace("\\", "/")):
        normalized_input = variant if variant.startswith("/") else f"/{variant}"
        lower = normalized_input.lower()
        if lower == "/api" or lower.startswith("/api/"):
            return True
        normalized = normalize_path_for_auth(normalized_input).lower()
        if normalized == "/api" or normalized.startswith("/api/"):
            return True
    return False


def _candidate_is_auth(candidate: str) -> bool:
    """Return whether one path variant targets the /api/auth namespace."""
    for variant in (candidate, candidate.replace("\\", "/")):
        normalized_input = variant if variant.startswith("/") else f"/{variant}"
        lower = normalized_input.lower()
        if lower == "/api/auth" or lower.startswith("/api/auth/"):
            return True
        normalized = normalize_path_for_auth(normalized_input).lower()
        if normalized == "/api/auth" or normalized.startswith("/api/auth/"):
            return True
    return False


def _candidate_is_admin(candidate: str) -> bool:
    """Return whether one path variant targets the /api/admin namespace."""
    for variant in (candidate, candidate.replace("\\", "/")):
        normalized_input = variant if variant.startswith("/") else f"/{variant}"
        lower = normalized_input.lower()
        if lower == "/api/admin" or lower.startswith("/api/admin/"):
            return True
        normalized = normalize_path_for_auth(normalized_input).lower()
        if normalized == "/api/admin" or normalized.startswith("/api/admin/"):
            return True
    return False


def is_api_scope(scope: _Scope) -> bool:
    """Return whether any path variant targets the /api namespace."""
    return any(_candidate_is_api(candidate) for candidate in _path_candidates(scope))


def is_auth_namespace(scope: _Scope) -> bool:
    """Return whether responses must carry Cache-Control: no-store and nosniff."""
    return any(_candidate_is_auth(candidate) for candidate in _path_candidates(scope))


def is_admin_namespace(scope: _Scope) -> bool:
    """Return whether any path variant targets the /api/admin namespace."""
    return any(_candidate_is_admin(candidate) for candidate in _path_candidates(scope))


def is_usage_endpoint_scope(scope: _Scope) -> bool:
    """Return whether any path variant targets /api/usage/sessions."""
    return any(
        bool(_USAGE_SESSIONS_PATTERN.match(_normalized_data_endpoint_path(candidate)))
        for candidate in _path_candidates(scope)
    )


def _normalized_data_endpoint_path(path: str) -> str:
    """Normalize duplicate/trailing slashes for data-endpoint matching."""
    normalized = re.sub(r"/{2,}", "/", path)
    return normalized.rstrip("/") or "/"


def is_data_endpoint_path(path: str) -> bool:
    """Return whether a route-relative path is a no-store endpoint.

    Covers website-data endpoints plus the authenticated usage, per-session
    route-config, share, notification, stats, and CSV export endpoints.
    """
    normalized = _normalized_data_endpoint_path(path)
    return bool(
        _SESSION_ID_PATTERN.match(normalized)
        or _PUBLIC_DATA_PATTERN.match(normalized)
        or _USAGE_SESSIONS_PATTERN.match(normalized)
        or _SESSION_CONFIG_PATTERN.match(normalized)
        or _SESSION_SHARE_PATTERN.match(normalized)
        or _SESSION_NOTIFICATIONS_PATTERN.match(normalized)
        or _SESSION_DATA_STATS_PATTERN.match(normalized)
        or _SESSION_DATA_EXPORT_PATTERN.match(normalized),
    )


def is_public_data_submit_path(path: str) -> bool:
    """Return whether a route-relative path is the public data submit endpoint."""
    return bool(_PUBLIC_DATA_PATTERN.match(_normalized_data_endpoint_path(path)))


def is_data_endpoint_scope(scope: _Scope) -> bool:
    """Return whether any root_path-aware path variant targets a data endpoint."""
    return any(
        is_data_endpoint_path(candidate) for candidate in _path_candidates(scope)
    )


def is_public_data_submit_scope(scope: _Scope) -> bool:
    """Return whether any path variant targets the public data submit endpoint."""
    return any(
        is_public_data_submit_path(candidate) for candidate in _path_candidates(scope)
    )


def is_media_assets_endpoint_path(path: str) -> bool:
    """Return whether a route-relative path targets /api/sessions/{id}/assets*."""
    normalized = _normalized_data_endpoint_path(path)
    return bool(_SESSION_MEDIA_ASSETS_PATTERN.match(normalized))


def is_media_assets_endpoint_scope(scope: _Scope) -> bool:
    """Return whether any path variant targets /api/sessions/{id}/assets*."""
    return any(
        is_media_assets_endpoint_path(candidate)
        for candidate in _path_candidates(scope)
    )


def is_media_upload_part_scope(scope: _Scope) -> bool:
    """Return whether scope is a canonical PUT to the chunked part-upload route.

    Strictly checks ``canonical_route_path`` so duplicate slashes, dot segments,
    trailing slashes, or percent-encoded path tricks can never bypass the
    1 MiB body-size middleware.
    """
    if scope.get("type") != "http":
        return False
    method = scope.get("method")
    if not isinstance(method, str) or method.upper() != "PUT":
        return False
    route_path = canonical_route_path(scope)
    if route_path is None:
        return False
    return _SESSION_MEDIA_UPLOAD_PART_PATTERN.fullmatch(route_path) is not None


def canonical_route_path(scope: _Scope) -> str | None:
    """Return the canonical route-relative path, or None when ambiguous."""
    path = scope.get("path")
    if not isinstance(path, str) or not is_canonical_path(path):
        return None
    raw_path = scope.get("raw_path")
    if isinstance(raw_path, bytes | bytearray) and raw_path:
        try:
            raw_text = bytes(raw_path).decode("ascii")
        except UnicodeDecodeError:
            return None
        if raw_text != path:
            return None
    route_path = strip_root_path(path, _root_path(scope))
    if not is_canonical_path(route_path):
        return None
    return route_path
