"""An agent's hand-over comment on a Plane item keeps the item's comment
history (ticket 2254, narrowed from ticket 754).

Through the broker's real `POST /v1/plane/updates` route (broker/broker.py
PlaneDesk), over test_broker's Plane 1.5.1 stand-in: its routes and verbs are
the real image's (broker/tests/plane_routes.py), and it refuses a second
comment with the same external id with 409 as Plane does. The same post, read
and replay against the real Plane service is broker/tests/plane_e2e.py.

The test lives here, not in broker/tests (closed to ghosts), as
test_founders_stop_fast.py does: it imports the broker's test module only for
its fixtures, so none of that module's own tests run here."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for where in (os.path.join(ROOT, "broker"), os.path.join(ROOT, "broker", "tests")):
    sys.path.insert(0, where)

import test_broker as tb  # noqa: E402  (the module, so none of its tests run here)


def setUpModule():
    if "github" not in tb.KEYS:
        tb.setUpModule()


class PlaneHandoverHistory(tb.PlaneCase):
    def posted(self, update, result):
        status, answer = self.update([update])
        self.assertEqual(status, 200, answer)
        self.assertEqual([row["result"] for row in answer["results"]], [result])

    def test_handover_appends_to_the_history_and_a_replay_adds_nothing(self):
        earlier = tb.plane_update(key="picked/app/12", text="Nova picked up the parser fix.", links=[], state="")
        handover = tb.plane_update(key="handover/app/12/1", text="Nova handed over to Orbit. The parser fix is ready for review.",
                                   links=[], state="")
        earlier_id = f"{tb.ITEM_A}/{earlier['key']}"
        handover_id = f"{tb.ITEM_A}/{handover['key']}"

        self.posted(earlier, "posted")
        original = dict(self.fake.comments[earlier_id])
        self.assertEqual(original["comment_html"], "<p>Nova picked up the parser fix.</p>")

        # The hand-over is a new comment beside the earlier one, which is untouched.
        self.posted(handover, "posted")
        appended = dict(self.fake.comments[handover_id])
        self.assertEqual(appended["comment_html"], "<p>Nova handed over to Orbit. The parser fix is ready for review.</p>")
        self.assertNotEqual(original["_id"], appended["_id"])
        history = {earlier_id: original, handover_id: appended}
        self.assertEqual(self.fake.comments, history)

        # A replayed hand-over (the tick retrying the same update) is found
        # present: no second comment, and the history is as it was.
        self.posted(handover, "present")
        self.assertEqual(self.fake.comments, history)
        deletes = [call for call in self.fake.calls if call[0] == "DELETE"]
        self.assertEqual(deletes, [])


if __name__ == "__main__":
    unittest.main()
