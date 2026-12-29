"""The history a run's preparation needs (2026-12-26: 9 of 79 runs stopped before their writer with "where agent/issue-<n>
left the default branch could not be found", and four tickets took those nine stops). The cause: git's own tidying, which
every fetch starts detached, replaced `.git/shallow` under the next fetch. So work.py's git starts none; a fetch for more
history that fails says why and is tried again; a run that still can't go on names the commit it lacks; and a ticket whose
last two starts stopped the same way waits before a third. No network."""

from __future__ import annotations

import contextlib
import dataclasses
import io
import os
import subprocess
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
import test_act_and_work as both
from fake_github import NOW, FakeGitHub
from test_act_and_work import REAL_PATH, commit, sh
from test_ledger_copies import line

import work
from agentlib import failcause, held, infrahold, markers, planner, watchdog

CHANGED = "fatal: shallow file has changed since we read it"


class History(both.WorkBase):
    def old_line(self, own=1):
        """A branch of an earlier attempt that left main 8 commits back; the clone reads 3."""
        self.remote(commits=6)
        sh(self.seed, "checkout", "-q", "-b", "agent/issue-7")
        self.fork = self.remote_sha("main")
        for n in range(own):
            self.left = commit(self.seed, f"src/own{n}.py")
        sh(self.seed, "push", "-q", self.bare, "agent/issue-7")
        sh(self.seed, "checkout", "-q", "main")
        self.later = [commit(self.seed, f"src/later{n}.py") for n in range(8)]
        sh(self.seed, "push", "-q", self.bare, "main")

    def go(self, broken=lambda args: "", **more):
        """(what the clone gave or None, what it printed, [(how, from where, with the token)] of its fetches for more history)."""
        real, asked, out = work.git, [], io.StringIO()

        def git(args, token="", **kw):
            if args[0] == "fetch" and ("--deepen" in args or work.WHOLE_HISTORY in args):
                asked.append(("all" if work.WHOLE_HISTORY in args else "more", args[5], bool(token)))
                said = broken(args)
                if said:
                    return subprocess.CompletedProcess(args, 128, "", said)
            return real(args, token, **kw)

        with mock.patch.object(work, "git", git), contextlib.redirect_stdout(out):
            try:
                got = self.clone(checkout=False, **more)
            except SystemExit:
                got = None
        return got, out.getvalue(), asked

    def test_no_command_of_works_git_starts_tidying(self):
        self.remote()
        dest, trace = os.path.join(self.tmp.name, "here"), os.path.join(self.tmp.name, "trace")
        real = subprocess.Popen
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}), \
                mock.patch.object(work.subprocess, "Popen", lambda *a, env, **kw: real(*a, env={**env, "GIT_TRACE": trace}, **kw)):
            work.git(["init", "-q", dest])
            work.git(["fetch", "-q", "--depth", "2", self.url, "main"], cwd=dest)
        with open(trace) as handle:
            said = handle.read()
        self.assertIn("index-pack" if "index-pack" in said else "unpack-objects", said, "the trace holds what the fetch ran")
        self.assertNotRegex(said, r"\b(maintenance run|gc --auto)")

    def test_a_branch_from_further_back_is_carried_on_from_where_it_left(self):
        self.old_line()
        (dest, base, earlier), said, asked = self.go()
        self.assertEqual((base, earlier, sh(dest, "rev-parse", "HEAD"), asked), (self.fork, True, self.left, [("more", "origin", True)]))
        self.assertNotIn("::warning::", said)

    def test_a_fetch_that_failed_says_why_and_is_tried_again(self):
        self.old_line()
        fails = [f"{CHANGED} secret-token-value"]
        (_dest, base, _), said, asked = self.go(lambda args: fails.pop() if fails else "")
        self.assertEqual((base, len(asked)), (self.fork, 2))
        self.assertIn(f"::warning::more history could not be fetched from the remote: {CHANGED} ***", said)
        self.assertNotIn("secret-token-value", said)

    def test_then_the_whole_history(self):
        self.old_line()
        (_dest, base, _), _said, asked = self.go(lambda args: CHANGED if "--deepen" in args else "")
        self.assertEqual((base, [how for how, *_ in asked]), (self.fork, ["more", "more", "all"]))
        self.tearDown_area()
        with mock.patch.object(work, "DEEPEN_COMMITS", 1):      # it went through and was not enough: no second one like it
            (_dest, base, _), _said, asked = self.go()
        self.assertEqual((base, [how for how, *_ in asked]), (self.fork, ["more", "all"]))

    def tearDown_area(self):
        os.rename(os.path.join(self.tmp.name, "agent-area"), os.path.join(self.tmp.name, "before"))

    def test_the_labs_copy_is_asked_first_without_the_token_and_github_when_it_fails(self):
        self.old_line()
        url = self.url
        with mock.patch.object(work.gitmirror, "fresh", lambda *a: (True, "current")), mock.patch.object(work.gitmirror, "clone_url", lambda *a: url):
            got, _said, asked = self.go(mirror="http://mirror")
            self.assertEqual((got[1], asked), (self.fork, [("more", url, False)]))
            self.tearDown_area()
            got, said, asked = self.go(lambda args: CHANGED if url in args else "", mirror="http://mirror")
        self.assertEqual((got[1], asked), (self.fork, [("more", url, False), ("more", "origin", True)]))
        self.assertIn("could not be fetched from the lab mirror", said)

    def test_a_run_that_cannot_go_on_names_the_commit_it_lacks_and_gits_words(self):
        self.old_line()
        got, said, asked = self.go(lambda args: CHANGED)
        self.assertEqual((got, len(asked), self.outputs.get("status")), (None, 4, "history_missing"))
        (error,) = [x for x in said.splitlines() if x.startswith("::error::")]
        self.assertIn(f"commit {self.later[4]} of main", error)     # the clone holds later5..7
        self.assertIn(f"git: {CHANGED}", error)

    def test_a_branch_of_another_history_is_said_to_be_one(self):
        self.old_line()
        sh(self.seed, "checkout", "-q", "--orphan", "other")
        commit(self.seed, "src/other.py")
        sh(self.seed, "push", "-q", "-f", self.bare, "other:agent/issue-7")
        got, said, _asked = self.go()
        self.assertEqual((got, self.outputs.get("status")), (None, "history_missing"))
        self.assertIn("shares no commit with it. git: its last fetch went through", said)


