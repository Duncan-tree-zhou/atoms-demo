"""Keyless real-SDK fake-SSE tests for context guard and harness hygiene."""

import base64
import json
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from pytest import MonkeyPatch

from atoms_backend.worker import context_guard_plugin
from atoms_backend.worker.isolation import build_harness_env
from tests.test_plan_sdk import _FakeToolSSEServer
from tests.test_report_progress_sdk import (
    FAKE_MODEL,
    FAKE_TOKEN,
    _clear_proxy_env,
    _tool_result_text,
)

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


def _run_direct_guard_calls(
    workspace: Path,
    dsh_home: Path,
    monkeypatch: MonkeyPatch,
    calls: list[tuple[str, dict[str, Any]]],
    final_text: str,
    *,
    session_id: str = "direct-guard-session",
) -> tuple[Any, list[dict[str, Any]]]:
    """Run a direct real-SDK turn with the context guard patch and return requests."""
    from deepseek_harness import DeepSeekHarness

    _clear_proxy_env(monkeypatch)
    patch, reason = context_guard_plugin.create_context_guard_patch(
        workspace_path=workspace,
    )
    assert reason is None and patch is not None
    for path in (dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = {
        "DSH_HOME": str(dsh_home),
        "HOME": str(dsh_home),
        "TMPDIR": str(dsh_home / "tmp"),
        "XDG_CACHE_HOME": str(dsh_home / ".cache"),
        "DSH_TELEMETRY_DISABLED": "1",
        "DSH_PERMISSION_MODE": "danger-full-access",
        "DEEPSEEK_BASE_URL": "",
        "DEEPSEEK_API_KEY": FAKE_TOKEN,
        "ATOMS_TURN_MODE": "execution",
    }
    try:
        with _FakeToolSSEServer(calls, final_text) as server:
            env["DEEPSEEK_BASE_URL"] = server.url
            with DeepSeekHarness(
                provider="deepseek-official",
                model=FAKE_MODEL,
                cwd=str(workspace),
                dsh_home=str(dsh_home),
                patches=(str(patch),),
                env=env,
                api_key=FAKE_TOKEN,
                base_url=server.url,
                request_timeout_seconds=60,
            ) as harness:
                result = harness.run("Build a tea shop", session_id=session_id)
            requests = server.requests
    finally:
        context_guard_plugin.cleanup_context_guard_patch(patch)
    return result, requests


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
        (results[3], "excluded internal/cache path"),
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


def test_real_sdk_context_guard_blocks_apply_patch_crlf_whitespace_and_multifile(
    tmp_path: Path,
) -> None:
    """CRLF, leading whitespace, delete, move, and multi-file patch bypasses fail."""
    workspace, dsh_home = _seed_workspace(tmp_path)
    seed_file = dsh_home / "seed-delete.txt"
    seed_file.write_text("seed delete content\n", encoding="utf-8")
    hooks_dir = workspace / ".git" / "hooks"
    hooks_dir.mkdir(parents=True)
    app_file = workspace / "app" / "src" / "App.jsx"
    app_original = app_file.read_text(encoding="utf-8")
    build_log = workspace / "logs" / "build.log"
    log_original = build_log.read_text(encoding="utf-8")
    crlf = "\r\n"
    calls: list[tuple[str, dict[str, Any]]] = [
        (
            "apply_patch",
            {
                "input": (
                    f"*** Begin Patch{crlf}*** Add File: .dsh-home/crlf-added.txt"
                    f"{crlf}+owned{crlf}*** End Patch{crlf}"
                ),
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    f"*** Begin Patch{crlf}*** Update File: .dsh-home/seed-delete.txt"
                    f"{crlf}@@{crlf}-seed delete content{crlf}+changed"
                    f"{crlf}*** End Patch{crlf}"
                ),
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    f"*** Begin Patch{crlf}*** Delete File: .dsh-home/seed-delete.txt"
                    f"{crlf}*** End Patch{crlf}"
                ),
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    f"*** Begin Patch{crlf}*** Add File: .git/hooks/pre-commit"
                    f"{crlf}+owned{crlf}*** End Patch{crlf}"
                ),
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    f"*** Begin Patch{crlf}*** Add File: logs/evil.log"
                    f"{crlf}+owned{crlf}*** End Patch{crlf}"
                ),
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n*** Update File: app/src/App.jsx\n"
                    "*** Move to: .dsh-home/moved.txt\r\n@@\n"
                    "-export default function App() { return <div>needle</div> }\n"
                    "+export default function App() { return null }\n*** End Patch\n"
                ),
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n  *** Add File: .dsh-home/indented.txt\n"
                    "+x\n*** End Patch\n"
                ),
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n*** Add File: app/src/ok-multi.txt\n+ok\n"
                    "*** Add File: .dsh-home/multi-bad.txt\n+bad\n*** End Patch\n"
                ),
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n*** Add File: app/src/good.txt\n+ok\n"
                    "*** End Patch\n"
                ),
            },
        ),
    ]
    with _FakeToolSSEServer(calls, "Patch guards captured") as server:
        result, _lines, _stderr = _run_child_turn(
            workspace,
            dsh_home,
            server.url,
            "Build a tea shop",
        )
        requests = server.requests
    assert result["final_text"] == "Patch guards captured"
    results = _all_tool_results(requests[-1])
    assert len(results) == len(calls)
    for index, refused in enumerate(results[:-1]):
        assert refused.get("is_error") is True, index
        text = _tool_result_text(refused)
        assert "Refused:" in text, (index, text)
        assert "patch target" in text, (index, text)
    assert results[-1].get("is_error") is False, _tool_result_text(results[-1])

    assert not (dsh_home / "crlf-added.txt").exists()
    assert seed_file.read_text(encoding="utf-8") == "seed delete content\n"
    assert not (hooks_dir / "pre-commit").exists()
    assert build_log.read_text(encoding="utf-8") == log_original
    assert not (dsh_home / "moved.txt").exists()
    assert not (workspace / "app" / "src" / "moved.txt").exists()
    assert app_file.read_text(encoding="utf-8") == app_original
    assert not (dsh_home / "indented.txt").exists()
    assert not (workspace / "app" / "src" / "ok-multi.txt").exists()
    assert not (dsh_home / "multi-bad.txt").exists()
    assert (workspace / "app" / "src" / "good.txt").read_text(
        encoding="utf-8",
    ) == "ok\n"


