"""Routes for the complete admin dashboard overview and the demonstration-data controls.
Registered once from extras.register; reuses app.py's decorators."""
import csv
import io
from datetime import date

from flask import Response, flash, g, redirect, render_template, request, url_for

import admin_money
import admin_overview
import demo
from db import get_db

# Pages that show live counts, queues, emergencies or feedback. When demo data is loaded they carry a DEMO banner.
DEMO_PAGES = ("live_page", "zones_page", "admin_dashboard", "emergency_admin", "feedback_admin", "forecast_accuracy_page", "noshow_page",
              "prasadam_page", "verify_page", "forecast", "notifications_admin", "dashboard", "ticket")


def register(app, *, roles_required, daily_capacity, slot_capacity):
    admin = roles_required("admin")

    def overview():
        return admin_overview.build(get_db(), g.now, daily_capacity())

    def demo_info():
        return demo.info(get_db())

    app.jinja_env.globals.update(admin_overview=overview, demo_info=demo_info,
                                collections=lambda: admin_money.collections(get_db(), g.now.date().isoformat()))

    @app.context_processor
    def demo_banner():
        if request.endpoint in DEMO_PAGES and demo.is_loaded(get_db()):
            return {"demo_banner": True}
        return {}

    @app.route("/admin/overview")
    @admin
    def admin_overview_fragment():
        return render_template("partials/admin_overview.html")

    @app.route("/admin/demo/reseed", methods=["POST"])
    @admin
    def demo_reseed():
        counts = demo.load(get_db(), g.now, slot_capacity)
        flash(f"Demo data loaded: {counts.get('devotees', 0)} demo devotees, {counts.get('bookings', 0)} bookings, {counts.get('visits', 0)} visits. "
              "Real users and bookings were not touched.", "success")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/demo/reset", methods=["POST"])
    @admin
    def demo_reset():
        out = demo.remove(get_db(), g.now)
        flash(f"Demo data removed ({out.get('users', 0)} demo accounts and {out.get('bookings', 0)} bookings). Real users and bookings were not touched.", "success")
        return redirect(url_for("admin_dashboard"))

    @app.route("/admin/payments")
    @admin
    def admin_payments():
        q, status, day = (request.args.get(k, "").strip()[:100] for k in ("q", "status", "date"))
        try:
            date.fromisoformat(day)
        except ValueError:
            day = ""
        rows = admin_money.payments(get_db(), q, status, day)
        if request.args.get("format") == "csv":
            out = io.StringIO()
            w = csv.writer(out)
            w.writerow(["id", "transaction", "booking", "name", "email", "amount_inr", "created_at", "paid_at", "status", "is_demo"])
            w.writerows([admin_money.csv_cell(v) for v in r] for r in rows)
            return Response(out.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=payments.csv"})
        return render_template("admin_payments.html", seva_rows=admin_money.seva_payments(get_db(), q, status, day), rows=rows, q=q, status=status, day=day, statuses=admin_money.STATUSES)
