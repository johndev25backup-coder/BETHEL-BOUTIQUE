"""Create the first owner login in the PostgreSQL-backed app."""
import argparse
import getpass
import secrets

from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

load_dotenv()

from app import create_app
from app.extensions import db
from app.sheets_db import append_record, find_record_by


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    args = parser.parse_args()
    email = args.email.strip().lower()
    name = args.name.strip()
    if "@" not in email or not name:
        parser.error("Provide a valid email address and non-empty name.")
    password = getpass.getpass("Owner password (minimum 12 characters): ")
    confirmation = getpass.getpass("Confirm owner password: ")
    if len(password) < 12 or password != confirmation:
        parser.error("Passwords must match and be at least 12 characters.")

    app = create_app()
    with app.app_context():
        if find_record_by("Staff", "email", email):
            parser.error("A staff account with that email already exists.")
        append_record("Staff", {
            "id": secrets.token_hex(8),
            "name": name,
            "email": email,
            "password": generate_password_hash(password, method="scrypt"),
            "password_hash": "",
            "role": "OWNER",
            "is_active": "TRUE",
            "active": "TRUE",
        })
    print(f"Created owner account for {email}.")


if __name__ == "__main__":
    main()
