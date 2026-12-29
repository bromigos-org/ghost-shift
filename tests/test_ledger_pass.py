"""A run's pass on its way to its writer job (scripts/ledger_pass.py; docs/security.md, "A run's pass").

What these tests hold:

  * the pass crosses in two parts, the file and the pad, and neither has it; in no output and in no line but its mask;
  * the writer job puts them together, checks the file's hash, and leaves it for its own steps alone (mode 600);
  * nothing named in `ledger_sources`: nobody is asked; no pass, for whatever reason: said, and no job fails.
"""

import contextlib
import io
import json
import os
import re
import stat
import sys
import tempfile
import unittest
from unittest import mock

import fake_github as fx  # noqa: F401  (the path to scripts/)

import ledger_pass
from agentlib import brokerclient, config, projects

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "broker"))

VALUE = "Zq3_" * 10 + "-x7"


class PassCase(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.output = os.path.join(self.temp, "output")
        self.answers, self.asked, self.named = (200, {"schema": 1, "pass": VALUE, "expires_at": 1}), [], {"github_spend": "dual"}
        for patch in (mock.patch.dict(os.environ, {"RUNNER_TEMP": self.temp, "GITHUB_OUTPUT": self.output, "AGENT_BROKER_URL": "http://broker.test:8080"}),
                      mock.patch.object(config, "load", lambda *_a, **_k: mock.Mock(ledger_sources=self.named)),
                      mock.patch.object(brokerclient, "identity_token", lambda audience: f"token for {audience}"),
                      mock.patch.object(brokerclient, "post", self.post)):
            self.enterContext(patch)

    def post(self, broker, path, bearer, body=None, wait_for=None):
        self.asked.append((broker, path, bearer(), body))
        if isinstance(self.answers, Exception):
            raise self.answers
        return self.answers

    def run_(self, *command: str) -> str:
        with contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(ledger_pass.main(list(command)), 0, "never fails its job")
        return said.getvalue()

    def outputs(self) -> dict:
        if not os.path.exists(self.output):
            return {}
        with open(self.output, encoding="utf-8") as handle:
            return dict(line.rstrip("\n").split("=", 1) for line in handle)

    def path(self, name: str) -> str:
        return os.path.join(self.temp, "ledger-pass", name)

    def take(self, **changes) -> str:
        out = self.outputs()
        with mock.patch.dict(os.environ, {"PASS_SHA256": out["sha256"], "PASS_PAD": out["pad"], **changes}):
            return self.run_("take")


class Handed(PassCase):
    def test_in_two_parts_neither_of_which_has_it(self):
        said = self.run_("ask")
        self.assertEqual(self.asked, [("http://broker.test:8080", "/v1/sessions/ledger/pass", "token for http://broker.test:8080", None)])
        with open(self.path("pass.sealed"), "rb") as handle:
            sealed = handle.read()
        out = self.outputs()
        self.assertEqual(set(out), {"sha256", "pad", "suffix"})
        self.assertEqual(len(sealed), len(VALUE))
        for part in (sealed.decode("latin-1"), sealed.hex(), *out.values(), said.replace(f"::add-mask::{VALUE}\n", "")):
            self.assertNotIn(VALUE, part)
            self.assertNotIn(VALUE.encode().hex(), part)
        self.assertEqual(os.listdir(os.path.dirname(self.path("x"))), ["pass.sealed"], "in the clear nowhere on that job's machine")
        # And the same pass twice is two different files: the pad is new each time.
        self.run_("ask")
        with open(self.path("pass.sealed"), "rb") as handle:
            self.assertNotEqual(handle.read(), sealed)

    def test_and_put_together_for_the_writer_s_steps_alone(self):
        self.run_("ask")
        said = self.take()
        self.assertTrue(said.startswith(f"::add-mask::{VALUE}\n"), "hidden in the log before anything else")
        self.assertEqual(said.count(VALUE), 1)
        with mock.patch.dict(os.environ, {"LEDGER_PASS_FILE": self.path("pass")}):
            self.assertEqual(brokerclient.run_pass(), VALUE)
        self.assertEqual(brokerclient.run_pass(), "", "a step whose env names no file has none")
        self.assertEqual((stat.S_IMODE(os.stat(self.path("pass")).st_mode), stat.S_IMODE(os.stat(self.path("")).st_mode)), (0o600, 0o700))
        self.assertFalse(os.path.exists(self.path("pass.sealed")))

    def test_a_file_that_is_not_the_one_announced_is_not_used(self):
        for label, changes in {"another hash": {"PASS_SHA256": "0" * 64}, "another pad": {"PASS_PAD": "ff" * 43}, "a short pad": {"PASS_PAD": "ff"},
                               "no pad": {"PASS_PAD": ""}, "no hash": {"PASS_SHA256": ""}, "not hex": {"PASS_PAD": "g" * 86}}.items():
            with self.subTest(label):
                self.run_("ask")
                self.assertRegex(self.take(**changes), r"\A::warning::")
                self.assertFalse(os.path.exists(self.path("pass")))
                os.remove(self.output)


class Named(PassCase):
    """A second pass of a run, by a name of its own: for what its jobs do on the forge."""

    def setUp(self):
        super().setUp()
        self.registry = projects.Registry(tuple(mock.Mock(home=home) for home in ("forge", "forge", "github")))
        for project, name in zip(self.registry.projects, ("Moved-App", "other", "stays")):
            project.name = name
        self.enterContext(mock.patch.object(projects, "load_homes", lambda: self.registry))

    def ask(self, *more) -> str:
        return self.run_("ask", "--name", "reads", "--kinds", "forge_read", *more)

    def test_asked_with_its_kinds_and_what_the_run_is_about(self):
        self.ask("--repos", "Moved-App", "--issue", "7", "--pull", "", "--subject", "")
        self.ask("--repos", "other, Moved-App stays moved-app OTHER", "--issue", "", "--pull", "12", "--subject", "plane:APP-7")
        self.run_("ask", "--name", "all", "--kinds", "forge_issue,forge_log", "--moved")
        self.assertEqual([body for *_rest, body in self.asked], [
            {"schema": 1, "kinds": ["forge_read"], "scope": {"repos": ["Moved-App"], "issue": 7, "pull": None, "subject": None}},
            {"schema": 1, "kinds": ["forge_read"], "scope": {"repos": ["other", "Moved-App"], "issue": None, "pull": 12, "subject": "plane:APP-7"}},
            {"schema": 1, "kinds": ["forge_issue", "forge_log"], "scope": {"repos": ["Moved-App", "other"], "issue": None, "pull": None, "subject": None}}])
        import runpass
        for *_rest, body in self.asked:
            self.assertIsNotNone(runpass.read_ask(json.dumps(body).encode()), "the broker takes it")

    def test_nobody_is_asked_while_nothing_it_names_has_moved(self):
        for repos in ("stays", "", " ", "unknown", "stays,unknown", "moved"):
            self.assertNotIn("::warning::", self.ask("--repos", repos))
        self.registry = projects.Registry(())
        self.assertNotIn("::warning::", self.ask("--moved"))
        self.assertEqual((self.asked, self.outputs()), ([], {}))

    def test_a_registry_that_cannot_be_read_is_said_and_nothing_is_asked(self):
        with mock.patch.object(projects, "load_homes", side_effect=projects.ProjectsError("no")):
            self.assertRegex(self.ask("--repos", "Moved-App"), r"\A::warning::no pass for this run")
        self.registry = None
        for how in (("--repos", "Moved-App"), ("--moved",)):
            self.assertRegex(self.ask(*how), r"\A::warning::no pass for this run")
        self.assertEqual(self.asked, [])

    def test_in_a_folder_of_its_own_beside_the_ledgers(self):
        self.ask("--repos", "Moved-App")
        out = self.outputs()
        with mock.patch.dict(os.environ, {"PASS_SHA256": out["sha256"], "PASS_PAD": out["pad"]}):
            self.assertRegex(self.run_("take"), r"\A::warning::", "not the ledgers'")
            self.assertTrue(self.run_("take", "--name", "reads").startswith(f"::add-mask::{VALUE}\n"))
        path = os.path.join(self.temp, "ledger-pass-reads", "pass")
        with mock.patch.dict(os.environ, {"FORGE_PASS": path}):
            self.assertEqual((brokerclient.run_pass("FORGE_PASS"), brokerclient.run_pass()), (VALUE, ""))
        self.assertEqual(os.listdir(self.temp).count("ledger-pass"), 0)

    def test_a_name_and_kinds_or_neither(self):
        for command in (["ask", "--kinds", "forge_read"], ["ask", "--name", "reads"], ["ask", "--name", "../x", "--kinds", "forge_read"], ["ask", "--repos", "app"], ["ask", "--moved"], ["ask", "--name", "reads", "--kinds", "forge_read", "--moved", "--repos", "other"], ["take", "--name", "a b"]):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(ledger_pass.main(command), 2, command)
        self.assertEqual(self.asked, [])


class None_(PassCase):
    def test_no_ledger_named_nobody_is_asked(self):
        self.named = {}
        self.assertNotIn("::warning::", self.run_("ask"))
        self.assertEqual((self.asked, self.outputs()), ([], {}))

    def test_no_pass_is_said_and_nothing_is_handed_on(self):
        for answers in ((403, {"error": "forbidden"}), (404, {}), (200, {}), (200, {"pass": "short"}), (200, {"pass": 5}), brokerclient.NoToken("not there"), RuntimeError("x")):
            self.answers = answers
            self.assertRegex(self.run_("ask"), r"\A::warning::no pass for this run")
        with mock.patch.dict(os.environ, {"AGENT_BROKER_URL": "ftp://x"}):
            self.assertRegex(self.run_("ask"), r"\A::warning::")
        self.assertEqual(self.outputs(), {})
        self.assertFalse(os.path.exists(self.path("pass.sealed")))
        self.assertRegex(self.run_("take"), r"\A::warning::this run's pass did not reach this job")

    def test_the_two_shapes_are_one(self):
        import runpass
        self.assertEqual(brokerclient.PASS_RE.pattern, runpass.PASS_RE.pattern)
        self.assertTrue(re.fullmatch(runpass.PASS_RE, runpass.Passes().give("example", "github", "example/agents", "work.yml", "5", "1", 0)[0]))


if __name__ == "__main__":
    unittest.main()
