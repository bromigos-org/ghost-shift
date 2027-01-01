"""A step's diff from the tick's side (agentlib/stepdiff.py, scripts/session_tick.py
`attach_diffs`): a new pull request's files from GitHub become the
desktop's diff record and the event's `diff_summary`; a public repository's
lines through the public guard; read only for openings the store lacks."""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import sessions, stepdiff

import session_tick

PATCH = "@@ -10,3 +10,4 @@ fn strip_symbols\n let out = build();\n-keep_debug(&out);\n+strip_debug(&mut out);\n+log(\"done\");\n\\ No newline at end of file"
PULL = {"base": {"sha": "a1b2c3d4e5", "repo": {"private": False}}, "head": {"sha": "e4f5a6b7c8"}}
FILES = [{"filename": "src/package.rs", "status": "modified", "additions": 2, "deletions": 1, "changes": 3, "patch": PATCH},
         {"filename": "assets/icon.png", "status": "modified", "additions": 0, "deletions": 0, "changes": 0},
         {"filename": "big/generated.json", "status": "added", "additions": 90000, "deletions": 0, "changes": 90000}]


def the_store(case):
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sessions"))
    try:
        import sessions as store
    except ImportError:
        case.skipTest("the store's module needs its own environment")
    return store


def added(name, lines, start=1):
    """A new file as GitHub gives it, in hunks of 100 lines."""
    parts = [lines[n:n + 100] for n in range(0, len(lines), 100)]
    patch = "\n".join(f"@@ -0,0 +{start + 100 * n},{len(part)} @@\n" + "\n".join("+" + line for line in part) for n, part in enumerate(parts))
    return {"filename": name, "status": "added", "additions": len(lines), "deletions": 0, "changes": len(lines), "patch": patch}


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
        store = the_store(self)
        record, summary = stepdiff.from_pull("acme", "app", 474, PULL, FILES)
        self.assertIsNotNone(store.check_diff_record(record), "the record is in the store's shape")

    def test_its_size_is_counted_as_the_store_counts_it(self):
        store = the_store(self)
        for value in ("plain", "é and \U0001f47b", "a < b && `c` @d >", "tab\t \"quoted\" \\ back", {"a": ["ü", 1, None, True]}):
            self.assertEqual(stepdiff.stored_size(value), len(store.dumps(value)), value)
        self.assertLess(stepdiff.MAX_RECORD_BYTES, store.MAX_DIFF_RECORD_BYTES)
        self.assertLess(stepdiff.MAX_LINES, store.MAX_DIFF_KEPT_LINES)
        self.assertLessEqual(stepdiff.MAX_HUNKS, store.MAX_DIFF_HUNKS * 10)

    def test_a_change_over_the_stores_size_is_cut_and_the_small_file_after_it_stays(self):
        store = the_store(self)
        # 9,000 lines are within the cap on lines; at 12 bytes a ghost and 6 a `<` they are over 1 MiB in the store alone.
        lines = [f"{n} " + "\U0001f47b<é" * 10 for n in range(9000)]
        record, summary = stepdiff.from_pull("acme", "app", 1, PULL, [added("big.txt", lines), added("small.txt", ["one", "two"])])
        self.assertLessEqual(len(store.dumps(record)), stepdiff.MAX_RECORD_BYTES)
        self.assertGreater(len(store.dumps(record)), stepdiff.MAX_RECORD_BYTES - 50_000, "no more is cut than has to be")
        big, small = record["files"]
        kept = [line["s"] for hunk in big["hunks"] for line in hunk["lines"]]
        self.assertEqual(kept, lines[:len(kept)], "whole lines, no character cut in two")
        self.assertEqual(big["hunks_omitted"], 90 - len(big["hunks"]))
        self.assertGreater(big["hunks_omitted"], 0)
        self.assertEqual([line["s"] for line in small["hunks"][0]["lines"]], ["one", "two"])
        self.assertTrue(record["truncated"] and summary["truncated"])
        self.assertEqual(store.check_diff_record(record), record, "the store takes it as it is")

    def test_a_commits_record_is_within_the_size_too(self):
        store = the_store(self)
        record, _summary = stepdiff.from_compare("acme", "app", "a" * 40, "b" * 40, [added("big.txt", ["<" * 1000] * 400)])
        self.assertTrue(record["truncated"])
        self.assertLessEqual(len(store.dumps(record)), stepdiff.MAX_RECORD_BYTES)

    def test_names_alone_over_the_size(self):
        files = [added("\U0001f47b" * 290 + str(n), ["x"]) for n in range(300)]
        record, _summary = stepdiff.from_pull("acme", "app", 1, PULL, files)
        self.assertLessEqual(stepdiff.stored_size(record), stepdiff.MAX_RECORD_BYTES)
        self.assertTrue(0 < len(record["files"]) < 300 and record["truncated"])
        self.assertEqual(record["totals"]["files"], 300, "the totals still say them all")


