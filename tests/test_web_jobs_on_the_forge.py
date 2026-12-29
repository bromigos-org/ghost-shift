"""A scheduled job that reads the web, on the lab's forge (docs/security.md, "A scheduled job that reads the web"): every page through
the proxy's run port with the run's own grant, and what didn't open said in its own report."""

import base64
import contextlib
import http.server
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

import test_review_and_schedule as T
from test_schedule_cadence import JOB, local_cfg

import account_token  # noqa: E402
import schedule  # noqa: E402
from agentlib import claude_cli, egress, feeds, handoff, localmodel, pagefile, schedules  # noqa: E402

GRANT = "G" * 43
AUTH = "Basic " + base64.b64encode(f"ghost:{GRANT}".encode()).decode()


class Gate:
    """A stand-in for the lab's proxy: writes down what it is asked for and answers from `pages`: (status, headers, body)."""

    def __init__(self):
        self.pages, self.asked, self.tunnels = {}, [], []
        gate = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_CONNECT(self):
                gate.tunnels.append((self.path, self.headers.get("Proxy-Authorization")))
                self.send_error(403)

            def do_GET(self):
                gate.asked.append((self.command, self.path, self.headers.get("Proxy-Authorization")))
                status, headers, body = gate.pages.get(self.path, (403, {egress.REASON_HEADER: "web-refused-name"}, "refused"))
                self.send_response(status)
                for name, value in {"Content-Type": "text/html", "Content-Length": str(len(body)), **headers}.items():
                    self.send_header(name, value)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body.encode())

            do_HEAD = do_POST = do_GET

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class GateCase(T.Base):
    module = schedule

    def setUp(self):
        super().setUp()
        self.gate = Gate()
        self.addCleanup(self.gate.close)
        self.lane = {"HTTPS_PROXY": self.gate.url, "HTTP_PROXY": self.gate.url, "NO_PROXY": "localhost,127.0.0.1,.svc,.cluster.local,open.example",
                     "no_proxy": "localhost,127.0.0.1,.svc,.cluster.local,open.example"}

    def give(self, **more):
        self.put("agent-egress", "grant.json", {"grant": GRANT, "proxy": self.gate.url, "expires_at": 1, "web": True, **more})

    def opener(self, **more):
        return egress.web_opener(self.tmp.name, **more)


class TheWayOut(GateCase):
    def test_the_grant_s_word_is_kept_for_the_run(self):
        answer = {"grant": GRANT, "proxy": "http://egress-proxy:3129", "expires_at": 5}
        for word, has in (({"web": True}, True), ({}, False), ({"web": "yes"}, False), ({"web": 1}, False)):
            account_token.keep_egress_grant({**answer, **word}, self.tmp.name)
            self.assertIs(egress.has_web(self.tmp.name), has)
            self.assertIs(self.opener() is not None, has)

    def test_every_page_and_every_redirect_goes_through_the_gate(self):
        self.give()
        self.gate.pages = {"http://open.example/a": (302, {"Location": "http://searxng.svc.cluster.local:8080/search"}, ""),
                           "http://open.example/b": (200, {}, "<p>hello</p>")}
        with mock.patch.dict(os.environ, self.lane):
            with self.opener()("http://open.example/b", timeout=5) as answer:
                self.assertEqual(answer.read(), b"<p>hello</p>")
            # A page that sends the run to one of the lab's own services: the gate is asked, though NO_PROXY and `direct` name it.
            with self.assertRaises(urllib.error.HTTPError) as refused:
                self.opener(direct=("http://searxng.svc.cluster.local:8080",))("http://open.example/a", timeout=5)
        self.assertEqual(egress.why_refused(refused.exception), "web-refused-name")
        self.assertEqual(self.gate.asked, [("GET", "http://open.example/b", AUTH), ("GET", "http://open.example/a", AUTH),
                                           ("GET", "http://searxng.svc.cluster.local:8080/search", AUTH)])

    def test_https_goes_in_a_tunnel_that_carries_the_grant(self):
        self.give()
        with self.assertRaises(urllib.error.URLError) as refused:
            self.opener()("https://open.example/x", timeout=5)
        self.assertEqual(self.gate.tunnels, [("open.example:443", AUTH)])
        self.assertEqual(egress.why_refused(refused.exception), "web-not-let-through")

    def test_the_search_engine_alone_is_asked_directly(self):
        self.give()
        direct = mock.Mock(return_value="answered")
        opener = self.opener(direct=("http://searxng.svc:8080", ""), default=direct)
        self.assertEqual(opener(urllib.request.Request("http://searxng.svc:8080/search?q=x"), timeout=3), "answered")
        for other in ("http://searxng.svc:8081/", "http://searxng.svc/", "https://searxng.svc:8080/", "http://x.searxng.svc:8080/"):
            with self.assertRaises(OSError):
                opener(other, timeout=3)
        self.assertEqual(direct.call_count, 1)

    def test_nothing_but_http_and_https_opens(self):
        self.give()
        for url in ("file:///etc/hostname", "ftp://open.example/x", "data:text/plain,x"):
            with self.assertRaises(urllib.error.URLError):
                self.opener()(url, timeout=3)
        self.assertEqual((self.gate.asked, self.gate.tunnels), ([], []))

    def test_claude_s_own_tool_has_no_way_around_it(self):
        self.give()
        with mock.patch.dict(os.environ, self.lane):
            env = claude_cli.tools_env(self.tmp.name, egress.web_env(self.tmp.name), self.tmp.name)
        self.assertEqual((env["NO_PROXY"], env["no_proxy"]), ("", ""))
        self.assertEqual({env[key] for key in egress.PROXY_KEYS}, {self.gate.url.replace("http://", f"http://ghost:{GRANT}@")})
        self.give(web=False)
        self.assertEqual(egress.web_env(self.tmp.name), {})

    def test_the_browser_that_draws_a_page_follows_no_redirect(self):
        self.give()
        self.gate.pages = {"http://open.example/a": (302, {"Location": "http://open.example/b"}, "")}
        with self.assertRaises(urllib.error.HTTPError) as moved:
            self.opener(redirects=False)("http://open.example/a", timeout=5)
        self.assertEqual((moved.exception.code, len(self.gate.asked)), (302, 1))


