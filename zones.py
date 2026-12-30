"""Zone-based crowd management for Sri Banashankari Amma Temple.

Route:  Main Entrance -> Queue Area -> Darshan Area -> Annaprasadam Area -> Main Exit -> (left the temple)

How the numbers are produced: every time staff scan a devotee's ticket QR at a checkpoint, the server
verifies the booking (confirmed, paid, checked in, right order, not a duplicate, zone has room) and moves
the whole group from its previous zone to the new one. Occupancy is therefore always the sum of the
groups currently in each zone: it is derived, never stored as a counter, so it cannot go negative.

IMPORTANT: counts cover only ticket holders scanned by staff. Walk-in devotees are not counted, and the
capacities are demo placeholders for the admin to set. Nothing here is official attendance.
"""
import math
import sqlite3
from datetime import datetime, timedelta

ZONES = [   # key, name, demo capacity (people)
    ("entrance", "Main Entrance", 150),
    ("queue", "Queue Area", 400),
    ("darshan", "Darshan Area", 250),
    ("annaprasadam", "Annaprasadam Area", 200),
    ("exit", "Main Exit", 150),
]
ORDER = {k: i for i, (k, _n, _c) in enumerate(ZONES)}
DEPARTED = "departed"
CHECKPOINTS = [(k, n) for k, n, _c in ZONES] + [(DEPARTED, "Leave temple (exit gate)")]
ANNA_OUT = "annaprasadam_out"   # Checkpoint 3 (leaving the Annaprasadam area). Not a zone: it moves the group on to the Main Exit zone.
FOUR_CHECKPOINTS = [            # the four QR checkpoints, in visit order (key, number, name)
    ("entrance", 1, "Main Temple Entry"),
    ("annaprasadam", 2, "Annaprasadam Entry"),
    (ANNA_OUT, 3, "Annaprasadam Exit"),
    (DEPARTED, 4, "Main Temple Exit"),
]
EXTRA_CHECKPOINTS = [("queue", "Queue Area"), ("darshan", "Darshan Area"), ("exit", "Main Exit area")]   # optional crowd-zone scans
MODES = ("open", "slow", "delay", "pause")
MODE_LABELS = {"open": "Open", "slow": "Slowed", "delay": "Delayed", "pause": "Paused"}

LOW_BELOW = 60          # percent: under this is Green
HIGH_FROM = 85          # percent: from this is Red (an "approaching capacity" alert); 100 = full
SLOW_WINDOW_MIN = 5
STALE_HOURS = 4         # a group not scanned for this long stops counting (missed exit scans)
TREND_HOURS = 3
STAMP = "%Y-%m-%d %H:%M:%S"


def stamp(dt):
    return dt.strftime(STAMP)


def seed(conn):
    """Create the five zones and the entry-control row if they are missing (safe to run every start)."""
    for i, (k, n, c) in enumerate(ZONES):
        conn.execute("INSERT OR IGNORE INTO zones (zone_key, name, position, capacity) VALUES (?,?,?,?)", (k, n, i, c))
    conn.execute("INSERT OR IGNORE INTO entry_control (id, mode) VALUES (1, 'open')")


def parse_checkpoint(value):
    """None/'' means the Main Entrance (the original check-in behaviour). Unknown values return False."""
    if value in (None, ""):
        return "entrance"
    value = str(value)
    return value if value in ORDER or value in (DEPARTED, ANNA_OUT) else False


def zone_name(db, key):
    if key == DEPARTED:
        return "Left the temple"
    r = db.execute("SELECT name FROM zones WHERE zone_key=?", (key,)).fetchone()
    return r["name"] if r else key


def level_for(percent):
    return "low" if percent < LOW_BELOW else "moderate" if percent < HIGH_FROM else "high"


LEVEL_LABEL = {"low": "Low", "moderate": "Moderate", "high": "High"}


# ------------------------------------------------------------------ occupancy
def occupancy(db, now):
    """{zone_key: people} for groups scanned into each zone today and not stale."""
    rows = db.execute("""SELECT zone_key, COALESCE(SUM(visitors),0) AS n FROM zone_presence
                         WHERE zone_key != ? AND visit_day = ? AND since >= ? GROUP BY zone_key""",
                      (DEPARTED, now.strftime("%Y-%m-%d"), stamp(now - timedelta(hours=STALE_HOURS)))).fetchall()
    out = {k: 0 for k, _n, _c in ZONES}
    for r in rows:
        if r["zone_key"] in out:
            out[r["zone_key"]] = r["n"]
    return out


