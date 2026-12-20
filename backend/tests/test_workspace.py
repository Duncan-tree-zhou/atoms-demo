"""Tests for session id validation, workspace creation, and template copying."""

import json
import os
import socket
import stat
import uuid
from pathlib import Path
from typing import Any

import pytest
from pytest import MonkeyPatch

from atoms_backend.services import workspace as workspace_module
from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    WorkspaceError,
    WorkspaceService,
    ensure_app_tree_writable,
    parse_session_id,
)
from atoms_backend.settings import DEFAULT_TEMPLATE_DIR


def test_parse_session_id_accepts_uuid_and_rejects_traversal() -> None:
    """Only valid UUID strings are accepted and canonicalized."""
    session_id = uuid.uuid4()
    parsed = parse_session_id(str(session_id))
    assert parsed == session_id
    assert parse_session_id(str(session_id).upper()) == session_id

    for bad in (
        "../etc/passwd",
        "..",
        "not-a-uuid",
        str(session_id) + "/../../x",
        "",
    ):
        with pytest.raises(InvalidSessionIdError):
            parse_session_id(bad)


def test_workspace_and_staging_paths_are_derived_from_validated_uuid(
    tmp_path: Path,
) -> None:
    """Paths derive only from canonical UUID values and stay inside the data dir."""
    data_dir = tmp_path / "data"
    service = WorkspaceService(data_dir=data_dir)
    session_id = uuid.uuid4()
    workspace = service.workspace_path(session_id)
    staging = service.staging_path(session_id)
    published = service.published_path(session_id)

    assert workspace == service.data_dir / "workspaces" / str(session_id)
    assert staging == service.data_dir / "staging" / str(session_id)
    assert published == service.data_dir / "published" / str(session_id)
    assert data_dir in workspace.parents


def test_create_session_workspace_copies_template_and_metadata(
    tmp_path: Path,
) -> None:
    """Create a workspace with requirements, publish.json, logs, and app copy."""
    data_dir = tmp_path / "data"
    service = WorkspaceService(data_dir=data_dir, template_dir=DEFAULT_TEMPLATE_DIR)
    session_id = uuid.uuid4()

    workspace = service.create_session_workspace(session_id)

    assert workspace == data_dir / "workspaces" / str(session_id)
    assert stat.S_IMODE(workspace.stat().st_mode) == 0o700
    assert (workspace / "requirements.md").is_file()
    assert (workspace / "logs").is_dir()
    assert not (workspace / ".dsh-home").exists()

    publish_metadata = json.loads(
        (workspace / "publish.json").read_text(encoding="utf-8"),
    )
    assert publish_metadata == {
        "session_id": str(session_id),
        "published_url": None,
        "published_at": None,
        "version": None,
    }
    raw_publish = (workspace / "publish.json").read_text(encoding="utf-8")
    assert raw_publish.strip() == (
        '{"session_id":"' + str(session_id) + '","published_url":null,'
        '"published_at":null,"version":null}'
    )

    app_dir = workspace / "app"
    assert (app_dir / "package.json").is_file()
    assert (app_dir / "vite.config.js").is_file()
    assert (app_dir / "index.html").is_file()
    assert (app_dir / "src" / "App.jsx").is_file()
    assert (app_dir / ".gitignore").is_file()
    assert not (app_dir / "node_modules").exists()
    assert not (app_dir / "dist").exists()

    dsh_home = service.ensure_dsh_home(session_id)
    assert dsh_home == workspace / ".dsh-home"
    assert stat.S_IMODE(dsh_home.stat().st_mode) == 0o700


