"""A read-only step lists the ledger issues once, and publish reads the
ledgers fetched just before it (EXAMPLE-1276).

On 3 Dec 2026, after work runs read their ledgers from the store, their
prepare step still listed the control repository's state issues once for
each ledger it read (about ten `issues` calls a run), and publish read the
whole ledgers from GitHub, since the file the run's first `ledgers` job
fetched is hours of ticks old by then. What these tests hold:

  * `remember(list_once=True)` lists the issues once for every ledger the
    step reads, and finds the same lines as listing them each time
    (`ListOnce`); a title not in the list is listed once more, and a list
    LIST_FRESH old is listed again.
  * Without it, every ledger read lists them, as before.
  * work.py: prepare lists once, no step that writes does; publish and record
    take the file of the run's `ledgers_publish` job and no other, and only
    with the hash that job announced (`Work`).

No network: GitHub is a fake."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import CONTROL, NOW, FakeGitHub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import ledgerread, markers, runtime  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

TITLES = ("Runs", "Reviews", "Choices", "Unstick", "Grants")


def line(body, cid, issue):
    at = markers.iso(NOW - timedelta(hours=cid % 7 + 1))
    return dict(fx.comment(body, user=ACTIONS_BOT, id=cid), created_at=at, updated_at=at,
                issue_url=f"https://api.github.com/repos/acme/{CONTROL}/issues/{issue}")


class ListOnce(unittest.TestCase):
    def setUp(self):
        self.addCleanup(ledgerread.forget)
        self.gh = FakeGitHub()
        for n, title in enumerate(TITLES):
            self.gh.state_issue(title, 10 + n, [line(f"{title} line {k}", 1000 * (n + 1) + k, 10 + n) for k in range(3)])
        self.listings = 0
        real = self.gh.issues

        def issues(owner, name, labels=None, state="open", since=None):
            if name == CONTROL:
                self.listings += 1
            return real(owner, name, labels=labels, state=state, since=since)

        self.gh.issues = issues

    def read_all(self):
        return {title: [c["id"] for c in runtime.ledger_comments(self.gh, fx.cfg(), title, NOW)] for title in TITLES}

    def test_a_read_only_step_lists_the_issues_once_and_reads_the_same_lines(self):
        ledgerread.remember("", 0)
        each = self.read_all()
        listed_each = self.listings
        ledgerread.forget()
        self.listings = 0
        ledgerread.remember("", 0, list_once=True)
        once = self.read_all()
        self.assertEqual(once, each)
        self.assertEqual(listed_each, len(TITLES), "one listing a ledger, as before")
        self.assertEqual(self.listings, 1, "one listing for the step")
        self.assertEqual(once["Reviews"], [2000, 2001, 2002])

    def test_a_title_not_in_the_list_is_listed_once_more(self):
        ledgerread.remember("", 0, list_once=True)
        self.read_all()
        for _ in range(3):
            self.assertEqual(runtime.ledger_comments(self.gh, fx.cfg(), "Lead", NOW), [])
        self.assertEqual(self.listings, 2, "the Lead ledger has no issue this month: listed once for it, then not again")

    def test_an_old_list_is_listed_again(self):
        ledgerread.remember("", 0, list_once=True)
        with mock.patch.object(ledgerread, "LIST_FRESH", timedelta(0)):
            self.read_all()
        self.assertEqual(self.listings, len(TITLES))

    def test_without_remember_every_read_lists(self):
        self.read_all()
        self.assertEqual(self.listings, len(TITLES))


class Work(unittest.TestCase):
    def tearDown(self):
        ledgerread.forget()

    def remembered(self, command):
        import work
        asked = []
        with mock.patch.object(ledgerread, "remember", side_effect=lambda *a, **k: asked.append((a, k)) or "not_fetched"), \
                mock.patch.dict(work.COMMANDS, {command: lambda: 0}):
            self.assertEqual(work.main([command]), 0)
        (_args, kwargs), = asked
        return kwargs

    def test_prepare_lists_once_and_no_step_that_writes_does(self):
        self.assertEqual(self.remembered("prepare"), {"job": "ledgers", "list_once": True})
        for command in ("verify", "review", "finish", "kept"):
            self.assertFalse(self.remembered(command)["list_once"], command)

    def test_publish_and_record_take_the_ledgers_publish_jobs_file(self):
        for command in ("finish", "kept"):
            self.assertEqual(self.remembered(command)["job"], "ledgers_publish", command)
        for command in ("prepare", "verify", "review"):
            self.assertEqual(self.remembered(command)["job"], "ledgers", command)

    def test_a_file_from_the_first_ledgers_job_is_not_publishs(self):
        said = []
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "ledgers.json")
            for job, code in (("ledgers", "bad_file"), ("ledgers_publish", "fetched")):
                with open(path, "w", encoding="ascii") as handle:
                    json.dump({"schema": 2, "run": 4242, "job": job, "ledgers": {"runs": {"schema": 1}}}, handle)
                self.assertEqual(ledgerread.remember(path, 4242, job="ledgers_publish", say=said.append), code, job)
                ledgerread.forget()


    def test_publishs_file_is_read_only_with_the_hash_its_job_announced(self):
        import hashlib
        said = []
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "ledgers.json")
            with open(path, "w", encoding="ascii") as handle:
                json.dump({"schema": 2, "run": 4242, "job": "ledgers_publish", "ledgers": {"runs": {"schema": 1}}}, handle)
            with open(path, "rb") as handle:
                good = hashlib.sha256(handle.read()).hexdigest()
            for sha256, code in ((good, "fetched"), ("0" * 64, "bad_file"), ("", "bad_file")):
                self.assertEqual(ledgerread.remember(path, 4242, job="ledgers_publish", say=said.append, sha256=sha256), code, sha256)
                ledgerread.forget()
        self.assertEqual(len([w for w in said if "hash" in w]), 2)

    def test_publish_hands_on_the_announced_hash_and_no_other_step_asks_for_one(self):
        with mock.patch.dict(os.environ, {"LEDGERS_SHA256": "ab" * 32}):
            for command in ("finish", "kept"):
                self.assertEqual(self.remembered(command)["sha256"], "ab" * 32, command)
            for command in ("prepare", "verify", "review"):
                self.assertNotIn("sha256", self.remembered(command), command)


if __name__ == "__main__":
    unittest.main()
