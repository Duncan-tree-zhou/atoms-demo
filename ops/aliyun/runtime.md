# Runtime Stack (Compose, Proxy, Env)

Part of the [Aliyun operations index](../../ALIYUN.md). Deployment steps: [Deployment](deployment.md). Verification: [Verification](verification.md). Rollback: [Rollback and incidents](rollback.md).

This module describes the production runtime defined in `ops/compose.yaml`: what runs, how it is configured, how secrets reach the server, and how published sites are routed.

## Services

`ops/compose.yaml` has Compose project name `atoms-demo` and five services:

| Service | Image / build | Role | Published | Limits |
|---|---|---|---|---|
| `proxy` | built from `ops/proxy/Dockerfile` (Caddy 2.10 + console build) | HTTPS edge, `/api` reverse proxy (REST + WebSocket), `/p/<id>/` published sites, console SPA | host `80`, `443` only | 256m / 0.5 CPU, non-root `caddy` |
| `backend` | built from `ops/backend/Dockerfile` | FastAPI/uvicorn API, WebSocket, background publish and generation | none | 3g / 2.0 CPU, non-root uid/gid `10001` |
| `migrator` | same image as `backend` | one-shot `alembic upgrade head` before the backend starts | none | one-shot |
| `postgres` | `postgres:16-alpine` | application database | none | 1g / 1.0 CPU |
| `redis` | `redis:7-alpine` (password required, AOF on) | coordination/cache | none | 256m / 0.5 CPU |

Networks:

- `edge` (bridge): proxy and backend; backend uses it for outbound access to the DeepSeek API and the npm registry during publish/generation.
- `internal` (bridge, `internal: true`): backend, postgres, redis only. No external connectivity.

Named volumes (persist across releases and rollbacks; never remove):

- `atoms-demo_postgres_data`, `atoms-demo_redis_data`
- `atoms-demo_caddy_data`, `atoms-demo_caddy_config` (ACME account, certificates)

## Runtime toolchains

- **Console build** (`ops/proxy/Dockerfile`): `node:26-trixie-slim` + `pnpm@12.29.0`; builds `frontend/` with `VITE_API_URL=/api` and `VITE_API_MOCKING=false`, then copies `dist/` into the Caddy image at `/srv/console`.
- **Backend runtime** (`ops/backend/Dockerfile`): `python:3.12-slim-trixie` + locked backend dependencies from `backend/uv.lock`, `node:26-trixie-slim` Node 26.x + `pnpm@12.29.0`, and `deepseek-harness-sdk==0.3.0rc2` (pulls `deepseek-harness-runtime-bin` manylinux x86_64, providing `dsh`). The repository tree (backend, templates, docs) is copied to `/app`; runtime data is mounted only at `/opt/atoms-demo/data`.
- The backend image runs as uid/gid `10001` (`atoms`) and makes `/app` read-only. Host data directories must be owned by `10001:10001` and stay world-readable where the proxy needs published files.

## Persistent data layout

On the host, all persistent runtime data is outside `releases/` and `current`:

```text
/opt/atoms-demo/
  .env                          # secrets, mode 600, root-only, never committed/printed
  releases/<sha>/               # immutable git archive of a merged main commit
  current -> releases/<sha>     # last known-good release
  backups/                      # pre-deploy / daily pg_dump files
  data/                         # mounted into backend at /opt/atoms-demo/data
    dsh-home/                   # DeepSeek Harness home (profiles/session logs)
    workspaces/<session-id>/    # per-session agent cwd: requirements.md, publish.json, app/, logs/
    published/<session-id>/     # last published dist/ snapshot (proxy reads read-only)
```

Prepare once on the host:

```bash
install -d -m 755 /opt/atoms-demo/{releases,backups}
install -d -m 755 /opt/atoms-demo/data/{dsh-home,workspaces,published}
chown -R 10001:10001 /opt/atoms-demo/data
```

`data/published` is bind-mounted read-only into the proxy at `/srv/published`. Published files must keep default world-readable modes (umask 022) so the non-root proxy user (`caddy`, uid 10002) can serve them. Never store secrets under `data/`.

## Server `.env`

The real file lives only at `/opt/atoms-demo/.env` (mode 600, root-owned). Variable names are documented in [`ops/.env.example`](../.env.example); the server fills in real values. Compose loads it with `--env-file /opt/atoms-demo/.env`; the backend and migrator also read it through `env_file`.

Required values: `ATOMS_DOMAIN`, `ATOMS_DEMO_DATA_DIR`, `ATOMS_BACKEND_DB_USER/PASS/BASE`, `ATOMS_BACKEND_REDIS_PASS`, `ATOMS_BACKEND_DEEPSEEK_API_KEY`, `ATOMS_BACKEND_DEEPSEEK_MODEL`, `ATOMS_BACKEND_PUBLIC_ORIGIN`, `ATOMS_BACKEND_MAX_CONCURRENT_TURNS` (default `3`). Verified against DeepSeek `GET /models` on 2026-12-18: available model ids are `deepseek-flash` (cheap default) and `deepseek-v4-pro`.

Generate the DB and Redis passwords on the server with `openssl rand -hex 32`; do not reuse example values. `ATOMS_BACKEND_DEEPSEEK_API_KEY` is the owner's DeepSeek API token, kept server-side only and never sent to browsers, logs, build output, or the repository.

