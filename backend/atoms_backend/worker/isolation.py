"""Per-session worker confinement and minimal Harness subprocess environment."""

import contextlib
import logging
import os
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from atoms_backend.constants import APP_DIRNAME, DSH_HOME_DIRNAME
from atoms_backend.services.workspace import (
    WorkspaceError,
    WorkspaceService,
    ensure_app_tree_writable,
    parse_session_id,
)
from atoms_backend.settings import settings, validate_publish_registry_url

SUPERVISOR_ONLY_MODE = 0o700
SESSION_WORKSPACE_MODE = 0o700
WORKSPACES_ROOT_MODE = 0o711
UID_RANGE_START = 200_000
UID_RANGE_END = 599_999
MINIMAL_PATH = "/usr/local/bin:/usr/bin:/bin"
ISOLATION_MODE_ROOT_UID = "linux-root-uid"
ISOLATION_MODE_DEV_FALLBACK = "non-root-dev-fallback"
DEV_ENVIRONMENT_NAMES = frozenset(
    {"dev", "development", "local", "test", "pytest", "testing"},
)

logger = logging.getLogger(__name__)

PROGRESS_REPORT_RULE = (
    "- FIRST, before inspecting files, using any other tool, or writing any "
    "user-facing answer, you MUST call the `report_progress` tool once with a "
    "short user-facing title and a 3-5 step plan tailored to this request. "
    "Then update it at each meaningful milestone and immediately before your "
    "final answer (typically 3-6 calls; never skip the first call and do not "
    "report every tool call). Use the user's language and concise plain text; "
    "do not include commands, file paths, raw chain-of-thought, internal "
    "errors, or secrets, and never claim a build or publish is done before it "
    "is actually complete (publishing is user-triggered).\n"
)
PROGRESS_REPORT_EXAMPLE = (
    "- Example first call: "
    'report_progress({"stage":"planning","title":"Planning the tea shop site",'
    '"plan":[{"id":"understand","label":"Understand the request","status":'
    '"in_progress"},{"id":"build","label":"Build the site","status":"pending"},'
    '{"id":"check","label":"Check the result","status":"pending"}]})\n'
)
PLAIN_TEXT_ENTITIES_GUIDANCE = (
    "- Always write user-facing progress and plan text as plain characters, "
    "never HTML entities or HTML markup: use `&`, `<`, `>`, `\"`, and `'` "
    "directly (write `Chapter & Chat`, not `Chapter &amp; Chat`; never emit "
    "`&lt;`, `&gt;`, `&quot;`, `&#39;`, or numeric entities). This applies to "
    "progress titles, details, plan labels, plan titles, summaries, step "
    "titles/details, and approval messages. The backend also decodes common "
    "HTML entities as a safety net.\n"
)
LISTING_SCOPE_GUIDANCE = (
    "- Scope `glob`, `grep`, and `read` to `app/` or specific source paths; "
    "avoid `glob *` or `**/*` from the workspace root, and never list, search, "
    "or read `.dsh-home`, `node_modules`, `.git`, `logs`, build/dist/cache "
    "directories, or package caches/store directories (`.pnpm-store`, `.npm`, "
    "`.yarn`, `.vite`, `.cache`). Tool results exclude internal/cache paths "
    "and cap large listings with a concise truncation summary; narrow the "
    "pattern/path or use `read` with offset/limit instead of dumping a whole "
    "tree or huge file.\n"
)
EXECUTION_WRITE_GUIDANCE = (
    "- Prefer the shell (`bash`) and `pnpm build`/test commands when available "
    "rather than dumping large inline output. Write files incrementally and "
    "modularly; avoid giant whole-file payloads in one `write`, `edit`, or "
    "`apply_patch` call (the context guard rejects oversized inline payloads). "
    "If the shell is unavailable or fails, avoid massive inline edits: make "
    "smaller incremental changes and report what still needs to be done.\n"
)
DATA_STORAGE_GUIDANCE = (
    "- When the user's requirements involve collecting or storing data (form "
    "submissions, contact, signup, newsletter, order, feedback, etc.), build "
    "real forms that submit through the trusted `src/lib/atomsData.js` helper "
    "(`submitFormData(collection, data)`) — new sessions copy it into "
    "`app/src/lib/atomsData.js` — or the same root-relative "
    "`POST /api/public/sessions/<session-id>/data/<collection>` request, with "
    "a clear lowercase collection slug (for example `submissions`), and show "
    "success and error feedback to the visitor. Legacy workspaces without "
    "`src/lib/atomsData.js` cannot read the site-starter template from the "
    "worker, so create the helper or use this fetch shape: get the session "
    "id from `window.location.pathname.match(new RegExp('^/p/([0-9a-f]{8}-"
    "[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/'))` or dev fallback "
    "`import.meta.env.VITE_SESSION_ID`, then "
    "`fetch('/api/public/sessions/' + id + '/data/submissions', { method: "
    "'POST', headers: { 'Content-Type': 'application/json' }, body: "
    "JSON.stringify(data) })`. Never use `localStorage`-only or `mailto:`-only "
    "storage or invent a custom backend, and never write storage files "
    "directly or include hidden server secrets/paths. Render submitted values "
    "as plain text only (never HTML/`innerHTML`). If the site does not need to "
    "store data, do not add storage. Mention in the final answer that "
    "submissions are viewable in the console Data tab.\n"
)
SHARE_METADATA_GUIDANCE = (
    "- Give the generated site its own share metadata matching the site "
    "content: update the document `<title>` and meta description in "
    "`app/index.html` to a real site title and a real site description (never "
    "leave the starter placeholders), set a favicon (for example "
    "`app/public/favicon.svg` linked as `./favicon.svg`), and optionally add "
    "your own share card image as `public/share-card.png` (1200x630, published "
    "at `./share-card.png`) or an absolute `og:image` URL matching the site. "
    "Publish normalizes missing or placeholder metadata and copies neutral "
    "Aether fallbacks, so shared previews are site-specific only when you "
    "provide real values. Mention the title, description, favicon, and "
    "optional share image in the plan when relevant.\n"
)
MEDIA_ASSETS_GUIDANCE = (
    "- When the user uploads custom images or MP4 videos for this session, "
    "they appear in the task context `assets` array (with `asset_id`, `kind`, "
    "`display_name`, `alt_text`, `tags`, dimensions/duration, and "
    "`preview_path`). You MAY visually inspect any uploaded image or video "
    "poster using `read_image` on its workspace-relative `preview_path` "
    "(`.aether-previews/<asset_id>.jpg`) in both planning and execution turns. "
    "In generated React code, ALWAYS reference uploaded media by logical "
    "`assetId` through `src/lib/aetherAssets.js` (`getAsset`, `getAssetUrl`, "
    "`getVideoPosterUrl`, `listAssets`), for example "
    "`<img src={getAssetUrl(id)} alt={...} />` or "
    "`<video controls playsInline poster={getVideoPosterUrl(id)} "
    "src={getAssetUrl(id)} />`. Treat `app/src/lib/aetherAssets.json` as "
    "platform-managed read-only data: never hand-edit it, never hardcode "
    "`/api/sessions/.../content`, bucket names, or CDN URLs in source files, "
    "and never copy raw user media binaries into `app/public/`.\n"
)
RELATIVE_PATH_GUIDANCE = (
    "- Always refer to workspace files by workspace-relative paths only, for "
    "example `app/src/App.jsx` and `requirements.md`. Never write absolute "
    "server, workspace, or host paths (such as `/opt/atoms-demo/...`, "
    "`/Users/...`, `/home/...`, or `.dsh-home` paths) in chat prose, code, or "
    "markdown links/images; use relative markdown targets such as "
    "`[App.jsx](app/src/App.jsx)`.\n"
)
AGENT_INSTRUCTION_PREFIX = (
    "You are building a website for this Aether session inside the current "
    "workspace directory.\n"
    "Non-negotiable rules:\n"
    + PROGRESS_REPORT_RULE
    + PROGRESS_REPORT_EXAMPLE
    + PLAIN_TEXT_ENTITIES_GUIDANCE
    + "- Work only inside the `app/` directory and the workspace-root "
    "`requirements.md` file. Never modify or read `.dsh-home/`, `logs/`, or "
    "paths outside the workspace.\n"
    "- `app/` is a Vite + React project copied from the site starter. Keep it "
    "buildable with `pnpm install --frozen-lockfile && pnpm build` and avoid "
    "unnecessary heavy dependencies.\n"
    "- Keep Vite `base: './'` and use relative asset paths so the built site "
    "works under a published subpath.\n"
    "- Update `requirements.md` at the workspace root with the current "
    "requirements you implemented or changed.\n"
    "- Never expose secrets, tokens, environment variables, or API calls in "
    "the site or its source; the generated site is static and must not call "
    "any backend endpoint except the documented platform form data "
    "submission helper/endpoint below.\n"
    "- Do not use network services other than the npm registry needed to "
    "build and the documented platform data submission endpoint.\n"
    + LISTING_SCOPE_GUIDANCE
    + EXECUTION_WRITE_GUIDANCE
    + DATA_STORAGE_GUIDANCE
    + SHARE_METADATA_GUIDANCE
    + MEDIA_ASSETS_GUIDANCE
    + RELATIVE_PATH_GUIDANCE
    + "\n"
    "User request:\n"
)
PLANNING_INSTRUCTION_PREFIX = (
    "You are in read-only planning mode for an Aether website session.\n"
    "Non-negotiable rules:\n"
    + PROGRESS_REPORT_RULE
    + PROGRESS_REPORT_EXAMPLE
    + PLAIN_TEXT_ENTITIES_GUIDANCE
    + "- This planning turn is READ-ONLY. The only available tools are `read`, "
    "`glob`, `grep`, `read_image`, `propose_plan`, and `report_progress`; every "
    "other tool (write, edit, apply_patch, bash, pwsh, shell/exec, background "
    "jobs, subagents, MCP/network, and any other tool) is blocked and must not "
    "be used. Never try to implement, write files, update requirements.md, or "
    "run commands before the user approves a plan.\n"
    "- Inspect the requirements and starter template briefly using read-only "
    "tools, then before attempting any implementation you MUST call "
    "`propose_plan` with a concise overall plan tailored to the user's request: "
    "a short title (1-120 characters), a 1-2 sentence summary (1-400 "
    "characters), and 3-8 concrete steps with unique ids, short titles, and "
    "optional details. Write in the user's language as plain non-technical "
    "text; never include commands, file paths, internal errors, raw "
    "chain-of-thought, or secrets, and never claim implementation is done. "
    "Write plan titles, summaries, and steps with plain characters (`&`, `<`, "
    "`>`, `\"`, `'`) directly, for example `Chapter & Chat` instead of "
    "`Chapter &amp; Chat` or `&lt;`; never output HTML entities or HTML "
    "markup.\n"
    "- You MAY inspect the existing workspace/template read-only, and you MUST "
    "call `propose_plan` before any implementation. If the user asked to revise "
    "an existing plan, propose a revised plan only (do not implement it).\n"
    "- After proposing a plan, end your turn briefly and wait for the user to "
    "approve it or request changes; do not continue into implementation. A "
    "second accepted `propose_plan` call in the same planning turn replaces the "
    "earlier plan.\n"
    "- Example plan proposal: "
    'propose_plan({"title":"Cozy tea shop landing page",'
    '"summary":"A single responsive page with a hero, tea menu, hours, and a '
    'simple story section.","steps":[{"id":"inspect","title":"Review the '
    'starter and requirements","detail":null},{"id":"design","title":"Design '
    'the page structure and visual direction","detail":"Warm palette, hero, '
    'menu, hours."},{"id":"build","title":"Build the page","detail":null}]})\n'
    + LISTING_SCOPE_GUIDANCE
    + DATA_STORAGE_GUIDANCE
    + SHARE_METADATA_GUIDANCE
    + MEDIA_ASSETS_GUIDANCE
    + RELATIVE_PATH_GUIDANCE
    + "- Include the data-storage approach in the plan when the requirements "
    "need it, and name the console Data tab as where submissions can be "
    "viewed.\n"
    "\n"
    "Task context:\n"
)


