# Boutique Retail Management System - Backend

Bethel Boutique is a modern, responsive e-commerce application designed to
deliver an elegant online shopping experience with product browsing, cart,
checkout, and mobile-friendly web support.

Flask + PostgreSQL backend implementing the build spec, with payment API
calls left as clearly marked stubs (see "What's stubbed out" below).

## Quick Start - Demo Mode (no Postgres, no payment credentials needed)

This gets the full app running today, with a local SQLite database and
mock (instant fake-success) mobile money payments, so you can test the
whole flow - browse, cart, checkout, pay, earn points, track an order -
before you've set up PostgreSQL or registered on any payment provider's
portal.

**Windows (CMD):**
```cmd
python -m venv venv
venv\Scripts\activate.bat
pip install -r requirements.txt

copy .env.example .env

python seed_data.py
python run.py
```

**Mac/Linux:**
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

cp .env.example .env

python3 seed_data.py
python3 run.py
```

That's it - no editing `.env` required for demo mode. It works because:
- `DATABASE_URL` defaults to a local SQLite file (`boutique_demo.db`) if not set.
- `SECRET_KEY` / `ADMIN_API_KEY` / `PUBLIC_API_KEY` auto-generate a temporary
  value if not set (you'll see a warning - that's expected in demo mode).
- In the Google Sheets-backed app, mobile money is disabled by default.
  Set `PAYMENT_MOCK_MODE=true` only for local testing; it records a simulated
  successful payment and must not be enabled in production.

`seed_data.py` creates:
- Owner login: `owner@example.com` / `ChangeMe123!`
- Staff login: `staff@example.com` / `ChangeMe123!`
- One sample product ("Ankara Print Dress") with 3 variants, stocked.

Try it: open `http://localhost:5000/api/products` - you should see the
sample dress with its variants and stock counts.

**A full manual walkthrough** (as raw HTTP calls, e.g. via curl or Postman):
1. `POST /api/cart/add` with `{"variant_id": 1, "quantity": 1}`
2. `POST /api/auth/otp/request` with `{"phone": "0700000000"}` → enter the code sent by SMS
3. `POST /api/auth/otp/verify` with `{"phone": "0700000000", "code": "<the otp>", "name": "Test Client"}`
4. `POST /api/orders/checkout` with `{}` → note the `order_id`
5. `POST /api/payments/<order_id>/initiate` with `{"method": "mtn_momo", "phone": "0700000000"}` → instantly succeeds in mock mode
6. `GET /api/orders/mine` → see the order marked `paid`
7. `GET /api/loyalty/balance` → see points awarded if the order was ≥20,000 UGX

## Moving to production

When you're ready to go live, three things change - nothing else in the
app needs rewriting:

