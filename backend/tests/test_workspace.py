"""Tests for session id validation, workspace creation, and template copying."""

import json
import stat
import uuid
from pathlib import Path

import pytest

from atoms_backend.services.workspace import (
    InvalidSessionIdError,
    WorkspaceError,
    WorkspaceService,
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
