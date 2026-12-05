"""The Runs ledger read from the session store (docs/sessions.md, "The ledgers
in the store"; EXAMPLE-732, slice 1b).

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
    ledger from GitHub (`Refused`; EXAMPLE-1276).

No network: GitHub and the broker are fakes."""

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

import ledgers_fetch  # noqa: E402
from agentlib import ledgerread, ledgerstore, markers, plancost, planner  # noqa: E402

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

    def test_a_copy_older_than_four_ticks(self):
        self.assert_github(document(self.older, 9002, copied=NOW - timedelta(minutes=41)), "more than 4 ticks", "stale_copy")

    def test_a_copy_of_four_ticks_is_still_current(self):
        # Three ticks old: what a 20-minute wall of the workflow token leaves (EXAMPLE-1276).
        p = self.plan(document(self.older, 9002, copied=NOW - timedelta(minutes=39)))
        self.assertFalse([w for w in p["warnings"] if "Runs ledger" in w])

    def test_another_months_file_or_one_out_of_shape(self):
        self.assert_github(document(self.older, 9002, months=["2026-09", "2026-08"]), "not of this month", "other_months")
        self.assert_github({"schema": 2}, "not one this planner reads", "bad_file")
        self.assert_github(dict(document(self.older, 9002), complete={"at": "yesterday", "watermark": 9002}), "out of shape", "bad_copy")

    def test_a_watermark_the_lines_do_not_hold(self):
        self.assert_github(document(self.older, 9999), "do not include its own watermark", "no_watermark")

    def test_every_fallback_has_its_own_code(self):
        self.assertEqual(sorted(ledgerread.FALLBACKS), ["bad_copy", "bad_file", "no_copy", "no_watermark", "not_fetched", "other_months", "refused_line",
                                                        "refused_unknown", "stale_copy"])
        self.assertEqual(len(set(ledgerread.FALLBACKS.values())), len(ledgerread.FALLBACKS), "each said in its own words")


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


class Fetch(unittest.TestCase):
    def broker(self, answers):
        """A broker that answers each ledger's reads from `answers` ({ledger: [answer, ...]})."""
        calls = []

        def answer(request, max_bytes=None, timeout=None):
            asked = json.loads(request.data)
            if request.full_url.endswith("/v1/sessions/runs/read"):
                # The runs kept once (tests/test_runs_kept.py): none here.
                return 200, {"schema": 1, "repo": asked["repo"], "runs": [], "jobs": {}, "next": 0, "more": False}
            calls.append(asked)
            if asked["ledger"] not in answers:
                # A ledger this test does not name: the store holds none of its lines yet.
                return 200, {"schema": 1, "lines": [], "next": 0, "more": False, "check": {"complete": None}}
            return answers[asked["ledger"]].pop(0)

        return calls, answer

    def run_fetch(self, answer, source="broker"):
        cfg = mock.Mock(accounts_source=source, org="acme", control_repo="control")
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(ledgers_fetch.config, "load", return_value=cfg), \
                mock.patch.object(ledgers_fetch.runtime, "env", side_effect=lambda name, default="": {"AGENT_BROKER_URL": "http://broker:8080",
                                                                                                  "GITHUB_REPOSITORY": "acme/control"}.get(name, default)), \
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
        self.assertEqual([(c["ledger"], c["after"]) for c in calls][:4], [("runs", 0), ("runs", 1), ("reviews", 0), ("accounts", 0)])
        self.assertEqual(sorted(kept["ledgers"]), sorted(ledgerstore.LEDGERS), "every ledger the store keeps, one part each")
        lead = [c for c in calls if c["ledger"] == "lead"][0]
        self.assertEqual(len(lead["months"]), 6, "each ledger for its own months")
        self.assertTrue(all("keys_only" not in c for c in calls))
        accounts_ask = [c for c in calls if c["ledger"] == "accounts"][0]
        self.assertEqual(accounts_ask["since"], markers.iso(NOW - timedelta(days=ledgerstore.WINDOW_DAYS)), "the Accounts ledger's window only")
        self.assertEqual(accounts["since"], accounts_ask["since"])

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
        calls, answer = self.broker({"runs": [self.page(["gh-1"], complete=complete)], ledgerstore.REFUSED_LEDGER: [(503, {})]})
        said, kept = self.run_fetch(answer)
        self.assertIsNone(kept["ledgers"]["runs"]["complete"]["refused"])
        found, info = ledgerread.read(kept["ledgers"]["runs"], [], lambda number, since: [], NOW, 10)
        self.assertEqual((found, info["why_code"]), (None, "refused_unknown"))

    def test_a_ledger_that_cannot_be_fetched_is_left_out_and_the_others_kept(self):
        calls, answer = self.broker({"runs": [self.page(["gh-1"])], "reviews": [(400, {})], "accounts": [(503, {})]})
        said, kept = self.run_fetch(answer)
        self.assertEqual(said, 0)
        self.assertNotIn("reviews", kept["ledgers"])
        self.assertNotIn("accounts", kept["ledgers"])
        self.assertIn("runs", kept["ledgers"])

    def test_a_broker_that_cannot_answer_leaves_no_file_and_never_fails(self):
        for failed in ((404, {}), (403, {}), (502, {"error": "the session store has no ledger route: it is older than this broker"})):
            said, kept = self.run_fetch(self.broker({name: [failed] for name in ledgerstore.LEDGERS})[1])
            self.assertEqual((said, kept), (0, None), failed)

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
    """EXAMPLE-1276: the store refuses one line (its screen); the copy is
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
        stale = dict(store, complete=dict(store["complete"], at=markers.iso(NOW - timedelta(minutes=41))))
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
        self.assertEqual((said, runtime.STORE_LEDGERS), ([], None))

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
