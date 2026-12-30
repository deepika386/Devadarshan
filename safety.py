"""Devotee safety and experience: emergency assistance requests and post-darshan feedback.

Emergency assistance
  * A devotee raises Medical, Elderly, Lost child or General assistance from the dashboard.
  * The booking ID and the group's current zone are recorded wherever they are known (zone from the live zone
    tracking, i.e. the last QR checkpoint scan). When they are not known the fields stay empty and the page says so;
    nothing is guessed.
  * Staff / admin move a request through PENDING -> ASSIGNED -> RESOLVED. Every change is kept in emergency_events,
    so the history is complete, and the devotee gets an in-app notification for each change (SMS / email only if a
    provider is configured: see notify.py).
  * Urgent requests are flagged for administrators (banner + bell notification): Medical and Lost child requests are
    urgent as soon as they are PENDING; any other request becomes urgent after waiting URGENT_AFTER_MIN minutes.

This is a demonstration feature. It does not contact ambulances or the police. The devotee page says so and tells
people in real danger to call 112.
"""
from datetime import datetime, timedelta

import notify
import zones

STATUSES = ("PENDING", "ASSIGNED", "RESOLVED")
KINDS = {  # key: (label, priority, one-line help)
    "medical": ("Medical assistance", "critical", "Someone feels unwell, is hurt or needs first aid."),
    "elderly": ("Elderly assistance", "high", "An elderly or disabled devotee needs help, a wheelchair or a seat."),
    "lost_child": ("Lost child assistance", "critical", "A child is missing or a lost child has been found."),
    "general": ("General assistance", "normal", "Any other help you need inside the temple."),
}
URGENT_KINDS = ("medical", "lost_child")
URGENT_AFTER_MIN = 5
EMERGENCY_NUMBER = "112"


def stamp(dt):
    return dt.strftime(zones.STAMP)


def _dt(text):
    return datetime.strptime(text[:19], zones.STAMP)


def kind_label(kind):
    return KINDS[kind][0] if kind in KINDS else kind


# ------------------------------------------------------------------ finding the booking and zone
def current_booking(db, user_id, now):
    """The booking the devotee is most likely using now: inside the temple first, then entered today, then due today.
    Returns a row (id, visitors, slot_date, start_time, end_time) or None."""
    today = now.strftime("%Y-%m-%d")
    base = """SELECT b.id, b.visitors, s.slot_date, s.start_time, s.end_time FROM bookings b JOIN slots s ON s.id=b.slot_id
              LEFT JOIN checkins c ON c.booking_id=b.id LEFT JOIN zone_presence z ON z.booking_id=b.id
              WHERE b.user_id=? AND b.status='confirmed' AND s.slot_date=? """
    for extra in ("AND z.zone_key IS NOT NULL AND z.zone_key != 'departed' ORDER BY z.since DESC",
                  "AND c.id IS NOT NULL ORDER BY c.id DESC",
                  "ORDER BY s.start_time"):
        r = db.execute(f"{base} {extra} LIMIT 1", (user_id, today)).fetchone()
        if r:
            return r
    return None


def zone_of(db, booking_id, now):
    """(zone_key, zone_name) when the group is currently inside the temple according to the zone tracking, else (None, None)."""
    if not booking_id:
        return None, None
    p = zones.presence(db, booking_id)
    if p is None or p["zone_key"] == zones.DEPARTED or p["visit_day"] != now.strftime("%Y-%m-%d"):
        return None, None
    if p["since"] < stamp(now - timedelta(hours=zones.STALE_HOURS)):
        return None, None
    return p["zone_key"], zones.zone_name(db, p["zone_key"])