1. Set a real `DATABASE_URL` pointing to a managed PostgreSQL instance in `.env`.
2. Set real, fixed values for `SECRET_KEY`, `ADMIN_API_KEY`, `PUBLIC_API_KEY` in `.env` (don't rely on the auto-generated demo ones - those change every restart).
3. Fill in real credentials for whichever payment providers you've completed KYC for, and set `PAYMENT_MOCK_MODE=false`.

Then run the real migration flow instead of `seed_data.py`'s `db.create_all()`:
```bash
flask --app run.py db init
flask --app run.py db migrate -m "initial schema"
flask --app run.py db upgrade
```

The API will be at `http://localhost:5000` either way.

## Desktop, Android, and iPhone support

This is a browser-based application, so the same Flask web app runs on desktop computers, Android phones/tablets, and iPhones/iPads through the browser. The front end includes mobile-safe viewport settings and installable web-app metadata so users can add it to their home screen from Chrome on Android or Safari on iPhone.

- Desktop: open the app in any modern browser.
- Android: use Chrome and install from the browser menu, or open the PWA directly.
- iPhone/iPad: open in Safari and use "Add to Home Screen".

The app is designed for responsive browsing; no separate native codebase is required for cross-device use.

## Customer checkout on the Google Sheets app

For Vercel, set the project's **Root Directory** to the repository root (`.`).
The root `vercel.json` sends app and `/api/*` requests through `api/index.py`;
do not use `boutique_app` as the Vercel root because it is a separate legacy
app and does not contain the deployed API entrypoint.

The deployed `api/index.py` app stores customer accounts, addresses, orders,
and payments in Google Sheets. Its service account must have Editor access to
the configured spreadsheet; the required worksheets and columns are created
when first used. Configure `AT_USERNAME`, `AT_API_KEY`, and `AT_ENVIRONMENT`
for Africa's Talking; use the provider's sandbox credentials for testing.
OTP codes are sent by SMS and stored hashed in the `OtpChallenges` worksheet,
not returned to the browser. Cash on delivery is supported; mobile money
returns a configuration error unless `PAYMENT_MOCK_MODE=true` is explicitly
enabled for a demo.

Staff and owner dashboards use the same Sheets data for customer records,
orders, shifts, walk-in cash sales, stock counts, product submissions,
approvals, and reports. The owner-created staff account password is the one
entered in the dashboard and is stored hashed.

Product photo uploads require the Google Drive API to be enabled and
`GOOGLE_DRIVE_UPLOAD_FOLDER_ID` to identify a folder inside a Google Shared
Drive. Add the configured service account as a Shared Drive member with
permission to add files (for example, Contributor or higher); sharing a normal
My Drive folder with the service account does not provide it storage quota.
The Shared Drive's policy must allow public read-only access for product
images. Product batches can still be saved or submitted for approval if a
photo upload fails; the UI displays the Drive error and reports that the photo
was skipped.

## What's stubbed out (on purpose, per your request)

- `app/payments/providers.py` — MTN MoMo, Airtel Money, and M-Pesa each have
  a real class with the correct method names, config already wired to read
  your `.env` credentials, and step-by-step TODO comments showing exactly
  which endpoint to call and what to send, based on the API reference
  from our earlier conversation. Nothing makes a real network call yet —
  fill in the `requests.post(...)` calls once you have sandbox credentials.
- Once a provider's `initiate_payment` and `verify_callback` are implemented,
  the rest of the app (order finalization, stock deduction, points award)
  already works end-to-end and needs no changes.

## Security patterns baked into this project (reuse these on every client build)

1. **Ownership checked on every request, not just at login.**
   See `app/decorators.py` — `owns_order_or_staff` and
   `owns_user_record_or_staff` re-check `resource.owner_id == current_user.id`
   inside the request itself. A valid session is necessary but never
   sufficient on its own to read someone else's data.
2. **No raw SQL anywhere.** Every query goes through SQLAlchemy's ORM
   (`app/models.py` + query calls throughout), which parameterizes all
   user input automatically. Grep the codebase for `execute(` or `text(`
   before adding to it — if you ever need raw SQL, use
   `db.session.execute(text("..."), {"param": value})` with bound
   parameters, never an f-string.
3. **Admin key stays server-side.** `ADMIN_API_KEY` in `.env` is read only
   by `app/decorators.py::admin_key_required`, used for
   server-to-server/internal calls. The frontend only ever receives
   `PUBLIC_API_KEY` for its own limited use — the two are never the same
   value and the admin key is never rendered into any HTML/JS response.
4. **Every sensitive action is audited.** `log_audit_event()` is called
   on logins, failed access attempts, stock adjustments, discount changes,
   return decisions, and withdrawal reviews. `AuditLog` rows are never
   updated or deleted by any route in this codebase.

## Project layout

```
app/
  auth/        phone+OTP login, Google sign-in stub, staff login
  products/    public catalog, search, filters
  cart/        session-based cart before checkout
  orders/      checkout (stock locking), tracking, returns
  payments/    provider stubs + webhook handlers
  admin/       staff creation, stock adjustments, discounts, withdrawals
  loyalty/     client-facing points balance/withdrawal requests
  jobs/        background job that releases expired stock locks
  models.py    all database tables
  decorators.py access-control decorators (read this file first)
```

## Not yet built (flagged, not forgotten)

- Google ID token verification (stub in `app/auth/routes.py::google_login`)
- SMS/WhatsApp notification sending (marked TODO in `app/auth/routes.py`)
- Frontend (HTML/JS) — this is the API backend only
- Automated seasonal/aging-stock discount application job (rules are
  stored and `/api/products/on-sale` reads them; a scheduled job to apply
  `percent_off` to prices still needs to be added to `app/jobs/scheduler.py`)
