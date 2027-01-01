"""A business's admin system through the broker (admin.py; docs/admin.md):
OAuth client credentials held by the broker, MCP over streamable HTTP, only
the configured tools with their fixed arguments, every answer held to its
shape (an answer with free text that could name a person is refused
whole), by the observe job's identity alone. A stand-in admin server.

    python3 -m unittest discover -s broker/tests -v
"""

import base64
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import admin  # noqa: E402
import broker  # noqa: E402
import mcp_fake  # noqa: E402
import test_broker  # noqa: E402
from test_broker import Case, sign, tick_claims  # noqa: E402
from test_observe import observe_claims  # noqa: E402

TOKEN_URL, MCP_URL = "https://admin.example/oauth/token", "https://admin.example/mcp"
CONFIG = {"businesses": {"example": {
    "token_url": TOKEN_URL, "mcp_url": MCP_URL, "auth": "basic", "scopes": ["marketing.view"],
    "queries": [
        {"name": "comment_trends", "tool": "get_comment_trends", "arguments": {"days": 14}, "any_job": True,
         "shape": {"keys": ["days", "date", "comments", "replies", "total"], "dimensions": {"platform": ["instagram", "tiktok"]}, "max_items": 100}},
        {"name": "dm_rules", "tool": "list_dm_rules", "arguments": {}, "any_job": True,
         "shape": {"keys": ["rules", "count", "enabled", "created_at"], "dimensions": {}, "max_items": 50}},
        # A money read: not `any_job`, so only a job that names it gets it.
        {"name": "cost_guard", "tool": "get_cost_guard", "arguments": {"days": 1}, "seconds": 20,
         "shape": {"keys": ["spend", "usd", "providers", "balance"], "dimensions": {}, "max_items": 20}},
    ],
    "propose": {"tool": "save_dm_rule", "per_day": 2, "fields": {
        "trigger": {"type": "string", "max": 40, "required": True}, "reply": {"type": "string", "max": 300, "required": True},
        "platform": {"type": "string", "values": ["instagram"]}}}}}}
SECRET = "client-secret-" + "s" * 30


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class FakeAdmin:
    def __init__(self):
        self.calls, self.answers, self.sse, self.token_status, self.issued = [], {}, False, 200, 0
        self.answers["get_comment_trends"] = {"days": [{"date": "2026-11-28", "platform": "instagram", "comments": 41, "replies": 9}], "total": 41}
        self.answers["list_dm_rules"] = {"rules": [{"count": 3, "enabled": False, "created_at": "2026-11-20T10:00:00Z"}]}
        self.answers["get_cost_guard"] = {"spend": {"usd": 812.5}, "providers": [{"balance": 4100}]}

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers), body))
        if mcp_fake.issuer_answer(url):
            return mcp_fake.issuer_answer(url)
        if url == TOKEN_URL:
            self.issued += 1
            if self.token_status != 200:
                return self.token_status, {}, b'{"error": "invalid_client"}'
            return 200, {"Content-Type": "application/json"}, json.dumps({"access_token": "opaque-token-" + "t" * 20, "expires_in": 1800}).encode()
        assert url == MCP_URL and headers["Authorization"].startswith("Bearer opaque-token-")
        sent = json.loads(body)
        if sent["method"] == "initialize":
            return self.reply(sent["id"], {"protocolVersion": sent["params"]["protocolVersion"], "capabilities": {"tools": {}},
                                           "serverInfo": {"name": "stand-in", "version": "1"}}, {"Mcp-Session-Id": "sess-1"})
        if sent["method"] in ("server/discover", "notifications/initialized"):
            return mcp_fake.login_answer(sent, "sess-1")
        assert headers.get("Mcp-Session-Id") == "sess-1"
        tool = sent["params"]["name"]
        if tool == "save_dm_rule":
            self.saved = getattr(self, "saved", []) + [sent["params"]["arguments"]]
            return self.reply(sent["id"], {"content": [{"type": "text", "text": "{\"saved\": true, \"enabled\": false}"}]})
        return self.reply(sent["id"], {"content": [{"type": "text", "text": json.dumps(self.answers[tool])}], "structuredContent": self.answers[tool]})

    def reply(self, number, result, extra=None):
        message = {"jsonrpc": "2.0", "id": number, "result": result}
        if self.sse:
            return 200, {"Content-Type": "text/event-stream", **(extra or {})}, ("event: message\ndata: " + json.dumps(message) + "\n\n").encode()
        return 200, {"Content-Type": "application/json", **(extra or {})}, json.dumps(message).encode()


