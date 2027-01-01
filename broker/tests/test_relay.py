"""relay.py: the event bus's broker side (docs/events.md), against a
stand-in relay and a stand-in store's writers' port, never the real ones."""

import hashlib
import hmac
import json
import os
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import relay  # noqa: E402
from webhook import Wakes  # noqa: E402

KEY = b"k" * 48
GITHUB = {"name": "github", "kind": "github", "arrives": "relay",
          "rules": [{"when": {"type": ["check_suite.completed", "pull_request.closed", "issues.labeled"]}, "then": ["tick"]},
                    {"when": {"type": "release.published"}, "then": ["schedule"]}]}


def config(sources=(GITHUB,), relay_url="https://events.example.org", businesses=("acme",)):
    return json.dumps({"relay": relay_url, "businesses": {b: {"sources": list(sources)} for b in businesses}})


def item(delivery="d1", kind="check_suite.completed", subject="acme/app#12", source="github", **more):
    return {"seq": 1, "source": source, "type": kind, "subject": subject, "delivery": delivery, "at": "2026-12-02T18:04:11Z", **more}


class Store:
    """The store's writers' port: `appended` once per key, then `duplicate`."""

    def __init__(self):
        self.url, self.keys, self.batches, self.away = "http://sessions.example:8091/v1/append", set(), [], False

    def token(self):
        return "w" * 43

    def send(self, url, headers, body, timeout):
        if self.away:
            raise OSError("refused")
        data = json.loads(body)
        self.batches.append((headers["Session-Tenant"], data["events"]))
        receipts = []
        for event in data["events"]:
            key = event["source"]["key"]
            receipts.append({"status": "duplicate" if key in self.keys else "appended"})
            self.keys.add(key)
        return 200, json.dumps({"schema": 1, "receipts": receipts}).encode()


class Broker:
    def __init__(self):
        self.lines, self.wakes, self.sessions = [], Wakes(min_seconds=0), Store()

    def log(self, **fields):
        self.lines.append(fields)


class Relay:
    """The relay's pull: what it holds after the cursor, deleted when acknowledged."""

    def __init__(self, held=()):
        self.held, self.asked = list(held), []

    def __call__(self, method, url, headers, body, timeout):
        parts = urlsplit(url)
        self.asked.append((method, parts.path, parse_qs(parts.query), headers.get("Authorization")))
        if headers.get("Authorization") != f"Bearer {relay.pull_token(KEY)}":
            return 401, b"{}"
        after = int(parse_qs(parts.query)["after"][0])
        self.held = [e for e in self.held if e["seq"] > after]
        events = self.held[:relay.MAX_PULL_EVENTS]
        return 200, json.dumps({"events": events, "cursor": events[-1]["seq"] if events else after, "dropped": 0}).encode()


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self.dir.name, "keys", "acme"))
        with open(os.path.join(self.dir.name, "keys", "acme", relay.KEY_FILE), "wb") as handle:
            handle.write(KEY + b"\n")
        self.broker = Broker()

    def tearDown(self):
        self.dir.cleanup()

    def follower(self, http, text=None, state=True):
        cfg = relay.parse_events_config(text or config(), {"acme", "other"})
        return relay.RelayFollower(self.broker, cfg, os.path.join(self.dir.name, "keys"), state_dir=self.dir.name if state else "", http=http,
                                   clock=lambda: 1_764_700_000.0, sleep=lambda _s: None)


