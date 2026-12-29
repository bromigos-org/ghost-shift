"""A business's connections (connections.py; docs/connections.md): the
catalogue every surface shows, built from what the broker's desks already
know, never a value; and the reporter that sends it to the session store."""

import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import broker  # noqa: E402
import connections  # noqa: E402
import credentials  # noqa: E402
import google_desk  # noqa: E402
import test_broker  # noqa: E402
from test_broker import ACCOUNT_ONE, ACCOUNT_TWO  # noqa: E402

SECRET = re.compile(re.escape(ACCOUNT_ONE) + "|" + re.escape(ACCOUNT_TWO) + "|refresh-s3cr3t|client-s3cr3t")


def setUpModule():
    if "github" not in test_broker.KEYS:
        test_broker.setUpModule()


class Catalogue(test_broker.Case):
    def setUp(self):
        super().setUp()
        self.broker.book = credentials.CredentialBook(lambda: self.now)

    def rows(self, config=None):
        return {row["id"]: row for row in connections.catalogue(self.broker, "example", config)}

    def test_every_group_has_a_row_and_gaps_are_rows(self):
        rows = self.rows()
        self.assertEqual({row["group"] for row in rows.values()}, set(connections.GROUPS))
        self.assertEqual(rows["google"]["state"], "not_connected")
        self.assertEqual(rows["google"]["connect"], "oauth")
        self.assertEqual(rows["mail"]["state"], "not_connected")
        self.assertIn("Connect Google Workspace first", rows["mail"]["needs"])
        self.assertEqual(rows["github"]["state"], "not_connected")
        self.assertEqual(rows["switches"]["state"], "off")
        self.assertEqual(rows["social"]["state"], "not_available")
        for row in rows.values():
            self.assertIn(row["state"], connections.STATES)
            self.assertIn(row["connect"], connections.CONNECT)

    def test_claude_accounts_are_connected_and_never_their_value(self):
        rows = self.rows()
        self.assertEqual(rows["claude_1"]["state"], "connected")
        self.assertEqual(rows["claude_1"]["account"], "1")
        self.assertIsNone(rows["claude_1"]["borrowed_from"])
        self.assertIsNone(SECRET.search(json.dumps(rows)))

    def test_the_pools_accounts_say_where_they_come_from_and_their_label(self):
        rows = self.rows({"example": {"accounts_from": "parent"}})
        self.assertEqual(rows["claude_2"]["borrowed_from"], "parent")
        self.assertIn("the Claude pool, which every company shares", rows["claude_2"]["detail"])
        self.assertEqual(rows["claude_2"]["connect"], "lab")
        with open(os.path.join(self.broker.accounts_dir, "example", "claude_2_label"), "w", encoding="ascii") as handle:
            handle.write("Bromigos address\n")
        with open(os.path.join(self.broker.accounts_dir, "example", "claude_1_label"), "w", encoding="ascii") as handle:
            handle.write("sk-ant-oat01-" + "x" * 80)
        rows = self.rows()
        self.assertEqual(rows["claude_2"]["as_whom"], "Bromigos address")
        self.assertIsNone(rows["claude_1"]["as_whom"], "a file that is not a label is no label")

    def test_a_refusal_after_the_last_use_is_needs_signing_in_again(self):
        self.broker.book.ok("example", "claude_1", "setup_token")
        self.now += 60
        self.broker.book.refused("example", "claude_1", "setup_token", "token_refused")
        self.assertEqual(self.rows()["claude_1"]["state"], "needs_signin")
        self.now += 60
        self.broker.book.ok("example", "claude_1", "setup_token")
        self.assertEqual(self.rows()["claude_1"]["state"], "connected")

    def test_last_use_is_to_the_hour(self):
        self.broker.book.ok("example", "claude_1", "setup_token")
        last = self.rows()["claude_1"]["last_ok"]
        self.assertTrue(last.endswith(":00:00Z"), last)

    def test_a_token_that_expires_soon_says_so(self):
        issued = connections._iso(self.now - 360 * 86400)[:10]
        with open(os.path.join(self.dir.name, "example", "claude_1_issued"), "w", encoding="ascii") as handle:
            handle.write(issued)
        self.assertEqual(self.rows()["claude_1"]["state"], "expiring")

    def google(self, files: dict, config: dict | None = None):
        folder = os.path.join(self.dir.name, "google")
        os.makedirs(os.path.join(folder, "example"), exist_ok=True)
        for name, value in files.items():
            with open(os.path.join(folder, "example", name), "w", encoding="ascii") as handle:
                handle.write(value)
        sites = google_desk.parse_google_config(json.dumps({"businesses": {"example": config or {"own_domains": ["example.com"]}}}), {"example"})
        self.broker.google = google_desk.GoogleDesk(sites, folder)

    def test_google_signed_in_as_whom_and_since(self):
        self.google({"client_id": "client-id.apps.googleusercontent.com", "client_secret": "client-s3cr3t", "refresh_token": "1//refresh-s3cr3t",
                     "account": "agents@example.com", "connected_at": "2026-11-30T10:00:00Z"})
        row = self.rows()["google"]
        self.assertEqual((row["state"], row["as_whom"], row["since"]), ("connected", "agents@example.com", "2026-11-30T10:00:00Z"))
        self.assertEqual(row["customer_data"], "not_marked")
        self.assertFalse(row["outward"])
        self.assertIsNone(SECRET.search(json.dumps(self.rows())))

    def test_google_metadata_of_another_shape_is_left_out(self):
        self.google({"account": "not an address <script>", "connected_at": "yesterday"})
        row = self.rows()["google"]
        self.assertEqual((row["state"], row["as_whom"], row["since"]), ("not_connected", None, None))

    def test_google_consent_needed_is_needs_signing_in_again(self):
        self.google({"client_id": "client-id.apps.googleusercontent.com", "client_secret": "client-s3cr3t", "refresh_token": "1//refresh-s3cr3t"})
        self.broker.book.refused("example", "google", "oauth_user", "consent_needed")
        self.assertEqual(self.rows()["google"]["state"], "needs_signin")

    def test_google_customer_marking_from_the_configuration(self):
        self.google({}, {"own_domains": ["example.com"], "customer_data": {"folders": ["1AbCdEfGhIjKlMnOp"]}})
        self.assertEqual(self.rows()["google"]["customer_data"], "marked")

    def test_each_google_account_is_its_own_row(self):
        """docs/google.md, "Several accounts": `google` for the default account,
        `google.<name>` for another, each with its own state, as whom, since,
        marking and who may use it."""
        self.google({"client_id": "client-id.apps.googleusercontent.com", "client_secret": "client-s3cr3t", "refresh_token": "1//refresh-s3cr3t",
                     "account": "admin@example.com", "connected_at": "2026-11-30T10:00:00Z"},
                    {"own_domains": ["example.com"], "customer_data": {"folders": ["1AbCdEfGhIjKlMnOp"]}})
        nick = os.path.join(self.dir.name, "google", "example@nick")
        os.makedirs(nick)
        for name, value in (("client_id", "client-id.apps.googleusercontent.com"), ("client_secret", "client-s3cr3t"), ("refresh_token", "1//nick-s3cr3t"),
                            ("account", "nick@example.com"), ("connected_at", "2026-11-30T11:00:00Z"), ("use", "meeting")):
            with open(os.path.join(nick, name), "w", encoding="ascii") as handle:
                handle.write(value)
        self.broker.book.refused("example", "google_nick", "oauth_user", "consent_needed")
        rows = self.rows()
        default, other = rows["google"], rows["google.nick"]
        self.assertEqual((default["default"], default["use"], default["state"], default["as_whom"], default["customer_data"]),
                         (True, "all", "connected", "admin@example.com", "marked"))
        self.assertEqual((other["default"], other["use"], other["state"], other["as_whom"], other["since"], other["customer_data"]),
                         (False, "meeting", "needs_signin", "nick@example.com", "2026-11-30T11:00:00Z", "not_marked"),
                         "its own state and its own marking: the configuration's is the default account's")
        self.assertEqual((other["group"], other["name"]), ("workspace", "Google Workspace (nick)"))
        self.assertIn("only the meeting agent", other["detail"])
        self.assertIsNone(SECRET.search(json.dumps(rows)))
        self.assertNotIn("default", rows["mail"], "only a Google account's row has the new keys")

    def test_the_fleet_row_from_the_ticks_own_feed(self):
        """The fleet itself (docs/connections.md): its switch and when a tick was last heard (the
        feed the tick leaves here), what drives it, its timer pool and its shells' egress mode (the
        lab's facts), and the engine commit its control repository carries."""
        facts = {"example": {"accounts_from": None, "egress": "enforce", "timer": True}}
        row = self.rows(facts)["fleet"]
        self.assertEqual((row["group"], row["state"], row["fleet"]["enabled"], row["fleet"]["egress"], row["fleet"]["timer"]),
                         ("code", "off", None, "enforce", True))
        self.assertIn("No tick has left its report", row["detail"])
        feed = {"schema": 1, "enabled": True, "driver": "heartbeat", "engine": {"commit": "e" * 40, "taken_at": "2026-11-30T18:00:00Z"}}
        self.assertIsNone(self.broker.feeds.store("example", json.dumps(feed), self.now))
        row = self.rows(facts)["fleet"]
        self.assertEqual((row["state"], row["fleet"]["enabled"], row["fleet"]["driver"], row["fleet"]["engine"]), ("on", True, "heartbeat", "e" * 40))
        self.assertIn("its own clock", row["detail"])
        self.assertIsNotNone(row["fleet"]["heard_at"])
        self.now += 31 * 60                                   # three ticks missed and more
        row = self.rows(facts)["fleet"]
        self.assertEqual(row["state"], "off")
        self.assertIn("no tick has been heard for over half an hour", row["detail"])

    def test_a_fleet_switched_off_and_a_feed_of_another_shape(self):
        feed = {"schema": 1, "enabled": False, "driver": "something", "engine": {"commit": "not-a-commit"}}
        self.broker.feeds.store("example", json.dumps(feed), self.now)
        row = self.rows()["fleet"]
        self.assertEqual((row["state"], row["fleet"]["driver"], row["fleet"]["engine"]), ("off", None, None))
        self.assertIn("Switched off", row["detail"])

    def test_the_fleet_row_carries_the_reviews_waiting_for_a_reset(self):
        """ticket 1541: the feed's `review_waits`, each ticket and when, only while there are any,
        of the shape the store takes; anything else is left out."""
        waits = [{"repo": "app", "issue": 7, "until": "2026-12-11T00:13:00Z"}, {"repo": "app", "issue": 8, "until": "tomorrow"},
                 {"repo": "../x y", "issue": 9, "until": "2026-12-11T00:13:00Z"}, {"repo": "app", "issue": True, "until": "2026-12-11T00:13:00Z"}]
        self.broker.feeds.store("example", json.dumps({"schema": 1, "enabled": True, "review_waits": waits}), self.now)
        self.assertEqual(self.rows()["fleet"]["fleet"]["review_waits"], [{"repo": "app", "issue": 7, "until": "2026-12-11T00:13:00Z"}])
        self.broker.feeds.store("example", json.dumps({"schema": 1, "enabled": True}), self.now + 60)
        self.assertNotIn("review_waits", self.rows()["fleet"]["fleet"], "none waiting: no key a store from before it would refuse")

    def test_the_lab_facts_are_strict(self):
        for text in ('{"businesses": {"b": {"egress": "open"}}}', '{"businesses": {"b": {"timer": "yes"}}}'):
            with self.assertRaises(connections.ConnectionsConfigError, msg=text):
                connections.parse_connections_config(text, {"a", "b"})

    def test_the_egress_app_counts_only_whole(self):
        app_dir = os.path.join(self.dir.name, "egress-app")
        os.makedirs(os.path.join(app_dir, "example"))
        self.broker.egress = broker.EgressDesk(None, "", app_dir)
        for name in ("github_app_id", "github_app_installation_id"):
            with open(os.path.join(app_dir, "example", name), "w", encoding="ascii") as handle:
                handle.write("1")
        self.assertEqual(self.rows()["github"]["state"], "not_connected")
        with open(os.path.join(app_dir, "example", "github_app_private_key"), "w", encoding="ascii") as handle:
            handle.write("key")
        self.assertEqual(self.rows()["github"]["state"], "connected")


