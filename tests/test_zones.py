"""Tests for zone-based crowd management: movements, occupancy, capacity, alerts and entry control."""
import os
import re
import sys
import threading
import unittest
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_workflow as tw       # noqa: E402  (re-uses its app/clock/login helpers)
import zones                     # noqa: E402
import app as appmod             # noqa: E402


class ZBase(tw.Base):
    _n = 0

    def make_group(self, visitors=2, start="10:00", anna=False):
        """A devotee with a paid booking for today. Returns the booking token."""
        ZBase._n += 1
        c = self.register(f"Devotee {ZBase._n}", f"d{ZBase._n}_{id(self)}@example.com")
        sid = self.slot_id(start=start)
        if anna:                                   # Annaprasadam selected at booking
            self.post(c, "/book", {"slot_id": sid, "visitors": visitors, "date": tw.START.date().isoformat(), "annaprasadam": "1"})
        else:
            self.book(c, sid, visitors)
        with self.db() as db:
            bid = db.execute("SELECT MAX(id) FROM bookings").fetchone()[0]
        self.post(c, f"/pay/{bid}")
        return self.booking_row(bid)["token"], bid

    def scan(self, c, token, cp=None, act="checkin"):
        body = {"token": token}
        if cp is not None:
            body["checkpoint"] = cp
        return c.post(f"/admin/verify/{'checkin' if act == 'checkin' else 'lookup'}", json=body,
                      headers={"X-CSRF-Token": self.token(c)})

    def snap(self, c=None):
        return (c or self.app.test_client()).get("/api/zones").get_json()

    def occ(self):
        return {z["key"]: z["occupancy"] for z in self.snap()["zones"]}

    def control(self, c, path, body, headers=True):
        h = {"X-CSRF-Token": self.token(c)} if headers else {}
        return c.post(f"/admin/zones/{path}", json=body, headers=h)

    def assert_consistent(self):
        o = self.occ()
        self.assertTrue(all(v >= 0 for v in o.values()), o)
        with self.db() as db:
            inside = db.execute("SELECT COALESCE(SUM(visitors),0) FROM zone_presence WHERE zone_key != 'departed'").fetchone()[0]
        self.assertEqual(sum(o.values()), inside)

    def walk(self, c, token, route):
        for cp in route:
            r = self.scan(c, token, cp)
            self.assertEqual(r.status_code, 200, (cp, r.get_json()))
            self.assertEqual(r.get_json()["code"], "CHECKED_IN" if cp == "entrance" else "MOVED")


