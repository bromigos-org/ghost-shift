"""The Runs ledger read from the session store (docs/sessions.md, "The ledgers
in the store").

What these tests hold:

  * Current: Plan takes the store's lines up to its last complete copy's
    watermark and only the mirror's tail after it from GitHub, merged one
    line per comment id, and counts starts from both as from the mirror
    (`Current`).
  * The run check still holds for every line from the store (`RunCheck`).
  * Plan reads the whole ledger from GitHub, with a warning, when the store's
    lines are not usable: no complete copy, one older than four ticks, a file
    not of these months or out of shape, its own watermark missing; and
    quietly when there was no file (`Fallback`).
  * Plan cost says where the ledger came from and the calls that saved, on
    its line and in its summary (`Cost`).
  * The tick's fetch step leaves the store's lines and its last complete copy
    in one file, and never fails the tick (`Fetch`).
  * A line the store refuses is read alone from GitHub by its id, and the
    copy is used for the rest; a reader never takes the copy as holding it:
    one not read so, or a list the fetch step could not read, is the whole
    ledger from GitHub (`Refused`).

No network: GitHub and the broker are fakes."""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
import fetch_before_plan  # noqa: E402
import yaml
from fake_github import CONTROL, NOW, FakeGitHub

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import ledgers_fetch  # noqa: E402
from agentlib import ledgerdirect, ledgerread, ledgerstore, markers, plancost, planner  # noqa: E402

MONTHS = ledgerstore.months_back(NOW, 2)
RUNS_ISSUE = 3


def line(comment, cid, at):
    """A Runs comment with its own id and time, on the Runs issue."""
    return dict(comment, id=cid, created_at=markers.iso(at), issue_url=f"https://api.github.com/repos/acme/control/issues/{RUNS_ISSUE}")


def document(comments, watermark, copied=None, months=None):
    """The fetch step's file: the store's lines of these comments, and its last complete copy."""
    lines = [dict(entry, seq=n + 1) for n, entry in enumerate(ledgerstore.mirror_lines(comments, {RUNS_ISSUE: f"Runs {MONTHS[0]}"}))]
    copied = copied or NOW - timedelta(minutes=5)
    return {"schema": 1, "ledger": "runs", "months": months or MONTHS, "fetched_at": markers.iso(NOW), "lines": lines,
            "complete": {"at": markers.iso(copied), "watermark": watermark, "months": MONTHS}}


class Base(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7)
        self.older = [line(fx.started("app", 7), 9001, NOW - timedelta(hours=3)), line(fx.started("app", 7), 9002, NOW - timedelta(hours=2))]
        self.newer = line(fx.started("app", 7), 9003, NOW - timedelta(minutes=2))
        self.gh.run_ledger(*self.older, self.newer)
        self.reads = []
        real = self.gh.comments

        def comments(owner, name, number, since=None):
            self.reads.append((number, since))
            return real(owner, name, number, since=since)

        self.gh.comments = comments

    def plan(self, store, clock=None):
        return planner.build_plan(fx.cfg(), self.gh, NOW, 2, (), ledgers_store=None if store is None else {"runs": store}, clock=clock)

    def work(self, p):
        (work,) = [a for a in p["actions"] if a["type"] == "work"]
        return work


class Current(Base):
    def test_the_stores_lines_and_only_the_newer_from_github(self):
        # The store's copy was made before the newest line was written: it holds two.
        p = self.plan(document(self.older, 9002))
        self.assertEqual(self.work(p)["attempt"], 4, "three starts: two from the store, one from GitHub's tail")
        runs = [r for r in self.reads if r[0] == RUNS_ISSUE]
        self.assertEqual(len(runs), 1, "one read of the Runs issue: its tail")
        self.assertIsNotNone(runs[0][1], "the tail is read since the watermark line, not whole")
        self.assertLessEqual(runs[0][1], markers.iso(NOW - timedelta(hours=2)))
        self.assertFalse([w for w in p["warnings"] if "Runs ledger" in w])

    def test_the_same_plan_as_from_github(self):
        from_store = self.plan(document(self.older + [self.newer], 9003))
        from_github = self.plan(None)
        self.assertEqual(from_store["actions"], from_github["actions"])

    def test_one_line_per_comment_id(self):
        # GitHub's tail also gives back an older comment edited since: the store's copy stands, once.
        edited = dict(self.older[1], updated_at=markers.iso(NOW))
        self.gh.comment_map[(CONTROL, RUNS_ISSUE)] = [self.older[0], edited, self.newer]
        found, info = ledgerread.read(document(self.older, 9002), [{"number": RUNS_ISSUE}],
                                    lambda number, since: self.gh.comments("acme", CONTROL, number, since=since), NOW, 10)
        self.assertEqual([c["id"] for c in found], [9001, 9002, 9003])
        self.assertEqual((info["source"], info["lines"], info["tail"]), ("store", 2, 1))


class RunCheck(Base):
    def test_a_store_line_naming_a_run_that_is_not_ours_counts_for_nothing(self):
        forged = line(fx.started("app", 7, run=777), 9004, NOW - timedelta(minutes=90))
        self.gh.run_ledger(*self.older, forged)
        p = self.plan(document(self.older + [forged], 9004))
        self.assertEqual(self.work(p)["attempt"], 3, "the line names a run that is not one of ours: as from the mirror, it is no start")


class Fallback(Base):
    def assert_github(self, store, said, code=""):
        clock = plancost.Clock(self.gh)
        p = self.plan(store, clock=clock)
        # Each fallback is its own code: in the warning and on the Plan cost line.
        self.assertEqual(clock.ledger_reads["runs"].get("why_code"), code or "not_fetched")
        line_text = plancost.ledger_line(plancost.with_runs(clock.snapshot("ok", None, 5, NOW), clock.ledger_reads["runs"]))
        self.assertIn(f"runs_from=github", line_text)
        self.assertIn(f"runs_why={code or 'not_fetched'}", line_text)
        self.assertEqual(self.work(p)["attempt"], 4, "every start, read from GitHub")
        self.assertIn(None, [since for number, since in self.reads if number == RUNS_ISSUE], "the Runs issue read whole")
        warned = [w for w in p["warnings"] if "Runs ledger was read from GitHub" in w]
        if said:
            self.assertTrue(any(said in w and f"({code})" in w for w in warned), warned)
        else:
            self.assertEqual(warned, [])

    def test_no_file_reads_github_quietly(self):
        self.assert_github(None, "")

    def test_no_complete_copy(self):
        self.assert_github(dict(document(self.older, 9002), complete=None), "no complete copy", "no_copy")

    def test_a_copy_older_than_four_ticks_is_read_with_a_longer_tail(self):
        """2026-12-19: read whole from GitHub, the ledgers cost Plan 278 s and 502 calls, every tick ran out of time, and
        the copy, made after a tick, never caught up. Past four ticks it is behind, never wrong: read, with its tail."""
        p = self.plan(document(self.older, 9002, copied=NOW - timedelta(minutes=86)))
        self.assertNotIn(None, [since for number, since in self.reads if number == RUNS_ISSUE], "the Runs issue read since the watermark, never whole")
        self.assertTrue([w for w in p["warnings"] if "copy of the Runs ledger is 86 minutes old: read with a longer tail" in w], p["warnings"])

    def test_a_ledger_whose_readers_decide_on_edits_keeps_the_four_tick_copy(self):
        """The review of control#4507: the copy keeps no `updated_at`, so a person's edit of a grant line (which ends it)
        would be missed. Grants and its like fall back to GitHub past four ticks, as before, while they are GitHub's alone (once they
        left it an edit is taken back in the store: test_ledger_sources.py, `an_old_copy_of_a_ledger_that_left_github`)."""
        from agentlib import ledgerread
        # Readers that reject an edited line (grants.trusted, unstick.lines, choices, keeper, triage, the lead's and the
        # trackers' provenance, ghost tickets, messages, experiments): never on the day-old copy.
        edit_sensitive = {"grants", "choices", "keeper", "triage", "lead", "unstick", "plane", "linear", "tracker", "ghost_tickets",
                          "messages", "experiments", "split", "lanes", "acts", "admin_proposals"}
        self.assertFalse(edit_sensitive & set(ledgerread.LONG_COPY_LEDGERS), "an edit-sensitive ledger on the day-old copy")
        self.assertEqual(set(ledgerread.LONG_COPY_LEDGERS), {"runs", "reviews", "accounts", "plan_cost", "waits"},
                         "a new ledger on the day-old copy needs its readers checked for edits first")
        for name in sorted(set(ledgerstore.REGISTRY) - set(ledgerread.LONG_COPY_LEDGERS)):
            store = dict(document(self.older, 9002, copied=NOW - timedelta(minutes=86)), ledger=name)
            found, info = ledgerread.read(store, [{"number": RUNS_ISSUE}], lambda n, s: [], NOW, 10, ledger=name)
            self.assertEqual((found, info["why_code"]), (None, "stale_copy"), name)
            self.assertIn("decide on whether a line was edited", info["why"])
        for name in ledgerread.LONG_COPY_LEDGERS:
            store = dict(document(self.older, 9002, copied=NOW - timedelta(minutes=86)), ledger=name)
            self.assertEqual(ledgerread.read(store, [{"number": RUNS_ISSUE}], lambda n, s: [], NOW, 10, ledger=name)[1]["source"], "store", name)

    def test_stale_names_what_read_would_page_whole(self):
        """2026-12-21: a work run's prepare asks this first and waits rather than page a ledger whole."""
        def part(name, minutes):
            return dict(document(self.older, 9002, copied=NOW - timedelta(minutes=minutes)), ledger=name)

        fresh = {"plane": part("plane", 30), "runs": part("runs", 86), "grants": part("grants", 39)}
        self.assertEqual(ledgerread.stale(fresh, NOW, 10), [], "four ticks for most, a day for the append-only ones")
        old = dict(fresh, plane=part("plane", 41), reviews=part("reviews", 25 * 60), lead={"ledger": "lead", "lines": []})
        self.assertEqual(ledgerread.stale(old, NOW, 10), ["lead", "plane", "reviews"], "past its limit, or no complete copy")
        for name, store in old.items():
            if isinstance(store.get("complete"), dict):
                found, _info = ledgerread.read(store, [{"number": RUNS_ISSUE}], lambda n, s: [], NOW, 10, ledger=name)
                self.assertEqual(found is None, name in ("plane", "reviews"), f"the same rule as read: {name}")
        self.assertEqual(ledgerread.stale(None, NOW, 10), [])

    def test_a_quiet_whole_read_in_a_work_step_is_named(self):
        """2026-12-21: a publish paged a ledger whole with no word of which (Astra on #4822: the notice
        must be reachable where the work steps read, `comments` with the step's memo)."""
        from agentlib import runtime
        said = []
        self.addCleanup(setattr, runtime, "STORE_LEDGERS", runtime.STORE_LEDGERS)
        self.addCleanup(setattr, ledgerread, "_MEMO", ledgerread._MEMO)
        runtime.STORE_LEDGERS, ledgerread._MEMO = {}, {}
        with mock.patch.object(ledgerread, "_direct", return_value=[]):
            ledgerread.comments(self.gh, fx.cfg(), "Keeper", NOW, runtime.STORE_LEDGERS, warn=said.append)
        self.assertEqual(said, ["::notice::the Keeper ledger is read whole from GitHub here (not_fetched)"])

    def test_a_copy_more_than_a_day_old(self):
        self.assert_github(document(self.older, 9002, copied=NOW - timedelta(hours=25)), "more than 24 hours", "stale_copy")

    def test_a_copy_of_four_ticks_is_still_current(self):
        # Three ticks old: what a 20-minute wall of the workflow token leaves.
        p = self.plan(document(self.older, 9002, copied=NOW - timedelta(minutes=39)))
        self.assertFalse([w for w in p["warnings"] if "Runs ledger" in w])

    def test_another_months_file_or_one_out_of_shape(self):
        self.assert_github(document(self.older, 9002, months=["2026-09", "2026-08"]), "not of this month", "other_months")
        self.assert_github({"schema": 2}, "not one this planner reads", "bad_file")
        self.assert_github(dict(document(self.older, 9002), complete={"at": "yesterday", "watermark": 9002}), "out of shape", "bad_copy")

    def test_a_watermark_the_lines_do_not_hold(self):
        self.assert_github(document(self.older, 9999), "do not include its own watermark", "no_watermark")

    def test_every_fallback_has_its_own_code(self):
        self.assertEqual(sorted(ledgerread.FALLBACKS), sorted(["bad_copy", "bad_file", "no_copy", "no_watermark", "not_fetched", "other_months", "refused_line",
                                                        "refused_unknown", "stale_copy", "bad_sources", "bad_line", "no_revokes", "edits_unread"]))
        self.assertEqual(len(set(ledgerread.FALLBACKS.values())), len(ledgerread.FALLBACKS), "each said in its own words")