### DeepSeek token transfer procedure (owner instruction)

1. Locate the token locally without echoing it: in this machine's `~/.dsh/.credentials.yaml` the API key is under `refs.DEEPSEEK_API_KEY` (a `sk-...` value). Never `cat` the file or print the value.
2. Build the server `.env` locally in a mode-600 temp file under the user's private temp directory (outside the repo), reading the token programmatically, then upload it with `workbench upload` to `/opt/atoms-demo/.env.incoming`:
   ```bash
   umask 077
   TMP_ENV=$(mktemp /tmp/atoms-env.XXXXXX)
   # write non-secret values, then append the token read from ~/.dsh/.credentials.yaml
   # without printing it:
   #   ruby -ryaml -e 'puts YAML.load_file(File.expand_path("~/.dsh/.credentials.yaml"))["refs"]["DEEPSEEK_API_KEY"]'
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
   If the token cannot be located or the call is unauthorized, stop and report the blocker to the PO/owner without guessing.

To rotate the token, update `/opt/atoms-demo/.env` (mode 600) and recreate the backend container (`docker compose ... up -d --force-recreate backend`).

## Reverse proxy routes (`ops/proxy/Caddyfile`)

Caddy obtains and renews the TLS certificate for `ATOMS_DOMAIN` via ACME (ports 80/443), redirects HTTP 80 to HTTPS, and stores certificates in the `caddy_data` volume.

- `/api/*` → `backend:8000`, path preserved. WebSocket upgrades pass through Caddy natively; `flush_interval -1` keeps streams responsive, and transport read/write timeouts are disabled (`0`) so long chat turns are not cut off.
- `/p/*` → `handle_path` strips `/p` and serves `/srv/published` (host `data/published`). Requests resolve to `<session-id>/...`; existing files are served directly; missing paths fall back to that same session's `index.html` (SPA routes) and unknown session ids return 404. Directory browsing is off (`browse off`). HTML gets `Cache-Control: no-cache`; hashed assets under `.../assets/*` get long immutable caching.
- Everything else → `/srv/console` (built console) with history fallback to `/index.html`, `browse off`, and the same HTML/assets cache policy.

The proxy is the only service with published host ports. Never publish postgres (5432), redis (6379), or backend (8000).

## Docker registry mirror on the ECS

Docker Hub (`registry-1.docker.io`) is not reachable from this mainland-China ECS; PyPI and the npm registry are reachable. Configure the local Docker daemon mirror once (already done on the target on 2026-12-18):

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

Base images (`node:26-trixie-slim`, `python:3.12-slim-trixie`, `caddy:2.10-alpine`, `postgres:16-alpine`, `redis:7-alpine`) pull through the mirror. During image builds, Python packages come from the Tsinghua TUNA mirror `https://pypi.tuna.tsinghua.edu.cn/simple` (the backend Dockerfile rewrites the lockfile's `files.pythonhosted.org` URLs to the TUNA mirror inside the build only; `uv --frozen` still verifies the lock's sha256 hashes and the repository lockfile is untouched) and npm packages (including `pnpm` and frontend dependencies) from `https://registry.npmmirror.com`, because `pypi.org`/`files.pythonhosted.org` are extremely slow from the ECS. Backend runtime `pnpm` also uses npmmirror via `npm_config_registry`. Mirror pulls and installs can be slow for larger packages; let them run (use a long `workbench exec --timeout` and avoid killing a build midway). If `docker pull` fails, check mirror reachability with `curl -s -o /dev/null -w '%{http_code}' https://docker.m.daocloud.io/v2/` (expect 401 from the registry API).

## Build, migrate, and start (per release)

Run from the new release directory, tagging images with the release SHA so rollbacks keep their images:

```bash
workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 1800 -c \
  "cd /opt/atoms-demo/releases/$DEPLOY_SHA && \
   ATOMS_DEMO_VERSION=$DEPLOY_SHA docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml build"
```

The migrator container is part of the stack and runs `alembic upgrade head` before the backend starts; back up PostgreSQL first whenever the release changes the schema. Then switch and start:

```bash
workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 600 -c \
  "ln -sfn /opt/atoms-demo/releases/$DEPLOY_SHA /opt/atoms-demo/current && \
   cd /opt/atoms-demo/current && \
   ATOMS_DEMO_VERSION=$DEPLOY_SHA docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml up -d"
```

Use `up -d` only. Never `down -v`, never prune volumes.

## Rollback specifics

Old releases keep their `atoms-demo-backend:<sha>` / `atoms-demo-proxy:<sha>` images. Roll back by pointing `current` at the previous release and starting it with its own tag:

```bash
workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 600 -c \
  "ln -sfn /opt/atoms-demo/releases/$PREVIOUS_SHA /opt/atoms-demo/current && \
   cd /opt/atoms-demo/current && \
   ATOMS_DEMO_VERSION=$PREVIOUS_SHA docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml up -d"
```

Named volumes (database, Redis, certificates) and `/opt/atoms-demo/data` are untouched by a rollback. If a migration is not backward-compatible, stop and escalate before switching back (see [Rollback and incidents](rollback.md)).
