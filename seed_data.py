"""Seed local demo accounts and one product; never run this in production."""
import json
import secrets

from werkzeug.security import generate_password_hash

from app import create_app
from app.products.routes import PRODUCT_HEADERS
from app.sheets_db import append_record, find_record_by, list_records

app = create_app()

with app.app_context():
    if not app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:"):
        raise RuntimeError("seed_data.py only runs against local SQLite. Refusing to seed a non-local database.")

    if not find_record_by("Staff", "email", "owner@example.com"):
        append_record("Staff", {
            "id": secrets.token_hex(8),
            "name": "Shop Owner",
            "email": "owner@example.com",
            "password": generate_password_hash("ChangeMe123!", method="scrypt"),
            "password_hash": "",
            "role": "OWNER",
            "is_active": "TRUE",
            "active": "TRUE",
        })
        print("Created demo owner: owner@example.com / ChangeMe123!")

    if not find_record_by("Staff", "email", "staff@example.com"):
        append_record("Staff", {
            "id": secrets.token_hex(8),
            "name": "Shop Staff",
            "email": "staff@example.com",
            "password": generate_password_hash("ChangeMe123!", method="scrypt"),
            "password_hash": "",
            "role": "STAFF",
            "is_active": "TRUE",
            "active": "TRUE",
        })
        print("Created demo staff: staff@example.com / ChangeMe123!")

    if not any(row.get("sku") == "ANKARA-001" for row in list_records("Products")):
        append_record("Products", {
            "id": secrets.token_hex(8),
            "name": "Ankara Print Dress",
            "sku": "ANKARA-001",
            "barcode": "ANKARA-001",
            "category": "Ladies' Wear",
            "price": "85000",
            "size": "M",
            "colour": "Red",
            "age_range": "",
            "stock_qty": "10",
            "description": "Vibrant Ankara print dress, tailored fit.",
            "photo_urls": json.dumps([]),
            "sale_amount": "0",
            "is_active": "TRUE",
            "created_at": "",
        }, PRODUCT_HEADERS)
        print("Created demo product: Ankara Print Dress")
