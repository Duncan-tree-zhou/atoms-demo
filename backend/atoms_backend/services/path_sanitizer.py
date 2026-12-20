"""Sanitize absolute server/workspace paths from assistant chat messages.

The helpers in this module are pure and shared by the worker Harness child and
the backend API/coordinator. They rewrite known server/workspace/staging/data
roots, generic host filesystem roots, ``.dsh-home`` internals, and ``file://``
paths into relative or redacted text while preserving markdown links, images,
inline code, public URLs, app routes, and ordinary prose.
"""

import string
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

DEFAULT_SERVER_ROOT = "/opt/atoms-demo"
DEFAULT_DATA_ROOT = "/opt/atoms-demo/data"
DEFAULT_WORKSPACES_ROOT = "/opt/atoms-demo/data/workspaces"
INTERNAL_REDACTED = "redacted"
HOME_PLACEHOLDER = "home"
WORKSPACE_ROOT_PLACEHOLDER = "."
DATA_ROOT_RELATIVE = "data"
SERVER_ROOT_RELATIVE = "server"
WORKSPACES_ROOT_RELATIVE = "workspaces"
MAX_STREAM_HOLDBACK = 1024
_MALFORMED_LOOKAHEAD_CHARS = 512
_BOUNDARY_SENTINEL = "\x00"

_PATH_SEGMENT_CHARS = frozenset(string.ascii_letters + string.digits + "._~%+-")
_SLASH_BLOCK_CHARS = _PATH_SEGMENT_CHARS | frozenset("/")
_POST_PATH_PUNCTUATION = frozenset(")]}")
_CONTINUATION_END_CHARS = frozenset(" \t\r\n\v\f\"'`<>,;!?|\\#")
_PATH_TERMINATOR_CHARS = frozenset("\"'`<>()[]{},;:!?|\\")
_RECENT_LIMIT = 8
_HOME_ROOTS = ("/Users", "/home")
_GENERIC_HOST_ROOTS = (
    "Volumes",
    "app",
    "bin",
    "boot",
    "checkpoints",
    "data",
    "datasets",
    "deploy",
    "dev",
    "etc",
    "lib",
    "lib64",
    "media",
    "mnt",
    "models",
    "nix",
    "opt",
    "private",
    "proc",
    "releases",
    "root",
    "run",
    "sbin",
    "snap",
    "snapshot",
    "srv",
    "sys",
    "tmp",
    "training",
    "usr",
    "var",
    "workspace",
    "workspaces",
)


class _Match(NamedTuple):
    """One successful rewrite: replacement text, consumed chars, continuation."""

    replacement: str
    consumed: int
    continuation: bool = False


@dataclass(slots=True)
class _BracketState:
    """Path-like bracket group tracked while emitting literal text."""

    open_char: str
    path_like: bool = True
    seen_content: bool = False


class _NeedMoreType:
    """Marker returned when more input is required to decide a rewrite."""


_NEED_MORE = _NeedMoreType()
_MatchResult = _Match | _NeedMoreType | None


def _is_segment_char(char: str) -> bool:
    """Return whether ``char`` continues a path segment name."""
    return char in _PATH_SEGMENT_CHARS


def _is_path_terminator(char: str) -> bool:
    """Return whether ``char`` ends a path token in prose or markdown."""
    return char.isspace() or char in _PATH_TERMINATOR_CHARS


def _is_file_authority_char(char: str) -> bool:
    """Return whether ``char`` can appear in a ``file://`` URL authority."""
    return char.isascii() and (char.isalnum() or char in ".-_~%:@+")


def _is_markdown_punctuation(char: str) -> bool:
    """Return whether ``char`` is CommonMark punctuation/symbol text."""
    return char in string.punctuation or unicodedata.category(char).startswith(
        ("P", "S"),
    )


_BRACKET_PAIRS = {"(": ")", "[": "]", "{": "}"}


def _normalize_prefix(value: Path | str | None) -> str:
    """Return a slash-trimmed absolute POSIX prefix, or empty if invalid."""
    if value is None:
        return ""
    raw = str(value).strip()
    if not raw.startswith("/"):
        return ""
    return raw.rstrip("/")


def _add_prefix_variants(target: set[str], value: Path | str | None) -> None:
    """Add raw and resolved absolute variants of one configured path prefix."""
    raw = _normalize_prefix(value)
    if not raw:
        return
    target.add(raw)
    try:
        resolved = _normalize_prefix(Path(raw).resolve(strict=False))
    except (OSError, RuntimeError, ValueError):
        return
    if resolved:
        target.add(resolved)


def _ordered_prefixes(values: set[str]) -> tuple[str, ...]:
    """Return unique prefixes longest-first for deterministic matching."""
    return tuple(sorted(values, key=lambda value: (-len(value), value)))


@dataclass(frozen=True, slots=True)
class AssistantPathSanitizer:
    """Immutable rewrite rules for one session's assistant chat text."""

    workspace_prefixes: tuple[str, ...] = ()
    workspaces_roots: tuple[str, ...] = ()
    data_roots: tuple[str, ...] = ()
    server_roots: tuple[str, ...] = ()

    @classmethod
    def for_workspace(
        cls,
        *,
        workspace_path: Path | str | None = None,
        session_id: str | None = None,
        data_dir: Path | str | None = None,
        server_root: Path | str | None = None,
    ) -> "AssistantPathSanitizer":
        """Build rules for a session workspace and configured data/server roots."""
        _ = session_id  # reserved for callers; prefixes derive from paths.
        workspace_candidates: set[str] = set()
        workspaces_candidates: set[str] = {
            DEFAULT_WORKSPACES_ROOT,
        }
        data_candidates: set[str] = {DEFAULT_DATA_ROOT}
        server_candidates: set[str] = {DEFAULT_SERVER_ROOT}

        _add_prefix_variants(workspace_candidates, workspace_path)
        for candidate in tuple(workspace_candidates):
            parent = Path(candidate).parent
            if parent.name == "workspaces":
                _add_prefix_variants(workspaces_candidates, parent)
                data_parent = parent.parent
                _add_prefix_variants(data_candidates, data_parent)
                if data_parent.name == "data":
                    _add_prefix_variants(server_candidates, data_parent.parent)
        if data_dir is not None:
            _add_prefix_variants(data_candidates, data_dir)
            data_path = Path(str(data_dir).strip())
            _add_prefix_variants(workspaces_candidates, data_path / "workspaces")
            if data_path.name == "data":
                _add_prefix_variants(server_candidates, data_path.parent)
        if server_root is not None:
            _add_prefix_variants(server_candidates, server_root)
            server_path = Path(str(server_root).strip())
            _add_prefix_variants(data_candidates, server_path / "data")
            _add_prefix_variants(
                workspaces_candidates,
                server_path / "data" / "workspaces",
            )
        return cls(
            workspace_prefixes=_ordered_prefixes(workspace_candidates),
            workspaces_roots=_ordered_prefixes(workspaces_candidates),
            data_roots=_ordered_prefixes(data_candidates),
            server_roots=_ordered_prefixes(server_candidates),
        )

    def sanitize(self, text: str) -> str:
        """Sanitize one complete assistant text string."""
        stream = StreamingAssistantPathSanitizer(self)
        return stream.feed(text) + stream.flush()


