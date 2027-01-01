"""Pages that draw their text with JavaScript, rendered in a sandbox
(scripts/agentlib/jsrender.py, localmodel.fetch_page; docs/schedules.md
"When a page is rendered").

Local fixtures only (tests/fixtures/jsrender): a public JavaScript shell, a
plain HTML article and sign-in pages. They are served by a real HTTP server on
127.0.0.1 and reached through the real fetcher (`jsrender._no_redirects`,
urllib) under made-up public names, so the sandbox's checks see public
addresses while nothing leaves the machine. The tests with a real headless
Chromium run where Playwright is installed (shell/ensure-media.sh) and are
skipped otherwise.

    python3 -m unittest discover -s tests -p test_jsrender.py -v
"""

import http.server
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import jsrender, localmodel  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures", "jsrender")
HEAVY_BYTES = 300_000


class Handler(http.server.SimpleHTTPRequestHandler):
    """The fixtures as a site would serve them, plus the few answers a file
    cannot give: a redirect, a cookie, a large script, a POST it accepts."""

    seen: list = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=FIXTURES, **kwargs)

    def log_message(self, *args):
        pass

    def end_headers(self):
        self.send_header("Set-Cookie", "theme=light; Path=/")
        super().end_headers()

    def _answer(self, status, body=b"", content_type="text/html; charset=utf-8", **headers):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - http.server's name
        Handler.seen.append(("GET", self.path, dict(self.headers)))
        path = urllib.parse.urlsplit(self.path).path
        if path == "/moved":
            return self._answer(302, Location="/article.html")
        if path == "/to-private":
            return self._answer(302, Location="http://169.254.169.254/latest/meta-data/")
        if path == "/to-shell":
            return self._answer(302, Location="/shell.html")
        if path == "/to-identity":
            return self._answer(302, Location="/identity.html")
        if path == "/csp":
            return self._answer(200, fixture("shell.html").encode(),
                                **{"Content-Security-Policy": "script-src 'none'"})
        if path == "/truncated":
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"partial")
            return
        if path == "/slow":
            self.send_response(200)
            self.send_header("Content-Length", "120")
            self.end_headers()
            try:
                for _ in range(120):
                    self.wfile.write(b" ")
                    time.sleep(0.05)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        if path == "/login":
            with open(os.path.join(FIXTURES, "login.html"), "rb") as handle:
                return self._answer(200, handle.read())
        if path == "/heavy.js":
            body = b"/*" + b"x" * HEAVY_BYTES + b"*/ document.getElementById('root').textContent = 'heavy loaded';"
            return self._answer(200, body, "text/javascript")
        return super().do_GET()

    def do_POST(self):  # noqa: N802 - http.server's name
        Handler.seen.append(("POST", self.path, dict(self.headers)))
        return self._answer(200, b"ok", "text/plain")


