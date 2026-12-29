"""A ghost's live transcript, the sandbox's side (scripts/agentlib/transcript.py,
scrub.py, claude_cli's streaming; docs/sessions.md, "Transcripts"): the CLI's
messages become the lines a person follows, scrubbed of every secret shape,
the run's own token and grants and the business's patterns; they are sent
in batches with numbers that make a resend harmless; nothing reaches the job
log; and nothing is sent unless business.yml turns it on and the run has a
session grant."""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)

from agentlib import claude_cli, config, scrub
from agentlib import transcript as T

import work

GITHUB = "ghp_" + "A" * 36
ANTHROPIC = "sk-ant-oat01-" + "b" * 40
GRANT = "G" * 43


class Scrub(unittest.TestCase):
    def test_every_shape_is_taken_out(self):
        cases = {
            f"token {GITHUB} here": "[REDACTED_GITHUB_TOKEN]",
            f"export ANTHROPIC={ANTHROPIC}": "[REDACTED",
            "curl -H 'Authorization: Bearer abcdefghijklmnopqrstuvwxyz0123' https://x": "Authorization: [REDACTED]",
            "Cookie: session=abc123def456; other=zzz": "Cookie: [REDACTED_COOKIE]",
            "Set-Cookie: sid=0123456789abcdef; HttpOnly": "Set-Cookie: [REDACTED_COOKIE]",
            "git clone https://nick:hunter2hunter2@github.com/x/y": "https://nick:[REDACTED]@github.com",
            "DATABASE_PASSWORD=correcthorsebattery": "DATABASE_PASSWORD=[REDACTED]",
            '{"api_key": "abcdef123456789"}': '"api_key": "[REDACTED]',
            "curl -b sid=0123456789 https://x": "-b [REDACTED]",
            # Built, so that this file itself holds no key-shaped string.
            "AKIA" + "ABCDEFGHIJKLMNOP": "[REDACTED_AWS_KEY_ID]",
            "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n-----END OPENSSH " + "PRIVATE KEY-----": "[REDACTED_PRIVATE_KEY]",
            "sk_live_" + "a" * 24: "[REDACTED_STRIPE_KEY]",
            "AIza" + "B" * 35: "[REDACTED_GOOGLE_KEY]",
        }
        for text, needle in cases.items():
            out = scrub.scrub(text)
            self.assertIn(needle, out, text)
        self.assertNotIn("hunter2", scrub.scrub("https://nick:hunter2hunter2@github.com"))
        self.assertNotIn("correcthorse", scrub.scrub("password: correcthorsebattery"))

    def test_the_runs_own_values_and_the_business_patterns(self):
        out = scrub.scrub(f"the grant is {GRANT}, the internal id ACME-SECRET-42", exact=[GRANT, "short"], extra=scrub.compile_extra([r"ACME-SECRET-[0-9]+"]))
        self.assertNotIn(GRANT, out)
        self.assertIn("[REDACTED_RUN_SECRET]", out)
        self.assertIn("[REDACTED_BUSINESS_PATTERN]", out)
        self.assertEqual(scrub.scrub("a short word", exact=["short"]), "a short word", "values under 8 characters are never redacted by value")

    def test_twice_is_once_and_ordinary_text_stays(self):
        text = f"pytest -q passed; token={GITHUB}; tokens: 3"
        once = scrub.scrub(text)
        self.assertEqual(scrub.scrub(once), once)
        self.assertIn("tokens: 3", once)
        self.assertEqual(scrub.scrub("3 passed in 0.41s\nOK"), "3 passed in 0.41s\nOK")

    def test_clean_drops_terminal_codes(self):
        self.assertEqual(scrub.clean("\x1b[32mPASS\x1b[0m\r\nnext\x07\x00"), "PASS\nnext")


def msg(kind, **body):
    return {"type": kind, **body}


