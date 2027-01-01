"""A ghost's coding run through OpenCode (agentlib/opencode_cli.py), the twin
of the Codex harness: the pinned download, the config, the isolated run, and
how its JSON lines are read. A stand-in `opencode` prints the CLI's own
event lines and records what it was given; no network, and the real CLI
never runs."""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import machine, opencode_cli, pins  # noqa: E402

STANDIN = r"""#!/usr/bin/env python3
import json, os, signal, sys, time
prompt = sys.stdin.read()
home = os.environ["HOME"]
names = [n for n in os.environ if n.startswith(("OPENCODE_", "XDG_")) or n in ("HOME", "PATH", "LAB_GATEWAY_KEY", "NO_PROXY", "no_proxy", "HTTPS_PROXY")]
record = {"args": sys.argv[1:], "cwd": os.getcwd(), "prompt": prompt, "env": {n: os.environ[n] for n in names},
          "all_env": sorted(os.environ), "config": json.load(open(os.environ["OPENCODE_CONFIG"]))}
open(os.path.join(home, "seen.json"), "w").write(json.dumps(record))
mode = os.environ.get("STANDIN_MODE", "ok")
S = "ses_1"

def say(kind, **data):
    print(json.dumps({"type": kind, "timestamp": int(time.time() * 1000), "sessionID": S, **data}), flush=True)

def tokens(i, o, r=0, cr=0, cw=0):
    return {"input": i, "output": o, "reasoning": r, "cache": {"read": cr, "write": cw}}

if mode == "stall":
    say("step_start", part={"id": "p0", "messageID": "msg_1", "type": "step-start"})
    time.sleep(120)
    sys.exit(0)
if mode == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    say("step_start", part={"id": "p0", "messageID": "msg_1", "type": "step-start"})
    time.sleep(120)
    sys.exit(0)
if mode == "slow":
    for _ in range(600):
        say("reasoning", part={"id": "r", "messageID": "msg_1", "type": "reasoning", "text": "."})
        time.sleep(0.1)
    sys.exit(0)
if mode == "limit":
    say("step_start", part={"id": "p0", "messageID": "msg_1", "type": "step-start"})
    say("retry", messageID="msg_1", attempt=1, nextRetryAt=0, error={"type": "api", "message": "429 Too Many Requests"})
    say("error", error={"type": "api", "message": "Rate limit reached for gpt-6.2-sol: usage limit, try again in 3h"})
    sys.exit(1)
say("step_start", part={"id": "p0", "messageID": "msg_1", "type": "step-start"})
say("tool_use", part={"partID": "p1", "messageID": "msg_1", "type": "tool", "id": "c1", "tool": "shell",
                      "state": {"status": "completed", "input": {"command": "pytest -q"}, "output": "3 passed", "title": "shell"}})
say("text", part={"id": "p2", "messageID": "msg_1", "type": "text", "text": "Running the tests first."})
say("step_finish", part={"id": "p3", "messageID": "msg_1", "type": "step-finish", "reason": "tool-calls", "cost": 0.5, "tokens": tokens(9000, 300, 50, 100, 10)})
say("step_start", part={"id": "p4", "messageID": "msg_2", "type": "step-start"})
say("text", part={"id": "p5", "messageID": "msg_2", "type": "text", "text": "Fixed the parser; "})
say("step_finish", part={"id": "p6", "messageID": "msg_2", "type": "step-finish", "reason": "stop", "cost": 0.25, "tokens": tokens(1000, 100)})
# The rest of the last text part, printed at the end of the run (reconcile).
say("text", part={"id": "prt_2_text-0", "messageID": "msg_2", "type": "text", "text": "tests pass."})
if mode == "error":
    say("error", error={"type": "unknown", "message": "Session failed: the provider closed the stream"})
    sys.exit(1)
"""