class Site:
    """A local server for the fixtures, and an opener that reaches it for the
    public names `https://shell.example/...`: the real fetcher (no redirects
    followed, urllib's own errors), with only the address rewritten."""

    HOST = "shell.example"

    def __init__(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.asked: list = []

    def url(self, path: str) -> str:
        return f"https://{self.HOST}{path}"

    def opener(self, request, timeout=0):
        parts = urllib.parse.urlsplit(request.full_url)
        self.asked.append((request.get_method(), request.full_url, dict(request.header_items())))
        if parts.hostname != self.HOST:
            raise urllib.error.URLError("no route to host in this test")
        local = self.base + parts.path + (f"?{parts.query}" if parts.query else "")
        return jsrender._no_redirects(urllib.request.Request(local, method=request.get_method(), headers=dict(request.header_items())),
                                      timeout=timeout)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def fixture(name: str) -> str:
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as handle:
        return handle.read()


class Kinds(unittest.TestCase):
    """Which pages are a JavaScript shell, static HTML or a sign-in page."""

    def kind(self, url, name):
        page = fixture(name)
        return jsrender.kind(url, page, localmodel.page_text(page.encode(), "text/html"))

    def test_js_shell_fixtures_are_shells(self):
        for name in ("shell.html", "gated.html", "busy.html", "heavy.html"):
            self.assertEqual(self.kind("https://shell.example/" + name, name), jsrender.SHELL, name)

    def test_static_article_with_a_script_is_static(self):
        self.assertEqual(self.kind("https://shell.example/article.html", "article.html"), jsrender.STATIC)
        page = "<html><head><script>evil()</script></head><body><h1>Rival</h1><p>Launched a thing.</p></body></html>"
        self.assertEqual(jsrender.kind("https://rival.example/news", page, "Rival\nLaunched a thing."), jsrender.STATIC,
                         "a short page with an inline script and its own text is static")
        self.assertEqual(jsrender.kind("https://a.example/", "<html><body><div id='root'></div></body></html>", ""), jsrender.STATIC,
                         "no script: nothing could draw it")

    def test_sign_in_pages_are_sign_in(self):
        self.assertEqual(self.kind("https://shell.example/signin.html", "signin.html"), jsrender.SIGN_IN, "a password field")
        self.assertEqual(self.kind("https://shell.example/login", "login.html"), jsrender.SIGN_IN)
        self.assertEqual(self.kind("https://shell.example/users/sign_in?next=/", "shell.html"), jsrender.SIGN_IN, "a sign-in address")
        for url in ("https://a.example/login", "https://a.example/oauth/authorize", "https://a.example/session/new", "https://a.example/signin"):
            self.assertTrue(jsrender.sign_in_address(url), url)
        for url in ("https://a.example/blog/logins-explained", "https://a.example/docs/authentication-guide", "https://a.example/"):
            self.assertFalse(jsrender.sign_in_address(url), url)


class FetchPage(unittest.TestCase):
    """The normal fetch path, using HTTP fixtures and the production renderer."""

    def setUp(self):
        self.site = Site()
        self.addCleanup(self.site.close)

    def assert_plain_fetch(self, path, name, expected_text):
        url = self.site.url(path)
        got = localmodel.fetch_page(url, self.site.opener)
        self.assertEqual(got, localmodel.page_text(fixture(name).encode(), "text/html"))
        self.assertIn(expected_text, got)
        self.assertEqual([asked for _method, asked, _headers in self.site.asked], [url])
        self.site.asked.clear()

    def test_static_html_takes_the_existing_fetch_path(self):
        self.assert_plain_fetch("/article.html", "article.html", "Version 4.2 adds longer clips")

    def test_short_static_article_with_analytics_uses_one_read(self):
        self.assert_plain_fetch("/short.html", "short.html", "Exports now support captions.")

    def test_js_shell_without_a_browser_is_labeled_not_rendered(self):
        with mock.patch.object(jsrender, "_playwright", return_value=None):
            got = localmodel.fetch_page(self.site.url("/shell.html"), self.site.opener, render_opener=self.site.opener)
        self.assertTrue(got.startswith("[Not rendered: this page draws its text with JavaScript, and no browser is installed here."), got)
        self.assertTrue(got.endswith("\n\nClip specs"), "the text before rendering follows the label")

    def test_sign_in_page_uses_the_existing_fetch_path(self):
        self.assert_plain_fetch("/signin.html", "signin.html", "Sign in")
        self.assert_plain_fetch("/login", "login.html", "Log in")

    def test_private_addresses_are_still_not_opened(self):
        self.assertTrue(localmodel.fetch_page("http://169.254.169.254/latest", self.site.opener).startswith("Not opened"))
        self.assertEqual(self.site.asked, [])


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class SandboxPolicy(unittest.TestCase):
    """The sandbox's only way out (`Sandbox.serve`), with the real fetcher."""

    def setUp(self):
        self.site = Site()
        self.addCleanup(self.site.close)
        Handler.seen = []

    def box(self, **limits):
        self.clock = Clock()
        return jsrender.Sandbox(jsrender.Limits(**limits), opener=self.site.opener, clock=self.clock)

    def test_sandbox_egress_public_gets_only(self):
        box = self.box()
        for url in ("http://169.254.169.254/latest/meta-data/", "http://127.0.0.1:8080/admin", "http://localhost/", "file:///etc/passwd",
                    "http://grafana.home/", "http://10.0" + ".0.5/"):
            self.assertIsNone(box.serve("GET", url), url)
        self.assertIsNone(box.serve("POST", self.site.url("/collect")))
        self.assertEqual(self.site.asked, [], "nothing refused was fetched")
        self.assertEqual([why for _url, why in box.refused], ["egress"] * 6 + ["method"])
        got = box.serve("GET", self.site.url("/data.json"))
        self.assertEqual(got["status"], 200)
        self.assertIn(b"10 seconds at 1080p", got["body"])
        self.assertEqual([m for m, _p, _h in Handler.seen], ["GET"], "the POST never reached the site")

    def test_sandbox_is_cookie_free(self):
        box = self.box()
        got = box.serve("GET", self.site.url("/data.json"))
        self.assertNotIn("set-cookie", {k.lower() for k in got["headers"]}, "a Set-Cookie never reaches the browser")
        self.assertEqual(set(got["headers"]), {"content-type"} | ({"cache-control"} & set(got["headers"])))
        sent = {k.lower() for k in Handler.seen[0][2]}
        self.assertNotIn("cookie", sent)
        self.assertNotIn("authorization", sent)

    def test_no_redirect_fetcher_exposes_checked_redirect_locations(self):
        box = self.box()
        got = box.serve("GET", self.site.url("/to-private"))
        self.assertEqual((got["status"], got["headers"]["location"]), (302, "http://169.254.169.254/latest/meta-data/"),
                         "the fetcher returns the 302 without following it")
        self.assertIsNone(box.serve("GET", got["headers"]["location"]), "and the address it points to is checked like any other")
        moved = box.serve("GET", self.site.url("/moved"))
        self.assertEqual((moved["status"], moved["headers"]["location"]), (302, self.site.url("/article.html")), "relative, made absolute")
        self.assertEqual([p for _m, p, _h in Handler.seen], ["/to-private", "/moved"])

    def test_sandbox_error_statuses_reach_the_browser_as_they_are(self):
        box = self.box()
        got = box.serve("GET", self.site.url("/missing.js"))
        self.assertEqual(got["status"], 404)

    def test_sandbox_time_limit(self):
        box = self.box(seconds=5)
        self.assertIsNotNone(box.serve("GET", self.site.url("/data.json")))
        self.clock.now += 5
        self.assertIsNone(box.serve("GET", self.site.url("/data.json")))
        self.assertEqual(box.refused[-1][1], "time")
        self.assertEqual(len(Handler.seen), 1, "nothing is fetched after the deadline")

    def test_sandbox_refuses_response_that_arrives_after_deadline(self):
        box = self.box(seconds=0.5)
        timeouts = []

        def late_response(request, timeout):
            timeouts.append(timeout)
            response = self.site.opener(request, timeout=timeout)
            self.clock.now += 0.5
            return response

        box.opener = late_response
        url = self.site.url("/data.json")
        self.assertIsNone(box.serve("GET", url))
        self.assertEqual(box.refused, [(url, "time")])
        self.assertEqual(timeouts, [0.5])

    def test_sandbox_size_limits(self):
        box = self.box(bytes=100_000)
        self.assertIsNone(box.serve("GET", self.site.url("/heavy.js")), "a response past the byte budget is refused whole")
        self.assertEqual(box.refused[-1][1], "size")
        self.assertIsNone(box.serve("GET", self.site.url("/data.json")), "and the budget is spent")
        box = self.box(requests=2)
        self.assertIsNotNone(box.serve("GET", self.site.url("/data.json")))
        self.assertIsNotNone(box.serve("GET", self.site.url("/data.json")))
        self.assertIsNone(box.serve("GET", self.site.url("/data.json")))
        self.assertEqual(box.refused[-1][1], "size")

    def test_truncated_response_charges_partial_bytes(self):
        box = self.box(bytes=20)
        self.assertIsNone(box.serve("GET", self.site.url("/truncated")))
        self.assertEqual(box.used, 7)
        self.assertIsNone(box.serve("GET", self.site.url("/data.json")))
        self.assertEqual(box.refused[-1][1], "size")

    def test_sandbox_unreachable_is_refused(self):
        box = self.box()
        self.assertIsNone(box.serve("GET", "https://elsewhere.example/"))
        self.assertEqual(box.refused, [("https://elsewhere.example/", "unreachable")])


@unittest.skipUnless(jsrender.available(), "Playwright is not installed here (shell/ensure-media.sh installs it)")
class RealBrowser(unittest.TestCase):
    """A real headless Chromium through the sandbox, on the local fixtures."""

    def setUp(self):
        self.site = Site()
        self.addCleanup(self.site.close)
        Handler.seen = []

    def test_js_shell_renders_its_text_in_a_real_browser(self):
        labeled = localmodel.fetch_page(self.site.url("/shell.html"), self.site.opener, render_opener=self.site.opener)
        self.assertTrue(labeled.startswith("[Rendered: "), labeled)
        self.assertIn("no cookies, public addresses only", labeled)
        self.assertIn("Clips run up to 10 seconds at 1080p and 30 frames a second.", labeled)

    def test_sandbox_egress_in_a_real_browser(self):
        got = jsrender.render(self.site.url("/shell.html"), jsrender.Limits(seconds=20), opener=self.site.opener)
        self.assertIn("metadata refused, loopback refused, post refused, websocket refused", got.text)
        fetched = got.sandbox.fetched
        self.assertFalse([u for u in fetched if "169.254" in u or "127.0.0.1" in u or "socket.example" in u], fetched)
        self.assertNotIn("POST", [m for m, _p, _h in Handler.seen])
        refused = dict((url, why) for url, why in got.sandbox.refused)
        self.assertEqual(refused.get("http://169.254.169.254/latest/meta-data/"), "egress")
        self.assertEqual(refused.get("http://127.0.0.1:8080/admin"), "egress")
        self.assertEqual(refused.get(self.site.url("/collect")), "method")
        self.assertFalse([h for _m, _p, h in Handler.seen if "Cookie" in h or "cookie" in h], "no cookie ever goes out, even one the page set")

    def test_sign_in_page_a_shell_sends_the_browser_to_is_not_rendered(self):
        got = localmodel.fetch_page(self.site.url("/gated.html"), self.site.opener, render_opener=self.site.opener)
        self.assertTrue(got.startswith("[Not rendered: this page draws its text with JavaScript, "
                                       "and the page turned out to be a sign-in page."), got)
        self.assertTrue(got.endswith("\n\nDashboard"), got)

    def test_sandbox_time_limit_in_a_real_browser(self):
        started = time.monotonic()
        got = jsrender.render(self.site.url("/busy.html"), jsrender.Limits(seconds=3), opener=self.site.opener)
        self.assertLess(time.monotonic() - started, 15, "a page that never finishes ends near its deadline")
        self.assertEqual(got.text, "")
        self.assertEqual(got.why_not, "it took longer than its time limit")

    def test_http_redirect_is_checked_before_chromium_receives_it(self):
        got = jsrender.render(self.site.url("/to-shell"), opener=self.site.opener)
        self.assertIn("Clips run up to 10 seconds", got.text)
        self.assertEqual([path for _method, path, _headers in Handler.seen][:2], ["/to-shell", "/shell.html"])
        got = jsrender.render(self.site.url("/to-private"), opener=self.site.opener)
        self.assertIn(("http://169.254.169.254/latest/meta-data/", "egress"), got.sandbox.refused)

    def test_redirected_title_and_form_sign_in_is_not_executed(self):
        got = jsrender.render(self.site.url("/to-identity"), opener=self.site.opener)
        self.assertEqual(got.why_not, "the page turned out to be a sign-in page")
        self.assertEqual([path for _method, path, _headers in Handler.seen], ["/to-identity", "/identity.html"])

    def test_publisher_csp_blocks_the_shell_script(self):
        got = jsrender.render(self.site.url("/csp"), opener=self.site.opener)
        self.assertEqual(got.why_not, "the page drew no text")
        self.assertNotIn("/app.js", [path for _method, path, _headers in Handler.seen])

    def test_slow_trickle_stops_at_render_deadline(self):
        started = time.monotonic()
        got = jsrender.render(self.site.url("/slow"), jsrender.Limits(seconds=2), opener=self.site.opener)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(got.why_not, "it took longer than its time limit")
        self.assertIn("/slow", [path for _method, path, _headers in Handler.seen])

    def test_browser_launch_requires_process_sandbox(self):
        from playwright.sync_api import BrowserType

        launch = BrowserType.launch

        def check_launch(chromium, **options):
            if options.get("chromium_sandbox") is not True:
                raise AssertionError("Chromium process sandbox was not requested")
            return launch(chromium, **options)

        with mock.patch.object(BrowserType, "launch", check_launch):
            got = jsrender.render(self.site.url("/shell.html"), opener=self.site.opener)
        self.assertTrue(got.ok, got.why_not)

    def test_non_timeout_settle_error_prevents_rendered_output(self):
        from playwright.sync_api import Error, Page

        def failed_settle(*args, **kwargs):
            raise Error("fixture browser wait failed")

        with mock.patch.object(Page, "wait_for_load_state", failed_settle):
            got = jsrender.render(self.site.url("/shell.html"), opener=self.site.opener)
        self.assertEqual(got.why_not, "the browser failed (Error)")

    def test_sandbox_size_limit_in_a_real_browser(self):
        got = jsrender.render(self.site.url("/heavy.html"), jsrender.Limits(seconds=20, bytes=100_000), opener=self.site.opener)
        self.assertNotIn("heavy loaded", got.text)
        self.assertIn((self.site.url("/heavy.js"), "size"), got.sandbox.refused)
        cut = jsrender.render(self.site.url("/shell.html"), jsrender.Limits(seconds=20, chars=20), opener=self.site.opener)
        self.assertEqual(len(cut.text), 20)


if __name__ == "__main__":
    unittest.main()
