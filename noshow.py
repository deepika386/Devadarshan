"""No-show detection, automatic slot release, waiting list and no-show trends.

How it works
  * A confirmed booking that has NOT been checked in is released once the grace period has passed:
        release time = max(slot start, time the booking was confirmed) + grace period
    (counting from the confirmation time means someone who books a slot that already started is not
    released the moment they pay). Only slots that have not ended are released: after that there is nothing to free.
  * A booking that has a check-in is never released. The UPDATE itself re-checks this, so it holds even if a
    check-in happens at the same moment.
  * A release sets the booking to 'cancelled' with released_at / release_reason='no_show'. Places become free at once
    because availability is always computed from live booking rows. The demo payment is NOT refunded (no-show policy).
  * Freed places are offered to the waiting list, first come first served, to the next group that fits.
    An offer is a normal unpaid booking (so the existing capacity rules hold) with its own, longer offer time.

No-show trends use ONLY real bookings and check-ins recorded in this app. Nothing here is simulated.
"""
import secrets
from datetime import date, datetime, timedelta

import crowd
import prasadam

STAMP = "%Y-%m-%d %H:%M:%S"
DEFAULTS = {"grace_minutes": 30, "auto_release": 1, "offer_minutes": 30}
MIN_HISTORY = 30          # resolved bookings needed before a no-show estimate is shown
PRIOR = 5                 # smoothing: pulls small groups toward the overall rate
RISK_BANDS = ((0.10, "Low"), (0.25, "Medium"), (1.01, "High"))


def stamp(dt):
    return dt.strftime(STAMP)


def _dt(text):
    return datetime.strptime(text[:19], STAMP) if len(text) > 10 else datetime.fromisoformat(text)


# ------------------------------------------------------------------ settings
def settings(db):
    out = {}
    for k, d in DEFAULTS.items():
        try:
            out[k] = int(prasadam.get_setting(db, k, d))
        except ValueError:
            out[k] = d
    return out


def update_settings(db, grace, auto_release, offer):
    try:
        grace, offer = int(grace), int(offer)
    except (TypeError, ValueError):
        return False, "Grace period and offer time must be whole numbers of minutes."
    if not 5 <= grace <= 180:
        return False, "The grace period must be between 5 and 180 minutes."
    if not 5 <= offer <= 240:
        return False, "The waiting-list offer time must be between 5 and 240 minutes."
    prasadam.set_setting(db, "grace_minutes", grace)
    prasadam.set_setting(db, "offer_minutes", offer)
    prasadam.set_setting(db, "auto_release", 1 if auto_release else 0)
    return True, "Settings saved."


# ------------------------------------------------------------------ detecting no-shows
def release_time(slot_date, start_time, confirmed_at, grace):
    start = datetime.fromisoformat(f"{slot_date} {start_time}")
    base = max(start, _dt(confirmed_at)) if confirmed_at else start
    return base + timedelta(minutes=grace)