class Config(unittest.TestCase):
    def test_strict(self):
        good = connections.parse_connections_config('{"businesses": {"b": {"accounts_from": "a"}}}', {"a", "b"})
        self.assertEqual(good, {"b": {"accounts_from": "a", "egress": None, "timer": None}})
        for text in ('{"businesses": {"c": {}}}', '{"businesses": {"b": {"other": 1}}}', '{"businesses": {"b": {"accounts_from": "b"}}}',
                     '{"businesses": {}, "more": 1}', "not json"):
            with self.assertRaises(connections.ConnectionsConfigError, msg=text):
                connections.parse_connections_config(text, {"a", "b"})


class Reporting(test_broker.Case):
    def test_one_event_per_business_as_the_relay_writer(self):
        sent = []
        token_file = os.path.join(self.dir.name, "writer")
        with open(token_file, "w", encoding="ascii") as handle:
            handle.write("w" * 40)

        def send(url, headers, body, timeout):
            sent.append((url, headers, json.loads(body)))
            return 200, json.dumps({"receipts": [{"status": "appended"}]}).encode()

        self.broker.sessions = broker.SessionsRelay("http://store:8091/v1/append", token_file, send)
        result = connections.Reporter(self.broker).send_once()
        self.assertEqual(set(result.values()), {"appended"})
        self.assertEqual(sorted(h["Session-Tenant"] for _u, h, _b in sent), ["empty", "example"])
        url, headers, body = next(item for item in sent if item[1]["Session-Tenant"] == "example")
        event = body["events"][0]
        self.assertEqual((event["type"], event["session"]["anchor"], event["session"]["kind"], event["source"]["adapter"]),
                         ("connections.synced", "connections:lab", "connections", "connections"))
        self.assertRegex(event["source"]["key"], r"connections/lab/[0-9]{8}T[0-9]{6}Z")
        self.assertIsNone(SECRET.search(json.dumps(body)))

    def test_an_older_store_gets_the_list_without_the_newer_keys(self):
        """A store from before several Google accounts refuses `default` and
        `use` (`payload.entries[]_key_not_allowed:default`, as its check
        says): the list goes once more without them."""
        token_file = os.path.join(self.dir.name, "writer")
        with open(token_file, "w", encoding="ascii") as handle:
            handle.write("w" * 40)
        Catalogue.google(self, {"client_id": "client-id.apps.googleusercontent.com", "client_secret": "client-s3cr3t", "refresh_token": "1//refresh-s3cr3t"})
        sent = []

        def send(url, headers, body, timeout):
            entries = json.loads(body)["events"][0]["payload"]["entries"]
            sent.append(entries)
            if any("default" in e for e in entries):
                return 200, json.dumps({"receipts": [{"status": "refused", "reason": "payload.entries[]_key_not_allowed:default"}]}).encode()
            return 200, json.dumps({"receipts": [{"status": "appended"}]}).encode()

        self.broker.sessions = broker.SessionsRelay("http://store:8091/v1/append", token_file, send)
        result = connections.Reporter(self.broker).send_once()
        self.assertEqual(result["example"], "appended:older_store")
        self.assertFalse(any("default" in e or "use" in e for e in sent[-1]))
        self.assertEqual(len(sent), 3, "the business with Google refused once and sent once more; the other once")

    def test_no_store_no_send(self):
        self.assertEqual(connections.Reporter(self.broker).send_once(), {})

    def test_a_store_that_is_away_is_a_word(self):
        token_file = os.path.join(self.dir.name, "writer")
        with open(token_file, "w", encoding="ascii") as handle:
            handle.write("w" * 40)

        def send(*_args):
            raise broker.SessionsError("unreachable")

        self.broker.sessions = broker.SessionsRelay("http://store:8091/v1/append", token_file, send)
        self.assertEqual(set(connections.Reporter(self.broker).send_once().values()), {"SessionsError"})