@mock.patch.dict("agentlib.ledgerread.AWAY")       # what a ledger missed here is for no later test
class TheStoresAlone(Base):
    """Lines the store alone has (`ledger_sources`): GitHub's part of a ledger is never decided on as if it were all."""

    def moved(self, source, store=None):
        import dataclasses
        cfg = dataclasses.replace(fx.cfg(), ledger_sources={"runs": source})
        return planner.build_plan(cfg, self.gh, NOW, 2, (), ledgers_store=store)

    def test_plan_decides_nothing_without_a_copy(self):
        for source in ("store", "github"):
            with self.subTest(source):
                p = self.moved(source)
                self.assertEqual(p["actions"], [])
                self.assertIn("LEDGERS UNREADABLE", " ".join(p["warnings"]))
        self.assertEqual(self.work(self.moved("dual"))["attempt"], 4, "every line of `dual` has its comment")

    def test_a_script_with_no_copy_reads_no_part_of_it(self):
        import dataclasses
        from agentlib import runtime
        cfg = dataclasses.replace(fx.cfg(), ledger_sources={"runs": "store"})
        with mock.patch.object(runtime, "STORE_LEDGERS", None), self.assertRaises(ledgerread.NoCopy):
            runtime.ledger_comments(self.gh, cfg, "Runs", NOW)
        cfg = dataclasses.replace(fx.cfg(), ledger_sources={"runs": "dual"})
        with mock.patch.object(runtime, "STORE_LEDGERS", None):
            self.assertEqual(len(runtime.ledger_comments(self.gh, cfg, "Runs", NOW)), 3)


class Cost(Base):
    def test_where_the_ledger_came_from_and_the_calls_saved(self):
        clock = plancost.Clock(self.gh)
        self.plan(document(self.older, 9002), clock=clock)
        self.assertEqual({k: clock.ledger_reads["runs"][k] for k in ("source", "lines", "tail", "tail_calls")}, {"source": "store", "lines": 2, "tail": 1, "tail_calls": 1})
        cost = plancost.with_runs(clock.snapshot("ok", None, 5, NOW), clock.ledger_reads["runs"])
        line_text = plancost.ledger_line(cost)
        self.assertIn("runs_from=store runs_lines=2 runs_tail=1 runs_tail_calls=1 runs_saved=", line_text)
        (entry,) = plancost.entries([{"user": {"login": fx.ACTIONS_BOT}, "body": line_text}], fx.ACTIONS_BOT)
        self.assertEqual(entry["runs"]["from"], "store")
        self.assertTrue(any(l.startswith("Runs ledger: from the session store, 2 line(s)") for l in plancost.summary_lines(cost)))

    def test_saved_is_the_whole_read_less_the_tail(self):
        self.assertEqual(ledgerread.full_calls({1: 250, 2: 0}), 4)
        many = [line(fx.started("app", 7), 10000 + n, NOW - timedelta(hours=3, minutes=n)) for n in range(250)]
        found, info = ledgerread.read(document(many, max(c["id"] for c in many)), [{"number": RUNS_ISSUE}], lambda number, since: [], NOW, 10)
        self.assertEqual((info["tail_calls"], info["saved"]), (1, 2), "three pages whole, one for the tail")

    def test_a_github_read_says_why_and_an_old_line_reads_as_before(self):
        cost = plancost.with_runs(plancost.snapshot("ok", 1.0, 1, 0, 0.0, {}), {"source": "github", "why": "the store has no complete copy", "why_code": "no_copy",
                                                                                 "lines": 9})
        self.assertIn("runs_from=github", plancost.ledger_line(cost))
        self.assertIn("runs_why=no_copy", plancost.ledger_line(cost))
        (parsed,) = plancost.entries([{"user": {"login": fx.ACTIONS_BOT}, "body": plancost.ledger_line(cost)}], fx.ACTIONS_BOT)
        self.assertEqual(parsed["runs"]["why_code"], "no_copy")
        self.assertTrue(any("from GitHub, 9 comment(s) (the store has no complete copy) [no_copy]" in l for l in plancost.summary_lines(cost)))
        (entry,) = plancost.entries([{"user": {"login": fx.ACTIONS_BOT}, "body": plancost.ledger_line(plancost.snapshot("ok", 1.0, 1, 0, 0.0, {}))}], fx.ACTIONS_BOT)
        self.assertIsNone(entry["runs"])


