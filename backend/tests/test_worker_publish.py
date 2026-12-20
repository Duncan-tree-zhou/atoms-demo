"""Tests for the worker publish supervisor, staging, logs, and HTTP API."""

import asyncio
import contextlib
import errno
import io
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch

from atoms_backend.services.workspace import WorkspaceError, WorkspaceService
from atoms_backend.settings import DEFAULT_TEMPLATE_DIR, settings
from atoms_backend.worker import isolation as isolation_module
from atoms_backend.worker import publish as publish_module
from atoms_backend.worker.application import get_app as get_worker_app
from atoms_backend.worker.isolation import (
    SubprocessPrivileges,
    build_publish_env,
    handoff_workspace_to_session,
    prepare_session_isolation,
    reclaim_workspace_for_supervisor,
    session_pnpm_cache_dir,
    session_pnpm_store_dir,
)
from atoms_backend.worker.publish import (
    DEFAULT_BUILD_SCRIPT,
    PublishMetadata,
    PublishSupervisor,
    WorkerPublishError,
)

SUCCESS_SCRIPT = """set -eu
cd -- "$1"
env | sort > env.txt
mkdir -p dist/assets
printf '<html><body>published</body></html>' > dist/index.html
printf 'console.log("asset");' > dist/assets/app.js
echo "build output line"
"""
SECRET_VALUES = (
    "real-deepseek-secret",
    "internal-secret-token",
    "worker-secret-token",
    "db-secret-password",
    "redis-secret-password",
)


@pytest.fixture
def worker_settings(monkeypatch: MonkeyPatch) -> None:
    """Configure non-secret internal settings and dirty parent secrets."""
    monkeypatch.setattr(settings, "internal_token", "internal-secret-token")
    monkeypatch.setattr(settings, "worker_token", "worker-secret-token")
    monkeypatch.setattr(settings, "deepseek_model", "deepseek-flash")
    monkeypatch.setenv("ATOMS_BACKEND_DEEPSEEK_API_KEY", "real-deepseek-secret")
    monkeypatch.setenv("ATOMS_BACKEND_INTERNAL_TOKEN", "internal-secret-token")
    monkeypatch.setenv("ATOMS_BACKEND_WORKER_TOKEN", "worker-secret-token")
    monkeypatch.setenv("ATOMS_BACKEND_DB_PASS", "db-secret-password")
    monkeypatch.setenv("ATOMS_BACKEND_REDIS_PASS", "redis-secret-password")


def _make_service(tmp_path: Path) -> WorkspaceService:
    """Create a workspace service using the real starter template."""
    return WorkspaceService(
        data_dir=tmp_path / "data",
        template_dir=DEFAULT_TEMPLATE_DIR,
    )


def _metadata(
    session_id: uuid.UUID, *, origin: str = "https://atoms.treezh.com"
) -> PublishMetadata:
    """Build deterministic publish metadata for tests."""
    return PublishMetadata(
        session_id=str(session_id),
        published_url=f"{origin}/p/{session_id}/",
        published_at="2026-12-18T12:00:00.123456Z",
        version="20261218T120000Z",
    )


def _read_publish(workspace: Path) -> dict[str, Any]:
    """Read workspace publish.json."""
    result: dict[str, Any] = json.loads(
        (workspace / "publish.json").read_text(encoding="utf-8"),
    )
    return result


def _write_fake_pnpm(
    bin_dir: Path,
    capture_dir: Path,
    *,
    install_sleep: float = 0.0,
    build_sleep: float = 0.0,
    install_exit: int = 0,
) -> Path:
    """Write a deterministic fake pnpm executable recording args and env."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    capture_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "pnpm"
    script.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        f"printf '%s\\n' \"$*\" >> '{capture_dir}/pnpm-args.txt'\n"
        f"env | sort > '{capture_dir}/pnpm-env-'\"$1\"'.txt'\n"
        'case "$1" in\n'
        "  install)\n"
        f"    sleep {install_sleep}\n"
        f"    exit {install_exit}\n"
        "    ;;\n"
        "  build)\n"
        f"    sleep {build_sleep}\n"
        "    mkdir -p dist\n"
        "    printf '%s' '<html><body>fake pnpm build</body></html>' "
        "> dist/index.html\n"
        "    exit 0\n"
        "    ;;\n"
        "  *)\n"
        "    exit 64\n"
        "    ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def _capture_env(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines captured from the fake pnpm environment."""
    result: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.partition("=")
        if separator:
            result[key] = value
    return result


def _seed_modules_store_metadata(workspace: Path, store_dir: Path) -> None:
    """Create pnpm .modules.yaml metadata recording a given store directory."""
    node_modules = workspace / "app" / "node_modules"
    node_modules.mkdir(parents=True, exist_ok=True)
    (node_modules / ".modules.yaml").write_text(
        json.dumps(
            {
                "layoutVersion": 5,
                "nodeLinker": "isolated",
                "storeDir": str(store_dir / "v11"),
            },
        ),
        encoding="utf-8",
    )


def test_settings_publish_env_defaults_and_preserve_worker_env(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Publish env uses default mirror/session store and never mutates worker env."""
    tool_path = f"{tmp_path / 'node' / 'bin'}:{tmp_path / 'pnpm' / 'bin'}"
    workspace = tmp_path / "workspace"
    dsh_home = workspace / ".dsh-home"
    home = workspace / ".publish-home"
    monkeypatch.setenv("PATH", tool_path)
    monkeypatch.setenv("PNPM_STORE_DIR", "/worker/store")
    monkeypatch.setenv("pnpm_config_store_dir", "/worker/pnpm-store")
    monkeypatch.setenv("XDG_CACHE_HOME", "/worker/cache")
    monkeypatch.setenv("XDG_DATA_HOME", "/worker/data")
    monkeypatch.setenv("npm_config_registry", "https://worker.example")
    monkeypatch.setenv("pnpm_config_registry", "https://worker-pnpm.example")
    monkeypatch.setattr(
        settings,
        "publish_npm_registry",
        "https://registry.npmmirror.com",
    )
    for key in (
        "ATOMS_BACKEND_DEEPSEEK_API_KEY",
        "ATOMS_BACKEND_DB_PASS",
        "ATOMS_BACKEND_REDIS_PASS",
        "ATOMS_BACKEND_INTERNAL_TOKEN",
        "ATOMS_BACKEND_WORKER_TOKEN",
    ):
        monkeypatch.setenv(key, "secret-value")
    caller_env_before = dict(os.environ)

    env = build_publish_env(home, dsh_home=dsh_home)

    assert env["PATH"] == tool_path
    assert env["HOME"] == str(home)
    assert env["TMPDIR"] == str(home / "tmp")
    assert env["CI"] == "true"
    assert env["LANG"] == "C.UTF-8"
    assert env["LC_ALL"] == "C.UTF-8"
    assert env["pnpm_config_registry"] == "https://registry.npmmirror.com"
    assert env["npm_config_registry"] == "https://registry.npmmirror.com"
    assert env["pnpm_config_store_dir"] == str(session_pnpm_store_dir(dsh_home))
    assert env["pnpm_config_cache_dir"] == str(session_pnpm_cache_dir(dsh_home))
    assert "PNPM_STORE_DIR" not in env
    assert "XDG_CACHE_HOME" not in env
    assert "XDG_DATA_HOME" not in env
    assert os.environ == caller_env_before
    serialized = repr(env)
    for leaked in (
        *SECRET_VALUES,
        "ATOMS_BACKEND_",
        "worker.example",
        "worker-pnpm.example",
        "/worker/store",
    ):
        assert leaked not in serialized


def test_build_publish_env_registry_override_and_platform_store_dirs(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A publish registry override applies only to the publish subprocess env."""
    workspace = tmp_path / "workspace"
    dsh_home = workspace / ".dsh-home"
    home = workspace / ".publish-home"
    monkeypatch.setenv("npm_config_registry", "https://worker.example")
    caller_env_before = dict(os.environ)

    env = build_publish_env(
        home,
        dsh_home=dsh_home,
        registry="https://mirror.example/npm/",
    )

    assert env["pnpm_config_registry"] == "https://mirror.example/npm/"
    assert env["npm_config_registry"] == "https://mirror.example/npm/"
    assert os.environ == caller_env_before

    monkeypatch.setattr(isolation_module.sys, "platform", "linux")
    assert session_pnpm_store_dir(dsh_home) == (
        dsh_home / ".local" / "share" / "pnpm" / "store"
    )
    monkeypatch.setattr(isolation_module.sys, "platform", "darwin")
    assert session_pnpm_store_dir(dsh_home) == (dsh_home / "Library" / "pnpm" / "store")
    assert session_pnpm_cache_dir(dsh_home) == dsh_home / ".cache" / "pnpm"


def test_build_publish_env_rejects_invalid_registry(tmp_path: Path) -> None:
    """Invalid publish registry URLs fail closed without mutating env."""
    with pytest.raises(ValueError, match="publish_npm_registry"):
        build_publish_env(
            tmp_path / "home",
            dsh_home=tmp_path / "dsh",
            registry="https://user:secret@registry.example",
        )


def test_default_build_script_uses_frozen_commands_and_markers() -> None:
    """The default build runs frozen install with mirror/store stages."""
    assert "pnpm install --frozen-lockfile" in DEFAULT_BUILD_SCRIPT
    assert "--prefer-offline" in DEFAULT_BUILD_SCRIPT
    assert '--registry "$2"' in DEFAULT_BUILD_SCRIPT
    assert '--store-dir "$3"' in DEFAULT_BUILD_SCRIPT
    assert "pnpm build" in DEFAULT_BUILD_SCRIPT
    assert DEFAULT_BUILD_SCRIPT.index("pnpm install") < DEFAULT_BUILD_SCRIPT.index(
        "pnpm build",
    )
    for marker in (
        publish_module.STAGE_MARKER_INSTALL_START,
        publish_module.STAGE_MARKER_INSTALL_DONE,
        publish_module.STAGE_MARKER_BUILD_START,
        publish_module.STAGE_MARKER_BUILD_DONE,
    ):
        assert marker in DEFAULT_BUILD_SCRIPT


def test_inspect_publish_store_status_variants(tmp_path: Path) -> None:
    """Store reuse status distinguishes reuse/mismatch/cached/empty/unknown."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = workspace / ".dsh-home"
    session_store = session_pnpm_store_dir(dsh_home)

    assert publish_module.inspect_publish_store_status(workspace, dsh_home) == ("empty")

    session_store.mkdir(parents=True, exist_ok=True)
    (session_store / "v11").mkdir()
    assert publish_module.inspect_publish_store_status(workspace, dsh_home) == (
        "cached"
    )

    unknown_node_modules = workspace / "app" / "node_modules"
    unknown_node_modules.mkdir(parents=True)
    assert publish_module.inspect_publish_store_status(workspace, dsh_home) == (
        "unknown"
    )

    _seed_modules_store_metadata(workspace, session_store)
    assert publish_module.inspect_publish_store_status(workspace, dsh_home) == ("reuse")

    _seed_modules_store_metadata(workspace, tmp_path / "other-store")
    assert publish_module.inspect_publish_store_status(workspace, dsh_home) == (
        "mismatch"
    )

    (workspace / "app" / "node_modules" / ".modules.yaml").unlink()
    target = tmp_path / "outside-modules.yaml"
    target.write_text(
        json.dumps({"storeDir": str(session_store / "v11")}),
        encoding="utf-8",
    )
    (workspace / "app" / "node_modules" / ".modules.yaml").symlink_to(target)
    assert publish_module.inspect_publish_store_status(workspace, dsh_home) == (
        "unknown"
    )


def test_inspect_publish_store_status_fifo_returns_unknown_without_blocking(
    tmp_path: Path,
) -> None:
    """A FIFO .modules.yaml returns unknown under a hard subprocess timeout."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    node_modules = workspace / "app" / "node_modules"
    node_modules.mkdir(parents=True)
    fifo = node_modules / ".modules.yaml"
    os.mkfifo(fifo)
    dsh_home = workspace / ".dsh-home"
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from atoms_backend.worker.publish import inspect_publish_store_status\n"
        "print(inspect_publish_store_status(Path(sys.argv[1]), Path(sys.argv[2])))\n"
    )
    completed = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script, str(workspace), str(dsh_home)],
        check=False,
        capture_output=True,
        text=True,
        timeout=5.0,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "unknown"
    assert stat.S_ISFIFO(fifo.lstat().st_mode)


