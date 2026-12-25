import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from services.checkout import checkout_total, receipt_line
from services.billing import invoice_for
from services.flags import send_weekly_digest
from services.reporting import nightly_export


class ShopTests(unittest.TestCase):
    def test_checkout(self):
        self.assertEqual(checkout_total({"total_cents": 1234}), 1234)
        self.assertEqual(receipt_line({"total_cents": 1234}), "Total: $12.34")

    def test_invoice(self):
        inv = invoice_for({"legacy_user_id": 7},
                          {"legacy_region_code": "MA", "total_cents": 500})
        self.assertEqual(inv["amount"], "$5.00")

    def test_digest(self):
        self.assertEqual(send_weekly_digest(["a@x"]), ["digest->a@x"])

    def test_export(self):
        rows = nightly_export([{"id": 1, "legacy_status_code": 3,
                                "legacy_region_code": "MA"}])
        self.assertEqual(rows[0]["status_code"], 3)


if __name__ == "__main__":
    unittest.main()
