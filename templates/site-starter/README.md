# Site Starter

Minimal Vite + React (JSX) starter used for generated session sites. Each new
session workspace receives this directory as `app/`, so it already installs and
builds before any agent edits it.

## Directory layout

```text
site-starter/
├── index.html          # HTML shell (title and meta tags)
├── package.json        # scripts and minimal dependencies
├── pnpm-lock.yaml      # committed lockfile
├── vite.config.js      # base: './' and the React plugin
├── .gitignore          # ignores node_modules/ and dist/
├── README.md           # this file
├── src/
│   ├── lib/
│   │   └── atomsData.js  # trusted form-data submission helper
│   ├── main.jsx        # React entry point
│   ├── App.jsx         # starter page component
│   └── index.css       # starter styles
└── tests/
    └── atomsData.test.mjs  # helper unit tests (node --test)
```

## Toolchain

- Node.js `^26.0.0` (26.x)
- pnpm `^12.0.0` (pinned via `packageManager` to `pnpm@12.29.0`)

## Local commands

Run these from the project directory:

```bash
pnpm install --frozen-lockfile   # install exact locked dependencies
pnpm dev                         # start the Vite dev server
pnpm build                       # production build, output in dist/
pnpm preview                     # preview the built dist/ locally
```

After `pnpm build`, `dist/index.html` and `dist/assets/` are the static site.
Do not commit `dist/` or `node_modules/`.

## What to edit

- Put your UI in `src/` — primarily `src/App.jsx`, `src/main.jsx`, and
  `src/index.css`. Add components under `src/` as needed.
- Update the `<title>` and meta description in `index.html`.
- Keep the dependency list minimal (`react`, `react-dom`, plus `vite` and
  `@vitejs/plugin-react` as dev dependencies). If you change dependencies,
  update `pnpm-lock.yaml` with `pnpm install` and commit both files.

## Build and subpath contract

- The site is published under a subpath, `https://aether.treezh.com/p/<session-id>/`.
- Keep `base: './'` in `vite.config.js` so Vite rewrites the built
  `dist/index.html` to relative asset URLs (`./assets/...`); do not remove or
  override the relative `base`.
- Reference runtime assets relatively (for example `./logo.svg` or
  `./assets/...`). Do not introduce root-absolute paths such as `/assets/...`
  or `/foo.png` in built HTML, CSS, or components. The Vite entry
  `/src/main.jsx` in `index.html` is source-only and is rewritten to
  `./assets/...` at build time.
- Keep the project buildable: `pnpm install --frozen-lockfile && pnpm build`
  must exit 0 and produce `dist/index.html`.

## Publishing

- Publishing is platform-managed through a manual button. Do not deploy, do not
  add deploy scripts, and do not target any external host.
- The generated site must be a client-side static site built into `dist/`.


## Form data submission helper

`src/lib/atomsData.js` exports a trusted helper for website data storage:

```js
import { submitFormData } from './lib/atomsData.js'

async function handleSubmit(event) {
  event.preventDefault()
  setStatus({ kind: 'loading' })
  try {
    await submitFormData('submissions', {
      name: form.name,
      email: form.email,
      message: form.message,
    })
    setStatus({ kind: 'success', message: 'Thanks! Your message was sent.' })
    event.target.reset()
  } catch (error) {
    // error.status / error.code / error.message match the platform API contract
    setStatus({
      kind: 'error',
      message: error.message || 'Something went wrong. Please try again.',
    })
  }
}
```

- Call `submitFormData(collection, data)` from a real form submit handler with a
  stable lowercase slug (for example `submissions`, `contact`, `signup`). It is
  the only platform API a generated site may call.
- The helper derives the session UUID in this order: (1) the published page's
  `<meta name="atoms-session-id" content="<session-id>">` tag (works under
  custom `/p/<route-name>/` aliases), (2) `window.location.pathname` matching
  `^/p/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/`, (3)
  `VITE_SESSION_ID`. In local development (`pnpm dev`, pathname `/`), set
  `VITE_SESSION_ID=<session-id>` in the dev environment; otherwise it throws a
  clear error instead of posting to a guessed URL.
- It sends one root-relative `POST /api/public/sessions/<session-id>/data/<collection>`
  with `Content-Type: application/json` and the data object as the JSON body.
  It does not retry automatically; surface the error and let the visitor retry.
- Always show success and error feedback in the UI; never rely on
  `localStorage`, `mailto:`-only flows, or a custom backend.
- Do not add storage when the requested site has no data to collect.
- Submitted records are viewable in the console **Data** tab; mention that in
  the final answer to the user.
- Never write storage files directly, never include hidden server paths or
  secrets, and never render submitted values as HTML (plain text only).
- Legacy workspaces created before this helper existed (and workers cannot
  read the site-starter template from the worker container) should create the
  same helper from the prompt guidance or implement the same root-relative
  `fetch('/api/public/sessions/<session-id>/data/<collection>', ...)` request
  using the `/p/<uuid>/` regex or `VITE_SESSION_ID` fallback.

Run the helper tests (from the template directory):

```bash
pnpm test
```

## Constraints

- No secrets or credentials in the repository, build output, or client code.
- No analytics, trackers, or third-party scripts.
- No external network assets (CDN fonts, scripts, or images); use system fonts
  and inline SVG/CSS.
- Keep the starter self-contained and static; the only permitted runtime
  request is the documented form data submission helper/endpoint above.
