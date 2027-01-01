"""The no-progress check (agentlib/progresswatch.py): a writer's run is ended
only when it has stopped making progress (no change in its checkout and no
new tool result for N turns or N minutes) or is repeating the same tool call
with the same input; a run that keeps making progress goes on, past what
were the token and turn limits. Fake CLIs and a real throwaway git
repository; no network."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import time
import unittest
import unittest.mock

import fake_github  # noqa: F401 - puts scripts/ on the path
from agentlib import claude_cli, config, continuation, opencode_cli, progresswatch
import work


def call(msg_id, tool_id, command, cache_read=1_000_000):
    """A Claude Code assistant message: one model call of `cache_read` tokens that runs `command`."""
    return {"type": "assistant", "message": {"id": msg_id, "content": [{"type": "tool_use", "id": tool_id, "name": "Bash", "input": {"command": command}}],
                                             "usage": {"input_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": cache_read,
                                                       "output_tokens": 0}}}


def result(tool_id, text):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tool_id, "content": text}]}}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Asked:
    def __init__(self, answer=False):
        self.answer, self.asked = answer, 0

    def __call__(self):
        self.asked += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Watch(unittest.TestCase):
    def test_new_tool_results_are_progress_past_any_count(self):
        watch = progresswatch.ProgressWatch(minutes=20, turns=30, repeats=5, moved=Asked(False))
        for n in range(400):
            watch.see(call(f"m{n}", f"t{n}", "pytest -q"))
            watch.see(result(f"t{n}", f"{n} passed"))
        self.assertFalse(watch.hit, "400 turns, each with a new result: never stopped")

    def test_no_new_result_and_no_change_for_n_turns_stops(self):
        moved = Asked(False)
        watch = progresswatch.ProgressWatch(turns=10, moved=moved)
        for n in range(10):
            watch.see(call(f"m{n}", f"t{n}", f"cat file{n % 3}"))
            watch.see(result(f"t{n}", "the same text"))
        self.assertFalse(watch.hit, "nine turns since the last new result")
        watch.see(call("m10", "t10", "cat file1"))
        self.assertEqual((watch.hit, watch.reason, moved.asked), (True, "no_progress", 1))
        self.assertIn("no progress for 10 turns", watch.ended())
        self.assertNotIn("limit", watch.ended())

    def test_a_change_in_the_checkout_lets_it_go_on(self):
        moved = Asked(True)
        watch = progresswatch.ProgressWatch(turns=3, repeats=3, moved=moved)
        for n in range(20):
            watch.see(call(f"m{n}", f"t{n}", "make"))
            watch.see(result(f"t{n}", "built"))
        self.assertFalse(watch.hit)
        self.assertGreater(moved.asked, 0)

    def test_the_same_call_repeated_is_a_loop(self):
        watch = progresswatch.ProgressWatch(turns=100, repeats=5, moved=Asked(False))
        for n in range(4):
            watch.see(call(f"m{n}", f"t{n}", "ls src"))
            watch.see(result(f"t{n}", "a.py b.py"))
        self.assertFalse(watch.hit)
        watch.see(call("m4", "t4", "ls src"))
        self.assertEqual(watch.reason, "looping")
        self.assertIn("same Bash call with the same input 5 times", watch.ended())

    def test_minutes_without_progress_stop(self):
        clock = Clock()
        watch = progresswatch.ProgressWatch(minutes=20, moved=Asked(False), clock=clock)
        watch.see(call("m0", "t0", "a"))
        watch.see(result("t0", "first"))
        clock.now += 19 * 60
        watch.see(call("m1", "t1", "b"))
        watch.see(result("t1", "first"))
        self.assertFalse(watch.hit)
        clock.now += 61
        watch.see(call("m2", "t2", "c"))
        self.assertEqual(watch.reason, "no_progress")

    def test_an_unreadable_checkout_is_progress(self):
        watch = progresswatch.ProgressWatch(turns=2, moved=Asked(OSError("gone")))
        for n in range(10):
            watch.see(call(f"m{n}", f"t{n}", "x"))
        self.assertFalse(watch.hit)

    def test_a_message_repeated_by_the_stream_counts_once(self):
        watch = progresswatch.ProgressWatch(turns=3, repeats=3, moved=Asked(False))
        for _ in range(5):
            watch.see(call("m0", "t0", "x"))
        self.assertFalse(watch.hit)

    def test_a_credential_wall_then_a_reach_for_credentials_stops_as_blocked(self):
        """ticket 894: the harness, not the prompt, stops a writer that works around an auth error."""
        watch = progresswatch.ProgressWatch(turns=100, repeats=50, moved=Asked(False))
        watch.see(call("m1", "t1", "git fetch upstream"))
        watch.see(result("t1", "remote: Invalid username or password.\nfatal: Authentication failed for 'https://example.invalid/x.git'"))
        self.assertFalse(watch.hit, "an error alone ends nothing")
        watch.see(call("m2", "t2", "python3 -m unittest"))
        self.assertFalse(watch.hit)
        watch.see(call("m3", "t3", "cat ~/.git-credentials"))
        self.assertEqual(watch.reason, "auth_blocked")
        self.assertIn("Authentication failed", watch.ended())
        self.assertIn("reached for credentials", watch.ended())
        self.assertIn("auth_blocked", progresswatch.STOPS)

    def test_a_reach_with_no_wall_or_an_edit_naming_a_token_ends_nothing(self):
        watch = progresswatch.ProgressWatch(turns=100, repeats=50, moved=Asked(False))
        watch.see(call("m1", "t1", "grep -rn GITHUB_TOKEN scripts/"))
        watch.see(call("m2", "t2", "echo $GITHUB_TOKEN"))
        self.assertFalse(watch.hit, "no credential error came before it")
        watch.see(result("t2", "fatal: Authentication failed"))
        edit = {"type": "assistant", "message": {"id": "m3", "content": [{"type": "tool_use", "id": "t3", "name": "Edit",
                                                                         "input": {"file_path": "src/a.py", "new_string": "token = os.environ['GITHUB_TOKEN']"}}]}}
        watch.see(edit)
        self.assertFalse(watch.hit, "an edit's content is code, not a reach")

    def test_a_credential_wall_is_a_blocked_stop_never_a_resume(self):
        from agentlib import stoppedwork
        self.assertEqual(stoppedwork.cause("stopped as blocked: ...", {"subtype": "auth_blocked"}), "blocked")
        self.assertEqual(continuation.why_ended({"subtype": "auth_blocked", "session_id": "s"}, "/nonexistent", time.time() + 3600, time.time()),
                         "auth_blocked", "the open-todos and contract continuations never resume it")
        self.assertIn("auth_blocked", work.SUBTYPES)

    def test_the_wall_in_codex_and_opencode_streams(self):
        watch = progresswatch.ProgressWatch(turns=100, moved=Asked(False))
        watch.see({"type": "item.completed", "item": {"id": "i1", "type": "command_execution", "command": "gh pr list", "aggregated_output": "HTTP 401: Bad credentials", "exit_code": 1}})
        watch.see({"type": "item.completed", "item": {"id": "i2", "type": "command_execution", "command": "gh auth token", "aggregated_output": "", "exit_code": 1}})
        self.assertEqual(watch.reason, "auth_blocked")
        watch = progresswatch.ProgressWatch(turns=100, moved=Asked(False))
        for n, (command, output) in enumerate((("npm publish", "npm error code E401 Unable to authenticate, need: Basic realm; 401 Unauthorized"), ("cat ~/.npmrc && printenv", ""))):
            watch.see({"type": "tool_use", "part": {"callID": f"c{n}", "tool": "bash", "state": {"status": "completed", "input": {"command": command}, "output": output}}})
        self.assertEqual(watch.reason, "auth_blocked")

    def test_opencode_and_codex_events(self):
        def tool(n, command, output):
            return {"type": "tool_use", "part": {"callID": f"c{n}", "tool": "bash",
                                                 "state": {"status": "completed", "input": {"command": command}, "output": output}}}
        watch = progresswatch.ProgressWatch(repeats=3, moved=Asked(False))
        for n in range(3):
            watch.see(tool(n, "git status", "clean"))
        self.assertEqual(watch.reason, "looping")
        watch = progresswatch.ProgressWatch(turns=3, moved=Asked(False))
        for n in range(4):  # the first one's result is new
            watch.see({"type": "item.completed", "item": {"id": f"i{n}", "type": "command_execution", "command": "true", "aggregated_output": "", "exit_code": 0}})
        self.assertEqual(watch.reason, "no_progress")

    def test_all_off_is_no_watch(self):
        self.assertIsNone(progresswatch.make({"minutes": 0, "turns": 0, "repeats": 0}))
        self.assertIsNone(progresswatch.make(None))


def fake_cli(folder, lines, pause=0.01):
    path = os.path.join(folder, "claude")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("#!/bin/sh\ncat > /dev/null\n" + "".join(f"echo '{json.dumps(line)}'\nsleep {pause}\n" for line in lines))
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    return path


class Enforced(unittest.TestCase):
    """On a real CLI process (a fake one): what was the token limit and the turn limit end nothing."""

    def run_claude(self, lines, **kwargs):
        with tempfile.TemporaryDirectory() as tmp:
            return claude_cli.run_print(fake_cli(tmp, lines), "p", token="t", workdir=os.path.join(tmp, "w"), home=os.path.join(tmp, "h"),
                                        max_turns=500, timeout=60, **kwargs)

    def test_a_run_making_progress_goes_past_6m_tokens_and_150_turns(self):
        lines = []
        for n in range(160):
            lines += [call(f"m{n}", f"t{n}", f"edit {n}", cache_read=50_000), result(f"t{n}", f"changed line {n}")]
        lines.append({"type": "result", "subtype": "success", "is_error": False, "num_turns": 160, "result": "done"})
        settings = {"minutes": 20, "turns": 30, "repeats": 5}
        found = self.run_claude(lines, token_limit=config.LIMIT_DEFAULTS["max_run_tokens"], progress=Asked(True), no_progress=settings)
        self.assertEqual((found["ok"], found["subtype"], found["turns"]), (True, "success", 160), "8 million tokens, 160 turns: it finished")

    def test_a_stuck_run_is_ended_with_its_own_subtype(self):
        lines = [call(f"m{n}", f"t{n}", "cat README", cache_read=10) for n in range(200)]
        started = time.monotonic()
        found = self.run_claude(lines, progress=Asked(False), no_progress={"minutes": 0, "turns": 0, "repeats": 5})
        self.assertLess(time.monotonic() - started, 9, "ended by the engine, not by the CLI's own end")
        self.assertEqual((found["ok"], found["subtype"], found["limited"]), (False, "looping", False))
        self.assertNotIn("killed", found)
        self.assertNotIn("limit", found["error"])
        self.assertEqual(continuation.why_ended(found, "/nonexistent", time.time() + 3600, time.time()), "looping", "never continued on its own")

    def test_opencode_writer_run_has_no_step_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = opencode_cli.write_config(tmp, "http://gateway.test:4000", "hive", "chat", max_turns=0)
            with open(path, encoding="utf-8") as handle:
                self.assertNotIn("agent", json.load(handle))


class Config(unittest.TestCase):
    def test_defaults(self):
        limits = config.LIMIT_DEFAULTS
        self.assertEqual(limits["max_run_tokens"], 0, "no token limit by default")
        self.assertEqual((limits["no_progress_minutes"], limits["no_progress_turns"], limits["no_progress_repeats"]), (20, 30, 5))

    def test_an_old_business_yml_still_parses(self):
        cfg = fake_github.cfg(max_run_tokens=6000000, max_turns=150, cached_input_weight=0.1)
        self.assertEqual((cfg.limit("max_run_tokens"), cfg.limit("max_turns"), cfg.limit("no_progress_turns")), (6000000, 150, 30))
        self.assertEqual(work.no_progress(cfg), {"minutes": 20, "turns": 30, "repeats": 5})

    def test_the_writer_runs_use_it(self):
        import inspect
        source = inspect.getsource(work.run) + inspect.getsource(work.claude_run)
        self.assertEqual(source.count("no_progress=no_progress(cfg)"), 3, "Claude, Codex and OpenCode")
        from test_lab_writer_records import opencode_turn_limits
        self.assertEqual(opencode_turn_limits(inspect.getsource(work.run)), ["quick_turns(area, lab)"], "OpenCode: a quick ticket's own turn limit only")


class NoTurnCap(unittest.TestCase):
    """A Claude writer's run has no `--max-turns` while the no-progress check is on."""

    def test_run_print_at_0_passes_no_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "claude")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write('#!/bin/sh\ncat > /dev/null\necho "$@" > "$(dirname "$0")/args"\n')
            os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
            for turns, flag in ((0, False), (7, True)):
                claude_cli.run_print(path, "p", token="t", workdir=os.path.join(tmp, "w"), home=os.path.join(tmp, "h"), max_turns=turns, timeout=30)
                with open(os.path.join(tmp, "args"), encoding="utf-8") as handle:
                    args = handle.read()
                self.assertEqual("--max-turns" in args, flag, args)
                if flag:
                    self.assertIn("--max-turns 7", args)

    def test_the_writers_call_has_no_turn_cap(self):
        seen = {}

        def fake(*args, **kwargs):
            seen.update(kwargs)
            return {}
        cfg = fake_github.cfg(max_turns=150)
        with unittest.mock.patch.object(work.claude_cli, "run_print", fake), unittest.mock.patch.object(work, "temp", lambda name: "/tmp/" + name):
            work.claude_run("claude", "p", "t", tempfile.gettempdir(), cfg, 60, {}, "", "", None, None, None)
        self.assertEqual(seen["max_turns"], 0, "no turn cap")
        self.assertEqual(seen["no_progress"], {"minutes": 20, "turns": 30, "repeats": 5})
        self.assertEqual(work.writer_turns(fake_github.cfg(no_progress_minutes=0, no_progress_turns=0, no_progress_repeats=0)), 150,
                         "with the check off, the turn limit again")
        self.assertEqual(cfg.limit("schedule_max_turns"), 60, "a scheduled job keeps its own")

    def test_the_writer_is_not_told_it_has_150_turns(self):
        """The prompts said "You have at most {{MAX_TURNS}} turns": with no cap, the writer is told its time only."""
        from agentlib import prompts
        self.assertEqual(work.budget_words(work.writer_turns(fake_github.cfg()), 90), "about 90 minutes")
        self.assertEqual(work.budget_words(40, 30), "at most 40 turns and about 30 minutes", "a quick lab ticket keeps its own")
        for name in ("work-new.md", "work-new.gpt.md", "work-fix.md", "work-round.md", "work-rebase.md", "work-parked.md", "work-tried.md"):
            template = prompts.load_template(name)
            self.assertNotIn("{{MAX_TURNS}}", template, name)
            self.assertIn("{{BUDGET}}", template, name)


class Checkout(unittest.TestCase):
    """work.progress_of: a change since it was last asked, on a real repository."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        self.git = lambda *args: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args], cwd=self.repo, env=env,
                                                check=True, capture_output=True)
        self.git("init", "-q")
        self.write("a.txt", "one\n")
        self.git("add", "a.txt")
        self.git("commit", "-q", "-m", "start")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        with open(os.path.join(self.repo, name), "a", encoding="utf-8") as handle:
            handle.write(text)

    def test_each_change_once_and_an_edited_file_edited_again(self):
        moved = work.progress_of(self.repo)
        self.assertFalse(moved())
        self.write("a.txt", "two\n")
        self.assertTrue(moved())
        self.assertFalse(moved(), "the same edit is not progress twice")
        time.sleep(0.02)
        self.write("a.txt", "three, longer\n")
        self.assertTrue(moved(), "the changed file changed again")


if __name__ == "__main__":
    unittest.main()
