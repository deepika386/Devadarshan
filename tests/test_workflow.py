"""End-to-end tests for DevaDarshan.
Run from the project folder:   python -m unittest discover -s tests -v
Uses a throw-away database and a fake clock, so it never touches instance/devadarshan.db."""
import os
import re
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta

os.environ["DEVADARSHAN_SKIP_APP"] = "1"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as appmod          # noqa: E402
import crowd                  # noqa: E402
from db import connect        # noqa: E402

try:
    import cv2
    import numpy as np
except ImportError:           # QR decode check is skipped when OpenCV is not installed
    cv2 = None

CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
START = datetime(2026, 11, 13, 9, 0)    # a Friday morning, IST


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = [START]
        self.app = appmod.create_app({
            "TESTING": True, "DATABASE": os.path.join(self.tmp.name, "t.db"),
            "SECRET_KEY": "test", "NOW_FUNC": lambda: self.clock[0],
        })
        appmod._failed_logins.clear()

    def tearDown(self):
        self.tmp.cleanup()

    # --- helpers
    def db(self):
        return connect(self.app.config["DATABASE"])

    def token(self, c):
        page = c.get("/login", follow_redirects=True).get_data(as_text=True)
        return CSRF_RE.search(page).group(1)

    def post(self, c, url, data=None, **kw):
        data = dict(data or {})
        data["csrf_token"] = self.token(c)
        return c.post(url, data=data, **kw)

    def register(self, name="Asha Rao", email="asha@example.com", pw="Darshan123"):
        c = self.app.test_client()
        r = self.post(c, "/register", {"name": name, "email": email, "phone": "9876543210",
                                       "password": pw, "confirm": pw})
        self.assertEqual(r.status_code, 302, r.get_data(as_text=True)[:400])
        return c

    def login(self, email, pw):
        c = self.app.test_client()
        r = self.post(c, "/login", {"email": email, "password": pw})
        self.assertEqual(r.status_code, 302)
        return c

    def staff(self):
        return self.login("staff@devadarshan.local", "Staff@12345")

    def admin(self):
        return self.login("admin@devadarshan.local", "Admin@12345")

    def slot_id(self, day=None, start="10:00"):
        day = (day or START.date()).isoformat()
        c = self.app.test_client()
        c.get("/")   # creates the slot rows for the booking window
        with self.db() as db:
            return db.execute("SELECT id FROM slots WHERE slot_date=? AND start_time=?", (day, start)).fetchone()["id"]

    def book(self, c, slot_id, visitors=2, follow=False):
        return self.post(c, "/book", {"slot_id": slot_id, "visitors": visitors, "date": START.date().isoformat()},
                         follow_redirects=follow)

    def api(self, c, url, token):
        return c.post(url, json={"token": token}, headers={"X-CSRF-Token": self.token(c)})

    def booking_row(self, bid):
        with self.db() as db:
            return db.execute("""SELECT b.*, p.status AS pay, p.txn_ref FROM bookings b
                                 JOIN payments p ON p.booking_id=b.id WHERE b.id=?""", (bid,)).fetchone()


