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
  status (`idle`, `queued`, `generating`, `publishing`, `failed`, `deleting`,
  `delete_ready`, `delete_failed`), a published-link indicator and a per-session delete
  control, and opens the selected chat. "New session" creates a session with
  `POST /api/sessions` (`{}`) and opens it. Loading skeletons, an empty state, and an
  error state with Retry are included. The list refreshes on window focus/visibility and
  polls while any session is active (`queued`/`generating`/`publishing`/`deleting`).
- **Live chat** — loads session state and message history, then connects to
  WebSocket `/api/sessions/{id}/ws` (derived from the page origin and API base). It
  handles `ready`, `user_message`, `session`, `status`, `assistant_delta`,
  `thinking_delta`, `thinking_end`, `tool_call`, `tool_result`, `progress`,
  `assistant_message`, `turn_finished`, `published`, `delete_progress`,
  `session_deleted` and `error` frames, renders history + live messages in order
  without duplicates, shows streaming assistant text, supports best-effort Cancel while
  a turn is active, and reconnects with bounded backoff (1s → 2s → 4s, capped) while
  re-fetching session + messages to recover missed state. Progress frames are strictly
  validated (normalized plain-text bounds in Unicode code points, plan/id/status rules,
  malformed frames ignored) and tracked per `turn_id` with monotonic `seq`; after a
  reconnect `ready`, the active-turn snapshot is applied authoritatively. Session
  switches close the old socket and ignore stale events/loads; `session_deleted`
  removes that session's state and never reconnects.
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
- **Technical details (secondary live activity)** — visibility is controlled by an
  accessible global **Technical details** switch in the chat header (`role="switch"`,
  `aria-checked`, keyboard Space/Enter, visible label and focus ring, responsive on
  mobile). The switch defaults **off** when no preference is saved; only its global
  on/off state is persisted in `localStorage` under
  `atoms.console.show-technical-details` (`"true"`/`"false"`, invalid/corrupt values fall
  back off) and survives session switching and reloads. While off, all per-turn
  Technical details panels/sections are hidden entirely (live and finished) with no
  placeholder or layout gap, while activity frame collection/state/reconnect logic keeps
  running unchanged. When on, transient live-only thinking segments and tool calls
  render in arrival order above the final assistant answer inside the current/last-turn
  **Technical details** panel with a compact count summary. Per-turn Progress cards are
  retained on the live page, while Technical details remains a single current/last-turn
  raw activity slot: its rows clear on the next turn and on `ready`/reconnect (preserving
  existing #36 behavior), so earlier turns keep their Progress card but not their raw
  Technical details rows. The panel is collapsed by default in every state, updates live
  in the background and never auto-expands while generating; manual panel/item toggles
  are respected for that turn through `turn_finished`, are preserved while toggling the
  global switch in the same page session, and reset collapsed on the next turn. When
  manually expanded, thinking segments stream with an indicator, and running tool calls
  show their name + a safe single-line opaque `arguments` preview (never JSON-parsed).
  `thinking_end` (or the next non-thinking phase) collapses a thinking segment to a
  one-line summary; `tool_result` collapses a tool row to name, success/error status and
  a result snippet, visibly marking errors and safely rendering `summary` as plain text.
  Orphan `tool_result` frames create standalone rows (`name` falls back to `unknown`), and
  `report_progress` and `propose_plan` control calls are defensively filtered out.
  `ready`/reconnect clears transient activity, turns with no activity frames render no
  panel, and activity frames never enter the message history. Toggles are real accessible
  buttons with `aria-expanded`/`aria-controls`, keyboard support and a polite live
  status.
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
- **Manual publish** — Publish is available only when the session is `idle` or `failed`,
  calls `POST /api/sessions/{id}/publish` (no body), shows `publishing` feedback, and
  surfaces the published URL as an external link (`target="_blank"`,
  `rel="noopener noreferrer"`) with a Copy button (clipboard failure is handled
  gracefully). REST errors (`turn_in_progress`, `publish_in_progress`, `publish_busy`,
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
  browser service worker in tests; tests override handlers per scenario to return
  fixtures, 409/500 envelopes, deferred responses, etc. No real backend is required.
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
│   ├── api.ts, errors.ts, frames.ts, urls.ts, timing.ts, types.ts
│   ├── deletion.ts          → deletion view/fallback derivation helpers
│   ├── chat-state.ts        → pure chat/WebSocket frame reducer
│   ├── sessions-state.ts    → pure session list helpers
│   ├── useSessions.ts       → session list/create/poll/focus hook
│   ├── useSessionChat.ts    → session load/WebSocket/reconnect/publish hook
│   └── components/          → ConsolePage, SessionSidebar, ChatView, Composer, PublishPanel, DeleteDialog…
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
