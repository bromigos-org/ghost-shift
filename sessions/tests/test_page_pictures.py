"""Pictures on a page (docs/pages.md, "Pictures"): a run puts
the pictures it made on its own page, each a file in company storage with a
caption, never a link outside. The save checks each new picture against the
store's record of it: this company's, recorded, an image, within the size
cap, and recorded by the page's own run. Whoever opens the page sees each
picture with its caption and its stored file's id, served read-only by the
store's `renders/<id>`. The shape tests need no database; the rest needs a
Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import dataclasses
import http.server
import os
import struct
import sys
import tempfile
import threading
import unittest
import zlib
from types import SimpleNamespace
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import objstore  # noqa: E402
import pages as P  # noqa: E402
import test_pages as TP  # noqa: E402
import test_sessions as T  # noqa: E402
from test_pages import READ  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, fleet_event  # noqa: E402
# The agent-media bucket as the repository's store tests already stand it in (GET only: any other verb is refused by
# BaseHTTPRequestHandler with 501; an unknown key is 404, as the bucket answers), so the renders route reads real bytes.
from test_slice2b import FakeS3  # noqa: E402

# A run's render: a real 1 by 1 PNG (one blue pixel), so the bytes the store serves are also a picture a browser opens.
RENDER_BYTES = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
                b"\x00\x00\x00\x0cIDATx\xdac\xd0\x9a\xfb\x01\x00\x02\xac\x01\xb8\x1er,\xbf\x00\x00\x00\x00IEND\xaeB`\x82")

PICTURES = [
    {"picture": "bromigos/940-1/render.png", "caption": "The settings page, after", "detail": "1440 by 900, dark theme"},
    {"picture": "bromigos/940-1/chart.webp", "caption": "Runs by hour"},
]
WIDGET = {"id": "made", "kind": "picture", "title": "What this run made", "size": "wide", "hint": "Pictures from this run", "options": {"items": PICTURES}}


def same(text: str) -> str:
    return text


def decode_png(data: bytes) -> tuple[int, int]:
    """Decodes a PNG far enough to refuse what a browser refuses (signature, chunk lengths and CRCs, IHDR first,
    IDAT inflating to exactly the rows IHDR declares, IEND last; www.w3.org/TR/png/ sections 5 and 11) and returns
    (width, height). Only non-interlaced 8-bit greyscale, RGB and RGBA, which is all a fixture needs."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG signature")
    at, chunks = 8, []
    while at < len(data):
        if at + 12 > len(data):
            raise ValueError("truncated chunk")
        (length,), kind = struct.unpack(">I", data[at:at + 4]), data[at + 4:at + 8]
        body, end = data[at + 8:at + 8 + length], at + 12 + length
        if end > len(data) or struct.unpack(">I", data[end - 4:end])[0] != zlib.crc32(kind + body):
            raise ValueError(f"bad chunk {kind!r}")
        chunks.append((kind, body))
        at = end
    if not chunks or chunks[0][0] != b"IHDR" or chunks[-1] != (b"IEND", b""):
        raise ValueError("IHDR must come first and IEND last")
    width, height, depth, colour, compression, filtering, interlace = struct.unpack(">IIBBBBB", chunks[0][1])
    channels = {0: 1, 2: 3, 6: 4}.get(colour)
    if not (width and height and depth == 8 and channels and compression == filtering == interlace == 0):
        raise ValueError("header not supported")
    pixels = zlib.decompress(b"".join(body for kind, body in chunks if kind == b"IDAT"))
    stride = width * channels + 1
    if len(pixels) != height * stride or any(pixels[row * stride] > 4 for row in range(height)):
        raise ValueError("pixel rows do not match the header")
    return width, height


