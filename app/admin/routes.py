"""Google Sheets-backed staff administration and product-submission review."""
import secrets, string
from flask import Blueprint, jsonify, request, session
from werkzeug.security import generate_password_hash
from app.sheets_db import (list_records, find_record_by, append_record, update_record, delete_record, ensure_headers)

admin_bp = Blueprint("admin", __name__, url_prefix="/api/admin")

def _admin_required():
    return bool(session.get("authenticated") and session.get("staff_role") in {"ADMIN", "OWNER"})

def _staff_id(row):
    return str(row.get("id") or row.get("_row_number"))

def _find_staff(identifier):
    for row in list_records("Staff"):
        if _staff_id(row) == str(identifier) or row.get("email", "").lower() == str(identifier).lower():
            return row
    return None

def _temporary_password(length=12):
    alphabet = string.ascii_letters + string.digits + "!@#$%"
    return ''.join(secrets.choice(alphabet) for _ in range(length))

@admin_bp.get("/staff")
def staff_list():
    if not _admin_required(): return jsonify({"error":"Administrator access required."}), 403
    rows = list_records("Staff")
    return jsonify([{
        "id": _staff_id(r), "name": r.get("name", ""), "email": r.get("email", ""),
        "role": (r.get("role") or "STAFF").upper(),
        "active": str(r.get("is_active", r.get("active", "TRUE"))).strip().lower() not in {"false","0","no","inactive"}
    } for r in rows])

@admin_bp.post("/staff")
def staff_create():
    if not _admin_required(): return jsonify({"error":"Administrator access required."}), 403
    data = request.get_json(silent=True) or {}
    name, email = str(data.get("name", "")).strip(), str(data.get("email", "")).strip().lower()
    role = str(data.get("role", "STAFF")).strip().upper()
    if not name or not email or "@" not in email: return jsonify({"error":"A valid name and email are required."}), 400
    if role not in {"STAFF", "ADMIN", "OWNER"}: return jsonify({"error":"Role must be STAFF or ADMIN."}), 400
    if find_record_by("Staff", "email", email): return jsonify({"error":"A staff account with this email already exists."}), 409
    temp = _temporary_password()
    # Existing sheet headers are retained; missing fields are appended safely.
    record = {"id": secrets.token_hex(8), "name": name, "email": email, "phone": str(data.get("phone", "")),
              "password": generate_password_hash(temp, method="scrypt"), "password_hash": "",
              "role": role, "is_active": "TRUE", "active": "TRUE", "must_change_password": "TRUE"}
    append_record("Staff", record, list(record.keys()))
    return jsonify({"success":True,"message":"Staff account created. Share the temporary password securely.",
                    "staff":{"id":record["id"],"name":name,"email":email,"role":role},
                    "temporary_password":temp}), 201

@admin_bp.patch("/staff/<identifier>/status")
def staff_status(identifier):
    if not _admin_required(): return jsonify({"error":"Administrator access required."}), 403
    row = _find_staff(identifier)
    if not row: return jsonify({"error":"Staff account not found."}), 404
    active = bool((request.get_json(silent=True) or {}).get("active"))
    update_record("Staff", row["_row_number"], {"is_active":"TRUE" if active else "FALSE"})
    return jsonify({"success":True})

@admin_bp.delete("/staff/<identifier>")
def staff_delete(identifier):
    if not _admin_required(): return jsonify({"error":"Administrator access required."}), 403
    row = _find_staff(identifier)
    if not row: return jsonify({"error":"Staff account not found."}), 404
    if row.get("email", "").lower() == str(session.get("staff_email", "")).lower():
        return jsonify({"error":"You cannot delete your own account."}), 400
    delete_record("Staff", row["_row_number"])
    return jsonify({"success":True})

@admin_bp.get("/product-submissions")
def submissions_list():
    if not session.get("authenticated"): return jsonify({"error":"Login required."}), 401
    rows = list_records("Submissions")
    result=[]
    for r in rows:
        if (r.get("type") or "").lower() not in {"product", "product_submission"}: continue
        import json
        try: payload=json.loads(r.get("data_json") or "{}")
        except Exception: payload={}
        result.append({"id":r.get("id") or r.get("_row_number"),"payload":payload,"status":r.get("status") or "pending","submitted_by_name":r.get("submitted_by") or "Staff"})
    return jsonify(result)

@admin_bp.post("/product-submissions/<identifier>/review")
def review_submission(identifier):
    if not _admin_required(): return jsonify({"error":"Administrator access required."}), 403
    import json
    row=next((r for r in list_records("Submissions") if str(r.get("id") or r.get("_row_number"))==str(identifier)),None)
    if not row: return jsonify({"error":"Submission not found."}),404
    approve=bool((request.get_json(silent=True) or {}).get("approve"))
    update_record("Submissions",row["_row_number"],{"status":"approved" if approve else "rejected","reviewed_by":session.get("staff_email", "admin")})
    if approve:
        try: payload=json.loads(row.get("data_json") or "{}")
        except Exception: payload={}
        from app.products.routes import _save_product
        _save_product(payload)
    return jsonify({"success":True,"status":"approved" if approve else "rejected"})
