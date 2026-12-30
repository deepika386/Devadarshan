"""Data for the complete admin dashboard overview (everything reads the app's own tables).

Nothing here is invented: every number is a query over bookings, check-ins, zone presence, Annaprasadam records, the waiting list,
emergency requests, forecasts, feedback and notifications. Demo records are included and counted separately, so DEMO DATA is
always visible as such (see demo.py).
"""
from datetime import date, datetime, timedelta

from markupsafe import Markup, escape

import crowd
import demo
import ml_forecast
import noshow
import notify
import prasadam
import safety
import zones

BANDS = ((40, "Low", "low"), (70, "Moderate", "moderate"), (90, "High", "high"), (101, "Overcrowded", "high"))


def crowd_load(zone_list):
    """Crowd Load Score, 0 to 100. This project's own index (not an official measure):
         60% x the fullest zone's utilisation (capped at 100)  +  40% x people inside / total zone capacity.
    The fullest zone matters most because a single full zone stops entry; the overall share shows how busy the whole temple is."""
    total_cap = sum(z["capacity"] for z in zone_list) or 1
    inside = sum(z["occupancy"] for z in zone_list)
    worst = max(zone_list, key=lambda z: z["percent"]) if zone_list else None
    max_pct = min(100.0, worst["percent"]) if worst else 0.0
    overall = inside * 100.0 / total_cap
    score = round(0.6 * max_pct + 0.4 * overall)
    label, level = next((l, lv) for lim, l, lv in BANDS if score < lim)
    return {"score": score, "label": label, "level": level, "max_zone": worst["name"] if worst else None, "max_percent": round(max_pct, 1),
            "overall_percent": round(overall, 1),
            "formula": "60% fullest zone + 40% overall utilisation. Under 40 Low, 40 to 69 Moderate, 70 to 89 High, 90 or more Overcrowded."}


