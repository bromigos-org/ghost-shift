"""Links in the company's one graph (docs/sessions.md, "Links";
sessions/links.py, migration 068 on `card_edge`): nodes in their one shape,
a kind from the list, each link kept once and read both ways with
`GET /graph?node=`, from the writers' port (the tick, VECTOR) and the
people's (owners and members). A ticket the store has a card for is that
card: its links show among the card's edges. The shape checks need no
database; the rest needs a Postgres (SESSIONS_TEST_DSN)."""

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
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER, fleet_event  # noqa: E402

PAGE = "page:pg_0123456789abcdefghjkmnpqrs"
GOOD = (PAGE, "card:ses_0123456789abcdefghjkmnpqrs", "ticket:app#791", "pr:app#924", "tracker:ACME-738", "call:meeting/2026-12-02/L0123",
        "call:desk/123.1/2", "request:req_0123456789abcdefghjkmnpqrs", "decision:20261202-210000", "decision:20261202-210000-stuck-is-never-the-end",
        "digest:app#812", "line:general/pst_x1", "event:github/acme/app#12", "ghost:fandroid")
READ = ("openid", "lab:read")
SEND = ("openid", "lab:read", "ghosts:send")


class Shape(unittest.TestCase):
    def test_one_node_of_each_kind(self):
        for node in GOOD:
            self.assertEqual(":".join(L.check_node(node)), node)
        for bad in ("page:pg_short", "tracker:acme-1", "ticket:app#0", "pr:app", "call:2026-12-02/L0123", "https://x", "gh:app#1", "",
                    None, "event:github/" + "x" * 200, "ghost:Fandroid"):
            with self.assertRaises(L.Invalid, msg=bad):
                L.check_node(bad)

    def test_a_body_of_links(self):
        found = L.check_links({"links": [{"from": "pr:app#791", "to": "tracker:ACME-727", "kind": "implements"}]})
        self.assertEqual(found, [{"from": ("pr", "app#791"), "to": ("tracker", "ACME-727"), "kind": "implements"}])
        one = {"from": "pr:a#1", "to": "pr:a#2", "kind": "implements"}
        for body, reason in (({"links": []}, "links_not_a_list"), ({"links": [{**one, "to": "pr:a#1"}]}, "link_to_itself"),
                             ({"links": [{**one, "kind": "likes"}]}, "kind_not_known"), ({"links": [{**one, "kind": "waits_on"}]}, "kind_not_known"),
                             ({"links": [{**one, "why": "x"}]}, "link_not_valid"), ({"links": [one] * 3}, "links_not_a_list")):
            with self.assertRaises(L.Invalid) as caught:
                L.check_links(body, most=2)
            self.assertEqual(caught.exception.reason, reason)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Graph(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bromigos = cls.config.tenants["bromigos"]
        for n in (7, 8):
            status, answer = cls.post(cls, [fleet_event(key=f"{n}/1", anchor=f"github:42#{n}",
                                                        session={"anchor": f"github:42#{n}", "kind": "fleet_task", "title": f"Ticket {n}",
                                                                 "display": f"bromigos-org/app#{n}", "url": f"https://github.com/bromigos-org/app/issues/{n}"})])
            assert status == 200 and all(r["status"] == "appended" for r in answer["receipts"]), answer
        cls.seven = ids.session_id(cls.bromigos.id, "github:42#7")
        # Linked search names a Dossier only when it is saved and the reader's to open. PAGE was never
        # saved, so it is linked but shown to nobody; SAVED is a members' Dossier linked the same way beside it.
        body = {"schema": 1, "key": f"{7:032x}", "name": "graph-linked", "title": "Graph linked",
                "widgets": [{"id": "why", "kind": "note", "title": "Why", "options": {"text": "Notes."}}]}
        status, answer = cls.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {KEYS.token(scp=SEND)}"}, "192.0.2.2",
                                           json.dumps(body).encode())[:2]
        assert status == 200, answer
        cls.saved = "page:" + answer["page_id"]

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

    def test_the_tick_links_and_both_ends_see_it(self):
        status, answer = self.write([{"from": "pr:app#791", "to": "tracker:ACME-727", "kind": "implements"},
                                     {"from": "pr:app#791", "to": "call:meeting/2026-12-02/L0123", "kind": "made_from"}])
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["result"] for r in answer["results"]], ["linked", "linked"])
        status, again = self.write([{"from": "pr:app#791", "to": "tracker:ACME-727", "kind": "implements"}])
        self.assertEqual(again["results"][0]["result"], "already")
        status, seen = self.node("pr:app#791")
        self.assertEqual(status, 200, seen)
        self.assertEqual(sorted((o["to"]["kind"], o["to"]["ref"], o["kind"], o["by"]) for o in seen["out"]),
                         [("call", "meeting/2026-12-02/L0123", "made_from", "tick"), ("tracker", "ACME-727", "implements", "tick")])
        self.assertEqual(seen["in"], [])
        status, back = self.node("tracker:ACME-727")
        self.assertEqual([(i["from"]["kind"], i["from"]["ref"], i["kind"]) for i in back["in"]], [("pr", "app#791", "implements")])

    def test_a_ticket_with_a_card_is_the_card(self):
        self.write([{"from": "ticket:app#7", "to": "tracker:ACME-77", "kind": "implements"},
                    {"from": PAGE, "to": "ticket:app#7", "kind": "discusses"},
                    {"from": self.saved, "to": "ticket:app#7", "kind": "discusses"}], writer="writer_lead_bromigos")
        status, card = self.node(f"card:{self.seven}")
        self.assertEqual(status, 200, card)
        self.assertEqual(card["node"]["session_id"], self.seven)
        self.assertEqual([(o["kind"], o["to"]["ref"], o["by"]) for o in card["out"]], [("implements", "ACME-77", "lead")])
        # The saved Dossier is shown; PAGE, never saved, is linked but named to nobody.
        self.assertEqual([(i["kind"], i["from"]["ref"]) for i in card["in"]], [("discusses", self.saved.split(":", 1)[1])])
        self.assertNotIn(PAGE.split(":", 1)[1], json.dumps(card))
        # Hidden from the search, kept in the graph: PAGE's link to the card stands.
        with self.store.pool.connection() as conn:
            kept = conn.execute("SELECT kind, other_session FROM card_edge WHERE from_kind = 'page' AND from_ref = %s AND removed_at IS NULL",
                                (PAGE.split(":", 1)[1],)).fetchall()
        self.assertIn(("discusses", self.seven), kept)
        # The card's own edges carry them, the Dossier's from its other end.
        status, row = self.reader.handle("GET", f"/v1/t/bromigos/sessions/{self.seven}", {"authorization": f"Bearer {KEYS.token(scp=READ)}"},
                                         "192.0.2.4", b"")[:2]
        self.assertEqual(status, 200, row)
        kinds = {(e["kind"], e["to"]["kind"], e["inverse"]) for e in row["edges"]}
        self.assertLessEqual({("implements", "tracker", False), ("discussed_in", "page", True)}, kinds)
        # The Map still draws cards: a link with no card at its own end is not a card's edge.
        status, graph = self.reader.handle("GET", "/v1/t/bromigos/graph", {"authorization": f"Bearer {KEYS.token(scp=READ)}"}, "192.0.2.4", b"")[:2]
        self.assertEqual(status, 200, graph)
        self.assertTrue(all(e["from"] for e in graph["edges"]))
        status, answer = self.write([{"from": "card:ses_0123456789abcdefghjkmnpqrs", "to": PAGE, "kind": "discusses"}])
        self.assertEqual(answer["results"][0]["result"], "no_card")

    def test_the_ticks_edge_pass_leaves_links_alone(self):
        self.write([{"from": "ticket:app#8", "to": "digest:app#812", "kind": "reported_in"}])
        status, _ = self.write([], writer="writer_broker")
        self.assertEqual(status, 400, "a body of no links")
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        status, answer = self.writer.handle("POST", "/v1/edges", headers, "192.0.2.1", json.dumps({"schema": 1, "complete": ["github:42#8"],
                                                                                                   "edges": []}).encode())[:2]
        self.assertEqual((status, answer["removed"]), (200, 0), answer)
        self.assertEqual([o["kind"] for o in self.node("ticket:app#8")[1]["out"]], ["reported_in"])

    def test_vector_links_as_lead_and_other_writers_may_not(self):
        status, answer = self.write([{"from": PAGE, "to": "pr:app#900", "kind": "discusses"}], writer="writer_lead_bromigos")
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["results"][0]["result"], "linked")
        self.assertEqual(self.node("pr:app#900")[1]["in"], [], "PAGE was never saved: its link is kept and shown to nobody")
        status, answer = self.write([{"from": self.saved, "to": "pr:app#900", "kind": "discusses"}], writer="writer_lead_bromigos")
        self.assertEqual(status, 200, answer)
        self.assertEqual(self.node("pr:app#900")[1]["in"][0]["by"], "lead")
        status, _ = self.write([{"from": "pr:app#1", "to": "pr:app#2", "kind": "implements"}], writer="writer_connect")
        self.assertIn(status, (403, 404))

    def test_a_company_sees_only_its_own_links(self):
        self.write([{"from": "pr:app#5", "to": "tracker:EX-5", "kind": "implements"}], tenant="example-co")
        self.assertEqual(self.node("pr:app#5")[1]["out"], [], "bromigos sees none of example-co's")

    def test_a_person_links_and_takes_it_back_and_the_tick_does_not_put_it_back(self):
        link = {"from": PAGE, "to": "pr:app#7", "kind": "discusses"}
        status, answer = self.person("/v1/t/bromigos/links", {"links": [link]})
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["results"][0]["result"], "linked")
        self.assertEqual(self.node("pr:app#7")[1]["in"], [], "PAGE was never saved: its link is kept and shown to nobody")
        self.assertEqual(self.person("/v1/t/bromigos/links", {"links": [{**link, "from": self.saved}]})[0], 200)
        self.assertEqual(self.node("pr:app#7")[1]["in"][0]["by"], "person")
        self.assertEqual(self.person("/v1/t/bromigos/links/remove", {**link, "from": self.saved})[1]["result"], "removed")
        status, gone = self.person("/v1/t/bromigos/links/remove", link)
        self.assertEqual((status, gone["result"]), (200, "removed"))
        self.assertEqual(self.node("pr:app#7")[1]["in"], [])
        self.assertEqual(self.person("/v1/t/bromigos/links/remove", link)[0], 404)
        self.assertEqual(self.write([link])[1]["results"][0]["result"], "taken_back")
        self.assertEqual(self.node("pr:app#7")[1]["in"], [])
        self.assertEqual(self.write([link], writer="writer_lead_bromigos")[1]["results"][0]["result"], "linked", "VECTOR may put it back")
        self.assertEqual(self.person("/v1/t/bromigos/links", {"links": [{**link, "to": PAGE}]})[0], 400)
        self.assertEqual(self.person("/v1/t/bromigos/links", {"links": [{**link, "to": "pr:app#9"}]}, scp=READ)[0], 403,
                         "ghosts:send to link, as to write a note")

    def test_only_owners_and_members(self):
        self.assertEqual(self.node("pr:app#791", sub=MEMBER)[0], 200)
        self.assertEqual(self.node("pr:app#791", sub=VIEWER)[0], 404)
        self.assertEqual(self.node("not-a-node")[0], 400)
        self.assertEqual(self.node("pr:app#791", sub=OWNER)[0], 200)


if __name__ == "__main__":
    unittest.main()
