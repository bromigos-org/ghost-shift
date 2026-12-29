"""Linear read into Plane (linearsync.py; docs/linear.md, "Synced through
Plane"). Linear and Plane are stand-ins that answer as the
desks the sync uses (LinearDesk, PlaneDesk) do: Linear answers only open
issues of the team asked for, Plane only finds labels (never makes them).
What a pass must never do: write anything to Linear, or leave an item ready
while its issue has a stop label, isn't open, or wasn't read whole."""

from __future__ import annotations

import json
import math
import os
import re
import sys
import unittest
import uuid
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import linear  # noqa: E402
import linearsync  # noqa: E402
import test_broker  # noqa: E402
import test_linear  # noqa: E402

TEAM = "11111111-1111-4111-8111-111111111111"
OTHER_TEAM = "33333333-3333-4333-8333-333333333333"
PROJECT = "22222222-2222-4222-8222-222222222222"
STOP = ["needs-founder", "blocked", "on-hold: R&D freeze"]
CONFIG = ('{"businesses": {"acme": {"teams": ["NOL"], "project": "GHOST", "ready": "agent-ready", '
          '"stop": ["needs-founder", "blocked", "on-hold: R&D freeze"]}}}')


LABEL = "44444444-4444-4444-8444-444444444444"
NICK, JANE = "55555555-5555-4555-8555-555555555551", "55555555-5555-4555-8555-555555555552"


def _id() -> str:
    return str(uuid.uuid4())


class FakeLinear:
    """LinearDesk's surface the sync uses: it only ever reads."""

    def __init__(self):
        self.sites = {"acme": "linear-site"}
        self.issues = {}      # id -> {state, labels: [(parent, name)], team, more}
        self.fail = None      # an answer to give instead, once
        self.queries = []
        self.history = {}     # id -> its history's entries
        self.creators = {}    # id -> who made it
        self.credential_error = None
        self.team_nodes = [{"id": TEAM, "key": "NOL"}]

    def add(self, *labels, state="unstarted", team=TEAM):
        ident = _id()
        self.issues[ident] = {"state": state, "team": team, "more": False,
                              "labels": [tuple(x) if isinstance(x, tuple) else (None, x) for x in labels]}
        return ident

    def credential(self, business, site, deadline):
        if self.credential_error is not None:
            raise self.credential_error
        return "linear-token"

    def _data(self, site, token, query, variables, deadline):
        self.queries.append(query)
        if query == linearsync._TEAMS:
            return {"teams": {"nodes": [n for n in self.team_nodes if n["key"] in variables["keys"]]}}
        if query == linearsync._SET_BY:
            entries, start = self.history.get(variables["id"], []), int(variables["after"] or 0)
            return {"issue": {"createdAt": "2026-12-22T06:00:00Z", "creator": self.creators.get(variables["id"]), "history": {
                "nodes": entries[start:start + 100], "pageInfo": {"hasNextPage": start + 100 < len(entries), "endCursor": str(start + 100)}}}}
        if query != linearsync._OPEN:
            raise AssertionError("the sync sends nothing but its two reads")
        if self.fail is not None:
            answer, self.fail = self.fail, None
            return answer
        nodes = []
        for ident, issue in self.issues.items():
            if issue["team"] != variables["team"] or issue["state"] in ("completed", "canceled"):
                continue
            nodes.append({"id": ident, "identifier": "ticket 1", "title": "A private title", "description": "Private words",
                          "priority": 0, "url": "https://linear.app/x", "creator": {"id": _id()}, "team": {"id": issue["team"]},
                          "updatedAt": "2026-12-22T09:00:00Z", **issue.get("node", {}),
                          "state": {"type": issue["state"]},
                          "labels": {"nodes": [{"id": LABEL if n == "agent-ready" else _id(), "name": n, "parent": {"name": p} if p else None} for p, n in issue["labels"]],
                                     "pageInfo": {"hasNextPage": issue["more"]}}})
        return {"issues": {"nodes": nodes, "pageInfo": {"hasNextPage": False, "endCursor": None}}}


class FakePlane:
    """PlaneDesk's surface the sync uses. Labels are only found."""

    GROUPS = ("backlog", "unstarted", "started", "completed", "cancelled")

    def __init__(self, labels=("mirror", "link-only", "agent-ready", "needs-founder", "blocked", "on-hold: R&D freeze",
                               "repo:app", "repo:site", "ghost-note")):
        self.sites = {"acme": "plane-site"}
        self.states = {_id(): {"name": g, "group": g, "sequence": n} for n, g in enumerate(self.GROUPS)}
        self.labels = {_id(): name for name in labels}
        self.items = {}    # item id -> {external_id, labels, state, name}
        self.writes = []
        self.refuse = []   # statuses to answer the next writes with
        self.forgotten = 0
        self.reads = 0
        self.per_page = 500

    def token(self, business):
        return "plane-token"

    def _results(self, site, token, path, deadline):
        assert path == "projects/?per_page=100", path
        return [{"id": PROJECT, "identifier": "GHOST"}, {"id": _id(), "identifier": "OTHER"}]

    def forget_labels(self, business, project_id):
        self.forgotten += 1

    def _labels(self, business, site, token, project_id, deadline):
        return dict(self.labels)

    def _states(self, business, site, token, project_id, deadline):
        return dict(self.states)

    def _listed(self, business, site, token, project_id, fields, deadline):
        return [{"id": k, "labels": list(v["labels"]), "state": v["state"], "external_source": "linear",
                 "external_id": v["external_id"]} for k, v in self.items.items()]

    def _get(self, site, token, path, deadline):
        one = path.split("/work-items/")[1].split("/")[0]
        if one in self.items:
            assert path.endswith("/?fields=id,name,description_html"), path
            self.reads += 1
            return {"id": one, "name": self.items[one]["name"], "description_html": self.items[one].get("html", "")}
        # The project's item list, as Plane pages it (per_page, next_cursor, total_count).
        assert path.startswith(f"projects/{PROJECT}/work-items/?per_page=500&"), path
        rows = self._listed("acme", site, token, PROJECT, "", deadline)
        page = int(path.split("cursor=500:")[1].split(":")[0]) if "cursor=" in path else 0
        more = len(rows) > (page + 1) * self.per_page
        return {"results": rows[page * self.per_page:(page + 1) * self.per_page], "total_count": len(rows),
                "next_page_results": more, "next_cursor": f"500:{page + 1}:0" if more else None}

    def label(self, name):
        return next(k for k, v in self.labels.items() if v == name)

    def item_for(self, ident):
        return next((i for i in self.items.values() if i["external_id"] == ident), None)

    def names(self, ident):
        return {self.labels[label] for label in self.item_for(ident)["labels"]}

    def _call(self, site, token, method, path, deadline, body=None):
        self.writes.append((method, body))
        if self.refuse:
            return self.refuse.pop(0), {}
        if method == "POST":
            if self.item_for(body["external_id"]) is not None:
                return 409, {"id": _id()}
            made = _id()
            self.items[made] = {"external_id": body["external_id"], "labels": list(body["labels"]),
                                "state": body.get("state"), "name": body["name"], "html": body["description_html"]}
            return 201, {"id": made}
        if method == "PATCH":
            item = self.items[path.rstrip("/").split("/")[-1]]
            item["labels"] = list(body.get("labels", item["labels"]))
            item["name"], item["html"] = body.get("name", item["name"]), body.get("description_html", item.get("html"))
            return 200, {}
        raise AssertionError("an unexpected Plane call")


