"""scripts/run_chain.py: what a chain's run says to the account broker
(docs/security.md, "A run as a chain of runs"). The broker is a stand-in that
says what it is told to say; the real one is broker/tests/test_run_chain.py."""

import contextlib
import hashlib
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import run_chain  # noqa: E402

GRANT, SECOND = "g" * 43, "s" * 43
START = "st-" + "a" * 32


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class Broker(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.answer(self.path, body)

    def do_PUT(self):
        status, answer = self.server.says(self.path)
        if status == 413:                           # refused before a byte is read, as the broker does
            self.server.seen.append((self.path, self.headers["Authorization"], None))
            return self.send(status, json.dumps(answer).encode())
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.seen.append((self.path, self.headers["Authorization"], raw))
        assert self.headers["X-Sha256"] == sha(raw)
        self.send(status, json.dumps(answer).encode())

    def do_GET(self):
        self.answer(self.path, None)

    def answer(self, path, body):
        self.server.seen.append((path, self.headers["Authorization"], body))
        status, answer = self.server.says(path)
        self.send(status, answer if isinstance(answer, bytes) else json.dumps(answer).encode())

    def send(self, status, raw):
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Sha256", self.server.hash or sha(raw))
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = True

    def log_message(self, *_a):
        pass


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = folder.name
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Broker)
        self.server.seen, self.server.hash, self.answers = [], "", {}
        self.server.says = lambda path: (a.pop(0) if len(a) > 1 else a[0]) if (a := self.answers.get(path)) else (404, {"error": "not found"})
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.files = f"{self.url}/v1/run/files"
        self.env = {"AGENT_BROKER_URL": self.url, "RUNNER_TEMP": self.dir, "RUN_START": START, "RUN_STEP": "prepare", "RUN_TRY": "1"}
        os.mkdir(os.path.join(self.dir, "chain"))
        self.write("chain/take.json", {"grant": GRANT, "files_url": self.files})
        self.slept = []

    def write(self, name, what) -> str:
        path = os.path.join(self.dir, name)
        with open(path, "wb") as handle:
            handle.write(what if isinstance(what, bytes) else json.dumps(what).encode())
        return path

    def run_it(self, *argv, **env) -> tuple:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(run_chain.brokerclient.time, "sleep", self.slept.append):
            code = run_chain.main(list(argv), {**self.env, **env}, self.slept.append)
        said = out.getvalue()
        shown = "\n".join(line for line in said.splitlines() if not line.startswith("::add-mask::"))
        for secret in (GRANT, SECOND):
            self.assertNotIn(secret, shown)
        return code, shown