# ------------------------------------------------------------------ raising a request
def create_request(db, user, kind, booking_id, location_note, note, now):
    """Returns (ok, message, request_id). Call inside a transaction."""
    if kind not in KINDS:
        return False, "Choose Medical, Elderly, Lost child or General assistance.", None
    note, location_note = (note or "").strip(), (location_note or "").strip()
    if len(note) > 500 or len(location_note) > 200:
        return False, "Please keep the details under 500 characters and the location under 200.", None
    if kind == "lost_child" and len(note) < 5:
        return False, "For a lost child please give the child's name, age and what they are wearing.", None
    if booking_id:
        b = db.execute("SELECT id FROM bookings WHERE id=? AND user_id=?", (booking_id, user["id"])).fetchone()
        if b is None:
            return False, "That booking is not yours.", None
    else:
        cb = current_booking(db, user["id"], now)
        booking_id = cb["id"] if cb else None
    open_same = db.execute("SELECT id FROM emergency_requests WHERE user_id=? AND kind=? AND status!='RESOLVED' ORDER BY id DESC LIMIT 1",
                           (user["id"], kind)).fetchone()
    if open_same:
        return False, f"You already have an open {kind_label(kind).lower()} request. Staff have it and will update its status here.", open_same["id"]
    zone_key, _name = zone_of(db, booking_id, now)
    rid = db.execute("""INSERT INTO emergency_requests (user_id, booking_id, kind, zone_key, location_note, note, status, created_at, updated_at)
                        VALUES (?,?,?,?,?,?, 'PENDING', ?, ?)""",
                     (user["id"], booking_id, kind, zone_key, location_note or None, note or None, stamp(now), stamp(now))).lastrowid
    db.execute("INSERT INTO emergency_events (request_id, status, by_user, note, created_at) VALUES (?,?,?,?,?)",
               (rid, "PENDING", user["id"], "Request raised by the devotee.", stamp(now)))
    notify.create(db, user["id"], "emergency", "We received your request",
                  f"Your {kind_label(kind).lower()} request (#{rid}) has reached the temple staff. Stay where you are if you can. "
                  f"If anyone is in immediate danger, call {EMERGENCY_NUMBER}.", now, booking_id, "/emergency", f"emg:{rid}:PENDING", "info")
    where = zones.zone_name(db, zone_key) if zone_key else (location_note or "location not known")
    for s in db.execute("SELECT id FROM users WHERE role IN ('staff','admin')").fetchall():
        notify.create(db, s["id"], "emergency", f"URGENT: {kind_label(kind)}" if kind in URGENT_KINDS else f"New request: {kind_label(kind)}",
                      f"{user['name']} needs help. Where: {where}. Booking: {('#' + str(booking_id)) if booking_id else 'none recorded'}.",
                      now, booking_id, "/admin/emergency", f"emgalert:{rid}", "urgent" if kind in URGENT_KINDS else "warning")
    return True, "Help has been requested. Staff can see your request now.", rid


# ------------------------------------------------------------------ staff workflow
def set_status(db, rid, status, staff, now, assignee_id=None, note=""):
    """Move a request to PENDING / ASSIGNED / RESOLVED. Returns (ok, message). Call inside a transaction."""
    status = (status or "").upper()
    if status not in STATUSES:
        return False, "Status must be PENDING, ASSIGNED or RESOLVED."
    r = db.execute("SELECT * FROM emergency_requests WHERE id=?", (rid,)).fetchone()
    if r is None:
        return False, "That request does not exist."
    note = (note or "").strip()[:300]
    if status == r["status"] and not (status == "ASSIGNED" and assignee_id and int(assignee_id) != r["assigned_to"]):
        return False, f"It is already {status}."
    who = staff["id"]
    if status == "ASSIGNED":
        try:
            who = int(assignee_id) if assignee_id not in (None, "") else staff["id"]
        except (TypeError, ValueError):
            return False, "Choose a staff member."
        a = db.execute("SELECT id, name FROM users WHERE id=? AND role IN ('staff','admin')", (who,)).fetchone()
        if a is None:
            return False, "Requests can only be assigned to staff or admin accounts."
        db.execute("UPDATE emergency_requests SET status='ASSIGNED', assigned_to=?, assigned_at=?, resolved_at=NULL, resolution_note=NULL, updated_at=? WHERE id=?",
                   (a["id"], stamp(now), stamp(now), rid))
        text = f"Assigned to {a['name']}." + (f" {note}" if note else "")
        body = f"{a['name']} from the temple staff has been assigned to help you." + (f" {note}" if note else "")
        title = "Help is on the way"
    elif status == "RESOLVED":
        db.execute("UPDATE emergency_requests SET status='RESOLVED', resolved_at=?, resolution_note=?, updated_at=? WHERE id=?",
                   (stamp(now), note or None, stamp(now), rid))
        text = "Marked resolved." + (f" {note}" if note else "")
        body = "Your request has been marked resolved by the temple staff." + (f" {note}" if note else "") + " If you still need help, raise a new request."
        title = "Your request is resolved"
    else:
        db.execute("UPDATE emergency_requests SET status='PENDING', assigned_to=NULL, assigned_at=NULL, resolved_at=NULL, resolution_note=NULL, updated_at=? WHERE id=?",
                   (stamp(now), rid))
        text = "Set back to pending." + (f" {note}" if note else "")
        body = "Your request is waiting for a staff member again. We have not forgotten it."
        title = "Your request is pending again"
    ev = db.execute("INSERT INTO emergency_events (request_id, status, by_user, note, created_at) VALUES (?,?,?,?,?)",
                    (rid, status, staff["id"], text, stamp(now))).lastrowid
    notify.create(db, r["user_id"], "emergency", title, body, now, r["booking_id"], "/emergency", f"emg:{rid}:{status}:{ev}",
                  "success" if status == "RESOLVED" else "warning" if status == "PENDING" else "info")
    return True, f"Request #{rid} is now {status}."


