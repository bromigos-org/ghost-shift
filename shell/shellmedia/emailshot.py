"""A picture of an email, for its card on a page (docs/pages.md, "Email cards").

The business's own email HTML (its lifecycle template, as its admin system
previews it) is drawn by headless Chromium into a PNG, the width a mail app
shows, in two layers of safety:

1. `clean` rebuilds the document from an allow-list: layout and text tags and
   their presentational attributes only. Scripts, frames, forms, embedded
   objects, SVG, `<base>`, `<meta>` and `<link>` go with their content; event
   attributes and anything not on the list go; a link keeps its address only
   when it is https or mailto (the picture is inert anyway); an image keeps
   its source only when it is a data image or https on one of the hosts the
   caller allows, otherwise it is drawn as its alt text in a box; CSS loses
   `@import`, `expression(`, bindings and every `url(...)` not allowed.
2. `shoot` draws it with JavaScript off, no service workers, and every request
   refused except a GET of an image on an allowed host. With no hosts allowed
   the page loads nothing at all, so a tracking pixel never fires.

Standard library for `clean`; Playwright (the shell's own) for `shoot`.
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

from . import MediaError

WIDTH = 600
MAX_HEIGHT = 6000
MAX_HTML = 512 * 1024
MAX_HOSTS = 10
LOAD_TIMEOUT_MS = 20000

TAGS = {
    "body", "style", "table", "thead", "tbody", "tfoot", "tr", "td", "th", "caption", "colgroup", "col",
    "div", "span", "p", "br", "hr", "a", "img", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "b", "em", "i", "u", "s", "small",
    "sup", "sub", "ul", "ol", "li", "blockquote", "pre", "code", "center", "font", "section", "header", "footer", "main", "article",
    "figure", "figcaption", "picture", "abbr", "mark", "del", "ins", "big",
}
# Dropped with everything inside them.
DROP = {"title", "script", "noscript", "iframe", "frame", "frameset", "object", "embed", "applet", "form", "input", "button", "select", "option",
        "textarea", "svg", "math", "template", "video", "audio", "canvas", "source", "track", "link", "meta", "base", "portal", "dialog"}
# Of those, the ones with no content: dropped alone, never waited on to close.
DROP_ALONE = {"link", "meta", "base", "source", "track", "input", "embed"}
VOID = {"br", "hr", "img", "col"}
ATTRS = {"style", "class", "width", "height", "align", "valign", "bgcolor", "color", "border", "cellpadding", "cellspacing", "colspan",
         "rowspan", "alt", "title", "href", "src", "dir", "lang", "role", "face", "size", "background", "start", "type"}
HOST_RE = re.compile(r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+")
DATA_IMAGE_RE = re.compile(r"data:image/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/=\s]{1,400000}", re.I)
_URL_RE = re.compile(r"url\(\s*(['\"]?)(.*?)\1\s*\)", re.I | re.S)
_BAD_CSS_RE = re.compile(r"@import[^;]*;?|expression\s*\(|-moz-binding|behavior\s*:|javascript:", re.I)


def check_hosts(hosts) -> tuple:
    """The image hosts a caller allows: lowercase names, at most MAX_HOSTS."""
    out = []
    for host in hosts or ():
        host = (host or "").strip().lower()
        if not HOST_RE.fullmatch(host):
            raise MediaError(f"{host!r} is not a host name")
        out.append(host)
    if len(out) > MAX_HOSTS:
        raise MediaError(f"at most {MAX_HOSTS} image hosts")
    return tuple(out)


def allowed_url(url: str, hosts: tuple, data_ok: bool = True) -> bool:
    url = (url or "").strip()
    if data_ok and DATA_IMAGE_RE.fullmatch(url):
        return True
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and (parts.hostname or "") in hosts and not parts.username and not parts.password


def clean_css(text: str, hosts: tuple) -> str:
    text = _BAD_CSS_RE.sub("", text)
    return _URL_RE.sub(lambda m: m.group(0) if allowed_url(m.group(2), hosts) else "none", text)


class _Cleaner(HTMLParser):
    def __init__(self, hosts: tuple):
        super().__init__(convert_charrefs=True)
        self.hosts = hosts
        self.out: list[str] = []
        self.dropping = 0           # depth inside a dropped element
        self.in_style = False
        self.open: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in DROP:
            if tag not in DROP_ALONE:
                self.dropping += 1
            return
        if self.dropping:
            return
        if tag not in TAGS:
            return              # `html`, `head` and the unknown: their content stays, they go
        kept = []
        alt = ""
        for name, value in attrs:
            name = name.lower()
            value = value or ""
            if name not in ATTRS or name.startswith("on"):
                continue
            if name == "href":
                if not (value.startswith("https://") or value.startswith("mailto:")):
                    continue
            elif name in ("src", "background"):
                if not allowed_url(value, self.hosts):
                    continue
            elif name == "style":
                value = clean_css(value, self.hosts)
            elif name == "alt":
                alt = value
            kept.append(f' {name}="{html.escape(value, quote=True)}"')
        if tag == "img" and not any(k.startswith(" src=") for k in kept):
            # An image that may not load: its words in a box, the size it asked
            # for; a pixel (2 px or less a side) is left out.
            given = {n: v for n, v in attrs if n in ("width", "height")}
            size = {n: int(v) for n, v in given.items() if (v or "").isdigit() and 0 < int(v) <= 2000}
            if any(v <= 2 for v in size.values()) or any((v or "").strip() in ("0", "1", "2") for v in given.values()):
                return
            box = "".join(f"{n}:{v}px;" for n, v in size.items())
            words = html.escape(alt or "image", quote=False)
            self.out.append(f'<span style="display:inline-block;{box}max-width:100%;border:1px dashed #9aa0a6;color:#5f6368;font:12px sans-serif;'
                            f'padding:8px;box-sizing:border-box">{words}</span>')
            return
        if tag == "body":
            # The email's own body, inside ours: a div knows no `bgcolor`, so its colour moves into its style.
            colour = next((v for n, v in attrs if n == "bgcolor" and re.fullmatch(r"#?[0-9A-Za-z]{1,20}", v or "")), None)
            style = next((clean_css(v or "", self.hosts) for n, v in attrs if n == "style"), "")
            if colour:
                style = f"background-color:{colour};{style}"
            kept = [k for k in kept if not k.startswith((" bgcolor=", " style="))] + ([f' style="{html.escape(style, quote=True)}"'] if style else [])
            self.out.append(f"<div data-email-body{''.join(kept)}>")
            self.open.append("body")
            return
        self.out.append(f"<{tag}{''.join(kept)}>")
        if tag == "style":
            self.in_style = True
        if tag not in VOID:
            self.open.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag in DROP:
            return              # `<script/>`: nothing inside to drop
        self.handle_starttag(tag, attrs)
        if tag not in VOID and self.open and self.open[-1] == tag and not self.dropping:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if tag in DROP:
            if tag not in DROP_ALONE and self.dropping:
                self.dropping -= 1
            return
        if self.dropping:
            return
        if tag not in TAGS or tag in VOID or tag not in self.open:
            return
        while self.open:
            last = self.open.pop()
            self.out.append(f"</{'div' if last == 'body' else last}>")
            if last == "style":
                self.in_style = False
            if last == tag:
                break

    def handle_data(self, data):
        if self.dropping:
            return
        self.out.append(clean_css(data, self.hosts).replace("<", "") if self.in_style else html.escape(data, quote=False))

    def handle_comment(self, data):
        return              # conditional comments (`<!--[if mso]>`) go with the rest

    def handle_decl(self, decl):
        return

    def handle_pi(self, data):
        return

    def close(self):
        super().close()
        while self.open:
            last = self.open.pop()
            self.out.append(f"</{'div' if last == 'body' else last}>")


def clean(source: str, hosts=()) -> str:
    """The email's HTML rebuilt from the allow-list, as one document."""
    if not isinstance(source, str) or not source.strip():
        raise MediaError("the email has no HTML")
    if len(source.encode("utf-8")) > MAX_HTML:
        raise MediaError(f"the email's HTML is over {MAX_HTML // 1024} KB")
    cleaner = _Cleaner(check_hosts(hosts))
    cleaner.feed(source)
    cleaner.close()
    body = "".join(cleaner.out)
    policy = "default-src 'none'; style-src 'unsafe-inline'; img-src data:" + "".join(f" https://{h}" for h in cleaner.hosts)
    return (f'<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="{policy}">'
            f'<meta name="viewport" content="width={WIDTH}"><style>html,body{{margin:0;padding:0;background:#ffffff}}</style></head>'
            f"<body>{body}</body></html>")


