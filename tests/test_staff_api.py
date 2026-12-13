import json
import os
import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from app import create_app
from werkzeug.security import check_password_hash


class StaffApiTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {"SECRET_KEY": "test-secret-key"})
        self.environment.start()
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()
        self.tables = {
            "Products": [{
                "id": "dress-1",
                "name": "Ankara Dress",
                "sku": "DRESS-001",
                "barcode": "DRESS-001",
                "category": "Dresses",
                "price": "30000",
                "sale_amount": "0",
                "size": "M",
                "colour": "Blue",
                "stock_qty": "5",
                "photo_urls": "[]",
                "is_active": "TRUE",
                "_row_number": 2,
            }],
            "Customers": [],
            "Orders": [],
            "Payments": [],
            "Shifts": [],
            "Submissions": [],
            "Staff": [],
        }

        def append_record(sheet_name, record, required_headers=None):
            stored = dict(record)
            stored["_row_number"] = len(self.tables.setdefault(sheet_name, [])) + 2
            self.tables[sheet_name].append(stored)
            return stored["_row_number"]

        def update_record(sheet_name, row_number, values):
            self.tables[sheet_name][int(row_number) - 2].update(values)

        self.patches = []
        for module in ("app.staff_routes", "app.admin.routes", "app.products.routes"):
            self.patches.extend([
                patch(f"{module}.list_records", side_effect=lambda name: self.tables.setdefault(name, [])),
                patch(f"{module}.append_record", side_effect=append_record),
            ])
        self.patches.extend([
            patch("app.staff_routes._records", side_effect=lambda name, headers: self.tables.setdefault(name, [])),
            patch("app.staff_routes.update_record", side_effect=update_record),
            patch("app.products.routes.ensure_headers"),
            patch("app.admin.routes.ensure_headers"),
            patch("app.admin.routes.update_record", side_effect=update_record),
            patch("app.admin.routes.delete_record"),
            patch("app.admin.routes.find_record_by", side_effect=lambda sheet, field, value: None),
        ])
        self.mocks = [item.start() for item in self.patches]

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.environment.stop()

    def _login(self, role="STAFF"):
        with self.client.session_transaction() as browser_session:
            browser_session.update({
                "authenticated": True,
                "account_type": "staff",
                "staff_role": role,
                "staff_id": "staff-1",
                "staff_email": "staff@example.test",
                "staff_name": "Test Staff",
            })

    def test_staff_shift_sale_orders_and_reports(self):
        self._login()
        opened = self.client.post("/api/admin/shifts/open", json={"opening_cash": 10000})
        self.assertEqual(opened.status_code, 201, opened.get_data(as_text=True))
        shift_id = opened.get_json()["id"]

        sale = self.client.post("/api/payments/pos-sale", json={
            "customer_name": "Walk-in",
            "customer_phone": "0700000001",
            "items": [
                {"variant_id": "dress-1", "quantity": 1},
                {"variant_id": "dress-1", "quantity": 1},
            ],
        })
        self.assertEqual(sale.status_code, 201, sale.get_data(as_text=True))
        self.assertEqual(sale.get_json()["receipt"]["amount"], 60000)
        self.assertEqual(self.tables["Products"][0]["stock_qty"], 3)

        orders = self.client.get("/api/admin/orders")
        self.assertEqual(orders.status_code, 200)
        self.assertEqual(orders.get_json()[0]["sales_channel"], "walk_in")
        self.assertEqual(len(orders.get_json()[0]["items"]), 2)

        current = self.client.get("/api/admin/shifts/current")
        self.assertEqual(current.get_json()["id"], shift_id)
        self.assertEqual(current.get_json()["cash_sales_total"], 60000)

        summary = self.client.get("/api/admin/reports/summary").get_json()
        self.assertEqual(summary["total_sales"], 60000)
        report = self.client.get("/api/admin/reports/daily").get_json()
        self.assertEqual(report["sales_total"], 60000)
        self.assertEqual(len(report["product_lines"]), 2)

        closed = self.client.post(f"/api/admin/shifts/{shift_id}/close", json={"closing_cash": 70000})
        self.assertEqual(closed.status_code, 200, closed.get_data(as_text=True))

    def test_customer_management_and_stock_count(self):
        self._login()
        customer = self.client.post("/api/admin/customers", json={
            "name": "Customer",
            "phone": "0700000002",
            "email": "customer@example.test",
        })
        self.assertEqual(customer.status_code, 201, customer.get_data(as_text=True))
        self.assertEqual(self.client.get("/api/admin/customers").get_json()[0]["name"], "Customer")

        count = self.client.post("/api/admin/stock/count", json={
            "variant_id": "dress-1",
            "counted_quantity": 2,
        })
        self.assertEqual(count.status_code, 200, count.get_data(as_text=True))
        self.assertEqual(count.get_json()["variance"], -3)
        self.assertEqual(self.tables["Products"][0]["stock_qty"], 2)

        invalid_count = self.client.post("/api/admin/stock/count", json={
            "variant_id": "dress-1",
            "counted_quantity": 2.5,
        })
        self.assertEqual(invalid_count.status_code, 400)
        self.assertEqual(self.tables["Products"][0]["stock_qty"], 2)

    def test_order_status_and_cash_on_delivery_confirmation(self):
        self._login()
        self.tables["Orders"].append({
            "id": "order-1",
            "customer_id": "",
            "status": "paid",
            "items_json": "[]",
            "stock_reserved": "TRUE",
            "_row_number": 2,
        })
        self.tables["Payments"].append({
            "id": "payment-1",
            "order_id": "order-1",
            "method": "cash",
            "payment_type": "cash_on_delivery",
            "status": "pending",
            "_row_number": 2,
        })
        status = self.client.post("/api/orders/order-1/status", json={"status": "processing"})
        self.assertEqual(status.status_code, 200, status.get_data(as_text=True))
        confirmed = self.client.post("/api/payments/payment-1/cash-confirm", json={})
        self.assertEqual(confirmed.status_code, 200, confirmed.get_data(as_text=True))
        self.assertEqual(self.tables["Orders"][0]["status"], "paid")
        self.assertEqual(self.tables["Payments"][0]["status"], "success")

    def test_payment_reversal_restores_inventory(self):
        self._login()
        self.tables["Products"][0]["stock_qty"] = "3"
        self.tables["Orders"].append({
            "id": "order-2",
            "customer_id": "",
            "status": "paid",
            "items_json": json.dumps([{"variant_id": "dress-1", "quantity": 2}]),
            "stock_reserved": "TRUE",
            "_row_number": 2,
        })
        self.tables["Payments"].append({
            "id": "payment-2",
            "order_id": "order-2",
            "status": "success",
            "_row_number": 2,
        })
        response = self.client.post("/api/payments/payment-2/reverse", json={})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(self.tables["Products"][0]["stock_qty"], 5)
        self.assertEqual(self.tables["Orders"][0]["status"], "payment_failed")
        self.assertEqual(self.tables["Payments"][0]["status"], "failed")

    def test_owner_approval_publishes_staff_product_submission(self):
        self._login("OWNER")
        photo_urls = ["https://drive.google.com/uc?export=view&id=photo-1"]
        submission = {
            "id": "submission-1",
            "type": "product",
            "status": "pending",
            "data_json": json.dumps({
                "name": "New Bag",
                "sku": "BAG-001",
                "price": 25000,
                "stock_qty": 4,
                "photo_urls": json.dumps(photo_urls),
            }),
            "_row_number": 2,
        }
        self.tables["Submissions"].append(submission)
        response = self.client.post("/api/admin/product-submissions/submission-1/review", json={"approve": True})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(submission["status"], "approved")
        self.assertEqual(self.tables["Products"][-1]["sku"], "BAG-001")
        self.assertEqual(json.loads(self.tables["Products"][-1]["photo_urls"]), photo_urls)

    def test_owner_product_batch_persists_uploaded_photo_urls(self):
        self._login("OWNER")
        photo_urls = ["https://drive.google.com/uc?export=view&id=photo-2"]

        response = self.client.post("/api/products/batch", json={
            "batch_id": "batch-photo-1",
            "products": [{
                "name": "Photo Bag",
                "sku": "BAG-PHOTO-001",
                "price": 25000,
                "stock_qty": 4,
                "image_urls": photo_urls,
            }],
        })

        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        stored = next(row for row in self.tables["Products"] if row["sku"] == "BAG-PHOTO-001")
        self.assertEqual(json.loads(stored["photo_urls"]), photo_urls)

    def test_staff_product_submission_batch_is_idempotent(self):
        self._login()
        payload = {
            "batch_id": "batch-1",
            "products": [{"name": "New Bag", "sku": "BAG-002", "price": 25000, "stock_qty": 4}],
        }
        created = self.client.post("/api/products/submissions/batch", json=payload)
        duplicate = self.client.post("/api/products/submissions/batch", json=payload)
        self.assertEqual(created.status_code, 201, created.get_data(as_text=True))
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(duplicate.get_json()["duplicate"], True)
        self.assertEqual(len(self.tables["Submissions"]), 1)

    def test_staff_photo_upload_uses_configured_shared_drive_folder(self):
        self._login()

        class DriveResponse:
            ok = True
            status_code = 200

            def __init__(self, file_id="photo-1"):
                self.file_id = file_id

            def json(self):
                return {"id": self.file_id}

        with patch.dict(os.environ, {"GOOGLE_DRIVE_UPLOAD_FOLDER_ID": "shared-folder"}), \
                patch("app.products.routes._drive_credentials", return_value=SimpleNamespace(token="token")), \
                patch("app.products.routes.requests.post", side_effect=[DriveResponse(), DriveResponse()]) as drive_post:
            response = self.client.post(
                "/api/products/upload",
                data={"photos": (BytesIO(b"image data"), "dress.jpg", "image/jpeg")},
                content_type="multipart/form-data",
            )

        self.assertEqual(response.status_code, 201, response.get_data(as_text=True))
        self.assertEqual(response.get_json()["urls"], ["https://drive.google.com/uc?export=view&id=photo-1"])
        self.assertEqual(drive_post.call_count, 2)
        self.assertEqual(drive_post.call_args_list[0].kwargs["params"]["supportsAllDrives"], "true")
        self.assertEqual(drive_post.call_args_list[1].kwargs["params"]["supportsAllDrives"], "true")

    def test_photo_upload_reports_missing_shared_drive_folder(self):
        self._login()
        with patch.dict(os.environ, {"GOOGLE_DRIVE_UPLOAD_FOLDER_ID": ""}), \
                patch("app.products.routes._drive_credentials", return_value=SimpleNamespace(token="token")):
            response = self.client.post(
                "/api/products/upload",
                data={"photos": (BytesIO(b"image data"), "dress.jpg", "image/jpeg")},
                content_type="multipart/form-data",
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("GOOGLE_DRIVE_UPLOAD_FOLDER_ID", response.get_json()["error"])

    def test_photo_upload_surfaces_drive_rejection_reason(self):
        self._login()

        class DriveErrorResponse:
            ok = False
            status_code = 403

            @staticmethod
            def json():
                return {"error": {
                    "message": "Service Accounts do not have storage quota.",
                    "errors": [{"reason": "storageQuotaExceeded"}],
                }}

        with patch.dict(os.environ, {"GOOGLE_DRIVE_UPLOAD_FOLDER_ID": "folder-id"}), \
                patch("app.products.routes._drive_credentials", return_value=SimpleNamespace(token="token")), \
                patch("app.products.routes.requests.post", return_value=DriveErrorResponse()):
            response = self.client.post(
                "/api/products/upload",
                data={"photos": (BytesIO(b"image data"), "dress.jpg", "image/jpeg")},
                content_type="multipart/form-data",
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("Shared Drive", response.get_json()["error"])
        self.assertIn("permission to add files", response.get_json()["error"])

    def test_photo_upload_explains_missing_or_inaccessible_folder(self):
        self._login()

        class DriveNotFoundResponse:
            ok = False
            status_code = 404

            @staticmethod
            def json():
                return {"error": {
                    "message": "File not found: folder-id unexpected-id.",
                    "errors": [{"reason": "notFound"}],
                }}

        with patch.dict(os.environ, {"GOOGLE_DRIVE_UPLOAD_FOLDER_ID": "folder-id"}), \
                patch("app.products.routes._drive_credentials", return_value=SimpleNamespace(token="token")), \
                patch("app.products.routes.requests.post", return_value=DriveNotFoundResponse()):
            response = self.client.post(
                "/api/products/upload",
                data={"photos": (BytesIO(b"image data"), "dress.jpg", "image/jpeg")},
                content_type="multipart/form-data",
            )

        error = response.get_json()["error"]
        self.assertEqual(response.status_code, 503)
        self.assertIn("could not find or access", error)
        self.assertIn("one existing folder ID", error)
        self.assertNotIn("unexpected-id", error)

    def test_photo_upload_rejects_multiple_folder_ids(self):
        self._login()
        with patch.dict(os.environ, {"GOOGLE_DRIVE_UPLOAD_FOLDER_ID": "folder-one folder-two"}), \
                patch("app.products.routes._drive_credentials", return_value=SimpleNamespace(token="token")), \
                patch("app.products.routes.requests.post") as drive_post:
            response = self.client.post(
                "/api/products/upload",
                data={"photos": (BytesIO(b"image data"), "dress.jpg", "image/jpeg")},
                content_type="multipart/form-data",
            )

        self.assertEqual(response.status_code, 503)
        self.assertIn("only one folder ID", response.get_json()["error"])
        drive_post.assert_not_called()

    def test_customer_cannot_use_staff_management_api(self):
        with self.client.session_transaction() as browser_session:
            browser_session.update({"authenticated": True, "account_type": "customer"})
        response = self.client.get("/api/admin/orders")
        self.assertEqual(response.status_code, 403)

    def test_owner_can_create_staff_with_the_password_entered_in_the_ui(self):
        self._login("OWNER")
        created = self.client.post("/api/admin/staff", json={
            "name": "New Staff",
            "email": "new@example.test",
            "password": "Temporary123",
            "role": "staff",
        })
        self.assertEqual(created.status_code, 201, created.get_data(as_text=True))
        record = self.tables["Staff"][0]
        self.assertTrue(check_password_hash(record["password"], "Temporary123"))
        self.assertEqual(self.client.get("/api/admin/staff").get_json()[0]["email"], "new@example.test")


if __name__ == "__main__":
    unittest.main()
