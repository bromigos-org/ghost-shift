"""VECTOR's seat sets a tracker item's priority, never over a person's
(seatwrites.py `_priority_free`, broker.py `priority_word`; docs/plane.md,
"VECTOR's seat's writes"). Through the real Plane client against its stand-in."""

from __future__ import annotations

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import seatwrites as SW  # noqa: E402
import test_assignment as TA  # noqa: E402
from test_broker import ITEM_A, MEMBER, PLANE_URL, PROJECT, stamp  # noqa: E402

KEY = "0123456789abcdef0123456789abcdef"
setUpModule = TA.setUpModule


class Plane(TA.AssigningPlane):
    """With an item's priority, and its comments read back."""

    stuck, deaf, endless = False, False, ""

    def __call__(self, method, url, headers, body, timeout):
        route = url[len(PLANE_URL + "/api/v1/workspaces/acme/"):].split("?", 1)[0]
        base = f"projects/{PROJECT}/work-items/{ITEM_A}/"
        if method == "GET" and route == base:
            return 200, json.dumps({k: self.items[0].get(k) for k in ("id", "priority", "created_by", "updated_at", "labels")}).encode()
        if method == "GET" and route == base + "comments/":
            return 200, json.dumps({"results": [dict(c, id=c["_id"]) for c in self.comments.values()], **self.more("comments")}).encode()
        if method == "GET" and route == base + "activities/":
            return 200, json.dumps({"results": self.activities.get(ITEM_A, []), **self.more("activities")}).encode()
        if method == "PATCH" and route == base and "priority" in json.loads(body):
            if self.stuck:
                return 500, b"{}"
            if not self.deaf:
                self.items[0]["priority"] = json.loads(body)["priority"]
            return 200, b"{}"
        return super().__call__(method, url, headers, body, timeout)


    def more(self, name):
        return {"next_page_results": self.endless == name, "next_cursor": "100:1:0"}


