"""A file a run hands to somebody else though it may change it itself is told
to its writer while the session is there (agentlib/handincheck.py `own_files`,
work.py `told_may_change`; docs/how-it-works.md, "The check before hand-in").

Eight real runs, 26 and 27 December 2026: a run may change an engine file its
ticket doesn't name, each of these had the right, and each handed the finished
change over as text and stopped or left that part out of its pull request.
"""

import os
import re
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import fake_github as fx
from fake_github import CONTROL

import work
from agentlib import continuation as C, handincheck, readypatch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLANNER, WORK, PREFLIGHT = "scripts/agentlib/planner.py", "scripts/work.py", "scripts/agentlib/preflight.py"
NEW_TEST = "broker/tests/test_act_rules_today.py"
# (ticket and when its run ended, the files of its ready patch that were new, the others, did it stop with OUT/blocked.md)
RUNS = (("control#6963, 27 Dec 08:58", (), (PLANNER, "scripts/agentlib/sizeplan.py"), True),
        ("control#6711, 27 Dec 09:31", (NEW_TEST,), (), True),
        ("control#6750, 27 Dec 10:42", (), (PREFLIGHT,), False),
        ("control#4652, 27 Dec 15:04", (), (PLANNER,), False),
        ("control#5463, 27 Dec 01:40", (), (WORK,), False),
        ("control#6100, 26 Dec 22:36", (), (WORK,), False),
        ("control#5520, 26 Dec 23:20", (), (PLANNER,), False),
        ("control#5520, 27 Dec 05:01", (), (PLANNER,), False))
CLOSED, PERSONS, WORKFLOW = "tests/run_suite.py", "scripts/agentlib/controlpaths.py", ".github/workflows/ci.yml"


def section(path, new=False):
    old = "/dev/null" if new else f"a/{path}"
    hunk = "@@ -0,0 +1 @@\n+b = 1" if new else "@@ -1 +1 @@\n-a = 1\n+b = 1"
    return f"## Ready patch for {path}\nWhy: it is closed to this run.\nTests: its own.\n\n```diff\n--- {old}\n+++ b/{path}\n{hunk}\n```\n"


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out, self.repo = os.path.join(folder.name, "out"), os.path.join(folder.name, "repo")
        os.makedirs(self.out)
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": folder.name, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@x",
               "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@x"}

        def git(*args):
            return subprocess.run(["git", *args], cwd=self.repo, env=env, check=True, capture_output=True, text=True).stdout.strip()
        os.makedirs(os.path.join(self.repo, "broker", "tests"))
        with open(os.path.join(self.repo, "broker", "tests", "test_acts.py"), "w", encoding="utf-8") as handle:
            handle.write("a = 1\n")
        git("init", "-q")
        git("add", ".")
        git("commit", "-q", "-m", "main")
        self.main = git("rev-parse", "HEAD")

    def write(self, name, text):
        with open(os.path.join(self.out, name), "w", encoding="utf-8") as handle:
            handle.write(text)

    def hand_over(self, new, old, stopped):
        self.write("ready-patch.md", "\n".join([section(p, True) for p in new] + [section(p) for p in old]))
        if stopped:
            self.write("blocked.md", "No line opens it.\n\n" + "\n\n".join(f"agent-may-edit: {p}" for p in (*new, *old)) + "\n")

    def found(self, repo=CONTROL, **told):
        return handincheck.own_files(self.out, work.told_may_change(fx.cfg(), {"repo": repo}, {"opened": [], "behaviour": False, "engine": [], **told}, self.repo, self.main))


class TheEightRuns(Case):
    def test_each_is_told_which_file_is_its_own_to_commit(self):
        for name, new, old, stopped in RUNS:
            with self.subTest(name):
                for left in os.listdir(self.out):
                    os.unlink(os.path.join(self.out, left))
                self.hand_over(new, old, stopped)
                found = self.found()
                self.assertEqual((found["paths"], found["rest"]), ([*new, *old], []))
                said = handincheck.own_files_message(found)
                for path in (*new, *old):
                    self.assertIn(f"`{path}`", said)
                self.assertIn("this run may change and commit that itself", said)

    def test_a_closed_file_no_person_merges_is_its_own_too(self):
        for path in ("broker/dmarc.py", "scripts/agentlib/markers.py", "broker/planusage.py"):
            self.hand_over((), (path,), True)
            self.assertEqual(self.found()["paths"], [path])

    def test_a_stop_that_names_the_file_with_no_patch_beside_it(self):
        """control#6963 without its ready patch: the line in OUT/blocked.md alone."""
        self.write("blocked.md", f"agent-may-edit: {PLANNER}\n")
        self.assertEqual(self.found()["paths"], [PLANNER])


