"""Automatic demonstration data, kept separate from genuine records.

WHAT IT IS
  A reproducible set of realistic records so every dashboard, chart and analytics section is populated for a
  presentation without any manual entry. It is created automatically the first time the app starts on an empty
  database (and can be reloaded or removed from the admin dashboard).

HOW IT IS KEPT SEPARATE AND SAFE
  * Every demo account has users.is_demo = 1 and "(DEMO)" in its name. Every demo booking, payment, check-in, scan,
    zone event, notification, feedback, emergency request and waiting-list entry belongs to such an account, so a
    reset deletes exactly those rows and nothing that a real person created. The few rows not tied to an account
    (historic zone alerts) are listed in demo_rows. Genuine users, bookings, slots, settings and staff accounts are never touched.
  * Demo accounts have no real contact details: notifications to them are recorded as "DEMO account: nothing is sent".
  * The real forecasting code ignores demo records when it decides what counts as REAL attendance
    (ml_forecast.real_*). Demo footfall history is loaded through the existing SIMULATED mechanism and stays labelled simulated.
  * The "live" crowd on the day the data is loaded (people in zones, queue, open emergencies) is DEMO DATA. Pages that show it
    display a banner saying so, so it is never presented as real temple attendance.

REPRODUCIBLE
  A fixed random seed and dates relative to today, so the same day gives the same numbers. The live scenario is anchored to the
  app clock at the moment of loading (people were scanned "a few minutes ago"). It is rebuilt automatically when the app
  starts on a new day, and Reseed rebuilds it on demand.

CONSISTENCY
  Bookings, payments, check-ins, zone events, scan log, zone presence, Annaprasadam collection times, slot capacity and
  Annaprasadam capacity all follow the rules the live app enforces (verify() checks them and the tests run it).
"""
import random
import secrets
from datetime import date, datetime, timedelta

from werkzeug.security import generate_password_hash

import crowd
import ml_forecast
import notify
import prasadam
import zones
from db import transaction

SEED = 20260101
PASSWORD = "Demo@12345"
DEMO_TAG = " (DEMO)"
N_DEVOTEES = 40
HISTORY_DAYS = 14
RATE = 50                                   # demo rupees per visitor, same as the app

FIRST = ["Lakshmi", "Ramesh", "Anitha", "Suresh", "Kavitha", "Manjunath", "Shruthi", "Mahesh", "Savitha", "Prakash", "Geetha", "Nagaraj",
         "Meena", "Venkatesh", "Padma", "Ravi", "Sudha", "Harish", "Roopa", "Kiran", "Vasanthi", "Girish", "Pushpa", "Dinesh", "Radha",
         "Ashwin", "Jayanthi", "Mohan", "Nandini", "Srinivas", "Usha", "Chandru", "Vidya", "Basavaraj", "Sarala", "Naveen", "Bhavya", "Gopal", "Rekha", "Umesh"]
LAST = ["Gowda", "Rao", "Shetty", "Hegde", "Naik", "Iyer", "Reddy", "Murthy", "Kumar", "Bhat", "Patil", "Joshi", "Nayak", "Swamy", "Acharya", "Prasad"]
COMMENTS_GOOD = ["Peaceful darshan and the QR check-in was quick.", "Well organised. The slot system saved us a long wait.",
                 "Annaprasadam collection was smooth.", "Staff were polite and helpful.", "Loved being able to see the queue status."]
COMMENTS_MID = ["Good overall but the queue moved slowly near the entrance.", "Okay experience. More signs inside would help.",
                "Waiting time was longer than the estimate."]
COMMENTS_LOW = ["Too crowded in the queue area, waited a long time.", "Entry was delayed and nobody told us why.",
                "Prasadam counter was very crowded."]
GAP = {"queue": (2, 8), "darshan": (10, 30), "annaprasadam": (3, 10), "exit": (8, 20), "departed": (2, 8)}      # minutes between steps
DWELL = {"entrance": 12, "queue": 20, "darshan": 25, "annaprasadam": 15}                                      # longest "since" for live groups


def st(dt):
    return zones.stamp(dt)