class Admin(Case):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.makedirs(os.path.join(self.tmp.name, "example"))
        for name, value in (("client_id", "client-id-123"), ("client_secret", SECRET)):
            with open(os.path.join(self.tmp.name, "example", name), "w") as handle:
                handle.write(value + "\n")
        self.fake = FakeAdmin()
        self.broker.admin = admin.AdminDesk(admin.parse_admin_config(json.dumps(CONFIG), {"example", "empty"}), self.tmp.name, send=self.fake,
                                            monotonic=lambda: self.mono)

    def ask(self, token=None, body=b'{"schema": 1}'):
        self.now += 1
        token = token or sign(observe_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        return self.broker.handle("POST", "/v1/admin/read", {"authorization": f"Bearer {token}"}, "192.0.2.50", body)

    def answer(self, *args, **kwargs):
        status, payload = self.ask(*args, **kwargs)
        return status, json.loads(payload) if isinstance(payload, bytes) else payload

    def test_the_configured_tools_with_their_fixed_arguments(self):
        status, answer = self.answer()
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(answer["results"]["comment_trends"]["data"]["total"], 41)
        self.assertEqual(answer["results"]["dm_rules"]["status"], "ok")
        calls = [json.loads(body) for method, url, headers, body in self.fake.calls if url == MCP_URL]
        # The SDK's client asks for MCP 2026-07-28 first; this server is of the
        # older revisions, so it falls back to the initialize handshake.
        self.assertEqual([c["method"] for c in calls], ["server/discover", "initialize", "notifications/initialized", "tools/call", "tools/call"])
        # A job that names no reads gets those marked `any_job`, and the money read is never called.
        self.assertEqual(sorted((c["params"]["name"], c["params"]["arguments"]) for c in calls[3:]), [("get_comment_trends", {"days": 14}), ("list_dm_rules", {})])
        # Only POSTs reach the server: no stream of its own messages, no session end.
        self.assertEqual({method for method, url, headers, body in self.fake.calls if url == MCP_URL}, {"POST"})
        # The issuer's metadata is read before the secret goes to its token endpoint.
        self.assertEqual([url for method, url, headers, body in self.fake.calls][:2], ["https://admin.example/.well-known/oauth-authorization-server", TOKEN_URL])
        self.assertEqual(list(answer["results"]), ["comment_trends", "dm_rules"])
        (token_call,) = [c for c in self.fake.calls if c[1] == TOKEN_URL]
        self.assertEqual(token_call[2]["Authorization"], "Basic " + base64.b64encode(f"client-id-123:{SECRET}".encode()).decode())
        self.assertIn(b"grant_type=client_credentials", token_call[3])
        self.assertNotIn(SECRET, json.dumps(self.lines))
        # The token is kept until it is nearly spent: no second login.
        self.answer()
        self.assertEqual(self.fake.issued, 1)

    def test_a_tool_call_waits_past_the_admin_systems_own_timeouts_and_the_log_says_sizes(self):
        """The other company's funnel_health reads its sources with 20-second timeouts of its own: a call gets
        TOOL_CALL_SECONDS (a login and a session keep CALL_SECONDS). The log line says, per query,
        its status, how long its call took and how big its answer was, never what it held."""
        timeouts = []
        real = self.fake

        def timed(method, url, headers, body, timeout):
            if url == MCP_URL and json.loads(body).get("method") == "tools/call":
                timeouts.append(timeout)
            return real(method, url, headers, body, timeout)
        self.broker.admin.send = timed
        self.fake.answers["list_dm_rules"] = {"rules": [{"count": 3, "enabled": False, "created_at": "Jane wrote this"}]}
        status, answer = self.answer()
        self.assertEqual(timeouts, [admin.TOOL_CALL_SECONDS] * 2)
        self.assertGreater(admin.TOOL_CALL_SECONDS, 20)
        line = next(l for l in reversed(self.lines) if l.get("event") == "admin_read")
        self.assertEqual(set(line["queries"]), {"comment_trends", "dm_rules"})
        self.assertEqual(line["queries"]["comment_trends"]["status"], "ok")
        self.assertGreater(line["queries"]["comment_trends"]["bytes"], 0)
        self.assertIn("ms", line["queries"]["comment_trends"])
        self.assertEqual(line["queries"]["dm_rules"]["why"], "$.rules[0].created_at: free text, which could name a person")
        self.assertNotIn("Jane", json.dumps(self.lines))

    def test_an_answer_with_free_text_or_an_unnamed_field_is_refused_whole(self):
        self.fake.answers["get_comment_trends"] = {"days": [{"date": "2026-11-28", "platform": "instagram", "comments": 41, "author": "Jane Doe"}]}
        self.fake.answers["list_dm_rules"] = {"rules": [{"count": 3, "enabled": False, "created_at": "Jane wrote this"}]}
        status, answer = self.answer()
        self.assertEqual(answer["results"]["comment_trends"], {"status": "refused", "why": "$.days[0].author: a field the shape does not name"})
        self.assertEqual(answer["results"]["dm_rules"]["status"], "refused")
        self.assertNotIn("Jane", json.dumps(answer) + json.dumps(self.lines))
        self.fake.answers["get_comment_trends"] = {"days": [{"date": "2026-11-28", "platform": "mastodon"}]}
        self.assertIn("dimension does not allow", self.answer()[1]["results"]["comment_trends"]["why"])

    def test_sse_answers_and_a_refused_login(self):
        self.fake.sse = True
        self.assertEqual(self.answer()[1]["results"]["comment_trends"]["status"], "ok")
        self.broker.admin._tokens.clear()
        self.fake.token_status = 401
        status, answer = self.answer()
        self.assertEqual((status, answer["reason"]), (502, "token_refused"))

    def test_only_the_observe_jobs_identity_and_a_body_that_chooses_nothing(self):
        self.assertEqual(self.ask(sign(tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295)))[0], 403)
        for body in (b'{"schema": 1, "tool": "save_dm_rule"}', b"", b'{"queries": ["x"]}'):
            self.assertEqual(self.ask(body=body)[0], 400, body)
        self.assertEqual([c for c in self.fake.calls if c[1] == MCP_URL], [])

    def named(self, *names):
        return self.answer(body=json.dumps({"schema": 1, "queries": list(names)}).encode())

    def tools_called(self):
        return sorted(json.loads(body)["params"]["name"] for method, url, headers, body in self.fake.calls
                      if url == MCP_URL and json.loads(body).get("method") == "tools/call")

    def test_a_job_gets_only_the_reads_it_names_and_never_a_money_read_it_did_not_ask_for(self):
        """A job that names `dm_rules` gets that alone; the money
        read `cost_guard` is never called for it, nor for a job that names
        none, and never reaches either answer or the log line's values."""
        status, answer = self.named("dm_rules")
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual(list(answer["results"]), ["dm_rules"])
        self.assertEqual(self.tools_called(), ["list_dm_rules"])
        self.fake.calls.clear()
        status, answer = self.answer()
        self.assertEqual(list(answer["results"]), ["comment_trends", "dm_rules"])
        self.assertEqual(self.tools_called(), ["get_comment_trends", "list_dm_rules"])
        for seen in (json.dumps(answer), json.dumps(self.lines)):
            self.assertNotIn("812.5", seen)
            self.assertNotIn("cost_guard", seen)
        # Named, it is read, in the order the job names them, within its own limit.
        self.fake.calls.clear()
        timeouts = {}
        real = self.fake

        def timed(method, url, headers, body, timeout):
            sent = json.loads(body) if url == MCP_URL else {}
            if sent.get("method") == "tools/call":
                timeouts[sent["params"]["name"]] = timeout
            return real(method, url, headers, body, timeout)
        self.broker.admin.send = timed
        status, answer = self.named("cost_guard", "comment_trends")
        self.assertEqual(list(answer["results"]), ["cost_guard", "comment_trends"])
        self.assertEqual(answer["results"]["cost_guard"]["data"]["spend"]["usd"], 812.5)
        self.assertEqual(timeouts, {"get_cost_guard": 20, "get_comment_trends": admin.TOOL_CALL_SECONDS})
        line = next(l for l in reversed(self.lines) if l.get("event") == "admin_read")
        self.assertEqual((line["named"], set(line["queries"])), (2, {"cost_guard", "comment_trends"}))

    def test_a_name_the_business_does_not_list_and_a_read_of_nothing(self):
        status, answer = self.named("signups", "dm_rules")
        self.assertEqual(status, 200)
        self.assertEqual(answer["results"]["signups"], {"status": "not_listed", "why": "the business lists no such query"})
        self.assertEqual(answer["results"]["dm_rules"]["status"], "ok")
        self.assertEqual(self.tools_called(), ["list_dm_rules"])
        # Nothing it names is listed: no login and no call at all.
        self.broker.admin._tokens.clear()
        self.fake.calls.clear()
        status, answer = self.named("signups")
        self.assertEqual((status, list(answer["results"])), (200, ["signups"]))
        self.assertEqual(self.fake.calls, [])
        # A business that marks nothing `any_job`: a job that names none reads nothing.
        data = json.loads(json.dumps(CONFIG))
        for query in data["businesses"]["example"]["queries"]:
            query.pop("any_job", None)
        self.broker.admin = admin.AdminDesk(admin.parse_admin_config(json.dumps(data), {"example"}), self.tmp.name, send=self.fake, monotonic=lambda: self.mono)
        status, answer = self.answer()
        self.assertEqual((status, answer["results"]), (200, {}))
        self.assertEqual(self.fake.calls, [])

    def test_a_request_names_configured_queries_only_and_chooses_nothing_else(self):
        for body in ({"schema": 1, "queries": []}, {"schema": 1, "queries": ["dm_rules", "dm_rules"]}, {"schema": 1, "queries": "dm_rules"},
                     {"schema": 1, "queries": ["Get Cost"]}, {"schema": 1, "queries": ["dm_rules"], "arguments": {"days": 90}},
                     {"schema": 1, "queries": [f"q{n}" for n in range(admin.MAX_QUERIES + 1)]}, {"schema": 2, "queries": ["dm_rules"]},
                     {"schema": 1, "queries": [{"name": "dm_rules", "tool": "save_dm_rule"}]}):
            status, answer = self.ask(body=json.dumps(body).encode())
            self.assertEqual(status, 400, body)
        self.assertEqual(self.fake.calls, [])

    def test_reads_go_at_once_each_within_its_own_limit(self):
        """Several reads at a time (READ_AT_ONCE), each with its own
        `seconds`: a slow read does not hold the others back."""
        import threading
        started, release, real = [], threading.Event(), self.fake
        peak = [0, 0]
        lock = threading.Lock()

        def slow(method, url, headers, body, timeout):
            sent = json.loads(body) if url == MCP_URL else {}
            if sent.get("method") != "tools/call":
                return real(method, url, headers, body, timeout)
            with lock:
                peak[0] += 1
                peak[1] = max(peak)
                started.append(sent["params"]["name"])
                if len(started) == 3:
                    release.set()
            release.wait(5)
            try:
                return real(method, url, headers, body, timeout)
            finally:
                with lock:
                    peak[0] -= 1
        self.broker.admin.send = slow
        status, answer = self.named("comment_trends", "dm_rules", "cost_guard")
        self.assertEqual([r["status"] for r in answer["results"].values()], ["ok"] * 3)
        self.assertEqual(peak[1], 3, "the three reads were in flight together")

    def test_a_read_for_owners_is_read_only_for_an_owners_only_job(self):
        """`cost_guard` marked for owners is `not_allowed` and never
        called for a job that does not say it is owners-only, even if it names
        it; for an owners-only job it is read."""
        data = json.loads(json.dumps(CONFIG))
        data["businesses"]["example"]["queries"][2]["audience"] = "owners"
        self.broker.admin = admin.AdminDesk(admin.parse_admin_config(json.dumps(data), {"example"}), self.tmp.name, send=self.fake, monotonic=lambda: self.mono)
        status, answer = self.named("cost_guard", "dm_rules")
        self.assertEqual(answer["results"]["cost_guard"]["status"], "not_allowed")
        self.assertEqual(self.tools_called(), ["list_dm_rules"])
        self.assertNotIn("812.5", json.dumps(answer))
        self.fake.calls.clear()
        status, answer = self.answer(body=json.dumps({"schema": 1, "queries": ["cost_guard"], "audience": "owners"}).encode())
        self.assertEqual((status, answer["results"]["cost_guard"]["data"]["spend"]["usd"]), (200, 812.5))
        self.assertEqual(self.ask(body=b'{"schema": 1, "audience": "everyone"}')[0], 400)
        data["businesses"]["example"]["queries"][2]["any_job"] = True
        with self.assertRaises(admin.AdminConfigError, msg="an owners-only read is never any_job"):
            admin.parse_admin_config(json.dumps(data), {"example"})

    def test_a_long_list_and_each_querys_limit_in_the_configuration(self):
        base = CONFIG["businesses"]["example"]["queries"][1]
        many = [dict(base, name=f"q{n}") for n in range(admin.MAX_QUERIES)]
        self.assertGreaterEqual(admin.MAX_QUERIES, 20)
        sites = admin.parse_admin_config(json.dumps({"businesses": {"example": dict(CONFIG["businesses"]["example"], queries=many)}}), {"example"})
        self.assertEqual(len(sites["example"].queries), admin.MAX_QUERIES)
        with self.assertRaises(admin.AdminConfigError) as refused:
            admin.parse_admin_config(json.dumps({"businesses": {"example": dict(CONFIG["businesses"]["example"],
                                                                                queries=many + [dict(base, name="one_more")])}}), {"example"})
        self.assertIn(f"1 to {admin.MAX_QUERIES} queries", str(refused.exception))
        self.assertIn(f"({admin.MAX_QUERIES + 1} listed)", str(refused.exception))
        for change in ({"seconds": 4}, {"seconds": 121}, {"seconds": True}, {"seconds": "45"}, {"any_job": "yes"}, {"any_job": 1}):
            with self.assertRaises(admin.AdminConfigError, msg=change):
                admin.parse_admin_config(json.dumps({"businesses": {"example": dict(CONFIG["businesses"]["example"], queries=[dict(base, **change)])}}),
                                         {"example"})
        query = sites["example"].queries[0]
        self.assertEqual((query.seconds, query.any_job), (admin.TOOL_CALL_SECONDS, True))
        bare = {k: v for k, v in base.items() if k != "any_job"}
        self.assertFalse(admin.parse_admin_config(json.dumps({"businesses": {"example": dict(CONFIG["businesses"]["example"], queries=[bare])}}),
                                                  {"example"})["example"].queries[0].any_job, "left out: named only")

    def test_without_credentials_or_configuration(self):
        os.remove(os.path.join(self.tmp.name, "example", "client_secret"))
        self.assertEqual(self.answer(), (502, {"error": "the admin system did not answer as expected", "reason": "no_credentials"}))
        self.broker.admin = admin.AdminDesk()
        self.assertEqual(self.ask()[0], 404)

    def propose(self, items, token=None):
        self.now += 1
        token = token or sign(tick_claims(iat=self.now - 5, nbf=self.now - 300, exp=self.now + 295))
        body = items if isinstance(items, bytes) else json.dumps({"items": items}).encode()
        return self.broker.handle("POST", "/v1/admin/propose", {"authorization": f"Bearer {token}"}, "192.0.2.11", body)

    def test_proposals_go_only_through_the_one_tool_held_to_its_spec_and_cap(self):
        good = {"trigger": "price", "reply": "Here is our price list.", "platform": "instagram"}
        status, answer = self.propose([{"key": "schedule/funnel/7/1", "arguments": good},
                                       {"key": "schedule/funnel/7/2", "arguments": dict(good, platform="tiktok")},
                                       {"key": "schedule/funnel/7/3", "arguments": dict(good, extra="x")}])
        self.assertEqual(status, 200, self.lines[-1])
        self.assertEqual([(r["result"], r["why"]) for r in answer["results"]],
                         [("proposed", "ok"), ("refused", "arguments: platform: not one of the allowed values"),
                          ("refused", "arguments: extra: a field the proposing tool does not take")])
        self.assertEqual(self.fake.saved, [good])
        # The same key again is not sent twice; the daily cap holds.
        _status, answer = self.propose([{"key": "schedule/funnel/7/1", "arguments": good}, {"key": "schedule/funnel/8/1", "arguments": good},
                                        {"key": "schedule/funnel/8/2", "arguments": good}])
        self.assertEqual([r["result"] for r in answer["results"]], ["present", "proposed", "refused"])
        self.assertEqual(answer["results"][2]["why"], "daily_cap")
        self.assertEqual(len(self.fake.saved), 2)
        self.assertNotIn("price list", json.dumps(self.lines))

    def test_only_the_ticks_identity_proposes_and_never_a_reading_tool(self):
        self.assertEqual(self.propose([{"key": "schedule/funnel/7/1", "arguments": {}}], token=sign(observe_claims(iat=self.now - 5, nbf=self.now - 300,
                                                                                                                     exp=self.now + 295)))[0], 403)
        for body in (b'{"items": [{"key": "lead/x", "arguments": {}}]}', b'{"items": [], "tool": "list_dm_rules"}',
                     json.dumps({"items": [{"key": "schedule/funnel/7/1", "arguments": {}, "tool": "list_dm_rules"}]}).encode()):
            self.assertEqual(self.propose(body)[0], 400, body)
        with self.assertRaises(admin.AdminConfigError):
            data = json.loads(json.dumps(CONFIG))
            data["businesses"]["example"]["propose"]["tool"] = "list_dm_rules"
            admin.parse_admin_config(json.dumps(data), {"example"})
        self.broker.admin = admin.AdminDesk(admin.parse_admin_config(json.dumps({"businesses": {"example": {k: v for k, v in CONFIG["businesses"]["example"].items()
                                                                                                           if k != "propose"}}}), {"example"}),
                                            self.tmp.name, send=self.fake, monotonic=lambda: self.mono)
        self.assertEqual(self.propose([{"key": "schedule/funnel/7/1", "arguments": {}}])[0], 404)

    def test_typed_fields_drop_and_customer_phrases_off_by_default(self):
        """Own words pass within their limits, dropped fields never leave the
        broker, and words customers wrote become opaque ids (the same in every
        query of one read) until `customer_phrases` is switched on."""
        data = json.loads(json.dumps(CONFIG))
        data["businesses"]["example"]["queries"][0] = {"name": "comment_trends", "tool": "get_comment_trends", "arguments": {"limit": 10, "minPeople": 3}, "any_job": True,
            "shape": {"keys": ["posts", "acrossPosts", "comments", "people", "last7d", "tokens", "coveredBy", "on", "postedAt"],
                      "types": {"postId": {"type": "id"}, "ruleId": {"type": "id"}, "name": {"type": "own_text", "max": 80},
                                "link": {"type": "url", "hosts": ["www.instagram.com"]}, "caption": {"type": "drop"},
                                "text": {"type": "phrase", "k": 3, "k_field": "people"}}, "max_items": 100}}
        token = {"text": "how much", "comments": 9, "people": 5, "last7d": 2, "coveredBy": {"ruleId": "123", "name": "Pricing", "on": False}}
        self.fake.answers["get_comment_trends"] = {"posts": [{"postId": "1789_22", "link": "https://www.instagram.com/p/abc/", "caption": "Our launch!",
                                                              "postedAt": "2026-11-28T10:00:00Z", "tokens": [token]}],
                                                   "acrossPosts": [{"text": "how much", "comments": 12, "last7d": 3, "coveredBy": None}]}
        self.broker.admin = admin.AdminDesk(admin.parse_admin_config(json.dumps(data), {"example"}), self.tmp.name, send=self.fake, monotonic=lambda: self.mono)
        result = self.answer()[1]["results"]["comment_trends"]
        self.assertEqual(result["status"], "ok", result)
        post = result["data"]["posts"][0]
        self.assertNotIn("caption", post)
        opaque = post["tokens"][0]["text"]
        self.assertTrue(opaque.startswith("phrase-"))
        self.assertEqual(result["data"]["acrossPosts"][0]["text"], opaque, "the same phrase, the same id within one read")
        self.assertNotIn("how much", json.dumps(result))
        # Switched on: the phrase itself, if it is a short phrase of enough people.
        data["businesses"]["example"]["customer_phrases"] = True
        self.broker.admin = admin.AdminDesk(admin.parse_admin_config(json.dumps(data), {"example"}), self.tmp.name, send=self.fake, monotonic=lambda: self.mono)
        self.assertEqual(self.answer()[1]["results"]["comment_trends"]["data"]["posts"][0]["tokens"][0]["text"], "how much")
        for bad in (dict(token, people=2), dict(token, text="please call me on my phone now")):
            self.fake.answers["get_comment_trends"]["posts"][0]["tokens"] = [bad]
            self.assertEqual(self.answer()[1]["results"]["comment_trends"]["status"], "refused", bad)
        self.fake.answers["get_comment_trends"]["posts"][0]["tokens"] = [token]
        self.fake.answers["get_comment_trends"]["posts"][0]["link"] = "https://evil.example/p/abc/"
        self.assertEqual(self.answer()[1]["results"]["comment_trends"]["status"], "refused")

    def test_the_proposing_spec_holds_lists_urls_and_required_text(self):
        spec = admin.parse_admin_config(json.dumps({"businesses": {"example": dict(CONFIG["businesses"]["example"], propose={
            "tool": "save_dm_rule", "per_day": 3, "fields": {
                "name": {"type": "string", "max": 80, "required": True}, "keywords": {"type": "string_list", "max": 60, "max_items": 50, "required": True},
                "dmText": {"type": "string", "max": 900, "contains": "{link}", "required": True},
                "platform": {"type": "string", "values": ["instagram", "facebook", "both"]}, "postId": {"type": "id"},
                "linkUrl": {"type": "url", "max": 500, "hosts": ["acme.example", "docs.acme.example"]}}})}}), {"example"})["example"].propose
        good = {"name": "Pricing", "keywords": ["price", "how much"], "dmText": "Our plans: {link}", "platform": "instagram", "linkUrl": "https://acme.example/pricing"}
        self.assertEqual(admin.check_arguments(good, spec), "")
        for change, words in (({"dmText": "no link here"}, "contain"), ({"keywords": []}, "list"), ({"linkUrl": "https://evil.example/x"}, "allowed host"),
                              ({"postId": "abc"}, "not an id"), ({"name": None}, "plain text"), ({"ruleId": "x"}, "does not take")):
            self.assertIn(words, admin.check_arguments(dict(good, **change), spec), change)
        self.assertIn("required", admin.check_arguments({k: v for k, v in good.items() if k != "name"}, spec))

    def test_the_configuration_is_strict(self):
        def bad(change):
            data = json.loads(json.dumps(CONFIG))
            change(data["businesses"]["example"])
            with self.assertRaises(admin.AdminConfigError):
                admin.parse_admin_config(json.dumps(data), {"example"})
        bad(lambda e: e.update(token_url="http://admin.example/oauth"))
        bad(lambda e: e["queries"][0].update(arguments={"days": "$(whoami); rm"}))
        bad(lambda e: e["queries"][0].update(tool="Save DM Rule"))
        bad(lambda e: e["queries"][0]["shape"].update(free_text=True))
        bad(lambda e: e.update(queries=[]))
        bad(lambda e: e.update(extra=1))
        with self.assertRaises(admin.AdminConfigError):
            admin.parse_admin_config(json.dumps(CONFIG), {"other"})


if __name__ == "__main__":
    unittest.main()
