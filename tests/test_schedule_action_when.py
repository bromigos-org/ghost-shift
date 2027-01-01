"""A job asked for from the command line carries the owner's own words for
when it runs ("every Monday at 9:00"; lead/scheduling.py `action_edit`).
The tick reads them into the file's time with the Schedules screen's grammar
(agentlib/whenwords.py `parse_words`), and refuses words it cannot read or
would have to guess (agentlib/scheduledraft.py `parse_edit`)."""

import json
import unittest
from datetime import date

import fake_github  # noqa: F401  (puts scripts/ on the path)

from agentlib import scheduledraft

TODAY = date(2026, 11, 27)


def add(when: str) -> str:
    return json.dumps({"schedule_edit": 1, "action": "add", "id": "weekly-digest", "prompt": "Sum up the week's merged work",
                       "set": {"name": "Weekly digest", "when": when, "tools": ["github-read"], "may_file": 0, "model": "local"}})


class WhenInWords(unittest.TestCase):
    def test_words_become_the_files_time(self):
        for words, file in (("every Monday at 9:00", "mon 09:00"), ("weekdays at 7:05 AM", "weekdays 07:05"), ("Mon and Thu at 8:45", "mon,thu 08:45"),
                            ("mon 09:00", "mon 09:00"), ("daily 06:35,10:35", "daily 06:35,10:35")):
            text, job, _notes, model = scheduledraft.make(scheduledraft.parse_edit(add(words)), None, TODAY)
            self.assertIn(f"\nwhen: {file}\n", text, words)
            self.assertEqual((job.when, model), (file, "local"), words)

    def test_words_it_cannot_read_or_would_guess_are_refused(self):
        for words, said in (("someday", "not a time the engine reads"), ("every day", "not a time the engine reads"),
                            ("every 2 hours from 6 to 20", "leaves something to guess (every day)")):
            with self.assertRaises(scheduledraft.DraftError) as caught:
                scheduledraft.make(scheduledraft.parse_edit(add(words)), None, TODAY)
            self.assertEqual(caught.exception.rule, "schedule-invalid", words)
            self.assertIn(said, str(caught.exception), words)

    def test_an_hourly_time_in_words_is_still_no_drafted_job(self):
        with self.assertRaises(scheduledraft.DraftError) as caught:
            scheduledraft.make(scheduledraft.parse_edit(add("hourly :20")), None, TODAY)
        self.assertEqual(caught.exception.rule, "schedule-invalid")
        self.assertIn("hourly", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
