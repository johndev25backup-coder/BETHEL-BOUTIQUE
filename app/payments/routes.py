from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user, login_required

from app.decorators import log_audit_event, owns_order_or_staff, role_required
from app.extensions import db, limiter
from app.models import (
    OrderItem, ProductVariant,
    Order, OrderStatus, Payment, PaymentMethod, PaymentStatus,
    PointsTransaction, PointsTxnType, ReservationStatus, StockLedgerEntry,
    StockReservation, UserRole,
)
from app.payments.providers import PaymentProviderError, get_provider

payments_bp = Blueprint("payments", __name__, url_prefix="/api/payments")


def _finalize_paid_order(order: Order):
    """
    Shared logic once a payment is confirmed, by any method: convert stock
    reservations into permanent deductions, mark the order paid, and award
    loyalty points if the order qualifies.
    """
    for reservation in order.reservations:
        if reservation.status != ReservationStatus.ACTIVE:
            continue
        db.session.add(StockLedgerEntry(
            variant_id=reservation.variant_id,
            quantity_change=-reservation.quantity,
            reason="sale",
            reference_type="order",
            reference_id=order.id,
            staff_user_id=order.client_id,  # sale attributed to the transaction; staff-made cash sales pass staff id separately
        ))
        reservation.status = ReservationStatus.CONVERTED

    order.status = OrderStatus.PAID

    min_purchase = current_app.config["LOYALTY_MIN_PURCHASE_UGX"]
    min_points = current_app.config["LOYALTY_MIN_POINTS_AWARDED"]
    if order.currency == "UGX" and float(order.total) >= min_purchase:
        points_awarded = max(min_points, int(float(order.total) * 0.02))  # 2% of order, floored at min_points
        db.session.add(PointsTransaction(
            user_id=order.client_id, points=points_awarded,
            txn_type=PointsTxnType.EARNED, related_order_id=order.id,
        ))
        client = order.client
        client.points_balance += points_awarded

    db.session.commit()
    log_audit_event(action="order_paid", entity_type="order", entity_id=order.id)

    # Best-effort SMS confirmation to the customer (never fails the payment)
    try:
        from app.sms import is_sms_configured, send_order_notification
        client = order.client
        if is_sms_configured() and client and client.phone:
            result = send_order_notification(
                client.phone,
                order.id,
                float(order.total),
                getattr(order, "currency", None) or "UGX",
            )
            if result.success:
                log_audit_event(
                    action="order_sms_sent",
                    entity_type="order",
                    entity_id=order.id,
                    details={"message_id": result.message_id},
                )
            else:
                log_audit_event(
                    action="order_sms_failed",
                    entity_type="order",
                    entity_id=order.id,
                    details={"error": result.error},
                )
    except Exception:
        pass


@payments_bp.route("/<int:order_id>/cash", methods=["POST"])
@role_required(UserRole.STAFF, UserRole.OWNER)
def record_cash_payment(order_id):
    """Staff marks a cash sale as received - always tied to the staff member's own account."""
    order = db.session.get(Order, order_id)
    if not order:
        return jsonify({"error": "order not found"}), 404

    payment = Payment(
        order_id=order.id, method=PaymentMethod.CASH, amount=order.total,
        currency=order.currency, status=PaymentStatus.SUCCESS,
        handled_by_staff_id=current_user.id, confirmed_at=db.func.now(),
    )
    db.session.add(payment)
    _finalize_paid_order(order)
    return jsonify({"message": "cash payment recorded"}), 200


@payments_bp.route("/<int:order_id>/initiate", methods=["POST"])
@owns_order_or_staff
@limiter.limit("10 per minute")
def initiate_mobile_payment(order_id):
    order = db.session.get(Order, order_id)
    data = request.get_json(silent=True) or {}
    method_raw = data.get("method")
    phone = data.get("phone")

    try:
        method = PaymentMethod(method_raw)
    except ValueError:
        return jsonify({"error": "invalid payment method"}), 400
    if method == PaymentMethod.CASH:
        return jsonify({"error": "use /cash endpoint for cash payments"}), 400
    if not phone:
        return jsonify({"error": "phone is required"}), 400

    payment = Payment(order_id=order.id, method=method, amount=order.total,
                       currency=order.currency, status=PaymentStatus.PENDING)
    db.session.add(payment)
    db.session.flush()

    try:
        provider = get_provider(method.value)
        result = provider.initiate_payment(
            phone=phone, amount=float(order.total), currency=order.currency,
            order_reference=f"order-{order.id}",
        )
        payment.provider_reference = result.get("provider_reference")

        if result.get("status") == "success":
            # Mock mode returns success synchronously (no real webhook
            # exists to wait for) - finalize immediately rather than
            # leaving the order stuck at "pending payment".
            payment.status = PaymentStatus.SUCCESS
            payment.confirmed_at = db.func.now()
            db.session.commit()
            _finalize_paid_order(order)
            return jsonify({
                "message": "payment successful (mock mode)" if current_app.config.get("PAYMENT_MOCK_MODE") else "payment successful",
                "payment_id": payment.id,
            }), 200

        db.session.commit()
        return jsonify({"message": "payment initiated", "payment_id": payment.id}), 202
    except NotImplementedError:
        db.session.rollback()
        return jsonify({
            "error": f"{method.value} integration not yet implemented - see app/payments/providers.py"
        }), 501
    except PaymentProviderError as exc:
        db.session.rollback()
        return jsonify({"error": str(exc)}), 502


