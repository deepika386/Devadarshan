"""Homepage sections, seva catalogue and booking, the payment window, crowd outlook and admin protection."""
import re
import unittest
from datetime import timedelta

from test_workflow import START, Base, appmod     # reuses the throw-away database and fake clock
import seva


class Homepage(Base):
    def test_new_sections_and_removed_sections(self):
        html = self.app.test_client().get("/").get_data(as_text=True)
        for text in ("Temple at a glance", "Darshan traditions", "1915", "S. Kariyappa Road", "6:30 AM – 1:00 PM",
                     "4:30 PM – 8:30 PM", "6:00 AM to 8:00 AM", "Upcoming festivals", "Crowd Outlook", "Expected peak hours",
                     "Recommended visit", "Slot capacity"):
            self.assertIn(text, html)
        for text in ("Darshan hours", "Where to find it", "Visiting tips", "History and significance", "How DevaDarshan works",
                     'id="sources"', "#sources", "itms.kar.nic.in", "wikipedia", ">Admin<", 'href="/admin'):
            self.assertNotIn(text, html)

    def test_catalogue_is_public_and_complete(self):
        html = self.app.test_client().get("/").get_data(as_text=True)
        self.assertEqual(len(seva.CATALOGUE["sevas"]), 36)
        self.assertEqual(html.count('class="seva-card"'), 36)
        self.assertEqual(html.count(">Book Seva</a>"), 21)
        for price in ("₹10,001", "₹8,500", "₹1,750", "₹15", "₹350"):
            self.assertIn(price, html)
        self.assertNotIn("Lalitha", html)

    def test_outlook_follows_selected_date_and_bookings(self):
        day = START.date() + timedelta(days=4)                  # a Tuesday
        c = self.register()
        anon = self.app.test_client()
        before = anon.get(f"/?date={day}").get_data(as_text=True)
        self.assertIn("60 left", before)
        self.book(c, self.slot_id(day, "10:00"), 6)
        after = anon.get(f"/?date={day}").get_data(as_text=True)
        self.assertIn("54 left", after)
        outlook = after.split('id="outlook"')[1]
        peak = re.search(r"Expected peak hours</span>\s*<strong>([^<]+)", outlook).group(1)
        quiet = re.search(r"Recommended visit</span>\s*<strong>([^<]+)", outlook).group(1)
        self.assertNotEqual(peak, quiet)
        self.assertEqual(anon.get("/?date=nonsense").status_code, 200)


class DarshanCheckout(Base):
    def start(self):
        c = self.register()
        r = self.book(c, self.slot_id(), 2)
        return c, r.headers["Location"]

    def test_window_opens_on_booking(self):
        c, url = self.start()
        html = c.get(url).get_data(as_text=True)
        for text in ('<dialog class="checkout"', "Sri Banashankari Amma Temple", "Time slot", "Devotees", "₹100",
                     "Payment method", "Pay Now", ">Cancel<"):
            self.assertIn(text, html)

    def test_failed_then_cancelled_never_confirms(self):
        c, url = self.start()
        self.post(c, url, {"action": "pay", "simulate_failure": "1"})
        row = self.booking_row(1)
        self.assertEqual((row["status"], row["pay"]), ("pending_payment", "pending"))
        self.post(c, url, {"action": "cancel"})
        row = self.booking_row(1)
        self.assertEqual((row["status"], row["pay"]), ("cancelled", "expired"))
        self.assertNotIn("<svg", c.get("/ticket/1").get_data(as_text=True).split('class="pass')[1].split("</article>")[0])
        j = self.api(self.staff(), "/admin/verify/lookup", appmod.QR_PREFIX + row["token"]).get_json()
        self.assertFalse(j["can_check_in"])
        self.post(c, url, {"action": "pay"})                     # a late click cannot revive it
        self.assertEqual(self.booking_row(1)["status"], "cancelled")

    def test_success_receipt_and_no_double_payment(self):
        c, url = self.start()
        self.post(c, url, {"action": "pay", "method": "card"})
        with self.db() as db:
            first = dict(db.execute("SELECT * FROM payments").fetchone())
        self.post(c, url, {"action": "pay"})
        self.post(c, url, {"action": "cancel"})                  # cancel on the window cannot undo a paid booking
        with self.db() as db:
            self.assertEqual(dict(db.execute("SELECT * FROM payments").fetchone()), first)
        self.assertEqual(self.booking_row(1)["status"], "confirmed")
        page = c.get("/ticket/1").get_data(as_text=True)
        for text in ("Booking confirmed", first["txn_ref"], "Debit / credit card"):
            self.assertIn(text, page)


