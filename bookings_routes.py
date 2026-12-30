"""Administrator booking management routes (list/search, details, cancel). Registered once from extras.register."""
from flask import abort, flash, g, redirect, render_template, request, url_for

import bookings_admin
from db import get_db, transaction
from qr import qr_svg

QR_PREFIX = "DEVADARSHAN:"   # same value the tickets use (app.py)


def register(app, *, roles_required, demo_rate, expire_holds):
    admin = roles_required("admin")

    @app.route("/admin/bookings")
    @admin
    def admin_bookings():
        db = get_db()
        with transaction(db):
            expire_holds(db)          # stale unpaid holds become 'expired' so the list is current
        try:
            page = int(request.args.get("page", 1))
        except ValueError:
            page = 1
        q, status, day, source = (request.args.get(k, "") for k in ("q", "status", "date", "source"))
        rows, total, page, pages = bookings_admin.search(db, q, status, day, source, page)
        args = {k: v for k, v in (("q", q), ("status", status), ("date", day), ("source", source)) if v}
        return render_template("admin_bookings.html", rows=rows, total=total, page=page, pages=pages, q=q, status=status, day=day, source=source,
                               args=args, statuses=bookings_admin.STATUS_FILTERS, sources=bookings_admin.SOURCE_FILTERS, labels=bookings_admin.LABELS)

    @app.route("/admin/bookings/<int:booking_id>")
    @admin
    def admin_booking_detail(booking_id):
        db = get_db()
        with transaction(db):
            expire_holds(db)
        d = bookings_admin.detail(db, booking_id, g.now)
        if d is None:
            abort(404)
        qr = qr_svg(QR_PREFIX + d["b"]["token"], label=f"QR code for booking {booking_id}")
        return render_template("admin_booking_detail.html", d=d, b=d["b"], qr=qr, qr_text=QR_PREFIX + d["b"]["token"])

    @app.route("/admin/bookings/<int:booking_id>/cancel", methods=["POST"])
    @admin
    def admin_booking_cancel(booking_id):
        db = get_db()
        with transaction(db):
            ok, msg = bookings_admin.cancel(db, booking_id, g.user, request.form.get("reason"), g.now, demo_rate)
        flash(msg, "success" if ok else "error")
        return redirect(url_for("admin_booking_detail", booking_id=booking_id))
