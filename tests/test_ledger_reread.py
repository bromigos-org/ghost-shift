"""A ledger read once a step, then only what changed.

On 3 Dec 2026 the work runs' prepare and publish steps spent about 1,230 of
the workflow token's 5,000 calls an hour reading whole ledger issues again (two months of the Reviews and Runs ledgers, a page
per hundred lines) for each question they asked. What these tests hold:

  * A process that `remember`s reads each ledger issue whole once; every later
    read is one call for what was written or edited since, or none when the
    issue list says nothing was (`Reread`).
  * It finds every line the whole read found: an old line (a parked line of
    an earlier attempt) and the line written a moment ago alike; `since`
    windows give what GitHub's own `since` gives; an edited line in its new
    text (`Reread`).
  * Every line is still held to its author and its run check (`Checks`).
  * Store-first: with its run's `ledgers` file the Runs ledger comes from the
    store and costs no whole read; without it (the store down) the same
    lines come from GitHub (`StoreFirst`).
  * Outside a process that remembers, every read is GitHub's whole read, as
    before; work.py remembers for its step and forgets when it ends (`Scope`).

No network: GitHub is a fake."""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx
from fake_github import CONTROL, NOW, FakeGitHub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import ledgerread, ledgerstore, markers, runtime, starts  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

RUNS_ISSUE, REVIEWS_ISSUE = 3, 4


def stamped(comment, cid, at, issue=RUNS_ISSUE):
    return dict(comment, id=cid, created_at=markers.iso(at), updated_at=markers.iso(at),
                issue_url=f"https://api.github.com/repos/acme/{CONTROL}/issues/{issue}")


class Counting:
    """The fake GitHub, its comment reads counted as GitHub bills them: a
    call per page of a hundred."""

    def __init__(self, gh):
        self.gh, self.pages, self.reads = gh, 0, []
        real = gh.comments

        def comments(owner, name, number, since=None):
            found = real(owner, name, number, since=since)
            self.reads.append((number, since))
            self.pages += max(1, math.ceil(len(found) / 100))
            return found

        gh.comments = comments


class Base(unittest.TestCase):
    def setUp(self):
        self.addCleanup(ledgerread.forget)
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.cfg = fx.cfg()
        old = NOW - timedelta(days=5)
        # Two and a half pages of the Runs ledger: an old parked line of an
        # earlier attempt among them, and a start line.
        self.lines = [stamped(fx.started("app", 100 + n), 10_000 + n, old + timedelta(minutes=n)) for n in range(248)]
        parked = markers.parked_marker("app", 7, fx.EPOCH, 1, 2_000_001, 1, 5, "a" * 64, "b" * 40, fx.TIP, "c" * 64, [2_000_001])
        self.parked = stamped(fx.comment(parked + "\nparked", user=ACTIONS_BOT), 10_500, old)
        self.start = stamped(fx.started("app", 7), 10_600, NOW - timedelta(hours=1))
        self.gh.run_ledger(*self.lines, self.parked, self.start)
        self.count = Counting(self.gh)

    def read(self, **kwargs):
        return runtime.ledger_comments(self.gh, self.cfg, "Runs", NOW, **kwargs)


