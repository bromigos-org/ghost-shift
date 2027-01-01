"""Where each stretch of a ledger was written, and what a reader takes
(ticket 4555; agentlib/ledgersource.py, agentlib/ledgerread.py `read`).

What these tests hold:

  * Intervals are read strictly: all GitHub's without any, refused when out
    of shape, and refused for a ledger whose readers decide on edits
    (`Intervals`).
  * A reader takes a copied comment from a `github` or `dual` interval and a
    direct line from a `dual` or `store` one; in `dual` a comment and the
    direct line keyed from its id (a dual writer's, or the tick's shadow) are
    one line, the comment; no comment's text is read for this (`Union`).
  * Plan's read: nothing changes while a ledger is all GitHub's, even with
    direct lines in the file; after a cutover the direct lines are read and
    GitHub is asked for no tail; a rollback and a second cutover neither lose
    nor double a line (`Read`).

No network: the tail is a fake."""

from __future__ import annotations

import os
import random
import sys
import unittest
from datetime import timedelta
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import ledgerdirect, ledgerread, ledgersource, ledgerstore, markers  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402

from datetime import datetime, timezone  # noqa: E402

NOW = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
MONTHS = ledgerstore.months_back(NOW, 2)
ISSUE = 3
KEY = "st-" + "a" * 32
OTHER = "st-" + "b" * 32
SHADOW = "st-" + "c" * 32


def at(minutes_ago: int) -> str:
    return markers.iso(NOW - timedelta(minutes=minutes_ago))


def copy(cid: int, minutes_ago: int, body: str = "<!-- agent-run kind=start repo=app issue=7 run=11 -->\nstarted") -> dict:
    return {"key": f"gh-{cid}", "comment_id": cid, "body": body, "author": ACTIONS_BOT, "at": at(minutes_ago), "mirror_issue": ISSUE,
            "month": MONTHS[0], "writer": {"workflow": "sessions-tick.yml", "run": 5}}


def direct(key: str, seq: int, minutes_ago: int, body: str = "<!-- agent-run kind=start repo=app issue=8 run=12 -->\nstarted") -> dict:
    return {"seq": seq, "key": key, "comment_id": 10 ** 15 + seq, "body": body, "author": ACTIONS_BOT, "at": at(minutes_ago), "mirror_issue": None,
            "month": MONTHS[0], "writer": {"workflow": "work.yml", "run": 12}, "direct": True}


def spans(*parts) -> list:
    """[(source, minutes ago it began)...], oldest first."""
    out = []
    for i, (source, began) in enumerate(parts):
        out.append({"source": source, "from": None if i == 0 else at(began), "to": None})
        if i:
            out[i - 1]["to"] = at(began)
    return out


def part(lines, watermark, sources=None, ledger="runs"):
    doc = {"schema": 1, "ledger": ledger, "months": MONTHS, "lines": lines,
           "complete": {"at": at(5), "watermark": watermark, "months": MONTHS}}
    if sources is not None:
        doc["sources"] = sources
    return doc


class Tail:
    def __init__(self, comments=()):
        self.comments, self.calls = list(comments), []

    def __call__(self, number, since):
        self.calls.append((number, since))
        return [c for c in self.comments if c["created_at"] >= since]


def comment(cid: int, minutes_ago: int, body: str = "<!-- agent-run kind=start repo=app issue=9 run=13 -->\nstarted") -> dict:
    return {"id": cid, "body": body, "user": {"login": ACTIONS_BOT}, "created_at": at(minutes_ago), "updated_at": at(minutes_ago),
            "issue_url": f"/issues/{ISSUE}"}


ISSUES = [{"number": ISSUE, "title": f"Runs {MONTHS[0]}", "updated_at": at(0)}]


