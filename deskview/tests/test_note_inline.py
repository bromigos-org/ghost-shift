"""A note's bold and italic words keep their links and live numbers (docs/pages.md, "A written document").

The Pages script draws a note's `**strong**` and `*em*` words; a link or a live number inside them is drawn as one,
not left as its Markdown. A link on a page a model wrote stays inert there too.

Read the way the live view opens a page: the script fetches /api/pages/<id>/live from the real Deskview with a
signed-in person's session cookie, and Deskview reads the store with that person's own token (deskview.py, PAGE_LIVE).
Deskview refuses a request with no session (401) and a sign-in from outside the company (403) itself. The stand-in
store is test_deskview.Store, which refuses an unknown token (401) and answers any other route or page 404; it serves
this page's live route only to the company's own people, as test_page_document_view.Store does. The real store's live
read is held in sessions/tests/test_job_document_page.py.
"""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

import test_deskview as base
import deskview

HERE = Path(__file__).resolve().parent
PAGE = "pg_" + "p" * 26


def live_answer(text, version_by):
    """The store's live answer for a page with one note and one number widget.

    Shape as sessions/pages.py `live` returns it: the envelope at sessions/pages.py:2302-2303, and a note's
    `reading.data.inline` entry per `{{id}}` at sessions/pages.py:2285-2297.
    """
    page = {"page_id": PAGE, "title": "Founders brief", "version": 3, "state": "ready",
            "version_by": version_by, "made_by": {"kind": "person"}, "pinned": False}
    ok = {"state": "ok", "why": None, "as_of": "2026-12-02T15:00:00Z", "age_s": 30, "stale": False,
          "tried_at": "2026-12-02T15:00:00Z"}
    merged = {"id": "merged", "kind": "number", "title": "Merged", "options": {"format": "number"},
              "source": {"name": "store.stats"}, "reading": {**ok, "data": {"value": 42}}}
    inline = {"merged": {"value": 42, "state": "ok", "as_of": ok["as_of"], "title": "Merged",
                         "options": {"format": "number"}, "source": "store.stats"}}
    note = {"id": "intro", "kind": "note", "title": "Intro", "options": {"text": text},
            "reading": {"state": "ok", "why": None, "as_of": None, "age_s": None, "stale": False,
                        "data": {"inline": inline}}}
    return {"schema": 1, "page": page, "layout": "grid", "widgets": [note, merged], "refresh_s": 60,
            "generated_at": "2026-12-02T15:00:30Z", "time_zone": "UTC"}


def words(node):
    """A drawn node's text, however it holds it."""
    if isinstance(node, str):
        return node
    return node.get("text", "") + "".join(words(child) for child in node.get("children", ()))


class Store(base.Store):
    """The store's live route for this one page, for the company's own people only; all else is the base's."""
    note = ("", "person")

    def do_GET(self):
        who = self._who()
        if self.path == f"/v1/t/bromigos/pages/{PAGE}/live" and who and who[1]:
            return self._send(200, live_answer(*Store.note))
        return super().do_GET()


class NoteInline(unittest.TestCase):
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

    def run_script(self, cookie):
        result = subprocess.run(["node", str(HERE / "js" / "note_inline.mjs"), f"http://127.0.0.1:{self.port}", "/pages/" + PAGE],
                                env={**os.environ, "TEST_DESKVIEW_COOKIE": cookie}, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def draw(self, text, version_by="person"):
        Store.note = (text, version_by)
        status, _, cookie = self.sign_in(base.MEMBER_TOKEN)
        self.assertEqual(status, 200)
        notes = self.run_script(cookie)
        result = json.dumps(notes)
        self.assertEqual(len(notes), 1, result)
        (paragraph,) = notes[0]
        self.assertEqual(paragraph["tag"], "p")
        return paragraph["children"]

    def test_link_in_bold_is_a_link(self):
        said = self.draw("See **the [board](https://example.com/board) now** today")
        self.assertEqual(said[0], "See ")
        strong = said[1]
        self.assertEqual(strong["tag"], "strong")
        self.assertEqual(strong["children"][0], "the ")
        self.assertEqual({k: strong["children"][1][k] for k in ("tag", "href", "text")},
                         {"tag": "a", "href": "https://example.com/board", "text": "board"})
        self.assertEqual(strong["children"][2], " now")
        self.assertEqual(said[2], " today")

    def test_link_in_italic_is_a_link(self):
        said = self.draw("*[docs](https://example.com/docs)*")
        em = said[0]
        self.assertEqual(em["tag"], "em")
        self.assertEqual((em["children"][0]["tag"], em["children"][0]["href"]), ("a", "https://example.com/docs"))
        self.assertEqual(words(em), "docs")

    def test_live_number_in_bold_and_italic(self):
        said = self.draw("**{{merged}} merged** and *{{merged}}*")
        strong, em = said[0], said[2]
        for part in (strong, em):
            number = part["children"][0]
            self.assertEqual((number["tag"], number["class"], number["text"]), ("span", "live-number", "42"))
        self.assertEqual(strong["children"][1], " merged")
        self.assertNotIn("{{", "".join(words(part) for part in said))

    def test_link_in_bold_on_a_model_page_stays_inert(self):
        said = self.draw("**[board](https://example.com/board)**", version_by="vector")
        strong = said[0]
        self.assertEqual(strong["tag"], "strong")
        inert = strong["children"][0]
        self.assertEqual((inert["tag"], inert["class"], inert["text"]),
                         ("span", "inert-link", "board (https://example.com/board)"))
        self.assertEqual(len(strong["children"]), 1)

    def test_plain_bold_and_italic_unchanged(self):
        said = self.draw("**bold** and *soft*")
        self.assertEqual(len(said), 3)
        self.assertEqual((said[0]["tag"], words(said[0])), ("strong", "bold"))
        self.assertEqual(said[1], " and ")
        self.assertEqual((said[2]["tag"], words(said[2])), ("em", "soft"))
        for part in (said[0], said[2]):
            self.assertTrue(all(isinstance(child, str) for child in part.get("children", ())), part)

    def test_the_live_route_refuses_without_a_session(self):
        # What the real Deskview refuses, the script is refused too: nothing is drawn without a signed-in person.
        Store.note = ("**[board](https://example.com/board)**", "person")
        self.assertEqual(self.request("GET", f"/api/pages/{PAGE}/live")[0], 401)
        self.assertEqual(self.run_script(""), [])
        self.assertEqual(self.sign_in(base.STRANGER_TOKEN)[0], 403)
        # Another page is not served: the stand-in answers only this page's live route.
        _, _, cookie = self.sign_in(base.MEMBER_TOKEN)
        self.assertEqual(self.request("GET", f"/api/pages/pg_{'e' * 26}/live", cookie=cookie)[0], 404)


if __name__ == "__main__":
    unittest.main()
