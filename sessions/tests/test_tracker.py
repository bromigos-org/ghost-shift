"""The tracker projection (docs/sessions.md, "The tracker"): what each
company's tracker holds, as metadata, in the Command Center, the calendar,
the crew and /v1/tracker.

Like the other store tests: the first part needs only the store's
dependencies, the second a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import tracker as K  # noqa: E402
import test_overview as V  # noqa: E402
import overview  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, OWNER, VIEWER, DatabaseCase  # noqa: E402

UTC = timezone.utc
PT = "America/Los_Angeles"
ITEM, ITEM2, ITEM3, ITEM4 = ("66666666-6666-4666-8666-66666666666" + c for c in "abcd")
CYCLE = "77777777-7777-4777-8777-777777777771"
MODULE = "88888888-8888-4888-8888-888888888881"


def day(offset: int) -> str:
    return (datetime.now(UTC) + timedelta(days=offset)).strftime("%Y-%m-%d")


def event(kind: str, payload: dict, project="ACME", tracker="plane", pass_="pass-1", occurred=None) -> dict:
    """A tracker event, as the tick's session step sends it."""
    payload = {"tracker": tracker, "project": project, **payload, "pass": pass_}
    record = {k: v for k, v in payload.items() if k != "pass"}
    digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    what = kind.split(".", 1)[1]
    key = f"tracker/{tracker}/{project}/synced/{digest}" if what == "synced" else f"tracker/{tracker}/{project}/{what}/{payload[what]}/{digest}"
    return {"type": kind, "session": {"anchor": f"tracker:{tracker}/{project}", "kind": "tracker", "title": f"Tracker {project}"},
            "occurred_at": occurred or V.iso(datetime.now(UTC)), "actor": {"kind": "planner", "id": "tick"},
            "source": {"adapter": "tracker", "key": key}, "class": "index", "payload": payload}


def item(native=ITEM, ref="ACME-7", title="Ship the Command Center", group="unstarted", assignees=None, due=None, pass_="pass-1", project="ACME",
         **more) -> dict:
    return event("tracker.item", {"item": native, "ref": ref, "title": title, "state": {"started": "In Progress", "completed": "Done"}.get(group, "Todo"),
                                  "group": group, "priority": "high", "assignees": assignees if assignees is not None else [], "due": due,
                                  "url": f"https://plane.example/bromigos/browse/{ref}/", **more}, pass_=pass_, project=project)


def nick():
    return {"kind": "person", "ghost": None, "name": "Nick"}


def ghost(gid):
    return {"kind": "ghost", "ghost": gid, "name": None}


# ------------------------------------------------------------------ no database

class TrackerReadTest(unittest.TestCase):
    def test_module_groups(self):
        tenant = S.Tenant("bromigos", ids.tenant_id("bromigos"), (), dict(S.DEFAULT_RETENTION))
        relay = S.Writer("broker", "relay", "/w", ("bromigos",))
        found = {"item": [], "cycle": [], "module": []}
        for raw in (
            event("tracker.module", {"module": MODULE, "name": "Command Center", "lead": nick(),
                                     "status": "in-progress", "start": "2026-12-01", "target": "2026-12-31"}),
            item(modules=[MODULE]),
            item(ITEM2, "ACME-8", assignees=[nick()]),
            item(ITEM3, "ACME-9", group="completed", modules=[MODULE]),
            item(ITEM4, "OTHER-1", project="OTHER", modules=[MODULE]),
        ):
            # Validate with the real event writer before making the projection record.
            S.check_event(raw, tenant, relay)
            found[raw["type"].split(".")[1]].append({**K.record_of(raw["payload"]), "session_id": "ses_x"})

        answer = K.tracker(tenant.slug, found, [], (), None, True)
        module, unassigned = answer["module_groups"]
        self.assertEqual(
            {key: module[key] for key in ("company", "id", "name", "owner", "status", "start", "target")},
            {"company": "bromigos", "id": MODULE, "name": "Command Center", "owner": nick(),
             "status": "in-progress", "start": "2026-12-01", "target": "2026-12-31"},
        )
        self.assertEqual(module["items"], [answer["items"][0]])
        self.assertEqual((unassigned["company"], unassigned["id"], unassigned["name"]), ("bromigos", None, "No module"))
        self.assertEqual([card["ref"] for card in unassigned["items"]], ["ACME-8", "OTHER-1"])

        filtered = K.tracker(tenant.slug, found, [], (), "Nick", True)
        self.assertEqual([group["items"] for group in filtered["module_groups"]], [filtered["items"]])
        all_items = K.tracker(tenant.slug, found, [], (), None, False)
        self.assertEqual([card["ref"] for card in all_items["module_groups"][0]["items"]], ["ACME-7", "ACME-9"])


