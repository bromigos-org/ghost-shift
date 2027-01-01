"""Each model job downloads its CLI for the machine it runs on
(agentlib/machine.py, agentlib/pins.py): x64 on x86_64, arm64 on aarch64, each
with its own pinned SHA-512. Any other machine stops with a clear message
before anything is downloaded. Learned on 2026-12-01: the first model job on
an arm64 machine could not start the x64-only CLI."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from agentlib import claude_cli, codex_cli, machine, pins  # noqa: E402


class Machine(unittest.TestCase):
    def test_the_two_architectures(self):
        self.assertEqual(machine.npm_arch("x86_64"), "x64")
        self.assertEqual(machine.npm_arch("AMD64"), "x64")
        self.assertEqual(machine.npm_arch("aarch64"), "arm64")
        self.assertEqual(machine.npm_arch("arm64"), "arm64")

    def test_another_machine_stops_with_a_clear_message(self):
        for raw in ("riscv64", "ppc64le", "", "armv7l"):
            with self.subTest(machine=raw):
                with self.assertRaises(machine.UnsupportedMachine) as caught:
                    machine.npm_arch(raw)
                self.assertIn("pinned for arm64, x64 only", str(caught.exception))

    def test_an_architecture_without_a_pin_stops(self):
        with self.assertRaises(machine.UnsupportedMachine) as caught:
            machine.npm_arch("aarch64", {"x64": "0" * 128})
        self.assertIn("no checksum for that build", str(caught.exception))


class Pins(unittest.TestCase):
    def test_every_cli_has_a_checksum_for_each_architecture(self):
        for name, pin in (("Claude", pins.CLAUDE_CLI_SHA512), ("Codex", pins.CODEX_CLI_SHA512)):
            with self.subTest(cli=name):
                self.assertEqual(sorted(pin), sorted(pins.ARCHES))
                for arch, digest in pin.items():
                    self.assertRegex(digest, r"^[0-9a-f]{128}$", arch)
                self.assertNotEqual(pin["x64"], pin["arm64"])
        self.assertRegex(pins.CLAUDE_CLI_VERSION, r"^[0-9]+\.[0-9]+\.[0-9]+$")
        self.assertRegex(pins.CODEX_CLI_VERSION, r"^[0-9]+\.[0-9]+\.[0-9]+$")


class Download(unittest.TestCase):
    """Which URL and which checksum each machine uses, without the network."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def asked(self, module, version, pin, raw):
        urls = []

        def refuse(url, timeout=None):
            urls.append(url)
            raise OSError("no network in tests")
        with mock.patch.object(module.urllib.request, "urlopen", refuse):
            with self.assertRaises(OSError):
                module.ensure_cli(version, pin, self.tmp.name, machine=raw)
        return urls

    def test_claude_takes_the_package_of_the_machine(self):
        self.assertEqual(self.asked(claude_cli, "2.1.332", pins.CLAUDE_CLI_SHA512, "x86_64"),
                         ["https://registry.npmjs.org/@anthropic-ai/claude-code-linux-x64/-/claude-code-linux-x64-2.1.332.tgz"])
        self.assertEqual(self.asked(claude_cli, "2.1.332", pins.CLAUDE_CLI_SHA512, "aarch64"),
                         ["https://registry.npmjs.org/@anthropic-ai/claude-code-linux-arm64/-/claude-code-linux-arm64-2.1.332.tgz"])

    def test_codex_takes_the_package_of_the_machine(self):
        self.assertEqual(self.asked(codex_cli, "0.172.0", pins.CODEX_CLI_SHA512, "x86_64"),
                         ["https://registry.npmjs.org/@openai/codex/-/codex-0.172.0-linux-x64.tgz"])
        self.assertEqual(self.asked(codex_cli, "0.172.0", pins.CODEX_CLI_SHA512, "aarch64"),
                         ["https://registry.npmjs.org/@openai/codex/-/codex-0.172.0-linux-arm64.tgz"])

    def test_an_unknown_machine_downloads_nothing(self):
        for module, version, pin in ((claude_cli, "2.1.332", pins.CLAUDE_CLI_SHA512), (codex_cli, "0.172.0", pins.CODEX_CLI_SHA512)):
            with self.subTest(cli=module.__name__):
                with mock.patch.object(module.urllib.request, "urlopen", side_effect=AssertionError("downloaded")):
                    with self.assertRaises(machine.UnsupportedMachine):
                        module.ensure_cli(version, pin, self.tmp.name, machine="riscv64")
                self.assertEqual(os.listdir(self.tmp.name), [])

    def test_the_checksum_is_the_machines_own(self):
        """An arm64 machine checks the arm64 checksum: a download that matches
        only the x64 one is refused."""
        import io
        body = b"not the arm64 package"

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        import hashlib
        digest = hashlib.sha512(body).hexdigest()
        pin = {"x64": digest, "arm64": "f" * 128}
        with mock.patch.object(claude_cli.urllib.request, "urlopen", lambda url, timeout=None: Response(body)):
            with self.assertRaises(RuntimeError) as caught:
                claude_cli.ensure_cli("2.1.332", pin, self.tmp.name, machine="aarch64")
        self.assertIn("(arm64): checksum mismatch", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
