"""The GitHub client's reads over kept-alive connections (agentlib/github.py
`_KeepAlive`, ticket 4146: a profiled Plan opened a new TLS connection for each
of its 4,351 requests). One connection a host and a thread for GET and HEAD,
reused only once the answer before it was read; a connection that went stale
while idle is replaced once; a write keeps a connection of its own, as before."""

import http.client
import http.server
import io
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from agentlib import github as gh_mod  # noqa: E402


class Server:
    """A local HTTP/1.1 server that keeps connections alive and counts them."""

    def __init__(self):
        self.connections, self.requests, self.close_after = 0, [], set()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                outer.connections += 1
                super().setup()

            def log_message(self, *a):
                pass

            def answer(self, status, body, extra=()):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for name, value in extra:
                    self.send_header(name, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            def do_GET(self):
                outer.requests.append((self.command, self.path, self.headers.get("Authorization")))
                if self.path.startswith("/big"):
                    return self.answer(200, json.dumps({"x": "y" * 200000}).encode())
                if self.path.startswith("/missing"):
                    return self.answer(404, b'{"message": "Not Found"}')
                if self.path.startswith("/same"):
                    if self.headers.get("If-None-Match") == '"e1"':
                        self.send_response(304)
                        self.send_header("ETag", '"e1"')
                        self.end_headers()
                        return
                    return self.answer(200, b'{"same": 1}', (("ETag", '"e1"'),))
                if self.path.startswith("/broken"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    self.wfile.write(b"5\r\n{\"a\":\r\nzz\r\n")   # a chunk of 5, then no valid size
                    self.wfile.flush()
                    return
                if self.path.startswith("/bye"):
                    return self.answer(200, json.dumps({"path": self.path}).encode(), (("Connection", "close"),))
                self.answer(200, json.dumps({"path": self.path}).encode())
                if self.path in outer.close_after:
                    self.close_connection = True

            do_HEAD = do_GET

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                outer.requests.append((self.command, self.path, self.headers.get("Authorization")))
                self.answer(201, b'{"made": true}')

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class RealTransport(unittest.TestCase):
    """Real http.client answers over real sockets (plain HTTP: the same pool as HTTPS)."""

    def setUp(self):
        self.server = Server()
        self.addCleanup(self.server.stop)
        self.gh = gh_mod.GitHub("t0ken-for-tests", api=self.server.url, sleep=lambda s: None)
        self.addCleanup(self.gh.close)

    def test_reads_share_one_connection(self):
        for n in range(5):
            self.assertEqual(self.gh.get(f"a/{n}"), {"path": f"/a/{n}"})
        self.assertEqual(self.server.connections, 1)
        self.assertEqual(self.gh._keepalive.opened, 1)

    def test_an_answer_closed_before_its_end_never_shares_its_connection(self):
        opener = urllib.request.build_opener(self.gh._keepalive)
        big = opener.open(urllib.request.Request(self.server.url + "/big"), timeout=5)
        big.read(10)
        big.close()                                  # closed early: the rest is still on the wire
        self.assertTrue(big.early)
        self.assertEqual(self.gh.get("after"), {"path": "/after"}, "its own answer, not the rest of /big")
        self.assertEqual(self.server.connections, 2)

    def test_a_broken_body_never_shares_its_connection(self):
        with self.assertRaises(Exception):
            self.gh.get("broken")
        self.assertEqual(self.gh.get("after"), {"path": "/after"}, "its own answer, not what was left of /broken")
        self.assertEqual(self.server.connections, 2)

    def test_close_closes_the_socket(self):
        self.gh.get("a")
        ((conn, _),) = self.gh._keepalive._kept.values()
        self.assertIsNotNone(conn.sock)
        self.gh.close()
        self.assertIsNone(conn.sock)

    def test_an_answer_read_to_its_end_lets_the_connection_go_on(self):
        self.assertEqual(len(self.gh.get("big")["x"]), 200000)
        self.gh.get("next")
        self.assertEqual(self.server.connections, 1)

    def test_a_connection_the_server_closed_is_replaced_once(self):
        self.server.close_after.add("/first")
        self.gh.get("first")
        self.assertEqual(self.gh.get("second"), {"path": "/second"})
        self.assertEqual(self.server.connections, 2)

    def test_the_servers_connection_close_is_kept(self):
        self.gh.get("bye")
        self.gh.get("after")
        self.assertEqual(self.server.connections, 2)

    def test_an_error_answer_is_an_http_error_and_the_connection_goes_on(self):
        with self.assertRaises(gh_mod.GitHubError) as raised:
            self.gh.get("missing")
        self.assertEqual(raised.exception.status, 404)
        self.assertEqual(self.gh.get("after"), {"path": "/after"})
        self.assertEqual(self.server.connections, 1, "the error's body was read, so its connection goes on")

    def test_a_write_has_a_connection_of_its_own(self):
        self.gh.get("a")
        self.assertEqual(self.gh.request("POST", "made", body={"x": 1}), {"made": True})
        self.gh.get("b")
        self.assertEqual(self.server.connections, 2, "the reads' one, and the write's own")
        self.assertEqual([r[0] for r in self.server.requests], ["GET", "POST", "GET"])

    def test_close_ends_the_kept_connections(self):
        self.gh.get("a")
        self.gh.close()
        self.gh.get("b")
        self.assertEqual(self.server.connections, 2)

    def test_a_proxy_is_left_to_urllib(self):
        handler = self.gh._keepalive
        req = urllib.request.Request("https://api.example/x")
        req.set_proxy("proxy.example:3128", "https")
        with mock.patch.object(urllib.request.HTTPSHandler, "https_open", return_value="stock") as stock:
            self.assertEqual(handler.https_open(req), "stock")
        stock.assert_called_once()


class FakeResponse(io.BytesIO):
    early = False
    will_close = False

    def __init__(self, body=b"{}", status=200):
        super().__init__(body)
        self.status = self.code = status
        self.reason = self.msg = "OK"
        self.headers = http.client.HTTPMessage()

    def isclosed(self):
        return self.closed or self.tell() == len(self.getvalue())

    def close(self):
        if not self.closed and self.tell() != len(self.getvalue()):
            self.early = True
        super().close()

    def info(self):
        return self.headers

    def getcode(self):
        return self.status


class FakeConnection:
    made: list = []
    stale_next = False

    def __init__(self, host, timeout=None, context=None):
        self.host, self.timeout, self.sock, self.sent, self.closed = host, timeout, None, [], False
        FakeConnection.made.append(self)

    def request(self, method, selector, data, headers):
        if FakeConnection.stale_next and self.sent:
            FakeConnection.stale_next = False
            raise http.client.RemoteDisconnected("closed while idle")
        self.sent.append((method, selector, headers.get("Authorization")))

    def getresponse(self):
        return FakeResponse(b'{"ok": true}')

    def close(self):
        self.closed = True


class KeepAlive(unittest.TestCase):
    def setUp(self):
        FakeConnection.made, FakeConnection.stale_next = [], False
        patcher = mock.patch.object(gh_mod._KeepAlive, "connection", FakeConnection)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.gh = gh_mod.GitHub("t0ken-for-tests", sleep=lambda s: None)

    def test_reads_share_one_connection_and_one_context(self):
        for n in range(5):
            self.assertEqual(self.gh.get(f"repos/o/r/issues/{n}"), {"ok": True})
        self.assertEqual(len(FakeConnection.made), 1)
        self.assertEqual(len(FakeConnection.made[0].sent), 5)
        self.assertTrue(all(auth == "Bearer t0ken-for-tests" for _, _, auth in FakeConnection.made[0].sent))

    def test_a_connection_gone_stale_is_replaced_once(self):
        self.gh.get("repos/o/r")
        FakeConnection.stale_next = True
        self.assertEqual(self.gh.get("repos/o/r/issues/1"), {"ok": True})
        self.assertEqual(len(FakeConnection.made), 2)
        self.assertTrue(FakeConnection.made[0].closed)

    def test_an_answer_not_read_to_the_end_is_never_shared(self):
        handler = gh_mod._KeepAlive(gh_mod.ssl.create_default_context())
        opener = urllib.request.build_opener(handler)
        opener.open(urllib.request.Request("https://api.example/a"), timeout=5)   # not read
        opener.open(urllib.request.Request("https://api.example/b"), timeout=5)
        self.assertEqual(len(FakeConnection.made), 2)
        self.assertTrue(FakeConnection.made[0].closed)

    def test_a_write_keeps_its_own_connection(self):
        handler = gh_mod._KeepAlive(gh_mod.ssl.create_default_context())
        with mock.patch.object(urllib.request.HTTPSHandler, "https_open", return_value=FakeResponse()) as own:
            urllib.request.build_opener(handler).open(urllib.request.Request("https://api.example/c", data=b"{}", method="POST"), timeout=5)
        own.assert_called_once()
        self.assertEqual(FakeConnection.made, [], "no kept connection for a write")

    def test_each_thread_its_own_connection(self):
        self.gh.get("repos/o/r")
        thread = threading.Thread(target=lambda: self.gh.get("repos/o/r"))
        thread.start()
        thread.join()
        self.assertEqual(len(FakeConnection.made), 2)

    def test_a_network_error_is_a_url_error_as_before(self):
        def broken(self, *a, **k):
            raise OSError("no route")
        handler = gh_mod._KeepAlive(gh_mod.ssl.create_default_context())
        with mock.patch.object(FakeConnection, "request", broken):
            with self.assertRaises(urllib.error.URLError):
                urllib.request.build_opener(handler).open(urllib.request.Request("https://api.example/d"), timeout=5)

    def test_each_client_its_own_pool(self):
        other = gh_mod.GitHub("another-token", sleep=lambda s: None)
        self.gh.get("repos/o/r")
        other.get("repos/o/r")
        self.assertEqual(len(FakeConnection.made), 2, "one token, one pool")
        self.assertEqual(FakeConnection.made[1].sent[0][2], "Bearer another-token")


if __name__ == "__main__":
    unittest.main()
