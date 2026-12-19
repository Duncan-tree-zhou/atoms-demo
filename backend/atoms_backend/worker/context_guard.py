"""Bounded Harness spill cleanup and durable transcript soft-reset helpers.

These trusted helpers keep the per-session ``.dsh-home`` bounded without
touching workspace source files or durable database history:

* ``dsh-spill-*`` artifacts under ``.dsh-home/tmp`` are removed after every
  execution/planning turn, before turns, and on worker startup/shutdown; the
  tmp directory is recreated safely (mode 0700, never following symlinks) and
  bounded by ``settings.harness_tmp_max_bytes``.
* Durable Harness transcript/subagent state under ``sessions`` and
  ``storages/session_projcache`` is inspected before an execution turn; when it
  exceeds ``settings.harness_durable_state_max_bytes`` the old durable state is
  removed and the session marker cleared so the next Harness turn starts a
  fresh session while the DB history/plan/task context and workspace files stay
  intact.

All filesystem operations are best-effort, never follow symlinks, and log only
safe structured sizes/thresholds/session identifiers (never prompts, secrets,
or PII).
"""

import contextlib
import logging
import os
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from atoms_backend.constants import DSH_HOME_DIRNAME
from atoms_backend.services.workspace import (
    WorkspaceError,
    WorkspaceService,
    parse_session_id,
)
from atoms_backend.settings import settings
from atoms_backend.worker.isolation import (
    DshHomeOwnership,
    handoff_dsh_home_to_session,
    reclaim_dsh_home_for_supervisor,
)

SPILL_PREFIX = "dsh-spill-"
SESSION_MARKER_FILENAME = ".atoms-session"
_TMP_DIRNAME = "tmp"
_SESSIONS_DIRNAME = "sessions"
_STORAGE_DIRNAME = "storages"
_PROJECTION_CACHE_DIRNAME = "session_projcache"

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TmpCleanupReport:
    """Counts for one ``.dsh-home/tmp`` spill cleanup/bound pass."""

    spill_entries_removed: int = 0
    entries_removed: int = 0
    bytes_removed: int = 0
    remaining_bytes: int = 0
    tmp_recreated: bool = False


@dataclass(frozen=True, slots=True)
class DurableStateReport:
    """Sizes of durable Harness transcript and subagent state."""

    total_bytes: int = 0
    file_count: int = 0
    unreadable_directories: int = 0


@dataclass(frozen=True, slots=True)
class SoftResetReport:
    """Outcome of the pre-turn durable-state bound check."""

    reset: bool
    durable_bytes: int
    threshold_bytes: int
    files_removed: int = 0
    bytes_removed: int = 0


@dataclass(frozen=True, slots=True)
class TurnStateReport:
    """Combined tmp cleanup and durable-state soft-reset report."""

    tmp: TmpCleanupReport
    reset: SoftResetReport


def _is_real_dir(path: Path) -> bool:
    """Return whether path is a real directory (never a symlink)."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)


def _tree_stats(path: Path) -> tuple[int, int, int]:  # noqa: C901
    """Return ``(file_count, total_bytes, unreadable_dirs)`` without following links.

    Unreadable directories are counted rather than treated as empty so durable
    state inspection can surface/warn and fail safe instead of silently
    reporting zero bytes.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return 0, 0, 0
    except OSError:
        return 0, 0, 1
    if stat.S_ISLNK(info.st_mode):
        return 0, 0, 0
    if stat.S_ISDIR(info.st_mode):
        files = 0
        total = 0
        unreadable = [0]

        def _on_error(_error: OSError) -> None:
            unreadable[0] += 1

        for root, dir_names, file_names in os.walk(
            path,
            topdown=True,
            followlinks=False,
            onerror=_on_error,
        ):
            root_path = Path(root)
            dir_names[:] = [
                name for name in dir_names if not (root_path / name).is_symlink()
            ]
            for name in file_names:
                child = root_path / name
                try:
                    child_info = os.lstat(child)
                except OSError:
                    unreadable[0] += 1
                    continue
                if stat.S_ISREG(child_info.st_mode):
                    files += 1
                    total += child_info.st_size
        return files, total, unreadable[0]
    if stat.S_ISREG(info.st_mode):
        return 1, info.st_size, 0
    return 0, 0, 0


def _make_tree_writable(path: Path) -> None:
    """Best-effort owner-writable normalization before removing a tree."""
    try:
        info = os.lstat(path)
    except OSError:
        return
    if stat.S_ISLNK(info.st_mode):
        return
    if stat.S_ISDIR(info.st_mode):
        with contextlib.suppress(OSError):
            path.chmod(0o700)
        with os.scandir(path) as entries:
            children = list(entries)
        for entry in children:
            _make_tree_writable(Path(entry.path))
    elif stat.S_ISREG(info.st_mode):
        with contextlib.suppress(OSError):
            path.chmod(0o600)