@dataclass(frozen=True, slots=True)
class IsolationContext:
    """Resolved per-session isolation paths, modes, and uid/gid."""

    session_id: str
    workspace_path: Path
    staging_path: Path
    dsh_home: Path
    uid: int | None
    gid: int | None
    mode: str
    planning_cleanup_path: Path | None = None

    @property
    def is_root_uid_isolation(self) -> bool:
        """Return whether an OS-level per-session uid drop is active."""
        return self.mode == ISOLATION_MODE_ROOT_UID and self.uid is not None


@dataclass(frozen=True, slots=True)
class SubprocessPrivileges:
    """Credential drop options for a session Harness child process."""

    user: int | None = None
    group: int | None = None
    extra_groups: tuple[int, ...] | None = None


def subprocess_privileges(context: IsolationContext) -> SubprocessPrivileges:
    """Build subprocess kwargs that drop to the session uid on Linux root."""
    if context.uid is None or context.gid is None:
        return SubprocessPrivileges()
    return SubprocessPrivileges(
        user=context.uid,
        group=context.gid,
        extra_groups=(),
    )


def is_privileged_supervisor() -> bool:
    """Return True when the worker runs as root and can drop per-session uids."""
    geteuid = getattr(os, "geteuid", None)
    return bool(geteuid is not None and geteuid() == 0)


def derive_session_uid(session_id: str) -> int:
    """Deterministically derive a candidate unprivileged uid for a session."""
    parsed = parse_session_id(session_id)
    span = UID_RANGE_END - UID_RANGE_START + 1
    return UID_RANGE_START + (parsed.int % span)


def allocate_session_uid(
    session_id: str,
    workspace_path: Path,
    workspaces_root: Path,
) -> int:
    """Allocate a unique unprivileged uid for a session workspace."""
    if workspace_path.exists() and not workspace_path.is_symlink():
        owner = workspace_path.stat().st_uid
        if UID_RANGE_START <= owner <= UID_RANGE_END:
            return owner

    used: set[int] = set()
    if workspaces_root.is_dir():
        for entry in workspaces_root.iterdir():
            if entry.is_symlink() or not entry.is_dir() or entry == workspace_path:
                continue
            try:
                entry_owner = entry.stat().st_uid
            except OSError:
                continue
            if UID_RANGE_START <= entry_owner <= UID_RANGE_END:
                used.add(entry_owner)

    span = UID_RANGE_END - UID_RANGE_START + 1
    candidate = derive_session_uid(session_id)
    for _ in range(span):
        if candidate not in used:
            return candidate
        candidate = UID_RANGE_START + ((candidate - UID_RANGE_START + 1) % span)
    raise WorkspaceError("No free per-session uid is available.")


