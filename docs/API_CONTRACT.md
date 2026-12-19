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
- **Broadcast scope:** every session event frame (`user_message` echo, `status`, `session`, `assistant_delta`, `thinking_delta`, `thinking_end`, `tool_call`, `tool_result`, `progress`, `assistant_message`, `turn_finished`, `published`, `delete_progress`, `session_deleted`) is broadcast once to every client currently connected to this session (including the sender). A frame is never sent twice to the same connection. Events for other sessions are never sent on this connection.
- On connect, the server sends:
  ```json
  {"type": "ready", "session": {"id": "...", "status": "idle", "...": "..."}}
  ```
  If the session has an active turn (`queued` or `generating`) with a progress snapshot, the server then sends one `progress` frame with the current snapshot to that connection only (not re-broadcast to other clients; see Progress snapshot replay below).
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
      4. Initial derived `progress` frame for the assigned `turn_id` (`status: "running"`, `source: "derived"`, `stage: "analyzing"`, seq 1; when the turn is `queued`, a queued/waiting title; see Progress frames below)
    - When a `queued` turn later starts generating, after the existing `session` (status `generating`) and `status` (`generating`) frames, the server broadcasts a derived `progress` update for that `turn_id` (seq+1, `status: "running"`, `source: "derived"`, `stage: "analyzing"`, active/working title/detail) and updates the snapshot. A queued turn therefore never keeps a queue/waiting card while it is generating.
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
    - `{"type":"tool_call","turn_id":"<uuid>","step":<integer>,"call_id":"<string>","name":"<tool name>","arguments":"<string>"}` — emitted when the agent dispatches a tool call; `arguments` is the raw JSON string as produced by the model, bounded to 4000 characters with a `…[truncated]` marker when longer and sanitized (known secrets redacted); transient. Calls to the control meta-tool `report_progress` are not emitted as public `tool_call`/`tool_result` frames (see Agent progress reporting).
    - `{"type":"tool_result","turn_id":"<uuid>","step":<integer>,"call_id":"<string>","name":"<tool name>","is_error":<boolean>,"summary":"<string>"}` — emitted when the tool call settles; `summary` is a bounded (≤1000 chars) sanitized textual summary of the tool result, with secrets redacted; transient. `call_id` pairs it with its earlier `tool_call` on the same turn.
    - `{"type":"progress","session_id":"<id>","turn_id":"<uuid>","seq":<integer>,"progress":{"stage":"analyzing" | "planning" | "building" | "checking" | "wrapping_up","title":"<string>","detail":"<string>" | null,"plan":[{"id":"<string>","label":"<string>","status":"pending" | "in_progress" | "done"}],"status":"running" | "done" | "error" | "cancelled","source":"model" | "derived","updated_at":"<ISO 8601 UTC>"}}` — user-friendly progress snapshot for a turn; see Progress frames and snapshot replay. Transient (not persisted in DB/messages) except the active-turn in-memory snapshot replay on connect.
    - `{"type":"assistant_message","turn_id":"<uuid>","message": <assistant Message>}`
    - `{"type":"turn_finished","turn_id":"<uuid>","finish_reason":"completed" | "cancelled" | "error","error"?: {"code":"agent_error" | "model_error" | "timeout" | "internal_error","message":"<text>"}}`
    - `{"type":"status","session_id":"<id>","status":"<SessionStatus>"}` (any session status transition, including deletion statuses)
    - `{"type":"session","session": <Session>}` — also broadcast whenever any Session field changes (status, title, published fields, last_error, updated_at), so clients always have the latest snapshot.
    - `{"type":"delete_progress","session_id":"<id>","status":"deleting" | "delete_ready" | "delete_failed","steps":[{"id":"take_site_offline" | "clean_files" | "remove_config","label":"<human label>","status":"pending" | "active" | "done" | "error","error"?: "<short message>"}],"current_step":"<id>" | null,"error"?: {"step":"<id>","message":"<text>"}}` — staged deletion progress snapshot; `steps` is always the fixed ordered list below with stable server-supplied labels `"Take website offline"`, `"Clean session files"`, `"Remove publication config"`; `current_step` is the `active` step id while `deleting`, the failing step id when `delete_failed`, and `null` when `delete_ready`; the failing step carries a short `error` string and the top-level `error` is `{"step":"<failing id>","message":"<text>"}`; broadcast on cleanup start, on every step transition, and on completion/failure; retry resets all steps to `pending` then first step `active` (already-done steps from a failed attempt are re-run idempotently); transient (never persisted, never replayed on connect/reconnect).
    - `{"type":"session_deleted","session_id":"<id>"}` — broadcast to clients connected to that session after the final `DELETE` succeeds; clients remove the session from their state; the server may close that session's WebSocket connections after sending (clients must not reconnect).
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
  - Turn end: for every accepted turn (all finish paths: completed, cancelled running, queued-cancelled, queued-start failure, error, persistence failure), right before `turn_finished` the server broadcasts a final `progress` frame with `status` set from the outcome (`"done"` for `finish_reason: completed`, `"cancelled"` for cancelled, `"error"` for error), keeping the latest `stage`/`title`/`detail`/`plan`/`source` (and setting a short friendly title/detail if none exists); `updated_at` updated. No `progress` frames for that turn follow `turn_finished`. The final `progress` frame is sent for queued-then-cancelled turns too (`status:"cancelled"`).
  - Final-progress ordering acceptance examples:
    - Completed: `user_message` → `session` → `status: generating` → initial derived `progress` (running, seq 1) → optional model `progress` (running, source model, seq 2..n) → `assistant_message` → final `progress` (`status: "done"`) → `turn_finished` (`completed`) → `session`/`status` (`idle`).
    - Running cancel: accepted start frames as above → final `progress` (`status: "cancelled"`) → `turn_finished` (`cancelled`) → `session`/`status` (`idle`).
    - Queued cancel: `ready` → `user_message` → `session` → `status: queued` → initial derived `progress` (queued title, seq 1) → final `progress` (`status: "cancelled"`) → `turn_finished` (`cancelled`) → `session`/`status` (`idle`).
    - Queued → generating → completed: `ready` → `user_message` → `session` → `status: queued` → initial derived `progress` (queued/waiting title, seq 1) → later `session` (`generating`) → `status: generating` → derived working `progress` (seq 2, analyzing/working title) → optional model/derived updates → `assistant_message` → final `progress` (`status: "done"`) → `turn_finished` (`completed`) → `session`/`status` (`idle`).
    - Queued start failure: `ready` → queued frames/initial progress as above → `session`/`status: generating` → derived working `progress` (seq 2) → final `progress` (`status: "error"`) → `turn_finished` (`error`) → `session`/`status` (`failed`).
    - Error: accepted start frames as above → final `progress` (`status: "error"`) → `turn_finished` (`error`) → `session`/`status` (`failed`).
    - Reconnect while active: connect → `ready` (session `queued`/`generating`) → one `progress` snapshot frame (current seq, that connection only) → subsequent live `progress`/activity frames → final `progress` → `turn_finished`. Connect after finalize or after reload: `ready` (session `idle`/`failed`) and no final `progress` snapshot.
  - Snapshot replay: the server keeps an in-memory progress snapshot for the session's active turn (`queued` or `generating`). When a client connects (or reconnects) while a turn is active, the server sends the current snapshot as one `progress` frame after `ready`, to that new connection only (not re-broadcast to other connections).
    - Snapshot creation/update is atomic with the corresponding progress broadcast under the same per-session serialization/lock used for broadcasts. On connect, reading the snapshot, sending `ready`, and registering the connection are serialized with progress broadcasts so that a given `seq` is **never sent twice** to the same connection: an existing connection receives the broadcast; a connection registered during/after the snapshot read receives the snapshot once; the next broadcast has a higher `seq`. Clients still ignore stale/duplicate frames (`seq <= last`) defensively.
    - Finalization boundary: the final `progress` frame (terminal `status`) is broadcast to existing connections before `turn_finished`; the active snapshot is removed as part of the same serialized finalization step, before/alongside broadcasting the terminal `turn_finished` and the session's terminal `idle`/`failed` state. Invariant: a client whose `ready.session.status` is not an active turn status (`queued`/`generating`) never receives a progress snapshot; a client connecting while the session is `queued`/`generating` always receives the active snapshot exactly once after `ready` (and never a snapshot whose `status` is already terminal as a running snapshot). Connect/finalize race behavior is covered by tests.
    - Completed/cancelled/failed turns are not replayed after reconnect/reload, and progress is never stored in the DB or `GET /api/sessions/{id}/messages`. After an API restart mid-turn, existing turn reconciliation applies and there is no progress replay.
  - `progress` frames are transient live frames like activity frames; malformed/invalid `progress` frames must be ignored by clients without breaking the page.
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
- **Disconnect:** an accepted turn or publish continues to completion and is persisted. On reconnect the client recovers via `GET /api/sessions/{id}` and `GET /api/sessions/{id}/messages`; missed transient frames (`assistant_delta`, `thinking_delta`, `thinking_end`, `tool_call`, `tool_result`, `progress`) are not replayed except the single current active-turn `progress` snapshot sent after `ready` (as defined above), and `ready` carries the current session state. An active turn keeps emitting future progress/activity frames to the new connection.
- **Errors:** protocol/validation errors use `{"type":"error","code":"invalid_request" | "turn_in_progress" | "publish_in_progress" | "session_deleting" | "internal_error","message":"..."}` and keep the connection open unless the server explicitly closes it.
- **Staged deletion semantics:** after the final `DELETE`, the session row and its messages no longer exist; `GET /api/sessions/{id}` and `GET /api/sessions/{id}/messages` return `404 session_not_found`, and the public `/p/<id>/` URL returns `404` (it was already taken offline in the first cleanup step). If the API restarts while a session is `deleting`, startup reconciliation marks it `delete_failed` with a short `last_error` so the user can retry cleanup; a `delete_ready` session stays `delete_ready` across restarts.