class StreamingAssistantPathSanitizer:
    """Stateful sanitizer for arbitrarily split assistant text deltas.

    Safe text is emitted immediately. Only a bounded suffix that could still
    become an absolute server/workspace path (or a markdown link target path)
    is held back until the next delta or the final flush. Concatenating all
    ``feed`` outputs plus ``flush`` equals the batch sanitizer output for the
    same complete text.
    """

    def __init__(self, sanitizer: AssistantPathSanitizer) -> None:
        self._sanitizer = sanitizer
        self._pending = ""
        self._prev_char = _BOUNDARY_SENTINEL
        self._prev_was_replacement_separator = False
        self._recent = ""
        self._path_continuation = False
        self._continuation_link_target = False
        self._continuation_brackets: list[str] = []
        self._literal_brackets: list[_BracketState] = []
        self._emphasis_open: list[tuple[str, int]] = []
        self._pending_emphasis_char: str | None = None
        self._pending_emphasis_len = 0
        self._pending_emphasis_before = _BOUNDARY_SENTINEL
        self._last_delimiter_kind: str | None = None
        self._last_delimiter_char: str | None = None
        names: set[str] = set(_GENERIC_HOST_ROOTS)
        for prefixes in (
            sanitizer.workspace_prefixes,
            sanitizer.workspaces_roots,
            sanitizer.data_roots,
            sanitizer.server_roots,
            _HOME_ROOTS,
            ("/.dsh-home",),
        ):
            for prefix in prefixes:
                normalized = _normalize_prefix(prefix)
                if normalized:
                    names.add(normalized[1:])
        self._absolute_name_candidates = tuple(
            sorted(names, key=len, reverse=True),
        )
        followup_names = {
            normalized[1:]
            for prefixes in (
                sanitizer.workspace_prefixes,
                sanitizer.workspaces_roots,
                sanitizer.data_roots,
                sanitizer.server_roots,
                (
                    DEFAULT_SERVER_ROOT,
                    DEFAULT_DATA_ROOT,
                    DEFAULT_WORKSPACES_ROOT,
                    "/Users",
                    "/home",
                    "/root",
                    "/.dsh-home",
                ),
            )
            for prefix in prefixes
            if (normalized := _normalize_prefix(prefix))
        }
        self._file_followup_concrete_names = tuple(
            sorted(followup_names, key=len, reverse=True),
        )
        self._discard_segment = False
        self._segment_mode: str | None = None
        self._segment_seen = False
        self._malformed_file_mode = False
        self._malformed_brackets: list[str] = []
        self._malformed_bracket_context = False
        self._malformed_at_start = False
        self._bare_file_scheme_followup = False
        self._file_followup_closer_punct = False
        self._start_file_followup = False
        self._file_followup_stage: str | None = None
        self._file_followup_tokens_left = 0
        self._file_followup_url_like = False
        self._file_followup_prefix = ""
        self._file_followup_tail = ""

    @property
    def buffered_length(self) -> int:
        """Return the number of chars currently held back."""
        return len(self._pending)

    def feed(self, delta: str) -> str:
        """Consume one streamed delta and return newly safe sanitized text."""
        if not delta:
            return ""
        self._pending += delta
        return self._drain(final=False)

    def flush(self) -> str:
        """Flush remaining buffered text safely at end of stream."""
        output = self._drain(final=True)
        if self._pending:
            # Matchers always resolve at final; keep a fail-safe fallback so
            # pending can never leak raw text if a future edit regresses that.
            output += self._sanitizer_redact_pending()
            self._pending = ""
        self._discard_segment = False
        self._segment_mode = None
        self._segment_seen = False
        self._malformed_file_mode = False
        self._malformed_brackets.clear()
        self._malformed_bracket_context = False
        self._malformed_at_start = False
        self._bare_file_scheme_followup = False
        self._file_followup_closer_punct = False
        self._start_file_followup = False
        self._clear_file_followup()
        self._clear_continuation()
        self._reset_emphasis()
        self._literal_brackets.clear()
        self._prev_was_replacement_separator = False
        return output

    def _sanitizer_redact_pending(self) -> str:
        """Fail-safe redaction for any unresolved final buffer."""
        raw = self._pending
        if raw.startswith("/"):
            return INTERNAL_REDACTED
        return raw

    def _drain(self, *, final: bool) -> str:  # noqa: C901, PLR0912, PLR0915
        """Process as much of the pending buffer as is safe to emit."""
        parts: list[str] = []
        while True:
            if self._malformed_file_mode:
                if not self._consume_malformed_file_suffix(final):
                    break
                continue
            if self._segment_mode is not None:
                if not self._process_segment(final, parts):
                    break
                continue
            if self._discard_segment:
                consumed = self._consume_discard_prefix()
                if consumed:
                    self._pending = self._pending[consumed:]
                if not self._pending:
                    break
                continue
            if not self._pending:
                break
            text = self._pending
            length = len(text)
            index = 0
            literal_start = 0
            hold = False
            entered_segment = False
            entered_malformed = False
            while index < length:
                char = text[index]
                if char in "/.fF":
                    if not self._could_start_candidate(char, text, index, final):
                        index += 1
                        continue
                    if index > literal_start:
                        self._emit_literal(text[literal_start:index], parts)
                        literal_start = index
                    self._finalize_pending_emphasis(char)
                    if char == "/":
                        allowed = (
                            self._slash_start_allowed()
                            or text.startswith("//", index)
                            or self._continuation_known_root_allowed(
                                text[index:],
                            )
                            or self._file_followup_root_allowed(text[index:])
                        )
                    elif char == ".":
                        allowed = (
                            self._dot_start_allowed()
                            or self._file_followup_dot_allowed(text[index:])
                        )
                    else:
                        allowed = self._file_start_allowed()
                    if not allowed:
                        suffix = text[index:]
                        if (
                            not final
                            and suffix
                            and all(slash == "/" for slash in suffix)
                        ):
                            self._pending = suffix
                            hold = True
                            break
                        self._emit_literal(char, parts)
                        index += 1
                        literal_start = index
                        continue
                    result = self._match_at_start(text[index:], final)
                    if isinstance(result, _NeedMoreType):
                        self._pending = text[index:]
                        if self._enter_segment_mode(self._pending):
                            entered_segment = True
                            break
                        if not final and len(self._pending) >= MAX_STREAM_HOLDBACK:
                            fallback = self._forced_fallback(self._pending)
                            if fallback is not None:
                                self._emit_replacement(
                                    fallback.replacement,
                                    parts,
                                    continuation=fallback.continuation,
                                )
                                self._pending = self._pending[fallback.consumed :]
                                if self._malformed_file_mode:
                                    entered_malformed = True
                                else:
                                    self._discard_segment = True
                                hold = True
                                break
                        hold = True
                        break
                    if result is not None:
                        self._emit_replacement(
                            result.replacement,
                            parts,
                            continuation=result.continuation,
                        )
                        index += result.consumed
                        literal_start = index
                        if self._malformed_file_mode:
                            self._pending = text[index:]
                            entered_malformed = True
                            break
                        continue
                    if (
                        self._bare_file_scheme_followup
                        and char in "fF"
                        and text[index : index + 7].lower() == "file://"
                    ):
                        self._bare_file_scheme_followup = False
                        self._emit_literal(text[index : index + 7], parts)
                        index += 7
                        literal_start = index
                        self._begin_file_followup()
                        continue
                    self._bare_file_scheme_followup = False
                    self._emit_literal(char, parts)
                    index += 1
                    literal_start = index
                    continue
                index += 1
            if entered_malformed:
                continue
            if entered_segment:
                continue
            if hold:
                break
            if literal_start < length:
                self._emit_literal(text[literal_start:length], parts)
            self._pending = ""
            break
        return "".join(parts)

    def _emit_literal(self, chunk: str, parts: list[str]) -> None:
        """Append literal text and update boundary/continuation state."""
        if not chunk:
            return
        parts.append(chunk)
        self._update_file_followup(chunk)
        if self._path_continuation:
            self._advance_continuation(chunk)
        self._process_brackets_chunk(chunk)
        self._process_emphasis_chunk(chunk)
        self._prev_char = chunk[-1]
        self._prev_was_replacement_separator = False
        if len(chunk) >= _RECENT_LIMIT:
            self._recent = chunk[-_RECENT_LIMIT:]
        else:
            self._recent = (self._recent + chunk)[-_RECENT_LIMIT:]

    def _process_brackets_chunk(self, chunk: str) -> None:  # noqa: C901, PLR0912
        """Track balanced path-like brackets across literal output."""
        last_char = self._prev_char
        continuation_fresh = False
        for char in chunk:
            if continuation_fresh and not self._advance_continuation_char(char):
                continuation_fresh = False
            if char in "([{":
                initial = (
                    char != "["
                    or last_char in _PATH_SEGMENT_CHARS
                    or (last_char == "/")
                )
                self._literal_brackets.append(
                    _BracketState(char, path_like=initial),
                )
            elif char in ")]}":
                if (
                    self._literal_brackets
                    and _BRACKET_PAIRS[self._literal_brackets[-1].open_char] == char
                ):
                    state = self._literal_brackets.pop()
                    if state.path_like:
                        was_continuation = self._path_continuation
                        self._path_continuation = True
                        self._continuation_link_target = False
                        self._continuation_brackets = []
                        if not was_continuation:
                            continuation_fresh = True
            else:
                if char.isspace() or char == ":":
                    for state in self._literal_brackets:
                        state.path_like = False
                if self._literal_brackets:
                    top = self._literal_brackets[-1]
                    if not top.seen_content:
                        top.seen_content = True
                        if char == "/":
                            top.path_like = False
            last_char = char

    def _reset_emphasis(self) -> None:
        """Reset Markdown emphasis delimiter tracking."""
        self._emphasis_open.clear()
        self._pending_emphasis_char = None
        self._pending_emphasis_len = 0
        self._pending_emphasis_before = _BOUNDARY_SENTINEL
        self._last_delimiter_kind = None
        self._last_delimiter_char = None

    def _process_emphasis_chunk(self, chunk: str) -> None:
        """Track emphasis delimiter runs across emitted literal chunks."""
        index = 0
        last_char = self._prev_char
        while index < len(chunk):
            if self._pending_emphasis_char is not None:
                run_char = self._pending_emphasis_char
                extend = 0
                while index + extend < len(chunk) and chunk[index + extend] == run_char:
                    extend += 1
                if extend:
                    self._pending_emphasis_len += extend
                    index += extend
                    last_char = run_char
                    if index >= len(chunk):
                        return
                next_char = chunk[index]
                self._finalize_pending_emphasis(next_char)
                last_char = run_char
                continue
            char = chunk[index]
            if char in "_~":
                run_end = index
                while run_end < len(chunk) and chunk[run_end] == char:
                    run_end += 1
                run_len = run_end - index
                before = last_char
                if run_end == len(chunk):
                    self._pending_emphasis_char = char
                    self._pending_emphasis_len = run_len
                    self._pending_emphasis_before = before
                    return
                self._classify_emphasis_run(
                    char,
                    run_len,
                    before,
                    chunk[run_end],
                )
                last_char = char
                index = run_end
                continue
            last_char = char
            index += 1

    def _finalize_pending_emphasis(self, next_char: str) -> None:
        """Classify a trailing delimiter run once its next char is known."""
        char = self._pending_emphasis_char
        if char is None:
            return
        length = self._pending_emphasis_len
        before = self._pending_emphasis_before
        self._pending_emphasis_char = None
        self._pending_emphasis_len = 0
        self._pending_emphasis_before = _BOUNDARY_SENTINEL
        self._classify_emphasis_run(char, length, before, next_char)

    def _classify_emphasis_run(
        self,
        char: str,
        length: int,
        before: str,
        after: str,
    ) -> None:
        """Classify ``_``/``~`` runs using CommonMark-style flanking rules."""
        before_ws = before == _BOUNDARY_SENTINEL or before.isspace()
        after_ws = after in ("", _BOUNDARY_SENTINEL) or after.isspace()
        before_punct = not before_ws and _is_markdown_punctuation(before)
        after_punct = not after_ws and _is_markdown_punctuation(after)
        left_flanking = (not after_ws) and (
            (not after_punct) or before_ws or before_punct
        )
        right_flanking = (not before_ws) and (
            (not before_punct) or after_ws or after_punct
        )
        can_open = left_flanking and ((not right_flanking) or before_punct)
        can_close = right_flanking and ((not left_flanking) or after_punct)
        closing = False
        if can_close:
            for index in range(len(self._emphasis_open) - 1, -1, -1):
                if self._emphasis_open[index][0] == char:
                    self._emphasis_open.pop(index)
                    closing = True
                    break
        if closing:
            kind = "closing"
        elif can_open:
            self._emphasis_open.append((char, length))
            kind = "opening"
        else:
            kind = "segment"
        self._last_delimiter_kind = kind
        self._last_delimiter_char = char

    def _continuation_known_root_allowed(self, text: str) -> bool:
        """Allow concrete server/workspace/home roots inside continuation."""
        if not self._path_continuation:
            return False
        for prefix in (
            *self._sanitizer.workspace_prefixes,
            *self._sanitizer.workspaces_roots,
            *self._sanitizer.data_roots,
            *self._sanitizer.server_roots,
            "/Users/",
            "/Users",
        ):
            if prefix and (text.startswith(prefix) or prefix.startswith(text)):
                return True
        return False

    def _advance_continuation(self, chunk: str) -> None:
        """Track brackets/terminators while emitting a rewritten path token."""
        for char in chunk:
            if not self._advance_continuation_char(char):
                return

    def _advance_continuation_char(self, char: str) -> bool:
        """Advance continuation state by one char; False if it was cleared."""
        if char in _CONTINUATION_END_CHARS:
            self._clear_continuation()
            return False
        if char in "([{":
            self._continuation_brackets.append(char)
        elif char in ")]}":
            if (
                self._continuation_brackets
                and _BRACKET_PAIRS[self._continuation_brackets[-1]] == char
            ):
                self._continuation_brackets.pop()
            elif char == ")" and self._continuation_link_target:
                self._continuation_link_target = False
            else:
                self._clear_continuation()
                return False
        return True

    def _clear_continuation(self) -> None:
        """Clear path-continuation tracking state."""
        self._path_continuation = False
        self._continuation_link_target = False
        self._continuation_brackets.clear()

    def _begin_file_followup(self) -> None:
        """Track a malformed token tail and two following tokens."""
        self._file_followup_stage = "malformed_tail"
        self._file_followup_tokens_left = 2
        self._file_followup_url_like = False
        self._file_followup_prefix = ""
        self._file_followup_tail = ""

    def _clear_file_followup(self) -> None:
        """Reset post-file:// follow-up token tracking."""
        self._file_followup_stage = None
        self._file_followup_tokens_left = 0
        self._file_followup_url_like = False
        self._file_followup_prefix = ""
        self._file_followup_tail = ""

    def _finish_file_followup_token(self) -> None:
        """End one follow-up token and continue while budget remains."""
        if self._file_followup_tokens_left > 1:
            self._file_followup_tokens_left -= 1
            self._file_followup_stage = "pending"
            self._file_followup_url_like = False
            self._file_followup_prefix = ""
            self._file_followup_tail = ""
            return
        self._clear_file_followup()

    def _track_file_followup_char(self, char: str) -> None:
        """Track URL-like text inside the malformed tail or a follow-up token."""
        if len(self._file_followup_prefix) < 16:
            self._file_followup_prefix += char
            prefix = self._file_followup_prefix.lower()
            if prefix.startswith(("http://", "https://", "mailto:", "//")) or (
                "://" in prefix or "](//" in prefix
            ):
                self._file_followup_url_like = True
        self._file_followup_tail = (self._file_followup_tail + char)[-4:]
        tail = self._file_followup_tail.lower()
        if "://" in tail or "](//" in tail:
            self._file_followup_url_like = True

    def _update_file_followup(self, chunk: str) -> None:
        """Advance follow-up token state across emitted literal text."""
        if self._file_followup_stage is None:
            return
        for char in chunk:
            if self._file_followup_stage == "malformed_tail":
                if char.isspace():
                    self._file_followup_stage = "pending"
                    self._file_followup_url_like = False
                    self._file_followup_prefix = ""
                    self._file_followup_tail = ""
                    continue
                self._track_file_followup_char(char)
                continue
            if self._file_followup_stage == "pending":
                if char.isspace() or char in _PATH_TERMINATOR_CHARS:
                    continue
                self._file_followup_stage = "token"
                self._file_followup_url_like = False
                self._file_followup_prefix = ""
                self._file_followup_tail = ""
            if char.isspace():
                self._finish_file_followup_token()
                continue
            self._track_file_followup_char(char)

    def _file_followup_root_allowed(self, text: str) -> bool:
        """Allow concrete roots embedded in a malformed/file follow-up token."""
        if (
            self._file_followup_stage
            not in (
                "malformed_tail",
                "token",
            )
            or self._file_followup_url_like
        ):
            return False
        probe = 0
        while probe < len(text) and text[probe] == "/":
            probe += 1
        remaining = text[probe:]
        return any(
            name.startswith(remaining) or remaining.startswith(name)
            for name in self._file_followup_concrete_names
        )

    def _file_followup_dot_allowed(self, text: str) -> bool:
        """Allow .dsh-home segments embedded in a post-file:// token."""
        if (
            self._file_followup_stage
            not in (
                "malformed_tail",
                "token",
            )
            or self._file_followup_url_like
        ):
            return False
        marker = ".dsh-home"
        return text.startswith(marker) or marker.startswith(text)

    @staticmethod
    def _standalone_file_scheme_terminator(  # noqa: PLR0911
        text: str,
        index: int,
        final: bool,
    ) -> bool | _NeedMoreType:
        """Return whether bare ``file://`` at index ends standalone prose."""
        char = text[index]
        if char in "`\"'":
            if index + 1 >= len(text):
                return True if final else _NEED_MORE
            next_char = text[index + 1]
            return next_char.isspace() or next_char in ")]},.;:!?|\\"
        if char in ".,;:!?)]}":
            if index + 1 >= len(text):
                return True if final else _NEED_MORE
            next_char = text[index + 1]
            if next_char.isspace():
                return True
            if next_char in ".,;:!?)]}\"'`<>|\\":
                decision = StreamingAssistantPathSanitizer._malformed_pathlike_follows(
                    text,
                    index,
                    final,
                )
                if isinstance(decision, _NeedMoreType):
                    return decision
                return not decision
            return False
        return False

    def _malformed_authority_closer_suffix(  # noqa: PLR0911
        self,
        text: str,
        index: int,
        final: bool,
    ) -> bool | _NeedMoreType:
        """Return whether a non-empty authority closer starts malformed suffix."""
        if index + 1 >= len(text):
            return False if final else _NEED_MORE
        next_char = text[index + 1]
        if next_char.isspace():
            return False
        if text[index] == "]" and next_char == "(":
            # Preserve genuine markdown link-label closes [file://host](target);
            # unmatched ]( after an authority is malformed suffix.
            return not any(state.open_char == "[" for state in self._literal_brackets)
        decision = self._malformed_pathlike_follows(
            text,
            index,
            final,
            allow_unmatched_closers=True,
        )
        if isinstance(decision, _NeedMoreType):
            return decision
        if decision:
            return True
        long_decision = self._malformed_long_continuation(text, index, final)
        if isinstance(long_decision, _NeedMoreType):
            return long_decision
        return bool(long_decision)

    @staticmethod
    def _malformed_pathlike_follows(  # noqa: C901, PLR0911, PLR0912
        text: str,
        index: int,
        final: bool,
        *,
        allow_unmatched_closers: bool = False,
    ) -> bool | _NeedMoreType:
        """Return whether punctuation at index continues a path-like suffix.

        A structural/terminator character continues the malformed token only
        when the following characters form a path-like continuation containing
        a non-URL slash before whitespace/markdown close/public URL scheme.
        Otherwise the character is a normal delimiter and is preserved.
        """
        probe = index + 1
        scanned = 0
        brackets = [text[index]] if text[index] in "([{" else []
        while probe < len(text) and scanned < _MALFORMED_LOOKAHEAD_CHARS:
            char = text[probe]
            if char.isspace():
                return False
            if text.startswith("](", probe) and not allow_unmatched_closers:
                return False
            if char in "([{":
                brackets.append(char)
                probe += 1
                scanned += 1
                continue
            if char in ")]}":
                if brackets and _BRACKET_PAIRS[brackets[-1]] == char:
                    brackets.pop()
                elif char == ")" and not brackets and not allow_unmatched_closers:
                    return False
                probe += 1
                scanned += 1
                continue
            if text[probe : probe + 7].lower() == "mailto:":
                return False
            if char == ":":
                if probe + 2 >= len(text):
                    return False if final else _NEED_MORE
                if text[probe + 1 : probe + 3] == "//":
                    return False
                probe += 1
                scanned += 1
                continue
            if char == "/":
                if probe + 1 >= len(text):
                    return True if final else _NEED_MORE
                return text[probe + 1] != "/"
            probe += 1
            scanned += 1
        if probe >= len(text) and not final:
            return _NEED_MORE
        return False

    @staticmethod
    def _malformed_long_continuation(
        text: str,
        index: int,
        final: bool,
    ) -> bool | _NeedMoreType:
        """Return whether a long unbroken token follows index (bounded check)."""
        segment = text[index + 1 : index + 1 + _MALFORMED_LOOKAHEAD_CHARS]
        if any(char.isspace() for char in segment):
            return False
        if len(segment) >= _MALFORMED_LOOKAHEAD_CHARS:
            return True
        return False if final else _NEED_MORE

    def _reset_malformed_scan(self) -> None:
        """Reset malformed-token scan state after exit or flush."""
        self._malformed_brackets.clear()
        self._malformed_bracket_context = False
        self._malformed_at_start = False

    def _consume_malformed_file_suffix(  # noqa: C901, PLR0911, PLR0912, PLR0915
        self,
        final: bool,
    ) -> bool:
        """Drop a malformed file:// suffix token until a normal delimiter."""
        text = self._pending
        index = 0
        length = len(text)
        while index < length:
            char = text[index]
            if char.isspace():
                self._pending = text[index:]
                self._malformed_file_mode = False
                self._reset_malformed_scan()
                return True
            if char in "([{":
                decision = self._malformed_pathlike_follows(text, index, final)
                if isinstance(decision, _NeedMoreType):
                    self._pending = text[index:]
                    return False
                long_continuation = False
                if self._malformed_bracket_context:
                    long_decision = self._malformed_long_continuation(
                        text,
                        index,
                        final,
                    )
                    if isinstance(long_decision, _NeedMoreType):
                        self._pending = text[index:]
                        return False
                    long_continuation = bool(long_decision)
                if decision or long_continuation:
                    self._malformed_brackets.append(char)
                    self._malformed_at_start = False
                    index += 1
                    continue
                self._pending = text[index:]
                self._malformed_file_mode = False
                self._reset_malformed_scan()
                return True
            if char in ")]}":
                if (
                    self._malformed_brackets
                    and _BRACKET_PAIRS[self._malformed_brackets[-1]] == char
                ):
                    self._malformed_brackets.pop()
                    self._malformed_at_start = False
                    index += 1
                    continue
                if char == "]" and index + 1 == length and not final:
                    self._pending = text[index:]
                    return False
                if char == "]" and index + 1 < length and text[index + 1] == "(":
                    self._pending = text[index:]
                    self._malformed_file_mode = False
                    self._reset_malformed_scan()
                    return True
                if self._malformed_bracket_context:
                    if self._malformed_at_start:
                        self._malformed_at_start = False
                        index += 1
                        continue
                    if char == ")":
                        decision = self._malformed_pathlike_follows(
                            text,
                            index,
                            final,
                        )
                        if isinstance(decision, _NeedMoreType):
                            self._pending = text[index:]
                            return False
                        long_decision = self._malformed_long_continuation(
                            text,
                            index,
                            final,
                        )
                        if isinstance(long_decision, _NeedMoreType):
                            self._pending = text[index:]
                            return False
                        if decision or long_decision:
                            self._malformed_at_start = False
                            index += 1
                            continue
                        self._pending = text[index:]
                        self._malformed_file_mode = False
                        self._reset_malformed_scan()
                        return True
                    self._malformed_at_start = False
                    index += 1
                    continue
                if char == ")":
                    self._pending = text[index:]
                    self._malformed_file_mode = False
                    self._reset_malformed_scan()
                    return True
                decision = self._malformed_pathlike_follows(text, index, final)
                if isinstance(decision, _NeedMoreType):
                    self._pending = text[index:]
                    return False
                if decision:
                    self._malformed_at_start = False
                    index += 1
                    continue
                self._pending = text[index:]
                self._malformed_file_mode = False
                self._reset_malformed_scan()
                return True
            if char == "." or not (_is_segment_char(char) or char == "/"):
                decision = self._malformed_pathlike_follows(text, index, final)
                if isinstance(decision, _NeedMoreType):
                    self._pending = text[index:]
                    return False
                long_continuation = False
                if self._malformed_bracket_context:
                    long_decision = self._malformed_long_continuation(
                        text,
                        index,
                        final,
                    )
                    if isinstance(long_decision, _NeedMoreType):
                        self._pending = text[index:]
                        return False
                    long_continuation = bool(long_decision)
                if decision or long_continuation:
                    self._malformed_at_start = False
                    index += 1
                    continue
                self._pending = text[index:]
                self._malformed_file_mode = False
                self._reset_malformed_scan()
                return True
            self._malformed_at_start = False
            index += 1
        self._pending = ""
        if final:
            self._malformed_file_mode = False
            self._reset_malformed_scan()
        return False

    def _emit_replacement(
        self,
        replacement: str,
        parts: list[str],
        *,
        continuation: bool = False,
    ) -> None:
        """Append one replacement and update the boundary state."""
        if (
            self._prev_char == "_"
            and self._last_delimiter_kind == "closing"
            and self._last_delimiter_char == "_"
            and (not replacement or replacement[0].isalnum())
        ):
            replacement = "./" + replacement
        old_continuation = self._path_continuation
        recent_before = self._recent
        parts.append(replacement)
        if continuation:
            if not old_continuation:
                self._path_continuation = True
                self._continuation_link_target = recent_before.endswith(
                    ("](", "](<"),
                )
                self._continuation_brackets = []
        else:
            self._clear_continuation()
        if replacement:
            self._prev_char = replacement[-1]
            self._prev_was_replacement_separator = replacement.endswith("/")
            self._recent = (recent_before + replacement)[-_RECENT_LIMIT:]
        else:
            self._prev_char = _BOUNDARY_SENTINEL
            self._prev_was_replacement_separator = continuation
            self._recent = ""
        self._last_delimiter_kind = None
        self._last_delimiter_char = None
        if self._start_file_followup:
            self._start_file_followup = False
            self._begin_file_followup()

    def _could_start_candidate(
        self,
        char: str,
        text: str,
        index: int,
        final: bool,
    ) -> bool:
        """Return whether a cheap content check permits matcher invocation."""
        if char == "/":
            return self._could_start_absolute_path(text, index, final)
        if char == ".":
            return self._could_start_literal_prefix(
                text,
                index,
                ".dsh-home",
                final,
            )
        return self._could_start_file_scheme(text, index, final)

    def _could_start_absolute_path(
        self,
        text: str,
        index: int,
        final: bool,
    ) -> bool:
        """Cheap prefix test for any known absolute root at ``index``."""
        probe = index
        while probe < len(text) and text[probe] == "/":
            probe += 1
        remaining = len(text) - probe
        if remaining == 0:
            return not final
        for name in self._absolute_name_candidates:
            if remaining >= len(name):
                if text.startswith(name, probe):
                    return True
            elif not final and name.startswith(text[probe:]):
                return True
        return False

    @staticmethod
    def _could_start_literal_prefix(
        text: str,
        index: int,
        candidate: str,
        final: bool,
    ) -> bool:
        """Cheap prefix test for a literal marker at ``index``."""
        remaining = len(text) - index
        if remaining >= len(candidate):
            return text.startswith(candidate, index)
        if final:
            return False
        return candidate.startswith(text[index:])

    @staticmethod
    def _could_start_file_scheme(text: str, index: int, final: bool) -> bool:
        """Case-insensitive cheap prefix test for the ``file://`` scheme."""
        candidate = "file://"
        remaining = len(text) - index
        if remaining >= len(candidate):
            return text[index : index + len(candidate)].lower() == candidate
        if final:
            return False
        return candidate.startswith(text[index:].lower())

    def _emphasis_boundary_allowed(self) -> bool:
        """Allow a path right after a real Markdown emphasis delimiter run."""
        return self._prev_char in ("_", "~") and self._last_delimiter_kind in (
            "opening",
            "closing",
        )

    def _slash_start_allowed(self) -> bool:  # noqa: PLR0911
        """Return whether a ``/`` may begin a new absolute-path token."""
        prev = self._prev_char
        if self._path_continuation and not self._prev_was_replacement_separator:
            return False
        if prev == _BOUNDARY_SENTINEL:
            return True
        if prev == "/":
            return self._prev_was_replacement_separator
        if prev in _POST_PATH_PUNCTUATION:
            return True
        if prev in _PATH_SEGMENT_CHARS:
            if self._path_continuation:
                return False
            return self._emphasis_boundary_allowed()
        return True

    def _dot_start_allowed(self) -> bool:
        """Return whether ``.dsh-home`` may start at this boundary."""
        prev = self._prev_char
        if prev == _BOUNDARY_SENTINEL:
            return True
        if prev in _PATH_SEGMENT_CHARS:
            return self._emphasis_boundary_allowed()
        return True

    def _file_start_allowed(self) -> bool:
        """Return whether a ``file://`` URL may start at this boundary."""
        prev = self._prev_char
        if self._path_continuation and not self._prev_was_replacement_separator:
            return False
        if prev == _BOUNDARY_SENTINEL:
            return True
        if prev == "/":
            return False
        if prev in _PATH_SEGMENT_CHARS:
            return self._emphasis_boundary_allowed()
        return True

    def _enter_segment_mode(self, text: str) -> bool:
        """Switch to bounded streaming state for long usernames/workspaces."""
        for root in self._sanitizer.workspaces_roots:
            prefix = f"{root}/"
            if text.startswith(prefix):
                self._pending = text[len(prefix) :]
                self._segment_mode = "workspaces"
                self._segment_seen = False
                self._path_continuation = False
                return True
        if not text.startswith(("/Users/", "/home/")):
            return False
        concrete_prefixes = (
            *self._sanitizer.workspace_prefixes,
            *self._sanitizer.data_roots,
            *self._sanitizer.server_roots,
        )
        if any(
            text.startswith(prefix) or prefix.startswith(text)
            for prefix in concrete_prefixes
        ):
            return False
        for prefix in ("/Users/", "/home/"):
            if text.startswith(prefix):
                self._pending = text[len(prefix) :]
                self._segment_mode = "home"
                self._segment_seen = False
                self._path_continuation = False
                return True
        return False

    def _process_segment(self, final: bool, parts: list[str]) -> bool:
        """Process one active streaming segment; False means wait for more."""
        if self._segment_mode == "home":
            return self._process_home_segment(final, parts)
        if self._segment_mode == "workspaces":
            return self._process_workspaces_segment(final, parts)
        return self._process_workspaces_after_slash(final, parts)

    def _process_home_segment(self, final: bool, parts: list[str]) -> bool:
        """Drop a home username segment and emit its relative replacement."""
        text = self._pending
        index = 0
        while (
            index < len(text)
            and text[index] != "/"
            and not _is_path_terminator(text[index])
        ):
            index += 1
        if index:
            self._segment_seen = True
            self._pending = text[index:]
        if not self._pending:
            if not final:
                return False
            if self._segment_seen:
                self._emit_replacement(HOME_PLACEHOLDER, parts)
            else:
                self._emit_replacement(
                    f"{HOME_PLACEHOLDER}/",
                    parts,
                    continuation=True,
                )
            self._segment_mode = None
            self._segment_seen = False
            return True
        char = self._pending[0]
        if char == "/":
            self._pending = self._pending[1:]
            self._emit_replacement(
                f"{HOME_PLACEHOLDER}/",
                parts,
                continuation=True,
            )
        elif self._segment_seen:
            self._emit_replacement(HOME_PLACEHOLDER, parts)
        else:
            self._emit_replacement(
                f"{HOME_PLACEHOLDER}/",
                parts,
                continuation=True,
            )
        self._segment_mode = None
        self._segment_seen = False
        return True

    def _process_workspaces_segment(self, final: bool, parts: list[str]) -> bool:
        """Drop another session's workspace segment to a relative remainder."""
        text = self._pending
        index = 0
        while index < len(text) and _is_segment_char(text[index]):
            index += 1
        if index:
            self._segment_seen = True
            self._pending = text[index:]
        if not self._pending:
            if not final:
                return False
            replacement = (
                WORKSPACE_ROOT_PLACEHOLDER
                if self._segment_seen
                else f"{WORKSPACES_ROOT_RELATIVE}/"
            )
            self._emit_replacement(replacement, parts)
            self._segment_mode = None
            self._segment_seen = False
            return True
        char = self._pending[0]
        if char == "/":
            if not self._segment_seen:
                self._emit_replacement(
                    f"{WORKSPACES_ROOT_RELATIVE}/",
                    parts,
                )
                self._segment_mode = None
                return True
            self._pending = self._pending[1:]
            self._segment_mode = "workspaces_after_slash"
            self._segment_seen = False
            return True
        replacement = (
            WORKSPACE_ROOT_PLACEHOLDER
            if self._segment_seen
            else f"{WORKSPACES_ROOT_RELATIVE}/"
        )
        self._emit_replacement(replacement, parts)
        self._segment_mode = None
        self._segment_seen = False
        return True

    def _process_workspaces_after_slash(self, final: bool, parts: list[str]) -> bool:
        """Resolve one trailing workspace slash after its session segment."""
        if not self._pending:
            if not final:
                return False
            self._emit_replacement("./", parts, continuation=True)
            self._segment_mode = None
            self._segment_seen = False
            return True
        char = self._pending[0]
        if _is_path_terminator(char):
            self._emit_replacement("./", parts, continuation=True)
        else:
            self._emit_replacement("", parts, continuation=True)
        self._segment_mode = None
        self._segment_seen = False
        return True

    def _consume_discard_prefix(self) -> int:
        """Drop forced-fallback segment chars up to the next separator."""
        for index, char in enumerate(self._pending):
            if char == "/":
                self._discard_segment = False
                return index + 1
            if _is_path_terminator(char):
                self._discard_segment = False
                return index
        return len(self._pending)

    def _forced_fallback(self, text: str) -> _Match | None:
        """Resolve an over-long unresolved segment without leaking it."""
        if text.startswith(("/Users/", "/home/")):
            return _Match(f"{HOME_PLACEHOLDER}/", len(text))
        for root in self._sanitizer.workspaces_roots:
            if text.startswith(f"{root}/"):
                return _Match(f"{WORKSPACES_ROOT_RELATIVE}/", len(text))
        if text[:7].lower() == "file://":
            self._malformed_file_mode = True
            self._malformed_brackets.clear()
            self._malformed_bracket_context = False
            self._malformed_at_start = True
            self._start_file_followup = True
            return _Match(INTERNAL_REDACTED, len("file://"))
        if text.startswith("/"):
            return _Match(INTERNAL_REDACTED, len(text))
        return None

    def _match_at_start(self, text: str, final: bool) -> _MatchResult:  # noqa: PLR0911
        """Try a candidate rewrite at the start of the pending text."""
        char = text[0]
        if char == "/":
            if self._slash_start_allowed() or self._continuation_known_root_allowed(
                text,
            ):
                return self._match_absolute(text, final)
            if text.startswith("//"):
                result = self._match_absolute(text[1:], final)
                if isinstance(result, _NeedMoreType):
                    return result
                if result is None:
                    return None
                placeholder = result.replacement.rstrip("/")
                omit_slash = self._file_followup_stage in (
                    "malformed_tail",
                    "token",
                ) and (
                    placeholder.startswith(HOME_PLACEHOLDER) or placeholder == "root"
                )
                prefix_slash = "" if omit_slash else "/"
                return _Match(
                    prefix_slash + result.replacement,
                    result.consumed + 1,
                    result.continuation,
                )
            if self._file_followup_root_allowed(text):
                return self._match_absolute(text, final)
            return None
        if char == "." and (
            self._dot_start_allowed() or self._file_followup_dot_allowed(text)
        ):
            return _match_dsh_home(text, final)
        if char in "fF" and self._file_start_allowed():
            return self._match_file_url(text, final)
        return None

    def _match_absolute(self, text: str, final: bool) -> _MatchResult:
        """Match a leading absolute path, normalizing repeated slashes."""
        leading = 0
        while leading < len(text) and text[leading] == "/":
            leading += 1
        if leading > 1:
            normalized = "/" + text[leading:]
            result = self._match_absolute_normalized(normalized, final)
            if isinstance(result, _NeedMoreType):
                return _NEED_MORE
            if result is None:
                return None
            return _Match(
                result.replacement,
                result.consumed + leading - 1,
                result.continuation,
            )
        return self._match_absolute_normalized(text, final)

    def _match_absolute_normalized(self, text: str, final: bool) -> _MatchResult:
        """Match a leading absolute path candidate against ordered rules."""
        matchers = (
            self._match_workspace_prefixes,
            _match_dot_dsh_absolute,
            self._match_workspaces_roots,
            self._match_data_roots,
            self._match_server_roots,
            _match_home_roots,
            _match_generic_roots,
        )
        for matcher in matchers:
            result = matcher(text, final)
            if isinstance(result, _NeedMoreType):
                return _NEED_MORE
            if result is not None:
                return result
        return None

    def _match_workspace_prefixes(
        self,
        text: str,
        final: bool,
    ) -> _MatchResult:
        """Match the session's own workspace path prefixes."""
        need_more = False
        for prefix in self._sanitizer.workspace_prefixes:
            if text.startswith(prefix):
                result = _workspace_prefix_result(text, len(prefix), final)
                if isinstance(result, _NeedMoreType):
                    return _NEED_MORE
                if result is not None:
                    return result
                continue
            if not final and prefix.startswith(text):
                need_more = True
        return _NEED_MORE if need_more else None

    def _match_workspaces_roots(
        self,
        text: str,
        final: bool,
    ) -> _MatchResult:
        """Match any session workspace under a known ``workspaces`` root."""
        need_more = False
        for root in self._sanitizer.workspaces_roots:
            if text.startswith(root):
                result = _workspaces_root_result(text, len(root), final)
                if isinstance(result, _NeedMoreType):
                    return _NEED_MORE
                if result is not None:
                    return result
                continue
            if not final and root.startswith(text):
                need_more = True
        return _NEED_MORE if need_more else None

    def _match_data_roots(self, text: str, final: bool) -> _MatchResult:
        """Match configured data-root absolute prefixes."""
        return _match_named_prefixes(
            self._sanitizer.data_roots,
            DATA_ROOT_RELATIVE,
            text,
            final,
        )

    def _match_server_roots(self, text: str, final: bool) -> _MatchResult:
        """Match configured server-root absolute prefixes."""
        return _match_named_prefixes(
            self._sanitizer.server_roots,
            SERVER_ROOT_RELATIVE,
            text,
            final,
        )

    def _match_file_url(  # noqa: PLR0911
        self,
        text: str,
        final: bool,
    ) -> _MatchResult:
        """Rewrite ``file://`` URLs so their host path cannot leak."""
        self._bare_file_scheme_followup = False
        self._file_followup_closer_punct = False
        scheme = "file://"
        if len(text) < len(scheme):
            if not final and scheme.startswith(text.lower()):
                return _NEED_MORE
            return None
        if text[: len(scheme)].lower() != scheme:
            return None
        inner_start = len(scheme)
        if inner_start >= len(text):
            if not final:
                return _NEED_MORE
            self._bare_file_scheme_followup = True
            return None
        if text[inner_start] == "/":
            result = self._match_file_path(text, inner_start, final)
            return self._finish_file_match(result, final)
        authority_end = self._scan_file_authority(text, inner_start, final)
        if isinstance(authority_end, _NeedMoreType):
            return _NEED_MORE
        if authority_end is None:
            self._bare_file_scheme_followup = True
            return None
        if (
            not self._malformed_file_mode
            and authority_end < len(text)
            and text[authority_end] == "/"
        ):
            result = self._match_file_path(text, authority_end, final)
            return self._finish_file_match(result, final)
        return self._finish_file_match(
            _Match(INTERNAL_REDACTED, authority_end),
            final,
        )

    def _finish_file_match(
        self,
        result: _MatchResult,
        final: bool,
    ) -> _MatchResult:
        """Keep long unresolved file:// matches identical in batch/stream."""
        if not isinstance(result, _Match):
            return result
        if not final and result.consumed >= MAX_STREAM_HOLDBACK:
            self._malformed_file_mode = True
            self._malformed_brackets.clear()
            self._malformed_bracket_context = False
            self._malformed_at_start = True
            self._start_file_followup = True
            self._file_followup_closer_punct = False
            return _Match(INTERNAL_REDACTED, len("file://"))
        if self._malformed_file_mode or self._file_followup_closer_punct:
            self._start_file_followup = True
        else:
            self._start_file_followup = False
            self._clear_file_followup()
        self._file_followup_closer_punct = False
        return result

    def _scan_file_authority(  # noqa: C901, PLR0911, PLR0912, PLR0915
        self,
        text: str,
        start: int,
        final: bool,
    ) -> int | _NeedMoreType | None:
        """Scan one file:// authority token (userinfo, host/IPv6, port)."""
        end = start
        bracket_depth = 0
        unbalanced_bracket = False
        while end < len(text):
            char = text[end]
            if char == "[":
                bracket_depth += 1
                end += 1
                continue
            if char == "]":
                if bracket_depth == 0:
                    break
                bracket_depth -= 1
                end += 1
                continue
            if _is_file_authority_char(char):
                end += 1
                continue
            break
        if end == len(text) and not final:
            return _NEED_MORE
        if bracket_depth > 0:
            unbalanced_bracket = True
        if end < len(text):
            char = text[end]
            if char == "/" and not unbalanced_bracket:
                return end
            if not char.isspace():
                malformed = True
                trimmed_empty = all(
                    authority_char in ".~:" for authority_char in text[start:end]
                )
                if end == start:
                    standalone = self._standalone_file_scheme_terminator(
                        text,
                        end,
                        final,
                    )
                    if isinstance(standalone, _NeedMoreType):
                        return _NEED_MORE
                    malformed = not standalone
                elif char in ")]}" and not unbalanced_bracket and not trimmed_empty:
                    closer = self._malformed_authority_closer_suffix(
                        text,
                        end,
                        final,
                    )
                    if isinstance(closer, _NeedMoreType):
                        return _NEED_MORE
                    malformed = bool(closer)
                    if not malformed and char in ")]}":
                        next_after = text[end + 1] if end + 1 < len(text) else ""
                        attached_closer = (
                            char in "]}"
                            and bool(next_after)
                            and not next_after.isspace()
                        )
                        if not (char == "]" and next_after == "(") and (
                            attached_closer or (char == ")" and next_after in "([{")
                        ):
                            self._file_followup_closer_punct = True
                if malformed:
                    self._malformed_file_mode = True
                    self._malformed_brackets.clear()
                    self._malformed_bracket_context = char in ")]}"
                    self._malformed_at_start = True
                    return end
        if unbalanced_bracket:
            self._malformed_file_mode = True
            self._malformed_brackets.clear()
            self._malformed_bracket_context = False
            self._malformed_at_start = True
            return end
        if end == start:
            return None
        while end > start and text[end - 1] in ".~:":
            end -= 1
        return end if end > start else None

    def _match_file_path(
        self,
        text: str,
        path_start: int,
        final: bool,
    ) -> _MatchResult:
        """Rewrite the absolute path portion of a ``file://`` URL."""
        inner = text[path_start:]
        result = self._match_absolute(inner, final)
        if isinstance(result, _NeedMoreType):
            return _NEED_MORE
        if result is not None:
            return _Match(
                result.replacement,
                path_start + result.consumed,
                result.continuation,
            )
        slash_count = 0
        while slash_count < len(inner) and inner[slash_count] == "/":
            slash_count += 1
        consumed = path_start + slash_count
        if consumed == len(text):
            if not final:
                return _NEED_MORE
            return _Match("./", consumed, True)
        return _Match("", consumed, True)


