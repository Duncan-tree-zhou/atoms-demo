# Deployment

Part of the [Aliyun operations index](../../ALIYUN.md). Access details: [Access and credentials](access.md). Environment and preflight: [Environment and preflight](environment.md).

## Host baseline

- Use Workbench CLI: `workbench exec` for non-interactive commands, `workbench connect` for an interactive shell, and `workbench upload` / `download` for files. Public SSH 22 is closed; do not install new credentials on the server without owner approval.
- For backups and deployments, transfer a `git archive` of the exact merged SHA with `workbench upload`. This avoids putting GitHub credentials on the ECS.
- Docker on Alibaba Cloud Linux 4 is provided by Moby; Compose is the plugin. If Docker is missing and the owner has confirmed installing it, run this through `workbench exec`:

  ```bash
  sudo dnf -y install moby docker-compose-plugin
  sudo systemctl enable --now docker
  docker --version
  docker compose version
  ```

  At verification time Docker/Compose are not installed yet. If the compose plugin is missing, follow Alibaba Cloud's Docker/Compose documentation; do not substitute a different runtime or open extra ports.
- Create the deployment layout only if needed:

  ```text
  /opt/atoms-demo/
    .env                      # runtime secrets, mode 600, never committed
    releases/<sha>/           # immutable contents of a merged commit
    current -> releases/<sha> # active release symlink
    data/                     # persistent data (or Docker named volumes)
    backups/
  ```

  `current` points at the last known-good release. Persistent data and mounts must stay outside a release directory so deploys and rollbacks do not replace data. Ops owns and documents the exact layout in `ops/`. `workbench exec` runs as root on this instance; do not grant broad permissions to others.
- Check the server's `.env` names against the repo's `ops/.env.example`. Do not invent secret values. If a required value is missing, stop and ask the owner; never write it into a tracked file.

## Deployment contract

Inputs: an owner/PO-approved task and merged commit SHA, repo code, and the server-side `.env`.

1. **Verify the SHA.** Locally fetch `origin`, resolve the approved `main` commit, and confirm it is merged and reviewed. Reject an unmerged branch, a dirty tree, or a commit not passed through the review/local-verification gates. Record the SHA.
2. **Claim the deploy slot.** Post the intended SHA in Orca and on the relevant issue. Only one deployment may run at a time. If another is active, wait.
3. **Transfer an immutable archive.**

   ```bash
   git fetch origin
   DEPLOY_SHA=$(git rev-parse origin/main)   # verify this is the approved SHA first
   ARCHIVE="/tmp/atoms-demo-$DEPLOY_SHA.tar.gz"
   git archive --format=tar.gz -o "$ARCHIVE" "$DEPLOY_SHA"
   workbench upload "$ARCHIVE" /tmp/ --instance-id "$INSTANCE_ID" --region "$REGION_ID" --force
   workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
     "set -e; mkdir -p /opt/atoms-demo/releases/$DEPLOY_SHA; tar -xzf /tmp/atoms-demo-$DEPLOY_SHA.tar.gz -C /opt/atoms-demo/releases/$DEPLOY_SHA; rm -f /tmp/atoms-demo-$DEPLOY_SHA.tar.gz"
   ```

   Do not use a branch's working tree as the release. Keep the SHA in the release path for traceability.
4. **Build before switching traffic.**

   ```bash
   workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
     "cd /opt/atoms-demo/releases/$DEPLOY_SHA && docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml build"
   ```

   The repo's compose file must exist and define the services. If it is missing or the build fails, stop, report, and do not switch `current`.
5. **Back up and migrate (if this release changes the schema).** Take a PostgreSQL backup first:

   ```bash
   workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
     "cd /opt/atoms-demo && mkdir -p backups && docker compose --env-file .env -f current/ops/compose.yaml exec -T postgres sh -c 'pg_dump -U \"\$POSTGRES_USER\" \"\$POSTGRES_DB\"' > backups/pre-$DEPLOY_SHA.sql"
   ```

   Use the actual compose service and credentials from the repo (this example assumes a `postgres` service and the standard `POSTGRES_USER`/`POSTGRES_DB` container variables). Verify the backup file is non-empty. Run the migration command documented by the backend as a separate one-off step before switching traffic. If the migration fails or is destructive without a rollback plan, stop and roll back; do not edit production data by hand.
6. **Switch and start.**

   ```bash
   workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
     "ln -sfn /opt/atoms-demo/releases/$DEPLOY_SHA /opt/atoms-demo/current && cd /opt/atoms-demo/current && docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml up -d"
   ```

   Use `up -d` only. Never `docker compose down -v`; never remove volumes or data.
7. **Do not clean up previous releases immediately.** Keep at least the last known-good release and its image layer for rollback. Never delete the release `current` points to.

- The public edge must terminate HTTPS on 443 and redirect HTTP 80 to HTTPS. Only 80/443 (plus ICMP) are public. Keep PostgreSQL, Redis, and internal backends on the internal Compose network.
- If the demo needs a certificate, use the owner's chosen method (Aliyun certificate or the reverse proxy's ACME flow). Do not change DNS or ICP records to do it.
