"""The reviewer comment report (ticket 3486; agentlib/commentaction.py,
scripts/reviewer_action_report.py): each reviewer comment on a ghost pull
request merged in the last 30 days is labelled acted on, ignored or unclear,
and a dossier page is written. The ledgers here are written with the
system's own line writers (verdict.render_ledger_comment for the Reviews
ledger, markers.merged_marker for the Runs ledger's merged lines) and read
back with the planner's own readers, so the report reads what the ledgers
really hold. No network."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)

import reviewer_action_report
from agentlib import commentaction, markers, verdict

BOT = "github-actions[bot]"
NOW = datetime(2026, 12, 22, 0, 0, tzinfo=timezone.utc)
T0 = NOW - timedelta(days=5)
A, B, C = "a" * 40, "b" * 40, "c" * 40
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Ledgers:
    """The Runs and Reviews ledgers' comments, as the tick and the review job write them."""

    def __init__(self):
        self.runs: list = []
        self.reviews: list = []
        self.run = 500

    def review(self, repo, issue, sha, at, verdict_, reasons, risk=None, engine="gate", error="", round_=1, by="", model="gpt-x", author=BOT):
        self.run += 1
        result = {"verdict": verdict_, "risk": risk or ("low" if verdict_ == "approve" else "medium"), "error": error, "reasons": reasons}
        if by:
            result["by"] = by
        body = verdict.render_ledger_comment(result, repo, issue, sha, engine, base="f" * 40, run=self.run, round_=round_, model=model)
        self.reviews.append({"user": {"login": author}, "body": body, "created_at": markers.iso(at)})

    def merged(self, repo, issue, pr, sha, at, author=BOT):
        self.run += 1
        self.runs.append({"user": {"login": author}, "body": markers.merged_marker(repo, issue, pr, sha, self.run, "tick")
                          + f"\n{repo}#{issue}: pull request #{pr} merged at {sha[:12]}", "created_at": markers.iso(at)})

    def rows(self, days=30):
        return commentaction.comments(markers.merged_entries(self.runs, BOT), commentaction.review_entries(self.reviews, BOT), NOW, days)


def by_quote(rows):
    return {row["quote"]: (row["label"], row["why"]) for row in rows}


class Labels(unittest.TestCase):
    def test_fixed_finding_is_acted_on_and_a_repeated_one_ignored(self):
        led = Ledgers()
        led.review("app", 7, A, T0, "request_changes", ["[new] Swallowed error: scripts/x.py:10 drops the OSError.",
                                                         "[new] Hollow test: tests/test_x.py asserts nothing."])
        led.review("app", 7, B, T0 + timedelta(hours=1), "approve", ["[fixed] Swallowed error: now raised.",
                                                                     "[prior] Hollow test: still asserts nothing."], risk="low",
                   round_=2, by="round_rule")
        led.merged("app", 7, 70, B, T0 + timedelta(hours=2))
        got = by_quote(led.rows())
        self.assertEqual(got["Swallowed error: scripts/x.py:10 drops the OSError."], ("acted_on", "not_said_again"))
        self.assertEqual(got["Hollow test: tests/test_x.py asserts nothing."], ("ignored", "said_again"))
        # The approval's own open point was on the merged commit; its [fixed] point is no comment.
        self.assertEqual(got["Hollow test: still asserts nothing."], ("ignored", "merged_as_is"))
        self.assertNotIn("Swallowed error: now raised.", got)
        self.assertEqual(len(got), 3)

    def test_follow_up_is_ignored_and_no_later_review_is_unclear(self):
        led = Ledgers()
        led.review("app", 8, A, T0, "request_changes", ["[new] Report does not match what ran: the body claims a test.",
                                                         "[follow-up] Docs drift: docs/a.md is stale."])
        # The commit that merged (C) was never reviewed after A: nothing says whether A's point was fixed.
        led.merged("app", 8, 80, C, T0 + timedelta(hours=3))
        got = by_quote(led.rows())
        self.assertEqual(got["Report does not match what ran: the body claims a test."], ("unclear", "no_later_review"))
        self.assertEqual(got["Docs drift: docs/a.md is stale."], ("ignored", "follow_up"))

    def test_comment_without_heading_is_compared_by_its_words(self):
        led = Ledgers()
        led.review("app", 9, A, T0, "request_changes", ["the loop never ends when the list is empty", "rename the helper please"])
        led.review("app", 9, B, T0 + timedelta(hours=1), "approve", ["[prior] the loop never ends when the list is empty"], risk="low")
        led.merged("app", 9, 90, B, T0 + timedelta(hours=2))
        got = by_quote(led.rows())
        self.assertEqual(got["rename the helper please"], ("unclear", "no_heading"))
        rows = [r for r in led.rows() if r["sha"] == A]
        self.assertEqual({r["quote"]: r["label"] for r in rows}["the loop never ends when the list is empty"], "ignored")

    def test_next_review_on_the_same_commit_is_skipped_for_the_next_commit(self):
        led = Ledgers()
        led.review("app", 10, A, T0, "request_changes", ["[new] Swallowed error: x."])
        # The second reviewer on the same commit says it again: not a later commit.
        led.review("app", 10, A, T0 + timedelta(minutes=5), "request_changes", ["[new] Swallowed error: x."], engine="second")
        led.review("app", 10, B, T0 + timedelta(hours=1), "approve", [], risk="low")
        led.merged("app", 10, 100, B, T0 + timedelta(hours=2))
        rows = led.rows()
        self.assertEqual([(r["reviewer"].split()[0], r["label"]) for r in rows], [("gate", "acted_on"), ("second", "acted_on")])