class Movements(ZBase):
    def test_seed_and_public_snapshot(self):
        j = self.snap()
        self.assertEqual([z["name"] for z in j["zones"]],
                         ["Main Entrance", "Queue Area", "Darshan Area", "Annaprasadam Area", "Main Exit"])
        self.assertTrue(all(z["occupancy"] == 0 and z["level"] == "low" for z in j["zones"]))
        self.assertEqual(j["entry"]["mode"], "open")
        self.assertIn("not official attendance", j["disclaimer"])
        self.assertNotIn("events", j)                         # the movement log is for staff only

    def test_full_route_updates_occupancy_at_every_step(self):
        s = self.staff(); token, bid = self.make_group(3, anna=True)
        expect = [("entrance", "entrance"), ("queue", "queue"), ("darshan", "darshan"),
                  ("annaprasadam", "annaprasadam"), ("annaprasadam_out", "exit")]   # Checkpoint 3 moves the group to the exit zone
        for cp, zone in expect:
            self.walk(s, token, [cp])
            o = self.occ()
            self.assertEqual(o[zone], 3)
            self.assertEqual(sum(o.values()), 3)               # the group is in exactly one zone
            self.assert_consistent()
        r = self.scan(s, token, "departed")
        self.assertEqual(r.get_json()["code"], "MOVED")
        self.assertEqual(sum(self.occ().values()), 0)
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM zone_events WHERE booking_id=?", (bid,)).fetchone()[0], 6)
            self.assertEqual(db.execute("SELECT zone_key FROM zone_presence WHERE booking_id=?", (bid,)).fetchone()[0], "departed")
        ev = self.snap(s)["events"]
        self.assertEqual(len(ev), 6)
        self.assertEqual(ev[0]["to_zone"], "departed")

    def test_original_checkin_without_a_checkpoint_still_works_and_counts_in_the_entrance(self):
        s = self.staff(); token, bid = self.make_group(2)
        r = self.scan(s, token)                                # no 'checkpoint' field, exactly like before
        self.assertEqual((r.status_code, r.get_json()["code"]), (200, "CHECKED_IN"))
        self.assertEqual(r.get_json()["zone"]["name"], "Main Entrance")
        self.assertEqual(self.occ()["entrance"], 2)
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checkins WHERE booking_id=?", (bid,)).fetchone()[0], 1)
        self.assertEqual(self.scan(s, token).get_json()["code"], "ALREADY_USED")

    def test_annaprasadam_can_be_skipped(self):
        s = self.staff(); token, _ = self.make_group(2)
        self.walk(s, token, ["entrance", "queue", "darshan", "exit"])
        self.assertEqual(self.occ()["exit"], 2)

    def test_rules_duplicates_order_and_not_entered(self):
        s = self.staff(); token, _ = self.make_group(2)
        j = self.scan(s, token, "queue", "lookup").get_json()
        self.assertEqual((j["code"], j["can_check_in"]), ("NOT_ENTERED", False))
        r = self.scan(s, token, "queue")
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "NOT_ENTERED"))
        self.assertEqual(sum(self.occ().values()), 0)
        self.walk(s, token, ["entrance", "queue"])
        r = self.scan(s, token, "queue")                       # same checkpoint twice
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "DUPLICATE"))
        self.walk(s, token, ["darshan"])
        r = self.scan(s, token, "queue")                       # going backwards
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "WRONG_ORDER"))
        self.assertEqual(self.occ(), {"entrance": 0, "queue": 0, "darshan": 2, "annaprasadam": 0, "exit": 0})
        self.walk(s, token, ["departed"])
        for cp in ("exit", "darshan", "departed"):
            self.assertEqual(self.scan(s, token, cp).get_json()["code"], "ALREADY_LEFT")
        self.assertEqual(self.scan(s, token, "nowhere").status_code, 400)
        self.assert_consistent()

    def test_unpaid_cancelled_and_invalid_tickets_never_move(self):
        s = self.staff()
        c = self.register("Unpaid One", "unpaid@example.com")
        self.book(c, self.slot_id(start="12:00"), 1)
        with self.db() as db:
            bid = db.execute("SELECT MAX(id) FROM bookings").fetchone()[0]
        tok = self.booking_row(bid)["token"]
        self.assertEqual(self.scan(s, tok, "queue").get_json()["code"], "UNPAID")
        token2, bid2 = self.make_group(1, "16:30")
        self.post(self.login(f"d{ZBase._n}_{id(self)}@example.com", "Darshan123"), f"/booking/{bid2}/cancel")
        self.assertEqual(self.scan(s, token2, "queue").get_json()["code"], "CANCELLED")
        self.assertEqual(self.scan(s, "Z" * 24, "queue").get_json()["code"], "INVALID")
        self.assertEqual(sum(self.occ().values()), 0)

    def test_two_staff_scanning_the_same_ticket_at_once_record_one_movement(self):
        token, _ = self.make_group(2)
        s1, s2 = self.staff(), self.staff()
        self.walk(s1, token, ["entrance"])
        out = []
        def go(c): out.append(self.scan(c, token, "queue").get_json()["code"])
        ts = [threading.Thread(target=go, args=(c,)) for c in (s1, s2)]
        [t.start() for t in ts]; [t.join() for t in ts]
        self.assertEqual(sorted(out), ["DUPLICATE", "MOVED"])
        self.assertEqual(self.occ()["queue"], 2)
        self.assert_consistent()

    def test_database_refuses_a_duplicate_event(self):
        import sqlite3
        token, bid = self.make_group(1)
        self.walk(self.staff(), token, ["entrance"])
        with self.db() as db:
            with self.assertRaises(sqlite3.IntegrityError):
                zones.record_movement(db, bid, 1, "entrance", 1, tw.START)


