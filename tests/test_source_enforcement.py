"""Aggregates only, from every connected source (docs/admin.md, "Aggregates
only, from every source"; control#5439).

Every kind of source the broker reads for a business (its own admin system
over MCP, another system it connected with its own MCP server, an API read
over http, a Google Analytics report) answers aggregates only. The source is
the first line (allow-listed aggregate tools, views or reports); the broker is
the second: whatever a source sends, an answer that could name a person is
refused whole, for a scheduled job's read and for a page read alike, and the
person's value never leaves the broker, not in the result and not in its log.
The same source's aggregate answer passes, so the refusal is the answer's
doing, not the source's.

The stand-ins refuse what the real things refuse:
- the OAuth token endpoint: only `grant_type=client_credentials`, only the
  configured client (RFC 6749 sections 4.4 and 5.2: `unsupported_grant_type`,
  `invalid_client` with 401), and its issuer's metadata (RFC 8414) through
  broker/tests/mcp_fake.py, as every admin test;
- an MCP server: no call without its bearer token (401), the login half from
  broker/tests/mcp_fake.py, and a tool it does not have is a JSON-RPC error -32602 (MCP
  specification, "Tools", "Error handling": "Unknown tools", read
  2026-12-24 at modelcontextprotocol.io/specification/2025-06-18/server/tools),
  and so are arguments its tool's inputSchema does not take ("Invalid
  arguments", the same section);
- the http API: GET only (405), its bearer token only (401), the one path it
  serves (404), and only the query string the broker sends it (400);
- the Google Analytics Data API: POST to `v1beta/properties/<id>:runReport`
  only (404 elsewhere), a bearer token only (401), the answer in the shape
  of developers.google.com/analytics/devguides/reporting/data/v1/rest/v1beta/RunReportResponse
  (read 2026-12-24); broker/tests/test_ga4.py holds the same shape.
Nothing real is called.

    python3 -m unittest discover -s tests -p test_source_enforcement.py -v
"""

import base64
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# The broker's admin desk and the broker tests' MCP stand-in; this file adds
# nothing to broker/. broker/tests comes off the path again once mcp_fake is
# in: left first on it, it would hide tests/' own modules of the same name
# from every module discovered after this one (test_tick_github found
# broker/tests' copy, which failed to import, in CI on control#6003).
BROKER_TESTS = os.path.join(ROOT, "broker", "tests")
sys.path.insert(0, os.path.join(ROOT, "broker"))
sys.path.insert(0, BROKER_TESTS)
try:
    import mcp_fake  # noqa: E402
finally:
    sys.path.remove(BROKER_TESTS)

import admin  # noqa: E402

TOKEN_URL, ADMIN_MCP = "https://admin.example/oauth/token", "https://admin.example/mcp"
STUDIO_MCP, SHOP_API = "https://studio.example/mcp", "https://shop.example/api"
GA4_RUN = "https://analyticsdata.googleapis.com/v1beta/properties/412345678:runReport"
# Stand-in credentials, built at run time like every admin test's.
CLIENT_ID, CLIENT_SECRET = "client-id-acme", "stand-in-secret-" + "s" * 24
STUDIO_TOKEN, SHOP_TOKEN, GOOGLE_TOKEN = "studio-bearer-" + "b" * 24, "shop-bearer-" + "b" * 24, "google-bearer-" + "g" * 24
MINTED = "minted-access-" + "t" * 24

PAGE = {"params": {"days": [7, 30]}, "audience": "members", "min_group": 3}
CONFIG = {"businesses": {"acme": {
    "token_url": TOKEN_URL, "mcp_url": ADMIN_MCP, "auth": "basic", "scopes": ["marketing.view"],
    "connections": {"studio": {"auth": "token", "mcp_url": STUDIO_MCP},
                    "shop": {"auth": "token", "api_url": SHOP_API},
                    "analytics": {"auth": "google", "property": "412345678"}},
    "queries": [
        # The business's own admin system, over MCP.
        {"name": "signups", "tool": "signup_counts", "arguments": {"days": 7}, "any_job": True,
         "shape": {"keys": ["days", "date", "signups", "total"], "max_items": 100}, "page": dict(PAGE, counts=["signups"])},
        # Another system the business connected, with its own MCP server.
        {"name": "renders", "tool": "render_counts", "connection": "studio", "arguments": {"days": 7}, "any_job": True,
         "shape": {"keys": ["days", "date", "renders"], "max_items": 100}, "page": dict(PAGE, counts=["renders"])},
        # An API read over http.
        {"name": "orders", "tool": "order_counts", "via": "http", "path": "/v1/counts/orders", "connection": "shop",
         "arguments": {"days": 7}, "any_job": True,
         "shape": {"keys": ["days", "date", "orders"], "max_items": 100}, "page": dict(PAGE, counts=["orders"])},
        # A Google Analytics report.
        {"name": "channels", "via": "ga4", "connection": "analytics", "any_job": True,
         "report": {"dimensions": ["date", "sessionDefaultChannelGroup"], "metrics": ["sessions", "activeUsers"], "days": 7, "limit": 50},
         "page": {"audience": "members", "min_group": 3, "counts": ["sessions", "activeUsers"]}},
    ]}}}

