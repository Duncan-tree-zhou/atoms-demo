"""Keyless real-SDK fake-SSE tests for context guard and harness hygiene."""

import json
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from atoms_backend.worker.isolation import build_harness_env
from tests.test_plan_sdk import _FakeToolSSEServer
from tests.test_report_progress_sdk import FAKE_MODEL, FAKE_TOKEN, _tool_result_text

BACKEND_ROOT = str(Path(__file__).resolve().parents[1])
SESSION_ID = "11111111-1111-4111-8111-111111111111"
TURN_ID = "22222222-2222-4222-8222-222222222222"
SECRET_TRANSCRIPT_MARKER = "TRANSCRIPT_SECRET_DO_NOT_LEAK"  # noqa: S105
HUGE_END_MARKER = "HUGE_FILE_END_MARKER"


def _run_child_turn(  # noqa: C901
    workspace: Path,
    dsh_home: Path,
    server_url: str,
    prompt: str,
    *,
    session_id: str = SESSION_ID,
    turn_id: str = TURN_ID,
    turn_kind: str = "execution",
    max_durable: int | None = None,
    max_tmp: int | None = None,
    wrapper: str | None = None,
) -> tuple[dict[str, Any], list[str], str]:
    """Run one real harness_child turn against a fake SSE upstream."""
    bootstrap = wrapper or (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from atoms_backend.worker.harness_child import main; main()"
    )
    env = build_harness_env(dsh_home, server_url, FAKE_TOKEN)
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-I", "-c", bootstrap, BACKEND_ROOT],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=str(workspace.parent),
        env=env,
    )
    assert process.stdin is not None and process.stdout is not None
    stderr_text: list[str] = []

    def drain_stderr() -> None:
        assert process.stderr is not None
        stderr_text.append(process.stderr.read())

    stderr_reader = threading.Thread(target=drain_stderr, daemon=True)
    stderr_reader.start()
    start: dict[str, Any] = {
        "type": "start",
        "session_id": session_id,
        "turn_id": turn_id,
        "prompt": prompt,
        "turn_kind": turn_kind,
        "model": FAKE_MODEL,
        "workspace_path": str(workspace),
        "gateway_base_url": server_url,
        "gateway_token": FAKE_TOKEN,
    }
    if max_durable is not None:
        start["harness_durable_state_max_bytes"] = max_durable
    if max_tmp is not None:
        start["harness_tmp_max_bytes"] = max_tmp
    lines: list[str] = []
    result_holder: dict[str, Any] = {}

    def read_lines() -> None:
        assert process.stdout is not None
        for raw_line in process.stdout:
            line = raw_line.strip()
            if not line:
                continue
            lines.append(line)
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and parsed.get("type") == "result":
                result_holder["result"] = parsed
                return

    process.stdin.write(json.dumps(start) + "\n")
    process.stdin.flush()
    reader = threading.Thread(target=read_lines, daemon=True)
    reader.start()
    reader.join(timeout=120)
    if reader.is_alive() or process.poll() is None:
        process.kill()
    process.wait(timeout=10)
    if not process.stdin.closed:
        process.stdin.close()
    stderr_reader.join(timeout=5)
    return result_holder.get("result", {}), lines, "".join(stderr_text)


def _all_tool_results(body: dict[str, Any]) -> list[dict[str, Any]]:
    """Return every tool_result block in a captured model request body."""
    results: list[dict[str, Any]] = []
    for message in body.get("messages", []):
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                results.append(block)
    return results


def _workspace_files_snapshot(workspace: Path) -> list[tuple[str, bytes]]:
    """Snapshot workspace files outside .dsh-home for preservation checks."""
    snapshot: list[tuple[str, bytes]] = []
    for path in sorted(workspace.rglob("*")):
        if path.is_dir() or path.is_symlink():
            continue
        relative = path.relative_to(workspace)
        if relative.parts and relative.parts[0] == ".dsh-home":
            continue
        snapshot.append((str(relative), path.read_bytes()))
    return snapshot