def test_real_sdk_context_guard_blocks_traversal_and_symlink_escapes(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Spill `..` traversal and symlink read/write/edit/apply_patch escapes fail."""
    workspace, dsh_home = _seed_workspace(tmp_path)
    spill_file = (
        dsh_home / "tmp" / "dsh-spill-known" / "session-aaaaaaaaaaaa" / "out.txt"
    )
    spill_file.parent.mkdir(parents=True)
    spill_file.write_text("SPILL_RECOVERABLE_MARKER\n", encoding="utf-8")
    cache_file = dsh_home / "storages" / "session_projcache" / "sessions" / "cache.json"
    cache_file.parent.mkdir(parents=True)
    cache_file.write_text(
        f"SECRET_PROJECTION_CACHE {SECRET_TRANSCRIPT_MARKER}\n",
        encoding="utf-8",
    )
    transcript = (
        dsh_home / "sessions" / "project" / "session-1" / "session.v4.jsonl.zstd"
    )
    transcript_original = transcript.read_text(encoding="utf-8")
    outside_file = tmp_path / "outside-secret.txt"
    outside_file.write_text("OUTSIDE_SECRET_MARKER\n", encoding="utf-8")
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir()
    (outside_dir / "nested.txt").write_text(
        "OUTSIDE_SECRET_MARKER\n",
        encoding="utf-8",
    )
    link_session = workspace / "app" / "src" / "link_session.zst"
    link_session.symlink_to(
        "../../.dsh-home/sessions/project/session-1/session.v4.jsonl.zstd"
    )
    link_outside = workspace / "app" / "src" / "link_outside.txt"
    link_outside.symlink_to(outside_file)
    link_dir = workspace / "app" / "src" / "link_dir"
    link_dir.symlink_to(outside_dir)
    dangling_target = tmp_path / "dangling-created.txt"
    link_dangling = workspace / "app" / "src" / "dangling-outside.txt"
    link_dangling.symlink_to(dangling_target)
    app_original = (workspace / "app" / "src" / "App.jsx").read_text(
        encoding="utf-8",
    )
    calls: list[tuple[str, dict[str, Any]]] = [
        (
            "read",
            {"file_path": ".dsh-home/tmp/dsh-spill-known/session-aaaaaaaaaaaa/out.txt"},
        ),
        (
            "read",
            {
                "file_path": (
                    ".dsh-home/tmp/dsh-spill-known/../../sessions/project/"
                    "session-1/session.v4.jsonl.zstd"
                ),
            },
        ),
        (
            "read",
            {
                "file_path": (
                    ".dsh-home/tmp/dsh-spill-known/../../storages/"
                    "session_projcache/sessions/cache.json"
                ),
            },
        ),
        (
            "read",
            {
                "file_path": str(
                    workspace
                    / ".dsh-home"
                    / "tmp"
                    / "dsh-spill-known"
                    / ".."
                    / ".."
                    / "sessions"
                    / "project"
                    / "session-1"
                    / "session.v4.jsonl.zstd",
                ),
            },
        ),
        ("read", {"file_path": "app/src/link_session.zst"}),
        ("read", {"file_path": "app/src/link_outside.txt"}),
        ("read", {"file_path": "app/src/link_dir/nested.txt"}),
        ("glob", {"pattern": "*", "path": "app/src/link_dir"}),
        (
            "edit",
            {
                "file_path": "app/src/link_session.zst",
                "old_string": SECRET_TRANSCRIPT_MARKER,
                "new_string": "PWNED_BY_EDIT",
            },
        ),
        (
            "write",
            {
                "file_path": "app/src/link_session.zst",
                "content": "PWNED_BY_WRITE\n",
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n*** Update File: app/src/link_session.zst\n"
                    "@@\n-SYMLINK_PATCH_OLD\n+SYMLINK_PATCH_NEW\n*** End Patch\n"
                ),
            },
        ),
        (
            "write",
            {"file_path": "app/src/dangling-outside.txt", "content": "DANGLING\n"},
        ),
        (
            "write",
            {"file_path": "app/src/link_dir/newfile.txt", "content": "OUTSIDE\n"},
        ),
        (
            "edit",
            {
                "file_path": "app/src/link_dir/nested.txt",
                "old_string": "OUTSIDE_SECRET_MARKER",
                "new_string": "OUTSIDE_EDIT",
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n*** Add File: app/src/link_dir/patch-new.txt\n"
                    "+OUTSIDE_PATCH\n*** End Patch\n"
                ),
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n*** Update File: app/src/App.jsx\n"
                    "*** Move to: app/src/link_dir/moved.txt\n@@\n"
                    "-export default function App() { return <div>needle</div> }\n"
                    "+export default function App() { return <div>needle2</div> }\n"
                    "*** End Patch\n"
                ),
            },
        ),
        ("grep", {"pattern": "OUTSIDE", "path": "app/src/link_dir"}),
    ]
    from deepseek_harness import DeepSeekHarness

    _clear_proxy_env(monkeypatch)
    patch, reason = context_guard_plugin.create_context_guard_patch(
        workspace_path=workspace,
    )
    assert reason is None and patch is not None
    for path in (dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    env = {
        "DSH_HOME": str(dsh_home),
        "HOME": str(dsh_home),
        "TMPDIR": str(dsh_home / "tmp"),
        "XDG_CACHE_HOME": str(dsh_home / ".cache"),
        "DSH_TELEMETRY_DISABLED": "1",
        "DSH_PERMISSION_MODE": "danger-full-access",
        "DEEPSEEK_BASE_URL": "",
        "DEEPSEEK_API_KEY": FAKE_TOKEN,
        "ATOMS_TURN_MODE": "execution",
    }
    try:
        with _FakeToolSSEServer(calls, "Traversal captured") as server:
            env["DEEPSEEK_BASE_URL"] = server.url
            with DeepSeekHarness(
                provider="deepseek-official",
                model=FAKE_MODEL,
                cwd=str(workspace),
                dsh_home=str(dsh_home),
                patches=(str(patch),),
                env=env,
                api_key=FAKE_TOKEN,
                base_url=server.url,
                request_timeout_seconds=60,
            ) as harness:
                result = harness.run("Build a tea shop", session_id="traversal-session")
            requests = server.requests
    finally:
        context_guard_plugin.cleanup_context_guard_patch(patch)
    assert result.finish_reason == "completed"
    assert result.final_response == "Traversal captured"
    final_body = requests[-1]
    results = _all_tool_results(final_body)
    assert len(results) == len(calls)
    assert results[0].get("is_error") is False
    assert "SPILL_RECOVERABLE_MARKER" in _tool_result_text(results[0])
    for index, refused in enumerate(results[1:], start=1):
        assert refused.get("is_error") is True, index
        text = _tool_result_text(refused)
        assert "Refused:" in text, (index, text)
        assert "PWNED" not in text
    result_texts = "\n".join(_tool_result_text(block) for block in results)
    assert SECRET_TRANSCRIPT_MARKER not in result_texts
    assert "SPILL_RECOVERABLE_MARKER" in result_texts
    assert "OUTSIDE_SECRET_MARKER" not in result_texts
    assert transcript.read_text(encoding="utf-8") == transcript_original
    assert "PWNED" not in transcript.read_text(encoding="utf-8")
    assert outside_file.read_text(encoding="utf-8") == "OUTSIDE_SECRET_MARKER\n"
    assert (outside_dir / "nested.txt").read_text(
        encoding="utf-8",
    ) == "OUTSIDE_SECRET_MARKER\n"
    assert sorted(path.name for path in outside_dir.iterdir()) == ["nested.txt"]
    assert not dangling_target.exists()
    assert link_dangling.is_symlink()
    assert (workspace / "app" / "src" / "App.jsx").read_text(
        encoding="utf-8",
    ) == app_original
    assert link_session.is_symlink()
    assert link_outside.is_symlink()


def test_real_sdk_context_guard_counts_all_edit_payload_fields(tmp_path: Path) -> None:
    """Edit limits count old_string + new_string total UTF-8 bytes."""
    workspace, dsh_home = _seed_workspace(tmp_path)
    target = workspace / "app" / "src" / "edit-target.txt"
    giant_old = "OLD_START " + ("Z" * 45_000) + " OLD_END"
    target.write_text(giant_old + "\n", encoding="utf-8")
    small_edit = workspace / "app" / "src" / "edit-small.txt"
    small_edit.write_text("hello old world\n", encoding="utf-8")
    calls: list[tuple[str, dict[str, Any]]] = [
        (
            "edit",
            {
                "file_path": "app/src/edit-target.txt",
                "old_string": giant_old,
                "new_string": "SMALL",
            },
        ),
        (
            "edit",
            {
                "file_path": "app/src/edit-target.txt",
                "old_string": "OLD_START",
                "new_string": "N" * 40_000,
            },
        ),
        (
            "edit",
            {
                "file_path": "app/src/edit-target.txt",
                "old_string": "O" * 20_000,
                "new_string": "N" * 20_000,
            },
        ),
        (
            "edit",
            {
                "file_path": "app/src/edit-target.txt",
                "old_string": "é" * 17_000,
                "new_string": "x",
            },
        ),
        (
            "edit",
            {
                "file_path": "app/src/edit-small.txt",
                "old_string": "hello old world",
                "new_string": "hello new world",
            },
        ),
    ]
    with _FakeToolSSEServer(calls, "Edit limits captured") as server:
        result, _lines, _stderr = _run_child_turn(
            workspace,
            dsh_home,
            server.url,
            "Build a tea shop",
        )
        requests = server.requests
    assert result["final_text"] == "Edit limits captured"
    results = _all_tool_results(requests[-1])
    assert len(results) == len(calls)
    for index, refused in enumerate(results[:-1]):
        assert refused.get("is_error") is True, index
        text = _tool_result_text(refused)
        assert "edit payload" in text and "limit 32768" in text, (index, text)
    assert results[-1].get("is_error") is False, _tool_result_text(results[-1])
    assert target.read_text(encoding="utf-8") == giant_old + "\n"
    assert small_edit.read_text(encoding="utf-8") == "hello new world\n"


def test_real_sdk_planning_turn_with_context_guard_keeps_guard_semantics(
    tmp_path: Path,
) -> None:
    """Planning guard allowlist/control tools stay intact with context guard loaded."""
    workspace, dsh_home = _seed_workspace(tmp_path)
    plan_args = {
        "title": "Tea shop plan",
        "summary": "Build a simple tea shop page.",
        "steps": [{"id": "build", "title": "Build page", "detail": None}],
    }
    calls: list[tuple[str, dict[str, Any]]] = [
        ("write", {"file_path": "app/src/blocked.txt", "content": "blocked"}),
        ("glob", {"pattern": "*"}),
        ("read", {"file_path": "requirements.md"}),
        (
            "read",
            {"file_path": ".dsh-home/sessions/project/session-1/session.v4.jsonl.zstd"},
        ),
        ("grep", {"pattern": "tea shop"}),
        (
            "report_progress",
            {
                "stage": "planning",
                "title": "Planning the tea shop",
                "plan": [{"id": "a", "label": "Inspect", "status": "in_progress"}],
            },
        ),
        ("propose_plan", plan_args),
    ]
    with _FakeToolSSEServer(calls, "Planning guard captured") as server:
        result, lines, _stderr = _run_child_turn(
            workspace,
            dsh_home,
            server.url,
            "Build a tea shop",
            turn_kind="planning",
        )
        requests = server.requests
    assert result == {
        "type": "result",
        "outcome": "completed",
        "final_text": "Planning guard captured",
    }
    parsed_lines = [json.loads(line) for line in lines if line.strip()]
    plans = [line for line in parsed_lines if line.get("type") == "plan"]
    assert plans == [
        {
            "type": "plan",
            "title": "Tea shop plan",
            "summary": "Build a simple tea shop page.",
            "steps": [{"id": "build", "title": "Build page", "detail": None}],
        },
    ]
    public_calls = [
        line["name"] for line in parsed_lines if line.get("type") == "tool_call"
    ]
    public_results = [
        line["name"] for line in parsed_lines if line.get("type") == "tool_result"
    ]
    assert "write" not in public_calls
    assert "write" not in public_results
    assert "propose_plan" not in public_calls
    assert "report_progress" not in public_calls
    assert "glob" in public_calls and "grep" in public_calls
    assert "glob" in public_results and "grep" in public_results
    results = _all_tool_results(requests[-1])
    assert len(results) == len(calls)
    blocked_write = results[0]
    assert blocked_write.get("is_error") is True
    assert "not allowed in planning mode" in _tool_result_text(blocked_write)
    assert not (workspace / "app" / "src" / "blocked.txt").exists()
    glob_text = _tool_result_text(results[1])
    assert results[1].get("is_error") is False
    assert "internal/cache paths excluded" in glob_text
    assert "app/src/" in glob_text
    assert ".dsh-home" not in glob_text
    assert "node_modules" not in glob_text
    assert len(glob_text.encode("utf-8")) <= 13_000
    read_text = _tool_result_text(results[2])
    assert results[2].get("is_error") is False
    assert "Build a tea shop" in read_text
    internal_read = results[3]
    assert internal_read.get("is_error") is True
    assert "excluded internal or cache path" in _tool_result_text(internal_read)
    assert SECRET_TRANSCRIPT_MARKER not in _tool_result_text(internal_read)
    grep_text = _tool_result_text(results[4])
    assert results[4].get("is_error") is False
    assert "requirements.md" in grep_text
    assert _tool_result_text(results[5]) == '{"ok":true}'
    assert results[5].get("is_error") is False
    assert _tool_result_text(results[6]) == '{"ok":true}'
    assert results[6].get("is_error") is False
    first_body = json.dumps(requests[0])
    assert (
        "Scope `glob`, `grep`, and `read` to `app/` or specific source paths"
        in first_body
    )
    assert "MUST call `propose_plan`" in first_body
    assert not list((dsh_home / "tmp").glob("dsh-spill-*"))


def test_real_sdk_context_guard_blocks_symlink_plus_dotdot_all_tools(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Symlink component before `..` cannot bypass any guarded tool path."""
    workspace, dsh_home = _seed_workspace(tmp_path)
    transcript = (
        dsh_home / "sessions" / "project" / "session-1" / "session.v4.jsonl.zstd"
    )
    transcript_original = transcript.read_text(encoding="utf-8")
    cache_file = dsh_home / "storages" / "session_projcache" / "sessions" / "cache.json"
    cache_file.parent.mkdir(parents=True)
    cache_file.write_text(
        f"SECRET_PROJECTION_CACHE {SECRET_TRANSCRIPT_MARKER}\n",
        encoding="utf-8",
    )
    cache_original = cache_file.read_text(encoding="utf-8")
    png_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
        "+A8AAQUBAScY42YAAAAASUVORK5CYII=",
    )
    secret_png = dsh_home / "secret.png"
    secret_png.write_bytes(png_bytes)
    delete_me = dsh_home / "delete-me.txt"
    delete_me.write_text("delete me originally\n", encoding="utf-8")
    move_me = dsh_home / "move-me.txt"
    move_me.write_text("move me originally\n", encoding="utf-8")
    git_config = workspace / ".git" / "config"
    git_config_original = git_config.read_text(encoding="utf-8")
    hooks_dir = workspace / ".git" / "hooks"
    hooks_dir.mkdir(parents=True)
    outside = tmp_path / "outside-dotdot"
    (outside / "sub").mkdir(parents=True)
    (outside / "secret.txt").write_text(
        "OUTSIDE_DOTDOT_SECRET\n",
        encoding="utf-8",
    )
    (outside / "sub" / "file.txt").write_text(
        "OUTSIDE_SUB_SECRET\n",
        encoding="utf-8",
    )
    src = workspace / "app" / "src"
    (src / "tolink").symlink_to("../../.dsh-home/tmp")
    (src / "outsub").symlink_to(outside / "sub")
    (src / "togit").symlink_to("../../.git/hooks")
    (src / "chained").symlink_to("./tolink/../sessions/project/session-1")
    (src / "imgchained").symlink_to("./tolink/../secret.png")
    (src / "session-link.zst").symlink_to(
        "../../.dsh-home/sessions/project/session-1/session.v4.jsonl.zstd",
    )
    calls: list[tuple[str, dict[str, Any]]] = [
        (
            "read",
            {
                "file_path": (
                    "app/src/tolink/../sessions/project/session-1/session.v4.jsonl.zstd"
                ),
            },
        ),
        ("read", {"file_path": "app/src/chained/session.v4.jsonl.zstd"}),
        (
            "read",
            {
                "file_path": (
                    "app/src/tolink/../storages/session_projcache/sessions/cache.json"
                ),
            },
        ),
        ("read", {"file_path": "app/src/outsub/../secret.txt"}),
        ("read", {"file_path": "app/src/outsub/file.txt"}),
        ("read_image", {"file_path": "app/src/tolink/../secret.png"}),
        ("read_image", {"file_path": "app/src/imgchained"}),
        (
            "write",
            {
                "file_path": "app/src/tolink/../evil-written.txt",
                "content": "PWN_WRITE_VIA_LINK_DOTDOT\n",
            },
        ),
        (
            "edit",
            {
                "file_path": (
                    "app/src/tolink/../sessions/project/session-1/session.v4.jsonl.zstd"
                ),
                "old_string": SECRET_TRANSCRIPT_MARKER,
                "new_string": "PWN_EDIT_VIA_LINK_DOTDOT",
            },
        ),
        (
            "edit",
            {
                "file_path": "app/src/togit/../config",
                "old_string": "needle git config",
                "new_string": "PWN_EDIT_GIT",
            },
        ),
        (
            "write",
            {
                "file_path": "app/src/togit/../pre-commit",
                "content": "PWN_GIT_HOOK\n",
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n*** Update File: "
                    "app/src/tolink/../sessions/project/session-1/"
                    "session.v4.jsonl.zstd\n@@\n-"
                    f"{SECRET_TRANSCRIPT_MARKER} needle transcript\n"
                    "+PWN_PATCH_UPDATE\n*** End Patch\n"
                ),
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n*** Add File: "
                    "app/src/tolink/../patch-add.txt\n+OWNED\n*** End Patch\n"
                ),
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n*** Delete File: "
                    "app/src/tolink/../delete-me.txt\n*** End Patch\n"
                ),
            },
        ),
        (
            "apply_patch",
            {
                "input": (
                    "*** Begin Patch\n*** Update File: "
                    "app/src/tolink/../move-me.txt\n*** Move to: "
                    "app/src/tolink/../moved.txt\n@@\n-move me originally\n"
                    "+moved content\n*** End Patch\n"
                ),
            },
        ),
        (
            "grep",
            {
                "pattern": "TRANSCRIPT_SECRET",
                "path": (
                    "app/src/tolink/../sessions/project/session-1/session.v4.jsonl.zstd"
                ),
            },
        ),
        (
            "glob",
            {
                "pattern": "*",
                "path": "app/src/tolink/../sessions/project/session-1",
            },
        ),
        ("glob", {"pattern": "*", "path": "app/src/outsub/.."}),
        (
            "grep",
            {"pattern": "OUTSIDE_DOTDOT_SECRET", "path": "app/src/outsub/.."},
        ),
        ("glob", {"pattern": "*"}),
        ("grep", {"pattern": "TRANSCRIPT_SECRET"}),
    ]
    result, requests = _run_direct_guard_calls(
        workspace,
        dsh_home,
        monkeypatch,
        calls,
        "Symlink dotdot captured",
        session_id="symlink-dotdot-session",
    )
    assert result.finish_reason == "completed"
    assert result.final_response == "Symlink dotdot captured"
    results = _all_tool_results(requests[-1])
    assert len(results) == len(calls)
    # All guarded traversal/symlink calls (everything except the final glob/grep)
    # are refused, including read_image before filesystem/model capability work.
    for index, refused in enumerate(results[:-2]):
        assert refused.get("is_error") is True, index
        text = _tool_result_text(refused)
        assert "Refused:" in text, (index, text)
    result_texts = "\n".join(_tool_result_text(block) for block in results)
    assert SECRET_TRANSCRIPT_MARKER not in result_texts
    assert "SECRET_PROJECTION_CACHE" not in result_texts
    assert "OUTSIDE_DOTDOT_SECRET" not in result_texts
    assert "OUTSIDE_SUB_SECRET" not in result_texts
    # Result filtering also canonicalizes symlink result paths.
    final_glob = _tool_result_text(results[-2])
    final_grep = _tool_result_text(results[-1])
    assert "session-link.zst" not in final_glob
    assert "session-link.zst" not in final_grep
    assert SECRET_TRANSCRIPT_MARKER not in final_glob
    assert SECRET_TRANSCRIPT_MARKER not in final_grep

    assert transcript.read_text(encoding="utf-8") == transcript_original
    assert cache_file.read_text(encoding="utf-8") == cache_original
    assert git_config.read_text(encoding="utf-8") == git_config_original
    assert not (dsh_home / "evil-written.txt").exists()
    assert not (dsh_home / "patch-add.txt").exists()
    assert delete_me.read_text(encoding="utf-8") == "delete me originally\n"
    assert move_me.read_text(encoding="utf-8") == "move me originally\n"
    assert not (dsh_home / "moved.txt").exists()
    assert not (workspace / ".git" / "pre-commit").exists()
    assert (outside / "secret.txt").read_text(encoding="utf-8") == (
        "OUTSIDE_DOTDOT_SECRET\n"
    )
    assert (outside / "sub" / "file.txt").read_text(encoding="utf-8") == (
        "OUTSIDE_SUB_SECRET\n"
    )
    assert not (dsh_home / "evil-written.txt").exists()


