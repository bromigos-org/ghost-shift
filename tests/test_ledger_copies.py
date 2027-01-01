"""A work run stopped by an old copy of a ledger (`ledgers_stale`, 2026-12-25): a cause of its own that holds nobody else,
a ticket that waits for the next copy and no longer, a copy that is asked for, and the shift doctor's word when none comes
for an hour. And a run that ended well on the lab's forge clears a hold as one at GitHub does. No network."""

from __future__ import annotations

import dataclasses
import os
import re
import tempfile
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub

import doctor as doctor_script
import session_tick
from agentlib import doctor, failcause, forgestarts, held, infrahold, ledgerread, markers, planner, schedules, watchdog

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
START = "st-" + "a" * 32


def line(kind, repo, issue, minutes, run=0, infra="", waited=False, mode=""):
    return fx.comment(markers.run_marker(kind, repo, issue, fx.EPOCH, *([mode, 1, "0" * 32] if kind == "start" else []), run=run or 7_000_000 + issue * 100 + minutes,
                                         infra=infra, waited=waited) + "\nnote", user=fx.ACTIONS_BOT, at=fx.ago(minutes=minutes))


def part(name, minutes, at=NOW):
    months = [f"{at:%Y-%m}"]
    return {"schema": 1, "ledger": name, "months": months, "fetched_at": markers.iso(at), "lines": [],
            "complete": {"at": markers.iso(at - timedelta(minutes=minutes)), "watermark": 0, "months": months}}


class Cause(unittest.TestCase):
    def test_it_has_a_name_and_breaks_no_path(self):
        self.assertIn("ledgers_stale", failcause.CAUSES)
        self.assertEqual(infrahold.path_of("ledgers_stale", "app", "x"), "")
        lines = markers.run_entries([line("refund", "app", n, 10 + n, infra="ledgers_stale", waited=True) for n in range(1, 9)], fx.ACTIONS_BOT)
        self.assertEqual([e["infra"] for e in lines], ["ledgers_stale"] * 8, "the ledger's line gives it back")
        self.assertEqual(infrahold.holds(lines, [], NOW), [], "eight of them hold nothing")
        for words in failcause.CAUSES.values():
            self.assertNotEqual(failcause.classify(words), "ledgers_stale", "never read from a failure's words")

    def test_how_old_a_copy_may_be_is_as_it_was(self):
        self.assertEqual((ledgerread.CURRENT_TICKS, ledgerread.STALE_LIMIT_MINUTES), (4, 24 * 60))
        for name, minutes, old in (("plane", 40, []), ("plane", 41, ["plane"]), ("reviews", 24 * 60, []), ("reviews", 24 * 60 + 1, ["reviews"])):
            with self.subTest(name=name, minutes=minutes):
                self.assertEqual(ledgerread.stale({name: part(name, minutes)}, NOW, 10), old)

    def test_the_ledgers_are_those_a_work_run_fetches(self):
        texts = []
        for path in (".github/workflows/work.yml", "scripts/work_home.py"):
            with open(os.path.join(ROOT, path), encoding="utf-8") as handle:
                texts += re.findall(r"runs,reviews,plane,[a-z_,]+", handle.read())
        self.assertEqual({tuple(text.split(",")) for text in texts}, {ledgerread.WORK_READS})


class ForgeSuccess(unittest.TestCase):
    def test_it_clears_what_both_share_and_not_githubs_allowance(self):
        for cause, forge, cleared in (("broker_down", True, True), ("broker_down", False, True), ("sign_in", True, True),
                                      ("github_allowance", True, False), ("github_allowance", False, True)):
            with self.subTest(cause=cause, forge=forge):
                lines = markers.run_entries([line("refund", "app", n, 20 - n, infra=cause) for n in (1, 2)], fx.ACTIONS_BOT)
                self.assertEqual(len(infrahold.holds(lines, [], NOW)), 1)
                ended = [{"repo": "other", "shell": "", "at": NOW - timedelta(minutes=3), "forge": forge}]
                self.assertEqual(infrahold.holds(lines, ended, NOW) == [], cleared)

    def test_a_shell_set_of_githubs_is_cleared_by_its_own_runs(self):
        lines = [{**e, "shell": "big"} if e["kind"] == "start" else e for e in markers.run_entries(
            [line("start", "app", 1, 40, mode="new"), line("refund", "app", 1, 20, infra="network"), line("start", "app", 2, 40, mode="new"),
             line("refund", "app", 2, 18, infra="network")], fx.ACTIONS_BOT)]
        self.assertEqual(infrahold.holds(lines, [{"repo": "app", "shell": "", "at": NOW, "forge": True}], NOW)[0]["path"], "shell:big")


