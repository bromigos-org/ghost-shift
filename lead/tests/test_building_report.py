"""What the lead's building pass says of the builder lane (lead/building.py `report`;
docs/lead.md, "Starting builders"; control#5034): how many cards are eligible, how
many are held and why, and how many builders it started, without changing which
builders it asks for.

The stand-in store answers a start as the store does, in the store's own order
(sessions/sessions.py `Store.builder_ask`): a company with no builders setting
refuses every write `403 not_enabled` and lists nothing (`builders.NOT_ENABLED`,
`Store.builders_due`); the same key again is `202 duplicate`, or `409 conflict`
for another op (`builders.asked_before`); a founders' card or one waiting for
approval is `403 reserved` (`Store._builder_card`); a card not provably the
owner's or the system's is `403 not_the_owners_card` (`Store._builder_theirs`,
`builders.NOT_SHOWN_CARD`); a card with a builder open is `409 already`; and the store's caps are `429 too_many` with the caps' own words
(sessions/builders.py `caps`, MAX_OPEN and MAX_STARTS_A_DAY). Each ask is held
to the store's shape (sessions/builders.py `check_ask`), and a malformed one is
`400 bad_request`."""

import http.server
import json
import os
import threading
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import importlib.util  # noqa: E402
import building  # noqa: E402

_spec = importlib.util.spec_from_file_location("store_builders_report", os.path.join(os.path.dirname(os.path.dirname(HERE)), "sessions", "builders.py"))
B = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(B)
import lead  # noqa: E402
import test_lead as T  # noqa: E402

LANE = "A builder takes it: work on the engine or the lab"


def card(ref, kind="engine"):
    return {"card": ref, "title": f"Card {ref}", "kind": kind, "waits_for": LANE, "at": None}


def err(code, message):
    return {"error": {"code": code, "message": message}}


TRUNCATED = object()      # an answer whose body breaks off: a chunked body that ends inside its first chunk


class Server:
    """The stand-in store's HTTP side, as test_lead.Server, and HTTP/1.1 so an answer can break off mid-body."""

    def __init__(self, case, answer):
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def handle_one(self):
                length = int(self.headers.get("Content-Length") or 0)
                status, payload, kind = answer(self.command, self.path, self.rfile.read(length) if length else b"")
                self.send_response(status)
                self.send_header("Content-Type", kind)
                if payload is TRUNCATED:
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    self.wfile.write(b'40\r\n{"error":{"co')
                    self.close_connection = True
                    return
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = handle_one

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


