"""The writers' calls name themselves at the gateway (work.py GATEWAY_CALLERS):
Codex and OpenCode send `x-litellm-end-user-id`, which LiteLLM reads as the
request's end user with no setting of its own, so the gateway's counters say
`author-gpt` or `author-local` instead of "None". The pinned CLIs were run
against a stand-in gateway on 2026-12-22 and sent the header on every
request (Codex 0.172.0 on /v1/responses; OpenCode 2.4.3 on chat completions
and on responses); these tests hold the config that does it."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import tomllib
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import codex_cli, opencode_cli  # noqa: E402
import work  # noqa: E402

HEADER = "x-litellm-end-user-id"


class TheCallers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def codex(self, **kw) -> dict:
        path = codex_cli.write_config(os.path.join(self.tmp.name, "codex"), "http://gw.lab:4000", "gpt-6.2-sol", **kw)
        with open(path, "rb") as handle:
            return tomllib.load(handle)

    def opencode(self, **kw) -> dict:
        path = opencode_cli.write_config(os.path.join(self.tmp.name, "oc"), "http://gw.lab:4000", "hive", "chat", **kw)
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)

    def test_one_name_per_broker_purpose(self):
        self.assertEqual(work.GATEWAY_CALLERS, {"gpt": "author-gpt", "lab": "author-local"})
        self.assertEqual(codex_cli.END_USER_HEADER, HEADER)
        self.assertEqual(opencode_cli.END_USER_HEADER, HEADER)

    def test_codex_sends_the_name_as_its_providers_header(self):
        provider = self.codex(end_user="author-gpt")["model_providers"]["lab"]
        self.assertEqual(provider["http_headers"], {HEADER: "author-gpt"})
        self.assertEqual(provider["env_key"], "LAB_GATEWAY_KEY", "the key still comes from the environment, never the file")
        self.assertNotIn("http_headers", self.codex()["model_providers"]["lab"], "no name, no header")

    def test_opencode_sends_the_name_as_its_providers_header(self):
        lab = self.opencode(end_user="author-local")["providers"]["lab"]
        self.assertEqual(lab["headers"], {HEADER: "author-local"})
        self.assertEqual(lab["settings"]["apiKey"], "{env:LAB_GATEWAY_KEY}")
        self.assertNotIn("headers", self.opencode()["providers"]["lab"])

    def test_a_name_out_of_shape_is_refused(self):
        for bad in ("Author", "author gpt", "a\"b", "x" * 41, "-x", "ses_1"):
            with self.assertRaises(ValueError, msg=bad):
                self.codex(end_user=bad)
            with self.assertRaises(ValueError, msg=bad):
                self.opencode(end_user=bad)

    def standin(self, name: str, body: str) -> str:
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("#!/usr/bin/env python3\nimport json, os, sys\nif sys.argv[1:2] != ['session']:\n    sys.stdin.read()\n" + body)
        os.chmod(path, 0o755)
        return path

    def test_codex_runs_with_the_header_in_the_config_it_reads(self):
        # The stand-in reads the config.toml Codex itself would, from its CODEX_HOME, and prints it back.
        codex = self.standin("codex", "seen = open(os.path.join(os.environ['CODEX_HOME'], 'config.toml')).read()\n"
                                      "open(os.path.join(os.environ['HOME'], 'seen.toml'), 'w').write(seen)\n"
                                      "print(json.dumps({'type': 'thread.started', 'thread_id': '0e4d1c9a-1234-4abc-8def-0123456789ab'}))\n"
                                      "print(json.dumps({'type': 'turn.completed', 'usage': {}}))\n")
        home = os.path.join(self.tmp.name, "home")
        work_dir = os.path.join(self.tmp.name, "work")
        os.makedirs(work_dir)
        codex_cli.run_exec(codex, "hi", key="k", gateway_url="http://gw.lab:4000", model="gpt-6.2-sol", workdir=work_dir, home=home,
                           timeout=60, end_user="author-gpt")
        with open(os.path.join(home, "seen.toml"), "rb") as handle:
            self.assertEqual(tomllib.load(handle)["model_providers"]["lab"]["http_headers"], {HEADER: "author-gpt"})

    def test_opencode_runs_and_keeps_sessions_with_the_header_in_its_config(self):
        # The run, and the export and import work.py makes with the same settings, all write it.
        opencode = self.standin("opencode", "seen = json.load(open(os.environ['OPENCODE_CONFIG']))\n"
                                            "open(os.path.join(os.environ['HOME'], 'seen.json'), 'w').write(json.dumps(seen))\n")
        work_dir = os.path.join(self.tmp.name, "work")
        os.makedirs(work_dir)
        for api, model, name in (("chat", "hive", "author-local"), ("responses", "gpt-6.2-sol", "author-gpt")):
            with self.subTest(name=name):
                settings = {"key": "k", "gateway_url": "http://gw.lab:4000", "model": model, "api": api, "home": os.path.join(self.tmp.name, name),
                            "context_tokens": 128_000, "end_user": name}
                opencode_cli.run_exec(opencode, "hi", workdir=work_dir, timeout=60, stall_seconds=30, **settings)
                with open(os.path.join(settings["home"], "seen.json"), encoding="utf-8") as handle:
                    self.assertEqual(json.load(handle)["providers"]["lab"]["headers"], {HEADER: name})

    def test_opencodes_session_export_and_import_run_with_the_header(self):
        # work.py keeps a session with export_session and puts it back with import_session, each given run_env(binary, **settings).
        session = "ses_" + "a" * 26
        opencode = self.standin("opencode", "headers = json.load(open(os.environ['OPENCODE_CONFIG']))['providers']['lab'].get('headers')\n"
                                            "open(os.path.join(os.environ['HOME'], sys.argv[2] + '.json'), 'w').write(json.dumps(headers))\n"
                                            f"print(json.dumps({{'info': {{'id': '{session}'}}, 'messages': []}}) if sys.argv[2] == 'export' "
                                            f"else 'Imported session: {session}')\n")
        work_dir = os.path.join(self.tmp.name, "work")
        os.makedirs(work_dir)
        for api, model, name in (("chat", "hive", "author-local"), ("responses", "gpt-6.2-sol", "author-gpt")):
            with self.subTest(name=name):
                settings = {"key": "k", "gateway_url": "http://gw.lab:4000", "model": model, "api": api, "home": os.path.join(self.tmp.name, name),
                            "context_tokens": 128_000, "end_user": name}
                exported = opencode_cli.export_session(opencode, opencode_cli.run_env(opencode, **settings), work_dir, session)
                self.assertIsNotNone(exported)
                path = os.path.join(self.tmp.name, f"{name}-session.json")
                with open(path, "wb") as handle:
                    handle.write(exported)
                self.assertTrue(opencode_cli.import_session(opencode, opencode_cli.run_env(opencode, **settings), work_dir, path, session))
                for step in ("export", "import"):
                    with open(os.path.join(settings["home"], f"{step}.json"), encoding="utf-8") as handle:
                        self.assertEqual(json.load(handle), {HEADER: name}, step)


if __name__ == "__main__":
    unittest.main()
