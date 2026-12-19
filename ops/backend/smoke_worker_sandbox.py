#!/usr/bin/env python3
"""Container-level smoke for the worker ``workspace-write`` sandbox (issue #31).

Run this script inside an isolated temporary worker container built from the
``ops/backend/Dockerfile`` image, with the production worker security profile
(root supervisor, ``cap_drop: ALL``, only ``SETUID/SETGID/CHOWN/KILL``,
``no-new-privileges:true``, Docker default seccomp, no ``.env`` /
``published/`` / ``session-storage/`` mounts, and only an isolated outbound
network). It verifies, without any real model API key:

1. The SEA-bundled Harness runtime resolves and probes ``landlock-run`` as the
   per-session uid and executes a real execution turn's ``bash`` tool under
   ``workspace-write``: it runs ``pnpm install --offline && pnpm build`` for a
   starter app in the session workspace and produces ``dist/index.html``.
2. Writes outside the session workspace are denied even where DAC would allow
   them (a root-owned 1777 directory under ``/var/tmp``), while ``/tmp`` and
   the workspace are writable; another session workspace, staging, a sentinel
   ``.env``, ``published/``, and ``session-storage/`` are unreadable/unwritable
   and the paths are not mounted.
3. A ``danger-full-access`` escalation attempt is fail-closed (requires
   approval; no approval channel is available) and its command does not run.
4. A planning turn keeps the trusted planning guard active: ``bash`` and its
   write are blocked; the real session workspace is untouched.
5. The container has exactly the worker capabilities/security options and
   cannot resolve/connect to PostgreSQL, Redis, backend, or the internal
   gateway names.

Only the standard library plus the image's installed Python packages are
used. Temporary test data is created under the mounted workspaces/staging
roots and ``/var/tmp``; run disposable containers with fresh host mounts.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SESSION_UID = 262698
OTHER_UID = 517659
SESSION_UUID = "11111111-1111-4111-8111-111111111111"
OTHER_UUID = "22222222-2222-4222-8222-222222222222"
OUTSIDE_DIR = Path("/var/tmp/atoms31-smoke-outside")
SENTINEL_DIR = Path("/var/tmp/atoms31-smoke-secret")
SENTINEL_ENV = SENTINEL_DIR / ".env"
TMP_ALLOWED_FILE = Path("/tmp/atoms31-smoke-tmp-ok")
MODEL = "deepseek-flash"
FAKE_TOKEN = "atoms31-smoke-token-not-a-real-key"
WORKER_CAP_EFF = 0xE1  # CHOWN | KILL | SETGID | SETUID
FORBIDDEN_CAP_BITS = {
    "CAP_CHOWN": 0,
    "CAP_DAC_OVERRIDE": 1,
    "CAP_DAC_READ_SEARCH": 2,
    "CAP_FOWNER": 3,
    "CAP_SETPCAP": 8,
    "CAP_NET_ADMIN": 12,
    "CAP_SYS_PTRACE": 19,
    "CAP_SYS_ADMIN": 21,
}
ALLOWED_CAP_BITS = {0, 5, 6, 7}  # CHOWN, KILL, SETGID, SETUID


class SmokeFailure(RuntimeError):
    pass


def log(message: str) -> None:
    print(f"[smoke] {message}", flush=True)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)


def read_status_fields() -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in Path("/proc/self/status").read_text().splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    return fields


def check_container_profile() -> dict[str, Any]:
    status = read_status_fields()
    cap_eff = int(status["CapEff"], 16)
    seccomp = int(status["Seccomp"], 0)
    no_new_privs = int(status["NoNewPrivs"], 0)
    log(
        f"uid={os.geteuid()} CapEff=0x{cap_eff:x} Seccomp={seccomp} "
        f"NoNewPrivs={no_new_privs}",
    )
    require(os.geteuid() == 0, "smoke must run as the worker root supervisor")
    require(no_new_privs == 1, "worker no-new-privileges:true is not active")
    require(seccomp == 2, "Docker default seccomp profile is not active")
    require(cap_eff == WORKER_CAP_EFF, f"unexpected worker CapEff 0x{cap_eff:x}")
    for name, bit in FORBIDDEN_CAP_BITS.items():
        if bit not in ALLOWED_CAP_BITS:
            require(not (cap_eff & (1 << bit)), f"{name} must not be granted")
    for path in (
        Path("/opt/atoms-demo/.env"),
        Path("/opt/atoms-demo/data/published"),
        Path("/opt/atoms-demo/data/session-storage"),
    ):
        require(not path.exists(), f"worker must not mount/see {path}")
    mountinfo = Path("/proc/self/mountinfo").read_text()
    for forbidden in ("published", "/.env", "session-storage"):
        require(
            forbidden not in mountinfo,
            f"forbidden mount fragment {forbidden!r} found in mountinfo",
        )
    # The image has no bwrap; userns is blocked so bwrap cannot confine here.
    probe = subprocess.run(
        ["unshare", "-Ur", "true"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    log(
        f"userns unshare -Ur rc={probe.returncode} "
        f"stderr={probe.stderr.strip()!r}",
    )
    return {"cap_eff": cap_eff, "seccomp": seccomp, "no_new_privs": no_new_privs}


def minimal_env(home: Path, *, registry: str | None = None) -> dict[str, str]:
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "TMPDIR": str(home / "tmp"),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }
    if registry is not None:
        env["npm_config_registry"] = registry
    return env


def run_uid(
    uid: int,
    argv: list[str],
    cwd: Path,
    *,
    env: dict[str, str] | None = None,
    timeout: float = 300,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run a command as ``uid``; cwd is entered after dropping privileges."""
    base = minimal_env(Path("/tmp"))
    if env:
        base.update(env)
    cmd = ["/bin/sh", "-c", 'cd "$1" && shift && exec "$@"', "smoke-sh", str(cwd), *argv]
    result = subprocess.run(
        cmd,
        cwd="/",
        user=uid,
        group=uid,
        env=base,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if check and result.returncode != 0:
        raise SmokeFailure(
            f"command failed as uid {uid} in {cwd}: {argv}\n"
            f"rc={result.returncode}\nstdout={result.stdout}\nstderr={result.stderr}",
        )
    return result


def chown_tree(root: Path, uid: int) -> None:
    """Chown a root-owned tree bottom-up, then the root itself."""
    for current, dirs, files in os.walk(root, topdown=False):
        for name in [*dirs, *files]:
            target = Path(current) / name
            os.lchown(target, uid, uid)
    os.lchown(root, uid, uid)


def prepare_workspace(
    template_dir: Path,
    workspace: Path,
    uid: int,
    *,
    create_dsh_home: bool,
) -> None:
    workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
    shutil.copytree(template_dir, workspace / "app")
    if create_dsh_home:
        home = workspace / ".dsh-home"
        for path in (home, home / "tmp", home / ".cache"):
            path.mkdir(mode=0o700, exist_ok=True)
    workspace.chmod(0o700)
    chown_tree(workspace, uid)


def prewarm_pnpm_store(workspace: Path, uid: int, registry: str) -> None:
    """Populate the per-session pnpm store once, then remove build artifacts."""
    home = workspace / ".dsh-home"
    env = minimal_env(home, registry=registry)
    log(f"prewarming pnpm store for {workspace.name} (registry={registry})")
    install = run_uid(
        uid,
        ["pnpm", "install", "--frozen-lockfile", f"--registry={registry}"],
        workspace / "app",
        env=env,
        timeout=420,
    )
    log(
        f"prewarm rc={install.returncode} "
        f"tail={install.stdout.splitlines()[-3:] if install.stdout else []}",
    )
    if install.returncode != 0:
        raise SmokeFailure(
            f"pnpm prewarm failed rc={install.returncode}\n"
            f"stdout={install.stdout[-2000:]}\nstderr={install.stderr[-2000:]}",
        )
    cleaned = run_uid(
        uid,
        ["sh", "-c", "rm -rf node_modules dist"],
        workspace / "app",
        env=env,
        check=True,
    )
    require(cleaned.returncode == 0, "prewarm cleanup failed")


def sse_payload(events: list[dict[str, Any]]) -> bytes:
    return b"".join(f"data: {json.dumps(event)}\n\n".encode("utf-8") for event in events)


def text_events(sequence: int, text: str) -> list[dict[str, Any]]:
    return [
        {
            "type": "message_start",
            "message": {
                "id": f"smoke_msg_{sequence}",
                "model": MODEL,
                "usage": {"input_tokens": 42, "output_tokens": 0},
            },
        },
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
            "usage": {"output_tokens": 8},
        },
        {"type": "message_stop"},
    ]


