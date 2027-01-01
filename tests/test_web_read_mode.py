"""How the web tool read each page, reported (scripts/agentlib/localmodel.py
`fetch_page`, `read_record`; scripts/agentlib/jsrender.py; docs/schedules.md
"When a page is rendered").

A plain HTML page is read as text and never starts a browser; a JavaScript
shell goes to the existing sandboxed fallback (`jsrender.render`, with the
dedicated no-redirect fetcher), and the read says `rendered` when it rendered;
a sign-in page is never rendered; a private address is never opened. Each read
is reported as a mode (and why, when it was not read) in the run's result
(`pages`) and its log (`Page read:` lines), and never with the page's address:
the model chose it, and a query or user name in it can carry a token.

The pages are the local fixtures of tests/fixtures/jsrender, served by a real
HTTP server on 127.0.0.1 and reached through the real no-redirect fetcher
under made-up public names (test_jsrender.Site), so nothing leaves the
machine. A whole run is driven by tests/test_localmodel.py's gateway stand-in,
as it is. The test with a real headless Chromium runs where Playwright is
installed (shell/ensure-media.sh) and is skipped otherwise.

    python3 -m unittest discover -s tests -p test_web_read_mode.py -v
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import jsrender, localmodel  # noqa: E402
from test_jsrender import Site, fixture  # noqa: E402
from test_localmodel import Opener, say  # noqa: E402


def no_render(*_args, **_kwargs):
    raise AssertionError("a browser was asked for")


def call_fetch(*urls):
    """A gateway answer asking for fetch_page once per address."""
    return {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
        {"id": f"c{n}", "type": "function", "function": {"name": "fetch_page", "arguments": json.dumps({"url": url})}}
        for n, url in enumerate(urls)]}, "finish_reason": "tool_calls"}]}


def browser_stand_in(url, limits=None, opener=None):
    """`jsrender.render` with only Chromium's script run left out: the shell,
    its script and its data are fetched through the real Sandbox (the run's
    egress rule, the no-redirect fetcher it was handed, the size and time
    limits), and the text is what tests/fixtures/jsrender/app.js draws from
    data.json (its title and spec). The real browser is in
    test_js_shell_is_read_rendered_in_a_real_browser."""
    sandbox = jsrender.Sandbox(limits, opener=opener)
    base = url.rsplit("/", 1)[0]
    served = [sandbox.serve("GET", address) for address in (url, base + "/app.js", base + "/data.json")]
    if not all(answer and answer["status"] == 200 for answer in served):
        return jsrender.Rendered(why_not="the browser could not open the page", sandbox=sandbox)
    data = json.loads(served[2]["body"])
    return jsrender.Rendered(text=f"{data['title']}\n\n{data['spec']}", sandbox=sandbox)


class ReadMode(unittest.TestCase):
    def setUp(self):
        self.site = Site()
        self.addCleanup(self.site.close)
        self.pages = []

    def fetch(self, path, **kwargs):
        return localmodel.fetch_page(self.site.url(path), self.site.opener, pages=self.pages, render_opener=self.site.opener, **kwargs)

    def assert_no_address(self, *urls):
        report = json.dumps(self.pages)
        for url in urls:
            for part in (url, url.split("//", 1)[-1], self.site.HOST):
                self.assertNotIn(part, report)
        for page in self.pages:
            self.assertEqual(set(page), {"mode", "why"}, page)

    def test_static_html_is_read_static_and_never_rendered(self):
        with mock.patch.object(jsrender, "render", side_effect=no_render):
            got = self.fetch("/article.html")
        self.assertEqual(got, localmodel.page_text(fixture("article.html").encode(), "text/html"), "the text is as it always was")
        self.assertEqual(self.pages, [{"mode": "static", "why": ""}])
        self.assert_no_address(self.site.url("/article.html"))

    def test_a_rendered_shell_is_reported_rendered(self):
        with mock.patch.object(jsrender, "render", side_effect=browser_stand_in) as render:
            got = self.fetch("/shell.html")
        # The existing fallback was asked, with the dedicated no-redirect fetcher.
        render.assert_called_once_with(self.site.url("/shell.html"), opener=self.site.opener)
        self.assertTrue(got.startswith("[Rendered: this page draws its text with JavaScript"), got)
        self.assertIn("Clips run up to 10 seconds at 1080p", got)
        self.assertEqual([path for method, path, _headers in self.site.asked if method == "GET"].count(self.site.url("/data.json")), 1,
                         "the shell's data was fetched through the sandbox")
        self.assertEqual(self.pages, [{"mode": "rendered", "why": ""}])
        self.assert_no_address(self.site.url("/shell.html"))

    def test_not_html_is_read_as_text(self):
        with mock.patch.object(jsrender, "render", side_effect=no_render):
            got = self.fetch("/data.json")
        self.assertIn("10 seconds at 1080p", got)
        self.assertEqual(self.pages, [{"mode": "text", "why": ""}])

    def test_a_shell_with_no_browser_says_why(self):
        # The fallback is asked and there is no browser here: the read says so, and why.
        with mock.patch.object(jsrender, "_playwright", return_value=None), \
                mock.patch.object(jsrender, "render", wraps=jsrender.render) as render:
            got = self.fetch("/shell.html")
        render.assert_called_once_with(self.site.url("/shell.html"), opener=self.site.opener)
        self.assertTrue(got.startswith("[Not rendered: this page draws its text with JavaScript, and no browser is installed here."), got)
        self.assertEqual(self.pages, [{"mode": "not_rendered", "why": "no browser is installed here"}])
        self.assert_no_address(self.site.url("/shell.html"))

    def test_a_failed_render_keeps_its_reason(self):
        # What the sandbox refused (here its time limit) is the read's reason.
        refused = jsrender.Rendered(why_not=jsrender.TIME_LIMIT, sandbox=jsrender.Sandbox(opener=self.site.opener))
        with mock.patch.object(jsrender, "render", return_value=refused):
            got = self.fetch("/shell.html")
        self.assertTrue(got.startswith("[Not rendered: this page draws its text with JavaScript, and it took longer than its time limit."), got)
        self.assertEqual(self.pages, [{"mode": "not_rendered", "why": jsrender.TIME_LIMIT}])

    def test_sign_in_page_is_never_rendered(self):
        with mock.patch.object(jsrender, "render", side_effect=no_render):
            self.fetch("/signin.html")
            self.fetch("/login")
        self.assertEqual([p["mode"] for p in self.pages], ["sign_in", "sign_in"])
        self.assert_no_address(self.site.url("/signin.html"), self.site.url("/login"))

    def test_private_address_is_not_opened_nor_named(self):
        url = "http://169.254.169.254/latest?session=opaque"
        got = localmodel.fetch_page(url, self.site.opener, pages=self.pages)
        self.assertTrue(got.startswith("Not opened"))
        self.assertEqual(self.site.asked, [], "nothing was fetched")
        self.assertEqual(self.pages, [{"mode": "not_opened", "why": "only public http(s) pages can be opened"}])
        self.assert_no_address(url, "169.254.169.254", "opaque")

    def test_without_a_list_nothing_changes(self):
        with mock.patch.object(jsrender, "render", side_effect=no_render):
            self.assertEqual(localmodel.fetch_page(self.site.url("/article.html"), self.site.opener),
                             localmodel.page_text(fixture("article.html").encode(), "text/html"))

    def test_an_unknown_mode_or_a_control_character_cannot_reach_the_record(self):
        self.assertEqual(localmodel.read_record("made_up", "a\nPage read: forged\x1b"),
                         {"mode": "failed", "why": "a Page read: forged "})
        self.assertEqual(len(localmodel.read_record("failed", "x" * 900)["why"]), 200)

    @unittest.skipUnless(jsrender.available(), "Playwright is not installed here (shell/ensure-media.sh installs it)")
    def test_js_shell_is_read_rendered_in_a_real_browser(self):
        got = self.fetch("/shell.html")
        self.assertTrue(got.startswith("[Rendered: "), got)
        self.assertIn("Clips run up to 10 seconds at 1080p and 30 frames a second.", got)
        self.assertEqual(self.pages, [{"mode": "rendered", "why": ""}])
        self.assert_no_address(self.site.url("/shell.html"))


class RunRecord(unittest.TestCase):
    """A lab-model web run reports how it read each page it opened, in its
    result and its log, and names none of them there."""

    ARTICLE, SHELL, PRIVATE, GONE = ("https://rival.example/news", "https://rival.example/app",
                                     "http://169.254.169.254/admin?session=opaque", "https://gone.example/")

    def run_job(self, opener, data):
        return localmodel.run("THE BRIEF", data, gateway_url="http://gateway.example:4000", key="placeholder", model="hive",
                              system_prompt="You write a digest.", web=True, search_url="http://search.example:8080", max_turns=6, timeout=600,
                              opener=opener)

    def test_the_run_reports_each_pages_read_mode_without_its_address(self):
        opener = Opener([call_fetch(self.ARTICLE, self.SHELL, self.PRIVATE, self.GONE), say("# Watch\n\nRival launched a thing.")],
                        pages={self.ARTICLE: fixture("article.html"), self.SHELL: fixture("shell.html")})
        with tempfile.TemporaryDirectory() as data, mock.patch.object(jsrender, "_playwright", return_value=None), \
                contextlib.redirect_stdout(io.StringIO()) as log:
            result = self.run_job(opener, data)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["pages"], [{"mode": "static", "why": ""}, {"mode": "not_rendered", "why": "no browser is installed here"},
                                           {"mode": "not_opened", "why": "only public http(s) pages can be opened"},
                                           {"mode": "failed", "why": "URLError"}])
        lines = [line for line in log.getvalue().splitlines() if line.startswith("Page read: ")]
        self.assertEqual(lines, ["Page read: static.", "Page read: not_rendered (no browser is installed here).",
                                 "Page read: not_opened (only public http(s) pages can be opened).", "Page read: failed (URLError)."])
        report = json.dumps(result["pages"]) + "\n".join(lines)
        for part in ("rival.example", "gone.example", "169.254.169.254", "opaque"):
            self.assertNotIn(part, report)
        self.assertNotIn("Version 4.2", log.getvalue(), "the log never carries a page's text")

    def test_a_rendered_page_is_reported_rendered(self):
        site = Site()
        self.addCleanup(site.close)
        url = site.url("/shell.html")
        # The gateway and the first fetch go to test_localmodel's stand-in; the
        # fallback gets the run's own no-redirect fetcher (render_opener is
        # not passed by the run), which the browser stand-in is pointed at the
        # local site with.
        opener = Opener([call_fetch(url), say("# Watch")], pages={url: fixture("shell.html")})
        with tempfile.TemporaryDirectory() as data, \
                mock.patch.object(jsrender, "render", side_effect=lambda u, opener=None: browser_stand_in(u, opener=site.opener)) as render, \
                contextlib.redirect_stdout(io.StringIO()) as log:
            result = self.run_job(opener, data)
        render.assert_called_once_with(url, opener=None)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["pages"], [{"mode": "rendered", "why": ""}])
        lines = [line for line in log.getvalue().splitlines() if line.startswith("Page read: ")]
        self.assertEqual(lines, ["Page read: rendered."])
        self.assertNotIn(site.HOST, json.dumps(result["pages"]))

    def test_a_failed_run_still_reports_its_pages(self):
        opener = Opener([call_fetch("http://169.254.169.254/admin"), OSError("gateway gone")])
        with tempfile.TemporaryDirectory() as data, contextlib.redirect_stdout(io.StringIO()):
            result = self.run_job(opener, data)
        self.assertFalse(result["ok"])
        self.assertEqual(result["pages"], [{"mode": "not_opened", "why": "only public http(s) pages can be opened"}])


if __name__ == "__main__":
    unittest.main()
