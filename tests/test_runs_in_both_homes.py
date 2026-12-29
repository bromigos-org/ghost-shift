"""What a run's clean jobs do, once more with its repository on the lab forge:
the same tests as test_act_and_work.py and test_review_and_schedule.py, with
the same expectations. Their client is agentlib/homes.py's own, and GitHub
fails the test when anything about the repository is asked of it.
"""
import json
import os
import shutil
import unittest
from unittest import mock

from fake_github import BOT, SHA

from agentlib import controlpaths, handoff, homes
import work
from test_act_and_work import FIX, NEW, RECEIPT, WorkBase, Stages, commit, fx, sh
from test_homes import NeverAsked, registry
from test_review_and_schedule import Review

ASKED: list = []


class Noted:
    """The forge's client or its writer, by what the tests' GitHub holds; what it is asked is noted."""

    def __init__(self, gh, kind):
        self._gh, self._kind = gh, kind

    def __getattr__(self, name):
        ASKED.append((self._kind, name))
        return getattr(self._gh, name)

    def repo(self, owner, repo):
        return {"id": 9, "full_name": f"{owner}/{repo}", **self._gh.repo(owner, repo)}


def there(gh, cfg, variable="FORGE_READ_PASS_FILE", writes=False, _registry=None):
    return homes.ByHome(NeverAsked(gh, *MOVED), Noted(gh, "read"), registry(**{name: "forge" for name in MOVED}), cfg.org, write=Noted(gh, "write") if writes else None)


MOVED = ("app",)


class OnTheForge:
    def setUp(self):
        ASKED.clear()
        patch = mock.patch.object(homes, "by_pass", there)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()


