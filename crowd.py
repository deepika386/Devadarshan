"""Rule-based crowd estimates for DevaDarshan.

IMPORTANT: these are *system estimates*, not official or live attendance figures.
They use only: weekday, time-slot, known festival dates, bookings made through this app,
and check-ins recorded by staff using this app. Walk-in devotees are not counted.
The weights below are simple rules of thumb (assumptions), not measured data. Only the
"Tuesday / Friday / Sunday are busier" pattern comes from public sources.
"""
import json
import os
from datetime import date, datetime

BASE = os.path.dirname(os.path.abspath(__file__))

# (start, end, slot weight). Slots sit inside the temple's published darshan hours.
SLOT_TEMPLATES = [
    ("06:30", "08:00", 2),
    ("08:00", "10:00", 2),
    ("10:00", "12:00", 1),
    ("12:00", "13:00", 1),
    ("16:30", "18:00", 2),
    ("18:00", "19:30", 3),
    ("19:30", "20:30", 2),
]

# Monday=0 ... Sunday=6. Tue/Fri/Sun are described as busiest by public temple guides.
WEEKDAY_POINTS = {0: 1, 1: 3, 2: 1, 3: 1, 4: 3, 5: 2, 6: 3}
WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def load_festivals():
    with open(os.path.join(BASE, "data", "festivals.json"), encoding="utf-8") as f:
        return json.load(f)


def festival_on(d: date, festivals=None):
    """Return the highest-level festival covering date `d`, or None."""
    festivals = festivals if festivals is not None else load_festivals()["festivals"]
    best = None
    for fest in festivals:
        if fest["start"] <= d.isoformat() <= fest["end"]:
            if best is None or fest["level"] > best["level"]:
                best = fest
    return best


def upcoming_festivals(today: date, limit=6):
    items = [f for f in load_festivals()["festivals"] if f["end"] >= today.isoformat()]
    return sorted(items, key=lambda f: f["start"])[:limit]


def occupancy_points(ratio: float) -> int:
    if ratio >= 0.8:
        return 3
    if ratio >= 0.5:
        return 2
    if ratio >= 0.25:
        return 1
    return 0


def category_for(score: int) -> str:
    if score <= 3:
        return "Low"
    if score <= 6:
        return "Moderate"
    return "High"


def estimate(d: date, slot_weight: int, booked: int, checked_in: int, capacity: int, festival=None):
    """Score one slot. Returns dict with category, score and the reasons behind it."""
    load = max(booked, checked_in)  # recorded check-ins can never make a slot look emptier
    ratio = load / capacity if capacity else 0
    wd = WEEKDAY_POINTS[d.weekday()]
    fest = festival["level"] if festival else 0
    occ = occupancy_points(ratio)
    score = wd + slot_weight + fest + occ
    reasons = [f"{WEEKDAY_NAMES[d.weekday()]}: +{wd}", f"time of day: +{slot_weight}"]
    if festival:
        reasons.append(f"{festival['name']}: +{fest}")
    reasons.append(f"{load} of {capacity} places recorded: +{occ}")
    return {"score": score, "category": category_for(score), "ratio": round(ratio, 2), "reasons": reasons}


def slot_weight(start: str) -> int:
    for s, _e, w in SLOT_TEMPLATES:
        if s == start:
            return w
    return 2


def day_summary(slot_estimates):
    """Overall category for a day = category of the average slot score."""
    if not slot_estimates:
        return "Low"
    avg = sum(e["score"] for e in slot_estimates) / len(slot_estimates)
    return category_for(round(avg))


def recommend(slot_rows, now: datetime, limit=3):
    """Pick the calmest slots that still have room and haven't ended."""
    ok = [s for s in slot_rows if s["remaining"] > 0 and not s["ended"]]
    ok.sort(key=lambda s: (s["estimate"]["score"], -s["remaining"], s["start_time"]))
    return ok[:limit]
