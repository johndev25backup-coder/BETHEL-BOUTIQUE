"""One-time browser-based bootstrap for the first owner account."""
import hmac
import os
import secrets

from flask import Blueprint, current_app, jsonify, render_template, request
from werkzeug.security import generate_password_hash

from app.extensions import limiter
from app.sheets_db import append_record, find_record_by, list_records

setup_bp = Blueprint("setup", __name__)


def _owner_exists():
    return any(
        str(row.get("role", "")).strip().upper() in {"OWNER", "ADMIN"}
        for row in list_records("Staff")
    )


@setup_bp.get("/setup-owner")
def owner_setup_page():
    if not os.environ.get("SETUP_KEY", "").strip():
        return "Owner setup is disabled.", 404
    if _owner_exists():
        return "Owner setup is already complete.", 410
    return render_template("setup_owner.html")


@setup_bp.post("/setup-owner")
@limiter.limit("5 per hour")
def create_first_owner():
    setup_key = os.environ.get("SETUP_KEY", "").strip()
    if not setup_key:
        return jsonify({"error": "Owner setup is disabled."}), 404

    data = request.get_json(silent=True) or {}
    supplied_key = str(data.get("setup_key", ""))
    if not hmac.compare_digest(setup_key, supplied_key):
        return jsonify({"error": "Setup key is incorrect."}), 403
    if _owner_exists():
        return jsonify({"error": "Owner setup is already complete."}), 410

    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    if not name or "@" not in email or len(password) < 12:
        return jsonify({"error": "Enter a name, valid email, and password with at least 12 characters."}), 400
    if find_record_by("Staff", "email", email):
        return jsonify({"error": "A staff account with this email already exists."}), 409

    record = {
        "id": secrets.token_hex(8),
        "name": name,
        "email": email,
        "password": generate_password_hash(password, method="scrypt"),
        "password_hash": "",
        "role": "OWNER",
        "is_active": "TRUE",
        "active": "TRUE",
    }
    append_record("Staff", record, list(record.keys()))
    current_app.logger.info("Initial owner account created through the setup page.")
    return jsonify({"success": True, "message": "Owner account created. You can now sign in."}), 201
