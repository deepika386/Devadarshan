"""Seva catalogue and seva booking. Seva bookings are kept apart from darshan bookings and slot capacity.

Catalogue data lives in data/sevas.json: names and prices from the Karnataka HRCE portal listing; `online` marks the
sevas the temple's own website offers for booking. Descriptions are general explanations of each ritual."""
import json
import os
import re
import secrets
import sqlite3
from datetime import date, timedelta

from flask import abort, flash, g, redirect, render_template, request, url_for

from db import get_db, transaction

BASE = os.path.dirname(os.path.abspath(__file__))
SEVA_WINDOW_DAYS = 90
PAY_METHODS = {"upi": "UPI", "card": "Debit / credit card", "netbanking": "Net banking"}

with open(os.path.join(BASE, "data", "sevas.json"), encoding="utf-8") as f:
    CATALOGUE = json.load(f)
BY_KEY = {s["key"]: s for s in CATALOGUE["sevas"]}


def grouped():
    return [dict(c, sevas=[s for s in CATALOGUE["sevas"] if s["category"] == c["key"]]) for c in CATALOGUE["categories"]]


def expire_holds(db, now, hold_minutes):
    cutoff = (now - timedelta(minutes=hold_minutes)).strftime("%Y-%m-%d %H:%M:%S")
    db.execute("UPDATE seva_bookings SET status='expired' WHERE status='pending_payment' AND created_at < ?", (cutoff,))


def for_user(db, user_id):
    return db.execute("SELECT * FROM seva_bookings WHERE user_id=? ORDER BY id DESC", (user_id,)).fetchall()


