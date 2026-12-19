# atoms-demo frontend

React console for `atoms-demo`, an Atoms-style AI app builder. The console lets a user
create a session, chat with the Atoms agent while it builds a Vite + React site, watch
live status and streaming output, and manually publish the site to a public URL. There
are no accounts or login screens: the session UUID is the capability token and the
console talks to the same-origin `/api` contract.

The HTTP and WebSocket interface is defined by [`docs/API_CONTRACT.md`](../docs/API_CONTRACT.md);
the technical baseline is [`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md).

## What the console does

- **Session sidebar** — loads `GET /api/sessions` on mount, shows each session's title,
  status (`idle`, `queued`, `generating`, `awaiting_plan` shown as **Plan ready**,
  `publishing`, `failed`, `deleting`, `delete_ready`, `delete_failed`), a published-link
  indicator and a per-session delete control, and opens the selected chat. "New session"
  creates a session with `POST /api/sessions` (`{}`) and opens it. Loading skeletons, an
  empty state, and an error state with Retry are included. The list refreshes on window
  focus/visibility and polls while any session is active
  (`queued`/`generating`/`publishing`/`deleting`; `awaiting_plan` is non-active).
  The sidebar shows the retained count against the session limit (e.g. `Sessions 3/10`,
  from `GET /api/sessions` `{sessions, limit}`, falling back to `10` for older responses).
  At the limit, **New session** stays focusable with `aria-disabled`/description state and
  shows `Session limit reached (10). Delete a session before creating a new one.` without
  calling `POST /api/sessions` or navigating away; `409 session_limit_reached` shows the
  same guidance and refreshes the list. Every retained status (`deleting`,
  `delete_ready`, `delete_failed`) counts until the final `DELETE` succeeds.
- **Live chat** — loads session state, message history and persisted turn history
  (`GET /api/sessions/{id}/turns`), then connects to WebSocket
  `/api/sessions/{id}/ws` (derived from the page origin and API base). It handles
  `ready`, `user_message` (including `turn_kind`), `session`, `status`,
  `assistant_delta`, `thinking_delta`, `thinking_end`, `tool_call`, `tool_result`,
  `progress`, `plan`, `activity_snapshot`, `assistant_message`, `turn_finished`,
  `published`, `delete_progress`, `session_deleted` and `error` frames, and renders
  history plus live messages in order without duplicates. It shows streaming assistant
  text, supports best-effort Cancel while a turn is active, and reconnects with bounded
  backoff (1s → 2s → 4s, capped) while re-fetching session, messages and turns to
  recover missed state. Messages, plans, progress and activity are strictly validated
  (normalized plain-text bounds in Unicode code points, plan/step id and uniqueness
  rules, activity item bounds/200-item cap, malformed/unknown/stale frames ignored) and
  tracked per `turn_id` with monotonic `seq`; `Message.turn_id` associates persisted
  messages with turns while legacy messages without `turn_id` still render (legacy
  fallback only pairs unassigned messages). Session switches use a per-session in-memory
  cache so plan cards, progress cards and Technical details for other sessions are
  preserved; switching back shows the cache immediately and then refreshes session,
  messages and turns (latest persisted history wins, active WS snapshot/live frames
  override). Concurrent focus/visibility refreshes are request-sequence guarded so
  older out-of-order responses cannot overwrite newer hydrated state. Window
  focus/visibility and reconnect also refresh turns for the selected session, and only
  the selected session keeps a WebSocket. `session_deleted`, final deletion, or a
  `404 session_not_found` on load/reconnect/refresh clears that session's cache and
  state, removes it from the sidebar, and never reconnects.
- **Friendly progress card** — each live turn shows a primary user-friendly **Progress
  card** in the chat flow (after the user message, above Technical details and above the
  final assistant answer): title, optional detail, ordered plan checklist/stepper
  (`pending` dim, `in_progress` spinner/highlight current, `done` ✓), and an overall
  running indicator with a client-side elapsed timer. The timer starts from the turn's
  user-message accepted time (or persisted user message `created_at` after reload),
  never from `progress.updated_at`, and reconnect snapshots do not reset it. Before the
  first progress frame a friendly queued/generating placeholder updates in place; done,
  error and cancelled states are distinct, keep the latest server plan unchanged, stop
  spinners, and never fake ✓ marks for pending/in-progress steps. Finished cards remain
  attached per turn on the live page; historical reloads without a snapshot fabricate no
  card. The card is plain-text safe, responsive, uses a polite `aria-live` region for
  title/detail/stage changes only (not timer or checklist ticks), and shows an
  accessible `role="timer"` elapsed indicator. The Progress card (or its queued/generating
  placeholder) is the only waiting indicator: there is no standalone "…"/typing bubble
  below it in any phase (queued, generating, done, error, cancelled), while streaming
  assistant text still renders normally.
- **Plan-first approval flow** — each chat turn renders in order: that turn's user
  message (normal or the approval message `Approve plan: <title>`), its Progress card,
  its **Plan card** (planning turns with a plan), Technical details (only when the global
  switch is on), and the final assistant answer. Grouping uses `Message.turn_id` /
  WS `turn_id` with legacy fallback. The Plan card shows title, summary, numbered steps
  (1–8, step title + optional detail) and a `Pending` / `Approved` / `Superseded` status
  badge, all as plain text with accessible heading/ordered-list semantics and responsive
  wrapping. When a plan is current pending and session status is `awaiting_plan`, the card
  shows **Start implementation** (`POST /api/sessions/{id}/plans/{plan_id}/approve`,
  body-less) and **Modify plan** buttons: Start disables both buttons with small pending
  feedback while in flight, handles the `plan` approved frame + approval user message +
  execution turn progress/answer, and on 404/409/500/network errors shows a clear mapped
  message, refreshes session/turns, and ensures stale approve buttons are no longer
  enabled. Pending plans during an active planning turn or legacy pending plans on a
  non-`awaiting_plan` session show a historical/disabled state with no active buttons;
  approved/superseded plans are immutable historical cards with no buttons. Modify plan
  focuses (and scrolls to) the composer with the `Describe changes to the plan…` hint/
  placeholder; sending a normal message starts a new planning turn, the old pending plan
  is marked superseded by its frame, and the new plan card appears. `awaiting_plan`
  sessions show a **Plan ready** badge in sidebar/header, keep the composer enabled for
  revisions, keep Delete allowed (staged cleanup supersedes the pending plan and removes
  active buttons during `deleting`/`delete_ready`/`delete_failed`), and render Publish as
  disabled with the explanation that the plan must be approved first (the `plan_pending`
  409 error is also mapped if it races). The `plan` frame snapshot after reconnect/ready
  and persisted `Turn.plan` restore pending cards and enabled buttons on reload/switch.
- **Technical details (per-turn activity)** — visibility is controlled by an accessible
  global **Technical details** switch in the chat header (`role="switch"`,
  `aria-checked`, keyboard Space/Enter, visible label and focus ring, responsive on
  mobile). The switch defaults **off** when no preference is saved; only its global
  on/off state is persisted in `localStorage` under
  `atoms.console.show-technical-details` (`"true"`/`"false"`, invalid/corrupt values fall
  back off) and survives session switching and reloads. While off, all per-turn
  Technical details panels are hidden entirely (live and historical) with no placeholder
  or layout gap, while activity collection/caching/hydration keeps running unchanged.
  When on, each turn with activity renders its own expandable **Technical details** panel
  with a compact count summary, driven by live activity frames for the active turn and by
  persisted `Turn.activity` from `GET /turns` for historical/finished turns (restored
  after reload and session switching). Panels are collapsed by default in every state,
  update live in the background and never auto-expand while generating; manual panel/item
  toggles are respected per turn through `turn_finished`, preserved in the per-session
  cache across session switches and across toggling the global switch, and start
  collapsed for each new turn (they reset on full reload). An active `activity_snapshot`
  replaces that turn's live activity and then subsequent frames merge without
  duplicates: thinking items are keyed by `(turn_id, step)` and appended in place
  (frozen after 8000 code points, ignoring further deltas), `thinking_end` finishes a
  segment, `tool_call` upserts by `call_id`, and `tool_result` updates the matching row
  or renders standalone when orphaned. Persisted snapshot thinking rows render ended/
  collapsed without a streaming indicator; unmatched persisted `tool_call` rows render
  neutral (`name` + argument preview + `Activity truncated`) with no running spinner; a
  `truncated: true` flag shows a small truncated note. Live frames after a truncated
  snapshot still render in memory, and stale `GET /turns` responses started before a
  snapshot/progress/plan frame are ignored. Persisted empty/whitespace tool names
  normalize to `unknown`, matching live frame and orphan-row handling.
  `report_progress` / `propose_plan` control tools are filtered out of both live frames
  and hydrated history. Toggles are real
  accessible buttons with `aria-expanded`/`aria-controls`, keyboard support and a polite
  live status; activity frames never enter the message history.
- **Staged session deletion** — the sidebar row and chat header expose an accessible
  delete action (`Delete session <title>`). Starting cleanup calls
  `POST /api/sessions/{id}/delete` (no body) and opens an accessible modal flowchart
  dialog showing the fixed ordered steps (`take_site_offline` → `clean_files` →
  `remove_config`) as connected nodes with `pending` / `active` / `done` / `error` states
  updating live from `delete_progress` (server-supplied labels preserved). Without a
  transient snapshot (for example after reconnect/open), the dialog derives its view
  deterministically from session status: `delete_ready` shows all steps done, `deleting`
  shows a generic active "Deleting…" state with pending steps, and `delete_failed` shows
  a banner from `session.last_error` with neutral/pending steps. `delete_failed` offers
  Retry cleanup (`POST /delete` again, resetting the prior snapshot); the distinct
  **Final cleanup / Delete session** button is enabled only when the session status is
  `delete_ready` and is never auto-triggered. It calls `DELETE /api/sessions/{id}` and
  removes/navigates on `204`, WS `session_deleted`, or `404`; `409 cleanup_required`
  refreshes state, `409 delete_in_progress` keeps the dialog progressing, and
  `500`/network errors keep the session and allow retry. When the dialog targets a
  non-selected session, a dedicated WebSocket subscription streams that session's
  deletion frames (and refreshes/falls back on reconnect) without changing the selected
  chat; stale/contradictory delete frames are ignored and ready/failed fallbacks stay
  status-driven. Conflicts on the start call (`turn_in_progress`, `publish_in_progress`,
  `delete_in_progress`, `cleanup_already_complete`) show clear messages; chat, publish
  and starting another cleanup are disabled while the session is in a deletion status.
- **Manual publish** — Publish is available when the session is `idle` or `failed`
  (and is shown disabled with an explanation while `awaiting_plan`), calls
  `POST /api/sessions/{id}/publish` (no body), shows `publishing` feedback, and surfaces
  the published URL as an external link (`target="_blank"`, `rel="noopener noreferrer"`)
  with a Copy button (clipboard failure is handled gracefully). REST errors
  (`turn_in_progress`, `publish_in_progress`, `publish_busy`, `plan_pending`,
  `session_not_found`, `invalid_request`, `internal_error`, network failures) map to
  clear messages without losing the chat; failed status shows `last_error` and keeps the
  previous published URL visible.
- **Responsive UI** — desktop sidebar + chat, and a mobile drawer for sessions with focus
  move/trap/restore, Escape/overlay close and ARIA wiring; the delete flowchart dialog is
  a scrollable, viewport-fitting modal with focus trap/restore, Escape/overlay close and
  `role="dialog"`/`aria-modal` labelling. Mobile-visible list/create error banners appear
  in the main area (desktop keeps them in the sidebar). Includes
  an empty-console welcome screen, an empty-session welcome inside chat, loading
  skeletons, accessible labels/buttons, `aria-live` status/errors, visible focus states,
  Enter-to-send / Shift+Enter newline composer, and Atoms branding. No external network
  assets/fonts, analytics, or secrets are used.

## Tech stack

- React 19 + React Compiler, Vite 8, TypeScript 7
- Tailwind CSS 4 + shadcn/ui Base primitives (`src/UI/Base`)
- React Router 8 (client-side memory/browser router)
- Local hooks + a pure reducer for console state (no global store needed)
- Vitest 5 + Testing Library (Node and Chromium browser projects), Playwright Chromium
- MSW 3 REST handlers + a fake `WebSocket` test harness, Biome

## Template adaptations

This app was seeded from the `marcoturi/react-redux-boilerplate` template (v2.0.34) and
has been adapted to the atoms-demo console:

- Replaced the template demo pages, slices, header and mocks (Home/Subscriptions demo,
  Subscriptions/User/Settings features, "Hello Marco T." widget, navigation menu,
  template MSW handlers and tests) and removed the template Cucumber/Playwright E2E demo
  and its scripts.
- Removed the template Redux store/settings persistence and Sentry wiring; the console
  uses the contract REST endpoints, WebSocket, local state/reducer hooks, and no
  third-party telemetry. Reusable Tailwind/shadcn base primitives remain in `src/UI`.
- Replaced the Vite template favicon with Atoms branding.
- Added the console implementation, MSW session handlers, fake WebSocket harness, unit +
  browser tests, and updated env/README docs.

Template origin/license: [`marcoturi/react-redux-boilerplate`](https://github.com/marcoturi/react-redux-boilerplate)
v2.0.34, MIT, preserved in [`LICENSE`](./LICENSE).

## Requirements

- Node.js 26.x (`.nvmrc`)
- pnpm 12.x (pinned in `package.json` `packageManager`)

`pnpm install` fails on other Node/pnpm majors because `engines` is enforced by
`engineStrict` in `pnpm-workspace.yaml`.

## Setup

```bash
pnpm install
pnpm create:env                              # optional: creates .env from .env.example
pnpm exec playwright install chromium        # Chromium for Vitest browser tests
pnpm dev                                     # http://localhost:5173
```

Never commit `.env`; it is ignored by `.gitignore`. `.env` is optional for the console:
the API base defaults to `/api` without it.

### Environment variables

| Variable         | Required | Description                                                                                                                                      |
| ---------------- | -------- | ------------------------------------------------------------------------------------------------------------------------------------------------ |
| `VITE_API_URL`   | No       | Non-secret API base, inlined at build time. Defaults to `/api` (same-origin).                                                                    |
| `DEV_API_TARGET` | No       | Dev-server-only target for the `/api` HTTP + WebSocket proxy in `pnpm dev` (default `http://127.0.0.1:8000`). Not inlined into the client build. |

The WebSocket URL is derived from the page origin and API base: for a relative `/api` it
is `${ws|wss}://<location.host>/api/sessions/<id>/ws`; an absolute `http(s)` API base is
converted to `ws(s)` with `/sessions/<id>/ws` appended. No localhost URL is hardcoded in
the client.

- **Chat | Data tabs and website data viewer** — the main right pane has accessible
  top-level **Chat** (default) and **Data** tabs (`role="tablist"`/`tab`/`tabpanel`,
  `aria-selected`, `aria-controls`, roving tabindex, Left/Right arrows with wrap, Home/End,
  Enter/Space activation). Tab selection lives in `ConsolePage` state for the page
  session: it persists across session switches, is never written to `localStorage`, and
  resets to Chat on full reload, welcome/no selected session, and when the selected
  session is deleted (`session_deleted`, 404 or final delete). Switching to Data keeps
  the selected session's single WebSocket/chat state alive, and chat/progress/plan/activity
  updates continue in the background; switching back preserves messages, hydrated
  progress/plans, Technical details state/panels and the composer draft. The header
  (status, Technical details switch, Publish, Delete) remains available on both tabs.
  The **Data** tab loads `GET /api/sessions/{id}/data` (optional validated `collection`
  slug and `limit` 1–500; strict response validation; 400/404/500/network/abort mapping),
  re-fetches on open/session switch/manual **Refresh**/visibility return, and auto-refreshes
  about every 5 seconds only while the Data tab is mounted, the session exists and
  `document.visibilityState === "visible"`. Requests are abortable and
  generation-guarded so stale responses never overwrite newer data; leaving the tab,
  switching sessions or unmounting aborts in-flight requests and stops polling. A
  `404 session_not_found` or `session_deleted` stops polling, clears data and routes
  through the existing deletion cleanup to Chat/welcome. The header distinguishes the
  active filter's **matching** count (`total_records`, e.g. `12 matching records in
  submissions`) from the **all-collections** summary (sum of collection `record_count`,
  e.g. `34 total across all collections`), and shows a manual Refresh button with
  loading state, last-updated time, auto-refresh hint (`Refreshes every 5s` / paused while
  hidden / stopped), and a truncated note (`Showing latest N of M records` or
  `... matching records`) when `truncated` is true. The collection selector defaults to
  **All collections**, lists each collection with count and size, filters through
  `?collection=<slug>`, resets to All on session switch, and falls back to All if the
  selected collection disappears. Within the same session, the selected collection
  filter and expanded record rows persist across Chat↔Data switches while the panel
  still re-fetches data on returning to Data (as required by the contract); both reset
  on session switch or reload. Records render in server (newest-first) order:
  desktop shows a table with the first 8 unique data keys in deterministic first-seen
  order, a Submitted column, a collection badge/column when multiple collections are
  shown, and an expandable Details row for nested objects/arrays or keys beyond the 8
  columns; narrow/mobile screens (`< 768px` via `matchMedia`) render stacked cards with
  all fields. The desktop table lives in its own horizontal-scroll container with
  minimum column widths, nowrap headers/collection chips, single-line ellipsized value
  previews (full value via `title`/Show full), and sticky expanded JSON so page layout
  never overflows. Values are plain text only (no HTML/Markdown injection), long values
  are ellipsized with an accessible Show full/less toggle, nested/extra JSON is
  pretty-printed plain text in an accessible disclosure, and raw filesystem paths are
  never shown. States
  include loading skeleton, `No data yet` empty state with a hint about published-site
  form submissions, error with Retry (last good data preserved during refresh), and a
  read-only view with no record edit/delete controls. Mock `GET /data` support lives in
  `src/mocks/handlers/sessions.ts` (seeded via `seedMockSession({ data })`, defaults to
  empty data and supports `collection`/`limit` query handling and 404 fixtures).

## Commands

| Command              | Description                                                              |
| -------------------- | ------------------------------------------------------------------------ |
| `pnpm dev`           | Start the Vite dev server with HMR (proxies `/api` to the local backend) |
| `pnpm build`         | Type-check + production build (output in `dist/`)                        |
| `pnpm preview`       | Preview the production build locally                                     |
| `pnpm check`         | Biome lint/format check + TypeScript type check                          |
| `pnpm check:fix`     | Auto-fix Biome issues, then type-check                                   |
| `pnpm check:ci`      | `pnpm check` with Biome annotations / CI formatting                      |
| `pnpm format`        | Format all files with Biome                                              |
| `pnpm lint`          | Lint all files with Biome (`pnpm lint:fix` applies fixes)                |
| `pnpm type:check`    | TypeScript type check only                                               |
| `pnpm test`          | Run unit and browser component tests (Vitest)                            |
| `pnpm test:coverage` | Run tests with V8 coverage and thresholds                                |

## Local development and deployment

In production the console is served as static `dist/` files on the same public origin as
the API, and the reverse proxy routes `/api` (including WebSocket upgrade) to the
backend. `pnpm dev` proxies `/api` HTTP requests and WebSocket upgrades to
`DEV_API_TARGET` (default `http://127.0.0.1:8000`, matching the backend README) so the
browser still talks to the same-origin `/api` base without CORS.

## Testing and mocking notes

- `pnpm test` runs two Vitest projects: `unit` (`src/**/*.spec.ts`, Node environment) for
  pure logic/URLs/error mapping/reducer/API client tests, and `browser`
  (`src/**/*.spec.tsx`, headless Chromium via Playwright) for component/integration tests.
  Install Chromium once with `pnpm exec playwright install chromium`.
- REST is mocked with MSW 3 handlers (`src/mocks/handlers/sessions.ts`) through the
  browser service worker in tests; the defaults include `GET /turns` (empty history by
  default, seeded via `seedMockSession`) and `POST /plans/{plan_id}/approve`. Tests
  override handlers per scenario to return fixtures, 409/500 envelopes, deferred
  responses, etc. No real backend is required.
- WebSocket behavior is tested deterministically with `MockWebSocket`
  (`src/test/mock-websocket.ts`), a fake `WebSocket` installed with `vi.stubGlobal` that
  records sent frames and lets tests emit contract frames (including bursts via
  `emitMany`/`emitFrames`), simulate server closes, and assert reconnect/cleanup
  behavior. `src/test/fixtures.ts` includes helpers for the live activity frames
  (`makeThinkingDelta`, `makeThinkingEnd`, `makeToolCall`, `makeToolResult`), and
  `Activity.spec.tsx` covers the streaming/collapse/manual-override/reconnect UX.
- Shared fixtures and helpers live in `src/test/fixtures.ts` and
  `src/test/console-test-utils.tsx`; reconnect/polling timings are mocked to small values
  in reconnect tests. Deletion fixtures (`makeDeleteProgress`,
  `makeDeleteProgressFrame`, `makeSessionDeletedFrame`) support
  `DeleteDialog.spec.tsx`, which covers the live flowchart, final-button gating, conflict
  paths, Retry, dialog close/reopen/switch, removal/navigation, reconnect fallback,
  focus/ARIA/keyboard and mobile drawer delete affordance.

## Structure

```text
src/
├── main.tsx                 → entry point (router, styles, preload error handling)
├── AppProvider.tsx          → router provider
├── assets/images/logo.svg   → Atoms favicon
├── features/console/
│   ├── api.ts, errors.ts, frames.ts, urls.ts, timing.ts, types.ts, data.ts
│   ├── deletion.ts          → deletion view/fallback derivation helpers
│   ├── chat-state.ts        → pure chat/WebSocket frame reducer
│   ├── sessions-state.ts    → pure session list helpers
│   ├── useSessions.ts       → session list/create/poll/focus hook
│   ├── useSessionChat.ts    → session load/WebSocket/reconnect/publish hook
│   ├── useSessionData.ts    → Data tab fetch/auto-refresh/abort hook
│   └── components/          → ConsolePage, SessionSidebar, ChatView, DataPanel, Composer, PublishPanel, DeleteDialog…
├── routes/                  → `/` console and `*` NotFound route
├── mocks/                   → MSW handlers, browser worker
├── shared/                  → config env, preload error helper
├── UI/                      → shadcn/ui Base, Elements (Container, ErrorFallback, Text)
└── test/                    → Vitest setup, render helpers, MSW unhandled check, mock WebSocket, fixtures
```

Frontend changes in this repository are verified with `pnpm check`, `pnpm test`,
`pnpm build`, and a real browser check of affected flows (there is no CI pipeline).

## License

MIT. See [`LICENSE`](./LICENSE).
