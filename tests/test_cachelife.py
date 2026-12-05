"""No live session waits past the prompt cache's lifetime (agentlib/
cachelife.py; docs/how-it-works.md, "Runs end at push"): the tools of ours
that wait end within the safe wait, retries and all; the CLIs' own limit
for one tool call is just past it and under the lifetime; and how long tool
calls held the writer's session is measured from the CLI's messages."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import ghosts_mcp  # noqa: E402
from agentlib import cachelife, claude_cli, codex_cli  # noqa: E402

GRANT = {"grant": "S" * 43, "url": "http://127.0.0.1:9", "expires_at": 1, "anchor": "github:1#7", "consult": True, "google": True, "gcp": True}
ASK = {"key": "soundtrack", "category": "direction", "question": "Which soundtrack?"}


class Clock:
    """Time that moves only when a call or a wait spends it."""

    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class Broker:
    """A broker that holds every call to its full timeout, then answers
    `status` (0: no answer at all)."""

    def __init__(self, clock, status=0, body=None):
        self.clock, self.status, self.body = clock, status, body or {}
        self.timeouts = []

    def __call__(self, grant, method, path, body, timeout=ghosts_mcp.TIMEOUT_SECONDS, most=ghosts_mcp.MAX_ANSWER_BYTES):
        self.timeouts.append(timeout)
        self.clock.t += timeout
        return self.status, dict(self.body)


class Numbers(unittest.TestCase):
    def test_the_safe_wait_and_the_tool_limit_sit_under_the_lifetime(self):
        self.assertLess(cachelife.SAFE_WAIT_SECONDS, cachelife.TOOL_TIMEOUT_SECONDS)
        self.assertLess(cachelife.TOOL_TIMEOUT_SECONDS, cachelife.LIFETIME_SECONDS)
        self.assertGreaterEqual(cachelife.LIFETIME_SECONDS - cachelife.SAFE_WAIT_SECONDS, 60, "a minute for the model's own turn")
        self.assertEqual(ghosts_mcp.SAFE_WAIT_SECONDS, cachelife.SAFE_WAIT_SECONDS, "the tool server keeps the same number")
        self.assertEqual(ghosts_mcp.ASK_WAIT_SECONDS, cachelife.SAFE_WAIT_SECONDS)

    def test_the_clis_limit_for_one_tool_call(self):
        self.assertEqual(codex_cli.MCP_TOOL_SECONDS, cachelife.TOOL_TIMEOUT_SECONDS)
        with tempfile.TemporaryDirectory() as home:
            codex_cli.write_config(home, "https://gateway.example", "gpt", workdir="", mcp_servers={"ghosts": {"command": "python3", "args": ["x.py"]}})
            with open(os.path.join(home, "config.toml"), encoding="utf-8") as handle:
                self.assertIn(f"tool_timeout_sec = {cachelife.TOOL_TIMEOUT_SECONDS}", handle.read())
        seen = {}

        def execute(args, stdin, cwd, env, timeout, **kwargs):
            seen.update(env)
            return 0, b""

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(claude_cli, "_execute", execute):
            claude_cli.run_print("/cli/claude", "p", token="t", workdir=tmp, home=tmp, max_turns=1, mcp_config=os.path.join(tmp, "mcp.json"))
        self.assertEqual(seen["MCP_TOOL_TIMEOUT"], str(cachelife.TOOL_TIMEOUT_SECONDS * 1000))


class ToolsEndInTime(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()

    def test_ask_with_a_store_that_holds_every_poll_ends_within_the_safe_wait(self):
        broker = Broker(self.clock, 200, {"resolutions": [], "next": 0})
        with mock.patch.object(ghosts_mcp, "call_broker", broker):
            said = ghosts_mcp.wait_for_answer(GRANT, ASK, {"request_id": "req_x", "short_id": "Q-41", "lead": "heard"},
                                              sleep=self.clock.sleep, clock=self.clock.now)
        self.assertIsNone(said["answer"])
        self.assertLessEqual(self.clock.t, cachelife.SAFE_WAIT_SECONDS)
        self.assertGreaterEqual(self.clock.t, cachelife.SAFE_WAIT_SECONDS - ghosts_mcp.INBOX_WAIT, "it still waits nearly all of it")
        self.assertIn("within 4 minutes", said["note"])

    def test_the_questions_own_call_counts_toward_its_wait(self):
        # The ask itself took 100 seconds (a broker slow to take it): the wait
        # for its answer has what is left.
        self.clock.t = 100.0
        broker = Broker(self.clock, 200, {"resolutions": [], "next": 0})
        with mock.patch.object(ghosts_mcp, "call_broker", broker):
            ghosts_mcp.wait_for_answer(GRANT, ASK, {"request_id": "req_x", "short_id": "Q-41", "lead": "heard"}, sleep=self.clock.sleep,
                                       clock=self.clock.now, since=0.0)
        self.assertLessEqual(self.clock.t, cachelife.SAFE_WAIT_SECONDS)

    def test_ask_whose_polls_get_no_answer_never_retries_past_the_safe_wait(self):
        # Every poll gets no answer at all, after its whole timeout: the
        # retries of the last one are cut to what is left.
        self.clock.t = 100.0
        broker = Broker(self.clock, 0)
        with mock.patch.object(ghosts_mcp, "call_broker", broker):
            status, _ = ghosts_mcp.with_retries(GRANT, "GET", "/v1/session/inbox?after=0&wait=25", None, self.clock.sleep, timeout=45,
                                                deadline=130.0, clock=self.clock.now)
        self.assertEqual(status, 0)
        self.assertEqual(broker.timeouts, [30.0], "its timeout cut to what was left, and no retry after it")
        self.assertEqual(self.clock.t, 130.0)

    def test_without_a_deadline_retries_are_as_before(self):
        broker = Broker(self.clock, 0)
        with mock.patch.object(ghosts_mcp, "call_broker", broker):
            ghosts_mcp.with_retries(GRANT, "POST", "/v1/session/report", {}, self.clock.sleep)
        self.assertEqual(broker.timeouts, [ghosts_mcp.TIMEOUT_SECONDS] * (len(ghosts_mcp.RETRY_WAITS) + 1))

    def test_a_consult_that_gets_no_answer_ends_within_the_safe_wait(self):
        broker = Broker(self.clock, 0)
        with mock.patch.object(ghosts_mcp, "call_broker", broker):
            failed, text = ghosts_mcp.consult_call(GRANT, {"key": "k1", "who": "other_family", "question": "Is this right?"},
                                                   sleep=self.clock.sleep, clock=self.clock.now)
        self.assertTrue(failed)
        self.assertIn("could not be reached", text)
        self.assertLessEqual(self.clock.t, cachelife.SAFE_WAIT_SECONDS)
        self.assertEqual(broker.timeouts[0], ghosts_mcp.TIMEOUT_SECONDS + 150, "one try keeps its own limit")
        self.assertGreater(len(broker.timeouts), 1, "a retry starts while there is time for it")

    def test_google_and_cloud_calls_end_within_the_safe_wait(self):
        for name, arguments in (("google_read", {"op": "calendar", "args": {}}), ("gcp", {"verb": "billing_costs", "args": {"days": 7}})):
            with self.subTest(name=name):
                self.clock.t = 0.0
                broker = Broker(self.clock, 0)
                with mock.patch.object(ghosts_mcp, "call_broker", broker):
                    if name == "gcp":
                        ghosts_mcp.gcp_call(GRANT, arguments, sleep=self.clock.sleep, clock=self.clock.now)
                    else:
                        ghosts_mcp.google_call(GRANT, name, arguments, sleep=self.clock.sleep, clock=self.clock.now)
                self.assertTrue(broker.timeouts, "it called the broker")
                self.assertLessEqual(self.clock.t, cachelife.SAFE_WAIT_SECONDS)


class Waits(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.waits = cachelife.Waits(clock=self.clock.now)

    def claude(self, tool_id, seconds):
        self.waits.see({"type": "assistant", "message": {"content": [{"type": "text", "text": "Running the tests."},
                                                                   {"type": "tool_use", "id": tool_id, "name": "Bash", "input": {}}]}})
        self.clock.t += seconds
        self.waits.see({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id, "content": "ok"}]}})

    def test_claude_code_tool_calls_are_timed_from_use_to_result(self):
        self.claude("toolu_1", 12)
        self.claude("toolu_2", 420)
        self.claude("toolu_3", 30)
        self.assertEqual(self.waits.report(), {"longest": 420, "over": 1})

    def test_codex_items_are_timed_from_start_to_completion(self):
        self.waits.see({"type": "item.started", "item": {"id": "item_1", "type": "command_execution", "command": "make test"}})
        self.clock.t += 310
        self.waits.see({"type": "item.completed", "item": {"id": "item_1", "type": "command_execution", "exit_code": 0}})
        self.waits.see({"type": "item.completed", "item": {"id": "item_2", "type": "agent_message", "text": "Done."}})
        self.assertEqual(self.waits.report(), {"longest": 310, "over": 1})

    def test_opencode_tool_parts_carry_their_own_times(self):
        self.waits.see({"type": "tool_use", "part": {"tool": "bash", "state": {"status": "completed", "time": {"start": 1_000, "end": 61_500}}}})
        self.waits.see({"type": "tool_use", "part": {"tool": "bash", "state": {"status": "running", "time": {"start": 1_000}}}})
        self.assertEqual(self.waits.report(), {"longest": 60, "over": 0})

    def test_a_call_still_open_when_the_run_ended_counts_until_then(self):
        self.waits.see({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "toolu_9"}]}})
        self.clock.t += 900
        self.assertEqual(self.waits.report(), {"longest": 900, "over": 1})

    def test_messages_of_another_shape_change_nothing(self):
        for message in (None, "text", {"type": "assistant"}, {"type": "assistant", "message": {"content": "x"}}, {"type": "user", "message": None},
                        {"type": "item.completed", "item": "x"}, {"type": "tool_use", "part": {"state": {"time": {"start": True, "end": 5}}}},
                        {"type": "tool_use", "part": {"state": {"time": {"start": 10, "end": 5}}}}):
            self.waits.see(message)
        self.waits.see({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "never-started"}]}})
        self.assertEqual(self.waits.report(), {"longest": 0, "over": 0})


class Record(unittest.TestCase):
    def test_the_trusted_job_takes_numbers_in_range_only(self):
        self.assertEqual(cachelife.checked({"longest": 420, "over": 1}), {"longest": 420, "over": 1})
        for bad in (None, [], {"longest": 1}, {"longest": "420", "over": 1}, {"longest": 1, "over": True}, {"longest": -1, "over": 0},
                    {"longest": 10 ** 9, "over": 0}, {"longest": 1, "over": 0, "note": "x"}):
            self.assertIsNone(cachelife.checked(bad), bad)

    def test_the_run_record_speaks_only_of_waits_past_the_lifetime(self):
        self.assertEqual(cachelife.words({"longest": 200, "over": 0}), "")
        self.assertEqual(cachelife.words({"longest": "x"}), "")
        said = cachelife.words({"longest": 450, "over": 2})
        self.assertIn("2 tool call(s) held the writer's session past the 5-minute prompt-cache lifetime", said)
        self.assertIn("the longest 7.5 min", said)


if __name__ == "__main__":
    unittest.main()
