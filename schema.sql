PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  name          TEXT NOT NULL,
  email         TEXT NOT NULL UNIQUE,
  phone         TEXT,
  password_hash TEXT NOT NULL,
  role          TEXT NOT NULL DEFAULT 'devotee' CHECK (role IN ('devotee','staff','admin')),
  created_at    TEXT NOT NULL,
  is_demo       INTEGER NOT NULL DEFAULT 0             -- 1 = seeded demonstration account (see demo.py)
);

CREATE TABLE IF NOT EXISTS slots (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  slot_date  TEXT NOT NULL,            -- YYYY-MM-DD (IST)
  start_time TEXT NOT NULL,            -- HH:MM
  end_time   TEXT NOT NULL,            -- HH:MM
  capacity   INTEGER NOT NULL CHECK (capacity > 0),   -- visitors (demo capacity)
  UNIQUE (slot_date, start_time)
);

CREATE TABLE IF NOT EXISTS bookings (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id      INTEGER NOT NULL REFERENCES users(id),
  slot_id      INTEGER NOT NULL REFERENCES slots(id),
  visitors     INTEGER NOT NULL CHECK (visitors BETWEEN 1 AND 6),
  status       TEXT NOT NULL CHECK (status IN ('pending_payment','confirmed','cancelled','expired')),
  token        TEXT NOT NULL UNIQUE,   -- secret value encoded in the QR code
  created_at   TEXT NOT NULL,
  confirmed_at TEXT,
  cancelled_at TEXT,
  annaprasadam INTEGER NOT NULL DEFAULT 0 CHECK (annaprasadam IN (0,1)),   -- devotee chose Annaprasadam when booking
  prasadam_collected_at TEXT,                                             -- set at Checkpoint 3 (Annaprasadam exit)
  released_at  TEXT,                                                      -- set when a no-show booking is released after the grace period
  release_reason TEXT                                                     -- 'no_show' (status is then 'cancelled')
);
CREATE INDEX IF NOT EXISTS idx_bookings_slot ON bookings(slot_id, status);
CREATE INDEX IF NOT EXISTS idx_bookings_user ON bookings(user_id);

CREATE TABLE IF NOT EXISTS payments (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id INTEGER NOT NULL UNIQUE REFERENCES bookings(id),
  amount_inr INTEGER NOT NULL,                -- DEMO amount, not a real fee
  status     TEXT NOT NULL CHECK (status IN ('pending','success','refunded_demo','expired')),
  txn_ref    TEXT UNIQUE,                     -- simulated reference, set on success
  is_demo    INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  paid_at    TEXT,
  method     TEXT                              -- simulated payment method chosen at checkout
);

CREATE TABLE IF NOT EXISTS checkins (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id    INTEGER NOT NULL UNIQUE REFERENCES bookings(id),  -- UNIQUE = one entry per ticket
  staff_id      INTEGER NOT NULL REFERENCES users(id),
  checked_in_at TEXT NOT NULL
);

-- Panchang responses are cached so each date costs at most one API call.
CREATE TABLE IF NOT EXISTS panchang_cache (
  cache_key  TEXT PRIMARY KEY,         -- provider | lat,lon | date
  day        TEXT NOT NULL,            -- YYYY-MM-DD
  payload    TEXT NOT NULL,            -- raw JSON exactly as returned by the API
  fetched_at TEXT NOT NULL
);

-- ---------- Zone-based crowd management (added) ----------
CREATE TABLE IF NOT EXISTS zones (
  zone_key   TEXT PRIMARY KEY,
  name       TEXT NOT NULL,
  position   INTEGER NOT NULL,                 -- order along the visitor route
  capacity   INTEGER NOT NULL CHECK (capacity > 0)   -- people; demo values, editable by the admin
);

