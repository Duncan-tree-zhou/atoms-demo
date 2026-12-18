# atoms-demo backend

FastAPI service scaffold for `atoms-demo`, generated from the MIT-licensed
[`s3rius/FastAPI-template`](https://github.com/s3rius/FastAPI-template) generator
and adapted for the baseline in [`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md).

- **Distribution name**: `atoms-backend` (version `0.0.0`)
- **Package / import name**: `atoms_backend`
- **Environment variable prefix**: `ATOMS_BACKEND_`
- **Python baseline**: 3.12.x (pinned with `.python-version` and `requires-python = ">=3.12,<3.13"`)

## Template origin

- Upstream: <https://github.com/s3rius/FastAPI-template>
- Reference: tag `6.1.2` + 2 commits at `f7ed808` (generator tooling, not vendored)
- License: MIT, preserved in [`LICENSE`](./LICENSE) (Copyright (c) 2022 Pavel Kirilin)
- Generated in a temporary directory, then copied into `backend/` without the
  generator's nested `.git`, `.venv`, caches, or `.env`.

Generator options used:

```bash
uv run fastapi_template \
  --name atoms_backend \
  --api-type rest \
  --db postgresql \
  --orm sqlalchemy \
  --ci none \
  --redis \
  --migrations \
  --routers \
  --dummy \
  --quiet
```

`--quiet` was added to the suggested flags from issue #4 so the generator does
not open an interactive TUI for feature selection.

Feature matrix matches the baseline: REST API, PostgreSQL, SQLAlchemy 2.0,
Alembic migrations, Redis, example routers and dummy model. Disabled: GraphQL,
RabbitMQ, Kafka, NATS, taskiq, fastapi-users/auth, Prometheus, Sentry, OTLP,
Traefik labels, loguru, gunicorn, self-hosted Swagger UI, and CI generation.
No atoms-demo product feature is implemented in this scaffold; the template's
echo, dummy, and Redis routes remain as placeholder demo content.

### atoms-demo adaptations

- **Python 3.12.x everywhere**: `.python-version` is `3.12`; `pyproject.toml`
  uses `requires-python = ">=3.12,<3.13"`, mypy `python_version = "3.12"` and
  Ruff `target-version = "py312"`; `Dockerfile` uses
  `python:3.12-slim-trixie` and `ghcr.io/astral-sh/uv:0.11.7-python3.12-trixie`.
- **Health endpoint**: `GET /api/health` implements `docs/API_CONTRACT.md` and
  returns HTTP 200 with `{"status":"ok"}`. It exposes no secrets, environment
  values, or version data. A pytest test asserts the exact response shape and
  that environment values do not leak.
- **Metadata / branding**: distribution name `atoms-backend`, version `0.0.0`,
  description set for atoms-demo; template README replaced; the
  `[fastapi-template.options]` block removed from `pyproject.toml`.
- **Cleanup**: upstream `.github/` workflow, `.gitlab-ci.yml`, OTLP compose
  overlay, generator manifests/files, nested `.git`, caches and `.env` were not
  kept. The unused `atoms_backend/log.py` module (a leftover from the disabled
  Loguru option that imports `loguru`, which is not a dependency) and the
  unused `pymongo` dependency emitted by the template were removed.
- **Local compose safety**: `docker-compose.yml` is local-only, uses compose
  project name `atoms-backend-4`, binds all published ports to `127.0.0.1`,
  defaults to non-standard host ports, and never publishes PostgreSQL/Redis on
  `0.0.0.0`. `ops/compose.yaml` is owned by Ops and is not touched here.
- **Tests use the isolated database `atoms_backend_test`** (set automatically
  by `pyproject.toml` pytest env; override `ATOMS_BACKEND_DB_BASE` if needed).

## Setup

`uv` manages Python and dependencies. The host system Python is not used.

```bash
cd backend
uv python install 3.12
uv sync
cp .env.example .env   # local only; .env is gitignored
# edit .env for your local PostgreSQL/Redis
```

Note: `uv sync` may also update `uv.lock`; commit lockfile changes together
with `pyproject.toml` changes (`uv lock --check` verifies consistency).

## Environment variables

All settings are defined in `atoms_backend/settings.py` and read with the
`ATOMS_BACKEND_` prefix from the environment or a local `.env` file. See
[`.env.example`](./.env.example) for a copyable template.

| Variable | Default / example | Purpose |
|---|---|---|
| `ATOMS_BACKEND_HOST` | `127.0.0.1` | Uvicorn bind host |
| `ATOMS_BACKEND_PORT` | `8000` | Uvicorn port |
| `ATOMS_BACKEND_WORKERS_COUNT` | `1` | Uvicorn worker count |
| `ATOMS_BACKEND_RELOAD` | `false` | Uvicorn auto-reload |
| `ATOMS_BACKEND_ENVIRONMENT` | `dev` | Environment name (`pytest` under tests) |
| `ATOMS_BACKEND_LOG_LEVEL` | `INFO` | Log level (`NOTSET`, `DEBUG`, `INFO`, `WARNING`, `ERROR`, `FATAL`) |
| `ATOMS_BACKEND_DB_HOST` | `127.0.0.1` | PostgreSQL host |
| `ATOMS_BACKEND_DB_PORT` | `5432` | PostgreSQL port |
| `ATOMS_BACKEND_DB_USER` | `atoms_backend` | PostgreSQL user |
| `ATOMS_BACKEND_DB_PASS` | `atoms_backend` in `settings.py`; `change-me-local-dev-password` in `.env.example` | PostgreSQL password (local-dev placeholder; use a real local secret in `.env`) |
| `ATOMS_BACKEND_DB_BASE` | `atoms_backend` | PostgreSQL database (`atoms_backend_test` under tests) |
| `ATOMS_BACKEND_DB_ECHO` | `false` | SQLAlchemy SQL echo |
| `ATOMS_BACKEND_REDIS_HOST` | `127.0.0.1` | Redis host |
| `ATOMS_BACKEND_REDIS_PORT` | `6379` | Redis port |
| `ATOMS_BACKEND_REDIS_USER` | unset | Optional Redis ACL user |
| `ATOMS_BACKEND_REDIS_PASS` | unset | Optional Redis password |
| `ATOMS_BACKEND_REDIS_BASE` | unset | Optional Redis logical database index (integer) |

The `ATOMS_BACKEND_DB_PASS` default inside `settings.py` is the template's local
development placeholder (`atoms_backend`); do not use it outside local dev. No
real `.env`, secrets, or credentials are committed.

## Running the app

```bash
cd backend
uv run python -m atoms_backend
# or:
uv run uvicorn atoms_backend.web.application:get_app --factory --host 127.0.0.1 --port 8000
```

Routes are mounted under `/api`:

- `GET http://127.0.0.1:8000/api/health` → `200 {"status":"ok"}`
- `GET http://127.0.0.1:8000/api/docs` → Swagger UI
- `GET http://127.0.0.1:8000/api/openapi.json` → OpenAPI document
- Demo placeholders: `POST /api/echo/`, `PUT|GET /api/dummy/`, `PUT|GET /api/redis/`

The app requires PostgreSQL and Redis to be reachable for lifespan/demo
routes; `/api/health` itself is a liveness check.

## Tests

Tests use **real PostgreSQL 16 and Redis 7**; the fixtures create and drop the
test database and talk to Redis. Nothing is silently skipped or mocked.

```bash
cd backend
# 1. Start PostgreSQL 16 and Redis 7 on loopback (e.g. docker compose db redis,
#    or natively on 127.0.0.1 with private data dirs/ports).
# 2. Point the app at them (environment variables or local .env), then:
uv run pytest -vv
```

If you use `docker-compose.yml` for the auxiliary services on the host, run
`docker compose up -d --wait db redis` and set
`ATOMS_BACKEND_DB_HOST=127.0.0.1`, `ATOMS_BACKEND_DB_PORT=15432`,
`ATOMS_BACKEND_DB_PASS=...`, `ATOMS_BACKEND_REDIS_HOST=127.0.0.1`,
`ATOMS_BACKEND_REDIS_PORT=16379` before `uv run pytest`. Tests always target
`atoms_backend_test` (created and dropped by the fixtures), so they do not
collide with the development database or other worktrees.

## Migrations

Alembic is configured in `alembic.ini` and uses `settings.db_url`.

```bash
cd backend
uv run alembic upgrade head      # apply migrations to ATOMS_BACKEND_DB_BASE
uv run alembic current           # show current revision
uv run alembic downgrade base    # revert all migrations
uv run alembic revision --autogenerate -m "message"
```

The target database must exist before running migrations (the compose `db`
service creates `POSTGRES_DB`, or run `createdb` for a native server).

## Local Docker Compose

`backend/docker-compose.yml` is a developer convenience for this worktree only
and does not replace or modify `ops/compose.yaml`.

```bash
cd backend
docker compose up --build
# api        -> http://127.0.0.1:18084 (published loopback only)
# db         -> postgres:16 on 127.0.0.1:15432 (loopback only)
# redis      -> redis:7 on 127.0.0.1:16379 (loopback only)
# migrator   -> runs alembic upgrade head once before api starts
docker compose down
```

- Compose project name: `atoms-backend-4`; volume: `atoms-backend-4-db-data`.
- Host ports default to non-standard values (`18084`/`15432`/`16379`) and are
  overridable with `ATOMS_BACKEND_API_HOST_PORT`,
  `ATOMS_BACKEND_DB_HOST_PORT`, and `ATOMS_BACKEND_REDIS_HOST_PORT` to avoid
  colliding with parallel worktrees.
- All published ports use `127.0.0.1`; PostgreSQL and Redis are never exposed
  on a non-loopback address.
- `ATOMS_BACKEND_HOST: 0.0.0.0` in the API service is only the in-container
  bind address; the host mapping remains loopback-only.
- Tests use `atoms_backend_test`, separate from the compose development DB.

## Quality checks

```bash
cd backend
uv run ruff format --check .
uv run ruff check .
uv run mypy .
uv run pytest
```

`pre-commit` is configured in `.pre-commit-config.yaml` and runs Ruff and mypy.
