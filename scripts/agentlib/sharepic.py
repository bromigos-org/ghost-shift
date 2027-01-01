"""A website page's share picture, fetched safely (ticket 2304, the hardened
part of control#2293 / ticket 609 "Flag a website page whose share picture is
out of date"; no schedule and no ticket filing here).

    share_picture_url(html, base)   the page's og:image / twitter:image, absolute, or ""
    fetch(url)                      (final_url, content_type, body) over https, or SharePicError
    share_picture(page_url)         the page's share picture: {page, url, type, width, height, rows}
    decode_png(data)                (width, height, channels, rows) of a PNG, or SharePicError

Two rules hold every byte that comes in:

1. **Every connection is pinned to a validated public IP.** Each hop, the
   first request and every redirect alike, is checked on its own: https
   only, no user name in it, a host name that is not a local one, and an
   address from DNS that is public (`public`: `is_global`, and not multicast or IPv6 site-local). Every address
   the name resolves to must be public, and the socket is then opened to
   the one checked address, never to the name again, so a second DNS answer
   (rebinding) cannot point the connection somewhere else. TLS still checks
   the certificate against the host name. `http.client` is used directly:
   no `urllib` opener, so `HTTPS_PROXY`, `ALL_PROXY` and the rest of the
   proxy settings are never read, and no hop is tunnelled through anything.
   Redirects are followed by this code, at most MAX_HOPS, each one checked
   again before it connects.

2. **A PNG too large is refused from its header.** The width, height, bit
   depth and colour type in IHDR decide the size of the picture before
   anything is allocated for it: over MAX_SIDE a side, MAX_PIXELS pixels or
   MAX_RAW bytes of filtered rows, it is refused before the row table, the
   output buffer or the decompressor exist. Inflating is also capped: zlib is
   never asked for more than one byte past the size the header promised (the
   byte that shows the data is too long), so a small file that inflates to
   gigabytes stops there. The cap is on inflated data only, not on what the
   decoder holds in all: the inflated buffer stays in memory while each row is
   copied out and unfiltered, so a picture at MAX_RAW holds about twice that.

Everything fetched is other people's data. Standard library only.
"""

from __future__ import annotations

import html
import http.client
import ipaddress
import re
import socket
import ssl
import struct
import urllib.parse
import zlib

MAX_HOPS = 5
MAX_PAGE = 2 * 1024 * 1024
MAX_PICTURE = 8 * 1024 * 1024
MAX_SIDE = 8192
MAX_PIXELS = 16 * 1024 * 1024
MAX_RAW = 64 * 1024 * 1024
TIMEOUT = 15
USER_AGENT = "share-picture/1"

_LOCAL_SUFFIXES = (".local", ".localhost", ".internal", ".svc", ".lan", ".home", ".arpa")
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# Colour type -> channels (PNG 1.2, section 11.2.2), and the bit depths each allows.
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
_DEPTHS = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}


def public(address) -> bool:
    """Is this address one a share picture may be fetched from? Python's
    `is_global` alone is not enough: it calls multicast (224.0.0.0/4,
    ff00::/8) and the deprecated IPv6 site-local range (fec0::/10) global
    (checked on Python 3.12), and neither is a web server on the internet.
    An IPv4-mapped IPv6 address is judged as the IPv4 address it carries."""
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    if address.is_multicast or (isinstance(address, ipaddress.IPv6Address) and address.is_site_local):
        return False
    return address.is_global


class SharePicError(Exception):
    """A share picture that could not be fetched or read, and why."""


# --- addresses ------------------------------------------------------------

