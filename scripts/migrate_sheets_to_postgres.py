"""Import Google Sheets records into the PostgreSQL compatibility store."""
import argparse
import json
import os

from dotenv import load_dotenv
from google.oauth2.service_account import Credentials
from sqlalchemy import select

load_dotenv()

from app import create_app
from app.extensions import db
from app.sheets_db import StoredRecord

SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"


def _spreadsheet():
    import gspread

    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        raise RuntimeError("Set GOOGLE_SERVICE_ACCOUNT_JSON for the one-time Sheets import.")
    info = json.loads(raw)
    if isinstance(info.get("private_key"), str):
        info["private_key"] = info["private_key"].replace("\\n", "\n")
    credentials = Credentials.from_service_account_info(info, scopes=[SHEETS_SCOPE])
    client = gspread.authorize(credentials)

    sheet_id = os.environ.get("GOOGLE_SHEET_ID", "").strip()
    sheet_name = os.environ.get("GOOGLE_SHEET_NAME", "").strip()
    if sheet_id:
        return client.open_by_key(sheet_id)
    if sheet_name:
        return client.open(sheet_name)
    raise RuntimeError("Set GOOGLE_SHEET_ID or GOOGLE_SHEET_NAME for the import.")


def migrate(dry_run=False):
    spreadsheet = _spreadsheet()
    totals = {"imported": 0, "skipped": 0}
    for worksheet in spreadsheet.worksheets():
        rows = worksheet.get_all_values()
        if not rows:
            continue
        headers = [str(value).strip().lower() for value in rows[0]]
        existing_rows = set(db.session.scalars(
            select(StoredRecord.source_row).where(
                StoredRecord.collection == worksheet.title,
                StoredRecord.source_row.is_not(None),
            )
        ))
        pending = []
        for source_row, values in enumerate(rows[1:], start=2):
            if not any(str(value).strip() for value in values):
                continue
            if source_row in existing_rows:
                totals["skipped"] += 1
                continue
            padded = values + [""] * max(0, len(headers) - len(values))
            data = {headers[index]: padded[index] for index in range(len(headers)) if headers[index]}
            pending.append(StoredRecord(
                collection=worksheet.title,
                source_row=source_row,
                data=data,
            ))
        if dry_run:
            totals["imported"] += len(pending)
            print(f"{worksheet.title}: {len(pending)} to import, {len(existing_rows)} already imported")
            continue
        db.session.add_all(pending)
        db.session.commit()
        totals["imported"] += len(pending)
        print(f"{worksheet.title}: imported {len(pending)} records")
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="show import counts without writing data")
    args = parser.parse_args()
    app = create_app()
    with app.app_context():
        totals = migrate(dry_run=args.dry_run)
    verb = "Would import" if args.dry_run else "Imported"
    print(f"{verb} {totals['imported']} records; skipped {totals['skipped']} already imported rows.")


if __name__ == "__main__":
    main()
