"""Publish-time share metadata normalization and extraction tests (#138)."""

import os
import re
import stat
import uuid
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch

from atoms_backend.services import publish_meta
from atoms_backend.services.publish_meta import (
    DEFAULT_FAVICON_ASSET,
    DEFAULT_SHARE_CARD_ASSET,
    FAVICON_FILENAME,
    PLATFORM_ASSET_MAX_BYTES,
    SHARE_CARD_FILENAME,
    SHARE_INDEX_READ_CAP_BYTES,
    PublishMetaError,
    ShareMetadata,
    extract_share_metadata_html,
    normalize_publish_file,
    read_published_index_text,
)
from atoms_backend.services.publish_storage import cleanup_staging_path
from atoms_backend.web.lifespan import lifespan_setup
from tests.auth_helpers import authenticated_async_client
from tests.feature_helpers import make_feature_app, poll_until_async
from tests.test_publish import FakePublishClient

SESSION_ID = "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f"
ORIGIN = "https://atoms.treezh.com"
FALLBACK_DESC = "Petal & Pine — website built with Aether."


def _make_snapshot(
    base: Path,
    html: str,
    *,
    files: dict[str, bytes] | None = None,
    symlinks: dict[str, str] | None = None,
) -> Path:
    root = base / "snapshot"
    root.mkdir(parents=True)
    (root / "index.html").write_text(html, encoding="utf-8")
    for relative, content in (files or {}).items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    for relative, target in (symlinks or {}).items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(target)
    return root


def _normalize(
    root: Path,
    *,
    session_title: str = "Petal & Pine",
    session_id: str = SESSION_ID,
    origin: str = ORIGIN,
) -> str:
    normalize_publish_file(
        root / "index.html",
        session_id=session_id,
        session_title=session_title,
        public_origin=origin,
    )
    return (root / "index.html").read_text(encoding="utf-8")


def _write_marked_index_with_char_at_cap(
    root: Path,
    marked_html: str,
    *,
    char: str,
    offset_parts: int = 1,
    cap: int = SHARE_INDEX_READ_CAP_BYTES,
) -> bytes:
    """Write HTML so ``char`` straddles/abuts byte ``cap`` at offset_parts."""
    marker = "__BOUNDARY_FILLER__"
    assert marker in marked_html
    before, after = marked_html.split(marker, 1)
    char_bytes = char.encode("utf-8")
    assert 0 <= offset_parts < len(char_bytes)
    needed = cap - offset_parts - len(before.encode("utf-8"))
    assert needed >= 0
    content = before + ("a" * needed) + char + after
    (root / "index.html").write_text(content, encoding="utf-8")
    raw = (root / "index.html").read_bytes()
    start = cap - offset_parts
    assert raw[start : start + len(char_bytes)] == char_bytes
    assert len(raw) > cap
    return raw


def _extract(
    root: Path,
    *,
    session_title: str = "Petal & Pine",
    session_id: str = SESSION_ID,
    origin: str = ORIGIN,
) -> ShareMetadata:
    text = read_published_index_text(root)
    return extract_share_metadata_html(
        text if text is not None else "",
        session_id=session_id,
        session_title=session_title,
        public_origin=origin,
        snapshot_root=root,
    )


def _meta_count(html_text: str, needle: str) -> int:
    return html_text.count(needle)


def _assert_canonical_metadata(
    html_text: str,
    expected_title: str,
    expected_desc: str,
    expected_image: str,
    expected_icon_href: str,
    *,
    session_id: str = SESSION_ID,
) -> None:
    from html import escape

    escaped_title = escape(expected_title, quote=True)
    escaped_desc = escape(expected_desc, quote=True)
    escaped_image = escape(expected_image, quote=True)
    expected_tags = {
        f'<meta name="atoms-session-id" content="{session_id}">': 1,
        f"<title>{escaped_title}</title>": 1,
        f'<meta name="description" content="{escaped_desc}">': 1,
        f'<meta property="og:title" content="{escaped_title}">': 1,
        f'<meta property="og:description" content="{escaped_desc}">': 1,
        '<meta property="og:type" content="website">': 1,
        f'<meta property="og:image" content="{escaped_image}">': 1,
        '<meta name="twitter:card" content="summary_large_image">': 1,
        f'<meta name="twitter:title" content="{escaped_title}">': 1,
        f'<meta name="twitter:description" content="{escaped_desc}">': 1,
        f'<meta name="twitter:image" content="{escaped_image}">': 1,
    }
    for tag, count in expected_tags.items():
        assert html_text.count(tag) == count, tag
    assert f'href="{escape(expected_icon_href, quote=True)}"' in html_text


def test_normalize_fallback_title_description_and_assets(tmp_path: Path) -> None:
    """Placeholder starter metadata falls back to session title/description."""
    root = _make_snapshot(
        tmp_path,
        (
            "<!doctype html><html><head>"
            '<meta charset="utf-8">'
            '<meta name="description" content="A minimal Vite + React starter site">'
            "<title>  Starter Site  </title>"
            '</head><body><div id="root"></div></body></html>'
        ),
    )
    normalized = _normalize(root)
    expected_image = f"{ORIGIN}/p/{SESSION_ID}/share-card.png"
    _assert_canonical_metadata(
        normalized,
        "Petal & Pine",
        FALLBACK_DESC,
        expected_image,
        "./favicon.svg",
    )
    share_card = root / SHARE_CARD_FILENAME
    favicon = root / FAVICON_FILENAME
    assert share_card.is_file() and not share_card.is_symlink()
    assert favicon.is_file() and not favicon.is_symlink()
    assert share_card.read_bytes() == DEFAULT_SHARE_CARD_ASSET.read_bytes()
    assert favicon.read_bytes() == DEFAULT_FAVICON_ASSET.read_bytes()
    for asset in (share_card, favicon):
        info = asset.stat()
        assert stat.S_IMODE(info.st_mode) == 0o644
        assert info.st_uid == os.geteuid()
    meta = _extract(root)
    assert meta == ShareMetadata(
        title="Petal & Pine",
        description=FALLBACK_DESC,
        image_url=expected_image,
        favicon_url=f"{ORIGIN}/p/{SESSION_ID}/favicon.svg",
    )
    assert (root / "index.html").stat().st_mode & 0o777 == 0o644