@mock.patch.dict(ledgerstore.QUIET_DAYS, clear=True)      # what a fetch leaves out: tests/test_ledger_left.py
@mock.patch.dict("agentlib.ledgerread.AWAY")       # what a ledger missed here is for no later test
class Fetch(unittest.TestCase):
    def broker(self, answers):
        """A broker that answers each ledger's reads from `answers` ({ledger: [answer, ...]})."""
        calls = []

        def answer(request, max_bytes=None, timeout=None):
            asked = json.loads(request.data)
            if request.full_url.endswith("/v1/sessions/runs/read"):
                # The runs kept once (tests/test_runs_kept.py): none here.
                return 200, {"schema": 1, "repo": asked["repo"], "runs": [], "jobs": {}, "next": 0, "more": False}
            if request.full_url.endswith(ledgers_fetch.IMPROVING_ROUTE):
                return 200, {"schema": 1}
            calls.append(asked)
            if asked["ledger"] not in answers:
                # A ledger this test does not name: the store holds none of its lines yet.
                return 200, {"schema": 1, "lines": [], "next": 0, "more": False, "check": {"complete": None}}
            return answers[asked["ledger"]].pop(0)

        return calls, answer

    def run_fetch(self, answer, source="broker", wait="0", doctors="", most=""):
        cfg = mock.Mock(accounts_source=source, org="acme", control_repo="control")
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(ledgers_fetch.config, "load", return_value=cfg), \
                mock.patch.object(ledgers_fetch.runtime, "env", side_effect=lambda name, default="": {"AGENT_BROKER_URL": "http://broker:8080",
                                                                                                  "GITHUB_REPOSITORY": "acme/control",
                                                                                                  "IMPROVING_READ": doctors, "LEDGERS_WAIT_SECONDS": wait, "LEDGERS_MOST_SECONDS": most}.get(name, default)), \
                mock.patch.object(ledgers_fetch.runtime, "now", return_value=NOW), \
                mock.patch.object(ledgers_fetch.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(ledgers_fetch.brokerclient, "answer", side_effect=answer):
            path = os.path.join(directory, "ledgers.json")
            said = ledgers_fetch.main(["fetch", path])
            kept = None
            if os.path.exists(path):
                with open(path, encoding="ascii") as handle:
                    kept = json.load(handle)
        return said, kept

    def page(self, keys, more=False, after=0, complete=None):
        return 200, {"schema": 1, "lines": [{"key": k} for k in keys], "next": after, "more": more, "check": {"complete": complete}}

    def test_a_page_without_the_lines_taken_back_leaves_no_list_of_them(self):
        """Never an earlier page's list for the whole: a line taken back since would count."""
        complete = {"at": markers.iso(NOW), "watermark": 1, "months": MONTHS}
        spans = [{"source": "github", "from": None, "to": markers.iso(NOW - timedelta(days=1))}, {"source": "dual", "from": markers.iso(NOW - timedelta(days=1)), "to": None}]
        mine = [{"key": "gh-1", "by": "founder", "at": markers.iso(NOW)}]

        def page(n, more, **said):
            return 200, {"schema": 1, "lines": [{"key": f"gh-{n}"}], "next": n, "more": more, "check": {"complete": complete}, "sources": spans, **said}
        for last, kept_list in (({"revokes": mine}, mine), ({}, None), ({"revokes": "x"}, None)):
            _calls, answer = self.broker({"reviews": [page(1, True, revokes=[]), page(1, True, revokes=[]), page(2, False, **last)]})
            _said, kept = self.run_fetch(answer)
            self.assertEqual(kept["ledgers"]["reviews"].get("revokes"), kept_list, last)

    def test_the_direct_lines_no_reader_takes_are_not_kept(self):
        """The tick's shadow lines, which came with the Runs ledger once it moved and pushed Reviews out of the file (2026-12-23)."""
        moved = NOW - timedelta(days=3)
        spans = [{"source": "github", "from": None, "to": markers.iso(moved)}, {"source": "dual", "from": markers.iso(moved), "to": None}]

        def direct(letter, at, **more):
            return {"key": "st-" + letter * 32, "direct": True, "at": at, **more}
        old = markers.iso(moved - timedelta(days=9))
        lines = [{"key": "gh-1", "at": old}, direct("a", old), direct("b", old.replace("Z", ".123456Z")), direct("c", markers.iso(moved - timedelta(minutes=30))),
                 direct("d", markers.iso(moved)), direct("e", old, writer={"place": "forge", "run": 5}), direct("f", "no time")]
        page = (200, {"schema": 1, "lines": lines, "next": 9, "more": False, "sources": spans,
                      "check": {"complete": {"at": markers.iso(NOW), "watermark": 1, "months": MONTHS}}})
        _calls, answer = self.broker({"waits": [page, page]})
        _said, kept = self.run_fetch(answer)
        self.assertEqual([line["key"][:4] for line in kept["ledgers"]["waits"]["lines"]], ["gh-1", "st-c", "st-d", "st-e", "st-f"],
                         "near the move one may still name its comment's line (`unanswered`); a forge run's proves it")

    def test_the_fetch_writes_no_more_than_the_readers_read(self):
        self.assertEqual(ledgers_fetch.MAX_FILE_BYTES, ledgerread.MAX_FILE_BYTES)
        self.assertEqual(ledgerread.load_file.__defaults__[0], ledgerread.MAX_FILE_BYTES)

    def test_a_ledger_that_left_github_is_fetched_with_its_intervals_and_direct_lines(self):
        complete = {"at": markers.iso(NOW), "watermark": 1, "months": MONTHS}
        spans = [{"source": "github", "from": None, "to": markers.iso(NOW - timedelta(days=1))},
                 {"source": "store", "from": markers.iso(NOW - timedelta(days=1)), "to": None}]
        first = (200, {"schema": 1, "lines": [{"key": "gh-1"}], "next": 1, "more": False, "check": {"complete": complete}, "sources": spans})
        again = (200, {"schema": 1, "lines": [{"key": "gh-1"}, {"key": "st-" + "a" * 32, "direct": True}], "next": 2, "more": False,
                       "check": {"complete": complete}, "sources": spans})
        calls, answer = self.broker({"waits": [first, again], "runs": [self.page(["gh-7"], complete=complete)]})
        said, kept = self.run_fetch(answer)
        self.assertEqual(said, 0)
        waits = kept["ledgers"]["waits"]
        self.assertEqual((waits["sources"], [l["key"] for l in waits["lines"]]), (spans, ["gh-1", "st-" + "a" * 32]))
        asks = [c for c in calls if c["ledger"] == "waits"]
        self.assertEqual([c.get("direct") for c in asks], [None, "include"], "started again with the direct lines")
        runs = [c for c in calls if c["ledger"] == "runs"]
        self.assertEqual([c.get("direct") for c in runs], [None], "a ledger all GitHub's: no direct line asked for")
        self.assertNotIn("sources", kept["ledgers"]["runs"])

    def test_a_ledger_that_leaves_github_while_its_pages_are_read_is_fetched_again(self):
        complete = {"at": markers.iso(NOW), "watermark": 1, "months": MONTHS}
        spans = [{"source": "github", "from": None, "to": markers.iso(NOW)}, {"source": "dual", "from": markers.iso(NOW), "to": None}]
        one = (200, {"schema": 1, "lines": [{"key": "gh-1"}], "next": 1, "more": True, "check": {"complete": complete}})
        two = (200, {"schema": 1, "lines": [{"key": "gh-2"}], "next": 2, "more": False, "check": {"complete": complete}, "sources": spans})
        again = (200, {"schema": 1, "lines": [{"key": "gh-1"}, {"key": "gh-2"}, {"key": "st-" + "b" * 32, "direct": True}], "next": 3, "more": False,
                       "check": {"complete": complete}, "sources": spans})
        calls, answer = self.broker({"waits": [one, two, again]})
        said, kept = self.run_fetch(answer)
        waits = kept["ledgers"]["waits"]
        self.assertEqual((waits["sources"], len(waits["lines"])), (spans, 3))
        self.assertEqual([c.get("direct") for c in calls if c["ledger"] == "waits"], [None, None, "include"])

    def test_every_ledger_every_page_and_each_last_complete_copy_in_one_file(self):
        complete = {"at": markers.iso(NOW), "watermark": 2, "months": MONTHS}
        calls, answer = self.broker({"runs": [self.page(["gh-1"], True, 1, complete), self.page(["gh-2"], False, 2, complete)],
                                     "reviews": [self.page(["gh-5"], complete=complete)], "accounts": [self.page(["gh-9"], complete=complete)]})
        said, kept = self.run_fetch(answer)
        self.assertEqual(said, 0)
        self.assertEqual(kept["schema"], 2)
        runs, reviews, accounts = (kept["ledgers"][n] for n in ("runs", "reviews", "accounts"))
        self.assertEqual([l["key"] for l in runs["lines"]], ["gh-1", "gh-2"])
        self.assertEqual((runs["complete"], runs["months"], runs["ledger"]), (dict(complete, refused=[]), MONTHS, "runs"), "no line the store refuses")
        self.assertEqual(([l["key"] for l in reviews["lines"]], [l["key"] for l in accounts["lines"]]), (["gh-5"], ["gh-9"]))
        self.assertEqual((calls[0]["ledger"], calls[0]["after"]), ("lead", 0), "a small one alone first: a silent broker is waited for there")
        self.assertEqual([c["after"] for c in calls if c["ledger"] == "runs"], [0, 1])
        self.assertEqual(list(kept["ledgers"]), [n for n in ledgerstore.LEDGERS if n in kept["ledgers"]], "in the ledgers' own order, whichever came first")
        self.assertEqual(sorted(kept["ledgers"]), sorted(set(ledgerstore.LEDGERS) - set(ledgerstore.NOT_FETCHED)),
                         "every ledger the store keeps, one part each, but those fetched only by name (the GitHub spend ledger)")
        lead = [c for c in calls if c["ledger"] == "lead"][0]
        self.assertEqual(len(lead["months"]), 6, "each ledger for its own months")
        self.assertTrue(all("keys_only" not in c for c in calls))
        accounts_ask = [c for c in calls if c["ledger"] == "accounts"][0]
        self.assertEqual(accounts_ask["since"], markers.iso(NOW - timedelta(days=ledgerstore.WINDOW_DAYS)), "the Accounts ledger's window")
        self.assertEqual({c["ledger"] for c in calls if c.get("since")}, {"accounts", *ledgerstore.DAYS_KEPT}, "and the Tracker ledger's last 31 days")
        self.assertEqual(accounts["since"], accounts_ask["since"])

    def test_a_slow_store_costs_a_long_ledger_never_the_small_ones(self):
        """2026-12-27 15:50 PT: Reviews and Runs held both lanes, and 17 small ledgers behind them were not read."""
        wanted, over = [name for name in ledgerstore.LEDGERS if name not in ledgerstore.NOT_FETCHED], threading.Event()
        small, began, long_one = [name for name in wanted if name not in ledgers_fetch.FETCH_LONG], [], threading.Event()

        def one(ledger):
            began.append(ledger)
            if ledger == "runs":
                long_one.set()
                self.assertTrue(over.wait(20), "the small ones wait for Runs")
            elif ledger != ledgers_fetch.PROBE:          # held until the other lane has begun, however late its thread comes
                self.assertTrue(long_one.wait(20), "Runs waits for a small one")
            if ledger != "runs" and set(small) <= set(began):
                over.set()
            return {"ledger": ledger}
        got = ledgers_fetch.fetch_side_by_side(wanted, one, ledgers_fetch._Waits(0))
        self.assertEqual({name: part for name, (part, _error, _seconds) in got.items()}, {name: {"ledger": name} for name in wanted}, "each once, none left out")
        self.assertEqual((sorted(began), began[0]), (sorted(wanted), ledgers_fetch.PROBE))
        self.assertIn("runs", began[1:3], "begun at once: the store has it alone, and no run checks its start without it")
        self.assertEqual(began[-1], "reviews", "what GitHub has too is what a slow store costs")
        self.assertEqual([name for name in began if name in small][-1], "tracker", "the longest of the small ones after the others")

    def test_the_tick_s_fetch_has_written_its_file_before_it_is_stopped(self):
        """The same tick: the fetch's own end was the moment it was stopped at, so nothing was written and Plan had no ledger."""
        last = ledgers_fetch.FETCH_MOST_SECONDS + ledgers_fetch.FETCH_REST_SECONDS + ledgers_fetch.FETCH_GRACE_SECONDS
        self.assertLessEqual(last + 15, fetch_before_plan.MOST_SECONDS, "and the file's writing")

    def test_the_doctors_run_alone_brings_the_spend_ledger(self):
        """No other fetch carries it (a line every run); its one reader, the shift doctor, would find nothing on GitHub in `store`."""
        for doctors, brought in (("1", True), ("", False)):
            with self.subTest(doctors=doctors):
                calls, answer = self.broker({"github_spend": [self.page(["gh-1"])]})
                _said, kept = self.run_fetch(answer, doctors=doctors)
                self.assertEqual("github_spend" in kept["ledgers"], brought)
                if brought:
                    asked = [c for c in calls if c.get("ledger") == "github_spend"][0]
                    self.assertEqual(asked["since"], markers.iso(NOW - timedelta(days=1)), "a day of it, never two months")

    def test_each_copy_carries_the_lines_the_store_refuses_read_last(self):
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}
        entry = {"id": 7, "issue": 2, "month": MONTHS[0], "at": markers.iso(NOW - timedelta(hours=1)), "why": "screened"}
        note = dict(ledgerstore.refused_line(entry, "reviews"), seq=1)
        calls, answer = self.broker({"runs": [self.page(["gh-1"], complete=complete)], "reviews": [self.page(["gh-5"], complete=complete)],
                                     ledgerstore.REFUSED_LEDGER: [(200, {"schema": 1, "lines": [note], "next": 1, "more": False, "check": {"complete": None}})]})
        said, kept = self.run_fetch(answer)
        self.assertEqual(kept["ledgers"]["reviews"]["complete"]["refused"], [entry])
        self.assertEqual(kept["ledgers"]["runs"]["complete"]["refused"], [])
        self.assertEqual(calls[-1]["ledger"], ledgerstore.REFUSED_LEDGER, "read after every part")
        self.assertEqual(len(calls[-1]["months"]), ledgerstore.REFUSED_MONTHS)

    def test_a_list_that_cannot_be_fetched_takes_no_copy(self):
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}
        whole = {"key": "gh-1", "comment_id": 1, "body": "<!-- agent-run run=1 -->", "author": fx.ACTIONS_BOT, "at": markers.iso(NOW), "month": MONTHS[0],
                 "mirror_issue": RUNS_ISSUE}
        calls, answer = self.broker({"runs": [(200, {"schema": 1, "lines": [whole], "next": 0, "more": False, "check": {"complete": complete}})],
                                     ledgerstore.REFUSED_LEDGER: [(503, {}), (503, {})]})
        said, kept = self.run_fetch(answer)
        self.assertIsNone(kept["ledgers"]["runs"]["complete"]["refused"])
        found, info = ledgerread.read(kept["ledgers"]["runs"], [], lambda number, since: [], NOW, 10)
        self.assertEqual((found, info["why_code"]), (None, "refused_unknown"))

    def test_a_ledger_that_cannot_be_fetched_is_left_out_and_the_others_kept(self):
        calls, answer = self.broker({"runs": [self.page(["gh-1"])], "reviews": [(400, {})], "accounts": [(503, {})] * 4})
        said, kept = self.run_fetch(answer)
        self.assertEqual(said, 0)
        self.assertNotIn("reviews", kept["ledgers"])
        self.assertNotIn("accounts", kept["ledgers"])
        self.assertIn("runs", kept["ledgers"])
        self.assertEqual([c["limit"] for c in calls if c["ledger"] == "accounts"], [1000, 250] * 2,
                         "a 503 is asked once more, smaller: it may be an outage; and the ledger once more alone, after the others")

    def test_the_reviews_ledger_has_room_for_its_small_pages(self):
        """2026-12-20 16:47 UTC: the Reviews ledger's two months passed 40 of its small pages (its lines carry the
        reviewers' reasons), and from then every tick and every work run read it whole from GitHub, about 120 pages
        a read, until the App's hour ran out before most ticks could plan."""
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}
        pages = [self.page([f"gh-{n}"], True, n + 1, complete) for n in range(60)] + [self.page(["gh-last"], False, 61, complete)]
        for ledger in ("reviews", "runs", "waits", "tracker", "split"):  # each line twice while a ledger is in both places
            calls, answer = self.broker({ledger: list(pages)})
            with mock.patch("builtins.print") as printed:
                said, kept = self.run_fetch(answer)
            self.assertEqual(len(kept["ledgers"][ledger]["lines"]), 61, "61 pages")
            self.assertIn("; the file is 0 of at most 256 MiB.", " ".join(str(c.args[0]) for c in printed.call_args_list if c.args))

    @staticmethod
    def of_reviews(clock):
        """A clock for the thread that fetches Reviews alone; it stands still for every other, as if their pages took no time."""
        return lambda: clock() if threading.current_thread().name == "fetch-reviews" else 0.0

    def timed(self, answers, seconds):
        """A broker whose Reviews pages take `seconds` each, on a clock of its own: (its answer, the clock)."""
        now = [0.0]
        _calls, answer = self.broker(answers)

        def slow(request, max_bytes=None, timeout=None):
            if json.loads(request.data).get("ledger") == "reviews":
                now[0] += seconds
            return answer(request, max_bytes=max_bytes, timeout=timeout)
        return slow, self.of_reviews(lambda: now[0])

    def fetched(self, answer, **patches):
        with mock.patch("builtins.print") as printed, mock.patch.multiple(ledgers_fetch, **patches or {"WARN_SHARE": ledgers_fetch.WARN_SHARE}):
            _said, kept = self.run_fetch(answer)
        return kept["ledgers"], [str(c.args[0]) for c in printed.call_args_list if c.args]

    def many(self, count):
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}
        return [self.page([f"gh-{n}"], n < count - 1, n + 1, complete) for n in range(count)]

    def test_no_count_of_pages_ends_a_ledger(self):
        """40 pages, then 100, then 200 ended one, each until a ledger had grown to it."""
        kept, said = self.fetched(self.broker({"reviews": self.many(700)})[1])
        self.assertEqual(len(kept["reviews"]["lines"]), 700)
        # Its own line only: a thread an earlier test gave up on may still print here ("1 page(s) took 1 of the 2 s", 2026-12-26).
        self.assertFalse([line for line in said if line.startswith("::warning::the reviews ledger's 700 page(s)")])

    def test_a_ledger_near_its_time_is_warned_about(self):
        most = ledgers_fetch.LEDGER_SECONDS
        for seconds, warned in ((most * 0.75 / 10, False), (most * 0.75 / 10 + 0.2, True)):
            answer, clock = self.timed({"reviews": self.many(10)}, seconds)
            kept, said = self.fetched(answer, _clock=clock)
            self.assertEqual(len(kept["reviews"]["lines"]), 10)
            self.assertEqual(any(f"the reviews ledger's 10 page(s) took {seconds * 10:.0f} of the {most} s they have" in line for line in said), warned, seconds)

    def test_a_ledger_that_reaches_an_end_is_left_out_by_name_never_shortened(self):
        """Whatever ends it, no page of it is in the file, the log says which ledger and why, twice, and a reader of a ledger that
        left GitHub refuses. One given in part would be taken for all of it: an approval, or a change's writer, would be missing."""
        text = [(200, {**page[1], "lines": [{**line, "body": str(n) * 4000} for line in page[1]["lines"]]}) for n, page in enumerate(self.many(10))]
        again = self.many(5)
        again[3][1]["next"] = 3
        nothing = self.many(5)
        nothing[3][1]["lines"] = []
        slow, clock = self.timed({"reviews": self.many(10), "runs": self.many(1)}, 20)
        for why, answer, patches in (
                ("ran out of their time", slow, {"_clock": clock}),
                ("its lines are over the 0 MiB the ledgers' file may be, after 5 page(s)", self.broker({"reviews": text, "runs": self.many(1)})[1], {"MAX_FILE_BYTES": 20000}),
                ("gives nothing further, after 4 page(s)", self.broker({"reviews": again, "runs": self.many(1)})[1], {}),
                ("gives nothing further, after 4 page(s)", self.broker({"reviews": nothing, "runs": self.many(1)})[1], {})):
            kept, said = self.fetched(answer, **patches)
            self.assertNotIn("reviews", kept, why)
            self.assertIn("runs", kept, "the others are kept")
            self.assertEqual(len([line for line in said if line.startswith("::warning::the Reviews ledger was not fetched") and why in line]), 1, (why, said))
            self.assertRegex(said[-1], r"Reviews: not fetched \(\d+\.\d s\): [^;]*" + re.escape(why))
            cfg = mock.Mock(ledger_sources={"reviews": "dual"})
            with self.assertRaises(ledgerread.NoCopy):
                ledgerread.only_github(cfg, "reviews", kept.get("reviews"), NOW, 2)

    def test_a_text_that_is_there_twice_counts_once_towards_the_file(self):
        body = "x" * 3000
        pages = [(200, {**page[1], "lines": [{"key": f"gh-{n + 1}", "comment_id": n + 1, "body": f"{n}{body}"}, {"key": ledgerdirect.direct_key(n + 1), "body": f"{n}{body}"}]})
                 for n, page in enumerate(self.many(10))]
        kept, _said = self.fetched(self.broker({"reviews": pages})[1], MAX_FILE_BYTES=45000)
        self.assertEqual(len(kept["reviews"]["lines"]), 20, "about 31,000 as the file has them, 61,000 as they came")

    def test_the_fetch_ends_before_its_step_does(self):
        """Else the step is stopped with nothing written, and every ledger is read from GitHub."""
        folder = os.path.join(os.path.dirname(ledgers_fetch.__file__), os.pardir, ".github", "workflows")
        for name in ("work.yml", "review.yml", "schedule.yml"):
            with open(os.path.join(folder, name), encoding="utf-8") as handle:
                steps = handle.read().split("      - name: Fetch the ledgers\n")[1:]
            self.assertTrue(steps, name)
            for step in steps:
                minutes = int(step.split("        timeout-minutes: ")[1].split("\n")[0])
                most = max(ledgers_fetch.LEDGER_SECONDS, ledgers_fetch.RETRY_UNTIL_SECONDS) + ledgers_fetch.FETCH_GRACE_SECONDS
                self.assertLessEqual(most + 40, minutes * 60, name)

    def test_a_slow_reviews_fetch_is_left_out_and_the_rest_kept(self):
        """Astra on #4831: the fetch steps have 4 minutes; a ledger with many pages stops at its own budget."""
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}
        ticks = iter(range(0, 100000, 10))
        pages = [self.page([f"gh-{n}"], n < 49, n + 1, complete) for n in range(50)]
        calls, answer = self.broker({"reviews": pages, "runs": [self.page(["r-1"], complete=complete)]})
        with mock.patch.object(ledgers_fetch, "_clock", side_effect=self.of_reviews(lambda: next(ticks))):
            said, kept = self.run_fetch(answer)
        self.assertNotIn("reviews", kept["ledgers"])
        self.assertIn("runs", kept["ledgers"])
        asked = len([c for c in calls if c["ledger"] == "reviews"])
        self.assertLessEqual(asked, ledgers_fetch.LEDGER_SECONDS // 10 + 2, "stopped at its budget")

    def test_the_reviews_deadline_holds_for_its_last_page_and_its_retries(self):
        """Astra on #4831 (e338a40e): checked only between pages, a last page that ended past the budget was kept,
        and a request begun near it waited a full minute more. Now each request waits only until the deadline,
        and a page that ends after it is not taken."""
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}
        budget = ledgers_fetch.LEDGER_SECONDS
        now = [0.0]
        waits = []

        def slow(answers, last_takes):
            calls, answer = self.broker(answers)

            def timed(request, max_bytes=None, timeout=None):
                if json.loads(request.data).get("ledger") == "reviews":
                    waits.append(timeout)
                    now[0] += last_takes
                return answer(request, max_bytes=max_bytes, timeout=timeout)
            return calls, timed

        # The only page ends past the deadline: not taken, the other ledgers kept.
        calls, answer = slow({"reviews": [self.page(["gh-1"], complete=complete)], "runs": [self.page(["r-1"], complete=complete)]}, budget + 5)
        with mock.patch.object(ledgers_fetch, "_clock", side_effect=self.of_reviews(lambda: now[0])):
            said, kept = self.run_fetch(answer)
        self.assertNotIn("reviews", kept["ledgers"])
        self.assertIn("runs", kept["ledgers"])
        self.assertLessEqual(waits[0], budget, "the request waits no longer than the budget")
        # A retry after a refusal near the deadline: asked with only what is left, and given up past it.
        now[0], waits[:] = 0.0, []
        big = (413, {"error": "answer_too_large"})
        calls, answer = slow({"reviews": [big, self.page(["gh-1"], complete=complete)]}, budget - 10)
        with mock.patch.object(ledgers_fetch, "_clock", side_effect=self.of_reviews(lambda: now[0])):
            said, kept = self.run_fetch(answer)
        self.assertNotIn("reviews", kept["ledgers"])
        self.assertLessEqual(waits[1], 10.0 + 1e-6, "the retry waits only for what is left")

    def test_however_the_reviews_time_goes_the_fetch_stops_waiting_at_its_budget(self):
        """Astra on #4831 (d16d9b03): a page that streams slowly, a slow identity token or the broker's outage wait
        could still outlast a deadline checked inside the requests. The Reviews fetch runs in a thread that is
        waited for only its budget: past it, Reviews is left out and the rest of the file kept."""
        import threading
        import time as time_mod
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}
        calls, answer = self.broker({"reviews": [self.page(["gh-1"], complete=complete)], "runs": [self.page(["r-1"], complete=complete)]})
        release = threading.Event()
        self.addCleanup(release.set)

        def stuck(request, max_bytes=None, timeout=None):
            if json.loads(request.data).get("ledger") == "reviews":
                release.wait(30)                    # a page that never finishes streaming, whatever its timeout
            return answer(request, max_bytes=max_bytes, timeout=timeout)

        began = time_mod.monotonic()
        with mock.patch.object(ledgers_fetch, "LEDGER_SECONDS", 1.5), mock.patch.object(ledgers_fetch, "FETCH_GRACE_SECONDS", 0):
            said, kept = self.run_fetch(stuck)
        self.assertLess(time_mod.monotonic() - began, 20, "the fetch did not wait for the stuck page (30 s)")
        self.assertGreaterEqual(time_mod.monotonic() - began, 1.4, "it waited for the budget: the thread path, not the check before a request")
        self.assertNotIn("reviews", kept["ledgers"])
        self.assertIn("runs", kept["ledgers"])

    def test_a_file_over_its_most_leaves_out_its_largest_ledgers_one_by_one(self):
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}

        def sized(n, width):
            return (200, {"schema": 1, "lines": [{"key": f"gh-{i}", "body": "x" * width} for i in range(n)], "next": n, "more": False,
                          "check": {"complete": complete}})

        calls, answer = self.broker({"reviews": [sized(40, 900)], "plane": [sized(30, 900)], "runs": [self.page(["r-1"], complete=complete)]})
        with mock.patch.object(ledgers_fetch, "MAX_FILE_BYTES", 30000), mock.patch("builtins.print") as printed:
            said, kept = self.run_fetch(answer)
        self.assertRegex(printed.call_args.args[0], "Reviews: left out, the file was over its .*; Plane: left out, the file was over its ")
        self.assertNotIn("reviews", kept["ledgers"], "the largest first")
        self.assertNotIn("plane", kept["ledgers"], "then the next, while still over")
        self.assertIn("runs", kept["ledgers"])

    def test_a_file_over_its_most_leaves_out_only_the_largest_ledger(self):
        """Astra on #4831: over MAX_FILE_BYTES every ledger was dropped; now the largest goes, the rest stay."""
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}
        big = (200, {"schema": 1, "lines": [{"key": f"gh-{n}", "body": "x" * 900} for n in range(40)], "next": 40, "more": False,
                     "check": {"complete": complete}})
        calls, answer = self.broker({"reviews": [big], "runs": [self.page(["r-1"], complete=complete)]})
        with mock.patch.object(ledgers_fetch, "MAX_FILE_BYTES", 30000):
            said, kept = self.run_fetch(answer)
        self.assertNotIn("reviews", kept["ledgers"])
        self.assertIn("runs", kept["ledgers"])

    def test_a_file_near_its_most_is_said_before_anything_is_left_out(self):
        """2026-12-25: at 116 of 128 MiB, 10 more a day, and only the step's last words said so. Past it a ledger that left GitHub stops every tick."""
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}
        for share, warned in ((0.7, False), (0.8, True)):
            with self.subTest(share=share):
                calls, answer = self.broker({"runs": [self.page([f"r-{n}" for n in range(200)], complete=complete)]})
                _said, kept = self.run_fetch(answer)
                size = len(json.dumps(kept, separators=(",", ":")))
                calls, answer = self.broker({"runs": [self.page([f"r-{n}" for n in range(200)], complete=complete)]})
                with mock.patch.object(ledgers_fetch, "MAX_FILE_BYTES", int(size / share)), mock.patch("builtins.print") as printed:
                    _said, kept = self.run_fetch(answer)
                said = " ".join(str(c.args[0]) for c in printed.call_args_list if c.args)
                self.assertIn("runs", kept["ledgers"])
                self.assertEqual("the ledgers' file is" in said, warned, said)

    def test_a_page_too_large_for_the_broker_is_asked_again_smaller(self):
        """NORTHWIND's tick 48463660002 (2026-12-10): the Plan cost ledger's first
        1,000 lines were more than the 1 MiB the broker relays, the broker said
        503, and Plan read the ledger from GitHub. A broker that says so
        answers 413 `answer_too_large`: the page is halved until it fits, and
        the next page is sized from its bytes."""
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}
        body = "<!-- agent-plan-cost run=1 -->" + "x" * 1200
        big = (413, {"error": "answer_too_large"})

        def page(n, start, more):
            return 200, {"schema": 1, "lines": [{"key": f"gh-{start + i}", "body": body} for i in range(n)], "next": start + n, "more": more,
                         "check": {"complete": complete}}

        calls, answer = self.broker({"plan_cost": [big, big, page(250, 0, True), page(40, 250, False)]})
        said, kept = self.run_fetch(answer)
        asked = [(c["after"], c["limit"]) for c in calls if c["ledger"] == "plan_cost"]
        self.assertEqual(asked[:3], [(0, 1000), (0, 500), (0, 250)])
        # The next page: three quarters of the broker's 1 MiB at about 1.3 KB a line.
        self.assertEqual(asked[3][0], 250)
        self.assertTrue(500 < asked[3][1] < 700, asked[3])
        self.assertEqual(len(kept["ledgers"]["plan_cost"]["lines"]), 290)
        # An older broker said 503: one more ask at a quarter, then the page fits.
        calls, answer = self.broker({"plan_cost": [(503, {"error": "unavailable"}), page(3, 0, False)]})
        said, kept = self.run_fetch(answer)
        self.assertEqual([c["limit"] for c in calls if c["ledger"] == "plan_cost"], [1000, 250])
        self.assertEqual(len(kept["ledgers"]["plan_cost"]["lines"]), 3)
        # Too large down to the floor: no part, Plan reads it from GitHub.
        calls, answer = self.broker({"plan_cost": [big] * 7})
        said, kept = self.run_fetch(answer)
        self.assertNotIn("plan_cost", kept["ledgers"])
        self.assertEqual([c["limit"] for c in calls if c["ledger"] == "plan_cost"][-1], ledgers_fetch.MIN_PAGE_LINES)

    def test_a_broker_that_cannot_answer_leaves_no_file_and_never_fails(self):
        for failed in ((404, {}), (403, {}), (502, {"error": "the session store has no ledger route: it is older than this broker"})):
            said, kept = self.run_fetch(self.broker({name: [failed] for name in ledgerstore.LEDGERS})[1])
            self.assertEqual((said, kept), (0, None), failed)

    def test_the_reviews_ledger_is_fetched_beside_the_others_and_never_more_than_two(self):
        """2026-12-22: one after another took 41 to 65 s of every ghost's start, about half of it Reviews' 43 pages.
        Reviews and the first other ledger wait for each other (MEET_SECONDS, generous: a busy machine may be slow to
        start a thread), then stay in for HOLD_SECONDS, long enough for a third to come in if the code let one.
        So it fails if the code fetched one after another (they never meet) or three at once (a third comes in),
        and never because one finished before the other began (control#5042's queue run, 2026-12-22)."""
        import threading
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}
        calls, answer = self.broker({"reviews": [self.page(["gh-1"], complete=complete)]})
        reviews_in, other_in, third = threading.Event(), threading.Event(), threading.Event()
        lock, now, most, met = threading.Lock(), [0], [0], []

        def side_by_side(request, max_bytes=None, timeout=None):
            ledger = json.loads(request.data).get("ledger")
            if ledger is None or ledger == ledgers_fetch.PROBE:
                return answer(request, max_bytes, timeout)      # the runs read and the probe asked alone first: not in the count
            with lock:
                now[0] += 1
                most[0] = max(most[0], now[0])
                if now[0] > 2:
                    third.set()
            try:
                if ledger == "reviews":
                    reviews_in.set()
                    met.append(("reviews", other_in.wait(self.MEET_SECONDS)))
                    third.wait(self.HOLD_SECONDS)
                elif not other_in.is_set():
                    other_in.set()                              # the first of the others
                    met.append((ledger, reviews_in.wait(self.MEET_SECONDS)))
                    third.wait(self.HOLD_SECONDS)
                return answer(request, max_bytes, timeout)
            finally:
                with lock:
                    now[0] -= 1

        said, kept = self.run_fetch(side_by_side)
        self.assertEqual([line["key"] for line in kept["ledgers"]["reviews"]["lines"]], ["gh-1"])
        self.assertTrue(met and all(found for _ledger, found in met), f"Reviews and another ledger were never fetched at once: {met}")
        self.assertEqual(most[0], 2, "two at once, never more")

    MEET_SECONDS = 20
    HOLD_SECONDS = 1.5

    def test_one_the_busy_store_refused_is_asked_again_alone(self):
        complete = {"at": markers.iso(NOW), "watermark": 9, "months": MONTHS}
        busy = (503, {"error": "busy"})
        calls, answer = self.broker({"runs": [busy, busy, self.page(["gh-1"], complete=complete)], "reviews": [busy, busy, busy, busy]})
        said, kept = self.run_fetch(answer)
        self.assertEqual([line["key"] for line in kept["ledgers"]["runs"]["lines"]], ["gh-1"])
        self.assertNotIn("reviews", kept["ledgers"], "refused alone too: read from GitHub, as before")
        asked = [c["ledger"] for c in calls if c["ledger"] != ledgerstore.REFUSED_LEDGER]
        self.assertEqual(sorted(asked[-3:]), ["reviews", "reviews", "runs"], "after all the others")

    def test_no_second_try_that_would_leave_no_time_to_write_the_file(self):
        busy = (503, {"error": "busy"})
        calls, answer = self.broker({"runs": [busy, busy, self.page(["gh-1"])]})
        with mock.patch.object(ledgers_fetch, "RETRY_UNTIL_SECONDS", 1):
            said, kept = self.run_fetch(answer)
        self.assertNotIn("runs", kept["ledgers"])
        self.assertIn("reviews", kept["ledgers"], "the rest is kept")

    def test_a_broker_that_goes_silent_after_the_first_is_waited_for_once_and_nothing_is_lost(self):
        import threading
        complete = {"at": markers.iso(NOW), "watermark": 1, "months": MONTHS}
        calls, answer = self.broker({"runs": [self.page(["gh-1"], complete=complete)], "reviews": [self.page(["gh-2"], complete=complete)]})
        both, slept, silent = threading.Barrier(2, timeout=30), [], {"runs", "reviews"}

        def restarting(request, max_bytes=None, timeout=None):
            ledger = json.loads(request.data).get("ledger")
            if ledger in silent:
                silent.discard(ledger)
                both.wait()                     # both ledgers find it silent at the same moment
                raise OSError("connection refused")
            return answer(request, max_bytes, timeout)

        with mock.patch.object(ledgers_fetch, "_sleep", side_effect=lambda seconds: (slept.append(seconds), time.sleep(0.3))):
            said, kept = self.run_fetch(restarting, wait="150")
        self.assertEqual(slept, [ledgers_fetch.WAIT_STEP_SECONDS], "one of them waited")
        self.assertEqual([[line["key"] for line in kept["ledgers"][n]["lines"]] for n in ("runs", "reviews")], [["gh-1"], ["gh-2"]])

    def test_the_log_says_how_long_each_took(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.run_fetch(self.broker({"runs": [self.page(["gh-1"])]})[1])
        self.assertRegex(out.getvalue(), r"Runs: 1 line\(s\) in \d+\.\d s")
        self.assertRegex(out.getvalue(), r"all of them in \d+\.\d s, 2 at once")

    def test_a_broker_that_gives_no_answer_is_waited_for_once(self):
        # 2026-12-13 22:44 UTC: the lab came back from an outage; the tick's
        # fetch ran 95 s before the broker answered again, and Plan read all
        # 19 ledgers from GitHub (1,118 calls).
        complete = {"at": markers.iso(NOW), "watermark": 1, "months": MONTHS}
        calls, answer = self.broker({"runs": [self.page(["gh-1"], complete=complete)]})
        silent = {"left": 6}
        slept = []

        def restarting(request, max_bytes=None, timeout=None):
            if silent["left"]:
                silent["left"] -= 1
                raise OSError("connection refused")
            return answer(request, max_bytes, timeout)

        clock = {"now": 0.0}
        with mock.patch.object(ledgers_fetch, "_sleep", side_effect=lambda s: (slept.append(s), clock.__setitem__("now", clock["now"] + s))), \
                mock.patch.object(ledgers_fetch, "_clock", side_effect=lambda: clock["now"]):
            said, kept = self.run_fetch(restarting, wait="150")
        self.assertEqual(said, 0)
        self.assertEqual(kept["ledgers"]["runs"]["lines"], [{"key": "gh-1"}], "from the store, once it answered")
        self.assertEqual(slept, [ledgers_fetch.WAIT_STEP_SECONDS] * 6)

    def waiting(self, answer, wait="150", costs=0, first=None, late=0.0):
        """`run_fetch` on a clock of its own: (what it answered, the file, the waits, what it printed). Each ask takes `costs` seconds.
        `first`: a ledger whose first ask, once the ledgers are read side by side, is answered before anything else there may
        cost time. The fetch reads two ledgers at once against this one clock, where a wait costs no real time at all:
        without it, the other thread can spend the whole fetch before this one asks. The one small ledger read alone before
        them (ledgers_fetch.PROBE) is not held. `late`: real seconds `first`'s thread is held back before it asks (the proof)."""
        clock, slept = {"now": 0.0}, []
        answered, mine = threading.Event(), threading.local()

        def held():
            if first is not None and getattr(mine, "ledger", None) not in (None, first, ledgers_fetch.PROBE) and not answered.wait(10):
                raise AssertionError(f"{first} was never asked")

        def asked(request, *args, **kwargs):
            ledger = mine.ledger = json.loads(request.data).get("ledger")
            if first is not None and ledger == first:
                time.sleep(late)
            else:
                held()
            clock["now"] += costs
            try:
                return answer(request, *args, **kwargs)
            finally:
                if ledger == first:
                    answered.set()

        def sleep(seconds):
            held()
            slept.append(seconds)
            clock["now"] += seconds
        with mock.patch.object(ledgers_fetch, "_sleep", side_effect=sleep), mock.patch.object(ledgers_fetch, "_clock", side_effect=lambda: clock["now"]), \
                contextlib.redirect_stdout(io.StringIO()) as printed:
            said, kept = self.run_fetch(asked, wait=wait)
        return said, kept, slept, printed.getvalue()

    def test_a_store_away_for_a_moment_is_waited_for_and_the_ledger_goes_on_where_it_was(self):
        """In the week to 2026-12-22 18 ticks read a ledger from GitHub for a store that answered seconds later."""
        complete = {"at": markers.iso(NOW), "watermark": 1, "months": MONTHS}
        away = (503, {"error": "unavailable", "store": "no_answer:ConnectionRefusedError"})
        busy = (503, {"error": "unavailable", "store": "answered_503", "pod": "session-store-7d5f996d4-vdkhd"})
        for ledger in ("runs", "reviews", "accounts"):
            calls, answer = self.broker({ledger: [self.page(["gh-1"], more=True, after=1, complete=complete), away, busy, away, self.page(["gh-2"], after=2, complete=complete)]})
            said, kept, slept, printed = self.waiting(answer)
            self.assertEqual([line["key"] for line in kept["ledgers"][ledger]["lines"]], ["gh-1", "gh-2"], "each line once")
            self.assertEqual([c["after"] for c in calls if c["ledger"] == ledger], [0, 1, 1, 1, 1], "the page it had reached, not the first")
            self.assertEqual(slept, [ledgers_fetch.WAIT_STEP_SECONDS] * 3, "waited for before each ask: a busy store is not asked twice at once")
            self.assertEqual(printed.count("store-503 "), 3)
            self.assertIn(f"store-503 ledger={ledger} why=no_answer:ConnectionRefusedError pod=none at={markers.iso(NOW)}", printed)
            self.assertIn(f"store-503 ledger={ledger} why=answered_503 pod=session-store-7d5f996d4-vdkhd at=", printed)
            self.assertNotIn("::warning::the", printed)

    def test_the_waits_are_one_sum_for_the_whole_fetch(self):
        gone = (503, {"error": "unavailable"})
        calls, answer = self.broker({name: [gone] * 40 for name in ledgerstore.LEDGERS})
        said, kept, slept, printed = self.waiting(answer)
        self.assertEqual((said, kept, sum(slept)), (0, None, 150))
        named = (503, {"error": "restarting", "reason": "restarting"})
        asks, answer = self.broker({name: [named] * 40 for name in ledgerstore.LEDGERS})
        self.assertIn("why=broker_restarting pod=none", self.waiting(answer)[3])
        self.assertLess(len(asks), len(calls), "a store that said it is away is asked less often than one that said nothing")
        self.assertEqual(len(asks), 10 + sum(1 for name in ledgerstore.LEDGERS if name not in ledgerstore.NOT_FETCHED), "once for each wait, once for each ledger")
        self.assertIn("why=unknown pod=none", printed, "an older broker says no more than that")
        self.assertIn("waited for 150 s in all", printed)
        calls, answer = self.broker({name: [gone] * 40 for name in ledgerstore.LEDGERS})
        self.assertEqual(self.waiting(answer, wait="0")[2], [], "a fetch told not to wait does not")
        # Slow refusals are waiting too, and nothing is asked for past the step's end: what was fetched before is kept.
        calls, answer = self.broker({**{name: [gone] * 40 for name in ledgerstore.LEDGERS if name != "runs"}, "runs": [self.page(["gh-1"])]})
        said, kept, slept, printed = self.waiting(answer, costs=10, first="runs", late=0.2)
        self.assertEqual(list(kept["ledgers"]), ["runs"])
        self.assertLess(sum(slept), 150, "what the refusals took is waiting too")

    def test_nothing_is_begun_past_the_fetch_s_end(self):
        """The step ends after 300 s and leaves nothing: every request, the runs' too, is begun and bounded before that."""
        clock, waits = {"now": 0.0}, []

        def answer(request, max_bytes=None, timeout=None):
            waits.append((clock["now"], timeout))
            clock["now"] += min(timeout, 30)
            asked = json.loads(request.data)
            if request.full_url.endswith("/v1/sessions/runs/read"):
                return 200, {"schema": 1, "repo": asked["repo"], "runs": [], "jobs": {}, "next": 1, "more": True}
            return self.page([f"gh-{asked['after'] + 1}"], more=asked["ledger"] in endless, after=asked["after"] + 1)
        endless = ()
        with mock.patch.object(ledgers_fetch, "_sleep"), mock.patch.object(ledgers_fetch, "_clock", side_effect=lambda: clock["now"]), \
                contextlib.redirect_stdout(io.StringIO()):
            for endless, kept_too in ((("grants",), "lead"), (tuple(ledgerstore.LEDGERS), None)):
                clock["now"], routes = 0.0, len(waits)
                said, kept = self.run_fetch(answer, wait="150")
                self.assertTrue(waits[routes:])
                self.assertLessEqual(max(at + timeout for at, timeout in waits[routes:]), ledgers_fetch.FETCH_MOST_SECONDS + ledgers_fetch.FETCH_REST_SECONDS)
                self.assertEqual(kept_too in (kept or {"ledgers": {}})["ledgers"], kept_too is not None, "what was read before is kept")

    def test_the_runs_are_not_read_past_the_end_either(self):
        for left, reads in ((0.5, 0), (25, 1), (65, 3)):
            clock, timeouts = {"now": 100.0}, []

            def answer(request, max_bytes=None, timeout=None):
                timeouts.append(timeout)
                clock["now"] += min(timeout, 30)
                asked = json.loads(request.data)
                return 200, {"schema": 1, "repo": asked["repo"], "runs": [{"id": asked["ids"][0]}], "jobs": {}, "next": 1, "more": True, "rest": asked["ids"][1:]}
            parts = {"runs": {"lines": [{"body": " ".join(f"run={n}" for n in range(1, 9))}]}}
            with mock.patch.object(ledgers_fetch, "_clock", side_effect=lambda: clock["now"]), mock.patch.object(ledgers_fetch.brokerclient, "identity_token", return_value="a.b.c"), \
                    mock.patch.object(ledgers_fetch.brokerclient, "answer", side_effect=answer), contextlib.redirect_stdout(io.StringIO()):
                try:
                    kept = ledgers_fetch.fetch_runs("http://broker:8080", "control", parts, NOW, False, end=100.0 + left)["records"]
                except ledgers_fetch.NotDone:
                    kept = []
            self.assertEqual((len(kept), len(timeouts)), (reads, reads), "those read before are kept")

    def test_a_page_that_waited_for_its_turn_asks_only_for_what_is_left(self):
        """Both turns held (a Reviews page left behind holds one, `_bounded`): a page's timeout is reckoned once
        its turn comes, not before it waited, so it never asks past the end; one whose time ran out meanwhile
        sends nothing (#5179's gap)."""
        for waited, sent in ((8, [2.0]), (9.5, [])):
            with self.subTest(waited=waited):
                clock, timeouts, asking = {"now": 0.0}, [], threading.Event()
                for _ in range(ledgers_fetch.FETCH_AT_ONCE):
                    ledgers_fetch._ASKING.acquire()
                released = False
                try:
                    def answer(request, max_bytes=None, timeout=None):
                        timeouts.append(timeout)
                        return 200, {"schema": 1, "lines": [], "next": 0, "more": False, "check": {"complete": None}}

                    def identity(_broker):
                        asking.set()               # the request is made next; its turn is not free
                        return "a.b.c"
                    box = {}

                    def page():
                        try:
                            box["got"] = ledgers_fetch._page("http://broker:8080", "runs", MONTHS, 0, None, 10, deadline=10.0)
                        except ledgers_fetch.NotDone as error:
                            box["error"] = error
                    with mock.patch.object(ledgers_fetch, "_clock", side_effect=lambda: clock["now"]), \
                            mock.patch.object(ledgers_fetch.brokerclient, "identity_token", side_effect=identity), \
                            mock.patch.object(ledgers_fetch.brokerclient, "answer", side_effect=answer):
                        worker = threading.Thread(target=page)
                        worker.start()
                        self.assertTrue(asking.wait(20))
                        clock["now"] = waited              # it waited this long for its turn
                        ledgers_fetch._ASKING.release()
                        released = True
                        worker.join(20)
                finally:
                    for _ in range(ledgers_fetch.FETCH_AT_ONCE - (1 if released else 0)):
                        ledgers_fetch._ASKING.release()
                self.assertEqual(timeouts, sent)
                self.assertEqual("error" in box, not sent)

    def test_a_token_that_took_the_time_left_sends_nothing(self):
        clock = {"now": 0.0}

        def slow(_broker):
            clock["now"] += 50
            return "a.b.c"
        with mock.patch.object(ledgers_fetch, "_clock", side_effect=lambda: clock["now"]), mock.patch.object(ledgers_fetch.brokerclient, "identity_token", side_effect=slow), \
                mock.patch.object(ledgers_fetch.brokerclient, "answer") as sent:
            with self.assertRaises(ledgers_fetch.NotDone):
                ledgers_fetch._page("http://broker:8080", "runs", MONTHS, 0, None, 10, 40.0)
            with self.assertRaises(ledgers_fetch.NotDone):
                ledgers_fetch._read("http://broker:8080", "/v1/sessions/runs/read", {}, 90.0)
        sent.assert_not_called()

    def test_a_fetch_that_waits_leaves_any_part_that_hangs(self):
        hang, waits = threading.Event(), ledgers_fetch._Waits(150)
        self.addCleanup(hang.set)
        waits.end = ledgers_fetch._clock() + 0.2
        with mock.patch.object(ledgers_fetch, "FETCH_GRACE_SECONDS", 0), self.assertRaises(ledgers_fetch.NotDone):
            ledgers_fetch._bounded("tracker", lambda: hang.wait(20), waits=waits)
        # One that doesn't wait has no end of its own: each ledger's time holds for it, and what is no ledger is read where it is asked.
        with mock.patch.multiple(ledgers_fetch, FETCH_GRACE_SECONDS=0, LEDGER_SECONDS=0.2), self.assertRaises(ledgers_fetch.NotDone):
            ledgers_fetch._bounded("tracker", lambda: hang.wait(20), waits=ledgers_fetch._Waits(0))
        self.assertEqual(ledgers_fetch._bounded("runs kept once", threading.current_thread, waits=ledgers_fetch._Waits(0)), threading.current_thread())

    def test_two_ledgers_that_find_the_store_away_wait_the_same_seconds(self):
        clock, waits, sleeping, asked = {"now": 0.0}, None, threading.Event(), threading.Event()

        def now():
            if threading.current_thread().name == "second":
                asked.set()                     # it has read the steps, and asks the clock on its way to the lock
            return clock["now"]

        def sleep(seconds):
            sleeping.set()
            # The other has read how many steps there were before this one ends: whenever it then gets the lock, it
            # finds this step taken. Not a guess at how long that takes (a busy machine took longer than 0.1 s).
            self.assertTrue(asked.wait(20), "the second ledger never asked")
            clock["now"] += seconds
        with mock.patch.object(ledgers_fetch, "_sleep", side_effect=sleep) as slept, mock.patch.object(ledgers_fetch, "_clock", side_effect=now):
            waits = ledgers_fetch._Waits(40)
            clock["now"], said = 10.0, []
            first = threading.Thread(target=lambda: said.append(waits.away(0.0)))
            first.start()
            self.assertTrue(sleeping.wait(5))
            second = threading.Thread(target=lambda: said.append(waits.away(5.0)), name="second")
            second.start()
            first.join(30), second.join(30)
            self.assertEqual((said, slept.call_count, waits.left, waits.lost), ([True, True], 1, 15, 25), "ten seconds of asking and one step, each counted once")
            self.assertTrue(waits.away(clock["now"]))
            self.assertFalse(waits.away(clock["now"]), "used up")
            none = ledgers_fetch._Waits(0)
            self.assertEqual((none.away(0.0), none.lost), (False, 0), "a fetch that does not wait keeps its own bounds")

    def test_the_store_s_word_for_a_complete_copy_is_no_command(self):
        calls, answer = self.broker({"runs": [self.page(["gh-1"], complete={"at": "##[error]x", "watermark": "::error::y", "months": MONTHS})]})
        self.assertIn("complete to comment ? at ?", self.waiting(answer)[3])

    def test_a_ledger_that_hangs_is_left_at_the_fetch_s_end(self):
        waits, hang = ledgers_fetch._Waits(150), threading.Event()
        self.addCleanup(hang.set)
        waits.lost = 1000.0
        waits.end = ledgers_fetch._clock() + 0.2
        with mock.patch.object(ledgers_fetch, "FETCH_GRACE_SECONDS", 0), self.assertRaises(ledgers_fetch.NotDone):
            ledgers_fetch._bounded("reviews", lambda: hang.wait(20), waits=waits)

    def test_what_a_503_says_is_printed_only_in_its_own_shape(self):
        for body in ({"store": "x ##[error]y", "pod": "::add-mask::z"}, {"store": ["a"], "pod": {"b": 1}}, {"error": "##[group]"}, None, {"store": "no_answer:A\n::error::"}):
            calls, answer = self.broker({"runs": [(503, body)] * 3})
            printed = self.waiting(answer, wait="0")[3]
            self.assertIn("store-503 ledger=runs why=unknown pod=none at=", printed)
            self.assertNotIn("##[", printed)

    def test_the_lines_the_store_refuses_are_waited_for_too(self):
        """Without them no ledger's copy counts, so a store away for just that read would cost every one."""
        complete = {"at": markers.iso(NOW), "watermark": 1, "months": MONTHS}
        away = (503, {"error": "unavailable", "store": "answered_503"})
        calls, answer = self.broker({"runs": [self.page(["gh-1"], complete=complete)], ledgerstore.REFUSED_LEDGER: [away, self.page([])]})
        said, kept, slept, printed = self.waiting(answer)
        self.assertEqual((slept, kept["ledgers"]["runs"]["complete"]["refused"]), ([ledgers_fetch.WAIT_STEP_SECONDS], []))

    def test_the_runs_are_waited_for_too(self):
        """2026-12-22 17:15 UTC: the broker restarted between the ledgers and the runs. The one 503 cost a Plan 1,722
        calls, it ran out of time, and no plan ran until GitHub's next hour."""
        complete = {"at": markers.iso(NOW), "watermark": 1, "months": MONTHS}
        run = {"id": 77, "name": "Work"}
        for away in (lambda: (503, {"error": "restarting"}), lambda: (_ for _ in ()).throw(OSError("connection refused"))):
            asks = []

            def answer(request, max_bytes=None, timeout=None):
                if not request.full_url.endswith("/v1/sessions/runs/read"):
                    asked = json.loads(request.data)
                    lines = [{"key": "gh-1", "body": "x run=77 -->"}] if asked.get("ledger") == "runs" else []
                    return 200, {"schema": 1, "lines": lines, "next": 1, "more": False, "check": {"complete": complete}}
                asks.append(1)
                if len(asks) <= 2:
                    return away()
                return 200, {"schema": 1, "repo": "control", "runs": [run], "jobs": {}, "next": 0, "more": False}

            said, kept, slept, printed = self.waiting(answer)
            self.assertEqual((said, slept), (0, [ledgers_fetch.WAIT_STEP_SECONDS] * 2))
            self.assertEqual(kept["runs"]["records"], [run], "from the store, so the run checks ask GitHub nothing")
            self.assertNotIn("were not fetched", printed)
            asks.clear()
            # A fetch told not to wait: one ask, and the ledgers are kept.
            said, kept, slept, printed = self.waiting(answer, wait="0")
            self.assertEqual((said, slept, len(asks), kept.get("runs")), (0, [], 1, None))
            self.assertIn("the runs kept once were not fetched", printed)

    def silent_for(self, seconds):
        """`waiting` on a run's own fetch (no LEDGERS_WAIT_SECONDS), with a broker that gives no answer for its first `seconds`."""
        page, asks = self.page(["gh-1"], complete={"at": markers.iso(NOW), "watermark": 1, "months": MONTHS}), []

        def answer(request, max_bytes=None, timeout=None):
            asks.append(1)
            if ledgers_fetch._clock() < seconds:
                raise OSError("connection refused")
            if "/ledger/read" not in request.full_url:
                return 200, {"schema": 1, "repo": "control", "runs": [], "jobs": {}, "next": 0, "more": False}
            return page
        return self.waiting(answer, wait="")

    def test_a_run_s_own_fetch_waits_for_a_broker_that_restarts(self):
        """2026-12-22 20:00 PT: away for about 70 s, 12 runs read whole ledgers from GitHub, about 450 calls each."""
        said, kept, slept, printed = self.silent_for(85)
        self.assertEqual((said, sum(slept)), (0, 90))
        self.assertIn("runs", kept["ledgers"])
        self.assertNotIn("was not fetched", printed)

    def test_a_run_s_own_fetch_ends_inside_its_step(self):
        said, kept, slept, printed = self.silent_for(10 ** 6)
        self.assertEqual((said, kept), (0, None), "GitHub, as before")
        self.assertEqual(sum(slept), ledgers_fetch.RUN_WAIT_SECONDS, "one wait, not one a ledger")
        self.assertLess(ledgers_fetch.RUN_MOST_SECONDS + ledgers_fetch.FETCH_REST_SECONDS + ledgers_fetch.FETCH_GRACE_SECONDS, 4 * 60, "the steps' four minutes")

    def slow_fetch(self, **given):
        """What is fetched of the Tracker when each page takes 50 s and it has five."""
        clock, page = {"now": 0.0}, iter([self.page([str(n)], more=n < 5, after=n) for n in range(1, 6)])

        def answer(request, max_bytes=None, timeout=None):
            if "/ledger/read" not in request.full_url:
                return 200, {"schema": 1, "repo": "control", "runs": [], "jobs": {}, "next": 0, "more": False}
            if json.loads(request.data)["ledger"] != "tracker":
                return 200, {"schema": 1, "lines": [], "next": 0, "more": False, "check": {"complete": None}}
            clock["now"] += 50
            if timeout is not None and timeout < 50:
                raise TimeoutError
            return next(page)
        with mock.patch.object(ledgers_fetch, "_clock", side_effect=lambda: clock["now"]), mock.patch.object(ledgers_fetch, "FETCH_AT_ONCE", 1), \
                mock.patch.object(ledgers_fetch, "_sleep", side_effect=lambda s: clock.__setitem__("now", clock["now"] + s)):
            return (self.run_fetch(answer, **given)[1] or {"ledgers": {}})["ledgers"]

    def test_a_scheduled_job_s_fetch_has_the_time_a_slow_store_needs(self):
        """2026-12-27 11:08 PT: the store restarted, the fetch ended after 195 s without 25 ledgers, and `experiments` could not go on."""
        self.assertNotIn("tracker", self.slow_fetch(wait=""))
        self.assertEqual([line["key"] for line in self.slow_fetch(wait="240", most="480")["tracker"]["lines"]], ["1", "2", "3", "4", "5"])

    def test_the_time_a_step_names_is_held_to_what_a_fetch_may_take(self):
        for given, seconds in ({}, ledgers_fetch.RUN_MOST_SECONDS), ({"LEDGERS_WAIT_SECONDS": "150"}, ledgers_fetch.FETCH_MOST_SECONDS), \
                ({"LEDGERS_MOST_SECONDS": "9999"}, ledgers_fetch.MOST_SECONDS), ({"LEDGERS_MOST_SECONDS": "5"}, ledgers_fetch.RUN_MOST_SECONDS), ({"LEDGERS_MOST_SECONDS": "x"}, ledgers_fetch.RUN_MOST_SECONDS):
            with mock.patch.object(ledgers_fetch.runtime, "env", side_effect=lambda name, default="", given=given: given.get(name, default)):
                self.assertEqual(ledgers_fetch.most_seconds(), seconds, given)
        with open(os.path.join(ROOT, ".github", "workflows", "schedule.yml"), encoding="utf-8") as handle:
            job = yaml.safe_load(handle)["jobs"]["ledgers"]
        step = next(s for s in job["steps"] if s.get("name") == "Fetch the ledgers")
        self.assertLess(int(step["env"]["LEDGERS_MOST_SECONDS"]) + ledgers_fetch.FETCH_REST_SECONDS + ledgers_fetch.FETCH_GRACE_SECONDS, step["timeout-minutes"] * 60)
        self.assertLess(step["timeout-minutes"] + 4, job["timeout-minutes"], "and what the other steps take")

    def test_a_page_too_large_is_never_waited_for(self):
        calls, answer = self.broker({"plan_cost": [(413, {"error": "answer_too_large"})] * 20})
        self.assertEqual(self.waiting(answer)[2], [])

    def test_a_broker_silent_past_the_wait_is_an_outage_and_waited_for_once(self):
        slept = []
        clock = {"now": 0.0}

        def silent(request, max_bytes=None, timeout=None):
            raise OSError("connection refused")

        with mock.patch.object(ledgers_fetch, "_sleep", side_effect=lambda s: (slept.append(s), clock.__setitem__("now", clock["now"] + s))), \
                mock.patch.object(ledgers_fetch, "_clock", side_effect=lambda: clock["now"]):
            said, kept = self.run_fetch(silent, wait="150")
        self.assertEqual((said, kept), (0, None), "Plan reads from GitHub, as before")
        self.assertLessEqual(sum(slept), 150)
        self.assertEqual(len(slept), 150 // ledgers_fetch.WAIT_STEP_SECONDS, "one wait, not one a ledger")
        slept.clear()
        with mock.patch.object(ledgers_fetch, "_sleep", side_effect=slept.append):
            self.assertEqual(self.run_fetch(silent), (0, None))
        self.assertEqual(slept, [], "a fetch told not to wait")
        with mock.patch.object(ledgers_fetch.runtime, "env", side_effect=lambda name, default="": {"LEDGERS_WAIT_SECONDS": "9999"}.get(name, default)):
            self.assertEqual(ledgers_fetch.wait_seconds(), ledgers_fetch.MAX_WAIT_SECONDS)

    def test_no_broker_no_ask(self):
        calls, answer = self.broker({})
        said, kept = self.run_fetch(answer, source="github-secrets")
        self.assertEqual((said, kept, calls), (0, None, []))

    def test_plan_reads_the_file_by_ledger(self):
        import plan as plan_script
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "ledgers.json")
            with open(path, "w", encoding="ascii") as handle:
                json.dump({"schema": 2, "ledgers": {"runs": {"schema": 1}, "reviews": {"schema": 1}, "x": 1}}, handle)
            self.assertEqual(sorted(plan_script.ledgers_inputs(path)), ["reviews", "runs"])
            with open(path, "w", encoding="ascii") as handle:
                json.dump({"schema": 1, "ledger": "runs", "lines": []}, handle)
            self.assertIsNone(plan_script.ledgers_inputs(path), "slice 1b's file is not this one")
        self.assertIsNone(plan_script.ledgers_inputs(""))


class Refused(Base):
    """ticket 1276: the store refuses one line (its screen); the copy is
    complete without it, and lists it."""

    def setUp(self):
        super().setUp()
        self.screened = self.older[1]
        self.entry = {"id": 9002, "issue": RUNS_ISSUE, "month": MONTHS[0], "at": self.screened["created_at"], "why": "screened"}
        self.path = f"repos/acme/{CONTROL}/issues/comments/9002"
        self.gh.searches = {self.path: self.screened}
        self.ones = []
        real = self.gh.get
        self.gh.get = lambda path, **query: self.ones.append(path) or real(path, **query)

    def store(self, refused=None):
        """The store's copy up to 9003 without 9002 (refused), which the copy lists."""
        doc = document(self.older + [self.newer], 9003)
        doc["lines"] = [l for l in doc["lines"] if l["comment_id"] != 9002]
        doc["complete"]["refused"] = [dict(self.entry)] if refused is None else refused
        return doc

    def resolve(self, store):
        return ledgerread.resolve_refused(store, lambda cid: ledgerread.one_comment(self.gh, fx.cfg(), cid))

    def test_the_line_is_read_alone_from_github_and_the_copy_used(self):
        store = self.store()
        self.assertEqual(self.resolve(store), 1)
        self.assertEqual(self.resolve(store), 0, "once a process")
        clock = plancost.Clock(self.gh)
        p = self.plan(store, clock=clock)
        self.assertEqual(self.work(p)["attempt"], 4, "three starts: two from the store, the refused one from GitHub by its id")
        self.assertEqual(self.ones, [self.path], "one call for the refused line")
        runs = [r for r in self.reads if r[0] == RUNS_ISSUE]
        self.assertEqual(len(runs), 1)
        self.assertIsNotNone(runs[0][1], "the issue's tail only, not the whole ledger")
        self.assertEqual((clock.ledger_reads["runs"]["source"], clock.ledger_reads["runs"]["refused"]), ("store", 1))
        self.assertFalse([w for w in p["warnings"] if "Runs ledger" in w])

    def test_the_same_plan_as_from_github(self):
        store = self.store()
        self.resolve(store)
        self.assertEqual(self.plan(store)["actions"], self.plan(None)["actions"])

    def test_a_refused_line_not_read_is_never_trusted_silently(self):
        Fallback.assert_github(self, self.store(), "a line the store refuses was not read from GitHub (comment 9002)", "refused_line")

    def test_githubs_error_is_the_whole_ledger_and_asked_once(self):
        store = self.store()
        calls = []

        def broken(cid):
            calls.append(cid)
            raise RuntimeError("GitHub is down")

        ledgerread.resolve_refused(store, broken)
        ledgerread.resolve_refused(store, broken)
        self.assertEqual(calls, [9002], "not asked again in the process")
        Fallback.assert_github(self, store, "comment 9002", "refused_line")

    def test_another_comment_in_its_place_is_not_taken(self):
        self.gh.searches = {self.path: dict(self.screened, id=9001)}
        store = self.store()
        self.resolve(store)
        Fallback.assert_github(self, store, "comment 9002", "refused_line")

    def test_a_comment_deleted_since_is_absent_from_both(self):
        store = self.store()
        ledgerread.resolve_refused(store, lambda cid: None)
        found, info = ledgerread.read(store, [{"number": RUNS_ISSUE}], lambda number, since: self.gh.comments("acme", CONTROL, number, since=since), NOW, 10)
        self.assertEqual(info["source"], "store")
        self.assertNotIn(9002, [c["id"] for c in found])

    def test_a_refused_line_of_other_months_or_newer_than_the_copy_costs_nothing(self):
        store = self.store([dict(self.entry, id=8000, month="2026-08"), dict(self.entry, id=9500)])
        self.assertEqual(self.resolve(store), 0)
        found, info = ledgerread.read(store, [{"number": RUNS_ISSUE}], lambda number, since: [], NOW, 10)
        self.assertEqual((info["source"], info.get("refused")), ("store", None))

    def test_a_list_the_fetch_step_could_not_read(self):
        Fallback.assert_github(self, self.store(refused=None) | {"complete": dict(self.store()["complete"], refused=None)},
                               "list of the lines it refuses was not fetched", "refused_unknown")

    def test_the_status_feeds_reader_reads_it_by_id_too(self):
        from agentlib import runtime
        store = self.store()
        with mock.patch.object(runtime, "now", return_value=NOW):
            found, info = ledgerread.comments(self.gh, fx.cfg(), "Runs", NOW, {"runs": store})
        self.assertEqual(info["source"], "store")
        self.assertEqual([c["id"] for c in found], [9001, 9002, 9003])
        self.assertEqual(self.ones, [self.path])

    def test_plan_reads_each_refused_line_into_the_file_it_hands_the_planner(self):
        import plan as plan_script
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "ledgers.json")
            with open(path, "w", encoding="ascii") as handle:
                json.dump({"schema": 2, "ledgers": {"runs": self.store()}}, handle)
            found = plan_script.ledgers_inputs(path, self.gh, fx.cfg())
        self.assertIn(9002, [l["comment_id"] for l in found["runs"]["lines"]])
        self.assertEqual(found["runs"]["complete"]["refused"][0]["read"], "github")


