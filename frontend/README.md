# atoms-demo frontend

React console for `atoms-demo`, the Aether AI app builder. The console lets a signed-in
user create a session, chat with the Aether agent while it builds a Vite + React site,
watch live status and streaming output, and manually publish the site to a public URL.
It is gated by a simple single-file-account login (`/login`) backed by the same-origin
HttpOnly `atoms_session` cookie from the `/api` contract; the console never stores
credentials or session tokens in browser storage, URLs, or logs. Published public sites
under `/p/<id>/` remain unauthenticated.

The HTTP and WebSocket interface is defined by [`docs/API_CONTRACT.md`](../docs/API_CONTRACT.md);
the technical baseline is [`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md).

## What the console does

- **Login and auth gate** — `/login` is a public route with a minimal warm-neutral
  Aether entry page supporting a persistent **Chinese/English** toggle: default **Chinese
  (`zh`)**, toggle to English (`en`), stored only under `localStorage`
  `atoms.login.locale.v1` (values `zh`/`en`; missing/invalid values and blocked storage
  fall back to `zh`; no credentials/tokens stored). The accessible segmented toggle
  (`切换语言` / `Switch language`, `aria-pressed`, 44px targets, visible focus ring)
  updates all login copy, card/chips/footer/aria labels, inline error copy (structured
  error code/status/`Retry-After` kept so visible errors re-render on toggle),
  `document.documentElement.lang` (`zh-Hans`/`en`) and the document title (`登录 | Aether`
  / `Sign in | Aether`); redirects to the console/Admin restore the English/default
  console language and route title, and runtime-401 redirects re-apply the stored/default
  login locale. Chinese preserves the hero slogan 「好想法，值得一个真实的地址。」 with the
  English counter-line `Every idea deserves a real address.`; English translates the
  whole page (`Every idea deserves a real address.`, `Sign in to Aether`, etc.) with
  responsive balanced headline wrapping at 1280×900 and 390×844. The page has a brand
  lockup, capability chips, and an integrated sign-in card (two-column on desktop,
  stacked on mobile; semantic `main`, one `h1`, and a labelled sign-in region). The card
  has labeled username (`autocomplete="username"`, `autoCapitalize="none"`,
  spellcheck off) and password (`type="password"`, `autocomplete="current-password"`)
  inputs, and a submit button. Enter submits; inputs and the button are
  disabled/busy (`正在登录…` / `Signing in…`) while `POST /api/auth/login` (JSON
  `{username, password}`, same-origin credentials) is in flight. Server/auth errors
  render inline in a single `role="alert"` region using localized copy: zh `401
  invalid_credentials` shows `用户名或密码无效。`, `429 rate_limited` shows
  `登录尝试过于频繁，请稍后再试。`, and `503`/`500`/`400`/network show
  `暂时无法登录，请稍后重试。`; English preserves the exact existing messages
  (`Invalid username or password.`, Retry-After-aware rate-limit wait, retryable
  unavailable, validation and connection messages) without echoing the submitted
  username or password. Stale errors clear on edit/resubmit and the form stays usable to
  retry. On boot (for `/`, console routes and unknown paths, and while `/login` resolves)
  the app calls `GET /api/auth/me` with same-origin credentials before rendering the
  console, sidebar,
  chat, Data tab, Site config tab, or calling any session API, showing a lightweight accessible
  "Checking your session…" state with no console flash. A `200` renders the console with
  the signed-in username and an accessible **Sign out** control in the desktop sidebar
  and mobile header; a `401` redirects to `/login?next=<urlencoded current path+search>`
  with history replace (default `next=/`); non-401 `/me` failures (500/503/network) show
  a retryable auth-check error with **Retry** and never render the console or redirect to
  login. An already-authenticated user opening `/login` is redirected to a safe `next` or
  `/` with replace, without a login-form flash. `next` is open-redirect-safe: only a
  same-origin relative path starting with a single `/` (not `//`, no `\`, control chars,
  dot-segment/encoded variants, or scheme/`://`) is honored; anything else falls back to
  `/`. Sign out calls `POST /api/auth/logout` with same-origin credentials; `204` or
  `401` clears auth/client state, disconnects WebSockets and navigates to `/login` with
  replace, while network/`5xx`/`503` errors show an inline `role="alert"` near the
  control and keep the user signed in for retry. No credentials or session tokens are
  written to `localStorage`/`sessionStorage`, URLs, or logs.
