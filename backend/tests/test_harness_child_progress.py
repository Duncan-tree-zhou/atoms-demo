"""Tests for harness child progress mapping, plugin asset, and fallback."""

import hashlib
import io
import json
import stat
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pytest import MonkeyPatch

from atoms_backend.worker import harness_child, progress_plugin
from atoms_backend.worker.harness_child import (
    HarnessActivityMapper,
    _HarnessCloser,
    _run_harness_attempts,
    parse_child_config,
)


def test_activity_mapper_maps_root_progress_and_ignores_other_shapes() -> None:
    """Only valid root-session progress notifications become internal lines."""
    mapper = HarnessActivityMapper(session_id="root-session")
    lines = mapper.lines_for(
        "atoms.progress",
        {
            "sessionId": "root-session",
            "stage": "planning",
            "title": "Planning the page",
            "detail": "  raw detail  ",
            "plan": [
                {
                    "id": "a",
                    "label": "Step one",
                    "status": "in_progress",
                    "extra": "ignored",
                },
            ],
            "extra": True,
        },
    )
    assert lines == [
        {
            "type": "progress",
            "stage": "planning",
            "title": "Planning the page",
            "detail": "  raw detail  ",
            "plan": [
                {
                    "id": "a",
                    "label": "Step one",
                    "status": "in_progress",
                },
            ],
        },
    ]
    defaulted = mapper.lines_for(
        "atoms.progress",
        {"sessionId": "root-session", "stage": "analyzing", "title": "Start"},
    )
    assert defaulted == [
        {
            "type": "progress",
            "stage": "analyzing",
            "title": "Start",
            "detail": None,
            "plan": [],
        },
    ]
    assert (
        mapper.lines_for(
            "atoms.progress",
            {"sessionId": "child-session", "stage": "planning", "title": "Subagent"},
        )
        == []
    )
    assert mapper.lines_for("atoms.progress", {}) == []
    assert (
        mapper.lines_for(
            "atoms.progress",
            {"sessionId": "root-session", "stage": 1, "title": "bad"},
        )
        == []
    )
    assert (
        mapper.lines_for(
            "atoms.progress",
            {
                "sessionId": "root-session",
                "stage": "planning",
                "title": "bad-detail",
                "detail": 5,
            },
        )
        == []
    )
    assert (
        mapper.lines_for(
            "atoms.progress",
            {
                "sessionId": "root-session",
                "stage": "planning",
                "title": "bad-plan",
                "plan": "steps",
            },
        )
        == []
    )
    assert (
        mapper.lines_for(
            "atoms.progress",
            {
                "sessionId": "root-session",
                "stage": "planning",
                "title": "bad-item",
                "plan": [{"id": "a"}],
            },
        )
        == []
    )
    assert mapper.lines_for("other.method", {"sessionId": "root-session"}) == []
    high = chr(0xD800)
    low = chr(0xDC00)
    assert (
        mapper.lines_for(
            "atoms.progress",
            {
                "sessionId": "root-session",
                "stage": "planning",
                "title": f"bad{high}title",
            },
        )
        == []
    )
    assert (
        mapper.lines_for(
            "atoms.progress",
            {
                "sessionId": "root-session",
                "stage": "planning",
                "title": "Title",
                "detail": f"bad{low}detail",
            },
        )
        == []
    )
    assert (
        mapper.lines_for(
            "atoms.progress",
            {
                "sessionId": "root-session",
                "stage": "planning",
                "title": "Title",
                "plan": [
                    {
                        "id": "a",
                        "label": f"bad{high}label",
                        "status": "pending",
                    },
                ],
            },
        )
        == []
    )


