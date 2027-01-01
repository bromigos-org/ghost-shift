"""Pages through the broker (pagereads.py, admin.py `page`; docs/pages.md):
an admin query marked as a page source, read for the store's wanted list
with the page's parameters among those listed, held to its shape like every
read (a person-level answer refused whole); a daily cap; a slow read; a
store from before pages. And the desk's page routes on its session grant:
the broker, never the machine, says VECTOR made it; any other grant is
refused. A stand-in admin system and a stand-in store.

    python3 -m unittest discover -s broker/tests -v
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import admin  # noqa: E402
import broker  # noqa: E402
import pagereads  # noqa: E402
import test_broker  # noqa: E402
from test_admin import CONFIG, SECRET, FakeAdmin  # noqa: E402
from test_broker import claims, sign  # noqa: E402
from test_session_grant import ANCHOR, GHOST_TOKEN, SessionCase  # noqa: E402

PAGE_CONFIG = copy.deepcopy(CONFIG)
PAGE_CONFIG["businesses"]["example"]["queries"][0]["page"] = {"every": 300, "about": "Comments a day", "params": {"days": [7, 14, 30]},
                                                             "audience": "members", "min_group": 3, "counts": ["comments", "replies"]}


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class PageConfig(unittest.TestCase):
    def parse(self, page):
        data = copy.deepcopy(CONFIG)
        data["businesses"]["example"]["queries"][0]["page"] = page
        return admin.parse_admin_config(json.dumps(data), {"example"})

    def test_a_query_marked_for_pages(self):
        site = self.parse({"every": 300, "about": "Comments a day", "params": {"days": [7, 14, 30]}, "audience": "members", "min_group": 3,
                           "counts": ["comments"]})["example"]
        self.assertEqual(site.queries[0].page, {"every": 300, "about": "Comments a day", "params": {"days": [7, 14, 30]}, "audience": "members",
                                                "min_group": 3, "counts": ["comments"]})
        self.assertIsNone(site.queries[1].page, "a query without `page` is never a page source")
        entry = pagereads.registry(site)
        self.assertEqual((entry[0]["name"], entry[0]["audience"], entry[0]["min_group"]), ("admin.comment_trends", "members", 3))
        self.assertEqual(entry[0]["keys"], sorted(["days", "date", "comments", "replies", "total"]))
        self.assertEqual(len(entry), 1)

    def test_refused(self):
        ok = {"audience": "members", "min_group": 0}
        for page in ({**ok, "every": 10}, {**ok, "params": {"window": [7]}}, {**ok, "params": {"days": [7, 30]}}, {**ok, "params": {"days": ["a b"]}},
                     {**ok, "about": "x" * 201}, {**ok, "color": "green"}, {"audience": "everyone", "min_group": 0},
                     {"audience": "members", "min_group": 3}, {"audience": "members", "min_group": -1}):
            with self.assertRaises(admin.AdminConfigError, msg=page):
                self.parse(page)
        data = copy.deepcopy(CONFIG)
        query = data["businesses"]["example"]["queries"][0]
        query["shape"]["types"] = {"phrase": {"type": "phrase", "k": 5}}
        query["page"] = {"audience": "members", "min_group": 0}
        with self.assertRaises(admin.AdminConfigError, msg="customers' phrases are never on a page"):
            admin.parse_admin_config(json.dumps(data), {"example"})


class FakeRelay:
    """The store's writers' port for the relay: the wanted list and the readings."""
    url = "http://session-store.session-store.svc.cluster.local:8091/v1/append"

    def __init__(self):
        self.calls, self.due, self.status = [], [], 200

    def token(self):
        return "r" * 48

    def send(self, url, headers, body, timeout):
        self.calls.append((url, headers, json.loads(body)))
        assert headers["Session-Tenant"] == "example"
        if self.status != 200:
            return self.status, b'{"error": {"code": "not_found", "message": "x"}}'
        if url.endswith("/v1/pages/wanted"):
            return 200, json.dumps({"schema": 1, "due": self.due, "wanted": len(self.due)}).encode()
        assert url.endswith("/v1/pages/readings")
        return 200, json.dumps({"schema": 1, "results": []}).encode()


class Reader(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.makedirs(os.path.join(self.tmp.name, "example"))
        for name, value in (("client_id", "client-id-123"), ("client_secret", SECRET)):
            with open(os.path.join(self.tmp.name, "example", name), "w") as handle:
                handle.write(value + "\n")
        self.fake, self.relay, self.lines, self.now, self.mono = FakeAdmin(), FakeRelay(), [], 1_764_500_000.0, 1000.0
        self.desk = admin.AdminDesk(admin.parse_admin_config(json.dumps(PAGE_CONFIG), {"example"}), self.tmp.name, send=self.fake,
                                    monotonic=lambda: self.mono)
        self.reader = pagereads.PageReader(self.relay, self.desk, lambda **f: self.lines.append(f), clock=lambda: self.now)

    def posted(self):
        return [body for url, _h, body in self.relay.calls if url.endswith("/readings")][-1]

    def test_reads_what_pages_want_once_with_their_parameters(self):
        self.relay.due = [{"source": "admin.comment_trends", "params": {"days": 7}, "every": 300}]
        self.assertEqual(self.reader.businesses(), ["example"])
        result = self.reader.once("example")
        self.assertEqual((result["read"], result["posted"]), (1, 200))
        [call] = [json.loads(c[3]) for c in self.fake.calls if c[1] == "https://admin.example/mcp" and json.loads(c[3])["method"] == "tools/call"]
        self.assertEqual(call["params"], {"name": "get_comment_trends", "arguments": {"days": 7}})
        body = self.posted()
        self.assertEqual(body["readings"][0]["state"], "ok")
        self.assertEqual(body["readings"][0]["data"]["total"], 41)
        self.assertEqual(body["registry"][0]["name"], "admin.comment_trends", "the registry goes with the first readings")
        # The next pass sends no registry again, and nothing when nothing is due.
        self.relay.due = []
        self.assertEqual(self.reader.once("example")["read"], 0)
        self.assertEqual(len([c for c in self.relay.calls if c[0].endswith("/readings")]), 1)
        self.assertNotIn("41", json.dumps(self.lines), "never a number in the log")

    def test_a_person_level_answer_is_refused_and_unlisted_parameters_are_never_sent(self):
        self.fake.answers["get_comment_trends"] = {"days": [{"date": "2026-11-28", "comments": 1, "email": "someone@example.com"}]}
        self.relay.due = [{"source": "admin.comment_trends", "params": {"days": 7}, "every": 300},
                          {"source": "admin.comment_trends", "params": {"days": 90}, "every": 300},
                          {"source": "admin.dm_rules", "params": {}, "every": 300}]
        self.reader.once("example")
        states = [(r["params"], r["state"]) for r in self.posted()["readings"]]
        self.assertEqual(states, [({"days": 7}, "refused"), ({"days": 90}, "not_listed"), ({}, "not_listed")])
        self.assertNotIn("someone@example.com", json.dumps(self.relay.calls))
        sent = [json.loads(c[3])["params"]["arguments"] for c in self.fake.calls
                if c[1] == "https://admin.example/mcp" and json.loads(c[3]).get("method") == "tools/call"]
        self.assertEqual(sent, [{"days": 7}], "only the listed parameters reach the admin system")

    def test_the_daily_cap_and_a_slow_read(self):
        self.relay.due = [{"source": "admin.comment_trends", "params": {"days": 7}, "every": 300}]
        self.reader._reads["example"] = (pagereads.time.strftime("%Y-%m-%d", pagereads.time.gmtime(self.now)), admin.PAGE_READS_PER_DAY)
        self.reader.once("example")
        self.assertEqual(self.posted()["readings"][0]["state"], "over_budget")
        self.reader._reads.clear()
        original = self.desk.read_for_page
        self.desk.read_for_page = lambda *a: {"status": "failed", "why": "deadline", "ms": 20000}
        self.addCleanup(setattr, self.desk, "read_for_page", original)
        self.reader.once("example")
        self.assertEqual(self.posted()["readings"][0]["state"], "slow")

    def test_the_last_reads_of_a_day_are_kept_for_a_live_call(self):
        """With fewer than LIVE_RESERVE reads left today, only a source the store marks `live` is read."""
        day = pagereads.time.strftime("%Y-%m-%d", pagereads.time.gmtime(self.now))
        self.relay.due = [{"source": "admin.comment_trends", "params": {"days": 7}, "every": 300, "priority": "live"},
                          {"source": "admin.comment_trends", "params": {"days": 30}, "every": 300, "priority": "pinned"}]
        self.reader._reads["example"] = (day, admin.PAGE_READS_PER_DAY - pagereads.LIVE_RESERVE)
        self.reader.once("example")
        states = [(r["params"], r["state"], r.get("why")) for r in self.posted()["readings"]]
        self.assertEqual(states[0][:2], ({"days": 7}, "ok"), "a live call's page is read")
        self.assertEqual(states[1], ({"days": 30}, "over_budget", "today's last page reads are kept for a live call's page"))
        # A store from before priorities says none: read as before.
        self.relay.due = [{"source": "admin.comment_trends", "params": {"days": 30}, "every": 300}]
        self.reader.once("example")
        self.assertEqual(self.posted()["readings"][0]["state"], "ok")

    def test_a_store_from_before_pages(self):
        self.relay.status = 404
        self.assertEqual(self.reader.once("example"), {"skipped": "store_without_pages"})
        calls = len(self.relay.calls)
        self.assertEqual(self.reader.once("example"), {"skipped": "store_without_pages"})
        self.assertEqual(len(self.relay.calls), calls, "asks again only after ten minutes")


class PageStore:
    """The store's writers' port for the desk's page routes, as the ghost writer."""

    def __init__(self):
        self.calls, self.status = [], 200

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((url, dict(headers), json.loads(body)))
        assert headers["Authorization"] == f"Bearer {GHOST_TOKEN}" and headers["Session-Anchor"] == ANCHOR
        if self.status != 200:
            return self.status, b'{"error": {"code": "not_found", "message": "not found"}}'
        if url.endswith("/v1/ghost/page/link"):
            return 200, json.dumps({"schema": 1, "status": "linked", "position": 1, **json.loads(body)}).encode()
        if url.endswith("/v1/ghost/page"):
            return 200, b'{"schema": 1, "status": "saved", "page_id": "pg_0000000000000000000000000a", "version": 1}'
        return 200, b'{"schema": 1, "pages": [], "sources": []}'