MCP = {
    "ghosts": {"command": "python3", "args": ["ghosts_mcp.py", "--x"], "env": {"A": "b"}},
    "lab": {"type": "http", "url": "https://mcp.example.test/mcp", "headers": {"Authorization": "Bearer {env:MCP_TOKEN}"}},
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        bindir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bindir)
        self.binary = os.path.join(bindir, "opencode")
        with open(self.binary, "w", encoding="utf-8") as handle:
            handle.write(STANDIN)
        os.chmod(self.binary, os.stat(self.binary).st_mode | stat.S_IEXEC)
        self.work = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.work)
        self.home = os.path.join(self.tmp.name, "home")

    def run_it(self, mode="ok", api="chat", timeout=60, stall_seconds=600, on_message=None, environ=None, **kw):
        with mock.patch.dict(os.environ, environ or {}):
            return opencode_cli.run_exec(
                self.binary, "Fix the parser.\nThen run the tests.", key="gateway-key-1234",
                gateway_url="http://litellm.litellm.svc.cluster.local:4000", model="gpt-6.2-sol", api=api, workdir=self.work,
                home=self.home, timeout=timeout, stall_seconds=stall_seconds, context_tokens=200_000,
                extra_env={"STANDIN_MODE": mode, "AGENT_OUT": "/tmp/out"}, mcp_servers=MCP, on_message=on_message, **kw)

    def seen(self):
        with open(os.path.join(self.home, "seen.json"), encoding="utf-8") as handle:
            return json.load(handle)


