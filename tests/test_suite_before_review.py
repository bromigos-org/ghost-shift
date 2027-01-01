"""The full suite before the review (control#2863; docs/how-it-works.md):
the lab forge's checks on exactly the commits that go to review.

2026-12-17: of eight changes a reviewer had approved, three failed the full
suite, and a fourth had a test that could not load in it. Each writer had run
its own test file alone. Off unless projects.yml names `lab_checks`."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
import lab_check
import test_publish_approved
import test_rounds as rounds
import work
from agentlib import labchecks, markers, projects
from agentlib.github import ACTIONS_BOT

A, B = "Unit tests (lab amd64)", "Unit tests as a copy (lab)"
CHECKS = ((A, "bash tests/run_suite.sh tests"), (B, "python3 tests/make_copy.py DIR, then its suite"))


def said(**states) -> list:
    words = {"green": ("success", "Successful in 4m2s"), "red": ("failure", "Failing after 4m12s"), "waiting": ("pending", "Waiting to run"),
             "running": ("pending", "Has started running"), "cancelled": ("failure", "Has been cancelled"), "skipped": ("success", "Has been skipped"),
             "silent": ("success", "")}
    return [{"name": {"a": A, "b": B}[key], "state": words[word][0], "said": words[word][1]} for key, word in states.items() if word]


class Rule(unittest.TestCase):
    def test_green_is_every_required_check_passed_by_name_and_nothing_else(self):
        for states, word in (({"a": "green", "b": "green"}, "green"), ({"a": "green"}, "waiting"), ({}, "waiting"),
                             ({"a": "green", "b": "waiting"}, "waiting"), ({"a": "green", "b": "running"}, "running"), ({"a": "waiting", "b": "running"}, "waiting"),
                             ({"a": "green", "b": "skipped"}, "stopped"), ({"a": "green", "b": "cancelled"}, "stopped"), ({"a": "green", "b": "silent"}, "stopped"),
                             ({"a": "cancelled", "b": "running"}, "running")):
            self.assertEqual(labchecks.judge([A, B], said(**states)), (word, []), states)
        self.assertEqual(labchecks.judge([A, B], said(a="running", b="red")), ("red", [B]), "red as soon as one is")
        self.assertEqual(labchecks.judge([A], said(a="green", b="red")), ("green", []), "only the named ones")
        self.assertEqual(labchecks.judge([], said(a="green"))[0], "waiting", "no names never means green")

    def test_a_later_job_takes_no_word_but_green_and_red(self):
        for word in ("", "late", "waiting", "stopped", "GREEN", "success"):
            self.assertEqual(labchecks.checked(word), "late", word)

    def test_the_writer_is_told_which_and_how_to_run_it(self):
        (one,) = labchecks.reasons(json.dumps([B]), CHECKS)
        self.assertIn(B, one)
        self.assertIn(CHECKS[1][1], one)
        for hostile in ('["`rm -rf /`"]', "not json", "{}", ""):
            (one,) = labchecks.reasons(hostile, CHECKS)
            self.assertNotIn("rm -rf", one)
            self.assertIn("whole test suite", one)


class Wait(unittest.TestCase):
    """The waiting job's clock: 45 minutes for a runner, 30 more to run."""

    def wait(self, answers, once=False):
        self.now, self.asked, answers = 0.0, [], list(answers)

        def asking(again):
            self.asked.append(again)
            found = answers.pop(0) if len(answers) > 1 else answers[0]
            return found if found is None or isinstance(found, dict) and "candidate" in found else {"candidate": "there", "checks": found}

        def sleep(seconds):
            self.now += seconds

        return lab_check.wait([A, B], asking, once, clock=lambda: self.now, sleep=sleep)

    def test_it_ends_at_green_and_at_red(self):
        self.assertEqual(self.wait([[], said(a="waiting", b="waiting"), said(a="running", b="running"), said(a="green", b="green")])[0], "green")
        self.assertEqual(self.now, 180)
        self.assertEqual(self.wait([said(a="running", b="red")])[:2], ("red", [B]))

    def test_no_runner_in_45_minutes_is_late(self):
        self.assertEqual(self.wait([said(a="green", b="waiting")])[0], "late")
        self.assertEqual(self.now, 46 * 60)

    def test_once_all_have_a_runner_they_get_30_minutes_more(self):
        late_start = [said(a="running", b="waiting")] * 44 + [said(a="running", b="running")]
        state, _failed, why = self.wait(late_start)
        self.assertEqual((state, self.now), ("late", (44 + 31) * 60), why)
        self.assertLess(self.now, 85 * 60, "inside the job's own limit")

    def test_a_cancelled_one_is_started_once_more_and_then_is_late(self):
        self.assertEqual(self.wait([said(a="green", b="cancelled"), said(a="green", b="running"), said(a="green", b="green")])[0], "green")
        self.assertEqual(self.asked, [False, True, False])
        self.assertEqual(self.wait([said(a="green", b="skipped")])[0], "late")
        self.assertEqual(self.asked, [False, True])

    def test_nobody_answering_is_waited_out_and_late_and_a_missing_commit_at_once(self):
        self.assertEqual(self.wait([None])[0], "late")
        self.assertEqual(self.now, 46 * 60)
        self.assertEqual(self.wait([{"candidate": "absent", "checks": []}])[0], "late")
        self.assertEqual(self.now, 0)

    def test_the_last_look_asks_once(self):
        for answer, state in ((said(a="green", b="running"), "late"), (said(a="green", b="cancelled"), "late"), (said(a="green", b="green"), "green"), (None, "late")):
            self.assertEqual(self.wait([answer], once=True)[0], state)
            self.assertEqual(self.asked, [False], "and starts nothing again")


