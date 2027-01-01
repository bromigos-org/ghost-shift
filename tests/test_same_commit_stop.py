"""A commit the reviewer sent back, left as it was by the run sent to it
(planner `same_commit_stop`; docs/how-it-works.md, "A commit sent back is a
writer's once"). lab-infra#2078, 2026-12-25: ten fix runs in a row on one
commit with the same five findings, each followed by the next."""

from __future__ import annotations

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, BOT, NOW, OWNER, SHA, SHA2, FakeGitHub

import test_unstick as tu
from agentlib import handoffnote, planner, unstick

FINDING = "docs/pool.md:12: say which machine the pool runs on"
OTHER = "docs/pool.md:40: the port is wrong"
ENDED = f"start 2 pushed nothing ({planner.NOTHING_COMMITTED}; its reason is in the comment above)"
GHOST = {"decisions": [{"what": "Line 12 already names the machine", "why": "the table under it does"}], "dead_ends": [{"what": "A second table", "why": ""}]}


class ASentBackCommit(unittest.TestCase):
    ladder = True

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7, labeled_at=fx.ago(hours=8))
        self.gh.branch_pulls[("app", "agent/issue-7")] = [self.gh.add_pull("app", 12, 7)]
        self.gh.checks[("app", SHA)] = [fx.check()]
        self.reviews, self.moves, self.starts = [], [], [fx.started("app", 7, mode="new", at=fx.ago(hours=7))]

    def sent_back(self, hours, *reasons, sha=SHA, verdict="request_changes", engine="gate"):
        run = fx.register(5_000_000 + int(hours * 100), "work.yml", "work app#7 fix a2")
        self.reviews.append(fx.ledger("app", 7, sha, verdict, "medium" if verdict != "approve" else "low", reasons=reasons or (FINDING,), at=fx.ago(hours=hours), run=run, engine=engine))
        return run

    def ended(self, hours, ended=ENDED, run=77, pushed=False, issue=7):
        note = handoffnote.note("app#7: Say it", ended, "none", run, NOW - timedelta(hours=hours), GHOST, "handoff", pushed=pushed)
        self.reviews.append(fx.comment(handoffnote.comment("app", issue, "d" * 32, note), user=ACTIONS_BOT, at=fx.ago(hours=hours)))

    def plan(self, **limits):
        self.gh.state_issue("Reviews", 2, sorted(self.reviews, key=lambda c: c["created_at"]))
        self.gh.state_issue("Unstick", 5, self.moves)
        self.gh.run_ledger(*self.starts)
        policy = tu.pol(tu.LADDER if self.ladder else tu.UNSTICK)
        return planner.build_plan(fx.cfg(**{"max_review_rounds": 20, "max_findings_rounds": 20, "max_no_progress_rounds": 20, **limits}), self.gh, NOW, 2, (),
                                  ghost_policy={"policy": policy, "autostart": True}, lead={"requests": [], "policy": policy, "autostart": True})

    def kinds(self, p):
        return [a["type"] for a in p["actions"] if a["type"] in ("work", "stuck") or a["type"] == "unstick"]

    def assert_leads(self, p):
        self.assertEqual(self.kinds(p), ["stuck"], [a["why"] for a in p["actions"]])
        (stuck,) = [a for a in p["actions"] if a["type"] == "stuck"]
        self.assertEqual(stuck["number"], 12)
        self.assertEqual(unstick.classify(stuck["comment"]), "same_commit")
        self.assertIn(FINDING, stuck["comment"], "the reviewer's side")
        return stuck["comment"]

    def test_the_first_send_back_starts_a_writer(self):
        self.sent_back(3)
        self.assertEqual(self.kinds(self.plan()), ["work"])

    def test_a_run_that_changed_nothing_and_answered_nothing_is_the_leads(self):
        self.sent_back(3)
        self.ended(2)
        said = self.assert_leads(self.plan())
        self.assertIn("left the commit the reviewer sent back as it is", said)
        self.assertIn("Line 12 already names the machine (why: the table under it does)", said, "the run's side")
        self.assertIn("its own words, not checked", said)

    def test_it_is_no_rung_of_the_ladder_whatever_the_starts(self):
        self.sent_back(3)
        self.ended(2)
        self.starts += [fx.started("app", 7, mode="fix", at=fx.ago(hours=6 - n / 2)) for n in range(5)]
        self.assert_leads(self.plan())

    def test_a_finding_that_stands_after_the_answer_was_read_is_the_leads(self):
        self.sent_back(3, FINDING, OTHER)
        run = self.sent_back(1, FINDING)
        self.ended(0.9, "start 2 pushed nothing (the reviewer turned it down)", run=run)
        said = self.assert_leads(self.plan())
        self.assertIn("read the same commit again and its finding stands", said)
        self.assertIn("Line 12 already names the machine", said)

    def test_what_changed_since_starts_a_writer(self):
        """The findings, the commit, a person or the lead."""
        def new_finding(self):
            self.sent_back(1, OTHER)

        def new_commit(self):
            self.gh.pulls[("app", 12)] = fx.pull(12, 7, sha=SHA2)
            self.gh.checks[("app", SHA2)] = [fx.check()]
            self.sent_back(1, sha=SHA2)

        def lead(self):
            self.moves.append(tu.ledger_line("app#7", "same_commit", "rule", False, "pr", 12, at=fx.ago(hours=1)))

        def person(self):
            self.gh.comment_map[("app", 7)] = [fx.comment("agent-reviews-reset: the finding is right, do it", user=OWNER, at=fx.ago(hours=1))]
        for change in (new_finding, new_commit, lead, person):
            with self.subTest(change.__name__):
                self.setUp()
                self.sent_back(3)
                self.ended(2)
                change(self)
                self.assertEqual(self.kinds(self.plan()), ["work"])

    def test_the_ladders_own_move_changes_nothing(self):
        self.sent_back(3)
        self.ended(2)
        text = unstick.comment(("app", 7), "turned_down", "again", True, "pr", 12, "", fx.TICK_RUN, {"why": "Once more.", "done_when": "", "title": ""}, None)
        self.moves.append(fx.comment(text, user=ACTIONS_BOT, at=fx.ago(hours=1)))
        self.assert_leads(self.plan())

    def test_a_run_that_was_cut_off_or_pushed_or_another_tickets_is_no_such_end(self):
        for name, said in (("cut off", dict(ended="start 2 pushed nothing (the run hit the 90-minute limit)")), ("pushed", dict(pushed=True)), ("another", dict(issue=8))):
            with self.subTest(name):
                self.setUp()
                self.sent_back(3)
                self.ended(2, **said)
                self.assertEqual(self.kinds(self.plan()), ["work"])

    def test_a_note_from_before_the_review_says_nothing_about_it(self):
        self.ended(4)
        self.sent_back(3)
        self.assertEqual(self.kinds(self.plan()), ["work"])

    def test_the_leads_moves_on_it(self):
        self.assertEqual(unstick.allowed(0, True, "same_commit"), ("rule", "narrow", "drop"), "never another writer as it is")
        self.assertEqual(unstick.allowed(1, True, "same_commit"), ("narrow", "drop"))
        self.assertEqual(unstick.allowed(2, True, "same_commit"), ("drop",))


