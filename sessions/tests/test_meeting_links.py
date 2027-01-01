"""A meeting's links (docs/sessions.md, "Links"; ticket 2133, part 1 of
control#2028): the Dossiers, pages and Drive files that are a meeting's
agenda or its outcome, kept in the company's one graph (sessions/links.py,
migration 091 on `card_edge`), created through the same routes as every
link, read from the meeting and from the item, and taken back. The shape
checks need no database; the rest needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import links as L  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER  # noqa: E402

# The keyed link the call-prep job records for a call (scripts/schedule.py `call_notes`).
MEETING = "meeting:calendar/abc123def456ghi789@2026-12-02T15:00Z"
LATER = "meeting:calendar/abc123def456ghi789_20261209T150000Z@2026-12-09T15:00Z"
PAGE = "page:pg_0123456789abcdefghjkmnpqrs"
NOTES = "page:pg_1123456789abcdefghjkmnpqrs"
FILE = "file:1A2b3C4d5E6f7G8h9I0j_k-L"
READ = ("openid", "lab:read")
SEND = ("openid", "lab:read", "ghosts:send")


class MeetingLinkShape(unittest.TestCase):
    def test_a_meeting_and_a_file_are_nodes(self):
        for node in (MEETING, LATER, FILE, "file:" + "a" * 120):
            self.assertEqual(":".join(L.check_node(node)), node)
        for bad in ("meeting:abc123def456@2026-12-02T15:00Z", "meeting:calendar/abc123def456", "meeting:calendar/ab@2026-12-02T15:00Z",
                    "meeting:calendar/abc-123-def@2026-12-02T15:00Z", "meeting:calendar/abc123def456@2026-12-02", "meeting:calendar/" + "a" * 91 +
                    "@2026-12-02T15:00Z", "file:short", "file:" + "a" * 121, "file:a b c d e f g h", "file:https://drive.google.com/x"):
            with self.assertRaises(L.Invalid, msg=bad):
                L.check_node(bad)

    def test_a_meeting_starts_at_a_real_time(self):
        # The producer writes the start from a real datetime (scripts/agentlib/schedevents.py `call_ref`, `%Y-%m-%dT%H:%MZ`).
        for start in ("2024-02-29T00:00Z", "2026-12-31T23:59Z"):
            self.assertEqual(L.check_node(f"meeting:calendar/abc123def456@{start}")[0], "meeting")
        for start in ("2026-02-30T15:00Z", "2026-12-02T25:00Z", "2026-12-02T15:60Z", "2026-13-02T15:00Z", "2026-00-10T15:00Z",
                      "2025-02-29T15:00Z", "2026-04-31T09:00Z"):
            with self.assertRaises(L.Invalid, msg=start) as caught:
                L.check_node(f"meeting:calendar/abc123def456@{start}")
            self.assertEqual(caught.exception.reason, "node_not_valid")

    def test_agenda_and_outcome_run_from_a_meeting_to_a_page_or_a_file(self):
        found = L.check_links({"links": [{"from": MEETING, "to": PAGE, "kind": "agenda"}, {"from": MEETING, "to": FILE, "kind": "outcome"}]})
        self.assertEqual([(f["from"][0], f["to"][0], f["kind"]) for f in found], [("meeting", "page", "agenda"), ("meeting", "file", "outcome")])
        for link in ({"from": PAGE, "to": MEETING, "kind": "agenda"}, {"from": MEETING, "to": "ticket:app#7", "kind": "outcome"},
                     {"from": PAGE, "to": FILE, "kind": "outcome"}, {"from": MEETING, "to": LATER, "kind": "agenda"}):
            with self.assertRaises(L.Invalid, msg=link) as caught:
                L.check_links({"links": [link]})
            self.assertEqual(caught.exception.reason, "role_not_meeting_to_item")
        # A meeting's other links keep the graph's other kinds.
        self.assertEqual(L.check_links({"links": [{"from": MEETING, "to": "ticket:app#7", "kind": "discusses"}]})[0]["kind"], "discusses")
        with self.assertRaises(L.Invalid) as caught:
            L.check_links({"links": [{"from": MEETING, "to": PAGE, "kind": "agenda_of"}]})
        self.assertEqual(caught.exception.reason, "kind_not_known")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class MeetingLinks(T.DatabaseCase):
    # Linked search names a Dossier only when it is saved and the reader's to open, and a search from a page with no
    # saved Dossier is not found. PAGE and NOTES were never saved: they are linked and shown to nobody.
    # AGENDA and OUTCOME are members' Dossiers linked the same way beside them, where the tests read a page's links.
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.agenda, cls.outcome, cls.third = (cls.saved(n, name) for n, name in ((1, "agenda"), (2, "outcome"), (3, "person-linked")))

    @classmethod
    def saved(cls, n: int, name: str) -> str:
        body = {"schema": 1, "key": f"{n:032x}", "name": f"meeting-{name}", "title": f"Meeting {name}",
                "widgets": [{"id": "why", "kind": "note", "title": "Why", "options": {"text": "Notes."}}]}
        status, answer = cls.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {KEYS.token(scp=SEND)}"}, "192.0.2.2",
                                           json.dumps(body).encode())[:2]
        assert status == 200, answer
        return "page:" + answer["page_id"]

    def write(self, links, writer="writer_broker", tenant="bromigos"):
        headers = {"authorization": f"Bearer {self.tokens[writer]}", "session-tenant": tenant}
        answer = self.writer.handle("POST", "/v1/links", headers, "192.0.2.1", json.dumps({"schema": 1, "links": links}).encode())
        return answer[0], answer[1]

    def node(self, node, sub=OWNER, tenant="bromigos"):
        answer = self.reader.handle("GET", f"/v1/t/{tenant}/graph?node={quote(node, safe='')}", {"authorization": f"Bearer {KEYS.token(sub=sub, scp=READ)}"},
                                    "192.0.2.4", b"")
        return answer[0], answer[1]

    def person(self, path, body, scp=SEND):
        answer = self.reader.handle("POST", path, {"authorization": f"Bearer {KEYS.token(scp=scp)}"}, "192.0.2.2", json.dumps(body).encode())
        return answer[0], answer[1]

    def test_create_and_read_both_ways(self):
        status, answer = self.write([{"from": MEETING, "to": PAGE, "kind": "agenda"}, {"from": MEETING, "to": FILE, "kind": "agenda"},
                                     {"from": MEETING, "to": NOTES, "kind": "outcome"},
                                     {"from": MEETING, "to": self.agenda, "kind": "agenda"}, {"from": MEETING, "to": self.outcome, "kind": "outcome"}])
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["result"] for r in answer["results"]], ["linked", "linked", "linked", "linked", "linked"])
        self.assertEqual(self.write([{"from": MEETING, "to": PAGE, "kind": "agenda"}])[1]["results"][0]["result"], "already")
        status, seen = self.node(MEETING)
        self.assertEqual(status, 200, seen)
        self.assertEqual(seen["node"], {"kind": "meeting", "ref": MEETING.split(":", 1)[1], "session_id": None})
        self.assertEqual(sorted((o["kind"], o["to"]["kind"], o["to"]["ref"], o["by"]) for o in seen["out"]),
                         [("agenda", "file", FILE[5:], "tick"), ("agenda", "page", self.agenda[5:], "tick"), ("outcome", "page", self.outcome[5:], "tick")])
        self.assertNotIn(PAGE[5:], json.dumps(seen), "never saved: linked, shown to nobody")
        self.assertNotIn(NOTES[5:], json.dumps(seen), "never saved: linked, shown to nobody")
        self.assertEqual(seen["in"], [])
        # From the item: the meeting it is the agenda or the outcome of.
        status, back = self.node(FILE)
        self.assertEqual(status, 200, back)
        self.assertEqual([(i["kind"], i["from"]["kind"], i["from"]["ref"]) for i in back["in"]], [("agenda", "meeting", MEETING.split(":", 1)[1])])
        self.assertEqual([(i["kind"], i["from"]["ref"]) for i in self.node(self.outcome)[1]["in"]], [("outcome", MEETING.split(":", 1)[1])])
        status, none = self.node(NOTES)
        self.assertEqual(status, 404, none)
        self.assertNotIn("in", none, "a page with no saved Dossier is not found, with no links")
        # A page may be one meeting's outcome and the next one's agenda.
        self.write([{"from": LATER, "to": NOTES, "kind": "agenda"}, {"from": LATER, "to": self.outcome, "kind": "agenda"}], writer="writer_lead_bromigos")
        self.assertEqual(sorted((i["kind"], i["from"]["ref"][-17:], i["by"]) for i in self.node(self.outcome)[1]["in"]),
                         [("agenda", "2026-12-09T15:00Z", "lead"), ("outcome", "2026-12-02T15:00Z", "tick")])
        self.assertEqual(self.node(NOTES)[0], 404)
        self.assertNotIn(NOTES[5:], json.dumps(self.node(LATER)[1]))
        # What the search hides, the graph still keeps: NOTES is the first meeting's outcome and the next one's agenda.
        with self.store.pool.connection() as conn:
            kept = conn.execute("SELECT kind, from_ref, by_kind FROM card_edge WHERE other_kind = 'page' AND other_ref = %s AND removed_at IS NULL",
                                (NOTES[5:],)).fetchall()
        self.assertEqual(sorted((k, ref[-17:], by) for k, ref, by in kept), [("agenda", "2026-12-09T15:00Z", "lead"), ("outcome", "2026-12-02T15:00Z", "tick")])

    def desk(self, item, role="agenda", meeting="calendar/desk123def456@2026-12-26T18:00Z", as_="vector", **more):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": "github:42#77",
                   "session-as": as_, "session-run": "7100001.1"}
        answer = self.writer.handle("POST", "/v1/ghost/page/meeting-link", headers, "192.0.2.5",
                                    json.dumps({"meeting": meeting, "item": item, "role": role, **more}).encode())
        return answer[0], answer[1]

    def test_vector_links_in_a_call(self):
        meeting = "meeting:calendar/desk123def456@2026-12-26T18:00Z"
        status, answer = self.desk(self.third)
        self.assertEqual((status, answer["status"], answer["item"], answer["role"]), (200, "linked", self.third, "agenda"), answer)
        self.assertEqual(self.desk(self.third)[1]["status"], "already")
        self.assertEqual(self.desk(FILE, "outcome")[1]["status"], "linked")
        self.assertEqual(sorted((o["kind"], o["to"]["kind"], o["by"]) for o in self.node(meeting)[1]["out"]),
                         [("agenda", "page", "lead"), ("outcome", "file", "lead")])
        self.assertIn(("agenda", meeting.split(":", 1)[1]), [(i["kind"], i["from"]["ref"]) for i in self.node(self.third)[1]["in"]], "the page knows its meeting")
        # A person takes it back; asked again in a call, VECTOR may put it there again.
        self.assertEqual(self.person("/v1/t/bromigos/links/remove", {"from": meeting, "to": FILE, "kind": "outcome"})[1].get("result"), "removed")
        self.assertEqual(self.desk(FILE, "outcome")[1]["status"], "linked")

    def test_what_vector_may_not_link(self):
        self.assertEqual(self.desk(PAGE)[0], 409, "never saved")
        owners = self.saved(9, "owners-only")
        with self.store.pool.connection() as conn:
            conn.execute("UPDATE page SET audience = 'owners' WHERE id = %s", (owners[5:],))
        self.assertEqual(self.desk(owners)[0], 409, "the owners' alone, and said like one that is not there")
        self.assertEqual(self.desk(owners)[1], self.desk(PAGE)[1])
        gone = self.saved(10, "deleted")
        self.assertEqual(self.desk(gone)[0], 200)
        self.assertEqual(self.person(f"/v1/t/bromigos/pages/{gone[5:]}/delete", {"schema": 1})[0], 200)
        self.assertEqual(self.desk(gone, "outcome")[0], 409, "deleted")
        self.assertEqual(self.desk(self.third, as_="ghost")[0], 403, "a ghost at work: the desk's alone")
        for bad in (("ticket:app#7", "agenda"), (self.third, "discusses"), ("page:pg_short", "agenda")):
            self.assertEqual(self.desk(*bad)[0], 400, bad)
        self.assertEqual(self.desk(self.third, meeting="calendar/desk123def456@2026-02-30T18:00Z")[0], 400)
        self.assertEqual(self.desk(self.third, by="person")[0], 400)

    def test_a_role_the_wrong_way_is_refused_and_nothing_is_kept(self):
        status, answer = self.write([{"from": PAGE, "to": MEETING, "kind": "agenda"}])
        self.assertEqual(status, 400, answer)
        status, none = self.node(PAGE)
        self.assertEqual(status, 404, none)
        self.assertNotIn("out", none, "a page with no saved Dossier is not found, with no links")
        self.assertNotIn(PAGE[5:], json.dumps(self.node(MEETING)[1]))
        status, answer = self.write([{"from": self.agenda, "to": MEETING, "kind": "agenda"}])
        self.assertEqual(status, 400, answer)
        self.assertEqual(self.node(self.agenda)[1]["out"], [])
        self.assertEqual(self.person("/v1/t/bromigos/links", {"links": [{"from": MEETING, "to": "pr:app#3", "kind": "outcome"}]})[0], 400)

    def test_a_person_links_and_deletes(self):
        never = {"from": MEETING, "to": "page:pg_2123456789abcdefghjkmnpqrs", "kind": "outcome"}
        status, answer = self.person("/v1/t/bromigos/links", {"links": [never]})
        self.assertEqual((status, answer["results"][0]["result"]), (200, "linked"), answer)
        self.assertNotIn(never["to"][5:], json.dumps(self.node(MEETING, sub=MEMBER)[1]), "never saved: linked, shown to nobody")
        self.assertEqual(self.node(never["to"])[0], 404)
        self.assertEqual(self.person("/v1/t/bromigos/links/remove", never)[1]["result"], "removed")
        self.assertEqual(self.write([never])[1]["results"][0]["result"], "taken_back")
        link = {**never, "to": self.third}
        status, answer = self.person("/v1/t/bromigos/links", {"links": [link]})
        self.assertEqual((status, answer["results"][0]["result"]), (200, "linked"), answer)
        self.assertEqual([(o["kind"], o["by"]) for o in self.node(MEETING, sub=MEMBER)[1]["out"] if o["to"]["ref"] == link["to"][5:]],
                         [("outcome", "person")])
        status, gone = self.person("/v1/t/bromigos/links/remove", link)
        self.assertEqual((status, gone["result"]), (200, "removed"))
        self.assertEqual(self.node(link["to"])[1]["in"], [])
        self.assertNotIn(link["to"][5:], [o["to"]["ref"] for o in self.node(MEETING)[1]["out"]])
        self.assertEqual(self.person("/v1/t/bromigos/links/remove", link)[0], 404)
        self.assertEqual(self.write([link])[1]["results"][0]["result"], "taken_back", "the tick never puts back what a person took back")

    def test_a_company_sees_only_its_own_meeting_links(self):
        other = "meeting:calendar/zzz999yyy888@2026-12-03T10:00Z"
        self.assertEqual(self.write([{"from": other, "to": FILE, "kind": "agenda"}], tenant="example-co")[0], 200)
        self.assertEqual(self.node(other)[1]["out"], [], "bromigos sees none of example-co's")


if __name__ == "__main__":
    unittest.main()
