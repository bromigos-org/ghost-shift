"""A step's diff from the tick's side (agentlib/stepdiff.py, scripts/session_tick.py
`attach_diffs`): a new pull request's files from GitHub become the
desktop's diff record and the event's `diff_summary`; a public repository's
lines through the public guard; read only for openings the store lacks."""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import stepdiff

import session_tick

PATCH = "@@ -10,3 +10,4 @@ fn strip_symbols\n let out = build();\n-keep_debug(&out);\n+strip_debug(&mut out);\n+log(\"done\");\n\\ No newline at end of file"
PULL = {"base": {"sha": "a1b2c3d4e5", "repo": {"private": False}}, "head": {"sha": "e4f5a6b7c8"}}
FILES = [{"filename": "src/package.rs", "status": "modified", "additions": 2, "deletions": 1, "changes": 3, "patch": PATCH},
         {"filename": "assets/icon.png", "status": "modified", "additions": 0, "deletions": 0, "changes": 0},
         {"filename": "big/generated.json", "status": "added", "additions": 90000, "deletions": 0, "changes": 90000}]


class TheRecord(unittest.TestCase):
    def test_files_hunks_and_links(self):
        record, summary = stepdiff.from_pull("acme", "app", 474, PULL, FILES)
        self.assertEqual(record["pr"], {"number": 474, "url": "https://github.com/acme/app/pull/474"})
        self.assertEqual(record["totals"], {"files": 3, "added": 90002, "removed": 1})
        first = record["files"][0]
        self.assertEqual((first["language"], first["status"], first["binary"]), ("rust", "modified", False))
        (hunk,) = first["hunks"]
        self.assertEqual((hunk["old_start"], hunk["old_lines"], hunk["new_start"], hunk["new_lines"], hunk["header"]), (10, 3, 10, 4, "fn strip_symbols"))
        self.assertEqual([l["t"] for l in hunk["lines"]], [" ", "-", "+", "+"])
        self.assertTrue(first["url"].startswith("https://github.com/acme/app/pull/474/files#diff-"))
        self.assertTrue(record["files"][1]["binary"])
        self.assertEqual(record["files"][2]["hunks_omitted"], 1, "GitHub left the patch out: said, not shown")
        self.assertTrue(record["truncated"])
        self.assertEqual(summary["totals"], record["totals"])
        self.assertNotIn("hunks", summary["files"][0], "files and counts only")

    def test_the_cap_on_lines(self):
        big = "@@ -1,1 +1,20000 @@\n" + "\n".join(f"+line {n}" for n in range(20000))
        record, _summary = stepdiff.from_pull("acme", "app", 1, PULL, [{"filename": "a.txt", "status": "added", "additions": 20000, "deletions": 0,
                                                                        "changes": 20000, "patch": big}])
        self.assertEqual((record["files"][0]["hunks"], record["files"][0]["hunks_omitted"], record["truncated"]), ([], 1, True))

    def test_the_public_guard(self):
        record, _summary = stepdiff.from_pull("acme", "site", 2, PULL, FILES[:1], guard=lambda text: "strip_debug" in text)
        lines = [l["s"] for l in record["files"][0]["hunks"][0]["lines"]]
        self.assertIn(stepdiff.WITHHELD, lines)
        self.assertNotIn("strip_debug(&mut out);", lines)

    def test_the_store_takes_it(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sessions"))
        try:
            import sessions as store
        except ImportError:
            self.skipTest("the store's module needs its own environment")
        record, summary = stepdiff.from_pull("acme", "app", 474, PULL, FILES)
        self.assertIsNotNone(store.check_diff_record(record), "the record is in the store's shape")


class Attached(unittest.TestCase):
    def event(self, number=474):
        return {"type": "pr.opened", "source": {"adapter": "gh-pr", "key": f"pr/42/{number}/opened"},
                "payload": {"repo": "app", "pr": number, "issue": 7}}

    def reader(self):
        gh = mock.Mock()
        gh.pull.return_value = dict(PULL, base={"sha": "a1b2c3d4e5", "repo": {"private": True}})
        gh.pull_files.return_value = FILES[:1]
        return mock.Mock(gh=gh, org="acme", warnings=[], cfg=mock.Mock())

    def test_a_new_opening_gets_its_summary_and_its_diff(self):
        reader, events = self.reader(), [self.event(474), self.event(475)]
        with mock.patch.object(session_tick, "held_keys", return_value=({"pr/42/475/opened"}, "")):
            events, diffs = session_tick.attach_diffs(reader, "http://broker", events)
        self.assertEqual(events[0]["payload"]["diff_summary"]["totals"], {"files": 1, "added": 2, "removed": 1})
        self.assertNotIn("diff_summary", events[1]["payload"], "held already: not read again")
        (diff,) = diffs
        self.assertEqual(diff["source"]["key"], "pr/42/474/opened")
        reader.gh.pull_files.assert_called_once()

    def test_no_answer_on_what_is_held_adds_nothing(self):
        reader, events = self.reader(), [self.event()]
        with mock.patch.object(session_tick, "held_keys", return_value=(None, "an older broker")):
            events, diffs = session_tick.attach_diffs(reader, "http://broker", events)
        self.assertEqual((diffs, "diff_summary" in events[0]["payload"]), ([], False))
        reader.gh.pull.assert_not_called()


class EachRound(unittest.TestCase):
    """Per round: a new gate verdict's diff is what its commit
    changed since the commit the gate saw before on the same ticket."""

    def verdict(self, sha, at, key, base="f" * 40, reviewer="gate"):
        return {"type": "review.verdict", "occurred_at": at, "session": {"anchor": "github:42#7"}, "source": {"adapter": "gh-ledger", "key": key},
                "payload": {"repo": "app", "issue": 7, "reviewer": reviewer, "sha": sha, "base": base, "verdict": "approve"}}

    def test_the_first_against_the_default_branch_then_each_since_the_last(self):
        gh = mock.Mock()
        gh.get.return_value = {"files": FILES[:1]}
        gh.repo.return_value = {"private": True}
        reader = mock.Mock(gh=gh, org="acme", warnings=[], cfg=mock.Mock())
        events = [self.verdict("a" * 40, "2026-12-02T10:00:00Z", "1/1"), self.verdict("b" * 40, "2026-12-02T11:00:00Z", "1/2"),
                  self.verdict("c" * 40, "2026-12-02T11:30:00Z", "1/3", reviewer="second")]
        with mock.patch.object(session_tick, "held_keys", return_value=(set(), "")):
            _events, diffs = session_tick.attach_diffs(reader, "http://broker", events)
        asked = [call.args[0] for call in gh.get.call_args_list]
        self.assertEqual(asked, [f"repos/acme/app/compare/{'f' * 40}...{'a' * 40}", f"repos/acme/app/compare/{'a' * 40}...{'b' * 40}"])
        self.assertEqual([d["source"]["key"] for d in diffs], ["1/1", "1/2"], "the gate's verdicts only")
        self.assertEqual(diffs[1]["record"]["commit"], "b" * 40)
        self.assertTrue(diffs[1]["record"]["files"][0]["url"].startswith(f"https://github.com/acme/app/commit/{'b' * 40}#diff-"))
        self.assertIn("diff_summary", events[1]["payload"])

    def test_a_held_verdict_is_not_read_again(self):
        gh = mock.Mock()
        reader = mock.Mock(gh=gh, org="acme", warnings=[], cfg=mock.Mock())
        events = [self.verdict("a" * 40, "2026-12-02T10:00:00Z", "1/1")]
        with mock.patch.object(session_tick, "held_keys", return_value=({"1/1"}, "")):
            _events, diffs = session_tick.attach_diffs(reader, "http://broker", events)
        self.assertEqual(diffs, [])
        gh.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
