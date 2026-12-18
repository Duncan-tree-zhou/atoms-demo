# atoms-demo frontend

React console for `atoms-demo`, an Atoms-style AI app builder. This app is seeded from the
`marcoturi/react-redux-boilerplate` template (v2.0.34) and adapted to the repository conventions
in [`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md).

The template demo slices and pages (Home, Subscriptions, user, settings) are kept as placeholder
initial content. No atoms-demo feature is implemented in this scaffold yet.

## Tech stack

- React 19 + React Compiler, Vite 8, TypeScript 7
- Redux Toolkit 2 with RTK Query, React Router 8 (data mode, client-side SPA)
- Tailwind CSS 4 + shadcn/ui (Radix primitives) + Biome
- Vitest 5 + Testing Library (Node and Chromium browser mode), Cucumber + Playwright E2E
- MSW 3 for API mocking (browser and tests), Sentry for error tracking

## Origin

- Template: [`marcoturi/react-redux-boilerplate`](https://github.com/marcoturi/react-redux-boilerplate) v2.0.34
- Template license: MIT, preserved in [`LICENSE`](./LICENSE)

Adaptations made for atoms-demo: package metadata (`name`, `description`, `author`, `version`
`0.0.0`), atoms-demo branding and page titles, `VITE_API_URL=/api`, and removal of the template
repository automation and docs (`CHANGELOG.md`, `.releaserc`, `renovate.json`, template
`.github/`, template `AGENTS.md`/`.agents`/`doc`).

## Requirements

- Node.js 26.x (`.nvmrc`)
- pnpm 12.x (pinned in `package.json` `packageManager`)

The script `pnpm install` fails on other Node/pnpm majors because `engines` is enforced by
`engineStrict` in `pnpm-workspace.yaml`.

## Setup

```bash
pnpm install
pnpm create:env                              # creates .env from .env.example
pnpm exec playwright install chromium        # Chromium for Vitest browser tests and E2E
pnpm dev                                     # http://localhost:5173
```

Never commit `.env`; it is ignored by `.gitignore`.

### Environment variables

| Variable           | Required | Description                                                               |
| ------------------ | -------- | ------------------------------------------------------------------------- |
| `VITE_API_URL`     | Yes      | API base URL, inlined at build time. Defaults to `/api` in `.env.example` |
| `VITE_API_MOCKING` | No       | `true` serves API responses from the MSW handlers on the dev server       |
| `VITE_SENTRY_DSN`  | No       | Sentry DSN; only production builds report, and only when the DSN is set   |

The app stops at startup with a clear error when `VITE_API_URL` is missing.

## Commands

| Command              | Description                                                  |
| -------------------- | ------------------------------------------------------------ |
| `pnpm dev`           | Start the Vite dev server with HMR                           |
| `pnpm build`         | Type-check + production build (output in `dist/`)            |
| `pnpm preview`       | Preview the production build locally                         |
| `pnpm check`         | Biome lint/format check + TypeScript type check              |
| `pnpm check:fix`     | Auto-fix Biome issues, then type-check                       |
| `pnpm check:ci`      | `pnpm check` for CI, with Biome annotations on pull requests |
| `pnpm format`        | Format all files with Biome                                  |
| `pnpm lint`          | Lint all files with Biome (`pnpm lint:fix` applies fixes)    |
| `pnpm type:check`    | TypeScript type check only                                   |
| `pnpm test`          | Run unit and component tests (Vitest)                        |
| `pnpm test:coverage` | Run tests with V8 coverage and thresholds                    |
| `pnpm e2e:local`     | Run Cucumber/Playwright E2E tests (start `pnpm dev` first)   |
| `pnpm e2e`           | Run E2E tests with retries and parallel workers              |
| `pnpm e2e:debug`     | Run only `@only`-tagged E2E scenarios with `--fail-fast`     |

## Structure

```text
src/
├── main.tsx           → entry point (MSW in development, settings restore, router, Sentry)
├── AppProvider.tsx    → Redux + Router providers
├── assets/            → static assets
├── routes/            → data router and pages (Home, Subscriptions, NotFound)
├── features/          → vertical feature slices (subscriptions, user, settings)
├── shared/            → config, helpers and Redux store setup
├── UI/                → shadcn/ui Base, Elements and Layout components
├── mocks/             → MSW handlers, mock data, browser worker and Node server
└── test/              → test helpers and Vitest setup files
e2e/                   → Cucumber features, steps, page objects and support code
```

See the template's documentation for the architecture rationale; the repository-level baseline is
[`docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md). Frontend changes in this repository are verified
with `pnpm check`, `pnpm test`, `pnpm build`, and a browser check of affected flows.

## License

MIT. See [`LICENSE`](./LICENSE).
