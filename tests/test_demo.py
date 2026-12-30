"""Tests for the complete admin dashboard, the automatic demonstration data (separate, labelled, safely resettable)
and an end-to-end pass over the project's main workflows.
Run from the project folder:   python -m unittest discover -s tests -v"""
import os
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_workflow as tw       # noqa: E402
from test_checkpoints import CP  # noqa: E402
import app as appmod             # noqa: E402
import demo                      # noqa: E402
import ml_forecast               # noqa: E402
import notify                    # noqa: E402
import zones                     # noqa: E402
from db import connect           # noqa: E402

E, Q, DR, A_IN, A_OUT, X = "entrance", "queue", "darshan", "annaprasadam", "annaprasadam_out", "departed"
NO_PROVIDER = {"DEVADARSHAN_SMS_WEBHOOK_URL": "", "DEVADARSHAN_SMTP_HOST": "", "DEVADARSHAN_SMTP_FROM": ""}
_CACHE = {}


def seeded_db_file():
    """Seed once per test run (about a second), then every test works on its own copy."""
    if "path" not in _CACHE:
        d = tempfile.mkdtemp()
        p = os.path.join(d, "seeded.db")
        appmod.create_app({"TESTING": True, "DATABASE": p, "SECRET_KEY": "t", "NOW_FUNC": lambda: tw.START})
        conn = connect(p)
        _CACHE["counts"] = demo.load(conn, tw.START, 60)
        conn.close()
        _CACHE["path"] = p
    return _CACHE["path"]