class Shape(unittest.TestCase):
    def test_the_render_fixture_decodes_as_a_png(self):
        # The delivery test checks these exact bytes come back; they are also a picture a browser can open.
        self.assertEqual(decode_png(RENDER_BYTES), (1, 1))

    def test_a_captioned_picture_is_a_widget_kind(self):
        # The regression: before pictures existed, this declaration was refused as `widget_kind_not_known`.
        widget = P.check_widget(WIDGET, same)
        self.assertEqual((widget["kind"], widget["options"]["items"]), ("picture", PICTURES))
        declaration = P.check_declaration({"schema": 1, "title": "This run's renders", "widgets": [WIDGET]}, same)
        self.assertEqual(declaration["widgets"][0]["options"]["items"], PICTURES)

    def test_what_a_picture_refuses(self):
        one = PICTURES[0]
        for item, reason in (({**one, "picture": "https://storage.example.com/a.png"}, "widget_made_picture_not_a_stored_file"),
                             ({**one, "picture": "bromigos/940-1/a.gif"}, "widget_made_picture_not_a_stored_file"),
                             ({**one, "picture": "bromigos/940-1/a.svg"}, "widget_made_picture_not_a_stored_file"),
                             ({**one, "picture": "bromigos/940-1/a.mp4"}, "widget_made_picture_not_a_stored_file"),
                             ({**one, "picture": "/etc/passwd.png"}, "widget_made_picture_not_a_stored_file"),
                             ({**one, "picture": 7}, "widget_made_picture_not_a_stored_file"),
                             ({**one, "link": "https://example.com"}, "widget_made_picture_not_valid"),
                             ({k: v for k, v in one.items() if k != "caption"}, "widget_made_picture_caption")):
            with self.subTest(item=item), self.assertRaises(P.Invalid) as caught:
                P.check_widget({**WIDGET, "options": {"items": [item]}}, same)
            self.assertTrue(caught.exception.reason.startswith(reason), (caught.exception.reason, reason))
        for items in ([], [one] * (P.MAX_PICTURES + 1), None, "bromigos/940-1/render.png"):
            with self.subTest(items=items), self.assertRaises(P.Invalid) as caught:
                P.check_widget({**WIDGET, "options": {"items": items}}, same)
            self.assertEqual(caught.exception.reason, "widget_made_items_not_valid")
        with self.assertRaises(P.Invalid) as caught:
            P.check_widget({**WIDGET, "source": {"name": "admin.x"}}, same)
        self.assertEqual(caught.exception.reason, "widget_made_takes_no_source")


def artifact(n: int, anchor: str, issue: int, key: str, name: str, size: int) -> dict:
    return fleet_event(type_="artifact.recorded", key=f"{issue}/{n}", anchor=anchor, **{"class": "work"},
                       payload={"repo": "app", "issue": issue, "bucket": "agent-media", "key": key, "name": name, "kind": "render",
                                "bytes": size, "sha256": "e" * 64})


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Live(T.DatabaseCase):
    send, writer_call = TP.PagesTest.send, TP.PagesTest.writer_call

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bromigos = cls.config.tenants["bromigos"]
        # Company storage, read through the store's read-only bucket user (objstore.Bucket.get), as the renders route reads it.
        cls.s3 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeS3)
        cls.addClassCleanup(cls.s3.server_close)
        threading.Thread(target=cls.s3.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.s3.shutdown)
        for name in ("media_access", "media_secret"):
            with open(os.path.join(cls.dir.name, name), "w") as handle:
                handle.write(name * 4)
        media = objstore.Bucket(f"http://127.0.0.1:{cls.s3.server_address[1]}", "agent-media", "us-east-1", os.path.join(cls.dir.name, "media_access"),
                                os.path.join(cls.dir.name, "media_secret"), timeout=5)
        cls.config = dataclasses.replace(cls.config, media=media)
        for holder in (cls.store, cls.reader, cls.service, cls.writer):
            holder.config = cls.config
        render_path = "/agent-media/bromigos/940-1/render.png"
        FakeS3.objects[render_path] = RENDER_BYTES
        cls.addClassCleanup(FakeS3.objects.pop, render_path, None)
        # The page's own run (its session, github:42#9401) and another run's (github:42#9402).
        own, other = "github:42#9401", "github:42#9402"
        events = [fleet_event(key="9401/1", anchor=own), fleet_event(key="9402/1", anchor=other),
                  artifact(2, own, 9401, "bromigos/940-1/render.png", "render.png", 200_000),
                  artifact(3, own, 9401, "bromigos/940-1/chart.webp", "chart.webp", 90_000),
                  artifact(4, own, 9401, "bromigos/940-1/huge.png", "huge.png", P.MAX_PICTURE_BYTES + 1),
                  artifact(6, other, 9402, "bromigos/941-1/theirs.png", "theirs.png", 50_000),
                  # The same session, but another run (939) and another attempt of this run (940-2): not the run writing the page.
                  artifact(7, own, 9401, "bromigos/939-1/earlier.png", "earlier.png", 50_000),
                  artifact(8, own, 9401, "bromigos/940-2/retry.png", "retry.png", 50_000)]
        status, answer = cls.post(cls, events)
        assert status == 200, answer
        cls.ids = {e["payload"]["key"]: r.get("artifact_id") for e, r in zip(events, answer["receipts"]) if e["type"] == "artifact.recorded"}
        assert all(cls.ids.values()), answer
        cls.own = own

    def ghost_save(self, n, name, items, anchor=None):
        body = {**TP.page_body(n, name=name, title="This run's renders", widgets=[{**WIDGET, "options": {"items": items}}]), "by": "ghost"}
        return self.writer_call("/v1/ghost/page", body, anchor=anchor or self.own, run="940.1", as_="ghost")

    def test_a_member_sees_the_captioned_pictures_of_the_pages_own_run(self):
        status, made = self.ghost_save(1, "renders", PICTURES)
        self.assertEqual(status, 200, made)
        status, page = self.send("GET", f"/v1/t/bromigos/pages/{made['page_id']}/live", sub=MEMBER, scp=READ)
        self.assertEqual(status, 200, page)
        reading = page["widgets"][0]["reading"]
        self.assertEqual(reading["state"], "ok", reading)
        shown = reading["data"]["pictures"]
        self.assertEqual([(p["picture"], p["caption"], p.get("detail"), p["picture_id"]) for p in shown],
                         [("bromigos/940-1/render.png", "The settings page, after", "1440 by 900, dark theme", self.ids["bromigos/940-1/render.png"]),
                          ("bromigos/940-1/chart.webp", "Runs by hour", None, self.ids["bromigos/940-1/chart.webp"])])
        # The page viewer opens it through the store's renders route: the stored bytes, read from company storage with a GET.
        FakeS3.seen.clear()
        served = self.reader.handle("GET", f"/v1/t/bromigos/renders/{shown[0]['picture_id']}",
                                    {"authorization": f"Bearer {KEYS.token(sub=MEMBER, scp=READ)}"}, "192.0.2.4", b"")
        self.assertIsInstance(served, S.Download, served)
        try:
            self.assertEqual((served.status, served.headers["Content-Type"], b"".join(served.chunks)), (200, "image/png", RENDER_BYTES))
        finally:
            served.close()
        self.assertEqual([path for path, _auth, _range in FakeS3.seen], ["/agent-media/bromigos/940-1/render.png"])
        # A person's edit of the run's page keeps its pictures: what the page already held is not checked again.
        status, edited = self.send("POST", "/v1/t/bromigos/pages",
                                   {**TP.page_body(2, name="renders", title="This run's renders, reviewed", widgets=[WIDGET]),
                                    "page": made["page_id"], "base": made["version"]})
        self.assertEqual((status, edited.get("version")), (200, 2), edited)

    def test_what_the_save_refuses(self):
        good = PICTURES[0]
        for n, (key, reason) in enumerate((("bromigos/940-1/never.png", "widget_made_picture_not_recorded"),
                                           ("example-co/1-1/x.png", "widget_made_picture_of_another_company"),
                                           ("bromigos/941-1/theirs.png", "widget_made_picture_not_from_this_pages_run"),
                                           ("bromigos/939-1/earlier.png", "widget_made_picture_not_from_this_pages_run"),
                                           ("bromigos/940-2/retry.png", "widget_made_picture_not_from_this_pages_run"),
                                           ("bromigos/940-1/huge.png", "widget_made_picture_too_large")), 10):
            with self.subTest(key=key):
                status, answer = self.ghost_save(n, f"refused-{n}", [good, {"picture": key, "caption": "One more"}])
                self.assertEqual((status, answer["error"]["message"]), (400, reason), answer)
        # A person's page has no run of its own: a picture it adds is not its run's.
        status, answer = self.send("POST", "/v1/t/bromigos/pages", TP.page_body(20, name="persons", widgets=[WIDGET]))
        self.assertEqual((status, answer["error"]["message"]), (400, "widget_made_picture_not_from_this_pages_run"), answer)