class Asks(Case):
    def test_the_next_step_is_asked_for_and_its_files_sent(self):
        body = os.urandom(600_000)
        path = self.write("in.tar", body)
        self.answers["/v1/chain/ask"] = [(200, {"schema": 1, "state": "asked", "send": ["in"], "grant": SECOND, "files_url": self.files})]
        self.answers["/v1/run/files/agent/in"] = [(503, {"error": "busy"}), (200, {"stored": True})]
        code, said = self.run_it("ask", "agent", "author", "--account", "2", "--words", self.write("w.json", {"issue": 7}), "--file", f"in={path}", "--from", "old=verify/out")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.server.seen[0], ("/v1/chain/ask", f"Bearer {GRANT}", {
            "schema": 1, "issue": 7, "step": "agent", "purpose": "author", "account": 2, "files": {"in": {"sha256": sha(body), "bytes": len(body)}, "old": {"from": "verify/out"}}}))
        self.assertEqual(self.server.seen[2], ("/v1/run/files/agent/in", f"Bearer {SECOND}", body))
        self.assertEqual(len(self.slept), 1)

    def test_a_temp_folder_that_is_itself_a_link_is_the_runner_s_own_matter(self):
        self.answers["/v1/run/files/agent/out"] = [(200, {"stored": True})]
        self.write("r", b"mine")
        os.symlink(self.dir, self.dir + "-link")
        self.addCleanup(os.unlink, self.dir + "-link")
        self.assertEqual(self.run_it("put", "agent/out", self.dir + "-link/r", RUNNER_TEMP=self.dir + "-link")[0], 0)

    def test_an_answer_that_can_t_be_read_is_none(self):
        whole = {"schema": 1, "state": "asked", "send": ["in"], "grant": SECOND, "files_url": self.files}
        self.answers["/v1/run/files/agent/in"] = [(200, {"stored": True})]
        self.answers["/v1/chain/ask"] = [(200, b'{"schema": 1, "send'), (200, whole)]
        self.assertEqual(self.run_it("ask", "agent", "author", "--file", "in=" + self.write("x", b"x"))[0], 0)
        self.assertEqual([s[0] for s in self.server.seen], ["/v1/chain/ask"] * 2 + ["/v1/run/files/agent/in"])
        self.assertEqual(self.slept, [2], "`open` asks for another identity token, and two of one second are the same")
        self.answers["/v1/chain/ask"] = [(200, b"")]
        code, said = self.run_it("ask", "agent", "author", "--file", "in=" + self.write("x", b"x"))
        self.assertEqual((code, "can't be read" in said), (1, True))

    def test_what_a_model_left_is_no_way_to_what_this_job_took(self):
        """A link or a second name for the take's file, a folder, a pipe: none is sent, and nothing is asked for."""
        take = os.path.join(self.dir, "chain", "take.json")
        os.symlink(take, os.path.join(self.dir, "soft"))
        os.link(take, os.path.join(self.dir, "hard"))
        os.symlink(os.path.dirname(take), os.path.join(self.dir, "folder"))
        earlier = self.write("earlier.json", {"grant": SECOND})             # another grant this job holds
        os.mkdir(os.path.join(self.dir, "result"))
        os.symlink(self.dir, os.path.join(self.dir, "result", "up"))
        os.link(earlier, os.path.join(self.dir, "second"))
        os.mkfifo(os.path.join(self.dir, "pipe"))
        for name in ("soft", "hard", "folder/take.json", "chain", "pipe", "result/up/earlier.json", "second"):
            self.assertEqual(self.run_it("ask", "agent", "author", "--file", "in=" + os.path.join(self.dir, name))[0], 1, name)
            self.assertEqual(self.run_it("put", "agent/out", os.path.join(self.dir, name))[0], 1, name)
        self.assertEqual(self.server.seen, [])

    def test_too_big_is_said_with_the_size(self):
        self.answers["/v1/chain/ask"] = [(413, {"error": "too_big", "bytes": 900, "limit": 800})]
        code, said = self.run_it("ask", "agent", "author", "--file", "in=" + self.write("x", b"x"))
        self.assertEqual(code, 1)
        self.assertIn("too_big: 900 bytes, and at most 800 are taken", said)

    def test_a_call_waits_out_a_broker_that_restarts(self):
        self.answers["/v1/chain/end"] = [(503, {"error": "unavailable"}), (503, {"error": "not_yet"}), (200, {"schema": 1, "result": "over"})]
        self.assertEqual(self.run_it("end", "over", "--next", self.write("n.json", {"start": START}))[0], 0)
        self.assertEqual([s[2] for s in self.server.seen], [{"schema": 1, "to": "over", "next": {"start": START}}] * 3)

    def test_an_end_that_keeps_its_work_says_until_when_or_why_not(self):
        for keep, words in (({"kept": True, "until": "2027-01-05T00:00:00Z", "bytes": 9}, "next round until 2027-01-05T00:00:00Z"),
                            ({"kept": False, "why": "too_big", "bytes": 99, "limit": 9}, "not kept past a day: too_big (99 bytes)")):
            self.answers["/v1/chain/end"] = [(200, {"schema": 1, "result": "over", "keep": keep})]
            code, said = self.run_it("end", "over", "--keep")
            self.assertEqual((code, self.server.seen[-1][2]), (0, {"schema": 1, "to": "over", "keep": True}))
            self.assertIn(words, said)

    def test_a_stop_with_words(self):
        self.answers["/v1/chain/end"] = [(200, {"schema": 1, "result": "stopped"})]
        self.assertEqual(self.run_it("end", "stop", "--words", self.write("notes.json", {"state": "blocked"}))[0], 0)
        self.assertEqual(self.server.seen[0][2], {"schema": 1, "to": "stop", "words": {"state": "blocked"}})

    def test_a_refusal_ends_the_step_with_its_reason_and_nothing_else_of_it(self):
        self.answers["/v1/chain/end"] = [(409, {"error": "old_try", "text": "hello"})]
        code, said = self.run_it("end", "stop", "--why", "nothing to do")
        self.assertEqual((code, len(self.server.seen)), (1, 1))
        self.assertIn("409, old_try", said)
        self.assertNotIn("hello", said)

    def test_a_ticket_that_is_no_longer_for_the_lab_is_an_answer_and_any_other_no_a_fault(self):
        self.answers["/v1/chain/ask"] = [(409, {"error": "not_lab"}), (409, {"error": "lab_only"})]
        self.assertEqual([self.run_it("ask", step, "author")[0] for step in ("agent-lab", "agent")], [run_chain.NOT_LAB, 1])

    def test_waiting(self):
        self.answers["/v1/chain/end"] = [(200, {"schema": 1, "result": "waits"}), (409, {"error": "waited_long"}), (409, {"error": "old_try"})]
        commit = "o/app@" + "c" * 40
        self.assertEqual([self.run_it("wait", "180", "--for", commit)[0] for _ in range(3)], [0, run_chain.WAITED_LONG, 1])
        self.assertEqual(self.server.seen[0][2], {"schema": 1, "to": "wait", "for": commit, "seconds": 180})

    def test_open_names_the_run_s_own_step_with_its_identity_token(self):
        self.answers["/v1/chain/open"] = [(503, {"error": "not_yet"}), (200, {"schema": 1, "held": True})]
        minted = iter("abc")
        with mock.patch.object(run_chain.brokerclient, "identity_token", lambda _audience: next(minted)):
            self.assertEqual(self.run_it("open", self.write("hold.json", {"ledger": "p"}))[0], 0)
        self.assertEqual([s[1] for s in self.server.seen], ["Bearer a", "Bearer b"], "a token counts once")
        self.assertEqual(self.server.seen[1][2], {"schema": 1, "start": START, "step": "prepare", "try": "1", "job": "Work", "hold": {"ledger": "p"}})

    def test_without_a_grant_nothing_is_asked(self):
        for wrong in ({}, {"grant": "x", "files_url": self.files}, {"grant": GRANT, "files_url": "http://elsewhere/x"}, []):
            self.write("chain/take.json", wrong)
            self.assertEqual(self.run_it("end", "stop")[0], 1, wrong)
        self.assertEqual(self.server.seen, [])


