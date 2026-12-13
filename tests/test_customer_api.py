import json
import os
import re
import unittest
from unittest.mock import patch

from app import create_app


class CustomerApiTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {
            "SECRET_KEY": "test-secret-key",
            "AT_USERNAME": "sandbox",
            "AT_API_KEY": "test-api-key",
            "AT_ENVIRONMENT": "sandbox",
        })
        self.environment.start()
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()
        self.records = {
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
                "age_range": "",
                "stock_qty": "5",
                "description": "A test dress",
                "photo_urls": json.dumps(["https://example.test/dress.jpg"]),
                "is_active": "TRUE",
                "_row_number": 2,
            }],
            "Customers": [],
            "Addresses": [],
            "Orders": [],
            "Payments": [],
            "OtpChallenges": [],
        }

        def append_record(sheet_name, record, required_headers=None):
            stored = dict(record)
            stored["_row_number"] = len(self.records.setdefault(sheet_name, [])) + 2
            self.records[sheet_name].append(stored)
            return stored["_row_number"]

        def update_record(sheet_name, row_number, values):
            row = self.records[sheet_name][int(row_number) - 2]
            row.update(values)

        self.patches = [
            patch("app.products.routes.list_records", side_effect=lambda name: self.records.get(name, [])),
            patch("app.customer_routes._records", side_effect=lambda name, headers: self.records.setdefault(name, [])),
            patch("app.customer_routes.append_record", side_effect=append_record),
            patch("app.customer_routes.update_record", side_effect=update_record),
            patch("app.auth.routes.ensure_headers"),
            patch("app.auth.routes.list_records", side_effect=lambda name: self.records.setdefault(name, [])),
            patch("app.auth.routes.append_record", side_effect=append_record),
            patch("app.auth.routes.update_record", side_effect=update_record),
            patch("app.auth.routes.update_record_field", side_effect=lambda name, row, field, value: update_record(name, row, {field: value})),
            patch("app.auth.routes.requests.post", return_value=self._sms_response()),
        ]
        self.mocks = [item.start() for item in self.patches]
        self.sms_post = self.mocks[-1]

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        self.environment.stop()

    def _create_customer_session(self):
        requested = self.client.post("/api/auth/otp/request", json={"phone": "0700000000"})
        self.assertEqual(requested.status_code, 200, requested.get_data(as_text=True))
        self.assertNotIn("debug_otp", requested.get_json())
        sms = self.sms_post.call_args
        self.assertEqual(sms.args[0], "https://api.sandbox.africastalking.com/version1/messaging")
        self.assertEqual(sms.kwargs["data"]["to"], "+256700000000")
        with self.client.session_transaction() as browser_session:
            self.assertNotIn("customer_otp", browser_session)
        code = re.search(r"code is (\d{6})", sms.kwargs["data"]["message"]).group(1)
        verified = self.client.post("/api/auth/otp/verify", json={
            "phone": "0700000000",
            "code": code,
            "name": "Test Customer",
        })
        self.assertEqual(verified.status_code, 200, verified.get_data(as_text=True))

    @staticmethod
    def _sms_response():
        class SmsResponse:
            def raise_for_status(self):
                pass

            @staticmethod
            def json():
                return {"SMSMessageData": {"Recipients": [{"status": "Success", "statusCode": 101}]}}

        return SmsResponse()

    def test_customer_catalog_and_checkout_flow(self):
        catalog = self.client.get("/api/products").get_json()
        self.assertEqual(catalog[0]["variants"][0]["id"], "dress-1")
        self.assertEqual(catalog[0]["rating"], {"average": 0, "count": 0})

        added = self.client.post("/api/cart/add", json={"variant_id": "dress-1", "quantity": 2})
        self.assertEqual(added.status_code, 200, added.get_data(as_text=True))
        self._create_customer_session()
        self.assertEqual(self.client.get("/api/cart").get_json()["items"][0]["quantity"], 2)

        password = self.client.post("/api/auth/set-password", json={"password": "Payment123"})
        self.assertEqual(password.status_code, 200, password.get_data(as_text=True))
        address = self.client.post("/api/orders/addresses", json={
            "details": "Kampala",
            "country": "Uganda",
        })
        self.assertEqual(address.status_code, 201, address.get_data(as_text=True))
        order = self.client.post("/api/orders/checkout", json={"address_id": address.get_json()["id"]})
        self.assertEqual(order.status_code, 201, order.get_data(as_text=True))
        self.assertEqual(order.get_json()["total"], 65000)

        history = self.client.get("/api/orders/mine").get_json()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["id"], order.get_json()["order_id"])
        self.assertEqual(self.client.get(f"/api/orders/{history[0]['id']}").status_code, 200)

        payment = self.client.post(
            f"/api/payments/{history[0]['id']}/cash-on-delivery",
            json={"password": "Payment123"},
        )
        self.assertEqual(payment.status_code, 201, payment.get_data(as_text=True))
        self.assertEqual(payment.get_json()["receipt"]["status"], "pending")
        self.assertEqual(self.records["Products"][0]["stock_qty"], 3)

    def test_customer_cannot_read_another_customers_order(self):
        self._create_customer_session()
        order = {
            "id": "other-order",
            "customer_id": "another-customer",
            "status": "pending_payment",
            "items_json": "[]",
            "shipment_updates_json": "[]",
            "total": "1000",
        }
        self.records["Orders"].append(order)
        response = self.client.get("/api/orders/other-order")
        self.assertEqual(response.status_code, 404)

    def test_mobile_money_requires_explicit_demo_mode(self):
        self._create_customer_session()
        self.client.post("/api/auth/set-password", json={"password": "Payment123"})
        self.client.post("/api/cart/add", json={"variant_id": "dress-1", "quantity": 1})
        order = self.client.post("/api/orders/checkout", json={}).get_json()
        response = self.client.post(
            f"/api/payments/{order['order_id']}/initiate",
            json={"method": "mtn_momo", "phone": "0700000000", "password": "Payment123"},
        )
        self.assertEqual(response.status_code, 501)

    def test_mobile_money_demo_payment_completes_order_and_deducts_stock(self):
        self._create_customer_session()
        self.client.post("/api/auth/set-password", json={"password": "Payment123"})
        self.client.post("/api/cart/add", json={"variant_id": "dress-1", "quantity": 1})
        order = self.client.post("/api/orders/checkout", json={}).get_json()
        with patch.dict(os.environ, {"PAYMENT_MOCK_MODE": "true"}):
            response = self.client.post(
                f"/api/payments/{order['order_id']}/initiate",
                json={"method": "mtn_momo", "phone": "0700000000", "password": "Payment123"},
            )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(self.records["Orders"][0]["status"], "paid")
        self.assertEqual(self.records["Products"][0]["stock_qty"], 4)
        self.assertEqual(response.get_json()["receipt"]["status"], "success")

    def test_customer_otp_fails_closed_without_sms_credentials(self):
        with patch.dict(os.environ, {"AT_API_KEY": ""}):
            response = self.client.post("/api/auth/otp/request", json={"phone": "0700000000"})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("debug_otp", response.get_json())
        self.assertIn("AT_USERNAME, AT_API_KEY, and AT_ENVIRONMENT", response.get_json()["error"])

    def test_customer_otp_requests_are_throttled_per_phone(self):
        first = self.client.post("/api/auth/otp/request", json={"phone": "0700000000"})
        second = self.client.post("/api/auth/otp/request", json={"phone": "+256700000000"})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 429)
        self.assertEqual(self.sms_post.call_count, 1)


if __name__ == "__main__":
    unittest.main()
