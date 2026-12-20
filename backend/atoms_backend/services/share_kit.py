"""Read-only share kit metadata and stateless QR code generation."""

import os
import stat
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import segno

from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.services.publish_meta import (
    ShareMetadata,
    extract_share_metadata_html,
    read_published_index_text,
)
from atoms_backend.services.route_config import build_route_config
from atoms_backend.services.route_names import JS_TRIM_WHITESPACE
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.time_utils import format_iso_utc

DELETION_STATUSES = frozenset(
    {
        SessionStatus.DELETING,
        SessionStatus.DELETE_READY,
        SessionStatus.DELETE_FAILED,
    },
)
SHARE_UNAVAILABLE_MESSAGE = "The published site or selected route is not available."
QR_DEFAULT_SIZE = 512
QR_MIN_SIZE = 128
QR_MAX_SIZE = 1024
QR_DEFAULT_FORMAT = "png"
QR_FORMATS = ("png", "svg")
QR_ERROR_LEVEL = "m"
QR_QUIET_ZONE_MODULES = 4
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_BLACK = b"\x00\x00\x00"
_PNG_WHITE = b"\xff\xff\xff"


@dataclass(frozen=True, slots=True)
class QrImage:
    """Rendered QR response body and metadata."""

    content: bytes
    media_type: str
    filename: str


@dataclass(frozen=True, slots=True)
class ShareRoute:
    """One currently shareable route target for a published session."""

    name: str
    url: str


def is_share_online(session: Session) -> bool:
    """Return whether the session has a live published site per contract."""
    if not session.published_url:
        return False
    return session.status not in DELETION_STATUSES


def share_routes(
    session: Session,
    route_names: list[str],
    public_origin: str,
) -> list[dict[str, Any]]:
    """Return custom aliases in saved order followed by the default route."""
    session_id = str(session.id)
    route_config = build_route_config(session_id, route_names, public_origin)
    routes: list[dict[str, Any]] = route_config["routes"]
    return routes


def _snapshot_root_for_read(
    session: Session,
    workspace_service: WorkspaceService,
) -> Path | None:
    """Return the session's published snapshot path without symlink escapes."""
    published_root = workspace_service.published_root()
    try:
        root_info = os.lstat(published_root)
    except OSError:
        return None
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        return None
    return published_root / str(session.id)


def _metadata_for_snapshot(
    session: Session,
    workspace_service: WorkspaceService,
    public_origin: str,
) -> ShareMetadata:
    """Extract share metadata from the published snapshot with fallbacks."""
    session_id = str(session.id)
    snapshot_root = _snapshot_root_for_read(session, workspace_service)
    if snapshot_root is None:
        return extract_share_metadata_html(
            "",
            session_id=session_id,
            session_title=session.title,
            public_origin=public_origin,
            snapshot_root=None,
        )
    text = read_published_index_text(snapshot_root)
    if text is None:
        return extract_share_metadata_html(
            "",
            session_id=session_id,
            session_title=session.title,
            public_origin=public_origin,
            snapshot_root=None,
        )
    return extract_share_metadata_html(
        text,
        session_id=session_id,
        session_title=session.title,
        public_origin=public_origin,
        snapshot_root=snapshot_root,
    )


def build_share_kit(
    session: Session,
    route_names: list[str],
    workspace_service: WorkspaceService,
    public_origin: str,
) -> dict[str, Any]:
    """Build the frozen Site share kit response for one session."""
    session_id = str(session.id)
    if not is_share_online(session):
        return {
            "session_id": session_id,
            "published": False,
            "title": session.title,
            "description": None,
            "image_url": None,
            "favicon_url": None,
            "published_at": None,
            "urls": [],
        }
    metadata = _metadata_for_snapshot(session, workspace_service, public_origin)
    published_at = (
        format_iso_utc(session.published_at)
        if session.published_at is not None
        else None
    )
    return {
        "session_id": session_id,
        "published": True,
        "title": metadata.title,
        "description": metadata.description,
        "image_url": metadata.image_url,
        "favicon_url": metadata.favicon_url,
        "published_at": published_at,
        "urls": share_routes(session, route_names, public_origin),
    }


