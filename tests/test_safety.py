"""Tests for devotee safety and experience: emergency assistance, notifications (in-app + honest SMS/email) and feedback.
Run from the project folder:   python -m unittest discover -s tests -v"""
import os
import sys
import unittest
from datetime import timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_workflow as tw       # noqa: E402
from test_checkpoints import CP  # noqa: E402
import notify                    # noqa: E402
import safety                    # noqa: E402

E, Q, X = "entrance", "queue", "departed"
NO_PROVIDER = {"DEVADARSHAN_SMS_WEBHOOK_URL": "", "DEVADARSHAN_SMTP_HOST": "", "DEVADARSHAN_SMTP_FROM": ""}


class S(CP):
    def setUp(self):
        super().setUp()
        p = mock.patch.dict(os.environ, NO_PROVIDER)
        p.start()
        self.addCleanup(p.stop)

    def rows(self, sql, *a):
        with self.db() as db:
            return [dict(r) for r in db.execute(sql, a).fetchall()]

    def notes(self, kind=None, bid=None):
        sql, a = "SELECT * FROM notifications WHERE 1=1", []
        if kind:
            sql += " AND kind=?"; a.append(kind)
        if bid:
            sql += " AND booking_id=?"; a.append(bid)
        return self.rows(sql + " ORDER BY id", *a)

    def ask(self, c, kind="medical", **kw):
        data = {"kind": kind, **kw}
        return self.post(c, "/emergency/request", data)

    def reqs(self):
        return self.rows("SELECT * FROM emergency_requests ORDER BY id")

    def set_status(self, s, rid, status, **kw):
        return self.post(s, f"/admin/emergency/{rid}/status", {"status": status, **kw})