def test_read_publish_bytes_rejects_fifo_without_blocking(tmp_path: Path) -> None:
    """A FIFO publish.json is rejected as invalid under a hard timeout."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    publish_path = workspace / "publish.json"
    publish_path.unlink()
    os.mkfifo(publish_path)
    script = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from atoms_backend.worker.publish import PublishSupervisor\n"
        "try:\n"
        "    PublishSupervisor._read_publish_bytes(Path(sys.argv[1]))\n"
        "except Exception as exc:\n"
        "    print(json.dumps({'type': type(exc).__name__, "
        "'code': getattr(exc, 'code', None), "
        "'message': getattr(exc, 'message', None)}))\n"
    )
    completed = subprocess.run(  # noqa: S603
        [sys.executable, "-c", script, str(workspace)],
        check=False,
        capture_output=True,
        text=True,
        timeout=5.0,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip())
    assert payload["type"] == "_PublishStageError"
    assert payload["code"] == "metadata_error"
    assert payload["message"] == "Publish failed: the publish metadata is invalid."


async def test_fifo_modules_file_does_not_block_publish_or_heartbeat(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Full publish with a .modules.yaml FIFO returns under a hard timeout."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    node_modules = workspace / "app" / "node_modules"
    node_modules.mkdir(parents=True)
    fifo = node_modules / ".modules.yaml"
    os.mkfifo(fifo)
    script = (
        'cd -- "$1"\nsleep 0.3\nmkdir -p dist\n'
        "printf '<html>fifo-safe</html>' > dist/index.html\n"
    )
    child_script = (
        "import asyncio, contextlib, json, sys\n"
        "from pathlib import Path\n"
        "from atoms_backend.services.workspace import WorkspaceService\n"
        "from atoms_backend.settings import DEFAULT_TEMPLATE_DIR\n"
        "from atoms_backend.worker.publish import PublishMetadata, PublishSupervisor\n"
        "\n"
        "async def main():\n"
        "    service = WorkspaceService(data_dir=Path(sys.argv[1]), "
        "template_dir=Path(sys.argv[2]))\n"
        "    session_id = sys.argv[3]\n"
        "    supervisor = PublishSupervisor(\n"
        "        service, build_script=sys.argv[4], timeout_seconds=5.0\n"
        "    )\n"
        "    ticks = 0\n"
        "    async def heartbeat():\n"
        "        nonlocal ticks\n"
        "        while True:\n"
        "            ticks += 1\n"
        "            await asyncio.sleep(0.05)\n"
        "    heartbeat_task = asyncio.create_task(heartbeat())\n"
        "    try:\n"
        "        result = await asyncio.wait_for(\n"
        "            supervisor.publish(PublishMetadata(\n"
        "                session_id=session_id,\n"
        "                published_url=f'https://atoms.treezh.com/p/{session_id}/',\n"
        "                published_at='2026-12-18T12:00:00.123456Z',\n"
        "                version='20261218T120000Z',\n"
        "            )),\n"
        "            timeout=3.0,\n"
        "        )\n"
        "    finally:\n"
        "        heartbeat_task.cancel()\n"
        "        with contextlib.suppress(asyncio.CancelledError):\n"
        "            await heartbeat_task\n"
        "    print(json.dumps({'result': result, 'ticks': ticks}))\n"
        "\n"
        "asyncio.run(main())\n"
    )
    completed = subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-c",
            child_script,
            str(tmp_path / "data"),
            str(DEFAULT_TEMPLATE_DIR),
            str(session_id),
            script,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=8.0,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout.strip())
    result = payload["result"]
    assert result["outcome"] == "succeeded"
    assert payload["ticks"] >= 2
    log_text = (workspace / "logs" / result["log_file"]).read_text(encoding="utf-8")
    assert "store_source=session store_status=unknown timeout_seconds=5" in log_text
    assert stat.S_ISFIFO(fifo.lstat().st_mode)


async def test_prepare_build_config_runs_off_event_loop(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    worker_settings: None,
) -> None:
    """Slow store inspection runs in a thread and does not freeze the loop."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    heartbeat_ticks = 0
    observed: list[tuple[int, int]] = []

    def slow_inspect(_workspace: Path, _dsh_home: Path) -> str:
        before = heartbeat_ticks
        time.sleep(0.15)
        after = heartbeat_ticks
        observed.append((before, after))
        return "unknown"

    monkeypatch.setattr(
        publish_module,
        "inspect_publish_store_status",
        slow_inspect,
    )
    script = (
        'cd -- "$1"\nmkdir -p dist\n'
        "printf '<html>off-loop</html>' > dist/index.html\n"
    )
    supervisor = PublishSupervisor(
        service,
        build_script=script,
        timeout_seconds=5.0,
    )

    async def heartbeat() -> None:
        nonlocal heartbeat_ticks
        while True:
            heartbeat_ticks += 1
            await asyncio.sleep(0.01)

    heartbeat_task = asyncio.create_task(heartbeat())
    try:
        result = await asyncio.wait_for(
            supervisor.publish(_metadata(session_id)),
            timeout=3.0,
        )
    finally:
        heartbeat_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat_task

    assert result["outcome"] == "succeeded"
    assert observed and observed[0][1] > observed[0][0]
    log_text = (workspace / "logs" / result["log_file"]).read_text(encoding="utf-8")
    assert "store_status=unknown" in log_text


async def test_default_build_reuses_session_store_and_publish_registry(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    worker_settings: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Default publish build aligns store/cache and uses the publish mirror."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = workspace / ".dsh-home"
    session_store = session_pnpm_store_dir(dsh_home)
    (session_store / "v11").mkdir(parents=True)
    _seed_modules_store_metadata(workspace, session_store)
    bin_dir = tmp_path / "fake-bin"
    capture_dir = tmp_path / "capture"
    _write_fake_pnpm(bin_dir, capture_dir)
    monkeypatch.setattr(
        settings,
        "publish_npm_registry",
        "https://mirror.example/npm",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '')}")
    monkeypatch.setenv("npm_config_registry", "https://worker.example")
    monkeypatch.setenv("pnpm_config_registry", "https://worker-pnpm.example")
    caller_env_before = dict(os.environ)

    supervisor = PublishSupervisor(service)
    with caplog.at_level(logging.INFO, logger=publish_module.logger.name):
        result = await supervisor.publish(_metadata(session_id))

    assert result["outcome"] == "succeeded"
    assert os.environ == caller_env_before
    args = (capture_dir / "pnpm-args.txt").read_text(encoding="utf-8").splitlines()
    assert args == [
        "install --frozen-lockfile --prefer-offline --registry "
        "https://mirror.example/npm --store-dir " + str(session_store),
        "build",
    ]
    install_env = _capture_env(capture_dir / "pnpm-env-install.txt")
    assert install_env["pnpm_config_registry"] == "https://mirror.example/npm"
    assert install_env["npm_config_registry"] == "https://mirror.example/npm"
    assert install_env["pnpm_config_store_dir"] == str(session_store)
    assert install_env["pnpm_config_cache_dir"] == str(
        session_pnpm_cache_dir(dsh_home),
    )
    assert install_env["HOME"] == str(workspace / ".publish-home")
    for leaked in (
        *SECRET_VALUES,
        "ATOMS_BACKEND_",
        "worker.example",
        "worker-pnpm.example",
    ):
        assert leaked not in repr(install_env)
    log_text = (workspace / "logs" / result["log_file"]).read_text(encoding="utf-8")
    assert (
        "publish config registry_host=mirror.example "
        "store_source=session store_status=reuse timeout_seconds=600"
    ) in log_text
    assert re.search(
        r"publish timing outcome=succeeded stage=complete total_ms=\d+ "
        r"stage_elapsed_ms=na install_ms=\d+ build_ms=\d+ "
        r"registry_host=mirror\.example store_source=session "
        r"store_status=reuse timeout_seconds=600",
        log_text,
    )
    for marker in (
        publish_module.STAGE_MARKER_INSTALL_START,
        publish_module.STAGE_MARKER_INSTALL_DONE,
        publish_module.STAGE_MARKER_BUILD_START,
        publish_module.STAGE_MARKER_BUILD_DONE,
    ):
        assert marker in log_text
    assert "publish timing outcome=succeeded stage=complete" in caplog.text
    assert "publish config registry_host=mirror.example" in caplog.text
    publish_logs = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name == publish_module.logger.name
    )
    for leaked in (
        *SECRET_VALUES,
        "ATOMS_BACKEND_",
        "worker.example",
        "worker-pnpm.example",
    ):
        assert leaked not in log_text
        assert leaked not in publish_logs
    for leaked in SECRET_VALUES:
        assert leaked not in caplog.text


