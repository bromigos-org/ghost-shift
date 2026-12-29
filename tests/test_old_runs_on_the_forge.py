"""A tick on the lab's forge reads ledger lines that GitHub's runs wrote before the engine moved (agentlib/homes.py `_run_there`,
docs/how-it-works.md, "A repository on the lab forge"). It can't ask GitHub for those runs: the session store's copy is the proof.

Run: python3 -m unittest discover -s tests -p test_old_runs_on_the_forge.py -v
"""

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import fake_github as fx  # puts scripts/ on the path
import yaml
import ledgers_fetch
import plan as plan_script
import test_plan_alone as alone
import ticklimits
from agentlib import config, github, homes, ledgerread, markers, planner, runtime, starts
from agentlib.forgechecks import ForgeChecks
from agentlib.forgeread import ForgeError
from test_homes import registry

OLD, LATER = 27_000_000_001, 27_000_000_900
AT = fx.NOW - timedelta(minutes=30)
CONTROL = fx.CONTROL


def kept(run=OLD, file="tick.yml", minutes=(0, 5), title="tick", **more):
    return {"id": run, "path": f".github/workflows/{file}", "status": "completed", "conclusion": "success", "event": "schedule", "head_branch": "main", "display_title": title,
            "created_at": markers.iso(AT + timedelta(minutes=minutes[0])), "updated_at": markers.iso(AT + timedelta(minutes=minutes[1])), **more}


class Case(unittest.TestCase):
    def setUp(self):
        for held in (github.FORGE_RUNS, github.KEPT_RUNS, github.UNPROVEN_RUNS, github.UNPROVEN_AT, github.KEPT_SHORT):
            held.clear()
            self.addCleanup(held.clear)
        self.enterContext(mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge", "GITHUB_RUN_ID": "5"}))
        self.forge = mock.Mock(spec=ForgeChecks)
        self.forge.workflow_run.side_effect = ForgeError(404, "actions/runs", "not there")
        self.hub = mock.Mock()
        self.hub.workflow_run.side_effect = self.hub.refresh_workflow_run.side_effect = AssertionError("GitHub was asked")
        self.gh = homes.ByHome(self.hub, self.forge, registry(**{CONTROL: "forge"}), "acme")

    def keep(self, *runs):
        github.KEPT_RUNS.update({(CONTROL, run["id"]): run for run in runs})

    def counts(self, run=OLD, minutes=2, files=("tick.yml",), match=None):
        return starts.checked_run(self.gh, "acme", CONTROL, run, self.gh.workflow_run("acme", CONTROL, run), files, "main", at=AT + timedelta(minutes=minutes), match=match)


class OneRun(Case):
    def test_a_kept_run_proves_its_lines_and_no_others(self):
        self.keep(kept())
        self.assertTrue(self.counts())
        self.assertFalse(self.counts(minutes=25), "a line from after it ended; asked again, the store says the same")
        self.assertFalse(self.counts(files=("work.yml",)))
        self.forge.workflow_run.assert_not_called()

    def test_one_that_just_ended_counts_too(self):
        # At GitHub a run younger than KEPT_SETTLED_HOURS is asked again. Here nobody can be asked, and the last tick before the switch is always younger.
        self.keep(kept(minutes=(27, 29)))
        self.assertTrue(self.counts(minutes=28))

    def test_one_the_store_has_not_is_none_and_noted(self):
        self.assertIsNone(self.gh.workflow_run("acme", CONTROL, OLD))
        self.assertIsNone(self.gh.refresh_workflow_run("acme", CONTROL, OLD))
        self.assertEqual(github.UNPROVEN_RUNS, {(CONTROL, OLD)})
        self.forge.workflow_run.assert_not_called()

    def test_the_forges_own(self):
        self.assertIsNone(self.gh.workflow_run("acme", CONTROL, 41), "the forge says there is none")
        for error in (ForgeError(0, "x", "no answer"), ForgeError(503, "x", "refused")):
            self.forge.workflow_run.side_effect = error
            with self.assertRaises(ForgeError):
                self.gh.workflow_run("acme", CONTROL, 41)
        self.assertEqual(github.UNPROVEN_RUNS, set())
        self.forge.workflow_run.side_effect = None
        self.forge.workflow_run.return_value = {"id": 41}
        self.assertEqual(self.gh.workflow_run("acme", CONTROL, 41), {"id": 41})

    def test_a_job_at_github_asks_as_before(self):
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}):
            self.assertIsNone(self.gh.workflow_run("acme", CONTROL, OLD))
        self.forge.workflow_run.assert_called_once()
        self.assertEqual(github.UNPROVEN_RUNS, set())


