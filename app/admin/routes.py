from datetime import datetime

from flask import Blueprint, jsonify, request
from flask_login import current_user

from app.auth.routes import _hash_password
from app.decorators import log_audit_event, owns_user_record_or_staff, role_required
from app.extensions import db
from app.models import (
    DiscountRule, PointsWithdrawal, ProductVariant, StockLedgerEntry, User,
    UserRole, WithdrawalStatus,
)

admin_bp = Blueprint("admin", __name__, url_prefix="/api/admin")


# ---------------------------------------------------------------------------
# Staff management (owner only)
# ---------------------------------------------------------------------------

@admin_bp.route("/staff", methods=["POST"])
@role_required(UserRole.OWNER)
def create_staff():
    data = request.get_json(silent=True) or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""
    name = data.get("name") or ""
    role_raw = data.get("role", "staff")

    if not email or not password or not name:
        return jsonify({"error": "name, email and password are required"}), 400
    if User.query.filter_by(email=email).first():
        return jsonify({"error": "email already in use"}), 409

    try:
        role = UserRole(role_raw)
    except ValueError:
        return jsonify({"error": "invalid role"}), 400
    if role == UserRole.CLIENT:
        return jsonify({"error": "use this endpoint for staff/owner accounts only"}), 400

    staff = User(name=name, email=email, password_hash=_hash_password(password), role=role)
    db.session.add(staff)
    db.session.commit()
    log_audit_event(action="staff_created", entity_type="user", entity_id=staff.id, details={"role": role.value})
    return jsonify({"message": "staff account created", "user_id": staff.id}), 201


# ---------------------------------------------------------------------------
# Stock adjustments - the highest-risk write in the whole system, so every
# call requires a reason and lands in the audit log automatically via
# StockLedgerEntry + log_audit_event.
# ---------------------------------------------------------------------------

@admin_bp.route("/stock/adjust", methods=["POST"])
@role_required(UserRole.STAFF, UserRole.OWNER)
def adjust_stock():
    data = request.get_json(silent=True) or {}
    variant_id = data.get("variant_id")
    quantity_change = data.get("quantity_change")
    reason = (data.get("reason") or "").strip()

    if not reason:
        return jsonify({"error": "a reason is required for every manual stock adjustment"}), 400
    variant = db.session.get(ProductVariant, variant_id)
    if not variant:
        return jsonify({"error": "variant not found"}), 404
    try:
        quantity_change = int(quantity_change)
    except (TypeError, ValueError):
        return jsonify({"error": "quantity_change must be an integer"}), 400

    entry = StockLedgerEntry(
        variant_id=variant.id, quantity_change=quantity_change, reason="adjustment",
        reference_type="manual", staff_user_id=current_user.id, notes=reason,
    )
    db.session.add(entry)
    db.session.commit()

    log_audit_event(
        action="stock_adjustment", entity_type="product_variant", entity_id=variant.id,
        details={"quantity_change": quantity_change, "reason": reason},
    )
    return jsonify({"message": "stock adjusted", "new_available_stock": variant.available_stock}), 200


@admin_bp.route("/stock/count", methods=["POST"])
@role_required(UserRole.STAFF, UserRole.OWNER)
def submit_stock_count():
    """Physical count reconciliation - auto-computes and logs variance."""
    data = request.get_json(silent=True) or {}
    variant_id = data.get("variant_id")
    counted_quantity = data.get("counted_quantity")

    variant = db.session.get(ProductVariant, variant_id)
    if not variant:
        return jsonify({"error": "variant not found"}), 404
    try:
        counted_quantity = int(counted_quantity)
    except (TypeError, ValueError):
        return jsonify({"error": "counted_quantity must be an integer"}), 400

    expected = variant.current_stock
    variance = counted_quantity - expected

    if variance != 0:
        db.session.add(StockLedgerEntry(
            variant_id=variant.id, quantity_change=variance, reason="count_correction",
            reference_type="stock_count", staff_user_id=current_user.id,
            notes=f"Physical count: expected {expected}, counted {counted_quantity}",
        ))
        db.session.commit()

    log_audit_event(
        action="stock_count_submitted", entity_type="product_variant", entity_id=variant.id,
        details={"expected": expected, "counted": counted_quantity, "variance": variance},
    )
    return jsonify({"expected": expected, "counted": counted_quantity, "variance": variance}), 200


# ---------------------------------------------------------------------------
# Discount rules (owner only - pricing changes are sensitive)
# ---------------------------------------------------------------------------

