# DevaDarshan

Temple crowd management mini-project for **Sri Banashankari Amma Temple, Banashankari, Bengaluru**.
Built with Python, Flask, SQLite, HTML, CSS and JavaScript.

> **Please read:** this is a student/demo project. It is **not** run by or affiliated with the temple.
> Payments are **simulated** (no real money, no card details, not an official temple fee).
> There is **no official live crowd data or API** for this temple, so every crowd level in the app is a
> **system estimate** from weekday, time slot, known festival dates, and the bookings and check-ins recorded *in this app*.
> Walk-in devotees are not counted. The app starts with an empty database: there is no sample or fake attendance data stored. (The ML forecast bootstraps from clearly labelled *simulated* days generated in memory; see the ML section.)

## What it does

| Page | URL | Who |
|---|---|---|
| Temple information, today's estimate, festivals, sources | `/` | everyone |
| Crowd forecast (14 days, calmer-slot suggestions) | `/forecast` | everyone |
| Panchang: calendar, daily Panchang, timings, crowd insight | `/panchang` | everyone |
| Live crowd by temple zone (auto-refreshing) | `/live` | everyone |
| Zone dashboard: cards, charts, alerts, entry control | `/admin/zones` | staff view, admin controls |
| Register / log in | `/register`, `/login` | everyone |
| Book a slot | `/book` | devotees |
| Demo payment | `/pay/<id>` | owner of the booking |
| QR ticket | `/ticket/<id>` | owner (and staff) |
| My bookings, cancellation | `/dashboard` | devotees |
| QR verification and check-in | `/admin/verify` | staff and admin |
| Admin dashboard | `/admin` | admin only |

Key behaviour:
- **Capacity is enforced** inside a database transaction (`BEGIN IMMEDIATE`), so two people cannot take the last places.
  Unpaid bookings hold their places for 10 minutes, then expire. Capacity is a demo setting (60 visitors per slot), not the temple's real figure.
- **Demo payment:** shows a clearly labelled demo amount (₹50 per visitor). *Pay Demo Amount* stores a made-up reference (`DEMO-YYYYMMDD-XXXXXXXX`) in SQLite, confirms the booking and unlocks the QR ticket.
- **QR tickets:** every confirmed booking gets a unique random token, encoded as `DEVADARSHAN:<token>`. Staff scanning is checked **against the database**:
  `VALID`, `CANCELLED`, `UNPAID` (includes expired holds), `ALREADY_USED`, `WRONG_DATE` or `INVALID`.
  Check-in works once per ticket (a `UNIQUE` constraint on `checkins.booking_id` guarantees it) and is recorded with the staff member and time.
  A ticket can only be checked in on its own date.
- **Crowd estimate:** score = weekday + time of day + festival + how full the slot is. 3 or less = Low, 4 to 6 = Moderate, 7 or more = High.
  Only the "Tuesday, Friday and Sunday are busier" pattern comes from public sources. All other weights are simple rules of thumb you can change in `crowd.py`.
- **Security basics:** hashed passwords, CSRF tokens on every POST, role checks, safe redirects, escaped output, login throttling.

## Run it on Windows (VS Code)

1. Install **Python 3.11 or newer** from python.org. Tick **"Add python.exe to PATH"** in the installer.
2. Unzip this project, then in VS Code choose **File > Open Folder** and pick the `devadarshan` folder.
3. Open a terminal in VS Code (**Terminal > New Terminal**, PowerShell) and run:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python init_db.py
python app.py
```

If PowerShell says scripts are disabled, run `Set-ExecutionPolicy -Scope Process Bypass` and activate again.
Then open **http://127.0.0.1:5000**. (`python init_db.py` is optional: `app.py` creates the database on first start.)

### Demo staff accounts (local use only)

| Role | Email | Password |
|---|---|---|
| Admin | `admin@devadarshan.local` | `Admin@12345` |
| Staff | `staff@devadarshan.local` | `Staff@12345` |

Devotees register themselves. Change the staff accounts with the environment variables `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `STAFF_EMAIL`, `STAFF_PASSWORD`
(they are applied when the database is first created; delete `instance\devadarshan.db` to start fresh).

