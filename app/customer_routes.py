import json
import os
import secrets
import time

from flask import Blueprint, jsonify, request, session
from werkzeug.security import check_password_hash

from app.sheets_db import append_record, ensure_headers, list_records, update_record

customer_bp = Blueprint("customer", __name__)

CUSTOMER_HEADERS = ["id", "name", "phone", "password_hash", "points_balance", "created_at"]
ADDRESS_HEADERS = ["id", "customer_id", "label", "details", "country", "created_at"]
ORDER_HEADERS = [
    "id", "customer_id", "address_id", "status", "subtotal", "transport_charge",
    "total", "discount_amount", "items_json", "shipment_updates_json",
    "stock_reserved", "created_at", "sales_channel",
]
PAYMENT_HEADERS = [
    "id", "order_id", "method", "status", "payment_type", "payer_phone",
    "amount", "currency", "transaction_id", "receipt_id", "created_at",
]


def _records(sheet_name, headers):
    ensure_headers(sheet_name, headers)
    return list_records(sheet_name)


def _customer_id():
    if session.get("authenticated") and session.get("account_type") == "customer":
        return str(session.get("customer_id", ""))
    return None


def _error(message, status):
    return jsonify({"error": message}), status


def _product_row(product_id):
    return next(
        (
            row for row in _records("Products", ["id", "name", "sku", "price", "stock_qty"])
            if str(row.get("id") or row.get("_row_number")) == str(product_id)
        ),
        None,
    )


def _product_price(row):
    return max(0.0, float(row.get("price") or 0) - float(row.get("sale_amount") or 0))


def _cart():
    value = session.get("cart")
    if not isinstance(value, dict):
        value = {}
    return value


def _order_row(order_id):
    return next(
        (row for row in _records("Orders", ORDER_HEADERS) if str(row.get("id")) == str(order_id)),
        None,
    )


def _customer_order(order_id):
    customer_id = _customer_id()
    if not customer_id:
        return None, _error("Customer sign-in is required.", 401)
    order = _order_row(order_id)
    if not order or str(order.get("customer_id")) != customer_id:
        return None, _error("Order not found.", 404)
    return order, None


def _order_items(order):
    try:
        items = json.loads(order.get("items_json") or "[]")
    except (TypeError, json.JSONDecodeError):
        items = []
    return items if isinstance(items, list) else []


def _payment_responses(order_id):
    payments = [
        row for row in _records("Payments", PAYMENT_HEADERS)
        if str(row.get("order_id")) == str(order_id)
    ]
    return [{
        "payment_id": str(row.get("id", "")),
        "receipt_id": str(row.get("receipt_id", "")),
        "transaction_id": str(row.get("transaction_id", "")),
        "order_id": str(row.get("order_id", "")),
        "method": str(row.get("method", "")),
        "payment_type": str(row.get("payment_type", "")),
        "payer_phone": str(row.get("payer_phone", "")),
        "amount": float(row.get("amount") or 0),
        "currency": str(row.get("currency") or "UGX"),
        "status": str(row.get("status", "")),
        "created_at": str(row.get("created_at", "")),
    } for row in payments]


def _order_response(order):
    items = _order_items(order)
    return {
        "id": str(order.get("id", "")),
        "status": str(order.get("status") or "pending_payment"),
        "subtotal": float(order.get("subtotal") or 0),
        "transport_charge": float(order.get("transport_charge") or 0),
        "discount_amount": float(order.get("discount_amount") or 0),
        "total": float(order.get("total") or 0),
        "is_imported": False,
        "items": items,
        "shipment_updates": json.loads(order.get("shipment_updates_json") or "[]"),
    }


def _transport_charge(details, country):
    country = country.strip().lower()
    location = details.strip().lower()
    if country == "kenya":
        return 25000.0
    if "lira" in location:
        return 0.0
    if "kampala" in location:
        return 5000.0
    return 15000.0


