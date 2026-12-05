"""The company's must-see notices to its Slack or Discord (docs/sessions.md,
"Out to Slack or Discord"; sessions/outbound.py MUST_SEE), against a real
Postgres:

* money, stuck and alert each fire from their real trigger: an account
  resting and every account out (`account.usage`), a budget spent and a
  connection its service refused (the broker's `connections.synced`), work
  that stopped for a person (`state.changed`), and stuck only once nothing,
  the lead included, moved it in the grace;
* one message to the company's channel (no founder), on by default once the
  broker holds one of the company's channels, and nothing without one;
* an owner turns a kind off and back on, on the record; a member cannot;
* no free text: customer data, a call's words and a secret seeded in every
  field the triggers carry, and none in a message;
* bursts fold; a failed message is offered again with backoff, with no card;
* a founder's test message, through the outbox and the broker, and every
  reason it may not get there;
* the "what will and will not be sent" read."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
import sessions as S  # noqa: E402
import outbound  # noqa: E402
import test_sessions as T  # noqa: E402
from test_attention import Day  # noqa: E402
from test_connections import entry, synced, usage  # noqa: E402
from test_outbound import CUSTOMER, SECRET, WORDS, out_config  # noqa: E402
from test_requests import ANSWER  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER, DatabaseCase  # noqa: E402

UTC = timezone.utc


def codex(account, state, used) -> dict:
    """A Codex account's reading: its own standing session, apart from the Claude accounts the other tests rest."""
    event = usage(account=account, state=state, used=used)
    event["session"]["anchor"] = "accounts:codex"
    event["payload"]["engine"] = "codex"
    event["source"]["key"] = event["source"]["key"].replace("accounts/claude/", "accounts/codex/")
    return event