def _handle_provider_callback(method: PaymentMethod):
    """Shared webhook-handling logic for all three providers' callback endpoints below."""
    payload = request.get_json(silent=True) or {}
    try:
        provider = get_provider(method.value)
        result = provider.verify_callback(payload)
    except NotImplementedError:
        return jsonify({"error": "callback verification not yet implemented"}), 501

    payment = Payment.query.filter_by(provider_reference=result.get("provider_reference")).first()
    if not payment:
        return jsonify({"error": "unknown payment reference"}), 404

    if result.get("status") == "success":
        payment.status = PaymentStatus.SUCCESS
        payment.confirmed_at = db.func.now()
        db.session.commit()
        _finalize_paid_order(payment.order)
    else:
        payment.status = PaymentStatus.FAILED
        payment.order.status = OrderStatus.PAYMENT_FAILED
        db.session.commit()
        log_audit_event(action="order_payment_failed", entity_type="order", entity_id=payment.order_id)

    return jsonify({"message": "callback processed"}), 200


@payments_bp.route("/mtn/callback", methods=["POST"])
def mtn_callback():
    return _handle_provider_callback(PaymentMethod.MTN_MOMO)


@payments_bp.route("/airtel/callback", methods=["POST"])
def airtel_callback():
    return _handle_provider_callback(PaymentMethod.AIRTEL_MONEY)


@payments_bp.route("/mpesa/callback", methods=["POST"])
def mpesa_callback():
    return _handle_provider_callback(PaymentMethod.MPESA)


@payments_bp.route("/pos-sale", methods=["POST"])
@role_required(UserRole.STAFF, UserRole.OWNER)
@limiter.limit("60 per minute")
def pos_sale():
    """
    Walk-in / POS cash or mobile sale.
    Body: { items: [{ variant_id, quantity }], method: "cash"|"mtn_momo"|..., phone?: str }
    """
    data = request.get_json(silent=True) or {}
    items = data.get("items") or []
    method_raw = (data.get("method") or "cash").strip().lower()

    if not items:
        return jsonify({"error": "items required"}), 400

    try:
        method = PaymentMethod(method_raw)
    except ValueError:
        return jsonify({"error": "invalid payment method"}), 400

    # Walk-in sales are attributed to the serving staff member as client_id
    # (schema requires a user). Audit log records the POS nature.
    order = Order(
        client_id=current_user.id,
        status=OrderStatus.PENDING_PAYMENT,
    )
    db.session.add(order)
    db.session.flush()

    subtotal = 0.0
    for item in items:
        variant_id = item.get("variant_id")
        qty = int(item.get("quantity") or 1)
        variant = db.session.get(ProductVariant, variant_id)
        if not variant or variant.available_stock < qty:
            db.session.rollback()
            return jsonify({"error": f"insufficient stock for variant {variant_id}"}), 400
        price = float(variant.effective_price)
        subtotal += price * qty
        db.session.add(OrderItem(
            order_id=order.id,
            variant_id=variant.id,
            quantity=qty,
            unit_price=price,
        ))
        db.session.add(StockLedgerEntry(
            variant_id=variant.id,
            quantity_change=-qty,
            reason="sale",
            reference_type="pos_sale",
            reference_id=order.id,
            staff_user_id=current_user.id,
        ))

    order.subtotal = subtotal
    order.transport_charge = 0
    order.total = subtotal
    order.status = OrderStatus.PAID if method == PaymentMethod.CASH else OrderStatus.PENDING_PAYMENT
    db.session.commit()

    log_audit_event(
        action="pos_sale",
        entity_type="order",
        entity_id=order.id,
        details={"method": method.value, "total": subtotal, "items": len(items)},
    )
    return jsonify({
        "message": "sale recorded",
        "order_id": order.id,
        "total": subtotal,
        "status": order.status.value,
    }), 201
