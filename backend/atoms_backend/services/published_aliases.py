"""Safe filesystem mappings for custom published-site route aliases.

Aliases are represented as relative symlinks directly under the backend-owned
``data/published/`` root, pointing at the canonical ``<session-id>`` snapshot
directory (``published/<alias> -> <session-id>``). The existing Caddy
``handle_path /p/*`` static root serves them unchanged; no proxy configuration
is needed. All mutations validate real directories, ownership, and entry types
without following symlinks, are serialized by one process-wide alias mutation
lock, re-check symlink identity immediately before unlinking, and roll back
partial filesystem changes on error without clobbering another session's
mapping.
"""

import asyncio
import contextlib
import logging
import os
import stat
import threading
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from atoms_backend.services.route_names import (
    is_canonical_session_id,
    is_route_name_style,
)

logger = logging.getLogger(__name__)

PUBLISHED_ROOT_DIR_MODE_BITS = 0o700
SNAPSHOT_DIR_MODE_BITS = 0o700
ALIAS_CANCEL_WAIT_SECONDS = 12.0
ALIAS_ROLLBACK_CANCEL_WAIT_SECONDS = 12.0
# Serializes every symlink mutation/cleanup under data/published/ in this
# backend process. The backend runs one uvicorn worker per the deployment
# baseline; alias operations are short, synchronous, and never hold this lock
# across network/DB awaits.
_ALIAS_MUTATION_LOCK = threading.RLock()


class PublishedAliasError(RuntimeError):
    """Raised when alias mappings cannot be updated or removed safely."""


class PublishedAliasConflictError(PublishedAliasError):
    """Raised when a route alias path is occupied by a non-alias entry."""


@dataclass(frozen=True, slots=True)
class _AliasOperation:
    """One planned/already-applied alias filesystem change for rollback."""

    path: Path
    created_target: str | None
    previous_target: str | None


@dataclass(slots=True)
class AliasSyncRollback:
    """Ordered filesystem operations recorded for exact rollback."""

    operations: list[_AliasOperation] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _AliasSyncPlan:
    """Validated alias mutation plan computed while holding the alias lock."""

    creates: tuple[Path, ...]
    replacements: tuple[tuple[Path, str], ...]
    removals: tuple[tuple[Path, str], ...]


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


def _owned_symlink_target(path: Path, euid: int) -> str | None:
    """Return a backend-owned symlink's target, or None if absent/not ours."""
    info = _lstat(path)
    if info is None or not stat.S_ISLNK(info.st_mode) or info.st_uid != euid:
        return None
    try:
        return str(path.readlink())
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PublishedAliasError("Could not inspect a published alias.") from exc


def _unlink_symlink_if_target(
    path: Path,
    expected_target: str,
    *,
    euid: int,
) -> bool:
    """Re-check a symlink's identity and unlink it only if target matches."""
    info = _lstat(path)
    if info is None or not stat.S_ISLNK(info.st_mode) or info.st_uid != euid:
        return False
    try:
        target = str(path.readlink())
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise PublishedAliasError("Could not inspect a published alias.") from exc
    if target != expected_target:
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise PublishedAliasError("Could not remove a published alias.") from exc
    return True


def _plan_alias_changes(  # noqa: C901, PLR0912
    published_root: Path,
    canonical: str,
    names: list[str],
) -> _AliasSyncPlan | None:
    """Validate and plan all alias links/removals for one session."""
    root_info = _require_real_directory(
        published_root,
        label="published root",
        required_mode_bits=PUBLISHED_ROOT_DIR_MODE_BITS,
    )
    if root_info is None:
        return None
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
        if not stat.S_ISLNK(info.st_mode):
            raise PublishedAliasConflictError(
                "The alias path is occupied by an existing file or directory.",
            )
        if info.st_uid != euid:
            raise PublishedAliasConflictError(
                "An existing alias mapping is not backend-owned.",
            )
        try:
            target = str(alias_path.readlink())
        except OSError as exc:
            raise PublishedAliasError(
                "Could not inspect a published alias.",
            ) from exc
        if target == canonical:
            continue
        if is_canonical_session_id(target):
            replacements.append((alias_path, target))
            continue
        raise PublishedAliasConflictError(
            "The alias path is occupied by an unsafe symlink.",
        )
    removals: list[tuple[Path, str]] = []
    try:
        with os.scandir(published_root) as entries:
            for entry in entries:
                if entry.name in desired_set or not is_route_name_style(entry.name):
                    continue
                try:
                    scan_target = _owned_symlink_target(Path(entry.path), euid)
                except PublishedAliasError:
                    continue
                if scan_target == canonical:
                    removals.append((Path(entry.path), scan_target))
    except OSError as exc:
        raise PublishedAliasError(
            "Could not inspect published alias mappings.",
        ) from exc
    return _AliasSyncPlan(
        creates=tuple(creates),
        replacements=tuple(replacements),
        removals=tuple(removals),
    )