class TrackerCheckTest(unittest.TestCase):
    def setUp(self):
        self.tenant = S.Tenant("bromigos", ids.tenant_id("bromigos"), (), dict(S.DEFAULT_RETENTION))
        self.relay = S.Writer("broker", "relay", "/w", ("bromigos",))

    def refused(self, raw, writer=None) -> str:
        with self.assertRaises(S.Invalid) as caught:
            S.check_event(raw, self.tenant, writer or self.relay)
        return caught.exception.reason

    def test_accepted_and_refused(self):
        found = S.check_event(item(), self.tenant, self.relay)
        self.assertEqual((found.kind, found.anchor), ("tracker", "tracker:plane/ACME"))
        raw = item()
        raw["source"].update(adapter="catalog")
        self.assertEqual(self.refused(raw), "source_not_for_this_writer")
        raw = item()
        raw["session"].update(kind="fleet_task")
        self.assertEqual(self.refused(raw), "session_kind_does_not_match_anchor")
        raw = item()
        raw["session"].update(anchor="github:42#7", kind="fleet_task")
        self.assertEqual(self.refused(raw), "tracker_events_need_the_tracker_adapter")
        # A description, a comment or an address never enters.
        for extra in ({"description": "secret"}, {"comments": []}, {"email": "a@example.org"}, {"text": "x"}):
            raw = item()
            raw["payload"].update(extra)
            self.assertTrue(self.refused(raw).startswith("payload_key_not_allowed"), extra)
        raw = item(title="x" * 121)
        self.assertTrue(self.refused(raw).startswith("payload.title"))
        raw = item(due="next friday")
        self.assertTrue(self.refused(raw).startswith("payload.due"))
        # Neither a lead nor a ghost writes the tracker.
        self.refused(item(), S.Writer("lead", "lead", "/l", ("bromigos",)))
        self.refused(item(), S.Writer("ghosts", "ghost", "/g", ("bromigos",)))

    def test_payload_rules(self):
        ghosts = frozenset({"tsarina"})

        def check(raw):
            return K.check_payload(raw["type"], raw["payload"], raw["session"]["anchor"], raw["source"]["key"], ghosts)

        self.assertIsNone(check(item(assignees=[nick(), ghost("tsarina")])))
        self.assertEqual(check(item(assignees=[ghost("nobody")])), "unknown_ghost")
        self.assertEqual(check(item(assignees=[{"kind": "person", "ghost": "tsarina", "name": "x"}])), "tracker_assignee_not_valid")
        self.assertEqual(check(item(assignees=[{"kind": "ghost", "ghost": "tsarina", "name": "Nick"}])), "tracker_assignee_not_valid")
        raw = item()
        raw["session"]["anchor"] = "tracker:plane/OTHER"
        self.assertEqual(check(raw), "tracker_key_names_another_project")
        raw = item()
        raw["payload"]["item"] = ITEM2
        self.assertEqual(check(raw), "tracker_key_names_another_entry")
        raw = event("tracker.synced", {"complete": True, "items": 1})
        self.assertIsNone(check(raw))
        raw["payload"]["removed"] = []
        self.assertEqual(check(raw), "removed_is_the_stores")
        raw = item()
        del raw["payload"]["pass"]
        self.assertEqual(check(raw), "tracker_needs_a_pass")

    def test_the_day_it_was_filed_is_on_its_card(self):
        S.check_event(item(filed="2026-12-08"), self.tenant, self.relay)
        with self.assertRaises(S.Invalid):
            S.check_event(item(filed="last week"), self.tenant, self.relay)
        self.assertEqual([K._card("bromigos", {**raw["payload"], "session_id": None}, {})["filed"] for raw in (item(filed="2026-12-08"), item())], ["2026-12-08", None])

    def test_a_parents_parts_on_its_card(self):
        """GS-909: "2 of 4 parts done" on the parent's card; a count that
        cannot be is refused."""
        ghosts = frozenset()

        def check(raw):
            return K.check_payload(raw["type"], raw["payload"], raw["session"]["anchor"], raw["source"]["key"], ghosts)

        self.assertIsNone(check(item(parts={"total": 4, "done": 2})))
        self.assertEqual(check(item(parts={"total": 2, "done": 3})), "tracker_count_not_valid")
        self.assertEqual(check(item(parts={"total": 2})), "tracker_count_not_valid")
        S.check_event(item(parts={"total": 4, "done": 2}), self.tenant, self.relay)
        card = K._card("bromigos", {**item(parts={"total": 4, "done": 2})["payload"], "session_id": None}, {})
        self.assertEqual(card["parts"], {"total": 4, "done": 2, "line": "2 of 4 parts done"})
        self.assertEqual(K.parts_card({"total": 1, "done": 1})["line"], "1 of 1 part done")
        self.assertIsNone(K._card("bromigos", {**item()["payload"], "session_id": None}, {})["parts"], "no sub-items: nothing said")

    def test_tracker_names_in_the_configuration(self):
        cfg = S.parse_config(json.dumps({"tenants": {"bromigos": {"members": [{"sub": OWNER, "role": "owner", "tracker_names": ["Nick", "nick"]}]}},
                                         "writers": {}}))
        self.assertEqual(cfg.tenants["bromigos"].names_of(OWNER), ("Nick", "nick"))
        self.assertEqual(cfg.tenants["bromigos"].names_of("someone"), ())
        for bad in (["x"] * 6, [""], ["a\nb"], "Nick", [" Nick"]):
            with self.assertRaises(S.ConfigError):
                S.parse_config(json.dumps({"tenants": {"bromigos": {"members": [{"sub": OWNER, "role": "owner", "tracker_names": bad}]}}, "writers": {}}))


