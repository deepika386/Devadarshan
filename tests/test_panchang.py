"""Tests for the Panchang integration. They run against a local mock that mirrors the documented
AstrologyAPI.com response shape (see mock_panchang.py). They prove the integration handles that
contract correctly. They do NOT prove the live service's numbers: see README, 'Verify against the live API'."""
import base64
import os
import re
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta

os.environ["DEVADARSHAN_SKIP_APP"] = "1"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE)); sys.path.insert(0, HERE)

import app as appmod            # noqa: E402
import panchang                 # noqa: E402
from db import connect          # noqa: E402
from mock_panchang import MockPanchang   # noqa: E402

START = datetime(2026, 11, 13, 9, 0)      # Friday morning, IST
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


class PBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockPanchang()

    @classmethod
    def tearDownClass(cls):
        cls.mock.stop()

    def make_app(self, **panchang_overrides):
        cfg = panchang.settings_from_env({"ASTROLOGY_API_BASE": self.mock.base, "ASTROLOGY_API_USER_ID": "uid123",
                                          "ASTROLOGY_API_KEY": "key456"})
        cfg.update(panchang_overrides)
        return appmod.create_app({"TESTING": True, "DATABASE": os.path.join(self.tmp.name, "t.db"), "SECRET_KEY": "t",
                                  "NOW_FUNC": lambda: self.clock[0], "PANCHANG": cfg})

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = [START]
        self.mock.reset(); panchang.reset_state(); appmod._fetch_log.clear(); appmod._failed_logins.clear()
        self.app = self.make_app()
        self.c = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def get(self, date_str, client=None):
        return (client or self.c).get(f"/api/panchang?date={date_str}")

    def login(self, email, pw):
        c = self.app.test_client()
        page = c.get("/login").get_data(as_text=True)
        r = c.post("/login", data={"email": email, "password": pw, "csrf_token": CSRF_RE.search(page).group(1)})
        self.assertEqual(r.status_code, 302)
        return c

    def cache_rows(self):
        with connect(self.app.config["DATABASE"]) as db:
            return db.execute("SELECT COUNT(*) FROM panchang_cache").fetchone()[0]


class ApiContract(PBase):
    def test_request_is_bengaluru_ist_with_basic_auth(self):
        j = self.get("2026-11-17").get_json()
        self.assertTrue(j["ok"])
        call = self.mock.calls[0]
        self.assertEqual(call["path"], "/advanced_panchang/sunrise")
        self.assertEqual(call["body"], {"day": 17, "month": 11, "year": 2026, "hour": 6, "min": 0,
                                        "lat": 12.9716, "lon": 77.5946, "tzone": 5.5})
        want = "Basic " + base64.b64encode(b"uid123:key456").decode()
        self.assertEqual(call["headers"]["authorization"], want)
        self.assertEqual(call["headers"]["accept-language"], "en")

    def test_token_header_variant(self):
        self.app = self.make_app(user_id="", api_key="", token="tok-789")
        self.c = self.app.test_client()
        self.assertTrue(self.get("2026-11-17").get_json()["ok"])
        h = self.mock.calls[0]["headers"]
        self.assertEqual(h["x-astrologyapi-key"], "tok-789")
        self.assertNotIn("authorization", h)

    def test_normalised_fields(self):
        j = self.get("2026-11-17").get_json()
        p = j["panchang"]
        self.assertEqual(p["weekday"], "Tuesday")
        self.assertEqual(p["tithi"]["number"], 17)
        self.assertEqual((p["tithi"]["paksha"], p["tithi"]["name"]), ("Krishna", "Dwitiya"))
        self.assertEqual(p["nakshatra"]["name"], "Krittika")
        self.assertEqual(p["yoga"]["name"], "Endra")
        self.assertEqual(p["karana"]["name"], "Vanija")
        self.assertEqual(p["lunar_month"], {"amanta": "Karthika", "purnimanta": "Margashirsha", "adhik": False})
        self.assertEqual((p["sunrise_text"], p["sunset_text"]), ("6:07 am", "5:52 pm"))
        self.assertEqual(p["tithi"]["ends_text"], "10:55 am")
        self.assertEqual(p["nakshatra"]["ends_text"], "5:48 pm")
        names = [t["name"] for t in p["timings"]]
        self.assertEqual(names, ["Abhijit Muhurta", "Rahu Kalam", "Yamagandam", "Gulika Kalam"])
        self.assertIn("Tithi ends", [r["label"] for r in j["full"]])

    def test_twelve_hour_windows_are_resolved_to_the_right_half_of_the_day(self):
        tue = {t["key"]: t for t in self.get("2026-11-17").get_json()["panchang"]["timings"]}
        self.assertEqual(tue["abhijit"]["text"], "12:03 pm to 1:15 pm")      # '12:3' -> '01:15' means 1:15 pm
        self.assertTrue(tue["rahu"]["text"].endswith("pm") and " pm to " in tue["rahu"]["text"])   # Tuesday Rahu Kalam is afternoon
        fri = {t["key"]: t for t in self.get("2026-11-20").get_json()["panchang"]["timings"]}
        self.assertIn(" am to ", fri["rahu"]["text"])                           # Friday Rahu Kalam is late morning
        for t in list(tue.values()) + list(fri.values()):
            self.assertTrue(6 * 3600 <= t["start_s"] < t["end_s"] <= 18 * 3600, t)

    def test_end_time_after_midnight_rolls_to_next_day(self):
        p = self.get("2026-11-21").get_json()["panchang"]               # mock ends this tithi at hour 29
        self.assertEqual(p["tithi"]["ends"], "2026-11-22T05:55:08")
        self.assertEqual(p["tithi"]["ends_text"], "Sun 22 Nov, 5:55 am")


