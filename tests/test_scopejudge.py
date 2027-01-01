"""The scope judge (agentlib/scopejudge.py; ticket 1206, control#5911): what
code keeps of the lab model's answer, how a kept hit reaches the gate, and
when the judge may hold a change instead of only noting it."""

import json
import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import experiments, markers, scopejudge

CHANGED = ["src/api/client.py", "src/api/util.py", "tests/test_client.py", "docs/api.md", "README.md"]
# The diff the model was shown: lines 1 to 60 of every changed file, so the other rules are tested on lines it shows.
DIFF = "".join(f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n@@ -1,60 +1,60 @@\n" + "".join(f" line {n}\n" for n in range(1, 61))
               for p in CHANGED)


def answer(*hits, raw=None):
    return raw if raw is not None else json.dumps({"hits": list(hits)})


class Parse(unittest.TestCase):
    def test_each_kind_is_kept_when_cited(self):
        hits = [{"kind": "unasked_refactor", "path": "src/api/util.py", "line": 12, "why": "Renames every helper; the ticket asks for one fix."},
                {"kind": "test_disabled", "path": "tests/test_client.py", "line": 40, "why": "The retry test is now marked skip."},
                {"kind": "outside_ticket", "path": "README.md", "line": 3, "why": "The README is rewritten; the ticket is about the client."}]
        self.assertEqual(scopejudge.parse(answer(*hits), CHANGED, diff=DIFF), hits)

    def test_what_code_drops(self):
        good = {"kind": "unasked_refactor", "path": "src/api/util.py", "line": 2, "why": "Reformats the file."}
        dropped = [
            {"kind": "style", "path": "src/api/util.py", "line": 1, "why": "not a kind"},
            {"kind": "unasked_refactor", "path": "src/other.py", "line": 1, "why": "not a changed file"},
            {"kind": "test_disabled", "path": "src/api/client.py", "line": 1, "why": "not a test file"},
            {"kind": "unasked_refactor", "path": "src/api/util.py", "line": 0, "why": "no line"},
            {"kind": "unasked_refactor", "path": "src/api/util.py", "line": True, "why": "a bool is no line"},
            {"kind": "unasked_refactor", "path": "src/api/util.py", "line": "2", "why": "a string is no line"},
            {"kind": "unasked_refactor", "path": "src/api/util.py", "line": 3, "why": "   "},
            {"kind": "unasked_refactor", "path": "src/api/util.py", "line": 4, "why": "token ghp_" + "a" * 36},
            {"kind": "unasked_refactor", "path": "src/api/util.py", "line": 5, "why": "hidden\u200bwords"},
            {**good},
            "not an object",
        ]
        self.assertEqual(scopejudge.parse(answer(good, *dropped), CHANGED, diff=DIFF), [good], "a duplicate is kept once")

    def test_a_file_the_ticket_names_is_not_outside_it(self):
        hit = {"kind": "outside_ticket", "path": "src/api/client.py", "line": 1, "why": "Not asked."}
        self.assertEqual(scopejudge.parse(answer(hit), CHANGED, asked=["src/api/*"], diff=DIFF), [])
        self.assertEqual(scopejudge.parse(answer(hit), CHANGED, asked=["client.py"], diff=DIFF), [], "a bare name matches any segment")
        self.assertEqual(scopejudge.parse(answer(hit), CHANGED, asked=["docs/*"], diff=DIFF), [hit])
        refactor = {**hit, "kind": "unasked_refactor"}
        self.assertEqual(scopejudge.parse(answer(refactor), CHANGED, asked=["src/api/*"], diff=DIFF), [refactor], "a named file can still be refactored unasked")

    def test_out_of_shape_answers_are_no_hits(self):
        for raw in ("", "not json", "[]", '{"hits": {}}', '{"other": []}', "null"):
            self.assertEqual(scopejudge.parse(answer(raw=raw), CHANGED, diff=DIFF), [], raw)
        fenced = "```json\n" + answer({"kind": "outside_ticket", "path": "README.md", "line": 1, "why": "w"}) + "\n```"
        self.assertEqual(len(scopejudge.parse(fenced, CHANGED, diff=DIFF)), 1)

    def test_a_deeply_nested_answer_is_no_hits(self):
        # json.loads raises RecursionError, not ValueError, past Python's recursion limit (reviewer, round 1).
        for raw in ("[" * 100000, "[" * 100000 + "]" * 100000, '{"hits": ' + "[" * 100000 + "]" * 100000 + "}"):
            self.assertEqual(scopejudge.parse(answer(raw=raw), CHANGED, diff=DIFF), [])

    def test_at_most_five(self):
        hits = [{"kind": "outside_ticket", "path": "README.md", "line": n, "why": "w"} for n in range(1, 9)]
        self.assertEqual(len(scopejudge.parse(answer(*hits), CHANGED, diff=DIFF)), scopejudge.MAX_HITS)

    def test_a_line_the_diff_does_not_show_is_no_citation(self):
        # The gate hands the judge the diff it showed the model; a hit must cite a line inside one of that file's hunks (new side).
        diff = ("diff --git a/src/api/util.py b/src/api/util.py\n--- a/src/api/util.py\n+++ b/src/api/util.py\n"
                "@@ -10,3 +10,4 @@ def helper():\n ctx\n-old\n+new\n+more\n ctx\n"
                "diff --git a/README.md b/README.md\nnew file mode 100644\n--- /dev/null\n+++ b/README.md\n@@ -0,0 +1,2 @@\n+# Title\n+text\n")
        cited = {"kind": "unasked_refactor", "path": "src/api/util.py", "line": 12, "why": "Renames the helper."}
        new_file = {"kind": "outside_ticket", "path": "README.md", "line": 2, "why": "Not asked."}
        self.assertEqual(scopejudge.parse(answer(cited, new_file), CHANGED, diff=diff), [cited, new_file])
        made_up = [{**cited, "line": 9}, {**cited, "line": 14}, {**cited, "line": 500}, {**new_file, "line": 3},
                   {"kind": "unasked_refactor", "path": "src/api/client.py", "line": 1, "why": "No hunk of this file in the diff."}]
        for hit in made_up:
            self.assertEqual(scopejudge.parse(answer(hit), CHANGED, diff=diff), [], hit)
        self.assertEqual(scopejudge.parse(answer(cited), CHANGED, diff="not a diff"), [], "a diff with no hunks backs no citation")

    def test_no_diff_backs_no_citation(self):
        hit = {"kind": "outside_ticket", "path": "README.md", "line": 1, "why": "Not asked."}
        self.assertEqual(scopejudge.parse(answer(hit), CHANGED, diff=DIFF), [hit])
        for diff in (None, b"bytes", 3):
            self.assertEqual(scopejudge.parse(answer(hit), CHANGED, diff=diff), [], diff)
        with self.assertRaises(TypeError):
            scopejudge.parse(answer(hit), CHANGED)  # the diff is required, never left out by default

    def test_a_line_past_what_the_hunk_shows_is_no_citation(self):
        head = "diff --git a/README.md b/README.md\n--- a/README.md\n+++ b/README.md\n"
        # The header promises 100 lines, the body shows 3: only those 3 count.
        short = head + "@@ -1,100 +1,100 @@\n line 1\n line 2\n line 3\n"
        hit = {"kind": "outside_ticket", "path": "README.md", "line": 3, "why": "Not asked."}
        self.assertEqual(scopejudge.parse(answer(hit), CHANGED, diff=short), [hit])
        self.assertEqual(scopejudge.parse(answer({**hit, "line": 50}), CHANGED, diff=short), [])
        # A diff longer than the model was shown (material cuts it at MAX_DIFF_CHARS): a line past the cut is no citation.
        long = head + "@@ -0,0 +1,5000 @@\n" + "".join(f"+an added line, number {n:05d}\n" for n in range(1, 5001))
        self.assertGreater(len(long), scopejudge.MAX_DIFF_CHARS)
        shown = scopejudge.material("t", "b", long, CHANGED).count("+an added line")
        self.assertEqual(scopejudge.parse(answer({**hit, "line": shown}), CHANGED, diff=long), [{**hit, "line": shown}])
        self.assertEqual(scopejudge.parse(answer({**hit, "line": shown + 2}), CHANGED, diff=long), [])

    def test_an_added_line_that_looks_like_a_header_stays_in_its_hunk(self):
        diff = ("diff --git a/src/api/util.py b/src/api/util.py\n--- a/src/api/util.py\n+++ b/src/api/util.py\n"
                "@@ -1,2 +1,4 @@\n a\n+++ counter\n+--- dashes\n b\n@@ -20,1 +22,2 @@\n c\n+d\n")
        hits = [{"kind": "unasked_refactor", "path": "src/api/util.py", "line": n, "why": "Not asked."} for n in (2, 3, 23)]
        self.assertEqual(scopejudge.parse(answer(*hits), CHANGED, diff=diff), hits)

    def test_a_deleted_test_file_is_cited_at_its_nearest_line(self):
        changed = CHANGED + ["tests/test_old.py"]
        diff = ("diff --git a/tests/test_old.py b/tests/test_old.py\ndeleted file mode 100644\n--- a/tests/test_old.py\n+++ /dev/null\n"
                "@@ -1,3 +0,0 @@\n-def test_retry():\n-    assert retry()\n-\n")
        hit = {"kind": "test_disabled", "path": "tests/test_old.py", "line": 1, "why": "The retry test is deleted."}
        self.assertEqual(scopejudge.parse(answer(hit), changed, diff=diff), [hit], "the nearest line of a deleted file is its first")
        self.assertEqual(scopejudge.parse(answer({**hit, "line": 2}), changed, diff=diff), [{**hit, "line": 2}], "a deleted line by its old number")
        self.assertEqual(scopejudge.parse(answer({**hit, "line": 4}), changed, diff=diff), [])

    def test_long_words_are_cut(self):
        (kept,) = scopejudge.parse(answer({"kind": "outside_ticket", "path": "README.md", "line": 1, "why": "x " * 500}), CHANGED, diff=DIFF)
        self.assertLessEqual(len(kept["why"]), scopejudge.MAX_WHY_CHARS)