class Attached(unittest.TestCase):
    def event(self, number=474):
        return {"type": "pr.opened", "source": {"adapter": "gh-pr", "key": f"pr/42/{number}/opened"},
                "payload": {"repo": "app", "pr": number, "issue": 7}}

    def reader(self):
        gh = mock.Mock()
        gh.pull.return_value = dict(PULL, base={"sha": "a1b2c3d4e5", "repo": {"private": True}})
        gh.pull_files.return_value = FILES[:1]
        return mock.Mock(gh=gh, org="acme", forge=True, warnings=[], cfg=mock.Mock())

    def test_on_github_no_pull_request_is_read_or_asked_about(self):
        reader, events = self.reader(), [self.event()]
        reader.forge = False
        with mock.patch.object(session_tick, "held_keys") as asked:
            self.assertEqual(session_tick.attach_diffs(reader, "http://broker", events), ([self.event()], []))
        asked.assert_not_called()
        self.assertEqual((reader.gh.mock_calls, reader.warnings), ([], []))

    def test_a_forge_run_without_a_client_says_so_once(self):
        reader = self.reader()
        reader.gh, events = session_tick.NoGitHub(), [self.event(474), self.event(475)]
        with mock.patch.object(session_tick, "held_keys", return_value=(set(), "")), mock.patch("builtins.print") as said:
            self.assertEqual(session_tick.attach_diffs(reader, "http://broker", events)[1], [])
        self.assertEqual((said.call_count, reader.warnings), (1, []))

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


