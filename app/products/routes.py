from flask import Blueprint, jsonify, request

from app.models import Category, DiscountRule, Product, ProductVariant

products_bp = Blueprint("products", __name__, url_prefix="/api/products")


def _variant_to_dict(variant: ProductVariant):
    return {
        "id": variant.id,
        "sku": variant.sku,
        "size": variant.size,
        "colour": variant.colour,
        "age_range": variant.age_range,
        "price": float(variant.effective_price),
        "available_stock": variant.available_stock,
    }


def _product_to_dict(product: Product):
    """Shape compatible with both the new API and the existing frontend."""
    variants = product.variants or []
    primary = variants[0] if variants else None
    return {
        "id": product.id,
        "name": product.name,
        "description": product.description or "",
        "category": product.category.name if product.category else None,
        "base_price": float(product.base_price),
        "price": float(primary.effective_price) if primary else float(product.base_price),
        "sku": primary.sku if primary else None,
        "size": primary.size if primary else None,
        "colour": primary.colour if primary else None,
        "age_range": primary.age_range if primary else None,
        "available_stock": primary.available_stock if primary else 0,
        "stock_qty": primary.available_stock if primary else 0,
        "is_active": product.is_active,
        "on_sale": False,
        "images": [img.url for img in product.images],
        "photo_urls": [img.url for img in product.images],
        "rating": {"average": 0, "count": 0},
        "variants": [_variant_to_dict(v) for v in variants],
    }


@products_bp.route("", methods=["GET"])
def list_products():
    """
    Public, read-only catalog listing. Supports the filter/search/sort
    behaviour described in the spec. This route is intentionally
    unauthenticated (anyone can browse) - only cart/checkout require login.
    """
    query = Product.query.filter_by(is_active=True)

    category_name = request.args.get("category")
    if category_name:
        query = query.join(Category).filter(Category.name == category_name)

    keyword = request.args.get("q")
    if keyword:
        like_pattern = f"%{keyword}%"
        # .ilike() is parameterized by SQLAlchemy - the keyword is bound as
        # data, never concatenated into the SQL string.
        query = query.filter(Product.name.ilike(like_pattern))

    min_price = request.args.get("min_price", type=float)
    max_price = request.args.get("max_price", type=float)
    if min_price is not None:
        query = query.filter(Product.base_price >= min_price)
    if max_price is not None:
        query = query.filter(Product.base_price <= max_price)

    sort = request.args.get("sort", "newest")
    if sort == "price_low_high":
        query = query.order_by(Product.base_price.asc())
    elif sort == "price_high_low":
        query = query.order_by(Product.base_price.desc())
    else:
        query = query.order_by(Product.created_at.desc())

    products = query.limit(60).all()
    return jsonify([_product_to_dict(p) for p in products]), 200


@products_bp.route("/<int:product_id>", methods=["GET"])
def get_product(product_id):
    product = Product.query.get_or_404(product_id)
    return jsonify(_product_to_dict(product)), 200


@products_bp.route("/on-sale", methods=["GET"])
def list_on_sale():
    """Surfaces items covered by an active discount rule (Section 7)."""
    from datetime import datetime
    now = datetime.utcnow()
    active_rules = DiscountRule.query.filter(
        DiscountRule.is_active.is_(True)
    ).filter(
        (DiscountRule.start_date.is_(None)) | (DiscountRule.start_date <= now)
    ).filter(
        (DiscountRule.end_date.is_(None)) | (DiscountRule.end_date >= now)
    ).all()

    category_ids = {r.category_id for r in active_rules if r.category_id}
    if category_ids:
        products = Product.query.filter(Product.category_id.in_(category_ids)).all()
    else:
        # A rule with no category = store-wide, so include everything active
        products = Product.query.filter_by(is_active=True).all() if active_rules else []

    return jsonify([_product_to_dict(p) for p in products]), 200


# ---------------------------------------------------------------------------
# Compatibility / operational endpoints expected by the frontend
# ---------------------------------------------------------------------------

from flask_login import current_user
from app.decorators import role_required, log_audit_event
from app.extensions import db, limiter
from app.models import UserRole, ProductImage, StockLedgerEntry