class EmergencyTests(S):
    def test_dashboard_shows_the_option_with_four_types(self):
        c, _, _ = self.group()
        page = c.get("/dashboard").get_data(as_text=True)
        for label in ("Medical assistance", "Elderly assistance", "Lost child assistance", "General assistance"):
            self.assertIn(label, page)
        self.assertIn("/emergency/request", page)

    def test_booking_and_zone_recorded_when_inside_the_temple(self):
        c, tok, bid = self.group(anna=False)
        s = self.staff()
        self.code(s, tok, E)
        self.code(s, tok, Q)
        self.ask(c, "medical", note="Feeling dizzy")
        r = self.reqs()[0]
        self.assertEqual((r["booking_id"], r["zone_key"], r["status"], r["kind"]), (bid, "queue", "PENDING", "medical"))

    def test_zone_left_empty_when_not_known(self):
        c = self.register("No Booking", "nb@example.com")
        self.ask(c, "general", note="Where is the cloakroom?")
        r = self.reqs()[0]
        self.assertIsNone(r["booking_id"])
        self.assertIsNone(r["zone_key"])
        self.assertIn("not known", c.get("/emergency").get_data(as_text=True))

    def test_booking_known_but_not_scanned_in_has_no_zone(self):
        c, _, bid = self.group()
        self.ask(c, "elderly")
        r = self.reqs()[0]
        self.assertEqual(r["booking_id"], bid)
        self.assertIsNone(r["zone_key"])

    def test_cannot_attach_someone_elses_booking(self):
        c1, _, b1 = self.group()
        c2 = self.register("Other", "other@example.com")
        self.ask(c2, "general", booking_id=b1)
        self.assertEqual(self.reqs(), [])

    def test_lost_child_needs_details_and_types_are_validated(self):
        c = self.register("Pooja", "p@example.com")
        self.ask(c, "lost_child")
        self.assertEqual(self.reqs(), [])
        self.ask(c, "lost_child", note="Ravi, 6, red shirt")
        self.ask(c, "volcano")
        self.assertEqual([r["kind"] for r in self.reqs()], ["lost_child"])

    def test_no_duplicate_open_request_of_the_same_type(self):
        c = self.register("Dev", "d@example.com")
        self.ask(c, "medical")
        self.ask(c, "medical")
        self.assertEqual(len(self.reqs()), 1)
        self.ask(c, "general")
        self.assertEqual(len(self.reqs()), 2)

    def test_shown_on_admin_dashboard_and_emergency_page(self):
        c, tok, bid = self.group(anna=False)
        self.code(self.staff(), tok, E)
        self.ask(c, "medical", note="chest pain")
        a = self.admin()
        dash = a.get("/admin").get_data(as_text=True)
        self.assertIn("Emergency requests:", dash)
        self.assertIn("1 URGENT", dash)
        page = a.get("/admin/emergency").get_data(as_text=True)
        for text in ("Medical assistance", "chest pain", f"#{bid}", "Main Entrance", "URGENT"):
            self.assertIn(text, page)
        self.assertIn("emg-banner", a.get("/zones" if False else "/admin/zones").get_data(as_text=True))

    def test_status_workflow_history_and_devotee_updates(self):
        c, _, _ = self.group()
        self.ask(c, "elderly", note="needs a wheelchair")
        s, rid = self.staff(), 1
        self.set_status(s, rid, "ASSIGNED", assignee=2, note="Wheelchair on the way")
        r = self.reqs()[0]
        self.assertEqual((r["status"], r["assigned_to"]), ("ASSIGNED", 2))
        self.set_status(s, rid, "RESOLVED", note="Seated near darshan hall")
        r = self.reqs()[0]
        self.assertEqual(r["status"], "RESOLVED")
        self.assertIsNotNone(r["resolved_at"])
        self.set_status(s, rid, "PENDING")
        self.assertEqual(self.reqs()[0]["status"], "PENDING")
        self.assertEqual([e["status"] for e in self.rows("SELECT status FROM emergency_events ORDER BY id")],
                         ["PENDING", "ASSIGNED", "RESOLVED", "PENDING"])
        titles = [n["title"] for n in self.notes("emergency") if n["user_id"] == self.rows("SELECT user_id FROM emergency_requests")[0]["user_id"]]
        self.assertEqual(titles, ["We received your request", "Help is on the way", "Your request is resolved", "Your request is pending again"])
        page = c.get("/emergency").get_data(as_text=True)
        self.assertIn("Wheelchair on the way", page)
        self.assertIn("Entrance Staff", page)

    def test_history_page_filters(self):
        c = self.register("Hari", "h@example.com")
        self.ask(c, "general")
        self.ask(c, "medical")
        self.set_status(self.admin(), 1, "RESOLVED")
        a = self.admin()
        body = a.get("/admin/emergency?status=RESOLVED").get_data(as_text=True)
        hist = body.split("Request history")[1]
        self.assertIn("General assistance", hist)
        self.assertNotIn("Medical assistance</td>", hist)

    def test_urgency_rules(self):
        c = self.register("Uma", "u@example.com")
        self.ask(c, "general")
        with self.db() as db:
            self.assertEqual(safety.counts(db, tw.START)["urgent"], 0)
            self.assertEqual(safety.counts(db, tw.START + timedelta(minutes=6))["urgent"], 1)
        self.ask(c, "lost_child", note="Mira, 4, blue frock")
        with self.db() as db:
            self.assertEqual(safety.counts(db, tw.START)["urgent"], 1)
        self.set_status(self.staff(), 2, "ASSIGNED")
        with self.db() as db:
            self.assertEqual(safety.counts(db, tw.START)["urgent"], 0)

    def test_staff_and_admin_are_alerted_in_app(self):
        c = self.register("Anu", "a@example.com")
        self.ask(c, "medical")
        alerts = [n for n in self.notes("emergency") if n["title"].startswith("URGENT")]
        self.assertEqual(sorted(n["user_id"] for n in alerts), [1, 2])
        self.assertTrue(all(n["severity"] == "urgent" for n in alerts))

    def test_permissions(self):
        c = self.register("Zara", "z@example.com")
        self.ask(c)
        anon = self.app.test_client()
        self.assertEqual(anon.get("/admin/emergency").status_code, 302)
        self.assertEqual(c.get("/admin/emergency").status_code, 403)
        self.assertEqual(self.post(c, "/admin/emergency/1/status", {"status": "RESOLVED"}).status_code, 403)
        self.assertEqual(self.reqs()[0]["status"], "PENDING")
        self.assertEqual(self.staff().get("/admin/emergency").status_code, 200)
        self.assertEqual(self.admin().get("/admin/emergency").status_code, 200)
        self.assertEqual(self.staff().get("/emergency").status_code, 403)       # staff do not raise requests
        r = anon.post("/emergency/request", data={"kind": "medical"})            # no CSRF token
        self.assertEqual(r.status_code, 400)

    def test_invalid_status_and_assignee_rejected(self):
        c = self.register("Veda", "v@example.com")
        self.ask(c)
        s = self.staff()
        self.set_status(s, 1, "DONE")
        self.set_status(s, 1, "ASSIGNED", assignee=c.get("/dashboard") and 3)   # a devotee id, not staff
        self.assertEqual(self.reqs()[0]["status"], "PENDING")
        self.set_status(s, 99, "RESOLVED")
        self.assertEqual(len(self.rows("SELECT 1 FROM emergency_events")), 1)

    def test_api_for_polling(self):
        c = self.register("Wanda", "w@example.com")
        self.ask(c, "medical")
        j = self.staff().get("/api/emergency").get_json()
        self.assertEqual(j["counts"]["urgent"], 1)
        self.assertEqual(j["urgent"][0]["kind"], "Medical assistance")
        self.assertEqual(c.get("/api/emergency").status_code, 403)


