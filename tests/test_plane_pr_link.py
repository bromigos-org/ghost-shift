"""The work's identity in Plane and the pull request's link to the item
(docs/plane.md, "Starting from the item", P4b 3b): an issue the bot filed for
a Plane item has the subject `plane:<REF>`, from the Plane ledger's line that
counts; the pull request names the item on a line of its own, on a private
repository only. Keyed by the item, not by the forge.

Run: python3 -m unittest discover -s tests -p test_plane_pr_link.py
"""

from __future__ import annotations

import os
import unittest
from unittest import mock

import fake_github as fx
from fake_github import BOT, FakeGitHub

import work
from agentlib import config, planeitem, trackers

from test_plane import PLANE, PLANE_ISSUE, ledger_line


def cfg(extra=PLANE):
    return config.parse(fx.BUSINESS + extra)


class Subject(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo("control")

    def test_from_the_ledger_line_that_counts(self):
        self.gh.state_issue("Plane", PLANE_ISSUE, [ledger_line()])
        self.assertEqual(trackers.trusted_subject(self.gh, cfg(), "app", 501, fx.NOW), "plane:ACME-7")
        self.assertEqual(trackers.trusted_subject(self.gh, cfg(), "app", 502, fx.NOW), "", "no line for that issue")

    def test_a_line_by_someone_else_is_none(self):
        self.gh.state_issue("Plane", PLANE_ISSUE, [ledger_line(user="mallory")])
        self.assertEqual(trackers.trusted_subject(self.gh, cfg(), "app", 501, fx.NOW), "")

    def test_handed_on_by_the_prepare_job(self):
        issue = {"number": 501, "user": {"login": BOT}}
        with mock.patch.dict(os.environ, {"SUBJECT": "plane:ACME-7"}):
            self.assertEqual(work.subject_for(cfg(), {"repo": "app", "issue": 501}, issue), "plane:ACME-7")
        with mock.patch.dict(os.environ, {"SUBJECT": "plane:acme-7; rm"}):
            self.assertEqual(work.subject_for(cfg(), {"repo": "app", "issue": 501}, issue), "", "out of shape: none")
        with mock.patch.dict(os.environ, {"SUBJECT": "plane:ACME-7"}):
            self.assertEqual(work.subject_for(cfg(), {"repo": "app", "issue": 501}, {"number": 501, "user": {"login": "nick"}}), "",
                             "a person's issue is no copy")


class PullRequestLine(unittest.TestCase):
    def test_named_on_a_private_repository_only(self):
        line = work.plane_line(cfg(), "plane:ACME-7", public=False)
        self.assertEqual(line, "\n\nPlane: ACME-7 (https://plane.example/acme/browse/ACME-7/)")
        self.assertEqual(planeitem.ref_of_pr("Fixes it." + line + "\n\nCloses #501"), "ACME-7", "the link back from the pull request")
        self.assertEqual(work.plane_line(cfg(), "plane:ACME-7", public=True), "")
        self.assertEqual(work.plane_line(cfg(), "", public=False), "")
        self.assertEqual(work.plane_line(cfg(""), "plane:ACME-7", public=False), "", "no Plane configured")


if __name__ == "__main__":
    unittest.main()