class Planned(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        for name in ("app", "other"):
            self.gh.add_repo(name)
            self.gh.add_issue(name, 7, labels=("agent-ready",))

    def plan(self, ledgers=None, chains=None):
        cfg = dataclasses.replace(fx.cfg(), limits={**fx.cfg().limits, "max_new_work_per_tick": 10, "max_parallel_work": 10})
        more = {}
        if chains is not None:
            cfg = dataclasses.replace(cfg, forge_runs={"control": ("work",)})
            more["forge"] = forgestarts.Place(cfg, {"chains": chains, "files": {"work": True, "review": True, "schedule": True}})
        return planner.build_plan(cfg, self.gh, NOW, 2, (), ledgers_store=ledgers, **more)

    def work(self, p):
        return {a["repo"]: a["attempt"] for a in p["actions"] if a["type"] == "work"}

    def stopped(self, minutes=5, kind="ledgers_stale"):
        self.gh.run_ledger(line("start", "app", 7, minutes + 4, run=81, mode="new"), line("refund", "app", 7, minutes, run=90, infra=kind, waited=True))

    def test_the_ticket_waits_for_the_copy_and_nobody_else_does(self):
        self.stopped()
        p = self.plan({"plane": part("plane", 50), "runs_of_another": {}})
        self.assertEqual(self.work(p), {"other": 1})
        (wait,) = [w for w in p["waiting"] if (w["repo"], w["number"]) == ("app", 7)]
        self.assertIn("waits for a fresh copy of the ledgers (Plane)", wait["why"])
        self.assertEqual((held.classify(wait["kind"], wait["why"]), held.for_allowance(wait["why"]), watchdog.queued_code(wait["why"])), ("queued-read", False, "copy"))
        self.assertNotIn("infra_holds", p)
        self.assertEqual(p.get("next_starts") or [], [])

    def test_it_starts_with_the_copy_and_has_used_no_start(self):
        self.stopped()
        self.assertEqual(self.work(self.plan({"plane": part("plane", 2)})), {"app": 1, "other": 1})

    def test_a_copy_that_would_be_too_old_once_the_run_reads_it_is_no_fresh_one(self):
        self.stopped()
        self.assertEqual(self.work(self.plan({"plane": part("plane", 36)})), {"other": 1})
        self.assertEqual(self.work(self.plan({"plane": part("plane", 30)})), {"app": 1, "other": 1})

    def test_it_waits_an_hour_at_most_and_only_after_such_a_stop(self):
        old = {"plane": part("plane", 90)}
        for case, stop in (("an hour ago", {"minutes": 61}), ("another cause", {"kind": "account_held"})):
            with self.subTest(case=case):
                self.setUp()
                self.stopped(**stop)
                self.assertEqual(self.work(self.plan(old)), {"app": 1, "other": 1})
        with self.subTest("no stop"):
            self.setUp()
            self.assertEqual(self.work(self.plan(old)), {"app": 1, "other": 1})
        with self.subTest("a ledger no work run reads"):
            self.setUp()
            self.stopped()
            self.assertEqual(self.work(self.plan({"keeper": part("keeper", 90)})), {"app": 1, "other": 1})
        with self.subTest("no file: nobody knows, and the run itself looks again"):
            self.assertEqual(self.work(self.plan(None)), {"app": 1, "other": 1})

    def chain(self, runs=(901, 902), over=3):
        return {"start": START, "kind": "work", "name": "work control#5 new a1", "state": "over", "created_at": fx.ago(minutes=15), "over_at": fx.ago(minutes=over), "runs": list(runs)}

    def broken(self, *more):
        self.gh.run_ledger(line("refund", "app", 3, 40, infra="broker_down"), line("refund", "other", 4, 20, infra="broker_down"), *more)

    def test_a_good_end_on_the_forge_clears_a_hold(self):
        self.broken()
        self.assertEqual(self.work(self.plan(chains=[])), {})
        p = self.plan(chains=[self.chain()])
        self.assertEqual(self.work(p), {"app": 1, "other": 1})
        self.assertNotIn("infra_holds", p)
        self.assertEqual(p["forge_ended"], [{"repo": "control", "issue": 5, "shell": "", "at": markers.iso(NOW - timedelta(minutes=3)), "forge": True}])

    def test_one_that_took_its_start_back_or_ran_nothing_does_not(self):
        for case, chain, more in (("its last step", self.chain(), [line("refund", "control", 5, 4, run=902, infra="ledgers_stale", waited=True)]),
                                  ("its last step, by a clock ahead", self.chain(), [line("refund", "control", 5, 2, run=902, infra="ledgers_stale", waited=True)]),
                                  ("an earlier try", self.chain(), [line("refund", "control", 5, 4, run=899)]),
                                  ("no run of it", self.chain(runs=()), []), ("before the failure", self.chain(over=25), []),
                                  ("it failed", {**self.chain(), "state": "failed"}, []), ("it goes on", {**self.chain(), "state": "open"}, [])):
            with self.subTest(case=case):
                self.setUp()
                self.broken(*more)
                self.assertNotIn("app", self.work(self.plan(chains=[chain])))


class Asked(unittest.TestCase):
    """The tick asks for the copy (`session_tick.py --ring`)."""

    def ring(self, ages, runs=(), planned="false"):
        started = []
        gh = SimpleNamespace(workflow_runs=mock.Mock(return_value=list(runs)), dispatch=lambda *a: started.append(a[2:]))
        cfg = dataclasses.replace(fx.cfg(), accounts_source="broker")
        env = {"AGENT_BROKER_URL": "http://broker", "GITHUB_RUN_ID": "55", "GITHUB_REF_NAME": "main", "TICK_LEDGERS": "x", "TICK_PLANNED": planned}
        with mock.patch.dict(os.environ, env), mock.patch.object(session_tick.config, "load", return_value=cfg), \
                mock.patch.object(session_tick.runtime, "require_control_repo"), mock.patch.object(session_tick.brokerclient, "on_forge", return_value=False), \
                mock.patch.object(session_tick.runtime, "github_from_env", return_value=gh), mock.patch.object(session_tick.runtime, "now", return_value=NOW), \
                mock.patch.object(ledgerread, "load_file", return_value=None if ages is None else {name: part(name, age) for name, age in ages.items()}):
            return session_tick.ring(), started, gh.workflow_runs.call_count

    def test_a_tick_that_planned_starts_it_as_before(self):
        self.assertEqual(self.ring({"plane": 90}, planned="true")[1:], ([("sessions-tick.yml", "main", {"tick": "55"})], 0))

    def test_one_that_did_not_starts_it_for_an_old_copy_alone(self):
        said, started, _asked = self.ring({"plane": 50, "grants": 3})
        self.assertEqual(started, [("sessions-tick.yml", "main", {"tick": "55"})])
        self.assertIn("a new copy of plane", said)
        for ages in ({"plane": 20}, {"keeper": 900}, {}, None):
            with self.subTest(ages=ages):
                self.assertEqual(self.ring(ages)[1:], ([], 0), "nothing asked, nothing started")

    def test_never_a_second_beside_one_and_none_after_one(self):
        done = {"status": "completed", "conclusion": "success", "updated_at": markers.iso(NOW + timedelta(minutes=1))}
        for run, starts in (({"status": "queued"}, 0), ({"status": "in_progress"}, 0), (done, 0), ({**done, "conclusion": "failure"}, 1),
                            ({**done, "updated_at": markers.iso(NOW - timedelta(minutes=4))}, 1)):
            with self.subTest(run=run):
                self.assertEqual(len(self.ring({"plane": 50}, [run])[1]), starts)


class Doctor(unittest.TestCase):
    def test_a_copy_over_an_hour_old_is_said_once(self):
        with mock.patch.object(doctor_script.runtime, "STORE_LEDGERS", {"plane": part("plane", 61), "grants": part("grants", 60), "tracker": {"complete": None}, "keeper": part("keeper", 999)}):
            rows = doctor_script.Collector.ledger_copies(SimpleNamespace(now=NOW))
        self.assertEqual(rows, [{"ledger": "tracker", "minutes": None}, {"ledger": "plane", "minutes": 61}, {"ledger": "grants", "minutes": 60}])
        (found,) = doctor.check_ledger_copies({"control_repo": "control", "ledger_copies": rows})
        self.assertEqual((found.key, found.check, found.lane, found.action, found.repo), ("ledger_copies", "ledger_copies", "coordinator", "ticket", "control"))
        self.assertIn("plane: 61 minutes old", found.summary)
        self.assertNotIn("grants", found.summary)
        (later,) = doctor.check_ledger_copies({"control_repo": "control", "ledger_copies": [{"ledger": "plane", "minutes": 300}]})
        self.assertEqual(later.fingerprint, found.fingerprint, "the same ticket while it lasts")
        for data in ({}, {"ledger_copies": []}, {"ledger_copies": rows[2:]}):
            self.assertEqual(doctor.check_ledger_copies(data), [])

    def test_a_ledger_that_is_never_copied_again_is_none(self):
        moved = {**part("plane", 5000), "sources": [{"source": "github", "from": None, "to": markers.iso(NOW - timedelta(minutes=6000))},
                                                    {"source": "store", "from": markers.iso(NOW - timedelta(minutes=6000)), "to": None}]}
        self.assertEqual(ledgerread.behind({"plane": moved}, NOW), [])
        self.assertEqual(ledgerread.behind(None, NOW), [])

    def test_registered(self):
        self.assertIn("ledger_copies", [name for name, _check in doctor.CHECKS])
        self.assertIn("ledger_copies", schedules.DOCTOR_CHECKS)
        self.assertIn("ledger_copies", doctor.CONTROL_REPO_CHECKS)

    def test_a_good_end_on_the_forge_clears_the_doctors_hold_too(self):
        lines = [line("refund", "app", 3, 40, infra="broker_down"), line("refund", "other", 4, 20, infra="broker_down")]
        ended = {"repo": "control", "shell": "", "at": markers.iso(NOW - timedelta(minutes=3)), "forge": True}
        for plan, holds in ((None, 1), ({}, 1), ({"forge_ended": [{"repo": "x"}, "x", {**ended, "at": "?"}]}, 1), ({"forge_ended": [ended]}, 0)):
            with self.subTest(plan=plan):
                one = SimpleNamespace(control_repo="control", now=NOW, gh=None, _kept_plan=plan, status_feed=lambda: (None, ""), window_runs=lambda _r: [], ledger=lambda *_a: lines)
                self.assertEqual(len(doctor_script.Collector.infra_holds(one)), holds)


if __name__ == "__main__":
    unittest.main()
