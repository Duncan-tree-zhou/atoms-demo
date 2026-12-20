"""Keyless real-SDK fake-SSE tests for planning prompts, guard, and propose_plan."""

import base64
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self, cast

from pytest import MonkeyPatch

from atoms_backend.services.task_context import (
    build_execution_task_context,
    build_planning_task_context,
)
from atoms_backend.worker import (
    harness_child,
    plan_plugin,
    planning_guard,
    progress_plugin,
)
from atoms_backend.worker.isolation import build_harness_env, build_harness_prompt
from tests.test_report_progress_sdk import (
    FAKE_MODEL,
    FAKE_TOKEN,
    _clear_proxy_env,
    _collect_latest_tool_result,
    _text_chunks,
    _tool_call_chunks,
    _tool_result_text,
)

PLAN_GUIDANCE_MARKER = "Proposing a plan before implementation"
PLAN_EXAMPLE_MARKER = 'propose_plan({"title":"Cozy tea shop landing page",'
PROGRESS_GUIDANCE_MARKER = "Reporting user-friendly progress"


class _FakeToolSSEServer:
    """Loopback Anthropic-compatible fake with arbitrary tool calls."""

    def __init__(
        self,
        calls: list[tuple[str, dict[str, Any]]],
        final_text: str,
    ) -> None:
        self.calls = calls
        self.final_text = final_text
        self.requests: list[dict[str, Any]] = []
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.url = ""
        self.lock = threading.Lock()

    def __enter__(self) -> Self:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", "0"))
                body = json.loads(self.rfile.read(length))
                with owner.lock:
                    index = len(owner.requests)
                    owner.requests.append(body)
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                if index < len(owner.calls):
                    name, args = owner.calls[index]
                    chunks = _tool_call_chunks(f"call_tool_{index}", name, args)
                else:
                    chunks = _text_chunks(owner.final_text)
                for chunk in chunks:
                    payload = json.dumps(chunk)
                    self.wfile.write(
                        f"event: {chunk['type']}\ndata: {payload}\n\n".encode(),
                    )
                self.wfile.flush()

            def log_message(self, *_args: object) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            daemon=True,
        )
        self.thread.start()
        host = cast(str, self.server.server_address[0])
        port = int(self.server.server_address[1])
        self.url = f"http://{host}:{port}/internal/llm/v1"
        return self

    def __exit__(self, *_args: object) -> None:
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)


