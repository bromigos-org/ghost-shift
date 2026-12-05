"""A new skill that repeats one already on the default branch: the gate is
told, by name (agentlib/skillrepeats.py; scripts/work.py `check_bundle`)."""

from __future__ import annotations

import unittest

import test_act_and_work as aw
from test_skill_provenance import GOOD

from agentlib import skillrepeats

BODY = ("Read the upload in blocks of sixty four kilobytes and never by lines, because a single line in a log export can be larger than "
        "the memory of the sandbox. Keep a running checksum while reading, and stop with a clear error when the declared size and the "
        "bytes read differ, naming both numbers so the next run can tell a cut upload from a corrupt one.\n")
OTHER = ("Name every new table after the thing one row holds, in the singular, and give each a created_at column in UTC. Migrations go "
         "in numbered files that never change once merged; a wrong migration is fixed by the next one, with a note in both saying why.\n")


class TheMeasure(unittest.TestCase):
    def test_a_copy_with_a_new_heading_still_repeats(self):
        found = skillrepeats.repeats("# Large uploads\n\n" + BODY, {"skills/parse/SKILL.md": "---\nname: Parse\n---\n" + BODY,
                                                                    "skills/tables/SKILL.md": OTHER})
        self.assertEqual(found[0], "skills/parse/SKILL.md")
        self.assertGreaterEqual(found[1], skillrepeats.REPEATS)

    def test_another_subject_or_a_short_text_does_not(self):
        self.assertIsNone(skillrepeats.repeats(OTHER, {"skills/parse/SKILL.md": BODY}))
        self.assertIsNone(skillrepeats.repeats("Read in blocks.", {"skills/parse/SKILL.md": "Read in blocks."}), "too short to judge")
        self.assertEqual(skillrepeats.share(set(), {"a"}), 0.0)


class InTheChecks(aw.WorkBase):
    bundle, check, fresh = aw.CheckBundle.bundle, aw.CheckBundle.check, aw.CheckBundle.fresh

    def setUp(self):
        super().setUp()
        self.remote()
        aw.commit(self.seed, "skills/parse/SKILL.md", GOOD + BODY)
        aw.sh(self.seed, "push", "-q", self.bare, "main")
        self.main = self.remote_sha("main")
        self.counter = 0

    def test_the_repeat_and_what_it_repeats_are_named_for_the_gate(self):
        dest, base, _ = self.fresh()
        aw.agent(dest, "skills/uploads/SKILL.md", GOOD + "Large uploads.\n" + BODY)
        result = self.check(self.bundle(dest, f"{base}..agent/issue-7"), base)
        self.assertTrue(result["ok"], result.get("reason"))
        self.assertEqual((result["skill_repeats"], result["skill_repeated"]), (["skills/uploads/SKILL.md"], ["skills/parse/SKILL.md"]))

    def test_a_skill_on_another_subject_is_not(self):
        dest, base, _ = self.fresh()
        aw.agent(dest, "skills/tables/SKILL.md", GOOD + OTHER)
        result = self.check(self.bundle(dest, f"{base}..agent/issue-7"), base)
        self.assertTrue(result["ok"], result.get("reason"))
        self.assertEqual(result["skill_repeats"], [])


if __name__ == "__main__":
    unittest.main()
