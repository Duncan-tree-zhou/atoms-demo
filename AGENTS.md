# AGENTS.md — atoms-demo

Entry point for coding agents at the repository root. It summarizes the project
conventions (公约) and a simple usage guide (攻略). The detailed docs linked
below remain authoritative if anything here conflicts.

## 1. Project conventions (公约)

### Roles

| Role | Owns / scope |
|---|---|
| `Atoms - Product Owner` | Owner goals, scope, GitHub issues, interface contract (`docs/API_CONTRACT.md`), dispatch, QA acceptance; routes all ops tasks |
| `Atoms - Frontend Dev` | `frontend/` implementation, local verification, cross-review |
| `Atoms - Backend Dev` | `backend/` implementation, local verification, cross-review |
| `Atoms - Ops` | All ops tasks: Aliyun/ECS, deployment, runtime configuration, real-run verification, operational improvements, ops reviews |
| Human Owner | Final decisions, paid resources, credentials, workflow changes |

### No CI; verify locally

- There is no CI pipeline and no GitHub Actions workflows exist or are planned.
- Builds, lint, type-check, tests, migrations, and startup/HTTP/browser checks run
  locally in the author's worktree.
- Quote the exact commands and results in the PR body.
- The independent reviewer checks the evidence; the Product Owner verifies merged
  `main` and, when runtime-relevant, the deployed demo.

### All ops tasks are handled by `Atoms - Ops`

- Aliyun/ECS, deployment, runtime configuration, real-run verification,
  operational improvements, and ops reviews are handled by `Atoms - Ops`.
- The Product Owner routes ops tasks. Other bots hand off ops needs to the
  PO/Ops and do not do ops work.

### Workflow essentials

- GitHub is the durable record; Orca is the wake-up and coordination layer.
- Only the Product Owner creates and dispatches issues. Do not start work without
  an assigned `ready-for-dev` issue.
- One issue, one branch, one worktree, one PR. Never push directly to `main`.
- PRs and commits reference issues with `Refs #<ID>` only — never auto-closing
  keywords (`Closes`, `Fixes`, `Resolves`).
- Independent adversarial review by a bot other than the author; merge only with
  zero unresolved `P0`/`P1`.
- The author merges (squash) after review approval and passing local evidence.
- Shared files and the shared machine are serialized (see
  `docs/BOT_TEAM_WORKFLOW.md` §5). Never widen an issue's `Touches`.
- Contract-first: the Product Owner owns and freezes `docs/API_CONTRACT.md`.
- New user-facing features require owner approval.
- Secrets never enter the repository.
- Bot souls stay short (≤ 1,000 characters) and point to the docs.

## 2. Simple project usage guide (攻略)

### Repository layout

```text
frontend/    React + TypeScript + Vite app (pnpm) — see frontend/README.md
backend/     FastAPI + SQLAlchemy/Alembic service, PostgreSQL/Redis, tests (uv) — see backend/README.md
ops/         Aliyun runbook: ops/aliyun/ modules (ops/ALIYUN.md is a compatibility redirect)
docs/        BOT_TEAM_WORKFLOW.md, ARCHITECTURE.md, API_CONTRACT.md
scripts/     Repository maintenance scripts (e.g. bootstrap-github-labels.sh)
souls/       Backup copies of the live Orca bot SOULs
ALIYUN.md    Aliyun operations index and key rules
README.md    Repository overview and start-here links
```

### Toolchain

- **Frontend:** Node.js 26.x (`frontend/.nvmrc` is `26.*`, `engines.node`
  `^26.0.0`) and pnpm 12.x (`engines.pnpm` `^12.0.0`, `packageManager`
  `pnpm@12.29.0`). `pnpm install` fails on other majors because `engineStrict`
  is set in `frontend/pnpm-workspace.yaml`.
- **Backend:** Python 3.12.x (`backend/.python-version` is `3.12`;
  `requires-python = ">=3.12,<3.13"`); dependencies and Python are managed with
  `uv`.
- **Data:** PostgreSQL 16 and Redis 7.
- **Ops deployment:** Docker (Moby) + Docker Compose on one Alibaba Cloud ECS
  (Alibaba Cloud Linux 4).

### Frontend commands (from `frontend/README.md`)

```bash
cd frontend
pnpm install
pnpm create:env                              # creates .env from .env.example
pnpm exec playwright install chromium        # Chromium for Vitest browser tests and E2E
pnpm dev                                     # http://localhost:5173

pnpm check       # Biome lint/format check + TypeScript type check
pnpm test        # unit and component tests (Vitest)
pnpm build       # type-check + production build (output in dist/)
pnpm e2e:local   # Cucumber/Playwright E2E (start pnpm dev first)
```

Never commit `.env`; it is ignored by `.gitignore`.

### Backend commands (from `backend/README.md`)

```bash
cd backend
uv python install 3.12
uv sync
cp .env.example .env   # local only; .env is gitignored
# edit .env for your local PostgreSQL/Redis

uv run ruff format --check .
uv run ruff check .
uv run mypy .
uv run pytest
uv run alembic upgrade head
uv run uvicorn atoms_backend.web.application:get_app --factory --host 127.0.0.1 --port 8000
```

- **Environment variables:** all settings use the `ATOMS_BACKEND_` prefix and are
  documented in `backend/.env.example` and `backend/README.md`. Never commit
  `.env` or real credentials.
- **Tests:** `uv run pytest` needs real PostgreSQL 16 and Redis 7 (nothing is
  mocked or skipped). Pytest sets `ATOMS_BACKEND_ENVIRONMENT=pytest` and
  `ATOMS_BACKEND_DB_BASE=atoms_backend_test`; the fixtures create and drop the
  isolated `atoms_backend_test` database, so tests never touch the development
  database.
- **Local compose:** `backend/docker-compose.yml` is a worktree-local
  convenience (project name `atoms-backend-4`, all published ports bound to
  `127.0.0.1`, default host ports `18084`/`15432`/`16379`, overridable with
  `ATOMS_BACKEND_API_HOST_PORT`/`ATOMS_BACKEND_DB_HOST_PORT`/
  `ATOMS_BACKEND_REDIS_HOST_PORT`). Use `docker compose up -d --wait db redis`
  for the test databases or `docker compose up --build` for the full stack.

### Ops and deploy pointer

- Read root [`ALIYUN.md`](ALIYUN.md) and the `ops/aliyun/` modules, starting
  with [`ops/aliyun/deployment.md`](ops/aliyun/deployment.md).
- Only `Atoms - Ops` deploys. Deploy reviewed, merged `main` only, one deployment
  at a time, and record the SHA.
- Never publish PostgreSQL, Redis, or backend ports beyond the reverse proxy.
  Only TCP 80/443 (plus ICMP) are public; SSH 22 and RDP 3389 stay closed.

### Docs map

- [`docs/BOT_TEAM_WORKFLOW.md`](docs/BOT_TEAM_WORKFLOW.md) — team workflow,
  roles, labels, concurrency, review, local verification, and merge gates.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — technical baseline, stack,
  repository layout, and verification baseline.
- [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md) — PO-owned HTTP interface
  contract.
- [`ALIYUN.md`](ALIYUN.md) and [`ops/aliyun/`](ops/aliyun/) — Aliyun operations
  index and detailed runbooks.
- [`frontend/README.md`](frontend/README.md) and
  [`backend/README.md`](backend/README.md) — per-stack setup, commands, and
  environment notes.
- [`souls/`](souls/) — backup copies of the live Orca bot SOULs.
