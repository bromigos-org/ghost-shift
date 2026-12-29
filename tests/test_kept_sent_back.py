"""Finished work kept "awaiting review" is started again for its review alone,
with no writer. Two ways that never ended, 2026-12-25 and 26: 34 runs of two
tickets in 15 hours. control#5654: the commit was sent back after it was kept,
so every run handed in a commit that is not reviewed again. control#5431,
#5911 and #5440: the clone was cut off after the kept commits' own history, so
they could not be put back (docs/how-it-works.md, "Kept work and the review
cap")."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, EPOCH, SHA, SHA2, TIP, FakeGitHub

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import work  # noqa: E402
from agentlib import markers, pagewriter  # noqa: E402

from test_act_and_work import GIT_ENV, REAL_PATH, commit, sh  # noqa: E402
from test_planner import actions, plan  # noqa: E402

FINDING = "An unset SESSIONS_READS_LOG drops the record without a word (sessions/sessions.py:1517)"
CFG = {"review_tries": 3, "review_retry_minutes": 15, "max_review_rounds": 20, "max_findings_rounds": 20}


class SentBack(unittest.TestCase):
    """The planner: a pull request's fix, kept for its review at minute 60."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        for run in (812, 813):          # the runs whose reviewers judged it later
            fx.register(run, "work.yml", "work app#7 fix a1", created=fx.ago(hours=2))

    def kept_fix(self, *later, starts=(), base=SHA, more=()):
        """The plan with a fix of pull request #12 kept 60 minutes ago; `later`: Reviews lines after it."""
        self.setUp()
        pull = self.gh.add_pull("app", 12, 7)
        self.gh.checks[("app", pull["head"]["sha"])] = [fx.check()]
        self.gh.add_issue("app", 7)
        run = self.run_id = fx.register(811, "work.yml", "work app#7 fix a1", created=fx.ago(days=15))
        self.gh.run_ledger(fx.started("app", 7, task="f" * 32, at=fx.ago(minutes=80)), *[fx.started("app", 7, mode="fix", at=fx.ago(minutes=m)) for m in (70, *starts)], *more)
        self.gh.state_issue("Reviews", 2, [
            fx.ledger("app", 7, SHA, "request_changes", "high", engine="gate", at=fx.ago(minutes=90)),
            fx.ledger("app", 7, SHA2, "unavailable", "unknown", run=run, at=fx.ago(minutes=61)),
            fx.comment(markers.kept_marker("app", 7, 2, run, 9001, "e" * 64, SHA2, base, "none", [run], False, pending_review=True), user=ACTIONS_BOT,
                       at=fx.ago(minutes=60)), *later])
        self.prior = f"{run}.9001.{'e' * 64}.{SHA2}.{base}.none"
        return plan(self.gh, cfg=fx.cfg(**CFG))

    @staticmethod
    def said(minutes, verdict="request_changes", sha=SHA2, error="", engine="gate", reasons=(FINDING,), run=812):
        return fx.ledger("app", 7, sha, verdict, "medium", error=error, engine=engine, reasons=reasons, run=run, at=fx.ago(minutes=minutes))

    def review_only(self, p):
        (start,) = actions(p, "work")
        self.assertIn("awaits review; reuse its exact archive without rewriting", start["why"])
        return start

    def test_a_kept_fix_sent_back_since_is_carried_on_by_a_writer(self):
        for error, engine in (("", "gate"), ("", "second"), ("tests", ""), ("standins", "")):
            with self.subTest(error=error, engine=engine):
                (start,) = actions(self.kept_fix(self.said(30, error=error, engine=engine)), "work")
                self.assertEqual((start["mode"], start["pr"], start["reason"], start["resume"]["prior"]), ("fix", 12, "resume", self.prior))
                self.assertIn(f"carries on the kept fix {SHA2[:12]}, which was sent back", start["why"])
                self.assertNotIn("awaits review", start["why"])

    def test_a_kept_fix_whose_tests_lack_a_tool_waits_for_it(self):
        """lab-infra#2078, 2026-12-26: its check failed for want of ansible-playbook every 90 minutes, and no limit was looked at."""
        def without(minutes, issue=7, run=811):
            return fx.comment(markers.run_marker("refund", "app", issue, EPOCH, run=run, infra="tool_missing", tool="ansible-playbook") + "\nnote", user=ACTIONS_BOT,
                              at=fx.ago(minutes=minutes))

        p = self.kept_fix(more=(without(61),))
        self.assertEqual(actions(p, "work"), [])
        (wait,) = [w for w in p["waiting"] if w["number"] == 12]
        self.assertIn("(`ansible-playbook`)", wait["why"])
        self.assertIn("starts again once the lab's shell has the tool", wait["why"])
        self.review_only(self.kept_fix(more=(without(61, issue=8, run=812),)))
        self.review_only(self.kept_fix(more=(without(25 * 60),)))

    def test_it_counts_under_the_start_limit_like_any_other(self):
        cap = fx.cfg().start_cap
        p = self.kept_fix(self.said(30), starts=range(50, 50 - cap, -1))
        self.assertEqual(actions(p, "work"), [])
        stuck = next(a for a in actions(p, "stuck") if a["number"] == 12)
        self.assertIn(f"the limit is {cap}", stuck["why"])
        self.assertIn(FINDING[:40], stuck["comment"], "what was said of it goes with it")

    def test_what_is_no_send_back_of_this_commit_since_leaves_it_awaiting_review(self):
        for why, line in (("before it was kept", self.said(75)), ("another commit", self.said(30, sha=TIP)),
                          ("no reviewer could answer", self.said(59, verdict="unavailable", error="engine")),
                          ("the system's own refusal says nothing new", self.said(30, error="checks", engine=""))):
            with self.subTest(why=why):
                self.assertEqual(self.review_only(self.kept_fix(line))["resume"]["prior"], self.prior)

    def test_a_page_that_names_the_wrong_writer_needs_a_writer(self):
        # bromigos.org#197 and #198, 2026-12-26: each handed in twice with no writer, refused twice in the same words.
        why = "The system's checks refused the commits: " + pagewriter.refusal([("content/guides/x11.md", None, "---\nwritten_by: lab\n---\nA guide")], ["claude"])
        self.assertIn("content/guides/x11.md says", why)
        (start,) = actions(self.kept_fix(self.said(30, error="checks", engine="", reasons=(why,))), "work")
        self.assertIn(f"carries on the kept fix {SHA2[:12]}, which was sent back", start["why"])
        self.assertNotIn("awaits review", start["why"])

    def test_once_another_commit_was_judged_the_old_one_is_not_carried_on(self):
        (start,) = actions(self.kept_fix(self.said(40), self.said(20, sha=TIP, run=813)), "work")
        self.assertEqual((start["mode"], start["pr"], "resume" in start), ("fix", 12, False))

    def test_nor_when_the_pull_request_moved_or_its_archive_is_gone(self):
        (start,) = actions(self.kept_fix(self.said(30), base=TIP), "work")
        self.assertNotIn("resume", start)
        gone = fx.comment(markers.run_marker("refund", "app", 7, EPOCH, run=811, gone=811), user=ACTIONS_BOT, at=fx.ago(minutes=20))
        (start,) = actions(self.kept_fix(self.said(30), starts=(25,), more=(gone,)), "work")
        self.assertNotIn("resume", start)

    def test_a_writer_started_for_a_conflict_is_told_of_the_conflict(self):
        self.kept_fix(self.said(30))
        self.gh.pulls[("app", 12)].update(mergeable=False, mergeable_state="dirty")
        (start,) = actions(plan(self.gh, cfg=fx.cfg(**CFG)), "work")
        self.assertEqual((start["reason"], "resume" in start), ("conflict", False))

    def test_a_resume_that_leaves_no_outcome_is_given_up_after_three(self):
        self.review_only(self.kept_fix(starts=(50, 40)))
        p = self.kept_fix(starts=(50, 40, 30))
        self.assertFalse([a for a in actions(p, "work") if "resume" in a], actions(p, "work"))
        self.assertTrue(any("was resumed 3 times with no outcome; it starts afresh with the findings" in w for w in p["warnings"]), p["warnings"])

    def test_a_tickets_own_kept_work_sent_back_since_starts_a_writer_too(self):
        # control#5520, 2026-12-26: four runs, the ticket's whole start limit, on one commit nobody changed.
        self.gh.add_issue("app", 7)
        run = fx.register(811, "work.yml", "work app#7 new a1", created=fx.ago(days=15))
        kept = fx.comment(markers.kept_marker("app", 7, 1, run, 9001, "e" * 64, SHA2, SHA, "c" * 64, [run], False, pending_review=True), user=ACTIONS_BOT,
                          at=fx.ago(minutes=60))
        for later, writer in (((), False), ((self.said(30),), True)):
            with self.subTest(writer=writer):
                self.gh.run_ledger(fx.started("app", 7, task="f" * 32, at=fx.ago(minutes=70)), fx.started("app", 7, at=fx.ago(minutes=50)))
                self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, SHA2, "unavailable", "unknown", run=run, at=fx.ago(minutes=61)), kept, *later])
                (start,) = actions(plan(self.gh, cfg=fx.cfg(**CFG)), "work")
                self.assertEqual("awaiting review" not in start["why"], writer, start["why"])


