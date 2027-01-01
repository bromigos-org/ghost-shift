"""VECTOR's seat signs itself in (desk/seatsso.py; docs/agent-seat-sso.md),
against a stand-in Google: the desk's Chrome answers the lab's sign-in page
itself, also when Google redirects to it, posts the broker's response to
Google's ACS, and lands on the Google Account page; it says why when the lab
refuses, when Google asks for a password (no profile), and when Google shows
a page of its own after the sign-in. Needs Playwright and its headless
Chromium (the media kit); skipped without them unless SHELL_MEDIA_E2E_REQUIRED
is set."""

from __future__ import annotations

import base64
import http.server
import os
import re
import sys
import threading
import unittest
import urllib.parse
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "desk"))

try:
    import playwright.sync_api  # noqa: F401
    HAVE = True
except ImportError:
    HAVE = False

import seatsso  # noqa: E402

SEAT = "ghost@northwind.example"


class StandInGoogle(http.server.BaseHTTPRequestHandler):
    """Google's sign-in as far as the seat sees it: the Account page, the
    identifier page, the redirect to the profile's sign-in page, the ACS."""

    mode = "sso"          # sso | password | welcome
    # The profile's sign-in page, answered only by the desk (Chrome never reaches port 9). Over http and on this
    # machine here, because the stand-in's ACS is http on 127.0.0.1: Chrome holds a form an https page posts to http
    # behind a warning, and a public page's navigation to this machine behind its local network checks. Google's ACS
    # is https and public, so neither stands in the lab's way.
    sso_base = "http://localhost:9"
    posted: list = []

    def log_message(self, *_args):
        pass

    def page(self, body: str, status: int = 200, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body.encode("utf-8"))

    def go(self, where: str, headers=()):
        self.send_response(302)
        self.send_header("Location", where)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()

    def do_GET(self):
        parts = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(parts.query))
        if parts.path == "/myaccount":
            if "sid=ok" in (self.headers.get("Cookie") or ""):
                return self.page("<title>Google Account</title><h1>Welcome</h1>")
            return self.go("/v3/signin/identifier?continue=" + urllib.parse.quote(self.base() + "/myaccount"))
        if parts.path in ("/ServiceLogin", "/v3/signin/identifier"):
            value = query.get("Email", "")
            nxt = urllib.parse.quote(query.get("continue", ""))
            return self.page(f'<title>Sign in</title><input type="email" id="identifierId" value="{value}">'
                             f'<button type="button" onclick="location.href=\'/signin/next?continue={nxt}&email=\'+encodeURIComponent('
                             f'document.getElementById(\'identifierId\').value)">Next</button>')
        if parts.path == "/signin/next":
            if self.mode == "password":
                return self.page('<title>Sign in</title><input type="password" name="Passwd"><button>Next</button>')
            request = ('<samlp:AuthnRequest xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" ID="id_1" Version="2.0" '
                       'AssertionConsumerServiceURL="https://accounts.google.com/samlrp/acs?rpid=03abc"/>')
            packer = zlib.compressobj(9, zlib.DEFLATED, -15)
            raw = packer.compress(request.encode()) + packer.flush()
            # Google's own redirect to the profile's sign-in page: the desk must catch it as a redirect's target.
            return self.go(f"{self.sso_base}/northwind/sso?" + urllib.parse.urlencode(
                {"SAMLRequest": base64.b64encode(raw).decode(), "RelayState": query.get("continue", "")}))
        if parts.path == "/welcome":
            return self.page("<title>Welcome to your new account</title><button>I understand</button>")
        return self.page("not here", 404)

    def do_POST(self):
        form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()))
        StandInGoogle.posted.append(form)
        cookie = [("Set-Cookie", "sid=ok; Path=/")]
        if self.mode == "welcome":
            return self.go("/welcome", cookie)
        return self.go(form.get("RelayState") or "/myaccount", cookie)

    def base(self) -> str:
        return f"http://{self.headers.get('Host')}"


@unittest.skipUnless(HAVE or os.environ.get("SHELL_MEDIA_E2E_REQUIRED"), "needs Playwright (the media kit)")
class SeatSignsItselfIn(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StandInGoogle)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        StandInGoogle.mode, StandInGoogle.posted = "sso", []
        self.asked = []

    def mint(self, url):
        """The broker, standing in: what the desk handed it, and a response for Google's ACS."""
        self.asked.append(url)
        relay = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query)).get("RelayState", "")
        return True, {"acs": self.base + "/acs", "saml_response": base64.b64encode(f"signed for {SEAT}".encode()).decode(), "relay_state": relay}

    def run_sign_in(self, mint=None, seconds=20, cookies=()):
        def browser(p):
            b = p.chromium.launch()
            context = b.new_context()
            if cookies:
                context.add_cookies(list(cookies))
            return b
        return seatsso.sign_in(SEAT, mint or self.mint, browser_factory=browser, google=self.base + "/ServiceLogin",
                               seat_url=self.base + "/myaccount", signed_in=re.compile(re.escape(self.base) + r"/myaccount"), seconds=seconds,
                               pattern=StandInGoogle.sso_base + "/*")

    def test_signs_itself_in_through_googles_redirect_with_no_password(self):
        result = self.run_sign_in()
        self.assertEqual((result["result"], result.get("via")), ("signed_in", "sso"), result)
        (url,) = self.asked
        self.assertTrue(url.startswith(StandInGoogle.sso_base + "/northwind/sso?SAMLRequest="), url)
        (form,) = StandInGoogle.posted
        self.assertEqual(base64.b64decode(form["SAMLResponse"]).decode(), f"signed for {SEAT}")
        self.assertEqual(form["RelayState"], self.base + "/myaccount", "Google's RelayState goes back as it came")

    def test_already_signed_in_asks_the_lab_nothing(self):
        result = self.run_sign_in(cookies=[{"name": "sid", "value": "ok", "url": self.base}])
        self.assertEqual((result["result"], result["via"]), ("signed_in", "already"), result)
        self.assertEqual(self.asked, [])

    def test_a_refusal_is_said_and_nothing_reaches_google(self):
        result = self.run_sign_in(mint=lambda url: (False, {"reason": "legacy_profile", "say": "the legacy profile"}))
        self.assertEqual((result["result"], result["reason"]), ("refused", "legacy_profile"), result)
        self.assertIn("the legacy profile", result["say"])
        self.assertEqual(StandInGoogle.posted, [])

    def test_google_asking_for_a_password_means_no_profile(self):
        StandInGoogle.mode = "password"
        result = self.run_sign_in()
        self.assertEqual(result["result"], "no_profile", result)
        self.assertEqual(self.asked, [])

    def test_a_page_of_googles_own_after_the_sign_in_is_said_not_clicked(self):
        StandInGoogle.mode = "welcome"
        result = self.run_sign_in(seconds=6)
        self.assertEqual(result["result"], "not_finished", result)
        self.assertEqual(len(self.asked), 1)

    def test_the_page_that_posts_escapes_what_it_carries(self):
        page = seatsso.autopost('https://accounts.google.com/samlrp/acs?rpid=1&x="<', "PHg+", '"><script>').decode()
        self.assertIn('action="https://accounts.google.com/samlrp/acs?rpid=1&amp;x=&quot;&lt;"', page)
        self.assertNotIn('"><script>', page)


if __name__ == "__main__":
    unittest.main()