async def test_default_build_fresh_workspace_installs_via_publish_mirror(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    worker_settings: None,
) -> None:
    """A fresh workspace without cache/node_modules installs via the mirror."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    bin_dir = tmp_path / "fake-bin"
    capture_dir = tmp_path / "capture"
    _write_fake_pnpm(bin_dir, capture_dir)
    monkeypatch.setattr(
        settings,
        "publish_npm_registry",
        "https://mirror.example/npm",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '')}")

    result = await PublishSupervisor(service).publish(_metadata(session_id))

    assert result["outcome"] == "succeeded"
    args = (capture_dir / "pnpm-args.txt").read_text(encoding="utf-8").splitlines()
    assert len(args) == 2
    assert args[0].startswith("install --frozen-lockfile")
    assert "--registry https://mirror.example/npm" in args[0]
    assert args[1] == "build"
    log_text = (workspace / "logs" / result["log_file"]).read_text(encoding="utf-8")
    assert "store_status=empty" in log_text
    assert re.search(
        r"install_ms=\d+ build_ms=\d+ registry_host=mirror\.example",
        log_text,
    )
    assert "ATOMS_BACKEND_" not in log_text


async def test_default_build_timeout_logs_stage_and_safe_fields(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    worker_settings: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A timeout during pnpm install reports the active stage and no secrets."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    bin_dir = tmp_path / "fake-bin"
    capture_dir = tmp_path / "capture"
    _write_fake_pnpm(bin_dir, capture_dir, install_sleep=30)
    monkeypatch.setattr(
        settings,
        "publish_npm_registry",
        "https://mirror.example/npm",
    )
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '')}")
    supervisor = PublishSupervisor(
        service,
        timeout_seconds=0.2,
        exit_grace_seconds=0.1,
        kill_grace_seconds=0.1,
    )
    with caplog.at_level(logging.WARNING, logger=publish_module.logger.name):
        result = await supervisor.publish(_metadata(session_id))

    assert result["outcome"] == "failed"
    assert result["code"] == "timeout"
    log_text = (workspace / "logs" / result["log_file"]).read_text(encoding="utf-8")
    assert re.search(
        r"publish timing outcome=timeout stage=install total_ms=\d+ "
        r"stage_elapsed_ms=\d+ install_ms=na build_ms=na "
        r"registry_host=mirror\.example store_source=session "
        r"store_status=empty timeout_seconds=0\.2",
        log_text,
    )
    assert "publish failed outcome=timeout stage=install" in caplog.text
    assert "registry_host=mirror.example" in caplog.text
    publish_logs = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name == publish_module.logger.name
    )
    for leaked in (*SECRET_VALUES, "ATOMS_BACKEND_"):
        assert leaked not in log_text
        assert leaked not in publish_logs
    for leaked in SECRET_VALUES:
        assert leaked not in caplog.text


async def test_build_stage_timeout_logs_stage_build(
    tmp_path: Path,
    worker_settings: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A timeout during the build stage logs stage=build and install_ms."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    script = (
        'cd -- "$1"\n'
        f"printf '%s\\n' '{publish_module.STAGE_MARKER_INSTALL_START}'\n"
        f"printf '%s\\n' '{publish_module.STAGE_MARKER_INSTALL_DONE}'\n"
        f"printf '%s\\n' '{publish_module.STAGE_MARKER_BUILD_START}'\n"
        "sleep 30\n"
    )
    supervisor = PublishSupervisor(
        service,
        build_script=script,
        timeout_seconds=0.2,
        exit_grace_seconds=0.1,
        kill_grace_seconds=0.1,
    )
    with caplog.at_level(logging.WARNING, logger=publish_module.logger.name):
        result = await supervisor.publish(_metadata(session_id))

    assert result["outcome"] == "failed"
    assert result["code"] == "timeout"
    assert result["message"] == (
        "Publish failed: the build timed out after 0.2 seconds (see logs)."
    )
    log_text = (workspace / "logs" / result["log_file"]).read_text(encoding="utf-8")
    assert re.search(
        r"publish timing outcome=timeout stage=build total_ms=\d+ "
        r"stage_elapsed_ms=\d+ install_ms=\d+ build_ms=na "
        r"registry_host=registry\.npmmirror\.com store_source=session "
        r"store_status=empty timeout_seconds=0\.2",
        log_text,
    )
    assert "publish failed outcome=timeout stage=build" in caplog.text
    publish_logs = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name == publish_module.logger.name
    )
    for leaked in (*SECRET_VALUES, "ATOMS_BACKEND_"):
        assert leaked not in log_text
        assert leaked not in publish_logs
    for leaked in SECRET_VALUES:
        assert leaked not in caplog.text


async def test_spawn_build_failure_logs_stage_spawn(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    worker_settings: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A build spawn failure logs safe stage=spawn timing/failure fields."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)

    async def failing_spawn(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(errno.ENOENT, "no shell")

    monkeypatch.setattr(
        publish_module.asyncio,
        "create_subprocess_exec",
        failing_spawn,
    )
    with caplog.at_level(logging.WARNING, logger=publish_module.logger.name):
        result = await PublishSupervisor(service).publish(_metadata(session_id))

    assert result["outcome"] == "failed"
    assert result["code"] == "worker_error"
    assert result["message"] == (
        "Publish failed: the build process could not be started (see logs)."
    )
    log_text = (workspace / "logs" / result["log_file"]).read_text(encoding="utf-8")
    assert re.search(
        r"publish timing outcome=worker_error stage=spawn total_ms=\d+ "
        r"stage_elapsed_ms=\d+ install_ms=na build_ms=na "
        r"registry_host=registry\.npmmirror\.com store_source=session "
        r"store_status=empty timeout_seconds=600",
        log_text,
    )
    assert "publish failed outcome=worker_error stage=spawn" in caplog.text
    publish_logs = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name == publish_module.logger.name
    )
    for leaked in (*SECRET_VALUES, "ATOMS_BACKEND_"):
        assert leaked not in log_text
        assert leaked not in publish_logs
    for leaked in SECRET_VALUES:
        assert leaked not in caplog.text


async def test_default_build_failure_logs_stage_and_slow_warning(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    worker_settings: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Install failures log stage; slow successful stages emit safe warnings."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    bin_dir = tmp_path / "fake-bin"
    capture_dir = tmp_path / "capture"
    _write_fake_pnpm(bin_dir, capture_dir, install_exit=7)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ.get('PATH', '')}")
    with caplog.at_level(logging.WARNING, logger=publish_module.logger.name):
        failed = await PublishSupervisor(service).publish(_metadata(session_id))

    assert failed["outcome"] == "failed"
    assert failed["code"] == "build_error"
    assert failed["message"] == "Publish failed: build exited with code 7 (see logs)."
    assert publish_module.STAGE_MARKER_BUILD_START not in (
        workspace / "logs" / failed["log_file"]
    ).read_text(encoding="utf-8")
    failed_log = (workspace / "logs" / failed["log_file"]).read_text(
        encoding="utf-8",
    )
    assert "publish timing outcome=build_error stage=install" in failed_log
    assert "publish failed outcome=build_error stage=install" in caplog.text

    slow_session = uuid.uuid4()
    slow_workspace = service.create_session_workspace(slow_session)
    slow_bin = tmp_path / "slow-bin"
    slow_capture = tmp_path / "slow-capture"
    _write_fake_pnpm(
        slow_bin,
        slow_capture,
        install_sleep=0.05,
        build_sleep=0.05,
    )
    monkeypatch.setenv("PATH", f"{slow_bin}:{os.environ.get('PATH', '')}")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=publish_module.logger.name):
        slow = await PublishSupervisor(
            service,
            slow_log_seconds=0.005,
        ).publish(_metadata(slow_session))

    assert slow["outcome"] == "succeeded"
    slow_log = (slow_workspace / "logs" / slow["log_file"]).read_text(
        encoding="utf-8",
    )
    match = re.search(
        r"publish timing outcome=succeeded stage=complete total_ms=\d+ "
        r"stage_elapsed_ms=na install_ms=(\d+) build_ms=(\d+)",
        slow_log,
    )
    assert match is not None
    assert int(match.group(1)) >= 1
    assert int(match.group(2)) >= 1
    assert re.search(
        r"publish build slow outcome=succeeded stage=complete "
        r"total_ms=\d+ stage_elapsed_ms=na install_ms=\d+ build_ms=\d+",
        caplog.text,
    )
    assert "publish failed" not in caplog.text
    publish_logs = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name == publish_module.logger.name
    )
    for leaked in (*SECRET_VALUES, "ATOMS_BACKEND_"):
        assert leaked not in slow_log
        assert leaked not in publish_logs
    for leaked in SECRET_VALUES:
        assert leaked not in caplog.text


async def test_publish_success_stages_dist_logs_and_finalizes_publish_json(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """A successful build stages dist, writes a secret-free log, then publish.json."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    staging = service.staging_path(session_id)
    initial_publish = _read_publish(workspace)
    assert initial_publish == {
        "session_id": str(session_id),
        "published_url": None,
        "published_at": None,
        "version": None,
    }
    metadata = _metadata(session_id)
    supervisor = PublishSupervisor(service, build_script=SUCCESS_SCRIPT)

    result = await supervisor.publish(metadata)

    assert result["outcome"] == "succeeded"
    assert result["session_id"] == str(session_id)
    assert result["published_url"] == metadata.published_url
    assert result["published_at"] == metadata.published_at
    assert result["version"] == metadata.version
    assert isinstance(result["log_file"], str)
    assert result["log_file"].startswith("publish-")
    assert (staging / "index.html").is_file()
    assert (staging / "assets" / "app.js").is_file()
    assert (staging / "index.html").read_text(encoding="utf-8") == (
        "<html><body>published</body></html>"
    )
    assert _read_publish(workspace) == initial_publish

    env_lines = (workspace / "app" / "env.txt").read_text(encoding="utf-8")
    assert "CI=true" in env_lines
    for leaked in (*SECRET_VALUES, "ATOMS_BACKEND_"):
        assert leaked not in env_lines
    log_path = workspace / "logs" / result["log_file"]
    log_text = log_path.read_text(encoding="utf-8")
    assert "publish start" in log_text
    assert "build output line" in log_text
    assert "publish finished" in log_text
    for leaked in (*SECRET_VALUES, "ATOMS_BACKEND_"):
        assert leaked not in log_text

    finalized = await supervisor.finalize(str(session_id), metadata)

    assert finalized == {
        "outcome": "ok",
        "session_id": str(session_id),
        "published_url": metadata.published_url,
        "published_at": metadata.published_at,
        "version": metadata.version,
    }
    publish = _read_publish(workspace)
    assert publish == {
        "session_id": str(session_id),
        "published_url": metadata.published_url,
        "published_at": metadata.published_at,
        "version": metadata.version,
    }
    assert (workspace / "publish.json").read_text(encoding="utf-8") == (
        '{"session_id":"'
        + str(session_id)
        + '","published_url":"'
        + metadata.published_url
        + '","published_at":"'
        + metadata.published_at
        + '","version":"'
        + metadata.version
        + '"}\n'
    )
    assert not list(workspace.glob(".publish.json.tmp-*"))


