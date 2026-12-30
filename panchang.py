"""Panchang data for Bengaluru (IST) from a genuine Panchang API.

Provider: AstrologyAPI.com, endpoint  POST {base}/advanced_panchang/sunrise
(https://astrologyapi.com/docs/api-ref/20/advanced_panchang/sunrise)

Nothing here generates or hardcodes Panchang values. If the API is not configured or
fails, the functions return an error result and the UI says so. Responses are cached in
SQLite (table panchang_cache) because a date's Panchang never changes.
"""
import base64
import copy
import functools
import json
import re
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

import ephemeris

PROVIDER = "astrologyapi.com:advanced_panchang/sunrise"
DEFAULT_BASE = "https://json.astrologyapi.com/v1"
ENDPOINT = "advanced_panchang/sunrise"
CACHE_TTL_DAYS = 30
FAIL_MEMO_SECONDS = 60          # do not hammer a failing API for the same date
_fail_memo = {}                 # cache_key -> (until_monotonic, PanchangError)

PUBLIC_MESSAGES = {
    "not_configured": "Panchang data is not set up on this server yet.",
    "throttled": "Too many Panchang lookups just now. Please wait a moment and try again.",
}
DEFAULT_PUBLIC = "The Panchang service could not be reached right now. Please try again in a minute."


class PanchangError(Exception):
    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail

    @property
    def public_message(self):
        return PUBLIC_MESSAGES.get(self.code, DEFAULT_PUBLIC)


def reset_state():
    _fail_memo.clear()


# ------------------------------------------------------------------ configuration
def settings_from_env(env):
    """Build the Panchang settings from environment variables.
    Bengaluru, Karnataka and IST (UTC+5:30) are the defaults and are used for every request."""
    def num(name, default):
        try:
            return float(env.get(name, default))
        except (TypeError, ValueError):
            return float(default)
    return {
        "base": (env.get("ASTROLOGY_API_BASE") or DEFAULT_BASE).rstrip("/"),
        "user_id": env.get("ASTROLOGY_API_USER_ID", "").strip(),
        "api_key": env.get("ASTROLOGY_API_KEY", "").strip(),
        "token": env.get("ASTROLOGY_API_TOKEN", "").strip(),
        "lat": num("PANCHANG_LAT", 12.9716),
        "lon": num("PANCHANG_LON", 77.5946),
        "tz": 5.5,                          # IST, fixed
        "place": "Bengaluru, Karnataka",
        "timeout": num("PANCHANG_TIMEOUT", 8),
    }


def is_configured(cfg):
    return bool(cfg.get("token") or (cfg.get("user_id") and cfg.get("api_key")))


# ------------------------------------------------------------------ calling the API
def build_request(cfg, d: date):
    """Return (url, json_body, headers). Panchang is requested at 06:00 IST on the date;
    the 'sunrise' endpoint reports the Panchang prevailing at local sunrise."""
    body = {"day": d.day, "month": d.month, "year": d.year, "hour": 6, "min": 0,
            "lat": cfg["lat"], "lon": cfg["lon"], "tzone": cfg["tz"]}
    headers = {"Content-Type": "application/json", "Accept-Language": "en", "Accept": "application/json"}
    if cfg.get("token"):
        headers["x-astrologyapi-key"] = cfg["token"]
    else:
        raw = f"{cfg['user_id']}:{cfg['api_key']}".encode()
        headers["Authorization"] = "Basic " + base64.b64encode(raw).decode()
    return f"{cfg['base']}/{ENDPOINT}", body, headers


