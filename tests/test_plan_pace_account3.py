"""The shift doctor's card for a Claude account filling faster than this
company's runs explain (agentlib/planpace.py `outside`, agentlib/doctor.py
`check_plan_pace`), on account 3's readings of 2026-12-26 (ticket 6779,
control#6957): 51% at 09:13 UTC up to 56% at 16:04, resetting 2026-12-30
23:00 UTC, with no run of ours behind the rise. The card said "explain about
0" and asked whoever was signed in to move; every Claude account is one shared
pool (CR-93), so the readings alone name no session. It now says what the run
records explain and what stays unexplained, changes nobody's sign-in, and
clears after the reset or once the account is no longer on course to be full
before it.

The readings have the shape the doctor collects them in: the status feed's
`accounts[]` (scripts/doctor.py `Collector.account_readings`, tests/test_plan_pace.py
`test_what_the_doctor_reads_for_each_account`) and the Accounts ledger's spent
lines (`Collector.account_spent`). No network."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import fake_github as fx  # noqa: F401 - puts scripts/ on the path

from agentlib import doctor

UTC = timezone.utc
RESETS = datetime(2026, 12, 30, 23, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 26, 16, 10, tzinfo=UTC)
# Account 3's week as the doctor read it on 2026-12-26 (the issue's evidence).
READ = [("09:13", 0.51), ("10:13", 0.51), ("11:13", 0.52), ("12:17", 0.52), ("13:03", 0.52), ("14:33", 0.53), ("15:49", 0.55), ("16:04", 0.56)]


def at(clock: str, day: int = 26) -> datetime:
    hour, minute = clock.split(":")
    return datetime(2026, 12, day, int(hour), int(minute), tzinfo=UTC)


def data(readings=READ, now=NOW, resets=RESETS, runs=(), day=26):
    """The doctor's collection: the earlier readings as kept between runs,
    the newest from the status feed, and this company's run records on it."""
    rows = [(at(clock, day), used) for clock, used in readings]
    *kept, (last_at, last) = rows
    return {"taken_at": doctor.iso(now), "control_repo": "agents", "claude_accounts": 4,
            "plan_history": {"account-3": [[doctor.iso(when), used] for when, used in kept]},
            "account_readings": [{"account": 3, "used": last, "resets": doctor.iso(resets), "at": doctor.iso(last_at)}],
            "account_spent": [{"account": 3, "at": doctor.iso(when), "dollars": dollars} for when, dollars in runs]}


def card(collected):
    found = [f for f in doctor.check_plan_pace(collected, {"results": {}}) if f.facts.get("plan") == "account-3"]
    return found[0] if found else None


