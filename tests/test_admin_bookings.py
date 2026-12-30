"""Tests for the admin 'Today at a glance' overview, booking management (search, filter, details, QR, history, cancellation)
and the homepage paragraph removal. Run from the project folder:   python -m unittest discover -s tests -v"""
import os
import sys
import unittest
from datetime import timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_workflow as tw       # noqa: E402
from test_checkpoints import CP  # noqa: E402
from test_demo import DemoBase, NO_PROVIDER  # noqa: E402
import admin_overview            # noqa: E402

E, X = "entrance", "departed"
TODAY = tw.START.date().isoformat()


class B(CP):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, NO_PROVIDER)
        p.start()
        self.addCleanup(p.stop)

    def rows(self, sql, *a):
        with self.db() as db:
            return [dict(r) for r in db.execute(sql, a).fetchall()]

    def used(self, sid):
        return self.rows("SELECT COALESCE(SUM(visitors),0) n FROM bookings WHERE slot_id=? AND status IN ('confirmed','pending_payment')", sid)[0]["n"]

    def cancel(self, ad, bid, reason="Slot closed for a ritual"):
        return self.post(ad, f"/admin/bookings/{bid}/cancel", {"reason": reason}, follow_redirects=True)


class Homepage(B):
    def test_paragraph_removed_from_template_not_hidden(self):
        html = self.app.test_client().get("/").get_data(as_text=True)
        self.assertNotIn("Book a darshan slot and see how busy", html)
        self.assertNotIn('class="lead"', html)
        self.assertIn("Book a darshan slot", html)            # button stays
        self.assertIn("See the crowd forecast", html)
        with open(os.path.join(os.path.dirname(__file__), "..", "templates", "home.html")) as f:
            self.assertNotIn("see how busy the temple is likely", f.read())