- **Activity streaming semantics (server):**
  - Activity frames are produced from DeepSeek Harness session events forwarded as they arrive: committed `assistant/message` embedded compact stream `reasoning-chunks` → `thinking_delta` (per chunk) then `thinking_end` per step; `tool/call` → `tool_call`; `tool/result` → `tool_result`; `assistant/message` `text-chunks` → `assistant_delta` (existing behavior).
  - The Harness SDK forwards committed session events (not a token-live stream), so thinking chunks may arrive as a burst when a step's model response settles, while `tool_call` arrives when the call is dispatched and `tool_result` when it completes. Ordering follows Harness event order: `tool_call` always precedes its matching `tool_result`, and every activity frame for a turn precedes that turn's `turn_finished`.
  - `step` is the Harness step number within the turn (integer; clients treat it as opaque grouping metadata). Activity frames must not be persisted to the database or `GET /api/sessions/{id}/messages`; they are live-only like `assistant_delta`.
  - Servers must bound/truncate `arguments` (4000 chars) and `summary` (1000 chars) and redact known secrets (API keys, internal/worker tokens, credentials) before broadcasting; a tool result summary may be truncated or reduced to a safe textual digest.
  - Clients must tolerate missing/partial activity frames (e.g. harness emits none, a reconnect misses earlier frames) and never fail the turn because of them.

