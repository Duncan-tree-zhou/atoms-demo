"""Bounds, secret redaction, and path normalization for transient activity frames.

The helpers in this module are deliberately free of application settings so the
isolated Harness child and the backend API can share identical redaction,
path-normalization, framing, and truncation rules. Callers supply the secret
values and absolute path prefixes that are safe to redact in their process.
"""

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_ARGUMENTS_CHARS = 4000
MAX_SUMMARY_CHARS = 1000
MAX_THINKING_FRAME_CHARS = 4000
MAX_TOOL_NAME_CHARS = 200
MAX_CALL_ID_CHARS = 256
TRUNCATION_MARKER = "…[truncated]"
REDACTED = "[redacted]"
SERVER_ROOT_PREFIX = "/opt/atoms-demo"

# Folded continuation uses either a real newline or an escaped JSON newline.
_FOLDED_LINE_BREAK = r"(?:\n|\\n)"
_BEARER_RE = re.compile(
    r"(?i)\bBearer\s+(?!\[redacted\])[A-Za-z0-9._~+/=-]{4,}"
    rf"(?:{_FOLDED_LINE_BREAK}[ \t]+[A-Za-z0-9._~+/=-]+)*",
)
_API_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{6,}"
    rf"(?:{_FOLDED_LINE_BREAK}[ \t]+[A-Za-z0-9_-]+)*",
)
_AUTH_KEY_RE = re.compile(
    r"""(?i)(?<![A-Za-z0-9_-])"""
    r"""(?:(?P<qkey>["'])(?P<qname>(?:proxy-)?authorization)(?P=qkey)|"""
    r"""(?P<uname>(?:proxy-)?authorization)(?![A-Za-z0-9_-]))"""
    r"""(?P<sep>\s*[:=]\s*)""",
)
_JSON_LITERAL_RE = re.compile(
    r"(?:null|true|false|-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?)"
    r"(?![A-Za-z0-9_])",
)
_CREDENTIAL_SUFFIXES = (
    "token",
    "api_key",
    "apikey",
    "secret",
    "password",
    "passwd",
    "pass",
    "pwd",
)
_CAMEL_CASE_SUFFIXES = ("Token", "Key", "Secret", "Password", "Passwd", "Pwd")
_KEY_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-",
)
_KEY_PREV_CHARS = _KEY_CHARS | frozenset(".")
_MAX_KEY_LENGTH = 128
_MAX_GROUP_SPAN = 256
_MAX_QUOTE_DEPTH = 16
_NON_TEXT_BLOCK_TYPES = frozenset(
    {"reasoning", "tool", "tool_use", "tool-call", "tool_call"},
)
_NON_TEXT_CHUNK_TYPES = frozenset(
    {
        "reasoning",
        "reasoning-chunks",
        "reasoning_chunk",
        "reasoning-delta",
        "tool-call-chunks",
        "tool-call-delta",
        "tool_call",
        "tool_use",
    },
)