class Lines(unittest.TestCase):
    def setUp(self):
        self.workdir = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(self.workdir, ignore_errors=True))
        self.lines = T.Lines(self.workdir, exact=[ANTHROPIC, GRANT], extra=[__import__("re").compile("ACME-[0-9]+")])

    def test_a_run_becomes_the_lines_a_person_follows(self):
        out = []
        out += self.lines.of(msg("system", subtype="init", model="claude-opus-5-5", tools=["Bash"]))
        out += self.lines.of(msg("assistant", message={"content": [
            {"type": "thinking", "thinking": "private reasoning"},
            {"type": "text", "text": "I will run the tests."},
            {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"command": f"GH_TOKEN={GITHUB} pytest -q", "description": "tests"}},
            {"type": "tool_use", "id": "toolu_2", "name": "Edit", "input": {"file_path": os.path.join(self.workdir, "app/main.py"),
                                                                          "old_string": "a\nb", "new_string": "a\nb\nc"}},
            {"type": "tool_use", "id": "toolu_3", "name": "Read", "input": {"file_path": os.path.join(self.workdir, "README.md")}},
        ]}))
        out += self.lines.of(msg("user", message={"content": [
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": f"3 passed\nkey {ANTHROPIC} ACME-77", "is_error": False},
            {"type": "tool_result", "tool_use_id": "toolu_3", "content": [{"type": "text", "text": "line1\nline2\nsecret file text"}]},
            {"type": "tool_result", "tool_use_id": "toolu_2", "content": "boom", "is_error": True},
        ]}))
        out += self.lines.of(msg("result", subtype="success", is_error=False, num_turns=4))
        kinds = [line["kind"] for line in out]
        self.assertEqual(kinds, ["system", "say", "run", "edit", "read", "output", "output", "output", "system"])
        text = json.dumps(out)
        for gone in ("private reasoning", GITHUB, ANTHROPIC, "ACME-77", "secret file text", self.workdir):
            self.assertNotIn(gone, text)
        run, edit, read = out[2], out[3], out[4]
        self.assertEqual((run["tool"], run["ref"]), ("Bash", "t1"))
        self.assertEqual((edit["path"], edit["text"]), ("app/main.py", "+3 −2"))
        self.assertEqual(read["path"], "README.md")
        bash_out, read_out, edit_out = out[5], out[6], out[7]
        self.assertEqual(bash_out["ref"], "t1")
        self.assertEqual(read_out["text"], "(3 lines)", "what was read is named, not copied")
        self.assertTrue(edit_out["error"])
        self.assertEqual(out[-1]["text"], "The ghost finished after 4 turns.")

    def test_long_output_keeps_its_head_and_tail(self):
        self.lines.of(msg("assistant", message={"content": [{"type": "tool_use", "id": "x", "name": "Bash", "input": {"command": "make"}}]}))
        big = "HEAD" + "x" * 20000 + "TAIL"
        (line,) = self.lines.of(msg("user", message={"content": [{"type": "tool_result", "tool_use_id": "x", "content": big}]}))
        self.assertTrue(line["text"].startswith("HEAD") and line["text"].endswith("TAIL"))
        self.assertLessEqual(len(line["text"]), T.MAX_OUTPUT + 60)
        self.assertEqual(line["cut"], len(big) - T.MAX_OUTPUT)
        self.assertIn(f"{line['cut']} characters cut", line["text"])

    def test_unknown_messages_say_nothing(self):
        for message in ({"type": "rate_limit_event"}, {"type": "system", "subtype": "hook_response"}, "x", None, {"type": "assistant", "message": None}):
            self.assertEqual(self.lines.of(message), [])


