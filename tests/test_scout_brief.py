"""The scout's brief (ticket 1542; agentlib/scout.py, docs/how-it-works.md
"The scout's brief"): one chat call through a stand-in gateway; only paths in
the checkout's index are kept; any failure means no brief; the brief goes into
the writer's prompt as "Where to start"; the run's spent line says its size;
a Claude run's scout key (lab models only) is off the disk before any writer
starts, on every path of the run step."""

import inspect
import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import fake_github as fx  # noqa: E402
import test_act_and_work as W  # noqa: E402
from test_opencode_cli import STANDIN  # noqa: E402
import account_token  # noqa: E402
import work  # noqa: E402
from agentlib import config, markers, scout  # noqa: E402

KEY = "sk-gateway-" + "k" * 30


class Gateway:
    """A stand-in for the model gateway: answers POST /v1/chat/completions
    with `reply` ((status, JSON body)) and keeps what it was sent."""

    def __init__(self, case, reply):
        self.reply, self.seen = reply, []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                outer.seen.append({"path": self.path, "authorization": self.headers.get("Authorization"),
                                   "body": json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))})
                status, payload = outer.reply
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


def answer(content, finish="stop"):
    return 200, {"choices": [{"message": {"content": content}, "finish_reason": finish}]}


def checkout(case) -> str:
    folder = tempfile.mkdtemp()
    case.addCleanup(subprocess.run, ["rm", "-rf", folder])
    for path, text in {"scripts/work.py": "def build_prompt():\n    return 'work-new'\n", "scripts/agentlib/prompts.py": "def render(): pass\n",
                       "tests/test_work.py": "import work\n", "README.md": "hello\n"}.items():
        os.makedirs(os.path.dirname(os.path.join(folder, path)) or folder, exist_ok=True)
        with open(os.path.join(folder, path), "w", encoding="utf-8") as handle:
            handle.write(text)
    subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
    subprocess.run(["git", "add", "-A"], cwd=folder, check=True)
    return folder


GOOD = json.dumps({"files": ["scripts/work.py", "./tests/test_work.py", "scripts/missing.py", "scripts/work.py"],
                   "facts": ["build_prompt builds the new attempt's prompt.", 7], "test": "python3 -m unittest test_work"})


class Brief(unittest.TestCase):
    def test_the_scout_names_files_from_the_index_only(self):
        repo = checkout(self)
        gateway = Gateway(self, answer("<think>hm</think>\n```json\n" + GOOD + "\n```"))
        found = scout.brief(gateway.url, "hive", KEY, repo, "Cut the context", "Change `build_prompt` in scripts/work.py, see work-new.")
        self.assertEqual(found["files"], ["scripts/work.py", "tests/test_work.py"], "an unknown path is dropped, a repeat once")
        self.assertEqual(found["facts"], ["build_prompt builds the new attempt's prompt."])
        self.assertEqual(found["test"], "python3 -m unittest test_work")
        [sent] = gateway.seen
        self.assertEqual(sent["path"], "/v1/chat/completions")
        self.assertEqual(sent["authorization"], f"Bearer {KEY}")
        self.assertEqual(sent["body"]["model"], "hive")
        self.assertEqual(sent["body"]["user"], "scout", "counted by caller at the gateway")
        user = sent["body"]["messages"][1]["content"]
        self.assertIn("scripts/agentlib/prompts.py ", user, "the index lists paths and sizes")
        self.assertIn("scripts/work.py:1:def build_prompt", user, "grep hits for the ticket's words")

    def test_any_failure_is_no_brief(self):
        repo = checkout(self)
        for reply in (answer("not json"), answer(GOOD, finish="length"), (500, {"error": "down"}), answer(json.dumps({"files": ["nope.py"]})),
                      answer(f"{GOOD} {KEY}")):
            with self.subTest(reply=reply):
                self.assertIsNone(scout.brief(Gateway(self, reply).url, "hive", KEY, repo, "t", "b"))
        self.assertIsNone(scout.brief("http://127.0.0.1:9", "hive", KEY, repo, "t", "b"), "unreachable")
        self.assertIsNone(scout.brief("http://127.0.0.1:9", "hive", "", repo, "t", "b"), "no key: no call")

    def test_at_most_twelve_files(self):
        known = {f"f{n}.py" for n in range(20)}
        found = scout.parse(json.dumps({"files": sorted(known), "facts": []}), known)
        self.assertEqual(len(found["files"]), 12)

    def test_keywords_prefer_code(self):
        words = scout.keywords("Cut the context each ghost run reads", "See `ask_prefilter` in scripts/review.py and work-new.md.")
        self.assertEqual(words[:3], ["ask_prefilter", "scripts/review.py", "work-new.md"])
        self.assertLessEqual(len(words), scout.MAX_WORDS)

    def test_the_section_says_where_to_start_inside_a_tagged_block(self):
        text = scout.section({"files": ["scripts/work.py"], "facts": ["A fact."], "test": "make test"}, "abc123")
        self.assertIn("## Where to start", text)
        self.assertIn("read more when you need to", text)
        self.assertIn("----- BEGIN SCOUT BRIEF abc123 -----\n- `scripts/work.py`", text)
        self.assertIn("Likely test command: make test", text)
        self.assertEqual(scout.record({"files": ["a"], "facts": [], "test": ""}, text), {"used": True, "chars": len(text), "files": 1})
        self.assertEqual(scout.record(None, ""), {"used": False, "chars": 0, "files": 0})


