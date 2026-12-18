"""Tests for the worker publish supervisor, staging, logs, and HTTP API."""

import asyncio
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch

from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.settings import DEFAULT_TEMPLATE_DIR, settings
from atoms_backend.worker.application import get_app as get_worker_app
from atoms_backend.worker.isolation import build_publish_env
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


def test_build_publish_env_is_minimal_and_passes_store_settings(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Build env only includes toolchain/home/npm settings, never secrets."""
    tool_path = f"{tmp_path / 'node' / 'bin'}:{tmp_path / 'pnpm' / 'bin'}"
    store_dir = str(tmp_path / "store")
    cache_dir = str(tmp_path / "cache")
    monkeypatch.setenv("PATH", tool_path)
    monkeypatch.setenv("PNPM_STORE_DIR", store_dir)
    monkeypatch.setenv("XDG_CACHE_HOME", cache_dir)
    monkeypatch.setenv("npm_config_registry", "https://registry.example")
    for key in (
        "ATOMS_BACKEND_DEEPSEEK_API_KEY",
        "ATOMS_BACKEND_DB_PASS",
        "ATOMS_BACKEND_REDIS_PASS",
        "ATOMS_BACKEND_INTERNAL_TOKEN",
        "ATOMS_BACKEND_WORKER_TOKEN",
    ):
        monkeypatch.setenv(key, "secret-value")
    home = tmp_path / "home"

    env = build_publish_env(home)

    assert env["PATH"] == tool_path
    assert env["HOME"] == str(home)
    assert env["TMPDIR"] == str(home / "tmp")
    assert env["CI"] == "true"
    assert env["PNPM_STORE_DIR"] == store_dir
    assert env["XDG_CACHE_HOME"] == cache_dir
    assert env["npm_config_registry"] == "https://registry.example"
    serialized = repr(env)
    for leaked in (*SECRET_VALUES, "ATOMS_BACKEND_"):
        assert leaked not in serialized


def test_default_build_script_uses_frozen_commands() -> None:
    """The default build runs the frozen frozen-lockfile install and build."""
    assert "pnpm install --frozen-lockfile" in DEFAULT_BUILD_SCRIPT
    assert "pnpm build" in DEFAULT_BUILD_SCRIPT
    assert DEFAULT_BUILD_SCRIPT.index("pnpm install") < DEFAULT_BUILD_SCRIPT.index(
        "pnpm build",
    )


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
