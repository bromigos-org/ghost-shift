"""An approved change's lab pull request (control#2863; docs/merge-queue.md,
"The lab forge's lane"): the finish job hands the approved commit, the title,
the text and the review's words on in one file, and the job after it asks the
account broker to open and approve it as the ghosts (scripts/lab_pr.py). No
job with a credential of GitHub or a model takes part in the approval.
Business-neutral: made-up fixtures only."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import test_publish_approved

import lab_pr
import work

HERE = os.path.dirname(os.path.abspath(__file__))
HEAD = "a" * 40
DATA = {"run": 701, "repo": "app", "issue": 7, "head": HEAD, "title": "A change", "text": "What it does", "review": "Looks right."}


def broker_reader():
    """The broker's own reader of the ask, from broker/forgetokens.py."""
    folder = os.path.join(HERE, "..", "broker")
    if not os.path.exists(os.path.join(folder, "forgetokens.py")):
        raise unittest.SkipTest("no broker/ here (the suite as a copy)")
    sys.path.insert(0, folder)
    try:
        spec = importlib.util.spec_from_file_location("forgetokens_for_lab_pr", os.path.join(folder, "forgetokens.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(folder)


class Script(unittest.TestCase):
    def setUp(self):
        self.folder = self.enterContext(tempfile.TemporaryDirectory())
        self.now, self.asked = 0.0, []

    def run_it(self, answers, data=DATA, sha256=None, run="701", broker="http://broker.example:8080"):
        path, answers = os.path.join(self.folder, "lab-pr.json"), list(answers)
        raw = json.dumps(data).encode()
        with open(path, "wb") as handle:
            handle.write(raw)

        def answer(request, **_k):
            self.asked.append(request)
            found = answers.pop(0) if len(answers) > 1 else answers[0]
            if isinstance(found, OSError):
                raise found
            return found

        def sleep(seconds):
            self.now += seconds
        said = io.StringIO()
        env = {"LAB_PR_SHA256": hashlib.sha256(raw).hexdigest() if sha256 is None else sha256, "GITHUB_RUN_ID": run, "AGENT_BROKER_URL": broker}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(lab_pr.brokerclient, "identity_token", lambda _aud: "token"), \
                mock.patch.object(lab_pr.ask, "__defaults__", (answer,)), mock.patch.object(lab_pr.propose, "__defaults__", (lambda: self.now, sleep)), contextlib.redirect_stdout(said):
            self.assertEqual(lab_pr.main([path]), 0, "never a failed run")
        return said.getvalue()

    def test_the_file_goes_to_the_broker_without_the_run_and_its_answer_is_said(self):
        said = self.run_it([(200, {"number": 5, "state": "opened"})])
        self.assertIn("The lab pull request #5: opened and approved.", said)
        self.assertNotIn("::warning::", said)
        (request,) = self.asked
        self.assertEqual((request.full_url, json.loads(request.data)), ("http://broker.example:8080/v1/forge/pull", {k: v for k, v in DATA.items() if k != "run"}))

    def test_a_file_that_is_not_the_announced_one_is_never_sent(self):
        for changes in ({"sha256": "0" * 64}, {"sha256": ""}, {"run": "702"}, {"data": dict(DATA, base="main")}, {"data": {"run": 701}}):
            self.assertIn("::warning::", self.run_it([(200, {"number": 5, "state": "opened"})], **changes))
        self.assertEqual(self.asked, [])

    def test_a_broker_or_a_forge_that_is_away_is_asked_again(self):
        said = self.run_it([OSError("refused"), (503, {}), (200, {"number": 5, "state": "there"})])
        self.assertEqual((len(self.asked), self.now), (3, 2 * lab_pr.ASK_SECONDS))
        self.assertNotIn("::warning::", said)
        self.assertIn("::warning::", self.run_it([(503, {})]))
        self.assertLess(self.now, 20 * 60, "inside the job's own limit")

    def test_a_refusal_is_final_and_said(self):
        for status in (400, 403, 404):
            self.asked.clear()
            self.assertIn("::warning::", self.run_it([(status, {})]))
            self.assertEqual(len(self.asked), 1, status)
        for state in ("absent", "moved", "not_ours"):
            self.assertIn("::warning::", self.run_it([(200, {"number": 0, "state": state})]), state)

    def test_every_word_of_the_brokers_is_known_here(self):
        with open(broker_reader().__file__, encoding="utf-8") as handle:
            source = handle.read().split("def _propose(", 1)[1].split("\n    def ", 1)[0]
        for state in lab_pr.SAID:
            self.assertIn(f'"{state}"', source)


class InARun(test_publish_approved.PublishApproved):
    """A whole run with real commits, its project's approved work going through the lab."""

    test_the_approved_commits_are_kept_and_the_next_attempt_publishes_them_without_writer_or_review = None
    test_the_tick_carries_it_on_with_no_writer_and_says_why = None
    test_without_the_approval_in_the_ledger_the_gate_is_asked = None
    test_only_an_approval_is_kept_for_its_publish = None
    test_the_kept_line_reads_back = None

    def job(self, run, name, inputs, step, **env):
        if name == "finish":
            self.file = os.path.join(self.tmp.name, "lab-pr", "lab-pr.json")
            env["LAB_PR_FILE"] = self.file
        machine, outputs = super().job(run, name, inputs, step, **env)
        if name == "verify":
            self.head = outputs["head_sha"]
        if name == "finish":
            self.finished = outputs
        return machine, outputs

    def test_the_finish_job_hands_on_exactly_what_the_broker_takes(self):
        with mock.patch.object(work, "lab_eligible", lambda *_a: True), mock.patch.object(work, "lab_branch", lambda *_a: "agent/issue-7"):
            self.one_run(701, self.first_inputs())
        self.assertEqual(self.published(), [], "nothing on GitHub from the run")
        data = lab_pr.read(self.file, self.finished["lab_pr_sha256"], "701")
        self.assertEqual((data["repo"], data["issue"], data["head"]), ("app", 7, self.head), "the commit the review approved")
        (record,) = [entry[3] for entry in self.gh.log if entry[:3] == ("comment", "app", 7) and entry[3].startswith("<!-- agent-lab ")]
        self.assertEqual(record.split("\n", 1)[1], data["text"], "the same words as the record on the issue")
        self.assertIn("Closes #7", data["text"])
        self.assertTrue(data["review"])
        reader = broker_reader()
        # The broker takes it as sent, and fills in what an older ask leaves out: approve, and no labels.
        self.assertEqual(reader.read_pull(json.dumps(data, ensure_ascii=False).encode()), {**data, "approve": True, "labels": []})
        self.assertEqual((reader.MAX_PULL_TEXT, reader.MAX_PULL_TITLE), (work.MAX_LAB_PR_TEXT, 255))
        self.assertLessEqual(work.MAX_LAB_REVIEW_CHARS, reader.MAX_PULL_REVIEW)

    def test_without_the_lab_there_is_no_file(self):
        self.one_run(701, self.first_inputs())
        self.assertEqual(len(self.published()), 1)
        self.assertNotIn("lab_pr_sha256", self.finished)
        self.assertFalse(os.path.exists(self.file))


if __name__ == "__main__":
    unittest.main()
