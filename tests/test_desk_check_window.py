"""The desk's side of the end-to-end check (docs/desk-always-on.md, "The
check before every call"): deskd's check window and seat probe, on the
status port the live view reaches, against a stand-in browser."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "desk"))

import deskd  # noqa: E402


class Browser:
    """DevTools' tab list and its open and close, as the check uses them."""

    def __init__(self, lands: str = "https://myaccount.google.com/"):
        self.tabs, self.opened, self.closed, self.lands, self.n = [], [], [], lands, 0
        self.title = "Account"

    def open(self, url):
        self.n += 1
        tab = f"t{self.n}"
        self.opened.append(url)
        self.tabs.append({"id": tab, "type": "page", "url": self.lands if "myaccount" in url else url, "title": self.title if "myaccount" in url else "desk-check:"})
        return {"ok": True, "tab": tab}

    def close(self, tab):
        self.closed.append(tab)
        self.tabs = [t for t in self.tabs if t["id"] != tab]

    def type(self, text):
        for t in self.tabs:
            if t["url"].endswith("/check.html"):
                t["title"] = "desk-check:" + text


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def wait(self, seconds):
        self.now += seconds


class CheckWindow(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home)
        os.makedirs(os.path.join(self.home, "calls"))
        with open(os.path.join(self.home, "calls", "call.json"), "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "mode": "sign_in", "date": "2026-12-09", "business": "bromigos", "repo": "example-org/control"}, handle)
        self.board = deskd.Board(os.path.join(self.home, "shown"), deskd.Call(os.path.join(self.home, "calls")))
        os.makedirs(self.board.shown, exist_ok=True)
        self.browser, self.clock, self.busy = Browser(), Clock(), None
        self.check = deskd.DeskCheck(self.board, lambda: self.busy, opener=self.browser.open, tabs=lambda: list(self.browser.tabs),
                                     closer=self.browser.close, clock=self.clock, wait=self.clock.wait)

    def test_a_desk_busy_for_too_long_fails_the_check_instead_of_skipping_it(self):
        self.busy = "a call is on"
        self.assertEqual(self.check.open()[0], 409, "a call: not checked")
        self.check.stuck = lambda: "the desk has been busy with a call's end for 11 minutes and can take no call"
        self.assertEqual(self.check.open(), (502, {"ok": False, "error": self.check.stuck()}))
        self.assertEqual(self.browser.opened, [])

    def test_open_type_read_close(self):
        code, answer = self.check.open()
        self.assertEqual((code, answer), (200, {"ok": True, "window_s": deskd.CHECK_WINDOW_SECONDS}))
        self.assertEqual(self.browser.opened, [f"http://127.0.0.1:{deskd.BOARD_PORT}/check.html"])
        with open(os.path.join(self.board.shown, "check.html"), encoding="utf-8") as handle:
            page = handle.read()
        self.assertIn("<textarea", page)
        self.assertNotIn("<a ", page, "the check page opens nothing else")
        self.assertEqual(self.check.read(), (200, {"ok": True, "text": "", "loaded": True}))
        self.browser.type("deskcheck-0a1b2c")
        self.assertEqual(self.check.read(), (200, {"ok": True, "text": "deskcheck-0a1b2c", "loaded": True}))
        self.assertEqual(self.check.open()[0], 409, "one window at a time")
        self.assertEqual(self.check.close(), (200, {"ok": True}))
        self.assertEqual(self.browser.closed, ["t1"])
        self.assertEqual(self.check.read()[0], 409)

    def test_a_page_still_loading_says_so(self):
        """2026-12-26: the tab was there, its page a moment later; what the check typed in between was lost."""
        self.check.open()
        for still in ("", "127.0.0.1:8770/check.html", "desk-check"):
            self.browser.tabs[0]["title"] = still
            self.assertEqual(self.check.read(), (200, {"ok": True, "text": "", "loaded": False}), still)
        self.browser.tabs[0]["title"] = "desk-check:"
        self.assertEqual(self.check.read(), (200, {"ok": True, "text": "", "loaded": True}))
        page = deskd.CHECK_HTML
        self.assertIn("<title>desk-check</title>", page, "the title it comes with is not yet the loaded one")
        self.assertLess(page.index("t.focus()"), page.index("document.title='desk-check:';"), "it says loaded once its box takes the keys")

    def test_a_window_ends_by_itself(self):
        self.check.open()
        self.clock.now += deskd.CHECK_WINDOW_SECONDS
        self.assertFalse(self.check.is_open())
        self.assertEqual(self.browser.closed, ["t1"])
        self.assertEqual(self.check.read()[0], 409)
        self.assertEqual(self.check.open()[0], 200, "a new window after the old one ended")

    def test_never_while_the_desk_is_busy(self):
        self.busy = "a call is on"
        self.assertEqual(self.check.open(), (409, {"ok": False, "error": "a call is on"}))
        self.assertEqual(self.check.seat(), (409, {"ok": False, "error": "a call is on"}))
        self.assertEqual(self.browser.opened, [])

    def test_only_the_check_pages_title_is_read(self):
        self.check.open()
        self.browser.tabs.append({"id": "other", "type": "page", "url": "https://mail.google.com/", "title": "desk-check:not this"})
        self.assertEqual(self.check.read(), (200, {"ok": True, "text": "", "loaded": True}))
        self.browser.tabs = [t for t in self.browser.tabs if t["id"] == "other"]
        self.assertEqual(self.check.read()[0], 410, "the check page was closed")

    def test_the_seat_signed_in(self):
        self.assertEqual(self.check.seat(), (200, {"ok": True, "seat": "signed_in"}))
        self.assertEqual(self.browser.opened, ["https://myaccount.google.com/"])
        self.assertEqual(self.browser.closed, ["t1"], "its tab is closed again")
        self.assertEqual(self.board.seat, "signed_in")

    def test_the_seat_signed_out(self):
        self.browser.lands = "https://accounts.google.com/v3/signin/identifier?continue=https%3A%2F%2Fmyaccount.google.com%2F"
        self.assertEqual(self.check.seat(), (200, {"ok": True, "seat": "signed_out"}))
        self.assertEqual(self.board.seat, "signed_out")
        self.assertEqual(self.browser.closed, ["t1"])

    def on_the_way(self, *looks):
        """Each look at the tab list finds the tab one step further: (url, title); the last one stays."""
        steps = list(looks)

        def tabs():
            url, title = steps.pop(0) if len(steps) > 1 else steps[0]
            return [{"id": f"t{self.browser.n}", "type": "page", "url": url, "title": title}]
        self.check.tabs = tabs
        return self.check.seat()[1]["seat"]

    ACCOUNT, ABOUT = ("https://myaccount.google.com/", "Account"), ("https://www.google.com/account/about/?hl=en-US", "About accounts")

    def test_a_tab_still_on_its_way_is_no_answer(self):
        """2026-12-23, seen with a real Chrome: the address it was given, no title, and half a second later Google's page about accounts."""
        loading = ("https://myaccount.google.com/", "")
        self.assertEqual(self.on_the_way(loading, self.ABOUT), "signed_out")
        self.assertEqual(self.board.seat, "signed_out")
        self.assertEqual(self.on_the_way(loading, loading, loading, self.ACCOUNT), "signed_in")
        self.assertEqual(self.on_the_way(loading), "unknown", "Google never answered")

    def test_a_page_it_only_passes_through_is_no_answer(self):
        signing = ("https://accounts.google.com/v3/signin/identifier", "Sign in")
        self.assertEqual(self.on_the_way(signing, self.ACCOUNT), "signed_in")
        self.assertEqual(self.on_the_way(self.ACCOUNT, signing), "signed_out")

    def test_chromes_own_error_page_is_no_answer(self):
        self.assertEqual(self.on_the_way(("https://myaccount.google.com/", "myaccount.google.com")), "unknown", "no way to Google")

    def test_the_daily_look_leaves_the_seat_to_a_sign_in_that_began_meanwhile(self):
        self.browser.lands = "https://accounts.google.com/v3/signin/identifier?continue=https%3A%2F%2Fmyaccount.google.com%2F"
        self.board.set_seat("signing_in")
        self.assertEqual(self.check.seat(self.browser.open)[0], 409)
        self.assertEqual((self.board.seat, self.browser.closed), ("signing_in", ["t1"]))

    def test_the_seat_unknown_when_google_does_not_answer(self):
        self.browser.lands = "chrome-error://chromewebdata/"
        self.assertEqual(self.check.seat(), (200, {"ok": True, "seat": "unknown"}))
        self.assertEqual(self.browser.closed, ["t1"])


class StatusPort(unittest.TestCase):
    """The routes on the status port, which only the live view's pods reach."""

    def setUp(self):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home)
        os.makedirs(os.path.join(home, "calls"))
        with open(os.path.join(home, "calls", "call.json"), "w", encoding="utf-8") as handle:
            json.dump({"schema": 1, "mode": "sign_in", "date": "2026-12-09", "business": "bromigos", "repo": "example-org/control"}, handle)
        board = deskd.Board(os.path.join(home, "shown"), deskd.Call(os.path.join(home, "calls")))
        os.makedirs(board.shown, exist_ok=True)
        self.browser = Browser()
        check = deskd.DeskCheck(board, lambda: None, opener=self.browser.open, tabs=lambda: list(self.browser.tabs), closer=self.browser.close)
        self.server = deskd.serve_status(board, "127.0.0.1", None, check, port=0)
        self.addCleanup(self.server.server_close)    # after its shutdown: cleanups run last first
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def ask(self, method, path):
        request = urllib.request.Request(self.base + path, data=b"{}" if method == "POST" else None, method=method)
        try:
            with urllib.request.urlopen(request, timeout=10) as answer:
                return answer.status, json.loads(answer.read())
        except urllib.error.HTTPError as error:
            return error.code, {}

    def test_the_routes(self):
        self.assertEqual(self.ask("POST", "/check/open")[0], 200)
        self.browser.type("deskcheck-ffff")
        self.assertEqual(self.ask("GET", "/check/read"), (200, {"ok": True, "text": "deskcheck-ffff", "loaded": True}))
        self.assertEqual(self.ask("POST", "/check/close")[0], 200)
        self.assertEqual(self.ask("POST", "/check/seat"), (200, {"ok": True, "seat": "signed_in"}))
        self.assertEqual(self.ask("POST", "/check/other")[0], 404)
        self.assertEqual(self.ask("POST", "/seat/open")[0], 404, "no guided sign-in on this desk: unchanged")


if __name__ == "__main__":
    unittest.main()
