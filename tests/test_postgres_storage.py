import os
import unittest
from unittest.mock import patch

from app import create_app
from app.sheets_db import (
    append_record,
    delete_record,
    find_record_by,
    list_records,
    update_record,
    update_record_field,
)
from scripts.migrate_sheets_to_postgres import migrate


class PostgresStorageTests(unittest.TestCase):
    def setUp(self):
        self.environment = patch.dict(os.environ, {
            "SECRET_KEY": "test-secret-key",
            "DATABASE_URL": "sqlite:///:memory:",
            "SETUP_KEY": "test-setup-key-that-is-long-enough",
        })
        self.environment.start()
        self.app = create_app()
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()
        self.context = self.app.app_context()
        self.context.push()

    def tearDown(self):
        self.context.pop()
        self.environment.stop()

    def test_collection_record_lifecycle(self):
        record_id = append_record("Products", {
            "id": "p-1",
            "sku": "DRESS-1",
            "photo_urls": '["https://images.example/dress.jpg"]',
        })
        append_record("Staff", {"email": "owner@example.test"})

        product = list_records("Products")[0]
        self.assertEqual(product["_row_number"], record_id)
        self.assertEqual(product["photo_urls"], '["https://images.example/dress.jpg"]')
        self.assertEqual(len(list_records("Staff")), 1)

        update_record("Products", record_id, {"stock_qty": "4"})
        update_record_field("Products", record_id, "sku", "DRESS-2")
        self.assertEqual(list_records("Products")[0]["stock_qty"], "4")
        self.assertEqual(list_records("Products")[0]["sku"], "DRESS-2")
        self.assertEqual(find_record_by("Staff", "email", "OWNER@example.test")["email"], "owner@example.test")

        delete_record("Products", record_id)
        self.assertEqual(list_records("Products"), [])

    def test_sheets_import_is_idempotent(self):
        class FakeWorksheet:
            title = "Products"

            @staticmethod
            def get_all_values():
                return [
                    ["id", "sku", "photo_urls"],
                    ["product-1", "SKU-1", '["https://images.example/1.jpg"]'],
                    ["", "", ""],
                ]

        class FakeSpreadsheet:
            @staticmethod
            def worksheets():
                return [FakeWorksheet()]

        with patch("scripts.migrate_sheets_to_postgres._spreadsheet", return_value=FakeSpreadsheet()):
            first = migrate()
            second = migrate()

        self.assertEqual(first, {"imported": 1, "skipped": 0})
        self.assertEqual(second, {"imported": 0, "skipped": 1})
        imported = list_records("Products")[0]
        self.assertEqual(imported["id"], "product-1")
        self.assertEqual(imported["photo_urls"], '["https://images.example/1.jpg"]')

    def test_owner_can_be_created_once_with_setup_key(self):
        page = self.client.get("/setup-owner")
        self.assertEqual(page.status_code, 200)

        rejected = self.client.post("/setup-owner", json={
            "setup_key": "wrong-key",
            "name": "Shop Owner",
            "email": "owner@example.test",
            "password": "a-strong-password",
        })
        self.assertEqual(rejected.status_code, 403)

        created = self.client.post("/setup-owner", json={
            "setup_key": "test-setup-key-that-is-long-enough",
            "name": "Shop Owner",
            "email": "owner@example.test",
            "password": "a-strong-password",
        })
        self.assertEqual(created.status_code, 201, created.get_data(as_text=True))
        account = find_record_by("Staff", "email", "owner@example.test")
        self.assertEqual(account["role"], "OWNER")
        self.assertTrue(account["password"].startswith("scrypt:"))
        self.assertEqual(self.client.get("/setup-owner").status_code, 410)


if __name__ == "__main__":
    unittest.main()