def zone_rows(db, now):
    occ = occupancy(db, now)
    out = []
    for z in db.execute("SELECT zone_key, name, capacity FROM zones ORDER BY position").fetchall():
        n, cap = occ.get(z["zone_key"], 0), z["capacity"]
        pct = round(n * 100.0 / cap, 1)
        lvl = level_for(pct)
        out.append({"key": z["zone_key"], "name": z["name"], "capacity": cap, "occupancy": n, "percent": pct,
                    "level": lvl, "label": LEVEL_LABEL[lvl],
                    "status": "full" if pct >= 100 else "approaching" if pct >= HIGH_FROM else "ok"})
    return out


def presence(db, booking_id):
    return db.execute("SELECT * FROM zone_presence WHERE booking_id=?", (booking_id,)).fetchone()


# ------------------------------------------------------------------ entry control
def entry_state(db, now):
    r = db.execute("SELECT * FROM entry_control WHERE id=1").fetchone()
    mode, until, remaining = r["mode"], r["delay_until"], 0
    if mode == "delay":
        left = (datetime.strptime(until, STAMP) - now).total_seconds() if until else 0
        if left <= 0:           # a DELAY ends by itself
            db.execute("UPDATE entry_control SET mode='open', delay_until=NULL, note=NULL, updated_at=? WHERE id=1", (stamp(now),))
            mode, until, r = "open", None, db.execute("SELECT * FROM entry_control WHERE id=1").fetchone()
        else:
            remaining = int(left)
    return {"mode": mode, "label": MODE_LABELS[mode], "note": r["note"] or "", "until": until,
            "remaining_seconds": remaining, "slow_limit": r["slow_limit"], "slow_window_minutes": SLOW_WINDOW_MIN}


def set_entry(db, mode, now, staff_id, minutes=None, slow_limit=None, note=""):
    """Validate and store a new entry mode. Returns (ok, message)."""
    if mode not in MODES:
        return False, "Choose open, slow, delay or pause."
    note = (note or "").strip()[:200]
    until, limit = None, None
    if mode == "delay":
        try:
            minutes = int(minutes if minutes not in (None, "") else 10)
        except (TypeError, ValueError):
            return False, "Delay minutes must be a whole number."
        if not 1 <= minutes <= 180:
            return False, "A delay can last 1 to 180 minutes."
        until = stamp(now + timedelta(minutes=minutes))
    if mode == "slow" and slow_limit not in (None, ""):
        try:
            limit = int(slow_limit)
        except (TypeError, ValueError):
            return False, "The slow limit must be a whole number."
        if not 1 <= limit <= 500:
            return False, "The slow limit is 1 to 500 people per 5 minutes."
    db.execute("""UPDATE entry_control SET mode=?, delay_until=?, note=?, slow_limit=COALESCE(?, slow_limit),
                  updated_by=?, updated_at=? WHERE id=1""", (mode, until, note, limit, staff_id, stamp(now)))
    return True, f"Entry is now {MODE_LABELS[mode].lower()}."


def check_entry_allowed(db, visitors, now):
    """Entry control + Main Entrance capacity. Returns None when the group may enter, else (code, message)."""
    st = entry_state(db, now)
    note = f" Note: {st['note']}" if st["note"] else ""
    if st["mode"] == "pause":
        return "ENTRY_PAUSED", "Entry is paused by the admin. Ask the group to wait and do not admit them yet." + note
    if st["mode"] == "delay":
        m, s = divmod(st["remaining_seconds"], 60)
        return "ENTRY_DELAYED", f"Entry is delayed. It reopens automatically in {m} min {s:02d} s." + note
    if st["mode"] == "slow":
        since = stamp(now - timedelta(minutes=SLOW_WINDOW_MIN))
        r = db.execute("""SELECT COALESCE(SUM(visitors),0) AS n, MIN(created_at) AS first FROM zone_events
                          WHERE to_zone='entrance' AND created_at > ?""", (since,)).fetchone()
        if r["n"] > 0 and r["n"] + visitors > st["slow_limit"]:
            free_at = datetime.strptime(r["first"], STAMP) + timedelta(minutes=SLOW_WINDOW_MIN)
            wait = max(1, math.ceil((free_at - now).total_seconds() / 60))
            return "ENTRY_SLOWED", (f"Entry is slowed to {st['slow_limit']} people per {SLOW_WINDOW_MIN} minutes and that "
                                    f"limit is reached. Ask the group to wait about {wait} min." + note)
    ent = next(z for z in zone_rows(db, now) if z["key"] == "entrance")
    if ent["occupancy"] + visitors > ent["capacity"]:
        return "ZONE_FULL", (f"The Main Entrance is full ({ent['occupancy']} of {ent['capacity']} people). "
                             f"Hold this group outside until people move on to the Queue Area.")
    return None