@products_bp.route("/lookup", methods=["GET"])
@role_required(UserRole.STAFF, UserRole.OWNER)
def lookup_product():
    """Barcode / SKU lookup for POS and stock operations."""
    q = (request.args.get("q") or request.args.get("sku") or request.args.get("barcode") or "").strip()
    if not q:
        return jsonify({"error": "q, sku or barcode is required"}), 400
    variant = ProductVariant.query.filter(
        (ProductVariant.sku == q)
    ).first()
    if not variant:
        return jsonify({"error": "not found"}), 404
    return jsonify({
        "product": _product_to_dict(variant.product),
        "variant": _variant_to_dict(variant),
    }), 200


@products_bp.route("/batch", methods=["POST"])
@role_required(UserRole.STAFF, UserRole.OWNER)
@limiter.limit("20 per minute")
def batch_create_products():
    """
    Create multiple products + variants in one request.
    Expected body: { "products": [ { name, description, category, price, sku, size, colour, age_range, stock_qty }, ... ] }
    """
    data = request.get_json(silent=True) or {}
    items = data.get("products") or data.get("items") or []
    if not items:
        return jsonify({"error": "products array is required"}), 400
    if len(items) > 50:
        return jsonify({"error": "maximum 50 products per batch"}), 400

    created = []
    for item in items:
        name = (item.get("name") or "").strip()
        if not name:
            continue
        sku = (item.get("sku") or "").strip()
        if not sku:
            return jsonify({"error": f"SKU is required for product '{name}'"}), 400
        if ProductVariant.query.filter_by(sku=sku).first():
            return jsonify({"error": f"SKU '{sku}' already exists"}), 409

        category_name = (item.get("category") or "Uncategorized").strip()
        category = Category.query.filter_by(name=category_name).first()
        if not category:
            category = Category(name=category_name, variant_schema={"size": True, "colour": True, "age_range": True})
            db.session.add(category)
            db.session.flush()

        try:
            price = float(item.get("price") or item.get("base_price") or 0)
        except (TypeError, ValueError):
            price = 0

        product = Product(
            category_id=category.id,
            name=name,
            description=item.get("description") or "",
            base_price=price,
            is_active=True,
        )
        db.session.add(product)
        db.session.flush()

        variant = ProductVariant(
            product_id=product.id,
            sku=sku,
            size=item.get("size"),
            colour=item.get("colour"),
            age_range=item.get("age_range"),
        )
        db.session.add(variant)
        db.session.flush()

        stock_qty = int(item.get("stock_qty") or item.get("available_stock") or 0)
        if stock_qty > 0:
            db.session.add(StockLedgerEntry(
                variant_id=variant.id,
                quantity_change=stock_qty,
                reason="restock",
                reference_type="batch_create",
                staff_user_id=current_user.id,
                notes="Initial stock from batch create",
            ))

        created.append({"product_id": product.id, "variant_id": variant.id, "sku": sku})

    db.session.commit()
    log_audit_event(action="products_batch_created", details={"count": len(created)})
    return jsonify({"message": "batch saved", "created": created}), 201


@products_bp.route("/upload", methods=["POST"])
@role_required(UserRole.STAFF, UserRole.OWNER)
@limiter.limit("30 per minute")
def upload_product_image():
    """
    Accepts multipart image upload or a URL.
    For production, store files in object storage (S3/R2) instead of local disk.
    """
    data = request.get_json(silent=True) or {}
    product_id = data.get("product_id") or request.form.get("product_id")
    url = data.get("url") or request.form.get("url")

    if not product_id:
        return jsonify({"error": "product_id is required"}), 400
    product = Product.query.get(product_id)
    if not product:
        return jsonify({"error": "product not found"}), 404

    if not url:
        # File upload path – in real production push to object storage
        f = request.files.get("file") or request.files.get("image")
        if not f:
            return jsonify({"error": "url or file is required"}), 400
        # Placeholder: return a note; do not write arbitrary files to disk in serverless
        return jsonify({
            "error": "file upload to object storage not yet configured – pass a public url instead"
        }), 501

    img = ProductImage(product_id=product.id, url=url, is_primary=not product.images)
    db.session.add(img)
    db.session.commit()
    return jsonify({"message": "image added", "url": url}), 201
