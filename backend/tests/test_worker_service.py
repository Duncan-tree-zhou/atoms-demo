"""Tests for the worker supervisor and its internal HTTP API."""

import asyncio
import contextlib
import json
import logging
import os
import shutil
import stat
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pytest import MonkeyPatch

from atoms_backend.constants import SESSION_TOKEN_LIMIT_MESSAGE
from atoms_backend.services.model_errors import MODEL_REQUEST_TOO_LARGE_MESSAGE
from atoms_backend.services.plan import PLANNING_GUARD_UNAVAILABLE_MESSAGE
from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.settings import DEFAULT_TEMPLATE_DIR, settings
from atoms_backend.worker import __main__ as worker_main_module
from atoms_backend.worker import supervisor as supervisor_module
from atoms_backend.worker.application import get_app as get_worker_app
from atoms_backend.worker.isolation import (
    ISOLATION_MODE_ROOT_UID,
    IsolationContext,
)
from atoms_backend.worker.supervisor import TurnSupervisor, WorkerTurnError

FAKE_CHILD = Path(__file__).with_name("fake_harness_child.py")
EXPECTED_ENV_KEYS = {
    "PATH",
    "HOME",
    "TMPDIR",
    "XDG_CACHE_HOME",
    "LANG",
    "LC_ALL",
    "DSH_HOME",
    "DEEPSEEK_BASE_URL",
    "DEEPSEEK_API_KEY",
}
PLATFORM_INJECTED_ENV_KEYS = {"__CF_USER_TEXT_ENCODING"}


@pytest.fixture
def worker_settings(monkeypatch: MonkeyPatch) -> None:
    """Configure non-secret internal settings and dirty parent secrets."""
    monkeypatch.setattr(settings, "internal_api_base_url", "http://api.internal:8000")
    monkeypatch.setattr(settings, "worker_token", "worker-env-token")
    monkeypatch.setattr(settings, "internal_token", "internal-api-token")
    monkeypatch.setattr(settings, "deepseek_model", "deepseek-flash")
    monkeypatch.setenv("ATOMS_BACKEND_DEEPSEEK_API_KEY", "real-key-should-not-leak")
    monkeypatch.setenv("ATOMS_BACKEND_DB_PASS", "db-pass-should-not-leak")
    monkeypatch.setenv("ATOMS_BACKEND_REDIS_PASS", "redis-pass-should-not-leak")


def test_worker_entrypoint_forces_asyncio_loop(
    monkeypatch: MonkeyPatch,
) -> None:
    """The worker entrypoint pins uvicorn to the standard asyncio loop."""
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def _fake_run(*args: Any, **kwargs: Any) -> None:
        calls.append((args, kwargs))

    monkeypatch.setattr(worker_main_module.uvicorn, "run", _fake_run)
    worker_main_module.main()

    assert calls == [
        (
            ("atoms_backend.worker.application:get_app",),
            {
                "host": settings.worker_host,
                "port": settings.worker_port,
                "reload": False,
                "log_level": settings.log_level.value.lower(),
                "access_log": True,
                "factory": True,
                "loop": "asyncio",
            },
        ),
    ]


def _make_service(tmp_path: Path) -> WorkspaceService:
    """Create a workspace service in a temporary data directory."""
    return WorkspaceService(
        data_dir=tmp_path / "data",
        template_dir=DEFAULT_TEMPLATE_DIR,
    )


def _supervisor(
    service: WorkspaceService,
    **kwargs: Any,
) -> TurnSupervisor:
    """Build a supervisor using the fake Harness child script."""
    return TurnSupervisor(
        service,
        child_command=[sys.executable, str(FAKE_CHILD)],
        **kwargs,
    )


def _planning_guard_dirs() -> set[Path]:
    """Return temporary guard patch directories currently under TMPDIR."""
    return set(Path(tempfile.gettempdir()).glob("atoms-planning-guard-*"))


def _workspace_snapshot(workspace: Path) -> list[tuple[str, int, int, int, bytes]]:
    """Return relative paths, modes, owners, and bytes for mutation assertions."""
    snapshot: list[tuple[str, int, int, int, bytes]] = []
    entries = [workspace, *sorted(workspace.rglob("*"))]
    for path in entries:
        relative = str(path.relative_to(workspace)) if path != workspace else "."
        info = path.lstat()
        mode = stat.S_IMODE(info.st_mode)
        if path.is_symlink():
            snapshot.append((relative, mode, info.st_uid, info.st_gid, b"symlink"))
        elif path.is_dir():
            snapshot.append((relative, mode, info.st_uid, info.st_gid, b"dir"))
        else:
            snapshot.append(
                (relative, mode, info.st_uid, info.st_gid, path.read_bytes()),
            )
    return snapshot


def _make_read_only_app(workspace: Path) -> None:
    """Set legacy read-only directory/file modes on a workspace app/ tree."""
    app_dir = workspace / "app"
    files = [path for path in app_dir.rglob("*") if path.is_file()]
    directories = [path for path in app_dir.rglob("*") if path.is_dir()]
    for path in files:
        path.chmod(0o444)
    for path in [*directories, app_dir]:
        path.chmod(0o555)


def _read_meta(workspace: Path) -> dict[str, Any]:
    """Read the metadata file written by the fake Harness child."""
    result: dict[str, Any] = json.loads(
        (workspace / "child-meta.json").read_text(encoding="utf-8"),
    )
    return result