class Config(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def write(self, **kw):
        args = dict(api="chat", mcp_servers=MCP, context_tokens=200_000, plugins=None)
        args.update(kw)
        path = opencode_cli.write_config(self.tmp.name, "http://gw.lab:4000/", "gpt-6.2-sol", **args)
        self.assertEqual(os.path.basename(path), "opencode.json")
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)

    def packages(self, value) -> list:
        found = []
        if isinstance(value, dict):
            for key, inner in value.items():
                if key == "package":
                    found.append(inner)
                found += self.packages(inner)
        elif isinstance(value, list):
            for inner in value:
                found += self.packages(inner)
        return found

    def test_the_lab_is_the_one_provider(self):
        config = self.write()
        self.assertEqual(list(config["providers"]), ["lab"])
        lab = config["providers"]["lab"]
        self.assertEqual(lab["settings"], {"baseURL": "http://gw.lab:4000/v1", "apiKey": "{env:LAB_GATEWAY_KEY}"})
        entry = lab["models"]["gpt-6.2-sol"]
        self.assertEqual(entry["package"], "@opencode/ai/providers/openai-compatible")
        self.assertEqual(entry["limit"]["context"], 200_000)
        self.assertTrue(0 < entry["limit"]["output"] <= 200_000)
        self.assertEqual((entry["cost"]["input"], entry["cost"]["output"]), (0, 0))
        self.assertEqual(config["model"], "lab/gpt-6.2-sol")
        responses = self.write(api="responses")["providers"]["lab"]["models"]["gpt-6.2-sol"]
        self.assertEqual(responses["package"], "@opencode/ai/providers/openai-compatible/responses")
        with self.assertRaises(ValueError):
            self.write(api="messages")

    def test_the_todo_tool_is_on_for_the_layers_keep_going(self):
        """The layer's todoContinuation reads the model's todowrite list;
        OpenCode offers that tool only with experimental.todo."""
        config = self.write()
        self.assertEqual(config["experimental"], {"todo": True})

    def test_every_other_provider_is_denied_and_nothing_else_is_reached(self):
        config = self.write()
        self.assertEqual(config["policies"], [{"action": "provider.use", "resource": "*", "effect": "deny"},
                                              {"action": "provider.use", "resource": "lab", "effect": "allow"}])
        self.assertIs(config["websearch"], False)
        self.assertEqual(config["update"], "disable")
        self.assertEqual(config["permissions"], [{"action": "*", "resource": "*", "effect": "allow"}], "the job's machine is the sandbox")
        self.assertEqual(set(self.packages(config)), {"@opencode/ai/providers/openai-compatible"}, "no npm package but the built-in provider")
        self.assertEqual(set(self.packages(self.write(api="responses", plugins=["/opt/p/plugin"]))),
                         {"@opencode/ai/providers/openai-compatible/responses"})
        self.assertNotIn("gateway-key", json.dumps(config))
        for v1 in ("provider", "plugin", "permission", "enabled_providers", "disabled_providers", "autoupdate"):
            self.assertNotIn(v1, config, "config v2 keys only")

    def test_mcp_servers_are_translated(self):
        servers = self.write()["mcp"]["servers"]
        self.assertEqual(servers["ghosts"], {"type": "local", "command": ["python3", "ghosts_mcp.py", "--x"], "environment": {"A": "b"},
                                             "codemode": False})
        self.assertEqual(servers["lab"], {"type": "remote", "url": "https://mcp.example.test/mcp",
                                          "headers": {"Authorization": "Bearer {env:MCP_TOKEN}"}, "oauth": False, "codemode": False})
        self.assertNotIn("mcp", self.write(mcp_servers=None))
        with self.assertRaises(ValueError):
            self.write(mcp_servers={"odd": {"args": ["x"]}})

    def test_plugins_are_local_paths_only(self):
        here = os.path.join(self.tmp.name, "plug")
        config = self.write(plugins=["/opt/plugins/notes", f"file://{here}"])
        self.assertEqual(config["plugins"], ["/opt/plugins/notes", here])
        self.assertNotIn("plugins", self.write())
        for package in ("opencode-wakatime", "@scope/plugin", "npm:thing"):
            with self.subTest(package=package):
                with self.assertRaises(ValueError):
                    self.write(plugins=[package])
                with self.assertRaises(ValueError):
                    self.write(plugins=[{"path": package, "options": {}}])

    def test_a_plugin_with_options_is_opencodes_package_entry(self):
        # Our layer with its loop guard's mode (GS-886): OpenCode hands `options` to the plugin as ctx.options.
        config = self.write(plugins=[{"path": "/opt/harness/opencode-layer", "options": {"loopGuard": {"mode": "stop_first"}}}])
        self.assertEqual(config["plugins"], [{"package": "/opt/harness/opencode-layer", "options": {"loopGuard": {"mode": "stop_first"}}}])
        for bad in ({"path": "/opt/p", "options": "x"}, {"path": "/opt/p", "extra": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.write(plugins=[bad])


class Run(Base):
    def test_a_good_run(self):
        messages = []
        result = self.run_it(on_message=messages.append)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["text"], "Fixed the parser; tests pass.", "the last message, its pieces joined")
        self.assertEqual(result["turns"], 2)
        self.assertEqual(result["subtype"], "success")
        self.assertEqual(result["stop_reason"], "stop")
        self.assertTrue({"ok", "text", "turns", "subtype", "limited", "error", "usage", "usage_windows", "resets_at", "sources"} <= set(result))
        self.assertIsNone(result["usage"], "no Claude window is spent")
        self.assertEqual(result["tokens"], {"input_tokens": 10000, "output_tokens": 400, "reasoning_tokens": 50, "cache_read_tokens": 100,
                                            "cache_write_tokens": 10, "cost": 0.75})
        self.assertEqual([m["type"] for m in messages][:3], ["step_start", "tool_use", "text"], "each line to the live transcript")

    def test_the_argv_the_prompt_and_the_isolation(self):
        self.run_it(environ={"OPENCODE_API_KEY": "leak", "GITHUB_TOKEN": "leak", "XDG_CONFIG_HOME": "/root/.config"})
        seen = self.seen()
        self.assertEqual(seen["args"], ["run", "--standalone", "--format", "json", "--auto", "-m", "lab/gpt-6.2-sol", "--title", "ghost", "--archived"])
        self.assertEqual(seen["prompt"], "Fix the parser.\nThen run the tests.", "the prompt on stdin, never in argv")
        self.assertEqual(os.path.realpath(seen["cwd"]), os.path.realpath(self.work))
        env = seen["env"]
        self.assertEqual(env["HOME"], self.home)
        for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "OPENCODE_CONFIG", "OPENCODE_DB"):
            self.assertTrue(env[name].startswith(self.home + os.sep), name)
        self.assertEqual(env["OPENCODE_CONFIG"], os.path.join(self.home, ".config", "opencode", "opencode.json"))
        for name in ("OPENCODE_DISABLE_MODELS_FETCH", "OPENCODE_DISABLE_AUTOUPDATE", "OPENCODE_DISABLE_FREE_MODELS",
                     "OPENCODE_DISABLE_PROJECT_CONFIG", "OPENCODE_DISABLE_CLAUDE_CODE"):
            self.assertEqual(env[name], "1", name)
        self.assertEqual(env["LAB_GATEWAY_KEY"], "gateway-key-1234")
        # (A pyenv shim in front of the stand-in's python3 may add its own entries first.)
        self.assertIn(os.path.dirname(self.binary), env["PATH"].split(":"))
        self.assertIn("litellm.litellm.svc.cluster.local", env["NO_PROXY"], "the gateway is never reached through the egress proxy")
        self.assertNotIn("OPENCODE_API_KEY", seen["all_env"])
        self.assertNotIn("GITHUB_TOKEN", seen["all_env"])
        self.assertIn("AGENT_OUT", seen["all_env"], "the run's own additions")
        self.assertNotIn("gateway-key-1234", json.dumps(seen["config"]), "the key is in the environment, never in a file")
        self.assertEqual(seen["config"]["mcp"]["servers"]["ghosts"]["type"], "local")

    def test_the_egress_proxy_is_handed_on(self):
        with mock.patch.object(opencode_cli.egress_mod, "proxy_env", lambda environ, temp="": {"HTTPS_PROXY": "http://egress:3128", "NO_PROXY": "localhost"}):
            self.run_it()
        env = self.seen()["env"]
        self.assertEqual(env["HTTPS_PROXY"], "http://egress:3128")
        self.assertEqual(env["NO_PROXY"], "localhost,litellm.litellm.svc.cluster.local")

    def test_responses_api(self):
        self.assertTrue(self.run_it(api="responses")["ok"])
        self.assertEqual(self.seen()["config"]["providers"]["lab"]["models"]["gpt-6.2-sol"]["package"],
                         "@opencode/ai/providers/openai-compatible/responses")

    def test_an_error_event_fails_the_run(self):
        result = self.run_it(mode="error")
        self.assertFalse(result["ok"])
        self.assertEqual(result["subtype"], "error")
        self.assertFalse(result["limited"])
        self.assertIn("the provider closed the stream", result["error"])
        self.assertEqual(result["text"], "")

    def test_the_plans_limit_is_limited_and_never_retried(self):
        result = self.run_it(mode="limit")
        self.assertFalse(result["ok"])
        self.assertTrue(result["limited"])
        self.assertEqual(result["subtype"], "limited")
        self.assertIn("plan's limit", result["error"])

    def test_the_wall_clock_timeout(self):
        started = time.monotonic()
        result = self.run_it(mode="slow", timeout=1, stall_seconds=30)
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual((result["ok"], result["subtype"], result["limited"]), (False, "timeout", False))

    def test_a_stalled_run_is_stopped(self):
        started = time.monotonic()
        result = self.run_it(mode="stall", timeout=60, stall_seconds=0.5)
        self.assertLess(time.monotonic() - started, 15, "stopped on silence, long before the timeout")
        self.assertEqual((result["ok"], result["subtype"]), (False, "stalled"))
        self.assertIn("no output", result["error"])

    def test_a_stall_that_ignores_sigterm_is_killed(self):
        procs = []
        started = time.monotonic()
        with mock.patch.object(opencode_cli, "_GRACE", 0.5):
            result = self.run_it(mode="stubborn", timeout=60, stall_seconds=0.5, on_start=procs.append)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(result["subtype"], "stalled")
        self.assertIsNotNone(procs[0].returncode, "the process is gone")

    def test_a_missing_binary(self):
        result = opencode_cli.run_exec(os.path.join(self.tmp.name, "nope"), "x", key="k", gateway_url="http://gw:4000", model="m", api="chat",
                                       workdir=self.work, home=self.home, timeout=5, context_tokens=1000)
        self.assertFalse(result["ok"])
        self.assertIn("could not start the CLI", result["error"])