def _runtime_env_for(
    tmp_path: Path,
    gateway_url: str,
    *,
    mode: str = "planning",
    nonce: str = "nonce-1",
) -> dict[str, str]:
    """Build a disposable runtime environment for a planning/execution mode."""
    home = tmp_path / "runtime-home"
    (home / "tmp").mkdir(parents=True, exist_ok=True)
    (home / ".cache").mkdir(parents=True, exist_ok=True)
    env = {
        "DSH_HOME": str(home),
        "HOME": str(home),
        "TMPDIR": str(home / "tmp"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "DSH_TELEMETRY_DISABLED": "1",
        "DSH_PERMISSION_MODE": "danger-full-access",
        "DEEPSEEK_BASE_URL": gateway_url,
        "DEEPSEEK_API_KEY": FAKE_TOKEN,
        "ATOMS_TURN_MODE": mode,
    }
    if mode == "planning":
        env["ATOMS_PLANNING_GUARD_NONCE"] = nonce
    return env


def _create_patches(workspace: Path) -> tuple[list[Path], list[Any]]:
    """Create optional and guard patch files with cleanup callbacks."""
    patches: list[Path] = []
    cleanups: list[Any] = []
    for creator, cleaner in (
        (progress_plugin.create_progress_patch, progress_plugin.cleanup_progress_patch),
        (plan_plugin.create_plan_patch, plan_plugin.cleanup_plan_patch),
        (
            planning_guard.create_planning_guard_patch,
            planning_guard.cleanup_planning_guard_patch,
        ),
    ):
        patch, reason = creator(workspace_path=workspace)
        assert reason is None and patch is not None
        patches.append(patch)
        cleanups.append(lambda cleaner=cleaner, patch=patch: cleaner(patch))
    return patches, cleanups


def test_real_sdk_planning_guard_blocks_mutation_and_prompt_reaches_model(  # noqa: C901, PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Real child runs read-only planning with guard and maps plan/activity."""
    _clear_proxy_env(monkeypatch)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "requirements.md").write_text(
        "Build a tea shop\nTea menu",
        encoding="utf-8",
    )
    png_file = workspace / "pixel.png"
    png_file.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
            "+A8AAQUBAScY42YAAAAASUVORK5CYII=",
        ),
    )
    app_file = workspace / "app" / "keep.txt"
    app_file.parent.mkdir()
    app_file.write_text("keep", encoding="utf-8")
    dsh_home = workspace / ".dsh-home"
    for path in (dsh_home, dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(mode=0o700, exist_ok=True)
    patches, cleanups = _create_patches(workspace)
    progress_patch, plan_patch, guard_patch = patches
    plan_args = {
        "title": "  Cozy\n tea   shop  ",
        "summary": " A single responsive page. ",
        "steps": [
            {"id": "inspect", "title": " Review starter ", "detail": None},
            {"id": "build", "title": " Build the page ", "detail": "  Detail  "},
        ],
        "extra": "ignored",
    }
    calls: list[tuple[str, dict[str, Any]]] = [
        ("write", {"file_path": "should_not_exist.txt", "content": "pwned"}),
        ("bash", {"command": "touch should_not_exist_bash"}),
        ("subagent", {}),
        ("read ", {"file_path": "requirements.md"}),
        (" read", {"file_path": "requirements.md"}),
        ("glob", {"pattern": "*"}),
        ("read", {"file_path": "requirements.md"}),
        ("grep", {"pattern": "tea", "path": "requirements.md"}),
        ("read_image", {"file_path": "pixel.png"}),
        (
            "report_progress",
            {
                "stage": "planning",
                "title": "Planning the tea shop",
                "plan": [
                    {"id": "a", "label": "Review", "status": "in_progress"},
                ],
            },
        ),
        ("propose_plan", plan_args),
    ]
    backend_root = str(Path(__file__).resolve().parents[1])
    bootstrap = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "from atoms_backend.worker.harness_child import main; main()"
    )
    try:
        with _FakeToolSSEServer(calls, "Planning done") as server:
            env = build_harness_env(
                dsh_home,
                server.url,
                FAKE_TOKEN,
            )
            prompt = build_harness_prompt(
                build_planning_task_context(["Build a tea shop landing page"]),
                turn_kind="planning",
            )
            process = subprocess.Popen(  # noqa: S603
                [sys.executable, "-I", "-c", bootstrap, backend_root],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=str(workspace.parent),
                env=env,
            )
            assert process.stdin is not None
            start = {
                "type": "start",
                "session_id": "11111111-1111-4111-8111-111111111111",
                "turn_id": "22222222-2222-4222-8222-222222222222",
                "prompt": prompt,
                "turn_kind": "planning",
                "model": "deepseek-flash",
                "workspace_path": str(workspace),
                "gateway_base_url": server.url,
                "gateway_token": FAKE_TOKEN,
                "progress_patch_path": str(progress_patch),
                "plan_patch_path": str(plan_patch),
                "planning_guard_patch_path": str(guard_patch),
                "guard_nonce": "guard-nonce-1",
            }
            process.stdin.write(json.dumps(start) + "\n")
            process.stdin.flush()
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

            reader = threading.Thread(target=read_lines, daemon=True)
            reader.start()
            reader.join(timeout=120)
            if reader.is_alive() or process.poll() is None:
                process.kill()
            process.wait(timeout=10)
            if process.stdin is not None and not process.stdin.closed:
                process.stdin.close()
            requests = server.requests
    finally:
        for cleanup in cleanups:
            cleanup()

    assert result_holder.get("result") == {
        "type": "result",
        "outcome": "completed",
        "final_text": "Planning done",
    }
    parsed_lines = [json.loads(line) for line in lines if line.strip()]
    plan_lines = [line for line in parsed_lines if line.get("type") == "plan"]
    assert plan_lines == [
        {
            "type": "plan",
            "title": "Cozy tea shop",
            "summary": "A single responsive page.",
            "steps": [
                {"id": "inspect", "title": "Review starter", "detail": None},
                {"id": "build", "title": "Build the page", "detail": "Detail"},
            ],
        },
    ]
    public_tool_calls = [
        line for line in parsed_lines if line.get("type") == "tool_call"
    ]
    public_tool_results = [
        line for line in parsed_lines if line.get("type") == "tool_result"
    ]
    assert [line["name"] for line in public_tool_calls] == [
        "glob",
        "read",
        "grep",
        "read_image",
    ]
    assert [line["name"] for line in public_tool_results] == [
        "glob",
        "read",
        "grep",
        "read_image",
    ]
    assert all(
        line.get("name")
        not in {"write", "bash", "subagent", "propose_plan", "report_progress"}
        for line in [*public_tool_calls, *public_tool_results]
    )
    assert not (workspace / "should_not_exist.txt").exists()
    assert not (workspace / "should_not_exist_bash").exists()
    assert (workspace / "requirements.md").read_text(encoding="utf-8") == (
        "Build a tea shop\nTea menu"
    )
    assert app_file.read_text(encoding="utf-8") == "keep"

    assert len(requests) == len(calls) + 1
    first = requests[0]
    assert FAKE_TOKEN not in json.dumps(first)
    system = first["system"]
    assert isinstance(system, str)
    assert PROGRESS_GUIDANCE_MARKER in system
    assert PLAN_GUIDANCE_MARKER in system
    assert PLAN_EXAMPLE_MARKER in system
    assert "Write titles, details, and plan labels with plain characters" in system
    assert (
        "Write plan titles, summaries, step titles, and details with plain characters"
        in system
    )
    assert "never emit HTML entities or HTML markup" in system
    user_blocks = first["messages"][0]["content"]
    rendered = "\n".join(
        block["text"]
        for block in user_blocks
        if isinstance(block, dict) and isinstance(block.get("text"), str)
    )
    assert (
        "You are in read-only planning mode for an Aether website session" in rendered
    )
    assert "MUST call `propose_plan`" in rendered
    for expected in (
        "Scope `glob`, `grep`, and `read` to `app/` or specific source paths",
        "avoid `glob *` or `**/*` from the workspace root",
        "never list, search, or read `.dsh-home`, `node_modules`, `.git`, `logs`",
        "Tool results exclude internal/cache paths",
        "concise truncation summary",
        "Always refer to workspace files by workspace-relative paths only",
        "Never write absolute server, workspace, or host paths",
        "`/opt/atoms-demo/...`",
        "`/Users/...`",
        "`/home/...`",
        "`.dsh-home` paths",
        "`[App.jsx](app/src/App.jsx)`",
        "Always write user-facing progress and plan text as plain characters",
        "use `&`, `<`, `>`, `\"`, and `'` directly",
        "write `Chapter & Chat`, not `Chapter &amp; Chat`",
        "never emit `&lt;`, `&gt;`, `&quot;`, `&#39;`, or numeric entities",
        "Write plan titles, summaries, and steps with plain characters",
        "never output HTML entities or HTML markup",
    ):
        assert expected in rendered
    assert "Write files incrementally and modularly" not in rendered
    assert "Atoms" not in rendered
    assert "<<<ATOMS_TASK_DATA_JSON>>>" in rendered
    assert "Build a tea shop landing page" in rendered
    tools = first["tools"]
    plan_tool = next(
        tool
        for tool in tools
        if isinstance(tool, dict) and tool.get("name") == "propose_plan"
    )
    description = plan_tool["description"]
    assert "Propose an implementation plan" in description
    assert "plain characters" in description
    assert "never emit HTML entities or HTML markup" in description
    schema = plan_tool["input_schema"]
    assert schema["required"] == ["title", "summary", "steps"]
    assert set(schema["properties"]) == {"title", "summary", "steps"}
    assert schema["properties"]["steps"]["maxItems"] == 8
    report_tool = next(
        tool
        for tool in tools
        if isinstance(tool, dict) and tool.get("name") == "report_progress"
    )
    assert "progress" in report_tool["description"]

    for index in (1, 2, 3, 4, 5):
        blocked = _collect_latest_tool_result(requests[index])
        assert blocked.get("is_error") is True
        blocked_text = _tool_result_text(blocked)
        assert "not allowed in planning mode" in blocked_text
        assert "propose_plan" in blocked_text
        assert "wait" in blocked_text or "approval" in blocked_text
    glob_result = _collect_latest_tool_result(requests[6])
    read_result = _collect_latest_tool_result(requests[7])
    grep_result = _collect_latest_tool_result(requests[8])
    image_result = _collect_latest_tool_result(requests[9])
    for result in (glob_result, read_result, grep_result, image_result):
        assert result.get("is_error") is False, _tool_result_text(result)
        assert "not allowed in planning mode" not in _tool_result_text(result)
    assert "requirements.md" in _tool_result_text(glob_result)
    assert "Build a tea shop" in _tool_result_text(read_result)
    assert "tea" in _tool_result_text(grep_result)
    progress_result = _collect_latest_tool_result(requests[10])
    assert progress_result.get("is_error") is False
    assert _tool_result_text(progress_result) == '{"ok":true}'
    plan_result = _collect_latest_tool_result(requests[11])
    assert plan_result.get("is_error") is False
    assert _tool_result_text(plan_result) == '{"ok":true}'