async def test_supervisor_streams_turn_and_scrubs_child_env(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """The supervisor runs the child with minimal env and workspace cwd."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    supervisor = _supervisor(service)

    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "hello worker",
        )
    ]

    assert frames == [
        {"type": "delta", "text": "fake-"},
        {"type": "delta", "text": "hello worker"},
        {
            "type": "result",
            "outcome": "completed",
            "final_text": "Fake final: hello worker",
        },
    ]
    meta = _read_meta(workspace)
    env = meta["env"]
    assert set(env) - PLATFORM_INJECTED_ENV_KEYS == EXPECTED_ENV_KEYS
    assert env["DSH_HOME"] == str(workspace / ".dsh-home")
    assert env["HOME"] == str(workspace / ".dsh-home")
    assert env["TMPDIR"] == str(workspace / ".dsh-home" / "tmp")
    assert env["XDG_CACHE_HOME"] == str(workspace / ".dsh-home" / ".cache")
    assert env["DEEPSEEK_BASE_URL"] == (
        f"http://api.internal:8000/internal/llm/sessions/{session_id}/v1"
    )
    assert env["DEEPSEEK_API_KEY"] == "worker-env-token"
    assert meta["cwd"] == str(service.workspaces_root())
    meta_text = json.dumps(meta)
    for leaked in (
        "real-key-should-not-leak",
        "db-pass-should-not-leak",
        "redis-pass-should-not-leak",
        "internal-api-token",
        "ATOMS_BACKEND_",
    ):
        assert leaked not in meta_text
    assert supervisor.active_count() == 0
    assert not supervisor.is_session_active(str(session_id))


async def test_supervisor_and_worker_api_stream_activity_lines(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Activity NDJSON lines relay unchanged in order; malformed lines skip."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    supervisor = _supervisor(service)
    expected = [
        {"type": "delta", "text": "fake-activity "},
        {"type": "thinking_delta", "step": 1, "text": "plan-1"},
        {"type": "thinking_delta", "step": 1, "text": "plan-2"},
        {"type": "thinking_end", "step": 1},
        {
            "type": "tool_call",
            "step": 1,
            "call_id": "toolu_1",
            "name": "read",
            "arguments": '{"file_path":"requirements.md"}',
        },
        {
            "type": "tool_result",
            "step": 1,
            "call_id": "toolu_1",
            "name": "read",
            "is_error": False,
            "summary": "requirements text",
        },
        {"type": "delta", "text": "done"},
        {
            "type": "result",
            "outcome": "completed",
            "final_text": "Fake final: fake-activity",
        },
    ]

    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "fake-activity",
        )
    ]
    assert frames == expected
    assert supervisor.active_count() == 0

    api_session = uuid.uuid4()
    service.create_session_workspace(api_session)
    app = get_worker_app()
    app.state.supervisor = supervisor
    auth = {"Authorization": f"Bearer {settings.internal_token}"}
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://worker.test",
    ) as client:
        streamed = await client.post(
            "/internal/worker/turns",
            json={
                "session_id": str(api_session),
                "turn_id": str(uuid.uuid4()),
                "prompt": "fake-activity",
            },
            headers=auth,
        )
        assert streamed.status_code == 200
        assert [
            json.loads(line) for line in streamed.text.splitlines() if line.strip()
        ] == expected


async def test_supervisor_normalizes_read_only_app_before_turn(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """A read-only legacy app/ tree is writable before the Harness child starts."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app_dir = workspace / "app"
    directories = [app_dir, app_dir / "src"]
    files = [path for path in app_dir.rglob("*") if path.is_file()]
    for path in files:
        path.chmod(0o444)
    for path in reversed(directories):
        path.chmod(0o555)
    try:
        supervisor = _supervisor(service)
        frames = [
            frame
            async for frame in await supervisor.start_turn(
                str(session_id),
                str(uuid.uuid4()),
                "read-only app",
            )
        ]
        assert frames[-1]["outcome"] == "completed"
        assert stat.S_IMODE(app_dir.stat().st_mode) == 0o755
        assert stat.S_IMODE((app_dir / "src").stat().st_mode) == 0o755
        for path in files:
            assert stat.S_IMODE(path.stat().st_mode) == 0o644
    finally:
        for path in directories:
            path.chmod(0o755)
        for path in files:
            path.chmod(0o644)


async def test_supervisor_planning_guard_precheck_leaves_workspace_untouched(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Guard precheck failure returns before isolation and mutates nothing."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    before = _workspace_snapshot(workspace)

    prepare_calls: list[object] = []

    def fail_prepare(*args: Any, **kwargs: Any) -> Any:
        prepare_calls.append((args, kwargs))
        raise AssertionError("planning isolation must not run before guard precheck")

    monkeypatch.setattr(
        supervisor_module,
        "create_planning_guard_patch",
        lambda **_kwargs: (None, "hash_mismatch"),
    )
    monkeypatch.setattr(
        supervisor_module,
        "prepare_planning_isolation",
        fail_prepare,
    )
    supervisor = TurnSupervisor(
        service,
        child_command=[sys.executable, "-c", "raise SystemExit('must not spawn')"],
    )
    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "plan it",
            turn_kind="planning",
        )
    ]
    assert frames == [
        {
            "type": "result",
            "outcome": "error",
            "code": "planning_guard_unavailable",
            "message": PLANNING_GUARD_UNAVAILABLE_MESSAGE,
        },
    ]
    assert not (workspace / ".dsh-home").exists()
    assert _workspace_snapshot(workspace) == before
    assert prepare_calls == []
    assert supervisor._active == {}  # noqa: SLF001
    assert supervisor._session_active == {}  # noqa: SLF001
    assert not service.staging_path(session_id).exists()
    assert not service.staging_root().exists()


async def test_supervisor_planning_guard_readiness_failure_leaves_workspace_untouched(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Real supervisor+child readiness failure uses a cleaned external temp home."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    _make_read_only_app(workspace)
    before = _workspace_snapshot(workspace)
    backend_root = str(Path(__file__).resolve().parents[1])
    marker = tmp_path / "readiness_check_called"
    wrapper = tmp_path / "readiness_fail_child.py"
    wrapper.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {backend_root!r})\n"
        "from atoms_backend.worker import harness_child\n"
        "def _fail_ready(*_args, **_kwargs):\n"
        f"    Path({str(marker)!r}).write_text('called', encoding='utf-8')\n"
        "    return False\n"
        "harness_child._wait_for_guard_ready = _fail_ready\n"
        "harness_child.main()\n",
        encoding="utf-8",
    )
    cleanup_paths: list[Path] = []
    original_prepare = supervisor_module.prepare_planning_isolation

    def capture_prepare(workspace_service: WorkspaceService, sid: str) -> Any:
        context = original_prepare(workspace_service, sid)
        assert context.planning_cleanup_path is not None
        cleanup_paths.append(context.planning_cleanup_path)
        return context

    monkeypatch.setattr(
        supervisor_module,
        "prepare_planning_isolation",
        capture_prepare,
    )
    supervisor = TurnSupervisor(
        service,
        child_command=[sys.executable, str(wrapper)],
    )
    try:
        frames = [
            frame
            async for frame in await supervisor.start_turn(
                str(session_id),
                str(uuid.uuid4()),
                "plan it",
                turn_kind="planning",
            )
        ]
        assert frames == [
            {
                "type": "result",
                "outcome": "error",
                "code": "planning_guard_unavailable",
                "message": PLANNING_GUARD_UNAVAILABLE_MESSAGE,
            },
        ]
        assert marker.read_text(encoding="utf-8") == "called"
        assert cleanup_paths and not cleanup_paths[0].exists()
        assert not (workspace / ".dsh-home").exists()
        assert _workspace_snapshot(workspace) == before
        assert not service.staging_path(session_id).exists()
        assert not service.staging_root().exists()
        assert supervisor._active == {}  # noqa: SLF001
        assert supervisor._session_active == {}  # noqa: SLF001
    finally:
        await supervisor.shutdown()