class CachingAndFailures(PBase):
    def test_second_request_comes_from_cache(self):
        a = self.get("2026-11-18").get_json(); b = self.get("2026-11-18").get_json()
        self.assertEqual(len(self.mock.calls), 1)
        self.assertEqual((a["cached"], b["cached"]), (False, True))
        self.assertEqual(self.cache_rows(), 1)
        self.get("2026-11-19")
        self.assertEqual(len(self.mock.calls), 2)

    def test_api_failure_falls_back_to_local_calculation(self):
        self.mock.mode = "http500"
        r = self.get("2027-01-22")
        self.assertEqual(r.status_code, 200)
        j = r.get_json()
        self.assertTrue(j["ok"])                                       # the page still gets a full Panchang
        self.assertEqual(j["source"]["kind"], "local")
        self.assertEqual(j["fallback"]["code"], "upstream")
        self.assertNotIn("detail", j["fallback"])                      # technical detail is admin-only
        self.assertIn("could not be reached", j["fallback"]["message"])
        self.assertEqual(j["panchang"]["tithi"]["name"], "Purnima")      # 22 Jan 2027, Pushya Purnima
        self.assertEqual(j["festival"]["name"], "Shakambari Purnima (Pushya Purnima)")
        self.assertEqual(j["insight"]["level"], "high")
        self.assertEqual(self.cache_rows(), 0)                         # calculated results are not stored as API data
        n = len(self.mock.calls)
        self.get("2027-01-22")
        self.assertEqual(len(self.mock.calls), n)                      # no hammering during the cool-off
        panchang.reset_state(); self.mock.mode = "ok"
        j2 = self.get("2027-01-22").get_json()
        self.assertEqual(j2["source"]["kind"], "api")                  # and the API is used again once it recovers

    def test_stale_copy_is_served_when_refresh_fails(self):
        self.assertTrue(self.get("2026-11-18").get_json()["ok"])
        self.clock[0] = START + timedelta(days=31)
        self.mock.mode = "http500"
        j = self.get("2026-11-18").get_json()
        self.assertTrue(j["ok"]); self.assertTrue(j["stale"])
        self.assertEqual(j["panchang"]["nakshatra"]["name"], "Krittika")

    def test_bad_payloads_are_rejected_and_not_cached(self):
        for mode, code in (("garbage", "bad_response"), ("incomplete", "bad_response"),
                           ("http401", "auth"), ("http429", "quota")):
            panchang.reset_state(); self.mock.mode = mode
            j = self.get("2026-11-23").get_json()
            self.assertEqual((j["ok"], j["source"]["kind"], j["fallback"]["code"]), (True, "local", code), mode)
        self.assertEqual(self.cache_rows(), 0)

    def test_admin_sees_technical_detail(self):
        self.mock.mode = "http401"
        j = self.get("2026-11-23", self.login("admin@devadarshan.local", "Admin@12345")).get_json()
        self.assertIn("check API credentials", j["fallback"]["detail"])

    def test_timeout_is_handled(self):
        self.app = self.make_app(timeout=0.3); self.c = self.app.test_client()
        self.mock.mode = "slow"
        j = self.get("2026-11-24").get_json()
        self.assertEqual((j["ok"], j["source"]["kind"], j["fallback"]["code"]), (True, "local", "network"))

    def test_not_configured(self):
        self.app = self.make_app(user_id="", api_key="", token=""); self.c = self.app.test_client()
        j = self.get("2026-11-17").get_json()
        self.assertEqual((j["ok"], j["source"]["kind"], j["fallback"]["code"]), (True, "local", "not_configured"))
        self.assertEqual(self.mock.calls, [])
        self.assertIn("not set up", j["fallback"]["message"])
        self.assertEqual(j["panchang"]["weekday"], "Tuesday")
        self.assertEqual(len(j["panchang"]["timings"]), 4)             # the Rahu Kalam insight works without any API
        self.assertTrue(j["insight"]["points"])

    def test_date_validation(self):
        for bad in ("garbage", "2026-13-40", "2030-01-01", "2020-01-01", ""):
            r = self.c.get(f"/api/panchang?date={bad}")
            if bad == "":
                self.assertEqual(r.status_code, 200)                   # empty means today
            else:
                self.assertEqual(r.status_code, 400, bad)
        self.assertEqual(self.get("2027-11-13").status_code, 200)       # last allowed day
        self.assertEqual(self.get("2027-11-14").status_code, 400)

    def test_live_lookups_are_throttled_but_cache_is_free(self):
        d0 = date(2026, 11, 14)
        for i in range(20):
            self.assertTrue(self.get((d0 + timedelta(days=i)).isoformat()).get_json()["ok"])
        j = self.get((d0 + timedelta(days=20)).isoformat()).get_json()
        self.assertEqual((j["ok"], j["source"]["kind"], j["fallback"]["code"]), (True, "local", "throttled"))
        self.assertTrue(self.get(d0.isoformat()).get_json()["ok"])      # cached dates still served


