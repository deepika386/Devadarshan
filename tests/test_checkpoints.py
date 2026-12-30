"""Tests for the four-checkpoint QR verification: the same ticket QR at Main Entry, Annaprasadam Entry,
Annaprasadam Exit and Main Temple Exit, with sequence rules, occupancy, scan log and status display."""
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_workflow as tw       # noqa: E402
from test_zones import ZBase     # noqa: E402
import zones                     # noqa: E402

E, A_IN, A_OUT, X = "entrance", "annaprasadam", "annaprasadam_out", "departed"


class CP(ZBase):
    def group(self, visitors=2, anna=True, start="10:00"):
        ZBase._n += 1
        c = self.register(f"Devotee {ZBase._n}", f"cp{ZBase._n}_{id(self)}@example.com")
        data = {"slot_id": self.slot_id(start=start), "visitors": visitors, "date": tw.START.date().isoformat()}
        if anna:
            data["annaprasadam"] = "1"
        self.post(c, "/book", data)
        with self.db() as db:
            bid = db.execute("SELECT MAX(id) FROM bookings").fetchone()[0]
        self.post(c, f"/pay/{bid}")
        return c, self.booking_row(bid)["token"], bid

    def code(self, s, token, cp):
        r = self.scan(s, token, cp)
        return r.status_code, r.get_json()["code"]

    def log(self):
        with self.db() as db:
            return [dict(r) for r in db.execute("SELECT * FROM scan_log ORDER BY id")]


class Booking(CP):
    def test_choice_is_stored(self):
        _, _, b1 = self.group(anna=True)
        _, _, b2 = self.group(anna=False)
        self.assertEqual(self.booking_row(b1)["annaprasadam"], 1)
        self.assertEqual(self.booking_row(b2)["annaprasadam"], 0)

    def test_checkbox_on_booking_page_and_ticket(self):
        c, _, bid = self.group()
        self.assertIn('name="annaprasadam"', c.get("/book").get_data(as_text=True))
        t = c.get(f"/ticket/{bid}").get_data(as_text=True)
        self.assertIn("Included", t)
        self.assertIn("Visit status: NOT ENTERED", t)


class FullVisit(CP):
    def test_with_annaprasadam_four_checkpoints(self):
        c, tok, bid = self.group(3)
        s = self.staff()
        self.assertEqual(self.code(s, tok, E), (200, "CHECKED_IN"))
        self.assertEqual(self.occ()["entrance"], 3)
        self.assertIn("Visit status: ENTERED", c.get(f"/ticket/{bid}").get_data(as_text=True))
        self.assertEqual(self.code(s, tok, A_IN), (200, "MOVED"))
        self.assertEqual(self.occ()["annaprasadam"], 3)
        self.assertIn("INSIDE ANNAPRASADAM AREA", c.get(f"/ticket/{bid}").get_data(as_text=True))
        self.assertEqual(self.code(s, tok, A_OUT), (200, "MOVED"))
        self.assertEqual(self.occ()["annaprasadam"], 0)
        self.assertIsNotNone(self.booking_row(bid)["prasadam_collected_at"])
        self.assertIn("LEFT ANNAPRASADAM AREA", c.get(f"/ticket/{bid}").get_data(as_text=True))
        self.assert_consistent()
        self.assertEqual(self.code(s, tok, X), (200, "MOVED"))
        self.assertEqual(sum(self.occ().values()), 0)
        self.assertIn("EXITED", c.get(f"/ticket/{bid}").get_data(as_text=True))
        self.assert_consistent()

    def test_without_annaprasadam_entry_straight_to_exit(self):
        c, tok, bid = self.group(anna=False)
        s = self.staff()
        self.assertEqual(self.code(s, tok, E), (200, "CHECKED_IN"))
        self.assertEqual(self.code(s, tok, X), (200, "MOVED"))
        self.assertEqual(sum(self.occ().values()), 0)
        self.assertIn("Not applicable", c.get(f"/ticket/{bid}").get_data(as_text=True))


