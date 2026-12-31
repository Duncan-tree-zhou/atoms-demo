"""Publish-time HTML metadata/asset normalization and extraction.

The publish pipeline stamps the session id meta tag and normalizes share/SEO
metadata and fallback assets in the staged snapshot before the atomic swap.
The same tag-aware scanning rules are shared by read-only `GET
/api/sessions/{id}/share` metadata extraction.
"""

import codecs
import contextlib
import html
import os
import re
import secrets
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from atoms_backend.constants import DEFAULT_SESSION_TITLE, SESSION_META_NAME

_TEMP_TOKEN_BYTES = 8
_TAG_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9:-]*")
_RAW_TEXT_ELEMENTS = frozenset(
    {
        "script",
        "style",
        "textarea",
        "title",
        "xmp",
        "iframe",
        "noembed",
        "noframes",
        "noscript",
    },
)
_RAW_TEXT_TO_EOF_ELEMENTS = frozenset({"plaintext"})
# HTML5 end-tag delimiter: ASCII whitespace (tab, LF, FF, CR, space) or `/`/`>`.
# Unicode whitespace (NBSP U+00A0, U+2000-U+200A, U+2028/U+2029, ...) and
# vertical tab U+000B are not valid raw-text end-tag delimiters.
_RAW_TEXT_END_TAG_LOOKAHEAD = r"[\t\n\f\r />]"
_RAW_TEXT_CLOSING_START_PATTERNS = {
    name: re.compile(
        rf"</{name}(?={_RAW_TEXT_END_TAG_LOOKAHEAD})",
        re.IGNORECASE | re.ASCII,
    )
    for name in _RAW_TEXT_ELEMENTS
}


class PublishMetaError(RuntimeError):
    """Raised when the session meta tag cannot be injected safely."""


@dataclass(frozen=True, slots=True)
class _Tag:
    """One parsed HTML tag span."""

    start: int
    end: int
    name: str
    attrs_text: str
    closing: bool
    raw_content_end: int | None = None
    raw_closing_end: int | None = None


def _find_comment_end(text: str, start: int) -> int:
    """Return the end offset of an HTML comment starting at ``<!--``.

    Handles HTML5 abrupt empty comments (``<!-->`` / ``<!--->``) and
    ``--!>`` comment-end bang syntax in addition to normal ``-->``.
    """
    after_open = start + 4
    if text.startswith(">", after_open):
        return after_open + 1
    if text.startswith("->", after_open):
        return after_open + 2
    candidates: list[int] = []
    normal_end = text.find("-->", after_open)
    if normal_end >= 0:
        candidates.append(normal_end + 3)
    bang_end = text.find("--!>", after_open)
    if bang_end >= 0:
        candidates.append(bang_end + 4)
    if not candidates:
        return len(text)
    return min(candidates)


def _find_raw_text_closing(
    text: str,
    name: str,
    start: int,
) -> tuple[int, int] | None:
    """Find a raw-text end tag, allowing HTML5-style end-tag attributes."""
    match = _RAW_TEXT_CLOSING_START_PATTERNS[name].search(text, start)
    if match is None:
        return None
    tag_end = _find_tag_end(text, match.end())
    if tag_end < 0:
        return None
    return match.start(), tag_end + 1


def _iter_tags(text: str) -> Iterator[_Tag]:  # noqa: C901, PLR0912, PLR0915
    """Yield outer-document HTML tags while skipping inert text/template bodies.

    Comments, CDATA, doctype/PI declarations, raw-text element contents
    (``script``/``style``/``textarea``/``title``/``xmp``/``iframe``/
    ``noembed``/``noframes``/``noscript``), ``plaintext`` to EOF, and the
    entire (possibly nested) ``template`` element are skipped so lookalike
    ``<meta>``/``</head>`` text there is never mistaken for real markup.
    """
    index = 0
    length = len(text)
    template_depth = 0
    while index < length:
        start = text.find("<", index)
        if start < 0:
            return
        if text.startswith("<!--", start):
            index = _find_comment_end(text, start)
            continue
        if text.startswith("<![CDATA[", start):
            cdata_end = text.find("]]>", start + 9)
            index = length if cdata_end < 0 else cdata_end + 3
            continue
        cursor = start + 1
        closing = False
        if cursor < length and text[cursor] == "/":
            closing = True
            cursor += 1
        if cursor >= length or text[cursor] == "!" or text[cursor] == "?":
            end_index = text.find(">", cursor)
            index = length if end_index < 0 else end_index + 1
            continue
        name_match = _TAG_NAME_RE.match(text, cursor)
        if name_match is None:
            index = start + 1
            continue
        name = name_match.group(0).lower()
        tag_end = _find_tag_end(text, name_match.end())
        if tag_end < 0:
            return
        raw_content_end: int | None = None
        raw_closing_end: int | None = None
        if not closing and name in _RAW_TEXT_ELEMENTS:
            closing_span = _find_raw_text_closing(text, name, tag_end + 1)
            if closing_span is None:
                raw_content_end = length
            else:
                raw_content_end, raw_closing_end = closing_span
        tag = _Tag(
            start=start,
            end=tag_end + 1,
            name=name,
            attrs_text=text[name_match.end() : tag_end],
            closing=closing,
            raw_content_end=raw_content_end,
            raw_closing_end=raw_closing_end,
        )
        index = tag_end + 1
        if closing:
            if name == "template":
                if template_depth > 0:
                    template_depth -= 1
                continue
            if template_depth == 0:
                yield tag
            continue
        if name == "template":
            template_depth += 1
            continue
        if template_depth == 0:
            yield tag
        if name in _RAW_TEXT_TO_EOF_ELEMENTS:
            index = length
            continue
        if name in _RAW_TEXT_ELEMENTS:
            index = length if raw_content_end is None else raw_content_end


