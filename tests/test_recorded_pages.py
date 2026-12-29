"""Recorded JavaScript-rendered pages, replayed through the web tool
(localmodel.fetch_page, agentlib/jsrender.py; docs/schedules.md "When a page
is rendered").

A recording is a HAR 1.2 file in tests/web_tool/fixtures/, written by
Playwright's own recorder (`browser.new_context(record_har_path=...,
record_har_content="embed")`), so a page recorded from a provider drops in
beside the minimal one here. The loader reads the fields Playwright 1.66.1
wrote in tests/web_tool/fixtures/model-catalog.har (recorded 2026-12-23, see
the README there): request method and url, response status, headers and
content (text, base64 when `encoding` says so), and `_resourceType` to find
the page itself. `Replay` serves its entries from a real
HTTP server on 127.0.0.1, reached through the real no-redirect fetcher
(`jsrender._no_redirects`, urllib) under the recorded public names, so the
sandbox's checks see public addresses and nothing leaves the machine. What the
recording does not hold is never served: a recording cannot say what the site
would answer, so an unrecorded address or method fails as an unreachable one.

The browser test runs where Playwright and its Chromium are installed
(shell/ensure-media.sh) and is skipped otherwise; the rest need no browser.

    python3 -m unittest discover -s tests -p test_recorded_pages.py -v
"""

import base64
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

from agentlib import jsrender, localmodel  # noqa: E402

FIXTURES = os.path.join(HERE, "web_tool", "fixtures")
CATALOG = os.path.join(FIXTURES, "model-catalog.har")
# Headers that describe the bytes on the wire, not the decoded body a HAR keeps.
WIRE_HEADERS = {"content-length", "content-encoding", "transfer-encoding", "connection"}


class Recording:
    """A HAR 1.2 file's entries: (method, url) -> (status, [(header, value)], body).
    `entry` is the page's own address: the first entry Playwright marks
    `_resourceType: document`, else the first entry (a HAR's `pages[].title`
    is the document's title, not its address). Refuses what it cannot replay
    honestly: another version, no entries, a non-public address, a duplicate
    request, and a cookie (recordings are kept free of them)."""

    def __init__(self, path: str):
        with open(path, encoding="utf-8") as handle:
            log = json.load(handle)["log"]
        if log.get("version") != "1.2":
            raise ValueError(f"{path}: HAR version {log.get('version')!r}, not 1.2")
        self.responses: dict = {}
        for item in log.get("entries") or []:
            method, url = item["request"]["method"].upper(), item["request"]["url"]
            if not localmodel.public_url(url):
                raise ValueError(f"{path}: {url} is not a public address")
            if (method, url) in self.responses:
                raise ValueError(f"{path}: {method} {url} is recorded twice")
            response = item["response"]
            if item["request"].get("cookies") or response.get("cookies") or any(
                    h["name"].lower() in ("cookie", "set-cookie") for h in item["request"].get("headers", []) + response.get("headers", [])):
                raise ValueError(f"{path}: {method} {url} carries a cookie")
            content = response.get("content") or {}
            text = content.get("text") or ""
            body = base64.b64decode(text) if content.get("encoding") == "base64" else text.encode("utf-8")
            headers = [(h["name"], h["value"]) for h in response.get("headers") or [] if h["name"].lower() not in WIRE_HEADERS]
            self.responses[(method, url)] = (int(response["status"]), headers, body)
        if not self.responses:
            raise ValueError(f"{path}: no entries")
        entries = log["entries"]
        document = next((item for item in entries if item.get("_resourceType") == "document"), entries[0])
        self.entry = document["request"]["url"]
        if ("GET", self.entry) not in self.responses:
            raise ValueError(f"{path}: the page {self.entry} is not a recorded GET")

    def body(self, url: str) -> bytes:
        return self.responses[("GET", url)][2]