def _workspace_prefix_result(  # noqa: PLR0911
    text: str,
    prefix_length: int,
    final: bool,
) -> _MatchResult:
    """Rewrite a matched session workspace prefix and optional slash."""
    if prefix_length == len(text):
        if not final:
            return _NEED_MORE
        return _Match(WORKSPACE_ROOT_PLACEHOLDER, prefix_length)
    char = text[prefix_length]
    if char == "/":
        rest_start = prefix_length + 1
        if rest_start == len(text):
            if not final:
                return _NEED_MORE
            return _Match("./", rest_start, True)
        if _is_path_terminator(text[rest_start]):
            return _Match("./", rest_start, True)
        return _Match("", rest_start, True)
    if _is_segment_char(char):
        return None
    return _Match(WORKSPACE_ROOT_PLACEHOLDER, prefix_length)


def _workspaces_root_result(  # noqa: C901, PLR0911, PLR0912
    text: str,
    root_length: int,
    final: bool,
) -> _MatchResult:
    """Rewrite ``<workspaces-root>/<session-id>[/rest]`` to relative text."""
    if root_length == len(text):
        if not final:
            return _NEED_MORE
        return _Match(WORKSPACES_ROOT_RELATIVE, root_length)
    char = text[root_length]
    if char != "/":
        if _is_segment_char(char):
            return None
        return _Match(WORKSPACES_ROOT_RELATIVE, root_length)
    segment_start = root_length + 1
    if segment_start == len(text):
        if not final:
            return _NEED_MORE
        return _Match(f"{WORKSPACES_ROOT_RELATIVE}/", segment_start)
    index = segment_start
    while index < len(text) and _is_segment_char(text[index]):
        index += 1
    if index == len(text):
        if not final:
            return _NEED_MORE
        if index == segment_start:
            return _Match(f"{WORKSPACES_ROOT_RELATIVE}/", segment_start)
        return _Match(WORKSPACE_ROOT_PLACEHOLDER, index)
    if text[index] == "/":
        slash_end = index + 1
        if slash_end == len(text):
            if not final:
                return _NEED_MORE
            return _Match("./", slash_end, True)
        if _is_path_terminator(text[slash_end]):
            return _Match("./", slash_end, True)
        if index == segment_start:
            return _Match(f"{WORKSPACES_ROOT_RELATIVE}/", segment_start)
        return _Match("", slash_end, True)
    if index == segment_start:
        return _Match(f"{WORKSPACES_ROOT_RELATIVE}/", segment_start)
    return _Match(WORKSPACE_ROOT_PLACEHOLDER, index)


