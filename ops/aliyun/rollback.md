# Rollback and Incidents

Part of the [Aliyun operations index](../../ALIYUN.md). Deployment context: [Deployment](deployment.md). Verification: [Verification](verification.md). Stack details: [Runtime stack](runtime.md).

- Failure signals: unhealthy containers (proxy/frontend/internal-gateway/backend/worker/postgres/redis), failed health check, 5xx errors, failed core browser flow, a migration error, data corruption, a broken domain/TLS path, a public `/internal/*` leak, or a worker isolation regression.
- Worker sandbox (#31) failure: if Bash turns report `sandbox mode "workspace-write" is requested but no sandbox backend is usable on this host` or the worker image lacks `/snapshot/node/node_modules/@deepseek-ai/node-addon-system-linux-x64/bin/landlock-run` (mode `0555`, sha256 `a752bc72f111fcc573c3e61fb90fa544541dac0ca498d2e279e1630d7c659b31`), treat the deploy as failed and roll back to the previous release/image tag with the command below; the fix is image-only (no schema/data/volume/compose changes). Re-run the sandbox smoke in [Verification](verification.md#worker-workspace-write-sandbox-31) after rolling back or redeploying.
- Do not delete data. Stop the rollout, keep logs and command output, and roll back to the last known-good release. Images are tagged with each release's SHA, so the previous release still runs its own images:

  ```bash
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 600 -c \
    "ln -sfn /opt/atoms-demo/releases/$PREVIOUS_SHA /opt/atoms-demo/current && \
     cd /opt/atoms-demo/current && \
     ATOMS_DEMO_VERSION=$PREVIOUS_SHA docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml up -d"
  ```

- Named volumes (`atoms-demo_postgres_data`, `atoms-demo_redis_data`, `atoms-demo_caddy_data`, `atoms-demo_caddy_config`) and `/opt/atoms-demo/data` (workspaces, staging, published) are preserved across rollback. Never run `docker compose down -v` or prune volumes. Do not revert host data permissions; the layout is part of the stack contract.
- If the previous release is not compatible with the current database schema or data layout (for example rolling back from the worker split to the pre-worker layout after workspace ownership changed), stop and escalate immediately to the owner/PO; do not hand-edit production data. This is why a pre-migration backup and a rollback plan are required.
- On any isolation incident (worker can read `.env`/other session, write `staging`/`published`, reach PostgreSQL/Redis, or `/internal/*` is publicly routable), treat it as a failed deploy: roll back or stop the stack, preserve logs/evidence, and escalate to the owner/PO immediately.
- Re-run the verification in [Verification](verification.md) on the rolled-back release. If the rollback also fails, escalate to the owner immediately; do not keep retrying blindly.
- Open or update a blocking GitHub issue with the timeline, commands, evidence, and impact. Notify the PO and owner in Orca. Never hide or silently retry a failed deploy.
