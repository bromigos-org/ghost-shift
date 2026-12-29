"""Live numbers in bold and italic words on the live view (ticket 4665;
docs/pages.md, "A written document"): a written document's note that says
`**{{merged}}**` or `*{{opened}}*` is drawn with the live number inside the
strong or emphasised words, as anywhere in the sentence, never as the literal
`{{merged}}`. Read through Deskview the way the live view opens a page.

The stand-in store answers the live route (GET /v1/t/<tenant>/pages/<id>/live,
the route Deskview's own stand-in serves, test_deskview.Store) for a page
built with the store's own code: a job's page file run body
(scripts/agentlib/pagefile.py check and save_body), the store's check
(sessions/pages.py check_declaration), each source's answer through
`store_answer` and `apply_map`, and the note's live numbers through
`with_inline`, the function the live route calls. The sources' raw answers are
in the shapes the store computes them: `prs` as sessions/pages.py `prs` returns
it, `stats.waiting_on_you` as sessions/stats.py builds it. Any other route,
verb or page is the base stand-in's (404). The real store's live read of such a
page is held in sessions/tests/test_job_document_page.py. This checks the
renderer's output in a minimal DOM, not a layout in a browser."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import test_deskview as base
import deskview

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from agentlib import pagefile  # noqa: E402


def _store_pages():
    spec = importlib.util.spec_from_file_location("store_pages_view", ROOT / "sessions" / "pages.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


STORE = _store_pages()
FILE = {
    "schema": 1, "title": "The week as a document", "about": "The week in sentences, each figure read live",
    "topics": ["week"], "pinned": True, "time_zone": "America/Los_Angeles", "layout": "document", "generated_note": False,
    "widgets": [
        {"id": "note", "kind": "note", "title": "The week", "hint": "Written by a ghost; every figure in it is read live",
         "options": {"text": "We merged **{{merged}}** pull requests, *{{opened}}* are open, and {{waiting}} wait on a founder. "
                                 "**See [the board](https://board.example/week)** for the rest."}},
        {"id": "merged", "kind": "number", "title": "Merged this week", "size": "compact",
         "hint": "Pull requests merged in 7 days. Empty when the store has not read pull requests yet.",
         "source": {"name": "store.prs", "params": {"days": 7}}, "map": {"value": "merged"}},
        {"id": "opened", "kind": "number", "title": "Open now", "size": "compact",
         "hint": "Pull requests open now. Empty when the store has not read pull requests yet.",
         "source": {"name": "store.prs", "params": {"days": 7}}, "map": {"value": "open"}},
        {"id": "waiting", "kind": "number", "title": "Waiting on a founder", "size": "compact",
         "hint": "Decisions only a founder makes. Empty when the store has not counted them yet.",
         "source": {"name": "store.stats", "params": {"days": 7}}, "map": {"select": "waiting_on_you", "value": "count"}},
    ],
}
DOC = "pg_" + "d" * 26
AS_OF = "2026-12-18T23:00:00Z"

# What each of the store's routes computed, in its own shape.
COMPUTED = {
    "prs": {"open": 6, "open_items": [], "merged": 41, "closed": 3, "by_repo": [{"key": "agents", "open": 6, "merged": 41}]},
    "stats": {"waiting_on_you": {"count": 2, "items": [], "truncated": False, "by_kind": {"decision": 2}, "oldest": None}},
}


def live_answer() -> dict:
    page = pagefile.check(json.loads(json.dumps(FILE)), "week-doc")
    # The words are the file's own (generated_note false): what the model answers is not sent.
    body = pagefile.save_body(page, "week-doc", "A quiet week.", "week-doc-1-1", "this run")
    declaration = STORE.check_declaration(body, lambda text: text)
    widgets = []
    for widget in declaration["widgets"]:
        shown = {k: widget[k] for k in ("id", "kind", "title", "size", "hint", "source", "every", "options") if k in widget}
        if widget.get("source") is None:
            shown["reading"] = {"state": "ok", "as_of": None, "age_s": None, "stale": False, "data": None}
        else:
            answer = STORE.store_answer(widget["source"]["name"], widget["source"].get("params") or {}, lambda route, _p: COMPUTED[route])
            # The open pull requests' read failed this time: the last good reading stays, marked (sessions/pages.py live).
            state = "failed" if widget["id"] == "opened" else "ok"
            shown["reading"] = {"state": state, "why": None if state == "ok" else "the source did not answer", "as_of": AS_OF, "age_s": 40,
                                "stale": False, "tried_at": AS_OF, "data": STORE.apply_map(widget, answer)}
        widgets.append(shown)
    STORE.with_inline(widgets)
    return {"schema": 1, "page": {"page_id": DOC, "title": declaration["title"], "version": 3, "state": "final", "pinned": True},
            "layout": declaration["layout"], "widgets": widgets, "refresh_s": 60, "generated_at": AS_OF,
            "time_zone": declaration.get("time_zone") or "UTC"}


class Store(base.Store):
    def do_GET(self):
        who = self._who()
        if self.path == f"/v1/t/bromigos/pages/{DOC}/live" and who and who[1]:
            return self._send(200, live_answer())
        return super().do_GET()


class WrittenDocument(unittest.TestCase):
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

    def render(self, account):
        _, _, cookie = self.sign_in(account)
        path = "/pages/" + DOC
        self.assertEqual(self.request("GET", path, cookie=cookie)[0], 200)
        result = subprocess.run(["node", Path(__file__).with_name("js") / "page_document.mjs", f"http://127.0.0.1:{self.port}", path],
                                env={**os.environ, "TEST_DESKVIEW_COOKIE": cookie}, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip().splitlines()

    def test_the_live_route_carries_the_numbers_for_the_words(self):
        _, _, cookie = self.sign_in(base.MEMBER_TOKEN)
        status, live, _ = self.request("GET", f"/api/pages/{DOC}/live", cookie=cookie)
        self.assertEqual((status, live["layout"]), (200, "document"))
        note = next(w for w in live["widgets"] if w["id"] == "note")
        inline = note["reading"]["data"]["inline"]
        self.assertEqual({k: v["value"] for k, v in inline.items()}, {"merged": 41, "opened": 6, "waiting": 2})
        # Another page is not served: the stand-in answers only this page's live route.
        self.assertEqual(self.request("GET", f"/api/pages/pg_{'e' * 26}/live", cookie=cookie)[0], 404)

    def test_numbers_in_bold_and_italics_are_drawn_live_inside_them(self):
        lines = self.render(base.MEMBER_TOKEN)
        # Every `{{id}}` is drawn as a number: none is left as words.
        self.assertEqual([line for line in lines if line.startswith("words in")], [])
        drawn = [line.split(" | ") for line in lines if not line.startswith("emphasis ")]
        self.assertEqual([(parent, text) for parent, _, text, _ in drawn], [("strong", "41"), ("em", "6"), ("p", "2")])
        self.assertTrue(all(cls.startswith("live-number") for _, cls, _, _ in drawn), drawn)
        self.assertIn("Merged this week", drawn[0][3])
        self.assertIn("read from store.prs", drawn[0][3])
        # A reading that is not ok is marked, in italics too, and its hover says why.
        self.assertEqual(drawn[1][1], "live-number not-ok")
        self.assertIn("failed", drawn[1][3])

    def test_a_link_in_bold_is_read_as_a_link(self):
        # Strong and em words are read again for links as well as live numbers (ticket 5228; deskview/static/pages.js
        # `inline`). This page's version is a ghost's, so the link inside the bold words is drawn inert, its words and
        # address as text, as a model's link is anywhere else in a note: never the Markdown as written.
        emphasis = [line.split(" | ") for line in self.render(base.MEMBER_TOKEN) if line.startswith("emphasis ")]
        self.assertEqual(emphasis, [["emphasis strong", "41", "span.live-number"], ["emphasis em", "6", "span.live-number"],
                                    ["emphasis strong", "See the board (https://board.example/week)", "#text,span.inert-link"]])

if __name__ == "__main__":
    unittest.main()
