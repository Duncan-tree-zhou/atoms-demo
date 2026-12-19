"""Tests for worker isolation helpers, env scrubbing, and Harness mapping."""

import logging
import os
import stat
import uuid
from pathlib import Path
from typing import Any

import pytest
from pytest import MonkeyPatch

from atoms_backend.services.workspace import WorkspaceError, WorkspaceService
from atoms_backend.settings import DEFAULT_TEMPLATE_DIR, settings
from atoms_backend.worker import harness_child
from atoms_backend.worker import isolation as isolation_module
from atoms_backend.worker.isolation import (
    ISOLATION_MODE_DEV_FALLBACK,
    ISOLATION_MODE_ROOT_UID,
    MINIMAL_PATH,
    SUPERVISOR_ONLY_MODE,
    IsolationContext,
    _chown_tree,
    allocate_session_uid,
    build_harness_env,
    build_harness_prompt,
    cleanup_planning_workspace_copy,
    derive_session_uid,
    file_mode,
    prepare_planning_isolation,
    prepare_session_isolation,
    subprocess_privileges,
)

ALLOWED_HARNESS_ENV_KEYS = {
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


def _workspace_tree_snapshot(root: Path) -> list[tuple[str, int, int, int, bytes]]:
    """Capture relative paths, modes, ownership, and bytes for immutability."""
    items: list[tuple[str, int, int, int, bytes]] = []
    for path in [root, *sorted(root.rglob("*"))]:
        relative = str(path.relative_to(root)) if path != root else "."
        info = path.lstat()
        mode = stat.S_IMODE(info.st_mode)
        if path.is_dir():
            payload = b"dir"
        elif path.is_symlink():
            payload = b"symlink"
        else:
            payload = path.read_bytes()
        items.append((relative, mode, info.st_uid, info.st_gid, payload))
    return items


def _make_service(tmp_path: Path) -> WorkspaceService:
    """Create a workspace service using the real starter template."""
    return WorkspaceService(
        data_dir=tmp_path / "data",
        template_dir=DEFAULT_TEMPLATE_DIR,
    )


def test_build_harness_env_is_minimal_and_scrubs_secrets(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Harness env contains only allowlisted values and the worker token."""
    dsh_home = tmp_path / "workspace" / ".dsh-home"
    monkeypatch.setenv("ATOMS_BACKEND_DEEPSEEK_API_KEY", "real-secret-key-value")
    monkeypatch.setenv("ATOMS_BACKEND_DB_PASS", "db-secret-password")
    monkeypatch.setenv("ATOMS_BACKEND_REDIS_PASS", "redis-secret-password")
    monkeypatch.setenv("ATOMS_BACKEND_INTERNAL_TOKEN", "internal-secret-token")

    env = build_harness_env(
        dsh_home,
        "http://api:8000/internal/llm/v1",
        "worker-gateway-token",
    )

    assert set(env) == ALLOWED_HARNESS_ENV_KEYS
    assert env["PATH"] == MINIMAL_PATH
    assert env["DSH_HOME"] == str(dsh_home)
    assert env["HOME"] == str(dsh_home)
    assert env["TMPDIR"] == str(dsh_home / "tmp")
    assert env["XDG_CACHE_HOME"] == str(dsh_home / ".cache")
    assert env["DEEPSEEK_BASE_URL"] == "http://api:8000/internal/llm/v1"
    assert env["DEEPSEEK_API_KEY"] == "worker-gateway-token"
    serialized = repr(env)
    for leaked in (
        "real-secret-key-value",
        "db-secret-password",
        "redis-secret-password",
        "internal-secret-token",
        "ATOMS_BACKEND_",
    ):
        assert leaked not in serialized


def test_build_harness_prompt_is_stable_and_contains_rules() -> None:
    """The agent prompt has a stable prefix and required site-building rules."""
    first = build_harness_prompt("Build a coffee shop site")
    second = build_harness_prompt("Build a coffee shop site")
    assert first == second
    assert first.endswith("User request:\nBuild a coffee shop site")
    prefix = first[: -len("Build a coffee shop site")]
    assert prefix == build_harness_prompt("x")[: -len("x")]
    for required in (
        "app/",
        "requirements.md",
        "base: './'",
        "pnpm build",
        "secrets",
        "static",
        "npm registry",
    ):
        assert required in first


def test_build_harness_prompt_frontloads_static_progress_directive() -> None:
    """The trusted user-prefix puts a concrete progress rule before site rules."""
    user_text = "Build a simple one-page website for a cozy tea shop"
    prompt = build_harness_prompt(user_text)
    prefix = prompt[: -len(user_text)]
    assert prompt == f"{prefix}{user_text}"
    assert prompt.endswith(f"User request:\n{user_text}")
    assert prefix.count("Non-negotiable rules:\n") == 1
    progress_rule = prefix.index("MUST call the `report_progress` tool once")
    progress_example = prefix.index(
        'Example first call: report_progress({"stage":"planning"',
    )
    site_rule = prefix.index("- Work only inside the `app/` directory")
    assert 0 <= progress_rule < progress_example < site_rule
    for required in (
        "FIRST, before inspecting files, using any other tool, or writing any",
        "short user-facing title and a 3-5 step plan tailored to this request",
        "Then update it at each meaningful milestone",
        "immediately before your final answer",
        "typically 3-6 calls",
        "never skip the first call",
        "user's language",
        "raw chain-of-thought",
        "internal errors, or secrets",
        "never claim a build or publish is done before it is actually complete",
        "(publishing is user-triggered)",
        '"title":"Planning the tea shop site"',
        '"label":"Understand the request"',
        '"id":"build"',
    ):
        assert required in prefix
    assert user_text not in prefix
    assert prefix.count("User request:\n") == 1


def test_build_harness_prompt_uses_aether_brand_and_no_old_brand() -> None:
    """Both model-visible prompt prefixes say Aether and never say Atoms."""
    execution = build_harness_prompt("Build a tea shop", turn_kind="execution")
    planning = build_harness_prompt("Build a tea shop", turn_kind="planning")
    assert execution.startswith(
        "You are building a website for this Aether session inside the current "
        "workspace directory.\n",
    )
    assert planning.startswith(
        "You are in read-only planning mode for an Aether website session.\n",
    )
    assert "Atoms" not in execution
    assert "Atoms" not in planning
    assert "read-only planning mode" not in execution
    assert "READ-ONLY" in planning
    assert "MUST call `propose_plan`" in planning
    assert "MUST call `propose_plan`" not in execution
    assert "src/lib/atomsData.js" in execution
    assert "src/lib/atomsData.js" in planning


def test_build_harness_prompt_includes_data_storage_guidance_for_both_modes() -> None:
    """Planning and execution prompts carry the always-on data-storage rules."""
    planning = build_harness_prompt(
        "Build a tea shop contact form",
        turn_kind="planning",
    )
    execution = build_harness_prompt(
        "Build a tea shop contact form",
        turn_kind="execution",
    )
    for prompt in (planning, execution):
        for required in (
            "src/lib/atomsData.js",
            "submitFormData(collection, data)",
            "app/src/lib/atomsData.js",
            "/api/public/sessions/<session-id>/data/<collection>",
            "submissions",
            "success and error feedback",
            "`localStorage`-only",
            "`mailto:`-only",
            "custom backend",
            "never write storage files directly",
            "console Data tab",
            "Legacy workspaces without `src/lib/atomsData.js`",
            "cannot read the site-starter template from the worker",
            "window.location.pathname.match(new RegExp(",
            "^/p/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/",
            "import.meta.env.VITE_SESSION_ID",
            "fetch('/api/public/sessions/' + id + '/data/submissions'",
            "Content-Type': 'application/json'",
            "JSON.stringify(data)",
            "plain text only",
            "never HTML/`innerHTML`",
            "If the site does not need to store data, do not add storage",
        ):
            assert required in prompt
    assert planning.endswith("Task context:\nBuild a tea shop contact form")
    assert execution.endswith("User request:\nBuild a tea shop contact form")
    for prompt in (planning, execution):
        for required in (
            "Scope `glob`, `grep`, and `read` to `app/` or specific source paths",
            "avoid `glob *` or `**/*` from the workspace root",
            "never list, search, or read `.dsh-home`, `node_modules`, `.git`, `logs`",
            "Tool results exclude internal/cache paths",
            "concise truncation summary",
        ):
            assert required in prompt
    for required in (
        "Prefer the shell (`bash`) and `pnpm build`/test commands when available",
        "Write files incrementally and modularly",
        "avoid giant whole-file payloads in one `write`, `edit`, or `apply_patch`",
        "If the shell is unavailable or fails, avoid massive inline edits",
        "make smaller incremental changes and report what still needs to be done",
    ):
        assert required in execution
    assert "Write files incrementally and modularly" not in planning

    # Existing #57 planning/read-only and progress guidance stays intact.
    assert "You are in read-only planning mode" in planning
    assert "MUST call `propose_plan`" in planning
    assert "MUST call the `report_progress` tool once" in planning
    assert "- This planning turn is READ-ONLY." in planning
    assert "MUST call `propose_plan`" not in execution
    assert "read-only planning mode" not in execution
    assert "MUST call the `report_progress` tool once" in execution
    assert "Work only inside the `app/` directory" in execution
    assert "the only permitted runtime" not in execution
    assert (
        "must not call any backend endpoint except the documented platform" in execution
    )


def test_template_helper_and_docs_carry_legacy_data_guidance() -> None:
    """The trusted site-starter ships atomsData.js, tests, and legacy docs."""
    template = DEFAULT_TEMPLATE_DIR
    helper = template / "src" / "lib" / "atomsData.js"
    assert helper.is_file()
    source = helper.read_text(encoding="utf-8")
    assert "export async function submitFormData(collection, data)" in source
    assert "^\\/p\\/(" in source
    assert "VITE_SESSION_ID" in source
    assert "Content-Type" in source
    assert "/api/public/sessions/" in source
    assert "fetch(" in source
    readme = (template / "README.md").read_text(encoding="utf-8")
    for required in (
        "submitFormData",
        "VITE_SESSION_ID",
        "Data** tab",
        "localStorage",
        "Legacy workspaces",
        "root-relative",
        "No secrets",
    ):
        assert required in readme
    package = (template / "package.json").read_text(encoding="utf-8")
    assert "node --test tests/atomsData.test.mjs" in package
    test_file = template / "tests" / "atomsData.test.mjs"
    assert test_file.is_file()


def test_parse_child_config_and_markers(tmp_path: Path) -> None:
    """Child start config validation and session marker round-trip."""
    valid: dict[str, object] = {
        "type": "start",
        "session_id": "11111111-1111-4111-8111-111111111111",
        "prompt": "hello",
        "model": "deepseek-flash",
        "workspace_path": str(tmp_path / "ws"),
        "gateway_base_url": "http://api:8000/internal/llm/v1",
        "gateway_token": "worker-token",
    }
    config = harness_child.parse_child_config(valid)
    assert config is not None
    assert config.session_id == valid["session_id"]
    assert config.prompt == "hello"
    assert config.workspace_path == tmp_path / "ws"

    for key in (
        "session_id",
        "prompt",
        "model",
        "workspace_path",
        "gateway_base_url",
        "gateway_token",
    ):
        invalid: dict[str, object] = dict(valid)
        invalid[key] = 123
        assert harness_child.parse_child_config(invalid) is None
    missing = dict(valid)
    missing.pop("model")
    assert harness_child.parse_child_config(missing) is None

    dsh_home = tmp_path / "dsh"
    dsh_home.mkdir()
    assert not harness_child.has_session_marker(dsh_home, "abc")
    harness_child.write_session_marker(dsh_home, "abc")
    assert harness_child.has_session_marker(dsh_home, "abc")
    assert not harness_child.has_session_marker(dsh_home, "other")


def test_extract_delta_texts_maps_harness_notifications() -> None:
    """Streamed text-chunks in assistant/message map to delta texts."""
    payload = {
        "sessionId": "sess",
        "event": {
            "type": "assistant/message",
            "data": {
                "stream": [
                    {"type": "chunk", "chunk": {"type": "block-start"}},
                    {
                        "type": "text-chunks",
                        "texts": ["Hello", " world", "!"],
                    },
                    {"type": "chunk", "chunk": {"type": "block-end"}},
                ],
            },
        },
    }
    assert harness_child.extract_delta_texts("session.event", payload) == [
        "Hello",
        " world",
        "!",
    ]
    assert harness_child.extract_delta_texts("session.status", payload) == []
    assert (
        harness_child.extract_delta_texts(
            "session.event",
            {
                "event": {
                    "type": "system/message",
                    "data": {"stream": [{"type": "text-chunks", "texts": ["x"]}]},
                },
            },
        )
        == []
    )
    assert harness_child.extract_delta_texts(
        "session.event",
        {"event": {"type": "assistant/delta", "data": {"text": "chunk"}}},
    ) == ["chunk"]
    assert harness_child.extract_delta_texts(
        "session.event",
        {
            "event": {
                "type": "assistant/message",
                "data": {
                    "stream": [
                        {"type": "text-chunks", "texts": ["a", "", 3]},
                    ],
                },
            },
        },
    ) == ["a"]


def test_result_from_run_maps_finish_reasons_and_errors() -> None:
    """SDK run metadata maps to completed, cancelled, and contract error codes."""
    assert harness_child.result_from_run("hi", "completed", []) == {
        "type": "result",
        "outcome": "completed",
        "final_text": "hi",
    }
    assert harness_child.result_from_run("", "completed", []) == {
        "type": "result",
        "outcome": "completed",
        "final_text": "",
    }
    assert harness_child.result_from_run("partial", "aborted", []) == {
        "type": "result",
        "outcome": "cancelled",
    }
    assert harness_child.result_from_run("partial", "cancelled", []) == {
        "type": "result",
        "outcome": "cancelled",
    }

    http_error_events = [
        {
            "type": "turn/end",
            "data": {
                "turn": 1,
                "reason": {
                    "kind": "error",
                    "error": {
                        "message": "not found",
                        "code": "HTTP_404",
                        "status": 404,
                    },
                },
            },
        },
    ]
    mapped = harness_child.result_from_run("", "error", http_error_events)
    assert mapped == {
        "type": "result",
        "outcome": "error",
        "code": "model_error",
        "message": "not found",
    }

    agent_events = [
        {
            "type": "turn/end",
            "data": {
                "turn": 1,
                "reason": {
                    "kind": "error",
                    "error": {"message": "Tool refused", "code": "TOOL_ERROR"},
                },
            },
        },
    ]
    assert harness_child.result_from_run("", "error", agent_events)["code"] == (
        "agent_error"
    )

    timeout_events = [
        {
            "type": "turn/end",
            "data": {
                "turn": 1,
                "reason": {
                    "kind": "error",
                    "error": {"message": "timeout waiting", "code": "TIMEOUT"},
                },
            },
        },
    ]
    assert harness_child.result_from_run("", "error", timeout_events)["code"] == (
        "timeout"
    )
    assert harness_child.result_from_run("", "max-tokens", [])["code"] == "agent_error"
    assert harness_child.result_from_run("", None, [])["code"] == "agent_error"

    redacted = harness_child.result_from_run(
        "",
        "error",
        [
            {
                "type": "turn/end",
                "data": {
                    "reason": {
                        "kind": "error",
                        "error": {
                            "message": "failed with worker-token-xyz",
                            "code": "HTTP_500",
                            "status": 500,
                        },
                    },
                },
            },
        ],
        secrets=("worker-token-xyz",),
    )
    assert "worker-token-xyz" not in str(redacted)
    assert "[redacted]" in str(redacted)


def test_result_from_exception_maps_safe_codes() -> None:
    """Exceptions map to timeout/model/internal without leaking raw details."""
    assert harness_child.result_from_exception(TimeoutError("slow")) == {
        "type": "result",
        "outcome": "error",
        "code": "timeout",
        "message": "The model request timed out.",
    }

    transport_error = type("TransportClosedError", (Exception,), {})(
        "secret transport detail",
    )
    mapped = harness_child.result_from_exception(transport_error)
    assert mapped["code"] == "internal_error"
    assert "secret transport detail" not in str(mapped)

    protocol_error = type("SdkProtocolError", (Exception,), {})("bad frame")
    assert harness_child.result_from_exception(protocol_error)["code"] == (
        "internal_error"
    )

    model_rpc = type("JsonRpcError", (Exception,), {})("provider model unavailable")
    assert harness_child.result_from_exception(model_rpc)["code"] == "model_error"

    internal_rpc = type("JsonRpcError", (Exception,), {})("rpc failure")
    assert harness_child.result_from_exception(internal_rpc)["code"] == (
        "internal_error"
    )

    missing_bin = FileNotFoundError("/missing/dsh")
    missing_mapped = harness_child.result_from_exception(missing_bin)
    assert missing_mapped["code"] == "internal_error"
    assert "/missing/dsh" not in str(missing_mapped)

    generic = RuntimeError("do-not-leak-detail")
    generic_mapped = harness_child.result_from_exception(generic)
    assert generic_mapped["code"] == "internal_error"
    assert "do-not-leak-detail" not in str(generic_mapped)


def test_session_uid_derivation_and_privilege_planning(tmp_path: Path) -> None:
    """Session uids derive deterministically within the unprivileged range."""
    first = str(uuid.uuid4())
    second = str(uuid.uuid4())
    first_uid = derive_session_uid(first)
    assert first_uid == derive_session_uid(first)
    assert 200_000 <= first_uid <= 599_999
    assert derive_session_uid(second) != first_uid

    fallback = IsolationContext(
        session_id=first,
        workspace_path=tmp_path / "ws",
        staging_path=tmp_path / "staging",
        dsh_home=tmp_path / "ws" / ".dsh-home",
        uid=None,
        gid=None,
        mode=ISOLATION_MODE_DEV_FALLBACK,
    )
    assert not fallback.is_root_uid_isolation
    assert subprocess_privileges(fallback).user is None

    root = IsolationContext(
        session_id=first,
        workspace_path=tmp_path / "ws",
        staging_path=tmp_path / "staging",
        dsh_home=tmp_path / "ws" / ".dsh-home",
        uid=first_uid,
        gid=first_uid,
        mode=ISOLATION_MODE_ROOT_UID,
    )
    assert root.is_root_uid_isolation
    privileges = subprocess_privileges(root)
    assert privileges.user == first_uid
    assert privileges.group == first_uid
    assert privileges.extra_groups == ()


def _permission_aware_chown(
    calls: list[tuple[str, int, int, bool]],
    *,
    supervisor_uid: int,
) -> Any:
    """Build a fake chown that models loss of traversal after directory chown.

    A supervisor with no ``CAP_DAC_OVERRIDE`` can traverse a directory only
    while it owns it. Once a directory is chowned to the session uid, any
    subsequent fake chown of a descendant must fail with PermissionError.
    """
    owned_by_session: set[Path] = set()

    def fake_chown(
        path: Any,
        uid: int,
        gid: int,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        target = Path(path)
        if not follow_symlinks:
            for ancestor in target.parents:
                if ancestor in owned_by_session:
                    raise PermissionError(
                        13,
                        "Permission denied (supervisor cannot traverse)",
                        str(target),
                    )
        calls.append((str(target), uid, gid, follow_symlinks))
        if uid != supervisor_uid and target.is_dir() and not target.is_symlink():
            owned_by_session.add(target)

    return fake_chown


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="non-root dev fallback is unavailable when running as root",
)
def test_prepare_planning_home_chdirs_to_workspace_after_drop(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """The planning child chdirs to its workspace after privilege drop."""
    workspace = tmp_path / "workspace"
    workspace.mkdir(mode=0o700)
    (workspace / "requirements.md").write_text("requirements", encoding="utf-8")
    home = tmp_path / "planning-home"
    home.mkdir(mode=0o700)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    result = harness_child._prepare_planning_home(home, workspace)  # noqa: SLF001
    assert result == home
    assert Path.cwd() == workspace
    assert file_mode(home) == 0o700
    assert file_mode(home / "tmp") == 0o700
    assert file_mode(home / ".cache") == 0o700
    assert not (workspace / ".dsh-home").exists()


def test_prepare_session_isolation_non_root_dev_fallback(tmp_path: Path) -> None:
    """Non-root hosts get a documented dev fallback with strict dir modes."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)

    context = prepare_session_isolation(service, str(session_id))

    assert context.session_id == str(session_id)
    assert context.mode == ISOLATION_MODE_DEV_FALLBACK
    assert context.uid is None
    assert context.gid is None
    assert context.workspace_path == workspace
    assert context.staging_path == service.staging_path(session_id)
    assert context.staging_path not in workspace.parents
    assert workspace not in context.staging_path.parents
    assert file_mode(workspace) == 0o700
    assert file_mode(context.dsh_home) == 0o700
    assert file_mode(context.dsh_home / "tmp") == 0o700
    assert file_mode(context.dsh_home / ".cache") == 0o700
    assert file_mode(context.staging_path) == SUPERVISOR_ONLY_MODE
    assert file_mode(service.staging_root()) == SUPERVISOR_ONLY_MODE
    assert service.staging_path(session_id).is_dir()
    assert context.uid is None
    assert subprocess_privileges(context).user is None


def test_prepare_planning_isolation_root_branch_only_chowns_disposable_copy(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Root planning isolation never chmods/chowns the real workspace or staging."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app_dir = workspace / "app"
    app_files = [path for path in app_dir.rglob("*") if path.is_file()]
    app_dirs = [path for path in app_dir.rglob("*") if path.is_dir()]
    for path in app_files:
        path.chmod(0o444)
    for path in [*app_dirs, app_dir]:
        path.chmod(0o555)
    before = _workspace_tree_snapshot(workspace)
    calls: list[tuple[str, int, int, bool]] = []

    def fake_chown(
        path: object,
        uid: int,
        gid: int,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        calls.append((str(path), uid, gid, follow_symlinks))

    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(isolation_module.os, "chown", fake_chown)

    context = prepare_planning_isolation(service, str(session_id))
    try:
        assert context.mode == ISOLATION_MODE_ROOT_UID
        assert context.uid is not None and context.gid == context.uid
        assert 200_000 <= context.uid <= 599_999
        assert context.workspace_path != workspace
        assert workspace not in context.workspace_path.parents
        assert context.dsh_home == context.workspace_path / ".dsh-home"
        assert context.staging_path == service.staging_path(session_id)
        assert not context.staging_path.exists()
        assert not service.staging_root().exists()
        assert calls
        for path_text, uid, gid, follow in calls:
            chowned_path = Path(path_text)
            assert chowned_path != workspace
            assert workspace not in chowned_path.parents
            assert uid == context.uid and gid == context.gid
            assert follow is False
        assert _workspace_tree_snapshot(workspace) == before
        assert file_mode(context.workspace_path / "app") == 0o555
        first_file_relative = app_files[0].relative_to(workspace)
        assert file_mode(context.workspace_path / first_file_relative) == 0o444
        assert (context.workspace_path / "requirements.md").read_text(
            encoding="utf-8",
        ) == (workspace / "requirements.md").read_text(encoding="utf-8")
    finally:
        cleanup_planning_workspace_copy(context.workspace_path)
    assert not context.workspace_path.exists()
    assert _workspace_tree_snapshot(workspace) == before


def test_prepare_planning_isolation_root_branch_session_owned_uses_temp_home(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Session-owned root workspace is read directly with an external temp home."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    before = _workspace_tree_snapshot(workspace)
    owner_uid = os.geteuid()
    calls: list[tuple[str, int, int, bool]] = []

    def fake_chown(
        path: object,
        uid: int,
        gid: int,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        calls.append((str(path), uid, gid, follow_symlinks))

    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(isolation_module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation_module.os, "getegid", lambda: 0)
    monkeypatch.setattr(
        isolation_module,
        "allocate_session_uid",
        lambda *_args, **_kwargs: owner_uid,
    )
    monkeypatch.setattr(isolation_module.os, "chown", fake_chown)

    context = prepare_planning_isolation(service, str(session_id))
    try:
        assert context.mode == ISOLATION_MODE_ROOT_UID
        assert context.uid == owner_uid and context.gid == owner_uid
        assert context.workspace_path == workspace
        assert context.dsh_home != workspace / ".dsh-home"
        assert workspace not in context.dsh_home.parents
        assert context.planning_cleanup_path == context.dsh_home
        assert context.staging_path == service.staging_path(session_id)
        assert not context.staging_path.exists()
        assert not service.staging_root().exists()
        assert calls == [(str(context.dsh_home), owner_uid, owner_uid, False)]
        assert _workspace_tree_snapshot(workspace) == before
        assert not (workspace / ".dsh-home").exists()
    finally:
        cleanup_planning_workspace_copy(context.dsh_home)
    assert not context.dsh_home.exists()
    assert _workspace_tree_snapshot(workspace) == before


def test_allocate_session_uid_is_deterministic_without_existing_owners(
    tmp_path: Path,
) -> None:
    """Allocation uses the deterministic uid when no session owns a workspace."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    uid = allocate_session_uid(
        str(session_id),
        workspace,
        service.workspaces_root(),
    )
    assert uid == derive_session_uid(str(session_id))


def test_chown_tree_does_not_follow_symlinks(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """The supervisor chown helper never follows symlinks."""
    root = tmp_path / "tree"
    (root / "sub").mkdir(parents=True)
    (root / "file.txt").write_text("x", encoding="utf-8")
    (root / "sub" / "nested.txt").write_text("y", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("z", encoding="utf-8")
    (root / "link").symlink_to(outside)

    calls: list[tuple[object, int, int, bool]] = []

    def fake_chown(
        path: object,
        uid: int,
        gid: int,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        calls.append((str(path), uid, gid, follow_symlinks))

    monkeypatch.setattr(os, "chown", fake_chown)
    _chown_tree(root, 34567, 34567)

    chowned = {call[0] for call in calls}
    assert str(root) in chowned
    assert str(root / "file.txt") in chowned
    assert str(root / "sub") in chowned
    assert str(root / "sub" / "nested.txt") in chowned
    assert str(root / "link") in chowned
    assert str(outside) not in chowned
    assert all(call[1] == 34567 and call[2] == 34567 for call in calls)
    assert all(call[3] is False for call in calls)


def test_chown_tree_orders_chowns_for_capability_restricted_root(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Collect first, chown leaves then deepest dirs, and root last."""
    root = tmp_path / "workspace"
    (root / "app" / "src").mkdir(parents=True)
    (root / "app" / "src" / "main.jsx").write_text("x", encoding="utf-8")
    (root / "app" / "package.json").write_text("{}", encoding="utf-8")
    (root / "requirements.md").write_text("# req", encoding="utf-8")
    (root / "publish.json").write_text("{}", encoding="utf-8")
    (root / ".dsh-home" / "tmp").mkdir(parents=True)
    (root / ".dsh-home" / "tmp" / "state").write_text("s", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("nope", encoding="utf-8")
    (root / "link-dir").symlink_to(outside)
    (root / "link-file").symlink_to(outside / "secret.txt")

    calls: list[tuple[str, int, int, bool]] = []
    monkeypatch.setattr(
        isolation_module.os,
        "chown",
        _permission_aware_chown(calls, supervisor_uid=os.geteuid()),
    )
    _chown_tree(root, 424242, 424242)

    chowned = [call[0] for call in calls]
    assert chowned[-1] == str(root)
    for expected in (
        str(root / "app" / "src" / "main.jsx"),
        str(root / "app" / "package.json"),
        str(root / "requirements.md"),
        str(root / "publish.json"),
        str(root / ".dsh-home" / "tmp" / "state"),
        str(root / "app" / "src"),
        str(root / "app"),
        str(root / ".dsh-home" / "tmp"),
        str(root / ".dsh-home"),
        str(root),
    ):
        assert expected in chowned
    assert str(outside) not in chowned
    assert str(outside / "secret.txt") not in chowned
    assert str(root / "link-dir") in chowned
    assert str(root / "link-file") in chowned

    # Leaves/symlinks are chowned before any real directory; deeper dirs come
    # before shallower dirs; the workspace root is last.
    real_dirs = {
        call[0]
        for call in calls
        if Path(call[0]).is_dir() and not Path(call[0]).is_symlink()
    }
    leaf_indices = [
        index for index, call in enumerate(calls) if call[0] not in real_dirs
    ]
    dir_indices = [index for index, call in enumerate(calls) if call[0] in real_dirs]
    assert max(leaf_indices) < min(dir_indices)
    app_src_index = chowned.index(str(root / "app" / "src"))
    app_index = chowned.index(str(root / "app"))
    dsh_tmp_index = chowned.index(str(root / ".dsh-home" / "tmp"))
    dsh_index = chowned.index(str(root / ".dsh-home"))
    assert app_src_index < app_index
    assert dsh_tmp_index < dsh_index


def test_prepare_session_isolation_root_branch_chown_order(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """The forced root branch chowns staging first and the workspace last."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    staging_root = service.staging_root()
    staging_path = service.staging_path(session_id)

    supervisor_uid = os.geteuid()
    calls: list[tuple[str, int, int, bool]] = []
    monkeypatch.setattr(
        isolation_module,
        "is_privileged_supervisor",
        lambda: True,
    )
    monkeypatch.setattr(
        isolation_module.os,
        "chown",
        _permission_aware_chown(calls, supervisor_uid=supervisor_uid),
    )

    context = prepare_session_isolation(service, str(session_id))

    assert context.mode == ISOLATION_MODE_ROOT_UID
    assert context.uid is not None
    assert 200_000 <= context.uid <= 599_999
    assert context.gid == context.uid
    assert subprocess_privileges(context).user == context.uid
    assert file_mode(workspace) == 0o700
    assert file_mode(context.dsh_home) == 0o700
    assert file_mode(staging_root) == SUPERVISOR_ONLY_MODE
    assert file_mode(staging_path) == SUPERVISOR_ONLY_MODE

    chowned = [call[0] for call in calls]
    assert str(staging_root) in chowned
    assert str(staging_path) in chowned
    staging_root_index = chowned.index(str(staging_root))
    staging_path_index = chowned.index(str(staging_path))
    assert staging_root_index < staging_path_index
    assert chowned[-1] == str(workspace)
    assert calls[-1][1] == context.uid
    assert calls[-1][2] == context.uid
    for path in (
        workspace / ".dsh-home",
        workspace / ".dsh-home" / "tmp",
        workspace / ".dsh-home" / ".cache",
        workspace / "requirements.md",
        workspace / "publish.json",
        workspace / "app",
        workspace / "app" / "package.json",
        workspace / "app" / ".gitignore",
    ):
        assert str(path) in chowned
        matching = [call for call in calls if call[0] == str(path)]
        assert matching
        assert matching[0][1] == context.uid
    staging_calls = [
        call for call in calls if call[0] in {str(staging_root), str(staging_path)}
    ]
    assert all(call[1] == supervisor_uid for call in staging_calls)
    assert all(call[3] is False for call in calls)


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="non-root dev fallback is unavailable when running as root",
)
def test_non_root_fallback_refuses_non_dev_environment(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Production misconfiguration must not silently drop confinement."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    service.create_session_workspace(session_id)
    monkeypatch.setattr(settings, "environment", "production")
    with pytest.raises(WorkspaceError):
        prepare_session_isolation(service, str(session_id))

    monkeypatch.setattr(settings, "environment", "pytest")
    with caplog.at_level(logging.WARNING):
        context = prepare_session_isolation(service, str(session_id))
    assert context.mode == ISOLATION_MODE_DEV_FALLBACK
    assert "DISABLED" in caplog.text


def test_gateway_base_url_uses_internal_api_setting(monkeypatch: MonkeyPatch) -> None:
    """The Harness gateway URL points at the backend internal model gateway."""
    monkeypatch.setattr(settings, "internal_api_base_url", "http://api:8000/")
    from atoms_backend.worker.isolation import gateway_base_url

    assert gateway_base_url() == "http://api:8000/internal/llm/v1"


def test_settings_defaults_for_publish_and_verified_model(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Defaults align with Ops-verified deepseek-flash and publish settings."""
    from atoms_backend.settings import Settings

    for key in list(os.environ):
        if key.startswith("ATOMS_BACKEND_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    defaults = Settings()
    assert defaults.deepseek_model == "deepseek-flash"
    assert defaults.publish_timeout_seconds == 600.0
    assert defaults.publish_npm_registry == "https://registry.npmmirror.com"
    assert defaults.public_origin == "https://atoms.treezh.com"
    assert defaults.published_url_for("abc") == "https://atoms.treezh.com/p/abc/"


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="non-root dev fallback is unavailable when running as root",
)
def test_prepare_session_isolation_handles_mode_000_workspace_and_dsh_home(
    tmp_path: Path,
) -> None:
    """Dev fallback recovers a mode-000 workspace and .dsh-home root."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = workspace / ".dsh-home"
    (dsh_home / "tmp").mkdir(parents=True)
    (dsh_home / "sessions").mkdir()
    (workspace / "app" / "src" / "App.jsx").write_text("app\n", encoding="utf-8")
    dsh_home.chmod(0o000)
    workspace.chmod(0o000)
    try:
        context = prepare_session_isolation(
            service,
            str(session_id),
            ensure_app_writable=True,
        )
        assert context.mode == ISOLATION_MODE_DEV_FALLBACK
        assert file_mode(workspace) == 0o700
        assert file_mode(context.dsh_home) == 0o700
        assert file_mode(context.dsh_home / "tmp") == 0o700
        assert file_mode(context.dsh_home / ".cache") == 0o700
        assert (workspace / "app" / "src" / "App.jsx").read_text(
            encoding="utf-8",
        ) == "app\n"
    finally:
        workspace.chmod(0o700)
        dsh_home.chmod(0o700)


def test_prepare_session_isolation_root_branch_handles_mode_000_workspace(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Forced root branch normalizes a mode-000 workspace before setup."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    (workspace / "app" / "src" / "App.jsx").write_text("app\n", encoding="utf-8")
    workspace.chmod(0o000)
    supervisor_uid = os.geteuid()
    calls: list[tuple[str, int, int, bool]] = []
    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(
        isolation_module.os,
        "chown",
        _permission_aware_chown(calls, supervisor_uid=supervisor_uid),
    )
    try:
        context = prepare_session_isolation(
            service,
            str(session_id),
            ensure_app_writable=True,
        )
        assert context.mode == ISOLATION_MODE_ROOT_UID
        assert file_mode(workspace) == 0o700
        assert file_mode(context.dsh_home) == 0o700
        assert file_mode(context.dsh_home / "tmp") == 0o700
        assert (workspace / "app" / "src" / "App.jsx").read_text(
            encoding="utf-8",
        ) == "app\n"
        assert calls and calls[-1][0] == str(workspace)
    finally:
        workspace.chmod(0o700)


def test_prepare_session_isolation_root_owner_uid_handles_mode_000_workspace(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Root owner==session-uid branch reclaims a mode-000 workspace safely."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = workspace / ".dsh-home"
    (dsh_home / "tmp").mkdir(parents=True)
    (dsh_home / ".cache").mkdir()
    dsh_home.chmod(0o700)
    (dsh_home / "tmp").chmod(0o700)
    (dsh_home / ".cache").chmod(0o700)
    (workspace / "app" / "src" / "App.jsx").write_text("app\n", encoding="utf-8")
    workspace.chmod(0o000)
    owner_uid = os.geteuid()
    calls: list[tuple[str, int, int, bool]] = []
    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(isolation_module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(isolation_module.os, "getegid", lambda: 0)
    monkeypatch.setattr(
        isolation_module,
        "allocate_session_uid",
        lambda *_args, **_kwargs: owner_uid,
    )
    monkeypatch.setattr(
        isolation_module.os,
        "chown",
        _permission_aware_chown(calls, supervisor_uid=0),
    )
    try:
        context = prepare_session_isolation(
            service,
            str(session_id),
            ensure_app_writable=True,
        )
        assert context.mode == ISOLATION_MODE_ROOT_UID
        assert context.uid == owner_uid and context.gid == owner_uid
        assert file_mode(workspace) == 0o700
        assert file_mode(context.dsh_home) == 0o700
        assert file_mode(context.dsh_home / "tmp") == 0o700
        assert (workspace / "app" / "src" / "App.jsx").read_text(
            encoding="utf-8",
        ) == "app\n"
        assert calls and calls[-1][0] == str(workspace)
    finally:
        workspace.chmod(0o700)


def test_prepare_session_isolation_root_supervisor_nested_mode_000_dsh_home(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Root owner==supervisor branch normalizes nested .dsh-home mode-000 dirs."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = workspace / ".dsh-home"
    sessions = dsh_home / "sessions"
    session_file = sessions / "p" / "s" / "session.v4.jsonl.zstd"
    session_file.parent.mkdir(parents=True)
    session_file.write_text("durable", encoding="utf-8")
    blocked = dsh_home / "blocked"
    inner = blocked / "inner"
    inner.mkdir(parents=True)
    (inner / "keep.txt").write_text("keep", encoding="utf-8")
    (dsh_home / "tmp").mkdir()
    (dsh_home / ".cache").mkdir()
    (dsh_home / "tmp").chmod(0o700)
    (dsh_home / ".cache").chmod(0o700)
    inner.chmod(0o000)
    blocked.chmod(0o000)
    sessions.chmod(0o000)
    dsh_home.chmod(0o000)
    supervisor_uid = os.geteuid()
    calls: list[tuple[str, int, int, bool]] = []
    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(
        isolation_module.os,
        "chown",
        _permission_aware_chown(calls, supervisor_uid=supervisor_uid),
    )
    context = prepare_session_isolation(
        service,
        str(session_id),
        ensure_app_writable=True,
    )
    assert context.mode == ISOLATION_MODE_ROOT_UID
    assert file_mode(workspace) == 0o700
    assert file_mode(dsh_home) == 0o700
    assert file_mode(dsh_home / "tmp") == 0o700
    assert file_mode(dsh_home / ".cache") == 0o700
    assert file_mode(sessions) == 0o000
    assert file_mode(blocked) == 0o000
    blocked.chmod(0o700)
    try:
        assert file_mode(inner) == 0o000
        inner.chmod(0o700)
        assert (inner / "keep.txt").read_text(encoding="utf-8") == "keep"
    finally:
        blocked.chmod(0o700)
        sessions.chmod(0o700)
    assert session_file.exists()
    assert (workspace / "requirements.md").is_file()
    assert calls and calls[-1][0] == str(workspace)
    assert calls[-1][1] == context.uid
    assert calls[-1][2] == context.gid


@pytest.mark.parametrize("app_root_mode_000", [False, True])
def test_prepare_session_isolation_root_supervisor_handles_mode_000_app_tree(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    app_root_mode_000: bool,
) -> None:
    """Root owner==supervisor normalizes mode-000 app dirs and preserves files."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app_dir = workspace / "app"
    deep = app_dir / "deep"
    inner = deep / "inner"
    inner.mkdir(parents=True)
    keep = inner / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    runner = inner / "run.sh"
    runner.write_text("#!/bin/sh\n", encoding="utf-8")
    runner.chmod(0o755)
    requirements_before = (workspace / "requirements.md").read_text(encoding="utf-8")
    publish_before = (workspace / "publish.json").read_text(encoding="utf-8")
    package_before = (app_dir / "package.json").read_text(encoding="utf-8")
    keep.chmod(0o000)
    inner.chmod(0o000)
    deep.chmod(0o000)
    if app_root_mode_000:
        app_dir.chmod(0o000)
    supervisor_uid = os.geteuid()
    calls: list[tuple[str, int, int, bool]] = []
    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(
        isolation_module.os,
        "chown",
        _permission_aware_chown(calls, supervisor_uid=supervisor_uid),
    )
    context = prepare_session_isolation(
        service,
        str(session_id),
        ensure_app_writable=True,
    )
    assert context.mode == ISOLATION_MODE_ROOT_UID
    assert context.uid is not None and context.gid == context.uid
    assert context.uid != supervisor_uid
    assert file_mode(workspace) == 0o700
    assert file_mode(context.dsh_home) == 0o700
    assert file_mode(context.dsh_home / "tmp") == 0o700
    assert file_mode(context.dsh_home / ".cache") == 0o700
    assert file_mode(app_dir) == 0o755
    assert file_mode(deep) == 0o755
    assert file_mode(inner) == 0o755
    assert file_mode(keep) == 0o644
    assert file_mode(runner) == 0o755
    assert keep.read_text(encoding="utf-8") == "keep"
    assert runner.read_text(encoding="utf-8") == "#!/bin/sh\n"
    assert (workspace / "requirements.md").read_text(
        encoding="utf-8"
    ) == requirements_before
    assert (workspace / "publish.json").read_text(encoding="utf-8") == publish_before
    assert (app_dir / "package.json").read_text(encoding="utf-8") == package_before
    for path in (app_dir, deep, inner, keep, runner, workspace):
        matching = [call for call in calls if call[0] == str(path)]
        assert matching, path
        assert matching[-1][1] == context.uid
        assert matching[-1][2] == context.gid
    assert calls[-1] == (str(workspace), context.uid, context.gid, False)
    assert all(call[3] is False for call in calls)


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="non-root dev fallback is unavailable when running as root",
)
def test_prepare_session_isolation_dev_fallback_handles_mode_000_app_tree(
    tmp_path: Path,
) -> None:
    """Dev fallback normalizes a mode-000 app root and nested app dirs."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app_dir = workspace / "app"
    deep = app_dir / "deep"
    inner = deep / "inner"
    inner.mkdir(parents=True)
    keep = inner / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    inner.chmod(0o000)
    deep.chmod(0o000)
    app_dir.chmod(0o000)
    try:
        context = prepare_session_isolation(
            service,
            str(session_id),
            ensure_app_writable=True,
        )
        assert context.mode == ISOLATION_MODE_DEV_FALLBACK
        assert file_mode(app_dir) == 0o755
        assert file_mode(deep) == 0o755
        assert file_mode(inner) == 0o755
        assert file_mode(keep) == 0o644
        assert keep.read_text(encoding="utf-8") == "keep"
    finally:
        for path in (app_dir, deep, inner):
            path.chmod(0o700)


@pytest.mark.parametrize("failure_rel", ["deep", "deep/inner/keep.txt"])
def test_prepare_session_isolation_root_supervisor_rolls_back_on_chmod_failure(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure_rel: str,
) -> None:
    """A chmod failure partway through app normalization restores the workspace."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app_dir = workspace / "app"
    deep = app_dir / "deep"
    inner = deep / "inner"
    inner.mkdir(parents=True)
    keep = inner / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    all_paths = [workspace, *sorted(workspace.rglob("*"))]
    initial_owners = {
        path: (path.lstat().st_uid, path.lstat().st_gid) for path in all_paths
    }
    keep.chmod(0o444)
    app_dir.chmod(0o750)
    inner.chmod(0o000)
    deep.chmod(0o000)
    failure_path = app_dir / failure_rel
    supervisor_uid = os.geteuid()
    owners = dict(initial_owners)
    calls: list[tuple[str, int, int, bool]] = []

    def fake_chown(
        path: Any,
        uid: int,
        gid: int,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        target = Path(path)
        owners[target] = (uid, gid)
        calls.append((str(target), uid, gid, follow_symlinks))

    real_chmod = os.chmod
    failed = {"done": False}

    def failing_chmod(
        path: Any,
        mode: int,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        target = Path(path)
        if target == failure_path and not failed["done"]:
            failed["done"] = True
            raise PermissionError(13, "simulated chmod failure", str(target))
        real_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(isolation_module.os, "chown", fake_chown)
    monkeypatch.setattr(isolation_module.os, "chmod", failing_chmod)
    caplog.set_level(logging.WARNING, logger="atoms_backend.worker.isolation")

    with pytest.raises(WorkspaceError) as exc_info:
        prepare_session_isolation(
            service,
            str(session_id),
            ensure_app_writable=True,
        )
    assert isinstance(exc_info.value.__cause__, PermissionError)
    assert failed["done"]
    assert "event=session_workspace_rollback_failed" not in caplog.text
    assert file_mode(workspace) == 0o700
    assert file_mode(app_dir) == 0o750
    assert file_mode(deep) == 0o000
    assert not (workspace / ".dsh-home").exists()
    for path in all_paths:
        assert owners[path] == initial_owners[path], path
    for call in calls:
        assert call[1] == supervisor_uid
    deep.chmod(0o700)
    try:
        assert file_mode(inner) == 0o000
        inner.chmod(0o700)
        try:
            assert file_mode(keep) == 0o444
            assert keep.read_text(encoding="utf-8") == "keep"
        finally:
            inner.chmod(0o700)
    finally:
        deep.chmod(0o700)
        app_dir.chmod(0o755)


def test_prepare_session_isolation_root_supervisor_failure_restores_mode_000_dsh(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Rollback removes created dsh dirs and restores a pre-existing 000 root."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app_dir = workspace / "app"
    deep = app_dir / "deep"
    deep.mkdir()
    keep = deep / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    dsh_home = workspace / ".dsh-home"
    dsh_home.mkdir()
    dsh_home.chmod(0o000)
    deep.chmod(0o000)
    supervisor_uid = os.geteuid()
    owners: dict[Path, tuple[int, int]] = {
        workspace: (workspace.lstat().st_uid, workspace.lstat().st_gid),
        dsh_home: (dsh_home.lstat().st_uid, dsh_home.lstat().st_gid),
    }

    def fake_chown(
        path: Any,
        uid: int,
        gid: int,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        del follow_symlinks
        owners[Path(path)] = (uid, gid)

    real_chmod = os.chmod
    failed = {"done": False}

    def failing_chmod(
        path: Any,
        mode: int,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        target = Path(path)
        if target == deep and not failed["done"]:
            failed["done"] = True
            raise PermissionError(13, "simulated chmod failure", str(target))
        real_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(isolation_module.os, "chown", fake_chown)
    monkeypatch.setattr(isolation_module.os, "chmod", failing_chmod)
    caplog.set_level(logging.WARNING, logger="atoms_backend.worker.isolation")

    with pytest.raises(WorkspaceError):
        prepare_session_isolation(
            service,
            str(session_id),
            ensure_app_writable=True,
        )
    assert failed["done"]
    assert "event=session_workspace_rollback_failed" not in caplog.text
    assert owners[workspace][0] == supervisor_uid
    assert owners[dsh_home][0] == supervisor_uid
    assert file_mode(workspace) == 0o700
    assert file_mode(dsh_home) == 0o000
    dsh_home.chmod(0o700)
    try:
        assert not (dsh_home / "tmp").exists()
        assert not (dsh_home / ".cache").exists()
    finally:
        dsh_home.chmod(0o000)
        deep.chmod(0o700)
        dsh_home.chmod(0o700)


def test_prepare_session_isolation_root_supervisor_rolls_back_partial_chown(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A chown failure partway through handoff restores supervisor ownership."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app_dir = workspace / "app"
    deep = app_dir / "deep"
    inner = deep / "inner"
    inner.mkdir(parents=True)
    keep = inner / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    dsh_home = workspace / ".dsh-home"
    (dsh_home / "tmp").mkdir(parents=True)
    (dsh_home / ".cache").mkdir()
    blocked = dsh_home / "blocked"
    blocked_inner = blocked / "inner"
    blocked_inner.mkdir(parents=True)
    nested = blocked_inner / "nested.txt"
    nested.write_text("nested", encoding="utf-8")
    all_paths = [workspace, *sorted(workspace.rglob("*"))]
    initial_owners = {
        path: (path.lstat().st_uid, path.lstat().st_gid) for path in all_paths
    }
    dsh_home.chmod(0o700)
    (dsh_home / "tmp").chmod(0o700)
    (dsh_home / ".cache").chmod(0o700)
    keep.chmod(0o444)
    app_dir.chmod(0o750)
    inner.chmod(0o000)
    deep.chmod(0o000)
    nested.chmod(0o640)
    blocked_inner.chmod(0o000)
    blocked.chmod(0o000)
    supervisor_uid = os.geteuid()
    supervisor_gid = os.getegid()
    owners = dict(initial_owners)
    calls: list[tuple[str, int, int, bool]] = []
    failed = {"done": False}

    def fake_chown(
        path: Any,
        uid: int,
        gid: int,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        target = Path(path)
        calls.append((str(target), uid, gid, follow_symlinks))
        if target == deep and uid != supervisor_uid and not failed["done"]:
            failed["done"] = True
            raise PermissionError(13, "simulated chown failure", str(target))
        owners[target] = (uid, gid)

    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(isolation_module.os, "chown", fake_chown)
    caplog.set_level(logging.WARNING, logger="atoms_backend.worker.isolation")

    with pytest.raises(WorkspaceError) as exc_info:
        prepare_session_isolation(
            service,
            str(session_id),
            ensure_app_writable=True,
        )
    assert isinstance(exc_info.value.__cause__, PermissionError)
    assert failed["done"]
    assert "event=session_workspace_rollback_failed" not in caplog.text
    for path in all_paths:
        assert owners[path] == initial_owners[path], path
    assert calls[-1] == (
        str(workspace),
        initial_owners[workspace][0],
        initial_owners[workspace][1],
        False,
    )
    assert file_mode(workspace) == 0o700
    assert file_mode(dsh_home) == 0o700
    assert file_mode(dsh_home / "tmp") == 0o700
    assert file_mode(dsh_home / ".cache") == 0o700
    assert file_mode(blocked) == 0o000
    assert file_mode(app_dir) == 0o750
    assert file_mode(deep) == 0o000
    blocked.chmod(0o700)
    deep.chmod(0o700)
    try:
        assert file_mode(blocked_inner) == 0o000
        assert file_mode(inner) == 0o000
        blocked_inner.chmod(0o700)
        inner.chmod(0o700)
        try:
            assert file_mode(nested) == 0o640
            assert file_mode(keep) == 0o444
            assert nested.read_text(encoding="utf-8") == "nested"
            assert keep.read_text(encoding="utf-8") == "keep"
        finally:
            blocked_inner.chmod(0o700)
            inner.chmod(0o700)
    finally:
        blocked.chmod(0o700)
        deep.chmod(0o700)
        app_dir.chmod(0o755)
        assert supervisor_gid == initial_owners[workspace][1]


def test_prepare_session_isolation_root_supervisor_logs_safe_rollback_failure(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A rollback restore failure warns safely and still restores workspace root."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    app_dir = workspace / "app"
    deep = app_dir / "deep"
    inner = deep / "inner"
    inner.mkdir(parents=True)
    keep = inner / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    all_paths = [workspace, *sorted(workspace.rglob("*"))]
    initial_owners = {
        path: (path.lstat().st_uid, path.lstat().st_gid) for path in all_paths
    }
    keep.chmod(0o644)
    inner.chmod(0o000)
    deep.chmod(0o000)
    supervisor_uid = os.geteuid()
    owners = dict(initial_owners)
    failed = {"forward": False, "rollback": False}

    def fake_chown(
        path: Any,
        uid: int,
        gid: int,
        *,
        follow_symlinks: bool = True,
    ) -> None:
        target = Path(path)
        if target == deep:
            if uid != supervisor_uid and not failed["forward"]:
                failed["forward"] = True
                raise PermissionError(
                    13, "simulated forward chown failure", str(target)
                )
            if uid == supervisor_uid and failed["forward"] and not failed["rollback"]:
                failed["rollback"] = True
                raise PermissionError(
                    13,
                    "simulated rollback chown failure",
                    str(target),
                )
        owners[target] = (uid, gid)

    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(isolation_module.os, "chown", fake_chown)
    caplog.set_level(logging.WARNING, logger="atoms_backend.worker.isolation")

    with pytest.raises(WorkspaceError):
        prepare_session_isolation(
            service,
            str(session_id),
            ensure_app_writable=True,
        )
    assert failed["forward"]
    assert failed["rollback"]
    assert "event=session_workspace_rollback_failed" in caplog.text
    assert "simulated" not in caplog.text
    assert owners[workspace] == initial_owners[workspace]
    assert file_mode(workspace) == 0o700
    assert file_mode(app_dir) == 0o755
    assert file_mode(deep) == 0o000
    deep.chmod(0o700)
    try:
        assert file_mode(inner) == 0o000
        inner.chmod(0o700)
        try:
            assert keep.read_text(encoding="utf-8") == "keep"
        finally:
            inner.chmod(0o700)
    finally:
        deep.chmod(0o700)


def test_prepare_session_isolation_root_supervisor_preserves_app_symlink_targets(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Normalizing app/ never follows app symlinks or touches outside targets."""
    service = _make_service(tmp_path)
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    outside_dir = tmp_path / "outside-dir"
    outside_dir.mkdir(mode=0o750)
    outside_nested = outside_dir / "nested"
    outside_nested.mkdir(mode=0o700)
    outside_file = outside_dir / "outside.txt"
    outside_file.write_text("outside", encoding="utf-8")
    outside_file.chmod(0o640)
    app_dir = workspace / "app"
    link_file = app_dir / "link-file"
    link_file.symlink_to(outside_file)
    link_dir = app_dir / "link-dir"
    link_dir.symlink_to(outside_dir, target_is_directory=True)
    deep = app_dir / "deep"
    deep.mkdir()
    deep_link = deep / "escape"
    deep_link.symlink_to(outside_dir, target_is_directory=True)
    deep_keep = deep / "keep.txt"
    deep_keep.write_text("keep", encoding="utf-8")
    deep_keep.chmod(0o644)
    deep.chmod(0o000)
    outside_state = (
        file_mode(outside_dir),
        file_mode(outside_nested),
        file_mode(outside_file),
        outside_file.read_text(encoding="utf-8"),
    )
    calls: list[tuple[str, int, int, bool]] = []
    monkeypatch.setattr(isolation_module, "is_privileged_supervisor", lambda: True)
    monkeypatch.setattr(
        isolation_module.os,
        "chown",
        _permission_aware_chown(calls, supervisor_uid=os.geteuid()),
    )
    context = prepare_session_isolation(
        service,
        str(session_id),
        ensure_app_writable=True,
    )
    assert file_mode(app_dir) == 0o755
    assert file_mode(deep) == 0o755
    assert file_mode(deep_keep) == 0o644
    assert deep_keep.read_text(encoding="utf-8") == "keep"
    assert link_file.is_symlink()
    assert link_dir.is_symlink()
    assert deep_link.is_symlink()
    assert (
        file_mode(outside_dir),
        file_mode(outside_nested),
        file_mode(outside_file),
        outside_file.read_text(encoding="utf-8"),
    ) == outside_state
    outside_paths = {
        str(outside_dir),
        str(outside_nested),
        str(outside_file),
    }
    assert all(call[0] not in outside_paths for call in calls)
    for link in (link_file, link_dir, deep_link):
        matching = [call for call in calls if call[0] == str(link)]
        assert matching, link
        assert matching[-1][1] == context.uid
        assert matching[-1][2] == context.gid
        assert matching[-1][3] is False
    assert calls[-1] == (str(workspace), context.uid, context.gid, False)


@pytest.mark.parametrize("value", ["30", "600", "3600"])
def test_publish_timeout_env_override_within_bounds(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    value: str,
) -> None:
    """Publish timeout accepts env overrides within the bounded range."""
    from atoms_backend.settings import Settings

    for key in list(os.environ):
        if key.startswith("ATOMS_BACKEND_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ATOMS_BACKEND_PUBLISH_TIMEOUT_SECONDS", value)
    assert Settings().publish_timeout_seconds == float(value)


@pytest.mark.parametrize("value", ["0", "-1", "29.9", "3601", "not-a-number"])
def test_publish_timeout_rejects_out_of_bounds_or_invalid(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    value: str,
) -> None:
    """Publish timeout fails validation outside 30..3600 seconds."""
    from pydantic import ValidationError

    from atoms_backend.settings import Settings

    for key in list(os.environ):
        if key.startswith("ATOMS_BACKEND_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ATOMS_BACKEND_PUBLISH_TIMEOUT_SECONDS", value)
    with pytest.raises(ValidationError):
        Settings()


def test_publish_npm_registry_env_override(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """Publish registry mirror is configurable via ATOMS_BACKEND env."""
    from atoms_backend.settings import Settings

    for key in list(os.environ):
        if key.startswith("ATOMS_BACKEND_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(
        "ATOMS_BACKEND_PUBLISH_NPM_REGISTRY",
        "https://mirror.example/npm/",
    )
    assert Settings().publish_npm_registry == "https://mirror.example/npm/"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "registry.example",
        "ftp://registry.example",
        "https://registry.example/?token=secret",
        "https://registry.example/#fragment",
        "https://user:secret@registry.example",
        "https://",
        "https://registry.example/bad path",
    ],
)
def test_publish_npm_registry_rejects_unsafe_urls(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    value: str,
) -> None:
    """Publish registry rejects non-http(s), credentialed, or malformed URLs."""
    from pydantic import ValidationError

    from atoms_backend.settings import Settings

    for key in list(os.environ):
        if key.startswith("ATOMS_BACKEND_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ATOMS_BACKEND_PUBLISH_NPM_REGISTRY", value)
    with pytest.raises(ValidationError) as exc_info:
        Settings()
    assert "secret" not in str(exc_info.value)


@pytest.mark.parametrize(
    "value",
    [
        "https://registry.example:8443/npm",
        "https://registry.example/npm/",
        "http://localhost:4873",
        "https://[::1]:8080/npm",
        "HTTPS://Registry.Example/NPM/",
        "http://127.0.0.1:8080/",
    ],
)
def test_publish_npm_registry_accepts_valid_url_variants(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    value: str,
) -> None:
    """Valid host/port/path/IPv6/uppercase/trailing-slash variants work."""
    from atoms_backend.settings import Settings

    for key in list(os.environ):
        if key.startswith("ATOMS_BACKEND_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ATOMS_BACKEND_PUBLISH_NPM_REGISTRY", value)
    assert Settings().publish_npm_registry == value


def test_publish_client_timeout_uses_publish_setting(
    monkeypatch: MonkeyPatch,
) -> None:
    """API publish client uses the configured publish timeout by default."""
    from atoms_backend.services.publish import WorkerPublishClient

    monkeypatch.setattr(settings, "publish_timeout_seconds", 600.0)
    assert WorkerPublishClient().timeout_seconds() == 600.0
    assert WorkerPublishClient(timeout_seconds=45.0).timeout_seconds() == 45.0