# ------------------------------------------------------------------ movements
def movement_status(db, row, target, now):
    """What should staff see when scanning this ticket at a checkpoint other than the entrance?
    Returns (code, message). 'MOVE_OK' means the movement can be recorded."""
    if row is None:
        return "INVALID", "No booking matches this code. Do not admit on this ticket."
    if row["status"] == "cancelled":
        if "release_reason" in row.keys() and row["release_reason"] == "no_show":
            return "RELEASED", "This booking was released as a no-show, so it cannot be used for prasadam or the exit scans."
        return "CANCELLED", "This booking was cancelled by the devotee."
    if row["status"] != "confirmed" or row["pay_status"] != "success":
        return "UNPAID", "Demo payment was not completed, so this ticket is not confirmed."
    if not row["checked_in_at"]:
        return "NOT_ENTERED", "This group has not been checked in at the Main Entrance yet."
    if row["checked_in_at"][:10] != now.strftime("%Y-%m-%d"):
        return "WRONG_DATE", "This ticket was checked in on another day."
    pres = presence(db, row["id"])
    cur = pres["zone_key"] if pres else None
    if cur == DEPARTED:
        return "ALREADY_LEFT", "This group has already left the temple."
    wants_anna = bool(row["annaprasadam"])
    if target in ("annaprasadam", ANNA_OUT) and not wants_anna:
        return "NO_ANNAPRASADAM", "Annaprasadam was not selected for this booking. Send the group on to the Main Temple Exit."
    if target == "annaprasadam" and cur != target:   # Checkpoint 2: only inside the collection time the admin set for this slot (none = no limit)
        late = _collection_window_problem(db, row, now)
        if late:
            return late
    if target == ANNA_OUT:                       # Checkpoint 3: only from inside the Annaprasadam area, once
        if row["prasadam_collected_at"]:
            return "DUPLICATE", "Duplicate scan: prasadam was already collected and this group already left the Annaprasadam area."
        if cur != "annaprasadam":
            return "WRONG_ORDER", "Out of order: this group has not entered the Annaprasadam area. Scan Annaprasadam Entry first."
        return "MOVE_OK", "Ready to record: prasadam collected, leaving the Annaprasadam area."
    if cur == target:
        return "DUPLICATE", f"Duplicate scan: this group is already recorded in {zone_name(db, cur)}."
    if db.execute("SELECT 1 FROM zone_events WHERE booking_id=? AND to_zone=?", (row["id"], target)).fetchone():
        return "WRONG_ORDER", f"This group has already passed {zone_name(db, target)}."
    if cur and target != DEPARTED and ORDER[target] < ORDER[cur]:
        return "WRONG_ORDER", (f"Out of order: the group is in {zone_name(db, cur)} and cannot go back to "
                               f"{zone_name(db, target)}.")
    if target in ("exit", DEPARTED) and wants_anna and not row["prasadam_collected_at"]:
        if cur == "annaprasadam":
            return "ANNAPRASADAM_PENDING", ("This group is inside the Annaprasadam area. They must scan Annaprasadam Exit "
                                            "(prasadam collected) before leaving the temple.")
        return "ANNAPRASADAM_PENDING", ("Annaprasadam was selected at booking. The group must complete Annaprasadam Entry and "
                                        "Annaprasadam Exit before the temple exit.")
    if target != DEPARTED:
        z = next(z for z in zone_rows(db, now) if z["key"] == target)
        if z["occupancy"] + row["visitors"] > z["capacity"]:
            return "ZONE_FULL", (f"{z['name']} is full ({z['occupancy']} of {z['capacity']} people, this group is "
                                 f"{row['visitors']}). Hold the group here until the zone has room.")
    return "MOVE_OK", f"Ready to record: {zone_name(db, cur) if cur else 'entered'} to {zone_name(db, target)}."