class Rules(CP):
    def test_annaprasadam_scans_rejected_when_not_selected(self):
        _, tok, _ = self.group(anna=False)
        s = self.staff()
        self.scan(s, tok, E)
        for cp in (A_IN, A_OUT):
            self.assertEqual(self.code(s, tok, cp), (409, "NO_ANNAPRASADAM"))
        self.assertEqual(self.occ()["annaprasadam"], 0)

    def test_exit_before_entry_and_other_checkpoints_before_entry(self):
        _, tok, _ = self.group()
        s = self.staff()
        for cp in (A_IN, A_OUT, X):
            self.assertEqual(self.code(s, tok, cp), (409, "NOT_ENTERED"))

    def test_exit_blocked_until_annaprasadam_complete(self):
        _, tok, _ = self.group()
        s = self.staff()
        self.scan(s, tok, E)
        self.assertEqual(self.code(s, tok, X), (409, "ANNAPRASADAM_PENDING"))
        self.assertEqual(self.code(s, tok, "exit"), (409, "ANNAPRASADAM_PENDING"))   # the optional zone can't bypass it
        self.scan(s, tok, A_IN)
        self.assertEqual(self.code(s, tok, X), (409, "ANNAPRASADAM_PENDING"))
        self.assertEqual(self.occ()["annaprasadam"], 2)

    def test_annaprasadam_exit_needs_entry_first(self):
        _, tok, _ = self.group()
        s = self.staff()
        self.scan(s, tok, E)
        self.assertEqual(self.code(s, tok, A_OUT), (409, "WRONG_ORDER"))

    def test_duplicates_rejected_at_every_checkpoint(self):
        _, tok, _ = self.group()
        s = self.staff()
        self.scan(s, tok, E)
        self.assertEqual(self.code(s, tok, E), (409, "ALREADY_USED"))
        self.scan(s, tok, A_IN)
        self.assertEqual(self.code(s, tok, A_IN), (409, "DUPLICATE"))
        self.scan(s, tok, A_OUT)
        self.assertEqual(self.code(s, tok, A_OUT), (409, "DUPLICATE"))
        self.assertEqual(self.code(s, tok, A_IN), (409, "WRONG_ORDER"))      # cannot go back
        self.scan(s, tok, X)
        self.assertEqual(self.code(s, tok, X), (409, "ALREADY_LEFT"))
        self.assertEqual(self.code(s, tok, E), (409, "ALREADY_USED"))
        self.assert_consistent()

    def test_invalid_code(self):
        s = self.staff()
        self.assertEqual(self.code(s, "x" * 24, A_IN)[0], 409)
        self.assertEqual(self.scan(s, "not a code", X).status_code, 400)

    def test_lookup_previews_without_changing_counts(self):
        _, tok, _ = self.group()
        s = self.staff()
        self.scan(s, tok, E)
        j = self.scan(s, tok, A_IN, act="lookup").get_json()
        self.assertEqual((j["code"], j["can_check_in"]), ("MOVE_OK", True))
        self.assertEqual(self.occ()["annaprasadam"], 0)

    def test_devotee_cannot_scan(self):
        c, tok, _ = self.group()
        self.assertIn(self.scan(c, tok, E).status_code, (302, 401, 403))

    def test_old_six_checkpoint_flow_still_works(self):
        _, tok, _ = self.group(anna=False)
        s = self.staff()
        self.walk(s, tok, ["entrance", "queue", "darshan"])


class LogAndDisplay(CP):
    def test_successes_and_failures_logged_with_checkpoint(self):
        _, tok, bid = self.group()
        s = self.staff()
        self.scan(s, tok, X)            # fails: not entered
        self.scan(s, tok, E)            # ok
        self.scan(s, tok, A_IN)         # ok
        self.scan(s, tok, A_IN)         # fails: duplicate
        rows = self.log()
        self.assertEqual([(r["checkpoint"], r["success"], r["code"]) for r in rows],
                         [(X, 0, "NOT_ENTERED"), (E, 1, "CHECKED_IN"), (A_IN, 1, "MOVED"), (A_IN, 0, "DUPLICATE")])
        self.assertTrue(all(r["booking_id"] == bid and r["created_at"] and r["staff_id"] for r in rows))

    def test_failed_scan_of_unknown_ticket_logged(self):
        s = self.staff()
        self.scan(s, "z" * 24, A_IN)
        r = self.log()[-1]
        self.assertEqual((r["booking_id"], r["success"], r["code"]), (None, 0, "INVALID"))

    def test_admin_and_scanner_pages(self):
        _, tok, _ = self.group()
        s = self.staff()
        self.scan(s, tok, E)
        self.scan(s, tok, A_OUT)
        v = s.get("/admin/verify").get_data(as_text=True)
        for t in ("Checkpoint 1: Main Temple Entry", "Checkpoint 2: Annaprasadam Entry",
                  "Checkpoint 3: Annaprasadam Exit", "Checkpoint 4: Main Temple Exit", "Scanning at:"):
            self.assertIn(t, v)
        a = self.admin().get("/admin").get_data(as_text=True)
        self.assertIn("Visit checkpoints", a)
        self.assertIn("Scan log", a)
        self.assertIn("WRONG_ORDER", a)
        self.assertIn("ENTERED", a)


class Concurrency(CP):
    def test_simultaneous_scans_of_one_ticket_count_once(self):
        _, tok, _ = self.group(4)
        s = self.staff()
        self.scan(s, tok, E)
        clients = [self.staff() for _ in range(4)]
        res = []

        def go(c):
            res.append(self.scan(c, tok, A_IN).status_code)
        ts = [threading.Thread(target=go, args=(c,)) for c in clients]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(res), [200, 409, 409, 409])
        self.assertEqual(self.occ()["annaprasadam"], 4)
        self.assert_consistent()


class Migration(unittest.TestCase):
    def test_old_database_gets_new_columns(self):
        import sqlite3, tempfile
        from datetime import datetime
        from db import init_db
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "old.db")
            c = sqlite3.connect(p)
            c.executescript("""CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT, email TEXT UNIQUE, phone TEXT,
              password_hash TEXT, role TEXT, created_at TEXT);
              CREATE TABLE slots (id INTEGER PRIMARY KEY, slot_date TEXT, start_time TEXT, end_time TEXT, capacity INTEGER);
              CREATE TABLE bookings (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, slot_id INTEGER NOT NULL,
              visitors INTEGER NOT NULL, status TEXT NOT NULL, token TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,
              confirmed_at TEXT, cancelled_at TEXT);""")
            c.close()
            init_db(p, datetime(2026, 11, 13, 9, 0))
            c = sqlite3.connect(p)
            cols = {r[1] for r in c.execute("PRAGMA table_info(bookings)")}
            c.close()
            self.assertTrue({"annaprasadam", "prasadam_collected_at"} <= cols)


if __name__ == "__main__":
    unittest.main()