class Intervals(unittest.TestCase):
    def test_none_is_all_github(self):
        self.assertEqual(ledgersource.intervals({"ledger": "runs"}), ledgersource.ALL_GITHUB)

    def test_well_formed(self):
        got = ledgersource.intervals({"ledger": "runs", "sources": spans(("github", 0), ("dual", 60), ("store", 30))})
        self.assertEqual([s["source"] for s in got], ["github", "dual", "store"])

    def test_out_of_shape_is_refused(self):
        good = spans(("github", 0), ("store", 30))
        cases = {
            "unknown source": [dict(good[0], source="lab"), good[1]],
            "a first with a start": [dict(good[0], **{"from": at(90)}), good[1]],
            "a last with an end": [good[0], dict(good[1], to=at(1))],
            "a gap": [good[0], dict(good[1], **{"from": at(20)})],
            "backwards": [dict(good[0], to=at(10)), dict(good[1], **{"from": at(10), "to": at(20)}), {"source": "github", "from": at(20), "to": None}],
            "not a stamp": [dict(good[0], to="yesterday"), dict(good[1], **{"from": "yesterday"})],
            "another key": [dict(good[0], why="x"), good[1]],
            "empty": [],
        }
        for label, value in cases.items():
            self.assertIsNone(ledgersource.intervals({"ledger": "runs", "sources": value}), label)
        self.assertIsNone(ledgersource.intervals({"ledger": "runs", "sources": "github"}))

    def test_what_the_fetch_leaves_out_changes_no_readers_answer(self):
        """`needed` against `union`, over ledgers that moved there and back, with shadow lines, twins and lost answers."""
        rng, left_out = random.Random(4555), 0
        for _ in range(300):
            began = sorted(rng.sample(range(60, 9 * 1440), 3), reverse=True)
            sources = spans(("github", None), *((rng.choice(ledgersource.SOURCES), minutes) for minutes in began))
            lines = []
            for cid in rng.sample(range(1, 500), 40):
                minutes, text = rng.choice([rng.randrange(1, 10 * 1440), max(1, rng.choice(began) + rng.randrange(-45, 45))]), rng.choice("abc")
                body = f"<!-- agent-run kind=start run={text} -->"
                if rng.random() < 0.8:
                    lines.append({"key": f"gh-{cid}", "comment_id": cid, "at": at(minutes), "body": body, "author": ACTIONS_BOT})
                if rng.random() < 0.8:
                    key = ledgerdirect.direct_key(cid) if rng.random() < 0.7 else f"st-{cid:032d}"
                    lines.append({"key": key, "direct": True, "at": at(max(0, minutes - rng.randrange(0, 3))), "body": body, "author": ACTIONS_BOT})
            checked = ledgersource.intervals({"ledger": "runs", "sources": sources})
            kept = ledgersource.needed(lines, checked)
            left_out += len(lines) - len(kept)
            self.assertEqual(ledgersource.union(kept, checked), ledgersource.union(lines, checked))
        self.assertGreater(left_out, 300)

    def test_a_ledger_nobody_knows_never_leaves_github(self):
        moved = spans(("github", 0), ("dual", 30))
        self.assertIsNone(ledgersource.intervals({"ledger": "nothing", "sources": moved}))
        self.assertIsNotNone(ledgersource.intervals({"ledger": "grants", "sources": moved}), "whether it may be the store's is the store's to know")
        self.assertEqual(ledgersource.intervals({"ledger": "grants", "sources": spans(("github", 0))}), ledgersource.ALL_GITHUB)


