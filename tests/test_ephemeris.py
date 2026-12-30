"""Accuracy checks for the local Panchang calculation (ephemeris.py).

The expected values below were read from published Bengaluru Panchangs on 15 Nov 2026:
  * Drik Panchang (Bengaluru) month and kannada-panchangam pages for 7 and 8 Nov and day page for 14 Nov
  * VedicFeed (Bangalore) for 2 and 26 Nov, PanchangBodh (Bangalore) for 5 Nov
Times are compared with a tolerance of 3 minutes: printed Panchangs differ from each other by about that much."""
import os
import sys
import time
import unittest
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import ephemeris as eph  # noqa: E402


def minutes(iso, d, hh, mm, day_offset=0):
    """Minutes between an ISO end time and hh:mm on date d (+ day_offset)."""
    want = datetime(d.year, d.month, d.day, hh, mm) + timedelta(days=day_offset)
    return abs((datetime.fromisoformat(iso) - want).total_seconds()) / 60


class PublishedValues(unittest.TestCase):
    TOL = 3.0

    def seq(self, d):
        return eph.compute(d)["sequence"]

    def assertEnds(self, seq_item, d, hh, mm, day_offset=0):
        self.assertLessEqual(minutes(seq_item["ends"], d, hh, mm, day_offset), self.TOL,
                             f"{seq_item['name']} ends {seq_item['ends']}, expected {hh}:{mm:02d}")

    def test_2_nov_2026(self):
        d = date(2026, 11, 2); p = eph.compute(d)
        self.assertEqual((p["tithi"]["paksha"], p["tithi"]["name"], p["tithi"]["number"]), ("Krishna", "Ashtami", 23))
        self.assertEqual((p["nakshatra"]["name"], p["yoga"]["name"], p["karana"]["name"]), ("Ashlesha", "Shubha", "Kaulava"))
        rahu = [t for t in p["timings"] if t["key"] == "rahu"][0]
        self.assertEqual(rahu["text"], "7:41 am to 9:08 am")
        self.assertEqual((p["sunrise_text"], p["sunset_text"]), ("6:13 am", "5:53 pm"))

    def test_5_nov_2026(self):
        d = date(2026, 11, 5); p = eph.compute(d)
        self.assertEqual((p["tithi"]["name"], p["nakshatra"]["name"]), ("Ekadashi", "Uttara Phalguni"))
        self.assertEnds(p["sequence"]["Tithi"][0], d, 10, 37)

    def test_7_nov_2026(self):
        d = date(2026, 11, 7); s = self.seq(d)
        self.assertEqual(s["Tithi"][0]["name"], "Trayodashi"); self.assertEnds(s["Tithi"][0], d, 10, 47)
        self.assertEqual(s["Nakshatra"][0]["name"], "Chitra"); self.assertEnds(s["Nakshatra"][0], d, 5, 52, 1)
        self.assertEqual(s["Yoga"][0]["name"], "Priti"); self.assertEnds(s["Yoga"][0], d, 3, 28, 1)
        self.assertEqual([k["name"] for k in s["Karana"][:2]], ["Vanija", "Vishti"])
        self.assertEnds(s["Karana"][0], d, 10, 47); self.assertEnds(s["Karana"][1], d, 23, 4)

    def test_8_nov_2026_diwali(self):
        d = date(2026, 11, 8); p = eph.compute(d); s = p["sequence"]
        self.assertEqual(s["Tithi"][0]["name"], "Chaturdashi"); self.assertEnds(s["Tithi"][0], d, 11, 27)
        self.assertEqual(s["Tithi"][1]["name"], "Amavasya")                   # Lakshmi Puja evening is Amavasya
        self.assertEqual(s["Nakshatra"][0]["name"], "Swati")
        self.assertEqual(s["Yoga"][0]["name"], "Ayushman"); self.assertEnds(s["Yoga"][0], d, 3, 3, 1)
        self.assertEqual(s["Karana"][0]["name"], "Shakuni"); self.assertEnds(s["Karana"][1], d, 23, 56)
        t = {x["key"]: x["text"] for x in p["timings"]}
        self.assertEqual(t["rahu"], "4:24 pm to 5:51 pm"); self.assertEqual(t["gulika"], "2:57 pm to 4:24 pm")
        self.assertEqual(p["lunar_month"]["amanta"], "Ashwayuja")             # Drik: Amanta month Ashwin

    def test_14_nov_2026(self):
        d = date(2026, 11, 14); p = eph.compute(d); s = p["sequence"]
        self.assertEqual((s["Tithi"][0]["name"], p["tithi"]["paksha"]), ("Panchami", "Shukla"))
        self.assertEnds(s["Tithi"][0], d, 23, 23)
        self.assertEqual([k["name"] for k in s["Karana"][:2]], ["Bava", "Balava"])
        self.assertEnds(s["Karana"][0], d, 10, 2); self.assertEnds(s["Karana"][1], d, 23, 23)
        self.assertEqual(s["Nakshatra"][0]["name"], "Purva Ashadha"); self.assertEnds(s["Nakshatra"][0], d, 20, 24)
        self.assertEqual(s["Yoga"][0]["name"], "Shula")
        self.assertEqual(p["moon_sign"], "Dhanu")
        self.assertEqual(p["lunar_month"]["amanta"], "Kartika")

    def test_26_nov_2026(self):
        p = eph.compute(date(2026, 11, 26))
        self.assertEqual((p["tithi"]["number"], p["tithi"]["name"]), (17, "Dwitiya"))
        self.assertEqual((p["nakshatra"]["name"], p["yoga"]["name"], p["karana"]["name"]), ("Mrigashirsha", "Siddha", "Gara"))
        self.assertEqual((p["sunrise_text"], p["sunset_text"]), ("6:23 am", "5:50 pm"))
        self.assertEqual(p["lunar_month"]["purnimanta"], "Margashira")