class CapacityAndAlerts(ZBase):
    def test_zone_capacity_is_enforced_and_alerts_open_and_close(self):
        a, s = self.admin(), self.staff()
        self.assertTrue(self.control(a, "capacity", {"zone": "darshan", "capacity": 7}).get_json()["ok"])
        ta, _ = self.make_group(6, "10:00", anna=True); tb, _ = self.make_group(2, "12:00"); tc, _ = self.make_group(1, "16:30")
        for t in (ta, tb, tc):
            self.walk(s, t, ["entrance", "queue"])
        self.walk(s, ta, ["darshan"])                          # 6 of 7 = 86%
        z = {x["key"]: x for x in self.snap()["zones"]}["darshan"]
        self.assertEqual((z["level"], z["status"]), ("high", "approaching"))
        j = self.snap()
        self.assertEqual([x["level"] for x in j["alerts"]], ["approaching"])
        reco = [r for r in j["recommendations"] if r["zone"] == "darshan"][0]
        self.assertIn("Hold groups in the Queue Area", reco["text"])
        self.assertIn("most room", reco["text"])
        self.assertIn("busy right now", reco["devotee_tip"])
        r = self.scan(s, tb, "darshan")                        # 6 + 2 > 7
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "ZONE_FULL"))
        self.assertEqual(self.scan(s, tb, "darshan", "lookup").get_json()["code"], "ZONE_FULL")
        self.assertEqual(self.occ()["darshan"], 6)
        self.assertEqual(self.occ()["queue"], 3)               # the blocked group is still waiting in the queue
        self.assertEqual(self.scan(s, tc, "darshan").get_json()["code"], "MOVED")   # exactly full: 7 of 7
        j = self.snap()
        self.assertEqual([x["level"] for x in j["alerts"]], ["full"])
        self.assertEqual(j["recommendations"][0]["severity"], "critical")
        self.walk(s, ta, ["annaprasadam"])                     # room again
        j = self.snap()
        self.assertEqual(j["alerts"], [])
        self.assertEqual({a["level"] for a in j["recent_alerts"]}, {"approaching", "full"})
        self.assertEqual(self.scan(s, tb, "darshan").get_json()["code"], "MOVED")
        self.assert_consistent()

    def test_lowering_capacity_below_occupancy_raises_an_alert(self):
        a, s = self.admin(), self.staff(); t, _ = self.make_group(4)
        self.walk(s, t, ["entrance"])
        self.control(a, "capacity", {"zone": "entrance", "capacity": 3})
        z = self.snap()["zones"][0]
        self.assertEqual((z["occupancy"], z["status"], z["percent"] > 100), (4, "full", True))
        self.assertEqual(self.snap()["alerts"][0]["zone_key"], "entrance")

    def test_main_entrance_capacity_blocks_check_in(self):
        a, s = self.admin(), self.staff()
        self.control(a, "capacity", {"zone": "entrance", "capacity": 3})
        t1, _ = self.make_group(2, "10:00"); t2, b2 = self.make_group(2, "12:00"); t3, _ = self.make_group(1, "16:30")
        self.walk(s, t1, ["entrance"])
        self.assertEqual(self.scan(s, t2, None, "lookup").get_json()["code"], "ZONE_FULL")
        r = self.scan(s, t2)
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "ZONE_FULL"))
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checkins WHERE booking_id=?", (b2,)).fetchone()[0], 0)
        self.walk(s, t3, ["entrance"])                         # 2 + 1 = 3 fits exactly
        self.walk(s, t1, ["queue"])                            # people move on, the entrance has room
        self.assertEqual(self.scan(s, t2).get_json()["code"], "CHECKED_IN")

    def test_levels_follow_the_thresholds(self):
        self.assertEqual([zones.level_for(p) for p in (0, 59.9, 60, 84.9, 85, 100, 140)],
                         ["low", "low", "moderate", "moderate", "high", "high", "high"])


