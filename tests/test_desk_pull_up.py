"""VECTOR's desk pulls up any page of the company when asked in the call
(docs/desk.md, "Pulling up a page"): `open_page` with words or a date finds
the page with the store's page search, opens the best match on the shared
screen, says its title and version, and offers two others. Never an owners'
page, and nothing while someone not on the company's list is in the call."""

from __future__ import annotations

import http.server
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))

import desk_mcp  # noqa: E402
import deskd  # noqa: E402

# As the store has them (sessions/pages.py PAGE_ID_RE, CALL_DATE_RE).
PAGE_ID_RE = re.compile(r"pg_[0-9a-hjkmnp-tv-z]{26}")
CALL_DATE_RE = re.compile(r"20[0-9]{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])")
MAX_VERSIONS = 500  # sessions/pages.py


def page(letter, title, version, updated, about="", topics=(), call=None, audience="members", pinned=False):
    return {"page_id": "pg_" + letter * 26, "name": re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60], "title": title,
            "home": {"kind": "company", "ref": None}, "call": call, "made_by": "vector", "audience": audience, "pinned": pinned,
            "version": version, "state": "final", "created_at": "2026-11-20T10:00:00Z", "updated_at": updated, "about": about, "topics": list(topics)}


PAGES = [
    page("a", "Release checklist", 2, "2026-11-30T09:00:00Z", about="The steps of the release plan, ticked off"),
    page("b", "Release plan", 3, "2026-12-01T18:00:00Z", about="What ships in the December release", topics=("release",), call="2026-11-27"),
    page("c", "Plan for the release party", 1, "2026-11-29T12:00:00Z", about="Where and when"),
    page("d", "Overnight: what the ghosts did", 7, "2026-12-02T06:00:00Z", about="The overnight page", topics=("overnight",)),
    page("e", "Board pay and the release plan", 5, "2026-12-02T07:00:00Z", about="For the owners", audience="owners"),
    page("f", "Hiring notes", 4, "2026-12-02T08:00:00Z", about="People we talk to"),
    page("g", "Roadmap", 9, "2026-11-25T08:00:00Z", about="What comes next"),
]


class Store(http.server.BaseHTTPRequestHandler):
    """The broker's session routes for pages as the desk reaches them, passed
    to the store as VECTOR, a member reader. It refuses what the real ones
    refuse: a route or verb they do not serve, no grant, `by` in the body
    (broker/broker.py Broker.pages), a key, type or date the store does not
    take (sessions/sessions.py `/v1/ghost/pages`, `/v1/ghost/page/get`,
    `/v1/ghost/page/live`), and it lists, opens and reads only the members'
    pages, matching every word of `q` in the title, the about line or a topic
    (sessions/pages.py `listing`, `may_read`)."""
    seen: list = []
    # Called when a search arrives, before the store answers: someone joining the call meanwhile.
    during: dict = {}

    def log_message(self, *_a):
        pass

    def _send(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self._send(405 if self.path.startswith("/v1/session/page") else 404, {"error": "not_allowed"})

    def do_POST(self):
        routes = ("/v1/session/pages", "/v1/session/page/get", "/v1/session/page/live")
        if self.path not in routes:
            return self._send(404, {"error": "not_found"})
        if not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}", self.headers.get("Authorization") or ""):
            return self._send(403, {"error": "forbidden"})
        try:
            data = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            data = None
        if not isinstance(data, dict) or "by" in data:
            return self._send(400, {"error": "bad_request", "reason": "a JSON object; who made it is the broker's to say"})
        Store.seen.append((self.path, data))
        if Store.during.get(self.path):
            Store.during.pop(self.path)()
        if self.path == "/v1/session/pages":
            if set(data) - {"q", "call", "since", "until"} or (data.get("q") is not None and not (isinstance(data["q"], str) and len(data["q"]) <= 80)) \
                    or any(data.get(k) is not None and not (isinstance(data[k], str) and CALL_DATE_RE.fullmatch(data[k])) for k in ("call", "since", "until")):
                return self._send(400, {"error": "bad_request"})
            found = [p for p in PAGES if p["audience"] == "members"]
            for word in (data.get("q") or "").lower().split()[:6]:
                found = [p for p in found if word in p["title"].lower() or word in p["about"].lower() or word in p["topics"]]
            day = (lambda p: p["call"] or p["updated_at"][:10])
            if data.get("since"):
                found = [p for p in found if day(p) >= data["since"]]
            if data.get("until"):
                found = [p for p in found if day(p) <= data["until"]]
            if data.get("call"):
                found = [p for p in found if p["call"] == data["call"]]
            found.sort(key=lambda p: (p["pinned"], p["updated_at"]), reverse=True)
            return self._send(200, {"schema": 1, "company": "example", "pages": found[:50], "sources": []})
        number, keep = data.get("version"), data.get("keep")
        allowed = {"page", "version"} if self.path.endswith("/get") else {"page", "keep"}
        if set(data) - allowed or not isinstance(data.get("page"), str) or not PAGE_ID_RE.fullmatch(data["page"]) \
                or (number is not None and (not isinstance(number, int) or isinstance(number, bool) or not 1 <= number <= MAX_VERSIONS)) \
                or (keep is not None and (not isinstance(keep, dict) or set(keep) - {"occasion", "label"} or keep.get("occasion") not in ("call", "screen"))):
            return self._send(400, {"error": "bad_request"})
        found = next((p for p in PAGES if p["page_id"] == data["page"] and p["audience"] == "members"), None)
        if found is None:
            return self._send(404, {"error": "not_found"})
        if self.path.endswith("/get"):
            return self._send(200, {"schema": 1, "page": found, "version": found["version"], "set_aside": {}, "comments": [],
                                    "declaration": {"title": found["title"], "about": found["about"], "topics": found["topics"], "layout": "grid", "widgets": []},
                                    "versions": [{"version": found["version"], "by": {"kind": "vector"}, "why": "Updated", "at": found["updated_at"]}]})
        return self._send(200, {"schema": 1, "page": found, "widgets": []})