async def test_supervisor_successful_planning_turn_leaves_workspace_untouched(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """A completed real planning turn uses a temp home, not a workspace mutation."""
    from atoms_backend.services.task_context import build_planning_task_context
    from tests.test_plan_sdk import (
        _clear_proxy_env,
        _FakeToolSSEServer,
    )

    _clear_proxy_env(monkeypatch)
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    _make_read_only_app(workspace)
    # Stale workspace runtime/spill state must stay untouched during planning.
    spill = workspace / ".dsh-home" / "tmp" / "dsh-spill-planning-stale"
    spill.mkdir(parents=True)
    (spill / "out.txt").write_text("spill", encoding="utf-8")
    durable = workspace / ".dsh-home" / "sessions" / "p" / "s"
    durable.mkdir(parents=True)
    (durable / "session.v4.jsonl.zstd").write_text("durable", encoding="utf-8")
    before = _workspace_snapshot(workspace)
    cleanup_paths: list[Path] = []
    original_prepare = supervisor_module.prepare_planning_isolation

    def capture_prepare(workspace_service: WorkspaceService, sid: str) -> Any:
        context = original_prepare(workspace_service, sid)
        assert context.planning_cleanup_path is not None
        cleanup_paths.append(context.planning_cleanup_path)
        return context

    monkeypatch.setattr(
        supervisor_module,
        "prepare_planning_isolation",
        capture_prepare,
    )
    plan_args = {
        "title": "Tea shop plan",
        "summary": "Build a simple tea shop landing page.",
        "steps": [
            {"id": "inspect", "title": "Review starter", "detail": None},
            {"id": "build", "title": "Build page", "detail": None},
        ],
    }
    calls: list[tuple[str, dict[str, Any]]] = [
        ("read", {"file_path": "requirements.md"}),
        ("propose_plan", plan_args),
    ]
    with _FakeToolSSEServer(calls, "Planning done") as server:
        origin = server.url.removesuffix("/internal/llm/v1")
        monkeypatch.setattr(settings, "internal_api_base_url", origin)
        supervisor = TurnSupervisor(service)
        frames = [
            frame
            async for frame in await supervisor.start_turn(
                str(session_id),
                str(uuid.uuid4()),
                build_planning_task_context(["Build a tea shop"]),
                turn_kind="planning",
            )
        ]
        # Planning cleanup never touches the real workspace; stale spills stay
        # until a later execution turn or worker shutdown sweep cleans them.
        assert frames[-1] == {
            "type": "result",
            "outcome": "completed",
            "final_text": "Planning done",
        }
        assert any(frame.get("type") == "plan" for frame in frames)
        assert cleanup_paths
        assert cleanup_paths[0] != workspace
        assert workspace not in cleanup_paths[0].parents
        assert not cleanup_paths[0].exists()
        assert spill.exists() and (durable / "session.v4.jsonl.zstd").exists()
        assert _workspace_snapshot(workspace) == before
        assert not service.staging_path(session_id).exists()
        assert not service.staging_root().exists()
        await supervisor.shutdown()
    # Shutdown sweeps stale tmp spills only; durable state and source remain.
    assert not spill.exists()
    assert (durable / "session.v4.jsonl.zstd").read_text(encoding="utf-8") == "durable"
    assert (
        (workspace / "requirements.md")
        .read_text(encoding="utf-8")
        .startswith(
            "# Requirements",
        )
    )
    assert (workspace / "app").is_dir()


async def test_planning_spawn_cwd_is_workspaces_root_and_cleans_on_error(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Planning child spawn uses the root-traversable workspaces root cwd."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    before = _workspace_snapshot(workspace)
    cleanup_paths: list[Path] = []
    original_prepare = supervisor_module.prepare_planning_isolation

    def capture_prepare(workspace_service: WorkspaceService, sid: str) -> Any:
        context = original_prepare(workspace_service, sid)
        assert context.planning_cleanup_path is not None
        cleanup_paths.append(context.planning_cleanup_path)
        return context

    monkeypatch.setattr(
        supervisor_module,
        "prepare_planning_isolation",
        capture_prepare,
    )
    captured: dict[str, Any] = {}

    async def failing_spawn(*args: Any, **kwargs: Any) -> Any:
        captured.update(kwargs)
        raise OSError("simulated spawn failure")

    monkeypatch.setattr(
        supervisor_module.asyncio,
        "create_subprocess_exec",
        failing_spawn,
    )
    supervisor = TurnSupervisor(service)
    try:
        with pytest.raises(WorkerTurnError) as exc_info:
            await supervisor.start_turn(
                str(session_id),
                str(uuid.uuid4()),
                "plan it",
                turn_kind="planning",
            )
    finally:
        await supervisor.shutdown()
    assert exc_info.value.status_code == 500
    assert exc_info.value.code == "internal_error"
    spawn_cwd = Path(captured["cwd"])
    assert spawn_cwd == service.workspaces_root()
    assert spawn_cwd != workspace
    assert workspace not in spawn_cwd.parents
    assert os.access(spawn_cwd, os.X_OK | os.R_OK)
    assert cleanup_paths and not cleanup_paths[0].exists()
    assert _workspace_snapshot(workspace) == before
    assert not service.staging_path(session_id).exists()
    assert not service.staging_root().exists()


async def test_planning_root_branch_spawn_cwd_is_not_session_owned_workspace(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """A root-branch planning spawn never chdirs into the session-owned 0700 dir."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    before = _workspace_snapshot(workspace)
    temp_home = Path(
        tempfile.mkdtemp(prefix=f"atoms-planning-home-{session_id}-"),
    )
    temp_home.chmod(0o700)
    context = IsolationContext(
        session_id=str(session_id),
        workspace_path=workspace,
        staging_path=service.staging_path(session_id),
        dsh_home=temp_home,
        uid=34567,
        gid=34567,
        mode=ISOLATION_MODE_ROOT_UID,
        planning_cleanup_path=temp_home,
    )
    monkeypatch.setattr(
        supervisor_module,
        "prepare_planning_isolation",
        lambda *_args, **_kwargs: context,
    )
    captured: dict[str, Any] = {}

    async def failing_spawn(*args: Any, **kwargs: Any) -> Any:
        captured.update(kwargs)
        raise OSError("simulated root spawn failure")

    monkeypatch.setattr(
        supervisor_module.asyncio,
        "create_subprocess_exec",
        failing_spawn,
    )
    supervisor = TurnSupervisor(service)
    try:
        with pytest.raises(WorkerTurnError):
            await supervisor.start_turn(
                str(session_id),
                str(uuid.uuid4()),
                "plan it",
                turn_kind="planning",
            )
    finally:
        await supervisor.shutdown()
        shutil.rmtree(temp_home, ignore_errors=True)
    spawn_cwd = Path(captured["cwd"])
    assert spawn_cwd == service.workspaces_root()
    assert spawn_cwd != workspace
    assert spawn_cwd != temp_home
    assert temp_home not in spawn_cwd.parents
    assert os.access(spawn_cwd, os.X_OK | os.R_OK)
    assert captured["user"] == 34567
    assert captured["group"] == 34567
    assert not temp_home.exists()
    assert _workspace_snapshot(workspace) == before
    assert not service.staging_path(session_id).exists()


async def test_planning_cancel_at_spawn_cleans_temp_home(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Cancelling while awaiting child spawn removes the planning temp home."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    before = _workspace_snapshot(workspace)
    cleanup_paths: list[Path] = []
    original_prepare = supervisor_module.prepare_planning_isolation

    def capture_prepare(workspace_service: WorkspaceService, sid: str) -> Any:
        context = original_prepare(workspace_service, sid)
        assert context.planning_cleanup_path is not None
        cleanup_paths.append(context.planning_cleanup_path)
        return context

    monkeypatch.setattr(
        supervisor_module,
        "prepare_planning_isolation",
        capture_prepare,
    )
    gate = asyncio.Event()
    original_spawn = asyncio.create_subprocess_exec

    async def slow_spawn(*args: Any, **kwargs: Any) -> Any:
        gate.set()
        await asyncio.sleep(30)
        return await original_spawn(*args, **kwargs)

    monkeypatch.setattr(
        supervisor_module.asyncio,
        "create_subprocess_exec",
        slow_spawn,
    )
    supervisor = TurnSupervisor(
        service,
        child_command=[sys.executable, "-c", "print('never')"],
    )
    task = asyncio.create_task(
        supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "plan it",
            turn_kind="planning",
        ),
    )
    try:
        await asyncio.wait_for(gate.wait(), timeout=5.0)
        assert cleanup_paths and cleanup_paths[0].exists()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        assert cleanup_paths and not cleanup_paths[0].exists()
        assert not list(
            Path(tempfile.gettempdir()).glob(
                f"atoms-planning-home-{session_id}-*",
            ),
        )
        assert _workspace_snapshot(workspace) == before
        assert not service.staging_path(session_id).exists()
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await supervisor.shutdown()


async def test_planning_cancel_during_prepare_cleans_temp_home(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Event-gated cancellation during prepare cleans temp and guard dirs."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    before = _workspace_snapshot(workspace)
    guard_before = _planning_guard_dirs()
    entered = threading.Event()
    release = threading.Event()
    created_paths: list[Path] = []
    original_prepare = supervisor_module.prepare_planning_isolation

    def gated_prepare(workspace_service: WorkspaceService, sid: str) -> Any:
        entered.set()
        assert release.wait(timeout=5.0)
        context = original_prepare(workspace_service, sid)
        assert context.planning_cleanup_path is not None
        created_paths.append(context.planning_cleanup_path)
        return context

    monkeypatch.setattr(
        supervisor_module,
        "prepare_planning_isolation",
        gated_prepare,
    )
    supervisor = TurnSupervisor(
        service,
        child_command=[sys.executable, "-c", "print('never')"],
    )
    task = asyncio.create_task(
        supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "plan it",
            turn_kind="planning",
        ),
    )
    try:
        assert await asyncio.to_thread(entered.wait, 5.0)
        task.cancel()
        release.set()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        assert task.cancelled()
        assert created_paths
        assert not created_paths[0].exists()
        assert _planning_guard_dirs() == guard_before
        assert not list(
            Path(tempfile.gettempdir()).glob(
                f"atoms-planning-home-{session_id}-*",
            ),
        )
        assert _workspace_snapshot(workspace) == before
        assert not service.staging_path(session_id).exists()
    finally:
        release.set()
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await supervisor.shutdown()


async def test_planning_prepare_inner_task_cancel_releases_and_cleans(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Cancelling all peer tasks while preparing cannot spin or leak temp/guard."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    before = _workspace_snapshot(workspace)
    guard_before = _planning_guard_dirs()
    materialized = threading.Event()
    release = threading.Event()
    created_paths: list[Path] = []
    original_prepare = supervisor_module.prepare_planning_isolation

    def gated_prepare(workspace_service: WorkspaceService, sid: str) -> Any:
        context = original_prepare(workspace_service, sid)
        assert context.planning_cleanup_path is not None
        created_paths.append(context.planning_cleanup_path)
        materialized.set()
        assert release.wait(timeout=5.0)
        return context

    monkeypatch.setattr(
        supervisor_module,
        "prepare_planning_isolation",
        gated_prepare,
    )
    supervisor = TurnSupervisor(
        service,
        child_command=[sys.executable, "-c", "print('never')"],
    )
    outer = asyncio.create_task(
        supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "plan it",
            turn_kind="planning",
        ),
    )
    try:
        assert await asyncio.to_thread(materialized.wait, 5.0)
        assert created_paths and created_paths[0].exists()
        outer.cancel()
        await asyncio.sleep(0)
        current = asyncio.current_task()
        peers = [
            task
            for task in asyncio.all_tasks()
            if task is not current
            and task is not outer
            and getattr(task.get_coro(), "__qualname__", "") == "to_thread"
        ]
        # Preparation uses an executor future, not a cancellable asyncio Task.
        assert peers == []
        for peer in peers:
            peer.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(outer, timeout=5.0)
        assert outer.cancelled()
        assert not created_paths[0].exists()
        assert _planning_guard_dirs() == guard_before
        assert not list(
            Path(tempfile.gettempdir()).glob(
                f"atoms-planning-home-{session_id}-*",
            ),
        )
        assert _workspace_snapshot(workspace) == before
        assert not service.staging_path(session_id).exists()
    finally:
        release.set()
        if not outer.done():
            outer.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await outer
        await supervisor.shutdown()


def test_planning_prepare_asyncio_run_teardown_cleans_temp_and_guard(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Real event-loop teardown during prepare returns promptly and cleans up."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    before = _workspace_snapshot(workspace)
    guard_before = _planning_guard_dirs()
    entered = threading.Event()
    release = threading.Event()
    created_paths: list[Path] = []
    original_prepare = supervisor_module.prepare_planning_isolation

    def gated_prepare(workspace_service: WorkspaceService, sid: str) -> Any:
        entered.set()
        assert release.wait(timeout=5.0)
        context = original_prepare(workspace_service, sid)
        assert context.planning_cleanup_path is not None
        created_paths.append(context.planning_cleanup_path)
        return context

    monkeypatch.setattr(
        supervisor_module,
        "prepare_planning_isolation",
        gated_prepare,
    )

    async def scenario() -> TurnSupervisor:
        supervisor = TurnSupervisor(
            service,
            child_command=[sys.executable, "-c", "print('never')"],
        )
        outer = asyncio.create_task(
            supervisor.start_turn(
                str(session_id),
                str(uuid.uuid4()),
                "plan it",
                turn_kind="planning",
            ),
        )
        assert await asyncio.to_thread(entered.wait, 5.0)
        outer.cancel()
        await asyncio.sleep(0)
        release.set()
        return supervisor

    try:
        supervisor = asyncio.run(scenario())
        asyncio.run(supervisor.shutdown())
        assert created_paths
        assert not created_paths[0].exists()
        assert _planning_guard_dirs() == guard_before
        assert not list(
            Path(tempfile.gettempdir()).glob(
                f"atoms-planning-home-{session_id}-*",
            ),
        )
        assert _workspace_snapshot(workspace) == before
        assert not service.staging_path(session_id).exists()
    finally:
        release.set()


async def test_planning_cancel_during_stdin_start_cleans_temp_home(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """Cancelling during the start write terminates the child and cleans temp."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    before = _workspace_snapshot(workspace)
    cleanup_paths: list[Path] = []
    original_prepare = supervisor_module.prepare_planning_isolation

    def capture_prepare(workspace_service: WorkspaceService, sid: str) -> Any:
        context = original_prepare(workspace_service, sid)
        assert context.planning_cleanup_path is not None
        cleanup_paths.append(context.planning_cleanup_path)
        return context

    monkeypatch.setattr(
        supervisor_module,
        "prepare_planning_isolation",
        capture_prepare,
    )
    gate = asyncio.Event()
    supervisor = TurnSupervisor(
        service,
        child_command=[
            sys.executable,
            "-c",
            "import time; time.sleep(30)",
        ],
    )

    async def slow_write(*_args: Any, **_kwargs: Any) -> None:
        gate.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(supervisor, "_write_stdin", slow_write)
    task = asyncio.create_task(
        supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "plan it",
            turn_kind="planning",
        ),
    )
    try:
        await asyncio.wait_for(gate.wait(), timeout=5.0)
        assert cleanup_paths and cleanup_paths[0].exists()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        assert cleanup_paths and not cleanup_paths[0].exists()
        assert supervisor.active_count() == 0
        assert not list(
            Path(tempfile.gettempdir()).glob(
                f"atoms-planning-home-{session_id}-*",
            ),
        )
        assert _workspace_snapshot(workspace) == before
        assert not service.staging_path(session_id).exists()
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await supervisor.shutdown()


async def test_supervisor_cancels_running_child(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Cancelling an active turn writes the cancel command and ends cancelled."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    supervisor = _supervisor(service)
    turn_id = str(uuid.uuid4())

    stream = await supervisor.start_turn(str(session_id), turn_id, "fake-cancel")
    iterator = stream.__aiter__()
    first = await iterator.__anext__()
    assert first["type"] == "delta"
    assert await supervisor.cancel(turn_id) is True
    rest = [frame async for frame in iterator]
    assert rest[-1] == {"type": "result", "outcome": "cancelled"}
    assert await supervisor.cancel(turn_id) is False
    assert await supervisor.cancel(str(uuid.uuid4())) is False
    assert supervisor.active_count() == 0


async def test_supervisor_maps_child_error_result(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """A child error result is passed through with a contract error code."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    supervisor = _supervisor(service)

    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "fake-error",
        )
    ]
    assert frames == [
        {"type": "delta", "text": "fake-err "},
        {
            "type": "result",
            "outcome": "error",
            "code": "model_error",
            "message": "Fake worker model error",
        },
    ]
    assert supervisor.active_count() == 0


async def test_supervisor_preserves_session_token_limit_child_error(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """The child's session token limit error keeps its exact contract shape."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    supervisor = _supervisor(service)

    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "fake-session-token-limit",
        )
    ]
    assert frames == [
        {"type": "delta", "text": "fake-limit "},
        {
            "type": "result",
            "outcome": "error",
            "code": "session_token_limit_reached",
            "message": SESSION_TOKEN_LIMIT_MESSAGE,
        },
    ]
    assert supervisor.active_count() == 0


async def test_supervisor_maps_raw_llm_too_large_child_error_safely(
    tmp_path: Path,
    worker_settings: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Raw gateway 413 text is mapped friendly and logged without raw content."""
    caplog.set_level(logging.WARNING, logger="atoms_backend.worker.supervisor")
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    supervisor = _supervisor(service)
    turn_id = str(uuid.uuid4())
    prompt = "fake-llm-too-large PROMPT_MARKER_93"

    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            turn_id,
            prompt,
        )
    ]
    assert frames[-1] == {
        "type": "result",
        "outcome": "error",
        "code": "model_error",
        "message": MODEL_REQUEST_TOO_LARGE_MESSAGE,
    }
    assert "The request body is too large." not in str(frames)
    assert "event=model_error_mapped" in caplog.text
    assert "status=413" in caplog.text
    assert f"session_id={session_id}" in caplog.text
    assert f"turn_id={turn_id}" in caplog.text
    assert "error_code=model_error" in caplog.text
    assert "PROMPT_MARKER_93" not in caplog.text
    assert "The request body is too large." not in caplog.text
    assert supervisor.active_count() == 0


async def test_supervisor_validates_and_enforces_limits(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """The supervisor validates ids, workspace existence, and concurrency."""
    service = _make_service(tmp_path)
    session_one = uuid.uuid4()
    session_two = uuid.uuid4()
    service.create_session_workspace(session_one)
    service.create_session_workspace(session_two)
    supervisor = _supervisor(service, max_concurrent_turns=1)

    with pytest.raises(WorkerTurnError) as invalid:
        await supervisor.start_turn("not-a-uuid", str(uuid.uuid4()), "hello")
    assert invalid.value.status_code == 400
    assert invalid.value.code == "invalid_request"

    with pytest.raises(WorkerTurnError) as empty:
        await supervisor.start_turn(str(session_one), str(uuid.uuid4()), "   ")
    assert empty.value.status_code == 400

    with pytest.raises(WorkerTurnError) as missing:
        await supervisor.start_turn(
            str(uuid.uuid4()),
            str(uuid.uuid4()),
            "hello",
        )
    assert missing.value.status_code == 404
    assert missing.value.code == "workspace_not_found"

    turn_id = str(uuid.uuid4())
    stream = await supervisor.start_turn(
        str(session_one),
        turn_id,
        "fake-cancel",
    )
    iterator = stream.__aiter__()
    await iterator.__anext__()

    with pytest.raises(WorkerTurnError) as duplicate:
        await supervisor.start_turn(str(session_one), str(uuid.uuid4()), "hello")
    assert duplicate.value.status_code == 409
    assert duplicate.value.code == "turn_in_progress"

    with pytest.raises(WorkerTurnError) as busy:
        await supervisor.start_turn(str(session_two), str(uuid.uuid4()), "hello")
    assert busy.value.status_code == 409
    assert busy.value.code == "worker_busy"

    await supervisor.cancel(turn_id)
    rest = [frame async for frame in iterator]
    assert rest[-1]["outcome"] == "cancelled"


async def test_supervisor_timeout_terminates_child(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """A child exceeding the turn timeout yields a timeout error result."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    supervisor = _supervisor(service, turn_timeout_seconds=0.2)

    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "fake-hang",
        )
    ]
    assert frames[0]["type"] == "delta"
    assert frames[-1] == {
        "type": "result",
        "outcome": "error",
        "code": "timeout",
        "message": "The generation timed out.",
    }
    assert supervisor.active_count() == 0


async def test_supervisor_retains_tracking_until_alive_child_exits(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """A child that survives kill attempts stays tracked until it exits."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    supervisor = _supervisor(
        service,
        turn_timeout_seconds=0.1,
        exit_grace_seconds=0.05,
        kill_grace_seconds=0.05,
    )

    async def _denied(*_args: object, **_kwargs: object) -> None:
        raise PermissionError("simulated supervisor without CAP_KILL")

    monkeypatch.setattr(
        asyncio.subprocess.Process,
        "terminate",
        _denied,
    )
    monkeypatch.setattr(
        asyncio.subprocess.Process,
        "kill",
        _denied,
    )
    monkeypatch.setattr(
        supervisor_module.os,
        "killpg",
        _denied,
    )
    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "fake-stubborn",
        )
    ]
    assert frames[0] == {"type": "delta", "text": "fake-stubborn "}
    assert frames[-1] == {
        "type": "result",
        "outcome": "error",
        "code": "timeout",
        "message": "The generation timed out.",
    }
    assert supervisor.active_count() == 1
    assert supervisor.is_session_active(str(session_id))
    for _ in range(150):
        if supervisor.active_count() == 0:
            break
        await asyncio.sleep(0.02)
    assert supervisor.active_count() == 0
    assert not supervisor.is_session_active(str(session_id))


async def test_supervisor_kills_process_group_for_cancelled_child(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Cancel/timeout tears down the whole child process group."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    supervisor = _supervisor(service)
    turn_id = str(uuid.uuid4())

    stream = await supervisor.start_turn(
        str(session_id),
        turn_id,
        "fake-group",
    )
    iterator = stream.__aiter__()
    first = await iterator.__anext__()
    assert first == {"type": "delta", "text": "fake-group "}
    pid_file = workspace / "grandchild.pid"
    for _ in range(100):
        if pid_file.exists():
            break
        await asyncio.sleep(0.01)
    assert pid_file.exists()
    grandchild_pid = int(pid_file.read_text(encoding="utf-8"))

    assert await supervisor.cancel(turn_id) is True
    rest = [frame async for frame in iterator]
    assert rest[-1] == {"type": "result", "outcome": "cancelled"}

    gone = False
    for _ in range(150):
        if supervisor.active_count() == 0:
            try:
                os.kill(grandchild_pid, 0)
            except ProcessLookupError:
                gone = True
                break
        await asyncio.sleep(0.02)
    assert gone, "grandchild process survived process-group cleanup"
    assert supervisor.active_count() == 0
    assert not supervisor.is_session_active(str(session_id))


async def test_supervisor_shutdown_reaps_active_children(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Worker shutdown terminates active children and releases tracking."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    supervisor = _supervisor(
        service,
        exit_grace_seconds=0.5,
        kill_grace_seconds=0.5,
    )
    turn_id = str(uuid.uuid4())
    stream = await supervisor.start_turn(
        str(session_id),
        turn_id,
        "fake-hang",
    )
    iterator = stream.__aiter__()
    first = await iterator.__anext__()
    assert first == {"type": "delta", "text": "fake-hang "}
    assert supervisor.active_count() == 1

    await supervisor.shutdown()
    assert supervisor.active_count() == 0
    assert not supervisor.is_session_active(str(session_id))
    rest = [frame async for frame in iterator]
    assert rest[-1]["outcome"] == "cancelled"


async def test_worker_http_api_auth_streaming_and_errors(  # noqa: PLR0915
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """The worker API gates requests, streams NDJSON, and maps errors."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app = get_worker_app()
    supervisor = _supervisor(service)
    app.state.supervisor = supervisor
    auth = {"Authorization": f"Bearer {settings.internal_token}"}

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://worker.test",
    ) as client:
        health_unauth = await client.get("/internal/worker/health")
        assert health_unauth.status_code == 401
        assert health_unauth.json()["error"]["code"] == "unauthorized"
        health = await client.get("/internal/worker/health", headers=auth)
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}

        payload = {
            "session_id": str(session_id),
            "turn_id": str(uuid.uuid4()),
            "prompt": "hello api",
        }
        missing_auth = await client.post("/internal/worker/turns", json=payload)
        assert missing_auth.status_code == 401
        assert missing_auth.json()["error"]["code"] == "unauthorized"

        wrong_auth = await client.post(
            "/internal/worker/turns",
            json=payload,
            headers={"Authorization": "Bearer wrong"},
        )
        assert wrong_auth.status_code == 401

        non_ascii_auth = await client.post(
            "/internal/worker/turns",
            json=payload,
            headers={b"Authorization": "Bearer tökén-value".encode("latin-1")},
        )
        assert non_ascii_auth.status_code == 401
        assert non_ascii_auth.json()["error"]["code"] == "unauthorized"

        streamed = await client.post(
            "/internal/worker/turns",
            json=payload,
            headers=auth,
        )
        assert streamed.status_code == 200
        assert streamed.headers["content-type"].startswith(
            "application/x-ndjson",
        )
        lines = [
            json.loads(line) for line in streamed.text.splitlines() if line.strip()
        ]
        assert lines == [
            {"type": "delta", "text": "fake-"},
            {"type": "delta", "text": "hello api"},
            {
                "type": "result",
                "outcome": "completed",
                "final_text": "Fake final: hello api",
            },
        ]
        meta = _read_meta(workspace)
        assert set(meta["env"]) - PLATFORM_INJECTED_ENV_KEYS == EXPECTED_ENV_KEYS
        assert "real-key-should-not-leak" not in json.dumps(meta)

        bad_id = await client.post(
            "/internal/worker/turns",
            json={"session_id": "bad", "turn_id": "bad", "prompt": "x"},
            headers=auth,
        )
        assert bad_id.status_code == 400
        assert bad_id.json()["error"]["code"] == "invalid_request"

        unknown = await client.post(
            "/internal/worker/turns",
            json={
                "session_id": str(uuid.uuid4()),
                "turn_id": str(uuid.uuid4()),
                "prompt": "x",
            },
            headers=auth,
        )
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "workspace_not_found"

        bad_cancel = await client.post(
            "/internal/worker/turns/not-a-uuid/cancel",
            headers=auth,
        )
        assert bad_cancel.status_code == 400
        no_turn = await client.post(
            f"/internal/worker/turns/{uuid.uuid4()}/cancel",
            headers=auth,
        )
        assert no_turn.status_code == 200
        assert no_turn.json() == {"cancelled": False}

        cancel_session = uuid.uuid4()
        service.create_session_workspace(cancel_session)
        cancel_turn_id = str(uuid.uuid4())
        stream = await supervisor.start_turn(
            str(cancel_session),
            cancel_turn_id,
            "fake-cancel",
        )
        iterator = stream.__aiter__()
        first = await iterator.__anext__()
        assert first["type"] == "delta"
        cancelled = await client.post(
            f"/internal/worker/turns/{cancel_turn_id}/cancel",
            headers=auth,
        )
        assert cancelled.status_code == 200
        assert cancelled.json() == {"cancelled": True}
        rest = [frame async for frame in iterator]
        assert rest[-1]["outcome"] == "cancelled"
        assert supervisor.active_count() == 0