class WorkOnTheForge(OnTheForge, Stages):
    """Publishing alone differs: nothing is pushed to GitHub and no pull request opened there. The job `labpr` has the
    broker open it, from the file finish writes."""

    def finish(self, *args, **kwargs):
        self.lab_file = os.path.join(self.tmp.name, "lab-pr", "lab-pr.json")
        with self.on_forge() if self.held else mock.patch.object(work, "forge_handed", return_value=None):
            super().finish(*args, LAB_PR_FILE=self.lab_file, **kwargs)
        self.assertEqual((self.pushes[self.seen:], [e for e in self.gh.did("create_pull") if e not in self.made]), ([], []), "GitHub's copy is never written to")
        if os.path.exists(self.lab_file) and self.as_done:
            # What the broker does with the file, in the words the tests above look for.
            said = self.filed()
            self.pushes.append((said["head"], f"agent/issue-{said['issue']}", "https://github.com/acme/app.git", "a-github-token"))
            if not self.gh.branch_pulls.get(("app", "agent/issue-7")):
                self.gh.log.append(("create_pull", said["repo"], said["title"].replace("@ ", "@\u200b"), said["text"], f"agent/issue-{said['issue']}", "main"))
            if not kwargs.get("IN_PR"):
                self.gh.log += [("add_labels", said["repo"], 31, (label,)) for label in said["labels"]]
            os.unlink(self.lab_file)
        self.seen, self.made = len(self.pushes), self.gh.did("create_pull")

    # The same but for GitHub's number of a new pull request, or about the copy on GitHub: said by the tests below.
    test_a_published_change_leaves_a_pushed_note_and_a_fix_round_none = None
    test_a_run_turned_down_with_commits_says_they_are_not_kept_and_uses_its_receipt_without_a_note = None
    test_a_ready_patch_goes_on_the_issue_and_holds_the_rest_for_a_person = None
    test_published_work_writes_down_the_tickets_no_reviewer_struck = None
    test_the_last_non_answer_of_review_tries_pushes_it_for_the_checks = None
    test_the_pull_request_and_the_run_record_carry_the_receipt = None
    test_with_forge_review_approved_work_goes_through_the_lab_and_not_to_github = None
    test_with_forge_review_a_record_that_cannot_be_written_publishes_to_github_as_before = None
    test_without_forge_review_or_with_the_work_only_on_github_nothing_changes = None

    held = as_done = True
    seen, made = 0, ()

    def kept(self, note, ref):
        """There already: nothing goes to GitHub, and the note names the forge's branch."""
        self.assertEqual((self.stopped_pushes, note.get("ref"), note.get("forge"), note.get("head")), ([], None, "agent/issue-7", SHA))

    def filed(self):
        with open(self.lab_file, encoding="utf-8") as handle:
            return json.load(handle)

    def test_approved_work_is_checked_again_pushed_and_its_pull_request_opened(self):
        self.as_done = False
        self.handoff(**{"pr-title.txt": "Handle empty input in the parser\n", "pr-body.md": "It crashed on ''. Now it returns [].\n\nRan the unit tests.\n"})
        self.finish()
        self.assertEqual(len(self.checked), 1, "every check runs again in the job that publishes")
        said = self.filed()
        self.assertEqual({k: said[k] for k in ("repo", "issue", "head", "title", "approve", "labels")},
                         {"repo": "app", "issue": 7, "head": SHA, "title": "Handle empty input in the parser", "approve": True, "labels": ["agent"]})
        self.assertTrue(said["text"].endswith("\n\nCloses #7"))
        self.assertIn(("remove_label", "app", 7, "agent-working"), self.gh.log)
        for label in ("agent-stuck", "agent-lab-pr"):
            self.assertNotIn(("add_labels", "app", 7, (label,)), self.gh.log)
        (record,) = self.comments_on(7)
        self.assertIn("its pull request on the lab forge", record)

    def test_a_fix_goes_to_its_pull_requests_own_branch_or_nowhere(self):
        self.as_done = False
        self.gh.branch_pulls[("app", "agent/issue-7")] = [{"number": 12, "state": "open", "labels": [{"name": "agent"}], "user": {"login": BOT}}]
        for branch, out in (("agent/issue-7", True), ("wip/issue-7/run-4242.1", False)):
            self.gh.log.clear()
            self.handoff(**{"note.md": "The list is never empty here."})
            with mock.patch.object(self, "on_forge", lambda branch=branch: mock.patch.object(work, "lab_branch", return_value=branch)):
                self.finish(IN_MODE="fix", IN_PR="12", IN_ATTEMPT="2", IN_REASON="checks")
            self.assertEqual((os.path.exists(self.lab_file), self.pulls_asked[-1]), (out, 12))
            self.assertIn("pushed 2 commit(s)" if out else "branch moved on the lab forge", self.comments_on(12)[-1])
            if out:
                self.assertEqual((self.filed()["head"], self.filed()["approve"]), (SHA, True))
                os.unlink(self.lab_file)

    def test_what_a_person_merges_is_opened_without_an_approval(self):
        self.as_done = False
        self.check["gated"] = ["scripts/plan.py"]
        self.handoff(**{"pr-title.txt": "x"})
        self.finish()
        self.assertEqual((self.filed()["approve"], self.filed()["labels"]), (False, ["agent", "agent-gated-path"]))

    def test_what_merges_on_two_approvals_is_opened_without_one_and_without_a_hold(self):
        """The hold would keep it for a person whatever two models say; the approvals are the lane's to read from the store."""
        two = lambda cfg, check: controlpaths.needs_two(check["gated"])            # as with `review.gated_merge: two_approvals`
        for gated, more, labels in ((["broker/broker.py", "scripts/work.py"], {}, ["agent"]), (["scripts/review.py", "scripts/work.py"], {}, ["agent", "agent-gated-path"]),
                                    (["scripts/work.py"], {"ready-patch.md": self.READY}, ["agent", "agent-gated-path"])):
            with self.subTest(gated=gated, more=list(more)), mock.patch.object(work, "merges_on_two", two):
                self.setUp()
                self.as_done = False
                self.check["gated"] = gated
                self.handoff(**{"pr-title.txt": "x", **more})
                self.finish(**({"VERIFICATION": self.VERIFIED} if more else {}))
                self.assertEqual((self.filed()["approve"], self.filed()["labels"]), (False, labels))

    def test_the_records_of_a_new_change_name_its_branch_while_it_has_no_number(self):
        """Its pull request is opened by the job after this one, so what is written down here has 0 there, as a change that goes
        through the lab to GitHub always had: the ticket and the commit are what finds it."""
        self.handoff(**{"pr-title.txt": "Fix it @alice", "receipt.json": RECEIPT, "handoff.json": self.GHOST_NOTE})
        self.finish(REVIEW_STATE="approved")
        ((_, note),) = self.notes()
        self.assertEqual(note["work"], "2 commit(s) pushed to agent/issue-7, the branch of its pull request on the lab forge")
        ((_, _, title, _, _, _),) = self.gh.did("create_pull")
        self.assertEqual(title, "Fix it @\u200balice", "a space in the file: the broker takes no title with what can't be printed")

    def test_work_on_the_forge_that_was_turned_down_is_handed_on_from_there(self):
        self.handoff(**{"pr-title.txt": "x", "receipt.json": RECEIPT})
        self.finish(VERIFY_STATE="refused", VERIFY_REASON="the change touches a test file the task did not open", REVIEW_RESULT="skipped", REVIEW_STATE="")
        ((_, note),) = self.notes()
        self.assertTrue(note["work"].startswith("on the lab forge's agent/issue-7 at "), note["work"])

    def test_a_ready_patch_says_which_branch_it_lands_on(self):
        self.as_done = False
        self.handoff(**{"pr-title.txt": "Test the parser", "ready-patch.md": self.READY})
        self.finish(VERIFICATION=self.VERIFIED)
        (posted,) = [c for c in self.comments_on(7) if "Ready patch for" in c]
        self.assertIn("By hand, it lands on the ghost's branch `agent/issue-7` (its pull request, opened by this run's last job, carries the rest)", posted)
        self.assertIn("Its pull request carries the `agent-gated-path` label", posted)
        self.assertEqual((self.filed()["approve"], self.filed()["labels"]), (False, ["agent", "agent-gated-path"]))
        (line,) = self.ready_lines()
        self.assertEqual((line["repo"], line["issue"], line["pr"]), ("app", 7, 0))

    def test_work_the_forge_does_not_hold_is_not_published_and_says_so(self):
        self.held = False
        self.handoff()
        self.finish()
        self.assertFalse(os.path.exists(self.lab_file))
        self.assertIn("does not hold the checked commits", self.comments_on(7)[-1])


