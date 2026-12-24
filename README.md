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
