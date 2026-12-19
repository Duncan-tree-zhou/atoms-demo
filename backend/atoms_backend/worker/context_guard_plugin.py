"""Static trusted asset handling for the Harness context guard plugin.

The plugin lives inside the worker backend package (root-owned and read-only in
the worker image, never inside a session workspace). Before a Harness runtime
launch, callers validate its presence, regularity, permissions, byte hash, and
SDK compatibility. A per-launch read-only Cordis patch file points the runtime
at that static asset; if the asset or patch is unavailable the turn still runs
without the patch and relies on the prompt guidance plus runtime caps, so a
context guard failure can never crash or block a turn.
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
    Path(__file__).resolve().parent / "assets" / "context_guard" / "plugin.mjs"
)
PINNED_PLUGIN_SHA256 = (
    "52e2e4b777dbafa38e9d9bc0ebad245bdd05292dcdd5a237408567478c6b89e2"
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


def precheck_context_guard_plugin(  # noqa: C901, PLR0911
    asset_path: Path | None = None,
    *,
    workspace_path: Path | None = None,
) -> tuple[Path | None, str | None]:
    """Validate the trusted plugin asset and return its path or reason code."""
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
    """Return the Cordis patch YAML that inserts the static guard entry."""
    url = json.dumps(asset_path.resolve().as_uri())
    return f"- insert:\n    - id: atoms-context-guard\n      name: {url}\n"


def create_context_guard_patch(
    asset_path: Path | None = None,
    *,
    workspace_path: Path | None = None,
) -> tuple[Path | None, str | None]:
    """Create a read-only Cordis patch file pointing at the validated guard."""
    resolved_asset, reason = precheck_context_guard_plugin(
        asset_path,
        workspace_path=workspace_path,
    )
    if resolved_asset is None:
        return None, reason
    directory: Path | None = None
    try:
        directory = Path(tempfile.mkdtemp(prefix="atoms-context-guard-"))
        directory.chmod(_PATCH_DIR_MODE)
        patch_path = directory / "atoms-context-guard.patch.yml"
        patch_path.write_text(expected_patch_content(resolved_asset), encoding="utf-8")
        patch_path.chmod(_PATCH_FILE_MODE)
    except OSError:
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
        return None, "patch_write_failed"
    return patch_path, None


def validate_context_guard_patch(
    patch_path: Path,
    asset_path: Path | None = None,
    *,
    workspace_path: Path | None = None,
) -> bool:
    """Return whether an existing patch exactly matches the trusted guard."""
    resolved_asset, reason = precheck_context_guard_plugin(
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


def cleanup_context_guard_patch(patch_path: Path | None) -> None:
    """Remove a temporary context guard patch directory."""
    if patch_path is None:
        return
    parent = patch_path.parent
    if parent.name.startswith("atoms-context-guard-"):
        shutil.rmtree(parent, ignore_errors=True)


def resolve_context_guard_patch(
    provided_patch_path: Path | None,
    *,
    asset_path: Path | None = None,
    workspace_path: Path | None = None,
) -> tuple[Path, bool] | None:
    """Resolve a usable guard patch and whether the caller owns its cleanup."""
    resolved_asset, reason = precheck_context_guard_plugin(
        asset_path,
        workspace_path=workspace_path,
    )
    if resolved_asset is None or reason is not None:
        return None
    if provided_patch_path is not None and validate_context_guard_patch(
        provided_patch_path,
        asset_path,
        workspace_path=workspace_path,
    ):
        return provided_patch_path, False
    created, create_reason = create_context_guard_patch(
        asset_path,
        workspace_path=workspace_path,
    )
    if created is None or create_reason is not None:
        return None
    return created, True
