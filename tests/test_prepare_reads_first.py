"""A work run's prepare step reads this repository on the App's token first
(2026-12-14: after #3095 it still read 30 to 57 calls a start with the workflow's own
token, `issues/N/comments` 13 and the strict reads' comments by id 6 to 14 among them;
that token is the one the tick's dispatches need, and it hit 0 at 19:53Z). The start
check before it keeps the workflow's own token: no token is minted before it."""

import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def step(text: str, name: str) -> str:
    return text.split(f"      - name: {name}\n", 1)[1].split("\n      - name: ", 1)[0]


class PrepareReadsFirst(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, ".github", "workflows", "work.yml"), encoding="utf-8") as handle:
            self.text = handle.read()

    def test_the_prepare_step_reads_with_the_app_first(self):
        body = step(self.text, "Verify the target, fetch it, build the prompt")
        self.assertIn("          CONTROL_READ_TOKEN: ${{ steps.control-read-token.outputs.token }}\n", body)
        self.assertIn("          CONTROL_READS_FIRST: app\n", body)

    def test_the_start_check_keeps_the_workflows_own_token(self):
        body = step(self.text, "Check that the planner started this run")
        self.assertIn("          CONTROL_TOKEN: ${{ github.token }}\n", body)
        self.assertNotIn("CONTROL_READ", body)


if __name__ == "__main__":
    unittest.main()