- **Runtime 401 and WebSocket auth expiry** — the console API client centralizes
  protected responses: any `401 not_authenticated` clears client auth state, disconnects
  WebSockets, stops reconnects, aborts in-flight console work/timers and drops
  session caches/list/selection/chat/plans/progress/activity/turns/Data tab state before
  redirecting to `/login?next=<current path+search>` with replace; the raw 401 is never
  rendered as a console error/toast/banner, and an auth-epoch guard ignores stale 401s
  from a previous sign-in after sign-out/re-login. Login (`invalid_credentials`), logout
  (`401` = success) and `/me` (handled by the gate) keep their special-case behavior.
  When the selected session WebSocket (or the non-selected deletion WebSocket)
  closes/fails unexpectedly, the hook calls `GET /api/auth/me` before scheduling a
  reconnect: a `401`
  stops reconnecting and redirects to login, while `200` or a non-401 failure preserves
  the existing bounded-backoff reconnect with generation/unmount race guards.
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
- **Assistant Markdown rendering** — assistant chat messages (hydrated history and the
  live streaming/final answer) render as formatted Markdown through a small
  dependency-free parser (`markdown.ts` → `MarkdownContent.tsx`, React elements only; no
  `dangerouslySetInnerHTML`, no HTML/Markdown library). Supports `#`–`######` headings
  mapped to compact semantic `h2`–`h6` (avoiding the page-level `h1`), bold/italic and
  nested emphasis (`**`, `__`, `*`, `_`), unordered/ordered and nested lists with
  `ul`/`ol`/`li` semantics, inline code, fenced code blocks (`pre > code`) with an
  optional plain-text language label and horizontal scrolling inside the bubble, and
  `[label](url)` links. Only safe URLs become anchors: external `http(s)` links get
  `target="_blank"` and `rel="noopener noreferrer"` plus accessible new-tab wording,
  relative paths (`/…`, `./…`, `../…`, `#…`, `?…`) stay same-origin, and `mailto:` is
  allowed; unsafe schemes (`javascript:`, `data:`, `vbscript:`, `file:`, `blob:`, unknown
  schemes), protocol-relative `//…`, control/whitespace/entity-obfuscated or malformed
  URLs (including uppercase/lowercase numeric and named entity-obfuscated forms) render
  their label as inert plain text with no `href`. Raw HTML (`<script>`, `<img onerror>`,
  `<svg>`, `<iframe>`, `<style>`, tags/attributes) is always literal escaped text, and
  HTML entities in Markdown prose are intentionally shown literally (`Petal &amp; Pine`
  displays `&amp;`) because entity decoding is only used to validate link destinations.
  Markdown inside inline code/code blocks is not parsed, and malformed or partial
  streaming input (unclosed emphasis/links/fences) is handled deterministically without
  throwing or console errors. Parsing is bounded by document input/line/block/list-item
  caps, a shared inline node/scan budget and an early-truncated fence language label
  (oversized input shows `…[truncated]`). User and approval (`Approve plan: …`) messages
  stay plain text; Plan cards, Progress cards, Technical details, Data tab, status/error
  banners and notifications are not parsed as Markdown. Rendered text remains selectable,
  copyable and responsive (long code scrolls inside its block at 390px).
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
  enabled. Chat sends use the WebSocket `user_message` frame only (`GET` messages stays
  read-only history). The fixed per-session
  token cap `session_token_limit_reached` — WS `error` frame for chat sends, HTTP `409`
  envelope for plan approval — preserves the backend's returned message verbatim in the
  inline `role="alert"` area (never replaced by generic copy/local cap), clears pending
  sending/approving state (the approve buttons re-enable after the post-error refresh on
  a still-pending plan), and leaves the session usable for read/Data, publish, delete and
  starting a new session; a `turn_finished` error with code `session_token_limit_reached`
  and matching session `last_error` renders through the existing failure alert without
  stuck state. Pending plans during an active planning turn or legacy pending plans on a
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
- **Share and distribution kit** — the published-site panel (`PublishPanel`) shows a
  keyboard-accessible **Share & QR** action only when the session has a `published_url`
  and is not in a deletion status (`deleting`/`delete_ready`/`delete_failed`); the
  session **Site config** tab exposes the same reusable `ShareKitSection`/`ShareKitDialog`
  from a **Share & QR** section (hidden/unavailable during deletion statuses), so saved
  custom aliases can be shared immediately after configuring them. Opening the dialog
  loads `GET /api/sessions/{id}/share` (same-origin credentials, `cache: 'no-store'`,
  abort signal, runtime-401 redirect) and re-fetches on reopen, manual **Refresh**,
  session switches, and when route aliases are saved in Site config; in-flight requests
  are aborted and stale responses ignored. The robust share-kit parser falls
  back for titles/session ids, treats unpublished/non-boolean payloads as offline with no
  aliases, drops malformed or unsafe URLs (`image_url`/`favicon_url`/`urls` must be
  absolute `http(s)` via `safeHttpUrl`), keeps custom aliases in saved order (at most
  one after the one-custom-route-name limit; legacy share responses with extra custom
  aliases keep only the first custom alias) with the default route last, and maps 404
  to an unavailable state and errors to an inline
  `role="alert"` with Retry. States include a loading skeleton/spinner, `Publish your
  site first` for `published: false` with QR/copy/download controls hidden and no
  unpublished/offline aliases, deletion-status unavailable, and 404 unavailable. The
  labeled native **Share link route** selector lists the default route and at most one
  custom alias with the default route initially selected; selecting an alias updates
  the displayed absolute URL, copy
  actions, QR preview, share text, and share card preview (refresh preserves the selected
  route by name when still present, else falls back to default). **Copy link** and
  **Copy share text** (`<title>` + newline + selected URL) use the clipboard API with
  copied/failed feedback in a polite `role="status"` region and timers cleaned on
  unmount/reopen/session switch/route change. The QR section loads the authenticated
  `GET /api/sessions/{id}/share/qr?route=<selected name>&format=png&size=512` image as a
  blob with accessible alt text naming the selected route and URL, plus **Download PNG**
  and **Download SVG** authenticated fetch-to-blob browser downloads (`qr-<name>.png` /
  `.svg`, default route name = session UUID, sanitized filename), busy states, object URL
  cleanup, and an independent error/Retry state that does not break link copy or the
  share card. The share card preview renders title, description, safe image thumbnail
  (neutral placeholder when missing/broken) or placeholder, and selected URL as plain
  React text (never `innerHTML`), truncating/wrapping long values; the SEO/metadata
  summary shows title, description, favicon thumbnail or **Default favicon** hint, with a
  note that values come from the published page (ask the agent to change them, then
  Publish again). The dialog is a focus-trapped `role="dialog"` with `aria-modal`,
  Escape/overlay/close handling, focus restore, visible focus rings, semantic headings,
  alerts, polite status and mobile 390px layout without horizontal page overflow. The
  `templates/site-starter/` template ships compatible SEO/share metadata scaffolding
  (title/description placeholders the backend publish normalization recognizes,
  `theme-color`, relative `./favicon.svg`, OG/Twitter tags with a safe local
  `./share-card.png` placeholder) and guidance for site-specific metadata.