class NotificationTests(S):
    def test_booking_confirmation_in_app_once(self):
        c, _, bid = self.group()
        for _ in range(3):
            c.get("/dashboard")
        n = self.notes("booking_confirmed", bid)
        self.assertEqual(len(n), 1)
        self.assertIn("confirmed", n[0]["title"].lower())
        self.assertIn("Booking confirmed", c.get("/notifications").get_data(as_text=True))

    def test_unread_count_and_mark_read(self):
        c, _, _ = self.group()
        self.assertIn('id="bellCount"', c.get("/dashboard").get_data(as_text=True))
        c.get("/notifications")
        self.assertNotIn('id="bellCount"', c.get("/emergency").get_data(as_text=True))
        self.assertEqual(c.get("/api/notifications").get_json()["unread"], 0)

    def test_users_only_see_their_own(self):
        c1, _, _ = self.group()
        c2 = self.register("Other", "o2@example.com")
        c1.get("/dashboard")
        self.assertNotIn("Booking confirmed", c2.get("/notifications").get_data(as_text=True))
        self.assertEqual(c2.get("/api/notifications").get_json()["items"], [])

    def test_slot_reminders(self):
        c, _, bid = self.group(start="10:00")
        self.clock[0] = tw.START.replace(hour=8, minute=50)                        # 70 minutes before: too early
        c.get("/dashboard")
        self.assertEqual(self.notes("reminder", bid), [])
        self.clock[0] = tw.START.replace(hour=9, minute=5)
        c.get("/dashboard")
        c.get("/dashboard")
        self.assertEqual(len(self.notes("reminder", bid)), 1)
        self.assertIn("starting soon", self.notes("reminder", bid)[0]["title"].lower())

    def test_reminder_not_sent_when_far_or_already_entered(self):
        c, tok, bid = self.group(start="16:30")
        c.get("/dashboard")
        self.assertEqual(self.notes("reminder", bid), [])
        c2, tok2, bid2 = self.group(start="10:00")
        self.code(self.staff(), tok2, E)
        c2.get("/dashboard")
        self.assertEqual(self.notes("reminder", bid2), [])

    def test_day_before_reminder(self):
        c, _, bid = self.group(start="10:00")
        self.clock[0] = tw.START + timedelta(days=-1)
        # the booking is for today; look at it from yesterday
        c.get("/dashboard")
        self.assertEqual(len(self.notes("reminder", bid)), 1)
        self.assertIn("tomorrow", self.notes("reminder", bid)[0]["title"].lower())

    def test_queue_position_and_waiting_time(self):
        s = self.staff()
        groups = [self.group(visitors=2, anna=False) for _ in range(3)]
        for _c, tok, _b in groups:
            self.code(s, tok, E)
            self.clock[0] += timedelta(minutes=1)
        for _c, tok, _b in groups:
            self.code(s, tok, Q)
            self.clock[0] += timedelta(minutes=1)
        c3, _, b3 = groups[2]
        with self.db() as db:
            q = notify.queue_status(db, b3, self.clock[0])
        self.assertEqual((q["position"], q["groups_ahead"], q["people_ahead"], q["wait_minutes"]), (3, 2, 4, 6))
        c3.get("/dashboard")
        n = self.notes("queue", b3)
        self.assertEqual(len(n), 1)
        self.assertIn("number 3", n[0]["title"])
        self.assertIn("Estimated wait about 6 minutes", n[0]["body"])
        self.assertIn("Estimated wait about 6 minutes", c3.get(f"/ticket/{b3}").get_data(as_text=True))
        self.assertEqual(c3.get(f"/api/queue/{b3}").get_json()["queue"]["position"], 3)
        c1, tok1, b1 = groups[0]
        self.code(s, tok1, "darshan")                       # first group moves on: the others move up
        c3.get("/dashboard")
        self.assertIn("number 2", self.notes("queue", b3)[-1]["title"])

    def test_no_queue_alert_when_not_waiting(self):
        c, tok, bid = self.group(anna=False)
        c.get("/dashboard")
        self.assertEqual(self.notes("queue", bid), [])
        self.code(self.staff(), tok, E)
        self.code(self.staff(), tok, Q)
        self.code(self.staff(), tok, "darshan")
        c.get("/dashboard")
        self.assertEqual(self.notes("queue", bid), [])

    def test_entry_delay_alert_then_reopened(self):
        c, _, bid = self.group()
        a = self.admin()
        self.control(a, "entry", {"mode": "delay", "minutes": 15, "note": "Abhisheka running late"})
        c.get("/dashboard")
        n = self.notes("entry_delay", bid)
        self.assertEqual(len(n), 1)
        self.assertIn("delayed", n[0]["title"].lower())
        self.assertIn("Abhisheka running late", n[0]["body"])
        c.get("/dashboard")
        self.assertEqual(len(self.notes("entry_delay", bid)), 1)
        self.clock[0] += timedelta(minutes=16)                                   # the delay ends by itself
        c.get("/dashboard")
        self.assertEqual(len(self.notes("entry_open", bid)), 1)

    def test_pause_and_slow_alerts_and_unaffected_users(self):
        c, _, bid = self.group()
        other = self.register("NoBooking", "nobk@example.com")
        self.control(self.admin(), "entry", {"mode": "pause"})
        c.get("/dashboard")
        other.get("/dashboard")
        self.assertEqual(len(self.notes("entry_delay", bid)), 1)
        self.assertEqual(len(self.notes("entry_delay")), 1)
        self.assertIn("paused", self.notes("entry_delay")[0]["title"].lower())

    def test_schedule_change_announcement(self):
        c1, _, b1 = self.group(start="10:00")
        c2, _, b2 = self.group(start="12:00")
        a = self.admin()
        r = self.post(a, "/admin/notifications/announce", {"kind": "schedule_change", "title": "10:00 slot moved",
                      "body": "Darshan starts at 10:30 today.", "slot_date": tw.START.date().isoformat(), "slot_start": "10:00"}, follow_redirects=True)
        self.assertIn("Sent to 1 booking", r.get_data(as_text=True))
        self.assertEqual(len(self.notes("schedule_change", b1)), 1)
        self.assertEqual(self.notes("schedule_change", b2), [])
        self.assertIn("10:00 slot moved", c1.get("/notifications").get_data(as_text=True))
        self.assertEqual(self.post(c1, "/admin/notifications/announce", {"kind": "schedule_change"}).status_code, 403)

    def test_announcement_validation(self):
        a = self.admin()
        r = self.post(a, "/admin/notifications/announce", {"kind": "schedule_change", "title": "", "body": "x", "slot_date": tw.START.date().isoformat()}, follow_redirects=True)
        self.assertIn("title and a message", r.get_data(as_text=True))
        self.assertEqual(self.rows("SELECT * FROM announcements"), [])

    def test_released_booking_and_waitlist_offer_notified(self):
        c, _, bid = self.group(start="10:00")
        self.clock[0] = tw.START.replace(hour=10, minute=45)                     # past the grace period, never scanned in
        c.get("/dashboard")                                                      # triggers the no-show release
        c.get("/dashboard")
        self.assertEqual(len(self.notes("released", bid)), 1)

    def test_feedback_prompt_after_visit(self):
        c, tok, bid = self.group(anna=False)
        s = self.staff()
        self.code(s, tok, E)
        c.get("/dashboard")
        self.assertEqual(self.notes("feedback", bid), [])
        self.code(s, tok, X)
        c.get("/dashboard")
        self.assertEqual(len(self.notes("feedback", bid)), 1)
        self.assertIn(f"/feedback/{bid}", self.notes("feedback", bid)[0]["link"])