# ------------------------------------------------------------------ reading
_SELECT = """SELECT e.*, u.name AS devotee, u.phone, a.name AS assignee, b.visitors, s.slot_date, s.start_time, s.end_time
             FROM emergency_requests e JOIN users u ON u.id=e.user_id LEFT JOIN users a ON a.id=e.assigned_to
             LEFT JOIN bookings b ON b.id=e.booking_id LEFT JOIN slots s ON s.id=b.slot_id"""


def _decorate(db, rows, now):
    out = []
    for r in rows:
        d = dict(r)
        d["kind_label"] = kind_label(r["kind"])
        d["priority"] = KINDS[r["kind"]][1]
        d["zone_name"] = zones.zone_name(db, r["zone_key"]) if r["zone_key"] else None
        end = _dt(r["resolved_at"]) if r["resolved_at"] else now
        d["age_minutes"] = max(0, int((end - _dt(r["created_at"])).total_seconds() // 60))
        d["urgent"] = r["status"] == "PENDING" and (r["kind"] in URGENT_KINDS or d["age_minutes"] >= URGENT_AFTER_MIN)
        out.append(d)
    return out


def active_requests(db, now):
    rows = db.execute(f"{_SELECT} WHERE e.status != 'RESOLVED' ORDER BY e.id").fetchall()
    out = _decorate(db, rows, now)
    out.sort(key=lambda d: (not d["urgent"], d["status"] != "PENDING", d["created_at"]))
    return out


def history(db, now, status=None, kind=None, limit=100):
    sql, args = f"{_SELECT} WHERE 1=1", []
    if status in STATUSES:
        sql += " AND e.status=?"
        args.append(status)
    if kind in KINDS:
        sql += " AND e.kind=?"
        args.append(kind)
    return _decorate(db, db.execute(sql + " ORDER BY e.id DESC LIMIT ?", args + [limit]).fetchall(), now)


def user_requests(db, user_id, now, limit=30):
    return _decorate(db, db.execute(f"{_SELECT} WHERE e.user_id=? ORDER BY e.id DESC LIMIT ?", (user_id, limit)).fetchall(), now)


def events_for(db, request_ids):
    out = {}
    if not request_ids:
        return out
    q = ",".join("?" * len(request_ids))
    for ev in db.execute(f"""SELECT ev.*, u.name AS by_name FROM emergency_events ev LEFT JOIN users u ON u.id=ev.by_user
                             WHERE ev.request_id IN ({q}) ORDER BY ev.id""", list(request_ids)).fetchall():
        out.setdefault(ev["request_id"], []).append(ev)
    return out


def counts(db, now):
    act = active_requests(db, now)
    return {"pending": sum(1 for a in act if a["status"] == "PENDING"), "assigned": sum(1 for a in act if a["status"] == "ASSIGNED"),
            "urgent": sum(1 for a in act if a["urgent"]), "open": len(act)}


def staff_list(db):
    return db.execute("SELECT id, name, role FROM users WHERE role IN ('staff','admin') ORDER BY role DESC, name").fetchall()


# ------------------------------------------------------------------ feedback
def feedback_booking(db, user_id, booking_id, now):
    """(booking_row, problem). The devotee may rate only their own booking, after they have entered and the visit is over."""
    b = db.execute("""SELECT b.id, b.user_id, b.visitors, b.status, s.slot_date, s.start_time, s.end_time, c.checked_in_at, fb.id AS feedback_id
                      FROM bookings b JOIN slots s ON s.id=b.slot_id LEFT JOIN checkins c ON c.booking_id=b.id
                      LEFT JOIN feedback fb ON fb.booking_id=b.id WHERE b.id=? AND b.user_id=?""", (booking_id, user_id)).fetchone()
    if b is None:
        return None, "We could not find that booking."
    if not b["checked_in_at"]:
        return b, "You can rate a darshan after you have entered the temple with this ticket."
    if not notify.visit_finished(db, b, now):
        return b, "Your visit is still going on. You can rate it once you have left the temple or the slot has ended."
    if b["feedback_id"]:
        return b, "You have already sent feedback for this visit. Thank you."
    return b, None


def _score(value, required=False):
    try:
        v = int(value)
    except (TypeError, ValueError):
        return None if not required else False
    return v if 1 <= v <= 5 else False


def submit_feedback(db, user_id, booking_id, rating, queue_rating, facilities_rating, comment, now):
    """Returns (ok, message). Call inside a transaction."""
    b, problem = feedback_booking(db, user_id, booking_id, now)
    if problem:
        return False, problem
    r, q, f = _score(rating, True), _score(queue_rating), _score(facilities_rating)
    if r is False:
        return False, "Please choose an overall rating from 1 to 5 stars."
    if q is False or f is False:
        return False, "Ratings must be from 1 to 5."
    comment = (comment or "").strip()
    if len(comment) > 600:
        return False, "Please keep your comment under 600 characters."
    db.execute("""INSERT INTO feedback (booking_id, user_id, rating, queue_rating, facilities_rating, comment, created_at)
                  VALUES (?,?,?,?,?,?,?)""", (booking_id, user_id, r, q, f, comment or None, stamp(now)))
    return True, "Thank you. Your feedback has been recorded."


def analytics(db, now, days=30):
    """Feedback analytics from real submissions only. Nothing is estimated or filled in."""
    since = stamp(now - timedelta(days=days))
    q1 = lambda sql, a=(): db.execute(sql, a).fetchone()
    tot = q1("""SELECT COUNT(*) AS n, AVG(rating) AS avg, AVG(queue_rating) AS q, AVG(facilities_rating) AS f,
                SUM(rating>=4) AS happy, SUM(rating<=2) AS unhappy, SUM(comment IS NOT NULL) AS comments FROM feedback""")
    recent = q1("SELECT COUNT(*) AS n, AVG(rating) AS avg FROM feedback WHERE created_at>=?", (since,))
    dist = {i: 0 for i in range(1, 6)}
    for r in db.execute("SELECT rating, COUNT(*) AS n FROM feedback GROUP BY rating"):
        dist[r["rating"]] = r["n"]
    by_slot = db.execute("""SELECT s.start_time, s.end_time, COUNT(*) AS n, AVG(f.rating) AS avg, AVG(f.queue_rating) AS q
                            FROM feedback f JOIN bookings b ON b.id=f.booking_id JOIN slots s ON s.id=b.slot_id
                            GROUP BY s.start_time, s.end_time ORDER BY s.start_time""").fetchall()
    by_day = db.execute("""SELECT substr(f.created_at,1,10) AS day, COUNT(*) AS n, AVG(f.rating) AS avg FROM feedback f
                           WHERE f.created_at>=? GROUP BY day ORDER BY day""", (since,)).fetchall()
    comments = db.execute("""SELECT f.*, u.name, s.slot_date, s.start_time FROM feedback f JOIN users u ON u.id=f.user_id
                             JOIN bookings b ON b.id=f.booking_id JOIN slots s ON s.id=b.slot_id
                             WHERE f.comment IS NOT NULL ORDER BY f.id DESC LIMIT 15""").fetchall()
    low = db.execute("""SELECT f.*, u.name, s.slot_date, s.start_time FROM feedback f JOIN users u ON u.id=f.user_id
                        JOIN bookings b ON b.id=f.booking_id JOIN slots s ON s.id=b.slot_id
                        WHERE f.rating<=2 ORDER BY f.id DESC LIMIT 10""").fetchall()
    visits = 0
    for r in db.execute("""SELECT b.id, b.user_id, s.slot_date, s.end_time, c.checked_in_at FROM checkins c
                           JOIN bookings b ON b.id=c.booking_id JOIN slots s ON s.id=b.slot_id""").fetchall():
        if notify.visit_finished(db, {"id": r["id"], "slot_date": r["slot_date"], "end_time": r["end_time"], "checked_in_at": r["checked_in_at"]}, now):
            visits += 1
    n = tot["n"] or 0
    return {"total": n, "average": tot["avg"], "queue_avg": tot["q"], "facilities_avg": tot["f"],
            "satisfied_pct": round(100 * (tot["happy"] or 0) / n) if n else None, "unhappy": tot["unhappy"] or 0,
            "distribution": dist, "max_dist": max(dist.values()) or 1, "by_slot": by_slot, "by_day": by_day,
            "comments": comments, "low": low, "recent_n": recent["n"], "recent_avg": recent["avg"], "days": days,
            "finished_visits": visits, "response_pct": round(100 * n / visits) if visits else None}
