"""Which cause dominated the week GitHub cost us (control#5367, ticket 4464;
docs/shift-doctor.md, "What GitHub costs us").

The week of 2026-12-21 counted 6.7 h, all of it as "polling": 18 of 18
starts waited for a full Plan, the longest 49 minutes. In the same week 99 of
117 Plans yielded with no allowance (the Reviews ledger outgrew the store's
fetch on 20 Dec and every tick paged it from GitHub; the Dossier "Fleet
bottlenecks, measured (21 Dec)"). The part of a start's wait from the first
tick that yielded for the allowance to the full Plan is the allowance's: had
that tick planned, the start came then. The time before it is polling. These
tests replay that shape.

The plan lines are the shape the doctor's collection gives (scripts/doctor.py
`Collector.github_cost`: at, outcome, yielded, lagged), from the Plan cost
ledger's lines as scripts/plan.py writes them: a tick under the reserve
writes outcome=no_allowance yielded=no_allowance (or yielded=behind_pace when
woken), one that came too soon outcome=yielded yielded=too_soon."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import ghcost, markers

TAKEN = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


def at(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def plan(moment: datetime, outcome: str = "ok", yielded: str = "") -> dict:
    return {"at": iso(moment), "outcome": outcome, "yielded": yielded, "lagged": 0}


def start(labelled: datetime, began: datetime, issue: int) -> dict:
    return {"repo": "app", "issue": issue, "epoch": markers.epoch_of(labelled), "at": iso(began)}


def allowance_week() -> dict:
    """21 Dec: from 05:02 every tick yields with no allowance until the full
    Plan at 05:50; a start labelled at 05:01 waits 49 minutes for it, 48 of
    them past the first tick that yielded. Later
    a start labelled at 09:00 waits 6 minutes behind two too_soon yields, and
    one labelled at 11:00 is picked up a minute later."""
    plans = [plan(at("2026-12-21T04:55:00Z"))]
    plans += [plan(at("2026-12-21T05:02:00Z") + timedelta(minutes=5 * n), "no_allowance", "no_allowance") for n in range(8)]
    plans += [plan(at("2026-12-21T05:30:00Z"), "yielded", "behind_pace"), plan(at("2026-12-21T05:50:00Z"))]
    plans += [plan(at("2026-12-21T09:02:00Z"), "yielded", "too_soon"), plan(at("2026-12-21T09:04:00Z"), "yielded", "too_soon"),
              plan(at("2026-12-21T09:06:00Z")), plan(at("2026-12-21T11:01:00Z"))]
    starts = [start(at("2026-12-21T05:01:00Z"), at("2026-12-21T05:52:00Z"), 1),
              start(at("2026-12-21T09:00:00Z"), at("2026-12-21T09:08:00Z"), 2),
              start(at("2026-12-21T11:00:00Z"), at("2026-12-21T11:03:00Z"), 3)]
    return {"incidents": [], "plans": plans, "starts": starts, "our_runs": [], "check_waits": []}


class AStartHeldByTheAllowance(unittest.TestCase):
    def test_the_wait_through_allowance_yields_is_the_allowances_not_pollings(self):
        fig = ghcost.figures(allowance_week(), TAKEN)
        polling = fig["polling"]
        # Two starts waited over 2 minutes: 49 and 6 minutes, 0.9 h in all, as before.
        self.assertEqual((polling["count"], polling["starts"], polling["hours"]), (2, 3, 0.9))
        # 48 of the 49 minutes were past the 05:02 tick that yielded for the allowance; its first minute, and the 6, are polling.
        self.assertEqual((polling["held"], polling["held_hours"], polling["polled_hours"]), (1, 0.8, 0.1))
        # The total is unchanged: every delay is still GitHub's cost.
        self.assertEqual(fig["total_hours"], 0.9)

    def test_the_summary_and_evidence_say_how_much_was_the_allowance(self):
        fig = ghcost.figures(allowance_week(), TAKEN)
        said = ghcost.line(fig)
        self.assertIn("2 of 3 starts delayed (0.9 h: 0.8 h of it past a tick that yielded for the API allowance, 0.1 h by polling).", said)
        polling = next(line for line in ghcost.evidence(fig) if line.startswith("Polling: "))
        self.assertIn("2 of 3 starts waited for a full Plan, 0.9 h in all", polling)
        self.assertIn("1 of them waited past a tick that yielded for the API allowance, 0.8 h from that tick to the full Plan", polling)

    def test_too_soon_yields_alone_are_polling(self):
        week = allowance_week()
        week["starts"] = week["starts"][1:]
        fig = ghcost.figures(week, TAKEN)
        self.assertEqual((fig["polling"]["count"], fig["polling"]["held"], fig["polling"]["held_hours"]), (1, 0, 0.0))
        self.assertIn("1 of 2 starts delayed by polling (0.1 h).", ghcost.line(fig))

    def test_a_no_allowance_line_without_its_reason_still_counts(self):
        # A Plan that ran out of allowance mid-way (scripts/plan.py `no_allowance`) says outcome=no_allowance; its line carries
        # yielded=no_allowance too (plan.py's with_yield), but an older line may not.
        # Only such lines between the label and the full Plan: no behind_pace or no_allowance reason to fall back on.
        week = {"incidents": [], "our_runs": [], "check_waits": [],
                "plans": [plan(at("2026-12-21T05:00:00Z")), plan(at("2026-12-21T05:10:00Z"), "no_allowance"),
                          plan(at("2026-12-21T05:40:00Z"))],
                "starts": [start(at("2026-12-21T05:05:00Z"), at("2026-12-21T05:42:00Z"), 1)]}
        polling = ghcost.figures(week, TAKEN)["polling"]
        self.assertEqual((polling["held"], polling["held_hours"]), (1, 0.5))


class TheCauseThatDominated(unittest.TestCase):
    def cause(self, week) -> str:
        fig = ghcost.figures(week, TAKEN)
        return next(line for line in ghcost.evidence(fig) if line.startswith("Dominant cause: "))

    def test_dominant_the_allowance_with_the_change_that_answers_it(self):
        line = self.cause(allowance_week())
        self.assertTrue(line.startswith("Dominant cause: the API allowance, 0.8 of 0.9 h measured."), line)
        self.assertIn("ticket 732", line)

    def test_dominant_polling_names_the_event_bus(self):
        week = allowance_week()
        week["starts"] = week["starts"][1:]
        line = self.cause(week)
        self.assertTrue(line.startswith("Dominant cause: polling, 0.1 of 0.1 h measured."), line)
        self.assertIn("ticket 727", line)

    def test_dominant_the_outage(self):
        week = allowance_week()
        week["starts"] = []
        week["incidents"] = [{"name": "Incident with Actions", "impact": "major", "components": ["Actions"],
                              "started_at": "2026-12-22T08:00:00Z", "resolved_at": "2026-12-22T10:00:00Z", "link": ""}]
        week["our_runs"] = [{"id": 1, "created_at": "2026-12-22T08:30:00Z", "run_started_at": "2026-12-22T08:45:00Z",
                             "status": "completed", "conclusion": "success"}]
        line = self.cause(week)
        self.assertTrue(line.startswith("Dominant cause: the outage, 2 of 2 h measured."), line)

    def test_dominant_none_when_nothing_cost_anything(self):
        week = allowance_week()
        week["starts"] = []
        self.assertTrue(self.cause(week).startswith("Dominant cause: none, nothing cost us time this week"))

    def test_dominant_not_known_when_a_source_could_not_be_read(self):
        week = allowance_week()
        week["starts"], week["unread"] = [], ["the Runs ledger"]
        self.assertEqual(self.cause(week), "Dominant cause: not known. Nothing measured cost us time, but 1 source(s) could not be read "
                                           "(the Runs ledger).")
        week["incidents"] = None
        self.assertIn("githubstatus.com's incident history", self.cause(week))

    def test_dominant_says_what_it_did_not_count(self):
        week = allowance_week()
        week["incidents"] = None
        line = self.cause(week)
        self.assertTrue(line.startswith("Dominant cause: the API allowance"), line)
        self.assertTrue(line.endswith("Not counted, as unread: githubstatus.com's incident history."), line)

    def test_dominant_is_ranked_before_rounding(self):
        # The outage while work waited, 54 min (0.9 h), and a start held 56 min past a tick that yielded (0.93 h, shown 0.9):
        # rounded they tie and the outage, named first, would win; measured, the allowance is larger.
        week = {"our_runs": [{"id": 1, "created_at": "2026-12-22T08:10:00Z", "run_started_at": "2026-12-22T08:20:00Z",
                              "status": "completed", "conclusion": "success"}],
                "incidents": [{"name": "Incident with Actions", "impact": "minor", "components": ["Actions"],
                               "started_at": "2026-12-22T08:00:00Z", "resolved_at": "2026-12-22T08:54:00Z", "link": ""}],
                "check_waits": [],
                "plans": [plan(at("2026-12-21T05:00:00Z")), plan(at("2026-12-21T05:01:00Z"), "no_allowance", "no_allowance"),
                          plan(at("2026-12-21T05:57:00Z"))],
                "starts": [start(at("2026-12-21T05:00:30Z"), at("2026-12-21T05:58:00Z"), 1)]}
        fig = ghcost.figures(week, TAKEN)
        self.assertEqual((fig["outage"]["hours"], fig["polling"]["held_hours"]), (0.9, 0.9))
        self.assertTrue(self.cause(week).startswith("Dominant cause: the API allowance, 0.9 of"), self.cause(week))


if __name__ == "__main__":
    unittest.main()
