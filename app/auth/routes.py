"""Google Sheets-backed staff authentication and account session identity."""
import hmac
import os
import re
import secrets
import time

import requests
from flask import Blueprint, current_app, jsonify, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import limiter
from app.sheets_db import (
    append_record,
    ensure_headers,
    find_record_by,
    list_records,
    update_record,
    update_record_field,
)

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")
CUSTOMER_HEADERS = ["id", "name", "phone", "password_hash", "points_balance", "created_at"]
OTP_HEADERS = ["id", "phone", "code_hash", "expires_at", "attempts", "status", "created_at"]
OTP_TTL_SECONDS = 300


def _normalized_role(staff):
    role = str(staff.get("role", "STAFF")).strip().upper()
    if role == "ADMIN":
        role = "OWNER"
    return role


def _verify_password(staff, supplied_password):
    stored = str(staff.get("password", "") or "").strip()
    if not stored:
        return False, False
    if stored.startswith(("scrypt:", "pbkdf2:")):
        try:
            return check_password_hash(stored, supplied_password), False
        except (ValueError, TypeError):
            return False, False
    if hmac.compare_digest(stored.encode("utf-8"), supplied_password.encode("utf-8")):
        upgraded = generate_password_hash(supplied_password, method="scrypt")
        update_record_field("Staff", staff["_row_number"], "password", upgraded)
        return True, True
    return False, False


def _customer_rows():
    ensure_headers("Customers", CUSTOMER_HEADERS)
    return list_records("Customers")


def _find_customer(phone):
    normalized_phone = str(phone).strip()
    return next(
        (row for row in _customer_rows() if str(row.get("phone", "")).strip() == normalized_phone),
        None,
    )


def _normalize_phone(phone):
    value = str(phone or "").strip()
    if not value or not re.fullmatch(r"[+0-9\s().-]+", value):
        return None

    digits = re.sub(r"[^0-9]", "", value)
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 10 and digits.startswith("0"):
        digits = "256" + digits[1:]
    elif len(digits) == 9 and digits[0] in {"3", "7"}:
        digits = "256" + digits

    if not 8 <= len(digits) <= 15 or digits.startswith("0"):
        return None
    return f"+{digits}"


def _send_customer_otp(phone, code):
    api_key = os.environ.get("AT_API_KEY", "").strip()
    username = os.environ.get("AT_USERNAME", "").strip()
    environment = os.environ.get("AT_ENVIRONMENT", "production").strip().lower()
    sender_id = os.environ.get("AT_SENDER_ID", "").strip()
    if not api_key or not username or environment not in {"production", "sandbox"}:
        return False, "SMS is not configured. Set AT_USERNAME, AT_API_KEY, and AT_ENVIRONMENT in the deployment settings.", 503

    endpoint = (
        "https://api.sandbox.africastalking.com/version1/messaging"
        if environment == "sandbox"
        else "https://api.africastalking.com/version1/messaging"
    )
    payload = {
        "username": username,
        "to": phone,
        "message": f"Your Bethel Boutique verification code is {code}. It expires in 5 minutes. Do not share it.",
    }
    if sender_id:
        payload["from"] = sender_id

    try:
        response = requests.post(
            endpoint,
            headers={"apiKey": api_key, "Accept": "application/json"},
            data=payload,
            timeout=15,
        )
        response.raise_for_status()
        result = response.json()
    except requests.RequestException:
        current_app.logger.exception("Africa's Talking OTP request failed.")
        return False, "Could not send the verification SMS. Please try again.", 502
    except ValueError:
        current_app.logger.error("Africa's Talking returned an invalid OTP response.")
        return False, "SMS service returned an invalid response.", 502

    if not isinstance(result, dict):
        current_app.logger.error("Africa's Talking returned an invalid OTP response.")
        return False, "SMS service returned an invalid response.", 502
    message_data = result.get("SMSMessageData")
    recipients = message_data.get("Recipients") if isinstance(message_data, dict) else None
    if not isinstance(recipients, list) or not recipients or not isinstance(recipients[0], dict):
        current_app.logger.error("Africa's Talking OTP response did not include a recipient result.")
        return False, "SMS service did not confirm delivery.", 502

    recipient = recipients[0]
    status = str(recipient.get("status", "")).strip().lower()
    try:
        status_code = int(recipient.get("statusCode", 0))
    except (TypeError, ValueError):
        status_code = 0
    if status not in {"success", "queued"} and status_code not in {100, 101, 102}:
        current_app.logger.warning("Africa's Talking rejected an OTP SMS with status %s.", status_code)
        return False, "SMS service could not send the verification code.", 502
    return True, "Verification code sent.", 200