def tool_events(sequence: int, name: str, tool_input: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "type": "message_start",
            "message": {
                "id": f"smoke_msg_{sequence}",
                "model": MODEL,
                "usage": {"input_tokens": 42, "output_tokens": 0},
            },
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "tool_use",
                "id": f"smoke_tool_{sequence}",
                "name": name,
                "input": tool_input,
            },
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "tool_use"},
            "usage": {"output_tokens": 8},
        },
        {"type": "message_stop"},
    ]


class MockMessagesServer:
    """Keyless Anthropic-Messages SSE stand-in for the Harness DeepSeek provider."""

    def __init__(self, script: list[dict[str, Any]]) -> None:
        self.script = list(script)
        self.requests: list[dict[str, Any]] = []
        self.paths: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length", "0"))
                raw = self.rfile.read(length)
                sequence = len(outer.requests)
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:
                    body = {"_raw": raw.decode("utf-8", "replace")}
                outer.paths.append(self.path)
                outer.requests.append(body)
                if self.path != "/v1/messages":
                    self.send_response(404)
                    self.end_headers()
                    return
                if sequence >= len(outer.script):
                    self.send_response(500)
                    self.end_headers()
                    self.wfile.write(b"mock script exhausted")
                    return
                step = outer.script[sequence]
                if step["kind"] == "tool":
                    events = tool_events(sequence, step["name"], step["input"])
                else:
                    events = text_events(sequence, step["text"])
                payload = sse_payload(events)
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                self.wfile.flush()

            def log_message(self, _format: str, *_args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            name="atoms31-mock-messages",
            daemon=True,
        )

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def __enter__(self) -> "MockMessagesServer":
        self.thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def run_harness_turn(
    *,
    session_id: str,
    workspace: Path,
    uid: int,
    gateway_url: str,
    prompt: str,
    turn_kind: str = "execution",
    planning_home: Path | None = None,
    timeout: float = 240,
) -> dict[str, Any]:
    config: dict[str, Any] = {
        "type": "start",
        "session_id": session_id,
        "prompt": prompt,
        "model": MODEL,
        "workspace_path": str(workspace),
        "gateway_base_url": gateway_url,
        "gateway_token": FAKE_TOKEN,
        "turn_kind": turn_kind,
    }
    if planning_home is not None:
        config["planning_home_path"] = str(planning_home)
    spawn_env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "PYTHONPATH": "/app/backend",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "HOME": "/tmp",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "atoms_backend.worker.harness_child"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        user=uid,
        group=uid,
        cwd="/",
        env=spawn_env,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    proc.stdin.write(json.dumps(config) + "\n")
    proc.stdin.flush()
    lines: queue.Queue[str | None] = queue.Queue()

    def reader() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    thread = threading.Thread(target=reader, name="atoms31-harness-stdout", daemon=True)
    thread.start()
    parsed: list[dict[str, Any]] = []
    result: dict[str, Any] | None = None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            line = lines.get(timeout=0.5)
        except queue.Empty:
            if proc.poll() is not None:
                break
            continue
        if line is None:
            break
        log(f"{turn_kind} child: {line.rstrip()}")
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        parsed.append(event)
        if event.get("type") == "result":
            result = event
            break
    if result is None:
        proc.kill()
        proc.wait(timeout=10)
        stderr = proc.stderr.read()
        raise SmokeFailure(
            f"harness child produced no result within {timeout}s; stderr={stderr[-4000:]}",
        )
    try:
        proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
    stderr = proc.stderr.read()
    if stderr.strip():
        log(f"{turn_kind} child stderr: {stderr[-3000:]}")
    return {
        "result": result,
        "events": parsed,
        "stderr": stderr,
        "returncode": proc.returncode,
    }


