import json
import secrets
import time
from datetime import date

from flask import Blueprint, jsonify, request, session

from app.customer_routes import (
    CUSTOMER_HEADERS,
    ORDER_HEADERS,
    PAYMENT_HEADERS,
)
from app.sheets_db import append_record, ensure_headers, list_records, update_record

staff_bp = Blueprint("staff_operations", __name__)

ADDRESS_HEADERS = ["id", "customer_id", "label", "details", "country", "created_at"]
CUSTOMER_HEADERS = list(dict.fromkeys(CUSTOMER_HEADERS + ["email"]))
ORDER_HEADERS = list(dict.fromkeys(ORDER_HEADERS + ["sales_channel"]))
PAYMENT_HEADERS = list(dict.fromkeys(PAYMENT_HEADERS + ["shift_id"]))
SHIFT_HEADERS = [
    "id", "staff_id", "staff_name", "status", "opening_cash", "closing_cash",
    "opened_at", "closed_at",
]


def _records(sheet, headers):
    ensure_headers(sheet, headers)
    return list_records(sheet)


def _is_staff():
    return bool(session.get("authenticated") and session.get("staff_role") in {"STAFF", "OWNER"})


def _staff_error():
    return jsonify({"error": "Staff sign-in is required."}), 403


def _staff_key():
    return str(session.get("staff_id") or session.get("staff_email") or "")


