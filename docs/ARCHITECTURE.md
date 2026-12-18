# Architecture Baseline

Status: initial baseline for `atoms-demo`, owned by the Product Owner and updated through reviewed PRs. Product scope lives in owner-approved GitHub issues; this file fixes the technical baseline and repository conventions.

## Product context

`atoms-demo` is a narrow, single-machine demo of an Atoms-style AI app builder: a React console talks to a Python service and uses DeepSeek as the model provider. Favor a reliable core flow over breadth.

## Stack

| Layer | Baseline |
|---|---|
| Frontend | React + TypeScript + Vite + Tailwind CSS + shadcn/ui. Node.js LTS, pinned in repo configuration. |
| Backend | Python 3.12.x, FastAPI, Pydantic v2, SQLAlchemy 2.0 + Alembic. Use `uv` for dependency and lockfile management. |
| Data | PostgreSQL 16 and Redis 7 as containers on the same ECS. Add pgvector only if a feature needs retrieval. |
| Jobs / agents | Start with simple synchronous requests. Add a background worker (Celery or Arq) and LangGraph only when a feature needs long-running or multi-step agent work. |
| Model gateway | DeepSeek's OpenAI-compatible API at `https://api.deepseek.com`. At the time of writing, current model IDs are `deepseek-flash` (fast, vision-capable) and `deepseek-v4-pro` (complex reasoning/coding). Keep them configurable and verify names against DeepSeek docs before pinning. |
| Runtime | One Alibaba Cloud ECS: 4 vCPU / 8 GiB, Alibaba Cloud Linux 4 LTS, x86_64. Docker (Moby) + Docker Compose. No Kubernetes, managed database, or HA for the demo. |
| Public edge | One public origin on the owner's ICP-filed domain; HTTPS on 443; redirect 80 to 443. Only ports 80/443 (plus ICMP) are public; SSH 22 and RDP 3389 are closed, and shell access uses Workbench. Ops chooses Nginx or Caddy and manages the certificate. |

- The browser never holds the DeepSeek API key. The backend calls the model server-side and records usage per request.
- Use stable prompt prefixes where possible so DeepSeek context caching is effective. Choose thinking/reasoning settings per task: cheap and fast by default, thinking enabled for complex code work.
- Use `/api` as the default API prefix under the single public origin. Splitting frontend and API onto separate domains is an owner/PO decision and must update this document.
- Every new dependency or major infrastructure choice requires a PO-approved issue. Do not introduce a queue, vector database, or extra service speculatively.

## Repository layout

```text
ALIYUN.md    Aliyun operations index and key rules
frontend/    React + Vite application
backend/     FastAPI service, worker, and tests
ops/         Docker Compose, reverse proxy, deployment scripts, and aliyun/ modules
docs/        Bot team workflow, architecture, API contract
souls/       Backup copies of the live Orca bot SOULs
scripts/     Small repository maintenance scripts
.github/     Issue and PR templates
```

- `ops/compose.yaml` is the service definition and `ops/.env.example` documents required environment variable names. The real `.env` lives only on the server.
- The deployment directory on the ECS is `/opt/atoms-demo`, with runtime secrets in `/opt/atoms-demo/.env` (mode 600) and persistent data outside release directories. Ops owns the exact layout and must document it in `ops/`.
- Only the reverse proxy publishes 80/443. PostgreSQL, Redis, and the backend remain on the internal Compose network; never publish 5432, 6379, or 8000.
- Production serves a built frontend through the reverse proxy, not a Vite dev server.

## Verification baseline

| Area | Required local evidence before a PR |
|---|---|
| Frontend | Lint, typecheck, tests, production build, and affected flows exercised in a browser. |
| Backend | Format/lint, typecheck, tests, migrations, stack starts, and affected endpoints exercised with real HTTP. |
| Full stack | Relevant services built and run together; end-to-end smoke of the changed flow. |

Once tooling exists, expose one documented command per stack (for example a root `Makefile`) and make the PR evidence quote exact commands and results. The project has no CI pipeline: builds and checks run locally, and the PR must quote the exact local commands and results; local verification evidence checked by the reviewer and the PO is the gate. Do not commit build artifacts, caches, or generated files.

## Out of scope until the owner approves

- Kubernetes, service mesh, multi-region, HA, autoscaling, or managed cloud databases.
- A general-purpose multi-agent runtime or plugin system.
- Speculative features. The Product Owner must keep the demo's core flow sharp and say no to nice-to-haves.