def _match_named_prefixes(
    prefixes: tuple[str, ...],
    placeholder: str,
    text: str,
    final: bool,
) -> _MatchResult:
    """Rewrite one concrete root prefix group to a relative placeholder."""
    need_more = False
    for prefix in prefixes:
        if text.startswith(prefix):
            result = _named_prefix_result(text, len(prefix), placeholder, final)
            if isinstance(result, _NeedMoreType):
                return _NEED_MORE
            if result is not None:
                return result
            continue
        if not final and prefix.startswith(text):
            need_more = True
    return _NEED_MORE if need_more else None


def _named_prefix_result(
    text: str,
    prefix_length: int,
    placeholder: str,
    final: bool,
) -> _MatchResult:
    """Return rewrite for one concrete root prefix match."""
    if prefix_length == len(text):
        if not final:
            return _NEED_MORE
        return _Match(placeholder, prefix_length)
    char = text[prefix_length]
    if char == "/":
        return _Match(f"{placeholder}/", prefix_length + 1, True)
    if _is_segment_char(char):
        return None
    return _Match(placeholder, prefix_length)


def _match_dot_dsh_absolute(text: str, final: bool) -> _MatchResult:
    """Redact an absolute ``/.dsh-home`` internal path."""
    prefix = "/.dsh-home"
    if not text.startswith(prefix):
        if not final and prefix.startswith(text):
            return _NEED_MORE
        return None
    after = len(prefix)
    if after == len(text):
        if not final:
            return _NEED_MORE
        return _Match(INTERNAL_REDACTED, after)
    if _is_segment_char(text[after]):
        return None
    return _Match(INTERNAL_REDACTED, after)


