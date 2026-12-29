"""notify.py: the founders' notices posted to Slack or Discord, against a
stand-in store's writers' port (answering as the real one does, an older
store with 404) and stand-in Slack and Discord receivers run here, never a
real workspace."""

import http.server
import json
import os
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import connections  # noqa: E402
import notify  # noqa: E402

OWNER, COFOUNDER = "uid-owner-0001", "uid-cofounder-0004"


def message(lines=("FANDROID tagged you on a ticket: app#7",), title="Bromigos needs you"):
    return {"schema": 1, "company": "Bromigos", "kind": "now", "title": title,
            "items": [{"kind": "tags", "line": line, "link": "https://board.example.org/c/bromigos/s/ses_x", "steps": ["Open it."]} for line in lines],
            "more": 0}


class Server(threading.Thread):
    """A tiny HTTP server: `answer(handler)` gives (status, body)."""

    def __init__(self, answer):
        super().__init__(daemon=True)
        test = self
        self.seen, self.answer = [], answer

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _any(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                test.seen.append((self.command, self.path, dict(self.headers), body))
                status, out = test.answer(self.command, self.path, body)
                raw = json.dumps(out).encode() if isinstance(out, (dict, list)) else (out or b"")
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            do_GET = do_POST = _any
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.start()

    def run(self):
        self.server.serve_forever()

    @property
    def host(self):
        return f"127.0.0.1:{self.server.server_address[1]}"


class Sink(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.slack = Server(lambda m, p, b: (200, b"ok"))
        self.discord = Server(lambda m, p, b: (204, b""))
        self.outbox = [{"out_id": 1, "sub": COFOUNDER, "kind": "now", "message": message()},
                       {"out_id": 2, "sub": OWNER, "kind": "now", "message": message(("The lead answered Q-41 for you; you can undo it from its card",))}]
        self.store = Server(self.store_answer)
        for server in (self.slack, self.discord, self.store):
            self.addCleanup(server.server.shutdown)
        self.write("bromigos", "notify_slack", f"http://{self.slack.host}/services/T0/B0/xyz")
        self.write("bromigos", "notify_discord_nick", f"http://{self.discord.host}/api/webhooks/1/abc")
        config = notify.parse_config(json.dumps({"businesses": {"bromigos": {"channel": "notify_slack", "people": {OWNER: "notify_discord_nick"}}},
                                                 "test_hosts": [self.slack.host, self.discord.host]}), {"bromigos"})
        self.lines = []
        self.sink = notify.NotifySink(config, self.dir.name, f"http://{self.store.host}/v1/append", lambda: "w" + "x" * 40,
                                      lambda **f: self.lines.append(f))

    kept = None     # the store's `channels`, when the test plays a store that keeps them

    def store_answer(self, method, path, body):
        if path.startswith("/v1/notify/out?"):
            taken, self.outbox = self.outbox, []
            return 200, {"schema": 1, "messages": taken, **({"channels": self.kept} if self.kept is not None else {})}
        if path.startswith("/v1/notify/out/"):
            return 200, {"schema": 1, "status": "recorded"}
        return 404, {}

    def write(self, business, name, value):
        os.makedirs(f"{self.dir.name}/{business}@{name}", exist_ok=True)
        with open(f"{self.dir.name}/{business}@{name}/token", "w") as handle:
            handle.write(value + "\n")

    def test_each_message_goes_to_its_founders_channel_in_its_format_and_is_answered(self):
        self.assertEqual(self.sink.once("bromigos"), 2)
        (slack,) = self.slack.seen
        body = json.loads(slack[3])
        self.assertEqual(body["blocks"][0], {"type": "header", "text": {"type": "plain_text", "text": "Bromigos needs you"}})
        self.assertEqual(body["blocks"][1]["text"]["text"], "<https://board.example.org/c/bromigos/s/ses_x|FANDROID tagged you on a ticket: app#7>")
        self.assertFalse(body["unfurl_links"])
        (discord,) = self.discord.seen
        body = json.loads(discord[3])
        self.assertEqual(body["allowed_mentions"], {"parse": []}, "no one is pinged")
        self.assertEqual(body["embeds"][0]["url"], "https://board.example.org/c/bromigos/s/ses_x")
        answers = [(p, json.loads(b)) for m, p, h, b in self.store.seen if m == "POST"]
        self.assertEqual(answers, [("/v1/notify/out/1/result", {"state": "sent"}), ("/v1/notify/out/2/result", {"state": "sent"})])
        get = next(h for m, p, h, b in self.store.seen if m == "GET")
        self.assertEqual((get["Session-Tenant"], get["Authorization"][:8]), ("bromigos", "Bearer w"))
        self.assertNotIn("xyz", json.dumps(self.lines), "an address is never logged")

    def test_a_channel_that_keeps_failing_is_not_delivering_then_clears(self):
        self.slack.answer = lambda m, p, b: (500, b"no")
        rows = lambda: {r["id"]: r for r in notify.catalogue_rows(self.sink, "bromigos", connections.entry)}
        self.assertEqual(rows()["notify.notify_slack"]["state"], "connected")
        for n in range(notify.FAILING_AFTER):
            self.outbox = [{"out_id": 10 + n, "sub": COFOUNDER, "kind": "now", "message": message()}]
            self.sink.once("bromigos")
        row = rows()["notify.notify_slack"]
        self.assertEqual((row["state"], row["refused_reason"]), ("refused", "not_delivering"))
        self.assertIn("http_500", row["detail"])
        # Which channel it failed on rides with the reason, for the founder's card.
        self.assertEqual(json.loads([b for m, p, h, b in self.store.seen if m == "POST"][-1]), {"state": "failed", "error": "http_500:slack"})
        self.slack.answer = lambda m, p, b: (200, b"ok")
        self.outbox = [{"out_id": 20, "sub": COFOUNDER, "kind": "now", "message": message()}]
        self.sink.once("bromigos")
        self.assertEqual(rows()["notify.notify_slack"]["state"], "connected")
        self.assertRegex(rows()["notify.notify_slack"]["last_ok"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_a_restart_starts_from_the_stores_count_and_reports_each_channel(self):
        """The store keeps each channel's health; a broker that just started
        reads it with its first take, so a failing channel stays "not
        delivering" across a restart; each result says how each channel went."""
        rows = lambda: {r["id"]: r for r in notify.catalogue_rows(self.sink, "bromigos", connections.entry)}
        self.kept = {"notify_slack": {"failures": 3, "last_ok": None, "last_refused": "2026-12-01T09:23:03.425Z", "why": "http_500"}}
        self.outbox = []
        self.sink.once("bromigos")          # a first take with nothing due: the store's count, at once
        row = rows()["notify.notify_slack"]
        self.assertEqual((row["state"], row["refused_reason"], row["last_refused"]), ("refused", "not_delivering", "2026-12-01T09:23:03Z"))
        self.slack.answer = lambda m, p, b: (500, b"no")
        self.outbox = [{"out_id": 40, "sub": COFOUNDER, "kind": "now", "message": message()}]
        self.sink.once("bromigos")
        self.assertIn("the last 4 messages failed", rows()["notify.notify_slack"]["detail"], "the store's three, and this one")
        posted = json.loads([b for m, p, h, b in self.store.seen if m == "POST"][-1])
        self.assertEqual(posted, {"state": "failed", "error": "http_500:slack", "channels": {"notify_slack": {"ok": False, "why": "http_500"}}})
        # A store from before it keeps none: nothing is sent it would refuse.
        self.kept = None
        self.slack.answer = lambda m, p, b: (200, b"ok")
        self.outbox = [{"out_id": 41, "sub": COFOUNDER, "kind": "now", "message": message()}]
        self.sink.once("bromigos")
        self.assertEqual(json.loads([b for m, p, h, b in self.store.seen if m == "POST"][-1]), {"state": "sent"})
        self.assertEqual(rows()["notify.notify_slack"]["state"], "connected")

    def test_only_slacks_and_discords_own_hosts_outside_a_test_company(self):
        sink = notify.NotifySink(notify.parse_config(json.dumps({"businesses": {"bromigos": {"channel": "notify_slack"}}}), {"bromigos"}),
                                 self.dir.name, "", lambda: None, lambda **f: None)
        self.assertIsNone(sink.address("bromigos", "notify_slack"), "the stand-in's address is not Slack's")
        for name, url, ok in (("notify_slack", "https://hooks.slack.com/services/T0/B0/xyz", True),
                              ("notify_slack", "https://discord.com/api/webhooks/1/abc", False),
                              ("notify_discord", "https://discord.com/api/webhooks/1/abc", True),
                              ("notify_discord", "http://discord.com/api/webhooks/1/abc", False),
                              ("notify_discord", "https://evil.example/api/webhooks/1/abc", False)):
            self.write("bromigos", name, url)
            self.assertEqual(sink.address("bromigos", name) is not None, ok, (name, url))
        # No address at all: the list says how to connect it.
        rows = notify.catalogue_rows(notify.NotifySink(notify.parse_config(json.dumps({"businesses": {"acme": {"channel": "notify_discord"}}}), {"acme"}),
                                                       self.dir.name, "", lambda: None, lambda **f: None), "acme", connections.entry)
        self.assertEqual(rows[0]["state"], "not_connected")
        self.assertEqual(rows[0]["needs"], "Make an incoming webhook in Discord, then: bromigos connect token --company acme --name notify_discord")

    def test_an_older_store_and_a_bad_configuration(self):
        self.store.answer = lambda m, p, b: (404, {"error": {"code": "not_found"}})
        self.assertEqual(self.sink.once("bromigos"), -1)
        self.assertEqual(self.slack.seen + self.discord.seen, [])
        for bad in ({"businesses": {"other": {}}}, {"businesses": {"bromigos": {"channel": "slack"}}}, {"businesses": {"bromigos": {"people": {OWNER: "x"}}}},
                    {"businesses": {}, "extra": 1}, {"businesses": {}, "test_hosts": ["http://x"]}):
            with self.assertRaises(notify.NotifyConfigError, msg=bad):
                notify.parse_config(json.dumps(bad), {"bromigos"})

    def test_a_company_with_slack_and_discord_listed_posts_to_whichever_is_connected(self):
        config = notify.parse_config(json.dumps({"businesses": {"bromigos": {"channel": ["notify_slack", "notify_discord"]}},
                                                 "test_hosts": [self.slack.host, self.discord.host]}), {"bromigos"})
        sink = notify.NotifySink(config, self.dir.name, f"http://{self.store.host}/v1/append", lambda: "w" + "x" * 40, lambda **f: None)
        self.outbox = [{"out_id": 30, "sub": COFOUNDER, "kind": "now", "message": message()}]
        sink.once("bromigos")
        self.assertEqual((len(self.slack.seen), len(self.discord.seen)), (1, 0), "only Slack is connected")
        self.write("bromigos", "notify_discord", f"http://{self.discord.host}/api/webhooks/2/def")
        self.outbox = [{"out_id": 31, "sub": COFOUNDER, "kind": "now", "message": message()}]
        sink.once("bromigos")
        self.assertEqual((len(self.slack.seen), len(self.discord.seen)), (2, 1), "both connected: both get it")
        self.assertEqual([r["id"] for r in notify.catalogue_rows(sink, "bromigos", connections.entry)], ["notify.notify_slack", "notify.notify_discord"])

    def test_each_take_says_which_company_channels_are_held_and_an_older_store_is_asked_plainly(self):
        self.outbox = []
        self.sink.once("bromigos")
        (get,) = [p for m, p, h, b in self.store.seen if m == "GET"]
        self.assertTrue(get.endswith("&company=notify_slack&held=notify_slack"), get)
        # A store from before them refuses the words: asked again without them, from then on.
        self.store.answer = lambda m, p, b: (400, {"error": {"code": "bad_request"}}) if "company=" in p else self.store_answer(m, p, b)
        self.assertEqual(self.sink.once("bromigos"), 0)
        self.outbox = [{"out_id": 50, "sub": COFOUNDER, "kind": "now", "message": message()}]
        self.assertEqual(self.sink.once("bromigos"), 1)
        self.assertNotIn("company=", [p for m, p, h, b in self.store.seen if m == "GET"][-1])
        # Nothing held: the company's channel is named, held is empty.
        sink = notify.NotifySink(notify.parse_config(json.dumps({"businesses": {"bromigos": {"channel": ["notify_slack", "notify_discord"]}},
                                                                 "test_hosts": [self.slack.host]}), {"bromigos"}),
                                 self.dir.name, "", lambda: None, lambda **f: None)
        self.assertEqual(sink.held("bromigos"), (["notify_slack", "notify_discord"], ["notify_slack"]))

    def test_a_must_see_goes_to_the_company_channel_and_a_test_to_its_own_channel_only(self):
        must_see = dict(message(("The replicate budget is spent: 50 of 50 USD this month.",), title="Bromigos: for the founders"), kind="must_see")
        test = dict(message(("Test from your lab: notices for Bromigos reach this channel.",), title="Test from your lab"), kind="test")
        self.outbox = [{"out_id": 60, "sub": None, "kind": "must_see", "message": must_see},
                       {"out_id": 61, "sub": None, "kind": "test", "channel": "notify_discord_nick", "message": test},
                       {"out_id": 62, "sub": None, "kind": "test", "channel": "notify_discord_other", "message": test},
                       {"out_id": 63, "sub": None, "kind": "test", "channel": "notify_slack_gone", "message": test}]
        self.kept = {}
        self.assertEqual(self.sink.once("bromigos"), 4)
        self.assertEqual(len(self.slack.seen), 1, "the must-see, to the company's channel")
        self.assertIn("budget is spent", json.dumps(json.loads(self.slack.seen[0][3])))
        self.assertEqual(len(self.discord.seen), 1, "the test, to its own channel only")
        self.assertIn("Test from your lab", json.loads(self.discord.seen[0][3])["content"])
        answers = {p: json.loads(b) for m, p, h, b in self.store.seen if m == "POST"}
        self.assertEqual(answers["/v1/notify/out/60/result"], {"state": "sent", "channels": {"notify_slack": {"ok": True, "why": None}}})
        self.assertEqual(answers["/v1/notify/out/61/result"], {"state": "sent", "channels": {"notify_discord_nick": {"ok": True, "why": None}}})
        self.assertEqual(answers["/v1/notify/out/62/result"], {"state": "failed", "error": "not_configured"}, "a channel the settings do not name")
        config = notify.parse_config(json.dumps({"businesses": {"bromigos": {"channel": "notify_slack", "people": {OWNER: "notify_slack_gone"}}},
                                                 "test_hosts": [self.slack.host]}), {"bromigos"})
        sink = notify.NotifySink(config, self.dir.name, "", lambda: None, lambda **f: None)
        self.assertEqual(sink.deliver_each("bromigos", {"sub": None, "channel": "notify_slack_gone", "message": test}),
                         ("failed", "no_address:slack", {"notify_slack_gone": {"ok": False, "why": "no_address"}}), "named, but no address held")

    def test_nothing_stored_apart_from_what_is_stored_not_being_a_webhook(self):
        """`no_address` when nothing is stored; `not_a_webhook` when what is
        stored is not that channel's webhook address. The value, any part of
        it and its length never reach a log line or an answer."""
        test = dict(message(("Test from your lab: notices for Bromigos reach this channel.",), title="Test from your lab"), kind="test")
        config = notify.parse_config(json.dumps({"businesses": {"bromigos": {"channel": ["notify_slack", "notify_slack_two", "notify_discord"]}},
                                                 "test_hosts": [self.slack.host]}), {"bromigos"})
        sink = notify.NotifySink(config, self.dir.name, f"http://{self.store.host}/v1/append", lambda: "w" + "x" * 40, lambda **f: self.lines.append(f))

        def tried(channel):
            self.outbox = [{"out_id": 70, "sub": None, "kind": "test", "channel": channel, "message": test}]
            self.kept = {}
            sink.once("bromigos")
            return json.loads([b for m, p, h, b in self.store.seen if m == "POST"][-1])

        # Nothing stored: the old reason.
        self.assertEqual(tried("notify_discord"), {"state": "failed", "error": "no_address:discord",
                                                   "channels": {"notify_discord": {"ok": False, "why": "no_address"}}})
        self.write("bromigos", "notify_discord", "   ")
        self.assertEqual(tried("notify_discord")["error"], "no_address:discord", "only blanks: nothing stored")
        # Stored, but not a webhook address: each kind of wrong value.
        secret = "xoxb-" + "1234567890-SECRETVALUE-abcdef"   # built, so this file holds no token-shaped string
        values = (secret, f"https://example.org/{secret}", f"https://discord.com/api/webhooks/1/{secret}",  # Discord's, on a Slack channel
                  f"http://hooks.slack.com/services/T0/B0/{secret}", "https://hooks.slack.com/services/" + secret + " and more")
        for value in values:
            self.write("bromigos", "notify_slack", value)
            self.assertEqual(sink.address_or_why("bromigos", "notify_slack"), (None, "not_a_webhook"), value)
            self.assertEqual(tried("notify_slack"), {"state": "failed", "error": "not_a_webhook:slack",
                                                     "channels": {"notify_slack": {"ok": False, "why": "not_a_webhook"}}}, value)
        with open(f"{self.dir.name}/bromigos@notify_slack/token", "wb") as handle:
            handle.write(b"https://hooks.slack.com/services/\xff\xfe" + secret.encode())
        self.assertEqual(sink.address_or_why("bromigos", "notify_slack"), (None, "not_a_webhook"), "not even text")
        # On the Connections list: not connected, with the one step, and nothing of the value.
        rows = {r["id"]: r for r in notify.catalogue_rows(sink, "bromigos", connections.entry)}
        self.assertEqual(rows["notify.notify_slack"]["state"], "not_connected")
        # A valid webhook: sent.
        self.write("bromigos", "notify_slack_two", f"http://{self.slack.host}/services/T0/B0/{secret}")
        self.assertEqual(tried("notify_slack_two"), {"state": "sent", "channels": {"notify_slack_two": {"ok": True, "why": None}}})
        self.assertEqual(len(self.slack.seen), 1)
        # Never the value, a part of it or its length.
        said = json.dumps(self.lines) + json.dumps(rows) + "".join(b.decode() for m, p, h, b in self.store.seen if m == "POST")
        for part in ("SECRETVALUE", "xoxb", "example.org", "1234567890"):
            self.assertNotIn(part, said)
        for value in values:
            self.assertNotIn(str(len(value)), said)
        self.assertIn({"event": "notify", "business": "bromigos", "connection": "notify_slack", "result": "failed", "reason": "not_a_webhook"}, self.lines)

    def test_a_store_that_does_not_answer_is_told_to_the_company_channel_directly_then_its_return(self):
        """2026-12-12: the store crash-looped two hours and nobody was told,
        since the store makes every notice. Ten minutes without it, the sink
        says so itself, once; then once more when it answers again."""
        now = [1_000_000.0]
        down = [True]
        self.store.answer = lambda m, p, b: (503, {}) if down[0] else self.store_answer(m, p, b)
        config = notify.parse_config(json.dumps({"businesses": {"bromigos": {"channel": "notify_slack", "people": {OWNER: "notify_discord_nick"}}},
                                                 "test_hosts": [self.slack.host, self.discord.host]}), {"bromigos"})
        sink = notify.NotifySink(config, self.dir.name, f"http://{self.store.host}/v1/append", lambda: "w" + "x" * 40,
                                 lambda **f: self.lines.append(f), clock=lambda: now[0])
        sink.once("bromigos")
        now[0] += notify.STORE_DOWN_SECONDS - 1
        sink.once("bromigos")
        self.assertEqual(self.slack.seen, [], "not before ten minutes")
        now[0] += 1
        sink.once("bromigos")
        (told,) = self.slack.seen
        body = json.loads(told[3])
        self.assertEqual(body["blocks"][0]["text"]["text"], "The session store is not answering")
        self.assertIn("(10 min)", body["text"])
        self.assertEqual(self.discord.seen, [], "the company's channel, not a founder's own")
        now[0] += 60
        sink.once("bromigos")
        self.assertEqual(len(self.slack.seen), 1, "once per outage")
        self.assertEqual([l["event"] for l in self.lines if l["event"].startswith("notify_store")], ["notify_store_down"])
        down[0] = False
        self.outbox = []
        sink.once("bromigos")
        self.assertEqual(json.loads(self.slack.seen[1][3])["blocks"][0]["text"]["text"], "The session store answers again")
        self.assertIn("(11 min)", json.loads(self.slack.seen[1][3])["text"])
        sink.once("bromigos")
        self.assertEqual(len(self.slack.seen), 2)
        self.assertNotIn("xyz", json.dumps(self.lines), "an address is never logged")

    def test_a_store_down_notice_that_did_not_go_out_is_tried_again_and_a_short_blip_says_nothing(self):
        now = [2_000_000.0]
        self.slack.answer = lambda m, p, b: (500, b"no")
        self.store.answer = lambda m, p, b: (502, {})
        config = notify.parse_config(json.dumps({"businesses": {"bromigos": {"channel": "notify_slack"}}, "test_hosts": [self.slack.host]}), {"bromigos"})
        sink = notify.NotifySink(config, self.dir.name, f"http://{self.store.host}/v1/append", lambda: "w" + "x" * 40,
                                 lambda **f: self.lines.append(f), clock=lambda: now[0])
        sink.once("bromigos")
        now[0] += notify.STORE_DOWN_SECONDS
        sink.once("bromigos")
        now[0] += 10
        sink.once("bromigos")
        self.assertEqual(len(self.slack.seen), 1, "not again at once")
        now[0] += notify.STORE_DOWN_RETRY_SECONDS
        self.slack.answer = lambda m, p, b: (200, b"ok")
        sink.once("bromigos")
        self.assertEqual(len(self.slack.seen), 2)
        # A store back within ten minutes was never told, so says nothing.
        self.store.answer = self.store_answer
        sink.once("bromigos")
        self.slack.seen.clear()
        self.store.answer = lambda m, p, b: (503, {})
        sink.once("bromigos")
        now[0] += 60
        sink.once("bromigos")
        self.store.answer = self.store_answer
        sink.once("bromigos")
        self.assertEqual(self.slack.seen, [])

    def test_the_bodies_carry_only_the_message(self):
        long = message(lines=[f"Line {n} <b>&</b>" for n in range(12)])
        slack = notify.slack_body(long)
        self.assertIn("Line 0 &lt;b&gt;&amp;&lt;/b&gt;", json.dumps(slack))
        discord = notify.discord_body(long)
        self.assertEqual(len(discord["embeds"]), 10)
        self.assertIn("and 2 more", discord["content"])
        same = message(lines=["One", "Two"])
        for item in same["items"]:
            item["link"] = "https://lab.example/c/a/s/1"
        self.assertEqual([e.get("url") for e in notify.discord_body(same)["embeds"]], ["https://lab.example/c/a/s/1", None], "Discord would show the first alone")
        noted = dict(long, note="Links open the Lab board on your private network.")
        self.assertEqual(notify.slack_body(noted)["blocks"][-1]["elements"][0]["text"], noted["note"])
        self.assertTrue(notify.discord_body(noted)["content"].endswith("\n" + noted["note"]))


if __name__ == "__main__":
    unittest.main()