class Access(B):
    def test_permissions(self):
        c, _t, bid = self.group()
        anon = self.app.test_client()
        for url in ("/admin/bookings", f"/admin/bookings/{bid}"):
            self.assertIn(anon.get(url).status_code, (302, 401))
            self.assertEqual(c.get(url).status_code, 403)                 # devotee
            self.assertEqual(self.staff().get(url).status_code, 403)      # staff are not administrators
            self.assertEqual(self.admin().get(url).status_code, 200)
        self.assertEqual(self.staff().post(f"/admin/bookings/{bid}/cancel", data={"reason": "xxx"}).status_code, 400)  # no CSRF
        r = self.post(self.staff(), f"/admin/bookings/{bid}/cancel", {"reason": "not allowed"})
        self.assertEqual(r.status_code, 403)
        r = self.post(c, f"/admin/bookings/{bid}/cancel", {"reason": "not allowed"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.booking_row(bid)["status"], "confirmed")
        self.assertEqual(self.admin().get("/admin/bookings/99999").status_code, 404)

    def test_cancel_needs_csrf(self):
        _c, _t, bid = self.group()
        ad = self.admin()
        self.assertEqual(ad.post(f"/admin/bookings/{bid}/cancel", data={"reason": "no token here"}).status_code, 400)
        self.assertEqual(self.booking_row(bid)["status"], "confirmed")


class Listing(B):
    def test_search_filter_pagination(self):
        _c1, _t1, b1 = self.group(visitors=2, start="10:00")
        _c2, _t2, b2 = self.group(visitors=3, start="12:00")
        ad = self.admin()
        html = ad.get("/admin/bookings").get_data(as_text=True)
        self.assertIn(f"#{b1}", html); self.assertIn(f"#{b2}", html)
        # by id
        one = ad.get(f"/admin/bookings?q={b2}").get_data(as_text=True)
        self.assertIn(f"/admin/bookings/{b2}", one); self.assertNotIn(f"/admin/bookings/{b1}\"", one)
        # by name
        name = self.rows("SELECT u.name FROM bookings b JOIN users u ON u.id=b.user_id WHERE b.id=?", b1)[0]["name"]
        self.assertIn(f"/admin/bookings/{b1}\"", ad.get(f"/admin/bookings?q={name}").get_data(as_text=True))
        # by transaction id
        txn = self.booking_row(b1)["txn_ref"]
        t = ad.get(f"/admin/bookings?q={txn}").get_data(as_text=True)
        self.assertIn(f"/admin/bookings/{b1}\"", t); self.assertNotIn(f"/admin/bookings/{b2}\"", t)
        # by date (and a day with none)
        self.assertIn(f"/admin/bookings/{b1}\"", ad.get(f"/admin/bookings?date={TODAY}").get_data(as_text=True))
        self.assertIn("No bookings match", ad.get("/admin/bookings?date=2031-01-01").get_data(as_text=True))
        self.assertEqual(ad.get("/admin/bookings?date=garbage&status=bogus&page=x").status_code, 200)
        # status
        self.cancel(ad, b2)
        canc = ad.get("/admin/bookings?status=cancelled").get_data(as_text=True)
        self.assertIn(f"/admin/bookings/{b2}\"", canc); self.assertNotIn(f"/admin/bookings/{b1}\"", canc)
        conf = ad.get("/admin/bookings?status=confirmed").get_data(as_text=True)
        self.assertIn(f"/admin/bookings/{b1}\"", conf); self.assertNotIn(f"/admin/bookings/{b2}\"", conf)

    def test_pending_and_completed(self):
        c = self.register("Pending Person", "pp@example.com")
        self.post(c, "/book", {"slot_id": self.slot_id(start="12:00"), "visitors": 2, "date": TODAY})
        pend = self.rows("SELECT id FROM bookings WHERE status='pending_payment'")[0]["id"]
        _c, tok, done = self.group(anna=False, start="10:00")
        st = self.staff()
        ad = self.admin()
        self.assertIn(f"/admin/bookings/{pend}\"", ad.get("/admin/bookings?status=pending").get_data(as_text=True))
        self.scan(st, tok, E)
        self.clock[0] += timedelta(minutes=30)
        self.scan(st, tok, X)
        # the unpaid hold has now lapsed, so it is listed as expired and no longer pending
        self.assertNotIn(f"/admin/bookings/{pend}\"", ad.get("/admin/bookings?status=pending").get_data(as_text=True))
        self.assertIn(f"/admin/bookings/{pend}\"", ad.get("/admin/bookings?status=expired").get_data(as_text=True))
        comp = ad.get("/admin/bookings?status=completed").get_data(as_text=True)
        self.assertIn(f"/admin/bookings/{done}\"", comp); self.assertNotIn(f"/admin/bookings/{pend}\"", comp)

    def test_pagination(self):
        self.group()
        with self.db() as db:
            b = db.execute("SELECT * FROM bookings LIMIT 1").fetchone()
            for i in range(30):
                db.execute("""INSERT INTO bookings (user_id, slot_id, visitors, status, token, created_at) VALUES (?,?,?,?,?,?)""",
                           (b["user_id"], b["slot_id"], 1, "cancelled", f"tok{i}", "2026-11-13 08:00:00"))
            db.commit()
        ad = self.admin()
        p1 = ad.get("/admin/bookings").get_data(as_text=True)
        self.assertIn("Page 1 of 2", p1); self.assertIn("Next", p1)
        self.assertEqual(p1.count('/admin/bookings/') >= 25, True)
        self.assertIn("Page 2 of 2", ad.get("/admin/bookings?page=2").get_data(as_text=True))
        self.assertIn("Page 2 of 2", ad.get("/admin/bookings?page=99").get_data(as_text=True))


class Detail(B):
    def test_detail_shows_everything(self):
        c, tok, bid = self.group(visitors=3, anna=True)
        html = self.admin().get(f"/admin/bookings/{bid}").get_data(as_text=True)
        row = self.booking_row(bid)
        for needle in (f"Booking #{bid}", "Devotee ", "3 devotees", "Annaprasadam selected", row["txn_ref"], "DEVADARSHAN:" + tok, "<svg", "Booking started", "Booking confirmed", "Cancel this booking"):
            self.assertIn(needle, html)

    def test_history_after_checkin_and_cancel_blocked(self):
        _c, tok, bid = self.group(anna=False)
        st = self.staff()
        self.scan(st, tok, E)
        ad = self.admin()
        html = ad.get(f"/admin/bookings/{bid}").get_data(as_text=True)
        self.assertIn("Checked in at the Main Entrance", html)
        self.assertIn("already been checked in", html)
        self.assertNotIn('name="reason"', html)
        r = self.cancel(ad, bid)
        self.assertIn("already been checked in", r.get_data(as_text=True))
        self.assertEqual(self.booking_row(bid)["status"], "confirmed")


class Cancel(B):
    def test_cancel_updates_everything(self):
        c, _tok, bid = self.group(visitors=4, anna=False, start="12:00")
        sid = self.booking_row(bid)["slot_id"]
        before = self.used(sid)
        self.assertEqual(before, 4)
        ad = self.admin()
        r = self.cancel(ad, bid, "Priest unavailable for this slot")
        self.assertIn("cancelled", r.get_data(as_text=True))
        row = self.booking_row(bid)
        self.assertEqual(row["status"], "cancelled"); self.assertIsNotNone(row["cancelled_at"]); self.assertEqual(row["pay"], "refunded_demo")
        self.assertEqual(self.used(sid), 0)                                   # occupancy freed
        ev = self.rows("SELECT * FROM booking_events WHERE booking_id=?", bid)
        self.assertEqual(len(ev), 1); self.assertEqual(ev[0]["event"], "Cancelled by administrator"); self.assertEqual(ev[0]["note"], "Priest unavailable for this slot")
        self.assertEqual(ev[0]["by_user"], 1)
        n = self.rows("SELECT * FROM notifications WHERE booking_id=? AND kind='released'", bid)
        self.assertEqual(len(n), 1); self.assertIn("Priest unavailable", n[0]["body"])
        page = ad.get(f"/admin/bookings/{bid}").get_data(as_text=True)
        self.assertIn("Cancelled by administrator", page); self.assertIn("Priest unavailable", page); self.assertNotIn('name="reason"', page)
        # devotee sees the ticket as cancelled and cannot cancel again
        self.assertIn("cancelled", c.get(f"/ticket/{bid}").get_data(as_text=True).lower())
        self.assertIn("closed", self.cancel(ad, bid).get_data(as_text=True))
        self.assertEqual(len(self.rows("SELECT * FROM booking_events WHERE booking_id=?", bid)), 1)

    def test_reason_required(self):
        _c, _t, bid = self.group()
        ad = self.admin()
        for bad in ("", "  ", "ab", "x" * 201):
            self.assertIn("reason", self.cancel(ad, bid, bad).get_data(as_text=True).lower())
        self.assertEqual(self.booking_row(bid)["status"], "confirmed")

    def test_ended_slot_cannot_be_cancelled(self):
        _c, _t, bid = self.group(anna=False, start="10:00")
        self.clock[0] = tw.START.replace(hour=13)
        r = self.cancel(self.admin(), bid)
        self.assertIn("already ended", r.get_data(as_text=True))
        self.assertEqual(self.booking_row(bid)["status"], "confirmed")

    def test_freed_places_can_be_booked_again(self):
        _c, _t, bid = self.group(visitors=4, anna=False, start="12:00")
        sid = self.booking_row(bid)["slot_id"]
        with self.db() as db:
            db.execute("UPDATE slots SET capacity=4 WHERE id=?", (sid,)); db.commit()
        other = self.register("Other Devotee", "other@example.com")
        self.post(other, "/book", {"slot_id": sid, "visitors": 2, "date": TODAY})
        self.assertEqual(self.used(sid), 4)                                   # still only the first booking
        self.assertEqual(len(self.rows("SELECT id FROM bookings WHERE user_id!=(SELECT user_id FROM bookings WHERE id=?)", bid)), 0)
        self.cancel(self.admin(), bid)
        self.post(other, "/book", {"slot_id": sid, "visitors": 2, "date": TODAY})
        self.assertEqual(self.used(sid), 2)

    def test_pending_booking_cancel_expires_payment(self):
        c = self.register("Pending Two", "pp2@example.com")
        self.post(c, "/book", {"slot_id": self.slot_id(start="12:00"), "visitors": 2, "date": TODAY})
        bid = self.rows("SELECT id FROM bookings WHERE status='pending_payment'")[0]["id"]
        self.cancel(self.admin(), bid)
        self.assertEqual(self.booking_row(bid)["status"], "cancelled"); self.assertEqual(self.booking_row(bid)["pay"], "expired")


class Glance(DemoBase):
    def one_db(self, sql, *a):
        return self.one(sql, *a)

    def glance(self):
        with self.db() as db:
            return admin_overview.build(db, self.clock[0], 420)["glance"]

    def test_numbers_match_records_and_split_demo(self):
        g = self.glance()
        t = TODAY
        want = lambda real, sql: self.one(sql + (" AND u.is_demo=0" if real else ""), t)
        base = "SELECT COUNT(*) FROM bookings b JOIN users u ON u.id=b.user_id JOIN slots s ON s.id=b.slot_id WHERE s.slot_date=? AND b.status IN ('confirmed','pending_payment')"
        self.assertEqual(g["bookings"]["total"], self.one(base, t))
        self.assertEqual(g["bookings"]["real"], want(True, base))
        self.assertEqual(g["bookings"]["total"], g["bookings"]["real"] + g["bookings"]["demo"])
        self.assertGreater(g["bookings"]["demo"], 0)
        self.assertEqual(g["checked_in"]["total"], self.one("SELECT COALESCE(SUM(b.visitors),0) FROM checkins c JOIN bookings b ON b.id=c.booking_id WHERE substr(c.checked_in_at,1,10)=?", t))
        self.assertEqual(g["pending"]["total"], self.one("SELECT COUNT(*) FROM bookings WHERE status='pending_payment'"))
        self.assertEqual(g["collection"]["total"], self.one("SELECT COALESCE(SUM(amount_inr),0) FROM payments WHERE status='success' AND substr(paid_at,1,10)=?", t))
        self.assertEqual(g["emergencies"]["total"], self.one("SELECT COUNT(*) FROM emergency_requests WHERE status!='RESOLVED'"))
        self.assertEqual(g["meals"]["total"], self.one("SELECT COALESCE(SUM(visitors),0) FROM bookings WHERE substr(prasadam_collected_at,1,10)=?", t))
        self.assertEqual(g["meals"]["real"], 0)                      # nothing genuine yet
        self.assertEqual(len(g["recent_bookings"]), 8)

    def test_real_activity_is_counted_separately(self):
        before = self.glance()
        c, tok, bid = self.group(visitors=2, anna=True, start="19:30")
        st = self.staff()
        self.scan(st, tok, E)
        mid = self.glance()
        self.assertEqual(mid["bookings"]["real"], before["bookings"]["real"] + 1)
        self.assertEqual(mid["checked_in"]["real"], before["checked_in"]["real"] + 2)
        self.assertEqual(mid["collection"]["real"], before["collection"]["real"] + self.one("SELECT amount_inr FROM payments WHERE booking_id=?", bid))
        self.assertGreater(mid["collection"]["real"], 0)
        self.assertEqual(mid["bookings"]["demo"], before["bookings"]["demo"])
        html = self.admin().get("/admin").get_data(as_text=True)
        for t in ("Today at a glance", "Total bookings today", "People checked in today", "Pending bookings", "Today's total collection",
                  "Active emergencies", "Annaprasadam meals served today", "Recent bookings", "Recent payments", "Manage bookings", "DEMO"):
            self.assertIn(t, html)
        self.assertIn("/admin/overview", html)
        frag = self.admin().get("/admin/overview")
        self.assertEqual(frag.status_code, 200); self.assertIn("Today at a glance", frag.get_data(as_text=True))

    def test_demo_rows_labelled_in_booking_list(self):
        ad = self.admin()
        demo_only = ad.get("/admin/bookings?source=demo").get_data(as_text=True)
        self.assertIn("DEMO", demo_only)
        c, _t, bid = self.group(anna=False, start="19:30")
        real_only = ad.get("/admin/bookings?source=real").get_data(as_text=True)
        self.assertIn(f"/admin/bookings/{bid}\"", real_only); self.assertNotIn("demo-tag", real_only.split("<tbody>")[1])
        self.assertNotIn(f"/admin/bookings/{bid}\"", demo_only)
        self.assertIn("DEMO DATA", ad.get(f"/admin/bookings/{self.rows_demo_id()}").get_data(as_text=True))

    def rows_demo_id(self):
        return self.one("SELECT b.id FROM bookings b JOIN users u ON u.id=b.user_id WHERE u.is_demo=1 AND b.status='confirmed' LIMIT 1")

    def test_cancelling_demo_booking_frees_slot_and_stays_consistent(self):
        with self.db() as db:
            r = db.execute("""SELECT b.id, b.slot_id FROM bookings b JOIN users u ON u.id=b.user_id JOIN slots s ON s.id=b.slot_id
                              WHERE u.is_demo=1 AND b.status='confirmed' AND s.slot_date>? AND NOT EXISTS (SELECT 1 FROM checkins c WHERE c.booking_id=b.id) LIMIT 1""", (TODAY,)).fetchone()
        used = lambda: self.one("SELECT COALESCE(SUM(visitors),0) FROM bookings WHERE slot_id=? AND status IN ('confirmed','pending_payment')", r["slot_id"])
        before = used()
        self.post(self.admin(), f"/admin/bookings/{r['id']}/cancel", {"reason": "Testing demo cancel"})
        self.assertLessEqual(used(), before)
        self.assertEqual(self.one("SELECT status FROM bookings WHERE id=?", r["id"]), "cancelled")


if __name__ == "__main__":
    unittest.main()
