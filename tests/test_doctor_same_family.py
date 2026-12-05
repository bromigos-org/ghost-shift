"""The shift doctor's `same_family` check (docs/how-it-works.md, "Which
model writes"): a merged pull request whose writer and every passing reviewer
are of the same model family is reported, so the system catches that class
of hole, not a person reading code."""

from __future__ import annotations

import unittest

from fake_github import NOW  # noqa: F401  (sets up the import path)

from agentlib import doctor, feed, markers, schedules, verdict


def merged(writer, *passing, pr=31):
    return {"repo": "app", "issue": 7, "pr": pr, "sha": "a" * 40, "merged_at": "2026-12-01T06:00:00Z", "writer": writer,
            "passing": [{"engine": engine, "model": model} for engine, model in passing], "url": f"https://example.test/app/pull/{pr}"}


FAMILIES = {"hive": "lab", "gpt-6.2-sol": "gpt", "gpt-5.6-sol": "gpt"}


def found(*items, families=FAMILIES):
    return [f.key for f in doctor.check_same_family({"control_repo": "control", "same_family": {"merged": list(items), "model_families": families}})]


class SameFamily(unittest.TestCase):
    def test_a_gpt_change_merged_on_a_gpt_gate_alone_is_reported(self):
        self.assertEqual(found(merged("gpt", ("gate", "gpt-6.2-sol"))), ["same_family:app#31"])

    def test_another_family_passing_it_is_enough(self):
        self.assertEqual(found(merged("gpt", ("gate", "gpt-6.2-sol"), ("second", ""))), [], "Claude passed it too")
        self.assertEqual(found(merged("gpt", ("gate", "hive"))), [], "the lab's model")
        self.assertEqual(found(merged("claude", ("gate", "gpt-6.2-sol"))), [], "a Claude change, GPT's gate")

    def test_the_lab_is_a_third_family(self):
        """A change the lab's model wrote: its own model alone is the same
        family; GPT's gate or Claude's review is another."""
        self.assertEqual(found(merged("lab", ("gate", "hive"))), ["same_family:app#31"])
        self.assertEqual(found(merged("lab", ("gate", "gpt-6.2-sol"))), [])
        self.assertEqual(found(merged("lab", ("gate", "hive"), ("second", ""))), [])
        # A model the business's map does not name counts as the writer's own.
        self.assertEqual(found(merged("gpt", ("gate", "hive")), families={}), ["same_family:app#31"], "unknown: fail closed")
        self.assertEqual(found(merged("lab", ("gate", "some-new-model"))), ["same_family:app#31"])

    def test_it_fails_closed(self):
        self.assertEqual(found(merged("gpt", ("gate", ""))), ["same_family:app#31"], "a gate line that names no model cannot be shown to differ")
        self.assertEqual(found(merged("claude")), ["same_family:app#31"], "merged with no passing review of its commit")

    def test_gateway_second_uses_its_named_model_and_gate_receipt(self):
        item = merged("gpt", ("second", "gpt-6.2-sol"))
        self.assertEqual(found(item), ["same_family:app#31"])
        item["passing"][0]["gate_model"] = "hive"
        self.assertEqual(found(item), [])
        item["passing"][0]["gate_model"] = "unknown-model"
        self.assertEqual(found(item), ["same_family:app#31"])

    def test_it_is_a_registered_check_that_files_in_the_control_repository(self):
        self.assertIn(("same_family", doctor.check_same_family), doctor.CHECKS)
        self.assertIn("same_family", schedules.DOCTOR_CHECKS)
        self.assertIn("same_family", doctor.CONTROL_REPO_CHECKS)
        (finding,) = doctor.check_same_family({"control_repo": "control", "same_family": {"merged": [merged("gpt", ("gate", "gpt-6.2-sol"))]}})
        self.assertEqual((finding.action, finding.repo, finding.severity), ("ticket", "control", "block"))


class TheLedgerNamesTheGatesModel(unittest.TestCase):
    def test_the_model_goes_into_the_line_and_back(self):
        result = verdict.evaluate('{"verdict":"approve","risk":"low","reasons":["ok"],"reviewed_paths":[],"omitted_paths":[],"complete":true}', changed=[])
        body = verdict.render_ledger_comment(result, "app", 7, "a" * 40, "gate", model="gpt-6.2-sol")
        (entry,) = markers.ledger_entries([{"body": body, "user": {"login": "github-actions[bot]"}, "created_at": "2026-12-01T06:00:00Z"}], "github-actions[bot]")
        self.assertEqual((entry.engine, entry.model), ("gate", "gpt-6.2-sol"))
        self.assertNotIn("model=", verdict.render_ledger_comment(result, "app", 7, "a" * 40, "gate", model="not one word"))

    def test_the_recent_row_names_it_truthfully(self):
        class Cfg:
            review_prefilter_model = "hive"
        self.assertEqual(feed.reviewer_words(Cfg, "gate", "gpt-6.2-sol"), "the review model (GPT)")
        self.assertEqual(feed.reviewer_words(Cfg, "gate", "hive"), "the lab's model")
        self.assertEqual(feed.reviewer_words(Cfg, "gate", ""), "the gate reviewer", "an older line names no model")
        self.assertEqual(feed.reviewer_words(Cfg, "second", ""), "the Claude reviewer")
        self.assertEqual(feed.reviewer_words(Cfg, "second", "gpt-6.2-sol"), "the review model (GPT)")


if __name__ == "__main__":
    unittest.main()
