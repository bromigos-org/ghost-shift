"""What the next writer is given when a pull request stopped at its start
cap is started again (ticket 4831, narrowed by VECTOR 2026-12-23).

The hand-off ladder's first rung (agentlib/ladder.py, `again`) restarts a
pull request that used every start, instead of a resting stuck label
(tests/test_ladder.py, `test_a_fresh_stop_on_a_pull_request_climbs_instead_of_resting`,
counts the actions only). These tests follow that restart through the
planner, act's dispatch and the work run's own inputs (work.py
`read_inputs`), and hold what the writer receives:

  * the existing branch: a fix round on the same pull request, never the
    clean restart that closes it, and the run's branch is the pull
    request's head ref;
  * the saved session: kept work awaiting review carries the writer's
    session (docs/how-it-works.md, "The writer's session") into the next
    start's `prior`, and the run reads it back;
  * a refused fix round: the round the reviewer turned down is
    kept with its session, and the pull request's next fix round carries it
    on, a writer round from those commits, unless the pull request moved
    since it was kept.

    python3 -m unittest discover -s tests -p test_capped_pr_restart.py
"""

from __future__ import annotations

import dataclasses
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, SHA, SHA2, FakeGitHub

import act
import work
from agentlib import ladder, markers, planner

import test_ladder
import test_unstick as tu

ARCHIVE = "e" * 64
SESSION = {"artifact": 9002, "sha256": "d" * 64}
BRANCH = markers.branch_for(7)


