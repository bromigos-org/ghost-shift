"""Framed screenshots (shell/shellmedia/frame.py, docs/media.md "Framed screenshots").

The parts that check and compose need only the standard library. The ones
that draw need Playwright's Chromium and ffmpeg (to read pixels back); they
are skipped without them, and fail instead when SHELL_MEDIA_E2E_REQUIRED=1,
as in CI's image run.

    python3 -m unittest discover -s shell/tests
"""

import functools
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shellmedia import MediaError, cli, frame  # noqa: E402

REQUIRED = os.environ.get("SHELL_MEDIA_E2E_REQUIRED") == "1"


def png(width: int, height: int, colour=(255, 0, 0), split=None, declared=None) -> bytes:
    """An RGB PNG, one colour, or two halves (left `colour`, right `split`).
    `declared` lies about the size in the header."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    rows = b""
    for _y in range(height):
        row = bytes(colour) * (width // 2) + bytes(split or colour) * (width - width // 2)
        rows += b"\x00" + row
    w, h = declared or (width, height)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows))
            + chunk(b"IEND", b""))


def write(folder: str, name: str, data: bytes) -> str:
    path = os.path.join(folder, name)
    with open(path, "wb") as handle:
        handle.write(data)
    return path


def pixel(path: str, x: int, y: int) -> tuple:
    out = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", path, "-vf", f"crop=1:1:{x}:{y}", "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"],
                         capture_output=True, check=True).stdout
    return tuple(out[:3])


def near(a: tuple, b: tuple, most: int = 6) -> bool:
    return all(abs(p - q) <= most for p, q in zip(a, b))


def draws(test):
    @functools.wraps(test)
    def run(self):
        missing = "ffmpeg" if shutil.which("ffmpeg") is None else ""
        if not missing:
            try:
                import playwright  # noqa: F401
            except ImportError:
                missing = "playwright"
        if missing:
            if REQUIRED:
                self.fail(f"{missing} is missing, and SHELL_MEDIA_E2E_REQUIRED=1")
            self.skipTest(f"{missing} is not installed here")
        return test(self)
    return run


class Pictures(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="frame-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_each_kind_is_read_by_its_own_header(self):
        self.assertEqual(frame.picture_info(png(40, 30)), ("image/png", 40, 30))
        jpeg = b"\xff\xd8" + b"\xff\xe0\x00\x10" + b"JFIF\x00" + b"\x00" * 9 + b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", 30, 40) + b"\x03" + b"\x00" * 9
        self.assertEqual(frame.picture_info(jpeg), ("image/jpeg", 40, 30))
        vp8x = b"RIFF" + b"\x00" * 4 + b"WEBPVP8X" + b"\x0a\x00\x00\x00" + b"\x00" * 4 + (39).to_bytes(3, "little") + (29).to_bytes(3, "little")
        self.assertEqual(frame.picture_info(vp8x), ("image/webp", 40, 30))
        for junk in (b"", b"GIF89a" + b"\x00" * 40, b"\xff\xd8\x00\x00" + b"\x00" * 20, b"<svg/>" * 10):
            self.assertIsNone(frame.picture_info(junk))

    def test_load_refuses_what_is_not_one_picture_file(self):
        self.assertEqual(frame.load(write(self.tmp, "ok.png", png(32, 32))).width, 32)
        with self.assertRaisesRegex(MediaError, "PNG, JPEG or WebP"):
            frame.load(write(self.tmp, "x.sh", b"#!/bin/sh\necho hi\n"))
        with self.assertRaisesRegex(MediaError, "each side"):
            frame.load(write(self.tmp, "tiny.png", png(8, 8)))
        with self.assertRaisesRegex(MediaError, "each side"):
            frame.load(write(self.tmp, "huge.png", png(16, 16, declared=(9000, 16))))
        with self.assertRaisesRegex(MediaError, "larger than"):
            frame.load(write(self.tmp, "big.png", png(32, 32)), most=64)
        with self.assertRaisesRegex(MediaError, "not a regular file"):
            frame.load(self.tmp)
        fifo = os.path.join(self.tmp, "fifo")
        os.mkfifo(fifo)
        with self.assertRaisesRegex(MediaError, "not a regular file"):
            frame.load(fifo)  # opened without blocking, refused on its descriptor
        with self.assertRaises(MediaError):
            frame.load(os.path.join(self.tmp, "missing.png"))


class Compose(unittest.TestCase):
    PIC = frame.Picture(png(200, 100), "image/png", 200, 100)

    def test_the_same_spec_gives_the_same_page(self):
        spec = frame.Spec(look="ghost", window="browser", url="board.example/c/1", title="Cards say why they wait", subtitle="One line",
                          caption="Sample data", badge="Bromigos", callouts=[frame.Box(10, 10, 50, 20, "The line")], blurs=[frame.Box(120, 5, 60, 20)])
        one, size = frame.build_html(spec, self.PIC)
        two, _ = frame.build_html(frame.Spec(**vars(spec)), frame.Picture(self.PIC.data, "image/png", 200, 100))
        self.assertEqual(one, two)
        self.assertEqual(size, (1600, 1000))
        self.assertIn("Cards say why they wait", one)
        self.assertIn('<b class="num">1</b><span>The line</span>', one)
        self.assertEqual(one.count('class="blur"'), 1)

    def test_nothing_reaches_out_and_text_cannot_become_markup(self):
        spec = frame.Spec(title='<script>fetch("https://x.example")</script>', caption="<img src=//x.example/a>", url="https://evil.example/?a=<b>")
        page, _ = frame.build_html(spec, self.PIC)
        self.assertNotIn("<script>", page)
        self.assertNotIn("<img src=//", page)
        self.assertIn("default-src 'none'; img-src data:", page)
        rest = page.replace("https://x.example", "").replace("//x.example", "").replace("https://evil.example", "")
        self.assertNotIn("http", rest.replace('http-equiv', ""), "no address but the escaped text")
        self.assertEqual(page.count("src=\"data:image/png;base64,"), 1)

    def test_every_field_is_checked(self):
        bad = [
            (frame.Spec(look="neon"), "not a look"),
            (frame.Spec(window="phone"), "not a window"),
            (frame.Spec(gradient=("#000", "#fff")), "not a gradient"),
            (frame.Spec(gradient=("#000000", "red")), "not a gradient"),
            (frame.Spec(size="10x10"), "320 to 3840"),
            (frame.Spec(size="huge"), "not a size"),
            (frame.Spec(title="x" * 81), "at most 80"),
            (frame.Spec(callouts=[frame.Box(150, 50, 60, 20)]), "not inside"),
            (frame.Spec(blurs=[frame.Box(0, 0, 2, 2)]), "not inside"),
            (frame.Spec(callouts=[frame.Box(0, 0, 10, 10)] * 13), "at most 12"),
            (frame.Spec(before_blurs=[frame.Box(0, 0, 10, 10)]), "need a before picture"),
        ]
        for spec, words in bad:
            with self.assertRaisesRegex(MediaError, words, msg=repr(spec)):
                frame.build_html(spec, self.PIC)
        page, size = frame.build_html(frame.Spec(gradient=("#112233", "#445566", 400), size="story", title="Line\nbreak‮"), self.PIC)
        self.assertIn("linear-gradient(40deg,#112233,#445566)", page)
        self.assertIn("<h1>Line break</h1>", page)
        self.assertEqual(size, (1080, 1920))

    def test_parsers(self):
        self.assertEqual(frame.parse_box("1,2,30,40:Step one: open it", True), frame.Box(1, 2, 30, 40, "Step one: open it"))
        self.assertEqual(frame.parse_box("1,2,30,40", False), frame.Box(1, 2, 30, 40))
        self.assertEqual(frame.parse_gradient("#000000,#ffffff,90"), ("#000000", "#ffffff", 90))
        self.assertEqual(frame.parse_size("social"), (1200, 630))
        self.assertEqual(frame.parse_size("800x600"), (800, 600))
        for text in ("1,2,3", "a,b,c,d", ""):
            with self.assertRaises(MediaError):
                frame.parse_box(text, True)

    def test_side_by_side_labels_both(self):
        page, _ = frame.build_html(frame.Spec(before_label="Today", after_label="With cards", before_blurs=[frame.Box(0, 0, 20, 20)]), self.PIC, self.PIC)
        self.assertIn('<div class="label">Today</div>', page)
        self.assertIn('<div class="label">With cards</div>', page)
        self.assertLess(page.index("Today"), page.index("With cards"))
        self.assertIn("flex-direction:row", page)
        portrait, _ = frame.build_html(frame.Spec(size="story"), self.PIC, self.PIC)
        self.assertIn("flex-direction:column", portrait)


class Draw(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="frame-draw-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    @draws
    def test_drawn_the_same_every_time_at_the_exact_size(self):
        shot = write(self.tmp, "shot.png", png(640, 360, (255, 0, 0), split=(0, 0, 255)))
        spec = frame.Spec(look="ghost", window="none", title="A title", blurs=[frame.Box(300, 100, 40, 100)])
        one = frame.make(spec, shot, os.path.join(self.tmp, "one.png"))
        frame.make(spec, shot, os.path.join(self.tmp, "two.png"))
        with open(os.path.join(self.tmp, "one.png"), "rb") as a, open(os.path.join(self.tmp, "two.png"), "rb") as b:
            self.assertEqual(a.read(), b.read(), "same spec, same bytes")
        self.assertEqual((one["width"], one["height"]), (1600, 1000))
        with open(one["path"], "rb") as handle:
            self.assertEqual(frame.picture_info(handle.read(24)), ("image/png", 1600, 1000))
        # The far corner is the look's gradient end; the picture keeps its colours.
        self.assertTrue(near(pixel(one["path"], 1598, 998), (0x14, 0x38, 0x2A), 8), pixel(one["path"], 1598, 998))
        # The picture is drawn at twice its size (1280x720), centred under the title: x 160 to 1440, y 189 to 909.
        self.assertTrue(near(pixel(one["path"], 500, 560), (255, 0, 0), 4), pixel(one["path"], 500, 560))
        self.assertTrue(near(pixel(one["path"], 1100, 560), (0, 0, 255), 4), pixel(one["path"], 1100, 560))
        # The blur box over the seam: neither pure red nor pure blue.
        mid = pixel(one["path"], 800, 560)
        self.assertFalse(near(mid, (255, 0, 0), 40) or near(mid, (0, 0, 255), 40), mid)

    @draws
    def test_a_picture_that_does_not_decode_writes_nothing(self):
        """Framed right, but no picture inside: an IDAT that is not zlib data,
        one that holds too few rows, and a header that claims more than the
        data holds. A browser would draw each as a blank picture."""
        rows = (b"\x00" + bytes((255, 0, 0)) * 32) * 32
        cases = {
            "not-zlib.png": png(32, 32).replace(zlib.compress(rows), zlib.compress(rows)[:2] + b"not zlib data at all"),
            "short.png": png(32, 16, declared=(32, 32)),
            "liar.png": png(32, 32, declared=(64, 64)),
        }
        for name, data in cases.items():
            out = os.path.join(self.tmp, f"{name}.out.png")
            with self.assertRaisesRegex(MediaError, "does not decode", msg=name), mock.patch.object(frame, "render") as drawn:
                frame.make(frame.Spec(), write(self.tmp, name, data), out)
            drawn.assert_not_called()
            self.assertFalse(os.path.exists(out), name)


class Command(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="frame-cli-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_attaching_needs_a_caption(self):
        shot = write(self.tmp, "shot.png", png(64, 64))
        with mock.patch("sys.stderr"), mock.patch.object(frame, "render") as drawn:
            self.assertEqual(cli.main(["frame", shot, "--attach", "after", "-o", os.path.join(self.tmp, "f.png")]), 1)
        drawn.assert_not_called()

    def test_attached_as_this_runs_proof_with_its_state_and_caption(self):
        """Stored as kind image, frame-<n>-<state>, with state and caption:
        the receipt's Media section, the Reviews ledger and the card's
        artifact.recorded carry it."""
        shot = write(self.tmp, "shot.png", png(64, 64))
        out, store = os.path.join(self.tmp, "agent-out"), os.path.join(self.tmp, "store")

        def fake_render(page_html, size, path):
            with open(path, "wb") as handle:
                handle.write(png(32, 32))
            return path

        env = {"SHELL_MEDIA_STORE": "local", "SHELL_MEDIA_STORE_DIR": store, "AGENT_OUT": out}
        with mock.patch.dict(os.environ, env), mock.patch("builtins.print"), mock.patch.object(frame, "render", side_effect=fake_render), \
                mock.patch.object(frame, "decodes"):
            self.assertEqual(cli.main(["frame", shot, "--title", "Today", "--attach", "before", "-o", os.path.join(self.tmp, "b.png")]), 0)
            self.assertEqual(cli.main(["frame", shot, "--caption", "With  the line", "--attach", "after", "-o", os.path.join(self.tmp, "a.png")]), 0)
            self.assertEqual(cli.main(["frame", shot, "--title", "Not kept", "-o", os.path.join(self.tmp, "c.png")]), 0)
        with open(os.path.join(out, "media.json")) as handle:
            items = json.load(handle)["items"]
        self.assertEqual([(i["name"], i["kind"], i["state"], i["caption"]) for i in items],
                         [("frame-1-before.png", "image", "before", "Today"), ("frame-2-after.png", "image", "after", "With the line")])
        self.assertFalse(os.path.exists(os.path.join(out, "renders.json")), "the design judge's renders stay media render's")


if __name__ == "__main__":
    unittest.main()