class Recorded(both.Stages):
    def test_the_refund_names_the_kind(self):
        for status, cause in (("history_missing", "history_missing"), ("scope_unreadable", "scope_unreadable"), ("wrong_machine", "wrong_machine"), ("", "")):
            with self.subTest(status=status):
                self.gh.log.clear()
                self.control.log.clear()
                self.handoff(bundle=False, **{"result.json": "{}"})
                self.finish(PREPARE_STATUS=status, AGENT_RESULT="skipped", VERIFY_RESULT="skipped", REVIEW_RESULT="skipped", VERIFY_STATE="", REVIEW_STATE="")
                (refund,) = [c[3] for c in self.control.did("comment") if "kind=refund" in c[3]]
                (self.assertIn if cause else self.assertNotIn)(f"infra={cause}", refund)
                self.assertIn(work.INFRA_MARK, refund, "one of the attempt's retries, as before")


# Only this file's own test of the class above: its parent's run in test_act_and_work.
for _name in [n for n in dir(both.Stages) if n.startswith("test_")]:
    setattr(Recorded, _name, None)


class Waits(unittest.TestCase):
    def plan(self, *lines):
        gh = FakeGitHub()
        for name in ("app", "other"):
            gh.add_repo(name)
            gh.add_issue(name, 7, labels=("agent-ready",))
        gh.run_ledger(*lines)
        return planner.build_plan(dataclasses.replace(fx.cfg(), limits={**fx.cfg().limits, "max_new_work_per_tick": 10, "max_parallel_work": 10}), gh, NOW, 2, ())

    def stops(self, *causes, last=5):
        """One start and its stop for each cause, 20 minutes apart, the last stop `last` minutes ago."""
        out = []
        for n, cause in enumerate(causes):
            at = last + 20 * (len(causes) - 1 - n)
            out += [line("start", "app", 7, at + 4, mode="new"), *([line("refund", "app", 7, at, infra=cause)] if cause is not None else [])]
        return out

    def started(self, plan):
        return sorted(a["repo"] for a in plan["actions"] if a["type"] == "work")

    def test_two_of_a_kind_in_a_row_wait_an_hour_and_hold_nobody_else(self):
        for cause in planner.PREPARE_CAUSES:
            with self.subTest(cause=cause):
                plan = self.plan(*self.stops(cause, cause))
                self.assertEqual(self.started(plan), ["other"])
                (wait,) = [w for w in plan["waiting"] if (w["repo"], w["number"]) == ("app", 7)]
                self.assertIn(failcause.CAUSES[cause], wait["why"])
                self.assertIn(f"starts again by itself at {NOW - timedelta(minutes=5) + planner.PREPARE_WAIT:%H:%M} UTC", wait["why"])
                self.assertEqual((held.classify(wait["kind"], wait["why"]), watchdog.queued_code(wait["why"])), ("queued-read", "prepare"))
                self.assertEqual(self.started(self.plan(*self.stops(cause, cause, last=61))), ["app", "other"], "by itself, after the hour")

    def test_nothing_else_waits(self):
        for what, causes in (("one stop", ("history_missing",)), ("two causes", ("scope_unreadable", "history_missing")), ("one named, one not", ("history_missing", "")),
                             ("no cause named, so perhaps two", ("", "")), ("a start that went on between them", ("history_missing", None, "history_missing"))):
            with self.subTest(what):
                self.assertEqual(self.started(self.plan(*self.stops(*causes))), ["app", "other"])

    def test_they_break_no_path_and_are_never_read_from_a_failures_words(self):
        for cause in planner.PREPARE_CAUSES:
            lines = markers.run_entries([line("refund", "app", n, 10 + n, infra=cause) for n in range(1, 9)], fx.ACTIONS_BOT)
            self.assertEqual(([e["infra"] for e in lines], infrahold.holds(lines, [], NOW)), ([cause] * 8, []))
            self.assertEqual(failcause.classify(failcause.CAUSES[cause]), "")


if __name__ == "__main__":
    unittest.main()