def valid_step(value: object) -> int | None:
    """Return an integer Harness step, rejecting booleans and other types."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def clean_secrets(secrets: Iterable[str | None]) -> tuple[str, ...]:
    """Deduplicate non-empty secret values, longest first for literal redaction."""
    unique = {secret for secret in secrets if isinstance(secret, str) and secret != ""}
    return tuple(sorted(unique, key=len, reverse=True))


def has_unpaired_surrogate(text: str) -> bool:
    """Return whether text contains an unpaired UTF-16 surrogate code unit."""
    index = 0
    length = len(text)
    while index < length:
        code = ord(text[index])
        if 0xD800 <= code <= 0xDBFF:
            if index + 1 < length and 0xDC00 <= ord(text[index + 1]) <= 0xDFFF:
                index += 2
                continue
            return True
        if 0xDC00 <= code <= 0xDFFF:
            return True
        index += 1
    return False


def sanitize_text_encoding(text: str) -> str:
    """Replace unpaired surrogates with U+FFFD, combining valid pairs."""
    if not any(0xD800 <= ord(char) <= 0xDFFF for char in text):
        return text
    result: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        code = ord(text[index])
        if 0xD800 <= code <= 0xDBFF:
            if index + 1 < length:
                low = ord(text[index + 1])
                if 0xDC00 <= low <= 0xDFFF:
                    result.append(
                        chr(0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)),
                    )
                    index += 2
                    continue
            result.append("\ufffd")
        elif 0xDC00 <= code <= 0xDFFF:
            result.append("\ufffd")
        else:
            result.append(text[index])
        index += 1
    return "".join(result)


def sanitize_json_encoding(value: Any) -> Any:
    """Return a JSON-compatible copy with unpaired surrogates neutralized."""
    if isinstance(value, str):
        return sanitize_text_encoding(value)
    if isinstance(value, list):
        return [sanitize_json_encoding(item) for item in value]
    if isinstance(value, dict):
        return {
            (
                sanitize_text_encoding(key) if isinstance(key, str) else key
            ): sanitize_json_encoding(item)
            for key, item in value.items()
        }
    return value


def encode_json_utf8_safe(value: Any) -> str:
    """Encode compact JSON keeping valid Unicode literal and neutralizing surrogates."""
    return json.dumps(
        sanitize_json_encoding(value),
        ensure_ascii=False,
        separators=(",", ":"),
    )


def encode_json_escape_safe(value: Any) -> str:
    """Encode compact JSON, escaping surrogates only when literal UTF-8 fails."""
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        encoded.encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError):
        return json.dumps(value, ensure_ascii=True, separators=(",", ":"))
    return encoded


def _normalize_prefix(value: Path | str) -> str:
    """Return a slash-trimmed absolute prefix string, or empty for root."""
    return str(value).rstrip("/\\")


def build_path_rules(
    *,
    workspace_path: Path | str | None = None,
    session_id: str | None = None,
    data_dir: Path | str | None = None,
    server_root: str = SERVER_ROOT_PREFIX,
) -> tuple[tuple[str, str], ...]:
    """Build ordered absolute-prefix replacements for server path stripping."""
    rules: dict[str, str] = {}

    def _add(prefix: Path | str | None, replacement: str) -> None:
        if prefix is None:
            return
        normalized = _normalize_prefix(prefix)
        if not normalized:
            return
        if normalized not in rules:
            rules[normalized] = replacement
        try:
            resolved = _normalize_prefix(Path(normalized).resolve())
        except OSError:
            return
        if resolved and resolved not in rules:
            rules[resolved] = replacement

    workspace_prefix: str | None = None
    derived_data_dir: Path | None = None
    if workspace_path is not None:
        workspace_prefix = _normalize_prefix(workspace_path)
        workspace_name = Path(workspace_prefix).name
        workspace_id = session_id or workspace_name
        replacement = f"workspaces/{workspace_id}" if workspace_id else "workspaces"
        _add(workspace_prefix, replacement)
        candidate_parent = Path(workspace_prefix).parent
        if candidate_parent.name == "workspaces":
            derived_data_dir = candidate_parent.parent

    _add(data_dir if data_dir is not None else derived_data_dir, "<data>")
    _add(server_root, "<server>")
    return tuple(
        sorted(rules.items(), key=lambda item: len(item[0]), reverse=True),
    )


def is_non_text_stream_entry(value: dict[str, object]) -> bool:
    """Return whether a stream entry/chunk carries reasoning or tool content."""
    block_type = value.get("blockType")
    if block_type is None:
        block = value.get("block")
        if isinstance(block, dict):
            block_type = block.get("type")
    if isinstance(block_type, str) and block_type.lower() in _NON_TEXT_BLOCK_TYPES:
        return True
    entry_type = value.get("type")
    return isinstance(entry_type, str) and entry_type.lower() in _NON_TEXT_CHUNK_TYPES


def _consume_quoted(text: str, start: int) -> int | None:
    """Return the end index of a quoted string, allowing real newlines."""
    quote = text[start]
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        index += 1
    return None


def _consume_json_container(text: str, start: int) -> int | None:
    """Return the end index of a balanced JSON object/array at ``start``."""
    pairs = {"{": "}", "[": "]"}
    stack = [pairs[text[start]]]
    index = start + 1
    while index < len(text):
        char = text[index]
        if char in {'"', "'"}:
            end = _consume_quoted(text, index)
            if end is None:
                return None
            index = end
            continue
        if char in pairs:
            stack.append(pairs[char])
        elif char in "}]":
            if not stack or char != stack[-1]:
                return None
            stack.pop()
            if not stack:
                return index + 1
        index += 1
    return None


def _consume_header_line(text: str, start: int) -> int:
    """Return the end of a header value line plus folded continuation lines."""
    line_end = text.find("\n", start)
    if line_end == -1:
        return len(text)
    index = line_end
    while index < len(text) and text[index] == "\n":
        next_start = index + 1
        if next_start < len(text) and text[next_start] in " \t":
            next_end = text.find("\n", next_start)
            if next_end == -1:
                return len(text)
            index = next_end
        else:
            break
    return index


def _parse_quoted_authorization_value(
    text: str,
    start: int,
) -> tuple[int, str] | None:
    """Parse a quoted Authorization value preserving its quote style."""
    if start >= len(text) or text[start] not in {'"', "'"}:
        return None
    end = _consume_quoted(text, start)
    if end is None:
        return None
    quote = text[start]
    current = text[start:end]
    if current == f"{quote}{REDACTED}{quote}":
        return end, current
    return end, f"{quote}{REDACTED}{quote}"


def _parse_quoted_key_bare_value(
    text: str,
    start: int,
) -> tuple[int, str] | None:
    """Parse a quoted-key Authorization bare/header-line value."""
    if text.startswith(REDACTED, start):
        return start + len(REDACTED), REDACTED
    first = text[start]
    if first in {'"', "'"}:
        end = _consume_header_line(text, start)
        return (end, f"{first}{REDACTED}{first}") if end > start else None
    end = _consume_header_line(text, start)
    return (end, REDACTED) if end > start and text[start:end].strip() else None


def _parse_quoted_key_json_value(
    text: str,
    start: int,
) -> tuple[int, str] | None:
    """Parse a quoted-key JSON non-string value without consuming later fields."""
    if start >= len(text):
        return None
    if text.startswith(REDACTED, start):
        return start + len(REDACTED), REDACTED
    first = text[start]
    if first in "{[":
        end = _consume_json_container(text, start)
        return (end, f'"{REDACTED}"') if end is not None else None
    literal = _JSON_LITERAL_RE.match(text, start)
    if literal is not None:
        return literal.end(), f'"{REDACTED}"'
    if first in ",}]":
        return None
    return _parse_quoted_key_bare_value(text, start)


def _parse_bare_authorization_value(
    text: str,
    start: int,
) -> tuple[int, str] | None:
    """Parse a bare Authorization value line plus folded continuation lines."""
    if text.startswith(REDACTED, start):
        return start + len(REDACTED), REDACTED
    end = _consume_header_line(text, start)
    if end <= start:
        return None
    value = text[start:end]
    if not value.strip():
        return None
    if value.strip() == REDACTED:
        return end, value
    return end, REDACTED


def _parse_authorization_value(
    text: str,
    start: int,
    *,
    quoted_key: bool,
) -> tuple[int, str] | None:
    """Parse one Authorization value, returning its end index and replacement."""
    if start >= len(text):
        return None
    quoted = _parse_quoted_authorization_value(text, start)
    if quoted is not None:
        return quoted
    if quoted_key:
        return _parse_quoted_key_json_value(text, start)
    return _parse_bare_authorization_value(text, start)


def _redact_authorizations(text: str) -> str:
    """Quote-aware scan that redacts complete Authorization header values."""
    pieces: list[str] = []
    cursor = 0
    search_pos = 0
    while True:
        match = _AUTH_KEY_RE.search(text, search_pos)
        if match is None:
            pieces.append(text[cursor:])
            return "".join(pieces)
        quoted_key = match.group("qkey") is not None
        parsed = _parse_authorization_value(
            text,
            match.end(),
            quoted_key=quoted_key,
        )
        if parsed is None:
            search_pos = match.end()
            continue
        value_end, replacement = parsed
        keyquote = match.group("qkey") or ""
        name = match.group("qname") or match.group("uname") or ""
        pieces.append(text[cursor : match.start()])
        pieces.append(
            f"{keyquote}{name}{keyquote}{match.group('sep')}{replacement}",
        )
        cursor = value_end
        search_pos = value_end


def _is_authorization_key(name: str) -> bool:
    """Return whether a key name is an Authorization header name."""
    return name.lower() in {"authorization", "proxy-authorization"}


def _is_credential_key(name: str) -> bool:
    """Return whether a key name matches the credential-assignment patterns."""
    if not name:
        return False
    lowered = name.lower()
    if lowered.endswith(("_key", "-key")):
        return True
    for suffix in _CREDENTIAL_SUFFIXES:
        if lowered == suffix:
            return True
        if lowered.endswith(("_" + suffix, "-" + suffix)):
            return True
    for suffix in _CAMEL_CASE_SUFFIXES:
        if not name.endswith(suffix):
            continue
        prefix = name[: -len(suffix)]
        if prefix and prefix[0].islower() and all(ch.isalnum() for ch in prefix):
            return True
    return False


def _is_credential_key_like(name: str) -> bool:
    """Return whether a key name (or its dotted tail) is a credential key."""
    if _is_credential_key(name):
        return True
    if "." in name:
        return _is_credential_key(name.rsplit(".", 1)[-1])
    return False


def _is_sensitive_json_key(name: str) -> bool:
    """Return whether a JSON object key holds an Authorization/credential."""
    return _is_authorization_key(name) or _is_credential_key_like(name)


def _skip_space(text: str, start: int) -> int:
    """Return the first index at/after ``start`` that is not whitespace."""
    pos = start
    length = len(text)
    while pos < length and text[pos].isspace():
        pos += 1
    return pos


def _skip_horizontal_space(text: str, start: int) -> int:
    """Return the first index that is not space or tab."""
    pos = start
    length = len(text)
    while pos < length and text[pos] in " \t":
        pos += 1
    return pos


def _consume_balanced_group(
    text: str,
    start: int,
    open_char: str,
    close_char: str,
) -> int | None:
    """Consume a bounded balanced group, skipping quoted strings/escapes."""
    if start >= len(text) or text[start] != open_char:
        return None
    limit = min(len(text), start + _MAX_GROUP_SPAN)
    if text.find(close_char, start + 1, limit) == -1:
        return None
    pos = start
    depth = 0
    while pos < limit:
        char = text[pos]
        if char in {'"', "'"}:
            end = _consume_quoted(text, pos)
            if end is None or end > limit:
                return None
            pos = end
            continue
        if char == open_char:
            depth += 1
        elif char == close_char:
            depth -= 1
            if depth == 0:
                return pos + 1
        pos += 1
    return None


def _simple_subscript_key(inner: str) -> str | None:
    """Return a simple ``[key]`` key name, or None for complex expressions."""
    if not inner or len(inner) > _MAX_KEY_LENGTH + 2:
        return None
    if len(inner) >= 2 and inner[0] in {'"', "'"} and inner[-1] == inner[0]:
        end = _consume_quoted(inner, 0)
        if end != len(inner):
            return None
        key = inner[1:-1]
        return key if 0 < len(key) <= _MAX_KEY_LENGTH else None
    if len(inner) <= _MAX_KEY_LENGTH and all(
        char in _KEY_CHARS or char == "." for char in inner
    ):
        return inner
    return None


def _parse_bracket_group(text: str, start: int) -> tuple[int, str] | None:
    """Parse a simple ``[key]``/``["key"]`` group, returning end and key."""
    end = _consume_balanced_group(text, start, "[", "]")
    if end is None:
        return None
    key = _simple_subscript_key(text[start + 1 : end - 1].strip())
    if key is None:
        return None
    return end, key


def _parse_call_group(text: str, start: int) -> int | None:
    """Consume a simple/empty ``(...)`` call group; stop before complex args."""
    end = _consume_balanced_group(text, start, "(", ")")
    if end is None:
        return None
    inner = text[start + 1 : end - 1].strip()
    if not inner:
        return end
    if len(inner) <= _MAX_KEY_LENGTH and all(
        char in _KEY_CHARS or char in " ,.\t" for char in inner
    ):
        return end
    return None


def _parse_quoted_chain_segment(
    text: str,
    start: int,
) -> tuple[int, str] | None:
    """Parse a quoted key segment whose inner name is a simple key."""
    end = _consume_quoted(text, start)
    if end is None:
        return None
    inner = text[start + 1 : end - 1]
    if (
        not inner
        or len(inner) > _MAX_KEY_LENGTH
        or not all(item in _KEY_CHARS or item == "." for item in inner)
    ):
        return None
    return end, inner


def _parse_chain_segment(text: str, start: int) -> tuple[int, str | None] | None:
    """Parse one quoted/name/subscript/call chain segment."""
    if start >= len(text):
        return None
    char = text[start]
    if char in {'"', "'"}:
        return _parse_quoted_chain_segment(text, start)
    if char == "[":
        return _parse_bracket_group(text, start)
    if char == "(":
        end = _parse_call_group(text, start)
        return (end, None) if end is not None else None
    if char not in _KEY_CHARS:
        return None
    pos = start
    length = len(text)
    while pos < length and text[pos] in _KEY_CHARS:
        pos += 1
    return pos, text[start:pos]


def _is_chain_follower(char: str) -> bool:
    """Return whether a char can start a segment after a dot."""
    return char in _KEY_CHARS or char in {'"', "'", "[", "("}


def _parse_credential_chain(text: str, start: int) -> tuple[int, str | None]:
    """Parse a qualified key chain and return its end and final key segment."""
    pos = start
    length = len(text)
    while pos < length and text[pos] in "-.":
        pos += 1
    last_key: str | None = None
    segments = 0
    while pos < length:
        parsed = _parse_chain_segment(text, pos)
        if parsed is None:
            break
        pos, last_key = parsed
        segments += 1
        next_pos = _skip_horizontal_space(text, pos)
        if next_pos < length and text[next_pos] == ".":
            dot_pos = next_pos
            while dot_pos < length and (text[dot_pos] == "." or text[dot_pos] in " \t"):
                dot_pos += 1
            if dot_pos < length and _is_chain_follower(text[dot_pos]):
                pos = dot_pos
                continue
            break
        if next_pos < length and text[next_pos] in "[(":
            pos = next_pos
            continue
        break
    if segments == 0:
        return start, None
    return pos, last_key


def _consume_unquoted_chunk(text: str, start: int) -> int:
    """Consume one unquoted credential-value chunk stopping at delimiters."""
    pos = start
    length = len(text)
    while pos < length:
        char = text[pos]
        if char in " \t\r\n,;}]":
            break
        if (
            char == "\\"
            and pos + 2 < length
            and text[pos + 1] == "n"
            and text[pos + 2] in " \t"
        ):
            break
        pos += 1
    return pos


def _consume_folded_unquoted_value(text: str, start: int) -> int:
    """Consume an unquoted credential value plus indented wrapped lines."""
    pos = _consume_unquoted_chunk(text, start)
    if pos == start:
        return start
    length = len(text)
    while pos < length:
        if text[pos] == "\n":
            continuation_start = pos + 1
        elif text[pos : pos + 2] == "\\n":
            continuation_start = pos + 2
        else:
            break
        if continuation_start >= length or text[continuation_start] not in " \t":
            break
        token_start = _skip_horizontal_space(text, continuation_start)
        token_end = _consume_unquoted_chunk(text, token_start)
        if token_end <= token_start:
            break
        pos = token_end
    return pos


def _parse_credential_value(text: str, start: int) -> tuple[int, str] | None:
    """Parse a credential value, preserving quoted/multiline values."""
    if start >= len(text):
        return None
    if text.startswith(REDACTED, start):
        return start + len(REDACTED), REDACTED
    first = text[start]
    if first in {'"', "'"}:
        end = _consume_quoted(text, start)
        if end is None:
            end = _consume_header_line(text, start)
        return end, f"{first}{REDACTED}{first}"
    end = _consume_folded_unquoted_value(text, start)
    if end <= start:
        return None
    return end, REDACTED


def _parse_assignment_value(
    text: str,
    start: int,
) -> tuple[int, int, str] | None:
    """Parse separator whitespace plus a credential value after a key."""
    pos = _skip_space(text, start)
    if pos >= len(text) or text[pos] not in ":=":
        return None
    value_start = _skip_space(text, pos + 1)
    parsed = _parse_credential_value(text, value_start)
    if parsed is None:
        return None
    value_end, value_replacement = parsed
    return value_end, value_start, value_replacement


def _scan_chain_assignment(
    text: str,
    start: int,
) -> tuple[int, tuple[int, str] | None]:
    """Return chain end and optional (value_end, replacement) assignment."""
    chain_end, final_key = _parse_credential_chain(text, start)
    if final_key is None or not _is_credential_key_like(final_key):
        return chain_end, None
    parsed = _parse_assignment_value(text, chain_end)
    if parsed is None:
        return chain_end, None
    value_end, value_start, value_replacement = parsed
    return chain_end, (
        value_end,
        f"{text[start:value_start]}{value_replacement}",
    )


def _redact_credential_assignments(text: str, *, depth: int = 0) -> str:
    """Linear scan that redacts credential assignments with multiline values."""
    pieces: list[str] = []
    cursor = 0
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char in {'"', "'"}:
            if index > 0 and text[index - 1] == "\\":
                index += 1
                continue
            _chain_end, matched = _scan_chain_assignment(text, index)
            if matched is not None:
                end, replacement = matched
                pieces.append(text[cursor:index])
                pieces.append(replacement)
                cursor = end
                index = end
                continue
            quote_end = _consume_quoted(text, index)
            if quote_end is not None:
                inner = text[index + 1 : quote_end - 1]
                redacted_inner = (
                    inner
                    if depth >= _MAX_QUOTE_DEPTH
                    else _redact_credential_assignments(inner, depth=depth + 1)
                )
                if redacted_inner != inner:
                    pieces.append(text[cursor:index])
                    pieces.append(char)
                    pieces.append(redacted_inner)
                    pieces.append(char)
                    cursor = quote_end
                index = quote_end
                continue
            index += 1
            continue
        if char in _KEY_CHARS or char == ".":
            if index > 0 and text[index - 1] in _KEY_PREV_CHARS:
                index += 1
                continue
            chain_end, matched = _scan_chain_assignment(text, index)
            if matched is not None:
                end, replacement = matched
                pieces.append(text[cursor:index])
                pieces.append(replacement)
                cursor = end
                index = end
                continue
            index = chain_end if chain_end > index else index + 1
            continue
        index += 1
    pieces.append(text[cursor:])
    return "".join(pieces)


def _json_value_end(text: str, start: int) -> int | None:
    """Return the end index of one JSON value token/container from ``start``."""
    if start >= len(text):
        return None
    char = text[start]
    if char == '"':
        return _consume_quoted(text, start)
    if char in "{[":
        return _consume_json_container(text, start)
    end = start
    while end < len(text) and text[end] not in ",}] \t\r\n":
        end += 1
    return end if end > start else None


def _skip_json_whitespace(text: str, start: int) -> int:
    """Return the first non-JSON-whitespace index at/after ``start``."""
    pos = start
    length = len(text)
    while pos < length and text[pos] in " \t\r\n":
        pos += 1
    return pos


def _json_sensitive_value_span(
    text: str,
    after_colon: int,
) -> tuple[int, int] | None:
    """Return the start/end span of a JSON value after a sensitive key."""
    value_start = _skip_json_whitespace(text, after_colon)
    value_end = _json_value_end(text, value_start)
    if value_end is None:
        return None
    return value_start, value_end


def _redact_literal_secrets(text: str, secrets: Sequence[str]) -> str:
    """Replace literal known-secret values, longest first."""
    result = text
    for secret in secrets:
        if secret:
            result = result.replace(secret, REDACTED)
    return result


def _redact_json_string_value(
    token: str,
    secrets: Sequence[str],
) -> str | None:
    """Redact one decoded JSON string value, returning None if unchanged."""
    try:
        decoded = json.loads(token)
    except ValueError:
        return None
    if not isinstance(decoded, str):
        return None
    redacted_value = _redact_plain_text(decoded, secrets)
    if redacted_value == decoded:
        return None
    return json.dumps(redacted_value, ensure_ascii=False)


def _redact_json_key_entry(
    text: str,
    start: int,
    token: str,
    colon_pos: int,
    secrets: Sequence[str],
) -> tuple[int, str] | None:
    """Redact one JSON object key and/or a sensitive key's value span."""
    end = start + len(token)
    try:
        decoded_key = json.loads(token)
    except ValueError:
        return None
    if not isinstance(decoded_key, str):
        return None
    redacted_key = _redact_literal_secrets(decoded_key, secrets)
    key_token = token
    if redacted_key != decoded_key:
        key_token = json.dumps(redacted_key, ensure_ascii=False)
    if _is_sensitive_json_key(decoded_key) or _is_sensitive_json_key(redacted_key):
        span = _json_sensitive_value_span(text, colon_pos + 1)
        if span is not None:
            value_start, value_end = span
            return value_end, f'{key_token}{text[end:value_start]}"{REDACTED}"'
    if redacted_key != decoded_key:
        return end, key_token
    return None