def budget(left="0", spent="50", total="50", unit="USD", detail=None, name="replicate") -> dict:
    return entry(f"budget.{name}", "budgets", "on", connect="settings", provider="lab", detail=detail,
                 budget={"unit": unit, "period": "month", "period_end": None, "budget": total, "spent": spent, "reserved": "0", "left": left,
                         "per_act": None, "per_run": None, "acts": 3, "unknown": 0, "refused_24h": 0, "held": 0})


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class MustSeeTest(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = out_config
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.tenant = cls.config.tenants["bromigos"]

    # -- helpers ---------------------------------------------------------------------

    def maker(self, at=None):
        maker = S.NoticeMaker(self.config, self.pool, log=lambda **f: None, clock=lambda: at or datetime.now(UTC) - timedelta(minutes=2))
        maker.process(self.tenant)
        maker.outbox(self.tenant)
        return maker

    def take(self, company="notify_slack", held="notify_slack", writer="writer_broker"):
        query = "" if company is None else f"&company={company}&held={held}"
        headers = {"authorization": f"Bearer {self.tokens[writer]}", "session-tenant": "bromigos"}
        return self.writer.handle("GET", f"/v1/notify/out?wait=0{query}", headers, "192.0.2.1")

    def result(self, out_id, body):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}
        return self.writer.handle("POST", f"/v1/notify/out/{out_id}/result", headers, "192.0.2.1", json.dumps(body).encode())

    def company(self, **take):
        """The company-level messages due now, answered sent."""
        status, page = self.take(**take)[:2]
        self.assertEqual(status, 200, page)
        out = [m for m in page["messages"] if m["sub"] is None]
        for m in page["messages"]:
            self.result(m["out_id"], {"state": "sent"})
        return out

    def queued(self):
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            return conn.execute("SELECT out_id, items, due_at, state FROM notify_out WHERE tenant_id = %s AND sub IS NULL AND kind = 'must_see' "
                                "AND state = 'queued' ORDER BY out_id", (self.tenant.id,)).fetchall()

    def due_now(self):
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("UPDATE notify_out SET due_at = now() - interval '1 second' WHERE tenant_id = %s AND state = 'queued'", (self.tenant.id,))

    def relay(self, events):
        status, answer = self.post(events)
        self.assertEqual(status, 200, answer)
        return answer["receipts"]

    def switch(self, kind, on, sub=OWNER, scp=ANSWER):
        return self.reader.handle("POST", "/v1/t/bromigos/notify/company", {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.2",
                                  json.dumps({"kind": kind, "on": on}).encode())[:2]

    def outside(self, sub=OWNER):
        return self.get("/v1/t/bromigos/notify/outside", token=KEYS.token(sub=sub))

    def ask_test(self, channel="notify_slack", by=OWNER, writer="writer_connect"):
        headers = {"authorization": f"Bearer {self.tokens[writer]}", "session-tenant": "bromigos"}
        return self.writer.handle("POST", "/v1/notify/test", headers, "192.0.2.4", json.dumps({"channel": channel, "by": by}).encode())[:2]

    def read_test(self, test_id, writer="writer_connect"):
        headers = {"authorization": f"Bearer {self.tokens[writer]}", "session-tenant": "bromigos"}
        return self.writer.handle("GET", f"/v1/notify/test/{test_id}", headers, "192.0.2.4")[:2]

    def flip_budget(self):
        """A budget not spent, then spent: one money item."""
        self.relay([synced([budget(left="10", spent="40")])])
        self.relay([synced([budget()])])

    def setUp(self):
        for kind in outbound.MUST_SEE:
            self.switch(kind, True)
        self.maker()
        self.take()          # the broker holds notify_slack, the company's channel
        self.company()

    # -- the tests -------------------------------------------------------------------

    def test_nothing_without_a_channel_then_on_by_default(self):
        self.take(held="")                       # the broker holds no address for it
        self.flip_budget()
        self.maker()
        self.assertEqual(self.queued(), [], "no channel connected: nothing is queued")
        self.take()                              # now it holds it
        self.flip_budget()
        self.maker()
        (message,) = self.company()
        self.assertEqual((message["kind"], message["sub"]), ("must_see", None))
        self.assertNotIn("channel", message, "a must-see goes to every company channel the broker holds")
        self.assertEqual(message["message"]["title"], "Bromigos: for the founders")
        (one,) = message["message"]["items"]
        self.assertEqual(one["kind"], "money")
        self.assertEqual(one["line"], "The replicate budget is spent: 50 of 50 USD this month. Its acts are refused until more is added.")
        self.assertEqual(one["steps"], list(outbound.MUST_SEE_STEPS["money"]))
        self.assertTrue(one["link"].startswith("https://board.example.org/c/bromigos/s/ses_"), one)
        self.assertNotIn("key", one, "the store's handle is never sent")
        # A broker from before it says nothing: what it said last holds.
        self.flip_budget()
        self.maker()
        self.assertEqual(len(self.company(company=None)), 1)
        # The channel is no longer the company's: nothing.
        self.take(company="notify_discord", held="notify_discord")
        self.take(company="notify_slack", held="")
        self.flip_budget()
        self.maker()
        self.assertEqual(self.queued(), [])

    def test_who_changed_a_kind_is_their_handle_and_display_name(self):
        """docs/sessions.md: `changed_by` is `{kind: "person", person_id, name}`,
        the name from the store's own people records, read when answering;
        never an account id, never an email (the bromigOS CLI shows it as it
        is, and says "an owner" until a name arrives)."""
        handle = S.person_ref(self.tenant.id, OWNER)
        status, said = self.switch("stuck", False)
        self.assertEqual(status, 200, said)
        self.assertEqual(said["changed_by"], {"kind": "person", "person_id": handle, "name": "Nick"})
        read = self.outside()[1]
        stuck = next(k for k in read["company_kinds"] if k["kind"] == "stuck")
        self.assertEqual(stuck["changed_by"], {"kind": "person", "person_id": handle, "name": "Nick"})
        self.assertIsNone(next(k for k in read["company_kinds"] if k["kind"] == "alert")["changed_by"], "never changed: nobody")
        # Read when answering: a name the people records no longer hold is not kept anywhere.
        import dataclasses
        renamed = dataclasses.replace(self.tenant, tracker_names=((OWNER, ("Nicholas",)),))
        self.assertEqual(self.store.changed_by(renamed, OWNER)["name"], "Nicholas")
        # A tracker name that is an email, or shaped like an id, is never the name: what they are is.
        for wrong in ("nick@example.org", "Nick <nick@example.org>", OWNER, handle, "2f1c9a7e-8f1e-4c1d-9a3b-0b6f2c1d4e5f", "160544560"):
            named = dataclasses.replace(self.tenant, tracker_names=((OWNER, (wrong,)),))
            self.assertEqual(self.store.changed_by(named, OWNER), {"kind": "person", "person_id": handle, "name": "an owner"}, wrong)
        # A member with no tracker name, and someone no longer in the company: a handle, and what they are.
        former = "github|9" + "1" * 8
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            for kind, who in (("alert", MEMBER), ("money", former)):
                conn.execute("INSERT INTO notify_company_kind (tenant_id, kind, state, by_sub, surface, at) VALUES (%s, %s, 'off', %s, 'cli', now())",
                             (self.tenant.id, kind, who))
        read = self.outside()[1]
        by = {k["kind"]: k["changed_by"] for k in read["company_kinds"]}
        self.assertEqual(by["alert"], {"kind": "person", "person_id": S.person_ref(self.tenant.id, MEMBER), "name": "a member"})
        self.assertEqual(by["money"], {"kind": "person", "person_id": S.person_ref(self.tenant.id, former), "name": "a former member"})
        text = json.dumps(read)
        for account in (OWNER, MEMBER, former):
            self.assertNotIn(account, text, "never an account id")
        self.assertNotIn("@", json.dumps([k["changed_by"] for k in read["company_kinds"]]))
        for kind in ("stuck", "alert", "money"):
            self.switch(kind, True)

    def test_an_owner_turns_a_kind_off_on_the_record(self):
        self.assertEqual(self.switch("money", False, sub=MEMBER)[0], 403, "a member may not")
        self.assertEqual(self.switch("money", False, sub=VIEWER)[0], 403)
        self.assertEqual(self.switch("money", False, scp=("openid", "lab:read"))[0], 403, "a reading sign-in may not")
        self.assertEqual(self.reader.handle("POST", "/v1/t/bromigos/notify/company", {"authorization": f"Bearer {KEYS.token(scp=ANSWER)}"}, "192.0.2.2",
                                            json.dumps({"kind": "everything", "on": False}).encode())[0], 400)
        status, said = self.switch("money", False)
        self.assertEqual((status, said["status"], said["on"]), (200, "switched", False))
        self.assertEqual(said["changed_by"]["kind"], "person")
        self.assertTrue(said["changed_by"]["person_id"].startswith("prs_"), "a handle, never an account id")
        self.assertNotIn(OWNER, json.dumps(said))
        self.assertIsNotNone(said["changed_at"])
        self.assertEqual(self.switch("money", False)[1]["status"], "unchanged")
        self.flip_budget()
        self.maker()
        self.assertEqual(self.queued(), [], "off: nothing")
        read = self.outside()[1]
        money = next(k for k in read["company_kinds"] if k["kind"] == "money")
        self.assertEqual((money["on"], money["will_send"], money["changed_by"]["person_id"]), (False, False, said["changed_by"]["person_id"]))
        self.assertNotIn(OWNER, json.dumps(read))
        # Back on, recorded the same way: both changes are on the record.
        self.assertEqual(self.switch("money", True)[1]["on"], True)
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            rows = conn.execute("SELECT state, by_sub FROM notify_company_kind WHERE tenant_id = %s AND kind = 'money' ORDER BY change_id DESC LIMIT 2",
                                (self.tenant.id,)).fetchall()
        self.assertEqual(rows, [("on", OWNER), ("off", OWNER)])
        self.flip_budget()
        self.maker()
        self.assertEqual(len(self.company()), 1)

    def test_money_from_the_accounts_only_when_every_one_is_out(self):
        self.relay([codex("1", "available", 40), codex("2", "available", 10)])
        self.maker()
        self.company()
        # One account resting while another works is ordinary: the digest's, never the channel's.
        self.relay([codex("1", "resting", 104)])
        self.maker()
        self.assertEqual(self.company(), [], "one account resting is not a must-see")
        self.assertEqual(self.queued(), [])
        # The last working one rests too: every account is out, told once.
        self.relay([codex("2", "resting", 101)])
        self.maker()
        (message,) = self.company()
        self.assertRegex(message["message"]["items"][0]["line"], r"^Every Codex account is resting \(2 of 2\): work waits until ")
        # More readings while all are out, and a third account that comes in resting: not told again.
        self.relay([codex("1", "resting", 105), codex("3", "resting", 100)])
        self.maker()
        self.assertEqual(self.company(), [], "all out already: told once")
        self.relay([codex("1", "available", 1), codex("2", "available", 1), codex("3", "available", 1)])
        self.maker()
        self.assertEqual(self.company(), [], "coming back is not a must-see")
        # A new time all out is told again.
        self.relay([codex("1", "resting", 102), codex("2", "resting", 103), codex("3", "resting", 104)])
        self.maker()
        self.assertEqual(len(self.company()), 1)

    def test_alerts_from_the_connections_list(self):
        self.relay([synced([entry("plane", "tracker", "connected"), entry("notify.notify_slack", "tools", "connected")])])
        self.maker()
        self.company()
        self.relay([synced([entry("plane", "tracker", "needs_signin"), entry("notify.notify_slack", "tools", "refused")])])
        self.maker()
        (message,) = self.company()
        self.assertEqual([(i["kind"], i["line"]) for i in message["message"]["items"]],
                         [("alert", "The plane connection needs signing in again: its service refused it. The lab cannot fix this itself.")],
                         "the notice channel itself is not an alert of its own")
        self.relay([synced([entry("plane", "tracker", "needs_signin", detail="still refused"), entry("notify.notify_slack", "tools", "refused")])])
        self.maker()
        self.assertEqual(self.company(), [], "the same trouble again is not told again")

    def test_stuck_only_after_retries_and_the_lead(self):
        day = Day(self, 7700)
        day.start(1)
        day.verdict(1, "request_changes")
        day.verdict(1, "request_changes")
        day.state(1, "needs_you", kind="stuck", why="the reviewer turned it down 2 times", phrase="Stuck · sent back 2 times", owner_level=True)
        self.maker()
        (row,) = self.queued()
        self.assertGreater(row[2], datetime.now(UTC) + timedelta(minutes=outbound.STUCK_GRACE_MINUTES - 5), "it waits for the grace")
        self.assertEqual(self.company(), [], "not yet: the lead and the card keeper may still move it")
        # The lead (or anything) moves it within the grace: nothing goes out.
        day.state(1, "working", phrase="Writing")
        self.maker()
        self.assertEqual(self.queued(), [], "moved on: the item is taken out")
        # It stops again for the same reason, and nothing moves it.
        day.state(1, "needs_you", kind="stuck", why="the reviewer turned it down 3 times", phrase="Stuck · sent back 3 times", owner_level=True)
        self.maker()
        self.due_now()
        (message,) = self.company()
        (one,) = message["message"]["items"]
        self.assertEqual(one["kind"], "stuck")
        self.assertRegex(one["line"], r"^Fix the parser on empty input stopped and needs the owner: .+\.$", "the ticket by its title, not GS-n")
        self.assertNotRegex(one["line"], r"GS-[0-9]+")
        self.assertRegex(one["link"], r"/c/bromigos/s/ses_[0-9a-z]{26}$", "the number is only in the link")
        self.assertEqual(one["steps"][0], "Tried 1 times; the reviewer sent it back 2 times; its checks failed 0 times.")
        self.assertEqual(one["steps"][1], f"The lead does not answer these cards yet; nothing moved it in {outbound.STUCK_GRACE_MINUTES} minutes.")
        self.assertEqual(one["steps"][2], outbound.STUCK_RULES["owner"])
        # Told once: the same stop again is not told again.
        day.state(1, "working", phrase="Writing")
        day.state(1, "needs_you", kind="stuck", why="the reviewer turned it down 4 times", phrase="Stuck · sent back 4 times", owner_level=True)
        self.maker()
        self.due_now()
        self.assertEqual(self.company(), [])
        # The coordinator's stop reaches the company's channel too, saying whose it is.
        day.start(2)
        day.state(2, "needs_you", kind="stuck", why="checks keep failing", phrase="Stuck · checks failing", owner_level=False)
        self.maker()
        self.due_now()
        (message,) = self.company()
        self.assertIn("needs the coordinator", message["message"]["items"][0]["line"])
        self.assertEqual(message["message"]["items"][0]["steps"][2], outbound.STUCK_RULES["coordinator"])
        # Merged before the grace ran out: nothing.
        day.start(3)
        day.state(3, "needs_you", kind="stuck", why="out of tries", phrase="Stuck · out of tries", owner_level=True)
        self.maker()
        day.pr(3, "merged")
        self.maker()
        self.assertEqual(self.queued(), [])

    def test_no_free_text_in_a_message(self):
        """Customer data, a call's words and a secret, seeded wherever the
        triggers carry words: none reach the company's channel."""
        free = f"{WORDS}; {CUSTOMER}; {SECRET}"
        self.relay([synced([budget(left="5", spent="45"), entry("plane", "tracker", "connected", as_whom=CUSTOMER)])])
        self.maker()
        self.company()
        self.relay([synced([budget(detail=free, unit="USD"), entry("plane", "tracker", "refused", detail=free, needs=free, as_whom=CUSTOMER,
                                                                   refused_reason="invalid_grant", name="Plane for jane")])])
        reading = usage(account="3", state="resting")
        reading["payload"]["label"] = "Claude jane.doe"
        self.relay([reading])
        day = Day(self, 7800)
        day.start(1)
        day.state(1, "needs_you", kind="stuck", why=free[:120], phrase=f"Stuck · {WORDS}", owner_level=True)
        # A title as a ticket's writer may give one: a customer's address and a secret in it.
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("UPDATE work SET title = %s WHERE tenant_id = %s AND id = (SELECT work_id FROM session WHERE tenant_id = work.tenant_id "
                         "AND anchor = %s)",
                         (f"Fix  the parser for {CUSTOMER}\nkey {SECRET}", self.tenant.id, day.anchor(1)))
        self.maker()
        self.due_now()
        messages = self.company()
        text = json.dumps(messages)
        for never in (SECRET, CUSTOMER, WORDS, "launch slips", "jane", "Plane for", "invalid_grant"):
            self.assertNotIn(never, text, never)
        kinds = {i["kind"] for m in messages for i in m["message"]["items"]}
        self.assertEqual(kinds, {"money", "alert", "stuck"})
        stuck = next(i for m in messages for i in m["message"]["items"] if i["kind"] == "stuck")
        self.assertTrue(stuck["line"].startswith("Fix the parser for [an address] key "), stuck["line"])

    def test_bursts_fold_and_a_failure_is_retried_with_no_card(self):
        self.relay([synced([budget(left="5", spent="45"), budget(left="5", spent="45", name="fal")])])
        self.maker()
        self.company()
        self.relay([synced([budget(), budget(name="fal")])])
        self.maker()
        (message,) = self.take()[1]["messages"]
        self.assertEqual(sorted(i["kind"] for i in message["message"]["items"]), ["money", "money"], "one burst, one message")
        before = len(self.store.notices([self.tenant], {OWNER}, 0, limit=100000)["notices"])
        failures = self.take()[1]["channels"].get("notify_slack", {}).get("failures", 0)
        said = self.result(message["out_id"], {"state": "failed", "error": "http_500:slack", "channels": {"notify_slack": {"ok": False, "why": "http_500"}}})[1]
        self.assertEqual(said["state"], "queued")
        self.assertIn("retry_at", said)
        self.assertEqual(len(self.store.notices([self.tenant], {OWNER}, 0, limit=100000)["notices"]), before, "a company message has no card to tell")
        self.assertEqual(self.take()[1]["channels"]["notify_slack"]["failures"], failures + 1)
        self.due_now()
        (again,) = self.take()[1]["messages"]
        self.assertEqual(again["out_id"], message["out_id"])
        self.result(again["out_id"], {"state": "sent", "channels": {"notify_slack": {"ok": True}}})

    def test_ten_tickets_stuck_in_one_pass_are_one_message(self):
        day = Day(self, 7900)
        for n in range(1, 11):
            day.start(n)
            day.state(n, "needs_you", kind="stuck", why="out of tries", phrase="Stuck · out of tries", owner_level=True)
        self.maker()
        self.assertEqual(len(self.queued()), 1, "folded as they were queued")
        self.due_now()
        (message,) = self.company()
        self.assertEqual((len(message["message"]["items"]), message["message"]["more"]), (10, 0))

    def test_a_founders_test_message_and_every_reason(self):
        # Only the receiver, for an owner; a bad channel name is refused.
        self.assertEqual(self.ask_test(writer="writer_broker")[0], 403)
        self.assertEqual(self.ask_test(by=MEMBER)[0], 403)
        self.assertEqual(self.ask_test(channel="slack")[0], 400)
        status, asked = self.ask_test()
        self.assertEqual((status, asked["status"], asked["channel"]), (202, "queued", "notify_slack"))
        self.assertEqual(self.ask_test()[1], dict(asked, status="waiting"), "one at a time per channel")
        self.assertEqual(self.read_test(asked["test_id"])[1]["state"], "queued")
        (message,) = [m for m in self.take()[1]["messages"] if m["kind"] == "test"]
        self.assertEqual((message["sub"], message["channel"], message["message"]["title"]), (None, "notify_slack", "Test from your lab"))
        self.assertEqual([i["line"] for i in message["message"]["items"]], ["Test from your lab: notices for Bromigos reach this channel."])
        self.assertEqual(message["message"]["items"][0]["link"], "")
        self.result(message["out_id"], {"state": "sent", "channels": {"notify_slack": {"ok": True}}})
        got = self.read_test(asked["test_id"])[1]
        self.assertEqual((got["state"], got["took"], got["why"], got["channel_state"]), ("sent", True, None, "delivering"))

        def failed(why):
            test_id = self.ask_test()[1]["test_id"]
            (m,) = [m for m in self.take()[1]["messages"] if m["kind"] == "test"]
            said = self.result(m["out_id"], {"state": "failed", "error": f"{why}:slack", "channels": {"notify_slack": {"ok": False, "why": why}}})[1]
            self.assertEqual(said["state"], "failed", "a test is tried once")
            return self.read_test(test_id)[1]

        self.assertEqual((failed("http_404")["why"], failed("http_404")["took"]), ("http_404", False))
        third = failed("http_404")
        self.assertEqual(third["channel_state"], "not_delivering", "three failures in a row")
        self.assertEqual(failed("no_address")["why"], "no_webhook_stored")
        # Something stored that is not a webhook address: the broker's word, passed on.
        self.assertEqual(failed("not_a_webhook")["why"], "not_a_webhook")
        change = {"type": "connection.changed", "session": {"anchor": "connections:lab", "kind": "connections", "title": "Connections"},
                  "occurred_at": S.iso(datetime.now(UTC).replace(microsecond=0)), "actor": {"kind": "person", "id": OWNER},
                  "source": {"adapter": "connect", "key": f"connect/tool.notify_slack/{os.urandom(16).hex()}"}, "class": "index",
                  "payload": {"connection": "tool.notify_slack", "action": "connected", "as_whom": None, "words": "A founder stored the notify_slack connection",
                              "surface": "cli"}}
        self.assertEqual(self.post([change], writer="writer_connect")[0], 200)
        self.assertEqual(failed("no_address")["why"], "not_yet_in_broker")
        self.assertEqual(failed("not_a_webhook")["why"], "not_yet_in_broker", "a new address stored: the broker may still hold the old value")
        # The broker is not taking: said so after a minute.
        test_id = self.ask_test()[1]["test_id"]
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.tenant.id)
            conn.execute("UPDATE notify_out SET created_at = now() - interval '2 minutes' WHERE tenant_id = %s AND out_id = %s", (self.tenant.id, test_id))
        self.assertEqual(self.read_test(test_id)[1]["why"], "broker_not_taking")
        self.assertEqual(self.read_test(99999999)[0], 404)
        self.company()

    def test_what_will_and_will_not_be_sent(self):
        self.reader.handle("PUT", "/v1/me/notify", {"authorization": f"Bearer {KEYS.token(sub=OWNER, scp=ANSWER)}"}, "192.0.2.2",
                           json.dumps({"tenants": {"bromigos": {"outbound": {"what": ["reserved", "digest"], "cadence": "hourly"}}}}).encode())
        self.take(company="notify_slack,notify_discord", held="notify_slack")
        status, read = self.outside()
        self.assertEqual(status, 200, read)
        self.assertEqual(set(read), {"schema", "company", "channels", "channels_heard", "company_kinds", "mine", "says"})
        slack = next(c for c in read["channels"] if c["connection"] == "notify_slack")
        discord = next(c for c in read["channels"] if c["connection"] == "notify_discord")
        self.assertEqual((slack["company"], slack["connected"], slack["provider"]), (True, True, "slack"))
        self.assertEqual((discord["connected"], discord["delivering"]), (False, False), "named but no address held")
        self.assertEqual([(k["kind"], k["on"], k["will_send"]) for k in read["company_kinds"]], [("money", True, True), ("stuck", True, True),
                                                                                              ("alert", True, True)])
        self.assertEqual(read["mine"]["what"], ["reserved", "digest"])
        self.assertEqual(read["mine"]["cadence"], "hourly")
        self.assertEqual([k["kind"] for k in read["mine"]["kinds"] if k["on"]], ["reserved", "digest"])
        self.assertTrue(any("is connected and delivering" in s for s in read["says"]), read["says"])
        # No channel held: nothing will be sent, and it says so.
        self.take(company="notify_slack", held="")
        read = self.outside()[1]
        self.assertFalse(any(k["will_send"] for k in read["company_kinds"]))
        self.assertIn("No channel of the company's is connected: nothing goes to Slack or Discord.", read["says"])
        # A member reads their own; a viewer may not.
        self.assertEqual(self.outside(sub=MEMBER)[0], 200)
        self.assertEqual(self.outside(sub=VIEWER)[0], 403)
        self.reader.handle("PUT", "/v1/me/notify", {"authorization": f"Bearer {KEYS.token(sub=OWNER, scp=ANSWER)}"}, "192.0.2.2",
                           json.dumps({"tenants": {"bromigos": {"outbound": None}}}).encode())