def _number(value, default=0):
    if value is None or value == "":
        return float(default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _integer(value):
    if isinstance(value, bool):
        raise ValueError("must be an integer")
    number = float(value)
    if not number.is_integer():
        raise ValueError("must be an integer")
    return int(number)


def _find_row(sheet, headers, identifier):
    return next(
        (row for row in _records(sheet, headers) if str(row.get("id", "")) == str(identifier)),
        None,
    )


def _items(order):
    try:
        rows = json.loads(order.get("items_json") or "[]")
    except (TypeError, json.JSONDecodeError):
        rows = []
    return rows if isinstance(rows, list) else []


def _payments(order_id):
    return [
        row for row in _records("Payments", PAYMENT_HEADERS)
        if str(row.get("order_id")) == str(order_id)
    ]


def _customer_map():
    return {
        str(row.get("id") or row.get("_row_number")): row
        for row in _records("Customers", CUSTOMER_HEADERS)
    }


def _product_map():
    return {
        str(row.get("id") or row.get("_row_number")): row
        for row in _records("Products", ["id", "name", "sku", "price", "sale_amount", "stock_qty"])
    }


def _is_paid(order):
    return str(order.get("status", "")).lower() in {
        "paid", "processing", "packed", "out_for_delivery", "delivered", "completed",
    }


def _sales_total(orders):
    return sum(_number(order.get("total")) for order in orders if _is_paid(order))


def _report_orders(start_date=None, end_date=None):
    orders = _records("Orders", ORDER_HEADERS)
    result = []
    for order in orders:
        created = str(order.get("created_at", ""))[:10]
        if start_date and created < start_date:
            continue
        if end_date and created > end_date:
            continue
        result.append(order)
    return result


@staff_bp.get("/api/admin/customers")
def list_customers():
    if not _is_staff():
        return _staff_error()
    customers = _customer_map()
    orders = _records("Orders", ORDER_HEADERS)
    spent = {}
    for order in orders:
        if _is_paid(order):
            key = str(order.get("customer_id", ""))
            spent[key] = spent.get(key, 0) + _number(order.get("total"))
    return jsonify([{
        "id": identifier,
        "name": row.get("name", ""),
        "phone": row.get("phone", ""),
        "email": row.get("email", ""),
        "total_spent": spent.get(identifier, 0),
    } for identifier, row in customers.items()]), 200


@staff_bp.post("/api/admin/customers")
def create_customer():
    if not _is_staff():
        return _staff_error()
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    phone = str(data.get("phone", "")).strip()
    email = str(data.get("email", "")).strip().lower()
    if not name or (not phone and not email):
        return jsonify({"error": "Name and at least one contact method are required."}), 400

    customers = _records("Customers", CUSTOMER_HEADERS)
    if any(
        (phone and str(row.get("phone", "")).strip() == phone)
        or (email and str(row.get("email", "")).strip().lower() == email)
        for row in customers
    ):
        return jsonify({"error": "A customer with this phone or email already exists."}), 409

    customer = {
        "id": secrets.token_hex(8),
        "name": name,
        "phone": phone,
        "email": email,
        "password_hash": "",
        "points_balance": 0,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    append_record("Customers", customer, CUSTOMER_HEADERS)
    return jsonify({"success": True, "customer": customer}), 201


@staff_bp.get("/api/admin/orders")
def list_orders():
    if not _is_staff():
        return _staff_error()
    customers = _customer_map()
    orders = _records("Orders", ORDER_HEADERS)
    orders.sort(key=lambda row: str(row.get("created_at", "")), reverse=True)
    result = []
    for order in orders:
        customer = customers.get(str(order.get("customer_id")), {})
        result.append({
            "id": str(order.get("id", "")),
            "customer": str(customer.get("name") or order.get("customer_name") or "Customer"),
            "customer_phone": str(customer.get("phone") or order.get("customer_phone") or ""),
            "customer_email": str(customer.get("email") or order.get("customer_email") or ""),
            "sales_channel": str(order.get("sales_channel") or "online"),
            "created_at": str(order.get("created_at", "")),
            "status": str(order.get("status") or "pending_payment"),
            "subtotal": _number(order.get("subtotal")),
            "total": _number(order.get("total")),
            "items": _items(order),
            "payments": [{
                "id": str(payment.get("id", "")),
                "payment_type": str(payment.get("payment_type", "")),
                "status": str(payment.get("status", "")),
                "payer_phone": str(payment.get("payer_phone", "")),
                "transaction_id": str(payment.get("transaction_id", "")),
            } for payment in _payments(order.get("id"))],
        })
    return jsonify(result), 200


@staff_bp.get("/api/admin/shifts/current")
def current_shift():
    if not _is_staff():
        return _staff_error()
    shift = next(
        (
            row for row in _records("Shifts", SHIFT_HEADERS)
            if str(row.get("staff_id")) == _staff_key() and row.get("status") == "open"
        ),
        None,
    )
    if not shift:
        return jsonify(None), 200
    cash_sales = sum(
        _number(payment.get("amount"))
        for payment in _records("Payments", PAYMENT_HEADERS)
        if str(payment.get("shift_id")) == str(shift.get("id"))
        and payment.get("status") == "success"
    )
    return jsonify({
        "id": str(shift.get("id", "")),
        "status": "open",
        "opened_at": str(shift.get("opened_at", "")),
        "opening_cash": _number(shift.get("opening_cash")),
        "cash_sales_total": cash_sales,
    }), 200


@staff_bp.post("/api/admin/shifts/open")
def open_shift():
    if not _is_staff():
        return _staff_error()
    if any(
        str(row.get("staff_id")) == _staff_key() and row.get("status") == "open"
        for row in _records("Shifts", SHIFT_HEADERS)
    ):
        return jsonify({"error": "You already have an open shift."}), 409
    data = request.get_json(silent=True) or {}
    opening_cash = _number(data.get("opening_cash"), -1)
    if opening_cash < 0:
        return jsonify({"error": "Opening cash must be a non-negative number."}), 400
    shift = {
        "id": secrets.token_hex(8),
        "staff_id": _staff_key(),
        "staff_name": str(session.get("staff_name") or session.get("staff_email") or "Staff"),
        "status": "open",
        "opening_cash": opening_cash,
        "closing_cash": "",
        "opened_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "closed_at": "",
    }
    append_record("Shifts", shift, SHIFT_HEADERS)
    return jsonify(shift), 201


@staff_bp.post("/api/admin/shifts/<identifier>/close")
def close_shift(identifier):
    if not _is_staff():
        return _staff_error()
    shift = _find_row("Shifts", SHIFT_HEADERS, identifier)
    if not shift or str(shift.get("staff_id")) != _staff_key():
        return jsonify({"error": "Shift not found."}), 404
    if shift.get("status") != "open":
        return jsonify({"error": "Shift is already closed."}), 409
    data = request.get_json(silent=True) or {}
    closing_cash = _number(data.get("closing_cash"), -1)
    if closing_cash < 0:
        return jsonify({"error": "Closing cash must be a non-negative number."}), 400
    update_record("Shifts", shift["_row_number"], {
        "status": "closed",
        "closing_cash": closing_cash,
        "closed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    })
    return jsonify({"success": True, "status": "closed"}), 200


@staff_bp.get("/api/admin/reports/summary")
def report_summary():
    if not _is_staff():
        return _staff_error()
    orders = _report_orders()
    paid = [order for order in orders if _is_paid(order)]
    products = _product_map()
    low_stock_count = sum(
        1 for product in products.values()
        if int(_number(product.get("stock_qty"))) <= 5
    )
    total_sales = _sales_total(orders)
    return jsonify({
        "total_sales": total_sales,
        "order_count": len(paid),
        "avg_order_value": total_sales / len(paid) if paid else 0,
        "low_stock_count": low_stock_count,
    }), 200


@staff_bp.get("/api/admin/reports/daily")
def daily_report():
    if not _is_staff():
        return _staff_error()
    today = date.today().isoformat()
    start_date = request.args.get("start_date", today)
    end_date = request.args.get("end_date", today)
    try:
        start = date.fromisoformat(start_date)
        end = date.fromisoformat(end_date)
    except ValueError:
        return jsonify({"error": "Dates must use YYYY-MM-DD format."}), 400
    if end < start:
        return jsonify({"error": "End date must be on or after start date."}), 400

    orders = _report_orders(start.isoformat(), end.isoformat())
    paid = [order for order in orders if _is_paid(order)]
    payments = [
        payment for order in orders for payment in _payments(order.get("id"))
        if payment.get("status") == "success"
    ]
    cash_total = sum(_number(payment.get("amount")) for payment in payments if payment.get("method") == "cash")
    mobile_total = sum(_number(payment.get("amount")) for payment in payments if payment.get("method") != "cash")
    customers = _customer_map()
    product_lines = []
    orders_by_status = {}
    for order in orders:
        status = str(order.get("status") or "pending_payment")
        orders_by_status[status] = orders_by_status.get(status, 0) + 1
        if not _is_paid(order):
            continue
        customer = customers.get(str(order.get("customer_id")), {})
        for item in _items(order):
            quantity = int(_number(item.get("quantity")))
            unit_price = _number(item.get("unit_price"))
            product_lines.append({
                "order_id": str(order.get("id", "")),
                "product_name": str(item.get("product_name", "")),
                "sku": str(item.get("sku", "")),
                "size": str(item.get("size", "")),
                "colour": str(item.get("colour", "")),
                "customer": str(customer.get("name") or order.get("customer_name") or "Customer"),
                "quantity": quantity,
                "line_total": quantity * unit_price,
            })
    low_stock_count = sum(1 for product in _product_map().values() if int(_number(product.get("stock_qty"))) <= 5)
    return jsonify({
        "sales_total": _sales_total(orders),
        "order_count": len(paid),
        "cash_total": cash_total,
        "mobile_total": mobile_total,
        "payment_count": len(payments),
        "low_stock_count": low_stock_count,
        "orders_by_status": orders_by_status,
        "product_lines": product_lines,
    }), 200


@staff_bp.post("/api/admin/stock/count")
def stock_count():
    if not _is_staff():
        return _staff_error()
    data = request.get_json(silent=True) or {}
    identifier = str(data.get("variant_id", "")).strip()
    try:
        counted = _integer(data.get("counted_quantity"))
    except (TypeError, ValueError):
        return jsonify({"error": "Counted quantity must be a whole number."}), 400
    product = _find_row("Products", ["id", "stock_qty"], identifier)
    if not product:
        return jsonify({"error": "Product not found."}), 404
    if counted < 0:
        return jsonify({"error": "Counted quantity cannot be negative."}), 400
    expected = int(_number(product.get("stock_qty")))
    variance = counted - expected
    update_record("Products", product["_row_number"], {"stock_qty": counted})
    return jsonify({"expected": expected, "counted": counted, "variance": variance}), 200


@staff_bp.post("/api/orders/<identifier>/status")
def update_order_status(identifier):
    if not _is_staff():
        return _staff_error()
    order = _find_row("Orders", ORDER_HEADERS, identifier)
    if not order:
        return jsonify({"error": "Order not found."}), 404
    allowed = {
        "paid": "processing",
        "processing": "packed",
        "packed": "out_for_delivery",
        "out_for_delivery": "delivered",
        "delivered": "completed",
    }
    data = request.get_json(silent=True) or {}
    current = str(order.get("status") or "").lower()
    requested = str(data.get("status") or "").lower()
    if allowed.get(current) != requested:
        return jsonify({"error": "Invalid order status transition."}), 400
    update_record("Orders", order["_row_number"], {"status": requested})
    return jsonify({"message": "Order status updated.", "status": requested}), 200


@staff_bp.post("/api/payments/pos-sale")
def pos_sale():
    if not _is_staff():
        return _staff_error()
    shifts = _records("Shifts", SHIFT_HEADERS)
    shift = next(
        (
            row for row in shifts
            if str(row.get("staff_id")) == _staff_key() and row.get("status") == "open"
        ),
        None,
    )
    if not shift:
        return jsonify({"error": "Open a shift before recording a walk-in sale."}), 409

    data = request.get_json(silent=True) or {}
    lines = data.get("items")
    if not isinstance(lines, list) or not lines:
        return jsonify({"error": "At least one sale item is required."}), 400

    products = _product_map()
    items = []
    required_quantities = {}
    subtotal = 0.0
    for line in lines:
        identifier = str(line.get("variant_id", "")).strip() if isinstance(line, dict) else ""
        try:
            quantity = _integer(line.get("quantity"))
        except (TypeError, ValueError, AttributeError):
            return jsonify({"error": "Each sale item needs a positive whole-number quantity."}), 400
        product = products.get(identifier)
        if not product or quantity < 1:
            return jsonify({"error": "Each sale item needs a valid product and positive quantity."}), 400
        stock = int(_number(product.get("stock_qty")))
        already_requested = required_quantities.get(identifier, 0)
        if already_requested + quantity > stock:
            return jsonify({"error": f"Not enough stock for {product.get('sku', 'product')}."}), 409
        price = max(0, _number(product.get("price")) - _number(product.get("sale_amount")))
        items.append({
            "variant_id": identifier,
            "product_name": str(product.get("name", "")),
            "sku": str(product.get("sku", "")),
            "size": str(product.get("size", "")),
            "colour": str(product.get("colour", "")),
            "quantity": quantity,
            "unit_price": price,
        })
        subtotal += price * quantity
        required_quantities[identifier] = already_requested + quantity

    name = str(data.get("customer_name") or "Walk-in Customer").strip()
    phone = str(data.get("customer_phone") or "").strip()
    email = str(data.get("customer_email") or "").strip().lower()
    customers = _records("Customers", CUSTOMER_HEADERS)
    customer = next(
        (
            row for row in customers
            if (phone and str(row.get("phone", "")).strip() == phone)
            or (email and str(row.get("email", "")).strip().lower() == email)
        ),
        None,
    )
    if not customer:
        customer = {
            "id": secrets.token_hex(8),
            "name": name,
            "phone": phone,
            "email": email,
            "password_hash": "",
            "points_balance": 0,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        append_record("Customers", customer, CUSTOMER_HEADERS)

    order_id = secrets.token_hex(8)
    created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    order = {
        "id": order_id,
        "customer_id": str(customer.get("id") or customer.get("_row_number")),
        "address_id": "",
        "status": "paid",
        "subtotal": subtotal,
        "transport_charge": 0,
        "total": subtotal,
        "discount_amount": 0,
        "items_json": json.dumps(items),
        "shipment_updates_json": "[]",
        "stock_reserved": "TRUE",
        "created_at": created_at,
        "sales_channel": "walk_in",
        "customer_name": name,
        "customer_phone": phone,
        "customer_email": email,
    }
    for identifier, quantity in required_quantities.items():
        product = products[identifier]
        update_record("Products", product["_row_number"], {
            "stock_qty": int(_number(product.get("stock_qty"))) - quantity,
        })
    append_record("Orders", order, ORDER_HEADERS + ["customer_name", "customer_phone", "customer_email"])

    payment_id = secrets.token_hex(8)
    payment = {
        "id": payment_id,
        "order_id": order_id,
        "method": "cash",
        "status": "success",
        "payment_type": "cash_sale",
        "payer_phone": phone,
        "amount": subtotal,
        "currency": "UGX",
        "transaction_id": f"BETHEL-{secrets.token_hex(6).upper()}",
        "receipt_id": f"RCT-{payment_id.upper()}",
        "created_at": created_at,
        "shift_id": str(shift.get("id")),
    }
    append_record("Payments", payment, PAYMENT_HEADERS)
    return jsonify({
        "message": "Walk-in cash sale completed.",
        "order_id": order_id,
        "receipt": {
            **payment,
            "customer_name": name,
            "items": items,
        },
    }), 201


@staff_bp.post("/api/payments/<identifier>/cash-confirm")
def cash_confirm(identifier):
    if not _is_staff():
        return _staff_error()
    payment = _find_row("Payments", PAYMENT_HEADERS, identifier)
    if not payment:
        return jsonify({"error": "Payment not found."}), 404
    if payment.get("payment_type") != "cash_on_delivery" or payment.get("method") != "cash":
        return jsonify({"error": "This payment is not cash on delivery."}), 400
    if payment.get("status") != "pending":
        return jsonify({"error": "This cash-on-delivery payment is already completed."}), 409
    order = _find_row("Orders", ORDER_HEADERS, payment.get("order_id"))
    if not order:
        return jsonify({"error": "Order not found."}), 404
    update_record("Payments", payment["_row_number"], {"status": "success"})
    update_record("Orders", order["_row_number"], {"status": "paid"})
    return jsonify({"message": "Cash on delivery confirmed."}), 200


@staff_bp.post("/api/payments/<identifier>/reverse")
def reverse_payment(identifier):
    if not _is_staff():
        return _staff_error()
    payment = _find_row("Payments", PAYMENT_HEADERS, identifier)
    if not payment:
        return jsonify({"error": "Payment not found."}), 404
    if payment.get("status") != "success":
        return jsonify({"error": "Only successful payments can be reversed."}), 400
    order = _find_row("Orders", ORDER_HEADERS, payment.get("order_id"))
    if not order:
        return jsonify({"error": "Order not found."}), 404
    if order.get("status") in {"delivered", "completed"}:
        return jsonify({"error": "Delivered orders cannot be reversed."}), 409

    if str(order.get("stock_reserved", "")).upper() in {"TRUE", "1", "YES"}:
        products = _product_map()
        for item in _items(order):
            product = products.get(str(item.get("variant_id")))
            if product:
                available = int(_number(product.get("stock_qty")))
                update_record("Products", product["_row_number"], {
                    "stock_qty": available + int(_number(item.get("quantity"))),
                })
        update_record("Orders", order["_row_number"], {"stock_reserved": "FALSE"})
    update_record("Payments", payment["_row_number"], {"status": "failed"})
    update_record("Orders", order["_row_number"], {"status": "payment_failed"})
    return jsonify({"message": "Payment reversed."}), 200