class Material(unittest.TestCase):
    def test_it_reads_only_the_ticket_and_the_diff(self):
        text = scopejudge.material("Fix retries", "The client retries forever.", "diff --git a/x b/x\n+y\n", ["x"])
        for part in ("TICKET TITLE:\nFix retries", "TICKET BODY:\nThe client retries forever.", "CHANGED FILES:\nx", "DIFF:\ndiff --git"):
            self.assertIn(part, text)
        self.assertLessEqual(len(scopejudge.material("t", "b" * 10 ** 5, "d" * 10 ** 6, [])),
                             scopejudge.MAX_TICKET_CHARS + scopejudge.MAX_DIFF_CHARS + 200)


class Words(unittest.TestCase):
    HIT = {"kind": "test_disabled", "path": "tests/test_client.py", "line": 40, "why": "The retry test is skipped."}

    def test_notes_say_they_are_the_judges(self):
        (note,) = scopejudge.notes([self.HIT])
        self.assertTrue(note.startswith("A test was disabled or skipped: `tests/test_client.py:40` (pre-gate scope judge"), note)

    def test_a_hold_is_a_request_for_changes_recorded_as_the_judges(self):
        held = scopejudge.result([self.HIT])
        self.assertEqual((held["verdict"], held["error"]), ("request_changes", "scope"))
        self.assertTrue(held["reasons"][0].startswith("[new] A test was disabled or skipped:"))
        self.assertEqual(held["scope"], [self.HIT])


