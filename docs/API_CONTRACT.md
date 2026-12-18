# API Contract

Owner: `Atoms - Product Owner`. This is the detailed interface layer referenced by the PO and both Dev souls.

## Rules

- This document is the source of truth for the HTTP interface between `frontend/` and `backend/`.
- A contract change needs a PO-approved issue. Update this file first, then notify both dev bots. Freeze affected endpoints while frontend and backend work on them in parallel.
- The backend implements and tests this contract. The frontend consumes it. If either side finds a mismatch or missing detail, stop and comment on the issue; do not silently diverge.
- Serialize edits to this file through the Product Owner. Do not include secrets, real credentials, or personal data in examples.
- When the backend exposes machine-readable OpenAPI, keep it consistent with this file; the Product Owner reconciles any difference.

## Baseline conventions (confirm with the first endpoint)

- Base path: `/api`.
- Payloads: JSON (`application/json`) unless an endpoint explicitly streams.
- Times: ISO 8601, UTC.
- Errors: a stable JSON envelope to be fixed before the first endpoint is merged.
- Auth: owner/PO decision; do not invent one in a feature PR.

## Endpoint template

```markdown
### METHOD /api/path

- Purpose:
- Auth:
- Request:
  - Path/query params:
  - Body:
- Success response:
  - Status:
  - Body:
- Error responses:
  - Status / code / meaning:
- Acceptance examples:
  - Request →
  - Response →
```

## Endpoints

### GET /api/health

- Purpose: liveness/readiness for Ops use and for smoke tests.
- Auth: none.
- Request: none.
- Success response:
  - Status: `200`
  - Body: JSON, at minimum `{"status":"ok"}`. It may include a version/commit, but never secrets or sensitive environment values.
- Error responses:
  - Status `503` / body with a non-ok status when the service cannot serve.
- Acceptance examples:
  - `curl -fsS https://<domain>/api/health` → `200` with the expected JSON, on the deployed demo.

The Product Owner adds the remaining endpoint contracts before dispatching cross-stack feature work.