def _apply_alias_plan(  # noqa: C901
    canonical: str,
    plan: _AliasSyncPlan,
) -> AliasSyncRollback:
    """Apply a validated plan under the alias lock with identity rechecks."""
    rollback = AliasSyncRollback()
    euid = os.geteuid()
    try:
        for path, previous in plan.removals:
            if _unlink_symlink_if_target(path, previous, euid=euid):
                rollback.operations.append(
                    _AliasOperation(
                        path=path,
                        created_target=None,
                        previous_target=previous,
                    ),
                )
        for path, previous in plan.replacements:
            current = _owned_symlink_target(path, euid)
            if current == previous:
                rollback.operations.append(
                    _AliasOperation(
                        path=path,
                        created_target=canonical,
                        previous_target=previous,
                    ),
                )
                if not _unlink_symlink_if_target(path, previous, euid=euid):
                    raise PublishedAliasConflictError(
                        "The alias path changed during sync.",
                    )
                path.symlink_to(canonical)
            elif current is None:
                rollback.operations.append(
                    _AliasOperation(
                        path=path,
                        created_target=canonical,
                        previous_target=None,
                    ),
                )
                path.symlink_to(canonical)
            else:
                raise PublishedAliasConflictError(
                    "The alias path changed during sync.",
                )
        for path in plan.creates:
            if _lstat(path) is not None:
                raise PublishedAliasConflictError(
                    "The alias path is now occupied.",
                )
            rollback.operations.append(
                _AliasOperation(
                    path=path,
                    created_target=canonical,
                    previous_target=None,
                ),
            )
            path.symlink_to(canonical)
    except OSError as exc:
        _rollback_alias_sync_locked(rollback)
        raise PublishedAliasError("Could not update published alias mappings.") from exc
    except PublishedAliasError:
        _rollback_alias_sync_locked(rollback)
        raise
    return rollback