class Account3(unittest.TestCase):
    def test_projected_full_and_reset_times_from_account_3s_readings(self):
        found = card(data())
        self.assertIsNotNone(found)
        self.assertEqual(found.key, "plan_pace:account-3:2026-12-30")
        self.assertEqual(found.ticket_title, "Claude account 3 is filling from outside this company's runs")
        self.assertEqual(found.facts, {"plan": "account-3", "resets": "2026-12-30T23:00:00Z"})
        # 5 points in 5.85 hours, 44 left: about 51.5 hours after 16:04, the issue's 2026-12-28 19:28 within minutes.
        self.assertIn("read 56% of its week at 2026-12-26 16:04 UTC, up 5 points in 5.8 hours", found.summary)
        self.assertIn("full around 28 December (2026-12-28 19:3", found.summary)
        self.assertIn("it resets 2026-12-30 23:00 UTC", found.summary)
        self.assertIn("Projected full: 2026-12-28 19:3", found.ticket_body)
        self.assertIn("Resets: 2026-12-30 23:00 UTC", found.ticket_body)
        self.assertEqual(found.severity, "slow", "over two days before it is full")

    def test_attributable_run_records_are_told_apart_from_unexplained_usage(self):
        none = card(data())
        self.assertIn("this company's own runs explain about 0 of them (0 run records on it in that stretch, about $0 at list price) "
                      "and 5 are unexplained", none.summary)
        self.assertIn("Attributable to this company's run records: 0 points (0 run records, about $0 at list price)", none.ticket_body)
        self.assertIn("Unexplained: 5 points", none.ticket_body)
        # One run of ours on it, $15 at list price: about 1 point of the 5 is ours, 4 are not.
        some = card(data(runs=[(at("15:00"), 9.0), (at("15:30"), 6.0)]))
        self.assertIn("explain about 1 of them (2 run records on it in that stretch, about $15 at list price) and 4 are unexplained", some.summary)
        self.assertIn("Attributable to this company's run records: 1 point (2 run records, about $15 at list price)", some.ticket_body)
        self.assertIn("Unexplained: 4 points", some.ticket_body)
        # A record from before the stretch explains none of it.
        early = card(data(runs=[(at("09:00"), 60.0)]))
        self.assertIn("(0 run records on it in that stretch", early.summary)
        # Records that explain the rise: no card.
        self.assertIsNone(card(data(runs=[(at("14:00"), 45.0), (at("16:00"), 30.0)])), "our own runs explain 5 of the 5 points")

    def test_the_steps_change_nobodys_sign_in(self):
        steps = card(data()).ticket_body.split("## What to do")[1].split("## Done when")[0]
        self.assertNotIn("sign that session in", steps.lower())
        self.assertNotIn("signed in to this account", steps.lower())
        self.assertIn("CR-93", steps)
        self.assertIn("Change nobody's sign-in", steps)
        self.assertIn("clears by itself", steps)

    CLEARS = ("Clears: when it resets (2026-12-30 23:00 UTC), or once it is no longer on course to be full before "
              "2026-12-30 11:00 UTC")

    def test_it_clears_after_the_reset(self):
        # On 26 December the card is there and says when it clears.
        self.assertIn(self.CLEARS, card(data()).ticket_body)
        # Read again after the reset: a new week, 2% used.
        after = data(readings=[("23:10", 0.01), ("23:50", 0.02)], now=datetime(2026, 12, 30, 23, 55, tzinfo=UTC),
                     resets=RESETS + timedelta(days=7), day=30)
        self.assertIsNone(card(after))
        # The old week's readings alone, with the reset passed: nothing either.
        self.assertIsNone(card(data(now=RESETS + timedelta(minutes=5))))

    def projected(self, full_at_hour: int):
        """29 December 12:00: 6 points in the last 6 hours, a point an hour, with the share left so it is full at
        `full_at_hour` on the 30th (24 is midnight, the 31st)."""
        left = (full_at_hour + 12) / 100   # hours from 12:00 on the 29th, a point an hour
        used = round(1 - left, 2)
        return data(readings=[("06:00", round(used - 0.06, 2)), ("09:00", round(used - 0.03, 2)), ("12:00", used)],
                    now=datetime(2026, 12, 29, 12, 5, tzinfo=UTC), day=29)

    def test_it_clears_when_the_projected_full_time_moves_beyond_the_reset(self):
        # Full at 10:00 on the 30th, before the line the card states: the card, with that line.
        before = card(self.projected(10))
        self.assertIsNotNone(before)
        self.assertIn("Projected full: 2026-12-30 10:00 UTC", before.ticket_body)
        self.assertIn(self.CLEARS, before.ticket_body)
        # The pace slows to full at 12:00, past the stated line: the card clears.
        self.assertIsNone(card(self.projected(12)), "no longer on course to be full before 2026-12-30 11:00 UTC")
        # Full only after the reset itself: no card either.
        self.assertIsNone(card(self.projected(24 + 1)), "full at 01:00 on the 31st, after the reset")

    def test_its_ticket_clears_after_two_clean_runs(self):
        found = card(data())
        self.assertIn(self.CLEARS, found.ticket_body, "the ticket says what clears it")
        state, _ = doctor.update_state({}, [found], NOW)
        state["findings"][found.key]["ticket"] = "tracker:ticket 6779"
        later = data(readings=[("23:10", 0.01), ("23:50", 0.02)], now=datetime(2026, 12, 30, 23, 55, tzinfo=UTC),
                     resets=RESETS + timedelta(days=7), day=30)
        self.assertIn("plan_pace", doctor.checks_that_ran({**later, "checks": ["plan_pace"]}, {"results": {"x": {"status": "ok"}}}, []))
        previous, when = state, datetime(2026, 12, 30, 23, 55, tzinfo=UTC)
        for run in range(2):
            findings = [f for f in doctor.check_plan_pace(later, {"results": {}}) if f.check == "plan_pace"]
            self.assertEqual(findings, [])
            state, _ = doctor.update_state(previous, findings, when)
            doctor.track_clearing(previous, state, findings, {"plan_pace"}, when)
            previous, when = state, when + timedelta(hours=1)
        self.assertEqual([d["key"] for d in doctor.due_to_close(state)], ["plan_pace:account-3:2026-12-30"])


if __name__ == "__main__":
    unittest.main()