def _seed_workspace(tmp_path: Path) -> tuple[Path, Path]:
    """Build a workspace with sensitive/cache trees, source files, and huge files."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "requirements.md").write_text(
        "Build a tea shop\nneedle in requirements\n",
        encoding="utf-8",
    )
    (workspace / "publish.json").write_text('{"session_id":"s"}\n', encoding="utf-8")
    (workspace / "logs").mkdir()
    (workspace / "logs" / "build.log").write_text("needle log\n", encoding="utf-8")
    source_dir = workspace / "app" / "src"
    source_dir.mkdir(parents=True)
    (source_dir / "App.jsx").write_text(
        "export default function App() { return <div>needle</div> }\n",
        encoding="utf-8",
    )
    generated = source_dir / "generated"
    generated.mkdir()
    for index in range(140):
        (generated / f"file_{index:03d}.js").write_text(
            f"export const value = 'needle-{index}';\n",
            encoding="utf-8",
        )
    huge = source_dir / "huge.txt"
    huge.write_text(
        "".join(f"line {index:05d} filler text\n" for index in range(1, 20_000))
        + f"line 20000 {HUGE_END_MARKER}\n",
        encoding="utf-8",
    )
    node_modules = workspace / "app" / "node_modules" / "pkg"
    node_modules.mkdir(parents=True)
    for index in range(120):
        (node_modules / f"dep_{index:03d}.js").write_text(
            "needle node_modules\n",
            encoding="utf-8",
        )
    git_dir = workspace / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("needle git config\n", encoding="utf-8")
    dist = workspace / "app" / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html>needle dist</html>\n", encoding="utf-8")
    dsh_session = workspace / ".dsh-home" / "sessions" / "project" / "session-1"
    dsh_session.mkdir(parents=True)
    (dsh_session / "session.v4.jsonl.zstd").write_text(
        f"{SECRET_TRANSCRIPT_MARKER} needle transcript\n",
        encoding="utf-8",
    )
    dsh_home = workspace / ".dsh-home"
    for path in (dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(mode=0o700, exist_ok=True)
    return workspace, dsh_home


def test_real_sdk_context_guard_filters_and_caps_model_visible_results(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """Model-visible glob/grep/read are excluded, capped, summarized, and safe."""
    workspace, dsh_home = _seed_workspace(tmp_path)
    calls: list[tuple[str, dict[str, Any]]] = [
        ("glob", {"pattern": "*"}),
        ("glob", {"pattern": "App.jsx", "path": "app/src"}),
        ("grep", {"pattern": "needle"}),
        ("grep", {"pattern": "tea shop"}),
        ("grep", {"pattern": "needle", "path": "app/src/App.jsx"}),
        ("read", {"file_path": "app/src/huge.txt"}),
        ("read", {"file_path": "app/src/huge.txt", "offset": 19995, "limit": 10}),
        (
            "read",
            {"file_path": ".dsh-home/sessions/project/session-1/session.v4.jsonl.zstd"},
        ),
        ("glob", {"pattern": "*", "path": ".git"}),
        ("grep", {"pattern": "needle", "path": "app/node_modules"}),
    ]
    with _FakeToolSSEServer(calls, "Guard captured") as server:
        result, _lines, stderr = _run_child_turn(
            workspace,
            dsh_home,
            server.url,
            "Build a tea shop with scoped tools",
        )
        requests = server.requests
    assert result == {
        "type": "result",
        "outcome": "completed",
        "final_text": "Guard captured",
    }
    assert "event=harness_state_soft_reset" not in stderr
    assert len(requests) == len(calls) + 1
    first_request = requests[0]
    assert "Scope `glob`, `grep`, and `read` to `app/` or specific source paths" in (
        json.dumps(first_request.get("messages"))
    )
    assert "Write files incrementally and modularly" in json.dumps(first_request)
    assert "`pnpm build`" in json.dumps(first_request)

    final_body = requests[-1]
    results = _all_tool_results(final_body)
    assert len(results) == len(calls)
    (
        glob_result,
        scoped_glob_result,
        grep_result,
        requirements_grep_result,
        scoped_grep_result,
        huge_read_result,
        ranged_read_result,
        internal_read_result,
        glob_internal_result,
        grep_internal_result,
    ) = results

    # glob *: app source paths remain, internal/cache trees are excluded and capped.
    glob_text = _tool_result_text(glob_result)
    assert glob_result.get("is_error") is False
    assert "app/src/" in glob_text
    assert "app/src/App.jsx" in glob_text or "app/src/generated/" in glob_text
    for forbidden in (
        ".dsh-home",
        "node_modules",
        ".git",
        "dist/index.html",
        "logs/build.log",
        SECRET_TRANSCRIPT_MARKER,
        "dep_000.js",
    ):
        assert forbidden not in glob_text
    assert "internal/cache paths excluded" in glob_text
    assert "paths shown" in glob_text and "more paths omitted" in glob_text
    assert "scope glob to app/" in glob_text
    assert len(glob_text.encode("utf-8")) <= 13_000
    assert len(glob_text.splitlines()) <= 103
    assert len(glob_text.splitlines()) < 140

    # A scoped glob preserves normal source discovery.
    scoped_glob_text = _tool_result_text(scoped_glob_result)
    assert scoped_glob_result.get("is_error") is False
    assert scoped_glob_text == "app/src/App.jsx"

    # grep from root excludes cache/internal matches and caps matched results.
    grep_text = _tool_result_text(grep_result)
    assert grep_result.get("is_error") is False
    assert "app/src/" in grep_text
    for forbidden in (
        "node_modules",
        ".dsh-home",
        ".git",
        "logs/build.log",
        "dist/index.html",
        SECRET_TRANSCRIPT_MARKER,
    ):
        assert forbidden not in grep_text
    assert "internal/cache matches excluded" in grep_text
    assert "matches shown" in grep_text and "more matches omitted" in grep_text
    assert "scope grep to app/" in grep_text
    assert len(grep_text.encode("utf-8")) <= 13_000

    requirements_grep_text = _tool_result_text(requirements_grep_result)
    assert requirements_grep_result.get("is_error") is False
    assert requirements_grep_text == (
        "Found 1 match\n\nrequirements.md\nLine 1: Build a tea shop"
    )

    # A scoped grep preserves the normal found-count format.
    scoped_grep_text = _tool_result_text(scoped_grep_result)
    assert scoped_grep_result.get("is_error") is False
    assert scoped_grep_text == (
        "Found 1 match\n\napp/src/App.jsx\nLine 1: "
        "export default function App() { return <div>needle</div> }"
    )

    # A huge read is capped with a summary, while offset/limit still works.
    huge_read_text = _tool_result_text(huge_read_result)
    assert huge_read_result.get("is_error") is False
    assert "Output capped by context guard" in huge_read_text
    assert "Use offset and limit to read narrower ranges" in huge_read_text
    assert "line 00001 filler text" in huge_read_text
    assert HUGE_END_MARKER not in huge_read_text
    assert len(huge_read_text.encode("utf-8")) <= 17_000
    ranged_read_text = _tool_result_text(ranged_read_result)
    assert ranged_read_result.get("is_error") is False
    assert HUGE_END_MARKER in ranged_read_text
    assert "Showing lines" not in ranged_read_text

    # Direct internal/cache access is refused with clear guidance.
    for blocked in (
        internal_read_result,
        glob_internal_result,
        grep_internal_result,
    ):
        assert blocked.get("is_error") is True
        blocked_text = _tool_result_text(blocked)
        assert "excluded internal or cache path" in blocked_text
        assert SECRET_TRANSCRIPT_MARKER not in blocked_text
        assert "app/" in blocked_text or "workspace" in blocked_text
    assert SECRET_TRANSCRIPT_MARKER not in json.dumps(final_body)

    # Guard prevented listing spills and turn cleanup left tmp spill-free.
    assert not (workspace / ".dsh-home" / "tmp").exists() or not list(
        (workspace / ".dsh-home" / "tmp").glob("dsh-spill-*")
    )
    assert not list((dsh_home / "tmp").glob("dsh-spill-*"))
    assert (workspace / ".dsh-home" / "tmp").is_dir()
    assert (workspace / ".dsh-home" / "sessions" / "project" / "session-1").is_dir()


def test_real_sdk_context_guard_blocks_giant_inline_payloads(
    tmp_path: Path,
) -> None:
    """Giant write/apply_patch payloads and internal patch targets are refused."""
    workspace, dsh_home = _seed_workspace(tmp_path)
    huge_patch = (
        "*** Begin Patch\n*** Add File: app/src/too-big.txt\n"
        + ("+value\n" * 20_000)
        + "*** End Patch\n"
    )
    calls: list[tuple[str, dict[str, Any]]] = [
        (
            "write",
            {"file_path": "app/src/small.js", "content": "export const x = 1;\n"},
        ),
        (
            "write",
            {"file_path": "app/src/too-big.js", "content": "x" * 70_000},
        ),
        ("apply_patch", {"input": huge_patch}),
        (
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n*** Add File: .dsh-home/evil.txt\n"
                    "+owned\n*** End Patch\n"
                ),
            },
        ),
    ]
    with _FakeToolSSEServer(calls, "Payloads captured") as server:
        result, _lines, _stderr = _run_child_turn(
            workspace,
            dsh_home,
            server.url,
            "Build a tea shop",
        )
        requests = server.requests
    assert result == {
        "type": "result",
        "outcome": "completed",
        "final_text": "Payloads captured",
    }
    results = _all_tool_results(requests[-1])
    assert len(results) == 4
    assert results[0].get("is_error") is False
    assert (workspace / "app" / "src" / "small.js").read_text(
        encoding="utf-8",
    ) == "export const x = 1;\n"
    assert not (workspace / "app" / "src" / "too-big.js").exists()
    assert not (workspace / "app" / "src" / "too-big.txt").exists()
    assert not (workspace / ".dsh-home" / "evil.txt").exists()
    for refused, expected in (
        (results[1], "write payload is 70000 bytes (limit 65536)"),
        (results[2], "apply_patch payload"),
        (results[3], "inside an excluded internal or cache path"),
    ):
        assert refused.get("is_error") is True
        text = _tool_result_text(refused)
        assert expected in text
    assert not list((workspace / ".dsh-home" / "tmp").glob("dsh-spill-*"))


def test_real_sdk_context_guard_unavailable_falls_back_bounded_and_cleans_spill(
    tmp_path: Path,
) -> None:
    """A missing guard asset still runs a bounded turn with prompt guidance."""
    workspace, dsh_home = _seed_workspace(tmp_path)
    missing_asset = tmp_path / "missing-context-guard.mjs"
    wrapper = (
        "import sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {BACKEND_ROOT!r})\n"
        "from atoms_backend.worker import context_guard_plugin\n"
        f"context_guard_plugin.PLUGIN_ASSET_PATH = Path({str(missing_asset)!r})\n"
        "from atoms_backend.worker.harness_child import main\n"
        "main()\n"
    )
    calls = [("glob", {"pattern": "*"})]
    with _FakeToolSSEServer(calls, "Fallback captured") as server:
        result, _lines, _stderr = _run_child_turn(
            workspace,
            dsh_home,
            server.url,
            "Build a tea shop without guard patch",
            wrapper=wrapper,
        )
        requests = server.requests
    assert result == {
        "type": "result",
        "outcome": "completed",
        "final_text": "Fallback captured",
    }
    first_body = json.dumps(requests[0])
    assert (
        "Scope `glob`, `grep`, and `read` to `app/` or specific source paths"
        in first_body
    )
    assert "Write files incrementally and modularly" in first_body
    glob_text = _tool_result_text(_all_tool_results(requests[-1])[0])
    # Built-in SDK caps still bound the unguarded listing (no 798 KB dump).
    assert len(glob_text.encode("utf-8")) <= 30_000
    assert "Showing 100 of" in glob_text or "more paths omitted" in glob_text
    assert "dsh-spill-" in glob_text or "stored at" in glob_text
    assert not list((workspace / ".dsh-home" / "tmp").glob("dsh-spill-*"))


def test_real_sdk_soft_reset_oversized_transcript_preserves_workspace_and_resumes(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """Under-bound resumes work; oversized transcript/subagent state resets safely."""
    workspace, dsh_home = _seed_workspace(tmp_path)
    # Remove seeded session state so the first turn starts clean.
    shutil.rmtree(dsh_home / "sessions")
    session_dir_root = dsh_home / "sessions"
    marker = dsh_home / ".atoms-session"
    first = "first prompt token FIRST_PROMPT_MARKER"
    second = "second prompt token SECOND_PROMPT_MARKER"
    third = "third prompt token THIRD_PROMPT_MARKER"
    fourth = "fourth prompt token FOURTH_PROMPT_MARKER"

    with _FakeToolSSEServer([], "First done") as server:
        result1, _, stderr1 = _run_child_turn(
            workspace,
            dsh_home,
            server.url,
            first,
        )
        requests1 = server.requests
    assert result1["final_text"] == "First done"
    assert first in json.dumps(requests1[0])
    assert marker.exists()
    assert list(session_dir_root.rglob("session.v4.jsonl.zstd"))
    assert "event=harness_state_soft_reset" not in stderr1
    assert not list((dsh_home / "tmp").glob("dsh-spill-*"))

    with _FakeToolSSEServer([], "Second done") as server:
        result2, _, stderr2 = _run_child_turn(
            workspace,
            dsh_home,
            server.url,
            second,
        )
        requests2 = server.requests
    assert result2["final_text"] == "Second done"
    resumed_body = json.dumps(requests2[0])
    assert second in resumed_body
    assert first in resumed_body
    assert "First done" in resumed_body
    assert "event=harness_state_soft_reset" not in stderr2

    transcript_files = sorted(session_dir_root.rglob("session.v4.jsonl.zstd"))
    assert transcript_files
    old_secret = "OLD_TRANSCRIPT_SECRET_MARKER"  # noqa: S105
    transcript_files[0].write_text(
        old_secret + ("x" * 600_000),
        encoding="utf-8",
    )
    subagent_dir = (
        session_dir_root
        / transcript_files[0].relative_to(session_dir_root).parts[0]
        / "subagent-child"
    )
    subagent_dir.mkdir(parents=True, exist_ok=True)
    (subagent_dir / "session.v4.jsonl.zstd").write_text(
        old_secret + ("y" * 500_000),
        encoding="utf-8",
    )
    cache_dir = dsh_home / "storages" / "session_projcache" / "sessions"
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "old.json").write_text(old_secret, encoding="utf-8")
    snapshot_before = _workspace_files_snapshot(workspace)

    with _FakeToolSSEServer([], "Third done") as server:
        result3, _, stderr3 = _run_child_turn(
            workspace,
            dsh_home,
            server.url,
            third,
        )
        requests3 = server.requests
    assert result3["final_text"] == "Third done"
    fresh_body = json.dumps(requests3[0])
    assert third in fresh_body
    assert first not in fresh_body
    assert second not in fresh_body
    assert old_secret not in fresh_body
    assert "event=harness_state_soft_reset" in stderr3
    assert "durable_bytes=" in stderr3
    assert "threshold_bytes=1048576" in stderr3
    assert old_secret not in stderr3
    assert first not in stderr3
    assert not subagent_dir.exists()
    assert not (cache_dir / "old.json").exists()
    assert list(session_dir_root.rglob("session.v4.jsonl.zstd"))
    assert marker.exists()
    assert _workspace_files_snapshot(workspace) == snapshot_before
    assert not list((dsh_home / "tmp").glob("dsh-spill-*"))

    with _FakeToolSSEServer([], "Fourth done") as server:
        result4, _, stderr4 = _run_child_turn(
            workspace,
            dsh_home,
            server.url,
            fourth,
        )
        requests4 = server.requests
    assert result4["final_text"] == "Fourth done"
    post_reset_body = json.dumps(requests4[0])
    assert third in post_reset_body
    assert fourth in post_reset_body
    assert "event=harness_state_soft_reset" not in stderr4
    assert _workspace_files_snapshot(workspace) == snapshot_before

    # Configured threshold override also triggers a safe soft reset.
    with _FakeToolSSEServer([], "Fifth done") as server:
        result5, _, stderr5 = _run_child_turn(
            workspace,
            dsh_home,
            server.url,
            "fifth prompt token FIFTH_PROMPT_MARKER",
            max_durable=1,
        )
        requests5 = server.requests
    assert result5["final_text"] == "Fifth done"
    fifth_body = json.dumps(requests5[0])
    assert "FIFTH_PROMPT_MARKER" in fifth_body
    assert fourth not in fifth_body
    assert "event=harness_state_soft_reset" in stderr5
    assert "threshold_bytes=1" in stderr5
    assert _workspace_files_snapshot(workspace) == snapshot_before
