"""Changes to existing tracker items from a call (callchanges.py; docs/desk.md,
"Changing items in the call"): a desk's grant changes an item of the
company's Plane or Linear at once, with the words it came from on the item,
and undoes it; the phase and the basis hold each other; any other grant, a
note before the call that tries to change a field, or a change without its
words is refused. Plane and Linear are fakes that answer as their APIs do."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import callchanges  # noqa: E402
import callchanges_fakes as fakes  # noqa: E402
import test_broker  # noqa: E402
from test_session_grant import ANCHOR, SessionCase  # noqa: E402

DURING = {"ref": "ACME-7", "phase": "during", "date": "2026-12-10", "basis": "clear", "said_by": "Sam", "quote": "Nick owns the DM check, due Friday",
          "line": "L0042"}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


def body(key, **change):
    return json.dumps({"key": key, "change": change}).encode()


class Shapes(unittest.TestCase):
    def test_the_phase_and_the_basis_hold_each_other(self):
        self.assertEqual(callchanges.parse_change(body("c1", **DURING, owner="Nick"))[1]["owner"], "Nick")
        self.assertEqual(callchanges.parse_change(body("c1", ref="ACME-7", phase="before", date="2026-12-10", basis="agenda"))[1]["basis"], "agenda")
        for bad in (dict(DURING, basis="agenda"),                                   # an agenda note is for before the call
                    dict(DURING, phase="before", state="done"),                    # before the call: no field, whatever the basis
                    {"ref": "ACME-7", "phase": "before", "date": "2026-12-10", "basis": "agenda", "state": "done"},
                    {k: v for k, v in DURING.items() if k != "quote"},             # a change without its words
                    dict(DURING, basis="confirmed"),                               # confirmed by nobody
                    {"ref": "ACME-7", "phase": "after", "date": "2026-12-10", "basis": "call", "due": "2026-12-12"},
                    dict(DURING, ref="acme-7"), dict(DURING, due="Friday"), dict(DURING, line="42"), dict(DURING, link="http://x"),
                    dict(DURING, extra=1)):
            self.assertIsNone(callchanges.parse_change(body("c1", **bad)), bad)
        self.assertEqual(callchanges.parse_change(json.dumps({"key": "u1", "undo": "chg_0123456789abcdef"}).encode())[1],
                         {"undo": "chg_0123456789abcdef"})
        self.assertIsNone(callchanges.parse_change(json.dumps({"key": "u1", "undo": "chg_x"}).encode()))

    def test_the_comment_is_written_by_code(self):
        text = callchanges.comment_text(dict(DURING, confirmed_by="Nick", link="https://example.org/call"),
                                        {"state": {"id": "s", "name": "Done"}, "owner": {"id": "n", "name": "Nick"}, "due": "2026-12-12"},
                                        "chg_0123456789abcdef")
        self.assertEqual(text.splitlines(), [
            "In the founders' call of 2026-12-10: state: Done; owner: Nick; due: 2026-12-12.",
            'Sam said: "Nick owns the DM check, due Friday" (line 42 of its record).',
            "Confirmed in the call by Nick.", "The call: https://example.org/call",
            "Change chg_0123456789abcdef. VECTOR's desk can undo it."])


class Trackers(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.now = 1_796_000_000.0
        found, self.plane, self.linear = fakes.trackers(self.dir.name)
        self.path = os.path.join(self.dir.name, "call-changes.json")
        self.changes = callchanges.CallChanges(found, self.path, clock=lambda: self.now)

    def test_plane_an_item_changed_with_its_words_and_undone(self):
        status, answer, _ = self.changes.handle("example", "7100001.1", body("c1", **DURING, state="done", owner="Nick", due="2026-12-12"))
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["status"], answer["tracker"], answer["did"]), ("changed", "plane", ["state: Done", "owner: Nick", "due: 2026-12-12"]))
        self.assertEqual((self.plane.item["state"], self.plane.item["assignees"], self.plane.item["target_date"]), (fakes.DONE, [fakes.NICK], "2026-12-12"))
        [comment] = self.plane.comments.values()
        self.assertIn("Sam said: &quot;Nick owns" if "&quot;" in comment["comment_html"] else 'Sam said: "Nick owns', comment["comment_html"])
        self.assertEqual(comment["external_source"], "ghosts")
        # The same key and body: the same answer, nothing done twice; another body under it: a conflict.
        self.assertEqual(self.changes.handle("example", "7100001.1", body("c1", **DURING, state="done", owner="Nick", due="2026-12-12"))[:2],
                         (200, answer))
        self.assertEqual(self.changes.handle("example", "7100001.1", body("c1", **DURING, state="cancelled"))[0], 409)
        self.assertEqual(len(self.plane.comments), 1)
        # Kept beside the broker's state, and found again after a restart.
        again = callchanges.CallChanges(self.changes.trackers, self.path, clock=lambda: self.now)
        status, undone, _ = again.handle("example", "7100002.1", json.dumps({"key": "u1", "undo": answer["change"]}).encode())
        self.assertEqual((status, undone["restored"], undone["kept"]), (200, ["due", "owners", "state"], []))
        self.assertEqual((self.plane.item["state"], self.plane.item["assignees"], self.plane.item["target_date"]), (fakes.TODO, [], None))
        self.assertTrue(any(c["comment_html"].startswith("<p>Undone: change") for c in self.plane.comments.values()))
        self.assertEqual(again.handle("example", "7100002.1", json.dumps({"key": "u2", "undo": answer["change"]}).encode())[1]["status"],
                         "undone_before")

    def test_an_undo_leaves_what_a_person_changed_since(self):
        _, answer, _ = self.changes.handle("example", "r.1", body("c1", **DURING, state="done", owner="Nick"))
        self.plane.item["assignees"] = [fakes.SAM]          # Sam took it over by hand after the call
        _, undone, _ = self.changes.handle("example", "r.1", json.dumps({"key": "u1", "undo": answer["change"]}).encode())
        self.assertEqual((undone["restored"], undone["kept"]), (["state"], ["owner"]))
        self.assertEqual((self.plane.item["state"], self.plane.item["assignees"]), (fakes.TODO, [fakes.SAM]))

    def test_linear_an_issue_changed_and_undone(self):
        status, answer, _ = self.changes.handle("example", "r.1", body("c1", **dict(DURING, ref="ENG-3"), state="done", owner="Sam", due="2026-12-20"))
        self.assertEqual((status, answer["tracker"]), (200, "linear"), answer)
        self.assertEqual(self.linear.issue, {"state": fakes.L_DONE, "assignee": fakes.L_SAM, "dueDate": "2026-12-20"})
        [text] = self.linear.comments.values()
        self.assertIn("Nick owns the DM check", text)
        status, undone, _ = self.changes.handle("example", "r.1", json.dumps({"key": "u1", "undo": answer["change"]}).encode())
        self.assertEqual(status, 200)
        self.assertEqual(self.linear.issue, {"state": fakes.L_TODO, "assignee": None, "dueDate": None})

    def test_a_note_before_the_call_and_its_undo_takes_it_off(self):
        status, answer, _ = self.changes.handle("example", "r.1", body("c1", ref="ACME-7", phase="before", date="2026-12-10", basis="agenda"))
        self.assertEqual((status, answer["status"], answer["did"]), (200, "noted", ["note"]))
        self.assertEqual(self.plane.item["state"], fakes.TODO, "a note changes nothing")
        [comment] = self.plane.comments.values()
        self.assertIn("On the agenda for the founders&#x27; call" if "&#x27;" in comment["comment_html"] else "On the agenda for the founders' call",
                      comment["comment_html"])
        self.changes.handle("example", "r.1", json.dumps({"key": "u1", "undo": answer["change"]}).encode())
        self.assertEqual(self.plane.comments, {}, "the note is taken off")

    def test_refusals(self):
        self.assertEqual(self.changes.handle("example", "r.1", body("c1", **dict(DURING, ref="NOPE-1"), state="done"))[0], 404)
        self.assertEqual(self.changes.handle("example", "r.1", body("c2", **DURING, owner="Pat"))[0], 422, "not one of the company's people")
        self.assertEqual(self.changes.handle("example", "r.1", body("c3", **DURING, state="Shipped to the moon"))[0], 422)
        self.assertEqual(self.changes.handle("example", "r.1", body("c4", **DURING, owner="Sam"))[1]["did"], ["owner: Sam"],
                         "the person, never the ghosts' account of the same name")
        self.assertEqual(self.changes.handle("other", "r.1", json.dumps({"key": "u1", "undo": "chg_0123456789abcdef"}).encode())[0], 404)
        for n in range(callchanges.MAX_PER_RUN):
            self.changes.ledger[f"chg_{n:016x}"] = {"business": "example", "run": "r.2", "at": self.now}
        self.assertEqual(self.changes.handle("example", "r.2", body("c1", **DURING, state="done"))[0], 429)


class Route(SessionCase):
    def setUp(self):
        super().setUp()
        found, self.plane, _ = fakes.trackers(os.path.join(self.dir.name, "trackers"))
        self.port.changes = callchanges.CallChanges(found)

    def grant_for(self, purpose):
        return self.broker.ghost_sessions.grants.issue("example", "7100001", "1", ANCHOR, self.now + 3600, self.now, purpose=purpose)

    def test_a_desks_grant_only_and_the_words_never_logged(self):
        status, answer = self.call("POST", "/v1/session/change", self.grant_for("desk"), {"key": "c1", "change": dict(DURING, state="done")})
        self.assertEqual((status, answer["status"]), (200, "changed"), answer)
        self.assertNotIn("Nick owns", json.dumps(self.lines), "the words are never logged")
        self.assertEqual(self.call("POST", "/v1/session/change", self.grant_for("author"), {"key": "c1", "change": DURING})[0], 404)
        self.assertEqual(self.call("POST", "/v1/session/change", self.grant_for("desk"), {"key": "c2", "change": {"ref": "ACME-7"}})[0], 400)


if __name__ == "__main__":
    unittest.main()
