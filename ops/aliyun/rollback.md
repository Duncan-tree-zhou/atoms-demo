# Rollback and Incidents

Part of the [Aliyun operations index](../../ALIYUN.md). Deployment context: [Deployment](deployment.md). Verification: [Verification](verification.md). Stack details: [Runtime stack](runtime.md).

- Failure signals: unhealthy containers, failed health check, 5xx errors, failed core browser flow, a migration error, data corruption, or a broken domain/TLS path.
- Do not delete data. Stop the rollout, keep logs and command output, and roll back to the last known-good release. Images are tagged with each release's SHA, so the previous release still runs its own images:

  ```bash
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 600 -c \
    "ln -sfn /opt/atoms-demo/releases/$PREVIOUS_SHA /opt/atoms-demo/current && \
     cd /opt/atoms-demo/current && \
     ATOMS_DEMO_VERSION=$PREVIOUS_SHA docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml up -d"
  ```

- Named volumes (`atoms-demo_postgres_data`, `atoms-demo_redis_data`, `atoms-demo_caddy_data`, `atoms-demo_caddy_config`) and `/opt/atoms-demo/data` are preserved across rollback. Never run `docker compose down -v` or prune volumes.
- If the previous release is not compatible with the current database schema, stop and escalate immediately to the owner/PO; do not hand-edit production data. This is why a pre-migration backup and a rollback plan are required.
- Re-run the verification in [Verification](verification.md) on the rolled-back release. If the rollback also fails, escalate to the owner immediately; do not keep retrying blindly.
- Open or update a blocking GitHub issue with the timeline, commands, evidence, and impact. Notify the PO and owner in Orca. Never hide or silently retry a failed deploy.