def shoot(source: str, out: str, hosts=(), width: int = WIDTH, scale: int = 2) -> dict:
    """The cleaned email drawn to a PNG at `out`: {width, height, cut} (cut
    when the email is longer than MAX_HEIGHT and was drawn to that height)."""
    hosts = check_hosts(hosts)
    if not 320 <= width <= 1200 or scale not in (1, 2):
        raise MediaError("width is 320 to 1200, scale 1 or 2")
    document = clean(source, hosts)
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise MediaError("Playwright is not installed in this shell (shell/ensure-media.sh installs it)") from None

    def route(request_route):
        request = request_route.request
        if request.method == "GET" and request.resource_type == "image" and allowed_url(request.url, hosts, data_ok=False):
            request_route.continue_()
        else:
            request_route.abort()

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True, args=["--disable-gpu", "--hide-scrollbars", "--force-color-profile=srgb"])
        except Exception as error:  # noqa: BLE001 - Playwright raises its own Error types
            raise MediaError(f"headless Chromium did not start: {str(error).splitlines()[0][:300]}") from None
        try:
            context = browser.new_context(viewport={"width": width, "height": 800}, device_scale_factor=scale, java_script_enabled=False,
                                          service_workers="block", offline=not hosts)
            context.route("**/*", route)
            page = context.new_page()
            page.set_content(document, wait_until="load", timeout=LOAD_TIMEOUT_MS)
            box = page.locator("body").bounding_box() or {"height": 800}
            height = max(1, min(int(box["height"] + 0.999), MAX_HEIGHT))
            page.screenshot(path=out, clip={"x": 0, "y": 0, "width": width, "height": height}, full_page=True)
            return {"width": width, "height": height, "cut": box["height"] > MAX_HEIGHT}
        except MediaError:
            raise
        except Exception as error:  # noqa: BLE001
            raise MediaError(f"the email could not be drawn: {str(error).splitlines()[0][:300]}") from None
        finally:
            browser.close()
