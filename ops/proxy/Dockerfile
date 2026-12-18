# Builds the atoms-demo public edge image: the frontend console static build
# served by Caddy, which also proxies /api and published sites.
# Build context: repository root (see ops/compose.yaml).

# --- Frontend console production build ---
FROM node:26-trixie-slim AS console-build

WORKDIR /app
# Use the Alibaba npmmirror registry: faster and more reliable from the ECS.
ENV npm_config_registry=https://registry.npmmirror.com
RUN npm install --global pnpm@12.29.0
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm config set store-dir /tmp/pnpm-store
COPY frontend/ ./
RUN pnpm install --frozen-lockfile --ignore-scripts --registry=https://registry.npmmirror.com

# Production console configuration: same-origin API base, no MSW mocking.
ARG VITE_API_URL=/api
ENV VITE_API_URL=${VITE_API_URL}
ENV VITE_API_MOCKING=false
RUN pnpm build

# --- Caddy proxy + static console ---
FROM caddy:2.10-alpine

COPY ops/proxy/Caddyfile /etc/caddy/Caddyfile
COPY --from=console-build /app/dist /srv/console

# Run the proxy as a non-root user; Caddy gets only the low-port capability
# (setcap is already present in the official Caddy image).
RUN chmod 644 /etc/caddy/Caddyfile \
 && setcap cap_net_bind_service=+ep /usr/bin/caddy \
 && (id caddy >/dev/null 2>&1 || (addgroup -g 10002 -S caddy && adduser -u 10002 -S -G caddy caddy)) \
 && mkdir -p /data /config \
 && chown -R caddy:caddy /data /config /srv

USER caddy
