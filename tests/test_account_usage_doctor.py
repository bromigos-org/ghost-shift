"""The shift doctor's `account_usage` check: a configured Claude
account with no five-hour or no weekly usage reading in the tick's status
feed, as one card on VECTOR's lane. On 16 Dec 2026 accounts 1, 2 and 4 had
week readings and account 3 none (`used_pct` null in the store), while it
started more runs than the other three together. No network.

The entries below have the shape the status feed's `accounts[]` has
(scripts/agentlib/feed.py `accounts`; docs/status-feed.md, "accounts[]"):
`utilization`, `window`, `resets_at` and `as_of` are null together when the
account has no weekly reading, and `five_hour` is absent when it has no
five-hour one."""

import unittest
from datetime import datetime, timezone

import fake_github as fx  # noqa: F401  (puts scripts/ on the path)
from agentlib import doctor
from agentlib import feed as feed_mod
import doctor as doctor_steps

TAKEN = "2026-12-16T23:00:00Z"


def account(number, week=0.42, five=0.31, week_at="2026-12-16T22:40:00Z", five_at="2026-12-16T22:40:00Z"):
    entry = {"number": number, "state": "available", "until": None,
             "utilization": week, "window": "seven_day" if week is not None else None,
             "resets_at": "2026-12-20T17:00:00Z" if week is not None else None,
             "as_of": week_at if week is not None else None}
    if five is not None:
        entry["five_hour"] = {"utilization": five, "resets_at": "2026-12-17T02:00:00Z", "as_of": five_at}
    return entry


def data(accounts, count=4):
    return {"account_usage": accounts, "claude_accounts": count, "control_repo": "agents", "taken_at": TAKEN}