@admin_bp.route("/discount-rules", methods=["POST"])
@role_required(UserRole.OWNER)
def create_discount_rule():
    data = request.get_json(silent=True) or {}
    rule = DiscountRule(
        name=data.get("name", ""),
        rule_type=data.get("rule_type"),  # "aging_stock" | "seasonal"
        percent_off=data.get("percent_off"),
        threshold_days=data.get("threshold_days"),
        start_date=datetime.fromisoformat(data["start_date"]) if data.get("start_date") else None,
        end_date=datetime.fromisoformat(data["end_date"]) if data.get("end_date") else None,
        category_id=data.get("category_id"),
        created_by=current_user.id,
    )
    db.session.add(rule)
    db.session.commit()
    log_audit_event(action="discount_rule_created", entity_type="discount_rule", entity_id=rule.id, details=data)
    return jsonify({"message": "discount rule created", "id": rule.id}), 201


# ---------------------------------------------------------------------------
# Points withdrawals - real money leaving the business, so every request
# goes through explicit owner review rather than auto-payout.
# ---------------------------------------------------------------------------

@admin_bp.route("/points-withdrawals", methods=["GET"])
@role_required(UserRole.OWNER)
def list_pending_withdrawals():
    pending = PointsWithdrawal.query.filter_by(status=WithdrawalStatus.PENDING).all()
    return jsonify([{
        "id": w.id,
        "user_id": w.user_id,
        "points_requested": w.points_requested,
        "cash_equivalent": float(w.cash_equivalent),
        "payout_method": w.payout_method.value,
        "created_at": w.created_at.isoformat(),
    } for w in pending]), 200


@admin_bp.route("/points-withdrawals/<int:withdrawal_id>/review", methods=["POST"])
@role_required(UserRole.OWNER)
def review_withdrawal(withdrawal_id):
    withdrawal = db.session.get(PointsWithdrawal, withdrawal_id)
    if not withdrawal:
        return jsonify({"error": "not found"}), 404
    if withdrawal.status != WithdrawalStatus.PENDING:
        return jsonify({"error": "already reviewed"}), 400

    data = request.get_json(silent=True) or {}
    approve = bool(data.get("approve"))

    withdrawal.status = WithdrawalStatus.APPROVED if approve else WithdrawalStatus.REJECTED
    withdrawal.reviewed_by = current_user.id
    withdrawal.reviewed_at = datetime.utcnow()

    if not approve:
        # points were already deducted when the request was submitted -
        # give them back on rejection
        client = db.session.get(User, withdrawal.user_id)
        client.points_balance += withdrawal.points_requested

    db.session.commit()
    log_audit_event(
        action="points_withdrawal_reviewed", entity_type="points_withdrawal",
        entity_id=withdrawal.id, details={"approved": approve},
    )
    # TODO: if approved, trigger an actual payout via the relevant provider
    # in app/payments/providers.py (MoMo/Airtel/Mpesa disbursement, not
    # collection), then mark status = PAID_OUT once confirmed.
    return jsonify({"message": "withdrawal reviewed", "approved": approve}), 200


# ---------------------------------------------------------------------------
# Additional admin endpoints expected by the frontend
# ---------------------------------------------------------------------------

from app.models import Order, OrderStatus, Product, ProductVariant


@admin_bp.route("/staff", methods=["GET"])
@role_required(UserRole.OWNER, UserRole.STAFF)
def list_staff():
    staff = User.query.filter(User.role.in_([UserRole.STAFF, UserRole.OWNER])).all()
    return jsonify([
        {
            "id": u.id,
            "name": u.name,
            "email": u.email,
            "role": u.role.value,
            "active": u.is_active_account,
        }
        for u in staff
    ]), 200


@admin_bp.route("/staff/<int:user_id>/status", methods=["PATCH"])
@role_required(UserRole.OWNER)
def toggle_staff_status(user_id):
    user = db.session.get(User, user_id)
    if not user or user.role == UserRole.CLIENT:
        return jsonify({"error": "not found"}), 404
    data = request.get_json(silent=True) or {}
    if "active" in data:
        user.is_active_account = bool(data["active"])
    db.session.commit()
    log_audit_event(action="staff_status_changed", entity_type="user", entity_id=user.id,
                    details={"active": user.is_active_account})
    return jsonify({"message": "updated", "active": user.is_active_account}), 200


