"""A finding about one input is answered for its whole kind (control#6058).

The shift doctor's friction pass found 59 tickets stopped as `turned_down`
in 48 hours (2026-12-20): the gate asked for changes in `max_findings_rounds`
reviews. Their findings (control#3816, #4023, #4025, #4026, #4027, #4038,
#4060, #4067) shared one shape, not one heading: one `path:line` input or
failure path the change still gets wrong ("still accepts ...", "still fails
open ..."), with a regression test asked for. The fix-round brief told the
writer to make "the smallest change that answers it", so each round patched
the example cited and the next review found its sibling.

These tests read the briefs the work run itself builds (work.py
`build_round_prompt` for a fix round, `build_prompt` in fix mode for a fix
attempt on an open pull request), with every section it appends, and check
what the writer is told there: the rule is in the steps it follows, before the
findings it answers, the same in both briefs, with the scope limit beside it,
and nothing else in the assembled brief still asks for the smallest change.
The reviewer's rubric (prompts/review.md) is a person's file and is not
changed here (VECTOR's narrowing, 2026-12-26).

The rule stands in prompts/fix-points.md and half the tickets get it until
the split ends (agentlib/fixpoints.py), so its effect can be counted.
"""

from __future__ import annotations

import os
import re
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fake_github as fx  # noqa: E402  - puts scripts/ on the path
import work  # noqa: E402
from agentlib import addressed, fixpoints, prompts, selfcheck  # noqa: E402
from test_act_and_work import FIX, NEW, WorkBase  # noqa: E402

# The rule, from where it starts to where it ends; each brief must carry it whole.
RULE = re.compile(r"Look at every other place in your change that makes the same check .*? a sibling left open is the same finding still open\.")
# A finding of the shape the friction pass found: one case "still" wrong.
FINDING = "[still] Stand-in more generous than the real thing: `app/parse.py:40` still accepts an empty name; add a regression test."


class Briefs(WorkBase):
    """The two briefs as the work run builds them, for a ticket in the half that `half` says."""

    half = True

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(fixpoints, "on", lambda *a: self.half)
        patch.start()
        self.addCleanup(patch.stop)

    def round_brief(self) -> str:
        return work.build_round_prompt(fx.cfg(), dict(NEW, round=2), self.gh.issue("acme", "app", 7), [FINDING], "contract")

    def fix_brief(self) -> str:
        self.gh.pulls[("app", 12)] = fx.pull(12, 7)
        with mock.patch.dict(os.environ, {"CONTROL_TOKEN": "t"}), mock.patch.object(work, "GitHub", lambda token, api=None: self.control), \
                mock.patch.object(work, "last_rejection", lambda *a: None):
            return work.build_prompt(fx.cfg(), self.gh, FIX, "main", self.gh.issue("acme", "app", 7))

    def steps(self, brief: str) -> str:
        """The numbered steps the writer follows: from "## What to do" to the next heading."""
        start = brief.index("## What to do\n")
        end = brief.index("\n## ", start + 1)
        return brief[start:end]

    def briefs(self):
        return (("fix round", self.round_brief()), ("fix attempt", self.fix_brief()))