-- one row per booking: where its group is now ('departed' once it has left)
CREATE TABLE IF NOT EXISTS zone_presence (
  booking_id INTEGER PRIMARY KEY REFERENCES bookings(id),
  zone_key   TEXT NOT NULL,
  visitors   INTEGER NOT NULL CHECK (visitors > 0),
  since      TEXT NOT NULL,
  visit_day  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_presence_zone ON zone_presence(zone_key, visit_day);

-- audit log of every verified checkpoint scan. UNIQUE = a group enters each zone at most once.
CREATE TABLE IF NOT EXISTS zone_events (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id INTEGER NOT NULL REFERENCES bookings(id),
  from_zone  TEXT,
  to_zone    TEXT NOT NULL,
  visitors   INTEGER NOT NULL,
  staff_id   INTEGER NOT NULL REFERENCES users(id),
  created_at TEXT NOT NULL,
  note       TEXT,
  UNIQUE (booking_id, to_zone)
);
CREATE INDEX IF NOT EXISTS idx_events_time ON zone_events(created_at);

CREATE TABLE IF NOT EXISTS zone_alerts (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  zone_key    TEXT NOT NULL,
  level       TEXT NOT NULL CHECK (level IN ('approaching','full')),
  message     TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  resolved_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_alert_open ON zone_alerts(zone_key, level) WHERE resolved_at IS NULL;

-- single-row control for temple entry: open / slow / delay / pause
CREATE TABLE IF NOT EXISTS entry_control (
  id          INTEGER PRIMARY KEY CHECK (id = 1),
  mode        TEXT NOT NULL DEFAULT 'open' CHECK (mode IN ('open','slow','delay','pause')),
  slow_limit  INTEGER NOT NULL DEFAULT 30,     -- people admitted per 5 minutes while slowed
  delay_until TEXT,                            -- when a DELAY ends and entry reopens by itself
  note        TEXT,
  updated_by  INTEGER REFERENCES users(id),
  updated_at  TEXT
);

-- ---------- Four-checkpoint QR verification (added) ----------
-- Every scan attempt that reaches the server's decision step, successful or failed, with the checkpoint and time.
CREATE TABLE IF NOT EXISTS scan_log (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id INTEGER REFERENCES bookings(id),   -- NULL when the code matched no booking
  checkpoint TEXT NOT NULL,
  success    INTEGER NOT NULL CHECK (success IN (0,1)),
  code       TEXT NOT NULL,                     -- e.g. CHECKED_IN, MOVED, DUPLICATE, WRONG_ORDER, NO_ANNAPRASADAM
  message    TEXT,
  staff_id   INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scanlog_booking ON scan_log(booking_id, id);

-- ---------- Annaprasadam management, no-show release, waiting list, ML forecast (added) ----------
-- small key/value store for admin settings (grace period, offer time, alert level)
CREATE TABLE IF NOT EXISTS app_settings (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- Annaprasadam capacity and collection timings per booking-slot time (applies to every date)
CREATE TABLE IF NOT EXISTS prasadam_config (
  slot_start    TEXT PRIMARY KEY,                       -- slot start 'HH:MM'
  capacity      INTEGER NOT NULL CHECK (capacity >= 0), -- people who can reserve Annaprasadam in this slot
  collect_from  TEXT,                                   -- 'HH:MM', NULL = no limit
  collect_until TEXT                                    -- 'HH:MM', NULL = no limit
);

-- waiting list for full slots. 'offered' = places are held (a pending_payment booking exists) until offer_expires_at
CREATE TABLE IF NOT EXISTS waitlist (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id          INTEGER NOT NULL REFERENCES users(id),
  slot_id          INTEGER NOT NULL REFERENCES slots(id),
  visitors         INTEGER NOT NULL CHECK (visitors BETWEEN 1 AND 6),
  annaprasadam     INTEGER NOT NULL DEFAULT 0 CHECK (annaprasadam IN (0,1)),
  status           TEXT NOT NULL CHECK (status IN ('waiting','offered','confirmed','expired','left')),
  created_at       TEXT NOT NULL,
  offered_at       TEXT,
  offer_expires_at TEXT,
  booking_id       INTEGER REFERENCES bookings(id)
);
CREATE INDEX IF NOT EXISTS idx_waitlist_slot ON waitlist(slot_id, status, id);
CREATE INDEX IF NOT EXISTS idx_waitlist_user ON waitlist(user_id, status);

-- SIMULATED attendance used only to demonstrate the accuracy dashboard. Real attendance is never copied here:
-- it is always read live from checkins / zone_events.
CREATE TABLE IF NOT EXISTS attendance_history (
  day        TEXT PRIMARY KEY,
  entries    INTEGER NOT NULL,
  exits      INTEGER NOT NULL,
  booked     INTEGER NOT NULL,
  source     TEXT NOT NULL CHECK (source IN ('simulated')),
  created_at TEXT NOT NULL
);

-- every footfall forecast the system made (so it can be compared with what really happened later)
CREATE TABLE IF NOT EXISTS footfall_predictions (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  target_day TEXT NOT NULL,
  made_on    TEXT NOT NULL,
  lead_days  INTEGER NOT NULL,
  predicted  REAL NOT NULL,
  low        REAL NOT NULL,
  high       REAL NOT NULL,
  category   TEXT NOT NULL,
  data_mode  TEXT NOT NULL CHECK (data_mode IN ('simulated','mixed','actual')),   -- what the model was trained on
  simulated  INTEGER NOT NULL DEFAULT 0 CHECK (simulated IN (0,1)),             -- 1 = demonstration record, not a live forecast
  created_at TEXT NOT NULL,
  UNIQUE (target_day, made_on, simulated)
);
CREATE INDEX IF NOT EXISTS idx_fp_target ON footfall_predictions(target_day);

-- ---------------------------------------------------------------- devotee safety and experience (added)
-- Emergency assistance requests raised from the devotee dashboard, and the history of every status change.
CREATE TABLE IF NOT EXISTS emergency_requests (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id       INTEGER NOT NULL REFERENCES users(id),
  booking_id    INTEGER REFERENCES bookings(id),            -- recorded when a booking is known
  kind          TEXT NOT NULL CHECK (kind IN ('medical','elderly','lost_child','general')),
  zone_key      TEXT,                                       -- current zone from the zone tracking, when the group is inside
  location_note TEXT,                                       -- where the devotee says they are (free text)
  note          TEXT,
  status        TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING','ASSIGNED','RESOLVED')),
  assigned_to   INTEGER REFERENCES users(id),
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL,
  assigned_at   TEXT,
  resolved_at   TEXT,
  resolution_note TEXT
);
CREATE INDEX IF NOT EXISTS idx_emerg_status ON emergency_requests(status, created_at);
CREATE INDEX IF NOT EXISTS idx_emerg_user ON emergency_requests(user_id);

CREATE TABLE IF NOT EXISTS emergency_events (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  request_id INTEGER NOT NULL REFERENCES emergency_requests(id),
  status     TEXT NOT NULL,
  by_user    INTEGER REFERENCES users(id),
  note       TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_emerg_events ON emergency_events(request_id, id);

-- In-app notifications (always stored; this is the channel that always works).
CREATE TABLE IF NOT EXISTS notifications (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id     INTEGER NOT NULL REFERENCES users(id),
  kind        TEXT NOT NULL,       -- booking_confirmed, reminder, queue, entry_delay, entry_open, schedule_change, emergency, released, waitlist, feedback
  severity    TEXT NOT NULL DEFAULT 'info' CHECK (severity IN ('info','success','warning','urgent')),
  title       TEXT NOT NULL,
  body        TEXT NOT NULL,
  booking_id  INTEGER REFERENCES bookings(id),
  link        TEXT,
  dedupe_key  TEXT,                -- the same event is never notified twice
  created_at  TEXT NOT NULL,
  read_at     TEXT,
  UNIQUE (user_id, dedupe_key)
);
CREATE INDEX IF NOT EXISTS idx_notif_user ON notifications(user_id, read_at, id);

-- What happened on the optional SMS / email channels. 'not_configured' / 'disabled' / 'no_contact' mean NOTHING was sent.
CREATE TABLE IF NOT EXISTS notification_deliveries (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  notification_id INTEGER NOT NULL REFERENCES notifications(id),
  channel         TEXT NOT NULL CHECK (channel IN ('sms','email')),
  status          TEXT NOT NULL CHECK (status IN ('queued','sent','failed','not_configured','disabled','no_contact')),
  detail          TEXT,
  created_at      TEXT NOT NULL,
  attempted_at    TEXT,
  UNIQUE (notification_id, channel)
);
CREATE INDEX IF NOT EXISTS idx_deliv_status ON notification_deliveries(status);

-- Admin announcements (entry delay / schedule change) and who they reached.
CREATE TABLE IF NOT EXISTS announcements (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  kind       TEXT NOT NULL,
  title      TEXT NOT NULL,
  body       TEXT NOT NULL,
  slot_date  TEXT,
  slot_start TEXT,
  recipients INTEGER NOT NULL DEFAULT 0,
  created_by INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL
);

-- Post-darshan rating and feedback: one per booking.
CREATE TABLE IF NOT EXISTS feedback (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id     INTEGER NOT NULL UNIQUE REFERENCES bookings(id),
  user_id        INTEGER NOT NULL REFERENCES users(id),
  rating         INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
  queue_rating   INTEGER CHECK (queue_rating BETWEEN 1 AND 5),
  facilities_rating INTEGER CHECK (facilities_rating BETWEEN 1 AND 5),
  comment        TEXT,
  created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedback_created ON feedback(created_at);

-- Rows created by the demonstration-data seeder that are not reachable through a demo user (e.g. historic zone alerts).
-- Only these and the rows of is_demo users are ever removed by a demo reset.
CREATE TABLE IF NOT EXISTS demo_rows (
  tbl    TEXT NOT NULL,
  row_id INTEGER NOT NULL,
  PRIMARY KEY (tbl, row_id)
);

-- Booking history entries written by administrators (cancellations with their reason). Everything else in a booking's
-- history is derived from the booking, payment, check-in and zone records themselves.
CREATE TABLE IF NOT EXISTS booking_events (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id INTEGER NOT NULL REFERENCES bookings(id),
  event      TEXT NOT NULL,
  by_user    INTEGER REFERENCES users(id),
  note       TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_booking_events ON booking_events(booking_id, id);

-- ---------------------------------------------------------------- seva bookings (added)
-- Separate from darshan bookings: a seva never uses darshan slot capacity and never issues an entry ticket.
CREATE TABLE IF NOT EXISTS seva_bookings (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id      INTEGER NOT NULL REFERENCES users(id),
  seva_key     TEXT NOT NULL,
  seva_name    TEXT NOT NULL,
  amount_inr   INTEGER NOT NULL,              -- published price at the time of booking (payment is simulated)
  devotee_name TEXT NOT NULL,
  phone        TEXT NOT NULL,
  gotra        TEXT,
  seva_date    TEXT NOT NULL,
  status       TEXT NOT NULL CHECK (status IN ('pending_payment','confirmed','cancelled','expired')),
  pay_method   TEXT,
  txn_ref      TEXT UNIQUE,
  created_at   TEXT NOT NULL,
  paid_at      TEXT
);
-- one live booking per devotee, seva and date: stops double submissions and double payments
CREATE UNIQUE INDEX IF NOT EXISTS idx_seva_live ON seva_bookings(user_id, seva_key, seva_date, lower(devotee_name))
  WHERE status IN ('pending_payment','confirmed');