def test_normalize_preserves_valid_author_metadata_and_unrelated_tags(
    tmp_path: Path,
) -> None:
    """Valid title/description/og:image/icon and unrelated head tags survive."""
    root = _make_snapshot(
        tmp_path,
        (
            "<!doctype html><html><head>"
            '<meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width">'
            '<meta name="author" content="Petal &amp; Pine Team">'
            '<meta name="description" content="  Hand-poured   candles &amp; gifts  ">'
            "<title>  Petal &amp;   Pine  </title>"
            '<meta property="og:image" content="https://cdn.example.com/card.png?a=1&amp;b=2">'
            '<meta name="twitter:card" content="summary">'
            '<meta name="twitter:image" content="https://bad.example/twitter.png">'
            '<link rel="stylesheet" href="./assets/app.css">'
            '<link rel="apple-touch-icon" href="/apple-touch-icon.png">'
            '<link rel="icon" type="image/png" sizes="32x32" href="https://cdn.example.com/favicon.png">'
            "</head><body></body></html>"
        ),
        files={"assets/app.css": b"body{}"},
    )
    normalized = _normalize(root)
    expected_image = "https://cdn.example.com/card.png?a=1&b=2"
    _assert_canonical_metadata(
        normalized,
        "Petal & Pine",
        "Hand-poured candles & gifts",
        expected_image,
        "https://cdn.example.com/favicon.png",
    )
    assert '<meta name="author" content="Petal &amp; Pine Team">' in normalized
    assert '<meta name="viewport" content="width=device-width">' in normalized
    assert '<link rel="stylesheet" href="./assets/app.css">' in normalized
    assert '<link rel="apple-touch-icon" href="/apple-touch-icon.png">' in normalized
    assert 'type="image/png"' in normalized
    assert 'sizes="32x32"' in normalized
    assert not (root / SHARE_CARD_FILENAME).exists()
    assert not (root / FAVICON_FILENAME).exists()
    assert _meta_count(normalized, 'name="twitter:card"') == 1
    assert "summary_large_image" in normalized
    assert "bad.example" not in normalized


def test_normalize_duplicate_cleanup_and_attribute_forms(tmp_path: Path) -> None:
    """Duplicate/conflicting tags (case/quote/order variants) collapse to one."""
    root = _make_snapshot(
        tmp_path,
        (
            "<HTML><HEAD>"
            "<META NAME='atoms-session-id' CONTENT='old'>"
            '<meta content="dup" name=atoms-session-id>'
            "<TITLE>First Real</TITLE>"
            "<title>Second Title</title>"
            '<meta name=description content="First description">'
            '<meta content="Starter placeholder dup" name="description">'
            '<meta content="a" property=og:title>'
            '<meta name="og:title" content="b">'
            '<meta property="OG:DESCRIPTION" content="c">'
            '<meta property="og:type" content="article">'
            '<meta property="og:image" content="https://one.example/a.png">'
            '<meta name="og:image" content="https://two.example/b.png">'
            '<meta name="twitter:card" content="summary">'
            '<meta name="twitter:title" content="old">'
            '<meta name="twitter:description" content="old">'
            '<meta name="twitter:image" content="old">'
            '<LINK REL="icon" HREF="https://cdn.example/one.ico">'
            "<link rel='icon' href='https://cdn.example/two.ico'>"
            "</HEAD><BODY></BODY></HTML>"
        ),
    )
    normalized = _normalize(root)
    _assert_canonical_metadata(
        normalized,
        "First Real",
        "First description",
        "https://one.example/a.png",
        "https://cdn.example/one.ico",
    )
    assert "old" not in normalized
    assert "two.ico" not in normalized
    assert normalized.lower().count('property="og:image"') == 1
    assert normalized.lower().count('rel="icon"') == 1
    assert normalized.lower().count("<title") == 1


def test_normalize_html_escaping_and_truncation(tmp_path: Path) -> None:
    """Title/description are collapsed, truncated, and safely escaped."""
    long_title = "A <script>alert(\"x\")</script> & 'long' " + ("t" * 140)
    root = _make_snapshot(
        tmp_path,
        (
            "<html><head>"
            f"<title>{long_title}</title>"
            '<meta name="description" content="  A &amp; B &lt;tag&gt; &quot;q&quot;  '
            + ("d" * 240)
            + '">'
            "</head><body></body></html>"
        ),
    )
    normalized = _normalize(root, session_title="Ignored <Session>")
    assert "<script>" not in normalized
    assert "&lt;script&gt;" in normalized
    title_match = re.search(r"<title>(.*?)</title>", normalized)
    assert title_match is not None
    title_text = title_match.group(1)
    assert "&amp;" in title_text
    assert "&lt;script&gt;" in title_text
    assert len(title_text) <= 120 * 6  # escaped length is bounded
    description_match = re.search(
        r'<meta name="description" content="(.*?)">',
        normalized,
    )
    assert description_match is not None
    assert "&lt;tag&gt;" in description_match.group(1)
    assert "&quot;q&quot;" in description_match.group(1)
    meta = _extract(root)
    assert meta.title.endswith("t")
    assert len(meta.title) == 120
    assert meta.description.startswith('A & B <tag> "q" d')
    assert len(meta.description) == 200


def test_normalize_session_title_fallback_truncated_and_escaped(tmp_path: Path) -> None:
    """Fallback session title is escaped in HTML and plain in extraction."""
    hostile = '  Site <b>&"quote"</b>   ' + ("z" * 130)
    root = _make_snapshot(tmp_path, "<html><head></head><body></body></html>")
    normalized = _normalize(root, session_title=hostile)
    assert "&lt;b&gt;" in normalized
    assert "<b>" not in normalized
    meta = _extract(root, session_title=hostile)
    assert meta.title.startswith('Site <b>&"quote"</b>')
    assert len(meta.title) == 120
    assert meta.description == f"{meta.title} — website built with Aether."


def test_normalize_ignores_inert_lookalike_markup(tmp_path: Path) -> None:
    """Comments, template, raw-text, plaintext, and svg titles never count."""
    inert = (
        "<!-- <title>Comment Title</title>"
        '<meta name="description" content="comment"> -->'
        '<script>const s = "<title>Script Title</title><meta name=\\"description\\" '
        'content=\\"script\\">";</script>'
        "<style>/* <title>Style Title</title> */</style>"
        "<textarea><title>Textarea Title</title>"
        '<meta name="description" content="textarea"></textarea>'
        "<xmp><title>Xmp Title</title></xmp>"
        "<iframe><title>Iframe Title</title></iframe>"
        "<noembed><title>Noembed Title</title></noembed>"
        "<noframes><title>Noframes Title</title></noframes>"
        "<noscript><title>Noscript Title</title></noscript>"
        "<template><title>Template Title</title>"
        '<meta name="description" content="template">'
        "<template><title>Nested Template</title></template></template>"
        "<svg><title>SVG Icon Title</title></svg>"
    )
    root = _make_snapshot(
        tmp_path,
        f"<html><head>{inert}</head><body></body></html>",
    )
    normalized = _normalize(root)
    for marker in (
        "Comment Title",
        "Script Title",
        "Style Title",
        "Textarea Title",
        "Xmp Title",
        "Iframe Title",
        "Noembed Title",
        "Noframes Title",
        "Noscript Title",
        "Template Title",
        "Nested Template",
        "SVG Icon Title",
    ):
        assert marker in normalized
    _assert_canonical_metadata(
        normalized,
        "Petal & Pine",
        FALLBACK_DESC,
        f"{ORIGIN}/p/{SESSION_ID}/share-card.png",
        "./favicon.svg",
    )

    plaintext_root = _make_snapshot(
        tmp_path / "plaintext",
        "<html><head><title>Real Title</title></head><body>"
        "<plaintext><title>Plaintext Title</title>"
        '<meta name="description" content="plaintext">',
    )
    plaintext_normalized = _normalize(plaintext_root)
    assert "Real Title" in plaintext_normalized
    assert "Plaintext Title" in plaintext_normalized
    assert "plaintext" in plaintext_normalized