# A person, as a source might start to send one: never to leave the broker.
PERSON, EMAIL = "Jane Doe", "jane.doe@mail.example"

AGGREGATE = {
    "signup_counts": {"days": [{"date": "2026-12-20", "signups": 41}, {"date": "2026-12-21", "signups": 37}], "total": 78},
    "render_counts": {"days": [{"date": "2026-12-20", "renders": 120}]},
    "order_counts": {"days": [{"date": "2026-12-20", "orders": 12}]},
}
# Person-level answers, one way each a source could leak a person: a field
# the shape does not name, a person's name where a date stands, a row that
# is one customer.
PERSON_LEVEL = {
    "signup_counts": {"days": [{"date": "2026-12-20", "signups": 1, "email": EMAIL}], "total": 1},
    "render_counts": {"days": [{"date": PERSON, "renders": 1}]},
    "order_counts": {"days": [{"date": "2026-12-20", "orders": 1, "customer": {"name": PERSON, "email": EMAIL}}]},
}


def ga4_answer(rows):
    return {"dimensionHeaders": [{"name": "date"}, {"name": "sessionDefaultChannelGroup"}],
            "metricHeaders": [{"name": "sessions", "type": "TYPE_INTEGER"}, {"name": "activeUsers", "type": "TYPE_INTEGER"}],
            "rows": [{"dimensionValues": [{"value": d}, {"value": c}], "metricValues": [{"value": str(s)}, {"value": str(u)}]}
                     for d, c, s, u in rows],
            "rowCount": len(rows), "kind": "analyticsData#runReport"}


GA4_AGGREGATE = ga4_answer([("20261220", "Organic Search", 41, 37)])
# One visitor's row, and a row whose channel is a person's address.
GA4_PERSON_LEVEL = ga4_answer([("20261220", "Referral", 1, 1), ("20261220", EMAIL + "\x07", 50, 40)])


def days_only(arguments):
    """True for exactly {"days": <integer 1 to 90>}: the one argument every
    stand-in source takes (CONFIG's queries send {"days": 7})."""
    return (isinstance(arguments, dict) and set(arguments) == {"days"} and type(arguments["days"]) is int
            and 1 <= arguments["days"] <= 90)