def sync_alias_mappings(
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
    with _ALIAS_MUTATION_LOCK:
        plan = _plan_alias_changes(published_root, canonical, names)
        if plan is None:
            return AliasSyncRollback()
        return _apply_alias_plan(canonical, plan)


def _rollback_alias_sync_locked(rollback: AliasSyncRollback) -> None:
    """Undo recorded operations only when paths still match our identities."""
    euid = os.geteuid()
    for operation in reversed(rollback.operations):
        path = operation.path
        try:
            if operation.created_target is not None:
                current = _owned_symlink_target(path, euid)
                if current == operation.created_target:
                    path.unlink()
            if operation.previous_target is not None and _lstat(path) is None:
                path.symlink_to(operation.previous_target)
        except (OSError, PublishedAliasError):
            logger.warning(
                "Published alias rollback failed: event=alias_rollback_failed",
            )
    rollback.operations.clear()


def rollback_alias_sync(rollback: AliasSyncRollback) -> None:
    """Undo computed alias mapping changes best-effort (reverse order)."""
    if not rollback.operations:
        return
    with _ALIAS_MUTATION_LOCK:
        _rollback_alias_sync_locked(rollback)


def _collect_alias_removal_candidates(
    published_root: Path,
    canonical: str,
    route_names: Iterable[str],
) -> list[Path]:
    """Find backend-owned alias symlinks that currently point at the session."""
    euid = os.geteuid()
    candidates: set[Path] = set()
    for name in route_names:
        if not isinstance(name, str) or not is_route_name_style(name):
            continue
        alias_path = published_root / name
        if _owned_symlink_target(alias_path, euid) == canonical:
            candidates.add(alias_path)
    try:
        with os.scandir(published_root) as entries:
            for entry in entries:
                if not is_route_name_style(entry.name):
                    continue
                try:
                    target = _owned_symlink_target(Path(entry.path), euid)
                except PublishedAliasError:
                    continue
                if target == canonical:
                    candidates.add(Path(entry.path))
    except OSError as exc:
        raise PublishedAliasError(
            "Could not inspect published alias mappings.",
        ) from exc
    return sorted(candidates, key=str)


def remove_alias_mappings(
    published_root: Path,
    session_id: str,
    route_names: Iterable[str] = (),
) -> None:
    """Remove every alias symlink for a session (idempotent, no-follow).

    The scan and each unlink run under the shared alias mutation lock, and
    every candidate is re-checked immediately before unlink so a concurrent
    config claim by another session can never have its symlink removed. Real
    directories/files (including default session snapshots) are never removed.
    """
    canonical = _canonical_session_id(session_id)
    with _ALIAS_MUTATION_LOCK:
        root_info = _lstat(published_root)
        if root_info is None:
            return
        if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
            raise PublishedAliasError("The published root is not a directory.")
        if root_info.st_uid != os.geteuid():
            raise PublishedAliasError("The published root ownership is invalid.")
        euid = os.geteuid()
        candidates = _collect_alias_removal_candidates(
            published_root,
            canonical,
            route_names,
        )
        for path in candidates:
            _unlink_symlink_if_target(path, canonical, euid=euid)


ALIAS_CANCEL_WAIT_SECONDS = 12.0
ALIAS_ROLLBACK_CANCEL_WAIT_SECONDS = 12.0


async def await_task_cancellation_safe[T](
    task: asyncio.Task[T],
    *,
    timeout_seconds: float,
    timeout_event: str,
) -> tuple[bool, T | None]:
    """Await an in-flight cleanup task even if the caller is cancelled.

    Returns ``(True, result)`` when the task completed successfully within the
    bound, otherwise ``(False, None)`` after cancelling the waiting task on
    timeout or when the underlying task raised/was cancelled. In-flight
    ``asyncio.to_thread`` work cannot be killed by asyncio, so the wait is
    bounded and a safe structured event is logged if it does not finish.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    while not task.done():
        remaining = deadline - loop.time()
        if remaining <= 0:
            logger.error("%s", timeout_event)
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
            return False, None
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=remaining)
        except asyncio.CancelledError:
            continue
        except TimeoutError:
            continue
        except Exception:
            return False, None
    if task.cancelled():
        return False, None
    try:
        return True, task.result()
    except Exception:
        return False, None


async def rollback_alias_changes_cancellation_safe(
    alias_rollback: AliasSyncRollback | None,
) -> None:
    """Run alias filesystem rollback off-loop without losing it to cancel."""
    if alias_rollback is None or not alias_rollback.operations:
        return
    task: asyncio.Task[None] = asyncio.create_task(
        asyncio.to_thread(rollback_alias_sync, alias_rollback),
    )
    await await_task_cancellation_safe(
        task,
        timeout_seconds=ALIAS_ROLLBACK_CANCEL_WAIT_SECONDS,
        timeout_event=(
            "Published alias rollback timed out during cancellation: "
            "event=alias_rollback_cancel_timeout"
        ),
    )


async def rollback_session_cancellation_safe(db_session: Any) -> None:
    """Roll back a request DB session even if cancellation arrives again."""
    task: asyncio.Task[None] = asyncio.create_task(db_session.rollback())
    await await_task_cancellation_safe(
        task,
        timeout_seconds=ALIAS_CANCEL_WAIT_SECONDS,
        timeout_event=(
            "Request DB rollback timed out during cancellation: "
            "event=db_rollback_cancel_timeout"
        ),
    )


__all__ = [
    "ALIAS_CANCEL_WAIT_SECONDS",
    "ALIAS_ROLLBACK_CANCEL_WAIT_SECONDS",
    "AliasSyncRollback",
    "PublishedAliasConflictError",
    "PublishedAliasError",
    "await_task_cancellation_safe",
    "remove_alias_mappings",
    "rollback_alias_changes_cancellation_safe",
    "rollback_alias_sync",
    "rollback_session_cancellation_safe",
    "sync_alias_mappings",
]
