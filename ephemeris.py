"""Local Panchang calculation for Bengaluru (IST), used when the Panchang API is not configured or is down.

This is real astronomy, not stored data: positions of the Sun and Moon come from the standard
low-order series in Jean Meeus, "Astronomical Algorithms" (2nd ed., ch. 25 and 47), converted to the
sidereal zodiac with the Lahiri ayanamsa, exactly the convention used by Indian Panchangs.
Accuracy: tithi/nakshatra/yoga/karana change times are normally within about 1 to 3 minutes of printed
Panchangs (see tests/test_ephemeris.py, which checks published Bengaluru values). Sunrise and sunset use
the usual 0.833 degree rule, sea level, and are good to about a minute.
"""
import math
from datetime import date, datetime, timedelta

IST_HOURS = 5.5
LAT, LON = 12.9716, 77.5946           # Bengaluru (overridable by the caller)

TITHIS = ["Pratipada", "Dwitiya", "Tritiya", "Chaturthi", "Panchami", "Shashthi", "Saptami", "Ashtami",
          "Navami", "Dashami", "Ekadashi", "Dwadashi", "Trayodashi", "Chaturdashi"]
NAKSHATRAS = ["Ashwini", "Bharani", "Krittika", "Rohini", "Mrigashirsha", "Ardra", "Punarvasu", "Pushya", "Ashlesha",
              "Magha", "Purva Phalguni", "Uttara Phalguni", "Hasta", "Chitra", "Swati", "Vishakha", "Anuradha",
              "Jyeshtha", "Mula", "Purva Ashadha", "Uttara Ashadha", "Shravana", "Dhanishta", "Shatabhisha",
              "Purva Bhadrapada", "Uttara Bhadrapada", "Revati"]
NAK_RULERS = ["Ketu", "Venus", "Sun", "Moon", "Mars", "Rahu", "Jupiter", "Saturn", "Mercury"] * 3
YOGAS = ["Vishkambha", "Priti", "Ayushman", "Saubhagya", "Shobhana", "Atiganda", "Sukarma", "Dhriti", "Shula", "Ganda",
         "Vriddhi", "Dhruva", "Vyaghata", "Harshana", "Vajra", "Siddhi", "Vyatipata", "Variyana", "Parigha", "Shiva",
         "Siddha", "Sadhya", "Shubha", "Shukla", "Brahma", "Indra", "Vaidhriti"]
KARANA_CYCLE = ["Bava", "Balava", "Kaulava", "Taitila", "Gara", "Vanija", "Vishti"]
RASHIS = ["Mesha", "Vrishabha", "Mithuna", "Karka", "Simha", "Kanya", "Tula", "Vrischika", "Dhanu", "Makara", "Kumbha", "Meena"]
# lunar month named after the sidereal sign the Sun is in at the new moon that starts it (Amanta)
MONTH_BY_RASHI = {"Meena": "Chaitra", "Mesha": "Vaishakha", "Vrishabha": "Jyeshtha", "Mithuna": "Ashadha",
                  "Karka": "Shravana", "Simha": "Bhadrapada", "Kanya": "Ashwayuja", "Tula": "Kartika",
                  "Vrischika": "Margashira", "Dhanu": "Pausha", "Makara": "Magha", "Kumbha": "Phalguna"}
MONTH_ORDER = ["Chaitra", "Vaishakha", "Jyeshtha", "Ashadha", "Shravana", "Bhadrapada", "Ashwayuja", "Kartika",
               "Margashira", "Pausha", "Magha", "Phalguna"]
RITU = {"Chaitra": "Vasanta", "Vaishakha": "Vasanta", "Jyeshtha": "Grishma", "Ashadha": "Grishma",
        "Shravana": "Varsha", "Bhadrapada": "Varsha", "Ashwayuja": "Sharad", "Kartika": "Sharad",
        "Margashira": "Hemanta", "Pausha": "Hemanta", "Magha": "Shishira", "Phalguna": "Shishira"}
# eighth-of-the-day positions (1-based) by weekday, Monday = 0
RAHU = {0: 2, 1: 7, 2: 5, 3: 6, 4: 4, 5: 3, 6: 8}
YAMA = {0: 4, 1: 3, 2: 2, 3: 1, 4: 7, 5: 6, 6: 5}
GULIKA = {0: 6, 1: 5, 2: 4, 3: 3, 4: 2, 5: 1, 6: 7}

