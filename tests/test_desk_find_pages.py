"""VECTOR's page search in a call (`search_pages`; docs/pages.md, "Searching
what pages say"): at most three matches, each with its page's name
and version, given back only to whoever asked (the tool's answer: nothing is
said, written in the call's chat or put on the board), never a page outside
the caller's company or access, and nothing on the shared screen opened,
shown or changed."""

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

import deskd  # noqa: E402

GRANT_EXAMPLE, GRANT_OTHER = "e" * 43, "o" * 43


def page(letter, title, version, updated, audience="members", ghosts=None, company="example"):
    return {"company": company, "rights": {"ghosts": ghosts} if ghosts else {},
            "row": {"page_id": "pg_" + letter * 26, "name": re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60], "title": title,
                    "home": {"kind": "company", "ref": None}, "call": None, "made_by": "vector", "audience": audience, "pinned": False,
                    "version": version, "state": "final", "created_at": "2026-11-20T10:00:00Z", "updated_at": updated, "about": "", "topics": []}}


PAGES = [
    page("a", "Release plan", 3, "2026-12-01T18:00:00Z"),
    page("b", "Release checklist", 2, "2026-11-30T09:00:00Z"),
    page("c", "Plan for the release party", 1, "2026-11-29T12:00:00Z"),
    page("d", "Release notes, November", 6, "2026-11-28T12:00:00Z"),
    page("f", "Release retro", 4, "2026-11-27T12:00:00Z"),
    # The owners' alone: one closed to ghosts, and one the owners opened to ghosts (the store lists it to the desk).
    page("g", "Board pay and the release", 5, "2026-12-02T07:00:00Z", audience="owners"),
    page("h", "Release budget for the owners", 8, "2026-12-03T07:00:00Z", audience="owners", ghosts="open"),
    # Another company's page, in the same store.
    page("j", "Release plan of another company", 9, "2026-12-04T07:00:00Z", company="other"),
]


class Store(http.server.BaseHTTPRequestHandler):
    """The broker's `/v1/session/pages` with `contents` as the desk reaches it: the broker passes the desk on as
    `Session-As: vector` (broker/broker.py Broker.pages), which the store reads as the `member` reader
    (sessions/sessions.py, `reader = "ghost" if as_ == "ghost" else "member"`). It refuses what the real ones
    refuse: another route or verb, no grant or one it does not know, `by` in the body (broker/broker.py
    Broker.pages), a key the search does not take or a `q` of no words or over 80 characters (sessions/sessions.py
    `/v1/ghost/pages` with `contents`). It finds only the grant's company's pages (sessions/pages.py `search`:
    `p.tenant_id`) and, for a member, only members' pages (`p.audience = 'members'`), every word of `q` in the
    page's words, the most words found first and then the newest, at most 20, and names the grant's company in the
    answer (`"company": tenant.slug`, sessions/pages.py `search`). Here a page's only words are its title. `leaky` is a fault put in by a test alone: a store that also lists
    the owners' pages opened to ghosts (as it does for the `ghost` reader), to show the desk drops them itself."""
    seen: list = []
    leaky = False
    companies = {GRANT_EXAMPLE: "example", GRANT_OTHER: "other"}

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
        if self.path != "/v1/session/pages":
            Store.seen.append((self.path, None))
            return self._send(404, {"error": "not_found"})
        auth = re.fullmatch(r"Bearer ([A-Za-z0-9_-]{43})", self.headers.get("Authorization") or "")
        company = Store.companies.get(auth.group(1)) if auth else None
        if company is None:
            return self._send(403, {"error": "forbidden"})
        try:
            data = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            data = None
        if not isinstance(data, dict) or "by" in data:
            return self._send(400, {"error": "bad_request", "reason": "a JSON object; who made it is the broker's to say"})
        Store.seen.append((self.path, data))
        if data.get("contents") is not True or set(data) - {"q", "contents"} or not isinstance(data.get("q"), str) \
                or not 1 <= len(data["q"].strip()) <= 80:
            return self._send(400, {"error": "bad_request"})
        words = data["q"].lower().split()[:6]
        found = [p for p in PAGES if p["company"] == company and (p["row"]["audience"] == "members" or (Store.leaky and p["rights"].get("ghosts") == "open"))
                 and all(w in p["row"]["title"].lower() for w in words)]
        found.sort(key=lambda p: p["row"]["updated_at"], reverse=True)              # newest first among equals,
        found.sort(key=lambda p: -sum(w in p["row"]["title"].lower() for w in words))  # then the most words found
        rows = [{**p["row"], "hits": [{"widget": None, "title": "title", "text": p["row"]["title"]}]} for p in found[:20]]
        return self._send(200, {"schema": 1, "company": company, "q": data["q"], "pages": rows})


