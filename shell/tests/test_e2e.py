"""End to end, headless: a tiny local page recorded for 5 seconds with one
narrated line, cut, captioned and exported in every format; a desktop app
recorded on a virtual display; and the kit's client against the account
broker's real media port.

The voice is the mock (tones and an exact transcript) unless
SHELL_MEDIA_E2E_VOICE=direct and SHELL_MEDIA_VOICE_URL point at the lab
voice. Needs ffmpeg, Xvfb and Playwright's Chromium (the shell image has
them: shell/Dockerfile); without them each test is skipped, unless
SHELL_MEDIA_E2E_REQUIRED=1 (CI, inside the image), where a missing tool is
a failure.

    python3 -m unittest discover -s shell/tests
"""

import functools
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from shellmedia import cli, ffmpeg  # noqa: E402

REQUIRED = os.environ.get("SHELL_MEDIA_E2E_REQUIRED") == "1"
PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Kit test</title>
<style>body{margin:0;background:#0b0d12;color:#e8f0ff;font:48px DejaVu Sans,sans-serif}
.hero{height:720px;display:flex;align-items:center;justify-content:center}
.box{width:120px;height:120px;background:#3cf;border-radius:16px;animation:spin 2s linear infinite;margin-right:40px}
@keyframes spin{to{transform:rotate(360deg)}} .tall{height:900px;padding:60px;background:linear-gradient(#123,#315)}</style></head>
<body><div class="hero"><div class="box"></div>The shell media kit</div><div class="tall">Scrolled content</div></body></html>"""


def _missing() -> str:
    if shutil.which("ffmpeg") is None:
        return "ffmpeg"
    try:
        import playwright  # noqa: F401
    except ImportError:
        return "playwright"
    return ""


def needs(*tools):
    def wrap(test):
        @functools.wraps(test)
        def run(self):
            missing = _missing() or next((t for t in tools if shutil.which(t) is None), "")
            if missing:
                if REQUIRED:
                    self.fail(f"{missing} is missing, and SHELL_MEDIA_E2E_REQUIRED=1")
                self.skipTest(f"{missing} is not installed here")
            return test(self)
        return run
    return wrap


def webp_size(path: str) -> tuple:
    """An animated WebP's canvas (ffprobe cannot read animated WebP)."""
    with open(path, "rb") as handle:
        data = handle.read(64)
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP" and data[12:16] == b"VP8X", "an extended (animated) WebP"
    assert data[20] & 0x02, "the animation flag"
    return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="media-e2e-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        site = os.path.join(self.tmp, "site")
        os.makedirs(site)
        with open(os.path.join(site, "index.html"), "w", encoding="utf-8") as handle:
            handle.write(PAGE)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=site))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
        self.voice = os.environ.get("SHELL_MEDIA_E2E_VOICE", "mock")

    def media(self, *args, env=None):
        with mock.patch.dict(os.environ, env or {}), mock.patch("builtins.print"):
            code = cli.main(list(args))
        self.assertEqual(code, 0, f"media {' '.join(args)}")

    @needs()
    def test_a_page_narrated_for_five_seconds_in_every_format(self):
        out, store = os.path.join(self.tmp, "out"), os.path.join(self.tmp, "store")
        agent_out = os.path.join(self.tmp, "agent-out")
        self.media("make", self.url, "--text", "This is the shell media kit, recording a page with no screen.", "--voice", "vector",
                   "--voice-backend", self.voice, "--seconds", "5", "--title", "Shell media kit", "-o", out, "--store", "local",
                   env={"SHELL_MEDIA_STORE_DIR": store, "AGENT_OUT": agent_out})
        expect = {"youtube-16x9.mp4": (1920, 1080), "vertical-9x16.mp4": (1080, 1920), "loop.gif": (800, None), "loop.webp": (960, None),
                  "thumbnail.jpg": (1280, 720)}
        for name, (width, height) in expect.items():
            path = os.path.join(out, name)
            self.assertTrue(os.path.getsize(path) > 1000, name)
            w, h = webp_size(path) if name.endswith(".webp") else ffmpeg.video_size(path)
            self.assertEqual(w, width, name)
            if height:
                self.assertEqual(h, height, name)
        for name in ("youtube-16x9.mp4", "vertical-9x16.mp4"):
            path = os.path.join(out, name)
            self.assertGreaterEqual(ffmpeg.duration(path), 4.9, name)
            self.assertTrue(ffmpeg.has_audio(path), f"{name} has the narration")
            streams = ffmpeg.probe(path)["streams"]
            video = next(s for s in streams if s["codec_type"] == "video")
            audio = next(s for s in streams if s["codec_type"] == "audio")
            self.assertEqual((video["codec_name"], video["profile"], video["pix_fmt"]), ("h264", "High", "yuv420p"), name)
            self.assertEqual((audio["codec_name"], audio["sample_rate"]), ("aac", "48000"), name)
        self.assertGreaterEqual(ffmpeg.duration(os.path.join(out, "loop.gif")), 4.0)
        srt = open(os.path.join(out, "captions.srt"), encoding="utf-8").read()
        self.assertIn("shell media kit", srt)
        self.assertTrue(open(os.path.join(out, "captions.vtt"), encoding="utf-8").read().startswith("WEBVTT"))
        narration = json.load(open(os.path.join(out, "work", "narration.json"), encoding="utf-8"))
        self.assertEqual(len(narration["lines"]), 1)
        self.assertGreaterEqual(narration["min_score"], 0.8, "Whisper heard the line")
        stored = json.load(open(os.path.join(agent_out, "media.json"), encoding="utf-8"))
        names = sorted(item["name"] for item in stored["items"])
        self.assertEqual(names, sorted([*expect, "captions.srt", "captions.vtt", "chapters.txt"]))
        for item in stored["items"]:
            self.assertTrue(os.path.exists(os.path.join(store, item["key"])), item["key"])

    @needs()
    def test_a_page_screenshot(self):
        path = os.path.join(self.tmp, "page.png")
        self.media("shot", self.url, "--size", "1280x720", "-o", path)
        self.assertEqual(ffmpeg.video_size(path), (1280, 720))

    @needs("Xvfb", "xclock")
    def test_a_desktop_app_on_a_virtual_display(self):
        take, still = os.path.join(self.tmp, "app.mp4"), os.path.join(self.tmp, "app.png")
        self.media("record", "--display", "-c", "xclock -update 1", "-s", "2", "--size", "640x480", "--warmup", "1", "-o", take,
                   env={"DISPLAY": ""})
        self.assertAlmostEqual(ffmpeg.duration(take), 2.0, delta=0.4)
        self.assertEqual(ffmpeg.video_size(take), (640, 480))
        self.media("shot", "--display", "-c", "xclock", "--size", "640x480", "--warmup", "1", "-o", still, env={"DISPLAY": ""})
        self.assertEqual(ffmpeg.video_size(still), (640, 480))


class WithTheBroker(unittest.TestCase):
    """The kit's client against the broker's real media port (broker/broker.py),
    with the voice service and the object storage faked. Needs the broker's
    one dependency, `cryptography`."""

    def setUp(self):
        try:
            sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "broker"))
            import broker
        except ImportError:
            if os.environ.get("SHELL_MEDIA_BROKER_REQUIRED") == "1":
                raise
            self.skipTest("the broker's dependency (cryptography) is not installed here")
        from shellmedia import audio, grant, storage, voice
        self.broker, self.audio, self.storage, self.voice, self.grant_mod = broker, audio, storage, voice, grant
        self.stored = {}

        def lab(method, url, headers, body, timeout, max_bytes):
            if url.endswith("/v1/tts/stream"):
                return 200, {"x-sample-rate": "24000"}, b"\x10\x00" * 24000
            if "/v1/stt" in url:
                return 200, {}, json.dumps({"text": "Hello from the kit.", "seconds": 1.0}).encode()
            self.stored[url] = (headers, body)
            return 200, {}, b""

        config = broker.parse_media_config(json.dumps({
            "voice_url": "http://voice.voice.svc.cluster.local:7860",
            "storage": {"endpoint": "http://rustfs-svc.rustfs.svc.cluster.local:9000", "bucket": "agent-media"},
            "media_url": "http://127.0.0.1:1", "grant_seconds": 600,
            "businesses": {"biz": {"purposes": ["author"], "voices": {"vector": "bf3fe4beef178e35"}}}}), {"biz"})
        keys = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, keys, True)
        os.makedirs(os.path.join(keys, "biz"))
        for name in ("s3_access_key", "s3_secret_key"):
            with open(os.path.join(keys, "biz", name), "w") as handle:
                handle.write("k" * 20)
        desk = broker.MediaDesk(config, keys, send=lab)
        server = broker.Server(("127.0.0.1", 0), broker.MediaPort(desk=desk, log=lambda **f: None), **broker.MEDIA_LIMITS)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        ticket = broker.Ticket("biz", 1, "4242", "1", ".github/workflows/work.yml", "author", 1e12)
        issued = desk.grant_for(ticket, __import__("time").time())
        issued["url"] = f"http://127.0.0.1:{server.server_address[1]}"
        self.grant = grant.parse(issued)

    def test_speak_hear_and_store_through_the_grant(self):
        v = self.voice.BrokerVoice(self.grant)
        self.assertEqual(v.voices(), ["vector"])
        wav = v.synthesize("Hello from the kit.", "vector")
        self.assertAlmostEqual(self.audio.from_wav(wav).seconds, 1.0, places=2)
        self.assertEqual(v.transcribe(wav), "Hello from the kit.")
        with self.assertRaises(Exception):
            v.synthesize("Hi.", "someone-else")
        path = os.path.join(tempfile.mkdtemp(), "loop.gif")
        self.addCleanup(shutil.rmtree, os.path.dirname(path), True)
        with open(path, "wb") as handle:
            handle.write(b"GIF89a" + os.urandom(5000))
        item = self.storage.BrokerStore(self.grant).put(path, "loop.gif")
        self.assertEqual(item["key"], "biz/4242-1/loop.gif")
        (url, (headers, body)), = self.stored.items()
        self.assertTrue(url.endswith("/agent-media/biz/4242-1/loop.gif"))
        self.assertEqual(body, open(path, "rb").read())


