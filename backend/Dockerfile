FROM ghcr.io/astral-sh/uv:0.11.7-python3.12-trixie AS uv

# -----------------------------------
# Node.js 26 + pnpm 12 toolchain for the generation worker (#16/#17)
# -----------------------------------
FROM node:26-trixie-slim AS node
RUN npm install --global pnpm@12.29.0

# -----------------------------------
# STAGE 1: prod stage
# Only install main dependencies
# -----------------------------------
FROM python:3.12-slim-trixie AS prod
RUN apt-get update && apt-get install -y \
  gcc \
  ffmpeg \
  && rm -rf /var/lib/apt/lists/*

ENV UV_COMPILE_BYTECODE=1
ENV UV_LINK_MODE=copy
ENV UV_PROJECT_ENVIRONMENT=/usr/local
ENV UV_PYTHON_DOWNLOADS=never
ENV UV_NO_MANAGED_PYTHON=1

# Provide Node 26 + pnpm 12 for the worker's generation/build toolchain.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/bin/npm /usr/local/bin/npm
COPY --from=node /usr/local/bin/npx /usr/local/bin/npx
COPY --from=node /usr/local/bin/pnpm /usr/local/bin/pnpm
COPY --from=node /usr/local/bin/pnpx /usr/local/bin/pnpx
COPY --from=node /usr/local/lib/node_modules /usr/local/lib/node_modules

WORKDIR /app/src

RUN --mount=from=uv,source=/usr/local/bin/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-dev

# Note: the Docker build context is backend/. The site starter template lives at
# repo templates/site-starter/; mount it read-only at /app/templates/site-starter
# and set ATOMS_BACKEND_TEMPLATE_DIR (see backend/docker-compose.yml and README),
# or adapt the Ops build context/layout (issue #19).
COPY . .

# Trusted worker static plugin/guard assets: root-owned, read-only, outside
# session workspaces, and never writable by per-session uids. The planning guard
# is mandatory for every planning turn; report_progress/propose_plan are
# optional control tools with retry-without-patch fallback.
RUN chmod 0444 \
  /app/src/atoms_backend/worker/assets/report_progress/plugin.mjs \
  /app/src/atoms_backend/worker/assets/propose_plan/plugin.mjs \
  /app/src/atoms_backend/worker/assets/planning_guard/plugin.mjs \
  /app/src/atoms_backend/worker/assets/context_guard/plugin.mjs

RUN --mount=from=uv,source=/usr/local/bin/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev

# Public API entrypoint; the worker service overrides command with
# ["python", "-m", "atoms_backend.worker"].
CMD ["/usr/local/bin/python", "-m", "atoms_backend"]

# -----------------------------------
# STAGE 3: development build
# Includes dev dependencies
# -----------------------------------
FROM prod AS dev

RUN --mount=from=uv,source=/usr/local/bin/uv,target=/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --all-groups
