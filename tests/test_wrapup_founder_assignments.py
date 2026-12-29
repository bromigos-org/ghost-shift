"""Replay cited call lines through the real wrap-up parser and renderer."""

import json
import unittest

from test_wrapup import wrapup


class FounderAssignments(unittest.TestCase):
    def replay(self, quote, owner, founders=("Casey",)):
        record = {"date": "2026-12-19", "title": "Founders call", "text": quote, "founders": founders}
        item = {"type": "action", "title": "Update the release notes", "line": 1, "quote": quote, "owner": owner}
        answer = "Part 1:\n```json\n" + json.dumps({"items": [item]}) + "\n```"
        built = wrapup.build(answer, quote, set())
        rows = wrapup.placement(record, built, [])
        return rows[0], wrapup.render(record, built, []).split("## Where each ask went", 1)[1]

    def test_affirmative_assignment_names_the_founder(self):
        for owner in (None, "Casey will take this"):
            with self.subTest(owner=owner):
                row, section = self.replay("Casey will take this.", owner)
                self.assertEqual((row["state"], row.get("founder")), ("founder", "Casey"))
                self.assertIn("[founder: Casey]", section)

    def test_assignment_shaped_owner_must_match_the_cited_assignment(self):
        # Keep the extracted owner fixed while varying what the call actually says.
        owner = "Casey will take this"
        for quote, expected in (
            ("Casey will take this.", ("founder", "Casey")),
            ("Morgan will take this.", ("unplaced", None)),
        ):
            with self.subTest(quote=quote):
                row, _ = self.replay(quote, owner, founders=("Casey", "Morgan"))
                self.assertEqual((row["state"], row.get("founder")), expected)

    def test_assignment_requires_transcript_evidence_when_extracted_owner_is_null(self):
        # Replay an input to wrapup.parse_answer with no owner in the answer.
        # The transcript and the answer are separate inputs to wrapup.build.
        answer = """Part 1:
```json
{"items": [{"type": "action", "title": "Update the release notes",
            "line": 1, "quote": "Casey will take this.", "owner": null}]}
```"""
        record = {"date": "2026-12-19", "title": "Founders call", "founders": ["Casey"]}
        for transcript, expected in (
            ("The release notes need an update.\nCasey will take this.", [(2, "founder", "Casey")]),
            ("The release notes need an update.\nCasey will not take this.", []),
        ):
            with self.subTest(transcript=transcript):
                built = wrapup.build(answer, transcript, set())
                rows = wrapup.placement(dict(record, text=transcript), built, [])
                self.assertEqual([(row["line"], row["state"], row.get("founder")) for row in rows], expected)

    def test_refusal_leaves_the_ask_unplaced(self):
        for quote in (
            "Casey will not take this",
            "Casey won't take this",
            "Casey won\u2019t take this",
            "The release notes need an update. Casey will not take this.",
        ):
            with self.subTest(quote=quote):
                row, section = self.replay(quote, "Casey")
                self.assertEqual(row["state"], "unplaced")
                self.assertIn("[unplaced:", section)
                self.assertNotIn("[founder:", section)

    def test_assignment_to_a_guest_stays_unplaced(self):
        row, _ = self.replay("Casey will take this", None, founders=("Morgan",))
        self.assertEqual(row["state"], "unplaced")

    def test_question_stays_unplaced(self):
        row, _ = self.replay("Casey will take this?", None)
        self.assertEqual(row["state"], "unplaced")

    def test_assignment_to_two_founders_stays_unplaced(self):
        row, _ = self.replay("Casey and Morgan will take this", None, founders=("Casey", "Morgan"))
        self.assertEqual(row["state"], "unplaced")
