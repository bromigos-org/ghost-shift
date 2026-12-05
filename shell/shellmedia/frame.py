"""Framed screenshots: a screenshot on a brand frame (docs/media.md, "Framed screenshots").

    spec = frame.Spec(look="ghost", size="docs", window="browser", title="Cards say why they wait",
                      callouts=[frame.Box(40, 80, 300, 60, "The new line")], blurs=[frame.Box(900, 20, 200, 30)])
    frame.make(spec, "shot.png", "framed.png")

A screenshot is placed on a gradient in one of the house looks (or two
colours given), in a plain window or a browser frame, with a title, a
subtitle, a caption, the company's badge, numbered highlight boxes with a
legend, and blurred boxes over private details. With a before picture the
two stand side by side, labelled. Sizes: docs, social, square, story, wide,
or WxH.

Composition is deterministic code, no model: `build_html` turns the spec and
the pictures into one self-contained HTML page (same input, same bytes), and
`render` draws it in the kit's pinned headless Chromium at the exact size,
with every request refused (the page holds its pictures as data URLs and a
policy that allows nothing else), so the same spec gives the same look every
time.

Pictures are hostile input: opened without blocking, checked on the opened
descriptor (a regular file, at most MAX_BYTES), a PNG, JPEG or WebP by its own
header, each side from MIN_SIDE to MAX_SIDE; ffmpeg must then decode those
same bytes, from its standard input, to exactly one frame of the declared
size, and Chromium to that size too, or nothing is written. Text is escaped
and held to one line each; colours are #rrggbb only.

Standard library only; Playwright for the drawing (record.py's launcher) and
ffmpeg for the decode check.
"""

from __future__ import annotations

import base64
import dataclasses
import html
import os
import re
import stat
import struct
import subprocess

from . import MediaError

MAX_BYTES = 16 * 1024 * 1024
MAX_EMBLEM_BYTES = 512 * 1024
MIN_SIDE, MAX_SIDE = 16, 8192
MAX_BOXES = 12
FONT = '"Noto Sans", "DejaVu Sans", "Liberation Sans", sans-serif'
MONO = '"Noto Sans Mono", "DejaVu Sans Mono", "Liberation Mono", monospace'

# The house looks. `ghost` is the Ghost UI's deep green-black (the design
# judge's "our approved look"), `light` its light theme; `dusk` and `ocean`
# for posts that want another mood. from/to: the gradient; ink/muted: text;
# accent: highlights, badges, numbers; chrome: the window's bar.
LOOKS = {
    "ghost": {"from": "#07120d", "to": "#14382a", "ink": "#eaf6ef", "muted": "#9cc2ae", "accent": "#5ee3a1", "chrome": "#0e1f17"},
    "light": {"from": "#f5f8f6", "to": "#d9e8df", "ink": "#0f1f18", "muted": "#4a6357", "accent": "#12885a", "chrome": "#e9efeb"},
    "dusk": {"from": "#140b2b", "to": "#45204f", "ink": "#f3ecff", "muted": "#c3b1d9", "accent": "#ff9bd2", "chrome": "#1d1236"},
    "ocean": {"from": "#05162a", "to": "#0c4a63", "ink": "#e8f6ff", "muted": "#a2c7da", "accent": "#5fd0ff", "chrome": "#0a2236"},
}
SIZES = {"docs": (1600, 1000), "social": (1200, 630), "square": (1080, 1080), "story": (1080, 1920), "wide": (1920, 1080)}
WINDOWS = ("none", "window", "browser")
LIMITS = {"title": 80, "subtitle": 140, "caption": 160, "badge": 32, "url": 80, "label": 24, "callout": 90}
_HEX = re.compile(r"#[0-9a-fA-F]{6}")


@dataclasses.dataclass(frozen=True)
class Box:
    """A rectangle in the picture's own pixels, with an optional line of text
    (a callout's step)."""
    x: int
    y: int
    w: int
    h: int
    text: str = ""