class TurnLimit(Base):
    """The business's turn limit (`limits.max_turns`) as OpenCode's own step
    limit, on the agents a headless run may act as. Checked against the
    pinned binary (2.4.3, 2026-12-02): with `steps: 2` it made one tool call,
    then said "Maximum steps for this agent have been reached, so tools are
    now disabled" and answered in text; without, five calls."""

    def test_the_config_carries_it(self):
        path = opencode_cli.write_config(os.path.join(self.tmp.name, "c"), "http://gw.lab:4000/", "hive", "chat", max_turns=150)
        with open(path, encoding="utf-8") as handle:
            config = json.load(handle)
        self.assertEqual(config["agent"], {name: {"steps": 150} for name in opencode_cli.STEP_LIMIT_AGENTS})
        self.assertEqual(set(opencode_cli.STEP_LIMIT_AGENTS), {"build", "general"})
        path = opencode_cli.write_config(os.path.join(self.tmp.name, "d"), "http://gw.lab:4000/", "hive", "chat")
        with open(path, encoding="utf-8") as handle:
            self.assertNotIn("agent", json.load(handle), "no limit asked: none written")
        for bad in (-1, True, "150"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                opencode_cli.write_config(os.path.join(self.tmp.name, "e"), "http://gw.lab:4000/", "hive", "chat", max_turns=bad)

    def test_a_run_that_reaches_it_ends_out_of_turns_with_what_it_made(self):
        # The stand-in takes two steps.
        reached = self.run_it(max_turns=2)
        self.assertEqual((reached["ok"], reached["subtype"], reached["turns"]), (True, "error_max_turns", 2))
        self.assertEqual(reached["text"], "Fixed the parser; tests pass.", "the answer it gave is kept")
        self.assertEqual(self.seen()["config"]["agent"]["build"], {"steps": 2})
        self.assertEqual(self.run_it(max_turns=3)["subtype"], "success")


class Events(unittest.TestCase):
    def test_summary_rules(self):
        events = opencode_cli.parse_events(b'not json\n{"type": "text", "part": {"messageID": "m", "text": "hi"}}\n[1]\n')
        self.assertEqual(len(events), 1)
        found = opencode_cli.summary(events)
        self.assertEqual((found["text"], found["turns"], found["completed"], found["usage"]), ("hi", 0, False, None), "no step finished")
        finished = {"type": "step_finish", "part": {"reason": "stop", "cost": 0, "tokens": {"input": 1, "output": 2}}}
        found = opencode_cli.summary([finished, {"type": "error", "error": {"message": "boom"}}, {"type": "text", "part": {"text": "late"}}])
        self.assertTrue(found["completed"], "the error came before the last text")
        self.assertEqual((found["text"], found["error"]), ("late", "boom"))
        found = opencode_cli.summary([finished, {"type": "text", "part": {"text": "x"}}, {"type": "error", "error": {"message": "after"}}])
        self.assertFalse(found["completed"])
        self.assertEqual(found["usage"]["output_tokens"], 2)


class Download(unittest.TestCase):
    """The pinned release, without the network."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = os.path.join(self.tmp.name, "cli")

    @staticmethod
    def tarball(name="opencode", body=b"#!/bin/sh\necho fake\n") -> bytes:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            info = tarfile.TarInfo(name)
            info.size = len(body)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(body))
        return buffer.getvalue()

    def serve(self, body: bytes, urls: list):
        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def urlopen(url, timeout=None):
            urls.append(url)
            return Response(body)
        return mock.patch.object(opencode_cli.urllib.request, "urlopen", urlopen)

    def test_a_wrong_checksum_is_refused_and_deleted(self):
        body, urls = self.tarball(), []
        with self.serve(body, urls):
            with self.assertRaises(RuntimeError) as caught:
                opencode_cli.ensure_cli("2.4.3", {"x64": "0" * 64, "arm64": hashlib.sha256(body).hexdigest()}, self.dest, machine="x86_64")
        self.assertIn("(x64): checksum mismatch", str(caught.exception))
        self.assertEqual(os.listdir(self.dest), [], "the download is deleted, nothing unpacked")
        self.assertEqual(urls, ["https://github.com/anomalyco/opencode/releases/download/v2.4.3/opencode-linux-x64.tar.gz"])

    def test_the_right_checksum_unpacks_the_binary(self):
        body, urls = self.tarball(), []
        with self.serve(body, urls):
            binary = opencode_cli.ensure_cli("2.4.3", {"x64": "0" * 64, "arm64": hashlib.sha256(body).hexdigest()}, self.dest, machine="aarch64")
        self.assertEqual(urls, ["https://github.com/anomalyco/opencode/releases/download/v2.4.3/opencode-linux-arm64.tar.gz"])
        self.assertEqual(binary, os.path.join(self.dest, "opencode"))
        self.assertEqual(os.listdir(self.dest), ["opencode"])
        self.assertEqual(stat.S_IMODE(os.stat(binary).st_mode), 0o755)
        with open(binary, "rb") as handle:
            self.assertEqual(handle.read(), b"#!/bin/sh\necho fake\n")
        with mock.patch.object(opencode_cli.urllib.request, "urlopen", side_effect=AssertionError("downloaded again")):
            self.assertEqual(opencode_cli.ensure_cli("2.4.3", {"arm64": "1" * 64}, self.dest, machine="aarch64"), binary)

    def test_an_unexpected_layout_is_refused(self):
        body, urls = self.tarball(name="bin/opencode"), []
        with self.serve(body, urls):
            with self.assertRaises(RuntimeError) as caught:
                opencode_cli.ensure_cli("2.4.3", {"x64": hashlib.sha256(body).hexdigest()}, self.dest, machine="x86_64")
        self.assertIn("unexpected archive layout", str(caught.exception))
        self.assertEqual(os.listdir(self.dest), [])

    def test_bad_pins_and_machines_download_nothing(self):
        with mock.patch.object(opencode_cli.urllib.request, "urlopen", side_effect=AssertionError("downloaded")):
            for version, pin in (("2.4.3-linux", {"x64": "0" * 64}), ("2.4.3", {"x64": "0" * 128}), ("2.4.3", "0" * 64)):
                with self.subTest(version=version, pin=pin):
                    with self.assertRaises(ValueError):
                        opencode_cli.ensure_cli(version, pin, self.dest, machine="x86_64")
            for raw in ("riscv64", "armv7l"):
                with self.assertRaises(machine.UnsupportedMachine):
                    opencode_cli.ensure_cli("2.4.3", pins.OPENCODE_SHA256, self.dest, machine=raw)
        self.assertFalse(os.path.exists(self.dest))

    def test_the_pins(self):
        self.assertRegex(pins.OPENCODE_VERSION, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        self.assertEqual(sorted(pins.OPENCODE_SHA256), sorted(pins.ARCHES))
        for arch, digest in pins.OPENCODE_SHA256.items():
            self.assertRegex(digest, r"^[0-9a-f]{64}$", arch)
        self.assertNotEqual(pins.OPENCODE_SHA256["x64"], pins.OPENCODE_SHA256["arm64"])


if __name__ == "__main__":
    unittest.main()