def line_chart(labels, series, w=640, h=190, pad=(36, 12, 22, 10)):
    """Small dependency-free SVG line chart. series = [(name, values (None = gap), css class)]. Returns Markup."""
    left, top, bottom, right = pad
    vals = [v for _n, vs, _c in series for v in vs if v is not None]
    if not vals or len(labels) < 2:
        return Markup('<p class="muted small">Not enough data to draw this chart yet.</p>')
    hi = max(vals) or 1
    hi = hi * 1.1
    n = len(labels)
    px = lambda i: left + (w - left - right) * i / (n - 1)
    py = lambda v: top + (h - top - bottom) * (1 - v / hi)
    out = [f'<svg class="lc" viewBox="0 0 {w} {h}" role="img" aria-label="Line chart">']
    for k in range(5):
        v = hi * k / 4
        out.append(f'<line x1="{left}" x2="{w - right}" y1="{py(v):.1f}" y2="{py(v):.1f}" class="lc-grid"/><text x="{left - 4}" y="{py(v) + 3:.1f}" class="lc-t" text-anchor="end">{round(v)}</text>')
    step = max(1, n // 6)
    for i in range(0, n, step):
        out.append(f'<text x="{px(i):.1f}" y="{h - 6}" class="lc-t" text-anchor="middle">{escape(labels[i])}</text>')
    for name, vs, cls in series:
        pts, seg = [], []
        for i, v in enumerate(vs):
            if v is None:
                if seg:
                    pts.append(seg)
                    seg = []
            else:
                seg.append(f"{px(i):.1f},{py(v):.1f}")
        if seg:
            pts.append(seg)
        for s in pts:
            out.append(f'<polyline points="{" ".join(s)}" class="lc-line {cls}"/>')
            if len(s) == 1:
                x, y = s[0].split(",")
                out.append(f'<circle cx="{x}" cy="{y}" r="3" class="lc-dot {cls}"/>')
    out.append("</svg>")
    return Markup("".join(out))


def _daily(db, today, days):
    """{day: {...}} per day: simulated attendance history first, replaced by check-in records where the app holds them."""
    rec = {r["day"]: {"entries": r["entries"], "exits": r["exits"], "booked": r["booked"], "source": "simulated"}
           for r in db.execute("SELECT * FROM attendance_history WHERE day>=?", ((today - timedelta(days=days)).isoformat(),))}
    for r in db.execute("""SELECT substr(c.checked_in_at,1,10) AS day, SUM(b.visitors) AS n, SUM(CASE WHEN u.is_demo=0 THEN b.visitors ELSE 0 END) AS real_n
                           FROM checkins c JOIN bookings b ON b.id=c.booking_id JOIN users u ON u.id=b.user_id
                           WHERE substr(c.checked_in_at,1,10)>=? GROUP BY day""", ((today - timedelta(days=days)).isoformat(),)):
        d = rec.setdefault(r["day"], {"entries": 0, "exits": 0, "booked": 0})
        d["entries"] = r["n"]
        d["source"] = "real" if r["real_n"] == r["n"] else "demo" if r["real_n"] == 0 else "mixed"
    for r in db.execute("""SELECT substr(e.created_at,1,10) AS day, SUM(e.visitors) AS n FROM zone_events e
                           WHERE e.to_zone='departed' AND substr(e.created_at,1,10)>=? GROUP BY day""", ((today - timedelta(days=days)).isoformat(),)):
        if r["day"] in rec and rec[r["day"]]["source"] != "simulated":
            rec[r["day"]]["exits"] = r["n"]
    for r in db.execute("""SELECT s.slot_date AS day, SUM(b.visitors) AS n FROM bookings b JOIN slots s ON s.id=b.slot_id
                           WHERE (b.status='confirmed' OR b.release_reason='no_show') AND b.confirmed_at IS NOT NULL AND s.slot_date>=? AND s.slot_date<=? GROUP BY s.slot_date""",
                        ((today - timedelta(days=days)).isoformat(), today.isoformat())):
        if r["day"] in rec and rec[r["day"]]["source"] != "simulated":
            rec[r["day"]]["booked"] = r["n"]
    for r in db.execute("""SELECT s.slot_date AS day, COUNT(*) AS n FROM bookings b JOIN slots s ON s.id=b.slot_id
                           WHERE b.status='cancelled' AND s.slot_date>=? AND s.slot_date<=? GROUP BY s.slot_date""",
                        ((today - timedelta(days=days)).isoformat(), today.isoformat())):
        rec.setdefault(r["day"], {"entries": 0, "exits": 0, "booked": 0, "source": "simulated"})["cancelled"] = r["n"]
    return rec


def _agg(rec, key):
    g = {}
    for day, v in sorted(rec.items()):
        d = date.fromisoformat(day)
        k = (d - timedelta(days=d.weekday())).isoformat() if key == "week" else day[:7]
        x = g.setdefault(k, {"period": k, "days": 0, "entries": 0, "exits": 0, "booked": 0, "sources": set()})
        x["days"] += 1
        x["entries"] += v["entries"]
        x["exits"] += v["exits"]
        x["booked"] += v["booked"]
        x["sources"].add(v["source"])
    out = list(g.values())
    for x in out:
        x["avg"] = round(x["entries"] / x["days"]) if x["days"] else 0
        s = x["sources"]
        x["source"] = "real" if s == {"real"} else "simulated" if s == {"simulated"} else "demo" if s <= {"demo", "simulated"} else "mixed"
    return out


def _split(db, sql, args=()):
    """Run a query that returns (is_demo, n) pairs and give (total, real, demo)."""
    d = {r[0]: r[1] or 0 for r in db.execute(sql, args).fetchall()}
    return {"total": d.get(0, 0) + d.get(1, 0), "real": d.get(0, 0), "demo": d.get(1, 0)}


def _glance(db, t):
    """The six headline numbers, each straight from the records and split into genuine and DEMO.
    Total Bookings Today = bookings for TODAY's darshan slots that still count (confirmed, pending payment, or completed);
    cancelled, expired and released bookings are counted separately and not in the total."""
    g = {}
    g["bookings"] = _split(db, """SELECT u.is_demo, COUNT(*) FROM bookings b JOIN users u ON u.id=b.user_id JOIN slots s ON s.id=b.slot_id
                                  WHERE s.slot_date=? AND b.status IN ('confirmed','pending_payment') GROUP BY 1""", (t,))
    g["bookings_closed"] = _split(db, """SELECT u.is_demo, COUNT(*) FROM bookings b JOIN users u ON u.id=b.user_id JOIN slots s ON s.id=b.slot_id
                                         WHERE s.slot_date=? AND b.status IN ('cancelled','expired') GROUP BY 1""", (t,))
    g["checked_in"] = _split(db, """SELECT u.is_demo, SUM(b.visitors) FROM checkins c JOIN bookings b ON b.id=c.booking_id JOIN users u ON u.id=b.user_id
                                    WHERE substr(c.checked_in_at,1,10)=? GROUP BY 1""", (t,))
    g["pending"] = _split(db, """SELECT u.is_demo, COUNT(*) FROM bookings b JOIN users u ON u.id=b.user_id WHERE b.status='pending_payment' GROUP BY 1""")
    g["collection"] = _split(db, """SELECT u.is_demo, SUM(p.amount_inr) FROM payments p JOIN bookings b ON b.id=p.booking_id JOIN users u ON u.id=b.user_id
                                    WHERE p.status='success' AND substr(p.paid_at,1,10)=? GROUP BY 1""", (t,))
    g["emergencies"] = _split(db, """SELECT u.is_demo, COUNT(*) FROM emergency_requests e JOIN users u ON u.id=e.user_id WHERE e.status!='RESOLVED' GROUP BY 1""")
    g["meals"] = _split(db, """SELECT u.is_demo, SUM(b.visitors) FROM bookings b JOIN users u ON u.id=b.user_id
                               WHERE substr(b.prasadam_collected_at,1,10)=? GROUP BY 1""", (t,))
    g["recent_bookings"] = [dict(r) for r in db.execute("""SELECT b.id, b.visitors, b.created_at, u.name, u.is_demo, s.slot_date, s.start_time, s.end_time,
                 CASE WHEN b.release_reason='no_show' THEN 'no_show' WHEN b.status='pending_payment' THEN 'pending' ELSE b.status END AS shown
                 FROM bookings b JOIN users u ON u.id=b.user_id JOIN slots s ON s.id=b.slot_id ORDER BY b.created_at DESC, b.id DESC LIMIT 8""")]
    g["recent_payments"] = [dict(r) for r in db.execute("""SELECT p.id, p.booking_id, p.amount_inr, p.status, p.txn_ref, p.paid_at, p.created_at, u.name, u.is_demo
                 FROM payments p JOIN bookings b ON b.id=p.booking_id JOIN users u ON u.id=b.user_id
                 WHERE p.status IN ('success','refunded_demo') ORDER BY COALESCE(p.paid_at, p.created_at) DESC, p.id DESC LIMIT 8""")]
    return g


def build(db, now, cap_day):
    today = now.date()
    snap = zones.snapshot(db, now)
    zl = snap["zones"]
    one = lambda q, a=(): db.execute(q, a).fetchone()[0]
    t = today.isoformat()
    main = [z for z in zl if z["key"] != "annaprasadam"]
    anna_zone = next((z for z in zl if z["key"] == "annaprasadam"), None)
    main_in, main_cap = sum(z["occupancy"] for z in main), sum(z["capacity"] for z in main)
    # ---- totals
    users = {r["is_demo"]: r["n"] for r in db.execute("SELECT is_demo, COUNT(*) AS n FROM users WHERE role='devotee' GROUP BY is_demo")}
    bk = {(r["is_demo"], r["k"]): r["n"] for r in db.execute("""SELECT u.is_demo, CASE WHEN b.release_reason='no_show' THEN 'no_show' ELSE b.status END AS k, COUNT(*) AS n
                                                              FROM bookings b JOIN users u ON u.id=b.user_id GROUP BY 1, 2""")}
    kinds = ("confirmed", "pending_payment", "cancelled", "expired", "no_show")
    totals = {"devotees": users.get(0, 0) + users.get(1, 0), "devotees_demo": users.get(1, 0), "devotees_real": users.get(0, 0),
              "bookings": sum(bk.values()), "bookings_demo": sum(v for (d, _k), v in bk.items() if d == 1),
              "by_status": {k: bk.get((0, k), 0) + bk.get((1, k), 0) for k in kinds}}
    totals["bookings_real"] = totals["bookings"] - totals["bookings_demo"]
    # ---- entry / exit counts today
    entries = db.execute("SELECT COUNT(*) AS g, COALESCE(SUM(b.visitors),0) AS p FROM checkins c JOIN bookings b ON b.id=c.booking_id WHERE substr(c.checked_in_at,1,10)=?", (t,)).fetchone()
    exits = db.execute("SELECT COUNT(*) AS g, COALESCE(SUM(visitors),0) AS p FROM zone_events WHERE to_zone='departed' AND substr(created_at,1,10)=?", (t,)).fetchone()
    hour_ago = zones.stamp(now - timedelta(hours=1))
    last_hour = one("SELECT COALESCE(SUM(b.visitors),0) FROM checkins c JOIN bookings b ON b.id=c.booking_id WHERE c.checked_in_at>=?", (hour_ago,))
    flow = {"entries_groups": entries["g"], "entries": entries["p"], "exits_groups": exits["g"], "exits": exits["p"], "last_hour": last_hour,
            "inside": snap["total_inside"], "rejected": one("SELECT COUNT(*) FROM scan_log WHERE success=0 AND substr(created_at,1,10)=?", (t,)),
            "scans": one("SELECT COUNT(*) FROM scan_log WHERE substr(created_at,1,10)=?", (t,))}
    # ---- annaprasadam
    stats = prasadam.slot_stats(db, today, now)
    totals_p = prasadam.day_totals(stats)
    week = db.execute("""SELECT s.slot_date AS day, COALESCE(SUM(b.visitors),0) AS reserved,
                                COALESCE(SUM(CASE WHEN b.prasadam_collected_at IS NOT NULL THEN b.visitors END),0) AS collected
                         FROM bookings b JOIN slots s ON s.id=b.slot_id WHERE b.annaprasadam=1 AND b.status='confirmed' AND s.slot_date BETWEEN ? AND ?
                         GROUP BY s.slot_date ORDER BY s.slot_date""", ((today - timedelta(days=6)).isoformat(), t)).fetchall()
    # ---- queue and waiting list
    queue = []
    for r in db.execute("""SELECT z.booking_id, z.zone_key, z.visitors, z.since, u.name FROM zone_presence z JOIN bookings b ON b.id=z.booking_id JOIN users u ON u.id=b.user_id
                           WHERE z.zone_key IN ('entrance','queue') AND z.visit_day=? AND z.since>=? ORDER BY CASE z.zone_key WHEN 'queue' THEN 0 ELSE 1 END, z.since, z.booking_id""",
                        (t, zones.stamp(now - timedelta(hours=zones.STALE_HOURS)))).fetchall():
        q = notify.queue_status(db, r["booking_id"], now)
        if q:
            queue.append({**q, "booking_id": r["booking_id"], "visitors": r["visitors"], "name": r["name"], "since": r["since"]})
    queue.sort(key=lambda x: (0 if x["zone"] == "queue" else 1, x["position"]))
    waits = [q["wait_minutes"] for q in queue]
    wl = noshow.queues(db)
    waitlist = [{"slot_date": k[0], "start": k[1], "end": k[2], "waiting": sum(1 for e in v if e["status"] == "waiting"),
                 "offered": sum(1 for e in v if e["status"] == "offered"), "people": sum(e["visitors"] for e in v)} for k, v in wl.items()]
    # ---- no-shows
    ns = noshow.analyse(db, now)
    released_today = one("SELECT COUNT(*) FROM bookings WHERE release_reason='no_show' AND substr(released_at,1,10)=?", (t,))
    # ---- emergency
    emg = safety.active_requests(db, now)
    emg_total = one("SELECT COUNT(*) FROM emergency_requests")
    # ---- predicted vs actual
    acc = ml_forecast.accuracy(db, today, cap_day)
    fc = ml_forecast.forecast(db, today, cap_day, horizon=7)
    rows = acc["daily"][-21:]
    labels = [date.fromisoformat(r["day"]).strftime("%d %b") for r in rows] + [d["date"].strftime("%d %b") for d in fc["days"]]
    pred_series = [r["predicted"] for r in rows] + [d["predicted"] for d in fc["days"]]
    act_series = [r["actual"] for r in rows] + [None] * len(fc["days"])
    pva = {"summary": acc["summary"], "source": acc["source"], "counts": acc["counts"], "model": acc["model"],
           "chart": line_chart(labels, [("Predicted", pred_series, "lc-pred"), ("Actual", act_series, "lc-act")]),
           "forecast": fc["days"], "recent": rows[-7:][::-1]}
    # ---- analytics
    rec = _daily(db, today, 190)
    daily = []
    for i in range(13, -1, -1):
        d = (today - timedelta(days=i)).isoformat()
        v = rec.get(d)
        daily.append({"day": d, **(v or {"entries": 0, "exits": 0, "booked": 0, "source": "none"}), "cancelled": (v or {}).get("cancelled", 0)})
    weekly = _agg({k: v for k, v in rec.items() if k >= (today - timedelta(days=56)).isoformat()}, "week")[-8:]
    monthly = _agg(rec, "month")[-6:]
    daily_max = max([d["entries"] for d in daily] + [1])
    # ---- feedback
    fb = safety.analytics(db, now)
    glance = _glance(db, t)
    return {"glance": glance, 
        "now": now, "today": today, "snap": snap, "zones": zl, "load": crowd_load(zl), "entry": snap["entry"], "alerts": snap["alerts"],
        "main": {"inside": main_in, "capacity": main_cap, "percent": round(main_in * 100.0 / main_cap, 1) if main_cap else 0},
        "anna_zone": anna_zone, "totals": totals, "flow": flow,
        "trend": line_chart(snap["trend"]["labels"], [("People inside", snap["trend"]["values"], "lc-act")], h=150),
        "prasadam": {"stats": stats, "totals": totals_p, "alerts": prasadam.alerts(db, stats, now), "week": [dict(r) for r in week]},
        "queue": {"groups": queue[:10], "count": len(queue), "people": sum(q["visitors"] for q in queue), "avg_wait": round(sum(waits) / len(waits)) if waits else 0,
                  "max_wait": max(waits) if waits else 0, "per_group": notify.settings(db)["minutes_per_group"]},
        "waitlist": waitlist, "waitlist_total": sum(w["waiting"] + w["offered"] for w in waitlist),
        "noshow": ns, "released_today": released_today, "noshow_cfg": noshow.settings(db), "recent_releases": [dict(r) for r in noshow.recent_releases(db, 5)],
        "emergency": {"counts": safety.counts(db, now), "active": emg[:6], "total": emg_total},
        "pva": pva, "daily": daily, "daily_max": daily_max, "weekly": weekly, "monthly": monthly,
        "feedback": fb, "demo": demo.info(db), "demo_note": demo.is_loaded(db),
    }
