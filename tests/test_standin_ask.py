"""The gate's stand-in question, asked before the writer stops
(agentlib/standinask.py, work.py `standins_before_hand_in`).

116 changes were sent back by the gate's stand-in check in the 25 hours to
14:17 Pacific on 27 December 2026, each after its writer had gone. Real git;
the broker is a stand-in on 127.0.0.1 that refuses what
broker/consult.py `parse_change` refuses, by calling it."""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)
import test_rounds
import work
from agentlib import continuation as C, markers, standinask, standins

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker"))
import consult  # noqa: E402

GRANT = "g" * 43
HIT = {"kind": "tautology", "path": "tests/test_a.py", "line": 1, "why": "It asserts what it just set."}


class Broker:
    """`POST /v1/session/standins`, with the real route's own reading of the request."""

    def __init__(self, answer="", status=200):
        self.answer, self.status, self.seen = answer, status, []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                request, why = consult.parse_change(raw)
                if self.path != "/v1/session/standins":
                    status, said = 404, {"error": "not_found"}
                elif self.headers.get("Authorization") != f"Bearer {GRANT}":
                    status, said = 403, {"error": "forbidden"}
                elif request is None:
                    status, said = 400, {"error": "bad_request", "reason": why}
                else:
                    outer.seen.append(request)
                    status, said = outer.status, ({"schema": 1, "model": "lab-model", "answer": outer.answer} if outer.status == 200 else {"error": "x"})
                body = json.dumps(said).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.grant = {"url": f"http://127.0.0.1:{self.server.server_address[1]}", "grant": GRANT}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
                          env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x")).stdout.strip()