class Insight(PBase):
    def ins(self, d, tithi=None):
        if tithi:
            self.mock.tithi_override[d] = tithi
        return self.get(d).get_json()

    def test_rahukala_days_point_at_the_overlapping_slots(self):
        fri = self.ins("2026-11-20")["insight"]
        self.assertEqual(fri["level"], "raised")
        self.assertEqual(fri["rahu_slots"], ["10:00 am to 12:00 pm"])
        self.assertTrue(any("Rahu Kalam today is" in p and "10:00 am to 12:00 pm" in p for p in fri["points"]))
        sun = self.ins("2026-11-22")["insight"]
        self.assertEqual(sun["rahu_slots"], ["4:30 pm to 6:00 pm"])
        tue = self.ins("2026-11-17")["insight"]
        self.assertEqual(tue["rahu_slots"], [])
        self.assertTrue(any("falls between the bookable darshan slots" in p for p in tue["points"]))

    def test_ordinary_day_is_not_called_busy(self):
        j = self.ins("2026-11-16")                                      # Monday, tithi in_paksha 1, no festival
        self.assertEqual(j["insight"]["level"], "normal")
        self.assertEqual(j["insight"]["label"], "Typical day")
        self.assertEqual(j["observances"], [])
        text = " ".join(j["insight"]["points"])
        self.assertIn("does not by itself mean a large crowd", text)
        self.assertIn("not expected to draw extra crowds", text)        # Rahu Kalam on a Monday

    def test_tithi_observance_is_modest_and_hedged(self):
        j = self.ins("2026-11-30")                                      # Monday; fixture tithi 30 = Amavasya
        self.assertEqual([o["key"] for o in j["observances"]], ["amavasya"])
        self.assertEqual(j["insight"]["level"], "slight")
        self.assertIn("modest", " ".join(j["insight"]["points"]))
        e = self.ins("2026-11-11")                                      # Wednesday; fixture tithi 11 = Ekadashi
        self.assertEqual([o["key"] for o in e["observances"]], ["ekadashi"])
        self.assertEqual(e["insight"]["level"], "slight")

    def test_festival_levels(self):
        self.assertEqual(self.ins("2027-01-22")["insight"]["level"], "high")        # level 3
        self.assertEqual(self.ins("2027-01-18")["insight"]["level"], "raised")      # level 2 (Mon)
        self.assertEqual(self.ins("2027-01-15")["insight"]["level"], "raised")      # level-1 festival, but a Friday

    def test_insight_without_panchang_does_not_claim_the_tithi_is_ordinary(self):
        import insight
        out = insight.build(date(2026, 11, 18), None, None, [], {"category": "Low", "basis": "rules"})
        self.assertEqual(out["level"], "normal")
        self.assertIn("could not be checked", out["summary"])
        self.assertNotIn("no notable tithi", out["summary"])
        self.assertTrue(any("cannot be checked" in p for p in out["points"]))

    def test_existing_crowd_scores_are_untouched_by_panchang(self):
        a = self.c.get("/api/forecast").get_json()
        self.get("2026-11-17")
        b = self.c.get("/api/forecast").get_json()
        self.assertEqual(a, b)
        j = self.get("2026-11-17").get_json()
        self.assertTrue(j["crowd"]["in_booking_window"])
        self.assertIn(j["crowd"]["category"], ("Low", "Moderate", "High"))
        far = self.get("2027-06-01").get_json()["crowd"]
        self.assertFalse(far["in_booking_window"]); self.assertEqual(far["calmer"], [])