class AccountUsage(unittest.TestCase):
    def test_account_3_with_no_week_reading_is_flagged(self):
        """16 Dec: account 3's week read null while the others had theirs."""
        feed = [account(1), account(2), account(3, week=None, five=None), account(4)]
        (card,) = doctor.check_account_usage(data(feed))
        self.assertEqual((card.check, card.action, card.repo, card.lane), ("account_usage", "ticket", "agents", "lead"))
        self.assertEqual(card.facts, {"missing": {"3": ["five_hour", "week"]}})
        self.assertIn("Claude account 3", card.summary)
        self.assertIn("Account 3: no weekly reading, no five-hour reading", card.ticket_body)
        self.assertEqual(card.ticket_title, "Find why Claude account 3 has no usage reading")
        for other in ("Account 1", "Account 2", "Account 4"):
            self.assertNotIn(other, card.ticket_body)

    def test_a_missing_five_hour_reading_alone_is_flagged(self):
        feed = [account(1), account(2, five=None), account(3), account(4)]
        (card,) = doctor.check_account_usage(data(feed))
        self.assertEqual(card.facts, {"missing": {"2": ["five_hour"]}})
        self.assertIn("Account 2: no five-hour reading", card.ticket_body)

    def test_a_missing_week_reading_alone_is_flagged(self):
        feed = [account(1, week=None), account(2), account(3), account(4)]
        (card,) = doctor.check_account_usage(data(feed))
        self.assertEqual(card.facts, {"missing": {"1": ["week"]}})

    def test_fresh_readings_file_nothing(self):
        self.assertEqual(doctor.check_account_usage(data([account(n) for n in range(1, 5)])), [])

    def test_a_reported_zero_is_a_reading_not_a_missing_one(self):
        """An account nobody used this week reads 0.0: that is a reading."""
        feed = [account(1, week=0.0, five=0.0), account(2, week=0, five=0), account(3), account(4)]
        self.assertEqual(doctor.check_account_usage(data(feed)), [])

    def test_an_old_reading_counts_as_missing(self):
        """A reading far older than the broker's half-hourly read is not one
        the planner can pace by (the issue: "at the same age as the others")."""
        old = "2026-12-16T05:00:00Z"
        feed = [account(1), account(2), account(3, week_at=old), account(4)]
        (card,) = doctor.check_account_usage(data(feed))
        self.assertEqual(card.facts, {"missing": {"3": ["week"]}})
        self.assertIn("Account 3: no weekly reading since 2026-12-16T05:00:00Z", card.ticket_body)
        # Just inside the limit: fresh.
        recent = "2026-12-16T11:30:00Z"
        self.assertEqual(doctor.check_account_usage(data([account(1), account(2), account(3, week_at=recent), account(4)])), [])

    def test_an_unlisted_configured_account_misses_both(self):
        """Four accounts configured, the feed lists three: the fourth has no reading."""
        (card,) = doctor.check_account_usage(data([account(1), account(2), account(3)], count=4))
        self.assertEqual(card.facts, {"missing": {"4": ["five_hour", "week"]}})

    def test_several_accounts_make_one_card(self):
        feed = [account(1, five=None), account(2), account(3, week=None, five=None), account(4)]
        (card,) = doctor.check_account_usage(data(feed))
        self.assertEqual(card.facts, {"missing": {"1": ["five_hour"], "3": ["five_hour", "week"]}})
        self.assertEqual(card.ticket_title, "Find why Claude accounts 1 and 3 have no usage reading")
        self.assertEqual(card.key, "account_usage:1=five_hour+3=five_hour/week")

    def test_an_unread_feed_files_nothing_and_proves_nothing(self):
        self.assertEqual(doctor.check_account_usage({**data([]), "account_usage": None}), [])
        ran = doctor.checks_that_ran({**data([]), "account_usage": None, "checks": ["account_usage"]}, None, [])
        self.assertNotIn("account_usage", ran)
        ran = doctor.checks_that_ran({**data([account(n) for n in range(1, 5)]), "checks": ["account_usage"]}, None, [])
        self.assertIn("account_usage", ran)

    def test_odd_entries_are_skipped_not_trusted(self):
        """A bool is not a number, and an entry with no number names no account."""
        feed = [account(1), {"number": True, "utilization": 0.5}, "x", account(2), account(3, week=True), account(4)]
        (card,) = doctor.check_account_usage(data(feed))
        self.assertEqual(card.facts, {"missing": {"3": ["week"]}})

    def test_a_five_hour_share_in_the_weeks_place_is_no_week(self):
        """The feed's top-level share may name `five_hour` (tests/test_plan_pace.py
        reads such an entry): that is the five-hour reading, and the week is missing."""
        five_only = {"number": 3, "state": "available", "until": None, "utilization": 0.2, "window": "five_hour",
                     "resets_at": "2026-12-17T02:00:00Z", "as_of": "2026-12-16T22:40:00Z"}
        (card,) = doctor.check_account_usage(data([account(1), account(2), five_only, account(4)]))
        self.assertEqual(card.facts, {"missing": {"3": ["week"]}})

    def test_the_collector_reads_the_status_feed(self):
        """The feed here is the real one: agentlib/feed.py `_Feed.accounts`
        built from a plan whose `accounts` block has the planner's shape
        (agentlib/planner.py, the plan's `accounts.usage`: per account the
        week's line and, apart, its `five_hour`). The collector reads what
        it makes, and the check flags only account 3."""
        now = datetime(2026, 12, 16, 23, tzinfo=timezone.utc)
        week = lambda used: {"window": "seven_day", "utilization": used, "resets_at": "2026-12-20T17:00:00Z", "as_of": "2026-12-16T22:40:00Z",  # noqa: E731
                             "five_hour": {"utilization": 0.0, "resets_at": "2026-12-17T02:00:00Z", "as_of": "2026-12-16T22:40:00Z"}}
        plan = {"accounts": {"count": 4, "limited": {}, "until": {},
                             # 16 Dec: accounts 1, 2 and 4 read, account 3 none; account 4 reads a zero week.
                             "usage": {"1": week(0.42), "2": week(0.61), "4": week(0.0)}}}
        built = feed_mod._Feed(fx.cfg(), None, plan, (), now, True).accounts()
        self.assertEqual([e["number"] for e in built], [1, 2, 3, 4], "the feed lists every configured account")
        self.assertIsNone(built[2]["utilization"], "account 3 as the feed has it on 16 Dec: no week")
        self.assertNotIn("five_hour", built[2])
        collector = doctor_steps.Collector(None, "acme", [], now, lab_repo="lab", control_repo="control")
        collector.status_feed = lambda: ({"generated_at": TAKEN, "accounts": built + ["x"]}, "")
        read = collector.account_usage()
        self.assertEqual(read, built, "every account entry, and nothing that is not one")
        (card,) = doctor.check_account_usage(data(read))
        self.assertEqual(card.facts, {"missing": {"3": ["five_hour", "week"]}})
        # A week window the feed does not know is dropped by the feed itself (usage.WINDOWS):
        # no week; its five-hour reading stays (feed.py keeps `five_hour` apart).
        plan["accounts"]["usage"]["2"] = {**week(0.5), "window": "monthly"}
        collector.status_feed = lambda: ({"accounts": feed_mod._Feed(fx.cfg(), None, plan, (), now, True).accounts()}, "")
        (card,) = doctor.check_account_usage(data(collector.account_usage()))
        self.assertEqual(card.facts, {"missing": {"2": ["week"], "3": ["five_hour", "week"]}})
        # Unread: the tick's feed could not be read, or carries no accounts list.
        collector.status_feed = lambda: (None, "the tick's status feed could not be read")
        self.assertIsNone(collector.account_usage())
        collector.status_feed = lambda: ({"generated_at": TAKEN}, "")
        self.assertIsNone(collector.account_usage(), "a feed with no accounts list is not one with no accounts")

    def test_registered_for_the_control_repository(self):
        self.assertIn(("account_usage", doctor.check_account_usage), doctor.CHECKS)
        self.assertIn("account_usage", doctor.CONTROL_REPO_CHECKS)
        self.assertNotIn("account_usage", doctor.LAB_CHECKS)


if __name__ == "__main__":
    unittest.main()