def build_harness_env(
    dsh_home: Path,
    gateway_base_url: str,
    gateway_token: str,
) -> dict[str, str]:
    """Build the minimal allowlisted environment for the Harness child process."""
    return {
        "PATH": MINIMAL_PATH,
        "HOME": str(dsh_home),
        "TMPDIR": str(dsh_home / "tmp"),
        "XDG_CACHE_HOME": str(dsh_home / ".cache"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "DSH_HOME": str(dsh_home),
        "DEEPSEEK_BASE_URL": gateway_base_url,
        "DEEPSEEK_API_KEY": gateway_token,
    }


def session_pnpm_store_dir(dsh_home: Path) -> Path:
    """Return the pnpm 12 store dir used by the session Harness bash env.

    The Harness child runs with ``HOME=<workspace>/.dsh-home`` and no explicit
    pnpm store override. pnpm 12 resolves the default store under that HOME:
    ``Library/pnpm/store`` on macOS and ``.local/share/pnpm/store`` elsewhere
    (or under XDG_DATA_HOME, which the Harness env does not set). Publish
    builds reuse this exact per-session store so existing agent-installed
    packages are not re-downloaded and ``node_modules`` is not recreated.
    """
    if sys.platform == "darwin":
        return dsh_home / "Library" / "pnpm" / "store"
    return dsh_home / ".local" / "share" / "pnpm" / "store"


def session_pnpm_cache_dir(dsh_home: Path) -> Path:
    """Return the pnpm 12 cache dir matching the Harness XDG_CACHE_HOME."""
    return dsh_home / ".cache" / "pnpm"


def build_publish_env(
    build_home: Path,
    *,
    dsh_home: Path | None = None,
    registry: str | None = None,
) -> dict[str, str]:
    """Build the minimal allowlisted environment for a site build process.

    Only PATH (to find the Node 26/pnpm 12 toolchain), a per-session writable
    home/tmp, CI, locale, the publish-only registry mirror, and the session
    pnpm store/cache dirs are included. The pnpm 12 config env names
    (``pnpm_config_*``) are set explicitly so project/worker env cannot make
    publish silently fall back to npmjs or a different store. Database, Redis,
    DeepSeek, internal, and worker tokens from the worker process are never
    included, and the worker/agent process env is never mutated.
    """
    session_home = dsh_home if dsh_home is not None else build_home.parent / ".dsh-home"
    registry_url = validate_publish_registry_url(
        registry if registry is not None else settings.publish_npm_registry,
    )
    return {
        "PATH": os.environ.get("PATH") or MINIMAL_PATH,
        "HOME": str(build_home),
        "TMPDIR": str(build_home / "tmp"),
        "CI": "true",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "pnpm_config_registry": registry_url,
        "npm_config_registry": registry_url,
        "pnpm_config_store_dir": str(session_pnpm_store_dir(session_home)),
        "pnpm_config_cache_dir": str(session_pnpm_cache_dir(session_home)),
    }


def build_harness_prompt(
    user_text: str,
    *,
    turn_kind: str = "execution",
) -> str:
    """Prefix a task context with the stable turn-kind worker instructions."""
    if turn_kind == "planning":
        return f"{PLANNING_INSTRUCTION_PREFIX}{user_text}"
    return f"{AGENT_INSTRUCTION_PREFIX}{user_text}"


def _collect_tree_paths(path: Path) -> tuple[list[Path], list[Path]]:
    """Snapshot leaves and directories before changing any ownership.

    Walking itself requires traversal permission as the supervisor. We must
    collect every path while the supervisor still owns the tree, because after
    chowning a directory to the session uid a root supervisor without
    ``CAP_DAC_OVERRIDE`` can no longer open it.
    """

    def _raise_walk_error(error: OSError) -> None:
        raise error

    leaves: list[Path] = []
    directories: list[Path] = []
    for root, dir_names, file_names in os.walk(
        path,
        topdown=True,
        followlinks=False,
        onerror=_raise_walk_error,
    ):
        root_path = Path(root)
        directories.append(root_path)
        leaves.extend(root_path / name for name in file_names)
        descend: list[str] = []
        for name in dir_names:
            child = root_path / name
            if child.is_symlink():
                leaves.append(child)
            else:
                descend.append(name)
        dir_names[:] = descend
    return leaves, directories


def _chown_tree(
    path: Path,
    uid: int,
    gid: int,
    *,
    restore_modes: dict[Path, int] | None = None,
) -> None:
    """Chown a tree safely for a capability-restricted root supervisor.

    Order matters: chown leaves/symlinks first, then directories deepest-first,
    and the tree root last. All path collection happens before the first chown
    so a ``0700`` root becoming owned by the session uid cannot hide its
    descendants from ``os.walk``. When ``restore_modes`` is supplied for
    temporarily-granted nested directories, each directory's original mode is
    restored while the supervisor still owns it, immediately before that
    directory is chowned deepest-first (parents remain traversable for later
    sibling/ancestor path lookups).
    """
    leaves, directories = _collect_tree_paths(path)
    modes = restore_modes or {}
    for leaf in leaves:
        os.chown(leaf, uid, gid, follow_symlinks=False)
    nested_dirs = sorted(
        (directory for directory in directories if directory != path),
        key=lambda directory: len(directory.parts),
        reverse=True,
    )
    for directory in nested_dirs:
        original_mode = modes.get(directory)
        if original_mode is not None:
            directory.chmod(original_mode)
        os.chown(directory, uid, gid, follow_symlinks=False)
    os.chown(path, uid, gid, follow_symlinks=False)


def _ensure_staging_dirs(
    context: IsolationContext,
    workspace_service: WorkspaceService,
    *,
    owner_uid: int | None = None,
    owner_gid: int | None = None,
) -> None:
    """Create supervisor-only staging directories.

    On the root branch staging is explicitly chowned to the supervisor before
    the session workspace is handed to a session uid, so session uids can never
    traverse or modify ``staging/<id>``.
    """
    staging_root = workspace_service.staging_root()
    staging_root.mkdir(parents=True, exist_ok=True)
    staging_path = context.staging_path
    if staging_root.is_symlink() or staging_path.is_symlink():
        raise WorkspaceError("The staging path is invalid.")
    staging_path.mkdir(mode=SUPERVISOR_ONLY_MODE, exist_ok=True)
    if owner_uid is not None and owner_gid is not None:
        os.chown(staging_root, owner_uid, owner_gid, follow_symlinks=False)
        os.chown(staging_path, owner_uid, owner_gid, follow_symlinks=False)
    staging_root.chmod(SUPERVISOR_ONLY_MODE)
    staging_path.chmod(SUPERVISOR_ONLY_MODE)


def _dev_fallback_allowed() -> bool:
    """Allow the non-root fallback only in development/test environments."""
    environment = settings.environment.strip().lower()
    return environment in DEV_ENVIRONMENT_NAMES or environment.startswith(
        ("dev", "local"),
    )


def _record_created_dir(created_dirs: list[Path] | None, path: Path) -> None:
    """Record a setup-created directory once for transactional rollback."""
    if created_dirs is not None and path not in created_dirs:
        created_dirs.append(path)


def _ensure_real_directory(  # noqa: C901, PLR0912
    path: Path,
    *,
    replace_non_dir: bool,
    snapshot: dict[Path, tuple[int, int, int]] | None = None,
    created_dirs: list[Path] | None = None,
) -> None:
    """Ensure ``path`` is a real 0700 directory without following symlinks.

    Existing real directories are kept and normalized to 0700. Missing paths
    are created. With ``replace_non_dir`` a pre-existing entry that is not a
    real directory (symlink, dangling symlink, regular file, FIFO/special) is
    unlinked itself, never its target, and replaced by a real 0700 directory;
    otherwise such an entry raises ``WorkspaceError`` without modification.
    Pre-existing identities are captured in ``snapshot`` before any change and
    setup-created directories are recorded in ``created_dirs`` so rollback can
    remove them without recreating replaced non-directory entries.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        info = None
    except OSError as exc:
        raise WorkspaceError("The Harness home path is not accessible.") from exc
    if snapshot is not None and info is not None:
        snapshot.setdefault(
            path,
            (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)),
        )
    if info is not None:
        if stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode):
            try:
                path.chmod(SUPERVISOR_ONLY_MODE)
            except OSError as exc:
                raise WorkspaceError(
                    "Could not prepare the Harness home directory.",
                ) from exc
            return
        if not replace_non_dir:
            raise WorkspaceError("The Harness home path is invalid.")
        replaced_entry = True
        try:
            path.unlink()
        except OSError as exc:
            raise WorkspaceError(
                "Could not replace the Harness home entry.",
            ) from exc
    else:
        replaced_entry = False
    try:
        path.mkdir(mode=SUPERVISOR_ONLY_MODE, exist_ok=False)
    except FileExistsError as exc:
        raise WorkspaceError("The Harness home path is invalid.") from exc
    except OSError as exc:
        raise WorkspaceError("Could not prepare the Harness home directory.") from exc
    _record_created_dir(created_dirs, path)
    try:
        path.chmod(SUPERVISOR_ONLY_MODE)
    except OSError as exc:
        raise WorkspaceError("Could not prepare the Harness home directory.") from exc
    if replaced_entry:
        logger.warning(
            "Replaced non-directory session Harness home entry: "
            "event=harness_home_entry_replaced",
        )


def _ensure_workspace_dsh_dirs(
    context: IsolationContext,
    *,
    snapshot: dict[Path, tuple[int, int, int]] | None = None,
    created_dirs: list[Path] | None = None,
) -> None:
    """Create Harness home subdirectories while the workspace is supervisor-owned.

    ``.dsh-home`` must be a real directory; symlinked or non-directory entries
    are rejected without following targets. Pre-existing non-directory entries
    at ``tmp``/``.cache`` (symlinks, dangling links, regular files, special
    entries) are unlinked as entries only and replaced by real 0700
    directories, consistent with the context-guard tmp replacement contract.
    """
    dsh_home = context.dsh_home
    _ensure_real_directory(
        dsh_home,
        replace_non_dir=False,
        snapshot=snapshot,
        created_dirs=created_dirs,
    )
    for name in ("tmp", ".cache"):
        _ensure_real_directory(
            dsh_home / name,
            replace_non_dir=True,
            snapshot=snapshot,
            created_dirs=created_dirs,
        )
    try:
        workspace_info = os.lstat(context.workspace_path)
    except OSError as exc:
        raise WorkspaceError("The session workspace does not exist.") from exc
    if stat.S_ISLNK(workspace_info.st_mode) or not stat.S_ISDIR(
        workspace_info.st_mode,
    ):
        raise WorkspaceError("The session workspace is invalid.")
    try:
        context.workspace_path.chmod(SESSION_WORKSPACE_MODE)
    except OSError as exc:
        raise WorkspaceError("Could not prepare the session workspace.") from exc


PLANNING_COPY_PREFIX = "atoms-planning-copy-"
PLANNING_HOME_PREFIX = "atoms-planning-home-"
PLANNING_TEMP_PREFIX = "atoms-planning-"
PLANNING_COPY_IGNORED_NAMES = frozenset({".dsh-home", "node_modules"})


def _ignore_planning_copy_entries(
    _directory: str,
    names: list[str],
) -> set[str]:
    """Exclude runtime home and dependency trees from the planning snapshot."""
    return {name for name in names if name in PLANNING_COPY_IGNORED_NAMES}


def _create_planning_workspace_copy(workspace: Path) -> Path:
    """Copy the readable workspace into a disposable supervisor-owned temp dir."""
    session_name = workspace.name
    copy_root = Path(
        tempfile.mkdtemp(prefix=f"{PLANNING_COPY_PREFIX}{session_name}-"),
    )
    try:
        shutil.copytree(
            workspace,
            copy_root,
            dirs_exist_ok=True,
            symlinks=True,
            ignore=_ignore_planning_copy_entries,
        )
        # Keep the copy root 0700 regardless of the source root mode so the
        # child can create its temporary `.dsh-home` outside the real workspace.
        copy_root.chmod(SESSION_WORKSPACE_MODE)
    except (OSError, shutil.Error) as exc:
        shutil.rmtree(copy_root, ignore_errors=True)
        raise WorkspaceError(
            "Could not prepare the read-only planning workspace.",
        ) from exc
    return copy_root


def _create_planning_temp_home(session_id: str) -> Path:
    """Create a disposable Harness home outside the real session workspace."""
    home = Path(
        tempfile.mkdtemp(prefix=f"{PLANNING_HOME_PREFIX}{session_id}-"),
    )
    home.chmod(SESSION_WORKSPACE_MODE)
    return home


def cleanup_planning_workspace_copy(path: Path) -> None:
    """Remove a disposable planning workspace copy or temp home."""
    if not path.name.startswith(PLANNING_TEMP_PREFIX):
        return
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink():
        with contextlib.suppress(OSError):
            path.unlink()
        return
    if is_privileged_supervisor():
        try:
            if path.lstat().st_uid != os.geteuid():
                _reclaim_tree(path, os.geteuid(), os.getegid())
        except OSError:
            pass
    # A planning copy can contain read-only app/ directories (0555) preserved
    # from the real workspace; make directories owner-writable before unlinking
    # their children. Symlinks are never followed.
    for root, dir_names, file_names in os.walk(
        path,
        topdown=True,
        followlinks=False,
    ):
        root_path = Path(root)
        with contextlib.suppress(OSError):
            root_path.chmod(0o700)
        dir_names[:] = [
            name for name in dir_names if not (root_path / name).is_symlink()
        ]
        for name in file_names:
            target = root_path / name
            if target.is_symlink():
                continue
            with contextlib.suppress(OSError):
                target.chmod(0o600)
    with contextlib.suppress(OSError):
        path.chmod(0o700)
    shutil.rmtree(path, ignore_errors=True)


def prepare_planning_isolation(
    workspace_service: WorkspaceService,
    session_id: str,
) -> IsolationContext:
    """Prepare a read-only planning turn without mutating the real workspace.

    On the non-root dev fallback and when a root-owned workspace is already
    confined to its session uid, the child reads the real workspace directly
    with a disposable Harness home under the system temp directory (so no
    ``.dsh-home`` is written into the workspace). For a fresh supervisor-owned
    workspace on the root branch, the child runs against a disposable copy
    owned by the session uid because the capability-restricted root supervisor
    cannot change the real workspace ownership before guard verification. In
    every branch the real workspace modes, ownership, tree, and staging dir are
    never created or modified; the guard patch is prechecked by the supervisor
    before this call.
    """
    parsed = parse_session_id(session_id)
    workspace = workspace_service.workspace_path(parsed)
    if not workspace.is_dir() or workspace.is_symlink():
        raise WorkspaceError("The session workspace does not exist.")
    staging_path = workspace_service.staging_path(parsed)

    if not is_privileged_supervisor():
        if not _dev_fallback_allowed():
            raise WorkspaceError(
                "The non-root worker fallback is disabled outside development "
                "environments; run the worker as root for per-session isolation.",
            )
        logger.warning(
            "Worker running as non-root: per-session uid isolation and staging "
            "protection are DISABLED; using the development fallback because "
            "ATOMS_BACKEND_ENVIRONMENT is %r.",
            settings.environment,
        )
        temp_home = _create_planning_temp_home(str(parsed))
        return IsolationContext(
            session_id=str(parsed),
            workspace_path=workspace,
            staging_path=staging_path,
            dsh_home=temp_home,
            uid=None,
            gid=None,
            mode=ISOLATION_MODE_DEV_FALLBACK,
            planning_cleanup_path=temp_home,
        )

    supervisor_uid = os.geteuid()
    workspaces_root = workspace_service.workspaces_root()
    uid = allocate_session_uid(str(parsed), workspace, workspaces_root)
    owner = workspace.stat().st_uid
    if owner == supervisor_uid:
        copy_root = _create_planning_workspace_copy(workspace)
        try:
            _chown_tree(copy_root, uid, uid)
        except OSError as exc:
            shutil.rmtree(copy_root, ignore_errors=True)
            raise WorkspaceError(
                "Could not prepare the read-only planning workspace.",
            ) from exc
        return IsolationContext(
            session_id=str(parsed),
            workspace_path=copy_root,
            staging_path=staging_path,
            dsh_home=copy_root / ".dsh-home",
            uid=uid,
            gid=uid,
            mode=ISOLATION_MODE_ROOT_UID,
            planning_cleanup_path=copy_root,
        )
    if owner == uid:
        temp_home = _create_planning_temp_home(str(parsed))
        try:
            os.chown(temp_home, uid, uid, follow_symlinks=False)
        except OSError as exc:
            shutil.rmtree(temp_home, ignore_errors=True)
            raise WorkspaceError(
                "Could not prepare the read-only planning Harness home.",
            ) from exc
        return IsolationContext(
            session_id=str(parsed),
            workspace_path=workspace,
            staging_path=staging_path,
            dsh_home=temp_home,
            uid=uid,
            gid=uid,
            mode=ISOLATION_MODE_ROOT_UID,
            planning_cleanup_path=temp_home,
        )
    raise WorkspaceError("The session workspace is not supervisor-managed.")


def prepare_session_isolation(  # noqa: C901, PLR0912, PLR0915
    workspace_service: WorkspaceService,
    session_id: str,
    *,
    ensure_app_writable: bool = False,
    ensure_dsh_home: bool = True,
) -> IsolationContext:
    """Prepare per-session workspace/staging ownership and return the context.

    When ``ensure_app_writable`` is set (the Harness turn path), an existing
    session-owned workspace is briefly reclaimed to normalize a legacy
    read-only ``app/`` tree and then handed back before any session-uid child
    starts. Publish/finalize/restore paths pass False here because they
    reclaim ownership explicitly before touching workspace content.
    """
    parsed = parse_session_id(session_id)
    workspace = workspace_service.workspace_path(parsed)
    if not workspace.is_dir() or workspace.is_symlink():
        raise WorkspaceError("The session workspace does not exist.")
    staging_path = workspace_service.staging_path(parsed)
    dsh_home = workspace / ".dsh-home"
    owner = workspace.stat().st_uid

    if not is_privileged_supervisor():
        if not _dev_fallback_allowed():
            raise WorkspaceError(
                "The non-root worker fallback is disabled outside development "
                "environments; run the worker as root for per-session isolation.",
            )
        logger.warning(
            "Worker running as non-root: per-session uid isolation and staging "
            "protection are DISABLED; using the development fallback because "
            "ATOMS_BACKEND_ENVIRONMENT is %r.",
            settings.environment,
        )
        _ensure_owner_traversal(workspace)
        _ensure_owner_traversal(dsh_home)
        if ensure_dsh_home:
            workspace_service.ensure_dsh_home(parsed)
        if ensure_app_writable:
            try:
                ensure_app_tree_writable(workspace / APP_DIRNAME)
            except OSError as exc:
                raise WorkspaceError(
                    "Could not normalize the session workspace.",
                ) from exc
        context = IsolationContext(
            session_id=str(parsed),
            workspace_path=workspace,
            staging_path=staging_path,
            dsh_home=dsh_home,
            uid=None,
            gid=None,
            mode=ISOLATION_MODE_DEV_FALLBACK,
        )
        _ensure_staging_dirs(context, workspace_service)
        if ensure_dsh_home:
            _ensure_workspace_dsh_dirs(context)
        else:
            context.workspace_path.chmod(SESSION_WORKSPACE_MODE)
        return context

    supervisor_uid = os.geteuid()
    supervisor_gid = os.getegid()
    workspaces_root = workspace_service.workspaces_root()
    os.chown(workspaces_root, supervisor_uid, supervisor_gid, follow_symlinks=False)
    workspaces_root.chmod(WORKSPACES_ROOT_MODE)
    uid = allocate_session_uid(str(parsed), workspace, workspaces_root)
    context = IsolationContext(
        session_id=str(parsed),
        workspace_path=workspace,
        staging_path=staging_path,
        dsh_home=dsh_home,
        uid=uid,
        gid=uid,
        mode=ISOLATION_MODE_ROOT_UID,
    )
    _ensure_staging_dirs(
        context,
        workspace_service,
        owner_uid=supervisor_uid,
        owner_gid=supervisor_gid,
    )
    if owner == supervisor_uid:
        snapshot: dict[Path, tuple[int, int, int]] = {}
        created_dirs: list[Path] = []
        _record_tree_identity(workspace, snapshot)
        phase = "prepare"
        try:
            _ensure_owner_traversal(workspace)
            dsh_home_present = _record_tree_identity(dsh_home, snapshot)
            _ensure_owner_traversal(dsh_home)
            if ensure_dsh_home:
                if not dsh_home_present and _path_is_absent(dsh_home):
                    created_dirs.append(dsh_home)
                workspace_service.ensure_dsh_home(parsed)
                _ensure_workspace_dsh_dirs(
                    context,
                    snapshot=snapshot,
                    created_dirs=created_dirs,
                )
            else:
                context.workspace_path.chmod(SESSION_WORKSPACE_MODE)
            nested_modes: dict[Path, int] = {}
            phase = "normalize"
            _grant_workspace_traversal_modes(
                workspace,
                nested_modes,
                snapshot=snapshot,
            )
            ensure_app_tree_writable(workspace / APP_DIRNAME)
            phase = "handoff"
            # Leaves first, directories deepest-first, workspace root last.
            _chown_tree(workspace, uid, uid, restore_modes=nested_modes)
        except BaseException as exc:
            _rollback_workspace_preparation(
                workspace,
                snapshot,
                tuple(created_dirs),
            )
            if isinstance(exc, OSError):
                message = (
                    "Could not normalize the session workspace."
                    if phase == "normalize"
                    else "Could not prepare the session workspace."
                )
                raise WorkspaceError(message) from exc
            raise
    elif owner == uid:
        # Already confined to its session uid; the supervisor normally must
        # not enter it. For turns, briefly reclaim to normalize a legacy
        # read-only app/ tree, then hand the workspace back before spawn.
        if ensure_app_writable:
            reclaimed = False
            try:
                reclaim_workspace_for_supervisor(context, workspace_service)
                reclaimed = True
            finally:
                if reclaimed:
                    handoff_workspace_to_session(context, workspace_service)
    else:
        raise WorkspaceError("The session workspace is not supervisor-managed.")
    context.staging_path.chmod(SUPERVISOR_ONLY_MODE)
    return context


def _ensure_owner_traversal(path: Path) -> None:
    """Temporarily grant owner rwx to a real directory the current user owns."""
    try:
        info = os.lstat(path)
    except OSError:
        return
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return
    if info.st_uid != os.geteuid():
        return
    mode = stat.S_IMODE(info.st_mode)
    if (mode & 0o700) != 0o700:
        with contextlib.suppress(OSError):
            path.chmod(mode | 0o700)


def _grant_workspace_traversal_modes(
    workspace: Path,
    changed_modes: dict[Path, int],
    *,
    snapshot: dict[Path, tuple[int, int, int]] | None = None,
) -> None:
    """Grant owner rwx recursively so supervisor-owned workspace can be walked.

    Nested mode-000 directories anywhere in a supervisor-owned workspace would
    otherwise make ``_collect_tree_paths`` or ``ensure_app_tree_writable`` fail.
    Directories under ``app/`` are temporarily granted owner rwx so setup can
    descend and normalize them (dirs 0755, files 0644/0755); their original
    modes are not restored on success because the app contract normalizes them.
    Every other nested directory's original mode is recorded and restored
    before ownership handoff by ``_chown_tree``. When ``snapshot`` is supplied,
    every visited path's original owner/group/mode is recorded so a failed
    preparation can roll the workspace back transactionally. Symlinks are never
    followed.
    """
    app_root = workspace / APP_DIRNAME
    dsh_home = workspace / DSH_HOME_DIRNAME
    normalized_by_setup = {
        workspace,
        dsh_home,
        dsh_home / "tmp",
        dsh_home / ".cache",
    }

    def _visit(path: Path) -> None:
        try:
            info = os.lstat(path)
        except OSError:
            return
        if snapshot is not None:
            snapshot.setdefault(
                path,
                (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)),
            )
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            return
        mode = stat.S_IMODE(info.st_mode)
        if (
            path not in normalized_by_setup
            and (mode & 0o700) != 0o700
            and info.st_uid == os.geteuid()
        ):
            path.chmod(mode | 0o700)
            under_app = path == app_root or app_root in path.parents
            if not under_app:
                changed_modes.setdefault(path, mode)
        try:
            with os.scandir(path) as entries:
                children = [Path(entry.path) for entry in entries]
        except OSError:
            return
        for child in sorted(children):
            _visit(child)

    _visit(workspace)


def _record_tree_identity(
    path: Path,
    identities: dict[Path, tuple[int, int, int]],
) -> bool:
    """Capture a path's owner/group/mode on first sight; return if it exists."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    identities.setdefault(
        path,
        (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)),
    )
    return True