class WhatDidNotOpen(GateCase):
    def test_claude_s_failed_calls_are_kept_by_their_address_alone(self):
        def asks(number, url, name="WebFetch"):
            return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": number, "name": name, "input": {"url": url}}]}}

        def answers(number, failed, text="Request failed with status code 403"):
            return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": number, "is_error": failed, "content": text}]}}
        said = [asks("t1", "https://a.example/x?q=1"), answers("t1", True), asks("t2", "https://b.example/"), answers("t2", False), asks("t3", "https://c.example/", "Read"),
                answers("t3", True), answers("never-asked", True), {"type": "user"}, {"type": "user", "message": {"content": "text"}}]
        messages = claude_cli.parse_output("\n".join(json.dumps(m) for m in said).encode())
        self.assertEqual(claude_cli.sources_of(messages), ["https://a.example/x?q=1", "https://b.example/"])
        self.assertEqual(claude_cli.sources_of(messages, "not_fetched"), ["https://a.example/x?q=1"])
        self.assertNotIn("status code", json.dumps(messages))

    def test_each_is_asked_once_more_for_who_refused_it(self):
        self.give()
        self.gate.pages = {"http://site.example/x?q=secret": (403, {}, "no robots"), "http://late.example/": (403, {egress.REASON_HEADER: "web-cap"}, ""),
                           "http://well.example/": (200, {}, "")}
        found = schedule.pages_unread(["http://site.example/x?q=secret", "http://late.example/", "http://well.example/"], self.opener())
        self.assertEqual(found, [{"site": "site.example", "why": "HTTP 403"}, {"site": "late.example", "why": "web-cap"}, {"site": "well.example", "why": "not opened"}])
        self.assertEqual({method for method, _, _ in self.gate.asked}, {"HEAD"})
        self.assertEqual(len(schedule.pages_unread(["http://site.example/"] * 30, self.opener())), 30)
        self.assertEqual(len(self.gate.asked), 23)

    def test_the_lab_s_page_tool_says_it_too(self):
        self.give()
        page = "http://site.example/x?q=secret"
        self.gate.pages = {page: (429, {}, "slow down")}
        answers = [{"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {
            "name": "fetch_page", "arguments": json.dumps({"url": page})}}]}, "finish_reason": "tool_calls"}]},
            {"choices": [{"message": {"role": "assistant", "content": "The digest."}, "finish_reason": "stop"}]}]

        def gateway(request, timeout=0):
            self.assertTrue(request.full_url.endswith("/v1/chat/completions"), "the gateway's opener is for the gateway")
            body = json.dumps(answers.pop(0)).encode()
            answer = io.BytesIO(body)
            answer.headers = {"Content-Type": "application/json"}
            return contextlib.closing(answer)

        with mock.patch.object(localmodel, "public_url", return_value=True):
            result = localmodel.run("Read.", self.tmp.name, gateway_url="http://gateway.svc:4000", key="k" * 20, model="hive", system_prompt="s", web=True, search_url="",
                                    max_turns=5, timeout=60, opener=gateway, page_opener=self.opener())
        self.assertEqual((result["ok"], result["unread"]), (True, [{"site": "site.example", "why": "HTTP 429"}]), result)
        self.assertEqual(self.gate.asked, [("GET", page, AUTH)])

    def test_a_feed_that_gave_nothing(self):
        self.give()
        self.gate.pages = {}
        got = feeds.fetch_all(["https://open.example/feed"], opener=self.opener(), sleep=lambda _s: None)
        self.assertEqual((got["feeds"][0]["ok"], got["feeds"][0]["tried"][-1]["result"]), (False, "web-not-let-through"))
        got = {"feeds": [{"ok": False, "tried": [{"url": "https://a.example/feed", "result": "web-cap"}]}, {"ok": False, "tried": [{"url": "https://b.example/", "result": "HTTP 403"}]},
                         {"ok": False, "tried": [{"url": "https://c.example/", "result": "could not connect"}]}, {"ok": False, "tried": [{"url": "https://d.example/", "result": "empty"}]},
                         {"ok": True, "tried": [{"url": "https://e.example/", "result": "HTTP 403"}, {"url": "https://e.example/2", "result": "ok"}]}, {"ok": False, "tried": []}]}
        self.assertEqual(schedule.feeds_unread(got), [{"site": "a.example", "why": "web-cap"}, {"site": "b.example", "why": "HTTP 403"}, {"site": "c.example", "why": "no answer"}])

    def test_the_report_says_so_in_plain_words(self):
        self.assertEqual(schedule.web_top({}), "")
        self.assertEqual(schedule.web_top({"unread": []}), "")
        said = schedule.web_top({"unread": [{"site": "a.example", "why": "HTTP 403"}, {"site": "a.example", "why": "HTTP 403"}, {"site": "b.example", "why": "web-cap"},
                                            {"site": "c.example", "why": "web-cap"}, {"site": "d.example", "why": "web-refused-name"}]})
        self.assertEqual(said, "**This run could not read all it asked for on the web.** It met the lab's limit on what one run may send to the web, and 2 page(s) it asked for "
                               "after that stayed closed; these sites did not give their page: `a.example` (HTTP 403, 2 times); the lab's gate kept these closed: `d.example` "
                               "(web-refused-name). Nothing in this digest comes from those pages.\n\n")

    def test_what_the_model_s_job_hands_over_is_held_to_its_shape(self):
        kept = schedule.unread_kept([{"site": "a.example", "why": "HTTP 403", "times": 3}, {"site": "`x` <b>", "why": "HTTP 403"}, {"site": "a.example", "why": "anything else"},
                                     {"site": "a.example"}, "x", None, {"site": 7, "why": "no answer"}, {"site": "a.example", "why": "no answer", "times": True}])
        self.assertEqual(kept, [{"site": "a.example", "why": "HTTP 403", "times": 3}, {"site": "", "why": "HTTP 403", "times": 1}, {"site": "", "why": "no answer", "times": 1},
                                {"site": "a.example", "why": "no answer", "times": 1}])
        self.assertEqual(schedule.unread_kept({"site": "a"}), [])
        self.assertEqual(schedule.unread_kept(kept), kept, "read again it is the same")


