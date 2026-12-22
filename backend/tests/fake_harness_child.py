"""Test double speaking the Harness child stdio protocol."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def emit(line: dict[str, Any]) -> None:
    """Write one protocol line to stdout."""
    sys.stdout.write(json.dumps(line, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _wait_for_cancel() -> None:
    """Block on stdin until a cancel command or EOF arrives."""
    for raw_line in sys.stdin:
        if not raw_line.strip():
            continue
        try:
            command = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if isinstance(command, dict) and command.get("type") == "cancel":
            return


def _run_cancel_script() -> None:
    """Emit working delta, wait for cancel, then report cancelled."""
    emit({"type": "delta", "text": "fake-working "})
    _wait_for_cancel()
    emit({"type": "delta", "text": "fake-cancelling "})
    emit({"type": "result", "outcome": "cancelled"})


def _run_group_script(workspace: Path) -> None:
    """Spawn a grandchild sleeper in the same process group, then wait."""
    sleeper = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
    )
    (workspace / "grandchild.pid").write_text(str(sleeper.pid), encoding="utf-8")
    emit({"type": "delta", "text": "fake-group "})
    _wait_for_cancel()


def _seed_turn_artifacts(workspace: Path) -> None:
    """Seed a spill artifact and a durable session file inside the workspace."""
    dsh_home = workspace / ".dsh-home"
    spill = dsh_home / "tmp" / "dsh-spill-test"
    spill.mkdir(parents=True, exist_ok=True)
    (spill / "out.txt").write_text("spill", encoding="utf-8")
    session = dsh_home / "sessions" / "project" / "session-1"
    session.mkdir(parents=True, exist_ok=True)
    (session / "session.v4.jsonl.zstd").write_text("durable", encoding="utf-8")
    app_dir = workspace / "app" / "src"
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / "keep.txt").write_text("keep", encoding="utf-8")


def _run_prompt(  # noqa: C901, PLR0912, PLR0915
    workspace: Path, prompt: str
) -> None:
    """Run the scripted behavior selected by the prompt."""
    if "fake-spill-complete" in prompt:
        _seed_turn_artifacts(workspace)
        emit({"type": "delta", "text": "fake-spill "})
        emit(
            {
                "type": "result",
                "outcome": "completed",
                "final_text": "Fake spilled complete",
            },
        )
    elif "fake-spill-error" in prompt:
        _seed_turn_artifacts(workspace)
        emit({"type": "delta", "text": "fake-spill "})
        emit(
            {
                "type": "result",
                "outcome": "error",
                "code": "model_error",
                "message": "Fake spilled error",
            },
        )
    elif "fake-spill-cancel" in prompt:
        _seed_turn_artifacts(workspace)
        emit({"type": "delta", "text": "fake-spill "})
        _wait_for_cancel()
        emit({"type": "result", "outcome": "cancelled"})
    elif "fake-cancel" in prompt:
        _run_cancel_script()
    elif "fake-error" in prompt:
        emit({"type": "delta", "text": "fake-err "})
        emit(
            {
                "type": "result",
                "outcome": "error",
                "code": "model_error",
                "message": "Fake worker model error",
            },
        )
    elif "fake-session-token-limit" in prompt:
        emit({"type": "delta", "text": "fake-limit "})
        emit(
            {
                "type": "result",
                "outcome": "error",
                "code": "session_token_limit_reached",
                "message": (
                    "This session has reached its 100M token limit. "
                    "Start a new session to continue."
                ),
            },
        )
    elif "fake-llm-too-large" in prompt:
        emit({"type": "delta", "text": "fake-too-large "})
        emit(
            {
                "type": "result",
                "outcome": "error",
                "code": "model_error",
                "message": "The request body is too large.",
            },
        )
    elif "fake-hang" in prompt:
        emit({"type": "delta", "text": "fake-hang "})
        time.sleep(30)
    elif "fake-stubborn" in prompt:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        emit({"type": "delta", "text": "fake-stubborn "})
        time.sleep(0.8)
    elif "fake-group" in prompt:
        _run_group_script(workspace)
    elif "fake-surrogate" in prompt:
        high = chr(0xD800)
        low = chr(0xDC00)
        emit({"type": "delta", "text": f"fake{high}delta"})
        emit({"type": "thinking_delta", "step": 1, "text": f"think{high}"})
        emit(
            {
                "type": "tool_call",
                "step": 1,
                "call_id": f"call{high}",
                "name": "read",
                "arguments": json.dumps({"file_path": f"bad{low}path"}),
            },
        )
        emit(
            {
                "type": "tool_result",
                "step": 1,
                "call_id": f"call{high}",
                "name": "read",
                "is_error": False,
                "summary": f"sum{low}mary",
            },
        )
        emit(
            {
                "type": "progress",
                "stage": "planning",
                "title": f"bad{high}progress",
                "detail": None,
                "plan": [],
            },
        )
        emit(
            {
                "type": "result",
                "outcome": "completed",
                "final_text": f"final{high}text",
            },
        )
    elif "fake-progress" in prompt:
        emit({"type": "delta", "text": "fake-progress "})
        emit(
            {
                "type": "progress",
                "stage": "planning",
                "title": "Planning the page",
                "detail": None,
                "plan": [
                    {
                        "id": "analyze",
                        "label": "Understand request",
                        "status": "done",
                    },
                ],
                "ignored": "extra",
            },
        )
        emit({"type": "progress", "stage": 1, "title": "bad-stage"})
        emit(
            {"type": "progress", "stage": "planning", "title": "bad-plan", "plan": "x"}
        )
        emit(
            {
                "type": "progress",
                "stage": "planning",
                "title": "ok",
                "plan": [{"id": "a"}],
            },
        )
        emit({"type": "delta", "text": "done"})
        emit(
            {
                "type": "result",
                "outcome": "completed",
                "final_text": "Fake final: fake-progress",
            },
        )
    elif "fake-activity" in prompt:
        emit({"type": "delta", "text": "fake-activity "})
        emit({"type": "thinking_delta", "step": 1, "text": "plan-1"})
        emit({"type": "thinking_delta", "step": 1, "text": "plan-2"})
        emit({"type": "thinking_end", "step": 1})
        emit(
            {
                "type": "tool_call",
                "step": 1,
                "call_id": "toolu_1",
                "name": "read",
                "arguments": '{"file_path":"requirements.md"}',
            },
        )
        emit(
            {
                "type": "tool_result",
                "step": 1,
                "call_id": "toolu_1",
                "name": "read",
                "is_error": False,
                "summary": "requirements text",
            },
        )
        # Malformed activity lines must be skipped without failing the turn.
        emit({"type": "thinking_delta", "step": True, "text": "bad-step"})
        emit({"type": "thinking_end", "step": "1"})
        emit(
            {
                "type": "tool_call",
                "step": 1,
                "call_id": "",
                "name": "read",
                "arguments": "{}",
            },
        )
        emit(
            {
                "type": "tool_result",
                "step": 1,
                "call_id": "toolu_1",
                "name": "read",
                "is_error": "no",
                "summary": "bad",
            },
        )
        emit({"type": "thinking_delta", "step": 1, "text": ""})
        emit({"type": "delta", "text": "done"})
        emit(
            {
                "type": "result",
                "outcome": "completed",
                "final_text": "Fake final: fake-activity",
            },
        )
    else:
        emit({"type": "delta", "text": "fake-"})
        emit({"type": "delta", "text": prompt})
        emit(
            {
                "type": "result",
                "outcome": "completed",
                "final_text": f"Fake final: {prompt}",
            },
        )


def main() -> None:
    """Run the scripted fake child turn."""
    first_line = sys.stdin.readline()
    start = json.loads(first_line) if first_line.strip() else {}
    workspace = Path(start["workspace_path"])
    start["env_keys"] = sorted(os.environ.keys())
    (workspace / "child-meta.json").write_text(
        json.dumps(
            {
                "env": dict(os.environ),
                "cwd": str(Path.cwd()),
                "start": start,
            },
        ),
        encoding="utf-8",
    )
    _run_prompt(workspace, start.get("prompt", ""))


if __name__ == "__main__":
    main()
