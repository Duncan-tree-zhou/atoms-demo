"""Inject the atoms-session-id meta tag into a staged published index.html."""

import contextlib
import html
import os
import re
import secrets
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from atoms_backend.constants import SESSION_META_NAME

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
            comment_end = text.find("-->", start + 4)
            index = length if comment_end < 0 else comment_end + 3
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
        tag = _Tag(
            start=start,
            end=tag_end + 1,
            name=name,
            attrs_text=text[name_match.end() : tag_end],
            closing=closing,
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
            closing_pattern = re.compile(rf"(?is)</{name}\s*>")
            closing_match = closing_pattern.search(text, index)
            index = length if closing_match is None else closing_match.start()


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
            comment_end = text.find("-->", index + 4)
            if comment_end < 0:
                return None
            index = comment_end + 3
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


def inject_session_meta_file(index_path: Path, session_id: str) -> None:
    """Atomically rewrite a staged index.html with the meta tag injected."""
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
