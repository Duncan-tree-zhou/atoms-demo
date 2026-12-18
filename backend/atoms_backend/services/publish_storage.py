"""Safe filesystem swap helpers for publishing staged site snapshots."""

import contextlib
import logging
import os
import secrets
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

PUBLISHED_DIR_MODE = 0o755
PUBLISHED_FILE_MODE = 0o644
BACKUP_TOKEN_BYTES = 8


class PublishStorageError(RuntimeError):
    """Raised when a staged site cannot be verified or swapped safely."""


@dataclass(slots=True)
class PublishedSwap:
    """State of an in-progress staged-to-published swap."""

    published_path: Path
    backup_path: Path | None = None


def cleanup_path(path: Path) -> None:
    """Remove a file, symlink, or directory tree if it exists."""
    try:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.is_dir():
            shutil.rmtree(path)
    except FileNotFoundError:
        return


def cleanup_staging_path(staging_path: Path) -> None:
    """Remove a session's staging directory (or unexpected symlink/file)."""
    if staging_path.is_symlink():
        with contextlib.suppress(OSError):
            staging_path.unlink(missing_ok=True)
        return
    cleanup_path(staging_path)


def verify_staged_site(staging_path: Path) -> None:
    """Require the staging directory and its index.html to be real entries."""
    try:
        staging_info = staging_path.lstat()
    except OSError as exc:
        raise PublishStorageError("The staged site directory is missing.") from exc
    if not stat.S_ISDIR(staging_info.st_mode):
        raise PublishStorageError("The staged site path is not a directory.")
    index_path = staging_path / "index.html"
    try:
        index_info = index_path.lstat()
    except OSError as exc:
        raise PublishStorageError("The staged site is missing index.html.") from exc
    if not stat.S_ISREG(index_info.st_mode):
        raise PublishStorageError("The staged index.html is not a regular file.")


def _restore_backup(
    published_path: Path,
    backup_path: Path | None,
) -> None:
    """Restore a moved-aside published snapshot if one exists."""
    if backup_path is None:
        return
    try:
        backup_path.rename(published_path)
    except OSError:
        logger.error("Could not restore previous published snapshot")


def _make_world_readable(root: Path) -> None:
    """Set directories to 0755 and regular files to 0644 for the proxy."""
    if root.is_symlink() or not root.is_dir():
        raise PublishStorageError("The published site path is invalid.")
    root.chmod(PUBLISHED_DIR_MODE)
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        root_path = Path(dirpath)
        for name in dirnames:
            child = root_path / name
            info = child.lstat()
            if not stat.S_ISDIR(info.st_mode):
                raise PublishStorageError("Published tree contains a symlink.")
            child.chmod(PUBLISHED_DIR_MODE)
        for name in filenames:
            child = root_path / name
            info = child.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise PublishStorageError("Published tree contains a symlink.")
            child.chmod(PUBLISHED_FILE_MODE)


def _rollback_swap(published_path: Path, backup_path: Path | None) -> None:
    """Remove the new published tree and restore the previous snapshot."""
    with contextlib.suppress(OSError):
        cleanup_path(published_path)
    _restore_backup(published_path, backup_path)


def replace_published_from_staging(
    *,
    staging_path: Path,
    published_path: Path,
    published_root: Path,
) -> PublishedSwap:
    """Atomically replace published/<id>/ with the staged snapshot.

    The previous snapshot is moved to a temporary sibling (remaining readable
    until the new snapshot is in place) and retained in the returned swap until
    :func:`commit_published_swap` or :func:`rollback_published_swap`.
    """
    verify_staged_site(staging_path)
    if published_root.is_symlink():
        raise PublishStorageError("The published root is invalid.")
    try:
        published_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise PublishStorageError("Could not prepare the published root.") from exc
    if not published_root.is_dir():
        raise PublishStorageError("The published root is not a directory.")
    with contextlib.suppress(OSError):
        published_root.chmod(PUBLISHED_DIR_MODE)
    backup_path: Path | None = None
    if published_path.exists() or published_path.is_symlink():
        token = secrets.token_hex(BACKUP_TOKEN_BYTES)
        backup_path = published_root / f".{published_path.name}.old-{token}"
        try:
            published_path.rename(backup_path)
        except OSError as exc:
            raise PublishStorageError(
                "Could not move the previous published site.",
            ) from exc
    try:
        staging_path.rename(published_path)
    except OSError as exc:
        _restore_backup(published_path, backup_path)
        raise PublishStorageError("Could not move the staged site into place.") from exc
    try:
        _make_world_readable(published_path)
    except (OSError, PublishStorageError) as exc:
        _rollback_swap(published_path, backup_path)
        if isinstance(exc, PublishStorageError):
            raise
        raise PublishStorageError(
            "Could not set published site permissions.",
        ) from exc
    return PublishedSwap(published_path=published_path, backup_path=backup_path)


def rollback_published_swap(swap: PublishedSwap) -> None:
    """Restore the previous published snapshot after a failed publish."""
    _rollback_swap(swap.published_path, swap.backup_path)
    swap.backup_path = None


def commit_published_swap(swap: PublishedSwap) -> None:
    """Delete the retained previous snapshot after a successful publish."""
    if swap.backup_path is None:
        return
    try:
        cleanup_path(swap.backup_path)
    except OSError:
        logger.warning("Could not remove previous published snapshot")
    swap.backup_path = None