def test_real_sdk_revision_and_execution_prompts_and_execution_rejection(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Revision/execution prompt capture and execution propose_plan rejection."""
    from deepseek_harness import DeepSeekHarness

    _clear_proxy_env(monkeypatch)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    patches, cleanups = _create_patches(workspace)
    progress_patch, plan_patch, guard_patch = patches
    pending_plan = {
        "title": "Tea shop plan",
        "summary": "A single page with hero and menu.",
        "steps": [{"id": "build", "title": "Build the page", "detail": None}],
    }
    approved_plan = {
        "plan_id": "5c2d9a2e-6f14-4c3b-9d1a-2b7e8f0a1c23",
        "title": "Revised bright blue plan",
        "summary": "A page with a bright blue hero and menu.",
        "steps": [
            {"id": "hero", "title": "Make the hero bright blue", "detail": None},
        ],
    }
    history = ["Build a tea shop", "make the hero bright blue"]
    try:
        # Revision planning prompt capture.
        revision_prompt = build_harness_prompt(
            build_planning_task_context(history, pending_plan),
            turn_kind="planning",
        )
        with _FakeToolSSEServer([], "Revision captured") as server:
            env = _runtime_env_for(
                tmp_path / "rev",
                server.url,
                mode="planning",
                nonce="rev-nonce",
            )
            with DeepSeekHarness(
                provider="deepseek-official",
                model=FAKE_MODEL,
                cwd=str(workspace),
                dsh_home=env["DSH_HOME"],
                patches=(str(progress_patch), str(plan_patch), str(guard_patch)),
                env=env,
                api_key=FAKE_TOKEN,
                base_url=server.url,
                request_timeout_seconds=60,
            ) as harness:
                result = harness.run(
                    revision_prompt,
                    session_id="revision-session",
                )
            revision_requests = server.requests
        assert result.finish_reason == "completed"
        revision_body = revision_requests[0]
        assert FAKE_TOKEN not in json.dumps(revision_body)
        revision_system = revision_body["system"]
        assert isinstance(revision_system, str)
        assert PLAN_GUIDANCE_MARKER in revision_system
        assert PLAN_EXAMPLE_MARKER in revision_system
        assert PROGRESS_GUIDANCE_MARKER in revision_system
        assert (
            "Write plan titles, summaries, step titles, and details "
            "with plain characters"
        ) in revision_system
        assert (
            "Write titles, details, and plan labels with plain characters"
            in revision_system
        )
        assert "never emit HTML entities or HTML markup" in revision_system
        revision_user = "\n".join(
            block["text"]
            for block in revision_body["messages"][0]["content"]
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        )
        for expected in (
            "You are in read-only planning mode for an Aether website session",
            "Build a tea shop",
            "make the hero bright blue",
            "Tea shop plan",
            "A single page with hero and menu.",
            "Build the page",
            "<<<ATOMS_TASK_DATA_JSON>>>",
            "src/lib/atomsData.js",
            "submitFormData(collection, data)",
            "cannot read the site-starter template from the worker",
            "import.meta.env.VITE_SESSION_ID",
            "^/p/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/",
            "plain text only",
            "`localStorage`-only",
            "console Data tab",
            "Scope `glob`, `grep`, and `read` to `app/` or specific source paths",
            "avoid `glob *` or `**/*` from the workspace root",
            "never list, search, or read `.dsh-home`, `node_modules`, `.git`, `logs`",
            "Tool results exclude internal/cache paths",
            "concise truncation summary",
            "Always refer to workspace files by workspace-relative paths only",
            "Never write absolute server, workspace, or host paths",
            "`/opt/atoms-demo/...`",
            "`/Users/...`",
            "`/home/...`",
            "`.dsh-home` paths",
            "`[App.jsx](app/src/App.jsx)`",
            "Always write user-facing progress and plan text as plain characters",
            "use `&`, `<`, `>`, `\"`, and `'` directly",
            "write `Chapter & Chat`, not `Chapter &amp; Chat`",
            "Write plan titles, summaries, and steps with plain characters",
            "never output HTML entities or HTML markup",
        ):
            assert expected in revision_user
        assert "Write files incrementally and modularly" not in revision_user
        assert "Atoms" not in revision_user
        revision_tools = [
            tool
            for tool in revision_body["tools"]
            if isinstance(tool, dict) and tool.get("name") == "propose_plan"
        ]
        assert len(revision_tools) == 1
        assert PLAN_EXAMPLE_MARKER in revision_tools[0]["description"]
        assert "plain characters" in revision_tools[0]["description"]
        assert (
            "never emit HTML entities or HTML markup"
            in (revision_tools[0]["description"])
        )

        # Execution prompt capture and execution propose_plan rejection.
        execution_prompt = build_harness_prompt(
            build_execution_task_context(history, approved_plan),
            turn_kind="execution",
        )
        with _FakeToolSSEServer(
            [
                (
                    "propose_plan",
                    {
                        "title": "Should reject",
                        "summary": "Not allowed in execution.",
                        "steps": [{"id": "a", "title": "A"}],
                    },
                ),
            ],
            "Execution captured",
        ) as server:
            env = _runtime_env_for(
                tmp_path / "exec",
                server.url,
                mode="execution",
            )
            notifications: list[str] = []
            with DeepSeekHarness(
                provider="deepseek-official",
                model=FAKE_MODEL,
                cwd=str(workspace),
                dsh_home=env["DSH_HOME"],
                patches=(str(progress_patch), str(plan_patch)),
                env=env,
                api_key=FAKE_TOKEN,
                base_url=server.url,
                request_timeout_seconds=60,
            ) as harness:
                result = harness.run(
                    execution_prompt,
                    session_id="execution-session",
                    on_notification=lambda item: (
                        notifications.append(item.method)
                        if item.method == "atoms.plan"
                        else None
                    ),
                )
            exec_requests = server.requests
        assert result.finish_reason == "completed"
        assert notifications == []
        exec_body = exec_requests[0]
        assert FAKE_TOKEN not in json.dumps(exec_body)
        exec_system = exec_body["system"]
        assert isinstance(exec_system, str)
        assert PLAN_GUIDANCE_MARKER not in exec_system
        assert PROGRESS_GUIDANCE_MARKER in exec_system
        assert (
            "Write titles, details, and plan labels with plain characters"
            in exec_system
        )
        assert "never emit HTML entities or HTML markup" in exec_system
        exec_user = "\n".join(
            block["text"]
            for block in exec_body["messages"][0]["content"]
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        )
        for expected in (
            "You are building a website for this Aether session",
            "Work only inside the `app/` directory",
            "Build a tea shop",
            "make the hero bright blue",
            "Revised bright blue plan",
            "A page with a bright blue hero and menu.",
            "Make the hero bright blue",
            "<<<ATOMS_TASK_DATA_JSON>>>",
            "src/lib/atomsData.js",
            "submitFormData(collection, data)",
            "cannot read the site-starter template from the worker",
            "import.meta.env.VITE_SESSION_ID",
            "^/p/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/",
            "plain text only",
            "`localStorage`-only",
            "console Data tab",
            "Scope `glob`, `grep`, and `read` to `app/` or specific source paths",
            "avoid `glob *` or `**/*` from the workspace root",
            "never list, search, or read `.dsh-home`, `node_modules`, `.git`, `logs`",
            "Tool results exclude internal/cache paths",
            "concise truncation summary",
            "Prefer the shell (`bash`) and `pnpm build`/test commands when available",
            "Write files incrementally and modularly",
            "avoid giant whole-file payloads in one `write`, `edit`, or `apply_patch`",
            "If the shell is unavailable or fails, avoid massive inline edits",
            "make smaller incremental changes and report what still needs to be done",
            "Always refer to workspace files by workspace-relative paths only",
            "Never write absolute server, workspace, or host paths",
            "`/opt/atoms-demo/...`",
            "`/Users/...`",
            "`/home/...`",
            "`.dsh-home` paths",
            "`[App.jsx](app/src/App.jsx)`",
            "Always write user-facing progress and plan text as plain characters",
            "use `&`, `<`, `>`, `\"`, and `'` directly",
            "write `Chapter & Chat`, not `Chapter &amp; Chat`",
            "never emit `&lt;`, `&gt;`, `&quot;`, `&#39;`, or numeric entities",
            "approval messages",
        ):
            assert expected in exec_user
        assert "Atoms" not in exec_user
        assert "read-only planning mode" not in exec_user
        assert "before attempting any implementation" not in exec_user
        assert (
            "Write plan titles, summaries, and steps with plain characters"
            not in exec_user
        )
        assert "propose_plan" not in exec_user
        assert "MUST call `propose_plan`" not in exec_user
        assert len(exec_requests) == 2
        rejected = _collect_latest_tool_result(exec_requests[1])
        assert rejected.get("is_error") is False
        assert _tool_result_text(rejected) == (
            '{"ok":false,"error":"plan_not_allowed_in_execution"}'
        )
    finally:
        for cleanup in cleanups:
            cleanup()


def test_real_sdk_propose_plan_validation_matrix_and_notifications(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Valid raw plan inputs return ok and notify; invalid ones return JSON errors."""
    from deepseek_harness import DeepSeekHarness

    _clear_proxy_env(monkeypatch)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    progress_patch, _ = progress_plugin.create_progress_patch()
    plan_patch, _ = plan_plugin.create_plan_patch()
    assert progress_patch is not None and plan_patch is not None
    valid_unicode = {
        "title": "😀" * 120,
        "summary": "😀" * 400,
        "steps": [
            {
                "id": "a",
                "title": "😀" * 80,
                "detail": "😀" * 240,
            },
        ],
    }
    valid_normalized = {
        "title": "  Plan\n\t it  ",
        "summary": " Summary \n text ",
        "steps": [
            {"id": "a", "title": " Step \n one ", "detail": "  \n "},
            {"id": "b", "title": "Step two", "extra": 1},
        ],
        "extra": "ignored",
    }
    high = chr(0xD800)
    low = chr(0xDC00)
    failure_cases: list[tuple[dict[str, Any], str]] = [
        ({}, "invalid_title"),
        ({"title": 5, "summary": "s", "steps": []}, "invalid_title"),
        ({"title": "bad" + high, "summary": "s", "steps": []}, "invalid_unicode"),
        ({"title": "bad" + low, "summary": "s", "steps": []}, "invalid_unicode"),
        ({"title": " \n\t ", "summary": "s", "steps": []}, "title_required"),
        ({"title": "x" * 121, "summary": "s", "steps": []}, "title_too_long"),
        ({"title": "😀" * 121, "summary": "s", "steps": []}, "title_too_long"),
        ({"title": "T", "summary": 5, "steps": []}, "invalid_summary"),
        ({"title": "T", "summary": "bad" + high, "steps": []}, "invalid_unicode"),
        ({"title": "T", "summary": "  ", "steps": []}, "summary_required"),
        ({"title": "T", "summary": "s" * 401, "steps": []}, "summary_too_long"),
        ({"title": "T", "summary": "s", "steps": "x"}, "invalid_steps"),
        ({"title": "T", "summary": "s", "steps": []}, "steps_required"),
        (
            {
                "title": "T",
                "summary": "s",
                "steps": [{"id": f"s{i}", "title": "T"} for i in range(9)],
            },
            "steps_too_long",
        ),
        ({"title": "T", "summary": "s", "steps": ["x"]}, "invalid_step"),
        (
            {"title": "T", "summary": "s", "steps": [{"id": "Bad", "title": "T"}]},
            "invalid_step_id",
        ),
        (
            {"title": "T", "summary": "s", "steps": [{"id": "-bad", "title": "T"}]},
            "invalid_step_id",
        ),
        (
            {
                "title": "T",
                "summary": "s",
                "steps": [{"id": "a" * 25, "title": "T"}],
            },
            "invalid_step_id",
        ),
        (
            {
                "title": "T",
                "summary": "s",
                "steps": [
                    {"id": "dup", "title": "A"},
                    {"id": "dup", "title": "B"},
                ],
            },
            "duplicate_step_id",
        ),
        (
            {"title": "T", "summary": "s", "steps": [{"id": "a", "title": 5}]},
            "invalid_step_title",
        ),
        (
            {
                "title": "T",
                "summary": "s",
                "steps": [{"id": "a", "title": "bad" + high}],
            },
            "invalid_unicode",
        ),
        (
            {"title": "T", "summary": "s", "steps": [{"id": "a", "title": "  "}]},
            "step_title_required",
        ),
        (
            {"title": "T", "summary": "s", "steps": [{"id": "a", "title": "x" * 81}]},
            "step_title_too_long",
        ),
        (
            {
                "title": "T",
                "summary": "s",
                "steps": [{"id": "a", "title": "T", "detail": 5}],
            },
            "invalid_step_detail",
        ),
        (
            {
                "title": "T",
                "summary": "s",
                "steps": [{"id": "a", "title": "T", "detail": "bad" + low}],
            },
            "invalid_unicode",
        ),
        (
            {
                "title": "T",
                "summary": "s",
                "steps": [{"id": "a", "title": "T", "detail": "d" * 241}],
            },
            "step_detail_too_long",
        ),
    ]
    scripted = [raw for raw, _ in failure_cases]
    scripted.extend([valid_unicode, valid_normalized])
    expected_results = [
        json.dumps({"ok": False, "error": reason}, separators=(",", ":"))
        for _, reason in failure_cases
    ]
    expected_results.extend(['{"ok":true}', '{"ok":true}'])
    try:
        with _FakeToolSSEServer(
            [("propose_plan", raw) for raw in scripted],
            "Matrix done",
        ) as server:
            env = _runtime_env_for(
                tmp_path / "matrix",
                server.url,
                mode="planning",
                nonce="matrix-nonce",
            )
            notifications: list[dict[str, Any]] = []
            with DeepSeekHarness(
                provider="deepseek-official",
                model=FAKE_MODEL,
                cwd=str(workspace),
                dsh_home=env["DSH_HOME"],
                patches=(str(progress_patch), str(plan_patch)),
                env=env,
                api_key=FAKE_TOKEN,
                base_url=server.url,
                request_timeout_seconds=60,
            ) as harness:
                result = harness.run(
                    "plan matrix",
                    session_id="matrix-session",
                    on_notification=lambda item: (
                        notifications.append(item.payload)
                        if item.method == "atoms.plan"
                        else None
                    ),
                )
            requests = server.requests
    finally:
        progress_plugin.cleanup_progress_patch(progress_patch)
        plan_plugin.cleanup_plan_patch(plan_patch)
    assert result.finish_reason == "completed"
    assert result.final_response == "Matrix done"
    assert len(requests) == len(scripted) + 1
    for index, expected in enumerate(expected_results, start=1):
        latest = _collect_latest_tool_result(requests[index])
        assert latest.get("is_error") is False
        assert _tool_result_text(latest) == expected
    assert notifications == [
        {
            "sessionId": "matrix-session",
            "title": "😀" * 120,
            "summary": "😀" * 400,
            "steps": [
                {
                    "id": "a",
                    "title": "😀" * 80,
                    "detail": "😀" * 240,
                },
            ],
        },
        {
            "sessionId": "matrix-session",
            "title": "Plan it",
            "summary": "Summary text",
            "steps": [
                {"id": "a", "title": "Step one", "detail": None},
                {"id": "b", "title": "Step two", "detail": None},
            ],
        },
    ]


def test_real_sdk_guard_verification_failure_fails_closed_before_model(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A guard patch that cannot verify fails before any model request."""
    _clear_proxy_env(monkeypatch)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "requirements.md").write_text("unchanged", encoding="utf-8")
    home = tmp_path / "home"
    (home / "tmp").mkdir(parents=True)
    (home / ".cache").mkdir()
    broken_dir = tmp_path / "broken-guard"
    broken_dir.mkdir()
    broken_plugin = broken_dir / "broken.mjs"
    broken_plugin.write_text(
        "export const name = 'atoms-planning-guard';\n"
        "export const inject = ['tools'];\n"
        "export function apply() { throw new Error('guard broken'); }\n",
        encoding="utf-8",
    )
    broken_plugin.chmod(0o444)
    broken_patch = broken_dir / "broken.patch.yml"
    broken_patch.write_text(
        "- insert:\n    - id: atoms-planning-guard\n"
        f'      name: "{broken_plugin.as_uri()}"\n',
        encoding="utf-8",
    )
    broken_patch.chmod(0o444)
    with _FakeToolSSEServer([], "should not run") as server:
        _runtime_env_for(
            tmp_path / "guard-fail",
            server.url,
            mode="planning",
            nonce="fail-nonce",
        )
        config = harness_child.ChildConfig(
            session_id="11111111-1111-4111-8111-111111111111",
            prompt="plan it",
            model=FAKE_MODEL,
            workspace_path=workspace,
            gateway_base_url=server.url,
            gateway_token=FAKE_TOKEN,
            turn_kind="planning",
            guard_nonce="fail-nonce",
        )
        closer = harness_child._HarnessCloser()  # noqa: SLF001
        try:
            import pytest

            with pytest.raises(harness_child._PlanningGuardUnavailableError):  # noqa: SLF001
                harness_child._start_harness(  # noqa: SLF001
                    config,
                    home,
                    workspace,
                    broken_patch,
                    closer,
                    verify_guard=True,
                    guard_nonce="fail-nonce",
                )
        finally:
            closer.close()
        requests = server.requests
    assert requests == []
    assert (workspace / "requirements.md").read_text(encoding="utf-8") == "unchanged"


def test_real_sdk_guard_works_independently_of_optional_plugins(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """The mandatory guard enforces read-only mode without report/plan plugins."""
    from deepseek_harness import DeepSeekHarness

    _clear_proxy_env(monkeypatch)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "requirements.md").write_text("read only", encoding="utf-8")
    guard_patch, reason = planning_guard.create_planning_guard_patch(
        workspace_path=workspace,
    )
    assert reason is None and guard_patch is not None
    try:
        with _FakeToolSSEServer(
            [
                ("write", {"file_path": "pwned.txt", "content": "x"}),
                ("bash", {"command": "touch pwned_bash"}),
                ("read", {"file_path": "requirements.md"}),
            ],
            "Guard only done",
        ) as server:
            env = _runtime_env_for(
                tmp_path / "guard-only",
                server.url,
                mode="planning",
                nonce="guard-only-nonce",
            )
            with DeepSeekHarness(
                provider="deepseek-official",
                model=FAKE_MODEL,
                cwd=str(workspace),
                dsh_home=env["DSH_HOME"],
                patches=(str(guard_patch),),
                env=env,
                api_key=FAKE_TOKEN,
                base_url=server.url,
                request_timeout_seconds=60,
            ) as harness:
                result = harness.run("guard only", session_id="guard-only-session")
            requests = server.requests
        assert result.finish_reason == "completed"
        assert len(requests) == 4
        tool_names = {
            tool.get("name") for tool in requests[0]["tools"] if isinstance(tool, dict)
        }
        assert "write" in tool_names
        assert "bash" in tool_names
        assert "propose_plan" not in tool_names
        assert "report_progress" not in tool_names
        for index in (1, 2):
            blocked = _collect_latest_tool_result(requests[index])
            assert blocked.get("is_error") is True
            text = _tool_result_text(blocked)
            assert "not allowed in planning mode" in text
            assert "propose_plan" in text
            assert "wait" in text or "approval" in text
        read_result = _collect_latest_tool_result(requests[3])
        assert read_result.get("is_error") is False
        assert "read only" in _tool_result_text(read_result)
        assert not (workspace / "pwned.txt").exists()
        assert not (workspace / "pwned_bash").exists()
    finally:
        planning_guard.cleanup_planning_guard_patch(guard_patch)
