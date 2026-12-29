"""The lab PRs from the bus (agentlib/labpulls.py; control#2863, F4; docs/how-it-works.md,
"Approved work through the lab"): the forge's events fold into one line per ticket, the
Plan says where a change in the lab stands, and its Plane item gets the "Lab PR" link,
with no read of the forge or of GitHub."""

import dataclasses
from datetime import timedelta
import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub
from agentlib import labpulls, mergequeue, planner

import test_plane as tp

OPENED = {"repo": "acme/app", "number": 4, "type": "pull_request.opened", "at": "2026-12-22T04:00:00Z", "branch": "agent/issue-501",
          "state": "open", "sha": "1c24633", "item": "ACME-7", "sender": "ghost"}


class Fold(unittest.TestCase):
    def test_one_line_per_ticket_newest_state_and_review(self):
        events = [OPENED, dict(OPENED, type="review.rejected", at="2026-12-22T04:01:00Z"),
                  dict(OPENED, type="pull_request.synchronized", sha="2d35744", item=None),
                  dict(OPENED, type="review.approved", at="2026-12-22T04:05:00Z", sha="2d35744")]
        line = labpulls.fold(events)[("app", 501)]
        self.assertEqual((line["number"], line["state"], line["review"], line["sha"], line["item"], line["owner"]),
                         (4, "open", "approved", "2d35744", "ACME-7", "acme"))
        self.assertEqual(labpulls.words(line), "lab PR #4 is open, approved in review")
        merged = labpulls.fold(events + [dict(OPENED, type="pull_request.closed", state="merged", sha="2d35744")])[("app", 501)]
        self.assertEqual(labpulls.words(merged), "lab PR #4 is landed, approved in review")

    def test_a_newer_lab_pr_wins_and_odd_events_are_left_out(self):
        events = [dict(OPENED, number=5), OPENED, dict(OPENED, branch="feature/x", number=9), dict(OPENED, branch=None, number=9),
                  dict(OPENED, repo="nope", number=9), dict(OPENED, number=True), "x"]
        self.assertEqual({k: v["number"] for k, v in labpulls.fold([dict(e, type="pull_request.opened") if isinstance(e, dict) else e
                                                                      for e in events]).items()}, {("app", 501): 5})

    def test_a_push_takes_the_review_away_and_each_change_of_stage_is_a_turn(self):
        approved = labpulls.fold([OPENED, dict(OPENED, type="review.approved")])[("app", 501)]
        self.assertEqual((labpulls.stage(approved), approved["turn"]), ("approved", 1))
        synced = labpulls.fold([OPENED, dict(OPENED, type="review.approved"), dict(OPENED, type="pull_request.synchronized", sha="2222222")])[("app", 501)]
        self.assertEqual((synced["review"], labpulls.stage(synced), synced["turn"]), ("", "open", 2))
        again = labpulls.fold([OPENED, dict(OPENED, type="review.approved"), dict(OPENED, type="review.rejected"),
                               dict(OPENED, type="pull_request.synchronized", sha="2222222"), dict(OPENED, type="review.approved", sha="2222222")])[("app", 501)]
        self.assertEqual((labpulls.stage(again), again["turn"]), ("approved", 4))

    def test_a_review_counts_only_at_its_commit_and_only_a_ghosts(self):
        # An event at another commit, even with its push missed, takes the approval away.
        moved = labpulls.fold([OPENED, dict(OPENED, type="review.approved"), dict(OPENED, type="comment.created", sha="3333333")])[("app", 501)]
        self.assertEqual(moved["review"], "")
        person = labpulls.fold([OPENED, dict(OPENED, type="review.approved", sender="person")])[("app", 501)]
        self.assertEqual(person["review"], "")
        no_commit = labpulls.fold([OPENED, dict(OPENED, type="review.approved", sha=None)])[("app", 501)]
        self.assertEqual(no_commit["review"], "")
        overruled = labpulls.fold([OPENED, dict(OPENED, type="review.approved"), dict(OPENED, type="review.rejected", sha=None)])[("app", 501)]
        self.assertEqual(overruled["review"], "", "a newer decision with no commit takes the approval away")

    def test_later_events_are_matched_by_the_lab_prs_number_whatever_branch_they_name(self):
        line = labpulls.fold([OPENED, dict(OPENED, type="review.approved"),
                              dict(OPENED, type="pull_request.synchronized", sha="2222222", branch=None)])[("app", 501)]
        self.assertEqual((line["review"], line["sha"]), ("", "2222222"))
        other = labpulls.fold([OPENED, dict(OPENED, number=8, type="review.approved", branch=None)])[("app", 501)]
        self.assertEqual(other["review"], "", "another lab PR's review is not this one's")

    def test_a_persons_pull_request_on_the_branch_is_not_the_lab_pr(self):
        self.assertEqual(labpulls.fold([dict(OPENED, sender="person")]), {})
        self.assertEqual(labpulls.fold([OPENED, dict(OPENED, number=9, sender="person")])[("app", 501)]["number"], 4)

    def test_current_leaves_out_a_closed_one_and_one_from_before_the_label(self):
        line = labpulls.fold([OPENED])[("app", 501)]
        self.assertIs(labpulls.current(line), line)
        self.assertIsNone(labpulls.current(dict(line, state="closed")))
        self.assertIsNotNone(labpulls.current(dict(line, state="merged")))
        self.assertIsNone(labpulls.current(line, since="2026-12-22T05:00:00Z"))
        self.assertIs(labpulls.current(line, since="2026-12-22T03:00:00Z"), line)
        self.assertIsNone(labpulls.current(None))

    def test_nothing_of_a_lab_pr_opened_before_the_window(self):
        # A comment two days on, with its approval out of the read's window: never "open", nothing said.
        self.assertEqual(labpulls.fold([dict(OPENED, type="comment.created"), dict(OPENED, type="pull_request.closed", state="merged")]), {})

    def test_load_needs_a_whole_read(self):
        self.assertEqual(labpulls.load({"lab_pulls": {"complete": False, "events": [OPENED]}}), {})
        self.assertEqual(labpulls.load({}), {})
        self.assertIn(("app", 501), labpulls.load({"lab_pulls": {"complete": True, "events": [OPENED]}}))

    def test_its_page_only_with_the_forges_web_address(self):
        line = labpulls.fold([OPENED])[("app", 501)]
        self.assertEqual(labpulls.url("https://forge.lab", line, "app"), "https://forge.lab/acme-work/app/pulls/4")
        self.assertEqual(labpulls.url("", line, "app"), "")
        self.assertEqual(labpulls.url("http://forge.lab", line, "app"), "")
        self.assertEqual(labpulls.url("https://Forge.Lab:8443/", line, "app"), "https://Forge.Lab:8443/acme-work/app/pulls/4")


