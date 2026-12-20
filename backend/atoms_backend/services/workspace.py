"""Trusted session workspace path and initialization helpers."""

import json
import os
import shutil
import stat
import uuid
from pathlib import Path

from atoms_backend.constants import (
    APP_DIRNAME,
    DSH_HOME_DIRNAME,
    LOGS_DIRNAME,
    PUBLISH_INITIAL_REQUIREMENTS,
    PUBLISH_METADATA_FILENAME,
    REQUIREMENTS_FILENAME,
)
from atoms_backend.settings import settings

TEMPLATE_IGNORE_PATTERNS = (
    "node_modules",
    "dist",
    ".git",
    "__pycache__",
    ".DS_Store",
)
APP_TREE_DIR_MODE = 0o755
APP_TREE_FILE_MODE = 0o644
APP_TREE_EXECUTABLE_FILE_MODE = 0o755


def ensure_app_tree_writable(app_dir: Path) -> None:  # noqa: C901
    """Normalize an app/ tree so its session owner can read and write it.

    The copied template or a legacy workspace may contain read-only or
    unreadable modes (including 000 directories under app/); the per-session
    Harness/build child owns the tree but needs owner-writable directories and
    files to work and build. Directories are normalized top-down to 0755 so a
    damaged mode cannot hide nested entries, regular non-executable files
    become 0644, and executable files keep their owner-executable bit (0755).
    Symlinks and special files are not followed or modified. Missing or
    non-directory app/ paths are a no-op so callers can preserve the publish
    validation contract. Unreadable directories or files are surfaced as
    ``OSError`` instead of silently skipped.
    """
    try:
        root_info = app_dir.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        return
    pending = [app_dir]
    while pending:
        current = pending.pop()
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            continue
        current_mode = stat.S_IMODE(info.st_mode)
        if current_mode != APP_TREE_DIR_MODE:
            current.chmod(APP_TREE_DIR_MODE)
        with os.scandir(current) as entries:
            names = sorted(entry.name for entry in entries)
        for name in names:
            child = current / name
            try:
                child_info = child.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(child_info.st_mode):
                continue
            if stat.S_ISDIR(child_info.st_mode):
                pending.append(child)
                continue
            if not stat.S_ISREG(child_info.st_mode):
                continue
            child_mode = stat.S_IMODE(child_info.st_mode)
            target_mode = (
                APP_TREE_EXECUTABLE_FILE_MODE
                if child_mode & 0o111
                else APP_TREE_FILE_MODE
            )
            if child_mode != target_mode:
                child.chmod(target_mode)


class InvalidSessionIdError(ValueError):
    """Raised when a client-supplied session id is not a valid UUID."""


class WorkspaceError(RuntimeError):
    """Raised when a session workspace cannot be safely created or accessed."""


def encode_publish_metadata(
    *,
    session_id: str,
    published_url: str | None,
    published_at: str | None,
    version: str | None,
) -> str:
    """Encode publish.json content in the frozen field order and format."""
    metadata = {
        "session_id": session_id,
        "published_url": published_url,
        "published_at": published_at,
        "version": version,
    }
    return json.dumps(metadata, separators=(",", ":")) + "\n"


def parse_session_id(value: str) -> uuid.UUID:
    """Parse and validate a session UUID string."""
    if not isinstance(value, str):
        raise InvalidSessionIdError("Session id must be a UUID string.")
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError, TypeError) as exc:
        raise InvalidSessionIdError("Session id must be a valid UUID.") from exc
    return parsed


def _safe_child(base: Path, name: str) -> Path:
    """Join ``base`` and ``name`` while rejecting traversal and symlink escapes."""
    base_resolved = base.resolve()
    candidate = base / name
    candidate_resolved = candidate.resolve()
    if (
        candidate_resolved != base_resolved
        and base_resolved not in candidate_resolved.parents
    ):
        raise WorkspaceError("Resolved path escapes its base directory.")
    return candidate


def _lstat_dsh_home(path: Path) -> os.stat_result | None:
    """Lstat a Harness home path without following links or leaking errors."""
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise WorkspaceError("The Harness home path is not accessible.") from exc