class EmailShot(unittest.TestCase):
    """An email drawn offline (docs/pages.md, "Email cards"): a picture the width a mail app shows, and nothing
    fetched: a tracking pixel, a remote stylesheet and a script never reach the server they name."""

    @needs()
    def test_an_email_is_drawn_and_loads_nothing(self):
        hits = []

        class Seen(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                hits.append(self.path)
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args):
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Seen)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_port}"
        email = (f'<html><head><link rel="stylesheet" href="{base}/a.css"><style>@import url({base}/b.css); .p{{background:url({base}/c.png)}}</style></head>'
                 f'<body bgcolor="#f4f4f4"><table width="600" align="center" bgcolor="#ffffff"><tr><td class="p" style="padding:32px;font:20px sans-serif">'
                 f'<h1>Your first video is waiting</h1><p>Three steps, two minutes.</p><img src="{base}/pixel.gif" width="1" height="1">'
                 f'<img src="{base}/hero.png" width="536" height="200" alt="The studio"><script>fetch("{base}/js")</script>'
                 f'<a href="https://example.com/start">Start</a></td></tr></table></body></html>')
        with tempfile.TemporaryDirectory() as work:
            out = os.path.join(work, "email.png")
            with mock.patch("sys.stdin") as stdin:
                stdin.read.return_value = email
                self.assertEqual(cli.main(["email-shot", "-", "-o", out]), 0)
            with open(out, "rb") as handle:
                head = handle.read(24)
        server.shutdown()
        self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(int.from_bytes(head[16:20], "big"), 1200, "600 wide at twice the pixels")
        self.assertGreater(int.from_bytes(head[20:24], "big"), 300)
        self.assertEqual(hits, [], "nothing fetched")


if __name__ == "__main__":
    unittest.main()