async def test_publish_failure_exit_code_retains_publish_json_and_cleans_staging(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """A non-zero build exit fails safely without touching publish.json."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    initial_publish = _read_publish(workspace)
    script = 'cd -- "$1"\necho "failing build output"\nexit 3\n'
    supervisor = PublishSupervisor(service, build_script=script)

    result = await supervisor.publish(_metadata(session_id))

    assert result["outcome"] == "failed"
    assert result["code"] == "build_error"
    assert result["message"] == ("Publish failed: build exited with code 3 (see logs).")
    assert not service.staging_path(session_id).exists()
    assert _read_publish(workspace) == initial_publish
    log_files = list((workspace / "logs").glob("publish-*.log"))
    assert len(log_files) == 1
    log_text = log_files[0].read_text(encoding="utf-8")
    assert "failing build output" in log_text
    assert "outcome=build_error" in log_text


@pytest.mark.parametrize(
    ("script", "expected_code", "expected_message"),
    [
        (
            'cd -- "$1"\nmkdir -p dist\necho not-index > dist/readme.txt\n',
            "missing_dist",
            "Publish failed: the build did not produce app/dist/index.html (see logs).",
        ),
        (
            (
                'cd -- "$1"\nmkdir -p dist/assets\n'
                "echo ok > dist/index.html\n"
                "ln -s /etc/passwd dist/assets/leak\n"
            ),
            "validation_error",
            "Publish failed: the build output contains symlinks (see logs).",
        ),
        (
            (
                'cd -- "$1"\nmkdir -p dist\n'
                "echo ok > dist/index.html\n"
                "mkfifo dist/pipe\n"
            ),
            "validation_error",
            "Publish failed: the build output contains unsupported files (see logs).",
        ),
        (
            'mkdir -p "$1/dist"\necho ok > "$1/dist/index.html"\n',
            "succeeded",
            "",
        ),
    ],
)
async def test_publish_staging_validation_and_symlink_rejection(
    tmp_path: Path,
    worker_settings: None,
    script: str,
    expected_code: str,
    expected_message: str,
) -> None:
    """Missing index.html fails; symlinks are rejected; dist/index.html passes."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    initial_publish = _read_publish(workspace)
    supervisor = PublishSupervisor(service, build_script=script)

    result = await supervisor.publish(_metadata(session_id))

    if expected_code == "succeeded":
        assert result["outcome"] == "succeeded"
        assert (service.staging_path(session_id) / "index.html").is_file()
        return
    assert result["outcome"] == "failed"
    assert result["code"] == expected_code
    assert result["message"] == expected_message
    assert not service.staging_path(session_id).exists()
    assert _read_publish(workspace) == initial_publish


async def test_publish_timeout_kills_process_group_and_cleans_staging(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """A build exceeding the timeout is killed with its group and fails safely."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    initial_publish = _read_publish(workspace)
    script = 'cd -- "$1"\nsleep 30 &\necho $! > child.pid\nwait\n'
    supervisor = PublishSupervisor(
        service,
        build_script=script,
        timeout_seconds=0.3,
        exit_grace_seconds=0.2,
        kill_grace_seconds=0.2,
    )

    result = await supervisor.publish(_metadata(session_id))

    assert result["outcome"] == "failed"
    assert result["code"] == "timeout"
    assert result["message"] == (
        "Publish failed: the build timed out after 0.3 seconds (see logs)."
    )
    child_pid_path = workspace / "app" / "child.pid"
    assert child_pid_path.is_file()
    child_pid = int(child_pid_path.read_text(encoding="utf-8").strip())
    gone = False
    for _ in range(100):
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            gone = True
            break
        await asyncio.sleep(0.02)
    assert gone, "build child process survived timeout process-group kill"
    assert not service.staging_path(session_id).exists()
    assert _read_publish(workspace) == initial_publish


async def test_publish_cancel_terminates_build_and_allows_next_publish(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Cancelling an active build returns cancelled and frees the worker slot."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    other_session = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    service.create_session_workspace(other_session)
    initial_publish = _read_publish(workspace)
    script = 'cd -- "$1"\necho started > build-started.txt\nsleep 30\n'
    supervisor = PublishSupervisor(
        service,
        build_script=script,
        timeout_seconds=20.0,
        exit_grace_seconds=0.2,
        kill_grace_seconds=0.2,
    )

    task = asyncio.create_task(supervisor.publish(_metadata(session_id)))
    started_path = workspace / "app" / "build-started.txt"
    for _ in range(200):
        if started_path.exists():
            break
        await asyncio.sleep(0.01)
    assert started_path.exists()
    assert supervisor.is_building(str(session_id))
    with pytest.raises(WorkerPublishError) as busy:
        await supervisor.publish(_metadata(other_session))
    assert busy.value.status_code == 409
    assert busy.value.code == "publish_busy"

    assert await supervisor.cancel(str(session_id)) is True
    result = await asyncio.wait_for(task, timeout=5.0)
    assert result["outcome"] == "failed"
    assert result["code"] == "cancelled"
    assert result["message"] == ("Publish failed: the build was cancelled (see logs).")
    assert not supervisor.is_building(str(session_id))
    assert await supervisor.cancel(str(session_id)) is False
    assert await supervisor.cancel(str(uuid.uuid4())) is False
    assert not service.staging_path(session_id).exists()
    assert _read_publish(workspace) == initial_publish

    with pytest.raises(WorkerPublishError) as invalid:
        await supervisor.cancel("not-a-uuid")
    assert invalid.value.status_code == 400

    success_supervisor = PublishSupervisor(
        service,
        build_script=SUCCESS_SCRIPT,
    )
    second = await success_supervisor.publish(_metadata(other_session))
    assert second["outcome"] == "succeeded"


async def test_worker_publish_finalize_validation_and_failure_safety(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Finalize validates metadata and leaves publish.json on invalid input."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    initial_publish = _read_publish(workspace)
    supervisor = PublishSupervisor(service, build_script=SUCCESS_SCRIPT)
    metadata = _metadata(session_id)

    bad_version = PublishMetadata(
        session_id=str(session_id),
        published_url=metadata.published_url,
        published_at=metadata.published_at,
        version="not-a-version",
    )
    with pytest.raises(WorkerPublishError) as invalid_version:
        await supervisor.finalize(str(session_id), bad_version)
    assert invalid_version.value.status_code == 400
    assert _read_publish(workspace) == initial_publish

    with pytest.raises(WorkerPublishError) as mismatch:
        await supervisor.finalize(str(uuid.uuid4()), metadata)
    assert mismatch.value.status_code == 400

    other_session = uuid.uuid4()
    with pytest.raises(WorkerPublishError) as missing:
        await supervisor.finalize(
            other_session_str := str(other_session), _metadata(other_session)
        )
    assert missing.value.status_code == 404
    assert other_session_str != str(session_id)


async def test_worker_http_publish_routes_auth_prefix_and_errors(  # noqa: PLR0915
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Worker publish endpoints stay under /internal/worker and require auth."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app = get_worker_app()
    app.state.publish_supervisor = PublishSupervisor(
        service,
        build_script=SUCCESS_SCRIPT,
    )
    auth = {"Authorization": f"Bearer {settings.internal_token}"}

    metadata = _metadata(session_id)
    payload = {
        "session_id": str(session_id),
        "published_url": metadata.published_url,
        "published_at": metadata.published_at,
        "version": metadata.version,
    }
    finalize_payload = {
        "published_url": metadata.published_url,
        "published_at": metadata.published_at,
        "version": metadata.version,
    }
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://worker.test",
    ) as client:
        wrong_prefix = await client.post("/publish", json=payload, headers=auth)
        assert wrong_prefix.status_code == 404
        assert wrong_prefix.json()["error"]["code"] == "not_found"
        for path, body in (
            ("/internal/worker/publish", payload),
            (f"/internal/worker/publish/{session_id}/finalize", finalize_payload),
        ):
            unauth = await client.post(path, json=body)
            assert unauth.status_code == 401
            assert unauth.json()["error"]["code"] == "unauthorized"
            wrong = await client.post(
                path,
                json=body,
                headers={"Authorization": "Bearer wrong"},
            )
            assert wrong.status_code == 401

        bad_session = await client.post(
            "/internal/worker/publish",
            json={**payload, "session_id": "bad"},
            headers=auth,
        )
        assert bad_session.status_code == 400
        assert bad_session.json()["error"]["code"] == "invalid_request"
        bad_version = await client.post(
            "/internal/worker/publish",
            json={**payload, "version": "bad"},
            headers=auth,
        )
        assert bad_version.status_code == 400
        bad_url = await client.post(
            "/internal/worker/publish",
            json={**payload, "published_url": "not-a-url"},
            headers=auth,
        )
        assert bad_url.status_code == 400
        bad_time = await client.post(
            "/internal/worker/publish",
            json={**payload, "published_at": "2026-12-18 12:00:00"},
            headers=auth,
        )
        assert bad_time.status_code == 400
        unknown = await client.post(
            "/internal/worker/publish",
            json={**payload, "session_id": str(uuid.uuid4())},
            headers=auth,
        )
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "workspace_not_found"

        built = await client.post(
            "/internal/worker/publish",
            json=payload,
            headers={"X-Internal-Token": settings.internal_token},
        )
        assert built.status_code == 200
        built_body = built.json()
        assert built_body["outcome"] == "succeeded"
        assert built_body["version"] == metadata.version
        assert (service.staging_path(session_id) / "index.html").is_file()
        assert _read_publish(workspace) == {
            "session_id": str(session_id),
            "published_url": None,
            "published_at": None,
            "version": None,
        }

        bad_finalize = await client.post(
            f"/internal/worker/publish/{session_id}/finalize",
            json={**finalize_payload, "version": "bad"},
            headers=auth,
        )
        assert bad_finalize.status_code == 400
        assert bad_finalize.json()["error"]["code"] == "invalid_request"
        finalized = await client.post(
            f"/internal/worker/publish/{session_id}/finalize",
            json=finalize_payload,
            headers=auth,
        )
        assert finalized.status_code == 200
        assert finalized.json()["outcome"] == "ok"
        assert _read_publish(workspace) == {
            "session_id": str(session_id),
            "published_url": metadata.published_url,
            "published_at": metadata.published_at,
            "version": metadata.version,
        }

        bad_cancel_id = await client.post(
            "/internal/worker/publish/not-a-uuid/cancel",
            headers=auth,
        )
        assert bad_cancel_id.status_code == 400
        assert bad_cancel_id.json()["error"]["code"] == "invalid_request"
        none_cancel = await client.post(
            f"/internal/worker/publish/{uuid.uuid4()}/cancel",
            headers=auth,
        )
        assert none_cancel.status_code == 200
        assert none_cancel.json() == {"cancelled": False}


async def test_worker_http_publish_cancel_route_cancels_active_build(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """The cancel route terminates an active build and reports true once."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app = get_worker_app()
    script = 'cd -- "$1"\necho started > build-started.txt\nsleep 30\n'
    app.state.publish_supervisor = PublishSupervisor(
        service,
        build_script=script,
        timeout_seconds=20.0,
        exit_grace_seconds=0.2,
        kill_grace_seconds=0.2,
    )
    auth = {"Authorization": f"Bearer {settings.internal_token}"}
    metadata = _metadata(session_id)
    payload = {
        "session_id": str(session_id),
        "published_url": metadata.published_url,
        "published_at": metadata.published_at,
        "version": metadata.version,
    }
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://worker.test",
    ) as client:
        publish_task = asyncio.create_task(
            client.post("/internal/worker/publish", json=payload, headers=auth),
        )
        started_path = workspace / "app" / "build-started.txt"
        for _ in range(300):
            if started_path.exists():
                break
            await asyncio.sleep(0.01)
        assert started_path.exists()
        cancelled = await client.post(
            f"/internal/worker/publish/{session_id}/cancel",
            headers=auth,
        )
        assert cancelled.status_code == 200
        assert cancelled.json() == {"cancelled": True}
        response = await asyncio.wait_for(publish_task, timeout=5.0)
        assert response.status_code == 200
        body = response.json()
        assert body["outcome"] == "failed"
        assert body["code"] == "cancelled"
        second = await client.post(
            f"/internal/worker/publish/{session_id}/cancel",
            headers=auth,
        )
        assert second.status_code == 200
        assert second.json() == {"cancelled": False}


class _CapabilityModel:
    """Simulated capability-restricted root filesystem model.

    Models the worker container's root supervisor capabilities (CHOWN/SETUID/
    SETGID/KILL, no CAP_FOWNER, no CAP_DAC_OVERRIDE): chown updates modeled
    ownership, chmod succeeds only when the caller owns the path, and traversing
    or reading a 0700 directory owned by a per-session uid fails with EACCES.
    """

    def __init__(self) -> None:
        self.owners: dict[Path, int] = {}
        self.events: list[tuple[str, str, int]] = []
        self._real_stat = os.stat
        self._real_lstat = os.lstat
        self._real_open = os.open
        self._real_scandir = os.scandir
        self._real_listdir = os.listdir
        self._real_mkdir = os.mkdir
        self._real_unlink = os.unlink
        self._real_replace = os.replace
        self._real_rmdir = os.rmdir
        self._real_chmod = os.chmod

    @staticmethod
    def _key(path: Any) -> Path:
        return Path(os.fspath(path))

    @staticmethod
    def _has_access(
        mode: int,
        owner: int,
        *,
        read: bool = False,
        write: bool = False,
        execute: bool = False,
    ) -> bool:
        bits = (mode >> 6) if owner == os.geteuid() else (mode & 0o7)
        return (
            (not read or bool(bits & 0o4))
            and (not write or bool(bits & 0o2))
            and (not execute or bool(bits & 0o1))
        )

    def _model_key(
        self,
        path: Any,
        *,
        dir_fd: int | None = None,
    ) -> Path | None:
        if isinstance(path, int) or dir_fd is not None:
            return None
        try:
            raw = os.fspath(path)
        except TypeError:
            return None
        if isinstance(raw, bytes):
            raw = os.fsdecode(raw)
        candidate = Path(raw)
        return candidate if candidate.is_absolute() else None

    def _require_ancestor_execute(self, path: Path) -> None:
        for ancestor in path.parents:
            try:
                info = self._real_stat(ancestor)
            except OSError:
                return
            if not stat.S_ISDIR(info.st_mode):
                return
            key = self._key(ancestor)
            owner = self.owners.get(key, info.st_uid)
            if not self._has_access(
                stat.S_IMODE(info.st_mode),
                owner,
                execute=True,
            ):
                raise PermissionError(errno.EACCES, "Permission denied", str(path))

    def _require_dir_access(
        self,
        path: Path,
        *,
        read: bool = False,
        write: bool = False,
        execute: bool = False,
    ) -> None:
        try:
            info = self._real_stat(path)
        except OSError:
            return
        if not stat.S_ISDIR(info.st_mode):
            return
        key = self._key(path)
        owner = self.owners.get(key, info.st_uid)
        if not self._has_access(
            stat.S_IMODE(info.st_mode),
            owner,
            read=read,
            write=write,
            execute=execute,
        ):
            raise PermissionError(errno.EACCES, "Permission denied", str(path))

    def _require_file_access(
        self,
        path: Path,
        *,
        read: bool = False,
        write: bool = False,
    ) -> None:
        try:
            info = self._real_lstat(path)
        except OSError:
            return
        if not stat.S_ISREG(info.st_mode):
            return
        key = self._key(path)
        owner = self.owners.get(key, info.st_uid)
        if not self._has_access(
            stat.S_IMODE(info.st_mode),
            owner,
            read=read,
            write=write,
        ):
            raise PermissionError(errno.EACCES, "Permission denied", str(path))

    def owner(self, path: Path) -> int:
        """Return the modeled owner uid for a path."""
        key = self._key(path)
        if key in self.owners:
            return self.owners[key]
        return int(self._real_stat(key).st_uid)

    def real_mode(self, path: Path) -> int:
        """Return the real filesystem permission bits for a path."""
        return stat.S_IMODE(self._real_lstat(path).st_mode)

    def set_real_tree_modes(
        self,
        root: Path,
        *,
        dir_mode: int,
        file_mode: int,
    ) -> None:
        """Set real modes on a tree bypassing the capability model (test setup)."""
        stack = [root]
        directories: list[Path] = []
        files: list[Path] = []
        while stack:
            current = stack.pop()
            directories.append(current)
            with self._real_scandir(current) as entries:
                for entry in entries:
                    child = Path(entry.path)
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(child)
                    elif entry.is_file(follow_symlinks=False):
                        files.append(child)
        for path in files:
            self._real_chmod(path, file_mode)
        for path in reversed(directories):
            self._real_chmod(path, dir_mode)

    def patch(self, monkeypatch: MonkeyPatch) -> None:  # noqa: C901, PLR0915
        """Install the ownership/capability model on the os module."""
        model = self
        real_stat = self._real_stat
        real_lstat = self._real_lstat
        real_open = self._real_open
        real_scandir = self._real_scandir
        real_listdir = self._real_listdir
        real_mkdir = self._real_mkdir
        real_unlink = self._real_unlink
        real_replace = self._real_replace
        real_rmdir = self._real_rmdir
        real_chmod = self._real_chmod

        def _replace_owner(result: os.stat_result, owner: int) -> os.stat_result:
            return os.stat_result(
                (
                    result.st_mode,
                    result.st_ino,
                    result.st_dev,
                    result.st_nlink,
                    owner,
                    result.st_gid,
                    result.st_size,
                    result.st_atime,
                    result.st_mtime,
                    result.st_ctime,
                ),
            )

        def fake_stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
            if isinstance(path, int):
                return real_stat(path)
            key = model._model_key(path, dir_fd=kwargs.get("dir_fd"))
            if key is not None:
                model._require_ancestor_execute(key)
            result = real_stat(path, *args, **kwargs)
            if key is None:
                return result
            owner = model.owners.get(key)
            if owner is None:
                return result
            return _replace_owner(result, owner)

        def fake_lstat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
            if isinstance(path, int):
                raise TypeError("fd lstat is not supported by test model")
            key = model._model_key(path, dir_fd=kwargs.get("dir_fd"))
            if key is not None:
                model._require_ancestor_execute(key)
            result = real_lstat(path, *args, **kwargs)
            if key is None:
                return result
            owner = model.owners.get(key)
            if owner is None:
                return result
            return _replace_owner(result, owner)

        def fake_chown(
            path: Any,
            uid: int,
            gid: int,
            *,
            follow_symlinks: bool = True,
            dir_fd: Any = None,
        ) -> None:
            if isinstance(path, int):
                return
            key = model._key(path)
            model._require_ancestor_execute(key)
            model.owners[key] = uid
            model.events.append(("chown", str(key), uid))

        def fake_chmod(
            path: Any,
            mode: int,
            *,
            follow_symlinks: bool = True,
            dir_fd: Any = None,
        ) -> None:
            if isinstance(path, int):
                real_chmod(path, mode)
                return
            key = model._key(path)
            model._require_ancestor_execute(key)
            if model.owner(key) != os.geteuid():
                raise PermissionError(1, "Operation not permitted", str(key))
            model.events.append(("chmod", str(key), mode))
            real_chmod(path, mode, follow_symlinks=follow_symlinks)

        def fake_open(
            path: Any,
            flags: int,
            mode: int = 0o777,
            *,
            dir_fd: int | None = None,
        ) -> int:
            key = model._model_key(path, dir_fd=dir_fd)
            if key is not None:
                model._require_ancestor_execute(key)
                exists = True
                try:
                    real_lstat(key)
                except OSError:
                    exists = False
                if flags & os.O_CREAT and not exists:
                    model._require_dir_access(
                        key.parent,
                        write=True,
                        execute=True,
                    )
                elif (flags & os.O_ACCMODE) == os.O_RDONLY:
                    model._require_file_access(key, read=True)
                else:
                    model._require_file_access(key, write=True)
            if dir_fd is None:
                return real_open(path, flags, mode)
            return real_open(path, flags, mode, dir_fd=dir_fd)

        def fake_scandir(path: Any = ".") -> Any:
            key = model._model_key(path)
            if key is not None:
                model._require_ancestor_execute(key)
                model._require_dir_access(key, read=True, execute=True)
            return real_scandir(path)

        def fake_listdir(path: Any = ".") -> Any:
            key = model._model_key(path)
            if key is not None:
                model._require_ancestor_execute(key)
                model._require_dir_access(key, read=True, execute=True)
            return real_listdir(path)

        def fake_mkdir(
            path: Any,
            mode: int = 0o777,
            *,
            dir_fd: int | None = None,
        ) -> None:
            key = model._model_key(path, dir_fd=dir_fd)
            if key is not None:
                model._require_ancestor_execute(key)
                model._require_dir_access(key.parent, write=True, execute=True)
            if dir_fd is None:
                real_mkdir(path, mode)
            else:
                real_mkdir(path, mode, dir_fd=dir_fd)

        def fake_unlink(path: Any, *, dir_fd: int | None = None) -> None:
            key = model._model_key(path, dir_fd=dir_fd)
            if key is not None:
                model._require_ancestor_execute(key)
                model._require_dir_access(key.parent, write=True, execute=True)
            if dir_fd is None:
                real_unlink(path)
            else:
                real_unlink(path, dir_fd=dir_fd)

        def fake_rmdir(path: Any, *, dir_fd: int | None = None) -> None:
            key = model._model_key(path, dir_fd=dir_fd)
            if key is not None:
                model._require_ancestor_execute(key)
                model._require_dir_access(key.parent, write=True, execute=True)
            if dir_fd is None:
                real_rmdir(path)
            else:
                real_rmdir(path, dir_fd=dir_fd)

        def fake_replace(
            src: Any,
            dst: Any,
            *,
            src_dir_fd: int | None = None,
            dst_dir_fd: int | None = None,
        ) -> None:
            for candidate, dir_fd in ((src, src_dir_fd), (dst, dst_dir_fd)):
                key = model._model_key(candidate, dir_fd=dir_fd)
                if key is None:
                    continue
                model._require_ancestor_execute(key)
                model._require_dir_access(
                    key.parent,
                    write=True,
                    execute=True,
                )
            real_replace(
                src,
                dst,
                src_dir_fd=src_dir_fd,
                dst_dir_fd=dst_dir_fd,
            )

        monkeypatch.setattr(os, "stat", fake_stat)
        monkeypatch.setattr(os, "lstat", fake_lstat)
        monkeypatch.setattr(os, "chown", fake_chown)
        monkeypatch.setattr(os, "chmod", fake_chmod)
        monkeypatch.setattr(os, "open", fake_open)
        monkeypatch.setattr(os, "scandir", fake_scandir)
        monkeypatch.setattr(os, "listdir", fake_listdir)
        monkeypatch.setattr(os, "mkdir", fake_mkdir)
        monkeypatch.setattr(os, "unlink", fake_unlink)
        monkeypatch.setattr(os, "rmdir", fake_rmdir)
        monkeypatch.setattr(os, "replace", fake_replace)


async def test_root_branch_reclaim_handoff_and_publish_without_fowner(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Root-branch reclaim/handoff chmods before chown (no CAP_FOWNER)."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    model = _CapabilityModel()
    model.patch(monkeypatch)
    monkeypatch.setattr(
        isolation_module,
        "is_privileged_supervisor",
        lambda: True,
    )
    context = prepare_session_isolation(service, str(session_id))
    assert context.is_root_uid_isolation
    assert context.uid is not None
    assert model.owner(workspace) == context.uid

    events_before = len(model.events)
    reclaim_workspace_for_supervisor(context, service)
    assert model.owner(workspace) == os.geteuid()
    assert model.owner(workspace / "app") == os.geteuid()
    handoff_workspace_to_session(context, service)
    assert model.owner(workspace) == context.uid
    assert model.owner(workspace / "app") == context.uid
    handoff_events = model.events[events_before:]
    chmod_indices = [
        index
        for index, event in enumerate(handoff_events)
        if event[0] == "chmod" and event[1] == str(workspace)
    ]
    root_chown_indices = [
        index
        for index, event in enumerate(handoff_events)
        if event[0] == "chown"
        and event[1] == str(workspace)
        and event[2] == context.uid
    ]
    assert chmod_indices
    assert root_chown_indices
    assert chmod_indices[0] < root_chown_indices[-1]

    monkeypatch.setattr(
        publish_module,
        "subprocess_privileges",
        lambda _ctx: SubprocessPrivileges(),
    )
    supervisor = PublishSupervisor(service, build_script=SUCCESS_SCRIPT)
    metadata = _metadata(session_id)
    result = await supervisor.publish(metadata)
    assert result["outcome"] == "succeeded"
    assert model.owner(workspace) == context.uid
    assert model.owner(workspace / "app" / "dist" / "index.html") == context.uid
    assert (service.staging_path(session_id) / "index.html").is_file()

    events_before_finalize = len(model.events)
    finalized = await supervisor.finalize(str(session_id), metadata)
    assert finalized["outcome"] == "ok"
    assert model.owner(workspace) == context.uid
    finalize_events = model.events[events_before_finalize:]
    finalize_chmods = [
        index
        for index, event in enumerate(finalize_events)
        if event[0] == "chmod" and event[1] == str(workspace)
    ]
    finalize_root_chowns = [
        index
        for index, event in enumerate(finalize_events)
        if event[0] == "chown"
        and event[1] == str(workspace)
        and event[2] == context.uid
    ]
    assert finalize_chmods
    assert finalize_root_chowns
    assert finalize_chmods[0] < finalize_root_chowns[-1]


def test_capability_model_reproduces_old_handoff_before_validate_eacces(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Old ordering (handoff before validate) misclassifies app/ as missing."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    model = _CapabilityModel()
    model.patch(monkeypatch)
    monkeypatch.setattr(
        isolation_module,
        "is_privileged_supervisor",
        lambda: True,
    )
    context = prepare_session_isolation(service, str(session_id))
    assert context.is_root_uid_isolation
    assert model.owner(workspace) == context.uid
    with pytest.raises(PermissionError):
        (workspace / "app").lstat()

    log = io.BytesIO()
    log_name = "publish-repro.log"
    result = PublishSupervisor._validate_app_dir(  # noqa: SLF001
        workspace / "app",
        log,
        str(session_id),
        log_name,
    )

    assert result == {
        "outcome": "failed",
        "session_id": str(session_id),
        "code": "build_error",
        "message": (
            "Publish failed: the site app directory is missing or invalid (see logs)."
        ),
        "log_file": log_name,
    }
    assert log.getvalue() == b"app directory is missing or invalid\n"


def test_root_branch_prepare_normalizes_read_only_app_before_chown(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """A read-only template copy is chmodded while supervisor-owned, then chowned."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    model = _CapabilityModel()
    model.set_real_tree_modes(
        workspace / "app",
        dir_mode=0o555,
        file_mode=0o444,
    )
    model.patch(monkeypatch)
    monkeypatch.setattr(
        isolation_module,
        "is_privileged_supervisor",
        lambda: True,
    )
    events_before = len(model.events)

    context = prepare_session_isolation(
        service,
        str(session_id),
        ensure_app_writable=True,
    )

    assert context.uid is not None
    assert model.owner(workspace / "app") == context.uid
    assert model.real_mode(workspace / "app") == 0o755
    assert model.real_mode(workspace / "app" / "src") == 0o755
    assert model.real_mode(workspace / "app" / "package.json") == 0o644
    assert model.real_mode(workspace / "app" / ".gitignore") == 0o644
    events = model.events[events_before:]
    app_chmods = [
        index
        for index, event in enumerate(events)
        if event[0] == "chmod" and event[1] == str(workspace / "app")
    ]
    app_chowns = [
        index
        for index, event in enumerate(events)
        if event[0] == "chown" and event[1] == str(workspace / "app")
    ]
    assert app_chmods
    assert app_chowns
    assert max(app_chmods) < min(app_chowns)


def test_root_branch_legacy_session_owned_read_only_app_normalized_before_turn(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """The turn path reclaims/normalizes a read-only session-owned legacy app."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    model = _CapabilityModel()
    model.patch(monkeypatch)
    monkeypatch.setattr(
        isolation_module,
        "is_privileged_supervisor",
        lambda: True,
    )
    context = prepare_session_isolation(
        service,
        str(session_id),
        ensure_app_writable=True,
    )
    assert context.uid is not None
    assert model.owner(workspace) == context.uid
    model.set_real_tree_modes(
        workspace / "app",
        dir_mode=0o555,
        file_mode=0o444,
    )
    assert model.real_mode(workspace / "app") == 0o555
    with pytest.raises(PermissionError):
        (workspace / "app" / "package.json").lstat()
    events_before = len(model.events)

    refreshed = prepare_session_isolation(
        service,
        str(session_id),
        ensure_app_writable=True,
    )

    assert refreshed.uid == context.uid
    assert model.owner(workspace) == context.uid
    assert model.real_mode(workspace / "app") == 0o755
    assert model.real_mode(workspace / "app" / "src") == 0o755
    assert model.real_mode(workspace / "app" / "src" / "App.jsx") == 0o644
    with pytest.raises(PermissionError):
        (workspace / "app" / "package.json").lstat()
    events = model.events[events_before:]
    app_chmods = [
        index
        for index, event in enumerate(events)
        if event[0] == "chmod" and event[1] == str(workspace / "app")
    ]
    reclaim_chowns = [
        index
        for index, event in enumerate(events)
        if event[0] == "chown"
        and event[1] == str(workspace)
        and event[2] == os.geteuid()
    ]
    handoff_chowns = [
        index
        for index, event in enumerate(events)
        if event[0] == "chown"
        and event[1] == str(workspace)
        and event[2] == context.uid
    ]
    assert app_chmods
    assert reclaim_chowns
    assert handoff_chowns
    assert reclaim_chowns[0] < min(app_chmods)
    assert max(app_chmods) < max(handoff_chowns)
    assert events[max(handoff_chowns)] == (
        "chown",
        str(workspace),
        context.uid,
    )


async def test_root_branch_publish_normalizes_legacy_read_only_app_before_build(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Publish reclaim normalizes read-only app/ modes before the build child."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    model = _CapabilityModel()
    model.patch(monkeypatch)
    monkeypatch.setattr(
        isolation_module,
        "is_privileged_supervisor",
        lambda: True,
    )
    context = prepare_session_isolation(service, str(session_id))
    assert context.uid is not None
    model.set_real_tree_modes(
        workspace / "app",
        dir_mode=0o555,
        file_mode=0o444,
    )
    monkeypatch.setattr(
        publish_module,
        "subprocess_privileges",
        lambda _ctx: SubprocessPrivileges(),
    )
    supervisor = PublishSupervisor(service, build_script=SUCCESS_SCRIPT)

    result = await supervisor.publish(_metadata(session_id))

    assert result["outcome"] == "succeeded"
    assert model.real_mode(workspace / "app") == 0o755
    assert model.real_mode(workspace / "app" / "dist" / "index.html") == 0o644
    assert model.owner(workspace) == context.uid


async def test_root_branch_post_handoff_supervisor_access_requires_reclaim(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Root publish/finalize/restore work without DAC_OVERRIDE via reclaim."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    initial_raw = (workspace / "publish.json").read_text(encoding="utf-8")
    model = _CapabilityModel()
    model.patch(monkeypatch)
    monkeypatch.setattr(
        isolation_module,
        "is_privileged_supervisor",
        lambda: True,
    )
    context = prepare_session_isolation(service, str(session_id))
    assert context.is_root_uid_isolation
    assert context.uid is not None
    assert model.owner(workspace) == context.uid

    # A root supervisor without CAP_DAC_OVERRIDE cannot enter the 0700
    # session-owned workspace directly.
    with pytest.raises(PermissionError):
        (workspace / "publish.json").lstat()
    with pytest.raises(PermissionError):
        os.scandir(workspace)

    # Reclaim restores supervisor traversal; handoff revokes it again.
    reclaim_workspace_for_supervisor(context, service)
    assert model.owner(workspace) == os.geteuid()
    assert (workspace / "publish.json").lstat().st_uid == os.geteuid()
    handoff_workspace_to_session(context, service)
    assert model.owner(workspace) == context.uid
    with pytest.raises(PermissionError):
        (workspace / "publish.json").lstat()

    # Every trusted post-build/finalize/restore path check reclaims first and
    # hands the workspace back before returning.
    monkeypatch.setattr(
        publish_module,
        "subprocess_privileges",
        lambda _ctx: SubprocessPrivileges(),
    )
    supervisor = PublishSupervisor(service, build_script=SUCCESS_SCRIPT)
    metadata = _metadata(session_id)
    result = await supervisor.publish(metadata)
    assert result["outcome"] == "succeeded"
    assert model.owner(workspace) == context.uid
    assert (service.staging_path(session_id) / "index.html").is_file()

    finalized = await supervisor.finalize(str(session_id), metadata)
    assert finalized["outcome"] == "ok"
    assert model.owner(workspace) == context.uid
    assert _read_publish(workspace)["published_url"] == metadata.published_url

    restored = await supervisor.restore(str(session_id), metadata)
    assert restored["outcome"] == "ok"
    assert restored["restored"] is True
    assert model.owner(workspace) == context.uid
    assert (workspace / "publish.json").read_text(encoding="utf-8") == initial_raw


@pytest.mark.parametrize(
    "removed",
    ["app", "app/package.json", "app/pnpm-lock.yaml", "app/index.html"],
)
async def test_root_branch_publish_rejects_missing_app_before_handoff(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
    removed: str,
) -> None:
    """Missing app/ or required starter files fail before handoff, no build."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    target = workspace / removed
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    model = _CapabilityModel()
    model.patch(monkeypatch)
    monkeypatch.setattr(
        isolation_module,
        "is_privileged_supervisor",
        lambda: True,
    )
    context = prepare_session_isolation(service, str(session_id))
    assert context.is_root_uid_isolation
    assert context.uid is not None
    script = 'echo ran > "$1/../build-ran.txt"\n'
    supervisor = PublishSupervisor(service, build_script=script)

    result = await supervisor.publish(_metadata(session_id))

    assert result["outcome"] == "failed"
    assert result["code"] == "build_error"
    assert result["message"] == (
        "Publish failed: the site app directory is missing or invalid (see logs)."
    )
    assert isinstance(result["log_file"], str)
    assert result["log_file"].startswith("publish-")
    log_text = (workspace / "logs" / result["log_file"]).read_text(encoding="utf-8")
    assert "app directory is missing or invalid" in log_text
    assert "publish finished" not in log_text
    with pytest.raises(FileNotFoundError):
        (workspace / "build-ran.txt").open("rb")
    assert model.owner(workspace) == context.uid


@pytest.mark.parametrize("invalid_kind", ["file", "symlink"])
async def test_root_branch_publish_rejects_invalid_app_before_handoff(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
    invalid_kind: str,
) -> None:
    """Non-directory app/ fails before handoff with the existing contract."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app_path = workspace / "app"
    if invalid_kind == "file":
        shutil.rmtree(app_path)
        app_path.write_text("not a directory", encoding="utf-8")
    else:
        outside = tmp_path / "outside-app"
        outside.mkdir()
        shutil.rmtree(app_path)
        app_path.symlink_to(outside, target_is_directory=True)
    model = _CapabilityModel()
    model.patch(monkeypatch)
    monkeypatch.setattr(
        isolation_module,
        "is_privileged_supervisor",
        lambda: True,
    )
    context = prepare_session_isolation(service, str(session_id))
    assert context.is_root_uid_isolation
    assert context.uid is not None
    script = 'echo ran > "$1/../build-ran.txt"\n'
    supervisor = PublishSupervisor(service, build_script=script)

    result = await supervisor.publish(_metadata(session_id))

    assert result["outcome"] == "failed"
    assert result["code"] == "build_error"
    assert result["message"] == (
        "Publish failed: the site app directory is missing or invalid (see logs)."
    )
    assert isinstance(result["log_file"], str)
    assert result["log_file"].startswith("publish-")
    log_text = (workspace / "logs" / result["log_file"]).read_text(encoding="utf-8")
    assert "app directory is missing or invalid" in log_text
    assert "publish finished" not in log_text
    with pytest.raises(FileNotFoundError):
        (workspace / "build-ran.txt").open("rb")
    assert model.owner(workspace) == context.uid


async def test_worker_finalize_snapshot_restore_and_structured_failure(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Finalize snapshots/restores publish.json and reports metadata errors."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    initial_raw = (workspace / "publish.json").read_text(encoding="utf-8")
    supervisor = PublishSupervisor(service, build_script=SUCCESS_SCRIPT)
    first = _metadata(session_id)
    assert (await supervisor.finalize(str(session_id), first))["outcome"] == "ok"
    first_raw = (workspace / "publish.json").read_text(encoding="utf-8")
    assert first_raw != initial_raw

    idempotent = await supervisor.finalize(str(session_id), first)
    assert idempotent["outcome"] == "ok"
    assert (workspace / "publish.json").read_text(encoding="utf-8") == first_raw
    backup_dir = service.staging_root() / publish_module.PUBLISH_BACKUP_DIRNAME
    assert (backup_dir / f"{session_id}.json").is_file()

    mismatched = await supervisor.restore(
        str(session_id),
        _metadata(session_id, origin="https://other.example"),
    )
    assert mismatched["outcome"] == "failed"
    assert mismatched["code"] == "metadata_error"
    assert (workspace / "publish.json").read_text(encoding="utf-8") == first_raw

    restored = await supervisor.restore(str(session_id), first)
    assert restored["outcome"] == "ok"
    assert restored["restored"] is True
    assert (workspace / "publish.json").read_text(encoding="utf-8") == initial_raw
    again = await supervisor.restore(str(session_id), first)
    assert again["outcome"] == "ok"
    assert again["restored"] is False
    assert (workspace / "publish.json").read_text(encoding="utf-8") == initial_raw

    second = PublishMetadata(
        session_id=str(session_id),
        published_url=first.published_url,
        published_at="2026-12-18T13:00:00.000000Z",
        version="20261218T130000Z",
    )
    assert (await supervisor.finalize(str(session_id), second))["outcome"] == "ok"
    second_raw = (workspace / "publish.json").read_text(encoding="utf-8")
    assert second_raw != initial_raw

    def _broken_reclaim(*_args: Any, **_kwargs: Any) -> None:
        raise WorkspaceError("simulated reclaim failure")

    with monkeypatch.context() as scoped:
        scoped.setattr(
            publish_module,
            "reclaim_workspace_for_supervisor",
            _broken_reclaim,
        )
        failed = await supervisor.finalize(str(session_id), first)
    assert failed["outcome"] == "failed"
    assert failed["code"] == "metadata_error"
    assert (workspace / "publish.json").read_text(encoding="utf-8") == second_raw


async def test_worker_http_restore_route_auth_validation_and_response(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Restore stays under /internal/worker, requires auth, and returns JSON."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app = get_worker_app()
    supervisor = PublishSupervisor(service, build_script=SUCCESS_SCRIPT)
    app.state.publish_supervisor = supervisor
    auth = {"Authorization": f"Bearer {settings.internal_token}"}
    metadata = _metadata(session_id)
    payload = {
        "published_url": metadata.published_url,
        "published_at": metadata.published_at,
        "version": metadata.version,
    }
    initial_raw = (workspace / "publish.json").read_text(encoding="utf-8")
    finalized = await supervisor.finalize(str(session_id), metadata)
    assert finalized["outcome"] == "ok"
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://worker.test",
    ) as client:
        unauth = await client.post(
            f"/internal/worker/publish/{session_id}/restore",
            json=payload,
        )
        assert unauth.status_code == 401
        assert unauth.json()["error"]["code"] == "unauthorized"
        wrong_token = await client.post(
            f"/internal/worker/publish/{session_id}/restore",
            json=payload,
            headers={"Authorization": "Bearer wrong"},
        )
        assert wrong_token.status_code == 401
        wrong_prefix = await client.post(
            f"/publish/{session_id}/restore",
            json=payload,
            headers=auth,
        )
        assert wrong_prefix.status_code == 404
        bad_id = await client.post(
            "/internal/worker/publish/not-a-uuid/restore",
            json=payload,
            headers=auth,
        )
        assert bad_id.status_code == 400
        assert bad_id.json()["error"]["code"] == "invalid_request"
        bad_metadata = await client.post(
            f"/internal/worker/publish/{session_id}/restore",
            json={**payload, "version": "bad"},
            headers=auth,
        )
        assert bad_metadata.status_code == 400
        unknown = await client.post(
            f"/internal/worker/publish/{uuid.uuid4()}/restore",
            json=payload,
            headers=auth,
        )
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "workspace_not_found"
        restored = await client.post(
            f"/internal/worker/publish/{session_id}/restore",
            json=payload,
            headers=auth,
        )
        assert restored.status_code == 200
        body = restored.json()
        assert body["outcome"] == "ok"
        assert body["restored"] is True
        assert (workspace / "publish.json").read_text(encoding="utf-8") == initial_raw
        second = await client.post(
            f"/internal/worker/publish/{session_id}/restore",
            json=payload,
            headers=auth,
        )
        assert second.status_code == 200
        assert second.json()["restored"] is False


async def test_worker_http_finalize_reclaim_error_is_structured(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """A finalize reclaim WorkspaceError returns 200 metadata_error, not 500."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    app = get_worker_app()
    supervisor = PublishSupervisor(service, build_script=SUCCESS_SCRIPT)
    app.state.publish_supervisor = supervisor
    metadata = _metadata(session_id)

    def _broken_reclaim(*_args: Any, **_kwargs: Any) -> None:
        raise WorkspaceError("simulated reclaim failure")

    monkeypatch.setattr(
        publish_module,
        "reclaim_workspace_for_supervisor",
        _broken_reclaim,
    )
    auth = {"Authorization": f"Bearer {settings.internal_token}"}
    payload = {
        "published_url": metadata.published_url,
        "published_at": metadata.published_at,
        "version": metadata.version,
    }
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://worker.test",
    ) as client:
        response = await client.post(
            f"/internal/worker/publish/{session_id}/finalize",
            json=payload,
            headers=auth,
        )
    assert response.status_code == 200
    body = response.json()
    assert body["outcome"] == "failed"
    assert body["code"] == "metadata_error"


async def test_worker_cancel_during_reclaim_returns_cancelled_and_cleans(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Cancel landing during post-build reclaim returns cancelled and cleans."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    initial_raw = (workspace / "publish.json").read_text(encoding="utf-8")
    supervisor = PublishSupervisor(
        service,
        build_script=SUCCESS_SCRIPT,
        timeout_seconds=20.0,
        exit_grace_seconds=0.2,
        kill_grace_seconds=0.2,
    )
    calls = {"count": 0}
    entered = threading.Event()
    release = threading.Event()
    original_reclaim = publish_module.reclaim_workspace_for_supervisor

    def _gated_reclaim(*args: Any, **kwargs: Any) -> None:
        calls["count"] += 1
        if calls["count"] == 2:
            entered.set()
            release.wait(5.0)
        original_reclaim(*args, **kwargs)

    monkeypatch.setattr(
        publish_module,
        "reclaim_workspace_for_supervisor",
        _gated_reclaim,
    )
    task = asyncio.create_task(supervisor.publish(_metadata(session_id)))
    for _ in range(300):
        if entered.is_set():
            break
        await asyncio.sleep(0.01)
    assert entered.is_set()
    assert await supervisor.cancel(str(session_id)) is True
    release.set()
    result = await asyncio.wait_for(task, timeout=5.0)
    assert result["outcome"] == "failed"
    assert result["code"] == "cancelled"
    assert not service.staging_path(session_id).exists()
    assert (workspace / "publish.json").read_text(encoding="utf-8") == initial_raw


async def test_worker_cancel_during_staging_is_off_loop_and_cleans(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Staging runs off the event loop and cancel during staging cleans up."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    initial_raw = (workspace / "publish.json").read_text(encoding="utf-8")
    supervisor = PublishSupervisor(
        service,
        build_script=SUCCESS_SCRIPT,
        timeout_seconds=20.0,
        exit_grace_seconds=0.2,
        kill_grace_seconds=0.2,
    )
    entered = threading.Event()
    release = threading.Event()
    original_stage = supervisor._stage_build_sync  # noqa: SLF001

    def _gated_stage(parsed: uuid.UUID, target_workspace: Path) -> None:
        entered.set()
        release.wait(5.0)
        original_stage(parsed, target_workspace)

    monkeypatch.setattr(supervisor, "_stage_build_sync", _gated_stage)
    task = asyncio.create_task(supervisor.publish(_metadata(session_id)))
    for _ in range(300):
        if entered.is_set():
            break
        await asyncio.sleep(0.01)
    assert entered.is_set()
    await asyncio.wait_for(asyncio.sleep(0.01), timeout=0.5)
    assert await supervisor.cancel(str(session_id)) is True
    release.set()
    result = await asyncio.wait_for(task, timeout=5.0)
    assert result["outcome"] == "failed"
    assert result["code"] == "cancelled"
    assert not service.staging_path(session_id).exists()
    assert (workspace / "publish.json").read_text(encoding="utf-8") == initial_raw


async def test_worker_cancel_during_config_prep_does_not_spawn_build(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Cancel landing during off-loop config prep returns before build spawn."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    initial_raw = (workspace / "publish.json").read_text(encoding="utf-8")
    supervisor = PublishSupervisor(
        service,
        build_script=SUCCESS_SCRIPT,
        timeout_seconds=20.0,
        exit_grace_seconds=0.2,
        kill_grace_seconds=0.2,
    )
    entered = threading.Event()
    release = threading.Event()
    original_inspect = publish_module.inspect_publish_store_status

    def gated_inspect(workspace_path: Path, dsh_home: Path) -> str:
        entered.set()
        assert release.wait(5.0)
        return original_inspect(workspace_path, dsh_home)

    spawn_calls: list[str] = []
    original_spawn = supervisor._spawn_build  # noqa: SLF001

    async def recording_spawn(
        context: Any,
        app_path: Path,
        build_config: Any,
    ) -> Any:
        spawn_calls.append(str(app_path))
        return await original_spawn(context, app_path, build_config)

    monkeypatch.setattr(
        publish_module,
        "inspect_publish_store_status",
        gated_inspect,
    )
    monkeypatch.setattr(supervisor, "_spawn_build", recording_spawn)
    task = asyncio.create_task(supervisor.publish(_metadata(session_id)))
    try:
        for _ in range(500):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set()
        assert await supervisor.cancel(str(session_id)) is True
    finally:
        release.set()
    result = await asyncio.wait_for(task, timeout=5.0)
    assert result["outcome"] == "failed"
    assert result["code"] == "cancelled"
    assert result["message"] == ("Publish failed: the build was cancelled (see logs).")
    assert spawn_calls == []
    assert not supervisor.is_building(str(session_id))
    assert not service.staging_path(session_id).exists()
    assert (workspace / "publish.json").read_text(encoding="utf-8") == initial_raw
    log_text = (workspace / "logs" / result["log_file"]).read_text(encoding="utf-8")
    assert "publish config registry_host=" in log_text
    assert "publish timing" not in log_text
    assert "publish finished" not in log_text


async def test_worker_task_cancel_during_config_prep_closes_log_safely(  # noqa: C901, PLR0915
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Cancelling the publish task during config prep never writes closed log."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    supervisor = PublishSupervisor(
        service,
        build_script=SUCCESS_SCRIPT,
        timeout_seconds=20.0,
    )
    entered = threading.Event()
    release = threading.Event()
    thread_done = threading.Event()
    original_inspect = publish_module.inspect_publish_store_status

    def gated_inspect(workspace_path: Path, dsh_home: Path) -> str:
        entered.set()
        assert release.wait(5.0)
        return original_inspect(workspace_path, dsh_home)

    class _TrackingLogHandle:
        def __init__(self, real: Any) -> None:
            self.real = real
            self.closed = False
            self.writes_after_close = 0
            self.write_count = 0

        def write(self, data: bytes) -> int:
            if self.closed:
                self.writes_after_close += 1
                return len(data)
            self.write_count += 1
            return int(self.real.write(data))

        def flush(self) -> None:
            if self.closed:
                self.writes_after_close += 1
                return
            self.real.flush()

        def close(self) -> None:
            if not self.closed:
                self.closed = True
                self.real.close()

    handles: list[_TrackingLogHandle] = []
    original_prepare_paths = supervisor._prepare_build_paths  # noqa: SLF001

    def tracking_prepare_paths(
        target_workspace: Path,
        metadata: PublishMetadata,
    ) -> tuple[Any, str, Path]:
        real_handle, log_name, build_home = original_prepare_paths(
            target_workspace,
            metadata,
        )
        tracked = _TrackingLogHandle(real_handle)
        handles.append(tracked)
        return tracked, log_name, build_home

    original_prepare_config = supervisor._prepare_build_config  # noqa: SLF001

    def tracking_prepare_config(*args: Any, **kwargs: Any) -> Any:
        try:
            return original_prepare_config(*args, **kwargs)
        finally:
            thread_done.set()

    spawn_calls: list[str] = []
    original_spawn = supervisor._spawn_build  # noqa: SLF001

    async def recording_spawn(
        context: Any,
        app_path: Path,
        build_config: Any,
    ) -> Any:
        spawn_calls.append(str(app_path))
        return await original_spawn(context, app_path, build_config)

    monkeypatch.setattr(
        publish_module,
        "inspect_publish_store_status",
        gated_inspect,
    )
    monkeypatch.setattr(supervisor, "_prepare_build_paths", tracking_prepare_paths)
    monkeypatch.setattr(supervisor, "_prepare_build_config", tracking_prepare_config)
    monkeypatch.setattr(supervisor, "_spawn_build", recording_spawn)
    task = asyncio.create_task(supervisor.publish(_metadata(session_id)))
    try:
        for _ in range(500):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
    assert await asyncio.to_thread(thread_done.wait, 5.0)
    await asyncio.sleep(0)
    assert len(handles) == 1
    assert handles[0].closed is True
    assert handles[0].writes_after_close == 0
    assert spawn_calls == []
    assert not supervisor.is_building(str(session_id))
    assert not service.staging_path(session_id).exists()
    log_files = list((workspace / "logs").iterdir())
    assert log_files
    log_text = log_files[0].read_text(encoding="utf-8")
    assert "publish start session=" in log_text


async def test_worker_dist_size_cap_rejects_large_output(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """A dist exceeding the configured size cap fails validation safely."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    initial_raw = (workspace / "publish.json").read_text(encoding="utf-8")
    script = 'cd -- "$1"\nmkdir -p dist\nprintf "%0200d" 0 > dist/index.html\n'
    monkeypatch.setattr(publish_module, "PUBLISH_DIST_MAX_BYTES", 32)
    supervisor = PublishSupervisor(service, build_script=script)
    result = await supervisor.publish(_metadata(session_id))
    assert result["outcome"] == "failed"
    assert result["code"] == "validation_error"
    assert result["message"] == (
        "Publish failed: the build output is too large (see logs)."
    )
    assert not service.staging_path(session_id).exists()
    assert (workspace / "publish.json").read_text(encoding="utf-8") == initial_raw


async def test_worker_restore_absent_publish_json_removes_file(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Finalize snapshots an absent publish.json; restore removes the new file."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    publish_path = workspace / "publish.json"
    publish_path.unlink()
    supervisor = PublishSupervisor(service, build_script=SUCCESS_SCRIPT)
    metadata = _metadata(session_id)

    finalized = await supervisor.finalize(str(session_id), metadata)
    assert finalized["outcome"] == "ok"
    assert publish_path.is_file()
    backup_path = (
        service.staging_root()
        / publish_module.PUBLISH_BACKUP_DIRNAME
        / f"{session_id}.json"
    )
    backup_data = json.loads(backup_path.read_text(encoding="utf-8"))
    assert backup_data["previous_existed"] is False
    assert backup_data["previous_b64"] is None

    restored = await supervisor.restore(str(session_id), metadata)
    assert restored["outcome"] == "ok"
    assert restored["restored"] is True
    assert not publish_path.exists()
    assert not backup_path.exists()
    second = await supervisor.restore(str(session_id), metadata)
    assert second["outcome"] == "ok"
    assert second["restored"] is False
    assert not publish_path.exists()


async def test_root_branch_restore_chmods_before_chown_without_fowner(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Root-branch restore reclaim/handoff ordering works without CAP_FOWNER."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    initial_raw = (workspace / "publish.json").read_text(encoding="utf-8")
    model = _CapabilityModel()
    model.patch(monkeypatch)
    monkeypatch.setattr(
        isolation_module,
        "is_privileged_supervisor",
        lambda: True,
    )
    context = prepare_session_isolation(service, str(session_id))
    assert context.is_root_uid_isolation
    assert context.uid is not None
    supervisor = PublishSupervisor(service, build_script=SUCCESS_SCRIPT)
    metadata = _metadata(session_id)

    finalized = await supervisor.finalize(str(session_id), metadata)
    assert finalized["outcome"] == "ok"
    assert model.owner(workspace) == context.uid
    events_before = len(model.events)
    restored = await supervisor.restore(str(session_id), metadata)
    assert restored["outcome"] == "ok"
    assert restored["restored"] is True
    assert (workspace / "publish.json").read_text(encoding="utf-8") == initial_raw
    assert model.owner(workspace) == context.uid
    restore_events = model.events[events_before:]
    chmod_indices = [
        index
        for index, event in enumerate(restore_events)
        if event[0] == "chmod" and event[1] == str(workspace)
    ]
    root_chown_indices = [
        index
        for index, event in enumerate(restore_events)
        if event[0] == "chown"
        and event[1] == str(workspace)
        and event[2] == context.uid
    ]
    assert chmod_indices
    assert root_chown_indices
    assert chmod_indices[0] < root_chown_indices[-1]


async def test_worker_finalize_and_restore_are_serialized(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """A concurrent restore waits for the in-flight finalize metadata lock."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    initial_raw = (workspace / "publish.json").read_text(encoding="utf-8")
    supervisor = PublishSupervisor(service, build_script=SUCCESS_SCRIPT)
    metadata = _metadata(session_id)
    entered = threading.Event()
    release = threading.Event()
    original_finalize_sync = supervisor._finalize_sync  # noqa: SLF001

    def _gated_finalize_sync(
        parsed: uuid.UUID,
        target_workspace: Path,
        validated: PublishMetadata,
    ) -> None:
        entered.set()
        release.wait(5.0)
        original_finalize_sync(parsed, target_workspace, validated)

    monkeypatch.setattr(
        supervisor,
        "_finalize_sync",
        _gated_finalize_sync,
    )
    finalize_task = asyncio.create_task(
        supervisor.finalize(str(session_id), metadata),
    )
    for _ in range(300):
        if entered.is_set():
            break
        await asyncio.sleep(0.01)
    assert entered.is_set()
    restore_task = asyncio.create_task(
        supervisor.restore(str(session_id), metadata),
    )
    await asyncio.sleep(0.05)
    assert not restore_task.done()
    release.set()
    finalized, restored = await asyncio.gather(finalize_task, restore_task)
    assert finalized["outcome"] == "ok"
    assert restored["outcome"] == "ok"
    assert restored["restored"] is True
    assert (workspace / "publish.json").read_text(encoding="utf-8") == initial_raw
