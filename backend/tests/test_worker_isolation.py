"""Tests for worker isolation helpers, env scrubbing, and Harness mapping."""

import os
import uuid
from pathlib import Path

from pytest import MonkeyPatch

from atoms_backend.services.workspace import WorkspaceService
from atoms_backend.settings import DEFAULT_TEMPLATE_DIR, settings
from atoms_backend.worker import harness_child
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
    derive_session_uid,
    file_mode,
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


def test_parse_child_config_and_markers(tmp_path: Path) -> None:
    """Child start config validation and session marker round-trip."""
    valid: dict[str, object] = {
        "type": "start",
        "session_id": "11111111-1111-4111-8111-111111111111",
        "prompt": "hello",
        "model": "deepseek-v4-flash",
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


def test_gateway_base_url_uses_internal_api_setting(monkeypatch: MonkeyPatch) -> None:
    """The Harness gateway URL points at the backend internal model gateway."""
    monkeypatch.setattr(settings, "internal_api_base_url", "http://api:8000/")
    from atoms_backend.worker.isolation import gateway_base_url

    assert gateway_base_url() == "http://api:8000/internal/llm/v1"
