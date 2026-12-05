"""A still picture as the source of `media make --still`: read once, as a
hostile file, decoded once to prove it is one picture, and the bytes checked
are the bytes rendered (on ffmpeg's standard input, never a path). The
framing checks need only the standard library; the tests that decode or
render need ffmpeg and are skipped without it, unless
SHELL_MEDIA_E2E_REQUIRED=1 (CI, inside the shell image).

    python3 -m unittest discover -s shell/tests
"""

import functools
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import zlib
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shellmedia import MediaError, cli, still  # noqa: E402

REQUIRED = os.environ.get("SHELL_MEDIA_E2E_REQUIRED") == "1"


def read(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read()


def needs_ffmpeg(test):
    @functools.wraps(test)
    def run(self, *args):
        if shutil.which("ffmpeg") is None:
            if REQUIRED:
                self.fail("ffmpeg is missing, and SHELL_MEDIA_E2E_REQUIRED=1")
            self.skipTest("ffmpeg is not installed here")
        return test(self, *args)
    return run


# A real encoder's file, segment by segment, so it can be read here: the 16x16
# baseline JPEG that ffmpeg 6.1 wrote on 2026-12-02 for
# `ffmpeg -f lavfi -i color=c=0x336699:s=16x16 -frames:v 1 -q:v 5 t.jpg`.
JPEG_SEGMENTS = [
    ("SOI", "ffd8"),
    ("APP0 JFIF 1.02, no thumbnail", "ffe000104a46494600010200000100010000"),
    ("COM 'Lavc60.31.102'", "fffe00104c61766336302e33312e31303200"),
    ("DQT table 0 (luma)", "ffdb004300080a0a0b0a0b0d0d0d0d0d0d100f101010101010101010101012121215151512121210101212141415151717171515151517171919191e1e1c1c2323242b2b33"),
    ("DHT DC 0, AC 0, DC 1, AC 1 (one code each)",
     "ffc4004c0001010000000000000000000000000000000601010100000000000000000000000000000506100100000000000000000000000000000000110100000000000000000000000000000000"),
    ("SOF0 8-bit, 16x16, 3 components (Y 2x2, Cb, Cr)", "ffc00011080010001003012200021100031100"),
    ("SOS 3 components", "ffda000c03010002110311003f00"),
    ("entropy-coded data: one flat colour", "9b014405"),
    ("EOI", "ffd9"),
]
JPEG = bytes.fromhex("".join(hexes for _, hexes in JPEG_SEGMENTS))
# A real progressive JPEG, segment by segment: 16x16 flat grey, made on
# 2026-12-02 by ffmpeg 6.1 (`-f lavfi -i color=c=0x808080:s=16x16 -frames:v 1
# -pix_fmt gray -q:v 5 g.jpg`) and libjpeg-turbo 2.1.5 (`jpegtran -progressive
# -optimize -copy none g.jpg`): SOF2 and ten scans (DC first, then AC bands
# per component, then the refinements), each with its own Huffman table.
PROGRESSIVE_JPEG_SEGMENTS = [
    ("SOI", "ffd8"),
    ("APP0 JFIF 1.02", "ffe000104a46494600010200000100010000"),
    ("DQT table 0", "ffdb004300080a0a0b0a0b0d0d0d0d0d0d100f101010101010101010101012121215151512121210101212141415151717171515151517171919191e1e1c1c2323242b2b33"),
    ("SOF2 progressive, 8-bit, 16x16, 3 components", "ffc20011080010001003011200021200031200"),
    ("DHT DC 0", "ffc40014000100000000000000000000000000000000"),
    ("DHT DC 1", "ffc40014010100000000000000000000000000000000"),
    ("SOS 1: DC first pass, all components", "ffda000c03010002100310000001"), ("data", "000f"),
    ("DHT AC 0", "ffc40014100100000000000000000000000000000020"), ("SOS 2: Y AC 1-5", "ffda0008010100010502"), ("data", "1f"),
    ("DHT AC 1", "ffc40014110100000000000000000000000000000020"), ("SOS 3: Cr AC 1-63", "ffda0008010301013f01"), ("data", "1f"),
    ("DHT AC 1", "ffc40014110100000000000000000000000000000020"), ("SOS 4: Cb AC 1-63", "ffda0008010201013f01"), ("data", "1f"),
    ("DHT AC 0", "ffc40014100100000000000000000000000000000020"), ("SOS 5: Y AC 6-63", "ffda0008010100063f02"), ("data", "1f"),
    ("DHT AC 0", "ffc40014100100000000000000000000000000000020"), ("SOS 6: Y AC refinement", "ffda0008010100013f21"), ("data", "1f"),
    ("SOS 7: DC refinement", "ffda000c03010002000300000010"), ("data", "000f"),
    ("DHT AC 1", "ffc40014110100000000000000000000000000000020"), ("SOS 8: Cr AC refinement", "ffda0008010301013f10"), ("data", "1f"),
    ("DHT AC 1", "ffc40014110100000000000000000000000000000020"), ("SOS 9: Cb AC refinement", "ffda0008010201013f10"), ("data", "1f"),
    ("DHT AC 0", "ffc40014100100000000000000000000000000000020"), ("SOS 10: Y AC refinement", "ffda0008010100013f10"), ("data", "1f"),
    ("EOI", "ffd9"),
]
PROGRESSIVE_JPEG = bytes.fromhex("".join(hexes for _, hexes in PROGRESSIVE_JPEG_SEGMENTS))
SOS_AT = JPEG.index(bytes.fromhex("ffda"))
SCAN_AT = SOS_AT + 14


def chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def png(width=32, height=24, extra=()) -> bytes:
    """A real 8-bit RGB PNG (zlib-compressed rows), with `extra` chunks before IDAT."""
    rows = b"".join(b"\x00" + bytes((10, 20, 30)) * width for _ in range(height))
    return (still.PNG_SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + b"".join(extra) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class Load(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="still-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def write(self, data: bytes, name="shot") -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as handle:
            handle.write(data)
        return path

    def refused(self, data: bytes, words: str):
        with self.assertRaises(MediaError) as caught:
            still.load(self.write(data))
        self.assertIn(words, str(caught.exception))

    @needs_ffmpeg
    def test_a_png_and_a_jpeg_are_read_with_their_size(self):
        picture = still.load(self.write(png(32, 24)))
        self.assertEqual((picture.kind, picture.width, picture.height, picture.ext), ("png", 32, 24, ".png"))
        self.assertEqual(picture.data, png(32, 24))
        picture = still.load(self.write(JPEG))
        self.assertEqual((picture.kind, picture.width, picture.height, picture.ext), ("jpeg", 16, 16, ".jpg"))

    def test_a_progressive_jpegs_framing_with_several_scans_is_read(self):
        # The shape of a progressive file: SOF2, then scans with tables between them.
        dht = JPEG_SEGMENTS[4][1]
        sof2 = JPEG_SEGMENTS[5][1].replace("ffc0", "ffc2", 1)
        scan = JPEG_SEGMENTS[6][1] + JPEG_SEGMENTS[7][1]
        head = "".join(h for _, h in JPEG_SEGMENTS[:4])
        progressive = bytes.fromhex(head + dht + sof2 + scan + dht + scan + scan + "ffd9")
        self.assertEqual(still.inspect("p.jpg", progressive), ("jpeg", 16, 16))

    @needs_ffmpeg
    def test_a_real_progressive_jpeg_decodes(self):
        self.assertEqual(PROGRESSIVE_JPEG.count(b"\xff\xda"), 10, "ten scans")
        picture = still.load(self.write(PROGRESSIVE_JPEG))
        self.assertEqual((picture.kind, picture.width, picture.height), ("jpeg", 16, 16))

    @needs_ffmpeg
    def test_well_framed_files_that_hold_no_picture_are_refused(self):
        # Every chunk and CRC right, and the framing checks pass; the pictures are not there.
        empty_idat = (still.PNG_SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", 32, 24, 8, 2, 0, 0, 0))
                      + chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b""))
        short_idat = (still.PNG_SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", 32, 24, 8, 2, 0, 0, 0))
                      + chunk(b"IDAT", zlib.compress(b"\x00" * 50)) + chunk(b"IEND", b""))
        not_zlib = (still.PNG_SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", 32, 24, 8, 2, 0, 0, 0))
                    + chunk(b"IDAT", b"not zlib data") + chunk(b"IEND", b""))
        for data in (empty_idat, short_idat, not_zlib):
            still.inspect("framing.bin", data)
            self.refused(data, "does not decode")

    def test_a_jpeg_scan_with_no_coded_data_is_refused_by_its_framing(self):
        # Decoders differ on this one (ffmpeg 9.1 draws grey), so the walk refuses it.
        self.refused(JPEG[:SCAN_AT] + bytes.fromhex("ffd9"), "scan holds no picture data")

    def test_trailing_bytes_and_a_second_picture_are_refused(self):
        self.refused(png() + b"hidden", "bytes after the picture's end")
        self.refused(png() + png(), "bytes after the picture's end")
        self.refused(JPEG + b"x", "bytes after the picture's end")
        self.refused(JPEG + JPEG, "bytes after the picture's end")
        # A second picture spliced in before the end marker.
        self.refused(JPEG[:-2] + JPEG, "more than one JPEG picture")

    def test_an_animated_png_is_refused(self):
        actl = chunk(b"acTL", struct.pack(">II", 2, 0))
        self.refused(png(extra=[actl]), "animated PNG")
        fctl = chunk(b"fcTL", b"\x00" * 26)
        self.refused(png(extra=[fctl]), "animated PNG")

    def test_an_unknown_critical_chunk_is_refused_and_an_unknown_ancillary_one_is_not(self):
        # Upper-case first letter: critical (PNG spec 5.4). A decoder that skips one it does not know may draw the wrong picture.
        self.refused(png(extra=[chunk(b"QbEX", b"\x00" * 4)]), "critical chunk this kit does not know")
        width, height = still.inspect("ok.png", png(extra=[chunk(b"tEXt", b"Comment\x00hello")]))[1:]
        self.assertEqual((width, height), (32, 24))

    def test_an_iend_chunk_with_a_payload_is_refused(self):
        # A correct CRC over the bytes it carries: the terminator itself hides them.
        hidden = png()[:-12] + chunk(b"IEND", b"hidden payload")
        with self.assertRaises(MediaError) as caught:
            still.inspect("hidden.png", hidden)
        self.assertIn("IEND chunk is empty", str(caught.exception))
        self.refused(hidden, "IEND chunk is empty")

    def test_broken_pictures_are_refused(self):
        good = png()
        broken = bytearray(good)
        broken[-20] ^= 0xFF  # inside IDAT's data
        self.refused(bytes(broken), "checksum")
        self.refused(good[:-12], "ends before its IEND")
        self.refused(still.PNG_SIGNATURE + chunk(b"IEND", b""), "starts with its IHDR")
        self.refused(JPEG[:-2], "ends before its end marker")
        self.refused(b"GIF89a" + b"\x00" * 64, "a PNG or JPEG")
        self.refused(b"", "a PNG or JPEG")

    def test_sizes_out_of_range_are_refused(self):
        self.refused(png(8, 8), "from 16 to 8192")
        self.refused(still.PNG_SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", 9000, 16, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(b"\x00")) + chunk(b"IEND", b""), "from 16 to 8192")
        with mock.patch.object(still, "MAX_BYTES", len(png()) - 1):
            self.refused(png(), "at most")

    def test_a_fifo_is_refused_without_blocking(self):
        path = os.path.join(self.tmp, "pipe.png")
        os.mkfifo(path)
        outcome = []

        def load():
            try:
                still.load(path)
                outcome.append("read")
            except MediaError as error:
                outcome.append(str(error))

        worker = threading.Thread(target=load, daemon=True)
        worker.start()
        worker.join(5)
        if worker.is_alive():
            # Unblock the reader so the thread ends, then fail.
            with open(path, "wb"):
                pass
            self.fail("reading a FIFO blocked")
        self.assertEqual(len(outcome), 1)
        self.assertIn("regular file", outcome[0])

    def test_a_directory_and_a_missing_file_are_refused(self):
        with self.assertRaises(MediaError) as caught:
            still.load(self.tmp)
        self.assertIn("regular file", str(caught.exception))
        with self.assertRaises(MediaError):
            still.load(os.path.join(self.tmp, "nope.png"))



class Render(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="still-render-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_ffmpeg_gets_the_checked_bytes_on_its_standard_input_and_no_path(self):
        picture = still.Still(png(), "png", 32, 24)
        out = os.path.join(self.tmp, "take.mp4")
        with mock.patch.object(still.ffmpeg, "pipe", return_value=(b"", "")) as pipe, \
                mock.patch.object(still.ffmpeg, "run") as run, mock.patch.object(still.ffmpeg, "duration", return_value=5.0):
            still.render(picture, out, 5.0, size=(640, 360))
        run.assert_not_called()
        (args, data), _ = pipe.call_args
        self.assertEqual(data, png())
        self.assertEqual(args[args.index("-i") + 1], "pipe:0")
        self.assertEqual(args[args.index("-f") + 1], "png_pipe")
        self.assertEqual(args.count("-i"), 1, "one input: the pipe")
        self.assertEqual(args[-1], out)
        self.assertEqual([a for a in args if os.path.exists(str(a))], [], "no file on disk is handed to ffmpeg to read")

    def test_the_fit_keeps_the_shape_and_both_sides_at_least_two_pixels(self):
        self.assertEqual(still.fit(1280, 720, 2560, 1440), (2560, 1440))
        self.assertEqual(still.fit(720, 1280, 2560, 1440), (810, 1440))
        # 16x8192 into a 64x36 take's 128x72: ffmpeg's own rounding made it 0 wide.
        self.assertEqual(still.fit(16, 8192, 128, 72), (2, 72))
        self.assertEqual(still.fit(8192, 16, 128, 72), (128, 2))

    def test_the_picture_is_scaled_once_before_its_frame_is_repeated(self):
        picture = still.Still(png(), "png", 32, 24)
        with mock.patch.object(still.ffmpeg, "pipe", return_value=(b"", "")) as pipe, \
                mock.patch.object(still.ffmpeg, "duration", return_value=5.0):
            still.render(picture, os.path.join(self.tmp, "take.mp4"), 5.0, size=(640, 360))
        (args, _data), _ = pipe.call_args
        graph = args[args.index("-filter_complex") + 1]
        self.assertLess(graph.index("scale="), graph.index("loop="), "scaled once, then the one frame repeated")
        self.assertLess(graph.index("overlay="), graph.index("loop="), "laid on the background once")

    @needs_ffmpeg
    def test_a_very_narrow_screenshot_renders(self):
        shot = os.path.join(self.tmp, "narrow.png")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=0xffffff:s=16x8192", "-frames:v", "1", shot],
                       check=True, timeout=60)
        take = os.path.join(self.tmp, "take.mp4")
        still.render(still.load(shot), take, 1.0, size=(64, 36))
        self.assertEqual(still.ffmpeg.video_size(take), (64, 36))

    @needs_ffmpeg
    def test_transparent_pixels_show_the_dark_background(self):
        # A 64x36 PNG, fully transparent, whose hidden colour is bright red.
        shot = os.path.join(self.tmp, "clear.png")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=0xff0000@0.0:s=64x36,format=rgba",
                        "-frames:v", "1", "-pix_fmt", "rgba", shot], check=True, timeout=60)
        take = os.path.join(self.tmp, "take.mp4")
        still.render(still.load(shot), take, 1.0, size=(64, 36))
        rgb = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", take, "-frames:v", "1", "-vf", "crop=8:8:28:14", "-f", "rawvideo",
                              "-pix_fmt", "rgb24", "-"], capture_output=True, check=True, timeout=60).stdout
        self.assertLess(sum(rgb[0::3]) / 64, 40, "not the hidden red")

    @needs_ffmpeg
    def test_replacing_the_file_after_the_check_changes_nothing_rendered(self):
        shot = os.path.join(self.tmp, "shot.png")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=0x0000ff:s=64x36", "-frames:v", "1", shot],
                       check=True, timeout=60)
        picture = still.load(shot)
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=0xff0000:s=64x36", "-frames:v", "1", shot],
                       check=True, timeout=60)
        take = os.path.join(self.tmp, "take.mp4")
        still.render(picture, take, 1.0, size=(64, 36))
        rgb = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", take, "-frames:v", "1", "-vf", "crop=8:8:28:14", "-f", "rawvideo",
                              "-pix_fmt", "rgb24", "-"], capture_output=True, check=True, timeout=60).stdout
        red, blue = sum(rgb[0::3]) / 64, sum(rgb[2::3]) / 64
        self.assertGreater(blue, 200, "the checked (blue) picture")
        self.assertLess(red, 40, "not the red one written after the check")


