# Routine Operations and Guardrails

Part of the [Aliyun operations index](../../ALIYUN.md). Access: [Access and credentials](access.md). Environment: [Environment and preflight](environment.md).

## Routine operations

- **Backups**: take a pre-deploy database backup and keep daily backups for the demo. Store them outside release directories, check the backup file is non-empty, and periodically verify a restore.
- **Disk**: keep an eye on `docker system df` and `/opt/atoms-demo`; clean old releases/images only after confirming rollback is no longer needed and only with a documented retention rule.
- **Secrets**: only the owner manages credential creation/rotation. Never log env files, environment values, access keys, or certificate private keys.
- **Access**: only 80/443 (plus ICMP) public; SSH 22 and RDP 3389 are closed. Shell access is exclusively through Workbench unless the owner approves a temporary exception. Do not open PostgreSQL/Redis ports to debug from the internet; use a private tunnel with owner approval.
- **Changes**: operational configuration and code improvements go through GitHub issues/PRs and follow the same local-verification, review, and merge gates. No undocumented production-only edits.
- **Cost**: the demo stays on the one existing ECS. Do not create/delete paid resources, snapshots, buckets, EIPs, load balancers, or databases without owner approval.
- **Availability scope**: single machine, no HA. If the ECS or a core service is down, report it; do not silently build a second node or failover setup.
- **Compliance**: the public site uses the owner's ICP-filed domain and displays the required filing information. Do not change the domain or ICP filing.

## Never do

- Never reveal, copy, or commit Alibaba Cloud credentials, API keys, certificates, or `.env` content.
- Never open PostgreSQL, Redis, admin, or internal API ports to the internet.
- Never deploy an unreviewed branch, uncommitted code, or a commit with failing local checks.
- Never run `docker compose down -v`, `docker volume prune`, `docker system prune`, or equivalent destructive commands against the demo.
- Never create, resize, or delete paid cloud resources, or change DNS/ICP, without explicit owner approval.
- Never reopen public SSH 22 or RDP 3389 without explicit owner approval; remove any temporary exception immediately after use.
- Never modify production data by hand or leave a failed deployment unreported.