def _find_tag_end(text: str, start: int) -> int:
    """Find a tag's closing ``>`` while respecting quoted attribute values."""
    quote: str | None = None
    cursor = start
    while cursor < len(text):
        char = text[cursor]
        if quote is not None:
            if char == quote:
                quote = None
        elif char in {'"', "'"}:
            quote = char
        elif char == ">":
            return cursor
        cursor += 1
    return -1


def _parse_attrs(attrs_text: str) -> dict[str, str]:  # noqa: C901, PLR0912
    """Parse simple HTML attribute name/value pairs from a tag body."""
    attrs: dict[str, str] = {}
    index = 0
    length = len(attrs_text)
    while index < length:
        while index < length and (
            attrs_text[index].isspace() or attrs_text[index] == "/"
        ):
            index += 1
        if index >= length:
            break
        name_start = index
        while index < length and not (
            attrs_text[index].isspace() or attrs_text[index] in {"=", "/", ">"}
        ):
            index += 1
        name = attrs_text[name_start:index].lower()
        while index < length and attrs_text[index].isspace():
            index += 1
        value = ""
        if index < length and attrs_text[index] == "=":
            index += 1
            while index < length and attrs_text[index].isspace():
                index += 1
            if index < length and attrs_text[index] in {'"', "'"}:
                quote = attrs_text[index]
                index += 1
                value_start = index
                while index < length and attrs_text[index] != quote:
                    index += 1
                value = attrs_text[value_start:index]
                if index < length:
                    index += 1
            else:
                value_start = index
                while index < length and not attrs_text[index].isspace():
                    if attrs_text[index] == ">":
                        break
                    index += 1
                value = attrs_text[value_start:index]
        if name:
            attrs[name] = value
    return attrs


def session_meta_tag(session_id: str) -> str:
    """Return the canonical meta tag with HTML-attribute-safe escaping."""
    escaped = html.escape(session_id, quote=True)
    return f'<meta name="{SESSION_META_NAME}" content="{escaped}">'


def _leading_doctype_end(text: str) -> int | None:
    """Return the end offset of a leading doctype declaration, if any.

    Leading BOM, whitespace, and HTML comments before the doctype are allowed
    and kept before the inserted meta tag; comments are never mistaken for a
    doctype or scanned for lookalike declarations.
    """
    index = 1 if text.startswith("\ufeff") else 0
    while index < len(text):
        while index < len(text) and text[index].isspace():
            index += 1
        if text.startswith("<!--", index):
            comment_end = _find_comment_end(text, index)
            if comment_end >= len(text):
                return None
            index = comment_end
            continue
        break
    declaration = text[index : index + 9].lower()
    if declaration != "<!doctype":
        return None
    after_keyword = index + 9
    if after_keyword < len(text) and not (
        text[after_keyword].isspace() or text[after_keyword] == ">"
    ):
        return None
    tag_end = _find_tag_end(text, after_keyword)
    return None if tag_end < 0 else tag_end + 1


def inject_session_meta_html(  # noqa: C901, PLR0912
    text: str,
    session_id: str,
) -> str:
    """Return HTML with exactly one canonical atoms-session-id meta tag.

    Existing matching meta tags (any attribute order/quoting/case) are
    normalized to one canonical tag; otherwise the tag is inserted into
    ``<head>`` (or before a tag-aware ``</head>`` / after ``<html>`` / after a
    leading doctype even when comments/whitespace precede it / at the start),
    never inside comments, inert raw-text/template elements, or before a
    leading doctype.
    """
    canonical_tag = session_meta_tag(session_id)
    meta_spans: list[tuple[int, int]] = []
    head_end: int | None = None
    closing_head_start: int | None = None
    html_end: int | None = None
    for tag in _iter_tags(text):
        if tag.closing:
            if tag.name == "head" and closing_head_start is None:
                closing_head_start = tag.start
            continue
        if tag.name == "meta":
            attrs = _parse_attrs(tag.attrs_text)
            meta_name = attrs.get("name", "").strip().lower()
            if meta_name == SESSION_META_NAME:
                meta_spans.append((tag.start, tag.end))
        elif tag.name == "head" and head_end is None:
            head_end = tag.end
        elif tag.name == "html" and html_end is None:
            html_end = tag.end
    if meta_spans:
        pieces: list[str] = []
        cursor = 0
        for position, (start, end) in enumerate(meta_spans):
            pieces.append(text[cursor:start])
            if position == 0:
                pieces.append(canonical_tag)
            cursor = end
        pieces.append(text[cursor:])
        return "".join(pieces)
    if head_end is not None:
        insert_at = head_end
    elif closing_head_start is not None:
        insert_at = closing_head_start
    elif html_end is not None:
        insert_at = html_end
    else:
        doctype_end = _leading_doctype_end(text)
        if doctype_end is not None:
            insert_at = doctype_end
        else:
            insert_at = 1 if text.startswith("\ufeff") else 0
    return text[:insert_at] + canonical_tag + text[insert_at:]