def test_activity_mapper_neutralizes_surrogates_in_activity_text() -> None:
    """Surrogate activity text is neutralized and never crashes mapping."""
    mapper = HarnessActivityMapper(session_id="root-session")
    high = chr(0xD800)
    low = chr(0xDC00)
    call_payload = _tool_event_event(
        "tool/call",
        {
            "step": 1,
            "callId": f"call{high}id",
            "name": f"read{low}",
            "arguments": json.dumps({"file_path": f"bad{high}path"}),
        },
    )
    call_lines = mapper.lines_for("session.event", call_payload)
    assert len(call_lines) == 1
    result_payload = _tool_event_event(
        "tool/result",
        {
            "step": 1,
            "message": {
                "toolCallId": f"call{high}id",
                "content": [{"type": "text", "text": f"summary{low}text"}],
                "isError": False,
            },
        },
    )
    result_lines = mapper.lines_for("session.event", result_payload)
    assert len(result_lines) == 1
    assistant_payload = _tool_event_event(
        "assistant/message",
        {
            "step": 1,
            "stream": [
                {"type": "reasoning-chunks", "texts": [f"think{high}more"]},
                {"type": "text-chunks", "texts": [f"answer{low}text"]},
            ],
        },
    )
    assistant_lines = mapper.lines_for("session.event", assistant_payload)
    assert assistant_lines
    serialized = json.dumps(
        [*call_lines, *result_lines, *assistant_lines],
        ensure_ascii=False,
    )
    assert high not in serialized
    assert low not in serialized
    assert chr(0xFFFD) in serialized
    serialized.encode("utf-8")


def test_emit_line_neutralizes_surrogates_and_handles_non_utf8_stdout(
    monkeypatch: MonkeyPatch,
) -> None:
    """emit_line writes valid UTF-8 for surrogate payloads and never raises."""
    high = chr(0xD800)
    low = chr(0xDC00)
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="utf-8", write_through=True)
    monkeypatch.setattr(harness_child.sys, "stdout", stream)
    harness_child.emit_line(
        {
            "type": "delta",
            "text": f"bad{high}and{low}text",
            "nested": {"label": [f"value{high}", "😀"]},
        },
    )
    stream.flush()
    raw = buffer.getvalue().decode("utf-8")
    parsed = json.loads(raw)
    assert parsed["type"] == "delta"
    assert high not in parsed["text"]
    assert low not in parsed["text"]
    assert chr(0xFFFD) in parsed["text"]
    assert high not in parsed["nested"]["label"][0]
    assert parsed["nested"]["label"][1] == "😀"
    assert "😀" in raw

    ascii_buffer = io.BytesIO()
    ascii_stream = io.TextIOWrapper(
        ascii_buffer,
        encoding="ascii",
        write_through=True,
    )
    monkeypatch.setattr(harness_child.sys, "stdout", ascii_stream)
    harness_child.emit_line({"type": "delta", "text": "café"})
    ascii_stream.flush()
    ascii_payload = json.loads(ascii_buffer.getvalue().decode("ascii"))
    assert ascii_payload == {"type": "delta", "text": "café"}


def test_notification_callback_swallows_mapper_exceptions(
    monkeypatch: MonkeyPatch,
) -> None:
    """The child notification callback never propagates into the SDK loop."""
    mapper = HarnessActivityMapper(session_id="root-session")

    def boom(*_args: Any, **_kwargs: Any) -> list[dict[str, object]]:
        raise RuntimeError("mapper failure")

    monkeypatch.setattr(mapper, "lines_for", boom)
    callback = harness_child._make_notification_callback(mapper)  # noqa: SLF001
    callback(SimpleNamespace(method="atoms.progress", payload={"sessionId": "x"}))


