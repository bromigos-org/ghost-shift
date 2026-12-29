"""A run too large for one change, cut by code (ticket 338; agentlib/sizecheck.py
`after_run`): when no model reads its record, its own lines per file feed a
split into 2 to 4 ordered parts by file area, each waiting on the one before,
held to every rule a model's split is held to, and written to the Split
ledger as outcome=split rule=split.after-run."""

from __future__ import annotations

import unittest

import fake_github as fx

from agentlib import sizecheck
from agentlib.github import ACTIONS_BOT
from test_sizecheck import pol

# The verify job's record as work.py `size_breakdown` writes it: 1,484 lines across three areas.
RECORD = """Agent run: result: too large: split the task (1,484 changed lines; the limit is 1,000).

**Lines per file**, largest first (the limit is 1000 changed lines):

| Lines | File |
| ---: | --- |
| 640 | `desk/deskd.py` |
| 310 | `tests/test_deskd.py` |
| 280 | `scripts/agentlib/feed.py` |
| 134 | `docs/desk.md` |
| 120 | `tests/test_feed.py` |

**Not counted** toward the limit (projects.yml `uncounted`; held to their own ceilings):

| Lines | File | Kind |
| ---: | --- | --- |
| 9,000 | `package-lock.json` | lock |

Needs a person: split it."""


def cut(record=RECORD, **over):
    args = {"repo": "app", "issue": 12, "title": "Show the desk's screen when the wheel is taken", "kind": "", "paths": (), "depth": 0,
            "split": pol().split, "max_lines": 1000, "policy": pol()}
    args.update(over)
    return sizecheck.after_run(record, **args)


class AfterRun(unittest.TestCase):
    def test_three_areas_become_three_ordered_parts(self):
        outcome, rule, parts, reason, _of = cut()
        self.assertEqual((outcome, rule, len(parts)), ("split", "split.after-run", 3))
        self.assertEqual([p["paths"] for p in parts], [["desk/deskd.py", "tests/test_deskd.py"], ["scripts/agentlib/feed.py", "tests/test_feed.py"],
                                                       ["docs/desk.md"]], "largest area first; a test goes with the code it tests")
        self.assertEqual([p["size"] for p in parts], [950, 400, 134])
        self.assertEqual([p["after"] for p in parts], [False, True, True], "each part waits on the one before it")
        self.assertIn("1,484 lines", reason)

    def test_the_split_ledger_says_split_after_run(self):
        _outcome, rule, parts, reason, _of = cut()
        made = sizecheck.key(sizecheck.LARGE, "app", 12, fx.EPOCH)
        text = sizecheck.comment(made, "split", rule, 0, sizecheck.NO_REQUEST, fx.TICK_RUN,
                                 sizecheck.block(reason, parts, 0, (), len(parts), "Show the desk's screen when the wheel is taken"), "split")
        (line,) = sizecheck.lines([fx.comment(text, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual((line["key"], line["outcome"], line["rule"]), (made, "split", "split.after-run"))
        self.assertEqual(len(line["block"]["children"]), 3)
        self.assertIn("Start it after part 1 has landed", line["block"]["children"][1]["start"])

    def test_more_areas_than_four_are_merged_smallest_first(self):
        rows = "".join(f"| {n} | `area{i}/f.py` |\n" for i, n in enumerate((400, 300, 200, 100, 90, 80)))
        record = f"too large: split the task (1,170 changed lines; the limit is 1,000).\n\n**Lines per file**\n\n| Lines | File |\n| ---: | --- |\n{rows}"
        outcome, _rule, parts, _reason, _of = cut(record)
        self.assertEqual(outcome, "split")
        self.assertEqual([p["size"] for p in parts], [400, 300, 270, 200], "the 90 and 80 areas, then the 100, merged into one part")

    def test_it_will_not_cut_what_areas_cannot(self):
        one_area = RECORD.replace("`tests/test_deskd.py`", "`desk/more.py`").replace("`scripts/agentlib/feed.py`", "`desk/feed.py`") \
            .replace("`docs/desk.md`", "`desk/desk.md`").replace("`tests/test_feed.py`", "`desk/f.py`")
        too_big = RECORD.replace("| 640 |", "| 1,200 |")
        unnamed = RECORD.replace("| 120 | `tests/test_feed.py` |", "| 120 | and 3 more file(s) |")
        for record in (one_area, too_big, unnamed, "too large: split the task (1,484 changed lines; the limit is 1,000).", ""):
            with self.subTest(record=record[-60:]):
                outcome, rule, parts, _reason, _of = cut(record)
                self.assertEqual((outcome, rule, parts), ("person", "large.no-areas", []))

    def test_the_other_table_order_reads_the_same(self):
        record = ("too large: split the task (1,017 changed lines; the limit is 1,000).\n\n**Lines per file**\n\n| File | Lines |\n| --- | --- |\n"
                  "| src/parser.py | 610 |\n| tests/fixtures/dump.json | 407 |\n")
        self.assertEqual(sizecheck.record_files(record), [("src/parser.py", 610), ("tests/fixtures/dump.json", 407)])

    def test_a_file_only_the_run_made_is_named_by_its_folder(self):
        made_by_the_run = {"scripts/agentlib/feed.py"}
        outcome, _rule, parts, _reason, _of = cut(on_default=lambda path: path not in made_by_the_run)
        self.assertEqual(outcome, "split")
        self.assertEqual(parts[1]["paths"], ["scripts/agentlib/*", "tests/test_feed.py"])

    def test_every_rule_of_a_split_still_holds(self):
        self.assertEqual(cut(depth=2)[:2], ("person", "large.depth"))
        self.assertEqual(cut(paths=("desk/**",))[:2], ("person", "large.wider"), "a part outside what the ticket may touch")
        self.assertEqual(cut(max_lines=500)[:2], ("person", "large.no-areas"), "an area over the limit is not cut by code")


if __name__ == "__main__":
    unittest.main()