def _t12(hhmm):
    h, m = map(int, hhmm.split(":"))
    return f"{(h % 12) or 12}:{m:02d} {'am' if h < 12 else 'pm'}"


def _collection_window_problem(db, row, now):
    r = db.execute("SELECT collect_from, collect_until FROM prasadam_config WHERE slot_start=?", (row["start_time"],)).fetchone()
    if not r or not r["collect_from"]:
        return None
    t = now.strftime("%H:%M")
    if t < r["collect_from"]:
        return "OUTSIDE_COLLECTION_TIME", f"Annaprasadam collection for this slot starts at {_t12(r['collect_from'])}. Ask the group to come back then."
    if t > r["collect_until"]:
        return "OUTSIDE_COLLECTION_TIME", f"Annaprasadam collection for this slot ended at {_t12(r['collect_until'])}."
    return None


def record_movement(db, booking_id, visitors, target, staff_id, now, note=None):
    """Write one verified movement. Call inside the caller's transaction. Raises sqlite3.IntegrityError
    if this group already has an event for that zone (a duplicate that slipped past the checks)."""
    pres = presence(db, booking_id)
    db.execute("""INSERT INTO zone_events (booking_id, from_zone, to_zone, visitors, staff_id, created_at, note)
                  VALUES (?,?,?,?,?,?,?)""",
               (booking_id, pres["zone_key"] if pres else None, target, visitors, staff_id, stamp(now), note))
    db.execute("""INSERT INTO zone_presence (booking_id, zone_key, visitors, since, visit_day) VALUES (?,?,?,?,?)
                  ON CONFLICT(booking_id) DO UPDATE SET zone_key=excluded.zone_key, since=excluded.since,
                  visit_day=excluded.visit_day""",
               (booking_id, target, visitors, stamp(now), now.strftime("%Y-%m-%d")))
    refresh_alerts(db, now)


def record_annaprasadam_exit(db, booking_id, visitors, staff_id, now):
    """Checkpoint 3: prasadam collected, group leaves the Annaprasadam area (its count drops) and is now on the
    way out, counted in the Main Exit zone. Call inside the caller's transaction."""
    record_movement(db, booking_id, visitors, "exit", staff_id, now, note="Annaprasadam exit: prasadam collected")
    db.execute("UPDATE bookings SET prasadam_collected_at=? WHERE id=?", (stamp(now), booking_id))


def log_scan(db, booking_id, checkpoint, success, code, message, staff_id, now, dedupe=False):
    """Store one scan attempt (successful or failed). dedupe=True skips an identical failure logged in the last 10 s
    (the camera re-reads the same QR while the staff member looks at the result)."""
    if dedupe:
        last = db.execute("SELECT code, checkpoint, booking_id, created_at FROM scan_log WHERE staff_id IS ? ORDER BY id DESC LIMIT 1",
                          (staff_id,)).fetchone()
        if (last and last["code"] == code and last["checkpoint"] == checkpoint and last["booking_id"] == booking_id
                and last["created_at"] >= stamp(now - timedelta(seconds=10))):
            return
    db.execute("""INSERT INTO scan_log (booking_id, checkpoint, success, code, message, staff_id, created_at)
                  VALUES (?,?,?,?,?,?,?)""", (booking_id, checkpoint, 1 if success else 0, code, (message or "")[:300], staff_id, stamp(now)))


def checkpoint_label(key):
    for k, n, name in FOUR_CHECKPOINTS:
        if k == key:
            return f"Checkpoint {n}: {name}"
    return dict(CHECKPOINTS).get(key, key)


def visit_progress(db, b):
    """The four checkpoint statuses for one booking (row with id, annaprasadam, prasadam_collected_at, checked_in_at).
    Derived from the recorded entry, movement log and prasadam time, so it always matches the occupancy counts."""
    ev = {r["to_zone"]: r["created_at"] for r in
          db.execute("SELECT to_zone, created_at FROM zone_events WHERE booking_id=? ORDER BY id", (b["id"],)).fetchall()}
    wants = bool(b["annaprasadam"])
    times = {"entrance": b["checked_in_at"], "annaprasadam": ev.get("annaprasadam") if wants else None,
             ANNA_OUT: b["prasadam_collected_at"], DEPARTED: ev.get(DEPARTED)}
    steps = []
    for k, n, name in FOUR_CHECKPOINTS:
        skipped = k in ("annaprasadam", ANNA_OUT) and not wants
        steps.append({"n": n, "key": k, "name": name, "at": times[k],
                      "state": "skipped" if skipped else "done" if times[k] else "pending"})
    if times[DEPARTED]:
        label = "EXITED: VISIT FINISHED"
    elif not times["entrance"]:
        label = "NOT ENTERED"
    elif times[ANNA_OUT]:
        label = "LEFT ANNAPRASADAM AREA, PRASADAM COLLECTED"
    elif times["annaprasadam"]:
        label = "INSIDE ANNAPRASADAM AREA"
    else:
        label = "ENTERED"
    return {"label": label, "steps": steps, "annaprasadam": wants, "collected": bool(times[ANNA_OUT])}


