"""Safe filesystem mappings for custom published-site route aliases.

Aliases are represented as relative symlinks directly under the backend-owned
``data/published/`` root, pointing at the canonical ``<session-id>`` snapshot
directory (``published/<alias> -> <session-id>``). The existing Caddy
``handle_path /p/*`` static root serves them unchanged; no proxy configuration
is needed. All mutations validate real directories, ownership, and entry types
without following symlinks and roll back partial filesystem changes on error.
"""

import logging
import os
import stat
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from atoms_backend.services.route_names import (
    is_canonical_session_id,
    is_route_name_style,
)

logger = logging.getLogger(__name__)

PUBLISHED_ROOT_DIR_MODE_BITS = 0o700
SNAPSHOT_DIR_MODE_BITS = 0o700


class PublishedAliasError(RuntimeError):
    """Raised when alias mappings cannot be updated or removed safely."""


class PublishedAliasConflictError(PublishedAliasError):
    """Raised when a route alias path is occupied by a non-alias entry."""


@dataclass(slots=True)
class AliasSyncRollback:
    """Ordered filesystem operations recorded for exact rollback."""

    operations: list[tuple[Path, str | None]] = field(default_factory=list)


def _lstat(path: Path) -> os.stat_result | None:
    """Lstat a path without following symlinks, or None when missing."""
    try:
        return os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PublishedAliasError("Could not inspect a published path.") from exc


def _require_real_directory(
    path: Path,
    *,
    label: str,
    required_mode_bits: int,
) -> os.stat_result | None:
    """Validate a backend-owned real directory, or return None if missing."""
    info = _lstat(path)
    if info is None:
        return None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise PublishedAliasError(f"The {label} is not a directory.")
    if info.st_uid != os.geteuid():
        raise PublishedAliasError(f"The {label} ownership is invalid.")
    if (stat.S_IMODE(info.st_mode) & required_mode_bits) != required_mode_bits:
        raise PublishedAliasError(f"The {label} permissions are invalid.")
    return info


def _canonical_session_id(session_id: str) -> str:
    """Return the canonical lowercase UUID string or raise."""
    try:
        parsed = uuid.UUID(session_id)
    except (ValueError, AttributeError, TypeError) as exc:
        raise PublishedAliasError("Invalid session id.") from exc
    canonical = str(parsed)
    if canonical != session_id or not is_canonical_session_id(canonical):
        raise PublishedAliasError("Invalid session id.")
    return canonical


def _snapshot_is_online(published_root: Path, canonical_session_id: str) -> bool:
    """Return whether the session has a real, complete published snapshot."""
    snapshot = published_root / canonical_session_id
    info = _require_real_directory(
        snapshot,
        label="published snapshot",
        required_mode_bits=SNAPSHOT_DIR_MODE_BITS,
    )
    if info is None:
        return False
    index_info = _lstat(snapshot / "index.html")
    if index_info is None:
        return False
    if stat.S_ISLNK(index_info.st_mode) or not stat.S_ISREG(index_info.st_mode):
        raise PublishedAliasError("The published index is invalid.")
    return True


