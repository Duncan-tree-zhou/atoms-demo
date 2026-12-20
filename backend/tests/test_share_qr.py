"""Contract and renderer tests for GET /api/sessions/{id}/share/qr (#138)."""

import asyncio
import struct
import uuid
import xml.etree.ElementTree as ET
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import segno
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch

from atoms_backend.db.models.session_model import Session, SessionStatus
from atoms_backend.services.share_kit import (
    QR_DEFAULT_SIZE,
    QR_MAX_SIZE,
    QR_MIN_SIZE,
    render_share_qr,
    safe_qr_filename,
)
from atoms_backend.settings import settings
from tests.feature_helpers import feature_client

ORIGIN = "https://atoms.treezh.com"
PUBLISHED_AT = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
UNAVAILABLE = {
    "error": {
        "code": "share_unavailable",
        "message": "The published site or selected route is not available.",
    },
}
SESSION_NOT_FOUND = {
    "error": {
        "code": "session_not_found",
        "message": "Session not found.",
    },
}
SVG_NS = "{http://www.w3.org/2000/svg}"
BLACK = b"\x00\x00\x00"
WHITE = b"\xff\xff\xff"


@pytest.fixture(autouse=True)
def _public_origin(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "public_origin", ORIGIN + "/")


async def _create_session(client: AsyncClient, title: str = "My Site") -> str:
    response = await client.post("/api/sessions", json={"title": title})
    assert response.status_code == 201
    return str(response.json()["id"])


async def _set_session_fields(
    app: Any,
    session_id: str,
    *,
    status: SessionStatus = SessionStatus.IDLE,
    published_url: str | None,
    published_at: datetime | None = PUBLISHED_AT,
) -> None:
    async with app.state.db_session_factory() as db:
        row = await db.get(Session, uuid.UUID(session_id))
        assert row is not None
        row.status = status
        row.published_url = published_url
        row.published_at = published_at
        await db.commit()


async def _publish_online(app: Any, session_id: str) -> None:
    await _set_session_fields(
        app,
        session_id,
        published_url=f"{ORIGIN}/p/{session_id}/",
    )


async def _set_aliases(client: AsyncClient, session_id: str, names: list[str]) -> None:
    response = await client.put(
        f"/api/sessions/{session_id}/config",
        json={"route_names": names},
    )
    assert response.status_code == 200


def _expected_padded_matrix(url: str) -> list[list[int]]:
    qr = segno.make_qr(url, error="m", boost_error=False)
    core = [[1 if cell else 0 for cell in row] for row in qr.matrix]
    border = 4
    total = len(core) + 2 * border
    padded = [[0] * total for _ in range(border)]
    for row in core:
        padded.append([0] * border + row + [0] * border)
    padded.extend([[0] * total for _ in range(border)])
    return padded


def _parse_png(data: bytes) -> tuple[int, int, list[bytes]]:
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    offset = 8
    width = height = 0
    idat = bytearray()
    saw_iend = False
    while offset < len(data):
        length = struct.unpack(">I", data[offset : offset + 4])[0]
        kind = data[offset + 4 : offset + 8]
        payload = data[offset + 8 : offset + 8 + length]
        crc = struct.unpack(
            ">I",
            data[offset + 8 + length : offset + 12 + length],
        )[0]
        assert crc == (zlib.crc32(kind + payload) & 0xFFFFFFFF)
        offset += 12 + length
        if kind == b"IHDR":
            width, height, bit_depth, color_type = struct.unpack(
                ">IIBB",
                payload[:10],
            )
            assert bit_depth == 8
            assert color_type == 2
        elif kind == b"IDAT":
            idat.extend(payload)
        elif kind == b"IEND":
            saw_iend = True
            break
    assert saw_iend
    raw = zlib.decompress(bytes(idat))
    stride = 1 + width * 3
    assert len(raw) == stride * height
    rows: list[bytes] = []
    for y in range(height):
        start = y * stride
        assert raw[start] == 0
        rows.append(raw[start + 1 : start + stride])
    return width, height, rows


def _pixel(rows: list[bytes], x: int, y: int) -> bytes:
    start = x * 3
    return rows[y][start : start + 3]