class Union(unittest.TestCase):
    def test_each_line_by_the_interval_it_was_written_in(self):
        sources = ledgersource.intervals({"ledger": "runs", "sources": spans(("github", 0), ("store", 30))})
        old_copy, shadow, new_direct, late_copy = copy(1, 60), direct(SHADOW, 1, 60), direct(KEY, 2, 10), copy(2, 10)
        self.assertEqual(ledgersource.union([old_copy, shadow, new_direct, late_copy], sources), [old_copy, new_direct])

    def test_dual_is_one_line(self):
        # A dual writer posts its comment, then the direct line keyed from it: one line, the comment.
        from agentlib import ledgerdirect
        sources = ledgersource.intervals({"ledger": "runs", "sources": spans(("github", 0), ("dual", 30))})
        posted, unbound = copy(2, 10), copy(3, 9)
        mine = direct(ledgerdirect.direct_key(2), 2, 10)
        alone = direct(KEY, 3, 8)              # its comment could not be posted: a line of its own
        self.assertEqual(ledgersource.union([posted, unbound, mine, alone], sources), [posted, unbound, alone])

    def test_a_comment_and_its_direct_line_are_one_line_whatever_the_comments_time(self):
        from agentlib import ledgerdirect
        sources = ledgersource.intervals({"ledger": "runs", "sources": spans(("github", 0), ("dual", 30))})
        early = copy(2, 31)                    # GitHub stamped it a moment before the dual interval began
        mine = direct(ledgerdirect.direct_key(2), 2, 30)
        self.assertEqual(ledgersource.union([early, mine], sources), [early])

    def test_a_twin_the_reader_does_not_take_leaves_the_comment(self):
        from agentlib import ledgerdirect
        sources = ledgersource.intervals({"ledger": "runs", "sources": spans(("github", 0), ("dual", 30))})
        named = copy(2, 60)
        shadow = direct(ledgerdirect.direct_key(2), 2, 60)      # written while the ledger was GitHub's: never taken
        self.assertEqual(ledgersource.union([named, shadow], sources), [named])

    def test_an_impossible_moment_is_no_interval(self):
        good = spans(("github", 0), ("store", 30))
        self.assertIsNone(ledgersource.intervals({"ledger": "runs", "sources": [dict(good[0], to="2026-02-30T00:00:00Z"),
                                                                                 dict(good[1], **{"from": "2026-02-30T00:00:00Z"})]}))

    def test_the_ticks_shadow_line_beside_its_comment_is_one_line(self):
        # Astra on slice b: the tick still writes its comment and that comment's shadow line; in `dual` both were taken.
        from agentlib import ledgerdirect
        sources = ledgersource.intervals({"ledger": "plan_cost", "sources": spans(("github", 0), ("dual", 30))})
        body = "<!-- agent-plan-cost run=12 outcome=ok -->"
        comment_copy = copy(101, 10, body)
        shadow = dict(direct(ledgerdirect.direct_key(101), 2, 10, body), writer={"workflow": "tick.yml", "run": 12})
        self.assertEqual(ledgersource.union([comment_copy, shadow], sources), [comment_copy])

    def test_a_line_keyed_from_a_comment_in_a_store_stretch_is_its_own(self):
        # No comment is written in a store stretch: a line keyed so there is no comment's twin.
        from agentlib import ledgerdirect
        sources = ledgersource.intervals({"ledger": "runs", "sources": spans(("github", 0), ("store", 30))})
        c = copy(101, 60)
        d = direct(ledgerdirect.direct_key(101), 2, 10)
        self.assertEqual(ledgersource.union([c, d], sources), [c, d])

    def test_no_comment_text_is_read_for_this(self):
        sources = ledgersource.intervals({"ledger": "runs", "sources": spans(("github", 0), ("dual", 30))})
        c = copy(2, 10, f"<!-- agent-run kind=start run=12 st={KEY} -->\nstarted")
        d = direct(KEY, 2, 9)
        self.assertEqual(ledgersource.union([c, d], sources), [c, d], "a comment naming a key is no twin: only its id is")

