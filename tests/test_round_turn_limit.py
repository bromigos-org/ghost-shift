"""A Claude Code round that runs out of turns says so, and is never recorded as finished.

The OpenCode side is held by test_work_turn_limit.py. This is the Claude Code
side: the work runner's run step, with the real `claude_cli.run_print`
building the command and parsing what the CLI prints. Only the process is
stood in for (`claude_cli._execute`), by `pinned_cli` below.

What the stand-in prints, and when, is the pinned CLI's own behaviour
(`pins.CLAUDE_CLI_VERSION`, 2.1.332), read on 2026-12-25 from:

- Anthropic's published SDK types, npm `@anthropic-ai/claude-agent-sdk`
  0.3.358, `sdk.d.ts`, `SDKResultError`: a result with `type: 'result'`,
  `subtype` one of 'error_during_execution' | 'error_max_turns' | ...,
  `duration_ms`, `duration_api_ms`, `is_error`, `num_turns`, `stop_reason`,
  `total_cost_usd`, `usage`, `modelUsage`, `permission_denials`, `errors`,
  `uuid`, `session_id`, and optionally `terminal_reason` ('max_turns' among
  `TerminalReason`). Its `Options.maxTurns`: "Maximum number of
  conversation turns before the query stops".
- The pinned CLI itself, npm `@anthropic-ai/claude-code-linux-x64` 2.1.332
  (the package `claude_cli.ensure_cli` downloads), whose result for a run
  that hit its limit is built as
  `{is_error: true, num_turns: <turnCount>, subtype: "error_max_turns",
  errors: ["Reached maximum number of turns (<maxTurns>)"]}`.
  A run started without `--max-turns` has no turn limit, so it never ends
  this way.

So the stand-in refuses what the real CLI would not do: it prints nothing
(and fails) for a command that is not `<binary> -p --output-format
stream-json --verbose ...` with the prompt on stdin, and it ends with
`error_max_turns` only when the command carries `--max-turns N`.
"""

import io
import json
import os
import unittest
from unittest import mock

import test_act_and_work as fixtures

work = fixtures.work
fx = fixtures.fx

# The writer's turn limit with the no-progress check off: the run step passes
# it as `--max-turns` (work.writer_turns).
LIMIT = 12


def result_line(subtype: str, turns: int, **more) -> str:
    """A result message with every field `SDKResultError` / `SDKResultSuccess` require."""
    return json.dumps({"type": "result", "subtype": subtype, "duration_ms": 61000, "duration_api_ms": 58000,
                       "num_turns": turns, "stop_reason": None, "total_cost_usd": 0.5,
                       "usage": {"input_tokens": 10, "output_tokens": 20, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
                       "modelUsage": {}, "permission_denials": [], "uuid": "00000000-0000-4000-8000-000000000001",
                       "session_id": "s-1", **more})


def pinned_cli(work_turns: int, seen: list):
    """`claude_cli._execute` as the pinned CLI behaves for a writer that would
    take `work_turns` turns to end by itself."""
    def execute(args, stdin, cwd, env, timeout, on_message=None, on_start=None):
        seen.append(args)
        if args[1:5] != ["-p", "--output-format", "stream-json", "--verbose"] or not stdin:
            return 1, b"error: not the command the pinned CLI is run with\n"
        limit = int(args[args.index("--max-turns") + 1]) if "--max-turns" in args else 0
        if limit > 0 and work_turns > limit:
            last = result_line("error_max_turns", limit, is_error=True, errors=[f"Reached maximum number of turns ({limit})"],
                               terminal_reason="max_turns")
            code = 1
        else:
            last = result_line("success", work_turns, is_error=False, result="done", terminal_reason="completed")
            code = 0
        lines = [json.dumps({"type": "system", "subtype": "init", "session_id": "s-1"}), last]
        for line in lines:
            if on_message is not None:
                on_message(json.loads(line))
        return code, ("\n".join(lines) + "\n").encode()
    return execute


class RoundTurnLimit(fixtures.WorkBase):
    # As test_act_and_work.WorkRun sets the run step up, without its own tests.
    def setUp(self):
        super().setUp()
        self.remote()
        self.clone(checkout=False)
        with open(os.path.join(self.tmp.name, "agent-area", "prompt.md"), "w") as handle:
            handle.write("the prompt")
        self.enterContext(mock.patch.object(work.claude_cli, "ensure_cli", lambda version, sha, dest: "/cli/claude"))
        cfg = fx.cfg(max_turns=LIMIT, no_progress_minutes=0, no_progress_turns=0, no_progress_repeats=0)
        self.enterContext(mock.patch.object(work.config, "load", lambda path=None: cfg))

    def run_round(self, work_turns: int):
        seen = []
        output = io.StringIO()
        self.env(CLAUDE_CODE_OAUTH_TOKEN="claude-token")
        with mock.patch.object(work.claude_cli, "_execute", pinned_cli(work_turns, seen)), \
                mock.patch("sys.stdout", output), \
                mock.patch.object(fixtures.runtime, "summary") as summary:
            code = work.run()
        with open(os.path.join(self.tmp.name, "agent-run.json")) as handle:
            report = json.load(handle)
        self.assertEqual(len(seen), 1, "one run of the CLI")
        self.assertEqual(seen[0][seen[0].index("--max-turns") + 1], str(LIMIT), "the writer runs with its turn limit")
        return code, report, output.getvalue(), "\n".join(call.args[0] for call in summary.call_args_list)

    def test_a_round_at_its_turn_limit_says_it_ran_out_of_turns(self):
        code, report, log, summary = self.run_round(LIMIT + 30)
        self.assertEqual(code, 0, "the step still ends cleanly: what happened is in the report")
        for said in (log, summary):
            self.assertIn(f"Round ran out of turns (turns {LIMIT}", said)
            self.assertNotIn(": finished", said)
        self.assertEqual((report["subtype"], report["turns"], report["harness"]), ("error_max_turns", str(LIMIT), "claude"))
        self.assertEqual(report["outcome"], "failure", "a round cut off at its turn limit is never recorded as a success")

    def test_a_round_that_ends_by_itself_is_finished(self):
        # The same path, the same stand-in: the writer ends below its limit.
        code, report, log, summary = self.run_round(LIMIT - 4)
        self.assertEqual(code, 0)
        for said in (log, summary):
            self.assertIn(f": finished (turns {LIMIT - 4}", said)
            self.assertNotIn("ran out of turns", said)
        self.assertEqual((report["subtype"], report["outcome"]), ("success", "success"))

    def test_the_stand_in_refuses_what_the_cli_would_not_do(self):
        seen = []
        execute = pinned_cli(LIMIT + 30, seen)
        self.assertEqual(execute(["/cli/claude", "--print"], b"p", "/", {}, 60), (1, b"error: not the command the pinned CLI is run with\n"))
        _, out = execute(["/cli/claude", "-p", "--output-format", "stream-json", "--verbose"], b"p", "/", {}, 60)
        self.assertEqual(json.loads(out.splitlines()[-1])["subtype"], "success", "no --max-turns, no turn limit")


if __name__ == "__main__":
    unittest.main()
