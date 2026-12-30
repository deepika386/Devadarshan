"""DevaDarshan: temple crowd management mini-project for Sri Banashankari Amma Temple.

Run locally:  python app.py        (or: flask --app app run --debug)
"""
import json
import os
import re
import secrets
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlparse

from flask import (Flask, abort, current_app, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import crowd
import demo
import extras
import insight
import ml_forecast
import noshow
import panchang
import prasadam
import seva
import zones
from db import close_db, connect, get_db, init_db, transaction
from qr import qr_svg

BASE = os.path.dirname(os.path.abspath(__file__))
IST = timezone(timedelta(hours=5, minutes=30))

DEMO_AMOUNT_PER_VISITOR = 50   # INR, DEMONSTRATION amount only, not a temple fee
SLOT_CAPACITY = 60             # visitors per slot, demo capacity for this prototype
HOLD_MINUTES = 10              # an unpaid booking holds its places this long
WINDOW_DAYS = 14               # bookings open for today + 13 days
MAX_VISITORS = 6
QR_PREFIX = "DEVADARSHAN:"

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
PHONE_RE = re.compile(r"^[6-9]\d{9}$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def now_ist() -> datetime:
    """Current time in India (naive datetime). Tests can override via config['NOW_FUNC']."""
    return datetime.now(IST).replace(tzinfo=None)


def load_dotenv(path):
    """Tiny .env reader (KEY=VALUE per line). Real environment variables always win."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def create_app(test_config=None):
    if not test_config:
        load_dotenv(os.path.join(BASE, ".env"))
    app = Flask(__name__, instance_relative_config=True)
    os.makedirs(app.instance_path, exist_ok=True)

    app.config.update(
        DATABASE=os.environ.get("DATABASE_PATH", os.path.join(app.instance_path, "devadarshan.db")),
        SECRET_KEY=os.environ.get("SECRET_KEY") or _local_secret(app.instance_path),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER")),   # HTTPS on Render
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        NOW_FUNC=now_ist,
        PANCHANG=panchang.settings_from_env(os.environ),
    )
    if test_config:
        app.config.update(test_config)
    if not test_config and not panchang.is_configured(app.config["PANCHANG"]):
        print("NOTE: Panchang API credentials are not set (ASTROLOGY_API_USER_ID / ASTROLOGY_API_KEY). "
              "Panchang pages use the built-in local calculation instead.")

    # Staff accounts. Defaults are for local demos only. Set env vars for any real deployment.
    admin_pw = os.environ.get("ADMIN_PASSWORD")
    staff_pw = os.environ.get("STAFF_PASSWORD")
    if os.environ.get("RENDER") and not (admin_pw and staff_pw and os.environ.get("SECRET_KEY")):
        raise RuntimeError("Set SECRET_KEY, ADMIN_PASSWORD and STAFF_PASSWORD in the Render environment "
                           "before deploying. The demo defaults must never be used online.")
    if not test_config and (not admin_pw or not staff_pw):
        print("WARNING: ADMIN_PASSWORD / STAFF_PASSWORD not set. Using demo defaults. "
              "Do not deploy like this.")
    admin = (os.environ.get("ADMIN_EMAIL", "admin@devadarshan.local"),
             admin_pw or "Admin@12345", "Temple Administrator")
    staff = (os.environ.get("STAFF_EMAIL", "staff@devadarshan.local"),
             staff_pw or "Staff@12345", "Entrance Staff")
    init_db(app.config["DATABASE"], app.config["NOW_FUNC"](), admin, staff)
    _zc = connect(app.config["DATABASE"])          # zone rows + entry-control row (idempotent)
    try:
        zones.seed(_zc)
        prasadam.seed(_zc, SLOT_CAPACITY)      # Annaprasadam capacity / timing rows (idempotent)
    finally:
        _zc.close()
    demo_on = app.config.get("DEMO_SEED")            # demonstration data: on by default for a normal start, never in tests or on Render unless asked
    if demo_on is None:
        flag = os.environ.get("DEVADARSHAN_DEMO_DATA")
        demo_on = not test_config and (flag == "1" or (flag != "0" and not os.environ.get("RENDER")))
    if demo_on:
        _dc = connect(app.config["DATABASE"])
        try:
            demo.ensure(_dc, app.config["NOW_FUNC"](), SLOT_CAPACITY, True)
        finally:
            _dc.close()

    app.teardown_appcontext(close_db)
    register_hooks(app)
    register_routes(app)
    return app


def _local_secret(instance_path):
    """Dev convenience: keep a random secret key in instance/ so logins survive restarts."""
    p = os.path.join(instance_path, "secret.key")
    if os.path.exists(p):
        with open(p) as f:
            return f.read().strip()
    key = secrets.token_hex(32)
    with open(p, "w") as f:
        f.write(key)
    return key


# ------------------------------------------------------------------ helpers
def ensure_window(db, today: date, days=WINDOW_DAYS):
    """Create slot rows for the booking window (idempotent) and release stale unpaid holds."""
    rows = []
    for i in range(days):
        d = (today + timedelta(days=i)).isoformat()
        for start, end, _w in crowd.SLOT_TEMPLATES:
            rows.append((d, start, end, SLOT_CAPACITY))
    db.executemany("INSERT OR IGNORE INTO slots (slot_date, start_time, end_time, capacity) VALUES (?,?,?,?)", rows)
    with transaction(db):
        expire_holds_inline(db)
        noshow.release_overdue(db, g.now)                    # no-shows past the grace period (never anyone checked in)
        noshow.promote(db, g.now, DEMO_AMOUNT_PER_VISITOR)   # offer freed places to the waiting list
    try:                                                      # record today's ML forecast (at most hourly); never breaks a page
        ml_forecast.ensure_logged(db, today, g.now, daily_capacity())
    except Exception:                                         # pragma: no cover
        current_app.logger.exception("Footfall forecast logging failed")


def daily_capacity():
    return len(crowd.SLOT_TEMPLATES) * SLOT_CAPACITY


def sweep(db):
    """Release overdue no-shows and serve the waiting list right now (used before a scan so it is never out of date)."""
    with transaction(db):
        noshow.release_overdue(db, g.now)
        noshow.promote(db, g.now, DEMO_AMOUNT_PER_VISITOR)


def expire_holds_inline(db):
    """Release unpaid bookings older than HOLD_MINUTES. Call inside a transaction."""
    cutoff = (g.now - timedelta(minutes=HOLD_MINUTES)).strftime("%Y-%m-%d %H:%M:%S")
    for r in db.execute("""SELECT id FROM bookings WHERE status='pending_payment' AND created_at < ?
                            AND id NOT IN (SELECT booking_id FROM waitlist WHERE status='offered' AND offer_expires_at >= ?)""",
                        (cutoff, g.now.strftime("%Y-%m-%d %H:%M:%S"))).fetchall():   # waiting-list offers expire on their own clock
        db.execute("UPDATE bookings SET status='expired' WHERE id=?", (r["id"],))
        db.execute("UPDATE payments SET status='expired' WHERE booking_id=? AND status='pending'", (r["id"],))


def load_rows(db, start: date, days: int, at: datetime):
    """Slots (with usage and crowd estimate) grouped by date for [start, start+days)."""
    end = start + timedelta(days=days - 1)
    cur = db.execute("""
        SELECT s.id, s.slot_date, s.start_time, s.end_time, s.capacity,
          COALESCE(SUM(CASE WHEN b.status='confirmed' THEN b.visitors END),0) AS confirmed,
          COALESCE(SUM(CASE WHEN b.status='pending_payment' THEN b.visitors END),0) AS held,
          COALESCE(SUM(CASE WHEN b.status='confirmed' AND c.id IS NOT NULL THEN b.visitors END),0) AS checked_in
        FROM slots s
        LEFT JOIN bookings b ON b.slot_id = s.id
        LEFT JOIN checkins c ON c.booking_id = b.id
        WHERE s.slot_date BETWEEN ? AND ?
        GROUP BY s.id ORDER BY s.slot_date, s.start_time
    """, (start.isoformat(), end.isoformat()))
    festivals = crowd.load_festivals()["festivals"]
    out = {}
    for r in cur:
        d = date.fromisoformat(r["slot_date"])
        s_dt = datetime.fromisoformat(f"{r['slot_date']} {r['start_time']}")
        e_dt = datetime.fromisoformat(f"{r['slot_date']} {r['end_time']}")
        fest = crowd.festival_on(d, festivals)
        row = dict(r)
        row.update(
            date=d,
            remaining=max(0, r["capacity"] - r["confirmed"] - r["held"]),
            started=s_dt <= at, ended=e_dt <= at,
            festival=fest,
            estimate=crowd.estimate(d, crowd.slot_weight(r["start_time"]), r["confirmed"],
                                    r["checked_in"], r["capacity"], fest),
        )
        out.setdefault(d, []).append(row)
    return out


def day_strip(rows_by_date, ml=None):
    """Day chips. When an ML forecast covers the date its category is used, otherwise the original rule-based summary."""
    ml = ml or {}
    return [{"date": d, "category": ml[d]["category"] if d in ml else crowd.day_summary([r["estimate"] for r in rows]),
             "festival": crowd.festival_on(d)} for d, rows in sorted(rows_by_date.items())]


def ml_model_info(db, today):
    return ml_forecast.model_info(ml_forecast.train(db, today, daily_capacity()))


def ml_days(db, today):
    """{date: ML forecast} for the next 14 days, or {} if the model fails (pages then fall back to the rule-based summary)."""
    try:
        return ml_forecast.by_date(ml_forecast.forecast(db, today, daily_capacity()))
    except Exception:                                         # pragma: no cover
        current_app.logger.exception("ML forecast failed; using rule-based day summary")
        return {}


def parse_date_arg(value, today: date):
    try:
        d = date.fromisoformat(value) if value else today
    except ValueError:
        d = today
    if d < today or d > today + timedelta(days=WINDOW_DAYS - 1):
        d = today
    return d


def parse_token(raw):
    raw = (raw or "").strip()
    if raw.upper().startswith(QR_PREFIX):
        raw = raw[len(QR_PREFIX):].strip()
    return raw if TOKEN_RE.match(raw) else None


def ticket_lookup(db, token):
    return db.execute("""
        SELECT b.id, b.token, b.visitors, b.status, b.created_at, b.confirmed_at, b.annaprasadam, b.prasadam_collected_at,
               b.release_reason, u.name, u.email, s.slot_date, s.start_time, s.end_time,
               p.status AS pay_status, p.txn_ref, p.amount_inr,
               c.checked_in_at, st.name AS staff_name
        FROM bookings b
        JOIN users u ON u.id = b.user_id
        JOIN slots s ON s.id = b.slot_id
        LEFT JOIN payments p ON p.booking_id = b.id
        LEFT JOIN checkins c ON c.booking_id = b.id
        LEFT JOIN users st ON st.id = c.staff_id
        WHERE b.token = ?""", (token,)).fetchone()


def ticket_status(row, today: date):
    """Decide what the entrance staff should see. Returns (code, message)."""
    if row is None:
        return "INVALID", "No booking matches this code. Do not admit on this ticket."
    if row["status"] == "cancelled":
        if row["release_reason"] == "no_show":
            return "RELEASED", "This booking was released because the group did not arrive within the grace period. Do not admit on this ticket."
        return "CANCELLED", "This booking was cancelled by the devotee."
    if row["checked_in_at"]:
        return "ALREADY_USED", f"Already checked in at {fmt_dt(row['checked_in_at'])}."
    if row["status"] != "confirmed" or row["pay_status"] != "success":
        return "UNPAID", "Demo payment was not completed, so this ticket is not confirmed."
    if row["slot_date"] != today.isoformat():
        return "WRONG_DATE", f"Ticket is valid but for {fmt_date(row['slot_date'])}, not today."
    return "VALID", "Confirmed and paid (demo). Not used yet."


def booking_summary(row):
    return {
        "id": row["id"], "name": row["name"], "visitors": row["visitors"],
        "date": fmt_date(row["slot_date"]),
        "slot": f"{fmt_time(row['start_time'])} to {fmt_time(row['end_time'])}",
        "payment": row["pay_status"], "txn_ref": row["txn_ref"],
        "checked_in_at": fmt_dt(row["checked_in_at"]) if row["checked_in_at"] else None,
        "annaprasadam": bool(row["annaprasadam"]),
        "prasadam_collected_at": fmt_dt(row["prasadam_collected_at"]) if row["prasadam_collected_at"] else None,
    }


# ---- template filters
def fmt_date(v):
    d = date.fromisoformat(v) if isinstance(v, str) else v
    return d.strftime("%a, %d %b %Y")


def fmt_short_date(v):
    d = date.fromisoformat(v) if isinstance(v, str) else v
    return d.strftime("%d %b")


def fmt_time(v):
    h, m = map(int, v.split(":"))
    return f"{(h % 12) or 12}:{m:02d} {'am' if h < 12 else 'pm'}"


def fmt_dt(v):
    if not v:
        return ""
    d = datetime.fromisoformat(v)
    return f"{d.day} {d:%b %Y}, {(d.hour % 12) or 12}:{d.minute:02d} {'am' if d.hour < 12 else 'pm'}"


# ------------------------------------------------------------------ hooks
_failed_logins = {}  # (ip, email) -> [timestamps]; simple in-memory throttle
_fetch_log = {}      # ip -> [timestamps] of live Panchang API lookups (cache hits are free)


def register_hooks(app):
    app.jinja_env.filters.update(fmt_date=fmt_date, fmt_short_date=fmt_short_date,
                                 fmt_time=fmt_time, fmt_dt=fmt_dt)

    @app.before_request
    def load_context():
        g.now = app.config["NOW_FUNC"]()
        g.today = g.now.date()
        g.user = None
        uid = session.get("user_id")
        if uid:
            g.user = get_db().execute("SELECT id, name, email, role FROM users WHERE id=?", (uid,)).fetchone()
            if g.user is None:
                session.clear()
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)

    @app.before_request
    def csrf_protect():
        if request.method == "POST":
            sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
            if not secrets.compare_digest(sent, session.get("csrf", "")):
                abort(400, "Your form expired. Please go back, refresh the page and try again.")

    @app.context_processor
    def inject():
        hero = os.path.exists(os.path.join(app.static_folder, "img", "temple-hero.jpg"))
        return {"user": g.user, "csrf_token": session.get("csrf", ""), "hero_photo": hero,
                "demo_rate": DEMO_AMOUNT_PER_VISITOR, "max_visitors": MAX_VISITORS,
                "hold_minutes": HOLD_MINUTES, "now": g.now, "today": g.today}

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "SAMEORIGIN"
        resp.headers["Referrer-Policy"] = "same-origin"
        resp.headers["Permissions-Policy"] = "camera=(self), geolocation=(), microphone=()"
        if request.endpoint in ("seva_pay", "seva_receipt", "ticket", "pay", "dashboard", "admin_dashboard", "verify_page"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    def http_error(e):
        if request.path.startswith(("/api/", "/admin/verify/", "/admin/zones/")) and request.method != "GET":
            return jsonify(ok=False, message=e.description), e.code
        return render_template("error.html", code=e.code, message=e.description), e.code


def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if g.user is None:
            flash("Please log in to continue.", "info")
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        return view(*a, **kw)
    return wrapped


def roles_required(*roles):
    def deco(view):
        @wraps(view)
        def wrapped(*a, **kw):
            if g.user is None:
                if request.method == "POST":
                    return jsonify(ok=False, message="Please log in again."), 401
                flash("Please log in with a staff account.", "info")
                return redirect(url_for("login", next=request.path))
            if g.user["role"] not in roles:
                abort(403, "This page is only for temple staff.")
            return view(*a, **kw)
        return wrapped
    return deco


def safe_next(target):
    if target and target.startswith("/") and not target.startswith("//") and not urlparse(target).netloc:
        return target
    return None


# ------------------------------------------------------------------ routes
def register_routes(app):
    with open(os.path.join(BASE, "data", "temple.json"), encoding="utf-8") as f:
        temple = json.load(f)

    # ---------- public pages
    @app.route("/")
    def home():
        db = get_db()
        ensure_window(db, g.today)
        rows = load_rows(db, g.today, 1, g.now).get(g.today, [])
        sel = parse_date_arg(request.args.get("date"), g.today)
        return render_template("home.html", temple=temple, today_rows=rows, outlook=crowd_outlook(db, sel),
                               seva_groups=seva.grouped(), abhisheka_hours=seva.CATALOGUE["abhisheka_hours"],
                               festivals=crowd.upcoming_festivals(g.today, 4),
                               festival_today=crowd.festival_on(g.today))

    def crowd_outlook(db, d):
        """Day summary for the homepage, from the existing slot estimates and bookings. An estimate, not attendance."""
        rows = load_rows(db, d, 1, g.now).get(d, [])
        ml = ml_days(db, g.today)                          # same day level as the date chips on the forecast page
        level = ml[d]["category"] if d in ml else crowd.day_summary([r["estimate"] for r in rows])
        busy = lambda r: (r["estimate"]["score"], r["confirmed"] + r["held"])
        top = max((busy(r) for r in rows), default=None)
        peak = [r for r in rows if busy(r) == top]
        quiet = next(iter(crowd.recommend(rows, g.now)), None)
        if quiet and busy(quiet) == top:                   # never recommend a slot that is as busy as the peak
            quiet = None
        return {"date": d, "level": level, "rows": rows, "peak": peak, "quiet": quiet,
                "last_day": g.today + timedelta(days=WINDOW_DAYS - 1), "demo": demo.is_loaded(db)}

    @app.route("/healthz")
    def healthz():
        get_db().execute("SELECT 1")
        return "ok"

    @app.route("/forecast")
    def forecast():
        db = get_db()
        ensure_window(db, g.today)
        by_date = load_rows(db, g.today, WINDOW_DAYS, g.now)
        sel = parse_date_arg(request.args.get("date"), g.today)
        rows = by_date.get(sel, [])
        ml = ml_days(db, g.today)
        return render_template("forecast.html", strip=day_strip(by_date, ml), sel=sel, rows=rows, ml=ml,
                               ml_model=ml_model_info(db, g.today) if ml else None,
                               picks=crowd.recommend(rows, g.now), festival=crowd.festival_on(sel),
                               festivals=crowd.upcoming_festivals(g.today, 6))

    @app.route("/api/forecast")
    def api_forecast():
        db = get_db()
        ensure_window(db, g.today)
        sel = parse_date_arg(request.args.get("date"), g.today)
        rows = load_rows(db, sel, 1, g.now).get(sel, [])
        return jsonify(
            date=sel.isoformat(), is_estimate=True,
            disclaimer="System estimate from weekday, time slot, festival dates and DevaDarshan bookings/check-ins. "
                       "Not official or live temple attendance.",
            slots=[{"start": r["start_time"], "end": r["end_time"], "category": r["estimate"]["category"],
                    "score": r["estimate"]["score"], "remaining": r["remaining"], "capacity": r["capacity"]}
                   for r in rows])

    # ---------- accounts
    @app.route("/register", methods=["GET", "POST"])
    def register():
        if g.user:
            return redirect(url_for("dashboard"))
        form = {"name": "", "email": "", "phone": ""}
        if request.method == "POST":
            form = {k: request.form.get(k, "").strip() for k in ("name", "email", "phone")}
            pw, pw2 = request.form.get("password", ""), request.form.get("confirm", "")
            email = form["email"].lower()
            errors = []
            if not 2 <= len(form["name"]) <= 80:
                errors.append("Enter your name (2 to 80 characters).")
            if not EMAIL_RE.match(email) or len(email) > 120:
                errors.append("Enter a valid email address.")
            if form["phone"] and not PHONE_RE.match(form["phone"]):
                errors.append("Phone should be a 10-digit Indian mobile number, or leave it empty.")
            if len(pw) < 8 or not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
                errors.append("Password needs at least 8 characters, with a letter and a number.")
            if pw != pw2:
                errors.append("The two passwords do not match.")
            db = get_db()
            if not errors and db.execute("SELECT 1 FROM users WHERE email=?", (email,)).fetchone():
                errors.append("An account with this email already exists. Try logging in.")
            if errors:
                for e in errors:
                    flash(e, "error")
                return render_template("register.html", form=form), 400
            cur = db.execute(
                "INSERT INTO users (name, email, phone, password_hash, role, created_at) VALUES (?,?,?,?, 'devotee', ?)",
                (form["name"], email, form["phone"] or None, generate_password_hash(pw),
                 g.now.strftime("%Y-%m-%d %H:%M:%S")))
            session.clear()
            session["user_id"] = cur.lastrowid
            session["csrf"] = secrets.token_hex(16)
            flash("Welcome to DevaDarshan. Your account is ready.", "success")
            return redirect(url_for("book"))
        return render_template("register.html", form=form)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.user:
            return redirect(url_for("dashboard"))
        nxt = safe_next(request.args.get("next") or request.form.get("next"))
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            pw = request.form.get("password", "")
            key = (request.remote_addr, email)
            recent = [t for t in _failed_logins.get(key, []) if time.time() - t < 300]
            if len(recent) >= 5:
                flash("Too many failed attempts. Please wait a few minutes and try again.", "error")
                return render_template("login.html", next=nxt, email=email), 429
            u = get_db().execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
            if u and check_password_hash(u["password_hash"], pw):
                _failed_logins.pop(key, None)
                session.clear()
                session["user_id"] = u["id"]
                session["csrf"] = secrets.token_hex(16)
                flash(f"Namaskara, {u['name'].split()[0]}.", "success")
                if nxt:
                    return redirect(nxt)
                return redirect(url_for({"admin": "admin_dashboard", "staff": "verify_page"}.get(u["role"], "dashboard")))
            _failed_logins[key] = recent + [time.time()]
            flash("Email or password is incorrect.", "error")
            return render_template("login.html", next=nxt, email=email), 401
        return render_template("login.html", next=nxt, email="")

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        flash("You have been logged out.", "info")
        return redirect(url_for("home"))

    # ---------- devotee: dashboard, booking, payment, ticket
    @app.route("/dashboard")
    @login_required
    def dashboard():
        db = get_db()
        ensure_window(db, g.today)
        rows = db.execute("""
            SELECT b.id, b.visitors, b.status, b.created_at, s.slot_date, s.start_time, s.end_time,
                   p.status AS pay_status, p.txn_ref, p.amount_inr, c.checked_in_at, b.annaprasadam, b.release_reason
            FROM bookings b JOIN slots s ON s.id=b.slot_id
            LEFT JOIN payments p ON p.booking_id=b.id
            LEFT JOIN checkins c ON c.booking_id=b.id
            WHERE b.user_id=? ORDER BY s.slot_date DESC, s.start_time DESC""", (g.user["id"],)).fetchall()
        upcoming, history = [], []
        for r in rows:
            d = dict(r)
            start = datetime.fromisoformat(f"{r['slot_date']} {r['start_time']}")
            end = datetime.fromisoformat(f"{r['slot_date']} {r['end_time']}")
            d["can_cancel"] = (r["status"] in ("pending_payment", "confirmed")
                               and not r["checked_in_at"] and start > g.now)
            (upcoming if r["status"] in ("pending_payment", "confirmed") and end > g.now else history).append(d)
        upcoming.reverse()
        return render_template("dashboard.html", upcoming=upcoming, history=history, waitlist=noshow.user_entries(db, g.user["id"]),
                               sevas=seva.for_user(db, g.user["id"]))

    @app.route("/book", methods=["GET", "POST"])
    @login_required
    def book():
        db = get_db()
        ensure_window(db, g.today)
        if request.method == "POST":
            return create_booking(db)
        return book_page(db, parse_date_arg(request.args.get("date"), g.today))

    def book_page(db, sel, checkout=None):
        by_date = load_rows(db, g.today, WINDOW_DAYS, g.now)
        rows = by_date.get(sel, [])
        picks = {r["id"] for r in crowd.recommend(rows, g.now)}
        return render_template("book.html", strip=day_strip(by_date, ml_days(db, g.today)), sel=sel, rows=rows, picks=picks,
                               festival=crowd.festival_on(sel), anna_left=prasadam.left_by_slot(db, rows), checkout=checkout)

    def create_booking(db):
        sel = request.form.get("date", "")
        back = url_for("book", date=sel) if sel else url_for("book")
        try:
            slot_id = int(request.form.get("slot_id", ""))
            visitors = int(request.form.get("visitors", ""))
        except ValueError:
            flash("Please choose a slot and the number of visitors.", "error")
            return redirect(back)
        if not 1 <= visitors <= MAX_VISITORS:
            flash(f"You can book 1 to {MAX_VISITORS} visitors at a time.", "error")
            return redirect(back)
        with transaction(db):
            expire_holds_inline(db)
            noshow.promote(db, g.now, DEMO_AMOUNT_PER_VISITOR)     # freed places go to the waiting list before new bookings
            slot = db.execute("SELECT * FROM slots WHERE id=?", (slot_id,)).fetchone()
            if slot is None:
                flash("That slot does not exist.", "error")
                return redirect(back)
            d = date.fromisoformat(slot["slot_date"])
            if d < g.today or d > g.today + timedelta(days=WINDOW_DAYS - 1):
                flash("Bookings are open for the next 14 days only.", "error")
                return redirect(back)
            if datetime.fromisoformat(f"{slot['slot_date']} {slot['end_time']}") <= g.now:
                flash("That slot has already ended. Please pick a later one.", "error")
                return redirect(url_for("book", date=slot["slot_date"]))
            used = db.execute("""SELECT COALESCE(SUM(visitors),0) AS n FROM bookings
                                 WHERE slot_id=? AND status IN ('confirmed','pending_payment')""", (slot_id,)).fetchone()["n"]
            if used + visitors > slot["capacity"]:
                left = max(0, slot["capacity"] - used)
                flash(f"Only {left} place(s) left in that slot. Please choose another slot or fewer visitors.", "error")
                return redirect(url_for("book", date=slot["slot_date"]))
            dup = db.execute("""SELECT 1 FROM bookings WHERE user_id=? AND slot_id=?
                                AND status IN ('confirmed','pending_payment')""", (g.user["id"], slot_id)).fetchone()
            if dup:
                flash("You already have a booking in this slot. Check your dashboard.", "error")
                return redirect(url_for("dashboard"))
            stamp = g.now.strftime("%Y-%m-%d %H:%M:%S")
            anna = 1 if request.form.get("annaprasadam") == "1" else 0     # Annaprasadam selected at booking
            if anna and not prasadam.has_room(db, slot_id, slot["start_time"], visitors):
                left = prasadam.room_left(db, slot_id, slot["start_time"])
                flash(f"Annaprasadam is {'fully reserved' if left == 0 else f'limited to {left} more place(s)'} for that slot. "
                      "Untick Annaprasadam to book the darshan slot without it, or choose another slot.", "error")
                return redirect(url_for("book", date=slot["slot_date"]))
            cur = db.execute("""INSERT INTO bookings (user_id, slot_id, visitors, status, token, created_at, annaprasadam)
                                VALUES (?,?,?,'pending_payment',?,?,?)""",
                             (g.user["id"], slot_id, visitors, secrets.token_urlsafe(18), stamp, anna))
            db.execute("INSERT INTO payments (booking_id, amount_inr, status, is_demo, created_at) VALUES (?,?, 'pending', 1, ?)",
                       (cur.lastrowid, visitors * DEMO_AMOUNT_PER_VISITOR, stamp))
        return redirect(url_for("pay", booking_id=cur.lastrowid))

    def own_booking(db, booking_id):
        row = db.execute("""
            SELECT b.*, s.slot_date, s.start_time, s.end_time, p.status AS pay_status, p.amount_inr,
                   p.txn_ref, p.paid_at, p.method, c.checked_in_at, u.name AS devotee
            FROM bookings b JOIN slots s ON s.id=b.slot_id JOIN users u ON u.id=b.user_id
            LEFT JOIN payments p ON p.booking_id=b.id LEFT JOIN checkins c ON c.booking_id=b.id
            WHERE b.id=?""", (booking_id,)).fetchone()
        if row is None or (row["user_id"] != g.user["id"] and g.user["role"] not in ("admin", "staff")):
            abort(404, "We could not find that booking.")
        return row

    @app.route("/pay/<int:booking_id>", methods=["GET", "POST"])
    @login_required
    def pay(booking_id):
        db = get_db()
        if request.method == "POST":
            with transaction(db):
                expire_holds_inline(db)
                b = db.execute("SELECT * FROM bookings WHERE id=? AND user_id=?", (booking_id, g.user["id"])).fetchone()
                if b is None:
                    abort(404, "We could not find that booking.")
                if b["status"] == "confirmed":
                    return redirect(url_for("ticket", booking_id=booking_id))
                if b["status"] != "pending_payment":
                    flash("This booking is no longer waiting for payment. Please book again.", "error")
                    return redirect(url_for("book"))
                stamp = g.now.strftime("%Y-%m-%d %H:%M:%S")

                def note(event, text=None):
                    db.execute("INSERT INTO booking_events (booking_id, event, by_user, note, created_at) VALUES (?,?,?,?,?)",
                               (booking_id, event, g.user["id"], text, stamp))

                method = seva.PAY_METHODS.get(request.form.get("method"), "UPI")
                if request.form.get("action") == "cancel":
                    db.execute("UPDATE bookings SET status='cancelled', cancelled_at=? WHERE id=?", (stamp, booking_id))
                    db.execute("UPDATE payments SET status='expired' WHERE booking_id=? AND status='pending'", (booking_id,))
                    note("Payment cancelled by devotee")
                    noshow.promote(db, g.now, DEMO_AMOUNT_PER_VISITOR)
                    flash("Payment cancelled. No booking was confirmed and nothing was charged.", "info")
                    return redirect(url_for("book"))
                if request.form.get("simulate_failure"):
                    note("Demo payment failed", method)
                    flash("Demo payment failed. Your booking is not confirmed. You can try again or cancel.", "error")
                    return redirect(url_for("pay", booking_id=booking_id))
                ref = f"DEMO-{g.now:%Y%m%d}-{secrets.token_hex(4).upper()}"
                db.execute("UPDATE payments SET status='success', txn_ref=?, paid_at=?, method=? WHERE booking_id=? AND status='pending'",
                           (ref, stamp, method, booking_id))
                db.execute("UPDATE bookings SET status='confirmed', confirmed_at=? WHERE id=?", (stamp, booking_id))
            flash("Demo payment successful. Your booking is confirmed.", "success")
            return redirect(url_for("ticket", booking_id=booking_id))
        with transaction(db):
            expire_holds_inline(db)
        b = own_booking(db, booking_id)
        if b["user_id"] != g.user["id"]:
            abort(404, "We could not find that booking.")
        if b["status"] == "confirmed":
            return redirect(url_for("ticket", booking_id=booking_id))
        if b["status"] != "pending_payment":
            flash("This booking is no longer waiting for payment. Please book again.", "error")
            return redirect(url_for("book"))
        expires, hold_min = datetime.fromisoformat(b["created_at"]) + timedelta(minutes=HOLD_MINUTES), HOLD_MINUTES
        offer = noshow.offer_for_booking(db, booking_id)
        if offer:                                      # a place offered from the waiting list: longer, separate deadline
            expires = datetime.strptime(offer["offer_expires_at"], "%Y-%m-%d %H:%M:%S")
            hold_min = noshow.settings(db)["offer_minutes"]
        sel = date.fromisoformat(b["slot_date"])
        people = b["visitors"]
        checkout = {
            "action": url_for("pay", booking_id=booking_id), "amount": b["amount_inr"],
            "amount_label": "TOTAL PAYABLE. DEMO AMOUNT: NOT AN OFFICIAL TEMPLE FEE",
            "rows": [("Date", fmt_date(b["slot_date"])), ("Time slot", f"{fmt_time(b['start_time'])} to {fmt_time(b['end_time'])}"),
                     ("Devotees", people), ("Booked by", b["devotee"]),
                     ("Annaprasadam", "Included" if b["annaprasadam"] else "Not selected"), ("Booking", f"Darshan #{b['id']}")],
            "note": f"Demo amount of ₹{DEMO_AMOUNT_PER_VISITOR} per devotee, not an official temple fee. Nothing is charged.",
            "seconds_left": max(0, int((expires - g.now).total_seconds())), "hold_minutes": hold_min,
        }
        ensure_window(db, g.today)
        return book_page(db, sel, checkout)

    @app.route("/ticket/<int:booking_id>")
    @login_required
    def ticket(booking_id):
        b = own_booking(get_db(), booking_id)
        if b["status"] == "pending_payment":
            return redirect(url_for("pay", booking_id=booking_id))
        qr = qr_svg(QR_PREFIX + b["token"], label=f"QR ticket for booking {b['id']}") if b["status"] == "confirmed" else None
        return render_template("ticket.html", b=b, qr=qr, progress=zones.visit_progress(get_db(), b))

    @app.route("/booking/<int:booking_id>/cancel", methods=["POST"])
    @login_required
    def cancel(booking_id):
        db = get_db()
        with transaction(db):
            b = db.execute("""SELECT b.*, s.slot_date, s.start_time, c.id AS checkin_id FROM bookings b
                              JOIN slots s ON s.id=b.slot_id LEFT JOIN checkins c ON c.booking_id=b.id
                              WHERE b.id=? AND b.user_id=?""", (booking_id, g.user["id"])).fetchone()
            if b is None:
                abort(404, "We could not find that booking.")
            if b["status"] not in ("pending_payment", "confirmed"):
                flash("This booking is already closed.", "info")
            elif b["checkin_id"]:
                flash("This ticket was already used for entry, so it cannot be cancelled.", "error")
            elif datetime.fromisoformat(f"{b['slot_date']} {b['start_time']}") <= g.now:
                flash("The slot has already started, so it can no longer be cancelled.", "error")
            else:
                stamp = g.now.strftime("%Y-%m-%d %H:%M:%S")
                db.execute("UPDATE bookings SET status='cancelled', cancelled_at=? WHERE id=?", (stamp, booking_id))
                db.execute("""UPDATE payments SET status = CASE status WHEN 'success' THEN 'refunded_demo' ELSE 'expired' END
                              WHERE booking_id=?""", (booking_id,))
                noshow.promote(db, g.now, DEMO_AMOUNT_PER_VISITOR)      # next person on the waiting list gets the places now
                flash("Booking cancelled and the places are free again. (Demo payment: no real money was charged or refunded.)", "success")
        return redirect(url_for("dashboard"))

    # ---------- staff: QR verification
    @app.route("/admin/verify")
    @roles_required("staff", "admin")
    def verify_page():
        db = get_db()
        todays = db.execute("""SELECT COUNT(*) AS n, COALESCE(SUM(b.visitors),0) AS v FROM checkins c
                               JOIN bookings b ON b.id=c.booking_id WHERE substr(c.checked_in_at,1,10)=?""",
                            (g.today.isoformat(),)).fetchone()
        recent = db.execute("""SELECT c.checked_in_at, b.id, b.visitors, u.name FROM checkins c
                               JOIN bookings b ON b.id=c.booking_id JOIN users u ON u.id=b.user_id
                               ORDER BY c.id DESC LIMIT 8""").fetchall()
        return render_template("verify.html", todays=todays, recent=recent, four=zones.FOUR_CHECKPOINTS, extras=zones.EXTRA_CHECKPOINTS)

    def json_token():
        data = request.get_json(silent=True) or {}
        return parse_token(data.get("token"))

    def json_checkpoint():
        """Which checkpoint the staff member is standing at. Missing = Main Entrance (the original check-in)."""
        return zones.parse_checkpoint((request.get_json(silent=True) or {}).get("checkpoint"))

    def zone_summary(db, key):
        if key == zones.DEPARTED:
            return {"key": key, "name": "Left the temple"}
        if key == zones.ANNA_OUT:
            key = "annaprasadam"
        return next(z for z in zones.zone_rows(db, g.now) if z["key"] == key)

    def log_scan(row, cp, code, ok, msg, dedupe=False):
        zones.log_scan(get_db(), row["id"] if row else None, cp, ok, code, msg, g.user["id"], g.now, dedupe=dedupe)

    @app.route("/admin/verify/lookup", methods=["POST"])
    @roles_required("staff", "admin")
    def verify_lookup():
        sweep(get_db())
        token = json_token()
        cp = json_checkpoint()
        if cp is False:
            return jsonify(ok=False, code="INVALID", can_check_in=False, message="Unknown checkpoint."), 400
        if not token:
            log_scan(None, cp, "INVALID", False, "Not a DevaDarshan ticket code.", dedupe=True)
            return jsonify(ok=True, code="INVALID", can_check_in=False,
                           message="That is not a DevaDarshan ticket code.")
        row = ticket_lookup(get_db(), token)
        if cp != "entrance":                       # a later zone: preview the movement
            code, msg = zones.movement_status(get_db(), row, cp, g.now)
            if code != "MOVE_OK":
                log_scan(row, cp, code, False, msg, dedupe=True)
            return jsonify(ok=True, code=code, message=msg, can_check_in=(code == "MOVE_OK"),
                           booking=booking_summary(row) if row else None)
        code, msg = ticket_status(row, g.today)
        if code == "VALID":                        # entry control and Main Entrance capacity
            blocked = zones.check_entry_allowed(get_db(), row["visitors"], g.now)
            if blocked:
                code, msg = blocked
        if code != "VALID":
            log_scan(row, cp, code, False, msg, dedupe=True)
        return jsonify(ok=True, code=code, message=msg, can_check_in=(code == "VALID"),
                       booking=booking_summary(row) if row else None)

    @app.route("/admin/verify/checkin", methods=["POST"])
    @roles_required("staff", "admin")
    def verify_checkin():
        sweep(get_db())
        token = json_token()
        cp = json_checkpoint()
        if cp is False:
            return jsonify(ok=False, code="INVALID", message="Unknown checkpoint."), 400
        if not token:
            log_scan(None, cp, "INVALID", False, "Not a DevaDarshan ticket code.")
            return jsonify(ok=False, code="INVALID", message="That is not a DevaDarshan ticket code."), 400
        db = get_db()
        if cp != "entrance":
            return record_zone_move(db, token, cp)
        with transaction(db):
            row = ticket_lookup(db, token)
            code, msg = ticket_status(row, g.today)
            if code == "VALID":
                blocked = zones.check_entry_allowed(db, row["visitors"], g.now)     # paused / delayed / slowed / full
                if blocked:
                    code, msg = blocked
                else:
                    try:
                        db.execute("INSERT INTO checkins (booking_id, staff_id, checked_in_at) VALUES (?,?,?)",
                                   (row["id"], g.user["id"], g.now.strftime("%Y-%m-%d %H:%M:%S")))
                    except sqlite3.IntegrityError:        # lost a race with another staff member
                        code, msg = "ALREADY_USED", "Already checked in a moment ago."
                    else:                                 # the group is now counted in the Main Entrance zone
                        try:
                            zones.record_movement(db, row["id"], row["visitors"], "entrance", g.user["id"], g.now)
                        except sqlite3.IntegrityError:
                            pass
                        log_scan(row, cp, "CHECKED_IN", True, "Entry recorded.")    # same transaction as the count
        row = ticket_lookup(db, token) if row else None
        if code != "VALID":
            log_scan(row, cp, code, False, msg)
        if code == "VALID":
            return jsonify(ok=True, code="CHECKED_IN", message="Entry recorded. Welcome.", can_check_in=False,
                           booking=booking_summary(row), zone=zone_summary(db, "entrance"))
        return jsonify(ok=False, code=code, message=msg, can_check_in=False,
                       booking=booking_summary(row) if row else None), 409

    def record_zone_move(db, token, cp):
        """Verified checkpoint scan for a zone after the entrance (or the final 'leave temple' scan)."""
        with transaction(db):
            row = ticket_lookup(db, token)
            code, msg = zones.movement_status(db, row, cp, g.now)
            if code == "MOVE_OK":
                try:
                    if cp == zones.ANNA_OUT:
                        zones.record_annaprasadam_exit(db, row["id"], row["visitors"], g.user["id"], g.now)
                    else:
                        zones.record_movement(db, row["id"], row["visitors"], cp, g.user["id"], g.now)
                except sqlite3.IntegrityError:            # a duplicate that slipped past the checks (two staff, one ticket)
                    code, msg = "DUPLICATE", "Duplicate scan: already recorded a moment ago."
                else:
                    log_scan(row, cp, "MOVED", True, zones.checkpoint_label(cp))   # same transaction as the count
        if code != "MOVE_OK":
            log_scan(row, cp, code, False, msg)
        if code == "MOVE_OK":
            info = zone_summary(db, cp)
            text = ("Recorded: the group has exited the temple. Visit finished." if cp == zones.DEPARTED else
                    f"Recorded: prasadam collected. The group left the Annaprasadam area ({info['occupancy']} of {info['capacity']} people still there)."
                    if cp == zones.ANNA_OUT else
                    f"Recorded: now in {info['name']}. {info['occupancy']} of {info['capacity']} people there ({info['percent']:.0f}%).")
            return jsonify(ok=True, code="MOVED", message=text, can_check_in=False,
                           booking=booking_summary(row), zone=info)
        return jsonify(ok=False, code=code, message=msg, can_check_in=False,
                       booking=booking_summary(row) if row else None), 409

    # ---------- Zone-based crowd management
    @app.route("/live")
    def live_page():
        return render_template("live.html")

    @app.route("/admin/zones")
    @roles_required("staff", "admin")
    def zones_page():
        return render_template("zones.html", is_admin=g.user["role"] == "admin", checkpoints=zones.CHECKPOINTS)

    @app.route("/api/zones")
    def api_zones():
        db = get_db()
        zones.refresh_alerts(db, g.now)          # keeps alerts right even when stale groups age out with no scan
        staff = bool(g.user and g.user["role"] in ("staff", "admin"))
        resp = jsonify(zones.snapshot(db, g.now, with_events=staff))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    def zone_control_reply(ok, message, status=200):
        snap = zones.snapshot(get_db(), g.now, with_events=True)
        return jsonify(ok=ok, message=message, snapshot=snap), (status if ok else 400)

    @app.route("/admin/zones/entry", methods=["POST"])
    @roles_required("admin")
    def zones_entry():
        d = request.get_json(silent=True) or {}
        db = get_db()
        with transaction(db):
            ok, msg = zones.set_entry(db, d.get("mode"), g.now, g.user["id"], d.get("minutes"), d.get("slow_limit"), d.get("note"))
        return zone_control_reply(ok, msg)

    @app.route("/admin/zones/capacity", methods=["POST"])
    @roles_required("admin")
    def zones_capacity():
        d = request.get_json(silent=True) or {}
        db = get_db()
        with transaction(db):
            ok, msg = zones.set_capacity(db, d.get("zone"), d.get("capacity"), g.now)
        return zone_control_reply(ok, msg)

    @app.route("/admin/zones/clear", methods=["POST"])
    @roles_required("admin")
    def zones_clear():
        d = request.get_json(silent=True) or {}
        zone = d.get("zone") or "all"
        if zone != "all" and zone not in zones.ORDER:
            return zone_control_reply(False, "Unknown zone.")
        db = get_db()
        with transaction(db):
            n, people = zones.clear_zone(db, zone, g.user["id"], g.now)
        return zone_control_reply(True, f"Cleared {people} people ({n} groups) as departed.")

    # ---------- Panchang (Bengaluru, IST)
    PANCHANG_RANGE_DAYS = 365
    MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")

    def panchang_bounds():
        return g.today - timedelta(days=PANCHANG_RANGE_DAYS), g.today + timedelta(days=PANCHANG_RANGE_DAYS)

    def parse_panchang_date(value):
        try:
            d = date.fromisoformat(value)
        except (TypeError, ValueError):
            return None
        lo, hi = panchang_bounds()
        return d if lo <= d <= hi else None

    def fetch_allowed():
        """Each visitor may trigger 20 live (uncached) Panchang lookups a minute, which protects API credits."""
        ip, t = request.remote_addr, time.time()
        recent = [x for x in _fetch_log.get(ip, []) if t - x < 60]
        allowed = len(recent) < 20
        if allowed:
            recent.append(t)
        _fetch_log[ip] = recent
        return allowed

    def crowd_snapshot(db, d):
        """Day-level summary from the EXISTING crowd system (unchanged scoring)."""
        in_window = g.today <= d <= g.today + timedelta(days=WINDOW_DAYS - 1)
        if in_window:
            ensure_window(db, g.today)
            rows = load_rows(db, d, 1, g.now).get(d, [])
            ests = [r["estimate"] for r in rows]
            calmer = [{"start": r["start_time"], "end": r["end_time"], "category": r["estimate"]["category"],
                       "remaining": r["remaining"]} for r in crowd.recommend(rows, g.now)]
            basis = "weekday, festival dates and bookings/check-ins recorded in DevaDarshan"
        else:
            fest = crowd.festival_on(d)
            ests = [crowd.estimate(d, w, 0, 0, SLOT_CAPACITY, fest) for _s, _e, w in crowd.SLOT_TEMPLATES]
            calmer, basis = [], "weekday and festival rules only (no bookings exist for this date yet)"
        return {"category": crowd.day_summary(ests), "in_booking_window": in_window,
                "basis": basis, "calmer": calmer}

    @app.route("/panchang")
    def panchang_page():
        lo, hi = panchang_bounds()
        sel = parse_panchang_date(request.args.get("date")) or g.today
        return render_template("panchang.html", sel=sel, lo=lo, hi=hi, place=app.config["PANCHANG"]["place"])

    @app.route("/api/panchang")
    def api_panchang():
        d = parse_panchang_date(request.args.get("date") or g.today.isoformat())
        if d is None:
            return jsonify(ok=False, error={"code": "bad_date",
                           "message": "Choose a date within one year of today."}), 400
        db = get_db()
        cfg = app.config["PANCHANG"]
        res = panchang.get_panchang(db, d, cfg, g.now, before_fetch=fetch_allowed, log=app.logger.warning)
        p = res["data"]
        fest = crowd.festival_on(d)
        obs = panchang.observances(p)
        snap = crowd_snapshot(db, d)
        ins = insight.build(d, p, fest, obs, snap)
        if p:
            for t in p["timings"]:
                t["slots"] = insight.overlapping_slots(t["start_s"], t["end_s"])
                if t["key"] == "rahu" and d.weekday() in insight.DEVI_WEEKDAYS:
                    t["temple_note"] = ("This temple holds its Rahukala puja in this window on Tuesdays, "
                                        "Fridays and Sundays, so it is usually the busiest time of the day.")
        is_admin = bool(g.user and g.user["role"] == "admin")
        err = res["error"]
        if err and not is_admin:
            err = {"code": err["code"], "message": err["message"]}      # technical detail is for admins only
        fb = res.get("fallback")
        if fb and not is_admin:
            fb = {"code": fb["code"], "message": fb["message"]}
        if res["source"] == "local":
            source = {"kind": "local", "name": "Calculated by DevaDarshan from the Sun and Moon positions (Lahiri ayanamsa)"}
        else:
            source = {"kind": "api", "name": "AstrologyAPI.com", "url": "https://astrologyapi.com"}
        return jsonify(
            ok=res["ok"], date=d.isoformat(), weekday=d.strftime("%A"), place=cfg["place"],
            panchang=p, full=panchang.full_rows(p) if p else [], observances=obs,
            festival=({k: fest[k] for k in ("name", "note", "level", "source", "start", "end")} if fest else None),
            crowd=snap, insight=ins, cached=res["cached"], stale=res["stale"], error=err,
            booking_url=url_for("book", date=d.isoformat()) if snap["in_booking_window"] else None,
            source=source, fallback=fb)

    @app.route("/api/calendar")
    def api_calendar():
        m = MONTH_RE.match(request.args.get("month", ""))
        if not m or not 1 <= int(m.group(2)) <= 12:
            return jsonify(ok=False, error={"code": "bad_month", "message": "Use month=YYYY-MM."}), 400
        y, mo = int(m.group(1)), int(m.group(2))
        first = date(y, mo, 1)
        last = (date(y + (mo == 12), mo % 12 + 1, 1)) - timedelta(days=1)
        days = {}
        data = crowd.load_festivals()
        for f in data["festivals"]:
            a, b = date.fromisoformat(f["start"]), date.fromisoformat(f["end"])
            cur = max(a, first)
            while cur <= min(b, last):
                days.setdefault(cur.isoformat(), []).append({"name": f["name"], "level": f["level"]})
                cur += timedelta(days=1)
        through = max(f["end"] for f in data["festivals"])
        return jsonify(ok=True, month=request.args["month"], days=days, festival_data_through=through)

    # ---------- admin dashboard
    @app.route("/admin")
    @roles_required("admin")
    def admin_dashboard():
        db = get_db()
        ensure_window(db, g.today)
        status_f = request.args.get("status", "")
        date_f = request.args.get("date", "")
        sql = """SELECT b.id, b.visitors, b.status, b.created_at, u.name, u.email, s.slot_date, s.start_time, s.end_time,
                        p.status AS pay_status, p.txn_ref, p.amount_inr, c.checked_in_at
                 FROM bookings b JOIN users u ON u.id=b.user_id JOIN slots s ON s.id=b.slot_id
                 LEFT JOIN payments p ON p.booking_id=b.id LEFT JOIN checkins c ON c.booking_id=b.id WHERE 1=1"""
        args = []
        if status_f in ("pending_payment", "confirmed", "cancelled", "expired"):
            sql += " AND b.status=?"
            args.append(status_f)
        else:
            status_f = ""
        try:
            date.fromisoformat(date_f)
            sql += " AND s.slot_date=?"
            args.append(date_f)
        except ValueError:
            date_f = ""
        bookings = db.execute(sql + " ORDER BY b.id DESC LIMIT 100", args).fetchall()
        t = g.today.isoformat()
        one = lambda q, a=(): db.execute(q, a).fetchone()[0]
        stats = {
            "devotees": one("SELECT COUNT(*) FROM users WHERE role='devotee'"),
            "confirmed": one("SELECT COUNT(*) FROM bookings WHERE status='confirmed'"),
            "pending": one("SELECT COUNT(*) FROM bookings WHERE status='pending_payment'"),
            "cancelled": one("SELECT COUNT(*) FROM bookings WHERE status='cancelled'"),
            "expected_today": one("""SELECT COALESCE(SUM(b.visitors),0) FROM bookings b JOIN slots s ON s.id=b.slot_id
                                     WHERE b.status='confirmed' AND s.slot_date=?""", (t,)),
            "checked_today": one("""SELECT COALESCE(SUM(b.visitors),0) FROM checkins c JOIN bookings b ON b.id=c.booking_id
                                    WHERE substr(c.checked_in_at,1,10)=?""", (t,)),
            "demo_total": one("SELECT COALESCE(SUM(amount_inr),0) FROM payments WHERE status='success'"),
            "demo_count": one("SELECT COUNT(*) FROM payments WHERE status='success'"),
        }
        by_date = load_rows(db, g.today, 7, g.now)
        checkins = db.execute("""SELECT c.checked_in_at, b.id, b.visitors, u.name, s.slot_date, s.start_time, s.end_time, st.name AS staff
                                 FROM checkins c JOIN bookings b ON b.id=c.booking_id JOIN users u ON u.id=b.user_id
                                 JOIN slots s ON s.id=b.slot_id JOIN users st ON st.id=c.staff_id
                                 ORDER BY c.id DESC LIMIT 15""").fetchall()
        visits = []
        for r in db.execute("""SELECT b.id, b.visitors, b.annaprasadam, b.prasadam_collected_at, c.checked_in_at, u.name
                               FROM checkins c JOIN bookings b ON b.id=c.booking_id JOIN users u ON u.id=b.user_id
                               ORDER BY c.id DESC LIMIT 15""").fetchall():
            visits.append({"row": r, "p": zones.visit_progress(db, r)})
        scans = db.execute("""SELECT l.*, u.name AS staff, d.name AS devotee FROM scan_log l
                              LEFT JOIN users u ON u.id=l.staff_id LEFT JOIN bookings b ON b.id=l.booking_id
                              LEFT JOIN users d ON d.id=b.user_id ORDER BY l.id DESC LIMIT 30""").fetchall()
        return render_template("admin.html", stats=stats, bookings=bookings, today_rows=by_date.get(g.today, []),
                               strip=day_strip(by_date, ml_days(db, g.today)), checkins=checkins, status_f=status_f, date_f=date_f,
                               visits=visits, scans=scans, cp_label=zones.checkpoint_label)

    seva.register(app, login_required=login_required, hold_minutes=HOLD_MINUTES, phone_re=PHONE_RE)

    # ---------- added features: Annaprasadam management, no-show release + waiting list, ML forecast + accuracy
    extras.register(app, roles_required=roles_required, login_required=login_required, ensure_window=ensure_window,
                    expire_holds=expire_holds_inline, demo_rate=DEMO_AMOUNT_PER_VISITOR, daily_capacity=daily_capacity,
                    max_visitors=MAX_VISITORS)


app = create_app() if os.environ.get("DEVADARSHAN_SKIP_APP") != "1" else None

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=os.environ.get("FLASK_DEBUG") == "1")
