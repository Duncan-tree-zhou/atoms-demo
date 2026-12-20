"""Safe idempotent filesystem cleanup helpers for staged session deletion.

All artifact paths are derived from a validated canonical session UUID and a
trusted data directory. Direct session artifacts are resolved as single path
components under fixed roots (never from client-supplied strings), roots must
be real directories (not symlinks), and every removal uses ``lstat`` so a
symlink or file planted at an artifact path is unlinked itself rather than
followed. Missing roots or entries count as success, making every step
idempotent and retry-safe.
"""

import logging
import shutil
import stat
import uuid
from collections.abc import Sequence
from pathlib import Path

from atoms_backend.services.published_aliases import (
    PublishedAliasError,
    remove_alias_mappings,
)
from atoms_backend.services.workspace import WorkspaceService

logger = logging.getLogger(__name__)

# Must match atoms_backend.worker.publish.PUBLISH_BACKUP_DIRNAME.
PUBLISH_BACKUP_DIRNAME = ".publish-backups"


class DeletionStorageError(RuntimeError):
    """Raised when session artifacts cannot be removed safely."""


def remove_published_site(
    workspace: WorkspaceService,
    session_id: uuid.UUID,
    *,
    route_names: Sequence[str] = (),
) -> None:
    """Remove ``published/<id>`` and all alias mappings so the site is offline.

    Missing paths are a no-op. A file or symlink planted at the artifact path
    is unlinked without following it; real default session snapshots are never
    removed by alias cleanup.
    """
    target = _direct_child(workspace.published_root(), str(session_id))
    if target is not None:
        _remove_entry(target)
    _remove_alias_mappings(workspace, session_id, route_names)


def remove_session_files(
    workspace: WorkspaceService,
    session_id: uuid.UUID,
    *,
    route_names: Sequence[str] = (),
) -> None:
    """Remove every session-owned workspace, storage, staging, publish artifact.

    Covers ``workspaces/<id>``, ``staging/<id>``, website data
    ``session-storage/<id>/`` (all collection files), publish backups
    ``staging/.publish-backups/<id>.json`` plus temp siblings
    ``staging/.publish-backups/.<id>.json.tmp-*``, and stale published-swap
    siblings ``published/.<id>.old-*``.
    """
    session_name = str(session_id)
    for root in (
        workspace.workspaces_root(),
        workspace.session_storage_root(),
        workspace.staging_root(),
    ):
        target = _direct_child(root, session_name)
        if target is not None:
            _remove_entry(target)
    _remove_backup_entries(workspace, session_name)
    _remove_published_swap_siblings(workspace, session_name)
    _remove_alias_mappings(workspace, session_id, route_names)


def remove_residual_files(
    workspace: WorkspaceService,
    session_id: uuid.UUID,
    *,
    route_names: Sequence[str] = (),
) -> None:
    """Best-effort idempotent residual artifact cleanup for final delete."""
    remove_published_site(workspace, session_id, route_names=route_names)
    remove_session_files(workspace, session_id, route_names=route_names)


def _remove_alias_mappings(
    workspace: WorkspaceService,
    session_id: uuid.UUID,
    route_names: Sequence[str],
) -> None:
    """Remove alias symlink mappings for a session, path-safely."""
    try:
        remove_alias_mappings(
            workspace.published_root(),
            str(session_id),
            route_names,
        )
    except PublishedAliasError as exc:
        raise DeletionStorageError(
            "Could not remove published alias mappings.",
        ) from exc


def _validate_component(name: str) -> None:
    """Reject empty, traversal, or separator-bearing artifact names."""
    if not name or name in {".", ".."} or "/" in name or "\\" in name:
        raise DeletionStorageError("Invalid session artifact name.")


def _inspect_directory(root: Path, label: str) -> list[Path] | None:
    """Return directory entries, or None when the directory is missing."""
    try:
        info = root.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DeletionStorageError(f"Could not inspect the {label}.") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise DeletionStorageError(f"The {label} is not a directory.")
    try:
        return list(root.iterdir())
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DeletionStorageError(f"Could not list the {label}.") from exc


def _direct_child(root: Path, name: str) -> Path | None:
    """Resolve one validated direct child under a real directory root."""
    _validate_component(name)
    try:
        info = root.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DeletionStorageError("Could not inspect a cleanup root.") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise DeletionStorageError("A cleanup root is not a directory.")
    return root / name


def _remove_entry(path: Path) -> None:
    """Remove one file, symlink, or directory tree without following links."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise DeletionStorageError("Could not inspect a cleanup target.") from exc
    try:
        if stat.S_ISDIR(info.st_mode):
            shutil.rmtree(path)
        else:
            # Regular file, symlink (including dangling), or special entry:
            # unlink the entry itself and never follow it.
            path.unlink(missing_ok=True)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise DeletionStorageError("Could not remove a cleanup target.") from exc


def _remove_backup_entries(workspace: WorkspaceService, session_name: str) -> None:
    """Remove a session's publish backup file and temp siblings."""
    staging_root = workspace.staging_root()
    backups_root = _direct_child(staging_root, PUBLISH_BACKUP_DIRNAME)
    if backups_root is None:
        return
    entries = _inspect_directory(backups_root, "publish backup directory")
    if entries is None:
        return
    exact_name = f"{session_name}.json"
    temp_prefix = f".{session_name}.json.tmp-"
    for entry in entries:
        if entry.name == exact_name or entry.name.startswith(temp_prefix):
            _remove_entry(entry)


def _remove_published_swap_siblings(
    workspace: WorkspaceService,
    session_name: str,
) -> None:
    """Remove stale published-swap backups for one session."""
    published_root = workspace.published_root()
    entries = _inspect_directory(published_root, "published root")
    if entries is None:
        return
    old_prefix = f".{session_name}.old-"
    for entry in entries:
        if entry.name.startswith(old_prefix):
            _remove_entry(entry)