- **Activity UI behavior (console — secondary "Technical details"):**
  - Render each turn's raw thinking text segments and tool-call rows in arrival order inside an expandable per-turn **Technical details** panel (e.g. labelled "Technical details" / `思考与工具调用` with a compact count summary) below/inside the turn, above the final assistant answer.
  - The Technical details panel is **collapsed by default in every state** (while `queued`/`generating` and after `turn_finished`), updating live in the background and **never auto-expanding** while generating. Users can manually expand/collapse the panel or individual rows at any time; a manual toggle is respected for that turn (including through `turn_finished`) and resets to collapsed on the next turn. (This supersedes the earlier "expanded while generating" default; the friendly Progress card is now the primary live surface.)
  - Inside the panel, only when the user has manually opened it, thinking segments and tool-call rows keep their existing row behavior: a streaming thinking segment is shown expanded with a streaming indicator until `thinking_end`/next phase, then collapses to a one-line row; a running tool row shows `name` + short argument preview and collapses on `tool_result` to `name` + success/error status + short snippet (`is_error: true` visibly marked). Opening/closing the panel never triggers auto-collapse of rows on finish beyond these row rules; all bounds/sanitization/plain-text rendering rules stay in force.
  - A turn with no activity frames renders no Technical details panel (no empty placeholder); a turn with activity but no progress frame still renders the Technical details panel collapsed by default.

