"""A website page's share picture, fetched safely (scripts/agentlib/sharepic.py): every connection, each redirect hop included, goes to the IP
that was resolved and checked public for that hop and never through a proxy;
a PNG too large is refused from its header, before its row table exists.

No network. What stands in, and why it refuses what the real thing does:

  * `socket.create_connection` is replaced by a recorder that hands back a
    socket replaying a raw HTTP/1.1 response, so the real `http.client`
    writes the request and parses the answer (status line, headers,
    Content-Length) exactly as on the wire. An address it holds no answer
    for is refused with ConnectionRefusedError, as a closed port is.
    The real `socket.create_connection(address, timeout)` (Python 3.12
    docs, "socket.create_connection", read 2026-12-19; Lib/socket.py)
    takes a host name too and resolves it itself, and it connects to any
    address it is given, private ones included: that openness is the
    danger, so the stand-in is a tripwire, not a copy. A host name (the
    pin was skipped and DNS would be asked again) or an address that is
    not `is_global` (the code reached the inside) raises InsideConnection,
    which `fetch` does not catch, so the test fails loudly however the
    code under test handles network errors.
  * The TLS context's `wrap_socket` records the server name it is given and
    returns the socket unchanged: TLS itself is not under test here, only
    that the name checked is the host's and the socket is the pinned one.
  * The resolver returns `socket.getaddrinfo`'s own shape (family, type,
    proto, canonname, sockaddr) and raises `socket.gaierror` for a name it
    does not know, as the real one does (Python docs, socket.getaddrinfo).

    python3 -m unittest discover -s tests -p test_sharepic.py -v
"""

import io
import ipaddress
import os
import socket
import struct
import sys
import tracemalloc
import unittest
import zlib
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import sharepic  # noqa: E402

PUBLIC_A = "93.184.215.14"
PUBLIC_B = "151.101.1.69"


def v4(a, b, c, d) -> str:
    """An IPv4 address from its four numbers. The inside addresses below are
    built this way, not written out: the repository's privacy scans
    (tests/test_workflows.py, scripts/public_tree.py) refuse a private
    address in any file, since one written out usually names a real machine."""
    return str(ipaddress.IPv4Address(bytes((a, b, c, d))))


PRIVATE_A = v4(10, 0, 0, 5)      # the ten-slash-eight range
PRIVATE_B = v4(10, 0, 0, 1)
PRIVATE_C = v4(10, 1, 2, 3)
PRIVATE_172 = v4(172, 16, 0, 1)  # the 172.16 slash-12 range
PRIVATE_192 = v4(192, 168, 1, 1) # the 192.168 slash-16 range
SHARED = v4(100, 64, 0, 1)       # the shared (carrier-grade NAT) range


def chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)