- **Responsive UI** — desktop sidebar + chat, and a mobile drawer for sessions with focus
  move/trap/restore, Escape/overlay close and ARIA wiring; the delete flowchart dialog is
  a scrollable, viewport-fitting modal with focus trap/restore, Escape/overlay close and
  `role="dialog"`/`aria-modal` labelling. Mobile-visible list/create error banners appear
  in the main area (desktop keeps them in the sidebar). Includes
  an empty-console welcome screen, an empty-session welcome inside chat, loading
  skeletons, accessible labels/buttons, `aria-live` status/errors, visible focus states,
  Enter-to-send / Shift+Enter newline composer, and Aether branding. No external network
  assets/fonts, analytics, or secrets are used.
- **Scroll containment** — the console shell is a viewport-height `h-dvh` container with
  inner scroll containers (sidebar sessions, chat messages, Data/Notifications, Site
  config, dialogs); `/admin` keeps document-level page scrolling for genuinely tall
  content.
  Inner scroll containers are positioned (`relative`) so absolute `sr-only` helpers stay
  clipped by their scroller instead of extending the document scroll height, and inner
  vertical scrollers use `overscroll-behavior-y: contain` with root vertical overscroll
  disabled, so wheel/trackpad scrolling never pushes the functional page away into blank
  space. `ConsoleScrollLayout.spec.tsx` and `AdminScrollLayout.spec.tsx` assert the
  document stays within its content bounds while intended inner and short-viewport
  scrolling remain reachable.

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
- Replaced the Vite template favicon with Aether branding.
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

