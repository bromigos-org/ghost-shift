"""The lane egress proxy, as a model's process sees it (scripts/agentlib/egress.py):
on a shell pool the CLI is handed the pod's proxy settings, with the run's
egress grant on the proxy's run port when it has one; off it, nothing."""
import base64
import http.server
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import claude_cli, codex_cli, egress, opencode_cli  # noqa: E402
import account_token  # noqa: E402

SHELL = {"HTTPS_PROXY": "http://egress-proxy:3128", "HTTP_PROXY": "http://egress-proxy:3128", "NO_PROXY": "localhost,127.0.0.1,.svc,.cluster.local",
         "NODE_EXTRA_CA_CERTS": "/etc/egress-ca/ca.crt", "NODE_USE_ENV_PROXY": "1", "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt",
         "REQUESTS_CA_BUNDLE": "/etc/ssl/certs/ca-certificates.crt", "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "http.postBuffer",
         "GIT_CONFIG_VALUE_0": "67108864", "GIT_CONFIG_KEY_1": "http.proxyAuthMethod", "GIT_CONFIG_VALUE_1": "basic",
         "GITHUB_TOKEN": "never-passed", "SOMETHING_ELSE": "never-passed"}
GRANT = "G" * 43


class ProxyEnv(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def write_grant(self, data):
        os.makedirs(os.path.join(self.dir.name, "agent-egress"))
        with open(os.path.join(self.dir.name, "agent-egress", "grant.json"), "w") as handle:
            json.dump(data, handle)

    def test_off_the_shell_pool_nothing(self):
        self.assertEqual(egress.proxy_env({"PATH": "/bin"}, self.dir.name), {})
        self.assertEqual(egress.proxy_env({"HTTPS_PROXY": "socks5://x:1"}, self.dir.name), {})

    def test_the_lane_port_without_a_grant(self):
        env = egress.proxy_env(SHELL, self.dir.name)
        for key in egress.PROXY_KEYS:
            self.assertEqual(env[key], "http://egress-proxy:3128")
        for key in ("NO_PROXY", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "GIT_CONFIG_KEY_1", "GIT_CONFIG_VALUE_1"):
            self.assertEqual(env[key], SHELL[key])
        self.assertNotIn("GITHUB_TOKEN", env)
        self.assertNotIn("SOMETHING_ELSE", env)

    def test_the_run_port_with_the_grant(self):
        self.write_grant({"grant": GRANT, "proxy": "http://egress-proxy:3129", "expires_at": 1})
        env = egress.proxy_env(SHELL, self.dir.name)
        for key in egress.PROXY_KEYS:
            self.assertEqual(env[key], f"http://ghost:{GRANT}@egress-proxy:3129")

    def test_a_bad_grant_file_is_the_lane_port(self):
        self.write_grant({"grant": "short", "proxy": "http://egress-proxy:3129"})
        self.assertEqual(egress.proxy_env(SHELL, self.dir.name)["HTTPS_PROXY"], "http://egress-proxy:3128")

    def test_the_cli_gets_it_before_the_callers_own(self):
        seen = {}

        def execute(args, stdin, cwd, env, timeout):
            seen.update(env)
            return 0, json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "ok", "num_turns": 1}).encode()

        self.write_grant({"grant": GRANT, "proxy": "http://egress-proxy:3129", "expires_at": 1})
        with mock.patch.dict(os.environ, SHELL, clear=False), mock.patch.object(claude_cli, "_execute", execute):
            claude_cli.run_print("claude", "hi", token="t" * 20, workdir=self.dir.name, home=self.dir.name, max_turns=1,
                                 egress_temp=self.dir.name, extra_env={"NO_PROXY": "caller"})
        self.assertEqual(seen["HTTPS_PROXY"], f"http://ghost:{GRANT}@egress-proxy:3129")
        self.assertEqual(seen["NO_PROXY"], "caller")
        self.assertNotIn("GITHUB_TOKEN", seen)


GATEWAY = "http://litellm.litellm.svc.cluster.local:4000"
# As the lab's helm/business publishes it: every lab service a shell reaches
# directly, the gateway's namespace among them.
DIRECT = (".litellm.svc,.litellm.svc.cluster.local,.searxng.svc,.searxng.svc.cluster.local,.traces.svc,.traces.svc.cluster.local,"
          ".agent-broker.svc,.agent-broker.svc.cluster.local")
STANDIN_CLI = """#!/usr/bin/env python3
import json, os, sys
sys.stdin.read()
open(os.environ["SEEN_FILE"], "w").write(json.dumps(dict(os.environ)))
"""