class Registry(unittest.TestCase):
    def parse(self, sources, **kw):
        return relay.parse_events_config(config(sources, **kw), {"acme"})

    def test_a_good_registry(self):
        cfg = self.parse([GITHUB])
        self.assertEqual(cfg.relay_businesses(), ["acme"])
        source = cfg.businesses["acme"]["github"]
        self.assertEqual(source.actions("check_suite.completed", {}), ("tick",))
        self.assertEqual(source.actions("release.published", {}), ("schedule",))
        self.assertEqual(source.actions("push", {}), ())
        self.assertEqual((source.max_per_hour, source.max_per_day), (3, 12))

    def test_refused_naming_the_line(self):
        cases = [
            (dict(GITHUB, kind="rss"), "kind"),
            (dict(GITHUB, arrives="checked"), "GitHub arrives through the relay"),
            (dict(GITHUB, name="Git Hub"), "name"),
            (dict(GITHUB, rules=[{"when": {"type": "x"}, "then": ["deploy"]}]), "not one of"),
            (dict(GITHUB, rules=[{"when": {"type": "x"}, "then": ["vector"]}]), "not built yet"),
            (dict(GITHUB, rules=[{"when": {"type": "x"}, "then": ["ticket"]}]), "a ticket needs a repository"),
            (dict(GITHUB, rules=[{"when": {"facts": {"body": "x"}}, "then": ["tick"]}]), "when.facts"),
            (dict(GITHUB, max_per_hour=1000), "max_per_hour"),
            (dict(GITHUB, secret="x"), "name"),
            (dict(GITHUB, subscription="projects/acme-prod/subscriptions/alerts"), "only for a pubsub or gmail source"),
        ]
        for source, words in cases:
            with self.assertRaises(relay.EventsConfigError) as caught:
                self.parse([source])
            self.assertIn(words, str(caught.exception), source)
        with self.assertRaises(relay.EventsConfigError):
            relay.parse_events_config(config(businesses=("stranger",)), {"acme"})
        with self.assertRaises(relay.EventsConfigError):
            self.parse([GITHUB], relay_url="")
        with self.assertRaises(relay.EventsConfigError):
            self.parse([GITHUB, GITHUB])

    def test_money_and_the_like_only_inform(self):
        for cls in ("money", "secrets", "signin", "legal", "outward"):
            with self.assertRaises(relay.EventsConfigError) as caught:
                self.parse([dict(GITHUB, **{"class": cls})])
            self.assertIn("may only inform", str(caught.exception))
        # The unchanged slice-1 registry: a GitHub source that is on, waiting for nothing.
        cfg = self.parse([GITHUB])
        self.assertEqual((cfg.held_sources(), cfg.off_sources()), ([], []))
        cfg = self.parse([dict(GITHUB, **{"class": "money"}, rules=[{"when": {}, "then": ["brief"]}])])
        self.assertEqual(cfg.businesses["acme"]["github"].actions("anything", {}), ("brief",))

    def test_the_derived_secrets(self):
        self.assertEqual(relay.pull_token(KEY), hmac.new(KEY, b"pull", hashlib.sha256).hexdigest())
        self.assertEqual(relay.source_secret(KEY, "github"), hmac.new(KEY, b"source|github", hashlib.sha256).hexdigest())
        self.assertNotEqual(relay.pull_token(KEY), relay.source_secret(KEY, "github"))


class Shape(unittest.TestCase):
    source = relay.Source("github", "github", "relay")

    def test_identity_only(self):
        event, facts = relay.store_event(self.source, item(facts={"conclusion": "success", "merged": True, "title": "Fix it", "label": "a@b.example"},
                                                           refs=["acme/app#14", "acme/app#12", "two words"], body="the whole payload"))
        self.assertEqual(facts, {"conclusion": "success", "merged": "true"})
        self.assertEqual(event["source"], {"adapter": "events", "key": "events/github/d1"})
        self.assertEqual(event["session"]["anchor"], "events:github")
        self.assertEqual(event["payload"], {"source": "github", "type": "check_suite.completed", "subject": "acme/app#12", "delivery": "d1",
                                            "at": "2026-12-02T18:04:11Z", "facts": [{"name": "conclusion", "value": "success"},
                                                                                    {"name": "merged", "value": "true"}],
                                            "refs": ["acme/app#14"]})
        self.assertNotIn("the whole payload", json.dumps(event))

    def test_a_pull_requests_engine_branch_and_head_commit(self):
        _event, facts = relay.store_event(self.source, item(kind="pull_request.closed", facts={"merged": "true", "head": "agent/issue-7", "sha": "9b1c2d3"}))
        self.assertEqual(facts, {"merged": "true", "head": "agent/issue-7", "sha": "9b1c2d3"})
        _event, facts = relay.store_event(self.source, item(kind="pull_request.opened", facts={"head": "someone/launch-plan", "sha": "9b1c2d3e4f5a"}))
        self.assertEqual(facts, {}, "only the engine's own branch, and a 7-character sha")

    def test_refused_shapes(self):
        for bad, why in ((item(kind="Check Suite"), "type_not_valid"), (item(subject=""), "subject_not_valid"),
                         (item(delivery="../x"), "delivery_not_valid"), (dict(item(), at="yesterday"), "time_not_valid")):
            self.assertEqual(relay.store_event(self.source, bad), (None, why))