def fields_of(source, meta, viewer, policy):
    # The real rule (broker.py mirror_fields) for what the sync passes: no viewer, nobody trusted.
    assert viewer is None and policy == {"body": "link_only", "titles": "neutral", "trusted": ()}
    return {"name": f"Linear {meta['ref']}", "text": "Mirrored, link only.", "priority": "none", "link_only": True}


class Base(unittest.TestCase):
    def setUp(self):
        self.linear, self.plane, self.rings, self.lines = FakeLinear(), FakePlane(), [], []

    def sync(self, **more):
        config = linearsync.parse_sync_config(CONFIG, self.linear.sites, self.plane.sites)
        return linearsync.LinearPlaneSync(config, self.linear, self.plane, fields_of, lambda text: "",
                                          ring=lambda business, why: self.rings.append(why), log=lambda **fields: self.lines.append(fields), **more)


class Sync(Base):
    def test_a_ready_issue_reaches_plane_and_linear_is_only_read(self):
        ident = self.linear.add("agent-ready", "repo:app", "not-carried")
        sync = self.sync()
        counts = sync.run_once("acme")
        self.assertEqual(self.plane.names(ident), {"mirror", "link-only", "agent-ready", "repo:app"})
        self.assertEqual(self.plane.item_for(ident)["name"], "Linear ticket 1", "a neutral title, never the issue's")
        self.assertEqual((counts["made"], counts["ready"], self.rings), (1, 1, ["plane"]))
        writes = len(self.plane.writes)
        sync.run_once("acme")
        self.assertEqual(len(self.plane.writes), writes, "nothing changed, nothing written")
        self.assertEqual(set(self.linear.queries), {linearsync._TEAMS, linearsync._OPEN})
        self.assertNotIn("Private", str(self.lines))

    def test_each_stop_label_overrides_agent_ready(self):
        for stop in [*STOP, ("on-hold", "R&D freeze")]:
            with self.subTest(stop=stop):
                self.linear, self.plane = FakeLinear(), FakePlane()
                sync = self.sync()
                # Both from the start: made carrying the stop label, never ready.
                first = self.linear.add("agent-ready", stop)
                sync.run_once("acme")
                self.assertIn("on-hold: R&D freeze" if isinstance(stop, tuple) else stop, self.plane.names(first))
                self.assertNotIn("agent-ready", self.plane.names(first))
                # Ready first, then the stop label put on in Linear.
                second = self.linear.add("agent-ready")
                sync.run_once("acme")
                self.assertIn("agent-ready", self.plane.names(second))
                self.linear.issues[second]["labels"].append(stop if isinstance(stop, tuple) else (None, stop))
                sync.run_once("acme")
                self.assertNotIn("agent-ready", self.plane.names(second))
                # Someone puts the ready label on in Plane meanwhile: taken off again.
                self.plane.item_for(second)["labels"].append(self.plane.label("agent-ready"))
                sync.run_once("acme")
                self.assertNotIn("agent-ready", self.plane.names(second))
                # The stop label off in Linear: ready again.
                self.linear.issues[second]["labels"] = [(None, "agent-ready")]
                sync.run_once("acme")
                self.assertIn("agent-ready", self.plane.names(second))
                self.assertEqual(set(self.linear.queries), {linearsync._TEAMS, linearsync._OPEN})

    def test_labels_follow_linear_and_everything_else_on_the_item_stays(self):
        ident = self.linear.add("agent-ready", "repo:app")
        sync = self.sync()
        sync.run_once("acme")
        item = self.plane.item_for(ident)
        item["labels"].append(self.plane.label("ghost-note"))
        self.linear.issues[ident]["labels"] = [(None, "agent-ready"), (None, "repo:site")]
        sync.run_once("acme")
        self.assertEqual(self.plane.names(ident), {"mirror", "link-only", "agent-ready", "repo:site", "ghost-note"})

    def test_an_issue_no_longer_open_in_the_team_is_never_ready(self):
        for change in ("completed", "canceled", "moved", "deleted"):
            with self.subTest(change=change):
                self.linear, self.plane = FakeLinear(), FakePlane()
                ident = self.linear.add("agent-ready")
                sync = self.sync()
                sync.run_once("acme")
                if change == "moved":
                    self.linear.issues[ident]["team"] = OTHER_TEAM
                elif change == "deleted":
                    del self.linear.issues[ident]
                else:
                    self.linear.issues[ident]["state"] = change
                sync.run_once("acme")
                self.assertEqual(self.plane.names(ident), {"mirror", "link-only"})

    def test_one_issue_not_read_whole_takes_readiness_away_everywhere(self):
        ready = self.linear.add("agent-ready", "repo:app")
        sync = self.sync()
        sync.run_once("acme")
        data = self.linear._data
        cut = self.linear.add("agent-ready", "repo:site")     # the issue whose labels don't come whole
        self.linear.add("agent-ready")                        # a new ready issue: never made on doubt
        cuts = {
            "more labels than read": lambda node: node["labels"]["pageInfo"].update(hasNextPage=True),
            "a group without its name": lambda node: node["labels"]["nodes"].append({"id": _id(), "name": "R&D freeze", "parent": {}}),
            "no parent field": lambda node: node["labels"]["nodes"].append({"id": _id(), "name": "R&D freeze"}),
            "a label without a name": lambda node: node["labels"]["nodes"].append({"id": _id(), "name": " ", "parent": None}),
        }
        for why, spoil in cuts.items():
            with self.subTest(why=why):
                def spoilt(site, token, query, variables, deadline, spoil=spoil):
                    answer = data(site, token, query, variables, deadline)
                    for node in (answer.get("issues") or {}).get("nodes", []):
                        if node["id"] == cut:
                            spoil(node)
                    return answer
                self.plane.item_for(ready)["labels"] = [self.plane.label(n) for n in ("mirror", "link-only", "repo:app", "agent-ready")]
                self.linear._data = spoilt
                before = len(self.plane.writes)
                counts = sync.run_once("acme")
                self.assertEqual(counts["why"].get("linear_labels_cut"), 1, why)
                self.assertEqual(self.plane.names(ready), {"mirror", "link-only", "repo:app"}, "only readiness taken away")
                self.assertTrue(all(m == "PATCH" for m, _b in self.plane.writes[before:]), "nothing made on doubt")
                self.assertEqual(len(self.plane.items), 1)
        self.linear._data = data
        sync.run_once("acme")
        self.assertIn("agent-ready", self.plane.names(ready))
        self.assertEqual(len(self.plane.items), 3)

    def test_a_linear_credential_that_fails_takes_readiness_away(self):
        ready = self.linear.add("agent-ready")
        sync = self.sync()
        sync.run_once("acme")
        self.linear.credential_error = RuntimeError("renewal refused")
        counts = sync.run_once("acme")
        self.assertEqual(counts["why"].get("RuntimeError"), 1)
        self.assertNotIn("agent-ready", self.plane.names(ready))

    def test_a_team_whose_key_moved_is_doubt(self):
        ready = self.linear.add("agent-ready")
        sync = self.sync()
        sync.run_once("acme")
        self.linear.team_nodes = [{"id": OTHER_TEAM, "key": "NOL"}]    # NOL now names another team: its issues aren't these
        sync.run_once("acme")
        self.assertNotIn("agent-ready", self.plane.names(ready))
        self.linear.team_nodes = []
        self.assertEqual(sync.run_once("acme")["why"].get("unknown_team"), 1)

    def test_revocations_get_their_own_time_and_each_is_tried(self):
        idents = [self.linear.add("agent-ready") for _ in range(3)]
        clock = [0.0]
        sync = self.sync(monotonic=lambda: clock[0])
        sync.run_once("acme")
        data = self.linear._data

        def slow(*a):        # Linear spends the whole pass, then fails
            clock[0] += linearsync.PASS_SECONDS + 1
            raise RuntimeError("timeout")
        self.linear._data = slow
        deadlines = []
        call = self.plane._call
        refused = [True]

        def watched(site, token, method, path, deadline, body=None):
            deadlines.append(deadline - clock[0])
            if refused.pop() if refused else False:
                raise RuntimeError("connection reset")
            return call(site, token, method, path, deadline, body)
        self.plane._call = watched
        counts = sync.run_once("acme")
        self.assertTrue(all(left > 0 for left in deadlines), "every revocation had time left")
        self.assertEqual(counts["revoked"], 2)
        self.assertEqual(sum("agent-ready" in self.plane.names(i) for i in idents), 1, "one refused, the others still taken away")
        self.linear._data = data

    def test_states_are_read_only_to_make_an_item(self):
        ready = self.linear.add("agent-ready")
        sync = self.sync()
        sync.run_once("acme")
        self.linear.issues[ready]["labels"].append((None, "blocked"))
        self.plane._states = lambda *a: (_ for _ in ()).throw(RuntimeError("states down"))
        sync.run_once("acme")
        self.assertNotIn("agent-ready", self.plane.names(ready))

    def test_a_refused_revocation_holds_every_grant(self):
        stopped, other = self.linear.add("agent-ready"), self.linear.add("agent-ready")
        sync = self.sync()
        sync.run_once("acme")
        self.plane.item_for(other)["labels"].remove(self.plane.label("agent-ready"))
        self.linear.issues[stopped]["labels"].append((None, "blocked"))
        self.linear.add("agent-ready")
        self.plane.refuse = [503]
        counts = sync.run_once("acme")
        self.assertEqual(counts["why"].get("gives_held"), 1)
        self.assertNotIn("agent-ready", self.plane.names(other))
        self.assertEqual(len(self.plane.items), 2, "nothing made")

    def test_doubt_takes_readiness_away_and_changes_nothing_else(self):
        ready = self.linear.add("agent-ready", "repo:app")
        sync = self.sync()
        sync.run_once("acme")
        self.assertIn("agent-ready", self.plane.names(ready))
        node = lambda **over: {"id": _id(), "identifier": "ticket 2", "priority": 0, "url": "u", "team": {"id": TEAM},  # noqa: E731
                               "state": {"type": "unstarted"},
                               "labels": {"nodes": [], "pageInfo": {"hasNextPage": False}}, **over}
        doubts = {
            "an answer out of shape": {"errors": "x"},
            "a bad id": {"issues": {"nodes": [node(id="not-an-id")], "pageInfo": {"hasNextPage": False}}},
            "a closed issue despite the filter": {"issues": {"nodes": [node(state={"type": "completed"})], "pageInfo": {"hasNextPage": False}}},
            "no state": {"issues": {"nodes": [node(state=None)], "pageInfo": {"hasNextPage": False}}},
            "another team": {"issues": {"nodes": [node(team={"id": OTHER_TEAM})], "pageInfo": {"hasNextPage": False}}},
            "an issue twice": {"issues": {"nodes": [node(id=ready), node(id=ready)], "pageInfo": {"hasNextPage": False}}},
            "more pages and no cursor": {"issues": {"nodes": [], "pageInfo": {"hasNextPage": True}}},
            "an empty cursor": {"issues": {"nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": ""}}},
            "no pageInfo": {"issues": {"nodes": []}},
        }
        for why, answer in doubts.items():
            with self.subTest(why=why):
                self.plane.item_for(ready)["labels"].append(self.plane.label("agent-ready"))
                self.linear.fail = answer
                counts = sync.run_once("acme")
                self.assertEqual(counts["why"].get("fail_closed"), 1, why)
                self.assertEqual(self.plane.names(ready), {"mirror", "link-only", "repo:app"}, "only readiness taken away")
        # A cursor that doesn't move: doubt too.
        self.linear.fail = None
        repeat = {"issues": {"nodes": [], "pageInfo": {"hasNextPage": True, "endCursor": "c1"}}}
        answers = [repeat, repeat]
        self.linear._data, data = (lambda *a: answers.pop(0)), self.linear._data
        self.plane.item_for(ready)["labels"].append(self.plane.label("agent-ready"))
        self.assertEqual(sync.run_once("acme")["why"].get("fail_closed"), 1)
        self.assertNotIn("agent-ready", self.plane.names(ready))
        self.linear._data = data
        # Read whole again: ready again.
        sync.run_once("acme")
        self.assertIn("agent-ready", self.plane.names(ready))
        # Plane without the ready label: nothing can be ready, nothing is done.
        self.plane.labels.pop(self.plane.label("agent-ready"))
        self.assertEqual(sync.run_once("acme")["why"], {"plane_no_ready_label": 1})
        self.plane.labels[_id()] = "agent-ready"
        sync.run_once("acme")
        # A write Plane refuses: counted, and mended by the next pass.
        fresh = self.linear.add("agent-ready")
        self.plane.refuse = [503]
        self.assertEqual(sync.run_once("acme")["why"], {"plane_make_503": 1})
        sync.run_once("acme")
        self.assertIn("agent-ready", self.plane.names(fresh))
        self.assertGreaterEqual(self.plane.forgotten, 4, "Plane's label catalog is read fresh every pass")

    def test_readiness_is_taken_away_before_any_is_given_and_every_linked_item_is_mended(self):
        stopped, ready = self.linear.add("agent-ready"), self.linear.add("agent-ready")
        sync = self.sync()
        sync.run_once("acme")
        # A second item for the stopped issue, made elsewhere, ready too.
        self.plane.items[_id()] = {"external_id": stopped, "labels": [self.plane.label("agent-ready")], "state": None, "name": "two"}
        self.linear.issues[stopped]["labels"].append((None, "blocked"))
        self.plane.item_for(ready)["labels"].remove(self.plane.label("agent-ready"))
        before = len(self.plane.writes)
        sync.run_once("acme")
        writes = self.plane.writes[before:]
        ready_id = self.plane.label("agent-ready")
        order = [ready_id in body["labels"] for _method, body in writes]
        self.assertEqual(order, sorted(order), "every revocation before the grant")
        self.assertTrue(all(ready_id not in i["labels"] for i in self.plane.items.values() if i["external_id"] == stopped))
        # An item whose labels Plane didn't say is never written over, and
        # the list isn't whole: the others only lose readiness.
        listed = self.plane._listed
        self.plane._listed = lambda *a: [{**w, "labels": None} if w["external_id"] == stopped else w for w in listed(*a)]
        before = len(self.plane.writes)
        self.assertEqual(sync.run_once("acme")["why"].get("plane_list_cut"), 1)
        self.assertEqual([b["labels"] for _m, b in self.plane.writes[before:]],
                         [sorted(set(self.plane.item_for(ready)["labels"]))], "only the readable item, only readiness off")
        self.assertNotIn("agent-ready", self.plane.names(ready))
        self.plane._listed = listed

    def test_a_plane_list_that_did_not_come_whole_takes_readiness_away(self):
        idents = [self.linear.add("agent-ready") for _ in range(3)]
        sync = self.sync()
        self.plane.per_page = 2
        sync.run_once("acme")
        self.assertTrue(all("agent-ready" in self.plane.names(i) for i in idents), "every page read")
        get = self.plane._get
        cuts = {
            "more pages, no cursor": lambda *a: {**get(*a), "next_cursor": None},
            "a cursor that doesn't move": lambda *a: {**get(*a), "next_cursor": "500:0:0"},
            "fewer than total_count": lambda *a: {**get(*a), "total_count": 4},
            "no total_count": lambda *a: {k: v for k, v in get(*a).items() if k != "total_count"},
            "an item twice": lambda *a: {**get(*a), "results": get(*a)["results"][:1] * 2} if "cursor=" in a[2] else get(*a),
            "a row out of shape": lambda *a: {**get(*a), "results": [{"id": "x"}, *get(*a)["results"][1:]]},
            "a total that changes": lambda *a: {**get(*a), "total_count": 3 + ("cursor=" in a[2])},
            "a page Plane refused": lambda *a: (_ for _ in ()).throw(RuntimeError("503")) if "cursor=" in a[2] else get(*a),
        }
        for why, cut in cuts.items():
            with self.subTest(why=why):
                self.plane._get = get
                sync.run_once("acme")
                self.plane._get = cut
                before = len(self.plane.writes)
                counts = sync.run_once("acme")
                self.assertEqual(counts["why"].get("plane_list_cut"), 1, why)
                read = [i for i in idents if "agent-ready" not in self.plane.names(i)]
                self.assertGreaterEqual(len(read), 1, "readiness taken off what was read")
                self.assertFalse(any(m == "POST" for m, _b in self.plane.writes[before:]), "nothing made on doubt")
        self.plane._get = get

    def test_an_item_made_meanwhile_is_left_to_the_next_pass(self):
        ident = self.linear.add("agent-ready", "blocked")
        sync = self.sync()
        listed = self.plane._listed
        self.plane._listed = lambda *a: []           # the hub makes it after this pass listed
        self.plane.items[_id()] = {"external_id": ident, "labels": [self.plane.label("agent-ready")], "state": None, "name": "hub's"}
        counts = sync.run_once("acme")
        self.assertEqual(counts["why"], {"made_meanwhile": 1})
        self.assertEqual(self.plane.item_for(ident)["name"], "hub's", "nothing of the hub's item rewritten")
        self.plane._listed = listed
        sync.run_once("acme")
        self.assertNotIn("agent-ready", self.plane.names(ident), "the next pass takes readiness off")

    def test_a_missing_plane_label_is_said_and_readiness_still_withheld(self):
        self.plane.labels.pop(self.plane.label("on-hold: R&D freeze"))
        ident = self.linear.add("agent-ready", "on-hold: R&D freeze")
        counts = self.sync().run_once("acme")
        self.assertEqual(self.plane.names(ident), {"mirror", "link-only"})
        self.assertEqual(counts["why"].get("plane_no_label"), 1)

    def test_the_configuration_is_strict(self):
        sites = (self.linear.sites, self.plane.sites)
        good = linearsync.parse_sync_config(CONFIG, *sites)["acme"]
        self.assertEqual(good["stop"], ("needs-founder", "blocked", "on-hold:r&d freeze"))
        self.assertEqual(linearsync.label_key("on-hold:R&D freeze"), linearsync.label_key("On-Hold : r&d freeze"))
        for bad in ('"write_back": ["labels"]', '"stop": ["agent-ready"]', '"stop": [7]', '"ready": ""', '"body": "full"',
                    '"stop": ["mirror"]', '"labels": ["link-only"]'):
            with self.assertRaises(linearsync.SyncConfigError, msg=bad):
                linearsync.parse_sync_config(
                    '{"businesses": {"acme": {"teams": ["NOL"], "project": "GHOST", "ready": "agent-ready", %s}}}' % bad, *sites)
        with self.assertRaises(linearsync.SyncConfigError, msg="no ready label"):
            linearsync.parse_sync_config('{"businesses": {"acme": {"teams": ["NOL"], "project": "GHOST"}}}', *sites)