@mock.patch.dict("agentlib.ledgerread.AWAY")       # what a ledger missed here is for no later test
class Read(unittest.TestCase):
    def read(self, doc, tail):
        return ledgerread.read(doc, ISSUES, tail, NOW, 10, ledger="runs")

    def test_all_github_ignores_direct_lines(self):
        lines = [copy(1, 60), copy(2, 50)]
        plain, _ = self.read(part(lines, 2), Tail([comment(3, 2)]))
        with_shadow, info = self.read(part(lines + [direct(SHADOW, 1, 50)], 2), Tail([comment(3, 2)]))
        self.assertEqual(plain, with_shadow)
        self.assertEqual([c["id"] for c in with_shadow], [1, 2, 3])
        self.assertNotIn("direct", info)

    def test_after_a_cutover_the_store_alone_and_no_tail(self):
        # The ledger is the store's alone from 75 minutes ago, and its copy (5 minutes ago, complete to comment 2) was made
        # after: it holds every comment there was. A comment GitHub shows since then was written in the store interval.
        tail = Tail([comment(3, 72)])
        got, info = self.read(part([copy(1, 90), copy(2, 80), direct(KEY, 5, 20)], 2, spans(("github", 0), ("store", 75))), tail)
        self.assertEqual([c["id"] for c in got], [1, 2, 10 ** 15 + 5])
        self.assertEqual(tail.calls, [], "the ledger is the store's alone since before the tail: no call")
        self.assertEqual(info["direct"], 1)
        self.assertEqual(info["tail_calls"], 0)

    def test_comments_written_before_the_cutover_still_come_from_the_tail(self):
        # The copy (5 minutes ago) is complete only to comment 2; the cutover (10 minutes ago) was less than
        # TAIL_SKEW: comment 3, written just before the cutover, is read from GitHub's tail.
        tail = Tail([comment(3, 12)])
        got, _ = self.read(part([copy(1, 90), copy(2, 80), direct(KEY, 5, 2)], 2, spans(("github", 0), ("store", 10))), tail)
        self.assertEqual([c["id"] for c in got], [1, 2, 3, 10 ** 15 + 5])
        self.assertEqual(len(tail.calls), 1)

    def test_an_old_cutover_costs_no_call_even_if_github_shows_a_comment(self):
        tail = Tail([comment(3, 2)])
        got, _ = self.read(part([copy(1, 90), copy(2, 80), direct(KEY, 5, 20)], 2, spans(("github", 0), ("store", 60))), tail)
        self.assertEqual(([c["id"] for c in got], tail.calls), ([1, 2, 10 ** 15 + 5], []))

    def test_a_late_comment_in_a_store_interval_is_not_a_line(self):
        tail = Tail([comment(3, 12), comment(4, 3)])
        got, _ = self.read(part([copy(1, 90), copy(2, 80)], 2, spans(("github", 0), ("store", 10))), tail)
        self.assertEqual([c["id"] for c in got], [1, 2, 3])

    def test_dual_counts_a_line_once_from_the_tail_too(self):
        from agentlib import ledgerdirect
        got, _ = self.read(part([copy(1, 90), copy(2, 80), direct(ledgerdirect.direct_key(3), 5, 9)], 2, spans(("github", 0), ("dual", 30))),
                           Tail([comment(3, 10), comment(4, 5)]))
        self.assertEqual([c["id"] for c in got], [1, 2, 3, 4])

    def test_a_tail_comment_and_its_shadow_line_are_one_line(self):
        from agentlib import ledgerdirect
        body = "<!-- agent-run kind=start repo=app issue=9 run=13 -->\nstarted"
        shadow = dict(direct(ledgerdirect.direct_key(3), 5, 5, body), writer={"workflow": "tick.yml", "run": 13})
        got, _ = self.read(part([copy(1, 90), copy(2, 80), shadow], 2, spans(("github", 0), ("dual", 30))), Tail([comment(3, 5, body)]))
        self.assertEqual([c["id"] for c in got], [1, 2, 3], "the comment from GitHub's tail, not its shadow too")

    def test_a_refused_line_of_a_store_stretch_is_not_needed(self):
        doc = part([copy(1, 90), dict(copy(2, 15), **{"from": "github"}), direct(KEY, 5, 10)], 2, spans(("github", 0), ("store", 30)))
        doc["complete"]["refused"] = [{"id": 2, "month": MONTHS[0], "at": at(15), "read": "github"}]
        got, info = self.read(doc, Tail())
        self.assertEqual(got and [c["id"] for c in got], [1, 10 ** 15 + 5], info)

    def test_a_twin_whose_comment_is_not_in_view_is_the_line(self):
        from agentlib import ledgerdirect
        twin = direct(ledgerdirect.direct_key(3), 5, 5)
        got, _ = self.read(part([copy(1, 90), copy(2, 80), twin], 2, spans(("github", 0), ("dual", 30))), Tail())
        self.assertEqual([c["id"] for c in got], [1, 2, 10 ** 15 + 5])

    def test_a_comment_and_its_twin_across_the_windows_edge_are_one_line(self):
        from agentlib import ledgerdirect
        body = "account 1 usage window=five_hour utilization=0.1000 resets=2026-12-22T15:00:00Z run=12"
        for comment_at, twin_at in ((61, 59), (59, 58)):
            with self.subTest(comment_at=comment_at):
                doc = part([copy(2, comment_at, body), direct(ledgerdirect.direct_key(2), 5, twin_at, body)], 2,
                           spans(("github", 0), ("dual", 90)), ledger="accounts")
                got, _ = ledgerread.read(doc, ISSUES, Tail(), NOW, 10, ledger="accounts", since=NOW - timedelta(hours=1))
                from agentlib.github import ACTIONS_BOT
                self.assertEqual(len(markers.usage_reports(got, ACTIONS_BOT, NOW)), 1)

    def test_a_refused_line_and_its_twin_or_the_watermark_of_a_store_stretch(self):
        # Astra on slice b: a refused line read beside its dual twin is one line; a refused watermark no reader takes
        # still gives the copy's watermark its time.
        for source in ("dual", "store"):
            with self.subTest(source=source):
                from agentlib import ledgerdirect
                doc = part([copy(1, 90), direct(ledgerdirect.direct_key(2) if source == "dual" else KEY, 5, 14)], 2, spans(("github", 0), (source, 30)))
                doc["complete"]["refused"] = [{"id": 2, "month": MONTHS[0], "at": at(15)}]
                if source == "dual":
                    ledgerread.resolve_refused(doc, lambda i: comment(i, 15))
                got, info = self.read(doc, Tail())
                expected = [1, 2] if source == "dual" else [1, 10 ** 15 + 5]
                self.assertEqual(got and [c["id"] for c in got], expected, info)

    def test_a_ledger_long_in_the_store_needs_no_new_copy_and_nothing_of_githubs(self):
        # Its last comment is of a month nobody reads (a copy's watermark no line of these months has), and with GitHub out of
        # reach no new copy is ever complete: before this, both sent every reader to GitHub, where none of its lines are.
        day = 24 * 60
        doc = part([direct(KEY, 5, 20)], 21, spans(("github", 0), ("dual", 90 * day), ("store", 80 * day)))
        doc["complete"]["at"] = at(3 * day)
        got, info = self.read(doc, Tail())
        self.assertEqual(got and [c["id"] for c in got], [10 ** 15 + 5], info)
        self.assertNotIn("behind_minutes", info)
        self.assertEqual(ledgerread.stale({"runs": doc}, NOW, 10), [])
        with mock.patch.object(ledgerread, "state_issues", side_effect=AssertionError("GitHub asked")):
            cfg = mock.Mock(ledger_sources={"runs": "store"}, limit=lambda _name: 10)
            self.assertEqual(len(ledgerread.comments(None, cfg, "Runs", NOW, {"runs": doc})[0]), 1)
        # The copy older than the last comment-writing stretch says nothing of it: GitHub's, as before.
        for sources in (spans(("github", 0), ("dual", 90 * day), ("store", 2 * day)), spans(("github", 0), ("store", 80 * day), ("github", 2 * day)), None):
            doc = part([direct(KEY, 5, 20)], 21, sources)
            doc["complete"]["at"] = at(3 * day)
            self.assertIsNone(self.read(doc, Tail())[0], sources)
            self.assertEqual(ledgerread.stale({"runs": doc}, NOW, 10), ["runs"])

    def test_an_old_copy_of_a_ledger_that_left_github_is_read_and_an_edit_since_still_ends_its_line(self):
        """2026-12-23: every ledger whose readers decide on edits was read whole from GitHub, or, once it had left it, not
        at all, as soon as its copy was 41 minutes old; and a round that is cut off sends no copy."""
        body = "<!-- agent-run kind=start repo=app issue=9 run=13 -->\nstarted"
        for minutes in (39, 41, 23 * 60):
            for ledger in ("plane", "grants", "unstick"):
                with self.subTest(minutes=minutes, ledger=ledger):
                    twin = ledgerdirect.direct_key(2)
                    doc = part([copy(1, 1500), copy(2, 1450), dict(direct(twin, 5, 1450), body=copy(2, 1450)["body"]), direct(KEY, 6, 3, body)], 2,
                               spans(("github", 0), ("dual", 1490)), ledger=ledger)
                    doc["complete"].update(at=at(minutes), edits=MONTHS)
                    doc["revokes"] = []
                    # Written since the copy, and one of the copy's own lines edited since it, by a person.
                    written, edited = comment(9, 2), dict(comment(2, 1450, copy(2, 1450)["body"]), updated_at=at(minutes - 1))
                    class Edits(Tail):
                        def __call__(self, number, since):
                            self.calls.append((number, since))
                            return [c for c in self.comments if c["updated_at"] >= since]
                    # Its issue's own time stands still at an edit: an old copy is not taken on that word.
                    issues = [dict(ISSUES[0], updated_at=at(2 if minutes == 39 else 1600))]
                    whole = [comment(1, 1500), edited, written]
                    got, info = ledgerread.read(doc, issues, Edits(whole), NOW, 10, ledger=ledger)
                    self.assertEqual(info["source"], "store", info)
                    ids = [c["id"] for c in got]
                    self.assertIn(9, ids, "what was written since the copy")
                    self.assertFalse({2, 10 ** 15 + 5} & set(ids), "the edited line and its other half have ended")
                    self.assertIn(1, ids)
                    self.assertEqual(ledgerread.stale({ledger: doc}, NOW, 10), [], "the same rule as read")
                    self.assertEqual("behind_minutes" in info, minutes > 40)
        # Past a day, and one that never left GitHub: as before.
        for minutes, sources in ((25 * 60, spans(("github", 0), ("dual", 1490))), (41, None)):
            doc = part([copy(1, 1500)], 1, sources, ledger="plane")
            doc["complete"].update(at=at(minutes), edits=MONTHS)
            doc["revokes"] = []
            self.assertEqual(ledgerread.read(doc, ISSUES, Tail(), NOW, 10, ledger="plane")[1]["why_code"], "stale_copy")
            self.assertEqual(ledgerread.stale({"plane": doc}, NOW, 10), ["plane"])

    def test_githubs_part_of_a_ledger_the_store_alone_has_lines_of_is_never_read_as_the_whole(self):
        day = 24 * 60
        bad = {"lines": [{"key": "x"}]}                              # a part no reader takes
        def asked(wanted, sources=None, since=None):
            cfg = mock.Mock(ledger_sources={"runs": wanted} if wanted else {}, limit=lambda _name: 10)
            parts = {"runs": dict(part([], 1, sources), **bad)} if sources else {}
            with mock.patch.object(ledgerread, "state_issues", return_value=[]), mock.patch.object(ledgerread, "_MEMO", None), \
                    mock.patch("agentlib.runtime.state_issues", return_value=[]):
                return ledgerread.comments(None, cfg, "Runs", NOW, parts, since=since, warn=lambda _line: None)[0]
        for wanted, sources in (("store", None), ("github", None), ("store", spans(("github", 0), ("store", 9))), (None, spans(("github", 0), ("store", 9))),
                                ("github", spans(("github", 0), ("store", 90), ("github", 30)))):
            with self.subTest(wanted=wanted, sources=sources), self.assertRaises(ledgerread.NoCopy) as raised:
                asked(wanted, sources)
            self.assertEqual(raised.exception.status, 503)
        for wanted, sources in ((None, None), ("dual", None), ("dual", spans(("github", 0), ("dual", 9))), ("store", spans(("github", 0), ("dual", 9))),
                                ("github", spans(("github", 0), ("store", 200 * day), ("github", 190 * day)))):
            with self.subTest(wanted=wanted, sources=sources):
                self.assertEqual(asked(wanted, sources), [])
        self.assertEqual(asked("github", spans(("github", 0), ("store", 90), ("github", 30)), since=NOW - timedelta(minutes=20)), [], "none of its time asked for")

    def test_a_tick_names_the_store_it_could_not_read_and_ends_red_last_of_all(self):
        with mock.patch.object(ledgerread, "AWAY", {}):
            self.assertEqual(ledgerread.away_line(), "", "all was read")
            cfg = mock.Mock(ledger_sources={"runs": "store", "accounts": "store", "waits": "dual"})
            for name in ("runs", "accounts", "runs", "waits"):
                try:
                    ledgerread.only_github(cfg, name, None, NOW, 2)
                except ledgerread.NoCopy:
                    pass
            said = ledgerread.away_line()
        self.assertTrue(said.startswith("The session store is away: no copy of ledgers Accounts, Runs (not_fetched)"), said)
        self.assertEqual(len(said.splitlines()), 1)
        with open(os.path.join(ROOT, ".github", "workflows", "tick.yml"), encoding="utf-8") as handle:
            steps = handle.read().split("      - name: ")
        with_it = [n for n, step in enumerate(steps) if "steps.plan.outputs.store_away" in step]
        self.assertEqual(with_it, [len(steps) - 1], "after every other step")
        step = steps[with_it[0]]
        self.assertIn("exit 1", step)
        self.assertNotIn("continue-on-error", step)
        self.assertNotIn("${{", step.split("run: |")[1].split("\n      #")[0], "its words reach the shell as a variable")

    def test_a_refused_line_with_no_time_is_needed_and_a_bad_time_never_crashes(self):
        doc = part([copy(2, 10)], 2)
        doc["complete"]["refused"] = [{"id": 1, "month": MONTHS[0], "read": "failed"}]
        got, info = self.read(doc, Tail())
        self.assertEqual((got, info["why_code"]), (None, "refused_line"))
        doc = part([copy(1, 90)], 2)
        doc["complete"]["refused"] = [{"id": 2, "month": MONTHS[0], "at": "2026-02-30T00:00:00Z", "read": "absent"}]
        got, info = self.read(doc, Tail())
        self.assertEqual((got, info["why_code"]), (None, "no_watermark"))

    def test_unplaceable_refused_entries_are_required(self):
        for stamp, since in (("2026-12-22T11:49:99Z", None), (None, NOW - timedelta(hours=1)), ("2026-02-30T00:00:00Z", NOW - timedelta(hours=1))):
            with self.subTest(stamp=stamp, since=since):
                doc = part([copy(2, 10)], 2, spans(("github", 0), ("store", 30)), ledger="accounts")
                doc["complete"]["refused"] = [{"id": 1, "month": MONTHS[0], "at": stamp, "read": "failed"}]
                _, info = ledgerread.read(doc, ISSUES, Tail(), NOW, 10, ledger="accounts", since=since)
                self.assertEqual(info.get("why_code"), "refused_line")

    def test_store_refusals_do_not_exhaust_the_reads_by_id(self):
        doc = part([direct(KEY, 5, 50)], 21, spans(("github", 0), ("store", 60), ("github", 20)))
        doc["complete"]["refused"] = [dict(id=i, month=MONTHS[0], at=at(50 - i if i <= 20 else 10)) for i in range(1, 22)]
        asked = []
        ledgerread.resolve_refused(doc, lambda i: asked.append(i) or comment(i, 50 - i if i <= 20 else 10))
        self.assertEqual(asked, [21], "only the one a reader takes")
        got, info = self.read(doc, Tail())
        self.assertIsNotNone(got, info)

    def test_a_time_with_a_fraction_is_read_to_its_second(self):
        # Astra on slice b: the store gives a tick shadow's time with its fraction; one such line refused the whole part.
        shadow = dict(direct(SHADOW, 1, 60), at=markers.iso(NOW - timedelta(minutes=60)).replace("Z", ".123Z"))
        late = dict(direct(KEY, 2, 0), at=markers.iso(NOW - timedelta(minutes=30)).replace("Z", ".999999Z"))
        got, info = self.read(part([copy(1, 90), shadow, late], 1, spans(("github", 0), ("store", 30))), Tail())
        self.assertEqual(got and [c["id"] for c in got], [1, 10 ** 15 + 2], info)
        self.assertEqual(got[-1]["created_at"], markers.iso(NOW - timedelta(minutes=30)), "at the boundary's second: in the store interval")

    def test_rollback_and_a_second_cutover(self):
        sources = spans(("github", 0), ("store", 60), ("github", 40), ("store", 20))
        lines = [copy(1, 90), direct(KEY, 5, 50), copy(2, 30), direct(SHADOW, 6, 30), direct(OTHER, 7, 10)]
        got, _ = self.read(part(lines, 2, sources), Tail([]))
        self.assertEqual([c["id"] for c in got], [1, 10 ** 15 + 5, 2, 10 ** 15 + 7])

    def test_bad_intervals_read_github(self):
        got, info = self.read(part([copy(1, 90)], 1, [{"source": "store"}]), Tail([]))
        self.assertIsNone(got)
        self.assertEqual(info["why_code"], "bad_sources")


if __name__ == "__main__":
    unittest.main()