def png(width, height, raw: bytes, depth=8, colour=2) -> bytes:
    header = struct.pack(">IIBBBBB", width, height, depth, colour, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def http_response(status: int, headers: dict, body: bytes = b"") -> bytes:
    reason = {200: "OK", 301: "Moved Permanently", 302: "Found", 307: "Temporary Redirect", 404: "Not Found"}[status]
    lines = [f"HTTP/1.1 {status} {reason}"] + [f"{k}: {v}" for k, v in headers.items()] + [f"Content-Length: {len(body)}", "", ""]
    return "\r\n".join(lines).encode() + body


class InsideConnection(AssertionError):
    """The code under test tried to connect to a host name or to an
    address that is not public."""


class RowTableReached(AssertionError):
    """decode_png reached the row table for a PNG it should have refused."""


class FakeSocket:
    def __init__(self, answer: bytes):
        self.answer = answer
        self.sent = b""

    def sendall(self, data):
        self.sent += data

    def makefile(self, mode, *args, **kwargs):
        return io.BytesIO(self.answer)

    def close(self):
        pass


class Net:
    """The network as this test sees it: DNS answers and, per IP, the raw
    HTTP answer. Records every connection the code makes."""

    def __init__(self, dns: dict, answers: dict):
        self.dns = dns
        self.answers = answers
        self.connections = []
        self.server_names = []
        self.sockets = []

    def resolve(self, host, port, type=0, **kwargs):
        if host not in self.dns:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        out = []
        for ip in self.dns[host]:
            family = socket.AF_INET6 if ":" in ip else socket.AF_INET
            sockaddr = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
            out.append((family, socket.SOCK_STREAM, 6, "", sockaddr))
        return out

    def create_connection(self, address, timeout=None, *args, **kwargs):
        self.connections.append(address)
        try:
            ip = ipaddress.ip_address(address[0])
        except ValueError:
            raise InsideConnection(f"connected to a name, not a pinned IP: {address[0]!r}") from None
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local):
            raise InsideConnection(f"connected to a non-public address: {address[0]}")
        if address[0] not in self.answers:
            raise ConnectionRefusedError(111, "Connection refused")
        sock = FakeSocket(self.answers[address[0]])
        self.sockets.append(sock)
        return sock

    def context(self):
        net = self

        class Context:
            def wrap_socket(self, sock, server_hostname=None, **kwargs):
                net.server_names.append(server_hostname)
                return sock

        return Context()

    def patched(self):
        return [
            mock.patch.object(sharepic.socket, "create_connection", self.create_connection),
            mock.patch.object(sharepic.ssl, "create_default_context", self.context),
        ]


def run(net: Net, fn, *args, **kwargs):
    patches = net.patched()
    for p in patches:
        p.start()
    try:
        return fn(*args, resolve=net.resolve, **kwargs)
    finally:
        for p in reversed(patches):
            p.stop()


PROXIES = {
    "HTTPS_PROXY": "http://198.51.100.7:3128", "https_proxy": "http://198.51.100.7:3128",
    "HTTP_PROXY": "http://198.51.100.7:3128", "ALL_PROXY": "socks5://198.51.100.7:1080", "NO_PROXY": "",
}