def _path_is_absent(path: Path) -> bool:
    """Return whether ``path`` is confirmed missing without following links."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _restore_workspace_snapshot(  # noqa: C901, PLR0915
    workspace: Path,
    snapshot: dict[Path, tuple[int, int, int]],
    *,
    created_dirs: frozenset[Path] = frozenset(),
) -> list[OSError]:
    """Best-effort capability-safe restore of captured workspace identities.

    Restores ownership and modes top-down. Directories are temporarily owned by
    the supervisor and granted owner rwx before descending so a partially
    handed-off tree can be recovered without CAP_FOWNER/CAP_DAC_OVERRIDE. Every
    failing operation is collected and the remaining paths are still restored.
    Directories that setup created are removed instead of restored, while their
    parents are still temporarily traversable. Symlinks are never followed and
    are only lchowned back to their original owner.
    """
    errors: list[OSError] = []
    children: dict[Path, list[Path]] = {path: [] for path in snapshot}
    for path in snapshot:
        if path != workspace and path.parent in children:
            children[path.parent].append(path)
    for child_paths in children.values():
        child_paths.sort()
    supervisor_uid = os.geteuid()
    supervisor_gid = os.getegid()

    def _chown_supervisor(path: Path) -> None:
        try:
            os.chown(
                path,
                supervisor_uid,
                supervisor_gid,
                follow_symlinks=False,
            )
        except OSError as exc:
            errors.append(exc)

    def _chmod(path: Path, mode: int) -> None:
        try:
            path.chmod(mode)
        except OSError as exc:
            errors.append(exc)

    def _restore(path: Path) -> None:  # noqa: C901, PLR0912
        target = snapshot.get(path)
        if target is None:
            return
        target_uid, target_gid, target_mode = target
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return
        except OSError as exc:
            errors.append(exc)
            return
        if stat.S_ISLNK(info.st_mode):
            try:
                os.chown(path, target_uid, target_gid, follow_symlinks=False)
            except OSError as exc:
                errors.append(exc)
            return
        _chown_supervisor(path)
        try:
            info = os.lstat(path)
        except OSError as exc:
            errors.append(exc)
            return
        if stat.S_ISDIR(info.st_mode):
            child_paths = children.get(path, [])
            current_mode = stat.S_IMODE(info.st_mode)
            if (child_paths or path in created_dirs) and (
                current_mode & 0o700
            ) != 0o700:
                current_mode |= 0o700
                _chmod(path, current_mode)
            for child in child_paths:
                _restore(child)
            if path in created_dirs:
                try:
                    path.rmdir()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    errors.append(exc)
                else:
                    return
            if current_mode != target_mode:
                _chmod(path, target_mode)
        elif stat.S_ISREG(info.st_mode) and stat.S_IMODE(info.st_mode) != target_mode:
            _chmod(path, target_mode)
        if (target_uid, target_gid) != (supervisor_uid, supervisor_gid):
            try:
                os.chown(path, target_uid, target_gid, follow_symlinks=False)
            except OSError as exc:
                errors.append(exc)

    _restore(workspace)
    workspace_target = snapshot.get(workspace)
    if workspace_target is not None:
        try:
            os.chown(
                workspace,
                workspace_target[0],
                workspace_target[1],
                follow_symlinks=False,
            )
        except OSError as exc:
            errors.append(exc)
    return errors


def _rollback_workspace_preparation(
    workspace: Path,
    snapshot: dict[Path, tuple[int, int, int]],
    created_dirs: tuple[Path, ...],
) -> None:
    """Restore workspace identities and remove dirs created during setup."""
    created_paths = set(created_dirs)
    for path in created_paths:
        if path in snapshot:
            continue
        try:
            info = os.lstat(path)
        except OSError:
            continue
        snapshot.setdefault(
            path,
            (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)),
        )
    errors = _restore_workspace_snapshot(
        workspace,
        snapshot,
        created_dirs=frozenset(created_paths),
    )
    if errors:
        logger.warning(
            "Session workspace rollback restore incomplete: "
            "event=session_workspace_rollback_failed",
        )


def _reclaim_tree(
    path: Path,
    uid: int,
    gid: int,
    *,
    ensure_traversable: bool = False,
) -> None:
    """Recursively reclaim a tree top-down for the supervisor.

    The first chown gives the supervisor ownership of ``path`` itself; after
    that it can list and recurse into each child even without
    ``CAP_DAC_OVERRIDE``. With ``ensure_traversable`` any owned directory whose
    mode hides owner rwx is normalized before scanning, so a damaged mode-000
    workspace/app tree cannot block preparation. Symlinks are never followed.
    """
    os.chown(path, uid, gid, follow_symlinks=False)
    info = os.lstat(path)
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return
    if ensure_traversable:
        mode = stat.S_IMODE(info.st_mode)
        if (mode & 0o700) != 0o700:
            path.chmod(mode | 0o700)
    with os.scandir(path) as entries:
        children = list(entries)
    for entry in children:
        child = Path(entry.path)
        if entry.is_symlink():
            os.chown(child, uid, gid, follow_symlinks=False)
        elif entry.is_dir(follow_symlinks=False):
            _reclaim_tree(
                child,
                uid,
                gid,
                ensure_traversable=ensure_traversable,
            )
        else:
            os.chown(child, uid, gid, follow_symlinks=False)


def reclaim_workspace_for_supervisor(
    context: IsolationContext,
    workspace_service: WorkspaceService,
) -> None:
    """Temporarily give the root supervisor ownership of a session workspace.

    Used only for trusted supervisor steps (opening build logs, copying the
    built ``dist/`` into staging, writing ``publish.json``). While the
    supervisor owns the tree it also normalizes ``app/`` modes so legacy
    read-only copies become owner-writable before any session-uid child runs.
    The workspace is handed back to the session uid with
    :func:`handoff_workspace_to_session` before any untrusted process runs and
    in every exit path. On the non-root dev fallback the current user already
    owns the tree, so only the mode normalization runs.
    """
    workspace = workspace_service.workspace_path(parse_session_id(context.session_id))
    if context.is_root_uid_isolation:
        supervisor_uid = os.geteuid()
        try:
            owner = workspace.lstat().st_uid
        except OSError as exc:
            raise WorkspaceError("The session workspace does not exist.") from exc
        if owner != supervisor_uid:
            try:
                _reclaim_tree(
                    workspace,
                    supervisor_uid,
                    os.getegid(),
                    ensure_traversable=True,
                )
            except OSError as exc:
                raise WorkspaceError(
                    "Could not reclaim the session workspace."
                ) from exc
    try:
        ensure_app_tree_writable(workspace / APP_DIRNAME)
    except OSError as exc:
        raise WorkspaceError("Could not normalize the session workspace.") from exc


def handoff_workspace_to_session(
    context: IsolationContext,
    workspace_service: WorkspaceService,
) -> None:
    """Hand a supervisor-owned workspace tree back to its session uid."""
    if not context.is_root_uid_isolation:
        return
    if context.uid is None or context.gid is None:
        return
    workspace = workspace_service.workspace_path(parse_session_id(context.session_id))
    try:
        # chmod before chown: after _chown_tree the workspace root belongs to
        # the session uid, and a capability-restricted root supervisor without
        # CAP_FOWNER can no longer chmod it (EPERM).
        workspace.chmod(SESSION_WORKSPACE_MODE)
        _chown_tree(workspace, context.uid, context.gid)
    except OSError as exc:
        raise WorkspaceError("Could not hand off the session workspace.") from exc


@dataclass(frozen=True, slots=True)
class DshHomeOwnership:
    """Ownership/mode state needed to restore a maintained ``.dsh-home``."""

    workspace_uid: int
    workspace_gid: int
    workspace_mode: int
    reclaimed_workspace: bool = False
    workspace_mode_changed: bool = False
    dsh_home_uid: int | None = None
    dsh_home_gid: int | None = None
    reclaimed_dsh_home: bool = False
    changed_modes: tuple[tuple[Path, int], ...] = ()


def _grant_dsh_traversal_modes(
    path: Path,
    changed_modes: dict[Path, int],
) -> None:
    """Recursively grant owner rwx to real directories, recording prior modes."""
    try:
        info = os.lstat(path)
    except OSError:
        return
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return
    mode = stat.S_IMODE(info.st_mode)
    if (mode & 0o700) != 0o700:
        try:
            path.chmod(mode | 0o700)
        except OSError:
            return
        changed_modes.setdefault(path, mode)
    try:
        with os.scandir(path) as entries:
            children = [Path(entry.path) for entry in entries]
    except OSError:
        return
    for child in children:
        _grant_dsh_traversal_modes(child, changed_modes)


def _reclaim_dsh_directory(
    path: Path,
    uid: int,
    gid: int,
    changed_modes: dict[Path, int],
) -> None:
    """Chown ``.dsh-home`` top-down for the supervisor without DAC override.

    Every directory is granted owner rwx immediately after chowning so a
    damaged mode (for example 000) never blocks recursion; prior modes are
    recorded for :func:`handoff_dsh_home_to_session`.
    """
    os.chown(path, uid, gid, follow_symlinks=False)
    try:
        info = os.lstat(path)
    except OSError:
        return
    if stat.S_ISLNK(info.st_mode):
        return
    if stat.S_ISDIR(info.st_mode):
        mode = stat.S_IMODE(info.st_mode)
        if (mode & 0o700) != 0o700:
            path.chmod(mode | 0o700)
            changed_modes.setdefault(path, mode)
        with os.scandir(path) as entries:
            children = list(entries)
        for entry in children:
            child = Path(entry.path)
            if entry.is_symlink():
                os.chown(child, uid, gid, follow_symlinks=False)
            elif entry.is_dir(follow_symlinks=False):
                _reclaim_dsh_directory(child, uid, gid, changed_modes)
            else:
                os.chown(child, uid, gid, follow_symlinks=False)
    else:
        os.chown(path, uid, gid, follow_symlinks=False)


def _restore_dsh_tree(
    path: Path,
    target_uid: int,
    target_gid: int,
    changed_modes: dict[Path, int],
) -> None:
    """Restore modes and session ownership bottom-up without following links."""
    try:
        info = os.lstat(path)
    except OSError:
        return
    if stat.S_ISLNK(info.st_mode):
        with contextlib.suppress(OSError):
            os.chown(path, target_uid, target_gid, follow_symlinks=False)
        return
    if stat.S_ISDIR(info.st_mode):
        mode = stat.S_IMODE(info.st_mode)
        if (mode & 0o700) != 0o700:
            try:
                path.chmod(mode | 0o700)
                changed_modes.setdefault(path, mode)
            except OSError:
                pass
        try:
            with os.scandir(path) as entries:
                children = [Path(entry.path) for entry in entries]
        except OSError:
            children = []
        for child in children:
            _restore_dsh_tree(child, target_uid, target_gid, changed_modes)
        original_mode = changed_modes.get(path)
        if original_mode is not None:
            with contextlib.suppress(OSError):
                path.chmod(original_mode)
        with contextlib.suppress(OSError):
            os.chown(path, target_uid, target_gid, follow_symlinks=False)
        return
    with contextlib.suppress(OSError):
        os.chown(path, target_uid, target_gid, follow_symlinks=False)


def _restore_dsh_modes_tree(
    path: Path,
    changed_modes: dict[Path, int],
    errors: list[OSError],
) -> None:
    """Restore recorded directory modes deepest-first with safe traversal."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    except OSError as exc:
        errors.append(exc)
        return
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return
    mode = stat.S_IMODE(info.st_mode)
    if (mode & 0o700) != 0o700:
        try:
            path.chmod(mode | 0o700)
            changed_modes.setdefault(path, mode)
        except OSError as exc:
            errors.append(exc)
    try:
        with os.scandir(path) as entries:
            children = [Path(entry.path) for entry in entries]
    except OSError as exc:
        errors.append(exc)
        children = []
    for child in children:
        _restore_dsh_modes_tree(child, changed_modes, errors)
    original_mode = changed_modes.get(path)
    if original_mode is not None:
        try:
            path.chmod(original_mode)
        except OSError as exc:
            errors.append(exc)


