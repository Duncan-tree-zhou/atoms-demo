# Aliyun Operations Playbook

Owner: `Atoms - Ops`. This is the detailed Aliyun interaction logic referenced by `bots/atoms-ops/SOUL.md` and `docs/BOT_TEAM_WORKFLOW.md`. It is authoritative for this demo's Aliyun operations; change it through a reviewed PR.

## 1. Scope and assumptions

- **One existing ECS**: 4 vCPU / 8 GiB, Alibaba Cloud Linux 4 LTS, x86_64, in a mainland-China region. Do not provision a replacement, resize the instance, or add a second node.
- **One public origin**, `atoms.treezh.com`, under the owner's ICP-filed `treezh.com`. It is the only public origin. DNS/ICP changes are out of scope for normal deployment.
- **Single machine**: Docker (Moby) + Docker Compose. PostgreSQL and Redis run as local containers. No Kubernetes, RDS, SLB, autoscaling, or HA for the demo.
- **Credentials**: the local machine has an Alibaba Cloud CLI profile configured by the owner. Use it; never move its secrets into this repo or the app server.
- **Deployment source**: a reviewed, merged `main` commit only.
- If any assumption is false, or a required resource/env value is missing, stop and ask the owner. Do not guess or provision.

### Current target (verified 2026-12-18)

The owner-provided target for this demo:

| Item | Value |
|---|---|
| Region | `cn-hangzhou` |
| ECS | `i-bp1fuj3q71x01gqxg6un` (`launch-advisor-20261218`) |
| Spec / OS | 4 vCPU / 8 GiB; `ecs.e-c1m2.xlarge`; Alibaba Cloud Linux 4.0.8 (OpenAnolis Edition), x86_64 |
| Public / private IP | `115.29.190.80` / `172.25.85.220` |
| Security group | `sg-bp10lw6ldtzs4s02298r` |
| Public ingress | TCP 80/443 and ICMP. **SSH 22 and RDP 3389 are closed.** |
| Public origin | `atoms.treezh.com` → `115.29.190.80` (A, TTL 600, `default` line, Alibaba Cloud DNS record `2133902651627722752`, zone `treezh.com`) |
| Local Aliyun CLI | `/opt/homebrew/bin/aliyun` 3.6.8; profile `default` (AK mode, `cn-hangzhou`); identity RAM user `power-application-user` |
| Local Workbench CLI | `workbench` v1.0.6; profile `default` (`RamRoleArn` → `admin-role`); shell commands run as `root` |

Verified on 2026-12-18: `aliyun sts GetCallerIdentity`, `aliyun ecs DescribeInstances`, and Workbench `list`/`exec`/`upload` succeed. The instance is running; `dnf` is available; outbound access to `mirrors.aliyun.com` works; Docker/Compose and the web/TLS stack are not installed yet. The domain resolves to the ECS but serves no application yet. The owner's existing `treezh.com` `@`/`www`/MX records are unrelated to this demo and must not be changed; `treezh.cn` is out of scope.

Normal shell access is **Workbench only**:

```bash
workbench exec -i i-bp1fuj3q71x01gqxg6un -r cn-hangzhou -c "<command>"
workbench connect -i i-bp1fuj3q71x01gqxg6un -r cn-hangzhou
workbench upload <local-file> <remote-path> -i i-bp1fuj3q71x01gqxg6un -r cn-hangzhou
workbench download <remote-path> [local-path] -i i-bp1fuj3q71x01gqxg6un -r cn-hangzhou
```

Do not reopen public 22 or 3389 without explicit owner approval; if an exception is approved, remove it immediately after use.

## 2. Credentials and profile handling

Check that the CLI and profile exist:

```bash
command -v aliyun
aliyun configure list          # shows the profile list; the active one is marked *
aliyun sts GetCallerIdentity   # proves the active credentials work
```

- Use the active profile. The current profile is `default` (AK mode, `cn-hangzhou`); still confirm with `aliyun configure list` before acting. If another profile must be selected, use `aliyun --profile <name> ...` and record the name in local, git-ignored `ops/target.env`.
- `aliyun configure list` masks the access key. Never run commands that print `access-key-secret` or `sts-token`, never `cat ~/.aliyun/config.json`, and never paste credentials into an issue, PR, Orca message, terminal log, or `ops/target.env`.
- If the profile is missing, invalid, or expired, stop and ask the owner. Do not run `aliyun configure`, create a RAM user/AccessKey, or switch accounts on your own.
- Prefer least-privilege RAM credentials/roles already set up by the owner. Never use the root account's AccessKey.
- The Alibaba Cloud CLI profile is for the **control plane** (discovery, security groups, instance state). The approved shell path is Workbench CLI; public SSH 22 is closed. Do not create new SSH keys or reopen 22/3389 without owner approval.
- Workbench CLI is installed and is the shell path. Its configuration is separate from the Aliyun CLI profile:

  ```bash
  workbench list ecs -r "$REGION_ID"
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c "hostname && cat /etc/os-release"
  ```