class DeskRoutes(SessionCase):
    def setUp(self):
        super().setUp()
        self.pages_store = PageStore()
        self.broker.ghost_sessions.send = self.pages_store

    def grant_for(self, purpose):
        return self.broker.ghost_sessions.grants.issue("example", "7100001", "1", ANCHOR, self.now + 3600, self.now, purpose=purpose)

    def test_the_desk_makes_a_page_and_the_broker_says_whose(self):
        grant = self.grant_for("desk")
        page = {"key": "dash-1", "name": "signups", "title": "Signups", "call": "2026-11-30", "widgets": []}
        status, answer = self.call("POST", "/v1/session/page", grant, page)
        self.assertEqual((status, answer["status"]), (200, "saved"), answer)
        url, headers, sent = self.pages_store.calls[-1]
        self.assertTrue(url.endswith("/v1/ghost/page"))
        self.assertEqual(sent["by"], "vector")
        self.assertEqual(self.call("POST", "/v1/session/page", grant, {**page, "by": "person"})[0], 400, "never the machine's to say")
        self.assertEqual(self.call("POST", "/v1/session/pages", grant, {"call": "2026-11-30"})[0], 200)
        self.assertEqual(self.call("POST", "/v1/session/page/live", grant, {"page": "pg_0000000000000000000000000a"})[0], 200)

    def test_a_ghost_saves_as_a_ghost_and_an_older_store_says_so(self):
        status, _answer = self.call("POST", "/v1/session/page", self.grant_for(""), {"key": "a", "name": "x", "title": "X", "widgets": []})
        self.assertEqual(status, 200)
        _url, headers, sent = self.pages_store.calls[-1]
        self.assertEqual((sent["by"], headers["Session-As"]), ("ghost", "ghost"), "a ghost at work, as the broker says")
        self.pages_store.status = 404
        status, answer = self.call("POST", "/v1/session/page", self.grant_for("desk"), {"key": "a", "name": "x", "title": "X", "widgets": []})
        self.assertEqual((status, answer["reason"]), (404, "pages_not_on_this_lab"))