def _redact_json_document(text: str, secrets: Sequence[str]) -> str | None:
    """Redact credential keys/values inside valid JSON, preserving formatting."""
    try:
        json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None
    pieces: list[str] = []
    cursor = 0
    index = 0
    length = len(text)
    while index < length:
        if text[index] != '"':
            index += 1
            continue
        end = _consume_quoted(text, index)
        if end is None:
            return None
        probe = _skip_json_whitespace(text, end)
        token = text[index:end]
        if probe < length and text[probe] == ":":
            key_redaction = _redact_json_key_entry(
                text,
                index,
                token,
                probe,
                secrets,
            )
            if key_redaction is not None:
                replace_end, key_replacement = key_redaction
                pieces.append(text[cursor:index])
                pieces.append(key_replacement)
                cursor = replace_end
                index = replace_end
                continue
            index = end
            continue
        value_replacement = _redact_json_string_value(token, secrets)
        if value_replacement is not None:
            pieces.append(text[cursor:index])
            pieces.append(value_replacement)
            cursor = end
        index = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def _redact_plain_text(text: str, secrets: Sequence[str]) -> str:
    """Redact non-JSON text with literal secrets and line-aware scanners."""
    result = _redact_literal_secrets(text, secrets)
    result = _redact_authorizations(result)
    result = _BEARER_RE.sub(f"Bearer {REDACTED}", result)
    result = _API_KEY_RE.sub(REDACTED, result)
    return _redact_credential_assignments(result)