class ReviewsAndAccounts(unittest.TestCase):
    """Slice 2: the Reviews and Accounts ledgers read from the store the same way."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def test_a_verdict_from_the_store_and_one_from_githubs_tail(self):
        older = dict(fx.ledger("app", 7, fx.SHA, "approve", "low"), id=9101, created_at=markers.iso(NOW - timedelta(hours=3)),
                     issue_url="https://api.github.com/repos/acme/control/issues/2")
        newer = dict(fx.ledger("app", 8, fx.SHA2, "approve", "low"), id=9102, created_at=markers.iso(NOW - timedelta(minutes=2)),
                     issue_url="https://api.github.com/repos/acme/control/issues/2")
        self.gh.state_issue("Reviews", 2, [older, newer])
        store = dict(document([older], 9101), ledger="reviews")
        made = planner._Planner(fx.cfg(), self.gh, NOW, 2, ())
        made.ledgers_store, made.clock = {"reviews": store}, plancost.Clock(self.gh)
        made.load_ledgers()
        self.assertEqual(sorted(e.issue for e in made.review_lines), [7, 8], "the store's verdict and the newer one from GitHub")
        self.assertEqual((made.clock.ledger_reads["reviews"]["source"], made.clock.ledger_reads["reviews"]["lines"]), ("store", 1))
        self.assertEqual(made.clock.ledger_reads["runs"]["why_code"], "not_fetched", "each ledger on its own")

    def test_the_accounts_ledger_over_its_window_and_a_stale_copy_falls_back_alone(self):
        usage = "account 1 usage window=seven_day utilization=0.4100 resets=2026-12-04T00:00:00Z run=4700"
        old = {"id": 9201, "body": usage, "user": {"login": fx.ACTIONS_BOT}, "created_at": markers.iso(NOW - timedelta(days=10)),
               "issue_url": "https://api.github.com/repos/acme/control/issues/4"}
        recent = dict(old, id=9202, created_at=markers.iso(NOW - timedelta(days=1)))
        self.gh.state_issue("Accounts", 4, [old, recent])
        lines = ledgerstore.mirror_lines([recent], {4: f"Accounts {MONTHS[0]}"})
        store = {"schema": 1, "ledger": "accounts", "months": MONTHS, "lines": [dict(l, seq=1) for l in lines],
                 "complete": {"at": markers.iso(NOW - timedelta(minutes=5)), "watermark": 9202, "months": MONTHS}}
        found, info = ledgerread.read(store, [{"number": 4}], lambda number, since: self.gh.comments("acme", "control", number, since=since), NOW, 10,
                                      ledger="accounts", since=NOW - timedelta(days=8))
        self.assertEqual([c["id"] for c in found], [9202], "only the window's lines")
        self.assertEqual(info["source"], "store")
        stale = dict(store, complete=dict(store["complete"], at=markers.iso(NOW - timedelta(hours=25))))
        self.assertEqual(ledgerread.read(stale, [{"number": 4}], lambda n, s: [], NOW, 10, ledger="accounts", since=NOW - timedelta(days=8))[1]["why_code"],
                         "stale_copy")
        self.assertEqual(ledgerread.read(store, [{"number": 4}], lambda n, s: [], NOW, 10, ledger="reviews")[1]["why_code"], "bad_file",
                         "one ledger's part is not another's")

    def test_the_cost_line_says_each_ledger(self):
        cost = plancost.with_ledgers(plancost.snapshot("ok", 1.0, 1, 0, 0.0, {}),
                                     {"runs": {"source": "store", "lines": 5, "tail": 1, "tail_calls": 1, "saved": 3},
                                      "reviews": {"source": "github", "why": "x", "why_code": "stale_copy", "lines": 9},
                                      "accounts": {"source": "store", "lines": 2, "tail": 0, "tail_calls": 1, "saved": 4}})
        line_text = plancost.ledger_line(cost)
        for field in ("runs_from=store", "reviews_from=github", "reviews_why=stale_copy", "accounts_from=store", "accounts_saved=4"):
            self.assertIn(field, line_text)
        (entry,) = plancost.entries([{"user": {"login": fx.ACTIONS_BOT}, "body": line_text}], fx.ACTIONS_BOT)
        self.assertEqual((entry["runs"]["saved"], entry["reviews"]["why_code"], entry["accounts"]["from"]), (3, "stale_copy", "store"))
        words = plancost.summary_lines(cost)
        self.assertTrue(any(w.startswith("Reviews ledger: from GitHub") for w in words))
        self.assertTrue(any(w.startswith("Accounts ledger: from the session store") for w in words))


class TheRest(unittest.TestCase):
    """Slice 3: every ledger Plan reads goes store-first; an unchanged issue's
    tail costs no call; the pace's Plan cost lines and the status feed's Runs
    and Reviews too; the cost line says the other ledgers together."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def test_every_ledger_plan_reads_goes_through_the_store(self):
        made = planner._Planner(fx.cfg(), self.gh, NOW, 2, ())
        made.ledgers_store, made.clock = {}, plancost.Clock(self.gh)
        made.load_ledgers()
        read = set(made.clock.ledger_reads)
        for name in ("runs", "reviews", "accounts", "lead", "plane", "ghost_tickets", "choices", "triage", "lanes", "split", "grants", "messages"):
            self.assertIn(name, read, name)
        self.assertTrue(all(info["source"] == "github" and info["why_code"] == "not_fetched" for info in made.clock.ledger_reads.values()))

    def test_an_issue_unchanged_since_the_copy_costs_no_tail_call(self):
        older = line(fx.started("app", 7), 9001, NOW - timedelta(hours=3))
        calls = []
        found, info = ledgerread.read(document([older], 9001), [{"number": RUNS_ISSUE, "updated_at": markers.iso(NOW - timedelta(hours=4))}],
                                      lambda number, since: calls.append(number) or [], NOW, 10)
        self.assertEqual((calls, info["tail_calls"], [c["id"] for c in found]), ([], 0, [9001]))

    def test_the_pace_reads_the_plan_cost_ledger_store_first(self):
        import plan as plan_script
        body = "<!-- agent-plan-cost run=5 at=20261127T194500Z outcome=ok seconds=1.0 calls=1 rest=1 graphql=0 github_s=0.0 -->"
        comment = {"id": 9601, "body": body, "user": {"login": fx.ACTIONS_BOT}, "created_at": markers.iso(NOW - timedelta(minutes=15)),
                   "issue_url": "https://api.github.com/repos/acme/control/issues/7"}
        self.gh.state_issue("Plan cost", 7, [comment])
        part = dict(document([comment], 9601), ledger="plan_cost")
        part["lines"][0]["month"] = MONTHS[0]
        clock = plancost.Clock(self.gh)
        with mock.patch.object(plan_script.runtime, "now", return_value=NOW):
            found = plan_script.plan_cost_comments(fx.cfg(), self.gh, clock, NOW, {"plan_cost": part})
        self.assertEqual([c["id"] for c in found], [9601])
        self.assertEqual(clock.ledger_reads["plan_cost"]["source"], "store")

    def test_a_reader_outside_plan_falls_back_with_its_code(self):
        said = []
        found, info = ledgerread.comments(self.gh, fx.cfg(), "Runs", NOW, {"runs": {"schema": 7}}, warn=said.append)
        self.assertEqual((found, info["why_code"]), ([], "bad_file"))
        self.assertTrue(said and "(bad_file)" in said[0])
        found, info = ledgerread.comments(self.gh, fx.cfg(), "Runs", NOW, None, warn=said.append)
        self.assertEqual((info["why_code"], len(said)), ("not_fetched", 1), "no file: GitHub, quietly")

    def test_the_cost_line_says_the_other_ledgers_together(self):
        cost = plancost.with_ledgers(plancost.snapshot("ok", 1.0, 1, 0, 0.0, {}),
                                     {"runs": {"source": "store", "lines": 5, "tail": 1, "tail_calls": 1, "saved": 3},
                                      "lead": {"source": "store", "lines": 4, "tail": 0, "tail_calls": 0, "saved": 2},
                                      "choices": {"source": "github", "why_code": "stale_copy", "why": "x", "lines": 1},
                                      "grants": {"source": "github", "why_code": "not_fetched", "why": "x", "lines": 0}})
        line_text = plancost.ledger_line(cost)
        self.assertIn("ledgers_store=1 ledgers_github=2 ledgers_saved=2 ledgers_why=choices:stale_copy", line_text)
        (entry,) = plancost.entries([{"user": {"login": fx.ACTIONS_BOT}, "body": line_text}], fx.ACTIONS_BOT)
        self.assertEqual(entry["other_ledgers"], {"store": 1, "github": 2, "saved": 2, "why": {"choices": "stale_copy"}})
        self.assertTrue(any(w.startswith("Other ledgers: 1 from the session store, 2 from GitHub; 2 GitHub call(s) saved (choices stale_copy)")
                            for w in plancost.summary_lines(cost)))


