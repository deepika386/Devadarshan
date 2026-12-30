"""Tests for the added features: Annaprasadam management, no-show release + waiting list, ML footfall forecast + accuracy dashboard.
Run from the project folder:   python -m unittest discover -s tests -v"""
import os
import sys
import unittest
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_workflow as tw       # noqa: E402
from test_checkpoints import CP  # noqa: E402
import ml_forecast as ml         # noqa: E402
import noshow                    # noqa: E402

E, A_IN, A_OUT, X = "entrance", "annaprasadam", "annaprasadam_out", "departed"
D = tw.START.date().isoformat()


class Extra(CP):
    def set_slot_capacity(self, start, cap):
        with self.db() as db:
            db.execute("UPDATE slots SET capacity=? WHERE start_time=?", (cap, start))

    def status(self, bid):
        with self.db() as db:
            return dict(db.execute("SELECT status, release_reason, released_at FROM bookings WHERE id=?", (bid,)).fetchone())

    def user(self, n):
        return self.register(f"Devotee {n}", f"x{n}_{id(self)}@example.com")

    def pay_latest(self, c):
        with self.db() as db:
            bid = db.execute("SELECT MAX(id) FROM bookings").fetchone()[0]
        self.post(c, f"/pay/{bid}")
        return bid

    def book_pay(self, c, start="10:00", visitors=2, anna=False):
        data = {"slot_id": self.slot_id(start=start), "visitors": visitors, "date": D}
        if anna:
            data["annaprasadam"] = "1"
        self.post(c, "/book", data)
        return self.pay_latest(c)

    def cfg_post(self, a, caps=None, windows=None, alert=85):
        import crowd
        data = {"alert_percent": alert}
        for s, _e, _w in crowd.SLOT_TEMPLATES:
            data[f"cap_{s}"] = (caps or {}).get(s, 60)
            f, u = (windows or {}).get(s, ("", ""))
            data[f"from_{s}"], data[f"until_{s}"] = f, u
        return self.post(a, "/admin/prasadam/config", data)