# ------------------------------------------------------------------ database

def tracker_config(token_dir: str) -> S.Config:
    cfg = V._config_source(token_dir)
    cfg["tenants"]["bromigos"]["members"][0]["tracker_names"] = ["Nick"]
    cfg["tenants"]["example-co"]["members"].append({"sub": OWNER, "role": "owner", "tracker_names": ["Nick"]})
    return S.parse_config(json.dumps(cfg))


class TriageTest(unittest.TestCase):
    """Triage (docs/lead.md): a proposal labelled for someone else than the
    owner never shows in his "Needs you"; it is listed for them instead.
    An item without a lane's label stays where it always was."""

    def found(self, *records):
        return {"item": [{"tracker": "plane", "project": "ACME", "session_id": "ses_x", "item": f"i{n}", **r} for n, r in enumerate(records)],
                "cycle": [], "module": []}

    def test_a_proposal_for_the_owner_is_one_card(self):
        """docs/sessions.md, "Cards": the system's own words when it filed
        it, else its title; why it is his; no pick; the choices its ask
        offers (accept, decline)."""
        found = self.found({"ref": "ACME-45", "title": "Give the ghosts' GitHub app permission to cancel a running job", "intake": "pending", "labels": [],
                            "card": {"what": "A settings change on the GitHub app the ghosts use.", "why_you": None,
                                     "checked": "A few minutes of your time. Low risk."}},
                           {"ref": "ACME-16", "title": "Pick the launch date", "group": "backlog", "labels": ["needs-owner"]})
        today = datetime.now(UTC).date()
        cards = {n["ref"]: n for n in K.needs("bromigos", found, (), "owner", today)}
        self.assertEqual(cards["ACME-45"]["card"], {"what": "A settings change on the GitHub app the ghosts use.",
                                                     "why_you": "It waits in the intake: only you accept or decline a proposal there.",
                                                     "checked": "A few minutes of your time. Low risk.", "pick": None, "choices": []})
        self.assertEqual(cards["ACME-16"]["card"]["what"], "Pick the launch date", "a person's item: its title")
        self.assertEqual(cards["ACME-16"]["card"]["why_you"], "Triage put it in your lane: it is yours to decide.")
        needs = list(cards.values())
        overview.choice_cards(type("C", (), {"execute": lambda *a: type("R", (), {"fetchall": lambda s: []})()})(), type("T", (), {"id": "t"})(), needs)
        self.assertEqual([c["id"] for c in cards["ACME-45"]["card"]["choices"]], ["accept", "decline"], "the card's choices are its ask's")

    def test_intake_for_someone_else_is_not_in_needs_you(self):
        found = self.found({"ref": "ACME-1", "intake": "pending", "labels": []}, {"ref": "ACME-2", "intake": "pending", "labels": ["needs-owner"]},
                           {"ref": "ACME-3", "intake": "pending", "labels": ["for:lead"]}, {"ref": "ACME-4", "group": "unstarted", "labels": ["queued"]},
                           {"ref": "ACME-5", "group": "unstarted", "labels": ["for:coordinator"]},
                           {"ref": "ACME-6", "intake": "pending", "labels": ["for:coordinator", "needs-owner"]})
        today = datetime.now(UTC).date()
        self.assertEqual([n["ref"] for n in K.needs("bromigos", found, (), "owner", today)], ["ACME-1", "ACME-2", "ACME-6"])
        others = K.others("bromigos", found)
        self.assertEqual([(o["ref"], o["for"], o["kind"]) for o in others], [("ACME-3", "lead", "intake"), ("ACME-5", "coordinator", "tracker_item")],
                         "queued waits for nobody")
        handed = self.found({"ref": "ACME-7", "group": "backlog", "labels": ["needs-owner"]}, {"ref": "ACME-8", "group": "cancelled", "labels": ["needs-owner"]},
                            {"ref": "ACME-9", "group": "backlog", "labels": ["for:lead"]})
        self.assertEqual([(n["ref"], n["kind"], n["why"]) for n in K.needs("bromigos", handed, (), "owner", today)], [("ACME-7", "intake", "ACME-7 waits for you")],
                         "an item the lead handed the owner, while it is open")
        kept = self.found({"ref": "ACME-303", "intake": "pending", "labels": ["moved"]}, {"ref": "ACME-310", "group": "backlog", "labels": ["for:coordinator"]})
        self.assertEqual(K.needs("bromigos", kept, (), "owner", today), [], "a kept intake copy is no one's: the item it became has the lane")
        self.assertEqual([o["ref"] for o in K.others("bromigos", kept)], ["ACME-310"], "one card, the new number")
        self.assertFalse(K.owner_level({"labels": ["queued"]}))
        self.assertTrue(K.owner_level({"labels": ["bug"]}))

    def test_next_and_later(self):
        """The lead's grooming (docs/lead.md, "Grooming the backlog"): what it
        found ready waits under `queued` (next), priority first, then the
        oldest; later counts the open items not started in no one's lane."""
        found = self.found({"ref": "ACME-9", "group": "unstarted", "labels": ["queued"], "priority": "none"},
                           {"ref": "ACME-12", "group": "backlog", "labels": ["queued"], "priority": "high"},
                           {"ref": "ACME-10", "group": "unstarted", "labels": ["queued"], "priority": "none"},
                           {"ref": "ACME-11", "group": "started", "labels": ["queued"]},
                           {"ref": "ACME-13", "group": "unstarted", "labels": ["for:lead"]},
                           {"ref": "ACME-14", "group": "backlog", "labels": []}, {"ref": "ACME-15", "group": "unstarted", "labels": ["bug"]},
                           {"ref": "ACME-16", "group": "completed", "labels": []}, {"ref": "ACME-17", "intake": "pending", "labels": []})
        self.assertEqual([(c["ref"], c["kind"]) for c in K.next_up("bromigos", found)],
                         [("ACME-12", "tracker_item"), ("ACME-9", "tracker_item"), ("ACME-10", "tracker_item")], "started is now, not next")
        self.assertEqual(K.later_count(found), 2)

    def test_next_is_the_ticks_own_order_with_its_reason(self):
        """docs/sessions.md, "This first, not now"."""
        found = self.found({"ref": "ACME-9", "group": "unstarted", "labels": ["queued"], "priority": "none"},
                           {"ref": "ACME-12", "group": "backlog", "labels": ["queued"], "priority": "high"},
                           {"ref": "ACME-10", "group": "unstarted", "labels": ["agent-ready"], "priority": "none"},
                           {"ref": "ACME-11", "group": "unstarted", "labels": ["queued", "This-First"], "priority": "none"},
                           {"ref": "ACME-13", "group": "unstarted", "labels": ["queued", "not-now"], "priority": "urgent"},
                           {"ref": "ACME-14", "group": "started", "labels": [], "priority": "none"})
        said = {"ACME-10": (0, "Next because the owner asked for it."), "ACME-9": (1, "Next because another ticket waits on it."), "ACME-13": (2, "x"), "ACME-14": (3, "x")}
        self.assertEqual([(c["ref"], c["why_next"]) for c in K.next_up("bromigos", found, said)],
                         [("ACME-11", None), ("ACME-10", "Next because the owner asked for it."), ("ACME-9", "Next because another ticket waits on it."), ("ACME-12", None)])
        self.assertEqual(K.later_count(found, said), 1, "what a founder put off waits in later, and what comes next is not later")
        self.assertEqual(K.said_of({"complete": True, "next": None}), K.said_of({"complete": True}), "a pass from before it compares as it did")
        self.assertNotEqual(K.said_of({"complete": True, "next": []}), K.said_of({"complete": True}), "nothing comes next is said too")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class TrackerTest(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = tracker_config
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.bromigos = cls.config.tenants["bromigos"]

    def receipts(self, events, tenant="bromigos"):
        status, answer = self.post(events, tenant=tenant)
        self.assertEqual(status, 200, answer)
        return answer["receipts"]

    def svc(self, path):
        answer = self.service.handle("GET", path, {"authorization": f"Bearer {self.tokens['reader_board']}"}, "192.0.2.3")
        return answer[0], answer[1]

    def roadmap(self, pass_="pass-1", extra=(), project="ACME"):
        """A small roadmap: Nick's item due tomorrow, one overdue, a ghost's
        item, an intake proposal, a cycle ending in five days, a module."""
        return [
            item(ITEM, "ACME-7", "Ship the Command Center", "started", [nick(), ghost("tsarina")], day(1), cycle=CYCLE, modules=[MODULE], pass_=pass_,
                 project=project),
            item(ITEM2, "ACME-8", "Write the tracker docs", "unstarted", [nick()], day(-2), pass_=pass_, project=project),
            item(ITEM3, "ACME-9", "Index the tracker", "started", [ghost("koschei")], day(10), pass_=pass_, project=project),
            item(ITEM4, "ACME-40", "Proposal: cache the index", "triage", [ghost("koschei")], None, intake="pending", pass_=pass_, project=project),
            event("tracker.cycle", {"cycle": CYCLE, "name": "Cycle 2", "start": day(-9), "end": day(5), "total": 12, "done": 5}, pass_=pass_,
                  project=project),
            event("tracker.module", {"module": MODULE, "name": "Command Center", "status": "in-progress", "start": day(-20), "target": day(30),
                                     "total": 20, "done": 5, "lead": nick()}, pass_=pass_, project=project),
            *extra,
            event("tracker.synced", {"complete": True, "items": 4 + len(extra), "cycles": 1, "modules": 1, "timezone": PT}, pass_=pass_, project=project),
        ]

    def test_the_pass_says_what_comes_next_and_the_command_center_shows_it(self):
        P = "COMES"
        queued = [item(f"55555555-5555-4555-8555-55555555555{n}", f"COMES-{n}", f"Keep line {n}", "unstarted", labels=["queued"], project=P) for n in (1, 2)]
        said = [{"ref": "COMES-2", "why": "Next because the owner asked for it."}]
        counts = {"complete": True, "items": 2, "cycles": 0, "modules": 0, "timezone": PT}
        sent = self.receipts([*queued, event("tracker.synced", {**counts, "next": said}, project=P)])
        self.assertEqual([r["status"] for r in sent], ["appended"] * 3, sent)
        shown = lambda: [(c["ref"], c["why_next"]) for c in self.get("/v1/command?companies=bromigos")[1]["next"] if c["project"] == P]  # noqa: E731
        self.assertEqual(shown(), [("COMES-2", "Next because the owner asked for it."), ("COMES-1", None)])
        again = [item(q["payload"]["item"], q["payload"]["ref"], q["payload"]["title"], "unstarted", labels=["queued"], project=P, pass_="pass-2") for q in queued]
        sent = self.receipts([*again, event("tracker.synced", {**counts, "next": said}, project=P, pass_="pass-2")])
        self.assertEqual([r["status"] for r in sent], ["unchanged"] * 3, "the same order again is not written again")
        self.receipts([event("tracker.synced", {**counts, "complete": False}, project=P, pass_="pass-3")])
        self.assertEqual(shown(), [("COMES-1", None), ("COMES-2", None)], "a tick that says none: by priority and age")

    def test_ingest_unchanged_and_removed(self):
        P = "LIFE"
        first = self.receipts(self.roadmap(project=P))
        self.assertEqual([r["status"] for r in first], ["appended"] * 7, first)
        session_id = ids.session_id(self.bromigos.id, f"tracker:plane/{P}")
        self.assertEqual(first[0]["session_id"], session_id)
        # The next tick sends the same index: nothing written.
        again = self.receipts(self.roadmap("pass-2", project=P))
        self.assertEqual([r["status"] for r in again], ["unchanged"] * 7, again)
        # A title changes; an item is gone from the tracker.
        changed = self.roadmap("pass-3", project=P)
        changed[2] = item(ITEM3, "ACME-9", "Index the tracker, metadata only", "started", [ghost("koschei")], day(10), pass_="pass-3", project=P)
        del changed[1]
        changed[-1] = event("tracker.synced", {"complete": True, "items": 3, "cycles": 1, "modules": 1, "timezone": PT}, pass_="pass-3", project=P)
        receipts = self.receipts(changed)
        self.assertEqual([r["status"] for r in receipts], ["unchanged", "appended", "unchanged", "unchanged", "unchanged", "appended"], receipts)
        status, page = self.get(f"/v1/t/bromigos/sessions/{session_id}/events")
        synced = [e for e in page["events"] if e["type"] == "tracker.synced"][-1]
        self.assertEqual(synced["payload"]["removed"], [{"what": "item", "id": ITEM2}])
        self.assertEqual(page["events"][0]["type"], "session.opened")
        status, detail = self.get(f"/v1/t/bromigos/sessions/{session_id}")
        self.assertEqual((detail["kind"], detail["work"]["origin"]), ("tracker", "tracker"))
        mine = lambda shown="true": [i["ref"] for i in self.get(f"/v1/tracker?open={shown}")[1]["items"] if i["project"] == P]  # noqa: E731
        self.assertNotIn("ACME-8", mine())
        # It comes back: a new event, keyed after the one before.
        back = self.roadmap("pass-4", project=P)
        receipts = self.receipts(back)
        self.assertEqual(receipts[1]["status"], "appended")
        self.assertIn("ACME-8", mine())
        # An incomplete pass removes nothing.
        partial = [item(ITEM, "ACME-7", "Ship the Command Center", "started", [nick(), ghost("tsarina")], day(1), cycle=CYCLE, modules=[MODULE],
                        pass_="pass-5", project=P),
                   event("tracker.synced", {"complete": False, "items": 1, "cycles": 1, "modules": 1, "timezone": PT}, pass_="pass-5", project=P)]
        receipts = self.receipts(partial)
        self.assertEqual(len(mine("false")), 4, "nothing removed by an incomplete pass")
        last = self.get(f"/v1/t/bromigos/sessions/{session_id}/events")[1]["events"][-1]
        self.assertEqual((last["type"], last["payload"]["removed"]), ("tracker.synced", []))

    def test_command_calendar_crew_and_tracker(self):
        self.receipts(self.roadmap())
        command = self.get("/v1/command?companies=bromigos")[1]
        mine = [n for n in command["needs_you"] if n["kind"] == "tracker_due"]
        self.assertEqual({(n["ref"], n["urgency"]) for n in mine}, {("ACME-7", 1), ("ACME-8", 2)})
        [proposal] = [n for n in command["needs_you"] if n["kind"] == "intake"]
        self.assertEqual((proposal["ref"], proposal["urgency"], proposal["ghost"]["id"]), ("ACME-40", 0, "koschei"))
        self.assertEqual([y["ref"] for y in command["yours"]], ["ACME-8", "ACME-7"])
        self.assertEqual(command["counts"]["yours"], 2)
        self.assertIn(("cycle_end", "Cycle 2 ends"), [(u["kind"], u["title"]) for u in command["upcoming"]])
        self.assertIn(("due", "ACME-7"), [(u["kind"], u.get("ref")) for u in command["upcoming"]])
        # A member who is not Nick: no items of Nick's, the proposal yes.
        member = self.get("/v1/command?companies=bromigos", token=KEYS.token(sub=MEMBER))[1]
        self.assertEqual([n["kind"] for n in member["needs_you"] if n["kind"] in ("tracker_due", "intake")], ["intake"])
        self.assertEqual(member["yours"], [])
        viewer = self.get("/v1/command?companies=bromigos", token=KEYS.token(sub=VIEWER))[1]
        self.assertEqual([n for n in viewer["needs_you"] if n["kind"] == "intake"], [])
        # The calendar: due dates (all day, the company's zone) and the cycle.
        start, end = datetime.now(UTC) - timedelta(days=12), datetime.now(UTC) + timedelta(days=20)
        cal = self.get(f"/v1/calendar?from={V.iso(start)}&to={V.iso(end)}&companies=bromigos")[1]
        kinds = {(i["kind"], i.get("ref") or i["title"]) for i in cal["items"] if i["kind"] in ("due", "cycle_start", "cycle_end")}
        # The owner's own tickets and an overdue one are a line each; anyone else's due dates
        # are folded, a line per company and day, with the count and the first references.
        self.assertEqual(kinds, {("due", "ACME-7"), ("due", "ACME-8"), ("due", "1 ticket due"), ("cycle_start", "Cycle 2 starts"),
                                 ("cycle_end", "Cycle 2 ends")})
        overdue = next(i for i in cal["items"] if i.get("ref") == "ACME-8")
        self.assertEqual((overdue["state"], overdue["all_day"], overdue["folded"]), ("overdue", True, False))
        mine = next(i for i in cal["items"] if i.get("ref") == "ACME-7")
        self.assertEqual((mine["yours"], mine["folded"]), (True, False))
        folded = next(i for i in cal["items"] if i["kind"] == "due" and i["folded"])
        self.assertEqual((folded["count"], folded["refs"], folded["date"]), (1, ["ACME-9"], day(10)))
        # The service port has no person: a member's own tickets stay apart with `for` (the
        # members' subs, by their tracker names), so the board can show them to whoever it signed
        # in; the rest fold. The store never learns who looks.
        status, board = self.svc(f"/v1/svc/calendar?from={V.iso(start)}&to={V.iso(end)}&companies=bromigos")
        due = sorted((i["folded"], i.get("count"), i.get("ref"), tuple(i["for"]), i["yours"]) for i in board["items"] if i["kind"] == "due")
        self.assertEqual(due, [(False, None, "ACME-7", (OWNER,), False), (False, None, "ACME-8", (OWNER,), False), (True, 1, None, (), False)])
        self.assertTrue(all(i["for"] == [] for i in cal["items"] if i["kind"] == "due"), "the people's port says `yours`, never `for`")
        # The crew: each ghost's plate.
        crew = {c["ghost"]: c for c in self.get("/v1/crew?companies=bromigos")[1]["crew"]}
        self.assertEqual((crew["koschei"]["plate"]["open"], crew["koschei"]["plate"]["started"]), (1, 1), "a proposal is not on the plate")
        self.assertEqual(crew["tsarina"]["plate"]["items"][0]["ref"], "ACME-7")
        # The shared "any ghost" account's tickets, one plate per company.
        self.receipts([item(ITEM4.replace("d", "e"), "ACME-50", "Any ghost may take this", "unstarted", [{"kind": "ghost", "ghost": None, "name": None}],
                            day(1), pass_="pass-1")])
        shared = self.get("/v1/crew?companies=bromigos")[1]["any_ghost"]
        self.assertEqual([(p["company"], p["open"], p["due_soon"], [i["ref"] for i in p["items"]]) for p in shared], [("bromigos", 1, 1, ["ACME-50"])])
        # Once the index says who put the shared account on (`handed`), only a person's hand-over
        # counts: a project's default assignee is nobody's decision.
        self.receipts([item(ITEM4.replace("d", "e"), "ACME-50", "Any ghost may take this", "unstarted", [{"kind": "ghost", "ghost": None, "name": None}],
                            day(1), pass_="pass-1", handed=False),
                       item(ITEM4.replace("d", "f"), "ACME-51", "Handed to any ghost", "unstarted", [{"kind": "ghost", "ghost": None, "name": None}],
                            day(3), pass_="pass-1", handed=True)])
        shared = self.get("/v1/crew?companies=bromigos")[1]["any_ghost"]
        self.assertEqual([(p["open"], [i["ref"] for i in p["items"]]) for p in shared], [(1, ["ACME-51"])])
        # /v1/tracker: the roadmap read.
        tracked = self.get("/v1/tracker?companies=bromigos")[1]
        self.assertEqual(tracked["modules"][0]["percent"], 25)
        self.assertEqual(tracked["cycles"][0]["percent"], 42)
        grouped, unassigned = tracked["module_groups"]
        self.assertEqual((grouped["company"], grouped["name"], grouped["owner"]), ("bromigos", "Command Center", nick()))
        self.assertEqual([i["ref"] for i in grouped["items"]], ["ACME-7"])
        self.assertEqual((unassigned["company"], unassigned["id"]), ("bromigos", None))
        self.assertEqual(unassigned["items"], [i for i in tracked["items"] if not i["modules"]])
        self.assertEqual([i["ref"] for i in self.get("/v1/tracker?assignee=ghost:koschei")[1]["items"]], ["ACME-9"])
        self.assertEqual({i["ref"] for i in self.get("/v1/tracker?assignee=me")[1]["items"]}, {"ACME-7", "ACME-8"})
        self.assertEqual(self.get("/v1/tracker?open=maybe")[0], 400)
        self.assertEqual(self.svc("/v1/svc/tracker?assignee=me")[0], 400)
        status, board = self.svc("/v1/svc/tracker")
        self.assertEqual((status, len(board["modules"])), (200, 1))
        status, board = self.svc("/v1/svc/command")
        self.assertEqual([n["kind"] for n in board["needs_you"] if n["kind"] in ("tracker_due", "intake")], ["intake"], "no one's items on the service port")

    def test_a_key_used_every_pass_is_never_refused(self):
        """2026-12-16: an index cut at its cap closed every pass with the same
        counts, so with the same key, while each pass removed something; after
        100 events on it the store answered `conflict` to every one more, and
        the list stood still for six hours. However long the chain, the next
        one is kept, and any of them sent again is a duplicate."""
        P = "LONG"
        closes, receipts = [], []
        for n in range(130):
            close = event("tracker.synced", {"complete": True, "items": 1, "cycles": 0, "modules": 0}, pass_=f"long-{n}", project=P)
            found = self.receipts([item(f"66666666-6666-4666-8666-{n:012x}", f"LONG-{n + 1}", "Comes and goes", pass_=f"long-{n}", project=P),
                                   json.loads(json.dumps(close))])
            closes.append(close)
            receipts.append(found[1])
        key = closes[0]["source"]["key"]
        self.assertEqual({c["source"]["key"] for c in closes}, {key}, "one key, as the tick sent it")
        self.assertEqual([r["status"] for r in receipts], ["appended"] * 130)
        self.assertEqual([i["ref"] for i in self.get("/v1/tracker")[1]["items"] if i["project"] == P], ["LONG-130"], "the last pass is the list")
        for n in (0, 1, 60, 99, 100, 101, 128):
            again = self.receipts([json.loads(json.dumps(closes[n]))])[0]
            self.assertEqual((again["status"], again.get("seq"), again.get("event_id")), ("duplicate", receipts[n]["seq"], receipts[n]["event_id"]), n)
        self.assertEqual([i["ref"] for i in self.get("/v1/tracker")[1]["items"] if i["project"] == P], ["LONG-130"], "a resend changes nothing")
        # Keyed as it always was: each after the one before.
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            keys = [k for (k,) in conn.execute("SELECT source_key FROM event WHERE tenant_id = %s AND starts_with(source_key, %s) ORDER BY seq",
                                               (self.bromigos.id, key)).fetchall()]
        self.assertEqual(keys, [key] + [f"{key}#{r['seq']}" for r in receipts[:-1]])

    def test_how_old_each_list_is(self):
        """`age_minutes`, its words and `stale` (over 30 minutes) come from the
        store, so no screen does its own clock maths."""
        now = datetime(2026, 12, 17, 3, 24, tzinfo=UTC)
        for minutes, age, stale in ((0, "0 minutes", False), (1, "1 minute", False), (30, "30 minutes", False), (31, "31 minutes", True), (60, "1 hour", True),
                                    (361, "6 hours", True), (47 * 60, "47 hours", True), (72 * 60, "3 days", True)):
            self.assertEqual(K.list_age(now - timedelta(minutes=minutes), now), {"age_minutes": minutes, "age": age, "stale": stale})
        self.assertEqual(K.list_age(now + timedelta(minutes=2), now)["age_minutes"], 0, "a clock a little ahead is not a negative age")
        self.assertEqual(K.list_age(None, now), {"age_minutes": None, "age": None, "stale": False})
        self.receipts(self.roadmap())
        [fresh] = [p for p in self.get("/v1/tracker?companies=bromigos")[1]["projects"] if p["project"] == "ACME"]
        self.assertEqual((fresh["age_minutes"], fresh["stale"]), (0, False))
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            conn.execute("UPDATE tracker_project SET synced_at = now() - interval '6 hours 2 minutes' WHERE tenant_id = %s", (self.bromigos.id,))
        [old] = [p for p in self.get("/v1/tracker?companies=bromigos")[1]["projects"] if p["project"] == "ACME"]
        self.assertEqual((old["age_minutes"], old["age"], old["stale"]), (362, "6 hours", True))
        line = {k: old[k] for k in ("company", "tracker", "project", "synced_at", "age_minutes", "age", "stale")}
        for path in ("/v1/command?companies=bromigos", "/v1/command?companies=bromigos&view=counts", "/v1/crew?companies=bromigos",
                     f"/v1/calendar?companies=bromigos&from={day(0)}T00:00:00Z&to={day(7)}T00:00:00Z"):
            status, answer = self.get(path)
            self.assertEqual(status, 200, (path, answer))
            self.assertEqual([t for t in answer["ticket_lists"] if t["project"] == "ACME"], [line], path)

    def test_the_waiting_line_says_why_the_system_starts_fewer_of_its_own(self):
        """The merge-share guard's sentence (fleet.tick `self_starts`), from the newest tick alone."""
        now, words = datetime.now(UTC), "The system starts fewer tickets of its own for now: 5 of 100 starts ended in a merge."

        def tick(run, minutes, **over):
            at = (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
            return {"type": "fleet.tick", "session": {"anchor": "wakes:engine", "kind": "wakes"}, "occurred_at": at, "actor": {"kind": "system", "id": "tick"},
                    "source": {"adapter": "wakes", "key": f"wakes/tick/{run}/fleet"}, "class": "index",
                    "payload": {"run_id": run, "at": at, "ok": True, "slots": {"in_use": 1, "capacity": 24}, **over}}
        self.receipts([tick(7001, 30, self_starts=words)])
        self.assertTrue((self.get("/v1/command?companies=bromigos")[1]["waiting_line"] or "").startswith(words))
        self.receipts([tick(7002, 10)])
        self.assertNotIn(words, self.get("/v1/command?companies=bromigos")[1]["waiting_line"] or "", "a tick that no longer says it ends it")

    def test_a_parked_item_is_no_ones_to_decide(self):
        """1 Dec 2026: eleven items parked on another ticket were counted as
        the coordinator's. One whose newest keeper reading waits on a line code
        checks is listed apart as Parked; one on a builder's step stays."""
        import test_keeping as TK
        now = datetime.now(UTC)
        parked = item(ITEM.replace("a", "1"), "ACME-180", "Switch VECTOR's model", "unstarted", labels=["for:coordinator"])
        builder = item(ITEM.replace("a", "2"), "ACME-331", "Find what uses account 1", "unstarted", labels=["for:coordinator"])
        self.receipts(self.roadmap(extra=(parked, builder)))
        self.receipts([TK.waiting([{"ref": "ACME-180", "kind": "ticket", "line": "ticket ACME-63 done", "since": "2026-11-29T00:00:00Z"},
                                   {"ref": "ACME-331", "kind": "coordinator", "line": "coordinator workstation", "since": "2026-11-30T00:00:00Z"}],
                                  date=now.date().isoformat(), at=now)])
        command = self.get("/v1/command?companies=bromigos")[1]
        self.assertEqual([o["short_id"] for o in command["others"] if o["kind"] == "tracker_item"], ["ACME-331"])
        [held] = [n for n in command["not_yet"] if n.get("short_id") == "ACME-180"]
        self.assertEqual((held["for"], held["plain"]), (None, "Parked · waits on ticket ACME-63 done"))
        self.assertEqual(command["counts"]["others"], len(command["others"]))
        self.assertIn("Parked, starting by themselves: 1 on a check code makes", command["waiting_line"])

    def test_rows_stay_in_their_company(self):
        self.receipts([item(ITEM, "WALL-1", "Walled item", "started", [nick()], day(1)) | {
            "session": {"anchor": "tracker:plane/WALL", "kind": "tracker"},
            "source": {"adapter": "tracker", "key": "tracker/plane/WALL/item/" + ITEM + "/" + "0" * 64},
            "payload": {**item()["payload"], "project": "WALL", "ref": "WALL-1", "assignees": [nick()], "due": day(1)}}], tenant="example-co")
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            self.assertEqual(conn.execute("SELECT count(*) FROM tracker_entry WHERE project = 'WALL'").fetchone()[0], 0)
            conn.execute("SELECT set_config('app.tenant', '', true)")
            self.assertEqual(conn.execute("SELECT count(*) FROM tracker_entry").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM tracker_project").fetchone()[0], 0)
        self.receipts(self.roadmap())
        mine = self.get("/v1/tracker")[1]
        self.assertIn(("example-co", "WALL-1"), [(i["company"], i["ref"]) for i in mine["items"]])
        self.assertEqual(
            {g["company"]: g["items"] for g in mine["module_groups"] if g["id"] is None},
            {company: [i for i in mine["items"] if i["company"] == company and not i["modules"]]
             for company in ("bromigos", "example-co")},
        )
        member = self.get("/v1/tracker?companies=example-co,bromigos", token=KEYS.token(sub=MEMBER))[1]
        self.assertNotIn("WALL-1", [i["ref"] for i in member["items"]])
        self.assertEqual({g["company"] for g in member["module_groups"]}, {"bromigos"})
        outsider = self.get("/v1/tracker", token=KEYS.token(sub=OUTSIDER))[1]
        self.assertEqual([i["ref"] for i in outsider["items"]], ["WALL-1"])
        status, board = self.svc("/v1/svc/tracker")
        self.assertNotIn("WALL-1", [i["ref"] for i in board["items"]])
        self.assertEqual({g["company"] for g in board["module_groups"]}, {"bromigos"})


if __name__ == "__main__":
    unittest.main()