class Script(unittest.TestCase):
    ENV = {"IN_REPO": "app", "IN_ISSUE": "7", "VERIFIED_HEAD": "a" * 40, "AGENT_BROKER_URL": "http://broker.example:8080"}

    def run_it(self, answer, checks=CHECKS, **env):
        with tempfile.TemporaryDirectory() as folder:
            out = os.path.join(folder, "out")
            registry = mock.Mock(lab_checks=lambda repo: checks)
            asked = mock.Mock(side_effect=lambda request, **_k: answer)
            with mock.patch.dict(os.environ, {**self.ENV, "GITHUB_OUTPUT": out, **env}, clear=True), mock.patch.object(lab_check.projects, "load", lambda: registry), \
                    mock.patch.object(lab_check.brokerclient, "identity_token", lambda _aud: "token"), mock.patch.object(lab_check.ask, "__defaults__", (False, asked)):
                self.assertEqual(lab_check.main(["look"]), 0)
            with open(out, encoding="utf-8") as handle:
                return dict(line.split("=", 1) for line in handle.read().splitlines()), asked

    def test_the_ask_names_the_commit_and_the_answer_is_the_jobs_output(self):
        found, asked = self.run_it((200, {"candidate": "there", "checks": said(a="green", b="red")}))
        self.assertEqual(found, {"state": "red", "failed": json.dumps([B])})
        request = asked.call_args.args[0]
        self.assertEqual((request.full_url, json.loads(request.data)), ("http://broker.example:8080/v1/forge/checks", {"repo": "app", "issue": 7, "sha": "a" * 40, "again": False}))

    def test_whatever_goes_wrong_is_late_and_never_green(self):
        green = (200, {"candidate": "there", "checks": said(a="green", b="green")})
        self.assertEqual(self.run_it(green)[0]["state"], "green")
        for answer in ((503, {}), (404, {}), (200, {}), (200, {"checks": "all green"}), (200, [])):
            self.assertEqual(self.run_it(answer)[0]["state"], "late", answer)
        for env in ({"IN_ISSUE": ""}, {"IN_ISSUE": "0"}, {"VERIFIED_HEAD": "main"}, {"AGENT_BROKER_URL": ""}):
            self.assertEqual(self.run_it(green, **env)[0]["state"], "late", env)
        self.assertEqual(self.run_it(green, checks=())[0]["state"], "late", "nothing named is nothing proven")


