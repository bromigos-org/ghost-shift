"""The tracker for the session store (agentlib/trackerindex.py, the session
step's `tracker_events`): the account broker's index turned into events the
store itself accepts (sessions/sessions.py `check_event` and sessions/
tracker.py `check_payload`), metadata only, with a closing `tracker.synced`
per project, and a broker without an index or with a refusal only a warning.
No network."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import unittest
from unittest import mock

import fake_github as fg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "sessions"))

import session_tick  # noqa: E402
from agentlib import sessionids, trackerindex  # noqa: E402

if "store" in sys.modules:
    store = sys.modules["store"]
else:
    _spec = importlib.util.spec_from_file_location("store", os.path.join(ROOT, "sessions", "sessions.py"))
    store = importlib.util.module_from_spec(_spec)
    sys.modules["store"] = store
    _spec.loader.exec_module(store)
store_tracker = sys.modules["tracker"]

TENANT = "acme"
ITEM, ITEM2, PROPOSAL = "0d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e", "0d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2f", "0d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d30"
CYCLE, MODULE = "2d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e", "3d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e"
GHOSTS = {"tsarina", "koschei"}


def document(**changes) -> dict:
    project = {
        "identifier": "ACME", "id": "1d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e", "complete": True,
        "items": [
            {"item": ITEM, "ref": "ACME-7", "url": "https://plane.example/acme/browse/ACME-7/", "title": "Fix the parser\non empty input", "state": "Todo",
             "group": "unstarted", "priority": "high", "due": "2026-12-04", "start": None, "cycle": CYCLE, "modules": [MODULE, "not-a-module"],
             "labels": ["ghost-ready", "repo:app", "ghost-ready"],
             "assignees": [{"kind": "person", "ghost": None, "name": "nick"}, {"kind": "ghost", "ghost": "tsarina", "name": None},
                           {"kind": "ghost", "ghost": "nightjar", "name": None}],
             "description": "never sent on", "updated_at": "2026-11-29T10:00:00Z"},
            {"item": ITEM2, "ref": "ACME-8", "title": "Done this week", "state": "Done", "group": "completed", "assignees": []},
            {"item": "not-a-uuid", "ref": "ACME-9", "title": "x"},
        ],
        "cycles": [{"cycle": CYCLE, "name": "Cycle 2", "start": "2026-11-24", "end": "2026-12-08", "total": 12, "done": 5}],
        "modules": [{"module": MODULE, "name": "Command Center", "status": "in-progress", "start": None, "target": "2026-12-20", "total": 20, "done": 4,
                     "lead": {"kind": "person", "ghost": None, "name": "nick"}}],
        "intake": [{"item": PROPOSAL, "ref": "ACME-40", "title": "Proposal: cache the index", "status": "pending",
                    "by": {"kind": "ghost", "ghost": "koschei", "name": None}, "url": None}],
    }
    project.update(changes)
    return {"schema": 1, "kind": "plane", "workspace": "acme", "web": "https://plane.example", "projects": [project]}


def relay():
    config = store.parse_config(json.dumps({"tenants": {TENANT: {}}, "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": [TENANT]}}}))
    return config.tenants[TENANT], config.writers[0]


class Mapping(unittest.TestCase):
    def events(self, doc=None, word="20261129T100000Z-42"):
        return trackerindex.index_events(TENANT, "plane", doc or document(), word, "America/Los_Angeles", fg.NOW, GHOSTS.__contains__)

    def test_every_event_is_one_the_store_takes(self):
        tenant, writer = relay()
        events = self.events()
        self.assertEqual([e["type"] for e in events], ["tracker.cycle", "tracker.module", "tracker.item", "tracker.item", "tracker.item", "tracker.synced"])
        for event in events:
            checked = store.check_event(event, tenant, writer)
            self.assertEqual((checked.kind, checked.anchor), ("tracker", "tracker:plane/ACME"))
            self.assertIsNone(store_tracker.check_payload(event["type"], checked.payload, checked.anchor, checked.key, frozenset(GHOSTS)), event)
        self.assertEqual(events[0]["session"]["id"], sessionids.session_id(sessionids.tenant_id(TENANT), "tracker:plane/ACME"))

    def test_metadata_only(self):
        events = self.events()
        text = json.dumps(events)
        self.assertNotIn("never sent on", text)
        self.assertNotIn("description", text)
        first = events[2]["payload"]
        self.assertEqual(first["title"], "Fix the parser on empty input", "one line")
        self.assertEqual(first["modules"], [MODULE], "only modules the index named")
        self.assertEqual(first["labels"], ["ghost-ready", "repo:app"])
        self.assertEqual(first["assignees"], [{"kind": "person", "ghost": None, "name": "nick"}, {"kind": "ghost", "ghost": "tsarina", "name": None},
                                              {"kind": "ghost", "ghost": None, "name": None}], "a ghost the roster does not know is any ghost")
        proposal = events[4]["payload"]
        self.assertEqual((proposal["group"], proposal["intake"], proposal["assignees"][0]["ghost"]), ("triage", "pending", "koschei"))
        synced = events[-1]["payload"]
        self.assertEqual((synced["complete"], synced["items"], synced["cycles"], synced["modules"], synced["timezone"]),
                         (True, 3, 1, 1, "America/Los_Angeles"))

    def test_a_linear_team_s_projects_and_its_own_line_reach_the_store_named(self):
        # As broker/linear.py `index` answers since 2 Dec 2026: the team itself is the module of
        # its issues that no Linear project holds, with the team's name; each project a module.
        team, project = "11111111-1111-4111-8111-111111111111", "77777777-7777-4777-8777-77777777777a"
        module = {"status": None, "start": None, "target": None, "total": None, "done": None, "lead": None}
        item = {"ref": "ENG-7", "title": "Linear ENG-7", "state": "Todo", "group": "unstarted", "assignees": [], "labels": [], "link_only": True,
                "url": "https://linear.app/globex/issue/ENG-7"}
        doc = {"schema": 1, "kind": "linear", "workspace": "globex", "web": "https://linear.app", "projects": [{
            "identifier": "ENG", "id": team, "cycles": [], "intake": [], "complete": True,
            "modules": [{"module": team, "name": "Globex Engineering", **module}, {"module": project, "name": "Founder exports", **module, "status": "in-progress"}],
            "items": [dict(item, item="66666666-6666-4666-8666-66666666666a", modules=[project]),
                      dict(item, item="66666666-6666-4666-8666-66666666666b", ref="ENG-8", modules=[team])]}]}
        tenant, writer = relay()
        events = trackerindex.index_events(TENANT, "linear", doc, "p1", None, fg.NOW, GHOSTS.__contains__)
        self.assertEqual({e["payload"]["module"]: e["payload"]["name"] for e in events if e["type"] == "tracker.module"},
                         {team: "Globex Engineering", project: "Founder exports"})
        self.assertEqual({e["payload"]["ref"]: e["payload"]["modules"] for e in events if e["type"] == "tracker.item"}, {"ENG-7": [project], "ENG-8": [team]})
        for event in events:
            checked = store.check_event(event, tenant, writer)
            self.assertIsNone(store_tracker.check_payload(event["type"], checked.payload, checked.anchor, checked.key, frozenset(GHOSTS)), event)

    def test_a_hub_mirror_names_its_linear_ticket(self):
        linear_id = "9d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e"
        doc = document()
        doc["projects"][0]["items"][0].update(mirror_of={"tracker": "linear", "item": linear_id}, link_only=False)
        doc["projects"][0]["items"][1].update(mirror_of={"tracker": "linear", "item": "8d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e"}, link_only=True)
        events = trackerindex.index_events(TENANT, "plane", doc, "w", "UTC", fg.NOW, GHOSTS.__contains__, refs={"linear": {linear_id: "ENG-1911"}},
                                           urls={"linear": lambda ref: f"https://linear.app/globex/issue/{ref}"})
        named, unnamed = events[2]["payload"], events[3]["payload"]
        self.assertEqual(named["mirror_of"], {"tracker": "linear", "ref": "ENG-1911", "url": "https://linear.app/globex/issue/ENG-1911"})
        self.assertIs(named["link_only"], False)
        self.assertNotIn("mirror_of", unnamed, "a mirror no ledger line names has no reference")
        self.assertIs(unnamed["link_only"], True)
        self.assertNotIn("mirror_of", events[4]["payload"], "not a mirror: nothing said")
        tenant, writer = relay()
        for event in events:
            checked = store.check_event(event, tenant, writer)
            self.assertIsNone(store_tracker.check_payload(event["type"], checked.payload, checked.anchor, checked.key, frozenset(GHOSTS)), event)

    def test_card_words_reach_the_proposal_they_were_filed_as(self):
        cards = [{"project": "ACME", "title": "Proposal: cache the index", "what": "Keep the index in memory between ticks.", "why_you": None,
                  "checked": "Small: about 40 lines."},
                 {"project": "OTHER", "title": "Fix the parser on empty input", "what": "Another project's.", "why_you": None, "checked": None}, "junk"]
        events = trackerindex.index_events(TENANT, "plane", document(), "w", "UTC", fg.NOW, GHOSTS.__contains__, cards=cards)
        proposal, first = events[4]["payload"], events[2]["payload"]
        self.assertEqual(proposal["card"], {"what": "Keep the index in memory between ticks.", "why_you": None, "checked": "Small: about 40 lines."})
        self.assertNotIn("card", first, "only the same project and title")
        tenant, writer = relay()
        checked = store.check_event(events[4], tenant, writer)
        self.assertIsNone(store_tracker.check_payload(events[4]["type"], checked.payload, checked.anchor, checked.key, frozenset(GHOSTS)))
        self.assertEqual(checked.payload["card"]["checked"], "Small: about 40 lines.", "the store takes it")

    def test_an_older_store_gets_the_item_without_its_card_and_takes_it_later(self):
        """Merge before the pin is safe: a store from before `card` refuses
        the record for that key, the tick sends it once more without it (one
        line says so), and a pinned store takes the card itself. The stand-in
        is the store's own check, with the allowlist it had before."""
        cards = [{"project": "ACME", "title": "Proposal: cache the index", "what": "Keep the index in memory between ticks.", "why_you": None,
                  "checked": None}]
        events = trackerindex.index_events(TENANT, "plane", document(), "w", "UTC", fg.NOW, GHOSTS.__contains__, cards=cards)
        tenant, writer = relay()
        seen = []

        def answer(request, max_bytes, timeout):
            batch = json.loads(request.data)["events"]
            receipts = []
            for event in batch:
                seen.append(event)
                try:
                    store.check_event(event, tenant, writer)
                    receipts.append({"status": "appended"})
                except store.Invalid as invalid:
                    receipts.append({"status": "refused", "reason": invalid.reason})
            return 200, {"receipts": receipts}

        older = {k: v for k, v in store.PAYLOADS["tracker.item"].items() if k != "card"}
        with mock.patch.dict(store.PAYLOADS, {"tracker.item": older}), \
                mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer), \
                mock.patch("builtins.print") as said:
            counts = session_tick.send("http://broker:8080", events)
        self.assertEqual(counts, {"appended": len(events)}, "nothing refused for good")
        closed = sum(e["type"] == "tracker.synced" for e in events)
        resent = seen[len(events) - closed:-closed]
        self.assertEqual([(e["type"], "card" in e["payload"]) for e in resent], [("tracker.item", False)])
        self.assertEqual({e["type"] for e in seen[-closed:]}, {"tracker.synced"}, "each pass is closed after the item sent again")
        self.assertNotEqual(resent[0]["source"]["key"], events[4]["source"]["key"], "keyed by what is left")
        self.assertIn("older than this tick", said.call_args[0][0])
        self.assertIn("card", said.call_args[0][0])
        # The pinned store: taken as it is, nothing sent twice.
        seen.clear()
        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer):
            self.assertEqual(session_tick.send("http://broker:8080", events), {"appended": len(events)})
        self.assertEqual(len(seen), len(events))
        self.assertIsNone(session_tick.older_store_copy(events[4], "anchor_not_valid"), "only a newer key's refusal")

    def test_handed_to_any_ghost_is_carried_when_the_broker_says(self):
        doc = document()
        doc["projects"][0]["items"][0]["handed"] = True
        doc["projects"][0]["items"][1]["handed"] = "yes"
        events = self.events(doc)
        items = [e["payload"] for e in events if e["type"] == "tracker.item"]
        self.assertIs(items[0]["handed"], True)
        self.assertNotIn("handed", items[1], "only a yes or a no")
        tenant, writer = relay()
        checked = store.check_event(next(e for e in events if e["type"] == "tracker.item"), tenant, writer)
        self.assertIsNone(store_tracker.check_payload("tracker.item", checked.payload, checked.anchor, checked.key, frozenset(GHOSTS)))

    def test_the_day_it_was_filed_waits_for_a_store_that_takes_it(self):
        import session_tick
        doc = document()
        doc["projects"][0]["items"][0]["filed"] = "2026-12-08"
        doc["projects"][0]["items"][1]["filed"] = "2026-02-30"
        items = [e for e in self.events(doc) if e["type"] == "tracker.item"]
        self.assertEqual(items[0]["payload"]["filed"], "2026-12-08")
        self.assertNotIn("filed", items[1]["payload"])
        tenant, writer = relay()
        store.check_event(items[0], tenant, writer)
        carded = dict(items[0], payload={**items[0]["payload"], "card": {"what": "x"}})
        older = session_tick.older_store_copy(carded, "payload_key_not_allowed:filed")
        self.assertEqual(older["payload"], {k: v for k, v in carded["payload"].items() if k != "filed"}, "the card's words stay")
        self.assertNotIn("card", session_tick.older_store_copy(carded, "payload_key_not_allowed:card")["payload"])
        self.assertIsNone(session_tick.older_store_copy(items[1], "payload_key_not_allowed:filed"), "nothing to leave out")

    def test_a_parent_carries_how_many_of_its_parts_are_done(self):
        """GS-909: the broker's count of a parent's sub-items reaches the
        store, held to its shape, for "2 of 4 parts done" on its card."""
        doc = document()
        doc["projects"][0]["items"][0]["parts"] = {"total": 4, "done": 2}
        doc["projects"][0]["items"][1]["parts"] = {"total": 1, "done": 3}
        events = self.events(doc)
        items = [e["payload"] for e in events if e["type"] == "tracker.item"]
        self.assertEqual(items[0]["parts"], {"total": 4, "done": 2})
        self.assertNotIn("parts", items[1], "more done than there are: left out")
        self.assertEqual(trackerindex.parts_of({"parts": {"total": 0, "done": 0}}), {})
        self.assertEqual(trackerindex.parts_of({"parts": {"total": 2, "done": 1, "x": 1}}), {})
        tenant, writer = relay()
        checked = store.check_event(next(e for e in events if e["type"] == "tracker.item"), tenant, writer)
        self.assertIsNone(store_tracker.check_payload("tracker.item", checked.payload, checked.anchor, checked.key, frozenset(GHOSTS)))
        card = store_tracker._card("acme", {**checked.payload, "session_id": None}, {})
        self.assertEqual(card["parts"], {"total": 4, "done": 2, "line": "2 of 4 parts done"})

    def test_keys_are_stable_and_ignore_the_pass(self):
        one, two = self.events(word="pass-1"), self.events(word="pass-2")
        self.assertEqual([e["source"]["key"] for e in one[:-1]], [e["source"]["key"] for e in two[:-1]])
        # 2026-12-16: the closing event's key was its counts alone. An index cut at a fixed length said the same
        # counts every pass, and from the hundredth repeat on the store refused it: the list stopped for six hours.
        self.assertNotEqual(one[-1]["source"]["key"], two[-1]["source"]["key"], "each pass closes with a key of its own")
        self.assertEqual(one[-1]["source"]["key"], self.events(word="pass-1")[-1]["source"]["key"], "the same pass sent again is the same")
        self.assertEqual({e["payload"]["pass"] for e in two}, {"pass-2"})
        changed = document()
        changed["projects"][0]["items"][0]["title"] = "Fix the parser"
        self.assertNotEqual(self.events(changed)[2]["source"]["key"], one[2]["source"]["key"])

    def test_an_unknown_project_sends_nothing_and_an_incomplete_one_says_so(self):
        self.assertEqual(self.events(document(id=None)), [])
        self.assertFalse(self.events(document(complete=False))[-1]["payload"]["complete"])

    def test_an_older_brokers_whole_is_believed_only_when_short(self):
        """A broker that does not say `listed` read at most 2,500 items and called that the whole; the store
        then took the older open items for deleted."""
        one = document()["projects"][0]["items"][0]
        many = [dict(one, item=f"66666666-6666-4666-8666-{n:012d}", ref=f"ACME-{n}") for n in range(1, 2501)]
        self.assertFalse(self.events(document(items=many))[-1]["payload"]["complete"])
        self.assertTrue(self.events(document(items=many, listed=2500))[-1]["payload"]["complete"])
        self.assertFalse(self.events(document(items=many, listed=2500, complete=False))[-1]["payload"]["complete"])
        self.assertTrue(self.events()[-1]["payload"]["complete"], "a short one, as before")

    def test_the_pass_word(self):
        word = trackerindex.pass_word("123456789", fg.NOW)
        self.assertLessEqual(len(word), 40)
        self.assertTrue(word.endswith("-123456789"))


