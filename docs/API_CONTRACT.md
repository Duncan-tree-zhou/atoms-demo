# API Contract

Owner: `Atoms - Product Owner`. This is the detailed interface layer referenced by the PO and both Dev souls. Updated 2026-12-18 (issue #13) for the core Atoms website flow; extended 2026-12-30 (issue #179) for custom session image and MP4 media assets; extended 2026-12-31 (issue #190) for pre-upload image crop & 2560 px web-resolution resize (Option 1A shared WebP blob).

## Rules

- This document is the source of truth for the HTTP and WebSocket interface between `frontend/` and `backend/` (public API) and between the backend API and the internal generation worker.
- A contract change needs a PO-approved issue. Update this file first, then notify both dev bots. Freeze affected endpoints while frontend and backend work on them in parallel.
- The backend implements and tests this contract. The frontend consumes it. If either side finds a mismatch or missing detail, stop and comment on the issue; do not silently diverge.
- Serialize edits to this file through the Product Owner. Do not include secrets, real credentials, or personal data in examples.
- When the backend exposes machine-readable OpenAPI, keep it consistent with this file; the Product Owner reconciles any difference.

## Baseline conventions

- Base path: `/api`.
- Payloads: JSON (`application/json`) unless an endpoint explicitly streams. Content type `application/json` on responses with a body.
- Times: ISO 8601, UTC (`Z` suffix).
- Error envelope: every non-2xx JSON response from the documented `/api` endpoints returns:
  ```json
  {"error": {"code": "<stable_code>", "message": "<human-readable message>"}}
  ```
  Exception: `GET /api/health` `503` keeps the health shape `{"status":"error"}` (documented below).
  Error codes:

  | HTTP | `code` | Meaning |
  |---|---|---|
  | 400 | `invalid_request` | malformed/non-object JSON body or invalid field |
  | 401 | `not_authenticated` | missing, invalid, or expired login session on a protected endpoint |
  | 401 | `invalid_credentials` | login username/password mismatch (same response for unknown user and wrong password) |
  | 404 | `session_not_found` | no session with that id |
  | 404 | `not_found` | unknown route under `/api` |
  | 405 | `method_not_allowed` | unsupported method for a known route |
  | 409 | `turn_in_progress` | session has a `queued` or `generating` turn |
  | 409 | `publish_in_progress` | this session is already `publishing` |
  | 409 | `publish_busy` | another session's publish build is running (global limit 1) |
  | 409 | `session_limit_reached` | creating a session would exceed the maximum of 10 retained sessions; delete a session first |
  | 409 | `session_token_limit_reached` | this session's recorded cumulative token usage reached the fixed 100,000,000 cap; start a new session to continue (turn admission/plan approval only; nothing persisted/started) |
  | 409 | `session_deleting` | session is `deleting`, `delete_ready`, or `delete_failed` (chat/publish not allowed) |
  | 409 | `delete_in_progress` | staged deletion cleanup is already running for this session |
  | 409 | `cleanup_required` | final `DELETE` requested before staged cleanup completed |
  | 409 | `cleanup_already_complete` | staged cleanup already completed; use `DELETE` to finalize |
  | 409 | `route_name_conflict` | a custom published-site route name is already used by another session (submitting more than 1 name is `400 invalid_request`) |
  | 409 | `share_unavailable` | the published site or selected share route is not currently available (not published, offline, deleting, or unknown route) |
  | 409 | `notification_channel_unavailable` | an enabled new-submission notification channel (email) is not configured on this deployment |
  | 409 | `plan_pending` | session is `awaiting_plan`; approve or revise the plan before publishing |
  | 409 | `plan_not_pending` | plan cannot be approved (not the current pending plan, already decided, or session not `awaiting_plan`) |
  | 404 | `plan_not_found` | no plan with that id in this session |
  | 404 | `asset_not_found` | no active media asset (or applicable variant) with that id in this session |
  | 404 | `upload_not_found` | no open, unexpired media upload with that id in this session |
  | 409 | `asset_quota_exceeded` | uploading or retaining the asset would exceed the per-session media quota (300 MiB or 100 assets) |
  | 409 | `asset_not_ready` | requested asset variant or operation is unavailable for the asset's current status (`uploading`, `processing`, or `failed`) |
  | 409 | `upload_incomplete` | upload completion requested with missing/non-contiguous parts, total byte count mismatch, or SHA-256 mismatch |
  | 413 | `payload_too_large` | request body, single media file (>15 MiB image / >100 MiB MP4), or upload part (>8 MiB) exceeds the server limit |
  | 413 | `storage_quota_exceeded` | website data storage quota exceeded for this session/collection |
  | 415 | `unsupported_media_type` | declared or inspected media MIME type, container, or codec is disallowed (including SVG in MVP, non-H.264/AAC MP4, or magic-byte mismatch) |
  | 416 | `range_not_satisfiable` | requested HTTP `Range` header cannot be satisfied for the media variant |
  | 422 | `media_validation_failed` | media file failed decode or safety validation (corrupt file, >40 MP image decompression guard, or MP4 duration >5 minutes) |
  | 429 | `rate_limited` | request rate limit exceeded (public data submission, login, or media asset upload/preview; retry later) |
  | 500 | `internal_error` | unexpected server error |
  | 503 | `service_unavailable` | backend dependency unavailable (not used for `GET /api/health`, which uses `{"status":"error"}`) |
  | 507 | `insufficient_storage` | host media/data disk free space is below the 20% safety watermark; new uploads are rejected |

- Auth: **simple login required** for the console and every `/api/*` endpoint except the explicit public allowlist (see Authentication). A successful login sets the `atoms_session` cookie (HttpOnly); unauthenticated protected requests return `401 not_authenticated`. The console and API are served from the same public origin; published sites under `/p/<id>/` and the public website-data submit endpoint remain publicly accessible without login (session UUID still appears in published site URLs).
- WebSocket endpoint upgrades through the same reverse proxy under `/api`.
- Public reverse proxy must never route `/internal/*` (internal backend-worker API/model gateway).
- Internal API (backend ↔ worker) is not part of this public contract; it lives on the private Compose network and must require an internal shared token. It must never be publicly reachable.

## Data objects

### Session

```json
{
  "id": "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f",
  "title": "New session",
  "status": "idle",
  "published_url": null,
  "published_at": null,
  "last_error": null,
  "created_at": "2026-12-18T12:00:00Z",
  "updated_at": "2026-12-18T12:00:00Z"
}
```

- `id`: server-generated UUIDv4.
- `title`: optional caller-provided title on create (trimmed; empty/whitespace treated as absent); otherwise `"New session"` until the first user message is accepted, when the backend sets it to the first 60 characters of that message text (trimmed, single line). It can be changed at any time via `PATCH /api/sessions/{id}`; a caller-defined title sets caller provenance so a later first-message auto-title does not overwrite it, and a successful rename bumps `updated_at`.
- `status` (one of): `idle` (no turn or publish running; implementation finished or no pending plan), `queued` (turn accepted, waiting for a global generation slot), `generating` (turn running), `awaiting_plan` (a plan was proposed and the session is waiting for the user to approve it or request changes; no turn running; chat is allowed and starts a new planning turn that supersedes the pending plan; publish is rejected with `409 plan_pending`; staged deletion is allowed), `publishing` (manual publish build running), `failed` (last turn or publish failed; see `last_error`), `deleting` (staged deletion cleanup running), `delete_ready` (cleanup completed; session row awaits the final `DELETE` confirmation), `delete_failed` (a staged deletion cleanup step failed; see `last_error`; retry allowed). A new accepted turn, plan approval, or publish clears `failed`/`last_error`. While `status` is `deleting`, `delete_ready`, or `delete_failed`, chat turns and publish are rejected (`409 session_deleting`) and `POST /api/sessions/{id}/delete` starts or retries cleanup. After a successful final `DELETE`, the session no longer exists (`GET` returns `404 session_not_found`).
- `published_url`: `null` until the first successful publish; afterwards the last successful publication URL (`https://atoms.treezh.com/p/<id>/` by default).
- `published_at`: `null` or ISO 8601 UTC time of the last successful publish.
- `last_error`: `null` or a short human-readable error summary.
- `updated_at`: server-maintained; changes whenever any Session field changes (title, status, published fields, last_error) or a message is persisted for the session. Drives `GET /api/sessions` ordering.

### Message

```json
{
  "id": "1f0c4c52-6a1b-4b0f-a9d3-0a0e6a3f7b21",
  "role": "user",
  "content": "Build a landing page for a coffee shop.",
  "turn_id": "39b4a3b0-1f8e-4d6c-8f4c-7a2b1c0d9e8f",
  "created_at": "2026-12-18T12:01:00Z"
}
```

- `role`: `user` or `assistant`.
- `turn_id`: UUID of the turn this message belongs to, or `null` for legacy rows created before turn history existed. New user messages carry the planning turn id (or the execution turn id for an approval message); assistant final messages carry their turn's id.
- User messages are persisted as soon as accepted (even if the turn is later queued, cancelled, or fails). Plan approval persists a user message with content `"Approve plan: <plan title>"` and `turn_id` = the new execution turn id.
- Assistant messages: only final non-empty committed assistant text is persisted/exposed (`role: "assistant"`). A cancelled, failed, or empty-output turn does not create an assistant message row. Tool calls, tool output, system messages, progress/plan control messages, and activity rows are never exposed in messages.

### Plan

```json
{
  "plan_id": "5c2d9a2e-6f14-4c3b-9d1a-2b7e8f0a1c23",
  "turn_id": "39b4a3b0-1f8e-4d6c-8f4c-7a2b1c0d9e8f",
  "title": "Cozy tea shop landing page",
  "summary": "A single responsive page with hero, tea menu, hours, and a simple story section.",
  "steps": [
    {"id": "inspect", "title": "Review the starter template and requirements", "detail": null},
    {"id": "design", "title": "Design the page structure and visual direction", "detail": "Warm palette, hero, menu, hours."},
    {"id": "build", "title": "Build the page", "detail": null}
  ],
  "status": "pending",
  "created_at": "2026-12-19T04:00:00Z",
  "decided_at": null
}
```

- `plan_id`: server-generated UUIDv4; `turn_id`: the planning turn that proposed this plan.
- `title` 1–120 and `summary` 1–400 Unicode code points; `steps` 1–8 items, unique `id` (`^[a-z0-9][a-z0-9_-]{0,23}$`), `title` 1–80 code points, `detail` null or ≤240 code points. Normalization/bounds/sanitization follow the progress-text rules (trim/collapse whitespace, plain text, known secrets redacted, known server paths replaced/stripped, `…[truncated]` marker inside the bound after redaction).
- `status`: `pending` (current proposal awaiting user decision) | `approved` (user approved; starts execution) | `superseded` (the user sent a revision message / started a new planning turn while this plan was pending, the user started staged deletion while it was pending, or the planning turn ended abnormally before completing (cancelled/error/timeout/persistence failure/reconciliation)). `decided_at` is null until approved/superseded (ISO 8601 UTC). Only one plan per session may be `pending` at a time; approved/superseded plans are immutable.
- Within a planning turn only the latest accepted `propose_plan` is stored/exposed as `Turn.plan`; earlier same-turn proposals are discarded (not persisted/exposed and no superseded frame is emitted; the new `plan` frame replaces the turn's plan card). Across turns/awaiting-plan revision/delete/abnormal termination a previously pending plan becomes `superseded`, is persisted, and is broadcast when live.
- Plans are persisted with their turns and returned by `GET /api/sessions/{id}/turns`; the current pending plan is sent once on connect/`plan` frame (including during an active planning turn after `propose_plan`). Invalid/legacy sessions without plan records show none.

### Turn record (history)

```json
{
  "turn_id": "39b4a3b0-1f8e-4d6c-8f4c-7a2b1c0d9e8f",
  "kind": "planning",
  "status": "completed",
  "plan": { "...": "Plan or null" },
  "progress": { "...": "latest/final progress object or null" },
  "activity": [
    {"kind": "thinking", "step": 1, "text": "..."},
    {"kind": "tool_call", "step": 1, "call_id": "call-1", "name": "read", "arguments": "..."},
    {"kind": "tool_result", "step": 1, "call_id": "call-1", "name": "read", "is_error": false, "summary": "..."}
  ],
  "truncated": false,
  "created_at": "2026-12-19T04:00:00Z",
  "updated_at": "2026-12-19T04:00:08Z"
}
```

- `kind`: `planning` (created by an accepted `user_message`, read-only mode, must call `propose_plan`) | `execution` (created by approving a pending plan, normal tools + approved plan context).
- `status`: `running` (active turn) | `completed` | `cancelled` | `error`.
- `plan`: for `planning` turns, the latest Plan proposed in that turn (or null); for `execution` turns `null` (the approved plan lives on its planning turn with `status: "approved"`).
- `progress`: the latest persisted progress snapshot object for the turn (same shape as `progress.progress` in the WS frame), or null for turns with no progress recorded. `Turn.status` is authoritative: if best-effort persistence left `progress.status: "running"` on a terminal turn (`completed`/`cancelled`/`error`), `GET /turns` returns a synthesized terminal progress (`"done"` for completed, `"cancelled"` for cancelled, `"error"` for error; updated_at set to read/reconcile time; keeping latest stage/title/detail/plan/source or a short friendly title/detail when absent); a turn with no progress stays null.
- `activity`: persisted activity in arrival order with these exact bounds/rules:
  - `thinking`: one aggregated item per `(turn_id, step)`, positioned at the step's first thinking chunk arrival; text is the concatenation of chunks bounded to 8000 Unicode code points with `…[truncated]` when exceeded; later chunks append in place.
  - `tool_call`/`tool_result`: at arrival positions; arguments ≤4000, summary ≤1000, same sanitization/bounds/markers as live frames; `call_id` pairs them. `report_progress`/`propose_plan` control tools and blocked planning-mode tool denials never appear.
  - Max 200 activity items per turn. `truncated: true` is set only when the 200-item cap drops further items or a step's aggregated thinking exceeds 8000 code points (freezing that item with the marker; subsequent chunks are not appended). Per-item argument/summary truncation markers alone do not set `truncated`. If the cap lands between a `tool_call` and its `tool_result`, history may contain an unmatched `tool_call`; clients render it as a neutral tool row (name + argument preview + "Activity truncated" state) with no running spinner/animation for historical turns.
  - Sanitization guarantees match progress/activity rules (known secrets redacted, known server paths replaced/stripped, redaction before truncation; plain text). Activity persistence is best-effort: a persistence failure omits those rows (does not set `truncated`) and must not fail the turn; live frames continue.
- `progress` persistence upserts the latest snapshot on each progress change (including final); `activity`/`plan` persist as they occur/broadcast. Startup reconciliation marks interrupted active turns `status: "error"`, updates any persisted progress to `status: "error"` with a short friendly title, and marks any pending plan from those turns `superseded` (decided_at set, persisted; no live broadcast on restart) so no pending plan remains on a non-`awaiting_plan` session.
- Turns, plans, and progress/activity records are stored for existing sessions until final deletion (deleted in the final `DELETE` transaction/cascade with the session and messages); legacy sessions/turns created before this feature have no stored turn records (messages remain; no fabricated progress/activity/plan).

### Stored data record (website data)

```json
{
  "id": "7c1e8a52-9d3b-4f0a-8c2e-1a5b6c7d8e9f",
  "collection": "submissions",
  "submitted_at": "2026-12-19T08:00:00Z",
  "data": {"name": "Ada", "email": "ada@example.com", "message": "Hello!"}
}
```

- Website-generated data (e.g. form submissions) is stored in the session's platform-managed storage folder: **`data/session-storage/<session-id>/`** with append-only **JSON Lines (`.jsonl`, UTF-8)** collection files `data/session-storage/<session-id>/<collection>.jsonl` (one compact JSON object per line, newline-terminated). This folder is deliberately **outside the session-writable workspace tree and outside the worker mounts**: the worker container mounts only `workspaces/` and `staging/`, so the session uid/agent/Vite build cannot read, create, rename, modify or delete storage files or directories. (The platform storage folder is the session project's data folder; it is not placed under `workspaces/<id>/` because the workspace root is session-uid-owned/writable and would allow tampering/rename/symlink attacks.)
- `collection` matches `^[a-z0-9][a-z0-9_-]{0,31}$` (e.g. `submissions`, `contact`); one file per collection.
- Each line has exactly the envelope `{id, collection, submitted_at, data}`: `id` server-generated UUIDv4, `collection` the slug, `submitted_at` server ISO 8601 UTC time, and `data` the client-submitted JSON object as a parsed JSON value re-serialized compactly (no fields added/renamed; whitespace normalized; key order preserved). Lines are written as valid UTF-8 compact JSON with `ensure_ascii=false` and a trailing newline.
- Storage is platform-owned and backend-only: in production the backend API (root) creates `data/session-storage/` and each session folder as real directories mode `0700` owned `root:root`, and `.jsonl` files mode `0600` owned `root:root`; it is the only reader/writer. The backend uses path-safe I/O: validate the slug, resolve/create via directory file descriptors (`openat`/`O_NOFOLLOW`), verify the storage directory and file are real directories/regular files with expected owner/mode (reject symlinks, hard-link tricks or wrong-owner entries), and append with `O_APPEND` single write under a per-session lock (no interleaving; an incomplete/torn trailing line from a crash is ignored as malformed on read; malformed lines are never rewritten). In local/dev/test runs without root capabilities, the same folder uses the backend process uid/gid with mode `0700`/`0600` and the same symlink/ownership checks relative to that uid. Ops may set ownership/mode explicitly; no new mount/compose change is needed (backend already mounts the data dir; worker has no access to `session-storage/`). Storage is never copied into `published/<id>/` or served by `/p/<id>/`; publishing/rebuilding leaves storage unchanged.
- Privacy/capability model (explicit): console APIs (including `GET /api/sessions`, messages, turns, and `GET /api/sessions/{id}/data`) now require a logged-in session (single shared console workspace; accounts are **not** isolated per user — any logged-in account can view/control all sessions), while the public site path `/p/<id>/` and the public write endpoint stay unauthenticated. The session UUID appears in the public site path, so submitted website data is **not per-account or creator-private** and must not be described as such. The public site helper only calls the write endpoint and never embeds/displays a read URL; read API responses and public write responses carry `Cache-Control: no-store`; submitted data values are never logged (no request bodies/PII in logs/errors), never written into messages/WS frames/turns, and never placed in URLs. Per-user isolation and registration are out of scope.
- Deletion: `clean_files` removes `data/session-storage/<id>/` along with the workspace/staging/backups; final `DELETE` removes session DB rows (messages/turns/plans); after cleanup, public POST for deletion statuses returns `404 session_not_found` and `GET /api/sessions/{id}/data` returns `200` empty while the session row still exists (`deleting`/`delete_ready`/`delete_failed`) and `404` after final delete; if `delete_failed` leaves storage, GET returns whatever remains and retry cleanup removes it.
- Limits (enforced server-side; exact): HTTP request body ≤16 KiB (bytes of raw body; global request-size middleware may reject larger bodies earlier with `413 payload_too_large`); `Content-Type` must be `application/json` (charset param allowed; otherwise `400 invalid_request`); body must be one strict JSON object (not array/null/primitive; reject duplicate top-level/nested keys, `NaN`/`Infinity`, and unpaired UTF-16 surrogates with `400 invalid_request`); `data` has ≤50 top-level keys and nesting depth ≤4 (top-level object = depth 1; each nested object/array increments); serialized `data` (compact UTF-8 JSON without envelope) ≤8 KiB measured in bytes; max 1000 valid records per collection file and max 5 MiB total bytes of all `.jsonl` files per session (checked atomically with the append under per-session lock; over → `413 storage_quota_exceeded`); no cap on number of collections other than total storage and slug rules. Rate limit 60 public submissions per minute per (client IP, session) using a Redis fixed-window counter (`ratelimit:data:<session>:<ip>:<window>` TTL ≈ 2 windows) so it survives API restarts; if the limiter store is unavailable, fail closed with `503 service_unavailable`. Stored data values are plain JSON; the console renders them as safe plain text (no HTML injection).

### Session usage (token monitoring)

```json
{
  "session_id": "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f",
  "input_tokens": 1000,
  "output_tokens": 250,
  "cached_input_tokens": 400,
  "total_tokens": 1250,
  "request_count": 3,
  "last_used_at": "2026-12-20T08:00:00Z",
  "by_provider": [
    {
      "provider": "deepseek",
      "input_tokens": 1000,
      "output_tokens": 250,
      "cached_input_tokens": 400,
      "total_tokens": 1250,
      "request_count": 3,
      "last_used_at": "2026-12-20T08:00:00Z"
    }
  ]
}
```

- Usage is recorded per `(session_id, provider)` from **provider-reported** token usage returned for model API calls made through the internal model gateway (currently the only provider is DeepSeek with stable id `"deepseek"`; future providers are added as new provider ids without changing the response shape).
- `input_tokens`: provider-reported prompt/input tokens, including cached input tokens as reported (not double counted in totals); `output_tokens`: provider-reported completion/output tokens (including reasoning tokens the provider counts in completion); `cached_input_tokens`: subset of `input_tokens` served from cache (0 when the provider reports none); `total_tokens = input_tokens + output_tokens`; `request_count`: number of upstream model calls that returned provider-usable usage and were recorded; `last_used_at`: ISO 8601 UTC time of the latest recorded call or `null` when the session has no recorded usage.
- Session totals are the sum of the `by_provider` entries (`by_provider` is ordered by configured provider order; currently `["deepseek"]`); a session with no recorded usage has zero counts, `request_count: 0`, `last_used_at: null`, and `by_provider: []`. Usage is persisted in PostgreSQL, survives restarts, is never derived from message text or client input, and is deleted with the session on the final `DELETE`. Failed/aborted requests without provider usage are not counted; each upstream call with usage is counted once. Usage persistence is best-effort and must never fail, delay, or alter the model response.

### Fixed per-session token limit (100M, non-configurable)

- **Fixed hard cap:** every session has a fixed limit of exactly **100,000,000 tokens** cumulative across all providers (`SESSION_TOKEN_LIMIT_TOKENS = 100_000_000` in backend code). It is **not configurable**: there is no env variable, API request/response field, settings/admin/UI control, or file override to change it; extra limit-like request fields are ignored per the extra-field rule, and no configuration knob implies configurability. Existing sessions are subject to the cap immediately; `GET /api/usage/sessions` always returns the read-only top-level integer `session_token_limit: 100000000`.
- **Session usage for the cap:** the session's recorded cumulative `total_tokens` summed across all providers — `sum(by_provider.total_tokens)` = sum of recorded `input_tokens + output_tokens` across providers, using the same persisted provider-reported usage rows exposed by `GET /api/usage/sessions`. Cached input tokens are a subset of `input_tokens` and are never double counted. The limit is **reached when recorded total >= 100,000,000** (blocked); any total below 100,000,000 allows a turn. A new session starts with its own fresh 100,000,000 cap. No schema migration is needed (enforced from existing usage rows).
- **Turn admission (authoritative pre-check):**
  - Enforced at exactly two existing entry points: the WebSocket `user_message` frame (accepted from session status `idle`, `failed`, or `awaiting_plan`, including a revision) and `POST /api/sessions/{id}/plans/{plan_id}/approve`. Chat intake is the WebSocket `user_message` frame; no new HTTP route is added by this limit.
  - Order/precedence: existing frame/input validation (`invalid_request`), session existence (`session_not_found` where applicable), and status/plan errors (`turn_in_progress`, `publish_in_progress`, `session_deleting`, `plan_not_found`, `plan_not_pending`) keep their current precedence; the cap check runs after those checks and before any side effect.
  - WS `user_message` at/above the cap: send `{"type":"error","code":"session_token_limit_reached","message":"This session has reached its 100M token limit. Start a new session to continue."}`; the connection stays open; nothing is persisted or started (no user message/turn rows, no pending-plan supersede, no status/title/`last_error`/`updated_at` change, no progress/status/session frames). An `awaiting_plan` session keeps its pending plan.
  - Plan approval at/above the cap: HTTP `409` with envelope `{"error":{"code":"session_token_limit_reached","message":"This session has reached its 100M token limit. Start a new session to continue."}}` and `Cache-Control: no-store`; the plan remains `pending`, the session remains `awaiting_plan`, and nothing is persisted (no approval message/execution turn/state or broadcast change). The exact approval precedence is documented on the approval endpoint.
- **Mid-turn model-call gate and queued-turn start gate:**
  - Before forwarding **each** upstream model call for a session (session-attributed gateway `POST` messages/chat-completions calls), the internal LLM gateway checks the session's recorded cumulative `total_tokens` plus a process-local conservative floor of provider-reported usage from completed calls that is not yet confirmed persisted. Session-attributed model calls are serialized per session by an in-process lock so at most one upstream model call can be in flight per session at a time; the next call's pre-check runs only after the previous call's response stream ends and its provider-reported usage is accounted (before releasing the lock). At/above 100,000,000 it MUST NOT forward the call to the provider and instead returns a controlled internal error carrying code `session_token_limit_reached` and the exact message above, so the Harness/worker stops the turn deterministically. The current response is never delayed waiting for usage persistence.
  - **Accounting / persistence residual:** usage persistence remains best-effort and is never awaited on the current response stream. If persistence is delayed or fails, the in-process floor still counts the completed provider-reported usage against the cap for the remaining API process lifetime (safe warning logged; no silent cap undercount in-process), though `GET /api/usage/sessions` persisted rows may undercount until/unless persistence succeeds and a process restart loses unpersisted usage. This serialization/floor is process-local: the deployment runs one API process (`workers_count=1`, matching the in-memory turn coordinator); multiple API worker processes are unsupported and would not share in-flight accounting (per-session serialization must be added before scaling API workers).
  - At turn start (including a queued turn that was accepted before the cap was reached), the coordinator checks the recorded cumulative total before any model/tool execution. A queued turn that starts at/above the cap fails deterministically without running model/tool code. If the turn-start usage check itself cannot read persisted usage, the turn fails closed before any workspace/model/tool execution with deterministic `internal_error` (`turn_finished` error code `internal_error`, message `The session token limit could not be verified.`, final progress `error`, session `failed` with matching `last_error`, no assistant row).
  - **Deterministic turn failure semantics:** when a turn fails because of the cap (mid-turn gate rejection or queued-start gate), the server emits a final `progress` frame with `status: "error"`, then `turn_finished` with `finish_reason: "error"`, `error: {"code":"session_token_limit_reached","message":"This session has reached its 100M token limit. Start a new session to continue."}`, session `status: "failed"` with matching `last_error`, and no assistant message row; no further model or tool calls occur after the gate rejects. For a planning turn this follows abnormal planning termination (any pending plan is superseded and persisted/broadcast; no workspace mutation). For an execution turn, earlier completed tool work/activity is retained in history. After a cap-failed turn the session stays `failed` and further `user_message` chat attempts return the cap error; further plan approvals follow the approval precedence above (a valid current pending plan in `awaiting_plan` at/above the cap returns `409 session_token_limit_reached`; existing plan-state errors keep their precedence, so a decided/non-pending plan or non-`awaiting_plan` session still returns `409 plan_not_pending`). A new session is unaffected.
  - **Honest overshoot:** token usage is provider-reported after an upstream call completes. An upstream model call already in flight when the cap is reached may finish and push the accounted/recorded total slightly above 100,000,000 (at most that in-flight call). Once the next call's pre-check sees the accounted total >= 100,000,000 (persisted rows or in-process floor), no new upstream model call is forwarded. Usage is never derived from message text or client input.
- **Operations still allowed at the cap:** reading sessions/messages/turns, reading usage monitoring, website data reads, config changes, share/QR, notification settings, publish (manual build does not call models), and staged/final deletion remain allowed at/above the cap. Only new model-calling generation is blocked. Existing published sites remain served.
- **Read-only exposure:** `GET /api/usage/sessions` includes the top-level fixed integer `"session_token_limit": 100000000` in every response (empty, single-provider, or multi-provider sessions), always present and read-only; the `sessions` array and per-session shape are unchanged. No endpoint accepts changing the limit and `GET /api/sessions`/other responses are unchanged.

### Session route configuration

```json
{
  "session_id": "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f",
  "route_names": ["my-shop"],
  "default_route_name": "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f",
  "default_url": "https://aether.treezh.com/p/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/",
  "routes": [
    {"name": "my-shop", "url": "https://aether.treezh.com/p/my-shop/", "is_default": false},
    {"name": "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f", "url": "https://aether.treezh.com/p/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/", "is_default": true}
  ]
}
```

- `route_names`: the session's custom published-site access route aliases in saved order (0 or 1 items; max 1 custom alias; canonical lowercase); each custom alias serves the same published site as the immutable default URL under `/p/<route-name>/` (default `/p/<session-id>/` always remains available and cannot be removed). An empty list means only the default route exists.
- Route-name rules (enforced server-side): after trimming leading/trailing whitespace, ASCII-lowercased, each name matches `^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$` (1–64 chars, lowercase ASCII letters/digits/hyphen, starts and ends alphanumeric); it must not be in UUID format (`8-4-4-4-12` hex) because UUID paths are reserved for default session routes. Names are compared after normalization (so `My-Shop`, `my-shop`, and ` my-shop ` are the same name). A request may contain at most 1 name; any submitted array with more than 1 item (including repeated names) is rejected `400 invalid_request` before per-item/duplicate/conflict checks. Custom route names are globally unique across sessions (including sessions in deletion statuses until final `DELETE`); a normalized name used by another session returns `409 route_name_conflict`.
- `routes`: the custom route in saved order (0 or 1 custom entry, `is_default: false`) followed by the default session route (`is_default: true`); `url` is absolute using the configured public origin with a trailing slash. The default URL in the existing `Session.published_url` field remains the `/p/<session-id>/` URL and is unaffected by custom aliases.
- Serving semantics: when a session is published and online, each configured custom alias (at most one) `https://<origin>/p/<name>/` serves the same static published snapshot as `/p/<session-id>/` (relative assets resolve, plain static files, no SPA history fallback, no directory listing), and `/p/<name>` redirects `308` to `/p/<name>/`. Before the first publish, during offline deletion statuses, or after cleanup, custom alias URLs return `404`. Custom aliases never expose files from another session and alias resolution rejects non-canonical/encoded path tricks. Existing `/p/<session-id>/` behavior is unchanged.
- Route-name persistence and lifecycle: a session's custom alias (0 or 1) is stored in PostgreSQL with a global unique constraint and updated atomically; concurrent updates that claim the same name result in exactly one success and the others `409 route_name_conflict`. Final session `DELETE` removes the alias records (freeing the names); staged deletion takes the site and aliases offline in `take_site_offline` and rejects config changes while the session is in `deleting`/`delete_ready`/`delete_failed`.
- Website data helper under a custom alias: published `index.html` includes `<meta name="atoms-session-id" content="<session-id>">` so the template `submitFormData` helper resolves the session id even when the visitor accesses the site through `/p/<route-name>/` (the helper checks this meta tag first, then the UUID pathname match, then `VITE_SESSION_ID`). Existing sites published before this change keep working at their UUID URL; republish to refresh the meta tag before relying on data submission through a custom alias.

### Site share kit

```json
{
  "session_id": "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f",
  "published": true,
  "title": "Petal & Pine",
  "description": "Hand-poured candles and seasonal gifts.",
  "image_url": "https://aether.treezh.com/p/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/share-card.png",
  "favicon_url": "https://aether.treezh.com/p/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/favicon.svg",
  "published_at": "2026-12-20T12:00:00Z",
  "urls": [
    {"name": "petal-pine", "url": "https://aether.treezh.com/p/petal-pine/", "is_default": false},
    {"name": "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f", "url": "https://aether.treezh.com/p/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/", "is_default": true}
  ]
}
```

- `published`: `true` when the session has a published snapshot and is online (`published_url` is set and session status is not `deleting`/`delete_ready`/`delete_failed`); `false` before the first publish or while offline.
- `title`: published site `<title>` after publish-time normalization (see Published share metadata and assets), or the session `title` when not published. Non-empty string.
- `description`: normalized published site description; `null` when not published or unavailable.
- `image_url`: absolute `http(s)` share-card image URL (either the site's own published file under the default route URL, such as `.../share-card.png`, or a preserved absolute external `og:image`); `null` when not published or when a legacy published snapshot has no usable image yet (republish fixes it).
- `favicon_url`: absolute `http(s)` URL of the site's published favicon file under the default route URL, or an external absolute favicon URL; `null` when not published, unavailable, or the favicon is an inline `data:` URI.
- `published_at`: ISO 8601 UTC time of the last successful publish; `null` when not published.
- `urls`: the session's shareable published-site URLs for the current published snapshot: the custom route alias (0 or 1, in saved order) followed by the immutable default route, using the same `{name, url, is_default}` shape and ordering as route config `routes` (default `name` = session UUID); empty array when not published or in a deletion status. The custom route alias is reused as a share target (QR/link/copy).
- Responses are `Cache-Control: no-store`.

### Published share metadata and assets

- During publish, before the atomic snapshot swap, the publish pipeline normalizes the staged `index.html` using the same tag-aware scanning as the `atoms-session-id` injection (comments, `<template>`, and inert raw-text elements are never treated as markup). The published outer document must contain:
  - exactly one `<meta name="atoms-session-id" content="<session-id>">` (existing behavior unchanged);
  - exactly one non-empty `<title>`: use the first existing outer-document `<title>` text when non-empty after whitespace collapse/trim and not equal to the starter placeholder `Starter Site`; otherwise use the session `title`; collapse whitespace, trim, truncate to 120 characters, HTML-escape when serialized; remove extra outer-document `<title>` elements;
  - exactly one `<meta name="description" content="...">`: use the first existing non-empty value not equal to the starter placeholder `A minimal Vite + React starter site`; otherwise fallback `"{title} — website built with Aether."`; collapse whitespace, trim, truncate to 200 characters, HTML-attribute-escape; remove extra description metas;
  - exactly one each of `og:title` (= title), `og:description` (= description), `og:type` (`website`), `og:image` (absolute `http(s)` URL), `twitter:card` (`summary_large_image`), `twitter:title` (= title), `twitter:description` (= description), `twitter:image` (= `og:image`); replace conflicting existing values/duplicates while keeping other head tags. Existing absolute `http(s)` `og:image` values are preserved as-is; a local `og:image` value (relative or root-relative path) resolves to the absolute default-route URL `<public_origin>/p/<session-id>/<resolved path>` if that regular file exists inside the staged snapshot (reject `..`/symlink escapes); otherwise fallback applies. Fallback image: if the staged snapshot already contains a regular file `share-card.png` at its root, use it; otherwise copy the platform default 1200×630 PNG share card into the staged snapshot root as `share-card.png` (root-owned, mode `0644`) and use `<public_origin>/p/<session-id>/share-card.png`. Never emit `javascript:`/`data:` URLs for `og:image`. All serialized values are HTML-escaped.
  - exactly one `<link rel="icon" ...>`: keep a valid existing icon link when its href is an absolute `http(s)` URL, a `data:` URI, or a local file path (relative or root-relative) resolving to an existing regular file inside the staged snapshot; normalize a local root-relative href `/x` (not `//host`) to relative `./x` so the icon resolves under `/p/<id>/` and `/p/<alias>/`; otherwise replace/inject `<link rel="icon" type="image/svg+xml" href="./favicon.svg">` and ensure the staged snapshot root has a regular `favicon.svg` (copy the platform default SVG favicon if absent; never overwrite an existing `favicon.svg`). Remove extra icon links.
- Normalization is idempotent, preserves valid author metadata and unrelated head tags, only touches files inside the staged snapshot, and runs atomically with the existing `atoms-session-id` injection before the snapshot swap; any failure fails the publish and leaves the previous published snapshot, `publish.json`, and session publication fields untouched. Existing published snapshots are not modified until republished.
- `GET /api/sessions/{id}/share` extracts `title`/`description`/`image_url`/`favicon_url` from the published snapshot using the same rules (read cap 512 KiB for `index.html`; missing/unreadable tags fall back to the session title/fallback description; missing image/favicon files yield `null`). Template and worker guidance (owned by the frontend/backend issues respectively) must make generated sites set a real site title, description, favicon, and optional own `og-image`/`share-card.png` image so shared previews are site-specific.

### Notification settings

```json
{
  "session_id": "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f",
  "webhooks": [
    {"url": "https://hooks.example.com/aether-submissions", "enabled": true}
  ],
  "email": {"enabled": false, "recipients": []},
  "available": {"webhook": true, "email": false}
}
```

- `webhooks`: 0–3 entries in saved order; each `url` is trimmed, absolute `https://` URL with a host, no username/password, max 512 characters; duplicate URLs after trim are rejected; `enabled` is a boolean. Plain `http://` is rejected.
- `email`: `{enabled: boolean, recipients: [string]}`; 0–3 unique recipients, trimmed, max 254 characters, basic `local@domain.tld` format, duplicates rejected case-insensitively; `enabled: true` requires at least one recipient.
- `available`: computed per request from platform configuration and never persisted: `webhook` is always `true`; `email` is `true` iff `ATOMS_SMTP_HOST` and `ATOMS_SMTP_FROM` are configured. Defaults for a session with no saved settings: empty webhooks, email disabled with empty recipients.
- Platform credentials/tokens are never returned in API responses, persisted in the config, or written to logs; `Cache-Control: no-store`.

### Notification delivery semantics

- Only successful public submissions (`201` from `POST /api/public/sessions/{id}/data/{collection}`) trigger notifications; validation/rate-limit/quota/404 failures trigger none. After the record is appended, notification delivery is scheduled asynchronously (in-process background work with bounded concurrency ≤10 active delivery units; no new queue service) and is best-effort: scheduling/delivery failures/timeouts never change, delay, or roll back the `201` response or stored record, and pending deliveries may be lost on process restart. Each enabled channel/target (webhook or recipient) is attempted independently; failures are isolated and never block other channels. No ordering or exactly-once guarantee.
- Record data values, recipient addresses, webhook URLs (query strings), SMTP credentials, and notification bodies must never be written to logs or error messages; log only sanitized channel/attempt/status summaries.
- **Webhook:** for each enabled webhook, HTTP `POST` to the configured URL with `Content-Type: application/json`, `User-Agent: Aether-Notify/1.0`, and body:
  ```json
  {
    "event": "data.submitted",
    "session_id": "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f",
    "session_title": "Petal & Pine",
    "collection": "submissions",
    "record": {
      "id": "7c1e8a52-9d3b-4f0a-8c2e-1a5b6c7d8e9f",
      "collection": "submissions",
      "submitted_at": "2026-12-20T12:00:00Z",
      "data": {"name": "Ada", "email": "ada@example.com"}
    }
  }
  ```
  Success = any HTTP 2xx response. Timeout 5 s per attempt; max 3 attempts total with backoff 0.5 s then 2 s; do not follow redirects. SSRF protection: resolve the host and refuse to connect when any resolved address is loopback, private, link-local, multicast, reserved, or unspecified; pin/re-check the resolved address at connection time (tests may inject a fake transport/DNS resolver). Never include credentials in the URL.
- **Email:** when email is enabled and available, send one plain-text email per recipient through platform SMTP configured by env `ATOMS_SMTP_HOST`, `ATOMS_SMTP_PORT` (default `587`), `ATOMS_SMTP_USERNAME`, `ATOMS_SMTP_PASSWORD`, `ATOMS_SMTP_FROM`, `ATOMS_SMTP_STARTTLS` (default `true`). Subject `[Aether] New submission: <session_title> (<collection>)` (strip CR/LF from interpolated values, cap length); plain-text body with session title, collection, `submitted_at`, record id, and top-level `field: value` lines (nested values compact JSON), truncated to ≤8000 characters. No HTML. Timeout 10 s per attempt; max 3 attempts with the same backoff; success = SMTP accepts the message. Failure for one recipient does not stop other recipients or channels.
- Public submissions are still rate-limited and quota-checked exactly as before; notification work must not delay the response or the rate-limit limiter and must not change 201 response fields/headers.

### MediaAssetVariant

```json
{
  "name": "web",
  "mime_type": "image/webp",
  "size_bytes": 218400,
  "width": 2560,
  "height": 1707,
  "duration_ms": null,
  "content_url": "/api/sessions/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/assets/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d/content?variant=web"
}
```

- `name` (one of): `"source"` | `"web"` | `"thumb"` | `"poster"` | `"agent_preview"`.
  - Ready **static `image` assets (Option 1A — newly uploaded `image/jpeg`, `image/png`, single-frame `image/webp`, and single-frame `image/gif`)** produce:
    - `source` and `web`: backend normalizes EXIF orientation into pixel data, strips all EXIF/GPS/XMP/IPTC metadata, downscales the longest edge proportionally to **≤2560 px** (`IMAGE_WEB_MAX_EDGE = 2560`, **never upscaling** — images/crops already ≤2560 px retain their exact pixel dimensions), preserves 8-bit Alpha transparency (RGB when opaque, RGBA when transparent), encodes one canonical WebP (`image/webp`), and binds **both** `source` and `web` `media_variants` rows to the **same content-addressed `media_blobs` row** (`blob_id`, `mime_type: "image/webp"`, identical `size_bytes`/`width`/`height`; deduplicated `put_private_blob` upload with zero private OSS redundancy; `media_blobs.ref_count` increments once per variant referencing the blob and decrements cleanly per variant on deletion/GC).
    - `thumb`: static WebP (`image/webp`), longest edge ≤480 px (never upscaled) — unchanged.
    - `agent_preview`: JPEG (`image/jpeg`), longest edge ≤1024 px and ≤150 KiB — unchanged.
    - **Backward compatibility with pre-existing assets:** static image assets uploaded prior to Option 1A may retain distinct `source` (`image/jpeg`, `image/png`, `image/gif`, or `image/webp` at original resolution) and `web` (`image/webp` ≤2048 px) blobs; all read, preview, publish (`/m/<public_token>/<variant>.<ext>`), and deletion/GC flows continue to serve and reclaim them transparently with zero DB migration.
  - Ready **multi-frame animated `image` assets (`n_frames > 1`)** preserve animation under bounded frame/total-pixel safety guards (`MAX_ANIMATED_GIF_FRAMES = 120`, `MAX_ANIMATED_GIF_TOTAL_PIXELS = 48_000_000`; `422 media_validation_failed` when exceeded), downscaling every frame proportionally to longest edge **≤1280 px** (`ANIMATED_IMAGE_MAX_EDGE = 1280`, never upscaled) and stripping metadata to protect the 1 GiB backend container and OSS quota:
    - Multi-frame animated GIF (`image/gif`, `n_frames > 1`): `source` is sanitized animated GIF (`image/gif`, longest edge ≤1280 px), `web` is animated WebP (`image/webp`, longest edge ≤1280 px), `thumb` is static WebP first frame (≤480 px), and `agent_preview` is JPEG first frame (≤1024 px and ≤150 KiB).
    - Multi-frame animated WebP (`image/webp`, `n_frames > 1`): encoded as canonical animated WebP (`image/webp`, longest edge ≤1280 px, preserving frame durations and loop count) with **both** `source` and `web` bound to the **same content-addressed `media_blobs` row** (`mime_type: "image/webp"`, `ref_count` incremented per variant), while `thumb` (static WebP first frame ≤480 px) and `agent_preview` (JPEG first frame ≤1024 px and ≤150 KiB) remain unchanged.
  - Ready `video` assets (MP4 H.264/AAC) produce: `source` (lossless faststart-remuxed `video/mp4` via `ffmpeg -c copy -movflags +faststart`), `poster` (WebP `image/webp`, longest edge ≤1280 px extracted from a usable opening video frame), `thumb` (WebP `image/webp`, longest edge ≤480 px), and `agent_preview` (JPEG `image/jpeg`, longest edge ≤1024 px and ≤150 KiB, derived from the poster frame).
- `mime_type`: canonical verified IANA MIME string (`image/jpeg`, `image/png`, `image/webp`, `image/gif`, or `video/mp4`).
- `size_bytes`: non-negative integer byte size of this variant.
- `width`, `height`: positive pixel dimensions (`width >= 1`, `height >= 1`), or `null` when unavailable.
- `duration_ms`: positive integer duration in milliseconds for video `source` variants, else `null`.
- `content_url`: root-relative authenticated draft preview/playback path (`/api/sessions/{session_id}/assets/{asset_id}/content?variant=<name>`). Never exposes bucket names, OSS endpoints, storage keys, presigned query tokens, or server filesystem paths.

### MediaAsset

```json
{
  "id": "4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d",
  "session_id": "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f",
  "kind": "image",
  "status": "ready",
  "display_name": "Hero Coffee Pour",
  "original_filename": "hero-coffee.jpg",
  "mime_type": "image/webp",
  "size_bytes": 218400,
  "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
  "width": 2560,
  "height": 1707,
  "duration_ms": null,
  "alt_text": "Barista pouring latte art into a ceramic cup",
  "tags": ["hero", "coffee"],
  "error_code": null,
  "error_message": null,
  "variants": [
    {
      "name": "thumb",
      "mime_type": "image/webp",
      "size_bytes": 24510,
      "width": 480,
      "height": 320,
      "duration_ms": null,
      "content_url": "/api/sessions/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/assets/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d/content?variant=thumb"
    },
    {
      "name": "web",
      "mime_type": "image/webp",
      "size_bytes": 218400,
      "width": 2560,
      "height": 1707,
      "duration_ms": null,
      "content_url": "/api/sessions/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/assets/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d/content?variant=web"
    },
    {
      "name": "source",
      "mime_type": "image/webp",
      "size_bytes": 218400,
      "width": 2560,
      "height": 1707,
      "duration_ms": null,
      "content_url": "/api/sessions/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/assets/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d/content?variant=source"
    },
    {
      "name": "agent_preview",
      "mime_type": "image/jpeg",
      "size_bytes": 78420,
      "width": 1024,
      "height": 683,
      "duration_ms": null,
      "content_url": "/api/sessions/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/assets/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d/content?variant=agent_preview"
    }
  ],
  "created_at": "2026-12-30T10:00:00Z",
  "updated_at": "2026-12-30T10:00:03Z"
}
```

- `id`: server-generated UUIDv4.
- `session_id`: owning session UUIDv4.
- `kind` (one of): `"image"` | `"video"`.
- `status` (one of): `"uploading"` | `"processing"` | `"ready"` | `"failed"` | `"deleting"` | `"deleted"`. Active session listings return only non-deleted bindings (`uploading`, `processing`, `ready`, `failed`).
- `display_name`: trimmed plain-text label, 1–200 Unicode code points (default derived from sanitized `original_filename` stem when omitted on upload init, bounded to 200 code points).
- `original_filename`: sanitized basename only (path separators, null bytes, and ASCII control chars stripped; 1–255 Unicode code points; never contains a directory path). Preserves the client-submitted basename even when static image normalization converts the stored canonical format to WebP.
- `mime_type`: canonical verified MIME type of the stored `source` variant once `ready` (`image/webp` for newly uploaded static images and multi-frame animated WebP under Option 1A; `image/gif` for multi-frame animated GIF; `video/mp4` for MP4 video; pre-existing static image assets created before Option 1A may retain `image/jpeg`/`image/png`/`image/gif`); during `uploading`/`processing` reflects the validated `declared_mime`.
- `size_bytes`: integer byte size — declared upload size while `uploading`/`processing`; once `ready`, the verified canonical stored `source` blob size (under Option 1A for newly uploaded static images, `MediaAsset.size_bytes` and `MediaQuota.used_bytes` record the normalized WebP size rather than the raw pre-normalization upload size); `0` once `failed` after temp cleanup so failed items consume zero byte quota.
- `sha256`: lowercase 64-hex SHA-256 of the verified canonical stored `source` blob once `ready` (matching the shared `web` blob digest for Option 1A static images and multi-frame animated WebP), or `null` while `uploading`/`processing`/`failed`.
- `width`, `height`: positive integer pixels of the canonical stored `source` variant once `ready` (post-EXIF-orientation normalization and post-downscale cap for images — ≤2560 px longest edge for static images, ≤1280 px for multi-frame animated GIF/WebP, never upscaled; display dimensions for video), or `null` while `uploading`/`processing`/`failed`.
- `duration_ms`: positive integer milliseconds for `video` once probed, else `null`.
- `alt_text`: `null` or trimmed plain-text accessibility description (≤500 Unicode code points).
- `tags`: array of 0–16 unique normalized plain-text tags (each trimmed, internal whitespace collapsed to one space, 1–32 Unicode code points, no control chars, deduplicated case-insensitively preserving order).
- `error_code`: stable machine-readable error code when `status: "failed"` (e.g. `unsupported_media_type`, `media_validation_failed`, `payload_too_large`, `internal_error`), else `null`.
- `error_message`: short sanitized plain-text error summary when `status: "failed"` (≤300 chars; never contains server paths, secrets, or raw `ffmpeg`/decoder traces), else `null`.
- `variants`: array of `MediaAssetVariant` objects in deterministic order (`thumb`, `poster`, `web`, `source`, `agent_preview` as applicable; `[]` while `uploading`/`processing`/`failed`).
- `created_at`, `updated_at`: ISO 8601 UTC (`Z` suffix).
- Zero server-path exposure: no filesystem paths, bucket names, OSS endpoints, object keys, or signed URLs ever appear in `MediaAsset`.

### MediaUploadInit

```json
{
  "upload_id": "9f1c2e3a-4b5c-4d6e-8f7a-0b1c2d3e4f5a",
  "asset_id": "4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d",
  "part_size_bytes": 4194304,
  "max_parts": 25,
  "expires_at": "2026-12-30T11:00:00Z"
}
```

- `upload_id`: server-generated UUIDv4 identifying the chunked upload session.
- `asset_id`: server-generated UUIDv4 of the newly created `MediaAsset` (`status: "uploading"`).
- `part_size_bytes`: server-recommended nominal part size in bytes (default `4194304` = 4 MiB). Each uploaded part must be `1 .. 8388608` bytes (hard max **8 MiB**).
- `max_parts`: positive integer maximum part number allowed for this upload (`>= ceil(size_bytes / part_size_bytes)`, capped at `64`).
- `expires_at`: ISO 8601 UTC expiry time (default 1 hour from creation). Expired uploads reject further parts/completion with `404 upload_not_found`, release their reserved session quota, and have temporary part files cleaned asynchronously.

### MediaUploadPartResult

```json
{
  "part_no": 1,
  "size_bytes": 4194304,
  "sha256": "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
}
```

- `part_no`: 1-based integer part index (`1 .. max_parts`).
- `size_bytes`: exact bytes received and persisted for this part (`1 .. 8388608`).
- `sha256`: server-computed lowercase 64-hex SHA-256 digest of the received part bytes.

### MediaQuota

```json
{
  "used_bytes": 12582912,
  "limit_bytes": 314572800,
  "asset_count": 4,
  "max_assets": 100
}
```

- `used_bytes`: total bytes currently counted against the session's 300 MiB quota — sum of verified stored `size_bytes` for active `ready` session assets (under Option 1A, the normalized canonical WebP size for static images rather than the raw upload size) plus reserved declared `size_bytes` for open, unexpired `uploading` and in-flight `processing` assets (`failed` assets retain no media blobs and contribute `0` bytes; soft-deleted assets never count toward `used_bytes` even if a live published snapshot still pins their immutable blob).
- `limit_bytes`: fixed per-session byte cap (`314572800` = 300 MiB).
- `asset_count`: current count of active (non-deleted) assets bound to the session (`uploading`, `processing`, `ready`, `failed`). Soft-deleting an asset immediately frees its count and byte slot.
- `max_assets`: fixed per-session asset count cap (`100`).

### MediaDeleteResult

```json
{
  "deleted": true,
  "asset_id": "4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d",
  "still_used_by_published": false
}
```

- `deleted`: always `true` on `200`.
- `asset_id`: UUIDv4 of the soft-deleted asset.
- `still_used_by_published`: `true` if the session's currently live published snapshot still holds an active `published_snapshot` binding for this asset (allowing the UI to inform the user that the live published site stays intact until the next publish), else `false`.

### Media validation, quotas, and security rules (MVP)

- **Allowed formats & safety validation:**
  - **Images (`kind: "image"`):** allowed upload MIME types are strictly `image/jpeg`, `image/png`, `image/webp`, `image/gif`. **SVG (`image/svg+xml`) is forbidden in MVP** and rejected with `415 unsupported_media_type` at both upload init and content inspection. Authoritative server per-file upload cap is **≤ 15 MiB (`15728640` bytes)** (`413 payload_too_large`; the console client may accept larger static files up to 40 MiB for local browser crop/downscale before upload, while the actual payload submitted to `POST /uploads` must still satisfy ≤15 MiB). Server validates magic bytes AND performs real image decode; decompression-bomb guard enforces `width * height <= 40000000` (**≤ 40 MP**; `width >= 1`, `height >= 1`) (`422 media_validation_failed`).
    - **Static image normalization (Option 1A):** for newly uploaded static images (`image/jpeg`, `image/png`, single-frame `image/webp`, and single-frame `image/gif`), processing normalizes EXIF orientation into pixel data, strips all EXIF/GPS/XMP/IPTC metadata, downscales the longest edge proportionally to **≤ 2560 px** (`IMAGE_WEB_MAX_EDGE = 2560`, **never upscaling**), preserves 8-bit Alpha transparency, encodes one canonical WebP (`image/webp`), and binds **both** `source` and `web` `media_variants` rows to the **same content-addressed `media_blobs` row** (`blob_id`, `mime_type: "image/webp"`, deduplicated `put_private_blob` upload; `media_blobs.ref_count` increments once per variant referencing it and decrements cleanly per variant on deletion/GC; `MediaAsset.mime_type = "image/webp"`, and `MediaAsset.size_bytes` / `quota.used_bytes` record the normalized WebP size). Pre-existing assets whose `source` retained original JPEG/PNG/GIF remain 100% backward compatible. `thumb` (static WebP ≤480 px, never upscaled) and `agent_preview` (JPEG ≤1024 px / ≤150 KiB) remain unchanged.
    - **Multi-frame animated images (`n_frames > 1`):** bounded by `MAX_ANIMATED_GIF_FRAMES = 120` (≤120 frames) and `MAX_ANIMATED_GIF_TOTAL_PIXELS = 48_000_000` (≤48M total decoded pixels across frames; `422 media_validation_failed` if exceeded), with every frame downscaled proportionally to longest edge **≤ 1280 px** (`ANIMATED_IMAGE_MAX_EDGE = 1280`, never upscaled) and metadata stripped to protect the 1 GiB backend container and OSS quota:
      - Multi-frame animated GIF (`image/gif`, `n_frames > 1`): preserves animation; `source` is sanitized animated GIF (`image/gif`, ≤1280 px), `web` is animated WebP (`image/webp`, ≤1280 px), `thumb` (static WebP first frame ≤480 px) and `agent_preview` (JPEG first frame ≤1024 px / ≤150 KiB) remain unchanged.
      - Multi-frame animated WebP (`image/webp`, `n_frames > 1`): preserves animation (durations & loop count); encoded as canonical animated WebP (`image/webp`, ≤1280 px) with **both** `source` and `web` bound to the same content-addressed `media_blobs` row (`ref_count` incremented per variant), while `thumb` (static WebP first frame ≤480 px) and `agent_preview` (JPEG first frame ≤1024 px / ≤150 KiB) remain unchanged.
  - **Videos (`kind: "video"`):** allowed MIME type is strictly `video/mp4` (other containers such as WebM/MOV/MKV are rejected with `415 unsupported_media_type`). Single MP4 size ≤ **100 MiB (`104857600` bytes)** (`413 payload_too_large`). Server validates container and codecs via `ffprobe`: requires at least one **H.264 (`h264`)** video stream and either no audio or **AAC (`aac`)** audio (any other codec → `415 unsupported_media_type`; no heavy server-side transcoding in MVP), and positive duration ≤ **5 minutes (`300000` ms)** (`422 media_validation_failed`). Processing runs lossless `ffmpeg -c copy -movflags +faststart` with bounded subprocess timeouts/limits and extracts `poster` (WebP ≤1280 px), `thumb` (WebP ≤480 px), and `agent_preview` (JPEG ≤1024 px / ≤150 KiB).
  - **Backward compatibility:** Option 1A introduces **zero breaking changes**, **zero DB migrations**, and **zero Ops/CDN changes** — all 9 media HTTP endpoints, status codes, error codes, WS frames, `aetherAssets.js`, publish snapshot `/m/<public_token>/<variant>.<ext>` rules (Caddy and Aliyun CDN already allow `source.webp` and `web.webp` alongside legacy `source.jpg`/`source.png`/`source.gif`), and 3-step deletion semantics remain 100% compatible.
- **Per-session & host limits:** per-session total ≤ **300 MiB (`314572800` bytes)** and ≤ **100 active assets** (quota checks and reservations on upload init are serialized per session so concurrent uploads cannot race past the limits). Host disk safety watermark: **≥ 20% free disk space** on the configured media/data filesystem (`statvfs`); when below 20%, new upload init and part upload requests are rejected with `507 insufficient_storage` (`{"error":{"code":"insufficient_storage","message":"Server media storage is temporarily full. Please try again later."}}`).
- **Streaming upload bypass:** `PUT /api/sessions/{id}/assets/uploads/{upload_id}/parts/{part_no}` (canonical path, `PUT` only) MUST bypass the global 1 MiB in-memory buffer in `BodySizeLimitMiddleware` (while `AuthMiddleware` remains outermost and rejects unauthenticated requests with `401 not_authenticated` before any body bytes are read). The handler streams request chunks incrementally to temp storage with a hard **8 MiB (`8388608` bytes)** per-part cap, returning `413 payload_too_large` immediately if `Content-Length` or streamed bytes exceed 8 MiB.
- **Rate limits (Redis fixed-window, fail-closed `503 service_unavailable` if Redis unavailable, `429 rate_limited` + `Retry-After` when exceeded, using the trusted `X-Real-IP` rule):**
  - `POST /api/sessions/{id}/assets/uploads`: **30 / 60 s** per `(client IP, session)` (`ratelimit:media:init:<session>:<ip>:<window>`).
  - `PUT /api/sessions/{id}/assets/uploads/{upload_id}/parts/{part_no}`: **120 / 60 s** per `(client IP, session)` (`ratelimit:media:part:<session>:<ip>:<window>`).
  - `POST /api/sessions/{id}/assets/uploads/{upload_id}/complete`: **30 / 60 s** per `(client IP, session)` (`ratelimit:media:complete:<session>:<ip>:<window>`).
  - `GET /api/sessions/{id}/assets/{asset_id}/content`: **300 / 60 s** per `(client IP, session)` (`ratelimit:media:content:<session>:<ip>:<window>`).
- **Security headers:** all authenticated JSON responses under `/api/sessions/{id}/assets*` (including error responses) carry `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`; authenticated draft media delivery (`/content`) carries `Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff`, and `Content-Security-Policy: default-src 'none'; sandbox`; public published media delivery (`/m/...`) carries `Cache-Control: public, max-age=31536000, immutable`, `X-Content-Type-Options: nosniff`, and `Content-Security-Policy: default-src 'none'; sandbox`.

## Authentication

- **Model (simple single-file accounts):** the console and every non-public `/api/*` endpoint require a logged-in user. Accounts live in one server-side users file (`ATOMS_BACKEND_AUTH_USERS_FILE`; default `backend/auth_users.json` relative to the repo root, present in the release/image), a JSON object:
  ```json
  {"users": [{"username": "tester", "password_hash": "pbkdf2_sha256$<iterations>$<salt_b64>$<hash_b64>"}]}
  ```
  - Each entry: `username` (non-empty string, ≤128 chars, unique) and `password_hash` (required string). Plaintext passwords never appear in the repo, users file, logs, error messages, issues, PRs, or HTTP responses.
  - Hash format (exact): `pbkdf2_sha256$<iterations>$<salt_b64>$<hash_b64>` — PBKDF2-HMAC-SHA256 with the stored decimal iteration count (seeded entry ≥600000), random salt ≥16 bytes, derived key ≥32 bytes, standard base64 (`+`, `/`, `=`); verify with a constant-time comparison (`hmac.compare_digest`). Unknown scheme/field shapes, duplicate usernames, or a missing/unreadable/invalid users file are a configuration error → `503 service_unavailable` on login (log only a safe config error, never file contents or credentials); never fall back to allowing login.
  - The users file is loaded/validated on each login (and account entries may be added by editing it); it is never served by the frontend/static or API routes.
  - Seeded owner-requested demo account: username `tester` with the owner-specified test password (only its hash is committed in `backend/auth_users.json`). Additional accounts are added by appending file entries (hash generated out-of-band).
- **Session cookie + server-side session:** on successful login create a random opaque session token (≥256 bits, e.g. `secrets.token_urlsafe(32)`), store the session in Redis under prefix `auth:session:` keyed by the SHA-256 hex digest of the token with value the username and TTL **604800 s (7 days)** (`SET ... EX 604800`), and set the cookie:
  `atoms_session=<token>; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800` plus `Secure` when `ATOMS_BACKEND_ENVIRONMENT=production` (HTTPS deployed demo); omit `Secure` in local/dev/test. Session TTL is fixed from login (no sliding refresh required). A request is authenticated only if its cookie token's digest exists in Redis; missing/invalid/expired → `401 not_authenticated`. Logout deletes the Redis session (revocation is immediate for that token) and clears the cookie (`Max-Age=0`).
- **Public allowlist (no login):** exactly these routes stay unauthenticated:
  - `GET /api/health`
  - `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me` (`/me` itself returns `401 not_authenticated` when not logged in)
  - `POST /api/public/sessions/{id}/data/{collection}` (public published-site data submit; canonical path pattern `^/api/public/sessions/[^/]+/data/[^/]+$`, POST only)
  - Non-API routes: console static shell/assets (`/`, `/login`, `/admin`, `/admin/sessions/*`, `/assets/*`), published static sites under `/p/<id>/` and custom published-site route aliases under `/p/<route-name>/`, published immutable media snapshots under `/m/<public_token>/<variant>.<ext>` (LocalFS/Caddy mode; or the configured public CDN origin — draft media under `/api/sessions/{id}/assets*` always requires `atoms_session` auth), and `/internal/*` (private, 404 at the public proxy).
- **Protected scope (fail-closed):** every other `/api/*` HTTP request (any method) and every `/api/*` WebSocket upgrade requires a valid `atoms_session` cookie. Unauthenticated/invalid HTTP requests return `401` with the error envelope `{"error":{"code":"not_authenticated","message":"Authentication required."}}` and `Cache-Control: no-store`, before route matching or any handler/DB/worker side effect (never `404`/`405`/route data; no session/message/data leakage). Unauthenticated WebSocket upgrades are denied with HTTP `401` and the same JSON envelope before upgrade (close code `1008` fallback if denial response cannot be sent); no session frames or snapshots are ever sent to an unauthenticated socket. Allowlist matching uses the canonical request path: normalize duplicate slashes and dot segments (or reject non-canonical/ambiguous paths) consistently with routing so variants such as `/api//sessions`, `/api/health/../sessions`, `/api/public/../sessions`, percent-encoded dot/slash tricks, or trailing-slash variants can never bypass authentication. Auth middleware/routes must add `Cache-Control: no-store` to `/api/auth/*` responses.
- **Login rate limit:** `POST /api/auth/login` applies a Redis fixed-window per-client-IP limit (same trusted client-IP rule as public data: Caddy-overwritten `X-Real-IP` only from the trusted proxy, else direct peer), max **20 login attempts per IP per 60 s** (every body-valid attempt counts, successful or failed; key e.g. `ratelimit:auth:login:<ip>:<window>` with TTL ≈2 windows). Over budget → `429 rate_limited` with `Retry-After: <seconds until window reset>` and no password check; Redis unavailable → `503 service_unavailable` (fail closed). Login/logout/me never log passwords, password hashes, cookies, or session tokens.
- **Console UX rules (frontend):**
  - New public route `/login`: centered login card with the Atoms branding, labeled username field (`autocomplete="username"`), labeled password field (`type="password"`, `autocomplete="current-password"`), and a **Sign in** button; Enter submits; button/inputs disabled or busy state while submitting; responsive (mobile + desktop, no horizontal overflow), accessible labels/focus/visible focus. Server/auth errors render inline in a `role="alert"` region: invalid credentials show the generic message `Invalid username or password.` (no account enumeration); network/server/rate-limit errors show a clear retryable message. Never echo the password or store credentials/tokens in localStorage/sessionStorage.
  - **Login bilingual (Chinese/English) behavior (frontend, issue #169):** the `/login` page supports a persistent Chinese/English toggle. Default language is Chinese (`zh`); English is `en`. The choice is persisted in `localStorage` and restored on later visits. The page keeps `<html lang>` and the localized document `<title>` in sync with the selected language. All login-page copy (headings, labels, buttons, hints, validation/help text) and known auth error messages shown on the login page are localized to the selected language (backend API error codes/envelopes are unchanged; the auth endpoints still return the canonical English error messages documented above, and the login page maps/translates known errors for display). The English layout must be verified on desktop and mobile (no horizontal overflow, readable labels). Only the login page is localized; the console and `/admin` pages are not localized by this toggle.
  - Auth gate: on app boot (before rendering the console or calling any session API) call `GET /api/auth/me` (same-origin credentials/cookies). Show a lightweight loading/auth-checking state with no console/session-content flash. `200` → render the console and show the signed-in username plus a keyboard-accessible **Sign out** control in the console chrome (reachable on desktop and mobile). `401` → redirect to `/login?next=<urlencoded current path+search>` (history replace; default next `/`). `next` is honored only after login when it is a same-origin relative path starting with a single `/` and not `//`, not containing `\` or control chars, and not a scheme; otherwise navigate to `/`. An already-authenticated user opening `/login` is redirected to `/` (or a safe `next`).
  - Session expiry / logout elsewhere: any protected API call returning `401 not_authenticated` at any time must clear client auth state (disconnect WebSockets, stop reconnects, drop session caches/list/chat state), then redirect to `/login?next=<current path+search>`; do not display the raw 401 as a console error. If a WebSocket connection fails/closes unexpectedly, check `GET /api/auth/me` before scheduling a reconnect: on `401` redirect to login and stop reconnecting; otherwise keep the existing bounded-backoff reconnect behavior.
  - Sign out: calls `POST /api/auth/logout`; on success or `401` clear client state and navigate to `/login` (replace); on network/server error show an inline error near the control and remain signed in. All console fetches and WebSocket connections use same-origin cookies (no credential headers/tokens in URLs); redirects keep `next` safe as above.

## Endpoints

### POST /api/auth/login

- Purpose: authenticate a username/password against the users file and start a browser session.
- Auth: none.
- Request body: JSON object `{"username": "<string>", "password": "<string>"}`; both required non-empty strings, username ≤128 chars, password ≤256 chars; extra fields ignored. Malformed JSON, non-object, missing/non-string/empty/over-limit fields → `400 invalid_request` (never echo submitted values or hashes).
- Behavior/order: (1) validate body (`400 invalid_request`); (2) per-IP rate limit (`429 rate_limited` with `Retry-After`, or `503 service_unavailable` if Redis unavailable); (3) load/validate users file (`503 service_unavailable` on config error); (4) constant-time password hash verification; mismatch (unknown username or wrong password) → `401 invalid_credentials` with message `Invalid username or password.` and no cookie; (5) on match generate session token, store Redis session (7-day TTL, SHA-256 digest key), set `Set-Cookie: atoms_session=<token>; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800` (`Secure` in production), return `200`. Response `Cache-Control: no-store`.
- Success response:
  - Status: `200`
  - Body: `{"user": {"username": "tester"}}` (never includes password hash)
  - Header: `Set-Cookie` as above.
- Error responses:
  - `400 invalid_request`
  - `401 invalid_credentials` — `{"error":{"code":"invalid_credentials","message":"Invalid username or password."}}`
  - `429 rate_limited` — with `Retry-After`; no password check, no cookie
  - `503 service_unavailable` — Redis session/rate-limit store or users file unavailable
  - `500 internal_error`
- Acceptance examples:
  - `POST /api/auth/login` `{"username":"tester","password":"<owner-specified test password>"}` → `200 {"user":{"username":"tester"}}` + `Set-Cookie: atoms_session=...; Path=/; HttpOnly; SameSite=Lax; Max-Age=604800`; with that cookie `GET /api/sessions` → `200`.
  - Wrong password or unknown username → identical `401 invalid_credentials` envelope and no usable cookie. 21st attempt from one IP within 60 s → `429 rate_limited` + `Retry-After`.

### POST /api/auth/logout

- Purpose: end the current browser session (revoke the server-side session and clear the cookie).
- Auth: none required; if a valid `atoms_session` cookie is present its session is deleted; missing/invalid cookie is still `204` (idempotent).
- Request: no body.
- Behavior: if cookie token is present, delete its Redis session key; on Redis unavailability return `503 service_unavailable` without clearing the cookie (revocation failed); otherwise clear cookie `atoms_session=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0` (+ `Secure` in production) and return `204`.
- Success response:
  - Status: `204` (no body).
- Error responses:
  - `503 service_unavailable` — session store unavailable (cookie not cleared)
  - `500 internal_error`
- Acceptance examples:
  - Logged-in `POST /api/auth/logout` → `204` + expired cookie; subsequent `GET /api/sessions` with the old cookie → `401 not_authenticated`.
  - Without a cookie: `POST /api/auth/logout` → `204` + cleared cookie.

### GET /api/auth/me

- Purpose: current login state for the console auth gate.
- Auth: session cookie required; this endpoint returns `401 not_authenticated` when absent/invalid/expired.
- Request: none.
- Success response:
  - Status: `200`
  - Body: `{"user": {"username": "tester"}}` with `Cache-Control: no-store`.
- Error responses:
  - `401 not_authenticated` — `{"error":{"code":"not_authenticated","message":"Authentication required."}}`
  - `503 service_unavailable` — session store unavailable
  - `500 internal_error`
- Acceptance examples:
  - Valid cookie → `200 {"user":{"username":"tester"}}`; no cookie / expired / logged-out cookie → `401 not_authenticated`.

### GET /api/health

- Purpose: liveness/readiness for Ops use and for smoke tests.
- Auth: none.
- Request: none.
- Success response:
  - Status: `200`
  - Body: JSON, at minimum `{"status":"ok"}`. It may include a version/commit, but never secrets or sensitive environment values.
- Error responses:
  - Status `503` / Body `{"status":"error"}` (explicit exception to the global error envelope; non-ok status when the service cannot serve).
- Acceptance examples:
  - `curl -fsS https://<domain>/api/health` → `200` with the expected JSON, on the deployed demo.

### POST /api/sessions

- Purpose: create a new session and initialize its workspace from `templates/site-starter/`.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request body: optional JSON. An absent/empty body, `{}` or `{"title": "..."}` are accepted.
  - `title` (optional): string, trimmed; max 200 characters after trim; empty/whitespace is treated as absent.
- Behavior: generate UUIDv4 `id`; create `/opt/atoms-demo/data/workspaces/<id>/` containing `requirements.md`, `publish.json` (`{"session_id":"<id>","published_url":null,"published_at":null,"version":null}`), `logs/`, and `app/` copied from `templates/site-starter/`.
- **Session retention limit (exact):** at most **10 retained sessions** may exist at any time. A session is retained from creation until its final `DELETE /api/sessions/{id}` succeeds (`204`); every status counts (`idle`, `queued`, `generating`, `awaiting_plan`, `publishing`, `failed`, `deleting`, `delete_ready`, `delete_failed`). Starting or completing staged cleanup (`POST /api/sessions/{id}/delete`) does **not** free a slot; only the successful final `DELETE` does.
  - Validation order: request validation (`400 invalid_request`) runs first regardless of the current count; then the limit check runs. If 10 retained sessions already exist, respond `409 session_limit_reached` with the error envelope and create nothing (no session row, workspace, or files).
  - Concurrency: the retained-session count check and session creation must be serialized/atomic (e.g. a transaction-scoped PostgreSQL advisory lock or equivalent) so concurrent `POST /api/sessions` requests can never create an 11th retained session. When 9 exist and multiple creates race, exactly one returns `201` and the rest return `409 session_limit_reached`.
- Success response:
  - Status: `201`
  - Body: Session object (`status: "idle"`, `published_url: null`, `published_at: null`, `last_error: null`).
- Error responses:
  - `400 invalid_request` — body is malformed JSON, not a JSON object, or `title` is not a string / longer than 200 characters after trim.
  - `409 session_limit_reached` — 10 retained sessions already exist; body `{"error":{"code":"session_limit_reached","message":"Session limit reached (10). Delete a session before creating a new one."}}`.
  - `500 internal_error`.
- Acceptance examples:
  - `POST /api/sessions` with `{}` → `201` `{"id":"<uuid>","title":"New session","status":"idle","published_url":null,"published_at":null,"last_error":null,"created_at":"...","updated_at":"..."}`.
  - With 10 retained sessions: `POST /api/sessions` `{}` → `409` `{"error":{"code":"session_limit_reached","message":"Session limit reached (10). Delete a session before creating a new one."}}` and no workspace/session is created; after one session's final `DELETE /api/sessions/{id}` succeeds (`204`), `POST /api/sessions` `{}` → `201`.

### GET /api/sessions

- Purpose: list sessions for the console sidebar.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: none.
- Success response:
  - Status: `200`
  - Body: `{"sessions": [<Session>, ...], "limit": 10}` ordered by `updated_at` descending (empty array when none). `limit` is the enforced maximum number of retained sessions (constant `10`, always present; see `POST /api/sessions` retention limit). `sessions` lists every retained session (including `deleting`/`delete_ready`/`delete_failed`), so `sessions.length <= limit` always holds.
- Error responses:
  - `500 internal_error`.
- Acceptance example:
  - `GET /api/sessions` → `200` `{"sessions":[],"limit":10}` when none exist.

### GET /api/sessions/{id}

- Purpose: read one session's current state (initial load, polling, reconnect).
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: path parameter `id` (session UUID).
- Success response:
  - Status: `200`
  - Body: Session object.
- Error responses:
  - `404 session_not_found`; `500 internal_error`.

### PATCH /api/sessions/{id}

- Purpose: rename a session.
- Auth: requires valid `atoms_session` cookie (see Authentication); unauthenticated requests return `401 not_authenticated` via the auth middleware.
- Request: path parameter `id` (session UUID); `Content-Type: application/json` (a `charset` parameter is allowed); JSON object body `{"title": "<string>"}` (extra fields ignored). `title` must be a string that trims to 1–200 characters (same `MAX_TITLE_LENGTH=200` bound as `POST /api/sessions`).
- Behavior: serialize with the per-session ordering lock (`session_order_lock`) so rename is ordered with turn/publish/deletion mutations; set `session.title` to the trimmed title, set `session.title_source = TitleSource.CALLER` (preventing a later first-message auto-title from overwriting it), bump `updated_at` strictly after its previous value, commit, broadcast the existing WebSocket frame `{"type":"session","session": <Session>}` once per connected client of that session, and return the updated Session object.
- Error precedence: (1) invalid UUID path parameter or missing session → `404 session_not_found`; (2) session status `deleting`, `delete_ready`, or `delete_failed` → `409 session_deleting`; (3) missing/invalid `Content-Type`, malformed JSON/`NaN`/`Infinity`, non-object body, or missing/non-string/empty-after-trim/over-200-character `title` → `400 invalid_request`; (4) unexpected DB failure → `500 internal_error`.
- Success response:
  - Status: `200`
  - Header: `Cache-Control: no-store`.
  - Body: standard Session object.
- Error responses:
  - `400 invalid_request`; `401 not_authenticated`; `404 session_not_found`; `409 session_deleting`; `500 internal_error`.
- Acceptance examples:
  - `PATCH {"title":"  Test Bakery Site  "}` → `200` with `title: "Test Bakery Site"`, bumped `updated_at`, and a `{"type":"session",...}` WebSocket frame.
  - `PATCH {"title":"   "}` → `400 invalid_request`; `PATCH` on a `delete_ready` session → `409 session_deleting`.

### GET /api/sessions/{id}/messages

- Purpose: full message history for rendering a session after reload.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: path parameter `id`.
- Success response:
  - Status: `200`
  - Body: `{"messages": [<Message>, ...]}` oldest first.
- Error responses:
  - `404 session_not_found`; `500 internal_error`.
- Acceptance example:
  - After one completed turn: `200` `{"messages":[{"id":"...","role":"user","content":"...","turn_id":"...","created_at":"..."},{"id":"...","role":"assistant","content":"...","turn_id":"...","created_at":"..."}]}`.

### GET /api/sessions/{id}/transcript.md

- Purpose: download the session's conversation as a Markdown attachment.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: path parameter `id`; no body/query.
- Behavior: validate the UUID and session existence (`404 session_not_found` otherwise); load all `Message` rows for the session oldest-first (`created_at asc, id asc`); sanitize assistant message content with `AssistantPathSanitizer.for_workspace(...)` exactly like `GET /api/sessions/{id}/messages`; render deterministic UTF-8 Markdown:
  - first line `# <title>` where the session title has CR/LF/control line breaks stripped or collapsed to spaces (single-line heading);
  - blank line, then the metadata line `> Session <session id> · Exported <ISO 8601 UTC timestamp>`;
  - for each message in order: blank line, `## You` for user / `## Aether` for assistant, blank line, `_<created_at ISO 8601 UTC>_`, blank line, the message content, and a trailing blank line;
  - an empty session returns `# <title>` + blank line + `_No messages yet._` + newline.
- Allowed for every retained session status (including deletion statuses) until the final `DELETE`.
- Success response:
  - Status: `200`
  - Headers: `Content-Type: text/markdown; charset=utf-8`; `Content-Disposition: attachment; filename="aether-<first-8-hex-chars-of-session-id>-transcript.md"`; `Cache-Control: no-store`; `X-Content-Type-Options: nosniff`.
  - Body: Markdown transcript bytes.
- Error responses: `401 not_authenticated`, `404 session_not_found`, `500 internal_error`.
- Acceptance example: a session with one user message and one assistant message returns `200` Markdown with `# <title>`, the metadata line, `## You`, `## Aether`, and chronological content; assistant server paths are sanitized; an unknown/invalid session id → `404 session_not_found`.

### GET /api/sessions/{id}/turns

- Purpose: full persisted turn history for restoring plan cards, progress cards, and Technical details after reload, session switching, or reconnect.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: path parameter `id` (session UUID).
- Success response:
  - Status: `200`
  - Body: `{"turns": [<Turn record>, ...]}` oldest first, one record per planning/execution turn; includes the active turn's latest persisted state (`status: "running"` if active); legacy turns without persisted records are omitted (no fabricated cards).
- Error responses:
  - `404 session_not_found`; `500 internal_error`.
- Acceptance example:
  - A completed planning turn plus its execution turn return two Turn records with `kind: "planning"` (plan with `status: "approved"`) and `kind: "execution"` (progress `status: "done"`, activity rows), oldest first. After final `DELETE`, returns `404 session_not_found`.

### POST /api/public/sessions/{id}/data/{collection}

- Purpose: public write endpoint used by generated/published static websites (forms etc.) to submit data into the session's platform storage (`data/session-storage/<id>/<collection>.jsonl`). Auth: none (the session id is embedded in the public site; helper calls the root-relative same-origin URL `/api/public/sessions/<id>/data/<collection>`).
- Request: path parameters `id` (session UUID) and `collection` (slug `^[a-z0-9][a-z0-9_-]{0,31}$`); `Content-Type: application/json`; body is the JSON object `data` payload satisfying Stored data record limits (client sends just the data object; server wraps it). Invalid JSON/duplicate keys/NaN/Infinity/unpaired surrogates → `400 invalid_request`, never `500`.
- Behavior/order: (1) validate collection slug syntax (`400 invalid_request`); (2) derive client IP via trusted-proxy rule below and check/increment the Redis fixed-window rate limit per (client IP, session) — every POST attempt reaching this step counts, including later-invalid/oversized/quota/unknown-session requests (`429 rate_limited` with `Retry-After: <seconds until window reset>` when the 60/min budget is exceeded; `503 service_unavailable` if limiter store unavailable); (3) validate session exists and is not in a deletion status (`deleting`/`delete_ready`/`delete_failed` → `404 session_not_found` so nothing is written during/after cleanup); (4) read/enforce body size (`413 payload_too_large` for raw body >16 KiB), content-type/strict JSON object/key/depth/serialized-size limits (`400 invalid_request`); (5) atomically check quotas + create storage dir/file lazily with path-safe owner checks + append one JSONL envelope line under per-session lock; never rewrite existing lines; (6) return `201` with `{"ok":true,"id":"<uuid>","collection":"<slug>","submitted_at":"<ISO UTC>"}` and `Cache-Control: no-store`. After a successful append, asynchronously trigger configured new-submission notifications per Notification settings and Notification delivery semantics (best-effort; response status/body/headers are unchanged and delivery failures never affect the stored record or timing guarantee of the response).
- **Trusted client IP (required Ops/Caddy contract):** the backend is never publicly exposed; the public reverse proxy (`ops/proxy/Caddyfile`) must set a canonical header `X-Real-IP` to `{remote_host}` on proxied `/api/*` requests, **overwriting any client-supplied X-Real-IP / X-Forwarded-For values**; backend uses only `X-Real-IP` when the direct peer is the trusted reverse proxy (configured trusted-proxy network/host allowlist; e.g. `ATOMS_TRUSTED_PROXY_CIDRS`/Compose probe network), else falls back to the direct peer address (local/dev/tests). Backend never parses arbitrary client-supplied `X-Forwarded-For`. Do not use uvicorn's default proxy-header trust unless configured for the exact proxy source; Ops must add the `header_up X-Real-IP {remote_host}` (and header stripping of inbound X-Real-IP) to the public proxy and verify via a public POST through Caddy that limiter keys use the visitor IP (not the Caddy container IP). Limiter details specified in Stored data record.
- Error responses:
  - `400 invalid_request` — invalid collection slug, content-type, or JSON body (non-object/duplicate keys/NaN/Infinity/surrogate/key/depth/size limits)
  - `404 session_not_found` — unknown session or session in a deletion status (`deleting`/`delete_ready`/`delete_failed`)
  - `413 payload_too_large` — raw HTTP body exceeds 16 KiB (or earlier global body-size middleware limit)
  - `413 storage_quota_exceeded` — collection record limit (1000) or session storage quota (5 MiB) would be exceeded
  - `429 rate_limited` — more than 60 submissions/min per (client IP, session); includes `Retry-After`
  - `503 service_unavailable` — rate-limit store (Redis) unavailable
  - `500 internal_error`
- Acceptance example:
  - Published site form `fetch('/api/public/sessions/<id>/data/submissions', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({name:'Ada', email:'ada@example.com'})})` → `201`; `data/session-storage/<id>/submissions.jsonl` gains one line `{"id":"...","collection":"submissions","submitted_at":"...","data":{"name":"Ada","email":"ada@example.com"}}`; `GET /api/sessions/<id>/data` returns the record; after session deletion the POST returns `404`; a 61st POST in the same minute from the same IP/session returns `429` with `Retry-After` and writes nothing.

### GET /api/sessions/{id}/data

- Purpose: console read API for the Data tab: list session storage collections and records.
- Auth: requires valid `atoms_session` cookie (see Authentication). Responses carry `Cache-Control: no-store`; request/response data values are never logged; published static sites never call the read API and it is not embedded in published pages.
- Request: path parameter `id`; optional query `collection=<slug>` (filter to one valid collection; invalid → `400 invalid_request`), `limit=<integer 1..500>` (default `200`; invalid/out of range → `400 invalid_request`). No offset; returns the newest `limit` matching records.
- Success response `200`:
  ```json
  {
    "collections": [
      {"name": "submissions", "file": "submissions.jsonl", "record_count": 12, "size_bytes": 3456, "updated_at": "2026-12-19T08:00:00Z"}
    ],
    "records": [
      {"collection": "submissions", "file": "submissions.jsonl", "line": 12, "id": "...", "submitted_at": "2026-12-19T08:00:00Z", "data": {"name": "Ada"}}
    ],
    "total_records": 12,
    "truncated": false
  }
  ```
  - `collections`: **always all** `.jsonl` files present in the session storage folder (regardless of `collection` filter), sorted by name, with `record_count` = number of valid parsed records, `size_bytes` = file size, and last-modified `updated_at` (or null if unavailable).
  - `records`: newest-first (descending `submitted_at`, deterministic tie-break by collection name then line number descending) across the selected collection(s), max `limit`; each includes source `file` and 1-based **physical** `line` number; malformed/unparseable lines (including a torn trailing line) are skipped safely, never returned, and still occupy their physical line numbers; `record_count`/`total_records` count valid parsed records only. Read budget equals the 5 MiB per-session quota (scan valid files within budget; `total_records` is the number of matching valid records found within the read budget; if unread data exists due to budget, `truncated: true` and `total_records` is a lower bound — in practice quota enforcement keeps files within the read budget). `truncated` is true when more matching records exist than returned (limit or read cap). If the session exists but storage is missing/empty (including during/after `clean_files` in deletion statuses), return `200` with empty collections/records, `total_records: 0`, `truncated: false`.
- Error responses:
  - `400 invalid_request` — invalid `collection`/`limit`
  - `404 session_not_found` — unknown session or after final `DELETE`
  - `500 internal_error`
- Response headers: `Cache-Control: no-store`.
- Acceptance example:
  - After two submissions: `GET /api/sessions/<id>/data?limit=1` → newest record + `total_records: 2`, `truncated: true`; `?collection=contact` filters; after final `DELETE` → `404 session_not_found`.

### WebSocket /api/sessions/{id}/ws

- Purpose: live chat and session status stream for one session.
- Auth: requires valid `atoms_session` cookie (see Authentication); an unauthenticated/invalid upgrade is denied before upgrade with HTTP `401` and JSON error envelope `not_authenticated` (close `1008` fallback), and no frames are sent.
- Upgrade: after auth passes, if the session does not exist, reject the upgrade with HTTP `404` and JSON error envelope `session_not_found` (no WebSocket opened).
- Protocol: JSON text frames, UTF-8. Binary frames are not used.
- **Broadcast scope:** every session event frame (`user_message` echo, `status`, `session`, `assistant_delta`, `thinking_delta`, `thinking_end`, `tool_call`, `tool_result`, `progress`, `plan`, `assistant_message`, `turn_finished`, `published`, `delete_progress`, `session_deleted`, `asset_updated`, `asset_deleted`) is broadcast once to every client currently connected to this session (including the sender). A frame is never sent twice to the same connection. Events for other sessions are never sent on this connection.
- On connect, the server sends:
  ```json
  {"type": "ready", "session": {"id": "...", "status": "idle", "...": "..."}}
  ```
  After `ready`, the server sends the following connection-only snapshots to the new connection in this serialized order (not re-broadcast to other clients): (1) if the session has an active turn (`queued` or `generating`) with a progress snapshot, one `progress` frame with the current snapshot; (2) if the session has a current pending plan (either session `awaiting_plan`, or an active planning turn that already accepted `propose_plan`), one `plan` frame with that pending plan; (3) if the session has an active turn (`queued` or `generating`), one `activity_snapshot` frame with that turn's current aggregated/persisted activity and `truncated` flag (activity may be `[]`). Snapshot capture, `ready` send, connection registration, and progress/activity/plan broadcast+persistence are serialized under the same per-session lock so snapshot and subsequent live frames never duplicate or skip an event (see Activity snapshot/reconnect merge rules). Historical plans/progress/activity for other/finished turns are restored via `GET /api/sessions/{id}/turns`.
- **Client → server frames:**
  - `{"type": "user_message", "text": "<non-empty string>", "client_message_id": "<optional string>"}`
    - `text` is trimmed; empty or non-string → `{"type":"error","code":"invalid_request","message":"..."}`; frame ignored (connection stays open). Invalid `client_message_id` (non-string) is rejected the same way. Extra fields (including extra limit-like fields) are ignored.
    - If the session already has a turn `queued` or `generating`: `{"type":"error","code":"turn_in_progress","message":"..."}`; nothing persisted.
    - If the session `status` is `publishing`: `{"type":"error","code":"publish_in_progress","message":"..."}`; nothing persisted.
    - If the session `status` is `deleting`, `delete_ready`, or `delete_failed`: `{"type":"error","code":"session_deleting","message":"..."}`; nothing persisted.
    - If the session's recorded cumulative token usage is at/above the fixed 100,000,000 cap: `{"type":"error","code":"session_token_limit_reached","message":"This session has reached its 100M token limit. Start a new session to continue."}`; connection stays open, nothing persisted/started, session/title/`last_error`/`updated_at` and any pending plan stay unchanged (this check runs after the validation/status checks above and before any side effect; see Fixed per-session token limit).
    - Otherwise (status `idle`, `failed`, or `awaiting_plan`) the backend persists the user message, assigns a `turn_id` (UUID) for a new **planning** turn (`kind: "planning"`; read-only mode, must call `propose_plan`), accepts it (status becomes `generating`, or `queued` if 3 turns are already generating), clears `last_error`, updates `updated_at`/title per contract. If the session was `awaiting_plan` with a pending plan, that plan is marked `superseded` first. Broadcasts, in order:
      1. If a pending plan was superseded: `{"type":"plan","session_id":"<id>","turn_id":"<old turn>","plan": <Plan with status superseded>}`
      2. `{"type":"user_message","turn_id":"<uuid>","turn_kind":"planning","message": <user Message>, "client_message_id": "<echoed if supplied>"}`
      3. `{"type":"session","session": <Session>}` (current state, including new title/status/updated_at)
      4. `{"type":"status","session_id":"<id>","status":"queued" | "generating"}`
      5. Initial derived `progress` frame for the assigned `turn_id` (`status: "running"`, `source: "derived"`, `stage: "analyzing"`, seq 1; when the turn is `queued`, a queued/waiting title; see Progress frames below)
    - When a `queued` turn later starts generating, after the existing `session` (status `generating`) and `status` (`generating`) frames, the server broadcasts a derived `progress` update for that `turn_id` (seq+1, `status: "running"`, `source: "derived"`, `stage: "analyzing"`, active/working title/detail) and updates the snapshot. A queued turn therefore never keeps a queue/waiting card while it is generating.
  - `{"type": "cancel"}`
    - Best-effort cancel of this session's active (`queued` or `generating`) turn; no-op (no frames) if none is active.
- **Server → client turn lifecycle frames (all broadcast to all connections of the session).** Two turn kinds exist: `planning` turns (started by an accepted `user_message`; worker runs read-only and must call `propose_plan`) and `execution` turns (started by approving a pending plan via `POST /api/sessions/{id}/plans/{plan_id}/approve`; normal tools with the approved plan context). Each accepted turn produces exactly one `turn_finished`, then one resulting `status`, per outcome:

  | Outcome | `assistant_delta` | `assistant_message` | `turn_finished` | Persisted assistant row | Final `status` / session |
  |---|---|---|---|---|---|
  | Completed, non-empty final text | 0+ optional | yes (once, non-empty, persisted before sending) | `finish_reason: "completed"` | yes (the same text) | `idle`, `last_error: null` |
  | Completed, empty final text | 0+ optional | no | `finish_reason: "completed"` | no | `idle`, `last_error: null` |
  | Running turn cancelled | 0+ optional (transient) | no | `finish_reason: "cancelled"` | no | `idle` |
  | Queued turn cancelled before start | none | no | `finish_reason: "cancelled"` (for the assigned `turn_id`) | no | `idle` |
  | Turn error | 0+ optional (transient) | no | `finish_reason: "error"`, `error: {"code": "...", "message": "..."}` | no | `failed` (`last_error` set) |

  - The accepted user message row remains in `GET /api/sessions/{id}/messages` for every outcome (completed/cancelled/failed); messages carry the turn's `turn_id`.
  - **Fixed token-limit turn failures (override the table row for `session_token_limit_reached`):** when a turn is rejected/stopped by the fixed 100M per-session cap (the model-call gate before an upstream call, or the queued/generating turn-start gate before any model/tool execution), the outcome is deterministic: no assistant message row; final `progress` frame `status: "error"`; `turn_finished` (`finish_reason: "error"`, `turn_kind` as applicable, `error: {"code":"session_token_limit_reached","message":"This session has reached its 100M token limit. Start a new session to continue."}`); session `status: "failed"` with matching `last_error`; planning turns supersede any pending plan per abnormal planning termination; execution turns retain earlier completed tool work/activity and make no further model/tool calls after the gate rejects. After a cap-failed turn, further `user_message` chat is rejected with the cap error; a new session has its own fresh cap. See Fixed per-session token limit (100M, non-configurable).
  - **Planning-turn rules (override the table above for `kind: "planning"`):** the worker is in read-only mode enforced **fail-closed at the trusted worker/harness tool-policy layer, independent of the optional `propose_plan`/`report_progress` plugin.** In a planning turn the tool allowlist is exactly: `read`, `glob`, `grep`, `read_image` (read-only inspection), plus control tools `propose_plan` and `report_progress`. Every other tool — including `write`, `edit`, `apply_patch`, `bash`, `pwsh`, any shell/exec/persistent-shell/background-job tool, subagents, MCP/network tools, and any tool not on the allowlist — is denied entirely without execution (no classification of shell commands as read-only; arbitrary shell is never allowed in planning turns). Denied calls are returned to the model as normal tool errors with `is_error: true` and message instructing it to call `propose_plan` and wait for approval; they are not emitted as public `tool_call`/`tool_result` frames, not persisted in `Turn.activity`/Technical details, and do not trigger derived progress stage changes (no `building`/`checking`). If the planning guard cannot be installed/verified for a planning turn, the server fails the turn **before any model or tool execution** with the deterministic order: final progress `status:"error"` → `turn_finished` (`finish_reason:"error"`, `turn_kind:"planning"`, `error: {"code":"planning_guard_unavailable","message":"Planning mode is unavailable. Please try again."}`) → `session`/`status` `failed` with matching `last_error` (for queued planning turns no model/tools run; no plan/assistant rows; no workspace mutation). The optional plugin fallback must never disable this guard: if the patch/plugin is missing/broken, the turn still runs read-only; `propose_plan` is unavailable so the turn ends `plan_missing` without mutation. Implementation must validate allowlist interception against pinned SDK 0.3.0rc2.
    - An accepted `propose_plan` stores the pending plan (only the latest accepted call per turn is stored/exposed; a newer call replaces it and broadcasts only the new pending `plan` frame) and broadcasts `plan`.
    - Planning turn finishes `completed` **with a current pending plan**: final progress `status: "done"` → `turn_finished` (`finish_reason: "completed"`, `turn_kind: "planning"`) → `session`/`status` with `status: "awaiting_plan"`, `last_error: null`. Assistant final text is persisted as usual if non-empty (with the planning turn's `turn_id`). The plan stays `pending`.
    - Planning turn finishes `completed` **without an accepted pending plan** (no `propose_plan`, or all rejected): this is a turn error: final progress `status: "error"` → `turn_finished` (`finish_reason: "error"`, `turn_kind: "planning"`, `error: {"code":"plan_missing","message":"The agent did not propose a plan. Please try again."}`) → `session`/`status` `failed` with matching `last_error`; no assistant message row.
    - **Abnormal planning termination (queued cancel, running cancel, error, timeout, persistence failure, normal finish without plan, planning_guard_unavailable, session_token_limit_reached):** the session must never keep a pending plan. Ordering: after any assistant/activity frames, if the turn had a pending plan, broadcast `plan` with `status: "superseded"` (persist it with `decided_at` set) → final `progress` (`status: "cancelled"` or `"error"`) → `turn_finished` (`cancelled`/`error`, `turn_kind: "planning"`; without plan on completed-without-plan it is error `plan_missing`) → `session`/`status` (`idle` for cancelled; `failed` for error/timeout/missing-plan/persistence-failure/planning_guard_unavailable/session_token_limit_reached). Queued cancel before any plan has no `plan` frame. Startup reconciliation marks pending plans from interrupted turns `superseded` (persisted, no broadcast). `GET /turns` and approval reflect no pending plan on non-`awaiting_plan` sessions.
  - **Execution-turn rules:** started only by `POST /api/sessions/{id}/plans/{plan_id}/approve`; follows the existing outcome table (completed → `idle`; cancelled → `idle`; error → `failed`) with `turn_kind: "execution"`, normal mutation tools enabled and the approved-plan task context defined below. A `session_token_limit_reached` failure follows the deterministic token-limit rules above: earlier completed tool work/activity is retained, no assistant message row is created, final progress is `error`, and no further model/tool call is made after the gate rejects. `report_progress` works as documented; progress plans remain independent (≤6 items), i.e. approval does **not** automatically seed `progress.plan` (agent may mirror plan steps via `report_progress`, capped at 6). The approval action also persists/broadcasts a user message `"Approve plan: <plan title>"` with the execution turn's `turn_id` (see the approval endpoint ordering).
  - **Turn task context (backend-composed; worker has no DB/chat access):** the backend passes one prompt string per turn (static worker instructions/policy separate from user data; user text clearly delimited as plain-text data, prompt-injection safe). Each planning turn stores an accumulated `requirement_history` internally (not added as new message rows) = ordered list of the initial requirement text plus every revision user message that led to its plan:
    - Initial/new-requirement planning turn (session `idle`/`failed`): `requirement_history = [accepted user message text]`; static planning instructions; the agent may inspect the existing workspace/template read-only.
    - Revision planning turn (session `awaiting_plan` with pending plan P): `requirement_history = P's planning-turn requirement_history + [new revision user message text]`; plus P's sanitized title/summary/steps; static instructions to propose a revised plan only.
    - Execution turn (plan approved): the full `requirement_history` of the planning turn whose plan was approved (original requirement + every revision message leading to that approved plan) plus the approved plan's sanitized title/summary/steps; static execution instructions. The persisted approval message `"Approve plan: <title>"` is a chat entry; the execution prompt uses the full requirement_history + approved plan (not just the approval message or plan text).
    - Acceptance example: revision message "make the hero bright blue" while plan P is pending → new planning turn gets `[original requirement, "make the hero bright blue"]` + P; revised plan P2 approved → execution prompt contains `[original requirement, "make the hero bright blue"]` + P2 title/summary/steps, so the revision detail is never lost even if P2's concise text omits it.
  - Live activity frames (`thinking_delta`, `thinking_end`, `tool_call`, `tool_result`) may be sent during a `generating` turn before `assistant_message`/`turn_finished`; live frames remain transient (not replayed individually), while bounded per-turn progress/activity/plan history is persisted and served by `GET /api/sessions/{id}/turns` (see Turn record).
  - Frame shapes:
    - `{"type":"assistant_delta","turn_id":"<uuid>","text":"<chunk>"}` — optional, zero or more; clients must tolerate none/partial; `assistant_message` is authoritative.
    - `{"type":"thinking_delta","turn_id":"<uuid>","step":<integer>,"text":"<chunk>"}` — optional, zero or more per step; incremental reasoning/thinking text for that turn step. Transient (never persisted, never replayed).
    - `{"type":"thinking_end","turn_id":"<uuid>","step":<integer>}` — optional; sent after the last `thinking_delta` of a step to mark that step's reasoning segment finished (clients may also end a thinking segment on the next non-thinking frame or turn end).
    - `{"type":"tool_call","turn_id":"<uuid>","step":<integer>,"call_id":"<string>","name":"<tool name>","arguments":"<string>"}` — emitted when the agent dispatches a tool call; `arguments` is the raw JSON string as produced by the model, bounded to 4000 characters with a `…[truncated]` marker when longer and sanitized (known secrets redacted); live event transient, bounded history persisted per turn. Calls to the control meta-tools `report_progress` and `propose_plan` are not emitted as public `tool_call`/`tool_result` frames (see the meta-tool sections).
    - `{"type":"tool_result","turn_id":"<uuid>","step":<integer>,"call_id":"<string>","name":"<tool name>","is_error":<boolean>,"summary":"<string>"}` — emitted when the tool call settles; `summary` is a bounded (≤1000 chars) sanitized textual summary of the tool result, with secrets redacted; live event transient, bounded history persisted per turn. `call_id` pairs it with its earlier `tool_call` on the same turn.
    - `{"type":"progress","session_id":"<id>","turn_id":"<uuid>","seq":<integer>,"progress":{"stage":"analyzing" | "planning" | "building" | "checking" | "wrapping_up","title":"<string>","detail":"<string>" | null,"plan":[{"id":"<string>","label":"<string>","status":"pending" | "in_progress" | "done"}],"status":"running" | "done" | "error" | "cancelled","source":"model" | "derived","updated_at":"<ISO 8601 UTC>"}}` — user-friendly progress snapshot for a turn; see Progress frames and snapshot replay. Live frames are transient/not replayed individually, while the latest/final snapshot per turn is persisted in the turn history (`GET /api/sessions/{id}/turns`); the active-turn in-memory snapshot is replayed after `ready`.
    - `{"type":"plan","session_id":"<id>","turn_id":"<uuid>","plan": <Plan>}` — proposed/updated/approved/superseded plan; see Plan-first flow. Broadcast for accepted `propose_plan`, approval, cross-turn supersede, and (current pending plan) on connect; latest plan per turn persisted in turn history.
    - `{"type":"activity_snapshot","session_id":"<id>","turn_id":"<uuid>","activity":[<persisted activity items>],"truncated":<boolean>}` — connection-only snapshot sent once after `ready` (after progress/plan frames) when the session has an active turn (`queued`/`generating`); not broadcast, not persisted itself. It is the authoritative boundary for the active turn's Technical details: replace the active turn's live activity state with this snapshot, then apply subsequent live activity frames (merge rules in Activity snapshot/reconnect merge rules).
    - `{"type":"assistant_message","turn_id":"<uuid>","message": <assistant Message>}`
    - `{"type":"turn_finished","turn_id":"<uuid>","turn_kind":"planning" | "execution","finish_reason":"completed" | "cancelled" | "error","error"?: {"code":"agent_error" | "model_error" | "timeout" | "internal_error" | "plan_missing" | "planning_guard_unavailable" | "session_token_limit_reached","message":"<text>"}}`
    - `{"type":"status","session_id":"<id>","status":"<SessionStatus>"}` (any session status transition, including deletion statuses)
    - `{"type":"session","session": <Session>}` — also broadcast whenever any Session field changes (status, title, published fields, last_error, updated_at), so clients always have the latest snapshot.
    - `{"type":"delete_progress","session_id":"<id>","status":"deleting" | "delete_ready" | "delete_failed","steps":[{"id":"take_site_offline" | "clean_files" | "remove_config","label":"<human label>","status":"pending" | "active" | "done" | "error","error"?: "<short message>"}],"current_step":"<id>" | null,"error"?: {"step":"<id>","message":"<text>"}}` — staged deletion progress snapshot; `steps` is always the fixed ordered list below with stable server-supplied labels `"Take website offline"`, `"Clean session files"`, `"Remove publication config"`; `current_step` is the `active` step id while `deleting`, the failing step id when `delete_failed`, and `null` when `delete_ready`; the failing step carries a short `error` string and the top-level `error` is `{"step":"<failing id>","message":"<text>"}`; broadcast on cleanup start, on every step transition, and on completion/failure; retry resets all steps to `pending` then first step `active` (already-done steps from a failed attempt are re-run idempotently); transient (never persisted, never replayed on connect/reconnect).
    - `{"type":"session_deleted","session_id":"<id>"}` — broadcast to clients connected to that session after the final `DELETE` succeeds; clients remove the session from their state; the server may close that session's WebSocket connections after sending (clients must not reconnect).
    - `{"type":"asset_updated","session_id":"<id>","asset": <MediaAsset>}` — additive session frame broadcast whenever a session media asset is created (`uploading`), transitions status (`processing` → `ready` | `failed`), or has metadata updated via `PATCH /api/sessions/{id}/assets/{asset_id}`. Non-breaking: clients that do not recognize `asset_updated` ignore it safely. Not replayed on connect; clients hydrate current assets and quota via `GET /api/sessions/{id}/assets` on open/reconnect/session switch.
    - `{"type":"asset_deleted","session_id":"<id>","asset_id":"<uuid>"}` — additive session frame broadcast when a session media asset is soft-deleted (`DELETE /api/sessions/{id}/assets/{asset_id}`), an in-progress upload is aborted (`DELETE /api/sessions/{id}/assets/uploads/{upload_id}`), or synchronous `POST /api/sessions/{id}/assets/uploads/{upload_id}/complete` validation (`415`/`422`) aborts and removes an uncommitted `uploading` asset. Non-breaking and not replayed on connect; clients remove the asset from local state and may refresh quota via `GET /api/sessions/{id}/assets`.
- **Progress frame semantics and broadcasts (broadcast to all clients connected to the session):**
  - Frame shape: `{"type":"progress","session_id":"<id>","turn_id":"<uuid>","seq":<integer>,"progress":{"stage":"analyzing" | "planning" | "building" | "checking" | "wrapping_up","title":"<string>","detail":"<string>" | null,"plan":[{"id":"<string>","label":"<string>","status":"pending" | "in_progress" | "done"}],"status":"running" | "done" | "error" | "cancelled","source":"model" | "derived","updated_at":"<ISO 8601 UTC>"}}`
  - `seq` is a per-turn monotonic integer starting at 1 (every broadcast, including snapshot replay uses the current snapshot's seq); clients ignore stale/duplicate frames for the same turn (`seq <= last`) and frames for unknown/closed turns. `plan` is always present (`[]` when absent), max 6 items, unique `id` (`^[a-z0-9][a-z0-9_-]{0,23}$`), `label` 1–60 chars, `status` one of `pending|in_progress|done`, at most one `in_progress` item. `title` is 1–80 chars; `detail` is null or ≤240 chars. **Lengths are measured in Unicode code points** after trimming leading/trailing whitespace and collapsing internal whitespace runs (including newlines/tabs) to a single space; `detail: null`/`plan: null` are accepted as omitted (`detail` → `null`, `plan` → `[]`); unknown extra fields (including inside plan items) are ignored. Truncation uses a `…[truncated]` marker that counts inside the bound; over-limit raw input to `report_progress` fails validation (never silently truncated at tool-side); server-side post-sanitization bounds truncate with the marker after redaction/path replacement.
  - Server-enforced guarantees on progress strings: configured known secrets (API keys, internal/worker tokens, DB/Redis passwords, credentials) are redacted, known server absolute path prefixes (data/workspaces/staging/published/backend) are replaced/stripped, and post-sanitization bounds are applied (redaction before truncation so a secret can never survive truncation). The server does not claim to strip arbitrary commands or arbitrary user-supplied paths from free-form model text; prompt/tool guidance forbids commands, paths, raw chain-of-thought and secrets, while server sanitization guarantees are the known-secret/path-replacement/bounds rules above. Strings are plain text; `stage` enum is fixed. `updated_at` is server time of the progress change.
  - When a turn is accepted: initial derived `progress` frame (`source:"derived"`, `status:"running"`, `stage:"analyzing"`) is broadcast after the accepted-message `user_message`/`session`/`status` frames (see user_message ordering). `source` is `model` when the frame comes from an accepted `report_progress` call, `derived` when derived from turn status/activity/tool events.
  - Derived fallback rules (deterministic defaults; the frontend only consumes `progress` frames and does not re-derive stages): while the turn is `queued`/`generating`, if no accepted model progress has been received for that turn, the server updates derived progress whenever the derived snapshot (`stage`/`title`/`detail`/derived plan) changes — not only when `stage` changes — and never spams unchanged snapshots. Minimum deterministic triggers (monotonic stage order `analyzing` < `planning` < `building` < `checking` < `wrapping_up`):
    - accepted turn / queued→generating start → `analyzing` (queued title while queued; active/working title+detail once generating);
    - first inspection tool call (`read`/`glob` or equivalent requirement/template inspection) before any file mutation → `planning`;
    - first file mutation tool call (`write`/`edit` or equivalent) → `building`;
    - a build/check/verification tool call or `bash` command whose command mentions build/test/lint/check/verify (case-insensitive) → `checking` (skipped if none occurs);
    - first assistant final-text delta/message for the turn (or final-answer phase) → `wrapping_up`;
    - turn end → status `done`/`cancelled`/`error` (see below).
    Backend may refine these heuristics deterministically as long as they are covered by backend tests, emit friendly user-facing `title`/`detail` (English defaults are acceptable; no raw tool names/paths/arguments required; derived `plan` may be `[]` or a stable derived checklist), and never expose raw tool details. Model progress is not required for a turn to succeed.
  - Once an accepted `report_progress` progress frame (`source:"model"`) has been received for the turn, derived updates must not overwrite the model's `stage`/`title`/`detail`/`plan` (the server may still emit a final status update on turn end). Before the first model progress, derived frames may be replaced at any time by a model frame.
  - Turn end: for every accepted turn (all finish paths: completed, cancelled running, queued-cancelled, queued-start failure, error, persistence failure; planning turns included), right before `turn_finished` the server broadcasts a final `progress` frame with `status` set from the outcome (`"done"` for `finish_reason: completed`, `"cancelled"` for cancelled, `"error"` for error), keeping the latest `stage`/`title`/`detail`/`plan`/`source` (and setting a short friendly title/detail if none exists); `updated_at` updated. No `progress` frames for that turn follow `turn_finished`. The final `progress` frame is sent for queued-then-cancelled turns too (`status:"cancelled"`). Every progress snapshot change (including the final one) is persisted as the turn's latest progress for `GET /turns`; persistence failure is best-effort and must not fail the turn.
  - Final-progress ordering acceptance examples:
    - Completed execution turn: `user_message`/approval start frames → `session` → `status: generating` → initial derived `progress` (running, seq 1) → optional model `progress` (running, source model, seq 2..n) → `assistant_message` → final `progress` (`status: "done"`) → `turn_finished` (`completed`, `turn_kind:"execution"`) → `session`/`status` (`idle`).
    - Completed planning turn with plan: `user_message` (`turn_kind:"planning"`) → `session` → `status: generating` → initial derived `progress` (seq 1) → accepted `propose_plan` → `plan` frame (`status:"pending"`) → optional assistant text → `assistant_message` → final `progress` (`status:"done"`) → `turn_finished` (`completed`, `turn_kind:"planning"`) → `session`/`status` (`awaiting_plan`, `last_error:null`).
    - Running cancel: accepted start frames as above → final `progress` (`status: "cancelled"`) → `turn_finished` (`cancelled`) → `session`/`status` (`idle`).
    - Queued cancel: `ready` → `user_message` → `session` → `status: queued` → initial derived `progress` (queued title, seq 1) → final `progress` (`status: "cancelled"`) → `turn_finished` (`cancelled`) → `session`/`status` (`idle`).
    - Queued → generating → completed: `ready` → `user_message` → `session` → `status: queued` → initial derived `progress` (queued/waiting title, seq 1) → later `session` (`generating`) → `status: generating` → derived working `progress` (seq 2, analyzing/working title) → optional model/derived updates → `assistant_message` → final `progress` (`status: "done"`) → `turn_finished` (`completed`) → `session`/`status` (`idle`).
    - Queued start failure: `ready` → queued frames/initial progress as above → `session`/`status: generating` → derived working `progress` (seq 2) → final `progress` (`status: "error"`) → `turn_finished` (`error`) → `session`/`status` (`failed`). A queued turn whose start gate sees recorded cumulative tokens at/above the fixed 100M cap uses this same ordering with `error.code: "session_token_limit_reached"` and the exact cap message, without invoking the engine (no model/tool execution).
    - Error: accepted start frames as above → final `progress` (`status: "error"`) → `turn_finished` (`error`) → `session`/`status` (`failed`).
    - Reconnect while active: connect → `ready` (session `queued`/`generating`) → one `progress` snapshot frame (current seq, that connection only) → one pending `plan` frame if a current pending plan exists (including an active planning turn after `propose_plan`) → one `activity_snapshot` frame for the active turn → subsequent live `progress`/activity frames → final `progress` → `turn_finished`; historical plan/progress/activity is restored via `GET /turns`. Connect after finalize or after reload: `ready` (session `idle`/`failed`/`awaiting_plan`) → no active `progress` snapshot/`activity_snapshot`; if session `awaiting_plan` with pending plan, one `plan` frame after `ready`; history via `GET /turns`.
  - Snapshot replay: the server keeps an in-memory progress snapshot for the session's active turn (`queued` or `generating`). When a client connects (or reconnects) while a turn is active, the server sends the current snapshot as one `progress` frame after `ready`, to that new connection only (not re-broadcast to other connections).
    - Snapshot creation/update is atomic with the corresponding progress broadcast under the same per-session serialization/lock used for broadcasts. On connect, reading the snapshot, sending `ready`, and registering the connection are serialized with progress broadcasts so that a given `seq` is **never sent twice** to the same connection: an existing connection receives the broadcast; a connection registered during/after the snapshot read receives the snapshot once; the next broadcast has a higher `seq`. Clients still ignore stale/duplicate frames (`seq <= last`) defensively.
    - Finalization boundary: the final `progress` frame (terminal `status`) is broadcast to existing connections before `turn_finished`; the active snapshot is removed as part of the same serialized finalization step, before/alongside broadcasting the terminal `turn_finished` and the session's terminal `idle`/`failed`/`awaiting_plan` state. Invariant: a client whose `ready.session.status` is not an active turn status (`queued`/`generating`) never receives a progress snapshot; a client connecting while the session is `queued`/`generating` always receives the active snapshot exactly once after `ready` (and never a snapshot whose `status` is already terminal as a running snapshot). Connect/finalize race behavior is covered by tests.
    - Completed/cancelled/failed turns' live frames are not replayed after reconnect/reload and are never stored in `GET /api/sessions/{id}/messages`; their bounded plan/progress/activity history is restored from `GET /api/sessions/{id}/turns`. After an API restart mid-turn, existing turn reconciliation applies (interrupted turns become `error` with persisted progress `status:"error"`) and there is no active progress replay.
  - `progress` frames are transient live frames like activity frames; malformed/invalid `progress` frames must be ignored by clients without breaking the page.
- **Plan-first flow semantics and broadcasts:**
  - Every accepted `user_message` starts a **planning** turn (read-only mode, must call `propose_plan`; no workspace/state mutation allowed before approval). A planning turn that finishes `completed` with an accepted pending plan sets session status `awaiting_plan`; without an accepted plan it fails with `turn_finished` error code `plan_missing` and session `failed` (see Planning-turn rules).
  - `propose_plan` accepted: the server stores the Plan (`status:"pending"`), persists it as the turn's latest plan, and broadcasts `{"type":"plan","session_id":"<id>","turn_id":"<uuid>","plan": <Plan>}`. Within the same planning turn, only the latest accepted call is stored/exposed; a newer accepted call replaces the turn's plan and broadcasts only the new pending `plan` frame (no superseded frame/persisted record for the earlier same-turn proposal; the client replaces that turn's plan card). Across turns/revision/deletion/abnormal termination, a previously pending plan is marked `superseded` and persisted (see below). `report_progress` and `propose_plan` meta-tools never appear as public tool frames.
  - Plan approval (`POST /api/sessions/{id}/plans/{plan_id}/approve`): after the approval precedence checks (including the fixed-cap check, which rejects with `409 session_token_limit_reached` and leaves the plan `pending` and session `awaiting_plan`), marks the pending plan `approved` (`decided_at` set), creates the approval user message and an execution turn (subject to the global max-3/FIFO queue; task context per Turn task context), then broadcasts in order: (1) `plan` frame with `status:"approved"`; (2) `{"type":"user_message","turn_id":"<exec turn>","turn_kind":"execution","message": <approval user Message>}`; (3) `session`; (4) `status: "queued" | "generating"`; (5) initial derived `progress` for the execution turn.
  - Revision: while `awaiting_plan`, a `user_message` is accepted as a new planning turn (see user_message ordering; revision task context per Turn task context): the pending plan is marked `superseded` (decided_at set), persisted, and a `plan` superseded frame is broadcast before the new turn's frames; existing approved/superseded plans are immutable. Plan approval is only possible while session status is `awaiting_plan` and the plan is the current pending plan. If the session's recorded cumulative usage is at/above the fixed 100M cap, a revision `user_message` is rejected with the WS cap error before any supersede/message/turn persistence (pending plan and `awaiting_plan` remain unchanged).
  - Staged deletion started from `awaiting_plan`: before the deletion start frames, the pending plan is marked `superseded` (decided_at set), persisted, and broadcast as a `plan` superseded frame; then normal deletion broadcasts. During `deleting`/`delete_ready`/`delete_failed` the plan card remains historical with buttons disabled/hidden; approval returns `409 session_deleting`; final `DELETE` removes plans/turns with the session.
  - On connect: if the session has a current pending plan (session `awaiting_plan`, or an active planning turn that accepted `propose_plan`), after `ready` (and active progress snapshot) the server sends one `plan` frame with that pending plan to the new connection only; historical plans/progress/activity are loaded from `GET /turns`.
  - Console mapping: plan frames update/insert the Plan card associated with the frame's `turn_id`; approval status replaces the pending plan (`pending` → `approved`); superseding marks old card superseded and a new plan card appears on the new planning turn.
  - Acceptance examples: initial requirement → planning turn prompt contains the requirement text, read-only allowlist enforced, `propose_plan` accepted → `plan` pending → turn completes → `awaiting_plan`; user revision "make it simpler" while awaiting_plan → old plan `plan` superseded frame → new planning turn prompt contains original requirement + old plan title/summary/steps + "make it simpler" → new plan pending; approve → execution turn prompt contains original requirement + approved plan title/summary/steps → execution progress/assistant answer → `idle`; abnormal planning cancel/error while a plan was pending → `plan` superseded frame before final progress/turn_finished, session `idle`/`failed`, no pending plan; interrupted planning turn after API restart → reconciliation marks its pending plan superseded and progress error; reconnect during planning after `propose_plan` → `ready` + progress snapshot + pending `plan` frame + `activity_snapshot`.
- **Activity snapshot/reconnect merge rules (server + client):**
  - Server serializes activity persistence, live activity broadcast, and connection registration with the per-session lock. On connect, the `activity_snapshot` is captured from the persisted/aggregated (retained) activity for the active turn under that lock and sent after `ready` (and progress/plan frames); any retained activity event before the snapshot boundary is included in the snapshot, and any event after it is broadcast to the now-registered connection. For retained/persisted events within documented bounds, a live event is delivered once per connection (in snapshot or live frame, never both); events omitted by best-effort persistence failure or dropped/frozen by the 200-item/8000-code-point caps are not recoverable by reconnect, and the snapshot carries `truncated:true` (or omits failed rows) as applicable.
  - Client: on `activity_snapshot`, replace the active turn's live activity state with the snapshot (thinking items keyed per `(turn_id, step)`, tool items keyed `(turn_id, call_id)`; rendering in arrival order; unmatched persisted `tool_call` neutral as specified; persisted snapshot thinking items without a replayed `thinking_end` render as finished/collapsed rows, not as streaming). Then apply subsequent live frames: `thinking_delta` for an existing non-frozen step appends text to that step's existing item (keeping its position; creates the item at the current end if absent); once a thinking item is marked truncated/frozen at 8000 code points, ignore further `thinking_delta` text for that step (keep the bounded display); `thinking_end` marks that step segment finished; `tool_call` creates/upserts a row keyed by `call_id`; `tool_result` updates the matching row (orphan results render standalone as before). After a `truncated:true` snapshot the client still displays subsequent live frames in memory for the active turn (without persisting them) until turn end. `GET /turns` is authoritative for historical/finished turns and as fallback before the WS snapshot; once an active-turn `activity_snapshot` is applied, ignore stale active-turn activity from earlier GET responses (local state is replaced by snapshot + future frames).
  - Acceptance test: reconnect mid-thinking and mid-tool must receive `ready` + active progress snapshot + current pending plan (if any) + one `activity_snapshot` (no duplicate tool rows or duplicated thinking chunks; subsequent chunks/tool events append exactly once) and finish with the same activity as a continuous connection (within documented bounds).
- **Deletion broadcasts (broadcast to all clients connected to the session):**
  - Start/retry: `delete_progress` (first step `active`) + `session` (status `deleting`, `last_error: null`) + `status` (`deleting`).
  - Each step transition: `delete_progress` with the updated step statuses/current_step.
  - Cleanup done: `delete_progress` (all steps `done`, status `delete_ready`, `current_step: null`) + `session` (status `delete_ready`, `last_error: null`) + `status` (`delete_ready`).
  - Cleanup failure: `delete_progress` (failing step `error` + `error:{step,message}`, status `delete_failed`, remaining steps `pending`) + `session` (status `delete_failed`, `last_error` short message) + `status` (`delete_failed`).
  - Final delete: `session_deleted` (after the DB transaction commits); no further frames for that session.
- **Publish broadcasts (broadcast to all clients connected to the session):**
  - Start: `{"type":"status","session_id":"<id>","status":"publishing"}` + `{"type":"session","session": <Session>}`
  - Success: `{"type":"published","session_id":"<id>","published_url":"https://atoms.treezh.com/p/<id>/","published_at":"<ISO UTC>"}`, then `{"type":"session","session": <Session>}` (with `published_url`/`published_at` and `status: "idle"`), then `{"type":"status","session_id":"<id>","status":"idle"}`
  - Failure: `{"type":"session","session": <Session>}` (with `status: "failed"`, `last_error`), then `{"type":"status","session_id":"<id>","status":"failed"}` (previous publication fields remain if any)
- **Concurrency rules:** at most one turn per session; at most 3 turns `generating` globally; additional accepted turns stay `queued` and start in FIFO order as generation slots free.
- **Disconnect:** an accepted turn or publish continues to completion and is persisted. On reconnect the client recovers current session state via `GET /api/sessions/{id}`, messages via `GET /api/sessions/{id}/messages`, and plan/progress/activity history via `GET /api/sessions/{id}/turns`; missed live frames (`assistant_delta`, `thinking_delta`, `thinking_end`, `tool_call`, `tool_result`, `progress`) are not replayed individually; the current active-turn `progress` snapshot, current pending `plan` (if any), and active `activity_snapshot` are sent once after `ready` (in that order), and `ready` carries the current session state. An active turn keeps emitting future progress/activity frames to the new connection.
- **Errors:** protocol/validation errors use `{"type":"error","code":"invalid_request" | "turn_in_progress" | "publish_in_progress" | "session_deleting" | "session_token_limit_reached" | "internal_error","message":"..."}` and keep the connection open unless the server explicitly closes it.
- **Staged deletion semantics:** after the final `DELETE`, the session row and its messages no longer exist; `GET /api/sessions/{id}` and `GET /api/sessions/{id}/messages` return `404 session_not_found`, and the public `/p/<id>/` URL returns `404` (it was already taken offline in the first cleanup step). If the API restarts while a session is `deleting`, startup reconciliation marks it `delete_failed` with a short `last_error` so the user can retry cleanup; a `delete_ready` session stays `delete_ready` across restarts.

- **Activity streaming semantics (server):**
  - Activity frames are produced from DeepSeek Harness session events forwarded as they arrive: committed `assistant/message` embedded compact stream `reasoning-chunks` → `thinking_delta` (per chunk) then `thinking_end` per step; `tool/call` → `tool_call`; `tool/result` → `tool_result`; `assistant/message` `text-chunks` → `assistant_delta` (existing behavior).
  - The Harness SDK forwards committed session events (not a token-live stream), so thinking chunks may arrive as a burst when a step's model response settles, while `tool_call` arrives when the call is dispatched and `tool_result` when it completes. Ordering follows Harness event order: `tool_call` always precedes its matching `tool_result`, and every activity frame for a turn precedes that turn's `turn_finished`.
  - `step` is the Harness step number within the turn (integer; clients treat it as opaque grouping metadata). Live activity frames are transient and never stored in `GET /api/sessions/{id}/messages`; bounded sanitized activity history is persisted per turn and served by `GET /api/sessions/{id}/turns` (thinking merged per step ≤8000 code points, tool_call arguments ≤4000, tool_result summary ≤1000, max 200 items/turn, `truncated:true` when capped; arrival order preserved).
  - Servers must bound/truncate `arguments` (4000 chars) and `summary` (1000 chars) and redact known secrets (API keys, internal/worker tokens, credentials) before broadcasting/persisting; a tool result summary may be truncated or reduced to a safe textual digest.
  - Clients must tolerate missing/partial activity frames (e.g. harness emits none, a reconnect misses earlier frames) and never fail the turn because of them.

- **Activity UI behavior (console — secondary "Technical details"):**
  - **Global Technical details switch:** the console exposes an accessible switch (e.g. labelled "Technical details" / `Show technical details`, shown in the chat header/toolbar) that controls whether Technical details are displayed at all. Default **off**; the preference is persisted in `localStorage` and survives session switches and reloads. When off, all per-turn Technical details panels/sections are hidden (live and historical) without affecting data collection or persistence. When on, per-turn panels render as below. The switch has `role="switch"`/`aria-checked`, keyboard operation and a visible label; mobile-accessible.
  - Render each turn's raw thinking text segments and tool-call rows in arrival order inside an expandable per-turn **Technical details** panel (e.g. labelled "Technical details" / `思考与工具调用` with a compact count summary) below/inside the turn, above the final assistant answer. Rows are driven by live activity frames for the active turn and by persisted `Turn.activity` history (`GET /api/sessions/{id}/turns`) for historical/finished turns (including after session switching/reload/reconnect).
  - The Technical details panel is **collapsed by default in every state** (while `queued`/`generating` and after `turn_finished`), updating live in the background and **never auto-expanding** while generating. Users can manually expand/collapse the panel or individual rows at any time; a manual toggle is respected for that turn (including through `turn_finished`) and resets to collapsed on the next turn. (This supersedes the earlier "expanded while generating" default; the friendly Progress card is now the primary live surface.)
  - Inside the panel, only when the user has manually opened it, thinking segments and tool-call rows keep their existing row behavior: a streaming thinking segment is shown expanded with a streaming indicator until `thinking_end`/next phase, then collapses to a one-line row; a running tool row shows `name` + short argument preview and collapses on `tool_result` to `name` + success/error status + short snippet (`is_error: true` visibly marked). Opening/closing the panel never triggers auto-collapse of rows on finish beyond these row rules; all bounds/sanitization/plain-text rendering rules stay in force.
  - A turn with no activity (live or persisted) renders no Technical details panel (no empty placeholder); a turn with activity but no progress record still renders the Technical details panel collapsed by default. If a turn's persisted `activity` is `truncated: true`, show a small truncated note; an unmatched historical `tool_call` (dropped result due to cap) renders as a neutral row (name + argument preview + "Activity truncated") with no running spinner.
  - Manual per-turn expand/collapse state (panel/rows) is ephemeral client state: it may be kept in the per-session cache across session switching within the same page session, resets to collapsed on full reload, and is preserved across toggling the global Technical details switch; only the global on/off preference is persisted in `localStorage`.

- **Progress UI behavior (console):**
  - Render a primary, user-friendly per-turn **Progress card** (in chat flow, above the final answer and above Technical details): heading from `progress.title`, optional `progress.detail`, and a checklist/stepper from `progress.plan` in order with per-item state `pending` (dim/upcoming), `in_progress` (spinner/highlight + current), `done` (✓); when `plan` is empty show the title/detail (and a working indicator while running) without inventing a checklist. Strings render as safe plain text (no HTML/Markdown injection); no raw server paths/secrets/commands.
  - While `progress.status === "running"`: show an animated working indicator and an elapsed-time indicator for the turn (client-side timer; accessible, not announced on every tick). Timer start reference is the turn's user-message accepted time (the client's own `user_message` frame/send time, or the persisted user message `created_at` after a full reload); `progress.updated_at` is not the start time and must not reset the timer. Reconnect snapshot replay in the same page session does not reset a running timer to 0. When `status === "done"` show a completed state (✓, e.g. "Done"); when `status === "error"` or `"cancelled"` show a clear stopped/error state (colors/text distinct; keep the existing turn error/cancel UI/banner for details). The card remains visible for finished and historical turns (per-turn, keyed by `turn_id`; new turn adds a new card; historical completion cards are restored from persisted `Turn.progress` via `GET /turns`; legacy turns without persisted progress show no fabricated card).
  - **No standalone typing/ellipsis bubble:** do not render the extra "…" typing/working bubble below the progress card (or anywhere in the chat flow while queued/generating). The Progress card (or its placeholder) is the only working/waiting indicator; no `…` bubble appears during any phase (including planning/execution, done, error, cancelled).
  - Final-plan consistency: the client never invents or rewrites plan item statuses; it keeps the latest `plan` received even when the overall `status` becomes `done`/`error`/`cancelled`. When overall status is not `running`, the overall state takes visual/accessible precedence: stop spinners/animations on any `in_progress` item, show its last known label/status neutrally, and do not fake ✓ completion marks for pending/in_progress items (e.g. cancelled/error card shows stopped state with the last checklist).
  - Before the first `progress` frame arrives for an accepted turn (or after reconnect before snapshot), if the session status is `queued`/`generating` with no card content yet, show a friendly placeholder card ("Working on your request…" / queued text) so the user never sees a blank progress area; update it in place when `progress` arrives. After reconnect while a turn is active, apply the server snapshot `progress` frame after `ready`; ignore stale/duplicate frames (`seq <= last` for the same turn), malformed frames, and progress for unknown/closed turns.
  - **Persisted history & session switching:** load `GET /api/sessions/{id}/turns` when a session is selected/opened and on reconnect/refresh, and hydrate per-turn plan/progress/Technical details (keyed by `turn_id`; `Message.turn_id`, `Turn.turn_id` and WS `turn_id` provide the association). Keep per-session state caches so switching sessions never drops a previous session's progress cards, plan cards, or Technical details; switching back shows the cache immediately and refreshes from persisted history + active WS snapshot/live frames. The frontend needs **one WebSocket for the selected session only** — it does not need background sockets for non-selected sessions: when a turn runs in a non-selected session, its history is persisted server-side and loaded from `GET /turns` when the user selects it (and refreshed on select/focus/reconnect); the session list keeps polling statuses. For the active selected turn, live frames update state; persisted turns provide history/legacy fallback; an active `activity_snapshot` replaces active live activity state per merge rules. Existing activity/progress/plan state remain separate from messages and apply safely on `ready` without wiping persisted historical turns; a reload with no live snapshot still shows all persisted cards/Technical details after loading turns.
  - **Session switching/active cache:** switching sessions must not mutate/clear cached turn cards of other sessions; non-selected sessions are refreshed from persisted history when selected/focused, and the selected session's active turn reconnects (WS snapshot + activity_snapshot). Closing/reopening a session re-fetches persisted turns as the source of truth (latest history wins) and then applies any active snapshot/live frames.
  - Progress card updates are live (`aria-live="polite"` for title/detail/stage changes, not timer ticks), keyboard/screen-reader accessible, responsive/mobile-safe; existing publish/delete/composer/mobile flows stay unchanged. A turn with a progress card and no activity renders the card only; a turn with neither renders neither.
  - The Technical details panel remains the place for raw thinking/tool rows; `report_progress` calls never appear as tool rows.

- **Plan-first UI behavior (console):**
  - **Plan card:** render a per-plan card in the chat flow for each planning turn that has a `plan` (live `plan` frame or persisted `Turn.plan` from `GET /turns`), attached to the planning turn and shown above the final assistant answer/Technical details: plan `title`, `summary`, and ordered numbered `steps` (step title + optional detail), with a status badge (`pending`, `approved`, `superseded`). Strings are safe plain text (no HTML/Markdown injection); no raw server paths/secrets/commands; accessible heading/list semantics, responsive/mobile wrapping.
  - **Pending plan actions:** when a plan is the current pending plan (`status: "pending"` and session status `awaiting_plan`), show a primary **"Start implementation"** button and a secondary **"Modify plan"** button (e.g. labels `Start implementation` / `Modify plan`). "Start implementation" calls `POST /api/sessions/{id}/plans/{plan_id}/approve`; while the request is in flight disable the buttons and show a small pending state; on success the `plan` frame updates the card to `approved`, the approval user message ("Approve plan: <title>") appears as a user-side entry, and the execution turn's progress card/answer follows; on errors (`409 plan_not_pending`/`turn_in_progress`/`session_deleting`, `404`, `500`/network) show a clear message, refresh turns/session state, and keep the UI consistent (do not silently enable stale buttons).
  - **Modify plan:** "Modify plan" focuses the composer (scrolls it into view) and shows a hint/placeholder such as "Describe changes to the plan…"; the user sends a normal chat message, which starts a new planning turn, marks the pending plan `superseded` (card badge updates, buttons disabled), and renders the new plan card when proposed. Users can also type a revision directly in the composer while `awaiting_plan`.
  - **Session state/badge:** when status is `awaiting_plan`, show a clear session badge (e.g. "Plan ready" / "Awaiting approval"), composer remains enabled for revisions, and Publish is disabled/hidden with explanation until a plan is approved and implementation completes. Delete is enabled/allowed from `awaiting_plan`; starting staged cleanup marks the pending plan superseded (buttons disappear/disabled; delete confirmation UI applies) and during `deleting`/`delete_ready`/`delete_failed` the plan card remains historical with no active buttons; Publish returns `plan_pending` while `awaiting_plan`.
  - **Per-turn layout order:** inside each turn, render in order: (1) that turn's user message (a normal user message for a planning turn, or the approval user message for an execution turn), (2) the Progress card, (3) the Plan card (planning turns with a plan; primary content for that turn), (4) Technical details (only when the global switch is on), (5) the final assistant answer. Planning turns show the normal Progress card/placeholder while analyzing/proposing; approved/superseded plan cards remain in order in history without active buttons; reload/switch restores pending plan cards + enabled buttons from persisted turns/plan frame; legacy turns without plans show none.
  - **Accessibility:** plan card buttons are real keyboard-focusable buttons with clear accessible names and disabled states; status changes announced politely; focus remains sensible after approval/supersede; mobile layout keeps steps and buttons usable without horizontal overflow.

- **Session limit UI behavior (console):**
  - The session sidebar shows the retained session count against the limit (e.g. `Sessions 3/10`), computed from `GET /api/sessions` (`sessions.length` and its `limit`, falling back to `10` if a cached/older response lacks `limit`).
  - When `sessions.length >= limit`, the **New session** control stays accessible but does not call `POST /api/sessions`; activating it shows a clear message that at most 10 sessions can be retained and an existing session must be deleted first (e.g. inline hint / toast: "Session limit reached (10). Delete a session before creating a new one."), directing the user to the existing staged + final delete flow. It must not create a phantom/empty session or navigate away from the current session.
  - A session in `deleting`/`delete_ready`/`delete_failed` still counts; the count and New session availability update only after the final `DELETE` succeeds (`204` or `session_deleted` frame, or refreshed `GET /api/sessions`). After that, creating a session is enabled again.
  - If `POST /api/sessions` returns `409 session_limit_reached` (e.g. stale count, another tab, or concurrent create), show the same clear message, refresh the session list, and keep the current session/welcome stable (no unhandled error, no phantom session).
  - Accessibility: the limit message is announced politely (status/live region or alert) and the New session control's disabled/limit state is conveyed accessibly; layout stays mobile-safe.

- **Fixed token limit UI behavior (console):**
  - When a `user_message` WS error frame or plan-approve response returns `session_token_limit_reached` (HTTP `409` envelope or WS `{"type":"error","code":"session_token_limit_reached",...}`), show the server message `This session has reached its 100M token limit. Start a new session to continue.` clearly in the console (inline near the composer/plan action, in a `role="alert"`/polite status as appropriate) without losing the session history or closing the connection; do not show raw/unhandled errors and do not invent or alter the cap. Read/data/config/share/publish/delete and the New session control remain available; the client must not silently create a new session or modify the limit.
  - After a cap-failed turn (`turn_finished` error code `session_token_limit_reached`, session `failed` with matching `last_error`), show the deterministic error/progress state and keep further attempts rejected with the server cap error.

- **Deletion UI behavior (console):**
  - Each session exposes a delete action (e.g. sidebar/header control) that starts staged cleanup (`POST /api/sessions/{id}/delete`). Delete is allowed from `idle`, `failed`, `awaiting_plan`, and `delete_failed` (when `awaiting_plan`, starting cleanup marks the pending plan superseded and broadcasts a `plan` superseded frame before deletion frames; the plan card becomes historical with disabled/hidden approve buttons). When the session is `queued`/`generating`/`publishing`, show a clear conflict message from the `409` response instead of deleting; when `deleting`, starting again is refused but progress stays visible; when `delete_ready`/`delete_failed`, opening the deletion dialog shows the current state (final confirm enabled only for `delete_ready`; retry for `delete_failed`).
  - Show a real-time **flowchart** dialog/panel for the deletion with the three fixed ordered steps in order (`take_site_offline` → `clean_files` → `remove_config`) connected as a flow (nodes + connectors/arrows) and a per-step node state: `pending` (dim), `active` (spinner/pulse + current label), `done` (✓), `error` (✗ + short error message). Drive it live from `delete_progress`, `session`, and `status` frames. `delete_progress` is live-only and is NOT replayed on connect/reconnect/open; when the client has no `delete_progress` snapshot for the current cleanup, fall back deterministically from `session.status`:
    - `delete_ready`: derive all three steps as `done` (cleanup complete).
    - `deleting`: show a generic "Deleting…" active state with all steps `pending` (do not invent per-step progress) until the next `delete_progress` frame arrives; then render its step states.
    - `delete_failed`: show a failed banner using `session.last_error` with steps in a neutral/pending "unknown" state (the failing step id is not stored outside transient `delete_progress`); enable Retry and keep final delete disabled. Once a `delete_progress` from the current attempt has been received, show its `error` step/message instead.
  - While `deleting`: disable chat composer, publish, and starting another cleanup; show "Deleting…" status and step progress; if the user switches session/panel, the session list keeps showing `Deleting` status.
  - When `delete_ready`: all three steps show `done` (from the snapshot or derived from status), the dialog shows cleanup-complete confirmation and enables the final **"Final cleanup / Delete session"** button (the only action that calls `DELETE /api/sessions/{id}`). The final button must be disabled/hidden for every other status.
  - On `delete_failed`: when a current-attempt `delete_progress` snapshot was received, the failing step is marked `error` with its message; without a snapshot, use the `session.last_error` failed banner fallback above. Show Retry (calls `POST /api/sessions/{id}/delete` again) and keep the final delete button disabled.
  - On final `DELETE` success (`204` or `session_deleted` frame): close the dialog, remove the session from the sidebar/state, and navigate to the welcome screen or another remaining session. If `DELETE` returns `404` (already deleted) remove it locally; if `409 cleanup_required` refresh session state; on `500`/network error show a clear error and keep the session (allow retry).
  - Confirmation safeguards: starting staged cleanup and clicking final delete are distinct explicit actions; final delete is never auto-triggered on cleanup completion.

### Agent progress reporting (`report_progress` worker meta-tool)

- Purpose: let the Harness agent report user-friendly progress at milestones during a generation turn, and give the console a structured, replayable progress card. This is an internal worker/agent capability, not a public HTTP endpoint.
- Tool name: `report_progress`. It is a trusted, always-available worker-side control tool owned/shipped by the worker image (not by prompts/skills/session files, never writable by the session uid). It does not read/write workspace files, run commands, touch the network, or expose secrets; it only validates and reports progress.
- **Two-phase validation/sanitization design (explicit):** the tool executes inside the Harness runtime plugin; tool-side synchronous validation runs on raw input and returns the model tool result, while the backend/coordinator is the authoritative asynchronous sanitizer/publisher and never changes the tool result.
- Input (one JSON object; extra/unknown fields ignored, including inside plan items):
  - `stage` (required, string): one of `analyzing`, `planning`, `building`, `checking`, `wrapping_up`.
  - `title` (required, string): normalized (trim + collapse internal whitespace runs, including newlines/tabs, to one space), 1–80 Unicode code points, user-facing plain text.
  - `detail` (optional, string or null): normalized, ≤240 code points, user-facing plain text; omitted/null/empty after normalization becomes `null`.
  - `plan` (optional, array, or null = default `[]`, max 6 items): each item `{id, label, status}` where `id` matches `^[a-z0-9][a-z0-9_-]{0,23}$` and is unique in the plan, `label` is normalized 1–60 code points of user-facing plain text, and `status` is `pending` | `in_progress` | `done`. At most one item may be `in_progress`.
- **Phase 1 — tool-side (synchronous, inside the trusted runtime plugin, raw input):**
  - Normalize raw strings (trim/collapse whitespace; lengths in Unicode code points) then validate every rule: types, `stage` enum, `title` 1–80, `detail` ≤240, `plan` ≤6, id regex/uniqueness, `label` 1–60, `status` enum, ≤1 `in_progress`. Over-limit raw input always fails validation — it is **never** silently truncated at this phase.
  - On any violation: the tool returns a normal JSON tool result `{"ok": false, "error": "<short machine-readable reason>"}` with `isError: false` (it must not be a Harness schema/argument exception or `isError: true` error text) and emits no progress notification/broadcast; the turn continues. The plugin must implement this with a custom `ToolDefinition`/execute-side validation/permissive schema + validation (while still exposing the descriptive schema to the model), not `defineTool` schema pre-validation that yields Harness `Error: invalid arguments: ...`.
  - On valid input: emit the internal progress event (runtime → `harness_child` → engine → coordinator; optional child-side defense-in-depth redaction of the gateway token/workspace path only) and return the normal JSON tool result `{"ok": true}` (`isError: false`). This minimal result keeps the model's context small; the tool does not echo UI text back as context.
- **Phase 2 — server-side (authoritative, asynchronous coordinator/backend; never changes the tool result or fails the turn):**
  - Defensively re-validate the internal event shape; malformed/invalid internal progress events are ignored safely (no broadcast, no turn failure, tool result already `{ok:true}` stays as-is).
  - Sanitize/redact **all** configured known secrets (DeepSeek/worker/internal/DB/Redis/credentials) and replace/strip known server absolute path prefixes (workspaces/staging/published/backend/data paths) in `title`/`detail`/labels. Server-enforced guarantee scope is exactly: known-secret redaction, known configured path replacement/stripping, and bounds; it does not claim arbitrary command/arbitrary user-path stripping (prompt/tool guidance forbids those, but the server guarantee is the known-secret/path/bounds rule).
  - **After** redaction/path replacement, apply post-sanitization bounds (`title` ≤80, `detail` ≤240, `label` ≤60 code points) with the `…[truncated]` marker counting inside the bound (redaction/path replacement can expand length; redaction always happens before truncation so a secret can never survive truncation). Do not truncate silently before validation.
  - Assign/increment the turn's progress `seq`, store the in-memory snapshot, and broadcast a `progress` frame with `source: "model"`, `status: "running"`, `turn_id`, `updated_at`. Server processing never alters the tool's `{ok:true}` result/model context and never fails the turn.
  - **Order summary:** raw input normalize (tool-side) → validate raw (fail with `{ok:false,error}`, no event) → sanitize/path-replace (server) → bound/truncate with marker (server) → seq/snapshot/broadcast (server). `report_progress` calls and results are control-plane only: they are NOT emitted as public `tool_call`/`tool_result` activity frames and never appear in `GET /api/sessions/{id}/messages`.
- Agent guidance: the worker must add an always-on instruction in the agent system/developer prompt **and** a clear tool description:
  - At the start of a turn, call `report_progress` with a short user-facing plan (typically 3–5 steps tailored to the request) and an initial `title`.
  - Call it again at each meaningful milestone/stage change and once before the final answer; typical turn: 3–6 calls (do not spam every tool call).
  - Write `title`/`detail`/labels in the user's language (match the user's request), concise and non-technical; do not include commands, file paths, internal errors, raw chain-of-thought, or secrets.
  - Never claim a build/publish "done"/"published" before the task is actually complete (publishing is user-triggered and server-verified); describe what is happening/next honestly.
  - A skill may supplement a detailed playbook (e.g. site-build checklist), but progress reporting behavior must not depend on a skill being loaded or triggered.
- Availability/fallback: the tool and hook must be integrated via a static trusted worker asset with pinned/checked SDK compatibility (the worker must pre-check/validate the patch/plugin artifact before launching the runtime and, if missing/incompatible/startup fails with the patch, retry or start the runtime without the patch); a broken/missing plugin must never fail a turn. If the tool/hook is unavailable or the agent never calls it, the turn still runs and derived `progress` frames apply (see WebSocket progress semantics). Turn success/failure must never depend on progress reporting; validation results are normal non-error JSON tool results (`isError: false`).
- Acceptance example:
  - Model calls `report_progress({stage:"planning", title:"Planning the landing page", plan:[{id:"analyze",label:"Understand request",status:"done"},{id:"build",label:"Generate pages",status:"in_progress"}]})` → tool result `{"ok":true}` (no public `tool_call`/`tool_result` frames) → WS `progress` frame `source:"model"`, `seq` incremented, all connected clients + snapshot updated.
  - Model calls with an invalid stage or two `in_progress` items → `{"ok":false,"error":"..."}`, no `progress` frame, turn continues.
  - No `report_progress` call in a turn → derived progress frames (`source:"derived"`) progress through stages and end with `status:"done"`, `turn_finished` follows; reconnect during the turn receives the active snapshot after `ready`.

### Agent planning (`propose_plan` worker meta-tool)

- Purpose: in a planning turn (read-only, triggered by a user requirement), let the Harness agent propose an overall user-facing plan for the user to approve or modify before any implementation. Internal worker/agent capability, not a public HTTP endpoint.
- Tool name: `propose_plan`. Trusted, always-available worker-side control tool owned/shipped by the worker image alongside `report_progress` (same static read-only plugin/asset lifecycle, pinned SDK compatibility/precheck/fallback; no filesystem/network/secret access).
- Input (one JSON object; extra fields ignored):
  - `title` (required, string): normalized (trim + collapse internal whitespace runs to one space), 1–120 Unicode code points, user-facing plain text.
  - `summary` (required, string): normalized, 1–400 code points, user-facing plain text.
  - `steps` (required, array, 1–8 items): each `{id, title, detail?}` where `id` matches `^[a-z0-9][a-z0-9_-]{0,23}$` and is unique, `title` is normalized 1–80 code points, and `detail` is optional string/null normalized ≤240 code points (omitted/null/empty → null). Extra fields ignored.
- Two-phase validation/sanitization (same pattern as `report_progress`):
  - **Phase 1 tool-side (synchronous in trusted runtime plugin, raw input):** normalize then validate every rule (types, limits in Unicode code points, id regex/uniqueness, step count, no unpaired UTF-16 surrogates — reject with `{"ok":false,"error":"invalid_unicode"}`); over-limit raw input always fails validation (never silently truncated tool-side). On failure return normal JSON tool result `{"ok":false,"error":"<short machine-readable reason>"}` with `isError:false` and no plan event/broadcast; the turn continues. On success emit the internal plan event and return normal JSON `{"ok":true}` (`isError:false`).
  - **Phase 2 server-side (authoritative coordinator, asynchronous):** defensively re-validate (malformed internal plan events, including any containing unpaired UTF-16 surrogates, are ignored safely and never fail the turn); sanitize/redact all configured known secrets and replace/strip known server absolute paths in title/summary/step titles/details; then apply post-sanitization bounds with `…[truncated]` inside the bound (redaction before truncation); assign `plan_id` (UUID), store Plan `pending` as the turn's latest plan (a newer accepted call in the same planning turn replaces it; earlier same-turn proposals are discarded/not persisted; broadcast only the new pending `plan` frame), persist in turns, and broadcast `plan` frame. Server never changes the tool's `{ok:true}` result/model context. `propose_plan` calls/results never appear in public `tool_call`/`tool_result` frames, Technical details, or `GET /messages`.
- Turn-mode rules: `propose_plan` is only meaningful/allowed during `planning` turns; in an `execution` turn it returns `{"ok":false,"error":"plan_not_allowed_in_execution"}` with no state change. Planning-turn read-only allowlist/fail-closed enforcement and blocked-tool results are defined in Planning-turn rules (`read`, `glob`, `grep`, `read_image`, `propose_plan`, `report_progress` only; every other tool denied without execution; `planning_guard_unavailable` fails the turn before any model/tool run if the guard cannot be enforced; optional plugin fallback never disables the guard). Execution turns allow normal tools and receive the Turn task context (requirement + approved plan title/summary/steps).
- Guidance (always-on imperative system/developer prompt, tool description, and static worker prompt prefix alongside the progress rule): at the start of a planning turn, inspect the requirements/template briefly (read-only), then call `propose_plan` **before** attempting any implementation, with a concise overall plan tailored to the user request (title, 1–2 sentence summary, 3–8 concrete steps), in the user's language, plain non-technical text, no commands/paths/raw CoT/secrets; do not claim implementation is done; after proposing, end the turn briefly and wait for the user to approve or request changes. Moderate calls: usually one accepted `propose_plan` per planning turn (a second call replaces the plan).
- Availability/fallback: same static trusted plugin/asset precheck/version pin/retry-without-patch rules as `report_progress`; a missing/broken plugin must never fail a turn. If no plan is proposed by the end of a planning turn, the turn fails cleanly with `plan_missing` (see Planning-turn rules) rather than silently implementing.
- Acceptance example:
  - User requirement → planning turn (read-only) → `propose_plan({title:"Cozy tea shop site", summary:"...", steps:[...]})` → tool result `{"ok":true}` → `plan` frame `status:"pending"` (no writes/builds) → planning turn completes → session `awaiting_plan`. After approval, execution turn runs with approved plan; a planning turn with invalid args returns `{"ok":false,"error":"..."}` and continues; a planning turn ending with no plan fails with `turn_finished error code plan_missing`.

### POST /api/sessions/{id}/plans/{plan_id}/approve

- Purpose: approve the current pending plan and start the execution turn that implements it.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: no body.
- Preconditions/error precedence (deterministic check order): (1) session exists, else `404 session_not_found`; (2) session status in `deleting`/`delete_ready`/`delete_failed` → `409 session_deleting`; (3) session status `publishing` → `409 publish_in_progress`; (4) session status `queued`/`generating` → `409 turn_in_progress`; (5) plan exists in the session, else `404 plan_not_found`; (6) session status must be `awaiting_plan` and `plan_id` must be the current pending plan, else `409 plan_not_pending`; (7) session's recorded cumulative token usage at/above the fixed 100,000,000 cap → `409 session_token_limit_reached`; (8) unexpected → `500 internal_error`. (`turn_in_progress`/`publish_in_progress` are reachable while e.g. a planning turn remains generating after `propose_plan`, or a publish is running; UI refreshes state on conflicts.) The cap check runs after all existing validation/status/plan-state checks and before any side effect: on rejection the plan stays `pending`, the session stays `awaiting_plan`, and no approval message/turn/state change/broadcast occurs.
- Request body: no body is required; unknown extra fields (including limit-like fields) are ignored.
- Behavior: marks the plan `approved` (`decided_at` set), persists an approval user message (`role: "user"`, content `"Approve plan: <plan title>"`, `turn_id` = new execution turn id), clears `last_error`, accepts a new execution turn (`kind: "execution"`; status becomes `generating`, or `queued` if 3 turns are already generating, subject to the global max-3/FIFO rules), updates `updated_at`, and returns `202` with the updated Session. The execution turn's agent task context is the Turn task context (requirement text from the planning turn whose plan was approved + approved plan title/summary/steps); normal mutation tools and `report_progress` are enabled. Broadcasts (in order): (1) `plan` frame with `status:"approved"`; (2) `user_message` frame (`turn_kind:"execution"`, approval user message); (3) `session`; (4) `status` (`queued`|`generating`); (5) initial derived `progress` for the execution turn. Plan approval is atomic and idempotence is not assumed (a second call sees `plan_not_pending`/`turn_in_progress` per precedence).
- Success response:
  - Status: `202`
  - Body: updated Session object (`status: "queued" | "generating"`).
- Error responses:
  - `404 session_not_found`
  - `404 plan_not_found` — no plan with that id in this session
  - `409 plan_not_pending` — after the earlier status-conflict checks, the plan is not the current pending plan (already approved/superseded) or session status is not `awaiting_plan` (an immediate second approve while the execution turn is `queued`/`generating` returns `409 turn_in_progress` per precedence; approving an already-approved plan after the execution turn finishes returns `409 plan_not_pending`). This plan-state check keeps precedence over the fixed-cap check: a decided/non-pending plan (or non-`awaiting_plan` session) at/above the cap still returns `409 plan_not_pending`, while a valid current pending plan in `awaiting_plan` at/above the cap returns `409 session_token_limit_reached`.
  - `409 turn_in_progress` — session currently has a `queued`/`generating` turn
  - `409 publish_in_progress` — session is `publishing`
  - `409 session_deleting` — session is in a deletion status
  - `409 session_token_limit_reached` — the session's recorded cumulative token usage is at/above the fixed 100,000,000 cap; body `{"error":{"code":"session_token_limit_reached","message":"This session has reached its 100M token limit. Start a new session to continue."}}` with `Cache-Control: no-store`; checked after the plan/status checks above and before any side effect, so the plan remains `pending` and the session remains `awaiting_plan`
  - `500 internal_error`
- Acceptance example:
  - Session `awaiting_plan` with pending plan `P` → `POST /api/sessions/{id}/plans/{P}/approve` → `202` Session `generating`/`queued`; WS `plan` approved → `user_message` "Approve plan: ..." → `session` → `status` → initial `progress`; execution turn runs and ends `idle`; `GET /turns` shows planning turn with approved plan + execution turn with progress/activity. An immediate second approve while the execution turn is `queued`/`generating` returns `409 turn_in_progress` per precedence; after the execution turn finishes, approving the already-approved plan returns `409 plan_not_pending`; with a valid pending plan at/above the 100M cap the approval returns `409 session_token_limit_reached` and leaves the plan `pending`/session `awaiting_plan`.

### POST /api/sessions/{id}/publish

- Purpose: manually build the session's `app/` site and publish it to its public URL.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: no body.
- Preconditions: session exists; session status must be `idle` or `failed`; no other session's publish build is running (global publish limit 1). Sessions in `awaiting_plan` reject publish with `409 plan_pending`; sessions in `deleting`, `delete_ready`, or `delete_failed` reject publish with `409 session_deleting`.
- Behavior: sets session `status` to `publishing`, clears `last_error`, returns `202` immediately, and runs the build asynchronously: before running the build, for **every** publish (including when the session has 0 `ready` media assets), the backend snapshots all current `ready` session assets into `"staging"` `published_snapshot` bindings under `/m/<public_token>/<variant>.<ext>` (0 staged bindings when none; see Published Media Delivery & Isolation Contract) and supplies the published-mode `aetherAssets.json` manifest (`{"version":1,"mode":"published","assets":{}}` when none) to the build, guaranteeing restoration of the workspace's `mode: "draft"` manifest on build success, failure, cancellation, and startup reconciliation (`PublishCoordinator.reconcile_on_startup`) without exposing draft assets or altering any previous active published snapshot until swap. Then the backend API calls the internal worker to run `pnpm install --frozen-lockfile && pnpm build` as the session uid in `workspaces/<id>/app/` with a bounded timeout (e.g. 300s; logs under `workspaces/<id>/logs/`). On success the worker copies `dist/` into `staging/<id>/` (never including `.aether-previews/`); the backend API verifies `index.html`, normalizes share/SEO metadata and assets in the staged snapshot per Published share metadata and assets, atomically replaces `published/<id>/` with the staging snapshot (previous snapshot and its active published media remain readable until the swap), atomically activates the new version's `"staging"` → `"active"` `published_snapshot` bindings while flipping any previous version's `"active"` `published_snapshot` bindings → `"revoked"` (including when the new publish has 0 assets, then cleaning up superseded `public/m/<old_token>/...` objects asynchronously), writes `publish.json` (including `version`), updates the session (`published_url`, `published_at`, `status: "idle"`, `last_error: null`), and broadcasts frames per the WebSocket section. Publishing never copies the platform storage folder (`data/session-storage/<id>/`) or `.aether-previews/` into `published/` and never clears or modifies website data; storage persists across rebuilds/publishes. On failure, cancellation, or startup crash reconciliation, only `"staging"` `published_snapshot` bindings and their staged `public/m/...` objects are revoked/cleaned up, and the previous `published/<id>/`, previous `"active"` published media snapshot, and `publish.json` remain untouched; session `status` becomes `failed` with a build error summary in `last_error`.
- Success response:
  - Status: `202`
  - Body: updated Session object (with `status: "publishing"`).
- Error responses:
  - `404 session_not_found`
  - `409 turn_in_progress` — session status is `queued` or `generating`.
  - `409 publish_in_progress` — session status is already `publishing`.
  - `409 publish_busy` — another session's publish build is currently running (retry after it finishes).
  - `409 plan_pending` — session status is `awaiting_plan` (approve or revise the plan first).
  - `409 session_deleting` — session status is `deleting`, `delete_ready`, or `delete_failed`.
  - `500 internal_error`.
- Acceptance example:
  - After a completed turn, `POST /api/sessions/{id}/publish` → `202` with `status: "publishing"`.
  - Poll `GET /api/sessions/{id}` → eventually `status: "idle"`, `published_url: "https://atoms.treezh.com/p/<id>/"`, `published_at` set.
  - `GET https://atoms.treezh.com/p/<id>/` returns the built Vite + React site.

### POST /api/sessions/{id}/delete

- Purpose: start (or retry) the staged deletion cleanup for a session: take its website offline, clean related files, and remove publication configuration/metadata. The session row and messages remain until the final `DELETE /api/sessions/{id}` confirmation.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: no body.
- Preconditions: session exists; `status` must be `idle`, `failed`, `awaiting_plan`, or `delete_failed`.
- Behavior: if the session was `awaiting_plan` with a pending plan, marks that plan `superseded` (`decided_at` set), persists it, and broadcasts a `plan` superseded frame before the deletion start frames. Then sets `status` to `deleting`, clears `last_error`, bumps `updated_at`, returns `202` immediately with the updated Session, and runs the cleanup steps asynchronously in this fixed order (missing paths/files count as success, making every step idempotent):
  1. `take_site_offline` (label `"Take website offline"`): remove `data/published/<id>/` and any published-site alias mappings for the session's custom route names so both `https://aether.treezh.com/p/<id>/` and every `/p/<route-name>/` alias return `404` (no-op if never published), and revoke all public published media access (`public/m/<public_token>/...` objects/files across all non-revoked `"active"` and `"staging"` `published_snapshot` bindings for the session in the primary and any dual-read legacy `BlobStore` backend, plus CDN cache purge when configured) so published media URLs also return `404`. The site and its published media must be offline before files are removed. This step does not change DB publication fields: the Session still carries its previous `published_url`/`published_at` during `deleting` and if a later step fails (`delete_failed`).
  2. `clean_files` (label `"Clean session files"`): cancel/suppress any in-flight media processing jobs for the session (ensuring late-finishing jobs cannot commit blobs, write workspace files, or broadcast `asset_updated` after deletion begins), remove `data/workspaces/<id>/` (including `app/`, `.dsh-home/`, `.aether-previews/`, `requirements.md`, `publish.json`, `logs/`), the platform website data folder `data/session-storage/<id>/` (all `.jsonl` files), the session's media upload temp tree `data/media-uploads/<id>/` (all `<upload_id>/` part directories, path-safely without relying solely on DB rows), `data/staging/<id>/`, publish backups `data/staging/.publish-backups/<id>.json` and temp siblings `data/staging/.publish-backups/.<id>.json.tmp-*`, and stale published-swap siblings `data/published/.<id>.old-*`, and release all session media `asset_bindings` (`session_draft` and `published_snapshot`) so unreferenced `media_blobs` can be reclaimed idempotently. No session files may remain after this step.
  3. `remove_config` (label `"Remove publication config"`): DB metadata only — set `published_url` and `published_at` to `null` and `last_error` to `null`; no separate publish-records table exists and files/backups are already handled in step 2. The session row, its messages, turns, plans, and progress/activity history are retained for the final confirmation and removed by the final `DELETE`.
  Broadcast `delete_progress` on start, on each step transition, and on completion/failure, plus `session` and `status` frames on status transitions (see WebSocket section). On all steps done: session `status` becomes `delete_ready`, `published_url`/`published_at`/`last_error` are `null`, `updated_at` bumped; the public URL was already taken offline in step 1 and keeps returning `404`.
- Failure: if a step fails, stop the remaining steps (they stay `pending`), mark the failing step `error` with a short message in `delete_progress` (with `current_step` = failing step id), set session `status` to `delete_failed` with a short `last_error`, bump `updated_at`, and broadcast `delete_progress` + `session` + `status`. Publication DB fields keep their previous values on failure before step 3. A subsequent `POST /api/sessions/{id}/delete` retries cleanup from the first step (all steps idempotent; `delete_progress` resets steps to pending then first active).
- Success response:
  - Status: `202`
  - Body: updated Session object (`status: "deleting"`).
- Error responses:
  - `404 session_not_found`
  - `409 turn_in_progress` — session status is `queued` or `generating`.
  - `409 publish_in_progress` — session status is `publishing`.
  - `409 delete_in_progress` — session status is already `deleting`.
  - `409 cleanup_already_complete` — session status is already `delete_ready`; use `DELETE /api/sessions/{id}` to finalize.
  - `500 internal_error`.
- Acceptance example:
  - `POST /api/sessions/{id}/delete` on an `idle` published session → `202` `status: "deleting"`; WS `delete_progress` steps progress to all `done`; `GET https://atoms.treezh.com/p/<id>/` → `404`; session `GET` → `status: "delete_ready"`, `published_url: null`, `published_at: null`.

### DELETE /api/sessions/{id}

- Purpose: final cleanup confirmation — permanently delete the session record and its messages after the staged cleanup completed. This is the only action wired to the "Final cleanup / Delete session" button.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: no body.
- Preconditions: session exists; `status` must be `delete_ready`.
- Behavior: before committing, remove any residual session files best-effort as an idempotent safety check (same artifact paths as cleanup steps; missing = success); if residual file removal fails, return `500 internal_error` and keep the session `delete_ready` (do not delete the DB row). Then delete the session row together with its messages, turns, plans, progress/activity history rows, token-usage rows, custom route-name records, notification settings, and session media asset bindings/uploads (and any unreferenced session-only media asset/variant rows, scheduling blob GC for zero-refcount `media_blobs`) in one transaction (DB cascade/FKs; pending/decided plan rows included), freeing the custom route names for other sessions. Broadcast `{"type":"session_deleted","session_id":"<id>"}` once to all clients connected to that session and wait for the frame to be flushed/enqueued to every connection before closing that session's WebSockets (the frame must not be lost to the close race); then clean up that session's hub connections. Subsequent `GET /api/sessions/{id}`, `GET /api/sessions/{id}/messages`, and `GET /api/sessions/{id}/turns` return `404 session_not_found`, the session is absent from `GET /api/sessions`, and `/p/<id>/` remains `404`.
- Success response:
  - Status: `204` (no body).
- Error responses:
  - `404 session_not_found`
  - `409 delete_in_progress` — staged cleanup is still running (`status: deleting`).
  - `409 cleanup_required` — staged cleanup has not completed (status is anything other than `delete_ready`/`deleting`, e.g. `idle`, `failed`, `generating`, `delete_failed`).
  - `500 internal_error`.
- Acceptance example:
  - `DELETE /api/sessions/{id}` while `delete_ready` → `204`; `GET /api/sessions/{id}` → `404`; session gone from `GET /api/sessions`.

### GET /api/usage/sessions

- Purpose: token-usage monitoring for every existing session, broken down by API provider.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: no body/query params.
- Behavior: returns every session row that still exists (including `deleting`/`delete_ready`/`delete_failed` rows until final deletion) with zero counts when it has no recorded usage, plus the ordered list of configured provider ids (`providers`, currently `["deepseek"]`) and the fixed read-only per-session token cap as top-level integer `session_token_limit` (`100000000`, always present; see Fixed per-session token limit). Session ordering matches `GET /api/sessions` (`updated_at` descending). Response `Cache-Control: no-store`.
- Success response:
  - Status: `200`
  - Body:
    ```json
    {
      "providers": ["deepseek"],
      "session_token_limit": 100000000,
      "sessions": [
        {
          "session_id": "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f",
          "input_tokens": 1000,
          "output_tokens": 250,
          "cached_input_tokens": 400,
          "total_tokens": 1250,
          "request_count": 3,
          "last_used_at": "2026-12-20T08:00:00Z",
          "by_provider": [{"provider": "deepseek", "input_tokens": 1000, "output_tokens": 250, "cached_input_tokens": 400, "total_tokens": 1250, "request_count": 3, "last_used_at": "2026-12-20T08:00:00Z"}]
        }
      ]
    }
    ```
- Error responses: `401 not_authenticated`, `500 internal_error`.
- Acceptance example: after a session runs turns that call the model gateway with provider-reported usage, `GET /api/usage/sessions` shows that session's input/output/cached/total tokens and `request_count` under `provider: "deepseek"`; a new session with no turns appears with zero counts and `by_provider: []`; deleting a session removes it from the list and its usage rows; every response (including empty or multi-provider) includes top-level `"session_token_limit": 100000000` as an integer, and no endpoint accepts changing it.

### GET /api/sessions/{id}/config

- Purpose: read a session's published-site route configuration for the admin config page.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: no body.
- Behavior: returns the Session route configuration object defined in Data objects, including the default route and at most 1 custom alias. Works for existing sessions in any status (including deletion statuses, where aliases may already be offline); `404 session_not_found` for unknown ids. `Cache-Control: no-store`.
- Success response:
  - Status: `200`
  - Body: route configuration object (see Session route configuration).
- Error responses: `401 not_authenticated`, `404 session_not_found`, `500 internal_error`.
- Acceptance example: a newly created session returns `route_names: []`, `default_route_name: "<session-id>"`, `default_url: "<public-origin>/p/<session-id>/"`, and `routes` containing only the default route; after a successful `PUT` with `{"route_names":["my-shop"]}`, `GET` returns `route_names: ["my-shop"]` and both the custom and default entries in `routes`.

### PUT /api/sessions/{id}/config

- Purpose: replace a session's custom published-site route names (add, rename, or remove aliases).
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: JSON object `{"route_names": ["<string>"]}` (JSON content type; `route_names` required array of 0 or 1 strings (max 1); extra fields ignored; malformed JSON/non-object/missing/non-array/non-string items/array length >1 → `400 invalid_request`). Validation/error precedence: (1) session exists → else `404 session_not_found`; (2) session status `deleting`/`delete_ready`/`delete_failed` → `409 session_deleting`; (3) parse/normalize/validate route_names (array length 0 or 1; more than 1 items including repeated names rejected before per-item/duplicate/conflict checks; each name trimmed, ASCII-lowercased, pattern/UUID-format validated; any failure → `400 invalid_request`); (4) normalized name used by another session → `409 route_name_conflict` (with max 1, duplicate names within one request necessarily mean more than 1 item and are rejected in step 3 with `400 invalid_request`); (5) unexpected → `500 internal_error`.
- Behavior: atomically replaces the session's custom alias slot with the normalized 0-or-1 name list in submitted order (single name preserved; empty list clears the custom alias). No partial update on any error (including more than 1 submitted name, which never mutates DB rows or alias filesystem mappings and preserves any existing alias). Names are validated against existing sessions and persisted under a global unique constraint so concurrent claims are race-safe (exactly one succeeds; conflicting transaction returns `409 route_name_conflict` without changing prior state). On success, the new alias immediately resolves to the session's current published snapshot (`/p/<name>/`) when published/online, and a removed alias stops resolving (`404`); the default `/p/<session-id>/` URL is unchanged. Saving unchanged values is idempotent and returns `200`. Does not change session `status`, `published_url`, `published_at`, or `updated_at` (config reads do not alter session ordering). The response is the same route configuration object as `GET`.
- Success response:
  - Status: `200`
  - Body: route configuration object.
- Error responses:
  - `400 invalid_request` (malformed body, more than 1 route name, or invalid route name; exact field-level reason in `message`)
  - `401 not_authenticated`
  - `404 session_not_found`
  - `409 session_deleting`
  - `409 route_name_conflict` — `{"error":{"code":"route_name_conflict","message":"Route name is already in use."}}`
  - `500 internal_error`
- Acceptance example: `PUT {"route_names":["My-Shop"]}` → `200` with normalized `["my-shop"]`; `/p/my-shop/` serves the published site and `/p/<session-id>/` still works. `PUT {"route_names":["my-shop","landing"]}` or `PUT {"route_names":["my-shop","MY-SHOP"]}` → `400 invalid_request` (over max 1 name; no mutation, prior `["my-shop"]` preserved). A second session's `PUT {"route_names":["my-shop"]}` → `409 route_name_conflict` and its previous config is unchanged. `PUT {"route_names":["Bad_Name"]}` → `400 invalid_request`. `PUT {"route_names":[]}` → `200` clears the custom alias and `/p/my-shop/` returns `404`.

### GET /api/sessions/{id}/share

- Purpose: read the session's share kit (site title/description/share-card image/favicon and shareable URLs including custom route aliases) for the console and admin share UI.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: no body/query.
- Behavior: returns the Site share kit object. Unknown session → `404 session_not_found`. Works in any session status: never-published, offline, or deletion statuses return `200` with `published: false`, `urls: []`, `title` = session title, and `description`/`image_url`/`favicon_url`/`published_at` = `null`. When published and online, extracts normalized metadata from the published snapshot and returns the current custom alias (0 or 1, if configured) followed by the default route. Never returns unpublished/offline aliases. `Cache-Control: no-store`.
- Success response:
  - Status: `200`
  - Body: Site share kit object.
- Error responses:
  - `401 not_authenticated`; `404 session_not_found`; `500 internal_error`.
- Acceptance example:
  - For a published session with custom alias `petal-pine`: `200` with `published: true`, `title: "Petal & Pine"`, absolute `image_url`/`favicon_url`, and `urls` = `[{name:"petal-pine", url:".../p/petal-pine/", is_default:false}, {name:"<session-id>", url:".../p/<session-id>/", is_default:true}]`. Before publish: `200` with `published: false`, `urls: []`.

### GET /api/sessions/{id}/share/qr

- Purpose: generate a QR code image for one of the session's current shareable published URLs.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: query parameters:
  - `route` optional: a route name exactly as listed in the share kit `urls[].name` (a custom alias, or the session UUID for the default route); omitted/empty selects the default route (the session UUID). Trim surrounding whitespace before matching; unknown/unavailable route → `409 share_unavailable`.
  - `format` optional: `png` (default) or `svg`; any other value → `400 invalid_request`.
  - `size` optional: integer 128–1024 (default `512`), the square pixel dimension for PNG or intrinsic `width`/`height` for SVG; non-integer/out-of-range → `400 invalid_request`.
- Behavior: session exists (`404 session_not_found`); session must be published and online and the selected route must be currently shareable, else `409 share_unavailable` with message `The published site or selected route is not available.`. Encodes the exact absolute selected share URL (with trailing slash) as a QR code (error correction level M, 4-module quiet zone, black foreground on white background); PNG output is exactly `size`×`size` pixels; SVG is a standalone `image/svg+xml` document with intrinsic `size`×`size`; pure synchronous generation (no network/service call). Response `Content-Type: image/png` or `image/svg+xml`, `Cache-Control: no-store`, `Content-Disposition: inline; filename="qr-<name>.<ext>"` where `<name>` is the selected route name (default = session UUID). The image contains only the selected URL; other sessions' data is never included.
- Success response:
  - Status: `200`
  - Body: PNG or SVG image bytes.
- Error responses:
  - `400 invalid_request` — invalid `format`/`size`
  - `401 not_authenticated`
  - `404 session_not_found`
  - `409 share_unavailable` — session not published/offline/deleting, or route not currently shareable
  - `500 internal_error`
- Acceptance example:
  - Published session with alias `petal-pine`: `GET /api/sessions/<id>/share/qr?route=petal-pine&format=png&size=512` → `200 image/png` 512×512 QR that decodes to `https://aether.treezh.com/p/petal-pine/`; `format=svg` → SVG QR for the same URL; `route=missing` → `409 share_unavailable`; before publish → `409 share_unavailable`; `format=jpg` → `400 invalid_request`.

### GET /api/sessions/{id}/notifications

- Purpose: read per-session new-submission notification configuration and channel availability for the console Data tab.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: no body/query.
- Behavior: returns the Notification settings object; a session with no saved settings returns empty/disabled defaults and computed `available` flags. Works in any session status including deletion statuses (saved config remains until final delete). `Cache-Control: no-store`.
- Success response:
  - Status: `200`
  - Body: Notification settings object.
- Error responses:
  - `401 not_authenticated`; `404 session_not_found`; `500 internal_error`.
- Acceptance example:
  - Fresh session → `200` `{"session_id":"<id>","webhooks":[],"email":{"enabled":false,"recipients":[]},"available":{"webhook":true,"email":false}}` (availability depends on deployment config).

### PUT /api/sessions/{id}/notifications

- Purpose: replace a session's new-submission notification configuration.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: JSON object containing both required fields `webhooks` and `email` (same shapes and validation rules as Notification settings; extra fields are ignored, not validated, and not persisted):
  ```json
  {
    "webhooks": [{"url": "https://hooks.example.com/aether-submissions", "enabled": true}],
    "email": {"enabled": false, "recipients": ["owner@example.com"]}
  }
  ```
  Malformed JSON/non-object/missing field/wrong type/over limits/invalid URL/email/duplicate/`enabled:true` with empty list → `400 invalid_request`. Raw JSON cleanliness rules (duplicate keys, non-finite numbers, unpaired surrogates anywhere in the body, including ignored extra fields) still apply.
- Workflow/error precedence: (1) session exists else `404 session_not_found`; (2) session status `deleting`/`delete_ready`/`delete_failed` → `409 session_deleting`; (3) parse/normalize/validate body → `400 invalid_request`; (4) an enabled email channel that is unavailable per `available` → `409 notification_channel_unavailable` with message `Email notifications are not configured on this deployment.`; (5) unexpected → `500 internal_error`.
- Behavior: atomically replaces the session's full notification settings in PostgreSQL (no partial update on any error); idempotent; does not change session `status`, `published_url`, `published_at`, or `updated_at`; persistence survives restarts. New settings apply to subsequent successful public submissions; disabling/removing a channel stops future deliveries (an in-flight attempt may finish). Final session `DELETE` removes the settings; staged deletion keeps them readable via GET but public POST returns 404 so no notifications are sent during deletion statuses. Response includes computed `available` flags. `Cache-Control: no-store`.
- Success response:
  - Status: `200`
  - Body: Notification settings object (with computed `available`).
- Error responses:
  - `400 invalid_request`
  - `401 not_authenticated`
  - `404 session_not_found`
  - `409 session_deleting`
  - `409 notification_channel_unavailable`
  - `500 internal_error`
- Acceptance example: `PUT` with a valid HTTPS webhook → `200` and `GET /notifications` returns it; `PUT` with `http://` webhook → `400 invalid_request`; with email enabled while `available.email` is false → `409 notification_channel_unavailable` and previous settings unchanged; on a `delete_ready` session → `409 session_deleting`.

### GET /api/sessions/{id}/data/stats

- Purpose: compact submission statistics for the console Data tab.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: no body/query.
- Behavior: scans the session's storage files within the existing 5 MiB per-session read budget; counts only valid parsed records (malformed/torn lines skipped); all `.jsonl` collections returned sorted by name. `last_24h`: count of records with `submitted_at >= now - 24 hours`; `last_7d`: count with `submitted_at >= now - 7 days` (server UTC current time; inclusive lower bound). Per-collection `record_count` = valid records, `size_bytes` = file size, `last_submitted_at` = newest valid `submitted_at` or `null`. Totals sum all collections; top-level `last_submitted_at` = newest valid record across all collections or `null`. Missing/empty storage (including deletion statuses) returns `200` with zeros/empty collections/`null`. Unknown/after final DELETE → `404 session_not_found`. `Cache-Control: no-store`; never logs PII.
- Success response:
  - Status: `200`
  - Body:
    ```json
    {
      "session_id": "8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f",
      "total_records": 12,
      "total_last_24h": 3,
      "total_last_7d": 10,
      "last_submitted_at": "2026-12-20T11:59:00Z",
      "collections": [
        {"name": "contact", "record_count": 5, "size_bytes": 1024, "last_submitted_at": "2026-12-19T09:00:00Z", "last_24h": 0, "last_7d": 4},
        {"name": "submissions", "record_count": 7, "size_bytes": 2048, "last_submitted_at": "2026-12-20T11:59:00Z", "last_24h": 3, "last_7d": 6}
      ]
    }
    ```
- Error responses:
  - `401 not_authenticated`; `404 session_not_found`; `500 internal_error`.
- Acceptance example: two submissions in `submissions` (one now, one 3 days old) → `total_records: 2`, `total_last_24h: 1`, `total_last_7d: 2`, `last_submitted_at` = newest, collection entry with count/size/timestamps; after final DELETE → `404 session_not_found`.

### GET /api/sessions/{id}/data/export.csv

- Purpose: download stored website form submissions as a CSV file for the console Data tab.
- Auth: requires valid `atoms_session` cookie (see Authentication).
- Request: query parameter `collection` optional (same slug rules as `GET /api/sessions/{id}/data`; invalid → `400 invalid_request`); omitted exports all collections. No `limit`/`offset`; exports all valid records within the existing 5 MiB per-session read budget (malformed/torn lines are skipped and never exported).
- Behavior:
  - Records are ordered oldest-first by `submitted_at` ascending (ties: collection name ascending, then physical line number ascending).
  - CSV columns: `collection`, `id`, `submitted_at`, followed by the union of top-level keys present in the exported records' `data` objects in first-seen order scanning records in export order. A data key equal to `collection`, `id`, or `submitted_at` is named `data_<key>`; if a resulting column name duplicates an earlier column (for example an existing `data_collection` key), append `_2`, `_3`, ... until unique (deterministic).
  - Row values: `collection` = collection slug; `id` = record UUID; `submitted_at` = ISO UTC; each data column = the record's value for that key: strings verbatim, numbers/booleans as JSON text (`true`/`false`/JSON number), `null`/missing as empty string, objects/arrays as compact JSON text.
  - Formatting: UTF-8 with BOM (`EF BB BF`); RFC 4180 quoting (quote fields containing comma, double quote, CR, or LF; escape `"` as `""`); CRLF line endings with a final CRLF. Spreadsheet formula-injection protection: any cell (header or data) whose serialized string value begins with `=`, `+`, `-`, `@`, tab, or CR is prefixed with a single quote `'` before CSV quoting.
  - Missing/empty storage (including deletion statuses) returns `200` with BOM + `collection,id,submitted_at\r\n`. Unknown session/after final DELETE → `404 session_not_found`.
  - Response headers: `Content-Type: text/csv; charset=utf-8`; `Content-Disposition: attachment; filename="aether-<first-8-hex-of-session-id>-<collection-or-all>.csv"` (ASCII-safe; `collection` is the validated slug or `all`); `Cache-Control: no-store`; `X-Content-Type-Options: nosniff`. Never logs record values/PII.
- Success response:
  - Status: `200`
  - Body: CSV file bytes/stream.
- Error responses:
  - `400 invalid_request`; `401 not_authenticated`; `404 session_not_found`; `500 internal_error`.
- Acceptance example: session has `submissions` records `{"name":"Ada","email":"ada@example.com"}` and `{"name":"Liu, "Mei"","note":"=SUM(A1)"}` → CSV starts with UTF-8 BOM, header `collection,id,submitted_at,name,email,note` (plus columns from other collections when exporting all), oldest record first, `"Liu, ""Mei"""` quoted/doubled per RFC 4180, `=SUM(A1)` neutralized to `'=SUM(A1)`, `?collection=submissions` filters to that collection; `?collection=Bad` → `400 invalid_request`; after final DELETE → `404 session_not_found`.

### GET /api/sessions/{id}/assets

- Purpose: list active custom media assets bound to the session together with the session's current media quota summary.
- Auth: requires valid `atoms_session` cookie (`401 not_authenticated`).
- Request: path parameter `id` (session UUID); optional query parameters:
  - `kind`: `"image"` | `"video"` (any other value → `400 invalid_request`).
  - `status`: `"uploading"` | `"processing"` | `"ready"` | `"failed"` (any other value → `400 invalid_request`).
- Behavior: returns all active (`session_draft`, non-deleted) assets matching the optional filters ordered by `created_at` descending (deterministic tie-break by `id` descending), plus `quota` (`MediaQuota`, always computed across all active assets of the session regardless of `kind`/`status` filters). Works for any retained session status (including deletion statuses until final `DELETE`; after final `DELETE` returns `404 session_not_found`). Expired uncompleted uploads are excluded/pruned from active results and quota.
- Error precedence: (1) auth → `401 not_authenticated`; (2) invalid UUID or missing session → `404 session_not_found`; (3) invalid `kind`/`status` query parameter → `400 invalid_request`; (4) unexpected → `500 internal_error`.
- Success response:
  - Status: `200`
  - Headers: `Cache-Control: no-store`; `X-Content-Type-Options: nosniff`.
  - Body:
    ```json
    {
      "assets": [<MediaAsset>, ...],
      "quota": {
        "used_bytes": 12582912,
        "limit_bytes": 314572800,
        "asset_count": 4,
        "max_assets": 100
      }
    }
    ```
- Error responses: `400 invalid_request`, `401 not_authenticated`, `404 session_not_found`, `500 internal_error`.
- Acceptance example: fresh session → `200 {"assets":[],"quota":{"used_bytes":0,"limit_bytes":314572800,"asset_count":0,"max_assets":100}}`; `?kind=audio` → `400 invalid_request`; unknown session → `404 session_not_found`.

### POST /api/sessions/{id}/assets/uploads

- Purpose: initialize a chunked binary upload for a new image or MP4 video asset in the session, reserving per-session quota atomically.
- Auth: requires valid `atoms_session` cookie (`401 not_authenticated`).
- Request: path parameter `id` (session UUID); `Content-Type: application/json` (charset param allowed); strict JSON object body (extra fields ignored; duplicate keys, `NaN`/`Infinity`, and unpaired UTF-16 surrogates rejected with `400 invalid_request`):
  ```json
  {
    "filename": "hero-coffee.jpg",
    "size_bytes": 1420512,
    "declared_mime": "image/jpeg",
    "display_name": "Hero Coffee Pour",
    "alt_text": "Barista pouring latte art into a ceramic cup",
    "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
  }
  ```
  - `filename` (required string): original client filename; server extracts sanitized basename (strips path separators, null bytes, and ASCII control chars); must be 1–255 Unicode code points and not `.` or `..`.
  - `size_bytes` (required integer): positive integer (`>= 1`).
  - `declared_mime` (required string): trimmed, ASCII-lowercased MIME type (`<type>/<subtype>`, no parameters). Must be in the MVP allowlist: `image/jpeg`, `image/png`, `image/webp`, `image/gif`, or `video/mp4`. **SVG (`image/svg+xml`) and all other MIME types are rejected with `415 unsupported_media_type`.**
  - `display_name` (optional string or null): trimmed plain text, 1–200 Unicode code points, no ASCII control characters (`< 0x20` or `0x7F`; reject with `400 invalid_request`); if omitted/null/empty-after-trim, server derives it from the sanitized filename stem (or filename) bounded to 200 code points.
  - `alt_text` (optional string or null): trimmed plain text, ≤500 Unicode code points, no ASCII control characters (`< 0x20` or `0x7F`; reject with `400 invalid_request`; empty after trim → `null`).
  - `sha256` (optional string or null): optional lowercase 64-hex SHA-256 (`^[0-9a-f]{64}$`); if provided, verified when finalizing the upload.
- Error precedence (deterministic check order):
  1. Auth middleware → `401 not_authenticated`
  2. Invalid session UUID or missing session → `404 session_not_found`
  3. Rate limit (`30/min` per `(client IP, session)`) → `429 rate_limited` (with `Retry-After`) or `503 service_unavailable` (Redis unavailable)
  4. Session status `deleting`, `delete_ready`, or `delete_failed` → `409 session_deleting`
  5. Content-Type, strict JSON parsing, or field syntax/type/bounds errors (`filename`, `size_bytes >= 1`, malformed `declared_mime`, `display_name`, `alt_text`, `sha256`) → `400 invalid_request`
  6. `declared_mime` not in MVP allowlist (including `image/svg+xml`) → `415 unsupported_media_type`
  7. Per-file size cap (`size_bytes > 15728640` for images; `size_bytes > 104857600` for MP4 videos) → `413 payload_too_large`
  8. Host disk free space below 20% watermark (`statvfs`) → `507 insufficient_storage`
  9. Atomic per-session quota check under session lock (`asset_count + 1 > 100` or `used_bytes + size_bytes > 314572800`, after pruning expired uploads) → `409 asset_quota_exceeded`
  10. Unexpected error → `500 internal_error`
- Behavior: allowed in any non-deletion session status (`idle`, `failed`, `awaiting_plan`, `queued`, `generating`, `publishing`). Atomically creates the `media_assets` row (`status: "uploading"`), `asset_bindings` (`scope: "session_draft"`, `status: "active"`), and `media_uploads` row (`status: "open"`, `expires_at = now + 3600s`, `part_size_bytes = 4194304`, `max_parts = min(64, max(1, ceil(size_bytes / part_size_bytes)))`), broadcasts WS `asset_updated`, and returns `201` with `MediaUploadInit`.
- Success response:
  - Status: `201`
  - Headers: `Cache-Control: no-store`; `X-Content-Type-Options: nosniff`.
  - Body: `MediaUploadInit`.
- Error responses: `400 invalid_request`, `401 not_authenticated`, `404 session_not_found`, `409 session_deleting`, `409 asset_quota_exceeded`, `413 payload_too_large`, `415 unsupported_media_type`, `429 rate_limited`, `500 internal_error`, `503 service_unavailable`, `507 insufficient_storage`.
- Acceptance example: `POST` with `{"filename":"hero.png","size_bytes":204800,"declared_mime":"image/png"}` → `201` `{upload_id, asset_id, part_size_bytes: 4194304, max_parts: 1, expires_at}`; `declared_mime: "image/svg+xml"` → `415 unsupported_media_type`; `size_bytes: 20000000` for `image/jpeg` → `413 payload_too_large`; below 20% free host disk → `507 insufficient_storage`.

### PUT /api/sessions/{id}/assets/uploads/{upload_id}/parts/{part_no}

- Purpose: stream one binary chunk of an open upload directly to temporary disk storage, bypassing the 1 MiB in-memory `BodySizeLimitMiddleware` buffer.
- Auth: requires valid `atoms_session` cookie (`401 not_authenticated`, enforced by outermost `AuthMiddleware` before any body bytes are read).
- Request:
  - Path parameters: `id` (session UUID), `upload_id` (upload UUID), `part_no` (1-based integer `1 .. max_parts`).
  - Headers: `Content-Type: application/octet-stream` (required); optional `Content-Length`; optional `X-Part-Sha256` (lowercase 64-hex digest verified against the received part bytes).
  - Body: raw binary stream (`1 .. 8388608` bytes = max **8 MiB** per part).
- Error precedence:
  1. Auth middleware → `401 not_authenticated`
  2. Invalid session UUID or missing session → `404 session_not_found`
  3. Rate limit (`120/min` per `(client IP, session)`) → `429 rate_limited` / `503 service_unavailable`
  4. Session status `deleting`/`delete_ready`/`delete_failed` → `409 session_deleting`
  5. Invalid `upload_id` or missing/expired/completed/aborted upload for this session → `404 upload_not_found`
  6. Non-integer or out-of-range `part_no` (`< 1` or `> max_parts`), missing/wrong `Content-Type` (must be `application/octet-stream`), invalid `Content-Length` syntax or `Content-Length == 0`, or invalid `X-Part-Sha256` format → `400 invalid_request`
  7. Header size checks (before disk I/O or streaming): `Content-Length > 8388608` or `sum(other_parts.size_bytes) + Content-Length > declared_size_bytes` → `413 payload_too_large` (excluding any existing stored size of this same `part_no` being replaced so idempotent retries succeed even after cumulative uploaded bytes equal `declared_size_bytes`)
  8. Host disk free space below 20% watermark (`statvfs`) → `507 insufficient_storage` (checked before opening the temp file or streaming body bytes)
  9. Streaming body checks: streamed bytes `> 8388608` or `sum(other_parts.size_bytes) + streamed_bytes > declared_size_bytes` → `413 payload_too_large` (abort stream and unlink partial temp file immediately); `0` streamed bytes → `400 invalid_request`; server-computed part SHA-256 differs from optional `X-Part-Sha256` → `400 invalid_request` (temp file discarded)
  10. Unexpected error → `500 internal_error`
- Behavior: streams ASGI chunks incrementally (e.g. 64 KiB chunks) to a backend-owned temp file under `data/media-uploads/<session_id>/<upload_id>/` (mode `0600`, `O_NOFOLLOW`), computes SHA-256 on the fly, and atomically records `(part_no, size_bytes, sha256)` on the upload row. Re-uploading an existing `part_no` on an open upload is idempotent and atomically replaces that part; the cumulative size bound is always `sum(other_parts.size_bytes) + this_part_bytes <= declared_size_bytes`.
- Success response:
  - Status: `200`
  - Headers: `Cache-Control: no-store`; `X-Content-Type-Options: nosniff`.
  - Body: `MediaUploadPartResult` (`{"part_no": 1, "size_bytes": 4194304, "sha256": "..."}`).
- Error responses: `400 invalid_request`, `401 not_authenticated`, `404 session_not_found`, `404 upload_not_found`, `409 session_deleting`, `413 payload_too_large`, `429 rate_limited`, `500 internal_error`, `503 service_unavailable`, `507 insufficient_storage`.
- Acceptance example: streaming a 4 MiB part with `Content-Type: application/octet-stream` → `200 {part_no: 1, size_bytes: 4194304, sha256: "..."}`; streaming 9 MiB → `413 payload_too_large` without buffering the payload in RAM; unauthenticated `PUT` → `401 not_authenticated` before body read.

### POST /api/sessions/{id}/assets/uploads/{upload_id}/complete

- Purpose: finalize a chunked upload, verify part completeness/size/checksums and media safety, and trigger bounded media processing (`processing` → `ready` or `failed`).
- Auth: requires valid `atoms_session` cookie (`401 not_authenticated`).
- Request: path parameters `id` (session UUID), `upload_id` (upload UUID); optional JSON object body (empty body or `{}` allowed; when a non-empty body is present, `Content-Type: application/json` with optional `charset` parameter is required, strict JSON rules apply, and extra fields are ignored):
  ```json
  {
    "parts": [
      {"part_no": 1, "sha256": "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"}
    ],
    "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
  }
  ```
  - `parts` (optional array or `null`; `null` accepted as omitted): when supplied as an array, lists `{part_no, sha256?}` for the exact contiguous parts `1..N`; any missing part, gap, extra part, or per-part `sha256` mismatch returns `409 upload_incomplete`. When omitted or `null`, the server validates all persisted parts for this upload form a contiguous `1..N` (`N >= 1`) sequence.
  - `sha256` (optional lowercase 64-hex string or `null`; `null` accepted as omitted): when supplied (or provided on upload init), must match the assembled file's SHA-256; mismatch returns `409 upload_incomplete`.
- Error precedence:
  1. Auth middleware → `401 not_authenticated`
  2. Invalid session UUID or missing session → `404 session_not_found`
  3. Rate limit (`30/min` per `(client IP, session)`) → `429 rate_limited` / `503 service_unavailable`
  4. Session status `deleting`/`delete_ready`/`delete_failed` → `409 session_deleting`
  5. Invalid `upload_id` or missing/expired/already-completed/aborted upload for this session → `404 upload_not_found`
  6. Missing/invalid `Content-Type` on non-empty body, malformed JSON, or invalid body field types/formats → `400 invalid_request`
  7. Missing/non-contiguous parts, `sum(part.size_bytes) != declared_size_bytes`, or part/whole `sha256` mismatch → `409 upload_incomplete`
  8. Synchronous magic-byte / container / codec mismatch (e.g., SVG/HTML disguised as `.png`, or non-H.264/AAC MP4 detected before enqueue) → `415 unsupported_media_type` (temp files cleaned, upload aborted, uncommitted asset removed so quota is freed immediately, and WS `{"type":"asset_deleted","session_id":"<id>","asset_id":"<asset_id>"}` broadcast)
  9. Synchronous decode / >40 MP image / >5 min video validation failure → `422 media_validation_failed` (temp files cleaned, upload aborted, uncommitted asset removed so quota is freed immediately, and WS `{"type":"asset_deleted","session_id":"<id>","asset_id":"<asset_id>"}` broadcast)
  10. Unexpected error → `500 internal_error`
- Behavior:
  - Assembles the verified parts in order (`1..N`) without buffering the full file in RAM, checks magic bytes, marks the upload row `completed`, and transitions the asset to `processing` (broadcasting WS `asset_updated`).
  - Bounded processing (global concurrency cap, e.g. 2 concurrent media jobs; bounded per-job timeouts) performs full decode/EXIF normalization & stripping/Option 1A canonical WebP normalization (`<= 2560 px` shared `source`/`web` blob for static images; `<= 1280 px` for multi-frame animated GIF/WebP)/variant generation (images) or `ffprobe` + lossless `ffmpeg -c copy -movflags +faststart` + poster/thumb/preview extraction (MP4), stores content-addressed private blobs in the configured `BlobStore` (deduplicating `put_private_blob` per unique variant `sha256` while incrementing `media_blobs.ref_count` once per `media_variants` row referencing it), and removes temp upload parts. Before committing `ready`/`failed` state, writing any workspace files, or broadcasting WS `asset_updated`, the background job MUST re-verify under lock that the session is not in a deletion status (`deleting`/`delete_ready`/`delete_failed`) and the asset's `session_draft` binding is still `"active"`; if cancelled/deleted concurrently, discard generated temp artifacts, release newly added blob refcounts, and emit no workspace writes or `asset_updated` frames. Otherwise, sync workspace manifest/preview immediately when no turn or publish is active (`idle`, `failed`, or `awaiting_plan`, and always synced before the next turn or publish starts), persist `ready` (with `MediaAsset.size_bytes` set to the normalized stored `source` blob size, or `failed` with sanitized `error_code`/`error_message` and `0` retained byte quota), and broadcast WS `asset_updated`.
  - **Response status:** returns **`201 Created`** with the `ready` `MediaAsset` if processing finishes synchronously within the request, OR **`202 Accepted`** with the `processing` `MediaAsset` when processing continues asynchronously. Clients MUST accept both `201` and `202` and track `processing` → `ready`/`failed` via WS `asset_updated` (with `GET /api/sessions/{id}/assets/{asset_id}` fallback).
- Success response:
  - Status: `201` (`status: "ready"`) or `202` (`status: "processing"`).
  - Headers: `Cache-Control: no-store`; `X-Content-Type-Options: nosniff`.
  - Body: `MediaAsset`.
- Error responses: `400 invalid_request`, `401 not_authenticated`, `404 session_not_found`, `404 upload_not_found`, `409 session_deleting`, `409 upload_incomplete`, `415 unsupported_media_type`, `422 media_validation_failed`, `429 rate_limited`, `500 internal_error`, `503 service_unavailable`.
- Acceptance example: after uploading all parts of a valid JPEG, `POST .../complete` → `201` (`status: "ready"`, `mime_type: "image/webp"`, variants `thumb`/`web`/`source`/`agent_preview` where `source` and `web` share the normalized `<= 2560 px` WebP blob) or `202` (`status: "processing"`, followed by WS `asset_updated` with `status: "ready"`); uploading SVG bytes renamed to `icon.png` → `415 unsupported_media_type` (or async `status: "failed"`, `error_code: "unsupported_media_type"`); calling `complete` with missing part 2 → `409 upload_incomplete`.

### DELETE /api/sessions/{id}/assets/uploads/{upload_id}

- Purpose: abort an in-progress chunked upload, delete temporary part files, remove the uncommitted `uploading` asset, and release reserved session quota.
- Auth: requires valid `atoms_session` cookie (`401 not_authenticated`).
- Request: path parameters `id` (session UUID), `upload_id` (upload UUID); no body.
- Error precedence: (1) auth → `401 not_authenticated`; (2) `404 session_not_found`; (3) `409 session_deleting`; (4) invalid `upload_id` or missing/expired/already-completed/aborted upload for this session → `404 upload_not_found`; (5) unexpected → `500 internal_error`.
- Behavior: marks the upload `aborted`, deletes `data/media-uploads/<session_id>/<upload_id>/` idempotently, removes the uncommitted `uploading` asset and its draft binding (immediately freeing `used_bytes` and `asset_count`), and broadcasts WS `{"type":"asset_deleted","session_id":"<id>","asset_id":"<asset_id>"}`.
- Success response:
  - Status: `204` (no body).
  - Headers: `Cache-Control: no-store`; `X-Content-Type-Options: nosniff`.
- Error responses: `401 not_authenticated`, `404 session_not_found`, `404 upload_not_found`, `409 session_deleting`, `500 internal_error`.
- Acceptance example: `DELETE .../uploads/{upload_id}` on an open upload → `204`, temp files removed, quota restored, and a second `DELETE` or `PUT .../parts/1` returns `404 upload_not_found`.

### GET /api/sessions/{id}/assets/{asset_id}

- Purpose: fetch a single active `MediaAsset` and its variants.
- Auth: requires valid `atoms_session` cookie (`401 not_authenticated`).
- Request: path parameters `id` (session UUID), `asset_id` (asset UUID); no body.
- Error precedence: (1) auth → `401 not_authenticated`; (2) `404 session_not_found`; (3) invalid `asset_id` or missing/soft-deleted asset in this session → `404 asset_not_found`; (4) unexpected → `500 internal_error`.
- Behavior: returns the `MediaAsset` object. Allowed in any retained session status until final `DELETE`. Assets belonging to another session return `404 asset_not_found`.
- Success response:
  - Status: `200`
  - Headers: `Cache-Control: no-store`; `X-Content-Type-Options: nosniff`.
  - Body: `MediaAsset`.
- Error responses: `401 not_authenticated`, `404 session_not_found`, `404 asset_not_found`, `500 internal_error`.
- Acceptance example: `GET /api/sessions/{id}/assets/{asset_id}` → `200` `MediaAsset`; after `DELETE /api/sessions/{id}/assets/{asset_id}` → `404 asset_not_found`.

### PATCH /api/sessions/{id}/assets/{asset_id}

- Purpose: update editable metadata (`display_name`, `alt_text`, `tags`) on an active session media asset.
- Auth: requires valid `atoms_session` cookie (`401 not_authenticated`).
- Request: path parameters `id` (session UUID), `asset_id` (asset UUID); `Content-Type: application/json` (charset param allowed); strict JSON object containing at least one of the mutable fields below (extra fields ignored; empty object `{}` or no recognized mutable field → `400 invalid_request`):
  ```json
  {
    "display_name": "Latte Pour Hero",
    "alt_text": "Close-up of barista pouring steamed milk",
    "tags": ["hero", "coffee"]
  }
  ```
  - `display_name` (optional): non-null string, trimmed, 1–200 Unicode code points, no ASCII control characters (`< 0x20` or `0x7F`; `null`, empty-after-trim, or control chars → `400 invalid_request`).
  - `alt_text` (optional): string or `null`; trimmed, ≤500 Unicode code points, no ASCII control characters (`< 0x20` or `0x7F`; control chars → `400 invalid_request`; empty-after-trim normalized to `null`).
  - `tags` (optional): array of 0–16 strings (input array length `<= 16` enforced before deduplication; use `[]` to clear; `null` → `400 invalid_request`); each item trimmed with internal whitespace collapsed to one space, 1–32 Unicode code points, no ASCII control chars, deduplicated case-insensitively preserving order.
- Error precedence: (1) auth → `401 not_authenticated`; (2) `404 session_not_found`; (3) `409 session_deleting`; (4) invalid `asset_id` or missing/soft-deleted asset in this session → `404 asset_not_found`; (5) invalid Content-Type, malformed/strict JSON error, non-object, no mutable fields provided, or invalid field values/bounds → `400 invalid_request`; (6) unexpected → `500 internal_error`.
- Behavior: allowed in any non-deletion session status. Updates only the supplied fields, bumps `updated_at` strictly after its previous value, refreshes the draft workspace manifest `app/src/lib/aetherAssets.json` (immediately when no turn or publish is active — `idle`, `failed`, or `awaiting_plan` — and always synced before the next turn or publish starts), broadcasts WS `asset_updated`, and returns `200` with the updated `MediaAsset`. Never modifies any already-published snapshot until the next publish.
- Success response:
  - Status: `200`
  - Headers: `Cache-Control: no-store`; `X-Content-Type-Options: nosniff`.
  - Body: updated `MediaAsset`.
- Error responses: `400 invalid_request`, `401 not_authenticated`, `404 session_not_found`, `404 asset_not_found`, `409 session_deleting`, `500 internal_error`.
- Acceptance example: `PATCH {"display_name":"  Main Hero  ","tags":["Hero","hero","coffee"]}` → `200` with `display_name: "Main Hero"`, `tags: ["Hero","coffee"]`, bumped `updated_at`, and WS `asset_updated`; `PATCH {"display_name":"   "}` → `400 invalid_request`.

### DELETE /api/sessions/{id}/assets/{asset_id}

- Purpose: soft-delete a media asset from the session's draft library, freeing session quota while keeping any currently published snapshot intact until the next publish.
- Auth: requires valid `atoms_session` cookie (`401 not_authenticated`).
- Request: path parameters `id` (session UUID), `asset_id` (asset UUID); no body.
- Error precedence: (1) auth → `401 not_authenticated`; (2) `404 session_not_found`; (3) `409 session_deleting`; (4) invalid `asset_id` or missing/already-deleted asset in this session → `404 asset_not_found`; (5) unexpected → `500 internal_error`.
- Behavior: allowed in any non-deletion session status. Soft-deletes the session's `session_draft` binding (aborting any open upload session and cleaning `data/media-uploads/<session_id>/<upload_id>/` temp parts if `uploading`, and cancelling/suppressing any in-flight background media processing job if `processing` so it cannot resurrect the asset, write workspace files, or broadcast `asset_updated`), removes the asset from the draft workspace manifest (`app/src/lib/aetherAssets.json`) and `.aether-previews/<asset_id>.jpg` (immediately when no turn or publish is active — `idle`, `failed`, or `awaiting_plan` — and always synced before the next turn or publish starts), and immediately frees its `used_bytes` and `asset_count` quota. Checks whether the session's currently live published snapshot still has an `"active"` `published_snapshot` binding referencing this asset (excluding `"staging"` bindings of an in-flight publish): if yes, returns `still_used_by_published: true` and keeps the published `/m/...` objects and backing `media_blobs` intact until the next publish or session deletion; if no, returns `still_used_by_published: false` and releases blob refcounts for GC (unless pinned by an in-flight `"staging"` publish binding until that publish settles). Broadcasts WS `{"type":"asset_deleted","session_id":"<id>","asset_id":"<asset_id>"}`.
- Success response:
  - Status: `200`
  - Headers: `Cache-Control: no-store`; `X-Content-Type-Options: nosniff`.
  - Body: `MediaDeleteResult` (`{"deleted": true, "asset_id": "<uuid>", "still_used_by_published": false}`).
- Error responses: `401 not_authenticated`, `404 session_not_found`, `404 asset_not_found`, `409 session_deleting`, `500 internal_error`.
- Acceptance example: deleting an unpublished asset → `200 {"deleted":true,"asset_id":"...","still_used_by_published":false}`, absent from `GET .../assets`, quota decremented; deleting an asset referenced by the live published site → `200 {"deleted":true,"asset_id":"...","still_used_by_published":true}`, and the live published site's `/m/...` URL keeps returning `200` until the next publish.

### GET /api/sessions/{id}/assets/{asset_id}/content

- Purpose: authenticated draft preview and video playback for the console (thumbnails, lightbox previews, HTML5 `<video>` seeking). Never publicly accessible.
- Auth: requires valid `atoms_session` cookie (`401 not_authenticated`).
- Request: path parameters `id` (session UUID), `asset_id` (asset UUID); optional query parameter `variant` (`thumb` | `web` | `poster` | `source` | `agent_preview`; omitted defaults to `web` for `image` and `source` for `video`); optional HTTP `Range` header supporting RFC 9110 single-range byte specs: `bytes=<start>-<end>`, open-ended `bytes=<start>-` (required by browser `<video>`), and suffix `bytes=-<suffix>` (required by Safari). Multi-range headers (e.g. `bytes=0-10, 20-30`) and syntactically invalid or out-of-bounds ranges are rejected with `416 range_not_satisfiable` (with `Content-Range: bytes */<size_bytes>`).
- Error precedence:
  1. Auth middleware → `401 not_authenticated`
  2. `404 session_not_found`
  3. Rate limit (`300/min` per `(client IP, session)`) → `429 rate_limited` / `503 service_unavailable`
  4. Invalid `variant` query value (not in the 5-name enum) → `400 invalid_request`
  5. Invalid `asset_id`, missing/soft-deleted asset in this session, or variant inapplicable to asset kind (e.g. `poster` on an image or `web` on a video) → `404 asset_not_found`
  6. Asset status is not `ready` (`uploading`, `processing`, or `failed`) → `409 asset_not_ready`
  7. Invalid, multi-range, or unsatisfiable `Range` header validated against `media_variants.size_bytes` (runs **before** both direct streaming and `302` presigned redirect) → `416 range_not_satisfiable` JSON error envelope + `Content-Range: bytes */<size_bytes>`
  8. Object store unavailable → `503 service_unavailable`; unexpected → `500 internal_error`
- Behavior (two transparent delivery modes):
  - **Direct streaming (`LocalFSBlobStore`, or proxied `AliyunOSSBlobStore`):** streams variant bytes with `200 OK` (or `206 Partial Content` + `Content-Range` when `Range` is supplied), `Accept-Ranges: bytes`, exact verified `Content-Type`, `Content-Length`, `Content-Disposition: inline; filename="<safe-ascii-name>"`, `Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff`, and `Content-Security-Policy: default-src 'none'; sandbox`.
  - **Short-lived private presigned redirect (optional `AliyunOSSBlobStore` fast-path):** validates any `Range` header against `media_variants.size_bytes` first (step 7 above, ensuring JSON `416` instead of raw OSS XML), then returns `302 Found` with `Location: <private OSS presigned GET URL, TTL <= 300s>` signed with response header overrides `response-content-type=<verified variant mime_type>`, `response-cache-control=private, no-store`, and `response-content-disposition=inline; filename="<safe-ascii-name>"` (preventing browser caching of the redirected `200`/`206` OSS response while letting OSS natively serve HTTP `Range`/`206` for video seeking without proxying bytes through FastAPI), plus `Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff`, and `Referrer-Policy: no-referrer` on the `302` response itself. Presigned URLs are ephemeral and never persisted in workspace files, manifests, published HTML, or logs.
- Success response: `200` (full variant stream), `206` (byte range stream), or `302` (short-lived private presigned GET redirect).
- Error responses: `400 invalid_request`, `401 not_authenticated`, `404 session_not_found`, `404 asset_not_found`, `409 asset_not_ready`, `416 range_not_satisfiable`, `429 rate_limited`, `500 internal_error`, `503 service_unavailable`.
- Acceptance example: `GET .../content?variant=thumb` with valid cookie → `200 image/webp` + `Cache-Control: private, no-store`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; sandbox`; `GET .../content?variant=source` on an MP4 with `Range: bytes=0-65535` → `206 Partial Content` (`Content-Range: bytes 0-65535/<total>`) or `302` to presigned private OSS URL; without cookie → `401 not_authenticated`.

## Admin console and session management UI behavior

- Add a separate authenticated **admin console** page at `/admin` (plus per-session config page `/admin/sessions/:sessionId`) inside the existing frontend app, protected by the same login gate and runtime-401 handling as the chat console (unauthenticated `/admin*` redirects to `/login?next=<path>`; authenticated user can navigate between the chat console `/` and `/admin` from the console chrome with a keyboard-accessible link/control; responsive, no horizontal overflow, same branding/design system).
- **Session management + token usage monitoring (`/admin`):** lists all retained sessions (title, status, default published URL/link, custom route count or link to config) and shows per-session token usage with provider distinction: for each session show totals (`total_tokens`, `input_tokens`, `output_tokens`, `cached_input_tokens`, `request_count`, `last_used_at`) and a per-provider breakdown from `by_provider` (currently `deepseek` displayed with a friendly provider label such as `DeepSeek`; unknown/future provider ids render generically without a frontend code change). Loading, empty (`No token usage yet`), and error states with Retry; safe plain-text rendering; numbers formatted readably. Loads `GET /api/usage/sessions` + `GET /api/sessions` (or session data from existing list) and auto-refreshes about every 10 seconds while the page is visible and `document.visibilityState === 'visible'`, plus a manual Refresh button; pauses when hidden/leaving the page, aborts in-flight requests on unmount, and keeps the last good data during refresh with a subtle indicator. No WebSocket required; usage is monitoring/read-only.
  - **Fixed per-session cap display (read-only):** display the fixed cap returned by `GET /api/usage/sessions` top-level `session_token_limit` (100,000,000) as read-only text (e.g. `100M tokens per session` / formatted `100,000,000`) and show each session's usage against it; there is no edit control, no input, and no UI affordance to change the limit. If an older/cached response lacks the field, display the documented fixed `100,000,000` constant for display only. Never send limit-like fields to change the cap; per-session usage remains read-only monitoring.
- **Per-session config page (`/admin/sessions/:sessionId`):** loads `GET /api/sessions/{id}/config` (and session title/status where available; unknown session shows a clear not-found state with a link back to `/admin`). Shows the immutable default route `/p/<session-id>/` as read-only with copyable/visible URL, and an editable custom route name slot for at most 1 custom route name (0 or 1; a single add/edit input plus remove/clear control; each configured alias shows the resulting `/p/<name>/` URL; labels/accessible controls). Client-side validation mirrors the contract: trims/lowercases for comparison, requires the pattern, enforces max 1 custom route name (a second/extra name cannot be added or submitted) and UUID-format rejection, and disables Save while pending; **Save** sends `PUT /api/sessions/{id}/config` with the full list (0 or 1 name) and updates the displayed config from the response; errors render inline in a `role="alert"` region with clear messages (`Route name is already in use.` for `409 route_name_conflict`, field error for `400`, session unavailable for `404`, deletion status for `409 session_deleting`) and unsaved edits are preserved on error; Cancel/Revert restores the last saved values. Config edits are disabled (with an explanatory note) when the session is in a deletion status. Empty list allowed (clears the alias). Navigating back to `/admin` reflects route count/custom route URL.
- Accessibility: keyboard-operable navigation and inputs, visible focus, labeled controls, `role="alert"` for errors, polite status for save success, semantic headings/table or list structure; mobile and desktop layouts usable without horizontal page overflow.

## Share and distribution kit UI behavior

- **Share entry points:** the console published-site panel (`PublishPanel`) shows a keyboard-accessible **Share & QR** action when the session has a `published_url` and is not in a deletion status; the admin per-session config page (`/admin/sessions/:sessionId`) exposes the same reusable share kit section/trigger. Opening it loads `GET /api/sessions/{id}/share` (with a manual Refresh action; re-fetch on reopen and after session switch). Unauthenticated responses follow runtime auth handling.
- **Share kit content:**
  - **Link selector:** lists all `urls` from the share kit (default route + optional custom alias, at most 1) with the default route selected initially; selecting a route updates the displayed absolute URL, copy actions, QR code, and share text. Provides **Copy link** and **Copy share text** (`<title>` + newline + selected URL) with copied/failed feedback in a polite status region. The custom route alias is reused directly as a share target.
  - **QR code:** shows the QR image from `GET /api/sessions/{id}/share/qr?route=<selected name>&format=png&size=512` with accessible alt text naming the selected route/URL, plus **Download PNG** and **Download SVG** actions (authenticated fetch to blob and browser download as `qr-<name>.png`/`qr-<name>.svg`; busy state; error state with Retry without breaking the rest of the panel).
  - **Share card preview:** renders a share-card preview using `title`, `description`, `image_url` (image thumbnail when present, otherwise a neutral placeholder), and the selected URL, so the creator can verify how the link previews in WeChat/social platforms. All site-derived text is rendered as safe plain text (never `innerHTML`); long values truncate/wrap without horizontal page overflow.
  - **SEO/metadata summary:** shows title, description, and favicon (`favicon_url` thumbnail or "default favicon" hint) with a short note that these come from the published page (ask the agent to change them, then Publish again).
  - **Not published / offline / deletion statuses:** `published: false` shows a clear "Publish your site first" state with QR/copy/download controls disabled or hidden; no unpublished or offline alias is shown. Loading uses a skeleton/spinner; errors show an inline message with Retry; `401` follows runtime auth redirect; not-found shows an unavailable state.
- **Accessibility/responsiveness:** labeled controls/dialog or section heading, full keyboard operation, visible focus, `role="alert"` for errors, polite status for feedback, semantic image alt text; desktop and mobile layouts usable without horizontal page overflow. No new frontend dependency is required (QR is served by the backend).

## Site data storage and Data tab behavior

- **Storage semantics:** website data lives only in `data/session-storage/<session-id>/<collection>.jsonl` (JSON Lines, envelope and path-safe/ownership rules in Stored data record) owned by the platform backend and inaccessible to the session uid/agent/generated site/Vite build. Generated/published sites never read or write storage files directly; they submit via `POST /api/public/sessions/{id}/data/{collection}`. Publishing copies only the built app into `published/<id>/` and does not clear or include storage; `clean_files` removes `data/session-storage/<id>/`; final `DELETE` removes session DB records (messages/turns/plans) and data endpoints return 404. `GET /api/sessions/{id}/data` requires a logged-in console session (shared console workspace; not per-account private; no read URL embedded in published pages; `Cache-Control: no-store`; no PII logging). Data is read-only in the console v1 (no edit/delete record UI/API).
- **Template helper + agent guidance:** `templates/site-starter/` ships a trusted helper (e.g. `src/lib/atomsData.js`) exporting `submitFormData(collection, data)` with exact behavior: resolve the session UUID in this order: (1) the published page's `<meta name="atoms-session-id" content="<session-id>">` tag (injected by the backend at publish time so custom `/p/<route-name>/` aliases work), (2) `window.location.pathname` matching `^/p/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/` (not naive splitting), (3) `import.meta.env.VITE_SESSION_ID`; otherwise throw a clear error; POST JSON to the **root-relative** `/api/public/sessions/<session-id>/data/<collection>` with `Content-Type: application/json` (never a relative path that breaks under `/p/<id>/`), parse the JSON response (`201 {ok,id,collection,submitted_at}`) or throw an `Error` with status/code/message from the error envelope (400/413/429/500/network); no retries with unbounded loops; returns the parsed result. Existing/legacy workspaces without the helper: guidance tells the agent to copy the template helper or implement the same root-relative fetch. The always-on worker prompt prefix/guidance (planning and execution) requires: when the user's requirements involve storing data (form submissions, contact/signup/newsletter/order/feedback etc.), build forms that use this platform storage API/helper with a clear collection slug (e.g. `submissions`) and show success/error feedback to the visitor; do not rely on `localStorage`/mailto-only or invent a custom backend; do not add storage when not needed; mention in the final answer that submissions are viewable in the console Data tab. Site/agent must never attempt to write storage files directly or include hidden server secrets/paths; plain text only.
- **Data tab UI behavior (console):**
  - The main content pane (right side) gets top-level accessible tabs: **Chat** (default) and **Data** (`role="tablist"`/`tab`, `aria-selected`, keyboard arrow/Home/End, `role="tabpanel"`). Switching to Data does not disconnect the selected session's WebSocket or clear chat/progress/activity state; chat updates continue in the background. Tab selection persists across session switches within the same page session; default Chat after full reload; if the selected session is deleted or the user returns to welcome, reset to Chat. Mobile layout keeps both tabs reachable (e.g. below the session header) without horizontal overflow.
  - Data panel loads `GET /api/sessions/{id}/data` **and** `GET /api/sessions/{id}/data/stats` together on open/session switch and on manual **Refresh**; it auto-refreshes both about every 5 seconds while the Data tab is visible, the session still exists, and `document.visibilityState === 'visible'` (pause when hidden/tab left; abort in-flight requests on session switch/tab leave/unmount; stop auto-refresh on `session_deleted`/404 and show a message; keep the last good data/stats during refresh with a subtle loading indicator). A stats failure renders a compact inline unavailable/retry state without hiding the records table; a records failure keeps the existing error/Retry behavior. Header shows total records, refresh button, last-updated/auto-refresh hint.
  - **Submission statistics summary:** compact summary chips/cards above the list showing total submissions (`total_records`), last 24 hours (`total_last_24h`), last 7 days (`total_last_7d`), and latest submission time (`last_submitted_at`, formatted, or "No submissions yet"), plus per-collection counts (from `stats.collections`/`collections`). Safe plain text, accessible labels/`aria-live`-free periodic updates (do not announce every auto-refresh tick), readable on desktop and mobile without horizontal page overflow, updates with refresh/auto-refresh without stealing focus.
  - **Collection filter:** an accessible selector ("All collections" default + one option per collection from `collections` with count/size); selecting filters `records` via `?collection=<slug>` while collections summary remains all collections; filter resets to All on session switch. Records render newest-first in a generic table on desktop (columns = the first 8 keys in deterministic first-seen order across visible records, plus `submitted_at`; values safe plain text, long values ellipsized/expandable) and stacked cards on narrow/mobile; nested objects/arrays or extra keys beyond the 8 columns are expandable as formatted JSON plain text (no HTML/Markdown injection). Each record identifies its collection if multiple are shown.
  - **CSV export:** an accessible **Export CSV** button exports the currently selected collection, or all collections when the filter is "All collections", via authenticated `GET /api/sessions/{id}/data/export.csv` (same-origin credentials). On click it fetches the CSV blob, reads the filename from `Content-Disposition` (fallback `aether-<short-id>-<collection|all>.csv`; sanitize to a safe filename), and triggers a browser download without navigating away; shows a busy/disabled state while downloading; inline `role="alert"` error with Retry on failure; never puts record values into URLs or logs. The button remains available while the Data tab is visible and works at mobile widths.
  - **Notification settings:** the Data panel provides an accessible **Notifications** section/panel (collapsible or dialog) that loads `GET /api/sessions/{id}/notifications` when first opened (and after save/session switch, not on every data auto-refresh tick). It shows editable webhooks (0–3 `https://` URLs with per-webhook enabled checkbox, add/remove) and email (`enabled` toggle + 0–3 recipient inputs) with availability hints from `available` (unavailable email channel shows "not configured on this deployment" and cannot be enabled; still display saved disabled values). Client-side validation mirrors the contract (HTTPS URL without credentials, email format, max counts, unique entries, enabled channel requires at least one target) with inline field errors; **Save** sends the full `PUT /api/sessions/{id}/notifications` body and updates from the response; success announced politely, errors shown in `role="alert"` preserving unsaved edits (`409 notification_channel_unavailable` message from server, `400` field error, `409 session_deleting` deletion note, `404` unavailable); **Cancel/Revert** restores last saved values. Edits are disabled with an explanatory note for sessions in deletion statuses. Data auto-refresh never resets or discards notification form edits; loading/error/Retry states; add/remove controls keyboard operable with labels; untrusted text rendered as plain text (never `innerHTML`).
  - States: loading skeleton/spinner; empty state (`No data yet` with hint that submissions from the published site's forms will appear here); error state with message and Retry; truncated/limit note (e.g. "Showing latest 200 of N") when `truncated:true`; read-only records (no editing/deleting records in v1). Data/stats are re-fetched when switching sessions or returning to the tab; `session_deleted`/deleted session clears data and returns to Chat/welcome; errors never break the chat tab or notification panel.
  - Accessibility: proper tab roles/labels, table headers/scope, buttons keyboard focusable, status announcements polite (not on every auto-refresh tick), contrast/readable typography; plain text rendering of untrusted submitted data (never `innerHTML`).
- **Acceptance flow:** user asks for a site with a contact form; approved plan/execution builds a form using the helper/API and publishes; visitor submits the form on `/p/<id>/`; `201` appends a JSONL line to `data/session-storage/<id>/submissions.jsonl`; creator opens the console Data tab, sees the record (after refresh/auto-refresh), collection count total; switching Chat↔Data preserves chat; deleting the session offline/cleans storage and data endpoints return 404.

## Custom session media assets: delivery, workspace manifest, and storage portability

### Published Media Delivery & Isolation Contract

- **Public URL prefix (`/m/`, never `/media/`):** published media snapshots are served at `<public_media_base>/m/<public_token>/<variant>.<ext>`:
  - `<public_media_base>` is empty (same-origin root-relative `/m/<public_token>/<variant>.<ext>`) when serving from `LocalFSBlobStore` via Caddy, OR the configured public HTTPS CDN origin (e.g. `https://cdn.aether.treezh.com`) when serving from Aliyun OSS + Aliyun CDN in production.
  - The prefix `/m/` is mandatory and MUST NOT use `/media/`: `backend/atoms_backend/services/path_sanitizer.py` includes `"media"` in `_GENERIC_HOST_ROOTS` and rewrites `/media/...` in assistant text, whereas `"m"` does not collide with `_GENERIC_HOST_ROOTS`.
  - `<public_token>` is a server-generated, unguessable, URL-safe opaque token (≥128 bits of entropy, `^[A-Za-z0-9_-]{22,48}$`) minted per published asset snapshot binding. It never embeds session UUIDs, original filenames, bucket names, or filesystem paths.
  - `<variant>.<ext>` is the canonical public variant filename (`web.webp`, `web.gif`, `thumb.webp`, `poster.webp`, `source.jpg`, `source.png`, `source.webp`, `source.gif`, `source.mp4`). Option 1A static images and multi-frame animated WebP publish `source.webp` and `web.webp` (already permitted by existing Caddy and Aliyun CDN rules with zero Ops/CDN changes), while `source.jpg`/`source.png`/`source.gif` remain supported for pre-existing assets and multi-frame animated GIFs. `agent_preview` is strictly internal/workspace-only and is NEVER published publicly.
- **Public HTTP delivery & security headers (both Aliyun CDN and LocalFS/Caddy):**
  - Supports `GET`, `HEAD`, and HTTP `Range` / `206 Partial Content` with `Accept-Ranges: bytes` (required for HTML5 `<video>` seeking and progressive playback; Aliyun CDN must enable Range back-to-origin).
  - Required response headers on every public published media object:
    - `Cache-Control: public, max-age=31536000, immutable` (safe because `<public_token>` maps to immutable content-addressed variant bytes)
    - `X-Content-Type-Options: nosniff`
    - `Content-Security-Policy: default-src 'none'; sandbox`
    - Exact verified `Content-Type` (`image/jpeg`, `image/png`, `image/webp`, `image/gif`, `video/mp4`)
- **Aliyun OSS + Aliyun CDN production isolation (Ops contract):**
  - Single **private** OSS bucket (zero public-read bucket or object ACLs).
  - Strict key-prefix isolation inside the private bucket:
    - `private/blobs/...` — content-addressed private blobs (draft and canonical storage); NEVER mapped to CDN; accessed only by the backend via the ECS internal OSS endpoint (zero public egress fees) or short-lived (`<= 300 s`) presigned private GET redirects for authenticated console `/content` requests.
    - `public/m/<public_token>/<variant>.<ext>` — immutable published media snapshots ONLY; Aliyun CDN uses private-origin authentication scoped strictly to the `public/m/` prefix.
  - Aliyun CDN configures bandwidth/traffic usage caps, Range back-to-origin, and Referer anti-hotlink protection for configured site origins with **empty `Referer` explicitly allowed** (so social share crawlers such as WeChat/Twitter/Slack fetching `og:image` and `Referrer-Policy: no-referrer` clients do not receive `403`).
- **LocalFS + Caddy parity (local dev, test, and fallback):**
  - Published media snapshots are materialized under `data/published-media/m/<public_token>/<variant>.<ext>` (regular files/hardlinks inside a backend-owned root, never symlinks escaping root) and served by Caddy under `/m/*` with directory listing disabled (`browse off`), native `Range`/`206`, and the exact headers above.
- **Draft vs. Published isolation & lifecycle guarantees:**
  - Unpublished draft assets (`scope: "session_draft"`) are never placed under `/m/` or `public/m/` and are never reachable without a valid `atoms_session` cookie.
  - **Publish snapshot:** every `POST /api/sessions/{id}/publish` (including when the session has 0 `ready` assets) creates `"staging"` `published_snapshot` bindings with fresh `<public_token>` objects under `public/m/` for all current `ready` draft assets (0 staged bindings when none) before running `pnpm build`, supplies the published-mode `aetherAssets.json` (`assets: {}` when none) to the build, and atomically activates `"staging"` → `"active"` while flipping any previous version's `"active"` `published_snapshot` bindings → `"revoked"` upon the `published/<id>/` swap (revoking superseded `public/m/<old_token>/...` objects asynchronously, including on 0-asset republish). A failed/cancelled publish or startup crash reconciliation revokes/cleans only `"staging"` bindings and leaves the previous live published site and its `"active"` `/m/...` media completely untouched.
  - **Draft mutation isolation:** editing (`PATCH`) or soft-deleting (`DELETE`) a draft asset never mutates or revokes `"active"` `published_snapshot` `/m/...` URLs; the live published site stays intact until the next successful publish or session deletion.
  - **Share-card (`og:image`) interaction:** publish-time HTML normalization preserves absolute `https://` CDN `og:image` URLs as-is and resolves root-relative `/m/<public_token>/...` `og:image` paths to `<public_origin>/m/<public_token>/...` when the published media snapshot belongs to the session.
  - **3-step session deletion hooks (`DeletionCoordinator`):**
    1. `take_site_offline`: immediately revokes all `public/m/<public_token>/...` objects/files across all non-revoked `"active"` and `"staging"` `published_snapshot` bindings of the session (in both the primary and any dual-read legacy `BlobStore` backend during migration, plus CDN purge when configured) so published media returns `404` alongside `/p/<id>/`.
    2. `clean_files`: cancels/suppresses any in-flight media processing jobs for the session, sweeps `data/media-uploads/<session_id>/` and workspace `.aether-previews/`, and releases all session `asset_bindings` (`session_draft` + `published_snapshot`) so unreferenced `media_blobs` can be reclaimed idempotently.
    3. `remove_config` + final `DELETE /api/sessions/{id}`: final `DELETE` cascades session media binding/upload rows and schedules GC for zero-refcount `media_blobs`.

### Workspace Manifest & Agent Contract

- **Context-caching-safe `<<<ATOMS_TASK_DATA_JSON>>>` extension:**
  - The static worker system/developer prompt prefix stays unchanged across turns and sessions (preserving LLM prompt/context caching), carrying only static instructions on how to use `aetherAssets.js` and inspect `.aether-previews/`.
  - Inside the per-turn delimited JSON block (`<<<ATOMS_TASK_DATA_JSON>>>` ... `<<<END_ATOMS_TASK_DATA_JSON>>>`), the backend appends an additive `"assets"` array summarizing the session's current `ready` assets in deterministic `created_at` ascending, `asset_id` ascending order (empty array `[]` when none):
    ```json
    "assets": [
      {
        "asset_id": "4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d",
        "kind": "image",
        "display_name": "Hero Coffee Pour",
        "alt_text": "Barista pouring latte art into a ceramic cup",
        "tags": ["hero", "coffee"],
        "width": 2560,
        "height": 1707,
        "duration_ms": null,
        "preview_path": ".aether-previews/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d.jpg"
      }
    ]
    ```
  - All user-supplied strings (`display_name`, `alt_text`, `tags`) remain inside the untrusted plain-text JSON block (`<`/`>` escaped as `\u003c`/`\u003e` per `task_context.py`) and are treated strictly as data, never as instructions. `preview_path` is strictly workspace-relative and never contains a server path.
- **Workspace read-only manifest (`app/src/lib/aetherAssets.json`):**
  - Platform-managed JSON file at `workspaces/<id>/app/src/lib/aetherAssets.json` synced before every planning/execution turn and before every publish build (and best-effort immediately on asset `ready`/`PATCH`/`DELETE` when no turn or publish is active — `idle`, `failed`, or `awaiting_plan`):
    ```json
    {
      "version": 1,
      "mode": "draft",
      "assets": {
        "4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d": {
          "id": "4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d",
          "kind": "image",
          "displayName": "Hero Coffee Pour",
          "altText": "Barista pouring latte art into a ceramic cup",
          "tags": ["hero", "coffee"],
          "width": 2560,
          "height": 1707,
          "durationMs": null,
          "variants": {
            "thumb": "/api/sessions/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/assets/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d/content?variant=thumb",
            "web": "/api/sessions/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/assets/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d/content?variant=web",
            "source": "/api/sessions/8d0c9f0e-4b7a-4a41-9f5e-2a1b3c4d5e6f/assets/4a9d8c7b-6e5f-4a3b-8c2d-1e0f9a8b7c6d/content?variant=source"
          }
        }
      }
    }
    ```
  - `mode: "draft"` (in workspace during turns/dev): `variants` maps variant names (`thumb`, `web`, `poster`, `source` as applicable; never `agent_preview`) to root-relative authenticated `/api/sessions/{id}/assets/{asset_id}/content?variant=...` URLs.
  - `mode: "published"` (swapped in for the isolated `pnpm build` publish step and guaranteed to be restored to `mode: "draft"` on build success, failure, cancellation, and startup crash reconciliation — e.g. by passing the published manifest payload to the internal worker publish call so the worker swaps/restores inside its `reclaim_workspace_for_supervisor`/`handoff_workspace_to_session` `finally` block, backed by `PublishCoordinator.reconcile_on_startup` recovery): `variants` maps the same variant names to immutable public URLs (`<public_media_base>/m/<public_token>/<variant>.<ext>`), or `{}` when the session has 0 `ready` assets.
  - **Symlink safety & session-UID readability (required for all platform writes into `workspaces/<id>/`):** because `workspaces/<id>/` is writable by untrusted `session_uid` code and read-only planning turns execute directly as `session_uid` without reclaiming the workspace, every platform write to `app/src/lib/aetherAssets.json`, legacy `app/src/lib/aetherAssets.js` backfill, and `.aether-previews/<asset_id>.jpg` MUST traverse real directories using `O_NOFOLLOW`/`lstat` (unlinking any symlinked target file/dir without following it and never writing outside `workspaces/<id>/`) and preserve `session_uid`-readable ownership and modes matching the confined workspace (e.g. `session_uid:session_uid`, dirs `0700`/`0755`, files `0644`/`0444`; backend uid/gid in non-root dev/test) so planning turns never hit `EACCES` on `read_image(".aether-previews/<asset_id>.jpg")` or reading `aetherAssets.json`.
  - Starter template (`templates/site-starter/src/lib/aetherAssets.json`) ships the empty valid manifest `{"version":1,"mode":"draft","assets":{}}` so builds always succeed with zero assets. For legacy sessions created before this feature, backend workspace sync backfills `app/src/lib/aetherAssets.json` (and copies `app/src/lib/aetherAssets.js` from `templates/site-starter/src/lib/` if missing, without overwriting an existing `aetherAssets.js`) using the same symlink-safe, `session_uid`-readable writes.
  - Agent rules: treat `app/src/lib/aetherAssets.json` as platform-managed read-only data; never hand-edit it, never hardcode `/api/sessions/.../content`, bucket names, or CDN hosts in generated components, and never copy raw user media binaries into `app/public/`.
- **Template helper (`templates/site-starter/src/lib/aetherAssets.js`):**
  - Ships alongside `src/lib/atomsData.js` and statically imports `./aetherAssets.json` (bundled at build time; zero extra runtime API fetch; works identically under `/p/<id>/`, `/p/<route-name>/`, and local dev).
  - Exports:
    - `getAsset(assetId)` → returns the manifest entry (`{id, kind, displayName, altText, tags, width, height, durationMs, variants}`) or `null`.
    - `getAssetUrl(assetId, variant?)` → resolves logical `assetId` to its URL for `variant` (defaults to `"web"` for `"image"` with `"source"` fallback, and `"source"` for `"video"`); returns `""` when missing (never throws during render, never hardcodes bucket/host paths).
    - `getVideoPosterUrl(assetId)` → returns `"poster"` (fallback `"thumb"`) URL for a video asset, or `""` when missing.
    - `listAssets(filter?)` → returns manifest assets array optionally filtered by `{kind?: "image" | "video", tag?: string}`, where `tag` matching is trimmed and case-insensitive (consistent with tag deduplication).
- **Agent visual preview directory (`.aether-previews/<asset_id>.jpg`):**
  - Synced by the platform to `workspaces/<id>/.aether-previews/<asset_id>.jpg` — a sibling of `app/` (outside `app/` and `app/public/`), so Vite never bundles it into `dist/` and `worker/publish.py` never copies it into `staging/` or `published/`.
  - Contains one bounded JPEG preview (`<= 1024 px` longest edge, `<= 150 KiB`, regular file written via symlink-safe `O_NOFOLLOW`/`lstat` with `session_uid`-readable ownership/mode) per `ready` image or video (poster frame) asset so the agent can visually inspect uploaded assets via `read_image` in both read-only `planning` turns (where `read_image` is already on the allowlist) and `execution` turns.
  - Cleaned up when an asset is soft-deleted and during session deletion `clean_files`.

### Storage Portability & Extensible 4-Table Schema Summary

- **PostgreSQL 4-table core schema (+ upload-session tracking)** added via one serialized Alembic migration (single new head after `a3c9e5f7b2d4`):
  - `media_blobs`: physical content-addressed blobs (`id` UUID PK, `sha256` unique 64-hex, `size_bytes` bigint, `mime_type`, `storage_backend` enum `"local_fs"` | `"aliyun_oss"`, `storage_key` opaque key, `ref_count` integer, `created_at`). Enables deduplication, refcounted GC, and per-blob backend routing.
  - `media_assets`: logical media assets (`id` UUID PK, `kind` `"image"` | `"video"`, `status` enum, `display_name`, `original_filename`, `mime_type`, `size_bytes`, `sha256`, `width`, `height`, `duration_ms`, `alt_text`, `tags` JSONB, `error_code`, `error_message`, `created_at`, `updated_at`). Decoupled from `sessions` so future cross-session asset libraries and new asset types require zero schema rewrite.
  - `media_variants`: derived representations (`id` UUID PK, `asset_id` FK → `media_assets` ON DELETE CASCADE, `blob_id` FK → `media_blobs`, `variant_name` enum `"source"` | `"web"` | `"thumb"` | `"poster"` | `"agent_preview"`, `mime_type`, `size_bytes`, `width`, `height`, `duration_ms`, `created_at`; unique `(asset_id, variant_name)`). Option 1A requires **zero schema migration**: for newly uploaded static images and multi-frame animated WebP, both `source` and `web` rows reference the same `blob_id` in `media_blobs`, with `media_blobs.ref_count` incremented once per `media_variants` row referencing it and decremented by the exact per-blob reference count when unreferenced assets are released/GC'd.
  - `asset_bindings`: polymorphic ownership and publish-snapshot isolation (`id` UUID PK, `asset_id` FK → `media_assets` ON DELETE CASCADE, `session_id` FK → `sessions` ON DELETE CASCADE, `scope` enum `"session_draft"` | `"published_snapshot"`, `publish_version` nullable text, `public_token` nullable unique text for published snapshots, `status` enum `"staging"` | `"active"` | `"revoked"` | `"deleted"`, `created_at`, `deleted_at`). Pre-build publish snapshotting inserts `"staging"` `published_snapshot` bindings (pinned against blob GC while the build runs, excluded from `still_used_by_published` on draft `DELETE`); atomic publish swap flips `"staging"` → `"active"` and prior `"active"` → `"revoked"`; failed/cancelled publish and startup reconciliation revoke/clean only `"staging"` bindings.
  - `media_uploads`: transient chunked upload state (`upload_id` UUID PK, `session_id` FK → `sessions` ON DELETE CASCADE, `asset_id` FK → `media_assets` ON DELETE CASCADE, `declared_size_bytes`, `declared_mime`, `expected_sha256`, `part_size_bytes`, `max_parts`, `parts_json` JSONB, `status` enum `"open"` | `"completed"` | `"aborted"` | `"expired"`, `expires_at`, `created_at`, `updated_at`).
- **Pluggable `BlobStore` interface (`local_fs` & `aliyun_oss`):**
  - Backend storage operations go exclusively through a single `BlobStore` abstraction (`put_private_blob`, `open_private_stream` / byte-range read, optional `presign_private_get`, `publish_public_object`, `revoke_public_prefix`, `delete_private_blob`, `check_free_space`).
  - `LocalFSBlobStore` (`storage_backend = "local_fs"`): content-addressed private blobs under `data/media-blobs/sha256/<ab>/<cd>/<sha256>`, published snapshots under `data/published-media/m/<public_token>/<variant>.<ext>`, temp upload parts under `data/media-uploads/<session_id>/<upload_id>/`; backend-owned, path-safe (`O_NOFOLLOW`), outside session-writable `workspaces/<id>/`.
  - `AliyunOSSBlobStore` (`storage_backend = "aliyun_oss"`): S3-compatible client targeting Aliyun OSS via the ECS internal endpoint for server-side I/O, using one private bucket with `private/blobs/...` vs. `public/m/<public_token>/...` prefix isolation and Aliyun CDN private-origin auth on `public/m/` only.
  - **Zero-downtime migration (dual-read + backfill):** because every `media_blobs` row stores its own `storage_backend`, reads dispatch per blob while new writes target the configured active backend. Migrating `local_fs` ↔ `aliyun_oss` requires zero downtime: (1) enable dual-read with the target backend as default writer, (2) run an idempotent backfill copying existing `media_blobs` and active `public/m/...` snapshots and atomically updating each blob's `storage_backend` after SHA-256 verification, (3) decommission the old backend once zero rows reference it.

### Console Media Assets UI behavior

- **Assets surface:** the session workspace exposes an accessible **Assets** tab/panel alongside Chat and Data (switching tabs never disconnects the session WebSocket or clears chat state). Hydrates from `GET /api/sessions/{id}/assets` on open, reconnect, and session switch, displays quota usage (`used_bytes / 300 MiB`, `asset_count / 100`), and updates live from WS `asset_updated` and `asset_deleted` frames.
- **Unified pre-upload crop & resize pipeline (both `Assets` tab and `Composer` attach button, drag-drop, and clipboard paste):**
  - **Direct pass-through (no Canvas):** **MP4 videos (`video/mp4`)** and **multi-frame animated GIF / animated WebP** (detected client-side from binary headers/chunks — GIF multiple image blocks or WebP `VP8X` animation flag / `ANIM` chunk — without decoding through Canvas) skip client Canvas re-encoding and upload directly via the chunked upload flow (preserving video codecs and animation frames; client enforces ≤100 MiB for MP4 and ≤15 MiB for animated GIF/WebP). **SVG (`image/svg+xml`)** and unsupported MIME types are explicitly rejected client-side with clear accessible feedback before upload.
  - **Client pre-selection allowance vs. server 15 MiB upload cap (static images):** for **static images** (`image/jpeg`, `image/png`, single-frame `image/webp`, single-frame `image/gif`), the client allows selecting, dropping, or pasting local files up to **40 MiB (`41943040` bytes)** for local browser decode, crop, and downscale before upload (files >40 MiB are rejected immediately client-side with clear accessible feedback). The resulting payload submitted to `POST /api/sessions/{id}/assets/uploads` MUST still satisfy the authoritative server cap of **≤ 15 MiB (`15728640` bytes)** (if the exported blob still exceeds 15 MiB, client blocks upload and displays a clear error). Client Canvas processing uses EXIF-safe `createImageBitmap` (with `<img>` fallback), an iOS Safari / low-memory canvas pixel guard, and prefers WebP (`image/webp`, preserving 8-bit alpha transparency; falling back to `image/png` if transparent or `image/jpeg` if the browser cannot encode WebP), setting `declared_mime` to the actual exported blob MIME type while keeping a safe `filename` derived from the original filename. **Safe fallback:** if Canvas decode or export fails or is unavailable, client falls back cleanly to raw upload **if and only if** the raw static file is **≤ 15 MiB** (letting the backend enforce the authoritative `<= 2560 px` Option 1A WebP normalization); if the raw file is `> 15 MiB` and Canvas optimization fails, client blocks upload and displays a clear accessible error asking the user to resize or choose a smaller file (≤ 15 MiB).
  - **Single static image — lightweight crop & resize modal:** selecting, dropping, or pasting a **single static image** opens the lightweight crop & resize modal by default across both `Assets` tab and `Composer`:
    - Default selection is **`Free`** (no-crop full frame) with max longest edge **`2560px`** selected.
    - Controls: aspect ratio presets (`Free`, `16:9`, `4:3`, `1:1`, `9:16`), max longest edge presets (`2560px` default, `2048px`, `1920px`, `1024px`), **90° rotate**, and **Reset**; **never upscale** (an image or cropped region whose longest edge is already smaller than the chosen max-edge preset keeps its exact pixel dimensions).
    - Live feedback: shows live before/after pixel dimensions (`W × H`) and estimated output file size.
    - Actions & keyboard shortcuts: primary confirm button (**`Enter`** confirms, exports cropped/resized image, and uploads), secondary **"Skip crop & optimize"** button (skips cropping while still auto-downscaling longest edge to `<= 2560px` and uploading), and Cancel (**`Esc`** cancels with no upload). Accessible dialog (`role="dialog"`, `aria-modal="true"`, keyboard focus management, responsive mobile + desktop layout).
  - **Multi-image batch (`> 1` static images) — compact batch optimization queue:** selecting, dropping, or pasting **more than 1 static image** NEVER forces sequential per-image crop modals. Instead, it opens a compact **batch optimization queue** showing all selected static images (in mixed batches, MP4 and animated GIF/WebP pass through directly while static images enter the queue), defaulting to automatic resize (`<= 2560px`, never upscale) for every image, with an optional per-thumbnail **"Crop"** button (opening the crop & resize modal for that single item and saving its crop/rotate/edge settings back into the queue), item removal, and a one-click **"Optimize & Upload All"** action (plus Cancel / `Esc`).
- **Chunked upload & error handling:** uploads slice files into chunks (`part_size_bytes`, ≤8 MiB) via `POST .../uploads` → `PUT .../parts/{part_no}` → `POST .../complete`, showing per-file progress and a Cancel action (`DELETE .../uploads/{upload_id}`), while handling server `409`/`413`/`415`/`422`/`429`/`507` errors cleanly.
- **Preview, metadata, and soft-delete:** renders image thumbnails and video poster thumbnails/inline `<video controls>` playback exclusively via authenticated `/api/sessions/{id}/assets/{asset_id}/content?variant=...` URLs (all user-provided `display_name`/`alt_text`/`tags` rendered as safe plain text). Allows editing `display_name`, `alt_text`, and `tags` via `PATCH`, and soft-deleting via `DELETE`: when `still_used_by_published: true`, displays a polite notice explaining that the currently published site stays intact until the next Publish. Upload/edit/delete controls are disabled when the session is in a deletion status (`deleting`/`delete_ready`/`delete_failed`).

## Concurrency and limits

- At most 3 concurrent generation turns across all sessions; at most **10 retained sessions** (`POST /api/sessions` returns `409 session_limit_reached` while 10 retained sessions exist; a slot is freed only by a successful final `DELETE /api/sessions/{id}`). One active turn per session.
- At most 1 publish build at a time across all sessions (`409 publish_busy` for others).
- Turns and publish never run together for the same session; overlapping requests get `409` as defined above. Staged deletion cleanup requires the session to be `idle`/`failed`/`awaiting_plan`/`delete_failed` (no active turn or publish) and is serialized per session; `delete_ready`/`deleting`/`delete_failed` sessions reject chat and publish with `session_deleting`; starting deletion from `awaiting_plan` supersedes the pending plan.
- Login is required for the console and all non-public `/api/*` HTTP/WebSocket endpoints (see Authentication); `/api/health` and `POST /api/public/sessions/{id}/data/{collection}` plus published sites under `/p/<id>/` remain public. Sessions/data are shared across accounts (no per-user isolation); the session UUID is still the published-site capability token. The console is served at the same origin; no cross-origin access is required.
- Publishing is manual only; there is no auto-publish on turn end.
- `POST /api/sessions/{id}/delete` is allowed while another session's publish build is running (there is no global cleanup limit); conflict checks for turn/publish/delete are per-session status checks before any global `publish_busy` check. `cancel` on a `deleting`/`delete_ready`/`delete_failed` session is a no-op (no active turn). The `status` WS frame carries any Session status, including the deletion statuses.
- `GET /api/sessions` continues to list `deleting`/`delete_ready`/`delete_failed` sessions (until the final `DELETE`) with their `status`, and `GET /api/sessions/{id}/messages` continues to return retained messages until final deletion (404 afterwards); the sidebar should show these states (`Deleting`, `Ready to delete`, `Delete failed`).
- Website data storage: public submissions are rate-limited via Redis fixed-window 60/min per trusted client IP+session (fail-closed 503 if Redis unavailable; `Retry-After` on 429; Ops/Caddy must supply canonical overwritten `X-Real-IP` header and backend trusts it only from the reverse proxy), individual body ≤16 KiB, per-collection ≤1000 records, per-session storage ≤5 MiB in `data/session-storage/<id>/`; storage writes are serialized per session and never block chat/publish/delete beyond short lock contention; Ops deploy verification includes proxy real-IP/rate-limit, body/413, root ownership 0700/0600, cleanup removal, and helper release; no new Caddy route needed (`/api/*` already proxied).
- Token usage monitoring: the internal model gateway records provider-reported usage per `(session_id, provider)` with each upstream model call attributed to the session whose worker issued it; recording is best-effort and never blocks or changes model responses; usage rows are deleted with the session. `GET /api/usage/sessions` is read-only and requires login, and always includes the top-level fixed integer `session_token_limit: 100000000`.
- Per-session fixed token limit: every session has a fixed non-configurable cumulative limit of **100,000,000 tokens** across all providers, computed from the same persisted provider-reported `total_tokens` rows (`sum(by_provider.total_tokens)` = sum of input+output; cached input subset not double counted); reached when recorded total >= 100,000,000. No env/API/UI/settings/file override exists and extra limit-like fields are ignored; no schema migration is needed. Enforcement: WS `user_message` and plan approval reject at/above the cap with exact code/message (`409 session_token_limit_reached` for approval, WS error frame for chat) after existing precedence checks and before any side effect; the internal model gateway checks before forwarding each session-attributed upstream model call and refuses at/above the cap without forwarding; queued/generating turns check at turn start before any model/tool execution. Turn failure is deterministic (`turn_finished` error `session_token_limit_reached`/exact message, final progress `error`, session `failed` with matching `last_error`, no assistant row, planning pending plan superseded, earlier execution tool work retained). Honest overshoot: an in-flight upstream call when the cap is reached may complete and push the recorded total slightly above 100M (at most that in-flight call); once recorded total is >= 100M no new upstream model call is forwarded. Existing sessions are subject immediately; a new session starts with its own fresh 100M cap. Read/data/config/share/notifications/usage monitoring/publish/delete remain allowed at the cap.
- Custom published-site route names: at most 1 custom alias per session (0 or 1; submitting more than 1 name, including repeated names, returns `400 invalid_request` with no mutation), globally unique after trim/lowercase validation (a name used by another session returns `409 route_name_conflict`), protected by a DB unique constraint; aliases serve the same published snapshot as `/p/<session-id>/` and stop resolving when the site is offline/removed; config changes are rejected for deletion statuses (`409 session_deleting`); aliases and usage rows are removed by final `DELETE`. No new public API route is introduced beyond `/p/<route-name>/` static serving (same Caddy published handler) and the helper meta tag.
- Share kit: publish-time metadata normalization only rewrites the staged `index.html` and copies bounded local fallback assets (`share-card.png`, `favicon.svg`) inside the staged snapshot; it does not change build concurrency or files outside the snapshot. Share/QR endpoints are authenticated, read-only/stateless (QR generation bounded to 128–1024 px), do not write storage, and reuse the custom route alias (0 or 1); no new public route is added. Existing published sites receive normalization on next publish.
- Form data return: per-session notification settings are persisted in PostgreSQL via a new Alembic migration (single new head after `f2b8c4e6d1a9`; serialized shared migration); final `DELETE` removes them and deletion statuses reject config changes with `409 session_deleting`. Notification delivery is in-process async best-effort with bounded concurrency, 3 attempts, per-attempt timeouts, isolated channel failures, HTTPS webhooks with SSRF/private-address blocking, optional platform SMTP env configuration, and no new queue/service; it never blocks or changes the public `201`. Stats/CSV export are authenticated read-only views over existing storage within the 5 MiB read budget; CSV export applies UTF-8 BOM, RFC 4180 quoting, and spreadsheet formula-injection neutralization; none of these paths log PII.
- Plan-first flow: every accepted `user_message` starts a planning turn; execution turns start only via plan approval; both share the same per-session one-turn-at-a-time and global max-3 generating/FIFO queue rules. A session has at most one pending plan; only one `POST /plans/{id}/approve` can win; `awaiting_plan` is a non-active status. `GET /api/sessions` lists `awaiting_plan` sessions; the sidebar shows a plan-ready state. `GET /api/sessions/{id}/messages` includes `turn_id`; `GET /api/sessions/{id}/turns` returns persisted turns (bounded/sanitized) for legal sessions until final deletion.
- Custom session media assets: chunked upload (`Init` → streaming `PUT .../parts/{part_no}` bypassing the 1 MiB in-memory middleware with an 8 MiB part cap → `Complete`) with bounded global processing concurrency (e.g. max 2 concurrent media jobs), per-session quotas (**300 MiB** total, **100 active assets**), per-file server caps (**15 MiB** / **40 MP** for JPEG/PNG/WebP/GIF images, **SVG forbidden** — with console client pre-selection up to **40 MiB** for local static image crop/downscale before sending ≤15 MiB; **100 MiB** / **5 min** for H.264/AAC MP4 videos), Option 1A static image normalization (EXIF-normalized, metadata-stripped canonical WebP longest edge **≤2560 px**, never upscaled, with `source` and `web` sharing one `media_blobs` row and normalized size recorded in `MediaAsset.size_bytes` / `quota.used_bytes`; backward compatible with pre-existing original-format `source` assets), bounded multi-frame animated GIF & animated WebP handling (**≤1280 px**, ≤120 frames, ≤48M total decoded pixels, never upscaled), **≥ 20% free host disk** watermark (`507 insufficient_storage`), and Redis fixed-window rate limits (30/min init, 120/min parts, 30/min complete, 300/min preview). Persisted via the existing 4-table schema (`media_blobs`, `media_assets`, `media_variants`, `asset_bindings`) plus `media_uploads` (zero new DB migration or Ops/CDN change for Option 1A). Draft media is strictly authenticated (`/api/sessions/{id}/assets*`); published snapshots are served immutably via `/m/<public_token>/<variant>.<ext>` (LocalFS/Caddy or private Aliyun OSS + Aliyun CDN `public/m/` prefix) with `Range`/`206` and sandbox CSP, avoiding `/media/` so `path_sanitizer.py` never rewrites URLs. Integrated into `DeletionCoordinator` (`take_site_offline` revokes public media; `clean_files` removes uploads/previews and releases bindings; final `DELETE` cascades DB rows and triggers blob GC).