class PastRuns(SessionCase):
    """Which run's `page_search` finds what past runs said (`runs`, SessionPort.finds_runs): their transcripts hold private code."""

    def setUp(self):
        super().setUp()
        self.sent, self.old = [], False
        self.broker.ghost_sessions.send = self.pages_store

    def pages_store(self, _method, _url, _headers, body, _timeout):
        data = json.loads(body)
        self.sent.append(data)
        if self.old and set(data) - {"q", "contents"}:
            return 400, b'{"error": {"code": "bad_request", "message": "bad request"}}'
        found = {"sessions": [{"session_id": "ses_x"}], "searched": "all"} if data.get("runs") is True else {"sessions": [], "searched": "none"}
        return 200, json.dumps({"schema": 1, "pages": [{"page_id": "pg_x"}], **({} if self.old else {"transcripts": found})}).encode()

    def writer(self, reads):
        """A writer's grant as its run gets it: the prepare job's ticket with its `reads` word, redeemed."""
        self.run_number = getattr(self, "run_number", 81000) + 1
        body = {"purpose": "author", "session_anchor": ANCHOR, "repository": "example-org/app", "issue": 12, **({"reads": reads} if reads else {})}
        status, answer = self.ask(sign(claims(run_id=str(self.run_number))), "author", json.dumps(body).encode())
        self.assertEqual(status, 200, self.last())
        return self.redeem(answer["ticket"])[1]["session"]["grant"]

    def desk(self):
        return self.broker.ghost_sessions.grants.issue("example", "7100001", "1", ANCHOR, self.now + 3600, self.now, purpose="desk")

    def search(self, grant, **more):
        return self.call("POST", "/v1/session/pages", grant, {"q": "parser", "contents": True, **more})

    def test_only_a_run_that_may_read_all_the_companys_repositories(self):
        for reads, why, found in (("company", "a private repository, our own words", "all"), ("public", "a public repository, or an outsider's words", "none"),
                                  ("", "no word: a run on the lab's forge", "none")):
            with self.subTest(why):
                status, answer = self.search(self.writer(reads))
                self.assertEqual((status, [p["page_id"] for p in answer["pages"]]), (200, ["pg_x"]), "the pages as always")
                self.assertEqual(answer["transcripts"]["searched"], found)
                self.assertEqual(self.sent.pop(), {"q": "parser", "contents": True, **({"runs": True} if found == "all" else {})})

    def test_vectors_desk_with_the_companys_own_tools(self):
        self.assertEqual(self.search(self.desk())[1]["transcripts"]["searched"], "none", "a desk without them")
        query = types.SimpleNamespace(name="signups", audience="members", page=None)
        self.port.admin = types.SimpleNamespace(sites={"example": types.SimpleNamespace(queries=(query,))})
        self.assertEqual(self.search(self.desk())[1]["transcripts"]["searched"], "all")
        self.assertEqual(self.search(self.writer("public"))[1]["transcripts"]["searched"], "none", "the desk's tools are no ghost's")

    def test_the_machine_never_says_it(self):
        for value in (True, False, None):
            self.assertEqual(self.search(self.writer("public"), runs=value)[0], 400)
        self.assertEqual(self.sent, [])

    def test_other_asks_of_the_pages_say_nothing_of_it(self):
        grant = self.writer("company")
        for body in ({"q": "parser"}, {"templates": True}, {"q": "parser", "contents": False}):
            self.call("POST", "/v1/session/pages", grant, body)
            self.assertEqual(self.sent[-1], body)

    def test_an_older_store_still_answers_the_pages(self):
        self.old = True
        status, answer = self.search(self.writer("company"))
        self.assertEqual((status, answer), (200, {"schema": 1, "pages": [{"page_id": "pg_x"}]}))
        self.assertEqual(self.sent, [{"q": "parser", "contents": True, "runs": True}, {"q": "parser", "contents": True}])
        self.sent.clear()
        self.assertEqual(self.search(self.writer("public"))[0], 200)
        self.assertEqual(len(self.sent), 1, "asked once: it was never to find any")


