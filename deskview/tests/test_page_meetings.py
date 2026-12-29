"""Live item views use the tenant's existing incoming meeting edges."""

import os
import http.client
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import test_deskview as base
import deskview

DOSSIER = base.PAGE
PAGE = "pg_" + "p" * 26
UNLINKED = "pg_" + "r" * 26
START = "2026-12-02T15:00Z"


class Store(base.Store):
    """Read shapes and access from sessions/sessions.py:14259 and :14630.
    Incoming node fields and absent titles follow sessions/links.py:221.
    """

    def do_GET(self):
        who = self._who()
        path, _, query = self.path.partition("?")
        items = {DOSSIER: ("Founders brief", "owner"), PAGE: ("Call notes", "member"),
                 UNLINKED: ("Project notes", "member")}
        prefix = "/v1/t/bromigos/"
        if (item := path.removeprefix(prefix + "pages/").split("/"))[0] in items \
                and len(item) == 2 and item[1] in ("card", "live") and not query:
            page_id, view = item
            if who is None or who[1] is None:
                return super().do_GET()
            title, audience = items[page_id]
            if audience == "owner" and who[1] != "owner":
                return self._send(404, {"error": {"code": "not_found"}})
            page = {"page_id": page_id, "title": title, "version": 1, "pinned": page_id == DOSSIER}
            return self._send(200, {"schema": 1, "page": page, **({"widgets": []} if view == "live" else {})})
        if path == prefix + "graph" and query:
            if who is None or who[1] not in ("owner", "member"):
                return super().do_GET()
            node = parse_qs(urlsplit(self.path).query)
            if node not in [{"node": ["page:" + page_id]} for page_id in items]:
                return self._send(400, {"error": {"code": "bad_request"}})
            page_id = node["node"][0].split(":")[1]
            other = {"session_id": None, "short_id": None, "title": None}
            edges = [{"kind": "made_from", "from": {"kind": "file", "ref": "relatedfile", **other},
                      "why": "", "by": "tick", "source": None, "since": "2026-12-02T15:00:00Z"}]
            # The store also accepts a meeting discussing a page without assigning
            # it an agenda or outcome role (sessions/links.py:107).
            edges.append({**edges[0], "kind": "discusses",
                          "from": {"kind": "meeting", "ref": "calendar/othermeeting@2026-12-01T15:00Z", **other}})
            if page_id != UNLINKED:
                edges.append({**edges[0], "kind": "agenda" if page_id == DOSSIER else "outcome",
                              "from": {"kind": "meeting", "ref": "calendar/sampleevent@" + START, **other}})
            return self._send(200, {"schema": 1, "node": {"kind": "page", "ref": page_id, "session_id": None},
                                    "out": [], "in": edges})
        return super().do_GET()


class PageMeetings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        state = tempfile.TemporaryDirectory()
        cls.addClassCleanup(state.cleanup)
        store = base.serve(Store)
        cls.addClassCleanup(store.server_close)
        cls.addClassCleanup(store.shutdown)
        config = deskview.Config({
            "tenant": "bromigos", "store": f"http://127.0.0.1:{store.server_port}",
            "origin": "https://desk.example", "desk": {"host": "127.0.0.1"},
            "state_dir": state.name, "secure_cookie": False,
        })
        server = deskview.serve(config, host="127.0.0.1", port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)
        cls.port = server.server_port

    request = base.ViewTest.request
    sign_in = base.ViewTest.sign_in

    def test_graph_live_shell_allows_its_same_origin_base(self):
        _, _, cookie = self.sign_in(base.OWNER_TOKEN)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", "/pages/" + DOSSIER, headers={"Cookie": cookie})
            response = conn.getresponse()
            self.assertIn(b'<base href="/">', response.read())
            self.assertIn("base-uri 'self'", response.getheader("Content-Security-Policy"))
        finally:
            conn.close()

    def render(self, page_id, account):
        _, _, cookie = self.sign_in(account)
        path = "/pages/" + page_id
        self.assertEqual(self.request("GET", path, cookie=cookie)[0], 200)
        result = subprocess.run(
            ["node", Path(__file__).with_name("js") / "page_meetings.mjs", f"http://127.0.0.1:{self.port}", path],
            env={**os.environ, "TEST_DESKVIEW_COOKIE": cookie}, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_dossier_displays_agenda_meeting(self):
        self.assertEqual(self.render(DOSSIER, base.OWNER_TOKEN),
                         "Agenda for Dec 2, 2026, 3:00 PM https://calendar.google.com/calendar/r/day/2026/12/02")

    def test_regular_page_displays_outcome_meeting(self):
        self.assertEqual(self.render(PAGE, base.MEMBER_TOKEN),
                         "Outcome of Dec 2, 2026, 3:00 PM https://calendar.google.com/calendar/r/day/2026/12/02")

    def test_graph_checks_page_access_before_exposing_links(self):
        endpoint = f"/api/pages/{DOSSIER}/meetings"
        self.assertEqual(self.request("GET", endpoint)[0], 401)
        _, _, member = self.sign_in(base.MEMBER_TOKEN)
        self.assertEqual(self.request("GET", endpoint, cookie=member)[0], 404)
        _, _, owner = self.sign_in(base.OWNER_TOKEN)
        status, data, _ = self.request("GET", endpoint, cookie=owner)
        self.assertEqual(status, 200)
        self.assertEqual(data, {"meetings": [{"role": "agenda", "start": START}]})

    def test_graph_ignores_unrelated_edges(self):
        _, _, member = self.sign_in(base.MEMBER_TOKEN)
        status, data, _ = self.request("GET", f"/api/pages/{UNLINKED}/meetings", cookie=member)
        self.assertEqual(status, 200)
        self.assertEqual(data, {"meetings": []})
        self.assertEqual(self.render(UNLINKED, base.MEMBER_TOKEN), "")
