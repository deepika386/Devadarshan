"""Panchang-based crowd insight.

A short, honest explanation of how the day's religious occasion may affect footfall.
It is deliberately NOT a number: it does not change the existing crowd scores, which keep
working even when the Panchang API is unavailable. No live crowd data exists, so every
statement here is a qualitative rule of thumb drawn from public temple guides.

What the public sources support for this temple:
  * Tuesdays, Fridays and Sundays are the busiest days, centred on the Rahukala puja
    (devotees light lamps in lemon-peel cups during Rahu Kalam on those days).
  * Festivals such as Navaratri, Shakambari Purnima and the Rathotsava bring big crowds.
What they do not support: any link between nakshatra, yoga, karana or a muhurta window and
footfall, so those are never used to predict crowds.
"""
import crowd

DEVI_WEEKDAYS = {1: "Tuesday", 4: "Friday", 6: "Sunday"}
LEVELS = ["normal", "slight", "raised", "high"]
LABELS = {
    "normal": "Typical day",
    "slight": "May be slightly busier",
    "raised": "Likely busier than usual",
    "high": "Likely much busier than usual",
}
FESTIVAL_LEVEL = {3: "high", 2: "raised", 1: "slight"}


def _fmt(minutes):
    h, m = divmod(int(minutes), 60)
    return f"{(h % 12) or 12}:{m:02d} {'am' if h < 12 else 'pm'}"


def overlapping_slots(start_s, end_s):
    """Bookable slots that overlap a window given in seconds since midnight."""
    a, b = start_s / 60, end_s / 60
    out = []
    for s, e, _w in crowd.SLOT_TEMPLATES:
        sm = int(s[:2]) * 60 + int(s[3:])
        em = int(e[:2]) * 60 + int(e[3:])
        if sm < b and em > a:
            out.append(f"{_fmt(sm)} to {_fmt(em)}")
    return out


def build(d, panchang, festival, obs, snapshot):
    """d: date; panchang: normalised dict or None; festival: dict or None;
    obs: list of observances; snapshot: existing crowd-system summary for the date."""
    level = 0
    points = []
    weekday_idx = d.weekday()
    devi_day = weekday_idx in DEVI_WEEKDAYS
    rahu = next((t for t in (panchang or {}).get("timings", []) if t["key"] == "rahu"), None)
    rahu_slots = overlapping_slots(rahu["start_s"], rahu["end_s"]) if rahu else []

    if festival:
        level = max(level, LEVELS.index(FESTIVAL_LEVEL.get(festival["level"], "slight")))
        points.append(f"{festival['name']} falls on this date. {festival['note']}")

    if devi_day:
        level = max(level, LEVELS.index("raised"))
        name = DEVI_WEEKDAYS[weekday_idx]
        points.append(f"{name} is one of the temple's busiest days, when many devotees come for the Rahukala puja.")
        if rahu and rahu_slots:
            points.append(f"Rahu Kalam today is {rahu['text']}. The slots overlapping it ({'; '.join(rahu_slots)}) "
                          f"are likely to be the busiest, so an earlier or later slot may be calmer.")
        elif rahu:
            points.append(f"Rahu Kalam today is {rahu['text']}, which falls between the bookable darshan slots. "
                          f"Devotees may still gather for the puja, so the slots just before or after it could be busier.")
        else:
            points.append("Today's Rahu Kalam timing is unavailable right now, so the busiest window cannot be pinpointed.")
    elif rahu:
        points.append("Rahukala puja is a Tuesday, Friday and Sunday tradition here, so today's Rahu Kalam "
                      "is not expected to draw extra crowds.")

    for o in obs:
        if o["key"] in ("purnima", "amavasya", "ekadashi", "ashtami"):
            extra = {"ashtami": " Ashtami is traditionally linked with Devi worship."}.get(o["key"], "")
            points.append(f"The Panchang shows {o['name']} at sunrise.{extra} Some additional devotees may visit, "
                          f"but this is usually a modest effect compared with festivals or Tuesday, Friday and Sunday.")
            level = max(level, LEVELS.index("slight"))

    if panchang is None:
        points.append("Tithi-based occasions (such as Purnima or Ekadashi) cannot be checked while the Panchang service is unavailable.")
    points.append("Nakshatra, yoga, karana and muhurta windows (including Abhijit Muhurta) are shown for information. "
                  "They are not known to change footfall, and a favourable Panchang does not by itself mean a large crowd.")

    key = LEVELS[level]
    if key == "normal" and panchang is None:
        summary = ("No festival and not a Tuesday, Friday or Sunday: expect an ordinary day's footfall. "
                   "The day's tithi could not be checked because the Panchang service is unavailable.")
    elif key == "normal":
        summary = "No festival, no Tuesday, Friday or Sunday pattern and no notable tithi: expect an ordinary day's footfall."
    elif festival and festival["level"] >= 3:
        summary = f"{festival['name']} is a major occasion, so footfall is likely to be well above normal."
    elif festival:
        summary = f"{festival['name']} may bring more devotees than a usual day."
    elif devi_day:
        summary = f"{DEVI_WEEKDAYS[weekday_idx]} is a regular busy day for this temple, with the rush centred on Rahu Kalam."
    else:
        summary = "A tithi of religious interest may bring a few extra devotees."

    return {
        "level": key, "label": LABELS[key], "summary": summary, "points": points,
        "rahu_slots": rahu_slots,
        "basis": "Qualitative rules from public temple guides. Not a measurement: no live crowd data exists.",
        "system_estimate": snapshot["category"],
        "system_estimate_basis": snapshot["basis"],
    }
