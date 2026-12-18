"""Bounds, secret redaction, and path normalization for transient activity frames.

The helpers in this module are deliberately free of application settings so the
isolated Harness child and the backend API can share identical redaction,
path-normalization, framing, and truncation rules. Callers supply the secret
values and absolute path prefixes that are safe to redact in their process.
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

MAX_ARGUMENTS_CHARS = 4000
MAX_SUMMARY_CHARS = 1000
MAX_THINKING_FRAME_CHARS = 4000
MAX_TOOL_NAME_CHARS = 200
MAX_CALL_ID_CHARS = 256
TRUNCATION_MARKER = "…[truncated]"
REDACTED = "[redacted]"
SERVER_ROOT_PREFIX = "/opt/atoms-demo"

_DOUBLE_QUOTED_VALUE = r'"(?:\\.|[^"\\\n])*"'
_SINGLE_QUOTED_VALUE = r"'(?:\\.|[^'\\\n])*'"
_QUOTED_VALUE = rf"(?:{_DOUBLE_QUOTED_VALUE}|{_SINGLE_QUOTED_VALUE})"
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
_CREDENTIAL_KEY = (
    r"(?:[A-Za-z0-9_-]+[_-]KEY|"
    r"(?:[A-Za-z0-9_-]+[_-])?"
    r"(?:TOKEN|API_KEY|APIKEY|SECRET|PASSWORD|PASSWD|PASS|PWD)|"
    r"(?-i:[a-z][a-z0-9]*(?:Token|Key|Secret|Password|Passwd|Pwd)))"
)
_UNQUOTED_VALUE_CHUNK = r"(?:[^\s,;}\]\\]|\\(?!n[ \t]+))+"
_FOLDED_UNQUOTED_VALUE = (
    rf"{_UNQUOTED_VALUE_CHUNK}"
    rf"(?:{_FOLDED_LINE_BREAK}[ \t]+{_UNQUOTED_VALUE_CHUNK})*"
)
_CREDENTIAL_VALUE = rf"(?:{_QUOTED_VALUE}|\[redacted\]|{_FOLDED_UNQUOTED_VALUE})"
_CREDENTIAL_ASSIGNMENT_RE = re.compile(
    r"""(?i)(?<![A-Za-z0-9_-])(?P<flag>--?)?(?P<keyquote>["']?)"""
    rf"""(?P<key>{_CREDENTIAL_KEY})"""
    r"""(?P=keyquote)(?![A-Za-z0-9_-])(?P<sep>\s*[:=]\s*)"""
    rf"""(?P<value>{_CREDENTIAL_VALUE})""",
)
_SUBSCRIPT_CREDENTIAL_ASSIGNMENT_RE = re.compile(
    r"""(?i)(?<![A-Za-z0-9_])(?P<prefix>[A-Za-z_][A-Za-z0-9_.]*[ \t]*\[[ \t]*)"""
    rf"""(?P<keyquote>["'])(?P<key>{_CREDENTIAL_KEY})(?P=keyquote)"""
    r"""(?P<close>[ \t]*\][ \t]*)(?P<sep>\s*[:=]\s*)"""
    rf"""(?P<value>{_CREDENTIAL_VALUE})""",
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


def _replacement_for_value(value: str) -> str:
    """Return REDACTED preserving the original quote style, or unchanged."""
    if value in (f'"{REDACTED}"', f"'{REDACTED}'", REDACTED):
        return value
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        quote = value[0]
        return f"{quote}{REDACTED}{quote}"
    return REDACTED


def _consume_quoted(text: str, start: int) -> int | None:
    """Return the end index of a quoted string starting at ``start``."""
    quote = text[start]
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == quote:
            return index + 1
        if char == "\n":
            return None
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


def _parse_quoted_key_json_value(
    text: str,
    start: int,
) -> tuple[int, str] | None:
    """Parse a quoted-key JSON non-string value without consuming later fields."""
    if start >= len(text):
        return None
    first = text[start]
    if first in "{[":
        end = _consume_json_container(text, start)
        if end is not None:
            return end, f'"{REDACTED}"'
    literal = _JSON_LITERAL_RE.match(text, start)
    if literal is not None:
        return literal.end(), f'"{REDACTED}"'
    if first in ",}]":
        return None
    end = start
    while end < len(text) and text[end] not in ",}]\n":
        end += 1
    if end > start and text[start:end].strip():
        return end, REDACTED
    return None


def _parse_bare_authorization_value(
    text: str,
    start: int,
) -> tuple[int, str] | None:
    """Parse a bare Authorization value line plus folded continuation lines."""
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


def _replace_credential(match: re.Match[str]) -> str:
    """Redact one credential assignment value while keeping the key."""
    flag = match.group("flag") or ""
    keyquote = match.group("keyquote")
    key = match.group("key")
    separator = match.group("sep")
    value = match.group("value")
    if value in {REDACTED, f'"{REDACTED}"', f"'{REDACTED}'"}:
        return match.group(0)
    return f"{flag}{keyquote}{key}{keyquote}{separator}{_replacement_for_value(value)}"


def _replace_subscript_credential(match: re.Match[str]) -> str:
    """Redact a subscript credential assignment, preserving the assignment."""
    value = match.group("value")
    if value in {REDACTED, f'"{REDACTED}"', f"'{REDACTED}'"}:
        return match.group(0)
    return (
        f"{match.group('prefix')}{match.group('keyquote')}{match.group('key')}"
        f"{match.group('keyquote')}{match.group('close')}{match.group('sep')}"
        f"{_replacement_for_value(value)}"
    )


def redact_text(text: str, secrets: Sequence[str] = ()) -> str:
    """Redact known secrets and credential/token patterns from text."""
    result = text
    for secret in secrets:
        if secret:
            result = result.replace(secret, REDACTED)
    result = _redact_authorizations(result)
    result = _BEARER_RE.sub(f"Bearer {REDACTED}", result)
    result = _API_KEY_RE.sub(REDACTED, result)
    result = _SUBSCRIPT_CREDENTIAL_ASSIGNMENT_RE.sub(
        _replace_subscript_credential,
        result,
    )
    return _CREDENTIAL_ASSIGNMENT_RE.sub(_replace_credential, result)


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
