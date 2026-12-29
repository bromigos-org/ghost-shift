"""A reopened page draws its title and figure (control#5708, ticket 5043, as
VECTOR narrowed it: a Python assertion on the rendered page, no Node).

test_page_reopen_fresh.py proves that the saved sandbox page's live answer
counts 7, then 9 once two more pull requests merge. It reads the store's
JSON and never draws the page, so it stays green when the page shows
nothing. This file draws that same page to HTML and asserts what the drawn
page says, read from its elements with the standard library's HTML parser:
the document's <title>, the page's <h1>, the number widget's <h2> and the
figure in its `big` element.

What draws it: the store's own Python renderer, sessions/sealed.py
`render`, which draws a page's copy as shown (pages.py `shown_one`) and is
what the store sends an outside invitee (sessions.py, the `share` route with
`"with": "outside"`). The live desk view draws the same answer with
deskview/static/pages.js in a browser; that one needs Node, which the lab's
sessions job does not have, so it is not drawn here.

The render tests run anywhere. The database tests need a Postgres
(SESSIONS_TEST_DSN), as CI's sessions workflow gives it; with
SESSIONS_REQUIRE_DB=1 and no database they fail instead of skipping.

    python3 -m unittest discover -s sessions/tests -p test_call_page_reopen.py -v
"""

from __future__ import annotations

import html.parser
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import test_page_reopen_fresh as R  # noqa: E402  (by module only: its tests stay its own)
import sealed  # noqa: E402

TITLE = R.fixture()["title"]
# An owner who may turn sharing outside on and preview a copy (test_pages.py, "shared outside").
ANSWER = (*R.SEND, "ghosts:answer")
WIDGET = R.fixture()["widgets"][0]


class Drawn(html.parser.HTMLParser):
    """The text of the drawn page's elements that say what it shows."""

    def __init__(self):
        super().__init__()
        self.title = None
        self.h1 = []
        self.sections = []  # each widget: {"h2": text, "big": text or None}
        self.stack = []

    def handle_starttag(self, tag, attrs):
        classes = (dict(attrs).get("class") or "").split()
        if tag == "section" and "w" in classes:
            self.sections.append({"h2": None, "big": None})
        kind = tag if tag in ("title", "h1", "h2") else "big" if "big" in classes else None
        self.stack.append((tag, kind, []))

    def handle_endtag(self, tag):
        while self.stack:
            open_tag, kind, text = self.stack.pop()
            words = "".join(text).strip()
            if kind == "title":
                self.title = words
            elif kind == "h1":
                self.h1.append(words)
            elif kind in ("h2", "big") and self.sections:
                self.sections[-1][kind] = words
            if self.stack:
                self.stack[-1][2].extend(text)
            if open_tag == tag:
                return

    def handle_data(self, data):
        if self.stack:
            self.stack[-1][2].append(data)


def parse(page_html: str) -> Drawn:
    drawn = Drawn()
    drawn.feed(page_html)
    drawn.close()
    return drawn


def the_figure(page_html: str) -> str:
    """The figure the page's one number widget shows, after checking the page
    drew its title and that widget; an AssertionError when it did not."""
    drawn = parse(page_html)
    if drawn.title != TITLE or drawn.h1 != [TITLE]:
        raise AssertionError(f"the page's title was not drawn: <title> {drawn.title!r}, <h1> {drawn.h1!r}")
    if [s["h2"] for s in drawn.sections] != [WIDGET["title"]]:
        raise AssertionError(f"not the page's one widget: {drawn.sections!r}")
    figure = drawn.sections[0]["big"]
    if not figure or not any(c.isdigit() for c in figure):
        raise AssertionError(f"the number widget drew no figure: {figure!r}")
    return figure


def draw(copy: dict) -> str:
    return sealed.render(copy, "Bromigos", "2026-12-24T12:00:00Z")


def copy_as_shown(value) -> dict:
    """A copy in the shape of pages.py `shown_one` (the keys sealed.render
    reads), for the render tests without a database. The database test checks
    the real copy against this shape."""
    reading = {"state": "ok", "why": None, "as_of": "2026-12-24T12:00:00Z", "age_s": None, "stale": False,
               "data": None if value is None else {"value": value, "previous": None, "delta": None}}
    widget = {k: WIDGET[k] for k in ("id", "kind", "title", "hint", "source", "options")}
    return {"schema": 1, "page": {"page_id": "pg_" + "p" * 26, "title": TITLE, "version": 1, "state": "final"},
            "widgets": [{**widget, "reading": reading}],
            "shown": {"number": 1, "version": 1, "occasion": "kept", "at": "2026-12-24T12:00:00Z"}, "capped": []}


