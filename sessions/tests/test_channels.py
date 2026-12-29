"""Messages in a channel (docs/sessions.md, "Messages in a channel"): a
founder's message to a line, to General or about a goal, with links and to
a ghost; the lead's and the named ghost's answers with what they did; the
posts the lead, a ghost and a scheduled job make unasked, with pages
attached; the channel's read in names; and words that never reach an event.
The database tests need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import dataclasses
import json
import os
import sys
import unittest

from psycopg.types.json import Jsonb

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import test_sessions as T  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER, fleet_event  # noqa: E402

SEND = ("openid", "lab:read", "ghosts:send", "ghosts:answer")
READ = ("openid", "lab:read")
LINE = "6f1c2a9e-8b7d-4c5f-9e3a-2b1c0d9e8f7a"
SECRET_LINE = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"


def key(n: int) -> str:
    return f"{n:032x}"


class Checks(unittest.TestCase):
    def test_targets(self):
        self.assertEqual(S.check_target({"kind": "line", "line": LINE}), {"kind": "line", "ref": LINE})
        self.assertEqual(S.check_target({"kind": "company"}), {"kind": "company", "ref": "general"})
        self.assertEqual(S.check_target({"kind": "goal", "goal": "O3"}), {"kind": "goal", "ref": "O3"})
        self.assertIsNone(S.check_target({"kind": "goal", "goal": "O3"}, goals=False), "a post never goes to a goal")
        for bad in (None, {}, {"kind": "line"}, {"kind": "line", "line": "../x"}, {"kind": "company", "ref": "x"}, {"kind": "goal", "goal": "G1"}):
            self.assertIsNone(S.check_target(bad), bad)

    def test_links_posts_and_answers(self):
        self.assertEqual(S.check_links(["https://example.org/a", "https://example.org/a"]), ["https://example.org/a"])
        for bad in (["http://example.org"], ["https://x y"], ["https://e.org/" + str(n) for n in range(11)], "https://e.org"):
            self.assertIsNone(S.check_links(bad), bad)
        post = S.check_post({"key": "brief-2026-12-02", "target": {"kind": "company"}, "text": " The brief. ",
                             "attachments": [{"kind": "page", "page": "pg_" + "a" * 26}]})
        self.assertEqual((post["text"], post["target"]["kind"], len(post["attachments"])), ("The brief.", "company", 1))
        self.assertIsNone(S.check_post({"key": "k", "target": {"kind": "company"}, "text": "x",
                                        "attachments": [{"kind": "page", "page": "pg_" + "a" * 26}] * 4}), "at most three pages")
        self.assertIsNone(S.check_post({"key": "k", "target": {"kind": "goal", "goal": "O1"}, "text": "x"}))
        answer = S.check_answer({"key": "a1", "text": "Filed it.", "did": {"kind": "ticket", "ref": "ACME-12", "title": "Fix the login"}})
        self.assertEqual(answer["did"]["kind"], "ticket")
        self.assertIsNone(S.check_answer({"key": "a1", "text": "x", "did": {"kind": "merge"}}))

    def test_emoji_in_words_stay_whole(self):
        # Several code points each: a skin tone, a family joined by ZWJ, a flag with a variation selector, a heart with one.
        words = "Merged \U0001f44d\U0001f3fd, the team \U0001f468\u200d\U0001f469\u200d\U0001f467 says \U0001f3f3\ufe0f\u200d\U0001f308 and \u2764\ufe0f"
        self.assertEqual(S.redact(words), words, "the scrubber keeps emoji whole")
        post = S.check_post({"key": "k1", "target": {"kind": "company"}, "text": words})
        self.assertEqual(post["text"], words)
        self.assertEqual(S.check_answer({"key": "a1", "text": words})["text"], words)

    def test_reactions_are_a_fixed_set_and_agents_only_signal(self):
        message = "dir_" + "a" * 26
        self.assertEqual(S.check_reaction({"item": {"kind": "message", "id": message}, "emoji": "1f389"}, agent=False)["emoji"], "1f389")
        self.assertIsNone(S.check_reaction({"item": {"kind": "message", "id": message}, "emoji": "1f389"}, agent=True), "an agent only signals")
        self.assertEqual(S.check_reaction({"item": {"kind": "answer", "id": message + "/lead-1"}, "emoji": "2705", "on": False}, agent=True)["on"], False)
        for bad in ({"item": {"kind": "reaction", "id": "x"}, "emoji": "1f44d"}, {"item": {"kind": "message", "id": message}, "emoji": "1f4a9"},
                    {"item": {"kind": "post", "id": message}, "emoji": "1f44d"}):
            self.assertIsNone(S.check_reaction(bad, agent=False), bad)
        self.assertEqual(S.REACTIONS["2764-fe0f"], "\u2764\ufe0f")
        self.assertTrue(set(S.AGENT_REACTIONS) <= set(S.REACTIONS))

    def test_names_never_ids(self):
        # The cast's "Job · Name"; an old roster id reads as its role's ghost; else the id in words, never "a ghost".
        index = {g["id"]: g["display"] for g in json.load(open(os.path.join(os.path.dirname(os.path.dirname(HERE)), "ghosts", "cast.json")))["ghosts"]}
        self.assertEqual(S.ghost_name("builder"), index["builder"])
        self.assertEqual(S.ghost_name("reviewer"), index["reviewer"])
        self.assertEqual(S.ghost_name("not_on_the_roster"), "Not On The Roster")
        self.assertEqual(S.job_name("founders-brief"), "Founders brief")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ChannelsTest(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bromigos = cls.config.tenants["bromigos"]
        now = S.datetime.now(S.timezone.utc)
        import tracker

        with cls.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, cls.bromigos.id)
            session_id = cls.store.ensure_session(conn, cls.bromigos, "tracker:plane:SBX", "tracker", "SBX", "tracker", now)
            for native, name in ((LINE, "Desktop app"), (SECRET_LINE, "Finance")):
                record = {"module": native, "name": name}
                conn.execute("INSERT INTO tracker_entry (tenant_id, tracker, project, what, native_id, session_id, record, digest, pass, seq, updated_at) "
                             "VALUES (%s, 'plane', 'SBX', 'module', %s, %s, %s, %s, 'p1', 1, %s) ON CONFLICT DO NOTHING",
                             (cls.bromigos.id, native, session_id, Jsonb(record), tracker.digest_of(record), now))
            conn.execute("INSERT INTO line_policy (tenant_id, line, audience, set_by, set_at) VALUES (%s, %s, 'owners', %s, %s) ON CONFLICT DO NOTHING",
                         (cls.bromigos.id, SECRET_LINE, Jsonb({"kind": "person", "id": OWNER}), now))
        # A ghost's run (fandroid on it) and a scheduled job's.
        cls.ghost_anchor, cls.job_anchor = "github:42#9300", "github:42#9301"
        for n, anchor, kind in ((9300, cls.ghost_anchor, "fleet_task"), (9301, cls.job_anchor, "schedule")):
            status, answer = cls.post(cls, [fleet_event(key=f"{n}/1", anchor=anchor, kind=kind)])
            assert status == 200, answer
        status, answer = cls.post(cls, [fleet_event(type_="ghost.assigned", key="9300/2", anchor=cls.ghost_anchor,
                                                    payload={"repo": "app", "issue": 7, "id": "builder", "roster": "public", "assigned_by": "rotation",
                                                             "identity_version": "a" * 40})])
        assert status == 200, answer
        # A members' page to attach, and an owners' one.
        cls.page = cls.make_page(cls, 900, "Overnight", "members")
        cls.owners_page = cls.make_page(cls, 901, "Runway", "owners")

    def make_page(self, n, title, audience):
        body = {"schema": 1, "key": key(n), "name": title.lower(), "title": title, "audience": audience,
                "widgets": [{"id": "why", "kind": "note", "title": "Why", "options": {"text": "A note."}}]}
        answer = self.reader.handle("POST", "/v1/t/bromigos/pages", {"authorization": f"Bearer {KEYS.token(sub=OWNER, scp=SEND)}"}, "192.0.2.4",
                                    json.dumps(body).encode())
        assert answer[0] == 200, answer
        return answer[1]["page_id"]

    def send(self, method, path, body=None, sub=OWNER, scp=SEND):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def message(self, n, target, text="Can we ship the symbols with the release?", sub=OWNER, **more):
        return self.send("POST", "/v1/t/bromigos/direction", {"schema": 1, "key": key(n), "text": text, "target": target,
                                                              "device": {"id": "d1", "surface": "desktop"}, **more}, sub=sub)

    def lead(self, path, body):
        answer = self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}", "session-tenant": "bromigos"},
                                    "192.0.2.5", json.dumps(body).encode())
        return answer[0], answer[1]

    def grant(self, path, body, anchor, as_):
        answer = self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos",
                                                   "session-anchor": anchor, "session-run": "77.1", "session-as": as_}, "192.0.2.5",
                                    json.dumps(body).encode())
        return answer[0], answer[1]

    def read(self, query, sub=OWNER):
        return self.send("GET", f"/v1/t/bromigos/directions?{query}", sub=sub, scp=READ)

    def events(self, anchor):
        session = ids.session_id(self.bromigos.id, anchor)
        return self.store.events(self.bromigos, session, 0, 500)["events"]

    def test_a_member_messages_a_line_with_links_to_a_ghost_and_the_lead_answers(self):
        status, sent = self.message(1, {"kind": "line", "line": LINE}, sub=MEMBER, to="builder",
                                    links=["https://example.org/spec", "https://example.org/spec"])
        self.assertEqual((status, sent["status"]), (202, "queued"), sent)
        # The line's own session: kind line, titled with the line's name, the event without words or links.
        given = [e for e in self.events(f"line:{LINE}") if e["type"] == "direction.given"]
        self.assertEqual(given[-1]["payload"]["target"], {"kind": "line", "ref": LINE})
        self.assertEqual(given[-1]["payload"]["to"], "builder")
        self.assertNotIn("Can we ship", json.dumps(given[-1]))
        self.assertNotIn("example.org", json.dumps(given[-1]))
        # The lead reads it with where it went, to whom, its links and who sent it in words.
        status, page = self.writer.handle("GET", "/v1/directions?after=0&limit=500", {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}",
                                                                                         "session-tenant": "bromigos"}, "192.0.2.5", b"")[:2]
        mine = [d for d in page["directions"] if d["direction_id"] == sent["direction_id"]][0]
        self.assertEqual((mine["target"], mine["to"], mine["links"]), ({"kind": "line", "ref": LINE}, "builder", ["https://example.org/spec"]))
        self.assertEqual(mine["receipt"]["role"], "member")
        # Sent by VECTOR's seat or not is the account's, as the configuration has it (docs/lead.md, "Who proposed it").
        self.assertNotIn("from_seat", mine)
        seated = dataclasses.replace(self.bromigos, coordinators=(MEMBER,))
        self.assertIs([d for d in self.store.lead_directions(seated, 0, 500)["directions"] if d["direction_id"] == sent["direction_id"]][0]["from_seat"], True)
        # The lead answers with what it did; the line's session hears it, without the words.
        status, answered = self.lead(f"/v1/directions/{sent['direction_id']}/answer",
                                     {"key": "a1", "text": "Yes: filed it on this line.", "did": {"kind": "ticket", "ref": "ACME-12", "title": "Ship the symbols"}})
        self.assertEqual((status, answered["status"]), (200, "answered"), answered)
        heard = [e for e in self.events(f"line:{LINE}") if e["type"] == "direction.answered"]
        self.assertEqual((heard[-1]["payload"]["by_kind"], heard[-1]["payload"]["did_kind"]), ("vector", "ticket"))
        self.assertNotIn("filed it", json.dumps(heard[-1]))
        # The channel's read: names, never ids.
        status, read = self.read(f"line={LINE}", sub=MEMBER)
        self.assertEqual(status, 200, read)
        item = [i for i in read["items"] if i["id"] == sent["direction_id"]][0]
        self.assertEqual((item["kind"], item["author"]["kind"], item["to"], item["state"]), ("message", "person", {"kind": "ghost", "name": S.ghost_name("builder")},
                                                                                          "answered"))
        self.assertNotIn("sub", json.dumps(item["author"]))
        self.assertEqual(item["answers"][0]["author"], {"kind": "vector", "name": "VECTOR"})
        self.assertEqual(item["answers"][0]["did"]["kind"], "ticket")

    def test_the_named_ghost_answers_through_its_grant_and_no_other_does(self):
        status, sent = self.message(2, {"kind": "company"}, to="builder")
        self.assertEqual(status, 202, sent)
        status, answer = self.grant(f"/v1/ghost/directions/{sent['direction_id']}/answer", {"key": "g1", "text": "On it."}, self.ghost_anchor, "ghost")
        self.assertEqual((status, answer.get("status")), (200, "answered"), answer)
        status, other = self.message(3, {"kind": "company"}, to="designer")
        self.assertEqual(self.grant(f"/v1/ghost/directions/{other['direction_id']}/answer", {"key": "g2", "text": "Mine?"}, self.ghost_anchor, "ghost")[0],
                         403, "only the ghost a message names")
        self.assertEqual(self.grant(f"/v1/ghost/directions/{other['direction_id']}/answer", {"key": "g3", "text": "x"}, self.job_anchor, "job")[0], 400,
                         "a job answers no message")

    def test_posts_by_the_lead_a_ghost_and_a_job_with_pages(self):
        status, posted = self.grant("/v1/ghost/post", {"key": "brief-2026-12-02", "target": {"kind": "company"}, "text": "No call today: the brief.",
                                                       "attachments": [{"kind": "page", "page": self.page}]}, self.job_anchor, "job")
        self.assertEqual((status, posted["status"]), (200, "posted"), posted)
        again = self.grant("/v1/ghost/post", {"key": "brief-2026-12-02", "target": {"kind": "company"}, "text": "No call today: the brief.",
                                              "attachments": [{"kind": "page", "page": self.page}]}, self.job_anchor, "job")
        self.assertEqual(again[1]["status"], "duplicate")
        self.assertEqual(self.grant("/v1/ghost/post", {"key": "brief-2026-12-02", "target": {"kind": "company"}, "text": "Other words"},
                                    self.job_anchor, "job")[0], 409)
        self.assertEqual(self.grant("/v1/ghost/post", {"key": "p2", "target": {"kind": "company"}, "text": "x",
                                                       "attachments": [{"kind": "page", "page": self.owners_page}]}, self.job_anchor, "job")[0], 403,
                         "never an owners' page")
        self.assertEqual(self.grant("/v1/ghost/post", {"key": "p3", "target": {"kind": "line", "line": LINE}, "text": "Merged the fix."},
                                    self.ghost_anchor, "ghost")[0], 200)
        self.assertEqual(self.lead("/v1/posts", {"key": "p4", "target": {"kind": "line", "line": LINE}, "text": "Two tickets filed."})[0], 200)
        posted_events = [e for e in self.events("company:general") if e["type"] == "line.posted"]
        self.assertEqual((posted_events[-1]["payload"]["author_kind"], posted_events[-1]["payload"]["attachments"]), ("job", 1))
        self.assertNotIn("the brief", json.dumps(posted_events[-1]))
        status, general = self.read("company=general")
        post = [i for i in general["items"] if i["id"] == posted["post_id"]][0]
        self.assertEqual(post["author"]["kind"], "job")
        self.assertEqual(post["attachments"], [{"kind": "page", "page_id": self.page, "title": "Overnight", "version": 1}])
        status, line = self.read(f"line={LINE}")
        authors = {i["author"]["kind"]: i["author"]["name"] for i in line["items"] if i["kind"] == "post"}
        self.assertEqual((authors.get("ghost"), authors.get("vector")), (S.ghost_name("builder"), "VECTOR"))

    def test_an_old_post_reads_with_the_new_ghosts_and_no_old_callsign(self):
        """The 2381 posts written before the cast (docs/ghosts.md, "Moving to the
        cast"): stored as written, by an old roster id with old callsigns in its
        words; read, every author, mention and tag is the new ghost."""
        status, posted = self.grant("/v1/ghost/post", {"key": "old-2381", "target": {"kind": "line", "line": LINE}, "text": "x"},
                                    self.ghost_anchor, "ghost")
        self.assertEqual(status, 200, posted)
        old = "@FANDROID I narrowed control#1286 to the parser fix. @Governor Voss approved control#1136, low risk. Revolver Lynx on the shift."
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            conn.execute("UPDATE line_post SET by_id = 'fandroid', text = %s WHERE tenant_id = %s AND id = %s", (old, self.bromigos.id, posted["post_id"]))
        status, line = self.read(f"line={LINE}")
        (post,) = [i for i in line["items"] if i["id"] == posted["post_id"]]
        self.assertEqual(post["author"], {"kind": "ghost", "name": S.ghost_name("builder")})
        self.assertTrue(post["text"].startswith(f"@{S.ghost_name('builder')} I narrowed control#1286"), post["text"])
        with open(os.path.join(os.path.dirname(os.path.dirname(HERE)), "ghosts", "legacy-callsigns.json"), encoding="utf-8") as handle:
            old_names = json.load(handle)["callsigns"]
        shown = json.dumps(line, ensure_ascii=False)
        for name in old_names:
            if " " in name or name.isupper():   # the unmistakable ones; "Sage" or "Lynx" may be a plain word
                self.assertNotIn(name, shown)
        self.assertNotIn("fandroid", shown)
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            kept = conn.execute("SELECT by_id, text FROM line_post WHERE tenant_id = %s AND id = %s", (self.bromigos.id, posted["post_id"])).fetchone()
        self.assertEqual(kept, ("fandroid", old), "the stored history stays as written")

    def test_a_post_with_the_same_words_as_the_authors_last_is_not_posted_again(self):
        first = {"key": "brief-2026-12-03", "target": {"kind": "company"}, "text": "No call today: the brief.", "unless_same": True}
        self.assertEqual(self.grant("/v1/ghost/post", first, self.job_anchor, "job")[1]["status"], "posted")
        same = {**first, "key": "brief-2026-12-04"}
        self.assertEqual(self.grant("/v1/ghost/post", same, self.job_anchor, "job")[1]["status"], "unchanged", "nothing new since its last post")
        changed = {**same, "text": "No call today: one more thing merged."}
        self.assertEqual(self.grant("/v1/ghost/post", changed, self.job_anchor, "job")[1]["status"], "posted")
        self.assertEqual(self.grant("/v1/ghost/post", {**changed, "key": "other", "unless_same": False}, self.job_anchor, "job")[1]["status"], "posted",
                         "without unless_same, the same words post again")

    def jobs(self, posts):
        answer = self.writer.handle("POST", "/v1/job-posts", {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                    "192.0.2.5", json.dumps({"schema": 1, "posts": posts}).encode())
        return answer[0], answer[1]

    def test_the_writers_port_takes_a_whole_ticks_posts_and_the_broker_sends_no_more(self):
        """2026-12-02: the route had no body limit of its own, so the port held
        it to MAX_BODY_BYTES and the first real tick's posts got 413. Its limit
        is the broker relay's own, and a full tick's posts fit it."""
        self.assertEqual(self.writer.body_limit("POST", "/v1/job-posts"), S.MAX_JOB_POSTS_BYTES)
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "broker", "broker.py")) as f:
            text = f.read()
        self.assertIn(f"MAX_JOB_POSTS_BYTES = {S.MAX_JOB_POSTS_BYTES // 1024} * 1024", text, "the broker relays no more than the store takes")
        posts = [{"key": f"job-{n:02d}-20261202-1740", "schedule": "site-keeper", "text": "W" * S.MAX_POST_CHARS,
                  "links": [{"href": "/c/bromigos/s/x", "title": "The digest and the run"}]} for n in range(S.MAX_JOB_POSTS)]
        self.assertLessEqual(len(json.dumps({"schema": 1, "posts": posts}).encode()), S.MAX_JOB_POSTS_BYTES)

    def test_the_tick_posts_each_run_in_the_jobs_channel(self):
        link = {"href": f"/c/bromigos/s/{ids.session_id(self.bromigos.id, 'schedule:site-keeper')}", "title": "The digest and the run"}
        run = {"key": "site-keeper-20261202-1740", "schedule": "site-keeper", "text": "Site keeper: the site shows 8 of 16 as shipped. It filed 2 tickets.",
               "page": True, "links": [link]}
        status, answer = self.jobs([run])
        self.assertEqual((status, answer["results"]), (200, [{"key": run["key"], "result": "posted"}]), answer)
        self.assertEqual(self.jobs([run])[1]["results"][0]["result"], "duplicate", "a run is posted once")
        again = {**run, "key": "site-keeper-20261203-1740"}
        self.assertEqual(self.jobs([again])[1]["results"][0]["result"], "unchanged", "the same words as its last post")
        self.assertEqual(self.jobs([{**again, "links": [{"href": "https://github.com/x/y/issues/1"}]}])[0], 400, "only links into the app")
        status, read = self.read("company=jobs", sub=MEMBER)
        self.assertEqual(status, 200, read)
        item = [i for i in read["items"] if i["kind"] == "post"][0]
        self.assertEqual((item["author"]["kind"], item["text"]), ("job", run["text"]))
        self.assertEqual(item["author"]["name"], "Site keeper", "the job in words, never its id")
        self.assertEqual([a for a in item["attachments"] if a["kind"] == "link"], [{"kind": "link", **link}])
        # Only the relay posts there as a job; a ghost's grant cannot reach this route.
        self.assertEqual(self.grant("/v1/job-posts", {"schema": 1, "posts": [run]}, self.ghost_anchor, "ghost")[0], 403)
        posted = [e for e in self.events("company:jobs") if e["type"] == "line.posted"]
        self.assertEqual(posted[-1]["payload"]["author_kind"], "job")
        self.assertNotIn("shipped", json.dumps(posted[-1]), "never the words in an event")

    def test_who_may_send_and_read(self):
        self.assertEqual(self.message(10, {"kind": "company"}, sub=VIEWER)[0], 403)
        self.assertEqual(self.read("company=general", sub=VIEWER)[0], 403)
        self.assertEqual(self.message(11, {"kind": "line", "line": SECRET_LINE}, sub=MEMBER)[0], 404, "an owners' line is not a member's to post in")
        self.assertEqual(self.read(f"line={SECRET_LINE}", sub=MEMBER)[0], 404)
        self.assertEqual(self.message(12, {"kind": "line", "line": "no-such-line"})[0], 404)
        self.assertEqual(self.message(13, {"kind": "company"}, to="nobody_known")[0], 400)
        self.assertEqual(self.message(14, {"kind": "company"}, links=["http://plain.example"])[0], 400)
        # Without a target it is the owner's word to VECTOR, as before: a member may not.
        status, _ = self.send("POST", "/v1/t/bromigos/direction", {"schema": 1, "key": key(15), "text": "Pause research.",
                                                                   "device": {"id": "d1", "surface": "desktop"}}, sub=MEMBER)
        self.assertEqual(status, 403)

    def test_a_goal_message_goes_to_vector_and_reads_by_goal(self):
        status, sent = self.message(20, {"kind": "goal", "goal": "O3"}, text="Is the stop button measured yet?")
        self.assertEqual(status, 202, sent)
        given = [e for e in self.events("assistant:vector") if e["type"] == "direction.given" and e["payload"]["direction_id"] == sent["direction_id"]]
        self.assertEqual(given[0]["payload"]["target"], {"kind": "goal", "ref": "O3"})
        status, read = self.read("goal=O3")
        self.assertEqual([i["id"] for i in read["items"]], [sent["direction_id"]])

    def test_reactions_by_people_and_agents_grouped_in_names(self):
        status, sent = self.message(40, {"kind": "company"}, text="Ship it \U0001f680\U0001f3fd \U0001f468\u200d\U0001f469\u200d\U0001f467")
        item = {"kind": "message", "id": sent["direction_id"]}
        react = lambda emoji, sub=OWNER, on=True: self.send("POST", "/v1/t/bromigos/reactions", {"schema": 1, "item": item, "emoji": emoji, "on": on,  # noqa: E731
                                                                                                "device": {"id": "d1", "surface": "desktop"}}, sub=sub)
        self.assertEqual(react("1f44d")[1]["status"], "added")
        self.assertEqual(react("1f44d")[1]["status"], "unchanged", "one of a kind per author")
        self.assertEqual(react("1f389")[1]["status"], "added")
        self.assertEqual(react("1f44d", sub=MEMBER)[1]["status"], "added")
        self.assertEqual(react("1f44d", sub=VIEWER)[0], 403)
        self.assertEqual(react("1f4a9")[0], 400, "never outside the set")
        # The lead: one signal per item, never a second.
        self.assertEqual(self.lead("/v1/reactions", {"item": item, "emoji": "1f440"})[1]["status"], "added")
        self.assertEqual(self.lead("/v1/reactions", {"item": item, "emoji": "2705"})[0], 409)
        self.assertEqual(self.lead("/v1/reactions", {"item": item, "emoji": "1f389"})[0], 400, "an agent only signals")
        # A ghost through its grant, on a post; a job may too.
        status, posted = self.lead("/v1/posts", {"key": "r1", "target": {"kind": "company"}, "text": "Merged \U0001f44d\U0001f3fd"})
        self.assertEqual(self.grant("/v1/ghost/reaction", {"item": {"kind": "post", "id": posted["post_id"]}, "emoji": "2705"}, self.ghost_anchor, "ghost")[0], 200)
        self.assertEqual(self.grant("/v1/ghost/reaction", {"item": {"kind": "post", "id": posted["post_id"]}, "emoji": "1f440"}, self.job_anchor, "job")[0], 200)
        # Taken back.
        self.assertEqual(react("1f389", on=False)[1]["status"], "removed")
        status, read = self.read("company=general", sub=MEMBER)
        mine = [i for i in read["items"] if i["id"] == sent["direction_id"]][0]
        self.assertEqual(mine["text"], "Ship it \U0001f680\U0001f3fd \U0001f468\u200d\U0001f469\u200d\U0001f467", "emoji in words, whole")
        groups = {g["code"]: g for g in mine["reactions"]}
        self.assertEqual(set(groups), {"1f44d", "1f440"})
        self.assertEqual((groups["1f44d"]["count"], groups["1f44d"]["emoji"], groups["1f44d"]["mine"]), (2, "\U0001f44d", True))
        self.assertEqual(groups["1f440"]["by"], [{"kind": "vector", "name": "VECTOR"}])
        self.assertNotIn("uid", json.dumps(groups), "names, never account ids")
        post = [i for i in read["items"] if i["id"] == posted["post_id"]][0]
        self.assertEqual(post["text"], "Merged \U0001f44d\U0001f3fd")
        self.assertEqual({g["code"]: [b["kind"] for b in g["by"]] for g in post["reactions"]}, {"2705": ["ghost"], "1f440": ["job"]})
        reacted = [e for e in self.events("company:general") if e["type"] == "line.reacted"]
        self.assertEqual(len(reacted), 7, "an event a change, none for what changed nothing")
        self.assertEqual(reacted[-1]["payload"], {"item_kind": "message", "item_id": sent["direction_id"], "by_kind": "person", "emoji": "1f389", "on": False})

    def test_the_clock_empties_the_words(self):
        status, sent = self.message(30, {"kind": "company"}, links=["https://example.org/x"])
        self.lead(f"/v1/directions/{sent['direction_id']}/answer", {"key": "c1", "text": "Noted."})
        self.lead("/v1/posts", {"key": "c2", "target": {"kind": "company"}, "text": "Old news."})
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            for table in ("direction", "direction_answer", "line_post"):
                conn.execute(f"UPDATE {table} SET created_at = created_at - interval '400 days' WHERE tenant_id = %s", (self.bromigos.id,))
        S.Clock(self.store, self.connect, log=lambda **f: None)._expire_messages(self.bromigos, S.datetime.now(S.timezone.utc))
        with self.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            left = [conn.execute(f"SELECT count(*) FROM {table} WHERE tenant_id = %s AND {column} IS NOT NULL", (self.bromigos.id,)).fetchone()[0]
                    for table, column in (("direction", "text"), ("direction", "links"), ("direction_answer", "text"), ("line_post", "text"))]
        self.assertEqual(left, [0, 0, 0, 0], "every word in a channel is emptied after sensitive_days")


if __name__ == "__main__":
    unittest.main()