class FindPages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Store)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def desk(self, grant=GRANT_EXAMPLE, business="Example"):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        os.makedirs(os.path.join(home, "calls"))
        with open(os.path.join(home, "calls", "call.json"), "w") as handle:
            json.dump({"date": "2026-12-04", "repo": "org/agents", "issue": 12, "business": business, "records": [], "earlier": []}, handle)
        call = deskd.Call(os.path.join(home, "calls"))
        board = deskd.Board(os.path.join(home, "shown"), call)
        artifacts = deskd.Artifacts(os.path.join(home, "out"), None, board)
        desk = deskd.Desk(home, call, board, artifacts, {"grant": grant, "url": self.url, "expires_at": 9999999999},
                          mock.Mock(width=10, height=10, env={}))
        desk.dash_thread = object()  # no refresh loop in a test
        self.addCleanup(desk.close)
        return desk, board

    def setUp(self):
        Store.seen.clear()

    def search(self, desk, q):
        with mock.patch.object(deskd, "show_url", return_value={"ok": True}) as shown:
            return desk.handle("search_pages", {"q": q}), shown

    def test_at_most_three_matches_each_with_its_name_and_version(self):
        desk, _ = self.desk()
        answer, _ = self.search(desk, "release")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual([(p["page_id"], p["name"], p["title"], p["version"]) for p in answer["pages"]],
                         [("pg_" + "a" * 26, "release-plan", "Release plan", 3), ("pg_" + "b" * 26, "release-checklist", "Release checklist", 2),
                          ("pg_" + "c" * 26, "plan-for-the-release-party", "Plan for the release party", 1)],
                         "each match carries the page's name and version, not only its title")
        self.assertEqual(answer["more"], 2, "five of the company's pages matched; the other two are only counted")
        self.assertEqual(Store.seen, [("/v1/session/pages", {"q": "release", "contents": True})])
        # Fewer than three found: all of them, and nothing more to count.
        answer, _ = self.search(desk, "retro")
        self.assertEqual([(p["name"], p["title"], p["version"]) for p in answer["pages"]], [("release-retro", "Release retro", 4)])
        self.assertEqual(answer["more"], 0)

    def test_matches_go_back_only_to_the_one_who_asked(self):
        desk, board = self.desk()
        desk.meet = mock.Mock()  # the call's voice (`meet.voice.speak`) and chat (`meet.command`) live here: any reach out is recorded
        with mock.patch.object(board, "say") as said:
            answer, shown = self.search(desk, "release plan")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["pages"][0]["title"], "Release plan")
        self.assertEqual((said.call_args_list, shown.call_args_list, desk.meet.method_calls), ([], [], []),
                         "nothing written on the board, shown on screen, spoken on the call's voice or written in its chat")
        self.assertIn("only for whoever asked", answer["note"])

    def test_never_a_page_outside_the_callers_access(self):
        desk, _ = self.desk()
        answer, _ = self.search(desk, "owners")
        self.assertEqual((answer["ok"], answer["pages"], answer["more"]), (True, [], 0))
        answer, _ = self.search(desk, "release")
        listed = json.dumps(answer)
        for letter in "gh":
            self.assertNotIn("pg_" + letter * 26, listed, "an owners' page is never returned")

    def test_the_desk_drops_an_owners_page_the_store_lists(self):
        desk, _ = self.desk()
        with mock.patch.object(Store, "leaky", True):
            answer, _ = self.search(desk, "owners")
        self.assertEqual((answer["ok"], answer["pages"], answer["more"]), (True, [], 0),
                         "an owners' page opened to ghosts, listed by the store, is still dropped")

    def test_never_a_page_of_another_company(self):
        desk, _ = self.desk()
        answer, _ = self.search(desk, "release plan")
        self.assertEqual([p["title"] for p in answer["pages"]], ["Release plan", "Plan for the release party"])
        self.assertNotIn("pg_" + "j" * 26, json.dumps(answer))
        other, _ = self.desk(GRANT_OTHER, business="Other")
        answer, _ = self.search(other, "release plan")
        self.assertEqual([p["title"] for p in answer["pages"]], ["Release plan of another company"])

    def test_an_answer_naming_another_company_is_refused(self):
        desk, _ = self.desk()
        with mock.patch.dict(Store.companies, {GRANT_EXAMPLE: "other"}):
            answer, _ = self.search(desk, "release plan")
        self.assertFalse(answer["ok"])
        self.assertNotIn("pages", answer)
        self.assertNotIn("pg_", json.dumps(answer))

    def test_the_shared_screen_is_neither_navigated_nor_changed(self):
        desk, board = self.desk()
        desk.meet = mock.Mock()
        before = sorted(os.listdir(board.shown)) if os.path.isdir(board.shown) else []
        for guests in ({"Nick": True}, {"Nick": True, "A guest": False}):
            board.set_in_call(guests, True)
            answer, shown = self.search(desk, "release")
            self.assertTrue(answer["ok"], answer)
            self.assertEqual(shown.call_args_list, [], "nothing shown or navigated to")
        after = sorted(os.listdir(board.shown)) if os.path.isdir(board.shown) else []
        self.assertEqual(before, after, "nothing written for the shared screen")
        if os.path.isdir(os.path.join(board.shown, "made")):
            self.assertEqual(os.listdir(os.path.join(board.shown, "made")), [])
        self.assertEqual((desk.dashes, desk.meet.method_calls), ({}, []))
        self.assertEqual({p for p, _ in Store.seen}, {"/v1/session/pages"}, "no page opened or read live")

    def test_the_stand_in_refuses_what_the_store_refuses(self):
        grant = {"grant": GRANT_EXAMPLE, "url": self.url, "expires_at": 9999999999}
        call = (lambda path, body: deskd.broker_call(grant, "POST", path, body)[0])
        self.assertEqual(call("/v1/session/pages", {"q": "x", "contents": True, "call": "2026-12-01"}), 400)
        self.assertEqual(call("/v1/session/pages", {"q": "x" * 81, "contents": True}), 400)
        self.assertEqual(call("/v1/session/pages", {"q": "  ", "contents": True}), 400)
        self.assertEqual(call("/v1/session/pages", {"q": "x", "contents": True, "by": "vector"}), 400)
        self.assertEqual(call("/v1/session/page/find", {"q": "x"}), 404)
        self.assertEqual(deskd.broker_call({**grant, "grant": "z" * 43}, "POST", "/v1/session/pages", {"q": "x", "contents": True})[0], 403)
        self.assertEqual(deskd.broker_call(grant, "GET", "/v1/session/pages")[0], 405)


if __name__ == "__main__":
    unittest.main()
