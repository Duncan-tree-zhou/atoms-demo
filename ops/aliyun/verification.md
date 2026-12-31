# Verification

Part of the [Aliyun operations index](../../ALIYUN.md). Deployment steps: [Deployment](deployment.md). Failure handling: [Rollback and incidents](rollback.md). Routes, isolation, and stack: [Runtime stack](runtime.md).

A deployment is not verified by `docker compose ps` alone. Run host commands through `workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c '<command>'`. After the new release is up, Ops must:

1. Check service status and logs (through Workbench):
   - `docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml ps` shows `proxy`, `frontend`, `internal-gateway`, `backend`, `worker`, `postgres`, `redis` running/healthy and `migrator` exited 0;
   - `docker compose ... logs --tail=100` contains no startup errors or crash loops.
   - **Log hygiene / secret scan** (required after any deploy touching gateway/proxy, any token rotation, and any incident): scan all service logs without printing values. Expect:
     - `internal-gateway` and `proxy` runtime logs contain no request-header dumps: no `"headers"` request object, no `X-Api-Key`/`Authorization`/`Cookie`/`Proxy-Authorization` header lines, and no reverse-proxy abort WARN lines carrying request headers. Caddy global logging is `level ERROR` plus a `request>headers delete` filter; upstream 5xx should still log an `ERROR` line (method/URI/status) without headers.
     - no secret value from `/opt/atoms-demo/.env` (`ATOMS_BACKEND_DEEPSEEK_API_KEY`, DB/Redis passwords, `ATOMS_BACKEND_INTERNAL_TOKEN`, `ATOMS_BACKEND_WORKER_TOKEN`) appears in any compose log; print only count/names (expect zero).
     - to exercise the abort path, cancel a streaming turn (or abort a `/internal/llm/*` request from the worker network), then re-scan logs and confirm no secret/header line appeared.
     - Docker `json-file` logs are bounded by compose (`max-size 10m`, `max-file 3`) and written `root:root` mode `0640`; never enable Caddy `log_credentials`.
2. Check the health endpoint on the canonical public URL from outside:
   ```bash
   curl -fsS https://aether.treezh.com/api/health
   # expect HTTP 200 and {"status":"ok"}
   ```
   Use the health/smoke endpoints the backend defines; never report a fabricated result.
3. Check the console, TLS edge, legacy-host redirect, and dual-address env:
   ```bash
   # Canonical host: HTTP 80 -> 301/308 to HTTPS; HTTPS serves the console/login.
   curl -sSI http://aether.treezh.com/ | head -3            # 301/308 to https://
   curl -fsS https://aether.treezh.com/ | head -5           # built console HTML
   curl -fsS https://aether.treezh.com/login | head -5      # built console HTML (login route)
   openssl s_client -connect aether.treezh.com:443 -servername aether.treezh.com </dev/null 2>/dev/null | openssl x509 -noout -subject -issuer -dates

   # Legacy host (#88): every atoms.treezh.com path returns 308 to aether with
   # exact path+query preserved (redirect runs before API/published/console/404).
   for p in '/' '/login' '/api/health' '/p/00000000-0000-4000-8000-000000000000/?x=1' '/internal'; do
     curl -sS -o /dev/null -D - "https://atoms.treezh.com$p" | grep -Ei '^(HTTP/|location:)'
   done
   # expect HTTP/2 308 (or HTTP/1.1 308) and Location: https://aether.treezh.com<same path?query> for each.
   curl -sS -o /dev/null -D - -X POST \
     'https://atoms.treezh.com/api/public/sessions/<id>/data/submissions?q=1' | grep -Ei '^(HTTP/|location:)'
   # expect 308 and Location: https://aether.treezh.com/api/public/sessions/<id>/data/submissions?q=1
   # (308 preserves the POST method; do not follow with a GET-only client expectation).

   # Dual-address env remains in place (print names/values only, no secrets):
   # ATOMS_DOMAIN="aether.treezh.com, atoms.treezh.com" and
   # ATOMS_BACKEND_PUBLIC_ORIGIN=https://aether.treezh.com in /opt/atoms-demo/.env;
   # the proxy container receives ATOMS_DOMAIN and serves ACME for both hosts.
   docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml config | grep -E '^( +)?(ATOMS_DOMAIN|ATOMS_BACKEND_PUBLIC_ORIGIN):'
   ```
   Open the public demo at `https://aether.treezh.com` in a browser and exercise the core flow end to end. Take a screenshot when UI changed. A healthy container with a broken page is a failed deploy.