class InTheRun(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp()
        self.addCleanup(subprocess.run, ["rm", "-rf", self.temp])
        patcher = mock.patch.dict(os.environ, {"RUNNER_TEMP": self.temp})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_scout_key_is_read_and_removed(self):
        os.makedirs(os.path.join(self.temp, "agent-scout"))
        path = os.path.join(self.temp, "agent-scout", "key")
        with open(path, "w", encoding="ascii") as handle:
            handle.write(KEY + "\n")
        self.assertEqual(work.take_scout_key(), KEY)
        self.assertFalse(os.path.lexists(path))
        self.assertEqual(work.take_scout_key(), "")
        self.assertEqual(work.scout_key(True, "gpt-key", KEY), "gpt-key", "a GPT or lab run's own gateway key")
        self.assertEqual(work.scout_key(False, "claude-token", KEY), KEY, "a Claude run's scout key, never its token")

    def test_the_key_is_gone_before_anything_else_in_the_run_step(self):
        """Removed before setup(), so before every path in run(): its early
        returns, a review_retry, and every writer."""
        os.makedirs(os.path.join(self.temp, "agent-scout"))
        path = os.path.join(self.temp, "agent-scout", "key")
        with open(path, "w", encoding="ascii") as handle:
            handle.write(KEY)

        def setup():
            self.assertFalse(os.path.lexists(path), "removed before setup")
            raise SystemExit(1)
        with mock.patch.object(work, "setup", side_effect=setup), self.assertRaises(SystemExit):
            work.run()
        source = inspect.getsource(work.run)
        self.assertLess(source.index("take_scout_key()"), source.index("cfg, inputs = setup()"))
        before = source[:source.index("take_scout_key()")].split("return code", 1)[1]
        self.assertNotRegex(before, r"(?m)^\s*(return|raise|yield)\b", "no way out of the run step before the key is taken")

    def test_the_ticket_step_keeps_only_a_claude_run_s_scout_key(self):
        with mock.patch.object(account_token.brokerclient, "mask"):
            path = account_token.keep_scout_key({"token": "t" * 40, "scout_key": KEY}, self.temp)
            self.assertEqual(path, os.path.join(self.temp, "agent-scout", "key"))
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(work.take_scout_key(), KEY)
            self.assertEqual(account_token.keep_scout_key({"gateway_key": KEY, "scout_key": KEY}, self.temp), "", "a Claude run's only")
            self.assertEqual(account_token.keep_scout_key({"token": "t" * 40}, self.temp), "")

    def test_a_key_that_cannot_be_removed_stops_the_run(self):
        with mock.patch.object(work, "take_scout_key", side_effect=PermissionError), mock.patch.object(work, "setup") as setup:
            self.assertEqual(work.run(), 1)
        setup.assert_not_called()

    def test_only_a_new_attempt_with_the_scout_on_asks(self):
        cfg = mock.Mock(work_scout_model="hive", review_gateway_url="http://127.0.0.1:9")
        with mock.patch.object(work.scout_mod, "brief", return_value={"files": ["a.py"], "facts": [], "test": ""}) as asked, \
                mock.patch.object(work, "read_json_file", return_value={"title": "T", "text": "B"}):
            text, record = work.scout_words(cfg, {"mode": "new", "round": 1}, self.temp, self.temp, KEY)
            self.assertIn("`a.py`", text)
            self.assertTrue(record["used"])
            self.assertEqual(asked.call_args.args[:3], ("http://127.0.0.1:9", "hive", KEY))
            self.assertEqual(work.scout_words(cfg, {"mode": "fix", "round": 1}, self.temp, self.temp, KEY), ("", None))
            self.assertEqual(work.scout_words(cfg, {"mode": "new", "round": 2}, self.temp, self.temp, KEY), ("", None))
            self.assertEqual(work.scout_words(cfg, {"mode": "new", "round": 1}, self.temp, self.temp, ""), ("", scout.record(None, "")))
            cfg.work_scout_model = ""
            self.assertEqual(work.scout_words(cfg, {"mode": "new", "round": 1}, self.temp, self.temp, KEY), ("", None))
            self.assertEqual(asked.call_count, 1)

    def test_the_agent_job_s_word_is_held_to_its_shape(self):
        self.assertEqual(work.checked_scout({"used": True, "chars": 900, "files": 4}), {"used": True, "chars": 900, "files": 4})
        self.assertEqual(work.checked_scout({"used": "yes", "chars": -1, "files": 99}), {"used": False, "chars": 0, "files": 0})


class RunPaths(W.WorkBase):
    """The real run step, with the scout key on the disk: gone before the
    writer starts, and gone on an early return."""

    def key_file(self) -> Path:
        path = Path(self.tmp.name) / "agent-scout" / "key"
        path.parent.mkdir()
        path.write_text(KEY)
        return path

    def test_gone_before_the_writer_starts(self):
        self.remote()
        self.clone(checkout=False)
        root = Path(self.tmp.name)
        (root / "agent-area" / "prompt.md").write_text("Repair the file.")
        key = self.key_file()
        standin = root / "opencode-standin"
        standin.write_text(STANDIN)
        standin.chmod(0o700)
        binary = root / "opencode"
        # The writer refuses to run while the key is on the disk.
        binary.write_text(f"#!/bin/sh\n[ -e '{key}' ] && exit 97\nexec '{standin}' \"$@\"\n")
        binary.chmod(0o700)
        self.env(IN_FAMILY="lab", WORK_GATEWAY_KEY="fixture-key")
        lab = dataclasses.replace(fx.cfg(), work_gpt_model="gpt-6.2-sol", work_local_model="hive")
        with mock.patch.object(work.config, "load", return_value=lab), \
                mock.patch.object(work.opencode_cli, "ensure_cli", return_value=str(binary)), mock.patch.object(work.runtime, "summary"):
            self.assertEqual(work.run(), 0)
        self.assertFalse(key.exists())
        self.assertEqual(json.loads((root / "agent-run.json").read_text())["outcome"], "success")

    def test_gone_on_an_early_return(self):
        self.remote()
        self.clone(checkout=False)
        root = Path(self.tmp.name)
        (root / "agent-area" / "prompt.md").write_text("Repair the file.")
        key = self.key_file()
        # A review-only flag the archive does not bear out: the run stops before any writer.
        self.env(REVIEW_ONLY="true")
        with mock.patch.object(work.config, "load", return_value=fx.cfg()):
            self.assertEqual(work.run(), 1)
        self.assertFalse(key.exists())


class Record(unittest.TestCase):
    def test_the_spent_line_carries_the_brief_s_size(self):
        line = markers.spent_line(2, 123, "app", 7, {"cache_read": 2_000_000}, None, scout=1450)
        self.assertEqual(line, "account 2 spent run=123 repo=app issue=7 cache_read=2000000 scout_brief=1450")
        self.assertNotIn("scout_brief", markers.spent_line(2, 123, "app", 7, {"cache_read": 1}, None))
        [entry] = markers.spent_entries([{"user": {"login": "bot"}, "body": line}], "bot")
        self.assertEqual((entry["tokens"], entry["scout_brief"]), ({"cache_read": 2_000_000}, 1450))
        [old] = markers.spent_entries([{"user": {"login": "bot"}, "body": "account 2 spent run=1 repo=app issue=7 cache_read=5"}], "bot")
        self.assertIsNone(old["scout_brief"])

    def test_work_scout_model_is_a_setting_off_by_default(self):
        self.assertEqual(config.parse(fx.BUSINESS).work_scout_model, "")
        self.assertEqual(config.parse(fx.BUSINESS + "\nwork_scout:\n  model: hive\n").work_scout_model, "hive")
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS + "\nwork_scout:\n  modle: hive\n")


if __name__ == "__main__":
    unittest.main()