class Plan(Case):
    def planner(self):
        made = planner._Planner(fx.cfg(), fx.FakeGitHub(), fx.NOW, 2, ())
        made.gh = self.gh
        return made

    def test_the_forges_list_does_not_hide_the_stores_proof(self):
        """The list of runs a tick reads first has the forge's ticks under `.forgejo/workflows`: that proves no line."""
        ledgerread.learn_forge_runs(CONTROL, {"runs": {"lines": [{"key": "st-" + "a" * 32, "at": markers.iso(AT), "writer": {"workflow": "tick.yml", "run": 41, "place": "forge"}}]}})
        plan = self.planner()
        plan.take_runs([kept(41, path=".forgejo/workflows/tick.yml"), kept(42, path=".forgejo/workflows/tick.yml")])
        self.assertTrue(plan.run_ok(41, ("tick.yml",), at=AT))
        self.assertFalse(plan.run_ok(41, ("tick.yml",), at=AT + timedelta(minutes=1)), "another second than the store's line")
        self.assertFalse(plan.run_ok(42, ("tick.yml",), at=AT), "no line of its own in the store")

    def report(self, *asked):
        plan = self.planner()
        for run in asked:
            plan.run_ok(run, ("tick.yml",), at=AT)
        return plan.report()

    def test_a_recent_run_the_store_has_not_holds_act_back(self):
        self.keep(kept())
        said = self.report(OLD, LATER)
        self.assertIn(f"GitHub's run {LATER} may have begun", said["no_act"], "newer than every run the store has")
        self.assertIn(said["no_act"], " ".join(said["warnings"]))
        # One that ran for hours: the store has a newer one, from half an hour ago.
        self.keep(kept(LATER + 1))
        self.assertIn(str(LATER), self.report(OLD, LATER)["no_act"])

    def test_an_old_one_nobody_kept_is_said_and_holds_nothing(self):
        self.keep(kept(LATER, minutes=(-24 * 60, -24 * 60 + 5)))
        said = self.report(OLD, LATER)
        self.assertEqual(said["no_act"], "")
        self.assertIn(f"1 run(s) of GitHub's that ledger lines name are not in the session store, so their lines count for nothing: {OLD}", said["warnings"])
        self.keep(kept(LATER, minutes=(-23 * 60, -23 * 60 + 5)))
        self.assertTrue(self.report(OLD, LATER)["no_act"], "the next one began 23.5 hours ago")

    def named(self, *lines, now=fx.NOW, **more):
        """The plan's word when ledger lines of these hours before `now` name a run newer than all the store has."""
        plan = self.planner()
        plan.now = now
        for hours in lines:
            plan.run_ok(LATER, ("tick.yml",), at=None if hours is None else now - timedelta(hours=hours), **more)
        return plan.report()["no_act"]

    def test_the_last_run_before_the_move_ends_its_hold_with_its_lines_age(self):
        """After the move the store gets no newer run of GitHub's, so nothing else could end it."""
        self.keep(kept())
        self.assertIn(str(LATER), self.named(23))
        github.UNPROVEN_AT.clear()
        self.assertEqual(self.named(25), "")
        github.UNPROVEN_AT.clear()
        self.assertTrue(self.named(25, 23, 26), "its newest line decides")
        github.UNPROVEN_AT.clear()
        self.assertTrue(self.named(25, None), "a line nobody knows the time of")
        github.UNPROVEN_AT.clear()
        # An older one that is still recent is not hidden by it.
        github.UNPROVEN_RUNS.add((CONTROL, LATER - 1))
        self.assertIn(str(LATER - 1), self.named(25))

    def test_a_ticket_whose_run_is_not_there_holds_nothing(self):
        self.keep(kept())
        self.assertEqual(self.named(None, line=False), "", "the ticket is not trusted, and no work is done twice")
        self.assertTrue(self.named(1), "a line of the same run")
        self.assertTrue(self.named(None, line=False), "and the ticket doesn't take that back")

    def test_with_no_runs_from_the_store_or_not_all_of_them_it_holds(self):
        self.assertTrue(self.report(OLD)["no_act"])
        self.assertTrue(self.named(48), "a store without any is no proof that a line is old")
        self.assertTrue(self.report(OLD)["no_act"])
        self.keep(kept(LATER))
        github.KEPT_SHORT.add(CONTROL)
        self.assertIn("not all read", self.report(OLD)["no_act"])

    def test_nothing_is_said_when_every_run_is_known_nor_at_github(self):
        self.keep(kept())
        self.assertEqual((self.report(OLD)["no_act"], [w for w in self.report(OLD)["warnings"] if "run(s) of GitHub's" in w]), ("", []))
        github.UNPROVEN_RUNS.add((CONTROL, LATER))
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": ""}):
            self.assertEqual(self.report()["no_act"], "")


