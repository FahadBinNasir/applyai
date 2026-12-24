# ApplyAI

A private job discovery and application review dashboard. This pilot never sends applications. Approve records a local decision only. The bundled profile is synthetic.

## Local preview

Use Python 3.12 in a virtual environment. Run these commands from the repository root.

    python -m pip install -r requirements.txt
    python -m playwright install chromium
    python -m pytest -q
    python -m uvicorn app.main:app --host 127.0.0.1 --port 8080

Set SESSION_SECRET to a random private value and DASHBOARD_PASSWORD to a unique password before starting. Keep the development server on loopback. Set PROFILE_PATH to a private YAML file outside the repository using profile.seed.yaml as a schema example. Never commit real profiles or credentials.

Open / to review listings and /legacy for the separate WhatsApp inbox. Manual sync checks up to ten recent listings per source. Set DISCOVERY_ENABLED=1 to enable hourly polling with one application process. Check the publishers’ current access terms first. InternPools uses Chromium. Set CHROMIUM_PATH for system installations. Scores reflect skill keywords, seniority and preferred fields. Verify the original listing, eligibility, subject, portfolio requirements and CV before using any draft.

## Operations

Set APP_ENV=production, SESSION_SECRET, WEBHOOK_SECRET and DASHBOARD_PASSWORD_HASH behind HTTPS. Use a private persistent DATABASE_URL (SQLite or postgresql+psycopg). Use one worker. Make a consistent database backup before updates. For a migration rehearsal use MIGRATION_TARGET_URL pointing at a dedicated empty PostgreSQL database and run python -m scripts.migrate_database SNAPSHOT.sqlite. Default behavior rolls back. Only use --apply after verifying counts and backup restoration. Keep the previous SQLite database for rollback.

WAHA is optional. Leave WATCHED_CHATS empty to ignore all inbound chats. Allow only selected group/channel IDs. Do not expose the gateway publicly. The inactive n8n aggregate digest is documented under integrations/n8n. Dashboard credentials and profile details are never needed by n8n.

The Shariq Enterprises Amazon internship is protected as already interviewed for this single-user pilot. The dashboard does not submit forms, contact employers or infer that a vacancy is still open. Legacy documents describe the earlier WhatsApp design. This README describes the current pilot.

## Review pilot update

Website jobs use local profile evidence and transparent rules. Similar titles require the same normalized employer plus supporting evidence before approval is blocked. Track selection, review flags and an application history are available in the dashboard. An approval is tied to the current draft and generated PDF. It cannot send. Use Already applied for outside applications. The Rozee link opens a separate page. WhatsApp and walk-in instructions require personal follow-through.

Scheduled runs keep durable URL checkpoints and retry failed reads with backoff. Initial collection is limited to ten recent URLs per site. Manual imports are available for older jobs. InternPools has a public recent-page fallback when its sitemap is unavailable. Empty access tokens disable the integration endpoints. See integrations/n8n/README.md for setup. WAHA recovery is off unless WAHA_RECOVERY_ENABLED=1 and selected chat IDs are configured. Recovery reads up to 50 recent messages per selected chat and does not guarantee complete history.

The development profile is synthetic. The dashboard scoring and document generator operate locally without a paid AI provider. The separate legacy processing pipeline has its own provider settings. Do not enable external credentials without reviewing data-sharing settings.