class Sources:
    """Every source's stand-in, behind the broker's one sender."""

    def __init__(self):
        self.answers = dict(AGGREGATE)
        self.ga4 = GA4_AGGREGATE
        self.calls, self.tools = [], []

    @staticmethod
    def json(status, data, extra=None):
        return status, {"Content-Type": "application/json", **(extra or {})}, json.dumps(data).encode()

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url))
        issuer = mcp_fake.issuer_answer(url)
        if issuer:
            return issuer
        if url == TOKEN_URL:
            return self.token(method, headers, body)
        if url in (ADMIN_MCP, STUDIO_MCP):
            return self.mcp(url, method, headers, body)
        if url.startswith(SHOP_API):
            return self.shop(method, url, headers)
        if url.startswith("https://analyticsdata.googleapis.com/"):
            return self.analytics(method, url, headers, body)
        return 404, {}, b"not found"

    def token(self, method, headers, body):
        if method != "POST":
            return 405, {}, b""
        form = urllib.parse.parse_qs((body or b"").decode())
        if form.get("grant_type") != ["client_credentials"]:
            return self.json(400, {"error": "unsupported_grant_type"})
        expected = "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
        if headers.get("Authorization") != expected:
            return self.json(401, {"error": "invalid_client"})
        return self.json(200, {"access_token": MINTED, "token_type": "Bearer", "expires_in": 1800})

    def mcp(self, url, method, headers, body):
        bearer = MINTED if url == ADMIN_MCP else STUDIO_TOKEN
        if method != "POST":
            return 405, {}, b""
        if headers.get("Authorization") != f"Bearer {bearer}":
            return self.json(401, {"error": "invalid_token"})
        sent = json.loads(body)
        login = mcp_fake.login_answer(sent, "sess-" + ("admin" if url == ADMIN_MCP else "studio"))
        if login:
            return login
        if sent.get("method") != "tools/call":
            return self.json(200, {"jsonrpc": "2.0", "id": sent.get("id"), "error": {"code": -32601, "message": "Method not found"}})
        tool = sent["params"]["name"]
        self.tools.append((url, tool, sent["params"].get("arguments")))
        served = ("signup_counts",) if url == ADMIN_MCP else ("render_counts",)
        if tool not in served:
            return self.json(200, {"jsonrpc": "2.0", "id": sent["id"], "error": {"code": -32602, "message": f"Unknown tool: {tool}"}})
        # Invalid arguments are a protocol error too (the MCP specification,
        # 2025-06-18, server/tools, "Error Handling": "Protocol Errors: Standard
        # JSON-RPC errors for issues like: Unknown tools, Invalid arguments";
        # read 2026-12-25 at github.com/modelcontextprotocol/modelcontextprotocol,
        # docs/specification/2025-06-18/server/tools.mdx). Each tool's
        # inputSchema here takes one required integer `days`, 1 to 90, nothing else.
        if not days_only(sent["params"].get("arguments")):
            return self.json(200, {"jsonrpc": "2.0", "id": sent["id"], "error": {"code": -32602, "message": "Invalid params"}})
        data = self.answers[tool]
        return mcp_fake.reply(sent["id"], {"content": [{"type": "text", "text": json.dumps(data)}], "structuredContent": data})

    def shop(self, method, url, headers):
        if method != "GET":
            return 405, {}, b""
        if headers.get("Authorization") != f"Bearer {SHOP_TOKEN}":
            return self.json(401, {"error": "invalid_token"})
        parts = urllib.parse.urlsplit(url)
        if parts.path != "/api/v1/counts/orders":
            return self.json(404, {"error": "not_found"})
        # The API takes what the broker sends it and nothing else: the query's
        # arguments as the query string (docs/admin.md, "Another connected
        # system, and http reads"; broker/admin.py, the `http` read's urlencode),
        # here `days` once, an integer 1 to 90. Anything else is a 400.
        try:
            query = urllib.parse.parse_qs(parts.query, keep_blank_values=True, strict_parsing=bool(parts.query))
        except ValueError:
            return self.json(400, {"error": "bad_query"})
        if set(query) != {"days"} or len(query["days"]) != 1 or not query["days"][0].isdigit() \
                or not days_only({"days": int(query["days"][0])}):
            return self.json(400, {"error": "bad_query"})
        return self.json(200, self.answers["order_counts"])

    def analytics(self, method, url, headers, body):
        if method != "POST" or url != GA4_RUN:
            return self.json(404, {"error": {"code": 404, "status": "NOT_FOUND"}})
        if headers.get("Authorization") != f"Bearer {GOOGLE_TOKEN}":
            return self.json(401, {"error": {"code": 401, "status": "UNAUTHENTICATED"}})
        return self.json(200, self.ga4)