if __name__ == "__main__":
    unittest.main()


class StoreTakesTheTimes(test_broker.Case):
    """docs/connections.md: every time in the Connections report is UTC
    ending in `Z`, the only form the session store's own check accepts. A
    budget's period ends at local midnight in the business's time zone, and
    the broker sent it with its offset (`2026-12-01T00:00:00-08:00`): the
    store refused the whole report (`payload.entries[].budget.
    period_end_not_a_time`), live in the sandbox on 2026-12-01, the first
    business with an acts budget. Checked with the store's own `check_event`
    and `connection_feed.check_payload`, imported from sessions/, never a
    copy of their rules, on a report the broker's own code builds from a
    real acts desk with a daily budget."""

    ZONE = "America/Los_Angeles"
    CONFIG = {"token_url": "http://127.0.0.1:18090/oauth/token", "mcp_url": "http://127.0.0.1:18090/mcp", "auth": "basic", "scopes": [], "queries": [],
              "connections": {"standin": {"auth": "token", "api_url": "http://127.0.0.1:18090/"}},
              "acts": [{"name": "proof_note", "tool": "make_proof_note", "connection": "standin", "via": "http", "path": "/v1/notes",
                        "fields": {"text": {"type": "string", "max": 120, "required": True}},
                        "answer": {"keys": ["id", "state"], "dimensions": {"state": ["made"]}, "types": {"id": {"type": "id"}}},
                        "result": {"id": "id", "status": "state"}, "cost": {"per_call": 0}}],
              "budgets": {"standin": {"unit": "credits", "period": "day", "amount": 1}},
              "acts_switch": "on", "outward_switch": "off", "time_zone": ZONE}

    @classmethod
    def setUpClass(cls):
        import importlib.util
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        spec = importlib.util.spec_from_file_location("store_for_broker_tests", os.path.join(root, "sessions", "sessions.py"))
        cls.session_store = importlib.util.module_from_spec(spec)
        sys.modules.setdefault("store_for_broker_tests", cls.session_store)
        spec.loader.exec_module(cls.session_store)

    def setUp(self):
        super().setUp()
        import time as clock
        from datetime import datetime
        from zoneinfo import ZoneInfo

        import acts
        import admin
        self.broker.book = credentials.CredentialBook(lambda: self.now)
        # 7:30 PM in Los Angeles: the day's budget ends at local midnight, 08:00 UTC.
        moment = datetime(2026, 11, 30, 19, 30, tzinfo=ZoneInfo(self.ZONE)).timestamp()
        sites = admin.parse_admin_config(json.dumps({"businesses": {"example": self.CONFIG}}), {"example"})
        ledger = acts.SpendLedger(os.path.join(self.dir.name, "spend"), clock=lambda: moment, log=lambda **f: None)
        self.assertTrue(ledger.open())
        self.addCleanup(ledger.close)
        self.broker.acts = acts.ActDesk(admin.AdminDesk(sites, self.dir.name, monotonic=clock.monotonic), ledger, self.dir.name, clock=lambda: moment)

    def test_a_budget_that_ends_at_local_midnight_is_taken_by_the_store(self):
        (total,) = self.broker.acts.totals("example")
        self.assertEqual(total["period_end"], "2026-12-01T00:00:00-08:00", "the desk keeps local time: the case the store refused")
        event = connections.Reporter(self.broker).event("example")
        (budget,) = [e["budget"] for e in event["payload"]["entries"] if e["id"] == "budget.standin"]
        self.assertEqual(budget["period_end"], "2026-12-01T08:00:00Z")
        config = self.session_store.parse_config(json.dumps({"tenants": {"example": {}},
                                                     "writers": {"broker": {"profile": "relay", "token_file": "/x", "tenants": ["example"]}}}))
        self.session_store.check_event(event, config.tenants["example"], config.writers[0])   # raises the store's Invalid on any field it refuses
        self.assertEqual(self.session_store.connection_feed.check_payload(event["type"], event["payload"], event["session"]["anchor"],
                                                                  event["source"]["key"]), "")

    def test_the_fullest_report_is_taken_on_the_stores_own_append_route(self):
        """Every optional part at once, each full, as the bytes the reporter sends, through the store's real POST /v1/append: its
        depth check, its event check and the catalogue's own. Live on 2026-12-23 one waiting review nested the report deeper
        than the store took, and the whole list was refused as `not_json`."""
        store, wait = self.session_store, {"repo": "app", "issue": 7, "until": "2026-12-11T00:13:00Z"}
        feed = {"schema": 1, "enabled": True, "driver": "heartbeat", "engine": {"commit": "e" * 40},
                "review_waits": [dict(wait, issue=n) for n in range(1, connections.MAX_REVIEW_WAITS + 1)]}
        self.assertIsNone(self.broker.feeds.store("example", json.dumps(feed), self.now))
        token_file = os.path.join(self.dir.name, "writer")
        with open(token_file, "w", encoding="ascii") as handle:
            handle.write("w" * 40)
        config = store.parse_config(json.dumps({"tenants": {"example": {}, "empty": {}},
                                                "writers": {"broker": {"profile": "relay", "token_file": token_file, "tenants": ["example", "empty"]}}}))
        taken, logs = {}, []

        class Checks:
            """The store without its database: each event through the checks `Store.append` begins with."""
            def append(self, tenant, writer, events, anchor=None):
                for raw in events:
                    event = store.check_event(raw, tenant, writer)     # raises the store's Invalid on any field it refuses
                    reason = store.connection_feed.check_payload(event.type, event.payload, event.anchor, event.key)
                    if reason:
                        raise AssertionError(reason)
                    taken[tenant.slug] = raw["payload"]["entries"]
                return [{"status": "appended"} for _ in events]

        port = store.WriterPort(Checks(), config, log=lambda **fields: logs.append(fields))

        def send(url, headers, body, timeout):
            answer = port.handle("POST", "/v1/append", {name.lower(): value for name, value in headers.items()}, body=body)
            return answer[0], json.dumps(answer[1]).encode()

        self.broker.sessions = broker.SessionsRelay("http://store:8091/v1/append", token_file, send)
        facts = {"example": {"accounts_from": None, "egress": "enforce", "timer": True}}
        self.assertEqual(connections.Reporter(self.broker, facts).send_once(), {"empty": "appended", "example": "appended"}, logs)
        rows = taken["example"]
        self.assertEqual(len(next(r for r in rows if r["id"] == "fleet")["fleet"]["review_waits"]), connections.MAX_REVIEW_WAITS)
        # A part added to the store's list of what a row may hold has to be in the report above, or this says so.
        for part, spec in store.connection_feed.ENTRY.items():
            if spec[0] == "object":
                sent = {key for row in rows if row.get(part) for key in row[part]}
                self.assertEqual(sent, set(spec[1]), f"the report above fills every key of `{part}`")
            elif spec[0] == "list":
                self.assertTrue(any(row.get(part) for row in rows), f"the report above has a `{part}`")

    def test_every_time_in_a_row_is_utc_or_left_out(self):
        row = connections._times_in_utc({"since": "2026-11-30T10:00:00+01:00", "last_ok": "2026-11-30T09:00:00Z", "last_refused": "yesterday",
                                         "expires_at": "2026-12-01T00:00:00", "budget": {"period_end": "2026-12-01T00:00:00-08:00"},
                                         "fleet": {"heard_at": "2026-11-30T19:30:00.123456-08:00"}})
        self.assertEqual(row, {"since": "2026-11-30T09:00:00Z", "last_ok": "2026-11-30T09:00:00Z", "last_refused": None, "expires_at": None,
                               "budget": {"period_end": "2026-12-01T08:00:00Z"}, "fleet": {"heard_at": "2026-12-01T03:30:00Z"}})