class Sender(unittest.TestCase):
    def make(self, answers):
        posted = []

        def post(body):
            posted.append(json.loads(body))
            answer = answers.pop(0) if answers else (200, {"status": "kept", "kept": len(posted[-1]["lines"]), "duplicate": 0})
            return answer

        sender = T.Sender({"grant": GRANT, "url": "http://127.0.0.1:9"}, post=post, sleep=lambda _s: None)
        return sender, posted

    def test_batched_numbered_and_ended(self):
        sender, posted = self.make([])
        for n in range(250):
            sender.add({"kind": "say", "text": f"line {n}"})
        counts = sender.close("over")
        ks = [line["k"] for body in posted for line in body["lines"]]
        self.assertEqual(ks, list(range(1, 252)))
        self.assertTrue(all(len(body["lines"]) <= T.BATCH_LINES for body in posted))
        last = posted[-1]["lines"][-1]
        self.assertEqual((last["kind"], last["end"]), ("system", True))
        self.assertEqual(counts["kept"], 251)

    def test_a_retry_sends_the_same_numbers(self):
        sender, posted = self.make([(503, {})])
        sender.add({"kind": "say", "text": "one"})
        sender.add({"kind": "say", "text": "two"})
        counts = sender.close("", timeout=30)
        self.assertEqual(len(posted), 2)
        self.assertEqual(posted[0]["lines"], posted[1]["lines"], "the same lines, the same numbers")
        self.assertEqual(counts["kept"], 2)
        # Away to the end: what is left is counted as lost, never hangs the run.
        sender, posted = self.make([(503, {}), (0, {})])
        sender.add({"kind": "say", "text": "one"})
        counts = sender.close("", timeout=30)
        self.assertEqual((len(posted), counts["lost"]), (2, 1))

    def test_trimmed_or_refused_stops_sending(self):
        for answer, why in (((200, {"status": "trimmed", "kept": 0}), "trimmed"), ((404, {"error": "not_enabled"}), "refused_404"),
                            ((403, {}), "refused_403")):
            sender, posted = self.make([answer])
            sender.add({"kind": "say", "text": "one"})
            time.sleep(T.FLUSH_SECONDS + 0.6)
            sender.add({"kind": "say", "text": "two"})
            counts = sender.close("over")
            self.assertEqual(len(posted), 1, why)
            self.assertEqual(counts["stopped"], why)

    def test_held_lines_are_bounded_and_say_so(self):
        with mock.patch.object(T, "MAX_PENDING_BYTES", 2000):
            sender = T.Sender.__new__(T.Sender)
            sender.k, sender.lost, sender.counts = 0, 0, {"lost": 0}
            pending = [{"k": n, "at": "x", "kind": "say", "text": "y" * 100} for n in range(1, 40)]
            sender.k = 39
            kept = sender._bound(pending)
        self.assertEqual(kept[0]["kind"], "trimmed")
        self.assertIn("lines were lost here", kept[0]["text"])
        self.assertLessEqual(sum(len(json.dumps(line)) for line in kept[1:]), 2000)

    def test_from_a_grant_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "grant.json")
            self.assertIsNone(T.Sender.from_grant_file(path))
            with open(path, "w") as handle:
                json.dump({"grant": "short", "url": "http://x:1"}, handle)
            self.assertIsNone(T.Sender.from_grant_file(path))
            with open(path, "w") as handle:
                json.dump({"grant": GRANT, "url": "http://agent-broker.agent-broker.svc:8084"}, handle)
            sender = T.Sender.from_grant_file(path, post=lambda body: (200, {"status": "kept", "kept": 0}))
            self.assertIsNotNone(sender)
            sender.close()

    def test_the_runs_secrets_by_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            for part, value in (("agent-session", GRANT), ("agent-media", "M" * 43)):
                os.makedirs(os.path.join(tmp, part))
                with open(os.path.join(tmp, part, "grant.json"), "w") as handle:
                    json.dump({"grant": value}, handle)
            self.assertEqual(set(T.secrets_of_run(ANTHROPIC, tmp)), {ANTHROPIC, GRANT, "M" * 43})


class Streaming(unittest.TestCase):
    """The CLI's output is read as it comes: a message reaches the
    transcript while the process still runs. A stand-in CLI, a real process."""

    def test_messages_arrive_before_the_run_ends(self):
        script = ("import json, sys, time\n"
                  "sys.stdin.read()\n"
                  "print(json.dumps({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'working'}]}}), flush=True)\n"
                  "time.sleep(1.5)\n"
                  "print('not json', flush=True)\n"
                  "print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'num_turns': 1, 'result': 'done'}), flush=True)\n")
        seen = []
        with tempfile.TemporaryDirectory() as tmp:
            started = time.monotonic()
            code, stdout = claude_cli._execute([sys.executable, "-c", script], b"the prompt", tmp, {"PATH": os.environ.get("PATH", "")}, 30,
                                               on_message=lambda m: seen.append((time.monotonic() - started, m["type"])))
        self.assertEqual(code, 0)
        self.assertEqual([kind for _, kind in seen], ["assistant", "result"])
        self.assertLess(seen[0][0], 1.4, "the first message came while the CLI still ran")
        self.assertEqual(claude_cli.summarise(claude_cli.parse_output(stdout))["result"], "done", "the whole output is still read")

    def test_a_broken_callback_changes_nothing_and_the_timeout_holds(self):
        script = "import sys, time\nprint('{\"type\": \"x\"}', flush=True)\ntime.sleep(30)\n"
        with tempfile.TemporaryDirectory() as tmp:
            started = time.monotonic()
            with self.assertRaises(__import__("subprocess").TimeoutExpired):
                claude_cli._execute([sys.executable, "-c", script], b"", tmp, {"PATH": os.environ.get("PATH", "")}, 2, on_message=lambda m: 1 / 0)
            self.assertLess(time.monotonic() - started, 15)


