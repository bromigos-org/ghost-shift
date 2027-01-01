"""The admin desk's MCP client is the official SDK's (admin.McpSession;
docs/admin.md): it asks for MCP 2026-07-28 and falls back to the initialize
handshake of the older revisions, every request through the desk's own
`send`. A client secret goes only to a token endpoint its issuer's metadata
names (RFC 8414), a token another issuer says it minted (RFC 9207 `iss`) is
never kept, and a token is kept per issuer and endpoint.

    python3 -m unittest discover -s broker/tests -v
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import admin  # noqa: E402
import mcp_fake  # noqa: E402
import test_admin  # noqa: E402
from test_admin import MCP_URL, SECRET, TOKEN_URL  # noqa: E402

QUERY = {"name": "counts", "tool": "get_counts", "arguments": {"days": 7}, "any_job": True,
         "shape": {"keys": ["days", "total"], "dimensions": {}, "max_items": 10}}
METADATA_URL = "https://admin.example" + mcp_fake.METADATA


def config(**extra):
    return {"businesses": {"example": {"token_url": TOKEN_URL, "mcp_url": MCP_URL, "auth": "basic", "scopes": ["marketing.view"],
                                       "queries": [QUERY], **extra}}}


class Stand(test_admin.FakeAdmin):
    """FakeAdmin with get_counts, an issuer's metadata a test can change, and a
    server that answers 2026-07-28 when `modern`."""

    def __init__(self):
        super().__init__()
        self.answers["get_counts"] = {"days": 7, "total": 5}
        self.metadata, self.modern, self.token_extra = None, False, {}

    def __call__(self, method, url, headers, body, timeout):
        if mcp_fake.METADATA in url and self.metadata is not None:
            self.calls.append((method, url, dict(headers), body))
            return self.metadata(url)
        if url == TOKEN_URL and self.token_extra:
            self.calls.append((method, url, dict(headers), body))
            self.issued += 1
            return 200, {}, json.dumps({"access_token": "opaque-token-" + "t" * 20, "expires_in": 1800, **self.token_extra}).encode()
        if url == MCP_URL and self.modern and body and json.loads(body).get("method") == "server/discover":
            self.calls.append((method, url, dict(headers), body))
            return mcp_fake.login_answer(json.loads(body), "", modern=True)
        if url == MCP_URL and self.modern and body and json.loads(body).get("method") == "tools/call":
            # A 2026-07-28 server keeps no session: answer without asking for one.
            self.calls.append((method, url, dict(headers), body))
            sent = json.loads(body)
            answer = self.answers[sent["params"]["name"]]
            return self.reply(sent["id"], {"content": [{"type": "text", "text": json.dumps(answer)}], "structuredContent": answer,
                                           "resultType": "complete"})
        return super().__call__(method, url, headers, body, timeout)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.makedirs(os.path.join(self.tmp.name, "example"))
        for name, value in (("client_id", "client-id-123"), ("client_secret", SECRET)):
            with open(os.path.join(self.tmp.name, "example", name), "w") as handle:
                handle.write(value + "\n")
        self.fake = Stand()
        self.desk = self.make(config())

    def make(self, data, send=None):
        return admin.AdminDesk(admin.parse_admin_config(json.dumps(data), {"example"}), self.tmp.name, send=send or self.fake)

    def urls(self):
        return [url for _method, url, _headers, _body in self.fake.calls]


class Protocol(Base):
    def test_an_older_server_gets_the_initialize_handshake(self):
        self.assertEqual(self.desk.read("example")["counts"], {"status": "ok", "data": {"days": 7, "total": 5}})
        self.assertEqual(mcp_fake.methods(self.fake.calls, MCP_URL), ["server/discover", "initialize", "notifications/initialized", "tools/call"])
        session = self.desk._session("example", self.desk.sites["example"], time.monotonic() + 60)
        try:
            self.assertEqual(session.protocol, "2025-11-25")
        finally:
            session.close()

    def test_a_2026_07_28_server_gets_stateless_requests(self):
        self.fake.modern = True
        self.assertEqual(self.desk.read("example")["counts"], {"status": "ok", "data": {"days": 7, "total": 5}})
        self.assertEqual(mcp_fake.methods(self.fake.calls, MCP_URL), ["server/discover", "tools/call"])
        (call,) = [(headers, json.loads(body)) for _m, url, headers, body in self.fake.calls if url == MCP_URL and json.loads(body)["method"] == "tools/call"]
        headers, sent = call
        # The per-request envelope and the version header; no session; the token as before.
        self.assertEqual(sent["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"], "2026-07-28")
        self.assertEqual(headers["Mcp-Protocol-Version"], "2026-07-28")
        self.assertNotIn("Mcp-Session-Id", headers)
        self.assertEqual(headers["Authorization"], "Bearer opaque-token-" + "t" * 20)
        self.assertEqual(headers["User-Agent"], "agent-broker")

    def test_each_login_says_the_protocol_it_negotiated(self):
        lines = []
        self.desk.log = lambda **fields: lines.append(fields)
        self.desk.read("example")
        self.assertEqual(self.desk.timings["counts"]["protocol"], "2025-11-25")
        self.fake.modern = True
        self.desk.read("example")
        self.assertEqual(self.desk.timings["counts"]["protocol"], "2026-07-28")
        self.assertEqual([(l["event"], l["result"], l["host"], l.get("protocol")) for l in lines],
                         [("admin_mcp", "opened", "admin.example", "2025-11-25"), ("admin_mcp", "opened", "admin.example", "2026-07-28")])

    def test_a_failed_login_says_why(self):
        lines = []
        self.fake.answers = {}
        real = self.fake

        def send(method, url, headers, body, timeout):
            if url == MCP_URL:
                return 503, {}, b""
            return real(method, url, headers, body, timeout)
        desk = self.make(config(), send)
        desk.log = lambda **fields: lines.append(fields)
        with self.assertRaises(admin.AdminError) as caught:
            desk.read("example")
        self.assertEqual(caught.exception.reason, "initialize_failed")
        self.assertEqual((lines[-1]["result"], lines[-1]["reason"], lines[-1]["status"]), ("failed", "initialize_failed", 503))

    def test_only_the_configured_tool_is_called_never_a_listing(self):
        self.desk.read("example")
        self.assertNotIn("tools/list", mcp_fake.methods(self.fake.calls, MCP_URL))
        self.assertEqual({m for m, url, _h, _b in self.fake.calls if url == MCP_URL}, {"POST"})

    def test_an_answer_over_the_cap_is_too_large(self):
        self.fake.answers["get_counts"] = {"days": 7, "total": 5, "pad": "x" * (admin.MAX_ANSWER_BYTES + 10)}
        self.assertEqual(self.desk.read("example")["counts"], {"status": "failed", "why": "too_large"})

    def test_a_call_with_no_answer_says_timeout_and_the_session_keeps_working(self):
        real = self.fake

        def send(method, url, headers, body, timeout):
            if url == MCP_URL and json.loads(body).get("method") == "tools/call" and json.loads(body)["params"]["name"] == "get_counts":
                raise admin.AdminError("timeout")
            return real(method, url, headers, body, timeout)
        data = config()
        data["businesses"]["example"]["queries"] = [QUERY, {**QUERY, "name": "rules", "tool": "list_dm_rules", "arguments": {},
                                                            "shape": {"keys": ["rules", "count", "enabled", "created_at"], "dimensions": {}, "max_items": 50}}]
        desk = self.make(data, send)
        got = desk.read("example")
        self.assertEqual(got["counts"], {"status": "failed", "why": "timeout"})
        self.assertEqual(got["rules"]["status"], "ok")


class Issuer(Base):
    def test_the_secret_goes_only_to_the_endpoint_its_issuer_names(self):
        self.fake.metadata = lambda url: (200, {}, json.dumps({"issuer": "https://admin.example", "token_endpoint": "https://elsewhere.example/token"}).encode())
        with self.assertRaises(admin.AdminError) as caught:
            self.desk.read("example")
        self.assertEqual(caught.exception.reason, "issuer_endpoint")
        self.assertNotIn(TOKEN_URL, self.urls())

    def test_metadata_for_another_issuer_is_refused(self):
        self.fake.metadata = lambda url: (200, {}, json.dumps({"issuer": "https://evil.example", "token_endpoint": TOKEN_URL}).encode())
        with self.assertRaises(admin.AdminError) as caught:
            self.desk.read("example")
        self.assertEqual(caught.exception.reason, "issuer_mismatch")
        self.assertNotIn(TOKEN_URL, self.urls())

    def test_no_metadata_no_login(self):
        self.fake.metadata = lambda url: (404, {}, b"")
        with self.assertRaises(admin.AdminError) as caught:
            self.desk.read("example")
        self.assertEqual(caught.exception.reason, "issuer_unknown")
        self.assertNotIn(TOKEN_URL, self.urls())

    def test_a_root_issuer_with_its_trailing_slash_is_the_same(self):
        self.fake.metadata = lambda url: (200, {}, json.dumps({"issuer": "https://admin.example/", "token_endpoint": TOKEN_URL}).encode())
        self.assertEqual(self.desk.read("example")["counts"]["status"], "ok")

    def test_a_token_another_issuer_minted_is_never_kept(self):
        self.fake.token_extra = {"iss": "https://evil.example"}
        with self.assertRaises(admin.AdminError) as caught:
            self.desk.read("example")
        self.assertEqual(caught.exception.reason, "token_issuer_mismatch")
        self.assertNotIn(MCP_URL, self.urls())
        with self.assertRaises(admin.AdminError):
            self.desk.read("example")
        self.assertEqual(self.fake.issued, 2)
        # Its own `iss` is fine.
        self.fake.token_extra = {"iss": "https://admin.example"}
        self.assertEqual(self.desk.read("example")["counts"]["status"], "ok")

    def test_an_issuer_with_a_path_has_its_metadata_under_the_well_known_segment(self):
        asked = []

        def metadata(url):
            asked.append(url)
            return 200, {}, json.dumps({"issuer": "https://admin.example/tenant", "token_endpoint": TOKEN_URL}).encode()
        self.fake.metadata = metadata
        desk = self.make(config(issuer="https://admin.example/tenant"))
        self.assertEqual(desk.read("example")["counts"]["status"], "ok")
        self.assertEqual(asked, ["https://admin.example/.well-known/oauth-authorization-server/tenant"])

    def test_metadata_is_read_once_and_a_token_is_kept_per_issuer(self):
        self.desk.read("example")
        self.desk.read("example")
        self.assertEqual((self.urls().count(METADATA_URL), self.fake.issued), (1, 1))
        # The configuration names another issuer for the same endpoint: the
        # token the first issuer minted is not sent; a new login.
        self.fake.metadata = lambda url: (200, {}, json.dumps({"issuer": "https://admin.example/tenant", "token_endpoint": TOKEN_URL}).encode())
        self.desk.sites = admin.parse_admin_config(json.dumps(config(issuer="https://admin.example/tenant")), {"example"})
        self.desk.read("example")
        self.assertEqual(self.fake.issued, 2)

    def test_the_configuration_holds_an_issuer_to_an_address(self):
        for bad in ("admin.example", "ftp://admin.example", "https://admin.example/?x=1", 7):
            with self.assertRaises(admin.AdminConfigError):
                admin.parse_admin_config(json.dumps(config(issuer=bad)), {"example"})
        data = config(connections={"funnel": {"scopes": ["analytics.view"], "issuer": "https://admin.example"}})
        self.assertEqual(admin.parse_admin_config(json.dumps(data), {"example"})["example"].connections["funnel"].issuer, "https://admin.example")


class RealServer(unittest.TestCase):
    """The SDK's own server (2026-07-28 and the handshake on one endpoint),
    over loopback HTTP, reached through the desk's real `send`."""

    @classmethod
    def setUpClass(cls):
        import mcp_types as types
        import uvicorn
        from mcp.server.lowlevel import Server

        async def list_tools(_ctx, _params):
            return types.ListToolsResult(tools=[types.Tool(name="get_counts", inputSchema={"type": "object"})])

        async def call_tool(_ctx, params):
            answer = {"days": params.arguments["days"], "total": 5}
            return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(answer))], structuredContent=answer)

        app = Server("stand-in", version="1", on_list_tools=list_tools, on_call_tool=call_tool).streamable_http_app(json_response=True)
        cls.seen = []

        async def recorded(scope, receive, send):
            if scope["type"] == "http":
                cls.seen.append((scope["method"], {k.decode().lower(): v.decode() for k, v in scope["headers"]}))
            await app(scope, receive, send)
        cls.server = uvicorn.Server(uvicorn.Config(recorded, host="127.0.0.1", port=0, log_level="error", lifespan="on"))
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()
        for _ in range(200):
            if cls.server.started:
                break
            time.sleep(0.05)
        cls.port = cls.server.servers[0].sockets[0].getsockname()[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join(10)

    def test_the_sdks_server_answers_in_2026_07_28(self):
        base = f"http://127.0.0.1:{self.port}"
        data = {"businesses": {"example": {"token_url": base + "/oauth/token", "mcp_url": base + "/mcp", "auth": "basic", "scopes": ["x.view"],
                                           "queries": [QUERY]}}}
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        os.makedirs(os.path.join(tmp.name, "example"))
        for name, value in (("client_id", "client-id-123"), ("client_secret", SECRET)):
            with open(os.path.join(tmp.name, "example", name), "w") as handle:
                handle.write(value + "\n")

        def send(method, url, headers, body, timeout):
            if mcp_fake.METADATA in url:
                return mcp_fake.issuer_answer(url)
            if url == base + "/oauth/token":
                return 200, {}, json.dumps({"access_token": "opaque-token-" + "r" * 20, "expires_in": 600}).encode()
            return admin._send(method, url, headers, body, timeout)
        desk = admin.AdminDesk(admin.parse_admin_config(json.dumps(data), {"example"}), tmp.name, send=send)
        self.assertEqual(desk.read("example")["counts"], {"status": "ok", "data": {"days": 7, "total": 5}})
        session = desk._session("example", desk.sites["example"], time.monotonic() + 60)
        try:
            self.assertEqual(session.protocol, "2026-07-28")
        finally:
            session.close()
        self.assertTrue(self.seen)
        for method, headers in self.seen:
            self.assertEqual((method, headers["authorization"]), ("POST", "Bearer opaque-token-" + "r" * 20))


if __name__ == "__main__":
    unittest.main()
