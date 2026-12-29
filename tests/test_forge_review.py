"""A ghost's approved change through the lab forge (F4, control#2863; docs/
merge-queue.md, "The lab forge's lane"): with its project's `forge_review`,
the finish job records the change on its issue (the engine's `agent-lab`
record and the `agent-lab-pr` label) instead of pushing to GitHub; the lab
merge queue's lane reads that record, opens the lab PR as the ghosts and
ships one pull request. The planner holds the issue meanwhile, follows the
lab-shipped pull request back to the trackers, counts its merge, and starts
again when the lane takes it out. Business-neutral: made-up fixtures only."""
import importlib.util
import os
import re
import unittest
from pathlib import Path
from unittest import mock

import fake_github as fx
from fake_github import NOW, FakeGitHub
from agentlib import mergequeue, planner, projects

import work

HERE = os.path.dirname(os.path.abspath(__file__))
HEAD = "a1" * 20


def lane_module():
    """The lab merge queue's own parser, from mergequeue/merge_queue.py."""
    path = os.path.join(HERE, "..", "mergequeue", "merge_queue.py")
    if not os.path.exists(path):
        raise unittest.SkipTest("no mergequeue/ here (the suite as a copy)")
    spec = importlib.util.spec_from_file_location("merge_queue_lane", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, "lab_record"):
        raise unittest.SkipTest("the lab merge queue's lane (control#3522) is not on this branch's main yet")
    return module


def plan(gh):
    return planner.build_plan(fx.cfg(), gh, NOW, 2, ())


def works(p):
    return [a for a in p["actions"] if a["type"] == "work"]


def waiting(p, number):
    return [w for w in p["waiting"] if w["number"] == number]


def shipped(number, state="open", merged=False, labels=(mergequeue.SHIPPED_LABEL,), user="bromigos-merge-queue[bot]", lab="https://forge.lab/x-work/app/pulls/5"):
    body = f"What it does.\n\nLab PR: {lab}\n\nShipped by the lab merge queue.\n<!-- forge-ship {{\"forge\":5}} -->"
    return {"number": number, "state": "open" if state == "open" else "closed", "merged_at": "2026-12-16T11:00:00Z" if merged else None,
            "closed_at": None if state == "open" else "2026-12-16T11:00:00Z", "labels": [{"name": l} for l in labels], "user": {"login": user},
            "body": body, "head": {"ref": "agent/issue-7", "sha": HEAD}}


class TheSwitch(unittest.TestCase):
    def test_projects_yml_forge_review_is_true_or_false_and_off_by_default(self):
        base = "projects:\n  app:\n    status: paused\n    about: \"An app for testing.\"\n    visibility: private\n"
        self.assertFalse(projects.parse(base).get("app").forge_review)
        self.assertTrue(projects.parse(base + "    forge_review: true\n").get("app").forge_review)
        with self.assertRaises(projects.ProjectsError):
            projects.parse(base + "    forge_review: \"yes\"\n")


class TheRecord(unittest.TestCase):
    def test_the_lane_reads_exactly_what_the_finish_job_writes(self):
        mq = lane_module()
        text = work.lab_record(HEAD, "Make <it> so", "Approved by Ruth.", 4242) + "\nWhat it does.\n\nCloses #7"
        rec, body = mq.lab_record(text)
        self.assertEqual((rec["head"], rec["title"], rec["review"], rec["run"]), (HEAD, "Make <it> so", "Approved by Ruth.", 4242))
        self.assertEqual(body, "What it does.\n\nCloses #7")
        self.assertNotIn("<it>", text.splitlines()[0], "nothing in the record can end its comment")
        self.assertEqual(mq.LAB_LABEL, work.LAB_LABEL)
        self.assertEqual(mq.LAB_LABEL, mergequeue.LAB_LABEL)
        self.assertEqual(mq.FORGE_LABEL, mergequeue.SHIPPED_LABEL)
        record_line = mq.forge_record(forge=5, head=HEAD, sha=HEAD, issue=7, at=1.0)
        self.assertTrue(mergequeue.lab_shipped({"labels": [{"name": mergequeue.SHIPPED_LABEL}], "user": {"login": "q[bot]"}, "body": record_line}))

    def test_a_record_that_is_not_one(self):
        mq = lane_module()
        for text in ("<!-- agent-lab {\"head\": \"x\"} -->\n", "text first\n" + work.lab_record(HEAD, "t", "r", 1), work.lab_record(HEAD, " ", "r", 1)):
            self.assertEqual(mq.lab_record(text), (None, ""))


