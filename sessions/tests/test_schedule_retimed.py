"""A job whose time changed, on the Schedules screen (sessions/schedboard.py;
docs/sessions.md, "Why a run is missing" and "A time that changed"). The
runs it made at its old time are not missed, late or "by hand": they are
judged by the time in force when they ran. The row says its time changed,
from what to what, and when it runs next (ticket 2156, from control#2288).

No database: the company is built as the store reads it. The company and
job are made up."""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import schedboard as B  # noqa: E402

PT = "America/Los_Angeles"
UTC = timezone.utc


def pt(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=ZoneInfo(PT)).astimezone(UTC)


OLD = {"title": "Example digest", "when": "daily 07:00", "timezone": PT}
REGISTERED = pt(1, 0)
CHANGED = pt(10, 8)       # retimed at 8:00 AM on 10 Dec, after that day's 7:00 AM run
NOW = pt(10, 12)


class Tenant:
    slug = "example-co"


def company(new: dict, runs_days=range(3, 11)):
    """Example Co as the store reads it: the job `job` (session `s1`) said
    OLD from 1 Dec and `new` from CHANGED; it ran every day at 7:00 AM, its
    old time, up to 10 Dec; the tick ran every 10 minutes."""
    c = B.Company.__new__(B.Company)
    c.tenant, c.now, c.since, c.tracker_name = Tenant(), NOW, NOW - timedelta(days=B.HISTORY_DAYS), "the tracker"
    c.history = {"s1": [(REGISTERED, OLD), (pt(5, 7, 5), OLD), (CHANGED, new), (CHANGED + timedelta(hours=1), new)]}
    c.ticks = [NOW - timedelta(days=12) + timedelta(minutes=10 * n) for n in range(12 * 24 * 6)]
    c.heard, c.heard_from, c.run_now = set(), None, {}
    c.runs = {"job": [{"at": pt(d, 7), "result": "filed", "words": "a new digest", "url": None, "digest_url": None,
                       "tickets": None, "detail": {}, "seq": d} for d in runs_days]}
    return c


def row_of(c, new):
    return B._row(c, ("job", "s1", new, True, None, None, REGISTERED), NOW, None, None, "owner", NOW - timedelta(days=7))