@admin_bp.route("/staff/<int:user_id>", methods=["DELETE"])
@role_required(UserRole.OWNER)
def delete_staff(user_id):
    user = db.session.get(User, user_id)
    if not user or user.role == UserRole.CLIENT:
        return jsonify({"error": "not found"}), 404
    # Soft-delete only – preserve history
    user.is_active_account = False
    db.session.commit()
    log_audit_event(action="staff_deactivated", entity_type="user", entity_id=user.id)
    return jsonify({"message": "account deactivated (history preserved)"}), 200


@admin_bp.route("/orders", methods=["GET"])
@role_required(UserRole.STAFF, UserRole.OWNER)
def list_orders():
    status = request.args.get("status")
    query = Order.query.order_by(Order.created_at.desc())
    if status:
        try:
            query = query.filter_by(status=OrderStatus(status))
        except ValueError:
            pass
    orders = query.limit(100).all()
    return jsonify([
        {
            "id": o.id,
            "client_id": o.client_id,
            "status": o.status.value if o.status else None,
            "total": float(o.total_amount) if hasattr(o, "total_amount") else None,
            "created_at": o.created_at.isoformat() if o.created_at else None,
        }
        for o in orders
    ]), 200


@admin_bp.route("/customers", methods=["GET"])
@role_required(UserRole.STAFF, UserRole.OWNER)
def list_customers():
    clients = User.query.filter_by(role=UserRole.CLIENT).order_by(User.created_at.desc()).limit(200).all()
    return jsonify([
        {
            "id": u.id,
            "name": u.name,
            "phone": u.phone,
            "email": u.email,
            "total_spent": 0,  # can be computed from orders later
            "points_balance": u.points_balance,
        }
        for u in clients
    ]), 200


@admin_bp.route("/reports/summary", methods=["GET"])
@role_required(UserRole.STAFF, UserRole.OWNER)
def report_summary():
    from sqlalchemy import func
    total_orders = db.session.query(func.count(Order.id)).scalar() or 0
    paid_orders = db.session.query(func.count(Order.id)).filter(
        Order.status.in_([OrderStatus.PAID, OrderStatus.PROCESSING, OrderStatus.COMPLETED,
                          OrderStatus.PACKED, OrderStatus.OUT_FOR_DELIVERY, OrderStatus.DELIVERED])
    ).scalar() or 0
    product_count = db.session.query(func.count(Product.id)).scalar() or 0
    customer_count = db.session.query(func.count(User.id)).filter_by(role=UserRole.CLIENT).scalar() or 0
    return jsonify({
        "total_orders": total_orders,
        "paid_orders": paid_orders,
        "products": product_count,
        "customers": customer_count,
    }), 200


@admin_bp.route("/reports/daily", methods=["GET"])
@role_required(UserRole.STAFF, UserRole.OWNER)
def report_daily():
    from datetime import datetime, timedelta
    from sqlalchemy import func
    day = request.args.get("date")
    if day:
        try:
            start = datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            return jsonify({"error": "date must be YYYY-MM-DD"}), 400
    else:
        start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    count = db.session.query(func.count(Order.id)).filter(
        Order.created_at >= start, Order.created_at < end
    ).scalar() or 0
    return jsonify({
        "date": start.strftime("%Y-%m-%d"),
        "orders": count,
    }), 200


# Simple shift stubs so the frontend does not 404
_SHIFTS = {}  # in-memory; replace with DB table for multi-instance


@admin_bp.route("/shifts/current", methods=["GET"])
@role_required(UserRole.STAFF, UserRole.OWNER)
def current_shift():
    shift = _SHIFTS.get(current_user.id)
    return jsonify({"open": bool(shift), "shift": shift}), 200


@admin_bp.route("/shifts/open", methods=["POST"])
@role_required(UserRole.STAFF, UserRole.OWNER)
def open_shift():
    if _SHIFTS.get(current_user.id):
        return jsonify({"error": "shift already open"}), 400
    _SHIFTS[current_user.id] = {"opened_at": datetime.utcnow().isoformat(), "user_id": current_user.id}
    log_audit_event(action="shift_opened", entity_type="user", entity_id=current_user.id)
    return jsonify({"message": "shift opened", "shift": _SHIFTS[current_user.id]}), 200


@admin_bp.route("/shifts/close", methods=["POST"])
@role_required(UserRole.STAFF, UserRole.OWNER)
def close_shift():
    shift = _SHIFTS.pop(current_user.id, None)
    if not shift:
        return jsonify({"error": "no open shift"}), 400
    log_audit_event(action="shift_closed", entity_type="user", entity_id=current_user.id)
    return jsonify({"message": "shift closed", "shift": shift}), 200
