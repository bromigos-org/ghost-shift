"""An item started with no issue, followed on the item (docs/plane.md,
"Starting from the item", P4b 3c-4): its pull request from `agent/<REF>` is
reviewed by review.yml with the item's subject (the reviewer gets the item's
text, read through the broker), and the tick tells the item about the pull
request, the merge and each handoff note its runs left, keyed by subject.

Run: python3 -m unittest discover -s tests -p test_plane_item_followback.py
"""

from __future__ import annotations

import dataclasses
import json
import os
import unittest
from unittest import mock

import fake_github as fx

import review
from agentlib import forgestarts, handoffnote, markers, planeitem, runtime, starts, trackers

import test_plane
import test_review_and_schedule as review_tests
from test_plane import document, item, uid
from test_plane_direct import direct_cfg, with_route

SUBJECT, BRANCH, RUN = "plane:ACME-7", "agent/ACME-7", 4242


def the_task():
    cfg = direct_cfg()
    (one,), _ = trackers.PLANE.parse_items(document(item()), cfg.plane)
    return planeitem.run_task(one, cfg.plane.ready_label)


class ReviewTakesTheSubject(review_tests.Base):
    module = review

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(review.config, "load", lambda path=None: direct_cfg())
        patch.start()
        self.addCleanup(patch.stop)
        ledgers = os.path.join(self.tmp.name, "ledgers.json")
        with open(ledgers, "w", encoding="ascii") as out:
            json.dump({"schema": 2, "run": RUN, "job": "ledgers", "ledgers": {},
                       "plane_item": {"item": uid(7), "ref": "ACME-7", "document": document(item())}}, out)
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=fx.SHA, IN_ACCOUNT="1", IN_SUBJECT=SUBJECT, LEDGERS_FILE=ledgers, GITHUB_RUN_ID=str(RUN))
        self.gh.pulls[("app", 12)] = dict(fx.pull(12, 0, ref=BRANCH), title="Fix the parser", body="Handles empty input.")
        self.gh.diffs[("app", fx.SHA)] = "diff --git a/p.py b/p.py\n+if not text: return []\n"
        self.read_issues = []
        real = self.gh.issue
        self.gh.issue = lambda owner, name, number: self.read_issues.append(number) or real(owner, name, number)

    def test_the_reviewer_gets_the_items_text_and_no_issue_is_read(self):
        self.assertEqual(review.fetch(), 0)
        title, body, task = the_task()
        meta = json.loads(self.get("agent-review", "meta.json"))
        self.assertEqual((meta["issue"], meta["subject"], meta["task_hash"]), (0, SUBJECT, task.fingerprint))
        prompt = self.get("agent-review", "prompt.md")
        self.assertIn(title, prompt)
        self.assertIn("Linked issue: ACME-7", prompt)
        self.assertEqual(self.read_issues, [])

    def test_a_branch_that_is_not_the_subjects_is_skipped(self):
        self.gh.pulls[("app", 12)]["head"]["ref"] = "agent/ACME-8"
        self.assertEqual(review.fetch(), 0)
        self.assertIn("not the item's pull request", json.loads(self.get("agent-review", "meta.json"))["skip"])

    def test_a_subject_not_of_its_shape_stops_the_run(self):
        os.environ["IN_SUBJECT"] = "ACME-7"
        with self.assertRaises(runtime.Stop):
            review.setup()


