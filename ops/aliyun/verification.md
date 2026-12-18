# Verification

Part of the [Aliyun operations index](../../ALIYUN.md). Deployment steps: [Deployment](deployment.md). Failure handling: [Rollback and incidents](rollback.md). Routes and stack: [Runtime stack](runtime.md).

A deployment is not verified by `docker compose ps` alone. Run host commands through `workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c '<command>'`. After the new release is up, Ops must:

1. Check service status and logs (through Workbench):
   - `docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml ps` shows `proxy`, `backend`, `postgres`, `redis` running/healthy and `migrator` exited 0;
   - `docker compose ... logs --tail=100` contains no startup errors or crash loops.
2. Check the health endpoint on the public URL from outside:
   ```bash
   curl -fsS https://atoms.treezh.com/api/health
   # expect HTTP 200 and {"status":"ok"}
   ```
   Use the health/smoke endpoints the backend defines; never report a fabricated result.
3. Check the console and TLS edge:
   ```bash
   curl -sSI http://atoms.treezh.com/ | head -3            # 301/308 to https://
   curl -fsS https://atoms.treezh.com/ | head -5           # built console HTML
   openssl s_client -connect atoms.treezh.com:443 -servername atoms.treezh.com </dev/null 2>/dev/null | openssl x509 -noout -subject -issuer -dates
   ```
   Open the public demo in a browser and exercise the core flow end to end. Take a screenshot when UI changed. A healthy container with a broken page is a failed deploy.
4. Check published-site routing safely:
   ```bash
   # Unknown session id must not list directories or expose files.
   curl -sS -o /dev/null -w '%{http_code}\n' https://atoms.treezh.com/p/00000000-0000-4000-8000-000000000000/
   # Expect 404 (not 200 directory listing, not 502/500).
   # When a session has published, GET /p/<session-id>/ returns its index.html and assets.
   ```
5. Check WebSocket upgrade through the proxy (with no WS route on base main, the backend itself answers):
   ```bash
   curl -sS -i --max-time 10 \
     -H 'Connection: Upgrade' -H 'Upgrade: websocket' \
     -H 'Sec-WebSocket-Version: 13' -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' \
     https://atoms.treezh.com/api/sessions/00000000-0000-4000-8000-000000000000/ws | head -15
   ```
   Expect an HTTP response produced by the backend (e.g. 403/404 for a missing/unimplemented WS route), not a proxy-generated 502/400/connection failure.
6. Run a short API smoke test for the changed area with real HTTP requests. Record status codes and representative responses (redact secrets).
7. Confirm internal ports are private from outside the ECS (from the local machine, all must fail/time out):
   ```bash
   for p in 5432 6379 8000; do nc -zv -w 3 115.29.190.80 "$p"; done
   ```
   On the host, `ss -lntp` must show only the proxy's 80/443 among published app listeners.
8. Post evidence on each affected issue (and in Orca): deployed SHA, URL, timestamp, commands run, observed results, and any caveats. Set the issue to `ready-for-qa` for the PO's product acceptance; Ops does not close it.

If any required step fails, treat the deployment as failed and go to [Rollback and incidents](rollback.md).
