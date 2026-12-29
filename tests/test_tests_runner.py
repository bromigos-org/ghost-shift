"""scripts/tests_runner.py: which runner runs a repository's unit tests
(ci.yml's `pool` job). 2026-12-18: the sandbox's own lane was too small for
the suites, and the fix had to live in a checked-in file, not a variable."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import tests_runner  # noqa: E402
from agentlib import config  # noqa: E402
import fake_github as fx  # noqa: E402

BUSINESS = "runners:\n  lane: sandbox-agents\n  public: sandbox-agents\n  tests: lab-infra-amd64-ci-general\n"


class Choose(unittest.TestCase):
    def test_a_private_repository_names_its_pool(self):
        self.assertEqual(tests_runner.choose(BUSINESS, True, "refs/pull/234/merge")[0], "lab-infra-amd64-ci-general")

    def test_otherwise_no_answer_and_the_workflow_s_runner(self):
        for text, private, ref in ((BUSINESS, False, "refs/heads/main"),                       # public: GitHub's
                                   (BUSINESS, True, "refs/heads/merge-queue/main/pr-1"),      # the merge line's own
                                   (BUSINESS, True, "refs/heads/gh-readonly-queue/main/pr-1-abc"),   # GitHub's merge queue
                                   (None, True, "refs/heads/main"),                           # no file
                                   ("runners:\n  lane: x\n  public: x\n", True, "refs/heads/main"),   # not named
                                   ("runners:\n  tests: bad label; rm -rf /\n", True, "refs/heads/main"),
                                   ("runners:\n  tests: [a, b]\n", True, "refs/heads/main"),
                                   ("runners: [\n", True, "refs/heads/main")):                # unreadable
            with self.subTest(text=text, private=private, ref=ref):
                label, why = tests_runner.choose(text, private, ref)
                self.assertEqual(label, "")
                self.assertIn("runner", why)

    def test_it_prints_one_output_line_and_never_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "business.yml")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(BUSINESS)
            for private, want in (("true", "runner=lab-infra-amd64-ci-general\n"), ("false", "runner=\n")):
                with self.subTest(private=private), unittest.mock.patch.dict(os.environ, {"PRIVATE_REPOSITORY": private, "GITHUB_REF": "refs/heads/main"}), \
                        contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(tests_runner.main(path), 0)
                self.assertEqual(out.getvalue(), want)
            self.assertEqual(tests_runner.choose(BUSINESS, True, "refs/heads/main", "merge_group")[0], "")
            with open(os.path.join(tmp, "bytes.yml"), "wb") as handle:
                handle.write(b"runners:\n  tests: \xff\xfe\n")
            for name in ("missing.yml", "bytes.yml"):
                with self.subTest(name=name), contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(tests_runner.main(os.path.join(tmp, name)), 0)
                self.assertEqual(out.getvalue(), "runner=\n")


class Config(unittest.TestCase):
    def test_business_yml_takes_a_runner_label_and_nothing_else(self):
        lane = "runners:\n  lane: acme-lab\n  public: ubuntu-latest\n"
        self.assertIn(lane, fx.BUSINESS)
        cfg = config.parse(fx.BUSINESS.replace(lane, lane + "  tests: lab-infra-amd64-ci-general\n", 1))
        self.assertEqual(cfg.lane, "acme-lab")
        for bad in ('"no spaces allowed"', "[a, b]"):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.parse(fx.BUSINESS.replace(lane, lane + f"  tests: {bad}\n", 1))


if __name__ == "__main__":
    unittest.main()