class Follow(Case):
    def test_written_down_then_the_bell(self):
        stand_in = Relay([item("d1", seq=1), dict(item("d2", "release.published", "acme/app@v1.2.0"), seq=2),
                          dict(item("d3", "push"), seq=3)])
        follower = self.follower(stand_in)
        self.assertEqual(follower.once("acme"), "pulled")
        tenant, events = self.broker.sessions.batches[0]
        self.assertEqual((tenant, [e["source"]["key"] for e in events]), ("acme", ["events/github/d1", "events/github/d2", "events/github/d3"]))
        self.assertEqual(self.broker.wakes.take("acme"), True, "the check's event rang the bell")
        lines = [line for line in self.broker.lines if line.get("event") == "event_bus"]
        self.assertEqual([(line["delivery"], line["result"], line["actions"]) for line in lines],
                         [("d1", "appended", ["tick"]), ("d2", "appended", ["schedule"]), ("d3", "appended", [])])
        self.assertEqual(follower.cursors["acme"], 3)
        with open(os.path.join(self.dir.name, relay.CURSORS_NAME)) as handle:
            self.assertEqual(json.load(handle), {"acme": 3})
        self.assertEqual(follower.once("acme"), "quiet")
        self.assertEqual(stand_in.asked[-1][2]["after"], ["3"], "the next pull acknowledges what the store took")

    def test_a_replayed_delivery_acts_once(self):
        follower = self.follower(Relay([item("d1", seq=1)]))
        follower.once("acme")
        self.assertTrue(self.broker.wakes.take("acme"))
        again = self.follower(Relay([dict(item("d1"), seq=7)]), state=False)
        self.assertEqual(again.once("acme"), "pulled")
        self.assertFalse(self.broker.wakes.take("acme"), "the store said duplicate: nothing rang")
        self.assertEqual(self.broker.lines[-1]["result"], "duplicate")

    def test_the_cursor_holds_while_the_store_is_away(self):
        stand_in = Relay([item("d1", seq=1)])
        follower = self.follower(stand_in)
        self.broker.sessions.away = True
        self.assertEqual(follower.once("acme"), "store_away")
        self.assertEqual(follower.cursors.get("acme", 0), 0)
        self.assertFalse(self.broker.wakes.take("acme"))
        self.broker.sessions.away = False
        self.assertEqual(follower.once("acme"), "pulled")
        self.assertEqual(follower.cursors["acme"], 1)
        self.assertTrue(self.broker.wakes.take("acme"))

    def test_a_restart_carries_on_from_the_kept_cursor(self):
        self.follower(Relay([item("d1", seq=4)])).once("acme")
        later = self.follower(Relay())
        self.assertEqual(later.cursors, {"acme": 4})

    def test_unknown_sources_and_bad_events_never_block_the_rest(self):
        stand_in = Relay([dict(item("d1", source="stripe"), seq=1), dict(item("d2", kind="BAD"), seq=2), dict(item("d3"), seq=3)])
        follower = self.follower(stand_in)
        self.assertEqual(follower.once("acme"), "pulled")
        self.assertEqual([e["source"]["key"] for e in self.broker.sessions.batches[0][1]], ["events/github/d3"])
        self.assertEqual(follower.cursors["acme"], 3)
        refused = [line.get("reason") for line in self.broker.lines if line.get("result") == "refused"]
        self.assertEqual(refused, ["unknown_source", "type_not_valid"])

    def test_no_key_a_refusal_and_a_broken_relay(self):
        os.remove(os.path.join(self.dir.name, "keys", "acme", relay.KEY_FILE))
        self.assertEqual(self.follower(Relay()).once("acme"), "no_key")
        with open(os.path.join(self.dir.name, "keys", "acme", relay.KEY_FILE), "wb") as handle:
            handle.write(b"x" * 40)
        self.assertEqual(self.follower(Relay()).once("acme"), "refused", "another key's token is refused by the relay")

        def broken(*_a):
            raise OSError("timeout")
        self.assertEqual(self.follower(broken).once("acme"), "broken")
        self.assertEqual(self.follower(lambda *a: (200, b"[]")).once("acme"), "not_json")
        self.assertEqual(self.follower(lambda *a: (200, b'{"events": [], "cursor": -1}')).once("acme"), "not_json", "a cursor never goes back")

    def test_a_new_relay_resets_the_cursor_only_when_it_says_so(self):
        self.follower(Relay([item("d1", seq=9)])).once("acme")
        back = self.follower(lambda *a: (200, b'{"events": [], "cursor": 2}'))
        self.assertEqual(back.once("acme"), "not_json")
        self.assertEqual(back.cursors["acme"], 9)
        reset = self.follower(lambda *a: (200, json.dumps({"events": [dict(item("d2"), seq=1)], "cursor": 1, "reset": True}).encode()))
        self.assertEqual(reset.once("acme"), "pulled")
        self.assertEqual(reset.cursors["acme"], 1)

    def test_never_a_key_or_a_body_in_the_log(self):
        follower = self.follower(Relay([dict(item("d1", body="secret body"), seq=1)]))
        follower.once("acme")
        said = json.dumps(self.broker.lines)
        for word in (KEY.decode(), relay.pull_token(KEY), "secret body"):
            self.assertNotIn(word, said)