- **Progress UI behavior (console):**
  - Render a primary, user-friendly per-turn **Progress card** (in chat flow, above the final answer and above Technical details): heading from `progress.title`, optional `progress.detail`, and a checklist/stepper from `progress.plan` in order with per-item state `pending` (dim/upcoming), `in_progress` (spinner/highlight + current), `done` (✓); when `plan` is empty show the title/detail (and a working indicator while running) without inventing a checklist. Strings render as safe plain text (no HTML/Markdown injection); no raw server paths/secrets/commands.
  - While `progress.status === "running"`: show an animated working indicator and an elapsed-time indicator for the turn (client-side timer; accessible, not announced on every tick). Timer start reference is the turn's user-message accepted time (the client's own `user_message` frame/send time, or the persisted user message `created_at` after a full reload); `progress.updated_at` is not the start time and must not reset the timer. Reconnect snapshot replay in the same page session does not reset a running timer to 0. When `status === "done"` show a completed state (✓, e.g. "Done"); when `status === "error"` or `"cancelled"` show a clear stopped/error state (colors/text distinct; keep the existing turn error/cancel UI/banner for details). The card remains visible for the finished turn on the live page (per-turn, keyed by `turn_id`; new turn adds a new card; historical messages without a replayed progress snapshot show no fabricated progress card).
  - Final-plan consistency: the client never invents or rewrites plan item statuses; it keeps the latest `plan` received even when the overall `status` becomes `done`/`error`/`cancelled`. When overall status is not `running`, the overall state takes visual/accessible precedence: stop spinners/animations on any `in_progress` item, show its last known label/status neutrally, and do not fake ✓ completion marks for pending/in_progress items (e.g. cancelled/error card shows stopped state with the last checklist).
  - Before the first `progress` frame arrives for an accepted turn (or after reconnect before snapshot), if the session status is `queued`/`generating` with no card content yet, show a friendly placeholder card ("Working on your request…" / queued text) so the user never sees a blank progress area; update it in place when `progress` arrives. After reconnect while a turn is active, apply the server snapshot `progress` frame after `ready`; ignore stale/duplicate frames (`seq <= last` for the same turn), malformed frames, and progress for unknown/closed turns.
  - State/attachment: keep per-turn progress state keyed by `turn_id` (not a single global activity slot) so a finished turn's card stays attached to that turn when a new turn starts in the same page session; snapshot replay attaches the card to the active turn (rendered after the latest user message/above the current response) and stays attached when `assistant_message`/`turn_finished` arrive. `GET /api/sessions/{id}/messages` has no `turn_id`: after a full reload, only an active-turn snapshot produces a progress card; historical turns without a snapshot render no progress card (no guessing). Existing activity state remains separate from progress state and both reset/apply safely on `ready`.
  - Progress card updates are live (`aria-live="polite"` for title/detail/stage changes, not timer ticks), keyboard/screen-reader accessible, responsive/mobile-safe; existing publish/delete/composer/mobile flows stay unchanged. A turn with a progress card and no activity renders the card only; a turn with neither renders neither.
  - The Technical details panel remains the place for raw thinking/tool rows; `report_progress` calls never appear as tool rows.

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
