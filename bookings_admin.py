"""Booking management for administrators: search, filter, full details, QR, history and cancellation.

Reuses the existing tables only (bookings, payments, slots, checkins, zone events). Cancelling uses the same rules and the same
status changes as the devotee's own cancel, so slot occupancy (confirmed + pending bookings) is corrected automatically and the
waiting list is offered the freed places. Administrator actions are recorded in booking_events.
"""
from datetime import datetime

import noshow
import notify
import zones

PER_PAGE = 25
STATUS_FILTERS = (("", "All statuses"), ("confirmed", "Confirmed"), ("pending", "Pending payment"), ("completed", "Completed"),
                  ("cancelled", "Cancelled"), ("no_show", "No-show (released)"), ("expired", "Hold expired"))
SOURCE_FILTERS = (("", "Real and demo"), ("real", "Real only"), ("demo", "Demo only"))

# One definition of "completed": confirmed and the group has left the temple (exit scan recorded).
COMPLETED = "EXISTS (SELECT 1 FROM zone_events ze WHERE ze.booking_id=b.id AND ze.to_zone='departed')"
DISPLAY = f"""CASE WHEN b.release_reason='no_show' THEN 'no_show'
              WHEN b.status='confirmed' AND {COMPLETED} THEN 'completed'
              WHEN b.status='pending_payment' THEN 'pending' ELSE b.status END"""
LABELS = {"confirmed": "Confirmed", "pending": "Pending payment", "completed": "Completed", "cancelled": "Cancelled",
          "no_show": "No-show (released)", "expired": "Hold expired"}