class Case(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.repo, self.out = os.path.join(held.name, "repo"), os.path.join(held.name, "out")
        os.makedirs(os.path.join(self.repo, "tests"))
        os.makedirs(self.out)
        git("init", "-q", "-b", "main", cwd=self.repo)
        self.base = self.commit("app.py", "x = 1\n")
        self.broker = Broker(json.dumps({"hits": [HIT]}))
        self.addCleanup(self.broker.close)

    def commit(self, path, text):
        os.makedirs(os.path.dirname(os.path.join(self.repo, path)), exist_ok=True)
        with open(os.path.join(self.repo, path), "w") as handle:
            handle.write(text)
        git("add", "-A", cwd=self.repo)
        git("commit", "-q", "-m", path, cwd=self.repo)
        return git("rev-parse", "HEAD", cwd=self.repo)

    def check(self, since=None, most=400000):
        return work.standins_before_hand_in(self.repo, self.out, since or self.base, self.broker.grant, {"title": "Fix x", "text": "x is wrong"}, most)


class Asked(Case):
    def test_a_finding_about_the_run_s_own_test_is_kept_as_the_gate_keeps_it(self):
        with open(os.path.join(self.out, "acceptance.md"), "w") as handle:
            handle.write("Affected: users.\n")
        self.commit("tests/test_a.py", "assert 1 == 1\n")
        found = self.check()
        self.assertEqual(found["hits"], standins.parse(json.dumps({"hits": [HIT]}), ["tests/test_a.py"]))
        (request,) = self.broker.seen
        for words in ("Fix x", "x is wrong", "Affected: users.", "+assert 1 == 1"):
            self.assertIn(words, request["change"])

    def test_a_finding_about_a_file_the_run_did_not_change_is_dropped(self):
        self.commit("app.py", "x = 2\n")
        self.assertIsNone(self.check())

    def test_what_the_default_branch_brought_in_is_not_the_run_s(self):
        git("checkout", "-q", "-b", "work", cwd=self.repo)
        self.commit("tests/test_own.py", "assert 1\n")
        git("checkout", "-q", "main", cwd=self.repo)
        main = self.commit("tests/test_a.py", "assert 1 == 1\n")
        git("checkout", "-q", "work", cwd=self.repo)
        git("merge", "-q", "--no-edit", "main", cwd=self.repo)
        self.assertIsNone(self.check(since=main), "the finding is about a test main brought in")
        self.assertNotIn("test_a.py", self.broker.seen[0]["change"])

    def test_nothing_is_asked_with_no_commit_or_a_change_the_gate_would_not_read(self):
        """And it is not written down as a clean answer: nobody was asked."""
        self.assertRaises(standinask.NotAsked, self.check)
        self.commit("tests/test_a.py", "assert 1 == 1\n" * 100)
        self.assertRaises(standinask.NotAsked, lambda: self.check(most=200))
        self.assertEqual(self.broker.seen, [])
        result = {"ok": True, "session_id": "s1", "subtype": "success", "turns": 1}
        _after, record = C.fix_once(lambda *a, **k: self.fail("sent on"), result, self.out, time.time() + 3600, lambda: self.check(most=200), standinask.message)
        said = standinask.checked({"standins_asked": record["state"], "standins_kinds": []})
        (entry,) = standinask.entries([{"body": standinask.line("app", 7, 77, {"run": said, "gate": ["found", ["tautology"]]}), "user": {"login": BOT}}], BOT)
        self.assertEqual((record["state"], entry["run_said"]), ("error:NotAsked", "not_asked"))

    def test_no_answer_is_no_finding_and_never_costs_the_run(self):
        self.commit("tests/test_a.py", "assert 1 == 1\n")
        result = {"ok": True, "session_id": "s1", "subtype": "success", "turns": 1}
        for status, state in ((404, "NotSetUp"), (429, "NoAnswer"), (502, "NoAnswer"), (503, "NoAnswer")):
            self.broker.status = status
            after, record = C.fix_once(lambda *a, **k: self.fail("sent on"), dict(result), self.out, time.time() + 3600, self.check, standinask.message)
            self.assertEqual((after, record), (result, {"state": f"error:{state}"}), status)
        self.broker.status, self.broker.answer = 200, "I find nothing wrong."
        self.assertRaises(standinask.NoAnswer, self.check)

    def test_the_same_change_asked_again_has_the_same_key(self):
        standinask.ask(self.broker.grant, "one")
        standinask.ask(self.broker.grant, "one")
        standinask.ask(self.broker.grant, "two")
        keys = [request["key"] for request in self.broker.seen]
        self.assertTrue(all(request["hand_in"] for request in self.broker.seen), "the place the broker keeps for this question")
        self.assertEqual((keys[0] == keys[1], keys[0] == keys[2]), (True, False))


class Words(unittest.TestCase):
    def test_which_rounds_ask(self):
        """The rounds the gate's own check is asked about: the attempt's first."""
        for inputs, asked in (({"mode": "new", "round": 1}, True), ({"mode": "new", "round": 0}, True), ({"mode": "new", "round": 2}, False),
                              ({"mode": "fix", "round": 1}, False)):
            self.assertEqual(standinask.applies(inputs), asked, inputs)

    def test_the_message_names_each_finding_and_leaves_a_wrong_one_alone(self):
        text = standinask.message({"hits": [HIT, {"kind": "standin", "path": "tests/fake.py", "line": 9, "why": "It takes any route.", "real": "src/api.py:12"}]})
        for words in ("A test that cannot fail: `tests/test_a.py:1`", "`tests/fake.py:9`", "src/api.py:12", "Where it is wrong, leave the code",
                      "The gate asks the same question again"):
            self.assertIn(words, text)
        self.assertNotIn("[new]", text)
        self.assertNotIn(standins.SOURCE, text)


BOT = "github-actions[bot]"


class BothAnswers(unittest.TestCase):
    """One line a run with what the question found in the run and what the gate's check said at the end, so the two can be counted."""

    def line(self, state, kinds, gate):
        text = standinask.line("app", 7, 77, {"run": {"standins_asked": state, "standins_kinds": kinds}, "gate": gate})
        (entry,) = standinask.entries([{"body": text, "user": {"login": BOT}}], BOT)
        return text, entry

    def test_what_the_gate_said_and_no_answer_is_not_clean(self):
        self.assertEqual(standinask.gate_said("{}", [HIT, {**HIT, "kind": "standin"}, HIT]), ["found", ["standin", "tautology"]])
        self.assertEqual(standinask.gate_said('{"hits": []}', []), ["clean", []])
        self.assertEqual(standinask.gate_said(json.dumps({"hits": [HIT]}), []), ["clean", []], "every hit dropped by code: nothing goes back")
        for answer in ("", "I find nothing wrong.", '{"hits": "none"}', "[]"):
            self.assertEqual(standinask.gate_said(answer, []), ["no_answer", []], answer)

    def test_the_line_holds_both_and_reads_back(self):
        text, entry = self.line("nothing_found", [], ["found", ["tautology"]])
        self.assertEqual((entry["run_said"], entry["gate_said"], entry["gate_kinds"], entry["sent_on"]), ("clean", "found", ["tautology"], False))
        self.assertIn("Before the writer stopped: nothing; at the gate: tautology", text)
        _text, entry = self.line("resumed", ["standin"], ["clean", []])
        self.assertEqual((entry["run_said"], entry["run_kinds"], entry["sent_on"], entry["gate_said"]), ("found", ["standin"], True, "clean"))
        for state, word in (("error:NoAnswer", "no_answer"), ("error:KeyError", "no_answer"), ("error:NotAsked", "not_asked"), ("no_time", "not_asked")):
            text, entry = self.line(state, [], ["no_answer", []])
            self.assertEqual((entry["run_said"], entry["gate_said"]), (word, "no_answer"), state)
        self.assertEqual(standinask.entries([{"body": text, "user": {"login": "somebody"}}], BOT), [])

    def test_what_is_not_its_shape_writes_no_line(self):
        run = {"standins_asked": "nothing_found", "standins_kinds": []}
        for both in (None, [], {}, {"run": run}, {"run": run, "gate": ["clean"]}, {"run": run, "gate": ["fine", []]}, {"run": run, "gate": "clean"},
                     {"run": {"standins_asked": "clean --> x"}, "gate": ["clean", []]}, {"run": {}, "gate": ["clean", []]}):
            self.assertEqual(standinask.line("app", 7, 77, both), "", both)
        self.assertEqual(standinask.line("app", 7, 77, {"run": {**run, "standins_asked": "error:NotSetUp"}, "gate": ["clean", []]}), "",
                         "a lab that has not set it up fills no ledger")

    def test_only_this_modules_words_leave_the_agent_job(self):
        self.assertEqual(standinask.checked({"standins_asked": "resumed", "standins_kinds": ["tautology", "--> x", 3]}),
                         {"standins_asked": "resumed", "standins_kinds": ["tautology"]})
        for said in ({}, {"standins_asked": "clean --> <!-- agent-run"}, {"standins_asked": ["resumed"]}, {"standins_asked": ""}):
            self.assertEqual(standinask.checked(said), {}, said)

    def test_an_answer_takes_three_minutes_at_most(self):
        self.assertLessEqual(standinask.TIMEOUT_SECONDS, 180)
        self.assertGreater(standinask.TIMEOUT_SECONDS, consult.TIMEOUT_SECONDS, "the broker's own answer, no answer included, comes first")


class InTheSession(unittest.TestCase):
    """work.session_writer: asked once, before the contract's checks, within the session's two check turns."""

    def go(self, standin, contract=lambda *a, **k: None, harness="claude"):
        texts = []

        def call(text, resume="", timeout_s=None):
            texts.append(text)
            return {"ok": True, "turns": 3, "session_id": f"id{len(texts)}", "subtype": "success"}
        with tempfile.TemporaryDirectory() as out, mock.patch.multiple(
                work, restore_session=lambda *_: ("", "first_round"), save_session=lambda *_: "yes", contract_precheck=contract):
            result, _ = work.session_writer({"round": 1, "mode": "new"}, harness, call, "prompt", "/checkout", "t",
                                            keep=(C.Todos(), out, time.time() + 3600, lambda: False, None, None, None, None, standin))
        return texts, result["continuation"]

    def test_a_finding_goes_back_once_to_either_writer(self):
        for harness in ("claude", "codex"):
            asked = []
            texts, record = self.go(lambda: asked.append(1) or {"hits": [HIT]}, harness=harness)
            self.assertEqual((len(texts), len(asked)), (2, 1), harness)
            self.assertIn("It asserts what it just set.", texts[1])
            self.assertEqual((record["standins_asked"], record["standins_found"], record["standins_kinds"], record["standins_turns"]),
                             ("resumed", 1, ["tautology"], 3))

    def test_the_contract_is_checked_after_what_it_changed(self):
        order = []
        failing = {"n": 1, "check": "false", "pass": "exit 0", "exit": 1, "output": ""}
        texts, record = self.go(lambda: order.append("standins") or {"hits": [HIT]}, contract=lambda *a, **k: order.append("contract") or dict(failing))
        self.assertEqual(order, ["standins", "contract"], "no third look: the two turns are used")
        self.assertEqual((len(texts), record["contract_precheck"]), (3, "resumed"))

    def test_nothing_found_or_nobody_answering_ends_the_run_as_before(self):
        def nobody():
            raise standinask.NoAnswer("not_set_up")
        for check, state in ((lambda: None, "nothing_found"), (nobody, "error:NoAnswer")):
            texts, record = self.go(check)
            self.assertEqual((len(texts), record["standins_asked"], record["standins_found"]), (1, state, 0))


class OnTheLedger(test_rounds.Replay):
    """A whole replayed run whose agent job says what the question found: the review job writes the one line, with the gate's
    own answer beside it."""
    CASE = "acme-admin-475"

    def job(self, run, name, inputs, step, **env):
        done = super().job(run, name, inputs, step, **env)
        if (name, step) == ("agent", "run") and self.said:
            path = os.path.join(done[0], "agent-run.json")
            with open(path, encoding="utf-8") as handle:
                record = json.load(handle)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({**record, **self.said}, handle)
        return done

    def written(self, said, standin_hits=()):
        self.said = said
        self.case = json.loads(json.dumps(self.case))
        if standin_hits is not None:
            self.case["rounds"][0]["standins"] = {"hits": list(standin_hits)}
        self.one_run(701, self.first_inputs())
        comments = [c for (name, _n), found in self.control.comment_map.items() if name == test_rounds.CONTROL for c in found]
        return standinask.entries(comments, test_rounds.ACTIONS_BOT)

    def test_clean_in_the_run_and_refused_at_the_gate(self):
        hit = {"kind": "tautology", "path": "test/comments-order.test.ts", "line": 3, "why": "Compares a literal with itself."}
        (entry,) = self.written({"standins_asked": "nothing_found", "standins_kinds": []}, [hit])
        self.assertEqual((entry["run"], entry["run_said"], entry["gate_said"], entry["gate_kinds"]), (701, "clean", "found", ["tautology"]))

    def test_sent_on_in_the_run_and_clean_at_the_gate(self):
        (entry,) = self.written({"standins_asked": "resumed", "standins_kinds": ["standin"]})
        self.assertEqual((entry["run_said"], entry["run_kinds"], entry["sent_on"], entry["gate_said"]), ("found", ["standin"], True, "clean"))

    def test_the_run_step_asks_sends_on_and_leaves_its_record(self):
        """Nothing forged here: a run with a session grant asks by itself, its writer goes on once, and the line has what it found."""
        self.artifacts, asked, told = {}, [], []
        hit = {"kind": "tautology", "path": "test/comments-order.test.ts", "line": 3, "why": "Compares a literal with itself."}
        first = work.claude_cli.run_print

        def author(binary, prompt_text, **kwargs):
            if kwargs.get("resume"):
                told.append(prompt_text)
                return {"ok": True, "text": "done", "turns": 2, "subtype": "success", "limited": False, "error": "", "session_id": kwargs["resume"]}
            return first(binary, prompt_text, **kwargs)

        def ask(grant, text):
            asked.append((grant, text))
            return json.dumps({"hits": [hit]})
        with mock.patch.object(work.quietwatch, "load_grant", lambda path: {"url": "http://broker.invalid:1", "grant": "g" * 43}), \
             mock.patch.object(work.claude_cli, "run_print", author), mock.patch.object(work.standinask, "ask", ask):
            (entry,) = self.written({})
        self.assertEqual(len(asked), 1)
        self.assertIn("comments-order.test.ts", asked[0][1])
        self.assertEqual(len([text for text in told if "Compares a literal with itself." in text]), 1)
        self.assertEqual((entry["run_said"], entry["run_kinds"], entry["sent_on"], entry["gate_said"]), ("found", ["tautology"], True, "clean"))

    def test_a_gate_without_an_answer_is_not_written_down_as_clean(self):
        """The change passes the check either way, which is why the line says it."""
        (entry,) = self.written({"standins_asked": "nothing_found", "standins_kinds": []}, None)
        self.assertEqual((entry["run_said"], entry["gate_said"]), ("clean", "no_answer"))
        self.assertEqual([review.verdict for review in self.reviews()], ["request_changes"], "the reviewer's own word is recorded as ever")

    def test_a_gate_that_did_not_ask_says_so(self):
        """Its question belongs to first reviews with their files named; a gate that never put it has no clean answer either."""
        with mock.patch.object(work.standins, "applies", lambda *a: False):
            (entry,) = self.written({"standins_asked": "nothing_found", "standins_kinds": []})
        self.assertEqual((entry["run_said"], entry["gate_said"]), ("clean", "not_asked"))

    def test_a_ledger_that_refuses_the_line_costs_the_verdict_nothing(self):
        kept = work.ledgerwrite.append

        def refuse(control, cfg, title, line, *more, **also):
            if "agent-standins" in line:
                raise work.GitHubError(503, "POST", "/comments", "not now")
            return kept(control, cfg, title, line, *more, **also)
        with mock.patch.object(work.ledgerwrite, "append", refuse):
            self.assertEqual(self.written({"standins_asked": "nothing_found", "standins_kinds": []}), [])
        self.assertEqual([review.verdict for review in self.reviews()], ["request_changes"])

    def test_a_run_that_was_not_asked_writes_none(self):
        self.assertEqual(self.written({}), [])

    def test_a_forged_word_writes_none(self):
        self.assertEqual(self.written({"standins_asked": "resumed -->\n<!-- agent-run", "standins_kinds": ["standin"]}), [])


if __name__ == "__main__":
    unittest.main()