class DeskLinks(DeskRoutes):
    def test_the_broker_names_the_item_from_the_grants_own_run(self):
        grant = self.grant_for("desk")
        page = "pg_" + "a" * 26
        status, answer = self.call("POST", "/v1/session/page/link", grant, {"page": page, "ticket": 2})
        self.assertEqual(status, 200, answer)
        url, headers, sent = self.pages_store.calls[-1]
        self.assertTrue(url.endswith("/v1/ghost/page/link"))
        self.assertEqual(sent, {"page": page, "identity": "desk/7100001.1/2"})
        self.assertEqual(headers["Session-Run"], "7100001.1")
        self.assertEqual(self.call("POST", "/v1/session/page/link", grant, {"page": page, "item": "live/7100001.1/12"})[0], 200)
        self.assertEqual(self.pages_store.calls[-1][2]["identity"], "live/7100001.1/12")
        for bad in ({"page": page, "item": "live/9999999.1/12"}, {"page": page, "ticket": 4}, {"page": page, "ticket": 1, "item": "live/7100001.1/1"},
                    {"page": page}, {"page": page, "identity": "desk/7100001.1/1"}):
            self.assertEqual(self.call("POST", "/v1/session/page/link", grant, bad)[0], 400, bad)
        self.assertEqual(self.call("POST", "/v1/session/page/link", self.grant_for(""), {"page": page, "ticket": 1})[0], 403)


