# API Contract

Owner: `Atoms - Product Owner`. This is the detailed interface layer referenced by the PO and both Dev souls. Updated 2026-12-18 (issue #13) for the core Atoms website flow.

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
  | 404 | `session_not_found` | no session with that id |
  | 404 | `not_found` | unknown route under `/api` |
  | 405 | `method_not_allowed` | unsupported method for a known route |
  | 409 | `turn_in_progress` | session has a `queued` or `generating` turn |
  | 409 | `publish_in_progress` | this session is already `publishing` |
  | 409 | `publish_busy` | another session's publish build is running (global limit 1) |
  | 409 | `session_deleting` | session is `deleting`, `delete_ready`, or `delete_failed` (chat/publish not allowed) |
  | 409 | `delete_in_progress` | staged deletion cleanup is already running for this session |
  | 409 | `cleanup_required` | final `DELETE` requested before staged cleanup completed |
  | 409 | `cleanup_already_complete` | staged cleanup already completed; use `DELETE` to finalize |
  | 413 | `payload_too_large` | request body exceeds the server limit |
  | 500 | `internal_error` | unexpected server error |
  | 503 | `service_unavailable` | backend dependency unavailable (not used for `GET /api/health`, which uses `{"status":"error"}`) |

- Auth: **none** for the public API (no login/registration endpoints). A session UUIDv4 is an unguessable capability token: anyone holding it can view and control that session. The console and API are served from the same public origin.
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
- `title`: optional caller-provided title on create (trimmed; empty/whitespace treated as absent); otherwise `"New session"` until the first user message is accepted, when the backend sets it to the first 60 characters of that message text (trimmed, single line).
- `status` (one of): `idle` (no turn or publish running), `queued` (turn accepted, waiting for a global generation slot), `generating` (turn running), `publishing` (manual publish build running), `failed` (last turn or publish failed; see `last_error`), `deleting` (staged deletion cleanup running), `delete_ready` (cleanup completed; session row awaits the final `DELETE` confirmation), `delete_failed` (a staged deletion cleanup step failed; see `last_error`; retry allowed). A new accepted turn or publish clears `failed`/`last_error`. While `status` is `deleting`, `delete_ready`, or `delete_failed`, chat turns and publish are rejected (`409 session_deleting`) and `POST /api/sessions/{id}/delete` starts or retries cleanup. After a successful final `DELETE`, the session no longer exists (`GET` returns `404 session_not_found`).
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
  "created_at": "2026-12-18T12:01:00Z"
}
```

- `role`: `user` or `assistant`.
- User messages are persisted as soon as accepted (even if the turn is later queued, cancelled, or fails).
- Assistant messages: only final non-empty committed assistant text is persisted/exposed (`role: "assistant"`). A cancelled, failed, or empty-output turn does not create an assistant message row. Tool calls, tool output, and system messages are never exposed.

## Endpoints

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
- Auth: none.
- Request body: optional JSON. An absent/empty body, `{}` or `{"title": "..."}` are accepted.
  - `title` (optional): string, trimmed; max 200 characters after trim; empty/whitespace is treated as absent.
- Behavior: generate UUIDv4 `id`; create `/opt/atoms-demo/data/workspaces/<id>/` containing `requirements.md`, `publish.json` (`{"session_id":"<id>","published_url":null,"published_at":null,"version":null}`), `logs/`, and `app/` copied from `templates/site-starter/`.
- Success response:
  - Status: `201`
  - Body: Session object (`status: "idle"`, `published_url: null`, `published_at: null`, `last_error: null`).
- Error responses:
  - `400 invalid_request` — body is malformed JSON, not a JSON object, or `title` is not a string / longer than 200 characters after trim.
  - `500 internal_error`.
- Acceptance example:
  - `POST /api/sessions` with `{}` → `201` `{"id":"<uuid>","title":"New session","status":"idle","published_url":null,"published_at":null,"last_error":null,"created_at":"...","updated_at":"..."}`.

### GET /api/sessions

- Purpose: list sessions for the console sidebar.
- Auth: none.
- Request: none.
- Success response:
  - Status: `200`
  - Body: `{"sessions": [<Session>, ...]}` ordered by `updated_at` descending (empty array when none).
- Error responses:
  - `500 internal_error`.
- Acceptance example:
  - `GET /api/sessions` → `200` `{"sessions":[]}` when none exist.

### GET /api/sessions/{id}

- Purpose: read one session's current state (initial load, polling, reconnect).
- Request: path parameter `id` (session UUID).
- Success response:
  - Status: `200`
  - Body: Session object.
- Error responses:
  - `404 session_not_found`; `500 internal_error`.

### GET /api/sessions/{id}/messages

- Purpose: full message history for rendering a session after reload.
- Request: path parameter `id`.
- Success response:
  - Status: `200`
  - Body: `{"messages": [<Message>, ...]}` oldest first.
- Error responses:
  - `404 session_not_found`; `500 internal_error`.
- Acceptance example:
  - After one completed turn: `200` `{"messages":[{"id":"...","role":"user","content":"...","created_at":"..."},{"id":"...","role":"assistant","content":"...","created_at":"..."}]}`.

### WebSocket /api/sessions/{id}/ws

- Purpose: live chat and session status stream for one session.
- Auth: none (session id in path).
- Upgrade: if the session does not exist, reject the upgrade with HTTP `404` and JSON error envelope `session_not_found` (no WebSocket opened).
- Protocol: JSON text frames, UTF-8. Binary frames are not used.
- **Broadcast scope:** every session event frame (`user_message` echo, `status`, `session`, `assistant_delta`, `thinking_delta`, `thinking_end`, `tool_call`, `tool_result`, `assistant_message`, `turn_finished`, `published`, `delete_progress`, `session_deleted`) is broadcast once to every client currently connected to this session (including the sender). A frame is never sent twice to the same connection. Events for other sessions are never sent on this connection.
- On connect, the server sends:
  ```json
  {"type": "ready", "session": {"id": "...", "status": "idle", "...": "..."}}
  ```
- **Client → server frames:**
  - `{"type": "user_message", "text": "<non-empty string>", "client_message_id": "<optional string>"}`
    - `text` is trimmed; empty or non-string → `{"type":"error","code":"invalid_request","message":"..."}`; frame ignored (connection stays open).
    - If the session already has a turn `queued` or `generating`: `{"type":"error","code":"turn_in_progress","message":"..."}`; nothing persisted.
    - If the session `status` is `publishing`: `{"type":"error","code":"publish_in_progress","message":"..."}`; nothing persisted.
    - If the session `status` is `deleting`, `delete_ready`, or `delete_failed`: `{"type":"error","code":"session_deleting","message":"..."}`; nothing persisted.
    - Otherwise the backend persists the user message, assigns a `turn_id` (UUID), accepts the turn (status becomes `generating`, or `queued` if 3 turns are already generating), updates `updated_at`/title per contract, and broadcasts, in order:
      1. `{"type":"user_message","turn_id":"<uuid>","message": <user Message>, "client_message_id": "<echoed if supplied>"}`
      2. `{"type":"session","session": <Session>}` (current state, including new title/status/updated_at)
      3. `{"type":"status","session_id":"<id>","status":"queued" | "generating"}`
  - `{"type": "cancel"}`
    - Best-effort cancel of this session's active (`queued` or `generating`) turn; no-op (no frames) if none is active.
- **Server → client turn lifecycle frames (all broadcast to all connections of the session).** Each accepted `user_message` produces exactly one `turn_finished`, then one resulting `status`, per outcome:

  | Outcome | `assistant_delta` | `assistant_message` | `turn_finished` | Persisted assistant row | Final `status` / session |
  |---|---|---|---|---|---|
  | Completed, non-empty final text | 0+ optional | yes (once, non-empty, persisted before sending) | `finish_reason: "completed"` | yes (the same text) | `idle`, `last_error: null` |
  | Completed, empty final text | 0+ optional | no | `finish_reason: "completed"` | no | `idle`, `last_error: null` |
  | Running turn cancelled | 0+ optional (transient) | no | `finish_reason: "cancelled"` | no | `idle` |
  | Queued turn cancelled before start | none | no | `finish_reason: "cancelled"` (for the assigned `turn_id`) | no | `idle` |
  | Turn error | 0+ optional (transient) | no | `finish_reason: "error"`, `error: {"code": "...", "message": "..."}` | no | `failed` (`last_error` set) |

  - The accepted user message row remains in `GET /api/sessions/{id}/messages` for every outcome (completed/cancelled/failed).
  - Live activity frames (`thinking_delta`, `thinking_end`, `tool_call`, `tool_result`) may be sent during a `generating` turn before `assistant_message`/`turn_finished`; they are transient live progress (not persisted) and do not change the outcome table or persistence rules.
  - Frame shapes:
    - `{"type":"assistant_delta","turn_id":"<uuid>","text":"<chunk>"}` — optional, zero or more; clients must tolerate none/partial; `assistant_message` is authoritative.
    - `{"type":"thinking_delta","turn_id":"<uuid>","step":<integer>,"text":"<chunk>"}` — optional, zero or more per step; incremental reasoning/thinking text for that turn step. Transient (never persisted, never replayed).
    - `{"type":"thinking_end","turn_id":"<uuid>","step":<integer>}` — optional; sent after the last `thinking_delta` of a step to mark that step's reasoning segment finished (clients may also end a thinking segment on the next non-thinking frame or turn end).
    - `{"type":"tool_call","turn_id":"<uuid>","step":<integer>,"call_id":"<string>","name":"<tool name>","arguments":"<string>"}` — emitted when the agent dispatches a tool call; `arguments` is the raw JSON string as produced by the model, bounded to 4000 characters with a `…[truncated]` marker when longer and sanitized (known secrets redacted); transient.
    - `{"type":"tool_result","turn_id":"<uuid>","step":<integer>,"call_id":"<string>","name":"<tool name>","is_error":<boolean>,"summary":"<string>"}` — emitted when the tool call settles; `summary` is a bounded (≤1000 chars) sanitized textual summary of the tool result, with secrets redacted; transient. `call_id` pairs it with its earlier `tool_call` on the same turn.
    - `{"type":"assistant_message","turn_id":"<uuid>","message": <assistant Message>}`
    - `{"type":"turn_finished","turn_id":"<uuid>","finish_reason":"completed" | "cancelled" | "error","error"?: {"code":"agent_error" | "model_error" | "timeout" | "internal_error","message":"<text>"}}`
    - `{"type":"status","session_id":"<id>","status":"<SessionStatus>"}` (any session status transition, including deletion statuses)
    - `{"type":"session","session": <Session>}` — also broadcast whenever any Session field changes (status, title, published fields, last_error, updated_at), so clients always have the latest snapshot.
    - `{"type":"delete_progress","session_id":"<id>","status":"deleting" | "delete_ready" | "delete_failed","steps":[{"id":"take_site_offline" | "clean_files" | "remove_config","label":"<human label>","status":"pending" | "active" | "done" | "error","error"?: "<short message>"}],"current_step":"<id>" | null,"error"?: {"step":"<id>","message":"<text>"}}` — staged deletion progress snapshot; `steps` is always the fixed ordered list below with stable server-supplied labels `"Take website offline"`, `"Clean session files"`, `"Remove publication config"`; `current_step` is the `active` step id while `deleting`, the failing step id when `delete_failed`, and `null` when `delete_ready`; the failing step carries a short `error` string and the top-level `error` is `{"step":"<failing id>","message":"<text>"}`; broadcast on cleanup start, on every step transition, and on completion/failure; retry resets all steps to `pending` then first step `active` (already-done steps from a failed attempt are re-run idempotently); transient (never persisted, never replayed on connect/reconnect).
    - `{"type":"session_deleted","session_id":"<id>"}` — broadcast to clients connected to that session after the final `DELETE` succeeds; clients remove the session from their state; the server may close that session's WebSocket connections after sending (clients must not reconnect).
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
- **Disconnect:** an accepted turn or publish continues to completion and is persisted. On reconnect the client recovers via `GET /api/sessions/{id}` and `GET /api/sessions/{id}/messages`; missed transient frames (`assistant_delta`, `thinking_delta`, `thinking_end`, `tool_call`, `tool_result`) are not replayed and `ready` carries the current session state. An active turn keeps emitting future activity frames to the new connection.
- **Errors:** protocol/validation errors use `{"type":"error","code":"invalid_request" | "turn_in_progress" | "publish_in_progress" | "session_deleting" | "internal_error","message":"..."}` and keep the connection open unless the server explicitly closes it.
- **Staged deletion semantics:** after the final `DELETE`, the session row and its messages no longer exist; `GET /api/sessions/{id}` and `GET /api/sessions/{id}/messages` return `404 session_not_found`, and the public `/p/<id>/` URL returns `404` (it was already taken offline in the first cleanup step). If the API restarts while a session is `deleting`, startup reconciliation marks it `delete_failed` with a short `last_error` so the user can retry cleanup; a `delete_ready` session stays `delete_ready` across restarts.

- **Activity streaming semantics (server):**
  - Activity frames are produced from DeepSeek Harness session events forwarded as they arrive: committed `assistant/message` embedded compact stream `reasoning-chunks` → `thinking_delta` (per chunk) then `thinking_end` per step; `tool/call` → `tool_call`; `tool/result` → `tool_result`; `assistant/message` `text-chunks` → `assistant_delta` (existing behavior).
  - The Harness SDK forwards committed session events (not a token-live stream), so thinking chunks may arrive as a burst when a step's model response settles, while `tool_call` arrives when the call is dispatched and `tool_result` when it completes. Ordering follows Harness event order: `tool_call` always precedes its matching `tool_result`, and every activity frame for a turn precedes that turn's `turn_finished`.
  - `step` is the Harness step number within the turn (integer; clients treat it as opaque grouping metadata). Activity frames must not be persisted to the database or `GET /api/sessions/{id}/messages`; they are live-only like `assistant_delta`.
  - Servers must bound/truncate `arguments` (4000 chars) and `summary` (1000 chars) and redact known secrets (API keys, internal/worker tokens, credentials) before broadcasting; a tool result summary may be truncated or reduced to a safe textual digest.
  - Clients must tolerate missing/partial activity frames (e.g. harness emits none, a reconnect misses earlier frames) and never fail the turn because of them.

- **Activity UI behavior (console):**
  - Render each active turn's activity in arrival order inside an expandable per-turn activity panel above the final assistant answer: thinking text segments and tool-call rows.
  - While a thinking segment is streaming (`thinking_delta` received, before `thinking_end`/next phase/turn end), show it expanded by default with a streaming indicator. On `thinking_end` (or when the segment is superseded by the next phase), collapse that thinking segment by default to a one-line summary (e.g. `思考过程 · 展开`), still expandable by click.
  - Each `tool_call` shows a running/expanded row by default (tool `name` + short argument preview). On `tool_result`, collapse that row by default to a one-line summary showing `name`, success/error status, and a short result snippet; errors are visibly marked (`is_error: true`).
  - While the turn is `generating`, the per-turn activity panel is expanded by default and updates live (auto-scroll to newest activity). On `turn_finished` (any outcome), the whole per-turn activity panel auto-collapses by default to a compact summary line (e.g. `思考与工具调用 · N 次工具调用 · 展开`), leaving the final assistant answer (or error) as the main visible content.
  - Users can manually expand/collapse the panel or individual items at any time; a manual toggle is respected until the next turn. A turn with no activity frames renders no activity panel (no empty placeholder).

- **Deletion UI behavior (console):**
  - Each session exposes a delete action (e.g. sidebar/header control) that starts staged cleanup (`POST /api/sessions/{id}/delete`). When the session is `queued`/`generating`/`publishing`, show a clear conflict message from the `409` response instead of deleting; when `deleting`, starting again is refused but progress stays visible; when `delete_ready`/`delete_failed`, opening the deletion dialog shows the current state (final confirm enabled only for `delete_ready`; retry for `delete_failed`).
  - Show a real-time **flowchart** dialog/panel for the deletion with the three fixed ordered steps in order (`take_site_offline` → `clean_files` → `remove_config`) connected as a flow (nodes + connectors/arrows) and a per-step node state: `pending` (dim), `active` (spinner/pulse + current label), `done` (✓), `error` (✗ + short error message). Drive it live from `delete_progress`, `session`, and `status` frames. `delete_progress` is live-only and is NOT replayed on connect/reconnect/open; when the client has no `delete_progress` snapshot for the current cleanup, fall back deterministically from `session.status`:
    - `delete_ready`: derive all three steps as `done` (cleanup complete).
    - `deleting`: show a generic "Deleting…" active state with all steps `pending` (do not invent per-step progress) until the next `delete_progress` frame arrives; then render its step states.
    - `delete_failed`: show a failed banner using `session.last_error` with steps in a neutral/pending "unknown" state (the failing step id is not stored outside transient `delete_progress`); enable Retry and keep final delete disabled. Once a `delete_progress` from the current attempt has been received, show its `error` step/message instead.
  - While `deleting`: disable chat composer, publish, and starting another cleanup; show "Deleting…" status and step progress; if the user switches session/panel, the session list keeps showing `Deleting` status.
  - When `delete_ready`: all three steps show `done` (from the snapshot or derived from status), the dialog shows cleanup-complete confirmation and enables the final **"Final cleanup / Delete session"** button (the only action that calls `DELETE /api/sessions/{id}`). The final button must be disabled/hidden for every other status.
  - On `delete_failed`: when a current-attempt `delete_progress` snapshot was received, the failing step is marked `error` with its message; without a snapshot, use the `session.last_error` failed banner fallback above. Show Retry (calls `POST /api/sessions/{id}/delete` again) and keep the final delete button disabled.
  - On final `DELETE` success (`204` or `session_deleted` frame): close the dialog, remove the session from the sidebar/state, and navigate to the welcome screen or another remaining session. If `DELETE` returns `404` (already deleted) remove it locally; if `409 cleanup_required` refresh session state; on `500`/network error show a clear error and keep the session (allow retry).
  - Confirmation safeguards: starting staged cleanup and clicking final delete are distinct explicit actions; final delete is never auto-triggered on cleanup completion.

### POST /api/sessions/{id}/publish

- Purpose: manually build the session's `app/` site and publish it to its public URL.
- Auth: none.
- Request: no body.
- Preconditions: session exists; session status must be `idle` or `failed`; no other session's publish build is running (global publish limit 1). Sessions in `deleting`, `delete_ready`, or `delete_failed` reject publish with `409 session_deleting`.
- Behavior: sets session `status` to `publishing`, clears `last_error`, returns `202` immediately, and runs the build asynchronously: the backend API calls the internal worker to run `pnpm install --frozen-lockfile && pnpm build` as the session uid in `workspaces/<id>/app/` with a bounded timeout (e.g. 300s; logs under `workspaces/<id>/logs/`). On success the worker copies `dist/` into `staging/<id>/`; the backend API verifies `index.html`, atomically replaces `published/<id>/` with the staging snapshot (previous snapshot stays readable until the swap), writes `publish.json` (including `version`), updates the session (`published_url`, `published_at`, `status: "idle"`, `last_error: null`), and broadcasts frames per the WebSocket section. On failure the previous `published/<id>/` and `publish.json` remain untouched; session `status` becomes `failed` with a build error summary in `last_error`.
- Success response:
  - Status: `202`
  - Body: updated Session object (with `status: "publishing"`).
- Error responses:
  - `404 session_not_found`
  - `409 turn_in_progress` — session status is `queued` or `generating`.
  - `409 publish_in_progress` — session status is already `publishing`.
  - `409 publish_busy` — another session's publish build is currently running (retry after it finishes).
  - `409 session_deleting` — session status is `deleting`, `delete_ready`, or `delete_failed`.
  - `500 internal_error`.
- Acceptance example:
  - After a completed turn, `POST /api/sessions/{id}/publish` → `202` with `status: "publishing"`.
  - Poll `GET /api/sessions/{id}` → eventually `status: "idle"`, `published_url: "https://atoms.treezh.com/p/<id>/"`, `published_at` set.
  - `GET https://atoms.treezh.com/p/<id>/` returns the built Vite + React site.