def search(db, q="", status="", day="", source="", page=1):
    """Returns (rows, total, page, pages). All filters are optional and combined with AND."""
    sql = f"""FROM bookings b JOIN users u ON u.id=b.user_id JOIN slots s ON s.id=b.slot_id
              LEFT JOIN payments p ON p.booking_id=b.id LEFT JOIN checkins c ON c.booking_id=b.id WHERE 1=1"""
    args = []
    q = (q or "").strip().lstrip("#")
    if q:
        if q.isdigit():
            # a short number is a booking ID; a long one may be part of a transaction ID (which contain the date digits)
            sql += " AND (b.id=? OR (LENGTH(?)>=6 AND p.txn_ref LIKE ?))"
            args += [int(q), q, f"%{q}%"]
        else:
            sql += " AND (u.name LIKE ? OR u.email LIKE ? OR p.txn_ref LIKE ?)"
            args += [f"%{q}%"] * 3
    if status in LABELS:
        sql += f" AND ({DISPLAY})=?"
        args.append(status)
    else:
        status = ""
    try:
        day = datetime.strptime(day, "%Y-%m-%d").date().isoformat()
        sql += " AND s.slot_date=?"
        args.append(day)
    except (TypeError, ValueError):
        day = ""
    if source == "real":
        sql += " AND u.is_demo=0"
    elif source == "demo":
        sql += " AND u.is_demo=1"
    else:
        source = ""
    total = db.execute("SELECT COUNT(*) " + sql, args).fetchone()[0]
    pages = max(1, -(-total // PER_PAGE))
    page = min(max(1, page), pages)
    rows = db.execute(f"""SELECT b.id, b.visitors, b.status, b.annaprasadam, b.created_at, u.name, u.email, u.is_demo, s.slot_date, s.start_time, s.end_time,
                          p.status AS pay_status, p.txn_ref, p.amount_inr, c.checked_in_at, ({DISPLAY}) AS shown
                          {sql} ORDER BY s.slot_date DESC, s.start_time DESC, b.id DESC LIMIT ? OFFSET ?""", args + [PER_PAGE, (page - 1) * PER_PAGE]).fetchall()
    return rows, total, page, pages


def detail(db, booking_id, now):
    b = db.execute(f"""SELECT b.*, u.name, u.email, u.phone, u.is_demo, s.slot_date, s.start_time, s.end_time, s.capacity,
                       p.status AS pay_status, p.txn_ref, p.amount_inr, p.paid_at, p.created_at AS pay_created,
                       c.checked_in_at, st.name AS staff_name, ({DISPLAY}) AS shown
                       FROM bookings b JOIN users u ON u.id=b.user_id JOIN slots s ON s.id=b.slot_id
                       LEFT JOIN payments p ON p.booking_id=b.id LEFT JOIN checkins c ON c.booking_id=b.id LEFT JOIN users st ON st.id=c.staff_id
                       WHERE b.id=?""", (booking_id,)).fetchone()
    if b is None:
        return None
    used = db.execute("""SELECT COALESCE(SUM(visitors),0) FROM bookings WHERE slot_id=? AND status IN ('confirmed','pending_payment')""", (b["slot_id"],)).fetchone()[0]
    return {"b": b, "slot_used": used, "history": history(db, b), "progress": zones.visit_progress(db, b),
            "cancel_problem": cancel_problem(db, b, now), "label": LABELS.get(b["shown"], b["shown"])}


def history(db, b):
    """Chronological history built from the records themselves plus administrator actions."""
    ev = [(b["created_at"], "Booking started", f"{b['visitors']} visitor{'s' if b['visitors'] != 1 else ''}"
           + (", Annaprasadam selected" if b["annaprasadam"] else ""), None)]
    if b["pay_status"] in ("success", "refunded_demo") and b["paid_at"]:
        ev.append((b["paid_at"], "Demo payment received", f"{b['txn_ref']}, Rs {b['amount_inr']} (demo money)", None))
    if b["confirmed_at"]:
        ev.append((b["confirmed_at"], "Booking confirmed", "QR ticket issued", None))
    if b["checked_in_at"]:
        ev.append((b["checked_in_at"], "Checked in at the Main Entrance", b["staff_name"] or "", None))
    for z in db.execute("SELECT to_zone, created_at, note FROM zone_events WHERE booking_id=? AND to_zone!='entrance' ORDER BY id", (b["id"],)).fetchall():
        ev.append((z["created_at"], f"Reached: {zones.zone_name(db, z['to_zone'])}" if z["to_zone"] != zones.DEPARTED else "Left the temple", z["note"] or "", None))
    if b["prasadam_collected_at"]:
        ev.append((b["prasadam_collected_at"], "Annaprasadam collected", "", None))
    if b["release_reason"] == "no_show" and b["released_at"]:
        ev.append((b["released_at"], "Released as a no-show", "Places returned to the slot", None))
    elif b["status"] == "cancelled" and b["cancelled_at"]:
        ev.append((b["cancelled_at"], "Booking cancelled", "Places returned to the slot", None))
    if b["status"] == "expired":
        ev.append((b["created_at"], "Payment hold expired", "", None))
    for e in db.execute("SELECT e.*, u.name FROM booking_events e LEFT JOIN users u ON u.id=e.by_user WHERE e.booking_id=? ORDER BY e.id", (b["id"],)).fetchall():
        ev.append((e["created_at"], e["event"], e["note"] or "", e["name"]))
    return sorted(ev, key=lambda x: x[0] or "")


def cancel_problem(db, b, now):
    """Why this booking cannot be cancelled by an administrator, or None."""
    if b["status"] not in ("pending_payment", "confirmed"):
        return "This booking is already closed."
    if b["release_reason"]:
        return "This booking was already released."
    if db.execute("SELECT 1 FROM checkins WHERE booking_id=?", (b["id"],)).fetchone():
        return "The group has already been checked in, so the booking cannot be cancelled."
    if datetime.fromisoformat(f"{b['slot_date']} {b['end_time']}") <= now:
        return "The slot has already ended."
    return None


def cancel(db, booking_id, admin, reason, now, rate):
    """Cancel on behalf of the devotee. Returns (ok, message). Call inside a transaction."""
    reason = (reason or "").strip()
    if not 3 <= len(reason) <= 200:
        return False, "Please give a reason (3 to 200 characters); the devotee is told."
    b = db.execute("""SELECT b.*, s.slot_date, s.start_time, s.end_time FROM bookings b JOIN slots s ON s.id=b.slot_id WHERE b.id=?""", (booking_id,)).fetchone()
    if b is None:
        return False, "That booking does not exist."
    problem = cancel_problem(db, b, now)
    if problem:
        return False, problem
    stamp = now.strftime(zones.STAMP)
    db.execute("UPDATE bookings SET status='cancelled', cancelled_at=? WHERE id=?", (stamp, booking_id))
    db.execute("UPDATE payments SET status = CASE status WHEN 'success' THEN 'refunded_demo' ELSE 'expired' END WHERE booking_id=?", (booking_id,))
    db.execute("INSERT INTO booking_events (booking_id, event, by_user, note, created_at) VALUES (?,?,?,?,?)",
               (booking_id, "Cancelled by administrator", admin["id"], reason, stamp))
    notify.create(db, b["user_id"], "released", "Your booking was cancelled by the temple",
                  f"Your booking #{booking_id} for {b['slot_date']}, {b['start_time']} to {b['end_time']} was cancelled by the temple administration. Reason: {reason}. "
                  "(Demo payment: no real money was charged or refunded.)", now, booking_id, "/book", f"admin-cancel:{booking_id}", "warning")
    noshow.promote(db, now, rate)
    return True, f"Booking #{booking_id} cancelled. The places are free again and the waiting list has been offered them."