class Sent(unittest.TestCase):
    """`send_diffs`: what the store refuses is named, and nothing else is lost with it."""

    def diff(self, key, text="x"):
        record, _summary = stepdiff.from_pull("acme", "app", 474, PULL, [added("a.txt", [text])])
        return {"source": {"adapter": "gh-pr", "key": key}, "record": record}

    def send(self, diffs, answer):
        bodies, warnings = [], []

        def post(request, **_more):
            bodies.append(json.loads(request.data))
            return answer(bodies[-1]["diffs"])
        with mock.patch.object(session_tick, "fresh_identity", return_value="t"), mock.patch.object(session_tick.brokerclient, "answer", side_effect=post):
            return session_tick.send_diffs("http://broker", diffs, warnings), bodies, warnings

    def test_a_refused_one_is_a_warning_with_its_name_and_the_others_count(self):
        def answer(diffs):
            return 200, {"results": [{"source": d["source"], **({"result": "refused", "why": "too_large"} if d["source"]["key"] == "pr/1/2/opened"
                                                                else {"result": "kept"})} for d in diffs]}
        counts, bodies, warnings = self.send([self.diff(f"pr/1/{n}/opened") for n in (1, 2, 3)], answer)
        self.assertEqual((counts, len(bodies)), ({"kept": 2, "refused": 1}, 1))
        self.assertEqual(warnings, ["the session store refused the diff of pr/1/2/opened (too_large)"])

    def test_more_than_one_body_takes_goes_in_several(self):
        diffs = [self.diff(f"pr/1/{n}/opened") for n in range(8)]
        with mock.patch.object(session_tick, "MAX_DIFFS_BODY", 2000):
            counts, bodies, warnings = self.send(diffs, lambda found: (200, {"results": [{"source": d["source"], "result": "kept"} for d in found]}))
            self.assertTrue(all(len(json.dumps(body, separators=(",", ":"))) <= 2000 for body in bodies))
        self.assertGreater(len(bodies), 1)
        self.assertEqual([d for body in bodies for d in body["diffs"]], diffs, "each once, in order")
        self.assertEqual((counts, warnings), ({"kept": 8}, []))

    def test_a_body_that_is_not_taken_costs_only_itself(self):
        diffs = [self.diff("pr/1/1/opened"), self.diff("pr/1/2/opened")]
        with mock.patch.object(session_tick, "MAX_DIFFS_BODY", 101):
            counts, bodies, warnings = self.send(diffs, lambda found: (400, {}) if found[0]["source"]["key"] == "pr/1/1/opened"
                                                 else (200, {"results": [{"source": found[0]["source"], "result": "kept"}]}))
        self.assertEqual((len(bodies), counts, len(warnings)), (2, {"kept": 1}, 1))
        self.assertIn("answered 400 to 1 of them", warnings[0])

    def test_the_bodies_are_within_the_route(self):
        self.assertLess(session_tick.MAX_DIFFS_BODY, the_store(self).MAX_DIFFS_BODY_BYTES)
        self.assertLess(stepdiff.MAX_RECORD_BYTES * 2, session_tick.MAX_DIFFS_BODY)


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
        reader = mock.Mock(gh=gh, org="acme", control="app", forge=False, warnings=[], cfg=mock.Mock())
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

    def test_a_real_events_diff_is_one_the_store_takes(self):
        # A verdict read from GitHub names its comment's page on its source (agentlib/sessions.py `_event`), and
        # until 2026-12-25 the store refused every diff sent with that.
        event = sessions._event("review.verdict", {"anchor": "github:42#7"}, "2026-12-25T03:29:17Z", ("ghost", "gate"), "gh-ledger", "6060/1",
                                {"repo": "app", "issue": 7, "reviewer": "gate", "sha": "a" * 40, "base": "f" * 40, "verdict": "approve"},
                                url="https://github.com/acme/agents/issues/6060#issuecomment-1")
        self.assertIn("url", event["source"])
        gh = mock.Mock()
        gh.get.return_value, gh.repo.return_value = {"files": FILES[:1]}, {"private": True}
        reader = mock.Mock(gh=gh, org="acme", control="app", forge=False, warnings=[], cfg=mock.Mock())
        with mock.patch.object(session_tick, "held_keys", return_value=(set(), "")):
            events, (diff,) = session_tick.attach_diffs(reader, "http://broker", [event])
        self.assertEqual(diff["source"], {"adapter": "gh-ledger", "key": "6060/1"})
        self.assertIn("url", events[0]["source"], "the event itself keeps it")
        (taken,) = the_store(self).check_diffs({"schema": 1, "diffs": [diff]})
        self.assertIn("record", taken)

    def test_on_github_only_this_repositorys_rounds_are_read(self):
        gh = mock.Mock()
        gh.get.return_value, gh.repo.return_value = {"files": FILES[:1]}, {"private": True}
        reader = mock.Mock(gh=gh, org="acme", control="agents", forge=False, warnings=[], cfg=mock.Mock())
        mine, other = self.verdict("a" * 40, "2026-12-02T10:00:00Z", "1/1"), self.verdict("b" * 40, "2026-12-02T11:00:00Z", "1/2")
        mine["payload"]["repo"] = "agents"
        opened = {"type": "pr.opened", "source": {"adapter": "gh-pr", "key": "pr/42/474/opened"}, "payload": {"repo": "app", "pr": 474}}
        with mock.patch.object(session_tick, "held_keys", return_value=(set(), "")) as asked:
            _events, diffs = session_tick.attach_diffs(reader, "http://broker", [opened, mine, other])
        self.assertEqual([d["source"]["key"] for d in diffs], ["1/1"])
        self.assertEqual([call.args[1:] for call in asked.call_args_list], [("gh-ledger", ["1/1"])])
        gh.pull.assert_not_called()

    def test_a_held_verdict_is_not_read_again(self):
        gh = mock.Mock()
        reader = mock.Mock(gh=gh, org="acme", control="app", forge=False, warnings=[], cfg=mock.Mock())
        events = [self.verdict("a" * 40, "2026-12-02T10:00:00Z", "1/1")]
        with mock.patch.object(session_tick, "held_keys", return_value=({"1/1"}, "")):
            _events, diffs = session_tick.attach_diffs(reader, "http://broker", events)
        self.assertEqual(diffs, [])
        gh.get.assert_not_called()


if __name__ == "__main__":
    unittest.main()