class EntryControl(ZBase):
    def test_pause_blocks_entry_until_reopened(self):
        a, s = self.admin(), self.staff(); t, bid = self.make_group(2)
        j = self.control(a, "entry", {"mode": "pause", "note": "Rathotsava procession passing"}).get_json()
        self.assertEqual(j["snapshot"]["entry"]["label"], "Paused")
        self.assertEqual(self.scan(s, t, None, "lookup").get_json()["code"], "ENTRY_PAUSED")
        r = self.scan(s, t)
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "ENTRY_PAUSED"))
        self.assertIn("Rathotsava", r.get_json()["message"])
        with self.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM checkins WHERE booking_id=?", (bid,)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM zone_events").fetchone()[0], 0)
        self.walk(s, t, [])                                    # nothing recorded
        self.control(a, "entry", {"mode": "open"})
        self.assertEqual(self.scan(s, t).get_json()["code"], "CHECKED_IN")

    def test_pause_does_not_stop_people_already_inside_from_moving_on(self):
        a, s = self.admin(), self.staff(); t, _ = self.make_group(2)
        self.walk(s, t, ["entrance"])
        self.control(a, "entry", {"mode": "pause"})
        self.walk(s, t, ["queue", "darshan"])

    def test_delay_reopens_by_itself(self):
        a, s = self.admin(), self.staff(); t, _ = self.make_group(2)
        self.control(a, "entry", {"mode": "delay", "minutes": 5})
        r = self.scan(s, t)
        self.assertEqual(r.get_json()["code"], "ENTRY_DELAYED"); self.assertIn("reopens automatically in 5 min", r.get_json()["message"])
        self.clock[0] += timedelta(minutes=4, seconds=30)
        self.assertEqual(self.snap()["entry"]["remaining_seconds"], 30)
        self.assertEqual(self.scan(s, t).get_json()["code"], "ENTRY_DELAYED")
        self.clock[0] += timedelta(minutes=1)
        self.assertEqual(self.snap()["entry"]["mode"], "open")
        self.assertEqual(self.scan(s, t).get_json()["code"], "CHECKED_IN")

    def test_slow_limits_people_per_five_minutes(self):
        a, s = self.admin(), self.staff()
        self.control(a, "entry", {"mode": "slow", "slow_limit": 3})
        t1, _ = self.make_group(2, "10:00"); t2, _ = self.make_group(2, "12:00"); t3, _ = self.make_group(6, "16:30")
        self.assertEqual(self.scan(s, t1).get_json()["code"], "CHECKED_IN")
        r = self.scan(s, t2)
        self.assertEqual((r.status_code, r.get_json()["code"]), (409, "ENTRY_SLOWED"))
        self.assertIn("about 5 min", r.get_json()["message"])
        self.clock[0] += timedelta(minutes=5, seconds=5)
        self.assertEqual(self.scan(s, t2).get_json()["code"], "CHECKED_IN")
        self.clock[0] += timedelta(minutes=6)
        self.assertEqual(self.scan(s, t3).get_json()["code"], "CHECKED_IN")      # a group bigger than the limit still gets in when nobody else was admitted

    def test_validation(self):
        a = self.admin()
        for body in ({"mode": "stop"}, {"mode": "delay", "minutes": 0}, {"mode": "delay", "minutes": 181},
                     {"mode": "delay", "minutes": "x"}, {"mode": "slow", "slow_limit": 0}, {"mode": "slow", "slow_limit": 501}):
            r = self.control(a, "entry", body)
            self.assertEqual((r.status_code, r.get_json()["ok"]), (400, False), body)
        for body in ({"zone": "darshan", "capacity": 0}, {"zone": "darshan", "capacity": 5001}, {"zone": "darshan", "capacity": "x"},
                     {"zone": "moon", "capacity": 10}):
            self.assertEqual(self.control(a, "capacity", body).status_code, 400, body)
        self.assertEqual(self.control(a, "clear", {"zone": "moon"}).status_code, 400)
        self.assertEqual(self.snap()["entry"]["mode"], "open")

    def test_controls_are_admin_only_and_csrf_protected(self):
        staff, dev = self.staff(), self.register("Plain Devotee", "plain@example.com")
        anon = self.app.test_client()
        for c, want in ((staff, 403), (dev, 403), (anon, 401)):
            for path in ("entry", "capacity", "clear"):
                r = c.post(f"/admin/zones/{path}", json={"mode": "pause"}, headers={"X-CSRF-Token": self.token(c)})
                self.assertEqual(r.status_code, want, (path, want))
        a = self.admin()
        self.assertEqual(self.control(a, "entry", {"mode": "pause"}, headers=False).status_code, 400)       # no CSRF token
        self.assertEqual(self.snap()["entry"]["mode"], "open")


