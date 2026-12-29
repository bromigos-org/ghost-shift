"""A Plane work item as the ghost's ticket itself (docs/plane.md, "Starting
from the item"; control#2832): its identity, branch and pull request line,
the task read from the item now with the copy's trust rule, the shadow's
comparison with the copy, and the handoff record on the item.

Run: python3 -m unittest discover -s tests -p test_plane_item.py
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import planeitem, protected, trackers  # noqa: E402

MEMBER = {"id": "11111111-1111-1111-1111-111111111111", "role": 15}
GUEST = {"id": "22222222-2222-2222-2222-222222222222", "role": 5}
BY = {"id": MEMBER["id"], "name": "Nick", "role": 15, "bot": False, "at": "2026-12-12T10:00:00Z"}


def item(text="Fix the parser.\n\nagent-may-edit: src/parser.py", writers=(MEMBER,), **more):
    out = {"id": "33333333-3333-3333-3333-333333333333", "project_id": "44444444-4444-4444-4444-444444444444", "project": "BROMI",
           "ref": "ticket 12", "sequence_id": 12, "name": "Fix the parser", "text": text, "truncated": False, "labels": ["ghost-ready"],
           "state": {"name": "Todo", "group": "unstarted"}, "ready_by": BY, "assignees": [], "assigned_by": None,
           "written_by": [dict(w) for w in writers], "fingerprint": "x"}
    out.update(more)
    return out


class Identity(unittest.TestCase):
    def test_subject_branch_and_the_pull_request_line(self):
        self.assertEqual(planeitem.subject(item()), "plane:ticket 12")
        self.assertEqual(planeitem.branch(item()), "agent/ticket 12")
        self.assertEqual(planeitem.pr_line(item(), "https://plane.example/bromigos/browse/ticket 12/"),
                         "Plane: ticket 12 (https://plane.example/bromigos/browse/ticket 12/)")
        self.assertEqual(planeitem.pr_line(item(), "javascript:x"), "Plane: ticket 12")
        for bad in ("bromi-12", "ticket 0", "BROMI", "ticket 12 x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                planeitem.subject(item(ref=bad))

    def test_a_pull_request_names_one_item(self):
        self.assertEqual(planeitem.ref_of_pr("Fixes the parser.\n\nPlane: ticket 12 (https://plane.example/x)\n"), "ticket 12")
        self.assertEqual(planeitem.ref_of_pr("Plane: ticket 12\r\nPlane: ticket 12"), "ticket 12")
        self.assertEqual(planeitem.ref_of_pr("Plane: ticket 12\nPlane: ticket 13"), "", "two items: none")
        self.assertEqual(planeitem.ref_of_pr("See Plane: ticket 12 for more"), "", "a line of its own")


class TaskFromTheItem(unittest.TestCase):
    def test_a_member_s_item_opens_its_lines(self):
        title, body, task = planeitem.task_of(item())
        self.assertEqual(title, "Fix the parser")
        self.assertIn(protected.OPT_IN, body)
        self.assertNotIn("Filed for a ghost", body, "no copy's footer: the item is the task")
        self.assertEqual(task.opened, ("src/parser.py",))
        self.assertIn("body:plane:33333333-3333-3333-3333-333333333333", task.sources)

    def test_a_guest_s_words_open_nothing(self):
        _title, body, task = planeitem.task_of(item(writers=(MEMBER, GUEST)))
        self.assertEqual(task.opened, ())
        self.assertNotIn(protected.OPT_IN, body, "taken apart, as in every issue the bot files")
        _title, _body, task = planeitem.task_of(item(), by=dict(BY, role=5))
        self.assertEqual(task.opened, (), "handed over by a guest")
        _title, _body, task = planeitem.task_of(item(written_by=None))
        self.assertEqual(task.opened, (), "who wrote it unknown: no")

    def test_the_fingerprint_follows_the_text_and_its_writers(self):
        first = planeitem.task_of(item())[2].fingerprint
        self.assertEqual(first, planeitem.task_of(item())[2].fingerprint)
        self.assertNotEqual(first, planeitem.task_of(item(text="Fix the parser now."))[2].fingerprint)
        other = dict(MEMBER, id="55555555-5555-5555-5555-555555555555")
        self.assertNotEqual(first, planeitem.task_of(item(writers=(MEMBER, other)))[2].fingerprint, "another writer, another task")


class Shadow(unittest.TestCase):
    def test_the_copy_against_the_item_now(self):
        url = "https://plane.example/bromigos/browse/ticket 12/"
        body, _ = trackers.PLANE.ticket_body(item(), url, True)
        copy = {"number": 7, "body": body}
        self.assertEqual(planeitem.compare_copy(item(), copy, url), "same")
        self.assertEqual(planeitem.compare_copy(item(text="Fix the parser and the lexer."), copy, url), "edited")
        self.assertEqual(planeitem.compare_copy(item(), {"number": 8, "body": "someone's issue"}, url), "other")


class Handoff(unittest.TestCase):
    def record(self, **more):
        args = dict(status="input-required", stop="needs-answer", ghost="builder", attempt=2, branch_name="agent/ticket 12", head="a" * 40,
                    pull="bromigos-org/app#44", next_owner="lead", question_for="lead", done_when="`python3 -m unittest tests/test_parser.py` passes",
                    sections={"Done": "The tokenizer.", "Left": "The error messages.", "Question": "Keep the old error codes?"})
        args.update(more)
        return planeitem.handoff_record(**args)

    def test_written_and_read_back(self):
        text = self.record()
        self.assertTrue(text.startswith("Handoff record (builder, attempt 2)"))
        parsed = planeitem.parse_handoff(text)
        self.assertEqual(parsed["fields"]["Status"], "input-required")
        self.assertEqual(parsed["fields"]["Branch"], "agent/ticket 12")
        self.assertEqual(parsed["fields"]["Question for"], "lead")
        self.assertEqual(parsed["sections"], {"Done": "The tokenizer.", "Left": "The error messages.", "Question": "Keep the old error codes?"})
        self.assertEqual(planeitem.handoff_labels("needs-answer"), ["handoff", "stop:needs-answer"])

    def test_out_of_shape_is_refused_or_left_out(self):
        for bad in ({"status": "done"}, {"stop": "bored"}, {"ghost": "Builder Max"}, {"attempt": 0}, {"head": "not a sha"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.record(**bad)
        self.assertIsNone(planeitem.parse_handoff("A comment.\nStatus: working"))
        forged = self.record().replace("Head: " + "a" * 40, "Head: ; rm -rf /")
        self.assertNotIn("Head", planeitem.parse_handoff(forged)["fields"], "a field out of shape is left out, never guessed")
        with self.assertRaises(ValueError):
            planeitem.handoff_labels("bored")


if __name__ == "__main__":
    unittest.main()