def inject_session_meta_file(
    index_path: Path,
    session_id: str,
    *,
    session_title: str | None = None,
    public_origin: str | None = None,
    allowed_media_tokens: set[str] | None = None,
) -> None:
    """Stamp a staged index.html; with title/origin, full normalization.

    Calling with only ``index_path``/``session_id`` preserves the legacy
    meta-only injection behavior. The publish pipeline passes ``session_title``
    and ``public_origin`` to run the contract share/SEO normalization and
    fallback asset preparation.
    """
    if session_title is not None or public_origin is not None:
        if session_title is None or public_origin is None:
            raise PublishMetaError(
                "Share metadata normalization requires all arguments.",
            )
        normalize_publish_file(
            index_path,
            session_id=session_id,
            session_title=session_title,
            public_origin=public_origin,
            allowed_media_tokens=allowed_media_tokens,
        )
        return
    try:
        info = os.lstat(index_path)
    except OSError as exc:
        raise PublishMetaError("The staged index.html is missing.") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise PublishMetaError("The staged index.html is not a regular file.")
    try:
        raw = index_path.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PublishMetaError("The staged index.html could not be read.") from exc
    rendered = inject_session_meta_html(text, session_id)
    if rendered == text:
        return
    temp_path = index_path.parent / (
        f".{index_path.name}.tmp-{secrets.token_hex(_TEMP_TOKEN_BYTES)}"
    )
    try:
        temp_path.write_bytes(rendered.encode("utf-8"))
        temp_path.chmod(0o644)
        temp_path.replace(index_path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            temp_path.unlink(missing_ok=True)
        raise PublishMetaError(
            "The staged index.html could not be updated.",
        ) from exc


STARTER_PLACEHOLDER_TITLE = "Starter Site"
STARTER_PLACEHOLDER_DESCRIPTION = "A minimal Vite + React starter site"
SHARE_TITLE_MAX_CHARS = 120
SHARE_DESCRIPTION_MAX_CHARS = 200
SHARE_DESCRIPTION_FALLBACK_TEMPLATE = "{title} — website built with Aether."
SHARE_CARD_FILENAME = "share-card.png"
FAVICON_FILENAME = "favicon.svg"
FALLBACK_FAVICON_TAG = '<link rel="icon" type="image/svg+xml" href="./favicon.svg">'
SHARE_INDEX_READ_CAP_BYTES = 512 * 1024
PLATFORM_ASSET_MAX_BYTES = 1024 * 1024
ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
DEFAULT_SHARE_CARD_ASSET = ASSETS_DIR / SHARE_CARD_FILENAME
DEFAULT_FAVICON_ASSET = ASSETS_DIR / FAVICON_FILENAME

_OG_KEYS = ("og:title", "og:description", "og:type", "og:image")
_TWITTER_KEYS = (
    "twitter:card",
    "twitter:title",
    "twitter:description",
    "twitter:image",
)
_OG_TYPE_VALUE = "website"
_TWITTER_CARD_VALUE = "summary_large_image"
_ICON_REL_TOKENS = frozenset({"icon"})


@dataclass(frozen=True, slots=True)
class ShareMetadata:
    """Normalized share metadata extracted from a published index.html."""

    title: str
    description: str
    image_url: str | None
    favicon_url: str | None


@dataclass(frozen=True, slots=True)
class _AttrEntry:
    """One parsed HTML attribute with an HTML-entity-decoded value."""

    name: str
    value: str


@dataclass(frozen=True, slots=True)
class _MetaTag:
    """One parsed outer-document meta tag."""

    start: int
    end: int
    name: str
    prop: str
    content: str


@dataclass(frozen=True, slots=True)
class _LinkTag:
    """One parsed outer-document link tag."""

    start: int
    end: int
    attrs: tuple[_AttrEntry, ...]
    href: str


@dataclass(slots=True)
class _DocumentScan:
    """Outer-document metadata spans collected from one HTML document."""

    titles: list[tuple[int, int, str]]
    metas: list[_MetaTag]
    icons: list[_LinkTag]
    head_end: int | None
    closing_head_start: int | None
    html_end: int | None


@dataclass(frozen=True, slots=True)
class _LocalPath:
    """A resolved relative path from a local URL attribute value."""

    normalized: str
    quoted: str
    suffix: str
    was_root_relative: bool


def _parse_attr_entries(attrs_text: str) -> list[_AttrEntry]:  # noqa: C901, PLR0912
    """Parse attribute entries in order, decoding HTML entities in values."""
    entries: list[_AttrEntry] = []
    index = 0
    length = len(attrs_text)
    while index < length:
        while index < length and (
            attrs_text[index].isspace() or attrs_text[index] == "/"
        ):
            index += 1
        if index >= length:
            break
        name_start = index
        while index < length and not (
            attrs_text[index].isspace() or attrs_text[index] in {"=", "/", ">"}
        ):
            index += 1
        name = attrs_text[name_start:index].lower()
        while index < length and attrs_text[index].isspace():
            index += 1
        raw_value = ""
        if index < length and attrs_text[index] == "=":
            index += 1
            while index < length and attrs_text[index].isspace():
                index += 1
            if index < length and attrs_text[index] in {'"', "'"}:
                quote_char = attrs_text[index]
                index += 1
                value_start = index
                while index < length and attrs_text[index] != quote_char:
                    index += 1
                raw_value = attrs_text[value_start:index]
                if index < length:
                    index += 1
            else:
                value_start = index
                while index < length and not attrs_text[index].isspace():
                    if attrs_text[index] == ">":
                        break
                    index += 1
                raw_value = attrs_text[value_start:index]
        if name:
            entries.append(
                _AttrEntry(name=name, value=html.unescape(raw_value)),
            )
    return entries


def _first_attr(entries: list[_AttrEntry], name: str) -> str:
    """Return the first matching attribute value (HTML first-wins rules)."""
    for entry in entries:
        if entry.name == name:
            return entry.value
    return ""


def _dedupe_attrs(entries: tuple[_AttrEntry, ...]) -> list[_AttrEntry]:
    """Return attributes with duplicate names removed (first occurrence wins)."""
    seen: set[str] = set()
    result: list[_AttrEntry] = []
    for entry in entries:
        if entry.name in seen:
            continue
        seen.add(entry.name)
        result.append(entry)
    return result


def _is_self_closing_tag(tag: _Tag) -> bool:
    """Return whether a tag body ends with a self-closing slash."""
    return tag.attrs_text.rstrip().endswith("/")


def _scan_document(text: str) -> _DocumentScan:  # noqa: C901, PLR0912
    """Collect outer-document title/meta/icon spans and structural offsets.

    The scanner ignores comments, CDATA, doctype/PI declarations, ``template``
    contents, inert raw-text bodies, and SVG/MathML subtrees so lookalike
    markup never counts as document metadata.
    """
    scan = _DocumentScan(
        titles=[],
        metas=[],
        icons=[],
        head_end=None,
        closing_head_start=None,
        html_end=None,
    )
    foreign_depth = 0
    for tag in _iter_tags(text):
        if tag.closing:
            if tag.name in {"svg", "math"}:
                if foreign_depth > 0:
                    foreign_depth -= 1
                continue
            if (
                tag.name == "head"
                and foreign_depth == 0
                and scan.closing_head_start is None
            ):
                scan.closing_head_start = tag.start
            continue
        if tag.name in {"svg", "math"}:
            if not _is_self_closing_tag(tag):
                foreign_depth += 1
            continue
        if foreign_depth > 0:
            continue
        if tag.name == "head":
            if scan.head_end is None:
                scan.head_end = tag.end
            continue
        if tag.name == "html":
            if scan.html_end is None:
                scan.html_end = tag.end
            continue
        if tag.name == "title":
            content_end = (
                tag.raw_content_end if tag.raw_content_end is not None else len(text)
            )
            span_end = (
                tag.raw_closing_end if tag.raw_closing_end is not None else len(text)
            )
            raw_text = html.unescape(text[tag.end : content_end])
            scan.titles.append((tag.start, span_end, raw_text))
            continue
        if tag.name == "meta":
            entries = _parse_attr_entries(tag.attrs_text)
            scan.metas.append(
                _MetaTag(
                    start=tag.start,
                    end=tag.end,
                    name=_first_attr(entries, "name").strip().lower(),
                    prop=_first_attr(entries, "property").strip().lower(),
                    content=_first_attr(entries, "content"),
                ),
            )
            continue
        if tag.name == "link":
            entries = _parse_attr_entries(tag.attrs_text)
            rel_tokens = {
                token.lower() for token in _first_attr(entries, "rel").split()
            }
            if rel_tokens & _ICON_REL_TOKENS:
                scan.icons.append(
                    _LinkTag(
                        start=tag.start,
                        end=tag.end,
                        attrs=tuple(entries),
                        href=_first_attr(entries, "href"),
                    ),
                )
    return scan


def _meta_roles(meta: _MetaTag) -> set[str]:
    """Return the managed metadata roles a meta tag occupies."""
    roles: set[str] = set()
    if meta.name == SESSION_META_NAME:
        roles.add("session")
    if meta.name == "description":
        roles.add("description")
    for key in _OG_KEYS:
        if key in (meta.prop, meta.name):
            roles.add(key)
    for key in _TWITTER_KEYS:
        if key in (meta.name, meta.prop):
            roles.add(key)
    return roles


def _collapse_whitespace(value: str) -> str:
    """Collapse runs of whitespace and trim the ends."""
    return " ".join(value.split())


def _normalized_title(scan: _DocumentScan, session_title: str) -> str:
    """Return the contract-normalized title (plain text, not escaped)."""
    for _start, _end, raw_text in scan.titles:
        candidate = _collapse_whitespace(raw_text)
        if candidate and candidate != STARTER_PLACEHOLDER_TITLE:
            return candidate[:SHARE_TITLE_MAX_CHARS]
    fallback = _collapse_whitespace(session_title) or DEFAULT_SESSION_TITLE
    return fallback[:SHARE_TITLE_MAX_CHARS]


def _normalized_description(scan: _DocumentScan, title: str) -> str:
    """Return the contract-normalized description (plain text, not escaped)."""
    for meta in scan.metas:
        if "description" not in _meta_roles(meta):
            continue
        candidate = _collapse_whitespace(meta.content)
        if candidate and candidate != STARTER_PLACEHOLDER_DESCRIPTION:
            return candidate[:SHARE_DESCRIPTION_MAX_CHARS]
    fallback = _collapse_whitespace(
        SHARE_DESCRIPTION_FALLBACK_TEMPLATE.format(title=title),
    )
    return fallback[:SHARE_DESCRIPTION_MAX_CHARS]


def _has_control_chars(value: str) -> bool:
    """Return whether a string contains ASCII control or DEL characters."""
    return any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)


