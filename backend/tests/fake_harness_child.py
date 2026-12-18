"""Test double speaking the Harness child stdio protocol."""

import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any


def emit(line: dict[str, Any]) -> None:
    """Write one protocol line to stdout."""
    sys.stdout.write(json.dumps(line, separators=(",", ":")) + "\n")
    sys.stdout.flush()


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
    prompt = start.get("prompt", "")
    if "fake-cancel" in prompt:
        emit({"type": "delta", "text": "fake-working "})
        for raw_line in sys.stdin:
            if not raw_line.strip():
                continue
            try:
                command = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if isinstance(command, dict) and command.get("type") == "cancel":
                emit({"type": "delta", "text": "fake-cancelling "})
                emit({"type": "result", "outcome": "cancelled"})
                return
        emit(
            {
                "type": "result",
                "outcome": "error",
                "code": "internal_error",
                "message": "stdin closed",
            },
        )
        return
    if "fake-error" in prompt:
        emit({"type": "delta", "text": "fake-err "})
        emit(
            {
                "type": "result",
                "outcome": "error",
                "code": "model_error",
                "message": "Fake worker model error",
            },
        )
        return
    if "fake-hang" in prompt:
        emit({"type": "delta", "text": "fake-hang "})
        time.sleep(30)
        return
    if "fake-stubborn" in prompt:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        emit({"type": "delta", "text": "fake-stubborn "})
        time.sleep(0.8)
        return
    emit({"type": "delta", "text": "fake-"})
    emit({"type": "delta", "text": prompt})
    emit(
        {
            "type": "result",
            "outcome": "completed",
            "final_text": f"Fake final: {prompt}",
        },
    )


if __name__ == "__main__":
    main()
