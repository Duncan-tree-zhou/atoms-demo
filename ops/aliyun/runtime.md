# Runtime Stack (Compose, Proxy, Env, Isolation)

Part of the [Aliyun operations index](../../ALIYUN.md). Deployment steps: [Deployment](deployment.md). Verification: [Verification](verification.md). Rollback: [Rollback and incidents](rollback.md).

This module describes the production runtime defined in `ops/compose.yaml`: services, trust boundaries, networks, persistent layout, secrets, and how published sites are routed. It follows the baseline in `docs/ARCHITECTURE.md` (issue #13) and the owner directive that all services are defined together in `ops/compose.yaml` and built/started with `docker compose`.

## Services

`ops/compose.yaml` has Compose project name `atoms-demo` and eight services:

| Service | Image / build | Role | Published | User / caps | Limits |
|---|---|---|---|---|---|
| `proxy` | built from `ops/proxy/Dockerfile` (Caddy 2.10) | HTTPS edge, TLS/ACME, `/api` REST+WS+streaming uploads, `/p/<id>/` static, `/m/*` immutable media (LocalFS parity/fallback, Range/206, no compression), `/internal/*`→404, console routing | host `80`, `443` only | non-root `caddy` (10002), `cap_net_bind_service` | 256m / 0.5 CPU |
| `frontend` | built from `ops/frontend/Dockerfile` (Node 26 build → Caddy static) | built console static files on internal `:8080` with SPA history fallback | none | non-root `caddy` (10002) | 128m / 0.25 CPU |
| `internal-gateway` | built from `ops/gateway/Dockerfile` (Caddy 2.10) | narrow internal proxy: worker `:8080/internal/*` → backend; backend `:8001/internal/worker/*` → worker; everything else 404 | none | non-root `caddy` (10002) | 128m / 0.25 CPU |
| `backend` | built from `ops/backend/Dockerfile` | trusted FastAPI/uvicorn API, WebSocket, manual publish, internal model gateway `/internal/llm/*` | none | root `0:0`, `cap_drop: ALL`, `cap_add: DAC_OVERRIDE, FOWNER, CHOWN`, `no-new-privileges` | 1g / 1.0 CPU |
| `worker` | same image as `backend` (`python -m atoms_backend.worker`) | untrusted generation/publish: DeepSeek Harness SDK + Node 26/pnpm 12 | none | root supervisor `0:0`, `cap_drop: ALL`, `cap_add: SETUID, SETGID, CHOWN, KILL`, `no-new-privileges`; per-session child drops to a unique uid | 3g / 2.5 CPU |
| `migrator` | same image as `backend` | one-shot `alembic upgrade head` before the API starts | none | image default uid `10001` | one-shot |
| `postgres` | `postgres:16-alpine` | application database | none | image default | 1g / 1.0 CPU |
| `redis` | `redis:7-alpine` (password required, AOF on) | coordination/cache | none | image default | 256m / 0.5 CPU |

`CAP_KILL` on the worker is needed to signal a cancelled/timed-out per-session child process group (approved by PO; matches `backend/docker-compose.yml` on issue #16). The worker deliberately does **not** get `DAC_OVERRIDE`: once a workspace is chowned to its per-session uid, the supervisor itself cannot read it.

## Networks (isolation)

```text
edge (bridge, outbound)                    proxy, frontend, backend
api-proxy (internal, 172.30.0.0/24)        proxy 172.30.0.2 <-> backend 172.30.0.3
backend-data (internal: true)              backend, postgres, redis
gateway-backend (internal: true)           backend, internal-gateway
worker-control (internal: true)            worker, internal-gateway
worker-egress (bridge)                     worker only (npm/outbound internet)
```

- Proxy ↔ frontend and outbound backend traffic use `edge`; backend also uses `edge` for outbound DeepSeek provider access. The public `/api/*` route uses the dedicated internal `api-proxy` network with pinned subnet/static IPs: Caddy (proxy) is `172.30.0.2`, backend is `172.30.0.3`; Caddy upstreams `/api/*` to `172.30.0.3:8000` (no new public route).
- **Canonical client IP / trusted proxy (#60/#62/#63):** on `/api/*` Caddy sends `header_up X-Real-IP {remote_host}`, overwrites inbound `X-Real-IP` and `X-Forwarded-For` with `{remote_host}`, and strips `Forwarded`; Caddy sets `X-Forwarded-Host`/`X-Forwarded-Proto` itself. The backend uses only `X-Real-IP` when the direct TCP peer is inside `ATOMS_BACKEND_TRUSTED_PROXY_CIDRS` (compose default `172.30.0.2/32`, i.e. only this Caddy proxy) — never uvicorn proxy-header trust and never arbitrary client `X-Forwarded-For`; from any other peer it uses the direct peer IP. The existing `edge` network is left without pinned IPAM so batch deploys create the new `api-proxy` network without recreating/mutating `edge`.
- PostgreSQL and Redis are reachable only by the backend on `backend-data` (`internal: true`). They have no external connectivity.
- **Backend and worker share no network.** `internal-gateway` is attached to `gateway-backend` (with backend) and `worker-control` (with worker). The worker reaches only `http://internal-gateway:8080`: it forwards `/internal` and `/internal/*` to `backend:8000` (model gateway etc.) and returns **404** for `/api/*` and all other paths. The backend reaches only `http://internal-gateway:8001`: it forwards `/internal/worker` and `/internal/worker/*` to `worker:8001` and 404s everything else. This prevents untrusted agent code in the worker from reaching the backend's public unauthenticated `/api/*` (which would expose/control all sessions).
- The worker has no attachment to `edge`, `backend-data`, or `gateway-backend`: it has **no network route to PostgreSQL/Redis, `backend:8000`, the proxy, or the public edge**; only `worker-control` (gateway only) and outbound internet via `worker-egress` (needed for the npm registry; restricting egress by domain would require a separate egress proxy/ACL follow-up).
- Only the proxy publishes ports. Never publish 5432, 6379, 8000, 8001, or any internal service.

## Trust boundary: backend API vs worker

- **Backend API (trusted)** owns PostgreSQL/Redis credentials, `/opt/atoms-demo/.env`, PostgreSQL-backed multi-account RBAC (`users` table + Redis `auth:session:*` / `auth:user_state:*`), `data/workspaces`, `data/staging`, `data/published`, `data/session-storage`, `data/media-blobs`, `data/media-uploads`, `data/published-media`, optional Aliyun OSS credentials (`ATOMS_OSS_*`), and the real DeepSeek key. It never executes agent tool code. `ops/compose.yaml` pins `ATOMS_BACKEND_ENVIRONMENT=production` (the exact string checked by `settings.is_production`, not `prod`), enforcing `Secure` session cookies and disabling `/api/docs`, `/api/redoc`, and `/api/openapi.json` while keeping `/api/health` and all API routes active (template scaffold routes `/api/redis/`, `/api/dummy/`, `/api/echo/` are removed).
- **Internal model gateway**: the backend API exposes `/internal/llm/*` (OpenAI-compatible `/v1/models`, `/v1/chat/completions` and Anthropic-compatible `/v1/messages`) requiring the worker-scoped token (`ATOMS_BACKEND_WORKER_TOKEN`) and injects the real DeepSeek key upstream. The worker gets only `ATOMS_BACKEND_INTERNAL_API_BASE_URL=http://internal-gateway:8080` and the worker token — never the real key. The public proxy returns **404 for `/internal/*`**. Because the worker cannot reach `backend:8000` directly, `/api/*` is unreachable from session/agent processes; only `/internal/*` is forwarded by the sidecar. The gateway and public proxy Caddyfiles configure the runtime logger at `ERROR` with `request>headers` deleted via a log field filter, so request credentials (`X-Api-Key`/`Authorization`) are never written on abort/error paths; see [Operations](operations.md) and [Verification](verification.md) for rotation and log-scan steps.
- **Worker mounts only** `${ATOMS_DEMO_DATA_DIR}/workspaces` (rw) and `${ATOMS_DEMO_DATA_DIR}/staging` (rw, supervisor-only). It does **not** mount `/opt/atoms-demo/.env`, `published/`, `session-storage/`, `media-blobs/`, `media-uploads/`, `published-media/`, the repository checkout, or any release directory.
- **Worker environment** is explicit and minimal (no `env_file`): `ATOMS_BACKEND_ENVIRONMENT=production`, `LOG_LEVEL`, `WORKER_HOST=0.0.0.0`, `WORKER_PORT=8001`, `DATA_DIR=/opt/atoms-demo/data`, `INTERNAL_API_BASE_URL=http://internal-gateway:8080`, `INTERNAL_TOKEN`, `WORKER_TOKEN`, `DEEPSEEK_MODEL`, `MAX_CONCURRENT_TURNS`, `TURN_TIMEOUT_SECONDS`, `HARNESS_IDLE_TTL_SECONDS`, `PUBLISH_TIMEOUT_SECONDS` (default 600, kept consistent with the API if overridden; production sets `ATOMS_BACKEND_PUBLISH_TIMEOUT_SECONDS=600` in `/opt/atoms-demo/.env` and compose substitutes it into the worker). ZERO user/auth secrets (no `ATOMS_BACKEND_AUTH_*`), no DB/Redis/OSS credentials, no `ATOMS_BACKEND_DEEPSEEK_API_KEY`, no `ATOMS_MEDIA_*`/`ATOMS_PUBLISHED_MEDIA_DIR`, no `PUBLISHED` path. Harness children get an even smaller scrubbed env.
- **Per-session confinement**: the worker supervisor runs as root inside the container, chowns `data/workspaces` to itself (`0711`) and each session workspace tree to a unique per-session unprivileged uid (range 200000–599999, mode `0700`), creates `staging/<id>` as supervisor-owned `0700`, and spawns every Harness/agent/tool child as that session uid with `cwd = workspaces/<id>/` and `DSH_HOME = workspaces/<id>/.dsh-home`. Another session's directory is unreadable; `staging/` is not writable by the session uid; `published/` and `.env` are not mounted at all.
- Backend API runs root inside the container with minimal filesystem capabilities so it can operate on session workspaces after the worker has chowned them (importantly `DAC_OVERRIDE` for `publish.json` updates and moving staging snapshots into `published/`).

## Runtime toolchains

- **Frontend image** (`ops/frontend/Dockerfile`): `node:26-trixie-slim` + `pnpm@12.29.0` builds `frontend/` with `VITE_API_URL=/api`, `VITE_API_MOCKING=false`; `dist/` is copied into `caddy:2.10-alpine` served on internal `:8080` with SPA fallback (`ops/frontend/Caddyfile`).
- **Backend/worker image** (`ops/backend/Dockerfile`): `python:3.12-slim-trixie` + locked `backend/uv.lock` runtime deps, Node 26.x + `pnpm@12.29.0` copied from `node:26-trixie-slim`, pinned static Linux x64 `ffmpeg` and `ffprobe` (`7.0.2`, sha256-verified, installed at `/usr/local/bin/ffmpeg` and `/usr/local/bin/ffprobe` mode `0555` without `apt` — issue #183), `deepseek-harness-sdk==0.3.0rc2` (pulls `deepseek-harness-runtime-bin` manylinux x86_64, providing `/usr/local/bin/dsh`), and the pinned static Landlock launcher at `/snapshot/node/node_modules/@deepseek-ai/node-addon-system-linux-x64/bin/landlock-run` (issue #31; see below). The release tree (backend, templates, docs, ops) is copied to `/app`; application code is read-only, while `/app/templates` stays owner-writable so `shutil.copytree` produces writable session `app/` trees after the worker chowns the workspace to the session uid; `PYTHONPATH=/app/backend`; templates live at `/app/templates/site-starter`. One image serves `backend`, `worker`, and `migrator`.
- **Proxy image** (`ops/proxy/Dockerfile`): `caddy:2.10-alpine` with `ops/proxy/Caddyfile`, non-root `caddy` with `cap_net_bind_service`.
- **Internal-gateway image** (`ops/gateway/Dockerfile`): `caddy:2.10-alpine` with `ops/gateway/Caddyfile` (path allowlists on internal ports 8080/8001), non-root `caddy`.

## Worker workspace-write sandbox (#31)

The worker runs agent Bash calls under `workspace-write` through the DeepSeek Harness local sandbox provider. On Linux the provider probes `bwrap` first and then the npm-distributed `landlock-run` launcher; it fails closed when neither works.

- **Root cause (0.3.0rc2 runtime):** the bundled single-file Harness runtime (`deepseek-harness-runtime-bin`, built with `@yao-pkg/pkg --sea`) exposes dependencies through an embedded `/snapshot/node` VFS. `dsh-sandbox-local` resolves `@deepseek-ai/node-addon-system-linux-x64/package.json` in that VFS, so `launcherPath()` becomes `/snapshot/node/node_modules/@deepseek-ai/node-addon-system-linux-x64/bin/landlock-run` and the provider spawns that absolute path. pkg's asset globs embed `*.node` files but not the extensionless static-musl `bin/landlock-run`, so the path is missing and the probe returns `unusable` (`sandbox mode "workspace-write" is requested but no sandbox backend is usable on this host`). The same snapshot omits `bin/musl/system.node`, which is unused on this glibc (`python:3.12-slim-trixie`) base image; the glibc flock addon is present.
- **Image fix (`ops/backend/Dockerfile`, ops-only):** the build fetches the pinned npm package `@deepseek-ai/node-addon-system-linux-x64@0.1.2` from the npmmirror registry, verifies `sha256` of the tarball (`77fb771bee2133c3ffd1f96c7b9435ddb1ccaee72b6814f6f4391343a611cc20`) and of `package/bin/landlock-run` (`a752bc72f111fcc573c3e61fb90fa544541dac0ca498d2e279e1630d7c659b31`), and installs it mode `0555` at the real container path `/snapshot/node/node_modules/@deepseek-ai/node-addon-system-linux-x64/bin/landlock-run`. The JS VFS still shadows `/snapshot` for JS fs calls, but the kernel executes the real file for `spawnSync`/`spawn`, so the Harness probe succeeds (`landlock: partially enforced (older ABI)` on the ECS kernel's Landlock ABI 3; the provider accepts partial enforcement and enforces the workspace-write allowlist).
- **bwrap not installed:** user namespaces are unavailable under the worker security profile — with `cap_drop: ALL`, only `SETUID/SETGID/CHOWN/KILL`, `no-new-privileges:true`, and Docker's default seccomp, both root and per-session uid get `unshare -Ur: Operation not permitted`, and bubblewrap exits with `Creating new namespace failed: Operation not permitted` / `No permissions to create a new namespace`. We do not add `CAP_SYS_ADMIN`/`DAC_OVERRIDE`, privileged, or unconfined mode.
- **Isolation unchanged:** worker caps, `no-new-privileges`, default seccomp, mounts (`workspaces/` + `staging/` only), networks (`worker-control` + `worker-egress` only), per-session uid ownership/modes, disabled approval channel (`danger-full-access` escalation fails closed with `requires approval, but no approval channel is available`), and the #57 read-only planning guard/patch are untouched. `workspace-write` grants writes only inside the session workspace and `/tmp` (plus `/dev/null`); reads remain subject to existing DAC ownership/modes.
- **Verification and rollback:** run the container smoke in [Verification](verification.md#worker-workspace-write-sandbox-31) (`ops/backend/smoke_worker_sandbox.py`) and the live worker checks there. The change is image-only (no schema, volume, data-layout, or compose changes): to roll back a bad image, redeploy the previous release/image tag with the procedure in [Rollback](rollback.md).

## Persistent data layout and host permissions

On the host, all persistent runtime data is outside `releases/` and `current`, owned by `root:root`:

```text
/opt/atoms-demo/
  .env                          # secrets, mode 600 root:root, never committed/printed
  releases/<sha>/               # immutable git archive of a merged main commit
  current -> releases/<sha>     # last known-good release
  backups/                      # pre-deploy / daily pg_dump files
  data/                         # 755 root:root; backend mounts this root
    workspaces/                 # 711 root:root; worker chowns to itself (711)
      <session-id>/             # 0700 per-session uid: .dsh-home/, requirements.md,
                                #   publish.json, app/, logs/
    staging/                    # 700 root:root; worker supervisor-owned snapshots
      <session-id>/             # worker copies built dist/ here; not agent-writable
    published/                  # 755 root:root; served read-only by proxy at /p/<id>/
      <session-id>/             # last published dist/ snapshot (API moves it here)
    session-storage/            # 700 root:root; backend-only website data (created lazily)
      <session-id>/             # 0700 root:root
        <collection>.jsonl      # 0600 root:root; append-only JSONL data records
    media-blobs/                # 700 root:root; backend-only content-addressed media blobs (#183)
    media-uploads/              # 700 root:root; backend-only chunked upload temp parts (#183)
    published-media/            # 755 root:root; backend rw, proxy /srv/media:ro for /m/* (#183)
      m/<public_token>/         # immutable published media variants (<variant>.<ext>)
```

Why these permissions:

- The backend API (root + `DAC_OVERRIDE,FOWNER,CHOWN`) creates `workspaces/<id>` and `published/<id>`, reads/writes `publish.json`, and moves staging snapshots.
- The worker supervisor (root + `CHOWN`, no `DAC_OVERRIDE`) can chown/rename inside the roots it owns (`workspaces/`, `staging/`) but cannot read a session workspace after dropping it to the session uid.
- A session uid can traverse `workspaces/` (`0711`, execute only, no listing) to its own `0700` directory, cannot read other sessions, and cannot enter `staging/` (`0700` root) or `published/` (not mounted).
- The proxy (non-root uid 10002) only mounts `published/` (`/srv/published:ro`) and `published-media/` (`/srv/media:ro`) read-only and needs world-readable traverse/read (`755` dirs, `644` files); published snapshots are created with normal umask-022 modes. It never mounts `media-blobs/`, `media-uploads/`, or `session-storage/`.
- `data/media-blobs/` (`0700`), `data/media-uploads/` (`0700`), and `data/published-media/` (`0755`) stay inside the single `/opt/atoms-demo/data` mount on `backend` so atomic renames and hardlinks work without cross-mount `EXDEV`; see [Media assets (Aliyun OSS + CDN)](media-oss-cdn.md) for OSS/CDN wiring and dual-read migration.
- `data/session-storage/` is backend-only website-generated data (#60/#62): the backend API (root) creates the root and per-session dirs `0700 root:root` and `.jsonl` files `0600 root:root`, validates real dirs/regular files (`O_NOFOLLOW`, owner/mode), and appends single JSONL envelopes under a per-session lock. The worker mounts only `workspaces/` + `staging/`; the proxy mounts only `published/` read-only; the frontend has no data mount. Storage is never copied into `published/` or served by `/p/`, is not cleared by publish/rebuild, and is removed by session deletion `clean_files` (with final-delete residual cleanup). Never put submitted data values in logs, errors, messages, WS frames, or URLs.

Prepare once on the host (already done on the target, adjusted for the worker split):

```bash
install -d -m 755 /opt/atoms-demo/releases /opt/atoms-demo/backups
install -d -m 755 /opt/atoms-demo/data /opt/atoms-demo/data/published
install -d -m 711 /opt/atoms-demo/data/workspaces
install -d -m 700 /opt/atoms-demo/data/staging
install -d -m 700 /opt/atoms-demo/data/session-storage
install -d -m 700 /opt/atoms-demo/data/media-blobs /opt/atoms-demo/data/media-uploads
install -d -m 755 /opt/atoms-demo/data/published-media /opt/atoms-demo/data/published-media/m
chown -R root:root /opt/atoms-demo/data
```

Never store secrets under `data/`. Never mount `data/published` or `.env` into the worker.

## Server `.env`

The real file lives only at `/opt/atoms-demo/.env` (mode 600, root-owned). Variable names are documented in [`ops/.env.example`](../.env.example); the server fills in real values. Compose loads it with `--env-file /opt/atoms-demo/.env`; the backend API reads it through `env_file` (path defaults to `/opt/atoms-demo/.env`, override with `ATOMS_DEMO_ENV_FILE` for a local full-stack run); the migrator gets only explicit DB settings; the worker does not read `.env`.

Required server values: `ATOMS_DOMAIN`, `ATOMS_DEMO_DATA_DIR`, `ATOMS_BACKEND_DB_USER/PASS/BASE`, `ATOMS_BACKEND_REDIS_PASS`, `ATOMS_BACKEND_DEEPSEEK_API_KEY`, `ATOMS_BACKEND_DEEPSEEK_MODEL`, `ATOMS_BACKEND_PUBLIC_ORIGIN`, `ATOMS_BACKEND_MAX_CONCURRENT_TURNS` (default `3`), `ATOMS_BACKEND_TURN_TIMEOUT_SECONDS`, `ATOMS_BACKEND_HARNESS_IDLE_TTL_SECONDS`, `ATOMS_BACKEND_MAX_REQUEST_BODY_BYTES`, `ATOMS_BACKEND_TEMPLATE_DIR=/app/templates/site-starter`, `ATOMS_BACKEND_PUBLISH_TIMEOUT_SECONDS` (default `600`; production sets `ATOMS_BACKEND_PUBLISH_TIMEOUT_SECONDS=600` in `/opt/atoms-demo/.env`, passed to both API and worker with worker via compose substitution), `ATOMS_BACKEND_TRUSTED_PROXY_CIDRS` (comma-separated IPv4/IPv6 CIDRs; compose defaults it to the single pinned Caddy peer `172.30.0.2/32`; this is a trust allowlist, not a credential; empty/unset trusts no proxy and local/dev falls back to the direct peer IP), and the two internal tokens: `ATOMS_BACKEND_INTERNAL_TOKEN` (backend↔worker API) and `ATOMS_BACKEND_WORKER_TOKEN` (worker→model gateway). Verified against DeepSeek `GET /models` on 2026-12-18: available model ids are `deepseek-flash` (cheap default) and `deepseek-v4-pro`.

Generate DB, Redis, internal, and worker tokens on the server with `openssl rand -hex 32`; never reuse example values and never print values. Container service URLs (`internal-gateway:8080` for worker→API, `internal-gateway:8001` for API→worker) and data/template paths are set explicitly in `ops/compose.yaml`.

### DeepSeek token transfer procedure (owner instruction)

1. Locate the token locally without echoing it: in this machine's `~/.dsh/.credentials.yaml` the API key is under `refs.DEEPSEEK_API_KEY` (a `sk-...` value). Never `cat` the file or print the value.
2. Build the server `.env` locally in a mode-600 temp file under the user's private temp directory (outside the repo), reading the token programmatically and writing it directly into the file (never to stdout), then upload it with `workbench upload`:
   ```bash
   umask 077
   TMP_ENV=$(mktemp /tmp/atoms-env.XXXXXX)
   {
     printf 'ATOMS_DOMAIN=atoms.treezh.com\n'
     printf 'ATOMS_DEMO_DATA_DIR=/opt/atoms-demo/data\n'
     printf 'ATOMS_BACKEND_DB_USER=atoms\n'
     printf 'ATOMS_BACKEND_DB_BASE=atoms\n'
     printf 'ATOMS_BACKEND_DB_PASS=%s\n' "$(openssl rand -hex 32)"
     printf 'ATOMS_BACKEND_REDIS_PASS=%s\n' "$(openssl rand -hex 32)"
     printf 'ATOMS_BACKEND_INTERNAL_TOKEN=%s\n' "$(openssl rand -hex 32)"
     printf 'ATOMS_BACKEND_WORKER_TOKEN=%s\n' "$(openssl rand -hex 32)"
     printf 'ATOMS_BACKEND_PUBLIC_ORIGIN=https://atoms.treezh.com\n'
     printf 'ATOMS_BACKEND_DEEPSEEK_MODEL=deepseek-flash\n'
     printf 'ATOMS_BACKEND_TEMPLATE_DIR=/app/templates/site-starter\n'
   } > "$TMP_ENV"
   # Append the real key directly from the local credentials file; no stdout.
   ruby -ryaml -e '
     key = YAML.load_file(File.expand_path("~/.dsh/.credentials.yaml"))["refs"]["DEEPSEEK_API_KEY"]
     abort("missing DEEPSEEK_API_KEY") if key.nil? || key.empty?
     File.open(ARGV[0], "a", 0600) { |f| f.puts "ATOMS_BACKEND_DEEPSEEK_API_KEY=#{key}" }
   ' "$TMP_ENV"
   workbench upload "$TMP_ENV" /opt/atoms-demo/.env.incoming -i "$INSTANCE_ID" -r "$REGION_ID" --force
   rm -f "$TMP_ENV"
   workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
     "set -e; install -m 600 /opt/atoms-demo/.env.incoming /opt/atoms-demo/.env; rm -f /opt/atoms-demo/.env.incoming"
   ```
3. Verify the key works from the server with a minimal API call that prints only status/model/usage (never the key or headers):
   ```bash
   workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
     'set -a; . /opt/atoms-demo/.env; set +a; \
      code=$(curl -sS -o /tmp/deepseek-check.json -w "%{http_code}" \
        -H "Content-Type: application/json" \
        -H "Authorization: Bearer $ATOMS_BACKEND_DEEPSEEK_API_KEY" \
        -d "{\"model\":\"$ATOMS_BACKEND_DEEPSEEK_MODEL\",\"messages\":[{\"role\":\"user\",\"content\":\"ping\"}],\"max_tokens\":1}" \
        https://api.deepseek.com/chat/completions); \
      echo "http=$code"; python3 -c "import json; d=json.load(open(\"/tmp/deepseek-check.json\")); print(\"model=\", d.get(\"model\")); print(\"usage=\", d.get(\"usage\")); print(\"error=\", (d.get(\"error\") or {}).get(\"message\"))"; \
      rm -f /tmp/deepseek-check.json'
   ```
   If the token cannot be located or verified, stop and report the exact blocker to the PO/owner without guessing.
4. Verify new .env keys exist without printing values: `grep -v '^#' /opt/atoms-demo/.env | cut -d= -f1` (names only). All internal tokens should be long random values.

To rotate the DeepSeek key or internal tokens, update `/opt/atoms-demo/.env` (mode 600) and recreate backend and worker: `docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml up -d --force-recreate backend worker`.

### Multi-account RBAC authentication & zero-secret CLI bootstrap (#201)

- **PostgreSQL-backed accounts (zero credentials in Git or `.env`):** user accounts and PBKDF2-HMAC-SHA256 password hashes (`>= 600000` iterations) live exclusively in the PostgreSQL `users` table (replacing the retired `backend/auth_users.json` / `ATOMS_BACKEND_AUTH_USERS_FILE` store). Active browser sessions live in Redis as JSON under `auth:session:<sha256(token)>` (7-day TTL) paired with live user state `auth:user_state:<user_id>`. Never commit or place user/admin passwords or hashes in `ops/**`, `/opt/atoms-demo/.env`, or container build args; the `worker` container receives ZERO user/auth secrets and has no network route to PostgreSQL or Redis.
- **Production hardening (`ATOMS_BACKEND_ENVIRONMENT=production`):** `ops/compose.yaml` hardcodes `ATOMS_BACKEND_ENVIRONMENT: production` on `backend` (exact value required by `settings.is_production`; do not abbreviate to `prod`), which enables `Secure` on `atoms_session` cookies and initializes FastAPI with `docs_url=None`, `redoc_url=None`, `openapi_url=None` so `/api/docs`, `/api/redoc`, and `/api/openapi.json` are disabled in production while `/api/health` and all API routes remain active.
- **Out-of-band CLI execution:** both frozen RBAC maintenance commands run inside the live `backend` container (which already has `PYTHONPATH=/app/backend`, DB/Redis credentials, and `backend-data` network access) via `docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml exec -T backend`:
  - `python -m atoms_backend.cli bootstrap-user --username <user> --role <user|admin> --max-retained-sessions <N> --active --password-stdin` — creates/updates a user, bumps `auth_version` on password/role/disable changes, and refreshes/invalidates Redis `auth:user_state:<user_id>`. Password input MUST be piped from a mode-`0600` temp file (immediately shredded via `shred -u -z` in an `EXIT` trap) or interactive TTY — never CLI argv, shell history, or `workbench exec -c` strings.
  - `python -m atoms_backend.cli backfill-sessions --username tester` — idempotently verifies/backfills pre-RBAC session ownership and aligns `media_assets.owner_id` with `sessions.owner_id` (prints counts only, zero secrets/PII).
- See [Deployment](deployment.md#phase-1-multi-account-rbac-rollout-bootstrap--backfill-201) for the exact step-by-step zero-secret Workbench transfer/shred procedure and [Verification](verification.md#multi-account-rbac--production-hardening-201) for post-deploy RBAC checks.

## Reverse proxy routes (`ops/proxy/Caddyfile`)

Caddy obtains and renews the TLS certificate for `ATOMS_DOMAIN` via ACME (ports 80/443), redirects HTTP 80 to HTTPS, and stores certificates in the `caddy_data` volume.

- `/internal` and `/internal/*` → **404**, never routed (internal backend↔worker API and model gateway are private).
- `/api/*` and `/api` → `172.30.0.3:8000` (`backend` on pinned `api-proxy`), path preserved (no unintended bypasses). This cleanly proxies `/api/auth/*`, `/api/sessions/*`, `/api/usage/sessions`, and all `/api/admin/*` routes alongside `/api/health` and `/api/public/*`, preserving upstream `Cache-Control: no-store` and `X-Content-Type-Options: nosniff` headers. WebSocket upgrades pass through Caddy natively; `flush_interval -1` keeps streams responsive, transport read/write timeouts are disabled (`0`) so long chat turns and streaming chunked media part uploads (`PUT /api/sessions/*/assets/uploads/*/parts/*`, Caddy default `request_buffers=0`) are not buffered or cut off, and response compression (`encode zstd gzip`) excludes `/api/sessions/*/assets/*/content` so draft video `Range`/`206` works cleanly.
- `/p/<id>` → 308 redirect to `/p/<id>/` so relative asset paths resolve inside the site.
- `/p/*` → `handle_path` strips `/p` and serves `/srv/published` (host `data/published` read-only) with `encode zstd gzip`. **Plain static files only**: no SPA history fallback, no directory browsing (`browse off`); unknown ids and missing paths return 404. HTML gets `Cache-Control: no-cache`; hashed assets under `.../assets/*` get long immutable caching.
- `/m/*` → strictly two-segment contract paths (`^/m/[A-Za-z0-9_-]{22,48}/(?:web\.(?:webp|gif)|thumb\.webp|poster\.webp|source\.(?:jpg|png|webp|gif|mp4))$`) strip `/m` and serve `/srv/media/m` (host `data/published-media/m` read-only) for LocalFS parity/fallback with `file_server` (directory browsing disabled), **no `encode` compression** (preserving native HTTP `Range`/`206 Partial Content` and `Content-Length` without CPU waste), security headers (`X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; sandbox`, `Referrer-Policy: no-referrer-when-downgrade`), and deferred `Cache-Control: public, max-age=31536000, immutable` on served objects. All other `/m` and `/m/*` paths (`/m`, `/m/`, bare `/m/<token>`, `/m/<token>/`, dot-segments, or non-public variants) return **404** directly without 301 redirects or listings.
- Everything else (including `/login`, `/admin/login`, `/admin`, and `/admin/*`) → `frontend:8080` (internal static console) with `encode zstd gzip`, SPA history fallback handled by `ops/frontend/Caddyfile`, `browse off`, and the same HTML/assets cache policy. No Caddy route changes are needed for Phase 1 RBAC.

## Docker registry and package mirrors on the ECS

Docker Hub (`registry-1.docker.io`) is not reachable from this mainland-China ECS; PyPI (`pypi.org`/`files.pythonhosted.org`) is also extremely slow. Configure the Docker daemon mirror once (already done on the target on 2026-12-18):

```bash
mkdir -p /etc/docker
cat > /etc/docker/daemon.json <<'JSON'
{
  "registry-mirrors": ["https://docker.m.daocloud.io"]
}
JSON
systemctl restart docker
docker info | sed -n '/Registry Mirrors/,+2p'
```

Base images (`node:26-trixie-slim`, `python:3.12-slim-trixie`, `caddy:2.10-alpine`, `postgres:16-alpine`, `redis:7-alpine`) pull through the mirror. During image builds, Python packages come from the Tsinghua TUNA mirror `https://pypi.tuna.tsinghua.edu.cn/simple` (the backend Dockerfile rewrites the lockfile's `files.pythonhosted.org` URLs to the TUNA mirror inside the build only; `uv --frozen` still verifies the lock's sha256 hashes and the repository lockfile is untouched) and npm packages (including `pnpm` and frontend dependencies) from `https://registry.npmmirror.com`. Backend/worker runtime `pnpm` also uses npmmirror via `npm_config_registry`. Mirror pulls and installs can be slow for larger packages; let them run (use a long `workbench exec --timeout` and avoid killing a build midway). If `docker pull` fails, check mirror reachability with `curl -s -o /dev/null -w '%{http_code}' https://docker.m.daocloud.io/v2/` (expect 401 from the registry API).

## Build, migrate, and start (per release)

Run from the new release directory, tagging images with the release SHA so rollbacks keep their images:

```bash
workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 1800 -c \
  "cd /opt/atoms-demo/releases/$DEPLOY_SHA && \
   ATOMS_DEMO_VERSION=$DEPLOY_SHA docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml build"
```

The stack builds four images (`atoms-demo-proxy`, `atoms-demo-frontend`, `atoms-demo-backend`, `atoms-demo-internal-gateway`). If `johnvansickle.com` stalls during the `ffmpeg` 7.0.2 static tarball download on the Hangzhou ECS, pass a mirror URL via `FFMPEG_STATIC_URL=<mirror-url>` (or `--build-arg FFMPEG_STATIC_URL=<mirror-url>`); exact `sha256sum` verification is always enforced unconditionally. `migrator` runs `alembic upgrade head` as a separate one-shot container before the backend starts; back up PostgreSQL first whenever the release changes the schema. Then switch and start:

```bash
workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 600 -c \
  "ln -sfn /opt/atoms-demo/releases/$DEPLOY_SHA /opt/atoms-demo/current && \
   cd /opt/atoms-demo/current && \
   ATOMS_DEMO_VERSION=$DEPLOY_SHA docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml up -d"
```

Use `up -d` only. Never `down -v`, never prune volumes. The worker service depends on `backend/`'s `atoms_backend.worker` entrypoint (issue #16); deploy only a merged `main` that includes it.

## Rollback specifics

Old releases keep their `atoms-demo-backend:<sha>`, `atoms-demo-proxy:<sha>`, `atoms-demo-frontend:<sha>`, and `atoms-demo-internal-gateway:<sha>` images. Roll back by pointing `current` at the previous release and starting it with its own tag:

```bash
workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 600 -c \
  "ln -sfn /opt/atoms-demo/releases/$PREVIOUS_SHA /opt/atoms-demo/current && \
   cd /opt/atoms-demo/current && \
   ATOMS_DEMO_VERSION=$PREVIOUS_SHA docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml up -d"
```

Named volumes (database, Redis, certificates) and `/opt/atoms-demo/data` are untouched by a rollback. If a migration or data-layout change is not backward-compatible, stop and escalate before switching back (see [Rollback and incidents](rollback.md)).