class DemoBase(CP):
    """Like the normal base, but the database starts with the demonstration data loaded."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = [tw.START]
        path = os.path.join(self.tmp.name, "t.db")
        shutil.copy(seeded_db_file(), path)
        self.app = appmod.create_app({"TESTING": True, "DATABASE": path, "SECRET_KEY": "test", "NOW_FUNC": lambda: self.clock[0]})
        appmod._failed_logins.clear()
        p = mock.patch.dict(os.environ, NO_PROVIDER)
        p.start()
        self.addCleanup(p.stop)

    def q(self, sql, *a):
        with self.db() as db:
            return [dict(r) for r in db.execute(sql, a).fetchall()]

    def one(self, sql, *a):
        with self.db() as db:
            return db.execute(sql, a).fetchone()[0]


class DemoDataTests(DemoBase):
    def test_everything_requested_is_present(self):
        n = lambda sql: self.one(sql)
        self.assertGreaterEqual(n("SELECT COUNT(*) FROM users WHERE is_demo=1 AND role='devotee'"), 30)
        self.assertGreater(n("SELECT COUNT(DISTINCT s.slot_date) FROM bookings b JOIN slots s ON s.id=b.slot_id JOIN users u ON u.id=b.user_id WHERE u.is_demo=1"), 20)
        self.assertGreater(n("SELECT COUNT(DISTINCT s.start_time) FROM bookings b JOIN slots s ON s.id=b.slot_id"), 5)
        statuses = {r["k"] for r in self.q("SELECT CASE WHEN release_reason='no_show' THEN 'no_show' ELSE status END AS k FROM bookings")}
        self.assertTrue({"pending_payment", "confirmed", "cancelled", "expired", "no_show"} <= statuses, statuses)
        self.assertGreater(n("SELECT COUNT(*) FROM checkins"), 100)                                               # checked in
        self.assertGreater(n("SELECT COUNT(*) FROM zone_events WHERE to_zone='departed'"), 100)                    # completed visits
        self.assertGreater(n("SELECT COUNT(*) FROM bookings WHERE prasadam_collected_at IS NOT NULL"), 50)         # collections
        self.assertGreater(n("SELECT COUNT(*) FROM bookings WHERE annaprasadam=1 AND status='confirmed'"), 100)    # selections
        for zone in ("entrance", "queue", "darshan", "annaprasadam"):                                              # devotees at different checkpoints
            self.assertGreater(n(f"SELECT COUNT(*) FROM zone_presence WHERE zone_key='{zone}' AND visit_day='{tw.START.date()}'"), 0, zone)
        self.assertGreater(n("SELECT COUNT(*) FROM waitlist WHERE status='waiting'"), 0)
        self.assertGreater(n("SELECT COUNT(*) FROM emergency_requests WHERE status='PENDING'"), 0)
        self.assertGreater(n("SELECT COUNT(*) FROM emergency_requests WHERE status='RESOLVED'"), 5)
        self.assertGreater(n("SELECT COUNT(*) FROM attendance_history"), 30)
        self.assertGreater(n("SELECT COUNT(*) FROM footfall_predictions WHERE simulated=1"), 30)
        self.assertGreater(n("SELECT COUNT(*) FROM feedback"), 100)
        self.assertGreater(n("SELECT COUNT(*) FROM notifications"), 100)
        self.assertGreater(n("SELECT COUNT(*) FROM zone_alerts"), 3)
        self.assertGreater(n("SELECT COUNT(*) FROM scan_log WHERE success=0"), 5)

    def test_all_crowd_levels_appear(self):
        with self.db() as db:
            levels = {z["level"] for z in zones.zone_rows(db, tw.START)}
            self.assertTrue({"low", "moderate", "high"} <= levels, levels)
        cats = {r["k"] for r in self.q("""SELECT CASE WHEN SUM(b.visitors)>=s.capacity THEN 'full' WHEN SUM(b.visitors)>=0.8*s.capacity THEN 'high'
                                          WHEN SUM(b.visitors)>=0.5*s.capacity THEN 'moderate' ELSE 'low' END AS k
                                          FROM slots s JOIN bookings b ON b.slot_id=b.slot_id AND b.slot_id=s.id WHERE b.status='confirmed' AND s.slot_date>?
                                          GROUP BY s.id""", tw.START.date().isoformat())}
        self.assertTrue({"low", "moderate", "high", "full"} <= cats, cats)

    def test_internally_consistent(self):
        with self.db() as db:
            self.assertEqual(demo.verify(db, tw.START), [])
            occ = zones.occupancy(db, tw.START)
            direct = {r["zone_key"]: r["n"] for r in db.execute("""SELECT zone_key, SUM(visitors) AS n FROM zone_presence
                                                                   WHERE zone_key!='departed' AND visit_day=? GROUP BY zone_key""", (tw.START.date().isoformat(),))}
            for k, v in direct.items():
                self.assertEqual(occ[k], v)
            for z in zones.zone_rows(db, tw.START):
                self.assertLessEqual(z["occupancy"], z["capacity"])
            # attendance history of the last days equals what the demo check-ins and exits add up to
            for r in db.execute("SELECT * FROM attendance_history WHERE day>=? AND day<?", ((tw.START.date() - timedelta(days=14)).isoformat(), tw.START.date().isoformat())):
                got = db.execute("SELECT COALESCE(SUM(b.visitors),0) FROM checkins c JOIN bookings b ON b.id=c.booking_id WHERE substr(c.checked_in_at,1,10)=?", (r["day"],)).fetchone()[0]
                self.assertEqual(got, r["entries"], r["day"])

    def test_demo_checks_catch_a_broken_record(self):
        with self.db() as db:
            bid = db.execute("SELECT b.id FROM bookings b JOIN users u ON u.id=b.user_id WHERE u.is_demo=1 AND b.status='confirmed' AND b.annaprasadam=0 LIMIT 1").fetchone()[0]
            db.execute("UPDATE bookings SET prasadam_collected_at='2026-11-13 08:00:00' WHERE id=?", (bid,))
            self.assertTrue(demo.verify(db, tw.START))

    def test_reproducible(self):
        def snapshot(path):
            c = connect(path)
            try:
                return (c.execute("SELECT group_concat(visitors||status||annaprasadam) FROM (SELECT * FROM bookings ORDER BY id)").fetchone()[0],
                        c.execute("SELECT group_concat(rating) FROM (SELECT * FROM feedback ORDER BY id)").fetchone()[0],
                        c.execute("SELECT group_concat(zone_key||visitors) FROM (SELECT * FROM zone_presence ORDER BY booking_id)").fetchone()[0])
            finally:
                c.close()
        d = tempfile.mkdtemp()
        p = os.path.join(d, "again.db")
        appmod.create_app({"TESTING": True, "DATABASE": p, "SECRET_KEY": "t", "NOW_FUNC": lambda: tw.START})
        c = connect(p)
        demo.load(c, tw.START, 60)
        c.close()
        self.assertEqual(snapshot(p), snapshot(seeded_db_file()))

    def test_labelled_and_separate(self):
        self.assertTrue(all(r["name"].endswith("(DEMO)") for r in self.q("SELECT name FROM users WHERE is_demo=1")))
        self.assertEqual(self.one("SELECT COUNT(*) FROM users WHERE is_demo=0"), 2)                  # only the admin and staff accounts
        a = self.admin()
        page = a.get("/admin").get_data(as_text=True)
        self.assertIn("DEMO DATA is loaded", page)
        self.assertIn("DEMO DATA LOADED", page)
        self.assertIn("(DEMO)", page)
        for url in ("/live", "/admin/emergency", "/admin/zones", "/admin/feedback"):
            self.assertIn("DEMO DATA is loaded", a.get(url).get_data(as_text=True), url)
        self.assertIn("DEMO DATA is loaded", self.app.test_client().get("/live").get_data(as_text=True))   # public live page too
        self.assertIn("DEMO", a.get("/admin/emergency").get_data(as_text=True))

    def test_not_counted_as_real_attendance(self):
        with self.db() as db:
            self.assertEqual(ml_forecast.real_attendance(db, tw.START.date() + timedelta(days=1)), {})
            self.assertEqual(ml_forecast.real_exits(db, tw.START.date() + timedelta(days=1)), {})
            acc = ml_forecast.accuracy(db, tw.START.date(), 420)
            self.assertEqual(acc["source"], "simulated")
            self.assertEqual(acc["counts"]["actual"], 0)
            self.assertEqual(ml_forecast.train(db, tw.START.date(), 420)["mode"], "simulated")
        page = self.admin().get("/admin/forecast-accuracy").get_data(as_text=True)
        self.assertIn("SIMULATED", page.upper())

    def test_demo_accounts_never_receive_sms_or_email(self):
        env = {"DEVADARSHAN_SMS_WEBHOOK_URL": "https://sms.example/send", "DEVADARSHAN_SMTP_HOST": "h", "DEVADARSHAN_SMTP_FROM": "f@example.com"}
        with mock.patch.dict(os.environ, env):
            with self.db() as db:
                uid = db.execute("SELECT id FROM users WHERE is_demo=1 AND role='devotee' LIMIT 1").fetchone()[0]
                db.execute("BEGIN")
                nid = notify.create(db, uid, "reminder", "t", "b", tw.START, dedupe_key="x-test")
                rows = db.execute("SELECT status FROM notification_deliveries WHERE notification_id=?", (nid,)).fetchall()
                db.execute("ROLLBACK")
        self.assertEqual({r["status"] for r in rows}, {"no_contact"})
        self.assertEqual(self.one("SELECT COUNT(*) FROM notification_deliveries WHERE status IN ('queued','sent')"), 0)

    def test_demo_devotee_can_log_in_demo_staff_cannot(self):
        c = self.login("demo.devotee01@demo.devadarshan.local", demo.PASSWORD)
        self.assertEqual(c.get("/dashboard").status_code, 200)
        t = self.token(self.app.test_client())
        s = self.app.test_client()
        s.get("/login")
        r = s.post("/login", data={"email": "demo.staff1@demo.devadarshan.local", "password": demo.PASSWORD, "csrf_token": self.token(s)})
        self.assertEqual(r.status_code, 401)                                                       # refused


class ResetAndReseed(DemoBase):
    def genuine(self):
        """A real devotee with a paid booking that has been scanned in, so every kind of genuine row exists."""
        c, tok, bid = self.group(visitors=2, anna=False, start="19:30")
        self.code(self.staff(), tok, E)
        return c, tok, bid

    def fingerprint(self):
        with self.db() as db:
            return {t: [tuple(r) for r in db.execute(q).fetchall()] for t, q in {
                "users": "SELECT id,name,email FROM users WHERE is_demo=0 ORDER BY id",
                "bookings": "SELECT b.id,b.user_id,b.slot_id,b.visitors,b.status,b.token FROM bookings b JOIN users u ON u.id=b.user_id WHERE u.is_demo=0 ORDER BY b.id",
                "payments": "SELECT p.booking_id,p.status,p.txn_ref FROM payments p JOIN bookings b ON b.id=p.booking_id JOIN users u ON u.id=b.user_id WHERE u.is_demo=0",
                "checkins": "SELECT c.booking_id,c.checked_in_at FROM checkins c JOIN bookings b ON b.id=c.booking_id JOIN users u ON u.id=b.user_id WHERE u.is_demo=0",
                "events": "SELECT e.booking_id,e.to_zone FROM zone_events e JOIN bookings b ON b.id=e.booking_id JOIN users u ON u.id=b.user_id WHERE u.is_demo=0",
                "settings": "SELECT key,value FROM app_settings WHERE key NOT LIKE 'demo_%' AND key NOT LIKE 'ml_%' ORDER BY key"}.items()}

    def test_reseed_and_reset_never_touch_genuine_data(self):
        c, tok, bid = self.genuine()
        self.post(c, "/emergency/request", {"kind": "general", "note": "real request"})
        before = self.fingerprint()
        self.assertEqual(len(before["bookings"]), 1)
        a = self.admin()
        r = self.post(a, "/admin/demo/reseed", {}, follow_redirects=True)
        self.assertIn("Demo data loaded", r.get_data(as_text=True))
        self.assertEqual(self.fingerprint(), before)
        self.assertEqual(self.one("SELECT COUNT(*) FROM emergency_requests e JOIN users u ON u.id=e.user_id WHERE u.is_demo=0"), 1)
        with self.db() as db:
            self.assertEqual(demo.verify(db, tw.START), [])
        r = self.post(a, "/admin/demo/reset", {}, follow_redirects=True)
        self.assertIn("Demo data removed", r.get_data(as_text=True))
        self.assertEqual(self.fingerprint(), before)
        self.assertEqual(self.one("SELECT COUNT(*) FROM users WHERE is_demo=1"), 0)
        for t in ("bookings", "payments", "checkins", "zone_events", "zone_presence", "scan_log", "feedback", "notifications", "waitlist",
                  "emergency_requests", "attendance_history", "footfall_predictions", "demo_rows"):
            n = self.one(f"SELECT COUNT(*) FROM {t}" + (" WHERE source='simulated'" if t == "attendance_history" else ""))
            if t in ("bookings", "payments", "checkins"):
                self.assertEqual(n, 1, t)
        self.assertEqual(self.one("SELECT COUNT(*) FROM zone_alerts WHERE resolved_at IS NULL AND message LIKE '%approaching%'"), 0)
        self.assertEqual(self.one("SELECT COUNT(*) FROM attendance_history"), 0)
        self.assertNotIn("DEMO DATA is loaded", a.get("/admin").get_data(as_text=True))
        # the genuine group is still inside and can carry on through the checkpoints
        self.assertEqual(self.code(self.staff(), tok, Q), (200, "MOVED"))
        self.assertEqual(self.occ()["queue"], 2)

    def test_removed_demo_data_is_not_reloaded_automatically_but_can_be_loaded_again(self):
        a = self.admin()
        self.post(a, "/admin/demo/reset", {})
        path = self.app.config["DATABASE"]
        c = connect(path)
        self.assertIsNone(demo.ensure(c, tw.START, 60, True))                                      # disabled after an admin reset
        c.close()
        self.assertEqual(self.one("SELECT COUNT(*) FROM users WHERE is_demo=1"), 0)
        self.post(a, "/admin/demo/reseed", {})
        self.assertGreater(self.one("SELECT COUNT(*) FROM users WHERE is_demo=1"), 30)

    def test_startup_rules(self):
        d = tempfile.mkdtemp()
        base = {"TESTING": True, "SECRET_KEY": "t", "NOW_FUNC": lambda: tw.START}
        # tests and plain test configs never seed
        p1 = os.path.join(d, "a.db")
        appmod.create_app({**base, "DATABASE": p1})
        self.assertEqual(self.count(p1), 0)
        # an empty database is seeded on first start, and a second start does not duplicate it
        p2 = os.path.join(d, "b.db")
        appmod.create_app({**base, "DATABASE": p2, "DEMO_SEED": True})
        n = self.count(p2)
        self.assertGreater(n, 30)
        appmod.create_app({**base, "DATABASE": p2, "DEMO_SEED": True})
        self.assertEqual(self.count(p2), n)
        # a database that already holds real devotees is not seeded automatically
        p3 = os.path.join(d, "c.db")
        appmod.create_app({**base, "DATABASE": p3})
        c = connect(p3)
        c.execute("INSERT INTO users (name,email,password_hash,role,created_at) VALUES ('Real Person','real@example.com','x','devotee','2026-11-01 10:00:00')")
        c.close()
        appmod.create_app({**base, "DATABASE": p3, "DEMO_SEED": True})
        self.assertEqual(self.count(p3), 0)
        # a new day rebuilds only the demo rows
        p4 = os.path.join(d, "d.db")
        appmod.create_app({**base, "DATABASE": p4, "DEMO_SEED": True})
        c = connect(p4)
        c.execute("INSERT INTO users (name,email,password_hash,role,created_at) VALUES ('Real Person','real@example.com','x','devotee','2026-11-01 10:00:00')")
        c.close()
        tomorrow = tw.START + timedelta(days=1)
        appmod.create_app({**base, "DATABASE": p4, "DEMO_SEED": True, "NOW_FUNC": lambda: tomorrow})
        c = connect(p4)
        self.assertEqual(c.execute("SELECT value FROM app_settings WHERE key='demo_anchor'").fetchone()[0], tomorrow.date().isoformat())
        self.assertEqual(c.execute("SELECT COUNT(*) FROM users WHERE email='real@example.com'").fetchone()[0], 1)
        self.assertEqual(demo.verify(c, tomorrow), [])
        c.close()

    def count(self, path):
        c = connect(path)
        try:
            return c.execute("SELECT COUNT(*) FROM users WHERE is_demo=1").fetchone()[0]
        finally:
            c.close()

    def test_controls_are_admin_only_and_csrf_protected(self):
        dev = self.register("Devi Rao", "devi@example.com")
        for who in (dev, self.staff(), self.app.test_client()):
            for url in ("/admin/demo/reseed", "/admin/demo/reset"):
                r = who.post(url, data={})
                self.assertIn(r.status_code, (400, 401, 403))
            self.assertIn(who.get("/admin/overview").status_code, (302, 403))
        self.assertGreater(self.one("SELECT COUNT(*) FROM users WHERE is_demo=1"), 30)
        r = self.admin().post("/admin/demo/reset", data={})                                        # no CSRF token
        self.assertEqual(r.status_code, 400)
        self.assertGreater(self.one("SELECT COUNT(*) FROM users WHERE is_demo=1"), 30)

    def test_genuine_tickets_still_scan_while_demo_data_is_loaded(self):
        c, tok, bid = self.group(visitors=3, anna=True, start="19:30")
        s = self.staff()
        self.assertEqual(self.code(s, tok, E), (200, "CHECKED_IN"))
        self.assertEqual(self.code(s, tok, E)[1], "ALREADY_USED")
        self.assertEqual(self.code(s, tok, X)[1], "ANNAPRASADAM_PENDING")
        self.assertEqual(self.code(s, tok, Q), (200, "MOVED"))
        self.assertEqual(self.code(s, tok, A_IN), (200, "MOVED"))
        self.assertEqual(self.code(s, tok, A_IN)[1], "DUPLICATE")
        self.assertEqual(self.code(s, tok, A_OUT), (200, "MOVED"))
        self.assertEqual(self.code(s, tok, X), (200, "MOVED"))
        self.assertEqual(self.one("SELECT COUNT(*) FROM zone_presence z JOIN bookings b ON b.id=z.booking_id JOIN users u ON u.id=b.user_id WHERE u.is_demo=0 AND z.zone_key!='departed'"), 0)
        with self.db() as db:
            self.assertEqual(demo.verify(db, tw.START), [])


class AdminOverview(DemoBase):
    def test_every_requested_section_is_on_the_admin_dashboard(self):
        page = self.admin().get("/admin").get_data(as_text=True)
        for text in ("registered devotees", "bookings in total", "main temple occupancy", "Annaprasadam area now", "Zone-wise crowd", "Utilisation",
                     "Crowd Load Score", "Gate control", "Entries and exits today", "people entered", "people exited",
                     "Annaprasadam", "reserved today", "pending collection", "Queue and waiting list", "Waiting list", "No-show statistics",
                     "Emergency assistance", "Predicted versus actual footfall", "prediction accuracy", "Daily, weekly and monthly analytics",
                     "Weekly", "Monthly", "Feedback and ratings", "Rating distribution", "People inside today", "Crowd distribution",
                     'id="adminLive"', "admin_live.js"):
            self.assertIn(text, page, text)
        self.assertIn("<svg", page)

    def test_numbers_come_from_the_database(self):
        with self.db() as db:
            import admin_overview
            o = admin_overview.build(db, tw.START, 420)
            self.assertEqual(o["totals"]["devotees"], db.execute("SELECT COUNT(*) FROM users WHERE role='devotee'").fetchone()[0])
            self.assertEqual(o["totals"]["bookings"], db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0])
            self.assertEqual(o["main"]["inside"] + o["anna_zone"]["occupancy"], sum(zones.occupancy(db, tw.START).values()))
            self.assertEqual(o["flow"]["inside"], o["snap"]["total_inside"])
            self.assertEqual(o["flow"]["entries"], db.execute("SELECT SUM(b.visitors) FROM checkins c JOIN bookings b ON b.id=c.booking_id WHERE substr(c.checked_in_at,1,10)=?", (tw.START.date().isoformat(),)).fetchone()[0])
            self.assertEqual(o["feedback"]["total"], db.execute("SELECT COUNT(*) FROM feedback").fetchone()[0])
            self.assertEqual(o["emergency"]["counts"]["open"], db.execute("SELECT COUNT(*) FROM emergency_requests WHERE status!='RESOLVED'").fetchone()[0])
            self.assertEqual(o["waitlist_total"], db.execute("SELECT COUNT(*) FROM waitlist WHERE status IN ('waiting','offered')").fetchone()[0])
            self.assertTrue(o["noshow"]["ready"])
            self.assertEqual(o["pva"]["source"], "simulated")
            self.assertEqual(len(o["daily"]), 14)

    def test_crowd_load_score(self):
        import admin_overview as ao
        z = lambda pct, cap=100: {"name": "z", "capacity": cap, "occupancy": int(cap * pct / 100), "percent": float(pct)}
        low = ao.crowd_load([z(10), z(5), z(0)])
        high = ao.crowd_load([z(100), z(90), z(95)])
        self.assertEqual(low["level"], "low")
        self.assertEqual(high["label"], "Overcrowded")
        self.assertLess(low["score"], ao.crowd_load([z(60), z(30), z(30)])["score"])
        self.assertEqual(ao.crowd_load([])["score"], 0)

    def test_fragment_for_auto_refresh_and_live_changes(self):
        a = self.admin()
        r = a.get("/admin/overview")
        self.assertEqual(r.status_code, 200)
        before = r.get_data(as_text=True)
        self.assertNotIn("<html", before)
        self.assertIn("Crowd Load Score", before)
        self.control(a, "entry", {"mode": "pause", "note": "Test pause"})
        after = a.get("/admin/overview").get_data(as_text=True)
        self.assertIn("Paused", after)
        self.assertIn("Test pause", after)
        self.assertIn("adminLive", a.get("/admin").get_data(as_text=True))
        js = open(os.path.join(os.path.dirname(tw.__file__), "..", "static", "js", "admin_live.js"), encoding="utf-8").read()
        self.assertIn("setInterval(refresh, 15000)", js)

    def test_overview_updates_after_a_real_scan_and_emergency(self):
        c, tok, bid = self.group(visitors=2, anna=False, start="19:30")
        a = self.admin()
        import admin_overview
        def snap():
            with self.db() as db:
                return admin_overview.build(db, self.clock[0], 420)
        b0 = snap()
        self.code(self.staff(), tok, E)
        b1 = snap()
        self.assertEqual(b1["flow"]["entries"], b0["flow"]["entries"] + 2)
        self.assertEqual(b1["main"]["inside"], b0["main"]["inside"] + 2)
        self.code(self.staff(), tok, Q)
        self.post(c, "/emergency/request", {"kind": "medical", "note": "dizzy"})
        b2 = snap()
        self.assertEqual(b2["emergency"]["counts"]["open"], b0["emergency"]["counts"]["open"] + 1)
        self.assertGreater(b2["queue"]["count"], 0)
        self.assertIn("medical assistance", a.get("/admin/overview").get_data(as_text=True).lower())

    def test_empty_database_dashboard_renders(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app = appmod.create_app({"TESTING": True, "DATABASE": os.path.join(tmp.name, "e.db"), "SECRET_KEY": "t", "NOW_FUNC": lambda: tw.START})
        c = app.test_client()
        import re
        t = re.search(r'name="csrf_token" value="([^"]+)"', c.get("/login").get_data(as_text=True)).group(1)
        c.post("/login", data={"email": "admin@devadarshan.local", "password": "Admin@12345", "csrf_token": t})
        r = c.get("/admin")
        self.assertEqual(r.status_code, 200)
        page = r.get_data(as_text=True)
        self.assertIn("Crowd Load Score", page)
        self.assertNotIn("DEMO DATA is loaded", page)
        self.assertIn("No demonstration data is loaded", page)


class Checklist(CP):
    """The 19 workflows from the delivery checklist, run against a clean database (real flows, no demo data)."""
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, NO_PROVIDER)
        p.start()
        self.addCleanup(p.stop)

    def test_01_to_08_register_book_qr_four_scans_and_counts(self):
        c = self.register("Asha Rao", "asha.flow@example.com")                                   # 1 register + login
        self.assertEqual(c.get("/dashboard").status_code, 200)
        sid = self.slot_id(start="10:00")
        self.post(c, "/book", {"slot_id": sid, "visitors": 3, "date": tw.START.date().isoformat(), "annaprasadam": "1"})   # 2 book with annaprasadam
        bid = self.one_id()
        self.post(c, f"/pay/{bid}")
        t = c.get(f"/ticket/{bid}")                                                               # 3 QR ticket
        self.assertIn("<svg", t.get_data(as_text=True))
        tok = self.booking_row(bid)["token"]
        s = self.staff()
        self.assertEqual(self.code(s, tok, E), (200, "CHECKED_IN"))                               # 4 main entry
        self.assertEqual(self.code(s, tok, A_IN), (200, "MOVED"))                                 # 5 annaprasadam entry
        self.assertEqual(self.code(s, tok, A_OUT), (200, "MOVED"))                                # 6 annaprasadam exit
        self.assertEqual(self.occ()["annaprasadam"], 0)
        self.assertEqual(self.code(s, tok, X), (200, "MOVED"))                                    # 7 main exit
        page = c.get(f"/ticket/{bid}").get_data(as_text=True)                                     # 8 statuses and counts
        self.assertIn("EXITED", page)
        self.assertEqual(sum(self.occ().values()), 0)
        self.assert_consistent()
        self.assertIsNotNone(self.booking_row(bid)["prasadam_collected_at"])

    def one_id(self):
        with self.db() as db:
            return db.execute("SELECT MAX(id) FROM bookings").fetchone()[0]

    def test_09_to_12_without_annaprasadam_duplicates_invalid_expired_queue(self):
        c, tok, bid = self.group(anna=False)                                                      # 9 without annaprasadam
        s = self.staff()
        self.assertEqual(self.code(s, tok, E), (200, "CHECKED_IN"))
        self.assertEqual(self.code(s, tok, A_IN)[1], "NO_ANNAPRASADAM")
        self.assertEqual(self.code(s, tok, E)[1], "ALREADY_USED")                                 # 10 duplicate
        self.assertEqual(self.code(s, tok, Q), (200, "MOVED"))
        self.assertEqual(self.code(s, tok, Q)[1], "DUPLICATE")
        self.assertEqual(self.code(s, tok, E)[1], "ALREADY_USED")
        c2, tok2, _ = self.group(anna=False)
        self.assertEqual(self.code(s, tok2, X)[1], "NOT_ENTERED")                                 # out of order
        r = self.scan(s, "not-a-real-ticket-code-0000000000", E)                                  # 11 invalid
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "INVALID"))
        self.assertEqual(self.scan(s, "x y", E).status_code, 400)
        c3 = self.register("Late Payer", "late@example.com")                                      # expired hold
        self.book(c3, self.slot_id(start="12:00"), 2)
        bid3 = self.one_id()
        self.clock[0] += timedelta(minutes=11)
        c3.get("/dashboard")
        self.assertEqual(self.booking_row(bid3)["status"], "expired")
        self.assertEqual(self.post(c3, f"/pay/{bid3}").status_code, 302)
        self.assertEqual(self.booking_row(bid3)["status"], "expired")
        c4, tok4, b4 = self.group(anna=False)                                                     # 12 queue allocation and updates
        c5, tok5, b5 = self.group(anna=False)
        for t_ in (tok4, tok5):
            self.code(s, t_, E)
            self.clock[0] += timedelta(minutes=1)
            self.code(s, t_, Q)
            self.clock[0] += timedelta(minutes=1)
        with self.db() as db:
            self.assertEqual([notify.queue_status(db, b, self.clock[0])["position"] for b in (bid, b4, b5)][1:], [2, 3])
        self.code(s, tok4, DR)
        with self.db() as db:
            self.assertEqual(notify.queue_status(db, b5, self.clock[0])["position"], 2)

    def test_13_no_show_release_and_waiting_list(self):
        self.set_cap("10:00", 4)
        c1, tok1, b1 = self.group(visitors=4, anna=False)
        c2 = self.register("Waiter", "waiter@example.com")
        with self.db() as db:
            db.execute("BEGIN")
            self.assertTrue(noshow.join_waitlist(db, self.user_id("waiter@example.com"), self.slot_id(start="10:00"), 2, 0, self.clock[0])[0])
            db.execute("COMMIT")
        self.clock[0] = tw.START.replace(hour=10, minute=50)
        c1.get("/dashboard")
        self.assertEqual(self.booking_row(b1)["release_reason"], "no_show")
        with self.db() as db:
            self.assertEqual(db.execute("SELECT status FROM waitlist").fetchone()[0], "offered")

    def set_cap(self, start, cap):
        self.slot_id(start=start)
        with self.db() as db:
            db.execute("UPDATE slots SET capacity=? WHERE start_time=?", (cap, start))

    def user_id(self, email):
        with self.db() as db:
            return db.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()[0]

    def test_14_to_16_emergency_zones_gate_and_ml(self):
        c, tok, bid = self.group(anna=False)
        s = self.staff()
        self.code(s, tok, E)
        self.post(c, "/emergency/request", {"kind": "medical"})                                   # 14
        self.assertIn("Medical assistance", self.admin().get("/admin/emergency").get_data(as_text=True))
        a = self.admin()
        snap = self.snap(a)                                                                       # 15 zones, alerts, gate
        self.assertEqual(self.occ()["entrance"], 2)
        self.control(a, "capacity", {"zone": "entrance", "capacity": 2})
        self.assertTrue(any(al["zone_key"] == "entrance" for al in self.snap(a)["alerts"]))
        c2, tok2, _ = self.group(anna=False)
        self.assertEqual(self.code(s, tok2, E)[1], "ZONE_FULL")
        self.control(a, "entry", {"mode": "pause"})
        self.assertEqual(self.code(s, tok2, E)[1], "ENTRY_PAUSED")
        self.control(a, "entry", {"mode": "open"})
        with self.db() as db:                                                                     # 16 ML + accuracy
            fc = ml_forecast.forecast(db, tw.START.date(), 420)
            self.assertEqual(len(fc["days"]), 14)
            ml_forecast.load_simulated_history(db, tw.START.date(), tw.START, 420)
            self.assertIsNotNone(ml_forecast.accuracy(db, tw.START.date(), 420)["summary"])

    def test_18_notifications_and_feedback(self):
        c, tok, bid = self.group(anna=False)
        s = self.staff()
        c.get("/dashboard")
        self.assertIn("Booking confirmed", c.get("/notifications").get_data(as_text=True))
        self.code(s, tok, E)
        self.code(s, tok, X)
        self.post(c, f"/feedback/{bid}", {"rating": 4, "comment": "Good"})
        self.assertEqual(self.one_scalar("SELECT COUNT(*) FROM feedback"), 1)
        self.assertIn("Good", self.admin().get("/admin/feedback").get_data(as_text=True))

    def one_scalar(self, sql):
        with self.db() as db:
            return db.execute(sql).fetchone()[0]

    def test_19_simultaneous_scans_stay_consistent(self):
        groups = [self.group(visitors=2, anna=False) for _ in range(6)]
        staff = [self.staff() for _ in range(6)]
        res = []
        def go(cl, tok):
            res.append(self.code(cl, tok, E)[1])
        ts = [threading.Thread(target=go, args=(staff[i], groups[0][1])) for i in range(6)]       # six staff, one ticket
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(res).count("CHECKED_IN"), 1)
        res.clear()
        ts = [threading.Thread(target=go, args=(staff[i], groups[i][1])) for i in range(1, 6)]    # different tickets at once
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(res.count("CHECKED_IN"), 5)
        self.assertEqual(self.occ()["entrance"], 12)
        self.assert_consistent()
        self.assertEqual(self.one_scalar("SELECT COUNT(*) FROM checkins"), 6)


import noshow  # noqa: E402  (used by the checklist)

if __name__ == "__main__":
    unittest.main()
