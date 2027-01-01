"""Targeted still validation checks using real PNG bytes and FFmpeg."""

from pathlib import Path
import struct
import tempfile
import unittest
import zlib

from test_still import MediaError, chunk, needs_ffmpeg, png, still


class StillValidation(unittest.TestCase):
    def test_iend_requires_an_empty_payload(self):
        valid = png()
        body = b"Comment\x00same payload"
        nonempty_iend = valid[:-12] + chunk(b"IEND", body)
        ancillary = valid[:-12] + chunk(b"tEXt", body) + valid[-12:]

        still.inspect("empty.png", valid)
        still.inspect("ancillary.png", ancillary)
        with self.assertRaises(MediaError):
            still.inspect("nonempty.png", nonempty_iend)

    @needs_ffmpeg
    def test_decoded_dimensions_must_match_independently(self):
        data = png(32, 24)
        still._decodes("matching.png", still.Still(data, "png", 32, 24))
        # Exercise the decoder boundary directly so the independently declared
        # dimensions can disagree with actual FFmpeg output.
        for width, height, axis in ((24, 24, "width"), (32, 32, "height"), (24, 32, "width")):
            with self.subTest(width=width, height=height):
                with self.assertRaisesRegex(MediaError, rf"decoded {axis}\b"):
                    still._decodes("mismatch.png", still.Still(data, "png", width, height))

    @needs_ffmpeg
    def test_second_frame_is_rejected_by_decoder(self):
        # Framing already rejects concatenation. Feed real consecutive PNGs
        # directly to the decoder to exercise its independent frame check.
        data = png()
        still._decodes("single.png", still.Still(data, "png", 32, 24))
        with self.assertRaises(MediaError):
            still._decodes("double.png", still.Still(data + data, "png", 32, 24))

    @needs_ffmpeg
    def test_render_composites_png_alpha(self):
        # Red at alpha 0, 128 and 255 in three equal bands.
        row = b"\x00" + b"".join(bytes((255, 0, 0, alpha)) * 32 for alpha in (0, 128, 255))
        data = (still.PNG_SIGNATURE
                + chunk(b"IHDR", struct.pack(">IIBBBBB", 96, 48, 8, 6, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(row * 48))
                + chunk(b"IEND", b""))
        with tempfile.TemporaryDirectory() as directory:
            shot = Path(directory) / "alpha.png"
            take = Path(directory) / "take.mp4"
            shot.write_bytes(data)
            still.render(still.load(str(shot)), str(take), 1, size=(96, 48))
            pixels, _ = still.ffmpeg.pipe([
                "-f", "mp4", "-i", "pipe:0", "-frames:v", "1",
                "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
            ], take.read_bytes())

        self.assertEqual(len(pixels), 96 * 48 * 3)
        # Allow for RGB/YUV conversion and lossy video encoding.
        for x, expected in ((16, (11, 13, 18)), (48, (133, 6, 9)), (80, (255, 0, 0))):
            offset = (24 * 96 + x) * 3
            actual = tuple(pixels[offset:offset + 3])
            with self.subTest(x=x, actual=actual):
                for channel, target in zip(actual, expected):
                    self.assertAlmostEqual(channel, target, delta=8)