class RenderCheckTest(unittest.TestCase):
    """The draw and its check, without a database: it sees a page that draws, and one that does not."""

    def test_the_drawn_page_shows_its_title_and_figure(self):
        self.assertEqual(the_figure(draw(copy_as_shown(7))), "7")

    def test_a_widget_with_no_figure_is_caught(self):
        # The control: the page and its widget draw, but the number has no value.
        page_html = draw(copy_as_shown(None))
        self.assertEqual(parse(page_html).h1, [TITLE], "the page itself still drew")
        with self.assertRaisesRegex(AssertionError, "drew no figure"):
            the_figure(page_html)

    def test_a_renderer_that_draws_no_widget_is_caught(self):
        # The control: the same renderer with its widgets broken draws the title only, and the check says so.
        with mock.patch.object(sealed, "_widget", lambda w, capped: ""):
            page_html = draw(copy_as_shown(7))
        self.assertIn(TITLE, page_html)
        with self.assertRaisesRegex(AssertionError, "not the page's one widget"):
            the_figure(page_html)

    def test_a_page_that_draws_nothing_is_caught(self):
        with self.assertRaisesRegex(AssertionError, "title was not drawn"):
            the_figure("<!doctype html><html><body><main></main></body></html>")


class ReopenDrawsTest(R.SandboxCase):
    """The saved sandbox page, reopened by a member in the real store, drawn and read back."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.next_pr = 9900

    def keep_and_draw(self, pid: str, n: int) -> tuple:
        """Reopen the page and keep it as shown now (the `shown` route, from its
        live answer), then draw that copy as the store draws it."""
        status, kept = self.person("POST", f"/v1/t/bromigos/pages/{pid}/shown", {"schema": 1, "key": f"{n:032x}"})
        self.assertEqual((status, kept.get("status")), (200, "kept"), kept)
        status, copy = self.person("GET", f"/v1/t/bromigos/pages/{pid}/shown/{kept['number']}", scp=R.READ)
        self.assertEqual(status, 200, copy)
        return kept["number"], copy

    def test_the_reopened_page_draws_the_new_figure(self):
        status, taken = self.broker("/v1/pages/readings", {"schema": 1, "registry": R.REGISTRY, "readings": []})
        self.assertEqual(status, 200, taken)
        self.merge(7)
        pid = self.save(R.fixture(), 821)

        first, copy = self.keep_and_draw(pid, 1)
        # The render tests' stand-in has the real copy's shape, where sealed.render reads it.
        stand_in = copy_as_shown(7)
        self.assertLessEqual(set(stand_in), set(copy))
        self.assertLessEqual(set(stand_in["page"]), set(copy["page"]))
        self.assertLessEqual(set(stand_in["shown"]), set(copy["shown"]))
        [widget] = copy["widgets"]
        self.assertLessEqual(set(stand_in["widgets"][0]), set(widget))
        self.assertEqual((widget["reading"]["state"], widget["reading"]["data"]), ("ok", stand_in["widgets"][0]["reading"]["data"]))
        self.assertEqual(the_figure(draw(copy)), "7")

        # Two more merge; reopened once the statistics' minute has passed, the page draws 9.
        self.merge(2)
        self.clock[0] += R.stats.CACHE_SECONDS + 1
        _, copy = self.keep_and_draw(pid, 2)
        self.assertEqual(copy["page"]["version"], 1, "still the version that was saved")
        self.assertEqual(the_figure(draw(copy)), "9")
        # The first copy is what was shown then: it still draws 7.
        status, then = self.person("GET", f"/v1/t/bromigos/pages/{pid}/shown/{first}", scp=R.READ)
        self.assertEqual(status, 200, then)
        self.assertEqual(the_figure(draw(then)), "7")

        # The store's own HTML of the reopened page: the copy an outside invitee would get, drawn by the store itself.
        status, policy = self.person("POST", "/v1/t/bromigos/page-shares/policy", {"schema": 1, "enabled": True}, scp=ANSWER)
        self.assertEqual(status, 200, policy)
        status, preview = self.person("POST", f"/v1/t/bromigos/pages/{pid}/share", {"schema": 1, "with": "outside"}, scp=ANSWER)
        self.assertEqual((status, preview.get("status")), (200, "previewed"), preview)
        self.assertEqual(the_figure(preview["html"]), "9")
        self.assertEqual(self.broker_asked(), [], "drawing the page asks the broker to read nothing")


if __name__ == "__main__":
    unittest.main()