def _absolute_http_url(value: str) -> str | None:
    """Return a trimmed absolute http(s) URL without whitespace, else None."""
    candidate = value.strip()
    if not candidate or _has_control_chars(candidate):
        return None
    if any(char.isspace() for char in candidate):
        return None
    try:
        parsed = urlsplit(candidate)
        _ = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    if not parsed.netloc or not parsed.hostname:
        return None
    return candidate


def _parse_local_path(  # noqa: C901, PLR0911, PLR0912
    value: str,
) -> _LocalPath | None:
    """Parse a local relative/root-relative path, rejecting escape traps."""
    candidate = value.strip()
    if not candidate or _has_control_chars(candidate) or "\\" in candidate:
        return None
    if candidate.startswith("//"):
        return None
    try:
        parsed = urlsplit(candidate)
    except ValueError:
        return None
    if parsed.scheme or parsed.netloc:
        return None
    raw_path = parsed.path
    if not raw_path:
        return None
    try:
        decoded = unquote(raw_path)
    except Exception:
        return None
    if (
        not decoded
        or "\\" in decoded
        or "\x00" in decoded
        or _has_control_chars(decoded)
    ):
        return None
    if decoded.startswith("//"):
        return None
    was_root_relative = decoded.startswith("/")
    trimmed = decoded[1:] if was_root_relative else decoded
    if trimmed.startswith("/") or trimmed.endswith("/"):
        return None
    parts: list[str] = []
    for part in trimmed.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            return None
        parts.append(part)
    if not parts:
        return None
    suffix = ""
    if parsed.query:
        suffix += f"?{parsed.query}"
    if parsed.fragment:
        suffix += f"#{parsed.fragment}"
    if _has_control_chars(suffix):
        return None
    normalized = "/".join(parts)
    return _LocalPath(
        normalized=normalized,
        quoted=quote(normalized, safe="/-._~"),
        suffix=suffix,
        was_root_relative=was_root_relative,
    )