def _remove_entry(path: Path) -> tuple[int, int]:
    """Remove a file/symlink/directory without following links.

    Returns ``(files_removed, bytes_removed)`` counted before removal.
    """
    files, size, _unreadable = _tree_stats(path)
    try:
        info = os.lstat(path)
    except OSError:
        return 0, 0
    try:
        if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
            _make_tree_writable(path)
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        return 0, 0
    if os.path.lexists(path):
        return 0, 0
    return files, size


def _ensure_tmp_dir(tmp_dir: Path) -> bool:
    """Ensure ``tmp`` is a real 0700 directory; return whether it was recreated."""
    try:
        info = os.lstat(tmp_dir)
    except FileNotFoundError:
        try:
            tmp_dir.mkdir(mode=0o700, exist_ok=True)
            tmp_dir.chmod(0o700)
        except OSError:
            return False
        return True
    except OSError:
        return False
    if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
        with contextlib.suppress(OSError):
            tmp_dir.chmod(0o700)
        return False
    _remove_entry(tmp_dir)
    try:
        tmp_dir.mkdir(mode=0o700, exist_ok=True)
        tmp_dir.chmod(0o700)
    except OSError:
        return False
    return True


def cleanup_harness_tmp(  # noqa: C901
    dsh_home: Path,
    *,
    max_bytes: int | None = None,
) -> TmpCleanupReport:
    """Remove ``dsh-spill-*`` artifacts and bound ``.dsh-home/tmp`` size.

    Only entries inside the session Harness ``tmp`` directory are touched; the
    durable session/transcript/storages trees and all workspace files are left
    intact. Symlinks are never followed.
    """
    limit = max(1, settings.harness_tmp_max_bytes if max_bytes is None else max_bytes)
    if not _is_real_dir(dsh_home):
        return TmpCleanupReport()
    tmp_dir = dsh_home / _TMP_DIRNAME
    recreated = _ensure_tmp_dir(tmp_dir)
    if not _is_real_dir(tmp_dir):
        return TmpCleanupReport(tmp_recreated=recreated)
    spill_removed = 0
    removed = 0
    bytes_removed = 0
    remaining: list[tuple[float, Path]] = []
    with contextlib.suppress(OSError), os.scandir(tmp_dir) as entries:
        for entry in entries:
            path = Path(entry.path)
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if entry.name.startswith(SPILL_PREFIX):
                _, size = _remove_entry(path)
                if not os.path.lexists(path):
                    removed += 1
                    spill_removed += 1
                    bytes_removed += size
            else:
                remaining.append((info.st_mtime, path))
    remaining.sort(key=lambda item: item[0])
    total = 0
    sizes: dict[Path, int] = {}
    for _, path in remaining:
        _, size, _unreadable = _tree_stats(path)
        sizes[path] = size
        total += size
    for _, path in remaining:
        if total <= limit:
            break
        _, size = _remove_entry(path)
        if not os.path.lexists(path):
            removed += 1
            bytes_removed += size
            total = max(0, total - sizes.get(path, 0))
    _, remaining_bytes, _unreadable = _tree_stats(tmp_dir)
    return TmpCleanupReport(
        spill_entries_removed=spill_removed,
        entries_removed=removed,
        bytes_removed=bytes_removed,
        remaining_bytes=remaining_bytes,
        tmp_recreated=recreated,
    )