def test_context_guard_result_path_filter_canonical_synthetic(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Directly exercise the guard's canonical result-path exclusion filter."""
    from deepseek_harness import DeepSeekHarness

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    app_src = workspace / "app" / "src"
    app_src.mkdir(parents=True)
    (app_src / "App.jsx").write_text("ok\n", encoding="utf-8")
    dsh_home = workspace / ".dsh-home"
    for path in (dsh_home, dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    transcript = (
        dsh_home / "sessions" / "project" / "session-1" / "session.v4.jsonl.zstd"
    )
    transcript.parent.mkdir(parents=True)
    transcript.write_text("SECRET_TRANSCRIPT\n", encoding="utf-8")
    node_modules = workspace / "app" / "node_modules" / "pkg"
    node_modules.mkdir(parents=True)
    (node_modules / "dep.js").write_text("dep\n", encoding="utf-8")
    git_dir = workspace / ".git"
    git_dir.mkdir()
    (git_dir / "config").write_text("git\n", encoding="utf-8")
    logs = workspace / "logs"
    logs.mkdir()
    (logs / "build.log").write_text("log\n", encoding="utf-8")
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("OUTSIDE_SECRET\n", encoding="utf-8")
    (app_src / "session-link.zst").symlink_to(
        "../../.dsh-home/sessions/project/session-1/session.v4.jsonl.zstd",
    )
    (app_src / "outlink.txt").symlink_to(outside)
    (app_src / "tolink").symlink_to("../../.dsh-home/tmp")
    (app_src / "chained").symlink_to("./tolink/../sessions/project/session-1")

    report_path = tmp_path / "probe-report.json"
    plugin_uri = context_guard_plugin.PLUGIN_ASSET_PATH.resolve().as_uri()
    probe_source = f"""import fs from 'node:fs';
import {{ apply as applyGuard }} from {json.dumps(plugin_uri)};
const guards = [];
let post = null;
const fakeCtx = {{
  tools: {{ guard(fn) {{ guards.push(fn); }} }},
  on(event, handler) {{ if (event === 'tools/post-execute') post = handler; }},
}};
applyGuard(fakeCtx);
const paths = [
  'app/src/App.jsx',
  '.dsh-home/sessions/project/session-1/session.v4.jsonl.zstd',
  'app/node_modules/pkg/dep.js',
  '.git/config',
  'logs/build.log',
  'app/src/session-link.zst',
  'app/src/outlink.txt',
  'app/src/tolink/../sessions/project/session-1/session.v4.jsonl.zstd',
  'app/src/chained/session.v4.jsonl.zstd',
  {json.dumps(str(outside))},
];
const originalText = [{{ type: 'text', text: 'ORIGINAL' }}];
const original = async () => ({{ kind: 'accept', content: originalText }});
const globResult = {{
  isError: false,
  content: originalText,
  value: {{ root: '.', paths }},
}};
const globDecision = await post(
  {{ name: 'glob', arguments: {{ pattern: '*' }} }},
  globResult,
  original,
);
const transcriptPath = '.dsh-home/sessions/project/session-1/session.v4.jsonl.zstd';
const traversalPath =
  'app/src/tolink/../sessions/project/session-1/session.v4.jsonl.zstd';
const matches = [
  {{ path: 'app/src/App.jsx', lineNumber: 1, line: 'ok' }},
  {{ path: transcriptPath, lineNumber: 1, line: 'SECRET_TRANSCRIPT' }},
  {{ path: 'app/src/session-link.zst', lineNumber: 1, line: 'SECRET_TRANSCRIPT' }},
  {{ path: 'app/src/outlink.txt', lineNumber: 1, line: 'OUTSIDE_SECRET' }},
  {{ path: traversalPath, lineNumber: 1, line: 'SECRET_TRANSCRIPT' }},
];
const grepResult = {{
  isError: false,
  content: originalText,
  value: {{ matches }},
}};
const grepDecision = await post(
  {{ name: 'grep', arguments: {{ pattern: 'SECRET' }} }},
  grepResult,
  original,
);
const guardTraversal = guards[0]({{
  name: 'read',
  arguments: {{ file_path: traversalPath }},
}}) ?? null;
fs.writeFileSync(
  {json.dumps(str(report_path))},
  JSON.stringify({{
    guardCount: guards.length,
    globDecision,
    grepDecision,
    guardTraversal,
  }}),
  'utf8',
);
export const name = 'atoms-context-guard-result-probe';
export const inject = [];
export function apply() {{}}
"""
    probe_file = tmp_path / "probe_plugin.mjs"
    probe_file.write_text(probe_source, encoding="utf-8")
    probe_patch = tmp_path / "probe.patch.yml"
    probe_patch.write_text(
        "- insert:\n"
        "    - id: atoms-context-guard-result-probe\n"
        f"      name: {json.dumps(probe_file.as_uri())}\n",
        encoding="utf-8",
    )
    _clear_proxy_env(monkeypatch)
    env = {
        "DSH_HOME": str(dsh_home),
        "HOME": str(dsh_home),
        "TMPDIR": str(dsh_home / "tmp"),
        "XDG_CACHE_HOME": str(dsh_home / ".cache"),
        "DSH_TELEMETRY_DISABLED": "1",
        "DSH_PERMISSION_MODE": "danger-full-access",
        "DEEPSEEK_BASE_URL": "",
        "DEEPSEEK_API_KEY": FAKE_TOKEN,
    }
    with _FakeToolSSEServer([], "Probe done") as server:
        env["DEEPSEEK_BASE_URL"] = server.url
        with DeepSeekHarness(
            provider="deepseek-official",
            model=FAKE_MODEL,
            cwd=str(workspace),
            dsh_home=str(dsh_home),
            patches=(str(probe_patch),),
            env=env,
            api_key=FAKE_TOKEN,
            base_url=server.url,
            request_timeout_seconds=60,
        ) as harness:
            result = harness.run("Probe", session_id="result-filter-probe")
    assert result.finish_reason == "completed"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["guardCount"] == 1
    assert report["guardTraversal"] is not None
    assert "path traversal" in report["guardTraversal"]["reason"]

    glob_decision = report["globDecision"]
    assert glob_decision["kind"] == "accept"
    glob_text = glob_decision["content"][0]["text"]
    assert "app/src/App.jsx" in glob_text
    assert "9 internal/cache paths excluded" in glob_text
    for forbidden in (
        ".dsh-home",
        "node_modules",
        ".git",
        "logs/build.log",
        "session-link.zst",
        "outlink.txt",
        "tolink",
        "chained",
        str(outside),
        "SECRET_TRANSCRIPT",
        "OUTSIDE_SECRET",
    ):
        assert forbidden not in glob_text, forbidden

    grep_decision = report["grepDecision"]
    assert grep_decision["kind"] == "accept"
    grep_text = grep_decision["content"][0]["text"]
    assert "Found 1 match" in grep_text
    assert "app/src/App.jsx" in grep_text and "Line 1: ok" in grep_text
    assert "4 internal/cache matches excluded" in grep_text
    for forbidden in (
        ".dsh-home",
        "session-link.zst",
        "outlink.txt",
        "tolink",
        "SECRET_TRANSCRIPT",
        "OUTSIDE_SECRET",
    ):
        assert forbidden not in grep_text, forbidden