def points(query: str) -> int:
    """What Linear counts for a query (linear.app/developers/rate-limiting,
    read 2026-12-22): 0.1 a property, 1 an object, a connection its children
    times its `first` (50 without one)."""
    words = re.findall(r"[A-Za-z]+(?:\([^()]*(?:\{.*?\}\}*)?[^()]*\))?|[{}]", re.sub(r"\s+", " ", query[query.index("{"):]))

    def body(at, times=1.0):
        total = 0.0
        while words[at] != "}":
            name = words[at]
            if at + 1 < len(words) and words[at + 1] == "{":
                first = re.search(r"first: (\d+)", name)
                inner, at = body(at + 2)
                total += (float(first.group(1)) if first else 1.0) * (inner + (0 if first else 1))
            else:
                total, at = total + 0.1, at + 1
        return total * times, at + 1
    return math.ceil(body(1)[0])


class Allowed(Base):
    """What the company allows: whose text the items carry (`text`), and who
    may start work (`may_start`)."""

    def allowed(self, text="handed_over", people=(NICK,), **more):
        sync = self.sync(clock=lambda: linearsync._time("2026-12-22T10:00:00Z"), monotonic=lambda: self.mono, plain=broker.plain_text, **more)
        sync.html, sync.fields_of = broker.plane_description_html, broker.mirror_fields
        sync.config["acme"].update(text=text, may_start=frozenset(people))
        return sync

    def setUp(self):
        super().setUp()
        self.mono = 1000.0

    @staticmethod
    def person(who, **changes):
        return {"id": who, "name": "Nick", "displayName": "nick", "admin": False, "guest": False, "active": True, "app": False, **changes} if who else None

    def put_on(self, ident, who=NICK, at="2026-12-22T08:00:00Z", **changes):
        actor = self.person(who, **changes)
        self.linear.history.setdefault(ident, []).append({"createdAt": at, "addedLabelIds": [LABEL], "removedLabelIds": None, "actor": actor})

    def work(self, ident):
        return next(k for k, v in self.plane.items.items() if v["external_id"] == ident)

    def test_every_query_fits_linears_limits(self):
        self.assertEqual(points("query Q { issues(first: 100) { nodes { id labels(first: 100) { nodes { id } } } } }"), 11_110)
        self.assertLessEqual(points(linearsync._OPEN), linearsync.PAGE_POINTS)
        self.assertLessEqual(points(linearsync._SET_BY), linearsync.HISTORY_POINTS)
        self.assertLess(max(linearsync.PAGE_POINTS, linearsync.HISTORY_POINTS), 10_000, "Linear refuses a query over this")

    def test_a_pass_waits_for_what_the_last_one_cost(self):
        sync = self.allowed()
        self.linear.add("agent-ready")
        sync.run_once("acme")
        self.assertAlmostEqual(sync.wait_after("acme"), (linearsync.PAGE_POINTS + linearsync.HISTORY_POINTS) * 3600 / 500_000)
        sync._points["acme"] = 10 * linearsync.PAGE_POINTS          # 930 open issues
        self.assertAlmostEqual(sync.wait_after("acme") / 60, 8.88)

    def test_by_default_no_text_leaves_linear_and_nobody_starts_work(self):
        ident = self.linear.add("agent-ready")
        self.put_on(ident)
        config = linearsync.parse_sync_config(CONFIG, self.linear.sites, self.plane.sites)["acme"]
        self.assertEqual((config["text"], config["may_start"]), ("none", frozenset()))
        sync = self.allowed(config["text"], config["may_start"])
        sync.run_once("acme")
        self.assertNotIn("rivate", str(self.plane.items))
        self.assertIsNone(sync.handed("acme", self.work(ident)))
        # With people named but no text allowed, an empty item is still nobody's hand-over.
        sync = self.allowed("none")
        sync.run_once("acme")
        self.assertIsNone(sync.handed("acme", self.work(ident)))

    def test_handed_over_only_carries_the_ready_ones(self):
        ready, plain, held = self.linear.add("agent-ready", "repo:app"), self.linear.add("repo:app"), self.linear.add("agent-ready", "blocked")
        self.allowed().run_once("acme")
        item = self.plane.item_for(ready)
        self.assertEqual((item["name"], self.plane.names(ready)), ("A private title", {"mirror", "agent-ready", "repo:app"}))
        self.assertIn("Private words", item["html"])
        for other in (plain, held):
            self.assertEqual(self.plane.item_for(other)["name"], "Linear ticket 1")
            self.assertNotIn("Private", self.plane.item_for(other)["html"])
            self.assertIn("link-only", self.plane.names(other))
        self.allowed("all").run_once("acme")
        self.assertEqual({i["name"] for i in self.plane.items.values()}, {"A private title"})

    def test_an_item_gets_its_text_with_its_ready_label_and_follows_linear(self):
        ident = self.linear.add("repo:app")
        sync = self.allowed()
        sync.run_once("acme")
        self.linear.issues[ident]["labels"].append((None, "agent-ready"))
        self.plane.writes.clear()
        sync.run_once("acme")
        [(method, body)] = self.plane.writes
        self.assertEqual((method, sorted(body)), ("PATCH", ["description_html", "labels", "name"]), "never ready before its text is there")
        reads = self.plane.reads
        sync.run_once("acme")
        self.assertEqual((len(self.plane.writes), self.plane.reads), (1, reads), "nothing changed: no read, no write")
        self.linear.issues[ident]["node"] = {"description": "Other words"}
        sync.run_once("acme")
        self.assertIn("Other words", self.plane.item_for(ident)["html"])

    def test_a_text_that_waits_for_a_later_pass_holds_its_ready_label(self):
        ids = [self.linear.add("repo:app") for _ in range(3)]
        sync = self.allowed()
        sync.run_once("acme")
        for ident in ids:
            self.linear.issues[ident]["labels"].append((None, "agent-ready"))
        with mock.patch.object(linearsync, "TEXTS_A_PASS", 2):
            self.assertEqual(sync.run_once("acme")["why"].get("text_later"), 1)
            self.assertEqual(sum("agent-ready" in self.plane.names(i) for i in ids), 2)
            sync.run_once("acme")
        self.assertTrue(all("agent-ready" in self.plane.names(i) and self.plane.item_for(i)["name"] == "A private title" for i in ids))

    def test_a_long_description_is_not_cut_short_in_silence(self):
        ident = self.linear.add("agent-ready")
        self.linear.issues[ident]["node"] = {"description": "word " * 3000 + "THE END"}
        self.allowed().run_once("acme")
        self.assertIn("THE END", self.plane.item_for(ident)["html"])

    def test_the_person_who_put_the_label_on_hands_it_over(self):
        ident = self.linear.add("agent-ready")
        self.put_on(ident, JANE, at="2026-12-22T07:00:00Z")
        self.put_on(ident)
        sync = self.allowed()
        sync.run_once("acme")
        self.assertEqual(sync.handed("acme", self.work(ident)), {"id": NICK, "name": "nick", "role": 15, "bot": False, "at": "2026-12-22T08:00:00Z"})
        self.assertIn("plane", self.rings)
        asked = self.linear.queries.count(linearsync._SET_BY)
        sync.run_once("acme")
        self.assertEqual(self.linear.queries.count(linearsync._SET_BY), asked, "an unchanged issue is not asked again")
        self.mono += 3 * 3600
        self.assertIsNone(sync.handed("acme", self.work(ident)), "no pass has said so for hours")

    def test_any_doubt_about_who_hands_nothing_over(self):
        off = {"createdAt": "2026-12-22T08:30:00Z", "addedLabelIds": None, "removedLabelIds": [LABEL], "actor": {"id": NICK}}
        for name, make in {
            "somebody not on the list": lambda i: self.put_on(i, JANE),
            "a bot": lambda i: self.put_on(i, app=True),
            "an integration: nobody named": lambda i: self.put_on(i, None),
            "a guest": lambda i: self.put_on(i, guest=True),
            "someone who has left": lambda i: self.put_on(i, active=False),
            "someone else put it on again later": lambda i: (self.put_on(i), self.put_on(i, JANE, at="2026-12-22T08:10:00Z")),
            "a bot put it on again later": lambda i: (self.put_on(i), self.put_on(i, None, at="2026-12-22T08:10:00Z")),
            "it was taken off since": lambda i: (self.put_on(i), self.linear.history[i].append(off)),
            "the history does not say": lambda i: None,
            "another label": lambda i: (self.put_on(i), self.linear.history[i][0].update(addedLabelIds=[_id()])),
            "it changed a moment ago": lambda i: (self.put_on(i), self.linear.issues[i].update(node={"updatedAt": "2026-12-22T09:59:00Z"})),
        }.items():
            with self.subTest(name):
                self.setUp()
                ident = self.linear.add("agent-ready")
                make(ident)
                sync = self.allowed()
                counts = sync.run_once("acme")
                self.assertIn("agent-ready", self.plane.names(ident))
                self.assertIsNone(sync.handed("acme", self.work(ident)))
                self.assertEqual((counts["handed"], counts["why"]), (0, {"not_handed_over": 1}))

    def created_with_it(self, who=NICK, history=(), **changes):
        """What the sync says of an issue made with the ready label on it."""
        self.setUp()
        ident = self.linear.add("agent-ready")
        self.linear.creators[ident] = self.person(who, **changes)
        self.linear.history[ident] = list(history)
        sync = self.allowed()
        counts = sync.run_once("acme")
        self.assertIn("agent-ready", self.plane.names(ident))
        return sync.handed("acme", self.work(ident)), counts

    def test_an_issue_made_with_the_label_is_its_creators(self):
        other = {"createdAt": "2026-12-22T07:00:00Z", "addedLabelIds": [_id()], "removedLabelIds": [_id()], "actor": self.person(JANE)}
        for history in ([], [other]):
            who, counts = self.created_with_it(history=history)
            self.assertEqual(who, {"id": NICK, "name": "nick", "role": 15, "bot": False, "at": "2026-12-22T06:00:00Z"})
            self.assertEqual(counts["handed"], 1)

    def test_an_issue_made_with_it_by_anyone_else_hands_nothing_over(self):
        for name, (who, changes) in {"not on the list": (JANE, {}), "an app": (NICK, {"app": True}), "a guest": (NICK, {"guest": True}),
                                     "has left": (NICK, {"active": False}), "nobody named": (None, {})}.items():
            with self.subTest(name):
                self.assertEqual(self.created_with_it(who, **changes)[0], None)

    def test_an_automation_that_puts_it_back_never_speaks_for_the_creator(self):
        off = {"createdAt": "2026-12-22T07:00:00Z", "addedLabelIds": None, "removedLabelIds": [LABEL], "actor": self.person(NICK)}
        for actor in (None, self.person(JANE, app=True), self.person(NICK, app=True)):
            on = {"createdAt": "2026-12-22T07:30:00Z", "addedLabelIds": [LABEL], "removedLabelIds": None, "actor": actor}
            for history in ([off, on], [on, off]):        # in either order Linear may list them
                self.assertEqual(self.created_with_it(history=history)[0], None)
        self.assertIsNone(self.created_with_it(history=[off])[0], "taken off, and nothing says it came back")

    def test_a_long_history_is_read_on_and_one_past_the_bound_hands_nothing_over(self):
        note = {"createdAt": "2026-12-22T07:00:00Z", "addedLabelIds": None, "removedLabelIds": None, "actor": self.person(JANE)}
        most = 100 * linearsync.HISTORY_PAGES
        who, _counts = self.created_with_it(history=[note] * most)
        self.assertEqual((who["id"], self.linear.queries.count(linearsync._SET_BY)), (NICK, linearsync.HISTORY_PAGES))
        # What decides may be on the last page.
        bot = {**note, "addedLabelIds": [LABEL], "actor": None}
        self.assertIsNone(self.created_with_it(history=[note] * (most - 1) + [bot])[0])
        who, counts = self.created_with_it(history=[note] * (most + 1))
        self.assertIsNone(who)
        self.assertEqual(counts["why"], {"history_too_long": 1})
        self.assertEqual(self.linear.queries.count(linearsync._SET_BY), linearsync.HISTORY_PAGES, "and no further")
        # Put on again by a listed person: the newest entry says so, and older ones can't matter.
        on = {**note, "createdAt": "2026-12-22T08:00:00Z", "addedLabelIds": [LABEL], "actor": self.person(NICK)}
        who, _counts = self.created_with_it(JANE, history=[on] + [note] * (most + 1))
        self.assertEqual((who["id"], self.linear.queries.count(linearsync._SET_BY)), (NICK, 1))
        # Listed from old to new, a later page may still say otherwise: it is read.
        off = {**note, "createdAt": "2026-12-22T09:00:00Z", "removedLabelIds": [LABEL]}
        self.assertIsNone(self.created_with_it(history=[{**on, "createdAt": "2026-12-22T06:30:00Z"}] + [note] * 150 + [off])[0])
        # At one moment, the next page may hold another word on it.
        self.assertIsNone(self.created_with_it(history=[{**on, "createdAt": note["createdAt"]}] + [note] * 120 + [bot])[0])

    def test_a_label_off_or_a_doubtful_pass_ends_the_hand_over(self):
        ident = self.linear.add("agent-ready")
        self.put_on(ident)
        sync = self.allowed()
        for spoil in (lambda: self.linear.issues[ident]["labels"].append((None, "blocked")), lambda: setattr(self.linear, "fail", {"issues": None})):
            self.linear.issues[ident]["labels"] = [(None, "agent-ready")]
            sync.run_once("acme")
            self.assertIsNotNone(sync.handed("acme", self.work(ident)))
            spoil()
            sync.run_once("acme")
            self.assertIsNone(sync.handed("acme", self.work(ident)))

    def test_the_setting_is_strict(self):
        for bad in ('"text": "full"', '"text": true', '"may_start": "nick"', '"may_start": ["nick@acme.example"]'):
            with self.assertRaises(linearsync.SyncConfigError, msg=bad):
                linearsync.parse_sync_config(
                    '{"businesses": {"acme": {"teams": ["NOL"], "project": "GHOST", "ready": "agent-ready", %s}}}' % bad, self.linear.sites, self.plane.sites)