class PrasadamManagement(Extra):
    def test_capacity_prevents_overbooking(self):
        a = self.admin()
        self.cfg_post(a, caps={"10:00": 3})
        c1, c2, c3 = self.user(1), self.user(2), self.user(3)
        b1 = self.book_pay(c1, anna=True, visitors=2)
        self.assertEqual(self.booking_row(b1)["annaprasadam"], 1)
        n = self.book_pay(c2, anna=True, visitors=2)                     # 2 + 2 > 3: refused, no new booking
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0], 1)
        self.assertIsNotNone(n)
        b3 = self.book_pay(c2, anna=True, visitors=1)                    # exactly fills it
        self.assertEqual(self.booking_row(b3)["annaprasadam"], 1)
        self.post(c3, "/book", {"slot_id": self.slot_id(), "visitors": 1, "date": D, "annaprasadam": "1"})
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0], 2)
        b4 = self.book_pay(c3, anna=False, visitors=1)                   # declining prasadam always still works
        self.assertEqual(self.booking_row(b4)["annaprasadam"], 0)

    def test_stats_alerts_and_area(self):
        a = self.admin()
        self.cfg_post(a, caps={"10:00": 4}, alert=75)
        c1, c2 = self.user(1), self.user(2)
        b1 = self.book_pay(c1, anna=True, visitors=3)
        self.book_pay(c2, anna=False, visitors=2)
        j = a.get(f"/api/prasadam?date={D}").get_json()
        s = next(x for x in j["stats"] if x["start"] == "10:00")
        self.assertEqual((s["capacity"], s["reserved"], s["collected"], s["pending"]), (4, 3, 0, 3))
        self.assertEqual(s["status"], "approaching")
        self.assertTrue(any("10:00" in al["text"] or "10:00 am" in al["text"] for al in j["alerts"]))
        tok = self.booking_row(b1)["token"]
        st = self.staff()
        for cp in (E, A_IN):
            self.scan(st, tok, cp)
        j = a.get(f"/api/prasadam?date={D}").get_json()
        self.assertEqual(j["area"]["occupancy"], 3)                       # separate Annaprasadam-area occupancy
        self.assertEqual(next(x for x in j["stats"] if x["start"] == "10:00")["inside"], 3)
        self.scan(st, tok, A_OUT)
        j = a.get(f"/api/prasadam?date={D}").get_json()
        s = next(x for x in j["stats"] if x["start"] == "10:00")
        self.assertEqual((s["collected"], s["pending"], s["inside"]), (3, 0, 0))
        self.assertEqual(j["totals"]["collected"], 3)
        self.assertEqual(j["area"]["occupancy"], 0)
        self.assertEqual(a.get("/admin/prasadam").status_code, 200)

    def test_full_alert_and_duplicate_collection(self):
        a = self.admin()
        self.cfg_post(a, caps={"10:00": 2})
        c = self.user(1)
        bid = self.book_pay(c, anna=True, visitors=2)
        j = a.get(f"/api/prasadam?date={D}").get_json()
        self.assertEqual(next(x for x in j["stats"] if x["start"] == "10:00")["status"], "full")
        tok, st = self.booking_row(bid)["token"], self.staff()
        for cp in (E, A_IN, A_OUT):
            self.assertEqual(self.code(st, tok, cp), (200, "MOVED") if cp != E else (200, "CHECKED_IN"))
        self.assertEqual(self.code(st, tok, A_OUT)[1], "DUPLICATE")       # cannot collect twice
        self.assertEqual(self.code(st, tok, A_IN)[1], "WRONG_ORDER")       # and cannot re-enter the area either

    def test_collection_window_enforced(self):
        a = self.admin()
        self.cfg_post(a, windows={"10:00": ("10:00", "11:00")})
        c = self.user(1)
        bid = self.book_pay(c, anna=True)
        tok, st = self.booking_row(bid)["token"], self.staff()
        self.scan(st, tok, E)
        self.assertEqual(self.code(st, tok, A_IN), (409, "OUTSIDE_COLLECTION_TIME"))      # 9:00 is too early
        self.clock[0] = datetime(2026, 11, 13, 10, 30)
        self.assertEqual(self.code(st, tok, A_IN), (200, "MOVED"))
        self.clock[0] = datetime(2026, 11, 13, 11, 30)                    # leaving is fine after the window
        self.assertEqual(self.code(st, tok, A_OUT), (200, "MOVED"))

    def test_only_valid_bookings_collect(self):
        c = self.user(1)
        bid = self.book_pay(c, anna=True)
        tok, st = self.booking_row(bid)["token"], self.staff()
        self.assertEqual(self.code(st, tok, A_IN)[1], "NOT_ENTERED")      # not checked in
        c2 = self.user(2)
        self.post(c2, "/book", {"slot_id": self.slot_id(), "visitors": 1, "date": D, "annaprasadam": "1"})   # unpaid
        with self.db() as db:
            tok2 = db.execute("SELECT token FROM bookings ORDER BY id DESC LIMIT 1").fetchone()[0]
        self.assertEqual(self.code(st, tok2, A_IN)[1], "UNPAID")
        self.assertEqual(self.code(st, "x" * 20, A_IN)[1], "INVALID")

    def test_permissions_and_validation(self):
        d = self.register()
        self.assertEqual(d.get("/admin/prasadam").status_code, 403)
        st = self.staff()
        self.assertEqual(st.get("/admin/prasadam").status_code, 200)
        self.assertEqual(self.cfg_post(st).status_code, 403)              # staff may view, only admin edits
        a = self.admin()
        r = self.post(a, "/admin/prasadam/config", {"alert_percent": 85, "cap_10:00": -4, "from_10:00": "12:00", "until_10:00": "11:00"})
        self.assertEqual(r.status_code, 302)
        with self.db() as db:                                              # rejected as a whole: nothing changed
            self.assertEqual(db.execute("SELECT capacity FROM prasadam_config WHERE slot_start='10:00'").fetchone()[0], 60)

    def test_ticket_shows_selection(self):
        c = self.user(1)
        bid = self.book_pay(c, anna=True)
        self.assertIn("Included", c.get(f"/ticket/{bid}").get_data(as_text=True))
        self.assertIn("Annaprasadam", c.get(f"/pay/{bid}", follow_redirects=True).get_data(as_text=True))


