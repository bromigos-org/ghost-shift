"""The founders' notices out to Slack or Discord (sessions/outbound.py;
docs/sessions.md, "Tags" and "Out to Slack or Discord"), against a real
Postgres: a tag becomes a card for the person it names and, for a founder
who turned it on, a message in the outbox; a burst is one message; quiet
hours hold it; hourly waits for the hour; the morning and evening digests;
the broker takes and answers on the writers' port, with retries; and the
payload rule: titles, owners, states and links only, never a call's words,
a customer's personal data or a secret."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import sessions as S  # noqa: E402
import outbound  # noqa: E402
import test_sessions as T  # noqa: E402
from test_requests import ANSWER, ask, pass_on  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER, DatabaseCase  # noqa: E402

_BASE_CONFIG = T.config
SECRET = "sk-ant-api03-" + "Q" * 40
CUSTOMER = "jane.doe@customer-example.com"
WORDS = "on the call Jane said the launch slips to March"


def out_config(token_dir: str) -> S.Config:
    """The tests' configuration, with a link base for messages and a
    tracker name for the owner (a tag may name a person by it)."""
    captured = {}
    original = S.parse_config
    try:
        S.parse_config = lambda text: captured.setdefault("data", json.loads(text))
        _BASE_CONFIG(token_dir)
    finally:
        S.parse_config = original
    cfg = captured["data"]
    cfg["notify"] = {"link_base": "https://board.example.org"}
    cfg["tenants"]["bromigos"]["name"] = "Bromigos"
    for member in cfg["tenants"]["bromigos"]["members"]:
        if member["sub"] == OWNER:
            member["tracker_names"] = ["Nick"]
    return S.parse_config(json.dumps(cfg))


def tag(key, anchor, whom, on=None, why="Needs your eyes before it ships", run="555.1"):
    return {"type": "tag.made", "session": {"anchor": anchor, "kind": "fleet_task"}, "occurred_at": S.iso(datetime.now(timezone.utc).replace(microsecond=0)),
            "actor": {"kind": "ghost", "id": "fandroid"}, "source": {"adapter": "ghost", "key": f"run/{run}/{key}"}, "class": "work",
            "payload": {"whom": whom, "on": on or {"kind": "ticket", "ref": "app#7", "title": f"Fix the parser for {CUSTOMER}"}, "why": why}}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class OutboundTest(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = out_config
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.tenant = cls.config.tenants["bromigos"]

    def ghost_post(self, events, anchor):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": anchor}
        status, answer, *_ = self.writer.handle("POST", "/v1/append", headers, "192.0.2.3", json.dumps({"schema": 1, "events": events}).encode())
        self.assertEqual(status, 200, answer)
        return answer["receipts"]

    def set_outbound(self, sub, value, quiet=None):
        body = {"tenants": {"bromigos": {"outbound": value, **({"quiet": quiet} if quiet else {})}}}
        answer = self.reader.handle("PUT", "/v1/me/notify", {"authorization": f"Bearer {KEYS.token(sub=sub, scp=ANSWER)}"}, "192.0.2.2", json.dumps(body).encode())
        self.assertEqual(answer[0], 200, answer)
        return answer[1]

    def maker(self, at=None):
        when = at or datetime.now(timezone.utc) - timedelta(minutes=2)
        maker = S.NoticeMaker(self.config, self.pool, log=lambda **f: None, clock=lambda: when)
        maker.process(self.tenant)
        maker.outbox(self.tenant)
        return maker

    def take(self, writer="writer_broker"):
        headers = {"authorization": f"Bearer {self.tokens[writer]}", "session-tenant": "bromigos"}
        return self.writer.handle("GET", "/v1/notify/out", headers, "192.0.2.1")

    def result(self, out_id, body, writer="writer_broker"):
        headers = {"authorization": f"Bearer {self.tokens[writer]}", "session-tenant": "bromigos"}
        return self.writer.handle("POST", f"/v1/notify/out/{out_id}/result", headers, "192.0.2.1", json.dumps(body).encode())

    def drain(self):
        """Every message due now, answered sent."""
        status, page = self.take()[:2]
        for m in page["messages"]:
            self.result(m["out_id"], {"state": "sent"})
        return page["messages"]

    def setUp(self):
        self.maker()          # the cursor starts here
        self.drain()

    def test_a_tag_is_a_card_for_the_person_and_a_message_for_a_founder_who_asked(self):
        self.set_outbound(OWNER, None)
        anchor = "github:42#9101"
        self.ghost_post([tag("t1", anchor, {"kind": "person", "id": "nick"})], anchor)
        self.maker()
        notices = self.get("/v1/me/notices?after=0", token=KEYS.token(sub=OWNER))[1]["notices"]
        mine = [n for n in notices if n["priority"] == "tag" and "app#7" in n["because"]]
        self.assertEqual(mine[-1]["because"], "FANDROID tagged you on a ticket: app#7")
        self.assertEqual(self.drain(), [], "outbound off: nothing leaves")
        # A member who is not named hears nothing; a viewer never does.
        for sub in (MEMBER, VIEWER):
            self.assertFalse([n for n in self.get("/v1/me/notices?after=0", token=KEYS.token(sub=sub))[1]["notices"] if n["priority"] == "tag"], sub)
        # On, at once: a burst of two tags within the fold is one message.
        self.set_outbound(OWNER, {"what": ["tags", "reserved"], "cadence": "now"})
        self.ghost_post([tag("t2", anchor, {"kind": "person", "id": OWNER}), tag("t3", anchor, {"kind": "owners", "id": ""}, on={"kind": "page", "ref": "pg-12"})],
                        anchor)
        self.maker()
        (message,) = [m for m in self.drain() if m["sub"] == OWNER]
        self.assertEqual(message["kind"], "now")
        self.assertEqual([i["line"] for i in message["message"]["items"]], ["FANDROID tagged you on a ticket: app#7", "FANDROID tagged you on a page: pg-12"])
        self.assertTrue(all(i["link"].startswith("https://board.example.org/c/bromigos/s/ses_") for i in message["message"]["items"]))
        self.assertEqual(message["message"]["title"], "Bromigos needs you")

    def test_the_payload_rule(self):
        """Titles, owners, states and links only: a tag's own words, the
        thing's title (here with a customer's address), a request's detail
        and a call's words, and a secret never reach a message."""
        self.set_outbound(OWNER, {"what": list(outbound.KINDS), "cadence": "now"})
        anchor = "github:42#9102"
        self.ghost_post([tag("p1", anchor, {"kind": "person", "id": OWNER}, why=f"{WORDS}; key {SECRET}",
                             on={"kind": "call", "ref": "meeting/2026-12-01/L0042", "title": f"Call with {CUSTOMER}", "url": "https://example.org/x"})], anchor)
        self.ghost_post([ask(key="p2", anchor=anchor, category="money", detail=f"{WORDS}. Card {SECRET}. Reach {CUSTOMER}.",
                             options=[{"id": "owner", "label": f"I'll pay {CUSTOMER}", "effect": "the owner pays", "kind": "owner_does_it"},
                                      {"id": "skip", "label": "Skip it", "effect": "no licence", "kind": "decline"}],
                             cost={"amount_minor": 2400, "currency": "USD"})], anchor)
        self.maker()
        messages = [m for m in self.drain() if m["sub"] == OWNER]
        text = json.dumps(messages)
        for never in (SECRET, CUSTOMER, WORDS, "launch slips", "Needs your eyes", "Fix the parser", "I'll pay"):
            self.assertNotIn(never, text, never)
        kinds = [i["kind"] for m in messages for i in m["message"]["items"]]
        self.assertIn("tags", kinds)
        self.assertIn("reserved", kinds)
        reserved = next(i for m in messages for i in m["message"]["items"] if i["kind"] == "reserved")
        self.assertRegex(reserved["line"], r"^Q-[0-9]+ needs you: money, \$24\.00 · expires ")
        self.assertEqual(reserved["steps"], list(outbound.STEPS["reserved"]))

    def test_quiet_hours_and_hourly(self):
        now = datetime.now(timezone.utc)
        quiet = {"from": (now - timedelta(hours=1)).strftime("%H:%M"), "to": (now + timedelta(hours=2)).strftime("%H:%M"), "tz": "UTC"}
        self.set_outbound(OWNER, {"what": ["tags"], "cadence": "now"}, quiet=quiet)
        anchor = "github:42#9103"
        self.ghost_post([tag("q1", anchor, {"kind": "person", "id": OWNER})], anchor)
        self.maker(at=now)
        self.assertEqual([m for m in self.drain() if m["sub"] == OWNER], [], "held in quiet hours")
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            self.assertEqual(conn.execute("SELECT count(*) FROM notify_out WHERE tenant_id = %s AND sub = %s AND state = 'queued'",
                                          (self.tenant.id, OWNER)).fetchone()[0], 0, "nothing queued while it is held")
        # The quiet hours end: the clock releases it, and it goes once, as one item.
        later = now + timedelta(hours=2, minutes=1)
        S.Clock(self.store, self.connect, log=lambda **f: None, clock=lambda: later).tick()
        self.maker(at=later)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            rows = conn.execute("SELECT items FROM notify_out WHERE tenant_id = %s AND sub = %s AND state = 'queued'", (self.tenant.id, OWNER)).fetchall()
            conn.execute("UPDATE notify_out SET state = 'sent' WHERE tenant_id = %s AND sub = %s AND state = 'queued'", (self.tenant.id, OWNER))
        self.assertEqual([len(r[0]) for r in rows], [1], "released once: one message with the one tag, never twice")
        self.set_outbound(OWNER, {"what": ["tags"], "cadence": "hourly"})
        self.ghost_post([tag("h1", anchor, {"kind": "person", "id": OWNER})], anchor)
        self.maker(at=now)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            due = conn.execute("SELECT due_at, kind FROM notify_out WHERE tenant_id = %s AND sub = %s AND state = 'queued' ORDER BY out_id DESC LIMIT 1",
                               (self.tenant.id, OWNER)).fetchone()
            conn.execute("UPDATE notify_out SET state = 'sent' WHERE tenant_id = %s AND sub = %s AND state = 'queued'", (self.tenant.id, OWNER))
        self.assertEqual((due[0], due[1]), ((now + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0), "hourly"))

    def test_the_digests_and_the_lead_decision(self):
        self.set_outbound(OWNER, {"what": ["digest", "lead_decided"], "cadence": "digest"}, quiet={"from": "23:00", "to": "06:00", "tz": "UTC"})
        anchor = "github:42#9104"
        receipt = self.ghost_post([ask(key="d1", anchor=anchor)], anchor)[0]
        pass_on(self, receipt)
        maker = self.maker()
        self.assertEqual([m for m in self.drain() if m["sub"] == OWNER], [], "digest only: nothing at once")
        # The lead answers it: a card for each owner, with the way to undo it.
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            maker._lead_decided(conn, self.tenant, 1, receipt["session_id"], {"request_id": receipt["request_id"], "via": "lead"})
        lines = [n["because"] for n in self.get("/v1/me/notices?after=0", token=KEYS.token(sub=OWNER))[1]["notices"] if n["priority"] == "lead_decided"]
        self.assertTrue(lines[-1].startswith("The lead answered Q-") and lines[-1].endswith("for you; you can undo it from its card"), lines)
        # The evening digest: 18:05 UTC, the founder's zone; what waits on them, once.
        evening = datetime.now(timezone.utc).replace(hour=18, minute=5, second=0, microsecond=0)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("UPDATE notify_out_cursor SET last_digest_at = %s WHERE tenant_id = %s", (evening - timedelta(minutes=10), self.tenant.id))
        digest = S.NoticeMaker(self.config, self.pool, log=lambda **f: None, clock=lambda: evening)
        self.assertEqual(digest.digests(self.tenant), 1)
        self.assertEqual(digest.digests(self.tenant), 0, "once a slot")
        if evening > datetime.now(timezone.utc):
            with self.pool.connection() as conn, conn.transaction():
                S.as_tenant(conn, self.tenant.id)
                conn.execute("UPDATE notify_out SET due_at = now() - interval '1 minute' WHERE tenant_id = %s AND kind = 'digest'", (self.tenant.id,))
        (message,) = [m for m in self.drain() if m["sub"] == OWNER and m["kind"] == "digest"]
        self.assertEqual(message["message"]["title"], "Bromigos: what waits on you")
        self.assertTrue(any(i["kind"] == "lead_decided" for i in message["message"]["items"]))
        self.assertTrue(any(i["line"].startswith("Q-") for i in message["message"]["items"]))

    def test_the_broker_takes_and_answers_with_retries(self):
        self.set_outbound(OWNER, {"what": ["tags"], "cadence": "now"})
        anchor = "github:42#9105"
        self.ghost_post([tag("r1", anchor, {"kind": "person", "id": OWNER})], anchor)
        self.maker()
        status, page = self.take()[:2]
        (message,) = [m for m in page["messages"] if m["sub"] == OWNER]
        self.assertEqual(self.take()[1]["messages"], [], "taken: not offered twice")
        status, said = self.result(message["out_id"], {"state": "failed", "error": "http_500:slack"})[:2]
        self.assertEqual((status, said["state"]), (200, "queued"))
        self.assertIn("retry_at", said)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("UPDATE notify_out SET due_at = now() - interval '1 minute', attempts = %s WHERE tenant_id = %s AND out_id = %s",
                         (len(outbound.BACKOFF_MINUTES), self.tenant.id, message["out_id"]))
        (again,) = [m for m in self.take()[1]["messages"] if m["out_id"] == message["out_id"]]
        self.assertEqual(self.result(again["out_id"], {"state": "failed", "error": "http_500:slack"})[1]["state"], "failed", "then failed for good")
        self.assertEqual(self.result(again["out_id"], {"state": "sent"})[1]["status"], "kept")
        # The founder's card says so, without a banner, and that word is never itself sent out.
        cards = [n for n in self.store.notices([self.tenant], {OWNER}, 0, limit=1000)["notices"] if n.get("outside")]
        self.assertEqual([(n["action"], n["deliver"], n["outside"]["state"], n["outside"]["on"]) for n in cards[-2:]],
                         [("update", "card", "retrying", ["Slack"]), ("update", "card", "not_delivered", ["Slack"])])
        self.assertRegex(cards[-2]["outside"]["line"], r"^The notice to Slack was not delivered; it is tried again at \d\d:\d\d \S+\.$")
        self.assertEqual(cards[-1]["outside"]["line"], "The notice to Slack was not delivered; it is not tried again.")
        self.maker()
        self.assertEqual([m for m in self.take()[1]["messages"] if m["sub"] == OWNER], [], "the card's word is not a message")
        # Only the broker's relay token, for its own company; a bad answer is refused.
        self.assertEqual(self.take(writer="writer_broker_ghosts")[0], 403)
        self.assertEqual(self.take(writer="writer_lead_bromigos")[0], 403)
        self.assertEqual(self.result(message["out_id"], {"state": "maybe"})[0], 400)
        self.assertEqual(self.result(99999999, {"state": "sent"})[0], 404)

    def test_a_card_says_it_got_there_after_all(self):
        self.set_outbound(OWNER, {"what": ["tags"], "cadence": "now"})
        anchor = "github:42#9107"
        self.ghost_post([tag("after1", anchor, {"kind": "person", "id": OWNER})], anchor)
        self.maker()
        (message,) = [m for m in self.take()[1]["messages"] if m["sub"] == OWNER]
        self.result(message["out_id"], {"state": "failed", "error": "http_500:discord:slack"})
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("UPDATE notify_out SET due_at = now() - interval '1 minute' WHERE tenant_id = %s AND out_id = %s", (self.tenant.id, message["out_id"]))
        (again,) = [m for m in self.take()[1]["messages"] if m["out_id"] == message["out_id"]]
        self.assertEqual(self.result(again["out_id"], {"state": "sent"})[1]["state"], "sent")
        cards = [n["outside"] for n in self.store.notices([self.tenant], {OWNER}, 0, limit=1000)["notices"] if n.get("outside")][-2:]
        self.assertEqual([(c["state"], c["on"]) for c in cards], [("retrying", ["Discord", "Slack"]), ("delivered", ["Discord", "Slack"])])
        self.assertEqual(cards[-1]["line"], "The notice to Discord and Slack was delivered after all.")
        self.assertEqual((S.outside_on("no_channel"), S.outside_words([])), ([], "Slack or Discord"))

    def test_the_store_keeps_each_channels_health_and_a_retry_says_what_is_true_now(self):
        self.set_outbound(OWNER, {"what": ["tags"], "cadence": "now"})
        anchor = "github:42#9108"
        self.ghost_post([tag("health1", anchor, {"kind": "person", "id": OWNER})], anchor)
        self.maker()
        status, page = self.take()[:2]
        (message,) = [m for m in page["messages"] if m["sub"] == OWNER]
        self.assertIsInstance(page["channels"], dict)
        failing = {"notify_slack": {"ok": False, "why": "http_500"}, "notify_discord": {"ok": True}}
        self.assertEqual(self.result(message["out_id"], {"state": "sent", "channels": failing})[0], 200)
        kept = self.take()[1]["channels"]
        self.assertEqual((kept["notify_slack"]["failures"], kept["notify_slack"]["why"], kept["notify_discord"]["failures"]), (1, "http_500", 0))
        self.assertIsNotNone(kept["notify_discord"]["last_ok"])
        # A second answer for the same message is kept, never counted twice.
        self.assertEqual(self.result(message["out_id"], {"state": "sent", "channels": failing})[1]["status"], "kept")
        self.assertEqual(self.take()[1]["channels"]["notify_slack"]["failures"], 1)
        for bad in ({"notify-slack": {"ok": True}}, {"notify_slack": {"ok": "yes"}}, {"notify_slack": {"ok": False, "why": "Has Space"}}, ["notify_slack"]):
            self.assertEqual(self.result(message["out_id"], {"state": "sent", "channels": bad})[0], 400, bad)
        # A retried line says what its card says now, or drops an expiry that has passed.
        self.assertEqual(outbound.refresh({"open": "/a", "line": "Q-1 needs you: a secret · expires 09:24 GMT"}, {})["line"], "Q-1 needs you: a secret")
        self.assertEqual(outbound.refresh({"open": "/a", "line": "Q-1 needs you: a secret · expires 09:24 GMT"},
                                          {"/a": "Q-1 needs you: a secret · expires 11:00 GMT"})["line"], "Q-1 needs you: a secret · expires 11:00 GMT")
        tag_item = {"open": "/a", "line": "FANDROID tagged you on a ticket: app#7"}
        self.assertIs(outbound.refresh(tag_item, {"/a": "something else"}), tag_item, "a line with no expiry goes as it was made")
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("INSERT INTO notify_out (tenant_id, sub, kind, due_at, items) VALUES (%s, %s, 'now', now() - interval '1 minute', %s)",
                         (self.tenant.id, OWNER, S._jsonb([{"kind": "reserved", "line": "Q-9 needs you: money · expires 01:00 UTC", "open": "/c/gone"}])))
        (stale,) = [m for m in self.take()[1]["messages"] if m["sub"] == OWNER]
        self.assertEqual(stale["message"]["items"][0]["line"], "Q-9 needs you: money", "its card is gone: no expiry that has passed")
        self.result(stale["out_id"], {"state": "sent"})

    def test_settings_are_checked(self):
        for bad in ({"what": ["everything"]}, {"cadence": "weekly"}, {"what": "tags"}, {"what": ["tags", "tags"]}, {"other": 1}, "on"):
            answer = self.reader.handle("PUT", "/v1/me/notify", {"authorization": f"Bearer {KEYS.token(sub=OWNER, scp=ANSWER)}"}, "192.0.2.2",
                                        json.dumps({"tenants": {"bromigos": {"outbound": bad}}}).encode())
            self.assertEqual(answer[0], 400, bad)
        prefs = self.set_outbound(OWNER, {"cadence": "hourly"})
        self.assertEqual(prefs["tenants"]["bromigos"]["outbound"], {"what": list(outbound.KINDS), "cadence": "hourly"})
        # The writers may send a tag only in the shape the store keeps.
        anchor = "github:42#9106"
        bad = tag("b1", anchor, {"kind": "everyone", "id": ""})
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": anchor}
        status, answer, *_ = self.writer.handle("POST", "/v1/append", headers, "192.0.2.3", json.dumps({"schema": 1, "events": [bad]}).encode())
        self.assertEqual(answer["receipts"][0]["status"], "refused")