class ThePlan(tp.Base):
    def setUp(self):
        super().setUp()
        self.ledger(tp.ledger_line())
        self.mirror(labels=("agent-filed", "agent-plane", "agent-ready", mergequeue.LAB_LABEL))

    def plan_with(self, lab):
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), lab_pulls=lab)

    def test_the_wait_says_where_its_lab_pr_stands(self):
        lab = labpulls.fold([OPENED, dict(OPENED, type="review.approved")])
        found = [w for w in self.plan_with(lab)["waiting"] if w["number"] == 501]
        self.assertEqual(found[0]["kind"], "lab-pr")
        self.assertIn("lab PR #4 is open, approved in review", found[0]["why"])

    def test_its_plane_item_gets_the_lab_pr_link(self):
        lab = labpulls.fold([OPENED, dict(OPENED, type="review.approved")])
        self.cfg = dataclasses.replace(self.cfg, sessions_forge_web="https://forge.lab")
        (update,) = self.plan_with(lab)["plane_updates"]
        self.assertEqual(update["key"], "lab/app/501/4-approved-1")
        self.assertRegex(update["key"], r"^[a-z]{1,12}(/[A-Za-z0-9._-]{1,100}){1,4}$", "the broker's key shape (broker.py _PLANE_KEY_RE)")
        self.assertEqual(update["links"], [{"title": "GitHub: app#501", "url": "https://github.com/acme/app/issues/501"},
                                           {"title": "Lab PR", "url": "https://forge.lab/acme-work/app/pulls/4"}])
        self.assertIn("Approved, and in the lab: its lab PR #4 is open, approved in review.", update["text"])
        # A new state is a new update; without the forge's address, no link.
        self.cfg = dataclasses.replace(self.cfg, sessions_forge_web="")
        (later,) = self.plan_with(labpulls.fold([OPENED, dict(OPENED, type="pull_request.closed", state="merged")]))["plane_updates"]
        self.assertEqual((later["key"], len(later["links"])), ("lab/app/501/4-landed-1", 1))
        (back,) = self.plan_with(labpulls.fold([OPENED, dict(OPENED, type="review.rejected")]))["plane_updates"]
        self.assertEqual(back["key"], "lab/app/501/4-sentback-1")
        # Approved, sent back, approved again: a new key each time, so the tracker hears the last.
        keys = [self.plan_with(labpulls.fold([OPENED, *steps]))["plane_updates"][0]["key"] for steps in (
            [dict(OPENED, type="review.approved")],
            [dict(OPENED, type="review.approved"), dict(OPENED, type="review.rejected")],
            [dict(OPENED, type="review.approved"), dict(OPENED, type="review.rejected"), dict(OPENED, type="review.approved")])]
        self.assertEqual(keys, ["lab/app/501/4-approved-1", "lab/app/501/4-sentback-2", "lab/app/501/4-approved-3"])
        # A lab PR the lane closed without landing says nothing: it is as before until a new one opens.
        (closed,) = self.plan_with(labpulls.fold([OPENED, dict(OPENED, type="pull_request.closed", state="closed")]))["plane_updates"]
        self.assertEqual(closed["key"], "picked/app/501")

    def test_a_lab_pr_from_before_the_newest_run_started_is_not_its_item_s(self):
        lab = labpulls.fold([OPENED, dict(OPENED, type="pull_request.closed", state="merged")])
        with mock.patch.object(planner._Planner, "last_start_iso", return_value="2026-12-22T05:00:00Z"):
            (update,) = self.plan_with(lab)["plane_updates"]
        self.assertEqual(update["key"], "picked/app/501", "a retry after relabelling: the earlier attempt's lab PR is not this one")
        with mock.patch.object(planner._Planner, "last_start_iso", return_value="2026-12-22T03:00:00Z"):
            (update,) = self.plan_with(lab)["plane_updates"]
        self.assertEqual(update["key"], "lab/app/501/4-landed-1")

    def test_a_real_runs_ledger_start_after_the_lab_pr_hides_it(self):
        from agentlib import markers
        lab = labpulls.fold([OPENED, dict(OPENED, type="pull_request.closed", state="merged")])
        start = markers.run_marker("start", "app", 501, "20261222T000000Z", "new", 1, "c" * 32, run=fx.TICK_RUN)
        self.gh.run_ledger(fx.comment(start, user=fx.ACTIONS_BOT, at="2026-12-22T05:00:00Z"))
        (update,) = self.plan_with(lab)["plane_updates"]
        self.assertNotEqual(update["key"].split("/")[0], "lab", "the ledger's newer start: an earlier attempt's lab PR")
        self.gh.control_issues.clear()
        start_before = fx.comment(start, user=fx.ACTIONS_BOT, at="2026-12-22T03:00:00Z")
        self.gh.run_ledger(start_before)
        self.ledger(tp.ledger_line())
        (update,) = self.plan_with(lab)["plane_updates"]
        self.assertEqual(update["key"], "lab/app/501/4-landed-1")

    def test_the_newest_start_of_the_issue(self):
        p = planner._Planner.__new__(planner._Planner)
        at = lambda **k: NOW - timedelta(**k)  # noqa: E731
        p.run_lines = [{"repo": "app", "issue": 501, "kind": "start", "at": at(hours=3)}, {"repo": "app", "issue": 501, "kind": "start", "at": at(hours=1)},
                       {"repo": "app", "issue": 502, "kind": "start", "at": at(minutes=1)}, {"repo": "app", "issue": 501, "kind": "run", "at": at(minutes=1)}]
        self.assertEqual(p.last_start_iso("app", 501), at(hours=1).strftime("%Y-%m-%dT%H:%M:%SZ"))
        self.assertEqual(p.last_start_iso("app", 9), "")

    def test_without_a_lab_pr_on_the_bus_it_is_as_before(self):
        (update,) = self.plan_with({})["plane_updates"]
        self.assertEqual(update["key"], "picked/app/501")
        found = [w for w in self.plan_with({})["waiting"] if w["number"] == 501]
        self.assertIn("the lab merge queue opens its lab PR", found[0]["why"])


if __name__ == "__main__":
    unittest.main()