def _require_real_directory(path: Path, label: str) -> None:
    """Require an existing real directory (never a symlink)."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise PublishMetaError(f"The staged {label} is missing.") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise PublishMetaError(f"The staged {label} is not a directory.")


def _resolve_snapshot_regular_file(snapshot_root: Path, relative: str) -> bool:
    """Return whether a relative path is a regular file inside the snapshot."""
    try:
        root_info = os.lstat(snapshot_root)
    except OSError:
        return False
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        return False
    parts = relative.split("/")
    current = snapshot_root
    for position, part in enumerate(parts):
        current = current / part
        try:
            info = os.lstat(current)
        except OSError:
            return False
        if position < len(parts) - 1:
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
                return False
        elif stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            return False
    return True


def _root_regular_file(snapshot_root: Path, filename: str) -> bool:
    """Return whether the snapshot root has a regular file of this name."""
    try:
        root_info = os.lstat(snapshot_root)
    except OSError:
        return False
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        return False
    try:
        info = os.lstat(snapshot_root / filename)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not stat.S_ISLNK(info.st_mode)


def _default_route_file_url(
    public_origin: str,
    session_id: str,
    quoted_relative: str,
    suffix: str = "",
) -> str:
    """Build an absolute default-route URL for a snapshot file."""
    origin = public_origin.rstrip("/")
    return f"{origin}/p/{session_id}/{quoted_relative}{suffix}"


def _own_route_file_present(
    url: str,
    snapshot_root: Path,
    public_origin: str,
    session_id: str,
) -> bool | None:
    """Check a default-route URL's snapshot file; None when not own route."""
    prefix = f"{public_origin.rstrip('/')}/p/{session_id}/"
    if not url.startswith(prefix):
        return None
    rest = url[len(prefix) :]
    path_part = rest.split("?", 1)[0].split("#", 1)[0]
    if not path_part or path_part.startswith("/"):
        return False
    local = _parse_local_path(f"/{path_part}")
    if local is None:
        return False
    return _resolve_snapshot_regular_file(snapshot_root, local.normalized)


_PUBLISHED_MEDIA_PATH_RE = re.compile(
    r"^/m/([A-Za-z0-9_-]{22,48})/([a-z_]+\.[a-z0-9]{2,5})$",
)