# ------------------------------------------------------------------ state
def get(db, key, default=None):
    r = db.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def put(db, key, value):
    db.execute("INSERT INTO app_settings (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def info(db):
    """What the admin page shows about the demo data."""
    n = lambda q: db.execute(q).fetchone()[0]
    q = "FROM bookings b JOIN users u ON u.id=b.user_id WHERE u.is_demo=1"
    return {"loaded": n("SELECT COUNT(*) FROM users WHERE is_demo=1") > 0, "disabled": get(db, "demo_disabled") == "1",
            "seeded_at": get(db, "demo_seeded_at"), "anchor": get(db, "demo_anchor"),
            "devotees": n("SELECT COUNT(*) FROM users WHERE is_demo=1 AND role='devotee'"),
            "bookings": n(f"SELECT COUNT(*) {q}"),
            "checkins": n("SELECT COUNT(*) FROM checkins c JOIN bookings b ON b.id=c.booking_id JOIN users u ON u.id=b.user_id WHERE u.is_demo=1"),
            "feedback": n("SELECT COUNT(*) FROM feedback f JOIN users u ON u.id=f.user_id WHERE u.is_demo=1"),
            "emergencies": n("SELECT COUNT(*) FROM emergency_requests e JOIN users u ON u.id=e.user_id WHERE u.is_demo=1"),
            "notifications": n("SELECT COUNT(*) FROM notifications x JOIN users u ON u.id=x.user_id WHERE u.is_demo=1"),
            "genuine_devotees": n("SELECT COUNT(*) FROM users WHERE is_demo=0 AND role='devotee'"),
            "genuine_bookings": n("SELECT COUNT(*) FROM bookings b JOIN users u ON u.id=b.user_id WHERE u.is_demo=0"),
            "password": PASSWORD, "accounts": [r["email"] for r in db.execute(
                "SELECT email FROM users WHERE is_demo=1 AND role='devotee' ORDER BY id LIMIT 3").fetchall()]}


def is_loaded(db):
    return db.execute("SELECT 1 FROM users WHERE is_demo=1 LIMIT 1").fetchone() is not None


def has_genuine_activity(db):
    return db.execute("SELECT 1 FROM users WHERE is_demo=0 AND role='devotee' LIMIT 1").fetchone() is not None or \
        db.execute("SELECT 1 FROM bookings b JOIN users u ON u.id=b.user_id WHERE u.is_demo=0 LIMIT 1").fetchone() is not None


# ------------------------------------------------------------------ removing demo rows (never genuine ones)
def reset(db, now):
    """Delete exactly the demonstration rows. Call inside a transaction. Returns {table: rows removed}."""
    D = "SELECT id FROM users WHERE is_demo=1"
    B = "SELECT b.id FROM bookings b JOIN users u ON u.id=b.user_id WHERE u.is_demo=1"
    steps = [
        ("notification_deliveries", f"DELETE FROM notification_deliveries WHERE notification_id IN (SELECT id FROM notifications WHERE user_id IN ({D}) OR booking_id IN ({B}))"),
        ("notifications", f"DELETE FROM notifications WHERE user_id IN ({D}) OR booking_id IN ({B})"),
        ("feedback", f"DELETE FROM feedback WHERE user_id IN ({D})"),
        ("emergency_events", f"DELETE FROM emergency_events WHERE request_id IN (SELECT id FROM emergency_requests WHERE user_id IN ({D}))"),
        ("emergency_requests", f"DELETE FROM emergency_requests WHERE user_id IN ({D})"),
        ("booking_events", f"DELETE FROM booking_events WHERE booking_id IN ({B})"),
        ("seva_bookings", f"DELETE FROM seva_bookings WHERE user_id IN ({D})"),
        ("waitlist", f"DELETE FROM waitlist WHERE user_id IN ({D})"),
        ("scan_log", f"DELETE FROM scan_log WHERE booking_id IN ({B}) OR staff_id IN ({D})"),
        ("zone_events", f"DELETE FROM zone_events WHERE booking_id IN ({B})"),
        ("zone_presence", f"DELETE FROM zone_presence WHERE booking_id IN ({B})"),
        ("checkins", f"DELETE FROM checkins WHERE booking_id IN ({B})"),
        ("payments", f"DELETE FROM payments WHERE booking_id IN ({B})"),
        ("bookings", f"DELETE FROM bookings WHERE user_id IN ({D})"),
        ("zone_alerts", "DELETE FROM zone_alerts WHERE id IN (SELECT row_id FROM demo_rows WHERE tbl='zone_alerts')"),
        ("demo_rows", "DELETE FROM demo_rows"),
        ("users", "DELETE FROM users WHERE is_demo=1"),
    ]
    out = {t: db.execute(sql).rowcount for t, sql in steps}
    if get(db, "demo_sim_loaded") == "1":              # the simulated footfall history that this seeder loaded
        out["attendance_history"] = db.execute("DELETE FROM attendance_history WHERE source='simulated'").rowcount
        out["footfall_predictions"] = db.execute("DELETE FROM footfall_predictions WHERE simulated=1").rowcount
    db.execute("DELETE FROM app_settings WHERE key IN ('demo_seeded_at','demo_anchor','demo_sim_loaded','demo_version')")
    zones.refresh_alerts(db, now)
    return out


# ------------------------------------------------------------------ the seeder
class Ctx:
    def __init__(self, db, now, slot_cap):
        self.db, self.now, self.today, self.slot_cap = db, now, now.date(), slot_cap
        self.rng = random.Random(SEED)
        self.tokens, self.count = set(), {}
        self.slot_ids, self.used = {}, {}
        self.devotees, self.staff = [], []
        self.txn = 0

    def inc(self, k, n=1):
        self.count[k] = self.count.get(k, 0) + n

    def token(self):
        while True:
            t = "".join(self.rng.choice("abcdefghijklmnopqrstuvwxyz0123456789_-") for _ in range(32))
            if t not in self.tokens:
                self.tokens.add(t)
                return t

    def partition(self, total, weights=((1, 10), (2, 30), (3, 20), (4, 25), (5, 5), (6, 10))):
        sizes, left = [], total
        pool = [w[0] for w in weights for _ in range(w[1])]
        while left > 0:
            s = min(left, self.rng.choice(pool))
            sizes.append(s)
            left -= s
        return sizes


def _slots(ctx, first, last):
    """Make sure slot rows exist for the days we need, and remember their ids and how full they already are."""
    db = ctx.db
    d = first
    while d <= last:
        for start, end, _w in crowd.SLOT_TEMPLATES:
            db.execute("INSERT OR IGNORE INTO slots (slot_date, start_time, end_time, capacity) VALUES (?,?,?,?)", (d.isoformat(), start, end, ctx.slot_cap))
        d += timedelta(days=1)
    for r in db.execute("""SELECT s.id, s.slot_date, s.start_time, s.capacity, COALESCE(SUM(CASE WHEN b.status IN ('confirmed','pending_payment') THEN b.visitors END),0) AS used
                           FROM slots s LEFT JOIN bookings b ON b.slot_id=s.id WHERE s.slot_date BETWEEN ? AND ? GROUP BY s.id""",
                        (first.isoformat(), last.isoformat())).fetchall():
        ctx.slot_ids[(r["slot_date"], r["start_time"])] = (r["id"], r["capacity"])
        ctx.used[r["id"]] = r["used"]


def room(ctx, key):
    sid, cap = ctx.slot_ids[key]
    return cap - ctx.used[sid]


def make_user(ctx, name, email, role="devotee", pw_hash=None):
    cur = ctx.db.execute("INSERT INTO users (name, email, phone, password_hash, role, created_at, is_demo) VALUES (?,?,?,?,?,?,1)",
                         (name + DEMO_TAG, email, None, pw_hash, role, st(ctx.now - timedelta(days=ctx.rng.randint(20, 90)))))
    return cur.lastrowid


def make_booking(ctx, user_id, key, visitors, status, *, anna=False, confirmed_at=None, created_at=None, cancelled_at=None,
                 release=None, pay=None):
    """One booking + payment. Capacity is tracked so a slot can never be over-filled."""
    sid, _cap = ctx.slot_ids[key]
    if status in ("confirmed", "pending_payment"):
        assert ctx.used[sid] + visitors <= ctx.slot_ids[key][1], "demo seeder would overfill a slot"
        ctx.used[sid] += visitors
    created_at = created_at or confirmed_at
    cur = ctx.db.execute("""INSERT INTO bookings (user_id, slot_id, visitors, status, token, created_at, confirmed_at, cancelled_at,
                            annaprasadam, released_at, release_reason) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                         (user_id, sid, visitors, status, ctx.token(), st(created_at), st(confirmed_at) if confirmed_at else None,
                          st(cancelled_at) if cancelled_at else None, 1 if anna else 0, st(release) if release else None,
                          "no_show" if release else None))
    bid = cur.lastrowid
    pay = pay or {"confirmed": "success", "pending_payment": "pending", "expired": "expired", "cancelled": "refunded_demo"}[status]
    ctx.txn += 1
    ctx.db.execute("""INSERT INTO payments (booking_id, amount_inr, status, txn_ref, is_demo, created_at, paid_at) VALUES (?,?,?,?,1,?,?)""",
                   (bid, visitors * RATE, pay, f"DEMO-{ctx.txn:06d}" if pay in ("success", "refunded_demo") else None, st(created_at),
                    st(confirmed_at) if pay in ("success", "refunded_demo") and confirmed_at else None))
    ctx.inc("bookings")
    return bid


def lead_confirm(ctx, day, start, min_days=0, max_days=9):
    """Confirmation time a few days (and some hours) before the slot, never in the future."""
    slot_start = datetime.fromisoformat(f"{day} {start}")
    t = slot_start - timedelta(days=ctx.rng.randint(min_days, max_days), hours=ctx.rng.randint(1, 20), minutes=ctx.rng.randint(0, 59))
    return min(t, ctx.now - timedelta(minutes=ctx.rng.randint(5, 40)))


def write_visit(ctx, bid, visitors, anna, steps, scan_staff):
    """Record a verified visit exactly as the checkpoint scans would: check-in, zone events, scan log, presence.
    steps = [(zone_key, datetime), ...] starting with 'entrance'. 'exit' after 'annaprasadam' is the prasadam-collected scan."""
    db = ctx.db
    prev = None
    for zone, t in steps:
        if zone == "entrance":
            db.execute("INSERT INTO checkins (booking_id, staff_id, checked_in_at) VALUES (?,?,?)", (bid, scan_staff, st(t)))
            cp, msg, code = "entrance", "Entry recorded.", "CHECKED_IN"
        else:
            cp = zones.ANNA_OUT if (zone == "exit" and anna) else zone
            msg, code = zones.checkpoint_label(cp), "MOVED"
        note = "Annaprasadam exit: prasadam collected" if cp == zones.ANNA_OUT else None
        db.execute("INSERT INTO zone_events (booking_id, from_zone, to_zone, visitors, staff_id, created_at, note) VALUES (?,?,?,?,?,?,?)",
                   (bid, prev, zone, visitors, scan_staff, st(t), note))
        db.execute("INSERT INTO scan_log (booking_id, checkpoint, success, code, message, staff_id, created_at) VALUES (?,?,1,?,?,?,?)",
                   (bid, cp, code, msg, scan_staff, st(t)))
        if cp == zones.ANNA_OUT:
            db.execute("UPDATE bookings SET prasadam_collected_at=? WHERE id=?", (st(t), bid))
        prev = zone
        last_zone, last_t = zone, t
    db.execute("INSERT INTO zone_presence (booking_id, zone_key, visitors, since, visit_day) VALUES (?,?,?,?,?)",
               (bid, last_zone, visitors, st(last_t), last_t.strftime("%Y-%m-%d")))
    ctx.inc("visits")


def chain(ctx, start_t, anna, until, rng_skip=0.0):
    """Timeline of zone steps from check-in up to and including `until` ('entrance'...'departed')."""
    order = ["entrance", "queue", "darshan"] + (["annaprasadam", "exit"] if anna else (["exit"] if ctx.rng.random() < 0.5 else [])) + ["departed"]
    out, t = [], start_t
    for z in order:
        if z != "entrance":
            lo, hi = GAP[z]
            t = t + timedelta(minutes=ctx.rng.randint(lo, hi), seconds=ctx.rng.randint(0, 50))
        out.append((z, t))
        if z == until:
            break
    return out


def failed_scans(ctx, day_start, staff, n, bids):
    """A few rejected scans (duplicate, out of order, invalid code, not entered) so the scan statistics are realistic."""
    kinds = [("entrance", "DUPLICATE", "Duplicate scan: already checked in."), ("darshan", "WRONG_ORDER", "Out of order scan."),
             ("entrance", "INVALID", "That is not a DevaDarshan ticket code."), ("queue", "NOT_ENTERED", "This group has not been checked in at the Main Entrance yet."),
             ("annaprasadam", "NO_ANNAPRASADAM", "Annaprasadam was not selected for this booking.")]
    for _ in range(n):
        cp, code, msg = ctx.rng.choice(kinds)
        bid = None if code == "INVALID" else ctx.rng.choice(bids)
        t = day_start + timedelta(minutes=ctx.rng.randint(0, 600))
        ctx.db.execute("INSERT INTO scan_log (booking_id, checkpoint, success, code, message, staff_id, created_at) VALUES (?,?,0,?,?,?,?)",
                       (bid, cp, code, msg, staff, st(t)))
        ctx.inc("rejected_scans")


def seed(db, now, slot_cap, grace=15):
    """Create everything. Call inside a transaction; call reset() first if demo rows exist."""
    ctx = Ctx(db, now, slot_cap)
    rng, today = ctx.rng, ctx.today
    alert_before = db.execute("SELECT COALESCE(MAX(id),0) FROM zone_alerts").fetchone()[0]
    pw = generate_password_hash(PASSWORD)
    # ---- accounts
    for i in range(1, N_DEVOTEES + 1):
        name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        ctx.devotees.append(make_user(ctx, name, f"demo.devotee{i:02d}@demo.devadarshan.local", "devotee", pw))
    nobody = generate_password_hash(secrets.token_hex(16))          # staff demo accounts cannot log in
    ctx.staff = [make_user(ctx, "Staff Anand", "demo.staff1@demo.devadarshan.local", "staff", nobody),
                 make_user(ctx, "Staff Bhavana", "demo.staff2@demo.devadarshan.local", "staff", nobody)]
    ctx.inc("devotees", N_DEVOTEES)
    festivals = crowd.load_festivals()["festivals"]
    cap_day = slot_cap * len(crowd.SLOT_TEMPLATES)
    first, last = today - timedelta(days=HISTORY_DAYS), today + timedelta(days=13)
    _slots(ctx, first, last)
    genuine_days = {r[0] for r in db.execute("""SELECT DISTINCT substr(c.checked_in_at,1,10) FROM checkins c JOIN bookings b ON b.id=c.booking_id
                                                JOIN users u ON u.id=b.user_id WHERE u.is_demo=0""")}
    completed = []                                                  # (booking id, devotee, departed time) for feedback / notifications
    weights = [w for _s, _e, w in crowd.SLOT_TEMPLATES]
    keys = lambda d: [(d.isoformat(), s) for s, _e, _w in crowd.SLOT_TEMPLATES]

    def user_for(day_key, used_users):
        for _ in range(60):
            u = rng.choice(ctx.devotees)
            if (u, day_key) not in used_users:
                used_users.add((u, day_key))
                return u
        return rng.choice(ctx.devotees)

    used_users = set()

    def place(day, size, kind_weights=None):
        """Pick a slot on `day` with room for `size` (weighted by the usual slot popularity). None when the day is full."""
        ks = [k for k in keys(day) if room(ctx, k) >= size]
        if not ks:
            return None
        w = [weights[[s for s, _e, _x in crowd.SLOT_TEMPLATES].index(k[1])] for k in ks]
        return rng.choices(ks, w)[0]

    # ---- past days: bookings, visits, no-shows, cancellations (totals match the simulated attendance model)
    for i in range(HISTORY_DAYS, 0, -1):
        day = today - timedelta(days=i)
        if day.isoformat() in genuine_days:
            continue
        sd = ml_forecast.simulate_day(day, cap_day, festivals)
        entries, booked = sd["entries"], sd["booked_final"]
        arrive_sizes, noshow_sizes = ctx.partition(entries), ctx.partition(max(0, booked - entries))
        day_bids, staff_ids = [], ctx.staff
        for size, arrived in [(s, True) for s in arrive_sizes] + [(s, False) for s in noshow_sizes]:
            k = place(day, size)
            while k is None and size > 1:                           # split a group rather than overfill a slot
                size -= 1
                k = place(day, size)
            if k is None:
                continue
            anna = rng.random() < 0.55
            conf = lead_confirm(ctx, day, k[1])
            user = user_for(day.isoformat(), used_users)
            slot_start = datetime.fromisoformat(f"{k[0]} {k[1]}")
            if arrived:
                bid = make_booking(ctx, user, k, size, "confirmed", anna=anna, confirmed_at=conf, created_at=conf - timedelta(minutes=3))
                t0 = slot_start + timedelta(minutes=rng.randint(-10, 20), seconds=rng.randint(0, 59))
                steps = chain(ctx, t0, anna, "departed")
                write_visit(ctx, bid, size, anna, steps, rng.choice(staff_ids))
                day_bids.append(bid)
                completed.append((bid, user, steps[-1][1], day))
            elif rng.random() < 0.7:                                # released by the no-show rule after the grace period
                bid = make_booking(ctx, user, k, size, "cancelled", anna=anna, confirmed_at=conf, created_at=conf - timedelta(minutes=3),
                                   cancelled_at=slot_start + timedelta(minutes=grace), release=slot_start + timedelta(minutes=grace), pay="success")
                ctx.inc("no_shows")
            else:                                                   # never arrived, slot ended
                make_booking(ctx, user, k, size, "confirmed", anna=anna, confirmed_at=conf, created_at=conf - timedelta(minutes=3))
                ctx.inc("no_shows")
        for _ in range(max(1, booked // 22)):                       # cancelled (refunded) and expired-hold bookings
            k = [k for k in keys(day)][rng.randrange(len(crowd.SLOT_TEMPLATES))]
            conf = lead_confirm(ctx, day, k[1])
            user = rng.choice(ctx.devotees)
            if rng.random() < 0.6:
                make_booking(ctx, user, k, rng.randint(1, 5), "cancelled", confirmed_at=conf, created_at=conf - timedelta(minutes=3),
                             cancelled_at=conf + timedelta(hours=rng.randint(2, 30)))
                ctx.inc("cancelled")
            else:
                make_booking(ctx, user, k, rng.randint(1, 4), "expired", created_at=conf)
                ctx.inc("expired")
        if day_bids:
            failed_scans(ctx, datetime.combine(day, datetime.min.time()).replace(hour=6), rng.choice(ctx.staff), max(2, len(day_bids) // 25), day_bids)
        # the attendance record for this day equals what the demo scans above add up to (kept consistent, labelled simulated)
        db.execute("""INSERT INTO attendance_history (day, entries, exits, booked, source, created_at) VALUES (?,?,?,?, 'simulated', ?)
                      ON CONFLICT(day) DO UPDATE SET entries=excluded.entries, exits=excluded.exits, booked=excluded.booked""",
                   (day.isoformat(), entries, entries, booked, st(now)))

    # ---- today: a live scenario with several crowd levels (these are DEMO records, bannered wherever they are shown).
    # The Main Entrance is left just under full (130 of 150) on purpose: a full zone refuses entries, and the demo must never stop
    # you scanning a genuine ticket while you test. Overcrowding is shown by full slots, the waiting list and historic 'full' alerts.
    targets = [("entrance", 130), ("darshan", 160), ("queue", 20), ("annaprasadam", 30), ("departed", 30)]
    midnight = datetime.combine(today, datetime.min.time())
    today_keys = keys(today)
    live_bids = {}

    def take_today(size, need_anna):
        for k in today_keys:                                        # earliest slot with room: people arrive for the day's slots in order
            if room(ctx, k) >= size:
                return k
        return None

    for zone, people in targets:
        for size in ctx.partition(people):
            k = take_today(size, False)
            if k is None:
                break
            anna = True if zone == "annaprasadam" else (True if zone == "departed" and rng.random() < 0.6 else rng.random() < 0.5)
            user = user_for(today.isoformat(), used_users)
            conf = lead_confirm(ctx, today.isoformat(), k[1], 1, 6)
            bid = make_booking(ctx, user, k, size, "confirmed", anna=anna, confirmed_at=conf, created_at=conf - timedelta(minutes=3))
            since = now - timedelta(minutes=rng.randint(1, DWELL.get(zone, 120) if zone != "departed" else 120), seconds=rng.randint(0, 50))
            # walk backwards from "since" to get the earlier steps
            order = ["entrance", "queue", "darshan"] + (["annaprasadam", "exit"] if anna else []) + ["departed"]
            if zone != "departed" and zone not in order:
                zone = "darshan"
            idx = order.index(zone)
            times = {zone: since}
            t = since
            for j in range(idx, 0, -1):
                lo, hi = GAP[order[j]] if order[j] in GAP else (2, 8)
                t = t - timedelta(minutes=rng.randint(lo, hi), seconds=rng.randint(0, 50))
                times[order[j - 1]] = t
            steps, prev_t = [], midnight + timedelta(seconds=1)
            for z in order[:idx + 1]:
                tz = max(times[z], prev_t)                          # never before midnight, always in order
                steps.append((z, tz))
                prev_t = tz
            write_visit(ctx, bid, size, anna, steps, rng.choice(ctx.staff))
            live_bids[bid] = (user, size, zone, steps[-1][1])
            if zone == "departed":
                completed.append((bid, user, steps[-1][1], today))
    # later slots today: confirmed, not yet due (only slots that have not started, so the no-show rule leaves them alone)
    for k in today_keys:
        start = datetime.fromisoformat(f"{k[0]} {k[1]}")
        if start - timedelta(minutes=5) <= now:
            continue
        for size in ctx.partition(min(room(ctx, k), rng.randint(10, 30))):
            conf = lead_confirm(ctx, today.isoformat(), k[1], 1, 6)
            make_booking(ctx, user_for(today.isoformat(), used_users), k, size, "confirmed", anna=rng.random() < 0.5,
                         confirmed_at=conf, created_at=conf - timedelta(minutes=3))
    # today's no-shows (released places) and a cancellation, for slots whose grace period has passed
    for k in today_keys:
        start = datetime.fromisoformat(f"{k[0]} {k[1]}")
        if start + timedelta(minutes=grace + 1) <= now and rng.random() < 0.8:
            size = rng.randint(1, 4)
            conf = lead_confirm(ctx, today.isoformat(), k[1], 1, 6)
            make_booking(ctx, rng.choice(ctx.devotees), k, size, "cancelled", anna=rng.random() < 0.4, confirmed_at=conf, created_at=conf - timedelta(minutes=3),
                         cancelled_at=start + timedelta(minutes=grace), release=start + timedelta(minutes=grace), pay="success")
            ctx.inc("no_shows")

    # ---- future days: different crowd levels, cancelled, expired, pending holds, full slots and a waiting list
    fractions = [0.82, 0.30, 0.66, 0.45, 0.88, 0.58, 0.25, 0.74, 0.40, 0.62, 0.35, 0.70, 0.50]
    full_slots = {(today + timedelta(days=1)).isoformat(): "18:00", (today + timedelta(days=2)).isoformat(): "12:00"}
    full_bookings = {}
    for n, f in enumerate(fractions, start=1):
        day = today + timedelta(days=n)
        for k in keys(day):
            target = int(slot_cap * min(0.9, max(0.05, f * (0.7 + 0.15 * weights[[s for s, _e, _x in crowd.SLOT_TEMPLATES].index(k[1])]))))
            if full_slots.get(day.isoformat()) == k[1]:
                target = slot_cap
            used = ctx.used[ctx.slot_ids[k][0]]
            for size in ctx.partition(max(0, target - used)):
                if room(ctx, k) < size:
                    size = room(ctx, k)
                if size <= 0:
                    break
                created = now - timedelta(days=rng.randint(0, min(n + 3, 9)), hours=rng.randint(1, 20))
                user = user_for(k[0] + k[1], used_users)
                bid = make_booking(ctx, user, k, size, "confirmed", anna=rng.random() < 0.5, confirmed_at=created, created_at=created - timedelta(minutes=3))
                if full_slots.get(day.isoformat()) == k[1]:
                    full_bookings.setdefault(k, []).append((bid, user))
            if rng.random() < 0.35:
                created = now - timedelta(days=rng.randint(1, 5))
                make_booking(ctx, rng.choice(ctx.devotees), k, rng.randint(1, 4), "cancelled", confirmed_at=created, created_at=created - timedelta(minutes=3),
                             cancelled_at=created + timedelta(hours=rng.randint(1, 40)))
                ctx.inc("cancelled")
    # pending payments (held places), created a minute or two ago
    for n, k in enumerate(keys(today + timedelta(days=3))[:3]):
        size = rng.randint(1, 3)
        if room(ctx, k) >= size:
            make_booking(ctx, rng.choice(ctx.devotees), k, size, "pending_payment", created_at=now - timedelta(minutes=1 + n), anna=rng.random() < 0.5)
            ctx.inc("pending")
    # waiting list on the two full slots (people who tried to book and could not), plus finished entries
    for k, members in full_bookings.items():
        holders = {u for _b, u in members}
        pool = [u for u in ctx.devotees if u not in holders]
        slot_id = ctx.slot_ids[k][0]
        waiting = 4 if k[1] == "18:00" else 2
        for j in range(waiting):
            db.execute("INSERT INTO waitlist (user_id, slot_id, visitors, annaprasadam, status, created_at) VALUES (?,?,?,?,'waiting',?)",
                       (pool[j], slot_id, rng.randint(1, 4), rng.randint(0, 1), st(now - timedelta(hours=waiting - j, minutes=rng.randint(0, 40)))))
            ctx.inc("waitlist")
        if k[1] == "18:00":
            db.execute("INSERT INTO waitlist (user_id, slot_id, visitors, annaprasadam, status, created_at) VALUES (?,?,?,0,'expired',?)", (pool[5], slot_id, 2, st(now - timedelta(days=1))))
            db.execute("INSERT INTO waitlist (user_id, slot_id, visitors, annaprasadam, status, created_at) VALUES (?,?,?,0,'left',?)", (pool[6], slot_id, 3, st(now - timedelta(days=1, hours=3))))
            bid, user = members[0]
            db.execute("""INSERT INTO waitlist (user_id, slot_id, visitors, annaprasadam, status, created_at, offered_at, offer_expires_at, booking_id)
                          VALUES (?,?,?,0,'confirmed',?,?,?,?)""", (user, slot_id, db.execute("SELECT visitors FROM bookings WHERE id=?", (bid,)).fetchone()[0],
                                                                    st(now - timedelta(days=2)), st(now - timedelta(days=1, hours=20)), st(now - timedelta(days=1, hours=19)), bid))
            ctx.inc("waitlist", 3)

    # ---- feedback and notifications for finished visits
    for bid, user, left_at, day in completed:
        if rng.random() < 0.55 or day == today - timedelta(days=1):
            busy = db.execute("SELECT COALESCE(SUM(visitors),0) FROM checkins c JOIN bookings b ON b.id=c.booking_id JOIN slots s ON s.id=b.slot_id WHERE s.slot_date=?",
                              (day.isoformat(),)).fetchone()[0] / cap_day
            rating = rng.choices([1, 2, 3, 4, 5], [3, 7, 15, 35, 40])[0]
            if busy > 0.7 and rating > 2 and rng.random() < 0.35:
                rating -= 1
            queue = max(1, min(5, rating + rng.choice([-1, 0, 0, 1]) - (1 if busy > 0.7 else 0)))
            fac = max(1, min(5, rating + rng.choice([-1, 0, 0, 1])))
            text = None
            if rng.random() < 0.3:
                text = rng.choice(COMMENTS_GOOD if rating >= 4 else COMMENTS_MID if rating == 3 else COMMENTS_LOW)
            at = min(left_at + timedelta(minutes=rng.randint(5, 300)), now - timedelta(minutes=1))
            db.execute("INSERT INTO feedback (booking_id, user_id, rating, queue_rating, facilities_rating, comment, created_at) VALUES (?,?,?,?,?,?,?)",
                       (bid, user, rating, queue, fac, text, st(at)))
            ctx.inc("feedback")
    _notifications(ctx, completed, live_bids)
    _emergencies(ctx, live_bids, completed)
    # ---- historic zone alerts (so the alert history is populated)
    for i in (9, 6, 3, 1):
        day = today - timedelta(days=i)
        for zone, level, pct in (("entrance", "full", 100), ("queue", "approaching", 88), ("darshan", "approaching", 87)):
            if (i + len(zone)) % 2:
                continue
            t0 = datetime.combine(day, datetime.min.time()) + timedelta(hours=rng.randint(8, 17), minutes=rng.randint(0, 59))
            name = db.execute("SELECT name, capacity FROM zones WHERE zone_key=?", (zone,)).fetchone()
            n_people = int(name["capacity"] * pct / 100)
            msg = f"{name['name']} is at {pct}% ({n_people} of {name['capacity']}): " + ("at or over capacity." if level == "full" else "approaching capacity.")
            cur = db.execute("INSERT INTO zone_alerts (zone_key, level, message, created_at, resolved_at) VALUES (?,?,?,?,?)",
                             (zone, level, msg, st(t0), st(t0 + timedelta(minutes=rng.randint(8, 35)))))
            db.execute("INSERT INTO demo_rows (tbl, row_id) VALUES ('zone_alerts', ?)", (cur.lastrowid,))
    zones.refresh_alerts(db, now)                                    # real alert rules applied to the live demo occupancy
    for r in db.execute("SELECT id FROM zone_alerts WHERE id>?", (alert_before,)).fetchall():
        db.execute("INSERT OR IGNORE INTO demo_rows (tbl, row_id) VALUES ('zone_alerts', ?)", (r["id"],))
    ctx.count["zone_events"] = db.execute("SELECT COUNT(*) FROM zone_events e JOIN bookings b ON b.id=e.booking_id JOIN users u ON u.id=b.user_id WHERE u.is_demo=1").fetchone()[0]
    return ctx.count


def _notifications(ctx, completed, live):
    """Notification records for the last days: confirmations, reminders, queue updates, feedback prompts (in-app only)."""
    db, now, rng = ctx.db, ctx.now, ctx.rng
    since = (now.date() - timedelta(days=3)).isoformat()
    rows = db.execute("""SELECT b.id, b.user_id, b.visitors, b.status, b.confirmed_at, b.release_reason, b.released_at, s.slot_date, s.start_time, s.end_time
                         FROM bookings b JOIN users u ON u.id=b.user_id JOIN slots s ON s.id=b.slot_id
                         WHERE u.is_demo=1 AND s.slot_date>=? AND b.confirmed_at IS NOT NULL ORDER BY b.id""", (since,)).fetchall()
    tomorrow = (now.date() + timedelta(days=1)).isoformat()
    for b in rows:
        at = datetime.strptime(b["confirmed_at"], zones.STAMP)
        slot_txt = f"{b['slot_date']}, {b['start_time']} to {b['end_time']}"
        if b["release_reason"] == "no_show":
            n = notify.create(db, b["user_id"], "released", "Booking released", f"Your booking for {slot_txt} was released because no entry was recorded within the grace period.",
                              now, b["id"], "/book", f"released:{b['id']}", "warning", at=datetime.strptime(b["released_at"], zones.STAMP))
        else:
            n = notify.create(db, b["user_id"], "booking_confirmed", "Booking confirmed",
                              f"Your darshan for {b['visitors']} visitor{'s' if b['visitors'] != 1 else ''} is confirmed for {slot_txt}. Show the QR ticket at the entrance.",
                              now, b["id"], f"/ticket/{b['id']}", f"confirm:{b['id']}", "success", at=at)
        if n:
            ctx.inc("notifications")
            if at < now - timedelta(days=1):
                db.execute("UPDATE notifications SET read_at=? WHERE id=?", (st(at + timedelta(hours=2)), n))
        if b["slot_date"] == tomorrow and b["status"] == "confirmed":
            if notify.create(db, b["user_id"], "reminder", "Darshan tomorrow", f"Reminder: your darshan is tomorrow, {slot_txt}. Keep your QR ticket ready.",
                             now, b["id"], f"/ticket/{b['id']}", f"remind1d:{b['id']}", "info", at=now - timedelta(minutes=rng.randint(5, 90))):
                ctx.inc("notifications")
    for bid, (user, size, zone, since_t) in live.items():
        with_q = zone in ("entrance", "queue")
        if with_q:
            q = notify.queue_status(db, bid, now)
            if q and notify.create(db, user, "queue", f"Queue update: you are number {q['position']}",
                                   f"{q['groups_ahead']} groups ahead of you ({q['people_ahead']} people) at the {q['zone_name']}. Estimated wait about {q['wait_minutes']} minutes (an estimate, not a promise).",
                                   now, bid, f"/ticket/{bid}", f"queue:{bid}:{q['zone']}:{q['position']}", "info", at=now - timedelta(minutes=1)):
                ctx.inc("notifications")
    for bid, user, left_at, day in completed:
        if (now.date() - day).days <= 3:
            fb = db.execute("SELECT 1 FROM feedback WHERE booking_id=?", (bid,)).fetchone()
            if not fb and notify.create(db, user, "feedback", "How was your darshan?", "Thank you for visiting. Please rate your visit and tell us how we can improve.",
                                        now, bid, f"/feedback/{bid}", f"feedback:{bid}", "info", at=min(left_at + timedelta(minutes=2), now)):
                ctx.inc("notifications")
    # a schedule-change alert that went out earlier today (record only)
    today_users = db.execute("""SELECT DISTINCT b.user_id, b.id FROM bookings b JOIN users u ON u.id=b.user_id JOIN slots s ON s.id=b.slot_id
                                WHERE u.is_demo=1 AND b.status='confirmed' AND s.slot_date=? LIMIT 6""", (now.date().isoformat(),)).fetchall()
    for r in today_users:
        if notify.create(db, r["user_id"], "schedule_change", "Evening abhisheka timing changed", "DEMO notice: the evening abhisheka starts 15 minutes later today.",
                         now, r["id"], f"/ticket/{r['id']}", f"demo-announce:{r['id']}", "warning", at=now - timedelta(hours=1)):
            ctx.inc("notifications")


def _emergencies(ctx, live, completed):
    """Emergency requests: open ones tied to groups that are inside right now, and a resolved history."""
    db, now, rng = ctx.db, ctx.now, ctx.rng

    def add(user, bid, zone, kind, status, created, note, assignee=None, resolved=None, outcome=None):
        cur = db.execute("""INSERT INTO emergency_requests (user_id, booking_id, kind, zone_key, location_note, note, status, assigned_to, created_at, updated_at,
                            assigned_at, resolved_at, resolution_note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (user, bid, kind, zone, None, note, status, assignee, st(created), st(resolved or (created + timedelta(minutes=2) if assignee else created)),
                          st(created + timedelta(minutes=2)) if assignee else None, st(resolved) if resolved else None, outcome))
        rid = cur.lastrowid
        db.execute("INSERT INTO emergency_events (request_id, status, by_user, note, created_at) VALUES (?,?,?,?,?)", (rid, "PENDING", user, "Request raised by the devotee.", st(created)))
        if assignee:
            db.execute("INSERT INTO emergency_events (request_id, status, by_user, note, created_at) VALUES (?,?,?,?,?)", (rid, "ASSIGNED", assignee, "Assigned to staff.", st(created + timedelta(minutes=2))))
        if resolved:
            db.execute("INSERT INTO emergency_events (request_id, status, by_user, note, created_at) VALUES (?,?,?,?,?)", (rid, "RESOLVED", assignee, "Marked resolved." + (f" {outcome}" if outcome else ""), st(resolved)))
        ctx.inc("emergencies")
        title = {"PENDING": "We received your request", "ASSIGNED": "Help is on the way", "RESOLVED": "Your request is resolved"}[status]
        if notify.create(db, user, "emergency", title, f"DEMO: your {kind.replace('_', ' ')} request #{rid} is {status}.", now, bid, "/emergency", f"emg:{rid}:{status}", "info", at=created):
            ctx.inc("notifications")
        return rid

    inside = [(b, v) for b, v in live.items() if v[2] in ("entrance", "queue", "darshan", "annaprasadam")]
    by_zone = lambda z: [(b, v) for b, v in inside if v[2] == z]
    s1, s2 = ctx.staff
    pick = lambda z, n=0: by_zone(z)[n] if len(by_zone(z)) > n else inside[n]
    b, v = pick("darshan")
    add(v[0], b, v[2], "medical", "PENDING", now - timedelta(minutes=3), "Elderly devotee feeling dizzy in the darshan hall (DEMO).")
    b, v = pick("queue")
    add(v[0], b, v[2], "general", "PENDING", now - timedelta(minutes=7), "Looking for the wheelchair ramp (DEMO).")
    b, v = pick("entrance")
    add(v[0], b, v[2], "elderly", "ASSIGNED", now - timedelta(minutes=12), "Needs a seat while waiting (DEMO).", assignee=s1)
    b, v = pick("annaprasadam")
    add(v[0], b, v[2], "lost_child", "RESOLVED", now - timedelta(minutes=55), "Child (6, red shirt) separated from family (DEMO).", assignee=s2,
        resolved=now - timedelta(minutes=41), outcome="Child reunited with family at the help desk.")
    kinds = ["medical", "elderly", "lost_child", "general", "general", "elderly", "medical", "general"]
    outcomes = ["First aid given, family advised to rest.", "Wheelchair provided.", "Child reunited with family.", "Directions given.",
                "Information given at the help desk.", "Seat arranged near the queue.", "Water and first aid given.", "Cloakroom location shown."]
    past = [c for c in completed if c[3] < now.date()]
    for n, kind in enumerate(kinds):
        bid, user, left_at, day = past[(n * 37) % len(past)] if past else (None, rng.choice(ctx.devotees), now - timedelta(days=n + 1), now.date() - timedelta(days=n + 1))
        created = left_at - timedelta(minutes=rng.randint(10, 40))
        add(user, bid, rng.choice(["entrance", "queue", "darshan", "annaprasadam"]), kind, "RESOLVED", created, "DEMO history record.",
            assignee=rng.choice(ctx.staff), resolved=created + timedelta(minutes=rng.randint(6, 25)), outcome=outcomes[n])


# ------------------------------------------------------------------ public entry points
def load(db, now, slot_cap, first_time=False):
    """Remove old demo rows, then create the whole data set. Returns the counts. Not for use inside a transaction."""
    festivals_cap = slot_cap * len(crowd.SLOT_TEMPLATES)
    with transaction(db):
        had_sim = db.execute("SELECT COUNT(*) FROM attendance_history").fetchone()[0] > 0 and get(db, "demo_sim_loaded") != "1"
        reset(db, now)
    ml_forecast.load_simulated_history(db, now.date(), now, festivals_cap)        # existing SIMULATED loader (own transaction)
    try:
        with transaction(db):
            counts = seed(db, now, slot_cap)
            put(db, "demo_sim_loaded", "0" if had_sim else "1")
            put(db, "demo_seeded_at", st(now))
            put(db, "demo_anchor", now.date().isoformat())
            put(db, "demo_version", "1")
            db.execute("DELETE FROM app_settings WHERE key='demo_disabled'")
    except BaseException:
        ml_forecast.remove_simulated(db) if not had_sim else None
        raise
    return counts


def remove(db, now):
    """Admin reset: remove demo rows and stay removed (no automatic reseed at start-up)."""
    with transaction(db):
        out = reset(db, now)
        put(db, "demo_disabled", "1")
    return out


def ensure(db, now, slot_cap, enabled):
    """Start-up hook. First run on an empty database: load. Later runs: refresh the relative dates once per day.
    Never runs when disabled, after an admin reset, or (first run) when genuine users or bookings already exist."""
    if not enabled:
        return None
    if get(db, "demo_disabled") == "1":
        return None
    if is_loaded(db):
        if get(db, "demo_anchor") != now.date().isoformat():
            return load(db, now, slot_cap)
        return None
    if get(db, "demo_seeded_at") is None and not has_genuine_activity(db):
        return load(db, now, slot_cap, first_time=True)
    return None


def verify(db, now):
    """Consistency checks over the demo rows. Returns a list of problems (empty = consistent)."""
    bad = []
    q = lambda sql, *a: db.execute(sql, a).fetchall()
    D = "u.is_demo=1"
    for r in q(f"""SELECT s.id FROM slots s JOIN bookings b ON b.slot_id=s.id WHERE b.status IN ('confirmed','pending_payment')
                   GROUP BY s.id HAVING SUM(b.visitors) > s.capacity"""):
        bad.append(f"slot {r['id']} over capacity")
    for r in q(f"""SELECT b.id FROM checkins c JOIN bookings b ON b.id=c.booking_id JOIN users u ON u.id=b.user_id
                   WHERE {D} AND (b.status!='confirmed' OR NOT EXISTS (SELECT 1 FROM payments p WHERE p.booking_id=b.id AND p.status='success'))"""):
        bad.append(f"check-in on unpaid/unconfirmed booking {r['id']}")
    for r in q(f"""SELECT b.id FROM bookings b JOIN users u ON u.id=b.user_id WHERE {D} AND b.status='confirmed'
                   AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.booking_id=b.id AND p.status='success')"""):
        bad.append(f"confirmed booking {r['id']} without successful payment")
    for r in q(f"""SELECT z.booking_id FROM zone_presence z JOIN bookings b ON b.id=z.booking_id JOIN users u ON u.id=b.user_id
                   WHERE {D} AND NOT EXISTS (SELECT 1 FROM checkins c WHERE c.booking_id=b.id)"""):
        bad.append(f"zone presence without check-in for {r['booking_id']}")
    for r in q(f"""SELECT z.booking_id, z.zone_key FROM zone_presence z JOIN bookings b ON b.id=z.booking_id JOIN users u ON u.id=b.user_id WHERE {D}
                   AND z.zone_key != (SELECT to_zone FROM zone_events e WHERE e.booking_id=z.booking_id ORDER BY e.id DESC LIMIT 1)"""):
        bad.append(f"presence of {r['booking_id']} does not match its last event")
    for r in q(f"""SELECT b.id FROM bookings b JOIN users u ON u.id=b.user_id WHERE {D} AND b.annaprasadam=0
                   AND (b.prasadam_collected_at IS NOT NULL OR EXISTS (SELECT 1 FROM zone_events e WHERE e.booking_id=b.id AND e.to_zone='annaprasadam'))"""):
        bad.append(f"Annaprasadam activity on booking {r['id']} that did not select it")
    for r in q(f"""SELECT b.id FROM bookings b JOIN users u ON u.id=b.user_id WHERE {D} AND b.annaprasadam=1 AND b.prasadam_collected_at IS NOT NULL
                   AND NOT EXISTS (SELECT 1 FROM zone_events e WHERE e.booking_id=b.id AND e.to_zone='annaprasadam')"""):
        bad.append(f"prasadam collected without entering the area: {r['id']}")
    for r in q(f"""SELECT b.id FROM bookings b JOIN users u ON u.id=b.user_id JOIN zone_events e ON e.booking_id=b.id AND e.to_zone='departed'
                   WHERE {D} AND b.annaprasadam=1 AND b.prasadam_collected_at IS NULL"""):
        bad.append(f"left without collecting prasadam: {r['id']}")
    for r in q(f"""SELECT e.booking_id FROM zone_events e JOIN bookings b ON b.id=e.booking_id JOIN users u ON u.id=b.user_id JOIN checkins c ON c.booking_id=b.id
                   WHERE {D} AND e.created_at < c.checked_in_at"""):
        bad.append(f"event before check-in for {r['booking_id']}")
    for r in q(f"""SELECT b.id FROM bookings b JOIN users u ON u.id=b.user_id WHERE {D} AND b.release_reason='no_show'
                   AND (b.status!='cancelled' OR EXISTS (SELECT 1 FROM checkins c WHERE c.booking_id=b.id))"""):
        bad.append(f"no-show {r['id']} inconsistent")
    for r in q(f"""SELECT f.booking_id FROM feedback f JOIN users u ON u.id=f.user_id WHERE {D}
                   AND NOT EXISTS (SELECT 1 FROM zone_events e WHERE e.booking_id=f.booking_id AND e.to_zone='departed')"""):
        bad.append(f"feedback before leaving: {r['booking_id']}")
    for z in zones.zone_rows(db, now):
        if z["occupancy"] > z["capacity"]:
            bad.append(f"zone {z['key']} over capacity")
    return bad
