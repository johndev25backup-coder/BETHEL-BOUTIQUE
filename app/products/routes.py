"""Google Sheets-backed product catalog API."""
import json
import secrets

from flask import Blueprint, jsonify, request, session

from app.sheets_db import append_record, list_records, update_record

products_bp = Blueprint("products", __name__, url_prefix="/api/products")
MAX_BATCH_SIZE = 50
PRODUCT_HEADERS = [
    "id", "name", "sku", "barcode", "category", "price", "size", "colour",
    "age_range", "stock_qty", "description", "photo_urls", "sale_amount",
    "is_active", "created_at",
]


def _staff_required():
    return bool(session.get("authenticated") and session.get("staff_role") in {"STAFF", "OWNER"})


def _owner_required():
    return bool(session.get("authenticated") and session.get("staff_role") == "OWNER")


def _clean_text(value):
    return str(value or "").strip()


def _float(value, field="price", allow_zero=True):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{field} must be a number")
    if number < 0 and allow_zero:
        raise ValueError(f"{field} cannot be negative")
    if number <= 0 and not allow_zero:
        raise ValueError(f"{field} must be greater than zero")
    return number


def _normalize_product(data):
    if not isinstance(data, dict):
        raise ValueError("each product must be an object")
    name = _clean_text(data.get("name"))
    sku = _clean_text(data.get("sku") or data.get("barcode"))
    if not name:
        raise ValueError("product name is required")
    if not sku:
        raise ValueError("SKU or barcode is required")

    price = _float(data.get("price", 0), "price", allow_zero=False)
    stock_qty = int(_float(data.get("stock_qty", 0), "stock_qty"))
    sale_amount = _float(data.get("sale_amount", 0), "sale_amount")

    image_urls = data.get("image_urls") or data.get("photo_urls") or []
    if isinstance(image_urls, str):
        image_urls = [item.strip() for item in image_urls.split(",") if item.strip()]
    if not isinstance(image_urls, list):
        image_urls = []

    return {
        "id": _clean_text(data.get("id")) or secrets.token_hex(8),
        "name": name,
        "sku": sku,
        "barcode": _clean_text(data.get("barcode")) or sku,
        "category": _clean_text(data.get("category")) or "General",
        "price": price,
        "size": _clean_text(data.get("size")),
        "colour": _clean_text(data.get("colour")),
        "age_range": _clean_text(data.get("age_range")),
        "stock_qty": stock_qty,
        "description": _clean_text(data.get("description")),
        "photo_urls": json.dumps(image_urls),
        "sale_amount": sale_amount,
        "is_active": _clean_text(data.get("is_active") or "TRUE").upper(),
        "created_at": _clean_text(data.get("created_at")),
    }


def _product_response(row):
    try:
        photo_urls = json.loads(row.get("photo_urls") or "[]")
    except (TypeError, json.JSONDecodeError):
        photo_urls = []
    if not isinstance(photo_urls, list):
        photo_urls = []

    price = float(row.get("price") or 0)
    sale_amount = float(row.get("sale_amount") or 0)
    stock_qty = int(float(row.get("stock_qty") or 0))
    return {
        "id": row.get("id") or str(row.get("_row_number", "")),
        "name": row.get("name", ""),
        "sku": row.get("sku", ""),
        "barcode": row.get("barcode", "") or row.get("sku", ""),
        "category": row.get("category", "General") or "General",
        "price": price,
        "size": row.get("size", ""),
        "colour": row.get("colour", ""),
        "age_range": row.get("age_range", ""),
        "stock_qty": stock_qty,
        "available_stock": stock_qty,
        "description": row.get("description", ""),
        "images": photo_urls,
        "photo_urls": photo_urls,
        "sale_amount": sale_amount,
        "on_sale": sale_amount > 0,
        "is_active": str(row.get("is_active", "TRUE")).upper() not in {"FALSE", "0", "NO"},
    }


@products_bp.get("", strict_slashes=False)
def list_products():
    try:
        rows = list_records("Products")
    except Exception:
        rows = []

    search = _clean_text(request.args.get("q")).lower()
    category = _clean_text(request.args.get("category"))
    sort = _clean_text(request.args.get("sort", "newest")).lower()
    products = []
    for row in rows:
        product = _product_response(row)
        if not product["is_active"]:
            continue
        if search and search not in product["name"].lower() and search not in product["sku"].lower():
            continue
        if category and category.lower() != product["category"].lower():
            continue
        products.append(product)

    if sort == "price_low_high":
        products.sort(key=lambda item: item["price"])
    elif sort == "price_high_low":
        products.sort(key=lambda item: item["price"], reverse=True)
    elif sort == "name":
        products.sort(key=lambda item: item["name"].lower())
    else:
        products.sort(key=lambda item: item["name"].lower())
    return jsonify(products), 200


@products_bp.post("", strict_slashes=False)
def create_product():
    if not _owner_required():
        return jsonify({"error": "Owner access required."}), 403
    try:
        product = _normalize_product(request.get_json(silent=True) or {})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    rows = list_records("Products")
    sku = product["sku"].lower()
    if any(str(row.get("sku", "")).strip().lower() == sku for row in rows):
        return jsonify({"error": "A product with this SKU already exists."}), 409

    append_record("Products", product, PRODUCT_HEADERS)
    return jsonify({"success": True, "product": product}), 201


@products_bp.post("/batch", strict_slashes=False)
def create_product_batch():
    if not _owner_required():
        return jsonify({"error": "Owner access required."}), 403

    data = request.get_json(silent=True) or {}
    items = data.get("products")
    if not isinstance(items, list) or not items:
        return jsonify({"error": "products must be a non-empty list"}), 400
    if len(items) > MAX_BATCH_SIZE:
        return jsonify({"error": f"a batch can contain at most {MAX_BATCH_SIZE} products"}), 400

    try:
        products = [_normalize_product(item) for item in items]
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    skus = [item["sku"].lower() for item in products]
    if len(set(skus)) != len(skus):
        return jsonify({"error": "Each product in the batch must have a unique SKU."}), 400

    existing = list_records("Products")
    existing_skus = {str(row.get("sku", "")).strip().lower() for row in existing}
    duplicates = sorted(set(skus).intersection(existing_skus))
    if duplicates:
        return jsonify({"error": f"SKU already exists: {duplicates[0]}"}), 409

    for product in products:
        append_record("Products", product, PRODUCT_HEADERS)
    return jsonify({"success": True, "created": len(products), "ids": [item["id"] for item in products]}), 201


@products_bp.get("/lookup", strict_slashes=False)
def lookup_product():
    if not _staff_required():
        return jsonify({"error": "Login required."}), 401
    code = _clean_text(request.args.get("code") or request.args.get("barcode") or request.args.get("sku"))
    if not code:
        return jsonify({"error": "Barcode or SKU is required."}), 400

    for row in list_records("Products"):
        if code.lower() in {
            str(row.get("barcode", "")).strip().lower(),
            str(row.get("sku", "")).strip().lower(),
        }:
            return jsonify(_product_response(row)), 200
    return jsonify({"error": "No product matches that barcode or SKU."}), 404
