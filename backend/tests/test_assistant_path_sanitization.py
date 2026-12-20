"""Issue #29: assistant chat message server path sanitization tests."""

import asyncio
import json
import re
import time
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from atoms_backend.db.models.session_model import Message, MessageRole
from atoms_backend.services.path_sanitizer import (
    MAX_STREAM_HOLDBACK,
    AssistantPathSanitizer,
    StreamingAssistantPathSanitizer,
)
from atoms_backend.settings import settings
from atoms_backend.time_utils import utc_now
from atoms_backend.worker.harness_child import (
    HarnessActivityMapper,
    result_from_run,
)
from atoms_backend.worker.isolation import build_harness_prompt
from tests.auth_helpers import authenticated_test_client
from tests.ws_helpers import (
    create_ws_session,
    get_messages,
    get_session,
    make_ws_app,
    prepare_test_database,
    recv_status,
)

SESSION_ID = "11111111-1111-4111-8111-111111111111"
OTHER_SESSION_ID = "22222222-2222-4222-8222-222222222222"
WORKSPACE = f"/opt/atoms-demo/data/workspaces/{SESSION_ID}"


def _sanitizer() -> AssistantPathSanitizer:
    return AssistantPathSanitizer.for_workspace(
        workspace_path=WORKSPACE,
        session_id=SESSION_ID,
        data_dir="/opt/atoms-demo/data",
    )


_HOST_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9.%+\-])/"
    r"(?:opt|Users|home|root|tmp|var|srv|mnt|private|etc)"
    r"(?![A-Za-z0-9.%+-])",
)


_STREAM_PIECE_LEAK_RE = re.compile(
    r"(?<![A-Za-z0-9.%+-])/(?:opt/atoms-demo|Users/|etc/)|\.dsh-home",
)


def _assert_no_host_paths(text: str, *, workspace: Path | None = None) -> None:
    assert _HOST_PATH_RE.search(text) is None, text
    assert "/opt/atoms-demo" not in text, text
    assert "/Users/" not in text, text
    assert ".dsh-home" not in text, text
    assert WORKSPACE not in text, text
    if workspace is not None:
        assert str(workspace) not in text


def _assert_stream_piece_safe(
    text: str,
    *,
    workspace: Path | None = None,
) -> None:
    """Check one delta piece without flagging relative path continuation."""
    assert _STREAM_PIECE_LEAK_RE.search(text) is None, text
    assert "/opt/atoms-demo" not in text, text
    assert "/Users/" not in text, text
    assert WORKSPACE not in text, text
    if workspace is not None:
        assert str(workspace) not in text


def test_sanitizer_rewrites_workspace_paths_in_markdown_and_code() -> None:
    """Workspace paths become relative in plain text, links, images, code."""
    sanitizer = _sanitizer()
    source = (
        f"Created [App.jsx]({WORKSPACE}/app/src/App.jsx) and updated "
        f"`{WORKSPACE}/requirements.md`; preview {WORKSPACE}/app/ and root "
        f"[workspace]({WORKSPACE}/). "
        f'![logo]({WORKSPACE}/app/public/logo.png "Logo") '
        f"[spaces](<{WORKSPACE}/app/src/My File.jsx>) "
        f"[encoded]({WORKSPACE}/app/src/My%20File.jsx)."
    )
    cleaned = sanitizer.sanitize(source)
    _assert_no_host_paths(cleaned)
    assert "Created [App.jsx](app/src/App.jsx)" in cleaned
    assert "`requirements.md`" in cleaned
    assert "preview app/" in cleaned
    assert "[workspace](./)" in cleaned
    assert '![logo](app/public/logo.png "Logo")' in cleaned
    assert "[spaces](<app/src/My File.jsx>)" in cleaned
    assert "[encoded](app/src/My%20File.jsx)" in cleaned


def test_sanitizer_rewrites_other_workspaces_data_and_server_roots() -> None:
    """Other sessions, staging/published/data, and server paths are relative."""
    sanitizer = _sanitizer()
    source = (
        f"Other /opt/atoms-demo/data/workspaces/{OTHER_SESSION_ID}/app/src/App.jsx "
        f"exact /opt/atoms-demo/data/workspaces/{OTHER_SESSION_ID}. "
        f"Staging /opt/atoms-demo/data/staging/{SESSION_ID}/index.html "
        f"published /opt/atoms-demo/data/published/{SESSION_ID}/app.js "
        f"storage /opt/atoms-demo/data/session-storage/{SESSION_ID}/submissions.jsonl "
        "backup /opt/atoms-demo/data/backups/session.json. "
        "Server /opt/atoms-demo/.env /opt/atoms-demo/backend/app.py "
        "/opt/atoms-demo /opt/atoms-demo-other/x."
    )
    cleaned = sanitizer.sanitize(source)
    _assert_no_host_paths(cleaned)
    assert "Other app/src/App.jsx" in cleaned
    assert "exact ." in cleaned
    assert f"Staging data/staging/{SESSION_ID}/index.html" in cleaned
    assert f"published data/published/{SESSION_ID}/app.js" in cleaned
    assert f"storage data/session-storage/{SESSION_ID}/submissions.jsonl" in cleaned
    assert "backup data/backups/session.json" in cleaned
    assert "Server server/.env server/backend/app.py server" in cleaned
    assert "opt/atoms-demo-other/x" in cleaned


def test_sanitizer_rewrites_host_paths_and_dsh_home_internals() -> None:
    """Host homes/server roots and .dsh-home internals never expose host paths."""
    sanitizer = _sanitizer()
    source = (
        "Hosts /Users/alice/project/App.jsx /home/bob/work/index.js "
        "/root/secret.txt /tmp/foo/bar /var/log/app.log /srv/data/model "
        "/mnt/training/run.json /private/var/folders/x "
        "/workspace/app/src/App.jsx. "
        f"Internal {WORKSPACE}/.dsh-home/tmp/spill.txt "
        ".dsh-home/sessions/project/session.json /.dsh-home/x."
    )
    cleaned = sanitizer.sanitize(source)
    _assert_no_host_paths(cleaned)
    assert "alice" not in cleaned
    assert "bob" not in cleaned
    assert "home/project/App.jsx" in cleaned
    assert "home/work/index.js" in cleaned
    assert "root/secret.txt" in cleaned
    assert "tmp/foo/bar" in cleaned
    assert "var/log/app.log" in cleaned
    assert "srv/data/model" in cleaned
    assert "mnt/training/run.json" in cleaned
    assert "private/var/folders/x" in cleaned
    assert "workspace/app/src/App.jsx" in cleaned
    assert "Internal redacted/tmp/spill.txt" in cleaned
    assert "redacted/sessions/project/session.json" in cleaned
    assert "redacted/x." in cleaned


def test_sanitizer_handles_workspace_symlinks_and_nonstandard_roots(
    tmp_path: Path,
) -> None:
    """Symlinked workspaces and custom workspace roots still become relative."""
    real = tmp_path / "real-workspace"
    real.mkdir()
    link = tmp_path / "linked-workspace"
    link.symlink_to(real, target_is_directory=True)
    sanitizer = AssistantPathSanitizer.for_workspace(workspace_path=link)
    for path in (link, real):
        cleaned = sanitizer.sanitize(f"[x]({path}/app/src/App.jsx)")
        assert cleaned == "[x](app/src/App.jsx)"

    custom = AssistantPathSanitizer.for_workspace(
        workspace_path=Path("/srv/custom/ws-1"),
    )
    assert custom.sanitize("/srv/custom/ws-1/app/x.js") == "app/x.js"
    assert "/srv/" not in custom.sanitize("/srv/custom/ws-1/app/x.js")


def test_sanitizer_preserves_public_urls_routes_relative_paths_and_prose() -> None:
    """Legitimate URLs, app routes, relative paths, markdown, and prose stay."""
    sanitizer = _sanitizer()
    source = (
        f"Keep https://aether.treezh.com/p/{SESSION_ID}/ and "
        f"http://localhost:5173/p/{SESSION_ID}/ and "
        f"https://example.com/opt/atoms-demo/docs and "
        f"/p/{SESSION_ID}/ /api/sessions/{SESSION_ID}/messages "
        "/api/public/sessions/x/data/submissions /assets/index-abc.js "
        "app/src/App.jsx requirements.md ./src/App.jsx ../parent.js "
        "src/lib/atomsData.js [relative](app/src/App.jsx) "
        '![img](app/public/logo.png "Title") [mail](mailto:hi@example.com) '
        "**bold** _em_ `relative/code.js` &lt;tag&gt; 3.14 1/2 and/or "
        f"<span>{WORKSPACE}/x</span>."
    )
    public_part = source.split(f"<span>{WORKSPACE}/x</span>", 1)[0]
    assert sanitizer.sanitize(public_part) == public_part
    cleaned = sanitizer.sanitize(source)
    assert "<span>x</span>" in cleaned
    _assert_no_host_paths(
        cleaned.replace("https://example.com/opt/atoms-demo/docs", ""),
    )


def test_sanitizer_preserves_markdown_trailing_punctuation_and_titles() -> None:
    """Markdown destinations/titles and trailing punctuation stay intact."""
    sanitizer = _sanitizer()
    source = (
        f"See [App.jsx]({WORKSPACE}/app/src/App.jsx). "
        f'Read "{WORKSPACE}/requirements.md", then '
        f'[guide]({WORKSPACE}/app/README.md "Title") '
        f"({WORKSPACE}/app/src/App.jsx)!"
    )
    cleaned = sanitizer.sanitize(source)
    _assert_no_host_paths(cleaned)
    assert "See [App.jsx](app/src/App.jsx)." in cleaned
    assert 'Read "requirements.md", then' in cleaned
    assert '[guide](app/README.md "Title")' in cleaned
    assert "(app/src/App.jsx)!" in cleaned


def test_sanitizer_rewrites_file_urls_without_html_changes() -> None:
    """file:// URLs are rewritten to relative paths; HTML tags stay as text."""
    sanitizer = _sanitizer()
    source = (
        f"[z](file://{WORKSPACE}/app/src/App.jsx) "
        "[q](file:///etc/hosts) [u](file:///custom/path) "
        f"[h](file://localhost{WORKSPACE}/app/src/App.jsx) "
        "[a](file://server/Users/alice/secret.txt) "
        "<script>var p = '/opt/atoms-demo/data/workspaces/"
        f"{SESSION_ID}/app/x.js';</script>"
    )
    cleaned = sanitizer.sanitize(source)
    _assert_no_host_paths(cleaned)
    assert "[z](app/src/App.jsx)" in cleaned
    assert "[q](etc/hosts)" in cleaned
    assert "[u](custom/path)" in cleaned
    assert "[h](app/src/App.jsx)" in cleaned
    assert "[a](home/secret.txt)" in cleaned
    assert "<script>" in cleaned
    assert "</script>" in cleaned
    assert "app/x.js" in cleaned


def test_sanitizer_is_idempotent_for_all_path_forms() -> None:
    """Re-sanitizing already sanitized assistant text is a no-op."""
    sanitizer = _sanitizer()
    source = (
        f"[App.jsx]({WORKSPACE}/app/src/App.jsx) /Users/alice/x "
        "/home/bob/y /opt/atoms-demo/data/staging/x /opt/atoms-demo/backend/a.py "
        f"{WORKSPACE}/.dsh-home/tmp/x .dsh-home/y "
        f"https://aether.treezh.com/p/{SESSION_ID}/ /api/x app/src/App.jsx"
    )
    once = sanitizer.sanitize(source)
    assert sanitizer.sanitize(once) == once
    _assert_no_host_paths(once)