class InARun(test_publish_approved.PublishApproved):
    """Whole runs, with real commits: what the review and finish jobs do with
    the lab's word. (Its parent's own tests run in their own file.)"""

    test_the_approved_commits_are_kept_and_the_next_attempt_publishes_them_without_writer_or_review = None
    test_the_tick_carries_it_on_with_no_writer_and_says_why = None
    test_without_the_approval_in_the_ledger_the_gate_is_asked = None
    test_only_an_approval_is_kept_for_its_publish = None
    test_the_kept_line_reads_back = None

    def setUp(self):
        super().setUp()
        self.lab, self.verified = {}, {}
        patch = mock.patch.object(work, "lab_checks", lambda repo: CHECKS if self.on else ())
        self.on = True
        patch.start()
        self.addCleanup(patch.stop)

    def job(self, run, name, inputs, step, **env):
        if name in ("review", "finish"):
            env.update(LAB_STATE=self.lab.get(name, ""), LAB_FAILED=self.lab.get("failed", ""))
        machine, outputs = super().job(run, name, inputs, step, **env)
        if name == "verify":
            self.verified = outputs
        return machine, outputs

    def resume(self, run, line, archive):
        return self.one_run(run, dict(self.first_inputs(), attempt=2, round=2, reason="resume",
                                      prior=work.prior_text([701], line["archive"], line["sha256"], line["head"], line["base"], line["contract"])), archive)

    def test_green_is_reviewed_and_published_as_before(self):
        self.lab = {"review": "green", "finish": "green"}
        self.one_run(701, self.first_inputs())
        self.assertEqual(self.verified["lab_checks"], "yes", "the waiting job runs")
        self.assertEqual((len(self.published()), self.kept_lines()), (1, []))

    def test_off_nothing_waits_and_the_labs_word_is_not_read(self):
        self.on, self.lab = False, {"review": "red", "finish": "late"}
        self.one_run(701, self.first_inputs())
        self.assertEqual((self.verified["lab_checks"], len(self.published())), ("", 1))

    def test_red_goes_back_to_the_writer(self):
        self.lab = {"review": "red", "finish": "red", "failed": json.dumps([A])}
        nxt, _archive, _ver = self.one_run(701, self.first_inputs())
        (line,) = self.reviews()
        self.assertEqual((line.verdict, line.error), ("request_changes", "tests"))
        self.assertIn(CHECKS[0][1], line.reasons[0])
        self.assertIsNotNone(nxt, "a fix round, with the failure as its findings")
        self.assertEqual(self.published(), [])

    def test_an_approval_without_green_is_held_and_published_later_with_no_second_review(self):
        for word in ("late", "", "waiting", "cancelled"):
            with self.subTest(word=word or "the waiting job died"):
                self.tearDown()
                self.doCleanups()
                self.setUp()
                self.lab = {"review": word, "finish": word}
                _next, archive, verified = self.one_run(701, self.first_inputs())
                self.assertEqual(len(self.prompts["gate"]), 1, "the review went ahead")
                self.assertEqual(self.published(), [], "and nothing left the lab")
                (line,) = self.kept_lines()
                self.assertTrue(line["pending_publish"])
                refunds = [e for e in markers.run_entries(self.control_comments(), ACTIONS_BOT) if e["kind"] == "refund"]
                self.assertEqual(len(refunds), 1, "the start does not count")
                self.assertTrue(any(work.LAB_HELD in c["body"] for c in self.control_comments()))

                self.lab = {"review": "late", "finish": "late"}
                self.resume(702, line, archive)
                self.assertEqual(self.published(), [], "still not green: still held")
                self.lab = {"review": "green", "finish": "green"}
                self.resume(703, self.kept_lines()[0], archive)
                self.assertEqual(len(self.published()), 1)
                self.assertEqual((len(self.prompts["author"]), len(self.prompts["gate"])), (1, 1), "no writer and no reviewer again")
                self.assertEqual(rounds.sh(self.tmp.name, "--git-dir", self.bare, "rev-parse", "agent/issue-7"), verified["head_sha"], "the very commit")

    def test_red_after_the_approval_takes_it_back(self):
        self.lab = {"review": "late", "finish": "red", "failed": json.dumps([B])}
        nxt, _archive, _ver = self.one_run(701, self.first_inputs())
        self.assertEqual([(e.verdict, e.error) for e in self.reviews()], [("approve", ""), ("request_changes", "tests")])
        self.assertEqual((self.published(), self.kept_lines()), ([], []))
        self.assertIsNotNone(nxt, "the writer gets it at once")

    def test_the_wait_is_not_the_attempts_time(self):
        jobs = [{"name": name, "runner_name": "r", "status": "completed", "started_at": "2026-12-17T10:00:00Z", "completed_at": "2026-12-17T10:40:00Z"}
                for name in ("Agent", work.LAB_WAIT_JOB)]
        with mock.patch.object(work.runtime, "run_id", lambda: "701"):
            self.assertEqual(work.ran_seconds(mock.Mock(run_jobs=lambda *_a: jobs), fx.cfg(), rounds.NOW), 40 * 60)


class Setting(unittest.TestCase):
    def parse(self, value):
        return projects._lab_checks(value, "projects.app.lab_checks")

    def test_names_to_commands_and_off_by_default(self):
        self.assertEqual(self.parse({}), ())
        self.assertEqual(self.parse(dict(CHECKS)), CHECKS)
        for bad in ([A], {A: ""}, {A: "a\nb"}, {A: "`x`"}, {"": "x"}, {"a/b": "x"}, {A: 1}, {f"c{i}": "x" for i in range(13)}, None):
            with self.assertRaises(projects.ProjectsError, msg=repr(bad)):
                self.parse(bad)

    def test_no_repository_of_this_registry_has_it_on_yet(self):
        """It waits for the lab's measured waits (control#2863): nine in ten under 20 minutes at the busiest hour."""
        registry = projects.load()
        self.assertEqual([p.name for p in (registry.projects if registry is not None else ()) if p.lab_checks], [])


if __name__ == "__main__":
    unittest.main()
