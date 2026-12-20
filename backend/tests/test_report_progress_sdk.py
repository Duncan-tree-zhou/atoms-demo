"""Keyless real-SDK fake-SSE tests for the report_progress plugin."""

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Self

from pytest import MonkeyPatch

from atoms_backend.worker import progress_plugin
from atoms_backend.worker.isolation import build_harness_env, build_harness_prompt

FAKE_TOKEN = "sk-fake-loopback-worker-token"  # noqa: S105
FAKE_MODEL = "fake-sse-model"
GUIDANCE_MARKER = "Reporting user-friendly progress"
DESCRIPTION_MARKER = "user-facing progress"
ORDINARY_TEA_SHOP_PROMPT = (
    "Build a simple one-page website for a cozy tea shop with a hero, "
    "a tea menu list, and opening hours."
)
PROGRESS_EXAMPLE_MARKER = (
    'report_progress({"stage":"planning","title":"Planning the tea shop site",'
    '"plan":[{"id":"understand","label":"Understand the request",'
    '"status":"in_progress"},{"id":"build","label":"Build the site",'
    '"status":"pending"},{"id":"check","label":"Check the result",'
    '"status":"pending"}]})'
)


def _message_start() -> dict[str, object]:
    """Return one Anthropic-compatible SSE message_start event."""
    return {
        "type": "message_start",
        "message": {
            "id": "msg_fake_sse",
            "model": FAKE_MODEL,
            "usage": {"input_tokens": 3, "output_tokens": 0},
        },
    }


def _text_chunks(text: str) -> list[dict[str, object]]:
    """Return SSE events for one final assistant text response."""
    return [
        _message_start(),
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "text_delta", "text": text},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 3},
        },
        {"type": "message_stop"},
    ]


def _tool_call_chunks(
    call_id: str,
    name: str,
    arguments: dict[str, object],
) -> list[dict[str, object]]:
    """Return SSE events for one tool-use response."""
    return [
        _message_start(),
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "tool_use",
                "id": call_id,
                "name": name,
                "input": {},
            },
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {
                "type": "input_json_delta",
                "partial_json": json.dumps(arguments),
            },
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use"},
            "usage": {"output_tokens": 3},
        },
        {"type": "message_stop"},
    ]


class _FakeSSEServer:
    """Local loopback Anthropic-compatible SSE fake upstream for SDK tests."""

    def __init__(
        self,
        tool_calls: list[dict[str, Any]],
        final_text: str,
    ) -> None:
        self.tool_calls = tool_calls
        self.final_text = final_text
        self.requests: list[dict[str, Any]] = []
        self.server: ThreadingHTTPServer | None = None
        self.thread: threading.Thread | None = None
        self.url = ""
        self.lock = threading.Lock()

    def __enter__(self) -> Self:
        """Start the loopback fake upstream server."""
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("content-length", "0"))
                body = json.loads(self.rfile.read(length))
                with owner.lock:
                    index = len(owner.requests)
                    owner.requests.append({"path": self.path, "body": body})
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                if index < len(owner.tool_calls):
                    chunks = _tool_call_chunks(
                        f"call_progress_{index}",
                        "report_progress",
                        owner.tool_calls[index],
                    )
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
        address = self.server.server_address
        host = str(address[0])
        port = int(address[1])
        self.url = f"http://{host}:{port}/internal/llm/v1"
        return self

    def __exit__(self, *_args: object) -> None:
        """Stop the fake upstream server."""
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
        if self.thread is not None:
            self.thread.join(timeout=5)


def _collect_latest_tool_result(body: dict[str, Any]) -> dict[str, Any]:
    """Return the last tool_result block in a captured model request body."""
    messages = body.get("messages")
    assert isinstance(messages, list)
    for message in reversed(messages):
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        results = [
            block
            for block in content
            if isinstance(block, dict) and block.get("type") == "tool_result"
        ]
        if results:
            result: dict[str, Any] = results[-1]
            return result
    raise AssertionError("request has no tool_result")


