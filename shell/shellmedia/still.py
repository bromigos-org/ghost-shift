"""A take from one still picture: a screenshot (a test's, or `media shot`'s)
turned into a short video with a slow push-in, so the rest of the kit
(narration, captions, the vertical cut, the loops) works on it as on a
recording.

The picture is someone else's file and is read as hostile, once:

- opened without blocking and checked on the opened descriptor, so a FIFO,
  a device or a directory is refused instead of hanging the command, and a
  file swapped in after the check is never the one read;
- exactly one PNG or JPEG picture: every PNG chunk's CRC checked, no APNG
  animation chunks, a JPEG walked marker by marker to its one end, and not
  one byte after the end (so no second picture, no hidden payload);
- each side from 16 to 8192 pixels, the file at most 32 MiB;
- and those bytes decode, through ffmpeg's standard input, to exactly one
  frame of the size the header declares, with no decoding error (framing
  alone would pass an empty IDAT or a JPEG scan with no picture in it).

The bytes that were checked are the bytes rendered: `load` returns them and
`render` hands the same bytes to ffmpeg on its standard input. No copy is
written and no path is opened again, so nothing on disk can change what
ffmpeg reads.
"""

from __future__ import annotations

import os
import re
import stat
import struct
import zlib

from . import MediaError, ffmpeg

MAX_BYTES = 32 * 1024 * 1024
MIN_SIDE, MAX_SIDE = 16, 8192
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# APNG's chunks: an animated PNG is refused, not flattened to its first frame.
APNG_CHUNKS = {b"acTL", b"fcTL", b"fdAT"}
# The critical chunks PNG defines (a chunk is critical when its first letter is
# upper case, PNG spec section 5.4). Any other critical chunk means the file
# needs something a decoder may not know, so it is refused rather than skipped.
CRITICAL_CHUNKS = {b"IHDR", b"PLTE", b"IDAT", b"IEND"}
BACKGROUND = "0x0b0d12"  # the kit's dark background
FPS = 30
ZOOM = 0.06  # how far the push-in goes over the whole take


class Still:
    """One checked picture: its bytes, its type and its size."""

    def __init__(self, data: bytes, kind: str, width: int, height: int):
        self.data, self.kind, self.width, self.height = data, kind, width, height

    @property
    def ext(self) -> str:
        return ".png" if self.kind == "png" else ".jpg"

    @property
    def demuxer(self) -> str:
        """ffmpeg's reader for this type on a pipe: it reads nothing else."""
        return "png_pipe" if self.kind == "png" else "jpeg_pipe"


