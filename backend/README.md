# atoms-demo backend

FastAPI backend for `atoms-demo`, implementing the frozen contract in
[`docs/API_CONTRACT.md`](../docs/API_CONTRACT.md) and the trusted-API /
generation-worker split from [`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md).
The original scaffold came from the MIT-licensed
[`s3rius/FastAPI-template`](https://github.com/s3rius/FastAPI-template); its
echo/dummy/Redis demo routes remain as placeholder demo content and all asset
health checks still work.

- **Distribution name**: `atoms-backend` (version `0.0.0`)
- **Package / import name**: `atoms_backend`
- **Environment variable prefix**: `ATOMS_BACKEND_`
- **Python baseline**: 3.12.x (pinned with `.python-version` and `requires-python = ">=3.12,<3.13"`)
- **Model harness**: `deepseek-harness-sdk==0.3.0rc2` (installed with its Linux/macOS runtime binary wheel)

## Services and trust split

This repository contains two entrypoints built from the **same image**:

| Service | Entrypoint | Trusted? | Owns / mounts |
|---|---|---|---|
| Backend API | `python -m atoms_backend` (`atoms_backend.web.application:get_app`) | Yes | PostgreSQL/Redis credentials, server `.env`, `data/workspaces/`, `data/staging/`, `data/published/`, `data/session-storage/` (website data, backend-only 0700/0600), public REST + WebSocket (including `POST /api/public/sessions/{id}/data/{collection}`, `GET /api/sessions/{id}/data`, `POST /api/sessions/{id}/publish`, staged deletion, and final `DELETE /api/sessions/{id}`), internal model gateway `/internal/llm/*`, publish staging→published atomic swap and `publish.json` handshake, staged deletion filesystem cleanup |
| Generation worker | `python -m atoms_backend.worker` (`atoms_backend.worker.application:get_app`) | No (untrusted agent tool execution) | Mounts only `data/workspaces/` (rw) and `data/staging/` (rw supervisor-only) — never `data/session-storage/`, `data/published/`, or `.env`; Node 26 + pnpm 12 build toolchain; runs turns and isolated site builds as the session uid; no `.env`, no `published/`, no repo/release dirs, no PostgreSQL/Redis credentials or network route, no real DeepSeek key |

The backend API **never executes agent tool code**. Turn execution is delegated
over a private internal HTTP API to the worker; the worker reaches the model
only through the backend API's internal gateway using a worker-scoped token.

```text
browser ──REST/WS (/api)──► backend API ──internal HTTP──► worker (per-session Harness child)
                               │                              │
                               │ PostgreSQL / Redis           │ DeepSeek Harness SDK (per-session
                               │ staging / published         │ uid + workspace-write)
                               ▼                              │
                         DeepSeek API ◄── internal model gateway (/internal/llm/*, worker token)
```

### Internal backend <-> worker API (not public)

All `/internal/*` endpoints are private-network only. The public reverse proxy
must return **404 for `/internal/*`**; never publish these ports in production.
The internal API is intentionally not part of the public frontend contract.

- **Backend API internal model gateway** (`Authorization: Bearer <worker-token>`,
  `x-api-key: <worker-token>`, or `X-Internal-Token`, compared with
  `hmac.compare_digest`; fails closed with `401` when `ATOMS_BACKEND_WORKER_TOKEN`
  is unset or does not match):
  - `POST /internal/llm/sessions/{session_id}/v1/messages` — session-attributed
    Anthropic-compatible Messages API used by DeepSeek Harness (the worker's
    configured gateway base URL is `/internal/llm/sessions/<id>/v1`); forwards
    to `ATOMS_BACKEND_DEEPSEEK_ANTHROPIC_BASE_URL` (or
    `<DEEPSEEK_BASE_URL>/anthropic`) + `/v1/messages`, replacing the worker token
    with the real `ATOMS_BACKEND_DEEPSEEK_API_KEY` as `x-api-key`, and enforces
    the fixed per-session token cap before forwarding.
  - `POST /internal/llm/sessions/{session_id}/v1/chat/completions` —
    session-attributed OpenAI-compatible model-call route; forwards to
    `<DEEPSEEK_BASE_URL>/chat/completions` with
    `Authorization: Bearer <real key>` and enforces the fixed per-session token
    cap before forwarding.
  - `POST /internal/llm/v1/messages`, `POST /internal/llm/v1/chat/completions`
    (unscoped legacy routes) and `GET /internal/llm/v1/models` /
    `GET /internal/llm/sessions/{session_id}/v1/models` — other/legacy gateway
    routes; model-listing GET routes inject the real key but are not
    model-calling and are not cap-gated. The production worker uses the
    session-attributed model-call routes above.
  - Responses stream through unchanged; hop-by-hop headers, request credentials,
    and `content-length`/`content-encoding` are stripped. Missing real key →
    `503 {"error":{"code":"model_gateway_not_configured",...}}`; upstream
    transport failure → `502 {"error":{"code":"upstream_unavailable",...}}`.
    Errors never echo tokens or upstream details.
- **Worker internal API** (base URL `ATOMS_BACKEND_WORKER_API_BASE_URL` from the
  API, e.g. `http://worker:8001`; requires `Authorization: Bearer <internal-token>`
  or `X-Internal-Token`, compared with `hmac.compare_digest`; fails closed `401`):
  - `GET /internal/worker/health` (liveness on the private port; also requires the internal token).
  - `POST /internal/worker/turns` with JSON
    `{"session_id":"<uuid>","turn_id":"<uuid>","prompt":"<text>","turn_kind":"planning|execution"}`
    (`turn_kind` defaults to `execution` for legacy internal callers; the backend
    always sends the persisted turn kind). Returns
    `application/x-ndjson`: zero or more live lines in Harness arrival order
    (flushed per line), then exactly one terminal line:
    - `{"type":"delta","text":"..."}` — final-answer text chunk (existing).
    - `{"type":"thinking_delta","step":<int>,"text":"..."}` — bounded reasoning
      chunk (issue #35).
    - `{"type":"thinking_end","step":<int>}` — end of a step's reasoning segment.
    - `{"type":"tool_call","step":<int>,"call_id":"<str>","name":"<str>","arguments":"<str>"}`.
    - `{"type":"tool_result","step":<int>,"call_id":"<str>","name":"<str>","is_error":<bool>,"summary":"<str>"}`.
    - `{"type":"progress","stage":"analyzing|planning|building|checking|wrapping_up","title":"<str>","detail":"<str>"|null,"plan":[{"id":"<str>","label":"<str>","status":"pending|in_progress|done"}]}`
      — raw accepted fields from an accepted `report_progress` tool call
      (issue #49); malformed progress lines are skipped by the supervisor and
      never fail the turn.
    - `{"type":"plan","title":"<str>","summary":"<str>","steps":[{"id":"<str>","title":"<str>","detail":"<str>"|null}]}`
      — raw accepted fields from an accepted `propose_plan` tool call during a
      planning turn (issue #57); malformed plan lines are skipped by the
      supervisor/engine and never fail the turn.
    - Terminal: `{"type":"result","outcome":"completed","final_text":"..."}`,
      `{"type":"result","outcome":"cancelled"}`, or
      `{"type":"result","outcome":"error","code":"agent_error|model_error|timeout|internal_error|planning_guard_unavailable|plan_missing|session_token_limit_reached","message":"..."}`.
    The supervisor validates activity/progress/plan line shapes and relays valid
    lines unchanged, skipping malformed or unrecognized lines. Calls to the
    control tools `report_progress`/`propose_plan` are not relayed as
    `tool_call`/`tool_result` activity lines by the child mapper, and during a
    planning turn the child also suppresses any blocked/non-allowlisted tool
    events while the mandatory planning guard denies them before dispatch. The
    backend engine parses them into activity/progress/plan events and the turn
    coordinator broadcasts the frozen public WS frames (`thinking_delta`/
    `thinking_end`/`tool_call`/`tool_result`/`progress`/`plan`, adding
    `turn_id`) once per connected session client; live activity/progress frames
    remain transient, while bounded activity, latest/final progress, and plans
    are persisted per turn for `GET /api/sessions/{id}/turns` and connect
    snapshots (see issue #57 below).
    Validation/auth/workspace errors happen
    before streaming and use the JSON error envelope (`400 invalid_request`,
    `401 unauthorized`, `404 workspace_not_found`,
    `409 turn_in_progress|worker_busy`).
  - `POST /internal/worker/turns/{turn_id}/cancel` → `{"cancelled": true|false}`.
    Cancellation is cooperative over the child's stdin pipe.
  - **Publish build endpoints (issue #17, all under `/internal/worker/*` so
    the Ops #23 internal gateway forwards them)** — same Bearer /
    `X-Internal-Token` internal-token gate and `401` fail-closed behavior:
    - `POST /internal/worker/publish` with JSON
      `{"session_id":"<uuid>","published_url":"<url>","published_at":"<ISO UTC Z>","version":"<YYYYMMDDTHHMMSSZ>"}`.
      Runs the frozen-lockfile `pnpm install` (publish-only npmmirror registry +
      session store/cache reuse, see build job notes below) and `pnpm build` as
      the per-session uid
      in `workspaces/<id>/app/`, writes a secret-free timestamped log under
      `workspaces/<id>/logs/`, validates `app/dist/index.html`, and copies
      `dist/` to supervisor-only `staging/<id>/`. Returns `200` JSON:
      `{"outcome":"succeeded","session_id":"...","published_url":"...","published_at":"...","version":"...","log_file":"publish-....log"}`
      or `{"outcome":"failed","session_id":"...","code":"build_error|timeout|cancelled|missing_dist|validation_error|worker_error","message":"Publish failed: ...","log_file":"..."}`.
      It does **not** write `publish.json`; failures leave previous
      `publish.json`/`published/<id>/` untouched and remove staging. Precondition
      errors use the JSON error envelope: `400 invalid_request`,
      `404 workspace_not_found`, `409 publish_busy` (one worker build at a time).
    - `POST /internal/worker/publish/{session_id}/finalize` with JSON
      `{"published_url":"...","published_at":"...","version":"..."}`. The worker
      supervisor snapshots the current `publish.json` bytes to supervisor-only
      `staging/.publish-backups/<id>.json` (keeping the prior content for
      rollback), then atomically writes `workspaces/<id>/publish.json` (temp
      file + replace) with `session_id` from the path and the supplied
      metadata. Retrying finalize with the same metadata is idempotent (keeps
      the original backup snapshot). Returns `200`
      `{"outcome":"ok","session_id":"...","published_url":"...","published_at":"...","version":"..."}`
      or structured `{"outcome":"failed","code":"metadata_error","message":"..."}`
      (including workspace reclaim/snapshot errors instead of a FastAPI `500`);
      the previous `publish.json` remains on failure. Finalize and restore
      metadata operations are serialized by a worker metadata lock.
    - `POST /internal/worker/publish/{session_id}/restore` with the same JSON
      metadata `{"published_url":"...","published_at":"...","version":"..."}`.
      Called by the API only to reconcile an ambiguous finalize outcome
      (timeout/transport failure/cancel/structured failure), with bounded
      retries (`3` attempts, `50 ms` backoff) and a shielded task on
      cancellation (waited up to `RESTORE_CANCEL_WAIT_SECONDS`, 12 s, before
      rollback): if the snapshot matches the supplied
      metadata, the supervisor atomically restores the previous `publish.json`
      bytes (or removes it if it did not exist) and removes the snapshot;
      returns `200`
      `{"outcome":"ok","session_id":"...","restored":true|false,"published_url":"...","published_at":"...","version":"..."}`
      (`restored:false` when no matching snapshot was recorded). Mismatched
      snapshots return `{"outcome":"failed","code":"metadata_error",...}`.
      Preconditions use the same `400`/`401`/`404` envelope.
    - `POST /internal/worker/publish/{session_id}/cancel` →
      `{"cancelled": true|false}`; kills the active build process group
      (SIGTERM then SIGKILL) and returns `false` when no build is active.
      Invalid session ids return `400 invalid_request`.
- Backend API error codes (public `/api` endpoints) keep the frozen envelope:
  `400 invalid_request`, `404 session_not_found`, `404 not_found`,
  `405 method_not_allowed`, `409 turn_in_progress`, `409 publish_in_progress`,
  `409 publish_busy`, `409 session_token_limit_reached`, `409 session_deleting`,
  `409 plan_pending`, `409 plan_not_pending`, `404 plan_not_found`,
  `413 payload_too_large`,
  `413 storage_quota_exceeded`, `429 rate_limited`, `500 internal_error`,
  `503 service_unavailable` (not used for `GET /api/health`, which keeps
  `{"status":"ok"}` / `{"status":"error"}`).

### Internal LLM gateway body limit, friendly 413 errors, and safe rejection logging (issue #93)

- **Dedicated bounded limit:** `POST /internal/llm/v1/messages`,
  `POST /internal/llm/v1/chat/completions`, `GET /internal/llm/v1/models`, and
  any `/internal/llm` or canonical `/internal/llm/` path use
  `ATOMS_BACKEND_MAX_LLM_REQUEST_BODY_BYTES` (default `16777216` = 16 MiB,
  validated `ge=1, le=67108864`). Path matching is canonical string matching on
  the ASGI path: exact `/internal/llm` (and bare `/internal/llm/`) or
  `/internal/llm/<segments>` with no `//`, backslash, `%`, empty/dot/dot-dot
  segments, or trailing subpath slash. Noncanonical variants
  (`/internal//llm/...`, `/internal/llm//...`, `/internal/llm/../...`,
  `/internal/llm/./...`), lookalikes (`/internal/llm-evil`, `/internal/llm_extra`,
  `/internal/llmx/...`, `/api/internal/llm/...`), and other paths keep the
  public 1 MiB limit/fail-closed scope. Public `/api/*`,
  `/internal/worker/*`, and all other paths keep
  `ATOMS_BACKEND_MAX_REQUEST_BODY_BYTES` (1 MiB); public data POST keeps its
  exact 16 KiB bounded-streaming limit and storage keeps 5 MiB. No env change is
  required because the default works out of the box; Ops may optionally
  override the new env var. `/internal/llm/*` remains internal/private-network
  only (never routed by the public proxy, which must return 404 for
  `/internal/*`); there is no public route for it.
- **Bounded rejection and auth ordering:** for `/internal/llm` paths the
  middleware validates the worker token (`x-api-key`, `x-internal-token`, or
  `Authorization: Bearer`, constant-time compare) before buffering any body
  bytes, so unauthenticated callers fail closed `401 unauthorized` without
  triggering the larger buffer; the route dependency still validates the token
  again (defense in depth). With a valid worker token, a declared
  `Content-Length` above the limit is rejected `413 payload_too_large`
  immediately without reading the body; chunked/unknown-length bodies are read
  in a bounded loop that stops and returns 413 as soon as the observed bytes
  exceed the limit (no unbounded read/buffer, remaining chunks are not
  consumed). Rejection happens in middleware before the gateway route runs, so
  an oversized model request is never forwarded to DeepSeek/upstream. At most
  the 3 concurrent turns (and per-request limit) bound memory; the first chunk
  uses the no-copy single-chunk fast path, and on a second chunk buffering
  coalesces into one `bytearray` converted once to `bytes` at the end (no
  retained per-chunk object list, so memory stays bounded by a constant
  multiple of the limit even for one-byte ASGI chunks). The buffered body is
  delivered as one chunk to avoid extra reassembly copies. Public API and
  public data POST behavior is unchanged.
- **Friendly user-facing 413 mapping:** raw gateway/provider 413 failures
  (HTTP 413 status, `payload_too_large`/`HTTP_413` code, raw `"The request body
  is too large."`, or generic too-large phrases with numeric 413/model-provider
  context) are mapped to the sanitized contract error
  `{"code":"model_error","message":"The model request grew too large to process. Please retry or start a new session."}`
  in the Harness child result/exception path (`worker/harness_child.py`) with
  defense-in-depth mapping in the worker supervisor
  (`worker/supervisor.py`) and turn coordinator
  (`services/turn_coordinator.py`). DB `session.last_error`, `turn_finished`
  error message, WebSocket `session`/`status` frames, and the UI therefore
  never show `"The request body is too large."` for an oversized model request;
  upstream/provider 413s through the same gateway path map identically. Generic
  wording such as `content too large`/`request too large` without a 413
  status/code or model/provider/gateway context does not reclassify unrelated
  tool/agent errors (their original codes/messages stay unchanged). Public API
  413 envelopes remain exactly `payload_too_large` + `"The request body is too
  large."`; public data storage errors are unchanged. Existing timeout
  behavior remains `timeout` + `"The generation timed out."` (coordinator) /
  `"The model request timed out."` (model call timeout), and #57/#62/#75/#81
  error codes/messages are preserved. Issue #94 context/tool-output guards are
  intentionally not implemented here.
- **Structured safe logging:** body-limit rejections log one structured
  key-value warning through `atoms_backend.web.middleware` with
  `event=request_body_rejected status=413 method path scope limit content_length
  observed_bytes size reason` (no body/prompt/tool content/PII/secrets/tokens/
  cookies/headers). The ASGI middleware has no turn/session/request id in
  scope for worker SDK gateway requests, so it logs the available fields only
  and never logs headers; mapping logs at supervisor/coordinator include
  `event=model_error_mapped status=413 session_id turn_id error_code
  original_code` and no raw message, prompt, PII, or secrets. Existing
  no-secret/no-PII log tests remain green.
- **Ops/deploy notes:** #31 worker sandbox in `ops/**` is Ops-owned and not
  touched by #93. Deploying #93 needs only a backend image rebuild of the
  merged commit; no `ops/`/Caddy/migration/env change is required because the
  default limit works without an env change (optional override
  `ATOMS_BACKEND_MAX_LLM_REQUEST_BODY_BYTES`). Deploy in the Ops batch after
  merge and coordinate recovery of session `16912c04`; #94 is queued next.

### Fixed per-session token limit (issue #168)

- **Fixed constant, not configurable:** `constants.SESSION_TOKEN_LIMIT_TOKENS = 100_000_000` and the exact contract message `constants.SESSION_TOKEN_LIMIT_MESSAGE` are code constants. There is **no** `ATOMS_*`/settings env var, API request/response field, admin/UI control, or file override; extra limit-like request fields are ignored per the extra-field rule. No new dependency and **no schema migration** (Alembic head stays `a3c9e5f7b2d4`).
- **Usage for the cap:** `services/usage.py` adds `get_session_total_tokens` / `is_session_token_limit_reached`, summing recorded `session_usage.input_tokens + output_tokens` across all providers (same persisted provider-reported rows as `GET /api/usage/sessions`; cached input is a subset of input and is not double counted). The cap is reached at `total >= 100_000_000`; below allows. Existing sessions are subject immediately and a new session gets its own fresh cap.
- **Admission enforcement:** turn admission exists at exactly two existing entry points. WS `user_message` (via `TurnCoordinator.handle_user_message`) checks the cap after existing validation/session-status checks and before persisting the user message / superseding a pending plan / creating a turn / changing status, title, `last_error`, or `updated_at`; rejection is the WS error frame with exact code `session_token_limit_reached` and the exact message, connection stays open, nothing persisted. `POST /api/sessions/{id}/plans/{plan_id}/approve` checks after existing session/status/plan precedence and before approving/persisting/creating the execution turn; rejection is `409` envelope exact code/message with `Cache-Control: no-store`, plan stays `pending`, session stays `awaiting_plan`, nothing persisted. Chat intake is the WebSocket `user_message` frame; no new HTTP route is added.
- **Model-call / turn-start gates:** session-attributed internal gateway model calls (`POST /internal/llm/sessions/{id}/v1/messages`, `.../v1/chat/completions`) check the higher of the session's recorded cumulative total and a conservative in-process floor of completed provider-reported calls before forwarding **each** upstream call; at/above the cap they return a controlled `409` `session_token_limit_reached` envelope without calling DeepSeek (and fail closed `503 service_unavailable` if the check itself cannot read the DB). Session-attributed gateway calls are serialized per session by a process-local asyncio lock held until the upstream response stream ends and its provider-reported usage is added to the floor (before releasing the lock); the current response never waits for usage persistence, but the next call cannot forward until previous usage is accounted. `TurnCoordinator._run_turn` also checks at turn start before any workspace/model/tool execution, covering queued turns accepted before the cap was reached; if that turn-start usage check cannot read the DB it fails closed with deterministic `internal_error` and message `The session token limit could not be verified.` (no workspace/model/tool execution). Gateway/worker error propagation maps to the allowed engine code `session_token_limit_reached` with the exact message through `worker/harness_child.py`, `worker/supervisor.py`, `services/engine.py`, and `services/turn_coordinator.py`.
- **Deterministic turn failure:** final `progress` status `error`, `turn_finished` error code `session_token_limit_reached` with exact message, session `failed` with matching `last_error`, no assistant message row; planning turns supersede any pending plan (abnormal planning ordering) and make no workspace mutation; execution turns retain earlier completed tool work/activity and make no further model/tool calls after the gate rejects. After a cap-failed turn the session stays `failed` and further WS chat attempts return the cap error; approval precedence is unchanged (a valid pending plan at cap returns `409 session_token_limit_reached`; decided/non-pending plans still return `409 plan_not_pending`).
- **Overshoot / persistence:** provider-reported usage arrives after an upstream call completes, so an in-flight call when the cap is reached may finish and push accounted/recorded total slightly above 100M (at most that in-flight call); once accounted total >= 100M no new upstream model call is forwarded. Usage persistence remains best-effort and never delays or changes the current model response; if the async persisted write is delayed or fails, the in-process floor still counts the completed provider-reported usage against the cap for the remaining API process lifetime (safe warning log; `GET /api/usage/sessions` persisted rows may undercount until/unless the write succeeds and a process restart loses unpersisted usage). This serialization/floor is process-local and relies on the documented single API process (`ATOMS_BACKEND_WORKERS_COUNT=1`, matching the in-memory turn coordinator); multiple API worker processes are unsupported and would not share in-flight accounting. Usage is never derived from message text or client input.
- **Read-only exposure / allowed operations:** `GET /api/usage/sessions` always includes top-level `"session_token_limit": 100000000` (integer, read-only; `sessions` shape unchanged). Admin displays the fixed cap read-only; login bilingual zh/en docs are in `docs/API_CONTRACT.md` (frontend #169). Reading sessions/messages/turns/data, config, share/QR, notifications, usage monitoring, publish, and staged/final delete remain allowed at the cap; publish/build does not call models.
- **Tests:** `tests/test_session_token_limit.py` and `tests/test_session_token_limit_gateway.py` cover seeded usage boundaries (<100M, ==100M, >100M; multi-provider; cached not double counted), WS `user_message` rejection no-side-effects/connection-open, revision/awaiting_plan and failed-state preservation, precedence (validation, status conflicts, approve auth/404/status/plan-state before cap), approve 409 exact/no-store/no side effects, below-cap acceptance, gateway no-forward at/above cap + allowed below + overshoot-then-block, **delayed-persistence serialization (row lock held: first call forwards/records, concurrent second waits then 409 with 1 upstream hit and final single-call overshoot), persistence-write-failure floor (swallowed write does not permit a second upstream call in-process), gateway exception/abort lock-release without deadlock**, real Harness SDK 409 envelope mapping, supervisor/engine error preservation, mid-turn execution/planning failure semantics (progress error, turn_finished error, session failed `last_error`, pending plan superseded, activity retained, no assistant row), **turn-start fail-closed DB error path (deterministic internal_error, no engine run)**, queued-turn start gate (no engine run), post-failure rejection, new-session fresh cap, extra limit-like fields ignored, constant not env-configurable, usage top-level field always present, narrow token-limit error heuristic (generic phrases not reclassified), and non-model operations allowed at cap.

### Assistant message path sanitization (issue #29)

Assistant chat text is sanitized at the worker child, worker supervisor, and
backend coordinator/persistence/read boundaries so stored, streamed, and API
assistant messages never expose absolute server/workspace paths (contrary to
ARCHITECTURE's "do not expose filesystem paths" rule):

- `services/path_sanitizer.py` provides pure `AssistantPathSanitizer` rules and
  a stateful `StreamingAssistantPathSanitizer` (bounded holdback; flushing on
  completion/error/cancel stays safe). The session workspace prefix and any
  known `workspaces/<id>` root become relative paths (`app/src/App.jsx`,
  `requirements.md`); data-root paths (`staging/`, `published/`,
  `session-storage/`, `backups/`) become `data/...`; server-root paths become
  `server/...`; generic host roots (`/Users/...`, `/home/...`, `/root/...`,
  `/opt/...`, `/tmp/...`, `/var/...`, `/srv/...`, `/mnt/...`, `/private/...`,
  `/workspace/...`, `/app/...`, training/etc.) become relative or `home/...`
  with usernames dropped; `.dsh-home` segments become `redacted`; `file://`
  URLs become relative. Public URLs (`https://...`, `mailto:`), app routes
  (`/p/<id>/`, `/api/...`, `/assets/...`), relative paths, markdown
  links/images/code, and HTML entities are preserved; no HTML rendering or
  protocol changes are introduced. Markdown link/image targets containing
  absolute workspace paths are rewritten relative (`[App.jsx](/abs/app/src/App.jsx)`
  -> `[App.jsx](app/src/App.jsx)`).
- `worker/harness_child.py` sanitizes streamed assistant deltas with the
  stateful sanitizer (including paths split across arbitrary chunks) and the
  final `result.final_text`; `worker/supervisor.py` applies defense-in-depth
  before relaying delta/result frames (flushing held text before the terminal
  result). `services/turn_coordinator.py` sanitizes `assistant_delta` frames
  and persisted `assistant_message` text (DB + WS consistent) using the
  session workspace path, and `GET /api/sessions/{id}/messages` sanitizes
  assistant rows on read for legacy history while leaving user messages and
  approval/plan/progress/error/activity/system text behavior unchanged. #72
  HTML-entity decoding for progress/plan/approval remains out of scope; no
  frontend/ops edits, new deps, or migrations.
- `worker/isolation.py` adds `RELATIVE_PATH_GUIDANCE` to both execution and
  planning prompt prefixes (ordinary prompts use the execution prefix):
  always reference workspace files by relative paths and never write absolute
  server/workspace/host or `.dsh-home` paths in chat prose or markdown
  links/images. Existing #57/#53/#62/#91/#93 guidance and tests remain intact.
- **Limitations / residual notes:** HTML-entity-encoded and percent-encoded
  path spellings, Windows/backslash paths, and arbitrary absolute paths
  outside the known root list are not rewritten (entity decoding for
  progress/plan/approval text is #72 and is not included here). Legacy
  assistant DB rows are sanitized on read only and are not backfilled; raw DB
  rows remain unchanged for direct DB access. Activity/thinking/plan/progress/
  error fields keep the pre-existing `ActivitySanitizer`/error-message
  behavior and are not passed through the new assistant sanitizer. The prompt
  guidance only asks the model to avoid host paths; the server-side sanitizer
  is the guarantee. Extremely long unresolved slash/segment runs use a bounded
  fail-safe redaction and are not guaranteed byte-identical between batch and
  streamed chunk boundaries. Idempotence is verified for canonical path outputs
  and the reported continuation/emphasis cases; arbitrary malformed marker
  combinations outside the known root list may not be idempotent on repeated
  passes.

### Session lifecycle and workspace

- `POST /api/sessions` accepts an absent/empty body, `{}` or `{"title":"..."}`
  (string, trimmed, max 200 chars after trim, empty/whitespace as absent).
  It generates a UUIDv4 id, creates the database row and
  `<data>/workspaces/<id>/` with:
  - `requirements.md`
  - `publish.json` exactly
    `{"session_id":"<id>","published_url":null,"published_at":null,"version":null}`
  - `logs/`
  - `app/` copied from `templates/site-starter/` including dotfiles such as
    `.gitignore`, excluding `node_modules/`, `dist/`, `.git/`.
- `.dsh-home/` is created in the workspace when the first execution turn starts
  (planning turns use a disposable Harness home outside the workspace).
  `.dsh-home` itself must be a real directory (a pre-existing symlink or other
  non-directory entry is rejected safely without following or modifying its
  target); pre-existing non-directory `.dsh-home/tmp` or `.cache` entries
  (symlinks, dangling links, regular files, FIFO/special entries) are replaced
  by unlinking only the entry itself and creating a real `0700` directory,
  never following a symlink target or modifying an outside directory.
- Workspace/staging/published paths are derived **only** from a validated
  canonical UUID (`parse_session_id`); client-supplied paths or traversal are
  rejected and symlink escapes are refused.
- `updated_at` is touched whenever a Session field changes (title, status,
  published fields, last_error) or a message is persisted; `GET /api/sessions`
  orders by `updated_at desc`.
- Turns and WebSocket behavior implement the full contract outcome table
  (completed non-empty/empty, running/queued cancelled, error), single active
  turn per session, global max 3 `generating` turns with FIFO `queued` turns,
  broadcast-once-per-connection to every client of a session, disconnect-safe
  execution, upgrade-time `404` denial with the JSON envelope.
- **Title provenance and auto-title**: `sessions.title_source` (`default`,
  `caller`, or `auto`) tracks provenance. Auto-title (first 60 chars of the
  first user message, trimmed single-line) applies **exactly once** and only
  when no caller title was supplied. A caller-provided title is never
  overwritten — even if it is literally `"New session"` — and a default session
  whose first message auto-titles to `"New session"` is not auto-titled again on
  later messages.
- **WebSocket concurrency**: each connection has its own outgoing queue and
  sender task with a bounded send timeout (default 5 s); frames are enqueued
  once per connection in per-session order, and a stalled/dead client is
  removed without holding the hub lock across network I/O. Every eviction path
  (queue overflow, send timeout/error, disconnect, shutdown, failed connect or
  ready enqueue) serializes per connection, unregisters it, cancels/awaits its
  sender task, drains pending frames, bounded-closes the WebSocket once, and
  evicts idle session locks, so a closed socket wakes the WS receive loop and
  exits cleanly. The turn coordinator
  uses per-session locks plus a short scheduling lock only for in-memory
  queue/counter state, so a slow client on one session cannot block ready,
  broadcasts, or turns on another session. Per-session lock entries are
  evicted once idle/closed (for unlimited sessions), and app lifespan shutdown
  explicitly calls `SessionHub.shutdown()` to cancel sender tasks, close
  connections deterministically, and clear unused locks. FIFO admission never
  lets a new turn take a freed generation slot while older queued turns wait.
- **Status reconciliation**: on startup and graceful shutdown, sessions left
  `queued`/`generating`/`publishing` are reconciled to `failed` and sessions
  left `deleting` are reconciled to `delete_failed`, each with a short
  `last_error` and bumped `updated_at` (and broadcast `session`/`status`
  frames), so a restart cannot permanently stick a session. `delete_ready` and
  `delete_failed` sessions are left untouched across restarts (`delete_ready`
  persists awaiting the final `DELETE`). Outcome/queued-start
  DB-failure branches also attempt a safe failed-status update and broadcast.
  Graceful shutdown drains in-flight turn acceptance and paused deletion
  admissions, cancels tracked deletion and publish tasks, then reconciles;
  deletion tasks cancelled by shutdown skip failure writes so the
  `deleting` -> `delete_failed` reconcile is the single authoritative
  transition.

### Plan-first session lifecycle (issue #57)

Session status `awaiting_plan` means a planning turn completed with a current
pending plan and no turn is running. Every accepted WS `user_message`
(`idle`/`failed`/`awaiting_plan`) starts a **planning** turn with a new
`turn_id` (revision while `awaiting_plan` first supersedes the old pending plan,
persisted and broadcast before the new turn frames); execution turns start only
through `POST /api/sessions/{id}/plans/{plan_id}/approve`, which requires
`awaiting_plan` and the current pending plan (deterministic error precedence:
`404 session_not_found` → `409 session_deleting` → `409 publish_in_progress` →
`409 turn_in_progress` → `404 plan_not_found` → `409 plan_not_pending` → `500`).
Publish returns `409 plan_pending` while `awaiting_plan`; staged deletion is
allowed from `awaiting_plan` and supersedes the pending plan before deletion
frames. `GET /api/sessions/{id}/messages` includes nullable `turn_id`;
`GET /api/sessions/{id}/turns` returns persisted Turn records oldest first (see
the issue #57 section below for guard, task context, persistence, snapshots,
and migration details).

### Manual publish pipeline (issue #17)

`POST /api/sessions/{id}/publish` implements the frozen contract exactly:

- **Request/response:** no body; on success returns `202` immediately with the
  updated Session (`status: "publishing"`, `last_error: null`, bumped
  `updated_at`, other fields preserved) and runs the build asynchronously in a
  background task. Unknown or malformed ids → `404 session_not_found`; queued or
  generating session → `409 turn_in_progress`; already `publishing` →
  `409 publish_in_progress`; another session's build active (global limit 1) →
  `409 publish_busy` (checked after session existence/state checks). Allowed
  from `idle` or `failed`. Unexpected errors → `500 internal_error`.
- **Global publish limit:** one in-memory reservation per API process
  (`ATOMS_BACKEND_WORKERS_COUNT=1`). The slot is reserved atomically during
  admission, is never held as a lock across worker/build work, and is released
  in every completion/cancellation path and on shutdown. Admission serializes
  with the turn coordinator's per-session ordering lock, so turns and publish
  cannot start together; while `publishing`, WS `user_message` frames get
  `publish_in_progress` and `cancel` is a no-op.
- **WebSocket frames (broadcast once per connected client of the session only):**
  - Start: `{"type":"status","session_id":"<id>","status":"publishing"}` then
    `{"type":"session","session": <Session>}`.
  - Success: `{"type":"published","session_id":"<id>","published_url":"<PUBLIC_ORIGIN>/p/<id>/","published_at":"<ISO UTC Z>"}`
    (exact shape), then `{"type":"session","session": <Session>}` (status
    `idle`, publication fields set, `last_error: null`), then
    `{"type":"status","session_id":"<id>","status":"idle"}`.
  - Failure: `{"type":"session","session": <Session>}` (status `failed`,
    short safe `last_error`, previous publication fields preserved), then
    `{"type":"status","session_id":"<id>","status":"failed"}`.
- **Worker/API handshake and failure retention:**
  1. API generates metadata (`published_url = <ATOMS_BACKEND_PUBLIC_ORIGIN with trailing slashes stripped>/p/<id>/`,
     `published_at` ISO 8601 UTC with `Z`, `version` UTC build timestamp
     `YYYYMMDDTHHMMSSZ`) and calls `POST /internal/worker/publish` over the
     internal API. The worker builds as the session uid, logs under
     `workspaces/<id>/logs/`, validates `app/dist/index.html`, removes old
     staging, copies `dist/` (rejecting symlinks/special files) into
     supervisor-owned `staging/<id>/` and returns the structured result. A
     build error, timeout, cancellation, missing `dist/index.html`, or worker
     error leaves published files and `publish.json` untouched.
  2. API verifies `staging/<id>/index.html`, atomically replaces
     `published/<id>/` with the staging snapshot (previous snapshot is renamed
     to a temp sibling and remains readable; rollback/cleanup on error), sets
     directories `0755`/files `0644` (world-readable for Caddy), then calls
     `POST /internal/worker/publish/{id}/finalize` so the **worker supervisor**
     snapshots and atomically writes `workspaces/<id>/publish.json`
     (`session_id`, `published_url`, `published_at`, `version`; initial
     creation file keeps the frozen nulls until first success). The Session row
     intentionally stays `status: "publishing"` with its **previous**
     `published_url`/`published_at` throughout swap/finalize — admission only
     sets `publishing` and clears `last_error`.
  3. Only after worker finalize returns success does the API commit the
     Session success fields (`published_url`, `published_at`, `status: "idle"`,
     `last_error: null`, bumped `updated_at`), delete the previous published
     snapshot backup, clean staging, and broadcast `published` → `session` →
     `status idle`. If staging validation, swap, finalize, or the post-finalize
     DB commit fails, the API restores the previous `published/<id>/` (the old
     snapshot remains served), cleans staging/temp, persists `status: "failed"`
     with a short safe `last_error` (no secrets, tokens, paths, or raw command
     output; e.g. `Publish failed: build exited with code 1 (see logs).`) and
     the pre-existing publication fields, broadcasts `session` → `status
     failed` whenever the DB write succeeds (session frame included), and
     releases the global slot so the next publish (allowed from `failed`) can
     proceed. **Structural invariant:** Session success/idle fields are never
     committed before finalize succeeds, so a DB outage, non-cancellation
     exception, or cancellation during failure persistence leaves the row
     `publishing` with its previous publication fields (never `idle` or
     `failed` with a failed attempt's `published_at`); startup/shutdown
     reconciliation resolves that row to `failed` with the previous publication
     fields intact. Cleanup errors during failure handling are logged and
     best-effort and do not skip failure persistence/session-frame broadcast;
     any unexpected exception from `_apply_failure_locked` falls through
     `_backstop_failure` on the still-`publishing` row, preserving previous
     fields. **Ambiguous finalize rule:** any non-success finalize outcome
     (timeout, transport error, cancellation, invalid response, or structured
     failure) makes the API call `POST /internal/worker/publish/{id}/restore`
     with the failed attempt's metadata before rolling back `published/<id>/`
     and DB fields; the worker restores the previous `publish.json` bytes (or
     confirms no snapshot exists), so `published/<id>/`, `publish.json`, DB
     publication fields, and broadcasts remain consistent with the previous
     successful publication. Restore runs in a shielded task, retries boundedly
     (`3` attempts, `50 ms` backoff), and never swallows `CancelledError`;
     shutdown cancellation during restore waits up to
     `RESTORE_CANCEL_WAIT_SECONDS` (`12 s`, shorter than the full 3×10 s retry
     budget) for the restore task to finish before re-raising. If that bounded
     wait itself times out, the inner restore task is cancelled/awaited,
     rollback proceeds with the previous `published/<id>/` and DB publication
     fields, and `publish.json` may stay one publication ahead (double-failure
     residual, logged). Cancellation during swap → finalize → post-finalize DB
     commit rolls back the swap, restores DB publication fields/`publishing`,
     and reconciles `publish.json` before re-raising. **Double-failure
     residual:** if the worker is unreachable such that restore itself fails
     after all retries or exceeds the cancel-wait budget, the API still rolls
     back `published/<id>/` and DB fields and marks the row `failed` (or leaves
     it `publishing` for reconciliation if the DB write also fails), logs the
     restore failure, and `publish.json` can remain one publication ahead until
     the next finalize/publish overwrites it (and re-baselines the snapshot).
     Worker finalize/restore share a metadata lock; a stale snapshot left by an
     unreconciled failure can otherwise be reused as "previous" on the next
     ambiguous finalize until a successful publish re-baselines it.
- **`publish.json` authority:** the workspace is `0700` owned by the per-session
  uid, so the backend API never writes inside it. The worker supervisor writes
  `publish.json` using API-supplied metadata; `published_at` is identical across
  DB, `publish.json`, and the `published` frame, and `version` matches
  `YYYYMMDDTHHMMSSZ`. The API owns the DB update, `published/<id>/` swap, and
  broadcasts.
- **Worker build job:** runs in `workspaces/<id>/app/` as the per-session uid
  (root supervisor in production, current user in the documented non-root
  dev fallback): default
  `pnpm install --frozen-lockfile --prefer-offline --registry "$2" --store-dir "$3"`
  then `pnpm build` with `CI=true`, bounded by
  `ATOMS_BACKEND_PUBLISH_TIMEOUT_SECONDS` (default `600`, bounds `30..3600`;
  env override; set the same value on API and worker), and kills the whole
  build process group on timeout or cancel. The build subprocess gets a
  scrubbed minimal env (inherited `PATH` for Node 26/pnpm 12, per-session
  writable `HOME` = `workspaces/<id>/.publish-home`, `TMPDIR`, `CI`, locale,
  publish-only registry mirror, and session-aligned pnpm store/cache; never
  DB/Redis/DeepSeek or internal/worker tokens, and never mutates the worker or
  agent env). `ATOMS_BACKEND_PUBLISH_NPM_REGISTRY` (default
  `https://registry.npmmirror.com`, validated http(s) URL without credentials/
  query/fragment) is applied only to the publish subprocess via
  `pnpm_config_registry`/`npm_config_registry` and CLI `--registry`; the
  session pnpm store/cache are explicitly aligned to the Harness agent paths
  (`workspaces/<id>/.dsh-home/.local/share/pnpm/store` on Linux or
  `Library/pnpm/store` on macOS, and `.dsh-home/.cache/pnpm`) via
  `pnpm_config_store_dir`/`pnpm_config_cache_dir` and `--store-dir`. This
  fixes the split-store `"Unexpected store location"` recreate/re-download
  path and reuses cached packages; fresh workspaces without cache/node_modules
  still auto-install with frozen lockfile through the configured mirror.
  Logs go to
  `workspaces/<id>/logs/publish-<UTC-timestamp>-<hex>.log` (header/footer +
  safe `publish config`/`publish timing` stage lines + captured build stdout/
  stderr, capped at 10 MiB; no env dump, no secrets). Timing/slow/failure logs
  include `stage` (install/build/spawn on failure), `total_ms`/`install_ms`/
  `build_ms`, `registry_host` (hostname only), `store_source`/`store_status`
  (`reuse`/`mismatch`/`cached`/`empty`/`unknown`), and `timeout_seconds`. The
  supervisor temporarily reclaims workspace ownership with `CHOWN` (top-down)
  to open the log, write `publish.json`, and copy `dist/` to staging, then
  hands it back to the session uid (bottom-up) before spawning/canceling/
  returning. Before handoff it validates `app/` while the supervisor still owns
  the workspace (real directory containing `package.json`, `pnpm-lock.yaml`,
  `index.html`), and after the build it reclaims the workspace before reading
  `app/dist/` into staging; finalize/restore likewise reclaim before touching
  `publish.json`, so the supervisor never traverses the session-owned `0700`
  workspace without `CAP_DAC_OVERRIDE`. While the supervisor owns the workspace
  (new workspace creation, first root handoff, publish/finalize/restore reclaim,
  and the turn path's temporary reclaim for already session-owned legacy
  workspaces), it normalizes the copied `app/` tree to owner-writable modes
  (directories `0755`, non-executable files `0644`, existing executable files
  keep `0755`; symlinks are not followed) so read-only template copies from the
  a00b0ee image (444/555) cannot break Harness turns or builds. New sessions are
  clean and old pre-fix test sessions are normalized on their next turn/publish
  or may be recreated. Handoff `chmod`s the workspace `0700`
  **before** chowning it to the session uid (a capability-restricted root
  supervisor without `CAP_FOWNER` cannot chmod a directory owned by the session
  uid); verify ordering with the
  capability-model root tests. The worker still needs only
  `SETUID`/`SETGID`/`CHOWN`/`KILL`, not `DAC_OVERRIDE`. Staging copy, cleanup,
  and dist validation run off the event loop via worker threads (`asyncio.
  to_thread`/shield), reject symlinks/special files, and enforce a bounded
  output cap (`100 MiB`/`2000` files → `validation_error` "build output is too
  large"); cancellation is checked before/after off-loop config preparation and
  immediately before build spawn, and rechecked after build exit, post-build
  reclaim, and staging so an early/late cancel never spawns a build after the
  request and instead cleans staging and returns `cancelled` instead of
  `succeeded`. Off-loop config preparation computes the safe build config and
  returns its config log line without touching the log handle; the event loop
  writes that line (suppressing closed-handle errors), so cancelling the
  publish task while config prep is still running can never write to a closed
  log handle. FIFO/special-file publish regression tests run under hard
  subprocess timeouts so a blocking regression fails fast instead of hanging
  the suite.
- **Known residuals for `app/` mode normalization:** every turn on an already
  session-owned workspace performs the temporary reclaim → normalize → handoff
  round-trip and `app/` walk even when modes are already writable (safe, no
  correctness impact; it can be gated on a per-session marker later). If
  normalization raises after a successful reclaim chown, the workspace can
  remain supervisor-owned until the next prepare self-heals via the
  `owner == supervisor_uid` branch (no untrusted child runs in that state).
  `ensure_app_tree_writable` now uses deterministic `lstat`/`os.scandir`
  traversal (no `os.walk`/silent skip): missing or non-directory/symlink root
  `app/` paths are a no-op, while unreadable directories/files (including a
  root `lstat` `PermissionError`) surface `OSError` to the caller. Its
  path-based `lstat`→`chmod` sequence still assumes API-level turn/publish
  mutual exclusion keeps session-uid processes from mutating `app/`
  concurrently.
- **Restart/shutdown/DB errors:** startup and graceful shutdown reconcile any
  `publishing` Session to `failed` with a short interruption error and bump
  `updated_at` (existing #16 reconciliation; startup also cleans stale staging
  for reconciled sessions), preserving the row's previous publication fields.
  Shutdown cancels in-flight publish tasks, cancels the worker build, cleans
  staging, releases the global slot, and then reconciles without deadlocking.
  Background publish tasks catch all errors; failure persistence retries
  boundedly (`3` attempts, `50 ms` backoff). Because Session success/idle is
  committed only after finalize succeeds, a DB outage during failure
  persistence leaves the row `publishing` with its pre-existing
  `published_url`/`published_at` (not `idle`/failed with failed-attempt
  fields); startup/shutdown reconciliation resolves it to `failed` with the
  previous publication fields when the DB recovers. A post-finalize success
  COMMIT that lands but whose acknowledgement is lost/post-commit error is
  wrapped with the loaded previous snapshot, so failure persistence rewrites
  the previous `published_url`/`published_at` and the `session` frame carries
  previous fields. In the degraded path where the DB write fails entirely,
  only the `status failed` frame is broadcast (no `session` snapshot) until
  reconciliation broadcasts `session` + `status failed`; a failure-persistence
  COMMIT that lands while its ack is lost leaves the row already `failed` with
  previous fields (subsequent retries are idempotent) though the `session`
  frame may be skipped in that double-failure case. Startup/shutdown
  reconciliation ack loss similarly leaves the row `failed` with previous
  fields but can skip the broadcast (clients recover via GET/`ready`).
  **Residual abrupt-kill windows (broadened):** an abrupt API/worker process
  kill between `replace_published_from_staging` and worker finalize leaves
  `published/<id>/` at the **new** build while `publish.json` and DB
  publication fields stay previous (restart reconciliation marks the row
  `failed` with previous DB fields; republish recovers); an abrupt kill after
  worker finalize succeeds but before the post-finalize DB success commit /
  backup removal leaves `published/<id>/` + `publish.json` at the new
  publication while the row is still `publishing` (restart reconciles to
  `failed` with previous DB fields) and may leave an old-snapshot backup temp
  file. Cancellation normally rolls back the swap and reconciles `publish.json`
  / DB fields; if the DB is itself unavailable during the shielded
  cancellation rollback of a landed post-finalize success commit, the row can
  remain `idle` with the new fields while old published/publish.json are
  restored (double-failure residual; republish after DB recovery re-baselines
  it). The restore double-failure/timeout cases above can leave `publish.json`
  ahead until the next finalize/publish. These are documented honestly rather
  than claimed as crash-proof.
- **URL/static serving:** `ATOMS_BACKEND_PUBLIC_ORIGIN` defaults to
  `https://atoms.treezh.com` and trailing slashes are stripped. Published sites
  are static snapshots under `published/<id>/` served at `/p/<id>/` without SPA
  history fallback; the starter keeps Vite `base: './'`.

## Staged session deletion (issue #39)

`POST /api/sessions/{id}/delete` and `DELETE /api/sessions/{id}` implement the
frozen staged-deletion contract in `docs/API_CONTRACT.md`:

- **Statuses/errors/migration:** `SessionStatus` adds `deleting`,
  `delete_ready`, and `delete_failed`; Alembic migration `c3d5e7f9a1b2`
  (`down_revision = b7e4c2d91f03`) adds those values to the native PostgreSQL
  `session_status` enum without touching existing rows/statuses. Its downgrade
  maps rows in a deletion status back to `failed` (with a short fallback
  `last_error`) and recreates the enum with the original five values because
  PostgreSQL cannot drop enum labels. New public error codes:
  `session_deleting`, `delete_in_progress`, `cleanup_required`,
  `cleanup_already_complete`.
- **Admission/gating:** `POST /api/sessions/{id}/delete` parses the path UUID
  (`404 session_not_found`), and under the turn coordinator's per-session
  ordering lock checks status in contract precedence order: `queued`/
  `generating` -> `409 turn_in_progress`; `publishing` ->
  `409 publish_in_progress`; `deleting` -> `409 delete_in_progress` for a
  genuine live cleanup; `delete_ready` -> `409 cleanup_already_complete`;
  `idle`/`failed`/`delete_failed` are allowed. It sets `status = deleting`,
  clears `last_error`, bumps `updated_at` (via `next_after`), commits, returns
  `202` with the updated Session, broadcasts the start frames, and launches a
  tracked background cleanup task. Admission handles lost commit
  acknowledgements: if the `status = deleting` commit raises after PostgreSQL
  applied it, a fresh read verifies the row is `deleting` with
  `last_error = NULL` and no live cleanup task, and the request still returns
  `202` and starts the frames/cleanup instead of `500`. An orphaned `deleting`
  row with no live tracked task (for example after a commit-verification read
  also failed or after a prolonged failure-persistence outage) is self-healed
  on the next `POST /delete` by restarting idempotent cleanup from step 1,
  while a genuine live cleanup/admission still returns `409
  delete_in_progress`. There is **no global cleanup lock/limit**:
  different sessions clean up concurrently, and `POST /delete` is allowed while
  another session's publish build is running. While `deleting`/`delete_ready`/
  `delete_failed`, WS `user_message` frames are rejected with
  `{"type":"error","code":"session_deleting",...}` (nothing persisted), publish
  returns `409 session_deleting` before the global `publish_busy` check, and WS
  `cancel` is a no-op. `GET /api/sessions` still lists deletion-status sessions
  and `GET /api/sessions/{id}/messages` still returns retained messages until
  the final `DELETE`.
- **Fixed ordered steps (labels stable):**
  1. `take_site_offline` — `"Take website offline"`: remove
     `data/published/<id>/` only (symlink/file-safe), making `/p/<id>/`
     return `404` before any other files are touched. Missing path is success.
     **Does not change DB publication fields**; the Session keeps its previous
     `published_url`/`published_at` during `deleting` and on `delete_failed`.
  2. `clean_files` — `"Clean session files"`: remove
     `data/workspaces/<id>/` (including `app/`, `.dsh-home/`,
     `requirements.md`, `publish.json`, `logs/`), `data/staging/<id>/`,
     publish backups `data/staging/.publish-backups/<id>.json` plus temp
     siblings `data/staging/.publish-backups/.<id>.json.tmp-*`, and stale
     published-swap siblings `data/published/.<id>.old-*`. Missing paths are
     success; cleanup is idempotent and never follows or deletes outside the
     fixed data roots or touches other sessions.
  3. `remove_config` — `"Remove publication config"`: DB metadata only in one
     transaction — set `published_url = NULL`, `published_at = NULL`,
     `last_error = NULL`, `status = delete_ready`, bump `updated_at`. The
     session row and messages are retained.
- **Failure semantics:** a failure at any step stops remaining steps (they stay
  `pending`), marks the failing step `error` with a short safe message,
  sets top-level `error = {"step": <failing id>, "message": ...}` and
  `current_step` to that id, persists `status = delete_failed` with the same
  short `last_error` and bumped `updated_at` (bounded retries for transient DB
  errors; publication fields retain their previous values because step 3 is one
  rolled-back transaction), and broadcasts `delete_progress` + `session` +
  `status delete_failed`. A retry from `delete_failed` reruns from the first
  step with `delete_progress` reset to pending -> first active. Error messages,
  logs, and frames use fixed short summaries (for example `"Could not remove
  the published site."`, `"Could not remove the session files."`, `"Could not
  remove the publication configuration."`) and never include filesystem paths,
  secrets, or tokens. Because `remove_config`'s commit can be ambiguous, a
  failure handler that observes the row already `delete_ready` treats the
  cleanup as complete and broadcasts completion instead of `delete_failed`;
  the failure write itself is status-aware and returns the `delete_ready`
  snapshot without overwriting when the row already reached `delete_ready`
  (even if the initial observation read transiently failed), then broadcasts
  completion frames (`delete_progress` all done + `session` + `status`
  `delete_ready`).
- **WS frames (broadcast once per connected client via `SessionHub`, transient,
  never persisted/replayed):** start/retry `delete_progress` (step 1 `active`) +
  `session` (`deleting`, previous publication fields, `last_error: null`) +
  `status` (`deleting`); each step transition `delete_progress` (prior `done`,
  current `active`, remaining `pending`); completion `delete_progress` (all
  `done`, `status: delete_ready`, `current_step: null`, no `error`) + `session`
  (`delete_ready`, publication fields and `last_error` `null`) + `status`
  (`delete_ready`); failure `delete_progress` (failing step `error`, top-level
  `error`) + `session` (`delete_failed`, `last_error`) + `status`
  (`delete_failed`). Frame shapes stay consistent with the frontend's
  `isConsistentDeleteProgress` validation.
- **Final `DELETE /api/sessions/{id}`:** parses the UUID (`404`), validates
  under the per-session lock (`deleting` -> `409 delete_in_progress`; any
  status other than `delete_ready` -> `409 cleanup_required`; missing ->
  `404`), runs the same artifact cleanup best-effort as a residual safety check
  outside the lock (`500 internal_error` and the row stays `delete_ready` on
  failure), then deletes the Session row and its Messages rows explicitly in
  one transaction (rollback on DB error -> `500`, session stays `delete_ready`).
  After commit it broadcasts `{"type":"session_deleted","session_id":"<id>"}`
  once to every connection of that session through
  `SessionHub.broadcast_and_close_session`: each connection gets the frame
  queued once, is marked `finalizing` (later broadcasts/direct sends are
  dropped), and the WebSocket is closed only after the sender task has flushed
  the frame via a queue barrier (no close-race loss; stalled/dead clients time
  out and are closed once). Other sessions' connections are untouched. The
  route returns `204` with no body; later `GET` session/messages return
  `404 session_not_found`, the session is absent from `GET /api/sessions`, and
  `/p/<id>/` stays `404`.
- **Why the API process owns all cleanup (no worker/Ops change):** in
  `ops/compose.yaml` the API runs as root `0:0` with
  `cap_drop: [ALL]` and `cap_add: [DAC_OVERRIDE, FOWNER, CHOWN]`
  (`no-new-privileges`) and mounts the whole `/opt/atoms-demo/data` read-write,
  while per-session `workspaces/<id>/` dirs are `0700` owned by the session uid
  and `staging/` is supervisor-only. Those capabilities let the API traverse
  and delete 0700 session-uid workspaces and supervisor staging/backup files,
  and removing `published/<id>/` makes the proxy's read-only `/p/<id>/` mount
  return `404`. No worker internal endpoint, new capability, mount, network
  rule, or Ops change is required; the worker is left untouched
  (`worker/publish.py`, capabilities, and compose stay unchanged). Local
  non-root test runs exercise the same code paths on owned temp dirs; Docker /
  Linux container verification remains with Ops.
- **Path safety:** all artifact paths derive from a validated canonical UUID
  under fixed `data/workspaces`, `data/staging`, `data/published` roots (never
  from client paths). Cleanup storage (`services/deletion_storage.py`) requires
  real directory roots (rejecting symlinked roots), uses `lstat` so a file or
  symlink planted at an artifact path is unlinked itself rather than followed,
  matches backup/temp/old siblings by exact session-id prefix, and treats
  missing paths as success.

## Website data storage and Data tab backend (issue #62)

Implements `docs/API_CONTRACT.md` §Stored data record,
`POST /api/public/sessions/{id}/data/{collection}`, `GET /api/sessions/{id}/data`,
and Site data storage / Data tab backend behavior. Contract behavior is frozen;
no database migration is required (storage is filesystem JSONL, not DB rows).

### Platform storage layout and path safety

- **Root:** configured `ATOMS_BACKEND_DATA_DIR` + `/session-storage/`, per-session
  folder `data/session-storage/<session-id>/<collection>.jsonl`. Collection slug
  `^[a-z0-9][a-z0-9_-]{0,31}$`; session path component is a validated canonical
  UUID. Storage is outside `workspaces/`, `staging/`, and `published/`, and the
  worker never mounts it (worker mounts remain only `workspaces` + `staging`).
- **Ownership/modes:** production API (root uid 0) creates
  `session-storage/` and each `<session-id>/` as real directories mode `0700`
  owned `root:root`, and `.jsonl` files mode `0600` owned `root:root`. Local
  bare-process/dev/test runs use the backend process uid/gid with the same
  `0700`/`0600` modes. No group/other access bits are accepted for session
  directories or files. The top-level `session-storage` root is also verified
  as a real backend-owned directory; if an existing backend-owned root has
  another mode (for example Docker's fresh named-volume mountpoint at `0755`),
  the store safely tightens that root to `0700` on open and re-verifies it.
  Wrong owner, symlink, non-directory, or malformed entries are always rejected
  (never repaired), and session child directories/files never relax or repair
  their strict `0700`/`0600` checks.
- **Path-safe I/O** (`services/session_data_storage.py`): open directory chain
  via `*at`/dirfd `os.open` with `O_DIRECTORY|O_NOFOLLOW`, `O_NOFOLLOW` for
  every collection file, `O_EXCL` on create, strict `fstat` checks for real
  directories, real single-link regular files (`st_nlink == 1` rejects hard-link
  tricks), exact owner uid/gid, and exact `0700`/`0600` modes. Symlinks, wrong
  owners, group/other accessible entries, non-regular entries, traversal, and
  invalid session ids/slugs are rejected. Storage errors expose only safe
  internal codes (never paths or data values) and map to generic
  `500 internal_error`.
- **Append:** one compact UTF-8 JSONL envelope
  `{id,collection,submitted_at,data}` per line (`ensure_ascii=false`, trailing
  newline, server UUIDv4 `id`, ISO UTC `submitted_at`, key order preserved);
  written via `O_APPEND` in one write under a per-session in-process asyncio
  lock (quota check + append serialized in one off-event-loop worker call; no
  partial/interleaved lines). A torn unterminated trailing line from a crash is
  terminated before the new line is appended, preserving prior bytes and
  physical line numbers; existing lines are never rewritten.
- **Quotas (atomic under the per-session lock):** max `1000` valid records per
  collection file and max `5 MiB` (`5 * 1024 * 1024` bytes) total across all
  `.jsonl` files in `data/session-storage/<session-id>/`; exceeded appends
  return `413 storage_quota_exceeded` without writing. Exact boundary is
  inclusive (1000th record and exact 5 MiB succeed; next fails). Cleanup removes
  the session folder and frees the quota.
- **Read:** scans collection files in deterministic sorted order within a
  `5 MiB` read budget per GET; skips malformed/blank/unparseable lines and a
  torn trailing line while retaining physical 1-based line numbers; returns all
  existing `.jsonl` collections sorted by name with valid `record_count`,
  `size_bytes`, and `updated_at` (or `null`), records newest-first
  (`submitted_at` desc, then collection name desc, then line desc), and
  `total_records`/`truncated` per contract (filtered total; unread budget data
  sets `truncated: true` and makes `total_records` a lower bound). Missing
  storage/session folder returns `200` empty; unsafe storage returns generic
  `500`. Read responses and all data-endpoint errors include
  `Cache-Control: no-store`.
- **Accepted demo risk (P2 #5):** the contract explicitly sets no cap on the
  number of collections other than total 5 MiB storage and slug rules. An
  unauthenticated public POST with a public session UUID could create many tiny
  `.jsonl` files (collection-selector/UI/read-scan cost). We do not add a
  contract-deviating cap; the read scan is bounded by the 5 MiB budget and
  `GET /data` latency/response for 150 tiny collections is covered by tests.
- **Publish/cleanup isolation:** publishing swaps only `staging/<id>/` →
  `published/<id>/` and never copies, clears, or modifies
  `session-storage/<id>/`; `/p/<id>/` never serves storage. `clean_files`
  removes `data/session-storage/<id>/` alongside workspace/staging/backups
  (under the same per-session data lock as appends); final `DELETE` residual
  best-effort cleanup also includes it. `delete_failed` leaves whatever remains
  visible to GET (200) while public POST returns `404 session_not_found`; retry
  cleanup removes the rest. GET during `deleting`/`delete_ready`/`delete_failed`
  returns `200` with remaining/empty storage; after final `DELETE` both data
  endpoints return `404 session_not_found`.
- **Local dev compose/fallback:** `backend/docker-compose.yml` adds the named
  volume `atoms-backend-session-storage` (`atoms-backend-16-session-storage`)
  mounted at `/data/session-storage` on the API only; the worker still mounts
  only workspaces/staging. On first local-compose run Docker creates a fresh
  named-volume mountpoint as `root:root 0755`; the API's root-uid process
  safely tightens that backend-owned `session-storage` root to `0700` on the
  first GET/POST (then creates `0700` session dirs/`0600` files), so data APIs
  do not 500 on a fresh volume. A bare host API process must have a writable
  `ATOMS_BACKEND_DATA_DIR` configured explicitly for dev (the `settings.py`
  default `/opt/atoms-demo/data` is not writable on a normal dev host); the
  store uses that directory directly with the host process uid/gid `0700`/`0600`
  and can create `session-storage/` under it as `0700`. For host bind mounts
  operators can also pre-create the directory with `install -d -m 700`. The
  production `ops/compose.yaml` already mounts the full data dir on the API and
  must keep it root-owned `0700`/`0600` (`session-storage` created/maintained
  by the root API process); no ops change is made by #62. Ops batch deploy
  should verify `data/session-storage` is root:root `0700` and files `0600` on
  Linux, and that the worker container cannot see it.

### Public submit API `POST /api/public/sessions/{id}/data/{collection}`

- **Strict processing order:** (1) collection slug syntax (`400 invalid_request`,
  before any Redis/DB work; invalid slugs do not consume rate budget) →
  (2) trusted client IP + Redis fixed-window rate check/increment (all attempts
  reaching this step count, including later-invalid/oversized/quota/
  unknown-session ones; `429 rate_limited` with `Retry-After` or fail-closed
  `503 service_unavailable`) → (3) session exists and is not in
  `deleting`/`delete_ready`/`delete_failed` (`404 session_not_found`) →
  (4) raw body ≤16 KiB (`413 payload_too_large` before parsing), Content-Type
  `application/json` with optional UTF-8 charset, strict JSON object (not
  array/null/primitive; duplicate keys at any nesting level, `NaN`/`Infinity`/
  `-Infinity`/non-finite numbers, unpaired UTF-16 surrogates, invalid UTF-8 →
  `400 invalid_request`; ≤50 top-level keys; nesting depth ≤4 with top-level
  object = depth 1; compact serialized `data` ≤8 KiB) → (5) atomic quota check +
  path-safe append (re-checks session status under the storage lock) →
  (6) `201 {"ok":true,"id":"<uuid>","collection":"<slug>","submitted_at":"<ISO UTC>"}`
  with `Cache-Control: no-store`. Malformed/duplicate/NaN/surrogate/oversized
  JSON never returns 500. Data path matching normalizes optional trailing
  slashes so redirects, middleware `413`, and error responses also carry
  `Cache-Control: no-store`. Public data POST bodies are read as a bounded
  stream after the strict order checks, so bodies over `16 KiB` abort with
  `413 payload_too_large` immediately rather than buffering up to the global
  `1 MiB` middleware limit (a declared `Content-Length` >1 MiB may still be
  rejected earlier by the global middleware with `413 payload_too_large` and
  no-store, as allowed by the contract).
- **Errors:** `400 invalid_request`, `404 session_not_found`, `413
  payload_too_large`, `413 storage_quota_exceeded`, `429 rate_limited` + numeric
  `Retry-After` (ceil seconds until next aligned window, at least 1),
  `503 service_unavailable`, `500 internal_error`. Error messages are generic;
  no submitted values, PII, raw IPs, or server paths appear in errors, logs,
  messages, turns, or WebSocket frames. Data is never placed in URLs. Tested
  with caplog/WS/messages/turns capture.

### Trusted client IP + Redis rate limiter

- **Env:** canonical `ATOMS_BACKEND_TRUSTED_PROXY_CIDRS` — comma-separated
  IPv4/IPv6 CIDRs, whitespace trimmed; a single CIDR is allowed; empty/unset
  means no trusted proxy and the direct ASGI peer (`request.client.host`) is
  used. Production expected: `172.30.0.2/32` on the dedicated internal
  `api-proxy` network `172.30.0.0/24` (proxy static `172.30.0.2`, backend
  static `172.30.0.3`); Ops #63 (`ops/compose.yaml`, `ops/proxy/Caddyfile`)
  already pins this network/IPs, sets `ATOMS_BACKEND_TRUSTED_PROXY_CIDRS`
  default `172.30.0.2/32`, and makes Caddy overwrite/strip inbound
  `X-Real-IP`/`X-Forwarded-For`/`Forwarded` while setting
  `X-Real-IP {remote_host}` on `/api/*`. Local/dev/tests leave it unset (peer
  IP only). No Ops changes are made by #62; if Ops changes the subnet/IPs this
  env must match. Malformed CIDR entries are ignored and never trusted
  (fail-closed); if the configured proxy entry is malformed the allowlist ends
  up empty, so `X-Real-IP` trust is disabled and requests fall back to the
  proxy peer IP (sharing its budget and potentially causing spurious 429s). A
  safe generic warning with no raw config values or IPs is logged once per
  malformed config value; valid sibling entries in a comma list remain
  trusted.
- **Resolution** (`services/trusted_proxy.py`): trust `X-Real-IP` only when the
  direct ASGI peer is inside the configured allowlist; require exactly one
  header value that is a single literal IPv4/IPv6 address (missing, malformed,
  comma-list, duplicate header, or port-bearing values fall back to the peer
  IP); never parse `X-Forwarded-For` or `Forwarded`; spoofed headers from
  untrusted peers are ignored. `atoms_backend/__main__.py` passes
  `proxy_headers=False` to uvicorn so uvicorn never rewrites the ASGI peer from
  proxy headers.
- **Limiter** (`services/data_rate_limit.py`): Redis fixed window aligned to
  Unix epoch minutes (60 s). Two counters are atomically incremented via a Lua
  script that always sets/repairs TTL (`120 s` ≈ 2 windows) on every key:
  - `ratelimit:data:<canonical-session>:<canonical-client-ip>:<window>` —
    contract budget `60`/min per (client IP, session); malformed session path
    components use the bounded `invalid` bucket.
  - `ratelimit:data-ip:<canonical-client-ip>:<window>` — global per-IP hard cap
    default `300`/min (bounds random-session-UUID key cardinality and DB-404
    floods). The global bucket increments first; once it exceeds its limit the
    attempt is denied without creating/incrementing a per-session key, so an IP
    can create at most the global cap's worth of new session keys per window;
    every key expires.
  Every attempt reaching step 2 counts (including invalid-body/oversized/
  quota/unknown-session attempts). All limiter failures (connection refused,
  timeout with bounded wait, invalid response) fail closed with
  `503 service_unavailable`; raw IPs/Redis details are never logged or
  returned. Limiter state lives in Redis (production Ops uses `--appendonly
  yes`), so counters survive API restarts/window resets; tests cover fresh
  limiter instances, TTLs, atomic concurrency, global cap/key cardinality, and
  spoofed headers. Optional tuning envs:
  `ATOMS_BACKEND_DATA_RATE_LIMIT_PER_MINUTE` (default 60) and
  `ATOMS_BACKEND_DATA_GLOBAL_RATE_LIMIT_PER_MINUTE` (default 300).

### Console read API `GET /api/sessions/{id}/data`

- Query `collection=<slug>` (optional; invalid → `400 invalid_request`) and
  `limit=<int 1..500>` default `200` (invalid/out of range/duplicate → `400
  invalid_request`). Response `{collections, records, total_records, truncated}`;
  `collections` is always all existing `.jsonl` files sorted by name (regardless
  of filter); `records` contains physical 1-based `line`, `id`, `submitted_at`,
  `data`, `collection`, `file`; `total_records` is the matching filtered count
  within the read budget (not the all-collections summary total);
  `truncated` is true when more matching records exist than returned (limit or
  read cap/unread budget data). Unknown session/UUID → `404 session_not_found`;
  storage path-safety/internal errors → safe `500 internal_error`; responses
  carry `Cache-Control: no-store`. Under the frozen #79/#81 login contract the
  console data read API (`GET /api/sessions/{id}/data`) requires a logged-in
  `atoms_session` cookie; the public write endpoint
  `POST /api/public/sessions/{id}/data/{collection}` and published `/p/<id>/`
  sites remain unauthenticated (shared console workspace, not per-account
  private; the public helper never embeds/displays a read URL; no values are
  logged).
- Data is read-only in console v1 (no edit/delete record API). Frontend #64 Data
  tab consumes this endpoint; backend tests verify filtered totals, all-
  collections summary, ordering, line numbers, malformed/torn skipping, limit/
  truncation, 5 MiB budget, deletion states, final 404, `no-store`, and
  no-PII logging.

### Template helper + worker guidance

- `templates/site-starter/src/lib/atomsData.js` exports
  `submitFormData(collection, data)`:
  - Validates the collection slug and JSON-object payload; resolves the
    session UUID from `window.location.pathname` with exact regex
    `^/p/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/`
    (not naive splitting), else dev fallback `import.meta.env.VITE_SESSION_ID`,
    else throws a clear Error.
  - Sends one root-relative `POST /api/public/sessions/<uuid>/data/<collection>`
    with `Content-Type: application/json` and JSON body; no retries/unbounded
    loops; returns the parsed 201 `{ok,id,collection,submitted_at}` envelope or
    throws an `Error` with `status`/`code`/`message` from the contract error
    envelope for non-201, malformed responses, and network failures.
  - Note: the repository root `.gitignore` has a broad Python `lib/` ignore
    pattern; `templates/site-starter/src/lib/atomsData.js` is explicitly
    force-tracked (`git add -f`) so it ships in the template.
- Template docs (`templates/site-starter/README.md`) show a success/error form
  UI pattern, `VITE_SESSION_ID` dev fallback, legacy workspace copy guidance,
  and the `pnpm test` command. JS tests use Node's built-in test runner
  (`tests/atomsData.test.mjs`) covering pathname regex/dev fallback, root-
  relative URL selection, 201 parsing, 400/404/413/429/500/network/malformed
  errors, slug/data validation, and single-fetch/no-retry behavior.
- **Always-on worker prompt prefix** (`worker/isolation.py`,
  `DATA_STORAGE_GUIDANCE`) is appended to both planning and execution prompts:
  when requirements involve storing data (forms/contact/signup/newsletter/
  order/feedback etc.), build forms using the trusted
  `src/lib/atomsData.js` helper (`submitFormData(collection, data)`) or the same
  root-relative `POST /api/public/sessions/<session-id>/data/<collection>` with a
  clear lowercase slug (e.g. `submissions`), show success/error feedback, never
  rely on `localStorage`-only/`mailto:`-only/custom backend, never write storage
  files directly, render values as plain text only (never HTML/`innerHTML`),
  do not add storage when not needed, mention the console Data tab in the final
  answer, and for legacy workspaces (which have no helper and cannot read the
  site-starter template from the worker) create the helper or use the inline
  root-relative fetch shape in the prompt: extract the session UUID from
  `window.location.pathname` using regex
  `^/p/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/` with
  `import.meta.env.VITE_SESSION_ID` dev fallback, then POST JSON with
  `Content-Type: application/json`. Existing
  #57 plan-first/read-only/propose_plan/progress/activity/WS behavior is
  unchanged; no plugin asset/plugin hash/Dockerfile asset packaging change was
  needed (only prompt text and the template helper changed). Real-SDK fake-SSE
  prompt-capture tests assert the guidance reaches planning and execution
  prompts; unit tests assert prefix content/order and template/legacy docs.

### New-submission notification settings (issue #140; issue #162)

- `GET/PUT /api/sessions/{id}/notifications` persists per-session notification settings (`session_notification_settings`) for **webhooks** and **email** only, plus computed `available` flags (`{webhook: true, email: ...}`). Telegram support was removed in issue #162: there is no availability flag, validation, env var, response key, delivery path, log channel, or error message for it. A legacy `telegram` extra key in `PUT` is ignored (only `webhooks`/`email` are validated and persisted; existing raw-JSON cleanliness rules still apply to the whole body), and `notification_channel_unavailable` reports the email-only message `Email notifications are not configured on this deployment.`.
- Delivery is in-process async best-effort after a successful public `201` only: enabled HTTPS webhooks (SSRF-blocked, timeout 5 s, max 3 attempts, backoff 0.5 s/2 s) and enabled email when SMTP is configured (plain-text, timeout 10 s, max 3 attempts, same backoff), bounded to ≤10 active units with isolated failures; failures/timeouts/retries never delay, change, or roll back the `201` or stored record. Logs contain only sanitized channel/attempt/outcome/status summaries (no PII, URLs, recipients, or credentials). SMTP configuration uses the contract env names `ATOMS_SMTP_*` (no `ATOMS_BACKEND_` prefix; webhooks need no env).
- No migration was added for issue #162; the historical migration file is untouched and Alembic head remains `a3c9e5f7b2d4`. The existing `session_notification_settings` table keeps its legacy `telegram_enabled`/`telegram_chat_ids` columns as unmapped compatibility artifacts: database NOT NULL server defaults (`false`/`[]`) satisfy ORM inserts, updates preserve any legacy stored values, and the backend never reads, returns, or acts on them, so re-enabling later needs no schema change.

## Share kit and QR endpoint precedence (issue #138)

The backend implements the frozen share kit contract: publish normalizes staged
`index.html` share/SEO metadata and fallback assets
(`atoms_backend/assets/share-card.png` 1200x630 and `favicon.svg`), and exposes
authenticated, read-only, `Cache-Control: no-store` endpoints
`GET /api/sessions/{id}/share` and `GET /api/sessions/{id}/share/qr`.

`GET /api/sessions/{id}/share/qr` validates errors in this exact order (PO
confirmed on issue #138; no implementation change was made for this
clarification):

1. Authentication -> `401 not_authenticated`.
2. Session existence and canonical session id -> `404 session_not_found`, even
   when the query string is invalid (unknown or malformed session id always
   wins over query validation).
3. Query validation -> `400 invalid_request` for invalid `format` (allowed
   `png` default, `svg`), invalid/non-integer/out-of-range `size` (integer
   128-1024, default `512`), or duplicate `route`/`format`/`size` parameters.
   An existing unpublished session with an invalid `format`/`size` returns
   `400`, not `409`.
4. Availability and route selection -> `409 share_unavailable` with the exact
   message `The published site or selected route is not available.` for a
   valid query when the session is unpublished/offline/deleting or the
   selected route is unknown/removed. `route` is trimmed and must exactly
   match a current `urls[].name`; omitted/empty selects the default session
   UUID.
5. Success -> `200 image/png` (default) or `image/svg+xml` for a published
   online default route or current custom alias, encoding the exact absolute
   selected share URL with a trailing slash.

Focused tests: `uv run pytest -q tests/test_share_metadata.py
tests/test_share_api.py tests/test_share_qr.py`. `tests/test_share_qr.py`
covers unknown/malformed sessions with invalid queries -> `404`, existing
unpublished sessions with invalid `format`/`size` or duplicate
`route`/`format`/`size` params -> `400`, valid-query
unpublished/offline/deleting/unknown/removed-alias requests -> `409` with the
exact envelope, and published default/alias PNG/SVG responses
including dimensions, headers, and exact-URL matrix proof.

Ops verification notes (authenticated `atoms_session` cookie; every share/QR
response, including errors, must carry `Cache-Control: no-store`):

- Unknown session with invalid query:
  `GET /api/sessions/00000000-0000-4000-8000-000000000000/share/qr?format=jpg`
  (or `?size=127`) -> `404` envelope
  `{"error":{"code":"session_not_found","message":"Session not found."}}`;
  the same 404 applies to a malformed session id.
- Existing unpublished session with invalid format/size or duplicate
  `route`/`format`/`size` params:
  `GET /api/sessions/<unpublished-id>/share/qr?format=jpg`, `?size=127`, or
  `?format=png&format=svg` -> `400` envelope
  `{"error":{"code":"invalid_request","message":"The request is invalid."}}`.
- Existing unpublished/offline/deleting session, or published session with an
  unknown/removed alias, using a valid query:
  `GET /api/sessions/<unpublished-id>/share/qr` or
  `GET /api/sessions/<published-id>/share/qr?route=missing` -> `409` envelope
  `{"error":{"code":"share_unavailable","message":"The published site or selected route is not available."}}`.
- Published online session default route or alias:
  `GET /api/sessions/<published-id>/share/qr?route=<alias>&format=png&size=512`
  and `?format=svg&size=320` -> `200` with `Content-Type: image/png` or
  `image/svg+xml`, `Cache-Control: no-store`,
  `Content-Disposition: inline; filename="qr-<name>.<ext>"`, PNG exactly
  `size`x`size`, and SVG intrinsic `size`x`size`; surrounding whitespace in
  `route` trims to the same alias.
- `GET /api/sessions/<id>/share` returns `200` with `published:false`,
  `urls:[]`, and null metadata for never-published/offline/deletion statuses;
  when published and online it returns normalized metadata plus custom aliases
  in saved order followed by the default route. Unknown/malformed ids -> `404`;
  missing authentication -> `401` with `Cache-Control: no-store`.

## Simple login gate (issue #81)

The frozen contract ([`docs/API_CONTRACT.md`](../docs/API_CONTRACT.md)
Authentication section) requires a simple login for the console and every
non-public `/api/*` HTTP/WebSocket route. Backend implementation:

- **Users file:** `backend/auth_users.json` (exact JSON shape
  `{"users": [{"username": "<name>", "password_hash": "<hash>"}]}`). The
  committed seeded file contains exactly one user, username `tester`, with its
  password hash only; no plaintext password or `username/password` pair is
  committed, logged, echoed, or documented anywhere. `username` must be a
  non-empty UTF-8 string ≤128 chars and unique; each `password_hash` must be
  the exact format `pbkdf2_sha256$<iterations>$<salt_b64>$<hash_b64>`
  (PBKDF2-HMAC-SHA256, decimal iterations ≥600000, random salt ≥16 bytes,
  derived key ≥32 bytes, standard canonical base64). An empty `users` list is
  valid (nobody can log in). A missing/unreadable file, invalid JSON/shape,
  duplicate username, or unsupported hash parameters is a configuration error
  mapped to `503 service_unavailable` on login with one safe log reason code
  (`Authentication configuration error (...)`); file contents, usernames,
  hashes, passwords, and submitted values are never logged or returned. The
  file is read and validated on **every login**, so edits take effect
  immediately; it is never served by static/API routes.
- **Path/env:** `ATOMS_BACKEND_AUTH_USERS_FILE` overrides the users file. The
  default is `backend/auth_users.json` (resolved from the backend package
  directory, equivalent to repo-root `backend/auth_users.json`; in the
  production release/image layout `/app/backend/auth_users.json`, and in
  `backend/Dockerfile`'s `/app/src` layout `/app/src/auth_users.json`). An
  absolute override is used as-is; a relative override resolves against the
  repository root (`REPO_ROOT`). No new third-party dependency, `uv.lock` /
  `pyproject.toml` change, or DB migration is needed.
- **Hash helper / adding accounts out of band:** use the pure stdlib helper
  `atoms_backend.services.auth.hash_password(password)` (defaults: 600000
  iterations, random 16-byte salt, 32-byte derived key, standard base64). For
  example, run from `backend/` and paste only the printed hash into a new
  `users` entry (never commit or shell-echo the plaintext):
  ```bash
  cd backend
  uv run python -c 'import getpass; from atoms_backend.services.auth import hash_password; print(hash_password(getpass.getpass("Password: ")))'
  ```
  Verification uses `hashlib.pbkdf2_hmac` + `hmac.compare_digest`; unknown user
  and wrong password return the identical `401 invalid_credentials` envelope
  (`Invalid username or password.`) with no cookie.
- **Endpoints:** `POST /api/auth/login` validates the JSON body first (`400
  invalid_request` for malformed/non-object/required non-empty strings/username
  >128/password >256; extra fields ignored; values never echoed), then applies
  the per-client-IP Redis fixed-window rate limit (max 20 body-valid attempts
  per IP per 60 s, key `ratelimit:auth:login:<ip>:<window>`, TTL 120 s ≈2
  windows, using the same trusted-proxy `X-Real-IP` rule and ignoring
  `X-Forwarded-For`; over budget → `429 rate_limited` + `Retry-After` with no
  password check; Redis unavailable → fail-closed `503`), then loads/validates
  the users file (`503` on config error) and verifies the password. Success
  generates a random ≥256-bit opaque token (`secrets.token_urlsafe(32)`), stores
  Redis `auth:session:<sha256hex(token)> = username` with `EX 604800` (7 days,
  fixed TTL, no sliding refresh), sets `Set-Cookie: atoms_session=<token>;
  Path=/; HttpOnly; SameSite=Lax; Max-Age=604800` plus `; Secure` exactly when
  `ATOMS_BACKEND_ENVIRONMENT=production` (omitted in local/dev/test), and
  returns `200 {"user":{"username":"<name>"}}` with `Cache-Control: no-store`.
  `POST /api/auth/logout` requires no auth; if an `atoms_session` cookie token
  is present it deletes its hashed Redis key (Redis unavailable → `503` and the
  cookie is **not** cleared), otherwise/on success returns `204` clearing the
  cookie (`atoms_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0`, plus
  `Secure` in production), idempotent for missing/invalid/logged-out cookies.
  `GET /api/auth/me` returns `200 {"user":{"username":"..."}}` for a valid
  Redis session and `401 not_authenticated` (`Authentication required.`) for
  missing/invalid/expired/logged-out cookies without touching Redis when no
  cookie is present; Redis errors return fail-closed `503 service_unavailable`.
  All `/api/auth/*` responses (success/error/404/405/503) carry
  `Cache-Control: no-store`; login/logout/me never log passwords, hashes,
  cookies, or tokens. Session usernames are trusted from the Redis session
  value (accounts are not isolated per user; valid cookie Redis session → user).
- **Fail-closed middleware (HTTP + WebSocket):** `AuthMiddleware` is the
  outermost ASGI middleware scoped only to `/api/*` (non-API routes `/p/<id>/`,
  `/internal/*`, console shell/assets are untouched). Every `/api/*` HTTP
  request (any method) and every `/api/*` WebSocket upgrade requires a valid
  `atoms_session` Redis session. Unauthenticated/invalid/expired requests get
  `401 not_authenticated` (`{"error":{"code":"not_authenticated","message":
  "Authentication required."}}`) with `Cache-Control: no-store` **before**
  route matching, handlers, body reads, DB access, or worker side effects; Redis
  errors fail closed as `503 service_unavailable`. The exact public allowlist is
  `GET /api/health`, `POST /api/auth/login`, `POST /api/auth/logout`,
  `GET /api/auth/me`, and `POST /api/public/sessions/{id}/data/{collection}`
  matching canonical `^/api/public/sessions/[^/]+/data/[^/]+$` (POST only).
  Allowlist matching requires the canonical request path: duplicate slashes,
  dot segments, trailing slashes (except the allowed canonical paths),
  percent-encoded tricks, backslashes, and non-canonical/ambiguous paths are
  never allowlisted and instead require authentication, so `/api//sessions`,
  `/api/health/../sessions`, `/api/public/../sessions`, `/api/auth/login/`,
  encoded `%2e`/`%2f` variants, and method variants (`HEAD`/`OPTIONS`/etc.)
  cannot bypass the gate or obtain route data. Unauthenticated WebSocket
  upgrades are denied before `accept()` with HTTP `401` + the same JSON
  envelope via the `websocket.http.response` denial extension (close code
  `1008` fallback when the denial response cannot be sent), and never receive
  frames/snapshots; authenticated WS behavior is unchanged. Protected REST
  endpoints and WebSocket behave unchanged when authenticated; public
  `GET /api/health` and public data POST keep their existing behavior (rate
  limits, validation, storage, no-store) without a cookie.
- **Tests/secret handling:** `tests/conftest.py` enables auth with a temp users
  file generated at runtime with a random test password and seeds a synthetic
  Redis session token for existing tests via test-only helpers; production
  middleware/routes stay enabled and fail-closed. New tests cover seeded-file
  format (hash only), hash helper round-trip/compare_digest, users-file
  validation/config 503 safe logs, login/rate-limit/trusted-proxy/Redis-down,
  cookies (dev vs production `Secure`), logout revocation/idempotency/Redis-down,
  `/me` states, protected REST, canonical-path/method/encoded bypass matrix,
  unauthenticated WebSocket denial before accept + fallback `1008`, authenticated
  WS, unchanged public health/data POST, `/internal/*`, and no secrets in
  logs/errors/responses. Unit/API tests never hardcode the seeded password.
- **Hardening follow-ups (issue #85):**
  - Unknown usernames run the same PBKDF2-HMAC-SHA256 + `hmac.compare_digest`
    verification path as a known user with wrong password, using non-secret
    dummy salt/digest parameters matched to a configured credential's
    iterations/salt length/derived-key length (or the default 600000/16/32
    policy for an empty users file). For heterogeneous users files, the dummy
    parameters come from the dominant `(iterations, salt length, derived-key
    length)` tuple across entries (deterministic ties pick highest iterations
    and lengths, independent of file order) rather than only the first entry;
    one dummy verification cannot exactly match multiple distinct parameter
    classes, so unknown-user cost tracks the dominant account class and the
    current/seeded uniform 600000/16/32 file is unchanged. The result is always
    rejected, so login timing no longer reveals username existence while
    status/body/headers, rate-limit accounting, and no-secret logging stay
    identical. Timing tests use alternating in-process and HTTP samples and
    assert a wide `0.25..4.0x` unknown/known-wrong median ratio (and >=5 ms
    medians at the API level); the old early return was `<0.1 ms`.
  - Iteration parsing is bounded before `int()`/PBKDF2: decimal digits only,
    max 7 digits, `MIN_PBKDF2_ITERATIONS=600000` and
    `MAX_PBKDF2_ITERATIONS=5000000` (current hashes use 600000; the 5M cap
    keeps hardening headroom while preventing a malformed/huge config from
    pinning the event loop), with `ValueError`/`OverflowError` mapped to a safe
    `AuthConfigError` reason and `503 service_unavailable` + `no-store` (never
    `500`, never config/hash/password leakage). `hash_password` enforces the
    same upper bound.
  - Unexpected 500 responses on `/api/auth/*` now include
    `Cache-Control: no-store` from the outer `ServerErrorMiddleware` error
    handler path (unhandled route/middleware/dependency exceptions) without
    exposing stack/details or changing non-auth/data behavior or explicit auth
    error headers.
  - `AuthMiddleware` path classification and allowlist matching consider ASGI
    `root_path` with Starlette's route-relative path semantics (both
    root-prefixed and already-stripped scope paths work; lookalikes,
    double-prefix, noncanonical/encoded variants stay fail-closed; HTTP and WS
    behavior is unchanged for the frozen `root_path=""` deployment). The shared
    `web/request_paths.py` classifier now also makes data-endpoint
    classification (`/api/sessions/<id>/data` and
    `/api/public/sessions/<id>/data/<collection>`) `root_path`-aware for
    `DataNoStoreMiddleware`, error-handler headers, and body-limit no-store/
    public-submit classification; non-empty root_path data responses keep
    `Cache-Control: no-store` with no auth/allowlist changes and the frozen
    `root_path=""` deployment behavior is unchanged.
  - Unhandled-500 tests assert application loggers emit no marker, secret,
    password/hash/token, or handler traceback and that HTTP responses stay
    generic/no-secret. Starlette `ServerErrorMiddleware` re-raises after
    sending the generic handler response, so a live uvicorn server logs the
    traceback at its own server layer (expected; the server log still carries
    no credentials), which the test comment/clarity now documents explicitly.
- **Ops deploy notes:** no DB migration/backup is required and no default
  compose/proxy/Caddyfile change is needed. The release image must contain the
  packaged `backend/auth_users.json` at `/app/backend/auth_users.json` (the Ops
  release tree copies `backend/` to `/app/backend`; verify it is present after
  build/deploy); `ATOMS_BACKEND_AUTH_USERS_FILE` can override the path if Ops
  prefers a different file location. Set `ATOMS_BACKEND_ENVIRONMENT=production`
  in production so session cookies carry `Secure` over HTTPS (Caddy TLS); keep
  the existing `ATOMS_BACKEND_TRUSTED_PROXY_CIDRS=172.30.0.2/32` so login rate
  limits key on the visitor IP from overwritten `X-Real-IP`. Public proxy must
  keep routing `/api/*` (including `/api/auth/*` and WebSocket upgrades) to the
  backend, leave `/p/<id>/` and console assets public, and keep `/internal/*`
  private/404. After deploy verify login → cookie → `GET /api/sessions` `200`,
  no-cookie protected `401`, logout `204` → old cookie `401`, `/api/auth/me`,
  redirect/login page flow, and that the public site/`POST /api/public/...`
  still work without login.

## Environment variables

All settings are defined in `atoms_backend/settings.py` and read with the
`ATOMS_BACKEND_` prefix from the environment or a local `.env` file (the worker
service deliberately does **not** load `.env`). See [`.env.example`](./.env.example).

| Variable | Default / example | Used by | Purpose |
|---|---|---|---|
| `ATOMS_BACKEND_HOST` | `127.0.0.1` | API | Uvicorn bind host |
| `ATOMS_BACKEND_PORT` | `8000` | API | Uvicorn port |
| `ATOMS_BACKEND_WORKERS_COUNT` | `1` | API | Uvicorn worker count (in-memory turn coordinator expects one process) |
| `ATOMS_BACKEND_RELOAD` | `false` | API | Uvicorn auto-reload |
| `ATOMS_BACKEND_ENVIRONMENT` | `dev` | API/worker | Environment name (`pytest` under tests); non-root worker fallback is refused outside dev/local/test values; `production` also adds `Secure` to the `atoms_session` cookie |
| `ATOMS_BACKEND_LOG_LEVEL` | `INFO` | API/worker | Log level |
| `ATOMS_BACKEND_DB_HOST` | `127.0.0.1` | API | PostgreSQL host |
| `ATOMS_BACKEND_DB_PORT` | `5432` | API | PostgreSQL port |
| `ATOMS_BACKEND_DB_USER` | `atoms_backend` | API | PostgreSQL user |
| `ATOMS_BACKEND_DB_PASS` | `atoms_backend` in `settings.py`; placeholder in `.env.example` | API | PostgreSQL password |
| `ATOMS_BACKEND_DB_BASE` | `atoms_backend` | API | PostgreSQL database (`atoms_backend_test` under tests) |
| `ATOMS_BACKEND_DB_ECHO` | `false` | API | SQLAlchemy SQL echo |
| `ATOMS_BACKEND_REDIS_HOST` | `127.0.0.1` | API | Redis host |
| `ATOMS_BACKEND_REDIS_PORT` | `6379` | API | Redis port |
| `ATOMS_BACKEND_REDIS_USER` | unset | API | Optional Redis ACL user |
| `ATOMS_BACKEND_REDIS_PASS` | unset | API | Optional Redis password |
| `ATOMS_BACKEND_REDIS_BASE` | unset | API | Optional Redis logical database index |
| `ATOMS_BACKEND_DATA_DIR` | `/opt/atoms-demo/data` | API/worker | Persistent data root (`workspaces/`, `staging/`, `published/`, backend-only `session-storage/`) |
| `ATOMS_BACKEND_TEMPLATE_DIR` | repo `templates/site-starter/` | API | Site starter template copied on session creation (container example: `/app/templates/site-starter`) |
| `ATOMS_BACKEND_AUTH_USERS_FILE` | repo `backend/auth_users.json` (image `/app/backend/auth_users.json`) | API | Login-gate users file (hash-only JSON; read on every login); relative override resolves against repo root; no plaintext passwords committed |
| `ATOMS_BACKEND_DEEPSEEK_API_KEY` | unset/empty | API only | Real DeepSeek API key; never passed to worker or logs; no default secret |
| `ATOMS_BACKEND_DEEPSEEK_MODEL` | `deepseek-flash` | API/worker | Harness model id (verified against DeepSeek `GET /models` on 2026-12-18: `deepseek-flash`, `deepseek-v4-pro`; Ops compose uses `deepseek-flash`) |
| `ATOMS_BACKEND_DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | API | OpenAI-compatible upstream base |
| `ATOMS_BACKEND_DEEPSEEK_ANTHROPIC_BASE_URL` | unset (derives `<base>/anthropic`) | API | Anthropic-compatible Messages upstream base |
| `ATOMS_BACKEND_MAX_CONCURRENT_TURNS` | `3` | API/worker | Global max `generating` turns; extra accepted turns stay `queued` FIFO |
| `ATOMS_BACKEND_MAX_REQUEST_BODY_BYTES` | `1048576` (1 MiB) | API | Request body limit (`413 payload_too_large`) for public `/api/*`, `/internal/worker/*`, and other paths; `/internal/llm/*` uses the separate limit below |
| `ATOMS_BACKEND_MAX_LLM_REQUEST_BODY_BYTES` | `16777216` (16 MiB) | API | Dedicated trusted internal model gateway body limit (`413 payload_too_large`) for `/internal/llm` and `/internal/llm/*` only; bounded `1..67108864` (64 MiB); default works with no env change; public API 1 MiB / public data POST 16 KiB / storage 5 MiB caps unchanged |
| `ATOMS_BACKEND_HARNESS_IDLE_TTL_SECONDS` | `300` | API/worker | Reserved idle-runtime TTL setting; current per-turn lifecycle exits the runtime immediately, so no idle runtimes accumulate |
| `ATOMS_BACKEND_TURN_TIMEOUT_SECONDS` | `900` | API/worker | Per-turn timeout (`timeout` error outcome) |
| `ATOMS_BACKEND_HARNESS_DURABLE_STATE_MAX_BYTES` | `1048576` (1 MiB) | Worker | Durable Harness transcript/subagent state bound (#94); before an execution turn, state above this bound is soft-reset to a fresh Harness session while DB history/plan/task context and workspace files are preserved; default works with no env change |
| `ATOMS_BACKEND_HARNESS_TMP_MAX_BYTES` | `8388608` (8 MiB) | Worker | `workspace/.dsh-home/tmp` spill bound (#94); `dsh-spill-*` artifacts are removed before/after turns and by startup/shutdown sweeps, and oldest non-spill tmp entries are pruned to this bound |
| `ATOMS_BACKEND_INTERNAL_TOKEN` | unset/empty (local placeholder in compose) | API/worker | Shared backend↔worker internal API token; internal endpoints fail closed when empty |
| `ATOMS_BACKEND_WORKER_TOKEN` | unset/empty (local placeholder in compose) | API/worker | Worker-scoped model gateway token; API injects the real DeepSeek key only after validating it |
| `ATOMS_BACKEND_WORKER_API_BASE_URL` | `http://127.0.0.1:8001` | API | Backend API → worker internal API base URL |
| `ATOMS_BACKEND_INTERNAL_API_BASE_URL` | `http://127.0.0.1:8000` | Worker | Worker → backend internal gateway base URL (Harness `base_url` = this + `/internal/llm/v1`) |
| `ATOMS_BACKEND_WORKER_HOST` | `127.0.0.1` | Worker | Worker uvicorn bind host (`0.0.0.0` in containers) |
| `ATOMS_BACKEND_WORKER_PORT` | `8001` | Worker | Worker uvicorn port |
| `ATOMS_BACKEND_PUBLIC_ORIGIN` | `https://atoms.treezh.com` | API | Published URL origin: `<origin>/p/<session-id>/` (trailing slashes stripped) |
| `ATOMS_BACKEND_PUBLISH_TIMEOUT_SECONDS` | `600` | API/worker | Bounded publish build timeout in seconds (`30..3600`); default 600 gives slow-network install margin; env override; worker kills the build process group on timeout; set the same value on API and worker |
| `ATOMS_BACKEND_PUBLISH_NPM_REGISTRY` | `https://registry.npmmirror.com` | Worker (publish subprocess only) | Publish-only npm registry mirror; validated http(s) URL without credentials/query/fragment; passed only to publish builds (preserves worker/agent env); no Ops env change required for the default. A non-default mirror must also be added to the worker service `environment` in `ops/compose.yaml` because the worker has no `env_file` (the API reads `/opt/atoms-demo/.env`, the worker does not) |
| `ATOMS_BACKEND_TRUSTED_PROXY_CIDRS` | unset/empty (production `172.30.0.2/32`) | API | Comma-separated IPv4/IPv6 CIDRs allowed to supply `X-Real-IP`; empty means peer IP only; production Ops #63 sets `172.30.0.2/32` on `api-proxy` `172.30.0.0/24`; malformed entries are ignored/never trusted (fail-closed) with a generic warning (no raw values/IPs) |
| `ATOMS_BACKEND_DATA_RATE_LIMIT_PER_MINUTE` | `60` | API | Fixed-window website-data submissions per (client IP, session) per contract |
| `ATOMS_BACKEND_DATA_GLOBAL_RATE_LIMIT_PER_MINUTE` | `300` | API | Global per-IP fixed-window website-data cap bounding random-session UUID/key-cardinality abuse |
| `ATOMS_SMTP_HOST` | unset/empty | API | Optional notification email SMTP host (contract env name, no `ATOMS_BACKEND_` prefix); email is available iff both `ATOMS_SMTP_HOST` and `ATOMS_SMTP_FROM` are set |
| `ATOMS_SMTP_PORT` | `587` | API | Optional notification email SMTP port |
| `ATOMS_SMTP_USERNAME` | unset/empty | API | Optional notification email SMTP auth username (never returned/logged) |
| `ATOMS_SMTP_PASSWORD` | unset/empty | API | Optional notification email SMTP auth password (never returned/logged) |
| `ATOMS_SMTP_FROM` | unset/empty | API | Optional notification email From address; required with `ATOMS_SMTP_HOST` for email availability |
| `ATOMS_SMTP_STARTTLS` | `true` | API | Optional notification email SMTP STARTTLS toggle |

The `ATOMS_BACKEND_DB_PASS` default inside `settings.py` is the template's local
development placeholder; do not use it outside local dev. No real `.env`,
secrets, or credentials are committed.

## Running the backend API and worker locally

`uv` manages Python and dependencies. The host system Python is not used.

```bash
cd backend
uv python install 3.12
uv sync
cp .env.example .env   # local only; .env is gitignored
# edit .env: set DB/Redis endpoints, a writable ATOMS_BACKEND_DATA_DIR for dev,
# ATOMS_BACKEND_DEEPSEEK_API_KEY, and non-placeholder internal tokens.
# You can leave ATOMS_BACKEND_TEMPLATE_DIR unset (repo default).
```

Start PostgreSQL 16 and Redis 7 on loopback (for example `docker compose up -d
--wait db redis`, or native servers on private ports) and run migrations:

```bash
uv run alembic upgrade head
```

Run the API:

```bash
uv run uvicorn atoms_backend.web.application:get_app --factory --host 127.0.0.1 --port 8000
```

Run the worker in a second shell with only the settings it needs (never DB,
Redis, or the real DeepSeek key):

```bash
cd backend
export ATOMS_BACKEND_DATA_DIR=/path/to/same/data
export ATOMS_BACKEND_WORKER_HOST=127.0.0.1
export ATOMS_BACKEND_WORKER_PORT=8001
export ATOMS_BACKEND_INTERNAL_API_BASE_URL=http://127.0.0.1:8000
export ATOMS_BACKEND_INTERNAL_TOKEN='<same internal token as API>'
export ATOMS_BACKEND_WORKER_TOKEN='<same worker token as API>'
export ATOMS_BACKEND_DEEPSEEK_MODEL=deepseek-flash
export ATOMS_BACKEND_PUBLISH_TIMEOUT_SECONDS=600
# Local publish builds use the real Node 26 + pnpm 12 toolchain on PATH
# (production images already provide Node/pnpm). Publish builds reuse the
# per-session Harness pnpm store/cache under workspaces/<id>/.dsh-home
# automatically, so no PNPM_STORE_DIR/XDG_* override is needed; override the
# publish-only mirror with ATOMS_BACKEND_PUBLISH_NPM_REGISTRY if required:
#   export PATH=/tmp/atoms-tools/node/bin:/tmp/atoms-tools/pnpm/bin:$PATH
#   export ATOMS_BACKEND_PUBLISH_NPM_REGISTRY=https://registry.npmmirror.com
uv run python -m atoms_backend.worker
```

The worker forces uvicorn's standard `asyncio` event loop (`loop="asyncio"`), not
`uvloop`, because `uvloop` rejects the `user`/`group`/`extra_groups` subprocess
kwargs needed for per-session uid confinement of Harness/turn/publish children.
The API entrypoint is unchanged.

For a local end-to-end publish, also set `ATOMS_BACKEND_PUBLIC_ORIGIN` and a
writable `ATOMS_BACKEND_DATA_DIR` on the API, then `POST /api/sessions/{id}/publish`
and inspect `<data>/published/<id>/index.html` and
`<data>/workspaces/<id>/publish.json`.

On macOS or a non-root host the worker cannot drop per-session uids/chown; in
`dev`/`local`/`test`/`pytest` environments it uses the documented **non-root
dev fallback** (current user, 0700 dirs, minimal child env) and logs a prominent
warning that per-session isolation/staging protection are disabled. Outside
those development environments the non-root fallback is refused, so a
production misconfiguration cannot silently drop confinement. Every
Harness/agent/tool process is still a separate worker-side child with a scrubbed
environ and workspace-local `DSH_HOME`; the Linux/ECS container is where
per-session uid isolation is actually enforced and must be verified by Ops.

## DeepSeek Harness integration

`deepseek-harness-sdk==0.3.0rc2` is a new dependency (`uv.lock` updated). The
adapter is implemented in `atoms_backend/worker/harness_child.py`:

- **Launch**: `DeepSeekHarness(dsh_home=<workspace>/.dsh-home,
  cwd=<workspace>, provider="deepseek-official",
  model=<ATOMS_BACKEND_DEEPSEEK_MODEL>,
  base_url=<internal gateway>/internal/llm/v1, api_key=<worker gateway token>)`
  for execution turns. Planning turns use the same call against the real
  workspace with a disposable system-temp `dsh_home` (or against a disposable
  workspace copy owned by the session uid when the root supervisor owns the
  fresh workspace), so the real workspace is not mutated.
  The `dsh` runtime subprocess inherits only the scrubbed minimal environment
  (`PATH`, `HOME`, `TMPDIR`, `XDG_CACHE_HOME`, `LANG`, `LC_ALL`, `DSH_HOME`,
  `DEEPSEEK_BASE_URL`, `DEEPSEEK_API_KEY=<worker token>`); the real DeepSeek
  key never enters the worker process.
- **Session identity/resume**: the Atoms session UUID is used as the Harness
  session id. A per-session `.dsh-home/.atoms-session` marker selects
  `resume_session(session_id, {"permission_mode": "workspace-write"})` on later
  execution turns (repairing interrupted turns) with a fallback to
  `start_session` if the durable session is missing. Planning turns use a fresh
  disposable home/copy (removed after the child exits) and rely on the
  backend-composed task context for requirement history/plan context. The SDK
  `sdk` profile's default permission preset was observed to be
  `workspace-write`; resume pins it explicitly.
- **Runtime lifecycle**: one child process (and one `dsh` runtime) per turn; it
  exits after the turn, so idle runtimes are evicted immediately (`0` idle
  processes; `ATOMS_BACKEND_HARNESS_IDLE_TTL_SECONDS` is reserved for a future
  reusable-runtime design). At most 3 concurrent turns fit the 8 GiB host.
- **Streaming mapping (SDK 0.3.0rc2, verified locally against a fake upstream)**:
  the provider calls `POST <base>/messages` (Anthropic Messages API,
  `x-api-key` header) rather than `/chat/completions`; the internal gateway
  exposes both shapes and injects the real key. `Session.run()` is synchronous
  and streams durable notifications through `on_notification`:
  - `session.status` (`running`/`idle`), `session.event` with
    `event={"type":<event_type>,"data":{...}}` (session id in payload; the child
    subscribes to its own session's notifications). Observed event order for a
    tool-using turn is `step/start` → `assistant/message` (step 1) →
    `tool/call` → `tool/result` → `step/end` → `step/start` (step 2) →
    `assistant/message` → `step/end` → `turn/end`. Activity events carry an
    integer `turn` and `step` in `data`; the mapper validates
    `isinstance(step, int) and not isinstance(step, bool)` and skips activity
    lines with a missing/invalid step or `callId` safely (no turn failure).
  - `assistant/message`: `data={"turn":...,"step":...,"message":{...},"usage":{...},"stream":[...]}`.
    Stream entries include `{"type":"reasoning-chunks","index":0,"texts":[...]}`
    and `{"type":"text-chunks","index":1,"texts":[...]}` plus chunk/block
    entries and `tool-call-chunks`. All non-empty reasoning texts for that
    `assistant/message` step are concatenated in stream order, redacted and
    path-normalized as a whole (so a known secret or header split across
    streamed `reasoning-chunks.texts` elements is still redacted), then split
    into `thinking_delta` frames ≤4000 characters preserving order and all
    reasoning text (never truncated/dropped); after all reasoning chunks for
    that step the child emits one `thinking_end` for the step, before same-step
    `text-chunks` deltas (multiple `reasoning-chunks` entries in one message
    still yield one `thinking_end`). No reasoning chunks → no thinking frames
    and no `thinking_end`. Only `text-chunks` (and text chunk entries) map to
    existing `delta` → `assistant_delta`; `reasoning-chunks`,
    `tool-call-chunks`, reasoning/tool chunk block entries,
    `message.content` reasoning/tool blocks, and system messages are never
    mapped to `assistant_delta`.
  - `tool/call`: `data={"turn":1,"step":1,"callId":"toolu_probe_1","name":"read","arguments":"{\"file_path\": \"requirements.md\"}"}`.
    `arguments` is the raw model-produced JSON string (may be long); the child
    sanitizes/bounds it, uses `name` (fallback `"unknown"` when missing/empty),
    requires a non-empty `call_id` and valid step, and tracks
    `call_id → name` per child turn for result correlation.
  - `tool/result`: `data={"turn":1,"step":1,"message":{"role":"tool","source":{"kind":"tool","callId":"toolu_probe_1"},"toolCallId":"toolu_probe_1","content":[{"type":"text","text":"..."}],"isError":false},"error"?:{"name":"ToolArgsError","code":"INVALID_ARGS"},"meta"?:{...}}`.
    The child derives `call_id = message.toolCallId` when a non-empty string
    else `message.source.callId`; `name` from the earlier `tool/call` on the same
    turn (fallback `"unknown"`); `is_error = message.isError is True or
    bool(data.error)`; and `summary` by concatenating only `message.content`
    blocks that are dicts with `type == "text"` and string `text` (ignoring
    `meta`, non-text blocks, and raw `message`/`error` objects), collapsing
    whitespace. Missing/invalid step or call id skips the line safely.
  - Ordering/step semantics: `tool_call` always precedes its matching
    `tool_result`, activity frames follow Harness event order, and every
    activity frame for a turn precedes `assistant_message`/`turn_finished`.
    `step` is the Harness step number (opaque integer grouping metadata).
  - SDK delivery semantics: the Harness SDK forwards committed session events,
    not token-live fragments. Thinking chunks arrive as a burst when a step's
    model response settles, while `tool_call` arrives when the call is
    dispatched and `tool_result` when it completes. The child still emits and
    flushes each NDJSON line as its notification arrives (not buffered until
    turn end); the supervisor and backend engine stream them live.
  - Malformed/unknown notifications (non-dict payload, missing
    data/stream/texts/step/callId/content, non-string values, unknown event
    types) are tolerated silently and never fail the turn; existing
    `text-chunks` delta mapping and final result handling are unchanged.
  - **Bounds, redaction, and path normalization (issue #35)** — applied before
    truncation and shared by child and API via
    `atoms_backend/services/activity_sanitize.py`:
    - `arguments` ≤4000 chars including the `…[truncated]` marker (12 chars);
      `summary` ≤1000 chars including the marker, whitespace collapsed;
      `thinking_delta` frame text ≤4000 chars by splitting (no loss); tool
      `name` ≤200 and `call_id` ≤256 (truncated with the same marker).
    - Known secrets are replaced with `[redacted]`: the child's `secrets` tuple
      (`gateway_token`), plus idempotent linear scanners and token patterns for
      `Authorization` / `Proxy-Authorization` headers (quoted or unquoted
      key/value with single/double quotes, escaped quotes/backslashes, JSON
      object syntax, real multiline quoted values, and whitespace/newlines
      around the separator; any scheme — `Bearer`, `Basic`, `Token`, `Digest`,
      `AWS4-HMAC-SHA256`, custom schemes — redacts the **entire** header value
      including Digest parameters and folded continuation lines whether the
      fold starts after the scheme or after scheme parameters). JSON-quoted
      header keys with non-string JSON values (`null`, booleans, numbers,
      objects, arrays) are replaced with the quoted `"[redacted]"` so the JSON
      stays valid and following fields are preserved; string values preserve
      their quote style. Quoted-key Authorization with an unquoted
      Digest/Basic/Token value consumes through the end of the line (plus
      folded continuation lines) so parameters after commas are redacted; an
      existing `[redacted]` marker after a quoted key is preserved unchanged,
      keeping quoted-key summary sanitization idempotent. Standalone
      `Bearer <token>`, `sk-...` API keys, and unquoted credential values also
      consume folded continuation lines (a real newline or escaped JSON `\n`
      followed by indentation) so wrapped token tails are redacted whole, and
      unquoted credential values consume embedded quotes/apostrophes/escapes
      (`'`, `"`, `\"`, `\'`) through the true delimiter rather than stopping at
      an embedded quote. Quoted string contents are scoped and recursively
      sanitized by the credential scanner preserving their enclosing quotes in
      plain text; valid JSON documents are detected and redacted structurally
      (credential/Authorization keys replace their whole JSON value with quoted
      `"[redacted]"`; every JSON object key is decoded and literal
      configured/known secrets (longest first) are replaced with `[redacted]`
      in the decoded key and re-encoded, covering `\u`-escaped key forms and
      nested objects/arrays; sensitivity is evaluated on both the decoded
      original key and the literal-redacted key, so a configured secret
      overlapping a sensitive key name (for example secret `password` with key
      `password`/`db_password`, or `Authorization`) still replaces that key's
      value with quoted `"[redacted]"` after literal key redaction; other
      string values are decoded, redacted with the same scanners, and
      re-encoded), preserving valid JSON,
      formatting, closing quotes, and following fields for
      assignments/headers embedded inside JSON string values. Credential
      assignments (`*_TOKEN=`, `*_KEY=`, `*PASSWORD=`, `*_PASS=`, `*_SECRET=`,
      etc.) are handled by a linear quote-aware chain scanner covering
      quoted/unquoted keys with hyphen/case variants, camelCase names
      (`accessToken`, `clientSecret`, `dbPassword`), CLI flag/leading-dot/dotted
      keys (`--password=`, `---password=`, `.password=`, `x."password"=`,
      `--api-key=`, `db.password=`), mixed qualified attributes
      (`config["db"].password`, `arr[0].password`, `foo().password`,
      `config["db"].apiKey`, `mod["a"].b["password"]`,
      `foo()[0]["password"]`), optional horizontal whitespace before
      subscripts/call groups and repeated-dot separators
      (`config ["db"]["password"]`, `secrets [password]`,
      `x ["a"] ["password"]`, `a..password`, `a...password`),
      nested/unquoted subscript assignments
      (`secrets["password"] = ...`, `config["db"]["password"] = ...`,
      `os.environ["API_KEY"] = ...`, `secrets[password] = ...`), multiline
      quoted values (spaces, commas, Unicode, escaped quotes/backslashes), and
      line breaks around `:`/`=`. Complex subscript/call groups stop the chain
      so their inner text is scanned for credential assignments; simple
      subscript keys and simple/empty call groups are consumed as qualifiers.
    - Sanitization pipeline order is fixed and identical in child and API:
      valid JSON input is redacted structurally first, otherwise plain text
      uses the linear Authorization/Bearer/sk-/credential scanners; for
      `summary`, raw text is redacted **line-aware first** (so folded token
      continuations and multiline quoted values are consumed while later
      unindented diagnostic lines are preserved), then whitespace is collapsed
      to one line, then absolute server paths are normalized, then the result
      is truncated with the marker; for `arguments`, `thinking` text, `name`,
      and `call_id`, redaction runs first, then path normalization, then
      truncation/splitting (no whitespace collapse so raw JSON/reasoning
      whitespace is preserved). Redaction and path normalization therefore
      always happen **before** slicing, so a credential crossing the truncation
      boundary or split by line wrapping cannot leak and the marker stays
      within the limit. Sanitization is idempotent/two-pass-safe: existing
      `[redacted]` markers (including an unquoted `Authorization: [redacted]`
      or quoted-key `"Authorization": [redacted]` followed by same-line
      diagnostics) stop before the following text and keep the same quote/marker
      style, so the real child-sanitized summary relayed through
      supervisor/engine/coordinator keeps later diagnostics and does not
      re-consume them. Known conservative costs/limits: unquoted header values
      consume the rest of the current line (and indented folded continuation
      lines), so adjacent same-line content after an unquoted header is removed,
      including a line-oriented Authorization header inside a plain non-JSON
      quoted string (its closing quote is consumed as part of the header line);
      an opening quote with no closing quote of the same type until a later
      unrelated quote is treated as one multiline value (closed multiline
      quotes are consumed; unclosed values fall back to the folded header line);
      unquoted credential values stop at whitespace, comma, semicolon, `}` or
      `]`, and their folded continuation matching requires indentation after a
      newline, so any later same-line space-separated text is not part of the
      value; malformed same-type nested quoting inside an outer quote (for
      example `echo "password="S3CR3T""`) is not matched by the quote-scoped
      recursion (escaping inner quotes or well-formed quoting is handled);
      structural JSON key decoding and `\u`-escaped key matching apply only to
      documents that parse as valid JSON; malformed/truncated JSON falls back
      to plain literal replacement (plain-spelled literal secrets are still
      redacted, but escaped spellings in invalid JSON are not decoded), and
      changed JSON keys/values are re-encoded with `ensure_ascii=False` (lone
      surrogate escapes may remain in the in-memory string until protocol
      boundaries neutralize/escape them as described under progress reporting);
      benign
      names matching `*_KEY`/`*_key`/camelCase `*Key` (for example
      `public-key`, `sort_key`, `publicKey`) are also redacted by the
      pre-existing credential-name pattern (configured literal secret values are
      always redacted regardless of pattern names, including in decoded valid
      JSON object keys and `\u`-escaped key forms). All scanners were audited on
      200k-character adversarial inputs (dotted chains, hyphens, repeated
      quotes/escapes, repeated headers/assignments, qualified chains, unclosed
      brackets/calls, long JSON strings/arrays, JSON-object-key-heavy documents)
      and stay linear/fast.
    - Absolute server paths are normalized **before** truncation: the session
      workspace path becomes `workspaces/<session_id>`, the data root
      (`DATA_DIR`, derived as `workspace/../..` or from settings) becomes
      `<data>`, and `/opt/atoms-demo` becomes `<server>` (e.g.
      `/opt/atoms-demo/data/workspaces/<id>/app/x` → `workspaces/<id>/app/x`,
      `/opt/atoms-demo/.env` → `<server>/.env`). Prefixes only match at a path
      boundary on both sides (`/opt/atoms-demo-other` is untouched, and a
      path embedded inside a longer path segment is not partially replaced).
      Each configured path's resolved form is registered too, so macOS
      `/tmp`↔`/private/tmp` Harness tool output strips cleanly.
    - Layering: the Harness child sanitizes and bounds activity before emitting
      bounded internal NDJSON lines (it has Harness payloads and the gateway
      token). The supervisor only validates shapes and relays valid lines
      unchanged (skipping malformed ones). The backend turn coordinator
      independently re-applies redaction, path normalization (with configured
      `settings.deepseek_api_key`, `worker_token`, `internal_token`, `db_pass`,
      `redis_pass`, workspace/data/server path rules), truncation, and thinking
      frame splitting immediately before broadcasting every public WS frame, so
      a compromised child/supervisor cannot emit unbounded or secret-bearing
      activity. No secrets are logged. Coordinator re-sanitization is per
      `EngineThinkingDelta` frame: the child joins/redacts a step's reasoning
      before splitting into ≤4000-char frames, so child-visible secrets cannot
      straddle frames; a backend-only secret (for example `deepseek_api_key`)
      that a compromised child echoed split across a child 4000-char boundary
      would not be re-joined by the coordinator (documented narrow residual;
      activity frames are still broadcast live as they arrive).
  - Final authoritative text/finish reason come from `RunResult.final_response`
    and `RunResult.finish_reason` (`completed` → completed outcome; `aborted`/
    `cancelled` → cancelled; `error` → classified from the last `turn/end`
    error as `model_error` for HTTP/provider errors, `timeout` for timeouts, or
    `agent_error`; `max-tokens`/missing turn end → `agent_error`).
  - Because the Harness emits text chunks post-commit with the assistant
    message, deltas are grouped/bursty rather than token-live; clients must
    treat `assistant_message` as authoritative (contract-compliant). Activity
    frames are transient live progress (not persisted, not in
    `GET /api/sessions/{id}/messages`, no outcome/session/status change) and
    turns with no reasoning/tool events emit no activity frames.
  - Cancellation closes the Harness runtime (bounded shutdown in the child with
    a 5 s hard-exit watchdog); durable session state is repaired on the next
    resume. It is not mid-token cancellation. If the child is still alive after
    supervisor cancel/kill attempts, the supervisor retains active tracking
    until its reaper observes exit.
- **Prompt**: a stable prefix instructs the agent to work only in `app/` and
  workspace-root `requirements.md`, keep a buildable Vite + React site with
  relative asset paths (`base: './'`), never expose secrets or call backend
  endpoints except the documented platform website-data submission helper/API
  for forms, and use only the npm registry needed for builds (plus that data
  submission endpoint). Both planning and execution prefixes include the
  always-on data-storage guidance (see issue #62 section above).
- **Live limitation**: no live DeepSeek API call was run locally (no real token
  on this host). The real SDK child was exercised end-to-end through the live
  backend API + live worker + internal gateway against a local fake
  Anthropic-SSE upstream during development (streaming deltas, persisted
  messages, real-key injection at the gateway, and no real-key leak in the
  worker); the production DeepSeek call is pending the Ops server key and live
  verification. All public REST/WS, queue, cancel, persistence, gateway,
  env-scrubbing, and isolation logic is covered by automated tests with fakes.

## User-friendly progress reporting and snapshot replay (issue #49)

The worker ships a static trusted Cordis plugin asset at
`atoms_backend/worker/assets/report_progress/plugin.mjs` (root-owned and
`chmod 0444` in the worker image, outside session workspaces, never writable by
a session uid). `atoms_backend/worker/progress_plugin.py` pins its SHA-256 hash
and supported SDK version (`deepseek-harness-sdk==0.3.0rc2`), rejects missing,
symlinked, non-regular, group/world-writable, in-workspace, hash-mismatched, or
SDK-incompatible assets before launch, and builds a read-only Cordis patch YAML
(`- insert: [{id: atoms-report-progress, name: "file:///.../plugin.mjs"}]`) in a
temporary directory. The worker supervisor creates a per-turn patch and passes
its path to the child; the child independently resolves/validates the plugin
asset and patch content again, retries runtime startup **without** the patch if
startup with the patch fails, and temporary patch directories are cleaned up
when the turn ends.
A missing/broken/unavailable plugin therefore degrades silently to derived
progress and never fails a turn.

- **Tool and guidance**: the plugin registers a custom `ToolDefinition` named
  `report_progress` (not `defineTool` schema pre-validation, so invalid model
  arguments return normal non-error JSON `{"ok":false,"error":"<short reason>"}`
  with `isError:false`; valid input returns `{"ok":true}` with `isError:false`).
  Its projected parameter schema carries the stage/status enums, plan limits,
  id pattern, and descriptions. The tool description and the always-on
  `guidance` system-prompt section (`TOOL_REPORT`) are strongly imperative:
  before using any other tool or writing any answer on every user request the
  model MUST call `report_progress` once with a short user-facing title and a
  3–5 step plan tailored to the request (with a concise concrete example
  call), then at meaningful milestones/stage changes and immediately before
  the final answer (typically 3–6 calls; never skip the initial call or report
  every tool call). The static worker-shipped user-prompt prefix
  (`AGENT_INSTRUCTION_PREFIX` in `worker/isolation.py`) repeats the same
  non-negotiable first rule and example ahead of the site-building rules so an
  ordinary prompt that never mentions progress still prioritizes it. Guidance
  is in the user's language, concise plain text without commands, paths, raw
  chain-of-thought, internal errors, or secrets; never claim a build or publish
  is done/published before actual completion and server verification
  (publishing is user-triggered). Guidance, prefix, and plugin are
  worker-shipped and not session-modifiable; no skill is required. A real-SDK
  fake-SSE prompt-capture test on the ordinary tea-shop build prompt asserts
  the guidance and example are present in the captured model system prompt,
  user message, and `report_progress` tool description/schema without
  truncation/omission.
- **Phase 1 (tool-side)**: raw strings are trimmed and whitespace runs
  (including newlines/tabs) collapsed using ECMAScript whitespace semantics
  matching the plugin and console frontend (including U+FEFF; U+0085/U+001C–1F
  stay intact); lengths count Unicode code points; unpaired UTF-16 surrogates
  are rejected (`invalid_unicode`); all
  types/enums/limits are validated (`stage`, title 1–80, optional detail
  null/≤240 with empty→null, optional plan null→[]/max 6 unique ids matching
  `^[a-z0-9][a-z0-9_-]{0,23}$`, labels 1–60, statuses
  `pending|in_progress|done`, at most one `in_progress`; unknown extra fields
  ignored at top level and inside plan items). Over-limit raw input always
  fails validation and is never truncated tool-side, emits no notification,
  and returns normal JSON. On valid input the plugin emits a custom JSON-RPC
  notification `method:"atoms.progress"` with `params:{sessionId,stage,title,
  detail,plan}` to the runtime stdout without any filesystem/network/secret
  access. The child accepts only notifications for its root session id,
  ignores malformed/unknown/non-root notifications safely, maps accepted fields
  to the internal `progress` NDJSON line, and suppresses the `report_progress`
  `tool/call` and its call-id-correlated `tool/result` from public activity (and
  no progress data is persisted in messages).
- **Phase 2 (server-side authoritative sanitization)**: the coordinator
  defensively re-validates raw internal progress events (shape/types/limits;
  malformed, over-limit, or lone-surrogate raw internal events are ignored
  safely without broadcast or turn failure), normalizes ECMAScript whitespace,
  redacts all configured
  known secrets (`clean_secrets`/`redact_text` in
  `services/activity_sanitize.py`, including DeepSeek, worker, internal, DB,
  Redis, and credential patterns), replaces/strips known server absolute path
  prefixes (`build_path_rules`/`normalize_paths`: workspace, data, server
  root), and **then** bounds title ≤80, detail ≤240, and plan labels ≤60 code
  points using `…[truncated]` with the marker counting inside the bound
  (redaction/path replacement happen before truncation). Server processing
  never changes the tool result or fails the turn. Protocol boundaries are
  encoding-safe: child/worker NDJSON and WebSocket JSON encoding neutralizes
  or escapes unpaired surrogates and guards child notification callbacks so
  arbitrary model/activity/progress text cannot raise `UnicodeEncodeError` or
  fail a turn/frame enqueue (normal valid Unicode remains literal where
  expected).
- **Coordinator progress state and derivation**: a per-turn in-memory snapshot
  `{stage,title,detail,plan,status,source,seq,updated_at}` lives in
  `ActiveTurn`. Issue #49 itself added no schema migration; issue #57 now
  persists each turn's latest/final progress snapshot (`turn_progress`) for
  `GET /turns` and restart synthesis while live frames remain transient. Seq
  starts at 1 and increases
  monotonically per turn. After an accepted `user_message`/`session`/`status`
  the initial derived `progress` is broadcast (`source:"derived"`,
  `status:"running"`, `stage:"analyzing"`, seq 1; queued/waiting title while
  `queued`, active/working title+detail once `generating`). A queued turn
  changing to `generating` broadcasts the derived working update at seq+1
  after the existing `session`/`status:generating` frames. Derived fallback
  triggers are deterministic and monotonic (`analyzing < planning < building <
  checking < wrapping_up`): first inspection tool (`read`/`glob`/`grep`/
  `read_image`) before mutation → `planning`; mutation tool (`write`/`edit`/
  `apply_patch`/`str_replace_editor`) → `building`; build/check/verification
  tool or `bash`/`pwsh` command mentioning `build|test|lint|check|verify`
  (case-insensitive) → `checking` (skipped if none occurs); final-answer phase
  (`EngineCompleted`) → `wrapping_up`. Transient assistant text deltas do not
  promote `wrapping_up` prematurely, so a step with text before a `tool_call`
  still reaches `building`/`checking`. Friendly English titles/details are
  fixed; derived plan is `[]`, no raw tool names/paths/arguments are exposed,
  and derived frames emit only on snapshot change (no spam). Once an accepted
  `report_progress` frame (`source:"model"`) is stored, derived updates never
  overwrite its stage/title/detail/plan; only a final status update is allowed.
- **Final progress on all finish paths**: completed, running-cancel,
  queued-cancel, queued-start failure (both before and after working progress),
  error, and outcome-persistence-failure paths broadcast a terminal `progress`
  frame (`done`/`cancelled`/`error`) keeping the latest stage/title/detail/
  plan/source (friendly fallback title/detail if none) with seq+1 immediately
  before `turn_finished`; the active snapshot is cleared as part of that
  serialized finalization step and no `progress` frame follows `turn_finished`.
  Restart/shutdown reconciliation clears active snapshots and replays none.
- **WebSocket replay and atomicity**: `progress` is included in the
  broadcast scope once per connection. `SessionHub` stores the current
  active-turn progress snapshot in memory and exposes a reentrant per-session
  `locked()` scope (coordinator session lock → hub session lock → DB, with the
  hub lock never waiting on the coordinator lock). Acceptance, queued→generating
  start, queued cancel/failure, and finalization hold that scope while
  committing the DB status transition, updating/clearing the snapshot, and
  enqueueing progress/terminal frames. On connect, reading the DB ready
  snapshot, reading the progress snapshot, enqueuing `ready`, registering the
  connection, and enqueuing the current `progress` snapshot occur under the
  same scope, so a given seq is never sent twice to one connection. A new
  connection while the session is `queued`/`generating` receives `ready` then
  exactly one current-seq snapshot frame to that connection only (never
  re-broadcast); a non-active `ready.session.status` never receives a
  snapshot; finished/cancelled/failed/reloaded/restarted turns do not replay;
  `GET`/list/messages endpoints and the database schema are unchanged.

## Plan-first approval flow, read-only planning guard, and persistent turn history (issue #57)

Implements contract #55/#57: every accepted user message is a read-only
planning turn that must call `propose_plan`; only an approved plan starts an
execution turn; per-turn plans, progress, and bounded activity are persisted
and exposed via `GET /api/sessions/{id}/turns` plus WS connect snapshots.

### Planning guard (mandatory, fail-closed, SDK-validated)

The planning guard is a separate trusted static asset at
`atoms_backend/worker/assets/planning_guard/plugin.mjs` (pin
`85547dce59b2d4f0bb1d20621fb3819f7fc14623e4e04835b0e1c4464e3a4e9d`, SDK
`deepseek-harness-sdk==0.3.0rc2`, root-owned `0444` in the image). It is
**independent** of the optional `report_progress`/`propose_plan` plugin
patches. The asset goes through the same precheck lifecycle as
`report_progress` (regular file, not group/world-writable, not inside the
workspace, bounded size, pinned SHA-256, supported SDK version) and gets its
own read-only Cordis patch (`id: atoms-planning-guard`).

For planning turns the supervisor/child always keeps this guard patch in every
launch attempt. The guard plugin verifies that the SDK exposes
`ctx.tools.guard()` (SDK 0.3.0rc2), registers a global pre-dispatch guard
allowing exactly `read`, `glob`, `grep`, `read_image`, `propose_plan`, and
`report_progress`, and emits a nonce-bearing JSON-RPC readiness notification
`atoms.planning_guard` (version + exact allowlist) at apply time. The child
subscribes to that notification before starting the Harness runtime and only
runs the model after verifying the nonce/allowlist. Every other tool —
`write`, `edit`, `apply_patch`, `bash`, `pwsh`, shell/exec/persistent-shell/
background jobs, subagents, MCP/network, unknown tools — is denied before
dispatch with no execution and returned to the model as a normal tool error
(`isError: true`) instructing it to call `propose_plan` and wait for approval;
the child mapper also suppresses those blocked tool events from public
activity/frames so they never trigger derived `building`/`checking` stages or
persist in `Turn.activity`. Planning allowlist suppression uses the **exact raw
event tool name** (never stripped/normalized before the decision) in both the
child mapper and the coordinator's defense-in-depth check, correlates
call-id→raw-name for results, and rejects when the sanitized name differs from
raw: whitespace-padded/control variants such as `"read "` / `" read"` are
denied by the guard and excluded from frames, `Turn.activity`/Technical details,
and derived triggers while exact allowlisted names still work normally.

Fail-closed behavior: the supervisor resolves/prechecks the guard patch
**before** any planning isolation/workspace preparation and returns the
fail-closed result without workspace/staging mutation when precheck fails.
Planning turns never normalize/chown/chmod the real workspace, never create
`staging/<id>`, and never write `.dsh-home` into the workspace. Planning
isolation uses a disposable system-temp Harness home outside the workspace; on
the Linux root branch when a fresh workspace is still supervisor-owned (and the
capability-restricted supervisor cannot traverse it as the session uid), the
child reads a disposable supervisor-owned workspace copy (excluding
`.dsh-home`/`node_modules`) chowned to the session uid instead. Both temp paths
are outside the real workspace/staging and are removed after the child exits
(including readiness failure, cancellation, and retained-child reap); the
supervisor also cleans the materialized temp path if `start_turn` is cancelled
while planning isolation runs in its worker thread or while spawning the
child/stdin start write, and spawns the child from the root-traversable
`workspaces_root()` cwd (the child `os.chdir(workspace)` after privilege drop)
so the Linux root supervisor never has to enter a session-uid-owned `0700`
directory before dropping privileges. Thus
precheck failures, readiness failures, and successful planning turns all leave
the real workspace modes, ownership, tree, and staging state unchanged; the
child emits `planning_guard_unavailable` (`"Planning mode is unavailable.
Please try again."`) before `session.run()` when readiness fails.
`TurnCoordinator` then emits final progress `status:"error"` → `turn_finished`
(`finish_reason:"error"`, `turn_kind:"planning"`, error code
`planning_guard_unavailable`) → `session`/`status` `failed` with matching
`last_error` (no plan/assistant rows). Optional plugin retry-without-patch logic
never removes the guard: if `report_progress`/`propose_plan` is missing or
broken, the planning turn still runs read-only and ends `plan_missing` without
mutation. Real-SDK fake-SSE tests cover blocked write/bash/subagent calls (no
disk changes, `is_error:true` results, no public frames), allowed
read/glob/grep/read_image/`propose_plan`/`report_progress`, guard-only runs
without optional plugins, readiness-verification failure before any model
request, and prompt/guidance capture. Linux container validation of the
root-owned `0444` assets and real-provider planning/approval remains an Ops
verification item (Docker build was not run locally).

### `propose_plan` static plugin and turn guidance

`atoms_backend/worker/assets/propose_plan/plugin.mjs` (pin
`188dd40406284eff53cd215ef9481e1c4fc93bd6159cc41d1d94f55cb587a0ea`) is a
trusted static control-tool asset with the same precheck/patch/fallback
lifecycle (`atoms_backend/worker/plan_plugin.py`, read-only patch
`id: atoms-propose-plan`). It registers a custom `ToolDefinition` named
`propose_plan` with a permissive descriptive schema (title/summary/steps,
limits/pattern/descriptions/example) and execute-side synchronous validation so
invalid raw input returns normal non-error JSON
`{"ok":false,"error":"<reason>"}` with `isError:false` and emits no plan event;
valid input returns `{"ok":true}` and emits root-session JSON-RPC
`atoms.plan`. Rules match the contract: ECMAScript whitespace normalize,
Unicode code-point lengths, `invalid_unicode` for unpaired UTF-16 surrogates,
title 1–120, summary 1–400, steps 1–8 with unique regex ids
`^[a-z0-9][a-z0-9_-]{0,23}$`, step title 1–80, detail null/≤240 (omitted/null/
empty → null), extra fields ignored, over-limit raw fails (never tool-side
truncated). In execution mode the tool returns
`{"ok":false,"error":"plan_not_allowed_in_execution"}` with no state change.
In planning mode the plugin registers an always-on `guidance` system-prompt
section (`TOOL_REPORT` order, alongside the report_progress section) plus an
imperative tool description; `worker/isolation.py` prepends
`PLANNING_INSTRUCTION_PREFIX` (read-only allowlist, inspect briefly, call
`propose_plan` before implementation, user-language plain text, end turn and
wait) to the backend task context. Execution turns use
`AGENT_INSTRUCTION_PREFIX` (no planning/propose-first instruction) and never
prompt the model to propose a plan before implementing.

Child mapping (`HarnessActivityMapper`) accepts only root-session
`atoms.plan` notifications, ignores malformed/non-root/unknown shapes safely,
maps valid plans to internal NDJSON `plan` lines, and suppresses
`propose_plan` `tool/call` plus call-id-correlated `tool/result` from public
activity. `TurnSupervisor._normalize_plan` and
`WorkerTurnEngine._parse_plan` defensively validate and skip malformed lines.
The coordinator's authoritative Phase 2 (`services/plan.py`) defensively
revalidates shape/raw bounds/surrogates, redacts configured known secrets and
replaces known server paths, then applies post-sanitization bounds with
`…[truncated]` inside each bound, assigns a UUIDv4 `plan_id`, persists the
latest plan for the turn (a newer same-turn proposal deletes/replaces the
earlier pending row and broadcasts only the new pending `plan` frame; no
superseded frame), and never changes the tool's `{ok:true}` result.

### Plan-first coordinator state machine and approval

- Every accepted WS `user_message` (`idle`/`failed`/`awaiting_plan`) creates a
  `planning` turn (`turn_kind:"planning"` in `user_message`/`turn_finished`),
  clears `last_error`, updates title/`updated_at` per contract, and emits the
  accepted-message frames (including initial derived progress) in contract
  order. If `awaiting_plan` with a pending plan, the old plan is marked
  `superseded` with `decided_at` in the same acceptance transaction and a
  `plan` superseded frame is broadcast before the acceptance frames; the new
  planning turn's `requirement_history` is the old planning turn's history +
  the revision message and its task context includes the old plan's sanitized
  title/summary/steps.
- A planning turn completing `completed` with a current pending plan emits
  final progress `done` → `turn_finished` (`completed`, `turn_kind:"planning"`)
  → `session`/`status` `awaiting_plan`, keeping the plan pending and clearing
  `last_error`; non-empty assistant text is persisted with the planning
  `turn_id`. Completed without an accepted pending plan becomes error
  `plan_missing` (`"The agent did not propose a plan. Please try again."`) with
  final progress `error` → `turn_finished` → `session`/`status` `failed`, no
  assistant row.
- All abnormal planning terminations (queued/running cancel, error, timeout,
  persistence failure, normal finish without plan, `planning_guard_unavailable`)
  supersede any pending plan (`decided_at` persisted) and broadcast a `plan`
  superseded frame (when live) before final progress/turn_finished/session
  status; queued cancel before a plan emits no plan frame. Deletion admission
  returns its current `plan` superseded frame directly to the same
  `request_delete` call (no cross-request frame cache): a rolled-back/failed
  admission broadcasts nothing, a landed ambiguous admission broadcasts only
  its own superseded frame once, and later approvals/deletes never replay a
  stale superseded plan frame. Startup
  reconciliation marks interrupted running turns `error`, sets persisted
  progress `status:"error"` with a friendly title, and supersedes pending plans
  from interrupted/non-`awaiting_plan` turns with no broadcast.
- `POST /api/sessions/{id}/plans/{plan_id}/approve` has no request body,
  returns `202` with the updated Session, and enforces per-session
  serialization/atomic single winner plus the exact precedence above. It marks
  the plan `approved`/`decided_at`, persists the approval user message
  `"Approve plan: <plan title>"` with the new execution turn's `turn_id`,
  creates an `execution` turn (queued/generating under global max-3 FIFO),
  clears `last_error`, bumps `updated_at`, and broadcasts in order: `plan`
  approved → `user_message` (`turn_kind:"execution"`) → `session` → `status`
  queued|generating → initial derived progress. Approvals share the coordinator
  admission counter with message accepts: graceful shutdown waits for
  in-flight approvals before cancellation/reconcile, re-checks shutdown before
  commit, and if shutdown begins during commit/broadcast returns `500
  internal_error` after compensating the committed approval (deleting the
  execution turn/approval message, restoring the plan to pending and the
  session to `awaiting_plan`, clearing hub snapshots), so no execution turn or
  task is left queued/generating/running after shutdown. If shutdown begins
  after the approval post-broadcast check and before `_start_task` acquires the
  scheduler lock (or `_start_task` returns `False`), `approve_plan` performs the
  same hub-snapshot cleanup, committed-approval rollback, and
  active/queue/slot release, then raises `500 internal_error`. Approval starts
  the execution task directly only when the approval itself reserved the
  generating slot; queued approvals are started exclusively by the FIFO
  scheduler once a slot is reserved, and `_start_task` is idempotent per turn,
  preventing duplicate execution when a concurrent slot release races the
  approval. Execution turns
  complete to `idle`/`failed`/`cancelled` with `turn_kind:"execution"` and
  normal tools; `propose_plan` returns `plan_not_allowed_in_execution`.
- Task context is composed by the backend (`services/task_context.py`) and
  passed as one prompt string to the worker (no DB/chat access in the worker).
  Static instructions/framing are separate from a JSON data block delimited by
  `<<<ATOMS_TASK_DATA_JSON>>>` / `<<<END_ATOMS_TASK_DATA_JSON>>>`; `<`/`>` in
  user/plan data are JSON-escaped so user text cannot break the fence or
  inject instructions. Initial planning = `[user message]`; revision =
  accumulated `requirement_history` + `[revision]` + pending plan
  title/summary/steps; execution = the approved plan's planning-turn full
  `requirement_history` + approved plan title/summary/steps (not just the
  approval message/plan), so revision details survive even when a concise plan
  omits them. Planning `requirement_history` is stored internally on the turn
  (JSONB), not as fabricated message rows.

### Plain-text HTML-entity decoding for model-authored progress/plan/approval text (issue #72)

The backend guarantees that common HTML entities emitted by the model (for
example `Chapter &amp; Chat`) are normalized to plain Unicode characters in all
model-authored progress, plan, and derived approval-message text. Frontend cards
and messages already render these fields as plain text (no XSS), but literal
`&amp;` looked broken in live acceptance.

- **Shared decoder** (`services/html_entities.py`, pure, deterministic,
  dependency-free): one pass over semicolon-terminated references only. Named
  entities `&amp;`, `&lt;`, `&gt;`, `&quot;`, `&apos;`, and `&nbsp;` (mapped to
  an ordinary ASCII space) plus decimal (`&#38;`) and hex (`&#x26;`/`&#X26;`)
  numeric references decode to plain characters. One-pass means `&amp;amp;`
  becomes `&amp;` (not `&`) and `&amp;lt;` becomes `&lt;`; semicolon-less or
  unknown forms stay literal to avoid over-decoding prose. Out-of-range
  (`> 0x10FFFF`), UTF-16 surrogate (`0xD800–0xDFFF`), NUL, malformed, and
  non-whitespace C0/C1 control references are left literal; whitespace
  code points (tab/newline/CR/FF/VT and Unicode spaces including `&nbsp;`) map
  to a plain space, never a control character or line break. Decoding maps each
  entity to at most one character and never renders HTML: `&lt;script&gt;`
  becomes the literal plain-text string `<script>`, which the backend only
  stores/streams as JSON text (frontend plain-text contract unchanged; #30
  assistant Markdown and #29 path sanitizer semantics are untouched).
- **Order and safety** (`progress.finalize_model_plain_text`, used by
  `sanitize_progress_payload` and `sanitize_plan_payload`): raw
  shape/whitespace/code-point validation (over-limit raw still fails, never
  truncated) → existing `ActivitySanitizer.clean` (known-secret redaction then
  server-path replacement) → one-pass entity decode → defense-in-depth
  re-run of `sanitizer.clean` on the decoded text so entity-encoded secrets or
  server paths (for example `&#47;opt/atoms-demo/...` or `&#83;3CR3T`) cannot
  bypass redaction/path normalization → ECMAScript whitespace/control
  normalization to a single line → existing truncation bound with
  `…[truncated]` counting inside the limit. Required fields that become empty
  after decoding (for example an entity-only title/label/summary/step title)
  invalidate the event instead of storing blank text; an entity-only optional
  detail becomes `null`.
- **Surfaces wired**: `report_progress` title/detail/plan labels pass through
  `sanitize_progress_payload` before persistence (`turn_progress`), WS
  live/snapshot frames, and `GET /turns`; `propose_plan` title/summary/steps
  pass through `sanitize_plan_payload` before the `plans` row, WS
  `plan`/superseded/approval frames, connect pending-plan snapshots,
  `GET /turns`, revision/execution task context, and `requirement_history`.
  The approval user message is derived by
  `plan.build_approval_message_content(plan.title)` from the already-finalized,
  persisted plan title, so persisted approval messages, WS `user_message`,
  `GET /messages`, and turn/execution context all show the same plain title
  with the exact `Approve plan: ` prefix. The title is deliberately not decoded
  a second time at approval time: double-encoded input (`&amp;amp;`) stores
  `&amp;` once and keeps the approval message suffix identical to the plan
  title (no double-decoding discrepancy). Legacy rows written before this
  change are not migrated/rewritten and are not re-decoded on read (read-side
  decoding would double-decode newly stored literal entity-looking text); user
  messages (other than the derived approval message), assistant chat messages,
  and activity/technical-details thinking/tool text are untouched.
- **Guidance**: `worker/isolation.py` includes
  `PLAIN_TEXT_ENTITIES_GUIDANCE` in both `AGENT_INSTRUCTION_PREFIX`
  (execution/ordinary) and `PLANNING_INSTRUCTION_PREFIX` (planning/revision)
  plus a plan-specific sentence in the planning bullet; the
  `report_progress`/`propose_plan` static plugins update their guidance and
  tool descriptions (and parameter descriptions) to require plain characters
  (`&`, `<`, `>`, `"`, `'`) such as `Chapter & Chat` instead of
  `Chapter &amp; Chat`/`&lt;`, never HTML entities or markup, and their pinned
  SHA-256 hashes in `progress_plugin.py`/`plan_plugin.py` (and this README)
  match the updated assets. Existing #57/#53/#62/#91/#94/#29 guidance and
  tests remain intact; real-SDK fake-SSE prompt-capture tests assert the
  guidance in ordinary/planning/revision/execution prompts and tool
  descriptions.
- **Tests**: `tests/test_html_entity_decode.py` covers named/numeric/hex,
  one-pass/double-encoded semantics, missing semicolons, invalid/surrogate/
  out-of-range/NUL/control/whitespace references, JSON/UTF-8 safety, bounds and
  post-decode redaction expansion, entity-encoded secret/path redaction,
  entity-only required-field handling, plan/progress sanitization, approval
  helper consistency, and prompt guidance. `tests/test_entity_decode_flows.py`
  covers live WS frames, raw DB rows, `GET /turns`/`GET /messages`, pending plan
  and approved plan frames, connect pending-plan snapshot frames on a second
  connection, a pre-existing legacy entity-looking `Plan` row staying literal
  on read/approval (documented non-backfill/non-redecode), raw execution
  `Turn.requirement_history` embedded plan fields being decoded, derived
  approval message, revision superseded frames/task context, execution task
  context, double-encoded consistency, and entity-encoded secret/path
  redaction; assistant messages containing `&amp;` remain unchanged. No
  migration, new dependency, or contract change.

### Persisted turn history, activity bounds, and snapshots

Alembic migration `d7f1a3c5e9b2` (see Migrations) adds `awaiting_plan` to the
`session_status` enum, nullable `messages.turn_id`, and tables `turns`
(`turn_id`, `session_id` FK cascade, `kind`, `status`, `requirement_history`
JSONB, `activity_truncated`, timestamps, `finished_at`), `plans` (`plan_id`,
`turn_id`/`session_id` FKs cascade, `title`, `summary`, `steps` JSONB,
`status` pending|approved|superseded, timestamps, `decided_at`, partial unique
index enforcing one pending plan per session), `turn_progress` (latest/final
progress JSONB), and `turn_activity` (ordered bound rows: thinking/tool_call/
tool_result fields; PK `(turn_id, position)`). Legacy sessions have no turns
and keep messages with `turn_id: null`; no fabricated history. Final `DELETE`
removes session + messages + turns + plans + progress/activity in one
transaction (explicit deletes plus DB `ON DELETE CASCADE`); staged cleanup
retains all history until final deletion.

- Progress upserts occur best-effort on every change including final; failures
  omit the update and never fail the turn. `GET /turns` returns
  `{"turns":[...]}` oldest first with `turn_id, kind, status, plan, progress,
  activity, truncated, created_at, updated_at`. `Turn.status` is authoritative:
  if a terminal turn's persisted progress is still `running` (or best-effort
  final persistence failed), the API returns synthesized terminal progress
  (`done`/`cancelled`/`error`, read-time `updated_at`, keeping latest
  stage/title/detail/plan/source or friendly fallback); a turn with no
  persisted progress stays `null`.
- Activity persistence matches live frame sanitization/bounds and exact
  contract rules: thinking is aggregated per `(turn_id, step)` at the first
  chunk's position up to 8000 code points with `…[truncated]` marker and
  freeze; tool_call arguments ≤4000 and tool_result summary ≤1000 with marker;
  arrival order preserved; max 200 items per turn (`truncated:true` only when
  the 200-item cap drops items or thinking exceeds 8000; argument/summary
  markers alone do not set `truncated`); an unmatched `tool_call` can remain if
  the cap lands before its result; control tools and blocked planning denials
  never persist. Persistence failures omit rows without setting `truncated` and
  never fail the turn while live frames continue.

### WebSocket connect snapshots and serialization

After `ready`, connections receive connection-only snapshots in order: (1) the
active turn's current `progress` snapshot (queued/generating only), (2) the
current pending `plan` frame when the session is `awaiting_plan` or an active
planning turn already accepted a plan (DB-backed query under the lock), (3) one
`activity_snapshot` frame (`{type, session_id, turn_id, activity, truncated}`)
for the active turn (`[]` allowed). The snapshot provider, `ready`, connection
registration, plan/progress persistence+broadcast, activity
persistence/broadcast, and pending-plan mutations (`user_message` accept/plan
supersede, `propose_plan`, approval, delete supersede, queued start/cancel,
finalization, startup/shutdown reconcile) are serialized under the existing
per-session hub lock (`SessionHub.locked` / `scope`), so retained events are
delivered exactly once per connection (snapshot or live, never both/skipped).
Finalization persists/broadcasts the terminal progress immediately before
`turn_finished` and clears progress/activity/active-turn snapshots; terminal
`ready` states (`idle`/`failed`/`awaiting_plan`) never receive stale active
snapshots. A `plan` frame is broadcast for accepted proposals (latest same-turn
only), approval, revision/cross-turn supersede, abnormal termination, and
deletion supersede; the final `activity_snapshot`/history uses the same
sanitization/bounds/freeze/cap rules as live frames.

## Worker confinement and isolation

- **Linux/ECS container (root supervisor)**: compose runs the worker as root
  with `cap_drop: ALL` and `SETUID`, `SETGID`, `CHOWN`, `KILL` (plus
  `no-new-privileges`; `CAP_KILL` was approved by the PO so cancel/timeout and
  worker shutdown can tear down the child's process group). On each execution
  turn the supervisor:
  1. validates the session UUID and derives paths only from it;
  2. allocates a unique per-session unprivileged uid (deterministic hash in
     `200000–599999`, reusing the owner of an existing session workspace and
     skipping owners already in use by other workspaces);
  3. creates supervisor-only `staging/<id>/` (mode `0700`, chowned to the
     supervisor) and `<workspace>/.dsh-home/{tmp,.cache}` (mode `0700`) using
     `lstat` guards: `.dsh-home` must be a real directory, and pre-existing
     non-directory `tmp`/`.cache` entries (symlinks, dangling links, regular
     files, FIFO/special entries) are unlinked as entries only and replaced by
     real `0700` directories without following targets or touching outside
     directories; the child's own workspace/planning-home prep applies the same
     lstat-guarded replacement. On the root owner==supervisor branch failure
     rollback removes setup-created replacement directories without recreating
     replaced non-directory entries (symlinks, regular files, FIFO/special
     entries), restores pre-call workspace ownership/modes, and never follows
     or modifies outside targets; a successful replacement is logged only
     after the entry is unlinked and replaced by its real `0700` directory as
     safe structured `event=harness_home_entry_replaced` without
     paths/secrets, so a failed unlink/mkdir leaves no misleading replaced
     event;
  4. recursively chowns the workspace to that uid (symlinks not followed) on
     the first turn and sets the workspace mode to `0700`; the workspaces root is
     chowned to the supervisor and `0711` so sessions can traverse only their own
     0700 directory. Path collection happens while the supervisor still owns the
     tree; leaves/symlinks are chowned first, then directories deepest-first, and
     the workspace root **last**, because a capability-restricted supervisor
     without `CAP_DAC_OVERRIDE` can no longer traverse a directory once it is
     owned by the session uid;
  5. spawns the Harness child as `user=uid, group=uid, extra_groups=[]` in its
     own process group (`start_new_session=True`) with the minimal env and
     `cwd` = workspaces root; the child drops into `workspaces/<id>/` after
     privilege drop (so the root supervisor without `CAP_DAC_OVERRIDE` never
     needs to traverse session-owned directories).
  - **Planning turns** precheck the mandatory guard patch first and bypass all
    of the mutations above: no staging dir, no app-mode normalization, no
    workspace chown/mode change, and no `.dsh-home` in the workspace. A
    session-owned workspace is read directly by the session-uid child with a
    disposable system-temp Harness home owned by that uid; a fresh
    supervisor-owned workspace (which the capability-restricted supervisor
    cannot hand to the child without chowning) is read from a disposable
    temp copy owned by the session uid. Temp home/copy paths are removed after
    the child exits (including readiness failure/cancel/reap), leaving the
    real workspace and staging untouched.
  - Cancel first requests cooperative shutdown over the child stdin pipe. If
    the child does not exit within the cancel grace window (5 s), the
    supervisor escalates with a process-group `SIGTERM` then `SIGKILL`
    (`CAP_KILL`), killing the Harness/tool descendants with it; worker
    shutdown terminates and reaps all active process groups. The child also
    closes the Harness runtime with bounded shutdown and arms a hard self-exit
    watchdog (5 s grace). Any residual members of the child process group are
    `SIGKILL`ed before active tracking is released; if a child somehow remains
    alive after all kill attempts, the supervisor **retains active tracking**
    (blocking overlapping turns for that session/workspace) and a reaper task
    releases it only when the child actually exits. Ops #19 should still force
    a hung child (and descendant) in the real Linux container to verify exit
    timing and absence of orphans.
  - Assumption for Ops: the API service writes session workspaces as the
    container's root/volume owner so the restricted supervisor can traverse and
    chown them on the first turn. If the API is run as a different non-root uid,
    the supervisor cannot traverse the 0700 workspace without `CAP_DAC_OVERRIDE`
    (by design); align container uids/ownership or document the exception in
    `ops/`.
  - **Ops `ops/compose.yaml` must stay in sync**: grant `CAP_KILL` alongside
    `SETUID`/`SETGID`/`CHOWN`, set a non-development
    `ATOMS_BACKEND_ENVIRONMENT` (for example `production`) so a non-root worker
    refuses the unsafe fallback, and run exactly one API process
    (`ATOMS_BACKEND_WORKERS_COUNT=1`): the in-memory coordinator and startup
    reconcile assume a single API process, so multiple API workers would let
    one worker's startup reconcile mark another worker's active turns failed.
  - **Accepted low-risk edge**: `TurnSupervisor.start_turn` holds the
    supervisor's global lock across isolation preparation, child spawn, and the
    initial stdin start-line write. A huge prompt (> pipe capacity, ~64 KB;
    WebSocket frames have no size cap) could delay cancel/shutdown/other session
    starts until the child reads stdin. Normal prompts fit the pipe buffer; this
    is documented as an accepted demo edge (a per-session reservation would
    remove it) and does not affect the API-side termination/cancel contracts.
- **Non-root dev fallback (macOS/local)**: allowed only for dev/local/test/
  pytest environments (refused otherwise, with a warning in dev); no chown/uid
  drop; current user owns workspace/staging/`0700` dirs; every agent process is
  still a separate child with cwd workspace, scrubbed minimal env, and a
  per-session `.dsh-home` for execution turns; planning turns use a disposable
  external temp Harness home and leave the workspace/staging untouched.
- **Worker mounts/network**: compose mounts only
  `atoms-backend-16-workspaces` (at `/data/workspaces`) and
  `atoms-backend-16-staging` (at `/data/staging`); no `.env`, repo checkout,
  `published/`, or release dirs. It attaches to `worker-control` (API only) and
  `egress` (outbound for model/npm; #17), never the `backend-data` network where
  PostgreSQL and Redis live. Its environment has no DB/Redis credentials and no
  real DeepSeek key (and no `env_file`).

**Must be verified in the Linux/ECS container by Ops (cannot be verified on
this macOS host)**: actual `euid == 0` uid drop per session, workspace
ownership `uid:uid 0700`, unreadability of another session's workspace by a
session uid, unreadability/unwritability of `staging/` by session uids, absence
of `/opt/atoms-demo/.env` and `published/` inside the worker, absence of a
network route to PostgreSQL/Redis, and that the real DeepSeek key never appears
in worker env/logs. Local tests verify the configuration/mount assertions,
path validation, env scrubbing, 0700 modes, staging/supervisor layout logic,
and chown/privilege planning, but do not claim an OS-level check on macOS.

## Tests

Tests use **real PostgreSQL 16 and Redis 7** and never touch the development
database. `pyproject.toml` sets `ATOMS_BACKEND_ENVIRONMENT=pytest` and
`ATOMS_BACKEND_DB_BASE=atoms_backend_test`; the fixtures create/drop the test
database and the WebSocket suite truncates it between tests. All tests point
`ATOMS_BACKEND_DATA_DIR` at a per-test temp directory and never write
`/opt/atoms-demo/data`.

```bash
cd backend
# Start PostgreSQL 16 + Redis 7 on loopback (e.g. docker compose up -d --wait db redis,
# or native services on 127.0.0.1), configure ATOMS_BACKEND_DB_*/REDIS_* env vars, then:
uv run pytest -vv
```

Coverage includes: session REST validation/error envelopes (400/404/405/413/500),
title/updated_at rules, template workspace copy/publish.json/path safety, WS
acceptance/role/outcome table, exact frame ordering and broadcast-once to
multiple clients (sender included, other sessions excluded), live
thinking/tool-call activity mapping from Harness reasoning-chunks/text-chunks/
tool-call/tool-result payloads, split-reasoning secret redaction, quote-aware
Authorization/credential redaction (quoted/escaped/JSON/Digest/any scheme,
folded continuation lines after scheme or parameters), JSON non-string
Authorization values, line-wrapped Bearer/sk-/credential values in summaries,
arguments and thinking, multiline quoted credential/Authorization values
(real newlines, spaces, commas, Unicode, escaped quotes), JSON-string
closing-quote/JSON-validity preservation, known configured-secret literals in
valid-JSON object keys (nested/array/multiple-longest-first/sensitive-key/
`\u`-escaped key forms/configured secrets overlapping sensitive key names)
across all four output paths and child mapper, deterministic JSON-key-mode
fuzz, summary diagnostic preservation and
two-pass idempotence, real child-mapper→supervisor→engine→coordinator two-pass
pipeline test (including backend-secret JSON key), nested/camelCase/flag/
subscript/whitespace-before-subscript/repeated-dot credential assignments,
200k-char adversarial linear-performance regression (including
JSON-object-key-heavy documents), post-terminal activity
absence on cancel, activity secret redaction before truncation, server path
normalization, activity
bounds/marker counting, supervisor/worker API activity
NDJSON passthrough with malformed-line skipping, engine activity
parsing/continuation/malformed tolerance, WS activity frames broadcast once per
client in order before `assistant_message`/`turn_finished` with messages
persistence unchanged, multi-step ordering, mid-turn reconnect without replay
plus future frames, shutdown during an active activity turn, activity on
error/cancel turns, coordinator defense-in-depth sanitization (including
DB/Redis credentials), completed
non-empty/empty, cancelled running/queued, error codes, disconnect-continues,
upgrade-time 404 handshake, global max-3 FIFO queue, internal gateway token gate
+ real-key injection with a fake upstream, worker env scrubbing, supervisor
streaming/cancel/timeout/limits (including alive-child retention), hub
per-connection queues/ready-provider ordering, cross-session stalled-client
isolation, restart/shutdown reconciliation, outcome/queued-start/queued-cancel
DB-failure fallbacks, FIFO admission and shutdown-during-inflight-accept
barriers, hub shutdown/queue-full/connect-failure/send-failure eviction and
close-once behavior (including real WS receive-loop exit and idle-lock
eviction), title provenance/auto-title-once edge cases, non-ASCII token gates,
gateway header hygiene, root-branch chown ordering, and Harness
notification/result mapping, manual publish success/failure retention,
staging→published atomic swap/rollback and world-readable modes, `publish.json`
contents/initial nulls, worker build env scrubbing/logs without secrets,
build/timeout/cancel process-group kill and worker staging copy, worker
`/internal/worker/publish*` (build/finalize/restore/cancel) auth/path/validation, publish 409 conflicts
(`turn_in_progress`/`publish_in_progress`/`publish_busy`) and 404/500 envelopes,
WS frame ordering/broadcast-once to multiple clients, global slot release,
DB-failure fallbacks, startup/shutdown reconciliation cleanup, root-branch
capability-model reclaim/handoff without `CAP_FOWNER`, graceful-shutdown
cancellation during swap/DB persist/finalize with publish.json restore,
ambiguous finalize timeout/transport reconciliation, worker finalize
snapshot/idempotency/restore + structured `metadata_error`, worker cancel
racing reclaim/staging, off-loop staging responsiveness, dist size cap,
simultaneous publish/turn admission races, bounded failure-persistence
retries, shutdown cancellation during metadata restore and during post-failed-
finalize failure persistence, bounded restore retries + honest double-failure
residual, absent-`publish.json` restore, root-branch restore capability
ordering, and serialized concurrent worker finalize/restore metadata
operations, success ordering that keeps the Session `publishing` with previous
publication fields until finalize succeeds, DB outage during failed-finalize
failure persistence remaining reconcilable, non-cancellation failure-persistence
and cleanup exceptions retaining previous fields with session-frame broadcast,
the bounded restore-cancel-wait timeout residual, and a landed post-finalize
success commit plus lost acknowledgement restoring previous fields and session
frame. Issue #39 adds staged deletion coverage: enum serialization and
Alembic upgrade/downgrade/re-upgrade smoke (deleting/delete_failed rows,
existing `last_error` preservation, and upgrading a populated
`b7e4c2d91f03` DB), POST/DELETE 404/409 precedence,
202 start/retry, ordered progress/status/session frames and frontend
consistency rules, transient non-replay on reconnect, full artifact cleanup
(published/workspace/staging/backups/temp/old siblings, other-session
preservation, 0700 workspace, symlink/file safety, symlinked `published`/
`workspaces`/`staging` root refusal with retry),
failure at each step with sanitized messages/no path or token leaks, transient
DB failure retries, delete_ready ambiguous-commit recovery (including a landed
commit plus failed observation read), admission commit lost-ack recovery,
orphaned-`deleting` self-heal on retry POST, retry reset,
final-delete 204 with residual cleanup and DB rollback failure paths, WS
`session_deleted` flush-before-close multi-client delivery and other-session
isolation, WS chat rejection/publish 409/cancel no-op, startup/shutdown
reconciliation (`deleting` -> `delete_failed`, `delete_ready` persisted),
concurrent POST/DELETE/turn/publish races, and hub flush-barrier/close tests.
Issue #57 adds plan-first/turn-history coverage: Alembic fresh/existing-schema
upgrade → downgrade → re-upgrade with legacy messages/turn_id null, awaiting_plan
mapping, new tables/enums, and FK cascade; planning/execution state machine,
revision supersede ordering and requirement_history propagation into the
execution prompt, registration of same-turn plan replacement, invalid/surrogate
plan events ignored, plan_missing and planning_guard_unavailable fail-closed
ordering, abnormal error/timeout/running-cancel/persistence-failure supersede
before final progress/turn_finished, queued-cancel no-plan-frame, startup
reconciliation of turns/progress/pending plans, approval precedence (all
codes), concurrent single-winner atomic approval, immediate second approve
`turn_in_progress`, post-finish `plan_not_pending`, 500 internal error, publish
`plan_pending`, delete from `awaiting_plan` supersede + final cascade; static
trusted-asset precheck/patch/hash/symlink/workspace/SDK validation for
planning_guard and propose_plan, plugin validation matrix (unicode/surrogates/
whitespace/limits/ids/steps/details/extra fields/execution rejection),
real-SDK fake-SSE prompt capture for planning/revision/execution guidance and
tool schema, guard allowlist allowing read/glob/grep/read_image/propose_plan/
report_progress while denying write/bash/subagent without execution and
suppressing public frames/activity/derived stages, guard-only independence
from optional plugins, guard readiness failure with zero model requests,
optional plugin retry never dropping the guard, and child mapper root-only plan
mapping/suppression; persisted Turn DTO/status synthesis/null progress,
thinking 8000-code-point freeze/marker, 200-item cap/orphan tool_call,
argument/summary bounds without `truncated`, sanitization before persistence,
best-effort activity/progress persistence failures, legacy empty turns/null
message turn_id, 404 after final delete, mid-turn connect snapshot ordering
(progress → pending plan → activity_snapshot) with no duplicate/gap, and
existing progress/snapshot/queue/cancel regression suites migrated to the new
planning/execution flow. Review-fix regressions cover exact raw-name
suppression for whitespace-padded/control planning tools (real-SDK fake-SSE,
mapper unit, coordinator integration with no frames/activity/derived stage),
supervisor precheck and real supervisor+child readiness-failure workspace
preservation (unchanged tree, no `.dsh-home`), deletion admission
failed-rollback/landed-ambiguous pending-plan frame scoping (no stale frame on
later approval/delete), approval shutdown admission drain with pre-commit and
gated-commit compensation, ORM `ix_messages_turn_id`, and full-suite execution
under scram-sha-256 password-authenticated PostgreSQL. Second-review regressions
cover planning workspace non-mutation on ready failure with an existing
read-only `app/` tree (modes/uid/gid/bytes snapshot unchanged, staging root/path
absent), a successful real supervisor+child planning turn against a fake SSE
provider (disposable temp home/copy removed, real workspace unchanged, staging
absent), root-branch planning isolation (copy-only chown for supervisor-owned
workspace; external temp-home-only chown for session-owned workspace with no
workspace chown/chmod/staging), and approval shutdown with shutdown gated
between broadcast and `_start_task` and during approval broadcast (both return
500 and leave `awaiting_plan`/pending plan, no execution turn/approval
message/active/queue/hub snapshots/engine runs). Round-3 regressions cover
root-traversable planning spawn cwd (spawn assertions with a root-branch
synthetic session-uid-owned 0700 context; child planning-home chdir after drop),
cancellation cleanup during isolation preparation and at child spawn (real
supervisor with gated prepare/spawn; no leftover
`atoms-planning-home-*`/copy paths and unchanged workspace/staging), and queued
approval racing a freed generation slot (max-concurrent=1 sessions A/B:
exactly one engine run per execution turn id, one generating session/status
frame, unique progress sequences, and one `turn_finished`).

## Migrations

Alembic is configured in `alembic.ini` and uses `settings.db_url`. Migration
`9f3c2a7b1d4e` (down revision `2b7380507a71`) creates the `sessions` and
`messages` tables plus the `session_status` and `message_role` enum types;
migration `b7e4c2d91f03` (down revision `9f3c2a7b1d4e`) adds
`sessions.title_source` and the `session_title_source` enum type (backfilling
existing non-default titles as caller-sourced); migration `c3d5e7f9a1b2` (down
revision `b7e4c2d91f03`) adds `deleting`, `delete_ready`, and `delete_failed`
to the native `session_status` enum (existing rows/statuses untouched; its
downgrade maps deletion-status rows to `failed` with a fallback `last_error`
and recreates the five-value enum). Migration `d7f1a3c5e9b2` (down revision
`c3d5e7f9a1b2`, issue #57) adds `awaiting_plan` to `session_status`, nullable
`messages.turn_id` (indexed, legacy rows stay null), and the `turns`, `plans`,
`turn_progress`, and `turn_activity` tables (native `turn_kind`/`turn_status`/
`plan_status` enums, JSONB fields, FKs with `ON DELETE CASCADE`, partial unique
index for at most one pending plan per session). Its upgrade is safe on an
existing schema with legacy messages/no turns (no data loss, no fabricated
rows); its downgrade drops the new tables/column/enums and maps any
`awaiting_plan` session to `failed` with a fallback `last_error` and recreates
the previous eight-value `session_status` enum. The existing scaffold
migrations and `GET /api/health` keep working. Backfill caveat: a
pre-existing row created with a caller title literally `"New session"` cannot
be distinguished from the default and becomes `default` (it would be
auto-titled on its next message); there is no production database yet for this
first deployment, and a future migration cannot recover that lost provenance.

```bash
cd backend
uv run alembic upgrade head      # apply migrations to ATOMS_BACKEND_DB_BASE (idempotent)
uv run alembic current           # show current revision (expected: a3c9e5f7b2d4 (head))
uv run alembic downgrade base    # revert all migrations
uv run alembic revision --autogenerate -m "message"
```

The target database must exist before running migrations. Issue #17 adds no
schema migration: the `sessions.published_url`, `published_at`, `status`
(`publishing`), and `last_error` columns/types already exist from #16. Issue
#39 adds only enum values (`c3d5e7f9a1b2`) and no table/column changes. Issue
#49 (progress reporting/snapshot replay) adds no schema migration: progress
state and active-turn snapshots are in-memory only and never persisted. Issue
#162 (remove Telegram notification channel) adds no schema migration and leaves
the historical `a3c9e5f7b2d4` migration untouched: its legacy
`session_notification_settings` Telegram columns stay unmapped/unused with
database defaults and existing values preserved (see the notification settings
section above). Issue #168 (fixed 100M per-session token limit) adds no schema
migration and leaves Alembic head at `a3c9e5f7b2d4`; it enforces the cap from
existing `session_usage` rows.

## Local Docker Compose

`backend/docker-compose.yml` is a developer convenience for this worktree only
and does not replace or modify `ops/compose.yaml`. Docker was unavailable on
the development host for issue #16, so the image build and compose stack below
are **statically reviewed only** and must be validated by Ops (#19) on Linux
x64.

```bash
cd backend
docker compose up --build
# api        -> http://127.0.0.1:18084 (published loopback only)
# db         -> postgres:16 on 127.0.0.1:15432 (loopback only)
# redis      -> redis:7 on 127.0.0.1:16379 (loopback only)
# worker     -> internal only (no published port); /internal/worker on port 8001
# migrator   -> runs alembic upgrade head once before api starts
docker compose down
```

- Compose project name: `atoms-backend-16`; volume names:
  `atoms-backend-16-db-data`, `atoms-backend-16-workspaces`,
  `atoms-backend-16-staging`, `atoms-backend-16-published`,
  `atoms-backend-16-session-storage`.
- Website data storage persistence (#62): the API mounts
  `atoms-backend-session-storage` at `/data/session-storage` (backend-only
  JSONL files `0700` dirs/`0600` files). The worker does not mount it. On a
  fresh compose volume Docker creates the mountpoint as `root:root 0755`; the
  API safely tightens that existing backend-owned storage root to `0700` on
  first open (GET/POST), while wrong-owner/symlink/non-directory roots and
  session/file mode violations still fail safely. Host-dev runs outside
  compose must set a writable `ATOMS_BACKEND_DATA_DIR` (and may pre-create
  `session-storage` with `install -d -m 700`); production Ops keeps its
  root-owned `0700`/`0600` data layout unchanged.
- Host ports default to non-standard values (`18084`/`15432`/`16379`) and are
  overridable with `ATOMS_BACKEND_API_HOST_PORT`,
  `ATOMS_BACKEND_DB_HOST_PORT`, and `ATOMS_BACKEND_REDIS_HOST_PORT`; every
  published port binds `127.0.0.1` only.
- Networks: `backend-data` (internal; API/db/redis/migrator),
  `worker-control` (internal; API/worker), `egress` (API/worker outbound only;
  no database/redis services attach to it). The worker is not attached to
  `backend-data`, so it has no route to PostgreSQL or Redis.
- The API mounts `../templates/site-starter` read-only at
  `/app/templates/site-starter` and sets `ATOMS_BACKEND_TEMPLATE_DIR`
  accordingly; the worker does not mount the template or the repo.
- The worker mounts only `workspaces` and `staging` (never
  `session-storage` or `published`); it has no `env_file`,
  receives only internal/gateway tokens + model settings, and runs with
  `cap_drop: [ALL]`, `cap_add: [SETUID, SETGID, CHOWN, KILL]`,
  `security_opt: [no-new-privileges:true]`. The local compose worker sets
  `ATOMS_BACKEND_ENVIRONMENT` (default `dev`); production Ops must set a
  non-development value so a non-root worker refuses the unsafe fallback.
- **Issue #57 Ops deploy notes:** planning turns require a writable system
  temp directory (`/tmp` in the worker container) for the disposable Harness
  home/workspace copy, removed per turn; the real workspace and staging are not
  mutated for planning. After merging backend #57 (with frontend
  #58/#59 etc. as scheduled), Ops must run `alembic upgrade head` (new
  revision `d7f1a3c5e9b2` on the existing database; safe upgrade preserves
  legacy sessions/messages), rebuild/redeploy the **backend image** so the two
  new static assets (`worker/assets/planning_guard/plugin.mjs` and
  `worker/assets/propose_plan/plugin.mjs`) are baked in root-owned `0444`
  outside workspaces, and verify on Linux that the mandatory planning guard
  loads and verifies on SDK 0.3.0rc2, blocked mutation tools cannot execute in
  planning, `propose_plan`/approval works with the live provider, and
  `GET /api/sessions/{id}/turns` + reconnect snapshots work in the deployed
  stack. Docker image build with the new assets/0444 permissions was not run
  locally and is a Linux Ops verification residual.
- **Issue #94 Ops deploy notes:** after merging backend #94, Ops must
  rebuild/redeploy the **backend image** so the new static asset
  (`worker/assets/context_guard/plugin.mjs`) is baked in root-owned `0444`
  outside workspaces and the new `worker/context_guard.py` / supervisor cleanup
  paths are deployed. No Alembic migration, Caddy change, or required env
  change is added: `ATOMS_BACKEND_HARNESS_DURABLE_STATE_MAX_BYTES` (default
  1 MiB) and `ATOMS_BACKEND_HARNESS_TMP_MAX_BYTES` (default 8 MiB) work with
  defaults, and #93's 16 MiB internal gateway limit remains in place. Verify on
  Linux that the context guard patch loads alongside the planning guard, glob/
  grep/read outputs stay bounded with exclusions, `.dsh-home/tmp/dsh-spill-*`
  files are absent after turns, and oversized transcript/subagent state triggers
  a safe soft reset log (`event=harness_state_soft_reset`) without losing DB
  history or workspace files. Coordinate the deploy after #93/#31; #94 does not
  block that deploy.
- The API and worker both receive `ATOMS_BACKEND_PUBLISH_TIMEOUT_SECONDS`
  (backend default `600`, bounds `30..3600`; Ops compose/server `.env` should
  pass `600` rather than the old explicit `300` default so the worker gets the
  intended margin); the worker enforces the timeout and kills the build process
  group. Publish builds default to the `https://registry.npmmirror.com` mirror
  through `ATOMS_BACKEND_PUBLISH_NPM_REGISTRY` and reuse the session
  `.dsh-home` pnpm store/cache with no Ops env change needed for the default
  registry. If a non-default `ATOMS_BACKEND_PUBLISH_NPM_REGISTRY` is configured,
  it must be set on both the API (server `.env`) and the worker environment in
  `ops/compose.yaml` (the worker has no `env_file` and does not inherit the
  server `.env`). Ops updates for the timeout default (`600`) belong in
  `ops/compose.yaml` (worker fallback), `ops/.env.example`, and
  `ops/aliyun/runtime.md` (merge/deploy together with this backend change and
  set `ATOMS_BACKEND_PUBLISH_TIMEOUT_SECONDS=600` in `/opt/atoms-demo/.env`).
  The API defaults `ATOMS_BACKEND_PUBLIC_ORIGIN` to
  `https://atoms.treezh.com`. Ops #19/#23 must keep `/internal/worker/*`
  forwarded by the internal gateway and ensure Node 26 + pnpm 12 are on the
  worker image `PATH` (the `Dockerfile` copies them from `node:26-trixie-slim`
  with `pnpm@12.29.0`). The worker supervisor needs no `DAC_OVERRIDE`: it
  reclaims workspace ownership via `CHOWN` only for trusted log/staging/
  `publish.json` steps and hands it back to the session uid; the API runs as
  root with `DAC_OVERRIDE`/`FOWNER`/`CHOWN` (as in Ops #23) to swap staging
  into `published/` and chmod it `0755`/`0644` for Caddy. Staging, workspaces,
  and published must share the same data filesystem so the rename swap is
  atomic.
- `ATOMS_BACKEND_HOST: 0.0.0.0` / worker `0.0.0.0` are in-container bind
  addresses only; published ports remain loopback-only.
- Tests still target `atoms_backend_test` (created/dropped by fixtures), not the
  compose development database.

### Dockerfile notes

`backend/Dockerfile` starts from `python:3.12-slim-trixie` with `uv`, copies
Node.js 26 + pnpm 12 from `node:26-trixie-slim` (`npm install -g pnpm@12.29.0`)
for the worker's Harness/build toolchain, and installs Python dependencies from
`uv.lock` including `deepseek-harness-sdk==0.3.0rc2` (the lock includes the
`manylinux_2_28_x86_64` runtime-bin wheel). The build context is `backend/`;
the site starter template is mounted by compose (or handled by the Ops #19
container layout) rather than baked into the image. The Dockerfile sets the
four trusted worker static assets (`report_progress`, `propose_plan`,
`planning_guard`, `context_guard`) to root-owned `0444` outside session
workspaces; missing group/world-writable or altered assets are rejected by the
worker prechecks. The context guard asset is optional (startup failure/missing
asset retries without it, never dropping the mandatory planning guard) and
degrades to prompt guidance plus SDK built-in caps/spill-policy.
The image build has not been run locally (no Docker); Ops #19 (and the #57
deploy above) must verify the Linux x64 build, asset permissions, planning
guard/real-provider planning+approval, runtime user/capabilities, template
path, and worker confinement.

## Context/tool-output guards (issue #94)

Investigation of failed session `16912c04` showed `glob {"pattern":"*"}` spilled
798,982 bytes / 5,564 lines (walking `.dsh-home`/cache/node_modules), while a
resumed durable transcript (~976 KB compressed) plus a subagent transcript
(~610 KB) and huge inline write/apply_patch payloads pushed the next model
request over 1 MiB. Issue #93 raised the internal LLM gateway limit to 16 MiB
and maps 413 errors; issue #31 fixed the production workspace-write shell
sandbox. Issue #94 adds source-level guards so tool output, spill files, and
durable Harness state stay bounded.

### Model-visible tool-output guard (trusted Cordis plugin)

The guard is a static trusted asset at
`atoms_backend/worker/assets/context_guard/plugin.mjs` (pin
`52e2e4b777dbafa38e9d9bc0ebad245bdd05292dcdd5a237408567478c6b89e2`, SDK
`deepseek-harness-sdk==0.3.0rc2`, root-owned `0444` in the image), with the same
precheck/patch/hash/read-only lifecycle as the other assets
(`worker/context_guard_plugin.py`, patch `id: atoms-context-guard`). The
supervisor/child resolves it for planning and execution turns; on startup
failure the optional-patch retry drops the context guard first and never drops
the mandatory planning guard (#57), and a missing/incompatible asset simply
runs the turn without the guard (prompt guidance and the SDK's built-in
`globMaxResults`/`grepMaxMatches`/spill-policy caps still bound output; path
exclusions then depend on the plugin being available). The plugin:

- registers a `ctx.tools.guard()` pre-dispatch check that refuses direct
  `read`/`read_image`/`write`/`edit`/`apply_patch` access to internal/cache
  paths (`.dsh-home`, `node_modules`, `.git`, build/dist/cache, package
  caches/stores, root `logs/`) and explicit `glob`/`grep` paths/patterns/
  include filters targeting them. Any raw tool/apply_patch path containing a
  `..` component is refused outright (glob/grep patterns/includes and explicit
  paths included), and all other paths are resolved component-by-component
  with symlink-expansion-before-`..` semantics (`lstat`/`readlink` per
  component, absolute/relative symlink targets, nearest-existing-ancestor
  canonicalization for new/dangling targets); canonical targets containing
  excluded components, escaping the workspace, or hitting symlink loops are
  refused for read/read_image/write/edit/apply_patch and explicit glob/grep
  paths. Reads of the session's own `.dsh-home/tmp/dsh-spill-*` recovery files
  remain allowed only when the raw path has no `..` traversal and the canonical
  target stays inside the exact `.dsh-home/tmp/dsh-spill-*` tree (and are
  capped). `apply_patch` target extraction mirrors the SDK parser: every
  `Add`/`Update`/`Delete File` and `Move to` header is normalized across
  LF/CRLF/mixed line endings and leading/trailing whitespace, all files in a
  multi-file patch are checked, and any excluded/outside/traversal target
  refuses the whole patch before execution;
- registers a prepended `tools/post-execute` handler that reads canonical
  `result.value` and transforms model-visible content with concise summaries:
  `glob` keeps at most 100 paths / 12,000 bytes, `grep` at most 80 matches /
  12,000 bytes (2,000-char line previews), `read` at most 16,384 bytes / 800
  lines, and all other text tool results are capped at 16,384 bytes; excluded
  paths are filtered from listings/matches with counts, and normal scoped
  source glob/grep/read semantics are preserved when under the caps. Handling
  `glob`/`grep` before downstream spill policies also prevents oversized
  listing spill files from being created. Glob/grep result paths are also
  canonicalized/realpath-checked for exclusion filtering (not just lexical
  segment checks), so symlink result paths pointing at excluded/outside files
  are filtered and counted;
- rejects giant inline `write` (>65,536 bytes), `apply_patch` (>65,536 bytes),
  and `edit` (total `old_string` + `new_string` >32,768 UTF-8 bytes) payloads
  with incremental-write guidance. Refusal prevents tool dispatch and result
  echo, **but the model-generated `tool_use` arguments already exist in the
  in-flight request and durable transcript**; repeated giant refused calls can
  still grow same-turn model requests until the next pre-turn soft reset, which
  is why the durable transcript bound below protects subsequent turns (corrected
  wording for issue #94 review P2-1);
- catches all guard/handler errors: path checks fail open to the filesystem
  sandbox, result transforms fall back to the original output, and the plugin
  can never crash a turn. It adds no dependency, network, or secret access.

**Known limitation:** arbitrary `bash`/`pwsh` command output is not path-filtered
by the plugin (only the prompt tells the model to avoid dumping internal/cache
trees); shell results are still bounded by the SDK `spill-policy`
(`maxInlineTokens: 12500`), the 16,384-byte generic result cap, the 16,384-byte
`read` cap for spill recovery, and per-turn spill cleanup. Built-in
`tool-fs-search` still walks the tree for broad glob patterns, but its raw
output is bounded and the model-visible listing is filtered/capped.

### Prompt guidance

`worker/isolation.py` adds `LISTING_SCOPE_GUIDANCE` to both
`AGENT_INSTRUCTION_PREFIX` and `PLANNING_INSTRUCTION_PREFIX` (scope
`glob`/`grep`/`read` to `app/` or specific paths; avoid `glob *` / `**/*` from
the workspace root; never list/search/read `.dsh-home`, `node_modules`, `.git`,
`logs`, build/dist/cache or package caches/stores; narrow patterns/paths or use
`read` offset/limit), `RELATIVE_PATH_GUIDANCE` to both prefixes (use
workspace-relative paths only, never absolute server/workspace/host or
`.dsh-home` paths in chat/markdown links), and `EXECUTION_WRITE_GUIDANCE` to the
execution prefix (prefer `bash`/`pnpm build`/test commands when available; write
files incrementally/modularly; avoid huge whole-file `write`/`edit`/`apply_patch`
payloads; if shell is unavailable or fails, make smaller incremental changes
and report what remains). Existing #57 plan-first/read-only guard,
propose_plan, report_progress/#53, data-storage/#62, Aether brand/#91, and
#93 gateway guidance remain intact and tested.

### Spill cleanup and durable transcript soft reset

`worker/context_guard.py` implements trusted hygiene with no new deps or DB
touches:

- **`.dsh-home/tmp` spills**: `dsh-spill-*` entries are removed after every
  turn (child `finally` on success/error/cancel and supervisor
  `_cleanup_active_artifacts` after the child exits), before execution turns,
  and by startup/shutdown sweeps (`worker_lifespan` plus
  `TurnSupervisor.shutdown`). The tmp directory is recreated safely as a real
  `0700` directory (symlinks are never followed and abnormal entries are
  replaced), non-spill tmp entries are pruned oldest-first past
  `ATOMS_BACKEND_HARNESS_TMP_MAX_BYTES` (default `8 MiB`), and no durable
  session state or workspace files are touched. Planning turns keep using
  their disposable temp home/copy and never mutate the real workspace.
  On the Linux root branch the capability-restricted worker has `CAP_CHOWN`
  but no `CAP_DAC_OVERRIDE`/`CAP_FOWNER`: pre-turn/post-exit/sweep maintenance
  therefore temporarily reclaims the workspace root ownership first (granting
  owner rwx only if a damaged mode hides traversal), then reclaims the
  `.dsh-home` subtree top-down, granting owner rwx to every nested directory
  before recursing (so nested mode-000 directories are traversable and
  reset/cleaned instead of failing or hiding state), and restores original
  modes/ownership bottom-up last (`.dsh-home` tree before the workspace root).
  Reclamation is marked started before nested chown, partial failures restore
  the whole `.dsh-home` subtree, and each restore step is isolated so workspace
  ownership/modes are always restored. The non-root dev fallback temporarily
  grants/restores owner rwx recursively for owner mode-000 workspace/`.dsh-home`
  directories. `prepare_session_isolation` also normalizes mode-000 workspace
  and `.dsh-home` roots (dev fallback and both root branches) before setup.
  Durable-state scanning counts unreadable directories instead of silently
  returning zero: a direct scan reports `unreadable_directories`, and
  `maybe_soft_reset_harness_state` logs `event=harness_state_unreadable` and
  fails safe into a soft reset when unreadable state is detected. Active-turn
  workspaces are excluded from sweeps. The child's soft-reset and unreadable-dir
  warnings are parsed and forwarded by `TurnSupervisor._drain_stderr` only when
  `session_id`/`turn_id` match strict UUID (or `unknown` without an active
  expectation) forms and match the active turn's expected ids; arbitrary
  tokens, control bytes, secrets, or extra fields are dropped.
- **Durable transcript/subagent bound**: before an execution turn
  (supervisor pre-turn maintenance over `.dsh-home` under the scoped ownership
  handoff above, plus the child's own pre-attempt check for direct worker runs),
  `sessions/` (parent and subagent session logs) and
  `storages/session_projcache` are measured only when every intermediate
  component (`sessions`, `storages`, `session_projcache`) is a real directory
  via `lstat`; symlinked components are never traversed, counted, or deleted
  through. When their total exceeds
  `ATOMS_BACKEND_HARNESS_DURABLE_STATE_MAX_BYTES` (default `1 MiB`), the old
  durable Harness state and `.atoms-session` marker are removed so the turn
  starts a fresh Harness session; the prompt's backend task context (requirement
  history + approved plan), workspace files (`app/`, `requirements.md`,
  `publish.json`, `logs/`), and DB messages/turns/history are unchanged.
  Under-bound resumes resume normally, and post-turn growth is caught on the
  next pre-turn check. A safe structured warning is logged with sizes/threshold
  only (`event=harness_state_soft_reset session_id=... turn_id=...
  durable_bytes=... threshold_bytes=... removed_files=...`; never prompts,
  secrets, paths, or PII).
- **Configurability**: both bounds are `ATOMS_BACKEND_` settings
  (`ATOMS_BACKEND_HARNESS_DURABLE_STATE_MAX_BYTES`,
  `ATOMS_BACKEND_HARNESS_TMP_MAX_BYTES`) documented in `.env.example` and the
  env table above; defaults work with no env/Ops change and keep requests far
  below #93's 16 MiB gateway limit.

### Tests and Ops notes

Deterministic coverage: `tests/test_context_guard.py` (asset precheck/patch/hash
and Dockerfile `0444`, prompt guidance, settings/env bounds, spill cleanup with
symlink/bounds/durable preservation, transcript+subagent soft reset and
under-bound resume, ownership handoffs, no-traversal mode-000 cleanup/reset/
sweeps and simulated privileged root-branch reclaim ordering, partial-reclaim
failure restoration and restore-error isolation, nested mode-000
workspace/`.dsh-home` scan/unreadable/soft-reset behavior, durable state
skipping symlinked `sessions`/`storages`/`session_projcache` without outside
deletion, child config, optional-patch fallback keeping the planning guard),
`tests/test_context_guard_sdk.py` (real-SDK fake-SSE model-visible
exclusions/caps/truncation summaries for glob/grep/read, scoped source
semantics, refused internal paths, CRLF/leading-whitespace/multi-file/delete/
move apply_patch bypass refusals, spill `..` traversal and symlink
read/write/edit/apply_patch escape refusals including symlink-component-before-
`..` paths across read/read_image/write/edit/apply_patch Add/Update/Delete/Move
and explicit glob/grep paths plus canonical result filtering, edit
old_string+new_string UTF-8 byte limits, giant inline payload rejection,
guard-unavailable fallback still bounded and spill-cleaned, oversized
transcript/subagent soft reset preserving workspace and next-turn success,
under-bound resume, configured threshold override, and a real-SDK planning turn
with both planning guard and context guard loaded),
`tests/test_worker_isolation.py` (mode-000 workspace/`.dsh-home`
`prepare_session_isolation` in dev fallback and both root branches, lstat-guarded
`.dsh-home/tmp`/`.cache` replacement of outside/inside symlinks, dangling
symlinks, file symlinks, regular files and FIFOs across root/dev branches,
invalid symlinked/non-directory `.dsh-home` rejection, capability-aware
ownership/chmod rollback model (no `CAP_FOWNER`/`CAP_DAC_OVERRIDE`; fails if
supervisor re-chown ordering moves after directory chmod) covering
setup/normalize/chown/rollback-safety, symlink-target preservation rollback,
and `BaseException` propagation rollback, replacement-log-after-success
failure ordering, root owner==uid symlink safety, and child
harness/planning-home prep replacement), `tests/test_workspace.py` (direct
`ensure_dsh_home` lstat/symlink/file/FIFO/socket rejection and creation-race
re-lstat branches plus `ensure_app_tree_writable` root `PermissionError`
surfacing/no-op cases), and
`tests/test_worker_service.py` (completed/error/cancel spill cleanup,
active-turn spill retention, pre-turn/sweep cleanup, supervisor oversized-state
soft reset with safe log, and safe child stderr soft-reset event forwarding
using strict UUID/unknown + expected active-id matching that drops crafted
secret/control/extra-field stderr lines). Existing #57/#53/#62/#91/#93/
harness-plugin/guard tests are updated with new prompt-guidance captures and
stay green. No new dependency or migration is added; diff stays within
`backend/**`.

## Quality checks

```bash
cd backend
uv run ruff format --check .
uv run ruff check .
uv run mypy .
uv run pytest
```

`pre-commit` is configured in `.pre-commit-config.yaml` and runs Ruff and mypy.

For issue #62 verification, targeted backend tests add:

```bash
cd backend
uv run pytest -q tests/test_session_data_storage.py tests/test_data_api.py \
  tests/test_data_rate_limit.py tests/test_trusted_proxy.py
uv run pytest -q tests/test_worker_isolation.py tests/test_plan_sdk.py \
  tests/test_report_progress_sdk.py
cd ../templates/site-starter
pnpm test   # or: node --test tests/atomsData.test.mjs
```

Local runs require real PostgreSQL 16 and Redis 7 (Redis 7.2.5 was used
locally; the limiter relies on standard INCR/TTL/EXPIRE/EVAL Lua support). No
schema migration was added. Docker image/compose changes (`backend/docker-compose.yml`
session-storage volume) remain statically reviewed locally and need Linux Ops
verification in the batch deploy alongside #63/#64/#57/#58/#59.

For issue #162 verification, focused notification settings/delivery/migration
tests are:

```bash
cd backend
uv run pytest -q tests/test_notification_settings_api.py \
  tests/test_notification_delivery.py \
  tests/test_notification_delivery_integration.py \
  tests/test_notification_settings_migration.py
```

They cover GET/PUT shapes without a Telegram key, legacy `telegram` PUT payloads
ignored across valid/invalid/arbitrary shapes (with exact Email-only 409 when
email is enabled and unavailable), webhook/email delivery isolation/SSRF/retry/
backoff/201 timing/concurrency unchanged, no Telegram env fields or logs, and
the no-migration ORM compatibility with the historical legacy DB columns. At
this head the four focused files collect 43 tests and the full backend suite
collects 1348 tests (base `0ee13a9d` also collected 1348: 4 Telegram-specific
delivery tests were removed and 4 legacy-ignore/no-migration/env regression
tests were added).

For issue #168 verification, focused token-limit tests are:

```bash
cd backend
uv run pytest -q tests/test_session_token_limit.py \
  tests/test_session_token_limit_gateway.py tests/test_usage_api.py \
  tests/test_usage_capture.py tests/test_worker_engine.py \
  tests/test_worker_service.py tests/test_plan_flow.py
```

They cover the fixed non-configurable 100M constant/absence of env knob,
multi-provider usage sum/cached-subset boundary, WS message/plan-approve
precedence and no-side-effect rejections, gateway no-forward at/above cap,
real Harness SDK 409-envelope mapping, deterministic mid-turn/planning/queued
failure semantics, post-failure rejection, new-session reset, delayed-persistence
serialization and write-failure in-process usage floor, gateway
exception/abort/cancellation lock release, turn-start fail-closed DB error,
narrow token-limit error heuristic, extra-field ignore, always-present usage
top-level field, and non-model operations allowed at the cap. At this head the
full backend suite collects 1387 tests (base latest main `a40486d` collects
1348; 38 tests in the two issue #168 files plus 1 supervisor token-limit
mapping test, including 5 new round-2 regression tests). Local gates used an
ephemeral loopback PostgreSQL 16.16 (scram-sha-256) and Redis 7.2.5; no
migration was added and Alembic head remains `a3c9e5f7b2d4`.

For issue #81 verification, focused auth tests are:

```bash
cd backend
uv run pytest -q tests/test_auth_unit.py tests/test_auth_api.py
```

They cover the seeded file format, users-file validation/reload/config errors,
hash helper, login/logout/me/cookie/session/rate-limit/proxy/Redis-down, bypass
paths/methods, WebSocket denial and authenticated WS, public health/data POST,
and `/internal/*`. No new dependency or migration was added; local runs used
real loopback PostgreSQL 16.16 (scram-sha-256) and Redis 7.2.5 (the limiter
uses standard INCR/TTL/EXPIRE/EVAL). Ops must
verify the Linux x64 image includes `/app/backend/auth_users.json` and that
production `Secure` cookies/login/logout work over HTTPS.

## Template origin

- Upstream: <https://github.com/s3rius/FastAPI-template>
- Reference: tag `6.1.2` + 2 commits at `f7ed808` (generator tooling, not vendored)
- License: MIT, preserved in [`LICENSE`](./LICENSE) (Copyright (c) 2022 Pavel Kirilin)
- Generated in a temporary directory, then copied into `backend/` without the
  generator's nested `.git`, `.venv`, caches, or `.env`. Disabled template
  options: GraphQL, RabbitMQ, Kafka, NATS, taskiq, fastapi-users/auth, Prometheus,
  Sentry, OTLP, Traefik labels, loguru, gunicorn, self-hosted Swagger UI, CI.