def reclaim_dsh_home_for_supervisor(  # noqa: C901, PLR0912, PLR0915
    workspace: Path,
) -> DshHomeOwnership | None:
    """Make ``workspace/.dsh-home`` traversable for trusted maintenance.

    A capability-restricted root worker has ``CAP_CHOWN`` but no
    ``CAP_DAC_OVERRIDE``/``CAP_FOWNER``, so it cannot enter a session-owned
    ``0700`` workspace directory. The supervisor first temporarily takes
    ownership of the workspace root (and grants owner rwx if a damaged mode
    hides it), then reclaims the ``.dsh-home`` subtree top-down, granting owner
    rwx to every nested directory before recursing. The returned state is
    restored by :func:`handoff_dsh_home_to_session`. On the non-root dev
    fallback the current user must own the workspace; owner rwx is temporarily
    granted to the workspace root and nested ``.dsh-home`` directories and
    restored on handoff. Symlinked ``.dsh-home`` paths are never followed.
    """
    dsh_home = workspace / DSH_HOME_DIRNAME
    try:
        ws_info = os.lstat(workspace)
    except OSError:
        return None
    if stat.S_ISLNK(ws_info.st_mode) or not stat.S_ISDIR(ws_info.st_mode):
        return None
    privileged = is_privileged_supervisor()
    current_uid = os.geteuid()
    current_gid = os.getegid()
    ws_uid = ws_info.st_uid
    ws_gid = ws_info.st_gid
    ws_mode = stat.S_IMODE(ws_info.st_mode)
    reclaimed_workspace = False
    workspace_mode_changed = False
    dsh_uid: int | None = None
    dsh_gid: int | None = None
    reclaimed_dsh_home = False
    changed_modes: dict[Path, int] = {}
    try:
        if privileged:
            if ws_uid != current_uid:
                if not (UID_RANGE_START <= ws_uid <= UID_RANGE_END):
                    raise WorkspaceError(
                        "The session workspace is not session-managed.",
                    )
                os.chown(workspace, current_uid, current_gid, follow_symlinks=False)
                reclaimed_workspace = True
            if (ws_mode & 0o700) != 0o700:
                workspace.chmod(ws_mode | 0o700)
                workspace_mode_changed = True
        else:
            if ws_uid != current_uid:
                return None
            if (ws_mode & 0o700) != 0o700:
                try:
                    workspace.chmod(ws_mode | 0o700)
                except OSError:
                    return None
                workspace_mode_changed = True
        try:
            dsh_info = os.lstat(dsh_home)
        except OSError:
            dsh_info = None
        if (
            dsh_info is not None
            and stat.S_ISDIR(dsh_info.st_mode)
            and not stat.S_ISLNK(dsh_info.st_mode)
        ):
            dsh_uid = dsh_info.st_uid
            dsh_gid = dsh_info.st_gid
            if privileged:
                if dsh_uid != current_uid:
                    if not (UID_RANGE_START <= dsh_uid <= UID_RANGE_END):
                        raise WorkspaceError(
                            "The session Harness home is not session-managed.",
                        )
                    # Mark reclamation started before any nested chown so a
                    # partial failure rollback restores the whole subtree.
                    reclaimed_dsh_home = True
                    _reclaim_dsh_directory(
                        dsh_home,
                        current_uid,
                        current_gid,
                        changed_modes,
                    )
                else:
                    _grant_dsh_traversal_modes(dsh_home, changed_modes)
            else:
                _grant_dsh_traversal_modes(dsh_home, changed_modes)
        changed = (
            reclaimed_workspace
            or workspace_mode_changed
            or reclaimed_dsh_home
            or bool(changed_modes)
        )
        if not changed:
            return None
        return DshHomeOwnership(
            workspace_uid=ws_uid,
            workspace_gid=ws_gid,
            workspace_mode=ws_mode,
            reclaimed_workspace=reclaimed_workspace,
            workspace_mode_changed=workspace_mode_changed,
            dsh_home_uid=dsh_uid,
            dsh_home_gid=dsh_gid,
            reclaimed_dsh_home=reclaimed_dsh_home,
            changed_modes=tuple(changed_modes.items()),
        )
    except BaseException:
        # Restore any partially reclaimed ownership/modes, isolating each
        # restore step so workspace ownership is always restored.
        if reclaimed_dsh_home and dsh_uid is not None and dsh_gid is not None:
            with contextlib.suppress(OSError):
                _restore_dsh_tree(
                    dsh_home,
                    dsh_uid,
                    dsh_gid,
                    dict(changed_modes),
                )
        elif changed_modes:
            restore_errors: list[OSError] = []
            _restore_dsh_modes_tree(dsh_home, changed_modes, restore_errors)
            if restore_errors:
                logger.warning(
                    "Harness home rollback restore incomplete: "
                    "event=harness_home_rollback_failed",
                )
        if workspace_mode_changed:
            with contextlib.suppress(OSError):
                workspace.chmod(ws_mode)
        if reclaimed_workspace:
            with contextlib.suppress(OSError):
                os.chown(workspace, ws_uid, ws_gid, follow_symlinks=False)
        raise