class ReadsAsThePlannerDoes(unittest.TestCase):
    def test_review_entries_match_the_planners_reader(self):
        led = Ledgers()
        led.review("app", 7, A, T0, "request_changes", ["[new] Swallowed error: x.", "[ok] Docs: fine."], round_=1)
        led.review("app", 7, B, T0 + timedelta(hours=1), "approve", ["[prior] Hollow test: y."], risk="low", round_=2, by="round_rule", engine="second")
        led.review("app", 7, B, T0, "request_changes", ["the tests fail"], engine="checks", error="tests")
        led.review("app", 7, C, T0, "approve", [], risk="low", author="someone")
        fields = ("repo", "issue", "subject", "sha", "verdict", "risk", "error", "reasons", "at", "engine", "round", "model", "by")
        mine = [tuple(getattr(e, f) for f in fields) for e in commentaction.review_entries(led.reviews, BOT)]
        theirs = [tuple(getattr(e, f) for f in fields) for e in markers.ledger_entries(led.reviews, BOT)]
        self.assertEqual(len(mine), 3)
        self.assertEqual(mine, theirs)


FIXTURE = os.path.join(ROOT, "tests", "fixtures", "reviewer_action_report", "ledgers.json")


class RecordedShape(unittest.TestCase):
    """Comments in GitHub's REST shape for "List issue comments" (the fixture's `_source` cites the
    documentation and the engine's reader, scripts/agentlib/github.py:1094-1096), with ledger lines
    written out by hand, checked against fixed expected values rather than another reader."""

    def load(self):
        with open(FIXTURE, encoding="utf-8") as handle:
            return json.load(handle)

    def test_hand_written_lines_read_to_known_values(self):
        data = self.load()
        got = [(e.repo, e.issue, e.sha[:1], e.verdict, e.risk, e.error, e.engine, e.round, e.model, e.by, e.reasons, markers.iso(e.at))
               for e in commentaction.review_entries(data["reviews"], BOT)]
        self.assertEqual(got, [
            ("app", 7, "a", "request_changes", "medium", "", "gate", 1, "gpt-x", "",
             ["[new] Swallowed error: scripts/x.py:10 drops the OSError.", "[new] Hollow test: tests/test_x.py asserts nothing.",
              "[ok] Docs: the section is right."], "2026-12-17T09:00:00Z"),
            ("app", 7, "a", "request_changes", "medium", "tests", "checks", 0, "", "", ["test_x failed"], "2026-12-17T09:30:00Z"),
            ("app", 7, "b", "approve", "low", "", "gate", 2, "gpt-x", "round_rule",
             ["[fixed] Swallowed error: now raised.", "[prior] Hollow test: still asserts nothing."], "2026-12-17T10:00:00Z"),
        ])

    def test_report_on_the_recorded_shape(self):
        data = self.load()
        merged = markers.merged_entries(reviewer_action_report.comments_of(data["runs"]), BOT)
        self.assertEqual([(m["repo"], m["issue"], m["pr"], m["by"]) for m in merged], [("app", 7, 70, "tick")])
        rows = commentaction.comments(merged, commentaction.review_entries(data["reviews"], BOT), NOW)
        self.assertEqual([(r["pr"], r["round"], r["heading"], r["label"], r["why"]) for r in rows], [
            (70, 1, "Swallowed error", "acted_on", "not_said_again"),
            (70, 1, "Hollow test", "ignored", "said_again"),
            (70, 2, "Hollow test", "ignored", "merged_as_is"),
        ])

    def test_refuses_what_the_ledger_reader_refuses(self):
        good = self.load()["reviews"][0]
        bad = [
            {k: v for k, v in good.items() if k != "user"},                              # no author
            {k: v for k, v in good.items() if k != "created_at"},                        # no time
            dict(good, body=good["body"].replace("sha=" + "a" * 40, "sha=abc")),        # not a full commit id
            dict(good, body=good["body"].replace("verdict=request_changes", "verdict=maybe")),  # unknown verdict
            dict(good, body=good["body"].replace("issue=7", "issue=seven")),            # issue not a number
            dict(good, body=" " + good["body"]),                                         # marker not at the start
        ]
        for comment in bad:
            with self.subTest(body=str(comment.get("body"))[:60]):
                self.assertEqual(commentaction.review_entries([comment], BOT), [])
        self.assertEqual(len(commentaction.review_entries([good], BOT)), 1)