class Calendar(PBase):
    def test_festival_marks(self):
        j = self.c.get("/api/calendar?month=2027-01").get_json()
        self.assertTrue(j["ok"])
        self.assertEqual(sorted(j["days"]), ["2027-01-15"] + [f"2027-01-{d}" for d in range(16, 23)])
        self.assertEqual(j["days"]["2027-01-22"][0]["name"], "Shakambari Purnima (Pushya Purnima)")
        self.assertEqual(self.c.get("/api/calendar?month=2026-12").get_json()["days"], {})
        self.assertEqual(self.c.get("/api/calendar?month=2026-13").status_code, 400)
        self.assertEqual(self.c.get("/api/calendar?month=nope").status_code, 400)
        self.assertEqual(self.mock.calls, [])                           # the calendar never spends API calls


class PagesAndIsolation(PBase):
    def test_pages_render_and_link_together(self):
        page = self.c.get("/panchang?date=2026-11-17").get_data(as_text=True)
        self.assertIn('value="2026-11-17"', page); self.assertIn("pcCalTitle", page); self.assertIn("Full Panchang details", page)
        self.assertIn('value="2026-11-13"', self.c.get("/panchang?date=junk").get_data(as_text=True))
        self.assertIn(">Panchang</a>", self.c.get("/").get_data(as_text=True))
        self.assertIn("data-panchang-mini", self.c.get("/forecast?date=2026-11-17").get_data(as_text=True))

    def test_booking_works_while_panchang_is_down(self):
        self.mock.mode = "http500"
        c = self.app.test_client()
        page = c.get("/register").get_data(as_text=True)
        r = c.post("/register", data={"name": "Asha Rao", "email": "a@example.com", "password": "Darshan123",
                                      "confirm": "Darshan123", "csrf_token": CSRF_RE.search(page).group(1)})
        self.assertEqual(r.status_code, 302)
        book = c.get("/book?date=2026-11-17")
        self.assertEqual(book.status_code, 200)
        self.assertIn("data-panchang-mini", book.get_data(as_text=True))
        self.assertEqual(c.get("/forecast").status_code, 200)


if __name__ == "__main__":
    unittest.main()
