# Bethel Boutique

Bethel Boutique is a responsive Flask application for product browsing,
checkout, and retail management. PostgreSQL is the runtime data store; image
files remain in external Google Drive storage.

## Local development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Replace the placeholder `SECRET_KEY` in `.env`, then run:

```bash
python seed_data.py
python run.py
```

Without `DATABASE_URL`, local development uses SQLite. The demo accounts are
`owner@example.com` and `staff@example.com`, both with password
`ChangeMe123!`. `seed_data.py` is for local development only and must never be
run in production.

## Production setup

Set `DATABASE_URL` to a managed PostgreSQL connection string and set a stable,
random `SECRET_KEY`. Vercel startup fails if `DATABASE_URL` is missing; it
never uses ephemeral SQLite in production. The application creates the
PostgreSQL compatibility-store table at startup.

All current API records are persisted in the `app_records` table, partitioned
by collection and stored as JSON documents. This keeps the established
customer, staff, product, order, and payment API behavior while removing
Google Sheets from runtime reads and writes. Product photos are stored outside
the database; their URLs are saved with product records.

Configure customer OTP delivery with `AT_USERNAME`, `AT_API_KEY`, and
`AT_ENVIRONMENT`. For image uploads, enable the Google Drive API and configure
`GOOGLE_SERVICE_ACCOUNT_JSON` and `GOOGLE_DRIVE_UPLOAD_FOLDER_ID`. The folder
must be in a Shared Drive where the service account can add files, and the
Shared Drive policy must allow public read-only access to product images.

## Import existing Google Sheets data

Back up the spreadsheet and create/attach the PostgreSQL database before
switching production traffic. In a trusted local environment, set
`DATABASE_URL`, `SECRET_KEY`, `GOOGLE_SERVICE_ACCOUNT_JSON`, and either
`GOOGLE_SHEET_ID` or `GOOGLE_SHEET_NAME`. Share the source spreadsheet with
the service account as Viewer or higher. Install the one-time importer
dependency, check the planned import, then run:

```bash
pip install -r migration-requirements.txt
python -m scripts.migrate_sheets_to_postgres --dry-run
python -m scripts.migrate_sheets_to_postgres
```

The importer tracks source worksheet/row pairs, so rerunning it skips rows
already imported. Verify counts and logins in PostgreSQL before setting
Vercel's `DATABASE_URL` to this database. Stop writes to Sheets during the
final snapshot and cutover; Sheets changes made after import are not
synchronized automatically.

For an empty database, create the initial owner in a browser by opening
`https://your-domain.example/setup-owner`. Enter the Production `SETUP_KEY`,
owner name/email, and a password of at least 12 characters. The setup page
becomes unavailable after an owner has been created. Remove `SETUP_KEY` from
Vercel after setup to disable the endpoint.

Alternatively, an operator with a trusted local environment can create the
initial owner interactively:

```bash
python -m scripts.create_owner --email owner@example.com --name "Shop Owner"
```

## Vercel and mobile access

Set the Vercel project's **Root Directory** to `.`. The root `vercel.json`
routes requests through `api/index.py`; `boutique_app` is a separate legacy
application and must not be used as the deployment root. Add the required
environment variables to Vercel before deploying.

The same web app supports desktop, Android, and iPhone browsers. On mobile,
the staff dashboard uses a compact horizontally scrollable navigation. The
site can be installed from the browser using the platform's Add to Home Screen
option.

## Important configuration

- `DATABASE_URL`: managed PostgreSQL in production; local SQLite is only a
  development fallback.
- `SECRET_KEY`: stable random secret for signed sessions.
- `AT_USERNAME`, `AT_API_KEY`, `AT_ENVIRONMENT`: Africa's Talking OTP provider.
- `GOOGLE_SERVICE_ACCOUNT_JSON`, `GOOGLE_DRIVE_UPLOAD_FOLDER_ID`: external
  product image uploads; Google Sheets variables are only used by the one-time
  importer.
- `PAYMENT_MOCK_MODE`: leave disabled in production.