class EveryVerdictOnTheNextCommit(unittest.TestCase):
    def ledger(self, second_first: bool):
        led = Ledgers()
        led.review("app", 30, A, T0, "request_changes", ["[new] Swallowed error: x."])
        gate = ("gate", "approve", [])
        second = ("second", "request_changes", ["[prior] Swallowed error: still x."])
        for n, (engine, verdict_, reasons) in enumerate((second, gate) if second_first else (gate, second)):
            led.review("app", 30, B, T0 + timedelta(hours=1, minutes=n), verdict_, reasons, engine=engine, round_=2)
        led.review("app", 30, C, T0 + timedelta(hours=2), "approve", [], round_=3)
        led.merged("app", 30, 300, C, T0 + timedelta(hours=3))
        return led

    def test_said_again_by_the_second_reviewer_after_the_gates_approval(self):
        rows = [r for r in self.ledger(second_first=False).rows() if r["sha"] == A]
        self.assertEqual([(r["label"], r["why"]) for r in rows], [("ignored", "said_again")])

    def test_said_again_by_the_second_reviewer_before_the_gates_approval(self):
        rows = [r for r in self.ledger(second_first=True).rows() if r["sha"] == A]
        self.assertEqual([(r["label"], r["why"]) for r in rows], [("ignored", "said_again")])

    def test_neither_verdict_on_the_next_commit_says_it(self):
        led = Ledgers()
        led.review("app", 31, A, T0, "request_changes", ["[new] Swallowed error: x."])
        led.review("app", 31, B, T0 + timedelta(hours=1), "approve", [], round_=2)
        led.review("app", 31, B, T0 + timedelta(hours=1, minutes=1), "approve", ["[note] Naming: fine either way."], engine="second", round_=2)
        led.merged("app", 31, 310, B, T0 + timedelta(hours=2))
        rows = [r for r in led.rows() if r["sha"] == A]
        self.assertEqual([(r["label"], r["why"]) for r in rows], [("acted_on", "not_said_again")])

    def test_only_the_next_commit_is_read_not_a_commit_after_it(self):
        # Both verdicts on B (the next commit) leave the point out; it comes
        # back only on C. A's comment was acted on at B; C's repeat is C's own.
        led = Ledgers()
        led.review("app", 32, A, T0, "request_changes", ["[new] Swallowed error: x."])
        led.review("app", 32, B, T0 + timedelta(hours=1), "request_changes", ["[new] Hollow test: y."], round_=2)
        led.review("app", 32, B, T0 + timedelta(hours=1, minutes=1), "approve", [], engine="second", round_=2)
        led.review("app", 32, C, T0 + timedelta(hours=2), "request_changes", ["[new] Swallowed error: x again."], round_=3)
        led.merged("app", 32, 320, C, T0 + timedelta(hours=3))
        rows = [r for r in led.rows() if r["sha"] == A]
        self.assertEqual([(r["label"], r["why"]) for r in rows], [("acted_on", "not_said_again")])
        later = {(r["sha"], r["heading"]): (r["label"], r["why"]) for r in led.rows() if r["sha"] != A}
        self.assertEqual(later, {(B, "Hollow test"): ("acted_on", "not_said_again"), (C, "Swallowed error"): ("ignored", "merged_as_is")})


