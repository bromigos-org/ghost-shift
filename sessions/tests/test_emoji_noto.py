"""The PNG structure check for bundled emoji images.

`sessions/emoji.py` `inspect` reads only a PNG's size from its IHDR. This
check walks the whole file the way a decoder does, so a damaged image a pack
ships is caught here and not on someone's screen. The rules are the PNG
specification's (W3C, Portable Network Graphics, Third Edition, read
2026-12-23): IHDR first, the colour type and bit depth combinations of
section 11.2.1, the PLTE rules of section 11.2.3 (one palette at most, before
the image data, required for an indexed image, forbidden for greyscale,
optional for truecolour, and in every case a whole number of three-byte
entries, 1 to 256 of them), the CRC of every chunk, and image data that
inflates to exactly the size the header promises.

The optional palette of a truecolour image (colour type 2 or 6) is held to
the same length rule as an indexed image's: a decoder that honours the
palette as a suggested quantisation reads it entry by entry, and a trailing
partial entry is a malformed chunk either way. Every image the bundled packs
ship passes the same check (Noto, Fluent and the gophers are truecolour with
alpha; Twemoji is indexed with tRNS), which keeps the check honest against
real files and not only against images made here."""

from __future__ import annotations

import os
import struct
import sys
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import emoji as E  # noqa: E402

SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Section 11.2.1: colour type -> (channels, the bit depths allowed).
COLOUR_TYPES = {0: (1, (1, 2, 4, 8, 16)), 2: (3, (8, 16)), 3: (1, (1, 2, 4, 8)), 4: (2, (8, 16)), 6: (4, (8, 16))}
TRUECOLOUR = (2, 6)
# Adam7 passes: (x start, y start, x step, y step).
ADAM7 = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2))


class Malformed(ValueError):
    """A PNG a decoder would refuse."""


def _chunks(data: bytes):
    if data[:8] != SIGNATURE:
        raise Malformed("not a PNG: the signature is wrong")
    at = 8
    while at < len(data):
        if at + 12 > len(data):
            raise Malformed("a chunk is cut short")
        length, kind = struct.unpack(">I4s", data[at:at + 8])
        body = data[at + 8:at + 8 + length]
        if len(body) != length or at + 12 + length > len(data):
            raise Malformed(f"the {kind!r} chunk is cut short")
        (crc,) = struct.unpack(">I", data[at + 8 + length:at + 12 + length])
        if zlib.crc32(kind + body) & 0xFFFFFFFF != crc:
            raise Malformed(f"the {kind!r} chunk's CRC is wrong")
        yield kind, body
        at += 12 + length


def _row_bytes(width: int, channels: int, depth: int) -> int:
    return (width * channels * depth + 7) // 8


def _expected_size(width: int, height: int, channels: int, depth: int, interlace: int) -> int:
    if interlace == 0:
        return height * (1 + _row_bytes(width, channels, depth))
    total = 0
    for x0, y0, dx, dy in ADAM7:
        w = (width - x0 + dx - 1) // dx if width > x0 else 0
        h = (height - y0 + dy - 1) // dy if height > y0 else 0
        if w and h:
            total += h * (1 + _row_bytes(w, channels, depth))
    return total


def check_png(data: bytes) -> dict:
    """Return the header of a well-formed PNG; raise Malformed otherwise."""
    header = None
    palette = None
    idat = []
    idat_ended = False
    ended = False
    for kind, body in _chunks(data):
        if ended:
            raise Malformed("a chunk follows IEND")
        if header is None:
            if kind != b"IHDR" or len(body) != 13:
                raise Malformed("IHDR is not the first chunk or is not 13 bytes")
            width, height, depth, colour, compression, filtering, interlace = struct.unpack(">IIBBBBB", body)
            if not width or not height:
                raise Malformed("the image has no pixels")
            if colour not in COLOUR_TYPES or depth not in COLOUR_TYPES[colour][1]:
                raise Malformed(f"colour type {colour} at bit depth {depth} is not allowed")
            if compression or filtering or interlace not in (0, 1):
                raise Malformed("an unknown compression, filter or interlace method")
            header = {"width": width, "height": height, "depth": depth, "colour": colour, "interlace": interlace}
            continue
        if kind == b"IHDR":
            raise Malformed("a second IHDR")
        if kind == b"PLTE":
            if palette is not None:
                raise Malformed("a second palette")
            if idat:
                raise Malformed("the palette comes after the image data")
            if header["colour"] in (0, 4):
                raise Malformed("a greyscale image may not carry a palette")
            if len(body) % 3:
                raise Malformed(f"the palette's {len(body)} bytes are not whole three-byte entries")
            entries = len(body) // 3
            if not 1 <= entries <= 256:
                raise Malformed(f"the palette has {entries} entries, not 1 to 256")
            if header["colour"] == 3 and entries > 1 << header["depth"]:
                raise Malformed(f"the palette has {entries} entries, more than bit depth {header['depth']} can index")
            palette = entries
        elif kind == b"IDAT":
            if idat_ended:
                raise Malformed("the image data is split by another chunk")
            idat.append(body)
        else:
            if idat:
                idat_ended = True
            if kind == b"IEND":
                if body:
                    raise Malformed("IEND carries data")
                ended = True
    if header is None:
        raise Malformed("no IHDR")
    if header["colour"] == 3 and palette is None:
        raise Malformed("an indexed image has no palette")
    if not idat:
        raise Malformed("no image data")
    if not ended:
        raise Malformed("no IEND")
    try:
        raw = zlib.decompress(b"".join(idat))
    except zlib.error as error:
        raise Malformed(f"the image data does not inflate: {error}") from error
    channels = COLOUR_TYPES[header["colour"]][0]
    want = _expected_size(header["width"], header["height"], channels, header["depth"], header["interlace"])
    if len(raw) != want:
        raise Malformed(f"the image data is {len(raw)} bytes, not the {want} its header promises")
    return dict(header, palette=palette)


def chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def png(colour: int = 6, side: int = 4, palette: bytes | None = None, palette_after_data: bool = False) -> bytes:
    """A small, otherwise well-formed PNG with an optional PLTE chunk."""
    channels = COLOUR_TYPES[colour][0]
    raw = b"".join(b"\x00" + b"\x00" * (side * channels) for _ in range(side))
    plte = chunk(b"PLTE", palette) if palette is not None else b""
    data = chunk(b"IDAT", zlib.compress(raw))
    body = data + plte if palette_after_data else plte + data
    return SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, colour, 0, 0, 0)) + body + chunk(b"IEND", b"")


TWO_ENTRIES = b"\xff\x00\x00\x00\x00\xff"  # red, blue
INCOMPLETE = TWO_ENTRIES + b"\x00"  # two entries and one byte of a third


class TruecolourPalette(unittest.TestCase):
    """The optional palette of a truecolour image: whole entries pass, a
    trailing partial entry is refused."""

    def test_a_truecolour_png_with_a_valid_optional_palette_is_taken(self):
        for colour in TRUECOLOUR:
            with self.subTest(colour=colour):
                info = check_png(png(colour, palette=TWO_ENTRIES))
                self.assertEqual((info["colour"], info["palette"]), (colour, 2))

    def test_a_truecolour_png_with_an_incomplete_palette_entry_is_refused(self):
        for colour in TRUECOLOUR:
            with self.subTest(colour=colour):
                with self.assertRaisesRegex(Malformed, "not whole three-byte entries"):
                    check_png(png(colour, palette=INCOMPLETE))

    def test_a_truecolour_png_with_no_palette_is_taken(self):
        for colour in TRUECOLOUR:
            with self.subTest(colour=colour):
                self.assertIsNone(check_png(png(colour))["palette"])

    def test_a_truecolour_png_with_an_empty_or_oversized_palette_is_refused(self):
        for body in (b"", b"\x00\x00\x00" * 257):
            with self.subTest(entries=len(body) // 3):
                with self.assertRaisesRegex(Malformed, "not 1 to 256"):
                    check_png(png(6, palette=body))

    def test_a_truecolour_palette_after_the_image_data_is_refused(self):
        with self.assertRaisesRegex(Malformed, "after the image data"):
            check_png(png(6, palette=TWO_ENTRIES, palette_after_data=True))


class OtherPalettes(unittest.TestCase):
    """The palette rules for the other colour types stay as the spec has them."""

    def test_an_indexed_png_with_an_incomplete_palette_entry_is_refused(self):
        with self.assertRaisesRegex(Malformed, "not whole three-byte entries"):
            check_png(png(3, palette=INCOMPLETE))

    def test_an_indexed_png_without_a_palette_is_refused(self):
        with self.assertRaisesRegex(Malformed, "no palette"):
            check_png(png(3))

    def test_a_greyscale_png_with_a_palette_is_refused(self):
        for colour in (0, 4):
            with self.subTest(colour=colour):
                with self.assertRaisesRegex(Malformed, "greyscale"):
                    check_png(png(colour, palette=TWO_ENTRIES))

    def test_a_palette_chunk_with_a_wrong_crc_is_refused(self):
        data = bytearray(png(6, palette=TWO_ENTRIES))
        at = data.index(b"PLTE") + 4
        data[at] ^= 0xFF
        with self.assertRaisesRegex(Malformed, "CRC"):
            check_png(bytes(data))


class ShippedImages(unittest.TestCase):
    """Every PNG a bundled pack ships passes the check, Noto's first."""

    def test_every_shipped_png_is_well_formed(self):
        packs = E.bundled()
        self.assertIn("noto-emoji", [pack["name"] for pack in packs])
        seen = 0
        for name in sorted(os.listdir(E.PACKS_DIR)):
            images = os.path.join(E.PACKS_DIR, name, "images")
            if not os.path.isdir(images):
                continue
            for file in sorted(os.listdir(images)):
                if not file.endswith(".png"):
                    continue
                with open(os.path.join(images, file), "rb") as handle, self.subTest(image=f"{name}/{file}"):
                    info = check_png(handle.read())
                    self.assertEqual(info["width"], info["height"])
                    seen += 1
        self.assertGreater(seen, 0)


if __name__ == "__main__":
    unittest.main()
