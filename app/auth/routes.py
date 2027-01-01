import random
from datetime import datetime, timedelta

import bcrypt
from flask import Blueprint, jsonify, request, session
from flask_login import current_user, login_required, login_user, logout_user

from app.decorators import log_audit_event
from app.extensions import db, limiter
from app.models import User, UserRole

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")

# In-memory OTP store for demo purposes only.
# In production, back this with Redis (with an expiry) rather than a
# plain dict, since this dict is lost on restart and doesn't scale
# beyond a single process.
_OTP_STORE = {}
OTP_TTL_SECONDS = 300

def _normalize_phone(phone: str) -> str:
    """Normalize Uganda-focused phone numbers to international format without +."""
    phone = (phone or "").strip().replace(" ", "").replace("-", "")
    if phone.startswith("+"):
        phone = phone[1:]
    if phone.startswith("0"):
        phone = "256" + phone[1:]
    return phone



def _hash_password(raw_password: str) -> str:
    return bcrypt.hashpw(raw_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _check_password(raw_password: str, hashed: str) -> bool:
    if not hashed:
        return False
    return bcrypt.checkpw(raw_password.encode("utf-8"), hashed.encode("utf-8"))


@auth_bp.route("/otp/request", methods=["POST"])
@limiter.limit("5 per minute")  # blunts OTP-spam / brute force
def request_otp():
    """
    Request a phone OTP.

    - If Africa's Talking is configured, the code is sent by SMS and never
      returned in the JSON body (production-safe).
    - If SMS is not configured (local demo), the code is returned as
      debug_otp so the flow remains testable without an AT account.
    - If SMS is configured but the provider fails, return 503 so the
      client can retry instead of silently exposing the code.
    """
    from flask import current_app
    from app.sms import is_sms_configured, send_otp_sms

    data = request.get_json(silent=True) or {}
    phone = _normalize_phone(data.get("phone") or "")
    if not phone:
        return jsonify({"error": "phone is required"}), 400
    if not phone.isdigit() or len(phone) < 10:
        return jsonify({"error": "invalid phone number"}), 400

    code = f"{random.randint(0, 999999):06d}"
    _OTP_STORE[phone] = {
        "code": code,
        "expires_at": datetime.utcnow() + timedelta(seconds=OTP_TTL_SECONDS),
    }

    if is_sms_configured():
        result = send_otp_sms(phone, code, ttl_minutes=OTP_TTL_SECONDS // 60)
        if not result.success:
            log_audit_event(
                action="otp_sms_failed",
                details={"phone": phone, "error": result.error},
            )
            return jsonify({
                "error": "Unable to send verification SMS. Please try again shortly.",
                "detail": result.error,
            }), 503

        log_audit_event(
            action="otp_sms_sent",
            details={"phone": phone, "message_id": result.message_id},
        )
        return jsonify({
            "message": "OTP sent",
            "sms": True,
            "message_id": result.message_id,
        }), 200

    # Demo / local mode – no SMS credentials
    log_audit_event(action="otp_debug_issued", details={"phone": phone})
    return jsonify({
        "message": "OTP generated (SMS not configured – demo mode)",
        "sms": False,
        "debug_otp": code,
    }), 200


@auth_bp.route("/otp/verify", methods=["POST"])
@limiter.limit("10 per minute")
def verify_otp_and_login():
    data = request.get_json(silent=True) or {}
    phone = _normalize_phone(data.get("phone") or "")
    code = (data.get("code") or "").strip()
    name = (data.get("name") or "").strip()

    record = _OTP_STORE.get(phone)
    if not record or record["code"] != code or datetime.utcnow() > record["expires_at"]:
        log_audit_event(action="otp_verify_failed", details={"phone": phone})
        return jsonify({"error": "invalid or expired code"}), 401

    del _OTP_STORE[phone]

    user = User.query.filter_by(phone=phone).first()
    if user is None:
        if not name:
            return jsonify({"error": "name is required for new accounts"}), 400
        user = User(name=name, phone=phone, role=UserRole.CLIENT)
        db.session.add(user)
        db.session.commit()
        log_audit_event(action="user_registered", entity_type="user", entity_id=user.id, details={"via": "phone_otp"})

    login_user(user)
    log_audit_event(action="login_success", entity_type="user", entity_id=user.id, details={"via": "phone_otp"})
    return jsonify({"message": "logged in", "user_id": user.id, "role": user.role.value}), 200


@auth_bp.route("/google", methods=["POST"])
@limiter.limit("10 per minute")
def google_login():
    """
    Expects a verified Google ID token from the frontend (obtained via
    Google Sign-In). Verify it server-side before trusting any claims -
    never trust a "google_sub"/email sent raw from the client without
    verifying the token signature against Google's public keys.

    TODO: plug in google-auth / authlib token verification here using
    GOOGLE_CLIENT_ID from config. This stub assumes verification already
    happened and a verified payload was produced, to keep the ownership/
    account-linking logic clear.
    """
    data = request.get_json(silent=True) or {}
    id_token = data.get("id_token")
    if not id_token:
        return jsonify({"error": "id_token is required"}), 400

    # TODO: replace with real verification, e.g.:
    #   from google.oauth2 import id_token as google_id_token
    #   from google.auth.transport import requests as google_requests
    #   payload = google_id_token.verify_oauth2_token(
    #       id_token, google_requests.Request(), current_app.config["GOOGLE_CLIENT_ID"]
    #   )
    #   google_sub, email, name = payload["sub"], payload["email"], payload.get("name")
    return jsonify({
        "error": "Google verification not yet configured - see TODO in app/auth/routes.py"
    }), 501


@auth_bp.route("/complete-profile", methods=["POST"])
@login_required
def complete_profile():
    """
    A client who signed up via Google must add a phone number before they
    can check out, since delivery calls and mobile-money payments both
    require one.
    """
    data = request.get_json(silent=True) or {}
    phone = (data.get("phone") or "").strip()
    if not phone:
        return jsonify({"error": "phone is required"}), 400

    existing = User.query.filter_by(phone=phone).first()
    if existing and existing.id != current_user.id:
        return jsonify({"error": "phone already in use"}), 409

    current_user.phone = phone
    db.session.commit()
    return jsonify({"message": "profile updated"}), 200


@auth_bp.route("/staff-login", methods=["POST"])
@limiter.limit("10 per minute")
def staff_login():
    """
    Staff/owner accounts use email+password only (no Google login) to keep
    the admin-capable login surface smaller. Staff accounts are created by
    an owner via the admin blueprint, not through self-registration.
    """
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    user = User.query.filter_by(email=email).first()
    if (
        not user
        or user.role not in (UserRole.STAFF, UserRole.OWNER)
        or not user.is_active_account
        or not _check_password(password, user.password_hash)
    ):
        log_audit_event(action="staff_login_failed", details={"email": email})
        return jsonify({"error": "invalid credentials"}), 401

    login_user(user)
    log_audit_event(action="login_success", entity_type="user", entity_id=user.id, details={"via": "staff_password"})
    return jsonify({"message": "logged in", "user_id": user.id, "role": user.role.value}), 200


@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    log_audit_event(action="logout", entity_type="user", entity_id=current_user.id)
    logout_user()
    return jsonify({"message": "logged out"}), 200


@auth_bp.route("/me", methods=["GET"])
def me():
    """
    Returns the currently authenticated user, or a clear unauthenticated
    response. Never accepts a user_id parameter – this route can only
    ever return the caller's own data.
    """
    if not current_user.is_authenticated:
        return jsonify({"authenticated": False}), 401

    return jsonify({
        "authenticated": True,
        "id": current_user.id,
        "name": current_user.name,
        "phone": current_user.phone,
        "email": current_user.email,
        "role": current_user.role.value,
        "points_balance": current_user.points_balance,
    }), 200


@auth_bp.route("/set-password", methods=["POST"])
@login_required
@limiter.limit("5 per minute")
def set_password():
    """
    Allow a logged-in user (usually staff) to set or change their password.
    Requires current password if one already exists.
    """
    data = request.get_json(silent=True) or {}
    new_password = data.get("new_password") or data.get("password") or ""
    current_password = data.get("current_password") or ""

    if len(new_password) < 8:
        return jsonify({"error": "password must be at least 8 characters"}), 400

    if current_user.password_hash:
        if not _check_password(current_password, current_user.password_hash):
            log_audit_event(action="password_change_failed", entity_type="user", entity_id=current_user.id)
            return jsonify({"error": "current password is incorrect"}), 401

    current_user.password_hash = _hash_password(new_password)
    db.session.commit()
    log_audit_event(action="password_changed", entity_type="user", entity_id=current_user.id)
    return jsonify({"message": "password updated"}), 200


@auth_bp.route("/sms-status", methods=["GET"])
@login_required
def sms_status():
    """
    Staff/owner helper: shows whether SMS is configured (never exposes keys).
    """
    from flask import current_app
    from app.sms import is_sms_configured
    from app.models import UserRole

    if not current_user.is_authenticated or current_user.role not in (UserRole.STAFF, UserRole.OWNER):
        return jsonify({"error": "forbidden"}), 403

    return jsonify({
        "configured": is_sms_configured(),
        "environment": current_app.config.get("AT_ENVIRONMENT", "sandbox"),
        "sender_id_set": bool((current_app.config.get("AT_SENDER_ID") or "").strip()),
        "username_set": bool((current_app.config.get("AT_USERNAME") or "").strip()),
    }), 200
