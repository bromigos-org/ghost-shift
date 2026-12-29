"""The log-only report of main-model switches a keep-unless-task-changed rule
would have prevented, and the cache writes they re-billed (ticket 2523;
agentlib/modelswitch.py, scripts/model_switch_report.py). The ledgers here
are written with the tick's own line writers (markers.run_marker,
markers.spent_line) and read back with the planner's readers, so the report
reads what the Runs and Accounts ledgers really hold. No network."""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import fake_github  # noqa: F401  (puts scripts/ on the path)

import model_switch_report
from agentlib import markers, modelswitch

BOT = "github-actions[bot]"
EPOCH = "20261201T100000Z"
T0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
SINCE, UNTIL = T0, T0 + timedelta(days=7)
TASK = markers.task_hash("Fix the parser", "It drops empty input.")
EDITED = markers.task_hash("Fix the parser", "It drops empty input, and the lexer too.")


class Ledgers:
    """The Runs ledger's and the Accounts issue's comments, as the tick writes them."""

    def __init__(self):
        self.runs: list = []
        self.accounts: list = []
        self.tick = 100
        self.work = 9000

    def start(self, issue, model, at, task=TASK, cache_write=None, dispatched=True, family="", why="", author=BOT):
        self.tick += 1
        self.runs.append({"user": {"login": author}, "created_at": markers.iso(at),
                          "body": markers.run_marker("start", "app", issue, EPOCH, "new", 1, task=task, run=self.tick, family=family,
                                                     model=model, why=why) + f"\napp#{issue}: start"})
        if not dispatched:
            return
        self.work += 1
        self.runs.append({"user": {"login": BOT}, "created_at": markers.iso(at + timedelta(seconds=5)),
                          "body": markers.run_marker("dispatched", "app", issue, EPOCH, run=self.tick, work=self.work)})
        if cache_write is not None:
            line = markers.spent_line(1, self.work, "app", issue, {"input": 10, "output": 5, "cache_read": 1000, "cache_write": cache_write}, None)
            self.accounts.append({"user": {"login": BOT}, "created_at": markers.iso(at + timedelta(minutes=20)), "body": line})

    def report(self):
        return modelswitch.report(markers.run_entries(self.runs, BOT), markers.spent_entries(self.accounts, BOT), SINCE, UNTIL)


def sample() -> Ledgers:
    """#1: opus, then sonnet on the same task (avoidable, 400k written).
    #2: opus, then the ticket's text changed and gpt took it (task changed).
    #3: opus twice (a same-model follow-up, 100k), then gpt on the same
    task (avoidable, 250k). #4: one start, no switch."""
    led = Ledgers()
    led.start(1, "opus", T0, cache_write=120_000)
    led.start(1, "sonnet", T0 + timedelta(hours=1), cache_write=400_000)
    led.start(2, "opus", T0 + timedelta(hours=2), cache_write=90_000)
    led.start(2, "gpt-6.3", T0 + timedelta(hours=3), task=EDITED, cache_write=300_000, family="gpt")
    led.start(3, "opus", T0 + timedelta(hours=4), cache_write=80_000)
    led.start(3, "opus", T0 + timedelta(hours=5), cache_write=100_000)
    led.start(3, "gpt-6.3", T0 + timedelta(hours=6), cache_write=250_000, family="gpt", why="second_try")
    led.start(4, "opus", T0 + timedelta(hours=7), cache_write=70_000)
    return led


