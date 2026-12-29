"""The image's Rust stays found under a run's fresh HOME (agentlib/claude_cli.toolchain_env).

Every engine gives the model a HOME of its own. rustup keeps its toolchains in `$HOME/.rustup`
unless RUSTUP_HOME says otherwise, so under the run's HOME `cargo` found none and said to run
`rustup default stable`, and the writers did: a whole toolchain from static.rust-lang.org on every
Rust run. Each engine's environment for the model now names the runner's own rustup home.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agentlib import claude_cli, codex_cli, opencode_cli

QUIET = {"FLUTTER_SUPPRESS_ANALYTICS": "true"}      # always there


class ToolchainEnv(unittest.TestCase):
    def setUp(self):
        self.runner = self.enterContext(tempfile.TemporaryDirectory())
        self.rustup = os.path.join(self.runner, ".rustup")
        os.mkdir(self.rustup)
        self.run_home = self.enterContext(tempfile.TemporaryDirectory())

    def test_the_runners_own_rustup_home_by_name(self):
        self.assertEqual(claude_cli.toolchain_env({"HOME": self.runner}), {**QUIET, "RUSTUP_HOME": self.rustup})

    def test_an_explicit_rustup_home_wins(self):
        other = os.path.join(self.runner, "elsewhere")
        os.mkdir(other)
        self.assertEqual(claude_cli.toolchain_env({"HOME": self.runner, "RUSTUP_HOME": other}), {**QUIET, "RUSTUP_HOME": other})

    def test_nothing_where_there_is_no_rust(self):
        self.assertEqual(claude_cli.toolchain_env({"HOME": self.run_home}), QUIET)
        self.assertEqual(claude_cli.toolchain_env({}), QUIET)
        self.assertEqual(claude_cli.toolchain_env({"HOME": self.runner, "RUSTUP_HOME": os.path.join(self.runner, "gone")}), QUIET)

    def test_claude_codes_tools_get_it_beside_their_own_home(self):
        with mock.patch.dict(os.environ, {"HOME": self.runner}, clear=False):
            os.environ.pop("RUSTUP_HOME", None)
            env = claude_cli.tools_env(self.run_home)
        self.assertEqual(env["HOME"], self.run_home)
        self.assertEqual(env["RUSTUP_HOME"], self.rustup)

    def test_codex_and_opencode_name_it_too(self):
        # Both build the model's environment from nothing, like Claude Code's tools_env: each must ask.
        for module in (codex_cli, opencode_cli):
            with self.subTest(engine=module.__name__):
                source = Path(module.__file__).read_text(encoding="utf-8")
                self.assertIn("env.update(claude_cli.toolchain_env(os.environ))", source)

    def test_opencode_run_env_has_it(self):
        with mock.patch.dict(os.environ, {"HOME": self.runner}, clear=False):
            os.environ.pop("RUSTUP_HOME", None)
            with mock.patch.object(opencode_cli, "write_config", return_value=os.path.join(self.run_home, "c.json")):
                env = opencode_cli.run_env("/bin/opencode", key="k", gateway_url="http://gw", model="m", api="a",
                                           home=self.run_home, context_tokens=1000)
        self.assertEqual(env["HOME"], self.run_home)
        self.assertEqual(env["RUSTUP_HOME"], self.rustup)

    def test_flutter_sends_no_telemetry_from_any_of_the_three(self):
        """The environment each writer's program is really started with."""
        started = {}

        def execute(engine):
            def run(args, prompt, workdir, env, timeout, **_more):
                started[engine] = env
                raise subprocess.TimeoutExpired(args, timeout)
            return run

        common = {"model": "m", "workdir": self.run_home, "home": self.run_home, "timeout": 60}
        with mock.patch.object(claude_cli, "_execute", execute("claude")):
            claude_cli.run_print("/bin/claude", "p", token="t", max_turns=1, **common)
        with mock.patch.object(claude_cli, "_execute", execute("codex")), mock.patch.object(codex_cli, "write_config"):
            codex_cli.run_exec("/bin/codex", "p", key="k", gateway_url="http://gw", **common)
        with mock.patch.object(opencode_cli, "write_config", return_value=os.path.join(self.run_home, "c.json")):
            started["opencode"] = opencode_cli.run_env("/bin/opencode", key="k", gateway_url="http://gw", model="m", api="a", home=self.run_home, context_tokens=1000)
        self.assertEqual({engine: env.get("FLUTTER_SUPPRESS_ANALYTICS") for engine, env in started.items()}, dict.fromkeys(("claude", "codex", "opencode"), "true"))


if __name__ == "__main__":
    unittest.main()