class DeskMeetingLinks(DeskRoutes):
    def test_a_page_is_a_meetings_agenda_as_vector_says_and_nobody_else(self):
        grant, route = self.grant_for("desk"), "/v1/session/page/meeting-link"
        body = {"meeting": "calendar/abc123def456@2026-12-02T15:00Z", "item": "page:pg_" + "a" * 26, "role": "agenda"}
        self.assertEqual(self.call("POST", route, grant, body)[0], 200)
        url, headers, sent = self.pages_store.calls[-1]
        self.assertTrue(url.endswith("/v1/ghost/page/meeting-link"))
        self.assertEqual((sent, headers["Session-As"]), (body, "vector"))
        count = len(self.pages_store.calls)
        for bad in ({}, {**body, "role": 1}, {**body, "by": "vector"}, {**body, "page": "x"}, {k: v for k, v in body.items() if k != "role"}):
            self.assertEqual(self.call("POST", route, grant, bad)[0], 400, bad)
        self.assertEqual(self.call("POST", route, self.grant_for(""), body)[0], 403, "a ghost at work: the desk's alone")
        self.assertEqual(len(self.pages_store.calls), count, "refused before the store")


class DeskIcon(DeskRoutes):
    def test_the_desk_sets_the_companys_icon_as_vector(self):
        import base64
        mark = {"content_type": "image/png", "data": base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 64).decode()}
        self.assertEqual(self.call("POST", "/v1/session/icon", self.grant_for("desk"), mark)[0], 200)
        url, headers, sent = self.pages_store.calls[-1]
        self.assertEqual((url.endswith("/v1/ghost/icon"), headers["Session-As"], sent), (True, "vector", mark))
        self.assertEqual(self.call("POST", "/v1/session/icon", self.grant_for("desk"), {"remove": True})[0], 200)
        calls = len(self.pages_store.calls)
        self.assertEqual(self.call("POST", "/v1/session/icon", self.grant_for(""), mark)[0], 403, "a ghost at work does not")
        for body in ({**mark, "content_type": "image/svg+xml"}, {**mark, "by": "person"}, {"remove": False}, {"data": mark["data"]}):
            self.assertEqual(self.call("POST", "/v1/session/icon", self.grant_for("desk"), body)[0], 400, body)
        self.assertEqual(len(self.pages_store.calls), calls, "nothing refused reaches the store")