async def test_supervisor_relays_progress_and_skips_malformed(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Progress lines relay raw accepted fields; malformed progress lines skip."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    supervisor = _supervisor(service)
    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "fake-progress",
        )
    ]
    assert frames == [
        {"type": "delta", "text": "fake-progress "},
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
        },
        {"type": "delta", "text": "done"},
        {
            "type": "result",
            "outcome": "completed",
            "final_text": "Fake final: fake-progress",
        },
    ]
    meta = _read_meta(service.workspace_path(session_id))
    patch_path = meta["start"].get("progress_patch_path")
    assert isinstance(patch_path, str) and patch_path
    assert not Path(patch_path).exists()


async def test_supervisor_turn_succeeds_when_progress_plugin_unavailable(
    tmp_path: Path,
    worker_settings: None,
    monkeypatch: MonkeyPatch,
) -> None:
    """A rejected progress plugin omits the patch and still runs the turn."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    monkeypatch.setattr(
        supervisor_module,
        "create_progress_patch",
        lambda **_kwargs: (None, "hash_mismatch"),
    )
    supervisor = _supervisor(service)
    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "hello worker",
        )
    ]
    assert frames[-1]["outcome"] == "completed"
    meta = _read_meta(service.workspace_path(session_id))
    assert "progress_patch_path" not in meta["start"]


async def test_supervisor_and_api_stream_surrogate_lines_safely(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Surrogate child lines never crash the supervisor or worker NDJSON stream."""
    high = chr(0xD800)
    low = chr(0xDC00)
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    supervisor = _supervisor(service)
    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "fake-surrogate",
        )
    ]
    assert frames[0] == {"type": "delta", "text": f"fake{chr(0xFFFD)}delta"}
    assert any(frame.get("type") == "thinking_delta" for frame in frames)
    assert any(frame.get("type") == "tool_call" for frame in frames)
    assert any(frame.get("type") == "tool_result" for frame in frames)
    assert all(frame.get("type") != "progress" for frame in frames)
    assert frames[-1]["outcome"] == "completed"
    assert high not in str(frames)
    assert low not in str(frames)
    assert chr(0xFFFD) in str(frames)
    json.dumps(frames, ensure_ascii=False).encode("utf-8")
    assert supervisor.active_count() == 0

    api_session = uuid.uuid4()
    service.create_session_workspace(api_session)
    app = get_worker_app()
    app.state.supervisor = supervisor
    auth = {"Authorization": f"Bearer {settings.internal_token}"}
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://worker.test",
    ) as client:
        response = await client.post(
            "/internal/worker/turns",
            json={
                "session_id": str(api_session),
                "turn_id": str(uuid.uuid4()),
                "prompt": "fake-surrogate",
            },
            headers=auth,
        )
        assert response.status_code == 200
        body = response.content.decode("utf-8")
        lines = [json.loads(line) for line in body.splitlines() if line.strip()]
        assert lines[-1]["outcome"] == "completed"
        assert high not in body
        assert low not in body