@customer_bp.get("/api/cart")
def view_cart():
    products = {
        str(row.get("id") or row.get("_row_number")): row
        for row in _records("Products", ["id", "name", "sku", "price", "stock_qty"])
    }
    items = []
    for product_id, quantity in _cart().items():
        row = products.get(str(product_id))
        if not row:
            continue
        try:
            quantity = int(quantity)
        except (TypeError, ValueError):
            continue
        items.append({
            "variant_id": str(product_id),
            "product_name": str(row.get("name", "")),
            "sku": str(row.get("sku", "")),
            "size": str(row.get("size", "")),
            "colour": str(row.get("colour", "")),
            "quantity": quantity,
            "unit_price": _product_price(row),
            "available_stock": int(float(row.get("stock_qty") or 0)),
        })
    return jsonify({"items": items}), 200


@customer_bp.post("/api/cart/add")
def add_to_cart():
    data = request.get_json(silent=True) or {}
    product_id = str(data.get("variant_id", "")).strip()
    if not product_id:
        return _error("A product is required.", 400)
    try:
        quantity = int(data.get("quantity", 1))
    except (TypeError, ValueError):
        return _error("Quantity must be a positive whole number.", 400)
    if quantity < 1:
        return _error("Quantity must be a positive whole number.", 400)

    product = _product_row(product_id)
    if not product or str(product.get("is_active", "TRUE")).upper() in {"FALSE", "0", "NO"}:
        return _error("Product not found.", 404)
    stock = int(float(product.get("stock_qty") or 0))
    cart = _cart()
    try:
        current_quantity = int(cart.get(product_id, 0))
    except (TypeError, ValueError):
        current_quantity = 0
    if current_quantity + quantity > stock:
        return jsonify({"error": "Not enough stock available.", "available": stock}), 409
    cart[product_id] = current_quantity + quantity
    session["cart"] = cart
    session.modified = True
    return jsonify({"message": "Added to cart."}), 200


@customer_bp.post("/api/cart/remove")
def remove_from_cart():
    data = request.get_json(silent=True) or {}
    cart = _cart()
    cart.pop(str(data.get("variant_id", "")), None)
    session["cart"] = cart
    session.modified = True
    return jsonify({"message": "Removed from cart."}), 200


