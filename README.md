# atoms-demo

A working demo of an Atoms-style AI app builder: React console + Python/FastAPI service + DeepSeek API, built and operated by a small Orca bot team on one Alibaba Cloud ECS.

## Start here

- [Bot team workflow](docs/BOT_TEAM_WORKFLOW.md) — roles, labels, issue/PR lifecycle, shared-machine concurrency rules, review severity, QA, and deployment gates.
- [Architecture baseline](docs/ARCHITECTURE.md) — frontend/backend stack, repository layout, DeepSeek integration, single-machine constraints.
- [API contract](docs/API_CONTRACT.md) — contract-first interface between frontend and backend, owned by the Product Owner.
- [Aliyun operations playbook](ops/ALIYUN.md) — how Ops uses the locally configured Alibaba Cloud profile, deploys, verifies, and rolls back.
- [Bot souls](bots/) — portable `SOUL.md` files for Orca.

## Bot team

| Bot | Role | Soul |
|---|---|---|
| `Atoms - Product Owner` | Product Owner/Manager: scope, issues, interface contracts, dispatch, acceptance | [SOUL.md](bots/atoms-product-owner/SOUL.md) |
| `Atoms - Frontend Dev` | React/Vite/Tailwind/shadcn implementation, local verification, cross-review | [SOUL.md](bots/atoms-frontend-dev/SOUL.md) |
| `Atoms - Backend Dev` | Python/FastAPI/PostgreSQL/Redis/DeepSeek implementation, local verification, cross-review | [SOUL.md](bots/atoms-backend-dev/SOUL.md) |
| `Atoms - Ops` | Alibaba Cloud deployment, real-run verification, operational improvements | [SOUL.md](bots/atoms-ops/SOUL.md) |

Each folder under `bots/` contains that bot's `SOUL.md`, usable as the Orca bot's soul. Create the bots in Orca as the owner, use these names, and bind each bot to this repository (or a worktree of it). This repository does not create the bots automatically.

## Rules of the house

- Only the Product Owner dispatches work. No bot starts a task without a GitHub issue and a PO handoff.
- Every code PR needs CI green and an independent adversarial review with zero unresolved `P0`/`P1` findings.
- One issue, one branch, one worktree, one PR. Shared files and the shared machine are serialized; see the concurrency rules in the workflow.
- Secrets never enter this repository. Alibaba Cloud credentials stay in the local CLI profile; runtime secrets stay in the server-side `.env`.
- Bot souls stay short (≤ 1,000 characters) and reference the detailed docs; keep the details in this repository.
- The Product Owner keeps the feature set deliberately small and protects the core experience. New user-facing features require the owner's approval.
