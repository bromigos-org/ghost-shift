"""The mailbox in the store (docs/sessions.md, "The mailbox"; mail slice 3):
`mail.triaged`, `mail.acted` and `mail.corrected` from the broker in
`mail:<account>`, owners only; an owner's Undo kept for the broker to run;
the pages' `store.mail` source. The shape checks need no database; the rest
need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import mailstore as M  # noqa: E402
import pages  # noqa: E402
import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER  # noqa: E402

# An hour ago, never a fixed date: the store offers a proposal or an ask for 14 days, so with
# "2026-12-03T04:00:00Z" here these tests failed on every branch from 2026-12-17 04:00 UTC.
AT = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
ANSWER = ("openid", "lab:read", "ghosts:answer")
ACT = "a0123456789abcdef"
THREAD = "18c2f0a1b2c3d4e5"


def event(kind, payload, key, account="vector"):
    return {"type": kind, "session": {"anchor": f"mail:{account}", "kind": "mail", "title": f"Mailbox {account}"},
            "occurred_at": AT, "actor": {"kind": "system", "id": "broker"},
            "source": {"adapter": "mail", "key": key}, "class": "index", "payload": payload}


def acted(act_id=ACT, op="archive", by="keeper", dry_run=False, undoes=None, account="vector"):
    payload = {"account": account, "act_id": act_id, "op": op, "thread": THREAD, "reverse": "unarchive", "why": "a receipt, nothing to answer", "by": by,
               "dry_run": dry_run, **({"undoes": undoes} if undoes else {})}
    return event("mail.acted", payload, f"mail/{account}/acted/{act_id}", account)


def triaged(stamp="20261203T040000Z", account="vector", **counts):
    payload = {"account": account, "pass": stamp, "dry_run": False, "seen": 12, "acted": 3, "would": 0, "needs_you": 2, **counts}
    return event("mail.triaged", payload, f"mail/{account}/triaged/{stamp}", account)


PROPOSAL = "p0123456789abcdef"


def proposed(proposal_id=PROPOSAL, account="vector", **more):
    payload = {"account": account, "proposal_id": proposal_id, "thread": THREAD, "category": "newsletter", "label": "Ghosts/Newsletters",
               "archive": True, "cases": 3, "why": "3 of this sender's mails were newsletters: a filter could keep future ones out of the inbox", **more}
    return event("mail.proposed", payload, f"mail/{account}/proposed/{proposal_id}", account)


ASK = "k0123456789abcdef"
DRAFT = "r-5123456789"


def asked(ask_id=ASK, draft=DRAFT, account="vector", **more):
    payload = {"account": account, "ask_id": ask_id, "draft": draft, "thread": THREAD, "kind": "follow_up", "recipients": 1,
               "why": "the founder asked to be asked", **more}
    return event("mail.asked", payload, f"mail/{account}/asked/{ask_id}", account)


def sent(draft=DRAFT, account="vector", **more):
    payload = {"account": account, "ask_id": ASK, "draft": draft, "thread": THREAD, "kind": "follow_up", "recipients": 1, "by": "founder", **more}
    return event("mail.sent", payload, f"mail/{account}/sent/{draft}", account)


class Shape(unittest.TestCase):
    def check(self, ev):
        return M.check_payload(ev["type"], ev["payload"], ev["session"]["anchor"], ev["source"]["key"])

    def test_good_events(self):
        self.assertIsNone(self.check(acted()))
        self.assertIsNone(self.check(triaged()))
        trashed = acted(op="trash")
        trashed["payload"]["reverse"] = "untrash"
        self.assertIsNone(self.check(trashed), "a trash under the founders' delete switch is undoable and recorded")
        self.assertIsNone(self.check(event("mail.corrected", {"account": "vector", "thread": THREAD, "did": "unarchived"},
                                           f"mail/vector/corrected/123456/{THREAD}")))

    def test_a_proposal(self):
        self.assertIsNone(self.check(proposed()))
        self.assertEqual(self.check(dict(proposed(), source={"adapter": "mail", "key": "mail/vector/proposed/p00000000000000ff"})),
                         "mail_key_names_another_proposal")
        self.assertEqual(self.check(proposed(label="Inbox")), "mail_proposal_not_valid", "only a Ghosts/ label")
        self.assertEqual(self.check(proposed(thread="not an id")), "mail_proposal_not_valid")
        self.assertEqual(self.check(proposed(cases=0)), "mail_counts_not_valid")

    def test_an_ask_and_a_send(self):
        self.assertIsNone(self.check(asked()))
        self.assertIsNone(self.check(sent()))
        self.assertIsNone(self.check(sent(by="auto", rule="follow_ups", ask_id=None)))
        other = asked()
        other["source"]["key"] = "mail/vector/asked/k00000000000000aa"
        self.assertEqual(self.check(other), "mail_key_names_another_ask")
        other = sent()
        other["source"]["key"] = "mail/vector/sent/r-1"
        self.assertEqual(self.check(other), "mail_key_names_another_draft")
        self.assertEqual(self.check(asked(thread="nope")), "mail_send_not_valid")
        self.assertEqual(self.check(asked(recipients=1000)), "mail_counts_not_valid")
        self.assertNotIn("to", M.PAYLOADS["mail.asked"], "never an address")

    def test_the_key_names_the_same_mailbox_act_pass_and_thread(self):
        self.assertEqual(self.check(dict(acted(), session={"anchor": "mail:nick", "kind": "mail"})), "mail_key_names_another_mailbox")
        self.assertEqual(self.check(dict(acted(), source={"adapter": "mail", "key": "mail/vector/acted/a00000000000000ff"})), "mail_key_names_another_act")
        self.assertEqual(self.check(dict(triaged(), source={"adapter": "mail", "key": "mail/vector/triaged/20261203T050000Z"})), "mail_key_names_another_pass")
        bad = triaged()
        bad["payload"]["seen"] = -1
        self.assertEqual(self.check(bad), "mail_counts_not_valid")

    def test_the_relays_alone_and_owners_only_on_pages(self):
        self.assertIn("mail", S.PROFILES["relay"]["adapters"])
        for name, profile in S.PROFILES.items():
            if name != "relay":
                self.assertNotIn("mail.acted", profile.get("types", ()), name)
        self.assertTrue(S.ids.valid_anchor("mail:vector"))
        self.assertEqual(pages.source_audience("store.mail", []), "owners")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Mailbox(T.DatabaseCase):
    def undo(self, act_id, sub=None, scp=ANSWER):
        token = KEYS.token(sub=sub, scp=scp) if sub else KEYS.token(scp=scp)
        return self.reader.handle("POST", "/v1/t/bromigos/mail/undo", {"authorization": f"Bearer {token}"}, "192.0.2.4",
                                  json.dumps({"act_id": act_id}).encode())[:2]

    def broker(self, method, path, body=None):
        return self.writer.handle(method, path, {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}, "192.0.2.1",
                                  json.dumps(body).encode() if body is not None else b"")[:2]

    def test_acts_undo_and_the_page(self):
        status, answer = self.post([triaged(), acted(), acted("a00000000000000aa", op="star", dry_run=True)], tenant="bromigos")
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended"] * 3, answer)
        self.assertEqual(self.undo(ACT, sub=MEMBER)[0], 403, "an owner's mailbox")
        status, asked = self.undo(ACT)
        self.assertEqual((status, asked["status"]), (200, "queued"), asked)
        self.assertTrue(self.undo(ACT)[1]["again"], "the same request again")
        self.assertEqual(self.undo("a00000000000000aa")[0], 409, "a dry run did nothing to undo")
        self.assertEqual(self.undo("a00000000000000bb")[0], 404)
        status, pending = self.broker("GET", "/v1/mail/undo")
        self.assertEqual(status, 200, pending)
        (one,) = pending["undo"]
        self.assertEqual((one["act_id"], one["account"]), (ACT, "vector"))
        status, said = self.broker("POST", f"/v1/mail/undo/{one['undo_id']}/done", {"result": "done", "why": "unarchived"})
        self.assertEqual((status, said["status"]), (200, "done"), said)
        self.assertEqual(self.broker("GET", "/v1/mail/undo")[1]["undo"], [])
        self.post([acted("a00000000000000cc", op="unarchive", by="undo", undoes=ACT)], tenant="bromigos")
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["bromigos"].id)
            view = M.view(conn, self.config.tenants["bromigos"].id)
        self.assertEqual(view["mailboxes"][0]["needs_you"], 2)
        first = next(a for a in view["acts"] if a["act_id"] == ACT)
        self.assertEqual((first["undo"], first["can_undo"]), ("done", False))
        self.assertNotIn("a00000000000000cc", [a["act_id"] for a in view["acts"]], "an undo is shown on the act it undid")
        status, sessions = self.reader.handle("GET", "/v1/t/bromigos/sessions", {"authorization": f"Bearer {KEYS.token(sub=MEMBER)}"}, "192.0.2.4", b"")[:2]
        self.assertNotIn("mail", [s.get("kind") for s in sessions.get("sessions", [])], "a member never sees the mailbox")

    def decide(self, proposal_id, choice, sub=None):
        token = KEYS.token(sub=sub, scp=ANSWER) if sub else KEYS.token(scp=ANSWER)
        return self.reader.handle("POST", "/v1/t/bromigos/mail/decide", {"authorization": f"Bearer {token}"}, "192.0.2.4",
                                  json.dumps({"proposal_id": proposal_id, "choice": choice}).encode())[:2]

    def view(self):
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["bromigos"].id)
            return M.view(conn, self.config.tenants["bromigos"].id)

    def test_a_proposal_is_answered_once_and_taken_by_the_broker(self):
        other = "p00000000000000aa"
        status, answer = self.post([proposed(), proposed(other)], tenant="bromigos")
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended"] * 2, answer)
        view = self.view()
        self.assertEqual([p["can_decide"] for p in view["proposals"]], [True, True])
        passes = lambda v: sum(b.get("needs_you") or 0 for b in v["mailboxes"])  # noqa: E731
        self.assertEqual(view["needs_you"] - passes(view), 2, "the two open proposals need the founder")
        self.assertNotIn("@", json.dumps(view["proposals"]))
        self.assertEqual(self.decide(PROPOSAL, "make", sub=MEMBER)[0], 403, "an owner's mailbox")
        self.assertEqual(self.decide(PROPOSAL, "maybe")[0], 400)
        self.assertEqual(self.decide("p00000000000000bb", "make")[0], 404)
        status, said = self.decide(PROPOSAL, "make")
        self.assertEqual((status, said["status"]), (200, "queued"), said)
        self.assertTrue(self.decide(PROPOSAL, "make")[1]["again"], "the same answer again")
        self.assertEqual(self.decide(PROPOSAL, "not_now")[0], 409, "answered already")
        self.assertEqual(self.decide(other, "not_now")[0], 200)
        status, taken = self.broker("GET", "/v1/mail/decisions")
        self.assertEqual(status, 200, taken)
        self.assertEqual([(d["proposal_id"], d["choice"], d["thread"], d["label"], d["archive"]) for d in taken["decisions"]],
                         [(PROPOSAL, "make", THREAD, "Ghosts/Newsletters", True), (other, "not_now", THREAD, "Ghosts/Newsletters", True)])
        first = taken["decisions"][0]
        status, said = self.broker("POST", f"/v1/mail/decisions/{first['decision_id']}/done", {"result": "done", "why": "filter made"})
        self.assertEqual((status, said["status"]), (200, "done"), said)
        self.assertEqual([d["proposal_id"] for d in self.broker("GET", "/v1/mail/decisions")[1]["decisions"]], [other])
        self.assertEqual(self.broker("POST", f"/v1/mail/decisions/{first['decision_id']}/done", {"result": "done", "why": "again"})[1]["again"], True)
        shown = {p["proposal_id"]: p for p in self.view()["proposals"]}
        self.assertEqual((shown[PROPOSAL]["answer"], shown[PROPOSAL]["can_decide"]), ({"choice": "make", "result": "done"}, False))
        self.assertEqual(self.view()["needs_you"], passes(self.view()))

    def send(self, choice, sub=None, scp=ANSWER, **which):
        token = KEYS.token(sub=sub, scp=scp) if sub else KEYS.token(scp=scp)
        return self.reader.handle("POST", "/v1/t/bromigos/mail/send", {"authorization": f"Bearer {token}"}, "192.0.2.4",
                                  json.dumps({"choice": choice, **which}).encode())[:2]

    def test_an_ask_is_sent_once_by_an_owner_and_carried_out_by_the_broker(self):
        other = "k00000000000000aa"
        status, answer = self.post([asked(), asked(other, draft="r-6000")], tenant="bromigos")
        self.assertEqual([r["status"] for r in answer["receipts"]], ["appended"] * 2, answer)
        view = self.view()
        self.assertEqual([a["can_send"] for a in view["asks"]], [True, True])
        passes = lambda v: sum(b.get("needs_you") or 0 for b in v["mailboxes"])  # noqa: E731
        self.assertEqual(view["needs_you"] - passes(view), 2, "the two asks need the founder")
        self.assertNotIn("@", json.dumps(view["asks"]))
        self.assertEqual(self.send("send", sub=MEMBER, ask_id=ASK)[0], 403, "an owner's mailbox")
        self.assertEqual(self.send("send", scp=("openid", "lab:read"), ask_id=ASK)[0], 403, "an interactive sign-in's ghosts:answer")
        self.assertEqual(self.send("maybe", ask_id=ASK)[0], 400)
        self.assertEqual(self.send("send", ask_id=ASK, draft=DRAFT)[0], 400, "one of the two")
        self.assertEqual(self.send("send", ask_id="k00000000000000bb")[0], 404)
        status, said = self.send("send", draft=DRAFT)
        self.assertEqual((status, said["status"], said["ask_id"]), (200, "queued", ASK), said)
        self.assertTrue(self.send("send", ask_id=ASK)[1]["again"], "the same answer again")
        self.assertEqual(self.send("not_now", ask_id=ASK)[0], 409, "answered already")
        self.assertEqual(self.send("not_now", ask_id=other)[0], 200)
        token = KEYS.token(scp=ANSWER)
        status, listed = self.reader.handle("GET", "/v1/t/bromigos/mail/asks", {"authorization": f"Bearer {token}"}, "192.0.2.4", b"")[:2]
        self.assertEqual((status, sorted(a["ask_id"] for a in listed["asks"])), (200, sorted([ASK, other])), listed)
        status, whole = self.reader.handle("GET", "/v1/t/bromigos/mail", {"authorization": f"Bearer {token}"}, "192.0.2.4", b"")[:2]
        self.assertEqual((status, sorted(a["ask_id"] for a in whole["asks"])), (200, sorted([ASK, other])), whole)
        self.assertEqual(set(whole) - {"schema", "outside"}, set(self.view()), "the page's own view, for `bromigos mail triage`")
        self.assertEqual(whole["outside"], [], "and whether the mail keeper has an owner's yes for what it sends (yeses.py)")
        self.assertNotIn("@", json.dumps(whole))
        member = KEYS.token(sub=MEMBER, scp=ANSWER)
        self.assertEqual(self.reader.handle("GET", "/v1/t/bromigos/mail", {"authorization": f"Bearer {member}"}, "192.0.2.4", b"")[0], 403,
                         "the mailbox is the owners'")
        status, taken = self.broker("GET", "/v1/mail/sends")
        self.assertEqual(status, 200, taken)
        self.assertEqual([(d["ask_id"], d["choice"], d["account"]) for d in taken["sends"]], [(ASK, "send", "vector"), (other, "not_now", "vector")])
        first = taken["sends"][0]
        status, said = self.broker("POST", f"/v1/mail/sends/{first['send_id']}/done", {"result": "done", "why": "sent"})
        self.assertEqual((status, said["status"]), (200, "done"), said)
        self.post([sent()], tenant="bromigos")
        self.assertEqual([d["ask_id"] for d in self.broker("GET", "/v1/mail/sends")[1]["sends"]], [other])
        shown = {a["ask_id"]: a for a in self.view()["asks"]}
        self.assertEqual((shown[ASK]["sent"], shown[ASK]["can_send"]), (True, False))
        self.assertEqual([(s["draft"], s["by"]) for s in self.view()["sent"]], [(DRAFT, "founder")])
        self.post([asked("k00000000000000cc", draft=DRAFT)], tenant="bromigos")
        self.assertEqual(self.send("send", ask_id="k00000000000000cc")[0], 409, "that draft was sent already")


if __name__ == "__main__":
    unittest.main()