@customer_bp.post("/api/orders/addresses")
def create_address():
    customer_id = _customer_id()
    if not customer_id:
        return _error("Customer sign-in is required.", 401)
    data = request.get_json(silent=True) or {}
    details = str(data.get("details", "")).strip()
    country = str(data.get("country") or "Uganda").strip()
    if not details:
        return _error("Shipping location is required.", 400)

    address = {
        "id": secrets.token_hex(8),
        "customer_id": customer_id,
        "label": str(data.get("label") or "Delivery").strip(),
        "details": details,
        "country": country,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    append_record("Addresses", address, ADDRESS_HEADERS)
    return jsonify({"id": address["id"], "details": details, "country": country}), 201


@customer_bp.get("/api/orders/addresses")
def list_addresses():
    customer_id = _customer_id()
    if not customer_id:
        return _error("Customer sign-in is required.", 401)
    addresses = [
        {
            "id": str(row.get("id", "")),
            "label": str(row.get("label", "Delivery")),
            "details": str(row.get("details", "")),
            "country": str(row.get("country", "Uganda")),
            "is_default": False,
        }
        for row in _records("Addresses", ADDRESS_HEADERS)
        if str(row.get("customer_id")) == customer_id
    ]
    return jsonify(addresses), 200


@customer_bp.post("/api/orders/transport-preview")
def preview_transport():
    data = request.get_json(silent=True) or {}
    details = str(data.get("details", "")).strip()
    country = str(data.get("country") or "Uganda").strip()
    if not details:
        return _error("Shipping location is required.", 400)
    charge = _transport_charge(details, country)
    return jsonify({
        "transport_charge": charge,
        "message": "Lira delivery is free; Kampala delivery is UGX 5,000; other Uganda locations are UGX 15,000.",
    }), 200


@customer_bp.post("/api/orders/checkout")
def checkout():
    customer_id = _customer_id()
    if not customer_id:
        return _error("Customer sign-in is required.", 401)
    cart = _cart()
    if not cart:
        return _error("Cart is empty.", 400)

    data = request.get_json(silent=True) or {}
    address_id = str(data.get("address_id", "")).strip()
    address = next(
        (
            row for row in _records("Addresses", ADDRESS_HEADERS)
            if str(row.get("id")) == address_id and str(row.get("customer_id")) == customer_id
        ),
        None,
    ) if address_id else None
    if address_id and not address:
        return _error("Invalid delivery address.", 400)

    products = {
        str(row.get("id") or row.get("_row_number")): row
        for row in _records("Products", ["id", "name", "sku", "price", "stock_qty"])
    }
    items = []
    subtotal = 0.0
    for product_id, requested_quantity in cart.items():
        product = products.get(str(product_id))
        if not product or str(product.get("is_active", "TRUE")).upper() in {"FALSE", "0", "NO"}:
            return _error("A product in your cart is no longer available.", 409)
        try:
            quantity = int(requested_quantity)
            stock = int(float(product.get("stock_qty") or 0))
        except (TypeError, ValueError):
            return _error("Cart quantity or product stock is invalid.", 409)
        if quantity < 1 or quantity > stock:
            return jsonify({"error": "Not enough stock available.", "available": stock}), 409
        price = _product_price(product)
        subtotal += price * quantity
        items.append({
            "variant_id": str(product_id),
            "product_name": str(product.get("name", "")),
            "sku": str(product.get("sku", "")),
            "size": str(product.get("size", "")),
            "colour": str(product.get("colour", "")),
            "quantity": quantity,
            "unit_price": price,
        })

    details = str(address.get("details", "")) if address else ""
    country = str(address.get("country", "Uganda")) if address else "Uganda"
    transport = _transport_charge(details, country) if address else 0
    order_id = secrets.token_hex(8)
    order = {
        "id": order_id,
        "customer_id": customer_id,
        "address_id": address_id,
        "status": "pending_payment",
        "subtotal": subtotal,
        "transport_charge": transport,
        "total": subtotal + transport,
        "discount_amount": 0,
        "items_json": json.dumps(items),
        "shipment_updates_json": "[]",
        "stock_reserved": "FALSE",
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "sales_channel": "online",
    }
    append_record("Orders", order, ORDER_HEADERS)
    session["cart"] = {}
    session.modified = True
    return jsonify({
        "order_id": order_id,
        "subtotal": subtotal,
        "transport_charge": transport,
        "total": subtotal + transport,
    }), 201


@customer_bp.get("/api/orders/mine")
def my_orders():
    customer_id = _customer_id()
    if not customer_id:
        return _error("Customer sign-in is required.", 401)
    orders = [
        row for row in _records("Orders", ORDER_HEADERS)
        if str(row.get("customer_id")) == customer_id
    ]
    orders.sort(key=lambda row: str(row.get("created_at", "")), reverse=True)
    return jsonify([{
        "id": str(row.get("id", "")),
        "status": str(row.get("status") or "pending_payment"),
        "total": float(row.get("total") or 0),
        "created_at": str(row.get("created_at", "")),
        "payments": _payment_responses(row.get("id")),
    } for row in orders]), 200


@customer_bp.get("/api/orders/<string:order_id>")
def get_order(order_id):
    order, error = _customer_order(order_id)
    if error:
        return error
    return jsonify(_order_response(order)), 200


@customer_bp.get("/api/payments/orders/<string:order_id>")
def list_order_payments(order_id):
    order, error = _customer_order(order_id)
    if error:
        return error
    return jsonify(_payment_responses(order.get("id"))), 200


def _reserve_order_stock(order):
    if str(order.get("stock_reserved", "")).upper() in {"TRUE", "1", "YES"}:
        return None

    products = {
        str(row.get("id") or row.get("_row_number")): row
        for row in _records("Products", ["id", "name", "sku", "price", "stock_qty"])
    }
    requirements = []
    for item in _order_items(order):
        product = products.get(str(item.get("variant_id")))
        if not product:
            return _error("A product in this order is no longer available.", 409)
        try:
            quantity = int(item.get("quantity", 0))
            stock = int(float(product.get("stock_qty") or 0))
        except (TypeError, ValueError):
            return _error("Product stock data is invalid.", 409)
        if quantity < 1 or quantity > stock:
            return _error("Not enough stock remains to complete this order.", 409)
        requirements.append((product, stock - quantity))

    for product, remaining_stock in requirements:
        update_record("Products", product["_row_number"], {"stock_qty": remaining_stock})
    update_record("Orders", order["_row_number"], {"stock_reserved": "TRUE"})
    return None


def _payment_password_is_valid(customer_id, password):
    customer = next(
        (row for row in _records("Customers", CUSTOMER_HEADERS) if str(row.get("id")) == customer_id),
        None,
    )
    if not customer:
        return False, "Customer account not found."
    password_hash = str(customer.get("password_hash", ""))
    if not password_hash:
        return False, "Set a payment password before paying."
    try:
        valid = check_password_hash(password_hash, password)
    except (ValueError, TypeError):
        valid = False
    return valid, None if valid else "Incorrect payment password."


def _make_payment(order, method, payment_type, status, phone):
    payment_id = secrets.token_hex(8)
    transaction_id = f"BETHEL-{secrets.token_hex(6).upper()}"
    receipt_id = f"RCT-{payment_id.upper()}"
    payment = {
        "id": payment_id,
        "order_id": str(order.get("id")),
        "method": method,
        "status": status,
        "payment_type": payment_type,
        "payer_phone": phone,
        "amount": float(order.get("total") or 0),
        "currency": "UGX",
        "transaction_id": transaction_id,
        "receipt_id": receipt_id,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    append_record("Payments", payment, PAYMENT_HEADERS)
    return payment


def _payment_response(payment):
    return {
        "payment_id": payment["id"],
        "receipt_id": payment["receipt_id"],
        "transaction_id": payment["transaction_id"],
        "order_id": payment["order_id"],
        "method": payment["method"],
        "payment_type": payment["payment_type"],
        "payer_phone": payment["payer_phone"],
        "amount": payment["amount"],
        "currency": payment["currency"],
        "status": payment["status"],
        "created_at": payment["created_at"],
    }


@customer_bp.post("/api/payments/<string:order_id>/cash-on-delivery")
def request_cash_on_delivery(order_id):
    order, error = _customer_order(order_id)
    if error:
        return error
    data = request.get_json(silent=True) or {}
    valid, password_error = _payment_password_is_valid(_customer_id(), str(data.get("password", "")))
    if not valid:
        return _error(password_error, 400 if password_error and password_error.startswith("Set ") else 401)
    if _payment_responses(order_id):
        return _error("A payment method has already been selected for this order.", 409)
    stock_error = _reserve_order_stock(order)
    if stock_error:
        return stock_error

    payment = _make_payment(
        order, "cash", "cash_on_delivery", "pending",
        str(session.get("customer_phone", "")),
    )
    return jsonify({
        "message": "Cash on delivery selected.",
        "receipt": _payment_response(payment),
    }), 201


@customer_bp.post("/api/payments/<string:order_id>/initiate")
def initiate_mobile_payment(order_id):
    order, error = _customer_order(order_id)
    if error:
        return error
    data = request.get_json(silent=True) or {}
    valid, password_error = _payment_password_is_valid(_customer_id(), str(data.get("password", "")))
    if not valid:
        return _error(password_error, 400 if password_error and password_error.startswith("Set ") else 401)

    method = str(data.get("method", "")).strip().lower()
    if method not in {"mtn_momo", "airtel_money", "mpesa"}:
        return _error("Invalid payment method.", 400)
    phone = str(data.get("phone", "")).strip()
    if not phone:
        return _error("Phone number is required.", 400)
    if _payment_responses(order_id):
        return _error("A payment method has already been selected for this order.", 409)
    if os.environ.get("PAYMENT_MOCK_MODE", "").strip().lower() != "true":
        return _error("Mobile money payments are not configured. Choose cash on delivery or enable demo payment mode.", 501)

    stock_error = _reserve_order_stock(order)
    if stock_error:
        return stock_error
    payment = _make_payment(order, method, "mobile_money", "success", phone)
    update_record("Orders", order["_row_number"], {"status": "paid"})
    return jsonify({
        "message": "Payment successful (demo mode).",
        "payment_id": payment["id"],
        "receipt": _payment_response(payment),
    }), 200
