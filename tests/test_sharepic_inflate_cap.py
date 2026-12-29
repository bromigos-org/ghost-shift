"""How far the share-picture PNG decoder inflates (scripts/agentlib/sharepic.py
`decode_png`): it asks zlib for at most one byte past the size the
header promised, and that one byte is what refuses a stream that is too long.
docs/share-pictures.md says exactly this; these tests keep the text and the
code in step.

The decompressor is Python's real zlib object, wrapped only to record the
`max_length` each call is given and how much it hands back.
"""
import os
import struct
import sys
import unittest
import zlib
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import sharepic  # noqa: E402

REAL_DECOMPRESSOBJ = zlib.decompressobj  # sharepic.zlib is this same module, patched below


def chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def png(width, height, idats: list[bytes]) -> bytes:
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + b"".join(chunk(b"IDAT", d) for d in idats) + chunk(b"IEND", b"")


class Recording:
    """The real zlib decompressor; it records each call's max_length and the
    total bytes it returned."""

    def __init__(self):
        self.real = REAL_DECOMPRESSOBJ()
        self.limits = []
        self.inflated = 0

    def decompress(self, data, max_length=0):
        self.limits.append(max_length)
        out = self.real.decompress(data, max_length)
        self.inflated += len(out)
        return out

    @property
    def unconsumed_tail(self):
        return self.real.unconsumed_tail


class InflateCap(unittest.TestCase):
    WIDTH, HEIGHT = 4, 3
    EXPECTED = HEIGHT * (1 + WIDTH * 3)  # 39 bytes of filtered rows

    def decode(self, data):
        made = []

        def factory(*args, **kwargs):
            made.append(Recording())
            return made[-1]

        with mock.patch.object(sharepic.zlib, "decompressobj", factory):
            try:
                result = sharepic.decode_png(data)
            except sharepic.SharePicError as exc:
                result = exc
        self.assertEqual(len(made), 1)
        return result, made[0]

    def test_a_stream_of_exactly_the_header_size_decodes(self):
        result, z = self.decode(png(self.WIDTH, self.HEIGHT, [zlib.compress(bytes(self.EXPECTED))]))
        self.assertIsInstance(result, tuple)
        self.assertEqual(z.inflated, self.EXPECTED)
        self.assertEqual(z.limits, [self.EXPECTED + 1])

    def test_one_byte_more_is_inflated_and_refused_and_no_more(self):
        result, z = self.decode(png(self.WIDTH, self.HEIGHT, [zlib.compress(bytes(self.EXPECTED + 1000))]))
        self.assertIsInstance(result, sharepic.SharePicError)
        self.assertIn("larger than its header", str(result))
        self.assertEqual(z.inflated, self.EXPECTED + 1)

    def test_split_across_idat_chunks_the_total_never_passes_one_byte_over(self):
        stream = zlib.compress(bytes(self.EXPECTED + 1000))
        parts = [stream[i:i + 3] for i in range(0, len(stream), 3)]
        result, z = self.decode(png(self.WIDTH, self.HEIGHT, parts))
        self.assertIsInstance(result, sharepic.SharePicError)
        self.assertLessEqual(z.inflated, self.EXPECTED + 1)
        self.assertTrue(all(0 < limit <= self.EXPECTED + 1 for limit in z.limits))


if __name__ == "__main__":
    unittest.main()