### POST /api/sessions/{id}/delete

- Purpose: start (or retry) the staged deletion cleanup for a session: take its website offline, clean related files, and remove publication configuration/metadata. The session row and messages remain until the final `DELETE /api/sessions/{id}` confirmation.
- Auth: none.
- Request: no body.
- Preconditions: session exists; `status` must be `idle`, `failed`, or `delete_failed`.
- Behavior: sets `status` to `deleting`, clears `last_error`, bumps `updated_at`, returns `202` immediately with the updated Session, and runs the cleanup steps asynchronously in this fixed order (missing paths/files count as success, making every step idempotent):
  1. `take_site_offline` (label `"Take website offline"`): remove `data/published/<id>/` so `https://atoms.treezh.com/p/<id>/` returns `404` (no-op if never published). The site must be offline before files are removed. This step does not change DB publication fields: the Session still carries its previous `published_url`/`published_at` during `deleting` and if a later step fails (`delete_failed`).
  2. `clean_files` (label `"Clean session files"`): remove `data/workspaces/<id>/` (including `app/`, `.dsh-home/`, `requirements.md`, `publish.json`, `logs/`), `data/staging/<id>/`, publish backups `data/staging/.publish-backups/<id>.json` and temp siblings `data/staging/.publish-backups/.<id>.json.tmp-*`, and stale published-swap siblings `data/published/.<id>.old-*`. No session files may remain after this step.
  3. `remove_config` (label `"Remove publication config"`): DB metadata only — set `published_url` and `published_at` to `null` and `last_error` to `null`; no separate publish-records table exists and files/backups are already handled in step 2. The session row and its messages are retained for the final confirmation.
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
- Auth: none.
- Request: no body.
- Preconditions: session exists; `status` must be `delete_ready`.
- Behavior: before committing, remove any residual session files best-effort as an idempotent safety check (same artifact paths as cleanup steps; missing = success); if residual file removal fails, return `500 internal_error` and keep the session `delete_ready` (do not delete the DB row). Then delete the session row and its messages rows in one transaction (messages cascade). Broadcast `{"type":"session_deleted","session_id":"<id>"}` once to all clients connected to that session and wait for the frame to be flushed/enqueued to every connection before closing that session's WebSockets (the frame must not be lost to the close race); then clean up that session's hub connections. Subsequent `GET /api/sessions/{id}` and `GET /api/sessions/{id}/messages` return `404 session_not_found`, the session is absent from `GET /api/sessions`, and `/p/<id>/` remains `404`.
- Success response:
  - Status: `204` (no body).