class FullWorkflow(Base):
    def test_register_book_pay_qr_verify_checkin(self):
        # 1. registration + login happen in register(); user is auto logged in
        devotee = self.register()
        with self.db() as db:
            u = db.execute("SELECT * FROM users WHERE email='asha@example.com'").fetchone()
            self.assertEqual(u["role"], "devotee")
            self.assertNotIn("Darshan123", u["password_hash"])

        # 2. booking creates a pending booking + pending demo payment
        sid = self.slot_id()
        r = self.book(devotee, sid, 2)
        self.assertEqual(r.status_code, 302)
        self.assertIn("/pay/1", r.headers["Location"])
        row = self.booking_row(1)
        self.assertEqual((row["status"], row["pay"], row["visitors"]), ("pending_payment", "pending", 2))
        with self.db() as db:
            self.assertEqual(db.execute("SELECT amount_inr FROM payments").fetchone()[0], 2 * appmod.DEMO_AMOUNT_PER_VISITOR)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checkins").fetchone()[0], 0)
        token = row["token"]

        # unpaid ticket must not verify
        staff = self.staff()
        j = self.api(staff, "/admin/verify/lookup", appmod.QR_PREFIX + token).get_json()
        self.assertEqual(j["code"], "UNPAID")
        self.assertFalse(j["can_check_in"])
        # ... and the QR ticket page is not shown before payment
        self.assertEqual(devotee.get("/ticket/1").status_code, 302)

        # 3. pay page is clearly labelled as a demo, then simulated payment succeeds
        page = devotee.get("/pay/1").get_data(as_text=True)
        self.assertIn("DEMONSTRATION PAYMENT", page)
        self.assertIn("NOT AN OFFICIAL TEMPLE FEE", page)
        self.assertIn("Pay Now", page)
        self.assertNotRegex(page.lower(), r'name="(card|cvv|upi)')
        r = self.post(devotee, "/pay/1")
        self.assertEqual(r.status_code, 302)
        row = self.booking_row(1)
        self.assertEqual((row["status"], row["pay"]), ("confirmed", "success"))
        self.assertTrue(row["txn_ref"].startswith("DEMO-"))

        # 4. QR ticket is generated and really encodes the booking token
        html = devotee.get("/ticket/1").get_data(as_text=True)
        self.assertIn("<svg", html)
        self.assertIn(token, html)
        if cv2 is not None:
            svg = re.search(r'<div class="qr-box">(<svg.*?</svg>)</div>', html, re.S).group(1)
            self.assertEqual(self.decode_svg_qr(svg), appmod.QR_PREFIX + token)

        # 5. staff verify -> VALID -> check in -> duplicate refused
        j = self.api(staff, "/admin/verify/lookup", appmod.QR_PREFIX + token).get_json()
        self.assertEqual(j["code"], "VALID")
        self.assertTrue(j["can_check_in"])
        self.assertEqual(j["booking"]["visitors"], 2)
        r = self.api(staff, "/admin/verify/checkin", token)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["code"], "CHECKED_IN")
        r = self.api(staff, "/admin/verify/checkin", token)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.get_json()["code"], "ALREADY_USED")
        self.assertEqual(self.api(staff, "/admin/verify/lookup", token).get_json()["code"], "ALREADY_USED")
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checkins").fetchone()[0], 1)

        # used ticket can no longer be cancelled
        self.post(devotee, "/booking/1/cancel")
        self.assertEqual(self.booking_row(1)["status"], "confirmed")

        # 6. admin dashboard shows the real data
        adm = self.admin()
        page = adm.get("/admin").get_data(as_text=True)
        self.assertIn("Asha Rao", page)
        self.assertIn(row["txn_ref"], page)
        self.assertIn("Entrance Staff", page)          # who checked the visitor in
        self.assertIn("Demo paid", page)

    @staticmethod
    def decode_svg_qr(svg):
        d = re.search(r'<path d="([^"]+)" fill', svg).group(1)
        vb = int(re.search(r'viewBox="0 0 (\d+) ', svg).group(1))
        scale = 8
        img = np.full((vb * scale, vb * scale), 255, np.uint8)
        for x, y, w in re.findall(r"M(\d+) (\d+)h(\d+)v1h-\d+z", d):
            x, y, w = int(x), int(y), int(w)
            img[y * scale:(y + 1) * scale, x * scale:(x + w) * scale] = 0
        val, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
        return val