@pytest.mark.parametrize(
    ("prompt", "expected_outcome"),
    [
        ("fake-spill-complete", "completed"),
        ("fake-spill-error", "error"),
    ],
)
async def test_supervisor_cleans_turn_spills_after_success_and_error(
    tmp_path: Path,
    worker_settings: None,
    prompt: str,
    expected_outcome: str,
) -> None:
    """Spills are removed after completed/failed turns; durable/workspace stay."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    supervisor = _supervisor(service)
    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            prompt,
        )
    ]
    assert frames[-1]["outcome"] == expected_outcome
    dsh_home = workspace / ".dsh-home"
    assert not list((dsh_home / "tmp").glob("dsh-spill-*"))
    assert (dsh_home / "tmp").is_dir()
    assert stat.S_IMODE((dsh_home / "tmp").stat().st_mode) == 0o700
    assert (
        dsh_home / "sessions" / "project" / "session-1" / "session.v4.jsonl.zstd"
    ).read_text(encoding="utf-8") == "durable"
    assert (workspace / "app" / "src" / "keep.txt").read_text(
        encoding="utf-8",
    ) == "keep"


async def test_supervisor_keeps_active_turn_spill_then_cleans_on_cancel(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """A running turn keeps its spill file until cancellation cleanup."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    supervisor = _supervisor(service)
    turn_id = str(uuid.uuid4())
    stream = await supervisor.start_turn(
        str(session_id),
        turn_id,
        "fake-spill-cancel",
    )
    iterator = stream.__aiter__()
    first = await iterator.__anext__()
    assert first == {"type": "delta", "text": "fake-spill "}
    dsh_home = workspace / ".dsh-home"
    assert list((dsh_home / "tmp").glob("dsh-spill-*"))
    # Startup/shutdown sweeps skip workspaces with an active turn.
    assert await supervisor.sweep_stale_harness_tmp() == 0
    assert list((dsh_home / "tmp").glob("dsh-spill-*"))
    assert await supervisor.cancel(turn_id) is True
    rest = [frame async for frame in iterator]
    assert rest[-1] == {"type": "result", "outcome": "cancelled"}
    for _ in range(100):
        if supervisor.active_count() == 0:
            break
        await asyncio.sleep(0.02)
    assert supervisor.active_count() == 0
    assert not list((dsh_home / "tmp").glob("dsh-spill-*"))
    assert (
        dsh_home / "sessions" / "project" / "session-1" / "session.v4.jsonl.zstd"
    ).read_text(encoding="utf-8") == "durable"
    assert (workspace / "app" / "src" / "keep.txt").read_text(
        encoding="utf-8",
    ) == "keep"


