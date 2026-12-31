"""Unit tests for context guard asset, prompt guidance, and harness hygiene."""

import logging
import os
import shutil
import stat
import threading
import uuid
from pathlib import Path
from typing import Any

import pytest
from pytest import LogCaptureFixture, MonkeyPatch

from atoms_backend.services.workspace import WorkspaceError, WorkspaceService
from atoms_backend.settings import DEFAULT_TEMPLATE_DIR, Settings, settings
from atoms_backend.worker import (
    context_guard,
    context_guard_plugin,
    harness_child,
)
from atoms_backend.worker.isolation import (
    DshHomeOwnership,
    build_harness_prompt,
    handoff_dsh_home_to_session,
    reclaim_dsh_home_for_supervisor,
)


def test_context_guard_asset_precheck_patch_and_validation(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """The trusted context guard asset passes precheck and patch validation."""
    resolved, reason = context_guard_plugin.precheck_context_guard_plugin()
    assert reason is None
    assert resolved == context_guard_plugin.PLUGIN_ASSET_PATH.resolve()

    patch, reason = context_guard_plugin.create_context_guard_patch()
    assert reason is None and patch is not None
    try:
        content = patch.read_text(encoding="utf-8")
        assert "id: atoms-context-guard" in content
        assert context_guard_plugin.PLUGIN_ASSET_PATH.resolve().as_uri() in content
        assert stat.S_IMODE(patch.stat().st_mode) == 0o444
        assert stat.S_IMODE(patch.parent.stat().st_mode) == 0o755
        assert context_guard_plugin.validate_context_guard_patch(patch)
        resolution = context_guard_plugin.resolve_context_guard_patch(patch)
        assert resolution == (patch, False)
    finally:
        context_guard_plugin.cleanup_context_guard_patch(patch)
    assert not patch.parent.exists()

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    inside = workspace / "plugin.mjs"
    inside.write_bytes(context_guard_plugin.PLUGIN_ASSET_PATH.read_bytes() + b"x")
    assert context_guard_plugin.precheck_context_guard_plugin(inside)[1] == (
        "hash_mismatch"
    )
    # A valid asset inside the workspace is still rejected by the workspace check.
    copy_in_workspace = workspace / "assets"
    copy_in_workspace.mkdir()
    inside_asset = copy_in_workspace / "plugin.mjs"
    inside_asset.write_bytes(context_guard_plugin.PLUGIN_ASSET_PATH.read_bytes())
    inside_asset.chmod(0o444)
    assert (
        context_guard_plugin.precheck_context_guard_plugin(
            inside_asset,
            workspace_path=workspace,
        )[1]
        == "inside_workspace"
    )

    insecure = tmp_path / "insecure.mjs"
    insecure.write_bytes(context_guard_plugin.PLUGIN_ASSET_PATH.read_bytes())
    insecure.chmod(0o666)
    assert context_guard_plugin.precheck_context_guard_plugin(insecure)[1] == (
        "insecure_permissions"
    )
    missing = tmp_path / "missing.mjs"
    assert context_guard_plugin.precheck_context_guard_plugin(missing)[1] == "missing"
    symlink = tmp_path / "link.mjs"
    symlink.symlink_to(context_guard_plugin.PLUGIN_ASSET_PATH)
    assert context_guard_plugin.precheck_context_guard_plugin(symlink)[1] == (
        "not_regular_file"
    )
    monkeypatch.setattr(
        context_guard_plugin,
        "_installed_sdk_version",
        lambda: "9.9.9",
    )
    assert context_guard_plugin.precheck_context_guard_plugin()[1] == (
        "unsupported_sdk"
    )
    assert context_guard_plugin.resolve_context_guard_patch(None) is None


def test_context_guard_asset_is_packaged_read_only_and_independent() -> None:
    """Dockerfile chmods the new asset 0444 and the plugin is its own asset."""
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text(
        encoding="utf-8"
    )
    assert "/app/src/atoms_backend/worker/assets/context_guard/plugin.mjs" in dockerfile
    assert "chmod 0444" in dockerfile
    source = context_guard_plugin.PLUGIN_ASSET_PATH.read_text(encoding="utf-8")
    for required in (
        "atoms-context-guard",
        "tools/post-execute",
        "tools.guard",
        ".dsh-home",
        "node_modules",
        "scope glob to app/",
        "Output capped by context guard",
    ):
        assert required in source
    assert context_guard_plugin.PLUGIN_ASSET_PATH not in {
        Path(__file__).resolve().parents[1]
        / "atoms_backend"
        / "worker"
        / "assets"
        / "planning_guard"
        / "plugin.mjs",
    }


def test_context_guard_prompt_guidance_in_planning_and_execution() -> None:
    """Both prompts carry listing hygiene; execution also carries write hygiene."""
    planning = build_harness_prompt("Build a tea shop", turn_kind="planning")
    execution = build_harness_prompt("Build a tea shop", turn_kind="execution")
    for prompt in (planning, execution):
        for expected in (
            "Scope `glob`, `grep`, and `read` to `app/` or specific source paths",
            "avoid `glob *` or `**/*` from the workspace root",
            "never list, search, or read `.dsh-home`, `node_modules`, `.git`, `logs`",
            "build/dist/cache directories",
            "package caches/store directories",
            "Tool results exclude internal/cache paths",
            "cap large listings with a concise truncation summary",
        ):
            assert expected in prompt
        # Existing #57/#53/#62/#91/#93 guidance remains intact.
        assert "MUST call the `report_progress` tool once" in prompt
        assert "src/lib/atomsData.js" in prompt
        assert "Atoms" not in prompt
    for expected in (
        "Prefer the shell (`bash`) and `pnpm build`/test commands when available",
        "Write files incrementally and modularly",
        "avoid giant whole-file payloads in one `write`, `edit`, or `apply_patch`",
        "If the shell is unavailable or fails, avoid massive inline edits",
        "make smaller incremental changes and report what still needs to be done",
    ):
        assert expected in execution
    assert "Write files incrementally and modularly" not in planning
    assert "MUST call `propose_plan`" in planning
    assert "MUST call `propose_plan`" not in execution
    assert "This planning turn is READ-ONLY." in planning
    assert "Work only inside the `app/` directory" in execution


def test_harness_hygiene_settings_defaults_and_env_override(
    monkeypatch: MonkeyPatch,
) -> None:
    """Durable-state and tmp bounds have safe defaults and env overrides."""
    defaults = Settings()
    assert defaults.harness_durable_state_max_bytes == 1_048_576
    assert defaults.harness_tmp_max_bytes == 8_388_608
    monkeypatch.setenv("ATOMS_BACKEND_HARNESS_DURABLE_STATE_MAX_BYTES", "2048")
    monkeypatch.setenv("ATOMS_BACKEND_HARNESS_TMP_MAX_BYTES", "4096")
    overridden = Settings()
    assert overridden.harness_durable_state_max_bytes == 2048
    assert overridden.harness_tmp_max_bytes == 4096


def _seed_runtime_files(workspace: Path) -> tuple[Path, Path]:
    """Create durable sessions and workspace source files for hygiene tests."""
    app_file = workspace / "app" / "src" / "App.jsx"
    app_file.parent.mkdir(parents=True, exist_ok=True)
    app_file.write_text("export default function App() { return null }\n")
    req = workspace / "requirements.md"
    req.write_text("Build a tea shop\n", encoding="utf-8")
    dsh_home = workspace / ".dsh-home"
    for path in (dsh_home, dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(mode=0o700, exist_ok=True)
    session_dir = dsh_home / "sessions" / "project" / "session-1"
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "session.v4.jsonl.zstd").write_bytes(b"x" * 1200)
    subagent_dir = dsh_home / "sessions" / "project" / "child-1"
    subagent_dir.mkdir(parents=True, exist_ok=True)
    (subagent_dir / "session.v4.jsonl.zstd").write_bytes(b"y" * 900)
    (dsh_home / ".atoms-session").write_text(
        "11111111-1111-4111-8111-111111111111",
        encoding="utf-8",
    )
    return dsh_home, app_file


def test_cleanup_harness_tmp_removes_spills_bounds_and_never_follows_symlinks(
    tmp_path: Path,
) -> None:
    """Spills are removed, tmp is bounded, and durable/workspace files survive."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    dsh_home, app_file = _seed_runtime_files(workspace)
    tmp_dir = dsh_home / "tmp"
    spill_dir = tmp_dir / "dsh-spill-abc123"
    spill_dir.mkdir()
    (spill_dir / "glob-results.txt").write_text("leaked listing\n", encoding="utf-8")
    (tmp_dir / "dsh-spill-file").write_text("spill file\n", encoding="utf-8")
    # A tmp symlink must be replaced without deleting the outside target.
    outside = tmp_path / "outside"
    outside.mkdir()
    kept_outside = outside / "keep.txt"
    kept_outside.write_text("keep", encoding="utf-8")
    (tmp_dir / "link-to-outside").symlink_to(kept_outside)
    report = context_guard.cleanup_harness_tmp(dsh_home, max_bytes=1024)
    assert report.spill_entries_removed == 2
    assert not spill_dir.exists()
    assert not (tmp_dir / "dsh-spill-file").exists()
    assert kept_outside.read_text(encoding="utf-8") == "keep"
    assert (dsh_home / "sessions" / "project" / "session-1").is_dir()
    assert app_file.is_file()
    assert stat.S_IMODE(tmp_dir.stat().st_mode) == 0o700

    # Non-spill tmp entries are bounded by removing oldest entries only.
    old = tmp_dir / "old.bin"
    new = tmp_dir / "new.bin"
    old.write_bytes(b"a" * 100)
    new.write_bytes(b"b" * 100)
    os.utime(old, (1, 1))
    os.utime(new, (2, 2))
    bounded = context_guard.cleanup_harness_tmp(dsh_home, max_bytes=120)
    assert bounded.entries_removed >= 1
    assert bounded.remaining_bytes <= 120
    assert not old.exists()
    assert new.exists()

    # If tmp itself is a symlink, replace it with a real 0700 directory.
    target = tmp_path / "target-dir"
    target.mkdir()
    marker = target / "do-not-delete.txt"
    marker.write_text("safe", encoding="utf-8")
    shutil.rmtree(tmp_dir)
    tmp_dir.symlink_to(target)
    recreated = context_guard.cleanup_harness_tmp(dsh_home, max_bytes=1024)
    assert recreated.tmp_recreated is True
    assert not tmp_dir.is_symlink()
    assert tmp_dir.is_dir()
    assert stat.S_IMODE(tmp_dir.stat().st_mode) == 0o700
    assert marker.read_text(encoding="utf-8") == "safe"


def test_soft_reset_durable_state_bounds_transcript_and_subagent_files(
    tmp_path: Path,
    caplog: LogCaptureFixture,
    monkeypatch: MonkeyPatch,
) -> None:
    """Oversized transcript/subagent state is removed; under-bound resumes stay."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    dsh_home, app_file = _seed_runtime_files(workspace)
    cached = dsh_home / "storages" / "session_projcache" / "sessions"
    cached.mkdir(parents=True)
    (cached / "session-1.json").write_text('{"secret":"transcript-secret"}')
    secret_marker = "transcript-secret-value"  # noqa: S105

    scan = context_guard.scan_durable_harness_state(dsh_home)
    assert scan.file_count >= 3
    assert scan.total_bytes >= 2100 + len('{"secret":"transcript-secret"}')

    under = context_guard.maybe_soft_reset_harness_state(
        dsh_home,
        max_bytes=10_000,
        session_id="11111111-1111-4111-8111-111111111111",
        turn_id="22222222-2222-4222-8222-222222222222",
        log=logging.getLogger("test.context.guard"),
    )
    assert under.reset is False
    assert under.durable_bytes == scan.total_bytes
    assert (
        dsh_home / "sessions" / "project" / "child-1" / "session.v4.jsonl.zstd"
    ).exists()
    assert (dsh_home / ".atoms-session").exists()

    caplog.set_level(logging.WARNING, logger="test.context.guard")
    (
        dsh_home / "sessions" / "project" / "session-1" / "session.v4.jsonl.zstd"
    ).write_text(
        secret_marker * 100,
        encoding="utf-8",
    )
    reset = context_guard.maybe_soft_reset_harness_state(
        dsh_home,
        max_bytes=2000,
        session_id="11111111-1111-4111-8111-111111111111",
        turn_id="22222222-2222-4222-8222-222222222222",
        log=logging.getLogger("test.context.guard"),
    )
    assert reset.reset is True
    assert reset.threshold_bytes == 2000
    assert reset.durable_bytes > 2000
    assert reset.files_removed >= 2
    assert not (dsh_home / "sessions" / "project" / "session-1").exists()
    assert not (dsh_home / "sessions" / "project" / "child-1").exists()
    assert not (dsh_home / "storages" / "session_projcache" / "sessions").exists()
    assert not (dsh_home / ".atoms-session").exists()
    assert list((dsh_home / "sessions").iterdir()) == []
    assert app_file.read_text(encoding="utf-8").startswith("export default")
    assert (workspace / "requirements.md").read_text(encoding="utf-8") == (
        "Build a tea shop\n"
    )
    # tmp and non-durable files are not touched by the durable soft reset.
    assert (dsh_home / "tmp").is_dir()
    assert (dsh_home / ".cache").is_dir()

    messages = "\n".join(record.getMessage() for record in caplog.records)
    assert "event=harness_state_soft_reset" in messages
    assert "durable_bytes=" in messages
    assert "threshold_bytes=2000" in messages
    assert "11111111-1111-4111-8111-111111111111" in messages
    assert "22222222-2222-4222-8222-222222222222" in messages
    assert secret_marker not in messages

    # Explicit override also works without relying on global settings.
    monkeypatch.setattr(settings, "harness_durable_state_max_bytes", 1)
    _seed_runtime_files(workspace)
    default_override = context_guard.maybe_soft_reset_harness_state(dsh_home)
    assert default_override.reset is True
    assert default_override.threshold_bytes == 1


def test_cleanup_session_and_sweep_stale_spills_preserve_other_state(
    tmp_path: Path,
) -> None:
    """Session cleanup/sweep removes only tmp spills, never durable or app files."""
    service = WorkspaceService(
        data_dir=tmp_path / "data",
        template_dir=DEFAULT_TEMPLATE_DIR,
    )
    first = uuid.uuid4()
    second = uuid.uuid4()
    first_ws = service.create_session_workspace(first)
    second_ws = service.create_session_workspace(second)
    for workspace in (first_ws, second_ws):
        dsh_home = workspace / ".dsh-home"
        (dsh_home / "tmp" / "dsh-spill-one").mkdir(parents=True)
        (dsh_home / "tmp" / "dsh-spill-one" / "out.txt").write_text("spill")
        (dsh_home / "sessions" / "p" / "s").mkdir(parents=True)
        (dsh_home / "sessions" / "p" / "s" / "session.v4.jsonl.zstd").write_text(
            "durable",
        )
    report = context_guard.cleanup_session_harness_tmp(service, str(first))
    assert report.spill_entries_removed == 1
    assert not (first_ws / ".dsh-home" / "tmp" / "dsh-spill-one").exists()
    assert (first_ws / ".dsh-home" / "sessions" / "p" / "s").is_dir()
    assert (second_ws / ".dsh-home" / "tmp" / "dsh-spill-one").exists()
    assert (first_ws / "app" / "src").is_dir()

    removed = context_guard.sweep_stale_harness_tmp(service)
    assert removed == 1
    assert not (second_ws / ".dsh-home" / "tmp" / "dsh-spill-one").exists()
    assert (second_ws / ".dsh-home" / "sessions" / "p" / "s").is_dir()
    # A malformed session id is a safe no-op.
    assert context_guard.cleanup_session_harness_tmp(service, "not-a-uuid") == (
        context_guard.TmpCleanupReport()
    )


def test_prepare_execution_turn_state_resets_bounds_and_preserves_workspace(
    tmp_path: Path,
    caplog: LogCaptureFixture,
) -> None:
    """Pre-turn state helper cleans spills, resets oversized state, keeps files."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    dsh_home, app_file = _seed_runtime_files(workspace)
    spill = dsh_home / "tmp" / "dsh-spill-preturn"
    spill.mkdir()
    (spill / "old.txt").write_text("spill")
    caplog.set_level(logging.WARNING, logger="atoms_backend.worker.context_guard")
    report = context_guard.prepare_execution_turn_state(
        workspace,
        session_id="11111111-1111-4111-8111-111111111111",
        turn_id="22222222-2222-4222-8222-222222222222",
        max_durable_state_bytes=1000,
        max_tmp_bytes=1024,
    )
    assert report.tmp.spill_entries_removed == 1
    assert report.reset.reset is True
    assert not spill.exists()
    assert not (dsh_home / "sessions" / "project").exists()
    assert app_file.is_file()
    assert "event=harness_state_soft_reset" in caplog.text
    assert "11111111-1111-4111-8111-111111111111" in caplog.text


def test_dsh_home_ownership_helpers_noop_for_unmanaged_paths(tmp_path: Path) -> None:
    """Ownership helpers tolerate missing/non-directory/symlink homes safely."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    assert reclaim_dsh_home_for_supervisor(workspace) is None
    handoff_dsh_home_to_session(workspace, None)
    external = tmp_path / "external"
    external.mkdir()
    (workspace / ".dsh-home").symlink_to(external)
    assert reclaim_dsh_home_for_supervisor(workspace) is None
    handoff_dsh_home_to_session(
        workspace,
        DshHomeOwnership(workspace_uid=1, workspace_gid=1, workspace_mode=0o700),
    )


def test_child_config_parses_context_guard_and_bounds() -> None:
    """Child start config accepts context guard patch and context bounds."""
    payload = {
        "type": "start",
        "session_id": "11111111-1111-4111-8111-111111111111",
        "turn_id": "22222222-2222-4222-8222-222222222222",
        "prompt": "hello",
        "model": "deepseek-flash",
        "workspace_path": "/tmp/ws",  # noqa: S108
        "gateway_base_url": "http://api:8000/internal/llm/v1",
        "gateway_token": "worker-token",
        "context_guard_patch_path": "/tmp/context.yml",  # noqa: S108
        "harness_durable_state_max_bytes": 2048,
        "harness_tmp_max_bytes": 4096,
    }
    config = harness_child.parse_child_config(payload)
    assert config is not None
    assert config.context_guard_patch_path == Path("/tmp/context.yml")  # noqa: S108
    assert config.turn_id == "22222222-2222-4222-8222-222222222222"
    assert config.harness_durable_state_max_bytes == 2048
    assert config.harness_tmp_max_bytes == 4096
    for bad in (0, -1, True, "2048"):
        invalid = dict(payload)
        invalid["harness_durable_state_max_bytes"] = bad
        parsed = harness_child.parse_child_config(invalid)
        assert parsed is not None
        assert parsed.harness_durable_state_max_bytes is None


def test_context_guard_patch_combos_drop_guard_first_and_keep_planning_guard(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Context guard startup failure retries without it, never dropping guard."""
    plan = tmp_path / "plan.yml"
    progress = tmp_path / "progress.yml"
    context_patch = tmp_path / "context.yml"
    for path in (plan, progress, context_patch):
        path.write_text("[]\n")
    assert harness_child._optional_patch_combos(  # noqa: SLF001
        plan,
        progress,
        context_patch,
    ) == [
        (context_patch, plan, progress),
        (plan, progress),
        (plan,),
        (progress,),
        (),
    ]
    assert harness_child._optional_patch_combos(plan, progress) == [  # noqa: SLF001
        (plan, progress),
        (plan,),
        (progress,),
        (),
    ]


def test_child_planning_attempts_drop_context_guard_before_planning_guard(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Planning retries drop context/optional plugins but keep the guard."""
    from atoms_backend.worker import plan_plugin, planning_guard, progress_plugin
    from atoms_backend.worker.harness_child import (
        ChildConfig,
        _HarnessCloser,
        parse_child_config,
    )

    guard_patch, guard_reason = planning_guard.create_planning_guard_patch()
    assert guard_reason is None and guard_patch is not None
    plan_patch, _ = plan_plugin.create_plan_patch()
    progress_patch, _ = progress_plugin.create_progress_patch()
    context_patch, _ = context_guard_plugin.create_context_guard_patch()
    assert plan_patch and progress_patch and context_patch
    attempts: list[tuple[Path | None, tuple[Path, ...], bool]] = []

    def failing_start(
        config: ChildConfig,
        dsh_home: Path,
        workspace: Path,
        patch_path: Path | None,
        closer: _HarnessCloser,
        *,
        extra_patch_paths: tuple[Path, ...] = (),
        verify_guard: bool = False,
        guard_nonce: str | None = None,
    ) -> object:
        attempts.append((patch_path, extra_patch_paths, verify_guard))
        raise RuntimeError("optional startup failed")

    monkeypatch.setattr(harness_child, "_start_harness", failing_start)
    workspace = tmp_path / "workspace"
    dsh_home = workspace / ".dsh-home"
    dsh_home.mkdir(parents=True)
    config = parse_child_config(
        {
            "type": "start",
            "session_id": "11111111-1111-4111-8111-111111111111",
            "prompt": "plan it",
            "model": "model",
            "workspace_path": str(workspace),
            "gateway_base_url": "http://127.0.0.1:9",
            "gateway_token": "token",
            "turn_kind": "planning",
        },
    )
    assert config is not None
    try:
        final = harness_child._run_harness_attempts(  # noqa: SLF001
            config=config,
            dsh_home=dsh_home,
            workspace=workspace,
            closer=_HarnessCloser(),
            cancel_event=threading.Event(),
            done_event=threading.Event(),
            on_notification=lambda _n: None,
            secrets=(),
            patch_path=progress_patch,
            owns_patch=False,
            plan_patch_path=plan_patch,
            context_guard_patch_path=context_patch,
            guard_patch_path=guard_patch,
            guard_nonce="nonce",
        )
        assert final["code"] == "planning_guard_unavailable"
        assert attempts
        assert all(item[0] == guard_patch and item[2] is True for item in attempts)
        assert attempts[0][1] == (
            context_patch,
            plan_patch,
            progress_patch,
        )
        # The first retry drops only the context guard and keeps plan/progress.
        assert attempts[1][1] == (plan_patch, progress_patch)
        assert attempts[-1][1] == ()
    finally:
        planning_guard.cleanup_planning_guard_patch(guard_patch)
        plan_plugin.cleanup_plan_patch(plan_patch)
        progress_plugin.cleanup_progress_patch(progress_patch)
        context_guard_plugin.cleanup_context_guard_patch(context_patch)


def test_cleanup_session_tmp_ignores_workspace_outside_session(tmp_path: Path) -> None:
    """A cleanup path pointing at an escaping session id deletes nothing."""
    service = WorkspaceService(
        data_dir=tmp_path / "data",
        template_dir=DEFAULT_TEMPLATE_DIR,
    )
    outside = tmp_path / "outside-spill"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    assert context_guard.cleanup_session_harness_tmp(service, "../outside-spill") == (
        context_guard.TmpCleanupReport()
    )
    assert marker.exists()


async def test_soft_reset_preserves_database_session_message_turn_history(
    tmp_path: Path,
    dbsession: Any,
) -> None:
    """Oversized-state soft reset never touches DB sessions/messages/turns."""
    from sqlalchemy import select

    from atoms_backend.db.models.session_model import (
        Message,
        MessageRole,
        SessionStatus,
        Turn,
        TurnKind,
        TurnStatus,
    )
    from atoms_backend.db.models.session_model import Session as SessionRow
    from tests.auth_helpers import current_test_account

    session_id = uuid.uuid4()
    turn_id = uuid.uuid4()
    message_id = uuid.uuid4()
    dbsession.add(
        SessionRow(
            id=session_id,
            owner_id=current_test_account().id,
            title="Keep DB history",
            status=SessionStatus.IDLE,
        ),
    )
    await dbsession.flush()
    dbsession.add(
        Message(
            id=message_id,
            session_id=session_id,
            role=MessageRole.USER,
            content="keep this persisted user message",
            turn_id=turn_id,
        ),
    )
    dbsession.add(
        Turn(
            turn_id=turn_id,
            session_id=session_id,
            kind=TurnKind.EXECUTION,
            status=TurnStatus.COMPLETED,
            requirement_history=["keep this persisted requirement"],
        ),
    )
    await dbsession.flush()

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    dsh_home, app_file = _seed_runtime_files(workspace)
    (
        dsh_home / "sessions" / "project" / "session-1" / "session.v4.jsonl.zstd"
    ).write_text(
        "OLD_TRANSCRIPT" + ("x" * 2000),
        encoding="utf-8",
    )
    report = context_guard.prepare_execution_turn_state(
        workspace,
        session_id=str(session_id),
        turn_id=str(turn_id),
        max_durable_state_bytes=1000,
        max_tmp_bytes=1024,
    )
    assert report.reset.reset is True
    assert not (dsh_home / "sessions" / "project").exists()
    assert app_file.is_file()

    session_row = await dbsession.get(SessionRow, session_id)
    message_row = await dbsession.get(Message, message_id)
    turn_row = await dbsession.get(Turn, turn_id)
    assert session_row is not None and session_row.title == "Keep DB history"
    assert message_row is not None
    assert message_row.content == "keep this persisted user message"
    assert turn_row is not None
    assert turn_row.status is TurnStatus.COMPLETED
    assert turn_row.requirement_history == ["keep this persisted requirement"]
    rows = (
        (
            await dbsession.execute(
                select(Message.id).where(Message.session_id == session_id),
            )
        )
        .scalars()
        .all()
    )
    assert rows == [message_id]


def test_durable_state_ignores_symlinked_components_and_preserves_outside(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """Symlinked sessions/storages/session_projcache never count or delete outside."""
    log = logging.getLogger("test.context.guard.symlink")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    dsh_home = workspace / ".dsh-home"
    for path in (dsh_home, dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(parents=True, exist_ok=True)
    session_file = (
        dsh_home / "sessions" / "project" / "session-1" / "session.v4.jsonl.zstd"
    )
    session_file.parent.mkdir(parents=True)
    session_file.write_text("S" * 2000, encoding="utf-8")
    (workspace / "app").mkdir()
    (workspace / "app" / "keep.txt").write_text("keep", encoding="utf-8")

    external = tmp_path / "external"
    external_cache = external / "session_projcache"
    external_cache.mkdir(parents=True)
    victim = external_cache / "victim.json"
    victim.write_text("V" * 2014, encoding="utf-8")
    (dsh_home / "storages").symlink_to(external)

    scan = context_guard.scan_durable_harness_state(dsh_home)
    assert scan.total_bytes == 2000
    assert scan.file_count == 1
    reset = context_guard.maybe_soft_reset_harness_state(
        dsh_home,
        max_bytes=100,
        session_id="11111111-1111-4111-8111-111111111111",
        turn_id="22222222-2222-4222-8222-222222222222",
        log=log,
    )
    assert reset.reset is True
    assert reset.durable_bytes == 2000
    assert not session_file.exists()
    assert victim.read_text(encoding="utf-8") == "V" * 2014
    assert (dsh_home / "storages").is_symlink()
    assert (workspace / "app" / "keep.txt").read_text(encoding="utf-8") == "keep"

    # A symlinked sessions root is ignored (never counted/deleted through).
    workspace_two = tmp_path / "workspace-two"
    workspace_two.mkdir()
    dsh_two = workspace_two / ".dsh-home"
    for path in (dsh_two, dsh_two / "tmp", dsh_two / ".cache"):
        path.mkdir(parents=True, exist_ok=True)
    external_sessions = tmp_path / "external-sessions"
    external_sessions.mkdir()
    victim_session = external_sessions / "victim.jsonl.zstd"
    victim_session.write_text("W" * 1500, encoding="utf-8")
    (dsh_two / "sessions").symlink_to(external_sessions)
    scan_two = context_guard.scan_durable_harness_state(dsh_two)
    assert scan_two.total_bytes == 0
    reset_two = context_guard.maybe_soft_reset_harness_state(
        dsh_two,
        max_bytes=1,
        log=log,
    )
    assert reset_two.reset is False
    assert victim_session.read_text(encoding="utf-8") == "W" * 1500
    assert (dsh_two / "sessions").is_symlink()

    # A symlinked session_projcache inside a real storages tree is ignored.
    workspace_three = tmp_path / "workspace-three"
    workspace_three.mkdir()
    dsh_three = workspace_three / ".dsh-home"
    for path in (dsh_three, dsh_three / "tmp", dsh_three / ".cache"):
        path.mkdir(parents=True, exist_ok=True)
    sess_three = dsh_three / "sessions" / "p" / "s"
    sess_three.mkdir(parents=True)
    (sess_three / "session.v4.jsonl.zstd").write_text("X" * 1800, encoding="utf-8")
    storages_three = dsh_three / "storages"
    storages_three.mkdir()
    external_proj = tmp_path / "external-proj"
    external_proj.mkdir()
    victim_proj = external_proj / "victim.json"
    victim_proj.write_text("Y" * 1200, encoding="utf-8")
    (storages_three / "session_projcache").symlink_to(external_proj)
    scan_three = context_guard.scan_durable_harness_state(dsh_three)
    assert scan_three.total_bytes == 1800
    reset_three = context_guard.maybe_soft_reset_harness_state(
        dsh_three,
        max_bytes=100,
        log=log,
    )
    assert reset_three.reset is True
    assert not sess_three.exists()
    assert victim_proj.read_text(encoding="utf-8") == "Y" * 1200
    assert (storages_three / "session_projcache").is_symlink()


def test_no_traversal_workspace_000_cleanup_reset_and_sweeps_restore_mode(  # noqa: PLR0915
    tmp_path: Path,
    caplog: LogCaptureFixture,
) -> None:
    """Mode-000 workspace: pre-turn reset, session cleanup, and sweep still work."""
    service = WorkspaceService(
        data_dir=tmp_path / "data",
        template_dir=DEFAULT_TEMPLATE_DIR,
    )
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = workspace / ".dsh-home"
    for path in (dsh_home, dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(parents=True, exist_ok=True)
    spill = dsh_home / "tmp" / "dsh-spill-stale"
    spill.mkdir()
    (spill / "out.txt").write_text("spill", encoding="utf-8")
    session = dsh_home / "sessions" / "project" / "session-1"
    session.mkdir(parents=True)
    (session / "session.v4.jsonl.zstd").write_text("D" * 3000, encoding="utf-8")
    app_file = workspace / "app" / "src" / "App.jsx"
    app_original = app_file.read_text(encoding="utf-8")
    caplog.set_level(logging.WARNING, logger="atoms_backend.worker.context_guard")
    workspace.chmod(0o000)
    try:
        report = context_guard.prepare_execution_turn_state(
            workspace,
            session_id=str(session_id),
            turn_id="22222222-2222-4222-8222-222222222222",
            max_durable_state_bytes=1000,
            max_tmp_bytes=1024,
        )
        assert stat.S_IMODE(workspace.stat().st_mode) == 0o000
    finally:
        workspace.chmod(0o700)
    assert report.tmp.spill_entries_removed == 1
    assert report.reset.reset is True
    assert not spill.exists()
    assert not session.exists()
    assert app_file.read_text(encoding="utf-8") == app_original
    assert "event=harness_state_soft_reset" in caplog.text

    spill_two = dsh_home / "tmp" / "dsh-spill-cleanup"
    spill_two.mkdir()
    (spill_two / "out.txt").write_text("spill", encoding="utf-8")
    workspace.chmod(0o000)
    try:
        cleanup_report = context_guard.cleanup_session_harness_tmp(
            service,
            str(session_id),
            max_bytes=1024,
        )
        assert stat.S_IMODE(workspace.stat().st_mode) == 0o000
    finally:
        workspace.chmod(0o700)
    assert cleanup_report.spill_entries_removed == 1
    assert not spill_two.exists()

    second = uuid.uuid4()
    second_ws = service.create_session_workspace(second)
    second_spill = second_ws / ".dsh-home" / "tmp" / "dsh-spill-sweep"
    second_spill.mkdir(parents=True)
    (second_spill / "out.txt").write_text("spill", encoding="utf-8")
    second_durable = second_ws / ".dsh-home" / "sessions" / "p" / "s"
    second_durable.mkdir(parents=True)
    (second_durable / "session.v4.jsonl.zstd").write_text("durable", encoding="utf-8")
    workspace.chmod(0o000)
    second_ws.chmod(0o000)
    try:
        removed = context_guard.sweep_stale_harness_tmp(service)
        assert stat.S_IMODE(workspace.stat().st_mode) == 0o000
        assert stat.S_IMODE(second_ws.stat().st_mode) == 0o000
    finally:
        workspace.chmod(0o700)
        second_ws.chmod(0o700)
    assert removed == 1
    assert not second_spill.exists()
    assert (second_durable / "session.v4.jsonl.zstd").read_text(
        encoding="utf-8",
    ) == "durable"
    assert second_ws.joinpath("app").is_dir()


def test_privileged_root_branch_reclaims_workspace_before_dsh_home_maintenance(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    caplog: LogCaptureFixture,
) -> None:
    """Root branch (no CAP_DAC_OVERRIDE) reclaims workspace then .dsh-home."""
    from atoms_backend.worker import isolation as isolation_module

    service = WorkspaceService(
        data_dir=tmp_path / "data",
        template_dir=DEFAULT_TEMPLATE_DIR,
    )
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = workspace / ".dsh-home"
    for path in (dsh_home, dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(parents=True, exist_ok=True)
    spill = dsh_home / "tmp" / "dsh-spill-root"
    spill.mkdir()
    (spill / "out.txt").write_text("spill", encoding="utf-8")
    session = dsh_home / "sessions" / "project" / "session-1"
    session.mkdir(parents=True)
    (session / "session.v4.jsonl.zstd").write_text("R" * 3000, encoding="utf-8")
    app_file = workspace / "app" / "src" / "App.jsx"
    app_original = app_file.read_text(encoding="utf-8")
    original_uid = os.geteuid()
    original_gid = os.getegid()
    chown_calls: list[tuple[str, int, int, bool]] = []

    def fake_chown(
        path: Any,
        uid: int,
        gid: int,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        chown_calls.append((str(path), uid, gid, follow_symlinks))

    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(isolation_module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation_module.os, "getegid", lambda: 0)
    monkeypatch.setattr(isolation_module, "UID_RANGE_START", 0)
    monkeypatch.setattr(isolation_module, "UID_RANGE_END", 1_000_000)
    monkeypatch.setattr(isolation_module.os, "chown", fake_chown)
    caplog.set_level(logging.WARNING, logger="atoms_backend.worker.context_guard")
    workspace.chmod(0o000)
    try:
        report = context_guard.prepare_execution_turn_state(
            workspace,
            session_id=str(session_id),
            turn_id="22222222-2222-4222-8222-222222222222",
            max_durable_state_bytes=1000,
            max_tmp_bytes=1024,
        )
        assert stat.S_IMODE(workspace.stat().st_mode) == 0o000
    finally:
        workspace.chmod(0o700)
    assert report.tmp.spill_entries_removed == 1
    assert report.reset.reset is True
    assert not spill.exists()
    assert not session.exists()
    assert app_file.read_text(encoding="utf-8") == app_original
    assert "event=harness_state_soft_reset" in caplog.text
    assert chown_calls
    # Workspace root is reclaimed first so .dsh-home can be reached without DAC.
    assert chown_calls[0] == (str(workspace), 0, 0, False)
    dsh_chown_index = next(
        index for index, call in enumerate(chown_calls) if call[0] == str(dsh_home)
    )
    assert 0 < dsh_chown_index < len(chown_calls) - 1
    # Workspace root ownership is restored last.
    assert chown_calls[-1] == (str(workspace), original_uid, original_gid, False)

    # Sweeps also reclaim a mode-000 session workspace and clean its spills.
    second = uuid.uuid4()
    second_ws = service.create_session_workspace(second)
    second_spill = second_ws / ".dsh-home" / "tmp" / "dsh-spill-sweep-root"
    second_spill.mkdir(parents=True)
    (second_spill / "out.txt").write_text("spill", encoding="utf-8")
    second_durable = second_ws / ".dsh-home" / "sessions" / "p" / "s"
    second_durable.mkdir(parents=True)
    (second_durable / "session.v4.jsonl.zstd").write_text("durable", encoding="utf-8")
    chown_calls.clear()
    second_ws.chmod(0o000)
    try:
        removed = context_guard.sweep_stale_harness_tmp(service)
        assert stat.S_IMODE(second_ws.stat().st_mode) == 0o000
    finally:
        second_ws.chmod(0o700)
    assert removed >= 1
    assert not second_spill.exists()
    assert (second_durable / "session.v4.jsonl.zstd").read_text(
        encoding="utf-8",
    ) == "durable"
    assert second_ws.joinpath("app").is_dir()
    assert chown_calls


def test_partial_dsh_home_reclaim_failure_restores_ownership_and_modes(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """A failure part-way through .dsh-home reclaim restores session ownership."""
    from atoms_backend.worker import isolation as isolation_module

    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    dsh_home = workspace / ".dsh-home"
    (dsh_home / "tmp").mkdir(parents=True)
    (dsh_home / "sessions" / "p" / "s").mkdir(parents=True)
    (dsh_home / "sessions" / "p" / "s" / "session.v4.jsonl.zstd").write_text(
        "durable",
        encoding="utf-8",
    )
    blocked = dsh_home / "blocked"
    blocked.mkdir()
    (blocked / "keep.txt").write_text("keep", encoding="utf-8")
    dsh_home.chmod(0o700)
    workspace.chmod(0o700)
    blocked.chmod(0o000)
    original_uid = os.geteuid()
    original_gid = os.getegid()
    all_paths = [workspace, *sorted(dsh_home.rglob("*"))]
    owners = dict.fromkeys(all_paths, (original_uid, original_gid))
    chown_calls: list[tuple[Path, int, int, bool]] = []

    def fake_chown(
        path: Any,
        uid: int,
        gid: int,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        target = Path(path)
        owners[target] = (uid, gid)
        chown_calls.append((target, uid, gid, follow_symlinks))

    def partial_reclaim(
        path: Path,
        uid: int,
        gid: int,
        changed_modes: dict[Path, int],
    ) -> None:
        fake_chown(path, uid, gid, follow_symlinks=False)
        fake_chown(dsh_home / "tmp", uid, gid, follow_symlinks=False)
        fake_chown(dsh_home / "sessions", uid, gid, follow_symlinks=False)
        fake_chown(blocked, uid, gid, follow_symlinks=False)
        del changed_modes
        raise PermissionError(13, "simulated partial reclaim failure", str(blocked))

    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(isolation_module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation_module.os, "getegid", lambda: 0)
    monkeypatch.setattr(isolation_module, "UID_RANGE_START", 0)
    monkeypatch.setattr(isolation_module, "UID_RANGE_END", 1_000_000)
    monkeypatch.setattr(isolation_module.os, "chown", fake_chown)
    monkeypatch.setattr(isolation_module, "_reclaim_dsh_directory", partial_reclaim)

    with pytest.raises(PermissionError):
        isolation_module.reclaim_dsh_home_for_supervisor(workspace)

    assert owners[workspace] == (original_uid, original_gid)
    for path in all_paths:
        assert owners[path] == (original_uid, original_gid), path
    assert stat.S_IMODE(workspace.stat().st_mode) == 0o700
    assert stat.S_IMODE(dsh_home.stat().st_mode) == 0o700
    assert stat.S_IMODE(blocked.stat().st_mode) == 0o000
    assert chown_calls[0][0] == workspace
    assert chown_calls[-1][0] == workspace
    assert chown_calls[-1][1] == original_uid


def test_partial_reclaim_restore_failure_still_restores_workspace(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Even a failing .dsh-home restore step cannot skip workspace ownership restore."""
    from atoms_backend.worker import isolation as isolation_module

    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    dsh_home = workspace / ".dsh-home"
    (dsh_home / "tmp").mkdir(parents=True)
    workspace.chmod(0o000)
    original_uid = os.geteuid()
    original_gid = os.getegid()
    owners = {workspace: (original_uid, original_gid)}

    def fake_chown(
        path: Any,
        uid: int,
        gid: int,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        owners[Path(path)] = (uid, gid)

    def partial_reclaim(
        path: Path,
        uid: int,
        gid: int,
        changed_modes: dict[Path, int],
    ) -> None:
        fake_chown(path, uid, gid, follow_symlinks=False)
        del changed_modes
        raise PermissionError(13, "simulated partial reclaim failure", str(path))

    def failing_restore(
        path: Path,
        target_uid: int,
        target_gid: int,
        changed_modes: dict[Path, int],
    ) -> None:
        del path, target_uid, target_gid, changed_modes
        raise OSError("simulated restore failure")

    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(isolation_module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation_module.os, "getegid", lambda: 0)
    monkeypatch.setattr(isolation_module, "UID_RANGE_START", 0)
    monkeypatch.setattr(isolation_module, "UID_RANGE_END", 1_000_000)
    monkeypatch.setattr(isolation_module.os, "chown", fake_chown)
    monkeypatch.setattr(isolation_module, "_reclaim_dsh_directory", partial_reclaim)
    monkeypatch.setattr(isolation_module, "_restore_dsh_tree", failing_restore)

    try:
        with pytest.raises(PermissionError):
            isolation_module.reclaim_dsh_home_for_supervisor(workspace)
        assert stat.S_IMODE(workspace.stat().st_mode) == 0o000
        assert owners[workspace] == (original_uid, original_gid)
    finally:
        workspace.chmod(0o700)


def test_nested_mode_000_dsh_dirs_reclaim_scan_and_soft_reset(  # noqa: PLR0915
    tmp_path: Path,
    caplog: LogCaptureFixture,
) -> None:
    """Nested mode-000 .dsh-home dirs don't hide oversized state or fail reset."""
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    dsh_home = workspace / ".dsh-home"
    for path in (dsh_home, dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    (dsh_home / "tmp").chmod(0o700)
    (dsh_home / ".cache").chmod(0o700)
    spill = dsh_home / "tmp" / "dsh-spill-nested"
    spill.mkdir()
    (spill / "out.txt").write_text("spill", encoding="utf-8")
    sessions = dsh_home / "sessions"
    session_file = sessions / "p" / "s1" / "session.v4.jsonl.zstd"
    session_file.parent.mkdir(parents=True)
    session_file.write_text("D" * 3000, encoding="utf-8")
    blocked = dsh_home / "blocked"
    blocked.mkdir()
    (blocked / "keep.txt").write_text("keep", encoding="utf-8")
    app_file = workspace / "app" / "src" / "App.jsx"
    app_file.parent.mkdir(parents=True)
    app_file.write_text("app source\n", encoding="utf-8")
    sessions.chmod(0o000)
    blocked.chmod(0o000)
    log = logging.getLogger("test.context.guard.nested")
    try:
        scan = context_guard.scan_durable_harness_state(dsh_home)
        assert scan.unreadable_directories >= 1
        assert scan.total_bytes == 0
        caplog.set_level(logging.WARNING, logger="atoms_backend.worker.context_guard")
        report = context_guard.prepare_execution_turn_state(
            workspace,
            session_id="11111111-1111-4111-8111-111111111111",
            turn_id="22222222-2222-4222-8222-222222222222",
            max_durable_state_bytes=100,
            max_tmp_bytes=1024,
            log=log,
        )
        assert report.tmp.spill_entries_removed == 1
        assert report.reset.reset is True
        assert report.reset.durable_bytes == 3000
        assert not spill.exists()
        assert stat.S_IMODE(sessions.stat().st_mode) == 0o000
        assert stat.S_IMODE(blocked.stat().st_mode) == 0o000
        assert "event=harness_state_soft_reset" in caplog.text
    finally:
        sessions.chmod(0o700)
        blocked.chmod(0o700)
    assert list(sessions.iterdir()) == []
    assert (blocked / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert app_file.read_text(encoding="utf-8") == "app source\n"

    # Direct scan/reset also surfaces unreadable directories instead of
    # silently returning zero and never triggering the bound.
    sessions.chmod(0o000)
    try:
        scan_two = context_guard.scan_durable_harness_state(dsh_home)
        assert scan_two.unreadable_directories >= 1
        caplog.clear()
        reset_two = context_guard.maybe_soft_reset_harness_state(
            dsh_home,
            max_bytes=100,
            session_id="11111111-1111-4111-8111-111111111111",
            turn_id="22222222-2222-4222-8222-222222222222",
            log=log,
        )
        assert reset_two.reset is True
        assert "event=harness_state_unreadable" in caplog.text
        assert "event=harness_state_soft_reset" in caplog.text
    finally:
        sessions.chmod(0o700)


def test_privileged_nested_mode_000_reclaim_restores_modes_and_resets(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    caplog: LogCaptureFixture,
) -> None:
    """Root-branch reclaim grants nested modes, resets, then restores them."""
    from atoms_backend.worker import isolation as isolation_module

    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    dsh_home = workspace / ".dsh-home"
    for path in (dsh_home, dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    (dsh_home / "tmp").chmod(0o700)
    (dsh_home / ".cache").chmod(0o700)
    spill = dsh_home / "tmp" / "dsh-spill-nested-root"
    spill.mkdir()
    (spill / "out.txt").write_text("spill", encoding="utf-8")
    sessions = dsh_home / "sessions"
    session_file = sessions / "p" / "s1" / "session.v4.jsonl.zstd"
    session_file.parent.mkdir(parents=True)
    session_file.write_text("R" * 3000, encoding="utf-8")
    blocked = dsh_home / "blocked"
    blocked.mkdir()
    (blocked / "keep.txt").write_text("keep", encoding="utf-8")
    sessions.chmod(0o000)
    blocked.chmod(0o000)
    original_uid = os.geteuid()
    original_gid = os.getegid()
    all_paths = [workspace, *sorted(dsh_home.rglob("*"))]
    owners = dict.fromkeys(all_paths, (original_uid, original_gid))
    chown_calls: list[tuple[Path, int, int, bool]] = []

    def fake_chown(
        path: Any,
        uid: int,
        gid: int,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        target = Path(path)
        owners[target] = (uid, gid)
        chown_calls.append((target, uid, gid, follow_symlinks))

    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(isolation_module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation_module.os, "getegid", lambda: 0)
    monkeypatch.setattr(isolation_module, "UID_RANGE_START", 0)
    monkeypatch.setattr(isolation_module, "UID_RANGE_END", 1_000_000)
    monkeypatch.setattr(isolation_module.os, "chown", fake_chown)
    caplog.set_level(logging.WARNING, logger="atoms_backend.worker.context_guard")
    try:
        report = context_guard.prepare_execution_turn_state(
            workspace,
            session_id="11111111-1111-4111-8111-111111111111",
            turn_id="22222222-2222-4222-8222-222222222222",
            max_durable_state_bytes=100,
            max_tmp_bytes=1024,
        )
    finally:
        sessions.chmod(0o700)
        blocked.chmod(0o700)
    assert report.tmp.spill_entries_removed == 1
    assert report.reset.reset is True
    assert report.reset.durable_bytes == 3000
    assert not spill.exists()
    assert list(sessions.iterdir()) == []
    assert (blocked / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert "event=harness_state_soft_reset" in caplog.text
    assert chown_calls
    # Fake ownership map is restored to the session owner for remaining paths.
    for path, owner in owners.items():
        if os.path.lexists(path):
            assert owner == (original_uid, original_gid), path
    assert chown_calls[0][0] == workspace
    assert chown_calls[-1][0] == workspace
    assert chown_calls[-1][1] == original_uid


def test_non_reclaimed_two_level_nested_mode_000_handoff_restores_bottom_up(  # noqa: PLR0915
    tmp_path: Path,
) -> None:
    """Dev/non-reclaimed handoff restores multi-level nested mode-000 dirs last."""
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    dsh_home = workspace / ".dsh-home"
    for path in (dsh_home, dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    (dsh_home / "tmp").chmod(0o700)
    (dsh_home / ".cache").chmod(0o700)
    blocked = dsh_home / "blocked"
    inner = blocked / "inner"
    inner.mkdir(parents=True)
    (inner / "keep.txt").write_text("keep", encoding="utf-8")
    inner.chmod(0o000)
    blocked.chmod(0o000)

    context_guard.prepare_execution_turn_state(
        workspace,
        session_id="11111111-1111-4111-8111-111111111111",
        turn_id="22222222-2222-4222-8222-222222222222",
        max_durable_state_bytes=100,
        max_tmp_bytes=1024,
    )
    assert stat.S_IMODE(dsh_home.stat().st_mode) == 0o700
    assert stat.S_IMODE(blocked.stat().st_mode) == 0o000
    blocked.chmod(0o700)
    try:
        assert stat.S_IMODE(inner.stat().st_mode) == 0o000
        inner.chmod(0o700)
        assert (inner / "keep.txt").read_text(encoding="utf-8") == "keep"
    finally:
        blocked.chmod(0o700)

    # Also restore nested modes when the .dsh-home root itself started at 000.
    workspace_two = tmp_path / "workspace-two"
    workspace_two.mkdir(mode=0o700)
    dsh_two = workspace_two / ".dsh-home"
    for path in (dsh_two, dsh_two / "tmp", dsh_two / ".cache"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    (dsh_two / "tmp").chmod(0o700)
    (dsh_two / ".cache").chmod(0o700)
    sessions = dsh_two / "sessions"
    session_file = sessions / "p" / "s" / "session.v4.jsonl.zstd"
    session_file.parent.mkdir(parents=True)
    session_file.write_text("small", encoding="utf-8")
    blocked_two = dsh_two / "blocked"
    inner_two = blocked_two / "inner"
    inner_two.mkdir(parents=True)
    (inner_two / "keep.txt").write_text("keep2", encoding="utf-8")
    inner_two.chmod(0o000)
    blocked_two.chmod(0o000)
    sessions.chmod(0o000)
    dsh_two.chmod(0o000)
    try:
        context_guard.prepare_execution_turn_state(
            workspace_two,
            session_id="11111111-1111-4111-8111-111111111111",
            turn_id="22222222-2222-4222-8222-222222222222",
            max_durable_state_bytes=100_000,
            max_tmp_bytes=1024,
        )
        assert stat.S_IMODE(dsh_two.stat().st_mode) == 0o000
    finally:
        dsh_two.chmod(0o700)
    assert stat.S_IMODE(sessions.stat().st_mode) == 0o000
    assert stat.S_IMODE(blocked_two.stat().st_mode) == 0o000
    blocked_two.chmod(0o700)
    try:
        assert stat.S_IMODE(inner_two.stat().st_mode) == 0o000
        inner_two.chmod(0o700)
        assert (inner_two / "keep.txt").read_text(encoding="utf-8") == "keep2"
    finally:
        blocked_two.chmod(0o700)
        sessions.chmod(0o700)


def test_non_reclaimed_handoff_restore_failure_logs_and_raises(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    caplog: LogCaptureFixture,
) -> None:
    """A non-reclaimed mode-restore failure warns safely and raises."""
    from atoms_backend.worker import isolation as isolation_module

    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    dsh_home = workspace / ".dsh-home"
    dsh_home.mkdir(mode=0o700)
    owner_uid = os.geteuid()
    owner_gid = os.getegid()
    ownership = DshHomeOwnership(
        workspace_uid=owner_uid,
        workspace_gid=owner_gid,
        workspace_mode=0o700,
        dsh_home_uid=owner_uid,
        dsh_home_gid=owner_gid,
        reclaimed_dsh_home=False,
        changed_modes=((dsh_home, 0o700),),
    )

    def failing_restore(
        path: Path,
        changed_modes: dict[Path, int],
        errors: list[OSError],
    ) -> None:
        del path, changed_modes
        errors.append(OSError("simulated mode restore failure"))

    monkeypatch.setattr(
        isolation_module,
        "_restore_dsh_modes_tree",
        failing_restore,
    )
    caplog.set_level(logging.WARNING, logger="atoms_backend.worker.isolation")
    with pytest.raises(WorkspaceError):
        handoff_dsh_home_to_session(workspace, ownership)
    assert "event=harness_home_handoff_failed" in caplog.text
    assert "simulated mode restore failure" not in caplog.text


def test_direct_durable_scan_reset_unreadable_dsh_root_and_storages(
    tmp_path: Path,
    caplog: LogCaptureFixture,
) -> None:
    """Direct scan/reset fail safe for unreadable .dsh-home root and storages."""
    log = logging.getLogger("test.context.guard.unreadable")
    caplog.set_level(logging.WARNING, logger="test.context.guard.unreadable")

    # (a) unreadable intermediate storages directory with projection cache.
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    dsh_home = workspace / ".dsh-home"
    for path in (dsh_home, dsh_home / "tmp", dsh_home / ".cache"):
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    (dsh_home / "tmp").chmod(0o700)
    (dsh_home / ".cache").chmod(0o700)
    storages = dsh_home / "storages"
    cache_file = storages / "session_projcache" / "sessions" / "cache.json"
    cache_file.parent.mkdir(parents=True)
    cache_file.write_text("C" * 3000, encoding="utf-8")
    storages.chmod(0o000)
    try:
        scan = context_guard.scan_durable_harness_state(dsh_home)
        assert scan.total_bytes == 0
        assert scan.unreadable_directories >= 1
        reset = context_guard.maybe_soft_reset_harness_state(
            dsh_home,
            max_bytes=100,
            session_id="11111111-1111-4111-8111-111111111111",
            turn_id="22222222-2222-4222-8222-222222222222",
            log=log,
        )
        assert reset.reset is True
        assert "event=harness_state_unreadable" in caplog.text
        assert "event=harness_state_soft_reset" in caplog.text
    finally:
        storages.chmod(0o700)
    assert cache_file.read_text(encoding="utf-8") == "C" * 3000

    # (b) unreadable .dsh-home root with sessions transcript inside.
    workspace_two = tmp_path / "workspace-two"
    workspace_two.mkdir(mode=0o700)
    dsh_two = workspace_two / ".dsh-home"
    sessions = dsh_two / "sessions"
    session_file = sessions / "p" / "s" / "session.v4.jsonl.zstd"
    session_file.parent.mkdir(parents=True)
    session_file.write_text("T" * 3000, encoding="utf-8")
    (dsh_two / "tmp").mkdir()
    (dsh_two / ".cache").mkdir()
    dsh_two.chmod(0o000)
    caplog.clear()
    try:
        scan_two = context_guard.scan_durable_harness_state(dsh_two)
        assert scan_two.total_bytes == 0
        assert scan_two.unreadable_directories >= 1
        reset_two = context_guard.maybe_soft_reset_harness_state(
            dsh_two,
            max_bytes=100,
            session_id="11111111-1111-4111-8111-111111111111",
            turn_id="22222222-2222-4222-8222-222222222222",
            log=log,
        )
        assert reset_two.reset is True
        assert "event=harness_state_unreadable" in caplog.text
        assert "event=harness_state_soft_reset" in caplog.text
    finally:
        dsh_two.chmod(0o700)
