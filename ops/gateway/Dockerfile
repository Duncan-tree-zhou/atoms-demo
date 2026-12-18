# atoms-demo internal-gateway sidecar (owned by Atoms - Ops).
# Path-restricted internal proxy between backend API and worker:
#   worker  -> internal-gateway:8080/internal/*        -> backend:8000/internal/*
#   backend -> internal-gateway:8001/internal/worker/* -> worker:8001/internal/worker/*
# Everything else returns 404. Backend and worker share no network directly, so
# the untrusted worker cannot reach the backend's public unauthenticated /api/*.
# Build context: repository root (see ops/compose.yaml).

FROM caddy:2.10-alpine

COPY ops/gateway/Caddyfile /etc/caddy/Caddyfile

RUN chmod 644 /etc/caddy/Caddyfile \
 && (id caddy >/dev/null 2>&1 || (addgroup -g 10002 -S caddy && adduser -u 10002 -S -G caddy caddy)) \
 && mkdir -p /data /config \
 && chown -R caddy:caddy /data /config

USER caddy