class Retimed(unittest.TestCase):
    def test_runs_at_its_old_time_are_not_missed(self):
        for when in ("daily 06:35", "daily 18:35", "daily 06:35,10:35"):
            new = {**OLD, "when": when}
            c = company(new)
            row = row_of(c, new)
            runs = B.job_runs(c, ("job", "s1", new, True, None, None, REGISTERED), c.since, NOW, planned=False)
            self.assertEqual([r for r in runs if r["outcome"] == "missed"], [], when)
            self.assertNotEqual(row["state"], "missed", when)
            # Judged by the time in force when it ran: the clock's, on time.
            old = [r for r in runs if r["at"] < B.iso(CHANGED)]
            self.assertTrue(old, when)
            self.assertTrue(all(r["started_by"] == "clock" and r["late_s"] is None for r in old), (when, old))
            self.assertTrue(all(r["scheduled_for"] == r["at"] for r in old), (when, old))
            self.assertEqual((row["state"], row["state_words"]), ("on", "On"), when)
            self.assertFalse(row["look"]["needs"], when)

    def test_a_slot_of_its_new_time_with_no_run_is_still_missed(self):
        # 10:35 AM on 10 Dec came after the change, and no run took it.
        new = {**OLD, "when": "daily 06:35,10:35"}
        c = company(new)
        c.now = NOW + timedelta(hours=3)
        runs = B.job_runs(c, ("job", "s1", new, True, None, None, REGISTERED), c.since, c.now, planned=False)
        self.assertEqual([r["at"] for r in runs if r["outcome"] == "missed"], [B.iso(pt(10, 10, 35))])

    def test_only_a_run_within_the_catalogs_lag_of_the_change_takes_its_new_time(self):
        # Retimed from 7:00 AM to 7:25 AM; the catalog said so at 7:40 AM on
        # 10 Dec. The 7:25 AM run that day came within its lag (SENT_LAG) of
        # the record: it is the new time's, on time. The 7:25 AM run on 8 Dec,
        # days before, was the old time's, 25 minutes late.
        new = {**OLD, "when": "daily 07:25"}
        changed = pt(10, 7, 40)
        self.assertLess(changed - pt(10, 7, 25), B.SENT_LAG)
        c = company(new)
        c.history = {"s1": [(REGISTERED, OLD), (pt(5, 7, 5), OLD), (changed, new)]}
        c.runs = {"job": [{"at": pt(d, 7, 25), "result": "filed", "words": "a new digest", "url": None, "digest_url": None,
                           "tickets": None, "detail": {}, "seq": d} for d in (8, 10)]}
        runs = {r["at"]: r for r in B.job_runs(c, ("job", "s1", new, True, None, None, REGISTERED), c.since, NOW, planned=False)}
        inside, outside = runs[B.iso(pt(10, 7, 25))], runs[B.iso(pt(8, 7, 25))]
        self.assertEqual((inside["started_by"], inside["scheduled_for"], inside["late_s"]), ("clock", B.iso(pt(10, 7, 25)), None))
        self.assertEqual((outside["started_by"], outside["scheduled_for"], outside["late_s"]), ("clock", B.iso(pt(8, 7)), 25 * 60))

    def test_a_run_long_before_the_change_is_not_given_the_new_time(self):
        # A 1:00 PM run on 8 Dec, nowhere near the old 7:00 AM: by hand, even
        # though it is the new time.
        new = {**OLD, "when": "daily 13:00"}
        c = company(new, runs_days=())
        c.runs = {"job": [{"at": pt(8, 13), "result": "filed", "words": "a new digest", "url": None, "digest_url": None,
                           "tickets": None, "detail": {}, "seq": 1}]}
        runs = B.job_runs(c, ("job", "s1", new, True, None, None, REGISTERED), c.since, NOW, planned=False)
        run = next(r for r in runs if r["at"] == B.iso(pt(8, 13)))
        self.assertEqual((run["started_by"], run["scheduled_for"]), ("by_hand", None))

    def test_the_row_shows_the_change_notice_with_its_next_run(self):
        new = {**OLD, "when": "daily 18:35"}
        row = row_of(company(new), new)
        notice = row["time_changed"]
        self.assertIsNotNone(notice)
        self.assertEqual(notice["at"], B.iso(CHANGED))
        self.assertEqual((notice["from"], notice["to"]), ("daily 07:00", "daily 18:35"))
        self.assertEqual(notice["next"], B.iso(pt(10, 18, 35)))
        self.assertEqual(notice["next"], row["next"][0])
        self.assertEqual(notice["words"], "Its time changed on Thu 10 Dec at 8:00 AM, from every day at 7:00 AM to every day at 6:35 PM: "
                                          "runs at its old time are not missed. Next run Thu 10 Dec at 6:35 PM.")

    def test_on_the_viewers_clock(self):
        new = {**OLD, "when": "daily 18:35"}
        c = company(new)
        row = B._row(c, ("job", "s1", new, True, None, None, REGISTERED), NOW, "America/New_York", None, "owner", NOW - timedelta(days=7))
        self.assertIn("Next run Thu 10 Dec at 9:35 PM.", row["time_changed"]["words"])
        self.assertIn("on Thu 10 Dec at 11:00 AM, from every day at 10:00 AM to every day at 9:35 PM", row["time_changed"]["words"])

    def test_a_change_of_time_zone_alone_shows_on_one_clock(self):
        # 7:00 AM Pacific became 7:00 AM Eastern: with no viewer's clock, both
        # are said on the job's clock now, Eastern, as is its next run.
        new = {**OLD, "timezone": "America/New_York"}
        notice = row_of(company(new), new)["time_changed"]
        self.assertEqual((notice["from_timezone"], notice["to_timezone"]), (PT, "America/New_York"))
        self.assertIn("from every day at 10:00 AM to every day at 7:00 AM:", notice["words"])
        self.assertEqual(notice["next"], B.iso(datetime(2026, 12, 11, 7, tzinfo=ZoneInfo("America/New_York"))))
        self.assertIn("Next run Fri 11 Dec at 7:00 AM.", notice["words"])

    def test_no_notice_for_a_job_never_retimed_or_retimed_long_ago(self):
        c = company(OLD)
        c.history = {"s1": [(REGISTERED, OLD), (CHANGED, OLD)]}
        self.assertIsNone(row_of(c, OLD)["time_changed"])
        new = {**OLD, "when": "daily 18:35"}
        c = company(new)
        c.history = {"s1": [(REGISTERED, OLD), (NOW - timedelta(days=8), new)]}
        self.assertIsNone(row_of(c, new)["time_changed"], "a change older than the week is no news")

    def test_a_paused_job_says_its_time_changed_and_no_next_run(self):
        new = {**OLD, "when": "daily 18:35"}
        row = B._row(company(new), ("job", "s1", new, False, None, None, REGISTERED), NOW, None, None, "owner", NOW - timedelta(days=7))
        self.assertIsNone(row["time_changed"]["next"])
        self.assertTrue(row["time_changed"]["words"].endswith("Paused: no run until it is resumed."), row["time_changed"]["words"])


if __name__ == "__main__":
    unittest.main()