class WhatTheLastAttemptLeft(OnTheForge, WorkBase):
    """A new attempt after the forge's merge lane closed the last one's pull request."""
    WHY = "the lab's checks failed twice on it with main at 0123456789ab: unit-tests"

    def left(self, **over):
        self.remote()
        sh(self.seed, "checkout", "-q", "-b", "agent/issue-7")
        head = commit(self.seed, "src/half.py")
        sh(self.seed, "push", "-q", self.bare, "HEAD:refs/pull/60/head")
        self.gh.branch_pulls[("app", "agent/issue-7")] = [{"number": 60, "state": "closed", "closed_at": fx.ago(hours=1), "merged_at": None, "user": {"login": BOT},
                                                           "head": {"ref": "agent/issue-7", "sha": head}, **over}]
        said = json.dumps({"head": head, "op": "closed", "why": self.WHY})
        self.gh.opt_comments[("app", 60)] = [{"id": 1, "author": "forge-queue", "editors": [], "body": f"Not landed.\n\n<!-- forge-main {said} -->"}]
        self.gh.events[("app", 60)] = [{"event": "closed", "actor": {"login": "forge-queue[bot]"}, "created_at": fx.ago(hours=1)}]
        return head

    def prompt(self):
        self.env(GH_TOKEN="read-token-value")
        with mock.patch.object(work, "remote_url", lambda cfg, repo: self.url):
            self.assertEqual(work.prepare(), 0)
        area = os.path.join(self.tmp.name, "unpacked")
        handoff.unpack(os.path.join(self.tmp.name, "agent-in.tar"), area)
        with open(os.path.join(area, "prompt.md"), encoding="utf-8") as handle:
            return handle.read(), sh(os.path.join(area, "repo"), "rev-parse", "HEAD")

    def test_it_carries_on_from_the_commits_and_is_told_why(self):
        head = self.left()
        text, at = self.prompt()
        self.assertEqual((at, self.outputs["base_sha"]), (head, self.remote_sha("main")), "its commits, all counted as this change's")
        self.assertIn(self.WHY, text)
        self.assertIn("merge `origin/main` in first", text)
        self.assertIn("an earlier attempt left its work on it", text)

    def test_what_was_pushed_since_does_not_stop_it(self):
        """The attempt after the close pushed to the branch and stopped: the forge names that commit as the closed one's head."""
        head = self.left()
        self.gh.branch_pulls[("app", "agent/issue-7")][0]["head"]["sha"] = "e" * 40
        text, at = self.prompt()
        self.assertEqual(at, head)
        self.assertIn(self.WHY, text)

    def tested(self, *conclusions):
        """What the lane's own runs on its candidate branch left."""
        sha = "c" * 40
        self.gh.runs_of_branch = {("app", "candidate/pr-60"): [{"id": 5, "head_sha": sha}, {"id": 4, "head_sha": "d" * 40}]}
        self.gh.checks[("app", "d" * 40)] = [{"id": 80, "name": "older", "status": "completed", "conclusion": "failure", "app": {"slug": "github-actions"}}]
        self.gh.checks[("app", sha)] = [{"id": 90 + n, "name": f"check {n}", "status": "completed", "conclusion": end, "app": {"slug": "github-actions"}}
                                        for n, end in enumerate(conclusions)]

    def test_it_is_shown_the_failing_check_s_own_lines(self):
        """The note names the check alone; the candidate's commit is found by the lane's branch for this pull request."""
        self.left()
        self.tested("success", "failure")
        text, _at = self.prompt()
        self.assertIn("The end of the output of a check that failed in the merge queue:", text)
        self.assertIn("check 1\nlog of job 91\nAssertionError: expected 1 got 2", text)
        for other in (80, 90):
            self.assertNotIn(f"log of job {other}", text)

    def test_without_the_lane_s_runs_the_reason_stands_alone(self):
        self.left()
        self.gh.fail["runs_list"] = fx.GitHubError(403, "GET", "runs", "no")
        text, _at = self.prompt()
        self.assertIn(self.WHY, text)
        self.assertNotIn("The end of the output of a check that failed in the merge queue", text)

    def test_one_a_person_closed_is_carried_on_without_a_reason(self):
        head = self.left()
        self.gh.events[("app", 60)][0]["actor"]["login"] = "alice"
        text, at = self.prompt()
        self.assertEqual(at, head)
        self.assertNotIn("COULD NOT LAND", text)
        self.assertNotIn("failed in the merge queue", text)

    def test_a_merged_one_or_somebody_elses_is_nothing_to_carry_on(self):
        for over in ({"merged_at": fx.ago(hours=1)}, {"user": {"login": "stranger"}}, {"state": "open"}):
            self.left(**over)
            self.assertIsNone(work.forge_left(fx.cfg(), work.homes.by_pass(self.gh, fx.cfg()), NEW, None), over)
            for name in ("seed", "remote.git"):
                shutil.rmtree(os.path.join(self.tmp.name, name))
        self.assertEqual(work.forge_left(fx.cfg(), work.homes.by_pass(self.gh, fx.cfg()), FIX, SHA), {"pull": (12, SHA), "why": ""})
        self.assertIsNone(work.forge_left(fx.cfg(), self.gh, NEW, None), "on GitHub the branch itself is there")


class ReviewOnTheForge(OnTheForge, Review):
    pass


del Stages, Review, WorkBase


if __name__ == "__main__":
    unittest.main()
