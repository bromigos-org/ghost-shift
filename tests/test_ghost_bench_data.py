"""ghost-bench's packaged tickets (docs/ghost-bench.md, "The packaged tickets"):
every case list in ghost_bench/data/ loads through the replay engine's own
loader, holds 30 to 100 cases, and each case is a closed agents ticket with
its text, its starting commit and checks that run the tests its merge added.

It lives in tests/ so CI's unit-test suites run it (they do not run ghost_bench/tests).

Run: python3 -m unittest discover -s tests -p test_ghost_bench_data.py
"""

from __future__ import annotations

import contextlib
import glob
import io
import json
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

# ghost_bench/ is not an engine directory (scripts/engine.py ENGINE_DIRS): a copy of the engine for
# another business (tests/make_copy.py) carries tests/ without it, and without this business's tickets.
if not os.path.isdir(os.path.join(ROOT, "ghost_bench", "data")):
    raise unittest.SkipTest("no ghost_bench/ here (the suite as a copy)")

from ghost_bench import cases as cases_mod  # noqa: E402
from ghost_bench.__main__ import main  # noqa: E402

DATA = os.path.join(ROOT, "ghost_bench", "data")
SHA = re.compile(r"[0-9a-f]{40}")
CHECK = re.compile(r"git checkout ([0-9a-f]{40}) -- ((?:tests/\S+ )+)&& python3 -m unittest discover -s tests -p (test_\w+\.py)")


class PackagedTickets(unittest.TestCase):
    def setUp(self):
        self.files = sorted(glob.glob(os.path.join(DATA, "*.json")))

    def test_each_list_loads_with_30_to_100_cases(self):
        self.assertTrue(self.files, "ghost_bench/data/ holds no case list")
        for path in self.files:
            with self.subTest(path=os.path.basename(path)):
                loaded = cases_mod.load(path)
                self.assertGreaterEqual(len(loaded), 30)
                self.assertLessEqual(len(loaded), 100)

    def test_each_case_is_a_closed_ticket_with_its_text_and_expected_outcome(self):
        for path in self.files:
            with open(path, encoding="utf-8") as handle:
                raw = json.load(handle)["cases"]
            loaded = {c["id"]: c for c in cases_mod.load(path)}
            merges = set()
            for case in raw:
                with self.subTest(case=case["id"]):
                    self.assertEqual(case["id"], f"agents#{case['issue']}")
                    self.assertIn(case["id"], loaded)
                    self.assertTrue(case["title"].strip())
                    self.assertGreater(len(case["body"].strip()), 200, "the ticket's own text, not a stub")
                    self.assertIsInstance(case["pr"], int)
                    self.assertTrue(SHA.fullmatch(case["merged"]))
                    self.assertNotEqual(case["merged"], case["base"])
                    self.assertNotIn(case["merged"], merges, "one merge, one case")
                    merges.add(case["merged"])
                    self.assertTrue(loaded[case["id"]]["checks"], "a case with no check cannot be judged")
                    for row in loaded[case["id"]]["checks"]:
                        found = CHECK.fullmatch(row["check"])
                        self.assertIsNotNone(found, row["check"])
                        self.assertEqual(found.group(1), case["merged"], "the tests come from the ticket's own merge")
                        self.assertIn(f"tests/{found.group(3)}", found.group(2).split(), "the test it runs is one it put back")
                        self.assertEqual(row["pass"], "exit 0")

    def test_no_ticket_text_holds_a_lab_host(self):
        # The pattern tests/test_workflows.py test_no_addresses_or_tokens_in_the_repository refuses in any file:
        # a ticket filed from Plane links the lab tracker's private host, which must not be packaged with it.
        host = re.compile(r"\b[a-z0-9-]+\.(?:lab-infra\.local|lan|internal)\b")
        for path in self.files:
            with open(path, encoding="utf-8") as handle:
                raw = json.load(handle)["cases"]
            for case in raw:
                with self.subTest(case=case["id"]):
                    self.assertIsNone(host.search(case["title"] + "\n" + case["body"]))

    def test_the_cli_reads_the_list_and_never_passes_a_case_with_no_attempt(self):
        attempts = os.path.join(ROOT, "ghost_bench", "fixtures", "mock-attempts.json")
        for path in self.files:
            with self.subTest(path=os.path.basename(path)):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                    code = main(["run", "--cases", path, "--mock", attempts])
                self.assertEqual(code, 1)
                total = len(cases_mod.load(path))
                self.assertIn(f"{total} cases: 0 passed, 0 failed, 0 not judged, {total} errors", out.getvalue())


if __name__ == "__main__":
    unittest.main()
