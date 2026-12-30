"""Collection cards and the admin payment list.

A payment is genuine only when a payment gateway has verified it (payments.is_demo = 0). DevaDarshan has no gateway
yet, so every payment made through the app is simulated and is reported as Demo, never as a collection.
Refunded, pending and expired payments are never counted. Seva payments are simulated as well. There are no donation records yet."""


def collections(db, day):
    r = db.execute("""SELECT COALESCE(SUM(CASE WHEN is_demo=0 THEN amount_inr END),0) AS real,
                             COALESCE(SUM(CASE WHEN is_demo=1 THEN amount_inr END),0) AS demo
                      FROM payments WHERE status='success' AND substr(paid_at,1,10)=?""", (day,)).fetchone()
    darshan = {"real": r["real"], "demo": r["demo"]}
    none = {"real": 0, "demo": 0}
    sv = db.execute("SELECT COALESCE(SUM(amount_inr),0) FROM seva_bookings WHERE status='confirmed' AND substr(paid_at,1,10)=?", (day,)).fetchone()[0]
    sevas = {"real": 0, "demo": sv}                      # seva payments are simulated too
    total = {"real": darshan["real"], "demo": darshan["demo"] + sv}
    return [("Today's darshan collection", darshan, ""), ("Today's seva collection", sevas, ""),
            ("Today's Annaprasadam collection", none, "Donations are not set up yet"), ("Total collection today", total, "")]


STATUSES = {"success": "Successful", "pending": "Pending", "refunded_demo": "Refunded (demo)", "expired": "Expired"}


def payments(db, q="", status="", day=""):
    sql = """SELECT p.id, p.txn_ref, p.booking_id, u.name, u.email, p.amount_inr, p.created_at, p.paid_at, p.status, p.is_demo
             FROM payments p JOIN bookings b ON b.id=p.booking_id JOIN users u ON u.id=b.user_id WHERE 1=1"""
    args = []
    if q:
        sql += " AND (p.txn_ref LIKE ? OR u.name LIKE ? OR u.email LIKE ? OR CAST(p.booking_id AS TEXT)=?)"
        args += [f"%{q}%"] * 3 + [q.lstrip("#")]
    if status in STATUSES:
        sql += " AND p.status=?"
        args.append(status)
    if day:
        sql += " AND substr(COALESCE(p.paid_at, p.created_at),1,10)=?"
        args.append(day)
    return db.execute(sql + " ORDER BY p.id DESC", args).fetchall()


def seva_payments(db, q="", status="", day=""):
    sql = """SELECT s.*, u.email FROM seva_bookings s JOIN users u ON u.id=s.user_id WHERE 1=1"""
    args = []
    if q:
        sql += " AND (s.txn_ref LIKE ? OR s.devotee_name LIKE ? OR u.email LIKE ? OR s.seva_name LIKE ?)"
        args += [f"%{q}%"] * 4
    if status in STATUSES:                               # same filter names as the darshan payment list
        sql += " AND s.status=?"
        args.append({"success": "confirmed", "pending": "pending_payment", "expired": "expired"}.get(status, "none"))
    if day:
        sql += " AND substr(COALESCE(s.paid_at, s.created_at),1,10)=?"
        args.append(day)
    return db.execute(sql + " ORDER BY s.id DESC", args).fetchall()


def csv_cell(v):
    """Stop a devotee's name from running as a spreadsheet formula."""
    s = "" if v is None else str(v)
    return "'" + s if s.startswith(("=", "+", "-", "@", "\t", "\r")) else s