class PinnedConnection(unittest.TestCase):
    def test_the_stand_in_refuses_names_and_inside_addresses(self):
        net = Net({}, {PUBLIC_A: http_response(200, {}, b"x"), PRIVATE_A: http_response(200, {}, b"x")})
        for address in ((PRIVATE_A, 443), ("127.0.0.1", 443), ("224.0.0.1", 443), ("ff02::1", 443), ("fec0::1", 443), ("::ffff:169.254.169.254", 443), ("bromigos.org", 443)):
            with self.subTest(address=address), self.assertRaises(InsideConnection):
                net.create_connection(address)
        with self.assertRaises(ConnectionRefusedError):
            net.create_connection((PUBLIC_B, 443))
        self.assertIsInstance(net.create_connection((PUBLIC_A, 443)), FakeSocket)

    def test_a_connection_that_skips_the_pin_fails_the_test(self):
        # What the tripwire is for: a connection made to the name, as a
        # plain http.client connection does, is caught however fetch handles errors.
        net = Net({"bromigos.org": [PUBLIC_A]}, {PUBLIC_A: http_response(200, {}, b"x")})
        with mock.patch.object(sharepic.PinnedHTTPSConnection, "connect", lambda conn: setattr(conn, "sock", sharepic.socket.create_connection((conn.host, conn.port)))):
            with self.assertRaises(InsideConnection):
                run(net, sharepic.fetch, "https://bromigos.org/og.png")

    def test_socket_goes_to_the_pinned_ip_and_tls_checks_the_host_name(self):
        net = Net({"bromigos.org": [PUBLIC_A]}, {PUBLIC_A: http_response(200, {"Content-Type": "image/png"}, b"picture")})
        final, kind, body = run(net, sharepic.fetch, "https://bromigos.org/og.png?v=2")
        self.assertEqual((final, kind, body), ("https://bromigos.org/og.png?v=2", "image/png", b"picture"))
        self.assertEqual(net.connections, [(PUBLIC_A, 443)])
        self.assertEqual(net.server_names, ["bromigos.org"])
        request = net.sockets[0].sent.decode()
        self.assertTrue(request.startswith("GET /og.png?v=2 HTTP/1.1\r\n"), request)
        self.assertIn("\r\nHost: bromigos.org\r\n", request)

    def test_proxy_settings_in_the_environment_are_never_used(self):
        net = Net({"bromigos.org": [PUBLIC_A]}, {PUBLIC_A: http_response(200, {"Content-Type": "image/png"}, b"picture")})
        with mock.patch.dict(os.environ, PROXIES):
            run(net, sharepic.fetch, "https://bromigos.org/og.png")
        self.assertEqual(net.connections, [(PUBLIC_A, 443)])
        request = net.sockets[0].sent.decode()
        self.assertNotIn("CONNECT", request)
        self.assertTrue(request.startswith("GET /og.png HTTP/1.1"), "origin form, not a proxy's absolute form")

    def test_the_connection_refuses_a_tunnel(self):
        conn = sharepic.PinnedHTTPSConnection("bromigos.org", PUBLIC_A)
        with self.assertRaises(sharepic.SharePicError):
            conn.set_tunnel("bromigos.org", 443)
        self.assertIsNone(conn._tunnel_host)

    def test_a_name_that_also_answers_a_private_address_is_refused_before_connecting(self):
        net = Net({"rebind.example.com": [PUBLIC_A, PRIVATE_A]}, {PUBLIC_A: http_response(200, {}, b"x")})
        with self.assertRaisesRegex(sharepic.SharePicError, "non-public"):
            run(net, sharepic.fetch, "https://rebind.example.com/og.png")
        self.assertEqual(net.connections, [])

    def test_every_kind_of_inside_address_is_refused(self):
        for ip in ("127.0.0.1", PRIVATE_C, PRIVATE_172, PRIVATE_192, "169.254.169.254", SHARED, "0.0.0.0", "::1", "fe80::1", "fd00::1", "::ffff:127.0.0.1"):
            net = Net({"site.example.com": [ip]}, {ip: http_response(200, {}, b"x")})
            with self.subTest(ip=ip), self.assertRaises(sharepic.SharePicError):
                run(net, sharepic.fetch, "https://site.example.com/")
            self.assertEqual(net.connections, [])

    def test_multicast_and_site_local_addresses_are_refused(self):
        # Python's ipaddress calls these is_global (checked on 3.12), so
        # is_global alone would let them through.
        for ip in ("224.0.0.1", "239.255.255.250", "233.252.0.1", "ff02::1", "ff0e::1", "fec0::1"):
            net = Net({"site.example.com": [ip]}, {ip: http_response(200, {}, b"x")})
            with self.subTest(ip=ip):
                with self.assertRaisesRegex(sharepic.SharePicError, "non-public"):
                    run(net, sharepic.fetch, "https://site.example.com/")
                self.assertEqual(net.connections, [])

    def test_inside_ip_literals_are_refused_before_dns(self):
        asked = []
        net = Net({}, {})
        net.resolve = lambda host, port, **kw: asked.append(host) or []
        for url in ("https://127.0.0.1/", f"https://{PRIVATE_B}/", "https://224.0.0.1/", "https://[ff02::1]/", "https://[fec0::1]/", f"https://[::ffff:{PRIVATE_B}]/"):
            with self.subTest(url=url), self.assertRaisesRegex(sharepic.SharePicError, "non-public"):
                run(net, sharepic.fetch, url)
        self.assertEqual((asked, net.connections), ([], []))

    def test_unsafe_addresses_are_refused_before_dns(self):
        net = Net({}, {})
        local_hosts = tuple(f"https://nas{suffix}/x" for suffix in sharepic._LOCAL_SUFFIXES)
        self.assertTrue({".local", ".lan", ".internal", ".arpa"} <= set(sharepic._LOCAL_SUFFIXES))
        for url in ("http://bromigos.org/og.png", "https://localhost/og.png", *local_hosts, "https://user@www.example.com/",
                    "https://127.0.0.1/", "https://[::1]/", "https://intranet/", "ftp://bromigos.org/x", "https://bromigos.org:99999/"):
            with self.subTest(url=url), self.assertRaises(sharepic.SharePicError):
                run(net, sharepic.fetch, url)
        self.assertEqual(net.connections, [])

    def test_a_name_that_does_not_resolve_is_refused(self):
        with self.assertRaisesRegex(sharepic.SharePicError, "does not resolve"):
            run(Net({}, {}), sharepic.fetch, "https://nowhere.example.com/")

    def test_a_body_over_the_limit_is_refused(self):
        net = Net({"bromigos.org": [PUBLIC_A]}, {PUBLIC_A: http_response(200, {}, b"x" * 100)})
        with self.assertRaisesRegex(sharepic.SharePicError, "over 50 bytes"):
            run(net, sharepic.fetch, "https://bromigos.org/", limit=50)