class WhoGoesThroughTheLab(unittest.TestCase):
    def setUp(self):
        self.inputs = {"mode": "new", "issue": 7, "repo": "app", "branch": "agent/issue-7"}
        self.run = {"forge": {"branch": "agent/issue-7", "head": HEAD}}
        self.check = {"head": HEAD}
        self.taken = {"branch.bundle": "/bundle"}
        for patch in (mock.patch.object(work, "forge_review_on", return_value=True),
                      mock.patch.object(work, "forge_handed", side_effect=lambda run, inputs, bundle: run.get("forge"))):
            patch.start()
            self.addCleanup(patch.stop)

    def eligible(self, **changes):
        inputs = {**self.inputs, **changes.pop("inputs", {})}
        return work.lab_eligible(inputs, changes.pop("run", self.run), {**self.check, **changes.pop("check", {})}, self.taken, changes.pop("ready", []))

    def test_new_work_handed_to_the_forge_at_the_checked_head(self):
        self.assertTrue(self.eligible())

    def test_not_a_fix_an_item_without_an_issue_a_gated_path_or_a_ready_patch(self):
        self.assertFalse(self.eligible(inputs={"mode": "fix"}))
        self.assertFalse(self.eligible(inputs={"issue": 0, "subject": "plane:ACME-4"}))
        self.assertFalse(self.eligible(check={"gated": True}))
        self.assertFalse(self.eligible(ready=[{"path": "x"}]))
        self.assertFalse(self.eligible(check={"same_head": True}))

    def test_not_when_the_forge_has_other_commits_or_another_runs_wip_branch(self):
        self.assertFalse(self.eligible(run={"forge": {"branch": "agent/issue-7", "head": "b2" * 20}}))
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "41"}):
            self.assertFalse(self.eligible(run={"forge": {"branch": "wip/issue-7/run-1.1", "head": HEAD}}))
            self.assertFalse(self.eligible(run={"forge": {"branch": "wip/issue-8/run-41.1", "head": HEAD}}))
        self.assertFalse(self.eligible(run={}))

    def test_its_own_wip_branch_when_an_earlier_attempts_work_held_the_tickets(self):
        # 2026-12-16, control#3485: the forge refused the handoff push (an earlier attempt's work was on
        # agent/issue-3485), the work went to the run's WIP branch, and the change went to GitHub instead.
        run = {"forge": {"branch": "wip/issue-7/run-41.1", "head": HEAD}}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "41"}):
            self.assertTrue(self.eligible(run=run))
            self.assertEqual(work.lab_branch(self.inputs, run, self.check, self.taken), "wip/issue-7/run-41.1")
        first = work.lab_record(HEAD, "t", "r", 41, "wip/issue-7/run-41.1").splitlines()[0]
        self.assertIn('"branch":"wip/issue-7/run-41.1"', first)
        self.assertNotIn("branch", work.lab_record(HEAD, "t", "r", 41, "agent/issue-7"))

    def test_not_when_its_project_says_nothing(self):
        with mock.patch.object(work, "forge_review_on", return_value=False):
            self.assertFalse(self.eligible())

    def test_the_setting_decides_only_where_new_approved_work_goes(self):
        """What is in the lane when it goes off stays the lane's to its end: nothing else in the engine or the queue asks for it."""
        root = Path(work.__file__).resolve().parents[1]
        asks = {}
        for path in (*root.glob("scripts/**/*.py"), *root.glob("mergequeue/*.py")):
            for line in path.read_text(encoding="utf-8").splitlines():
                if re.search(r"forge_review_on\(|project\.forge_review\b", line):
                    asks.setdefault(path.name, []).append(line.strip())
        self.assertEqual(asks, {"work.py": ["def forge_review_on(repo: str) -> bool:", "return bool(project is not None and project.forge_review)",
                                            'if not forge_review_on(inputs["repo"]):']})