class WhatCounts(unittest.TestCase):
    def test_only_merges_in_the_window_and_reviews_since_the_previous_merge(self):
        led = Ledgers()
        old = NOW - timedelta(days=40)
        led.review("app", 11, A, old, "request_changes", ["[new] Swallowed error: old."])
        led.merged("app", 11, 110, A, old + timedelta(hours=1))
        led.review("app", 11, B, T0, "request_changes", ["[new] Hollow test: new."])
        led.merged("app", 11, 111, B, T0 + timedelta(hours=1))
        # A merge outside the window, with its own comment, is left out.
        led.review("app", 12, A, old, "request_changes", ["[new] Swallowed error: out of window."])
        led.merged("app", 12, 120, A, old + timedelta(hours=1))
        rows = led.rows()
        self.assertEqual([(r["pr"], r["quote"]) for r in rows], [(111, "Hollow test: new.")])

    def test_checks_refusals_other_authors_and_unmerged_tickets_are_not_comments(self):
        led = Ledgers()
        led.review("app", 13, A, T0, "request_changes", ["the tests fail: test_x"], engine="checks", error="tests")
        led.review("app", 13, A, T0, "request_changes", ["[new] Swallowed error: forged."], author="someone")
        led.review("app", 13, B, T0 + timedelta(hours=1), "approve", [], risk="low")
        led.merged("app", 13, 130, B, T0 + timedelta(hours=2))
        led.review("app", 14, A, T0, "request_changes", ["[new] Swallowed error: never merged."])
        led.merged("app", 15, 150, A, T0, author="someone")
        self.assertEqual(led.rows(), [])


class DossierPage(unittest.TestCase):
    def ledgers(self):
        led = Ledgers()
        led.review("app", 7, A, T0, "request_changes", ["[new] Swallowed error: drops the OSError.", "[new] Hollow test: asserts nothing."])
        led.review("app", 7, B, T0 + timedelta(hours=1), "approve", ["[prior] Hollow test: asserts nothing."], risk="low", by="round_rule")
        led.merged("app", 7, 70, B, T0 + timedelta(hours=2))
        led.merged("app", 20, 200, C, T0 + timedelta(hours=3))
        return led

    def test_writes_dossier_page(self):
        led = self.ledgers()
        with tempfile.TemporaryDirectory() as tmp:
            runs, reviews, out = (os.path.join(tmp, name) for name in ("runs.json", "reviews.json", "page/reviewer-comments.md"))
            with open(runs, "w", encoding="utf-8") as handle:
                json.dump([led.runs], handle)  # pages, as gh api --paginate --slurp gives them
            with open(reviews, "w", encoding="utf-8") as handle:
                json.dump(led.reviews, handle)
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                code = reviewer_action_report.main(["--runs", runs, "--reviews", reviews, "--now", markers.iso(NOW), "--out", out])
            self.assertEqual(code, 0)
            self.assertIn("3 reviewer comment(s): 1 acted on, 2 ignored, 0 unclear", said.getvalue())
            with open(out, encoding="utf-8") as handle:
                text = handle.read()
        self.assertIn("# Reviewer comments: acted on, ignored or unclear", text)
        self.assertIn("- Merged ghost pull requests in the window: 2; with at least one reviewer comment: 1.", text)
        self.assertIn("- Reviewer comments: 3: 1 acted on, 2 ignored, 0 unclear.", text)
        self.assertIn("- Acted-on rate (acted on of acted on and ignored; unclear left out): 33%.", text)
        self.assertIn("| gate (gpt-x) | 3 | 1 | 2 | 0 | 33% |", text)
        self.assertIn("| Hollow test | 2 | 0 | 2 | 0 | 0% |", text)
        self.assertIn("| Swallowed error | 1 | 1 | 0 | 0 | 100% |", text)
        self.assertIn("| app#70 (issue 7) | 1 | aaaaaaaaaaaa | gate (gpt-x) | Swallowed error: drops the OSError. | acted on | "
                      "no longer said on the next reviewed commit |", text)

    def test_json_and_an_empty_window(self):
        led = Ledgers()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "empty.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(led.runs, handle)
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                code = reviewer_action_report.main(["--runs", path, "--reviews", path, "--now", markers.iso(NOW), "--out", os.path.join(tmp, "p.md"), "--json"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(said.getvalue())["counts"], {"acted_on": 0, "ignored": 0, "unclear": 0, "total": 0})
            with open(os.path.join(tmp, "p.md"), encoding="utf-8") as handle:
                self.assertIn("No reviewer comment on a ghost pull request merged in the window.", handle.read())

    def test_unreadable_file_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = os.path.join(tmp, "bad.json")
            with open(bad, "w", encoding="utf-8") as handle:
                handle.write("{}")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                self.assertEqual(reviewer_action_report.main(["--runs", bad, "--reviews", bad, "--out", os.path.join(tmp, "p.md")]), 2)
            self.assertIn("not a JSON list of comments", err.getvalue())
            self.assertFalse(os.path.exists(os.path.join(tmp, "p.md")))

    def test_help_runs_without_network(self):
        done = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "reviewer_action_report.py"), "--help"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0)
        self.assertIn("acted on", done.stdout)


if __name__ == "__main__":
    unittest.main()