class Reread(Base):
    def test_without_remember_every_read_is_the_whole_ledger(self):
        first = self.read()
        second = self.read()
        self.assertEqual([c["id"] for c in first], [c["id"] for c in second])
        self.assertEqual(self.count.pages, 6, "three pages, twice")
        self.assertEqual([since for _n, since in self.count.reads], [None, None])

    def test_a_remembered_ledger_is_read_whole_once_then_only_what_changed(self):
        ledgerread.remember("", 0)
        whole = self.read()
        for _ in range(4):
            again = self.read()
            self.assertEqual([c["id"] for c in again], [c["id"] for c in whole], "the same lines, the old parked one among them")
        self.assertEqual(self.count.reads[0], (RUNS_ISSUE, None))
        self.assertTrue(all(since is not None for _n, since in self.count.reads[1:]), "later reads ask only for what changed")
        self.assertEqual(self.count.pages, 3 + 4, "three pages once, then a call a read (it was 15 pages)")
        self.assertEqual(len(markers.parked_entries(again, ACTIONS_BOT)), 1, "the earlier attempt's parked line is still read")

    def test_a_line_written_since_the_first_read_is_found(self):
        ledgerread.remember("", 0)
        self.read()
        just = datetime.now(timezone.utc).replace(microsecond=0)
        new = stamped(fx.started("app", 8), 20_000, just)
        self.gh.comment_map[(CONTROL, RUNS_ISSUE)].append(new)
        found = [c["id"] for c in self.read()]
        self.assertEqual(found[-1], 20_000)
        self.assertEqual(len(found), len(self.lines) + 3)

    def test_an_edited_line_is_read_in_its_new_text(self):
        ledgerread.remember("", 0)
        self.read()
        edited = dict(self.start, body=self.start["body"] + " (edited)", updated_at=markers.iso(datetime.now(timezone.utc)))
        comments = self.gh.comment_map[(CONTROL, RUNS_ISSUE)]
        comments[comments.index(self.start)] = edited
        (mine,) = [c for c in self.read() if c["id"] == self.start["id"]]
        self.assertTrue(mine["body"].endswith("(edited)"))

    def test_a_since_window_gives_what_githubs_own_since_gives(self):
        since = NOW - timedelta(days=1)
        direct = [c["id"] for c in self.read(since=since)]
        ledgerread.remember("", 0)
        self.read()
        self.assertEqual([c["id"] for c in self.read(since=since)], direct)
        self.assertEqual(direct, [self.start["id"]])

    def test_a_window_read_first_and_the_whole_ledger_later_reads_it_whole(self):
        ledgerread.remember("", 0)
        self.read(since=NOW - timedelta(days=1))
        whole = self.read()
        self.assertIn(self.parked["id"], [c["id"] for c in whole], "nothing older than the first window is missed")
        self.assertEqual(len(whole), len(self.lines) + 2)
        self.assertEqual([since for _n, since in self.count.reads][1], None)

    def test_an_issue_nothing_was_written_on_since_costs_no_call(self):
        ledgerread.remember("", 0)
        long_ago = markers.iso(NOW - timedelta(days=2))
        for issue in self.gh.control_issues:
            issue["updated_at"] = long_ago
        self.read()
        calls = len(self.count.reads)
        self.read()
        self.read()
        self.assertEqual(len(self.count.reads), calls)

    def test_comments_without_ids_are_not_remembered(self):
        ledgerread.remember("", 0)
        self.gh.comment_map[(CONTROL, RUNS_ISSUE)] = [{"body": "x", "user": {"login": ACTIONS_BOT}, "created_at": fx.ago(hours=1)}]
        self.read()
        self.read()
        self.assertEqual([since for _n, since in self.count.reads], [None, None])

    def test_a_copy_is_handed_out(self):
        ledgerread.remember("", 0)
        self.read()
        self.read()[0]["body"] = "changed by a reader"
        self.assertNotEqual(self.read()[0]["body"], "changed by a reader")


class OnceAJob(Base):
    """2026-12-23: Act took the tick's ledgers file, its copy of the Plane ledger was 41 minutes old, and each of six
    filings read that ledger whole from GitHub, a minute each: cut off at the job's 25 minutes."""

    def setUp(self):
        super().setUp()
        self.said = []
        lines = [dict(e, seq=n + 1) for n, e in enumerate(ledgerstore.mirror_lines([self.start], {RUNS_ISSUE: f"Runs {ledgerstore.months_back(NOW, 1)[0]}"}))]
        months = ledgerstore.months_back(NOW, 2)
        part = {"schema": 1, "ledger": "runs", "months": months, "fetched_at": markers.iso(NOW), "lines": lines,
                "complete": {"at": markers.iso(NOW - timedelta(hours=25)), "watermark": self.start["id"], "months": months}}
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "ledgers.json")
            with open(path, "w", encoding="ascii") as handle:
                json.dump({"schema": 2, "run": 4242, "job": "tick", "ledgers": {"runs": part}}, handle)
            self.assertEqual(ledgerread.use_file(path, 4242, job="tick", say=self.said.append), "fetched")

    def test_a_job_with_many_filings_and_an_old_copy_reads_the_ledger_from_github_once(self):
        self.assertIsNone(ledgerread._MEMO, "the strict reads stay GitHub's of now")
        first = [c["id"] for c in self.read()]
        for n in range(6):
            # Each filing writes a line of its own, and the next one must see it, whatever the issue list says yet.
            for issue in self.gh.control_issues:
                issue["updated_at"] = markers.iso(NOW - timedelta(days=2))
            self.gh.comment_map[(CONTROL, RUNS_ISSUE)].append(stamped(fx.started("app", 20 + n), 30_000 + n, datetime.now(timezone.utc)))
            self.assertEqual([c["id"] for c in self.read()], first + [30_000 + k for k in range(n + 1)])
        whole = [since for number, since in self.count.reads if number == RUNS_ISSUE and since is None]
        self.assertEqual((len(whole), len([1 for number, _s in self.count.reads if number == RUNS_ISSUE])), (1, 7))

    def test_a_line_edited_meanwhile_is_seen_edited(self):
        self.read()
        edited = dict(self.start, body=self.start["body"] + " (edited)", updated_at=markers.iso(datetime.now(timezone.utc)))
        comments = self.gh.comment_map[(CONTROL, RUNS_ISSUE)]
        comments[comments.index(self.start)] = edited
        (mine,) = [c for c in self.read() if c["id"] == self.start["id"]]
        self.assertEqual(mine["updated_at"], edited["updated_at"])

    def test_what_a_person_allowed_is_read_whole_each_time(self):
        self.assertEqual(ledgerread.READ_EACH_TIME, ("grants", "unstick", "security_accepted", "admin_proposals"))
        with mock.patch.object(ledgerread, "READ_EACH_TIME", ("runs",)):
            self.read()
            self.read()
        self.assertEqual([since for number, since in self.count.reads if number == RUNS_ISSUE], [None, None])

    def test_the_next_file_or_the_steps_end_forgets_it(self):
        self.read()
        self.assertTrue(ledgerread._WHOLE)
        ledgerread.use_file("", 4242)
        self.assertIsNone(ledgerread._WHOLE)


