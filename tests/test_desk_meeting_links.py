"""The desk makes a page or a Drive file a meeting's agenda or outcome
(docs/meetings.md, "A meeting's agenda and outcome"; control#5398), through
the session port's meeting-link route: the desk's real code and the broker's,
with only the store stood in (tests/sessionport_double.py)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import deskd  # noqa: E402
import desk_mcp  # noqa: E402
from sessionport_double import STORE_ROUTE, SessionPortDouble, store_links  # noqa: E402
from agentlib import meetinglinks  # noqa: E402
from scratch import mkdtemp, tearDownModule  # noqa: E402,F401

PAGE = "pg_" + "a" * 26
FILE = "1AbCdEfGhIjKlMnOp_q-r"
MEETING = "calendar/abcde12345_20261224@2026-12-24T17:00Z"


class DeskMeetingLinks(unittest.TestCase):
    def desk(self, **double):
        self.double = SessionPortDouble(**double)
        self.addCleanup(self.double.close)
        server, url = self.double.serve()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(deskd.close_all)
        home = mkdtemp()
        os.makedirs(os.path.join(home, "calls"))
        with open(os.path.join(home, "calls", "call.json"), "w") as handle:
            json.dump({"date": "2026-12-24", "repo": "org/agents", "issue": 12, "business": "Example", "records": [], "earlier": []}, handle)
        call = deskd.Call(os.path.join(home, "calls"))
        board = deskd.Board(os.path.join(home, "shown"), call)
        artifacts = deskd.Artifacts(os.path.join(home, "out"), None, board)
        grant = {"grant": self.double.grant("desk"), "url": url, "expires_at": 9999999999}
        return deskd.Desk(home, call, board, artifacts, grant, mock.Mock(width=10, height=10, env={}))

    def test_a_page_becomes_the_meetings_agenda_and_its_outcome(self):
        api = self.desk()
        for role in meetinglinks.ROLES:
            self.assertEqual(api.handle("attach", {"page": PAGE, "item": MEETING, "role": role}), {"ok": True, "status": "linked"}, role)
        self.assertEqual(self.double.sent(), [{"meeting": MEETING, "item": "page:" + PAGE, "role": "agenda"},
                                              {"meeting": MEETING, "item": "page:" + PAGE, "role": "outcome"}])
        path, headers, _body = self.double.store.asked[0]
        self.assertEqual(path, STORE_ROUTE)
        self.assertEqual((headers["Session-As"], headers["Session-Tenant"]), ("vector", "example"), "bound to the desk's grant by the broker")

    def test_a_drive_file_too(self):
        api = self.desk()
        self.assertTrue(api.handle("attach", {"page": "file:" + FILE, "item": MEETING, "role": "outcome"})["ok"])
        self.assertEqual(self.double.sent(), [{"meeting": MEETING, "item": "file:" + FILE, "role": "outcome"}])

    def test_an_item_heard_still_goes_on_a_page_as_before(self):
        api = self.desk()
        with mock.patch.object(api, "attach_to_page", return_value={"ok": True}) as page:
            self.assertTrue(api.handle("attach", {"page": PAGE, "item": "live/900.1/4"})["ok"])
        page.assert_called_once_with(PAGE, item="live/900.1/4")
        self.assertEqual(self.double.store.asked, [])

    def test_refused_an_item_branch_without_page_and_heard_item(self):
        # An item heard goes on a Dossier (pg_…) and takes no role; nothing else reaches the broker.
        api = self.desk()
        for args in ({}, {"page": PAGE}, {"item": "live/900.1/4"}, {"page": PAGE, "item": ""}, {"page": PAGE, "item": "desk/900.1/1"},
                     {"page": "file:" + FILE, "item": "live/900.1/4"}, {"page": PAGE, "item": "live/900.1/4", "role": "agenda"}):
            made = api.handle("attach", args)
            self.assertFalse(made["ok"], args)
            self.assertTrue(made["error"], args)
        self.assertEqual([line for line in self.double.lines if line.get("route") == "page_link"], [], "nothing reached the broker")
        self.assertEqual(self.double.store.asked, [])

    def test_a_store_from_before_the_route_is_said(self):
        made = self.desk(older=True).handle("attach", {"page": PAGE, "item": MEETING, "role": "agenda"})
        self.assertFalse(made["ok"])
        self.assertIn("not on this lab yet", made["error"])

    def test_refused_shapes_never_reach_the_port(self):
        api = self.desk()
        for args in ({"page": PAGE, "item": "calendar/abcde12345@2026-02-30T17:00Z", "role": "agenda"},
                     {"page": "pg_short", "item": MEETING, "role": "agenda"},
                     {"page": "file:short", "item": MEETING, "role": "agenda"},
                     {"page": PAGE, "item": MEETING, "role": "discusses"},
                     {"page": PAGE, "item": MEETING},
                     {"item": MEETING, "role": "agenda"}):
            made = api.handle("attach", args)
            self.assertFalse(made["ok"], args)
            self.assertTrue(made["error"], args)
        self.assertEqual(self.double.store.asked, [])

    def test_refused_by_the_port_is_said_not_swallowed(self):
        api = self.desk()
        api.session = {"grant": self.double.grant(""), "url": api.session["url"]}
        made = api.handle("attach", {"page": PAGE, "item": MEETING, "role": "agenda"})
        self.assertFalse(made["ok"])
        self.assertIn("403", made["error"])
        self.assertIn("pages_for_the_desk_only", made["error"])

    def test_a_desk_without_a_grant_sends_nothing(self):
        api = self.desk()
        api.session = None
        self.assertEqual(api.handle("attach", {"page": PAGE, "item": MEETING, "role": "agenda"}),
                         {"ok": False, "error": "this desk has no session grant"})


class TheBrokerBehindTheDesk(unittest.TestCase):
    """What the broker refuses on the route, before any store."""

    def setUp(self):
        self.double = SessionPortDouble()
        self.addCleanup(self.double.close)
        self.desk_grant = self.double.grant("desk")

    def ask(self, body, grant=None, method="POST", raw=None):
        grant = self.desk_grant if grant is None else grant
        return self.double.answer(method, meetinglinks.ROUTE, f"Bearer {grant}", raw if raw is not None else json.dumps(body).encode())

    def test_only_the_desks_grant_and_only_these_three_words(self):
        good = {"meeting": MEETING, "item": "page:" + PAGE, "role": "agenda"}
        self.assertEqual(self.ask(good, method="GET")[0], 405)
        self.assertEqual(self.ask(good, grant="x" * 43)[0], 403)
        self.assertEqual(self.ask(good, grant=self.double.grant(""))[1]["reason"], "pages_for_the_desk_only")
        self.assertEqual(self.ask(good, grant=self.double.grant("schedule", kind="schedule"))[1]["reason"], "pages_for_the_desk_only")
        self.assertEqual(self.ask(None, raw=b"[1]")[0], 400)
        self.assertEqual(self.ask(dict(good, by="vector"))[0], 400)
        self.assertEqual(self.ask(dict(good, extra="x"))[0], 400)
        self.assertEqual(self.ask(dict(good, role=1))[0], 400)
        self.assertEqual(self.double.store.asked, [])

    def test_what_the_stores_link_check_refuses_is_refused_before_sending(self):
        # The store's real check (sessions/links.py `check_links`) and meetinglinks.body agree on refusals.
        for meeting, item, role in ((MEETING, "ticket:control#1", "agenda"), ("nope", "page:" + PAGE, "agenda"),
                                    (MEETING, "page:" + PAGE, "made_up"), (MEETING, "page:pg_short", "outcome")):
            with self.assertRaises(store_links.Invalid, msg=(meeting, item, role)):
                store_links.check_links({"links": [{"from": "meeting:" + meeting, "to": item, "kind": role}]})
            with self.assertRaises(meetinglinks.Invalid, msg=(meeting, item, role)):
                meetinglinks.body(meeting, item, role)

    def test_every_body_the_desk_makes_is_one_the_store_takes(self):
        for item in (PAGE, "page:" + PAGE, "file:" + FILE):
            for role in meetinglinks.ROLES:
                body = meetinglinks.body("meeting:" + MEETING, item, role)
                store_links.check_links({"links": [{"from": "meeting:" + body["meeting"], "to": body["item"], "kind": body["role"]}]})
        self.assertEqual(set(meetinglinks.ROLES), set(store_links.MEETING_ROLES))


class Tool(unittest.TestCase):
    def test_attach_offers_the_meeting_link_and_keeps_page_and_item_required(self):
        attach = next(t for t in desk_mcp.TOOLS if t["name"] == "attach")
        schema = attach["inputSchema"]
        self.assertEqual(schema["required"], ["page", "item"], "as before meeting links: a page and an item, always")
        self.assertEqual(set(schema["properties"]), {"page", "item", "role"}, "one item field: an item heard or a meeting, never both")
        self.assertEqual(schema["properties"]["role"]["enum"], list(meetinglinks.ROLES))
        self.assertNotIn("oneOf", schema, "the Claude API takes no oneOf at a tool schema's top level")


if __name__ == "__main__":
    unittest.main()
