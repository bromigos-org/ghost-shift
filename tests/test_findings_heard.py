"""A finding the lead said yes to reaches a ghost: its ticket says what it is
in words that pass the ticket standard, not whose it is, and one filed before
that, or under a title with a file name in it, is mended when it is groomed
(agentlib/schedroute.py, groom.py `restructure`, ticketstyle.py). On 27
December 2026, 75 open tickets were held as short of the standard, the shift
doctor's among them, and nobody was told.

    python3 -m unittest discover -s tests -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import groom, schedroute, ticketstyle, triage  # noqa: E402

KEY = "finding/0123456789abcdef/20261225"
SAID = "The scheduled job `sweep` failed its last 3 runs."
SECTIONS = ("title", "what", "why", "if_accepted", "if_declined", "risk")


def finding(said=SAID, lane=triage.COORDINATOR):
    whose = triage.lane_section(lane, "it is a kind of change that needs a yes first (ops)")
    return (f"### {whose['heading']}\n\n{whose['text']}\n\n{said}\n\n## Evidence\n\n- the newest failed run\n\n## What to do\n\n"
            "Fix the cause in scripts/agentlib/sweep.py by a pull request.\n\n## Done when\n\nThe job's next run succeeds.")


def html(text):
    return "".join(f"<h2>{line.lstrip('# ')}</h2>" if line.startswith("#") else f"<p>{line}</p>" for line in text.split("\n") if line)


def short_of(fields):
    return ticketstyle.check({key: fields.get(key, "") for key in SECTIONS})


class WhatItIs(unittest.TestCase):
    def test_a_finding_opens_with_what_it_is(self):
        for lane in (triage.COORDINATOR, triage.LEAD, triage.QUEUED):
            text = schedroute.text("Fix the scheduled job sweep: it fails every run", finding(lane=lane), "Shift doctor", "lead", KEY, repo="agents")
            self.assertTrue(text.startswith(f"## What this is\n\n{SAID}\n"), text[:120])
            self.assertIn(triage.lane_section(lane, "it is a kind of change that needs a yes first (ops)")["text"], text, "whose it is stays in the details")
            self.assertEqual(short_of(groom.parse_text("Fix the scheduled job sweep: it fails every run", html(text))), [])

    def test_a_line_with_a_path_gives_way_to_the_next(self):
        words = ticketstyle.first_words(finding("It is in scripts/agentlib/sweep.py alone.\n\nThe sweep stops before its last page."))
        self.assertEqual(words, "The sweep stops before its last page.")
        self.assertEqual(ticketstyle.first_words("## Evidence\n\n- a/b/c.py"), "")
        self.assertTrue(schedroute.text("The sweep stops", "## Evidence\n\n- a/b/c.py", "Sweep", "lead", KEY).startswith("## What this is\n\nThe sweep stops\n"))


class Mended(unittest.TestCase):
    def test_one_filed_before_is_mended(self):
        now = schedroute.text("Fix the scheduled job sweep: it fails every run", finding(), "Shift doctor", "lead", KEY, repo="agents")
        old = now.replace(f"## What this is\n\n{SAID}", "## What this is\n\nFor the lead", 1)
        fields = groom.parse_text("Fix the scheduled job sweep: it fails every run", html(old))
        self.assertTrue(short_of(fields))
        made = groom.restructure(fields, "agents", False)
        self.assertEqual(made["fields"]["what"], SAID)
        self.assertEqual(short_of(made["fields"]), [])
        self.assertIn("scripts/agentlib/sweep.py", made["body"], "the item's own words are all there")

    def test_a_title_is_said_in_words(self):
        for filed, said in (("Add 'answer' source to scripts/agentlib/addressed.py (ACME-5551)", "Add 'answer' source to the addressed code"),
                            ("Shift doctor: the scheduled job `sweep` has stopped", "Shift doctor: the scheduled job sweep has stopped"),
                            ("Reviewer rubric sentence in prompts/review.md:70 needs a yes", "Reviewer rubric sentence in the review file needs a yes"),
                            ("5 runs of work.yml failed on the same line", "5 runs of the work file failed on the same line"),
                            ("Count by business.yml's list, and its rules.yml", "Count by the business file's list, and its rules file"),
                            ("The copy of app:DESIGN.md#Colours in its brief is old", "The copy of app's DESIGN file, Colours in its brief is old"),
                            ("Fix dates in tests/test_batched_reads.py and test_records tests", "Fix dates in the batched reads tests and the records tests"),
                            ("Review deskview/static/vector.webp with the design judge", "Review the vector picture with the design judge"),
                            ("The planner refuses to queue drafts (scripts/act.py)", "The planner refuses to queue drafts"),
                            ("Add the guard in the broker (ready patch on control#4092)", "Add the guard in the broker"),
                            ("Set stream_ttft_timeout and the budgets", "Set stream ttft timeout and the budgets"),
                            ("Check cpu_p90 in observe.queries.control_server", "Check cpu p90 in control server"),
                            ("The scan left out 7 file(s) or tool(s) (`nightly`)", "The scan left out 7 files or tools (nightly)"),
                            ("Fix the page of helm/plane/content (CR-40, CR-84) and its menu", "Fix the page of content and its menu"),
                            ("Notices on the phone and the and/or of a rule", "Notices on the phone and the and/or of a rule")):
            with self.subTest(filed=filed):
                if filed != said:
                    self.assertEqual(ticketstyle.plain_title(filed), said)
                    self.assertTrue(ticketstyle.title_problems(filed), filed)
                self.assertEqual(ticketstyle.title_problems(said), [])
        fields = groom.parse_text("Add 'answer' source to scripts/agentlib/addressed.py (ACME-5551)",
                                  "<p>Scan the answer's text under a key of its own, as the ghost's note asked.</p><p>Done when: its test passes.</p>")
        made = groom.restructure(fields, "agents", False)
        self.assertEqual(made["title"], "Add 'answer' source to the addressed code")
        self.assertIn("Its title as filed: Add 'answer' source to scripts/agentlib/addressed.py (ACME-5551)", made["body"])
        self.assertIsNone(groom.restructure(fields, "agents", True), "the owner's own words are not turned into others")

    def test_a_long_title_ends_where_a_clause_does(self):
        for filed, said in (("Set the stream timeout, provider budgets, and confirm 1.107.0 was never deployed", "Set the stream timeout, provider budgets"),
                            ("Review the vector picture with the design judge and include it in the public template if safe", "Review the vector picture with the design judge"),
                            ('Review rule: try "A test was weakened or changed beyond the ticket (test reviewer)" as a candidate',
                             'Review rule: try "A test was weakened or changed beyond the ticket"'),
                            ("Implement prompt assembly in the work code (gated by a person) to pass the planner test",
                             "Implement prompt assembly in the work code (gated by a person)")):
            with self.subTest(filed=filed):
                self.assertEqual(groom.short_title(filed), said)

    def test_a_good_title_is_left_alone(self):
        fields = groom.parse_text("Let the sweep say why it stopped", "<p>It stops with no word to anyone, and the next run begins again.</p>")
        self.assertEqual(groom.restructure(fields, "agents", False)["title"], "Let the sweep say why it stopped")


if __name__ == "__main__":
    unittest.main()