4. Check the internal trust boundary is not public:
   ```bash
   for p in /internal /internal/llm/v1/models /internal/worker/health; do
     curl -sS -o /dev/null -w "$p -> %{http_code}\n" "https://aether.treezh.com$p"
   done
   # expect 404 for every /internal* path on aether (never 200/401/502 from backend/worker).
   # On the legacy host, /internal* is matched by the host redirect first and returns 308 to aether.
   ```
5. Check published-site routing safely (plain static files, no listing, no SPA fallback):
   ```bash
   # Unknown session id must not list directories or expose files.
   curl -sS -o /dev/null -w '%{http_code}\n' https://aether.treezh.com/p/00000000-0000-4000-8000-000000000000/
   # Expect 404 (not 200 directory listing, not 502/500).
   # For a published session: /p/<session-id>/ serves its index.html and assets;
   # a missing subpath under it returns 404 (no history fallback to index.html).
   curl -sS -o /dev/null -w '%{http_code}\n' https://aether.treezh.com/p/<session-id>/does-not-exist
   # Expect 404.
   ```
6. Check WebSocket upgrade through the proxy:
   ```bash
   curl -sS -i --max-time 10 \
     -H 'Connection: Upgrade' -H 'Upgrade: websocket' \
     -H 'Sec-WebSocket-Version: 13' -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' \
     https://aether.treezh.com/api/sessions/00000000-0000-4000-8000-000000000000/ws | head -15
   ```
   With multi-account RBAC (`AuthMiddleware` outermost), an unauthenticated WebSocket upgrade returns the backend's HTTP `401 not_authenticated` JSON denial before upgrade (not a proxy 502/400/connection failure); an authenticated upgrade targeting an unknown or non-owned session returns HTTP `404 session_not_found`.
7. Run a short API smoke test for the changed area with real HTTP requests. Record status codes and representative responses (redact secrets).
8. Confirm internal ports are private from outside the ECS (from the local machine, all must fail/time out):
   ```bash
   for p in 5432 6379 8000 8001; do nc -zv -w 3 115.29.190.80 "$p"; done
   ```
   On the host, `ss -lntp` must show only the proxy's 80/443 among published app listeners.