def _classify_real_dir(path: Path) -> tuple[bool, bool]:
    """Return ``(is_real_directory, unreadable)`` for a path.

    Missing paths and symlinks are ``(False, False)``; any other lstat error
    (for example EACCES/EPERM when a parent directory is unreadable) is
    reported as unreadable so durable inspection cannot silently treat it as
    absent.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False, False
    except OSError:
        return False, True
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return False, False
    return True, False


def _durable_state_roots(dsh_home: Path) -> tuple[tuple[Path, ...], int]:
    """Return durable roots that are all real directories, plus unreadable count.

    Every intermediate component is lstat-checked so a symlinked ``storages``
    or ``sessions`` (or ``session_projcache``) is never traversed and never
    contributes to the measured or deleted durable state. An unreadable
    intermediate component is counted instead of silently treated as absent.
    """
    dsh_ok, dsh_unreadable = _classify_real_dir(dsh_home)
    if dsh_unreadable:
        return (), 1
    if not dsh_ok:
        return (), 0
    roots: list[Path] = []
    unreadable = 0
    sessions = dsh_home / _SESSIONS_DIRNAME
    sessions_ok, sessions_unreadable = _classify_real_dir(sessions)
    if sessions_unreadable:
        unreadable += 1
    elif sessions_ok:
        roots.append(sessions)
    storages = dsh_home / _STORAGE_DIRNAME
    storages_ok, storages_unreadable = _classify_real_dir(storages)
    if storages_unreadable:
        unreadable += 1
    elif storages_ok:
        projections = storages / _PROJECTION_CACHE_DIRNAME
        proj_ok, proj_unreadable = _classify_real_dir(projections)
        if proj_unreadable:
            unreadable += 1
        elif proj_ok:
            roots.append(projections)
    return tuple(roots), unreadable


def scan_durable_harness_state(dsh_home: Path) -> DurableStateReport:
    """Measure durable Harness transcript/subagent state without following links."""
    total_files = 0
    total_bytes = 0
    roots, unreadable = _durable_state_roots(dsh_home)
    for root in roots:
        files, size, missing = _tree_stats(root)
        total_files += files
        total_bytes += size
        unreadable += missing
    return DurableStateReport(
        total_bytes=total_bytes,
        file_count=total_files,
        unreadable_directories=unreadable,
    )


def _clear_children(directory: Path) -> tuple[int, int]:
    """Remove all children of a real directory, preserving the directory itself."""
    try:
        info = os.lstat(directory)
    except OSError:
        return 0, 0
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return _remove_entry(directory)
    files_removed = 0
    bytes_removed = 0
    with contextlib.suppress(OSError):
        directory.chmod(0o700)
    try:
        with os.scandir(directory) as entries:
            children = [Path(entry.path) for entry in entries]
    except OSError:
        return 0, 0
    for child in children:
        files, size = _remove_entry(child)
        files_removed += files
        bytes_removed += size
    return files_removed, bytes_removed


def _clear_durable_state(dsh_home: Path) -> tuple[int, int]:
    """Remove durable Harness transcript/subagent state and session marker."""
    files_removed = 0
    bytes_removed = 0
    roots, _unreadable = _durable_state_roots(dsh_home)
    for root in roots:
        files, size = _clear_children(root)
        files_removed += files
        bytes_removed += size
    marker = dsh_home / SESSION_MARKER_FILENAME
    if os.path.lexists(marker):
        files, size = _remove_entry(marker)
        files_removed += files
        bytes_removed += size
    return files_removed, bytes_removed


def maybe_soft_reset_harness_state(
    dsh_home: Path,
    *,
    max_bytes: int | None = None,
    session_id: str | None = None,
    turn_id: str | None = None,
    log: logging.Logger | None = None,
) -> SoftResetReport:
    """Soft-reset durable Harness state when it exceeds the configured bound.

    Under-bound state is preserved so normal resumed turns keep their Harness
    history. Oversized transcript/subagent state and the session marker are
    removed so the next child starts a fresh Harness session; the task context
    in the prompt, workspace files, and DB history are never touched.
    """
    limit = max(
        1,
        settings.harness_durable_state_max_bytes if max_bytes is None else max_bytes,
    )
    report = scan_durable_harness_state(dsh_home)
    if report.unreadable_directories > 0:
        active_logger = log if log is not None else logger
        active_logger.warning(
            "Harness durable state inspection incomplete: "
            "event=harness_state_unreadable session_id=%s turn_id=%s "
            "unreadable_dirs=%d threshold_bytes=%d",
            session_id or "unknown",
            turn_id or "unknown",
            report.unreadable_directories,
            limit,
        )
    if report.total_bytes <= limit and report.unreadable_directories == 0:
        return SoftResetReport(
            reset=False,
            durable_bytes=report.total_bytes,
            threshold_bytes=limit,
        )
    files_removed, bytes_removed = _clear_durable_state(dsh_home)
    reset_report = SoftResetReport(
        reset=True,
        durable_bytes=report.total_bytes,
        threshold_bytes=limit,
        files_removed=files_removed,
        bytes_removed=bytes_removed,
    )
    active_logger = log if log is not None else logger
    active_logger.warning(
        "Harness durable state soft reset: event=harness_state_soft_reset "
        "session_id=%s turn_id=%s durable_bytes=%d threshold_bytes=%d "
        "removed_files=%d",
        session_id or "unknown",
        turn_id or "unknown",
        reset_report.durable_bytes,
        reset_report.threshold_bytes,
        reset_report.files_removed,
    )
    return reset_report


def clean_dsh_home_for_turn(
    dsh_home: Path,
    *,
    session_id: str | None = None,
    turn_id: str | None = None,
    max_tmp_bytes: int | None = None,
    max_durable_state_bytes: int | None = None,
    log: logging.Logger | None = None,
) -> TurnStateReport:
    """Clean spills and apply the durable transcript bound for one turn."""
    tmp = cleanup_harness_tmp(dsh_home, max_bytes=max_tmp_bytes)
    reset = maybe_soft_reset_harness_state(
        dsh_home,
        max_bytes=max_durable_state_bytes,
        session_id=session_id,
        turn_id=turn_id,
        log=log,
    )
    return TurnStateReport(tmp=tmp, reset=reset)


def maintain_dsh_home(
    workspace: Path,
    action: Callable[[Path], Any],
    *,
    fallback: Any = None,
    log: logging.Logger | None = None,
) -> Any:
    """Run a maintenance action on ``.dsh-home`` with safe ownership handoff."""
    dsh_home = workspace / DSH_HOME_DIRNAME
    owner: DshHomeOwnership | None = None
    active_logger = log if log is not None else logger
    try:
        owner = reclaim_dsh_home_for_supervisor(workspace)
        return action(dsh_home)
    except (OSError, WorkspaceError):
        active_logger.warning(
            "Harness home maintenance skipped: event=harness_home_maintenance_failed",
        )
        return fallback
    finally:
        try:
            handoff_dsh_home_to_session(workspace, owner)
        except (OSError, WorkspaceError):
            active_logger.warning(
                "Harness home handoff failed: event=harness_home_handoff_failed",
            )


def prepare_execution_turn_state(
    workspace: Path,
    *,
    session_id: str | None = None,
    turn_id: str | None = None,
    max_tmp_bytes: int | None = None,
    max_durable_state_bytes: int | None = None,
    log: logging.Logger | None = None,
) -> TurnStateReport:
    """Supervisor-owned pre-turn spill cleanup and durable-state bound check."""
    fallback = TurnStateReport(
        tmp=TmpCleanupReport(),
        reset=SoftResetReport(
            reset=False,
            durable_bytes=0,
            threshold_bytes=max(
                1,
                settings.harness_durable_state_max_bytes
                if max_durable_state_bytes is None
                else max_durable_state_bytes,
            ),
        ),
    )

    def action(dsh_home: Path) -> TurnStateReport:
        return clean_dsh_home_for_turn(
            dsh_home,
            session_id=session_id,
            turn_id=turn_id,
            max_tmp_bytes=max_tmp_bytes,
            max_durable_state_bytes=max_durable_state_bytes,
            log=log,
        )

    result = maintain_dsh_home(workspace, action, fallback=fallback, log=log)
    return result if isinstance(result, TurnStateReport) else fallback


def cleanup_session_harness_tmp(
    workspace_service: WorkspaceService,
    session_id: str,
    *,
    max_bytes: int | None = None,
    log: logging.Logger | None = None,
) -> TmpCleanupReport:
    """Remove spill artifacts from one session workspace after a turn."""
    try:
        parsed = parse_session_id(session_id)
        workspace = workspace_service.workspace_path(parsed)
    except (ValueError, WorkspaceError):
        return TmpCleanupReport()
    if not workspace.is_dir() or workspace.is_symlink():
        return TmpCleanupReport()
    fallback = TmpCleanupReport()
    result = maintain_dsh_home(
        workspace,
        lambda dsh_home: cleanup_harness_tmp(dsh_home, max_bytes=max_bytes),
        fallback=fallback,
        log=log,
    )
    return result if isinstance(result, TmpCleanupReport) else fallback


def sweep_stale_harness_tmp(
    workspace_service: WorkspaceService,
    *,
    max_bytes: int | None = None,
    exclude_session_ids: frozenset[str] | None = None,
    log: logging.Logger | None = None,
) -> int:
    """Remove stale spills from retained session workspaces on startup/shutdown.

    Workspaces with an active turn (``exclude_session_ids``) are skipped so a
    currently needed spill file is never removed mid-turn.
    """
    workspaces_root = workspace_service.workspaces_root()
    if not workspaces_root.is_dir() or workspaces_root.is_symlink():
        return 0
    excluded = exclude_session_ids or frozenset()
    removed = 0
    try:
        with os.scandir(workspaces_root) as entries:
            workspace_paths = [
                Path(entry.path)
                for entry in entries
                if entry.name
                and not entry.is_symlink()
                and entry.is_dir(follow_symlinks=False)
            ]
    except OSError:
        return 0
    for workspace in workspace_paths:
        if workspace.name in excluded:
            continue
        report = cleanup_session_harness_tmp(
            workspace_service,
            workspace.name,
            max_bytes=max_bytes,
            log=log,
        )
        removed += report.entries_removed
    return removed
