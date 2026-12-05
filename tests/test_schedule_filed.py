"""A scheduled job's tickets that may start by themselves (docs/schedules.md,
"Starting a schedule's tickets"): a `shape: ticket` job's items of a kind
in `start_alone.kinds` go to the ghost tickets' intake as a request line
its file job writes for the digest, with provenance `schedule_filed`, which
policy.yml must list, and their own caps. No network."""

import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, CONTROL, NOW, FakeGitHub

import schedule
from agentlib import ghosttickets, planner, policy as policies, schedules
from test_ghost_tickets import POLICY, proposal

LISTED = POLICY.replace("provenance: [owner_verified, ghost_filed]", "provenance: [owner_verified, ghost_filed, schedule_filed]")


def schedule_line(entries, issue=88, run=None, user=ACTIONS_BOT, schedule_id="docs-keeper"):
    run = fx.schedule_run(schedule_id) if run is None else run
    return fx.comment(ghosttickets.request_comment(CONTROL, issue, 0, run, "schedule", entries), user=user, at=fx.ago(minutes=20))


def docs_fix(title="Document the new bar settings page", repo="app", **over):
    entry = proposal(title, kind="docs", paths=["docs/bar.md"], **over)
    entry["repo"] = repo
    return entry


class Policy(unittest.TestCase):
    def test_its_own_caps_and_it_must_be_listed(self):
        loaded = policies.parse(LISTED)
        self.assertIn(policies.SCHEDULE_FILED, loaded.provenance)
        self.assertEqual({k: loaded.schedule_limit(k) for k in policies.SCHEDULE_DEFAULTS}, policies.SCHEDULE_DEFAULTS)
        self.assertEqual(policies.parse(LISTED + "schedule_filed:\n  starts_per_day: 1\n").schedule_limit("starts_per_day"), 1)
        for bad in ("schedule_filed:\n  starts_per_day: 99\n", "schedule_filed:\n  depth: 1\n"):
            with self.assertRaises(policies.PolicyError, msg=bad):
                policies.parse(LISTED + bad)


class Lines(unittest.TestCase):
    def test_the_request_line_and_key_of_a_schedule(self):
        comment = schedule_line([docs_fix()])
        (entry,) = ghosttickets.request_entries([comment], ACTIONS_BOT)
        self.assertEqual((entry["repo"], entry["issue"], entry["pr"], entry["source"]), (CONTROL, 88, 0, "schedule"))
        made = ghosttickets.key(entry["run"], "schedule", 1)
        request = ghosttickets.as_request(entry["items"][0], made, (CONTROL, 88), "acme", "2026-11-30T00:00:00Z")
        self.assertEqual(request["source"]["provenance"], "schedule_filed")
        self.assertEqual(ghosttickets.filed_by({"source": "schedule", "schedule": "docs-keeper"}), 'the scheduled job "docs-keeper"')


class Intake(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo("site", public=True)
        self.gh.checks[("app", fx.TIP)] = [fx.check()]
        self.gh.commits[("app", "main")] = {"sha": fx.TIP}

    def plan(self, policy_text=LISTED, autostart=True):
        return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), ghost_policy={"policy": policies.parse(policy_text), "autostart": autostart})

    def filed(self, p):
        return [a for a in p["actions"] if a["type"] == "file_ghost_ticket"]

    def test_a_docs_fix_for_a_private_repository_starts_by_itself(self):
        self.gh.state_issue("Reviews", 4, [schedule_line([docs_fix()])])
        (found,) = self.filed(self.plan())
        self.assertEqual((found["outcome"], found["rule"], found["where"], found["key"].split("/")[2]), ("start", "start_alone.docs", "github", "schedule"))
        self.assertEqual(found["origin"]["repo"], CONTROL)
        self.assertEqual(found["who"]["schedule"], "docs-keeper")

    def test_not_listed_public_or_over_its_cap_proposes(self):
        self.gh.state_issue("Reviews", 4, [schedule_line([docs_fix()])])
        self.assertEqual(self.filed(self.plan(POLICY))[0]["rule"], "schedule.proposed", "a business that does not list it: today's behaviour")
        self.assertEqual(self.filed(self.plan(autostart=False))[0]["rule"], "autostart-off")
        self.gh.state_issue("Reviews", 4, [schedule_line([docs_fix(repo="site")])])
        self.assertEqual(self.filed(self.plan())[0]["outcome"], "never", "no GitHub issue in a public repository without a tracker")

    def test_its_starts_are_counted_apart_from_the_ghosts(self):
        from test_ghost_tickets import ghost_line

        mine = [ghost_line(f"ghost/{n}/schedule/1", issue=60 + n, outcome="start", rule="start_alone.docs", origin=(CONTROL, 80 + n),
                           title=f"Earlier schedule ticket {n} words") for n in range(3)]
        self.gh.state_issue("Ghost tickets", 9, mine)
        self.gh.state_issue("Reviews", 4, [schedule_line([docs_fix()])])
        self.assertEqual(self.filed(self.plan())[0]["rule"], "schedule.starts_per_day")
        ghosts = [ghost_line(f"ghost/{n}/author/1", issue=60 + n, outcome="start", rule="start_alone.fix", origin=("app", 100 + n),
                             title=f"Unrelated earlier {n} words") for n in range(3)]
        self.gh.state_issue("Ghost tickets", 9, ghosts)
        self.assertEqual(self.filed(self.plan())[0]["outcome"], "start", "the ghosts' starts do not use up the schedules'")

    def test_only_a_schedule_run_s_line_for_this_repository_counts(self):
        self.gh.state_issue("Reviews", 4, [schedule_line([docs_fix()], run=fx.work_run("app", 7)), schedule_line([docs_fix()], user="mallory")])
        self.assertEqual(self.filed(self.plan()), [])
        other = fx.comment(ghosttickets.request_comment("app", 7, 0, fx.schedule_run("docs-keeper"), "schedule", [docs_fix()]), user=ACTIONS_BOT,
                           at=fx.ago(minutes=20))
        self.gh.state_issue("Reviews", 4, [other])
        self.assertEqual(self.filed(self.plan()), [], "a schedule's line names this repository's digest")


class Routing(unittest.TestCase):
    def job(self, extra=""):
        return schedules.parse("docs-keeper", "---\nname: Docs keeper\nwhen: sat 07:00\ntools: [github-read]\nmay_file: 3\nfile_to: tracker\n"
                                              f"shape: ticket\n{extra}---\nCompare merged changes with the docs.\n")

    def test_kinds_that_may_start_go_to_the_intake_the_rest_to_the_tracker(self):
        listed = policies.parse(LISTED)
        self.assertEqual(schedule.startable(self.job(), listed), tuple(listed.start_kinds))
        self.assertEqual(schedule.startable(self.job(), policies.parse(POLICY)), ())
        self.assertEqual(schedule.startable(self.job("no_public: true\n"), listed), ())
        feature = dict(docs_fix("Add a bar settings page for the clock"), kind="feature")
        items, notes, scheduled = schedule.shaped_tracker_items([docs_fix(), feature], self.job(), fx.cfg(), schedule.startable(self.job(), listed))
        self.assertEqual(([i["title"] for i in items], [s["title"] for s in scheduled]), (["Add a bar settings page for the clock"], ["Document the new bar settings page"]))


if __name__ == "__main__":
    unittest.main()