class SevaBooking(Base):
    def form(self, **kw):
        d = {"devotee_name": "Asha Rao", "phone": "9876543210", "gotra": "", "seva_date": (START.date() + timedelta(days=3)).isoformat()}
        d.update(kw)
        return d

    def rows(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM seva_bookings ORDER BY id")]

    def used(self):
        with self.db() as db:
            return db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]

    def test_login_required_to_book_only(self):
        anon = self.app.test_client()
        r = anon.get("/seva/archane")
        self.assertEqual(r.status_code, 302)
        self.assertIn("/login?next=/seva/archane", r.headers["Location"])

    def test_counter_only_sevas_cannot_be_booked(self):
        c = self.register()
        self.assertEqual(c.get("/seva/chandi-homa").status_code, 404)
        self.assertEqual(c.get("/seva/nothing").status_code, 404)

    def test_pay_fail_cancel_and_receipt(self):
        c = self.register()
        page = c.get("/seva/durga-homa").get_data(as_text=True)
        self.assertIn("Durga Homa", page)
        self.assertIn("₹750", page)
        url = self.post(c, "/seva/durga-homa", self.form()).headers["Location"]
        self.assertIn('<dialog class="checkout"', c.get(url).get_data(as_text=True))
        self.post(c, url, {"action": "pay", "simulate_failure": "1"})
        self.assertEqual((self.rows()[0]["status"], self.rows()[0]["txn_ref"]), ("pending_payment", None))
        self.post(c, url, {"action": "cancel"})
        self.assertEqual(self.rows()[0]["status"], "cancelled")
        url = self.post(c, "/seva/durga-homa", self.form()).headers["Location"]
        self.post(c, url, {"action": "pay", "method": "upi", "amount_inr": "1"})     # price comes from the server
        row = self.rows()[1]
        self.assertEqual((row["status"], row["amount_inr"]), ("confirmed", 750))
        receipt = c.get("/seva/receipt/2").get_data(as_text=True)
        self.assertIn(row["txn_ref"], receipt)
        self.assertEqual(self.used(), 0)                          # no darshan booking or slot places used
        self.post(c, url, {"action": "pay"})
        self.assertEqual(self.rows()[1]["txn_ref"], row["txn_ref"])
        self.post(c, "/seva/durga-homa", self.form())             # resubmitting does not create a second booking
        self.assertEqual(len(self.rows()), 2)
        self.assertIn("Durga Homa", c.get("/dashboard").get_data(as_text=True))

    def test_validation_and_privacy(self):
        c = self.register()
        for bad in (self.form(phone="12"), self.form(seva_date="2020-01-01"), self.form(devotee_name="")):
            self.assertEqual(self.post(c, "/seva/archane", bad).status_code, 400)
        friday = (START.date() + timedelta(days=7)).isoformat()
        self.assertEqual(self.post(c, "/seva/suvarna-padmarchane", self.form(seva_date=friday)).status_code, 400)
        thursday = (START.date() + timedelta(days=6)).isoformat()
        self.assertEqual(self.post(c, "/seva/suvarna-padmarchane", self.form(seva_date=thursday)).status_code, 302)
        other = self.register("Ravi K", "ravi@example.com")
        for url in ("/seva/pay/1", "/seva/receipt/1"):
            self.assertEqual(other.get(url).status_code, 404)

    def test_unpaid_hold_expires(self):
        c = self.register()
        url = self.post(c, "/seva/archane", self.form()).headers["Location"]
        self.clock[0] = START + timedelta(minutes=11)
        self.post(c, url, {"action": "pay"})
        self.assertEqual(self.rows()[0]["status"], "expired")

    def test_admin_sees_seva_payments(self):
        c = self.register()
        url = self.post(c, "/seva/archane", self.form()).headers["Location"]
        self.post(c, url, {"action": "pay"})
        page = self.admin().get("/admin/payments").get_data(as_text=True)
        self.assertIn(self.rows()[0]["txn_ref"], page)


class AdminProtection(Base):
    def test_every_admin_route_needs_an_admin_or_staff_login(self):
        anon, devotee = self.app.test_client(), self.register()
        checked = 0
        for rule in self.app.url_map.iter_rules():
            if not rule.rule.startswith("/admin"):
                continue
            url = re.sub(r"<[^>]+>", "1", rule.rule)
            if "GET" in rule.methods:
                self.assertIn(anon.get(url).status_code, (302, 401), url)
                self.assertEqual(devotee.get(url).status_code, 403, url)
                checked += 1
            if "POST" in rule.methods:
                self.assertIn(self.post(anon, url).status_code, (302, 401, 403), url)
                self.assertEqual(self.post(devotee, url).status_code, 403, url)
                checked += 1
        self.assertGreater(checked, 15)

    def test_admin_login_and_logout(self):
        a = self.admin()
        self.assertEqual(a.get("/admin").status_code, 200)
        self.post(a, "/logout")
        self.assertEqual(a.get("/admin").status_code, 302)


if __name__ == "__main__":
    unittest.main()
