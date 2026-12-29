"""The shift doctor's `plan_incremental` check (agentlib/doctor.py): a
tick whose incremental Plan differed from GitHub files one ticket a day."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401 - puts scripts/ on the path

from agentlib import doctor, plancost, schedules

SAME = {"run": 1, "at": "2026-12-14T02:00:00Z", "mode": "shadow", "same": 40, "differ": 0, "answered": 0, "lists": [3, 0, 0], "kinds": {"comments": [40, 0]}}


class Check(unittest.TestCase):
    def test_agreeing_ticks_say_nothing_before_a_whole_day(self):
        self.assertEqual(doctor.check_plan_incremental({"incremental_ticks": [SAME] * 3, "control_repo": "control",
                                                        "taken_at": "2026-12-14T03:00:00Z"}), [])
        self.assertEqual(doctor.check_plan_incremental({}), [])

    def day(self, **change):
        """A day of shadow ticks, one every ten minutes up to 03:00Z, newest first."""
        from datetime import datetime, timedelta, timezone
        end = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)
        return [dict(SAME, run=n, at=(end - timedelta(minutes=10 * n)).strftime("%Y-%m-%dT%H:%M:%SZ"), **change) for n in range(144)]

    def test_a_whole_day_that_agreed_files_the_switch_once(self):
        github = {"incremental_ticks": self.day(), "control_repo": "control", "taken_at": "2026-12-15T03:05:00Z"}
        (ticket,) = doctor.check_plan_incremental(github)
        self.assertEqual((ticket.key, ticket.action, ticket.lane, ticket.facts), ("plan_incremental:switch", "ticket", "coordinator", {"switch": "on"}))
        self.assertEqual(ticket.ticket_title, "Switch the incremental Plan on")
        self.assertLessEqual(len(ticket.ticket_title), 70)
        for heading in ("## What this is", "## Why it matters", "## If you accept", "## If you decline", "## Size and risk", "## Who raised it",
                        "## Details for whoever does the work", "## Done when"):
            self.assertIn(heading, ticket.ticket_body)
        self.assertIn('+  incremental: "on"', ticket.ticket_body, "the one-line change")
        self.assertIn("5760 per-issue read(s) answered the same", ticket.summary)

    def test_late_reads_block_nothing_and_a_difference_still_does(self):
        """`incr_late`: GitHub's answer had only caught up, or changed
        during the tick (agentlib/incremental.py `late`). The switch is still
        filed, and says them; a difference beside them is the other ticket."""
        github = {"control_repo": "control", "taken_at": "2026-12-15T03:05:00Z"}
        late = self.day()
        late[3] = dict(late[3], late=2)
        late[9] = dict(late[9], late=1)
        (ticket,) = doctor.check_plan_incremental(dict(github, incremental_ticks=late))
        self.assertEqual(ticket.key, "plan_incremental:switch")
        self.assertIn("(3 late: GitHub's answer caught up", ticket.summary)
        late[5] = dict(late[5], differ=1, kinds={"issue_events": [39, 1]})
        (ticket,) = doctor.check_plan_incremental(dict(github, incremental_ticks=late))
        self.assertEqual(ticket.key, "plan_incremental:differ")
        self.assertIn("issue_events 1", ticket.summary)

    def test_no_switch_without_a_whole_day_enough_reads_or_when_already_on(self):
        github = {"control_repo": "control", "taken_at": "2026-12-15T03:05:00Z"}
        self.assertEqual(doctor.check_plan_incremental(dict(github, incremental_ticks=self.day()[:100])), [], "under a day")
        self.assertEqual(doctor.check_plan_incremental(dict(github, incremental_ticks=self.day(same=1))), [], "too few comparisons")
        self.assertEqual(doctor.check_plan_incremental(dict(github, incremental_ticks=self.day()[::3])), [], "too few ticks")
        on = self.day()
        on[0] = dict(on[0], mode="on")
        self.assertEqual(doctor.check_plan_incremental(dict(github, incremental_ticks=on)), [], "already on")
        bad = self.day()
        bad[5] = dict(bad[5], differ=1, kinds={"issue_edits": [39, 1]})
        (ticket,) = doctor.check_plan_incremental(dict(github, incremental_ticks=bad))
        self.assertEqual(ticket.key, "plan_incremental:differ", "a difference is the other ticket, with its kinds")
        self.assertIn("issue_edits 1", ticket.summary)

    def test_a_planted_difference_files_one_ticket(self):
        bad = dict(SAME, run=2, differ=2, kinds={"comments": [38, 2]})
        github = {"incremental_ticks": [bad, SAME, dict(bad, run=3)], "control_repo": "control", "taken_at": "2026-12-14T03:00:00Z"}
        (ticket,) = doctor.check_plan_incremental(github)
        self.assertEqual((ticket.action, ticket.repo, ticket.severity, ticket.lane), ("ticket", "control", "slow", "coordinator"))
        self.assertEqual(ticket.facts, {"day": "2026-12-14"}, "once a day")
        self.assertIn("2 of 3 tick(s)", ticket.summary)
        self.assertIn("comments 4", ticket.summary)
        self.assertNotIn("`on` is answering", ticket.ticket_body)

    def test_on_is_blocking_and_says_how_to_step_back(self):
        (ticket,) = doctor.check_plan_incremental({"incremental_ticks": [dict(SAME, mode="on", differ=1)], "control_repo": "control"})
        self.assertEqual(ticket.severity, "block")
        self.assertIn("`on` is answering from memory", ticket.ticket_body)
        self.assertIn("plan.incremental_skip", ticket.ticket_body)

    def test_a_since_list_difference_counts(self):
        (ticket,) = doctor.check_plan_incremental({"incremental_ticks": [dict(SAME, lists=[2, 1, 0])], "control_repo": "control"})
        self.assertIn("since-lists 2/1/0", " ".join(ticket.evidence))

    def test_it_is_registered(self):
        self.assertIn("plan_incremental", [name for name, _ in doctor.CHECKS])
        self.assertIn("plan_incremental", schedules.DOCTOR_CHECKS)
        self.assertIn("plan_incremental", doctor.CONTROL_REPO_CHECKS)


class Line(unittest.TestCase):
    def test_the_cost_line_gives_the_numbers_back(self):
        from test_plan_cost import ACTIONS_BOT, SAMPLE
        cost = dict(SAMPLE, incremental={"mode": "on", "same": 5, "differ": 1, "late": 2, "objects": 3, "kinds": {"comments": [5, 1]}, "lists": [2, 0, 1],
                                         "answered": 9})
        line = plancost.ledger_line(cost)
        self.assertIn(" incr_late=2 ", line)
        self.assertIn(" incr_saved=8 ", line, "late reads are reads memory could have answered")
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line}], ACTIONS_BOT)
        self.assertEqual(entry["incremental"], {"mode": "on", "same": 5, "differ": 1, "late": 2, "answered": 9, "lists": [2, 0, 1], "kinds": {"comments": (5, 1)}})
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": line.replace(" incr_late=2", "")}], ACTIONS_BOT)
        self.assertEqual(entry["incremental"]["late"], 0, "a line from before late was counted")
        (entry,) = plancost.entries([{"user": {"login": ACTIONS_BOT}, "body": plancost.ledger_line(SAMPLE)}], ACTIONS_BOT)
        self.assertIsNone(entry["incremental"], "off, or a line from before")


PRS = {"same": 5, "differ": 0, "moved": 1, "late": 0, "unknown": 2, "saved": 5, "bus": "ok", "kinds": {"pull": [3, 0], "pulls_for_branch": [2, 0]}}


class PullRequests(unittest.TestCase):
    """The pull request reads' shadow (agentlib/prshadow.py), in the same check."""

    def day(self, prs=PRS, **change):
        from datetime import datetime, timedelta, timezone
        end = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)
        # Per-issue numbers too few for that switch: only the pull requests' tickets below.
        return [dict(SAME, same=1, run=n, at=(end - timedelta(minutes=10 * n)).strftime("%Y-%m-%dT%H:%M:%SZ"), prs=dict(prs), **change) for n in range(144)]

    def check(self, ticks):
        return doctor.check_plan_incremental({"incremental_ticks": ticks, "control_repo": "control", "taken_at": "2026-12-15T03:05:00Z"})

    def test_a_whole_day_that_agreed_asks_for_nothing(self):
        """No event says that a pull request stopped being mergeable, so no count makes memory safe for it."""
        self.assertEqual(self.check(self.day()), [])

    def test_a_difference_files_its_kinds(self):
        ticks = self.day()
        ticks[3] = dict(ticks[3], prs=dict(PRS, differ=2, kinds={"pull_files": [0, 2]}))
        (ticket,) = self.check(ticks)
        self.assertEqual((ticket.key, ticket.severity, ticket.ticket_title), ("plan_incremental:prs_differ", "slow",
                                                                            "Find why pull requests changed with no event on the bus (2026-12-15)"))
        self.assertIn("pull_files 2", ticket.summary)
        ticks[3] = dict(ticks[3], prs=dict(PRS, differ=2, mode="on", kinds={"pull_files": [0, 2]}))
        (ticket,) = self.check(ticks)
        self.assertEqual(ticket.severity, "block", "in `on` a decision may have used the old answer")
        self.assertIn('back to `"shadow"`', ticket.ticket_body)

    def test_both_shadows_file_their_own(self):
        ticks = self.day()
        ticks[3] = dict(ticks[3], differ=1, kinds={"issue_edits": [0, 1]}, prs=dict(PRS, differ=1, kinds={"pull": [0, 1]}))
        self.assertEqual(sorted(f.key for f in self.check(ticks)), ["plan_incremental:differ", "plan_incremental:prs_differ"])

    def test_the_line_reads_back(self):
        from agentlib import incremental
        objects = incremental.Objects()
        objects.pulls.compare = True
        objects.pulls.counts.update(same=4, differ=1, moved=2, saved=4)
        objects.pulls.kinds = {"pull": [4, 1]}
        cost = plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 7, None), objects, "shadow")
        line = plancost.ledger_line(cost)
        (entry,) = plancost.entries([{"user": {"login": "github-actions[bot]"}, "body": line, "created_at": "2026-12-14T10:00:00Z"}], "github-actions[bot]")
        self.assertEqual(entry["incremental"]["prs"], {"same": 4, "differ": 1, "moved": 2, "late": 0, "unknown": 0, "saved": 4, "answered": 0,
                                                       "bus": "none", "kinds": {"pull": (4, 1)}, "mode": "shadow"})
        objects.pulls.mode, objects.pulls.counts["answered"] = "on", 3
        line = plancost.ledger_line(plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 8, None), objects, "shadow"))
        (entry,) = plancost.entries([{"user": {"login": "github-actions[bot]"}, "body": line, "created_at": "2026-12-14T10:00:00Z"}], "github-actions[bot]")
        self.assertEqual((entry["incremental"]["prs"]["mode"], entry["incremental"]["prs"]["answered"]), ("on", 3))


