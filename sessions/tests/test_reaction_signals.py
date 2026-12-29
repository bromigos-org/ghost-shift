"""A ghost reads people's reactions as signals (docs/sessions.md,
"Reactions", "A ghost reads reactions as signals"): a person's 👀, ✅, ❓
or 👍 on what a ghost said comes back in the ghost's inbox as seen, done,
needs an answer or agreed; another agent's reaction never does, a reaction
never ends the inbox's wait and reading one writes nothing, so agents never
loop on reactions and a reaction starts no work. The first read also names
the company's custom emoji, for `:name:` in a ghost's words.

The database tests need a Postgres (SESSIONS_TEST_DSN); with
SESSIONS_REQUIRE_DB=1 they may not be skipped."""

from __future__ import annotations

import json
import os
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import emoji as E  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_emoji import png  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, fleet_event  # noqa: E402

SEND = ("openid", "lab:read", "ghosts:send", "ghosts:answer")
# The store's own inbox answer with signals, recorded by this test for the ghosts tool's test.
RECORDED = os.path.join(os.path.dirname(os.path.dirname(HERE)), "tests", "fixtures", "ghost-inbox-signals.json")


def key(n: int) -> str:
    return f"{n:032x}"


class Signals(unittest.TestCase):
    def test_the_four_signals(self):
        self.assertEqual(S.reaction_signal("1f440"), "seen")
        self.assertEqual(S.reaction_signal("2705"), "done")
        self.assertEqual(S.reaction_signal("2753"), "needs_answer")
        self.assertEqual(S.reaction_signal("1f44d"), "agreed")
        for other in ("1f389", "1f44e", "mark:party", "", None):
            self.assertIsNone(S.reaction_signal(other), other)
        self.assertEqual(set(S.REACTION_SIGNALS), set(S.AGENT_REACTIONS), "what an agent may say is what it reads")

    def test_a_ghost_never_reacts_with_a_custom_emoji(self):
        item = {"kind": "post", "id": "pst_" + "a" * 26}
        self.assertIsNone(S.check_reaction({"item": item, "emoji": "mark:party"}, agent=True), "an agent's reactions are its four signals")
        self.assertEqual(S.check_reaction({"item": item, "emoji": "mark:party"}, agent=False)["emoji"], "mark:party")


