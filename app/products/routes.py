"""Google Sheets-backed product catalog API."""
import json
import os
import secrets
import time
import uuid

import requests
from flask import Blueprint, current_app, jsonify, request, session
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2.service_account import Credentials
from werkzeug.utils import secure_filename

from app.sheets_db import append_record, ensure_headers, list_records

products_bp = Blueprint("products", __name__, url_prefix="/api/products")
MAX_BATCH_SIZE = 50
MAX_PHOTO_BYTES = 5 * 1024 * 1024
MAX_PHOTOS_PER_PRODUCT = 5
ALLOWED_PHOTO_TYPES = {
    "image/jpeg": {"jpg", "jpeg"},
    "image/png": {"png"},
    "image/webp": {"webp"},
    "image/gif": {"gif"},
}
PRODUCT_HEADERS = [
    "id", "name", "sku", "barcode", "category", "price", "size", "colour",
    "age_range", "stock_qty", "description", "photo_urls", "sale_amount",
    "is_active", "created_at",
]
SUBMISSION_HEADERS = [
    "id", "type", "batch_id", "data_json", "status", "submitted_by",
    "submitted_by_name", "created_at", "reviewed_by",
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
        try:
            decoded_urls = json.loads(image_urls)
        except json.JSONDecodeError:
            decoded_urls = None
        image_urls = (
            decoded_urls
            if isinstance(decoded_urls, list)
            else [item.strip() for item in image_urls.split(",") if item.strip()]
        )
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


def _drive_credentials():
    raw = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        raise RuntimeError("Google Drive uploads are not configured.")
    info = json.loads(raw)
    if isinstance(info.get("private_key"), str):
        info["private_key"] = info["private_key"].replace("\\n", "\n")
    credentials = Credentials.from_service_account_info(
        info,
        scopes=["https://www.googleapis.com/auth/drive"],
    )
    credentials.refresh(GoogleAuthRequest())
    return credentials


def _drive_error_details(response):
    try:
        payload = response.json()
    except (ValueError, AttributeError):
        payload = {}
    error = payload.get("error", {}) if isinstance(payload, dict) else {}
    if not isinstance(error, dict):
        return set(), ""
    reasons = {
        item.get("reason")
        for item in error.get("errors", [])
        if isinstance(item, dict) and item.get("reason")
    }
    return reasons, _clean_text(error.get("message"))[:300]


def _upload_photo_to_drive(photo, credentials):
    original_name = secure_filename(photo.filename or "")
    if not original_name:
        raise ValueError("Photo filename is invalid.")

    content_type = (photo.mimetype or "").lower()
    extension = original_name.rsplit(".", 1)[-1].lower() if "." in original_name else ""
    if content_type not in ALLOWED_PHOTO_TYPES or extension not in ALLOWED_PHOTO_TYPES[content_type]:
        raise ValueError("Upload JPG, PNG, WEBP, or GIF product photos.")

    content = photo.read(MAX_PHOTO_BYTES + 1)
    if not content:
        raise ValueError("The uploaded photo is empty.")
    if len(content) > MAX_PHOTO_BYTES:
        raise ValueError("Each product photo must be 5 MB or smaller.")

    boundary = "bethel_" + uuid.uuid4().hex
    metadata = {"name": f"{uuid.uuid4().hex}_{original_name}"}
    folder_id = os.environ.get("GOOGLE_DRIVE_UPLOAD_FOLDER_ID", "").strip()
    if not folder_id:
        raise RuntimeError(
            "Photo uploads require GOOGLE_DRIVE_UPLOAD_FOLDER_ID to point to a "
            "folder in a Shared Drive."
        )
    if any(character.isspace() for character in folder_id) or folder_id.startswith(("http://", "https://")):
        raise RuntimeError(
            "GOOGLE_DRIVE_UPLOAD_FOLDER_ID must contain only one folder ID, not a URL "
            "or multiple IDs. Copy the ID from the Shared Drive folder URL."
        )
    metadata["parents"] = [folder_id]

    body = (
        f"--{boundary}\r\n"
        "Content-Type: application/json; charset=UTF-8\r\n\r\n"
        + json.dumps(metadata)
        + f"\r\n--{boundary}\r\n"
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode("utf-8") + content + f"\r\n--{boundary}--".encode("utf-8")

    response = requests.post(
        "https://www.googleapis.com/upload/drive/v3/files",
        params={"uploadType": "multipart", "fields": "id", "supportsAllDrives": "true"},
        headers={
            "Authorization": f"Bearer {credentials.token}",
            "Content-Type": f"multipart/related; boundary={boundary}",
        },
        data=body,
        timeout=25,
    )
    if not response.ok:
        reasons, message = _drive_error_details(response)
        current_app.logger.error(
            "Google Drive photo upload failed: status=%s reasons=%s message=%s",
            response.status_code,
            sorted(reasons),
            message,
        )
        if "storageQuotaExceeded" in reasons:
            raise RuntimeError(
                "Google Drive storage quota was exceeded. Put the configured folder "
                "in a Shared Drive and add the service account as a member with "
                "permission to add files."
            )
        if "accessNotConfigured" in reasons:
            raise RuntimeError("Enable the Google Drive API for the configured Google Cloud project.")
        if reasons.intersection({"insufficientPermissions", "teamDriveMembershipRequired"}):
            raise RuntimeError(
                "Add the Google service account to the Shared Drive containing the "
                "configured photo folder with permission to add files."
            )
        if response.status_code == 404:
            raise RuntimeError(
                "Google Drive could not find or access the configured upload folder. "
                "Set GOOGLE_DRIVE_UPLOAD_FOLDER_ID to one existing folder ID inside "
                "a Shared Drive, then add the service account as a member with "
                "permission to add files. Do not paste the folder URL or multiple IDs."
            )
        detail = f" ({message})" if message else ""
        raise RuntimeError(
            f"Google Drive rejected the photo upload (HTTP {response.status_code}){detail}. "
            "Check the Drive API, Shared Drive membership, folder ID, and Vercel service-account configuration."
        )

    file_id = response.json().get("id")
    if not file_id:
        raise RuntimeError("Photo storage service returned no file ID.")

    permission_response = requests.post(
        f"https://www.googleapis.com/drive/v3/files/{file_id}/permissions",
        params={"fields": "id", "supportsAllDrives": "true"},
        headers={"Authorization": f"Bearer {credentials.token}"},
        json={"type": "anyone", "role": "reader"},
        timeout=15,
    )
    if not permission_response.ok:
        reasons, message = _drive_error_details(permission_response)
        current_app.logger.error(
            "Google Drive photo permission setup failed: status=%s reasons=%s message=%s",
            permission_response.status_code,
            sorted(reasons),
            message,
        )
        detail = f" ({message})" if message else ""
        raise RuntimeError(
            "Photo was uploaded to Drive, but its public viewing permission was rejected "
            f"(HTTP {permission_response.status_code}){detail}. Check the Shared Drive's "
            "sharing policy; the shop needs public read-only access to product images."
        )

    return f"https://drive.google.com/uc?export=view&id={file_id}"


@products_bp.post("/upload", strict_slashes=False)
def upload_product_photo():
    if not _staff_required():
        return jsonify({"error": "Staff login required to upload product photos."}), 401

    photos = [photo for photo in request.files.getlist("photos") if photo and photo.filename]
    if not photos:
        return jsonify({"error": "Select at least one product photo."}), 400
    if len(photos) > MAX_PHOTOS_PER_PRODUCT:
        return jsonify({"error": f"Upload no more than {MAX_PHOTOS_PER_PRODUCT} photos per product."}), 400

    try:
        credentials = _drive_credentials()
        urls = [_upload_photo_to_drive(photo, credentials) for photo in photos]
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except (RuntimeError, requests.RequestException, json.JSONDecodeError) as exc:
        current_app.logger.warning("Product photo upload failed: %s", exc)
        return jsonify({"error": str(exc) if isinstance(exc, RuntimeError) else "Photo storage is temporarily unavailable."}), 503

    return jsonify({"urls": urls, "url": urls[0]}), 201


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
    product_id = row.get("id") or str(row.get("_row_number", ""))
    variant = {
        "id": product_id,
        "sku": row.get("sku", ""),
        "size": row.get("size", ""),
        "colour": row.get("colour", ""),
        "age_range": row.get("age_range", ""),
        "price": max(0, price - sale_amount),
        "available_stock": stock_qty,
    }
    return {
        "id": product_id,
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
        "variants": [variant],
        "rating": {"average": 0, "count": 0},
        "sale_amount": sale_amount,
        "on_sale": sale_amount > 0,
        "is_active": str(row.get("is_active", "TRUE")).upper() not in {"FALSE", "0", "NO"},
    }


@products_bp.get("", strict_slashes=False)
def list_products():
    try:
        rows = list_records("Products")
    except Exception:
        current_app.logger.exception("Could not load products from Google Sheets.")
        return jsonify({"error": "The product catalog is temporarily unavailable."}), 503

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


@products_bp.post("/submissions", strict_slashes=False)
def create_product_submission():
    if not _staff_required():
        return jsonify({"error": "Staff login required."}), 401
    data = request.get_json(silent=True) or {}
    try:
        product = _normalize_product(data)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    submission_id = secrets.token_hex(8)
    append_record("Submissions", {
        "id": submission_id,
        "type": "product",
        "batch_id": "",
        "data_json": json.dumps(product),
        "status": "pending",
        "submitted_by": session.get("staff_email") or session.get("staff_id"),
        "submitted_by_name": session.get("staff_name", ""),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "reviewed_by": "",
    }, SUBMISSION_HEADERS)
    return jsonify({"success": True, "id": submission_id}), 201


@products_bp.post("/submissions/batch", strict_slashes=False)
def create_product_submission_batch():
    if not _staff_required():
        return jsonify({"error": "Staff login required."}), 401
    data = request.get_json(silent=True) or {}
    batch_id = _clean_text(data.get("batch_id"))
    items = data.get("products")
    if not batch_id or not isinstance(items, list) or not items:
        return jsonify({"error": "batch_id and a non-empty products list are required."}), 400
    if len(items) > MAX_BATCH_SIZE:
        return jsonify({"error": f"a batch can contain at most {MAX_BATCH_SIZE} products"}), 400

    ensure_headers("Submissions", SUBMISSION_HEADERS)
    existing = list_records("Submissions")
    if any(str(row.get("batch_id", "")) == batch_id for row in existing):
        return jsonify({"success": True, "created": 0, "duplicate": True}), 200
    try:
        products = [_normalize_product(item) for item in items]
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400

    timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    ids = []
    for product in products:
        submission_id = secrets.token_hex(8)
        ids.append(submission_id)
        append_record("Submissions", {
            "id": submission_id,
            "type": "product",
            "batch_id": batch_id,
            "data_json": json.dumps(product),
            "status": "pending",
            "submitted_by": session.get("staff_email") or session.get("staff_id"),
            "submitted_by_name": session.get("staff_name", ""),
            "created_at": timestamp,
            "reviewed_by": "",
        }, SUBMISSION_HEADERS)
    return jsonify({"success": True, "created": len(products), "ids": ids}), 201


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
