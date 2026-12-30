"""Annaprasadam management: reservation capacity, collection timings, statistics and alerts.

What already existed (unchanged): the booking checkbox, the four-checkpoint scans, the separate Annaprasadam
zone with its own occupancy and capacity (zones.py), and the duplicate / out-of-order / not-booked checks.

What this module adds:
  * an admin-set reservation capacity and collection time window for each booking slot,
  * a capacity check when a devotee books (no overbooking),
  * reservation / collected / pending statistics, per time slot and for the day,
  * "nearly full" and "full" alerts for each slot's Annaprasadam capacity.

Counts are in people (visitors), like every other capacity in the app. Capacities here are demo settings.
"""
from datetime import date, datetime, timedelta

import crowd
import zones

DEFAULT_ALERT_PERCENT = 85
TIME_FMT = "%H:%M"


# ------------------------------------------------------------------ settings
def get_setting(db, key, default):
    r = db.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_setting(db, key, value):
    db.execute("INSERT INTO app_settings (key, value) VALUES (?,?) "
               "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def seed(conn, default_capacity):
    """One config row per slot time (idempotent). No time limit by default, so nothing changes until an admin sets one."""
    for start, _end, _w in crowd.SLOT_TEMPLATES:
        conn.execute("INSERT OR IGNORE INTO prasadam_config (slot_start, capacity) VALUES (?,?)", (start, default_capacity))


def alert_percent(db):
    try:
        return int(get_setting(db, "prasadam_alert_percent", DEFAULT_ALERT_PERCENT))
    except ValueError:
        return DEFAULT_ALERT_PERCENT


def config(db):
    """{slot_start: row} in slot order."""
    rows = {r["slot_start"]: dict(r) for r in db.execute("SELECT * FROM prasadam_config").fetchall()}
    return {s: rows[s] for s, _e, _w in crowd.SLOT_TEMPLATES if s in rows}


def _valid_time(text):
    try:
        datetime.strptime(text, TIME_FMT)
        return True
    except ValueError:
        return False


def update_slot(db, slot_start, capacity, collect_from, collect_until):
    """Admin edit of one slot's Annaprasadam capacity and collection window. Returns (ok, message)."""
    if slot_start not in {s for s, _e, _w in crowd.SLOT_TEMPLATES}:
        return False, "Unknown slot."
    try:
        cap = int(capacity)
    except (TypeError, ValueError):
        return False, "Capacity must be a whole number."
    if not 0 <= cap <= 1000:
        return False, "Capacity must be between 0 and 1000 people."
    cf, cu = (collect_from or "").strip(), (collect_until or "").strip()
    for t in (cf, cu):
        if t and not _valid_time(t):
            return False, "Times must look like 12:30."
    if bool(cf) != bool(cu):
        return False, "Set both the start and the end of the collection time, or leave both empty for no limit."
    if cf and cf >= cu:
        return False, "The collection end time must be after the start time."
    db.execute("UPDATE prasadam_config SET capacity=?, collect_from=?, collect_until=? WHERE slot_start=?",
               (cap, cf or None, cu or None, slot_start))
    return True, "Saved."


def set_alert_percent(db, value):
    try:
        pct = int(value)
    except (TypeError, ValueError):
        return False, "The alert level must be a whole number."
    if not 50 <= pct <= 99:
        return False, "The alert level must be between 50% and 99%."
    set_setting(db, "prasadam_alert_percent", pct)
    return True, "Saved."


# ------------------------------------------------------------------ booking-time capacity (no overbooking)
def reserved_people(db, slot_id):
    """People holding an Annaprasadam reservation in this slot (confirmed, or unpaid and still held)."""
    return db.execute("""SELECT COALESCE(SUM(visitors),0) AS n FROM bookings
                         WHERE slot_id=? AND annaprasadam=1 AND status IN ('confirmed','pending_payment')""",
                      (slot_id,)).fetchone()["n"]


def capacity_for(db, start_time):
    r = db.execute("SELECT capacity FROM prasadam_config WHERE slot_start=?", (start_time,)).fetchone()
    return r["capacity"] if r else 0


def room_left(db, slot_id, start_time):
    return max(0, capacity_for(db, start_time) - reserved_people(db, slot_id))


def has_room(db, slot_id, start_time, visitors):
    """True when `visitors` more people can reserve Annaprasadam in this slot. Call inside the caller's transaction."""
    return reserved_people(db, slot_id) + visitors <= capacity_for(db, start_time)


def left_by_slot(db, slot_rows):
    """{slot_id: places left} for a list of slot rows (dicts with id, start_time). Used by the booking page."""
    return {r["id"]: room_left(db, r["id"], r["start_time"]) for r in slot_rows}


# ------------------------------------------------------------------ collection window
# The window itself is enforced at Annaprasadam Entry by zones.movement_status (code OUTSIDE_COLLECTION_TIME);
# no window set for a slot = no limit.


def _fmt12(hhmm):
    h, m = map(int, hhmm.split(":"))
    return f"{(h % 12) or 12}:{m:02d} {'am' if h < 12 else 'pm'}"


# ------------------------------------------------------------------ statistics and alerts
def slot_stats(db, day: date, now: datetime):
    """One dict per booking slot on `day`: capacity, reserved, collected, pending, inside the area now, % used, status."""
    cfg = config(db)
    warn = alert_percent(db)
    out = []
    slots = db.execute("SELECT id, start_time, end_time FROM slots WHERE slot_date=? ORDER BY start_time", (day.isoformat(),)).fetchall()
    for s in slots:
        c = cfg.get(s["start_time"], {"capacity": 0, "collect_from": None, "collect_until": None})
        r = db.execute("""
            SELECT COALESCE(SUM(CASE WHEN status='confirmed' THEN visitors END),0)                                      AS reserved,
                   COALESCE(SUM(CASE WHEN status='pending_payment' THEN visitors END),0)                                AS held,
                   COALESCE(SUM(CASE WHEN status='confirmed' AND prasadam_collected_at IS NOT NULL THEN visitors END),0) AS collected,
                   COUNT(CASE WHEN status='confirmed' THEN 1 END)                                                       AS groups
            FROM bookings WHERE slot_id=? AND annaprasadam=1""", (s["id"],)).fetchone()
        inside = db.execute("""SELECT COALESCE(SUM(z.visitors),0) AS n FROM zone_presence z JOIN bookings b ON b.id=z.booking_id
                               WHERE b.slot_id=? AND z.zone_key='annaprasadam' AND z.visit_day=? AND z.since>=?""",
                            (s["id"], now.strftime("%Y-%m-%d"), zones.stamp(now - timedelta(hours=zones.STALE_HOURS)))).fetchone()["n"]
        used = r["reserved"] + r["held"]
        cap = c["capacity"]
        pct = round(used * 100.0 / cap, 1) if cap else (100.0 if used else 0.0)
        out.append({
            "slot_id": s["id"], "start": s["start_time"], "end": s["end_time"],
            "capacity": cap, "reserved": r["reserved"], "held": r["held"], "groups": r["groups"],
            "collected": r["collected"], "pending": r["reserved"] - r["collected"], "inside": inside,
            "left": max(0, cap - used), "percent": pct,
            "status": "full" if used >= cap and (cap or used) else "approaching" if pct >= warn else "ok",
            "collect_from": c["collect_from"], "collect_until": c["collect_until"],
        })
    return out


def day_totals(stats):
    keys = ("capacity", "reserved", "held", "collected", "pending", "inside")
    t = {k: sum(s[k] for s in stats) for k in keys}
    t["percent"] = round((t["reserved"] + t["held"]) * 100.0 / t["capacity"], 1) if t["capacity"] else 0
    t["collected_percent"] = round(t["collected"] * 100.0 / t["reserved"], 1) if t["reserved"] else 0
    return t


def alerts(db, stats, now):
    """Alerts for the day's slots plus the Annaprasadam area itself (its own occupancy against its own capacity)."""
    out = []
    warn = alert_percent(db)
    for s in stats:
        label = f"{_fmt12(s['start'])} to {_fmt12(s['end'])}"
        if s["status"] == "full":
            out.append({"level": "full", "text": f"Annaprasadam is fully reserved for the {label} slot "
                                                 f"({s['reserved'] + s['held']} of {s['capacity']} people). New bookings cannot add it."})
        elif s["status"] == "approaching":
            out.append({"level": "approaching", "text": f"Annaprasadam for the {label} slot is {s['percent']:.0f}% reserved "
                                                        f"({s['left']} places left, alert level {warn}%)."})
    area = next((z for z in zones.zone_rows(db, now) if z["key"] == "annaprasadam"), None)
    if area and area["status"] != "ok":
        out.append({"level": "full" if area["status"] == "full" else "approaching",
                    "text": f"The Annaprasadam area itself is {area['percent']:.0f}% full right now ({area['occupancy']} of {area['capacity']} people)."})
    return out


def area_state(db, now):
    """Live occupancy of the separate Annaprasadam area (from the zone system)."""
    return next((z for z in zones.zone_rows(db, now) if z["key"] == "annaprasadam"), None)
