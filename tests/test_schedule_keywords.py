"""Schedule is built by keyword only (agentlib/schedules.py): a field added
anywhere in it can no longer shift the arguments after it, as one added in
the middle did on 2 Dec 2026 when `parse` passed about 45 of them in order."""

from __future__ import annotations

import dataclasses
import unittest

import fake_github  # noqa: F401  (puts scripts/ on the path)
from agentlib import schedules

JOB = "---\nname: Funnel doctor\nwhen: daily 08:00,16:00\ntools: [github-read]\nmay_file: 1\nfile_to: tracker\n---\nCompare with your last runs.\n"


class KeywordOnly(unittest.TestCase):
    def test_a_positional_call_fails_at_once(self):
        with self.assertRaises(TypeError):
            schedules.Schedule("funnel-doctor", "Funnel doctor")  # the point of the test

    def test_every_field_is_keyword_only(self):
        self.assertTrue(all(field.kw_only for field in dataclasses.fields(schedules.Schedule)))

    def test_parse_puts_each_value_in_its_own_field(self):
        job = schedules.parse("funnel-doctor", JOB)
        self.assertEqual((job.id, job.name, job.when, job.tools, job.may_file, job.file_to, job.prompt.strip()),
                         ("funnel-doctor", "Funnel doctor", "daily 08:00,16:00", ("github-read",), 1, "tracker", "Compare with your last runs."))
        self.assertEqual(len(job.times), 2)


if __name__ == "__main__":
    unittest.main()