def _otp_rows(phone):
    ensure_headers("OtpChallenges", OTP_HEADERS)
    return [
        row for row in list_records("OtpChallenges")
        if str(row.get("phone", "")) == phone
    ]


def _latest_otp(phone):
    challenges = [
        row for row in _otp_rows(phone)
        if str(row.get("status", "")) == "active"
    ]
    return max(challenges, key=lambda row: float(row.get("created_at") or 0), default=None)


@auth_bp.post("/staff-login")
@limiter.limit("5 per minute")
def staff_login():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"success": False, "message": "A JSON request is required."}), 400

    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))
    if not email or not password:
        return jsonify({"success": False, "message": "Email and password are required."}), 400

    try:
        staff = find_record_by("Staff", "email", email)
        if not staff:
            return jsonify({"success": False, "message": "Invalid email or password."}), 401

        valid, upgraded = _verify_password(staff, password)
        if not valid:
            return jsonify({"success": False, "message": "Invalid email or password."}), 401

        active = str(staff.get("is_active", staff.get("active", "TRUE"))).strip().lower()
        if active in {"false", "0", "no", "inactive"}:
            return jsonify({"success": False, "message": "This account is inactive."}), 403

        role = _normalized_role(staff)
        if role not in {"STAFF", "OWNER"}:
            return jsonify({"success": False, "message": "This account is not authorized."}), 403

        session.clear()
        session.permanent = True
        session["staff_id"] = str(staff.get("id") or email)
        session["staff_email"] = email
        session["staff_name"] = str(staff.get("name", "")).strip() or email
        session["staff_role"] = role
        session["authenticated"] = True
        session["account_type"] = "staff"

        identity = {"id": session["staff_id"], "email": email, "name": session["staff_name"], "role": role.lower()}
        return jsonify({"success": True, "message": "Login successful.", "password_upgraded": upgraded, "staff": identity, **identity}), 200
    except Exception:
        return jsonify({"success": False, "message": "Login service is temporarily unavailable. Check server logs."}), 500


@auth_bp.get("/me")
def get_current_staff():
    if not session.get("authenticated"):
        return jsonify({"authenticated": False}), 401

    if session.get("account_type") == "customer":
        return jsonify({
            "authenticated": True,
            "id": session["customer_id"],
            "name": session["customer_name"],
            "phone": session["customer_phone"],
            "role": "client",
            "points_balance": int(session.get("customer_points_balance", 0)),
        }), 200

    role = str(session.get("staff_role", "STAFF")).lower()
    identity = {
        "authenticated": True,
        "id": session.get("staff_id"),
        "email": session.get("staff_email"),
        "name": session.get("staff_name") or session.get("staff_email"),
        "role": role,
    }
    identity["staff"] = {"id": identity["id"], "email": identity["email"], "name": identity["name"], "role": role}
    return jsonify(identity), 200


@auth_bp.post("/logout")
def staff_logout():
    session.clear()
    return jsonify({"success": True, "message": "Logged out successfully."}), 200