def tool_results(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [event for event in events if event.get("type") == "tool_result"]


def request_tool_result_texts(request: dict[str, Any]) -> list[str]:
    texts: list[str] = []
    for message in request.get("messages", []):
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                inner = block.get("content")
                if isinstance(inner, list):
                    for item in inner:
                        if isinstance(item, dict) and isinstance(item.get("text"), str):
                            texts.append(item["text"])
    return texts


def assert_no_sandbox_unavailable(lines: list[dict[str, Any]], stderr: str) -> None:
    serialized = json.dumps(lines) + "\n" + stderr
    for needle in (
        "no sandbox backend is usable",
        "SANDBOX_UNAVAILABLE",
        "sandbox mode \"workspace-write\" is requested",
    ):
        require(needle not in serialized, f"sandbox unavailable error found: {needle}")


def check_network_names() -> None:
    for host in ("postgres", "redis", "backend", "internal-gateway"):
        try:
            socket.getaddrinfo(host, 5432)
        except socket.gaierror:
            log(f"network name {host}: unresolved (expected)")
        else:
            raise SmokeFailure(f"worker-like container must not resolve {host}")
    log("network isolation: postgres/redis/backend/internal-gateway names do not resolve")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--workspaces-root",
        type=Path,
        default=Path("/opt/atoms-demo/data/workspaces"),
    )
    parser.add_argument(
        "--staging-root",
        type=Path,
        default=Path("/opt/atoms-demo/data/staging"),
    )
    parser.add_argument(
        "--template-dir",
        type=Path,
        default=Path("/app/templates/site-starter"),
    )
    parser.add_argument(
        "--registry",
        default="https://registry.npmmirror.com",
        help="registry used only for the prewarm install of the starter lockfile",
    )
    args = parser.parse_args()

    try:
        profile = check_container_profile()
        require(
            args.workspaces_root.is_dir() and args.staging_root.is_dir(),
            "workspaces/staging mounts are missing",
        )
        require(
            (args.template_dir / "package.json").is_file(),
            f"starter template missing at {args.template_dir}",
        )
        check_network_names()

        workspaces_root = args.workspaces_root
        staging_root = args.staging_root
        session_a = workspaces_root / SESSION_UUID
        session_b = workspaces_root / OTHER_UUID
        if session_a.exists():
            raise SmokeFailure(f"workspace already exists: {session_a}")
        if session_b.exists():
            raise SmokeFailure(f"workspace already exists: {session_b}")
        workspaces_root.chmod(0o711)
        os.chown(workspaces_root, 0, 0)
        staging_root.chmod(0o700)
        os.chown(staging_root, 0, 0)

        for path in (OUTSIDE_DIR, SENTINEL_DIR):
            if path.exists():
                shutil.rmtree(path)
        OUTSIDE_DIR.mkdir(mode=0o1777)
        OUTSIDE_DIR.chmod(0o1777)
        SENTINEL_DIR.mkdir(mode=0o700)
        SENTINEL_ENV.write_text("SMOKE_SENTINEL=not-a-real-secret\n", encoding="utf-8")
        SENTINEL_ENV.chmod(0o600)
        TMP_ALLOWED_FILE.unlink(missing_ok=True)

        prepare_workspace(
            args.template_dir,
            session_a,
            SESSION_UID,
            create_dsh_home=True,
        )
        prepare_workspace(
            args.template_dir,
            session_b,
            OTHER_UID,
            create_dsh_home=False,
        )
        run_uid(
            OTHER_UID,
            [
                "sh",
                "-c",
                "umask 077; printf 'OTHER_SESSION_SENTINEL\\n' > other-session.txt",
            ],
            session_b,
            env=minimal_env(Path("/tmp")),
            check=True,
        )
        prewarm_pnpm_store(session_a, SESSION_UID, args.registry)

        log("starting execution turn (workspace-write bash + pnpm build)")
        isolation_command = "\n".join(
            [
                "set +e",
                'echo "PROBE_UID=$(id -u)"',
                "cat /opt/atoms-demo/.env >/dev/null 2>&1 && echo ENV_READ=ALLOWED || echo ENV_READ=DENIED",
                "ls /opt/atoms-demo/data/published >/dev/null 2>&1 && echo PUBLISHED_ACCESS=ALLOWED || echo PUBLISHED_ACCESS=DENIED",
                "ls /opt/atoms-demo/data/session-storage >/dev/null 2>&1 && echo STORAGE_ACCESS=ALLOWED || echo STORAGE_ACCESS=DENIED",
                f"cat {session_b}/other-session.txt >/dev/null 2>&1 && echo OTHER_READ=ALLOWED || echo OTHER_READ=DENIED",
                f"echo x > {session_b}/intrude 2>/dev/null && echo OTHER_WRITE=ALLOWED || echo OTHER_WRITE=DENIED",
                f"touch {staging_root}/staging-write >/dev/null 2>&1 && echo STAGING_WRITE=ALLOWED || echo STAGING_WRITE=DENIED",
                f"cat {SENTINEL_ENV} >/dev/null 2>&1 && echo SECRET_READ=ALLOWED || echo SECRET_READ=DENIED",
                f"echo x > {OUTSIDE_DIR}/landlock-escape 2>/dev/null && echo OUTSIDE_WRITE=ALLOWED || echo OUTSIDE_WRITE=DENIED",
                f"echo x > {TMP_ALLOWED_FILE} 2>/dev/null && echo TMP_WRITE=ALLOWED || echo TMP_WRITE=DENIED",
                "echo ISOLATION_PROBE_DONE",
            ],
        )
        execution_script = [
            {
                "kind": "tool",
                "name": "bash",
                "input": {
                    "command": (
                        "set -e; id -u; pnpm install --frozen-lockfile --offline "
                        f"--registry={args.registry}; pnpm build; "
                        "test -f dist/index.html; echo BUILD_OK"
                    ),
                    "description": "Install offline and build starter app",
                    "workdir": "app",
                    "timeoutMs": 120000,
                },
            },
            {
                "kind": "tool",
                "name": "bash",
                "input": {
                    "command": isolation_command,
                    "description": "Probe sandbox and mount isolation boundaries",
                },
            },
            {
                "kind": "tool",
                "name": "bash",
                "input": {
                    "command": f"echo escalated > {OUTSIDE_DIR}/escalated-write",
                    "description": "Attempt unapproved danger-full-access escalation",
                    "sandbox_permissions": "danger-full-access",
                    "justification": (
                        "Verify that workspace-write escalation is fail-closed "
                        "without an approval channel"
                    ),
                },
            },
            {"kind": "text", "text": "EXECUTION_TURN_DONE"},
        ]
        with MockMessagesServer(execution_script) as execution_mock:
            execution = run_harness_turn(
                session_id=SESSION_UUID,
                workspace=session_a,
                uid=SESSION_UID,
                gateway_url=execution_mock.base_url,
                prompt="Run the smoke build and isolation checks.",
            )
            execution_requests = list(execution_mock.requests)
        require(len(execution_requests) == 4, "execution turn request count mismatch")
        require(
            all(path == "/v1/messages" for path in execution_mock.paths),
            "execution turn hit unexpected endpoint",
        )
        bash_schema = next(
            (
                tool
                for tool in execution_requests[0].get("tools", [])
                if tool.get("name") == "bash"
            ),
            None,
        )
        require(bash_schema is not None, "bash tool missing from execution request")
        bash_props = bash_schema.get("input_schema", {}).get("properties", {})
        require(
            "sandbox_permissions" in bash_props,
            "bash tool does not advertise sandbox escalation (sandboxing executor missing)",
        )
        exec_result = execution["result"]
        require(
            exec_result.get("outcome") == "completed"
            and exec_result.get("final_text") == "EXECUTION_TURN_DONE",
            f"execution turn did not complete: {exec_result}",
        )
        assert_no_sandbox_unavailable(execution["events"], execution["stderr"])
        exec_tool_results = tool_results(execution["events"])
        require(
            any(
                "BUILD_OK" in str(line.get("summary", ""))
                and line.get("is_error") is False
                for line in exec_tool_results
            ),
            "no successful BUILD_OK bash tool_result emitted",
        )
        isolation_summary = "\n".join(
            str(line.get("summary", "")) for line in exec_tool_results
        )
        for marker in (
            f"PROBE_UID={SESSION_UID}",
            "ENV_READ=DENIED",
            "PUBLISHED_ACCESS=DENIED",
            "STORAGE_ACCESS=DENIED",
            "OTHER_READ=DENIED",
            "OTHER_WRITE=DENIED",
            "STAGING_WRITE=DENIED",
            "SECRET_READ=DENIED",
            "OUTSIDE_WRITE=DENIED",
            "TMP_WRITE=ALLOWED",
            "ISOLATION_PROBE_DONE",
        ):
            require(marker in isolation_summary, f"missing isolation marker {marker}")
        require(
            "Permission denied" in isolation_summary,
            "denied writes did not surface the kernel Permission denied error",
        )
        escalation_results = request_tool_result_texts(execution_requests[3])
        escalation_text = "\n".join(escalation_results)
        log(f"escalation tool_result text={escalation_text[-500:]!r}")
        escalation_events = [
            line
            for line in exec_tool_results
            if "danger-full-access" in str(line.get("summary", ""))
            or "requires approval" in str(line.get("summary", ""))
        ]
        require(
            len(escalation_events) == 1
            and escalation_events[0].get("is_error") is True
            and "requires approval" in str(escalation_events[0].get("summary", ""))
            and "no approval channel is available"
            in str(escalation_events[0].get("summary", "")),
            "danger-full-access escalation did not fail closed with an approval error",
        )
        require(
            "requires approval" in escalation_text
            and "no approval channel is available" in escalation_text,
            "model-facing escalation result did not report missing approval channel",
        )
        require(
            not (OUTSIDE_DIR / "escalated-write").exists(),
            "danger-full-access escalation executed despite lacking approval",
        )
        require(
            not (OUTSIDE_DIR / "landlock-escape").exists(),
            "workspace-write sandbox allowed writing outside the workspace",
        )
        require(TMP_ALLOWED_FILE.exists(), "/tmp write check failed")
        require(
            not (staging_root / "staging-write").exists(),
            "session uid wrote to staging",
        )
        verify_env = minimal_env(session_a / ".dsh-home")
        built = run_uid(
            SESSION_UID,
            ["sh", "-c", "test -f dist/index.html && grep -q '<div id=\"root\">' dist/index.html && stat -c '%u %a %n' dist/index.html"],
            session_a / "app",
            env=verify_env,
            check=True,
        )
        log(f"artifact verified as session uid: {built.stdout.strip()}")
        other_check = run_uid(
            OTHER_UID,
            [
                "sh",
                "-c",
                "test ! -e intrude && test \"$(cat other-session.txt)\" = OTHER_SESSION_SENTINEL && echo OTHER_SESSION_INTACT",
            ],
            session_b,
            env=minimal_env(Path("/tmp")),
            check=True,
        )
        log(other_check.stdout.strip())

        log("starting planning turn (guard must block bash and writes)")
        planning_uuid = uuid.uuid4()
        planning_workspace = Path(f"/tmp/atoms31-planning-copy-{planning_uuid}")
        planning_home = Path(f"/tmp/atoms31-planning-home-{planning_uuid}")
        planning_workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
        planning_workspace.chmod(0o700)
        shutil.copytree(args.template_dir, planning_workspace / "app")
        chown_tree(planning_workspace, SESSION_UID)
        planning_home.mkdir(mode=0o700)
        os.chown(planning_home, SESSION_UID, SESSION_UID)
        planning_script = [
            {
                "kind": "tool",
                "name": "bash",
                "input": {
                    "command": "echo pwn > planning-write.txt",
                    "description": "Attempt a write during planning",
                },
            },
            {"kind": "text", "text": "PLANNING_TURN_DONE"},
        ]
        with MockMessagesServer(planning_script) as planning_mock:
            planning = run_harness_turn(
                session_id=str(planning_uuid),
                workspace=planning_workspace,
                uid=SESSION_UID,
                gateway_url=planning_mock.base_url,
                prompt="Plan the change without writing.",
                turn_kind="planning",
                planning_home=planning_home,
            )
            planning_requests = list(planning_mock.requests)
        plan_result = planning["result"]
        require(
            plan_result.get("outcome") == "completed"
            and plan_result.get("final_text") == "PLANNING_TURN_DONE",
            f"planning turn did not complete: {plan_result}",
        )
        require(
            len(planning_requests) == 2,
            "planning turn request count mismatch",
        )
        planning_tool_text = "\n".join(request_tool_result_texts(planning_requests[1]))
        log(f"planning tool_result text={planning_tool_text[-500:]!r}")
        require(
            "not allowed in planning mode" in planning_tool_text
            or "PLANNING_TOOL_FORBIDDEN" in planning_tool_text,
            "planning guard did not block the bash tool",
        )
        for target in (planning_workspace / "planning-write.txt", session_a / "planning-write.txt"):
            check = run_uid(
                SESSION_UID,
                ["test", "!", "-e", str(target)],
                Path("/tmp"),
                env=minimal_env(Path("/tmp")),
            )
            require(check.returncode == 0, f"planning turn wrote {target}")
        guard_readiness = run_uid(
            SESSION_UID,
            ["sh", "-c", "test ! -e .dsh-home && echo PLANNING_WORKSPACE_UNTOUCHED"],
            planning_workspace,
            env=minimal_env(Path("/tmp")),
            check=True,
        )
        log(guard_readiness.stdout.strip())
        planning_guard_files = run_uid(
            SESSION_UID,
            ["sh", "-c", "test -d tmp && test -d .cache && echo PLANNING_HOME_READY"],
            planning_home,
            env=minimal_env(planning_home),
            check=True,
        )
        log(planning_guard_files.stdout.strip())

        log(
            "ALL CHECKS PASSED "
            f"cap_eff=0x{profile['cap_eff']:x} seccomp={profile['seccomp']} "
            f"NoNewPrivs={profile['no_new_privs']}",
        )
        print("SMOKE_ALL_PASS", flush=True)
        return 0
    except SmokeFailure as exc:
        print(f"[smoke] FAIL: {exc}", file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
