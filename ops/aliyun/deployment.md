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
7. **Do not clean up previous releases immediately.** Keep at least the last known-good release and its images for rollback. Never delete the release `current` points to.

- The public edge must terminate HTTPS on 443 and redirect HTTP 80 to HTTPS. Only 80/443 (plus ICMP) are public. Keep PostgreSQL, Redis, backend, worker, and internal APIs private; `/internal/*` must return 404 publicly.
- TLS certificates are obtained and renewed by Caddy via ACME (ports 80/443) and stored in the `caddy_data` volume. Do not change DNS or ICP records to do it.
- All services are defined together in `ops/compose.yaml` and built/started with `docker compose build` + `docker compose up -d` (owner directive); do not introduce a non-compose deployment path or external/managed PostgreSQL/Redis.

## Public host and legacy redirect (#88)

- Canonical public origin is `https://aether.treezh.com` (`ATOMS_BACKEND_PUBLIC_ORIGIN=https://aether.treezh.com`). The production `/opt/atoms-demo/.env` keeps the dual-address `ATOMS_DOMAIN="aether.treezh.com, atoms.treezh.com"` so Caddy terminates HTTPS for both hosts while legacy DNS/links remain valid. Keep the existing `atoms.treezh.com` DNS A record and `ATOMS_DOMAIN` value during this stage; do not retire them without owner approval.
- In `ops/proxy/Caddyfile`, the dual-address site block matches Host `atoms.treezh.com` first and returns a `308` permanent redirect to `https://aether.treezh.com{uri}` for every path and query string (including `/`, `/login`, `/api/*`, `/p/<id>/...`, and `/internal*`), preserving the HTTP method for POSTs. Host `aether.treezh.com` serves the console, `/api/*` + WebSocket, and `/p/*` as before, and keeps `/internal*` at `404`. TLS/ACME, Caddy log redaction (`format filter` / header delete), the pinned `api-proxy` upstream `172.30.0.3:8000`, and trusted-proxy headers are unchanged. The Caddyfile also validates with a single-address env `ATOMS_DOMAIN=aether.treezh.com` (the legacy-host matcher then matches nothing).
- **Rollback**: restore the previous merged release SHA (or point `current` back per [Rollback and incidents](rollback.md)); if only the Caddyfile change must be reverted, restore the previous release's `ops/proxy/Caddyfile` and rebuild/restart only the SHA-tagged `proxy` service. The previous Caddyfile returns to dual-serve (atoms served directly, no redirect) while the `atoms.treezh.com` DNS record is kept; document that legacy behavior and do not edit `/opt/atoms-demo/.env`, data, releases, or volumes.