class PullUp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Store)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.grant = {"grant": "g" * 43, "url": f"http://127.0.0.1:{cls.server.server_address[1]}", "expires_at": 9999999999}

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        os.makedirs(os.path.join(self.home, "calls"))
        with open(os.path.join(self.home, "calls", "call.json"), "w") as handle:
            json.dump({"date": "2026-12-04", "repo": "org/agents", "issue": 12, "business": "Example", "records": [], "earlier": []}, handle)
        self.call = deskd.Call(os.path.join(self.home, "calls"))
        self.board = deskd.Board(os.path.join(self.home, "shown"), self.call)
        artifacts = deskd.Artifacts(os.path.join(self.home, "out"), None, self.board)
        self.desk = deskd.Desk(self.home, self.call, self.board, artifacts, self.grant, mock.Mock(width=10, height=10, env={}))
        self.desk.dash_thread = object()  # no refresh loop in a test
        self.addCleanup(self.desk.close)  # nothing of the desk outlives its test (deskd.close_all)
        Store.seen.clear()
        Store.during.clear()

    def ask(self, **args):
        with mock.patch.object(deskd, "show_url", return_value={"ok": True}) as shown:
            answer = self.desk.handle("open_page", args)
        return answer, [c[0][0] for c in shown.call_args_list]

    def test_pull_up_the_release_plan(self):
        self.board.set_in_call({"Nick": True, "Louie": True}, True)
        answer, shown = self.ask(q="release plan")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual((answer["page_id"], answer["title"], answer["version"]), ("pg_" + "b" * 26, "Release plan", 3))
        self.assertEqual(shown, [f"http://127.0.0.1:{deskd.BOARD_PORT}/made/release-plan.html"])
        self.assertEqual([o["title"] for o in answer["others"]], ["Plan for the release party", "Release checklist"])
        self.assertEqual(answer["offer"], 'On screen: "Release plan", version 3. Also found: "Plan for the release party", "Release checklist".')
        self.assertNotIn("pg_" + "e" * 26, json.dumps(answer), "an owners' page is never offered")
        self.assertEqual(Store.seen[0], ("/v1/session/pages", {"q": "release plan"}))
        self.assertEqual(Store.seen[1], ("/v1/session/page/get", {"page": "pg_" + "b" * 26}))
        # The page is on the desk's own pages, readable by the shared screen.
        with open(os.path.join(self.board.shown, "made", "release-plan.live.json")) as handle:
            self.assertEqual(json.load(handle)["page"]["title"], "Release plan")

    def test_an_owners_page_is_not_shown_while_someone_outside_is_on_the_call(self):
        self.board.set_in_call({"Nick": True, "A guest": False}, True)
        answer, shown = self.ask(q="board pay")
        self.assertFalse(answer["ok"])
        self.assertIn("A guest", answer["error"])
        self.assertEqual((shown, Store.seen), ([], []), "nothing searched, opened or shown")
        self.assertFalse(os.listdir(os.path.join(self.board.shown, "made")))
        # Nor any page while they are there, nor when the list cannot be read.
        self.assertFalse(self.ask(q="release plan")[0]["ok"])
        self.board.set_in_call({}, False)
        answer, shown = self.ask(q="release plan")
        self.assertIn("cannot be read", answer["error"])
        self.assertEqual(shown, [])

    def test_an_owners_page_is_never_pulled_up_on_the_shared_screen(self):
        self.board.set_in_call({"Nick": True}, True)
        answer, shown = self.ask(q="board pay")
        self.assertFalse(answer["ok"])
        self.assertEqual(shown, [])
        self.assertIn("no page", answer["error"])

    def test_a_page_found_by_its_call_or_a_date(self):
        answer, _ = self.ask(call="2026-11-27")
        self.assertEqual((answer["title"], answer["others"]), ("Release plan", []))
        answer, _ = self.ask(q="overnight", since="2026-12-02", until="2026-12-02")
        self.assertEqual((answer["title"], answer["version"]), ("Overnight: what the ghosts did", 7))

    def test_words_no_page_has_together_still_find_the_closest(self):
        answer, _ = self.ask(q="december release timeline")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["title"], "Release plan")
        self.assertEqual(Store.seen[0], ("/v1/session/pages", {"q": "december release timeline"}))
        self.assertEqual({d["q"] for p, d in Store.seen[1:] if p == "/v1/session/pages"}, {"december", "release", "timeline"})

    def test_what_the_store_would_refuse_is_never_sent(self):
        answer, _ = self.ask(q="release " * 20)
        self.assertTrue(answer["ok"], answer)
        sent = Store.seen[0][1]
        self.assertLessEqual(len(sent["q"]), 80)
        self.assertFalse(self.ask(since="last week")[0]["ok"])
        self.assertFalse(self.ask(q="zebra quokka")[0]["ok"])

    def test_a_date_the_store_would_not_take_is_refused_not_dropped(self):
        for given in ({"since": "Tuesday"}, {"until": "2026-13-01"}, {"call": 20261127}, {"since": ""}, {"call": ""}):
            answer, shown = self.ask(q="release plan", **given)
            self.assertFalse(answer["ok"], given)
            self.assertIn(next(iter(given)), answer["error"])
            self.assertEqual((shown, Store.seen), ([], []), "no search runs, nothing is shown")

    def test_a_guest_joining_during_the_search_stops_it(self):
        self.board.set_in_call({"Nick": True}, True)
        Store.during["/v1/session/pages"] = lambda: self.board.set_in_call({"Nick": True, "A guest": False}, True)
        answer, shown = self.ask(q="release plan")
        self.assertFalse(answer["ok"])
        self.assertIn("A guest", answer["error"])
        self.assertEqual(shown, [])
        self.assertEqual([p for p, _ in Store.seen], ["/v1/session/pages"], "nothing opened")
        self.assertNotIn("Release", json.dumps(answer), "no page's title to read aloud")

    def test_a_guest_joining_during_a_search_with_no_hits_stops_the_next_searches(self):
        self.board.set_in_call({"Nick": True}, True)
        Store.during["/v1/session/pages"] = lambda: self.board.set_in_call({"Nick": True, "A guest": False}, True)
        answer, shown = self.ask(q="december release timeline")
        self.assertFalse(answer["ok"])
        self.assertIn("A guest", answer["error"])
        self.assertEqual(shown, [])
        self.assertEqual(Store.seen, [("/v1/session/pages", {"q": "december release timeline"})], "no further search is sent")

    def test_a_guest_joining_while_the_page_opens_gets_no_word_of_it(self):
        self.board.set_in_call({"Nick": True}, True)
        Store.during["/v1/session/page/get"] = lambda: self.board.set_in_call({"Nick": True, "A guest": False}, True)
        answer, _ = self.ask(q="release plan")
        self.assertFalse(answer["ok"])
        self.assertNotIn("Release", json.dumps(answer), "no page's title to read aloud")
        with open(os.path.join(self.board.shown, "made", "release-plan.live.json")) as handle:
            self.assertIn("hidden", json.load(handle), "and the shared screen holds it hidden")

    def test_a_tie_across_separate_searches_goes_to_pinned_then_the_latest(self):
        # "roadmap" is searched first (the longer word) and finds the older page; "hiring" finds the newer one.
        answer, _ = self.ask(q="hiring roadmap")
        self.assertEqual([d["q"] for _, d in Store.seen if "q" in d], ["hiring roadmap", "roadmap", "hiring"])
        self.assertEqual((answer["title"], [o["title"] for o in answer["others"]]), ("Hiring notes", ["Roadmap"]))
        roadmap = next(p for p in PAGES if p["title"] == "Roadmap")
        with mock.patch.dict(roadmap, {"pinned": True}):
            self.assertEqual(self.ask(q="hiring roadmap")[0]["title"], "Roadmap")

    def test_the_stand_in_refuses_what_the_store_refuses(self):
        call = (lambda path, body: deskd.broker_call(self.grant, "POST", path, body)[0])
        self.assertEqual(call("/v1/session/pages", {"q": "x", "words": "y"}), 400)
        self.assertEqual(call("/v1/session/pages", {"q": "x" * 81}), 400)
        self.assertEqual(call("/v1/session/pages", {"since": "2026-13-01"}), 400)
        self.assertEqual(call("/v1/session/pages", {"q": "x", "by": "vector"}), 400)
        self.assertEqual(call("/v1/session/page/get", {"page": "pg_" + "b" * 26, "version": 501}), 400)
        self.assertEqual(call("/v1/session/page/get", {"page": "pg_" + "e" * 26}), 404)
        self.assertEqual(call("/v1/session/page/live", {"page": "pg_" + "b" * 26, "keep": {"occasion": "later"}}), 400)
        self.assertEqual(call("/v1/session/page/find", {"q": "x"}), 404)
        self.assertEqual(deskd.broker_call(self.grant, "GET", "/v1/session/pages")[0], 405)

    def test_opening_by_id_is_as_before(self):
        answer, shown = self.ask(page="pg_" + "a" * 26)
        self.assertEqual((answer["ok"], answer["base"]), (True, 2))
        self.assertNotIn("others", answer)
        self.assertFalse(self.ask(page="pg_" + "e" * 26)[0]["ok"], "the store opens no owners' page to the desk")

    def test_the_tool_offers_the_find_step(self):
        tool = next(t for t in desk_mcp.TOOLS if t["name"] == "open_page")
        self.assertEqual(set(tool["inputSchema"]["properties"]), {"page", "version", "q", "call", "since", "until"})
        self.assertIn("pull up", tool["description"])
        self.assertNotIn("required", tool["inputSchema"])