class Counts(unittest.TestCase):
    def test_avoidable_task_changed_and_unknown(self):
        led = sample()
        led.start(5, "opus", T0 + timedelta(hours=8), task="")
        led.start(5, "sonnet", T0 + timedelta(hours=9), task="")
        result = led.report()
        self.assertEqual(result["starts"], 10)
        self.assertEqual({k: v["switches"] for k, v in result["totals"].items()}, {"avoidable": 2, "task_changed": 1, "unknown": 1})
        self.assertEqual(sorted((s["issue"], s["from"], s["to"]) for s in result["switches"] if s["kind"] == "avoidable"),
                         [(1, "opus", "sonnet"), (3, "opus", "gpt-6.3")])
        self.assertEqual(result["avoidable_by_why"], {"none": 1, "second_try": 1})

    def test_same_model_is_not_a_switch(self):
        led = Ledgers()
        led.start(1, "opus", T0, cache_write=1)
        led.start(1, "opus", T0 + timedelta(hours=1), cache_write=2)
        result = led.report()
        self.assertEqual(result["switches"], [])
        self.assertEqual(result["same_model_followups"], 1)

    def test_start_before_the_window_sets_the_model_but_is_not_counted(self):
        led = Ledgers()
        led.start(1, "opus", T0 - timedelta(days=1), cache_write=50)
        led.start(1, "sonnet", T0 + timedelta(hours=1), cache_write=60)
        led.start(2, "opus", UNTIL + timedelta(hours=1), cache_write=50)   # after the window: not a start counted
        result = led.report()
        self.assertEqual(result["starts"], 1)
        self.assertEqual(result["totals"]["avoidable"]["switches"], 1)

    def test_tickets_are_kept_apart(self):
        led = Ledgers()
        led.start(1, "opus", T0)
        led.start(2, "sonnet", T0 + timedelta(hours=1))
        self.assertEqual(led.report()["switches"], [])

    def test_lines_by_someone_else_do_not_count(self):
        led = Ledgers()
        led.start(1, "opus", T0)
        led.start(1, "sonnet", T0 + timedelta(hours=1), author="someone")
        self.assertEqual(led.report()["switches"], [])


class Rebill(unittest.TestCase):
    def test_rebill_cache_writes_follow_start_to_dispatched_to_spent(self):
        result = sample().report()
        avoidable = result["totals"]["avoidable"]
        self.assertEqual(avoidable["cache_write"], 650_000)
        self.assertEqual(avoidable["with_tokens"], 2)
        # The only same-model follow-up wrote 100k: the switches added 300k and 150k over it.
        self.assertEqual(result["same_model_median_cache_write"], 100_000)
        self.assertEqual(avoidable["excess"], 450_000)
        self.assertEqual(result["totals"]["task_changed"]["cache_write"], 300_000)

    def test_rebill_missing_tokens_are_counted_apart_never_as_zero(self):
        led = Ledgers()
        led.start(1, "opus", T0, cache_write=10)
        led.start(1, "sonnet", T0 + timedelta(hours=1), dispatched=False)
        led.start(2, "opus", T0, cache_write=10)
        led.start(2, "sonnet", T0 + timedelta(hours=1))                     # dispatched, no spent line
        row = led.report()["totals"]["avoidable"]
        self.assertEqual((row["switches"], row["with_tokens"], row["no_tokens"], row["cache_write"]), (2, 0, 2, 0))
        self.assertIsNone(row["excess"])   # no same-model follow-up: no comparison, not 0

    def test_rebill_each_start_takes_its_own_work_run(self):
        """Written line by line with fixed work-run ids. #1's sonnet start
        has #2's dispatched line between it and its own, and its own run
        (5003) comes after #1's earlier start's run (5001). A join that took
        the ticket's first or last run, or ignored the ticket, would give
        5001's 10 or 5002's 999, not 777."""
        def line(body, at):
            return {"user": {"login": BOT}, "created_at": markers.iso(at), "body": body}
        start = lambda issue, model, tick: markers.run_marker("start", "app", issue, EPOCH, "new", 1, task=TASK, run=tick, model=model)
        sent = lambda issue, tick, work: markers.run_marker("dispatched", "app", issue, EPOCH, run=tick, work=work)
        runs = [line(start(1, "opus", 1), T0), line(sent(1, 1, 5001), T0 + timedelta(minutes=1)),
                line(start(2, "opus", 2), T0 + timedelta(minutes=2)), line(start(1, "sonnet", 3), T0 + timedelta(minutes=3)),
                line(sent(2, 2, 5002), T0 + timedelta(minutes=4)), line(sent(1, 3, 5003), T0 + timedelta(minutes=5))]
        accounts = [line(markers.spent_line(1, work, "app", issue, {"cache_write": cache}, None), T0 + timedelta(hours=1))
                    for work, issue, cache in ((5001, 1, 10), (5002, 2, 999), (5003, 1, 777))]
        result = modelswitch.report(markers.run_entries(runs, BOT), markers.spent_entries(accounts, BOT), SINCE, UNTIL)
        self.assertEqual([(s["issue"], s["work"], s["cache_write"]) for s in result["switches"]], [(1, 5003, 777)])

    def test_rebill_an_undispatched_start_does_not_take_the_next_starts_run(self):
        """A start whose dispatch failed has no dispatched line (act.py
        writes one only when GitHub named the run). The tick that wrote a
        start writes its dispatched line too, with the same `run=` (act.py
        `runtime.run_id()` on both), so the join is by that id. Here #1's
        second start (tick 2, opus) was never dispatched and its third
        (tick 3, sonnet) became run 5003: the switch from tick 2 to tick 3
        carries run 5003's 777, and tick 2 has no run."""
        def line(body, at):
            return {"user": {"login": BOT}, "created_at": markers.iso(at), "body": body}
        start = lambda model, tick: markers.run_marker("start", "app", 1, EPOCH, "new", 1, task=TASK, run=tick, model=model)
        sent = lambda tick, work: markers.run_marker("dispatched", "app", 1, EPOCH, run=tick, work=work)
        runs = [line(start("opus", 1), T0), line(sent(1, 5001), T0 + timedelta(minutes=1)),
                line(start("opus", 2), T0 + timedelta(hours=1)),
                line(start("sonnet", 3), T0 + timedelta(hours=2)), line(sent(3, 5003), T0 + timedelta(hours=2, minutes=1))]
        accounts = [line(markers.spent_line(1, work, "app", 1, {"cache_write": cache}, None), T0 + timedelta(hours=3))
                    for work, cache in ((5001, 10), (5003, 777))]
        result = modelswitch.report(markers.run_entries(runs, BOT), markers.spent_entries(accounts, BOT), SINCE, UNTIL)
        self.assertEqual([(s["from"], s["to"], s["work"], s["cache_write"]) for s in result["switches"]], [("opus", "sonnet", 5003, 777)])
        # Tick 2's start kept its model and has no run: a follow-up, without tokens.
        self.assertEqual((result["same_model_followups"], result["same_model_followups_with_tokens"]), (1, 0))

    def test_rebill_followups_without_tokens_still_count(self):
        led = Ledgers()
        led.start(1, "opus", T0, cache_write=10)
        led.start(1, "opus", T0 + timedelta(hours=1), cache_write=40)
        led.start(1, "opus", T0 + timedelta(hours=2))                        # dispatched, no spent line
        led.start(1, "opus", T0 + timedelta(hours=3), dispatched=False)
        result = led.report()
        self.assertEqual((result["same_model_followups"], result["same_model_followups_with_tokens"], result["same_model_median_cache_write"]), (3, 1, 40))