class Checks(Base):
    def test_lines_still_need_their_author_and_their_run(self):
        ledgerread.remember("", 0)
        forged = stamped(fx.started("app", 7, user="someone"), 10_700, NOW - timedelta(minutes=30))
        odd_run = stamped(fx.started("app", 7, run=987654), 10_701, NOW - timedelta(minutes=20))
        self.gh.comment_map[(CONTROL, RUNS_ISSUE)] += [forged, odd_run]
        self.read()
        comments = self.read()
        found = {e["run"]: e for e in markers.run_entries(comments, ACTIONS_BOT) if e["issue"] == 7 and e["kind"] == "start"}
        self.assertNotIn(10_700, [c["id"] for c in comments if (c.get("user") or {}).get("login") == ACTIONS_BOT])
        branch = "main"
        self.assertTrue(starts.run_checks_out(fx.RUN_INFOS.get(fx.TICK_RUN), ("tick.yml",), branch))
        self.assertFalse(starts.run_checks_out(fx.RUN_INFOS.get(987654), ("tick.yml",), branch), "a run that is not ours never counts")
        self.assertIn(987654, found, "the reader sees the line; its run check refuses it")


class StoreFirst(Base):
    def file(self, directory):
        held = self.lines + [self.parked, self.start]
        lines = [dict(entry, seq=n + 1) for n, entry in enumerate(ledgerstore.mirror_lines(held, {RUNS_ISSUE: f"Runs {fx.MONTH}"}))]
        part = {"schema": 1, "ledger": "runs", "months": ledgerstore.months_back(NOW, 2), "fetched_at": markers.iso(NOW), "lines": lines,
                "complete": {"at": markers.iso(NOW - timedelta(minutes=3)), "watermark": self.start["id"], "months": ledgerstore.months_back(NOW, 2)}}
        path = os.path.join(directory, "ledgers.json")
        with open(path, "w", encoding="ascii") as handle:
            json.dump({"schema": 2, "run": 4242, "job": "ledgers", "ledgers": {"runs": part}}, handle)
        return path

    def test_the_store_answers_and_no_whole_read_is_made(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(runtime, "now", return_value=NOW):
            self.assertEqual(ledgerread.remember(self.file(directory), 4242, say=lambda _w: None), "fetched")
            found = self.read()
            again = self.read()
        self.assertEqual(sorted(c["id"] for c in found), sorted([c["id"] for c in self.lines] + [self.parked["id"], self.start["id"]]))
        self.assertEqual([c["id"] for c in again], [c["id"] for c in found])
        self.assertTrue(all(since is not None for _n, since in self.count.reads), "only GitHub's tail")

    def test_the_store_down_finds_the_same_lines_on_github(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(runtime, "now", return_value=NOW):
            ledgerread.remember(self.file(directory), 4242, say=lambda _w: None)
            stored = sorted(c["id"] for c in self.read())
        ledgerread.forget()
        ledgerread.remember("/nonexistent/ledgers.json", 4242, say=lambda _w: None)
        self.assertEqual(sorted(c["id"] for c in self.read()), stored)
        self.assertEqual(len(stored), len(self.lines) + 2)

    def test_a_ledger_the_file_lacks_is_github_remembered(self):
        self.gh.state_issue("Reviews", REVIEWS_ISSUE, [stamped(fx.ledger("app", 7, fx.TIP, "approve", "low"), 30_000, NOW - timedelta(hours=2), REVIEWS_ISSUE)])
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(runtime, "now", return_value=NOW):
            ledgerread.remember(self.file(directory), 4242, say=lambda _w: None)
            for _ in range(3):
                found = runtime.ledger_comments(self.gh, self.cfg, "Reviews", NOW)
        self.assertEqual([c["id"] for c in found], [30_000])
        reviews = [since for number, since in self.count.reads if number == REVIEWS_ISSUE]
        self.assertEqual(reviews[0], None)
        self.assertTrue(all(since is not None for since in reviews[1:]))


class Scope(unittest.TestCase):
    def tearDown(self):
        ledgerread.forget()

    def test_forget_ends_it(self):
        ledgerread.remember("", 0)
        self.assertEqual(runtime.STORE_LEDGERS, {})
        ledgerread.forget()
        self.assertIsNone(runtime.STORE_LEDGERS)
        self.assertIsNone(ledgerread._MEMO)

    def test_work_remembers_for_its_step_and_forgets_after(self):
        import work
        seen = []
        with mock.patch.dict(work.COMMANDS, {"prepare": lambda: seen.append((ledgerread._MEMO, runtime.STORE_LEDGERS)) or 0}):
            self.assertEqual(work.main(["prepare"]), 0)
        self.assertEqual(seen, [({}, {})])
        self.assertIsNone(ledgerread._MEMO)
        self.assertIsNone(runtime.STORE_LEDGERS)


if __name__ == "__main__":
    unittest.main()
