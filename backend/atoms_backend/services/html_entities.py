"""Safe one-pass HTML-entity decoding for model-authored plain text (issue #72).

Model-authored progress/plan titles, summaries, details, step text, and the
derived approval message are plain text, not HTML. Models sometimes emit
HTML-escaped characters (for example ``Chapter &amp; Chat``) in those fields;
this pure, dependency-free helper converts the common named and numeric
references back to plain Unicode characters without rendering HTML.

Rules (deliberate and deterministic):

- Supported named entities (lowercase, semicolon-terminated):
  ``&amp;``, ``&lt;``, ``&gt;``, ``&quot;``, ``&apos;``, ``&nbsp;``. ``&nbsp;``
  maps to an ordinary ASCII space so single-line whitespace normalization can
  collapse it consistently.
- Numeric references: decimal (``&#38;``) and hexadecimal (``&#x26;`` or
  ``&#X26;``), semicolon-terminated. References without a trailing semicolon
  are left literal to avoid ambiguous/over-eager decoding of ordinary prose.
- One pass only: the replacement text is never rescanned, so ``&amp;amp;``
  becomes ``&amp;`` (not ``&``) and ``&amp;lt;`` becomes ``&lt;``.
- Invalid or unsafe references are left literal unchanged: out-of-range
  (``> 0x10FFFF``), UTF-16 surrogate code points (``0xD800-0xDFFF``), NUL,
  non-whitespace C0/C1 control characters, and malformed syntax. Whitespace
  code points (including tab/newline/CR/FF/VT and Unicode spaces) decode to an
  ordinary ASCII space, never a control character or line break, so the
  existing single-line/bounds/WebSocket-JSON invariants stay intact.
- Output is always a plain Python string. Decoding ``&lt;script&gt;`` yields
  the literal characters ``<script>``; the backend never renders HTML and the
  plain-text frontend contract remains the XSS boundary.
"""

import re

# ECMAScript WhiteSpace + LineTerminator characters matched by JS ``/\s/``.
# Shared with ``services.progress.normalize_progress_text`` so decoded
# whitespace and raw model text normalize identically.
JS_WHITESPACE_CHARS = (
    "\t\n\x0b\x0c\r \u00a0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
_WHITESPACE_CODEPOINTS = frozenset(ord(char) for char in JS_WHITESPACE_CHARS)

NAMED_HTML_ENTITIES: dict[str, str] = {
    "amp": "&",
    "lt": "<",
    "gt": ">",
    "quot": '"',
    "apos": "'",
    "nbsp": " ",
}

# Hex before decimal; named is case-sensitive lowercase. Semicolon required.
_ENTITY_RE = re.compile(
    r"&(?:"
    r"(?P<named>amp|lt|gt|quot|apos|nbsp)"
    r"|#(?P<hex>[xX][0-9a-fA-F]{1,6})"
    r"|#(?P<decimal>[0-9]{1,7})"
    r");",
)


def _decode_numeric_reference(match: re.Match[str]) -> str:
    """Return one decoded numeric reference or its literal source text."""
    raw = match.group(0)
    try:
        if match.group("hex") is not None:
            codepoint = int(match.group("hex")[1:], 16)
        else:
            codepoint = int(match.group("decimal"), 10)
    except (TypeError, ValueError):
        return raw
    if codepoint <= 0 or codepoint > 0x10FFFF or 0xD800 <= codepoint <= 0xDFFF:
        return raw
    if codepoint in _WHITESPACE_CODEPOINTS:
        return " "
    if codepoint < 0x20 or 0x7F <= codepoint <= 0x9F:
        # Never introduce control characters into plain single-line text.
        return raw
    return chr(codepoint)


def _replace_entity(match: re.Match[str]) -> str:
    """Return the plain-character replacement for one matched entity."""
    named = match.group("named")
    if named is not None:
        return NAMED_HTML_ENTITIES[named]
    return _decode_numeric_reference(match)


def decode_html_entities(text: str) -> str:
    """Decode common HTML entities in ``text`` once, without rendering HTML."""
    if "&" not in text:
        return text
    return _ENTITY_RE.sub(_replace_entity, text)