class NoShowRelease(Extra):
    def test_release_after_grace_frees_places(self):
        c = self.user(1)
        bid = self.book_pay(c, visitors=3)
        self.clock[0] = datetime(2026, 11, 13, 10, 29)
        c.get("/dashboard")
        self.assertEqual(self.status(bid)["status"], "confirmed")          # still inside the grace period (slot start + 30)
        self.clock[0] = datetime(2026, 11, 13, 10, 31)
        c.get("/forecast")                                                 # any page load triggers the release
        st = self.status(bid)
        self.assertEqual((st["status"], st["release_reason"]), ("cancelled", "no_show"))
        self.assertTrue(st["released_at"])
        rows = self.app.test_client().get("/api/forecast").get_json()["slots"]
        self.assertEqual(next(s for s in rows if s["start"] == "10:00")["remaining"], 60)   # capacity back at once

    def test_checked_in_never_released(self):
        c = self.user(1)
        bid = self.book_pay(c)
        tok, st = self.booking_row(bid)["token"], self.staff()
        self.clock[0] = datetime(2026, 11, 13, 10, 10)
        self.assertEqual(self.code(st, tok, E)[1], "CHECKED_IN")
        self.clock[0] = datetime(2026, 11, 13, 11, 45)
        c.get("/dashboard")
        self.admin().post("/admin/noshow/run", data={"csrf_token": "x"})
        self.assertEqual(self.status(bid)["status"], "confirmed")
        with self.db() as db:
            self.assertEqual(noshow.release_overdue(db, self.clock[0]), [])

    def test_late_arrival_after_release_is_refused(self):
        c = self.user(1)
        bid = self.book_pay(c)
        tok, st = self.booking_row(bid)["token"], self.staff()
        self.clock[0] = datetime(2026, 11, 13, 10, 40)
        r = self.scan(st, tok, E)                                          # the scan itself runs the release first
        self.assertEqual(r.get_json()["code"], "RELEASED")
        self.assertEqual(self.status(bid)["release_reason"], "no_show")
        self.assertEqual(self.code(st, tok, A_IN)[1], "RELEASED")

    def test_grace_period_configurable_and_switch(self):
        a = self.admin()
        self.post(a, "/admin/noshow/settings", {"grace_minutes": 10, "offer_minutes": 30, "auto_release": "1"})
        c = self.user(1)
        bid = self.book_pay(c)
        self.clock[0] = datetime(2026, 11, 13, 10, 11)
        c.get("/forecast")
        self.assertEqual(self.status(bid)["release_reason"], "no_show")
        c2 = self.user(2)
        b2 = self.book_pay(c2, start="12:00")
        self.post(a, "/admin/noshow/settings", {"grace_minutes": 10, "offer_minutes": 30})   # auto release off
        self.clock[0] = datetime(2026, 11, 13, 12, 40)
        c2.get("/forecast")
        self.assertEqual(self.status(b2)["status"], "confirmed")
        self.post(a, "/admin/noshow/settings", {"grace_minutes": 2, "offer_minutes": 30})    # invalid
        with self.db() as db:
            self.assertEqual(noshow.settings(db)["grace_minutes"], 10)

    def test_booking_made_after_slot_start_is_not_released_instantly(self):
        self.clock[0] = datetime(2026, 11, 13, 10, 45)                     # slot 10:00 already running
        c = self.user(1)
        bid = self.book_pay(c)
        c.get("/forecast")
        self.assertEqual(self.status(bid)["status"], "confirmed")
        self.clock[0] = datetime(2026, 11, 13, 11, 20)                     # confirmed 10:45 + 30 min = 11:15
        c.get("/forecast")
        self.assertEqual(self.status(bid)["release_reason"], "no_show")

    def test_trends_use_real_records(self):
        c = self.user(1)
        b1 = self.book_pay(c, visitors=1)
        c2 = self.user(2)
        b2 = self.book_pay(c2, visitors=2)
        st = self.staff()
        self.scan(st, self.booking_row(b1)["token"], E)
        self.clock[0] = datetime(2026, 11, 13, 13, 0)                       # slot over: b2 never came
        c.get("/forecast")
        with self.db() as db:
            p = noshow.analyse(db, self.clock[0])
        self.assertEqual((p["resolved"], p["no_shows"]), (2, 1))
        self.assertFalse(p["ready"])                                        # far too little history to estimate
        self.assertIsNone(noshow.predict(p, D, "10:00", 2, "2026-11-13 09:00:00"))
        a = self.admin()
        self.assertEqual(a.get("/admin/noshow").status_code, 200)
        self.assertEqual(a.get("/api/noshow").status_code, 200)

    def test_prediction_when_history_is_enough(self):
        with self.db() as db:
            db.execute("INSERT INTO users (name,email,password_hash,role,created_at) VALUES ('u','u@x.io','x','devotee','2026-01-01 00:00:00')")
            for i in range(40):
                d = (date(2026, 10, 1) + timedelta(days=i)).isoformat()
                db.execute("INSERT OR IGNORE INTO slots (slot_date,start_time,end_time,capacity) VALUES (?,?,?,60)", (d, "10:00", "12:00"))
                sid = db.execute("SELECT id FROM slots WHERE slot_date=? AND start_time='10:00'", (d,)).fetchone()[0]
                cur = db.execute("INSERT INTO bookings (user_id,slot_id,visitors,status,token,created_at,confirmed_at) VALUES (2,?,2,'confirmed',?,?,?)",
                                 (sid, f"tok{i:020d}", d + " 08:00:00", d + " 08:00:00"))
                if i % 4:                                                   # 3 in 4 arrive
                    db.execute("INSERT INTO checkins (booking_id,staff_id,checked_in_at) VALUES (?,2,?)", (cur.lastrowid, d + " 10:05:00"))
            p = noshow.analyse(db, datetime(2026, 12, 1))
        self.assertTrue(p["ready"])
        self.assertAlmostEqual(p["rate"], 0.25, places=2)
        v = noshow.predict(p, "2026-12-05", "10:00", 2, "2026-12-05 08:00:00")
        self.assertTrue(0.1 < v < 0.5)