def _tool_result_text(result: dict[str, Any]) -> str:
    """Extract concatenated text content from one tool_result block."""
    content = result.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "".join(
        str(block.get("text", ""))
        for block in content
        if isinstance(block, dict) and block.get("type") == "text"
    )


def _clear_proxy_env(monkeypatch: MonkeyPatch) -> None:
    """Remove proxy variables so loopback SDK tests never use a proxy."""
    for name in (
        "http_proxy",
        "https_proxy",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "all_proxy",
        "ALL_PROXY",
    ):
        monkeypatch.delenv(name, raising=False)


def _runtime_env(tmp_path: Path, gateway_url: str) -> dict[str, str]:
    """Build a disposable runtime environment pointing at the fake upstream."""
    home = tmp_path / "runtime-home"
    (home / "tmp").mkdir(parents=True, exist_ok=True)
    (home / ".cache").mkdir(parents=True, exist_ok=True)
    return {
        "DSH_HOME": str(home),
        "HOME": str(home),
        "TMPDIR": str(home / "tmp"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "DSH_TELEMETRY_DISABLED": "1",
        "DSH_PERMISSION_MODE": "danger-full-access",
        "DEEPSEEK_BASE_URL": gateway_url,
        "DEEPSEEK_API_KEY": FAKE_TOKEN,
    }


def test_real_sdk_prompt_capture_frontloads_progress_guidance_and_example(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """An ordinary prompt reaches the model with mandatory progress guidance."""
    from deepseek_harness import DeepSeekHarness

    _clear_proxy_env(monkeypatch)
    prompt = ORDINARY_TEA_SHOP_PROMPT
    assert "progress" not in prompt.lower()
    assert "plan" not in prompt.lower()
    patch, reason = progress_plugin.create_progress_patch()
    assert reason is None
    assert patch is not None
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    try:
        with _FakeSSEServer([], "Captured") as server:
            env = _runtime_env(tmp_path, server.url)
            with DeepSeekHarness(
                provider="deepseek-official",
                model=FAKE_MODEL,
                cwd=str(workspace),
                dsh_home=env["DSH_HOME"],
                patches=(str(patch),),
                env=env,
                api_key=FAKE_TOKEN,
                base_url=server.url,
                request_timeout_seconds=60,
            ) as harness:
                result = harness.run(
                    build_harness_prompt(prompt),
                    session_id="prompt-capture-session",
                )
            requests = server.requests
    finally:
        progress_plugin.cleanup_progress_patch(patch)

    assert result.finish_reason == "completed"
    assert result.final_response == "Captured"
    assert len(requests) == 1
    body = requests[0]["body"]
    assert FAKE_TOKEN not in json.dumps(body)

    system = body.get("system")
    assert isinstance(system, str)
    assert system.count(GUIDANCE_MARKER) == 1
    guidance_index = system.index(GUIDANCE_MARKER)
    assert 0 < guidance_index < len(system)
    for expected in (
        "### Reporting user-friendly progress (mandatory)",
        "Before using any other tool or writing any answer on every user request",
        "you MUST call `report_progress` once",
        "short user-facing title and a 3-5 step plan tailored to this request",
        "at each meaningful milestone or stage change",
        "immediately before your final answer",
        "Typical turn: 3-6 calls; never skip the initial call",
        "Example first call: " + PROGRESS_EXAMPLE_MARKER,
        "concise and non-technical plain text",
        "commands, file paths, internal errors, raw chain-of-thought, or secrets",
        "never claim a build or publish is done or published",
        "(publishing is user-triggered).",
        "Write titles, details, and plan labels with plain characters",
        "never emit HTML entities or HTML markup",
    ):
        assert expected in system
    assert PROGRESS_EXAMPLE_MARKER in system[guidance_index:]
    assert "(publishing is user-triggered)." in system[guidance_index:]
    trailing_index = system.index("Prefer showing the primary results")
    assert trailing_index > guidance_index

    messages = body.get("messages")
    assert isinstance(messages, list)
    assert len(messages) == 1
    message = messages[0]
    assert isinstance(message, dict)
    assert message.get("role") == "user"
    content = message.get("content")
    assert isinstance(content, list)
    rendered_blocks = [
        block["text"]
        for block in content
        if isinstance(block, dict)
        and isinstance(block.get("text"), str)
        and block["text"].endswith(f"User request:\n{prompt}")
    ]
    assert rendered_blocks == [build_harness_prompt(prompt)]
    rendered_prompt = rendered_blocks[0]
    progress_rule_index = rendered_prompt.index(
        "MUST call the `report_progress` tool once",
    )
    progress_example_index = rendered_prompt.index(
        "Example first call: " + PROGRESS_EXAMPLE_MARKER,
    )
    site_rule_index = rendered_prompt.index(
        "- Work only inside the `app/` directory",
    )
    assert 0 <= progress_rule_index < progress_example_index < site_rule_index
    for expected in (
        "FIRST, before inspecting files, using any other tool, or writing any",
        "short user-facing title and a 3-5 step plan tailored to this request",
        "Then update it at each meaningful milestone",
        "immediately before your final answer",
        "typically 3-6 calls; never skip the first call",
        "user's language",
        "raw chain-of-thought",
        "internal errors, or secrets",
        "never claim a build or publish is done before it is actually complete",
        "(publishing is user-triggered)",
        "Always write user-facing progress and plan text as plain characters",
        "use `&`, `<`, `>`, `\"`, and `'` directly",
        "write `Chapter & Chat`, not `Chapter &amp; Chat`",
        "never emit `&lt;`, `&gt;`, `&quot;`, `&#39;`, or numeric entities",
        "approval messages",
        "src/lib/atomsData.js",
        "submitFormData(collection, data)",
        "/api/public/sessions/<session-id>/data/<collection>",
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
        "Prefer the shell (`bash`) and `pnpm build`/test commands when available",
        "Write files incrementally and modularly",
        "avoid giant whole-file payloads in one `write`, `edit`, or `apply_patch`",
        "If the shell is unavailable or fails, avoid massive inline edits",
        "Always refer to workspace files by workspace-relative paths only",
        "Never write absolute server, workspace, or host paths",
        "`/opt/atoms-demo/...`",
        "`/Users/...`",
        "`/home/...`",
        "`.dsh-home` paths",
        "`[App.jsx](app/src/App.jsx)`",
    ):
        assert expected in rendered_prompt
    assert rendered_prompt.endswith(f"User request:\n{prompt}")
    assert "You are building a website for this Aether session" in rendered_prompt
    assert "Atoms" not in rendered_prompt

    tools = body.get("tools")
    assert isinstance(tools, list)
    report_tools = [
        tool
        for tool in tools
        if isinstance(tool, dict) and tool.get("name") == "report_progress"
    ]
    assert len(report_tools) == 1
    report_tool = report_tools[0]
    description = report_tool.get("description")
    assert isinstance(description, str)
    assert DESCRIPTION_MARKER in description
    for expected in (
        "MANDATORY first action on every user request",
        "before using any other tool or writing any answer",
        "short user-facing title and a 3-5 step plan tailored to the request",
        "Example first call: " + PROGRESS_EXAMPLE_MARKER,
        "never skip the initial call",
        "commands, file paths, internal errors, raw chain-of-thought, or secrets",
        "publishing is user-triggered.",
        "Write titles, details, and plan labels with plain characters",
        "never emit HTML entities or HTML markup",
    ):
        assert expected in description
    assert description.endswith("never emit HTML entities or HTML markup.")
    schema = report_tool.get("input_schema")
    assert isinstance(schema, dict)
    assert schema.get("required") == ["stage", "title"]
    properties = schema.get("properties")
    assert isinstance(properties, dict)
    assert set(properties) == {"stage", "title", "detail", "plan"}
    assert properties["stage"]["enum"] == [
        "analyzing",
        "planning",
        "building",
        "checking",
        "wrapping_up",
    ]
    assert properties["plan"]["maxItems"] == 6


def test_real_sdk_report_progress_success_and_invalid_via_fake_sse(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Real SDK invokes report_progress for valid and invalid calls."""
    from deepseek_harness import DeepSeekHarness

    _clear_proxy_env(monkeypatch)
    valid_args: dict[str, object] = {
        "stage": "planning",
        "title": "Planning the landing page",
        "detail": "  Drafting\n the   plan  ",
        "plan": [
            {"id": "analyze", "label": "Analyze request", "status": "done"},
            {"id": "build", "label": "Build pages", "status": "in_progress"},
            {"id": "check", "label": "Check pages", "status": "pending", "x": 1},
        ],
        "ignored_extra": True,
    }
    invalid_stage: dict[str, Any] = {
        "stage": "not_a_stage",
        "title": "Bad stage",
    }
    invalid_plan: dict[str, Any] = {
        "stage": "wrapping_up",
        "title": "Two active",
        "plan": [
            {"id": "a", "label": "One", "status": "in_progress"},
            {"id": "b", "label": "Two", "status": "in_progress"},
        ],
    }
    second_valid: dict[str, Any] = {
        "stage": "building",
        "title": "Building the pages",
        "detail": None,
        "plan": [
            {"id": "build", "label": "Build pages", "status": "in_progress"},
        ],
    }
    patch, reason = progress_plugin.create_progress_patch()
    assert reason is None
    assert patch is not None
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    notifications: list[tuple[str, dict[str, Any]]] = []
    try:
        with _FakeSSEServer(
            [valid_args, invalid_stage, invalid_plan, second_valid],
            "SDK completed",
        ) as server:
            env = _runtime_env(tmp_path, server.url)
            with DeepSeekHarness(
                provider="deepseek-official",
                model=FAKE_MODEL,
                cwd=str(workspace),
                dsh_home=env["DSH_HOME"],
                patches=(str(patch),),
                env=env,
                api_key=FAKE_TOKEN,
                base_url=server.url,
                request_timeout_seconds=60,
            ) as harness:
                result = harness.run(
                    "Build a landing page",
                    session_id="sdk-root-session",
                    on_notification=lambda item: notifications.append(
                        (item.method, item.payload),
                    ),
                )
            requests = server.requests
    finally:
        progress_plugin.cleanup_progress_patch(patch)

    assert result.finish_reason == "completed"
    assert result.final_response == "SDK completed"
    assert len(requests) == 5
    first_body = requests[0]["body"]
    tools = first_body.get("tools")
    assert isinstance(tools, list)
    report_tool = next(
        tool
        for tool in tools
        if isinstance(tool, dict) and tool.get("name") == "report_progress"
    )
    description = str(report_tool.get("description"))
    assert DESCRIPTION_MARKER in description
    assert "plain characters" in description
    assert "never emit HTML entities or HTML markup" in description
    schema = report_tool.get("input_schema")
    assert isinstance(schema, dict)
    properties = schema.get("properties")
    assert isinstance(properties, dict)
    assert properties["stage"]["enum"] == [
        "analyzing",
        "planning",
        "building",
        "checking",
        "wrapping_up",
    ]
    system_text = json.dumps(first_body.get("system"))
    assert GUIDANCE_MARKER in system_text
    assert "3-5 step plan" in system_text
    assert "never claim a build or publish" in system_text.lower()
    assert "Write titles, details, and plan labels with plain characters" in system_text
    assert "never emit HTML entities or HTML markup" in system_text
    assert FAKE_TOKEN not in json.dumps(first_body)

    expected_results = [
        '{"ok":true}',
        '{"ok":false,"error":"invalid_stage"}',
        '{"ok":false,"error":"too_many_in_progress"}',
        '{"ok":true}',
    ]
    for index, expected in enumerate(expected_results, start=1):
        latest_result = _collect_latest_tool_result(requests[index]["body"])
        assert latest_result.get("is_error") is False
        assert _tool_result_text(latest_result) == expected

    custom = [
        payload for method, payload in notifications if method == "atoms.progress"
    ]
    assert custom == [
        {
            "sessionId": "sdk-root-session",
            "stage": "planning",
            "title": "Planning the landing page",
            "detail": "Drafting the plan",
            "plan": [
                {"id": "analyze", "label": "Analyze request", "status": "done"},
                {"id": "build", "label": "Build pages", "status": "in_progress"},
                {"id": "check", "label": "Check pages", "status": "pending"},
            ],
        },
        {
            "sessionId": "sdk-root-session",
            "stage": "building",
            "title": "Building the pages",
            "detail": None,
            "plan": [
                {"id": "build", "label": "Build pages", "status": "in_progress"},
            ],
        },
    ]


def test_real_sdk_report_progress_validation_matrix_via_fake_sse(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Every tool-side validation rule returns normal non-error JSON results."""
    from deepseek_harness import DeepSeekHarness

    _clear_proxy_env(monkeypatch)
    valid_unicode: dict[str, Any] = {
        "stage": "planning",
        "title": "😀" * 80,
        "detail": "😀" * 240,
        "plan": [{"id": "a", "label": "😀" * 60, "status": "pending"}],
    }
    valid_normalized: dict[str, Any] = {
        "stage": "planning",
        "title": "  Plan\n\t it  ",
        "detail": "   \n ",
        "plan": None,
        "extra": "ignored",
    }
    js_whitespace = "".join(
        chr(code)
        for code in [
            0x9,
            0xA,
            0xB,
            0xC,
            0xD,
            0x20,
            0xA0,
            0x1680,
            *range(0x2000, 0x200B),
            0x2028,
            0x2029,
            0x202F,
            0x205F,
            0x3000,
            0xFEFF,
        ]
    )
    valid_whitespace: dict[str, Any] = {
        "stage": "planning",
        "title": f"{js_whitespace}Plan{js_whitespace}it{js_whitespace}",
        "detail": f"{chr(0x2003)} Detail\tline{chr(0x3000)}",
        "plan": [
            {
                "id": "a",
                "label": f"{chr(0x202F)}Step{chr(0x205F)}",
                "status": "pending",
            },
        ],
    }
    valid_non_js_ws: dict[str, Any] = {
        "stage": "planning",
        "title": f"A{chr(0x85)}B",
        "detail": f"D{chr(0x1C)}E",
    }
    high = chr(0xD800)
    low = chr(0xDC00)
    failure_cases: list[tuple[dict[str, Any], str]] = [
        (
            {
                "stage": "planning",
                "title": "bad" + high + "title",
            },
            "invalid_unicode",
        ),
        (
            {"stage": "planning", "title": "bad" + low + "title"},
            "invalid_unicode",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "detail": "bad" + high + "detail",
            },
            "invalid_unicode",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [
                    {"id": "a", "label": "bad" + low + "label", "status": "pending"},
                ],
            },
            "invalid_unicode",
        ),
        (
            {"stage": "planning", "title": chr(0xFEFF) * 10},
            "title_required",
        ),
        (
            {"stage": "planning", "title": "x" * 81},
            "title_too_long",
        ),
        (
            {"stage": "planning", "title": "😀" * 81},
            "title_too_long",
        ),
        (
            {"stage": "planning", "title": "   \n\t "},
            "title_required",
        ),
        (
            {"stage": "planning", "title": 5},
            "invalid_title",
        ),
        (
            {"stage": "planning", "title": "Title", "detail": 5},
            "invalid_detail",
        ),
        (
            {"stage": "planning", "title": "Title", "detail": "x" * 241},
            "detail_too_long",
        ),
        (
            {"stage": "planning", "title": "Title", "detail": "😀" * 241},
            "detail_too_long",
        ),
        (
            {"stage": "planning", "title": "Title", "plan": "steps"},
            "invalid_plan",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [
                    {"id": f"s{i}", "label": "Step", "status": "pending"}
                    for i in range(7)
                ],
            },
            "plan_too_long",
        ),
        (
            {"stage": "planning", "title": "Title", "plan": ["step"]},
            "invalid_plan_item",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [{"id": "Bad", "label": "Step", "status": "pending"}],
            },
            "invalid_plan_id",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [{"id": "-bad", "label": "Step", "status": "pending"}],
            },
            "invalid_plan_id",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [{"id": "a" * 25, "label": "Step", "status": "pending"}],
            },
            "invalid_plan_id",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [
                    {"id": "dup", "label": "One", "status": "done"},
                    {"id": "dup", "label": "Two", "status": "pending"},
                ],
            },
            "duplicate_plan_id",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [{"id": "a", "label": 2, "status": "pending"}],
            },
            "invalid_plan_label",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [{"id": "a", "label": " \n ", "status": "pending"}],
            },
            "plan_label_required",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [{"id": "a", "label": "x" * 61, "status": "pending"}],
            },
            "plan_label_too_long",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [{"id": "a", "label": "😀" * 61, "status": "pending"}],
            },
            "plan_label_too_long",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [{"id": "a", "label": "Step", "status": "doing"}],
            },
            "invalid_plan_status",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [{"id": "a", "label": "Step"}],
            },
            "invalid_plan_status",
        ),
        (
            {
                "stage": "planning",
                "title": "Title",
                "plan": [
                    {"id": "a", "label": "One", "status": "in_progress"},
                    {"id": "b", "label": "Two", "status": "in_progress"},
                ],
            },
            "too_many_in_progress",
        ),
    ]
    scripted = [raw for raw, _ in failure_cases]
    scripted.extend(
        [valid_unicode, valid_normalized, valid_whitespace, valid_non_js_ws],
    )
    expected_results = [
        json.dumps({"ok": False, "error": reason}, separators=(",", ":"))
        for _, reason in failure_cases
    ]
    expected_results.extend(
        ['{"ok":true}', '{"ok":true}', '{"ok":true}', '{"ok":true}'],
    )
    patch, reason = progress_plugin.create_progress_patch()
    assert reason is None
    assert patch is not None
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    custom_notifications: list[dict[str, object]] = []
    try:
        with _FakeSSEServer(scripted, "Matrix done") as server:
            env = _runtime_env(tmp_path, server.url)
            with DeepSeekHarness(
                provider="deepseek-official",
                model=FAKE_MODEL,
                cwd=str(workspace),
                dsh_home=env["DSH_HOME"],
                patches=(str(patch),),
                env=env,
                api_key=FAKE_TOKEN,
                base_url=server.url,
                request_timeout_seconds=60,
            ) as harness:
                result = harness.run(
                    "Validate matrix",
                    session_id="matrix-session",
                    on_notification=lambda item: (
                        custom_notifications.append(
                            item.payload,
                        )
                        if item.method == "atoms.progress"
                        else None
                    ),
                )
            requests = server.requests
    finally:
        progress_plugin.cleanup_progress_patch(patch)

    assert result.finish_reason == "completed"
    assert result.final_response == "Matrix done"
    assert len(requests) == len(scripted) + 1
    for index, expected in enumerate(expected_results, start=1):
        latest_result = _collect_latest_tool_result(requests[index]["body"])
        assert latest_result.get("is_error") is False
        assert _tool_result_text(latest_result) == expected
    assert custom_notifications == [
        {
            "sessionId": "matrix-session",
            "stage": "planning",
            "title": "😀" * 80,
            "detail": "😀" * 240,
            "plan": [
                {"id": "a", "label": "😀" * 60, "status": "pending"},
            ],
        },
        {
            "sessionId": "matrix-session",
            "stage": "planning",
            "title": "Plan it",
            "detail": None,
            "plan": [],
        },
        {
            "sessionId": "matrix-session",
            "stage": "planning",
            "title": "Plan it",
            "detail": "Detail line",
            "plan": [
                {"id": "a", "label": "Step", "status": "pending"},
            ],
        },
        {
            "sessionId": "matrix-session",
            "stage": "planning",
            "title": f"A{chr(0x85)}B",
            "detail": f"D{chr(0x1C)}E",
            "plan": [],
        },
    ]