class Calendar(unittest.TestCase):
    def test_festival_tithis_match_the_festival_list(self):
        self.assertEqual(eph.compute(date(2026, 10, 11))["tithi"]["name"], "Pratipada")        # Navaratri begins
        self.assertEqual(eph.compute(date(2026, 10, 11))["tithi"]["paksha"], "Shukla")
        # Vijayadashami 20 Oct: Navami still runs at sunrise, Dashami begins around midday and fills the afternoon
        seq = eph.compute(date(2026, 10, 20))["sequence"]["Tithi"]
        self.assertEqual([x["name"] for x in seq], ["Navami", "Dashami"])
        self.assertTrue("12:00" <= seq[0]["ends"][11:16] <= "14:00")
        self.assertEqual(eph.compute(date(2026, 10, 19))["sequence"]["Tithi"][1]["name"], "Navami")   # Maha Navami 19 Oct
        self.assertEqual(eph.compute(date(2027, 1, 16))["tithi"]["name"], "Ashtami")           # Banada Ashtami
        self.assertEqual(eph.compute(date(2027, 1, 16))["lunar_month"]["amanta"], "Pausha")

    def test_adhika_month_2026(self):
        self.assertTrue(eph.compute(date(2026, 6, 1))["lunar_month"]["adhik"])                 # Adhika Jyeshtha
        self.assertEqual(eph.compute(date(2026, 6, 1))["lunar_month"]["amanta"], "Jyeshtha")
        self.assertFalse(eph.compute(date(2026, 6, 25))["lunar_month"]["adhik"])
        ugadi = eph.compute(date(2026, 3, 19))["sequence"]["Tithi"]                              # Ugadi 2026
        self.assertEqual([x["name"] for x in ugadi[:2]], ["Amavasya", "Pratipada"])             # new moon just after sunrise
        self.assertTrue("06:30" <= ugadi[0]["ends"][11:16] <= "07:30")
        self.assertEqual(eph.compute(date(2026, 3, 20))["lunar_month"]["amanta"], "Chaitra")

    def test_every_day_of_2026_and_2027_is_sane(self):
        t0, d, prev = time.time(), date(2026, 1, 1), None
        while d <= date(2027, 12, 31):
            p = eph.compute(d)
            n = p["tithi"]["number"]
            if prev is not None:
                self.assertIn((n - prev) % 30, (0, 1, 2), f"{d}: tithi jumped {prev} -> {n}")     # a tithi can be skipped, never two
            prev = n
            rise, sset = p["sunrise"], p["sunset"]
            self.assertTrue("05:50" <= rise <= "06:50" and "17:20" <= sset <= "18:50", (d, rise, sset))
            self.assertEqual([t["key"] for t in p["timings"]], ["abhijit", "rahu", "yama", "gulika"])
            for tm in p["timings"]:
                self.assertTrue(tm["start_s"] < tm["end_s"])
                self.assertTrue(int(rise[:2]) * 3600 <= tm["start_s"] and tm["end_s"] <= (int(sset[:2]) + 1) * 3600)
            ends = [s["ends"] for s in p["sequence"]["Tithi"] if s["ends"]]
            self.assertEqual(ends, sorted(ends))
            d += timedelta(days=1)
        self.assertLess(time.time() - t0, 60)                      # about 730 days, a fraction of a second each


if __name__ == "__main__":
    unittest.main()
