# Environment and Preflight

Part of the [Aliyun operations index](../../ALIYUN.md). Read the key rules there first.

## Scope and assumptions

- **One existing ECS**: 4 vCPU / 8 GiB, Alibaba Cloud Linux 4 LTS, x86_64, in a mainland-China region. Do not provision a replacement, resize the instance, or add a second node.
- **One public origin**, `atoms.treezh.com`, under the owner's ICP-filed `treezh.com`. It is the only public origin. DNS/ICP changes are out of scope for normal deployment.
- **Single machine**: Docker (Moby) + Docker Compose. PostgreSQL and Redis run as local containers. No Kubernetes, RDS, SLB, autoscaling, or HA for the demo.
- **Credentials**: the local machine has an Alibaba Cloud CLI profile and a Workbench CLI profile configured by the owner. Use them; never move their secrets into this repo or the app server.
- **Deployment source**: a reviewed, merged `main` commit only.
- If any assumption is false, or a required resource/env value is missing, stop and ask the owner. Do not guess or provision.

## Current target (verified 2026-12-18)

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
| Host Docker | `moby` 29.5.1 + `docker-compose-plugin` 2.26.1 installed and enabled on 2026-12-18; registry mirror `https://docker.m.daocloud.io` configured (Docker Hub is unreachable from the ECS) |

Verified on 2026-12-18: `aliyun sts GetCallerIdentity`, `aliyun ecs DescribeInstances`, and Workbench `list`/`exec`/`upload` succeed. The instance is running; `dnf` is available; outbound access to `mirrors.aliyun.com`, PyPI, and the npm registry works; Docker/Compose are installed and the eight-service runtime stack (proxy, frontend, internal-gateway, trusted backend API, isolated worker, migrator, PostgreSQL, Redis) is defined in `ops/compose.yaml` (see [Runtime stack](runtime.md)). The owner's existing `treezh.com` `@`/`www`/MX records are unrelated to this demo and must not be changed; `treezh.cn` is out of scope.

Normal shell access is **Workbench only**; see [Access and credentials](access.md).

## Local target facts

Put these in local `ops/target.env` (git-ignored, never committed) and source it before running commands:

```bash
ALIYUN_PROFILE=default
REGION_ID=cn-hangzhou
INSTANCE_ID=i-bp1fuj3q71x01gqxg6un
PUBLIC_IP=115.29.190.80
PRIVATE_IP=172.25.85.220
APP_DOMAIN=atoms.treezh.com
SECURITY_GROUP_ID=sg-bp10lw6ldtzs4s02298r
```

Update the local file if the target changes.

## Discovery and preflight (read-only)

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

## First-run checklist

Before the first deploy, Ops confirms:

- [ ] Active Aliyun CLI profile (`default`) and region (`cn-hangzhou`).
- [ ] Target ECS instance ID, public/private IP, OS, and spec match the current target above.
- [ ] Workbench CLI access works (`workbench exec ...`) and public SSH 22 stays closed.
- [ ] The ICP-filed public subdomain `atoms.treezh.com` resolves to the ECS.
- [ ] The security group has only 80/443 (plus ICMP) public; 22 and 3389 are closed.
- [ ] Server-side `.env` variable names verified against `ops/.env.example` (including internal/worker tokens); values set only on the server.
- [ ] Docker/Compose installed and daemon registry mirror configured; first deployment SHA and the last known-good release (if any) recorded.
- [ ] Data layout owned by `root:root` (`workspaces` 711, `staging` 700, `published` 755); worker mounts only workspaces+staging, has restricted caps, and reaches backend only through internal-gateway (`/internal/*` only); `/internal/*` returns 404 publicly.
