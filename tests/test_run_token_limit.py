"""The run's token limit: the engine counts the tokens each
model call processed from the CLI's own usage reports (Claude Code's stream,
Codex's session file and turn ends, OpenCode's step ends) and ends the run
past the limit; the model is never told. Fake CLIs; no network."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import time
import unittest
import unittest.mock

from agentlib import claude_cli, codex_cli, config, opencode_cli
import fake_github as fx


def call(msg_id, cache_read, output=100):
    return {"type": "assistant", "message": {"id": msg_id, "usage": {"input_tokens": 10, "cache_creation_input_tokens": 0,
                                                                     "cache_read_input_tokens": cache_read, "output_tokens": output}}}


class Meter(unittest.TestCase):
    def test_each_call_counted_once_and_the_limit_crossed(self):
        meter = claude_cli.TokenMeter(1_000_000)
        meter.see(call("m1", 400_000))
        meter.see(call("m1", 400_000, output=300))  # the same call, a later block of its message
        self.assertEqual((meter.calls, meter.total, meter.hit), (1, 400_310, False))
        meter.see({"type": "user", "message": {"usage": {"input_tokens": 10 ** 8}}})
        meter.see(call("m2", 700_000))
        self.assertTrue(meter.hit)
        self.assertEqual(meter.tokens()["cache_read_input_tokens"], 1_100_000)

    def test_hostile_numbers_are_dropped(self):
        meter = claude_cli.TokenMeter(10)
        meter.see({"type": "assistant", "message": {"id": "x", "usage": {"input_tokens": True, "output_tokens": -5, "cache_read_input_tokens": "9" * 20}}})
        self.assertEqual((meter.total, meter.hit), (0, False))


class Enforced(unittest.TestCase):
    def fake_cli(self, folder):
        """A CLI that reports a model call of 3 million tokens a second and never ends by itself."""
        path = os.path.join(folder, "claude")
        lines = [json.dumps(call(f"m{n}", 3_000_000)) for n in range(1, 30)]
        script = "#!/bin/sh\ncat > /dev/null\n" + "".join(f"echo '{line}'\nsleep 1\n" for line in lines)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(script)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        return path

    def test_the_run_ends_at_its_limit_with_its_own_subtype(self):
        with tempfile.TemporaryDirectory() as tmp:
            started = time.monotonic()
            result = claude_cli.run_print(self.fake_cli(tmp), "p", token="t", workdir=os.path.join(tmp, "w"), home=os.path.join(tmp, "h"),
                                          max_turns=5, timeout=60, token_limit=7_000_000)
            self.assertLess(time.monotonic() - started, 20, "ended by the engine, not the timeout")
        self.assertEqual((result["ok"], result["subtype"], result["limited"]), (False, "token_limit", False))
        self.assertNotIn("killed", result, "never taken for a memory kill")
        self.assertIn("the limit is 7,000,000", result["error"])
        self.assertGreater(result["tokens"]["cache_read_input_tokens"], 7_000_000)

    def test_no_limit_changes_nothing(self):
        seen = {}

        def execute(args, stdin, cwd, env, timeout, **kwargs):
            seen.update(kwargs)
            return 0, b""

        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.object(claude_cli, "_execute", execute):
            claude_cli.run_print("/cli/claude", "p", token="t", workdir=tmp, home=tmp, max_turns=1)
        self.assertEqual(seen, {}, "no meter, no reader thread")


class ClaudeCacheReads(unittest.TestCase):
    """A Claude writer run weighs its cache reads at `limits.cached_input_weight`,
    as a Codex or OpenCode run weighs its cached input (2026-12-09: thirteen
    Claude writer runs stopped at 11 to 24 minutes, 98% of their count cache
    reads, before they had changed a file)."""

    BRODEC_739 = {"input_tokens": 98, "cache_creation_input_tokens": 137_616, "cache_read_input_tokens": 5_998_710, "output_tokens": 608}

    def test_a_real_claude_run_stays_under_the_limit_with_cache_reads_weighed(self):
        weight = config.parse(fx.BUSINESS).limit("cached_input_weight")
        whole = claude_cli.TokenMeter(6_000_000)
        weighed = claude_cli.TokenMeter(6_000_000, weights={"cache_read_input_tokens": weight})
        for meter in (whole, weighed):
            meter.count("brodec-739", dict(self.BRODEC_739))
        self.assertTrue(whole.hit, "counted whole, the run of 2026-12-09 was stopped")
        self.assertEqual((weighed.total, weighed.hit), (738_193, False))
        self.assertIn("counted", weighed.ended())
        # A runaway that only re-reads its context still stops: 60M cache reads.
        weighed.count("runaway", {"cache_read_input_tokens": 60_000_000})
        self.assertTrue(weighed.hit)

    def test_cache_writes_and_output_still_count_whole(self):
        meter = claude_cli.TokenMeter(1_000_000, weights={"cache_read_input_tokens": 0.1})
        meter.count("m1", {"input_tokens": 1_000, "cache_creation_input_tokens": 200_000, "cache_read_input_tokens": 1_000_000, "output_tokens": 5_000})
        self.assertEqual(meter.total, 306_000)
        self.assertEqual(meter.tokens()["cache_read_input_tokens"], 1_000_000, "what it processed is kept whole for the spent line")

    def test_run_print_weighs_cache_reads_and_says_what_it_counted(self):
        """A fake CLI that reports 3M cache reads a call: whole, a 7M limit
        would end it at the third call; weighed at 0.1 it ends at the 24th
        (72M cache reads count 7.2M), still at the limit."""
        lines = [json.dumps(call(f"m{n}", 3_000_000, output=0)).replace('"input_tokens": 10', '"input_tokens": 0') for n in range(1, 40)]
        with tempfile.TemporaryDirectory() as tmp:
            binary = fake(tmp, "claude", "#!/bin/sh\ncat > /dev/null\n" + "".join(f"echo '{line}'\nsleep 0.1\n" for line in lines))
            result = claude_cli.run_print(binary, "p", token="t", workdir=os.path.join(tmp, "w"), home=os.path.join(tmp, "h"),
                                          max_turns=5, timeout=60, token_limit=7_000_000, cached_input_weight=0.1)
        self.assertEqual((result["ok"], result["subtype"]), (False, "token_limit"))
        self.assertIn("tokens counted", result["error"])
        self.assertGreater(result["counted"], 7_000_000)
        self.assertLess(result["counted"], 7_400_000)
        self.assertEqual(result["tokens"]["cache_read_input_tokens"], 72_000_000, "weighed, it ran on past what whole would allow")

    def test_unweighed_by_default(self):
        """A caller that names no weight (a scheduled job's run) counts every token whole, as before."""
        seen = {}
        real = claude_cli.TokenMeter.__init__

        def init(self, *args, **kwargs):
            seen["weights"] = kwargs.get("weights")
            real(self, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.object(claude_cli.TokenMeter, "__init__", init), \
                unittest.mock.patch.object(claude_cli, "_execute", lambda *a, **k: (0, b"")):
            result = claude_cli.run_print("/cli/claude", "p", token="t", workdir=tmp, home=tmp, max_turns=1, token_limit=5)
        self.assertIsNone(seen["weights"])
        self.assertNotIn("counted", result)

    def test_the_writer_run_passes_the_business_weight(self):
        import work
        seen = {}

        def run_print(binary, prompt, **kwargs):
            seen.update(kwargs)
            return {"ok": True}

        cfg = config.parse(fx.BUSINESS.replace("\nlimits:\n", "\nlimits:\n  cached_input_weight: 0.25\n", 1))
        with tempfile.TemporaryDirectory() as tmp, unittest.mock.patch.object(claude_cli, "run_print", run_print), \
                unittest.mock.patch.dict(os.environ, {"RUNNER_TEMP": tmp}):
            work.claude_run("/cli/claude", "p", "t", tmp, cfg, 60, {}, "", "", None, None, None)
        self.assertEqual((seen["token_limit"], seen["cached_input_weight"]), (cfg.limit("max_run_tokens"), 0.25))


def fake(folder, name, body):
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    return path


def token_count(stamp, total_in, cached, out):
    return json.dumps({"timestamp": stamp, "type": "event_msg", "payload": {"type": "token_count", "info": {
        "total_token_usage": {"input_tokens": total_in, "cached_input_tokens": cached, "output_tokens": out, "total_tokens": total_in + out},
        "last_token_usage": {"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1, "total_tokens": 2}}}})


class Codex(unittest.TestCase):
    def test_the_session_file_counts_the_runs_share_once(self):
        with tempfile.TemporaryDirectory() as home:
            folder = os.path.join(home, "sessions", "2026", "12", "06")
            os.makedirs(folder)
            meter = claude_cli.TokenMeter(1_000_000, read=lambda message: None, fields=codex_cli.CODEX_TOKEN_FIELDS)
            session = codex_cli.SessionMeter(meter, home)
            now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 5))
            with open(os.path.join(folder, "rollout-a.jsonl"), "w", encoding="utf-8") as handle:
                # A forked session's history (before the run), then the run's own requests, one said twice.
                handle.write("\n".join([token_count("2026-01-01T00:00:00.000Z", 500_000, 400_000, 9_000), "not json",
                                         token_count(now, 700_000, 550_000, 12_000), token_count(now, 700_000, 550_000, 12_000), ""]))
            session.read()
            self.assertEqual(meter.tokens(), {"input_tokens": 50_000, "cached_input_tokens": 150_000, "output_tokens": 3_000})
            self.assertFalse(meter.hit)
            with open(os.path.join(folder, "rollout-a.jsonl"), "a", encoding="utf-8") as handle:
                handle.write(token_count(now, 1_600_000, 1_200_000, 20_000) + "\n")
            session.read()
            self.assertTrue(meter.hit)
            self.assertEqual(meter.total, 1_100_000 + 11_000)

    def test_each_responses_record_counts_once_and_a_forks_copied_history_never(self):
        """Codex 0.172's own shape (seen in real writer runs, 2026-12-06): a
        `session_meta` first, then a `token_usage_record` per response."""
        def record(stamp, thread, response, total_in, cached, out):
            return json.dumps({"timestamp": stamp, "type": "token_usage_record", "payload": {
                "thread_id": thread, "session_id": thread, "turn_id": "t", "root_turn_id": "t", "response_id": response,
                "usage": {"input_tokens": total_in, "cached_input_tokens": cached, "cache_write_input_tokens": 0, "output_tokens": out,
                          "reasoning_output_tokens": 0, "total_tokens": total_in + out}}})
        with tempfile.TemporaryDirectory() as home:
            folder = os.path.join(home, "sessions", "2026", "12", "06")
            os.makedirs(folder)
            meter = claude_cli.TokenMeter(1_000_000, read=lambda message: None, fields=codex_cli.CODEX_TOKEN_FIELDS)
            session = codex_cli.SessionMeter(meter, home)
            now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() + 5))
            lines = [json.dumps({"timestamp": now, "type": "session_meta", "payload": {"id": "new-thread", "cli_version": "0.172.0"}}),
                     record(now, "old-thread", "r0", 9_000_000, 8_000_000, 1),     # the parent's, copied by the fork
                     token_count(now, 9_000_000, 8_000_000, 1),                     # its total too
                     record(now, "new-thread", "r1", 300_000, 200_000, 500),
                     record(now, "new-thread", "r1", 300_000, 200_000, 500),        # said twice
                     record(now, "new-thread", "r2", 400_000, 350_000, 700), ""]
            with open(os.path.join(folder, "rollout-b.jsonl"), "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines))
            session.read()
            self.assertEqual(meter.tokens(), {"input_tokens": 150_000, "cached_input_tokens": 550_000, "output_tokens": 1_200})
            self.assertFalse(meter.hit)
            with open(os.path.join(folder, "rollout-b.jsonl"), "a", encoding="utf-8") as handle:
                handle.write(record(now, "new-thread", "r3", 400_000, 0, 0) + "\n")
            session.read()
            self.assertTrue(meter.hit)

    def test_a_real_gpt_round_stays_under_the_limit_with_cached_input_weighed(self):
        """brodec#709 round 1, 2026-12-06: 144 responses, 12,483,605 tokens,
        12,099,328 of them cached input. Whole it would trip 6M; weighed at
        the default 0.1 it counts 1,594,210."""
        weight = config.parse(fx.BUSINESS).limit("cached_input_weight")
        self.assertEqual(weight, 0.1)
        whole = claude_cli.TokenMeter(6_000_000, read=lambda message: None, fields=codex_cli.CODEX_TOKEN_FIELDS)
        weighed = claude_cli.TokenMeter(6_000_000, read=lambda message: None, fields=codex_cli.CODEX_TOKEN_FIELDS,
                                        weights={"cached_input_tokens": weight})
        run = codex_cli._split({"input_tokens": 12_460_740, "cached_input_tokens": 12_099_328, "output_tokens": 22_865})
        for meter in (whole, weighed):
            meter.count("brodec-709", run)
        self.assertTrue(whole.hit)
        self.assertEqual((weighed.total, weighed.hit), (1_594_210, False))
        # A runaway that only re-reads its context still stops: 60M cached reads.
        weighed.count("runaway", {"cached_input_tokens": 60_000_000})
        self.assertTrue(weighed.hit)

    def test_a_turns_end_counts_when_the_session_file_says_nothing(self):
        self.assertEqual(codex_cli.turn_usage({"type": "turn.completed", "usage": {"input_tokens": 9000, "cached_input_tokens": 8000, "output_tokens": 400}}),
                         ("turn", {"input_tokens": 1000, "cached_input_tokens": 8000, "output_tokens": 400}))
        self.assertIsNone(codex_cli.turn_usage({"type": "item.completed"}))

    def test_the_run_ends_at_its_limit(self):
        """A Codex that writes a request of 3 million tokens to its session file each second."""
        body = ("#!/usr/bin/env python3\nimport json, os, sys, time\nsys.stdin.read()\n"
                "folder = os.path.join(os.environ['CODEX_HOME'], 'sessions', '2026', '12', '06'); os.makedirs(folder, exist_ok=True)\n"
                "print(json.dumps({'type': 'thread.started', 'thread_id': 't1'}), flush=True)\n"
                "for n in range(1, 30):\n"
                "    stamp = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime())\n"
                "    line = {'timestamp': stamp, 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {'total_token_usage': "
                "{'input_tokens': 3000000 * n, 'cached_input_tokens': 0, 'output_tokens': 0}}}}\n"
                "    open(os.path.join(folder, 'rollout-x.jsonl'), 'a').write(json.dumps(line) + '\\n')\n"
                "    time.sleep(1)\n")
        with tempfile.TemporaryDirectory() as tmp:
            binary = fake(tmp, "codex", body)
            os.makedirs(os.path.join(tmp, "w"))
            started = time.monotonic()
            with unittest.mock.patch.object(codex_cli.SessionMeter, "__init__", partial_every(codex_cli.SessionMeter.__init__)):
                result = codex_cli.run_exec(binary, "p", key="k", gateway_url="http://gw.test:4000", model="m", workdir=os.path.join(tmp, "w"),
                                            home=os.path.join(tmp, "h"), timeout=60, persist_session=True, token_limit=7_000_000)
            self.assertLess(time.monotonic() - started, 20, "ended by the engine, not the timeout")
        self.assertEqual((result["ok"], result["subtype"], result["limited"]), (False, "token_limit", False))
        self.assertIn("the limit is 7,000,000", result["error"])
        self.assertGreater(result.get("counted", 0), 7_000_000, "what it counted, for the spent line")


def partial_every(init):
    def faster(self, meter, codex_home, every=3.0):
        init(self, meter, codex_home, every=0.2)
    return faster


class OpenCode(unittest.TestCase):
    STEPS = ("#!/usr/bin/env python3\nimport json, sys, time\nsys.stdin.read()\n"
             "for n in range(1, 30):\n"
             "    print(json.dumps({'type': 'step_finish', 'sessionID': 's', 'part': {'id': 'p%d' % n, 'type': 'step-finish', 'reason': 'tool-calls', "
             "'tokens': {'input': 1000000, 'output': 1000, 'reasoning': 0, 'cache': {'read': 2000000, 'write': 0}}}}), flush=True)\n"
             "    time.sleep(1)\n")

    def test_step_usage(self):
        event = {"type": "step_finish", "part": {"id": "p3", "tokens": {"input": 9000, "output": 300, "reasoning": 50, "cache": {"read": 100, "write": 10}}}}
        self.assertEqual(opencode_cli.step_usage(event), ("p3", {"input": 9000, "output": 300, "reasoning": 50, "cache_read": 100, "cache_write": 10}))
        self.assertIsNone(opencode_cli.step_usage({"type": "text"}))

    def test_the_run_ends_at_its_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = fake(tmp, "opencode", self.STEPS)
            os.makedirs(os.path.join(tmp, "w"))
            started = time.monotonic()
            result = opencode_cli.run_exec(binary, "p", key="k", gateway_url="http://gw.test:4000", model="m", api="chat", workdir=os.path.join(tmp, "w"),
                                           home=os.path.join(tmp, "h"), timeout=60, context_tokens=200_000, token_limit=7_000_000)
            self.assertLess(time.monotonic() - started, 20, "ended by the engine, not the timeout")
        self.assertEqual((result["ok"], result["subtype"], result["limited"]), (False, "token_limit", False))
        self.assertIn("the limit is 7,000,000", result["error"])
        self.assertGreater(result.get("counted", 0), 7_000_000, "what it counted, for the spent line")


class SpentLine(unittest.TestCase):
    def test_the_weighed_count_rides_on_the_spent_line(self):
        from agentlib import markers
        line = markers.spent_line(0, 99, "app", 7, {"input": 361_412, "cache_read": 12_099_328, "output": 22_865}, {}, counted=1_594_210)
        self.assertTrue(line.endswith("counted=1594210"), line)
        (entry,) = markers.spent_entries([{"user": {"login": "bot"}, "body": line, "created_at": "2026-12-07T00:00:00Z"}], "bot")
        self.assertEqual((entry["counted"], entry["tokens"]["cache_read"], entry["family"]), (1_594_210, 12_099_328, "gpt"))
        self.assertNotIn("counted=", markers.spent_line(1, 99, "app", 7, {"input": 5}, {}), "a run with no limit says none")


class Settings(unittest.TestCase):
    def test_the_cached_input_weight_is_a_fraction(self):
        c = config.parse(fx.BUSINESS.replace("\nlimits:\n", "\nlimits:\n  cached_input_weight: 0.25\n", 1))
        self.assertEqual(c.limit("cached_input_weight"), 0.25)
        for bad in ("1.5", "-0.1", "true"):
            with self.assertRaises(config.ConfigError):
                config.parse(fx.BUSINESS.replace("\nlimits:\n", f"\nlimits:\n  cached_input_weight: {bad}\n", 1))
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS.replace("\nlimits:\n", "\nlimits:\n  max_run_tokens: 0.5\n", 1))

    def test_defaults_and_bounds(self):
        c = config.parse(fx.BUSINESS)
        # A writer's run has no token limit by default (the no-progress check ends it instead); a scheduled job keeps its own.
        self.assertEqual((c.limit("max_run_tokens"), c.limit("schedule_max_tokens")), (0, 2_000_000))
        self.assertEqual(config.parse(fx.BUSINESS.replace("\nlimits:\n", "\nlimits:\n  max_run_tokens: 6000000\n", 1)).limit("max_run_tokens"), 6_000_000,
                         "still set by an older business.yml")
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS.replace("\nlimits:\n", "\nlimits:\n  max_run_tokens: -1\n", 1))


if __name__ == "__main__":
    unittest.main()