class DeskOpen(DeskRoutes):
    def test_the_desk_opens_a_page_through_its_grant(self):
        status, _answer = self.call("POST", "/v1/session/page/get", self.grant_for("desk"), {"page": "pg_" + "a" * 26})
        self.assertEqual(status, 200)
        self.assertTrue(self.pages_store.calls[-1][0].endswith("/v1/ghost/page/get"))
        status, _answer = self.call("POST", "/v1/session/page/get", self.grant_for(""), {"page": "pg_" + "a" * 26})
        self.assertEqual((status, self.pages_store.calls[-1][1]["Session-As"]), (200, "ghost"), "a ghost opens a page too")
        for route in ("/v1/session/page/shown", "/v1/session/page/comments"):
            self.assertEqual(self.call("POST", route, self.grant_for(""), {"page": "pg_" + "a" * 26})[0], 200, route)
        # Groups, links, items and hand-overs stay the desk's.
        for route, body in (("/v1/session/page/group", {"key": "g", "name": "x", "title": "X"}), ("/v1/session/page/link", {"page": "pg_" + "a" * 26, "ticket": 1}),
                            ("/v1/session/page/item", {"page": "pg_" + "a" * 26, "title": "x"}), ("/v1/session/page/owner", {"page": "pg_" + "a" * 26})):
            self.assertEqual(self.call("POST", route, self.grant_for(""), body)[0], 403, route)


class DeskComments(DeskRoutes):
    def test_the_desk_comments_through_its_grant(self):
        body = {"page": "pg_" + "a" * 26, "key": "c-1", "body": "Changed the window to 30 days", "parent": 1}
        status, _answer = self.call("POST", "/v1/session/page/comment", self.grant_for("desk"), body)
        self.assertEqual(status, 200)
        self.assertTrue(self.pages_store.calls[-1][0].endswith("/v1/ghost/page/comment"))
        self.assertEqual(self.call("POST", "/v1/session/page/comment", self.grant_for(""), body)[0], 200, "a ghost comments too")
        self.assertEqual(self.pages_store.calls[-1][1]["Session-As"], "ghost")
        self.assertEqual(self.call("POST", "/v1/session/page/comment", self.grant_for("desk"), {**body, "by": "person"})[0], 400, "never the machine's to say")


class DeskGroups(DeskRoutes):
    def test_the_desk_groups_pages_through_its_grant(self):
        status, _answer = self.call("POST", "/v1/session/page/group", self.grant_for("desk"), {"key": "g-1", "name": "launch", "title": "Launch"})
        self.assertEqual(status, 200)
        self.assertTrue(self.pages_store.calls[-1][0].endswith("/v1/ghost/page/group"))
        self.assertEqual(self.call("POST", "/v1/session/page/group", self.grant_for(""), {"key": "g-1", "name": "x", "title": "X"})[0], 403)


