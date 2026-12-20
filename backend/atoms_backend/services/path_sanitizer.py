"""Sanitize absolute server/workspace paths from assistant chat messages.

The helpers in this module are pure and shared by the worker Harness child and
the backend API/coordinator. They rewrite known server/workspace/staging/data
roots, generic host filesystem roots, ``.dsh-home`` internals, and ``file://``
paths into relative or redacted text while preserving markdown links, images,
inline code, public URLs, app routes, and ordinary prose.
"""

import string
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
_BOUNDARY_SENTINEL = "\x00"

_PATH_SEGMENT_CHARS = frozenset(string.ascii_letters + string.digits + "._~%+-")
_SLASH_BLOCK_CHARS = _PATH_SEGMENT_CHARS | frozenset("/")
_POST_PATH_PUNCTUATION = frozenset(")]}")
_CONTINUATION_END_CHARS = frozenset(" \t\r\n\v\f\"'`<>,;!?|\\")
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
    return char.isascii() and (char.isalnum() or char in ".-_~%:@[]+")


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
        self._discard_segment = False
        self._segment_mode: str | None = None
        self._segment_seen = False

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
        self._path_continuation = False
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
            while index < length:
                char = text[index]
                if char in "/.f":
                    if index > literal_start:
                        self._emit_literal(text[literal_start:index], parts)
                        literal_start = index
                    if not self._candidate_allowed(char):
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
                        continue
                    self._emit_literal(char, parts)
                    index += 1
                    literal_start = index
                    continue
                index += 1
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
        self._prev_char = chunk[-1]
        self._prev_was_replacement_separator = False
        if len(chunk) >= _RECENT_LIMIT:
            self._recent = chunk[-_RECENT_LIMIT:]
        else:
            self._recent = (self._recent + chunk)[-_RECENT_LIMIT:]
        if self._path_continuation and any(
            char in _CONTINUATION_END_CHARS for char in chunk
        ):
            self._path_continuation = False

    def _emit_replacement(
        self,
        replacement: str,
        parts: list[str],
        *,
        continuation: bool = False,
    ) -> None:
        """Append one replacement and update the boundary state."""
        parts.append(replacement)
        self._path_continuation = continuation
        if replacement:
            self._prev_char = replacement[-1]
            self._prev_was_replacement_separator = replacement.endswith("/")
            self._recent = (self._recent + replacement)[-_RECENT_LIMIT:]
        else:
            self._prev_char = _BOUNDARY_SENTINEL
            self._prev_was_replacement_separator = continuation
            self._recent = ""

    def _candidate_allowed(self, char: str) -> bool:
        """Return whether a potential rewrite starter is allowed here."""
        if char == "/":
            return self._slash_start_allowed()
        if char == ".":
            return self._dot_start_allowed()
        return self._file_start_allowed()

    def _emphasis_boundary_allowed(self) -> bool:
        """Allow a path right after a Markdown emphasis ``_``/``~`` delimiter."""
        last = self._prev_char
        if last not in ("_", "~"):
            return False
        recent = self._recent
        if not recent:
            return True
        index = len(recent) - 1
        while index >= 0 and recent[index] == last:
            index -= 1
        if index < 0:
            return True
        before = recent[index]
        return before not in _PATH_SEGMENT_CHARS and before != "/"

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
            if self._path_continuation:
                return False
            before = self._recent[-2] if len(self._recent) >= 2 else _BOUNDARY_SENTINEL
            return before not in _PATH_SEGMENT_CHARS and before != "/"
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
        if text.startswith("file://"):
            return _Match(INTERNAL_REDACTED, len(text))
        if text.startswith("/"):
            return _Match(INTERNAL_REDACTED, len(text))
        return None

    def _match_at_start(self, text: str, final: bool) -> _MatchResult:
        """Try a candidate rewrite at the start of the pending text."""
        char = text[0]
        if char == "/" and self._slash_start_allowed():
            return self._match_absolute(text, final)
        if char == "." and self._dot_start_allowed():
            return _match_dsh_home(text, final)
        if char == "f" and self._file_start_allowed():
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

    def _match_file_url(  # noqa: C901, PLR0911
        self,
        text: str,
        final: bool,
    ) -> _MatchResult:
        """Rewrite ``file://`` URLs so their host path cannot leak."""
        scheme = "file://"
        if len(text) < len(scheme):
            if not final and scheme.startswith(text):
                return _NEED_MORE
            return None
        if not text.startswith(scheme):
            return None
        inner_start = len(scheme)
        if inner_start >= len(text):
            if not final:
                return _NEED_MORE
            return None
        if text[inner_start] == "/":
            return self._match_file_path(text, inner_start, final)
        if not _is_file_authority_char(text[inner_start]):
            return None
        authority_end = inner_start
        while authority_end < len(text) and _is_file_authority_char(
            text[authority_end],
        ):
            authority_end += 1
        if authority_end == len(text):
            if not final:
                return _NEED_MORE
            return _Match(INTERNAL_REDACTED, authority_end)
        if text[authority_end] == "/":
            return self._match_file_path(text, authority_end, final)
        return _Match(INTERNAL_REDACTED, authority_end)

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
