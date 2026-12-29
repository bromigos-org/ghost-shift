"""A scheduled job's proactive message keeps its run citation: an owners-only digest's text goes from the file job to the
`keep` job packed (agentlib/ownersdigest.py `pack`), which cuts a text over
MAX_CHARS from its end; the run line sits near the footer's end, so a cut
text starts with it instead, where no code block or HTML can hide it. Fixtures only: made-up jobs and runs.

    python3 -m unittest discover -s tests -p test_digest_citation.py
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

import test_review_and_schedule as T

from agentlib import ownersdigest, schedules

import schedule  # scripts/schedule.py
from test_owners_only import JOB, SECRET_LINE
from test_schedule_cadence import local_cfg

RUN_URL = "https://github.com/example-org/agents/actions/runs/78"


class Pack(unittest.TestCase):
    RUN_LINE = "Schedule `cost-guard` (daily 07:05 America/Los_Angeles), model hive. [Run](" + RUN_URL + ")"
    MARKS = "\n<!-- agent-schedule-found yes -->"

    def packed(self, text, cite=None):
        return ownersdigest.unpack(ownersdigest.pack("t", text, None, cite=self.RUN_LINE if cite is None else cite))["body"]

    def assertCitedFirst(self, body, cited=None):
        # The citation is the text's first paragraph: nothing before it can
        # open a code block, an HTML comment or raw HTML around it.
        self.assertTrue(body.startswith((cited or self.RUN_LINE) + "\n\n"), body[:300])
        self.assertLessEqual(len(body), ownersdigest.MAX_CHARS)
        self.assertTrue(body.endswith("(Cut here: the digest was longer than the store keeps.)"), "the cut is still said")

    def test_a_cut_digest_starts_with_its_citation(self):
        text = "# Cost guard\n\n" + "x" * ownersdigest.MAX_CHARS + "\n" + self.RUN_LINE + self.MARKS
        body = self.packed(text)
        self.assertCitedFirst(body)
        self.assertEqual(len(body), ownersdigest.MAX_CHARS, "the cut keeps as much of the text as fits")
        self.assertIn("# Cost guard", body)

    def test_a_cut_inside_a_code_block_or_raw_html_still_leaves_a_link(self):
        # The cut lands inside each of these, which never closes before the end.
        for opener in ("```\n", "~~~~\n", "<pre>\n", "<!-- note\n", "<div>\n"):
            text = "# Digest\n\n" + opener + "x" * ownersdigest.MAX_CHARS + "\n" + self.RUN_LINE + self.MARKS
            self.assertCitedFirst(self.packed(text))

    def test_a_comment_holding_a_fence_before_a_real_code_block(self):
        text = "<!-- ```\n -->\n\n```\n" + "x" * ownersdigest.MAX_CHARS + "\n```\n" + self.RUN_LINE + self.MARKS
        self.assertCitedFirst(self.packed(text))

    def test_an_earlier_copy_of_the_run_line_does_not_stand_in_for_it(self):
        # A copy hidden in a comment and one in a code block, both kept by the
        # cut; the footer's own line is cut. The citation still comes first.
        for copy in ("<!-- " + self.RUN_LINE + " -->\n", "```\n" + self.RUN_LINE + "\n```\n"):
            text = copy + "x" * ownersdigest.MAX_CHARS + "\n" + self.RUN_LINE + self.MARKS
            self.assertCitedFirst(self.packed(text))

    def test_a_long_or_odd_run_line_keeps_its_run_link_alone(self):
        long_line = "Schedule `cost-guard` (daily 07:05 America/Los_Angeles), model " + "m" * 3000 + ". [Run](" + RUN_URL + ")"
        odd_line = "Schedule `cost-guard` (daily), model <pre>```. [Run](" + RUN_URL + ")"
        for line in (long_line, odd_line):
            text = "x" * ownersdigest.MAX_CHARS + "\n" + line + self.MARKS
            self.assertCitedFirst(self.packed(text, cite=line), cited="[Run](" + RUN_URL + ")")

    def test_short_text_and_a_cut_without_citation_are_as_before(self):
        short = "# Digest\n" + self.RUN_LINE
        self.assertEqual(self.packed(short), short)
        text = "x" * (ownersdigest.MAX_CHARS + 10)
        self.assertEqual(self.packed(text, cite=""), "x" * (ownersdigest.MAX_CHARS - len(ownersdigest._CUT)) + ownersdigest._CUT)
        # A citation with no run link that will not do as a line is left out, not mangled.
        self.assertEqual(self.packed(text, cite="<b>no link</b>"), self.packed(text, cite=""))


class FileJob(T.Base):
    """Through the real file job: a digest over MAX_CHARS still names its run."""
    module = schedule

    def setUp(self):
        super().setUp()
        self.env(IN_SCHEDULE="cost-guard", IN_ACCOUNT="1")
        text = JOB.format(extra="")
        for patcher in (mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, text)),
                        mock.patch.object(schedule.config, "load", lambda path=None: local_cfg())):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_a_digest_over_the_limit_keeps_its_run_link(self):
        # The notes are footer lines, which fit_issue never cuts: with them the
        # owners' text passes MAX_CHARS, and the run line comes before the marks.
        notes = [f"Note {n}: " + "y" * 990 for n in range(80)]
        outputs = {}
        result = {"ok": True, "model": "hive", "fingerprint": "0123456789abcdef"}
        self.put("schedule-file", "tickets.json", {"digest": "# Cost guard\n\n" + SECRET_LINE + "\n", "tickets": [], "notes": notes, "result": result})
        with mock.patch.dict(os.environ, {"TODAY": "2026-11-27", "GITHUB_RUN_ID": "78", "RUN_URL": RUN_URL}), \
             mock.patch.object(schedule.runtime, "set_output", lambda name, value: outputs.__setitem__(name, value)), \
             mock.patch.object(schedule, "hand_on", lambda name, value: outputs.__setitem__(name, value)):
            schedule.file()
        kept = ownersdigest.unpack(outputs["OWNERS_DIGEST"])
        self.assertIn("Cut here", kept["body"], "the digest did reach the packer's limit")
        self.assertLessEqual(len(kept["body"]), ownersdigest.MAX_CHARS)
        self.assertTrue(kept["body"].startswith("Schedule `cost-guard` ("), kept["body"][:200])
        self.assertIn(f"[Run]({RUN_URL})", kept["body"].split("\n\n", 1)[0])


if __name__ == "__main__":
    unittest.main()