- **Chat | Data | Site config tabs and website data viewer** — the main right pane has
  accessible top-level **Chat** (default), **Data**, and **Site config** tabs
  (`role="tablist"`/`tab`/`tabpanel`, `aria-selected`, `aria-controls`, ids and
  `aria-labelledby`, roving tabindex, Left/Right arrows with wrap, Home/End, Enter/Space
  activation, visible focus). Tab selection lives in `ConsolePage` state for the page
  session: it persists across session switches, is never written to `localStorage`, and
  resets to Chat on full reload, welcome/no selected session, and when the selected
  session is deleted (`session_deleted`, 404 or final delete). The console also accepts
  optional deep-link query params `?session=<id>&tab=site-config` (or `tab=data`): the
  retired `/admin/sessions/:sessionId` bookmark redirects to
  `/?session=<id>&tab=site-config` (with history replace) and falls back to the console
  welcome screen if that session no longer exists. Switching to Data keeps the selected
  session's single WebSocket/chat state alive, and chat/progress/plan/activity updates
  continue in the background; switching back preserves messages, hydrated
  progress/plans, Technical details state/panels and the composer draft. The header
  (title/status, Technical details switch, Publish, Delete) remains available on all
  tabs. **Site config** lazily mounts the per-session route configuration and Share & QR
  section for the selected session (remounted/reset on session switch, with abort/stale
  guards): it shows the immutable default route URL (read-only, copyable with polite
  copied status and relative path), edits 0 or 1 custom route names (max 1, centralized in
  the `MAX_CUSTOM_ROUTE_NAMES` constant) with trim/ASCII-lowercase comparison,
  pattern/UUID/max-1/case-insensitive duplicate validation, route URL previews
  (`/p/<name>/` plus absolute URL when available), a `0 of 1` / `1 of 1 used` count with
  `Add route name` hidden at the limit (so a second row cannot be added client-side),
  Save pending-disabled state and ordered full 0-or-1 `PUT /api/sessions/{id}/config`
  `{route_names}` body (never more than one name; client validation also blocks >1),
  response-driven updates, polite saved status and a Saved routes list (custom aliases +
  Default), Cancel/Revert, clearing all aliases, exact inline `role="alert"`
  `Route name is already in use.` 409 conflict plus server max-1 400 `invalid_request`
  message/fallback, 404/409 `session_deleting`/network errors that preserve edits,
  deletion-status read-only notes/disabled editing, loading/error+Retry/not-found states,
  runtime-401 handling, and session metadata (title/status) shared with the header,
  deletion notes and Share & QR. Legacy `GET /api/sessions/{id}/config` responses with
  more than one saved alias are handled deterministically: only the first alias is shown
  (count `1 of 1`, Saved routes and Share & QR trimmed to that alias) with a visible
  inline notice; Save sends `[first]`, removing/clearing sends `[]`, and the client never
  PUTs more than one route name. Switching between Chat/Data/Site config keeps the
  existing Data semantics: leaving Data unmounts the panel and stops its 5s polling,
  returning re-fetches data while preserving the ChatView collection filter/expanded rows,
  and Site config requests never touch Data/notifications endpoints or state.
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
  selected collection disappears. The stats summary and CSV/notification controls live in
  the same panel and follow the form-data-return behavior below. Within the same session, the selected collection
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
  empty data and supports `collection`/`limit` query handling and 404 fixtures), plus
  `GET /data/stats` (derived from seeded data or `data.stats` overrides/zero/failure/raw
  fixtures), `GET /data/export.csv` (UTF-8 BOM/RFC 4180/formula-neutralized CSV with
  `Content-Disposition` and collection/all/400/404/401/500 handling) and
  `GET/PUT /notifications` (defaults, availability, saved values including disabled
  channels, contract validation, `409 notification_channel_unavailable`,
  `409 session_deleting`, 401/404/500 and raw fixtures via
  `seedMockSession({ notifications })`).
