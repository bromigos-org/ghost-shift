"""A call's notes are the owners', whichever account holds them: the wrap-up
reads them, no list or search names them, and an opening outside it is
logged (docs/google.md, "Call notes").

    python3 -m unittest discover -s broker/tests -p test_call_notes.py
"""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import google_desk as gd  # noqa: E402
import seatreads as SR  # noqa: E402
import secretpaths  # noqa: E402
import test_closed_folders as C  # noqa: E402  (its stand-in Drive; not its tests again)
from test_closed_folders import NROOT, PLAN, TEAM  # noqa: E402

NOTES, OURS = "1NicksCallNotes000001", "1AdminsCallNotes00001"
TITLE = "Founders call - 2026/12/14 09:59 HST - Notes by Gemini"


class Notes(unittest.TestCase):
    def setUp(self):
        C.Closed.setUp(self)
        self.tree.update({NOTES: (TITLE, gd.GOOGLE_DOC, NROOT), OURS: ("Team sync - Notes by Gemini", gd.GOOGLE_DOC, TEAM)})
        self.nick.sees |= {NOTES}
        self.admin.sees |= {NOTES, OURS}          # his notes, shared with the company's account
        row = self.admin.row
        self.admin.row = lambda f: {**row(f), **({"owners": [{"emailAddress": "admin@example.com"}]} if f == OURS else {})}
        self.lines = []
        self.reader = SR.SeatReader(self.desk, None, ["example"], log=lambda **f: self.lines.append(f))

    def test_no_list_or_search_names_one(self):
        for accounts in (("default",), ("nick",), self.both):
            for args in ({}, {"name": "Notes by Gemini"}, {"words": "decisions"}):
                found = {f["id"] for f in self.desk.read("example", "files", args, accounts)["files"]}
                self.assertFalse({NOTES, OURS} & found, (accounts, args))
        said = str(self.reader.answer("example", "documents", {"name": "Notes"}))
        self.assertFalse([t for t in ("Founders call", "Team sync") if t in said], "a call in the shared account nobody can attribute too")

    def test_the_index_never_has_one_where_every_member_looks(self):
        index = {a: {f["id"] for f in self.desk.recent("example", a, "2026-01-01T00:00:00Z")} for a in self.both}
        self.assertNotIn(NOTES, index["default"], "a founder's own is listed by the founder's account")
        # The company account's goes on to the store, which keeps it for owners; one that can't is not sent it
        # (test_documents_reporter.py, test_a_calls_notes_go_only_to_a_store_that_keeps_them_for_owners).
        self.assertIn(OURS, index["default"])
        self.assertIn(NOTES, index["nick"])

    def test_opening_one_by_its_id_works_and_is_logged_without_its_title(self):
        said = self.reader.answer("example", "document", {"file_id": NOTES})
        self.assertEqual(said["status"], "ok")
        self.assertNotIn("call_note", said["data"])
        self.assertEqual([(l["event"], l["by"], l["op"], l["id"]) for l in self.lines], [("call_notes", "coordinator", "document", NOTES)])
        self.assertNotIn("Founders call", str(self.lines))
        self.reader.answer("example", "document", {"file_id": PLAN})
        self.assertEqual(len(self.lines), 1, "nothing is said of any other file")
        self.reader.answer("example", "document", {"file_id": OURS})
        self.assertEqual(self.lines[-1]["account"], "default")
        self.tree[OURS] = ("Team sync decisions", gd.GOOGLE_DOC, TEAM)
        self.reader.answer("example", "document", {"file_id": OURS})
        self.assertEqual(len(self.lines), 2, "a founder opened it up by giving it a name of its own")

    def test_no_list_names_a_folder_after_a_call(self):
        one, series = "1CallFolder0000000001", "1SeriesFolder00000001"
        self.tree.update({one: ("Founders call - 2026/11/29 13:06 HST", gd.FOLDER, NROOT), series: ("Founders call (recurring)", gd.FOLDER, NROOT)})
        self.nick.sees |= {one, series}
        for args in ({}, {"name": "Founders call"}):
            self.assertFalse({one, series} & {f["id"] for f in self.desk.read("example", "files", args, self.both)["files"]}, args)
        self.assertIn(TEAM, {f["id"] for f in self.desk.read("example", "files", {}, self.both)["files"]}, "other folders are listed")

    def test_no_copy_move_or_share(self):
        for n, (act, more) in enumerate((("file_copy", {"name": "x"}), ("file_move", {"folder": TEAM}), ("share", {"type": "user", "role": "reader", "email": "a@example.com"}))):
            with self.assertRaises(gd.Refusal) as no:
                self.desk.act("example", act, {"file_id": NOTES, "account": "nick", **more}, f"k{n}", "run-1", self.both)
            self.assertEqual(no.exception.why, gd.CALL_NOTE_REFUSAL)

    def test_what_is_logged_of_a_call(self):
        call = {"ref": "rec-29", "account": "nick", "title": TITLE}
        self.assertEqual(gd.call_note_opened("meeting", {"meeting": call}), {"account": "nick", "id": "rec-29"})
        self.assertEqual(gd.call_note_opened("meeting", {"meeting": {**call, "account": "default"}})["account"], "default")
        self.assertIsNone(gd.call_note_opened("meeting", {"meeting": None}))

    def test_the_names(self):
        for name in (TITLE, "Founders call - Transcript", "Notes - Founders Command Center", "Weekly - 2026/12/14 - Recording", "Weekly - 2026/12/14 - Chat"):
            self.assertTrue(secretpaths.call_note(name), name)
        for name in ("Release notes", "Chat app design", "Recording studio budget", "Plan", None):
            self.assertFalse(secretpaths.call_note(name), name)

        for name in ("Founders call - 2026/11/29 13:06 HST", "Walkthrough - 2026/11/09 21:59 UTC", "Sync - 2026/11/09 9:05 GMT+2", "Founders call (recurring)"):
            self.assertTrue(secretpaths.call_folder(name), name)
        for name in ("Meet Recordings", "Invoices 2026/11", "Claude conversations", "Recurring invoices", "Budget - 2026", None):
            self.assertFalse(secretpaths.call_folder(name), name)


if __name__ == "__main__":
    unittest.main()