class ProviderTests(S):
    """SMS / email are never reported as sent unless a provider really accepted the message."""

    def deliveries(self):
        return {(d["channel"], d["status"]) for d in self.rows("SELECT channel, status FROM notification_deliveries")}

    def test_no_provider_means_in_app_only_and_nothing_marked_sent(self):
        c, _, _ = self.group()
        c.get("/dashboard")
        self.assertTrue(self.notes("booking_confirmed"))
        self.assertEqual(self.deliveries(), {("sms", "not_configured"), ("email", "not_configured")})
        page = c.get("/notifications").get_data(as_text=True)
        self.assertIn("No SMS or email is sent", page)
        log = self.admin().get("/admin/notifications").get_data(as_text=True).split("Delivery log")[1]
        self.assertIn("not sent: no provider configured", log)
        self.assertEqual(log.count("not sent: no provider configured"), 2 * len(self.notes()))

    def test_admin_page_states_not_configured(self):
        page = self.admin().get("/admin/notifications").get_data(as_text=True)
        self.assertEqual(page.count("No provider configured"), 2)
        self.assertIn("Always on", page)

    def test_configured_providers_send_and_record_real_outcome(self):
        sent = []
        env = {"DEVADARSHAN_SMS_WEBHOOK_URL": "https://sms.example/send", "DEVADARSHAN_SMTP_HOST": "smtp.example", "DEVADARSHAN_SMTP_FROM": "temple@example.com"}
        with mock.patch.dict(os.environ, env), \
             mock.patch.object(notify, "send_sms", lambda phone, msg, env=None: sent.append(("sms", phone, msg))), \
             mock.patch.object(notify, "send_email", lambda to, subj, msg, env=None: sent.append(("email", to, subj))):
            c, _, _ = self.group()
            c.get("/dashboard")
        self.assertEqual(self.deliveries(), {("sms", "sent"), ("email", "sent")})
        kinds = {x[0] for x in sent}
        self.assertEqual(kinds, {"sms", "email"})
        self.assertEqual([x for x in sent if x[0] == "sms"][0][1], "9876543210")

    def test_provider_failure_is_recorded_as_failed(self):
        def boom(*a, **k):
            raise ConnectionError("gateway down")
        env = {"DEVADARSHAN_SMS_WEBHOOK_URL": "https://sms.example/send"}
        with mock.patch.dict(os.environ, env), mock.patch.object(notify, "send_sms", boom):
            c, _, _ = self.group()
            c.get("/dashboard")
        d = {(x["channel"], x["status"]) for x in self.rows("SELECT channel, status FROM notification_deliveries")}
        self.assertEqual(d, {("sms", "failed"), ("email", "not_configured")})
        self.assertIn("gateway down", self.rows("SELECT detail FROM notification_deliveries WHERE status='failed'")[0]["detail"])
        self.assertTrue(self.notes("booking_confirmed"))                       # in-app still delivered

    def test_switched_off_channel_and_missing_contact(self):
        env = {"DEVADARSHAN_SMS_WEBHOOK_URL": "https://sms.example/send", "DEVADARSHAN_SMTP_HOST": "h", "DEVADARSHAN_SMTP_FROM": "f@example.com"}
        with mock.patch.dict(os.environ, env):
            a = self.admin()
            self.post(a, "/admin/notifications/settings", {"email_enabled": "1", "reminder_minutes": "60", "minutes_per_group": "2"})   # SMS off
            c, _, _ = self.group()
            with self.db() as db:
                db.execute("UPDATE users SET phone=NULL")
            with mock.patch.object(notify, "send_email", lambda *a, **k: None):
                c.get("/dashboard")
        d = {(x["channel"], x["status"]) for x in self.rows("SELECT channel, status FROM notification_deliveries")}
        self.assertEqual(d, {("sms", "disabled"), ("email", "sent")})

    def test_settings_validation_and_effect(self):
        a = self.admin()
        r = self.post(a, "/admin/notifications/settings", {"reminder_minutes": "1", "minutes_per_group": "2"}, follow_redirects=True)
        self.assertIn("5 to 720", r.get_data(as_text=True))
        self.post(a, "/admin/notifications/settings", {"reminder_minutes": "120", "minutes_per_group": "5"})
        with self.db() as db:
            self.assertEqual(notify.settings(db), {"sms_enabled": False, "email_enabled": False, "reminder_minutes": 120, "minutes_per_group": 5})

    def test_emergency_status_uses_same_honest_channels(self):
        c = self.register("Esha", "e@example.com")
        self.ask(c, "medical")
        self.set_status(self.staff(), 1, "ASSIGNED")
        self.assertEqual(self.deliveries(), {("sms", "not_configured"), ("email", "not_configured")})