def fetch_raw(cfg, d: date):
    url, body, headers = build_request(cfg, d)
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=cfg.get("timeout", 8)) as r:
            text = r.read(2_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise PanchangError("auth", f"HTTP {e.code}: check API credentials")
        if e.code in (402, 429):
            raise PanchangError("quota", f"HTTP {e.code}: quota or rate limit reached")
        raise PanchangError("upstream", f"HTTP {e.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise PanchangError("network", str(getattr(e, "reason", e)))
    try:
        raw = json.loads(text)
    except ValueError:
        raise PanchangError("bad_response", "response was not JSON")
    if not isinstance(raw, dict):
        raise PanchangError("bad_response", "unexpected JSON shape")
    return raw


# ------------------------------------------------------------------ time helpers
def _secs(text):
    """'7:3:17', '12 : 52 : 59' or '12:29' -> seconds since midnight."""
    nums = [int(n) for n in re.findall(r"\d+", str(text))]
    if len(nums) < 2:
        raise ValueError(text)
    nums += [0] * (3 - len(nums))
    return nums[0] * 3600 + nums[1] * 60 + nums[2]


def _resolve_window(start, end, sunrise, sunset):
    """The API prints some windows in 12-hour style ('3 : 0 : 0' meaning 3 pm).
    Daytime windows must lie between sunrise and sunset, which settles am/pm."""
    cands = [start, start + 43200]
    s = next((c for c in cands if sunrise - 900 <= c <= sunset + 900), start)
    e = next((end + k * 43200 for k in range(3) if end + k * 43200 > s), end)
    return s, e


def hms(secs):
    secs = int(secs)
    return f"{secs // 3600:02d}:{secs % 3600 // 60:02d}"


def clock12(secs):
    secs = int(secs) % 86400
    h, m = secs // 3600, secs % 3600 // 60
    return f"{(h % 12) or 12}:{m:02d} {'am' if h < 12 else 'pm'}"


def _end_iso(end_time, d: date, sunrise_dt):
    """{'hour','minute','second'} -> local ISO string. Hours of 24 or more mean 'next day'."""
    if not isinstance(end_time, dict):
        return None
    try:
        dt = datetime(d.year, d.month, d.day) + timedelta(
            hours=int(end_time["hour"]), minutes=int(end_time["minute"]), seconds=int(end_time.get("second", 0)))
    except (KeyError, TypeError, ValueError):
        return None
    if dt < sunrise_dt:
        dt += timedelta(days=1)
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def end_text(iso, d: date):
    """'10:55 am' for the same day, 'Mon 16 Nov, 6:12 am' otherwise."""
    if not iso:
        return None
    dt = datetime.fromisoformat(iso)
    t = clock12(dt.hour * 3600 + dt.minute * 60)
    return t if dt.date() == d else f"{dt:%a} {dt.day} {dt:%b}, {t}"


# ------------------------------------------------------------------ normalising
_PAKSHA_RE = re.compile(r"^(shukla|krishna)\W+(.+)$", re.I)

TIMING_DEFS = [
    ("abhijit_muhurta", "abhijit", "Abhijit Muhurta", "auspicious",
     "Traditionally regarded as a favourable window around midday."),
    ("rahukaal", "rahu", "Rahu Kalam", "inauspicious",
     "Traditionally avoided for starting new work."),
    ("yamghant_kaal", "yama", "Yamagandam", "inauspicious",
     "Traditionally avoided for starting new work."),
    ("guliKaal", "gulika", "Gulika Kalam", "inauspicious",
     "Traditionally avoided for starting new work."),
]


def _split_tithi(name, paksha_field):
    m = _PAKSHA_RE.match(name or "")
    if m:
        return m.group(1).capitalize(), m.group(2).strip()
    p = (paksha_field or "").split("-")[0].strip().capitalize() or None
    return p, (name or "").strip()


def normalize(raw, d: date, cfg):
    """Turn the API response into the structure the app uses. Raises PanchangError('bad_response')
    when essential parts are missing, so incomplete answers are never cached or shown."""
    try:
        sunrise, sunset = _secs(raw["sunrise"]), _secs(raw["sunset"])
        t, n, y, k = raw["tithi"], raw["nakshatra"], raw["yog"], raw["karan"]
        tname = t["details"]["tithi_name"]
        nname = n["details"]["nak_name"]
        yname = y["details"]["yog_name"]
        kname = k["details"]["karan_name"]
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise PanchangError("bad_response", f"missing field: {e}")
    sunrise_dt = datetime(d.year, d.month, d.day) + timedelta(seconds=sunrise)

    paksha, tithi_name = _split_tithi(tname, raw.get("paksha"))
    tnum = t["details"].get("tithi_number")
    in_paksha = ((int(tnum) - 1) % 15) + 1 if isinstance(tnum, (int, float)) else None

    def element(block, num_key, name, **extra):
        det = block.get("details", {})
        iso = _end_iso(block.get("end_time"), d, sunrise_dt)
        return {"number": det.get(num_key), "name": name, "ends": iso, "ends_text": end_text(iso, d),
                **{key: det.get(src) for key, src in extra.items()}}

    maah = raw.get("hindu_maah") or raw.get("hindu_maasa") or {}
    timings = []
    for key, short, label, kind, note in TIMING_DEFS:
        w = raw.get(key)
        if not isinstance(w, dict) or "start" not in w or "end" not in w:
            continue
        try:
            s, e = _resolve_window(_secs(w["start"]), _secs(w["end"]), sunrise, sunset)
        except ValueError:
            continue
        timings.append({"key": short, "name": label, "kind": kind, "note": note,
                        "start": hms(s), "end": hms(e), "start_s": s, "end_s": e,
                        "text": f"{clock12(s)} to {clock12(e)}"})

    def opt_time(key):
        try:
            return clock12(_secs(raw[key]))
        except (KeyError, ValueError):
            return None

    return {
        "date": d.isoformat(),
        "weekday": d.strftime("%A"),
        "place": cfg["place"], "lat": cfg["lat"], "lon": cfg["lon"], "tz": "IST (UTC+5:30)",
        "sunrise": hms(sunrise), "sunset": hms(sunset),
        "sunrise_text": clock12(sunrise), "sunset_text": clock12(sunset),
        "moonrise_text": opt_time("moonrise"), "moonset_text": opt_time("moonset"),
        "tithi": {"number": tnum, "in_paksha": in_paksha, "name": tithi_name, "paksha": paksha,
                  "ends": _end_iso(t.get("end_time"), d, sunrise_dt),
                  "ends_text": end_text(_end_iso(t.get("end_time"), d, sunrise_dt), d),
                  "deity": t["details"].get("deity"), "special": t["details"].get("special")},
        "paksha": paksha,
        "nakshatra": element(n, "nak_number", nname, ruler="ruler", deity="deity"),
        "yoga": element(y, "yog_number", yname, meaning="meaning", special="special"),
        "karana": element(k, "karan_number", kname, deity="deity"),
        "lunar_month": {"amanta": maah.get("amanta"), "purnimanta": maah.get("purnimanta"),
                        "adhik": bool(maah.get("adhik_status"))},
        "ritu": raw.get("ritu"), "ayana": raw.get("ayana"),
        "sun_sign": raw.get("sun_sign"), "moon_sign": raw.get("moon_sign"),
        "vikram_samvat": raw.get("vikram_samvat"), "vikram_name": raw.get("vkram_samvat_name"),
        "shaka_samvat": raw.get("shaka_samvat"), "shaka_name": raw.get("shaka_samvat_name"),
        "disha_shool": raw.get("disha_shool"), "moon_nivas": raw.get("moon_nivas"),
        "nak_shool": raw.get("nak_shool"), "panchang_yog": (raw.get("panchang_yog") or "").strip() or None,
        "timings": timings,
    }


def full_rows(p):
    """Rows for the 'Full Panchang' table: [(group, label, value)]."""
    def add(rows, group, label, value):
        if value not in (None, "", []):
            rows.append({"group": group, "label": label, "value": str(value)})
    r = []
    add(r, "Day", "Date", f"{p['weekday']}, {datetime.fromisoformat(p['date']):%d %b %Y}")
    add(r, "Day", "Place", f"{p['place']} ({p['lat']:.4f}, {p['lon']:.4f}), {p['tz']}")
    t, n, y, k, lm = p["tithi"], p["nakshatra"], p["yoga"], p["karana"], p["lunar_month"]
    add(r, "Five limbs", "Tithi", f"{t['paksha'] or ''} {t['name']}".strip())
    add(r, "Five limbs", "Tithi ends", t["ends_text"])
    add(r, "Five limbs", "Nakshatra", n["name"])
    add(r, "Five limbs", "Nakshatra ends", n["ends_text"])
    add(r, "Five limbs", "Nakshatra ruler", n.get("ruler"))
    add(r, "Five limbs", "Yoga", y["name"])
    add(r, "Five limbs", "Yoga ends", y["ends_text"])
    add(r, "Five limbs", "Karana", k["name"])
    add(r, "Five limbs", "Karana ends", k["ends_text"])
    add(r, "Calendar", "Paksha", p["paksha"])
    month = lm["amanta"] and f"{lm['amanta']} (Amanta, used in Karnataka)"
    add(r, "Calendar", "Lunar month", month)
    add(r, "Calendar", "Purnimanta name", lm["purnimanta"])
    add(r, "Calendar", "Adhika month", "Yes" if lm["adhik"] else "No")
    add(r, "Calendar", "Ritu (season)", p["ritu"])
    add(r, "Calendar", "Ayana", p["ayana"])
    vs = p["vikram_samvat"] and f"{p['vikram_samvat']}" + (f" ({p['vikram_name']})" if p["vikram_name"] else "")
    ss = p["shaka_samvat"] and f"{p['shaka_samvat']}" + (f" ({p['shaka_name']})" if p["shaka_name"] else "")
    add(r, "Calendar", "Vikram Samvat", vs)
    add(r, "Calendar", "Shaka Samvat", ss)
    add(r, "Sun and Moon", "Sunrise", p["sunrise_text"])
    add(r, "Sun and Moon", "Sunset", p["sunset_text"])
    add(r, "Sun and Moon", "Moonrise", p["moonrise_text"])
    add(r, "Sun and Moon", "Moonset", p["moonset_text"])
    add(r, "Sun and Moon", "Sun sign", p["sun_sign"])
    add(r, "Sun and Moon", "Moon sign", p["moon_sign"])
    for tm in p["timings"]:
        add(r, "Timings", tm["name"], tm["text"])
    for label, seq in (p.get("sequence") or {}).items():
        parts = [s["name"] + (f" (until {s['ends_text']})" if s["ends_text"] else " (continues past the next sunrise)")
                 for s in seq]
        add(r, "Changes between this sunrise and the next", label, " then ".join(parts))
    add(r, "Other", "Disha shool", p["disha_shool"])
    add(r, "Other", "Moon nivas", p["moon_nivas"])
    add(r, "Other", "Special yoga of the day", p["panchang_yog"])
    return r


# ------------------------------------------------------------------ cache + orchestration
def cache_key(cfg, d: date):
    return f"{PROVIDER}|{cfg['lat']:.4f},{cfg['lon']:.4f}|{d.isoformat()}"


def _cache_get(db, key):
    row = db.execute("SELECT payload, fetched_at FROM panchang_cache WHERE cache_key=?", (key,)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["payload"]), datetime.fromisoformat(row["fetched_at"])
    except ValueError:
        return None


def _cache_put(db, key, d, raw, now):
    db.execute("""INSERT INTO panchang_cache (cache_key, day, payload, fetched_at) VALUES (?,?,?,?)
                  ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload, fetched_at=excluded.fetched_at""",
               (key, d.isoformat(), json.dumps(raw), now.strftime("%Y-%m-%d %H:%M:%S")))


@functools.lru_cache(maxsize=1024)
def _local_cached(d, lat, lon, place):
    return ephemeris.compute(d, lat, lon, place)


def local_panchang(d: date, cfg):
    """Panchang calculated on this server from the Sun's and Moon's positions (see ephemeris.py)."""
    return copy.deepcopy(_local_cached(d, cfg["lat"], cfg["lon"], cfg["place"]))


def get_panchang(db, d: date, cfg, now: datetime, before_fetch=None, log=None):
    """Return {'ok','data','cached','stale','source','fallback','error'}.
    Order: fresh API cache -> live API -> stale API cache (flagged) -> local calculation -> error.
    'source' is 'api' or 'local'. 'fallback' says why the API was not used when source is 'local'."""
    key = cache_key(cfg, d)
    hit = _cache_get(db, key)
    if hit:
        raw, fetched = hit
        if now - fetched < timedelta(days=CACHE_TTL_DAYS):
            try:
                return _ok(normalize(raw, d, cfg), cached=True, stale=False)
            except PanchangError:
                hit = None      # unusable cache row: fall through to a live call

    def fail(err):
        if hit:                 # an old API answer beats a calculated one
            try:
                return _ok(normalize(hit[0], d, cfg), cached=True, stale=True)
            except PanchangError:
                pass
        try:
            data = local_panchang(d, cfg)
        except Exception as exc:                    # the calculation should never fail; report if it does
            if log:
                log(f"Local Panchang calculation for {d} failed: {exc!r}")
            return {"ok": False, "data": None, "cached": False, "stale": False, "source": None, "fallback": None,
                    "error": {"code": err.code, "message": err.public_message, "detail": err.detail}}
        out = _ok(data, cached=False, stale=False)
        out["source"] = "local"
        out["fallback"] = {"code": err.code, "message": err.public_message, "detail": err.detail}
        return out

    if not is_configured(cfg):
        return fail(PanchangError("not_configured", "Set ASTROLOGY_API_USER_ID and ASTROLOGY_API_KEY"))
    memo = _fail_memo.get(key)
    if memo and memo[0] > time.monotonic():
        return fail(memo[1])
    if before_fetch and not before_fetch():
        return fail(PanchangError("throttled", "per-client limit on live Panchang lookups"))
    try:
        raw = fetch_raw(cfg, d)
        data = normalize(raw, d, cfg)       # validate before caching
    except PanchangError as e:
        _fail_memo[key] = (time.monotonic() + FAIL_MEMO_SECONDS, e)
        if log:
            log(f"Panchang lookup for {d} failed: {e}")
        return fail(e)
    _fail_memo.pop(key, None)
    _cache_put(db, key, d, raw, now)
    return _ok(data, cached=False, stale=False)


def _ok(data, cached, stale):
    return {"ok": True, "data": data, "cached": cached, "stale": stale, "source": "api", "fallback": None, "error": None}


# ------------------------------------------------------------------ observances derived from the API's tithi
def observances(p):
    """Tithi-based occasions, derived from the API's tithi (never invented)."""
    if not p:
        return []
    t = p["tithi"]
    n, pk = t.get("in_paksha"), (t.get("paksha") or "")
    out = []
    if n == 15:
        out.append({"key": "purnima" if pk == "Shukla" else "amavasya",
                    "name": "Purnima (full moon)" if pk == "Shukla" else "Amavasya (new moon)"})
    elif n == 11:
        out.append({"key": "ekadashi", "name": f"Ekadashi ({pk} paksha)"})
    elif n == 8:
        out.append({"key": "ashtami", "name": f"Ashtami ({pk} paksha)"})
    return out
