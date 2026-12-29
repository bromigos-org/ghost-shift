"""An item on an account the ghost register does not know that never had a
GitHub copy (agentlib/idleghost.py `idle_way`; docs/lead.md, "An account the
register does not know"). Shift doctor, 2026-12-24 (control#6759):
161 open items on the old cast's accounts. One that never had a copy was left
as it is for good, "a person may have just handed it over", although the
broker had read that no person ever gave it to that account (`given_at` '')
and no ghost will ever work on it: the finding could never empty out."""

import json
import os
import sys
import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW

import test_assignment as ta
import test_groom as tg
import test_idle_ghost as ti
import test_plane as tp
import tickets_tick

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
with mock.patch.object(sys, "path", [os.path.join(ROOT, "broker"), *sys.path]):
    import broker  # noqa: E402  the real parser of what the tick sends


def taken(updates: list) -> list | None:
    """What the broker makes of the updates as the tick sends them (broker.py `parse_plane_updates`)."""
    return broker.parse_plane_updates(json.dumps({"updates": tickets_tick._updates(updates)}).encode())


def stranger(name="professor_arc") -> dict:
    """An account the register does not know, as the broker names it (broker.py `_held`: `unknown`)."""
    return {"id": "ab" * 16, "ghost": None, "bot": True, "unknown": name}


class Stray(ti.Plans):
    def setUp(self):
        super().setUp()
        self.ledger()                   # no GitHub copy, ever

    def test_it_goes_to_the_lead_and_then_comes_off(self):
        (update,) = self.plan(ti.on(assignees=[stranger()]))
        self.assertEqual((update["key"], update["lane"], update["state"], update.get("assignee")),
                         (f"idlelead/plane/{tp.uid(7)}/{NOW:%Y%m%d}", "for:lead", "", None))
        self.assertIn("professor_arc has this, an account the ghost register does not know", update["text"])
        self.assertIn("never had a GitHub copy", update["text"])
        self.assertEqual(self.p["idle_ways"], {"lead-stray": ["ACME-7"]})
        self.assertEqual([a for a in self.p["actions"] if a["type"] == "file_plane_ticket"], [], "nothing starts")
        self.assertEqual([(u["key"], u["lane"]) for u in taken([update])], [(update["key"], "for:lead")], "the broker takes it")
        # On the lead's list the account comes off, to the shared one.
        (update,) = self.plan(ti.on(assignees=[stranger()], labels=["for:lead"]))
        self.assertEqual((update["key"], update["assignee"], update["state"]), (f"idle/plane/{tp.uid(7)}/{NOW:%Y%m%d}", ta.SHARED, ""))
        self.assertIn("professor_arc", update["text"])
        self.assertEqual([(u["key"], u["assignee"]) for u in taken([update])], [(update["key"], ta.SHARED)], "the broker takes it")
        self.assertEqual([a for a in self.p["actions"] if a["type"] == "file_plane_ticket"], [], "taking it off starts nothing")

    def test_off_it_is_counted_and_nothing_is_written(self):
        self.assertEqual(self.plan(ti.on(assignees=[stranger()]), policy=tg.GROOM), [])
        self.assertEqual((self.p["idle_ways"], self.p["idle_ghosts"]["unknown"]["count"]), ({"lead-stray": ["ACME-7"]}, 1))

    def test_what_stays_as_it_was(self):
        person = {"id": tp.MEMBER, "ghost": None, "bot": False}
        known = ti.on()["assignees"][0]
        for name, row, count in (("a ghost the register knows", ti.on(), 1),
                                 ("a known ghost beside it", ti.on(assignees=[stranger(), known]), 1),
                                 ("a person handed it over", ti.on(assignees=[stranger()], given_at=fx.ago(days=30)), 0),
                                 ("a person beside it", ti.on(assignees=[stranger(), person]), 0)):
            with self.subTest(name):
                self.assertEqual((self.plan(row), self.p["idle_ghosts"]["count"]), ([], count))
                if count:
                    self.assertEqual(self.p["idle_ways"], {"left": ["ACME-7"]})
        row = ti.on(assignees=[stranger()])
        del row["given_at"]
        self.assertEqual((self.plan(row), self.p["idle_ways"]), ([], {"unread": ["ACME-7"]}), "who gave it not read: never touched")


if __name__ == "__main__":
    unittest.main()