class PullAudit(Case):
    def test_http_status_preserves_waits_cursor_and_safe_audits(self):
        responses = iter([401, 403, 503, 503, 600, None])
        paths = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                status = next(responses)
                if status is None:
                    self.close_connection = True
                    return
                self.send_response(status)
                self.end_headers()
                self.wfile.write(b"private response body and token")

            def log_message(self, *_args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                follower = self.follower(relay._http)
                follower.config = replace(follower.config, relay=f"http://127.0.0.1:{server.server_port}")
                follower._keep_cursor("acme", 7)
                waits = []

                def sleep(seconds):
                    waits.append(seconds)
                    if len(waits) == 6:
                        follower.stop.set()

                follower._sleep = sleep
                follower.follow("acme")
            finally:
                server.shutdown()
                thread.join(timeout=5)

        lines = [line for line in self.broker.lines if line.get("event") == "event_relay"]
        self.assertEqual([(line["result"], line["reason"], line.get("status")) for line in lines],
                         [("waiting", "refused", 401), ("waiting", "refused", 403),
                          ("retrying", "status", 503), ("retrying", "status", 503),
                          ("retrying", "status", None), ("retrying", "broken", None)])
        self.assertEqual(waits, [600, 600, 1, 2, 5, 10])
        self.assertEqual([line.get("wait") for line in lines], [None, None, 1, 2, 5, 10])
        self.assertEqual([parse_qs(urlsplit(path).query)["after"] for path in paths], [["7"]] * 6)
        self.assertEqual(self.follower(Relay()).cursors, {"acme": 7})
        self.assertEqual(self.broker.sessions.batches, [])
        self.assertFalse(self.broker.wakes.take("acme"))
        said = json.dumps(lines)
        for secret in (KEY.decode(), relay.pull_token(KEY), "private response body", "http://", "after=", "Authorization"):
            self.assertNotIn(secret, said)

    def test_invalid_status_values_never_enter_retry_audits(self):
        for status in (None, True, False, 0, 99, 600, 503.0, "503 private token"):
            with self.subTest(status=status):
                self.broker.lines.clear()
                follower = self.follower(lambda *_args: (status, b"private body"))
                follower._sleep = lambda _seconds: follower.stop.set()
                follower.follow("acme")
                line = self.broker.lines[-1]
                self.assertEqual((line["event"], line["reason"], line["wait"]), ("event_relay", "status", 1))
                self.assertNotIn("status", line)
                self.assertNotIn("private", json.dumps(line))


class Replay(Case):
    def app(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        os.makedirs(os.path.join(self.dir.name, "app", "acme"))
        pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        for name, value in (("github_app_id", b"123456"), ("github_app_private_key", pem)):
            with open(os.path.join(self.dir.name, "app", "acme", name), "wb") as handle:
                handle.write(value)

    def test_what_the_relay_did_not_take_is_delivered_again(self):
        self.app()
        asked = []
        deliveries = [{"id": 1, "guid": "g-ok", "status_code": 200, "delivered_at": "2026-12-02T17:00:00Z"},
                      {"id": 2, "guid": "g-failed", "status_code": 502, "delivered_at": "2026-12-02T17:10:00Z"},
                      {"id": 3, "guid": "g-failed", "status_code": 0, "delivered_at": "2026-12-02T17:11:00Z"},
                      {"id": 4, "guid": "g-later-ok", "status_code": 0, "delivered_at": "2026-12-02T17:20:00Z"},
                      {"id": 5, "guid": "g-later-ok", "status_code": 202, "delivered_at": "2026-12-02T17:21:00Z"},
                      {"id": 6, "guid": "g-old", "status_code": 500, "delivered_at": "2026-11-20T17:20:00Z"}]

        def github(method, url, headers, body, timeout):
            asked.append((method, urlsplit(url).path))
            self.assertTrue(headers["Authorization"].startswith("Bearer ey"))
            return (200, json.dumps(deliveries).encode()) if method == "GET" else (202, b"{}")
        follower = self.follower(github)
        follower.app_dir = os.path.join(self.dir.name, "app")
        follower.clock = lambda: datetime(2026, 12, 2, 18, 0, tzinfo=timezone.utc).timestamp()
        result = follower.replay("acme")
        self.assertEqual(result, {"result": "checked", "listed": 6, "asked_again": 1, "not_asked": 0})
        self.assertEqual(asked, [("GET", "/app/hook/deliveries"), ("POST", "/app/hook/deliveries/2/attempts")])
        for _ in range(5):
            follower.replay("acme")
        self.assertEqual(sum(1 for a in asked if a[0] == "POST"), relay.REPLAY_TRIES, "at most three asks a delivery")

    def test_without_the_app_nothing_is_asked(self):
        follower = self.follower(lambda *a: self.fail("nothing is asked"))
        self.assertEqual(follower.replay("acme"), {"result": "no_events_app"})


if __name__ == "__main__":
    unittest.main()
