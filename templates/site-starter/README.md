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
└── src/
    ├── main.jsx        # React entry point
    ├── App.jsx         # starter page component
    └── index.css       # starter styles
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

- The site is published under a subpath, `https://atoms.treezh.com/p/<session-id>/`.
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

## Constraints

- No secrets or credentials in the repository, build output, or client code.
- No analytics, trackers, or third-party scripts.
- No external network assets (CDN fonts, scripts, or images); use system fonts
  and inline SVG/CSS.
- Keep the starter self-contained and static; do not add backend or API calls.