def _tool_event_event(
    event_type: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    """Build one session.event payload for mapper tests."""
    return {"sessionId": "root-session", "event": {"type": event_type, "data": data}}


def test_activity_mapper_suppresses_report_progress_calls_and_results() -> None:
    """report_progress tool call/result pairs stay out of public activity."""
    mapper = HarnessActivityMapper(session_id="root-session")
    call_payload = _tool_event_event(
        "tool/call",
        {
            "step": 1,
            "callId": "call_progress",
            "name": "report_progress",
            "arguments": '{"stage":"planning","title":"Secret title"}',
        },
    )
    assert mapper.lines_for("session.event", call_payload) == []
    result_payload = _tool_event_event(
        "tool/result",
        {
            "step": 1,
            "message": {
                "toolCallId": "call_progress",
                "content": [
                    {"type": "text", "text": '{"ok":true}'},
                ],
                "isError": False,
            },
        },
    )
    assert mapper.lines_for("session.event", result_payload) == []

    other_call = _tool_event_event(
        "tool/call",
        {
            "step": 1,
            "callId": "call_read",
            "name": "read",
            "arguments": '{"file_path":"requirements.md"}',
        },
    )
    other_result = _tool_event_event(
        "tool/result",
        {
            "step": 1,
            "message": {
                "toolCallId": "call_read",
                "content": [{"type": "text", "text": "requirements"}],
                "isError": False,
            },
        },
    )
    assert mapper.lines_for("session.event", other_call) == [
        {
            "type": "tool_call",
            "step": 1,
            "call_id": "call_read",
            "name": "read",
            "arguments": '{"file_path":"requirements.md"}',
        },
    ]
    assert mapper.lines_for("session.event", other_result) == [
        {
            "type": "tool_result",
            "step": 1,
            "call_id": "call_read",
            "name": "read",
            "is_error": False,
            "summary": "requirements",
        },
    ]


def test_plugin_asset_precheck_patch_and_validation() -> None:  # noqa: PLR0915
    """The trusted plugin asset passes precheck and yields a read-only patch."""
    resolved, reason = progress_plugin.precheck_progress_plugin()
    assert reason is None
    assert resolved == progress_plugin.PLUGIN_ASSET_PATH
    digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
    assert digest == progress_plugin.PINNED_PLUGIN_SHA256
    source = resolved.read_text(encoding="utf-8")
    for forbidden in ("node:fs", "node:net", "node:http", "child_process"):
        assert forbidden not in source
    assert "fetch(" not in source
    assert "require(" not in source
    assert "Before using any other tool or writing any answer" in source
    assert "MANDATORY first action on every user request" in source
    assert "Planning the tea shop site" in source

    patch_path, reason = progress_plugin.create_progress_patch()
    assert reason is None
    assert patch_path is not None
    try:
        content = patch_path.read_text(encoding="utf-8")
        assert "- id: atoms-report-progress" in content
        assert resolved.as_uri() in content
        assert stat.S_IMODE(patch_path.stat().st_mode) == 0o444
        assert stat.S_IMODE(patch_path.parent.stat().st_mode) == 0o755
        assert progress_plugin.validate_progress_patch(patch_path)

        resolution = progress_plugin.resolve_progress_patch(patch_path)
        assert resolution is not None
        resolved_path, owns = resolution
        assert resolved_path == patch_path
        assert owns is False

        bad_patch = patch_path.parent / "bad.patch.yml"
        bad_patch.write_text("- insert: []\n", encoding="utf-8")
        bad_resolution = progress_plugin.resolve_progress_patch(bad_patch)
        assert bad_resolution is not None
        created, owns = bad_resolution
        assert created is not None
        assert created != bad_patch
        assert owns is True
        progress_plugin.cleanup_progress_patch(created)
        assert not created.parent.exists()

        writable_patch = patch_path.parent / "writable.patch.yml"
        writable_patch.write_text(
            progress_plugin.expected_patch_content(resolved),
            encoding="utf-8",
        )
        writable_patch.chmod(0o666)
        assert not progress_plugin.validate_progress_patch(writable_patch)

        workspace_dir = patch_path.parent / "workspace"
        workspace_dir.mkdir()
        inside_patch = workspace_dir / "patch.yml"
        inside_patch.write_text(
            progress_plugin.expected_patch_content(resolved),
            encoding="utf-8",
        )
        inside_patch.chmod(0o444)
        assert not progress_plugin.validate_progress_patch(
            inside_patch,
            workspace_path=workspace_dir,
        )
    finally:
        progress_plugin.cleanup_progress_patch(patch_path)


def _copy_plugin(tmp_path: Path, *, mode: int = 0o644) -> Path:
    """Copy the real plugin asset to a temp path with chosen mode."""
    copy = tmp_path / "plugin.mjs"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(progress_plugin.PLUGIN_ASSET_PATH.read_bytes())
    copy.chmod(mode)
    return copy


def test_plugin_precheck_rejects_missing_bad_hash_permissions_and_sdk(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Unsafe or incompatible assets are rejected with reason codes."""
    assert progress_plugin.precheck_progress_plugin(tmp_path / "missing.mjs") == (
        None,
        "missing",
    )

    link = tmp_path / "link.mjs"
    link.symlink_to(progress_plugin.PLUGIN_ASSET_PATH)
    assert progress_plugin.precheck_progress_plugin(link) == (None, "not_regular_file")

    writable = _copy_plugin(tmp_path / "writable", mode=0o666)
    assert progress_plugin.precheck_progress_plugin(writable) == (
        None,
        "insecure_permissions",
    )

    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir()
    corrupt = corrupt_dir / "plugin.mjs"
    corrupt.write_bytes(b"not the plugin")
    corrupt.chmod(0o644)
    assert progress_plugin.precheck_progress_plugin(corrupt) == (
        None,
        "hash_mismatch",
    )

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    inside = workspace / "plugin.mjs"
    inside.write_bytes(progress_plugin.PLUGIN_ASSET_PATH.read_bytes())
    inside.chmod(0o644)
    assert progress_plugin.precheck_progress_plugin(
        inside,
        workspace_path=workspace,
    ) == (None, "inside_workspace")

    empty = tmp_path / "empty.mjs"
    empty.write_bytes(b"")
    empty.chmod(0o644)
    assert progress_plugin.precheck_progress_plugin(empty) == (None, "invalid_size")

    monkeypatch.setattr(
        progress_plugin,
        "_installed_sdk_version",
        lambda: "9.9.9",
    )
    assert progress_plugin.precheck_progress_plugin() == (None, "unsupported_sdk")
    assert progress_plugin.resolve_progress_patch(None) is None
    assert progress_plugin.create_progress_patch() == (None, "unsupported_sdk")


def _child_config(tmp_path: Path) -> harness_child.ChildConfig:
    """Build a minimal child config for attempt-loop tests."""
    return harness_child.ChildConfig(
        session_id="root-session",
        prompt="hello",
        model="fake-model",
        workspace_path=tmp_path / "workspace",
        gateway_base_url="http://127.0.0.1:9/internal/llm/v1",
        gateway_token="fake-token",  # noqa: S106
    )


class _FakeSession:
    """Stub Harness session returning a successful completed result."""

    def run(
        self,
        prompt: str,
        *,
        on_notification: Any = None,
    ) -> SimpleNamespace:
        """Return a completed run result without a runtime."""
        return SimpleNamespace(
            final_response="Fake final",
            finish_reason="completed",
            events=[],
        )


class _FakeHarness:
    """Stub Harness instance used by attempt-loop fallback tests."""

    def __init__(self, *, fail_start: bool = False) -> None:
        self.fail_start = fail_start
        self.closed = False
        self.started = False

    def start(self) -> None:
        """Optionally fail runtime startup to exercise patch fallback."""
        if self.fail_start:
            raise RuntimeError("runtime startup failed")
        self.started = True

    def close(self) -> None:
        """Record close."""
        self.closed = True


def _run_attempts(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    *,
    started: list[Path | None],
    fail_with_patch: bool,
    patch_path: Path | None,
    owns_patch: bool = False,
) -> dict[str, object]:
    """Run the attempt loop against a scripted fake Harness factory."""
    attempt_patches: list[Path | None] = []

    def fake_start_harness(
        config: harness_child.ChildConfig,
        dsh_home: Path,
        workspace: Path,
        attempt_patch: Path | None,
        closer: _HarnessCloser,
    ) -> _FakeHarness:
        attempt_patches.append(attempt_patch)
        fail = fail_with_patch and attempt_patch is not None
        harness = _FakeHarness(fail_start=fail)
        closer.set_harness(harness)
        try:
            harness.start()
        except BaseException:
            closer.clear_harness(harness)
            harness.close()
            raise
        return harness

    monkeypatch.setattr(harness_child, "_start_harness", fake_start_harness)
    monkeypatch.setattr(harness_child, "_select_session", lambda *_: _FakeSession())
    workspace = tmp_path / "workspace"
    dsh_home = workspace / ".dsh-home"
    dsh_home.mkdir(parents=True, exist_ok=True)
    final = _run_harness_attempts(
        config=_child_config(tmp_path),
        dsh_home=dsh_home,
        workspace=workspace,
        closer=_HarnessCloser(),
        cancel_event=threading.Event(),
        done_event=threading.Event(),
        on_notification=lambda _n: None,
        secrets=(),
        patch_path=patch_path,
        owns_patch=owns_patch,
    )
    started.extend(attempt_patches)
    return final


def test_harness_attempt_falls_back_without_patch_on_startup_failure(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A runtime startup failure with the patch retries successfully without it."""
    patch, reason = progress_plugin.create_progress_patch()
    assert reason is None
    assert patch is not None
    started: list[Path | None] = []
    try:
        final = _run_attempts(
            tmp_path,
            monkeypatch,
            started=started,
            fail_with_patch=True,
            patch_path=patch,
            owns_patch=True,
        )
    finally:
        progress_plugin.cleanup_progress_patch(patch)
    assert started == [patch, None]
    assert final == {
        "type": "result",
        "outcome": "completed",
        "final_text": "Fake final",
    }
    assert not patch.parent.exists()


def test_harness_attempt_without_patch_runs_single_attempt(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Unavailable plugin assets run exactly one attempt without a patch."""
    started: list[Path | None] = []
    final = _run_attempts(
        tmp_path,
        monkeypatch,
        started=started,
        fail_with_patch=False,
        patch_path=None,
    )
    assert started == [None]
    assert final["outcome"] == "completed"


def test_harness_attempt_surrogate_notifications_never_fail_turn(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A surrogate activity notification and final text still complete safely."""
    high = chr(0xD800)
    low = chr(0xDC00)
    buffer = io.BytesIO()
    stream = io.TextIOWrapper(buffer, encoding="utf-8", write_through=True)
    monkeypatch.setattr(harness_child.sys, "stdout", stream)
    mapper = HarnessActivityMapper(session_id="root-session")
    callback = harness_child._make_notification_callback(mapper)  # noqa: SLF001

    class SurrogateSession:
        def run(self, prompt: str, *, on_notification: Any = None) -> SimpleNamespace:
            if on_notification is not None:
                on_notification(
                    SimpleNamespace(
                        method="session.event",
                        payload=_tool_event_event(
                            "tool/call",
                            {
                                "step": 1,
                                "callId": f"call{high}",
                                "name": "read",
                                "arguments": json.dumps({"file_path": f"bad{low}path"}),
                            },
                        ),
                    ),
                )
            return SimpleNamespace(
                final_response=f"final{high}answer",
                finish_reason="completed",
                events=[],
            )

    class SurrogateHarness(_FakeHarness):
        pass

    monkeypatch.setattr(
        harness_child,
        "_start_harness",
        lambda *_args, **_kwargs: SurrogateHarness(),
    )
    monkeypatch.setattr(
        harness_child,
        "_select_session",
        lambda *_args, **_kwargs: SurrogateSession(),
    )
    workspace = tmp_path / "workspace"
    dsh_home = workspace / ".dsh-home"
    dsh_home.mkdir(parents=True, exist_ok=True)
    final = _run_harness_attempts(
        config=_child_config(tmp_path),
        dsh_home=dsh_home,
        workspace=workspace,
        closer=_HarnessCloser(),
        cancel_event=threading.Event(),
        done_event=threading.Event(),
        on_notification=callback,
        secrets=(),
        patch_path=None,
        owns_patch=False,
    )
    stream.flush()
    assert final["outcome"] == "completed"
    assert isinstance(final["final_text"], str)
    assert high not in final["final_text"]
    assert chr(0xFFFD) in final["final_text"]
    raw_output = buffer.getvalue().decode("utf-8")
    assert raw_output
    assert high not in raw_output
    assert low not in raw_output


def test_parse_child_config_accepts_optional_progress_patch(
    tmp_path: Path,
) -> None:
    """Optional progress patch paths parse safely; invalid optional values drop."""
    valid = {
        "type": "start",
        "session_id": "s",
        "prompt": "p",
        "model": "m",
        "workspace_path": str(tmp_path),
        "gateway_base_url": "http://127.0.0.1/internal/llm/v1",
        "gateway_token": "token",
    }
    without = parse_child_config(valid)
    assert without is not None
    assert without.progress_patch_path is None
    patch_text = str(tmp_path / "p.yml")
    with_patch = parse_child_config({**valid, "progress_patch_path": patch_text})
    assert with_patch is not None
    assert with_patch.progress_patch_path == Path(patch_text)
    invalid_patch = parse_child_config({**valid, "progress_patch_path": 123})
    assert invalid_patch is not None
    assert invalid_patch.progress_patch_path is None