class Replay:
    """The recording as its site served it, and an opener for its public names."""

    def __init__(self, recording: Recording):
        self.recording = recording
        self.hosts = {urllib.parse.urlsplit(url).hostname for _method, url in recording.responses}
        self.asked: list = []
        replay = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _serve(self, head: bool):
                status, headers, body = replay.recording.responses[(self.command, self.headers["X-Recorded-Url"])]
                self.send_response(status)
                for name, value in headers:
                    self.send_header(name, value)
                # A live site may set a cookie on any answer; recordings carry
                # none (Recording refuses them), so the replay adds one to show
                # the sandbox never hands it on (jsrender.Sandbox.PASSED_HEADERS).
                self.send_header("Set-Cookie", "visit=1; Path=/")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if not head:
                    self.wfile.write(body)

            def do_GET(self):  # noqa: N802 - http.server's name
                self._serve(head=False)

            def do_HEAD(self):  # noqa: N802 - http.server's name
                self._serve(head=True)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def opener(self, request, timeout=0):
        url, method = request.full_url, request.get_method()
        self.asked.append((method, url))
        # Only the exact (method, url) pairs the recording holds. A HAR keeps each
        # request it saw as its own entry (HAR 1.2, "entries", one per request:
        # http://www.softwareishard.com/blog/har-12-spec/#entries, read 2026-12-25),
        # so a HEAD the site was never asked is not something the recording can
        # answer for, even where the GET was recorded.
        if (method, url) not in self.recording.responses:
            raise urllib.error.URLError(f"{method} {url} is not in the recording")
        headers = dict(request.header_items())
        headers["X-Recorded-Url"] = url
        return jsrender._no_redirects(urllib.request.Request(self.base + "/", method=method, headers=headers), timeout=timeout)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class RecordedPages(unittest.TestCase):
    def setUp(self):
        self.recording = Recording(CATALOG)
        self.replay = Replay(self.recording)
        self.addCleanup(self.replay.close)
        self.url = self.recording.entry

    def test_a_page_stored_as_base64_reads_the_same_through_fetch_page(self):
        # Playwright stores a body that is not text as base64 with
        # `encoding: "base64"`, and keeps the wire headers it saw (here a
        # gzip Content-Encoding over a body it already decoded). The web tool
        # must read such a recording of the page exactly as it reads the same
        # page stored as text: the same label, the same text, one read.
        with open(CATALOG, encoding="utf-8") as handle:
            har = json.load(handle)
        entry = next(item for item in har["log"]["entries"] if item["request"]["url"] == self.url)
        raw = entry["response"]["content"]["text"].encode("utf-8")
        entry["response"]["content"].update(text=base64.b64encode(raw).decode("ascii"), encoding="base64")
        entry["response"]["headers"].append({"name": "Content-Encoding", "value": "gzip"})
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "base64.har")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(har, handle)
            replay = Replay(Recording(path))
        self.addCleanup(replay.close)
        with mock.patch.object(jsrender, "_playwright", return_value=None):
            plain = localmodel.fetch_page(self.url, self.replay.opener, render_opener=self.replay.opener, pages=[])
            stored = localmodel.fetch_page(self.url, replay.opener, render_opener=replay.opener, pages=[])
        self.assertEqual(stored, plain)
        self.assertTrue(stored.endswith("\n\nModel catalog"), stored)
        self.assertEqual(replay.asked, [("GET", self.url)])

    def test_its_page_draws_its_text_with_javascript(self):
        page = self.recording.body(self.url)
        before = localmodel.page_text(page, "text/html")
        self.assertEqual(jsrender.kind(self.url, page.decode("utf-8"), before), jsrender.SHELL)
        self.assertNotIn("Orbit Large", before, "the catalog's text is only drawn by its script")
        self.assertIn("Orbit Large", self.recording.body("http://models.provider.example/api/models.json").decode("utf-8"))

    def test_fetch_page_without_a_browser_labels_it_not_rendered(self):
        pages: list = []
        with mock.patch.object(jsrender, "_playwright", return_value=None):
            got = localmodel.fetch_page(self.url, self.replay.opener, render_opener=self.replay.opener, pages=pages)
        self.assertTrue(got.startswith(localmodel.NOT_RENDERED.format(why="no browser is installed here")), got)
        self.assertTrue(got.endswith("\n\nModel catalog"), "the text before rendering follows the label")
        self.assertEqual(pages, [{"mode": "not_rendered", "why": "no browser is installed here"}])
        self.assertEqual(self.replay.asked, [("GET", self.url)], "one read of the page, no subresource without a browser")

    def test_the_sandbox_serves_what_was_recorded_and_refuses_the_rest(self):
        box = jsrender.Sandbox(opener=self.replay.opener)
        for (_method, url), (status, _headers, body) in self.recording.responses.items():
            served = box.serve("GET", url)
            self.assertIsNotNone(served, (url, box.refused))
            self.assertEqual((served["status"], served["body"]), (status, body), url)
            self.assertNotIn("set-cookie", served["headers"], "a recorded cookie never reaches the browser")
        self.assertIsNone(box.serve("HEAD", self.url), "a HEAD the recording never saw is not served")
        self.assertIsNone(box.serve("GET", "http://models.provider.example/api/other.json"))
        self.assertIsNone(box.serve("POST", self.url))
        self.assertIsNone(box.serve("GET", "http://169.254.169.254/latest/meta-data/"))
        self.assertEqual([why for _url, why in box.refused], ["unreachable", "unreachable", "method", "egress"])
        self.assertEqual([m for m, _u in self.replay.asked if m != "GET"], ["HEAD"], "the POST and the metadata address never left the sandbox")

    @unittest.skipUnless(jsrender.available(), "Playwright is not installed here (shell/ensure-media.sh installs it)")
    def test_a_browser_renders_the_recorded_page(self):
        got = localmodel.fetch_page(self.url, self.replay.opener, render_opener=self.replay.opener)
        self.assertTrue(got.startswith("[Rendered: this page draws its text with JavaScript"), got)
        # The render runs in a forked worker, so its requests are not in this
        # process's `asked`; the catalog's text is only in the recorded data
        # the script fetches, so seeing it means the subresources were served.
        self.assertIn("Orbit Large", got)
        self.assertIn("Context window: 200000 tokens. Best for long documents.", got)


class Recordings(unittest.TestCase):
    """The loader refuses a file it could not replay honestly."""

    def load(self, change):
        with open(CATALOG, encoding="utf-8") as handle:
            har = json.load(handle)
        change(har["log"])
        path = os.path.join(self.tmp, "bad.har")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(har, handle)
        return Recording(path)

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_every_fixture_loads(self):
        names = [name for name in os.listdir(FIXTURES) if name.endswith(".har")]
        self.assertTrue(names)
        for name in names:
            Recording(os.path.join(FIXTURES, name))

    def test_refuses_bad_recordings(self):
        def private(log):
            log["entries"][1]["request"]["url"] = "http://127.0.0.1/app.js"

        def twice(log):
            log["entries"].append(log["entries"][0])

        def version(log):
            log["version"] = "1.1"

        def empty(log):
            log["entries"] = []

        def no_page(log):
            log["entries"][0]["request"]["method"] = "POST"

        def set_cookie(log):
            log["entries"][2]["response"]["headers"].append({"name": "Set-Cookie", "value": "session=1"})

        def cookie_sent(log):
            log["entries"][1]["request"]["cookies"] = [{"name": "session", "value": "1"}]

        for change in (private, twice, version, empty, no_page, set_cookie, cookie_sent):
            with self.assertRaises(ValueError, msg=change.__name__):
                self.load(change)


if __name__ == "__main__":
    unittest.main()