def register(app, *, login_required, hold_minutes, phone_re):

    def bookable(key):
        s = BY_KEY.get(key)
        if s is None or not s["online"]:
            abort(404, "That seva is not available for booking here. Please ask at the temple counter.")
        return s

    def page(s, form, checkout=None, status=200):
        return render_template("seva_book.html", seva=s, form=form, checkout=checkout, lo=g.today,
                               hi=g.today + timedelta(days=SEVA_WINDOW_DAYS)), status

    def own(db, booking_id, staff_ok=False):
        row = db.execute("SELECT * FROM seva_bookings WHERE id=?", (booking_id,)).fetchone()
        if row is None or (row["user_id"] != g.user["id"] and not (staff_ok and g.user["role"] in ("admin", "staff"))):
            abort(404, "We could not find that seva booking.")
        return row

    @app.route("/seva/<key>", methods=["GET", "POST"])
    @login_required
    def seva_book(key):
        s = bookable(key)
        form = {"devotee_name": g.user["name"], "phone": "", "gotra": "", "seva_date": ""}
        if request.method == "GET":
            return page(s, form)
        form = {k: request.form.get(k, "").strip() for k in form}
        errors = []
        if not 2 <= len(form["devotee_name"]) <= 80:
            errors.append("Enter the devotee's name (2 to 80 characters).")
        if not phone_re.match(form["phone"]):
            errors.append("Enter a 10-digit Indian mobile number.")
        if len(form["gotra"]) > 80:
            errors.append("Gotra / nakshatra should be at most 80 characters.")
        try:
            d = date.fromisoformat(form["seva_date"])
        except ValueError:
            d = None
        if d is None or not g.today <= d <= g.today + timedelta(days=SEVA_WINDOW_DAYS):
            errors.append(f"Choose a date from today to {SEVA_WINDOW_DAYS} days ahead.")
        elif "weekday" in s and d.weekday() != s["weekday"]:
            errors.append(f"{s['name']} is listed for {s['note']}. Please choose that day of the week.")
        if errors:
            for e in errors:
                flash(e, "error")
            return page(s, form, status=400)
        db = get_db()
        with transaction(db):
            expire_holds(db, g.now, hold_minutes)
            dup = db.execute("""SELECT id, status FROM seva_bookings WHERE user_id=? AND seva_key=? AND seva_date=?
                                AND lower(devotee_name)=lower(?) AND status IN ('pending_payment','confirmed')""",
                             (g.user["id"], key, d.isoformat(), form["devotee_name"])).fetchone()
            if dup is None:
                try:
                    new_id = db.execute(
                        """INSERT INTO seva_bookings (user_id, seva_key, seva_name, amount_inr, devotee_name, phone, gotra,
                           seva_date, status, created_at) VALUES (?,?,?,?,?,?,?,?, 'pending_payment', ?)""",
                        (g.user["id"], key, s["name"], s["price"], form["devotee_name"], form["phone"], form["gotra"] or None,
                         d.isoformat(), g.now.strftime("%Y-%m-%d %H:%M:%S"))).lastrowid
                except sqlite3.IntegrityError:
                    abort(400, "This seva was just booked. Please check My bookings.")
        if dup:
            if dup["status"] == "confirmed":
                flash("You have already booked and paid for this seva on that date.", "info")
                return redirect(url_for("seva_receipt", booking_id=dup["id"]))
            return redirect(url_for("seva_pay", booking_id=dup["id"]))
        return redirect(url_for("seva_pay", booking_id=new_id))

    @app.route("/seva/pay/<int:booking_id>", methods=["GET", "POST"])
    @login_required
    def seva_pay(booking_id):
        db = get_db()
        with transaction(db):
            expire_holds(db, g.now, hold_minutes)
        outcome = None
        if request.method == "POST":
            with transaction(db):
                b = own(db, booking_id)
                if b["status"] != "pending_payment":
                    outcome = "closed"
                elif request.form.get("action") == "cancel":
                    db.execute("UPDATE seva_bookings SET status='cancelled' WHERE id=?", (booking_id,))
                    outcome = "cancelled"
                elif request.form.get("simulate_failure"):
                    outcome = "failed"
                else:
                    method = request.form.get("method")
                    db.execute("""UPDATE seva_bookings SET status='confirmed', pay_method=?, txn_ref=?, paid_at=?
                                  WHERE id=? AND status='pending_payment'""",
                               (PAY_METHODS.get(method, "UPI"), f"DEMO-SEVA-{g.now:%Y%m%d}-{secrets.token_hex(4).upper()}",
                                g.now.strftime("%Y-%m-%d %H:%M:%S"), booking_id))
                    outcome = "paid"
        b = own(db, booking_id)
        if outcome == "cancelled":
            flash("Payment cancelled. No seva was booked and nothing was charged.", "info")
            return redirect(url_for("home", _anchor="sevas"))
        if outcome == "failed":
            flash("Demo payment failed. The seva is not booked. You can try again or cancel.", "error")
            return redirect(url_for("seva_pay", booking_id=booking_id))
        if b["status"] == "confirmed":
            if outcome == "paid":
                flash("Demo payment successful. Your seva is booked.", "success")
            return redirect(url_for("seva_receipt", booking_id=booking_id))
        if b["status"] != "pending_payment":
            flash("This seva booking is no longer waiting for payment. Please book again.", "error")
            return redirect(url_for("home", _anchor="sevas"))
        s = bookable(b["seva_key"])
        day = date.fromisoformat(b["seva_date"]).strftime("%a, %d %b %Y")
        checkout = {
            "action": url_for("seva_pay", booking_id=booking_id), "amount": b["amount_inr"],
            "rows": [("Seva", b["seva_name"]), ("Date", day), ("Devotee", b["devotee_name"]), ("Mobile", b["phone"]),
                     ("Gotra / nakshatra", b["gotra"] or "Not given"), ("Booking", f"Seva #{b['id']}")],
            "note": "Published temple price. The payment is simulated: no real money is taken.",
        }
        form = {k: b[k] or "" for k in ("devotee_name", "phone", "gotra", "seva_date")}
        return page(s, form, checkout)

    @app.route("/seva/receipt/<int:booking_id>")
    @login_required
    def seva_receipt(booking_id):
        b = own(get_db(), booking_id, staff_ok=True)
        if b["status"] == "pending_payment":
            return redirect(url_for("seva_pay", booking_id=booking_id))
        return render_template("seva_receipt.html", b=b)
