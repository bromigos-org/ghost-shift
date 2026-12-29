"""A page that redirects to a sign-in address is read as a sign-in page
(scripts/agentlib/localmodel.py `fetch_page`).

The first fetch may follow redirects (urllib's own opener does). The page is
classified by the address it landed on, not the one the model asked for, so a
redirect to `/account/login` that serves shell-like HTML comes back as plain
parsed text, read mode `sign_in`, and the renderer is never asked.

The server is a real HTTP server on 127.0.0.1; the opener is urllib's real
redirect-following opener, with only the made-up public host name rewritten
to the local server, so the landed address is what urllib itself reports
(`response.geturl()`). Nothing leaves the machine.

    python3 -m unittest discover -s tests -p test_redirected_sign_in.py -v
"""

import http.server
import os
import sys
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import jsrender, localmodel  # noqa: E402

# Shell-like HTML: a script and an empty mount point, no password field and
# no sign-in title, so only the address can say it is a sign-in page.
SHELL_HTML = (b"<!doctype html><html><head><title>Portal</title><script src='/app.js'></script></head>"
              b"<body><noscript>Please enable JavaScript.</noscript><div id='root'></div>"
              b"<p>Account portal</p></body></html>")


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):  # noqa: N802 - http.server's name
        path = urllib.parse.urlsplit(self.path).path
        if path == "/dashboard":
            self.send_response(302)
            self.send_header("Location", "/account/login?next=%2Fdashboard")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path in ("/account/login", "/app"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(SHELL_HTML)))
            self.end_headers()
            self.wfile.write(SHELL_HTML)
            return
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()


class RedirectedSignIn(unittest.TestCase):
    HOST = "portal.example"

    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.pages = []

    def opener(self, request, timeout=0):
        """urllib's own opener (it follows redirects), reaching the local
        server for the public name used in the test."""
        parts = urllib.parse.urlsplit(request.full_url)
        if parts.hostname != self.HOST:
            raise urllib.error.URLError("no route to host in this test")
        local = self.base + parts.path + (f"?{parts.query}" if parts.query else "")
        return urllib.request.urlopen(urllib.request.Request(local, headers=dict(request.header_items())), timeout=timeout)

    def fetch(self, path):
        return localmodel.fetch_page(f"https://{self.HOST}{path}", self.opener, pages=self.pages, render_opener=self.opener)

    def test_redirect_to_a_sign_in_address_is_plain_text_and_never_rendered(self):
        with mock.patch.object(jsrender, "render", side_effect=AssertionError("a browser was asked for")) as render:
            got = self.fetch("/dashboard")
        render.assert_not_called()
        # The page's own words, parsed: its title and its paragraph, with the
        # script, the noscript notice and the markup left out.
        self.assertEqual(got, "Portal\nAccount portal")
        self.assertNotIn("Not rendered", got)
        self.assertEqual(self.pages, [{"mode": "sign_in", "why": ""}])

    def test_the_same_shell_without_a_redirect_still_goes_to_the_renderer(self):
        refused = jsrender.Rendered(why_not="no browser here")
        with mock.patch.object(jsrender, "render", return_value=refused) as render:
            got = self.fetch("/app")
        render.assert_called_once_with(f"https://{self.HOST}/app", opener=self.opener)
        self.assertTrue(got.startswith("[Not rendered"))
        self.assertEqual([p["mode"] for p in self.pages], ["not_rendered"])


if __name__ == "__main__":
    unittest.main()