def _read(path: str) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOCTTY", 0)
    try:
        fd = os.open(path, flags)
    except OSError as error:
        raise MediaError(f"{path}: cannot open the picture ({error.strerror})") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise MediaError(f"{path}: the picture must be a regular file")
        if info.st_size > MAX_BYTES:
            raise MediaError(f"{path}: a picture is at most {MAX_BYTES // (1024 * 1024)} MiB")
        chunks, total = [], 0
        while True:
            chunk = os.read(fd, min(1024 * 1024, MAX_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > MAX_BYTES:
                raise MediaError(f"{path}: a picture is at most {MAX_BYTES // (1024 * 1024)} MiB")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _side_check(path: str, width: int, height: int) -> None:
    if not (MIN_SIDE <= width <= MAX_SIDE and MIN_SIDE <= height <= MAX_SIDE):
        raise MediaError(f"{path}: each side of the picture must be from {MIN_SIDE} to {MAX_SIDE} pixels (it is {width}x{height})")


def _png(path: str, data: bytes) -> tuple[int, int]:
    at, size, first = len(PNG_SIGNATURE), None, True
    seen_idat = False
    while True:
        if at + 12 > len(data):
            raise MediaError(f"{path}: the PNG ends before its IEND chunk")
        length, kind = struct.unpack(">I4s", data[at:at + 8])
        end = at + 12 + length
        if length > 0x7FFFFFFF or end > len(data):
            raise MediaError(f"{path}: a PNG chunk runs past the end of the file")
        body = data[at + 8:at + 8 + length]
        (crc,) = struct.unpack(">I", data[at + 8 + length:end])
        if zlib.crc32(kind + body) & 0xFFFFFFFF != crc:
            raise MediaError(f"{path}: a PNG chunk's checksum is wrong")
        if first:
            if kind != b"IHDR" or length != 13:
                raise MediaError(f"{path}: a PNG starts with its IHDR chunk")
            size = struct.unpack(">II", body[:8])
            first = False
        elif kind == b"IHDR":
            raise MediaError(f"{path}: the file holds more than one PNG header")
        if kind in APNG_CHUNKS:
            raise MediaError(f"{path}: an animated PNG is not a still picture")
        if not kind[0] & 0x20 and kind not in CRITICAL_CHUNKS:
            raise MediaError(f"{path}: the PNG has a critical chunk this kit does not know ({kind.decode('latin-1')!r})")
        if kind == b"IDAT":
            seen_idat = True
        at = end
        if kind == b"IEND":
            if length:
                raise MediaError(f"{path}: a PNG's IEND chunk is empty (this one carries {length} bytes)")
            break
    if not seen_idat:
        raise MediaError(f"{path}: the PNG has no picture data")
    if at != len(data):
        raise MediaError(f"{path}: there are {len(data) - at} bytes after the picture's end")
    return size


# Start-of-frame markers (C0-CF, less DHT C4, JPG C8 and DAC CC) carry the size.
SOF_MARKERS = set(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}


def _jpeg(path: str, data: bytes) -> tuple[int, int]:
    at, size, scans = 2, None, 0
    n = len(data)
    while True:
        # Fill bytes (FF FF ...) may come before a marker.
        if at >= n or data[at] != 0xFF:
            raise MediaError(f"{path}: the JPEG is broken (no marker where one must be)")
        while at < n and data[at] == 0xFF:
            at += 1
        if at >= n:
            raise MediaError(f"{path}: the JPEG ends before its end marker")
        marker = data[at]
        at += 1
        if marker == 0xD9:  # EOI
            break
        if marker == 0xD8:
            raise MediaError(f"{path}: the file holds more than one JPEG picture")
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue  # no length
        if at + 2 > n:
            raise MediaError(f"{path}: the JPEG ends inside a segment")
        (length,) = struct.unpack(">H", data[at:at + 2])
        if length < 2 or at + length > n:
            raise MediaError(f"{path}: a JPEG segment runs past the end of the file")
        if marker in SOF_MARKERS:
            if size is not None:
                raise MediaError(f"{path}: the file holds more than one JPEG frame")
            if length < 8:
                raise MediaError(f"{path}: the JPEG's frame header is too short")
            height, width = struct.unpack(">HH", data[at + 3:at + 7])
            size = (width, height)
        at += length
        if marker == 0xDA:  # SOS: entropy-coded data up to the next real marker
            if size is None:
                raise MediaError(f"{path}: the JPEG's scan comes before its frame header")
            scans += 1
            start = at
            while True:
                at = data.find(b"\xff", at)
                if at < 0 or at + 1 >= n:
                    raise MediaError(f"{path}: the JPEG ends before its end marker")
                follow = data[at + 1]
                if follow == 0x00 or 0xD0 <= follow <= 0xD7:
                    at += 2
                    continue
                if follow == 0xFF:
                    at += 1
                    continue
                break
            # Not every decoder refuses a scan with no coded data (ffmpeg 9.1 draws grey), so the framing does.
            if at == start:
                raise MediaError(f"{path}: a JPEG scan holds no picture data")
    if size is None or scans == 0:
        raise MediaError(f"{path}: the JPEG has no picture data")
    if at != n:
        raise MediaError(f"{path}: there are {n - at} bytes after the picture's end")
    return size


def inspect(path: str, data: bytes) -> tuple[str, int, int]:
    """The framing checks alone (no decoding): the type and the declared size."""
    if data.startswith(PNG_SIGNATURE):
        kind, (width, height) = "png", _png(path, data)
    elif data.startswith(b"\xff\xd8\xff"):
        kind, (width, height) = "jpeg", _jpeg(path, data)
    else:
        raise MediaError(f"{path}: a still is a PNG or JPEG picture")
    _side_check(path, width, height)
    return kind, width, height


def _decodes(path: str, picture: Still) -> None:
    """Require one decoded frame of the declared dimensions and no errors."""
    try:
        # framecrc writes dimensions and frame records to stdout. The pipe
        # helper captures FFmpeg's error-level stderr separately.
        # Stop after two frames, enough to detect an extra one.
        report, stderr = ffmpeg.pipe(["-xerror", "-f", picture.demuxer, "-i", "pipe:0",
                                   "-frames:v", "2", "-fps_mode", "passthrough",
                                   "-f", "framecrc", "-pix_fmt", "gray", "pipe:1"], picture.data, timeout=300)
    except MediaError as error:
        if "not installed" in str(error):
            raise
        raise MediaError(f"{path}: the picture does not decode ({str(error)[:200]})") from None
    if stderr:
        raise MediaError(f"{path}: the picture does not decode ({stderr.splitlines()[-1][:200]})")
    lines = report.splitlines()
    frames = sum(bool(line) and not line.startswith(b"#") for line in lines)
    if frames != 1:
        raise MediaError(f"{path}: the picture does not decode (expected one frame, got {frames})")
    dimensions = re.search(rb"^#dimensions[ \t]+0:[ \t]*([0-9]+)x([0-9]+)[ \t\r]*$", report, re.MULTILINE)
    if dimensions is None:
        raise MediaError(f"{path}: the picture does not decode (missing decoded dimensions)")
    width, height = map(int, dimensions.groups())
    if width != picture.width:
        raise MediaError(f"{path}: the picture does not decode (decoded width {width}, expected {picture.width})")
    if height != picture.height:
        raise MediaError(f"{path}: the picture does not decode (decoded height {height}, expected {picture.height})")


def load(path: str) -> Still:
    """The picture at `path`, read once and checked (module docstring)."""
    data = _read(path)
    picture = Still(data, *inspect(path, data))
    _decodes(path, picture)
    return picture


def fit(width: int, height: int, box_w: int, box_h: int) -> tuple[int, int]:
    """`width` x `height` scaled to fit inside `box_w` x `box_h`, keeping its
    shape, each side at least 2 pixels and at most the box's."""
    ratio = min(box_w / width, box_h / height)
    return (min(box_w, max(2, round(width * ratio))), min(box_h, max(2, round(height * ratio))))


def render(picture: Still, out: str, seconds: float, size=(1280, 720)) -> dict:
    """A take of `seconds` from a checked picture, its bytes on ffmpeg's
    standard input: fitted into `size` on the kit's dark background, with a
    slow push-in so the loops move. Silent; `cut` adds the narration."""
    if seconds <= 0 or seconds > 900:
        raise MediaError("a take is from 1 second to 15 minutes")
    width, height = size
    frames = max(1, int(round(seconds * FPS)))
    # Fitted at twice the size so the push-in's sub-pixel steps do not judder.
    # The size is worked out here, never by ffmpeg's aspect-ratio rounding,
    # so a very narrow or very flat screenshot keeps both sides at least 2
    # pixels (a 16x8192 one in a 64x36 take would round to 0 wide).
    box_w, box_h = width * 2, height * 2
    fit_w, fit_h = fit(picture.width, picture.height, box_w, box_h)
    # The picture is scaled and laid on the dark background once: transparent
    # pixels show the background, never their hidden colour. Only then is
    # that one frame repeated (`loop`) and pushed in.
    graph = (f"[0:v]scale={fit_w}:{fit_h}:flags=lanczos,format=rgba[fg];"
             f"color=c={BACKGROUND}:s={box_w}x{box_h}:r=1:d=1,format=rgba[bg];"
             f"[bg][fg]overlay=(W-w)/2:(H-h)/2:format=auto,"
             f"loop=loop=-1:size=1,setsar=1,"
             f"zoompan=z='1+{ZOOM}*on/{frames}':d=1:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s={width}x{height}:fps={FPS},"
             "format=yuv420p[v]")
    ffmpeg.pipe(["-f", picture.demuxer, "-i", "pipe:0", "-filter_complex", graph, "-map", "[v]", "-frames:v", str(frames), "-an",
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-r", str(FPS), out], picture.data)
    return {"source": "still", "kind": "still", "seconds": round(ffmpeg.duration(out), 3), "size": list(size)}
