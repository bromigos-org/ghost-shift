"""The emoji size limit, checked against a number of its own (control#2750):
an emoji's image, and every image a bundled pack ships, is at most 256 KiB
(docs/sessions.md, "Custom emoji"; sessions/emoji.py). The limit here is
written out, never read from the app, so a change to the app's limit fails
these tests and comes to a reviewer instead of moving them with it."""

from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import tempfile
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import emoji as E  # noqa: E402

LIMIT = 256 * 1024  # 262144 bytes: the product's promise, stated here on purpose
BUNDLED = ("fluent-emoji", "go-gophers", "noto-emoji", "twemoji")


def png(side: int = 32) -> bytes:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"".join(b"\x00" + b"\x00\x00\x00\xff" * side for _ in range(side))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def sized(size: int) -> bytes:
    """A square PNG padded to exactly `size` bytes."""
    data = png()
    return data + b"\x00" * (size - len(data))


def make_pack(root: str, image: bytes, name: str = "test-pack") -> str:
    folder = os.path.join(root, name)
    os.makedirs(os.path.join(folder, "images"))
    with open(os.path.join(folder, "images", "a.png"), "wb") as handle:
        handle.write(image)
    with open(os.path.join(folder, "LICENSE"), "w", encoding="utf-8") as handle:
        handle.write("The licence.\n")
    manifest = {"schema": 1, "pack": {"name": name, "display_name": "Test", "licence": "MIT License", "attribution": "By its makers.", "source": "bundled"},
                "upstream": {"repository": "https://example.com/pack", "commit": "0" * 40},
                "images": {"ok": {"body": "ok", "file": "images/a.png", "upstream": "a.png", "sha256": hashlib.sha256(image).hexdigest()}}}
    with open(os.path.join(folder, "pack.json"), "w", encoding="utf-8") as handle:
        json.dump(manifest, handle)
    return folder


class SizeLimit(unittest.TestCase):
    """An image of exactly 256 KiB is an emoji; one byte more is refused,
    whether a member adds it or a bundled pack ships it."""

    def test_an_image_of_exactly_256_kib_is_taken(self):
        self.assertEqual(E.inspect(sized(LIMIT))["mime"], "image/png")

    def test_one_byte_over_256_kib_is_refused_as_too_large(self):
        with self.assertRaises(E.Refused) as caught:
            E.inspect(sized(LIMIT + 1))
        self.assertEqual((caught.exception.status, caught.exception.code), (413, "too_large"))
        self.assertIn("256 KiB", caught.exception.message)

    def test_a_bundled_pack_takes_an_image_of_exactly_256_kib(self):
        with tempfile.TemporaryDirectory() as root:
            data, _ = E.load_pack(make_pack(root, sized(LIMIT)))["images"]["ok"]
        self.assertEqual(len(data), LIMIT)

    def test_a_bundled_pack_with_an_image_one_byte_over_256_kib_is_refused(self):
        with tempfile.TemporaryDirectory() as root, self.assertRaises(E.PackError):
            E.load_pack(make_pack(root, sized(LIMIT + 1)))

    def test_every_shipped_image_is_at_most_256_kib(self):
        packs = E.bundled()
        self.assertEqual(tuple(p["name"] for p in packs), BUNDLED)
        for pack in packs:
            folder = os.path.join(E.PACKS_DIR, pack["name"], "images")
            for name in os.listdir(folder):
                with self.subTest(pack=pack["name"], image=name):
                    self.assertLessEqual(os.path.getsize(os.path.join(folder, name)), LIMIT)


if __name__ == "__main__":
    unittest.main()
