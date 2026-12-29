"""A Claude Team export handed to the lab (docs/sessions.md, "A Claude Team
export"): a founder's items, kept once per version until the broker writes
them as company documents, their text dropped then. The shape checks need
no database; the rest need a Postgres (SESSIONS_TEST_DSN). Synthetic data
only."""

from __future__ import annotations

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import claudeimports as C  # noqa: E402
import sessions as S  # noqa: E402
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER  # noqa: E402

ANSWER = ("openid", "lab:read", "ghosts:answer")
UUID = "0b7c5f2e-1d2a-4c3b-9e8f-1234567890ab"
MINE, THEIRS, OURS = "nick@bromigos.example", "omar@bromigos.example", "ana@bromigos.example"   # the owner's, a member's, a co-founder's


def conversation(text="Plan: ship the onboarding checklist by Friday.", uuid=UUID, member=MINE):
    return {"schema": 1, "kind": "conversation", "key": uuid, "member": member,
            "item": {"name": "Founders call: onboarding", "created_at": "2026-11-29T18:02:00Z", "updated_at": "2026-11-29T18:40:00Z",
                     "messages": [{"who": "person", "at": "2026-11-29T18:02:00Z", "text": "What should we ship first?"},
                                  {"who": "claude", "at": "2026-11-29T18:03:00Z", "text": text}],
                     "pages": [{"title": "Onboarding plan", "text": "# Onboarding plan\n\n- [ ] Checklist screen\n- [ ] Welcome mail"}],
                     "redacted": {"email": 2, "phone": 1}}}


def artifacts(member=MINE):
    return {"schema": 1, "kind": "artifacts", "key": "list", "member": member,
            "item": {"artifacts": [{"title": "Q1 plan", "type": "document", "created": "2026-11-29T18:10:00Z", "updated": "2026-11-29T18:30:00Z",
                                    "description": "The plan from the call", "link": "https://claude.ai/artifact/5fbea6f3-0000-4000-8000-000000000001"}]}}


