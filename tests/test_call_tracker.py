"""The meeting agent keeps existing tracker items true before, during and
after a simulated call, in Plane and in Linear (docs/desk.md, "Changing
items in the call").

The recorded founders' call of test_live_call is played through the desk's
real transcript, passes and board. The broker stand-in answers the desk's
`POST /v1/session/change` with the broker's real change desk
(broker/callchanges.py) over the real PlaneDesk and LinearDesk, whose
transports are fakes that answer as Plane's and Linear's APIs do. So each
change below is the item in the tracker as it would be, the words it came
from on the item, and the undo putting it back. Words not said outright by
one of the company's people, and words about money, change nothing."""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
import test_live_call as tl  # noqa: E402  (first: it puts the desk and the scripts on the path)
import deskd  # noqa: E402

# The broker's modules last on the path, so none of them stands in for one of the desk's or the scripts'.
sys.path += [os.path.join(ROOT, "broker"), os.path.join(ROOT, "broker", "tests")]
import callchanges  # noqa: E402
import callchanges_fakes as fakes  # noqa: E402
from agentlib import desk as desklib, wrapup  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401  (temp folders the module removes when it ends)


class Broker(tl.Broker):
    """The routes of test_live_call's stand-in, and the change route as the
    real broker answers it, for the desk's own run."""

    def __init__(self, changes):
        super().__init__()
        self.changes, self.sent = changes, []

    def __call__(self, grant, method, path, body=None, **kw):
        if path == "/v1/session/change":
            self.sent.append(body)
            status, answer, _reason = self.changes.handle("example", "7100001.1", json.dumps(body).encode())
            return status, json.dumps(answer).encode()
        return super().__call__(grant, method, path, body, **kw)


class BeforeDuringAfter(tl.Case):
    def setUp(self):
        super().setUp()
        self.trackers_dir = mkdtemp()
        found, self.plane, self.linear = fakes.trackers(self.trackers_dir)
        self.broker = Broker(callchanges.CallChanges(found, os.path.join(self.trackers_dir, "call-changes.json"), clock=self.clock))

    def heard(self, words):
        return next(i for i in self.extractor.items.values() if words in i["quote"])

    def test_a_simulated_call(self):
        with mock.patch.object(deskd, "broker_call", side_effect=self.broker):
            # Before: nothing heard yet. A note on each item the agenda raises, in Plane and in Linear; never a field.
            self.assertTrue(self.desk.change({"ref": "ACME-7"})["ok"])
            self.assertTrue(self.desk.change({"ref": "ENG-3"})["ok"])
            self.assertFalse(self.desk.change({"ref": "ACME-7", "state": "done"})["ok"], "before the call a field needs words")
            self.assertIn("<p>On the agenda for the founders' call of 2026-11-30.</p>", next(iter(self.plane.comments.values()))["comment_html"])
            self.assertIn("On the agenda for the founders' call of 2026-11-30.", next(iter(self.linear.comments.values())))
            self.assertEqual((self.plane.item["state"], self.linear.issue["state"]), (fakes.TODO, fakes.L_TODO))

            # During: the call is heard.
            self.play()
            self.assertFalse(self.desk.change({"ref": "ACME-7", "state": "done"})["ok"], "in the call a field rests on an item heard")

            # Sam, one of the company's people, said outright that Nick will call the accountant on Friday: Plane's item gets its owner and date.
            accountant = self.heard("Nick will call the accountant")
            made = self.desk.change({"ref": "ACME-7", "item": accountant["identity"], "owner": "Nick", "due": "2026-12-04", "state": "started"})
            self.assertTrue(made["ok"], made)
            self.assertEqual((self.plane.item["assignees"], self.plane.item["target_date"], self.plane.item["state"]),
                             ([fakes.NICK], "2026-12-04", fakes.DOING))
            words = [c["comment_html"] for c in self.plane.comments.values()][-1]
            self.assertIn("Sam said: \"Nick will call the accountant on Friday.\" (line 6 of its record)", words, "the words it came from")
            self.assertEqual(accountant["ref"], "ACME-7", "the heard item names the item it changed")

            # Sam's decision, said outright: Linear's issue is done, with the decision on it.
            decision = self.heard("trial stays at 14 days")
            made = self.desk.change({"ref": "ENG-3", "item": decision["identity"], "state": "done"})
            self.assertTrue(made["ok"], made)
            self.assertEqual(self.linear.issue["state"], fakes.L_DONE)
            self.assertIn("the trial stays at 14 days", list(self.linear.comments.values())[-1])

            # Not one of the company's people (Pat), and words about money: nothing changes.
            logo = self.heard("new logo")
            refused = self.desk.change({"ref": "ACME-7", "item": logo["identity"], "state": "done"})
            self.assertFalse(refused["ok"])
            self.assertIn("not said outright by one of the company's people", refused["error"])
            invoice = self.heard("pay the invoice")
            refused = self.desk.change({"ref": "ACME-7", "item": invoice["identity"], "state": "done"})
            self.assertFalse(refused["ok"])
            self.assertIn("owner's list", refused["error"])
            self.assertEqual(self.plane.item["state"], fakes.DOING)

            # Someone asks VECTOR to take the Linear change back: the issue is as it was.
            undone = self.desk.change({"undo": self.desk.changes[-1]["change"]})
            self.assertEqual((undone["ok"], undone["restored"]), (True, ["state"]))
            self.assertEqual(self.linear.issue["state"], fakes.L_TODO)

            # After: every item the call touched gets its closing note, once.
            closed = self.desk.close_changes()
        self.assertEqual(closed, [{"ref": "ACME-7", "ok": True}, {"ref": "ENG-3", "ok": True}])
        self.assertIn("Raised in the founders' call of 2026-11-30.", list(self.linear.comments.values())[-1])
        self.assertIn("<p>Raised in the founders' call of 2026-11-30.</p>", list(self.plane.comments.values())[-1]["comment_html"])
        # On the call's session: a line per change, for the notes.
        self.assertGreaterEqual(sum(1 for b in self.broker.sent if "change" in b), 4)

        # The wrap-up counts the ask that changed an existing item as on the tracker: never filed again.
        summary = self.live.summary()
        live = [i for i in summary["items"] if i["identity"] == accountant["identity"]]
        self.assertEqual(live[0]["ref"], "ACME-7")
        record = "\n".join(f"{who}: {text}" for _s, who, text in tl.CALL)
        built = wrapup.reconcile({"items": []}, desklib.live_items(summary), record)
        uncaptured = [i["quote"] for i in built["uncaptured"]]
        self.assertFalse(any("accountant" in q for q in uncaptured), "changed in the call: on the tracker already")
        self.assertTrue(any("logo" in q for q in uncaptured), "an ask nobody filed or changed is still proposed")

if __name__ == "__main__":
    unittest.main()