@unittest.skipIf(shutil.which("ffmpeg") is None and not REQUIRED, "ffmpeg is not installed here (load decodes the picture)")
class Make(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="still-make-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.shot = os.path.join(self.tmp, "shot.png")
        with open(self.shot, "wb") as handle:
            handle.write(png())

    def make(self, *extra):
        with mock.patch("builtins.print"):
            return cli.main(["make", *extra, "--text", "A screenshot, narrated.", "--voice-backend", "mock", "--no-upload",
                             "-o", os.path.join(self.tmp, "out")])

    def test_the_picture_rendered_is_the_one_checked_before_narration(self):
        seen = {}
        real_narrate = cli._narrate

        def narrate_then_swap(args, out_dir):
            # The file is replaced while the narration is made.
            with open(self.shot + ".new", "wb") as handle:
                handle.write(b"not the screenshot")
            os.replace(self.shot + ".new", self.shot)
            return real_narrate(args, out_dir)

        def render(picture, out, seconds, size):
            seen["bytes"], seen["seconds"], seen["size"] = picture.data, seconds, size
            return {}

        with mock.patch.object(cli, "_narrate", narrate_then_swap), mock.patch.object(cli.still_mod, "render", render), \
                mock.patch.object(cli.cut_mod, "cut"), mock.patch.object(cli, "_export") as export, \
                mock.patch.object(cli.record, "record_url") as record_url, mock.patch.object(cli.record, "record_display") as record_display:
            self.assertEqual(self.make("--still", self.shot), 0)
        self.assertEqual(seen["bytes"], png())
        self.assertEqual(seen["size"], (1280, 720))
        self.assertGreaterEqual(seen["seconds"], 5.0)
        export.assert_called_once()
        record_url.assert_not_called()
        record_display.assert_not_called()

    def test_a_bad_picture_stops_before_anything_is_narrated(self):
        with open(self.shot, "ab") as handle:
            handle.write(b"trailing")
        with mock.patch.object(cli, "_narrate") as narrate, mock.patch("sys.stderr"):
            self.assertEqual(self.make("--still", self.shot), 1)
        narrate.assert_not_called()

    def test_a_still_with_another_source_is_refused(self):
        with mock.patch.object(cli, "_narrate") as narrate, mock.patch("sys.stderr"):
            self.assertEqual(self.make("http://127.0.0.1:1/", "--still", self.shot), 1)
            self.assertEqual(self.make("--display", "--still", self.shot), 1)
        narrate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