class Planner(test_plane.Base):
    def setUp(self):
        super().setUp()
        self.cfg = direct_cfg()
        _title, _body, self.task = the_task()
        epoch = markers.epoch_of(markers.parse_time(item()["ready_by"]["at"]))
        self.start = markers.run_marker("start", "app", 0, epoch, "new", 1, self.task.fingerprint, run=fx.TICK_RUN,
                                        ghost={"id": "builder_max", "assigned_by": "rotation"}, subject=SUBJECT)

    def plan(self, *comments, labels=None, runs=(), minutes=30, forge=None):
        self.gh.run_ledger(fx.comment(self.start, user=fx.ACTIONS_BOT, at=fx.ago(minutes=minutes)), *runs)
        if comments:
            self.gh.state_issue("Reviews", 4, comments)
        doc = with_route(document(item(state={"name": "In Progress", "group": "started"})))
        return super().plan(doc=dict(doc, add_labels=labels) if labels is not None else doc, forge=forge)

    def test_its_pull_request_is_reviewed_with_its_subject_and_said_on_the_item(self):
        pull = self.gh.add_pull("app", 13, 0, ref=BRANCH)
        pull["body"] = "Change.\n\n### Receipt\n\n**What was delivered**\n> The parser takes empty input.\n"
        p = self.plan()
        (action,) = [a for a in p["actions"] if a["type"] == "review"]
        self.assertEqual((action["pr"], action["subject"], action["task_hash"], action["sha"]), (13, SUBJECT, self.task.fingerprint, fx.SHA))
        (update,) = [u for u in p["plane_updates"] if u["key"].startswith("pr/")]
        self.assertEqual((update["key"], update["item"]), ("pr/app/13", uid(7)))
        self.assertIn("What was delivered: The parser takes empty input.", update["text"])
        self.assertEqual([a for a in p["actions"] if a["type"] in ("work", "file_plane_ticket")], [], "started already: not again, and no copy")

    def test_an_item_whose_run_never_started_is_told_and_starts_again(self):
        """docs/how-it-works.md, "Runs on the lab's forge": nobody has to notice it."""
        start = next(iter(markers.run_entries([fx.comment(self.start, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)))
        words = {"repo": "app", "issue": "0", "subject": SUBJECT, "mode": "new", "pr": "", "account": "1", "epoch": start["epoch"], "task_hash": self.task.fingerprint, "nonce": "b" * 32}
        self.start = starts.stamped(self.start, "work", "b" * 32, words, forgestarts.row("work", words) + "\nnote")
        self.cfg = dataclasses.replace(self.cfg, forge_runs={"app": ("work",)})
        there = forgestarts.Place(self.cfg, {"chains": [], "files": {"work": True}})
        cancel = starts.stamped(markers.run_marker("cancel", "app", 0, start["epoch"], run=fx.TICK_RUN, subject=SUBJECT), "work", "b" * 32, None, "never started", cancel=True)
        for minutes, runs, actions, told in ((30, (), ["forge_start"], 0), (180, (), ["forge_lost"], 1), (180, (fx.comment(cancel, user=fx.ACTIONS_BOT, at=fx.ago(minutes=1)),), ["work"], 0)):
            with self.subTest(minutes=minutes, runs=len(runs)):
                p = self.plan(runs=runs, minutes=minutes, forge=there)
                self.assertEqual([a["type"] for a in p["actions"] if a["type"] in ("forge_start", "forge_lost", "work")], actions, p.get("plane"))
                self.assertEqual([u["text"] for u in p["plane_updates"] if u["key"].startswith("neverran/")], [forgestarts.NEVER_RAN] * told)

    def test_a_review_the_labs_forge_refused_is_no_try(self):
        """At GitHub every start counts, as before."""
        self.gh.add_pull("app", 13, 0, ref=BRANCH)
        tries = [fx.review_started("app", 13, fx.SHA, at=fx.ago(hours=2)) for _ in range(self.cfg.limit("review_tries"))]
        back = [*tries, fx.review_started("app", 13, fx.SHA, cancel=True, at=fx.ago(hours=1))]
        for runs, there, found in ((tries, True, 0), (back, True, 1), (back, False, 0)):
            with mock.patch.object(forgestarts.Place, "forge", lambda self, kind, repo="": there and kind == "review"), mock.patch.object(forgestarts.Place, "held", return_value=""):
                self.assertEqual(len([a for a in self.plan(runs=runs)["actions"] if a["type"] == "review"]), found, there)

    def test_a_handoff_note_becomes_the_items_handoff_record(self):
        note = handoffnote.note("Fix the parser", "it stopped", "pushed nothing", 777, fx.NOW, {"done": ["read the parser"], "partial": ["the empty case"]},
                                "handoff", stop="blocked", next_words="a person answers its question", done_when="parse('') returns []")
        line = handoffnote.comment("app", 0, self.task.fingerprint, note, subject=SUBJECT)
        p = self.plan(fx.comment(line, user=fx.ACTIONS_BOT, at=fx.ago(minutes=10)))
        (update,) = [u for u in p["plane_updates"] if u["key"].startswith("handoff/")]
        self.assertEqual(update["key"], "handoff/app/777")
        record = planeitem.parse_handoff(update["text"])
        fields = record["fields"]
        self.assertEqual((fields["Status"], fields["Stop"], fields["Branch"], fields["Next"]), ("blocked", "blocked", BRANCH, "a person answers its question"))
        self.assertIn("read the parser", record["sections"]["Done"])
        self.assertNotIn("labels", update, "a broker that does not say it adds labels gets none: it would refuse the batch")

    def test_the_records_labels_go_to_a_broker_that_adds_them(self):
        def handoff(run, stop):
            note = handoffnote.note("Fix the parser", "it stopped", "pushed nothing", run, fx.NOW, {}, "handoff", stop=stop)
            return fx.comment(handoffnote.comment("app", 0, self.task.fingerprint, note, subject=SUBJECT), user=fx.ACTIONS_BOT, at=fx.ago(minutes=10))
        p = self.plan(handoff(777, "blocked"), handoff(778, "ci"), labels=True)
        got = {u["key"]: u.get("labels") for u in p["plane_updates"] if u["key"].startswith("handoff/")}
        self.assertEqual(got, {"handoff/app/777": ["handoff", "stop:blocked"], "handoff/app/778": ["handoff", "stop:ci"]})
        p = self.plan(handoff(777, "blocked"), labels=False)
        self.assertEqual([u.get("labels") for u in p["plane_updates"] if u["key"].startswith("handoff/")], [None])

    def test_off_the_switch_nothing_is_followed_by_subject(self):
        self.gh.add_pull("app", 13, 0, ref=BRANCH)
        self.gh.run_ledger(fx.comment(self.start, user=fx.ACTIONS_BOT, at=fx.ago(minutes=30)))
        p = super().plan(doc=document(item()), cfg_=test_plane.cfg())
        self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith(("pr/", "handoff/"))], [])


# The base classes' own tests run in their own modules.
for _cls in (ReviewTakesTheSubject, Planner):
    for _name in dir(_cls.__mro__[1]):
        if _name.startswith("test_") and _name not in vars(_cls):
            setattr(_cls, _name, None)
del _cls, _name


if __name__ == "__main__":
    unittest.main()