class Fetched(Case):
    def fetch(self, fails):
        reads = []

        def read(_broker, _path, ask, *_more, **_kwargs):
            reads.append(ask)
            if fails and len(reads) > 1:
                raise ledgers_fetch.NotDone("the account broker answered 503")
            return {"schema": 1, "runs": [kept(ask["ids"][0])], "more": True, "rest": ask["ids"][1:]} if len(ask["ids"]) > 1 else {"schema": 1, "runs": [kept(ask["ids"][0])]}
        parts = {"runs": {"lines": [{"body": markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "", run=run)} for run in (OLD, LATER)]}}
        with mock.patch.object(ledgers_fetch, "_read", side_effect=read), contextlib.redirect_stdout(io.StringIO()):
            runs = ledgers_fetch.fetch_runs("http://broker.test", CONTROL, parts, fx.NOW, with_jobs=False)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "ledgers.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"schema": 2, "run": 5, "job": "tick", "control": CONTROL, "ledgers": {}, "runs": runs}, handle)
            ledgerread.use_runs(path, 5)

    def test_a_read_cut_short_is_known_to_plan(self):
        self.fetch(fails=False)
        self.assertEqual((set(github.KEPT_RUNS), github.KEPT_SHORT), ({(CONTROL, OLD), (CONTROL, LATER)}, set()))
        github.KEPT_RUNS.clear()
        self.fetch(fails=True)
        self.assertEqual((set(github.KEPT_RUNS), github.KEPT_SHORT), ({(CONTROL, OLD)}, {CONTROL}))