### Try the whole flow

1. Register a devotee, open **Book darshan**, pick a slot and press *Continue to demo payment*, then *Pay Demo Amount*.
2. Your QR ticket appears. Copy the code under the QR.
3. Open a private window, log in as **staff**, go to **Verify tickets**, paste the code (or scan the QR with the camera) and press *Check in visitors*.
4. Scan again: it now says **Already used**. Log in as **admin** to see the booking, demo payment and check-in.

To test a ticket for *today*, book a slot that has not ended yet. Tickets for other dates show "Valid, but not for today".

### Camera scanning

- The scanner uses the browser's built-in `BarcodeDetector` when available, otherwise it loads the small `jsQR` library from a CDN (needs internet).
- Browsers only allow the camera on **`http://localhost` or HTTPS**. To scan from a phone you need HTTPS (for example the Render deployment).
- If the camera is blocked or unsupported, use **Manual entry**: it uses the same backend check.

### Run the tests

```powershell
python -m unittest discover -s tests -v
```

The tests use a temporary database, a fake clock and a local mock of the Panchang API (placeholder values, never shown to users). They cover registration → booking → demo payment → QR → staff verification → check-in,
plus capacity, cancellation, expiry, access control, CSRF and crowd rules, the zone system (movements, capacity, alerts, entry modes, permissions), the Panchang integration (request format, parsing, caching, failures and fallback, insight rules, calendar), and the local calculation against published Bengaluru values.

## Zone-based crowd management

The temple is divided into five zones along the visitor route: **Main Entrance → Queue Area → Darshan Area → Annaprasadam Area → Main Exit**.
The app tracks how many devotees are in each zone, shows capacity, occupancy and % full, raises alerts, lets the admin control entry, and recommends how to redirect crowds.

**How occupancy is produced (verified QR checkpoint scans).** Staff open **Verify tickets**, pick the **checkpoint** they are standing at, and scan each group's ticket QR.
The server verifies the booking (confirmed, paid, checked in, right day, right order, not a duplicate, zone has room) and moves the *whole group* from its previous zone to the new one.
The Main Entrance checkpoint is the original check-in, so existing check-in behaviour is unchanged. A sixth checkpoint, **Leave temple**, takes a group out of the counts.

| Rule | What happens |
|---|---|
| Duplicate scan at the same checkpoint | Refused ("Duplicate scan"); a database `UNIQUE (booking, zone)` also blocks it if two staff scan at once |
| Going backwards, or not checked in yet, or already left | Refused with a clear message |
| Zone would exceed its capacity | The movement is refused ("Zone is full"): the group is held where it is. A full Main Entrance also blocks check-in |
| Negative occupancy | Impossible: occupancy is the sum of the groups currently in each zone, not a counter |
| Skipping Annaprasadam | Allowed (darshan → exit) |

**Colour levels:** Green under 60% full, Orange 60% to 84%, Red 85% or more. **Alerts** open when a zone reaches 85% ("approaching capacity") or 100% ("at capacity"), and close by themselves when it drops.
**Recommendations** are plain rules (for example: Darshan Area is red → hold groups in the Queue Area, release in batches, move finished groups on to Annaprasadam or the exit) and name the zone with the most room.

**Entry control (admin):** applies to check-in at the Main Entrance; people already inside keep moving.
**Open** is normal. **Slow** admits only a set number of people per 5 minutes. **Delay** holds entry for 1 to 180 minutes, then reopens by itself. **Pause** stops entry until the admin reopens it. Staff see the mode and the admin's note when they scan.

**Pages.** `/live` (public) shows the zone cards, charts and tips for devotees, with no personal data. `/admin/zones` (staff and admin) adds alerts, recommendations for staff, the scan log, and, for admins only, entry control, capacity editing and a "clear everyone as departed" tool.
Both refresh every 10 seconds on their own and show when they last updated.

