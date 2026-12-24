# Local discovery digest

Import discovery.json into n8n as an inactive workflow. It reads aggregate counts and the last sync result at 08:00 Asia/Karachi. The output stays in n8n execution history. There are no message or application nodes. Counts represent the current board, including simulated approvals, and do not measure applications sent.

1. Set a high-entropy DISCOVERY_METRICS_TOKEN in the backend secret environment and restart the application. Keep the value out of this repository.
2. In n8n, create a Header Auth credential with name Authorization and value Bearer followed by a space and the same token. Assign it to Read private metrics. This avoids exposing process environment variables to workflow expressions.
3. Use the default URL only on a trusted shared Docker network where apply_app resolves. Otherwise configure the backend's verified private HTTPS endpoint, keeping the path /api/discovery/metrics. Leave redirects disabled.
4. Run manually. Check Local summary for total, counts and both sources. An unknown message, missing source or sync failure shows check. More than 36 hours shows stale. Zero checked shows empty. All three set needsReview. Authentication, connectivity and invalid response errors fail the execution.
5. Publish only after checking the result. Configure n8n to retain successful executions if you need local history. Disable via unpublish.

Run node integrations/n8n/check.cjs from the repository root to verify the graph and evaluate its summary against synthetic inputs offline.