class History(unittest.TestCase):
    """The run: kept commits whose writer had merged the default branch in, put back once the default branch moved on."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.seed, self.bare = os.path.join(self.tmp.name, "seed"), os.path.join(self.tmp.name, "remote.git")
        sh(self.tmp.name, "init", "-q", "--bare", self.bare)
        sh(self.tmp.name, "--git-dir", self.bare, "config", "uploadpack.allowAnySHA1InWant", "true")
        sh(self.tmp.name, "init", "-q", "-b", "main", self.seed)
        self.main(4)
        self.url = f"file://{self.bare}"
        patched = mock.patch.dict(os.environ, {**GIT_ENV, "RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH})
        patched.start()
        self.addCleanup(patched.stop)

    def main(self, commits):
        for _ in range(commits):
            self.n = getattr(self, "n", 0) + 1
            commit(self.seed, f"src/file{self.n}.py", f"print({self.n})\n")
        sh(self.seed, "push", "-q", self.bare, "main")

    def clone(self, name, start_at=None):
        dest = os.path.join(self.tmp.name, name)
        inputs = {"repo": "app", "issue": 7, "mode": "new", "branch": "agent/issue-7", "reason": "resume"}
        work.clone_target(fx.cfg(clone_depth=3), inputs, self.url, "", dest, "main", "123", start_at=start_at)
        sh(dest, "reset", "-q", "--hard", "HEAD")
        return dest, sh(dest, "rev-parse", "HEAD").strip()

    def kept(self, merges):
        """A writer's run: a commit, main merged in from its own cut-off clone when `merges`; its bundle is kept."""
        writer, base = self.clone("writer")
        commit(writer, "change.py", "print('mine')\n")
        if merges:
            self.main(5)
            sh(writer, "fetch", "-q", "--depth", "3", "origin", "+refs/heads/main:refs/remotes/origin/main")
            sh(writer, "merge", "-q", "--allow-unrelated-histories", "-X", "theirs", "-m", "main merged in", "origin/main")
        head = sh(writer, "rev-parse", "HEAD").strip()
        area = os.path.join(self.tmp.name, "area")
        os.makedirs(os.path.join(area, "round"))
        self.bundle = os.path.join(area, "round", "branch.bundle")
        sh(writer, "bundle", "create", "-q", self.bundle, f"{base}..agent/issue-7")
        return area, base, head

    def put_back(self, area, checkout, base, head, counts_from=""):
        out = os.path.join(self.tmp.name, "out")
        shutil.rmtree(out, ignore_errors=True)
        os.makedirs(out)
        inputs = {"branch": "agent/issue-7", "reason": "resume", "prior": f"811.9001.{'e' * 64}.{head}.{base}.{'c' * 64}", "round": 2}
        with mock.patch.dict(os.environ, {"BASE_SHA": counts_from}):
            return work.put_back_round(inputs, area, checkout, out)

    def second_attempt(self):
        """control#4095, 2026-12-26: the first attempt's branch is on the remote; the second went on from it, merged the
        default branch in and was kept; the default branch moved again."""
        first, _ = self.clone("first")
        commit(first, "change.py", "print('first')\n")
        sh(first, "push", "-q", self.bare, "agent/issue-7")
        old = sh(first, "rev-parse", "HEAD").strip()
        fork = sh(first, "rev-parse", "HEAD~1").strip()
        self.main(2)
        writer, tip = self.clone("second")
        self.assertEqual(tip, old)
        sh(writer, "merge", "-q", "-m", "main merged in", "origin/main")
        commit(writer, "change.py", "print('second')\n")
        head = sh(writer, "rev-parse", "HEAD").strip()
        area = os.path.join(self.tmp.name, "area")
        os.makedirs(os.path.join(area, "round"))
        self.bundle = os.path.join(area, "round", "branch.bundle")
        sh(writer, "bundle", "create", "-q", self.bundle, f"{fork}..agent/issue-7")
        self.main(3)
        return area, old, fork, head

    def third(self, name="third"):
        """The clone the next attempt gets, and the commit prepare says it counts from."""
        dest = os.path.join(self.tmp.name, name)
        inputs = {"repo": "app", "issue": 7, "mode": "new", "branch": "agent/issue-7", "reason": "resume"}
        counts_from, _ = work.clone_target(fx.cfg(clone_depth=50), inputs, self.url, "", dest, "main", "123")
        sh(dest, "reset", "-q", "--hard", "HEAD")
        return dest, counts_from

    def test_the_reviewed_commit_is_put_back_though_the_tickets_old_branch_stands(self):
        area, old, fork, head = self.second_attempt()
        third, counts_from = self.third()
        self.assertEqual((sh(third, "rev-parse", "HEAD").strip(), counts_from), (old, fork), "it starts on the old branch, and counts from where that left main")
        words = self.put_back(area, third, fork, head, counts_from)
        self.assertEqual(sh(third, "rev-parse", "HEAD").strip(), head, "exactly the commit the reviewer saw")
        self.assertEqual(words, work.NEW_TRY_WORDS, "nothing was replayed, and nothing is said to have been")

    def test_an_old_branch_with_commits_of_its_own_is_not_left_behind(self):
        # GitHub takes the push only on top of that branch: the kept commits go onto it, as before.
        area, _old, fork, head = self.second_attempt()
        other, _ = self.clone("other")
        commit(other, "elsewhere.py", "print('elsewhere')\n")
        sh(other, "push", "-q", self.bare, "agent/issue-7")
        tip = sh(other, "rev-parse", "HEAD").strip()
        third, counts_from = self.third()
        self.assertEqual(counts_from, fork)
        self.assertTrue(self.put_back(area, third, fork, head, counts_from))
        sh(third, "merge-base", "--is-ancestor", tip, "HEAD")

    def test_a_run_that_counts_from_another_commit_replays_as_before(self):
        area, old, fork, head = self.second_attempt()
        third, _ = self.third()
        words = self.put_back(area, third, fork, head, "d" * 40)
        self.assertNotEqual(sh(third, "rev-parse", "HEAD").strip(), head)
        self.assertIn("The default branch moved since the work was kept", words)

    def test_commits_with_main_merged_in_are_put_back_after_main_moved_past_the_clones_depth(self):
        area, base, head = self.kept(merges=True)
        self.main(6)
        lost, _ = self.clone("lost", start_at=base)
        self.assertFalse(self.put_back(area, lost, base, head), "as until 2026-12-26: this is what the deeper fetch is for")
        found, _ = self.clone("found", start_at=base)
        self.assertTrue(work.reach_prior(found, self.bundle, base, "main", "origin", ""))
        self.assertTrue(self.put_back(area, found, base, head))
        self.assertEqual(sh(found, "rev-parse", "HEAD").strip(), head, "exactly the commit that was kept")

    def test_nothing_is_fetched_when_the_clone_has_it_all(self):
        area, base, head = self.kept(merges=False)
        near, _ = self.clone("near", start_at=base)
        with mock.patch.object(work, "git", side_effect=lambda args, *a, real=work.git, **kw: self.fail("a fetch") if args[0] == "fetch" else real(args, *a, **kw)):
            self.assertTrue(work.reach_prior(near, self.bundle, base, "main", "origin", ""))
        self.assertTrue(self.put_back(area, near, base, head))

    def test_history_that_is_not_to_be_had_is_said_so(self):
        _area, base, _head = self.kept(merges=False)
        near, _ = self.clone("near", start_at=base)
        with open(self.bundle, "rb") as handle:
            head, rest = handle.read().split(b"\n", 1)
        with open(self.bundle, "wb") as handle:
            handle.write(head + b"\n-" + b"d" * 40 + b" gone\n" + rest)
        self.assertFalse(work.reach_prior(near, self.bundle, base, "main", "origin", ""))
        # A remote that does not answer says nothing about the history: the run ends, and the kept work is not given up for it.
        os.rename(self.bare, self.bare + ".away")
        with self.assertRaises((subprocess.CalledProcessError, SystemExit, RuntimeError)):
            work.reach_prior(near, self.bundle, base, "main", "origin", "")


if __name__ == "__main__":
    unittest.main()
