"""Notifications: booking confirmation, slot reminders, queue position / waiting time, entry delay and schedule
change alerts, emergency status updates and post-darshan feedback prompts.

HOW DELIVERY WORKS (honest by design)
  * In-app notifications are ALWAYS stored and shown (bell icon and /notifications). They need no provider.
  * SMS and email are optional. They are sent ONLY when a provider is configured through environment variables
    (see providers()). Every attempt is recorded in notification_deliveries with its real outcome:
        queued          waiting to be sent by the dispatcher
        sent            the provider accepted it
        failed          the provider refused or could not be reached (detail says why)
        not_configured  no provider is set up, so NOTHING was sent
        disabled        a provider exists but an admin switched that channel off, so NOTHING was sent
        no_contact      the devotee has no usable phone number / email, so NOTHING was sent
    The app never says "SMS sent" or "email sent" for anything except status 'sent'.

Event notifications are produced by sync_user(), which looks at the real bookings, check-ins, zone presence and
entry-control state and creates each notification once (dedupe_key), so no background worker is needed.
"""
import json
import math
import os
import smtplib
import ssl
import threading
import urllib.request
from datetime import datetime, timedelta
from email.message import EmailMessage

import zones
from db import connect

STAMP = zones.STAMP
CHANNELS = ("sms", "email")
DEFAULTS = {"notify_sms_enabled": "1", "notify_email_enabled": "1", "reminder_minutes": "60",
            "queue_minutes_per_group": "2"}
KIND_LABEL = {"booking_confirmed": "Booking", "reminder": "Reminder", "queue": "Queue", "entry_delay": "Entry",
              "entry_open": "Entry", "schedule_change": "Schedule", "emergency": "Emergency", "released": "Booking",
              "waitlist": "Waiting list", "feedback": "Feedback"}


def stamp(dt):
    return dt.strftime(STAMP)


def _dt(text):
    return datetime.strptime(text[:19], STAMP)


# ------------------------------------------------------------------ settings
def get_setting(db, key):
    r = db.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else DEFAULTS[key]


