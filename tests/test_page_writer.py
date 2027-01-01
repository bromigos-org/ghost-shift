"""A page says who really wrote it: the run's own model family, never the
ticket's words (agentlib/pagewriter.py). Six articles written by Claude or GPT
said `written_by: lab` in December 2026. No network."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
import work
from agentlib import pagewriter
from test_act_and_work import NEW, REAL_PATH, sh

PAGE = "---\ntitle: Install it\nwritten_by: {by}\n---\nHow to.\n"
FILE = "content/guides/install.md"


class Words(unittest.TestCase):
    def test_only_the_page_s_own_frontmatter_counts(self):
        self.assertEqual(pagewriter.said(PAGE.format(by="lab")), "lab")
        self.assertEqual(pagewriter.said(PAGE.format(by='"lab"  # ours').replace("\n", "\r\n")), "lab")
        self.assertEqual(pagewriter.said("# Format\n\n```\n" + PAGE.format(by="lab") + "```\n"), "", "an example in a page about the format")
        self.assertEqual((pagewriter.said("---\ntitle: x\n---\nwritten_by: lab\n"), pagewriter.said(None)), ("", ""))

    def test_the_writer_is_told_the_true_value(self):
        ticket = "Done when it is in the format with `written_by: lab`."
        self.assertIn("`written_by: lab`", pagewriter.words(ticket, ["lab"]))
        for families in (["claude"], ["gpt"], ["lab", "claude"]):
            self.assertIn("`written_by: ai`, whatever the ticket says", pagewriter.words(ticket, families))
        self.assertEqual(pagewriter.words("Fix the parser.", ["claude"]), "")

    def test_a_false_lab_is_refused(self):
        lab, ai = PAGE.format(by="lab"), PAGE.format(by="ai")
        self.assertIn(f"{FILE} says `written_by: lab`", pagewriter.refusal([(FILE, None, lab)], ["claude"]))
        self.assertIn("written_by: ai", pagewriter.refusal([(FILE, ai, lab)], ["lab", "gpt"]))
        for pages, families in (([(FILE, None, lab)], ["lab"]), ([(FILE, None, ai)], ["claude"]), ([(FILE, lab, lab + "Fixed.\n")], ["claude"]),
                                ([("content/guides/new.md", None, lab), (FILE, lab, None)], ["claude"]), ([(FILE, lab, ai)], ["gpt"])):
            self.assertEqual(pagewriter.refusal(pages, families), "", (pages, families))


class Commits(unittest.TestCase):
    """Read from the commits of a real repository, as verify does once the checks passed."""

    def test_the_run_s_family_decides(self):
        with tempfile.TemporaryDirectory() as dest:
            sh(dest, "init", "-q", "-b", "main")
            sh(dest, "commit", "-q", "--allow-empty", "-m", "Start")
            fork = sh(dest, "rev-parse", "HEAD")
            os.makedirs(os.path.join(dest, "content/guides"))
            with open(os.path.join(dest, FILE), "w", encoding="utf-8") as handle:
                handle.write(PAGE.format(by="lab"))
            sh(dest, "add", "-A")
            sh(dest, "commit", "-q", "-m", "Write the guide")
            check = {"bare": os.path.join(dest, ".git"), "fork": fork, "head": sh(dest, "rev-parse", "HEAD"), "diff_paths": [FILE, "app/page.tsx"]}
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": dest, "PATH": REAL_PATH}):
                self.assertIn(FILE, work.page_refusal(fx.cfg(), dict(NEW, family="claude"), check))
                self.assertEqual(work.page_refusal(fx.cfg(), dict(NEW, family="lab"), check), "")
                with mock.patch.object(work.reviewing, "wrote_for", return_value=["lab", "gpt"]):
                    self.assertIn(FILE, work.page_refusal(fx.cfg(), dict(NEW, family="lab"), check), "an earlier run of another family")


if __name__ == "__main__":
    unittest.main()
