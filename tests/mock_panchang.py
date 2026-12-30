"""Local stand-in for AstrologyAPI.com, used ONLY by tests and UI demos.

It mirrors the documented request and response SHAPE of
    POST /advanced_panchang/sunrise     (https://astrologyapi.com/docs/api-ref/20/advanced_panchang/sunrise)
including its awkward bits (times like '3 : 0 : 0' in 12-hour style, abhijit '12:29'-'01:15',
end times with hour >= 24). The VALUES are placeholders for contract testing. They are NOT real
Panchang data and must never be shown to users. The app itself never contains such data.
"""
import json
import threading
import time
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TITHI_NAMES = ["Pratipada", "Dwitiya", "Tritiya", "Chaturthi", "Panchami", "Shashthi", "Saptami", "Ashtami",
               "Navami", "Dashami", "Ekadashi", "Dwadashi", "Trayodashi", "Chaturdashi"]
# Traditional eighth-of-the-day positions (1-based) by weekday Mon..Sun
RAHU = {0: 2, 1: 7, 2: 5, 3: 6, 4: 4, 5: 3, 6: 8}
YAMA = {0: 4, 1: 3, 2: 2, 3: 1, 4: 7, 5: 6, 6: 5}
GULIKA = {0: 6, 1: 5, 2: 4, 3: 3, 4: 2, 5: 1, 6: 7}
SUNRISE = 6 * 3600 + 7 * 60 + 30
SUNSET = 17 * 3600 + 52 * 60 + 10


def _tithi(n):
    k = (n - 1) % 15
    paksha = "Shukla" if n <= 15 else "Krishna"
    name = "Purnima" if n == 15 else "Amavasya" if n == 30 else TITHI_NAMES[k]
    return paksha, name


def _hms12(secs):
    h, m, s = secs // 3600, secs % 3600 // 60, secs % 60
    return f"{h - 12 if h > 12 else h} : {m} : {s}"


def build_response(d: date, tithi_number=None):
    n = tithi_number or d.day            # fixture: tithi number follows the day of month
    paksha, name = _tithi(n)
    part = (SUNSET - SUNRISE) / 8

    def window(idx):
        a = int(SUNRISE + part * (idx - 1)); b = int(SUNRISE + part * idx)
        return {"start": _hms12(a), "end": _hms12(b)}
    ends_hour = 29 if d.day % 7 == 0 else 10     # a few days end after midnight, like the real API can
    return {
        "day": d.strftime("%A"), "sunrise": "6:7:30", "sunset": "17:52:10", "moonrise": "10:59:45", "moonset": "0:9:13",
        "tithi": {"details": {"tithi_number": n, "tithi_name": f"{paksha}-{name}", "special": "x", "summary": "x", "deity": "Indra"},
                  "end_time": {"hour": ends_hour, "minute": 55, "second": 8}},
        "nakshatra": {"details": {"nak_number": 3, "nak_name": "Krittika", "ruler": "Sun", "deity": "Agni", "special": "x", "summary": "x"},
                      "end_time": {"hour": 17, "minute": 48, "second": 8}},
        "yog": {"details": {"yog_number": 26, "yog_name": "Endra", "special": "x", "meaning": "x"},
                "end_time": {"hour": 7, "minute": 57, "second": 19}},
        "karan": {"details": {"karan_number": 7, "karan_name": "Vanija", "special": "x", "deity": "Manibhadra"},
                  "end_time": {"hour": 10, "minute": 57, "second": 8}},
        "hindu_maah": {"adhik_status": False, "purnimanta": "Margashirsha", "amanta": "Karthika"},
        "paksha": f"{paksha}-Paksha", "ritu": "Hemant", "sun_sign": "Scorpio", "moon_sign": "Taurus", "ayana": "Dakshinayana",
        "panchang_yog": " Sarvarth Siddhi Yog", "vikram_samvat": 2083, "shaka_samvat": 1948,
        "shaka_samvat_name": "Siddharthi", "vkram_samvat_name": "Kalayukta",
        "disha_shool": "NORTH", "disha_shool_remedies": [], "nak_shool": "none", "moon_nivas": "SOUTH",
        "abhijit_muhurta": {"start": "12:3", "end": "01:15"},
        "rahukaal": window(RAHU[d.weekday()]), "guliKaal": window(GULIKA[d.weekday()]),
        "yamghant_kaal": window(YAMA[d.weekday()]),
    }


class MockPanchang:
    def __init__(self, port=0):
        self.mode = "ok"
        self.calls = []
        self.tithi_override = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def handle(self):
                try:
                    super().handle()
                except (BrokenPipeError, ConnectionResetError):
                    pass            # the app gave up waiting (timeout test)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.path == "/__mode":           # test/demo control: switch failure modes without restarting
                    outer.mode = body.get("mode", "ok")
                    self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")
                    return
                outer.calls.append({"path": self.path, "body": body, "headers": {k.lower(): v for k, v in self.headers.items()}})
                mode = outer.mode
                if mode == "slow":
                    time.sleep(1.5)
                    mode = "ok"
                code, payload = 200, None
                if mode == "http500":
                    code, payload = 500, {"msg": "boom"}
                elif mode == "http401":
                    code, payload = 401, {"msg": "bad credentials"}
                elif mode == "http429":
                    code, payload = 429, {"msg": "quota"}
                elif mode == "garbage":
                    self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers()
                    self.wfile.write(b"<html>not json</html>"); return
                else:
                    d = date(body["year"], body["month"], body["day"])
                    payload = build_response(d, outer.tithi_override.get(d.isoformat()))
                    if mode == "incomplete":
                        del payload["tithi"]
                data = json.dumps(payload).encode()
                self.send_response(code); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), H)
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def reset(self):
        self.mode = "ok"; self.calls.clear(); self.tithi_override.clear()

    def stop(self):
        self.server.shutdown(); self.server.server_close()


if __name__ == "__main__":      # python tests/mock_panchang.py [port]  -> for manual UI demos
    import sys
    srv = MockPanchang(int(sys.argv[1]) if len(sys.argv) > 1 else 0)
    print("mock Panchang API (placeholder values) on", srv.base, flush=True)
    srv.thread.join()