class ServerCleanup(unittest.TestCase):
    def check_server_cleanup(self, fail_setup):
        class Probe(Live):
            __unittest_skip__ = False

            @classmethod
            def setUpClass(cls):
                try:
                    super().setUpClass()
                except FileNotFoundError:
                    if fail_setup:
                        raise

            def runTest(self):
                pass

        # Replace only the database fixture. The missing directory interrupts
        # picture setup at its first file write, after the real server starts.
        with tempfile.TemporaryDirectory() as directory:
            Probe.dir = SimpleNamespace(name=os.path.join(directory, "missing"))
            Probe.config = SimpleNamespace(tenants={"bromigos": object()})
            with (patch.object(T.DatabaseCase, "setUpClass"),
                  patch.object(T.DatabaseCase, "tearDownClass"),
                  patch.object(threading.Thread, "start", autospec=True, side_effect=threading.Thread.start) as start):
                result = unittest.TestResult()
                unittest.TestSuite([Probe()]).run(result)
            server = Probe.s3
            thread, = start.call_args.args
            try:
                if fail_setup:
                    self.assertEqual(result.testsRun, 0)
                    error, = result.errors
                    self.assertIn("FileNotFoundError", error[1])
                else:
                    self.assertEqual(result.testsRun, 1)
                    self.assertTrue(result.wasSuccessful(), result.errors)
                thread.join(timeout=1)
                self.assertFalse(thread.is_alive(), "serving thread still running")
                self.assertEqual(server.socket.fileno(), -1, "listening socket still open")
            finally:
                if thread.is_alive():
                    server.shutdown()
                    thread.join()
                server.server_close()

    def test_server_closes_after_run(self):
        self.check_server_cleanup(fail_setup=False)

    def test_server_closes_after_setup_failure(self):
        self.check_server_cleanup(fail_setup=True)


if __name__ == "__main__":
    unittest.main()
