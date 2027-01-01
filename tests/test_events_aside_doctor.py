"""The shift doctor's `events_aside` check: events of a tick's the session store
could not write in time and set aside (docs/sessions.md, "Set aside"). Such an
event is on no screen, so one ticket says so while one waits.

Run: python3 -m unittest discover -s tests
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import doctor  # noqa: E402

GITHUB = {"taken_at": "2026-12-24T21:00:00Z", "control_repo": "example/agents"}
ITEM = {"type": "state.changed", "adapter": "feed", "why": "too_slow", "count": 2, "tries": 4, "since": "2026-12-24T19:01:00Z"}


def lab(**block) -> dict:
    return {"events_aside": {"schema": 1, "waiting": 2, "since": "2026-12-24T19:01:00Z", "items": [ITEM], **block}}


class EventsAside(unittest.TestCase):
    def test_one_ticket_while_one_waits(self):
        (found,) = doctor.check_events_aside(GITHUB, lab())
        self.assertEqual((found.key, found.check, found.severity, found.action, found.lane, found.repo),
                         ("events_aside", "events_aside", "block", "ticket", "lead", "example/agents"))
        self.assertEqual(found.evidence, ["2 events wait, the oldest since 2026-12-24T19:01:00Z",
                                          "2 of kind `state.changed` from `feed`: `too_slow`, up to 4 tries"])
        self.assertIn("## Done when", found.ticket_body)
        (later,) = doctor.check_events_aside(dict(GITHUB, taken_at="2026-12-26T21:00:00Z"), lab(waiting=1))
        self.assertEqual((later.key, later.facts), (found.key, found.facts), "the same ticket, not one a day or one a count")
        self.assertTrue(later.evidence[0].startswith("1 event waits"))

    def test_a_person_s_words_are_said_first_and_a_refusal_after_the_wait_is_said_too(self):
        (found,) = doctor.check_events_aside(GITHUB, lab(persons=1))
        self.assertEqual(found.evidence[1], "1 of them holds a person's words or a question to a person: these first")
        (found,) = doctor.check_events_aside(GITHUB, lab(waiting=0, refused=2, items=[dict(ITEM, why="request_expiry_not_valid")]))
        self.assertTrue(found.evidence[0].startswith("0 events wait and 2 were refused after the wait since yesterday"))
        self.assertIn("`request_expiry_not_valid`", found.evidence[1])

    def test_nothing_waits_or_nobody_can_say(self):
        for said in ({}, None, {"events_aside": None}, lab(waiting=0, items=[]), lab(waiting="2"), lab(waiting=True), lab(schema=2)):
            self.assertEqual(doctor.check_events_aside(GITHUB, said), [], said)

    def test_only_words_in_their_shape_reach_the_ticket(self):
        (found,) = doctor.check_events_aside(GITHUB, lab(items=[dict(ITEM, why="a [link](http://x)", type=None), {"count": "9"}, "x"]))
        self.assertEqual(found.evidence[1:], ["2 of kind `not said` from `feed`: `not said`, up to 4 tries"])


class SearchIndex(unittest.TestCase):
    """`search_index`: the transcript search still waits for its index a day after its migration (sessions/transcripts.py `make_index`)."""

    def test_a_ticket_after_a_day(self):
        for since, taken, count in (("2026-12-24T19:01:00Z", "2026-12-25T18:00:00Z", 0), ("2026-12-24T19:01:00Z", "2026-12-25T20:00:00Z", 1), (None, "2026-12-25T20:00:00Z", 0)):
            found = doctor.check_search_index(dict(GITHUB, taken_at=taken), lab(waiting=0, items=[], search_index_missing_since=since))
            self.assertEqual(len(found), count, (since, taken))
        self.assertEqual((found or doctor.check_search_index(dict(GITHUB, taken_at="2026-12-26T00:00:00Z"), lab(search_index_missing_since="2026-12-24T19:01:00Z")))[0].key, "search_index")
        for said in ({}, None, {"events_aside": None}, lab()):
            self.assertEqual(doctor.check_search_index(GITHUB, said), [], said)

    def test_it_is_registered(self):
        from agentlib import schedules
        self.assertIn("search_index", [name for name, _check in doctor.CHECKS])
        for names in (schedules.DOCTOR_CHECKS, doctor.CONTROL_REPO_CHECKS, doctor.LAB_CHECKS):
            self.assertIn("search_index", names)


if __name__ == "__main__":
    unittest.main()