- Error responses:
  - `404 session_not_found`
  - `409 delete_in_progress` — staged cleanup is still running (`status: deleting`).
  - `409 cleanup_required` — staged cleanup has not completed (status is anything other than `delete_ready`/`deleting`, e.g. `idle`, `failed`, `generating`, `delete_failed`).
  - `500 internal_error`.
- Acceptance example:
  - `DELETE /api/sessions/{id}` while `delete_ready` → `204`; `GET /api/sessions/{id}` → `404`; session gone from `GET /api/sessions`.

## Concurrency and limits

- At most 3 concurrent generation turns across all sessions; the number of sessions is unlimited. One active turn per session.
- At most 1 publish build at a time across all sessions (`409 publish_busy` for others).
- Turns and publish never run together for the same session; overlapping requests get `409` as defined above. Staged deletion cleanup requires the session to be `idle`/`failed`/`delete_failed` (no active turn or publish) and is serialized per session; `delete_ready`/`deleting`/`delete_failed` sessions reject chat and publish with `session_deleting`.
- No auth/accounts; session UUID is the capability token. The console is served at the same origin; no cross-origin access is required.
- Publishing is manual only; there is no auto-publish on turn end.
- `POST /api/sessions/{id}/delete` is allowed while another session's publish build is running (there is no global cleanup limit); conflict checks for turn/publish/delete are per-session status checks before any global `publish_busy` check. `cancel` on a `deleting`/`delete_ready`/`delete_failed` session is a no-op (no active turn). The `status` WS frame carries any Session status, including the deletion statuses.
- `GET /api/sessions` continues to list `deleting`/`delete_ready`/`delete_failed` sessions (until the final `DELETE`) with their `status`, and `GET /api/sessions/{id}/messages` continues to return retained messages until final deletion (404 afterwards); the sidebar should show these states (`Deleting`, `Ready to delete`, `Delete failed`).
