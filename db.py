"""SQLite helpers: connection, schema creation and demo staff accounts."""
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from flask import current_app, g
from werkzeug.security import generate_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))


def connect(path):
    # isolation_level=None -> autocommit; we open explicit transactions where needed.
    conn = sqlite3.connect(path, isolation_level=None, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@contextmanager
def transaction(db):
    """BEGIN IMMEDIATE takes the write lock up front, so two people can never
    both pass the 'is there room?' check for the last seat."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def init_db(path, now: datetime, admin=None, staff=None):
    """Create tables (safe to run repeatedly) and make sure the two staff accounts exist."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    conn = connect(path)
    try:
        with open(os.path.join(BASE, "schema.sql"), encoding="utf-8") as f:
            conn.executescript(f.read())
        # Databases created before the four-checkpoint upgrade: add the two new booking columns in place.
        have = {r["name"] for r in conn.execute("PRAGMA table_info(bookings)")}
        if "annaprasadam" not in have:
            conn.execute("ALTER TABLE bookings ADD COLUMN annaprasadam INTEGER NOT NULL DEFAULT 0")
        if "prasadam_collected_at" not in have:
            conn.execute("ALTER TABLE bookings ADD COLUMN prasadam_collected_at TEXT")
        for col in ("released_at", "release_reason"):          # no-show release (added later)
            if col not in have:
                conn.execute(f"ALTER TABLE bookings ADD COLUMN {col} TEXT")
        if "is_demo" not in {r["name"] for r in conn.execute("PRAGMA table_info(users)")}:     # demonstration-data flag (added later)
            conn.execute("ALTER TABLE users ADD COLUMN is_demo INTEGER NOT NULL DEFAULT 0")
        if "method" not in {r["name"] for r in conn.execute("PRAGMA table_info(payments)")}:   # payment method (added later)
            conn.execute("ALTER TABLE payments ADD COLUMN method TEXT")
        for acct, role in ((admin, "admin"), (staff, "staff")):
            if not acct:
                continue
            email, password, name = acct
            exists = conn.execute("SELECT 1 FROM users WHERE email = ?", (email.lower(),)).fetchone()
            if not exists:
                conn.execute(
                    "INSERT INTO users (name, email, password_hash, role, created_at) VALUES (?,?,?,?,?)",
                    (name, email.lower(), generate_password_hash(password), role, now.strftime("%Y-%m-%d %H:%M:%S")),
                )
    finally:
        conn.close()