class Shapes(unittest.TestCase):
    def test_a_conversation_and_the_list_pass(self):
        self.assertIsNone(C.check(conversation()))
        self.assertIsNone(C.check(artifacts()))

    def test_what_is_refused(self):
        bad = conversation()
        bad["item"]["messages"][0]["who"] = "nick"
        self.assertEqual(C.check(bad), "message", "a person is never named")
        bad = conversation()
        bad["item"]["email"] = "someone@example.com"
        self.assertEqual(C.check(bad), "item", "no field beyond the shape")
        self.assertEqual(C.check(dict(conversation(), key="../../etc")), "key")
        bad = artifacts()
        bad["item"]["artifacts"][0]["link"] = "https://evil.example/x"
        self.assertEqual(C.check(bad), "artifact", "a link is claude.ai's alone")
        empty = conversation()
        empty["item"].update(messages=[], pages=[])
        self.assertEqual(C.check(empty), "empty")
        self.assertEqual(C.check({"kind": "users", "key": "x", "item": {}}), "kind", "the members' list never comes")
        self.assertEqual(C.check(dict(conversation(), member=None)), "member", "whose it is, always")
        self.assertEqual(C.check(dict(conversation(), member="Nick <nick@bromigos.example>")), "member")
        bad = conversation()
        bad["item"]["redacted"] = {"names": 3}
        self.assertEqual(C.check(bad), "redacted")

    def test_a_dry_run_matched_to_calls_by_time_or_title(self):
        from datetime import datetime, timezone
        at = lambda h, m, d=29: datetime(2026, 11, d, h, m, tzinfo=timezone.utc)  # noqa: E731
        calls = [{"title": "Founders call", "start": at(18, 0), "end": at(19, 0)}]
        spans = C.check_spans({"conversations": [
            {"key": "conv-in-the-call", "name": "Onboarding", "first": "2026-11-29T18:05:00Z", "last": "2026-11-29T18:40:00Z"},
            {"key": "conv-named-for-it", "name": "Founders call follow-up", "first": "2026-11-30T09:00:00Z", "last": "2026-11-30T09:10:00Z"},
            {"key": "conv-elsewhere", "name": "Holiday", "first": "2026-11-20T09:00:00Z", "last": "2026-11-20T09:10:00Z"}]})
        self.assertEqual(C.match_calls(spans, calls), {"conv-in-the-call": {"title": "Founders call", "at": "2026-11-29T18:00:00Z"},
                                                       "conv-named-for-it": {"title": "Founders call", "at": "2026-11-29T18:00:00Z"}})
        self.assertIsNone(C.check_spans({"conversations": [{"key": "../x"}]}))
        self.assertIsNone(C.check_spans({"conversations": [{"key": "conv-in-the-call", "member": MINE}]}), "no address in a check")

    def test_version_follows_the_words(self):
        self.assertEqual(C.version(conversation()), C.version(conversation()))
        self.assertNotEqual(C.version(conversation()), C.version(conversation("Plan: ship it Monday.")))

    def test_the_relay_alone_takes_them(self):
        self.assertIn("/v1/claude/imports", S.WRITER_ROUTES)
        self.assertEqual(S.WRITER_ROUTES["/v1/claude/imports"], "GET")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Imports(T.DatabaseCase):
    def setUp(self):
        super().setUp()
        if not getattr(type(self), "_connected", False):
            # Each connected a Google account for the company: the owner as MINE, a member as THEIRS, a co-founder as OURS.
            for who, address in ((T.OWNER, MINE), (MEMBER, THEIRS), (T.COFOUNDER, OURS)):
                event = {"type": "connection.changed", "session": {"anchor": "connections:lab", "kind": "connections", "title": "Connections"},
                         "occurred_at": "2026-12-01T10:00:00Z", "actor": {"kind": "person", "id": who},
                         "source": {"adapter": "connect", "key": f"connect/google/{os.urandom(16).hex()}"}, "class": "index",
                         "payload": {"connection": "google", "action": "connected", "as_whom": address,
                                     "words": f"A founder connected Google Workspace as {address}", "surface": "cli"}}
                status, answer = self.post([event], writer="writer_connect")
                self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
            type(self)._connected = True
    def offer(self, data, sub=None, scp=ANSWER):
        token = KEYS.token(sub=sub, scp=scp) if sub else KEYS.token(scp=scp)
        return self.reader.handle("POST", "/v1/t/bromigos/imports/claude", {"authorization": f"Bearer {token}"}, "192.0.2.4",
                                  json.dumps(data).encode())[:2]

    def broker(self, method, path, body=None):
        return self.writer.handle(method, path, {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"}, "192.0.2.1",
                                  json.dumps(body).encode() if body is not None else b"")[:2]

    def test_whose_and_only_ones_own(self):
        token = KEYS.token(scp=ANSWER)
        status, whose = self.reader.handle("GET", "/v1/t/bromigos/imports/claude", {"authorization": f"Bearer {token}"}, "192.0.2.4", b"")[:2]
        self.assertEqual(status, 200, whose)
        self.assertEqual((whose["addresses"], whose["own_domains"]), ([MINE], ["bromigos.example"]), "the caller's own address; the company's domain")
        self.assertNotIn(THEIRS, json.dumps(whose), "never another person's address")
        status, said = self.offer(conversation(uuid="2d9e7a4b-3f4c-5e5d-9a01-34567890abcd", member=THEIRS))
        self.assertEqual((status, said["error"]), (403, "not_your_conversations"), "one founder never hands in another member's work")
        self.assertEqual(self.offer(artifacts(member=THEIRS))[0], 403)
        before = whose["redacted"]
        status, said = self.offer(conversation(uuid="3e0f8b5c-4a5d-6f6e-0b12-4567890abcde"))
        self.assertEqual(status, 200, said)
        self.assertEqual({k: said["redacted"][k] - before[k] for k in before}, {"email": 2, "phone": 1, "address": 0}, "how much was taken out, counted")
        status, said = self.offer(conversation(uuid="3e0f8b5c-4a5d-6f6e-0b12-4567890abcde", member=OURS, text="Mine now"), sub=T.COFOUNDER)
        self.assertEqual((status, said["error"]), (403, "another_persons"), "a conversation one founder brought in is never replaced by another")

    def test_once_per_version_then_written_and_dropped(self):
        self.assertEqual(self.offer(conversation(), sub=MEMBER)[0], 403, "an owner's")
        self.assertEqual(self.offer(conversation(), scp=("openid", "lab:read", "ghosts:send"))[0], 403, "an interactive sign-in's")
        status, first = self.offer(conversation())
        self.assertEqual((status, first["status"]), (200, "queued"), first)
        self.assertEqual(self.offer(conversation())[1]["status"], "unchanged")
        self.assertEqual(self.offer(artifacts())[1]["status"], "queued")
        status, pending = self.broker("GET", "/v1/claude/imports")
        self.assertEqual(status, 200, pending)
        self.assertEqual([p["kind"] for p in pending["imports"]], ["conversation", "artifacts"])
        one = pending["imports"][0]
        self.assertEqual((one["key"], one["item"]["pages"][0]["title"]), (UUID, "Onboarding plan"))
        # The conversation went on before the broker wrote it: the write of the old version does not close the new one.
        self.assertEqual(self.offer(conversation("Plan: ship it Monday."))[1]["status"], "replaced")
        status, said = self.broker("POST", f"/v1/claude/imports/{one['import_id']}/done",
                                   {"result": "written", "why": "written", "version": one["version"], "url": "https://docs.google.com/document/d/abcdefghij12/edit"})
        self.assertEqual(said["status"], "replaced_meanwhile", said)
        waiting = self.broker("GET", "/v1/claude/imports")[1]["imports"]
        self.assertEqual([w["kind"] for w in waiting], ["artifacts", "conversation"], "the replaced one is sent again, after")
        self.assertEqual(waiting[1]["item"]["messages"][1]["text"], "Plan: ship it Monday.")
        for item in self.broker("GET", "/v1/claude/imports")[1]["imports"]:
            status, said = self.broker("POST", f"/v1/claude/imports/{item['import_id']}/done", {"result": "written", "why": "written", "version": item["version"]})
            self.assertEqual((status, said["status"]), (200, "written"), said)
        self.assertEqual(self.broker("GET", "/v1/claude/imports")[1]["imports"], [])
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["bromigos"].id)
            bodies = conn.execute("SELECT count(*) FROM claude_import WHERE body IS NOT NULL").fetchone()[0]
        self.assertEqual(bodies, 0, "the text is dropped once written")

    def test_a_bad_item_and_a_bad_done(self):
        self.assertEqual(self.offer({"kind": "conversation", "key": UUID, "item": {"messages": "x"}})[0], 400)
        other = "1c8d6f3a-2e3b-4d4c-8f90-234567890abc"     # the class shares one database: its own conversation
        self.offer(conversation(uuid=other))
        (one,) = [i for i in self.broker("GET", "/v1/claude/imports")[1]["imports"] if i["key"] == other]
        self.assertEqual(self.broker("POST", f"/v1/claude/imports/{one['import_id']}/done", {"result": "maybe", "why": "x", "version": one["version"]})[0], 400)
        self.assertEqual(self.broker("POST", f"/v1/claude/imports/{one['import_id']}/done",
                                     {"result": "written", "why": "x", "version": one["version"], "url": "https://evil.example/doc"})[0], 400)
        status, said = self.broker("POST", f"/v1/claude/imports/{one['import_id']}/done", {"result": "refused", "why": "drive_refused", "version": one["version"]})
        self.assertEqual((status, said["status"]), (200, "refused"), said)


if __name__ == "__main__":
    unittest.main()