class ThePlanner(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")

    def test_an_issue_in_the_lab_waits_and_nothing_starts(self):
        self.gh.add_issue("app", 7, labels=("agent-ready", mergequeue.LAB_LABEL))
        p = plan(self.gh)
        self.assertEqual(works(p), [])
        (found,) = waiting(p, 7)
        self.assertEqual(found["kind"], "lab-pr")

    def test_one_that_waits_days_there_for_a_persons_approval_stays_as_it_is(self):
        """A protected file on our forge waits for a listed person (docs/security.md, "Two approvals"): visible, never started
        again, closed, labelled stuck, dropped or handed on as stalled, however long it takes."""
        for hours in (1, 30, 24 * 9):
            gh = FakeGitHub()
            gh.add_repo("app")
            gh.add_issue("app", 7, labels=("agent-ready", mergequeue.LAB_LABEL), labeled_at=fx.ago(hours=hours))
            p = plan(gh)
            self.assertEqual([a for a in p["actions"] if 7 in (a.get("number"), a.get("issue"))], [], hours)
            self.assertEqual([w["kind"] for w in waiting(p, 7)], ["lab-pr"], hours)
            self.assertNotIn("app#7", str(p.get("stalled") or ""))

    def test_its_lab_shipped_pull_request_holds_it_and_is_followed_back_with_the_lab_pr(self):
        self.gh.add_issue("app", 7, labels=("agent-ready", mergequeue.LAB_LABEL))
        self.gh.branch_pulls[("app", "agent/issue-7")] = [shipped(31)]
        self.gh.pulls[("app", 31)] = shipped(31)      # its body, which a batched read leaves out
        p = plan(self.gh)
        (found,) = waiting(p, 7)
        self.assertEqual(found["kind"], "has-pr")
        self.assertIn("shipped from the lab forge, it merges through the merge queue", found["why"])

    def test_taken_out_by_the_lane_it_starts_again(self):
        # The lane closed its pull request and took the label off.
        self.gh.add_issue("app", 7, labels=("agent-ready",), labeled_at=fx.ago(hours=3))
        self.gh.branch_pulls[("app", "agent/issue-7")] = [shipped(31, state="closed")]
        self.assertEqual(len(works(plan(self.gh))), 1)

    def test_a_person_closing_a_lookalike_still_holds_it(self):
        self.gh.add_issue("app", 7, labels=("agent-ready",), labeled_at=fx.ago(hours=3))
        self.gh.branch_pulls[("app", "agent/issue-7")] = [shipped(31, state="closed", user="someone")]
        p = plan(self.gh)
        self.assertEqual(works(p), [])
        self.assertEqual(waiting(p, 7)[0]["kind"], "has-pr")

    def test_lab_shipped_needs_its_label_its_record_and_an_app(self):
        self.assertTrue(mergequeue.lab_shipped(shipped(31)))
        self.assertFalse(mergequeue.lab_shipped(shipped(31, labels=())))
        self.assertFalse(mergequeue.lab_shipped(shipped(31, user="mallory")))
        self.assertFalse(mergequeue.lab_shipped({**shipped(31), "body": "no record"}))
        no_body = {k: v for k, v in shipped(31).items() if k != "body"}
        self.assertTrue(mergequeue.lab_shipped(no_body), "a batched read has no body: the label and the App decide")
        self.assertEqual(mergequeue.lab_link(shipped(31)), "https://forge.lab/x-work/app/pulls/5")
        self.assertEqual(mergequeue.lab_link({**shipped(31), "body": "Lab PR: x-work/app#5 on the lab forge"}), "")


if __name__ == "__main__":
    unittest.main()
