"""End to end from one screenshot: `media make --still` narrates it, captions
it, and exports a narrated 16:9 video, a vertical cut with the captions
burned in, and looping GIF and WebP, each stored as a draft and listed in
media.json (what the receipt's Media section reads). Nothing is published.

The screenshot is drawn by ffmpeg, so only ffmpeg (with libass and a WebP
encoder) is needed; the voice is the mock, the store a local directory.
Skipped without ffmpeg unless SHELL_MEDIA_E2E_REQUIRED=1 (CI, in the image).

    python3 -m unittest discover -s shell/tests
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from shellmedia import cli, ffmpeg  # noqa: E402

REQUIRED = os.environ.get("SHELL_MEDIA_E2E_REQUIRED") == "1"
LINE = "This screenshot is narrated in the lab voice and cut for every feed."


def frame_gray(path: str, at: float, crop: str) -> bytes:
    """One frame at `at` seconds, cropped (w:h:x:y), as 8-bit gray pixels."""
    done = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-ss", f"{at:.2f}", "-i", path, "-frames:v", "1",
                           "-vf", f"crop={crop},format=gray", "-f", "rawvideo", "-"], capture_output=True, timeout=120, check=True)
    return done.stdout


def webp_chunks(data: bytes) -> list:
    """A WebP file's chunks after the RIFF header, as (fourcc, payload).
    The layout, from Google's "WebP Container Specification"
    (https://developers.google.com/speed/webp/docs/riff_container, read
    2026-12-02): each chunk is a fourcc, a 32-bit little-endian size and the
    payload, padded to an even length; an animation has one ANIM chunk
    (background colour, 4 bytes, then the loop count, 16-bit little-endian,
    0 meaning forever) and an ANMF chunk per frame."""
    chunks, at = [], 12
    while at + 8 <= len(data):
        kind, size = data[at:at + 4], int.from_bytes(data[at + 4:at + 8], "little")
        chunks.append((kind, data[at + 8:at + 8 + size]))
        at += 8 + size + (size & 1)
    assert at == len(data), "the chunks fill the file"
    return chunks


class FromAScreenshot(unittest.TestCase):
    def setUp(self):
        if shutil.which("ffmpeg") is None:
            if REQUIRED:
                self.fail("ffmpeg is missing, and SHELL_MEDIA_E2E_REQUIRED=1")
            self.skipTest("ffmpeg is not installed here")
        self.tmp = tempfile.mkdtemp(prefix="media-still-e2e-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        # A dark test screenshot with one bright block, nothing white near the bottom.
        self.shot = os.path.join(self.tmp, "shot.png")
        ffmpeg.run(["-f", "lavfi", "-i", "color=c=0x1a2233:s=1280x720,drawbox=x=200:y=200:w=400:h=200:color=0x33ccff:t=fill",
                    "-frames:v", "1", self.shot])

    def test_drafts_from_a_screenshot(self):
        out, store, agent_out = (os.path.join(self.tmp, n) for n in ("out", "store", "agent-out"))
        with mock.patch.dict(os.environ, {"SHELL_MEDIA_STORE_DIR": store, "AGENT_OUT": agent_out}), mock.patch("builtins.print"):
            code = cli.main(["make", "--still", self.shot, "--text", LINE, "--voice", "vector", "--voice-backend", "mock",
                             "--seconds", "5", "--store", "local", "-o", out])
        self.assertEqual(code, 0)

        # The narrated video and the vertical cut, with the voice in them.
        youtube, vertical = os.path.join(out, "youtube-16x9.mp4"), os.path.join(out, "vertical-9x16.mp4")
        self.assertEqual(ffmpeg.video_size(youtube), (1920, 1080))
        self.assertEqual(ffmpeg.video_size(vertical), (1080, 1920))
        for path in (youtube, vertical):
            self.assertGreaterEqual(ffmpeg.duration(path), 4.9, path)
            self.assertTrue(ffmpeg.has_audio(path), f"{path} has the narration")
            streams = ffmpeg.probe(path)["streams"]
            video = next(s for s in streams if s["codec_type"] == "video")
            audio = next(s for s in streams if s["codec_type"] == "audio")
            self.assertEqual((video["codec_name"], video["profile"], video["pix_fmt"]), ("h264", "High", "yuv420p"), path)
            self.assertEqual((audio["codec_name"], audio["sample_rate"]), ("aac", "48000"), path)
        with open(os.path.join(out, "work", "narration.json"), encoding="utf-8") as handle:
            narration = json.load(handle)
        self.assertEqual(narration["voice"], "vector")
        self.assertGreaterEqual(narration["min_score"], 0.8)

        # Captions: the files, and burned into the vertical cut's band under
        # the picture (white text where the blurred dark background has none).
        with open(os.path.join(out, "captions.srt"), encoding="utf-8") as handle:
            self.assertIn("narrated in the lab voice", " ".join(handle.read().split()))
        band = frame_gray(vertical, 1.5, "1080:300:0:1400")
        self.assertGreater(sum(1 for p in band if p > 200), 500, "captions show in the vertical cut")
        self.assertEqual(sum(1 for p in frame_gray(youtube, 1.5, "1920:200:0:880") if p > 200), 0,
                         "the 16:9 video has no burned captions (they are uploaded beside it)")

        # The push-in moves the picture, so the loops are not one frame.
        first, last = frame_gray(youtube, 0.1, "1920:1080:0:0"), frame_gray(youtube, 4.5, "1920:1080:0:0")
        self.assertNotEqual(first, last)

        # Looping GIF and WebP.
        with open(os.path.join(out, "loop.gif"), "rb") as handle:
            data = handle.read()
        self.assertTrue(data.startswith(b"GIF89a"))
        self.assertIn(b"NETSCAPE2.0\x03\x01\x00\x00", data, "loops forever")
        self.assertGreater(data.count(b"\x21\xf9\x04"), 10, "many frames")
        with open(os.path.join(out, "loop.webp"), "rb") as handle:
            data = handle.read()
        self.assertEqual((data[:4], data[8:12], data[12:16]), (b"RIFF", b"WEBP", b"VP8X"))
        self.assertTrue(data[20] & 0x02, "animated")
        chunks = webp_chunks(data)
        self.assertGreater(sum(1 for kind, _ in chunks if kind == b"ANMF"), 10, "many frames")
        anim = [body for kind, body in chunks if kind == b"ANIM"]
        self.assertEqual(len(anim), 1)
        self.assertEqual(len(anim[0]), 6, "an ANIM payload is 6 bytes: background colour, then the loop count")
        self.assertEqual(int.from_bytes(anim[0][4:6], "little"), 0, "loops forever (ANIM loop count 0)")

        # Each stored as a draft and listed for the receipt.
        with open(os.path.join(agent_out, "media.json"), encoding="utf-8") as handle:
            stored = json.load(handle)
        names = {item["name"]: item for item in stored["items"]}
        for name in ("youtube-16x9.mp4", "vertical-9x16.mp4", "loop.gif", "loop.webp", "captions.srt", "captions.vtt"):
            self.assertIn(name, names)
            self.assertTrue(os.path.exists(os.path.join(store, names[name]["key"])), name)
        # The picture went to ffmpeg on its standard input: no copy of it was written for ffmpeg to reopen.
        self.assertEqual([n for n in os.listdir(os.path.join(out, "work")) if n.startswith("still")], [])


if __name__ == "__main__":
    unittest.main()