class Housekeeping(ZBase):
    def test_stale_groups_and_new_days_do_not_count(self):
        s = self.staff(); t, _ = self.make_group(2)
        self.walk(s, t, ["entrance", "queue", "darshan"])
        self.assertEqual(self.occ()["darshan"], 2)
        self.clock[0] += timedelta(hours=zones.STALE_HOURS, minutes=1)           # missed exit scan
        self.assertEqual(sum(self.occ().values()), 0)
        self.clock[0] += timedelta(days=1)
        self.assertEqual(sum(self.occ().values()), 0)

    def test_admin_can_clear_a_zone_or_everyone(self):
        a, s = self.admin(), self.staff()
        t1, _ = self.make_group(2, "10:00"); t2, _ = self.make_group(3, "12:00")
        self.walk(s, t1, ["entrance", "queue"]); self.walk(s, t2, ["entrance", "queue", "darshan"])
        j = self.control(a, "clear", {"zone": "queue"}).get_json()
        self.assertIn("Cleared 2 people", j["message"])
        self.assertEqual(self.occ()["queue"], 0); self.assertEqual(self.occ()["darshan"], 3)
        self.assertEqual(self.scan(s, t1, "darshan").get_json()["code"], "ALREADY_LEFT")
        self.control(a, "clear", {"zone": "all"})
        self.assertEqual(sum(self.occ().values()), 0)
        self.assertTrue(any(e["note"] == "cleared by admin" for e in self.snap(s)["events"]))
        self.assert_consistent()

    def test_trend_and_distribution(self):
        s = self.staff(); t1, _ = self.make_group(2, "10:00"); t2, _ = self.make_group(3, "12:00")
        self.walk(s, t1, ["entrance"]); self.clock[0] += timedelta(minutes=12); self.walk(s, t2, ["entrance", "queue"])
        j = self.snap()
        self.assertEqual(j["trend"]["values"][-1], 5)
        self.assertEqual(j["trend"]["values"][0], 0)                                   # three hours back, nobody had arrived
        self.assertEqual(dict(zip(j["trend"]["labels"], j["trend"]["values"]))["09:00"], 2)   # first group walked in at 09:00
        self.assertEqual(j["total_inside"], 5)
        self.assertAlmostEqual(sum(d["share"] for d in j["distribution"]), 100, delta=0.2)

    def test_trend_ends_at_the_current_total_even_on_a_ten_minute_mark(self):
        s = self.staff(); t, _ = self.make_group(4)
        self.walk(s, t, ["entrance"])                          # clock is exactly 09:00, a sampling mark
        j = self.snap()
        self.assertEqual((j["trend"]["labels"][-1], j["trend"]["values"][-1]), ("09:00", 4))
        self.assertEqual(j["trend"]["values"][-1], j["total_inside"])

    def test_pages_and_navigation(self):
        anon, s, a = self.app.test_client(), self.staff(), self.admin()
        dev = self.register("Pages Devotee", "pages@example.com")
        live = anon.get("/live"); self.assertEqual(live.status_code, 200)
        self.assertIn("zbCards", live.get_data(as_text=True)); self.assertIn("Live crowd", live.get_data(as_text=True))
        self.assertNotIn("zbControls", live.get_data(as_text=True))
        self.assertEqual(anon.get("/admin/zones").status_code, 302)
        self.assertEqual(dev.get("/admin/zones").status_code, 403)
        sp = s.get("/admin/zones").get_data(as_text=True)
        self.assertNotIn("zbControls", sp); self.assertIn("Entry controls are for admins", sp)
        self.assertIn("zbControls", a.get("/admin/zones").get_data(as_text=True))
        vp = s.get("/admin/verify").get_data(as_text=True)
        self.assertEqual(len(re.findall(r'<option value="', vp.split('id="checkpoint"')[1].split("</select>")[0])), 7)
        self.assertIn("Zone dashboard", a.get("/admin").get_data(as_text=True))
        self.assertIn(">Zones</a>", a.get("/").get_data(as_text=True))
        self.assertNotIn(">Zones</a>", dev.get("/").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
