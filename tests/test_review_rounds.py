"""Review rounds (docs/how-it-works.md, "Review rounds"): the
first review lists every finding; a later review holds the change only on
its earlier findings, what the fix broke and new points on files the fix
changed, and a new point anywhere else is a follow-up; after two reviews
that asked for changes the ticket goes to the lead's moves, not to more
rounds; and the retro counts the rounds per merged change, before and
after. No network."""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import work  # noqa: E402
from agentlib import markers, retro, reviewcap, unstick, verdict  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

UTC = timezone.utc


def answer(reasons, verdict_="request_changes", risk="medium", classes=None, complete=True, paths=("a.py", "b.py")):
    body = {"verdict": verdict_, "reasons": reasons, "risk": risk, "reviewed_paths": list(paths), "omitted_paths": [], "complete": complete,
            "limitations": []}
    if classes is not None:
        body["classes"] = classes
    return json.dumps(body)


class UnchangedRule(unittest.TestCase):
    def evaluate(self, raw, touched, round_no=1):
        return verdict.evaluate(raw, changed=["a.py", "b.py"], round_no=round_no, touched=touched)

    def test_a_new_point_on_an_untouched_file_is_a_follow_up_and_the_change_goes_ahead(self):
        raw = answer(["[ok] The earlier finding about `a.py` is fixed.",
                      "[new] `b.py:12` accepts an impossible page count; check rows against the cursor.",
                      "[new] The linked issue requires a person to merge this."])
        result = self.evaluate(raw, ["a.py"])
        self.assertEqual((result["verdict"], result["by"], result["risk"], result["risk_given"]), ("approve", "unchanged_rule", "low", "medium"))
        self.assertEqual(result["follow_ups"], 2)
        self.assertTrue(result["reasons"][1].startswith("[follow-up] `b.py:12` accepts"))
        (ticket,) = result["out_of_scope"]
        self.assertEqual((ticket["evidence"], ticket["kind"]), (["b.py:12"], "follow-up"))
        self.assertTrue(ticket["title"].startswith("Follow-up from review: `b.py:12` accepts"))
        self.assertIn("is new and on code this fix did not touch", verdict._headline(result))

    def test_what_still_holds_the_change(self):
        held = [
            ["[prior] The first finding about `a.py` is still open.", "[new] `b.py:3` is wrong."],
            ["[regression] `a.py:4` broke the parser.", "[new] `b.py:3` is wrong."],
            ["The test is missing.", "[new] `b.py:3` is wrong."],
            ["[new] `a.py:9` loses data on retry.", "[new] `b.py:3` is wrong."],
        ]
        for reasons in held:
            result = self.evaluate(answer(reasons), ["a.py"])
            self.assertEqual(result["verdict"], "request_changes", reasons)
            self.assertTrue(result["reasons"][-1].startswith("[follow-up] `b.py:3`"), "still marked, so the next round does not chase it")
            self.assertEqual(result["risk"], "medium", "the reviewer's risk stands while something holds")
        # A new point on a changed file classed minor does not hold, but the risk stays the reviewer's.
        result = self.evaluate(answer(["[new] `a.py:9` reads oddly.", "[new] `b.py:3` is wrong."], classes=[{"reason": 1, "class": "minor"}]), ["a.py"])
        self.assertEqual((result["verdict"], result["by"], result["risk"]), ("approve", "unchanged_rule", "medium"))

    def test_a_point_names_a_changed_file_by_its_name_alone(self):
        result = self.evaluate(answer(["[new] `page.py:117` accepts impossible counts."], paths=("src/page.py",)), ["src/page.py"])
        self.assertEqual(result["verdict"], "request_changes")

    def test_a_first_review_and_an_approval_are_as_they_were(self):
        raw = answer(["[new] `b.py:12` is wrong."])
        self.assertEqual(self.evaluate(raw, None)["verdict"], "request_changes", "no touched files: a first review")
        approved = self.evaluate(answer(["[ok] Fine."], verdict_="approve", risk="low"), ["a.py"])
        self.assertEqual((approved["verdict"], approved.get("by")), ("approve", None))

    def test_a_rule_approval_needs_full_coverage(self):
        raw = answer(["[new] `b.py:12` is wrong."], complete=False, paths=("a.py",))
        result = self.evaluate(raw, ["a.py"])
        self.assertEqual(result["verdict"], "request_changes")
        self.assertTrue(result["reasons"][0].startswith("[follow-up]"))

    def test_the_ledger_line_says_how_it_was_approved(self):
        result = self.evaluate(answer(["[new] `b.py:12` is wrong."]), ["a.py"])
        line = verdict.render_ledger_comment(result, "app", 7, "a" * 40, "gate", "", "b" * 40, 601, 2)
        (entry,) = markers.ledger_entries([fx.comment(line, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((entry.verdict, entry.by), ("approve", "unchanged_rule"))


class FindingsRounds(unittest.TestCase):
    def entries(self, verdicts):
        return [markers.ReviewEntry("app", 7, chr(97 + n) * 40, v, "low", at=datetime(2026, 12, 2, 10 + n, tzinfo=UTC), run=600 + n, engine="gate")
                for n, v in enumerate(verdicts)]

    def test_requests_for_changes_since_a_reset_and_whether_the_latest_was_one(self):
        self.assertEqual(reviewcap.findings_rounds(self.entries(["request_changes", "request_changes"]), "app", 7), (2, True))
        self.assertEqual(reviewcap.findings_rounds(self.entries(["request_changes", "approve"]), "app", 7), (1, False))
        self.assertEqual(reviewcap.findings_rounds(self.entries(["request_changes", "request_changes"]), "app", 7, datetime(2026, 12, 2, 10, 30, tzinfo=UTC)),
                         (1, True))
        second = markers.ReviewEntry("app", 7, "c" * 40, "request_changes", "low", at=datetime(2026, 12, 2, 13, tzinfo=UTC), run=603, engine="second")
        self.assertEqual(reviewcap.findings_rounds(self.entries(["request_changes"]) + [second], "app", 7), (1, True), "the second reviewer is not a round")

    def test_the_work_run_counts_from_the_leads_reset(self):
        """2 Dec 2026: a ticket VECTOR restarted was counted from its first
        review in the work run, so it got no fix round."""
        reviews = [fx.ledger("app", 7, chr(97 + n) * 40, "request_changes", "low", at=fx.ago(hours=h), engine="gate") for n, h in enumerate((5, 4, 1))]
        lead = unstick.comment(("app", 7), "turned_down", "rule", True, "pr", 12, "", 46888779776, {"why": "Ruled on the findings.", "done_when": "", "title": ""}, None)
        comments = {"Reviews": reviews, "Unstick": [fx.comment(lead, user=ACTIONS_BOT, at=fx.ago(hours=2, minutes=30))]}

        def ledger(control, cfg, title, when=None, **_kwargs):
            return comments["Unstick" if title == unstick.TITLE else "Reviews"]

        gh = fx.FakeGitHub()
        with mock.patch.object(work.runtime, "ledger_comments", ledger):
            used, cap, asked, last, fewer = work.review_counts(fx.cfg(), None, gh, "app", 7)
            self.assertEqual((used, asked, last, fewer), (1, 1, True, False))
            shrinking = dataclasses.replace(fx.cfg(), fix_rounds_while_findings_shrink=True)
            self.assertFalse(work.review_counts(shrinking, None, gh, "app", 7)[4], "the first send-back after a reset is not fewer than anything")


class LaterAttempt(unittest.TestCase):
    """A later attempt on the same pull request is reviewed against the gate's
    last request for changes on a commit it builds on (work.py `earlier_review`)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        repo = os.path.join(self.tmp.name, "repo")
        os.makedirs(repo)

        def g(*args):
            return subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True,
                                  capture_output=True, text=True).stdout.strip()

        g("init", "-q", "-b", "main")
        for name, text in (("a.py", "1\n"), ("b.py", "1\n")):
            with open(os.path.join(repo, name), "w") as handle:
                handle.write(text)
        g("add", "-A")
        g("commit", "-q", "-m", "one")
        self.first = g("rev-parse", "HEAD")
        with open(os.path.join(repo, "a.py"), "w") as handle:
            handle.write("2\n")
        g("commit", "-q", "-am", "two")
        self.head = g("rev-parse", "HEAD")
        self.check = {"bare": os.path.join(repo, ".git"), "head": self.head}

    def earlier(self, verdict_, sha):
        line = fx.ledger("app", 7, sha, verdict_, "medium", reasons=("[new] `b.py:1` is wrong.",), at=fx.ago(hours=1), engine="gate")
        with mock.patch.object(work.runtime, "ledger_comments", lambda control, cfg, title, when=None: [line]), \
                mock.patch.object(work, "temp", lambda name: os.path.join(self.tmp.name, name)):
            return work.earlier_review(None, fx.cfg(), {"repo": "app", "issue": 7}, self.check)

    def test_the_round_before_and_the_files_changed_since(self):
        with mock.patch.object(work, "temp", lambda name: os.path.join(self.tmp.name, name)):
            found = self.earlier("request_changes", self.first)
            self.assertEqual(found.sha, self.first)
            self.assertEqual(work.round_touched(self.check, self.first), ["a.py"])
        self.assertIsNone(self.earlier("approve", self.first), "an approval is not a round to check against")
        self.assertIsNone(self.earlier("request_changes", "f" * 40), "a commit this one does not build on")


class RetroRounds(unittest.TestCase):
    def test_rounds_per_merged_change_before_and_after(self):
        since = retro.ROUND_RULES_FROM
        reviews = [markers.ReviewEntry("app", n, chr(97 + k) * 40, "request_changes", "low", at=since - timedelta(days=3, hours=k), run=k, engine="gate")
                   for n in (1, 2) for k in range(n * 2)]
        reviews += [markers.ReviewEntry("app", 3, "f" * 40, "approve", "low", at=since + timedelta(days=1), run=9, engine="gate")]
        merged = [{"repo": "app", "issue": 1, "at": since - timedelta(days=2), "trial": False},
                  {"repo": "app", "issue": 2, "at": since - timedelta(days=2), "trial": False},
                  {"repo": "app", "issue": 3, "at": since + timedelta(days=1, hours=1), "trial": False}]
        rounds = retro.review_rounds(merged, reviews, since + timedelta(days=2))
        self.assertEqual(rounds["before"], {"merged": 2, "median": 3.0, "mean": 3.0, "most": 4})
        self.assertEqual(rounds["after"], {"merged": 1, "median": 1, "mean": 1.0, "most": 1})
        text = retro.render(dict(retro.compute([], reviews, {}, "bot", since + timedelta(days=2), merged_lines=merged)))
        self.assertIn("| Review rounds per merged change | before 2026-12-03: 2 merged, median 3.0, mean 3.0, most 4; since: 1 merged", text)


class Prompts(unittest.TestCase):
    def test_the_first_review_lists_every_finding(self):
        with open(os.path.join(ROOT, "prompts", "review.md"), encoding="utf-8") as handle:
            self.assertIn("List every finding now, in this review.", handle.read())


if __name__ == "__main__":
    unittest.main()