class Words(unittest.TestCase):
    def test_the_lead_words_and_the_lines_are_fixed(self):
        facts = {"attempts": 2, "sent_back": 1, "checks_failed": 0}
        _line, steps = outbound.stuck("GS-4", "owner", "a ticket out of tries", facts, {"choices": 1}, outbound.STUCK_RULES["owner"])
        self.assertEqual(steps[1], "The lead tried it again 1 times by itself; it stopped again.")
        self.assertEqual(outbound.stuck("GS-4", "owner", "x", facts, {"never": True}, "")[1][1], "The lead may not decide it: it is in the owner's own lane.")
        self.assertEqual(outbound.stuck("GS-4", "owner", "x", facts, {"read": True}, "")[1][1],
                         "The lead read its card again and found it truly needs a person.")
        self.assertIsNone(outbound.budget_spent(budget(left="3")))
        self.assertIsNone(outbound.budget_spent(budget(spent="50; DROP", left="0")), "numbers only")
        self.assertIsNone(outbound.credential_alert(entry("fleet", "code", "refused")))
        self.assertEqual(outbound.title_words("Mail  jane.doe@customer-example.com\nabout   it"), "Mail [an address] about it")
        self.assertEqual(len(outbound.title_words("x" * 200)), outbound.TITLE_CHARS)
        self.assertEqual(outbound.provider_alert("openrouter", "balance"), "openrouter says its balance is low: add credit before work stops.")
        self.assertIsNone(outbound.provider_alert("Jane Doe", "balance"))
        message = outbound.message("Bromigos", "test", [outbound.test_item("Bromigos")], "https://board.example.org")
        self.assertNotIn("note", message, "no link, no note about links")


class PlainNames(unittest.TestCase):
    """What a display name may be, without a database."""

    def test_never_an_email_or_an_id(self):
        sub = "github|160544560"
        for good in ("Nick", "Nick Ramos", "Jean-Luc", "O\u2019Brien", "DJ 2Fast", "Agent47"):
            self.assertTrue(S.plain_name(good, sub), good)
        for bad in ("nick@example.org", "a@b", sub, "prs_0123456789abcdefghjkmnpqrs", "2f1c9a7e-8f1e-4c1d-9a3b-0b6f2c1d4e5f", "1234567890",
                    "auth0|abc123def456", "", "   ", "x" * 81, None, 7):
            self.assertFalse(S.plain_name(bad, sub), bad)


if __name__ == "__main__":
    unittest.main()