class WaitingList(Extra):
    def setUp(self):
        super().setUp()
        self.slot_id()
        self.set_slot_capacity("10:00", 2)

    def entries(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM waitlist ORDER BY id")]

    def join(self, c, visitors=2, anna=False):
        data = {"waitlist_slot": self.slot_id(), "visitors": visitors, "date": D}
        if anna:
            data["annaprasadam"] = "1"
        return self.post(c, "/waitlist/join", data)

    def test_join_only_when_full_then_offer_on_cancel(self):
        a, b, c3 = self.user(1), self.user(2), self.user(3)
        self.assertEqual(self.join(b).status_code, 302)
        self.assertEqual(self.entries(), [])                                # room exists: refused
        bid = self.book_pay(a, visitors=2)
        self.join(b)
        self.assertEqual([e["status"] for e in self.entries()], ["waiting"])
        self.assertIn("full", a.get(f"/book?date={D}").get_data(as_text=True).lower())
        self.assertIn("Join waiting list", b.get(f"/book?date={D}").get_data(as_text=True))
        self.assertIn("number 1", b.get("/dashboard").get_data(as_text=True))
        self.post(a, f"/booking/{bid}/cancel")                             # cancellation offers the places immediately
        e = self.entries()[0]
        self.assertEqual(e["status"], "offered")
        offer = self.booking_row(e["booking_id"])
        with self.db() as db:
            self.assertEqual(db.execute("SELECT user_id FROM bookings WHERE id=?", (e["booking_id"],)).fetchone()[0], e["user_id"])
        self.assertEqual(offer["status"], "pending_payment")
        self.post(c3, "/book", {"slot_id": self.slot_id(), "visitors": 1, "date": D})          # held places cannot be taken
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM bookings WHERE user_id=5").fetchone()[0], 0)   # c3 (admin=1, staff=2, devotees from 3)
        page = b.get("/dashboard").get_data(as_text=True)
        self.assertIn("A place opened up", page)
        self.post(b, f"/pay/{e['booking_id']}")
        self.assertEqual(self.booking_row(e["booking_id"])["status"], "confirmed")
        b.get("/forecast")
        self.assertEqual(self.entries()[0]["status"], "confirmed")

    def test_fifo_and_skip_group_that_does_not_fit(self):
        self.set_slot_capacity("10:00", 3)
        a, e, b, c, d = self.user(1), self.user(2), self.user(3), self.user(4), self.user(5)
        self.book_pay(a, visitors=2)
        eb = self.book_pay(e, visitors=1)                                  # slot is now full (3 of 3)
        self.join(b, visitors=2)
        self.join(c, visitors=1)
        self.join(d, visitors=1)
        self.post(e, f"/booking/{eb}/cancel")                              # one place frees: b (2) does not fit, c (1) is next in line
        self.assertEqual([x["status"] for x in self.entries()], ["waiting", "offered", "waiting"])

    def test_offer_expires_and_passes_on(self):
        a, b, c = self.user(1), self.user(2), self.user(3)
        bid = self.book_pay(a, visitors=2)
        self.join(b)
        self.join(c)
        self.post(a, f"/booking/{bid}/cancel")
        self.assertEqual([e["status"] for e in self.entries()], ["offered", "waiting"])
        self.clock[0] += timedelta(minutes=appmod_hold() + 1)               # past the normal 10 min hold: offer still alive
        b.get("/forecast")
        self.assertEqual(self.entries()[0]["status"], "offered")
        self.clock[0] += timedelta(minutes=30)                              # past the offer time
        b.get("/forecast")
        self.assertEqual([e["status"] for e in self.entries()], ["expired", "offered"])
        self.assertEqual(self.booking_row(self.entries()[0]["booking_id"])["status"], "expired")

    def test_decline_passes_place_on_and_release_feeds_queue(self):
        a, b, c = self.user(1), self.user(2), self.user(3)
        bid = self.book_pay(a, visitors=2)
        self.join(b)
        self.clock[0] = datetime(2026, 11, 13, 10, 31)                      # a never arrives: released, b is offered
        a.get("/forecast")
        self.assertEqual(self.status(bid)["release_reason"], "no_show")
        e = self.entries()[0]
        self.assertEqual(e["status"], "offered")
        self.join(c)                                                        # slot is held for b: c queues
        self.post(b, f"/waitlist/{e['id']}/leave")
        self.assertEqual([x["status"] for x in self.entries()], ["left", "offered"])

    def test_anna_downgraded_when_prasadam_full(self):
        a, b = self.user(1), self.user(2)
        self.cfg_post(self.admin(), caps={"10:00": 0})
        bid = self.book_pay(a, visitors=2)
        self.join(b, anna=True)
        self.post(a, f"/booking/{bid}/cancel")
        e = self.entries()[0]
        self.assertEqual(self.booking_row(e["booking_id"])["annaprasadam"], 0)


def appmod_hold():
    return tw.appmod.HOLD_MINUTES


class Forecast(Extra):
    def test_ml_forecast_14_days_labelled_simulated(self):
        c = self.app.test_client()
        j = c.get("/api/forecast/ml").get_json()
        self.assertEqual(len(j["days"]), 14)
        self.assertEqual(j["model"]["mode"], "simulated")
        self.assertIn("SIMULATED", j["model"]["statement"])
        self.assertNotIn("real historical", j["disclaimer"].lower().replace("no real", ""))
        for d in j["days"]:
            self.assertIn(d["category"], ("Low", "Moderate", "High"))
            self.assertTrue(0 <= d["predicted"] <= 420)
            self.assertTrue(d["low"] <= d["predicted"] <= d["high"])
        page = c.get("/forecast").get_data(as_text=True)
        self.assertIn("Predicted footfall, next 14 days", page)
        self.assertIn("Trained only on SIMULATED data", page)
        self.assertEqual(c.get("/api/forecast").status_code, 200)           # the original slot API is untouched

    def test_model_learns_weekday_and_festival_effects(self):
        with self.db() as db:
            m = ml.train(db, tw.START.date(), 420)
            f = {x["name"]: x["effect"] for x in ml.factor_table(m)}
        self.assertGreater(f["wd_1"], 40)                                    # Tuesday busier than Monday
        self.assertGreater(f["wd_6"], f["wd_2"])
        self.assertGreater(f["festival_level"], 0)
        self.assertGreater(f["purnima"], 0)
        self.assertLess(m["holdout"]["mae"], m["holdout"]["baseline_mae"])   # beats guessing the average

    def test_bookings_raise_the_forecast_and_floor(self):
        c = self.user(1)
        with self.db() as db:
            base = ml.forecast(db, tw.START.date(), 420)["days"][3]
        sid = self.slot_id(day=tw.START.date() + timedelta(days=3))
        for i in range(10):
            cc = self.user(10 + i)
            self.post(cc, "/book", {"slot_id": sid, "visitors": 6, "date": (tw.START.date() + timedelta(days=3)).isoformat()})
            self.pay_latest(cc)
        with self.db() as db:
            now = ml.forecast(db, tw.START.date(), 420)["days"][3]
        self.assertEqual(now["booked"], 60)
        self.assertGreater(now["predicted"], base["predicted"])
        self.assertGreaterEqual(now["predicted"], 60 * (1 - 0.13))

    def add_real_day(self, db, day, visitors):
        db.execute("INSERT OR IGNORE INTO slots (slot_date,start_time,end_time,capacity) VALUES (?,?,?,60)", (day, "10:00", "12:00"))
        sid = db.execute("SELECT id FROM slots WHERE slot_date=? AND start_time='10:00'", (day,)).fetchone()[0]
        left = visitors
        while left > 0:                                                     # bookings hold at most 6 visitors
            v = min(6, left)
            left -= v
            n = db.execute("SELECT COUNT(*) FROM bookings").fetchone()[0]
            cur = db.execute("INSERT INTO bookings (user_id,slot_id,visitors,status,token,created_at,confirmed_at) VALUES (2,?,?,'confirmed',?,?,?)",
                             (sid, v, f"real{n:019d}", day + " 06:00:00", day + " 06:00:00"))
            db.execute("INSERT INTO checkins (booking_id,staff_id,checked_in_at) VALUES (?,2,?)", (cur.lastrowid, day + " 10:05:00"))

    def test_actual_records_improve_model_and_modes(self):
        today = tw.START.date()
        self.app.test_client().get("/")
        with self.db() as db:
            self.assertEqual(ml.train(db, today, 420)["mode"], "simulated")
            for i in range(1, 6):
                self.add_real_day(db, (today - timedelta(days=i)).isoformat(), 5 * i)
            m = ml.train(db, today, 420)
            self.assertEqual((m["mode"], m["n_real_days"]), ("mixed", 5))
            self.assertIn("5 real recorded day", ml.data_statement(m))
            self.assertIn("SIMULATED", ml.data_statement(m))
            for i in range(6, 70):
                self.add_real_day(db, (today - timedelta(days=i)).isoformat(), 40 + (i % 7) * 10)
            m = ml.train(db, today, 420)
            self.assertEqual((m["mode"], m["n_sim_days"]), ("actual", 0))
            self.assertNotIn("SIMULATED", ml.data_statement(m).replace("No simulated", ""))
            self.assertEqual(len(ml.real_attendance(db, today)), 69)

    def test_accuracy_dashboard_actual_vs_simulated(self):
        today = tw.START.date()
        c = self.app.test_client()
        c.get("/")
        a, st, dev = self.admin(), self.staff(), self.register()
        self.assertEqual(dev.get("/admin/forecast-accuracy").status_code, 403)
        self.assertEqual(c.get("/api/forecast/accuracy").status_code, 302)
        self.assertEqual(st.get("/admin/forecast-accuracy").status_code, 200)
        j = st.get("/api/forecast/accuracy").get_json()
        self.assertIsNone(j["summary"])
        self.assertEqual(j["counts"], {"actual": 0, "simulated": 0})
        self.post(a, "/admin/forecast/simulated", {"action": "load"})
        j = st.get("/api/forecast/accuracy?source=simulated").get_json()
        self.assertEqual(j["source"], "simulated")
        self.assertEqual(j["summary"]["days"], 60)
        self.assertTrue(all(r["source"] == "simulated" for r in j["daily"]))
        self.assertTrue(j["weekly"] and j["monthly"])
        self.assertEqual(j["recorded_days"]["actual"], 0)
        self.assertEqual(st.get("/api/forecast/accuracy").get_json()["source"], "simulated")      # auto: only simulated exists
        self.assertEqual(self.post(st, "/admin/forecast/simulated", {"action": "load"}).status_code, 403)
        # a real day with a logged forecast shows up as ACTUAL, separate from the simulated ones
        with self.db() as db:
            y = (today - timedelta(days=1)).isoformat()
            self.add_real_day(db, y, 100)
            db.execute("""INSERT INTO footfall_predictions (target_day,made_on,lead_days,predicted,low,high,category,data_mode,simulated,created_at)
                          VALUES (?,?,1,120,90,150,'Low','simulated',0,'2026-11-11 10:00:00')""", (y, (today - timedelta(days=2)).isoformat()))
        j = st.get("/api/forecast/accuracy").get_json()
        self.assertEqual(j["source"], "actual")
        self.assertEqual(j["summary"]["days"], 1)
        r = j["daily"][0]
        self.assertEqual((r["predicted"], r["actual"], r["error"], r["pct_error"], r["source"]), (120, 100, 20, 20.0, "actual"))
        self.assertEqual(r["model_trained_on"], "simulated")
        self.assertEqual(j["recorded_days"]["actual"], 1)
        self.post(a, "/admin/forecast/simulated", {"action": "remove"})                          # real data untouched
        j = st.get("/api/forecast/accuracy?source=simulated").get_json()
        self.assertIsNone(j["summary"])
        self.assertEqual(st.get("/api/forecast/accuracy?source=actual").get_json()["summary"]["days"], 1)
        for page in ("/admin/forecast-accuracy", "/admin/forecast-accuracy?source=simulated&lead=7"):
            self.assertEqual(a.get(page).status_code, 200)

    def test_forecast_is_logged_and_frozen_per_day(self):
        self.app.test_client().get("/")
        with self.db() as db:
            rows = db.execute("SELECT target_day, lead_days, data_mode, simulated FROM footfall_predictions").fetchall()
        self.assertEqual(len(rows), 14)
        self.assertTrue(all(r["data_mode"] == "simulated" and r["simulated"] == 0 for r in rows))
        self.app.test_client().get("/")                                      # same hour: not written again
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM footfall_predictions").fetchone()[0], 14)


class OldBehaviourKept(Extra):
    def test_rule_based_estimate_still_there(self):
        import crowd
        self.assertEqual(crowd.estimate(date(2026, 11, 16), 2, 0, 0, 60)["category"], "Low")
        c = self.app.test_client()
        page = c.get("/forecast").get_data(as_text=True)
        self.assertIn("How the estimate works", page)
        self.assertIn("Recorded load", page)

    def test_schema_upgrade_of_old_database(self):
        import sqlite3
        p = os.path.join(self.tmp.name, "old.db")
        con = sqlite3.connect(p)
        con.execute("""CREATE TABLE bookings (id INTEGER PRIMARY KEY, user_id INT, slot_id INT, visitors INT, status TEXT, token TEXT,
                       created_at TEXT, confirmed_at TEXT, cancelled_at TEXT)""")
        con.commit()
        con.close()
        import db as dbm
        dbm.init_db(p, tw.START)
        c = dbm.connect(p)
        cols = {r["name"] for r in c.execute("PRAGMA table_info(bookings)")}
        self.assertTrue({"annaprasadam", "prasadam_collected_at", "released_at", "release_reason"} <= cols)


if __name__ == "__main__":
    unittest.main()