import fake_github as fx  # noqa: E402


class Switch(unittest.TestCase):
    """For any business: off unless its business.yml turns it on. (What
    Bromigos chose is in tests/test_this_business.py.)"""

    def test_business_yml(self):
        self.assertNotIn("sessions:", fx.BUSINESS)
        cfg = config.parse(fx.BUSINESS)
        self.assertFalse(cfg.sessions_transcript, "off when a business leaves it out")
        on = config.parse(fx.BUSINESS + "sessions:\n  transcript: true\n  secret_patterns:\n    - 'ACME-[0-9]+'\n")
        self.assertTrue(on.sessions_transcript)
        self.assertEqual(on.sessions_secret_patterns, ("ACME-[0-9]+",))
        for bad in ("sessions:\n  transcript: yes please\n", "sessions:\n  secret_patterns:\n    - '('\n", "sessions:\n  secret_patterns:\n    - 'x*'\n",
                    "sessions:\n  other: true\n"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(fx.BUSINESS + bad)

    def test_off_or_without_a_grant_nothing_is_sent(self):
        cfg = config.parse(fx.BUSINESS + "sessions:\n  transcript: true\n")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
            off = mock.Mock(sessions_transcript=False, sessions_secret_patterns=())
            self.assertEqual(work.live_transcript(off, "tok", tmp), (None, None))
            self.assertEqual(work.live_transcript(cfg, "tok", tmp), (None, None), "no session grant: nothing")
            os.makedirs(os.path.join(tmp, "agent-session"))
            with open(os.path.join(tmp, "agent-session", "grant.json"), "w") as handle:
                json.dump({"grant": GRANT, "url": "http://127.0.0.1:9"}, handle)
            sender, lines = work.live_transcript(cfg, ANTHROPIC, tmp)
            self.assertIsNotNone(sender)
            self.assertIn(ANTHROPIC, lines.exact)
            self.assertIn(GRANT, lines.exact)
            sender.stopped = "test"
            sender.close()

    def test_the_capability_follows_the_switch(self):
        from agentlib import sessions
        ctx = sessions.Context("bromigos", "acme", "control", "https://github.com", {"app": 101})
        self.assertEqual(ctx.capabilities("app", 1, False)["transcript"]["state"], "not_enabled")
        ctx.transcript = True
        self.assertEqual(ctx.capabilities("app", 1, False)["transcript"]["state"], "available")
        self.assertEqual(ctx.capabilities("app", 1, True)["transcript"]["state"], "unavailable", "runs before transcripts have none")




class ErrorAnnotation(unittest.TestCase):
    """The tick's Plan and Act write one `::error::` line for an error they
    did not expect, which the broker's tick keeper reads from the failed
    job's annotations (broker/tickkeeper.py, 2026-12-07)."""

    def test_type_and_first_line_scrubbed_one_line(self):
        self.assertEqual(scrub.error_annotation("Plan", KeyError("https://api.github.com/repos/o/r/issues/705/comments?per_page=100")),
                         "::error title=Plan::KeyError: 'https://api.github.com/repos/o/r/issues/705/comments?per_page=100'")
        line = scrub.error_annotation("Act", RuntimeError("token ghp_" + "a" * 36 + " refused\nsecond line 100%"))
        self.assertNotIn("ghp_", line)
        self.assertNotIn("second line", line)
        self.assertTrue(line.startswith("::error title=Act::RuntimeError: token "))
        self.assertEqual(scrub.error_annotation("Plan", ValueError()), "::error title=Plan::ValueError")
        self.assertLessEqual(len(scrub.error_annotation("Plan", ValueError("x" * 500))), len("::error title=Plan::") + 200)

if __name__ == "__main__":
    unittest.main()