- Workbench has its own `~/.workbench/config.json` and AccessKey. Rotating the Aliyun CLI AccessKey does not update Workbench. If Workbench reports `InvalidAccessKeyId`, check its stored AccessKey; if it reports `EntityNotExist.Role`, check its `ram_role_arn`. The current profile uses `RamRoleArn` with `admin-role`; `workbench config --mode AliyunCLI` is an alternative that reuses the valid `~/.aliyun/config.json` profile.
- Keep local credential/config directories at `0700` and their config files at `0600`. Never commit them or copy their contents into the repo.

## 3. Discovery and preflight (read-only)

Set local, git-ignored target facts (suggested names):

```bash
# Put these in local ops/target.env (never commit it); source it before running commands.
ALIYUN_PROFILE=default
REGION_ID=cn-hangzhou
INSTANCE_ID=i-bp1fuj3q71x01gqxg6un
PUBLIC_IP=115.29.190.80
PRIVATE_IP=172.25.85.220
APP_DOMAIN=atoms.treezh.com
SECURITY_GROUP_ID=sg-bp10lw6ldtzs4s02298r
```

The block above records the current target; update the local file if the target changes. For discovery:

```bash
aliyun configure list
aliyun sts GetCallerIdentity

aliyun ecs DescribeInstances --RegionId "$REGION_ID" --PageSize 100 \
  | jq -r '.Instances.Instance[] | [.InstanceId, .InstanceName, .Status, .InstanceType, .OSName,
    ((.PublicIpAddress.IpAddress // []) | join(","))] | @tsv'
```

- Confirm there is exactly one intended target. If several instances match, stop and ask the owner; do not guess.
- Confirm the instance is running, is the expected 4 vCPU / 8 GiB spec, and has the expected public IP. On the host (via `workbench exec`), verify:

  ```bash
  cat /etc/os-release
  uname -m
  nproc
  free -h
  df -h
  docker --version
  docker compose version
  ```

- Confirm the domain points at the instance's public IP:

  ```bash
  dig +short "$APP_DOMAIN"
  ```

  If DNS is wrong, stop; DNS changes need owner approval.
- Inspect the security group before changing anything:

  ```bash
  aliyun ecs DescribeSecurityGroupAttribute --RegionId "$REGION_ID" --SecurityGroupId "$SECURITY_GROUP_ID"
  ```

  Only 80/443 (plus ICMP) may be public; SSH 22 and RDP 3389 are closed. Shell access uses Workbench. PostgreSQL 5432, Redis 6379, and the backend port 8000 must never be exposed.
- Check existing listeners on the host (`ss -lntp`). If another workload owns 80/443, stop and ask; never kill or remove it.

## 4. Remote access and host baseline

- Use Workbench CLI: `workbench exec` for non-interactive commands, `workbench connect` for an interactive shell, and `workbench upload` / `download` for files. Public SSH 22 is closed; do not install new credentials on the server without owner approval.
- For backups and deployments, transfer a `git archive` of the exact merged SHA with `workbench upload`. This avoids putting GitHub credentials on the ECS.
- Docker on Alibaba Cloud Linux 4 is provided by Moby; Compose is the plugin. If Docker is missing and the owner has confirmed installing it, run this through `workbench exec`:

  ```bash
  sudo dnf -y install moby docker-compose-plugin
  sudo systemctl enable --now docker
  docker --version
  docker compose version
  ```

  If the compose plugin is missing, follow Alibaba Cloud's Docker/Compose documentation; do not substitute a different runtime or open extra ports.
- Create the deployment layout only if needed:

  ```text
  /opt/atoms-demo/
    .env                      # runtime secrets, mode 600, never committed
    releases/<sha>/           # immutable contents of a merged commit
    current -> releases/<sha> # active release symlink
    data/                     # persistent data (or Docker named volumes)
    backups/
  ```

  `current` points at the last known-good release. Persistent data and mounts must stay outside a release directory so deploys and rollbacks do not replace data. Ops owns and documents the exact layout in `ops/`. The remote deploy user must have write access to `/opt/atoms-demo`, or use the approved sudo path; do not grant broad permissions.

- Check the server's `.env` names against the repo's `ops/.env.example`. Do not invent secret values. If a required value is missing, stop and ask the owner; never write it into a tracked file.

## 5. Deployment contract

Inputs: an owner/PO-approved task and merged commit SHA, repo code, and the server-side `.env`.

1. **Verify the SHA.** Locally fetch `origin`, resolve the approved `main` commit, and confirm it is merged and reviewed. Reject an unmerged branch, a dirty tree, or a commit not passed through the review/CI gates. Record the SHA.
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

## 6. Real-run verification