# Meeus table 47.A (longitude terms): D, M, M', F, coefficient (1e-6 degree)
_MOON = [
    (0, 0, 1, 0, 6288774), (2, 0, -1, 0, 1274027), (2, 0, 0, 0, 658314), (0, 0, 2, 0, 213618), (0, 1, 0, 0, -185116),
    (0, 0, 0, 2, -114332), (2, 0, -2, 0, 58793), (2, -1, -1, 0, 57066), (2, 0, 1, 0, 53322), (2, -1, 0, 0, 45758),
    (0, 1, -1, 0, -40923), (1, 0, 0, 0, -34720), (0, 1, 1, 0, -30383), (2, 0, 0, -2, 15327), (0, 0, 1, 2, -12528),
    (0, 0, 1, -2, 10980), (4, 0, -1, 0, 10675), (0, 0, 3, 0, 10034), (4, 0, -2, 0, 8548), (2, 1, -1, 0, -7888),
    (2, 1, 0, 0, -6766), (1, 0, -1, 0, -5163), (1, 1, 0, 0, 4987), (2, -1, 1, 0, 4036), (2, 0, 2, 0, 3994),
    (4, 0, 0, 0, 3861), (2, 0, -3, 0, 3665), (0, 1, -2, 0, -2689), (2, 0, -1, 2, -2602), (2, -1, -2, 0, 2390),
    (1, 0, 1, 0, -2348), (2, -2, 0, 0, 2236), (0, 1, 2, 0, -2120), (0, 2, 0, 0, -2069), (2, -2, -1, 0, 2048),
    (2, 0, 1, -2, -1773), (2, 0, 0, 2, -1595), (4, -1, -1, 0, 1215), (0, 0, 2, 2, -1110), (3, 0, -1, 0, -892),
    (2, 1, 1, 0, -810), (4, -1, -2, 0, 759), (0, 2, -1, 0, -713), (2, 2, -1, 0, -700), (2, 1, -2, 0, 691),
    (2, -1, 0, -2, 596), (4, 0, 1, 0, 549), (0, 0, 4, 0, 537), (4, -1, 0, 0, 520), (1, 0, -2, 0, -487),
    (2, 1, 0, -2, -399), (0, 0, 2, -2, -381), (1, 1, 1, 0, 351), (3, 0, -2, 0, -340), (4, 0, -3, 0, 330),
    (2, -1, 2, 0, 327), (0, 2, 1, 0, -323), (1, 1, -1, 0, 299), (2, 0, 3, 0, 294),
]


def _rad(x):
    return math.radians(x % 360.0)


def jd_ut(dt: datetime):
    """Julian day (UT) for a naive IST datetime."""
    ut = dt - timedelta(hours=IST_HOURS)
    y, m = ut.year, ut.month
    if m <= 2:
        y, m = y - 1, m + 12
    a = y // 100
    b = 2 - a + a // 4
    day = ut.day + (ut.hour + (ut.minute + (ut.second + ut.microsecond / 1e6) / 60) / 60) / 24
    return int(365.25 * (y + 4716)) + int(30.6001 * (m + 1)) + day + b - 1524.5


def from_jd(jd):
    """Naive IST datetime for a Julian day (UT)."""
    jd += 0.5
    z, f = int(jd), jd - int(jd)
    a = z if z < 2299161 else z + 1 + int((z - 1867216.25) / 36524.25) - int(int((z - 1867216.25) / 36524.25) / 4)
    b = a + 1524
    c = int((b - 122.1) / 365.25)
    d = int(365.25 * c)
    e = int((b - d) / 30.6001)
    day = b - d - int(30.6001 * e) + f
    month = e - 1 if e < 14 else e - 13
    year = c - 4716 if month > 2 else c - 4715
    dd = int(day)
    secs = round((day - dd) * 86400)
    return datetime(year, month, dd) + timedelta(seconds=secs, hours=IST_HOURS)


def delta_t(year):
    t = min(max(year - 2000, 5), 50)         # Espenak & Meeus polynomial for 2005-2050
    return 62.92 + 0.32217 * t + 0.005589 * t * t


def _T(jd):
    year = 2000 + (jd - 2451545.0) / 365.25
    return (jd + delta_t(year) / 86400.0 - 2451545.0) / 36525.0