class Priority(TA.Base):
    def setUp(self):
        super().setUp()
        self.desk = self.broker.plane
        self.fake = self.desk._send = Plane(self.now)
        self.item = self.fake.items[0]
        self.item.update(priority="none", created_by=TA.SHARED)
        self.writer = SW.SeatWriter({"plane": (self.desk, broker.PlaneError)}, broker.parse_plane_updates, broker.parse_create_request,
                                    broker.CreateBudget(limit=3), None, ["example"], log=lambda **f: None)

    def ask(self, priority="high", key=KEY, op="priority", **more):
        args = {"key": key, "ref": "ACME-7", "tracker": "plane", "project": "ACME", "item": ITEM_A, "reason": "A stranger can read the page.",
                op: priority, **more}
        return self.writer.answer("example", op, args)

    def changed(self, actor, value, ago=600):
        self.item["priority"] = value
        self.fake.activities[ITEM_A].append({"field": "priority", "verb": "updated", "actor": actor, "old_value": "x", "new_value": value,
                                             "created_at": stamp(self.now - ago)})

    def test_set_with_who_and_why_and_again_by_the_same_key(self):
        self.assertEqual(self.ask(), {"status": "ok", "data": {"result": "posted", "ref": "ACME-7", "priority": "high"}})
        self.assertEqual(self.item["priority"], "high")
        (comment,) = self.fake.comments.values()
        self.assertIn("Priority set to high by VECTOR (the coordinator's seat): A stranger can read the page.", comment["comment_html"].replace("&#x27;", "'"))
        self.assertEqual(self.ask()["data"]["result"], "present")
        self.changed(TA.SHARED, "high")
        self.assertEqual(self.ask("urgent", key="f" * 32)["status"], "ok", "its own it may change")

    def test_a_persons_stays_and_the_answer_says_whose(self):
        self.changed(TA.SHARED, "low", ago=900)
        self.changed(MEMBER, "medium")
        self.assertEqual(self.ask(), {"status": "refused", "why": "nick set ACME-7's priority to medium: it is theirs to change"})
        self.assertEqual((self.item["priority"], self.fake.comments), ("medium", {}), "nothing written")
        self.changed(MEMBER, "none", ago=300)
        self.assertIn("nick set ACME-7's priority to none", self.ask()["why"], "taken off is a word too")
        self.changed("99999999-9999-4999-8999-999999999999", "low", ago=200)
        self.assertIn("someone who is not in the workspace now", self.ask()["why"])

    def test_one_an_item_was_made_with_is_its_makers(self):
        self.item.update(priority="high", created_by=MEMBER)
        self.assertIn("nick set", self.ask("low")["why"])
        self.item["priority"] = "none"
        self.assertEqual(self.ask("low")["status"], "ok", "a person's item with no priority has nobody's word on it")

    def test_an_owners_order_the_shared_account_wrote_is_theirs(self):
        self.assertEqual(self.ask("low", op="order", who="The owner")["status"], "ok")
        self.changed(TA.SHARED, "low")
        self.assertEqual(self.ask(key="f" * 32)["why"], "The owner set ACME-7's priority to low: it is theirs to change")

    def test_when_it_cannot_be_told_nothing_changes(self):
        self.item.update(priority="high", updated_at=stamp(self.now - 30))
        self.assertIn("a moment ago", self.ask("low")["why"], "Plane's log is behind")
        self.item["updated_at"] = stamp(self.now - 3600)
        self.changed(TA.SHARED, "low")
        self.item["priority"] = "high"
        self.assertIn("its history does not say", self.ask("low")["why"])
        self.item["updated_at"] = stamp(self.now - 30)
        self.changed(TA.SHARED, "high", ago=500)
        self.fake.activities[ITEM_A].append({"field": "name", "actor": TA.SHARED, "created_at": stamp(self.now - 30)})
        self.assertIn("a moment ago", self.ask("low")["why"], "another change in the log says nothing about a person's that isn't there yet")
        self.item["updated_at"] = stamp(self.now - 3600)
        self.assertEqual(self.ask("high", key="1" * 32)["status"], "ok")
        self.fake.activities[ITEM_A].append({"field": "priority", "actor": MEMBER, "new_value": "high", "created_at": None})
        self.assertIn("without a time", self.ask("low")["why"])
        self.fake.activities[ITEM_A], self.fake.endless = [], "activities"
        self.assertIn("longer than is read", self.ask("low")["why"])
        self.assertEqual(self.item["priority"], "high")

    def test_a_comment_whose_priority_failed_is_never_told_as_done(self):
        self.fake.stuck = True
        self.assertEqual(self.ask(), {"status": "failed", "why": "priority_failed_500"})
        self.fake.stuck = False
        self.assertEqual(self.ask(), {"status": "failed", "why": "priority_is_none: send it with a new key"})
        self.assertEqual(self.ask(key="f" * 32)["data"]["result"], "posted")

    def test_a_yes_from_plane_that_changed_nothing_is_not_done(self):
        self.fake.deaf = True
        self.assertEqual(self.ask(), {"status": "failed", "why": "priority_failed_unconfirmed"})
        self.assertEqual(self.item["priority"], "none")

    def test_an_item_with_too_many_comments_to_read(self):
        self.fake.endless = "comments"          # few on each page, and always one page more
        self.assertIn("more comments than are read", self.ask()["why"])

    def test_what_is_refused_before_plane_is_asked(self):
        self.fake.calls.clear()
        for more, why in ((dict(priority="top"), "priority: urgent"), (dict(reason=" "), "reason:"), (dict(ref="x"), "ref:")):
            self.assertIn(why, self.ask(**more)["why"])
        self.assertEqual(self.fake.calls, [])
        self.assertIn("no item ACME-999", self.ask(ref="ACME-999")["why"])


for _name in [n for n in dir(TA.Base) if n.startswith("test_")]:
    setattr(Priority, _name, None)

if __name__ == "__main__":
    unittest.main()