class Desk(unittest.TestCase):
    """One broker desk over every source's stand-in; the classes below test it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for folder, files in (("acme", {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET}),
                              ("acme@studio", {"token": STUDIO_TOKEN}), ("acme@shop", {"token": SHOP_TOKEN})):
            os.makedirs(os.path.join(self.tmp.name, folder))
            for name, value in files.items():
                with open(os.path.join(self.tmp.name, folder, name), "w", encoding="ascii") as handle:
                    handle.write(value + "\n")
        self.sources = Sources()
        self.lines = []
        self.desk = admin.AdminDesk(admin.parse_admin_config(json.dumps(CONFIG), {"acme"}), self.tmp.name, send=self.sources,
                                    log=self.lines.append)
        self.desk.google_token = lambda business, scope: GOOGLE_TOKEN

    def person_level(self):
        self.sources.answers = dict(PERSON_LEVEL)
        self.sources.ga4 = GA4_PERSON_LEVEL

    def assertNoPerson(self, result):
        said = json.dumps(result) + json.dumps(self.lines, default=str)
        for value in (PERSON, EMAIL, "jane"):
            self.assertNotIn(value, said)


class McpSources(Desk):
    """The business's admin system and another system's MCP server. These go
    through the official MCP SDK's client, so they need the broker's pinned
    dependencies (broker/requirements.txt, as broker.yml installs them)."""

    def test_aggregate_answers_pass(self):
        read = self.desk.read("acme", ["signups", "renders"])
        self.assertEqual({name: r["status"] for name, r in read.items()}, {"signups": "ok", "renders": "ok"})
        self.assertEqual(read["signups"]["data"]["total"], 78)
        for source in ("admin.signups", "studio.renders"):
            self.assertEqual(self.desk.read_for_page("acme", source, {}, 20)["status"], "ok", source)

    def test_a_person_level_answer_is_refused_whole_for_a_job(self):
        self.person_level()
        read = self.desk.read("acme", ["signups", "renders"])
        self.assertEqual(read["signups"], {"status": "refused", "why": "$.days[0].email: a field the shape does not name"})
        self.assertEqual(read["renders"], {"status": "refused", "why": "$.days[0].date: free text, which could name a person"})
        # Refused whole: no part of the answer (not even its counts) goes on.
        for name in ("signups", "renders"):
            self.assertNotIn("data", read[name], name)
        self.assertNoPerson(read)

    def test_a_person_level_answer_is_refused_for_a_page(self):
        self.person_level()
        for source in ("admin.signups", "studio.renders"):
            result = self.desk.read_for_page("acme", source, {"days": 30}, 20)
            self.assertEqual(result["status"], "refused", source)
            self.assertNotIn("data", result, source)
            self.assertNoPerson(result)

    def test_a_small_count_in_a_page_reading_never_describes_one_or_two_people(self):
        self.sources.answers["signup_counts"] = {"days": [{"date": "2026-12-20", "signups": 2}], "total": 2}
        result = self.desk.read_for_page("acme", "admin.signups", {}, 20)
        self.assertEqual(result["data"]["days"][0]["signups"], "<3")

    def test_the_broker_calls_only_the_configured_tools(self):
        self.desk.read("acme", ["signups", "renders"])
        self.assertEqual(sorted(self.sources.tools), [(ADMIN_MCP, "signup_counts", {"days": 7}), (STUDIO_MCP, "render_counts", {"days": 7})])


class HttpAndAnalyticsSources(Desk):
    """An API read over http and a Google Analytics report: the broker's own
    sender, no MCP client, so these run with the standard library alone."""

    def test_aggregate_answers_pass(self):
        read = self.desk.read("acme", ["orders", "channels"])
        self.assertEqual({name: r["status"] for name, r in read.items()}, {"orders": "ok", "channels": "ok"})
        self.assertEqual(read["orders"]["data"]["days"][0]["orders"], 12)
        self.assertEqual(read["channels"]["data"]["rows"][0]["activeUsers"], 37)
        for source in ("shop.orders", "analytics.channels"):
            self.assertEqual(self.desk.read_for_page("acme", source, {}, 20)["status"], "ok", source)

    def test_a_person_level_http_answer_is_refused_whole_for_a_job_and_a_page(self):
        self.person_level()
        read = self.desk.read("acme", ["orders"])
        self.assertEqual(read["orders"], {"status": "refused", "why": "$.days[0].customer: a field the shape does not name"})
        page = self.desk.read_for_page("acme", "shop.orders", {"days": 30}, 20)
        self.assertEqual(page["status"], "refused")
        for result in (read["orders"], page):
            self.assertNotIn("data", result)
        self.assertNoPerson([read, page])

    def test_a_google_analytics_report_never_lets_one_visitor_or_a_persons_text_out(self):
        # A row of fewer than three people is dropped inside the broker; with
        # the other row's control character the whole report is refused.
        self.person_level()
        for result in (self.desk.read("acme", ["channels"])["channels"], self.desk.read_for_page("acme", "analytics.channels", {}, 20)):
            self.assertEqual(result["status"], "refused")
            self.assertNotIn("data", result)
            self.assertNoPerson(result)
        # One visitor's row alone: dropped and counted, never shown.
        self.sources.ga4 = ga4_answer([("20261220", "Organic Search", 41, 37), ("20261220", "Referral", 2, 1)])
        result = self.desk.read("acme", ["channels"])["channels"]
        self.assertEqual(result["status"], "ok")
        self.assertEqual((len(result["data"]["rows"]), result["data"]["dropped_rows"]), (1, 1))
        self.assertNotIn("Referral", json.dumps(result))

    def test_the_broker_asks_only_the_configured_path_and_report(self):
        self.desk.read("acme", ["orders", "channels"])
        self.assertEqual({u for m, u in self.sources.calls if u.startswith(SHOP_API)}, {SHOP_API + "/v1/counts/orders?days=7"})
        self.assertEqual({(m, u) for m, u in self.sources.calls if "analyticsdata" in u}, {("POST", GA4_RUN)})


class SourceKinds(unittest.TestCase):
    """The kinds of source the classes above test are the only kinds the
    broker can be configured to read: it accepts one source of each, and its
    configuration parser refuses any other kind, so no source can reach a
    reader through a path these tests do not cover."""

    COVERED = {"mcp": McpSources, "http": HttpAndAnalyticsSources, "ga4": HttpAndAnalyticsSources}

    def config_with(self, via):
        config = json.loads(json.dumps(CONFIG))
        config["businesses"]["acme"]["queries"][0]["via"] = via
        return json.dumps(config)

    def test_the_broker_reads_one_source_of_every_kind_tested_here(self):
        parsed = admin.parse_admin_config(json.dumps(CONFIG), {"acme"})["acme"].queries
        self.assertEqual({q.via for q in parsed}, set(self.COVERED))

    def test_the_broker_refuses_to_read_any_other_kind_of_source(self):
        # Kinds a business might plausibly ask to connect, and near-misses of the real ones.
        for via in ("sql", "graphql", "bigquery", "csv", "file", "webhook", "rest", "s3", "ga", "MCP", "Http", "mcp ", ""):
            with self.subTest(via=via), self.assertRaises(admin.AdminConfigError):
                admin.parse_admin_config(self.config_with(via), {"acme"})
        # The same query with a tested kind's value parses, so the refusal above is the kind's doing.
        admin.parse_admin_config(self.config_with("mcp"), {"acme"})


class StandIns(unittest.TestCase):
    """The stand-ins refuse what the real things refuse (the module's docstring)."""

    def test_they_refuse(self):
        s = Sources()
        self.assertEqual(s("POST", TOKEN_URL, {}, b"grant_type=password", 5)[0], 400)
        self.assertEqual(s("POST", TOKEN_URL, {"Authorization": "Basic eDp5"}, b"grant_type=client_credentials", 5)[0], 401)
        call = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_customers", "arguments": {}}}).encode()
        self.assertEqual(s("POST", ADMIN_MCP, {}, call, 5)[0], 401)
        unknown = json.loads(s("POST", ADMIN_MCP, {"Authorization": f"Bearer {MINTED}"}, call, 5)[2])
        self.assertEqual(unknown["error"]["code"], -32602)
        self.assertEqual(s("GET", SHOP_API + "/v1/customers", {"Authorization": f"Bearer {SHOP_TOKEN}"}, None, 5)[0], 404)
        self.assertEqual(s("POST", SHOP_API + "/v1/counts/orders", {"Authorization": f"Bearer {SHOP_TOKEN}"}, b"", 5)[0], 405)
        self.assertEqual(s("GET", SHOP_API + "/v1/counts/orders", {}, None, 5)[0], 401)
        self.assertEqual(s("POST", GA4_RUN.replace("412345678", "999999999"), {"Authorization": f"Bearer {GOOGLE_TOKEN}"}, b"{}", 5)[0], 404)
        self.assertEqual(s("POST", GA4_RUN, {}, b"{}", 5)[0], 401)

    def test_they_refuse_arguments_a_tool_or_the_api_does_not_take(self):
        s, bearer = Sources(), {"Authorization": f"Bearer {MINTED}"}
        for arguments in ({}, {"days": "7"}, {"days": True}, {"days": 0}, {"days": 91}, {"days": 7, "email": EMAIL}, [7]):
            with self.subTest(tool_arguments=arguments):
                call = json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                   "params": {"name": "signup_counts", "arguments": arguments}}).encode()
                self.assertEqual(json.loads(s("POST", ADMIN_MCP, bearer, call, 5)[2])["error"]["code"], -32602)
        shop = {"Authorization": f"Bearer {SHOP_TOKEN}"}
        for query in ("", "?days=seven", "?days=0", "?days=91", "?days=7&days=8", "?days=7&customer=1", "?Days=7"):
            with self.subTest(query=query):
                self.assertEqual(s("GET", SHOP_API + "/v1/counts/orders" + query, shop, None, 5)[0], 400)
        # What the broker sends passes both, so the refusals above are the arguments' doing.
        good = json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                           "params": {"name": "signup_counts", "arguments": {"days": 7}}}).encode()
        self.assertIn("result", json.loads(s("POST", ADMIN_MCP, bearer, good, 5)[2]))
        self.assertEqual(s("GET", SHOP_API + "/v1/counts/orders?days=7", shop, None, 5)[0], 200)


if __name__ == "__main__":
    unittest.main()