def test_normalize_local_og_image_variants_and_escape_rejection(
    tmp_path: Path,
) -> None:
    """Local existing files resolve; missing/traversal/symlink/scripts fallback."""
    rel_root = _make_snapshot(
        tmp_path / "rel",
        (
            '<html><head><meta property="og:image" '
            'content="./images/card.png"></head><body></body></html>'
        ),
        files={"images/card.png": b"PNG"},
    )
    normalized = _normalize(rel_root)
    assert f'content="{ORIGIN}/p/{SESSION_ID}/images/card.png"' in normalized
    assert not (rel_root / SHARE_CARD_FILENAME).exists()
    assert (rel_root / FAVICON_FILENAME).is_file()

    root_relative = _make_snapshot(
        tmp_path / "rootrel",
        (
            '<html><head><meta property="og:image" '
            'content="/images/card.png"></head><body></body></html>'
        ),
        files={"images/card.png": b"PNG"},
    )
    normalized = _normalize(root_relative)
    assert f'content="{ORIGIN}/p/{SESSION_ID}/images/card.png"' in normalized

    bad_values = (
        "./missing.png",
        "../outside.png",
        "/images/../../outside.png",
        "%2e%2e/outside.png",
        "//evil.example/card.png",
        "javascript:alert(1)",
        "data:image/png;base64,AAAA",
        "https://evil.example",
    )
    for index, value in enumerate(bad_values):
        base = tmp_path / f"bad-{index}"
        if value == "https://evil.example":
            # Valid absolute http(s) URLs are always preserved as-is.
            root = _make_snapshot(
                base,
                (
                    f'<html><head><meta property="og:image" content="{value}">'
                    "</head><body></body></html>"
                ),
            )
            assert f'content="{value}"' in _normalize(root)
            continue
        root = _make_snapshot(
            base,
            (
                f'<html><head><meta property="og:image" content="{value}">'
                "</head><body></body></html>"
            ),
            files={"share-card.png": b"AUTHOR-CARD"},
        )
        normalized = _normalize(root)
        assert f'content="{ORIGIN}/p/{SESSION_ID}/share-card.png"' in normalized
        assert "javascript:" not in normalized
        assert "data:image" not in normalized
        assert (root / SHARE_CARD_FILENAME).read_bytes() == b"AUTHOR-CARD"

    symlink_root = _make_snapshot(
        tmp_path / "symlink",
        '<html><head><meta property="og:image" content="./images/card.png">'
        '<link rel="icon" href="./images/favicon.png"></head><body></body></html>',
        symlinks={"images": str(tmp_path)},
    )
    normalized = _normalize(symlink_root)
    assert f'content="{ORIGIN}/p/{SESSION_ID}/share-card.png"' in normalized
    assert 'href="./favicon.svg"' in normalized
    assert _extract(symlink_root).favicon_url == (
        f"{ORIGIN}/p/{SESSION_ID}/favicon.svg"
    )


