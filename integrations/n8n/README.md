# Local discovery digest

Import discovery.json into n8n as an inactive workflow. It reads aggregate counts and the last sync result at 08:00 Asia/Karachi. The output stays in n8n execution history. There are no message or application nodes. Counts represent the current board, including simulated approvals, and do not measure applications sent.

1. Set a high-entropy DISCOVERY_METRICS_TOKEN in the backend secret environment and restart the application. Keep the value out of this repository.
2. In n8n, create a Header Auth credential with name Authorization and value Bearer followed by a space and the same token. Assign it to Read private metrics. This avoids exposing process environment variables to workflow expressions.
3. Use the default URL only on a trusted shared Docker network where apply_app resolves. Otherwise configure the backend's verified private HTTPS endpoint, keeping the path /api/discovery/metrics. Leave redirects disabled.
4. Run manually. Check Local summary for total, counts and both sources. An unknown message, missing source or sync failure shows check. More than 36 hours shows stale. Zero checked shows empty. All three set needsReview. Authentication, connectivity and invalid response errors fail the execution.
5. Publish only after checking the result. Configure n8n to retain successful executions if you need local history. Disable via unpublish.

Run node integrations/n8n/check.cjs from the repository root to verify the graph and evaluate its summary against synthetic inputs offline.

## Optional integrations

All five workflows are inactive templates. There are no application send nodes. Update the backend host to the private service address before configuring credentials. Keep credentials separated by purpose.

- health.json reads the same metrics every fifteen minutes. Stale, failed, empty and partially failed syncs or unhealthy recovery fail the execution for local monitoring. Enable when the collectors run hourly.
- notifications.json builds a private queue-count notice on the same schedule, available only in local execution results.
- alerts.json accepts a trusted adapter POST to the applyai-alert webhook with {"text":"selected alert text"}. Provide an independent Header Auth credential on the webhook. Only three unique permitted job links are forwarded as JSON to the import-alert endpoint. Set the HTTP node's separate Header Auth credential to Authorization with value Bearer followed by a space and the backend URL_IMPORT_TOKEN. No mailbox access is requested.
- followups.json accepts Header Auth POSTs to applyai-reminders with {"items":[{"id":1,"title":"Developer","status":"submitted","due":"2026-01-01T00:00:00Z"}]}. It returns due interview reminders and follow-up drafts to the private caller. It does not read the tracker itself or send anything.
- Webhook workflows disable execution persistence. Use a trusted private network. Do not pin real data or forward private message bodies.

## Optional WAHA recovery

Set WATCHED_CHATS to comma-separated numeric group or newsletter IDs with @g.us or @newsletter suffixes. Empty lists reject everything, including media. Set WAHA_BASE_URL and WAHA_API_KEY on the backend and enable WAHA_RECOVERY_ENABLED=1 only after deliberate account pairing. Every scheduled run reads at most the 50 most recent messages per selected chat on the default session. Full windows can indicate missed history during outages. Recovery cannot restore messages unavailable on the linked device. Monitor the aggregate waha object returned by discovery metrics. No raw chat content is included in these metrics. Channel and group delivery still require an account-side verification before production use.