def check_url(url: str) -> tuple[str, int, str]:
    """(host, port, path with query) of an https address this code may
    fetch, or SharePicError. The address is checked as written; its DNS
    answer is checked by `pin`."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port or 443
    except ValueError as exc:
        raise SharePicError(f"not an address: {exc}") from None
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme != "https":
        raise SharePicError(f"not https: {parts.scheme or 'no scheme'}")
    if not host or parts.username is not None or parts.password is not None:
        raise SharePicError("no host, or a user name in the address")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None and not public(literal):
        raise SharePicError(f"{host} is a non-public address")
    if literal is None and ("." not in host or host == "localhost" or host.endswith(_LOCAL_SUFFIXES)):
        raise SharePicError(f"not a public host name: {host}")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return host, port, path


def pin(host: str, port: int, resolve=socket.getaddrinfo) -> str:
    """The one public IP a connection to host:port goes to. Every address
    the name resolves to must be public (`public`); one that is not
    refuses the hop, so a name that answers both cannot be used to reach
    the inside."""
    try:
        answers = resolve(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise SharePicError(f"{host} does not resolve: {exc}") from None
    addresses = []
    for answer in answers:
        try:
            address = ipaddress.ip_address(str(answer[4][0]).split("%", 1)[0])
        except (ValueError, IndexError, TypeError):
            raise SharePicError(f"{host} resolved to something that is not an address") from None
        if not public(address):
            raise SharePicError(f"{host} resolves to a non-public address")
        addresses.append(address)
    if not addresses:
        raise SharePicError(f"{host} has no address")
    return str(addresses[0])


# --- the pinned connection ------------------------------------------------

class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """An HTTPS connection to `host` whose socket goes to `ip`, never to an
    address looked up again and never through a proxy or tunnel. The
    certificate is checked against `host` (SNI and hostname check)."""

    def __init__(self, host: str, ip: str, port: int = 443, timeout: float = TIMEOUT, context: ssl.SSLContext | None = None):
        context = context or ssl.create_default_context()
        super().__init__(host, port, timeout=timeout, context=context)
        self.pinned_ip = ip
        self._pinned_context = context

    def set_tunnel(self, *args, **kwargs):  # noqa: D401 - refuse proxies outright
        raise SharePicError("a share picture is never fetched through a proxy")

    def connect(self):
        raw = socket.create_connection((self.pinned_ip, self.port), self.timeout)
        try:
            self.sock = self._pinned_context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def _connect(host: str, ip: str, port: int) -> http.client.HTTPSConnection:
    return PinnedHTTPSConnection(host, ip, port)


def fetch(url: str, limit: int = MAX_PICTURE, resolve=socket.getaddrinfo, connect=_connect) -> tuple[str, str, bytes]:
    """(final address, content type, body) of an https GET, following at
    most MAX_HOPS redirects. Each hop is checked (`check_url`), pinned
    (`pin`) and connected to that IP alone; a body over `limit` bytes, a
    status other than 200, or a redirect without a Location is refused."""
    for _ in range(MAX_HOPS + 1):
        host, port, path = check_url(url)
        ip = pin(host, port, resolve)
        conn = connect(host, ip, port)
        try:
            conn.request("GET", path, headers={"Host": host if port == 443 else f"{host}:{port}", "User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
            response = conn.getresponse()
            status = response.status
            if status in (301, 302, 303, 307, 308):
                location = response.getheader("Location")
                if not location:
                    raise SharePicError(f"redirect {status} without a Location")
                url = urllib.parse.urljoin(url, location.strip())
                continue
            if status != 200:
                raise SharePicError(f"status {status}")
            length = response.getheader("Content-Length")
            if length and length.strip().isdigit() and int(length) > limit:
                raise SharePicError(f"over {limit} bytes")
            body = response.read(limit + 1)
            if len(body) > limit:
                raise SharePicError(f"over {limit} bytes")
            kind = (response.getheader("Content-Type") or "").split(";", 1)[0].strip().lower()
            return url, kind, body
        except (OSError, http.client.HTTPException) as exc:
            raise SharePicError(f"{host}: {type(exc).__name__}: {exc}") from None
        finally:
            conn.close()
    raise SharePicError(f"more than {MAX_HOPS} redirects")


# --- the page -------------------------------------------------------------

_META = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_ATTR = re.compile(r"""([a-zA-Z:_-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")
_KEYS = ("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src")


def share_picture_url(page: str, base: str) -> str:
    """The absolute address of a page's share picture (Open Graph first,
    then Twitter's card), or "" when it names none."""
    found = {}
    for tag in _META.findall(page or ""):
        attrs = {m.group(1).lower(): html.unescape(next(v for v in m.group(2, 3, 4) if v is not None)) for m in _ATTR.finditer(tag)}
        key = (attrs.get("property") or attrs.get("name") or "").strip().lower()
        if key in _KEYS and attrs.get("content", "").strip() and key not in found:
            found[key] = attrs["content"].strip()
    for key in _KEYS:
        if key in found:
            return urllib.parse.urljoin(base, found[key])
    return ""


def share_picture(page_url: str, resolve=socket.getaddrinfo, connect=_connect) -> dict:
    """The share picture of a page: the page and the picture both fetched by
    `fetch` (pinned, every hop). A PNG is decoded by `decode_png`; any other
    picture type is returned without rows."""
    final, _, body = fetch(page_url, MAX_PAGE, resolve, connect)
    url = share_picture_url(body.decode("utf-8", "replace"), final)
    if not url:
        raise SharePicError("the page names no share picture")
    final_picture, kind, data = fetch(url, MAX_PICTURE, resolve, connect)
    result = {"page": final, "url": final_picture, "type": kind, "width": 0, "height": 0, "rows": None}
    if data[:8] == _PNG_SIGNATURE:
        width, height, channels, rows = decode_png(data)
        result.update(type="image/png", width=width, height=height, channels=channels, rows=rows)
    return result


# --- PNG ------------------------------------------------------------------

def png_header(data: bytes) -> tuple[int, int, int, int, int]:
    """(width, height, bit depth, colour type, interlace) from IHDR, checked
    against the limits before anything is allocated for the picture."""
    if data[:8] != _PNG_SIGNATURE or len(data) < 33 or data[12:16] != b"IHDR" or struct.unpack(">I", data[8:12])[0] != 13:
        raise SharePicError("not a PNG")
    width, height, depth, colour, compression, filtering, interlace = struct.unpack(">IIBBBBB", data[16:29])
    if colour not in _CHANNELS or depth not in _DEPTHS[colour] or compression or filtering or interlace not in (0, 1):
        raise SharePicError("a PNG header this reader does not know")
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE):
        raise SharePicError(f"PNG too large: {width}x{height}")
    if width * height > MAX_PIXELS:
        raise SharePicError(f"PNG too large: {width * height} pixels")
    if _raw_size(width, height, depth, colour) > MAX_RAW:
        raise SharePicError("PNG too large once decompressed")
    return width, height, depth, colour, interlace


def _stride(width: int, depth: int, colour: int) -> int:
    return (width * _CHANNELS[colour] * depth + 7) // 8


def _raw_size(width: int, height: int, depth: int, colour: int) -> int:
    return height * (1 + _stride(width, depth, colour))


def _row_table(height: int) -> list:
    """The per-row table (each row's filter type, then its bytes). Its own
    function so a test can see it is never reached for a refused picture."""
    return [None] * height


def decode_png(data: bytes) -> tuple[int, int, int, list[bytes]]:
    """(width, height, channels, rows) of a non-interlaced PNG, each row its
    unfiltered bytes. The header is checked (`png_header`) before the row
    table, the output or the decompressor exist, and the data is inflated to
    at most one byte past the size the header promised; that extra byte
    refuses it. The inflated data and a copy of every row are both held
    until the function returns."""
    width, height, depth, colour, interlace = png_header(data)
    if interlace:
        raise SharePicError("interlaced PNGs are not read")
    stride = _stride(width, depth, colour)
    expected = height * (1 + stride)
    rows = _row_table(height)
    inflate = zlib.decompressobj()
    raw = bytearray()
    i = 8
    while i + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[i:i + 8])
        chunk = data[i + 8:i + 8 + length]
        if len(chunk) != length:
            raise SharePicError("a PNG chunk is cut short")
        if kind == b"IDAT":
            try:
                raw += inflate.decompress(chunk, expected + 1 - len(raw))
            except zlib.error as exc:
                raise SharePicError(f"PNG data does not inflate: {exc}") from None
            if len(raw) > expected or inflate.unconsumed_tail:
                raise SharePicError("PNG data is larger than its header says")
        elif kind == b"IEND":
            break
        i += 12 + length
    if len(raw) != expected:
        raise SharePicError("PNG data is shorter than its header says")
    bpp = max(1, _CHANNELS[colour] * depth // 8)
    previous = bytearray(stride)
    for y in range(height):
        start = y * (1 + stride)
        kind = raw[start]
        line = bytearray(raw[start + 1:start + 1 + stride])
        if kind == 1:
            for x in range(bpp, stride):
                line[x] = (line[x] + line[x - bpp]) & 0xFF
        elif kind == 2:
            for x in range(stride):
                line[x] = (line[x] + previous[x]) & 0xFF
        elif kind == 3:
            for x in range(stride):
                left = line[x - bpp] if x >= bpp else 0
                line[x] = (line[x] + ((left + previous[x]) >> 1)) & 0xFF
        elif kind == 4:
            for x in range(stride):
                a = line[x - bpp] if x >= bpp else 0
                b = previous[x]
                c = previous[x - bpp] if x >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[x] = (line[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 0xFF
        elif kind != 0:
            raise SharePicError(f"PNG row {y} has an unknown filter {kind}")
        rows[y] = bytes(line)
        previous = line
    return width, height, _CHANNELS[colour], rows