def _assert_png_encodes_url(
    data: bytes,
    url: str,
    size: int,
) -> None:
    width, height, rows = _parse_png(data)
    assert (width, height) == (size, size)
    matrix = _expected_padded_matrix(url)
    total = len(matrix)
    row_map = [(y * total) // size for y in range(size)]
    col_map = [(x * total) // size for x in range(size)]
    for y in range(size):
        row = rows[y]
        expected_row = matrix[row_map[y]]
        for x in range(size):
            pixel = _pixel(rows, x, y)
            expected = BLACK if expected_row[col_map[x]] else WHITE
            assert pixel == expected
        assert len(row) == size * 3
    # Quiet zone: top/bottom/left/right margins are all white.
    for matrix_row in matrix[:4] + matrix[-4:]:
        assert all(cell == 0 for cell in matrix_row)
    for matrix_row in matrix:
        assert all(cell == 0 for cell in matrix_row[:4])
        assert all(cell == 0 for cell in matrix_row[-4:])
    border_px = (4 * size) // total
    assert border_px >= 1
    for y in range(border_px):
        for x in range(0, size, max(1, size // 64)):
            assert _pixel(rows, x, y) == WHITE
    for row in rows:
        assert set(row) <= {0, 255}


def _assert_svg_encodes_url(data: bytes, url: str, size: int) -> None:
    root = ET.fromstring(data)  # noqa: S314
    assert root.tag == f"{SVG_NS}svg"
    assert root.attrib["width"] == str(size)
    assert root.attrib["height"] == str(size)
    matrix = _expected_padded_matrix(url)
    total = len(matrix)
    assert root.attrib["viewBox"] == f"0 0 {total} {total}"
    rects = list(root.findall(f"{SVG_NS}rect"))
    background = rects[0]
    assert background.attrib["fill"] == "#ffffff"
    assert background.attrib["width"] == str(total)
    assert background.attrib["height"] == str(total)
    dark_cells: set[tuple[int, int]] = set()
    for rect in rects[1:]:
        assert rect.attrib["fill"] == "#000000"
        assert rect.attrib["width"] == "1"
        assert rect.attrib["height"] == "1"
        x = int(rect.attrib["x"])
        y = int(rect.attrib["y"])
        assert (x, y) not in dark_cells
        dark_cells.add((x, y))
    expected_dark = {
        (x, y) for y, row in enumerate(matrix) for x, cell in enumerate(row) if cell
    }
    assert dark_cells == expected_dark
    text = data.decode("utf-8")
    assert "<?xml" in text
    assert 'xmlns="http://www.w3.org/2000/svg"' in text
    for later in ("href=", "<use", "<image", "<script", "javascript:"):
        assert later not in text


def test_render_share_qr_png_and_svg_exact_url() -> None:
    """Renderer produces exact-size PNG/SVG whose matrix matches the URL."""
    url = f"{ORIGIN}/p/petal-pine/"
    png = render_share_qr(
        url,
        route_name="petal-pine",
        image_format="png",
        size=128,
    )
    assert png.media_type == "image/png"
    assert png.filename == "qr-petal-pine.png"
    _assert_png_encodes_url(png.content, url, 128)
    svg = render_share_qr(
        url,
        route_name="petal-pine",
        image_format="svg",
        size=512,
    )
    assert svg.media_type == "image/svg+xml"
    assert svg.filename == "qr-petal-pine.svg"
    _assert_svg_encodes_url(svg.content, url, 512)
    other = render_share_qr(
        f"{ORIGIN}/p/other-route/",
        route_name="other-route",
        image_format="png",
        size=128,
    )
    assert other.content != png.content
    assert _expected_padded_matrix(f"{ORIGIN}/p/other-route/") != (
        _expected_padded_matrix(url)
    )


def test_safe_qr_filename_sanitizes_unsafe_route_names() -> None:
    """Download filenames never allow quotes or CRLF injection."""
    assert safe_qr_filename("petal-pine", "png") == "qr-petal-pine.png"
    assert safe_qr_filename("a--b", "svg") == "qr-a--b.svg"
    hostile = 'evil"\r\nX: y/../z'
    safe = safe_qr_filename(hostile, "png")
    assert '"' not in safe and "\r" not in safe and "\n" not in safe
    assert safe.startswith("qr-") and safe.endswith(".png")


@pytest.mark.anyio
async def test_qr_auth_unknown_and_malformed_404() -> None:
    """Auth required; unknown/malformed session ids return 404 no-store."""
    async with feature_client() as (app, client, _publish):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=2.0,
        ) as anonymous:
            unauth = await anonymous.get(
                f"/api/sessions/{uuid.uuid4()}/share/qr",
            )
        assert unauth.status_code == 401
        assert unauth.json()["error"]["code"] == "not_authenticated"
        assert unauth.headers["cache-control"] == "no-store"
        for session_id in (str(uuid.uuid4()), "not-a-uuid"):
            missing = await client.get(f"/api/sessions/{session_id}/share/qr")
            assert missing.status_code == 404
            assert missing.json() == SESSION_NOT_FOUND
            assert missing.headers["cache-control"] == "no-store"
            for query in ("?format=jpg", "?size=127"):
                bad_query = await client.get(
                    f"/api/sessions/{session_id}/share/qr{query}",
                )
                assert bad_query.status_code == 404, (session_id, query)
                assert bad_query.headers["cache-control"] == "no-store"


@pytest.mark.anyio
async def test_qr_unpublished_offline_unknown_and_removed_alias_409(
    isolated_data_dir: Path,
) -> None:
    """Unpublished/offline/deletion/unknown/removed routes return 409 exact."""
    async with feature_client() as (app, client, _publish):
        session_id = await _create_session(client)
        await _set_aliases(client, session_id, ["petal-pine"])
        for query in ("", "?route=petal-pine"):
            before_publish = await client.get(
                f"/api/sessions/{session_id}/share/qr{query}",
            )
            assert before_publish.status_code == 409
            assert before_publish.json() == UNAVAILABLE
            assert before_publish.headers["cache-control"] == "no-store"

        await _publish_online(app, session_id)
        ok = await client.get(f"/api/sessions/{session_id}/share/qr")
        assert ok.status_code == 200
        ok_alias = await client.get(
            f"/api/sessions/{session_id}/share/qr?route=petal-pine",
        )
        assert ok_alias.status_code == 200

        unknown = await client.get(
            f"/api/sessions/{session_id}/share/qr?route=missing",
        )
        assert unknown.status_code == 409
        assert unknown.json() == UNAVAILABLE
        assert unknown.headers["cache-control"] == "no-store"

        await _set_aliases(client, session_id, [])
        removed = await client.get(
            f"/api/sessions/{session_id}/share/qr?route=petal-pine",
        )
        assert removed.status_code == 409
        assert removed.json() == UNAVAILABLE

        await _set_aliases(client, session_id, ["petal-pine"])
        for status in (
            SessionStatus.DELETING,
            SessionStatus.DELETE_READY,
            SessionStatus.DELETE_FAILED,
        ):
            await _set_session_fields(
                app,
                session_id,
                status=status,
                published_url=f"{ORIGIN}/p/{session_id}/",
            )
            for query in ("", "?route=petal-pine"):
                offline = await client.get(
                    f"/api/sessions/{session_id}/share/qr{query}",
                )
                assert offline.status_code == 409
                assert offline.json() == UNAVAILABLE
                assert offline.headers["cache-control"] == "no-store"

        await _set_session_fields(
            app,
            session_id,
            status=SessionStatus.IDLE,
            published_url=None,
        )
        unpublished = await client.get(
            f"/api/sessions/{session_id}/share/qr?route=petal-pine",
        )
        assert unpublished.status_code == 409
        assert unpublished.json() == UNAVAILABLE


@pytest.mark.anyio
async def test_qr_query_validation_400_and_precedence() -> None:
    """Invalid/non-integer/out-of-range format/size/duplicate query params 400."""
    async with feature_client() as (app, client, _publish):
        session_id = await _create_session(client)
        await _publish_online(app, session_id)
        invalid_queries = (
            "format=jpg",
            "format=PNG",
            "format=",
            "size=127",
            "size=1025",
            "size=0",
            "size=-1",
            "size=abc",
            "size=512.0",
            "size=",
            "size=+512",
            "size=%20512",
            "format=png&format=svg",
            "size=256&size=512",
            "route=a&route=b",
        )
        for query in invalid_queries:
            response = await client.get(
                f"/api/sessions/{session_id}/share/qr?{query}",
            )
            assert response.status_code == 400, query
            assert response.json()["error"]["code"] == "invalid_request"
            assert response.headers["cache-control"] == "no-store"
        # Session existence is checked before query validation.
        unknown = await client.get(
            f"/api/sessions/{uuid.uuid4()}/share/qr?format=jpg",
        )
        assert unknown.status_code == 404
        # Query validation precedes availability for an existing session.
        unpublished_id = await _create_session(client)
        for query in (
            "format=jpg",
            "size=127",
            "size=abc",
            "format=png&format=svg",
        ):
            unpublished_invalid = await client.get(
                f"/api/sessions/{unpublished_id}/share/qr?{query}",
            )
            assert unpublished_invalid.status_code == 400, query
            assert unpublished_invalid.json()["error"]["code"] == "invalid_request"
            assert unpublished_invalid.headers["cache-control"] == "no-store"


@pytest.mark.anyio
async def test_qr_png_svg_default_alias_headers_and_sizes(  # noqa: PLR0915
    isolated_data_dir: Path,
) -> None:
    """Default/alias QR responses match headers, filename, size, and URL."""
    async with feature_client() as (app, client, _publish):
        session_id = await _create_session(client)
        special_session_id = await _create_session(client, title="Special")
        alias = "petal-pine"
        special = "a--b"
        await _set_aliases(client, session_id, [alias])
        await _set_aliases(client, special_session_id, [special])
        await _publish_online(app, session_id)
        await _publish_online(app, special_session_id)
        before_tree = sorted(
            str(path.relative_to(isolated_data_dir))
            for path in isolated_data_dir.rglob("*")
        )
        before_session = (await client.get(f"/api/sessions/{session_id}")).json()

        default_response = await client.get(
            f"/api/sessions/{session_id}/share/qr",
        )
        assert default_response.status_code == 200
        assert default_response.headers["content-type"] == "image/png"
        assert default_response.headers["cache-control"] == "no-store"
        assert default_response.headers["content-disposition"] == (
            f'inline; filename="qr-{session_id}.png"'
        )
        _assert_png_encodes_url(
            default_response.content,
            f"{ORIGIN}/p/{session_id}/",
            QR_DEFAULT_SIZE,
        )

        alias_response = await client.get(
            f"/api/sessions/{session_id}/share/qr?route={alias}&format=png&size=256",
        )
        assert alias_response.status_code == 200
        assert alias_response.headers[
            "content-position" if False else "content-disposition"
        ] == (f'inline; filename="qr-{alias}.png"')
        assert alias_response.headers["cache-control"] == "no-store"
        _assert_png_encodes_url(
            alias_response.content,
            f"{ORIGIN}/p/{alias}/",
            256,
        )

        # Surrounding whitespace in route is trimmed before exact matching.
        trimmed_response = await client.get(
            f"/api/sessions/{session_id}/share/qr?route=%20{alias}%20&format=svg",
        )
        assert trimmed_response.status_code == 200
        assert trimmed_response.headers["content-type"] == "image/svg+xml"
        assert trimmed_response.headers["content-disposition"] == (
            f'inline; filename="qr-{alias}.svg"'
        )
        _assert_svg_encodes_url(
            trimmed_response.content,
            f"{ORIGIN}/p/{alias}/",
            QR_DEFAULT_SIZE,
        )

        default_svg = await client.get(
            f"/api/sessions/{session_id}/share/qr?route=&format=svg&size=320",
        )
        assert default_svg.status_code == 200
        assert default_svg.headers["content-disposition"] == (
            f'inline; filename="qr-{session_id}.svg"'
        )
        _assert_svg_encodes_url(
            default_svg.content,
            f"{ORIGIN}/p/{session_id}/",
            320,
        )

        explicit_default = await client.get(
            f"/api/sessions/{session_id}/share/qr?route={session_id}",
        )
        assert explicit_default.status_code == 200
        _assert_png_encodes_url(
            explicit_default.content,
            f"{ORIGIN}/p/{session_id}/",
            QR_DEFAULT_SIZE,
        )

        whitespace_default = await client.get(
            f"/api/sessions/{session_id}/share/qr?route=%20%20",
        )
        assert whitespace_default.status_code == 200
        assert whitespace_default.headers["content-disposition"] == (
            f'inline; filename="qr-{session_id}.png"'
        )

        special_svg = await client.get(
            f"/api/sessions/{special_session_id}/share/qr?route={special}&format=svg",
        )
        assert special_svg.status_code == 200
        assert special_svg.headers["content-disposition"] == (
            f'inline; filename="qr-{special}.svg"'
        )
        _assert_svg_encodes_url(
            special_svg.content,
            f"{ORIGIN}/p/{special}/",
            QR_DEFAULT_SIZE,
        )

        for size in (QR_MIN_SIZE, QR_MAX_SIZE):
            sized = await client.get(
                f"/api/sessions/{session_id}/share/qr?format=png&size={size}",
            )
            assert sized.status_code == 200
            width, height, _rows = _parse_png(sized.content)
            assert (width, height) == (size, size)
            matrix = _expected_padded_matrix(f"{ORIGIN}/p/{session_id}/")
            # Sample module centers to prove exact encoded URL at bounds.
            total = len(matrix)
            for row_index, row in enumerate(matrix):
                y = int((row_index + 0.5) * size / total)
                for col_index, cell in enumerate(row):
                    x = int((col_index + 0.5) * size / total)
                    assert (_pixel(_rows, x, y) == BLACK) == bool(cell)

        after_tree = sorted(
            str(path.relative_to(isolated_data_dir))
            for path in isolated_data_dir.rglob("*")
        )
        after_session = (await client.get(f"/api/sessions/{session_id}")).json()
        assert after_tree == before_tree
        assert after_session == before_session


@pytest.mark.anyio
async def test_qr_concurrent_stateless_and_no_cross_session_leakage(
    isolated_data_dir: Path,
) -> None:
    """Concurrent QR requests stay stateless and never leak another session."""
    async with feature_client() as (app, client, _publish):
        first_id = await _create_session(client, title="First")
        second_id = await _create_session(client, title="Second")
        await _set_aliases(client, first_id, ["alpha-site"])
        await _set_aliases(client, second_id, ["beta-site"])
        await _publish_online(app, first_id)
        await _publish_online(app, second_id)
        before_tree = sorted(
            str(path.relative_to(isolated_data_dir))
            for path in isolated_data_dir.rglob("*")
        )
        cases = [
            (first_id, None, "png", 128, f"{ORIGIN}/p/{first_id}/"),
            (first_id, "alpha-site", "svg", 256, f"{ORIGIN}/p/alpha-site/"),
            (second_id, None, "svg", 512, f"{ORIGIN}/p/{second_id}/"),
            (second_id, "beta-site", "png", 1024, f"{ORIGIN}/p/beta-site/"),
            (first_id, "alpha-site", "png", 512, f"{ORIGIN}/p/alpha-site/"),
            (second_id, "beta-site", "svg", 128, f"{ORIGIN}/p/beta-site/"),
        ]

        async def _fetch(case: tuple[str, str | None, str, int, str]) -> Any:
            session_id, route, fmt, size, expected_url = case
            query = f"format={fmt}&size={size}"
            if route is not None:
                query += f"&route={route}"
            response = await client.get(
                f"/api/sessions/{session_id}/share/qr?{query}",
            )
            return response, expected_url, fmt, size, route, session_id

        results = await asyncio.gather(*(_fetch(case) for case in cases))
        for response, expected_url, fmt, size, route, session_id in results:
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            name = route or session_id
            assert response.headers["content-disposition"] == (
                f'inline; filename="qr-{name}.{fmt}"'
            )
            if fmt == "png":
                _assert_png_encodes_url(response.content, expected_url, size)
            else:
                _assert_svg_encodes_url(response.content, expected_url, size)

        # Cross-session route lookups fail closed, never encode another site.
        cross = await client.get(
            f"/api/sessions/{second_id}/share/qr?route=alpha-site",
        )
        assert cross.status_code == 409
        assert cross.json() == UNAVAILABLE
        after_tree = sorted(
            str(path.relative_to(isolated_data_dir))
            for path in isolated_data_dir.rglob("*")
        )
        assert after_tree == before_tree