def clear_zone(db, zone_key, staff_id, now):
    """Admin tool for missed exit scans: mark everyone in one zone (or all zones) as departed."""
    q = "SELECT booking_id, visitors, zone_key FROM zone_presence WHERE zone_key != ?"
    args = [DEPARTED]
    if zone_key and zone_key != "all":
        q += " AND zone_key = ?"
        args.append(zone_key)
    n = people = 0
    for r in db.execute(q, args).fetchall():
        try:
            db.execute("""INSERT INTO zone_events (booking_id, from_zone, to_zone, visitors, staff_id, created_at, note)
                          VALUES (?,?,?,?,?,?, 'cleared by admin')""",
                       (r["booking_id"], r["zone_key"], DEPARTED, r["visitors"], staff_id, stamp(now)))
        except sqlite3.IntegrityError:
            pass
        db.execute("UPDATE zone_presence SET zone_key=?, since=? WHERE booking_id=?", (DEPARTED, stamp(now), r["booking_id"]))
        n += 1
        people += r["visitors"]
    refresh_alerts(db, now)
    return n, people


def set_capacity(db, zone_key, capacity, now):
    if zone_key not in ORDER:
        return False, "Unknown zone."
    try:
        cap = int(capacity)
    except (TypeError, ValueError):
        return False, "Capacity must be a whole number."
    if not 1 <= cap <= 5000:
        return False, "Capacity must be between 1 and 5000 people."
    db.execute("UPDATE zones SET capacity=? WHERE zone_key=?", (cap, zone_key))
    refresh_alerts(db, now)
    return True, "Capacity updated."


# ------------------------------------------------------------------ alerts + recommendations
def refresh_alerts(db, now):
    """Open an alert when a zone reaches 85% (approaching) or 100% (full); resolve it when it drops."""
    for z in zone_rows(db, now):
        want = "full" if z["status"] == "full" else "approaching" if z["status"] == "approaching" else None
        open_ = db.execute("SELECT id, level FROM zone_alerts WHERE zone_key=? AND resolved_at IS NULL", (z["key"],)).fetchall()
        for a in open_:
            if a["level"] != want:
                db.execute("UPDATE zone_alerts SET resolved_at=? WHERE id=?", (stamp(now), a["id"]))
        if want and not any(a["level"] == want for a in open_):
            msg = (f"{z['name']} is at {z['percent']:.0f}% ({z['occupancy']} of {z['capacity']})"
                   + (": at or over capacity." if want == "full" else ": approaching capacity."))
            db.execute("INSERT OR IGNORE INTO zone_alerts (zone_key, level, message, created_at) VALUES (?,?,?,?)",
                       (z["key"], want, msg, stamp(now)))


def alerts(db, zones):
    names = {z["key"]: z["name"] for z in zones}
    open_ = [dict(a) for a in db.execute("SELECT * FROM zone_alerts WHERE resolved_at IS NULL ORDER BY id DESC").fetchall()]
    recent = [dict(a) for a in db.execute("SELECT * FROM zone_alerts WHERE resolved_at IS NOT NULL ORDER BY id DESC LIMIT 8").fetchall()]
    for a in open_ + recent:
        a["zone_name"] = names.get(a["zone_key"], a["zone_key"])
    return open_, recent


REDIRECT = {
    "entrance": "Hold waiting groups outside the gate and send them to the Queue Area in batches as it has room.",
    "queue": "Open extra queue lines and release groups to the Darshan Area in batches. Consider slowing or pausing entry.",
    "darshan": "Hold groups in the Queue Area and release them in batches. Move groups who finished darshan on to Annaprasadam or the exit to clear the hall.",
    "annaprasadam": "Send groups who have finished darshan straight to the Main Exit and open an extra serving counter.",
    "exit": "Open every exit lane and ask groups at the exit to keep moving. Consider pausing entry until it clears.",
}