def _resolve_published_media_og_image(
    value: str,
    public_origin: str,
    allowed_media_tokens: set[str] | None,
) -> str | None:
    """Resolve root-relative ``/m/<token>/<file>`` to ``<origin>/m/<token>/<file>``."""
    if not allowed_media_tokens:
        return None
    trimmed = value.strip()
    match = _PUBLISHED_MEDIA_PATH_RE.fullmatch(trimmed)
    if match is None:
        return None
    token = match.group(1)
    if token not in allowed_media_tokens:
        return None
    return f"{public_origin.rstrip('/')}{trimmed}"


def _resolve_og_image_value(
    value: str,
    snapshot_root: Path,
    public_origin: str,
    session_id: str,
    *,
    check_own_files: bool,
    allowed_media_tokens: set[str] | None = None,
) -> str | None:
    """Resolve/validate one og:image candidate to an absolute http(s) URL."""
    absolute = _absolute_http_url(value)
    if absolute is not None:
        if check_own_files:
            present = _own_route_file_present(
                absolute,
                snapshot_root,
                public_origin,
                session_id,
            )
            if present is False:
                return None
        return absolute
    media_url = _resolve_published_media_og_image(
        value,
        public_origin,
        allowed_media_tokens,
    )
    if media_url is not None:
        return media_url
    local = _parse_local_path(value)
    if local is None:
        return None
    if not _resolve_snapshot_regular_file(snapshot_root, local.normalized):
        return None
    return _default_route_file_url(
        public_origin,
        session_id,
        local.quoted,
        local.suffix,
    )