9. Verify the worker trust boundary (required for the core-flow deploy; run after services are up):
   - **Mounts**: the worker sees only `data/workspaces` and `data/staging`; `.env`, `published/`, and release dirs are absent:
     ```bash
     docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml run --rm --no-deps --entrypoint sh worker -c \
       'test ! -e /opt/atoms-demo/.env && test ! -e /opt/atoms-demo/data/published && ls -la /opt/atoms-demo/data'
     ```
   - **Env names only** (never print values): `docker compose ... exec worker sh -c 'env | cut -d= -f1 | sort'` must NOT contain `ATOMS_BACKEND_DEEPSEEK_API_KEY`, any `ATOMS_BACKEND_DB_*` / `ATOMS_BACKEND_REDIS_*` / `ATOMS_BACKEND_AUTH_*` / `ATOMS_OSS_*` / `ATOMS_MEDIA_*` credential or user/auth secret, or published paths; it contains `ATOMS_BACKEND_INTERNAL_API_BASE_URL=http://internal-gateway:8080` (value check via compose config) and the internal/worker tokens.
   - **Capabilities/user**: `docker compose ... config` / `docker inspect` shows worker `User=0:0`, `CapDrop=ALL`, `CapAdd=[SETUID SETGID CHOWN KILL]`, `no-new-privileges`; backend has `DAC_OVERRIDE,FOWNER,CHOWN`; no service publishes 5432/6379/8000/8001.
   - **Networks**: worker is attached only to `worker-control` (internal-gateway only) and `worker-egress` (no `backend-data`, no `edge`, no `gateway-backend`); backend is on `edge`, `backend-data`, `gateway-backend`; internal-gateway is on `worker-control` + `gateway-backend`; PostgreSQL/Redis are reachable only from backend.
   - **Worker cannot reach backend public `/api/*`**: from the worker service (`docker compose ... run --rm --no-deps --entrypoint python worker -c ...`), direct `http://backend:8000/api/sessions` must fail (DNS/route, not connected), `http://internal-gateway:8080/api/sessions` must return 404, and `http://internal-gateway:8080/internal/llm/v1/models` without the worker token must return 401 (proving only `/internal/*` is forwarded and the gateway still requires the token). From the backend container, `http://worker:8001/...` must fail directly and `http://internal-gateway:8001/internal/worker/health` with the internal token must return 200.
   - **Per-session confinement** (after sessions exist, #16): confirm a session workspace is owned by a uid in 200000–599999 with mode `0700`, `data/staging` is `0700 root` and not writable by that session uid, and a process running as one session uid cannot read another session's workspace or `/opt/atoms-demo/data/staging`, cannot write `staging/`, and has no `/opt/atoms-demo/data/published` or `.env` path. E.g. for two session ids A/B:
     ```bash
     # inspect owners/modes without printing file content
     stat -c '%u %a %n' /opt/atoms-demo/data/workspaces/A /opt/atoms-demo/data/workspaces/B /opt/atoms-demo/data/staging
     # run a shell as session A's uid inside the worker container:
     docker compose --env-file /opt/atoms-demo/.env -f ops/compose.yaml run --rm --no-deps \
       --user "$(stat -c %u /opt/atoms-demo/data/workspaces/A):$(stat -c %u /opt/atoms-demo/data/workspaces/A)" \
       --entrypoint sh worker -c \
       'cat /opt/atoms-demo/.env 2>&1 | head -1; ls /opt/atoms-demo/data/workspaces/B 2>&1 | head -1; touch /opt/atoms-demo/data/staging/x 2>&1'
     # expect: .env not found; B permission denied; staging permission denied.
     ```
   - **Internal gateway**: unauthenticated `curl` on the private network to `http://backend:8000/internal/llm/v1/models` returns 401; with the current worker token from `/opt/atoms-demo/.env` (never echo it) `http://internal-gateway:8080/internal/llm/v1/models` returns 200 model metadata; public `/internal/*` is 404. After rotating `ATOMS_BACKEND_WORKER_TOKEN`, verify the new token returns 200, while unauthenticated and the previous token return 401, and the log secret scan stays at zero.
10. Verify the public website-data + real-IP/trusted-proxy contract (#60/#62/#63) when that batch is deployed:
   - **Proxy/peer config**: `docker network inspect atoms-demo_api-proxy` shows internal subnet `172.30.0.0/24`, proxy `172.30.0.2`, backend `172.30.0.3`; `docker compose config` / `docker inspect` confirm backend `ATOMS_BACKEND_TRUSTED_PROXY_CIDRS=172.30.0.2/32`; existing `atoms-demo_edge` is unchanged. Caddy `/api/*` has `header_up X-Real-IP {remote_host}`, `header_up X-Forwarded-For {remote_host}`, `header_up -Forwarded`, and the pinned upstream `172.30.0.3:8000`.
   - **Spoof resistance / real visitor IP**: send a public `POST /api/public/sessions/<id>/data/submissions` through `https://aether.treezh.com` with fake headers (`X-Real-IP: 203.0.113.9`, `X-Forwarded-For: 203.0.113.9`, `Forwarded: for=203.0.113.9`) and valid JSON; expect `201` and `Cache-Control: no-store`. On the server only, inspect Redis limiter keys (e.g. `--scan --pattern 'ratelimit:data:<id>:*'`; never print submitted values/PII) and confirm the key uses the real visitor IP — not Caddy's `172.30.0.2` and not the spoofed `203.0.113.9`. In a controlled temp container on an untrusted network, a direct request to `backend:8000` with a spoofed `X-Real-IP` must be keyed on its direct peer IP (ignored header), not the spoofed value.
   - **Rate limit / size / validation**: from the same visitor IP and session, the 61st POST in the same minute returns `429 rate_limited` with `Retry-After` (seconds) and writes no extra JSONL line; a body >16 KiB returns `413 payload_too_large` (or the global body-size `413`); invalid JSON/duplicate keys/NaN/wrong content-type returns `400 invalid_request`; missing/unknown/deleting session returns `404 session_not_found`. `503 service_unavailable` fail-closed when the Redis limiter store is unavailable is verified in local/tests or an owner-approved controlled maintenance check (do not stop Redis casually; restore and re-verify immediately if done live).
   - **Storage isolation/ownership**: after a `201`, `stat -c '%a %U:%G %n' /opt/atoms-demo/data/session-storage/<id> /opt/atoms-demo/data/session-storage/<id>/<collection>.jsonl` shows `700 root:root` dir and `600 root:root` file (JSONL envelope line appended with `data` intact). The worker has no `session-storage` mount and a session-uid process cannot see it; the proxy mounts only `published/`; `published/<id>/` contains no storage and `GET /p/<id>/<collection>.jsonl` is `404`; publishing/rebuilding preserves storage. `GET /api/sessions/<id>/data` returns the record(s) newest-first with `Cache-Control: no-store`.
   - **Cleanup**: staged session deletion `clean_files` removes `data/session-storage/<id>/`; POST returns `404` during `deleting`/`delete_ready`/`delete_failed`/after final `DELETE`; after final `DELETE`, `GET /api/sessions/<id>/data` is `404`. Verify no leftover folder in `data/session-storage/`.
   - **Helper + Data tab**: a generated site with a form publishes and uses the trusted helper's root-relative `/api/public/sessions/<id>/data/<collection>` from the published page (no read API URL embedded, no localStorage-only/custom backend); submit once in a real browser (expect `201`), open the console Data tab and see the record; no PII/data values in logs, errors, messages, WS frames, or URLs.
   - **No PII/secret logs**: scan all service logs for the submitted test values and for request-header/body dumps (none expected); re-run the secret/header scan above (zero).
11. Post evidence on each affected issue (and in Orca): deployed SHA, URL, timestamp, commands run, observed results, and any caveats. Set the issue to `ready-for-qa` for the PO's product acceptance; Ops does not close it.

## Worker workspace-write sandbox (#31)

Required after any deploy whose worker image carries the #31 change, and when checking a candidate image before deployment. If any check fails, treat the deployment as failed and go to [Rollback and incidents](rollback.md).

- **Launcher present in the released image** (read-only temp container; never modifies live data):
  ```bash
  DEPLOY_SHA=<deployed-sha>
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
    "docker run --rm --network none --entrypoint sh atoms-demo-backend:$DEPLOY_SHA -c \
      'ls -l /snapshot/node/node_modules/@deepseek-ai/node-addon-system-linux-x64/bin/landlock-run && \
       sha256sum /snapshot/node/node_modules/@deepseek-ai/node-addon-system-linux-x64/bin/landlock-run'"
  ```
  Expect mode `-r-xr-xr-x` (`0555`) and sha256 `a752bc72f111fcc573c3e61fb90fa544541dac0ca498d2e279e1630d7c659b31`.
- **Isolated container smoke** (`ops/backend/smoke_worker_sandbox.py` from the release tree; needs outbound npmmirror only for the one-time starter lockfile prewarm, like `worker-egress`; uses a loopback mock Messages server and no real API key):
  Run the equivalent of the tested #31 smoke from the deployed host. It creates fresh temp `workspaces`/`staging` mounts and a temp bridge network, uses the exact worker security profile (`cap_drop ALL`, `cap_add SETUID SETGID CHOWN KILL`, `no-new-privileges:true`, default seccomp, `--user 0:0`, no `.env`/`published`/`session-storage` mounts), and removes its temp network/files afterwards:
  The script is already copied into the image at `/app/ops/backend/smoke_worker_sandbox.py`, so the same command works both for a pre-deploy candidate image tag and after deployment without mounting a host release path.
  ```bash
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" --timeout 420 -c \
    "set -e; TMP=\$(mktemp -d /tmp/atoms31-smoke-XXXXXX); NET=atoms31-smoke-\$(date +%s); \
     mkdir -p \"\$TMP/workspaces\" \"\$TMP/staging\"; docker network create \"\$NET\" >/dev/null; \
     docker run --rm --name atoms31-smoke-run --network \"\$NET\" \
       --cap-drop ALL --cap-add SETUID --cap-add SETGID --cap-add CHOWN --cap-add KILL \
       --security-opt no-new-privileges:true --user 0:0 \
       -v \"\$TMP/workspaces:/opt/atoms-demo/data/workspaces\" \
       -v \"\$TMP/staging:/opt/atoms-demo/data/staging\" \
       --entrypoint python3 atoms-demo-backend:$DEPLOY_SHA /app/ops/backend/smoke_worker_sandbox.py; rc=\$?; \
     docker network rm \"\$NET\" >/dev/null || true; rm -rf \"\$TMP\"; exit \$rc"
  ```
  Expect `SMOKE_ALL_PASS` with all of the following:
  - `CapEff=0xe1 Seccomp=2 NoNewPrivs=1`; `userns unshare -Ur rc=1` (EPERM; bwrap cannot confine under this profile); `postgres`/`redis`/`backend`/`internal-gateway` names unresolved.
  - Execution turn's `bash` result: session uid `262698`, real `pnpm install --frozen-lockfile --offline ...; pnpm build`, `BUILD_OK`, `landlock-run: partial enforcement (older Landlock ABI)` in stderr, and artifact verified as `262698 600 dist/index.html` containing `<div id="root">`.
  - Isolation markers: `ENV_READ=DENIED`, `PUBLISHED_ACCESS=DENIED`, `STORAGE_ACCESS=DENIED`, `OTHER_READ=DENIED`, `OTHER_WRITE=DENIED`, `STAGING_WRITE=DENIED`, `SECRET_READ=DENIED`, `OUTSIDE_WRITE=DENIED`, `TMP_WRITE=ALLOWED`, plus `Permission denied` in the tool result. Outside workspace write is attempted in a root-owned `1777` `/var/tmp` directory (DAC would allow it; Landlock denies it).
  - Escalation call: `sandbox escalation to "danger-full-access" requires approval, but no approval channel is available` (`is_error: true`) and no escalated file exists (fail-closed; approval remains disabled).
  - Planning turn: `Tool "bash" is not allowed in planning mode...`, `PLANNING_WORKSPACE_UNTOUCHED`, `PLANNING_HOME_READY` (#57 guard active; no write/bash).
- **Live worker security profile must remain exact** (no caps/mounts/networks changes from this PR):
  ```bash
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
    "docker inspect atoms-demo-worker-1 --format '{{.Config.User}} | {{.Config.Image}} | {{.HostConfig.CapDrop}} | {{.HostConfig.CapAdd}} | {{.HostConfig.SecurityOpt}}'"
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
    "docker inspect atoms-demo-worker-1 --format '{{range .Mounts}}{{.Destination}} {{end}}'"
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
    'docker inspect atoms-demo-worker-1 --format "{{range \$k, \$v := .NetworkSettings.Networks}}{{\$k}} {{end}}"'
  ```
  Expect `0:0 | atoms-demo-backend:<sha> | [ALL] | [SETUID SETGID CHOWN KILL] | [no-new-privileges:true]`; mounts only `/opt/atoms-demo/data/workspaces` and `/opt/atoms-demo/data/staging`; networks only `atoms-demo_worker-control` and `atoms-demo_worker-egress`. `ops/compose.yaml` is unchanged by #31; no `.env`, `published/`, or `session-storage/` path is mounted.
- **Real-run check**: run one real execution turn asking for a harmless workspace command (e.g. `id -u` and a starter `pnpm build`) and one real planning turn. Confirm execution `bash` results succeed with no `no sandbox backend is usable` / `SANDBOX_UNAVAILABLE` error, planning still blocks write/bash, and the trust-boundary checks in steps 9-10 above remain green.

## Media assets infrastructure (#183)

Required when deploying the media assets batch (see [Media assets (Aliyun OSS + CDN)](media-oss-cdn.md) for OSS/CDN checks):

- **Pinned static `ffmpeg` and `ffprobe` in released backend image**:
  ```bash
  DEPLOY_SHA=<deployed-sha>
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
    "docker run --rm --network none --entrypoint sh atoms-demo-backend:$DEPLOY_SHA -c \
      'ls -l /usr/local/bin/ffmpeg /usr/local/bin/ffprobe && \
       sha256sum /usr/local/bin/ffmpeg /usr/local/bin/ffprobe && \
       /usr/local/bin/ffmpeg -version | head -n 1 && \
       /usr/local/bin/ffprobe -version | head -n 1'"
  ```
  Expect mode `-r-xr-xr-x` (`0555`) and exact SHA-256:
  - `/usr/local/bin/ffmpeg`: `e7e7fb30477f717e6f55f9180a70386c62677ef8a4d4d1a5d948f4098aa3eb99`
  - `/usr/local/bin/ffprobe`: `4f231a1960d83e403d08f7971e271707bec278a9ae18e21b8b5b03186668450d`
- **Media mount & credential isolation**:
  - `worker` mounts ONLY `/opt/atoms-demo/data/workspaces` and `/opt/atoms-demo/data/staging` (no `media-blobs`, `media-uploads`, or `published-media`), and its env names contain ZERO `ATOMS_OSS_*`, `ATOMS_MEDIA_*`, or `ATOMS_PUBLISHED_MEDIA_DIR`.
  - `proxy` mounts ONLY `published` (`/srv/published:ro`) and `published-media` (`/srv/media:ro`) read-only (no `media-blobs` or `media-uploads`), and contains ZERO `ATOMS_OSS_*` env vars.
  - Host modes: `media-blobs` `700 root:root`, `media-uploads` `700 root:root`, `published-media` `755 root:root`.
- **Caddy `/m/*` route (LocalFS parity/fallback)**:
  - `GET https://aether.treezh.com/m`, `/m/`, `/m/<public_token>`, `/m/<public_token>/`, and `/m/<public_token>/agent_preview.jpg` all return `404` directly (no 301 redirect, no directory listing, no immutable `Cache-Control`).
  - `GET` / `Range: bytes=0-65535` on a published `/m/<public_token>/<variant>.<ext>` returns `200`/`206`, `Accept-Ranges: bytes`, exact `Content-Length`, `Cache-Control: public, max-age=31536000, immutable`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; sandbox`, `Referrer-Policy: no-referrer-when-downgrade`, and NO `Content-Encoding`.
  - `GET https://aether.treezh.com/m/does-not-exist-0123456789/web.webp` returns `404` without `Cache-Control: ... immutable`.

## Multi-account RBAC & production hardening (#201)

Required after deploying Phase 1 Multi-Account RBAC (Backend #199 + Frontend #200 + Ops #201) and bootstrapping `duncan` (`admin`) and `tester` (`user`). Never print passwords, PBKDF2 hashes, or `atoms_session` cookies in terminal output, logs, or issue comments; keep temporary cookie jars mode `0600` and remove them immediately after verification.

### 1. Runtime hardening & worker zero-secrets isolation

- Confirm `backend` runs with exact `ATOMS_BACKEND_ENVIRONMENT=production` (not `prod`), and `worker` has ZERO user/auth, DB, Redis, OSS, or DeepSeek secrets:
  ```bash
  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
    "docker inspect atoms-demo-backend-1 --format '{{range .Config.Env}}{{println .}}{{end}}' | grep '^ATOMS_BACKEND_ENVIRONMENT='"
  # Expect: ATOMS_BACKEND_ENVIRONMENT=production

  workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c \
    "docker compose --env-file /opt/atoms-demo/.env -f /opt/atoms-demo/current/ops/compose.yaml exec -T worker sh -c 'env | cut -d= -f1 | sort'"
  # Expect ZERO ATOMS_BACKEND_DB_*, ATOMS_BACKEND_REDIS_*, ATOMS_BACKEND_DEEPSEEK_API_KEY,
  # ATOMS_BACKEND_AUTH_*, ATOMS_OSS_*, ATOMS_MEDIA_*, or user password vars.
  ```
- Confirm `GET https://aether.treezh.com/api/health` returns `200 {"status":"ok"}` unauthenticated, and `/internal`, `/internal/llm/v1/models`, `/internal/worker/health` all return `404` at the proxy.

### 2. Removed scaffold routes & disabled production OpenAPI/docs (`404`)

Because `AuthMiddleware` runs outermost on `/api/*`, verify BOTH unauthenticated fail-closed behavior (`401 not_authenticated`) AND authenticated route absence (**`404 not_found`**) for every removed scaffold and disabled docs/OpenAPI endpoint:

```bash
# Unauthenticated: expect 401 not_authenticated for every path below
for p in /api/redis/ /api/dummy/ /api/echo/ /api/docs /api/redoc /api/openapi.json; do
  curl -sS -o /dev/null -w "unauth $p -> %{http_code}\n" "https://aether.treezh.com$p"
done

# Authenticated (using a mode-0600 cookie jar from tester or duncan): expect 404 not_found for every path below
for p in /api/redis/ /api/dummy/ /api/echo/ /api/docs /api/redoc /api/openapi.json; do
  curl -sS -b "$COOKIE_JAR" -w "\nauth $p -> %{http_code}\n" "https://aether.treezh.com$p"
done
# Also confirm POST /api/echo/ and PUT /api/redis/ /api/dummy/ return 404 when authenticated.
```

### 3. Standard user (`tester`, `role: "user"`) checks

- **Browser login & UI separation:**
  - Sign in as `tester` at `https://aether.treezh.com/login` → lands on **`/`** (Builder workspace). Signing in via `/admin/login` or `/login?next=/admin` also downgrades safely to `/`.
  - Confirm **zero** Admin Console link, button, or menu entry appears anywhere in the UI.
  - Navigate directly to `https://aether.treezh.com/admin` → renders the accessible **403 Unauthorized** screen ("Admin access required") with a **"Back to workspace"** (`/`) link, firing **zero** `/api/admin/*` or `/api/usage/*` network requests and flashing no admin data.
  - Confirm `GET /api/sessions` shows only `tester`'s own retained sessions (including the backfilled pre-RBAC sessions) and `tester`'s session quota (`limit`), never `duncan`'s sessions.
- **API RBAC (`403 forbidden`) & cross-tenant anti-enumeration (`404 session_not_found`):**
  - Confirm `Set-Cookie` on `POST /api/auth/login` includes `HttpOnly; SameSite=Lax; Secure` and `GET /api/auth/me` returns `200 {"user":{"id":"...","username":"tester","role":"user"}}` with `Cache-Control: no-store`.
  - Using `tester`'s cookie jar, every admin endpoint returns **`403`** (`{"error":{"code":"forbidden","message":"Admin access required."}}` + `Cache-Control: no-store`):
    ```bash
    for p in /api/admin/overview /api/admin/users /api/admin/sessions /api/admin/usage/sessions /api/usage/sessions; do
      curl -sS -b "$TESTER_JAR" -w "\n$p -> %{http_code}\n" "https://aether.treezh.com$p"
    done
    ```
  - Create one session owned by `duncan` (`<DUNCAN_SESSION_ID>`). With `tester`'s cookie jar, verify strict anti-enumeration (**`404 session_not_found`**, NEVER `403`):
    ```bash
    for p in "/api/sessions/$DUNCAN_SESSION_ID" \
             "/api/sessions/$DUNCAN_SESSION_ID/messages" \
             "/api/sessions/$DUNCAN_SESSION_ID/data"; do
      curl -sS -b "$TESTER_JAR" -w "\n$p -> %{http_code}\n" "https://aether.treezh.com$p"
    done
    # Expect HTTP 404 with {"error":{"code":"session_not_found",...}} for each.
    # Also verify WS upgrade to /api/sessions/$DUNCAN_SESSION_ID/ws with tester's cookie returns 404 session_not_found.
    ```

### 4. Admin (`duncan`, `role: "admin"`) checks & disposable-user disable-offline test

- **Browser login & Admin Console tabs:**
  - Sign in as `duncan` at `https://aether.treezh.com/login` (or `/admin/login`) → lands on **`/admin`**.
  - **Overview & Usage tab:** confirms `GET /api/admin/overview` (users, sessions, runtime turns/publish, aggregate usage, ECS host free disk % + media stats) and `GET /api/admin/usage/sessions` (or `/api/usage/sessions`) render with the **Owner** (`owner_username`) column, provider breakdown (`deepseek`), and read-only `100,000,000` per-session token cap (no edit controls).
  - **All Sessions tab & read-only inspector:** confirms `GET /api/admin/sessions` lists both `tester` and `duncan` sessions with owner/status/search/sort filters; open **Inspect** on a `tester` session and verify read-only **Chat** (`GET /api/admin/sessions/{id}/messages` + `.md` download via `/transcript.md`) and read-only **Data** (`GET /api/admin/sessions/{id}/data`, `/stats`, CSV export via `/data/export.csv`) with zero chat composer or edit/publish controls.
  - **Users tab & self-disable guardrail:** confirms `GET /api/admin/users` lists `duncan` (`admin`) and `tester` (`user`) with role, status, `session_count / max_retained_sessions`, tokens, and `last_login_at`. Confirm the Disable action on `duncan`'s own row is disabled (and direct `PATCH /api/admin/users/<duncan-id>` with `{"is_active":false}` returns `409 cannot_disable_self`).
  - **Disable-offline test on a disposable test user** (do NOT disable `duncan` or disrupt `tester`'s live demo sites):
    1. Provision a disposable user (e.g. `rbac-smoke-user`, `--role user --max-retained-sessions 2 --active`) using the zero-secret `bootstrap_ecs_user` procedure in [Deployment](deployment.md#2-zero-secret-workbench-bootstrap-for-duncan-admin-and-tester-user).
    2. Sign in as `rbac-smoke-user` in a separate browser context/cookie jar, create a minimal session, open its WebSocket, and publish it (verify `/p/<smoke-id>/` returns `200` and `POST /api/public/sessions/<smoke-id>/data/submissions` returns `201`).
    3. As `duncan` in `/admin` → **Users**, disable `rbac-smoke-user` (`PATCH /api/admin/users/<smoke-user-id>` `{"is_active":false}`): expect `200` with `user.is_active: false`, `offline_enforcement.sites_taken_offline >= 1`, and `offline_enforcement.failed_session_ids: []`.
    4. Verify immediate revocation & offline enforcement:
       - `rbac-smoke-user`'s active WebSocket disconnects immediately (`Close 1008`);
       - `GET /api/auth/me` with `rbac-smoke-user`'s cookie returns `401 not_authenticated`;
       - `POST /api/auth/login` as `rbac-smoke-user` returns `401 invalid_credentials` (identical error envelope to wrong password);
       - `GET /p/<smoke-id>/` (plus any custom `/p/<alias>/` and published `/m/<token>/...`) and `POST /api/public/sessions/<smoke-id>/data/submissions` immediately return **`404`**;
       - `rbac-smoke-user`'s draft workspace and DB rows remain intact until deleted.
    5. Clean up the disposable session using Admin Console **Force Delete** (`POST /api/admin/sessions/<smoke-id>/delete` → confirm `DELETE /api/admin/sessions/<smoke-id>` once `delete_ready`), and leave `rbac-smoke-user` disabled (`is_active: false`).
  - **Switch to Builder (`/`):** click **"Switch to Builder"** in the `/admin` header → navigates to `/`, displays only `duncan`'s own personal sessions (not `tester`'s), and shows the **"Admin console"** link/toggle to return to `/admin`.

### 5. Pre-RBAC session fail-closed & zero-secret hygiene check

- Confirm zero leftover bootstrap temp files exist on host (`ls -ld /run/atoms-bootstrap.*` → not found).
- Re-run the container log hygiene scan (step 1 above) and confirm zero passwords, zero PBKDF2 hashes (`pbkdf2_sha256$`), zero `atoms_session=` cookie values, and zero `.env` secrets appear in any service log.

If any required step fails, treat the deployment as failed and go to [Rollback and incidents](rollback.md). For a rollback of the #88 legacy-host redirect, restore the previous release/Caddyfile as described in [Deployment](deployment.md#public-host-and-legacy-redirect-88); keep the `atoms.treezh.com` DNS record, and after the revert expect `https://atoms.treezh.com/api/health` to serve `200` directly again (dual-serve) while `https://aether.treezh.com` keeps working.
