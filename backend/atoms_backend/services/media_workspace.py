"""Symlink-safe, session-UID-readable workspace manifest and preview sync.

Manages platform-owned media files inside ``workspaces/<id>/``:
- ``app/src/lib/aetherAssets.json`` (``mode: "draft"`` or ``"published"``)
- ``app/src/lib/aetherAssets.js`` (legacy backfill only, never overwrites)
- ``.aether-previews/<asset_id>.jpg`` (sibling of ``app/``, excluded from
  Vite ``dist/`` and publish, readable by ``read_image`` in both planning
  and execution turns).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import shutil
import stat
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from atoms_backend.constants import APP_DIRNAME
from atoms_backend.db.models.media_model import (
    MediaAsset,
    MediaBlob,
    MediaVariant,
    MediaVariantName,
)
from atoms_backend.services.media_backfill import public_variant_filename
from atoms_backend.services.media_storage import BlobStoreRouter
from atoms_backend.services.media_validation import (
    AGENT_PREVIEW_MAX_BYTES,
    VARIANT_DISPLAY_ORDER,
)
from atoms_backend.services.workspace import WorkspaceService

logger = logging.getLogger(__name__)

AETHER_PREVIEWS_DIRNAME = ".aether-previews"
AETHER_ASSETS_JSON_REL = ("src", "lib", "aetherAssets.json")
AETHER_ASSETS_JS_REL = ("src", "lib", "aetherAssets.js")
MANIFEST_VERSION = 1
EMPTY_DRAFT_MANIFEST: dict[str, Any] = {
    "version": MANIFEST_VERSION,
    "mode": "draft",
    "assets": {},
}
EMPTY_PUBLISHED_MANIFEST: dict[str, Any] = {
    "version": MANIFEST_VERSION,
    "mode": "published",
    "assets": {},
}
_UID_RANGE_START = 200_000
_UID_RANGE_END = 599_999
_WORKSPACE_DIR_MODE = 0o755
_WORKSPACE_FILE_MODE = 0o644


@dataclass(frozen=True, slots=True)
class ReadyAssetBundle:
    """One ready session asset with its variants and backing blobs."""

    asset: MediaAsset
    variants: tuple[MediaVariant, ...]
    blobs_by_id: dict[uuid.UUID, MediaBlob]


def encode_manifest_json(manifest: dict[str, Any]) -> bytes:
    """Encode an ``aetherAssets.json`` payload deterministically as UTF-8."""
    return (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def build_draft_manifest(
    session_id: str,
    bundles: Sequence[ReadyAssetBundle],
) -> dict[str, Any]:
    """Build ``mode: "draft"`` manifest mapping asset IDs to authenticated URLs."""
    assets_map: dict[str, Any] = {}
    for bundle in bundles:
        asset = bundle.asset
        asset_id = str(asset.id)
        variant_urls: dict[str, str] = {}
        by_name = {v.variant_name: v for v in bundle.variants}
        for name in VARIANT_DISPLAY_ORDER:
            if name == MediaVariantName.AGENT_PREVIEW:
                continue
            if name in by_name:
                variant_urls[name.value] = (
                    f"/api/sessions/{session_id}/assets/{asset_id}"
                    f"/content?variant={name.value}"
                )
        tags = list(asset.tags) if isinstance(asset.tags, list) else []
        assets_map[asset_id] = {
            "id": asset_id,
            "kind": asset.kind.value,
            "displayName": asset.display_name,
            "altText": asset.alt_text,
            "tags": tags,
            "width": asset.width,
            "height": asset.height,
            "durationMs": asset.duration_ms,
            "variants": variant_urls,
        }
    return {
        "version": MANIFEST_VERSION,
        "mode": "draft",
        "assets": assets_map,
    }


def build_published_manifest(
    entries: Sequence[tuple[ReadyAssetBundle, str]],
    *,
    public_url_for: Callable[[str, str], str],
) -> dict[str, Any]:
    """Build ``mode: "published"`` manifest mapping asset IDs to ``/m/...`` URLs."""
    assets_map: dict[str, Any] = {}
    for bundle, public_token in entries:
        asset = bundle.asset
        asset_id = str(asset.id)
        variant_urls: dict[str, str] = {}
        by_name = {v.variant_name: v for v in bundle.variants}
        for name in VARIANT_DISPLAY_ORDER:
            if name == MediaVariantName.AGENT_PREVIEW:
                continue
            variant = by_name.get(name)
            if variant is None:
                continue
            filename = public_variant_filename(name, variant.mime_type)
            if filename is not None:
                variant_urls[name.value] = public_url_for(public_token, filename)
        tags = list(asset.tags) if isinstance(asset.tags, list) else []
        assets_map[asset_id] = {
            "id": asset_id,
            "kind": asset.kind.value,
            "displayName": asset.display_name,
            "altText": asset.alt_text,
            "tags": tags,
            "width": asset.width,
            "height": asset.height,
            "durationMs": asset.duration_ms,
            "variants": variant_urls,
        }
    return {
        "version": MANIFEST_VERSION,
        "mode": "published",
        "assets": assets_map,
    }


def build_task_context_assets(
    bundles: Sequence[ReadyAssetBundle],
) -> list[dict[str, Any]]:
    """Build sorted ``assets`` summary for ``<<<ATOMS_TASK_DATA_JSON>>>``."""
    ordered = sorted(
        bundles,
        key=lambda item: (item.asset.created_at, str(item.asset.id)),
    )
    items: list[dict[str, Any]] = []
    for bundle in ordered:
        asset = bundle.asset
        asset_id = str(asset.id)
        tags = list(asset.tags) if isinstance(asset.tags, list) else []
        items.append(
            {
                "asset_id": asset_id,
                "kind": asset.kind.value,
                "display_name": asset.display_name,
                "alt_text": asset.alt_text,
                "tags": tags,
                "width": asset.width,
                "height": asset.height,
                "duration_ms": asset.duration_ms,
                "preview_path": f"{AETHER_PREVIEWS_DIRNAME}/{asset_id}.jpg",
            },
        )
    return items


def _resolve_workspace_uid_gid(workspace: Path) -> tuple[int | None, int | None]:
    """Return ``(uid, gid)`` for session-UID readability when running as root."""
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None or geteuid() != 0:
        return None, None
    try:
        info = workspace.lstat()
    except OSError:
        return None, None
    if _UID_RANGE_START <= info.st_uid <= _UID_RANGE_END:
        return int(info.st_uid), int(info.st_gid)
    # If the workspace is currently supervisor-owned (e.g. during handoff), check app/.
    app_dir = workspace / APP_DIRNAME
    try:
        app_info = app_dir.lstat()
    except OSError:
        return None, None
    if _UID_RANGE_START <= app_info.st_uid <= _UID_RANGE_END:
        return int(app_info.st_uid), int(app_info.st_gid)
    return None, None


def _remove_unexpected_entry(path: Path, info: os.stat_result) -> None:
    """Remove a symlink, unexpected real directory, or special file safely."""
    if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
        shutil.rmtree(path)
    else:
        path.unlink()


def _ensure_safe_dir_chain(
    root: Path,
    parts: tuple[str, ...],
    *,
    uid_gid: tuple[int | None, int | None],
) -> Path:
    """Walk ``root/parts...`` without following symlinks, replacing symlink dirs."""
    root_info = root.lstat()
    if stat.S_ISLNK(root_info.st_mode) or not stat.S_ISDIR(root_info.st_mode):
        raise OSError("Workspace root is not a real directory.")
    current = root
    for part in parts:
        if not part or part in {".", ".."} or "/" in part or "\\" in part:
            raise OSError("Invalid workspace path component.")
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            current.mkdir(mode=_WORKSPACE_DIR_MODE, exist_ok=False)
            _apply_owner_mode(current, mode=_WORKSPACE_DIR_MODE, uid_gid=uid_gid)
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            _remove_unexpected_entry(current, info)
            current.mkdir(mode=_WORKSPACE_DIR_MODE, exist_ok=False)
            _apply_owner_mode(current, mode=_WORKSPACE_DIR_MODE, uid_gid=uid_gid)
    return current


def _walk_existing_real_dirs(root: Path, parts: tuple[str, ...]) -> Path | None:
    """Walk ``root/parts...`` returning the directory only if every step is real."""
    current = root
    for step in (None, *parts):
        if step is not None:
            current = current / step
        try:
            info = current.lstat()
        except OSError:
            return None
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            return None
    return current


def _read_bounded_fd(fd: int, *, max_bytes: int) -> bytes | None:
    """Read at most ``max_bytes`` from a regular file descriptor."""
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
        return None
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = os.read(fd, 65_536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def read_workspace_manifest_bytes_safe(
    workspace: Path,
    *,
    max_bytes: int,
) -> bytes | None:
    """Traverse ``app/src/lib`` safely and read ``aetherAssets.json`` via O_NOFOLLOW."""
    lib_dir = _walk_existing_real_dirs(workspace, (APP_DIRNAME, "src", "lib"))
    if lib_dir is None:
        return None
    manifest_path = lib_dir / "aetherAssets.json"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(manifest_path, flags)
    except OSError:
        return None
    try:
        return _read_bounded_fd(fd, max_bytes=max_bytes)
    except OSError:
        return None
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


def _apply_owner_mode(
    path: Path,
    *,
    mode: int,
    uid_gid: tuple[int | None, int | None],
) -> None:
    """Set mode and (when root) owner without following symlinks."""
    with contextlib.suppress(OSError):
        path.chmod(mode)
    uid, gid = uid_gid
    if uid is not None and gid is not None:
        with contextlib.suppress(OSError):
            os.lchown(path, uid, gid)


def _safe_atomic_write(
    parent: Path,
    filename: str,
    data: bytes,
    *,
    uid_gid: tuple[int | None, int | None],
) -> None:
    """Atomically write ``parent/filename`` with ``O_NOFOLLOW``, unlinking symlinks."""
    target = parent / filename
    try:
        info = target.lstat()
    except FileNotFoundError:
        info = None
    if info is not None and (
        stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode)
    ):
        _remove_unexpected_entry(target, info)
    tmp_path = parent / f".{filename}.tmp-{secrets.token_hex(8)}"
    fd: int | None = None
    try:
        fd = os.open(
            tmp_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            _WORKSPACE_FILE_MODE,
        )
        view = memoryview(data)
        written = 0
        while written < len(view):
            written += os.write(fd, view[written:])
        os.fchmod(fd, _WORKSPACE_FILE_MODE)
        uid, gid = uid_gid
        if uid is not None and gid is not None:
            with contextlib.suppress(OSError):
                os.fchown(fd, uid, gid)
        os.fsync(fd)
        os.close(fd)
        fd = None
        tmp_path.replace(target)
    except BaseException:
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def write_workspace_manifest_sync(
    workspace: Path,
    manifest: dict[str, Any],
    *,
    template_dir: Path | None = None,
) -> None:
    """Write ``aetherAssets.json`` safely and backfill ``aetherAssets.js``."""
    try:
        ws_info = workspace.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(ws_info.st_mode) or not stat.S_ISDIR(ws_info.st_mode):
        return
    uid_gid = _resolve_workspace_uid_gid(workspace)
    lib_dir = _ensure_safe_dir_chain(
        workspace,
        (APP_DIRNAME, "src", "lib"),
        uid_gid=uid_gid,
    )
    _safe_atomic_write(
        lib_dir,
        "aetherAssets.json",
        encode_manifest_json(manifest),
        uid_gid=uid_gid,
    )
    if template_dir is not None:
        _backfill_helper_js(lib_dir, template_dir, uid_gid=uid_gid)


def _backfill_helper_js(
    lib_dir: Path,
    template_dir: Path,
    *,
    uid_gid: tuple[int | None, int | None],
) -> None:
    """Copy ``aetherAssets.js`` from template if absent (never overwrite existing)."""
    target = lib_dir / "aetherAssets.js"
    try:
        info = target.lstat()
    except FileNotFoundError:
        info = None
    if (
        info is not None
        and not stat.S_ISLNK(info.st_mode)
        and stat.S_ISREG(
            info.st_mode,
        )
    ):
        return
    src = template_dir / "src" / "lib" / "aetherAssets.js"
    try:
        src_info = src.lstat()
    except OSError:
        return
    if stat.S_ISLNK(src_info.st_mode) or not stat.S_ISREG(src_info.st_mode):
        return
    data = src.read_bytes()
    _safe_atomic_write(lib_dir, "aetherAssets.js", data, uid_gid=uid_gid)


def _sync_previews_dir_sync(
    workspace: Path,
    previews_by_filename: dict[str, bytes],
) -> None:
    """Sync ``.aether-previews/<asset_id>.jpg`` and remove stale previews safely."""
    try:
        ws_info = workspace.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(ws_info.st_mode) or not stat.S_ISDIR(ws_info.st_mode):
        return
    uid_gid = _resolve_workspace_uid_gid(workspace)
    previews_dir = _ensure_safe_dir_chain(
        workspace,
        (AETHER_PREVIEWS_DIRNAME,),
        uid_gid=uid_gid,
    )
    expected = set(previews_by_filename.keys())
    with os.scandir(previews_dir) as entries:
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if entry.name not in expected:
                entry_path = Path(entry.path)
                with contextlib.suppress(OSError):
                    if entry.is_dir(follow_symlinks=False):
                        shutil.rmtree(entry_path)
                    else:
                        entry_path.unlink(missing_ok=True)
    for filename, payload in previews_by_filename.items():
        target = previews_dir / filename
        try:
            existing = target.lstat()
        except FileNotFoundError:
            existing = None
        if (
            existing is not None
            and not stat.S_ISLNK(existing.st_mode)
            and stat.S_ISREG(existing.st_mode)
            and existing.st_size == len(payload)
        ):
            _apply_owner_mode(target, mode=_WORKSPACE_FILE_MODE, uid_gid=uid_gid)
            continue
        _safe_atomic_write(previews_dir, filename, payload, uid_gid=uid_gid)


async def sync_workspace_media(
    workspace_service: WorkspaceService,
    session_id: uuid.UUID,
    bundles: Sequence[ReadyAssetBundle],
    blob_router: BlobStoreRouter,
) -> None:
    """Sync ``aetherAssets.json``, ``aetherAssets.js``, and ``.aether-previews``."""
    workspace = workspace_service.workspace_path(session_id)
    if not workspace.is_dir() or workspace.is_symlink():
        return
    manifest = build_draft_manifest(str(session_id), bundles)
    previews: dict[str, bytes] = {}
    for bundle in bundles:
        preview_variant = next(
            (
                v
                for v in bundle.variants
                if v.variant_name == MediaVariantName.AGENT_PREVIEW
            ),
            None,
        )
        if preview_variant is None:
            continue
        blob = bundle.blobs_by_id.get(preview_variant.blob_id)
        if blob is None:
            continue
        try:
            store = blob_router.store_for(blob.storage_backend)
            data = await store.read_private_bytes(
                blob.storage_key,
                max_bytes=AGENT_PREVIEW_MAX_BYTES + 4096,
            )
            previews[f"{bundle.asset.id}.jpg"] = data
        except Exception:
            logger.warning(
                "Could not materialize agent preview for asset %s",
                bundle.asset.id,
            )
    await asyncio.to_thread(
        write_workspace_manifest_sync,
        workspace,
        manifest,
        template_dir=workspace_service.template_dir,
    )
    await asyncio.to_thread(_sync_previews_dir_sync, workspace, previews)