**Honest limits.**
- Counts cover **only ticket holders scanned by staff**. Walk-in devotees are not counted, so this is not official attendance. The pages say so.
- Zone capacities are **demo values** (150 / 400 / 250 / 200 / 150): set the real ones from the dashboard.
- Accuracy depends on staff scanning at **every** checkpoint. To stop missed exit scans from inflating counts, groups not scanned for **4 hours** stop counting, counts reset each day, and the admin can clear everyone at closing time.
- New database tables: `zones`, `zone_presence`, `zone_events`, `zone_alerts`, `entry_control` (created automatically on start; existing data is untouched).

**Demo without waiting for temple hours:** `python tests/run_demo_server.py` runs the app on a throw-away database with the clock set to 9:00 am IST.

## Four-checkpoint QR verification

One QR ticket (the one issued after booking) is scanned at four checkpoints. Staff pick the checkpoint in **Verify tickets**; the page always shows
**"Scanning at: Checkpoint N: ..."**. Devotees choose **Include Annaprasadam** on the booking page.

| # | Checkpoint | Result on success |
|---|---|---|
| 1 | Main Temple Entry | Check-in recorded with time, devotee ENTERED, Main Entrance count up |
| 2 | Annaprasadam Entry | Only if Annaprasadam was booked. INSIDE ANNAPRASADAM AREA, Annaprasadam count up |
| 3 | Annaprasadam Exit | Prasadam COLLECTED (time stored), LEFT ANNAPRASADAM AREA, Annaprasadam count down, group moves to the Main Exit zone |
| 4 | Main Temple Exit | EXITED, group removed from all counts, visit finished |

Rules: sequence is enforced; duplicate, invalid and out-of-order scans are rejected; exit before entry is rejected; Annaprasadam scans are rejected
(`NO_ANNAPRASADAM`) when it was not booked; a group that booked Annaprasadam cannot exit until checkpoints 2 and 3 are done (`ANNAPRASADAM_PENDING`);
groups without Annaprasadam go from 1 straight to 4. Counts change only after the server verifies the scan, inside one `BEGIN IMMEDIATE` transaction together with the scan log entry.

Every scan decision, successful or failed, is stored in the `scan_log` table (checkpoint, booking, result code, staff, time). The **ticket page** shows the visit status and all four checkpoints;
the **admin dashboard** has a *Visit checkpoints* table and a *Scan log*. Older databases are upgraded automatically (two new `bookings` columns and the `scan_log` table).
The optional Queue Area, Darshan Area and Main Exit area checkpoints from the zone system are still available in a separate group of the checkpoint list.

## Panchang (Bengaluru, IST)

The **Panchang** page (`/panchang`) has a festival calendar, a daily Panchang card (tithi, paksha, nakshatra, yoga, karana, lunar month,
sunrise, sunset), Abhijit Muhurta, Rahu Kalam, Yamagandam and Gulika Kalam, a crowd insight, and an expandable full view with
tithi, nakshatra, yoga and karana end times. A compact Panchang card also appears on the **Crowd forecast** and **Book darshan** pages
for the date you have selected. Picking a different date refreshes everything.

**Where the Panchang comes from (two sources, API first):**