class WhatStaysHandedOver(Case):
    def test_files_the_run_may_not_change(self):
        for path in (CLOSED, PERSONS, WORKFLOW, "broker/tests/test_acts.py", "AGENTS.md", "../x.py"):
            with self.subTest(path):
                self.hand_over((), (path,), True)
                self.assertIsNone(self.found(kept={"broker/tests/test_acts.py": False}))

    def test_a_file_a_person_closed_an_outsiders_ticket_and_another_repository(self):
        self.hand_over((), (WORK,), True)
        self.assertIsNone(self.found(engine=[WORK]), "an `agent-may-not-edit:` line")
        self.assertIsNone(self.found(engine=[WORK], opened=[WORK]), "and it is the stronger one")
        self.assertIsNone(self.found(engine=None), "an outsider's ticket: only a line opens it")
        self.assertIsNone(self.found(repo="app", engine=None), "and another repository has no engine files")

    def test_one_vector_opened_and_one_that_stays_shut(self):
        self.hand_over((), (CLOSED, PERSONS), True)
        found = self.found(opened=[CLOSED])
        self.assertEqual((found["paths"], found["rest"]), ([CLOSED], [PERSONS]))
        self.assertIn(f"Leave `{PERSONS}` as handed over", handincheck.own_files_message(found))

    def test_a_file_called_new_that_the_default_branch_has_is_not(self):
        with mock.patch.object(work, "may_change", side_effect=lambda *args: args[-1]):
            self.hand_over(("broker/tests/test_acts.py",), (), False)
            self.assertIsNone(self.found())
            self.hand_over((NEW_TEST,), (), False)
            self.assertEqual(self.found()["paths"], [NEW_TEST])

    def test_nothing_handed_over_or_not_readable(self):
        self.assertIsNone(self.found())
        self.write("ready-patch.md", "words, no section")
        self.assertIsNone(self.found())
        self.write("blocked.md", "It needs a decision.")
        self.assertIsNone(self.found())


class TheSession(Case):
    """One more turn, never a run; and with the turns used up, the old way."""

    def setUp(self):
        super().setUp()
        for name, value in (("restore_session", lambda *_: ("", "first_round")), ("save_session", lambda *_: "yes"), ("contract_precheck", lambda *_a, **_k: None)):
            patcher = mock.patch.object(work, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_writer(self, does=lambda: None, handin=lambda: None, handed_over=None):
        texts = []

        def call(text, resume="", timeout_s=None):
            texts.append(text)
            if len(texts) > 1:
                does()
            return {"ok": True, "turns": 3, "session_id": f"id{len(texts)}", "subtype": "success"}
        keep = (C.Todos(), self.out, time.time() + 3600, lambda: False, None, handed_over, handin, self.found)
        result, _writer = work.session_writer({"round": 1}, "claude", call, "prompt", self.repo, "t", keep=keep)
        return texts, result["continuation"]

    def test_a_run_that_stopped_for_its_own_file_goes_on_once(self):
        self.hand_over((), (PLANNER,), True)
        texts, record = self.run_writer()
        self.assertEqual(len(texts), 2, "once: what it says then stands")
        self.assertEqual((record["own_files"], record["own_files_named"], record["own_files_turns"]), ("resumed", 1, 3))

    def test_the_check_before_hand_in_reads_what_it_committed_then(self):
        self.hand_over((), (PLANNER,), True)
        order = []
        self.run_writer(does=lambda: order.append("committed"), handin=lambda: order.append("looked"))
        self.assertEqual(order, ["committed"], "it still says it stopped on purpose: left alone")

        def commits():
            order.append("committed")
            os.unlink(os.path.join(self.out, "blocked.md"))
        order.clear()
        self.run_writer(does=commits, handin=lambda: order.append("looked"))
        self.assertEqual(order, ["committed", "looked"])

    def test_with_the_turns_used_up_the_patch_is_posted_as_before(self):
        self.hand_over((), (WORK,), False)
        with mock.patch.object(C, "MAX_CHECK_TURNS", 0):
            texts, record = self.run_writer()
        self.assertEqual((len(texts), record["own_files"], record["own_files_turns"]), (1, "capped", 0))
        with open(os.path.join(self.out, "ready-patch.md"), encoding="utf-8") as handle:
            good, problems = readypatch.checked(handle.read(), CONTROL, CONTROL, lambda *texts: "")
        self.assertEqual(([p["path"] for p in good], problems), ([WORK], []), "kept for the next run, which finds it in its brief")

    def test_a_run_that_hands_nothing_over_is_not_sent_on(self):
        texts, record = self.run_writer()
        self.assertEqual(len(texts), 1)
        self.assertNotIn("own_files", record)


class WhatTheRunIsTold(unittest.TestCase):
    """The rule said such a file is open, the section on ready patches said it is not."""

    def test_every_brief_with_the_section_says_an_engine_file_that_needs_no_line_is_committed(self):
        for name in ("work-new.md", "work-new.gpt.md", "work-fix.md"):
            with open(os.path.join(ROOT, "prompts", name), encoding="utf-8") as handle:
                text = handle.read()
            said = re.search(r"An engine file that rule (\d) leaves to you without a line is no such part: change it and commit it", text)
            rule = next(line for line in text.splitlines() if "{{OPENED}}" in line)
            self.assertEqual(rule[:2], f"{said[1]}.", name)
            self.assertNotIn("a file no line opens for you", text)

    def test_the_words_on_a_gated_file_say_who_may_change_it(self):
        self.assertIn("the next run may change it itself", readypatch.guarded(WORK, CONTROL, CONTROL))
        self.assertIn("a person merges", readypatch.guarded("business.yml", CONTROL, CONTROL))


if __name__ == "__main__":
    unittest.main()