BRIEF = [page("h", "Since last call", 4, "2026-12-11T17:00:00Z", about="What shipped since the last call", topics=("call", "demo"), pinned=True),
         page("j", "Call agenda and brief", 6, "2026-12-11T17:05:00Z", about="The agenda", topics=("call", "agenda", "brief"), pinned=True),
         page("k", "Before the call: what changed and what we can do", 2, "2026-12-11T17:10:00Z", about="The meeting agent's brief",
              topics=("call", "brief", "context"), pinned=True),
         page("m", "Since last call (owners)", 1, "2026-12-11T17:00:00Z", about="Owners", topics=("call",), audience="owners")]


class Brief(unittest.TestCase):
    """The call's brief pages (2026-12-11, NORTHWIND): the prepare job names them (call.json `brief`), deskd finds each in the
    store by its exact title and reads it before the brain starts, and the greeting opens them by id: the demo, then the
    agenda, then the rest."""

    setUpClass = classmethod(PullUp.setUpClass.__func__)
    tearDownClass = classmethod(PullUp.tearDownClass.__func__)
    ask = PullUp.ask

    def setUp(self):
        PullUp.setUp(self)
        patcher = mock.patch.object(sys.modules[__name__], "PAGES", PAGES + BRIEF)
        patcher.start()
        self.addCleanup(patcher.stop)
        with open(os.path.join(self.home, "calls", "call.json"), "w") as handle:
            json.dump({"date": "2026-12-11", "records": [], "earlier": [], "brief": [
                {"file": "call-demo", "title": "Since last call", "demo": True, "order": 1},
                {"file": "call-prep", "title": "Call agenda and brief", "demo": False, "order": 2},
                {"file": "call-context", "title": "Before the call: what changed and what we can do", "demo": False, "order": 3}]}, handle)
        self.call = deskd.Call(os.path.join(self.home, "calls"))

    def test_each_brief_page_is_found_and_read_before_the_call(self):
        brief = deskd.load_brief(self.grant, self.call)
        self.assertEqual([(b["title"], b["page_id"], b["demo"]) for b in brief],
                         [("Since last call", "pg_" + "h" * 26, True), ("Call agenda and brief", "pg_" + "j" * 26, False),
                          ("Before the call: what changed and what we can do", "pg_" + "k" * 26, False)])
        self.assertEqual(brief[2]["about"], "The meeting agent's brief")
        self.assertIn(("/v1/session/page/get", {"page": "pg_" + "k" * 26}), Store.seen, "each one read")
        self.assertFalse([s for s in Store.seen if s[0] == "/v1/session/page/live"], "nothing shown before the greeting")

    def test_the_greeting_opens_the_demo_then_the_agenda_then_the_context_by_id(self):
        brief = deskd.load_brief(self.grant, self.call)
        text = deskd.opening_turn(self.call, deskd.desklib.Settings(), "", None, brief)
        demo, agenda, context = (text.index(f'`open_page` with page "pg_{c * 26}"') for c in "hjk")
        self.assertLess(demo, agenda)
        self.assertLess(agenda, context)
        self.assertLess(text.index("`speak`"), demo, "greet first")
        self.assertIn("Before the call: what changed and what we can do", text)
        self.assertIn("do not read any of them aloud", text)

    def test_a_page_not_in_the_store_is_opened_by_its_words(self):
        with open(os.path.join(self.home, "calls", "call.json"), "w") as handle:
            json.dump({"date": "2026-12-11", "brief": [{"title": "Since last call", "demo": True}, {"title": "Nowhere page"}]}, handle)
        brief = deskd.load_brief(self.grant, deskd.Call(os.path.join(self.home, "calls")))
        self.assertEqual([b["page_id"] for b in brief], ["pg_" + "h" * 26, ""])
        lines = deskd.greeting(brief)
        self.assertIn('`open_page` with q "Nowhere page"', " ".join(lines))

    def test_no_brief_in_call_json_finds_the_two_default_pages(self):
        with open(os.path.join(self.home, "calls", "call.json"), "w") as handle:
            json.dump({"date": "2026-12-11"}, handle)
        brief = deskd.load_brief(self.grant, deskd.Call(os.path.join(self.home, "calls")))
        self.assertEqual([b["page_id"] for b in brief], ["pg_" + "h" * 26, "pg_" + "j" * 26])

    def test_without_a_session_nothing_is_asked_and_the_greeting_uses_words(self):
        brief = deskd.load_brief(None, self.call)
        self.assertEqual(Store.seen, [])
        self.assertIn('`open_page` with q "Since last call"', " ".join(deskd.greeting(brief)))

    def test_opening_by_id_shows_nothing_while_someone_outside_is_on_the_call(self):
        self.board.set_in_call({"Nick": True, "A guest": False}, True)
        answer, shown = self.ask(page="pg_" + "h" * 26)
        self.assertFalse(answer["ok"])
        self.assertIn("A guest", answer["error"])
        self.assertEqual(shown, [])


if __name__ == "__main__":
    unittest.main()
