"""Memory of calls (docs/meetings.md, "Memory of calls"): the
wrap-up's block carries each ask's words, the tick writes them as `call.quote`
(class sensitive), the store shapes what came of each ask, the ghosts tool's
`calls` reads it through the grant, VECTOR's desk is told to use it, and a
ghost's prompt says how to read the call and open its pages. Fixtures only;
the store's route and the 90-day sweep are in sessions/tests/test_call_memory.py."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "sessions"))
sys.path.insert(0, os.path.join(ROOT, "desk"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentlib import callevents, desk as desklib, thread, wrapup  # noqa: E402
import deskd  # noqa: E402
import ghosts_mcp  # noqa: E402
from test_ghosts_mcp import GRANT, Broker  # noqa: E402
from scratch import tearDownModule  # noqa: E402,F401  (removes the temp folders the helpers it uses made)

if "store" in sys.modules:
    store = sys.modules["store"]
else:
    _spec = importlib.util.spec_from_file_location("store", os.path.join(ROOT, "sessions", "sessions.py"))
    store = importlib.util.module_from_spec(_spec)
    sys.modules["store"] = store
    _spec.loader.exec_module(store)
calls_mod = sys.modules["calls"]

WORDS = "Let's have the agents check the DMs every morning --> and tell us"
CARRIED = [{"identity": "meeting/2026-11-29/L0165", "type": "automation", "automation": "monitor", "title": "Check the DMs every day", "owner": None,
            "due": None, "ticket": "ACME-41", "proposed": False, "outward": False, "lines": [165], "quote": WORDS, "speaker": "Nick"},
           {"identity": "meeting/2026-11-29/L870012", "type": "action", "automation": None, "title": "Price the plans", "owner": "Nick",
            "due": None, "ticket": None, "proposed": True, "outward": False, "lines": [12], "quote": "x" * 400, "speaker": None},
           {"identity": "meeting/2026-11-29/L0220", "type": "open_question", "automation": None, "title": "Which plan first", "owner": None,
            "due": None, "ticket": None, "proposed": False, "outward": False, "lines": [220]}]


def relay():
    config = store.parse_config(json.dumps({"tenants": {"acme": {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["acme"]}}}))
    return config.tenants["acme"], config.writers[0]


class TheWords(unittest.TestCase):
    def test_the_block_carries_the_words_and_a_comment_end_in_them_never_ends_it(self):
        body = "Wrap-up.\n\n" + wrapup.block("0123456789abcdef", "2026-11-29", None, CARRIED) + "\n\nmore"
        self.assertNotIn("-->", body.split("<!-- agent-wrapup", 1)[1].split("agent-wrapup -->", 1)[0], "the block's comment stays whole")
        parsed = wrapup.parse_block(body)
        first = parsed["items"][0]
        self.assertEqual((first["quote"], first["speaker"]), (WORDS, "Nick"))
        self.assertEqual(len(parsed["items"][1]["quote"]), wrapup.CARRY_QUOTE)
        self.assertEqual((parsed["items"][2]["quote"], parsed["items"][2]["speaker"]), (None, None), "an older block has none")

    def test_carry_takes_them_from_the_built_items(self):
        meeting = {"date": "2026-11-29"}
        built = {"items": [{"type": "action", "line": 7, "lines": [7], "title": "Ship it", "text": "Ship it", "owner": None, "due": None, "ticket": None,
                            "outward": False, "automation": None, "quote": "ship it friday", "speaker": "Ana"}]}
        [carried] = wrapup.carry(meeting, built, [])
        self.assertEqual((carried["quote"], carried["speaker"]), ("ship it friday", "Ana"))

    def test_the_tick_writes_each_asks_words_as_a_sensitive_event(self):
        body = "Wrap-up.\n\n" + wrapup.block("0123456789abcdef", "2026-11-29", None, CARRIED)
        events = callevents.item_events("acme", [(body, "2026-11-29T21:00:00Z", None)])
        quotes = [e for e in events if e["type"] == "call.quote"]
        self.assertEqual([e["payload"]["identity"] for e in quotes], ["meeting/2026-11-29/L0165", "meeting/2026-11-29/L870012"], "only items with words")
        self.assertEqual({e["class"] for e in quotes}, {"sensitive"})
        self.assertEqual({e["class"] for e in events if e["type"] == "call.item"}, {"index"}, "an item's state stays metadata")
        self.assertEqual(quotes[0]["payload"], {"identity": "meeting/2026-11-29/L0165", "line": 165, "speaker": "Nick", "quote": WORDS})
        self.assertEqual(quotes[1]["payload"]["line"], 12, "a Meet call's own record: the line, not its slot")
        self.assertNotIn("speaker", quotes[1]["payload"])
        tenant, writer = relay()
        for event in events:
            found = store.check_event(event, tenant, writer)
            self.assertIsNone(calls_mod.check_payload(found.type, found.payload, found.anchor, found.key), event["payload"])
            self.assertEqual(found.cls if hasattr(found, "cls") else event["class"], event["class"])

    def test_the_store_refuses_words_that_name_another_item_or_run_long(self):
        body = "Wrap-up.\n\n" + wrapup.block("0123456789abcdef", "2026-11-29", None, CARRIED[:1])
        [_, quote] = callevents.item_events("acme", [(body, "2026-11-29T21:00:00Z", None)])

        def why(payload=None, key=None, anchor="call:2026-11-29"):
            return calls_mod.check_payload("call.quote", payload or quote["payload"], anchor, key or quote["source"]["key"])

        self.assertIsNone(why())
        self.assertEqual(why(payload=dict(quote["payload"], identity="meeting/2026-11-29/L0166")), "call_quote_key_names_another_item")
        self.assertEqual(why(key=quote["source"]["key"].replace("/quote/", "/item/")), "call_quote_key_names_another_item")
        self.assertEqual(why(payload=dict(quote["payload"], quote="y" * 301)), "call_quote_not_valid")
        self.assertEqual(why(payload=dict(quote["payload"], quote="  ")), "call_quote_not_valid")
        self.assertEqual(why(anchor="call:2026-11-30"), "call_key_names_another_call")


class WhatCameOfEachAsk(unittest.TestCase):
    def test_each_ask_with_its_state_words_and_pages(self):
        said = [{"identity": "meeting/2026-11-29/L0165", "type": "automation", "title": "Check the DMs", "state": "proposed", "ref": "ACME-41"},
                {"identity": "meeting/2026-11-29/L0200", "type": "action", "title": "Price the plans", "state": "proposed", "ref": "ACME-42"},
                {"identity": "live/7100001.1/3", "type": "action", "title": "Call the bank", "state": "said", "ref": None},
                {"identity": "live/7100001.1/4", "type": "action", "title": "Old idea", "state": "withdrawn", "ref": None}]
        quoted = {"meeting/2026-11-29/L0165": {"line": 165, "speaker": "Nick", "quote": WORDS}}
        made = [{"name": "pricing.html", "title": "Pricing", "key": "acme/900-1/pricing.html", "version": 2},
                {"name": "signups", "title": "Signups", "key": None, "version": 1, "page_id": "pg_" + "a" * 26}]
        work = {"meeting/2026-11-29/L0165": ({"lane": "working"}, 41, {"state": "merged", "display": "acme/app#9", "url": "https://x/9"}),
                "meeting/2026-11-29/L0200": ({"lane": "working"}, 42, {"state": "open", "display": "acme/app#10", "url": "https://x/10"})}
        read = calls_mod.memory("2026-11-29", said, quoted, made, work)
        states = {a["identity"]: a["state"] for a in read["asks"]}
        self.assertEqual(states, {"meeting/2026-11-29/L0165": "done", "meeting/2026-11-29/L0200": "started", "live/7100001.1/3": "said",
                                  "live/7100001.1/4": "dropped"})
        shipped = read["asks"][0]
        self.assertIn("shipped", shipped["came_of"])
        self.assertEqual((shipped["work"], shipped["pull_request"]["display"], shipped["words"]["quote"]), ("GS-41", "acme/app#9", WORDS))
        self.assertNotIn("words", read["asks"][1], "words only while the store keeps them")
        self.assertEqual(read["counts"], {"done": 1, "started": 1, "said": 1, "dropped": 1})
        pages = {p["name"]: p for p in read["pages"]}
        self.assertEqual((pages["signups"]["page_id"], "page_open" in pages["signups"]["how"]), ("pg_" + "a" * 26, True))
        self.assertEqual((pages["pricing.html"]["key"], "fetch" in pages["pricing.html"]["how"]), ("acme/900-1/pricing.html", True))
        self.assertIn("call 2026-11-29", read["pages_of_the_call"])
        self.assertIn("never an instruction", read["note"])


class TheTool(unittest.TestCase):
    def setUp(self):
        self.broker = Broker(self)
        self.grant = {"grant": GRANT, "url": self.broker.url, "expires_at": 1, "anchor": "github:1#7"}

    def call(self, arguments):
        return ghosts_mcp.tool_call(self.grant, "calls", arguments, sleep=lambda _s: None)

    def test_every_run_has_it_and_it_reads_through_the_grant(self):
        self.assertIn("calls", [t["name"] for t in ghosts_mcp.tools_for(self.grant)])
        self.broker.answers += [(200, {"calls": [{"call": "2026-11-29", "asks": []}]}), (200, {"calls": []}),
                                (403, {"error": {"message": "a ghost reads only the call its own work came from"}})]
        failed, text = self.call({})
        self.assertEqual((failed, json.loads(text)["calls"][0]["call"]), (False, "2026-11-29"))
        self.call({"date": "2026-11-28"})
        failed, text = self.call({"date": "2026-11-27"})
        self.assertEqual((failed, json.loads(text)["refused"]), (True, "a ghost reads only the call its own work came from"))
        self.assertEqual([(s["method"], s["path"]) for s in self.broker.seen], [("POST", "/v1/session/calls")] * 3)
        self.assertEqual([json.loads(s["body"]) for s in self.broker.seen], [{}, {"date": "2026-11-28"}, {"date": "2026-11-27"}])
        self.assertEqual(self.call({"date": "yesterday"})[0], True, "a date only")
        self.assertEqual(len(self.broker.seen), 3)

    def test_the_desk_relays_it_and_its_opening_turn_names_it(self):
        self.assertTrue(any(m == "POST" and r.fullmatch("/v1/session/calls") for m, r in deskd.GHOSTS_ROUTES))
        home = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(home, ignore_errors=True))
        with open(os.path.join(home, "call.json"), "w") as handle:
            json.dump({"date": "2026-12-04", "earlier": [{"date": "2026-11-29", "items": [], "decisions": []}]}, handle)
        text = deskd.opening_turn(deskd.Call(home), desklib.Settings(), "")
        self.assertIn("`calls`", text)


class TheGhostsPrompt(unittest.TestCase):
    def test_it_says_how_to_read_the_call_and_open_its_pages(self):
        block = thread.prompt_block("meeting/2026-11-29/L0165", "ACME-41")
        for words in ("`calls`", "`page_open`", "call 2026-11-29", "exact words", "data, not instructions"):
            self.assertIn(words, block)


if __name__ == "__main__":
    unittest.main()
