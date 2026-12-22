# Architecture Baseline

Status: baseline for `atoms-demo`, owned by the Product Owner and updated through reviewed PRs. Product scope lives in owner-approved GitHub issues; this file fixes the technical baseline and repository conventions. Updated 2026-12-18 (issue #13) for the core Atoms website flow.

## Product context

`atoms-demo` is a narrow, single-machine demo of an Atoms-style AI app builder: a React console talks to a Python service and uses DeepSeek as the model provider. Favor a reliable core flow over breadth.

**Core flow (owner-approved 2026-12-18):**

1. A user opens the React console and creates a session. There are no accounts; a session UUIDv4 is the unguessable capability token.
2. Each session owns an isolated working directory on the server. The user chats with the Atoms agent; the agent uses DeepSeek Harness to build a Vite + React website inside that session's `app/` directory and records requirements in `requirements.md`.
3. At most 3 generation turns run concurrently across the deployment; the number of sessions is unlimited (extra turns wait in `queued`).
4. The user presses **Publish** (manual button). The backend builds the site, snapshots it into `published/<session-id>/`, and it becomes public at `https://atoms.treezh.com/p/<session-id>/`. Editing never changes the published page until the next manual publish.

## Stack

| Layer | Baseline |
|---|---|
| Frontend console | React + TypeScript + Vite + Tailwind CSS + shadcn/ui. Node.js 26.x + pnpm 12.x, pinned in repo configuration. |
| Generated site template | `templates/site-starter/`: Vite + React (JSX) minimal starter with Vite `base: './'` so built assets resolve under the published subpath. Node.js 26.x + pnpm 12.x; `pnpm install --frozen-lockfile && pnpm build` outputs `dist/`. |
| Backend API | Python 3.12.x, FastAPI, Pydantic v2, SQLAlchemy 2.0 + Alembic. Use `uv` for dependency and lockfile management. Owns the PostgreSQL/Redis credentials, server `.env`, `published/` and staging dirs, serves the public REST API, the chat WebSocket, the manual publish endpoint, and the internal model gateway. It never executes agent tool code. |
| Generation worker | Separate Compose service (`worker`) running DeepSeek Harness Python SDK (`deepseek-harness-sdk`; launches `dsh --profile sdk` over stdio JSON-RPC) and the Node 26/pnpm 12 build toolchain. Runs one turn per session on demand with `cwd` = that session's workspace, permission preset `workspace-write`, per-session Harness home inside the session workspace. Max 3 concurrent generation turns (per-session lock + global queue). No Celery/Arq/LangGraph for the demo. |
| Data | PostgreSQL 16 (sessions, messages, publish metadata) and Redis 7 as containers on the same ECS, reachable only by the backend API on a private Compose network. Persistent runtime data lives in `/opt/atoms-demo/data/`, outside release directories. |
| Model gateway | DeepSeek's OpenAI-compatible API at `https://api.deepseek.com`, called only by the backend API. Model IDs configurable (`deepseek-v4-flash` cheap default for site generation; a stronger model for complex edits if needed), verified against DeepSeek docs before pinning. |
| Runtime | One Alibaba Cloud ECS: 4 vCPU / 8 GiB, Alibaba Cloud Linux 4 LTS, x86_64. Docker (Moby) + Docker Compose services: reverse proxy, frontend console (static), backend API, worker, PostgreSQL, Redis. No Kubernetes, managed database, or HA for the demo. |
| Public edge | One public origin on the owner's ICP-filed domain `atoms.treezh.com`; HTTPS on 443; redirect 80 to 443. Reverse proxy routes `/api` (including WebSocket upgrade) to the backend API, `/p/<session-id>/` to `data/published/<session-id>/`, and other paths to the console. `/internal/*` is never routed publicly. Only ports 80/443 (plus ICMP) are public; SSH 22 is closed (Workbench). |

- The browser never holds the DeepSeek API key. The real key lives only in the server-side `/opt/atoms-demo/.env` (mode 600), loaded into the **backend API** environment. The worker never receives `/opt/atoms-demo/.env` or the real key; it reaches the model only through the backend API's internal OpenAI-compatible gateway (see Isolation).
- Use stable prompt prefixes where possible so DeepSeek context caching is effective. Choose thinking/reasoning settings per task: cheap and fast by default, thinking enabled for complex code work.
- Use `/api` as the default API prefix under the single public origin. Splitting frontend and API onto separate domains is an owner/PO decision and must update this document.
- Auth: none for the demo (no login/registration endpoints). Session UUIDs are capability tokens; the console and API are same-origin.
- Every new dependency or major infrastructure choice requires a PO-approved issue. Do not introduce a queue, vector database, or extra service speculatively.

## Repository layout

```text
frontend/             React + Vite console application
backend/              FastAPI service, worker entrypoint/runtime, and tests
templates/site-starter/  Vite + React starter copied into every new session's app/
ops/                  Docker Compose, reverse proxy, deployment scripts, and aliyun/ modules
docs/                 Bot team workflow, architecture, API contract
souls/                Backup copies of the live Orca bot SOULs
scripts/              Small repository maintenance scripts
.github/              Issue and PR templates
ALIYUN.md             Aliyun operations index and key rules
```

- `ops/compose.yaml` is the service definition and `ops/.env.example` documents required environment variable names. The real `.env` lives only on the server.
- The deployment directory on the ECS is `/opt/atoms-demo`, with runtime secrets in `/opt/atoms-demo/.env` (mode 600) and persistent data outside release directories. Ops owns the exact layout and must document it in `ops/`.
- Only the reverse proxy publishes 80/443. PostgreSQL, Redis, the backend API, and the worker remain on internal Compose networks; never publish 5432, 6379, 8000, or any worker/internal port.
- Production serves a built frontend through the reverse proxy, not a Vite dev server.

## Session workspace and publication layout

Persistent runtime data lives in `/opt/atoms-demo/data/` (outside `releases/` and `current`):

```text
/opt/atoms-demo/data/
  workspaces/<session-id>/        # the session's isolated directory (agent cwd)
    .dsh-home/                    # per-session DeepSeek Harness home: profiles, session logs, settings
    requirements.md               # user requirements, updated during chat
    publish.json                  # publish metadata (initial nulls; updated on successful publish)
    app/                          # Vite + React project copied from templates/site-starter at session creation
    logs/                         # generation / build / publish logs
  staging/<session-id>/           # worker-produced dist snapshot for the API to publish (supervisor-owned; not agent-writable)
  published/<session-id>/         # last published static build (dist/ snapshot), served at /p/<session-id>/
```

- Session ids are server-generated UUIDv4 values. Workspace, staging, and published paths are derived only from the validated id, never from client-supplied paths.
- **Creation (backend API, trusted):** `POST /api/sessions` creates `workspaces/<id>/` with `requirements.md`, initial `publish.json`, `logs/`, and `app/` copied from `templates/site-starter/`. `.dsh-home/` is initialized per session when the first turn starts.
- **Turns (worker):** the worker chowns the session workspace to a dedicated per-session unprivileged uid (mode 0700) and runs the Harness/agent and tool processes as that uid with `cwd = workspaces/<id>/` and `DSH_HOME = workspaces/<id>/.dsh-home/`. `app/` is the working copy; `requirements.md` is updated during chat.
- **Publish (manual):** the backend API sets `publishing` and calls the worker over the internal network to run `pnpm install --frozen-lockfile && pnpm build` as the session uid in `app/` (global limit: at most 1 publish build at a time; extra publish requests get `409 publish_busy`). The worker supervisor copies the built `dist/` into `staging/<id>/` (owned by the supervisor, not writable by the agent uid); the **backend API** validates it contains `index.html` and atomically replaces `published/<id>/` with the staging snapshot, writes `publish.json`, and updates the DB. Working changes never go live until publish; a failed build leaves the previous `published/<id>/` and `publish.json` untouched.
- `publish.json` fields: `session_id`, `published_url` (`null` before first publish), `published_at` (`null` before first publish), `version` (`null` before first publish; UTC build timestamp such as `20261218T120000Z`).
- Published URL: `${PUBLIC_ORIGIN}/p/<session-id>/` (default origin `https://aether.treezh.com`). Generated sites must keep relative asset paths; the template pins Vite `base: './'`.
- Custom published-site route aliases: a session may configure at most 1 additional access route name (0 or 1; normalized lowercase `^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$`, not UUID format; more than one submitted name is rejected with `400 invalid_request` without mutation), globally unique across sessions, stored in PostgreSQL (`session_route_names`, unique constraint) and served at `${PUBLIC_ORIGIN}/p/<route-name>/` from the same published snapshot as `/p/<session-id>/` (default URL always remains). Config API is `GET/PUT /api/sessions/{id}/config` (login required); alias filesystem mapping under `data/published/` is backend-owned and removed on staged deletion; final `DELETE` removes DB rows. Publish injects `<meta name="atoms-session-id" content="<session-id>">` into `published/<id>/index.html` so the data helper resolves the session id under custom aliases.
- Token usage monitoring: the internal model gateway records provider-reported token usage per `(session_id, provider)` (currently provider id `deepseek`) in PostgreSQL, attributed to the session worker that issued the model call; served by `GET /api/usage/sessions` for the authenticated admin console (`/admin`). Usage persistence is best-effort and never blocks/alters model responses; provider ids are extensible without schema changes. The admin console with session management, usage monitoring and per-session route config pages lives in the existing frontend app under `/admin` and `/admin/sessions/:sessionId`.
- Fixed per-session token limit (issue #168): every session has a fixed, non-configurable cumulative cap of **100,000,000 tokens** across all providers (`SESSION_TOKEN_LIMIT_TOKENS = 100_000_000` in backend code; no env/settings/API/UI/file override; extra limit-like fields are ignored; no schema migration). Usage for the cap is the recorded provider-reported `total_tokens` summed across providers (same rows as `GET /api/usage/sessions`; cached input is a subset and not double counted); the limit is reached at `total >= 100,000,000`. Enforcement: authoritative turn admission on WS `user_message` and plan approval (after existing validation/status/plan-state precedence, before any side effect), a pre-forward check in the internal LLM gateway before **each** session-attributed upstream model call, and a turn-start check before any model/tool execution (including queued turns accepted earlier). The gateway serializes session-attributed model calls per session in-process (at most one upstream call in flight per session) and checks the higher of persisted usage and a conservative in-process floor of completed provider-reported calls; at/above the cap it does not forward to DeepSeek and returns a controlled `session_token_limit_reached` error. Delayed/failed best-effort usage persistence therefore cannot let another upstream call forward or silently undercount the cap within the single API process lifetime (`workers_count=1`; multi-process API workers are unsupported and do not share in-flight accounting); persisted `GET /api/usage/sessions` rows remain best-effort and a process restart can lose an unpersisted write. The turn-start check fails closed with deterministic `internal_error` (`The session token limit could not be verified.`) before any workspace/model/tool execution if persisted usage cannot be read. Cap failure is deterministic: `turn_finished` error `session_token_limit_reached` with the exact contract message, final progress `error`, session `failed` with matching `last_error`, no assistant row; planning pending plans are superseded and execution may retain earlier completed tool work, with no further model/tool calls after the gate rejects. Existing sessions are subject immediately; a new session has its own fresh cap; read/data/config/share/notifications/usage monitoring/publish/delete remain allowed at the cap. `GET /api/usage/sessions` always includes read-only top-level `session_token_limit: 100000000` (admin UI displays the fixed cap read-only). Honest overshoot: an upstream call already in flight when the cap is reached may finish and push accounted/recorded total slightly above 100M (at most that in-flight call); once accounted total is >= 100M no new upstream model call is forwarded. Usage persistence remains best-effort and never delays or alters model responses.
- Share and distribution kit: publish normalizes staged `index.html` metadata/assets (one canonical `<title>`, description, OG/Twitter share-card tags with absolute image URL, file favicon with `./favicon.svg` fallback, and a `share-card.png` fallback copied into the snapshot) before the atomic swap; `GET /api/sessions/{id}/share` and `GET /api/sessions/{id}/share/qr` (PNG/SVG) serve share metadata and QR codes for the default and custom route URLs; the console/admin share kit reuses custom route aliases. Template and worker guidance ensure generated sites set real site title/description/favicon/optional share image; legacy published snapshots update on republish.
- Form data return: per-session notification settings (`GET/PUT /api/sessions/{id}/notifications`) are stored in PostgreSQL with `available` flags reflecting platform SMTP (`ATOMS_SMTP_*`) config; each successful public submission asynchronously triggers enabled HTTPS webhook and email notifications (best-effort, bounded concurrency/retries, SSRF-blocked, failure-isolated, never blocking or changing `201`, no PII logs). `GET /api/sessions/{id}/data/stats` (counts and 24h/7d windows) and `GET /api/sessions/{id}/data/export.csv` (authenticated, BOM + RFC 4180 + formula-injection-safe CSV) support the Data tab stats summary, CSV export, and notification settings UI. Notification settings rows are removed on final `DELETE`; deletion statuses reject config changes with `409 session_deleting`.
- `/p/<session-id>/` is served as plain static files (no SPA history fallback); generated sites must not rely on path-based history routing (use single-page anchors, hash routing, or separate HTML files).
- The backend API and generation worker share the same repository image/build so the worker has Node.js 26.x, pnpm 12.x, Python 3.12, backend dependencies, and `deepseek-harness-sdk` (Linux x64). `pnpm install` needs registry access from the ECS; `node_modules` stays inside the session workspace and is never published.

## Isolation, limits, and secrets

The agent executes untrusted, user-driven tool code (bash, file edits). The enforced trust boundary is:

- **Separate services:** the backend API (trusted; owns PostgreSQL/Redis credentials, `.env`, staging and `published/`) never runs agent tool code. Generation and site builds run in the `worker` Compose service.
- **Worker mounts and network:** the worker mounts only `data/workspaces/` (rw) and `data/staging/` (rw for the supervisor only). It does **not** mount `/opt/atoms-demo/.env`, `data/published/`, the repository checkout, or release directories; it has no PostgreSQL/Redis credentials and no network route to PostgreSQL/Redis (separate Compose network). It needs outbound access only to the internal backend API and the npm registry.
- **Per-session confinement inside the worker:** the worker supervisor (root inside the worker container, capabilities restricted to `SETUID`/`SETGID`/`CHOWN` with `cap_drop: ALL`) chowns each session workspace to a unique per-session unprivileged uid and drops to that uid for every Harness/agent/tool process (mode 0700; other sessions' workspaces are unreadable, `staging/` is not writable by the session uid, `published/` is not mounted). `workspace-write` is the Harness permission preset. A verification check must show an agent turn cannot read `/opt/atoms-demo/.env` (absent from worker), another session's directory, or write to `published/`/`staging/`.
- **Model gateway:** the real DeepSeek API key exists only in the backend API process. The backend API exposes an internal OpenAI-compatible gateway (under `/internal/llm/*`, reachable only on the internal Compose network, requiring an internal worker token; the public reverse proxy must return 404 for `/internal/*`) that injects the real key and forwards to `https://api.deepseek.com`. The worker's Harness configuration uses that internal base URL and a worker-scoped gateway token (not the real key) with a scrubbed minimal environment. The real key must never appear in worker env, logs, chat, repo, build output, or published sites.
- **Approval behavior** must fail safe (no interactive prompt can hang an unattended turn).
- **Concurrency:** one active turn per session; at most 3 generation turns `generating` globally (additional accepted turns stay `queued` in FIFO order); at most 1 publish build globally (others get `409 publish_busy`); unlimited sessions subject to disk. Each session additionally has the fixed 100M cumulative token cap enforced at admission, before each upstream model call (serialized per session in-process), and at turn start (see Token usage monitoring).
- **No user accounts or auth endpoints**; do not expose filesystem paths, file-browsing APIs, or arbitrary shell endpoints to clients.

## Verification baseline

| Area | Required local evidence before a PR |
|---|---|
| Frontend | Lint, typecheck, tests, production build, and affected flows exercised in a browser. |
| Backend | Format/lint, typecheck, tests, migrations, stack starts, and affected endpoints exercised with real HTTP / WebSocket. |
| Full stack | Relevant services built and run together; end-to-end smoke of the changed flow. |

Once tooling exists, expose one documented command per stack (for example a root `Makefile`) and make the PR evidence quote exact commands and results. The project has no CI pipeline: builds and checks run locally, and the PR must quote the exact local commands and results; local verification evidence checked by the reviewer and the PO is the gate. Do not commit build artifacts, caches, or generated files.

## Out of scope until the owner approves

- Kubernetes, service mesh, multi-region, HA, autoscaling, or managed cloud databases.
- Object storage/CDN publishing, per-session subdomains or wildcard DNS, accounts/auth, automatic publishing, image/asset generation.
- A general-purpose multi-agent runtime or plugin system.
- Speculative features. The Product Owner must keep the demo's core flow sharp and say no to nice-to-haves.