@dataclasses.dataclass
class Spec:
    look: str = "ghost"
    gradient: tuple = ()          # (from, to) or (from, to, angle): overrides the look's
    size: str = "docs"
    window: str = "window"
    url: str = ""
    title: str = ""
    subtitle: str = ""
    caption: str = ""
    badge: str = ""
    callouts: list = dataclasses.field(default_factory=list)
    blurs: list = dataclasses.field(default_factory=list)
    before_blurs: list = dataclasses.field(default_factory=list)
    before_label: str = "Before"
    after_label: str = "After"


@dataclasses.dataclass(frozen=True)
class Picture:
    data: bytes
    mime: str
    width: int
    height: int


# ------------------------------------------------------------------ input

def picture_info(data: bytes) -> tuple[str, int, int] | None:
    """(mime, width, height) of a PNG, JPEG or WebP, by its own header."""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24 and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        return "image/png", width, height
    if data.startswith(b"\xff\xd8"):
        at = 2
        while at + 9 <= len(data):
            if data[at] != 0xFF:
                return None
            marker = data[at + 1]
            if marker == 0xFF:
                at += 1
                continue
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                at += 2
                continue
            length = struct.unpack(">H", data[at + 2:at + 4])[0]
            if length < 2:
                return None
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                height, width = struct.unpack(">HH", data[at + 5:at + 9])
                return "image/jpeg", width, height
            at += 2 + length
        return None
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        chunk = data[12:16]
        if chunk == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
            width, height = struct.unpack("<HH", data[26:30])
            return "image/webp", width & 0x3FFF, height & 0x3FFF
        if chunk == b"VP8L" and data[20] == 0x2F:
            bits = int.from_bytes(data[21:25], "little")
            return "image/webp", (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if chunk == b"VP8X":
            return "image/webp", int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
    return None


def load(path: str, most: int = MAX_BYTES) -> Picture:
    """A picture from a file, checked (the module's docstring)."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0))
    except OSError as error:
        raise MediaError(f"{path}: {error.strerror}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise MediaError(f"{path}: not a regular file")
        if info.st_size > most:
            raise MediaError(f"{path}: larger than {most // 1024} KiB")
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(most + 1)
    finally:
        os.close(fd)
    if len(data) > most:
        raise MediaError(f"{path}: larger than {most // 1024} KiB")
    found = picture_info(data)
    if found is None:
        raise MediaError(f"{path}: a picture is a PNG, JPEG or WebP")
    mime, width, height = found
    if not (MIN_SIDE <= width <= MAX_SIDE and MIN_SIDE <= height <= MAX_SIDE):
        raise MediaError(f"{path}: each side must be {MIN_SIDE} to {MAX_SIDE} px (it says {width}x{height})")
    return Picture(data, mime, width, height)


def parse_size(text: str) -> tuple[int, int]:
    if text in SIZES:
        return SIZES[text]
    match = re.fullmatch(r"([0-9]{2,4})x([0-9]{2,4})", text or "")
    if not match:
        raise MediaError(f"{text!r} is not a size: {', '.join(SIZES)} or WxH")
    width, height = int(match.group(1)), int(match.group(2))
    if not (320 <= width <= 3840 and 320 <= height <= 3840):
        raise MediaError(f"{text}: each side must be 320 to 3840 px")
    return width, height


def parse_box(text: str, with_text: bool) -> Box:
    """`x,y,w,h` or, for a callout, `x,y,w,h:what it shows`."""
    head, _, words = (text or "").partition(":") if with_text else (text or "", "", "")
    try:
        x, y, w, h = (int(v) for v in head.split(","))
    except ValueError:
        raise MediaError(f"{text!r} is not a box like 40,80,300,60" + (" or 40,80,300,60:what it shows" if with_text else "")) from None
    return Box(x, y, w, h, words)


def parse_gradient(text: str) -> tuple:
    parts = [p.strip() for p in (text or "").split(",")]
    if len(parts) not in (2, 3) or not all(_HEX.fullmatch(p) for p in parts[:2]) or (len(parts) == 3 and not re.fullmatch(r"[0-9]{1,3}", parts[2])):
        raise MediaError(f"{text!r} is not a gradient like #07120d,#14382a or #07120d,#14382a,135")
    return tuple(parts[:2]) + ((int(parts[2]) % 360,) if len(parts) == 3 else ())


def _line(text: str, field: str) -> str:
    text = " ".join(re.sub(r"[\x00-\x1f\x7f​-‏‪-‮⁠-⁤﻿]", " ", text or "").split())
    if len(text) > LIMITS[field]:
        raise MediaError(f"the {field} is at most {LIMITS[field]} characters (it has {len(text)})")
    return text


def _check_boxes(boxes: list, picture: Picture, what: str) -> list:
    if len(boxes) > MAX_BOXES:
        raise MediaError(f"at most {MAX_BOXES} {what} boxes")
    out = []
    for box in boxes:
        if box.w < 4 or box.h < 4 or box.x < 0 or box.y < 0 or box.x + box.w > picture.width or box.y + box.h > picture.height:
            raise MediaError(f"the {what} box {box.x},{box.y},{box.w},{box.h} is not inside the {picture.width}x{picture.height} picture")
        out.append(Box(box.x, box.y, box.w, box.h, _line(box.text, "callout")))
    return out


def check(spec: Spec, after: Picture, before: Picture | None = None) -> Spec:
    """The spec, every field checked and cleaned; a MediaError says what is wrong."""
    if spec.look not in LOOKS:
        raise MediaError(f"{spec.look!r} is not a look: {', '.join(LOOKS)}")
    if spec.window not in WINDOWS:
        raise MediaError(f"{spec.window!r} is not a window: {', '.join(WINDOWS)}")
    gradient = parse_gradient(",".join(str(v) for v in spec.gradient)) if spec.gradient else ()
    parse_size(spec.size)
    if before is None and spec.before_blurs:
        raise MediaError("blur boxes for the before picture need a before picture")
    return dataclasses.replace(
        spec, gradient=gradient, url=_line(spec.url, "url"), title=_line(spec.title, "title"), subtitle=_line(spec.subtitle, "subtitle"),
        caption=_line(spec.caption, "caption"), badge=_line(spec.badge, "badge"), before_label=_line(spec.before_label, "label") or "Before",
        after_label=_line(spec.after_label, "label") or "After", callouts=_check_boxes(spec.callouts, after, "callout"),
        blurs=_check_boxes(spec.blurs, after, "blur"), before_blurs=_check_boxes(spec.before_blurs, before, "blur") if before else [])


# ----------------------------------------------------------------- layout

def _px(value: float) -> str:
    return f"{value:.2f}px"


def _pct(part: float, whole: float) -> str:
    return f"{100.0 * part / whole:.4f}%"


def _data_url(picture: Picture) -> str:
    return f"data:{picture.mime};base64," + base64.b64encode(picture.data).decode("ascii")


def _fit(picture: Picture, room_w: float, room_h: float, chrome: float) -> tuple[float, float]:
    """The picture's drawn size inside the room (its window bar included),
    never more than twice its own size."""
    scale = min(room_w / picture.width, max(1.0, room_h - chrome) / picture.height, 2.0)
    return picture.width * scale, picture.height * scale


def _slot(picture: Picture, width: float, height: float, spec: Spec, unit: float, boxes: list, blurs: list, numbered: bool, label: str) -> str:
    esc = html.escape
    chrome = {"none": 0.0, "window": 34 * unit, "browser": 44 * unit}[spec.window]
    radius = 14 * unit
    url = _data_url(picture)
    bar = ""
    if spec.window != "none":
        dots = "".join(f'<i style="background:{c}"></i>' for c in ("#ff5f57", "#febc2e", "#28c840"))
        address = f'<span class="url">{esc(spec.url or "localhost")}</span>' if spec.window == "browser" else ""
        bar = f'<div class="bar" style="height:{_px(chrome)}"><span class="dots">{dots}</span>{address}</div>'
    marks = []
    for box in blurs:
        # A clipped copy of the picture, blurred and tinted, over the box only.
        marks.append(
            f'<div class="blur" style="left:{_pct(box.x, picture.width)};top:{_pct(box.y, picture.height)};'
            f'width:{_pct(box.w, picture.width)};height:{_pct(box.h, picture.height)}">'
            f'<img alt="" src="{url}" style="width:{_pct(picture.width, box.w)};height:{_pct(picture.height, box.h)};'
            f'left:{_pct(-box.x, box.w)};top:{_pct(-box.y, box.h)}"></div>')
    for n, box in enumerate(boxes, 1):
        badge = f'<b class="num">{n}</b>' if numbered else ""
        marks.append(f'<div class="call" style="left:{_pct(box.x, picture.width)};top:{_pct(box.y, picture.height)};'
                     f'width:{_pct(box.w, picture.width)};height:{_pct(box.h, picture.height)}">{badge}</div>')
    tag = f'<div class="label">{esc(label)}</div>' if label else ""
    return (f'<div class="slot">{tag}<div class="win" style="width:{_px(width)};border-radius:{_px(radius)}">{bar}'
            f'<div class="pic" style="width:{_px(width)};height:{_px(height)}"><img class="shot" alt="" src="{url}" '
            f'data-w="{picture.width}" data-h="{picture.height}">{"".join(marks)}</div></div></div>')


def build_html(spec: Spec, after: Picture, before: Picture | None = None) -> tuple[str, tuple[int, int]]:
    """The page and its size. Same spec and pictures, same bytes."""
    spec = check(spec, after, before)
    width, height = parse_size(spec.size)
    look = dict(LOOKS[spec.look])
    angle = 135
    if spec.gradient:
        look["from"], look["to"] = spec.gradient[0].lower(), spec.gradient[1].lower()
        angle = spec.gradient[2] if len(spec.gradient) == 3 else angle
    unit = min(width, height) / 1000.0
    pad = 64 * unit
    title_px, sub_px, cap_px = 50 * unit, 26 * unit, 24 * unit
    header = 0.0
    if spec.badge:
        header += 40 * unit + 14 * unit
    if spec.title:
        header += title_px * 1.25 + 8 * unit
    if spec.subtitle:
        header += sub_px * 1.35
    if header:
        header += 28 * unit
    steps = [b for b in spec.callouts if b.text]
    footer = 0.0
    if steps:
        footer += len(steps) * cap_px * 1.5 + 12 * unit
    if spec.caption:
        footer += cap_px * 1.4 + 8 * unit
    if footer:
        footer += 20 * unit
    room_w, room_h = width - 2 * pad, height - 2 * pad - header - footer
    chrome = {"none": 0.0, "window": 34 * unit, "browser": 44 * unit}[spec.window]
    label_h = 0.0
    slots = []
    if before is not None:
        label_h = 30 * unit + 10 * unit
        gap = 40 * unit
        side = width >= height
        each_w = (room_w - gap) / 2 if side else room_w
        each_h = room_h - label_h if side else (room_h - gap) / 2 - label_h
        bw, bh = _fit(before, each_w, each_h, chrome)
        aw, ah = _fit(after, each_w, each_h, chrome)
        slots.append(_slot(before, bw, bh, spec, unit, [], spec.before_blurs, False, spec.before_label))
        slots.append(_slot(after, aw, ah, spec, unit, spec.callouts, spec.blurs, True, spec.after_label))
        direction = "row" if side else "column"
    else:
        aw, ah = _fit(after, room_w, room_h, chrome)
        slots.append(_slot(after, aw, ah, spec, unit, spec.callouts, spec.blurs, True, ""))
        direction = "row"
    gap = 40 * unit
    esc = html.escape
    head = []
    if spec.badge:
        head.append(f'<div class="badge">{esc(spec.badge)}</div>')
    if spec.title:
        head.append(f'<h1>{esc(spec.title)}</h1>')
    if spec.subtitle:
        head.append(f'<p class="sub">{esc(spec.subtitle)}</p>')
    foot = []
    if steps:
        items = "".join(f'<li><b class="num">{n}</b><span>{esc(b.text)}</span></li>' for n, b in enumerate(spec.callouts, 1) if b.text)
        foot.append(f'<ol class="steps">{items}</ol>')
    if spec.caption:
        foot.append(f'<p class="cap">{esc(spec.caption)}</p>')
    css = f"""
*{{box-sizing:border-box;margin:0;padding:0}}
html,body{{width:{width}px;height:{height}px;overflow:hidden}}
body{{font-family:{FONT};color:{look['ink']};background:linear-gradient({angle}deg,{look['from']},{look['to']});
-webkit-font-smoothing:antialiased;text-rendering:geometricPrecision}}
.glow{{position:absolute;inset:0;background:radial-gradient(ellipse at 20% 0%,{look['accent']}22,transparent 60%)}}
.frame{{position:absolute;inset:{_px(pad)};display:flex;flex-direction:column}}
.head{{height:{_px(header)};flex:none}}
.badge{{display:inline-block;height:{_px(40 * unit)};line-height:{_px(40 * unit)};padding:0 {_px(18 * unit)};border-radius:{_px(20 * unit)};
background:{look['accent']}26;color:{look['accent']};font-weight:700;font-size:{_px(19 * unit)};margin-bottom:{_px(14 * unit)}}}
h1{{font-size:{_px(title_px)};line-height:1.25;font-weight:800;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin-bottom:{_px(8 * unit)}}}
.sub{{font-size:{_px(sub_px)};line-height:1.35;color:{look['muted']};white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.stage{{flex:1;display:flex;flex-direction:{direction};align-items:center;justify-content:center;gap:{_px(gap)};min-height:0}}
.slot{{display:flex;flex-direction:column;align-items:center}}
.label{{height:{_px(30 * unit)};line-height:{_px(30 * unit)};margin-bottom:{_px(10 * unit)};padding:0 {_px(14 * unit)};border-radius:{_px(15 * unit)};
background:{look['chrome']};color:{look['muted']};font-weight:700;font-size:{_px(16 * unit)};text-transform:uppercase;letter-spacing:.08em}}
.win{{overflow:hidden;background:{look['chrome']};box-shadow:0 {_px(24 * unit)} {_px(60 * unit)} rgba(0,0,0,.45),0 0 0 1px rgba(255,255,255,.08)}}
.bar{{display:flex;align-items:center;padding:0 {_px(14 * unit)};gap:{_px(14 * unit)};background:{look['chrome']}}}
.dots{{display:flex;gap:{_px(8 * unit)}}}
.dots i{{display:block;width:{_px(12 * unit)};height:{_px(12 * unit)};border-radius:50%}}
.url{{flex:1;height:{_px(26 * unit)};line-height:{_px(26 * unit)};border-radius:{_px(13 * unit)};padding:0 {_px(14 * unit)};
background:rgba(127,127,127,.16);color:{look['muted']};font:{_px(14 * unit)} {MONO};white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.pic{{position:relative;overflow:hidden}}
.pic>img.shot{{display:block;width:100%;height:100%}}
.blur{{position:absolute;overflow:hidden}}
.blur img{{position:absolute;max-width:none;filter:blur({_px(max(8.0, 18 * unit))})}}
.blur::after{{content:"";position:absolute;inset:0;background:{look['chrome']}8c}}
.call{{position:absolute;border:{_px(3 * unit)} solid {look['accent']};border-radius:{_px(8 * unit)};box-shadow:0 0 0 {_px(4 * unit)} {look['accent']}33}}
.num{{display:inline-flex;align-items:center;justify-content:center;width:{_px(30 * unit)};height:{_px(30 * unit)};border-radius:50%;
background:{look['accent']};color:{look['from']};font-weight:800;font-size:{_px(17 * unit)};flex:none}}
.call>.num{{position:absolute;left:{_px(-15 * unit)};top:{_px(-15 * unit)}}}
.foot{{height:{_px(footer)};flex:none;padding-top:{_px(20 * unit)}}}
.steps{{list-style:none;margin-bottom:{_px(8 * unit)}}}
.steps li{{display:flex;align-items:center;gap:{_px(12 * unit)};height:{_px(cap_px * 1.5)};font-size:{_px(cap_px * 0.9)}}}
.steps span{{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.cap{{font-size:{_px(cap_px)};line-height:1.4;color:{look['muted']};white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
"""
    page = ("<!doctype html><html><head><meta charset=\"utf-8\">"
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; img-src data:; style-src 'unsafe-inline'\">"
            f"<style>{css}</style></head><body><div class=\"glow\"></div><div class=\"frame\">"
            f"<div class=\"head\">{''.join(head)}</div><div class=\"stage\">{''.join(slots)}</div>"
            f"<div class=\"foot\">{''.join(foot)}</div></div></body></html>")
    return page, (width, height)


# ----------------------------------------------------------------- drawing

# Every picture decoded (its size, or null when the browser cannot decode
# it), once the page's fonts are ready.
_DECODE_JS = """async () => {
  await document.fonts.ready;
  return Promise.all(Array.from(document.images).map(i => i.decode().then(
    () => [i.naturalWidth, i.naturalHeight, Number(i.dataset.w || i.naturalWidth), Number(i.dataset.h || i.naturalHeight)], () => null)));
}"""


def render(page_html: str, size: tuple[int, int], out_path: str) -> str:
    """Draws the page headless at exactly `size` into a PNG. Every request
    the page might make is refused; a picture Chromium cannot decode to its
    declared size writes nothing."""
    from .record import _launch, _playwright  # noqa: PLC0415 - Playwright only when drawing

    width, height = size
    with _playwright()() as p:
        browser = _launch(p)
        try:
            context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=1, java_script_enabled=True,
                                          offline=True, color_scheme="dark")
            context.route("**/*", lambda route: route.abort())
            page = context.new_page()
            page.set_content(page_html, wait_until="load", timeout=30000)
            for found in page.evaluate(_DECODE_JS):
                if not found:
                    raise MediaError("the picture does not decode in the browser")
                natural_w, natural_h, declared_w, declared_h = found
                if (natural_w, natural_h) != (declared_w, declared_h):
                    raise MediaError(f"a picture decodes to {natural_w}x{natural_h}, not the {declared_w}x{declared_h} its header says")
            os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
            page.screenshot(path=out_path + ".part.png", type="png", animations="disabled", caret="hide",
                            clip={"x": 0, "y": 0, "width": width, "height": height})
            os.replace(out_path + ".part.png", out_path)
        finally:
            browser.close()
    return out_path


_PIPES = {"image/png": "png_pipe", "image/jpeg": "jpeg_pipe", "image/webp": "webp_pipe"}


def decodes(picture: Picture, timeout: int = 60) -> None:
    """The picture decodes, whole, to exactly one frame of the size its header
    declared: ffmpeg reads the same bytes on its standard input (no path) and
    must log no error. A browser draws a broken picture as a blank one without
    a word, so this is asked first."""
    from . import ffmpeg  # noqa: PLC0415

    command = [ffmpeg._binary("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error", "-xerror", "-f", _PIPES[picture.mime],  # noqa: SLF001
               "-i", "pipe:0", "-frames:v", "2", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"]
    try:
        done = subprocess.run(command, input=picture.data, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise MediaError(f"the picture took longer than {timeout} s to decode") from None
    if done.returncode != 0 or done.stderr.strip() or len(done.stdout) != picture.width * picture.height:
        raise MediaError(f"the picture does not decode to one {picture.width}x{picture.height} frame")


def make(spec: Spec, after_path: str, out_path: str, before_path: str = "", html_path: str = "") -> dict:
    """Load, check, compose and draw: the framed PNG at `out_path`.
    Returns {path, width, height}."""
    after = load(after_path)
    before = load(before_path) if before_path else None
    page_html, size = build_html(spec, after, before)
    for picture in filter(None, (after, before)):
        decodes(picture)
    if html_path:
        with open(html_path, "w", encoding="utf-8") as handle:
            handle.write(page_html)
    render(page_html, size, out_path)
    return {"path": out_path, "width": size[0], "height": size[1]}