class Readers(unittest.TestCase):
    """Slice 4: a script in a job that holds a GitHub token (the start check,
    the doctor, the retro) takes the file its own run's `ledgers` job handed
    it, and then every ledger it reads is store-first; another run's file,
    or none, is GitHub's, never a failed run."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.older = [line(fx.started("app", 7), 9001, NOW - timedelta(hours=3))]
        self.gh.run_ledger(*self.older)
        self.addCleanup(setattr, ledgerread_runtime(), "STORE_LEDGERS", None)

    def write(self, directory, run=4242, job="ledgers"):
        path = os.path.join(directory, "ledgers.json")
        with open(path, "w", encoding="ascii") as handle:
            json.dump({"schema": 2, "run": run, "job": job, "ledgers": {"runs": document(self.older, 9001)}}, handle)
        return path

    def test_its_own_runs_file_makes_every_read_store_first(self):
        from agentlib import runtime
        said = []
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(ledgerread.use_file(self.write(directory), 4242, say=said.append), "fetched")
        self.assertIsNotNone(runtime.STORE_LEDGERS)
        reads = []
        real = self.gh.comments
        self.gh.comments = lambda owner, name, number, since=None: reads.append(since) or real(owner, name, number, since=since)
        with mock.patch.object(runtime, "now", return_value=NOW):
            found = runtime.ledger_comments(self.gh, fx.cfg(), "Runs", NOW)
        self.assertEqual([c["id"] for c in found], [9001])
        self.assertTrue(all(since is not None for since in reads), "only GitHub's tail, never the whole ledger")

    def test_another_runs_or_jobs_file_is_refused_with_its_code(self):
        from agentlib import runtime
        said = []
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(ledgerread.use_file(self.write(directory, run=1), 4242, say=said.append), "bad_file")
            self.assertEqual(ledgerread.use_file(self.write(directory, job="prepare"), 4242, say=said.append), "bad_file")
        self.assertIsNone(runtime.STORE_LEDGERS)
        self.assertTrue(all("(bad_file)" in w for w in said))

    def test_no_file_is_github_quietly(self):
        from agentlib import runtime
        said = []
        self.assertEqual(ledgerread.use_file("", 4242, say=said.append), "not_fetched")
        self.assertEqual(ledgerread.use_file("/nonexistent/ledgers.json", 4242, say=said.append), "not_fetched")
        # No file at all, and a ledger the configuration writes to the store: said, whoever reads it next and however.
        ledgerread.say_missing(types.SimpleNamespace(ledger_sources={"acts": "github"}), "not_fetched", said.append)
        ledgerread.say_missing(types.SimpleNamespace(ledger_sources={"github_spend": "dual"}), "fetched", said.append)
        self.assertEqual((said, runtime.STORE_LEDGERS), ([], None))
        ledgerread.say_missing(types.SimpleNamespace(ledger_sources={"github_spend": "dual", "acts": "github"}), "not_fetched", said.append)
        self.assertRegex("\n".join(said), r"\A::warning::.*not_fetched.* github_spend may have[^\n]*\Z")

    def test_what_this_process_has_no_copy_of(self):
        from agentlib import runtime
        cfg = types.SimpleNamespace(ledger_sources={"grants": "dual", "runs": "store", "acts": "github", "github_spend": "store"})
        with mock.patch.object(runtime, "STORE_LEDGERS", None):
            self.assertEqual(ledgerread.lost(cfg), ["grants", "runs"], "GitHub's own, and one no fetch carries, are not missed")
        with mock.patch.object(runtime, "STORE_LEDGERS", {"runs": {}}):
            self.assertEqual(ledgerread.lost(cfg), ["grants"])
        self.assertEqual(ledgerread.lost(types.SimpleNamespace()), [])

    @mock.patch.dict(ledgerstore.QUIET_DAYS, clear=True)
    def test_the_fetch_names_its_run_and_job_and_reports_its_hash(self):
        outputs = {}
        cfg = mock.Mock(accounts_source="broker", org="acme", control_repo="control")
        env = {"AGENT_BROKER_URL": "http://broker:8080", "GITHUB_REPOSITORY": "acme/control", "GITHUB_RUN_ID": "4242", "GITHUB_JOB": "ledgers"}
        calls = []

        def answer(request, max_bytes=None, timeout=None):
            calls.append(json.loads(request.data)["ledger"])
            return 200, {"schema": 1, "lines": [], "next": 0, "more": False, "check": {"complete": None}}

        with tempfile.TemporaryDirectory() as directory, mock.patch.object(ledgers_fetch.config, "load", return_value=cfg), \
                mock.patch.object(ledgers_fetch.runtime, "env", side_effect=lambda name, default="": env.get(name, default)), \
                mock.patch.object(ledgers_fetch.runtime, "now", return_value=NOW), \
                mock.patch.object(ledgers_fetch.runtime, "set_output", side_effect=lambda name, value: outputs.__setitem__(name, value)), \
                mock.patch.object(ledgers_fetch.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(ledgers_fetch.brokerclient, "answer", side_effect=answer):
            path = os.path.join(directory, "ledgers", "ledgers.json")
            self.assertEqual(ledgers_fetch.main(["fetch", path, "--only", "runs"]), 0)
            with open(path, "rb") as handle:
                raw = handle.read()
        kept = json.loads(raw)
        self.assertEqual((kept["run"], kept["job"], sorted(kept["ledgers"]), calls), (4242, "ledgers", ["runs"], ["runs", ledgerstore.REFUSED_LEDGER]),
                         "the lines the store refuses read last")
        import hashlib
        self.assertEqual(outputs["out_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertRegex(outputs["suffix"], r"^[0-9a-f]{16}$")


def ledgerread_runtime():
    from agentlib import runtime
    return runtime


if __name__ == "__main__":
    unittest.main()
