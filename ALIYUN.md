# Aliyun Operations — Index and Key Rules

Owner: `Atoms - Ops`. This is the canonical entry point for Aliyun operations on `atoms-demo`. Detailed procedures live in the modules below. The legacy path [`ops/ALIYUN.md`](ops/ALIYUN.md) forwards here.

## Key rules

- **One existing target.** Use the single ECS and the owner's ICP-filed `atoms.treezh.com`; never create, resize, delete, or pay for cloud resources or change DNS/ICP without explicit owner approval.
- **Right tool, right plane.** Aliyun CLI (`aliyun`) handles the control plane; Workbench CLI (`workbench`) handles shell and file operations. Public SSH 22 and RDP 3389 are closed; only 80/443 (plus ICMP) are public. Do not reopen 22/3389 without owner approval.
- **No credentials in the repo.** Never commit, print, paste, or send AccessKeys, certificates, tokens, `.env` content, or local config files.
- **Trust boundary.** The trusted backend API alone holds DB/Redis credentials, `.env`, `published/`, and the real DeepSeek key. The worker mounts only `workspaces/` and `staging/`, has no DB/Redis route, and shares no network with backend: it reaches only `internal-gateway:8080` (`/internal/*` forwarded to backend, `/api/*` 404) and the model gateway with a worker token. The public proxy returns 404 for `/internal/*`.
- **Use the existing profiles.** Aliyun CLI profile `default` (`cn-hangzhou`); Workbench profile `default` (`RamRoleArn` → `admin-role`). Report missing or invalid credentials to the owner; do not create RAM users, AccessKeys, roles, or SSH keys.
- **Deploy only reviewed, merged `main`.** One deployment at a time. Record the SHA. Never deploy a feature branch, uncommitted tree, or code with failing local checks.
- **Single machine.** Docker Compose only; no Kubernetes, RDS, SLB, autoscaling, or HA for this demo. Keep PostgreSQL, Redis, and internal services private.
- **Prove it works.** After a deploy, verify the real demo: health/API, core browser flow, TLS/domain, logs, persistence. Running containers is not verification.
- **Protect data and roll back.** Back up before migrations; keep the previous release; roll back on failure. Never run `docker compose down -v`, remove volumes, or hand-edit production data.
- **Ops reports; the PO accepts.** Provide deployment evidence; the Product Owner performs product acceptance and closes the issue.
- **Target verified 2026-12-18.** Update the environment module when the target changes.

## Current target at a glance

| Item | Value |
|---|---|
| Region | `cn-hangzhou` |
| ECS | `i-bp1fuj3q71x01gqxg6un` (`launch-advisor-20261218`) — 4 vCPU / 8 GiB, Alibaba Cloud Linux 4 |
| Public IP | `115.29.190.80` |
| Public origin | `atoms.treezh.com` |
| Security group | `sg-bp10lw6ldtzs4s02298r` — public: TCP 80/443 + ICMP; 22/3389 closed |
| Shell access | Workbench CLI only (`workbench exec` / `connect` / `upload` / `download`) |
| Runtime stack | `ops/compose.yaml` (Caddy proxy, static frontend console, internal-gateway sidecar, trusted backend API, isolated generation worker, migrator, PostgreSQL 16, Redis 7); see [Runtime stack](ops/aliyun/runtime.md) |

## Modules

Read the module for the task at hand; the key rules above always apply.

- [Environment and preflight](ops/aliyun/environment.md) — current target, verified state, DNS/security group, discovery, first-run checklist.
- [Access and credentials](ops/aliyun/access.md) — Aliyun CLI, Workbench CLI, profile/config handling, no-SSH policy.
- [Runtime stack](ops/aliyun/runtime.md) — compose services, trust boundary/isolation (worker mounts, caps, networks), runtime toolchains, data layout, server `.env` + DeepSeek/internal token procedure, proxy routes (`/api` + WS, `/p/<id>/` static, `/internal/*` 404, console), Docker mirror.
- [Deployment](ops/aliyun/deployment.md) — host baseline, Docker/Compose, release layout, deploy steps.
- [Verification](ops/aliyun/verification.md) — real-run checks and evidence required.
- [Rollback and incidents](ops/aliyun/rollback.md) — rollback command and incident handling.
- [Routine operations and guardrails](ops/aliyun/operations.md) — backup/disk/secret/access/cost rules and the full "Never" list.

## Quick commands

```bash
aliyun sts GetCallerIdentity
aliyun ecs DescribeInstances --RegionId cn-hangzhou

workbench list ecs -r cn-hangzhou
workbench exec -i i-bp1fuj3q71x01gqxg6un -r cn-hangzhou -c '<command>'
workbench connect -i i-bp1fuj3q71x01gqxg6un -r cn-hangzhou
```

Detailed current values and preflight steps are in [Environment and preflight](ops/aliyun/environment.md).