class AnyConnectedSource(unittest.TestCase):
    """docs/pages.md, "Any connected source": a query on another system the
    business connected (its own MCP server, or its API over http) is a page
    source named after that connection; the calendar's counts when Google
    marks them; every answer held to its shape."""

    def config(self):
        data = copy.deepcopy(PAGE_CONFIG)
        site = data["businesses"]["example"]
        site["connections"] = {"studio": {"auth": "token", "mcp_url": "https://studio.example/mcp"},
                               "shop": {"auth": "token", "api_url": "https://shop.example/api"}}
        site["queries"] += [
            {"name": "renders", "tool": "render_counts", "connection": "studio", "arguments": {"days": 7},
             "shape": {"keys": ["days", "date", "renders"], "max_items": 50}, "page": {"params": {"days": [7, 30]}, "audience": "members", "min_group": 0}},
            {"name": "orders", "tool": "order_counts", "via": "http", "path": "/v1/counts/orders", "connection": "shop", "arguments": {"days": 7},
             "shape": {"keys": ["days", "date", "orders"], "max_items": 50}, "page": {"params": {"days": [7, 30]}, "audience": "members", "min_group": 0}}]
        return data

    def test_names_by_connection_and_http_reads(self):
        sites = admin.parse_admin_config(json.dumps(self.config()), {"example"})
        names = [e["name"] for e in pagereads.registry(sites["example"])]
        self.assertEqual(names, ["admin.comment_trends", "studio.renders", "shop.orders"])
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        os.makedirs(os.path.join(tmp, "example@shop"))
        with open(os.path.join(tmp, "example@shop", "token"), "w") as handle:
            handle.write("shop-token-" + "t" * 30)
        seen = []

        def shop(method, url, headers, body, timeout):
            seen.append((method, url, headers.get("Authorization")))
            answer = {"days": [{"date": "2026-12-01", "orders": 12}]} if "days=30" in url else {"days": [{"date": "2026-12-01", "orders": 3, "email": "a@b.c"}]}
            return 200, {"Content-Type": "application/json"}, json.dumps(answer).encode()

        desk = admin.AdminDesk(sites, tmp, send=shop)
        good = desk.read_for_page("example", "shop.orders", {"days": 30}, 20)
        self.assertEqual((good["status"], good["data"]["days"][0]["orders"]), ("ok", 12))
        self.assertEqual(seen[-1], ("GET", "https://shop.example/api/v1/counts/orders?days=30", "Bearer shop-token-" + "t" * 30))
        refused = desk.read_for_page("example", "shop.orders", {"days": 7}, 20)
        self.assertEqual(refused["status"], "refused", "a person's field refuses the whole answer, over http too")
        self.assertEqual(desk.read_for_page("example", "shop.orders", {"days": 90}, 20)["status"], "not_listed")
        self.assertEqual(desk.read_for_page("example", "admin.orders", {}, 20)["status"], "not_listed", "named by its connection")

    def test_an_http_read_names_a_connection_with_an_api(self):
        data = self.config()
        data["businesses"]["example"]["queries"][-1]["connection"] = "studio"
        with self.assertRaises(admin.AdminConfigError):
            admin.parse_admin_config(json.dumps(data), {"example"})
        data = self.config()
        data["businesses"]["example"]["queries"][-1]["path"] = "/v1/../secrets"
        with self.assertRaises(admin.AdminConfigError):
            admin.parse_admin_config(json.dumps(data), {"example"})

    def test_the_calendar_counts_when_google_marks_them(self):
        import google_desk

        site = types.SimpleNamespace(pages={"calendar": 900})
        google = types.SimpleNamespace(sites={"example": site}, calendar_counts=lambda business, days: {
            "days": [{"date": "2026-12-01", "events": 3, "calls": 1}], "events": 3, "calls": 1, "time_zone": "America/Los_Angeles"})
        relay, lines = FakeRelay(), []
        relay.due = [{"source": "google.calendar", "params": {"days": 7}, "every": 900}, {"source": "google.calendar", "params": {"days": 3}, "every": 900}]
        sites = admin.parse_admin_config(json.dumps(PAGE_CONFIG), {"example"})
        reader = pagereads.PageReader(relay, admin.AdminDesk(sites, ""), lambda **f: lines.append(f), google=google)
        reader.once("example")
        body = [b for url, _h, b in relay.calls if url.endswith("/readings")][-1]
        self.assertIn("google.calendar", [e["name"] for e in body["registry"]])
        self.assertEqual([(r["params"], r["state"]) for r in body["readings"]], [({"days": 7}, "ok"), ({"days": 3}, "not_listed")])
        self.assertEqual(body["readings"][0]["data"]["calls"], 1)
        # The Google configuration's marking: only the calendar, only with a shareable calendar.
        base = {"own_domains": ["example.org"], "time_zone": "America/Los_Angeles", "calendars": {"founders": "c1@group.calendar.google.com"},
                "shareable": ["founders"]}
        parsed = google_desk.parse_google_config(json.dumps({"businesses": {"example": {**base, "pages": {"calendar": {"every": 600}}}}}), {"example"})
        self.assertEqual(parsed["example"].pages, {"calendar": 600})
        for bad in ({"calendar": {"every": 5}}, {"drive": {}}, {"calendar": {"every": 600, "titles": True}}):
            with self.assertRaises(google_desk.GoogleConfigError, msg=bad):
                google_desk.parse_google_config(json.dumps({"businesses": {"example": {**base, "pages": bad}}}), {"example"})
        with self.assertRaises(google_desk.GoogleConfigError):
            google_desk.parse_google_config(json.dumps({"businesses": {"example": {**base, "shareable": [], "pages": {"calendar": {}}}}}), {"example"})