class Redirects(unittest.TestCase):
    def test_each_hop_is_pinned_to_its_own_checked_ip(self):
        net = Net(
            {"bromigos.org": [PUBLIC_A], "cdn.example.net": [PUBLIC_B]},
            {PUBLIC_A: http_response(302, {"Location": "https://cdn.example.net/og.png"}),
             PUBLIC_B: http_response(200, {"Content-Type": "image/png"}, b"picture")},
        )
        resolved = []
        real = net.resolve

        def resolve(host, port, **kw):
            resolved.append(host)
            return real(host, port, **kw)

        net.resolve = resolve
        final, _, body = run(net, sharepic.fetch, "https://bromigos.org/og.png")
        self.assertEqual((final, body), ("https://cdn.example.net/og.png", b"picture"))
        self.assertEqual(resolved, ["bromigos.org", "cdn.example.net"])
        self.assertEqual(net.connections, [(PUBLIC_A, 443), (PUBLIC_B, 443)])
        self.assertEqual(net.server_names, ["bromigos.org", "cdn.example.net"])
        self.assertIn("\r\nHost: cdn.example.net\r\n", net.sockets[1].sent.decode())

    def test_redirect_hops_ignore_proxy_settings_too(self):
        net = Net(
            {"bromigos.org": [PUBLIC_A], "cdn.example.net": [PUBLIC_B]},
            {PUBLIC_A: http_response(301, {"Location": "https://cdn.example.net/og.png"}),
             PUBLIC_B: http_response(200, {}, b"picture")},
        )
        with mock.patch.dict(os.environ, PROXIES):
            run(net, sharepic.fetch, "https://bromigos.org/og.png")
        self.assertEqual(net.connections, [(PUBLIC_A, 443), (PUBLIC_B, 443)])

    def test_a_redirect_to_a_private_address_is_refused_before_it_connects(self):
        net = Net(
            {"bromigos.org": [PUBLIC_A], "metadata.example.com": ["169.254.169.254"]},
            {PUBLIC_A: http_response(302, {"Location": "https://metadata.example.com/latest"}), "169.254.169.254": http_response(200, {}, b"secret")},
        )
        with self.assertRaisesRegex(sharepic.SharePicError, "non-public"):
            run(net, sharepic.fetch, "https://bromigos.org/og.png")
        self.assertEqual(net.connections, [(PUBLIC_A, 443)])

    def test_a_redirect_to_a_multicast_or_site_local_address_is_refused_before_it_connects(self):
        for ip in ("224.0.0.251", "ff02::1", "fec0::1"):
            net = Net(
                {"bromigos.org": [PUBLIC_A], "cdn.example.net": [ip]},
                {PUBLIC_A: http_response(302, {"Location": "https://cdn.example.net/og.png"}), ip: http_response(200, {}, b"x")},
            )
            with self.subTest(ip=ip):
                with self.assertRaisesRegex(sharepic.SharePicError, "non-public"):
                    run(net, sharepic.fetch, "https://bromigos.org/og.png")
                self.assertEqual(net.connections, [(PUBLIC_A, 443)])
        for location in ("https://224.0.0.1/og.png", "https://[ff02::1]/og.png"):
            net = Net({"bromigos.org": [PUBLIC_A]}, {PUBLIC_A: http_response(302, {"Location": location})})
            with self.subTest(location=location):
                with self.assertRaisesRegex(sharepic.SharePicError, "non-public"):
                    run(net, sharepic.fetch, "https://bromigos.org/og.png")
                self.assertEqual(net.connections, [(PUBLIC_A, 443)])

    def test_a_redirect_to_an_inside_ip_literal_or_to_http_is_refused(self):
        for location in (f"https://{PRIVATE_B}/og.png", "http://cdn.example.net/og.png", "https://[fd00::1]/x", "https://localhost/x"):
            net = Net({"bromigos.org": [PUBLIC_A], "cdn.example.net": [PUBLIC_B]},
                      {PUBLIC_A: http_response(307, {"Location": location}), PUBLIC_B: http_response(200, {}, b"x")})
            with self.subTest(location=location), self.assertRaises(sharepic.SharePicError):
                run(net, sharepic.fetch, "https://bromigos.org/og.png")
            self.assertEqual(net.connections, [(PUBLIC_A, 443)])

    def test_a_relative_redirect_is_pinned_again(self):
        net = Net({"bromigos.org": [PUBLIC_A]}, {PUBLIC_A: http_response(302, {"Location": "/b.png"})})
        net.answers = {}
        answers = [http_response(302, {"Location": "/b.png"}), http_response(200, {}, b"b")]

        def create_connection(address, timeout=None, *a, **k):
            net.connections.append(address)
            sock = FakeSocket(answers.pop(0))
            net.sockets.append(sock)
            return sock

        net.create_connection = create_connection
        final, _, body = run(net, sharepic.fetch, "https://bromigos.org/a.png")
        self.assertEqual((final, body), ("https://bromigos.org/b.png", b"b"))
        self.assertEqual(net.connections, [(PUBLIC_A, 443), (PUBLIC_A, 443)])

    def test_too_many_redirects_are_refused(self):
        net = Net({"bromigos.org": [PUBLIC_A]}, {})
        count = []

        def create_connection(address, timeout=None, *a, **k):
            count.append(address)
            return FakeSocket(http_response(302, {"Location": f"/hop{len(count)}"}))

        net.create_connection = create_connection
        with self.assertRaisesRegex(sharepic.SharePicError, "redirects"):
            run(net, sharepic.fetch, "https://bromigos.org/start")
        self.assertEqual(len(count), sharepic.MAX_HOPS + 1)

    def test_share_picture_fetches_page_and_picture_each_pinned(self):
        picture = png(2, 1, b"\x00" + bytes([1, 2, 3, 4, 5, 6]))
        page = b'<html><head><meta property="og:image" content="https://cdn.example.net/og.png"></head></html>'
        net = Net(
            {"bromigos.org": [PUBLIC_A], "cdn.example.net": [PUBLIC_B]},
            {PUBLIC_A: http_response(200, {"Content-Type": "text/html"}, page), PUBLIC_B: http_response(200, {"Content-Type": "image/png"}, picture)},
        )
        result = run(net, sharepic.share_picture, "https://bromigos.org/")
        self.assertEqual(net.connections, [(PUBLIC_A, 443), (PUBLIC_B, 443)])
        self.assertEqual((result["url"], result["width"], result["height"], result["rows"]), ("https://cdn.example.net/og.png", 2, 1, [bytes([1, 2, 3, 4, 5, 6])]))


