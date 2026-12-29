"""A yes that lasts (docs/sessions.md, "A yes that lasts"; migration 098): the owner's answer to the broker's request, for this task or
until he takes it back, what covers an act, and who may give one. The tests
need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import test_requests as R  # noqa: E402
import yeses  # noqa: E402
from test_requests import ANSWER  # noqa: E402
from test_sessions import COFOUNDER, DSN, KEYS, MEMBER, OWNER  # noqa: E402

TASK = R.ANCHOR
OTHER, THIRD, FOURTH = "github:42#4101", "github:42#4102", "github:42#4103"
OPTIONS = [{"id": "approve", "label": "Yes, this once", "effect": "Made once.", "kind": "choose"},
           {"id": "task", "label": "Yes, for this task", "effect": "This ticket.", "kind": "choose"},
           {"id": "always", "label": "Yes, until I take it back", "effect": "The company.", "kind": "choose"},
           {"id": "decline", "label": "No", "effect": "Nothing is made.", "kind": "decline"}]


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class Yeses(R.RequestCase):
    def setUp(self):
        super().setUp()
        self.what = "act:publish_" + os.urandom(6).hex()       # the tests share one database

    def people(self, method, path, body=None, sub=OWNER, scp=ANSWER):
        return self.reader.handle(method, f"/v1/t/bromigos/{path}", {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.2",
                                  json.dumps(body).encode() if body is not None else b"")[:2]

    def covers(self, what=None, task=TASK, tenant="bromigos", by="ghost"):
        status, answer = self.writer.handle("GET", f"/v1/yeses?what={(what or self.what).replace(':', '%3A')}&by={by.replace(':', '%3A')}&task={task.replace(':', '%3A').replace('/', '%2F').replace('#', '%23')}",
                                            {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": tenant}, "192.0.2.1", b"")[:2]
        self.assertEqual(status, 200, answer)
        return (answer["yes"] or {}).get("lasts")

    def open(self, key=None, anchor=TASK) -> str:
        """The broker's own request for a yes, as it sends it (broker.py SessionPort._approval)."""
        return self.open_request(key or "approve-" + os.urandom(20).hex(), anchor=anchor, options=OPTIONS, scope=self.what, question="May this ghost run publish? It goes outside the company.",
                                 eligible={"roles": ["owner"], "subs": []}, **{"continue": False})["request_id"]

    def ghost(self, anchor, ghost_id):
        """Which ghost's session this is, as the feed keeps it."""
        tenant = self.config.tenants["bromigos"].id
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, tenant)
            conn.execute("UPDATE session SET ghost = jsonb_build_object('id', %s::text) WHERE tenant_id = %s AND anchor = %s", (ghost_id, tenant, anchor))

    def mine(self, kind):
        return [row for row in self.people("GET", "yeses")[1][kind] if row["what"] == self.what]

    def give(self, holder, **who):
        return self.people("POST", "yeses", {"what": self.what, "for": holder}, **who)

    def test_this_once_keeps_nothing_and_a_task_covers_its_own_task(self):
        self.assertEqual(self.answer(self.open(), "approve")[0], 200)
        self.assertIsNone(self.covers())
        self.assertEqual(self.answer(self.open(), "task")[0], 200)
        self.assertEqual(self.covers(), "task")
        self.assertIsNone(self.covers(task=OTHER), "another task asks again")
        self.assertIsNone(self.covers(what="act:unpublish"), "another act asks again")
        self.assertIsNone(self.covers(by="schedule:blog-writer", task=""), "nor a job")

    def test_until_taken_back_covers_that_ghost_alone_and_taking_it_back_counts_at_once(self):
        request = self.open()
        self.ghost(TASK, "builder")
        self.open(key="q-" + os.urandom(4).hex(), anchor=OTHER)      # two more tickets' sessions
        self.ghost(OTHER, "builder")
        self.open(key="q-" + os.urandom(4).hex(), anchor=THIRD)
        self.ghost(THIRD, "writer")
        self.answer(request, "always")
        self.assertEqual((self.covers(), self.covers(task=OTHER)), ("always", "always"), "the same ghost, on any ticket")
        self.assertIsNone(self.covers(task=THIRD), "another ghost asks")
        self.assertIsNone(self.covers(task="github:42#999999"), "a ghost the store does not know asks")
        self.assertIsNone(self.covers(by="schedule:blog-writer", task=""), "every job asks")
        self.assertIsNone(self.covers(by="mail", task=""), "the mail keeper asks")
        (one,) = self.mine("yeses")
        self.assertEqual((one["for"], one["wide"], one["can_widen"], one["lasts"], one["stands"], one["request"][:2]), ("ghost:builder", False, True, "always", True, "Q-"))
        self.assertIn("No one else in the lab.", one["covers"])
        self.assertNotIn(OWNER, json.dumps(one), "a person's name, never their account id")
        self.assertEqual(self.people("POST", f"yeses/{one['id']}/revoke")[1]["status"], "taken_back")
        self.assertIsNone(self.covers())
        self.assertTrue(self.people("POST", f"yeses/{one['id']}/revoke")[1]["again"])
        self.assertFalse(self.mine("yeses")[0]["stands"], "kept in the list, taken back")
        self.assertEqual(self.people("POST", f"yeses/yes_{'0' * 24}/revoke")[0], 404)

    def test_an_answer_for_a_ghost_the_store_cannot_name_is_its_tickets_alone(self):
        request = self.open(anchor=FOURTH)
        self.answer(request, "always")
        self.assertEqual((self.covers(task=FOURTH), self.covers(task=TASK)), ("task", None))
        self.assertEqual(self.mine("yeses")[0]["for"], "ticket")

    def test_a_tasks_yes_runs_out(self):
        self.answer(self.open(), "task")
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["bromigos"].id)
            tenant = self.config.tenants["bromigos"].id
            now = datetime.now(timezone.utc)
            self.assertIsNotNone(yeses.standing(conn, tenant, self.what, "ghost", TASK, now + timedelta(days=29)))
            self.assertIsNone(yeses.standing(conn, tenant, self.what, "ghost", TASK, now + timedelta(days=31)))

    def test_one_given_to_a_job_is_that_jobs_alone(self):
        self.use()
        self.use(by="schedule:launch-notes")
        status, given = self.give("schedule:blog-writer")
        self.assertEqual((status, given["status"]), (200, "standing"))
        self.assertEqual(self.give("schedule:blog-writer")[1]["id"], given["id"], "one, however often he says it")
        self.assertEqual(self.covers(by="schedule:blog-writer", task=""), "always")
        self.assertIsNone(self.covers(by="schedule:launch-notes", task=""))
        self.assertIsNone(self.covers())
        self.assertEqual([w["for"] for w in self.mine("wanted")], ["schedule:launch-notes"], "the other still needs its own")
        self.assertIn("the job blog-writer does this", self.mine("yeses")[0]["covers"])

    def test_the_whole_lab_is_said_by_name_and_never_by_leaving_it_out(self):
        for bad in ({}, {"what": self.what}, {"what": self.what, "for": ""}, {"what": self.what, "for": "all"}, {"what": self.what, "for": "ticket"},
                    {"what": self.what, "for": "ghost"}, {"what": "publish", "for": "mail"}, {"what": "act:Publish", "for": "mail"}):
            self.assertEqual(self.people("POST", "yeses", bad)[0], 400, bad)
        self.assertEqual(self.give("schedule:no-such-job")[0], 404)
        self.use()
        self.give("schedule:blog-writer")
        self.assertEqual(self.give("everyone")[0], 200)
        self.assertEqual({self.covers(), self.covers(by="mail", task=""), self.covers(by="schedule:any-other", task="")}, {"always"})
        rows = {y["for"]: y for y in self.mine("yeses")}
        self.assertTrue(rows["everyone"]["wide"])
        self.assertIn("Every job and every ghost", rows["everyone"]["covers"])
        self.assertFalse(rows["schedule:blog-writer"]["can_widen"], "it is wide already")
        self.people("POST", f"yeses/{rows['everyone']['id']}/revoke")
        self.assertEqual((self.covers(by="schedule:blog-writer", task=""), self.covers()), ("always", None), "the job keeps its own")

    def test_only_an_owner_signed_in_as_himself(self):
        request = self.open()
        self.assertEqual(self.answer(request, "always", sub=MEMBER)[0], 403)
        self.assertEqual(self.people("POST", "yeses", {"what": self.what, "for": "mail"}, sub=MEMBER)[0], 403)
        self.assertEqual(self.people("GET", "yeses", sub=MEMBER)[0], 403)
        self.assertEqual(self.people("POST", "yeses", {"what": self.what, "for": "mail"}, scp="openid ghosts:read")[0], 401, "a token that may only read")
        # VECTOR for him: the lead's answer, and his VECTOR by delegation (test_vector_delegation.py's `_VIA`).
        tenant = self.config.tenants["bromigos"]
        self.assertEqual(self.store.answer(tenant, request, "lead", "lead", 1, "always", None, "lead-1", None, "lead", as_lead=True)[0], 403)
        self.assertEqual(self.store.answer(tenant, request, OWNER, "owner", 1, "always", None, "bridge-1", None, "brodec", relayed_by="bridge")[0], 403)
        self.assertEqual((S.vector_refusal("POST", ["yeses"]), S.delegate_refusal("POST", ["yeses"])), ("yes", "yes"))
        self.assertTrue(self.store.yes_request(tenant, request))
        self.assertIsNone(self.covers())
        self.assertEqual(self.answer(request, "always")[0], 200, "still his to answer")

    def use(self, by="schedule:blog-writer", yes=None, refused=False, asks="", says="Publish a finished article on the website", **more):
        body = {"what": self.what, "by": by, "says": says, "asks": asks, "yes": yes, "refused": refused, "at": "2026-12-17T05:00:00Z", **more}
        return self.writer.handle("POST", "/v1/yeses/use", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                  "192.0.2.1", json.dumps(body).encode())[0]

    def test_a_job_that_went_outside_with_none_is_shown_and_giving_one_covers_it(self):
        self.assertEqual((self.use(), self.use(refused=True)), (200, 200))
        (want,) = self.mine("wanted")
        self.assertEqual((want["says"], want["by_words"], want["times"], want["refused"], want["can_give"]),
                         ("Publish a finished article on the website", "the job blog-writer", 1, 1, True))
        given = self.give("schedule:blog-writer")[1]["id"]
        self.assertEqual(self.mine("wanted"), [], "covered now")
        self.use(yes=given)
        self.use(yes=given)
        (one,) = self.mine("yeses")
        self.assertEqual((one["uses"], one["last_used_by"], one["says"]), (2, "the job blog-writer", "Publish a finished article on the website"))
        self.assertEqual(one["covers"], "Every time the job blog-writer does this, until you take it back. No one else in the lab.")
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.config.tenants["bromigos"].id)
            rows = [r for r in yeses.of(conn, self.config.tenants["bromigos"].id, "schedule:blog-writer", datetime.now(timezone.utc)) if r["what"] == self.what]
        self.assertEqual([(r["yes"], r["can_give"], r["wide"], r["for"]) for r in rows], [(given, False, False, "schedule:blog-writer")], "on the job's own card")

    def test_the_mail_keepers_is_never_the_whole_labs(self):
        self.what = "mail:send"
        self.give("mail")
        self.assertEqual((self.covers(by="mail", task=""), self.covers()), ("always", None))
        self.assertFalse(self.mine("yeses")[0]["can_widen"])

    def test_what_is_asked_every_time_cannot_be_given(self):
        self.use(asks="older", refused=True)
        self.assertEqual(self.mine("wanted")[0]["asked_every_time"], "it takes back something older, or that someone else published")
        self.use(asks="deletion", refused=True)
        self.assertEqual((self.mine("wanted")[0]["asked_every_time"], self.mine("wanted")[0]["can_give"]), ("it deletes or cancels something", False))
        status, answer = self.give("everyone")
        self.assertEqual((status, answer["error"]["code"]), (409, "asked_every_time"))

    def test_a_use_is_only_the_brokers_to_say_and_held_to_its_shape(self):
        for bad in ({"by": "someone"}, {"by": "everyone"}, {"by": "ghost:builder"}, {"task": 7}, {"says": ""}, {"says": "two\nlines"}, {"asks": "maybe"}, {"yes": "yes_1"}, {"extra": 1}):
            self.assertEqual(self.use(**bad), 400, bad)
        ghost = self.writer.handle("POST", "/v1/yeses/use", {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos"},
                                   "192.0.2.1", b"{}")
        self.assertEqual(ghost[0], 403)

    def test_a_tasks_yes_says_which_ticket(self):
        self.answer(self.open(), "task")
        (one,) = self.mine("yeses")
        self.assertIn("for one ticket", one["covers"])

    def test_both_owners_give_and_take_back(self):
        given = self.give("mail")[1]["id"]
        self.assertEqual(self.people("POST", f"yeses/{given}/revoke", sub=COFOUNDER)[1]["status"], "taken_back")

    def test_a_ghosts_own_question_never_becomes_a_yes(self):
        """Only a request with the broker's own key keeps one, and the broker refuses a ghost that key
        (broker/tests/test_outward_yes.py)."""
        request = self.open(key="publish-" + os.urandom(4).hex())
        self.assertFalse(self.store.yes_request(self.config.tenants["bromigos"], request))
        self.assertEqual(self.answer(request, "always")[0], 200)
        self.assertIsNone(self.covers())


if __name__ == "__main__":
    unittest.main()