def redact_text(text: str, secrets: Sequence[str] = ()) -> str:
    """Redact known secrets and credential/token patterns from text."""
    ordered_secrets = clean_secrets(secrets)
    stripped = text.lstrip()
    if stripped and stripped[0] in '{["':
        redacted_json = _redact_json_document(text, ordered_secrets)
        if redacted_json is not None:
            return redacted_json
    return _redact_plain_text(text, ordered_secrets)


def normalize_paths(
    text: str,
    path_rules: Sequence[tuple[str, str]],
) -> str:
    """Strip known absolute server path prefixes from text."""
    result = text
    for prefix, replacement in path_rules:
        if not prefix:
            continue
        pattern = re.compile(
            r"(?<![A-Za-z0-9_.-])" + re.escape(prefix) + r"(?![A-Za-z0-9_.-])",
        )

        def _replace(_match: re.Match[str], value: str = replacement) -> str:
            return value

        result = pattern.sub(_replace, result)
    return result


def truncate_with_marker(text: str, limit: int) -> str:
    """Bound text to ``limit`` characters including a truncation marker."""
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= len(TRUNCATION_MARKER):
        return TRUNCATION_MARKER[:limit]
    return text[: limit - len(TRUNCATION_MARKER)] + TRUNCATION_MARKER