def sync_alias_mappings(  # noqa: C901, PLR0912, PLR0915
    published_root: Path,
    session_id: str,
    route_names: Sequence[str],
) -> AliasSyncRollback:
    """Reconcile alias symlinks for one session with its configured names.

    When the session has no online published snapshot, desired aliases are
    empty and any stale alias symlinks for the session are removed. Any
    non-alias filesystem entry (real directory/file or unsafe symlink) at a
    desired alias path raises :class:`PublishedAliasConflictError` without
    overwriting it or leaving a partial update.
    """
    canonical = _canonical_session_id(session_id)
    names: list[str] = []
    for name in route_names:
        if not isinstance(name, str) or not is_route_name_style(name):
            raise PublishedAliasError("Invalid route name mapping.")
        if name in names:
            raise PublishedAliasError("Duplicate route name mapping.")
        names.append(name)
    root_info = _require_real_directory(
        published_root,
        label="published root",
        required_mode_bits=PUBLISHED_ROOT_DIR_MODE_BITS,
    )
    rollback = AliasSyncRollback()
    if root_info is None:
        return rollback
    online = _snapshot_is_online(published_root, canonical)
    desired = names if online else []
    desired_set = set(desired)
    euid = os.geteuid()

    creates: list[Path] = []
    replacements: list[tuple[Path, str]] = []
    for name in desired:
        alias_path = published_root / name
        info = _lstat(alias_path)
        if info is None:
            creates.append(alias_path)
            continue
        if stat.S_ISLNK(info.st_mode):
            if info.st_uid != euid:
                raise PublishedAliasConflictError(
                    "An existing alias mapping is not backend-owned.",
                )
            target = str(alias_path.readlink())
            if target == canonical:
                continue
            if is_canonical_session_id(target):
                replacements.append((alias_path, target))
                continue
            raise PublishedAliasConflictError(
                "The alias path is occupied by an unsafe symlink.",
            )
        raise PublishedAliasConflictError(
            "The alias path is occupied by an existing file or directory.",
        )

    removals: list[tuple[Path, str]] = []
    try:
        with os.scandir(published_root) as entries:
            for entry in entries:
                name = entry.name
                if name in desired_set or not is_route_name_style(name):
                    continue
                try:
                    if not entry.is_symlink():
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if info.st_uid != euid:
                        continue
                    target = str(Path(entry.path).readlink())
                except OSError:
                    continue
                if target == canonical:
                    removals.append((Path(entry.path), target))
    except OSError as exc:
        raise PublishedAliasError(
            "Could not inspect published alias mappings.",
        ) from exc

    try:
        for path, previous in removals:
            rollback.operations.append((path, previous))
            path.unlink()
        for path, previous in replacements:
            rollback.operations.append((path, previous))
            path.unlink()
            path.symlink_to(canonical)
        for path in creates:
            rollback.operations.append((path, None))
            path.symlink_to(canonical)
    except OSError as exc:
        rollback_alias_sync(rollback)
        raise PublishedAliasError("Could not update published alias mappings.") from exc
    return rollback


def rollback_alias_sync(rollback: AliasSyncRollback) -> None:
    """Undo computed alias mapping changes best-effort (reverse order)."""
    for path, previous in reversed(rollback.operations):
        try:
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning(
                "Published alias rollback failed: event=alias_rollback_failed",
            )
            continue
        if previous is not None:
            try:
                path.symlink_to(previous)
            except OSError:
                logger.warning(
                    "Published alias rollback failed: event=alias_rollback_failed",
                )
    rollback.operations.clear()


def remove_alias_mappings(  # noqa: C901, PLR0912
    published_root: Path,
    session_id: str,
    route_names: Iterable[str] = (),
) -> None:
    """Remove every alias symlink for a session (idempotent, no-follow).

    Scans route-name-shaped symlink entries whose target is the session
    snapshot directory, and also unlinks symlinks at the provided configured
    route names. Real directories/files (including default session snapshots)
    are never removed.
    """
    canonical = _canonical_session_id(session_id)
    root_info = _lstat(published_root)
    if root_info is None:
        return
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise PublishedAliasError("The published root is not a directory.")
    if root_info.st_uid != os.geteuid():
        raise PublishedAliasError("The published root ownership is invalid.")
    candidates: set[Path] = set()
    for name in route_names:
        if not isinstance(name, str) or not is_route_name_style(name):
            continue
        alias_path = published_root / name
        info = _lstat(alias_path)
        if info is not None and stat.S_ISLNK(info.st_mode):
            candidates.add(alias_path)
    try:
        with os.scandir(published_root) as entries:
            for entry in entries:
                if not is_route_name_style(entry.name):
                    continue
                try:
                    if not entry.is_symlink():
                        continue
                    target = str(Path(entry.path).readlink())
                except OSError:
                    continue
                if target == canonical:
                    candidates.add(Path(entry.path))
    except OSError as exc:
        raise PublishedAliasError(
            "Could not inspect published alias mappings.",
        ) from exc
    for path in sorted(candidates, key=str):
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise PublishedAliasError(
                "Could not remove published alias mappings.",
            ) from exc


__all__ = [
    "AliasSyncRollback",
    "PublishedAliasConflictError",
    "PublishedAliasError",
    "remove_alias_mappings",
    "rollback_alias_sync",
    "sync_alias_mappings",
]