def select_share_route(
    session: Session,
    route_names: list[str],
    public_origin: str,
    raw_route: str | None,
) -> ShareRoute | None:
    """Resolve a QR route name against the session's current shareable URLs."""
    if not is_share_online(session):
        return None
    trimmed = (raw_route or "").strip(JS_TRIM_WHITESPACE)
    selected_name = trimmed if trimmed else str(session.id)
    for route in share_routes(session, route_names, public_origin):
        if route["name"] == selected_name:
            return ShareRoute(name=str(route["name"]), url=str(route["url"]))
    return None


def _qr_matrix_with_quiet_zone(url: str) -> list[list[int]]:
    """Return a QR matrix (error level M) padded with 4 quiet-zone modules."""
    qr = segno.make_qr(url, error=QR_ERROR_LEVEL, boost_error=False)
    core = [[1 if cell else 0 for cell in row] for row in qr.matrix]
    core_size = len(core)
    if core_size == 0 or any(len(row) != core_size for row in core):
        raise ValueError("QR matrix is invalid.")
    total = core_size + 2 * QR_QUIET_ZONE_MODULES
    quiet = [0] * total
    matrix = [list(quiet) for _ in range(QR_QUIET_ZONE_MODULES)]
    for row in core:
        matrix.append([0] * QR_QUIET_ZONE_MODULES + row + [0] * QR_QUIET_ZONE_MODULES)
    matrix.extend([list(quiet) for _ in range(QR_QUIET_ZONE_MODULES)])
    return matrix


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    """Encode one PNG chunk with CRC."""
    crc = zlib.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def _render_qr_png(matrix: list[list[int]], size: int) -> bytes:
    """Render a black-on-white RGB PNG exactly size x size pixels."""
    total = len(matrix)
    row_map = [min(total - 1, (y * total) // size) for y in range(size)]
    col_map = [min(total - 1, (x * total) // size) for x in range(size)]
    rendered_rows: dict[int, bytes] = {}
    raw = bytearray()
    for source_row in row_map:
        rendered = rendered_rows.get(source_row)
        if rendered is None:
            row = matrix[source_row]
            rendered = b"".join(
                _PNG_BLACK if row[col] else _PNG_WHITE for col in col_map
            )
            rendered_rows[source_row] = rendered
        raw.append(0)
        raw.extend(rendered)
    compressed = zlib.compress(bytes(raw), 9)
    return (
        _PNG_SIGNATURE
        + _png_chunk(
            b"IHDR",
            struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0),
        )
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def _render_qr_svg(matrix: list[list[int]], size: int) -> str:
    """Render a standalone black-on-white SVG with intrinsic size x size."""
    total = len(matrix)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" '
            f'height="{size}" viewBox="0 0 {total} {total}" '
            'shape-rendering="crispEdges">'
        ),
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>',
    ]
    for y, row in enumerate(matrix):
        for x, cell in enumerate(row):
            if cell:
                lines.append(
                    f'<rect x="{x}" y="{y}" width="1" height="1" fill="#000000"/>',
                )
    lines.append("</svg>")
    return "\n".join(lines)


def safe_qr_filename(route_name: str, extension: str) -> str:
    """Build a header-safe download filename for a selected route name."""
    safe_name = "".join(
        char if (char.isascii() and (char.isalnum() or char in "-._")) else "_"
        for char in route_name
    )
    if not safe_name:
        safe_name = "route"
    return f"qr-{safe_name}.{extension}"


def render_share_qr(
    url: str,
    *,
    route_name: str,
    image_format: str,
    size: int,
) -> QrImage:
    """Synchronously render a QR image for the exact absolute share URL."""
    matrix = _qr_matrix_with_quiet_zone(url)
    if image_format == "png":
        content = _render_qr_png(matrix, size)
        media_type = "image/png"
    elif image_format == "svg":
        content = _render_qr_svg(matrix, size).encode("utf-8")
        media_type = "image/svg+xml"
    else:
        raise ValueError("Unsupported QR image format.")
    filename = safe_qr_filename(route_name, image_format)
    return QrImage(content=content, media_type=media_type, filename=filename)