def recommendations(zones, entry):
    """Plain-language advice for staff, plus a tip for devotees. Rule-based, from the live occupancy."""
    out = []
    for z in zones:
        if z["level"] != "high":
            continue
        others = [o for o in zones if o["key"] != z["key"]]
        calm = min(others, key=lambda o: o["percent"]) if others else None
        text = f"{z['name']} is {z['percent']:.0f}% full. {REDIRECT[z['key']]}"
        if calm and calm["level"] != "high":
            text += f" {calm['name']} has the most room ({calm['percent']:.0f}% used)."
        if entry["mode"] == "open" and z["key"] in ("entrance", "queue", "exit"):
            text += " Entry is open: you can set it to SLOW or PAUSE from the controls."
        out.append({"zone": z["key"], "zone_name": z["name"], "severity": "critical" if z["status"] == "full" else "warning",
                    "text": text, "devotee_tip": f"The {z['name']} is busy right now. A later time may be calmer."})
    if entry["mode"] != "open":
        out.append({"zone": "entry", "zone_name": "Temple entry", "severity": "info",
                    "text": f"Entry is {entry['label'].lower()}." + (f" {entry['note']}" if entry["note"] else ""),
                    "devotee_tip": "Entry is temporarily controlled. Please follow the staff's instructions."})
    return out


def trend(db, now):
    """People inside the temple over the last few hours, rebuilt from the movement log (10-minute steps)."""
    start = max(datetime(now.year, now.month, now.day), now - timedelta(hours=TREND_HOURS))
    rows = db.execute("""SELECT created_at, to_zone, visitors FROM zone_events WHERE created_at >= ?
                         AND to_zone IN ('entrance', ?) ORDER BY created_at""", (now.strftime("%Y-%m-%d"), DEPARTED)).fetchall()
    labels, values = [], []
    t = start.replace(second=0, microsecond=0, minute=(start.minute // 10) * 10)
    while t <= now:
        total = sum((r["visitors"] if r["to_zone"] == "entrance" else -r["visitors"])
                    for r in rows if r["created_at"] <= stamp(t))
        labels.append(t.strftime("%H:%M"))
        values.append(max(0, total))
        t += timedelta(minutes=10)
    total_now = max(0, sum((r["visitors"] if r["to_zone"] == "entrance" else -r["visitors"]) for r in rows))
    if labels and labels[-1] == now.strftime("%H:%M"):             # the last point always shows the situation right now
        values[-1] = total_now
    else:
        labels.append(now.strftime("%H:%M"))
        values.append(total_now)
    return {"labels": labels, "values": values}


def recent_events(db, limit=15):
    return [dict(r) for r in db.execute("""
        SELECT e.created_at, e.booking_id, e.visitors, e.from_zone, e.to_zone, e.note, u.name AS staff
        FROM zone_events e JOIN users u ON u.id = e.staff_id ORDER BY e.id DESC LIMIT ?""", (limit,)).fetchall()]


def snapshot(db, now, with_events=False):
    zones = zone_rows(db, now)
    entry = entry_state(db, now)
    open_alerts, recent_alerts = alerts(db, zones)
    total, cap = sum(z["occupancy"] for z in zones), sum(z["capacity"] for z in zones)
    out = {
        "updated": stamp(now), "updated_text": now.strftime("%I:%M:%S %p").lstrip("0").lower(),
        "disclaimer": "Counts come only from DevaDarshan ticket QR scans at the temple checkpoints. Walk-in devotees are "
                      "not counted, and zone capacities are demo settings. This is not official attendance.",
        "total_inside": total, "total_capacity": cap,
        "zones": zones, "entry": entry, "alerts": open_alerts, "recent_alerts": recent_alerts,
        "recommendations": recommendations(zones, entry),
        "distribution": [{"key": z["key"], "name": z["name"], "visitors": z["occupancy"],
                          "share": round(z["occupancy"] * 100.0 / total, 1) if total else 0} for z in zones],
        "trend": trend(db, now), "thresholds": {"moderate": LOW_BELOW, "high": HIGH_FROM},
        "checkpoints": [{"key": k, "name": n} for k, n in CHECKPOINTS],
    }
    if with_events:
        out["events"] = recent_events(db)
    return out