class InPlane(test_broker.PlaneCase):
    """What the tick is told of a linked item (PlaneDesk)."""

    BOT = "55555555-5555-4555-8555-555555555559"

    def setUp(self):
        if "github" not in test_broker.KEYS:
            test_broker.setUpModule()
        super().setUp()
        self.who = {"id": NICK, "name": "nick", "role": 15, "bot": False, "at": "2026-12-22T08:00:00Z"}
        self.issue = _id()
        item = self.fake.items[0]
        item.update(external_source="linear", external_id=self.issue, created_by=self.BOT)
        self.fake.activities[item["id"]] = [{"field": "labels", "verb": "updated", "new_identifier": test_broker.READY, "actor": self.BOT,
                                             "created_at": test_broker.stamp(self.now - 60)}]
        members = {self.BOT: {"name": "ghosts", "role": 15, "bot": True, "kind": "ghost", "ghost": None},
                   test_broker.MEMBER: {"name": "jane", "role": 20, "bot": False, "kind": "person", "ghost": None}}
        self.broker.plane._members = lambda *_a, **_k: members
        self.sync = mock.Mock(config={"example": {"project": "ACME", "teams": ("NOL",)}}, told=lambda _b, issue: issue == self.issue)
        self.sync.handed = lambda _business, work: self.who if work == item["id"] else None
        self.broker.plane.linear_sync = self.sync

    def test_the_bots_label_is_the_persons_who_put_it_on_in_linear(self):
        for _again in range(2):      # the second from the broker's memory of it
            project = self.document()["projects"][0]
            first = project["items"][0]
            self.assertEqual((first["ready_by"], first["linked"]), (self.who, {"linear": self.issue}))
            self.assertIsNone(first["written_by"], "the account that copied the words vouches for nothing")
            self.assertEqual(project["synced_from"], {"linear": ["NOL"]})
        self.who = None
        self.assertTrue(self.document()["projects"][0]["items"][0]["ready_by"]["bot"], "nobody: still the bot's, which hands nothing over")

    def test_the_last_good_list_asks_again_who_handed_it_over(self):
        """Served for up to six hours when Plane is slow: a hand-over the sync no longer vouches for is not in it."""
        self.document()
        self.fake.fail[f"projects/{test_broker.PROJECT}/work-items/"] = 504
        served = self.document()
        self.assertIn("stale", served)
        self.assertEqual(served["projects"][0]["items"][0]["ready_by"], self.who)
        self.assertEqual(served["projects"][0]["synced_from"], {"linear": ["NOL"]}, "or the tick would file each issue twice")
        self.who = None
        served = self.document()
        self.assertIn("stale", served)
        self.assertTrue(served["projects"][0]["items"][0]["ready_by"]["bot"])
        kept = broker.PlaneGoodRecord(self.broker.plane).snapshot(self.now)["good"][0][2]["projects"][0]["items"][0]
        self.assertEqual((kept["id"], kept["ready_by"]["id"]), (self.fake.items[0]["id"], self.BOT), "nor does a restart read back a hand-over")

    def test_a_persons_label_in_plane_stays_theirs(self):
        self.fake.activities[self.fake.items[0]["id"]][0]["actor"] = test_broker.MEMBER
        self.assertEqual(self.document()["projects"][0]["items"][0]["ready_by"]["id"], test_broker.MEMBER)


