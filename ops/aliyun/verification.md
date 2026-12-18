# Verification

Part of the [Aliyun operations index](../../ALIYUN.md). Deployment steps: [Deployment](deployment.md). Failure handling: [Rollback and incidents](rollback.md).

A deployment is not verified by `docker compose ps` alone. Run host commands through `workbench exec -i "$INSTANCE_ID" -r "$REGION_ID" -c '<command>'`. After the new release is up, Ops must:

1. Check service status and logs:
   - `docker compose ps` shows the expected services and health;
   - last logs contain no startup errors or crash loops.
2. Check the health endpoint on the public URL:
   - `curl -fsS https://$APP_DOMAIN/api/health` returns HTTP 200 and a clean JSON payload (see `docs/API_CONTRACT.md`).
   - Use the health/smoke endpoints the backend defines; never report a fabricated result.
3. Run a short API smoke test for the changed area with real HTTP requests. Record status codes and representative responses (redact secrets).
4. Open the public demo in a browser and exercise the core flow end to end. Take a screenshot when UI changed. A healthy container with a broken page is a failed deploy.
5. Check TLS, domain, and any persistence path that the change touched.
6. Post evidence on each affected issue (and in Orca): deployed SHA, URL, timestamp, commands run, observed results, and any caveats. Set the issue to `ready-for-qa` for the PO's product acceptance; Ops does not close it.

If any required step fails, treat the deployment as failed and go to [Rollback and incidents](rollback.md).
