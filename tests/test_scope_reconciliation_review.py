"""Review fetch, report and archive carry only freshly reconciled acceptance."""
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path
from unittest import mock

import fake_github as fx
import review
import test_scope_reconciliation as lifecycle
import test_review_and_schedule as reviews
import test_act_and_work as work_tests
from agentlib import controlpaths, effectivescope, markers, unstick


class Review(reviews.Base):
    module = review

    def setUp(self):
        super().setUp()
        case = lifecycle.Reconciliation()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.append()
        self.case = case
        self.gh = case.gh
        self.tokens = {"GH_TOKEN": self.gh, "CONTROL_TOKEN": self.gh}
        self.run = fx.review_run("app", 12, fx.SHA)
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=fx.SHA, IN_ACCOUNT="1", IN_TASK_HASH=case.target.task_hash,
                 IN_EPOCH=fx.EPOCH, GITHUB_RUN_ID=str(self.run), IN_AUTHOR_FAMILY="gpt")
        # This case exercises the actual fetch/report code; no model or GitHub service is called.
        mock.patch.object(review.runtime, "run_id", return_value=self.run).start()

    def fetched(self):
        self.assertEqual(review.fetch(), 0)
        self.env(IN_REPO="app", IN_PR="12", IN_SHA=fx.SHA, IN_ACCOUNT="1", IN_TASK_HASH=self.case.target.task_hash,
                 IN_EPOCH=fx.EPOCH, GITHUB_RUN_ID=str(self.run), SCOPE_DIGEST=self.outputs["scope_digest"],
                 REVIEW_TASK_HASH=self.outputs["task_hash"])
        self.assertEqual(self.outputs["scope_digest"], self.case.receipt.id)

    def answer(self, outcome):
        meta = json.loads(self.get("agent-review", "meta.json"))
        self.put("agent-review", "engine.json", {"status": "ok", "engine": "gate"})
        self.put("agent-review", "answer.txt", fx.answer(outcome, "low", ["The exact path lookup is covered."], reviewed=meta["changed"]))

    def test_fetch_cannot_carry_old_gate_and_report_records_current_scope(self):
        with mock.patch.object(review, "in_run_approval", side_effect=AssertionError("old gate must not be reused")):
            self.fetched()
        self.assertNotIn("carried", json.loads(self.get("agent-review", "meta.json")))
        self.assertIn(self.case.fields["done_when"], self.get("agent-review", "prompt.md"))
        for outcome in ("approve", "request_changes"):
            self.answer(outcome)
            self.assertEqual(review.report(), 0)
            posted = [row[3] for row in self.gh.log if row[0] == "comment" and row[1] == fx.CONTROL]
            marker = markers.parse_review_marker(posted[-1])
            self.assertEqual((marker["scope"], marker["verdict"]), (self.case.receipt.id, outcome))

    def test_decision_or_head_change_after_fetch_prevents_report_write(self):
        self.fetched()
        self.answer("approve")
        self.gh.pulls[("app", 12)]["head"]["sha"] = fx.SHA2
        with self.assertRaises(effectivescope.ScopeError):
            review.report()
        self.assertEqual(self.gh.log, [])

        self.gh.pulls[("app", 12)]["head"]["sha"] = fx.SHA
        body = unstick.comment(("app", 7), "blocked", "drop", False, "issue", 0, "f" * 32, fx.TICK_RUN,
                               {"why": "Stop the old change", "done_when": "", "title": ""}, None)
        self.gh.comment_map[(fx.CONTROL, 90)].append(fx.comment(body, user=fx.ACTIONS_BOT, at=markers.iso(fx.NOW)))
        with self.assertRaises(effectivescope.ScopeError):
            review.report()
        self.assertEqual(self.gh.log, [])

    def test_actual_review_archive_contains_closed_helpers_and_imports(self):
        self.fetched()
        source = Path(__file__).resolve().parents[1]
        with mock.patch.object(review.config, "repo_root", return_value=str(source)):
            self.assertEqual(review.handover(), 0)
        destination = Path(self.tmp.name) / "unpacked"
        destination.mkdir()
        with tarfile.open(Path(self.tmp.name) / "review-work.tar") as archive:
            archive.extractall(destination, filter="data")
        for name in ("scopeanchor", "scopereconcile"):
            relative = f"scripts/agentlib/{name}.py"
            self.assertTrue(controlpaths.control_closed(relative))
            self.assertEqual((destination / "control" / relative).read_bytes(), (source / relative).read_bytes())
        result = subprocess.run([sys.executable, "-c", "from agentlib import scopeanchor, scopereconcile; print(scopeanchor.Target.__name__, scopereconcile.Receipt.__name__)"],
                                env={"PYTHONPATH": str(destination / "control/scripts")},
                                cwd=destination, capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr), (0, "Target Receipt", ""))

    def test_same_commit_on_another_pull_cannot_borrow_the_receipt(self):
        self.gh.add_pull("app", 13, 7)
        self.env(IN_REPO="app", IN_PR="13", IN_SHA=fx.SHA, IN_ACCOUNT="1", IN_TASK_HASH=self.case.target.task_hash,
                 IN_EPOCH=fx.EPOCH, GITHUB_RUN_ID=str(self.run))
        with self.assertRaises(effectivescope.ScopeError):
            review.fetch()
        self.assertEqual(self.gh.log, [])


class RuntimeArchive(work_tests.WorkBase):
    def test_actual_agent_input_archive_can_import_both_closed_helpers(self):
        source = Path(__file__).resolve().parents[1]
        url = self.remote()
        self.env(GH_TOKEN="read-token-value")
        with mock.patch.object(work_tests.work, "remote_url", return_value=url), mock.patch.object(work_tests.work.config, "repo_root", return_value=str(source)):
            self.assertEqual(work_tests.work.prepare(), 0)
        destination = Path(self.tmp.name) / "unpacked"
        destination.mkdir()
        with tarfile.open(Path(self.tmp.name) / "agent-in.tar") as archive:
            archive.extractall(destination, filter="data")
        for name in ("scopeanchor", "scopereconcile"):
            relative = f"scripts/agentlib/{name}.py"
            self.assertTrue(controlpaths.control_closed(relative))
            self.assertEqual((destination / "control" / relative).read_bytes(), (source / relative).read_bytes())
        result = subprocess.run([sys.executable, "-c", "from agentlib import scopeanchor, scopereconcile; print(scopeanchor.Target.__name__, scopereconcile.Receipt.__name__)"],
                                env={"PYTHONPATH": str(destination / "control/scripts")},
                                cwd=destination, capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr), (0, "Target Receipt", ""))