class Script(unittest.TestCase):
    def _files(self, led):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        paths = []
        for name, data in (("runs.json", [led.runs]), ("accounts.json", led.accounts)):
            path = os.path.join(folder, name)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            paths.append(path)
        return paths

    def _run(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = model_switch_report.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_prints_the_counts(self):
        runs, accounts = self._files(sample())
        code, out, _ = self._run(["--runs", runs, "--accounts", accounts, "--since", markers.iso(SINCE), "--until", markers.iso(UNTIL)])
        self.assertEqual(code, 0)
        self.assertIn("avoidable: 2 switches; cache writes 650,000 tokens over 2 runs", out)
        code, out, _ = self._run(["--runs", runs, "--accounts", accounts, "--since", markers.iso(SINCE), "--until", markers.iso(UNTIL), "--json"])
        self.assertEqual(json.loads(out)["totals"]["avoidable"]["excess"], 450_000)

    def test_refuses_without_a_window(self):
        runs, accounts = self._files(sample())
        code, out, err = self._run(["--runs", runs, "--accounts", accounts])
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--since and --until", err)

    def test_refuses_a_backwards_window_and_an_unreadable_file(self):
        runs, accounts = self._files(sample())
        self.assertEqual(self._run(["--runs", runs, "--accounts", accounts, "--since", markers.iso(UNTIL), "--until", markers.iso(SINCE)])[0], 2)
        self.assertEqual(self._run(["--runs", runs + ".missing", "--accounts", accounts, "--since", markers.iso(SINCE), "--until", markers.iso(UNTIL)])[0], 2)
        self.assertEqual(self._run(["--runs", runs, "--accounts", accounts, "--since", "1 Dec", "--until", markers.iso(UNTIL)])[0], 2)


if __name__ == "__main__":
    unittest.main()
