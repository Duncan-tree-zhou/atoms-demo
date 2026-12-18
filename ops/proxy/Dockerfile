# atoms-demo public edge image: Caddy 2 terminating TLS and routing /api,
# /p/<session-id>/, the console, and blocking /internal/*.
# Build context: repository root (see ops/compose.yaml).

FROM caddy:2.10-alpine

COPY ops/proxy/Caddyfile /etc/caddy/Caddyfile

# Run the proxy as a non-root user; Caddy gets only the low-port capability
# (setcap is already present in the official Caddy image).
RUN chmod 644 /etc/caddy/Caddyfile \
 && setcap cap_net_bind_service=+ep /usr/bin/caddy \
 && (id caddy >/dev/null 2>&1 || (addgroup -g 10002 -S caddy && adduser -u 10002 -S -G caddy caddy)) \
 && mkdir -p /data /config \
 && chown -R caddy:caddy /data /config

USER caddy