class CappedPullRequestRestart(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.cfg = dataclasses.replace(fx.cfg(), accounts_source="broker")
        # The fixture's clock is 27 Nov 2026: the ladder's lines count from a day before it here (as tests/test_ladder.py).
        patcher = mock.patch.object(ladder, "LADDER_FROM", NOW - timedelta(days=1))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pull = self.gh.add_pull("app", 12, 7)
        self.gh.events[("app", 7)] = [fx.labeled("agent-ready")]
        self.gh.checks[("app", SHA)] = [fx.check("lint", conclusion="failure")]
        # Every start used: the first run and three fix runs (the cap is 4).
        self.starts = [fx.started("app", 7, mode="new" if n == 0 else "fix", at=fx.ago(minutes=90 - n)) for n in range(4)]
        self.gh.run_ledger(*self.starts)

    def plan(self) -> dict:
        policy = tu.pol(tu.LADDER)
        return planner.build_plan(self.cfg, self.gh, NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                                  lead={"requests": [], "policy": policy, "autostart": True})

    def restarted(self):
        """The tick's Unstick line for the ladder's restart of pull request #12, as tick 1 below plans it."""
        self.gh.state_issue("Unstick", 88, [test_ladder.line("app#7", "again", fx.ago(minutes=60), where="pr", pr=12)])

    def dispatched(self, plan: dict) -> tuple[FakeGitHub, dict]:
        """Act carries out the plan's work action: (the repository's fake, the inputs the work run was dispatched with)."""
        (start,) = [a for a in plan["actions"] if a["type"] == "work"]
        write, control = FakeGitHub(), FakeGitHub()
        write.add_repo("app")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            act.Actor(self.cfg, write, control, "main").run({"actions": [start]})
        (sent,) = [entry[3] for entry in control.log if entry[0] == "dispatch"]
        return write, sent

    def run_inputs(self, sent: dict) -> dict:
        """What the work run itself reads from that dispatch (work.py `read_inputs`, one IN_ variable per input)."""
        env = {f"IN_{key.upper()}": value for key, value in sent.items() if key != "nonce"}
        with mock.patch.dict(os.environ, {"PATH": os.environ.get("PATH", ""), **env}, clear=True):
            return work.read_inputs(self.cfg, 2)

    def test_the_capped_pull_request_is_restarted_by_the_ladder_not_marked_stuck(self):
        p = self.plan()
        self.assertEqual([a for a in p["actions"] if a["type"] in ("stuck", "work")], [], "neither a resting stuck label nor a fifth start")
        (move,) = [a for a in p["actions"] if a["type"] == "unstick"]
        self.assertEqual((move["move"], move["reset"], move["where"], move["pr"], move["issue"]), ("again", True, "pr", 12, 7))

    def test_after_the_restart_the_next_writer_gets_the_existing_branch(self):
        self.restarted()
        p = self.plan()
        (start,) = [a for a in p["actions"] if a["type"] == "work"]
        # A fix round on the same pull request, by the same writer (rung 1): not the clean restart, which closes it.
        self.assertEqual((start["mode"], start["pr"], start["label_number"], start["ledger_mode"], start["family"]), ("fix", 12, 12, "fix", "claude"))
        self.assertNotIn("restart", start, "a clean restart would close pull request #12")
        self.assertNotIn("stale_branch", start)
        self.assertEqual(self.pull["head"]["ref"], BRANCH)
        write, sent = self.dispatched(p)
        self.assertEqual([e for e in write.log if e[0] in ("close_pull", "delete_branch")], [], "pull request #12 and its branch stay")
        self.assertEqual((sent["mode"], sent["pr"], sent["issue"]), ("fix", "12", "7"))
        inputs = self.run_inputs(sent)
        self.assertEqual((inputs["mode"], inputs["pr"], inputs["branch"], inputs["round"]), ("fix", 12, BRANCH, 1))

    def test_after_the_restart_the_next_writer_gets_the_saved_session(self):
        self.restarted()
        # The restarted writer's run (start 5) finished its fix, but the reviewer could not answer: its work is kept,
        # awaiting review, with the writer's session beside it (work.py `keep_record`, then the kept line).
        run = fx.register(8811, "work.yml", "work app#7 fix a5", created=fx.ago(minutes=55))
        self.gh.run_ledger(*self.starts, fx.started("app", 7, mode="fix", at=fx.ago(minutes=55)))
        kept = markers.kept_marker("app", 7, 5, run, 9001, ARCHIVE, SHA2, SHA, "none", [run], False, SESSION, pending_review=True)
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA2, "unavailable", "unknown", run=run, at=fx.ago(minutes=45)),
                                           fx.comment(kept, user=ACTIONS_BOT, at=fx.ago(minutes=40))])
        p = self.plan()
        (start,) = [a for a in p["actions"] if a["type"] == "work"]
        prior = f"{run}.9001.{ARCHIVE}.{SHA2}.{SHA}.none.r{SESSION['artifact']}.{SESSION['sha256']}"
        self.assertEqual((start["mode"], start["pr"], start["reason"], start["family"]), ("fix", 12, "resume", "claude"))
        self.assertEqual(start["resume"], {"prior": prior}, "the kept archive and the writer's session")
        self.assertNotIn("restart", start)
        write, sent = self.dispatched(p)
        self.assertEqual([e for e in write.log if e[0] in ("close_pull", "delete_branch")], [])
        self.assertEqual((sent["pr"], sent["prior"]), ("12", prior))
        inputs = self.run_inputs(sent)
        self.assertEqual((inputs["mode"], inputs["pr"], inputs["branch"], inputs["round"]), ("fix", 12, BRANCH, 2))
        self.assertEqual(work.prior_of(inputs)["session"], SESSION, "the run restores and resumes this session")
        self.assertEqual(work.prior_of(inputs)["head"], SHA2)

    def refused_round(self) -> tuple[int, str]:
        """The restarted writer's run (start 5) finished its fix, and the reviewer turned it down: its work is kept, not
        awaiting review and not converging, with the writer's session beside it (work.py `keep_record`, then the kept
        line). (the run, the `prior` its next start should name)"""
        self.restarted()
        run = fx.register(8812, "work.yml", "work app#7 fix a5", created=fx.ago(minutes=55))
        self.gh.run_ledger(*self.starts, fx.started("app", 7, mode="fix", at=fx.ago(minutes=55)))
        kept = markers.kept_marker("app", 7, 5, run, 9001, ARCHIVE, SHA2, SHA, "none", [run], False, SESSION)
        self.gh.state_issue("Reviews", 2, [
            fx.ledger("app", 7, SHA2, "request_changes", "medium", reasons=("[new] scripts/x.py:3 still drops the empty case.",),
                      run=run, at=fx.ago(minutes=45)),
            fx.comment(kept, user=ACTIONS_BOT, at=fx.ago(minutes=40))])
        return run, f"{run}.9001.{ARCHIVE}.{SHA2}.{SHA}.none.r{SESSION['artifact']}.{SESSION['sha256']}"

    def test_after_the_restart_a_refused_fix_round_is_carried_on_with_its_session(self):
        _run, prior = self.refused_round()
        p = self.plan()
        (start,) = [a for a in p["actions"] if a["type"] == "work"]
        self.assertEqual((start["mode"], start["pr"], start["reason"], start["family"]), ("fix", 12, "resume", "claude"))
        self.assertEqual(start["resume"], {"prior": prior}, "the refused round's kept archive and the writer's session")
        self.assertNotIn("restart", start)
        write, sent = self.dispatched(p)
        self.assertEqual([e for e in write.log if e[0] in ("close_pull", "delete_branch")], [])
        self.assertEqual((sent["mode"], sent["pr"], sent["prior"], sent["reason"]), ("fix", "12", prior, "resume"))
        inputs = self.run_inputs(sent)
        self.assertEqual((inputs["mode"], inputs["pr"], inputs["branch"], inputs["round"]), ("fix", 12, BRANCH, 2))
        self.assertEqual(work.prior_of(inputs)["session"], SESSION, "the run restores and resumes this session")
        self.assertEqual(work.prior_of(inputs)["head"], SHA2, "the refused round's own commits, not the pull request's head")

    def test_a_refused_fix_round_is_carried_on_once(self):
        _run, _prior = self.refused_round()
        # The round that carried it on has started since the kept line: the kept work is used up.
        self.gh.run_ledger(*self.starts, fx.started("app", 7, mode="fix", at=fx.ago(minutes=55)),
                           fx.started("app", 7, mode="fix", at=fx.ago(minutes=30)))
        p = self.plan()
        for start in [a for a in p["actions"] if a["type"] == "work"]:
            self.assertNotIn("resume", start)

    def test_a_refused_fix_round_is_not_carried_on_when_the_pull_request_moved(self):
        _run, _prior = self.refused_round()
        # A push to the pull request since the round was kept: its commits no longer start where the pull request is.
        self.pull["head"]["sha"] = "f" * 40
        self.gh.checks[("app", "f" * 40)] = [fx.check("lint", conclusion="failure")]
        p = self.plan()
        (start,) = [a for a in p["actions"] if a["type"] == "work"]
        self.assertEqual((start["mode"], start["pr"]), ("fix", 12))
        self.assertNotIn("resume", start, "a fix round from the pull request as it is now")
        self.assertNotEqual(start["reason"], "resume")


if __name__ == "__main__":
    unittest.main()
