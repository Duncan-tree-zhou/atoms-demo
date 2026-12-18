# atoms-demo

A working demo of an Atoms-style AI app builder: React console + Python/FastAPI service + DeepSeek API, built and operated by a small Orca bot team on one Alibaba Cloud ECS.

## Start here

- [Agent guide (AGENTS.md)](AGENTS.md) — root agent guide: project conventions (公约) + simple project usage guide (攻略); the detailed docs below remain authoritative.
- [Bot team workflow](docs/BOT_TEAM_WORKFLOW.md) — roles, labels, issue/PR lifecycle, shared-machine concurrency rules, review severity, QA, and deployment gates.
- [Architecture baseline](docs/ARCHITECTURE.md) — frontend/backend stack, repository layout, DeepSeek integration, single-machine constraints.
- [API contract](docs/API_CONTRACT.md) — contract-first interface between frontend and backend, owned by the Product Owner.
- [Aliyun operations index](ALIYUN.md) — key rules and links to the modular Ops runbook in `ops/aliyun/`.
- [Bot soul backups](souls/) — backup copies of the live Orca bot souls.

## Bot team

| Bot | Role | Soul |
|---|---|---|
| `Atoms - Product Owner` | Product Owner/Manager: scope, issues, interface contracts, dispatch, acceptance | [Atoms - Product Owner SOUL.md](<souls/Atoms - Product Owner SOUL.md>) |
| `Atoms - Frontend Dev` | React/Vite/Tailwind/shadcn implementation, local verification, cross-review | [Atoms - Frontend Dev SOUL.md](<souls/Atoms - Frontend Dev SOUL.md>) |
| `Atoms - Backend Dev` | Python/FastAPI/PostgreSQL/Redis/DeepSeek implementation, local verification, cross-review | [Atoms - Backend Dev SOUL.md](<souls/Atoms - Backend Dev SOUL.md>) |
| `Atoms - Ops` | All ops tasks: Alibaba Cloud deployment, runtime configuration, real-run verification, operational improvements | [Atoms - Ops SOUL.md](<souls/Atoms - Ops SOUL.md>) |

The live bot configuration is in Orca. The `souls/` directory holds one backup file per bot, named `<bot name> SOUL.md`; sync a change back here after editing the live soul. The Ops soul references the root [ALIYUN.md](ALIYUN.md).

## Rules of the house

- Only the Product Owner dispatches work. No bot starts a task without a GitHub issue and a PO handoff.
- Every code PR needs local checks passing (commands and results quoted in the PR) and an independent adversarial review with zero unresolved `P0`/`P1` findings. There is no CI pipeline; checks run locally.
- All operations tasks are handled by `Atoms - Ops`; the Product Owner routes ops tasks and other bots hand off ops needs to the PO/Ops.
- One issue, one branch, one worktree, one PR. Shared files and the shared machine are serialized; see the concurrency rules in the workflow.
- Secrets never enter this repository. Alibaba Cloud credentials stay in the local CLI profile; runtime secrets stay in the server-side `.env`.
- Bot souls stay short (≤ 1,000 characters) and reference the detailed docs; keep the details in this repository.
- The Product Owner keeps the feature set deliberately small and protects the core experience. New user-facing features require the owner's approval.