def not_arrived(db, now, grace):
    """Confirmed bookings with no check-in whose booking window has started, with the time they will be released.
    Sorted by release time. Includes ones already past it (waiting for the next release run)."""
    rows = db.execute("""
        SELECT b.id, b.user_id, b.slot_id, b.visitors, b.annaprasadam, b.confirmed_at, u.name,
               s.slot_date, s.start_time, s.end_time
        FROM bookings b JOIN slots s ON s.id=b.slot_id JOIN users u ON u.id=b.user_id
        LEFT JOIN checkins c ON c.booking_id=b.id
        WHERE b.status='confirmed' AND c.id IS NULL AND s.slot_date || ' ' || s.start_time <= ?""",
                      (now.strftime("%Y-%m-%d %H:%M"),)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["window_ended"] = datetime.fromisoformat(f"{r['slot_date']} {r['end_time']}") <= now
        d["release_at"] = release_time(r["slot_date"], r["start_time"], r["confirmed_at"], grace)
        d["overdue"] = d["release_at"] <= now
        out.append(d)
    out.sort(key=lambda d: d["release_at"])
    return out


def release_overdue(db, now):
    """Release every overdue no-show whose slot has not ended. Call inside a transaction. Returns the released booking ids.
    Does nothing when automatic release is switched off."""
    cfg = settings(db)
    if not cfg["auto_release"]:
        return []
    released = []
    for d in not_arrived(db, now, cfg["grace_minutes"]):
        if not d["overdue"] or d["window_ended"]:
            continue
        cur = db.execute("""UPDATE bookings SET status='cancelled', cancelled_at=?, released_at=?, release_reason='no_show'
                            WHERE id=? AND status='confirmed'
                              AND NOT EXISTS (SELECT 1 FROM checkins WHERE booking_id=bookings.id)""",
                         (stamp(now), stamp(now), d["id"]))
        if cur.rowcount:
            released.append(d["id"])
    return released


# ------------------------------------------------------------------ waiting list
def slot_room(db, slot_id):
    s = db.execute("SELECT capacity FROM slots WHERE id=?", (slot_id,)).fetchone()
    used = db.execute("""SELECT COALESCE(SUM(visitors),0) AS n FROM bookings
                         WHERE slot_id=? AND status IN ('confirmed','pending_payment')""", (slot_id,)).fetchone()["n"]
    return max(0, s["capacity"] - used)


def join_waitlist(db, user_id, slot_id, visitors, annaprasadam, now):
    """Add a devotee to a slot's waiting list. Returns (ok, message). Call inside a transaction."""
    slot = db.execute("SELECT * FROM slots WHERE id=?", (slot_id,)).fetchone()
    if slot is None:
        return False, "That slot does not exist."
    if datetime.fromisoformat(f"{slot['slot_date']} {slot['end_time']}") <= now:
        return False, "That slot has already ended."
    if not 1 <= visitors <= 6:
        return False, "You can wait for 1 to 6 visitors at a time."
    if db.execute("""SELECT 1 FROM bookings WHERE user_id=? AND slot_id=? AND status IN ('confirmed','pending_payment')""",
                  (user_id, slot_id)).fetchone():
        return False, "You already have a booking in this slot."
    if db.execute("SELECT 1 FROM waitlist WHERE user_id=? AND slot_id=? AND status IN ('waiting','offered')", (user_id, slot_id)).fetchone():
        return False, "You are already on the waiting list for this slot."
    if slot_room(db, slot_id) >= visitors:
        return False, "There is room in this slot now. Please book it directly."
    db.execute("""INSERT INTO waitlist (user_id, slot_id, visitors, annaprasadam, status, created_at)
                  VALUES (?,?,?,?, 'waiting', ?)""", (user_id, slot_id, visitors, 1 if annaprasadam else 0, stamp(now)))
    return True, "You are on the waiting list. If a place opens up we will hold it for you and show it on My bookings."


def position(db, entry):
    """1-based place in the queue (people ahead who are still waiting for this slot, plus one)."""
    return db.execute("SELECT COUNT(*) AS n FROM waitlist WHERE slot_id=? AND status='waiting' AND id<?",
                      (entry["slot_id"], entry["id"])).fetchone()["n"] + 1


def leave_waitlist(db, entry_id, user_id, now, rate):
    """The devotee leaves the queue (or turns down an offer, which frees the held places for the next person)."""
    e = db.execute("SELECT * FROM waitlist WHERE id=? AND user_id=?", (entry_id, user_id)).fetchone()
    if e is None or e["status"] not in ("waiting", "offered"):
        return False, "That waiting-list entry is not active."
    if e["status"] == "offered" and e["booking_id"]:
        db.execute("UPDATE bookings SET status='cancelled', cancelled_at=? WHERE id=? AND status='pending_payment'", (stamp(now), e["booking_id"]))
        db.execute("UPDATE payments SET status='expired' WHERE booking_id=? AND status='pending'", (e["booking_id"],))
    db.execute("UPDATE waitlist SET status='left' WHERE id=?", (entry_id,))
    promote(db, now, rate)
    return True, "You have left the waiting list."


def promote(db, now, rate):
    """Keep the waiting list correct. Call inside a transaction, after anything that can free places
    (cancellation, release, an unpaid hold expiring). Returns the list of new offers (waitlist ids).

    1. offers that were paid are marked confirmed; unpaid offers past their time expire and free their places
    2. waiting entries for slots that have ended expire
    3. for each slot with a queue, offer free places to the earliest entries that fit (first come, first served)
    """
    offers = []
    for e in db.execute("""SELECT w.id, w.booking_id, b.status AS bstatus, w.offer_expires_at FROM waitlist w
                           LEFT JOIN bookings b ON b.id=w.booking_id WHERE w.status='offered'""").fetchall():
        if e["bstatus"] == "confirmed":
            db.execute("UPDATE waitlist SET status='confirmed' WHERE id=?", (e["id"],))
        elif e["bstatus"] != "pending_payment":                       # cancelled or expired elsewhere
            db.execute("UPDATE waitlist SET status='expired' WHERE id=?", (e["id"],))
        elif e["offer_expires_at"] < stamp(now):
            db.execute("UPDATE bookings SET status='expired' WHERE id=? AND status='pending_payment'", (e["booking_id"],))
            db.execute("UPDATE payments SET status='expired' WHERE booking_id=? AND status='pending'", (e["booking_id"],))
            db.execute("UPDATE waitlist SET status='expired' WHERE id=?", (e["id"],))
    db.execute("""UPDATE waitlist SET status='expired' WHERE status='waiting' AND slot_id IN
                  (SELECT id FROM slots WHERE slot_date || ' ' || end_time <= ?)""", (now.strftime("%Y-%m-%d %H:%M"),))

    offer_minutes = settings(db)["offer_minutes"]
    for s in db.execute("SELECT DISTINCT slot_id FROM waitlist WHERE status='waiting' ORDER BY slot_id").fetchall():
        slot_id = s["slot_id"]
        start = db.execute("SELECT start_time FROM slots WHERE id=?", (slot_id,)).fetchone()["start_time"]
        room = slot_room(db, slot_id)
        for e in db.execute("SELECT * FROM waitlist WHERE slot_id=? AND status='waiting' ORDER BY id", (slot_id,)).fetchall():
            if room <= 0:
                break
            if e["visitors"] > room:
                continue                                  # does not fit: the next group that fits is offered the places
            if db.execute("""SELECT 1 FROM bookings WHERE user_id=? AND slot_id=? AND status IN ('confirmed','pending_payment')""",
                          (e["user_id"], slot_id)).fetchone():
                db.execute("UPDATE waitlist SET status='expired' WHERE id=?", (e["id"],))    # booked another way meanwhile
                continue
            anna = 1 if e["annaprasadam"] and prasadam.has_room(db, slot_id, start, e["visitors"]) else 0
            cur = db.execute("""INSERT INTO bookings (user_id, slot_id, visitors, status, token, created_at, annaprasadam)
                                VALUES (?,?,?,'pending_payment',?,?,?)""",
                             (e["user_id"], slot_id, e["visitors"], secrets.token_urlsafe(18), stamp(now), anna))
            db.execute("INSERT INTO payments (booking_id, amount_inr, status, is_demo, created_at) VALUES (?,?, 'pending', 1, ?)",
                       (cur.lastrowid, e["visitors"] * rate, stamp(now)))
            db.execute("UPDATE waitlist SET status='offered', offered_at=?, offer_expires_at=?, booking_id=?, annaprasadam=? WHERE id=?",
                       (stamp(now), stamp(now + timedelta(minutes=offer_minutes)), cur.lastrowid, anna, e["id"]))
            room -= e["visitors"]
            offers.append(e["id"])
    return offers


def offer_for_booking(db, booking_id):
    """The waiting-list offer behind a booking, if it came from one (used for the longer offer countdown)."""
    return db.execute("SELECT * FROM waitlist WHERE booking_id=? AND status='offered'", (booking_id,)).fetchone()


def user_entries(db, user_id):
    """The devotee's active waiting-list entries with slot details and queue position."""
    out = []
    for e in db.execute("""SELECT w.*, s.slot_date, s.start_time, s.end_time FROM waitlist w JOIN slots s ON s.id=w.slot_id
                           WHERE w.user_id=? AND w.status IN ('waiting','offered') ORDER BY s.slot_date, s.start_time""", (user_id,)).fetchall():
        d = dict(e)
        d["position"] = position(db, e) if e["status"] == "waiting" else None
        out.append(d)
    return out


def queues(db):
    """Every active waiting-list entry (admin view), grouped by slot, in queue order."""
    rows = db.execute("""SELECT w.*, u.name, s.slot_date, s.start_time, s.end_time FROM waitlist w
                         JOIN users u ON u.id=w.user_id JOIN slots s ON s.id=w.slot_id
                         WHERE w.status IN ('waiting','offered') ORDER BY s.slot_date, s.start_time, w.id""").fetchall()
    out = {}
    for r in rows:
        out.setdefault((r["slot_date"], r["start_time"], r["end_time"], r["slot_id"]), []).append(dict(r))
    return out


# ------------------------------------------------------------------ history and trends (real records only)
def _bucket_size(n):
    return "1" if n == 1 else "2" if n == 2 else "3-4" if n <= 4 else "5-6"


def _bucket_lead(days):
    return "same day" if days <= 0 else "1-2 days" if days <= 2 else "3-7 days" if days <= 7 else "8+ days"


def _features(slot_date, start_time, visitors, confirmed_at):
    d = date.fromisoformat(slot_date)
    lead = (d - _dt(confirmed_at).date()).days if confirmed_at else 0
    return {"weekday": crowd.WEEKDAY_NAMES[d.weekday()], "slot": start_time,
            "group": _bucket_size(visitors), "lead": _bucket_lead(lead)}


FACTORS = ("weekday", "slot", "group", "lead")
FACTOR_LABELS = {"weekday": "Day of week", "slot": "Time slot", "group": "Group size", "lead": "Booked how far ahead"}


def resolved(db, now):
    """Paid bookings whose outcome is known: arrived, released as a no-show, or the slot ended with no check-in.
    Devotee-cancelled bookings and unpaid holds are not part of this."""
    out = []
    for r in db.execute("""
        SELECT b.id, b.visitors, b.annaprasadam, b.confirmed_at, b.status, b.release_reason,
               s.slot_date, s.start_time, s.end_time, (c.id IS NOT NULL) AS arrived
        FROM bookings b JOIN slots s ON s.id=b.slot_id LEFT JOIN checkins c ON c.booking_id=b.id
        WHERE b.confirmed_at IS NOT NULL AND (b.status='confirmed' OR (b.status='cancelled' AND b.release_reason='no_show'))""").fetchall():
        ended = datetime.fromisoformat(f"{r['slot_date']} {r['end_time']}") <= now
        if r["arrived"] or r["release_reason"] == "no_show" or ended:
            d = dict(r)
            d["no_show"] = 0 if r["arrived"] else 1
            d.update(_features(r["slot_date"], r["start_time"], r["visitors"], r["confirmed_at"]))
            out.append(d)
    return out


def analyse(db, now):
    """Historical no-show rates overall and by factor, from real records."""
    rows = resolved(db, now)
    n = len(rows)
    ns = sum(r["no_show"] for r in rows)
    overall = ns / n if n else None
    by = {}
    for f in FACTORS:
        groups = {}
        for r in rows:
            g = groups.setdefault(r[f], [0, 0])
            g[0] += 1
            g[1] += r["no_show"]
        items = [{"value": k, "bookings": v[0], "no_shows": v[1], "rate": v[1] / v[0],
                  "smoothed": (v[1] + PRIOR * (overall or 0)) / (v[0] + PRIOR)} for k, v in groups.items()]
        by[f] = sorted(items, key=lambda i: (crowd.WEEKDAY_NAMES.index(i["value"]) if f == "weekday" else i["value"]))
    weekly = {}
    for r in rows:
        d = date.fromisoformat(r["slot_date"])
        wk = (d - timedelta(days=d.weekday())).isoformat()
        g = weekly.setdefault(wk, [0, 0])
        g[0] += 1
        g[1] += r["no_show"]
    trend = [{"week": k, "bookings": v[0], "no_shows": v[1], "rate": v[1] / v[0]} for k, v in sorted(weekly.items())][-10:]
    return {"resolved": n, "no_shows": ns, "rate": overall, "ready": n >= MIN_HISTORY, "needed": MIN_HISTORY,
            "by": by, "factor_labels": FACTOR_LABELS, "trend": trend}


def risk_band(p):
    return next(label for limit, label in RISK_BANDS if p < limit)


def predict(profile, slot_date, start_time, visitors, confirmed_at):
    """Estimated no-show chance for one booking: the average of the smoothed historical rates for bookings like it
    (same weekday, slot, group size and booking lead time). None until there is enough history."""
    if not profile["ready"]:
        return None
    f = _features(slot_date, start_time, visitors, confirmed_at)
    rates = []
    for k in FACTORS:
        hit = next((i for i in profile["by"][k] if i["value"] == f[k]), None)
        rates.append(hit["smoothed"] if hit else profile["rate"])
    return sum(rates) / len(rates)


def upcoming_risk(db, now, profile, limit=40):
    """Confirmed, not-yet-arrived bookings from today on, with an estimated no-show chance (when history allows)."""
    out = []
    for r in db.execute("""
        SELECT b.id, b.visitors, b.confirmed_at, u.name, s.slot_date, s.start_time, s.end_time
        FROM bookings b JOIN slots s ON s.id=b.slot_id JOIN users u ON u.id=b.user_id LEFT JOIN checkins c ON c.booking_id=b.id
        WHERE b.status='confirmed' AND c.id IS NULL AND s.slot_date >= ? ORDER BY s.slot_date, s.start_time, b.id LIMIT ?""",
                        (now.strftime("%Y-%m-%d"), limit)).fetchall():
        p = predict(profile, r["slot_date"], r["start_time"], r["visitors"], r["confirmed_at"])
        d = dict(r)
        d["risk"] = p
        d["band"] = risk_band(p) if p is not None else None
        out.append(d)
    return out


def recent_releases(db, limit=15):
    return db.execute("""SELECT b.id, b.visitors, b.released_at, u.name, s.slot_date, s.start_time, s.end_time
                         FROM bookings b JOIN users u ON u.id=b.user_id JOIN slots s ON s.id=b.slot_id
                         WHERE b.release_reason='no_show' ORDER BY b.released_at DESC, b.id DESC LIMIT ?""", (limit,)).fetchall()