class Fetching(unittest.TestCase):
    def cfg(self):
        cfg = fg.cfg()
        project = mock.Mock(identifier="ACME")
        return mock.Mock(plane=mock.Mock(projects=(project,)), hub=None, linear=None, timezone="UTC", wraps=cfg)

    def test_the_index_becomes_events(self):
        asked = []

        def ask(broker, kind, projects):
            asked.append((broker, kind, projects))
            return document()

        warnings = []
        events = session_tick.tracker_events("http://broker:8080", self.cfg(), TENANT, fg.NOW, warnings, ask)
        self.assertEqual(asked, [("http://broker:8080", "plane", ("ACME",))])
        self.assertEqual(events[-1]["type"], "tracker.synced")
        self.assertEqual(warnings, [])

    def test_no_index_or_a_refusal_is_a_warning(self):
        warnings = []
        self.assertEqual(session_tick.tracker_events("http://broker:8080", self.cfg(), TENANT, fg.NOW, warnings, lambda *a: None), [])
        self.assertEqual(warnings, [])

        def refuse(*_a):
            raise session_tick.NotSent("the account broker refused this job's identity")
        self.assertEqual(session_tick.tracker_events("http://broker:8080", self.cfg(), TENANT, fg.NOW, warnings, refuse), [])
        self.assertEqual(len(warnings), 1)
        self.assertEqual(session_tick.tracker_events("http://broker:8080", mock.Mock(plane=None, hub=None, linear=None, timezone="UTC"), TENANT, fg.NOW, [], refuse), [])

    def test_linears_teams_are_asked_with_the_hubs_privacy_rule(self):
        asked = []

        def ask(broker, kind, projects, policy=None):
            asked.append((kind, projects, policy))
            return {"schema": 1, "kind": "linear", "workspace": "globex", "projects": [{
                "identifier": "ENG", "id": "5d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e", "complete": True, "cycles": [], "modules": [], "intake": [],
                "items": [{"item": ITEM, "ref": "ENG-8", "url": "https://linear.app/globex/issue/ENG-8", "title": "Linear ENG-8", "state": "Todo",
                           "group": "unstarted", "assignees": [], "labels": [], "link_only": True}]}]}

        hub = mock.Mock(titles="neutral", trusted_authors=("6d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e",))
        cfg = mock.Mock(plane=None, hub=None, linear=mock.Mock(projects=(mock.Mock(identifier="ENG"),)), timezone="UTC")
        events = session_tick.tracker_events("http://broker:8080", cfg, TENANT, fg.NOW, [], ask)
        self.assertEqual(asked, [("linear", ("ENG",), {"titles": "neutral", "trusted": []})], "no hub: every title neutral")
        item = next(e for e in events if e["type"] == "tracker.item")
        self.assertEqual((item["session"]["anchor"], item["payload"]["tracker"], item["payload"]["title"], item["payload"]["link_only"]),
                         ("tracker:linear/ENG", "linear", "Linear ENG-8", True))
        tenant, writer = relay()
        for event in events:
            checked = store.check_event(event, tenant, writer)
            self.assertIsNone(store_tracker.check_payload(event["type"], checked.payload, checked.anchor, checked.key, frozenset(GHOSTS)), event)
        asked.clear()
        cfg.hub = hub
        session_tick.tracker_events("http://broker:8080", cfg, TENANT, fg.NOW, [], ask)
        self.assertEqual([a[2] for a in asked if a[0] == "linear"], [{"titles": "neutral", "trusted": ["6d6b7a3e-1f2a-4b5c-9d8e-7f6a5b4c3d2e"]}])

    def test_index_of_asks_the_broker(self):
        seen = {}

        def answer(request, max_bytes, timeout):
            seen.update(url=request.full_url, body=json.loads(request.data), auth=request.headers["Authorization"])
            return 200, document()

        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", side_effect=answer):
            self.assertEqual(session_tick.index_of("http://broker:8080", "plane", ("ACME",))["schema"], 1)
        self.assertEqual(seen, {"url": "http://broker:8080/v1/plane/index", "body": {"projects": ["ACME"]}, "auth": "Bearer a.b.c"})
        for status in (403, 502, 500):
            with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                    mock.patch.object(session_tick.brokerclient, "answer", return_value=(status, {})):
                with self.assertRaises(session_tick.NotSent):
                    session_tick.index_of("http://broker:8080", "plane", ("ACME",))
        with mock.patch.object(session_tick.brokerclient, "identity_token", return_value="a.b.c"), \
                mock.patch.object(session_tick.brokerclient, "answer", return_value=(404, {})):
            self.assertIsNone(session_tick.index_of("http://broker:8080", "plane", ("ACME",)))


if __name__ == "__main__":
    unittest.main()