class Rules(Base):
    def test_capacity_cannot_be_exceeded_and_cancel_frees_places(self):
        sid = self.slot_id()
        with self.db() as db:
            db.execute("UPDATE slots SET capacity=3 WHERE id=?", (sid,))
        a = self.register("A One", "a@example.com")
        b = self.register("B Two", "b@example.com")
        self.book(a, sid, 2)
        self.post(a, "/pay/1")
        r = self.book(b, sid, 2)                       # 2 + 2 > 3 -> refused
        self.assertEqual(r.status_code, 302)
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0], 1)
        self.assertIn("Only 1 place", b.get("/book", follow_redirects=True).get_data(as_text=True))
        self.book(b, sid, 1)                           # exactly fills the slot
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0], 2)
        c = self.register("C Three", "c@example.com")
        self.book(c, sid, 1)                           # slot is full
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0], 2)

        # cancelling A (paid) frees two places and marks the demo payment refunded
        self.post(a, "/booking/1/cancel")
        row = self.booking_row(1)
        self.assertEqual((row["status"], row["pay"]), ("cancelled", "refunded_demo"))
        self.book(c, sid, 2)
        with self.db() as db:
            live = db.execute("SELECT visitors FROM bookings WHERE status!='cancelled' ORDER BY id").fetchall()
            self.assertEqual([r[0] for r in live], [1, 2])   # B's 1 visitor + C's 2 visitors = full slot again
        # cancelled ticket verifies as CANCELLED
        self.assertEqual(self.api(self.staff(), "/admin/verify/lookup", row["token"]).get_json()["code"], "CANCELLED")

    def test_unpaid_hold_expires_and_cannot_be_paid(self):
        sid = self.slot_id()
        u = self.register()
        self.book(u, sid, 2)
        self.clock[0] = START + timedelta(minutes=appmod.HOLD_MINUTES + 1)
        self.post(u, "/pay/1")
        row = self.booking_row(1)
        self.assertEqual((row["status"], row["pay"]), ("expired", "expired"))
        self.assertEqual(self.api(self.staff(), "/admin/verify/lookup", row["token"]).get_json()["code"], "UNPAID")

    def test_validation(self):
        sid = self.slot_id()
        u = self.register()
        for bad in (0, 7, "x"):
            self.book(u, sid, bad)
        past = self.slot_id(start="06:30")             # slot ended before 09:00 on the fake clock
        self.book(u, past, 1)
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0], 0)
        self.book(u, sid, 1)
        self.book(u, sid, 1)                           # duplicate in the same slot
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0], 1)
        # registration rules
        c = self.app.test_client()
        r = self.post(c, "/register", {"name": "X", "email": "bad", "password": "short", "confirm": "no"})
        self.assertEqual(r.status_code, 400)
        r = self.post(c, "/register", {"name": "Asha Rao", "email": "ASHA@example.com", "password": "Darshan123", "confirm": "Darshan123"})
        self.assertEqual(r.status_code, 400)           # duplicate email (case-insensitive)

    def test_ticket_for_another_day_is_valid_but_cannot_check_in(self):
        tomorrow = self.slot_id(day=START.date() + timedelta(days=1), start="10:00")
        u = self.register()
        self.post(u, "/book", {"slot_id": tomorrow, "visitors": 1, "date": ""})
        self.post(u, "/pay/1")
        token = self.booking_row(1)["token"]
        s = self.staff()
        self.assertEqual(self.api(s, "/admin/verify/lookup", token).get_json()["code"], "WRONG_DATE")
        r = self.api(s, "/admin/verify/checkin", token)
        self.assertEqual(r.status_code, 409)
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checkins").fetchone()[0], 0)

    def test_garbage_codes_are_invalid(self):
        s = self.staff()
        for t in ("", "nonsense", "DEVADARSHAN:" + "A" * 24, "' OR 1=1 --"):
            self.assertEqual(self.api(s, "/admin/verify/lookup", t).get_json()["code"], "INVALID")
        self.assertEqual(self.api(s, "/admin/verify/checkin", "A" * 24).status_code, 409)