- **Form data return — Data tab stats, CSV export and notification settings** — the Data
  tab loads `GET /api/sessions/{id}/data/stats` together with `GET /data` on open/session
  switch/manual **Refresh**, auto-refreshes both about every 5s only while the Data tab is
  visible, the session exists and `document.visibilityState === "visible"`, aborts both
  requests on session switch/tab leave/unmount, stops on `session_deleted`/404 and clears
  stats, and keeps the last good data/stats during refresh. Stats are parsed defensively
  (matching `session_id`, safe non-negative fallbacks, null timestamps, malformed
  collection entries skipped) and render a compact `Submission statistics` summary above
  the records: total submissions, last 24 hours, last 7 days, latest submission (UTC or
  `No submissions yet`) and per-collection counts/sizes/latest times, without `aria-live`
  so auto-refresh ticks are not announced. A stats failure shows a compact inline
  unavailable/Retry state without hiding the records table, while records failures keep
  the existing error/Retry behavior; data/stats errors never break Chat or the
  notification panel. An accessible **Export CSV** button exports the selected collection
  (`?collection=<slug>`) or all collections via authenticated same-origin
  `GET /api/sessions/{id}/data/export.csv` (`cache: "no-store"`, `AbortSignal`,
  runtime-401 handling), resolves the download filename from `Content-Disposition`
  (`filename*`/`filename`, sanitized to a safe `.csv` basename, fallback
  `aether-<first-8-hex-of-session-id>-<collection|all>.csv`), triggers a blob download
  (`<a download>` + object URL cleanup) without navigating away, enforces a busy/disabled
  state against duplicate clicks, and shows an inline `role="alert"` error with Retry
  preserving the selected collection; record values never enter URLs or logs. An
  accessible collapsible **Notifications** panel (`aria-expanded`/`aria-controls`) in the
  Data tab loads `GET /api/sessions/{id}/notifications` on first open, session switch and
  after save (never on 5s data ticks), keeping close/reopen and data refresh edits intact.
  It edits 0–3 webhooks (`https://` URL without credentials, max 512, unique) with enabled
  checkboxes and email (enabled toggle + 0–3 trimmed valid unique recipients
  case-insensitive, max 254); the unavailable email channel shows a “not configured on
  this deployment” hint, locks its enable toggle off, still displays saved values, and
  surfaces saved enabled-while-unavailable config safely as disabled with a note. Legacy
  or unknown extra response keys are ignored safely and never echoed into the request.
  Inline field errors use `aria-invalid`/`aria-describedby`, add/remove controls are
  keyboard operable with labels/max-cap messages, and deletion statuses read-only disable
  editing with an explanatory note. **Save** sends the exact full `PUT` body
  `{webhooks, email}` (trimmed, no `available`/`session_id`), updates from the response,
  re-fetches in the background, announces success in a polite `role="status"`, disables
  while pending/invalid, and maps errors inline in `role="alert"` preserving edits
  (`409 notification_channel_unavailable` exact server message, `400` field message,
  `409 session_deleting` deletion note/disabled state, `404` unavailable, network retry
  message, safe generic; runtime 401 follows the auth gate).
  **Cancel/Revert** restores the last saved baseline and clears dirty/errors/status.
  Untrusted values render as plain React text (never `innerHTML`) and no
  recipients/webhooks are logged.