class Required(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("SESSIONS_REQUIRE_DB") == "1" and not DSN, "only when a database is required")
    def test_the_database_tests_ran(self):
        self.fail("SESSIONS_REQUIRE_DB=1 but SESSIONS_TEST_DSN is not set: the database tests did not run")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class SignalsTest(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bromigos = cls.config.tenants["bromigos"]
        # A ghost's run (the builder on it), another ghost's, and a scheduled job's.
        cls.ghost_anchor, cls.other_anchor, cls.job_anchor = "github:42#9400", "github:42#9402", "github:42#9401"
        # The tester's run is the no-loop test's own: no message names it, so nothing else ends its inbox's wait.
        cls.quiet_anchor = "github:42#9403"
        for n, anchor, kind in ((9400, cls.ghost_anchor, "fleet_task"), (9402, cls.other_anchor, "fleet_task"), (9401, cls.job_anchor, "schedule"),
                                (9403, cls.quiet_anchor, "fleet_task")):
            status, answer = cls.post(cls, [fleet_event(key=f"{n}/1", anchor=anchor, kind=kind)])
            assert status == 200, answer
        for n, anchor, ghost in ((9400, cls.ghost_anchor, "builder"), (9402, cls.other_anchor, "reviewer"), (9403, cls.quiet_anchor, "tester")):
            status, answer = cls.post(cls, [fleet_event(type_="ghost.assigned", key=f"{n}/2", anchor=anchor,
                                                        payload={"repo": "app", "issue": n, "id": ghost, "roster": "public", "assigned_by": "rotation",
                                                                 "identity_version": "a" * 40})])
            assert status == 200, answer

    def send(self, method, path, body=None, sub=OWNER):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=SEND)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def react(self, item, emoji, sub=OWNER, on=True):
        return self.send("POST", "/v1/t/bromigos/reactions", {"schema": 1, "item": item, "emoji": emoji, "on": on,
                                                              "device": {"id": "d1", "surface": "desktop"}}, sub=sub)

    def lead(self, path, body):
        answer = self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}", "session-tenant": "bromigos"},
                                    "192.0.2.5", json.dumps(body).encode())
        return answer[0], answer[1]

    def grant(self, method, path, body, anchor, as_="ghost"):
        answer = self.writer.handle(method, path, {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos",
                                                   "session-anchor": anchor, "session-run": "77.1", "session-as": as_}, "192.0.2.5",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def inbox(self, anchor, query="after=0"):
        return self.grant("GET", f"/v1/ghost/inbox?{query}", None, anchor)

    def ghost_post(self, anchor, post_key, text):
        status, posted = self.grant("POST", "/v1/ghost/post", {"key": post_key, "target": {"kind": "company"}, "text": text}, anchor)
        self.assertEqual(status, 200, posted)
        return {"kind": "post", "id": posted["post_id"]}

    def counts(self):
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            return tuple(conn.execute(sql, (self.bromigos.id,)).fetchone()[0] for sql in (
                "SELECT count(*) FROM event WHERE tenant_id = %s", "SELECT count(*) FROM request WHERE tenant_id = %s",
                "SELECT count(*) FROM reaction WHERE tenant_id = %s"))

    def matches_recording(self, page, post):
        """The ghosts tool's test (tests/test_reaction_signals_mcp.py) answers with RECORDED, this store's own inbox
        answer as recorded here (SESSIONS_RECORD_INBOX=1 writes it again). The live answer must keep its shape:
        the same fields at the top, in each signal and in its item and author, and a signal from the same set."""
        live = dict(page, signals=[s for s in page["signals"] if s["item"] == post])
        if os.environ.get("SESSIONS_RECORD_INBOX") == "1":
            with open(RECORDED, "w", encoding="utf-8") as handle:
                json.dump({"recorded": "sessions/tests/test_reaction_signals.py, the store's GET /v1/ghost/inbox?after=0 on a real Postgres",
                           "at": S.datetime.now(S.timezone.utc).strftime("%Y-%m-%d"),
                           "answer": live}, handle, ensure_ascii=False, indent=1)
                handle.write("\n")
        with open(RECORDED, encoding="utf-8") as handle:
            recorded = json.load(handle)["answer"]
        shape = lambda a: (sorted(a), sorted(sorted(s) for s in a["signals"]), sorted(sorted(s["item"]) + sorted(s["by"]) for s in a["signals"]))  # noqa: E731
        self.assertEqual(shape(recorded), shape(live), "the recorded inbox answer the ghosts tool's test uses is the store's own shape")
        self.assertEqual(sorted(s["signal"] for s in recorded["signals"]), sorted(s["signal"] for s in live["signals"]))
        self.assertTrue(set(recorded["emoji"]) <= set(live["emoji"]), "the recorded emoji names are ones the store offers")

    def test_a_ghost_reacts_and_reads_a_done_from_a_person(self):
        # The ghost reacts to a founder's test message in General: one signal, through its grant.
        status, sent = self.send("POST", "/v1/t/bromigos/direction", {"schema": 1, "key": key(1), "text": "A test message for the builder.",
                                                                      "target": {"kind": "company"}, "device": {"id": "d1", "surface": "desktop"}})
        self.assertEqual(status, 202, sent)
        message = {"kind": "message", "id": sent["direction_id"]}
        self.assertEqual(self.grant("POST", "/v1/ghost/reaction", {"item": message, "emoji": "1f440"}, self.ghost_anchor)[1]["status"], "added")
        # The ghost posts that the work merged; the owner marks it done, a member agrees.
        post = self.ghost_post(self.ghost_anchor, "merged-1", "Merged the symbols fix.")
        E.add(self.store, self.bromigos, {"kind": "person", "id": OWNER}, "wave-ok", png(), S.datetime.now(S.timezone.utc), self.bromigos.emoji_max)
        self.assertEqual(self.react(post, "2705")[1]["status"], "added")
        self.assertEqual(self.react(post, "1f44d", sub=MEMBER)[1]["status"], "added")
        status, page = self.inbox(self.ghost_anchor)
        self.assertEqual(status, 200, page)
        self.matches_recording(page, post)
        signals = {(s["item"]["id"], s["emoji"]): s for s in page["signals"]}
        done = signals[(post["id"], "2705")]
        self.assertEqual((done["signal"], done["item"], done["by"]["kind"]), ("done", post, "person"))
        self.assertTrue(done["by"]["name"] and OWNER not in json.dumps(page["signals"]), "a person by name, never an account id")
        self.assertEqual(signals[(post["id"], "1f44d")]["signal"], "agreed")
        self.assertNotIn((message["id"], "1f440"), signals, "the ghost's own reaction is not a signal to itself")
        # Another ghost does not read reactions on this ghost's words.
        self.assertEqual([s for s in self.inbox(self.other_anchor)[1]["signals"] if s["item"]["id"] == post["id"]], [])
        # Taken back, it is gone.
        self.react(post, "2705", on=False)
        self.assertNotIn((post["id"], "2705"), {(s["item"]["id"], s["emoji"]) for s in self.inbox(self.ghost_anchor)[1]["signals"]})

    def test_a_signal_on_an_answer_and_a_question(self):
        status, sent = self.send("POST", "/v1/t/bromigos/direction", {"schema": 1, "key": key(2), "text": "Builder, is the release ready?",
                                                                      "target": {"kind": "company"}, "to": "builder",
                                                                      "device": {"id": "d1", "surface": "desktop"}})
        self.assertEqual(status, 202, sent)
        status, answered = self.grant("POST", f"/v1/ghost/directions/{sent['direction_id']}/answer", {"key": "a1", "text": "Nearly: one check left."},
                                      self.ghost_anchor)
        self.assertEqual(status, 200, answered)
        answer = {"kind": "answer", "id": f"{sent['direction_id']}/a1"}
        self.assertEqual(self.react(answer, "2753")[1]["status"], "added")
        mine = [s for s in self.inbox(self.ghost_anchor)[1]["signals"] if s["item"] == answer]
        self.assertEqual([(s["emoji"], s["signal"]) for s in mine], [("2753", "needs_answer")])

    def test_no_loop_and_no_work(self):
        post = self.ghost_post(self.quiet_anchor, "noloop-1", "Picked up the login ticket.")
        # Other agents react to the ghost's post: the lead, a scheduled job, another ghost. None is a signal to it.
        self.assertEqual(self.lead("/v1/reactions", {"item": post, "emoji": "1f440"})[1]["status"], "added")
        self.assertEqual(self.grant("POST", "/v1/ghost/reaction", {"item": post, "emoji": "1f44d"}, self.job_anchor, "job")[1]["status"], "added")
        self.assertEqual(self.grant("POST", "/v1/ghost/reaction", {"item": post, "emoji": "2705"}, self.other_anchor)[1]["status"], "added")
        self.assertEqual([s for s in self.inbox(self.quiet_anchor)[1]["signals"] if s["item"] == post], [], "agents never hear agents' reactions")
        # A person's reaction is a signal, but it does not end the inbox's wait: nothing wakes for it.
        self.assertEqual(self.react(post, "2705")[1]["status"], "added")
        status, page = self.inbox(self.quiet_anchor)
        self.assertEqual([(s["signal"], s["by"]["kind"]) for s in page["signals"] if s["item"] == post], [("done", "person")])
        cursor = page["next"] + 1   # past the first read, which alone names the emoji
        slept, kept = [], self.writer.sleep
        self.writer.sleep = lambda seconds: (slept.append(seconds), time.sleep(0.2))
        try:
            before = self.counts()
            status, waited = self.inbox(self.quiet_anchor, f"after={cursor}&wait=2")
            after = self.counts()
        finally:
            self.writer.sleep = kept
        self.assertEqual(status, 200)
        self.assertTrue(slept, "the wait went on: a reaction is not an answer")
        self.assertEqual(waited["resolutions"], [])
        self.assertEqual(before, after, "reading a signal writes no event, opens no request and adds no reaction")
        self.assertNotIn("emoji", waited, "the emoji names come on the first read only")
        # A reaction is never an item: nobody reacts to one.
        self.assertEqual(self.grant("POST", "/v1/ghost/reaction", {"item": {"kind": "reaction", "id": post["id"]}, "emoji": "1f440"},
                                    self.quiet_anchor)[0], 400)

    def test_custom_emoji_names_for_a_ghost(self):
        now = S.datetime.now(S.timezone.utc)
        self.assertEqual(E.add(self.store, self.bromigos, {"kind": "person", "id": OWNER}, "shipit", png(), now, self.bromigos.emoji_max)["status"], "added")
        E.add(self.store, self.bromigos, {"kind": "person", "id": OWNER}, "oldmark", png(), now, self.bromigos.emoji_max)
        E.remove(self.store, self.bromigos, {"kind": "person", "id": OWNER}, "owner", "oldmark", now)
        status, page = self.inbox(self.ghost_anchor)
        self.assertEqual(status, 200, page)
        self.assertIn("shipit", page["emoji"])
        self.assertNotIn("oldmark", page["emoji"], "a removed emoji is not offered")
        # The ghost uses it in its words, and the channel's read draws it.
        post = self.ghost_post(self.ghost_anchor, "emoji-1", "Shipped :shipit:")
        status, read = self.send("GET", "/v1/t/bromigos/directions?company=general")
        self.assertEqual(status, 200, read)
        self.assertIn(post["id"], [i["id"] for i in read["items"]])
        self.assertEqual(read["emoji"]["shipit"]["image"], "/v1/t/bromigos/emoji/shipit/image")
        # Its reactions stay signals: never a custom emoji.
        self.assertEqual(self.grant("POST", "/v1/ghost/reaction", {"item": post, "emoji": "mark:shipit"}, self.ghost_anchor)[0], 400)


if __name__ == "__main__":
    unittest.main()