def _match_home_roots(text: str, final: bool) -> _MatchResult:
    """Rewrite ``/Users/<user>/...`` and ``/home/<user>/...`` to ``home/...``."""
    need_more = False
    for root in _HOME_ROOTS:
        if text.startswith(root):
            result = _home_root_result(text, len(root), final)
            if isinstance(result, _NeedMoreType):
                return _NEED_MORE
            if result is not None:
                return result
            continue
        if not final and root.startswith(text):
            need_more = True
    return _NEED_MORE if need_more else None


def _home_root_result(  # noqa: C901, PLR0911
    text: str,
    root_length: int,
    final: bool,
) -> _MatchResult:
    """Rewrite one matched home-root prefix, dropping the username segment."""
    if root_length == len(text):
        if not final:
            return _NEED_MORE
        return _Match(HOME_PLACEHOLDER, root_length)
    char = text[root_length]
    if char != "/":
        if _is_segment_char(char):
            return None
        return _Match(HOME_PLACEHOLDER, root_length)
    segment_start = root_length + 1
    if segment_start == len(text):
        if not final:
            return _NEED_MORE
        return _Match(f"{HOME_PLACEHOLDER}/", segment_start, True)
    index = segment_start
    while (
        index < len(text)
        and text[index] != "/"
        and not _is_path_terminator(text[index])
    ):
        index += 1
    if index == len(text):
        if not final:
            return _NEED_MORE
        if index == segment_start:
            return _Match(f"{HOME_PLACEHOLDER}/", segment_start, True)
        return _Match(HOME_PLACEHOLDER, index)
    if text[index] == "/":
        return _Match(f"{HOME_PLACEHOLDER}/", index + 1, True)
    if index == segment_start:
        return _Match(f"{HOME_PLACEHOLDER}/", segment_start, True)
    return _Match(HOME_PLACEHOLDER, index)


