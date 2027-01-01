"""A larger plan leaves no issue without work (ticket 2257, control#2749; the
follow-up to a reviewer's finding on control#2310's scale test, which only
checked that none of its 30 issues was parked).

Thirty ready issues go to the planner. A business runs at most 20 work steps
at once (agentlib/config.py LIMIT_RANGES `max_parallel_work`), so the first
plan starts 20 and queues the other 10 for a slot; once those 20 are done, the
next plan starts the 10. Every input issue must get exactly one work step: an
issue the planner drops without parking it fails here, where a check for
parked issues alone would pass."""

import unittest
from unittest import mock

import fake_github as fx

from agentlib import planner

ISSUES = list(range(101, 131))
CAP = 20  # the highest `max_parallel_work` business.yml accepts


def ready_repo():
    gh = fx.FakeGitHub()
    gh.add_repo("app")
    for number in ISSUES:
        gh.add_issue("app", number, labels=("agent-ready",))
        gh.events[("app", number)] = [fx.labeled("agent-ready")]
    return gh


def plan(gh):
    return planner.build_plan(fx.cfg(max_parallel_work=CAP, max_new_work_per_tick=len(ISSUES)), gh, fx.NOW, 2, [])


def started(p):
    return [a["issue"] for a in p["actions"] if a["type"] == "work" and a.get("repo") == "app"]


def plans_until_quiet(gh, ticks=3):
    """The plans of successive ticks; after each, the issues it started are
    done (closed: off the fake's list), freeing their slots."""
    plans = []
    for _ in range(ticks):
        p = plan(gh)
        plans.append(p)
        done = set(started(p))
        gh.items["app"] = [i for i in gh.items["app"] if i["number"] not in done]
    return plans


def without_work(plans):
    """The input issues no plan gave a work step."""
    given = {number for p in plans for number in started(p)}
    return [number for number in ISSUES if number not in given]


class ThirtyIssues(unittest.TestCase):
    def test_every_one_of_thirty_issues_gets_a_work_step(self):
        plans = plans_until_quiet(ready_repo())
        self.assertEqual(without_work(plans), [], "every input issue has a work step")
        every = [number for p in plans for number in started(p)]
        self.assertEqual(sorted(every), ISSUES, "each issue started once, none twice")
        first = plans[0]
        self.assertEqual(len(started(first)), CAP, "the first plan fills every slot")
        queued = sorted(w["number"] for w in first["waiting"] if w["repo"] == "app" and w["kind"] == "queued")
        self.assertEqual(queued, sorted(set(ISSUES) - set(started(first))), "the rest wait for a slot, named")
        self.assertEqual(sorted(started(plans[1])), queued, "the next plan starts exactly the ten queued, once slots are free")
        self.assertEqual([w for p in plans for w in p["waiting"] if w["repo"] == "app" and w["kind"] == "parked"], [])

    def test_an_issue_the_planner_drops_is_caught(self):
        # A planner that silently skips one issue (no work step, not parked):
        # the check above must name it.
        real = planner._Planner.dispatch_work

        def drop_117(self, repo, issue, *args, **kwargs):
            return False if issue == 117 else real(self, repo, issue, *args, **kwargs)

        with mock.patch.object(planner._Planner, "dispatch_work", drop_117):
            plans = plans_until_quiet(ready_repo())
        self.assertEqual(without_work(plans), [117])
        self.assertEqual([w for p in plans for w in p["waiting"] if w["repo"] == "app" and w["kind"] == "parked"], [],
                         "a check for parked issues alone would have passed")


if __name__ == "__main__":
    unittest.main()