def moon_longitude(jd):
    """Geocentric tropical longitude of the Moon in degrees (mean equinox of date, no nutation)."""
    T = _T(jd)
    Lp = 218.3164477 + 481267.88123421 * T - 0.0015786 * T**2 + T**3 / 538841 - T**4 / 65194000
    D = 297.8501921 + 445267.1114034 * T - 0.0018819 * T**2 + T**3 / 545868 - T**4 / 113065000
    M = 357.5291092 + 35999.0502909 * T - 0.0001536 * T**2 + T**3 / 24490000
    Mp = 134.9633964 + 477198.8675055 * T + 0.0087414 * T**2 + T**3 / 69699 - T**4 / 14712000
    F = 93.2720950 + 483202.0175233 * T - 0.0036539 * T**2 - T**3 / 3526000 + T**4 / 863310000
    A1, A2 = 119.75 + 131.849 * T, 53.09 + 479264.290 * T
    E = 1 - 0.002516 * T - 0.0000074 * T**2
    s = 0.0
    for d, m, mp, f, c in _MOON:
        s += c * (E ** abs(m)) * math.sin(_rad(d * D + m * M + mp * Mp + f * F))
    s += 3958 * math.sin(_rad(A1)) + 1962 * math.sin(_rad(Lp - F)) + 318 * math.sin(_rad(A2))
    return (Lp + s / 1e6) % 360.0


def sun_longitude(jd):
    """Apparent tropical longitude of the Sun in degrees (no nutation)."""
    T = _T(jd)
    L0 = 280.46646 + 36000.76983 * T + 0.0003032 * T**2
    M = 357.52911 + 35999.05029 * T - 0.0001537 * T**2
    C = ((1.914602 - 0.004817 * T - 0.000014 * T**2) * math.sin(_rad(M))
         + (0.019993 - 0.000101 * T) * math.sin(_rad(2 * M)) + 0.000289 * math.sin(_rad(3 * M)))
    return (L0 + C - 0.00569) % 360.0


# Lahiri (Chitrapaksha) ayanamsa: value at J2000 plus general precession in longitude
AYANAMSA_J2000 = 23.8571


def ayanamsa(jd):
    T = _T(jd)
    return AYANAMSA_J2000 + (5028.796195 * T + 1.1054348 * T * T) / 3600.0


def sid_moon(jd):
    return (moon_longitude(jd) - ayanamsa(jd)) % 360.0


def sid_sun(jd):
    return (sun_longitude(jd) - ayanamsa(jd)) % 360.0


def elongation(jd):
    return (moon_longitude(jd) - sun_longitude(jd)) % 360.0


def yoga_angle(jd):
    return (sid_moon(jd) + sid_sun(jd)) % 360.0