- **Admin console (Token usage monitoring)** — `/admin` is a token-usage-only
  monitoring page with no Sessions table, session column config, Manage routes links, or
  route configuration page. It keeps provider-aware token usage
  (`GET /api/usage/sessions`) as a compact semantic table with a sticky header inside a
  horizontally scrollable container, truncated session titles with full `title` tooltips,
  right-aligned `tabular-nums` cells, and a compact expandable per-session provider
  breakdown (empty breakdowns keep `No token usage yet`). `GET /api/sessions` is fetched
  in parallel only to resolve friendly session titles for usage rows (best-effort; its
  failure never blocks or breaks usage monitoring and rows fall back to the session id).
  Token counts use one centralized compact formatter (`admin-utils.ts`: `<1,000` plain,
  then `k`/`M`/`B` with at most one decimal, trailing `.0` trimmed and clean unit rollover
  such as `999,950` → `1M` and `999,950,000` → `1B`; magnitudes above `1e15` saturate at
  `1000000B+` so huge finite values such as `1e21`, `1e24`, `1e30` and `Number.MAX_VALUE`
  never render JavaScript scientific notation (`1e+21B`) or unbounded cells; non-finite/
  missing values render `—`), while Requests, session counts and dates keep their existing
  full/grouped/date formatting. The exact formatter always expands huge finite values into
  fully grouped decimal digits (e.g. `1e21` → `1,000,000,000,000,000,000,000`) for tooltip
  and accessible text. Every abbreviated token cell (session Total/Input/Output/Cached
  columns and all provider-breakdown token metrics) is a keyboard-focusable trigger with
  no native `title` attribute (so the browser tooltip cannot duplicate/overlap): it keeps
  the exact grouped value (`999,950 tokens`) in its `aria-label` and always-present
  screen-reader-only text (`Exact value: 999,950 tokens`) and shows one custom portalled
  `role="tooltip"` (linked via `aria-describedby` while open). Hover and focus are tracked
  independently, so `mouseleave` never hides a focus-opened tooltip and `blur` never hides
  a hover-opened one; Escape closes it and suppresses it until pointer re-entry or
  refocus, while blur closes focus-only tooltips. The tooltip is clamped to the viewport,
  wraps long exact values, and never changes table layout or causes page overflow.
  `GET /api/usage/sessions` also carries the fixed read-only
  top-level `session_token_limit` (100,000,000): when present the page shows the subtle
  read-only note `Fixed limit: 100M tokens per session` (compact formatter, e.g. `100M`)
  and a compact accessible `Limit reached` indicator on session rows whose cumulative
  `total_tokens >= session_token_limit` (inclusive), with no input/button/control to edit
  the cap anywhere; older responses omitting `session_token_limit` hide the note and
  indicators gracefully without crashing. Default visible columns are the common fields
  (Session, Total tokens, Input tokens, Output tokens, Requests, Last used); column
  definitions/defaults
  live in `src/features/admin/usage-columns.ts`, and a keyboard-accessible **Columns**
  popover toggles Cached input tokens, Providers and the other columns, keeps Session
  locked, offers Reset to defaults, and persists the sanitized selection under the
  versioned `localStorage` key `atoms.admin.usage-columns.v1` (invalid/stale/duplicate/
  unknown stored values fall back safely). Refresh/auto-refresh never resets the column
  selection; the page keeps last good data during refresh, shows load/refresh errors with
  Retry, keeps the empty state, pauses auto-refresh when hidden, aborts in-flight requests
  on unmount, and renders providers generically from the response (`deepseek` →
  `DeepSeek`). The subtitle/copy only describe token-usage monitoring. The Admin chrome
  keeps the **Chat console** ↔ **Admin console** navigation and sign-out; `/admin` and
  the legacy `/admin/sessions/:sessionId` redirect route live behind `RequireAuth` with
  the same runtime-401 flow; the chat console chrome links to `/admin` on desktop and
  mobile. Mock admin handlers live in `src/mocks/handlers/sessions.ts`
  (`seedMockSession({ routeNames, usage })`,
  `configureMockAdmin({ providers, sessionTokenLimit })`; `sessionTokenLimit: null`
  simulates an older response without the fixed limit field).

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
- REST is mocked with MSW 3 handlers (`src/mocks/handlers/sessions.ts` and
  `src/mocks/handlers/auth.ts`) through the browser service worker in tests; the
  defaults include `GET /turns` (empty history by default, seeded via `seedMockSession`)
  and `POST /plans/{plan_id}/approve`. Auth handlers mock `GET /api/auth/me`,
  `POST /api/auth/login` (configurable non-secret fixture account; wrong credentials →
  `401 invalid_credentials` with the exact generic message) and `POST /api/auth/logout`
  (`204`), with `configureMockAuth()` / `setMockAuthUser()` overrides for
  unauthenticated, custom-user or custom-password fixture state plus
  `meFailure`/`loginFailure`/`logoutFailure` (`unauthorized`, `unavailable`, `internal`,
  `network`, and login `rate_limited` / `invalid_request`) and `retryAfterSeconds`.
  Protected session handlers return `401 not_authenticated` when the mock session is
  unauthenticated. `renderRoutes()` in
  `src/test/render.tsx` defaults to an authenticated fixture user state (no `/me` request) so
  existing console tests stay focused; pass `auth: 'boot'` to exercise the real
  `/me` boot gate and `auth: 'unauthenticated'` for login-page tests. Tests override
  handlers per scenario to return fixtures, 409/500/401 envelopes, deferred responses,
  etc. No real backend is required. Auth coverage lives in `src/features/auth/*.spec.ts`,
  `src/features/auth/components/LoginPage.spec.tsx` (hero slogan/counter-line/supporting
  copy/brand lockup, one `h1` + sign-in region, form labels/autocomplete/Enter/busy/focus
  ring, exact invalid-credentials error without echo, 429/503/500/400/network mapping,
  safe and unsafe `next`, authenticated `/login` redirect, 1280x900 two-column and
  390px stacked layout/overflow),
  `AuthGate.spec.tsx` (checking state/no session calls before `/me`, 200 username +
  Sign out, 401 next/replace redirect, 500/503/network Retry, desktop/mobile chrome),
  `SignOut.spec.tsx` (204/401 success clearing state and re-login with no stale data,
  5xx/network inline error staying signed in, busy state, mobile) and
  `RuntimeAuth.spec.tsx` (runtime 401 across sessions/messages/data/publish/create/delete
  with state+WS cleanup and no raw error, WS close `/me` 401 stopping reconnect vs
  `/me` 200/500 reconnect, target deletion socket, unmount races and duplicate-401
  suppression).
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
- Assistant Markdown coverage lives in `markdown.spec.ts` (block/inline parser, link
  classification including uppercase/lowercase numeric entity obfuscation, parser
  input/line/block/list-item/inline-node bounds and literal entities),
  `MarkdownContent.spec.tsx` (DOM semantics, raw-HTML/XSS escaping, hostile href and
  fence-language attribute-injection resistance, uppercase-X entity inert labels, code
  scrolling/wrapping classes, DOM bounds), `ChatMessage.spec.tsx` (assistant Markdown vs.
  plain user text and partial streaming) and `MarkdownChat.spec.tsx` (history hydration,
  streaming partial → single final replacement, reconnect/session switch, and
  Plan/Progress/Technical details/Data/notifications staying plain text).