class FeedbackTests(S):
    def visit(self, anna=False, rating=None, **kw):
        c, tok, bid = self.group(anna=anna)
        s = self.staff()
        self.code(s, tok, E)
        self.code(s, tok, X)
        if rating:
            self.post(c, f"/feedback/{bid}", {"rating": rating, **kw})
        return c, bid

    def fb(self):
        return self.rows("SELECT * FROM feedback ORDER BY id")

    def test_not_before_entry_or_before_leaving(self):
        c, tok, bid = self.group(anna=False)
        self.post(c, f"/feedback/{bid}", {"rating": 5})
        self.assertEqual(self.fb(), [])
        self.assertIn("after you have entered", c.get(f"/feedback/{bid}").get_data(as_text=True))
        self.code(self.staff(), tok, E)
        self.post(c, f"/feedback/{bid}", {"rating": 5})
        self.assertEqual(self.fb(), [])
        self.assertIn("still going on", c.get(f"/feedback/{bid}").get_data(as_text=True))

    def test_submit_once_after_visit(self):
        c, bid = self.visit(rating=5, queue_rating=4, facilities_rating=3, comment="Smooth and peaceful")
        f = self.fb()[0]
        self.assertEqual((f["rating"], f["queue_rating"], f["facilities_rating"], f["comment"], f["booking_id"]), (5, 4, 3, "Smooth and peaceful", bid))
        self.post(c, f"/feedback/{bid}", {"rating": 1})
        self.assertEqual(len(self.fb()), 1)
        self.assertIn("already sent", c.get(f"/feedback/{bid}").get_data(as_text=True))

    def test_slot_end_also_allows_feedback(self):
        c, tok, bid = self.group(anna=False)
        self.code(self.staff(), tok, E)
        self.clock[0] = tw.START.replace(hour=12)
        self.post(c, f"/feedback/{bid}", {"rating": 4})
        self.assertEqual(len(self.fb()), 1)

    def test_validation(self):
        c, tok, bid = self.group(anna=False)
        s = self.staff()
        self.code(s, tok, E)
        self.code(s, tok, X)
        for bad in ({}, {"rating": 0}, {"rating": 6}, {"rating": "x"}, {"rating": 3, "queue_rating": 9}, {"rating": 3, "comment": "x" * 601}):
            self.post(c, f"/feedback/{bid}", bad)
        self.assertEqual(self.fb(), [])

    def test_only_own_booking(self):
        c, bid = self.visit()
        other = self.register("Other", "oth@example.com")
        self.assertEqual(other.get(f"/feedback/{bid}").status_code, 404)
        self.post(other, f"/feedback/{bid}", {"rating": 5})
        self.assertEqual(self.fb(), [])

    def test_dashboard_prompt_and_ticket_link(self):
        c, bid = self.visit()
        self.assertIn("Rate your visit", c.get("/dashboard").get_data(as_text=True))
        self.assertIn(f"/feedback/{bid}", c.get(f"/ticket/{bid}").get_data(as_text=True))
        self.post(c, f"/feedback/{bid}", {"rating": 5})
        self.assertNotIn("Rate your visit", c.get("/dashboard").get_data(as_text=True))

    def test_admin_analytics_use_real_ratings(self):
        a = self.admin()
        self.assertIn("No feedback has been submitted yet", a.get("/admin/feedback").get_data(as_text=True))
        self.visit(rating=5, comment="Lovely")
        self.visit(rating=4, queue_rating=2)
        self.visit(rating=1, comment="Long wait in queue")
        with self.db() as db:
            an = safety.analytics(db, self.clock[0])
        self.assertEqual(an["total"], 3)
        self.assertAlmostEqual(an["average"], 10 / 3)
        self.assertEqual((an["satisfied_pct"], an["unhappy"]), (67, 1))
        self.assertEqual(an["distribution"], {1: 1, 2: 0, 3: 0, 4: 1, 5: 1})
        self.assertEqual(an["queue_avg"], 2)
        self.assertEqual(an["finished_visits"], 3)
        self.assertEqual(an["response_pct"], 100)
        page = a.get("/admin/feedback").get_data(as_text=True)
        for text in ("Long wait in queue", "Lovely", "3.33", "Needs attention"):
            self.assertIn(text, page)

    def test_analytics_admin_only(self):
        c = self.register("Fiza", "f@example.com")
        self.assertEqual(c.get("/admin/feedback").status_code, 403)
        self.assertEqual(self.staff().get("/admin/feedback").status_code, 403)
        self.assertEqual(self.app.test_client().get("/admin/feedback").status_code, 302)


class ExistingStillWorks(S):
    def test_admin_dashboard_and_nav_render_for_each_role(self):
        for c in (self.admin(), self.staff(), self.register("Ravi", "r@example.com"), self.app.test_client()):
            self.assertEqual(c.get("/").status_code, 200)
        self.assertEqual(self.admin().get("/admin").status_code, 200)

    def test_migrations_are_idempotent(self):
        import db as dbmod
        dbmod.init_db(self.app.config["DATABASE"], self.clock[0])
        dbmod.init_db(self.app.config["DATABASE"], self.clock[0])


if __name__ == "__main__":
    unittest.main()