def _rich_text() -> str:
    return (
        f"Read [App.jsx]({WORKSPACE}/app/src/App.jsx) and "
        f"`{WORKSPACE}/requirements.md`; see "
        f'![logo]({WORKSPACE}/app/public/logo.png "Logo") and '
        f"{WORKSPACE}/app/.dsh-home/tmp/x. "
        "Hosts /Users/alice/work/app.jsx /home/bob/x /tmp/foo/bar. "
        f"Keep https://aether.treezh.com/p/{SESSION_ID}/ /p/{SESSION_ID}/ "
        "/api/health /assets/app.js app/src/App.jsx requirements.md "
        "[relative](app/src/App.jsx)."
    )


def _assert_split_stream(
    sanitizer: AssistantPathSanitizer,
    text: str,
    chunks: list[str],
    *,
    check_pieces: bool = True,
    check_joined: bool = True,
) -> None:
    stream = StreamingAssistantPathSanitizer(sanitizer)
    emitted = [stream.feed(chunk) for chunk in chunks]
    emitted.append(stream.flush())
    joined = "".join(emitted)
    assert joined == sanitizer.sanitize(text)
    if check_pieces:
        for piece in emitted:
            _assert_stream_piece_safe(piece)
    if check_joined:
        _assert_no_host_paths(joined)


def test_streaming_sanitizer_matches_batch_across_all_split_boundaries() -> None:
    """Paths split at every possible boundary never leak and match batch."""
    sanitizer = _sanitizer()
    text = _rich_text()
    batch = sanitizer.sanitize(text)
    for split in range(len(text) + 1):
        _assert_split_stream(sanitizer, text, [text[:split], text[split:]])
    for size in (1, 2, 3, 5, 7, 13):
        chunks = [text[i : i + size] for i in range(0, len(text), size)]
        _assert_split_stream(sanitizer, text, chunks)
    _assert_no_host_paths(batch)


def test_streaming_sanitizer_char_by_char_unicode_and_holdback_bound() -> None:
    """Unicode char-by-char streaming matches batch with bounded holdback."""
    sanitizer = _sanitizer()
    text = "日本語 🚀 café " + _rich_text() + f" [ファイル]({WORKSPACE}/app/src/é.jsx)"
    stream = StreamingAssistantPathSanitizer(sanitizer)
    emitted: list[str] = []
    for char in text:
        emitted.append(stream.feed(char))
        assert stream.buffered_length <= MAX_STREAM_HOLDBACK
    emitted.append(stream.flush())
    assert "".join(emitted) == sanitizer.sanitize(text)
    for piece in emitted:
        _assert_stream_piece_safe(piece)


def test_streaming_partial_paths_flush_safely_for_any_prefix() -> None:
    """Every prefix can be flushed on cancel/error without exposing host paths."""
    sanitizer = _sanitizer()
    text = _rich_text()
    for end in range(1, len(text) + 1):
        truncated = text[:end]
        flushed = sanitizer.sanitize(truncated)
        _assert_no_host_paths(flushed)

    stream = StreamingAssistantPathSanitizer(sanitizer)
    emitted = [
        stream.feed("look [App.jsx](/opt/atoms-dem"),
        stream.feed("o/data/workspaces/" + SESSION_ID[:8]),
        stream.feed(SESSION_ID[8:] + "/app/src/App.jsx)"),
    ]
    emitted.append(stream.flush())
    assert "".join(emitted[:2]) == "look [App.jsx]("
    assert "/opt" not in "".join(emitted[:2])
    assert "".join(emitted) == "look [App.jsx](app/src/App.jsx)"
    _assert_no_host_paths("".join(emitted))