1. **A real Panchang API**, [AstrologyAPI.com](https://astrologyapi.com) (`POST https://json.astrologyapi.com/v1/advanced_panchang/sunrise`), used whenever you have added credentials.
2. **Built-in local calculation** (`ephemeris.py`), used when no credentials are set or the API is down. It works out the Sun's and Moon's positions with standard astronomical
   series (Meeus, *Astronomical Algorithms*) and the Lahiri ayanamsa, then derives tithi, nakshatra, yoga, karana, lunar month, sunrise/sunset and the timings.
   It is real calculation, not stored data, and it works for **any date**, not just 2026. The page labels it "Calculated on this server".

**With no setup at all, the Panchang page works** using the local calculation. Adding API credentials is optional.

**How accurate is the local calculation?** I checked it against published Bengaluru Panchangs (Drik Panchang, VedicFeed, PanchangBodh) for 2, 5, 7, 8, 14 and 26 Nov 2026:
every tithi, nakshatra, yoga, karana and lunar month matched, end times were within 1 to 2 minutes (several exact), Rahu Kalam and Gulika Kalam matched to the minute, and sunrise/sunset
were within a minute. Different Panchang publishers themselves differ by a minute or two, and this was checked on a handful of dates, so for anything important (a puja time, say) confirm with the temple's priests or a Panchang you trust.
The checks are in `tests/test_ephemeris.py`.

### API configuration (optional)

1. Create an AstrologyAPI.com account and get your **User ID** and **API Key** (check their site for current plans and quotas).
2. Copy `.env.example` to `.env` and fill in:

```
ASTROLOGY_API_USER_ID=your-user-id
ASTROLOGY_API_KEY=your-api-key
```

   Or set them in the PowerShell window before `python app.py`:
   `$env:ASTROLOGY_API_USER_ID="..."; $env:ASTROLOGY_API_KEY="..."`

| Variable | Meaning | Default |
|---|---|---|
| `ASTROLOGY_API_USER_ID`, `ASTROLOGY_API_KEY` | HTTP Basic credentials | none (Panchang shows "not set up") |
| `ASTROLOGY_API_TOKEN` | Alternative: single access token, sent as `x-astrologyapi-key`. Use only if your dashboard issues one | none |
| `PANCHANG_LAT`, `PANCHANG_LON` | Location used for sunrise-based calculations | Bengaluru, 12.9716, 77.5946 |
| `ASTROLOGY_API_BASE` | API base URL | `https://json.astrologyapi.com/v1` |

IST (UTC+5:30) is always used. On Render, add the two credential variables in the dashboard (`render.yaml` already lists them).

### How it behaves

- **Caching:** each date's response is stored in SQLite (`panchang_cache`) for 30 days, so a date costs at most one API call. **Every new date a visitor opens costs one call**,
  so keep an eye on your plan's quota. Browsing calendar months costs nothing: festival marks come from `data/festivals.json`, not the API.
- **Failures:** if the API is not configured, fails or is rate-limited, the page falls back to the local calculation and says so. A failing date is not retried for 60 seconds,
  and an older cached API copy is preferred (and labelled) over a calculated one. Admins also see why the API was not used (for example a credentials problem).
  The *Try again* message appears only if the browser cannot reach your server at all.
- **Abuse guard:** each visitor can trigger 20 live (uncached) lookups per minute. Dates are limited to one year either side of today.
- **Tithi, nakshatra, yoga and karana** shown on the card are those prevailing at **sunrise**, with the time each **ends**. The API lists only that one element; the local calculation also lists
  every change until the next sunrise in the *Full Panchang details* section (for example "Chaturdashi until 11:28 am, then Amavasya").
  The lunar month shown is **Amanta** (used in Karnataka), with the Purnimanta name beside it. Moonrise, moonset and some extra items (disha shool, moon nivas) come only from the API.
- **Festivals:** from `data/festivals.json` (sourced, editable). **Tithi observances** (Purnima, Amavasya, Ekadashi, Ashtami) are worked out from the API's tithi.

### Panchang-based crowd insight

A short, plain explanation of how the date's occasion may affect footfall. It is **qualitative and does not change the existing crowd scores**,
so the forecast and bookings behave identically with or without the API. The rules (`insight.py`):

- Festivals raise the expectation by their level (from `data/festivals.json`).
- **Tuesday, Friday and Sunday** are the temple's busiest days because of its **Rahukala puja** (lamps in lemon-peel cups during Rahu Kalam). On those days the insight names
  the booking slots that overlap that day's Rahu Kalam. On other days Rahu Kalam is *not* expected to draw extra people.
- A notable tithi (Purnima, Amavasya, Ekadashi, Ashtami) may add a few devotees: described as a modest effect.
- Nakshatra, yoga, karana and Abhijit Muhurta are **not** used: no source links them to footfall. A favourable Panchang does not by itself mean a big crowd.

### Verify against the live API (please do this once)

The API integration was built and tested against the response format in AstrologyAPI's documentation, using a local mock server (`tests/mock_panchang.py`, placeholder values).
I could not call the live service from my environment, so **the live API's numbers are not verified**. If you add credentials:

1. Open `/panchang` and compare 2 or 3 dates with a Panchang you trust for Bengaluru (for example Drik Panchang or Prokerala).
2. Check that Rahu Kalam on a Tuesday is in the afternoon and on a Friday in the late morning, and that Abhijit Muhurta is near midday.
3. If the page says the service is unavailable, log in as admin and reload: the message includes the technical reason. A `check API credentials` message means the credentials or the auth style
   (User ID + API key versus access token) need changing.

## Project layout

```
app.py            Flask app: routes, validation, booking/payment/verification logic
db.py, schema.sql SQLite connection, transactions and tables
crowd.py          Rule-based crowd estimates, slot times, festival lookup
zones.py          Zone engine: occupancy, movements, capacity, alerts, entry control, recommendations
panchang.py       Panchang API client, parsing, SQLite cache, fallback logic, tithi observances
ephemeris.py      Local Panchang calculation (Sun/Moon positions, Lahiri), no API or data files needed
insight.py        Panchang-based crowd insight (qualitative, does not alter scores)
qr.py             QR code generator (inline SVG)
data/temple.json  Temple information and source links
data/festivals.json  Festival dates (edit to add or correct dates)
templates/        Jinja pages and partials
static/css, js, img   Stylesheet, scripts, original SVG artwork
tests/            End-to-end tests, Panchang tests, accuracy tests for the local calculation, mock Panchang API (placeholder values)
.env.example      Template for API credentials
render.yaml       Render blueprint
```

## Data sources

Temple details and festival dates come from public pages, listed on the home page and in `data/temple.json`
(Government of Karnataka temple portal, Karnataka Tourism, Wikipedia, Drik Panchang and others).
Sources disagree on some details (opening hours, founding year, whether a festival falls on the 21st or 22nd), so please confirm with the temple.
Festival dates in `data/festivals.json` run to January 2027: add later dates yourself.

## Temple photo (optional)

No photographs are bundled, because I could not verify image licences. The page uses original SVG artwork instead.
To use your own licensed photo, save it as `static/img/temple-hero.jpg`. The home page hero picks it up automatically.

## Put it on GitHub

```powershell
git init
git add .
git commit -m "DevaDarshan: temple crowd management mini-project"
git branch -M main
git remote add origin https://github.com/<your-username>/devadarshan.git
git push -u origin main
```

Create the empty `devadarshan` repository on github.com first. `.gitignore` keeps your database and secret key out of Git.

## Deploy on Render

1. Push the project to GitHub (above).
2. On render.com choose **New + > Blueprint**, connect the repository and apply `render.yaml`.
   (Or **New + > Web Service**: build `pip install -r requirements.txt`, start `gunicorn app:app --workers 1 --threads 4 --bind 0.0.0.0:$PORT`.)
3. Set `ADMIN_EMAIL`, `ADMIN_PASSWORD`, `STAFF_EMAIL`, `STAFF_PASSWORD` when asked. `SECRET_KEY` is generated for you.
   The app refuses to start on Render without them, so the demo passwords can never go live.
4. Open your `onrender.com` URL: it is HTTPS, so phone camera scanning works.

**Limitation:** Render's free plan has a temporary disk, so the SQLite database is wiped on every redeploy or restart.
That is fine for a demo. For lasting data, attach a Render persistent disk and set `DATABASE_PATH` to a file on it, or move to PostgreSQL.

## Known limits

- One in-memory login throttle per server process, no password reset, no email or SMS, no real payments by design.
- Walk-in crowd, real queue lengths and real capacity are unknown to the system.
- Slot capacity and the crowd weights are placeholders for you to tune.
- Local Panchang times can differ from printed Panchangs by a few minutes; the local calculation does not give moonrise/moonset. Festival dates in `data/festivals.json` run to January 2027 and need updating after that.

## Annaprasadam management (added)

Already in the project and unchanged: the booking checkbox (select or decline), the selection shown on the pay page, ticket and *My bookings*, the four QR checkpoints, the duplicate / out-of-order / not-booked checks, and the separate Annaprasadam-area occupancy and capacity on the zone dashboard.
New, at **Admin > Annaprasadam** (`/admin/prasadam`, staff can view, admins can edit):

- **Capacity per slot** (people who can reserve Annaprasadam) and **collection time per slot**. Booking with Annaprasadam is refused when a slot's capacity would be exceeded (checked inside the booking transaction, so no overbooking); the devotee can still book without it. Collection times are enforced at *Annaprasadam Entry* (`OUTSIDE_COLLECTION_TIME`); empty = no limit (the default, so nothing changes until you set one).
- **Statistics by slot and day:** reserved, collected, pending, inside the area now, % reserved. The area's own live occupancy is shown beside them.
- **Alerts** when a slot's reservations reach the admin-set level (default 85%) or are full, and when the Annaprasadam area itself is near capacity.
- Only confirmed, paid, checked-in bookings that chose Annaprasadam can collect. Released or cancelled tickets are refused.

## No-shows, automatic release and waiting list (added)

At **Admin > No-shows** (`/admin/noshow`):

- A confirmed booking that has not been checked in is **released** `grace period` minutes after its slot starts (or after it was confirmed, if later, so a late booking is not released at once). Default 30 minutes, set 5 to 180. Release runs when pages load and **before every ticket scan**, so a late arrival is refused consistently (`RELEASED`). A booking with a check-in is never released (the update itself re-checks this). Only slots that have not ended are released. The demo payment is not refunded for a no-show.
- Released and cancelled places are free **immediately** (availability is computed live) and offered to the **waiting list**.
- **Waiting list:** a *Join waiting list* button appears on full slots. Places are offered first come, first served to the next group that fits (a bigger group that does not fit is skipped, not dropped). An offer is held as an unpaid booking for the offer time (default 30 minutes), shown on *My bookings*; if it is not paid it expires and passes to the next person. There is no email or SMS, so devotees see offers on *My bookings*.
- **Trends and risk** use only real bookings and check-ins: no-show rate overall and by weekday, slot, group size and booking lead time. A per-booking estimate (average of the matching historical rates) appears only after 30 finished bookings. Nothing here is simulated.

## Machine-learning footfall forecast (added)

`ml_forecast.py` replaces the rule-based **day** forecast (the day chips and a new 14-day table on `/forecast`). The original per-slot estimate in `crowd.py` is kept: it still shows how full each slot is.

- **Model:** two ridge regressions written in plain Python (no new packages). Stage 1 uses weekday, festival level, Panchang tithi (Purnima, Amavasya, Ekadashi, Ashtami, from the local calculation) and season. Stage 2 adjusts for bookings ahead of or behind the usual booking pace for that many days ahead. A forecast is never below confirmed bookings minus the usual no-show share. Nakshatra, yoga and karana are not used (no evidence they matter). It predicts **ticket holders who enter**; walk-ins are not counted.
- **Output:** predicted visitors with a likely range, crowd category (under 40% of daily capacity Low, under 65% Moderate, else High), and how much each factor added.
- **Training data, stated honestly:** *Actual* = visitors checked in at the Main Entrance (exits scanned are recorded alongside). *Simulated* = computer-generated days built from assumptions written in `simulate_day()`. With no real days the model is trained **only on simulated data** and says so on every page. With some real days it is *mixed* (real days count 5x). From 60 real days it uses **real days only**. It retrains by itself as real days arrive.
- **Empty system:** with no bookings the next few days forecast near zero, because no ticket holders are coming yet.

## Forecast accuracy dashboard (added)

`/admin/forecast-accuracy` (staff and admin): predicted vs actual with daily, weekly and monthly tables, average error, accuracy %, bias, crowd-level hit rate, charts, and the factors (importance and per-input effect in visitors). Every forecast is logged (at most hourly) and compared with real entries once the day has passed, so **real comparisons build up on their own**. Actual and simulated records are separate tabs and every simulated row is hatched and tagged. Admins can load 60 days of **simulated demo history** to show the dashboard before real data exists, and remove it again; the accuracy it shows is flattering by construction and says nothing about the real temple.

New tables: `app_settings`, `prasadam_config`, `waitlist`, `attendance_history` (simulated only), `footfall_predictions`; new `bookings` columns `released_at`, `release_reason`. Older databases are upgraded automatically. New files: `prasadam.py`, `noshow.py`, `ml_forecast.py`, `extras.py` (routes), `tests/test_extras.py`.

## Part 4: Devotee safety and experience (features 9 and 10)

**New files:** `safety.py`, `safety_routes.py`, `notify.py`, templates `emergency*.html`, `notifications*.html`, `feedback*.html`, partials `emergency_panel/emergency_strip/notif_panel`, `static/js/safety.js`, `tests/test_safety.py`. Existing code was only touched additively (new tables in `schema.sql`, one call in `extras.py`, nav items in `base.html`, panels included in `dashboard.html`/`admin.html`/`ticket.html`, CSS appended).

### 9. Emergency assistance
* **Devotee dashboard** has a "Need help in the temple?" panel: Medical, Elderly, Lost child, General. The booking ID is recorded (chosen, or detected from today's booking) and the **current zone** comes from the live zone tracking (last QR scan). If either is unknown it is stored empty and shown as "not known"; nothing is guessed.
* **Staff and admin** see requests at `/admin/emergency` (also summarised on the admin dashboard) and set **PENDING / ASSIGNED / RESOLVED**, assign to a staff member and add notes. Every change is kept in `emergency_events` (full history, filterable).
* **Urgent alerts:** Medical and Lost child requests are urgent immediately; others after 5 minutes pending. Admins/staff get a red banner, a count in the nav, an in-app urgent notification and an auto-refreshing page.
* The devotee gets an in-app notification for each status change. This is a demo service: it does not call an ambulance or police (the page says to dial 112).

### 10. Notifications and feedback
* **In-app (always works):** bell/"Notifications" page, dashboard panel. Generated once each (deduplicated): booking confirmation, slot reminder (configurable lead time, plus day-before), queue position and estimated waiting time (from live zone presence; estimate = groups ahead x admin-set minutes per group), entry delay/slow/pause and "entry reopened" alerts (from the Zones entry control), admin schedule-change/delay announcements, no-show release, waiting-list offers, emergency status, post-darshan feedback prompt.
* **SMS / email are optional and honest.** They are sent only if a provider is configured through environment variables (see `.env.example`: a JSON SMS webhook and/or SMTP). Each attempt is logged in `notification_deliveries` as `sent`, `failed` (with reason), or **not sent**: `not_configured`, `disabled` (admin switch) or `no_contact`. With no provider, nothing is sent and the UI says so. Admin page: `/admin/notifications` (channel status, switches, reminder time, announcements, delivery log).
* **Feedback:** after a devotee has entered and left (or the slot has ended) they can rate overall, queue and facilities (1 to 5) with a comment, once per booking (`/feedback/<booking id>`). **Admin analytics** at `/admin/feedback`: totals, averages, distribution, by slot, daily trend, response rate, low ratings and comments, from real submissions only.
* Notifications are produced when the devotee's pages load (no background worker), so an SMS/email for an event goes out when that devotee next opens the app, or immediately for emergency updates and admin announcements.

Run the tests: `python -m unittest discover -s tests` (157 tests: 111 earlier + 46 new).

## Part 5 and 6: Complete admin dashboard and automatic demonstration data

**New files:** `admin_overview.py`, `overview_routes.py`, `demo.py`, `templates/partials/admin_overview.html`, `admin_demo_panel.html`, `static/js/admin_live.js`, `tests/test_demo.py`.
Existing code was touched only additively: `users.is_demo` column and `demo_rows` table (schema + migration), a short start-up hook in `create_app`, the DEMO guard in `notify.create`, and the "real attendance" queries in `ml_forecast.py` now ignore demo accounts (so demo records are never counted as real).

### 11. Admin dashboard (`/admin`)
A "Live overview" block at the top refreshes itself every 15 seconds (no reload; paused while the tab is hidden). It shows: registered devotees and total bookings (real vs demo), main-temple and Annaprasadam-area occupancy, zone-wise table with capacity and utilisation bars, crowd distribution, **Crowd Load Score** (this project's own 0 to 100 index: 60% fullest zone + 40% overall utilisation; the formula is shown on the card), gate-control status, entry and exit counts, Annaprasadam reservations and collections (today and last 7 days), live queue with positions and estimated waits, waiting list per slot, no-show statistics, emergency requests (urgent ones highlighted), predicted versus actual footfall with accuracy, daily / weekly / monthly analytics and feedback. All figures are queries over the app's tables; the existing sections follow below it unchanged.

### 12. Demonstration data
* **Automatic:** on the first start with an empty database the app loads about 40 demo devotees and about 2,000 bookings (14 past days of visits, no-shows, cancellations, expired holds, today's live scenario, 13 future days at different crowd levels, two full slots with a waiting list), with consistent payments, check-ins, zone events, scan log, prasadam collections, zone occupancy, queue, emergencies, 400+ ratings, notifications and 60 days of simulated attendance with prediction records. It takes about one second. A fixed random seed makes it reproducible.
* **Separate and labelled:** demo accounts have `is_demo = 1` and "(DEMO)" in their names; the admin dashboard shows a DEMO DATA panel and pages that show live figures show a banner. Demo footfall history goes through the existing SIMULATED mechanism and is labelled simulated. Demo accounts never receive SMS or email.
* **Safe reset / reseed:** the admin dashboard has "Reseed demo data" and "Remove demo data". They delete only rows belonging to demo accounts (plus the few listed in `demo_rows`); genuine users, bookings, slots and settings are never touched (covered by tests). After "Remove", the data is not reloaded automatically. On a new day the demo rows are rebuilt at start-up so "today" stays current.
* **Switches:** `DEVADARSHAN_DEMO_DATA=0` turns auto-seeding off, `=1` forces it on. It is off by default on Render and in the test suite, and never runs automatically when real devotees already exist (use the admin button).
* **Demo logins:** `demo.devotee01@demo.devadarshan.local` ... with password `Demo@12345` (devotees only; demo staff cannot log in).
* **Things to know:** the live "today" scenario is anchored to the clock when it is loaded; it shows low, moderate and high zones and is deliberately left just below a full Main Entrance so you can still scan real tickets on top of it. Overcrowding is shown by full slots, the waiting list and historic full alerts (lower a zone capacity on the Zones page to create live overcrowding). Demo bookings use up to 90% of some future slots, and one slot on each of two days is full; remove the demo data to free them.

Run the tests: `python -m unittest discover -s tests` (183 tests).


## Admin dashboard: today at a glance and booking management

* **Today at a glance** (top of `/admin`, refreshed every 15 s with the rest of the overview): Total Bookings Today (today's slots, confirmed or pending; cancelled/expired are shown separately), People Checked In Today, Pending Bookings, Today's Total Collection (simulated payments only), Active Emergencies, Annaprasadam Meals Served Today. Each shows how many are real and how many are DEMO. Recent bookings, recent payments and quick-action buttons sit beneath.
* **Booking management** (`/admin/bookings`, admins only): search by booking ID, devotee name, email or transaction ID; filter by darshan date, status (confirmed, pending, completed, cancelled, no-show, expired) and real/demo; 25 per page. "Completed" means the group has left the temple (exit scan).
* **Booking details** (`/admin/bookings/<id>`): devotee, visitors, slot, payment and transaction ID, QR ticket and its content, visit progress, slot occupancy and a history built from the records plus administrator actions (table `booking_events`).
* **Admin cancel**: reason required (3 to 200 characters); refused if already closed, already checked in or the slot has ended. It frees the places (occupancy counts only confirmed and pending bookings), offers them to the waiting list, marks a paid demo payment refunded (no real money), notifies the devotee in-app and records the action, all in one transaction.
* Code: `bookings_admin.py`, `bookings_routes.py`, tests in `tests/test_admin_bookings.py`.

## Homepage, seva catalogue and checkout update

- Homepage: "Temple at a glance", a public seva catalogue, and "Today's Crowd Outlook" beside Upcoming Festivals.
- Seva data is in `data/sevas.json` (names and prices: Karnataka HRCE listing). `"online": true` shows a **Book Seva**
  button; it is set for the sevas listed on banashankaritemple.com. Descriptions are general explanations: confirm them with the temple.
- Darshan and seva use the same simulated payment window. Tick "make this payment fail" to demonstrate a failure.
- Seva bookings are stored in `seva_bookings` and never use darshan slot capacity. `payments.method` was added.
  Both are applied to an existing database automatically at start-up.