NOTE = "The agent left this note:\n\n> Line 12 already names the machine: the table under it does.\n<!-- agent-write key=" + "a" * 64 + " by=work-finish.yml#9 -->"


class ApprovedAgainWhereACommitIsApprovedOnce(ASentBackCommit):
    """sandbox-work#100028, 2026-12-27: approved, sent back at the same commit, and the fix run answered without a new one. On
    the lab's Git server that approval counts for nothing, and the lane was asked every tick."""

    def setUp(self):
        super().setUp()
        self.gh.lives_on_forge = lambda repo: repo == "app"

    def answered(self):
        self.sent_back(4, verdict="approve")
        self.sent_back(3, FINDING)
        self.run_ = self.sent_back(1, verdict="approve")
        self.gh.comment_map[("app", 12)] = [fx.comment(NOTE, user=BOT, at=fx.ago(hours=1))]

    def merge(self, p):
        self.assertEqual([a["type"] for a in p["actions"] if a["type"] in ("merge", "work", "stuck", "review")], ["merge"], p["waiting"])
        return next(a for a in p["actions"] if a["type"] == "merge")

    def test_the_lane_is_asked_with_both_sides_ready_for_vector(self):
        self.answered()
        words = self.merge(self.plan())["taken_back"]
        self.assertEqual(unstick.classify(words["comment"]), "same_commit")
        self.assertIn("Needs a person", words["comment"], "how a stop is found")
        read = " ".join(words["comment"].split("Needs a person", 1)[0].split())
        self.assertLessEqual(len(read), 520, "what the lead is shown of a stop")
        self.assertIn(FINDING, read)
        self.assertIn("Line 12 already names the machine: the table under it does.", read)
        self.assertNotIn("agent-write", words["comment"])

    def test_where_only_a_review_runs_word_counts_the_answer_gets_one(self):
        """agents as it lives on the forge (a throwaway one, 2026-12-27): the yes of the fix run's own reviewer counts for nothing there,
        so the tick saw the old no and sent the next writer, eight times. Each found nothing left to answer and was written down as a refusal."""
        self.answered()
        report = {5_000_300}                                                      # the send-back was a review run's
        counted = lambda control, pull, entries: [e for e in entries if not e.mergeable or e.run in report]  # noqa: E731
        did = lambda p: [(a["type"], a.get("mode"), a.get("sha")) for a in p["actions"] if a["type"] in ("merge", "work", "stuck", "review")]  # noqa: E731
        with mock.patch.object(planner.builderprs, "counted", counted):
            self.assertEqual(did(self.plan()), [("review", None, SHA)])
            report.add(self.sent_back(0.5, verdict="approve"))                    # that review says yes: the lane is asked, once
            self.assertIn("taken_back", self.merge(self.plan()))
            report.add(self.sent_back(0.2, OTHER))                                # and one that says no goes to a writer
            self.assertEqual(did(self.plan()), [("work", "fix", None)])

    def test_without_the_note_the_runs_own_record_answers(self):
        self.answered()
        self.gh.comment_map.clear()
        self.ended(0.9, "start 2 re-reviewed the unchanged pull request head", run=self.run_)
        self.assertIn("The run answered: Line 12 already names the machine (why: the table under it does)", self.merge(self.plan())["taken_back"]["comment"])

    def test_long_words_still_leave_room_for_both(self):
        self.answered()
        self.reviews[1] = fx.ledger("app", 7, SHA, "request_changes", "medium", reasons=["f" * 900], at=fx.ago(hours=3), run=5_000_300, engine="gate")
        self.gh.comment_map[("app", 12)] = [fx.comment("The agent left this note:\n\n> " + "w" * 900, user=BOT, at=fx.ago(hours=1))]
        read = self.merge(self.plan())["taken_back"]["comment"].split("Needs a person", 1)[0]
        self.assertLessEqual(len(" ".join(read.split())), 520)
        self.assertTrue("fff..." in read and "www..." in read, read)

    def test_an_approval_with_no_send_back_and_one_at_github_carry_nothing(self):
        self.sent_back(1, verdict="approve")
        self.assertNotIn("taken_back", self.merge(self.plan()))
        self.answered()
        self.gh.lives_on_forge = lambda repo: False
        self.assertNotIn("taken_back", self.merge(self.plan()), "GitHub's own line lands it")

    def test_after_vectors_word_a_writer_goes_and_the_lane_is_not_asked(self):
        self.answered()
        self.moves.append(tu.ledger_line("app#7", "same_commit", "rule", False, "pr", 12, at=fx.ago(minutes=30)))
        p = self.plan()
        self.assertEqual([(a["type"], a.get("mode"), a.get("reason")) for a in p["actions"] if a["type"] in ("merge", "work", "stuck", "review")], [("work", "fix", "review")], p["waiting"])

    def test_that_writer_changing_nothing_is_vectors_again_not_the_next_writers(self):
        self.answered()
        self.moves.append(tu.ledger_line("app#7", "same_commit", "rule", False, "pr", 12, at=fx.ago(minutes=50)))
        self.ended(0.3, run=78)
        (stuck,) = [a for a in self.plan()["actions"] if a["type"] in ("merge", "work", "stuck", "review")]
        self.assertEqual((stuck["type"], unstick.classify(stuck["comment"])), ("stuck", "same_commit"))

    def test_that_writer_s_new_answer_is_asked_about_once_more_and_a_new_commit_starts_afresh(self):
        self.answered()
        self.moves.append(tu.ledger_line("app#7", "same_commit", "rule", False, "pr", 12, at=fx.ago(minutes=50)))
        self.sent_back(0.5, verdict="approve")
        self.assertIn("taken_back", self.merge(self.plan()))
        self.gh.pulls[("app", 12)] = fx.pull(12, 7, sha=SHA2)
        self.gh.checks[("app", SHA2)] = [fx.check()]
        self.sent_back(0.2, sha=SHA2, verdict="approve")
        self.assertNotIn("taken_back", self.merge(self.plan()))


if __name__ == "__main__":
    unittest.main()
