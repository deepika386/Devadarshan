"""Routes for devotee safety and experience: emergency assistance, notifications, feedback.

Kept in its own file; app.py only calls register() once (through extras.register). Reuses app.py's decorators.
"""
from datetime import date, timedelta

from flask import abort, flash, g, jsonify, redirect, render_template, request, session, url_for

import crowd
import notify
import safety
import zones
from db import get_db, transaction

SYNC_EVERY_SECONDS = 15
ALWAYS_SYNC = ("dashboard", "ticket", "notifications_page", "api_notifications", "emergency_page", "feedback_page")


def register(app, *, roles_required, login_required):
    staff = roles_required("staff", "admin")
    admin = roles_required("admin")
    devotee = roles_required("devotee")

    # ------------------------------------------------------------ keep notifications current
    @app.before_request
    def notifications_sync():
        """Create the notifications this devotee is due (confirmation, reminder, queue, entry delay, feedback prompt).
        Cheap and idempotent; throttled so ordinary browsing is not slowed."""
        if g.user is None or g.user["role"] != "devotee" or request.method != "GET" or request.endpoint in (None, "static"):
            return
        last = session.get("ns")
        if request.endpoint not in ALWAYS_SYNC and last and 0 <= (g.now - date_parse(last)).total_seconds() < SYNC_EVERY_SECONDS:
            return
        db = get_db()
        with transaction(db):
            notify.sync_user(db, g.user["id"], g.now)
        session["ns"] = g.now.strftime(zones.STAMP)
        dispatch_if_needed()

    def date_parse(text):
        from datetime import datetime
        return datetime.strptime(text, zones.STAMP)

    def dispatch_if_needed():
        db = get_db()
        if db.execute("SELECT 1 FROM notification_deliveries WHERE status='queued' LIMIT 1").fetchone() is None:
            return
        if app.config.get("TESTING") or app.config.get("NOTIFY_SYNC"):
            notify.dispatch_pending(db, g.now)
        else:
            notify.dispatch_in_background(app.config["DATABASE"], g.now)

    @app.context_processor
    def safety_context():
        if g.user is None:
            return {}
        db = get_db()
        ctx = {"notif_unread": notify.unread_count(db, g.user["id"])}
        if g.user["role"] in ("staff", "admin"):
            ctx["emg_counts"] = safety.counts(db, g.now)
        return ctx

    def emergency_widget():
        """Data for the dashboard panel: the booking and zone that would be recorded, and the devotee's open requests."""
        db = get_db()
        cb = safety.current_booking(db, g.user["id"], g.now)
        zk, zname = safety.zone_of(db, cb["id"], g.now) if cb else (None, None)
        mine = safety.user_requests(db, g.user["id"], g.now, limit=5)
        bookings = db.execute("""SELECT b.id, s.slot_date, s.start_time, s.end_time FROM bookings b JOIN slots s ON s.id=b.slot_id
                                 WHERE b.user_id=? AND b.status='confirmed' AND s.slot_date>=? ORDER BY s.slot_date, s.start_time""",
                              (g.user["id"], (g.today - timedelta(days=1)).isoformat())).fetchall()
        return {"booking": cb, "zone": zname, "recent": mine, "open": [m for m in mine if m["status"] != "RESOLVED"],
                "kinds": safety.KINDS, "bookings": bookings, "number": safety.EMERGENCY_NUMBER}

    def recent_notifications(limit=4):
        return notify.list_for_user(get_db(), g.user["id"], limit)

    def queue_for(booking_id):
        return notify.queue_status(get_db(), booking_id, g.now)

    def feedback_due():
        """Finished visits of this devotee that have not been rated yet (newest first)."""
        db = get_db()
        out = []
        for b in db.execute("""SELECT b.id, b.visitors, s.slot_date, s.start_time, s.end_time, c.checked_in_at FROM bookings b
                               JOIN slots s ON s.id=b.slot_id JOIN checkins c ON c.booking_id=b.id
                               LEFT JOIN feedback f ON f.booking_id=b.id
                               WHERE b.user_id=? AND b.status='confirmed' AND f.id IS NULL AND s.slot_date>=?
                               ORDER BY s.slot_date DESC, s.start_time DESC""", (g.user["id"], (g.today - timedelta(days=30)).isoformat())).fetchall():
            if notify.visit_finished(db, b, g.now):
                out.append(b)
        return out

    app.jinja_env.globals.update(queue_for=queue_for, feedback_due=feedback_due,
                                 emergency_widget=emergency_widget, recent_notifications=recent_notifications,
                                 kind_label=safety.kind_label, delivery_text=notify.DELIVERY_TEXT)

    # ------------------------------------------------------------ notifications (every signed-in user)
    @app.route("/notifications")
    @login_required
    def notifications_page():
        db = get_db()
        items = notify.list_for_user(db, g.user["id"])
        prov = notify.providers()
        page = render_template("notifications.html", items=items, prov=prov, kind_names=notify.KIND_LABEL)
        with transaction(db):                      # opening the page marks what was shown as read
            notify.mark_read(db, g.user["id"], g.now)
        return page

    @app.route("/notifications/read", methods=["POST"])
    @login_required
    def notifications_read():
        db = get_db()
        nid = request.form.get("id", type=int)
        with transaction(db):
            notify.mark_read(db, g.user["id"], g.now, nid)
        return redirect(request.form.get("next") if (request.form.get("next") or "").startswith("/") and not (request.form.get("next") or "").startswith("//")
                        else url_for("notifications_page"))

    @app.route("/api/notifications")
    @login_required
    def api_notifications():
        db = get_db()
        items = [{"id": n["id"], "title": n["title"], "body": n["body"], "severity": n["severity"], "link": n["link"],
                  "created_at": n["created_at"], "unread": n["read_at"] is None} for n in notify.list_for_user(db, g.user["id"], 10)]
        return jsonify(unread=notify.unread_count(db, g.user["id"]), items=items)

    @app.route("/api/queue/<int:booking_id>")
    @devotee
    def api_queue(booking_id):
        db = get_db()
        if db.execute("SELECT 1 FROM bookings WHERE id=? AND user_id=?", (booking_id, g.user["id"])).fetchone() is None:
            abort(404, "We could not find that booking.")
        return jsonify(queue=notify.queue_status(db, booking_id, g.now))

    # ------------------------------------------------------------ emergency assistance (devotee)
    @app.route("/emergency")
    @devotee
    def emergency_page():
        db = get_db()
        reqs = safety.user_requests(db, g.user["id"], g.now)
        return render_template("emergency.html", reqs=reqs, events=safety.events_for(db, [r["id"] for r in reqs]),
                               w=emergency_widget(), status_hint=request.args.get("kind", ""))

    @app.route("/emergency/request", methods=["POST"])
    @devotee
    def emergency_request():
        db = get_db()
        with transaction(db):
            ok, msg, _rid = safety.create_request(db, g.user, request.form.get("kind"), request.form.get("booking_id", type=int),
                                                  request.form.get("location_note"), request.form.get("note"), g.now)
        flash(msg, "success" if ok else "error")
        return redirect(url_for("emergency_page"))

    # ------------------------------------------------------------ emergency assistance (staff and admin)
    @app.route("/admin/emergency")
    @staff
    def emergency_admin():
        db = get_db()
        status, kind = request.args.get("status", ""), request.args.get("kind", "")
        hist = safety.history(db, g.now, status, kind)
        active = safety.active_requests(db, g.now)
        ids = [r["id"] for r in active] + [r["id"] for r in hist]
        return render_template("emergency_admin.html", active=active, hist=hist, events=safety.events_for(db, ids),
                               counts=safety.counts(db, g.now), staff_list=safety.staff_list(db), status_f=status, kind_f=kind,
                               kinds=safety.KINDS, statuses=safety.STATUSES)

    @app.route("/api/emergency")
    @staff
    def api_emergency():
        db = get_db()
        act = safety.active_requests(db, g.now)
        return jsonify(counts=safety.counts(db, g.now), signature=[[a["id"], a["status"], a["urgent"]] for a in act],
                       urgent=[{"id": a["id"], "kind": a["kind_label"], "devotee": a["devotee"], "zone": a["zone_name"],
                                "age_minutes": a["age_minutes"]} for a in act if a["urgent"]])

    @app.route("/admin/emergency/<int:rid>/status", methods=["POST"])
    @staff
    def emergency_status(rid):
        db = get_db()
        with transaction(db):
            ok, msg = safety.set_status(db, rid, request.form.get("status"), g.user, g.now,
                                        request.form.get("assignee"), request.form.get("note"))
        flash(msg, "success" if ok else "error")
        return redirect(url_for("emergency_admin"))

    # ------------------------------------------------------------ feedback
    @app.route("/feedback/<int:booking_id>", methods=["GET", "POST"])
    @devotee
    def feedback_page(booking_id):
        db = get_db()
        if request.method == "POST":
            with transaction(db):
                ok, msg = safety.submit_feedback(db, g.user["id"], booking_id, request.form.get("rating"),
                                                 request.form.get("queue_rating"), request.form.get("facilities_rating"),
                                                 request.form.get("comment"), g.now)
            flash(msg, "success" if ok else "error")
            return redirect(url_for("dashboard") if ok else url_for("feedback_page", booking_id=booking_id))
        b, problem = safety.feedback_booking(db, g.user["id"], booking_id, g.now)
        if b is None:
            abort(404, problem)
        done = db.execute("SELECT * FROM feedback WHERE booking_id=?", (booking_id,)).fetchone()
        return render_template("feedback.html", b=b, problem=problem, done=done)

    @app.route("/admin/feedback")
    @admin
    def feedback_admin():
        return render_template("feedback_admin.html", a=safety.analytics(get_db(), g.now))

    # ------------------------------------------------------------ admin: notification channels, settings, announcements
    @app.route("/admin/notifications")
    @admin
    def notifications_admin():
        db = get_db()
        return render_template("notifications_admin.html", prov=notify.providers(), cfg=notify.settings(db),
                               summary=notify.delivery_summary(db), log=notify.recent_log(db), announcements=notify.recent_announcements(db),
                               kinds=notify.ANNOUNCE_KINDS, slots=crowd.SLOT_TEMPLATES, day=g.today, days=[(g.today + timedelta(days=i)).isoformat() for i in range(0, 8)])

    @app.route("/admin/notifications/settings", methods=["POST"])
    @admin
    def notifications_settings():
        db = get_db()
        with transaction(db):
            ok, msg = notify.update_settings(db, request.form.get("sms_enabled") == "1", request.form.get("email_enabled") == "1",
                                             request.form.get("reminder_minutes"), request.form.get("minutes_per_group"))
        flash(msg, "success" if ok else "error")
        return redirect(url_for("notifications_admin"))

    @app.route("/admin/notifications/announce", methods=["POST"])
    @admin
    def notifications_announce():
        db = get_db()
        with transaction(db):
            ok, msg, _n = notify.announce(db, request.form.get("kind"), request.form.get("title"), request.form.get("body"), g.now,
                                          g.user["id"], request.form.get("slot_date"), request.form.get("slot_start") or None)
        flash(msg, "success" if ok else "error")
        if ok:
            dispatch_if_needed()
        return redirect(url_for("notifications_admin"))
