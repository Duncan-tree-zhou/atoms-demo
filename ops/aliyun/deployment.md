# Deployment

Part of the [Aliyun operations index](../../ALIYUN.md). Access details: [Access and credentials](access.md). Environment and preflight: [Environment and preflight](environment.md). Stack details and isolation: [Runtime stack](runtime.md).

## Host baseline

- Use Workbench CLI: `workbench exec` for non-interactive commands, `workbench connect` for an interactive shell, and `workbench upload` / `download` for files. Public SSH 22 is closed; do not install new credentials on the server without owner approval.
- `workbench exec` defaults to a 30s command timeout. Always pass `--timeout` (for example `--timeout 1800`) for image builds, uploads, pulls, and compose startup.
- For backups and deployments, transfer a `git archive` of the exact merged SHA with `workbench upload`. This avoids putting GitHub credentials on the ECS.
- Docker on Alibaba Cloud Linux 4 is provided by Moby; Compose is the plugin. They were installed on the target on 2026-12-18 (`moby 29.5.1`, `docker-compose-plugin 2.26.1`). If a fresh host is missing them and the owner has confirmed installing:

  ```bash
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 600 -c \
    "dnf -y install moby docker-compose-plugin && systemctl enable --now docker"
  ```

  `workbench exec` runs as root on this instance. Docker Hub is not reachable from the ECS; configure the daemon registry mirror as described in [Runtime stack](runtime.md#docker-registry-and-package-mirrors-on-the-ecs) (already done on the target).
- Create the deployment layout only if needed:

  ```text
  /opt/atoms-demo/
    .env                      # runtime secrets, mode 600 root:root, never committed
    releases/<sha>/           # immutable contents of a merged commit
    current -> releases/<sha> # active release symlink
    data/                     # 755 root:root, persistent data outside releases
      workspaces/             # 711 root:root; per-session 0700 dirs owned by session uid
        <id>/                 # .dsh-home/, requirements.md, publish.json, app/, logs/
      staging/                # 700 root:root; worker supervisor-only dist snapshots
      published/              # 755 root:root; static sites served read-only at /p/<id>/
      session-storage/        # 700 root:root; backend-only website data JSONL (created lazily)
        <id>/                 # 0700 root:root; <collection>.jsonl files 0600 root:root
      media-blobs/            # 700 root:root; backend-only content-addressed media blobs (#183)
      media-uploads/          # 700 root:root; backend-only chunked upload staging (#183)
      published-media/        # 755 root:root; backend rw, proxy /srv/media:ro for /m/* (#183)
        m/<public_token>/     # immutable published media variants (<variant>.<ext>)
    backups/                  # database backups
  ```

  `current` points at the last known-good release. Persistent data and named volumes (Postgres, Redis, Caddy certs) stay outside release directories so deploys and rollbacks do not replace data. Ops owns and documents the exact layout in [Runtime stack](runtime.md#persistent-data-layout-and-host-permissions). Data dirs are owned by `root:root` because the trusted backend API and worker supervisor run as root inside their containers with restricted capabilities; do not `chown` them to `10001`.
- Check the server's `.env` names against the repo's `ops/.env.example`. Do not invent secret values. If a required value is missing, stop and ask the owner; never write it into a tracked file.

## Deployment contract

Inputs: an owner/PO-approved task and merged commit SHA, repo code, and the server-side `.env`.

1. **Verify the SHA.** Locally fetch `origin`, resolve the approved `main` commit, and confirm it is merged and reviewed. Reject an unmerged branch, a dirty tree, or a commit not passed through the review gates. Record the SHA. Deploy only a merged `main` that includes the stack's service entrypoints (the worker requires `atoms_backend.worker` from issue #16).
2. **Claim the deploy slot.** Post the intended SHA in Orca and on the relevant issue. Only one deployment may run at a time. If another is active, wait.
3. **Transfer an immutable archive.**

   ```bash
   git fetch origin
   DEPLOY_SHA=$(git rev-parse origin/main)   # verify this is the approved SHA first
   ARCHIVE="/tmp/atoms-demo-$DEPLOY_SHA.tar.gz"
   git archive --format=tar.gz -o "$ARCHIVE" "$DEPLOY_SHA"
   workbench upload "$ARCHIVE" /tmp/ --instance-id "$INSTANCE_ID" --region "$REGION_ID" --force
   workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 300 -c \
     "set -e; mkdir -p /opt/atoms-demo/releases/$DEPLOY_SHA; tar -xzf /tmp/atoms-demo-$DEPLOY_SHA.tar.gz -C /opt/atoms-demo/releases/$DEPLOY_SHA; rm -f /tmp/atoms-demo-$DEPLOY_SHA.tar.gz"
   ```

   Do not use a branch's working tree as the release. Keep the SHA in the release path for traceability.
4. **Build before switching traffic.**

   ```bash
   workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 1800 -c \
     "cd /opt/atoms-demo/releases/$DEPLOY_SHA && \
      ATOMS_DEMO_VERSION=$DEPLOY_SHA docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml build"
   ```

   The repo's compose file must exist and define the services (`proxy`, `frontend`, `internal-gateway`, `backend`, `worker`, `migrator`, `postgres`, `redis`). If it is missing or the build fails, stop, report, and do not switch `current`. Tagging images with `ATOMS_DEMO_VERSION=$DEPLOY_SHA` keeps rollback images intact. If the static `ffmpeg-7.0.2-amd64-static.tar.xz` download stalls from the Hangzhou ECS, override the mirror URL on the build command (`FFMPEG_STATIC_URL=<mirror-url> ATOMS_DEMO_VERSION=$DEPLOY_SHA docker compose ... build`, or `docker compose ... build --build-arg FFMPEG_STATIC_URL=<mirror-url>`); exact `sha256sum` verification remains enforced unconditionally.
5. **Back up and migrate (if this release changes the schema).** Take a PostgreSQL backup first:

   ```bash
   workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 300 -c \
     "cd /opt/atoms-demo && mkdir -p backups && \
      docker compose --env-file .env -f current/ops/compose.yaml exec -T postgres \
      sh -c 'pg_dump -U \"\$POSTGRES_USER\" \"\$POSTGRES_DB\"' > backups/pre-$DEPLOY_SHA.sql"
   ```

   Verify the backup file is non-empty. The stack's `migrator` service runs `alembic upgrade head` as a separate one-shot step before the backend starts. If the migration fails or is destructive without a rollback plan, stop and roll back; do not edit production data by hand.
6. **Switch and start.**

   ```bash
   workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 600 -c \
     "ln -sfn /opt/atoms-demo/releases/$DEPLOY_SHA /opt/atoms-demo/current && \
      cd /opt/atoms-demo/current && \
      ATOMS_DEMO_VERSION=$DEPLOY_SHA docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml up -d"
   ```

   Use `up -d` only. Never `docker compose down -v`; never remove volumes or data.
   Batch releases adding the pinned `api-proxy` network create that new internal network and recreate `proxy`/`backend` (existing `edge` network is unchanged); verify `docker network inspect atoms-demo_api-proxy` shows `172.30.0.0/24`, proxy `172.30.0.2`, backend `172.30.0.3`, and backend env `ATOMS_BACKEND_TRUSTED_PROXY_CIDRS` is `172.30.0.2/32`. Do not edit the IPAM of the existing `edge` network in place (Compose cannot update an attached network safely).
7. **Do not clean up previous releases immediately.** Keep at least the last known-good release and its images for rollback. Never delete the release `current` points to. Once the new release is verified healthy, follow [Post-Deploy Disk Retention & Pruning](#post-deploy-disk-retention--pruning-213) to keep disk headroom above `40%` free.

- The public edge must terminate HTTPS on 443 and redirect HTTP 80 to HTTPS. Only 80/443 (plus ICMP) are public. Keep PostgreSQL, Redis, backend, worker, and internal APIs private; `/internal/*` must return 404 publicly.
- TLS certificates are obtained and renewed by Caddy via ACME (ports 80/443) and stored in the `caddy_data` volume. Do not change DNS or ICP records to do it.
- All services are defined together in `ops/compose.yaml` and built/started with `docker compose build` + `docker compose up -d` (owner directive); do not introduce a non-compose deployment path or external/managed PostgreSQL/Redis.

## Public host and legacy redirect (#88)

- Canonical public origin is `https://aether.treezh.com` (`ATOMS_BACKEND_PUBLIC_ORIGIN=https://aether.treezh.com`). The production `/opt/atoms-demo/.env` keeps the dual-address `ATOMS_DOMAIN="aether.treezh.com, atoms.treezh.com"` so Caddy terminates HTTPS for both hosts while legacy DNS/links remain valid. Keep the existing `atoms.treezh.com` DNS A record and `ATOMS_DOMAIN` value during this stage; do not retire them without owner approval.
- In `ops/proxy/Caddyfile`, the dual-address site block matches Host `atoms.treezh.com` first and returns a `308` permanent redirect to `https://aether.treezh.com{uri}` for every path and query string (including `/`, `/login`, `/api/*`, `/p/<id>/...`, and `/internal*`), preserving the HTTP method for POSTs. Host `aether.treezh.com` serves the console, `/api/*` + WebSocket, and `/p/*` as before, and keeps `/internal*` at `404`. TLS/ACME, Caddy log redaction (`format filter` / header delete), the pinned `api-proxy` upstream `172.30.0.3:8000`, and trusted-proxy headers are unchanged. The Caddyfile also validates with a single-address env `ATOMS_DOMAIN=aether.treezh.com` (the legacy-host matcher then matches nothing).
- **Rollback**: restore the previous merged release SHA (or point `current` back per [Rollback and incidents](rollback.md)); if only the Caddyfile change must be reverted, restore the previous release's `ops/proxy/Caddyfile` and rebuild/restart only the SHA-tagged `proxy` service. The previous Caddyfile returns to dual-serve (atoms served directly, no redirect) while the `atoms.treezh.com` DNS record is kept; document that legacy behavior and do not edit `/opt/atoms-demo/.env`, data, releases, or volumes.

## Phase 1 Multi-Account RBAC Rollout (Bootstrap & Backfill, #201)

When deploying the Phase 1 Multi-Account RBAC release (Backend #199 + Frontend #200 + Ops #201 merged to `main`), run the standard deployment contract steps 1–6 above **plus** this exact out-of-band user bootstrap and ownership verification sequence.

> **Zero-secret rule:** Never pass passwords on the CLI (`argv`), never use `echo 'secret' | ...` inside `workbench exec -c` (which is recorded in Aliyun Cloud Assistant invocation history and shell history), never write user passwords or PBKDF2 hashes into `/opt/atoms-demo/.env`, `ops/**`, or Git, and never echo passwords to stdout or logs.

### 1. Pre-deploy backup, schema migration, and stack start

1. Take and verify a non-empty pre-deploy PostgreSQL dump (`backups/pre-$DEPLOY_SHA.sql`, Deployment step 5 above). Because the RBAC migration adds `users` and enforces `NOT NULL` `owner_id` columns on `sessions` and `media_assets`, rolling back to a pre-RBAC release requires this backup plus owner/PO approval (see [Rollback and incidents](rollback.md)).
2. Build and start the release with `ATOMS_DEMO_VERSION=$DEPLOY_SHA` (Deployment steps 4 and 6).
   - `migrator` automatically runs `alembic upgrade head` (the single RBAC migration chained after `c8e2a4f1b6d9`), creating `users`, inserting a locked `tester` sentinel row (`role='user'`, `is_active=false`, unmatchable `password_hash='!uninitialized_bootstrap_required'`), backfilling all existing `sessions.owner_id` and `media_assets.owner_id` to `tester.id`, and enforcing `NOT NULL`.
   - `backend` starts with `ATOMS_BACKEND_ENVIRONMENT=production` (automatically disabling `/api/docs`, `/api/redoc`, and `/api/openapi.json`; removed scaffold routes `/api/redis/`, `/api/dummy/`, `/api/echo/` are absent).
   - Any pre-RBAC plain-string `auth:session:*` Redis keys fail closed (`401 not_authenticated`) on upgrade, forcing clean re-login without needing `FLUSHDB`.

### 2. Zero-secret Workbench bootstrap for `duncan` (`admin`) and `tester` (`user`)

Run this helper once for `duncan` (`admin`, `--max-retained-sessions 20`) and once for `tester` (`user`, `--max-retained-sessions 10`, activating the migration's locked sentinel row). The password is read silently into a local mode-`0600` temp file, uploaded via `workbench upload` into a mode-`0700` RAM-backed `/run` directory on the ECS, piped into `bootstrap-user --password-stdin`, and immediately shredded (`shred -u -z`) via an `EXIT` trap on both success and failure:

```bash
bootstrap_ecs_user() {
  local username="$1"
  local role="$2"
  local max_sessions="$3"

  (
    set -euo pipefail
    umask 077

    # Validate arguments before interpolating into remote command strings.
    case "$username" in ''|*[!A-Za-z0-9._@-]*) echo "Invalid username" >&2; exit 1 ;; esac
    case "$role" in user|admin) ;; *) echo "Invalid role: $role" >&2; exit 1 ;; esac
    case "$max_sessions" in ''|*[!0-9]*) echo "Invalid max_sessions" >&2; exit 1 ;; esac

    local local_pw="" remote_dir="" remote_cleaned=0 pw=""
    cleanup() {
      stty echo 2>/dev/null || true
      unset pw
      if [ -n "$local_pw" ]; then rm -f "$local_pw"; fi
      if [ -n "$remote_dir" ] && [ "$remote_cleaned" -eq 0 ]; then
        workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 60 -c \
          "shred -u -z '${remote_dir}/pw' 2>/dev/null || rm -f '${remote_dir}/pw'; rmdir '${remote_dir}' 2>/dev/null || true" >/dev/null 2>&1 || true
      fi
    }
    trap cleanup EXIT

    local_pw=$(mktemp /tmp/atoms-bootstrap-pw.XXXXXX)
    chmod 600 "$local_pw"

    # Read owner-supplied password silently (bash + zsh portable; zero shell history).
    printf 'Password for %s (%s): ' "$username" "$role" >&2
    stty -echo
    IFS= read -r pw
    stty echo
    printf '\n' >&2
    test -n "$pw" || { echo "Empty password refused" >&2; exit 1; }
    printf '%s\n' "$pw" > "$local_pw"
    unset pw

    # Allocate a private 0700 directory on RAM-backed /run (tmpfs) on the ECS.
    remote_dir=$(workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 60 -c \
      "umask 077; mktemp -d /run/atoms-bootstrap.XXXXXX" | tail -n 1 | tr -d '\r')
    case "$remote_dir" in
      /run/atoms-bootstrap.[A-Za-z0-9][A-Za-z0-9][A-Za-z0-9][A-Za-z0-9][A-Za-z0-9][A-Za-z0-9]) ;;
      *) echo "Unexpected remote temp dir: $remote_dir" >&2; exit 1 ;;
    esac

    # Upload mode-0600 password file and immediately wipe the local copy.
    workbench upload "$local_pw" "${remote_dir}/pw" -i "$INSTANCE_ID" -r "$REGION_ID" --force
    rm -f "$local_pw"
    local_pw=""

    # Pipe into bootstrap-user --password-stdin inside the running backend container,
    # then shred and remove the remote temp file unconditionally on EXIT.
    workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 120 -c \
      "set -eu; \
       trap 'shred -u -z \"${remote_dir}/pw\" 2>/dev/null || rm -f \"${remote_dir}/pw\"; rmdir \"${remote_dir}\" 2>/dev/null || true' EXIT; \
       chmod 600 \"${remote_dir}/pw\"; \
       cd /opt/atoms-demo/current && \
       docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml exec -T backend \
         python -m atoms_backend.cli bootstrap-user \
           --username \"${username}\" \
           --role \"${role}\" \
           --max-retained-sessions \"${max_sessions}\" \
           --active \
           --password-stdin < \"${remote_dir}/pw\""
    remote_cleaned=1
  )
}

# Provision the initial admin account and activate/set password for tester:
bootstrap_ecs_user duncan admin 20
bootstrap_ecs_user tester user 10
```

- Confirm zero leftover temp directories remain on the ECS:
  ```bash
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c "ls -ld /run/atoms-bootstrap.* 2>&1 || true"
  # Expect: No such file or directory
  ```

### 3. Verify pre-RBAC session & media ownership (`backfill-sessions`)

Run the frozen idempotent backfill/verification CLI command (exact flag `--username`, per `docs/API_CONTRACT.md`) to confirm zero orphaned sessions and that every `media_assets.owner_id` matches its owning `sessions.owner_id`:

```bash
workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 120 -c \
  "cd /opt/atoms-demo/current && \
   docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml exec -T backend \
     python -m atoms_backend.cli backfill-sessions --username tester"
```

### 4. Final backend check & post-deploy verification

- Confirm `backend` is running with `ATOMS_BACKEND_ENVIRONMENT=production` (restart `backend` with `docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml restart backend` if you need to force-close any idle pre-rotation WebSockets).
- Run the full post-deploy RBAC & security verification checklist in [Verification](verification.md#multi-account-rbac--production-hardening-201).

## Post-Deploy Disk Retention & Pruning (#213)

The ECS root volume (`/dev/vda3`, ~99 GiB) holds `/var/lib/containerd` (image layers and BuildKit overlayfs snapshots), `/var/lib/docker`, and `/opt/atoms-demo`. Because every release builds new SHA-tagged images (`atoms-demo-backend` is ~1.8 GiB) and BuildKit retains historical multi-stage build snapshots, unpruned deploys will steadily erode free space toward the `20%` media-upload cutoff (`ATOMS_MEDIA_DISK_MIN_FREE_PCT=20`, which returns `507 insufficient_storage`).

Run this retention procedure after a new release has been verified healthy (or whenever free disk drops below **`40%`**).

### Retention policy and non-negotiable guardrails

- **Retain**:
  - The active release resolved by `/opt/atoms-demo/current` and all 4 of its SHA-tagged images (`atoms-demo-backend`, `atoms-demo-frontend`, `atoms-demo-proxy`, `atoms-demo-internal-gateway`);
  - The previous **1–2** known-good rollback release directories under `/opt/atoms-demo/releases/` and all 4 SHA-tagged images for each retained rollback SHA;
  - Active/base images (`postgres:16-alpine`, `redis:7-alpine`, `caddy:2.10-alpine`, `node:26-trixie-slim`, `python:3.12-slim-trixie`);
  - All 4 active named Docker volumes (`atoms-demo_postgres_data`, `atoms-demo_redis_data`, `atoms-demo_caddy_data`, `atoms-demo_caddy_config`);
  - `/opt/atoms-demo/.env`, `/opt/atoms-demo/data/` (all workspaces, staging, published sites, session-storage, and media directories), and `/opt/atoms-demo/backups/` (especially pre-migration SQL dumps).
- **NEVER run blind prune commands**:
  - **NEVER** run `docker system prune -a --volumes`, `docker system prune --volumes`, `docker volume prune`, or `docker compose down -v`.
  - If any service is temporarily stopped or recreated during maintenance, blind `--volumes` or `volume prune` can permanently destroy PostgreSQL data, Redis session/auth state, or Caddy ACME certificates; blind `image prune -a` can also delete rollback images needed for emergency recovery.

### Step 1: Capture before-state & inspect active containers and volumes

Always verify running containers, their exact image IDs, and mounted volumes before deleting anything:

```bash
workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 120 -c '
set -eu
df -h /
docker system df
readlink -f /opt/atoms-demo/current
ls -lt /opt/atoms-demo/releases/
docker ps -a --format "table {{.Names}}\t{{.Status}}\t{{.Image}}"
docker ps -a -q | xargs -r docker inspect \
  --format "{{.Name}} | {{.Image}} | {{range .Mounts}}{{.Type}}:{{.Name}}->{{.Destination}} {{end}}"
docker volume ls
'
```

Identify the exact full 64-char SHA of `KEEP_CUR` (from `readlink -f /opt/atoms-demo/current`) and `KEEP_PREV` (the immediate rollback release; optionally also set `KEEP_PREV2` to retain 2 rollback releases).

### Step 2: Prune old releases, old `atoms-demo-*` image tags, and BuildKit cache

Pass explicit retained 64-char hex SHAs inside a subshell (so a validation abort never closes an interactive terminal) — never rely on wildcards without a guard check:

```bash
(
set -euo pipefail

KEEP_CUR="<current-release-sha>"
KEEP_PREV="<previous-rollback-sha>"
KEEP_PREV2=""   # optional second rollback SHA; leave empty to keep current + 1 rollback

# Validate strict 64-hex SHAs and distinctness locally before interpolating into the remote command.
is_sha64() { printf '%s\n' "$1" | grep -Eq '^[0-9a-f]{64}$'; }
is_sha64 "$KEEP_CUR" || { echo "ABORT: invalid 64-hex KEEP_CUR" >&2; exit 1; }
is_sha64 "$KEEP_PREV" || { echo "ABORT: invalid 64-hex KEEP_PREV" >&2; exit 1; }
if [ -n "$KEEP_PREV2" ]; then
  is_sha64 "$KEEP_PREV2" || { echo "ABORT: invalid 64-hex KEEP_PREV2" >&2; exit 1; }
fi
if [ "$KEEP_PREV" = "$KEEP_CUR" ] || { [ -n "$KEEP_PREV2" ] && { [ "$KEEP_PREV2" = "$KEEP_CUR" ] || [ "$KEEP_PREV2" = "$KEEP_PREV" ]; }; }; then
  echo "ABORT: KEEP_CUR, KEEP_PREV, and KEEP_PREV2 must be distinct SHAs" >&2
  exit 1
fi

workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 600 -c "
set -euo pipefail

KEEP_CUR='${KEEP_CUR}'
KEEP_PREV='${KEEP_PREV}'
KEEP_PREV2='${KEEP_PREV2}'

# Re-validate strict 64-hex SHAs, distinctness, and release directories remotely before any deletion.
is_sha64() { printf '%s\n' \"\$1\" | grep -Eq '^[0-9a-f]{64}\$'; }
is_sha64 \"\$KEEP_CUR\" || { echo 'ABORT: invalid 64-hex KEEP_CUR' >&2; exit 1; }
is_sha64 \"\$KEEP_PREV\" || { echo 'ABORT: invalid 64-hex KEEP_PREV' >&2; exit 1; }
if [ -n \"\$KEEP_PREV2\" ]; then
  is_sha64 \"\$KEEP_PREV2\" || { echo 'ABORT: invalid 64-hex KEEP_PREV2' >&2; exit 1; }
fi
if [ \"\$KEEP_PREV\" = \"\$KEEP_CUR\" ] || { [ -n \"\$KEEP_PREV2\" ] && { [ \"\$KEEP_PREV2\" = \"\$KEEP_CUR\" ] || [ \"\$KEEP_PREV2\" = \"\$KEEP_PREV\" ]; }; }; then
  echo 'ABORT: KEEP_CUR, KEEP_PREV, and KEEP_PREV2 must be distinct SHAs' >&2
  exit 1
fi

REAL_CUR=\$(basename \"\$(readlink -f /opt/atoms-demo/current)\")
if [ \"\$REAL_CUR\" != \"\$KEEP_CUR\" ] || [ ! -d \"/opt/atoms-demo/releases/\$KEEP_CUR\" ] || [ ! -d \"/opt/atoms-demo/releases/\$KEEP_PREV\" ]; then
  echo \"ABORT: verify KEEP_CUR (\$REAL_CUR) and KEEP_PREV dirs exist before pruning\" >&2
  exit 1
fi
if [ -n \"\$KEEP_PREV2\" ] && [ ! -d \"/opt/atoms-demo/releases/\$KEEP_PREV2\" ]; then
  echo 'ABORT: KEEP_PREV2 dir does not exist' >&2
  exit 1
fi

# 1. Remove old release directories (strictly keeping current + 1-2 rollback releases).
for d in /opt/atoms-demo/releases/*; do
  [ -d \"\$d\" ] || continue
  base=\$(basename \"\$d\")
  if [ \"\$base\" = \"\$KEEP_CUR\" ] || [ \"\$base\" = \"\$KEEP_PREV\" ] || { [ -n \"\$KEEP_PREV2\" ] && [ \"\$base\" = \"\$KEEP_PREV2\" ]; }; then
    echo \"KEEP release: \$base\"
    continue
  fi
  rm -rf \"\$d\"
done

# 2. Remove old unused atoms-demo-* image tags (never touching retained SHAs or active container images).
ACTIVE_IDS=\$(docker ps -a -q | xargs -r docker inspect --format '{{.Image}}')
docker images --no-trunc --format '{{.Repository}}|{{.Tag}}|{{.ID}}' | while IFS='|' read -r repo tag img_id; do
  case \"\$repo\" in atoms-demo-*) ;; *) continue ;; esac
  if [ \"\$tag\" = \"\$KEEP_CUR\" ] || [ \"\$tag\" = \"\$KEEP_PREV\" ] || { [ -n \"\$KEEP_PREV2\" ] && [ \"\$tag\" = \"\$KEEP_PREV2\" ]; }; then
    continue
  fi
  [ \"\$tag\" = '<none>' ] && continue
  if printf '%s\n' \"\$ACTIVE_IDS\" | grep -Fxq \"\$img_id\"; then
    echo \"PROTECT container image: \${repo}:\${tag}\"
    continue
  fi
  docker rmi \"\${repo}:\${tag}\" </dev/null >/dev/null || true
done

# 3. Remove dangling (<none>) untagged images ONLY (never pass -a here).
docker image prune -f

# 4. Cap BuildKit cache safely at 4GB.
docker builder prune --keep-storage=4GB --force | tail -n 10
"
)
```

- **Moby 29 + containerd snapshotter note (`SHARED=true` build cache)**: On Moby 29, historical multi-stage BuildKit cache entries marked `SHARED=true` can retain tens of GiB inside `/var/lib/containerd/io.containerd.snapshotter.v1.overlayfs` even after old `atoms-demo-*` images are removed, and `docker builder prune --keep-storage=4GB --force` alone may not evict them. If `docker system df` still shows large `Build Cache` or `df -h /` remains below the `40%` free target, safely prune unused build cache older than 48 hours (preserving recent rebuild cache without touching running containers, tagged images, or volumes):

  ```bash
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 300 -c \
    'docker builder prune --all --filter "until=48h" --force | tail -n 10'
  ```

### Step 3: Optional verified orphan anonymous volume cleanup

Only if `docker volume ls` shows anonymous 64-hex volumes from past one-off containers (never run `docker volume prune`), inspect and remove **only** volumes that pass all four checks: (1) name does **not** match `postgres|redis|caddy|atoms-demo`, (2) name is strictly 64 lowercase hex chars, (3) not mounted by any container in `docker ps -a`, and (4) carries the `com.docker.volume.anonymous` label:

```bash
workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 120 -c '
set -euo pipefail
MOUNTED=$(docker ps -a -q | xargs -r docker inspect \
  --format "{{range .Mounts}}{{if eq .Type \"volume\"}}{{.Name}}{{\"\\n\"}}{{end}}{{end}}" | sed "/^$/d" | sort -u)
for v in $(docker volume ls -q); do
  if echo "$v" | grep -iqE "postgres|redis|caddy|atoms-demo"; then continue; fi
  if ! echo "$v" | grep -qE "^[0-9a-f]{64}$"; then continue; fi
  if echo "$MOUNTED" | grep -Fxq "$v"; then continue; fi
  lbls=$(docker volume inspect -f "{{.Labels}}" "$v" 2>/dev/null || echo "")
  case "$lbls" in
    *com.docker.volume.anonymous*) docker volume rm "$v" >/dev/null ;;
  esac
done
docker volume ls
'
```

### Step 4: Post-prune verification target

Confirm free disk is **`>= 40%` free** (well above the `20%` `ATOMS_MEDIA_DISK_MIN_FREE_PCT` media-upload cutoff), rollback assets remain intact, and the live stack is unaffected:

```bash
workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 120 -c '
set -eu
df -h /
docker system df
du -sh /var/lib/containerd /var/lib/docker /opt/atoms-demo/*
ls -la /opt/atoms-demo/releases/
docker images --format "table {{.Repository}}\t{{.Tag}}\t{{.ID}}\t{{.Size}}"
docker volume ls
docker ps -a --format "table {{.Names}}\t{{.Status}}"
'
curl -fsS https://aether.treezh.com/api/health
```

Expected checks:
- Root filesystem `/` reports **`>= 40%` free** (and Admin Console `Overview & Usage -> Host free disk` shows no `Near 20% watermark` warning).
- `/opt/atoms-demo/releases/` retains `current` plus 1–2 rollback releases, and all 4 `atoms-demo-*` images for each retained SHA remain present.
- All 4 named volumes (`atoms-demo_postgres_data`, `atoms-demo_redis_data`, `atoms-demo_caddy_data`, `atoms-demo_caddy_config`), `/opt/atoms-demo/.env`, `/opt/atoms-demo/data/`, and `/opt/atoms-demo/backups/` remain untouched.
- All 7 production containers stay `Up (healthy)` and `https://aether.treezh.com/api/health` returns `200 {"status":"ok"}`.
