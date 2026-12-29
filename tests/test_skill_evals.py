"""scripts/skill_evals.py: base and head pass rates of a skill's stored
correction cases (control#7063), offline, with a stand-in gateway."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import socket

import fake_github  # noqa: F401 (adds scripts/ to the import path)
# The repository's strict stand-in for the lab's gateway (LiteLLM's OpenAI-compatible proxy), a real HTTP server on
# 127.0.0.1. Its sources are cited field by field in tests/test_first_pass_shadow.py above CHAT_KEYS: OpenAI's Chat
# Completions reference (POST /v1/chat/completions, API v1; `model` and `messages` required, any other top-level field
# refused), LiteLLM's recorded answer to an unknown model (tests/test_review_and_schedule.py: HTTP 400, "Invalid model
# name passed in model=..."), LiteLLM's virtual keys (401 for a missing or wrong key), 404 and 405 for an unserved route
# or verb. The evaluator's real urllib request goes to it over the socket, unchanged.
from test_first_pass_shadow import StrictGateway  # noqa: E402

SKILL = "skills/retry/SKILL.md"
LESSON = "Always give retry delays in seconds."
SKILL_TEXT = "---\nsource-ticket: acme#1\nsource-run: 1\nsource-from: ticket\n---\n# Retries\n\n" + LESSON + "\n"
CASES = {"version": 1, "cases": [{"id": "retry-in-seconds", "file": SKILL, "source": "ACME-12",
                                  "input": "How long should the client wait before it retries?",
                                  "checks": [{"contains": "seconds"}, {"absent": "a while"}]}]}


def follows_the_lesson(route, model, body):
    """A model that follows its system message: in seconds when the lesson is there, vaguely when it is not."""
    return "Wait 30 seconds." if LESSON in body["messages"][0]["content"] else "Wait a while."


class SkillEvals(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "test")
        self.write(SKILL, SKILL_TEXT)
        self.write("data/skill-cases.json", json.dumps(CASES))
        self.base = self.commit("base")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        return subprocess.run(["git", "-C", self.repo, *args], check=True, capture_output=True, text=True).stdout.strip()

    def write(self, path, text):
        target = Path(self.repo) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def gateway(self, answer=follows_the_lesson):
        gateway = StrictGateway(self, {"local"})
        gateway.answer = answer
        return gateway

    def run_evals(self, head, gateway, *extra, key=None, model="local", url=None):
        import skill_evals

        stdout, stderr = io.StringIO(), io.StringIO()
        key = gateway.key if key is None else key
        env = {"REVIEW_GATEWAY_KEY": key} if key else {}
        # clear=True also drops any proxy the machine sets, so the request goes straight to the stand-in on 127.0.0.1.
        with patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = skill_evals.main(["--repo", self.repo, "--base", self.base, "--head", head, "--gateway", url or gateway.url,
                                     "--model", model, *extra])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_removing_the_lesson_lowers_the_head_rate(self):
        self.write(SKILL, SKILL_TEXT.replace(LESSON + "\n", ""))
        head = self.commit("drop the lesson")
        gateway = self.gateway()
        code, out, err = self.run_evals(head, gateway, "--json")
        self.assertEqual(code, 0, err)
        report = json.loads(out)
        [row] = report["cases"]
        self.assertEqual((row["id"], row["file"], row["source"]), ("retry-in-seconds", SKILL, "ACME-12"))
        self.assertEqual(row["base"], {"present": True, "passed": 3, "runs": 3, "errors": []})
        self.assertEqual(row["head"], {"present": True, "passed": 0, "runs": 3, "errors": []})
        # Three runs on each side, the base's text then the head's, the case's input as the user's.
        requests = [seen["body"] for seen in gateway.seen]
        self.assertEqual((len(requests), gateway.refused), (6, []))
        self.assertEqual({seen["route"] for seen in gateway.seen}, {"chat"})
        self.assertEqual([LESSON in r["messages"][0]["content"] for r in requests], [True] * 3 + [False] * 3)
        self.assertEqual({r["messages"][1]["content"] for r in requests}, {CASES["cases"][0]["input"]})

        code, out, err = self.run_evals(head, self.gateway())
        self.assertEqual(code, 0, err)
        self.assertIn("| retry-in-seconds | `skills/retry/SKILL.md` | ACME-12 | 3/3 | 0/3 ⬇ |", out)
        self.assertIn("1 of 1 cases pass less often on the head than on the base.", out)

    def test_an_edit_that_keeps_the_lesson_keeps_the_rate(self):
        self.write(SKILL, SKILL_TEXT + "\nRetry at most five times.\n")
        head = self.commit("add a line")
        code, out, err = self.run_evals(head, self.gateway(), "--json")
        self.assertEqual(code, 0, err)
        [row] = json.loads(out)["cases"]
        self.assertEqual((row["base"]["passed"], row["head"]["passed"]), (3, 3))

    def test_rates_count_each_of_the_three_runs(self):
        self.write(SKILL, SKILL_TEXT + "\n")
        head = self.commit("touch")
        # The model varies: the second of every three answers misses the lesson.
        gateway = self.gateway()
        gateway.answer = lambda route, model, body: "Wait a while." if len(gateway.seen) % 3 == 2 else "Wait 5 seconds."
        code, out, err = self.run_evals(head, gateway)
        self.assertEqual(code, 0, err)
        self.assertIn("| 2/3 | 2/3 |", out)
        self.assertIn("0 of 1 cases pass less often", out)

    def test_head_code_and_head_cases_are_never_used(self):
        sentinel = Path(self.repo) / "ran.txt"
        self.write(SKILL, SKILL_TEXT.replace(LESSON + "\n", ""))
        # The head loosens its own case to pass without the lesson, and plants code that would leave a file if run.
        self.write("data/skill-cases.json", json.dumps({"version": 1, "cases": [dict(CASES["cases"][0], checks=[{"contains": "Wait"}])]}))
        self.write("scripts/agentlib/__init__.py", f"open({str(sentinel)!r}, 'w').write('ran')\n")
        self.write("sitecustomize.py", f"open({str(sentinel)!r}, 'w').write('ran')\n")
        head = self.commit("loosen the case and plant code")
        self.git("checkout", "-q", self.base)
        code, out, err = self.run_evals(head, self.gateway(), "--json")
        self.assertEqual(code, 0, err)
        [row] = json.loads(out)["cases"]
        self.assertEqual((row["base"]["passed"], row["head"]["passed"]), (3, 0))
        self.assertFalse(sentinel.exists())
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_a_file_the_change_does_not_touch_asks_no_model(self):
        self.write("README.md", "hello\n")
        head = self.commit("other file")
        gateway = self.gateway()
        code, out, err = self.run_evals(head, gateway)
        self.assertEqual(code, 0, err)
        self.assertEqual((gateway.seen, gateway.refused), ([], []))
        self.assertIn("No file this change touches has stored correction cases.", out)

    def test_a_deleted_skill_reports_no_file_on_the_head(self):
        self.git("rm", "-q", SKILL)
        head = self.commit("delete")
        code, out, err = self.run_evals(head, self.gateway(), "--json")
        self.assertEqual(code, 0, err)
        [row] = json.loads(out)["cases"]
        self.assertEqual(row["head"], {"present": False, "passed": 0, "runs": 0, "errors": []})
        self.assertEqual(row["base"]["passed"], 3)

    def test_gateway_refusals_are_named_in_one_word(self):
        self.write(SKILL, SKILL_TEXT + "\n")
        head = self.commit("touch")
        # A wrong key: the gateway's 401.
        gateway = self.gateway()
        code, out, err = self.run_evals(head, gateway, "--json", key="wrong")
        self.assertEqual(code, 0, err)
        [row] = json.loads(out)["cases"]
        self.assertEqual(row["base"], {"present": True, "passed": 0, "runs": 3, "errors": ["http_401"] * 3})
        self.assertEqual({r["status"] for r in gateway.refused}, {401})
        self.assertNotIn("Authentication Error", out + err)

        # A model the gateway does not serve: LiteLLM's 400.
        gateway = self.gateway()
        code, out, err = self.run_evals(head, gateway, "--json", model="no-such-model")
        self.assertEqual(code, 0, err)
        [row] = json.loads(out)["cases"]
        self.assertEqual(row["head"]["errors"], ["http_400"] * 3)
        self.assertNotIn("Invalid model name", out + err)

        # A 200 that is not a completion, and a completion whose content is null (the reference allows null content).
        for body in ({"error": "not a completion"},
                     {"id": "x", "object": "chat.completion", "choices": [{"index": 0, "finish_reason": "stop",
                                                                          "message": {"role": "assistant", "content": None}}]}):
            code, out, err = self.run_evals(head, self.gateway(lambda route, model, given, body=body: (200, body)))
            self.assertEqual(code, 0, err)
            self.assertIn("0/3 (no answer: not_a_completion)", out)

        # Nothing listening at the address: unreachable.
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        code, out, err = self.run_evals(head, self.gateway(), url=f"http://127.0.0.1:{port}")
        self.assertEqual(code, 0, err)
        self.assertIn("0/3 (no answer: unreachable)", out)

    def test_refused_inputs(self):
        no_request = self.gateway(lambda *args: self.fail("refused input reached the gateway"))

        code, out, err = self.run_evals(self.base, no_request, key="")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("REVIEW_GATEWAY_KEY is required", err)
        code, out, err = self.run_evals("no-such-branch", no_request)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("refused: not a commit", err)
        for n, cases in enumerate(({"version": 1, "cases": [dict(CASES["cases"][0], checks=[{"regex": "sec.*"}])]},
                      {"version": 1, "cases": [CASES["cases"][0], CASES["cases"][0]]},
                      {"version": 1, "cases": [dict(CASES["cases"][0], file="../outside")]},
                      {"version": 2, "cases": []})):
            self.write("data/skill-cases.json", json.dumps(cases))
            self.base = self.commit("bad cases")
            self.write(SKILL, SKILL_TEXT + f"\nedit {n}\n")
            head = self.commit("touch")
            code, out, err = self.run_evals(head, no_request)
            self.assertEqual((code, out), (2, ""), cases)
            self.assertIn("refused:", err)
        self.assertEqual((no_request.seen, no_request.refused), ([], []))


if __name__ == "__main__":
    unittest.main()