class Report(T.Base):
    def setUp(self):
        super().setUp()
        self.due = {"schema": 1, "open": 0, "start": [card("ticket 1"), card("ticket 2"), card("ticket 3")], "queue": [],
                    "eligible": 3, "held": {"tracker_item": 188, "other_kind": 0, "not_provable": 2, "builder_open": 0, "no_ref": 0, "over_list": 0}}
        self.reserved, self.busy, self.unprovable, self.truncated = set(), set(), set(), set()
        self.enabled, self.off_after_listing = True, False
        self.store_open, self.started_today = 0, 0
        self.asked, self.keys = [], {}
        self.store = Server(self, self.answer_store)
        with open(os.path.join(self.dir.name, "writer"), "w") as handle:
            handle.write("w" * 40 + "\n")
        self.settings = lead.parse_settings(json.dumps(self.settings_dict(sessions_url=self.store.url,
                                                                          sessions_token_file=os.path.join(self.dir.name, "writer"))))
        self.lead = self.make(self.settings)

    def reply(self, status, body):
        return status, json.dumps(body).encode(), "application/json"

    def answer_store(self, method, path, body):
        if path == "/v1/builders/due" and method == "GET":
            return self.reply(200, self.due if self.enabled else {"schema": 1, "start": [], "queue": [], "open": 0, "eligible": 0, "held": {}})
        if path == "/v1/builders" and method == "POST":
            asked = B.check_ask(json.loads(body))
            if asked is None:
                return self.reply(400, err("bad_request", "not an ask"))
            self.asked.append(asked)
            if not self.enabled or self.off_after_listing:
                return self.reply(*B.NOT_ENABLED)
            if asked["key"] in self.keys:
                if self.keys[asked["key"]] != asked["op"]:
                    return self.reply(409, err("conflict", "this key was used for another ask"))
                return self.reply(202, {"schema": 1, "status": "duplicate", "ask_id": "bda_" + "2" * 26, "op": asked["op"], "by": "lead", "say": "x"})
            if asked["op"] == "start":
                if asked["card"] in self.truncated:
                    return 403, TRUNCATED, "application/json"
                if asked["card"] in self.reserved:
                    return self.reply(403, {**err("reserved", "it waits in the intake for an owner to accept or decline it"), "say": "x"})
                if asked["card"] in self.unprovable:
                    return self.reply(*B.NOT_SHOWN_CARD)
                if asked["card"] in self.busy:
                    return self.reply(409, {**err("already", "a builder is open on this card"), "say": "x"})
                if self.store_open >= B.MAX_OPEN:
                    return self.reply(429, err("too_many", f"{B.MAX_OPEN} builders are open in this company already: one must end first"))
                if self.started_today >= B.MAX_STARTS_A_DAY:
                    return self.reply(429, err("too_many", f"{B.MAX_STARTS_A_DAY} builders were asked for in the last 24 hours: the next one waits"))
                self.store_open += 1
                self.started_today += 1
            self.keys[asked["key"]] = asked["op"]
            return self.reply(202, {"schema": 1, "status": "queued", "ask_id": "bda_" + "3" * 26, "op": asked["op"], "by": "lead", "say": "x"})
        return self.reply(404, err("not_found", "no such route"))

    def reports(self):
        return [json.loads(line) for line in self.lines if '"result":"report"' in line]

    def test_counts_eligible_held_and_started(self):
        self.assertEqual(self.lead.building.pass_once(), {"started": 2, "queued": 0, "refused": 0})
        self.assertEqual(self.lead.building.report,
                         {"eligible": 3, "held": {"tracker_item": 188, "not_provable": 2, "per_pass": 1}, "started": 2, "open": 2})
        [line] = self.reports()
        self.assertEqual((line["event"], line["eligible"], line["started"], line["held"]),
                         ("building", 3, 2, {"tracker_item": 188, "not_provable": 2, "per_pass": 1}), "one log line says it")

    def test_an_approval_hold_is_counted_as_approval_and_dispatch_goes_on(self):
        self.reserved = {"ticket 1"}
        self.assertEqual(self.lead.building.pass_once(), {"started": 1, "queued": 0, "refused": 1})
        self.assertEqual([a["card"] for a in self.asked], ["ticket 1", "ticket 2"], "the same asks as before: two a pass, in order")
        self.assertEqual(self.lead.building.report["held"], {"tracker_item": 188, "not_provable": 2, "approval": 1, "per_pass": 1})
        self.assertEqual(self.lead.building.report["started"], 1)

    def test_every_card_on_approval_hold_starts_nothing(self):
        self.reserved = {"ticket 1", "ticket 2", "ticket 3"}
        self.assertEqual(self.lead.building.pass_once(), {"started": 0, "queued": 0, "refused": 2})
        self.assertEqual(self.lead.building.report["held"], {"tracker_item": 188, "not_provable": 2, "approval": 2, "per_pass": 1})
        self.assertEqual(self.lead.building.report["started"], 0)

    def test_exhausted_capacity_in_the_pass_asks_nothing_and_says_so(self):
        self.due["open"] = building.MAX_OPEN
        self.assertEqual(self.lead.building.pass_once(), {"started": 0, "queued": 0, "refused": 0})
        self.assertEqual(self.asked, [], "no ask while three builders are open, as before")
        self.assertEqual(self.lead.building.report,
                         {"eligible": 3, "held": {"tracker_item": 188, "not_provable": 2, "capacity": 3}, "started": 0, "open": building.MAX_OPEN})

    def test_capacity_reached_mid_pass_holds_the_rest(self):
        self.due["open"] = building.MAX_OPEN - 1
        self.assertEqual(self.lead.building.pass_once(), {"started": 1, "queued": 0, "refused": 0})
        self.assertEqual([a["card"] for a in self.asked], ["ticket 1"], "the third open builder stops the asks, as before")
        self.assertEqual(self.lead.building.report["held"], {"tracker_item": 188, "not_provable": 2, "capacity": 2})

    def test_the_stores_own_caps_are_capacity(self):
        self.started_today = B.MAX_STARTS_A_DAY
        self.assertEqual(self.lead.building.pass_once(), {"started": 0, "queued": 0, "refused": 2})
        self.assertEqual([a["card"] for a in self.asked], ["ticket 1", "ticket 2"], "asked as before; the store refused both")
        self.assertEqual(self.lead.building.report["held"], {"tracker_item": 188, "not_provable": 2, "capacity": 2, "per_pass": 1})

    def test_a_builder_open_and_a_repeat_ask_have_their_own_reasons(self):
        self.busy = {"ticket 1"}
        self.lead.building.pass_once()
        self.assertEqual(self.lead.building.report["held"], {"tracker_item": 188, "not_provable": 2, "builder_open": 1, "per_pass": 1})
        self.asked.clear()
        self.assertEqual(self.lead.building.pass_once(), {"started": 0, "queued": 0, "refused": 1}, "the same day: the same asks")
        self.assertEqual(self.lead.building.report["held"], {"tracker_item": 188, "not_provable": 2, "builder_open": 1, "asked_today": 1, "per_pass": 1})

    def test_a_card_not_provably_the_owners_is_held_as_not_provable(self):
        self.unprovable = {"ticket 1"}
        self.assertEqual(self.lead.building.pass_once(), {"started": 1, "queued": 0, "refused": 1})
        self.assertEqual([a["card"] for a in self.asked], ["ticket 1", "ticket 2"], "the same asks as before")
        self.assertEqual(self.lead.building.report["held"], {"tracker_item": 188, "not_provable": 3, "per_pass": 1})

    def test_a_company_with_no_builders_lists_and_starts_nothing(self):
        self.enabled = False
        self.assertEqual(self.lead.building.pass_once(), {"started": 0, "queued": 0, "refused": 0})
        self.assertEqual(self.asked, [])
        self.assertEqual(self.lead.building.report, {"eligible": 0, "held": {}, "started": 0, "open": 0})

    def test_builders_turned_off_after_the_list_are_held_as_not_enabled(self):
        self.off_after_listing = True      # the setting removed between the store's list and the pass's asks
        self.assertEqual(self.lead.building.pass_once(), {"started": 0, "queued": 0, "refused": 2})
        self.assertEqual(self.lead.building.report["held"], {"tracker_item": 188, "not_provable": 2, "not_enabled": 2, "per_pass": 1})

    def test_a_refusal_whose_body_breaks_off_is_held_and_the_pass_goes_on(self):
        self.truncated = {"ticket 1"}
        self.due["queue"] = [{"builder_id": "bld_" + "1" * 26, "pr": "bromigos-org/lab-infra#1260", "card": "ticket 330"}]
        self.assertEqual(self.lead.building.pass_once(), {"started": 1, "queued": 1, "refused": 1})
        self.assertEqual([a["card"] for a in self.asked if a["op"] == "start"], ["ticket 1", "ticket 2"])
        self.assertEqual(self.lead.building.report["held"], {"tracker_item": 188, "not_provable": 2, "refused": 1, "per_pass": 1})

    def test_an_older_store_with_no_counts_is_read_as_its_list(self):
        del self.due["eligible"], self.due["held"]
        self.lead.building.pass_once()
        self.assertEqual(self.lead.building.report, {"eligible": 3, "held": {"per_pass": 1}, "started": 2, "open": 2})

    def test_counts_out_of_shape_are_left_out(self):
        self.due["eligible"] = -4
        self.due["held"] = {"tracker_item": "many", "Bad Reason": 3, "no_ref": True, "builder_open": 2}
        self.lead.building.pass_once()
        self.assertEqual(self.lead.building.report, {"eligible": 3, "held": {"builder_open": 2, "per_pass": 1}, "started": 2, "open": 2})


if __name__ == "__main__":
    unittest.main()