## Structure

```text
src/
├── main.tsx                 → entry point (AuthProvider, router, styles, preload error handling)
├── AppProvider.tsx          → router provider
├── assets/images/logo.svg   → Aether favicon
├── features/auth/
│   ├── AuthProvider.tsx     → boot `/me` auth state, unauthorized handler, sign-in/out transitions
│   ├── auth-api.ts          → same-origin `/auth/me`, `/auth/login`, `/auth/logout` client + error mapping
│   ├── auth-session.ts      → centralized unauthorized listener registry
│   ├── next.ts              → open-redirect-safe `next` sanitization and login-path helper
│   └── components/          → LoginPage, AuthGate (RequireAuth/checking/error screens), AuthSpinner
├── features/share/
│   ├── share.ts             → Site share kit types/parser/fallbacks, route selection, QR URL/filename/alt/share-text helpers
│   ├── useShareKit.ts       → share kit load/refresh/selection with abort + stale-response guards
│   ├── useShareQr.ts        → authenticated QR preview blob/object URL lifecycle
│   └── components/          → reusable ShareKitDialog/Content, Site config ShareKitSection
├── features/admin/
│   ├── admin-utils.ts       → token/provider labels, compact/exact number and date formatting
│   ├── usage-columns.ts     → Token usage column config, sanitization and persisted localStorage key
│   ├── useAdminUsage.ts     → usage + best-effort session titles, 10s visibility-aware refresh
│   └── components/          → AdminShell, AdminPage, UsageTable, ColumnsControl, UsageColumnsControl, TokenCountValue
├── features/console/
│   ├── api.ts, admin-types.ts, errors.ts, frames.ts, urls.ts, timing.ts, types.ts, data.ts, data-export.ts, notifications.ts
│   ├── console-link.ts      → console deep-link parsing and Site config URL helper
│   ├── route-config.ts      → route name validation, normalization, previews and messages
│   ├── deletion.ts          → deletion view/fallback derivation helpers
│   ├── chat-state.ts        → pure chat/WebSocket frame reducer
│   ├── markdown.ts          → safe dependency-free assistant Markdown parser/link classifier
│   ├── sessions-state.ts    → pure session list helpers
│   ├── useSessions.ts       → session list/create/poll/focus hook
│   ├── useSessionChat.ts    → session load/WebSocket/reconnect/auth-check/publish hook
│   ├── useRouteConfig.ts    → route config load/save/cancel/error mapping
│   ├── useSessionData.ts    → Data tab records+stats fetch/auto-refresh/abort hook
│   ├── useDataExport.ts     → CSV blob download/busy/error/Retry hook
│   ├── useSessionNotifications.ts → notification settings load/save/validation/dirty hook
│   ├── useTargetDeletionSocket.ts → non-selected deletion WebSocket with auth-check reconnect
│   └── components/          → ConsolePage, SessionSidebar, AccountControls, ChatView, SiteConfigPanel, DataPanel, DataStatsSummary, NotificationsSection, Composer, PublishPanel, DeleteDialog, LegacySessionRedirect…
├── routes/                  → `/login` public; `/`, `/admin`, legacy `/admin/sessions/:sessionId` redirect + `*` NotFound behind `RequireAuth`
├── mocks/                   → MSW auth, session, usage, route-config, share and data handlers, browser worker
├── shared/                  → config env, API URL helper, preload error helper
├── UI/                      → shadcn/ui Base, Elements (Container, ErrorFallback, Text)
└── test/                    → Vitest setup, render helpers (auth modes), MSW unhandled check, mock WebSocket, fixtures
```

Frontend changes in this repository are verified with `pnpm check`, `pnpm test`,
`pnpm build`, and a real browser check of affected flows (there is no CI pipeline).

## License

MIT. See [`LICENSE`](./LICENSE).
