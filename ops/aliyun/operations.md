# Routine Operations and Guardrails

Part of the [Aliyun operations index](../../ALIYUN.md). Access: [Access and credentials](access.md). Environment: [Environment and preflight](environment.md). Stack and isolation: [Runtime stack](runtime.md).

## Routine operations

- **Backups**: take a pre-deploy database backup and keep daily backups for the demo. Store them outside release directories, check the backup file is non-empty, and periodically verify a restore. Example pre-deploy backup using the running compose stack:
  ```bash
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 300 -c \
    "cd /opt/atoms-demo && mkdir -p backups && \
     docker compose --env-file .env -f current/ops/compose.yaml exec -T postgres \
     sh -c 'pg_dump -U \"\$POSTGRES_USER\" \"\$POSTGRES_DB\"' > backups/pre-$DEPLOY_SHA.sql"
  ```
- **Disk**: keep an eye on `docker system df` and `/opt/atoms-demo` (`data/workspaces`, `data/staging`, `data/published`). Clean old releases/images only after confirming rollback is no longer needed and only with a documented retention rule. Keep at least the last known-good release and its images. Never delete `.env`, `data/workspaces/<active>`, or the currently published snapshots; remove stale `staging/<id>`/workspace data only with owner approval.
- **Data permissions**: keep `/opt/atoms-demo/data` owned by `root:root` with `data` 755 and `published` 755 (`workspaces` 711, `staging` 700, `published` 755); session workspaces are `0700` owned by per-session uids created by the worker. Do not `chown` data to `10001` (that was the pre-worker layout) — the backend API and worker supervisor run as root inside containers with restricted capabilities.
- **Secrets**: only the owner manages credential creation/rotation. Never log env files, environment values, access keys, or certificate private keys. The DeepSeek API token lives only in `/opt/atoms-demo/.env` (mode 600) and is transferred/verified per [Runtime stack](runtime.md#server-env); the worker never receives it and reaches the model only through the backend's internal gateway with `ATOMS_BACKEND_WORKER_TOKEN`. `ATOMS_BACKEND_INTERNAL_TOKEN` authenticates API↔worker internal calls. Never print tokens or put them in build output/published sites. Rotate by editing `.env` and recreating backend + worker containers; for `ATOMS_BACKEND_WORKER_TOKEN` also follow the log-hygiene rotation steps below.
- **Log hygiene**: never enable logging that dumps request headers or credentials. `ops/gateway/Caddyfile` and `ops/proxy/Caddyfile` configure the Caddy runtime logger at `ERROR` with a field filter that deletes `request>headers` from all remaining lines: reverse-proxy abort `WARN` lines (which included `X-Api-Key`) are suppressed, and upstream/5xx `ERROR` lines stay visible with method/URI/status/error but no headers. Container stdout uses bounded `json-file` rotation (`max-size: 10m`, `max-file: 3`; Docker-managed files under `/var/lib/docker/containers/` are `root:root` mode `0640`, verified on the ECS). After deploy, gateway/proxy changes, token rotation, or an incident, run the log secret scan in [Verification](verification.md) against all service logs (including gateway/proxy WARN/error lines); print only counts/names, never values. If `ATOMS_BACKEND_WORKER_TOKEN` may have been logged: generate a new `openssl rand -hex 32` value on the server, replace only the `ATOMS_BACKEND_WORKER_TOKEN=` line in `/opt/atoms-demo/.env` (mode 600) without echoing it, recreate `backend` and `worker` (`docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml up -d --force-recreate backend worker`; recreate `internal-gateway`/`proxy` as part of the release when their Caddyfiles changed), then verify worker→`http://internal-gateway:8080/internal/llm/v1/models` returns 200 with the new token and 401 without it/with the old token, and verify zero secret values in all logs. Never print, copy, or commit the token.
- **Trust boundary**: never mount `/opt/atoms-demo/.env`, `data/published/`, the repo checkout, or release dirs into the worker; never attach the worker to `backend-data`, `gateway-backend`, or `edge` and never put backend back on `worker-control`; keep `internal-gateway` path allowlists (worker only reaches `/internal/*` via :8080, backend only `/internal/worker/*` via :8001); never add `DAC_OVERRIDE` to the worker; never publish ports 5432/6379/8000/8001 or route `/internal/*` publicly. The proxy must keep returning 404 for `/internal/*` and the worker must keep only the restricted capability set from `ops/compose.yaml`.
- **Access**: only 80/443 (plus ICMP) public; SSH 22 and RDP 3389 are closed. Shell access is exclusively through Workbench unless the owner approves a temporary exception. Do not open PostgreSQL/Redis ports to debug from the internet; use a private tunnel with owner approval.
- **Docker registry**: Docker Hub is unreachable from the ECS; the daemon mirror is configured in `/etc/docker/daemon.json`. If base pulls fail, check the mirror as described in [Runtime stack](runtime.md#docker-registry-and-package-mirrors-on-the-ecs).
- **Changes**: operational configuration and code improvements go through GitHub issues/PRs and follow the same review and merge gates. No undocumented production-only edits.
- **Cost**: the demo stays on the one existing ECS. Do not create/delete paid resources, snapshots, buckets, EIPs, load balancers, or databases without owner approval.
- **Availability scope**: single machine, no HA. If the ECS or a core service is down, report it; do not silently build a second node or failover setup.
- **Compliance**: the public site uses the owner's ICP-filed domain and displays the required filing information. Do not change the domain or ICP filing.

## Never do

- Never reveal, copy, or commit Alibaba Cloud credentials, API keys, certificates, internal tokens, or `.env` content.
- Never open PostgreSQL, Redis, admin, worker, or internal API ports to the internet; never route `/internal/*` publicly.
- Never mount `.env`, `published/`, workspace/release code, or DB/Redis credentials into the worker; never weaken the worker's isolation or per-session confinement.
- Never deploy an unreviewed branch, uncommitted code, or a commit with failing checks.
- Never run `docker compose down -v`, `docker volume prune`, `docker system prune`, or equivalent destructive commands against the demo.
- Never create, resize, or delete paid cloud resources, or change DNS/ICP, without explicit owner approval.
- Never reopen public SSH 22 or RDP 3389 without explicit owner approval; remove any temporary exception immediately after use.
- Never modify production data by hand or leave a failed deployment unreported.