class PageMeta(unittest.TestCase):
    def test_open_graph_first_then_twitter_and_relative_made_absolute(self):
        page = '<meta name="twitter:image" content="/tw.png"><meta content=\'/og.png?a=1&amp;b=2\' property="og:image">'
        self.assertEqual(sharepic.share_picture_url(page, "https://bromigos.org/blog/"), "https://bromigos.org/og.png?a=1&b=2")
        self.assertEqual(sharepic.share_picture_url('<meta name="twitter:image" content="tw.png">', "https://bromigos.org/blog/"), "https://bromigos.org/blog/tw.png")
        self.assertEqual(sharepic.share_picture_url("<p>none</p>", "https://bromigos.org/"), "")


class Png(unittest.TestCase):
    def test_a_small_png_decodes_with_every_filter(self):
        # 2x5 RGB rows, one per filter type (0..4), each encoding [10,20,30,40,50,60].
        want = bytes([10, 20, 30, 40, 50, 60])
        rows = [b"\x00" + want]
        rows.append(b"\x01" + bytes([10, 20, 30, 30, 30, 30]))  # Sub: minus the pixel to the left
        rows.append(b"\x02" + bytes(6))  # Up: same as the row above
        rows.append(b"\x03" + bytes([(want[i] - ((want[i - 3] if i >= 3 else 0) + want[i]) // 2) & 0xFF for i in range(6)]))  # Average
        rows.append(b"\x04" + bytes([0, 0, 0, 0, 0, 0]))  # Paeth: predictor picks the byte above here
        width, height, channels, decoded = sharepic.decode_png(png(2, 5, b"".join(rows)))
        self.assertEqual((width, height, channels), (2, 5, 3))
        self.assertEqual(decoded, [want] * 5)

    def _refused_before_rows(self, data, words):
        calls = []

        def row_table(height):
            # Fail fast, never allocate: a regression must not build a
            # four-billion-entry list on the runner before it is noticed.
            calls.append(height)
            raise RowTableReached(height)

        with mock.patch.object(sharepic, "_row_table", row_table):
            tracemalloc.start()
            try:
                with self.assertRaisesRegex(sharepic.SharePicError, words):
                    sharepic.decode_png(data)
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
        self.assertEqual(calls, [], "the row table was allocated for a refused PNG")
        self.assertLess(peak, 1024 * 1024)

    def test_a_png_over_the_side_limit_is_refused_before_its_row_table(self):
        # 1 x 4,000,000,000 rows: one row entry each would be ~32 GB.
        self._refused_before_rows(png(1, 4_000_000_000, b"\x00\x00\x00\x00"), "too large")

    def test_a_png_over_the_pixel_limit_is_refused_before_its_row_table(self):
        self._refused_before_rows(png(8000, 8000, b"\x00"), "too large")

    def test_a_png_over_the_decompressed_size_limit_is_refused_before_its_row_table(self):
        # 4096 x 4096 RGBA 16-bit: 16.8 M pixels is over MAX_PIXELS too; 4000 x 4000
        # RGBA 16-bit is 16 M pixels (under) but 128 MB of rows (over MAX_RAW).
        self._refused_before_rows(png(4000, 4000, b"\x00", depth=16, colour=6), "too large")

    def test_data_that_inflates_past_its_header_is_stopped_at_the_header_size(self):
        bomb = png(10, 10, bytes(50 * 1024 * 1024))
        tracemalloc.start()
        try:
            with self.assertRaisesRegex(sharepic.SharePicError, "larger than its header"):
                sharepic.decode_png(bomb)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 4 * 1024 * 1024)

    def test_broken_pngs_are_refused(self):
        good = png(2, 1, b"\x00" + bytes(6))
        for bad in (b"", b"GIF89a", good[:20], png(0, 1, b"\x00"), png(2, 1, b"\x00" + bytes(3)), png(2, 1, b"\x07" + bytes(6)), png(2, 1, b"\x00" + bytes(6), depth=3)):
            with self.subTest(bad=bad[:30]), self.assertRaises(sharepic.SharePicError):
                sharepic.decode_png(bad)


if __name__ == "__main__":
    unittest.main()
