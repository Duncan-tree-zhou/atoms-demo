# atoms-demo console image: production build of frontend/ served as static
# files on the internal edge network (the public proxy routes /* here).
# Build context: repository root (see ops/compose.yaml).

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

FROM caddy:2.10-alpine

COPY ops/frontend/Caddyfile /etc/caddy/Caddyfile
COPY --from=console-build /app/dist /srv/console

# Non-root static server on an unprivileged internal port (no low-port cap needed).
RUN chmod 644 /etc/caddy/Caddyfile \
 && (id caddy >/dev/null 2>&1 || (addgroup -g 10002 -S caddy && adduser -u 10002 -S -G caddy caddy)) \
 && mkdir -p /data /config \
 && chown -R caddy:caddy /data /config /srv

USER caddy