A deployment is not verified by `docker compose ps` alone. Run host commands through `workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c '<command>'`. After the new release is up, Ops must:

1. Check service status and logs:
   - `docker compose ps` shows the expected services and health;
   - last logs contain no startup errors or crash loops.
2. Check the health endpoint on the public URL:
   - `curl -fsS https://$APP_DOMAIN/api/health` returns HTTP 200 and a clean JSON payload (see `docs/API_CONTRACT.md`).
   - Use the health/smoke endpoints the backend defines; never report a fabricated result.
3. Run a short API smoke test for the changed area with real HTTP requests. Record status codes and representative responses (redact secrets).
4. Open the public demo in a browser and exercise the core flow end to end. Take a screenshot when UI changed. A healthy container with a broken page is a failed deploy.
5. Check TLS, domain, and any persistence path that the change touched.
6. Post evidence on each affected issue (and in Orca): deployed SHA, URL, timestamp, commands run, observed results, and any caveats. Set the issue to `ready-for-qa` for the PO's product acceptance; Ops does not close it.

If any required step fails, treat the deployment as failed and go to `§7`.

## 7. Rollback and incident handling

- Failure signals: unhealthy containers, failed health check, 5xx errors, failed core browser flow, a migration error, data corruption, or a broken domain/TLS path.
- Do not delete data. Stop the rollout, keep logs and command output, and roll back to the last known-good release:

  ```bash
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
    "ln -sfn /opt/atoms-demo/releases/$PREVIOUS_SHA /opt/atoms-demo/current && cd /opt/atoms-demo/current && docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml up -d"
  ```

- If the previous release is not compatible with the current database schema, stop and escalate immediately to the owner/PO; do not hand-edit production data. This is why a pre-migration backup and a rollback plan are required.
- Re-run the verification in `§6` on the rolled-back release. If the rollback also fails, escalate to the owner immediately; do not keep retrying blindly.
- Open or update a blocking GitHub issue with the timeline, commands, evidence, and impact. Notify the PO and owner in Orca. Never hide or silently retry a failed deploy.

## 8. Routine operations and guardrails

- **Backups**: take a pre-deploy database backup and keep daily backups for the demo. Store them outside release directories, check the backup file is non-empty, and periodically verify a restore.
- **Disk**: keep an eye on `docker system df` and `/opt/atoms-demo`; clean old releases/images only after confirming rollback is no longer needed and only with a documented retention rule.
- **Secrets**: only the owner manages credential creation/rotation. Never log env files, environment values, access keys, or certificate private keys.
- **Access**: only 80/443 (plus ICMP) public; SSH 22 and RDP 3389 are closed. Shell access is exclusively through Workbench unless the owner approves a temporary exception. Do not open PostgreSQL/Redis ports to debug from the internet; use a private tunnel with owner approval.
- **Changes**: operational configuration and code improvements go through GitHub issues/PRs and follow the same CI, review, and merge gates. No undocumented production-only edits.
- **Cost**: the demo stays on the one existing ECS. Do not create/delete paid resources, snapshots, buckets, EIPs, load balancers, or databases without owner approval.
- **Availability scope**: single machine, no HA. If the ECS or a core service is down, report it; do not silently build a second node or failover setup.
- **Compliance**: the public site uses the owner's ICP-filed domain and displays the required filing information. Do not change the domain or ICP filing.

## 9. First-run checklist (local, never committed)

Before the first deploy, Ops records the following in local `ops/target.env` or its local notes:

- [ ] Confirm the active Aliyun CLI profile (`default`) and region (`cn-hangzhou`).
- [ ] Confirm the target ECS instance ID, public/private IP, OS, and spec match the current target above.
- [ ] Confirm Workbench CLI access works (`workbench exec ...`) and public SSH 22 stays closed.
- [ ] Confirm the ICP-filed public subdomain `atoms.treezh.com` resolves to the ECS.
- [ ] Confirm the security group has only 80/443 (plus ICMP) public; 22 and 3389 are closed.
- [ ] Server-side `.env` variable names verified against `ops/.env.example`; values set only on the server.
- [ ] Docker/Compose installed (currently not installed); first deployment SHA and the last known-good release (if any).

## 10. Never do

- Never reveal, copy, or commit Alibaba Cloud credentials, API keys, certificates, or `.env` content.
- Never open PostgreSQL, Redis, admin, or internal API ports to the internet.
- Never deploy an unreviewed branch, uncommitted code, or a commit with failing CI.
- Never run `docker compose down -v`, `docker volume prune`, `docker system prune`, or equivalent destructive commands against the demo.
- Never create, resize, or delete paid cloud resources, or change DNS/ICP, without explicit owner approval.
- Never reopen public SSH 22 or RDP 3389 without explicit owner approval; remove any temporary exception immediately after use.
- Never modify production data by hand or leave a failed deployment unreported.