def set_setting(db, key, value):
    db.execute("INSERT INTO app_settings (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, str(value)))


def settings(db):
    return {"sms_enabled": get_setting(db, "notify_sms_enabled") == "1",
            "email_enabled": get_setting(db, "notify_email_enabled") == "1",
            "reminder_minutes": int(get_setting(db, "reminder_minutes")),
            "minutes_per_group": int(get_setting(db, "queue_minutes_per_group"))}


def update_settings(db, sms_enabled, email_enabled, reminder_minutes, minutes_per_group):
    """Returns (ok, message). Call inside a transaction."""
    try:
        rm, mg = int(reminder_minutes), int(minutes_per_group)
    except (TypeError, ValueError):
        return False, "Reminder lead time and minutes per group must be whole numbers."
    if not 5 <= rm <= 720:
        return False, "The reminder can go out 5 to 720 minutes before the slot."
    if not 1 <= mg <= 30:
        return False, "Minutes per group must be 1 to 30."
    set_setting(db, "notify_sms_enabled", "1" if sms_enabled else "0")
    set_setting(db, "notify_email_enabled", "1" if email_enabled else "0")
    set_setting(db, "reminder_minutes", rm)
    set_setting(db, "queue_minutes_per_group", mg)
    return True, "Notification settings saved."


# ------------------------------------------------------------------ providers (environment variables only)
def providers(env=None):
    """Which optional channels have a provider configured. Secrets are never returned."""
    env = os.environ if env is None else env
    sms_url = (env.get("DEVADARSHAN_SMS_WEBHOOK_URL") or "").strip()
    smtp_host = (env.get("DEVADARSHAN_SMTP_HOST") or "").strip()
    smtp_from = (env.get("DEVADARSHAN_SMTP_FROM") or "").strip()
    return {
        "sms": {"configured": sms_url.startswith(("http://", "https://")),
                "label": "SMS (HTTP webhook to your SMS gateway)", "needs": "DEVADARSHAN_SMS_WEBHOOK_URL"},
        "email": {"configured": bool(smtp_host and smtp_from),
                  "label": "Email (SMTP)", "needs": "DEVADARSHAN_SMTP_HOST and DEVADARSHAN_SMTP_FROM"},
    }


def send_sms(phone, message, env=None):
    """POST {"to": "+91XXXXXXXXXX", "message": "..."} to the configured webhook. Raises on any failure."""
    env = os.environ if env is None else env
    req = urllib.request.Request(
        env["DEVADARSHAN_SMS_WEBHOOK_URL"].strip(),
        data=json.dumps({"to": "+91" + phone, "message": message}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    token = (env.get("DEVADARSHAN_SMS_WEBHOOK_TOKEN") or "").strip()
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=8) as resp:
        if not 200 <= resp.status < 300:
            raise RuntimeError(f"SMS gateway answered HTTP {resp.status}")


def send_email(address, subject, message, env=None):
    env = os.environ if env is None else env
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = env["DEVADARSHAN_SMTP_FROM"].strip(), address, subject
    msg.set_content(message)
    host = env["DEVADARSHAN_SMTP_HOST"].strip()
    port = int(env.get("DEVADARSHAN_SMTP_PORT") or 587)
    with smtplib.SMTP(host, port, timeout=8) as s:
        if (env.get("DEVADARSHAN_SMTP_STARTTLS", "1")) != "0":
            s.starttls(context=ssl.create_default_context())
        user = (env.get("DEVADARSHAN_SMTP_USER") or "").strip()
        if user:
            s.login(user, env.get("DEVADARSHAN_SMTP_PASSWORD", ""))
        s.send_message(msg)


# ------------------------------------------------------------------ creating notifications
def _plan_channel(db, channel, user, prov, cfg):
    """(status, detail) recorded for one optional channel at creation time. Nothing is sent here."""
    if not prov[channel]["configured"]:
        return "not_configured", "No provider is configured, so nothing was sent. The in-app notification was delivered."
    if not cfg[f"{channel}_enabled"]:
        return "disabled", "This channel is switched off by an admin, so nothing was sent."
    if channel == "sms" and not (user["phone"] or "").strip():
        return "no_contact", "This devotee has no phone number on file, so nothing was sent."
    if channel == "email" and not (user["email"] or "").strip():
        return "no_contact", "This user has no email address on file, so nothing was sent."
    return "queued", None


def create(db, user_id, kind, title, body, now, booking_id=None, link=None, dedupe_key=None, severity="info", at=None):
    """Store one in-app notification and record what will happen on SMS / email. Call inside a transaction.
    Returns the notification id, or None when the same event was already notified (dedupe_key)."""
    cur = db.execute("""INSERT OR IGNORE INTO notifications (user_id, kind, severity, title, body, booking_id, link, dedupe_key, created_at)
                        VALUES (?,?,?,?,?,?,?,?,?)""",
                     (user_id, kind, severity, title, body, booking_id, link, dedupe_key, stamp(at or now)))
    if cur.rowcount == 0:
        return None
    nid = cur.lastrowid
    user = db.execute("SELECT phone, email, is_demo FROM users WHERE id=?", (user_id,)).fetchone()
    prov, cfg = providers(), settings(db)
    for ch in CHANNELS:
        if user["is_demo"]:                       # seeded demonstration accounts have no real contact details: never send
            status, detail = "no_contact", "DEMO account: nothing is ever sent to demonstration accounts."
        else:
            status, detail = _plan_channel(db, ch, user, prov, cfg)
        db.execute("INSERT INTO notification_deliveries (notification_id, channel, status, detail, created_at) VALUES (?,?,?,?,?)",
                   (nid, ch, status, detail, stamp(now)))
    return nid


def dispatch_pending(db, now, limit=20, sender_sms=None, sender_email=None):
    """Send the queued SMS / email and record the REAL outcome of each. Do not call inside a transaction
    (it makes network calls). Returns how many were attempted."""
    sender_sms, sender_email = sender_sms or send_sms, sender_email or send_email
    rows = db.execute("""SELECT d.id, d.channel, n.title, n.body, u.phone, u.email FROM notification_deliveries d
                         JOIN notifications n ON n.id=d.notification_id JOIN users u ON u.id=n.user_id
                         WHERE d.status='queued' ORDER BY d.id LIMIT ?""", (limit,)).fetchall()
    for r in rows:
        try:
            if r["channel"] == "sms":
                sender_sms(r["phone"], f"DevaDarshan: {r['title']}. {r['body']}"[:300])
            else:
                sender_email(r["email"], f"DevaDarshan: {r['title']}", r["body"])
            status, detail = "sent", None
        except Exception as exc:                      # a provider problem must never break the app
            status, detail = "failed", f"{type(exc).__name__}: {exc}"[:200]
        db.execute("UPDATE notification_deliveries SET status=?, detail=?, attempted_at=? WHERE id=?",
                   (status, detail, stamp(now), r["id"]))
    return len(rows)


def dispatch_in_background(db_path, now):
    """Fire-and-forget dispatch on its own connection so a slow provider never slows a page."""
    def run():
        conn = connect(db_path)
        try:
            dispatch_pending(conn, now)
        finally:
            conn.close()
    threading.Thread(target=run, daemon=True).start()


# ------------------------------------------------------------------ reading
def unread_count(db, user_id):
    return db.execute("SELECT COUNT(*) FROM notifications WHERE user_id=? AND read_at IS NULL", (user_id,)).fetchone()[0]


def list_for_user(db, user_id, limit=60):
    return db.execute("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT ?", (user_id, limit)).fetchall()


def mark_read(db, user_id, now, notification_id=None):
    if notification_id is None:
        db.execute("UPDATE notifications SET read_at=? WHERE user_id=? AND read_at IS NULL", (stamp(now), user_id))
    else:
        db.execute("UPDATE notifications SET read_at=? WHERE id=? AND user_id=? AND read_at IS NULL",
                   (stamp(now), notification_id, user_id))


def delivery_summary(db):
    """Counts per channel and status, for the admin page."""
    out = {ch: {} for ch in CHANNELS}
    for r in db.execute("SELECT channel, status, COUNT(*) AS n FROM notification_deliveries GROUP BY channel, status"):
        out[r["channel"]][r["status"]] = r["n"]
    return out


def recent_log(db, limit=40):
    return db.execute("""SELECT n.id, n.created_at, n.kind, n.title, u.name,
             MAX(CASE WHEN d.channel='sms' THEN d.status END) AS sms, MAX(CASE WHEN d.channel='sms' THEN d.detail END) AS sms_detail,
             MAX(CASE WHEN d.channel='email' THEN d.status END) AS email, MAX(CASE WHEN d.channel='email' THEN d.detail END) AS email_detail
             FROM notifications n JOIN users u ON u.id=n.user_id LEFT JOIN notification_deliveries d ON d.notification_id=n.id
             GROUP BY n.id ORDER BY n.id DESC LIMIT ?""", (limit,)).fetchall()


DELIVERY_TEXT = {"queued": "queued to send", "sent": "sent", "failed": "failed", "not_configured": "not sent: no provider configured",
                 "disabled": "not sent: channel switched off", "no_contact": "not sent: no contact details", None: "n/a"}


# ------------------------------------------------------------------ queue position and waiting time
def queue_status(db, booking_id, now):
    """Where a checked-in group stands before darshan, from the live zone tracking. An ESTIMATE:
    groups ahead x the admin-set minutes per group. None when the group is not waiting in the entrance / queue."""
    me = zones.presence(db, booking_id)
    if me is None or me["zone_key"] not in ("entrance", "queue") or me["visit_day"] != now.strftime("%Y-%m-%d"):
        return None
    fresh = stamp(now - timedelta(hours=zones.STALE_HOURS))
    if me["since"] < fresh:
        return None
    if me["zone_key"] == "queue":
        ahead = db.execute("""SELECT COUNT(*) AS g, COALESCE(SUM(visitors),0) AS p FROM zone_presence
                              WHERE zone_key='queue' AND visit_day=? AND since>=? AND (since<? OR (since=? AND booking_id<?))""",
                           (me["visit_day"], fresh, me["since"], me["since"], booking_id)).fetchone()
    else:                       # still at the entrance: everyone in the queue area plus earlier arrivals at the entrance
        ahead = db.execute("""SELECT COUNT(*) AS g, COALESCE(SUM(visitors),0) AS p FROM zone_presence
                              WHERE visit_day=? AND since>=? AND (zone_key='queue' OR (zone_key='entrance' AND (since<? OR (since=? AND booking_id<?))))""",
                           (me["visit_day"], fresh, me["since"], me["since"], booking_id)).fetchone()
    per = settings(db)["minutes_per_group"]
    pos = ahead["g"] + 1
    return {"zone": me["zone_key"], "zone_name": zones.zone_name(db, me["zone_key"]), "position": pos,
            "groups_ahead": ahead["g"], "people_ahead": ahead["p"], "wait_minutes": pos * per, "minutes_per_group": per}


# ------------------------------------------------------------------ event notifications (idempotent)
def _slot_dt(day, hhmm):
    return datetime.fromisoformat(f"{day} {hhmm}")


def visit_finished(db, row, now):
    """Checked in and either left the temple (exit scan) or the slot has ended."""
    if not row["checked_in_at"]:
        return False
    p = zones.presence(db, row["id"])
    return (p is not None and p["zone_key"] == zones.DEPARTED) or _slot_dt(row["slot_date"], row["end_time"]) <= now


def sync_user(db, user_id, now):
    """Create every notification this devotee is due, once each. Call inside a transaction.
    Returns the number created."""
    made = 0
    cfg = settings(db)
    link_ticket = lambda bid: f"/ticket/{bid}"

    def add(*a, **kw):
        nonlocal made
        if create(db, user_id, *a, **kw) is not None:
            made += 1

    day0 = (now - timedelta(days=2)).strftime("%Y-%m-%d")
    rows = db.execute("""SELECT b.id, b.visitors, b.status, b.confirmed_at, b.release_reason, s.slot_date, s.start_time, s.end_time,
                                c.checked_in_at, fb.id AS feedback_id
                         FROM bookings b JOIN slots s ON s.id=b.slot_id LEFT JOIN checkins c ON c.booking_id=b.id
                         LEFT JOIN feedback fb ON fb.booking_id=b.id
                         WHERE b.user_id=? AND s.slot_date>=? AND (b.status='confirmed' OR b.release_reason='no_show')
                         ORDER BY s.slot_date, s.start_time""", (user_id, day0)).fetchall()
    today = now.strftime("%Y-%m-%d")
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")
    pending_entry = []
    for b in rows:
        when = f"{b['slot_date']} {b['start_time'][:5]}"
        slot_txt = f"{b['slot_date']}, {b['start_time']} to {b['end_time']}"
        if b["release_reason"] == "no_show":
            add("released", "Booking released", f"Your booking for {slot_txt} was released because no entry was recorded within the grace period. "
                "You can book another slot.", now, b["id"], "/book", f"released:{b['id']}", "warning")
            continue
        if b["confirmed_at"]:
            add("booking_confirmed", "Booking confirmed",
                f"Your darshan for {b['visitors']} visitor{'s' if b['visitors'] != 1 else ''} is confirmed for {slot_txt}. "
                "Show the QR ticket at the entrance.", now, b["id"], link_ticket(b["id"]), f"confirm:{b['id']}", "success",
                at=_dt(b["confirmed_at"]))
        start = _slot_dt(b["slot_date"], b["start_time"])
        end = _slot_dt(b["slot_date"], b["end_time"])
        if not b["checked_in_at"] and end > now:
            pending_entry.append(b)
            if b["slot_date"] == today and now <= start and (start - now) <= timedelta(minutes=cfg["reminder_minutes"]):
                mins = max(1, math.ceil((start - now).total_seconds() / 60))
                add("reminder", "Darshan slot starting soon",
                    f"Your slot starts at {b['start_time']} (in about {mins} min). Please reach the entrance a little early with your QR ticket.",
                    now, b["id"], link_ticket(b["id"]), f"remind:{b['id']}", "info")
            elif b["slot_date"] == tomorrow:
                add("reminder", "Darshan tomorrow",
                    f"Reminder: your darshan is tomorrow, {slot_txt}. Keep your QR ticket ready.", now, b["id"],
                    link_ticket(b["id"]), f"remind1d:{b['id']}", "info")
        if b["checked_in_at"]:
            q = queue_status(db, b["id"], now)
            if q:
                last = db.execute("""SELECT created_at FROM notifications WHERE user_id=? AND booking_id=? AND kind='queue'
                                     ORDER BY id DESC LIMIT 1""", (user_id, b["id"])).fetchone()
                if last is None or q["position"] <= 3 or now - _dt(last["created_at"]) >= timedelta(minutes=2):
                    add("queue", f"Queue update: you are number {q['position']}",
                        f"{q['groups_ahead']} group{'s' if q['groups_ahead'] != 1 else ''} ahead of you ({q['people_ahead']} people) at the {q['zone_name']}. "
                        f"Estimated wait about {q['wait_minutes']} minutes (an estimate, not a promise).",
                        now, b["id"], link_ticket(b["id"]), f"queue:{b['id']}:{q['zone']}:{q['position']}", "info")
            if visit_finished(db, b, now) and not b["feedback_id"]:
                add("feedback", "How was your darshan?", "Thank you for visiting. Please rate your visit and tell us how we can improve.",
                    now, b["id"], f"/feedback/{b['id']}", f"feedback:{b['id']}", "info")

    # entry delay / slow / pause alerts: only for groups due to enter today who have not entered yet
    due_today = [b for b in pending_entry if b["slot_date"] == today]
    if due_today:
        st = zones.entry_state(db, now)
        ec = db.execute("SELECT updated_at FROM entry_control WHERE id=1").fetchone()["updated_at"] or ""
        if st["mode"] in ("delay", "pause", "slow"):
            if st["mode"] == "delay":
                m = max(1, math.ceil(st["remaining_seconds"] / 60))
                title, body = "Entry is delayed", f"Entry to the temple is delayed by about {m} more minutes."
            elif st["mode"] == "pause":
                title, body = "Entry is paused", "Entry to the temple is paused by the administration. Please wait; we will tell you when it reopens."
            else:
                title, body = "Entry is slowed", "Entry is slowed because of crowding. Expect a longer wait at the entrance."
            if st["note"]:
                body += f" Note from the temple: {st['note']}"
            for b in due_today:
                add("entry_delay", title, body, now, b["id"], link_ticket(b["id"]), f"entry:{ec}:{st['mode']}", "warning")
        else:
            for b in due_today:
                had = db.execute("""SELECT kind FROM notifications WHERE user_id=? AND kind IN ('entry_delay','entry_open')
                                    AND created_at>=? ORDER BY id DESC LIMIT 1""", (user_id, today + " 00:00:00")).fetchone()
                if had and had["kind"] == "entry_delay":
                    add("entry_open", "Entry has reopened", "Entry to the temple is open again. Please proceed to the entrance with your QR ticket.",
                        now, b["id"], link_ticket(b["id"]), f"entryopen:{ec}", "success")
    for w in db.execute("""SELECT w.id, w.offer_expires_at, w.booking_id, s.slot_date, s.start_time, s.end_time FROM waitlist w
                           JOIN slots s ON s.id=w.slot_id WHERE w.user_id=? AND w.status='offered'""", (user_id,)).fetchall():
        add("waitlist", "A place is held for you",
            f"A place opened for {w['slot_date']}, {w['start_time']} to {w['end_time']}. Complete the demo payment before {w['offer_expires_at'][11:16]} "
            "or it passes to the next person.", now, w["booking_id"], f"/pay/{w['booking_id']}" if w["booking_id"] else "/dashboard",
            f"offer:{w['id']}", "urgent")
    return made


# ------------------------------------------------------------------ announcements (entry delay / schedule change)
ANNOUNCE_KINDS = {"schedule_change": "Schedule change", "entry_delay": "Entry delay"}


def announce(db, kind, title, body, now, admin_id, slot_date=None, slot_start=None):
    """Tell every devotee with a confirmed, not-yet-entered booking on that date (and slot time, if given).
    Returns (ok, message, recipients). Call inside a transaction."""
    title, body = (title or "").strip(), (body or "").strip()
    if kind not in ANNOUNCE_KINDS:
        return False, "Choose schedule change or entry delay.", 0
    if not title or not body:
        return False, "A title and a message are needed.", 0
    if len(title) > 80 or len(body) > 400:
        return False, "Keep the title under 80 and the message under 400 characters.", 0
    try:
        day = datetime.strptime(slot_date, "%Y-%m-%d").date().isoformat()
    except (TypeError, ValueError):
        return False, "Choose the date this applies to.", 0
    args, sql = [day], """SELECT b.id, b.user_id FROM bookings b JOIN slots s ON s.id=b.slot_id
                          LEFT JOIN checkins c ON c.booking_id=b.id
                          WHERE b.status='confirmed' AND c.id IS NULL AND s.slot_date=?"""
    if slot_start:
        sql += " AND s.start_time=?"
        args.append(slot_start)
    people = db.execute(sql, args).fetchall()
    aid = db.execute("""INSERT INTO announcements (kind, title, body, slot_date, slot_start, recipients, created_by, created_at)
                        VALUES (?,?,?,?,?,?,?,?)""", (kind, title, body, day, slot_start or None, len(people), admin_id, stamp(now))).lastrowid
    for p in people:
        create(db, p["user_id"], kind, title, body, now, p["id"], f"/ticket/{p['id']}", f"announce:{aid}:{p['id']}", "warning")
    return True, f"Sent to {len(people)} booking{'s' if len(people) != 1 else ''} as in-app notifications.", len(people)


def recent_announcements(db, limit=10):
    return db.execute("""SELECT a.*, u.name AS admin FROM announcements a LEFT JOIN users u ON u.id=a.created_by
                         ORDER BY a.id DESC LIMIT ?""", (limit,)).fetchall()