class SmallGroups(unittest.TestCase):
    def test_counts_below_the_smallest_group_go_out_as_less_than(self):
        data = {"days": [{"date": "2026-12-01", "comments": 2, "replies": 0, "total": 2}, {"date": "2026-12-02", "comments": 14, "replies": 1}]}
        self.assertEqual(admin.suppress_small(data, ["comments", "replies"], 3),
                         {"days": [{"date": "2026-12-01", "comments": "<3", "replies": 0, "total": 2}, {"date": "2026-12-02", "comments": 14, "replies": "<3"}]})
        self.assertEqual(admin.suppress_small(data, ["comments"], 0), data)


class DeclaresNeither(unittest.TestCase):
    """Today's lab has page entries written before `audience` and `min_group`:
    the broker still starts, reads them as owners only, and never reads one
    whose smallest group it cannot check (fail closed, not a crash loop)."""

    def test_an_entry_from_before_fails_closed(self):
        data = copy.deepcopy(CONFIG)
        data["businesses"]["example"]["queries"][0]["page"] = {"every": 300, "about": "Comments a day", "params": {"days": [7, 14]}}
        sites = admin.parse_admin_config(json.dumps(data), {"example"})
        (entry,) = pagereads.registry(sites["example"])
        self.assertEqual((entry["audience"], entry["min_group"]), ("owners", None))
        desk = admin.AdminDesk(sites, "", send=lambda *a: self.fail("never asked"))
        self.assertEqual(desk.read_for_page("example", "admin.comment_trends", {"days": 7}, 20)["status"], "not_allowed")


class TrackerLinks(unittest.TestCase):
    """A page about a tracker item gets one keyed "Live page" link
    on it, through the Plane updates the broker already sends for the tick."""

    def test_the_link_is_added_once_where_the_live_view_is_set(self):
        relay = FakeRelay()
        relay.due = []
        relay_send = relay.send

        def send(url, headers, body, timeout):
            if url.endswith("/v1/pages/wanted"):
                relay.calls.append((url, headers, json.loads(body)))
                return 200, json.dumps({"schema": 1, "due": [], "wanted": 0, "links": [
                    {"page_id": "pg_" + "a" * 26, "title": "Pages on tracker items", "project": "ACME", "ref": "ACME-370"}]}).encode()
            if url.endswith("/v1/pages/linked"):
                relay.calls.append((url, headers, json.loads(body)))
                return 200, b'{"schema": 1, "status": "kept"}'
            return relay_send(url, headers, body, timeout)

        relay.send = send
        sent = []
        plane = types.SimpleNamespace(sites={"example": object()}, updates=lambda business, updates: sent.extend(updates) or [{"result": "posted"}])
        sites = admin.parse_admin_config(json.dumps(PAGE_CONFIG), {"example"})
        reader = pagereads.PageReader(relay, admin.AdminDesk(sites, ""), lambda **f: None, plane=plane, views={"example": "https://desk.example.org"})
        self.assertEqual(reader.once("example").get("linked"), 1)
        self.assertEqual(sent, [{"project": "ACME", "item": "ref:ACME-370", "key": "page/pg_" + "a" * 26, "state": "",
                                 "text": "Live page: Pages on tracker items. Opens on the company's own network.",
                                 "links": [{"title": "Live page: Pages on tracker items", "url": "https://desk.example.org/pages/pg_" + "a" * 26}]}])
        self.assertIn({"page_id": "pg_" + "a" * 26, "ref": "ACME-370"}, [body for url, _h, body in relay.calls if url.endswith("/v1/pages/linked")])
        quiet = pagereads.PageReader(relay, admin.AdminDesk(sites, ""), lambda **f: None, plane=plane, views={})
        sent.clear()
        quiet.once("example")
        self.assertEqual(sent, [], "no live view address set: no link")
        self.assertEqual(broker.parse_page_views('{"example": "https://desk.example.org/"}', {"example"}), {"example": "https://desk.example.org"})
        self.assertIsNone(broker.parse_page_views('{"other": "https://x.example"}', {"example"}))
        self.assertIsNone(broker.parse_page_views('{"example": "http://x.example"}', {"example"}))
        self.assertEqual(broker.parse_page_views("", {"example"}), {})
