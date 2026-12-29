"""Who did a run and what it cost (agentlib/runcredit.py; docs/how-it-works.md,
"Who did it and what it cost"). The owner, 2026-12-09: "how do we know
which model, subscription or ghost picks a ticket up?" A run's record said
only "account 4, turns 10, result ...": no ghost, no model per role, no
tokens, and nothing on the Plane or Linear ticket."""

from __future__ import annotations

import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import markers, runcredit

FAMILIES = {"hive": "lab", "qwen3.8-flash-next": "lab", "gpt-6.2-sol": "gpt", "copilot-gpt-6.2-sol": "gpt"}


def review(run, engine, model, tokens=None, repo="agents", issue=2146, verdict="approve"):
    entry = markers.ReviewEntry(repo, issue, "a" * 40, verdict, "low", run=run, engine=engine, model=model, tokens=tokens)
    return entry


def spent(run, account, family, tokens, repo="agents", issue=2146):
    return {"run": run, "account": account, "family": family, "repo": repo, "issue": issue, "tokens": tokens}


class RunCreditTest(unittest.TestCase):
    def test_every_role_with_its_plan_model_and_tokens(self):
        reviews = [review(7, "gate", "copilot-gpt-6.2-sol", {"input": 19539, "output": 698, "cached": 0}),
                   review(7, "second", "gpt-6.2-sol", {"input": 1000, "output": 10, "cached": 400}),
                   review(7, "standins", "hive"),
                   review(7, "tests", "")]
        writer = {"family": "claude", "account": 4, "model": "opus",
                  "tokens": {"input": 80, "output": 20554, "cache_read": 4038857, "cache_write": 113653}}
        roles = runcredit.run_roles(7, [], reviews, writer, FAMILIES)
        self.assertEqual([r["role"] for r in roles], ["Writer", "Gate reviewer", "Reviewer (second)", "Judge (stand-ins)"])
        self.assertEqual(roles[0]["plan"], "Claude, account 4")
        self.assertEqual(roles[0]["tokens"], {"input": 80 + 4038857 + 113653, "cached": 4038857, "output": 20554})
        self.assertEqual(roles[1]["plan"], "Copilot")
        self.assertEqual(roles[2]["plan"], "ChatGPT plan")
        self.assertEqual(roles[3]["plan"], "Lab")
        self.assertIsNone(roles[3]["tokens"])
        text = runcredit.text(runcredit.ghost_words("release", "Governor Voss"), roles, "pull request #2192 (1 commit(s))", None)
        self.assertIn("- Ghost: Release · Governor Voss", text)
        self.assertIn("- Writer: Claude, account 4 · opus · 4,152,590 in (4,038,857 cached) · 20,554 out", text)
        self.assertIn("- Gate reviewer: Copilot · copilot-gpt-6.2-sol · 19,539 in (0 cached) · 698 out", text)
        self.assertIn("- Judge (stand-ins): Lab · hive · tokens not recorded", text)
        self.assertIn("- Outcome: pull request #2192", text)

    def test_gpt_input_already_holds_its_cache_reads_and_the_lab_does_not(self):
        self.assertEqual(runcredit.tokens_of("gpt", {"input": 536082, "output": 2609, "cache_read": 467968}),
                         {"input": 536082, "cached": 467968, "output": 2609})
        self.assertEqual(runcredit.tokens_of("lab", {"input": 125068, "output": 10264, "cache_read": 2893696, "cache_write": 0}),
                         {"input": 125068 + 2893696, "cached": 2893696, "output": 10264})
        self.assertEqual(runcredit.plan_of("lab", None, "qwen3.8-flash-next", FAMILIES), "Lab")

    def test_a_missing_role_says_so_and_never_guesses(self):
        roles = runcredit.run_roles(9, [], [review(9, "checks", "")], None, FAMILIES)
        self.assertEqual(roles, [])
        text = runcredit.text("", roles, "no pull request (the agent stopped without committing anything)", None)
        self.assertIn("- Ghost: not recorded", text)
        self.assertIn("- Writer: tokens not recorded", text)
        self.assertNotIn("This ticket so far", text)

    def test_the_running_total_counts_every_run_once(self):
        lines = [spent(1, 0, "gpt", {"input": 1000, "output": 10, "cache_read": 600}),
                 spent(2, 4, "claude", {"input": 5, "output": 20, "cache_read": 100, "cache_write": 50}),
                 spent(3, 4, "claude", {"input": 1, "output": 1}, issue=1)]
        reviews = [review(1, "gate", "hive", {"input": 300, "output": 3, "cached": 0})]
        this = runcredit.run_roles(5, [], [], {"family": "lab", "model": "qwen3.8-flash-next", "tokens": {"input": 10, "output": 1, "cache_read": 90}}, FAMILIES)
        total = runcredit.ticket_total("agents", 2146, lines, reviews, {5: this, 2: this})
        self.assertEqual(total, {"runs": 3, "input": 1000 + 155 + 300 + 100, "cached": 600 + 100 + 90, "output": 10 + 20 + 3 + 1})
        text = runcredit.text("Builder · Max", this, "merged", total)
        self.assertIn("- This ticket so far: 3 run(s) · 1,555 in (790 cached) · 34 out", text)

    def test_no_address_or_raw_id_is_printed(self):
        writer = {"family": "claude", "account": 2, "model": "opus", "tokens": {"input": 1, "output": 1}}
        roles = runcredit.run_roles(48295264029, [], [review(48295264029, "gate", "gpt-6.2-sol")], writer, FAMILIES)
        text = runcredit.text(runcredit.ghost_words("builder", "Max"), roles, "pull request #12", {"runs": 1, "input": 1, "cached": 0, "output": 1})
        self.assertNotIn("48295264029", text)
        self.assertNotIn("@", text)
        self.assertNotIn("claude_2", text)
        self.assertNotIn("builder", text.replace("Builder", ""))


if __name__ == "__main__":
    unittest.main()