class TheRun(GateCase):
    """The model's step whole, with stand-ins for the models."""

    def setUp(self):
        super().setUp()
        self.text = JOB.replace("tools: [github-read]", "tools: [web]").format(when="daily 07:05", extra="feeds: [\"https://feeds.example/rss\"]\n")
        self.env(IN_SCHEDULE="ui-scout", IN_ACCOUNT="1", AGENT_RUN_PLACE="forge", **self.lane)
        for patcher in (mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, self.text)),
                        mock.patch.object(schedule.config, "load", lambda path=None: local_cfg(schedule_search_url="http://searxng.svc:8080")),
                        mock.patch.object(schedule.claude_cli, "ensure_cli", return_value="/bin/claude")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.put("schedule-area", "prompt.md", "Look.")
        self.put(os.path.join("schedule-area", "data"), "x.json", {})

    def record(self) -> dict:
        taken = handoff.take(os.path.join(self.tmp.name, "schedule-out.tar"), tempfile.mkdtemp(dir=self.tmp.name), schedule.OUT_FILES, 10 ** 7)
        with open(taken["run.json"], encoding="utf-8") as handle:
            return json.load(handle)

    def test_without_a_way_out_it_fails_and_no_model_starts(self):
        for env in ({"SCHEDULE_MODEL": "local", "SCHEDULE_GATEWAY_KEY": "gateway-key-value-123"}, {"SCHEDULE_MODEL": "frontier", "CLAUDE_CODE_OAUTH_TOKEN": "token-value-1234"}):
            with mock.patch.dict(os.environ, env), mock.patch.object(schedule.localmodel, "run", side_effect=AssertionError), \
                 mock.patch.object(schedule.claude_cli, "run_print", side_effect=AssertionError):
                schedule.run()
            result = self.record()
            self.assertFalse(result["ok"])
            self.assertIn("WEB_JOBS", result["error"])

    def test_claude_s_run(self):
        self.give(held=["token"])
        given = {}
        self.gate.pages = {"http://shut.example/": (403, {}, "")}

        def claude(_binary, _prompt, **kwargs):
            given.update(kwargs)
            return {"ok": True, "text": "# Seen\n", "turns": 2, "limited": False, "error": "", "usage": None, "resets_at": None, "sources": [], "not_fetched": ["http://shut.example/"]}
        with mock.patch.dict(os.environ, {"SCHEDULE_MODEL": "frontier", "CLAUDE_CODE_OAUTH_TOKEN": "token-value-1234"}), mock.patch.object(schedule.claude_cli, "run_print", claude):
            self.assertEqual(schedule.run(), 0)
        self.assertEqual((given["egress_temp"], given["extra_env"]), (self.tmp.name, {"NO_PROXY": "", "no_proxy": ""}))
        self.assertEqual({(e["site"], e["why"]) for e in self.record()["unread"]}, {("shut.example", "HTTP 403"), ("feeds.example", "web-not-let-through")})
        self.assertIn("feeds.example:443", [name for name, _ in self.gate.tunnels])

    def test_the_lab_model_s_run(self):
        self.give(held=["gateway_key"])
        self.put("feed-credentials", "reddit.json", {"client_id": "a", "client_secret": "b"})
        given, fed = {}, {}
        real = schedule.feedreader.fetch_all

        def local(_prompt, _data, **kwargs):
            given.update(kwargs)
            return {"ok": True, "text": "# Seen\n", "turns": 2, "limited": False, "error": "", "usage": None, "resets_at": None, "unread": [{"site": "x.example", "why": "web-cap"}]}

        def fetch(urls, **kwargs):
            fed.update(kwargs)
            return real(urls, **kwargs)
        with mock.patch.dict(os.environ, {"SCHEDULE_MODEL": "local", "SCHEDULE_GATEWAY_KEY": "gateway-key-value-123"}), mock.patch.object(schedule.localmodel, "run", local), \
             mock.patch.object(schedule.feedreader, "fetch_all", fetch):
            self.assertEqual(schedule.run(), 0)
        self.assertIsNone(fed["reddit"], "no key goes along")
        self.assertIsNotNone(fed["opener"])
        self.assertTrue(all(given[name] is not None and given[name] is not urllib.request.urlopen for name in ("opener", "page_opener", "render_opener")))
        self.assertIn({"site": "x.example", "why": "web-cap", "times": 1}, self.record()["unread"])

    def test_elsewhere_nothing_of_it_is_there(self):
        given = {}

        def local(_prompt, _data, **kwargs):
            given.update(kwargs)
            return {"ok": True, "text": "# Seen\n", "turns": 2, "limited": False, "error": "", "usage": None, "resets_at": None}
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "", "SCHEDULE_MODEL": "local", "SCHEDULE_GATEWAY_KEY": "gateway-key-value-123"}), \
             mock.patch.object(schedule.localmodel, "run", local), mock.patch.object(schedule.feedreader, "fetch_all", return_value={"feeds": [], "counts": {}}) as fed:
            self.assertEqual(schedule.run(), 0)
        self.assertFalse({"page_opener", "render_opener", "opener"} & set(given))
        self.assertNotIn("opener", fed.call_args.kwargs)
        self.assertNotIn("unread", self.record())
        self.assertEqual((self.gate.asked, self.gate.tunnels), ([], []))


class ThePage(unittest.TestCase):
    def test_a_job_s_page_says_it_above_its_note(self):
        sent = {}
        page = {"title": "UI scout", "topics": [], "pinned": False, "widgets": [{"id": pagefile.NOTE_ID, "kind": "note", "options": {}}]}
        with mock.patch.object(pagefile, "load", return_value=page), mock.patch("ghosts_mcp.with_retries", lambda grant, method, path, body: (sent.update(body), (500, {}))[1]), \
             mock.patch("builtins.print"):
            schedule.write_page(schedules.parse("ui-scout", JOB.format(when="daily 07:05", extra="")), "x\n\n## For the page\nTwo new screens.\n", {"url": "x"}, run="7-1",
                                before=schedule.web_top({"unread": [{"site": "a.example", "why": "HTTP 403"}]}))
        text = sent["widgets"][0]["options"]["text"]
        self.assertTrue(text.startswith("**This run could not read all it asked for on the web.**"), text)
        self.assertIn("Two new screens.", text)


if __name__ == "__main__":
    unittest.main()