class WorkspaceService:
    """Create and locate per-session workspace, staging, and published paths."""

    def __init__(
        self,
        data_dir: Path | None = None,
        template_dir: Path | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._template_dir = template_dir

    @property
    def data_dir(self) -> Path:
        """Return the configured data directory."""
        return self._data_dir if self._data_dir is not None else settings.data_dir

    @property
    def template_dir(self) -> Path:
        """Return the configured site-starter template directory."""
        return (
            self._template_dir
            if self._template_dir is not None
            else settings.template_dir
        )

    def workspaces_root(self) -> Path:
        """Return the root directory containing all session workspaces."""
        return self.data_dir / "workspaces"

    def staging_root(self) -> Path:
        """Return the root directory containing supervisor staging snapshots."""
        return self.data_dir / "staging"

    def published_root(self) -> Path:
        """Return the root directory containing published static sites."""
        return self.data_dir / "published"

    def session_storage_root(self) -> Path:
        """Return the platform website-data storage root."""
        return self.data_dir / "session-storage"

    def workspace_path(self, session_id: uuid.UUID) -> Path:
        """Derive the workspace path from a validated session UUID."""
        return _safe_child(self.workspaces_root(), str(session_id))

    def staging_path(self, session_id: uuid.UUID) -> Path:
        """Derive the staging path from a validated session UUID."""
        return _safe_child(self.staging_root(), str(session_id))

    def published_path(self, session_id: uuid.UUID) -> Path:
        """Derive the published path from a validated session UUID."""
        return _safe_child(self.published_root(), str(session_id))

    def session_storage_path(self, session_id: uuid.UUID) -> Path:
        """Derive the website-data storage path from a session UUID."""
        return _safe_child(self.session_storage_root(), str(session_id))

    def create_session_workspace(self, session_id: uuid.UUID) -> Path:
        """Create a new session workspace initialized from the site template."""
        template_dir = self.template_dir
        if not template_dir.is_dir():
            raise WorkspaceError("The site starter template directory is missing.")

        workspaces_root = self.workspaces_root()
        workspaces_root.mkdir(parents=True, exist_ok=True)
        workspace = self.workspace_path(session_id)
        if workspace.exists() or workspace.is_symlink():
            raise WorkspaceError("The session workspace already exists.")

        try:
            workspace.mkdir(mode=0o700, parents=False, exist_ok=False)
            (workspace / REQUIREMENTS_FILENAME).write_text(
                PUBLISH_INITIAL_REQUIREMENTS,
                encoding="utf-8",
            )
            self._write_publish_metadata(session_id, workspace)
            (workspace / LOGS_DIRNAME).mkdir(mode=0o700)
            app_dir = _safe_child(workspace, APP_DIRNAME)
            shutil.copytree(
                template_dir,
                app_dir,
                ignore=shutil.ignore_patterns(*TEMPLATE_IGNORE_PATTERNS),
            )
            ensure_app_tree_writable(app_dir)
        except WorkspaceError:
            shutil.rmtree(workspace, ignore_errors=True)
            raise
        except OSError as exc:
            shutil.rmtree(workspace, ignore_errors=True)
            raise WorkspaceError("Could not initialize the session workspace.") from exc
        return workspace

    def ensure_dsh_home(self, session_id: uuid.UUID) -> Path:
        """Ensure the per-session Harness home directory exists with mode 0700.

        ``.dsh-home`` itself must be a real directory: symlinks (even to a
        workspace-local target) and other non-directory entries are rejected
        without following or modifying them.
        """
        workspace = self.workspace_path(session_id)
        if not workspace.is_dir() or workspace.is_symlink():
            raise WorkspaceError("The session workspace does not exist.")
        dsh_home = workspace / DSH_HOME_DIRNAME
        info = _lstat_dsh_home(dsh_home)
        if info is None:
            try:
                dsh_home.mkdir(mode=0o700, exist_ok=False)
            except FileExistsError:
                info = _lstat_dsh_home(dsh_home)
                if info is None:
                    raise WorkspaceError("The Harness home path is invalid.") from None
            except OSError as exc:
                raise WorkspaceError(
                    "Could not prepare the Harness home directory.",
                ) from exc
            else:
                return dsh_home
        if info is not None:
            if stat.S_ISLNK(info.st_mode):
                raise WorkspaceError("The Harness home path is invalid.")
            if not stat.S_ISDIR(info.st_mode):
                raise WorkspaceError("The Harness home path is not a directory.")
        return dsh_home

    @staticmethod
    def _write_publish_metadata(session_id: uuid.UUID, workspace: Path) -> None:
        """Write the unpublished publish.json baseline."""
        (workspace / PUBLISH_METADATA_FILENAME).write_text(
            encode_publish_metadata(
                session_id=str(session_id),
                published_url=None,
                published_at=None,
                version=None,
            ),
            encoding="utf-8",
        )