class Security(Base):
    def test_access_control(self):
        sid = self.slot_id()
        u = self.register()
        self.book(u, sid, 1)
        self.post(u, "/pay/1")
        # devotee is blocked from staff pages and APIs
        self.assertEqual(u.get("/admin").status_code, 403)
        self.assertEqual(u.get("/admin/verify").status_code, 403)
        self.assertEqual(self.api(u, "/admin/verify/lookup", "A" * 24).status_code, 403)
        # anonymous users are sent to log in
        anon = self.app.test_client()
        for url in ("/admin", "/admin/verify", "/dashboard", "/book", "/ticket/1", "/pay/1"):
            r = anon.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertIn("/login", r.headers["Location"])
        r = anon.post("/admin/verify/lookup", json={"token": "x"})
        self.assertIn(r.status_code, (400, 401))
        # staff can verify but not open the admin dashboard
        s = self.staff()
        self.assertEqual(s.get("/admin/verify").status_code, 200)
        self.assertEqual(s.get("/admin").status_code, 403)
        self.assertEqual(self.admin().get("/admin").status_code, 200)
        # one devotee cannot open or cancel another's booking
        other = self.register("Other", "other@example.com")
        self.assertEqual(other.get("/ticket/1").status_code, 404)
        self.post(other, "/booking/1/cancel")
        self.assertEqual(self.booking_row(1)["status"], "confirmed")

    def test_csrf_and_login(self):
        c = self.app.test_client()
        self.assertEqual(c.post("/login", data={"email": "a", "password": "b"}).status_code, 400)
        r = self.post(c, "/login", {"email": "nobody@example.com", "password": "wrong"})
        self.assertEqual(r.status_code, 401)
        # open-redirect attempt is ignored
        self.register("Real", "real@example.com")
        c2 = self.app.test_client()
        r = self.post(c2, "/login?next=//evil.example", {"email": "real@example.com", "password": "Darshan123"})
        self.assertEqual(r.status_code, 302)
        self.assertNotIn("evil.example", r.headers["Location"])

    def test_names_are_escaped(self):
        u = self.register('<script>alert(1)</script>', "xss@example.com")
        page = u.get("/dashboard").get_data(as_text=True)
        self.assertNotIn("<script>alert(1)</script>", page)


class Crowd(Base):
    def test_rules(self):
        mon, tue = date(2026, 11, 9), date(2026, 11, 10)
        self.assertEqual(crowd.estimate(mon, 2, 0, 0, 60)["category"], "Low")
        self.assertEqual(crowd.estimate(tue, 3, 0, 0, 60)["category"], "Moderate")
        fest = crowd.festival_on(date(2027, 1, 22))
        self.assertIsNotNone(fest)
        self.assertEqual(crowd.estimate(date(2027, 1, 22), 3, 0, 0, 60, fest)["category"], "High")
        self.assertEqual(crowd.estimate(mon, 1, 55, 0, 60)["category"], "Moderate")   # bookings push it up
        self.assertEqual(crowd.estimate(mon, 1, 0, 55, 60)["category"], "Moderate")   # check-ins count too
        self.assertIsNone(crowd.festival_on(date(2026, 12, 1)))

    def test_pages_and_recommendations(self):
        c = self.app.test_client()
        page = c.get("/forecast").get_data(as_text=True)
        self.assertIn("not live attendance", page)
        self.assertEqual(c.get("/").status_code, 200)
        self.assertEqual(c.get("/forecast?date=garbage").status_code, 200)
        j = c.get("/api/forecast").get_json()
        self.assertTrue(j["is_estimate"])
        self.assertEqual(len(j["slots"]), len(crowd.SLOT_TEMPLATES))
        # full slots are never recommended
        sid = self.slot_id()
        with self.db() as db:
            db.execute("UPDATE slots SET capacity=1 WHERE id=?", (sid,))
        u = self.register()
        self.book(u, sid, 1)
        with self.app.test_request_context("/"):
            from flask import g
            g.now = START
            rows = appmod.load_rows(appmod.get_db(), START.date(), 1, START)[START.date()]
            picks = crowd.recommend(rows, START)
        self.assertNotIn(sid, [p["id"] for p in picks])
        self.assertTrue(all(not p["ended"] for p in picks))


if __name__ == "__main__":
    unittest.main()