# About 8 settled reads a tick judged the same, as on 2026-12-14.
CHECKS = {"same": 8, "differ": 0, "moved": 2, "pending": 3, "unknown": 0, "saved": 8, "bus": "ok", "kinds": {"check_runs": [4, 0], "statuses": [4, 0]}}


class Checks(unittest.TestCase):
    """The check reads' shadow (agentlib/checkshadow.py), in the same check."""

    def day(self, checks=CHECKS, count=144):
        from datetime import datetime, timedelta, timezone
        end = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)
        # Per-issue numbers too few for that switch, and no pull request shadow: only the checks' tickets below.
        return [dict(SAME, same=1, run=n, at=(end - timedelta(minutes=10 * n)).strftime("%Y-%m-%dT%H:%M:%SZ"), checks=dict(checks)) for n in range(count)]

    def check(self, ticks):
        return doctor.check_plan_incremental({"incremental_ticks": ticks, "control_repo": "control", "taken_at": "2026-12-15T03:05:00Z"})

    def test_a_whole_day_that_agreed_files_the_switch(self):
        (ticket,) = self.check(self.day())
        self.assertEqual((ticket.key, ticket.lane, ticket.severity, ticket.facts), ("plan_incremental:checks_switch", "coordinator", "info", {"switch": "checks"}))
        self.assertEqual(ticket.ticket_title, "Answer the engine's check reads from memory")
        for heading in ("## What this is", "## Why it matters", "## If you accept", "## If you decline", "## Size and risk", "## Who raised it",
                        "## Details for whoever does the work", "## Done when"):
            self.assertIn(heading, ticket.ticket_body)
        self.assertIn("1152 settled check read(s) memory would have answered as GitHub did and 0 differently", ticket.summary)
        self.assertIn('-  incremental_checks: "shadow"\n+  incremental_checks: "on"', ticket.ticket_body, "the one-line change")
        self.assertIn("About 8 of each Plan's GitHub calls", ticket.ticket_body)
        self.assertEqual(self.check(self.day(checks=dict(CHECKS, mode="on"))), [], "already on: nothing to switch")

    def test_the_fewest_ticks_of_a_day_at_eight_a_tick_are_enough(self):
        from datetime import datetime, timedelta, timezone
        end = datetime(2026, 12, 15, 3, 0, tzinfo=timezone.utc)
        ticks = [dict(SAME, same=1, run=n, at=(end - timedelta(minutes=20 * n)).strftime("%Y-%m-%dT%H:%M:%SZ"), checks=dict(CHECKS)) for n in range(72)]
        self.assertEqual([t.key for t in self.check(ticks)], ["plan_incremental:checks_switch"], "72 ticks over the day, 576 the same")
        self.assertEqual(self.check([dict(t, checks=dict(CHECKS, same=4)) for t in ticks]), [], "288: under doctor.CHECKS_COMPARISONS")

    def test_no_switch_without_the_bus_a_whole_day_or_enough_reads(self):
        ticks = self.day()
        ticks[100] = dict(ticks[100], checks=dict(CHECKS, bus="none"))
        self.assertEqual(self.check(ticks), [], "a tick without the bus")
        self.assertEqual(self.check(self.day()[:100]), [], "under a day")
        self.assertEqual(self.check(self.day(checks=dict(CHECKS, same=2))), [], "too few the same")
        ticks = self.day()
        ticks[0] = {k: v for k, v in ticks[0].items() if k != "checks"}
        self.assertEqual(self.check(ticks), [], "a tick from before the shadow")

    def test_a_difference_files_its_kinds(self):
        ticks = self.day()
        ticks[3] = dict(ticks[3], checks=dict(CHECKS, differ=2, kinds={"statuses": [2, 2]}))
        (ticket,) = self.check(ticks)
        self.assertEqual((ticket.key, ticket.severity, ticket.ticket_title, ticket.facts),
                         ("plan_incremental:checks_differ", "slow", "Find why checks changed with no event on the bus (2026-12-15)", {"day": "2026-12-15"}))
        self.assertIn("statuses 2", ticket.summary)
        self.assertNotIn("## What to do now", ticket.ticket_body)
        ticks[3] = dict(ticks[3], checks=dict(CHECKS, differ=2, mode="on", kinds={"statuses": [2, 2]}))
        (ticket,) = self.check(ticks)
        self.assertEqual(ticket.severity, "block", "in `on` a decision may have used the old answer")
        self.assertIn("## What to do now", ticket.ticket_body)
        self.assertIn('back to `"shadow"`', ticket.ticket_body)

    def test_every_shadow_files_its_own(self):
        ticks = self.day()
        ticks[3] = dict(ticks[3], differ=1, kinds={"issue_edits": [0, 1]}, prs=dict(PRS, differ=1, kinds={"pull": [0, 1]}),
                        checks=dict(CHECKS, differ=1, kinds={"check_runs": [3, 1]}))
        self.assertEqual(sorted(f.key for f in self.check(ticks)),
                         ["plan_incremental:checks_differ", "plan_incremental:differ", "plan_incremental:prs_differ"])

    def test_the_line_reads_back(self):
        from agentlib import incremental
        objects = incremental.Objects()
        objects.checks.compare, objects.checks.mode = True, "shadow"
        objects.checks.counts.update(same=6, differ=1, moved=2, pending=3, saved=6)
        objects.checks.kinds = {"statuses": [6, 1]}
        line = plancost.ledger_line(plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 7, None), objects, "shadow"))
        (entry,) = plancost.entries([{"user": {"login": "github-actions[bot]"}, "body": line, "created_at": "2026-12-14T10:00:00Z"}], "github-actions[bot]")
        self.assertEqual(entry["incremental"]["checks"], {"same": 6, "differ": 1, "moved": 2, "pending": 3, "unknown": 0, "saved": 6, "answered": 0,
                                                          "bus": "none", "kinds": {"statuses": (6, 1)}, "mode": "shadow"})
        objects.checks.mode, objects.checks.counts["answered"] = "on", 5
        line = plancost.ledger_line(plancost.with_incremental(plancost.Clock(None).snapshot("ok", None, 8, None), objects, "shadow"))
        (entry,) = plancost.entries([{"user": {"login": "github-actions[bot]"}, "body": line, "created_at": "2026-12-14T10:00:00Z"}], "github-actions[bot]")
        self.assertEqual((entry["incremental"]["checks"]["mode"], entry["incremental"]["checks"]["answered"]), ("on", 5))


if __name__ == "__main__":
    unittest.main()