def test_file_url_authority_preserves_surrounding_text_and_markdown() -> None:
    """file:// authority scanning stops at delimiters and preserves the rest."""
    sanitizer = _sanitizer()
    cases = {
        "See [x](file://localhost) for details.": "See [x](redacted) for details.",
        "Open `file://` URLs, then read /tmp/foo.": (
            "Open `file://` URLs, then read tmp/foo."
        ),
        "See file://example for details": "See redacted for details",
        "Open file://localhost). Then check /tmp/foo now.": (
            "Open redacted). Then check tmp/foo now."
        ),
        f"See [x](file://localhost{WORKSPACE}/app/x) now.": ("See [x](app/x) now."),
        "Check file://[::1]/opt/atoms-demo/x.": "Check server/x.",
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected
        for split in range(len(source) + 1):
            stream = StreamingAssistantPathSanitizer(sanitizer)
            pieces = [
                stream.feed(source[:split]),
                stream.feed(source[split:]),
                stream.flush(),
            ]
            assert "".join(pieces) == expected
            for piece in pieces:
                _assert_stream_piece_safe(piece)
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        emitted = [char_stream.feed(char) for char in source]
        emitted.append(char_stream.flush())
        assert "".join(emitted) == expected
        for piece in emitted:
            _assert_stream_piece_safe(piece)


def test_streaming_workspace_segment_handles_unicode_and_markdown_adjacency() -> None:
    """Streaming workspace segment mode matches batch at non-segment boundaries."""
    sanitizer = _sanitizer()
    cases = {
        f"工作区 {WORKSPACE}中的文件已更新": "工作区 .中的文件已更新",
        f"路径 {WORKSPACE}\uff0c文件已更新\u3002": "路径 .\uff0c文件已更新\u3002",
        f"See **{WORKSPACE}** now": "See **.** now",
        f"**{WORKSPACE}**/Users/alice/file": "**.**home/file",
        f"**{WORKSPACE}**/opt/atoms-demo/x": "**.**server/x",
        f"**{WORKSPACE}**#tag @user & more = $5 ^2": ("**.**#tag @user & more = $5 ^2"),
    }
    for marker in "*#@&=$^é中\uff0c\u3002":
        source = f"prefix {WORKSPACE}{marker}tail suffix"
        cases[source] = f"prefix .{marker}tail suffix"
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected
        for split in range(len(source) + 1):
            _assert_split_stream(sanitizer, source, [source[:split], source[split:]])
        for size in (2, 3, 5, 7):
            chunks = [source[i : i + size] for i in range(0, len(source), size)]
            _assert_split_stream(sanitizer, source, chunks)
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected
        for piece in pieces:
            _assert_stream_piece_safe(piece)


def test_repeated_slashes_and_markdown_emphasis_are_sanitized() -> None:
    """Repeated slashes and emphasis delimiters cannot bypass path rewriting."""
    sanitizer = _sanitizer()
    assert _HOST_PATH_RE.search("tmp//opt/atoms-demo/x") is not None
    assert _HOST_PATH_RE.search("__/opt/atoms-demo/x__") is not None
    cases = {
        "//opt/atoms-demo/x": "server/x",
        "/opt/atoms-demo//opt/atoms-demo/x": "server/server/x",
        "/tmp//opt/atoms-demo/x": "tmp/server/x",  # noqa: S108
        "/Users/alice//opt/atoms-demo/x": "home/server/x",
        f"//{WORKSPACE}/app/x": "app/x",
        f"__{WORKSPACE}/app/x__": "__app/x__",
        f"~~{WORKSPACE}/app/x~~": "~~app/x~~",
        f"~~/opt/atoms-demo/data/workspaces/{OTHER_SESSION_ID}/app/x~~": ("~~app/x~~"),
        "___/tmp/foo___ and ~~/Users/alice/file~~": ("___tmp/foo___ and ~~home/file~~"),
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected
        _assert_no_host_paths(cleaned)
        for split in range(len(source) + 1):
            _assert_split_stream(sanitizer, source, [source[:split], source[split:]])
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected
        for piece in pieces:
            _assert_stream_piece_safe(piece)


def test_path_continuation_after_closing_punctuation_is_preserved() -> None:
    """Parentheses/brackets/braces inside a rewritten path stay in one token."""
    sanitizer = _sanitizer()
    cases = {
        f"{WORKSPACE}/app/(group)/app/page.jsx": "app/(group)/app/page.jsx",
        f"{WORKSPACE}/app/[group]/app/page.jsx": "app/[group]/app/page.jsx",
        f"{WORKSPACE}/app/{{group}}/app/page.jsx": "app/{group}/app/page.jsx",
        "/Users/bob/project_(v2)/home/index": "home/project_(v2)/home/index",
        "/Users/bob/project_[v2]/home/index": "home/project_[v2]/home/index",
        f"[x]({WORKSPACE}/foo)/tmp/bar": "[x](foo)/tmp/bar",
        "/tmp/foo/(group)/app/page.jsx": (  # noqa: S108
            "tmp/foo/(group)/app/page.jsx"
        ),
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected
        for split in range(len(source) + 1):
            _assert_split_stream(
                sanitizer,
                source,
                [source[:split], source[split:]],
                check_pieces=False,
                check_joined=False,
            )
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        joined = "".join(pieces)
        assert joined == expected
        for forbidden in (WORKSPACE, "/opt/atoms-demo", "/Users/"):
            assert forbidden not in joined
        for piece in pieces:
            assert WORKSPACE not in piece
            assert "/Users/" not in piece
            assert "/opt/atoms-demo" not in piece


def test_long_stream_sanitization_is_linear_and_bounded() -> None:
    """Large prose deltas sanitize quickly with bounded holdback state."""
    sanitizer = _sanitizer()
    long_text = "a" * 1_000_000
    start = time.perf_counter()
    cleaned = sanitizer.sanitize(long_text)
    batch_elapsed = time.perf_counter() - start
    assert cleaned == long_text
    assert batch_elapsed < 2.0

    stream = StreamingAssistantPathSanitizer(sanitizer)
    start = time.perf_counter()
    emitted = stream.feed(long_text) + stream.flush()
    stream_elapsed = time.perf_counter() - start
    assert emitted == long_text
    assert stream_elapsed < 2.0

    candidate_heavy = ("foo bar foo. " * 170_000)[:2_000_000]
    start = time.perf_counter()
    candidate_cleaned = sanitizer.sanitize(candidate_heavy)
    candidate_elapsed = time.perf_counter() - start
    assert candidate_cleaned == candidate_heavy
    assert candidate_elapsed < 2.0
    candidate_stream = StreamingAssistantPathSanitizer(sanitizer)
    start = time.perf_counter()
    streamed_candidates = candidate_stream.feed(candidate_heavy)
    streamed_candidates += candidate_stream.flush()
    stream_candidate_elapsed = time.perf_counter() - start
    assert streamed_candidates == candidate_heavy
    assert stream_candidate_elapsed < 2.0


def test_streaming_sanitizer_forced_long_segment_fallback_is_bounded_and_safe() -> None:
    """Absurdly long unresolved path segments fall back safely within bounds."""
    sanitizer = _sanitizer()
    stream = StreamingAssistantPathSanitizer(sanitizer)
    emitted: list[str] = []
    for _ in range(2000):
        emitted.append(stream.feed("a"))
        assert stream.buffered_length <= MAX_STREAM_HOLDBACK
    emitted.append(stream.feed("/app/x"))
    emitted.append(stream.flush())
    output = "".join(emitted)
    _assert_no_host_paths(output)

    home_stream = StreamingAssistantPathSanitizer(sanitizer)
    home_output = home_stream.feed("/Users/" + ("a" * 5000))
    assert home_stream.buffered_length <= MAX_STREAM_HOLDBACK
    home_output += home_stream.feed("/app/x") + home_stream.flush()
    assert "a" * 32 not in home_output
    assert home_output == "home/app/x"

    slash_stream = StreamingAssistantPathSanitizer(sanitizer)
    slash_output = slash_stream.feed("a" + ("/" * 3000))
    assert slash_stream.buffered_length <= MAX_STREAM_HOLDBACK
    slash_output += slash_stream.feed("/opt/atoms-demo/x") + slash_stream.flush()
    assert "/opt/atoms-demo" not in slash_output
    assert _HOST_PATH_RE.search(slash_output) is None, slash_output


def test_harness_mapper_and_result_sanitize_assistant_text() -> None:
    """Worker mapper deltas and completed final text sanitize host paths."""
    workspace = Path("/opt/atoms-demo/data/workspaces/sess-1")
    mapper = HarnessActivityMapper(
        workspace_path=workspace,
        session_id="sess-1",
    )
    chunks = [
        f"See [App.jsx]({workspace}/app/",
        "src/App.jsx) and /opt/atoms-demo/data/workspaces/sess-1/requirements.md",
    ]
    stream = [
        {"type": "text-chunks", "index": 0, "texts": chunks},
    ]
    payload = {
        "event": {
            "type": "assistant/message",
            "data": {"step": 1, "stream": stream},
        },
    }
    lines = mapper.lines_for("session.event", payload)
    lines.extend(mapper.flush_deltas())
    rendered = "".join(str(line["text"]) for line in lines if line["type"] == "delta")
    assert "[App.jsx](app/src/App.jsx)" in rendered
    assert "requirements.md" in rendered
    _assert_no_host_paths(rendered)
    assert all(
        line["type"] == "delta" and "/opt/" not in str(line["text"]) for line in lines
    )

    sanitizer = AssistantPathSanitizer.for_workspace(
        workspace_path=workspace,
        session_id="sess-1",
        data_dir="/opt/atoms-demo/data",
    )
    result = result_from_run(
        f"Done [App.jsx]({workspace}/app/src/App.jsx) "
        "/opt/atoms-demo/data/staging/x/preview.html",
        "completed",
        [],
        assistant_path_sanitizer=sanitizer,
    )
    assert result["outcome"] == "completed"
    final_text = str(result["final_text"])
    assert final_text == ("Done [App.jsx](app/src/App.jsx) data/staging/x/preview.html")
    _assert_no_host_paths(final_text)


def test_harness_mapper_streamed_workspace_unicode_chunks_match_final() -> None:
    """Production mapper chunks with adjacent unicode/file URLs match final."""
    workspace = Path(WORKSPACE)
    session_id = SESSION_ID
    mapper = HarnessActivityMapper(
        workspace_path=workspace,
        session_id=session_id,
    )
    chunks = [WORKSPACE[:40], WORKSPACE[40:] + "中的文件已更新"]
    payload = {
        "event": {
            "type": "assistant/message",
            "data": {
                "step": 1,
                "stream": [{"type": "text-chunks", "index": 0, "texts": chunks}],
            },
        },
    }
    lines = mapper.lines_for("session.event", payload)
    lines.extend(mapper.flush_deltas())
    streamed = "".join(str(line["text"]) for line in lines if line["type"] == "delta")
    assert streamed == ".中的文件已更新"
    final = result_from_run(
        "".join(chunks),
        "completed",
        [],
        assistant_path_sanitizer=mapper.assistant_sanitizer,
    )
    assert streamed == final["final_text"]
    for line in lines:
        _assert_no_host_paths(str(line.get("text", "")))

    mapper2 = HarnessActivityMapper(
        workspace_path=workspace,
        session_id=session_id,
    )
    chunks2 = [WORKSPACE[:40], WORKSPACE[40:] + "éfile", ":///opt/atoms-demo/x"]
    payload2 = {
        "event": {
            "type": "assistant/message",
            "data": {
                "step": 1,
                "stream": [{"type": "text-chunks", "index": 0, "texts": chunks2}],
            },
        },
    }
    lines2 = mapper2.lines_for("session.event", payload2)
    lines2.extend(mapper2.flush_deltas())
    streamed2 = "".join(str(line["text"]) for line in lines2 if line["type"] == "delta")
    final2 = result_from_run(
        "".join(chunks2),
        "completed",
        [],
        assistant_path_sanitizer=mapper2.assistant_sanitizer,
    )
    assert streamed2 == final2["final_text"] == ".éserver/x"
    for line in lines2:
        _assert_no_host_paths(str(line.get("text", "")))


def test_nested_repeated_slashes_after_rewritten_tokens_are_sanitized() -> None:
    """Nested // or /// before known roots cannot leak host paths."""
    sanitizer = _sanitizer()
    cases = {
        "/tmp/foo//opt/atoms-demo/x": "tmp/foo/server/x",  # noqa: S108
        "/Users/alice/foo//opt/atoms-demo/x": "home/foo/server/x",
        "/opt/atoms-demo/foo//Users/alice/x": "server/foo/home/x",
        f"/tmp/foo///{WORKSPACE}/app/x": (  # noqa: S108
            "tmp/foo/app/x"
        ),
        "prefix//opt/atoms-demo/x": "prefix/server/x",
        "prefix//Users/alice/x": "prefix/home/x",
        "prefix//home/bob/x": "prefix/home/x",
        "prefix//root/secret": "prefix/root/secret",
        f"/p/{SESSION_ID}//opt/atoms-demo/x": f"/p/{SESSION_ID}/server/x",
        "file://host/tmp/foo//opt/atoms-demo/x": "tmp/foo/server/x",
        "https://example.com//path": "https://example.com//path",
        "foo//bar": "foo//bar",
        "//cdn.example.com/opt/x": "//cdn.example.com/opt/x",
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected
        if expected != source:
            _assert_no_host_paths(cleaned)
        changed = expected != source
        for split in range(len(source) + 1):
            _assert_split_stream(
                sanitizer,
                source,
                [source[:split], source[split:]],
                check_pieces=changed,
                check_joined=not changed,
            )
        for size in (2, 3, 5, 7):
            chunks = [source[i : i + size] for i in range(0, len(source), size)]
            _assert_split_stream(
                sanitizer,
                source,
                chunks,
                check_pieces=changed,
                check_joined=not changed,
            )
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected
        if expected != source:
            for piece in pieces:
                _assert_stream_piece_safe(piece)


def test_closing_markdown_emphasis_before_paths_is_sanitized() -> None:
    """Opening and closing _/__/~/~~ emphasis cannot suppress path matching."""
    sanitizer = _sanitizer()
    cases = {
        "__bold__/opt/atoms-demo/x": "__bold__./server/x",
        "~~bold~~/opt/atoms-demo/x": "~~bold~~server/x",
        "_bold_/opt/atoms-demo/x": "_bold_./server/x",
        "~bold~/opt/atoms-demo/x": "~bold~server/x",
        "__bold__/Users/alice/x": "__bold__./home/x",
        "__bold__/tmp/x": "__bold__./tmp/x",
        "~~/opt/atoms-demo/x~~": "~~server/x~~",
        f"__{WORKSPACE}/app/x__": "__app/x__",
        f"~~{WORKSPACE}/app/x~~": "~~app/x~~",
        "**bold**/opt/atoms-demo/x": "**bold**server/x",
        "***bold***/opt/atoms-demo/x": "***bold***server/x",
        "__bold_name__/opt/atoms-demo/x": "__bold_name__./server/x",
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected
        _assert_no_host_paths(cleaned)
        for split in range(len(source) + 1):
            _assert_split_stream(sanitizer, source, [source[:split], source[split:]])
        for size in (2, 3, 5, 7):
            chunks = [source[i : i + size] for i in range(0, len(source), size)]
            _assert_split_stream(sanitizer, source, chunks)
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected
        for piece in pieces:
            _assert_stream_piece_safe(piece)


def test_closing_emphasis_output_is_commonmark_punctuation_safe() -> None:
    """Closing _/__ emphasis stays a valid CommonMark closer before a path.

    ``markdown-it-py`` is not a project dependency (no new deps are allowed),
    so this locks the punctuation-safe output shape verified manually outside
    the repo with markdown-it-py 4.3.0: ``__bold__./server/x`` renders as
    ``<strong>bold</strong>./server/x`` and ``_bold_./server/x`` as
    ``<em>bold</em>./server/x``. The closing run is right-flanking before the
    inserted ``.`` and cannot merge with the relative path segment.
    """
    sanitizer = _sanitizer()
    cases = {
        "__bold__/opt/atoms-demo/x": ("__", "bold", "server/x"),
        "_bold_/opt/atoms-demo/x": ("_", "bold", "server/x"),
        "__bold__/Users/alice/x": ("__", "bold", "home/x"),
        "__bold__/tmp/x": ("__", "bold", "tmp/x"),
    }
    for source, (delimiter, label, relative_path) in cases.items():
        cleaned = sanitizer.sanitize(source)
        expected = f"{delimiter}{label}{delimiter}./{relative_path}"
        assert cleaned == expected
        _assert_no_host_paths(cleaned)
        for split in range(len(source) + 1):
            _assert_split_stream(sanitizer, source, [source[:split], source[split:]])
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected
        for piece in pieces:
            _assert_stream_piece_safe(piece)


def test_absolute_paths_after_closing_punctuation_are_sanitized() -> None:
    """Non-continuation paths after ) ] } # or links are sanitized like before."""
    sanitizer = _sanitizer()
    cases = {
        "word)/opt/atoms-demo/x": "word)server/x",
        "(see /tmp/x)/opt/atoms-demo/y": "(see tmp/x)server/y",
        "[link](https://example.com)/opt/atoms-demo/y": (
            "[link](https://example.com)server/y"
        ),
        "see[1]/opt/atoms-demo/x": "see[1]server/x",
        "value}/opt/atoms-demo/x": "value}server/x",
        f"({WORKSPACE}/a)/({WORKSPACE}/b)": "(a)/(b)",
        "file://host/tmp/x#/opt/atoms-demo/x": "tmp/x#server/x",
        "[link](/p/abc)/tmp/y": "[link](/p/abc)tmp/y",
        "(see /tmp/x) /tmp/y": "(see tmp/x) tmp/y",
        "test /tmp/a). Then /tmp/b.": "test tmp/a). Then tmp/b.",
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected
        _assert_no_host_paths(cleaned)
        for split in range(len(source) + 1):
            _assert_split_stream(sanitizer, source, [source[:split], source[split:]])
        for size in (2, 3, 5, 7):
            chunks = [source[i : i + size] for i in range(0, len(source), size)]
            _assert_split_stream(sanitizer, source, chunks)
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected
        for piece in pieces:
            _assert_stream_piece_safe(piece)


def test_file_url_scheme_is_case_insensitive() -> None:
    """File:// scheme matching/rewriting is case-insensitive per RFC 3986."""
    sanitizer = _sanitizer()
    cases = {
        "File://localhost/opt/atoms-demo/x": "server/x",
        "FILE://localhost/opt/atoms-demo/x": "server/x",
        "FiLe://localhost/opt/atoms-demo/x": "server/x",
        "FILE://localhost/Users/alice/x": "home/x",
        "FILE:///opt/atoms-demo/x": "server/x",
        "File://localhost": "redacted",
        "FILE://localhost) ok": "redacted) ok",
        "fIlE://localhost/tmp/x": "tmp/x",
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected
        _assert_no_host_paths(cleaned)
        for split in range(len(source) + 1):
            _assert_split_stream(sanitizer, source, [source[:split], source[split:]])
        for size in (2, 3, 5, 7):
            chunks = [source[i : i + size] for i in range(0, len(source), size)]
            _assert_split_stream(sanitizer, source, chunks)
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected
        for piece in pieces:
            _assert_stream_piece_safe(piece)


def test_file_url_authority_preserves_markdown_and_punctuation() -> None:
    """file:// authority scan stops before trailing .~ and markdown brackets."""
    sanitizer = _sanitizer()
    cases = {
        "[file://localhost](https://example.com)": "[redacted](https://example.com)",
        "[file://localhost]": "[redacted]",
        "See file://localhost. Next /tmp/x": "See redacted. Next tmp/x",
        "file://localhost~": "redacted~",
        "file://localhost: next": "redacted: next",
        "file://localhost:": "redacted:",
        "file://localhost:8080": "redacted",
        "[file://localhost](file://localhost) now": "[redacted](redacted) now",
        "file://[::1]/opt/atoms-demo/x": "server/x",
        "file://[::1]": "redacted",
        "file://[::1]: next": "redacted: next",
        "file://[::1]:": "redacted:",
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected
        for split in range(len(source) + 1):
            _assert_split_stream(sanitizer, source, [source[:split], source[split:]])
        for size in (2, 3, 5, 7):
            chunks = [source[i : i + size] for i in range(0, len(source), size)]
            _assert_split_stream(sanitizer, source, chunks)
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected
        for piece in pieces:
            _assert_stream_piece_safe(piece)


def test_malformed_file_url_authority_suffix_redacts_whole_token() -> None:  # noqa: C901
    """Malformed file:// authority terminator+suffix redacts through token end."""
    sanitizer = _sanitizer()
    cases = {
        "file://host;x/opt/atoms-demo/x": "redacted",
        "file://host;x/Users/alice/x": "redacted",
        "file://host;x": "redacted;x",
        "file://host;x/opt/atoms-demo/x.": "redacted.",
        "file://host;x/opt/atoms-demo/x).": "redacted).",
        "file://host;x/opt/atoms-demo/(group)/x": "redacted",
        "See [x](file://host;x/opt/atoms-demo/x) now": "See [x](redacted) now",
        "![img](file://host;x/Users/alice/x)": "![img](redacted)",
        "[file://host;x](https://example.com)": "[redacted;x](https://example.com)",
        "file://host;x/opt/atoms-demo/x and /opt/atoms-demo/y": (
            "redacted and server/y"
        ),
        "file://host;x/opt/atoms-demo/x and /Users/alice/y": ("redacted and home/y"),
        "FILE://host;x/opt/atoms-demo/x": "redacted",
        "file://]x/Users/alice/x": "redacted",
        "file://[::1]]x/opt/atoms-demo/x": "redacted",
        "file://host;x]y/opt/atoms-demo/x": "redacted",
        "file://host(x/Users/alice/x": "redacted",
        "file://host{x/Users/alice/x": "redacted",
        "file://host[x/y/opt/atoms-demo/x": "redacted",
        "file://host;x y/opt/atoms-demo/x": "redacted;x yserver/x",
        "file://host; x/opt/atoms-demo/x": "redacted; xserver/x",
        "file://host\n/opt/atoms-demo/x": "redacted\nserver/x",
        "file://host /opt/atoms-demo/x": "redacted server/x",
        "file://host\nfrontend/app/x": "redacted\nfrontend/app/x",
        # Valid file:// shapes and surrounding markdown/prose stay intact.
        "file:///opt/atoms-demo/x": "server/x",
        f"file://localhost{WORKSPACE}/app/src/App.jsx": "app/src/App.jsx",
        "file://server/Users/alice/secret.txt": "home/secret.txt",
        "file://localhost": "redacted",
        "See [x](file://localhost) for details.": "See [x](redacted) for details.",
        "Open `file://` URLs, then read /tmp/foo.": (
            "Open `file://` URLs, then read tmp/foo."
        ),
        'See "file://" now': 'See "file://" now',
        "file://host/tmp/x#/opt/atoms-demo/x": "tmp/x#server/x",
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected, source
        assert sanitizer.sanitize(cleaned) == cleaned
        if expected != source:
            _assert_no_host_paths(cleaned)
        for split in range(len(source) + 1):
            _assert_split_stream(sanitizer, source, [source[:split], source[split:]])
        for size in (2, 3, 5, 7, 13):
            chunks = [source[i : i + size] for i in range(0, len(source), size)]
            _assert_split_stream(sanitizer, source, chunks)
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected
        for piece in pieces:
            _assert_stream_piece_safe(piece)

    forbidden = (
        "/opt/atoms-demo",
        "/Users/",
        "/home/",
        OTHER_SESSION_ID,
        WORKSPACE,
        ".dsh-home",
    )
    terminators = ";,?!#&=@%'\"`<>)]}"
    for terminator in terminators:
        for root in (
            "/opt/atoms-demo/x",
            "/Users/alice/x",
            "/home/bob/x",
            WORKSPACE + "/x",
            "/.dsh-home/tmp/x",
        ):
            for separator in ("", " ", "\n"):
                source = (
                    f"file://host{terminator}"
                    f"{'x' if not separator else ''}{separator}{root}"
                )
                cleaned = sanitizer.sanitize(source)
                assert sanitizer.sanitize(cleaned) == cleaned, source
                for token in forbidden:
                    assert token not in cleaned, (source, cleaned)
                for size in (1, 7, 64):
                    stream = StreamingAssistantPathSanitizer(sanitizer)
                    pieces = [
                        stream.feed(
                            source[index : index + size],
                        )
                        for index in range(0, len(source), size)
                    ]
                    pieces.append(stream.flush())
                    assert "".join(pieces) == cleaned, (source, size)
                    for piece in pieces:
                        _assert_stream_piece_safe(piece)
                        for token in forbidden:
                            assert token not in piece, (source, piece)


def test_empty_or_trimmed_file_authority_malformed_suffix_no_leaks() -> None:  # noqa: C901, PLR0912
    """Empty/trimmed file:// authority suffix tokens never leak roots."""
    sanitizer = _sanitizer()
    cases = {
        "file://;./opt/atoms-demo/x": "redacted",
        "file://;./Users/alice/x": "redacted",
        "file://#;y/Users/alice/x": "redacted",
        "file://.;./opt/atoms-demo/x": "redacted",
        "file://\x00;y/opt/atoms-demo/x": "redacted",
        "See [x](file://;.y/opt/atoms-demo/x) now": "See [x](redacted) now",
        "file://,:/opt/atoms-demo/x": "redacted",
        "file://,:/Users/alice/x": "redacted",
        "file://;:./opt/atoms-demo/x": "redacted",
        "file://": "file://",
        "Open `file://` URLs, then read /tmp/foo.": (
            "Open `file://` URLs, then read tmp/foo."
        ),
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected, source
        assert sanitizer.sanitize(cleaned) == cleaned
        _assert_no_host_paths(cleaned)
        for split in range(len(source) + 1):
            _assert_split_stream(sanitizer, source, [source[:split], source[split:]])
        for size in (2, 3, 7, 13):
            chunks = [source[i : i + size] for i in range(0, len(source), size)]
            _assert_split_stream(sanitizer, source, chunks)
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected
        for piece in pieces:
            _assert_stream_piece_safe(piece)

    forbidden = (
        "/opt/atoms-demo",
        "/Users/",
        "/home/",
        OTHER_SESSION_ID,
        WORKSPACE,
        ".dsh-home",
    )
    prefixes = (
        "file://",
        "file://.",
        "file://..",
        "file://~",
        "file://:",
        "file://.;",
        "file://...",
    )
    terminators = ";,.#:?&=@%('\"`<>)]}\\x00"
    roots = (
        "/opt/atoms-demo/x",
        "/Users/alice/x",
        "/home/bob/x",
        WORKSPACE + "/x",
        "/opt/atoms-demo/data/staging/x",
        "/.dsh-home/tmp/x",
    )
    for prefix in prefixes:
        for terminator in terminators:
            for root in roots:
                for separator in ("", " ", "\n"):
                    source = (
                        f"{prefix}{terminator}"
                        f"{'x' if not separator else ''}{separator}{root}"
                    )
                    cleaned = sanitizer.sanitize(source)
                    assert sanitizer.sanitize(cleaned) == cleaned, source
                    for token in forbidden:
                        assert token not in cleaned, (source, cleaned)
                    for size in (1, 7, 64):
                        stream = StreamingAssistantPathSanitizer(sanitizer)
                        pieces = []
                        for index in range(0, len(source), size):
                            pieces.append(stream.feed(source[index : index + size]))
                            assert stream.buffered_length <= MAX_STREAM_HOLDBACK
                        pieces.append(stream.flush())
                        assert "".join(pieces) == cleaned, (source, size)
                        for piece in pieces:
                            _assert_stream_piece_safe(piece)
                            for token in forbidden:
                                assert token not in piece, (source, piece)


def test_long_malformed_file_suffix_tokens_never_expose_roots() -> None:  # noqa: C901, PLR0912
    """Long malformed file:// suffix tokens never leak concrete roots/parity."""
    sanitizer = _sanitizer()
    roots = (
        "/opt/atoms-demo/x",
        "/Users/alice/x",
        "/home/bob/x",
        WORKSPACE + "/x",
        f"/opt/atoms-demo/data/workspaces/{OTHER_SESSION_ID}/x",
        "/opt/atoms-demo/data/staging/x",
        "/.dsh-home/tmp/x",
    )
    forbidden = (
        "/opt/atoms-demo",
        "/Users/",
        "/home/",
        OTHER_SESSION_ID,
        WORKSPACE,
        ".dsh-home",
    )
    for length in (0, 1, 241, 242, 243, 255, 256, 257, 300, 700):
        for root in roots:
            source = "file://host;x " + ("a" * length) + root
            cleaned = sanitizer.sanitize(source)
            assert cleaned.startswith("redacted;x ")
            assert "a" * length in cleaned
            assert sanitizer.sanitize(cleaned) == cleaned
            for token in forbidden:
                assert token not in cleaned, (length, root, cleaned)
            for size in (1, 3, 7, 64):
                stream = StreamingAssistantPathSanitizer(sanitizer)
                pieces = []
                for index in range(0, len(source), size):
                    pieces.append(stream.feed(source[index : index + size]))
                    assert stream.buffered_length <= MAX_STREAM_HOLDBACK
                pieces.append(stream.flush())
                assert "".join(pieces) == cleaned, (length, root, size)
                for piece in pieces:
                    _assert_stream_piece_safe(piece)
                    for token in forbidden:
                        assert token not in piece, (length, root, size, piece)
            # Attached suffix path is part of the malformed token and redacted
            # while within the bounded lookahead; very long attached suffixes
            # are still root-free and preserve stream parity.
            attached = "file://host;x" + ("a" * length) + root
            attached_cleaned = sanitizer.sanitize(attached)
            assert sanitizer.sanitize(attached_cleaned) == attached_cleaned
            for token in forbidden:
                assert token not in attached_cleaned, (length, root, attached_cleaned)
            if length <= 300:
                assert attached_cleaned == "redacted"
            else:
                assert "a" * length in attached_cleaned
                for size in (1, 7, 64):
                    stream = StreamingAssistantPathSanitizer(sanitizer)
                    pieces = []
                    for index in range(0, len(attached), size):
                        pieces.append(stream.feed(attached[index : index + size]))
                        assert stream.buffered_length <= MAX_STREAM_HOLDBACK
                    pieces.append(stream.flush())
                    assert "".join(pieces) == attached_cleaned, (length, root, size)

    custom = AssistantPathSanitizer.for_workspace(
        workspace_path="/srv/custom/ws-1",
        data_dir="/srv/custom/data",
        server_root="/srv/custom",
    )
    for root in (
        "/srv/custom/ws-1/app/x",
        "/srv/custom/data/staging/x",
        "/srv/custom/server/x",
        "/Users/alice/x",
    ):
        source = "file://host;x " + ("a" * 257) + root
        cleaned = custom.sanitize(source)
        assert "/srv/custom" not in cleaned
        assert "/Users/" not in cleaned
        stream = StreamingAssistantPathSanitizer(custom)
        pieces = [stream.feed(char) for char in source]
        pieces.append(stream.flush())
        assert "".join(pieces) == cleaned
        for piece in pieces:
            assert "/srv/custom" not in piece
            assert "/Users/" not in piece


def test_file_url_exact_holdback_boundary_batch_stream_parity() -> None:  # noqa: C901, PLR0912
    """Exact MAX_STREAM_HOLDBACK boundary keeps batch==stream parity."""
    sanitizer = _sanitizer()
    exact_cases = {
        "file://" + ("a" * 1001) + "/opt/atoms-demo/x": "redacted",
        "file://localhost" + ("a" * 1007) + "/x": "redacted",
        "file://host" + ("a" * 1003) + "/.dsh-home/x": "redacted",
        "file://" + ("a" * 1015) + " and more": "redacted and more",
    }
    for source, expected in exact_cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected, (len(source), cleaned)
        assert sanitizer.sanitize(cleaned) == cleaned
        for size in (1, 7, 64):
            stream = StreamingAssistantPathSanitizer(sanitizer)
            pieces = []
            for index in range(0, len(source), size):
                pieces.append(stream.feed(source[index : index + size]))
                assert stream.buffered_length <= MAX_STREAM_HOLDBACK
            pieces.append(stream.flush())
            assert "".join(pieces) == expected, (size, len(source))

    roots = (
        "/opt/atoms-demo/x",
        "/Users/alice/x",
        "/home/bob/x",
        WORKSPACE + "/x",
        f"/opt/atoms-demo/data/workspaces/{OTHER_SESSION_ID}/x",
        "/.dsh-home/x",
    )
    forbidden = (
        "/opt/atoms-demo",
        "/Users/",
        "/home/",
        OTHER_SESSION_ID,
        WORKSPACE,
        ".dsh-home",
    )
    for prefix in ("file://", "file://localhost", "file://host", "file://u@h:1"):
        for root in roots:
            for offset in range(-3, 4):
                length = max(0, 1024 - len(prefix) - len(root) + offset)
                for suffix in ("", " and more"):
                    source = prefix + ("a" * length) + root + suffix
                    cleaned = sanitizer.sanitize(source)
                    assert sanitizer.sanitize(cleaned) == cleaned
                    for token in forbidden:
                        assert token not in cleaned, (source[:40], token, cleaned)
                    if suffix:
                        assert cleaned.endswith(suffix), (source[:40], cleaned)
                    for size in (1, 7, 64):
                        stream = StreamingAssistantPathSanitizer(sanitizer)
                        pieces = []
                        for index in range(0, len(source), size):
                            pieces.append(stream.feed(source[index : index + size]))
                            assert stream.buffered_length <= MAX_STREAM_HOLDBACK
                        pieces.append(stream.flush())
                        joined = "".join(pieces)
                        assert joined == cleaned, (
                            prefix,
                            len(root),
                            offset,
                            suffix,
                            size,
                        )
                        for piece in pieces:
                            _assert_stream_piece_safe(piece)
                            for token in forbidden:
                                assert token not in piece, (
                                    prefix,
                                    len(root),
                                    offset,
                                    suffix,
                                    size,
                                    piece,
                                )


def test_malformed_file_suffix_preserves_following_prose_markdown_and_urls() -> None:
    """Malformed suffix redaction stops at delimiters and preserves prose."""
    sanitizer = _sanitizer()
    cases = {
        "[x](file://host;x/opt/atoms-demo/x)hello": "[x](redacted)hello",
        "[x](file://host;x/opt/atoms-demo/x).Next": "[x](redacted).Next",
        "file://host;x/opt/atoms-demo/x,next sentence": "redacted,next sentence",
        "file://host;x/opt/atoms-demo/x.Next sentence": "redacted.Next sentence",
        "file://host;x/opt/atoms-demo/x,https://example.com/a": (
            "redacted,https://example.com/a"
        ),
        "file://host;x/opt/atoms-demo/x). Next": "redacted). Next",
        "[x](file://host;x/opt/atoms-demo/x) and more": "[x](redacted) and more",
        "file://host;x/opt/atoms-demo/x]next": "redacted]next",
        "file://host;x/opt/atoms-demo/x]y/opt/atoms-demo/x": "redacted",
        "file://host;x/opt/atoms-demo/x!please": "redacted!please",
        "file://host;x/opt/atoms-demo/x;next": "redacted;next",
        "file://host;x/opt/atoms-demo/x,next/opt/atoms-demo/x": "redacted",
    }
    forbidden = (
        "/opt/atoms-demo",
        "/Users/",
        "/home/",
        OTHER_SESSION_ID,
        WORKSPACE,
        ".dsh-home",
    )
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected, source
        assert sanitizer.sanitize(cleaned) == cleaned
        for token in forbidden:
            assert token not in cleaned, (source, cleaned)
        for split in range(len(source) + 1):
            _assert_split_stream(sanitizer, source, [source[:split], source[split:]])
        for size in (2, 3, 7, 13):
            chunks = [source[i : i + size] for i in range(0, len(source), size)]
            _assert_split_stream(sanitizer, source, chunks)
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected
        for piece in pieces:
            _assert_stream_piece_safe(piece)

    for punctuation in ",.;!?)]}":
        for tail in ("next sentence", "https://example.com/a"):
            source = f"file://host;x/opt/atoms-demo/x{punctuation}{tail}"
            cleaned = sanitizer.sanitize(source)
            assert sanitizer.sanitize(cleaned) == cleaned
            assert tail in cleaned, (source, cleaned)
            for token in forbidden:
                assert token not in cleaned, (source, cleaned)
            for size in (1, 7, 64):
                stream = StreamingAssistantPathSanitizer(sanitizer)
                pieces = [
                    stream.feed(source[index : index + size])
                    for index in range(0, len(source), size)
                ]
                pieces.append(stream.flush())
                assert "".join(pieces) == cleaned, (source, size)


def test_valid_file_url_followed_by_relative_paths_and_markdown_preserved() -> None:
    """Valid file:// URLs leave following relative paths/links intact."""
    sanitizer = _sanitizer()
    cases = {
        "file:///opt/atoms-demo/x docs/Users/alice": "server/x docs/Users/alice",
        "file:///opt/atoms-demo/x [doc](foo/Users/alice/x)": (
            "server/x [doc](foo/Users/alice/x)"
        ),
        "file://localhost docs/Users/alice/x": "redacted docs/Users/alice/x",
        "file://host/opt/atoms-demo/x foo/home/bob/x": ("server/x foo/home/bob/x"),
        "file://host/opt/atoms-demo/x foo/.dsh-home/tmp": ("server/x foo/redacted/tmp"),
        "file:///opt/atoms-demo/x docs/opt/atoms-demo/x": (
            "server/x docs/opt/atoms-demo/x"
        ),
        "file://localhost [doc](foo/Users/alice/x)": (
            "redacted [doc](foo/Users/alice/x)"
        ),
        "file://host/opt/atoms-demo/x docs/Users/alice": ("server/x docs/Users/alice"),
        "file://localhost). docs/Users/alice": "redacted). docs/Users/alice",
        "[x](file://localhost) docs/Users/alice": "[x](redacted) docs/Users/alice",
        "[file://localhost](https://example.com) docs/Users/alice": (
            "[redacted](https://example.com) docs/Users/alice"
        ),
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected, source
        assert sanitizer.sanitize(cleaned) == cleaned
        for split in range(len(source) + 1):
            stream = StreamingAssistantPathSanitizer(sanitizer)
            pieces = [
                stream.feed(source[:split]),
                stream.feed(source[split:]),
                stream.flush(),
            ]
            assert "".join(pieces) == expected, source
        for size in (2, 3, 7, 13):
            stream = StreamingAssistantPathSanitizer(sanitizer)
            pieces = [
                stream.feed(source[index : index + size])
                for index in range(0, len(source), size)
            ]
            pieces.append(stream.flush())
            assert "".join(pieces) == expected, source
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected


def test_long_unresolved_file_url_tokens_preserve_text_and_parity() -> None:
    """Long legitimate tokens/URLs after file:// stay intact and batch==stream."""
    sanitizer = _sanitizer()
    long_relative = "frontend/app/src/" * 80
    long_markdown_label = "[" + ("a" * 1100) + "](https://example.com/x)"
    cases = {
        "file://localhost " + ("a" * 1007): "redacted " + ("a" * 1007),
        "file://host;x " + ("a" * 1100): "redacted;x " + ("a" * 1100),
        "file://localhost " + long_relative: "redacted " + long_relative,
        "file://localhost " + ("a" * 1100) + " and more": (
            "redacted " + ("a" * 1100) + " and more"
        ),
        "file://localhost " + long_markdown_label: ("redacted " + long_markdown_label),
        "https://example.com/" + ("a" * 1200): ("https://example.com/" + ("a" * 1200)),
        "file://" + ("a" * 1015) + " and more": "redacted and more",
        "file://" + ("a" * 1007) + "/opt/atoms-demo/x": "redacted",
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected, (len(source), len(cleaned))
        assert sanitizer.sanitize(cleaned) == cleaned
        for forbidden in ("/opt/atoms-demo", "/Users/", WORKSPACE, ".dsh-home"):
            assert forbidden not in cleaned
        for size in (1, 2, 3, 5, 7, 13, 64):
            stream = StreamingAssistantPathSanitizer(sanitizer)
            pieces = []
            for index in range(0, len(source), size):
                pieces.append(stream.feed(source[index : index + size]))
                assert stream.buffered_length <= MAX_STREAM_HOLDBACK
            pieces.append(stream.flush())
            assert "".join(pieces) == expected, (size, len(source))
            for piece in pieces:
                _assert_stream_piece_safe(piece)
        for cut in sorted(
            set(range(min(len(source), 32)))
            | set(range(max(0, len(source) - 32), len(source) + 1))
            | {max(0, min(1023, len(source))), max(0, min(1024, len(source)))},
        ):
            stream = StreamingAssistantPathSanitizer(sanitizer)
            joined = (
                stream.feed(source[:cut]) + stream.feed(source[cut:]) + stream.flush()
            )
            assert joined == expected, (cut, len(source))


def test_preserved_malformed_tail_keeps_two_token_root_budget() -> None:  # noqa: C901, PLR0912
    """Preserved malformed tail does not consume the two-token root budget."""
    sanitizer = _sanitizer()
    forbidden = (
        "/opt/atoms-demo",
        "/Users/",
        "/home/",
        OTHER_SESSION_ID,
        WORKSPACE,
        ".dsh-home",
    )
    cases = {
        "file://host;x a b/opt/atoms-demo/x": "redacted;x a bserver/x",
        "file://host;x a b/Users/alice/x": "redacted;x a bhome/x",
        "file://host;x a " + ("a" * 300) + "/opt/atoms-demo/x": (
            "redacted;x a " + ("a" * 300) + "server/x"
        ),
        "file://host;x/opt/atoms-demo/x,next a b/opt/atoms-demo/x": (
            "redacted,next a bserver/x"
        ),
        "file://host;x/opt/atoms-demo/x.Next a b/Users/alice/x": (
            "redacted.Next a bhome/x"
        ),
        "file://host;x/opt/atoms-demo/x]next a b" + WORKSPACE + "/x": (
            "redacted]next a bx"
        ),
        "file://host;x/opt/atoms-demo/x)hello a b/home/bob/x": (
            "redacted)hello a bhome/x"
        ),
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected, source
        assert sanitizer.sanitize(cleaned) == cleaned
        for token in forbidden:
            assert token not in cleaned, (source, cleaned)
        for size in (1, 3, 7, 64):
            stream = StreamingAssistantPathSanitizer(sanitizer)
            pieces = []
            for index in range(0, len(source), size):
                pieces.append(stream.feed(source[index : index + size]))
                assert stream.buffered_length <= MAX_STREAM_HOLDBACK
            pieces.append(stream.flush())
            assert "".join(pieces) == expected, (size, source)
            for piece in pieces:
                _assert_stream_piece_safe(piece)
                for token in forbidden:
                    assert token not in piece, (size, source, piece)

    bases = (
        "file://host;x",
        "file://host,next",
        "file://host]next",
        "file://host;x/opt/atoms-demo/x.Next",
        "file://host;x/opt/atoms-demo/x]next",
        "file://host;x/opt/atoms-demo/x)hello",
    )
    for base in bases:
        for root in (
            "/opt/atoms-demo/x",
            "/Users/alice/x",
            "/home/bob/x",
            WORKSPACE + "/x",
            "/.dsh-home/tmp/x",
        ):
            for tail in (
                " a b" + root,
                " a " + ("a" * 257) + root,
                ",next a b" + root,
            ):
                source = base + tail
                cleaned = sanitizer.sanitize(source)
                assert sanitizer.sanitize(cleaned) == cleaned, source
                for token in forbidden:
                    assert token not in cleaned, (source, cleaned)
                for size in (1, 7, 64):
                    stream = StreamingAssistantPathSanitizer(sanitizer)
                    pieces = []
                    for index in range(0, len(source), size):
                        pieces.append(stream.feed(source[index : index + size]))
                        assert stream.buffered_length <= MAX_STREAM_HOLDBACK
                    pieces.append(stream.flush())
                    assert "".join(pieces) == cleaned, (source, size)
                    for piece in pieces:
                        _assert_stream_piece_safe(piece)
                        for token in forbidden:
                            assert token not in piece, (source, size, piece)


def test_malformed_authority_closer_long_suffix_root_free() -> None:  # noqa: C901, PLR0912
    """])}-terminated malformed authority with long/mixed suffix leaks no root."""
    sanitizer = _sanitizer()
    forbidden = (
        "/opt/atoms-demo",
        "/Users/",
        "/home/",
        OTHER_SESSION_ID,
        WORKSPACE,
        ".dsh-home",
    )
    exact = {
        "file://host]" + ("a" * 520) + "/opt/atoms-demo/x": "redacted",
        "file://host)" + ("a" * 520) + "/opt/atoms-demo/x": "redacted",
        "file://host}" + ("a" * 520) + "/opt/atoms-demo/x": "redacted",
        "file://host]x)a/opt/atoms-demo/x": "redacted",
        "file://host]x:)y/opt/atoms-demo/x": "redacted:)yserver/x",
        "file://host]x:]" + ("a" * 520) + "/opt/atoms-demo/x": "redacted",
        "[x](file://host]x/opt/atoms-demo/x)hello": "[x](redacted)hello",
        "[x](file://host]x/opt/atoms-demo/x).Next": "[x](redacted).Next",
        "[x](file://host]x/opt/atoms-demo/x) and more": ("[x](redacted) and more"),
        "file://host]x/opt/atoms-demo/x)hello": "redacted)hello",
        "file://host]x/opt/atoms-demo/x). Next": "redacted). Next",
    }
    for source, expected in exact.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected, source
        assert sanitizer.sanitize(cleaned) == cleaned
        for token in forbidden:
            assert token not in cleaned, (source, cleaned)
        for size in (1, 3, 7, 64):
            stream = StreamingAssistantPathSanitizer(sanitizer)
            pieces = []
            for index in range(0, len(source), size):
                pieces.append(stream.feed(source[index : index + size]))
                assert stream.buffered_length <= MAX_STREAM_HOLDBACK
            pieces.append(stream.flush())
            assert "".join(pieces) == expected, (size, source)
            for piece in pieces:
                _assert_stream_piece_safe(piece)
                for token in forbidden:
                    assert token not in piece, (size, source, piece)

    for closer in "])}":
        for length in (0, 1, 61, 509, 510, 511, 512, 513, 520, 700):
            for root in (
                "/opt/atoms-demo/x",
                "/Users/alice/x",
                "/home/bob/x",
                WORKSPACE + "/x",
                "/.dsh-home/tmp/x",
            ):
                source = f"file://host{closer}" + ("a" * length) + root
                cleaned = sanitizer.sanitize(source)
                assert cleaned == "redacted", (closer, length, root, cleaned)
                assert sanitizer.sanitize(cleaned) == cleaned
                for size in (1, 7, 64):
                    stream = StreamingAssistantPathSanitizer(sanitizer)
                    pieces = []
                    for index in range(0, len(source), size):
                        pieces.append(stream.feed(source[index : index + size]))
                        assert stream.buffered_length <= MAX_STREAM_HOLDBACK
                    pieces.append(stream.flush())
                    assert "".join(pieces) == "redacted", (closer, length, root, size)
                    for piece in pieces:
                        for token in forbidden:
                            assert token not in piece, (source, size, piece)


def test_trimmed_authority_closer_suffix_root_free() -> None:  # noqa: C901, PLR0912
    """Trim-to-empty .~: authority + ])} suffix redacts and protects roots."""
    sanitizer = _sanitizer()
    forbidden = (
        "/opt/atoms-demo",
        "/Users/",
        "/home/",
        OTHER_SESSION_ID,
        WORKSPACE,
        ".dsh-home",
    )
    exact = {
        "file://~:]hello hellox/opt/atoms-demo/x": "redacted helloxserver/x",
        "file://~:]hello)world/opt/atoms-demo/x": "redacted",
        "file://~.]next hellox/opt/atoms-demo/x": "redacted helloxserver/x",
        "file://~:]hello": "redacted",
        "file://.:]": "redacted",
        "file://~:}": "redacted",
        "file://.:)": "redacted",
        "file://~:]/opt/atoms-demo/x": "redacted",
        "file://~:}hello hellox/Users/alice/x": "redacted helloxhome/x",
        "file://.:)hello h" + WORKSPACE + "/x": "redacted hx",
        "file://~:?h//home/bob/x": "redacted?hhome/x",
        "file://...;h//home/bob/x": "redacted;hhome/x",
        "file://~:\\h//Users/alice/x": "redacted\\hhome/x",
        "file://~:(h//Users/alice/x": "redacted(hhome/x",
    }
    for source, expected in exact.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected, source
        assert sanitizer.sanitize(cleaned) == cleaned
        for token in forbidden:
            assert token not in cleaned, (source, cleaned)
        for size in (1, 3, 7, 64):
            stream = StreamingAssistantPathSanitizer(sanitizer)
            pieces = []
            for index in range(0, len(source), size):
                pieces.append(stream.feed(source[index : index + size]))
                assert stream.buffered_length <= MAX_STREAM_HOLDBACK
            pieces.append(stream.flush())
            assert "".join(pieces) == expected, (size, source)
            for piece in pieces:
                _assert_stream_piece_safe(piece)
                for token in forbidden:
                    assert token not in piece, (size, source, piece)

    prefixes = (
        "file://~:]",
        "file://.:]",
        "file://~:}",
        "file://.:)",
        "file://~.:]",
        "file://~:.}",
        "file://~:]:",
        "file://.~:)",
    )
    for prefix in prefixes:
        for root in (
            "/opt/atoms-demo/x",
            "/Users/alice/x",
            "/home/bob/x",
            WORKSPACE + "/x",
            "/.dsh-home/tmp/x",
        ):
            for suffix in (
                "",
                "hello",
                "hello hellox" + root,
                "hello)world" + root,
                "hello h" + root,
                "hello " + ("a" * 300) + root,
            ):
                source = prefix + suffix
                cleaned = sanitizer.sanitize(source)
                assert sanitizer.sanitize(cleaned) == cleaned, source
                for token in forbidden:
                    assert token not in cleaned, (source, cleaned)
                for size in (1, 7, 64):
                    stream = StreamingAssistantPathSanitizer(sanitizer)
                    pieces = []
                    for index in range(0, len(source), size):
                        pieces.append(stream.feed(source[index : index + size]))
                        assert stream.buffered_length <= MAX_STREAM_HOLDBACK
                    pieces.append(stream.flush())
                    assert "".join(pieces) == cleaned, (source, size)
                    for piece in pieces:
                        _assert_stream_piece_safe(piece)
                        for token in forbidden:
                            assert token not in piece, (source, size, piece)


def test_standalone_bare_file_scheme_sentence_punctuation_preserved() -> None:
    """Standalone bare file:// mentions keep sentence punctuation intact."""
    sanitizer = _sanitizer()
    cases = {
        "file://": "file://",
        "file://;": "file://;",
        "file://!": "file://!",
        "(file://)": "(file://)",
        "[x](file://)": "[x](file://)",
        "Use file://; then": "Use file://; then",
        "file://.": "file://.",
        "file://:": "file://:",
        "file://~": "file://~",
        "`file://`": "`file://`",
        '"file://"': '"file://"',
        "'file://'": "'file://'",
        "file://; ./opt/atoms-demo/x": "file://; .server/x",
        "file://; a b/opt/atoms-demo/x": "file://; a bserver/x",
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected, source
        assert sanitizer.sanitize(cleaned) == cleaned
        for split in range(len(source) + 1):
            _assert_split_stream(sanitizer, source, [source[:split], source[split:]])
        for size in (2, 3, 7, 13):
            chunks = [source[i : i + size] for i in range(0, len(source), size)]
            _assert_split_stream(sanitizer, source, chunks)
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected


def _assert_exact_stream_parity(  # noqa: C901
    sanitizer: AssistantPathSanitizer,
    source: str,
    expected: str,
    *,
    check_forbidden: bool = True,
    forbidden: tuple[str, ...] = (),
) -> None:
    """Assert exact batch output, idempotence, every split and chunk parity."""
    cleaned = sanitizer.sanitize(source)
    assert cleaned == expected, source
    assert sanitizer.sanitize(cleaned) == cleaned, source
    if check_forbidden:
        for token in forbidden:
            assert token not in cleaned, (source, cleaned, token)
    for split in range(len(source) + 1):
        stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [
            stream.feed(source[:split]),
            stream.feed(source[split:]),
            stream.flush(),
        ]
        assert "".join(pieces) == expected, (source, split)
        assert stream.buffered_length <= MAX_STREAM_HOLDBACK
        if check_forbidden:
            for piece in pieces:
                for token in forbidden:
                    assert token not in piece, (source, split, piece, token)
    for size in (1, 2, 3, 5, 7, 13, 64):
        stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = []
        for index in range(0, len(source), size):
            pieces.append(stream.feed(source[index : index + size]))
            assert stream.buffered_length <= MAX_STREAM_HOLDBACK
        pieces.append(stream.flush())
        assert "".join(pieces) == expected, (source, size)
        if check_forbidden:
            for piece in pieces:
                for token in forbidden:
                    assert token not in piece, (source, size, piece, token)


def test_unmatched_authority_markdown_suffix_roots_redacted() -> None:
    """Unmatched ]( after non-empty authority cannot leak concrete roots."""
    sanitizer = _sanitizer()
    forbidden = (
        "/opt/atoms-demo",
        "/Users/",
        "/home/",
        WORKSPACE,
        OTHER_SESSION_ID,
        ".dsh-home",
    )
    exact = {
        "file://host](x/opt/atoms-demo/x)": "redacted](xserver/x)",
        "file://host](x/Users/alice/x)": "redacted](xhome/x)",
        "file://host](x/home/bob/x)": "redacted](xhome/x)",
        "file://host](x" + WORKSPACE + "/x)": "redacted](xx)",
        "file://host](x/.dsh-home/tmp/x)": "redacted](xredacted/tmp/x)",
        "file://host](x/opt/atoms-demo/data/staging/x)": ("redacted](xdata/staging/x)"),
        "file://host](x/opt/atoms-demo/server/x)": ("redacted](xserver/server/x)"),
        "file://host](a b/opt/atoms-demo/x)": "redacted](a bserver/x)",
        "file://host](x/Users/alice/x).Next": "redacted](xhome/x).Next",
        "file://host](x/opt/atoms-demo/x)hello": "redacted](xserver/x)hello",
        "file://host](x/opt/atoms-demo/x) and more": ("redacted](xserver/x) and more"),
        "[x](file://host](x/opt/atoms-demo/x))": ("[x](redacted](xserver/x))"),
        "[x](file://host](x/Users/alice/x))": ("[x](redacted](xhome/x))"),
        "[x](file://host](x/opt/atoms-demo/x))hello": (
            "[x](redacted](xserver/x))hello"
        ),
    }
    for source, expected in exact.items():
        _assert_exact_stream_parity(
            sanitizer,
            source,
            expected,
            forbidden=forbidden,
        )

    markdown_labels = {
        "[file://host](x/opt/atoms-demo/x)": ("[redacted](x/opt/atoms-demo/x)"),
        "[file://localhost](https://example.com)": ("[redacted](https://example.com)"),
        "[file://localhost](file://localhost) now": ("[redacted](redacted) now"),
    }
    for source, expected in markdown_labels.items():
        _assert_exact_stream_parity(
            sanitizer,
            source,
            expected,
            check_forbidden=False,
        )

    roots = (
        "/opt/atoms-demo/x",
        "/Users/alice/x",
        "/home/bob/x",
        WORKSPACE + "/x",
        "/.dsh-home/tmp/x",
        "/opt/atoms-demo/data/staging/x",
        "/opt/atoms-demo/server/x",
    )
    for root in roots:
        for source in (
            "file://host](x" + root + ")",
            "file://host](a b" + root + ")",
            "[x](file://host](x" + root + "))",
            "[x](file://host](a b" + root + "))hello",
        ):
            cleaned = sanitizer.sanitize(source)
            assert sanitizer.sanitize(cleaned) == cleaned, source
            for token in forbidden:
                assert token not in cleaned, (source, cleaned, token)
            for size in (1, 3, 7, 64):
                stream = StreamingAssistantPathSanitizer(sanitizer)
                pieces = []
                for index in range(0, len(source), size):
                    pieces.append(stream.feed(source[index : index + size]))
                    assert stream.buffered_length <= MAX_STREAM_HOLDBACK
                pieces.append(stream.flush())
                assert "".join(pieces) == cleaned, (source, size)
                for piece in pieces:
                    for token in forbidden:
                        assert token not in piece, (source, size, piece, token)


def test_markdown_suffix_bracket_closer_split_parity() -> None:
    """]( bracket-context closer splits stay batch/stream identical/root-free."""
    sanitizer = _sanitizer()
    forbidden = (
        "/opt/atoms-demo",
        "/Users/",
        "/home/",
        WORKSPACE,
        OTHER_SESSION_ID,
        ".dsh-home",
    )
    exact = {
        "file://host]](y/opt/atoms-demo/x": "redacted](yserver/x",
        "file://host]](y/Users/alice/x": "redacted](yhome/x",
        "file://host]x](y/opt/atoms-demo/x)": "redacted](yserver/x)",
        "[x](file://host]x](y/opt/atoms-demo/x)hello": (
            "[x](redacted](yserver/x)hello"
        ),
        "file://host]](a b/opt/atoms-demo/x)": "redacted]](a bserver/x)",
        "file://~}](a/opt/atoms-demo/x": "redacted](aserver/x",
        "file://~}](a b/opt/atoms-demo/x)": "redacted](a bserver/x)",
        "file://host]x](y/Users/alice/x)": "redacted](yhome/x)",
        "file://host]x](y" + WORKSPACE + "/x)": "redacted](yx)",
        "file://host]x](y/.dsh-home/tmp/x)": ("redacted](yredacted/tmp/x)"),
        "file://host]x](y/opt/atoms-demo/data/staging/x)": (
            "redacted](ydata/staging/x)"
        ),
        "file://host]x](y/opt/atoms-demo/server/x)": ("redacted](yserver/server/x)"),
    }
    for source, expected in exact.items():
        _assert_exact_stream_parity(
            sanitizer,
            source,
            expected,
            forbidden=forbidden,
        )

    roots = (
        "/opt/atoms-demo/x",
        "/Users/alice/x",
        "/home/bob/x",
        WORKSPACE + "/x",
        "/.dsh-home/tmp/x",
        "/opt/atoms-demo/data/staging/x",
        "/opt/atoms-demo/server/x",
    )
    bases = (
        "file://host]](",
        "file://host]x](",
        "[x](file://host]x](",
        "file://~}](",
        "file://~:]](",
        "file://host)(",
        "[x](file://~} ](",
    )
    for base in bases:
        for root in roots:
            for suffix in (
                "y" + root + ")",
                "y" + root,
                "a b" + root + ")",
                "y" + root + ").Next",
                "y" + root + ")hello",
            ):
                source = base + suffix
                cleaned = sanitizer.sanitize(source)
                assert sanitizer.sanitize(cleaned) == cleaned, source
                for token in forbidden:
                    assert token not in cleaned, (source, cleaned, token)
                for size in (1, 3, 7, 64):
                    stream = StreamingAssistantPathSanitizer(sanitizer)
                    pieces = []
                    for index in range(0, len(source), size):
                        pieces.append(stream.feed(source[index : index + size]))
                        assert stream.buffered_length <= MAX_STREAM_HOLDBACK
                    pieces.append(stream.flush())
                    assert "".join(pieces) == cleaned, (source, size)
                    for piece in pieces:
                        for token in forbidden:
                            assert token not in piece, (source, size, piece, token)


def test_valid_file_url_immediate_closer_prose_preserved() -> None:
    """Valid file:// URLs keep immediate )/]/} closers and following prose."""
    sanitizer = _sanitizer()
    forbidden = (
        "/opt/atoms-demo",
        "/Users/",
        "/home/",
        WORKSPACE,
        OTHER_SESSION_ID,
        ".dsh-home",
    )
    exact = {
        "file://host)hello": "redacted)hello",
        "file://host]hello": "redacted]hello",
        "file://host}hello": "redacted}hello",
        "[x](file://localhost)hello": "[x](redacted)hello",
        "[x](file://localhost)hello world": "[x](redacted)hello world",
        "[x](file://localhost).Next": "[x](redacted).Next",
        "[x](file://localhost).Next)": "[x](redacted).Next)",
        "file://localhost).Next": "redacted).Next",
        "[x](file://localhost),next": "[x](redacted),next",
        "file://host),next sentence": "redacted),next sentence",
        "[x](file://localhost)": "[x](redacted)",
        "[file://localhost]hello": "[redacted]hello",
        "[file://localhost]": "[redacted]",
        "[x](file://localhost)hello.": "[x](redacted)hello.",
    }
    for source, expected in exact.items():
        _assert_exact_stream_parity(
            sanitizer,
            source,
            expected,
            forbidden=forbidden,
        )
    public_cases = {
        "file://host) https://example.com/a": ("redacted) https://example.com/a"),
        "[x](file://localhost)hello https://example.com/Users/alice": (
            "[x](redacted)hello https://example.com/Users/alice"
        ),
    }
    for source, expected in public_cases.items():
        _assert_exact_stream_parity(
            sanitizer,
            source,
            expected,
            check_forbidden=False,
        )


def test_leak_assertion_helper_covers_round2_bypass_forms() -> None:
    """The test leak helper itself must flag all round-2 bypass shapes."""
    for leaked in (
        "word)/opt/atoms-demo/x",
        "[link](https://example.com)/opt/atoms-demo/x",
        "(see tmp/x)/opt/atoms-demo/y",
        "__bold__/opt/atoms-demo/x",
        "tmp/foo//opt/atoms-demo/x",
        "prefix//opt/atoms-demo/x",
        "File://localhost/opt/atoms-demo/x",
        "FILE://localhost/Users/alice/x",
    ):
        with pytest.raises(AssertionError):
            _assert_no_host_paths(leaked)
        with pytest.raises(AssertionError):
            _assert_stream_piece_safe(leaked)


def test_file_authority_ipv6_port_userinfo_and_malformed_shapes() -> None:
    """Bracketed/IPv6/port/userinfo/malformed authorities redact safely."""
    sanitizer = _sanitizer()
    cases = {
        "file://[::1]:8080/opt/atoms-demo/x": "server/x",
        "file://[::1]:8080": "redacted",
        "file://[::1]:x/opt/atoms-demo/x": "server/x",
        "file://[::1]:8080x/opt/atoms-demo/x": "server/x",
        "file://[::1]x/opt/atoms-demo/x": "server/x",
        "file://[::1].foo/opt/atoms-demo/x": "server/x",
        "file://user@[::1]:8080/opt/atoms-demo/x": "server/x",
        "file://user@[::1]:8080": "redacted",
        "file://user@host:8080/opt/atoms-demo/x": "server/x",
        "file://./opt/atoms-demo/x": "server/x",
        "file://-host/opt/atoms-demo/x": "server/x",
        "file://_host/opt/atoms-demo/x": "server/x",
        "file://.hidden/opt/atoms-demo/x": "server/x",
        "FILE://[::1]:8080/Users/alice/x": "home/x",
        "FILE://user@[::1]:8080/Users/alice/x": "home/x",
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected
        _assert_no_host_paths(cleaned)
        for split in range(len(source) + 1):
            _assert_split_stream(sanitizer, source, [source[:split], source[split:]])
        for size in (2, 3, 5, 7, 13):
            chunks = [source[i : i + size] for i in range(0, len(source), size)]
            _assert_split_stream(sanitizer, source, chunks)
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected
        for piece in pieces:
            _assert_stream_piece_safe(piece)


def test_continuation_concrete_roots_after_brackets_and_links_are_sanitized() -> None:
    """Known concrete roots inside continuation still sanitize and are idempotent."""
    sanitizer = _sanitizer()
    cases = {
        f"[x]({WORKSPACE}/foo)/opt/atoms-demo/y": "[x](foo)server/y",
        f"[x]({WORKSPACE}/foo)/Users/alice/y": "[x](foo)home/y",
        "/tmp/foo/(group)/opt/atoms-demo/x": (  # noqa: S108
            "tmp/foo/(group)server/x"
        ),
        "/Users/bob/project_(v2)/opt/atoms-demo/x": ("home/project_(v2)server/x"),
        f"{WORKSPACE}/app/(group)/Users/alice/x": "app/(group)home/x",
        "file://host/tmp/a/(group)/opt/atoms-demo/x": ("tmp/a/(group)server/x"),
        f"{WORKSPACE}/app/(group)/app/page.jsx": "app/(group)/app/page.jsx",
        "/Users/bob/project_(v2)/home/index": "home/project_(v2)/home/index",
        f"[x]({WORKSPACE}/foo)/tmp/bar": "[x](foo)/tmp/bar",
    }
    for source, expected in cases.items():
        cleaned = sanitizer.sanitize(source)
        assert cleaned == expected
        assert sanitizer.sanitize(cleaned) == cleaned
        if (
            expected != source and "/home/" not in expected and "/tmp/" not in expected  # noqa: S108
        ):
            _assert_no_host_paths(cleaned)
        for split in range(len(source) + 1):
            _assert_split_stream(
                sanitizer,
                source,
                [source[:split], source[split:]],
                check_pieces=False,
                check_joined=False,
            )
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == expected


def test_relative_paths_with_segment_underscore_or_tilde_are_preserved() -> None:
    """Segment-name _/~ adjacency is not treated as Markdown emphasis."""
    sanitizer = _sanitizer()
    for source in (
        "my_folder_/Users/alice/x",
        "my_folder_/opt/atoms-demo/x",
        "foo~/Users/alice/x",
        "relative_dir_/opt/relative",
        "a__b_/Users/alice/x",
        "foo~~bar~/opt/atoms-demo/x",
    ):
        cleaned = sanitizer.sanitize(source)
        assert cleaned == source
        for split in range(len(source) + 1):
            stream = StreamingAssistantPathSanitizer(sanitizer)
            pieces = [
                stream.feed(source[:split]),
                stream.feed(source[split:]),
                stream.flush(),
            ]
            assert "".join(pieces) == source
        char_stream = StreamingAssistantPathSanitizer(sanitizer)
        pieces = [char_stream.feed(char) for char in source]
        pieces.append(char_stream.flush())
        assert "".join(pieces) == source


def test_prompt_guidance_requires_relative_workspace_paths() -> None:
    """Planning, execution, and ordinary prompts carry relative-path guidance."""
    planning = build_harness_prompt("Build a tea shop", turn_kind="planning")
    execution = build_harness_prompt("Build a tea shop", turn_kind="execution")
    ordinary = build_harness_prompt("Build a tea shop")
    assert ordinary == execution
    for prompt in (planning, execution, ordinary):
        for expected in (
            "Always refer to workspace files by workspace-relative paths only",
            "Never write absolute server, workspace, or host paths",
            "`/opt/atoms-demo/...`",
            "`/Users/...`",
            "`/home/...`",
            "`.dsh-home` paths",
            "`[App.jsx](app/src/App.jsx)`",
        ):
            assert expected in prompt
        # Existing #57/#53/#62/#91/#93 guidance remains intact.
        assert "MUST call the `report_progress` tool once" in prompt
        assert "src/lib/atomsData.js" in prompt
        assert "Atoms" not in prompt
    assert "MUST call `propose_plan`" in planning
    assert "This planning turn is READ-ONLY." in planning


async def _raw_db_messages(session_id: str) -> list[tuple[str, str]]:
    engine = create_async_engine(str(settings.db_url))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as db:
            rows = await db.execute(
                select(Message)
                .where(Message.session_id == uuid.UUID(session_id))
                .order_by(Message.created_at.asc(), Message.id.asc()),
            )
            return [
                (message.role.value, message.content)
                for message in rows.scalars().fetchall()
            ]
    finally:
        await engine.dispose()


def _insert_legacy_messages(
    session_id: str, contents: list[tuple[MessageRole, str]]
) -> None:
    async def _insert() -> None:
        engine = create_async_engine(str(settings.db_url))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with factory() as db:
                now = utc_now()
                for offset, (role, content) in enumerate(contents):
                    db.add(
                        Message(
                            id=uuid.uuid4(),
                            session_id=uuid.UUID(session_id),
                            role=role,
                            content=content,
                            turn_id=None,
                            created_at=now + timedelta(seconds=offset),
                        ),
                    )
                await db.commit()
        finally:
            await engine.dispose()

    asyncio.run(_insert())


def test_assistant_paths_sanitized_in_ws_db_and_messages_api(
    isolated_data_dir: Path,
) -> None:
    """One plan turn sanitizes WS deltas/messages, DB rows, and message API."""
    prepare_test_database()
    app, fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = isolated_data_dir / "workspaces" / sid
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "user_message", "text": "assistant-paths"})
            frames = recv_status(ws, "awaiting_plan")

        deltas = "".join(
            str(frame["text"]) for frame in frames if frame["type"] == "assistant_delta"
        )
        assistant_frame = next(
            frame for frame in frames if frame["type"] == "assistant_message"
        )
        assistant_content = assistant_frame["message"]["content"]
        assert deltas == assistant_content
        assert "[App.jsx](app/src/App.jsx)" in assistant_content
        assert "`requirements.md`" in assistant_content
        assert f"data/staging/{sid}/preview.html" in assistant_content
        assert f"https://aether.treezh.com/p/{sid}/" in assistant_content
        assert f"/p/{sid}/" in assistant_content
        assert "/api/health" in assistant_content
        assert "app/src/App.jsx" in assistant_content
        assert "requirements.md" in assistant_content
        for frame in frames:
            _assert_no_host_paths(json.dumps(frame), workspace=workspace)
        assert fake.prompt_key(fake.run_requests[0].prompt) == "assistant-paths"

        db_messages = asyncio.run(_raw_db_messages(sid))
        assert [role for role, _ in db_messages] == ["user", "assistant"]
        assert db_messages[1][1] == assistant_content
        _assert_no_host_paths(db_messages[1][1], workspace=workspace)

        api_messages = get_messages(client, sid)
        assert [message["role"] for message in api_messages] == ["user", "assistant"]
        assert api_messages[1]["content"] == assistant_content
        assert api_messages[1]["id"] == assistant_frame["message"]["id"]
        _assert_no_host_paths(api_messages[1]["content"], workspace=workspace)

        turns_response = client.get(f"/api/sessions/{sid}/turns")
        assert turns_response.status_code == 200
        turns = turns_response.json()["turns"]
        assert len(turns) == 1
        assert turns[0]["status"] == "completed"
        assert turns[0]["plan"]["title"] == "Path check plan"
        assert turns[0]["plan"]["summary"] == (
            "A plan whose text stays unchanged by assistant sanitization."
        )
        _assert_no_host_paths(json.dumps(turns), workspace=workspace)

        session_state = get_session(client, sid)
        assert session_state["status"] == "awaiting_plan"
        assert session_state["last_error"] is None
        _assert_no_host_paths(json.dumps(session_state), workspace=workspace)


def test_assistant_message_history_api_sanitizes_legacy_rows_only_for_assistant(
    isolated_data_dir: Path,
) -> None:
    """Legacy raw assistant rows sanitize on read; user messages stay intact."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = isolated_data_dir / "workspaces" / sid
        legacy_assistant = (
            f"Built [App.jsx]({workspace}/app/src/App.jsx) and "
            f"/opt/atoms-demo/data/workspaces/{sid}/requirements.md."
        )
        user_text = (
            f"Keep my input {workspace}/requirements.md and "
            "/Users/alice/project/file.txt unchanged."
        )
        _insert_legacy_messages(
            sid,
            [(MessageRole.USER, user_text), (MessageRole.ASSISTANT, legacy_assistant)],
        )
        messages = get_messages(client, sid)
        assert [message["role"] for message in messages] == ["user", "assistant"]
        assert messages[0]["content"] == user_text
        assert messages[1]["content"] == (
            "Built [App.jsx](app/src/App.jsx) and requirements.md."
        )
        _assert_no_host_paths(messages[1]["content"], workspace=workspace)


def test_assistant_path_error_flush_is_safe_and_error_behavior_unchanged(
    isolated_data_dir: Path,
) -> None:
    """Error turns flush held path text safely; error text is unchanged."""
    prepare_test_database()
    app, _fake = make_ws_app()
    with authenticated_test_client(app) as client:
        session = create_ws_session(client)
        sid = session["id"]
        workspace = isolated_data_dir / "workspaces" / sid
        with client.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            assert ws.receive_json()["type"] == "ready"
            ws.send_json({"type": "user_message", "text": "assistant-paths-error"})
            frames = recv_status(ws, "failed")

        assert all(frame["type"] != "assistant_message" for frame in frames)
        assert any(frame["type"] == "assistant_delta" for frame in frames)
        joined = "".join(
            str(frame["text"]) for frame in frames if frame["type"] == "assistant_delta"
        )
        assert "Partial [App.jsx](app/src/App.jsx" in joined
        for frame in frames:
            _assert_no_host_paths(json.dumps(frame), workspace=workspace)
        _assert_no_host_paths(joined, workspace=workspace)

        finished = next(frame for frame in frames if frame["type"] == "turn_finished")
        assert finished["finish_reason"] == "error"
        assert finished["error"] == {
            "code": "model_error",
            "message": "Assistant path failure",
        }
        session_state = get_session(client, sid)
        assert session_state["status"] == "failed"
        assert session_state["last_error"] == "Assistant path failure"
        assert [role for role, _ in asyncio.run(_raw_db_messages(sid))] == ["user"]
