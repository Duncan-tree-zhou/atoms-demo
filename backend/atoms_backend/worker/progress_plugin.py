"""Static trusted asset handling for the Harness ``report_progress`` plugin.

The plugin module lives inside the worker backend package (root-owned and
read-only in the worker image, never inside a session workspace). Before any
Harness runtime launch, callers validate its presence, regularity, permissions,
byte hash, and SDK compatibility. A per-launch Cordis patch file points the
runtime at that static plugin asset; failures always degrade to launching
without the patch instead of failing a turn.
"""

import hashlib
import importlib.metadata
import json
import os
import shutil
import stat
import tempfile
from pathlib import Path

PLUGIN_ASSET_PATH = (
    Path(__file__).resolve().parent / "assets" / "report_progress" / "plugin.mjs"
)
PINNED_PLUGIN_SHA256 = (
    "1b1e6033d9adb8197553d72e4713d8249b8812e69c3674e4f1c6a8cd4571984a"
)
SUPPORTED_SDK_VERSIONS = frozenset({"0.3.0rc2"})
_MAX_PLUGIN_BYTES = 1_048_576
_PATCH_DIR_MODE = 0o755
_PATCH_FILE_MODE = 0o444


def _installed_sdk_version() -> str | None:
    """Return the installed deepseek-harness-sdk version, if discoverable."""
    try:
        return importlib.metadata.version("deepseek-harness-sdk")
    except importlib.metadata.PackageNotFoundError:
        return None


def precheck_progress_plugin(  # noqa: C901, PLR0911
    asset_path: Path | None = None,
    *,
    workspace_path: Path | None = None,
) -> tuple[Path | None, str | None]:
    """Validate the trusted plugin asset and return its path or a reason code."""
    candidate = asset_path if asset_path is not None else PLUGIN_ASSET_PATH
    try:
        info = os.lstat(candidate)
    except OSError:
        return None, "missing"
    if not stat.S_ISREG(info.st_mode):
        return None, "not_regular_file"
    if info.st_mode & 0o022:
        return None, "insecure_permissions"
    if workspace_path is not None:
        try:
            candidate.resolve().relative_to(workspace_path.resolve())
        except (OSError, ValueError):
            pass
        else:
            return None, "inside_workspace"
    if info.st_size <= 0 or info.st_size > _MAX_PLUGIN_BYTES:
        return None, "invalid_size"
    try:
        content = candidate.read_bytes()
    except OSError:
        return None, "unreadable"
    if hashlib.sha256(content).hexdigest() != PINNED_PLUGIN_SHA256:
        return None, "hash_mismatch"
    version = _installed_sdk_version()
    if version is None or version not in SUPPORTED_SDK_VERSIONS:
        return None, "unsupported_sdk"
    try:
        resolved = candidate.resolve(strict=True)
    except OSError:
        return None, "unreadable"
    return resolved, None


def expected_patch_content(asset_path: Path) -> str:
    """Return the Cordis patch YAML that inserts the static plugin entry."""
    url = json.dumps(asset_path.resolve().as_uri())
    return f"- insert:\n    - id: atoms-report-progress\n      name: {url}\n"


def create_progress_patch(
    asset_path: Path | None = None,
    *,
    workspace_path: Path | None = None,
) -> tuple[Path | None, str | None]:
    """Create a read-only Cordis patch file pointing at the validated plugin."""
    resolved_asset, reason = precheck_progress_plugin(
        asset_path,
        workspace_path=workspace_path,
    )
    if resolved_asset is None:
        return None, reason
    directory: Path | None = None
    try:
        directory = Path(tempfile.mkdtemp(prefix="atoms-progress-plugin-"))
        directory.chmod(_PATCH_DIR_MODE)
        patch_path = directory / "atoms-report-progress.patch.yml"
        patch_path.write_text(expected_patch_content(resolved_asset), encoding="utf-8")
        patch_path.chmod(_PATCH_FILE_MODE)
    except OSError:
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
        return None, "patch_write_failed"
    return patch_path, None


def validate_progress_patch(
    patch_path: Path,
    asset_path: Path | None = None,
    *,
    workspace_path: Path | None = None,
) -> bool:
    """Return whether an existing patch exactly matches the trusted plugin."""
    resolved_asset, reason = precheck_progress_plugin(
        asset_path,
        workspace_path=workspace_path,
    )
    if resolved_asset is None or reason is not None:
        return False
    try:
        info = os.lstat(patch_path)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size > _MAX_PLUGIN_BYTES
            or info.st_mode & 0o022
        ):
            return False
        if workspace_path is not None:
            try:
                patch_path.resolve().relative_to(workspace_path.resolve())
            except (OSError, ValueError):
                pass
            else:
                return False
        content = patch_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    return content == expected_patch_content(resolved_asset)


def cleanup_progress_patch(patch_path: Path | None) -> None:
    """Remove a temporary patch directory created for a turn or fallback."""
    if patch_path is None:
        return
    parent = patch_path.parent
    if parent.name.startswith("atoms-progress-plugin-"):
        shutil.rmtree(parent, ignore_errors=True)


def resolve_progress_patch(
    provided_patch_path: Path | None,
    *,
    asset_path: Path | None = None,
    workspace_path: Path | None = None,
) -> tuple[Path, bool] | None:
    """Resolve a usable patch path and whether the caller owns its cleanup.

    Returns ``(patch_path, owns_cleanup)`` or ``None`` when the trusted plugin
    is unavailable or incompatible. The returned patch is always read-only.
    """
    resolved_asset, reason = precheck_progress_plugin(
        asset_path,
        workspace_path=workspace_path,
    )
    if resolved_asset is None or reason is not None:
        return None
    if provided_patch_path is not None and validate_progress_patch(
        provided_patch_path,
        asset_path,
        workspace_path=workspace_path,
    ):
        return provided_patch_path, False
    created, create_reason = create_progress_patch(
        asset_path,
        workspace_path=workspace_path,
    )
    if created is None or create_reason is not None:
        return None
    return created, True