def split_text_frames(
    text: str,
    limit: int = MAX_THINKING_FRAME_CHARS,
) -> list[str]:
    """Split text into ordered non-empty frames of at most ``limit`` chars."""
    if limit <= 0 or not text:
        return []
    return [text[start : start + limit] for start in range(0, len(text), limit)]


@dataclass(frozen=True, slots=True)
class ActivitySanitizer:
    """Apply shared activity redaction, path normalization, and bounds."""

    secrets: tuple[str, ...] = ()
    path_rules: tuple[tuple[str, str], ...] = ()

    def clean(self, text: str) -> str:
        """Redact secrets then normalize paths before any truncation."""
        return normalize_paths(redact_text(text, self.secrets), self.path_rules)

    def thinking_frames(self, text: str) -> list[str]:
        """Return bounded thinking delta frames preserving all reasoning text."""
        return split_text_frames(self.clean(text), MAX_THINKING_FRAME_CHARS)

    def tool_arguments(self, text: str) -> str:
        """Return bounded sanitized tool arguments."""
        return truncate_with_marker(self.clean(text), MAX_ARGUMENTS_CHARS)

    def tool_summary(self, text: str) -> str:
        """Redact line-aware raw text, collapse, normalize paths, then bound."""
        redacted = redact_text(text, self.secrets)
        collapsed = " ".join(redacted.split())
        normalized = normalize_paths(collapsed, self.path_rules)
        return truncate_with_marker(normalized, MAX_SUMMARY_CHARS)

    def tool_name(self, text: str) -> str:
        """Return a bounded sanitized tool name."""
        return truncate_with_marker(self.clean(text), MAX_TOOL_NAME_CHARS)

    def call_id(self, text: str) -> str:
        """Return a bounded sanitized tool call id."""
        return truncate_with_marker(self.clean(text), MAX_CALL_ID_CHARS)