def test_create_session_workspace_ignores_node_modules_and_dist(
    tmp_path: Path,
) -> None:
    """Template copying includes dotfiles but skips node_modules and dist."""
    template = tmp_path / "template"
    (template / "src").mkdir(parents=True)
    (template / ".gitignore").write_text("ignored\n", encoding="utf-8")
    (template / "index.html").write_text("<html></html>", encoding="utf-8")
    (template / "src" / "main.jsx").write_text("console.log(1)\n", encoding="utf-8")
    (template / "node_modules" / "pkg").mkdir(parents=True)
    (template / "node_modules" / "pkg" / "index.js").write_text("x", encoding="utf-8")
    (template / "dist").mkdir()
    (template / "dist" / "bundle.js").write_text("x", encoding="utf-8")

    service = WorkspaceService(data_dir=tmp_path / "data", template_dir=template)
    workspace = service.create_session_workspace(uuid.uuid4())
    app_dir = workspace / "app"

    assert (app_dir / ".gitignore").is_file()
    assert (app_dir / "index.html").is_file()
    assert (app_dir / "src" / "main.jsx").is_file()
    assert not (app_dir / "node_modules").exists()
    assert not (app_dir / "dist").exists()


def test_create_session_workspace_normalizes_read_only_template_modes(
    tmp_path: Path,
) -> None:
    """Read-only template files/dirs become owner-writable in the session app/."""
    template = tmp_path / "template"
    (template / "src").mkdir(parents=True)
    (template / "index.html").write_text("<html></html>", encoding="utf-8")
    (template / "package.json").write_text("{}", encoding="utf-8")
    (template / "src" / "main.jsx").write_text("console.log(1)\n", encoding="utf-8")
    template_files = (
        template / "index.html",
        template / "package.json",
        template / "src" / "main.jsx",
    )
    template.chmod(0o555)
    (template / "src").chmod(0o555)
    for file_path in template_files:
        file_path.chmod(0o444)
    try:
        service = WorkspaceService(data_dir=tmp_path / "data", template_dir=template)
        workspace = service.create_session_workspace(uuid.uuid4())
    finally:
        template.chmod(0o755)
        (template / "src").chmod(0o755)
        for file_path in template_files:
            file_path.chmod(0o644)

    app_dir = workspace / "app"
    assert stat.S_IMODE(workspace.stat().st_mode) == 0o700
    assert stat.S_IMODE(app_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE((app_dir / "src").stat().st_mode) == 0o755
    assert stat.S_IMODE((app_dir / "index.html").stat().st_mode) == 0o644
    assert stat.S_IMODE((app_dir / "package.json").stat().st_mode) == 0o644
    assert stat.S_IMODE((app_dir / "src" / "main.jsx").stat().st_mode) == 0o644


def test_create_session_workspace_fails_cleanly_when_template_missing(
    tmp_path: Path,
) -> None:
    """A missing template raises WorkspaceError and leaves no workspace dir."""
    service = WorkspaceService(
        data_dir=tmp_path / "data",
        template_dir=tmp_path / "missing",
    )
    session_id = uuid.uuid4()
    with pytest.raises(WorkspaceError):
        service.create_session_workspace(session_id)
    assert not service.workspace_path(session_id).exists()


def test_ensure_app_tree_writable_missing_or_non_directory_root_is_noop(
    tmp_path: Path,
) -> None:
    """Missing, regular-file, and symlink roots are safe no-ops."""
    ensure_app_tree_writable(tmp_path / "missing-app")

    regular = tmp_path / "app-file"
    regular.write_text("not a directory", encoding="utf-8")
    regular.chmod(0o600)
    ensure_app_tree_writable(regular)
    assert regular.read_text(encoding="utf-8") == "not a directory"
    assert stat.S_IMODE(regular.stat().st_mode) == 0o600

    outside = tmp_path / "outside"
    nested = outside / "nested"
    nested.mkdir(parents=True)
    target_file = nested / "keep.txt"
    target_file.write_text("keep", encoding="utf-8")
    target_file.chmod(0o600)
    nested.chmod(0o750)
    link = tmp_path / "app-link"
    link.symlink_to(outside, target_is_directory=True)
    ensure_app_tree_writable(link)
    assert link.is_symlink()
    assert stat.S_IMODE(nested.stat().st_mode) == 0o750
    assert stat.S_IMODE(target_file.stat().st_mode) == 0o600


def test_ensure_app_tree_writable_root_oserror_surfaces(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """An unreadable root app/ error is surfaced instead of treated as missing."""
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    original_lstat = Path.lstat

    def failing_lstat(self: Path) -> os.stat_result:
        if self == app_dir:
            raise PermissionError(13, "denied", str(self))
        return original_lstat(self)

    monkeypatch.setattr(Path, "lstat", failing_lstat)
    with pytest.raises(PermissionError):
        ensure_app_tree_writable(app_dir)


def test_ensure_dsh_home_creates_missing_and_keeps_existing(tmp_path: Path) -> None:
    """ensure_dsh_home creates a real 0700 directory and is idempotent."""
    service = WorkspaceService(
        data_dir=tmp_path / "data", template_dir=DEFAULT_TEMPLATE_DIR
    )
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = service.ensure_dsh_home(session_id)
    assert dsh_home == workspace / ".dsh-home"
    assert dsh_home.is_dir() and not dsh_home.is_symlink()
    assert stat.S_IMODE(dsh_home.lstat().st_mode) == 0o700
    assert service.ensure_dsh_home(session_id) == dsh_home


@pytest.mark.parametrize(
    "kind",
    [
        "outside_symlink",
        "inside_symlink",
        "dangling_symlink",
        "regular_file",
        "fifo",
        "socket",
    ],
)
def test_ensure_dsh_home_rejects_invalid_entries_without_following(  # noqa: PLR0915
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    kind: str,
) -> None:
    """Symlink/file/FIFO/socket .dsh-home entries are rejected without changes."""
    service = WorkspaceService(
        data_dir=tmp_path / "data", template_dir=DEFAULT_TEMPLATE_DIR
    )
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = workspace / ".dsh-home"
    targets: list[Path] = []
    if kind in {"outside_symlink", "inside_symlink"}:
        base = tmp_path if kind == "outside_symlink" else workspace
        target = base / f"{kind}-target"
        target.mkdir(mode=0o750)
        sentinel = target / "sentinel.txt"
        sentinel.write_text(f"{kind}-sentinel", encoding="utf-8")
        sentinel.chmod(0o640)
        dsh_home.symlink_to(target, target_is_directory=True)
        targets = [target, sentinel]
    elif kind == "dangling_symlink":
        target = tmp_path / "missing-dsh-target"
        dsh_home.symlink_to(target, target_is_directory=True)
        targets = [target]
    elif kind == "regular_file":
        dsh_home.write_text("not-a-directory", encoding="utf-8")
        dsh_home.chmod(0o640)
        targets = [dsh_home]
    elif kind == "fifo":
        os.mkfifo(dsh_home)
        targets = [dsh_home]
    else:
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            with monkeypatch.context() as mp:
                mp.chdir(workspace)
                server.bind(".dsh-home")
        finally:
            server.close()
        targets = [dsh_home]
    before = {
        str(path): (
            (
                path.lstat().st_uid,
                path.lstat().st_gid,
                stat.S_IMODE(path.lstat().st_mode),
            )
            if os.path.lexists(path)
            else None,
            (
                path.read_text(encoding="utf-8")
                if path.is_file() and not path.is_symlink()
                else None
            ),
        )
        for path in targets
    }
    dsh_state = (
        stat.S_IFMT(dsh_home.lstat().st_mode),
        stat.S_IMODE(dsh_home.lstat().st_mode),
    )
    with pytest.raises(WorkspaceError):
        service.ensure_dsh_home(session_id)
    assert (
        stat.S_IFMT(dsh_home.lstat().st_mode),
        stat.S_IMODE(dsh_home.lstat().st_mode),
    ) == dsh_state
    for path_text, state in before.items():
        path = Path(path_text)
        if os.path.lexists(path):
            current = (
                (
                    path.lstat().st_uid,
                    path.lstat().st_gid,
                    stat.S_IMODE(path.lstat().st_mode),
                ),
                (
                    path.read_text(encoding="utf-8")
                    if path.is_file() and not path.is_symlink()
                    else None
                ),
            )
            assert current == state, path_text
    if kind == "fifo":
        assert stat.S_ISFIFO(dsh_home.lstat().st_mode)
    elif kind == "socket":
        assert stat.S_ISSOCK(dsh_home.lstat().st_mode)
    elif kind.endswith("symlink"):
        assert dsh_home.is_symlink()


@pytest.mark.parametrize("race", ["real_dir", "symlink", "missing"])
def test_ensure_dsh_home_creation_race_branches(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    race: str,
) -> None:
    """A creation race re-lstats and returns a real dir or raises safely."""
    service = WorkspaceService(
        data_dir=tmp_path / "data", template_dir=DEFAULT_TEMPLATE_DIR
    )
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = workspace / ".dsh-home"
    outside = tmp_path / "outside-race-target"
    outside.mkdir(mode=0o750)
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("outside", encoding="utf-8")
    original_lstat = workspace_module._lstat_dsh_home  # noqa: SLF001
    calls = {"count": 0}

    def racing_lstat(path: Path) -> os.stat_result | None:
        calls["count"] += 1
        if path == dsh_home and calls["count"] == 1:
            if race == "real_dir":
                dsh_home.mkdir(mode=0o700)
            elif race == "symlink":
                dsh_home.symlink_to(outside, target_is_directory=True)
            return None
        return original_lstat(path)

    monkeypatch.setattr(workspace_module, "_lstat_dsh_home", racing_lstat)
    if race == "missing":
        real_mkdir = Path.mkdir

        def racing_mkdir(
            self: Path,
            mode: int = 0o777,
            parents: bool = False,
            exist_ok: bool = False,
        ) -> None:
            if self == dsh_home:
                raise FileExistsError(17, "simulated race", str(self))
            real_mkdir(self, mode=mode, parents=parents, exist_ok=exist_ok)

        monkeypatch.setattr(Path, "mkdir", racing_mkdir)

    if race == "real_dir":
        assert service.ensure_dsh_home(session_id) == dsh_home
        assert dsh_home.is_dir() and not dsh_home.is_symlink()
        assert calls["count"] == 2
    elif race == "symlink":
        with pytest.raises(WorkspaceError) as exc_info:
            service.ensure_dsh_home(session_id)
        assert str(exc_info.value) == "The Harness home path is invalid."
        assert dsh_home.is_symlink()
        assert sentinel.read_text(encoding="utf-8") == "outside"
        assert stat.S_IMODE(outside.stat().st_mode) == 0o750
        assert calls["count"] == 2
    else:
        with pytest.raises(WorkspaceError) as exc_info:
            service.ensure_dsh_home(session_id)
        assert str(exc_info.value) == "The Harness home path is invalid."
        assert not os.path.lexists(dsh_home)
        assert calls["count"] == 2


def test_ensure_dsh_home_lstat_oserror_surfaces_safe_error(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    """PermissionError while lstat-ing .dsh-home maps to a safe WorkspaceError."""
    service = WorkspaceService(
        data_dir=tmp_path / "data", template_dir=DEFAULT_TEMPLATE_DIR
    )
    session_id = uuid.uuid4()
    workspace = service.create_session_workspace(session_id)
    dsh_home = workspace / ".dsh-home"
    original_lstat = os.lstat

    def failing_lstat(path: Any) -> os.stat_result:
        if Path(path) == dsh_home:
            raise PermissionError(13, "denied", str(path))
        return original_lstat(path)

    monkeypatch.setattr(workspace_module.os, "lstat", failing_lstat)
    with pytest.raises(WorkspaceError) as exc_info:
        service.ensure_dsh_home(session_id)
    assert str(exc_info.value) == "The Harness home path is not accessible."


def test_workspace_path_rejects_symlink_escape(tmp_path: Path) -> None:
    """A symlinked workspace pointing outside the data dir is rejected."""
    data_dir = tmp_path / "data"
    outside = tmp_path / "outside"
    workspaces = data_dir / "workspaces"
    workspaces.mkdir(parents=True)
    outside.mkdir()
    session_id = uuid.uuid4()
    (workspaces / str(session_id)).symlink_to(outside)

    service = WorkspaceService(data_dir=data_dir, template_dir=DEFAULT_TEMPLATE_DIR)
    with pytest.raises(WorkspaceError):
        service.workspace_path(session_id)
    with pytest.raises(WorkspaceError):
        service.create_session_workspace(session_id)
