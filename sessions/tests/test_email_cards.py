"""Email cards on a page (docs/pages.md, "Email cards"): a
business's lifecycle emails, each a card with its words, its numbers, its
verdict, its console link, its picture (a stored file the lab drew) and what
we'd change. Read from a broker source shaped like the stand-in below, the
shape the other company's `list_lifecycle_messages` read is asked to take (the exact
names come when it lands; a widget's map says where each field is). The
shape tests need no database; the live read needs a Postgres
(SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages as P  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, fleet_event  # noqa: E402

# The other company's `list_lifecycle_messages` (acme-admin #516, ENG-2034): counts and its own template words, no customer data;
# counts of 1 or 2 come as "<3".
STAND_IN = {"window_days": 30, "as_of": "2026-12-02T20:00:00Z", "unavailable": None, "console_url": "https://admin.acme.example/lifecycle", "messages": [
    {"key": "welcome_1", "kind": "welcome", "status": "sending", "subject": "Your first video is waiting", "preheader": "Three steps, two minutes",
     "sends": 1840, "delivered": 1795, "converted": 212, "held_out": 190, "lift": 0.034, "lift_verdict": "winning", "first_party_clicks": 406,
     "updated_at": "2026-12-01T10:00:00Z", "console_url": "https://admin.acme.example/lifecycle/welcome_1"},
    {"key": "trial_end_3", "kind": "trial_ending", "status": "sending", "subject": "Keep your credits", "preheader": None, "sends": "<3",
     "delivered": "<3", "converted": 0, "held_out": 0, "lift": None, "lift_verdict": "too_early", "first_party_clicks": None,
     "updated_at": "2026-12-02T09:00:00Z", "console_url": "javascript:alert(1)"},
]}
WIDGET = {"id": "emails", "kind": "email", "title": "Lifecycle emails", "size": "large", "hint": "Every sending email with its picture and numbers",
          "source": {"name": "admin.lifecycle_messages"}, "map": {"select": "messages"},
          "options": {"pictures": {"welcome_1": "bromigos/555-1/welcome-1.png"}, "changes": {"welcome_1": "Lead with the free credits, not the steps."}}}


def same(text: str) -> str:
    return text


class Shape(unittest.TestCase):
    def test_cards_from_the_stand_in(self):
        widget = P.check_widget(WIDGET, same)
        read = P.apply_map(widget, STAND_IN)
        self.assertEqual((read["as_of"], read["window_days"], read["unavailable"], read["link"]),
                         ("2026-12-02T20:00:00Z", 30, None, "https://admin.acme.example/lifecycle"))
        cards = read["cards"]
        self.assertEqual([c["id"] for c in cards], ["welcome_1", "trial_end_3"])
        one, two = cards
        self.assertEqual((one["subject"], one["preheader"]), ("Your first video is waiting", "Three steps, two minutes"))
        self.assertEqual((one["name"], one["status"], one["updated"], one["body"]), ("welcome", "sending", "2026-12-01T10:00:00Z", None))
        self.assertEqual(P._email_body("Hi there,\n\nYour studio is ready.   Go.\n\nThe team"), "Hi there,\n\nYour studio is ready. Go.\n\nThe team",
                         "a body's own lines kept")
        self.assertEqual(one["numbers"], {"sent": 1840, "delivered": 1795, "converted": 212, "held_out": 190, "lift": 0.034, "clicks": 406})
        self.assertEqual((one["verdict"], one["link"]), ("winning", "https://admin.acme.example/lifecycle/welcome_1"))
        self.assertEqual((one["picture"], one["change"]), ("bromigos/555-1/welcome-1.png", "Lead with the free credits, not the steps."))
        self.assertIsNone(two["link"], "only an https address")
        self.assertEqual((two["picture"], two["change"], two["numbers"]["lift"]), (None, None, None))
        self.assertEqual((two["numbers"]["sent"], two["numbers"]["delivered"], two["numbers"]["converted"]), ("<3", "<3", 0),
                         "a small count stays as the source says it, never a number")

    def test_not_stored_yet_is_said_not_shown_as_nothing(self):
        widget = P.check_widget(WIDGET, same)
        read = P.apply_map(widget, {"window_days": 30, "as_of": "2026-12-02T20:00:00Z", "unavailable": {"reason_code": "not_stored", "reason": "No copy yet"}})
        self.assertEqual((read["cards"], read["unavailable"]), ([], {"reason_code": "not_stored", "reason": "No copy yet"}))
        with self.assertRaises(P.Missing):
            P.apply_map(widget, {"window_days": 30})

    def test_one_message_a_map_and_a_limit(self):
        widget = P.check_widget({**WIDGET, "options": {"message": "trial_end_3"}}, same)
        self.assertEqual([c["id"] for c in P.apply_map(widget, STAND_IN)["cards"]], ["trial_end_3"])
        renamed = {"items": [{"id": "a", "title": "Hello", "numbers": {"sends": 3}}]}
        widget = P.check_widget({**WIDGET, "map": {"select": "items", "id": "id", "subject": "title", "sent": "numbers.sends"}, "options": {"limit": 1}},
                                same)
        card = P.apply_map(widget, renamed)["cards"][0]
        self.assertEqual((card["id"], card["subject"], card["numbers"]["sent"]), ("a", "Hello", 3))
        with self.assertRaises(P.Missing):
            P.apply_map(P.check_widget({**WIDGET, "map": {"select": "messages", "subject": "title"}}, same), STAND_IN)

    def test_what_a_card_refuses(self):
        for options, reason in (({"pictures": {"welcome_1": "https://cdn.example.com/a.png"}}, "widget_emails_picture_not_a_stored_file"),
                                ({"pictures": {"welcome_1": "bromigos/555-1/a.svg"}}, "widget_emails_picture_not_a_stored_file"),
                                ({"pictures": {"has space": "bromigos/555-1/a.png"}}, "widget_emails_pictures_not_valid"),
                                ({"message": "x" * 65}, "widget_emails_message_not_valid")):
            with self.assertRaises(P.Invalid) as caught:
                P.check_widget({**WIDGET, "options": options}, same)
            self.assertEqual(caught.exception.reason, reason)
        with self.assertRaises(P.Invalid) as caught:
            P.check_widget({"id": "n", "kind": "note", "title": "N", "options": {"text": "x", "changes": {"a": "b"}}}, same)
        self.assertEqual(caught.exception.reason, "widget_n_only_on_an_email_card")
        with self.assertRaises(P.Invalid):
            P.check_widget({k: v for k, v in WIDGET.items() if k != "source"}, same)


REGISTRY = [{"name": "admin.lifecycle_messages", "about": "Lifecycle emails with their numbers", "params": {},
             "keys": ["messages"], "every": 3600, "audience": "members", "min_group": 0}]


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Live(T.DatabaseCase):
    def test_a_page_of_email_cards_with_its_pictures(self):
        bromigos = self.config.tenants["bromigos"]
        # The run that drew the picture stored it; the store knows the file by its key.
        status, answer = self.post([fleet_event(key="7701/1", anchor="github:42#7701"),
                                    fleet_event(type_="artifact.recorded", key="7701/2", anchor="github:42#7701", **{"class": "work"},
                                                payload={"repo": "app", "issue": 7701, "bucket": "agent-media", "key": "bromigos/555-1/welcome-1.png",
                                                         "name": "welcome-1.png", "kind": "email", "bytes": 52000, "sha256": "c" * 64})])
        self.assertEqual(status, 200, answer)
        art = answer["receipts"][1].get("artifact_id")
        self.assertTrue(art and art.startswith("art_"), answer)
        other = {**WIDGET, "id": "theirs", "options": {"pictures": {"welcome_1": "example-co/1-1/x.png"}}}
        body = {"schema": 1, "key": "e" * 32, "name": "emails", "title": "Our emails", "widgets": [WIDGET, other]}
        token = KEYS.token(scp=("openid", "lab:read", "ghosts:send"))
        status, made = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {token}"}, "192.0.2.4", json.dumps(body).encode())[:2]
        self.assertEqual(status, 200, made)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        status, taken = self.writer.handle("POST", "/v1/pages/readings", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                           "192.0.2.5", json.dumps({"schema": 1, "registry": REGISTRY, "readings": [
                                               {"source": "admin.lifecycle_messages", "params": {}, "state": "ok", "data": STAND_IN, "as_of": stamp}]}).encode())[:2]
        self.assertEqual(status, 200, taken)
        status, page = self.reader.handle("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", {"authorization": f"Bearer {KEYS.token()}"},
                                          "192.0.2.4", b"")[:2]
        self.assertEqual(status, 200, page)
        mine, theirs = (w["reading"] for w in page["widgets"])
        self.assertEqual(mine["state"], "ok", mine)
        self.assertEqual((mine["data"]["cards"][0]["picture"], mine["data"]["cards"][0]["picture_id"]), ("bromigos/555-1/welcome-1.png", art))
        self.assertIsNone(theirs["data"]["cards"][0]["picture"], "another company's file is never shown")
        self.assertTrue(bromigos.id)


if __name__ == "__main__":
    unittest.main()
