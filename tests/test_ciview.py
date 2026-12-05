"""What CI on the default branch runs, for the reviewer (agentlib/ciview.py)."""

import unittest

import fake_github  # noqa: F401  (sets up the import path)

from agentlib import ciview

WORKFLOW = """name: ci
on: [push]
env:
  run: not a job
jobs:
  e2e:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - run: pnpm install
      - name: specs
        run: |
          pnpm build
          pnpm exec playwright test e2e/home.spec.ts e2e/cli-phone.spec.ts
  unit:
    steps:
      - run: npx vitest run tests/ "src/**/*.test.ts"
      - run: 'echo done'
"""


class CiView(unittest.TestCase):
    def test_the_commands_of_each_job_in_order(self):
        self.assertEqual(ciview.run_lines(WORKFLOW), [
            ("e2e", "pnpm install"), ("e2e", "pnpm build"), ("e2e", "pnpm exec playwright test e2e/home.spec.ts e2e/cli-phone.spec.ts"),
            ("unit", 'npx vitest run tests/ "src/**/*.test.ts"'), ("unit", "echo done")])

    def test_what_reaches_each_test_file(self):
        lines = ciview.coverage({".github/workflows/ci.yml": WORKFLOW}, ["e2e/cli-phone.spec.ts", "tests/a.test.ts", "src/x/b.test.ts", "e2e/new.spec.ts"])
        self.assertEqual(lines, [
            "e2e/cli-phone.spec.ts: ci.yml / e2e names it",
            "e2e/new.spec.ts: no command of these names it, matches it or runs its directory (CI may still run it through a test runner's own configuration or default directory)",
            "src/x/b.test.ts: ci.yml / unit matches it with a glob",
            "tests/a.test.ts: ci.yml / unit runs a directory that holds it"])

    def test_the_block_is_capped_and_says_so(self):
        many = "jobs:\n" + "".join(f"  job{n}:\n    steps:\n      - run: {'x' * 280} {n}\n" for n in range(60))
        text = ciview.block({".github/workflows/many.yml": many}, [])
        self.assertLessEqual(len(text), ciview.MAX_BLOCK_CHARS)
        self.assertTrue(text.endswith("(cut to fit)"))
        self.assertEqual(ciview.block({".github/workflows/x.yml": "name: x\n"}, []), "(no workflow file of the default branch runs a command)")

    def test_shown_only_when_the_change_has_tests_or_talks_of_ci(self):
        self.assertTrue(ciview.relevant(["tests/a.test.ts"]))
        self.assertTrue(ciview.relevant([], "Done when CI runs the new spec."))
        self.assertTrue(ciview.relevant([], "", "the workflow must pick it up"))
        self.assertFalse(ciview.relevant([], "Order unchanged.", "Specific circumstances."))


if __name__ == "__main__":
    unittest.main()