def _read_regular_file_prefix(path: Path, max_bytes: int) -> bytes:
    """Read at most max_bytes from a regular file without following symlinks."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError("Not a regular file.")
        chunks: list[bytes] = []
        remaining = max_bytes
        while remaining > 0:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


def _read_default_asset(path: Path, label: str) -> bytes:
    """Read one bounded platform fallback asset safely."""
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise PublishMetaError(f"The platform {label} asset is missing.") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise PublishMetaError(
            f"The platform {label} asset is not a regular file.",
        )
    if info.st_size <= 0 or info.st_size > PLATFORM_ASSET_MAX_BYTES:
        raise PublishMetaError(
            f"The platform {label} asset has an invalid size.",
        )
    try:
        data = _read_regular_file_prefix(path, PLATFORM_ASSET_MAX_BYTES + 1)
    except OSError as exc:
        raise PublishMetaError(
            f"The platform {label} asset could not be read.",
        ) from exc
    if not data or len(data) > PLATFORM_ASSET_MAX_BYTES:
        raise PublishMetaError(
            f"The platform {label} asset has an invalid size.",
        )
    return data


def _atomic_create_regular_file(target: Path, data: bytes) -> None:
    """Create a new 0644 regular file atomically without overwriting."""
    token = secrets.token_hex(_TEMP_TOKEN_BYTES)
    temp_path = target.parent / f".{target.name}.tmp-{token}"
    fd: int | None = None
    try:
        fd = os.open(
            temp_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600,
        )
        with os.fdopen(fd, "wb") as handle:
            fd = None
            handle.write(data)
        temp_path.chmod(0o644)
        try:
            os.link(temp_path, target)
        except FileExistsError:
            try:
                info = os.lstat(target)
            except OSError as exc:
                raise PublishMetaError(
                    "A staged fallback asset could not be created.",
                ) from exc
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise PublishMetaError(
                    "A staged fallback asset path is not a regular file.",
                ) from None
    except PublishMetaError:
        raise
    except OSError as exc:
        raise PublishMetaError(
            "A staged fallback asset could not be written.",
        ) from exc
    finally:
        if fd is not None:
            os.close(fd)
        with contextlib.suppress(OSError):
            temp_path.unlink(missing_ok=True)


def _ensure_fallback_asset(
    snapshot_root: Path,
    filename: str,
    default_asset_path: Path,
    label: str,
) -> None:
    """Ensure the staged snapshot root has a regular fallback asset file."""
    _require_real_directory(snapshot_root, "site snapshot")
    target = snapshot_root / filename
    try:
        info = os.lstat(target)
    except FileNotFoundError:
        info = None
    except OSError as exc:
        raise PublishMetaError(
            "A staged fallback asset path could not be inspected.",
        ) from exc
    if info is not None:
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise PublishMetaError(
                "A staged fallback asset path is not a regular file.",
            )
        return
    data = _read_default_asset(default_asset_path, label)
    _atomic_create_regular_file(target, data)


def _select_image_url(
    og_values: list[str],
    snapshot_root: Path,
    public_origin: str,
    session_id: str,
    *,
    allow_copy: bool,
    check_own_files: bool,
    allowed_media_tokens: set[str] | None = None,
) -> str | None:
    """Select og:image per the contract, optionally copying the fallback card."""
    for value in og_values:
        url = _resolve_og_image_value(
            value,
            snapshot_root,
            public_origin,
            session_id,
            check_own_files=check_own_files,
            allowed_media_tokens=allowed_media_tokens,
        )
        if url is not None:
            return url
    if _root_regular_file(snapshot_root, SHARE_CARD_FILENAME):
        return _default_route_file_url(
            public_origin,
            session_id,
            SHARE_CARD_FILENAME,
        )
    if allow_copy:
        _ensure_fallback_asset(
            snapshot_root,
            SHARE_CARD_FILENAME,
            DEFAULT_SHARE_CARD_ASSET,
            "share card",
        )
        return _default_route_file_url(
            public_origin,
            session_id,
            SHARE_CARD_FILENAME,
        )
    return None


def _resolve_icon_value(  # noqa: PLR0911
    value: str,
    snapshot_root: Path,
    public_origin: str,
    session_id: str,
    *,
    check_own_files: bool,
) -> tuple[str, str | None] | None:
    """Resolve one icon href to (serialized href, API favicon URL)."""
    candidate = value.strip()
    if not candidate or _has_control_chars(candidate) or "\\" in candidate:
        return None
    if candidate.lower().startswith("data:"):
        return (candidate, None)
    absolute = _absolute_http_url(candidate)
    if absolute is not None:
        if check_own_files:
            present = _own_route_file_present(
                absolute,
                snapshot_root,
                public_origin,
                session_id,
            )
            if present is False:
                return None
        return (absolute, absolute)
    local = _parse_local_path(candidate)
    if local is None:
        return None
    if not _resolve_snapshot_regular_file(snapshot_root, local.normalized):
        return None
    url = _default_route_file_url(
        public_origin,
        session_id,
        local.quoted,
        local.suffix,
    )
    if local.was_root_relative:
        return (f"./{local.quoted}{local.suffix}", url)
    return (candidate, url)


def _select_icon(
    scan: _DocumentScan,
    snapshot_root: Path,
    public_origin: str,
    session_id: str,
    *,
    allow_copy: bool,
    check_own_files: bool,
) -> tuple[_LinkTag | None, str | None, str | None]:
    """Return (kept icon tag, normalized href, API favicon URL)."""
    for icon in scan.icons:
        resolved = _resolve_icon_value(
            icon.href,
            snapshot_root,
            public_origin,
            session_id,
            check_own_files=check_own_files,
        )
        if resolved is None:
            continue
        href, url = resolved
        if allow_copy:
            return (icon, href, url)
        return (None, href, url)
    if allow_copy:
        _ensure_fallback_asset(
            snapshot_root,
            FAVICON_FILENAME,
            DEFAULT_FAVICON_ASSET,
            "favicon",
        )
        return (
            None,
            "./favicon.svg",
            _default_route_file_url(
                public_origin,
                session_id,
                FAVICON_FILENAME,
            ),
        )
    if _root_regular_file(snapshot_root, FAVICON_FILENAME):
        return (
            None,
            "./favicon.svg",
            _default_route_file_url(
                public_origin,
                session_id,
                FAVICON_FILENAME,
            ),
        )
    return (None, None, None)


def _render_icon_tag(icon: _LinkTag | None, href: str) -> str:
    """Render the single canonical icon link, preserving valid author attrs."""
    if icon is None:
        return FALLBACK_FAVICON_TAG
    entries = _dedupe_attrs(icon.attrs)
    pieces = ['<link rel="icon"']
    href_written = False
    escaped_href = html.escape(href, quote=True)
    for entry in entries:
        if entry.name == "rel":
            continue
        if entry.name == "href":
            pieces.append(f'href="{escaped_href}"')
            href_written = True
            continue
        escaped = html.escape(entry.value, quote=True)
        pieces.append(f'{entry.name}="{escaped}"')
    if not href_written:
        pieces.append(f'href="{escaped_href}"')
    return " ".join(pieces) + ">"


def _removal_spans(scan: _DocumentScan) -> list[tuple[int, int]]:
    """Return all managed metadata spans sorted and non-overlapping."""
    spans: list[tuple[int, int]] = []
    for meta in scan.metas:
        if _meta_roles(meta):
            spans.append((meta.start, meta.end))
    for start, end, _raw in scan.titles:
        spans.append((start, end))
    for icon in scan.icons:
        spans.append((icon.start, icon.end))
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start < merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _insertion_offset(text: str, scan: _DocumentScan) -> int:
    """Choose the safe metadata insertion offset using scanner results."""
    if scan.head_end is not None:
        return scan.head_end
    if scan.closing_head_start is not None:
        return scan.closing_head_start
    if scan.html_end is not None:
        return scan.html_end
    doctype_end = _leading_doctype_end(text)
    if doctype_end is not None:
        return doctype_end
    return 1 if text.startswith("\ufeff") else 0


def _assemble_normalized_html(
    text: str,
    scan: _DocumentScan,
    block: str,
) -> str:
    """Remove managed spans and insert one canonical block atomically."""
    spans = _removal_spans(scan)
    insert_at = _insertion_offset(text, scan)
    pieces: list[str] = []
    cursor = 0
    inserted = False
    for start, end in spans:
        if not inserted and insert_at <= start:
            pieces.append(text[cursor:insert_at])
            pieces.append(block)
            inserted = True
            cursor = insert_at
        pieces.append(text[cursor:start])
        cursor = end
    if not inserted:
        pieces.append(text[cursor:insert_at])
        pieces.append(block)
        cursor = insert_at
    pieces.append(text[cursor:])
    return "".join(pieces)


def _normalize_publish_html(
    text: str,
    *,
    session_id: str,
    session_title: str,
    public_origin: str,
    snapshot_root: Path,
    allowed_media_tokens: set[str] | None = None,
) -> str:
    """Return HTML with normalized share/SEO metadata and fallback assets."""
    _require_real_directory(snapshot_root, "site snapshot")
    scan = _scan_document(text)
    title = _normalized_title(scan, session_title)
    description = _normalized_description(scan, title)
    og_values = [meta.content for meta in scan.metas if "og:image" in _meta_roles(meta)]
    image_url = _select_image_url(
        og_values,
        snapshot_root,
        public_origin,
        session_id,
        allow_copy=True,
        check_own_files=False,
        allowed_media_tokens=allowed_media_tokens,
    )
    if image_url is None:
        raise PublishMetaError("The share card image could not be resolved.")
    icon, icon_href, _favicon_url = _select_icon(
        scan,
        snapshot_root,
        public_origin,
        session_id,
        allow_copy=True,
        check_own_files=False,
    )
    if icon_href is None:
        raise PublishMetaError("The favicon could not be resolved.")
    escaped_title = html.escape(title, quote=True)
    escaped_description = html.escape(description, quote=True)
    escaped_image = html.escape(image_url, quote=True)
    tags = [
        session_meta_tag(session_id),
        f"<title>{escaped_title}</title>",
        f'<meta name="description" content="{escaped_description}">',
        f'<meta property="og:title" content="{escaped_title}">',
        f'<meta property="og:description" content="{escaped_description}">',
        f'<meta property="og:type" content="{_OG_TYPE_VALUE}">',
        f'<meta property="og:image" content="{escaped_image}">',
        f'<meta name="twitter:card" content="{_TWITTER_CARD_VALUE}">',
        f'<meta name="twitter:title" content="{escaped_title}">',
        f'<meta name="twitter:description" content="{escaped_description}">',
        f'<meta name="twitter:image" content="{escaped_image}">',
        _render_icon_tag(icon, icon_href),
    ]
    return _assemble_normalized_html(text, scan, "".join(tags))


def normalize_publish_file(
    index_path: Path,
    *,
    session_id: str,
    session_title: str,
    public_origin: str,
    allowed_media_tokens: set[str] | None = None,
) -> None:
    """Atomically normalize a staged snapshot's index.html and fallback assets."""
    snapshot_root = index_path.parent
    _require_real_directory(snapshot_root, "site snapshot")
    try:
        info = os.lstat(index_path)
    except OSError as exc:
        raise PublishMetaError("The staged index.html is missing.") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise PublishMetaError("The staged index.html is not a regular file.")
    try:
        raw = index_path.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PublishMetaError("The staged index.html could not be read.") from exc
    rendered = _normalize_publish_html(
        text,
        session_id=session_id,
        session_title=session_title,
        public_origin=public_origin,
        snapshot_root=snapshot_root,
        allowed_media_tokens=allowed_media_tokens,
    )
    if rendered == text:
        return
    temp_path = index_path.parent / (
        f".{index_path.name}.tmp-{secrets.token_hex(_TEMP_TOKEN_BYTES)}"
    )
    try:
        temp_path.write_bytes(rendered.encode("utf-8"))
        temp_path.chmod(0o644)
        temp_path.replace(index_path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            temp_path.unlink(missing_ok=True)
        raise PublishMetaError(
            "The staged index.html could not be updated.",
        ) from exc


def _decode_utf8_prefix(raw: bytes) -> str | None:
    """Decode a bounded UTF-8 prefix, dropping an incomplete trailing sequence."""
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    try:
        return decoder.decode(raw, final=False)
    except UnicodeDecodeError:
        return None


def read_published_index_text(
    snapshot_root: Path,
    *,
    cap_bytes: int = SHARE_INDEX_READ_CAP_BYTES,
) -> str | None:
    """Read a published snapshot index.html up to the bounded cap, or None.

    The bounded byte prefix is decoded incrementally so a multi-byte UTF-8
    code point split by the read cap only drops that incomplete trailing
    character instead of discarding all valid metadata before the cap.
    """
    try:
        root_info = os.lstat(snapshot_root)
    except OSError:
        return None
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        return None
    try:
        raw = _read_regular_file_prefix(snapshot_root / "index.html", cap_bytes)
    except OSError:
        return None
    return _decode_utf8_prefix(raw)


def extract_share_metadata_html(
    text: str,
    *,
    session_id: str,
    session_title: str,
    public_origin: str,
    snapshot_root: Path | None,
) -> ShareMetadata:
    """Extract normalized share metadata from published HTML (read-only)."""
    scan = _scan_document(text)
    title = _normalized_title(scan, session_title)
    description = _normalized_description(scan, title)
    if snapshot_root is None:
        return ShareMetadata(
            title=title,
            description=description,
            image_url=None,
            favicon_url=None,
        )
    og_values = [meta.content for meta in scan.metas if "og:image" in _meta_roles(meta)]
    image_url = _select_image_url(
        og_values,
        snapshot_root,
        public_origin,
        session_id,
        allow_copy=False,
        check_own_files=True,
    )
    _icon, _href, favicon_url = _select_icon(
        scan,
        snapshot_root,
        public_origin,
        session_id,
        allow_copy=False,
        check_own_files=True,
    )
    return ShareMetadata(
        title=title,
        description=description,
        image_url=image_url,
        favicon_url=favicon_url,
    )