def _match_generic_roots(  # noqa: PLR0911
    text: str,
    final: bool,
) -> _MatchResult:
    """Rewrite generic POSIX host root paths as relative root-prefixed paths."""
    if len(text) < 2:
        if not final:
            return _NEED_MORE
        return None
    index = 1
    while (
        index < len(text)
        and text[index] != "/"
        and not _is_path_terminator(text[index])
    ):
        index += 1
    candidate = text[1:index]
    if index == len(text):
        if not final:
            if any(root.startswith(candidate) for root in _GENERIC_HOST_ROOTS):
                return _NEED_MORE
            return None
        if candidate in _GENERIC_HOST_ROOTS:
            return _Match(candidate, index)
        return None
    if candidate not in _GENERIC_HOST_ROOTS:
        return None
    if text[index] == "/":
        return _Match(f"{candidate}/", index + 1, True)
    return _Match(candidate, index)


def _match_dsh_home(text: str, final: bool) -> _MatchResult:
    """Redact a relative ``.dsh-home`` internal path segment."""
    marker = ".dsh-home"
    if not text.startswith(marker):
        if not final and marker.startswith(text):
            return _NEED_MORE
        return None
    after = len(marker)
    if after == len(text):
        if not final:
            return _NEED_MORE
        return _Match(INTERNAL_REDACTED, after)
    if _is_segment_char(text[after]):
        return None
    return _Match(INTERNAL_REDACTED, after)