def test_normalize_og_image_fallback_copy_and_symlink_asset_safety(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Fallback copy is safe; existing/invalid fallback entries are respected."""
    existing_root = _make_snapshot(
        tmp_path / "existing",
        "<html><head></head><body></body></html>",
        files={SHARE_CARD_FILENAME: b"AUTHOR-CARD", FAVICON_FILENAME: b"<svg>a</svg>"},
    )
    _normalize(existing_root)
    assert (existing_root / SHARE_CARD_FILENAME).read_bytes() == b"AUTHOR-CARD"
    assert (existing_root / FAVICON_FILENAME).read_bytes() == b"<svg>a</svg>"

    symlink_card = _make_snapshot(
        tmp_path / "symlink-card",
        "<html><head></head><body></body></html>",
        symlinks={SHARE_CARD_FILENAME: str(tmp_path / "outside.png")},
    )
    with pytest.raises(PublishMetaError):
        _normalize(symlink_card)
    assert (symlink_card / SHARE_CARD_FILENAME).is_symlink()

    directory_favicon = _make_snapshot(
        tmp_path / "dir-favicon",
        "<html><head></head><body></body></html>",
    )
    (directory_favicon / FAVICON_FILENAME).mkdir()
    with pytest.raises(PublishMetaError):
        _normalize(directory_favicon)

    # Platform default asset safety: missing, symlink, and oversized fail closed.
    missing_asset_root = _make_snapshot(
        tmp_path / "missing-asset",
        "<html><head></head><body></body></html>",
    )
    monkeypatch.setattr(
        publish_meta,
        "DEFAULT_SHARE_CARD_ASSET",
        tmp_path / "does-not-exist.png",
    )
    with pytest.raises(PublishMetaError):
        _normalize(missing_asset_root)
    assert not (missing_asset_root / SHARE_CARD_FILENAME).exists()

    symlink_asset = tmp_path / "link-card.png"
    symlink_asset.symlink_to(DEFAULT_SHARE_CARD_ASSET)
    monkeypatch.setattr(publish_meta, "DEFAULT_SHARE_CARD_ASSET", symlink_asset)
    with pytest.raises(PublishMetaError):
        _normalize(missing_asset_root)

    big_asset = tmp_path / "big.png"
    big_asset.write_bytes(b"x" * (PLATFORM_ASSET_MAX_BYTES + 1))
    monkeypatch.setattr(publish_meta, "DEFAULT_SHARE_CARD_ASSET", big_asset)
    with pytest.raises(PublishMetaError):
        _normalize(missing_asset_root)


def test_normalize_favicon_variants_and_removal(tmp_path: Path) -> None:
    """Valid icon variants are kept/normalized; extra icon links are removed."""
    root = _make_snapshot(
        tmp_path / "rootrel",
        (
            '<html><head><link rel="icon" type="image/png" href="/icons/fav.png">'
            '<link rel="icon" href="https://cdn.example/icon.png">'
            '<link rel="apple-touch-icon" href="/apple.png">'
            "</head><body></body></html>"
        ),
        files={"icons/fav.png": b"PNG"},
    )
    normalized = _normalize(root)
    assert '<link rel="icon" type="image/png" href="./icons/fav.png">' in normalized
    assert "cdn.example/icon.png" not in normalized
    assert '<link rel="apple-touch-icon" href="/apple.png">' in normalized
    assert not (root / FAVICON_FILENAME).exists()
    meta = _extract(root)
    assert meta.favicon_url == f"{ORIGIN}/p/{SESSION_ID}/icons/fav.png"

    relative = _make_snapshot(
        tmp_path / "relative",
        (
            '<html><head><link rel="icon" href="icons/fav.png">'
            "</head><body></body></html>"
        ),
        files={"icons/fav.png": b"PNG"},
    )
    normalized = _normalize(relative)
    assert 'href="icons/fav.png"' in normalized
    assert not (relative / FAVICON_FILENAME).exists()

    data_root = _make_snapshot(
        tmp_path / "data",
        '<html><head><link rel="shortcut icon" '
        'href="data:image/svg+xml,<svg/>"></head><body></body></html>',
    )
    normalized = _normalize(data_root)
    assert "data:image/svg+xml" in normalized
    assert not (data_root / FAVICON_FILENAME).exists()
    assert _extract(data_root).favicon_url is None

    external = _make_snapshot(
        tmp_path / "external",
        (
            '<html><head><link rel="icon" '
            'href="https://cdn.example/favicon.ico">'
            "</head><body></body></html>"
        ),
    )
    normalized = _normalize(external)
    assert 'href="https://cdn.example/favicon.ico"' in normalized
    assert not (external / FAVICON_FILENAME).exists()
    assert _extract(external).favicon_url == "https://cdn.example/favicon.ico"

    missing = _make_snapshot(
        tmp_path / "missing",
        (
            '<html><head><link rel="icon" href="./missing.ico">'
            "</head><body></body></html>"
        ),
    )
    normalized = _normalize(missing)
    assert '<link rel="icon" type="image/svg+xml" href="./favicon.svg">' in normalized
    assert (missing / FAVICON_FILENAME).is_file()
    assert "missing.ico" not in normalized

    traversal = _make_snapshot(
        tmp_path / "traversal",
        (
            '<html><head><link rel="icon" href="/../outside.ico">'
            "</head><body></body></html>"
        ),
    )
    normalized = _normalize(traversal)
    assert 'href="./favicon.svg"' in normalized


def test_normalize_is_idempotent_and_extracts_consistent_metadata(
    tmp_path: Path,
) -> None:
    """Repeated normalization produces identical bytes and stable metadata."""
    root = _make_snapshot(
        tmp_path,
        (
            "<!doctype html><html><head>"
            '<meta charset="utf-8"><title>Shop &amp; Tea</title>'
            '<meta name="description" content="Fresh tea">'
            "</head><body></body></html>"
        ),
    )
    first = _normalize(root)
    first_assets = {
        name: (root / name).read_bytes()
        for name in (SHARE_CARD_FILENAME, FAVICON_FILENAME)
    }
    second = _normalize(root)
    assert second == first
    for name, content in first_assets.items():
        assert (root / name).read_bytes() == content
    meta = _extract(root)
    assert meta.title == "Shop & Tea"
    assert meta.description == "Fresh tea"
    assert meta.image_url == f"{ORIGIN}/p/{SESSION_ID}/share-card.png"
    assert meta.favicon_url == f"{ORIGIN}/p/{SESSION_ID}/favicon.svg"
    assert sorted(p.name for p in root.iterdir()) == sorted(
        [FAVICON_FILENAME, SHARE_CARD_FILENAME, "index.html"],
    )


def test_extract_legacy_snapshot_rules(tmp_path: Path) -> None:
    """Legacy snapshots fall back safely and preserve external metadata."""
    external = _make_snapshot(
        tmp_path / "external",
        (
            "<html><head><title>Legacy &amp; Site</title>"
            '<meta property="og:image" content="https://cdn.example/card.png">'
            '<link rel="icon" href="https://cdn.example/favicon.ico">'
            "</head></html>"
        ),
    )
    assert _extract(external) == ShareMetadata(
        title="Legacy & Site",
        description="Legacy & Site — website built with Aether.",
        image_url="https://cdn.example/card.png",
        favicon_url="https://cdn.example/favicon.ico",
    )

    missing = _make_snapshot(
        tmp_path / "missing",
        (
            "<html><head>"
            '<meta name="description" content="A minimal Vite + React starter site">'
            "<title>Starter Site</title>"
            '<meta property="og:image" content="./missing.png">'
            '<link rel="icon" href="./missing.ico">'
            "</head></html>"
        ),
    )
    assert _extract(missing, session_title="Session Name") == ShareMetadata(
        title="Session Name",
        description="Session Name — website built with Aether.",
        image_url=None,
        favicon_url=None,
    )

    data_favicon = _make_snapshot(
        tmp_path / "data-favicon",
        (
            "<html><head><title>Data</title>"
            '<link rel="icon" href="data:image/png;base64,AAAA">'
            '<meta property="og:image" content="javascript:alert(1)">'
            "</head></html>"
        ),
    )
    assert _extract(data_favicon).favicon_url is None
    assert _extract(data_favicon).image_url is None

    own_missing = _make_snapshot(
        tmp_path / "own-missing",
        (
            "<html><head><title>Own</title>"
            f'<meta property="og:image" '
            f'content="{ORIGIN}/p/{SESSION_ID}/share-card.png">'
            f'<link rel="icon" href="{ORIGIN}/p/{SESSION_ID}/favicon.svg">'
            "</head></html>"
        ),
    )
    assert _extract(own_missing).image_url is None
    assert _extract(own_missing).favicon_url is None

    local_present = _make_snapshot(
        tmp_path / "local-present",
        (
            "<html><head><title>Local</title>"
            '<meta property="og:image" content="./images/card.png">'
            '<link rel="icon" href="/icons/fav.ico">'
            "</head></html>"
        ),
        files={"images/card.png": b"CARD", "icons/fav.ico": b"ICO"},
    )
    local_meta = _extract(local_present)
    assert local_meta.image_url == (f"{ORIGIN}/p/{SESSION_ID}/images/card.png")
    assert local_meta.favicon_url == (f"{ORIGIN}/p/{SESSION_ID}/icons/fav.ico")

    own_present = _make_snapshot(
        tmp_path / "own-present",
        ("<html><head><title>Own</title></head></html>"),
        files={SHARE_CARD_FILENAME: b"CARD", FAVICON_FILENAME: b"<svg/>"},
    )
    assert _extract(own_present).image_url == (
        f"{ORIGIN}/p/{SESSION_ID}/share-card.png"
    )
    assert _extract(own_present).favicon_url == (f"{ORIGIN}/p/{SESSION_ID}/favicon.svg")


def test_extract_read_cap_and_unreadable_snapshot(tmp_path: Path) -> None:
    """Index reads are capped at 512 KiB; unreadable/missing files fall back."""
    big = _make_snapshot(
        tmp_path / "big",
        "<html><head><title>Before Cap</title>"
        + ("<!--" + "x" * (513 * 1024) + "-->")
        + "<title>After Cap</title></head></html>",
    )
    meta = _extract(big, session_title="Session Name")
    assert meta.title == "Before Cap"
    assert meta.description == "Before Cap — website built with Aether."

    after_only = _make_snapshot(
        tmp_path / "after",
        "<html><head>"
        + ("<!--" + "x" * (513 * 1024) + "-->")
        + "<title>After Cap</title></head></html>",
    )
    meta_after = _extract(after_only, session_title="Session Name")
    assert meta_after.title == "Session Name"

    invalid = _make_snapshot(tmp_path / "invalid", "<html></html>")
    (invalid / "index.html").write_bytes(b"\xff\xfe<html>")
    assert _extract(invalid, session_title="Session Name") == ShareMetadata(
        title="Session Name",
        description="Session Name — website built with Aether.",
        image_url=None,
        favicon_url=None,
    )

    missing = tmp_path / "missing-snapshot"
    missing.mkdir()
    assert _extract(missing, session_title="Session Name").title == "Session Name"

    symlink_index = _make_snapshot(tmp_path / "symlink-index", "<html></html>")
    real_index = tmp_path / "real-index.html"
    real_index.write_text("<title>Outside</title>", encoding="utf-8")
    (symlink_index / "index.html").unlink()
    (symlink_index / "index.html").symlink_to(real_index)
    assert _extract(symlink_index, session_title="Session Name").title == (
        "Session Name"
    )


def test_extract_utf8_cap_boundary_normalized_keeps_metadata_and_assets(
    tmp_path: Path,
) -> None:
    """Normalized >512 KiB index cut mid-code-point keeps metadata/assets."""
    root = tmp_path / "snapshot"
    root.mkdir()
    (root / "index.html").write_text(
        (
            "<!doctype html><html><head><title>早期标题</title>"
            '<meta name="description" content="边界描述">'
            "</head><body>__BOUNDARY_FILLER__</body></html>"
        ),
        encoding="utf-8",
    )
    normalize_publish_file(
        root / "index.html",
        session_id=SESSION_ID,
        session_title="Session Fallback",
        public_origin=ORIGIN,
    )
    normalized = (root / "index.html").read_text(encoding="utf-8")
    assert "早期标题" in normalized[:4096]
    raw = _write_marked_index_with_char_at_cap(
        root,
        normalized,
        char="中",
        offset_parts=1,
    )
    assert (
        raw[SHARE_INDEX_READ_CAP_BYTES - 1 : SHARE_INDEX_READ_CAP_BYTES + 2]
        == "中".encode()
    )
    assert len(raw) > SHARE_INDEX_READ_CAP_BYTES
    assert (root / SHARE_CARD_FILENAME).is_file()
    assert (root / FAVICON_FILENAME).is_file()
    text = read_published_index_text(root)
    assert text is not None
    assert "早期标题" in text[:4096]
    meta = _extract(root, session_title="Session Fallback")
    assert meta.title == "早期标题"
    assert meta.description == "边界描述"
    assert meta.image_url == f"{ORIGIN}/p/{SESSION_ID}/share-card.png"
    assert meta.favicon_url == f"{ORIGIN}/p/{SESSION_ID}/favicon.svg"


def test_extract_utf8_cap_boundary_legacy_keeps_metadata_and_root_assets(
    tmp_path: Path,
) -> None:
    """Legacy >512 KiB index cut mid-code-point keeps metadata and root assets."""
    root = tmp_path / "snapshot"
    root.mkdir()
    (root / SHARE_CARD_FILENAME).write_bytes(b"CARD")
    (root / FAVICON_FILENAME).write_bytes(b"<svg/>")
    template = (
        "<html><head><title>早期标题</title>"
        '<meta name="description" content="旧版描述">'
        "</head><body>__BOUNDARY_FILLER__</body></html>"
    )
    raw = _write_marked_index_with_char_at_cap(
        root,
        template,
        char="中",
        offset_parts=1,
    )
    assert (
        raw[SHARE_INDEX_READ_CAP_BYTES - 1 : SHARE_INDEX_READ_CAP_BYTES + 2]
        == "中".encode()
    )
    text = read_published_index_text(root)
    assert text is not None
    meta = _extract(root, session_title="Session Fallback")
    assert meta.title == "早期标题"
    assert meta.description == "旧版描述"
    assert meta.image_url == f"{ORIGIN}/p/{SESSION_ID}/share-card.png"
    assert meta.favicon_url == f"{ORIGIN}/p/{SESSION_ID}/favicon.svg"


def test_extract_ascii_cap_boundary_keeps_metadata_and_root_assets(
    tmp_path: Path,
) -> None:
    """ASCII >512 KiB index still extracts metadata and root fallback assets."""
    root = tmp_path / "snapshot"
    root.mkdir()
    (root / SHARE_CARD_FILENAME).write_bytes(b"CARD")
    (root / FAVICON_FILENAME).write_bytes(b"<svg/>")
    template = (
        "<html><head><title>ASCII Title</title>"
        '<meta name="description" content="ASCII description">'
        "</head><body>__BOUNDARY_FILLER__</body></html>"
    )
    raw = _write_marked_index_with_char_at_cap(
        root,
        template,
        char="a",
        offset_parts=0,
    )
    assert raw[SHARE_INDEX_READ_CAP_BYTES : SHARE_INDEX_READ_CAP_BYTES + 1] == b"a"
    assert read_published_index_text(root) is not None
    meta = _extract(root, session_title="Session Fallback")
    assert meta.title == "ASCII Title"
    assert meta.description == "ASCII description"
    assert meta.image_url == f"{ORIGIN}/p/{SESSION_ID}/share-card.png"
    assert meta.favicon_url == f"{ORIGIN}/p/{SESSION_ID}/favicon.svg"


@pytest.mark.parametrize("char", ["é", "中", "😀"])
def test_read_published_index_text_handles_incomplete_utf8_cap_variants(
    tmp_path: Path,
    char: str,
) -> None:
    """Bounded prefix decode drops only an incomplete trailing UTF-8 sequence."""
    char_bytes = char.encode("utf-8")
    cap = 128
    template = (
        "<html><head><title>早期</title></head><body>__BOUNDARY_FILLER__</body></html>"
    )
    for offset in range(len(char_bytes)):
        root = tmp_path / f"case-{len(char_bytes)}-{offset}"
        root.mkdir()
        raw = _write_marked_index_with_char_at_cap(
            root,
            template,
            char=char,
            offset_parts=offset,
            cap=cap,
        )
        text = read_published_index_text(root, cap_bytes=cap)
        assert text is not None
        assert text == raw[: cap - offset].decode("utf-8")


@pytest.mark.parametrize("char", ["é", "中", "😀"])
def test_read_published_index_text_default_cap_utf8_splits(
    tmp_path: Path,
    char: str,
) -> None:
    """Default 512 KiB cap split inside 2/3/4-byte chars still yields text."""
    root = tmp_path / f"snapshot-{len(char.encode('utf-8'))}"
    root.mkdir()
    template = (
        "<html><head><title>早期标题</title></head>"
        "<body>__BOUNDARY_FILLER__</body></html>"
    )
    _write_marked_index_with_char_at_cap(
        root,
        template,
        char=char,
        offset_parts=1,
    )
    text = read_published_index_text(root)
    assert text is not None
    assert "早期标题" in text[:4096]


def test_extract_missing_or_unreadable_index_uses_root_asset_fallbacks(
    tmp_path: Path,
) -> None:
    """Missing/unreadable index keeps root share-card/favicon URL fallbacks."""
    invalid_root = _make_snapshot(
        tmp_path / "invalid",
        "<html></html>",
        files={SHARE_CARD_FILENAME: b"CARD", FAVICON_FILENAME: b"<svg/>"},
    )
    (invalid_root / "index.html").write_bytes(b"\xff\xfe<html>")
    assert read_published_index_text(invalid_root) is None
    meta = _extract(invalid_root, session_title="Session Fallback")
    assert meta.title == "Session Fallback"
    assert meta.description == "Session Fallback — website built with Aether."
    assert meta.image_url == f"{ORIGIN}/p/{SESSION_ID}/share-card.png"
    assert meta.favicon_url == f"{ORIGIN}/p/{SESSION_ID}/favicon.svg"

    symlink_root = _make_snapshot(
        tmp_path / "symlink",
        "<html></html>",
        files={SHARE_CARD_FILENAME: b"CARD", FAVICON_FILENAME: b"<svg/>"},
    )
    outside = tmp_path / "outside-index.html"
    outside.write_text("<title>Outside</title>", encoding="utf-8")
    (symlink_root / "index.html").unlink()
    (symlink_root / "index.html").symlink_to(outside)
    assert read_published_index_text(symlink_root) is None
    symlink_meta = _extract(symlink_root, session_title="Session Fallback")
    assert symlink_meta.title == "Session Fallback"
    assert symlink_meta.image_url == f"{ORIGIN}/p/{SESSION_ID}/share-card.png"
    assert symlink_meta.favicon_url == f"{ORIGIN}/p/{SESSION_ID}/favicon.svg"

    missing_with_assets = tmp_path / "missing-with-assets"
    missing_with_assets.mkdir()
    (missing_with_assets / SHARE_CARD_FILENAME).write_bytes(b"CARD")
    (missing_with_assets / FAVICON_FILENAME).write_bytes(b"<svg/>")
    missing_meta = _extract(missing_with_assets, session_title="Session Fallback")
    assert missing_meta.title == "Session Fallback"
    assert missing_meta.image_url == f"{ORIGIN}/p/{SESSION_ID}/share-card.png"
    assert missing_meta.favicon_url == f"{ORIGIN}/p/{SESSION_ID}/favicon.svg"

    missing_empty = tmp_path / "missing-empty"
    missing_empty.mkdir()
    empty_meta = _extract(missing_empty, session_title="Session Fallback")
    assert empty_meta.title == "Session Fallback"
    assert empty_meta.image_url is None
    assert empty_meta.favicon_url is None


@pytest.mark.parametrize("comment", ["<!-->", "<!--->"])
def test_normalize_handles_abrupt_empty_comment(
    tmp_path: Path,
    comment: str,
) -> None:
    """HTML5 abrupt empty comments close before following metadata."""
    root = _make_snapshot(
        tmp_path,
        (
            f"<html><head>{comment}<title>Abrupt Real</title>"
            '<meta name="description" content="Abrupt description">'
            "</head><body></body></html>"
        ),
    )
    normalized = _normalize(root)
    _assert_canonical_metadata(
        normalized,
        "Abrupt Real",
        "Abrupt description",
        f"{ORIGIN}/p/{SESSION_ID}/share-card.png",
        "./favicon.svg",
    )
    assert normalized.lower().count("<title") == 1
    assert normalized.count('name="description"') == 1


def test_normalize_handles_raw_text_end_tag_with_attributes(tmp_path: Path) -> None:
    """Raw-text end tags with attributes close like HTML5 browsers."""
    root = _make_snapshot(
        tmp_path,
        (
            "<html><head><script>var s = '<title>Fake</title>';</script foo>"
            "<title>After Raw End</title>"
            '<meta name="description" content="After raw description">'
            "</head><body></body></html>"
        ),
    )
    normalized = _normalize(root)
    _assert_canonical_metadata(
        normalized,
        "After Raw End",
        "After raw description",
        f"{ORIGIN}/p/{SESSION_ID}/share-card.png",
        "./favicon.svg",
    )
    assert "<title>Fake</title>" in normalized
    assert normalized.count('name="description"') == 1
    assert normalized.count("<title>After Raw End</title>") == 1


def test_platform_assets_are_valid() -> None:
    """Platform fallback share card is a valid 1200x630 PNG; favicon is SVG."""
    png = DEFAULT_SHARE_CARD_ASSET.read_bytes()
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    width, height, bit_depth, color_type = (
        int.from_bytes(png[16:20], "big"),
        int.from_bytes(png[20:24], "big"),
        png[24],
        png[25],
    )
    assert (width, height) == (1200, 630)
    assert bit_depth == 8
    assert color_type == 2
    assert png.endswith(b"\x00\x00\x00\x00IEND\xaeB`\x82")
    favicon = DEFAULT_FAVICON_ASSET.read_text(encoding="utf-8")
    assert favicon.lstrip().startswith("<svg")
    assert 'xmlns="http://www.w3.org/2000/svg"' in favicon
    assert "viewBox=" in favicon


class _SharePublishClient(FakePublishClient):
    """Fake worker writing configurable staging HTML/files/symlinks."""

    def __init__(
        self,
        workspace_service: Any,
        index_html: str,
        *,
        files: dict[str, bytes] | None = None,
        symlinks: dict[str, str] | None = None,
    ) -> None:
        super().__init__(workspace_service)
        self.index_html = index_html
        self.files = dict(files or {})
        self.symlinks = dict(symlinks or {})

    def configure(
        self,
        index_html: str,
        *,
        files: dict[str, bytes] | None = None,
        symlinks: dict[str, str] | None = None,
    ) -> None:
        self.index_html = index_html
        self.files = dict(files or {})
        self.symlinks = dict(symlinks or {})

    def _write_staging(self, metadata: Any, *, include_index: bool) -> None:
        parsed = uuid.UUID(metadata.session_id)
        staging_root = self._workspace.staging_root()
        staging_root.mkdir(parents=True, exist_ok=True)
        staging_path = self._workspace.staging_path(parsed)
        cleanup_staging_path(staging_path)
        staging_path.mkdir(parents=True, exist_ok=True)
        (staging_path / "assets").mkdir()
        (staging_path / "assets" / "app.js").write_text(
            f"console.log('{metadata.version}');",
            encoding="utf-8",
        )
        if include_index:
            (staging_path / "index.html").write_text(
                self.index_html,
                encoding="utf-8",
            )
        for relative, content in self.files.items():
            path = staging_path / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        for relative, target in self.symlinks.items():
            path = staging_path / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(target)


async def _make_share_app(
    index_html: str,
    *,
    files: dict[str, bytes] | None = None,
    symlinks: dict[str, str] | None = None,
) -> tuple[Any, _SharePublishClient, Any]:
    app, _old_publish = await make_feature_app()
    publish_client = _SharePublishClient(
        app.state.workspace_service,
        index_html,
        files=files,
        symlinks=symlinks,
    )
    app.state.publish_client = publish_client
    return app, publish_client, lifespan_setup


async def _publish_and_wait(
    client: AsyncClient,
    session_id: str,
    *,
    expected: str = "idle",
) -> dict[str, Any]:
    response = await client.post(f"/api/sessions/{session_id}/publish")
    assert response.status_code == 202

    async def _check() -> Any:
        current = await client.get(f"/api/sessions/{session_id}")
        if current.status_code != 200:
            return None
        payload = current.json()
        return payload if payload["status"] == expected else None

    await poll_until_async(_check)
    session = await client.get(f"/api/sessions/{session_id}")
    assert session.status_code == 200
    return session.json()


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    tree: dict[str, bytes] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            tree[str(path.relative_to(root))] = path.read_bytes()
    return tree


@pytest.mark.anyio
async def test_publish_pipeline_normalizes_serves_and_keeps_alias(
    isolated_data_dir: Path,
) -> None:
    """Publishing normalizes staged index/assets and serves via default+alias."""
    html = (
        "<!doctype html><html><head>"
        "<title>Starter Site</title>"
        '<meta name="description" content="A minimal Vite + React starter site">'
        '<meta property="og:image" content="./images/card.png">'
        '<link rel="icon" type="image/png" href="/icons/fav.png">'
        '</head><body><div id="root"></div></body></html>'
    )
    app, publish_client, lifespan_factory = await _make_share_app(
        html,
        files={"images/card.png": b"CARD", "icons/fav.png": b"FAV"},
    )
    async with (
        lifespan_factory(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        created = await client.post("/api/sessions", json={"title": "Petal & Pine"})
        assert created.status_code == 201
        session_id = created.json()["id"]
        config = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["petal-pine"]},
        )
        assert config.status_code == 200
        over_max = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["petal-pine", "shop"]},
        )
        assert over_max.status_code == 400
        assert over_max.json()["error"]["code"] == "invalid_request"
        session = await _publish_and_wait(client, session_id)
        assert session["status"] == "idle"
        published_root = isolated_data_dir / "published"
        snapshot = published_root / session_id
        index_text = (snapshot / "index.html").read_text(encoding="utf-8")
        expected_image = f"{ORIGIN}/p/{session_id}/images/card.png"
        _assert_canonical_metadata(
            index_text,
            "Petal & Pine",
            "Petal & Pine — website built with Aether.",
            expected_image,
            "./icons/fav.png",
            session_id=session_id,
        )
        assert "<title>Starter Site</title>" not in index_text
        assert "A minimal Vite + React starter site" not in index_text
        assert (snapshot / "images/card.png").read_bytes() == b"CARD"
        assert (snapshot / "icons/fav.png").read_bytes() == b"FAV"
        assert not (snapshot / SHARE_CARD_FILENAME).exists()
        assert not (snapshot / FAVICON_FILENAME).exists()
        alias_link = published_root / "petal-pine"
        assert alias_link.is_symlink()
        assert alias_link.readlink().as_posix() == session_id
        assert (alias_link / "index.html").read_text(encoding="utf-8") == index_text
        assert not (published_root / "shop").exists()

        share = await client.get(f"/api/sessions/{session_id}/share")
        assert share.status_code == 200
        assert share.headers["cache-control"] == "no-store"
        payload = share.json()
        assert payload["published"] is True
        assert payload["title"] == "Petal & Pine"
        assert payload["description"] == "Petal & Pine — website built with Aether."
        assert payload["image_url"] == expected_image
        assert payload["favicon_url"] == (f"{ORIGIN}/p/{session_id}/icons/fav.png")
        assert payload["urls"] == [
            {
                "name": "petal-pine",
                "url": f"{ORIGIN}/p/petal-pine/",
                "is_default": False,
            },
            {
                "name": session_id,
                "url": f"{ORIGIN}/p/{session_id}/",
                "is_default": True,
            },
        ]

        # Republish starter placeholders: fallback copy + fresh snapshot.
        publish_client.configure(
            "<!doctype html><html><head><title>Starter Site</title>"
            '<meta name="description" content="A minimal Vite + React starter site">'
            "</head><body>second</body></html>",
        )
        second = await _publish_and_wait(client, session_id)
        assert second["status"] == "idle"
        index_second = (snapshot / "index.html").read_text(encoding="utf-8")
        expected_fallback = f"{ORIGIN}/p/{session_id}/share-card.png"
        _assert_canonical_metadata(
            index_second,
            "Petal & Pine",
            "Petal & Pine — website built with Aether.",
            expected_fallback,
            "./favicon.svg",
            session_id=session_id,
        )
        assert (snapshot / SHARE_CARD_FILENAME).read_bytes() == (
            DEFAULT_SHARE_CARD_ASSET.read_bytes()
        )
        assert (snapshot / FAVICON_FILENAME).read_bytes() == (
            DEFAULT_FAVICON_ASSET.read_bytes()
        )
        assert not (snapshot / "images").exists()


@pytest.mark.anyio
async def test_publish_normalization_failure_rolls_back_previous_snapshot(
    isolated_data_dir: Path,
) -> None:
    """A normalization failure leaves prior snapshot/publish.json/aliases intact."""
    first_html = (
        "<html><head><title>First Site</title>"
        '<meta name="description" content="First description">'
        "</head><body>first</body></html>"
    )
    app, publish_client, lifespan_factory = await _make_share_app(first_html)
    async with (
        lifespan_factory(app),
        authenticated_async_client(
            transport=ASGITransport(app=app),
            base_url="http://test",
            timeout=5.0,
        ) as client,
    ):
        created = await client.post("/api/sessions", json={"title": "Session Title"})
        session_id = created.json()["id"]
        put = await client.put(
            f"/api/sessions/{session_id}/config",
            json={"route_names": ["keep-alias"]},
        )
        assert put.status_code == 200
        first = await _publish_and_wait(client, session_id)
        assert first["status"] == "idle"
        assert first["published_url"] == f"{ORIGIN}/p/{session_id}/"
        published_root = isolated_data_dir / "published"
        snapshot = published_root / session_id
        index_before = (snapshot / "index.html").read_bytes()
        tree_before = _snapshot_tree(snapshot)
        publish_json = isolated_data_dir / "workspaces" / session_id / "publish.json"
        publish_json_before = publish_json.read_bytes()
        alias = published_root / "keep-alias"
        assert alias.is_symlink()

        # Second build trips normalization on a symlinked fallback favicon.
        publish_client.configure(
            "<html><head><title>Second</title></head><body>second</body></html>",
            symlinks={FAVICON_FILENAME: str(isolated_data_dir / "outside.svg")},
        )
        failed = await _publish_and_wait(client, session_id, expected="failed")
        assert failed["status"] == "failed"
        assert failed["last_error"]
        assert failed["published_url"] == first["published_url"]
        assert failed["published_at"] == first["published_at"]
        assert (snapshot / "index.html").read_bytes() == index_before
        assert _snapshot_tree(snapshot) == tree_before
        assert publish_json.read_bytes() == publish_json_before
        assert alias.is_symlink()
        assert alias.readlink().as_posix() == session_id
        assert not (isolated_data_dir / "staging" / session_id).exists()


_RAW_TEXT_ELEMENTS = (
    "script",
    "style",
    "textarea",
    "title",
    "xmp",
    "iframe",
    "noembed",
    "noframes",
    "noscript",
)
_MALFORMED_RAW_TEXT_END_SUFFIXES = (
    "\u00a0>",
    '\u00a0 data-x="1">',
    "\u2003>",
    "\u2028>",
    "\u000b>",
)
_VALID_ASCII_RAW_TEXT_END_SUFFIXES = (
    ">",
    " >",
    "\t>",
    "\n>",
    "\r>",
    "\f>",
    ' data-x="1">',
    "/>",
)


def _raw_inner_payload(element: str, *, include_evil_metadata: bool) -> str:
    """Build lookalike metadata placed inside malformed raw-text content."""
    fake_title = "" if element == "title" else f"<title>Fake {element} Title</title>"
    if not include_evil_metadata:
        return fake_title
    return (
        f"{fake_title}"
        f'<meta name="description" content="Fake {element} description">'
        f'<meta property="og:image" content="https://evil.example/{element}.png">'
        f'<link rel="icon" href="https://evil.example/{element}.ico">'
        f'<meta name="atoms-session-id" content="raw-fake-{element}">'
    )


@pytest.mark.parametrize("element", _RAW_TEXT_ELEMENTS)
@pytest.mark.parametrize("suffix", _MALFORMED_RAW_TEXT_END_SUFFIXES)
def test_normalize_ignores_malformed_unicode_raw_text_end_tags(
    tmp_path: Path,
    element: str,
    suffix: str,
) -> None:
    """Malformed Unicode/VT raw-text end tags never expose inner markup."""
    raw_payload = _raw_inner_payload(element, include_evil_metadata=True)
    raw_element = (
        f"<{element}>RAW_PREFIX</{element}{suffix}{raw_payload}RAW_MIDDLE</{element}>"
    )
    html = (
        "<!doctype html><!-- lead --><html><head>"
        "<title>Real Title</title>"
        '<meta name="description" content="Real description">'
        "</head><body>"
        f"{raw_element}<p>after real close</p>"
        "</body></html>"
    )
    root = _make_snapshot(tmp_path, html)
    normalized = _normalize(root)
    assert normalized.startswith("<!doctype html><!-- lead --><html><head>")
    if element == "title":
        outer_doc = normalized
    else:
        assert raw_element in normalized
        outer_doc = normalized.replace(raw_element, "", 1)
    assert "evil.example" not in outer_doc
    assert "raw-fake-" not in outer_doc
    assert "Fake title description" not in outer_doc
    assert "<p>after real close</p>" in normalized
    _assert_canonical_metadata(
        normalized,
        "Real Title",
        "Real description",
        f"{ORIGIN}/p/{SESSION_ID}/share-card.png",
        "./favicon.svg",
    )
    assert _normalize(root) == normalized
    assert _extract(root) == ShareMetadata(
        title="Real Title",
        description="Real description",
        image_url=f"{ORIGIN}/p/{SESSION_ID}/share-card.png",
        favicon_url=f"{ORIGIN}/p/{SESSION_ID}/favicon.svg",
    )


@pytest.mark.parametrize("element", _RAW_TEXT_ELEMENTS)
@pytest.mark.parametrize("suffix", _MALFORMED_RAW_TEXT_END_SUFFIXES)
def test_extract_ignores_malformed_unicode_raw_text_end_tags(
    tmp_path: Path,
    element: str,
    suffix: str,
) -> None:
    """Legacy extraction ignores metadata inside malformed raw-text content."""
    raw_payload = _raw_inner_payload(element, include_evil_metadata=True)
    html = (
        "<!doctype html><!-- lead --><html><head>"
        "<title>Real Title</title>"
        '<meta name="description" content="Real description">'
        "</head><body>"
        f"<{element}>RAW_PREFIX</{element}{suffix}"
        f"{raw_payload}RAW_MIDDLE</{element}>"
        "<p>after</p></body></html>"
    )
    root = _make_snapshot(
        tmp_path,
        html,
        files={SHARE_CARD_FILENAME: b"CARD", FAVICON_FILENAME: b"<svg/>"},
    )
    meta = _extract(root, session_title="Session Fallback")
    assert meta == ShareMetadata(
        title="Real Title",
        description="Real description",
        image_url=f"{ORIGIN}/p/{SESSION_ID}/share-card.png",
        favicon_url=f"{ORIGIN}/p/{SESSION_ID}/favicon.svg",
    )


@pytest.mark.parametrize(
    "malformed_suffix",
    ("\u00a0", '\u00a0 data-x="1"', "\u2003"),
)
def test_script_malformed_unicode_end_tag_keeps_inner_metadata_raw(
    tmp_path: Path,
    malformed_suffix: str,
) -> None:
    """A malformed script end tag does not close; the next real one does."""
    raw_script = (
        "<script>"
        f"var malformed = '</script{malformed_suffix}>';"
        "<title>Fake Script Title</title>"
        '<meta name="description" content="Fake script description">'
        '<meta property="og:image" content="https://evil.example/fake-script.png">'
        '<link rel="icon" href="https://evil.example/fake-script.ico">'
        "</script>"
    )
    html = (
        "<!doctype html><!-- keep --><html><head></head><body>"
        f"{raw_script}"
        "<title>Real After Script Close</title>"
        '<meta name="description" content="Real after script description">'
        "</body></html>"
    )
    root = _make_snapshot(tmp_path, html)
    normalized = _normalize(root)
    assert normalized.startswith("<!doctype html><!-- keep --><html><head>")
    assert raw_script in normalized
    assert "<title>Fake Script Title</title>" in raw_script
    assert "evil.example" not in normalized.replace(raw_script, "", 1)
    _assert_canonical_metadata(
        normalized,
        "Real After Script Close",
        "Real after script description",
        f"{ORIGIN}/p/{SESSION_ID}/share-card.png",
        "./favicon.svg",
    )
    assert _normalize(root) == normalized
    assert _extract(root) == ShareMetadata(
        title="Real After Script Close",
        description="Real after script description",
        image_url=f"{ORIGIN}/p/{SESSION_ID}/share-card.png",
        favicon_url=f"{ORIGIN}/p/{SESSION_ID}/favicon.svg",
    )


@pytest.mark.parametrize("element", _RAW_TEXT_ELEMENTS)
@pytest.mark.parametrize("suffix", _VALID_ASCII_RAW_TEXT_END_SUFFIXES)
def test_normalize_valid_ascii_raw_text_end_tags_still_close(
    tmp_path: Path,
    element: str,
    suffix: str,
) -> None:
    """ASCII whitespace, `/`, `>` and end-tag attributes still close raw text."""
    raw_content = "Starter Site" if element == "title" else "RAW_CONTENT"
    raw_element = f"<{element}>{raw_content}</{element}{suffix}"
    html = (
        "<!doctype html><!-- keep --><html><head></head><body>"
        f"{raw_element}"
        "<title>After Close Title</title>"
        '<meta name="description" content="After close description">'
        "</body></html>"
    )
    root = _make_snapshot(tmp_path, html)
    normalized = _normalize(root)
    assert normalized.startswith("<!doctype html><!-- keep --><html><head>")
    if element != "title":
        raw_normalized = (root / "index.html").read_bytes().decode("utf-8")
        assert raw_element in raw_normalized
    _assert_canonical_metadata(
        normalized,
        "After Close Title",
        "After close description",
        f"{ORIGIN}/p/{SESSION_ID}/share-card.png",
        "./favicon.svg",
    )
    assert _extract(root) == ShareMetadata(
        title="After Close Title",
        description="After close description",
        image_url=f"{ORIGIN}/p/{SESSION_ID}/share-card.png",
        favicon_url=f"{ORIGIN}/p/{SESSION_ID}/favicon.svg",
    )


@pytest.mark.parametrize("element", _RAW_TEXT_ELEMENTS)
def test_normalize_raw_text_end_tag_name_is_ascii_case_insensitive(
    tmp_path: Path,
    element: str,
) -> None:
    """Uppercase ASCII raw-text end tags still close the raw-text element."""
    raw_content = "Starter Site" if element == "title" else "RAW_CONTENT"
    raw_element = f"<{element}>{raw_content}</{element.upper()}>"
    html = (
        "<!doctype html><html><head></head><body>"
        f"{raw_element}"
        "<title>Upper Close Title</title>"
        '<meta name="description" content="Upper close description">'
        "</body></html>"
    )
    root = _make_snapshot(tmp_path, html)
    normalized = _normalize(root)
    if element != "title":
        assert raw_element in normalized
    _assert_canonical_metadata(
        normalized,
        "Upper Close Title",
        "Upper close description",
        f"{ORIGIN}/p/{SESSION_ID}/share-card.png",
        "./favicon.svg",
    )
