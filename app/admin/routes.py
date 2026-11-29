"""Google Sheets-backed staff administration and product-submission review."""
import json
import secrets
import string

from flask import Blueprint, jsonify, request, session
from werkzeug.security import generate_password_hash

from app.sheets_db import list_records, find_record_by, append_record, update_record, delete_record

admin_bp = Blueprint("admin", __name__, url_prefix="/api/admin")


def _admin_required():
    return bool(session.get("authenticated") and session.get("staff_role") in {"ADMIN", "OWNER"})


def _owner_required():
    return bool(session.get("authenticated") and session.get("staff_role") == "OWNER")


def _staff_id(row):
    return str(row.get("id") or row.get("_row_number"))


def _staff_role(row):
    role = str(row.get("role") or "STAFF").strip().upper()
    return "OWNER" if role == "ADMIN" else role


def _find_staff(identifier):
    for row in list_records("Staff"):
        if _staff_id(row) == str(identifier) or str(row.get("email", "")).lower() == str(identifier).lower():
            return row
    return None


def _temporary_password(length=12):
    alphabet = string.ascii_letters + string.digits + "!@#$%"
    return "".join(secrets.choice(alphabet) for _ in range(length))


@admin_bp.get("/staff")
def staff_list():
    if not _admin_required():
        return jsonify({"error": "Administrator access required."}), 403
    rows = list_records("Staff")
    return jsonify([{
        "id": _staff_id(row), "name": row.get("name", ""), "email": row.get("email", ""),
        "role": (row.get("role") or "STAFF").upper(),
        "active": str(row.get("is_active", row.get("active", "TRUE"))).strip().lower() not in {"false", "0", "no", "inactive"},
    } for row in rows])


@admin_bp.post("/staff")
def staff_create():
    if not _admin_required():
        return jsonify({"error": "Administrator access required."}), 403

    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    requested_role = str(data.get("role", "STAFF")).strip().upper()
    if not name or not email or "@" not in email:
        return jsonify({"error": "A valid name and email are required."}), 400
    if requested_role not in {"STAFF", "ADMIN", "OWNER"}:
        return jsonify({"error": "Role must be STAFF, ADMIN, or OWNER."}), 400
    if session.get("staff_role") != "OWNER" and requested_role != "STAFF":
        return jsonify({"error": "Only an owner can create admin or owner accounts."}), 403
    if find_record_by("Staff", "email", email):
        return jsonify({"error": "A staff account with this email already exists."}), 409

    temporary_password = _temporary_password()
    record = {
        "id": secrets.token_hex(8), "name": name, "email": email,
        "phone": str(data.get("phone", "")),
        "password": generate_password_hash(temporary_password, method="scrypt"),
        "password_hash": "", "role": requested_role,
        "is_active": "TRUE", "active": "TRUE", "must_change_password": "TRUE",
    }
    append_record("Staff", record, list(record.keys()))
    return jsonify({
        "success": True,
        "message": "Staff account created. Share the temporary password securely.",
        "staff": {"id": record["id"], "name": name, "email": email, "role": requested_role},
        "temporary_password": temporary_password,
    }), 201


@admin_bp.patch("/staff/<identifier>/status")
def staff_status(identifier):
    if not _admin_required():
        return jsonify({"error": "Administrator access required."}), 403
    row = _find_staff(identifier)
    if not row:
        return jsonify({"error": "Staff account not found."}), 404
    if str(row.get("email", "")).lower() == str(session.get("staff_email", "")).lower():
        return jsonify({"error": "You cannot change your own account status."}), 400
    if session.get("staff_role") != "OWNER" and _staff_role(row) != "STAFF":
        return jsonify({"error": "Only an owner can change an admin or owner account."}), 403

    active = bool((request.get_json(silent=True) or {}).get("active"))
    update_record("Staff", row["_row_number"], {"is_active": "TRUE" if active else "FALSE"})
    return jsonify({"success": True})


@admin_bp.delete("/staff/<identifier>")
def staff_delete(identifier):
    if not _admin_required():
        return jsonify({"error": "Administrator access required."}), 403
    row = _find_staff(identifier)
    if not row:
        return jsonify({"error": "Staff account not found."}), 404
    if str(row.get("email", "")).lower() == str(session.get("staff_email", "")).lower():
        return jsonify({"error": "You cannot delete your own account."}), 400
    if session.get("staff_role") != "OWNER" and _staff_role(row) != "STAFF":
        return jsonify({"error": "Only an owner can delete an admin or owner account."}), 403
    delete_record("Staff", row["_row_number"])
    return jsonify({"success": True})


@admin_bp.get("/product-submissions")
def submissions_list():
    if not session.get("authenticated"):
        return jsonify({"error": "Login required."}), 401
    rows = list_records("Submissions")
    result = []
    for row in rows:
        if (row.get("type") or "").lower() not in {"product", "product_submission"}:
            continue
        try:
            payload = json.loads(row.get("data_json") or "{}")
        except (TypeError, ValueError):
            payload = {}
        result.append({
            "id": row.get("id") or row.get("_row_number"),
            "payload": payload,
            "status": row.get("status") or "pending",
            "submitted_by_name": row.get("submitted_by") or "Staff",
        })
    return jsonify(result)


@admin_bp.post("/product-submissions/<identifier>/review")
def review_submission(identifier):
    if not _owner_required():
        return jsonify({"error": "Owner access required."}), 403
    row = next((item for item in list_records("Submissions")
                if str(item.get("id") or item.get("_row_number")) == str(identifier)), None)
    if not row:
        return jsonify({"error": "Submission not found."}), 404
    if (row.get("status") or "pending").lower() != "pending":
        return jsonify({"error": "This submission has already been reviewed."}), 409

    approve = bool((request.get_json(silent=True) or {}).get("approve"))
    update_record("Submissions", row["_row_number"], {
        "status": "approved" if approve else "rejected",
        "reviewed_by": session.get("staff_email", "owner"),
    })
    if approve:
        try:
            payload = json.loads(row.get("data_json") or "{}")
        except (TypeError, ValueError):
            return jsonify({"error": "Submission data is invalid."}), 400
        from app.products.routes import _save_product
        _save_product(payload)
    return jsonify({"success": True, "status": "approved" if approve else "rejected"})