# ------------------------------------------------------------------ root finding
def _next_boundaries(func, width, t0, t1):
    """All instants in (t0, t1] where the increasing angle func(t) crosses a multiple of `width`.
    Returns (index_at_t0, [(index_after_crossing, jd_of_crossing), ...])."""
    v0 = func(t0)
    idx0 = int(v0 // width)
    out, idx, lo = [], idx0, t0
    while True:
        target = (idx + 1) * width
        # unwrapped value relative to v0 so the 360 -> 0 wrap never confuses the search
        def f(t, target=target):
            return ((func(t) - v0) % 360.0) - (target - v0)
        if f(t1) < 0:
            break
        a, b = lo, t1
        for _ in range(48):
            m = (a + b) / 2
            if f(m) < 0:
                a = m
            else:
                b = m
        out.append(((idx + 1), b))
        idx += 1
        lo = b
    return idx0, out


def _new_moon_near(jd):
    """Instant of the new moon closest to jd (within about 15 days)."""
    t = jd
    for _ in range(6):
        e = elongation(t)
        e = e - 360.0 if e > 180 else e
        t -= e / 12.19
    a, b = t - 1.0, t + 1.0
    f = lambda x: ((elongation(x) + 180) % 360) - 180
    for _ in range(50):
        m = (a + b) / 2
        if f(m) < 0:
            a = m
        else:
            b = m
    return (a + b) / 2


# ------------------------------------------------------------------ sun rise/set
def _sun_ra_dec_eot(jd):
    T = _T(jd)
    lam = sun_longitude(jd)
    eps = 23.4392911 - 0.0130042 * T
    ra = math.degrees(math.atan2(math.cos(_rad(eps)) * math.sin(_rad(lam)), math.cos(_rad(lam)))) % 360
    dec = math.degrees(math.asin(math.sin(_rad(eps)) * math.sin(_rad(lam))))
    L0 = (280.46646 + 36000.76983 * T) % 360
    eot = ((L0 - 0.0057183 - ra + 180) % 360) - 180          # degrees
    return dec, eot * 4.0                                     # minutes


def sun_rise_set(d: date, lat=LAT, lon=LON):
    """Sunrise and sunset as naive IST datetimes."""
    res = {}
    for kind, sign in (("rise", -1), ("set", 1)):
        t_local = 6.0 if kind == "rise" else 18.0
        for _ in range(4):
            jd = jd_ut(datetime(d.year, d.month, d.day) + timedelta(hours=t_local))
            dec, eot = _sun_ra_dec_eot(jd)
            cosh = ((math.sin(math.radians(-0.833)) - math.sin(math.radians(lat)) * math.sin(math.radians(dec)))
                    / (math.cos(math.radians(lat)) * math.cos(math.radians(dec))))
            h = math.degrees(math.acos(max(-1, min(1, cosh)))) / 15.0          # hours
            noon_local = 12.0 - eot / 60.0 - (lon / 15.0 - IST_HOURS)
            t_local = noon_local + sign * h
        res[kind] = datetime(d.year, d.month, d.day) + timedelta(hours=t_local)
    return res["rise"], res["set"]


# ------------------------------------------------------------------ element helpers
def _karana_name(k):                    # k = 1..60
    if k == 1:
        return "Kimstughna"
    if k >= 58:
        return {58: "Shakuni", 59: "Chatushpada", 60: "Naga"}[k]
    return KARANA_CYCLE[(k - 2) % 7]


def _tithi_name(n):                     # n = 1..30
    if n == 15:
        return "Purnima"
    if n == 30:
        return "Amavasya"
    return TITHIS[(n - 1) % 15]


def _fmt12(dt):
    h, m = dt.hour, dt.minute + (1 if dt.second >= 30 else 0)
    if m == 60:
        h, m = (h + 1) % 24, 0
    return f"{(h % 12) or 12}:{m:02d} {'am' if h < 12 else 'pm'}"


def _end_text(dt, d):
    return _fmt12(dt) if dt.date() == d else f"{dt:%a} {dt.day} {dt:%b}, {_fmt12(dt)}"


def _hms(dt):
    return dt.strftime("%H:%M")


def _sequence(func, width, namer, jd0, jd1, d, extra=None):
    """Elements running from sunrise (jd0) to the next sunrise (jd1) with their end times."""
    idx0, crossings = _next_boundaries(func, width, jd0, jd1)
    seq, cur = [], idx0
    for nxt, jd in crossings:
        end = from_jd(jd)
        seq.append({"index": cur, "name": namer(cur), "ends": end.strftime("%Y-%m-%dT%H:%M:%S"),
                    "ends_text": _end_text(end, d)})
        cur = nxt
    seq.append({"index": cur, "name": namer(cur), "ends": None, "ends_text": None})
    return seq


def compute(d: date, lat=LAT, lon=LON, place="Bengaluru, Karnataka"):
    """Panchang for date d at local sunrise, in the same structure panchang.normalize() produces."""
    rise, sset = sun_rise_set(d, lat, lon)
    next_rise, _ = sun_rise_set(d + timedelta(days=1), lat, lon)
    jd0, jd1 = jd_ut(rise), jd_ut(next_rise)
    day_secs = (sset - rise).total_seconds()

    tith = _sequence(elongation, 12.0, lambda i: i + 1, jd0, jd1, d)          # index 0..29
    for s in tith:
        s["number"] = s["index"] + 1
        s["name"] = _tithi_name(s["number"])
    nak = _sequence(sid_moon, 360.0 / 27, lambda i: i, jd0, jd1, d)
    for s in nak:
        s["number"] = s["index"] % 27 + 1
        s["name"] = NAKSHATRAS[s["number"] - 1]
    yog = _sequence(yoga_angle, 360.0 / 27, lambda i: i, jd0, jd1, d)
    for s in yog:
        s["number"] = s["index"] % 27 + 1
        s["name"] = YOGAS[s["number"] - 1]
    kar = _sequence(elongation, 6.0, lambda i: i, jd0, jd1, d)
    for s in kar:
        s["number"] = s["index"] % 60 + 1
        s["name"] = _karana_name(s["number"])

    t0, n0, y0, k0 = tith[0], nak[0], yog[0], kar[0]
    paksha = "Shukla" if t0["number"] <= 15 else "Krishna"
    in_paksha = (t0["number"] - 1) % 15 + 1

    # lunar month (Amanta) from the new moon that began it
    guess_prev = jd0 - elongation(jd0) / 12.19
    nm_prev = _new_moon_near(guess_prev)
    if nm_prev > jd0:
        nm_prev = _new_moon_near(nm_prev - 29.5)
    nm_next = _new_moon_near(nm_prev + 29.53)
    r_prev, r_next = int(sid_sun(nm_prev) // 30) % 12, int(sid_sun(nm_next) // 30) % 12
    amanta = MONTH_BY_RASHI[RASHIS[r_prev]]
    adhik = r_prev == r_next
    if adhik:                       # the month with no sankranti is Adhika; it shares the next month's name
        amanta = MONTH_BY_RASHI[RASHIS[r_next]]
    nxt_name = MONTH_ORDER[(MONTH_ORDER.index(amanta) + 1) % 12]
    purnimanta = amanta if paksha == "Shukla" else nxt_name

    shaka = d.year - 78 if (d.month >= 4 or (d.month == 3 and amanta == "Chaitra")) else d.year - 79
    sun_sid, moon_sid = sid_sun(jd0), sid_moon(jd0)

    # timings from sunrise and sunset
    part = day_secs / 8
    def window(idx):
        return rise + timedelta(seconds=part * (idx - 1)), rise + timedelta(seconds=part * idx)
    muhurta = day_secs / 15
    windows = [
        ("abhijit", "Abhijit Muhurta", "auspicious", "Traditionally regarded as a favourable window around midday.",
         rise + timedelta(seconds=muhurta * 7), rise + timedelta(seconds=muhurta * 8)),
        ("rahu", "Rahu Kalam", "inauspicious", "Traditionally avoided for starting new work.", *window(RAHU[d.weekday()])),
        ("yama", "Yamagandam", "inauspicious", "Traditionally avoided for starting new work.", *window(YAMA[d.weekday()])),
        ("gulika", "Gulika Kalam", "inauspicious", "Traditionally avoided for starting new work.", *window(GULIKA[d.weekday()])),
    ]
    timings = []
    midnight = datetime(d.year, d.month, d.day)
    for key, name, kind, note, a, b in windows:
        a_s, b_s = int((a - midnight).total_seconds()), int((b - midnight).total_seconds())
        timings.append({"key": key, "name": name, "kind": kind, "note": note, "start": _hms(a), "end": _hms(b),
                        "start_s": a_s, "end_s": b_s, "text": f"{_fmt12(a)} to {_fmt12(b)}"})

    def el(seq0, **extra):
        return {"number": seq0["number"], "name": seq0["name"], "ends": seq0["ends"], "ends_text": seq0["ends_text"], **extra}

    uttarayana = sun_sid >= 270 or sun_sid < 90
    return {
        "date": d.isoformat(), "weekday": d.strftime("%A"),
        "place": place, "lat": lat, "lon": lon, "tz": "IST (UTC+5:30)",
        "sunrise": _hms(rise), "sunset": _hms(sset), "sunrise_text": _fmt12(rise), "sunset_text": _fmt12(sset),
        "moonrise_text": None, "moonset_text": None,
        "tithi": {"number": t0["number"], "in_paksha": in_paksha, "name": t0["name"], "paksha": paksha,
                  "ends": t0["ends"], "ends_text": t0["ends_text"], "deity": None, "special": None},
        "paksha": paksha,
        "nakshatra": el(n0, ruler=NAK_RULERS[n0["number"] - 1], deity=None),
        "yoga": el(y0, meaning=None, special=None),
        "karana": el(k0, deity=None),
        "lunar_month": {"amanta": amanta, "purnimanta": purnimanta, "adhik": adhik},
        "ritu": RITU[amanta], "ayana": "Uttarayana" if uttarayana else "Dakshinayana",
        "sun_sign": RASHIS[int(sun_sid // 30)], "moon_sign": RASHIS[int(moon_sid // 30)],
        "vikram_samvat": shaka + 135, "vikram_name": None, "shaka_samvat": shaka, "shaka_name": None,
        "disha_shool": None, "moon_nivas": None, "nak_shool": None, "panchang_yog": None,
        "timings": timings,
        "sequence": {"Tithi": tith, "Nakshatra": nak, "Yoga": yog, "Karana": kar},
    }