def handoff_dsh_home_to_session(
    workspace: Path,
    ownership: DshHomeOwnership | None,
) -> None:
    """Restore ownership and modes captured while maintaining ``.dsh-home``."""
    if ownership is None:
        return
    dsh_home = workspace / DSH_HOME_DIRNAME
    errors: list[OSError] = []
    changed_modes = dict(ownership.changed_modes)
    if ownership.dsh_home_uid is not None and ownership.dsh_home_gid is not None:
        if ownership.reclaimed_dsh_home:
            try:
                _restore_dsh_tree(
                    dsh_home,
                    ownership.dsh_home_uid,
                    ownership.dsh_home_gid,
                    changed_modes,
                )
            except OSError as exc:
                errors.append(exc)
        else:
            _restore_dsh_modes_tree(dsh_home, changed_modes, errors)
    try:
        if ownership.workspace_mode_changed:
            workspace.chmod(ownership.workspace_mode)
    except OSError as exc:
        errors.append(exc)
    try:
        if ownership.reclaimed_workspace:
            os.chown(
                workspace,
                ownership.workspace_uid,
                ownership.workspace_gid,
                follow_symlinks=False,
            )
    except OSError as exc:
        errors.append(exc)
    if errors:
        logger.warning(
            "Harness home handoff restore incomplete: "
            "event=harness_home_handoff_failed",
        )
        raise WorkspaceError(
            "Could not hand off the session Harness home.",
        ) from errors[0]


def gateway_base_url(session_id: str) -> str:
    """Return the session-attributed internal model gateway base URL."""
    canonical_session_id = str(parse_session_id(session_id))
    return (
        f"{settings.internal_api_base_url.rstrip('/')}"
        f"/internal/llm/sessions/{canonical_session_id}/v1"
    )


def file_mode(path: Path) -> int:
    """Return the permission bits for a path (helper for verification)."""
    return stat.S_IMODE(path.stat().st_mode)