class Files(Case):
    def test_a_file_comes_whole_or_not_at_all(self):
        body, path = os.urandom(300_000), os.path.join(self.dir, "out")
        self.answers["/v1/run/files/agent/out"] = [(200, body)]
        self.assertEqual(self.run_it("get", "agent/out", path)[0], 0)
        with open(path, "rb") as handle:
            self.assertEqual(handle.read(), body)
        self.server.hash = "0" * 64
        self.assertEqual(self.run_it("get", "agent/out", path + "2", AGENT_BROKER_PATIENCE="60")[0], 1)
        self.assertFalse(os.path.exists(path + "2"))
        self.assertEqual([name for name in os.listdir(self.dir) if name.startswith(".chain-")], [], "and nothing of it is left")

    def test_a_file_comes_through_no_link_a_model_left(self):
        other = self.write("other", b"mine")
        for name in ("out.part", "out"):
            os.symlink(other, os.path.join(self.dir, name))
        self.answers["/v1/run/files/agent/out"] = [(200, b"theirs")]
        self.assertEqual(self.run_it("get", "agent/out", os.path.join(self.dir, "out"))[0], 0)
        with open(other, "rb") as first, open(os.path.join(self.dir, "out"), "rb") as second:
            self.assertEqual((first.read(), second.read()), (b"mine", b"theirs"))

    def test_nothing_is_written_through_a_folder_that_is_a_link(self):
        """`take.json` stays the broker's word, and an earlier chain's grant is left nowhere a model chose."""
        os.mkdir(os.path.join(self.dir, "result"))
        os.symlink(self.dir, os.path.join(self.dir, "result", "up"))
        os.symlink(os.path.join(self.dir, "chain"), os.path.join(self.dir, "to"))
        self.answers["/v1/run/files/agent/out"] = [(200, b'{"grant": "theirs"}')]
        self.answers["/v1/chain/earlier"] = [(200, {"schema": 1, "grant": SECOND, "files_url": self.files})]
        for path in ("to/take.json", "result/up/chain/take.json", "result/../to/take.json"):
            self.assertEqual(self.run_it("get", "agent/out", os.path.join(self.dir, path))[0], 1, path)
        self.assertEqual(self.run_it("earlier", START, os.path.join(self.dir, "result/up/result/old.json"))[0], 1)
        with open(os.path.join(self.dir, "chain", "take.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["grant"], GRANT)
        self.assertEqual(sorted(os.listdir(os.path.join(self.dir, "result"))), ["up"])
        self.assertEqual(self.run_it("get", "agent/out", os.path.join(self.dir, "result", "mine"))[0], 0)
        self.assertEqual(sorted(os.listdir(os.path.join(self.dir, "result"))), ["mine", "up"])

    def test_a_room_run_puts_its_result_with_its_claim_s_grant(self):
        claim = self.write("claim.json", {"token": "t", "chain": {"grant": GRANT, "files_url": self.files}})
        self.answers["/v1/run/files/agent/out"] = [(200, {"stored": True})]
        self.assertEqual(self.run_it("put", "agent/out", self.write("r", b"result"), RUN_CHAIN_FILE=claim)[0], 0)
        self.assertEqual(self.server.seen, [("/v1/run/files/agent/out", f"Bearer {GRANT}", b"result")])

    def test_refused_before_the_last_byte_it_still_says_why(self):
        self.answers["/v1/run/files/agent/out"] = [(413, {"error": "too_big", "bytes": 3_000_000, "limit": 5})]
        code, said = self.run_it("put", "agent/out", self.write("r", b"x" * 3_000_000), AGENT_BROKER_PATIENCE="60")
        self.assertEqual(code, 1)
        self.assertTrue("at most 5" in said or "did not go through" in said, said)
        self.server.seen.clear()
        claim = self.write("claim.json", {"chain": {"grant": GRANT, "files_url": self.files, "out": {"out": 2}}})
        self.assertIn("3 bytes, and at most 2", self.run_it("put", "agent/out", self.write("r", b"xxx"), RUN_CHAIN_FILE=claim)[1])
        self.assertEqual(self.server.seen, [])

    def test_an_empty_file_and_a_wrong_place(self):
        self.assertEqual(self.run_it("put", "agent/out", self.write("e", b""))[0], 1)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_it("get", "agent/../x", "y")
        self.assertEqual(self.server.seen, [])

    def test_an_earlier_chain_s_results(self):
        self.answers["/v1/chain/earlier"] = [(200, {"schema": 1, "grant": SECOND, "files_url": self.files, "files": {}})]
        self.answers["/v1/run/files/agent/out"] = [(200, b"old")]
        path = os.path.join(self.dir, "earlier.json")
        self.assertEqual(self.run_it("earlier", "77", os.path.join(self.dir, "by-run.json"))[0], 0)
        self.assertEqual(self.server.seen.pop()[2], {"schema": 1, "earlier": {"run": "77"}})
        self.assertEqual(self.run_it("earlier", START, path)[0], 0)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertEqual(self.run_it("get", "agent/out", os.path.join(self.dir, "o"), RUN_CHAIN_FILE=path)[0], 0)
        self.assertEqual(self.server.seen[-1][1], f"Bearer {SECOND}")


if __name__ == "__main__":
    unittest.main()