PEOPLE = {"id": NICK, "name": "Nick", "displayName": "nick", "admin": False, "guest": False, "active": True, "app": False}
APP = "55555555-5555-4555-8555-555555555558"


class LinearApi(test_linear.FakeLinear):
    """Linear's API as in test_linear.py, with its people and the app."""

    def answer(self, operation, variables):
        if operation == "GhostUsers":
            return {"users": {"nodes": [PEOPLE]}}
        if operation == "GhostIssue":
            return {"issue": {"id": variables["id"], "identifier": "OPS-3", "url": "https://linear.app/acme/issue/OPS-3"}}
        if operation == "GhostDelegate":
            self.handed.append(variables["input"])
            return {"issueUpdate": {"success": True}}
        return super().answer(operation, variables)


class Hears(test_broker.PlaneCase):
    """What the tick says on a linked Plane item reaches its Linear issue."""

    def setUp(self):
        if "github" not in test_broker.KEYS:
            test_broker.setUpModule()
        super().setUp()
        self.api = LinearApi(self.now)
        self.api.handed = []
        folder = os.path.join(self.dir.name, "linear", "example")
        os.makedirs(folder)
        with open(os.path.join(folder, linear.LINEAR_TOKEN_FILE), "w", encoding="ascii") as handle:
            handle.write(test_linear.LINEAR_TOKEN + "\n")
        sites = linear.parse_linear_config(json.dumps({"businesses": {"example": {"url": test_linear.LINEAR_URL, "workspace": "acme"}}}), {"example", "empty"})
        self.sites, self.folder = sites, os.path.dirname(folder)
        self.broker.linear = self.desk()
        self.issue = test_linear.ISSUE_A
        self.fake.items[0].update(external_source="linear", external_id=self.issue)
        self.broker.plane.linear_sync = mock.Mock(config={"example": {"project": "ACME", "teams": ("ENG",)}})

    def desk(self):
        desk = linear.LinearDesk(self.sites, self.folder, send=self.api, clock=lambda: self.now, monotonic=lambda: self.mono)
        desk.app_id = lambda *_a: APP        # an assignable app (test_assignment.py has how it is read)
        return desk

    def say(self, key="picked/app/12", **changes):
        status, answer = self.update([test_broker.plane_update(key=key, **changes)])
        self.assertEqual(status, 200)
        return answer["results"][0]

    def links_asked(self):
        return sum("fields=id,external_source,external_id" in str(call) for call in self.fake.calls)

    def known(self, key="picked/app/12"):
        asked = broker.known_hash(test_broker.ITEM_A, key)
        status, answer = self.broker.handle("POST", "/v1/plane/known", {"authorization": f"Bearer {test_broker.sign(test_broker.tick_claims())}"},
                                            "192.0.2.11", json.dumps({"hashes": [asked]}).encode())
        self.assertEqual(status, 200)
        return answer["known"] == [asked]

    def test_the_issue_hears_it_with_the_id_linear_would_have_had(self):
        self.assertEqual(self.say(assignee=test_broker.MEMBER)["result"], "posted")
        [comment] = self.api.comments.values()
        self.assertEqual((comment["id"], comment["issueId"]), (linear.comment_id(self.issue, "picked/app/12"), self.issue))
        self.assertIn("A ghost picked this up.", comment["body"])
        self.assertEqual(list(self.api.attachments[self.issue]), ["https://github.com/example-org/app/issues/12"])
        self.assertEqual((self.api.states, self.api.handed), ({self.issue: test_linear.DOING}, [{"delegateId": APP}]))
        self.assertTrue(self.known())
        line = self.last_plane("plane_updates")
        self.assertEqual((line["posted"], line["linear_posted"], line["linear_failed"]), (1, 1, 0))
        self.say("pr/app/12")
        self.assertEqual(self.links_asked(), 1, "an item keeps its link: read once")

    def test_every_moment_and_its_state(self):
        for word, state in {"pr": None, "needs": None, "merged": None, "refused": None, "closed": None, "live": test_linear.DONE,
                            "closeddone": test_linear.DONE, "dropped": test_linear.GONE, "regroom": test_linear.TRIAGE}.items():
            with self.subTest(word):
                self.api.states.clear()
                # The company's own name for a Plane state never reaches Linear.
                self.say(f"{word}/app/12", state="group:started")
                self.assertIn(linear.comment_id(self.issue, f"{word}/app/12"), self.api.comments)
                self.assertEqual(self.api.states.get(self.issue), state)
        before = len(self.api.comments)
        for word in ("lab", "shipping", "handoff"):
            self.say(f"{word}/app/12")
        self.assertEqual(len(self.api.comments), before, "the other notes stay in Plane")

    def test_it_goes_back_to_who_handed_it_over_in_linear(self):
        self.say("needs/app/12/1", assignee=NICK)
        self.assertEqual(self.api.handed, [{"assigneeId": NICK, "delegateId": None}])
        self.say("needs/app/12/2", assignee=JANE)
        self.assertEqual(len(self.api.handed), 1, "someone Linear doesn't know: nobody is moved")

    def test_a_linear_that_is_away_leaves_it_undelivered_and_nothing_is_written_twice(self):
        self.api.http["GhostComment"] = 503
        said = self.say()
        self.assertEqual(said["result"], "failed")
        self.assertTrue(said["why"].startswith("linear_"), said)
        self.assertFalse(self.known(), "the tick sends it again")
        self.assertEqual(self.last_plane("plane_updates")["linear_failed"], 1)
        item = test_broker.ITEM_A
        written = (dict(self.fake.comments), list(self.fake.links[item]), self.fake.states[item])
        self.assertEqual(len(written[0]), 1)
        self.assertEqual(self.api.comments, {})
        self.fake.states[item] = "moved by a person since"
        del self.api.http["GhostComment"]
        self.assertEqual(self.say()["result"], "present")
        self.assertEqual((dict(self.fake.comments), self.fake.links[item]), written[:2], "Plane has one comment and one link")
        self.assertEqual(self.fake.states[item], "moved by a person since", "the item isn't written again")
        self.assertEqual(len(self.api.comments), 1)
        self.assertTrue(self.known())
        # Sent once more by a broker that remembers nothing: Linear still has one.
        self.broker.plane._delivered.clear()
        self.broker.linear = self.desk()
        self.api.states.clear()
        self.assertEqual(self.say()["result"], "present")
        self.assertEqual((len(self.fake.comments), len(self.api.comments), self.api.states), (1, 1, {}))

    def test_a_comment_linear_took_without_answering_is_not_written_twice(self):
        answer = self.api.answer

        def lost(operation, variables):
            found = answer(operation, variables)
            if operation == "GhostCommentCreate":
                raise linear.LinearError("timeout")
            return found

        self.api.answer = lost
        self.assertEqual(self.say()["result"], "failed")
        self.assertFalse(self.known())
        self.api.answer = answer
        self.assertEqual(self.say()["result"], "present")
        self.assertEqual((len(self.fake.comments), len(self.api.comments)), (1, 1))

    def test_with_the_sync_off_nothing_calls_linear(self):
        for sync in (None, mock.Mock(config={"another": {"project": "ACME", "teams": ("ENG",)}})):
            self.broker.plane.linear_sync = sync
            for word in linearsync.HEARD:
                self.assertEqual(self.say(f"{word}/{'on' if sync else 'off'}/12")["result"], "posted")
        self.assertEqual(self.api.calls, [])
        self.assertNotIn("linear_posted", self.last_plane("plane_updates"))
        self.assertEqual(self.links_asked(), 0, "nor is Plane asked more than today")

    def test_an_item_no_issue_is_behind_stays_planes(self):
        self.fake.items[0].update(external_source="ghosts")
        self.assertEqual(self.say()["result"], "posted")
        self.assertEqual(self.api.calls, [])

    def test_an_item_whose_link_plane_does_not_say_is_undelivered(self):
        with mock.patch.object(self.broker.plane, "linear_issue", side_effect=broker.PlaneError("get_projects", 502)):
            self.assertEqual(self.say()["why"], "linear_get_projects")
        self.assertFalse(self.known())
        self.assertEqual(self.say()["result"], "present")
        self.assertEqual(len(self.api.comments), 1)

    def test_with_several_teams_the_issue_says_which(self):
        self.broker.plane.linear_sync.config["example"]["teams"] = ("ENG", "OPS")
        self.assertEqual(self.say()["result"], "posted")
        asked = [variables["team"] for operation, _headers, variables in self.api.calls if operation == "GhostStates"]
        self.assertEqual(asked, [test_linear.OTHER_TEAM])


if __name__ == "__main__":
    unittest.main()