class HeldGatewayKey(unittest.TestCase):
    """ticket 2258: a held gateway key's calls go through the proxy's run
    port, so the proxy can put the key in; without `held`, as before."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def write_grant(self, data):
        os.makedirs(os.path.join(self.dir.name, "agent-egress"), exist_ok=True)
        with open(os.path.join(self.dir.name, "agent-egress", "grant.json"), "w") as handle:
            json.dump(data, handle)

    def held_grant(self, held=("gateway_key",), proxy="http://egress-proxy:3129"):
        self.write_grant({"grant": GRANT, "proxy": proxy, "expires_at": 1, "held": list(held)})

    def routed(self, environ):
        env = egress.proxy_env(environ, self.dir.name)
        egress.route_gateway(env, environ, self.dir.name, GATEWAY)
        return env

    def test_the_token_step_keeps_the_held_names_alone(self):
        account_token.keep_egress_grant({"grant": GRANT, "proxy": "http://egress-proxy:3129", "expires_at": 1,
                                         "held": ["gateway_key", "nonsense", 7]}, self.dir.name)
        with open(os.path.join(self.dir.name, "agent-egress", "grant.json"), encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["held"], ["gateway_key"])
        self.assertEqual(egress.read_held(self.dir.name), ("gateway_key",))
        account_token.keep_egress_grant({"grant": GRANT, "proxy": "http://egress-proxy:3129", "expires_at": 1, "held": ["nonsense"]}, self.dir.name)
        with open(os.path.join(self.dir.name, "agent-egress", "grant.json"), encoding="utf-8") as handle:
            self.assertNotIn("held", json.load(handle))

    def test_a_run_that_reads_its_repository_on_the_forge_ends_its_token_there(self):
        from agentlib import forgework
        self.assertFalse(forgework.to_end(self.dir.name))
        for home, ends in (("forge", True), ("github", False), (None, False)):
            account_token.keep_egress_grant({"grant": GRANT, "proxy": "http://egress-proxy:3129", "expires_at": 1, "home": home}, self.dir.name)
            self.assertEqual(forgework.to_end(self.dir.name), ends, home)
            self.assertIsNone(forgework.read(self.dir.name), "and it has nowhere there to push")

    def test_held_names_count_only_with_a_usable_grant(self):
        self.write_grant({"grant": "short", "proxy": "http://egress-proxy:3129", "held": ["gateway_key"]})
        self.assertEqual(egress.read_held(self.dir.name), ())
        self.held_grant(held=("token", "bogus"))
        self.assertEqual(egress.read_held(self.dir.name), ("token",))
        self.assertEqual(egress.read_held(""), ())

    def test_not_held_the_gateway_is_reached_directly_as_before(self):
        self.write_grant({"grant": GRANT, "proxy": "http://egress-proxy:3129", "expires_at": 1})
        env = self.routed({**SHELL, egress.DIRECT_ENV: DIRECT})
        self.assertEqual(env["NO_PROXY"], "localhost,127.0.0.1,.svc,.cluster.local,litellm.litellm.svc.cluster.local")
        # Only the Claude token held: the gateway is still direct.
        self.held_grant(held=("token",))
        self.assertTrue(self.routed(SHELL)["NO_PROXY"].endswith(",litellm.litellm.svc.cluster.local"))

    def test_held_the_gateway_goes_through_the_run_port(self):
        self.held_grant()
        env = self.routed({**SHELL, egress.DIRECT_ENV: DIRECT})
        for key in egress.PROXY_KEYS:
            self.assertEqual(env[key], f"http://ghost:{GRANT}@egress-proxy:3129")
        expected = ("localhost,127.0.0.1,.searxng.svc,.searxng.svc.cluster.local,.traces.svc,.traces.svc.cluster.local,"
                    ".agent-broker.svc,.agent-broker.svc.cluster.local")
        for key in egress.NO_PROXY_KEYS:
            self.assertEqual(env[key], expected)
            for name in ("litellm.litellm.svc.cluster.local", "litellm.litellm.svc"):
                self.assertFalse([e for e in env[key].split(",") if egress._covers(e, name)], name)

    def test_held_without_the_direct_list_the_gateway_still_goes_through_the_proxy(self):
        self.held_grant()
        self.assertEqual(self.routed(SHELL)["NO_PROXY"], "localhost,127.0.0.1")

    def test_held_off_the_shell_pool_changes_nothing(self):
        self.held_grant()
        env = {}
        egress.route_gateway(env, {"PATH": "/bin", egress.DIRECT_ENV: DIRECT}, self.dir.name, GATEWAY)
        self.assertEqual(env["NO_PROXY"], "litellm.litellm.svc.cluster.local")
        self.assertFalse(egress.gateway_held({"PATH": "/bin"}, self.dir.name))

    def test_an_entry_that_would_go_around_the_proxy_is_left_out(self):
        host = "litellm.litellm.svc.cluster.local"
        for entry in ("*", ".cluster.local", "cluster.local", "*.cluster.local", "litellm.litellm.svc.cluster.local", ".svc.cluster.local",
                      "LITELLM.litellm.svc.cluster.local"):
            self.assertTrue(egress._covers(entry, host), entry)
        for entry in (".svc", "localhost", "127.0.0.1", ".searxng.svc.cluster.local", "m.litellm.svc.cluster.local", "", "."):
            self.assertFalse(egress._covers(entry, host), entry)
        self.held_grant()
        env = self.routed({**SHELL, egress.DIRECT_ENV: "*,cluster.local,bad entry,.searxng.svc"})
        self.assertEqual(env["NO_PROXY"], "localhost,127.0.0.1,.searxng.svc")

    def test_both_writers_get_it(self):
        self.held_grant()
        binary = os.path.join(self.dir.name, "cli")
        with open(binary, "w") as handle:
            handle.write(STANDIN_CLI)
        os.chmod(binary, os.stat(binary).st_mode | stat.S_IEXEC)
        work = os.path.join(self.dir.name, "repo")
        os.makedirs(work)
        seen = {}
        common = dict(key="sk-standin1234", gateway_url=GATEWAY, workdir=work, timeout=60, egress_temp=self.dir.name)
        with mock.patch.dict(os.environ, {**SHELL, egress.DIRECT_ENV: DIRECT}):
            for name, run in (("gpt", lambda extra: codex_cli.run_exec(binary, "x", model="gpt-6.2-sol", home=os.path.join(self.dir.name, "h-gpt"),
                                                                        extra_env=extra, **common)),
                              ("lab", lambda extra: opencode_cli.run_exec(binary, "x", model="hive", api="chat", context_tokens=131072,
                                                                           home=os.path.join(self.dir.name, "h-lab"), extra_env=extra, **common))):
                out = os.path.join(self.dir.name, f"{name}.json")
                run({"SEEN_FILE": out})
                with open(out, encoding="utf-8") as handle:
                    seen[name] = json.load(handle)
        for name, env in seen.items():
            self.assertEqual(env["HTTP_PROXY"], f"http://ghost:{GRANT}@egress-proxy:3129", name)
            self.assertNotIn(".cluster.local", env["NO_PROXY"].split(","), name)
            self.assertNotIn("litellm", env["NO_PROXY"], name)
            self.assertEqual(env["NO_PROXY"], env["no_proxy"], name)
            self.assertEqual(env["LAB_GATEWAY_KEY"], "sk-standin1234", name)
            self.assertNotIn(egress.DIRECT_ENV, env, name)

    def test_the_jobs_own_calls_go_through_the_run_port_when_held(self):
        seen = []

        class Proxy(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.path, self.headers.get("Proxy-Authorization"), self.headers.get("Authorization")))
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        environ = {**SHELL, "NO_PROXY": "localhost,127.0.0.1,.svc,.cluster.local", "no_proxy": "localhost,127.0.0.1,.svc,.cluster.local"}

        def default(request, *args, **kwargs):
            raise AssertionError("not through the default opener")

        # Not held: the caller's own opener, untouched.
        self.write_grant({"grant": GRANT, "proxy": f"http://127.0.0.1:{port}", "expires_at": 1})
        self.assertIs(egress.gateway_opener(environ, self.dir.name, GATEWAY, default=default), default)
        self.held_grant(held=("scout_key",), proxy=f"http://127.0.0.1:{port}")
        self.assertIs(egress.gateway_opener(environ, self.dir.name, GATEWAY, default=default), default)
        self.assertIsNot(egress.gateway_opener(environ, self.dir.name, GATEWAY, "scout_key", default=default), default)
        # Held: the gateway's calls reach the proxy, with the grant, even with
        # the job's own NO_PROXY naming `.cluster.local`.
        self.held_grant(proxy=f"http://127.0.0.1:{port}")
        opener = egress.gateway_opener(environ, self.dir.name, GATEWAY, default=default)
        with mock.patch.dict(os.environ, environ):
            request = urllib.request.Request(f"{GATEWAY}/v1/chat/completions", data=b"{}", method="POST",
                                             headers={"Authorization": "Bearer sk-standin"})
            with opener(request, timeout=10) as response:
                self.assertEqual(json.loads(response.read()), {"ok": True})
        self.assertEqual(seen, [(f"{GATEWAY}/v1/chat/completions", "Basic " + base64.b64encode(f"ghost:{GRANT}".encode()).decode(),
                                 "Bearer sk-standin")])
        # Anything else goes to the caller's own.
        with self.assertRaises(AssertionError):
            opener("http://searxng.searxng.svc.cluster.local:8080/search", timeout=1)

    def test_a_loopback_gateway_never_goes_through_the_proxy(self):
        """2026-12-16: this repository's tests, run by a ghost on a shell whose grant holds the gateway key, sent their
        fake gateway's calls (127.0.0.1) through the run port: 28 refusals an hour, a shift-doctor ticket. A loopback
        gateway is the caller's own machine, never the lab's gateway: the caller's opener, and NO_PROXY untouched."""
        self.held_grant()
        default = object()
        for url in ("http://127.0.0.1:8765", "http://localhost:4000", "http://[::1]:4000", "http://gw.localhost:4000"):
            self.assertIs(egress.gateway_opener(SHELL, self.dir.name, url, default=default), default, url)
            env = {"NO_PROXY": "localhost,127.0.0.1,.svc,.cluster.local"}
            egress.route_gateway(env, SHELL, self.dir.name, url)
            self.assertEqual(env, {"NO_PROXY": "localhost,127.0.0.1,.svc,.cluster.local"}, url)
        self.assertIsNot(egress.gateway_opener(SHELL, self.dir.name, GATEWAY, default=default), default, "the lab's gateway still goes through")


if __name__ == "__main__":
    unittest.main()
