"""Routes for the added features: Annaprasadam management, no-show release + waiting list, ML forecast and its accuracy dashboard.

Kept in its own file so app.py only needs one call (register). Everything here reuses app.py's login/role decorators and helpers.
"""
from datetime import date, timedelta

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

import crowd
import ml_forecast
import noshow
import prasadam
from db import get_db, transaction


class _Rollback(Exception):
    pass


def register(app, *, roles_required, login_required, ensure_window, expire_holds, demo_rate, daily_capacity, max_visitors):
    staff = roles_required("staff", "admin")
    admin = roles_required("admin")

    def day_arg(value):
        """A date from today-30 to today+13 (admins look back at past days too)."""
        try:
            d = date.fromisoformat(value) if value else g.today
        except ValueError:
            d = g.today
        return d if g.today - timedelta(days=30) <= d <= g.today + timedelta(days=13) else g.today

    # ================================================================== Annaprasadam management
    def prasadam_payload(day):
        db = get_db()
        stats = prasadam.slot_stats(db, day, g.now)
        return {"stats": stats, "totals": prasadam.day_totals(stats), "alerts": prasadam.alerts(db, stats, g.now),
                "area": prasadam.area_state(db, g.now), "alert_percent": prasadam.alert_percent(db)}

    @app.route("/admin/prasadam")
    @staff
    def prasadam_page():
        db = get_db()
        ensure_window(db, g.today)
        day = day_arg(request.args.get("date"))
        data = prasadam_payload(day)
        return render_template("prasadam.html", day=day, is_admin=g.user["role"] == "admin", cfg=prasadam.config(db),
                               slots=crowd.SLOT_TEMPLATES, **data)

    @app.route("/api/prasadam")
    @staff
    def api_prasadam():
        day = day_arg(request.args.get("date"))
        data = prasadam_payload(day)
        return jsonify(date=day.isoformat(), **data)

    @app.route("/admin/prasadam/config", methods=["POST"])
    @admin
    def prasadam_config_save():
        db = get_db()
        errors = []
        try:
            with transaction(db):
                for start, end, _w in crowd.SLOT_TEMPLATES:
                    ok, msg = prasadam.update_slot(db, start, request.form.get(f"cap_{start}"),
                                                   request.form.get(f"from_{start}"), request.form.get(f"until_{start}"))
                    if not ok:
                        errors.append(f"{start} slot: {msg}")
                ok, msg = prasadam.set_alert_percent(db, request.form.get("alert_percent"))
                if not ok:
                    errors.append(msg)
                if errors:
                    raise _Rollback
        except _Rollback:
            pass
        if errors:
            for e in errors:
                flash(e, "error")
        else:
            flash("Annaprasadam settings saved. Existing reservations are kept; the new capacity applies to new bookings.", "success")
        return redirect(url_for("prasadam_page"))

    # ================================================================== no-show release and waiting list
    def noshow_payload():
        db = get_db()
        cfg = noshow.settings(db)
        profile = noshow.analyse(db, g.now)
        pending = noshow.not_arrived(db, g.now, cfg["grace_minutes"])
        return {"settings": cfg, "profile": profile, "not_arrived": pending, "upcoming": noshow.upcoming_risk(db, g.now, profile),
                "queues": noshow.queues(db), "released": noshow.recent_releases(db)}

    @app.route("/admin/noshow")
    @staff
    def noshow_page():
        db = get_db()
        ensure_window(db, g.today)
        return render_template("noshow.html", is_admin=g.user["role"] == "admin", band=noshow.risk_band, **noshow_payload())

    @app.route("/api/noshow")
    @staff
    def api_noshow():
        ensure_window(get_db(), g.today)
        p = noshow_payload()
        na = [{k: (v.isoformat(timespec="minutes") if k == "release_at" else v) for k, v in d.items()} for d in p["not_arrived"]]
        return jsonify(settings=p["settings"], profile=p["profile"], not_arrived=na,
                       upcoming=[dict(u) for u in p["upcoming"]],
                       released=[dict(r) for r in p["released"]])

    @app.route("/admin/noshow/settings", methods=["POST"])
    @admin
    def noshow_settings_save():
        db = get_db()
        with transaction(db):
            ok, msg = noshow.update_settings(db, request.form.get("grace_minutes"), request.form.get("auto_release") == "1",
                                             request.form.get("offer_minutes"))
        flash(msg, "success" if ok else "error")
        return redirect(url_for("noshow_page"))

    @app.route("/admin/noshow/run", methods=["POST"])
    @admin
    def noshow_run():
        db = get_db()
        with transaction(db):
            expire_holds(db)
            released = noshow.release_overdue(db, g.now)
            offers = noshow.promote(db, g.now, demo_rate)
        if not noshow.settings(db)["auto_release"]:
            flash("Automatic release is switched off, so nothing was released.", "info")
        else:
            flash(f"Released {len(released)} no-show booking(s). {len(offers)} place(s) offered to the waiting list.", "success")
        return redirect(url_for("noshow_page"))

    @app.route("/waitlist/join", methods=["POST"])
    @login_required
    def waitlist_join():
        db = get_db()
        sel = request.form.get("date", "")
        back = url_for("book", date=sel) if sel else url_for("book")
        try:
            slot_id = int(request.form.get("waitlist_slot", ""))
            visitors = int(request.form.get("visitors", ""))
        except ValueError:
            flash("Please choose the number of visitors.", "error")
            return redirect(back)
        if not 1 <= visitors <= max_visitors:
            flash(f"You can wait for 1 to {max_visitors} visitors at a time.", "error")
            return redirect(back)
        with transaction(db):
            expire_holds(db)
            noshow.promote(db, g.now, demo_rate)
            ok, msg = noshow.join_waitlist(db, g.user["id"], slot_id, visitors, request.form.get("annaprasadam") == "1", g.now)
        flash(msg, "success" if ok else "error")
        return redirect(url_for("dashboard") if ok else back)

    @app.route("/waitlist/<int:entry_id>/leave", methods=["POST"])
    @login_required
    def waitlist_leave(entry_id):
        db = get_db()
        with transaction(db):
            ok, msg = noshow.leave_waitlist(db, entry_id, g.user["id"], g.now, demo_rate)
        flash(msg, "success" if ok else "error")
        return redirect(url_for("dashboard"))

    # ================================================================== ML forecast and accuracy
    def forecast_json(fc):
        days = [{**d, "date": d["date"].isoformat(), "weekday": d["date"].strftime("%A")} for d in fc["days"]]
        return {"is_estimate": True, "capacity_per_day": daily_capacity(), "model": fc["model"], "days": days,
                "festival_data_through": fc["festival_data_through"],
                "disclaimer": "Machine-learning estimate of ticket-holder visitors per day. It is not official or live temple attendance, "
                              "and walk-in devotees are not counted. " + fc["model"]["statement"]}

    @app.route("/api/forecast/ml")
    def api_forecast_ml():
        db = get_db()
        ensure_window(db, g.today)
        fc = ml_forecast.forecast(db, g.today, daily_capacity())
        resp = jsonify(forecast_json(fc))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    def lead_arg():
        try:
            lead = int(request.args.get("lead", 1))
        except ValueError:
            lead = 1
        return lead if lead in (1, 3, 7) else 1

    @app.route("/admin/forecast-accuracy")
    @staff
    def forecast_accuracy_page():
        ensure_window(get_db(), g.today)
        return render_template("forecast_accuracy.html", is_admin=g.user["role"] == "admin",
                               source=request.args.get("source", "auto"), lead=lead_arg())

    @app.route("/api/forecast/accuracy")
    @staff
    def api_forecast_accuracy():
        db = get_db()
        ensure_window(db, g.today)
        resp = jsonify(ml_forecast.accuracy(db, g.today, daily_capacity(), request.args.get("source", "auto"), lead_arg()))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.route("/admin/forecast/simulated", methods=["POST"])
    @admin
    def forecast_simulated():
        db = get_db()
        if request.form.get("action") == "remove":
            a, b = ml_forecast.remove_simulated(db)
            flash(f"Removed {a} simulated attendance day(s) and {b} simulated forecast record(s). Real records were not touched.", "success")
        else:
            n = ml_forecast.load_simulated_history(db, g.today, g.now, daily_capacity())
            flash(f"Loaded {n} SIMULATED days for demonstration. They are labelled simulated everywhere and are not real temple data.", "success")
        return redirect(url_for("forecast_accuracy_page", source="simulated" if request.form.get("action") != "remove" else "auto"))

    # ================================================================== devotee safety and experience
    # Emergency assistance, notifications and feedback live in safety_routes.py (same decorators, one call).
    import safety_routes
    safety_routes.register(app, roles_required=roles_required, login_required=login_required)

    # ================================================================== complete admin overview + demonstration data
    import overview_routes
    overview_routes.register(app, roles_required=roles_required, daily_capacity=daily_capacity,
                             slot_capacity=daily_capacity() // len(crowd.SLOT_TEMPLATES))

    # ================================================================== booking management for administrators
    import bookings_routes
    bookings_routes.register(app, roles_required=roles_required, demo_rate=demo_rate, expire_holds=expire_holds)
