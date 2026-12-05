"""The lane egress proxy, as a model's process sees it (scripts/agentlib/egress.py):
on a shell pool the CLI is handed the pod's proxy settings, with the run's
egress grant on the proxy's run port when it has one; off it, nothing."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import claude_cli, egress  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
