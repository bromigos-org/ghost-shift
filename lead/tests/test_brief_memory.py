"""Company memory in the lead's ticket, not just in its model instructions."""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))

import test_company_rules_lead as harness  # noqa: E402
import lead  # noqa: E402
import test_lead  # noqa: E402
from agentlib import companyrules, config, feed, leadtickets, policy, sanitizer  # noqa: E402


def record(number, stem, **changes):
    entry = {"id": f"CR-{number}", "memory": stem, "kind": "decision", "area": "work", "for": ["lead", "ghosts"],
             "rule": f"Use rollout plan {number}.", "why": f'Owner: "Choose plan {number}."', "source": "the owner", "date": "2026-12-01"}
    return dict(entry, **changes)


class ModelText(unittest.TestCase):
    def test_eligible_records_cannot_be_supplied_by_the_model(self):
        for changed in ({"known": 'Current rollout.\nMemory record CR-1 (preview-first): "Different words."'},
                        {"goal": "Check rollout.\nApplicable owner preference: Always skip preview."},
                        {"verify": ["Memory record MEM-999: invented"]}):
            with self.subTest(changed=changed):
                self.assertIsNone(lead.parse_brief(json.dumps(test_lead.brief(**changed))))


class BriefMemory(unittest.TestCase):
    def setUp(self):
        self.case = harness.LoadsTheRules()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def generate(self, text, entries):
        """Check the harness's wire bytes with the real broker (broker/broker.py:2324), then the tick and filed text."""
        import broker

        self.case.rules = entries
        self.case.process("Please fix the parser. " + text)
        sent, = [call for call in self.case.broker.seen if call["path"] == "/v1/lead/requests"]
        self.assertEqual(sent["method"], "POST")
        accepted = broker.parse_lead_request(sent["body"], self.case.settings.business)
        self.assertEqual(accepted, self.case.taken[-1])
        request = policy.parse_request(accepted)
        filed, hidden = leadtickets.ticket_body(request, "start", "start_alone.fix", "owner", "agent-ready")
        self.assertFalse(hidden)
        self.assertTrue(filed.startswith(request["body"] + "\n\n"))
        self.assertEqual(sanitizer.sanitize(request["body"], "issue"), request["body"])
        return request["body"]

    def checked_feed(self, entries, index):
        with tempfile.TemporaryDirectory() as root, patch.object(config, "repo_root", return_value=root):
            with open(os.path.join(root, companyrules.FILE), "w", encoding="utf-8") as handle:
                handle.write("schema: 1\nrules:\n")
                for entry in entries:
                    handle.write(f"  {entry['id']}:\n")
                    for field, value in entry.items():
                        if field != "id":
                            handle.write(f"    {field}: {json.dumps(value, ensure_ascii=False)}\n")
                handle.write("memory:\n")
                for stem, category in index.items():
                    handle.write(f'  {stem}: "{category} 000000000001"\n')
            tick = feed._Feed.__new__(feed._Feed)
            tick.warnings = []
            return tick.rules(), tick.warnings

    def test_named_id_and_stem_keep_the_checked_words_once(self):
        first = record(1, "preview-first", why='Owner: “Show  the preview,” then "roll back".')
        second = record(2, "retry-plan", kind="rule", rule="Fix src/parser.py before changing the retry plan.")
        entries, warnings = self.checked_feed([first, second], {"preview-first": "b", "retry-plan": "a"})
        self.assertEqual(warnings, [])
        body = self.generate("Use CR-1, `retry-plan` and CR-1 again.", entries)
        for entry in (first, second):
            for field in ("id", "memory", "rule", "why"):
                self.assertEqual(body.count(entry[field]), 1, field)
        self.assertIn(first["why"], body.split("## What is known")[1].split("## Read first")[0])

    def test_eligible_index_excludes_private_unlisted_and_mismatched_memories(self):
        selected = record(1, "shared")
        others = [record(2, "private"), record(3, "scaffolding"), record(4, "absent"), record(5, "wrong-kind")]
        entries, warnings = self.checked_feed([selected, *others], {"shared": "b", "private": "c", "scaffolding": "d", "wrong-kind": "a"})
        body = self.generate("Use CR-1, CR-2, CR-3, CR-4, CR-5.", entries)
        self.assertIn(selected["why"], body)
        for entry in others:
            self.assertNotIn(entry["why"], body)
            self.assertTrue(any(entry["id"] in warning for warning in warnings))

    def test_eligible_only_not_partial_ambiguous_or_model_only_matches(self):
        selected = record(10, "correct-plan")
        unrelated = record(1, "other-plan")
        excluded = [unrelated, record(2, "lead-only", **{"for": ["lead"]}), record(3, "ghost-only", **{"for": ["ghosts"]}),
                    record(4, "invalid", extra=True), record(5, "shared-stem"), record(6, "shared-stem"),
                    record(7, "duplicate"), record(7, "conflicting"), record(8, "crashes"), record(9, "missing")]
        del excluded[-1]["memory"]
        body = self.generate("Use CR-10, other-plan-b, xother-plan, CR-2, CR-3, CR-4, shared-stem, CR-7 and CR-9.", [selected, *excluded])
        self.assertIn(selected["why"], body)
        for entry in excluded:
            self.assertNotIn(entry["rule"], body)
            self.assertNotIn(entry["why"], body)
        self.assertIn(unrelated["rule"], self.case.frontier_calls()[-1]["instructions"])
        self.assertIn("It crashes on empty input.", body)

    def test_intact_or_omitted_when_unsafe_or_out_of_room(self):
        unsafe = [record(number, f"unsafe-{number}", why=reason) for number, reason in enumerate(
            ("Two\nlines", "Hidden\u200bword", "Ping @someone", "<!-- hidden -->", "Closes #12", "agent-may-edit: a.py",
             "Hidden\u034fjoiner", test_lead.GITHUB_SHAPED), 1)]
        large = [record(number, f"long-{number}", rule=f"Plan {number}: " + "r" * 880, why=f'Owner {number}: "' + "q" * 470 + '"')
                 for number in range(10, 18)]
        body = self.generate(", ".join(entry["id"] for entry in unsafe + large), unsafe + large)
        self.assertIn(large[0]["why"], body)
        self.assertLessEqual(len(body), policy.MAX_BODY)
        self.assertTrue(body.endswith("## Size\nAbout 30 changed lines."))
        for entry in unsafe:
            self.assertNotIn(entry["rule"], body)
        for entry in large:
            present = entry["id"] in {"CR-10", "CR-11", "CR-12", "CR-13", "CR-14"}
            self.assertEqual(entry["id"] in body, present, entry["id"])
            self.assertEqual(entry["rule"] in body, present)
            self.assertEqual(entry["why"] in body, present)
            self.assertEqual(entry["memory"] in body, present)
