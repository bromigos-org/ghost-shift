"""The tick's Act reads the store's ledgers it fetched (2026-12-15: an Act read the
Reviews and Unstick ledgers whole from GitHub for each queued merge and each of
VECTOR's narrowings, 558 calls, 376 of them pages of comments, in 7 minutes; the
next ticks queued behind it for 23 minutes)."""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import act  # noqa: E402
import fake_github  # noqa: E402
from agentlib import ledgerread, reviewguard  # noqa: E402


class ActLedgers(unittest.TestCase):
    def test_the_tick_hands_act_its_ledgers_file(self):
        with open(os.path.join(ROOT, ".github", "workflows", "tick.yml"), encoding="utf-8") as handle:
            text = handle.read()
        step = text.split("      - name: Act\n", 1)[1].split("\n      - name: ", 1)[0]
        self.assertIn('--ledgers "$RUNNER_TEMP/ledgers.json"', step)

    def test_act_takes_this_runs_file_before_it_acts(self):
        taken = []
        with mock.patch.object(act.ledgerread, "use_file", side_effect=lambda path, run, job="ledgers", **kw: taken.append((path, run, job)) or "fetched"), \
                mock.patch.object(act.runtime, "require_enabled"), mock.patch.object(act.config, "load", side_effect=SystemExit(9)), \
                mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "77", "GITHUB_JOB": "tick"}):
            with self.assertRaises(SystemExit):
                act.main(["plan.json", "--ledgers", "/tmp/ledgers.json"])
        self.assertEqual(taken, [], "read after the plan, so a bad plan reads nothing")
        source = open(os.path.join(ROOT, "scripts", "act.py"), encoding="utf-8").read()
        body = source.split("def main(", 1)[1]
        self.assertLess(body.index('ledgerread.use_file(files["--ledgers"]'), body.index("actor.run(plan)"))

    def test_the_approval_check_reads_only_this_commits_verdicts(self):
        source = open(os.path.join(ROOT, "scripts", "agentlib", "reviewguard.py"), encoding="utf-8").read()
        self.assertIn('ledgerread.matching(control, cfg, "Reviews", f"sha={head}")', source)
        self.assertEqual(source.count("verdict_lines(control, cfg, approval.head)"), 2, "both merge checks read them so")
        self.assertNotIn('runtime.ledger_comments(control, cfg, "Reviews", direct=True, strict=True)', source)
        self.assertIs(reviewguard.ledgerread, ledgerread)


class LinesInTheStore(unittest.TestCase):
    """The tick's own ledgers once they are the store's alone: each line goes there and none is a comment; a line not
    kept stops what it was to record, as a comment GitHub refused did."""

    def setUp(self):
        self.gh = fake_github.FakeGitHub()
        self.gh.repos.append(fake_github.repo(fake_github.CONTROL))
        self.cfg = fake_github.cfg()
        self.actor = act.Actor(self.cfg, self.gh, self.gh, "main")
        self.kept = []

    def run_plan(self, action, append):
        with mock.patch.object(act.ledgerwrite, "append", append), mock.patch.object(act.runtime, "now", lambda: fake_github.NOW), \
                mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "77"}):
            self.actor.run({"actions": [action], "waiting": [{"item": "app#1", "kind": "queue"}]})

    def acts(self):
        entry = {"act": "generate_image", "arguments": {"prompt": "x"}, "why": "w"}
        return {"type": "make_act", "key": "schedule/a/5/0", "run": 5, "number": 7, "entry": entry, "why": "asked for"}

    def test_each_goes_by_the_one_write_path(self):
        with mock.patch.object(act.actrequests, "comment", lambda key, run, entry, note: f"act {key} {run}"):
            self.run_plan(self.acts(), lambda gh, cfg, title, line, body="": self.kept.append((title, line.split("\n")[0][:30], bool(body))))
        self.assertEqual(self.kept, [("Acts", "act schedule/a/5/0 77", True), ("Waits", "<!-- agent-waits run=77 at=202", True)])
        self.assertEqual(len(self.actor.tracker_creates), 1)
        self.assertEqual([entry for entry in self.gh.log if entry[0] == "comment"], [], "no comment")

    def test_an_act_whose_line_is_not_written_is_not_made(self):
        def refuse(*_args, **_kw):
            raise act.ledgerwrite.NotWritten("a line was not written: the store is away")
        with mock.patch.object(act.actrequests, "comment", lambda *a: "act"):
            self.run_plan(self.acts(), refuse)
        self.assertEqual(self.actor.tracker_creates, [])
        self.assertIn(("make_act failed", "None#7", "503 a line was not written: the store is away"), self.actor.results)
        self.assertEqual(self.actor.failed, 2, "the act and the tick's Waits line")

    def test_an_act_whose_answer_was_lost_goes_on_and_a_proposal_does_not(self):
        """The line may be kept, and a kept key is never planned again. The broker knows an act's key across restarts; a
        proposal's it keeps in memory alone."""
        def lost(*_args, **_kw):
            raise act.ledgerwrite.NotWritten("no answer", maybe=True)
        with mock.patch.object(act.actrequests, "comment", lambda *a: "act"), mock.patch.object(act.adminrequests, "comment", lambda *a: "proposal"):
            self.run_plan(self.acts(), lost)
            self.assertEqual([item["item"]["key"] for item in self.actor.tracker_creates], ["schedule/a/5/0"])
            self.run_plan({"type": "propose_admin", "key": "schedule/b/5/1", "run": 5, "number": 7, "proposal": {"why": "w", "arguments": {}}, "why": "x"}, lost)
        self.assertEqual(len(self.actor.tracker_creates), 1)


if __name__ == "__main__":
    unittest.main()
