import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_admin_bookings import B, TODAY  # noqa: E402
import admin_money                        # noqa: E402


class Money(B):
    def test_only_verified_payments_count(self):
        _c, _t, bid = self.group()
        with self.db() as db:
            amount = db.execute("SELECT amount_inr FROM payments WHERE booking_id=?", (bid,)).fetchone()[0]
            db.execute("UPDATE payments SET paid_at=? WHERE booking_id=?", (TODAY + " 09:00:00", bid))
            total = lambda: admin_money.collections(db, TODAY)[3][1]
            self.assertEqual(total(), {"real": 0, "demo": amount})
            db.execute("UPDATE payments SET is_demo=0")
            self.assertEqual(total(), {"real": amount, "demo": 0})
            db.execute("UPDATE payments SET status='refunded_demo'")
            self.assertEqual(total(), {"real": 0, "demo": 0})

    def test_access_and_csv_safety(self):
        c, _t, _bid = self.group()
        self.assertEqual(c.get("/admin/payments").status_code, 403)
        self.assertEqual(self.app.test_client().get("/admin/payments").status_code, 302)
        a = self.admin()
        for url in ("/admin", "/admin/payments", "/admin/payments?status=success&format=csv"):
            self.assertEqual(a.get(url).status_code, 200, url)
        self.assertEqual(admin_money.csv_cell("=1+1"), "'=1+1")


if __name__ == "__main__":
    unittest.main()