@auth_bp.post("/otp/request")
@limiter.limit("5 per minute")
def request_customer_otp():
    data = request.get_json(silent=True) or {}
    phone = _normalize_phone(data.get("phone"))
    if not phone:
        return jsonify({"error": "Enter a valid phone number with country code, or a Ugandan mobile number."}), 400

    recent_requests = _otp_rows(phone)
    last_request = max(recent_requests, key=lambda row: float(row.get("created_at") or 0), default=None)
    if last_request and time.time() - float(last_request.get("created_at") or 0) < 60:
        return jsonify({"error": "Please wait before requesting another verification code."}), 429

    code = f"{secrets.randbelow(1_000_000):06d}"
    created_at = time.time()
    row_number = append_record("OtpChallenges", {
        "id": secrets.token_hex(8),
        "phone": phone,
        "code_hash": generate_password_hash(code, method="scrypt"),
        "expires_at": created_at + OTP_TTL_SECONDS,
        "attempts": 0,
        "status": "active",
        "created_at": created_at,
    }, OTP_HEADERS)
    sent, message, status = _send_customer_otp(phone, code)
    if not sent:
        update_record("OtpChallenges", row_number, {"status": "failed"})
        return jsonify({"error": message}), status
    return jsonify({"message": message}), 200


@auth_bp.post("/otp/verify")
@limiter.limit("10 per minute")
def verify_customer_otp():
    data = request.get_json(silent=True) or {}
    phone = _normalize_phone(data.get("phone"))
    code = str(data.get("code", "")).strip()
    name = str(data.get("name", "")).strip()
    if not phone:
        return jsonify({"error": "Enter a valid phone number with country code, or a Ugandan mobile number."}), 400

    challenge = _latest_otp(phone)
    now = time.time()
    try:
        attempts = int(challenge.get("attempts", 0)) if challenge else 0
        expires_at = float(challenge.get("expires_at", 0)) if challenge else 0
        code_matches = bool(challenge) and check_password_hash(str(challenge.get("code_hash", "")), code)
    except (TypeError, ValueError):
        code_matches = False
        attempts = 0
        expires_at = 0

    if not challenge or expires_at < now or attempts >= 5 or not code_matches:
        if challenge:
            attempts += 1
            update_record("OtpChallenges", challenge["_row_number"], {
                "attempts": attempts,
                "status": "expired" if expires_at < now else ("locked" if attempts >= 5 else "active"),
            })
        return jsonify({"error": "The verification code is invalid or expired."}), 401

    customer = _find_customer(phone)
    if not customer and not name:
        return jsonify({"error": "Name is required to create a customer account."}), 400

    if not customer:
        customer = {
            "id": secrets.token_hex(8),
            "name": name,
            "phone": phone,
            "password_hash": "",
            "points_balance": 0,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        append_record("Customers", customer, CUSTOMER_HEADERS)

    cart = session.get("cart")
    update_record("OtpChallenges", challenge["_row_number"], {"status": "verified"})
    session.clear()
    if isinstance(cart, dict):
        session["cart"] = cart
    session.permanent = True
    session["authenticated"] = True
    session["account_type"] = "customer"
    session["customer_id"] = str(customer.get("id") or customer.get("_row_number"))
    session["customer_name"] = str(customer.get("name", "")).strip()
    session["customer_phone"] = phone
    session["customer_points_balance"] = int(float(customer.get("points_balance") or 0))
    return jsonify({
        "message": "Signed in successfully.",
        "user_id": session["customer_id"],
        "role": "client",
    }), 200


@auth_bp.post("/set-password")
def set_customer_payment_password():
    if not session.get("authenticated") or session.get("account_type") != "customer":
        return jsonify({"error": "Customer sign-in is required."}), 401

    data = request.get_json(silent=True) or {}
    password = str(data.get("password", ""))
    if len(password) < 8:
        return jsonify({"error": "Payment password must be at least 8 characters."}), 400

    customer = next(
        (row for row in _customer_rows() if str(row.get("id", "")) == str(session["customer_id"])),
        None,
    )
    if not customer:
        return jsonify({"error": "Customer account not found."}), 404

    update_record_field(
        "Customers",
        customer["_row_number"],
        "password_hash",
        generate_password_hash(password, method="scrypt"),
    )
    return jsonify({"message": "Payment password saved."}), 200