def test_real_harness_child_emits_progress_and_suppresses_tool_frames(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Real child turns progress notifications into NDJSON and hides the tool."""
    _clear_proxy_env(monkeypatch)
    patch, reason = progress_plugin.create_progress_patch()
    assert reason is None
    assert patch is not None
    workspace = tmp_path / "data" / "workspaces" / "session"
    workspace.mkdir(parents=True)
    dsh_home = workspace / ".dsh-home"
    for path in (dsh_home, dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(mode=0o700, exist_ok=True)
    valid_args: dict[str, Any] = {
        "stage": "planning",
        "title": "Planning the page",
        "detail": "  Reviewing\nthe request ",
        "plan": [
            {"id": "a", "label": "Understand request", "status": "done"},
            {"id": "b", "label": "Generate pages", "status": "in_progress"},
        ],
    }
    surrogate_args: dict[str, Any] = {
        "stage": "planning",
        "title": "bad" + chr(0xD800) + "title",
        "detail": "bad" + chr(0xDC00) + "detail",
    }
    try:
        with _FakeSSEServer([surrogate_args, valid_args], "Child final text") as server:
            env = build_harness_env(
                dsh_home,
                server.url,
                FAKE_TOKEN,
            )
            backend_root = str(Path(__file__).resolve().parents[1])
            bootstrap = (
                "import sys; sys.path.insert(0, sys.argv[1]); "
                "from atoms_backend.worker.harness_child import main; main()"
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
                "session_id": "child-root-session",
                "turn_id": "00000000-0000-4000-8000-000000000001",
                "prompt": "Build a page",
                "model": FAKE_MODEL,
                "workspace_path": str(workspace),
                "gateway_base_url": server.url,
                "gateway_token": FAKE_TOKEN,
                "progress_patch_path": str(patch),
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
            reader.join(timeout=90)
            if reader.is_alive() or process.poll() is None:
                process.kill()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
            if process.stdin is not None and not process.stdin.closed:
                process.stdin.close()
            requests = server.requests
    finally:
        progress_plugin.cleanup_progress_patch(patch)

    assert "result" in result_holder
    assert result_holder["result"] == {
        "type": "result",
        "outcome": "completed",
        "final_text": "Child final text",
    }
    parsed_lines = [json.loads(line) for line in lines]
    progress_lines = [
        line
        for line in parsed_lines
        if isinstance(line, dict) and line.get("type") == "progress"
    ]
    assert progress_lines == [
        {
            "type": "progress",
            "stage": "planning",
            "title": "Planning the page",
            "detail": "Reviewing the request",
            "plan": [
                {"id": "a", "label": "Understand request", "status": "done"},
                {"id": "b", "label": "Generate pages", "status": "in_progress"},
            ],
        },
    ]
    assert all(
        line.get("type") not in {"tool_call", "tool_result"}
        for line in parsed_lines
        if isinstance(line, dict)
    )
    assert any(
        line == {"type": "delta", "text": "Child final text"}
        for line in parsed_lines
        if isinstance(line, dict)
    )
    assert len(requests) == 3
    surrogate_result = _collect_latest_tool_result(requests[1]["body"])
    assert surrogate_result.get("is_error") is False
    assert _tool_result_text(surrogate_result) == (
        '{"ok":false,"error":"invalid_unicode"}'
    )
    latest_result = _collect_latest_tool_result(requests[2]["body"])
    assert latest_result.get("is_error") is False
    assert _tool_result_text(latest_result) == '{"ok":true}'
    first_body = requests[0]["body"]
    first_system = first_body.get("system")
    assert isinstance(first_system, str)
    assert GUIDANCE_MARKER in first_system
    assert "Before using any other tool or writing any answer" in first_system
    assert PROGRESS_EXAMPLE_MARKER in first_system
    assert (
        "Write titles, details, and plan labels with plain characters" in first_system
    )
    assert "never emit HTML entities or HTML markup" in first_system
    first_user_blocks = first_body["messages"][0]["content"]
    assert any(
        isinstance(block, dict)
        and isinstance(block.get("text"), str)
        and "MUST call the `report_progress` tool once" in block["text"]
        and PROGRESS_EXAMPLE_MARKER in block["text"]
        for block in first_user_blocks
    )