class LinkBase(unittest.TestCase):
    def test_the_link_base_is_an_https_address_or_a_hash_routed_page(self):
        with tempfile.TemporaryDirectory() as tokens:
            self.assertEqual(out_config(tokens).notify_link_base, "https://board.example.org")
            captured = {}
            original = S.parse_config
            try:
                S.parse_config = lambda text: captured.setdefault("data", json.loads(text))
                _BASE_CONFIG(tokens)
            finally:
                S.parse_config = original
            for base, ok in (("https://board.example.org/#", True), ("https://board.example.org/", False), ("http://board.example.org", False),
                             ("https://board.example.org/#c/x", False)):
                data = dict(captured["data"], notify={"link_base": base})
                if ok:
                    self.assertEqual(S.parse_config(json.dumps(data)).notify_link_base, base)
                else:
                    with self.assertRaises(S.ConfigError, msg=base):
                        S.parse_config(json.dumps(data))


class MessageShape(unittest.TestCase):
    def test_a_message_is_lines_steps_and_links(self):
        items = [outbound.item("tags", "FANDROID tagged you on a ticket: app#7", "/c/b/s/ses_x")] * 25
        message = outbound.message("Bromigos", "now", items, "https://board.example.org")
        self.assertEqual((len(message["items"]), message["more"]), (outbound.MAX_ITEMS, 5))
        self.assertEqual(set(message["items"][0]), {"kind", "line", "link", "steps"})
        self.assertEqual(message["items"][0]["link"], "https://board.example.org/c/b/s/ses_x")
        self.assertEqual(message["note"], outbound.PRIVATE_NOTE)
        # The Lab board routes by its hash: a base ending /# opens the card there.
        board = outbound.message("Bromigos", "now", [outbound.item("needs_you", "Q-3 needs you", "/c/b/s/ses_x/request/req_y")], "https://board.example.org/#")
        self.assertEqual(board["items"][0]["link"], "https://board.example.org/#c/b/s/ses_x/request/req_y")
        self.assertNotIn("note", outbound.message("Bromigos", "now", items, ""), "no link base: no note")
        self.assertEqual(outbound.due("hourly", datetime(2026, 12, 1, 3, 40, tzinfo=timezone.utc)), datetime(2026, 12, 1, 4, 0, tzinfo=timezone.utc))


if __name__ == "__main__":
    unittest.main()