async def test_supervisor_sweeps_stale_spills_before_turn_and_on_sweep(
    tmp_path: Path,
    worker_settings: None,
) -> None:
    """Stale spills are removed before turns and by explicit startup/shutdown sweeps."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = workspace / ".dsh-home"
    stale = dsh_home / "tmp" / "dsh-spill-stale"
    stale.mkdir(parents=True)
    (stale / "out.txt").write_text("spill", encoding="utf-8")
    durable = dsh_home / "sessions" / "project" / "session-1"
    durable.mkdir(parents=True)
    (durable / "session.v4.jsonl.zstd").write_text("durable", encoding="utf-8")
    app_file = workspace / "app" / "src" / "keep.txt"
    app_file.write_text("keep", encoding="utf-8")

    supervisor = _supervisor(service)
    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "hello worker",
        )
    ]
    assert frames[-1]["outcome"] == "completed"
    assert not stale.exists()
    assert (durable / "session.v4.jsonl.zstd").exists()
    assert app_file.read_text(encoding="utf-8") == "keep"

    second = uuid.uuid4()
    second_ws = service.create_session_workspace(second)
    second_stale = second_ws / ".dsh-home" / "tmp" / "dsh-spill-stale"
    second_stale.mkdir(parents=True)
    (second_stale / "out.txt").write_text("spill", encoding="utf-8")
    second_durable = second_ws / ".dsh-home" / "sessions" / "p" / "s"
    second_durable.mkdir(parents=True)
    (second_durable / "session.v4.jsonl.zstd").write_text("durable", encoding="utf-8")
    await supervisor.sweep_stale_harness_tmp()
    assert not second_stale.exists()
    assert (second_durable / "session.v4.jsonl.zstd").exists()

    third = uuid.uuid4()
    third_ws = service.create_session_workspace(third)
    third_stale = third_ws / ".dsh-home" / "tmp" / "dsh-spill-shutdown"
    third_stale.mkdir(parents=True)
    (third_stale / "out.txt").write_text("spill", encoding="utf-8")
    await supervisor.shutdown()
    assert not third_stale.exists()
    assert (third_ws / "app").is_dir()


async def test_supervisor_soft_resets_oversized_state_before_turn(
    tmp_path: Path,
    worker_settings: None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Supervisor pre-turn maintenance soft-resets oversized durable state."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = workspace / ".dsh-home"
    session = dsh_home / "sessions" / "project" / "session-1"
    session.mkdir(parents=True)
    (session / "session.v4.jsonl.zstd").write_text(
        "OLD_SECRET_PROMPT" + ("z" * 1_200_000),
        encoding="utf-8",
    )
    subagent = dsh_home / "sessions" / "project" / "child-1"
    subagent.mkdir(parents=True)
    (subagent / "session.v4.jsonl.zstd").write_text(
        "OLD_SUBAGENT_PROMPT" + ("w" * 600_000),
        encoding="utf-8",
    )
    cache = dsh_home / "storages" / "session_projcache" / "sessions"
    cache.mkdir(parents=True)
    (cache / "old.json").write_text("OLD_CACHE_SECRET", encoding="utf-8")
    (dsh_home / ".atoms-session").write_text(str(session_id), encoding="utf-8")
    requirements = workspace / "requirements.md"
    requirements.write_text("Keep this requirement\n", encoding="utf-8")
    app_file = workspace / "app" / "src" / "App.jsx"
    app_file.write_text("source stays\n", encoding="utf-8")
    caplog.set_level(logging.WARNING, logger="atoms_backend.worker.context_guard")

    supervisor = _supervisor(service)
    frames = [
        frame
        async for frame in await supervisor.start_turn(
            str(session_id),
            str(uuid.uuid4()),
            "hello after oversized transcript",
        )
    ]
    assert frames[-1]["outcome"] == "completed"
    assert not session.exists()
    assert not subagent.exists()
    assert not (cache / "old.json").exists()
    assert list((dsh_home / "sessions").iterdir()) == []
    assert requirements.read_text(encoding="utf-8") == "Keep this requirement\n"
    assert app_file.read_text(encoding="utf-8") == "source stays\n"
    assert "event=harness_state_soft_reset" in caplog.text
    assert "durable_bytes=" in caplog.text
    assert "threshold_bytes=1048576" in caplog.text
    assert "OLD_SECRET_PROMPT" not in caplog.text
    assert "OLD_SUBAGENT_PROMPT" not in caplog.text
    assert "hello after oversized transcript" not in caplog.text
    meta = _read_meta(workspace)
    assert meta["start"]["harness_durable_state_max_bytes"] == 1_048_576
    assert meta["start"]["harness_tmp_max_bytes"] == 8_388_608
    assert isinstance(meta["start"].get("context_guard_patch_path"), str)
    assert not Path(meta["start"]["context_guard_patch_path"]).exists()


async def test_supervisor_forwards_only_safe_child_soft_reset_stderr_events(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Only UUID/unknown, expected-id child soft-reset lines are forwarded safely."""
    caplog.set_level(logging.WARNING, logger="atoms_backend.worker.supervisor")
    session_id = "11111111-1111-4111-8111-111111111111"
    turn_id = "22222222-2222-4222-8222-222222222222"
    safe_event = (
        "WARNING:atoms_backend.worker.context_guard:"
        "Harness durable state soft reset: event=harness_state_soft_reset "
        f"session_id={session_id} turn_id={turn_id} "
        "durable_bytes=3000 threshold_bytes=1048576 removed_files=2\n"
    ).encode()
    safe_unreadable = (
        "WARNING:atoms_backend.worker.context_guard:"
        "Harness durable state inspection incomplete: "
        "event=harness_state_unreadable "
        f"session_id={session_id} turn_id={turn_id} "
        "unreadable_dirs=2 threshold_bytes=1048576\n"
    ).encode()
    crafted_lines = [
        safe_event,
        safe_unreadable,
        b"WARNING: raw secret prompt SECRET_PROMPT_DO_NOT_LOG\n",
        (
            b"Harness durable state soft reset: "
            b"event=harness_state_soft_reset session_id=SECRET_PROMPT_TOKEN"
            b"\x1b[31m turn_id=x durable_bytes=1 threshold_bytes=1 "
            b"removed_files=1\n"
        ),
        (
            b"Harness durable state soft reset: "
            b"event=harness_state_soft_reset "
            b"session_id=33333333-3333-4333-8333-333333333333 "
            b"turn_id=44444444-4444-4444-8444-444444444444 "
            b"durable_bytes=1 threshold_bytes=1 removed_files=1\n"
        ),
        (
            b"Harness durable state soft reset: "
            b"event=harness_state_soft_reset "
            b"session_id=11111111-1111-4111-8111-111111111111 "
            b"turn_id=55555555-5555-4555-8555-555555555555 "
            b"durable_bytes=1 threshold_bytes=1 removed_files=1\n"
        ),
        (
            b"Harness durable state soft reset: "
            b"event=harness_state_soft_reset session_id=unknown "
            b"turn_id=unknown durable_bytes=1 threshold_bytes=1 "
            b"removed_files=1\n"
        ),
        (
            b"Harness durable state soft reset: "
            b"event=harness_state_soft_reset "
            b"session_id=11111111-1111-4111-8111-111111111111 "
            b"turn_id=22222222-2222-4222-8222-222222222222 "
            b"durable_bytes=1 threshold_bytes=1 removed_files=1 EXTRA_SECRET\n"
        ),
        (
            b"Harness durable state inspection incomplete: "
            b"event=harness_state_unreadable session_id=SECRET_UNREADABLE_TOKEN"
            b"\x1b[31m turn_id=unknown unreadable_dirs=1 "
            b"threshold_bytes=1\n"
        ),
        (
            b"Harness durable state inspection incomplete: "
            b"event=harness_state_unreadable "
            b"session_id=11111111-1111-4111-8111-111111111111 "
            b"turn_id=99999999-9999-4999-8999-999999999999 "
            b"unreadable_dirs=1 threshold_bytes=1\n"
        ),
        (
            b"Harness durable state inspection incomplete: "
            b"event=harness_state_unreadable "
            b"session_id=11111111-1111-4111-8111-111111111111 "
            b"turn_id=22222222-2222-4222-8222-222222222222 "
            b"unreadable_dirs=1 threshold_bytes=1 EXTRA_SECRET\n"
        ),
    ]

    class FakeStderr:
        def __init__(self) -> None:
            self._lines = list(crafted_lines)

        async def readline(self) -> bytes:
            return self._lines.pop(0) if self._lines else b""

    class FakeProcess:
        stderr = FakeStderr()

    fake_process: Any = FakeProcess()
    await TurnSupervisor._drain_stderr(  # noqa: SLF001
        fake_process,
        expected_session_id=session_id,
        expected_turn_id=turn_id,
    )
    messages = [record.getMessage() for record in caplog.records]
    reset_messages = [
        message for message in messages if "event=harness_state_soft_reset" in message
    ]
    unreadable_messages = [
        message for message in messages if "event=harness_state_unreadable" in message
    ]
    assert len(reset_messages) == 1
    assert len(unreadable_messages) == 1
    assert "unreadable_dirs=2" in unreadable_messages[0]
    assert "threshold_bytes=1048576" in unreadable_messages[0]
    reset_message = reset_messages[0]
    assert f"session_id={session_id}" in reset_message
    assert f"turn_id={turn_id}" in reset_message
    assert "durable_bytes=3000" in reset_message
    assert "threshold_bytes=1048576" in reset_message
    assert "removed_files=2" in reset_message
    for leaked in (
        "SECRET_PROMPT_DO_NOT_LOG",
        "SECRET_PROMPT_TOKEN",
        "EXTRA_SECRET",
        "33333333-3333-4333-8333-333333333333",
        "44444444-4444-4444-8444-444444444444",
        "55555555-5555-4555-8555-555555555555",
        "99999999-9999-4999-8999-999999999999",
        "SECRET_UNREADABLE_TOKEN",
        "unknown",
        "\x1b",
    ):
        assert leaked not in caplog.text

    # Without expected ids, UUID and literal unknown forms are forwarded, but
    # arbitrary/control/secret tokens are still rejected.
    caplog.clear()
    supervisor_module._forward_child_stderr_line(  # noqa: SLF001
        "Harness durable state soft reset: event=harness_state_soft_reset "
        "session_id=unknown turn_id=unknown durable_bytes=1 "
        "threshold_bytes=1 removed_files=1",
    )
    supervisor_module._forward_child_stderr_line(  # noqa: SLF001
        "Harness durable state soft reset: event=harness_state_soft_reset "
        "session_id=SECRET_TOKEN\x1b[31m turn_id=unknown durable_bytes=1 "
        "threshold_bytes=1 removed_files=1",
    )
    messages = [record.getMessage() for record in caplog.records]
    assert len(messages) == 1
    assert "session_id=unknown turn_id=unknown" in messages[0]
    assert "SECRET_TOKEN" not in caplog.text
    assert "\x1b" not in caplog.text