class RenderedBriefsCarryTheRule(Briefs):
    def test_each_brief_tells_the_writer_the_rule_once_in_the_steps_it_follows(self):
        for name, brief in self.briefs():
            with self.subTest(name):
                self.assertEqual(len(RULE.findall(brief)), 1, "the rule is said once in the whole brief")
                self.assertRegex(self.steps(brief), RULE, "and it is one of the steps, not a note somewhere after them")

    def test_the_rule_comes_before_the_finding_it_answers(self):
        brief = self.round_brief()
        self.assertIn(FINDING, brief)
        self.assertLess(RULE.search(brief).start(), brief.index(FINDING))

    def test_both_briefs_tell_the_writer_the_same_rule(self):
        # A fix round and a fix attempt answer the same reviewer; one edited without the other is a drift.
        (_, one), (_, other) = self.briefs()
        self.assertEqual(RULE.search(one).group(0), RULE.search(other).group(0))

    def test_the_rule_asks_for_a_regression_test_for_each_sibling_it_fixes(self):
        for name, brief in self.briefs():
            with self.subTest(name):
                self.assertIn("a regression test for the case it cites and for each sibling you fix", RULE.search(brief).group(0))

    def test_no_part_of_an_assembled_brief_still_asks_for_the_smallest_change(self):
        # The house rules, the company's rules and the playbooks are appended to the template: none may undo the rule.
        for name, brief in self.briefs():
            with self.subTest(name):
                self.assertNotRegex(brief, r"(?i)smallest change")

    def test_the_rule_widens_the_answer_to_its_kind_and_never_the_change(self):
        limits = {"fix round": "do not change what the findings do not touch", "fix attempt": "Fix what is listed; do not widen the change."}
        for name, brief in self.briefs():
            with self.subTest(name):
                self.assertIn(limits[name], self.steps(brief))

    def test_a_wrong_finding_is_still_answered_with_what_shows_it(self):
        for name, brief in self.briefs():
            with self.subTest(name):
                self.assertIn("where a finding is wrong, leave the right code alone and show why", self.steps(brief))

    def test_a_part_that_belongs_here_is_built_and_added_to_the_contract(self):
        # Until 2026-12-26 both briefs said only what to do with a part that belongs elsewhere.
        for name, brief in self.briefs():
            with self.subTest(name):
                self.assertRegex(self.steps(brief), r"can be built in this repository:\*\* build it, .*that part added as `OUT/acceptance-amended\.md`")

    def test_a_note_in_the_form_asked_for_is_not_words_to_the_reviewer(self):
        note = ("1. fixed: a name after a job that a surname follows. Also tested: a surname the list does not hold. Test: test_unlisted_surname\n"
                "2. not changed: the stand-in already refuses it: tests/test_a.py:41, `POST /x` answers 404")
        self.assertEqual(addressed.find({"note": note}), [])


class TheOtherHalf(Briefs):
    half = False

    def test_its_briefs_are_the_old_ones(self):
        added = prompts.load_template("fix-points.md").strip()
        for name, brief in self.briefs():
            with self.subTest(name):
                self.assertNotIn(added.splitlines()[0], brief)
                self.assertNotRegex(brief, RULE)
        self.assertIn("on top of your commits: the smallest change that answers it. A finding that a stand-in", self.round_brief())


class TheSplit(unittest.TestCase):
    """Counted and taken out by December 29, 2026: the text for everyone or for no one, and agentlib/fixpoints.py with it."""

    BEFORE = datetime(2026, 12, 29, 12, tzinfo=timezone.utc)

    def test_it_ends_by_itself_with_december_29(self):
        self.assertEqual(fixpoints.ENDS, datetime(2026, 12, 30, 8, tzinfo=timezone.utc))
        cfg = fx.cfg(selfcheck_percent=50)
        last = fixpoints.ENDS - timedelta(seconds=1)
        self.assertTrue(any(fixpoints.on(cfg, "app", n, last) for n in range(20)))
        self.assertFalse(any(fixpoints.on(cfg, "app", n, fixpoints.ENDS) for n in range(200)))

    def test_half_the_tickets_and_not_the_self_checks_half(self):
        cfg = fx.cfg(selfcheck_percent=50)
        both = [(selfcheck.on(50, "app", n), fixpoints.on(cfg, "app", n, self.BEFORE)) for n in range(1, 801)]
        for pair in ((True, True), (True, False), (False, True), (False, False)):
            self.assertTrue(140 < both.count(pair) < 260, (pair, both.count(pair)))

    def test_only_where_the_writers_are_split_already(self):
        self.assertFalse(any(fixpoints.on(fx.cfg(selfcheck_percent=0), "app", n, self.BEFORE) for n in range(200)))


if __name__ == "__main__":
    unittest.main()