class WithoutAToken(Case):
    """A work run's own checks (scripts/work.py) ask a client that has no token of GitHub's (agentlib/runtime.py `github_from_env`), not the tick's."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {"CONTROL_TOKEN": "the forge's own"}))
        self.gh = runtime.github_from_env("CONTROL_TOKEN")
        self.assertIsInstance(self.gh, runtime.OnTheForge)

    def test_a_run_that_just_ended_proves_its_lines(self):
        """Until 2026-12-25 one younger than KEPT_SETTLED_HOURS was asked of GitHub all the same, and the step ended."""
        self.keep(kept())
        self.enterContext(mock.patch.object(github, "_settled", return_value=False))
        self.assertTrue(self.counts())
        self.assertFalse(self.counts(minutes=25), "a line from after it ended; asked again, the store says the same")
        self.assertFalse(self.counts(files=("work.yml",)))
        self.gh.workflow_run("acme", CONTROL, OLD)["path"] = "changed"
        self.assertEqual(self.gh.workflow_run("acme", CONTROL, OLD)["path"], ".github/workflows/tick.yml")

    def test_one_the_store_has_not_is_an_error_and_never_none(self):
        self.keep(kept())
        for ask in (self.gh.workflow_run, self.gh.refresh_workflow_run):
            with self.assertRaises(github.GitHubError) as refused:
                ask("acme", CONTROL, LATER)
            self.assertEqual(refused.exception.status, 0)
            with self.assertRaises(github.GitHubError):
                ask("acme", "another", OLD)
        self.gh.close()

    def test_every_other_client_without_a_token_answers_nothing(self):
        self.keep(kept())
        gh = github.NoGitHub("no write token was minted for this tick")
        with mock.patch.object(github, "_settled", return_value=False):
            for ask in (gh.workflow_run, gh.refresh_workflow_run):
                with self.assertRaises(github.GitHubError):
                    ask("acme", CONTROL, OLD)

    def test_more_runs_than_one_read_takes_are_asked_in_parts_and_one_unread_is_never_not_there(self):
        """The store takes 2,000 numbers a read (sessions.py MAX_RUN_IDS).."""
        ids, asked = [*range(OLD, OLD + 2 * ledgers_fetch.RUN_IDS_A_READ), 27_900_000_000], []
        self.assertLessEqual(ledgers_fetch.RUN_IDS_A_READ, 2000)

        def fetch(fails):
            asked.clear()

            def read(_broker, _path, ask, *_more, **_kwargs):
                asked.append(len(ask["ids"]))
                if fails and len(asked) == 3:
                    raise ledgers_fetch.NotDone("the account broker answered 400")
                return {"schema": 1, "runs": [kept(run) for run in ask["ids"]]}
            parts = {"runs": {"lines": [{"body": markers.run_marker("start", "app", 7, fx.EPOCH, "new", 1, "", run=run)} for run in ids]}}
            with mock.patch.object(ledgers_fetch, "_read", side_effect=read), contextlib.redirect_stdout(io.StringIO()):
                return ledgers_fetch.fetch_runs("http://broker.test", CONTROL, parts, fx.NOW, with_jobs=False)
        whole = fetch(False)
        self.assertEqual((asked, len(whole["records"]), whole.get("short")), ([1000, 1000, 1], 2001, None))
        part = fetch(True)
        self.assertEqual((len(part["records"]), part["short"]), (2000, True))
        self.keep(*part["records"])
        self.assertEqual(self.gh.workflow_run("acme", CONTROL, OLD + 1999)["id"], OLD + 1999)
        with self.assertRaises(github.GitHubError):
            self.gh.workflow_run("acme", CONTROL, ids[-1])


class AtGitHub(Case):
    def test_its_tick_names_the_ended_runs_the_store_has_not(self):
        github.NOT_KEPT.clear()
        self.addCleanup(github.NOT_KEPT.clear)
        self.keep(kept())
        ended, gh = kept(LATER, "work.yml", (-300, -170)), github.GitHub("t")
        for run, answer in ((OLD, None), (LATER, ended), (LATER + 1, dict(ended, id=LATER + 1, created_at=markers.iso(datetime.now(timezone.utc)))), (LATER + 2, dict(ended, id=LATER + 2, status="in_progress"))):
            with mock.patch.object(gh, "get", return_value=answer):
                gh.workflow_run("acme", CONTROL, run)
        self.assertEqual(plan_script.not_kept_line(), f"1 ended run(s) that ledger lines name are not in the session store: {LATER} work.yml {ended['created_at']} {ended['updated_at']}")
        github.NOT_KEPT.clear()
        self.assertEqual(plan_script.not_kept_line(), "0 ended run(s) that ledger lines name are not in the session store.")


class Tick(alone.WithoutAToken):
    """scripts/plan.py as tick.yml runs it on the forge, with a start line in the ledger. The steps after it act on its file and tell
    the lead, the calls and the trackers from it: a plan nothing was done of must not be there."""
    # The tests of the class itself run in their own file.
    locals().update({name: None for name in dir(alone.WithoutAToken) if name.startswith("test")})

    def setUp(self):
        for held in (github.KEPT_RUNS, github.UNPROVEN_RUNS, github.UNPROVEN_AT, github.KEPT_SHORT):
            held.clear()
            self.addCleanup(held.clear)

    def test_a_plan_it_may_not_act_on_is_shown_and_not_left(self):
        start = {"id": 9001, "user": {"login": github.ACTIONS_BOT}, "created_at": markers.iso(AT), "updated_at": markers.iso(AT),
                 "body": markers.run_marker("start", "sandbox-work", 1, fx.EPOCH, "new", 1, "", run=OLD) + "\nnote"}
        for have, left in ((False, False), (True, True)):
            github.UNPROVEN_RUNS.clear()        # a tick is a process of its own
            github.UNPROVEN_AT.clear()
            if have:
                github.KEPT_RUNS[(CONTROL, OLD)] = kept(minutes=(-5, 5))
            with mock.patch.object(planner._Planner, "store_comments", lambda _self, name, *_a, **_k: [start] if name == "runs" else []):
                code, plan, said = self.tick(alone.BOTH, alone.forge())
            self.assertEqual((code, plan is not None), (0, left), said)
            self.assertEqual("::notice::Nothing of this plan is done: GitHub's run" in said, not left, said)
            self.assertNotIn("History:", said)

    def test_the_log_names_the_runs_it_takes_for_history(self):
        github.KEPT_RUNS[(CONTROL, OLD)] = kept(minutes=(-5, 5))
        for hours, history in ((23, False), (25, True)):
            github.UNPROVEN_RUNS.clear()
            github.UNPROVEN_AT.clear()
            wrote = markers.iso(datetime.now(timezone.utc) - timedelta(hours=hours))        # Plan goes by the real clock
            start = {"id": 9001, "user": {"login": github.ACTIONS_BOT}, "created_at": wrote, "updated_at": wrote,
                     "body": markers.run_marker("start", "sandbox-work", 1, fx.EPOCH, "new", 1, "", run=LATER) + "\nnote"}
            with mock.patch.object(planner._Planner, "store_comments", lambda _self, name, *_a, **_k: [start] if name == "runs" else []):
                code, plan, said = self.tick(alone.BOTH, alone.forge())
            self.assertEqual((code, plan is not None), (0, history), said)
            self.assertEqual("History: 1 run(s) of GitHub's" in said and f"from acting: {LATER}." in said, history, said)


class HowLongARunMayTake(unittest.TestCase):
    def test_a_run_named_by_a_line_that_is_history_has_ended(self):
        """An unfinished run is not in the store. Its lines hold the tick for homes.RECENT; were it still at work after that, the
        same work would be started beside it. So: every job of a run at its time limit, one after the other as they need each other,
        and the model's own at the highest limit business.yml may set."""
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".github", "workflows")
        for name in ("tick", "work", "review", "schedule"):
            with open(os.path.join(root, f"{name}.yml"), encoding="utf-8") as handle:
                jobs = yaml.safe_load(handle)["jobs"]

            def ends(job):
                needs, limit = jobs[job].get("needs") or [], jobs[job]["timeout-minutes"]
                if name == "tick":
                    limit = max(ticklimits.limits(limit))       # a run that moves a repository's tickets has longer than a tick
                elif not isinstance(limit, int):
                    self.assertEqual(limit, "${{ fromJSON(inputs.timeout_minutes) }}", f"{name}.yml {job}")
                    limit = max(config.LIMIT_RANGES[key][1] for key in ("timeout_minutes", "schedule_timeout_minutes"))
                return limit + max((ends(before) for before in ([needs] if isinstance(needs, str) else needs)), default=0)
            with self.subTest(name):
                self.assertLess(timedelta(minutes=max(map(ends, jobs))), homes.RECENT - timedelta(hours=8), "the rest is for waiting for machines")


if __name__ == "__main__":
    unittest.main()