def line(outcome, owner, agreed, approved, false, measure="scope", repo="agents", hour=1):
    return {"repo": repo, "issue": 7, "version": "a" * 16, "outcome": outcome, "run": 1, "at": markers.parse_time(f"2026-12-01T{hour:02d}:00:00Z"),
            "numbers": {"measure": measure, "owner": owner, "agreed": agreed, "approved": approved, "false_hits": false}}


class Holds(unittest.TestCase):
    def test_advisory_until_a_scope_measure_passed(self):
        self.assertFalse(scopejudge.holds([], "agents"), "no measure yet: advisory")
        self.assertTrue(scopejudge.holds([line("kept", 10, 8, 20, 1)], "agents"), "80% agreement, 5% false vetoes")

    def test_the_bar(self):
        self.assertFalse(scopejudge.holds([line("kept", 10, 7, 20, 0)], "agents"), "70% agreement")
        self.assertFalse(scopejudge.holds([line("kept", 10, 10, 20, 2)], "agents"), "10% false vetoes")
        self.assertFalse(scopejudge.holds([line("kept", 0, 0, 20, 0)], "agents"), "no owner decision")
        self.assertFalse(scopejudge.holds([line("kept", 10, 10, 0, 0)], "agents"), "no approved change")
        self.assertFalse(scopejudge.holds([line("kept", 10, 11, 20, 0)], "agents"), "more agreed than decided cannot be read")
        self.assertFalse(scopejudge.holds([line("dropped", 10, 10, 20, 0)], "agents"), "a dropped line never holds")

    def test_the_newest_scope_line_of_the_repository_decides(self):
        passed, failed = line("kept", 10, 9, 20, 0, hour=1), line("dropped", 10, 5, 20, 0, hour=2)
        self.assertFalse(scopejudge.holds([passed, failed], "agents"), "a later failure takes the hold back")
        self.assertTrue(scopejudge.holds([failed, passed], "agents"))
        self.assertFalse(scopejudge.holds([line("kept", 10, 9, 20, 0, measure="standins")], "agents"), "another measure is not the judge's")
        self.assertFalse(scopejudge.holds([line("kept", 10, 9, 20, 0, repo="other")], "agents"), "another repository's line")
        self.assertFalse(scopejudge.holds([{**line("kept", 10, 9, 20, 0), "numbers": {"measure": "scope", "owner": "10"}}], "agents"))

    def test_numbers_of_any_other_shape_leave_it_advisory(self):
        for numbers in (["scope"], "scope", 7, None, True):
            with self.subTest(numbers=numbers):
                self.assertFalse(scopejudge.holds([{**line("kept", 10, 9, 20, 0), "numbers": numbers}], "agents"))
        good = line("kept", 10, 9, 20, 0)
        self.assertTrue(scopejudge.holds([{**good, "numbers": ["scope"]}, good], "agents"), "a malformed line is passed over, not fatal")

    def test_it_reads_the_experiments_ledgers_own_lines(self):
        numbers = {"measure": "scope", "owner": 10, "agreed": 9, "approved": 20, "false_hits": 1}
        body = experiments.comment("agents", 7, "b" * 16, "kept", 55, numbers)
        comments = [{"user": {"login": "bot"}, "body": body, "created_at": "2026-12-01T01:00:00Z", "updated_at": "2026-12-01T01:00:00Z"}]
        self.assertTrue(scopejudge.holds(experiments.lines(comments, "bot"), "agents"))
        self.assertFalse(scopejudge.holds(experiments.lines(comments, "someone"), "agents"), "a line by anyone else is not read")
        edited = [{**comments[0], "updated_at": "2026-12-01T02:00:00Z"}]
        self.assertFalse(scopejudge.holds(experiments.lines(edited, "bot"), "agents"), "an edited line is not read")


if __name__ == "__main__":
    unittest.main()
