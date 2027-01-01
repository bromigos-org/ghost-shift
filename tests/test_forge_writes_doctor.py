"""The shift doctor's `forge_writes` check: the account broker's /healthz says a
moved repository's ticket writes are off (broker/forgewrites.py `DoneKeys`,
its state file unreadable at start), and the doctor says so at once as a
block; nothing when it is on or unknown."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import http.client  # noqa: E402
import io  # noqa: E402
from unittest import mock  # noqa: E402

import doctor as steps  # noqa: E402
from agentlib import doctor  # noqa: E402
from fake_github import NOW  # noqa: E402


class ForgeWrites(unittest.TestCase):
    def test_off_is_a_block_at_once(self):
        found = doctor.check_forge_writes({"forge_writes": {"off": True, "until": "2026-12-23T09:00:00Z", "why": "the state file could not be read at start"}})
        self.assertEqual([(f.check, f.severity) for f in found], [("forge_writes", "block")])
        self.assertIn("2026-12-23T09:00:00Z", found[0].summary)
        self.assertIn("restart the broker", " ".join(found[0].evidence))

    def test_nothing_when_on_or_unknown(self):
        for github in ({}, {"forge_writes": None}, {"forge_writes": {"off": False}}, {"forge_writes": "off"}):
            self.assertEqual(doctor.check_forge_writes(github), [], github)

    def test_it_runs_with_the_control_repositorys_checks(self):
        self.assertIn("forge_writes", doctor.CONTROL_REPO_CHECKS)
        self.assertIn("forge_writes", [name for name, _ in doctor.CHECKS])


class ForgeRefused(unittest.TestCase):
    def test_any_refusal_is_said(self):
        found = doctor.check_forge_refused({"forge_refused": {"not_engines": 2, "log_out_of_scope": 1, "bad": "x"}})
        self.assertEqual([(f.check, f.severity) for f in found], [("forge_refused", "slow")])
        self.assertIn("log_out_of_scope 1, not_engines 2", found[0].summary)
        self.assertEqual(doctor.check_forge_refused({"forge_refused": {}}), [])
        self.assertIn("forge_refused", doctor.CONTROL_REPO_CHECKS)


class HealthPage(unittest.TestCase):
    """The broker's health page unread is no answer: neither check passes on it."""

    def read(self, answer, moved=False, url="http://broker:8080"):
        one = steps.Collector(object(), "acme", [{"name": "app", "default_branch": "main"}], NOW, control_repo="control")
        opener = mock.Mock()
        opener.open.side_effect = answer if isinstance(answer, BaseException) else None
        opener.open.return_value = io.BytesIO(answer) if isinstance(answer, bytes) else None
        with mock.patch.dict(os.environ, {"AGENT_BROKER_URL": url}), mock.patch.object(steps.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(one, "on_forge", return_value=moved):
            said = one.forge_writes()
        ran = doctor.checks_that_ran({"unread_checks": sorted(getattr(one, "unread_checks", set()))}, None, [])
        return said, {"forge_writes", "forge_refused"} & ran, one.problems

    def test_an_unanswered_page_passes_neither_check(self):
        for answer in (OSError("refused"), TimeoutError(), http.client.IncompleteRead(b"{"), b"<html>", b"[]"):
            said, passed, problems = self.read(answer, moved=True)
            self.assertEqual((said, passed), (None, set()), answer)
            self.assertIn("health page did not answer", problems[0])
        self.assertEqual(self.read(b"{}", url="broker:8080")[1], set(), "an address that can't be asked")

    def test_with_nothing_moved_the_report_says_nothing_new(self):
        self.assertEqual(self.read(OSError("refused"))[1:], (set(), []))

    def test_an_answer_or_no_broker_passes_both(self):
        both = {"forge_writes", "forge_refused"}
        self.assertEqual(self.read(b'{"forge_refused": {}}', moved=True), (None, both, []))
        self.assertEqual(self.read(OSError("never asked"), moved=True, url=""), (None, both, []))
        self.assertEqual(self.read(b'{"forge_writes": {"off": true}}', moved=True), ({"off": True}, both, []))


if __name__ == "__main__":
    unittest.main()
