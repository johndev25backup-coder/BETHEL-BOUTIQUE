"""Google Sheets-backed staff administration."""
import json
import secrets

from flask import Blueprint, jsonify, request, session
from werkzeug.security import generate_password_hash

from app.products.routes import PRODUCT_HEADERS, _normalize_product
from app.sheets_db import append_record, delete_record, ensure_headers, find_record_by, list_records, update_record

admin_bp = Blueprint("admin", __name__, url_prefix="/api/admin")
SUBMISSION_HEADERS = [
    "id", "type", "batch_id", "data_json", "status", "submitted_by",
    "submitted_by_name", "created_at", "reviewed_by",
]


def _authenticated():
    return bool(session.get("authenticated"))


def _owner_required():
    return bool(_authenticated() and session.get("staff_role") == "OWNER")


def _admin_required():
    return bool(_authenticated() and session.get("staff_role") in {"OWNER", "STAFF"})


def _staff_id(row):
    return str(row.get("id") or row.get("_row_number"))


def _find_staff(identifier):
    for row in list_records("Staff"):
        if _staff_id(row) == str(identifier) or str(row.get("email", "")).lower() == str(identifier).lower():
            return row
    return None


@admin_bp.get("/staff")
def staff_list():
    if not _owner_required():
        return jsonify({"error": "Owner access required."}), 403
    result = []
    for row in list_records("Staff"):
        role = str(row.get("role") or "STAFF").strip().upper()
        if role == "ADMIN":
            role = "OWNER"
        active = str(row.get("is_active", row.get("active", "TRUE"))).strip().lower() not in {"false", "0", "no", "inactive"}
        result.append({"id": _staff_id(row), "name": row.get("name", ""), "email": row.get("email", ""), "role": role, "active": active})
    return jsonify(result), 200


@admin_bp.post("/staff")
def staff_create():
    if not _owner_required():
        return jsonify({"error": "Owner access required."}), 403
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    role = str(data.get("role", "staff")).strip().upper()
    if role == "ADMIN":
        role = "OWNER"
    if not name or "@" not in email or len(password) < 8:
        return jsonify({"error": "A valid name, email, and password of at least 8 characters are required."}), 400
    if role not in {"STAFF", "OWNER"}:
        return jsonify({"error": "Role must be STAFF or OWNER."}), 400
    if find_record_by("Staff", "email", email):
        return jsonify({"error": "A staff account with this email already exists."}), 409

    record = {
        "id": secrets.token_hex(8), "name": name, "email": email,
        "password": generate_password_hash(password, method="scrypt"),
        "password_hash": "", "role": role, "is_active": "TRUE", "active": "TRUE",
    }
    append_record("Staff", record, list(record.keys()))
    return jsonify({"success": True, "staff": {"id": record["id"], "name": name, "email": email, "role": role}}), 201


@admin_bp.patch("/staff/<identifier>/status")
def staff_status(identifier):
    if not _owner_required():
        return jsonify({"error": "Owner access required."}), 403
    row = _find_staff(identifier)
    if not row:
        return jsonify({"error": "Staff account not found."}), 404
    if str(row.get("email", "")).lower() == str(session.get("staff_email", "")).lower():
        return jsonify({"error": "You cannot change your own account status."}), 400
    active = bool((request.get_json(silent=True) or {}).get("active"))
    update_record("Staff", row["_row_number"], {"is_active": "TRUE" if active else "FALSE"})
    return jsonify({"success": True})


@admin_bp.delete("/staff/<identifier>")
def staff_delete(identifier):
    if not _owner_required():
        return jsonify({"error": "Owner access required."}), 403
    row = _find_staff(identifier)
    if not row:
        return jsonify({"error": "Staff account not found."}), 404
    if str(row.get("email", "")).lower() == str(session.get("staff_email", "")).lower():
        return jsonify({"error": "You cannot delete your own account."}), 400
    delete_record("Staff", row["_row_number"])
    return jsonify({"success": True})


@admin_bp.get("/product-submissions")
def submissions_list():
    if not _authenticated():
        return jsonify({"error": "Login required."}), 401

    ensure_headers("Submissions", SUBMISSION_HEADERS)
    result = []
    for row in list_records("Submissions"):
        if str(row.get("type") or "").lower() not in {"product", "product_submission"}:
            continue
        try:
            payload = json.loads(row.get("data_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            payload = {}
        result.append({
            "id": row.get("id") or row.get("_row_number"),
            "payload": payload,
            "status": row.get("status") or "pending",
            "submitted_by_name": row.get("submitted_by_name") or row.get("submitted_by") or "Staff",
        })
    return jsonify(result), 200


@admin_bp.post("/product-submissions/<identifier>/review")
def review_submission(identifier):
    if not _owner_required():
        return jsonify({"error": "Owner access required."}), 403

    ensure_headers("Submissions", SUBMISSION_HEADERS)
    row = next((item for item in list_records("Submissions")
                if str(item.get("id") or item.get("_row_number")) == str(identifier)), None)
    if not row:
        return jsonify({"error": "Submission not found."}), 404
    if str(row.get("status") or "pending").lower() != "pending":
        return jsonify({"error": "This submission has already been reviewed."}), 409

    approve = bool((request.get_json(silent=True) or {}).get("approve"))
    if approve:
        try:
            product = _normalize_product(json.loads(row.get("data_json") or "{}"))
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            return jsonify({"error": f"Could not approve this product: {exc}"}), 400
        if any(
            str(existing.get("sku", "")).strip().lower() == product["sku"].lower()
            for existing in list_records("Products")
        ):
            return jsonify({"error": "A product with this SKU already exists."}), 409
        append_record("Products", product, PRODUCT_HEADERS)

    update_record("Submissions", row["_row_number"], {
        "status": "approved" if approve else "rejected",
        "reviewed_by": session.get("staff_email") or session.get("staff_id") or "owner",
    })
    return jsonify({"success": True, "status": "approved" if approve else "rejected"}), 200
