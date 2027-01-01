"""The ghosts' work in the channels and the cards' edges (docs/sessions.md,
"Work in the channels", "Card edges", "Why it waits"; sessions/channelwork.py,
migration 063): the tick's posts go to the ticket's line (or its tracker
item's module, or General), one thread per ticket, keyed, capped per ticket
an hour with milestones always through; a ghost's work note becomes a post;
the read carries links, to, thread, work and renders; the tick's edges and a
ghost's own; the graph; a card says why it waits. The database tests need a
Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
import os
import sys
import unittest

from psycopg.types.json import Jsonb

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import channelwork  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER, fleet_event  # noqa: E402

READ = ("openid", "lab:read")
LINE = "6f1c2a9e-8b7d-4c5f-9e3a-2b1c0d9e8f7a"
ITEM_LINE = "1b2c3d4e-5f60-4a7b-8c9d-0e1f2a3b4c5d"
ITEM = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
GHOSTS = {"builder", "designer", "dynamo"}


def work(key, kind="step", text="Pushed a fix.", thread="app#7", by="builder", **more):
    post = {"key": key, "by": {"kind": "ghost", "ghost": by} if by != "vector" else {"kind": "vector"}, "kind": kind, "thread": thread, "text": text}
    post.update(more)
    return post


class Checks(unittest.TestCase):
    def test_the_shape_of_a_work_post(self):
        good = work("w1", line=LINE, to={"kind": "ghost", "ghost": "designer"}, links=[{"kind": "pr", "href": "https://github.com/o/app/pull/9"}],
                    renders=[{"key": "bromigos/9-1/after.png", "state": "after", "caption": "The page after"}],
                    ticket={"repo": "app", "issue": 7, "title": "Fix the parser"}, pr={"number": 9}, anchor="github:42#7",
                    diff={"files": 6, "added": 120, "removed": 14})
        out = channelwork.check_work_posts({"schema": 1, "posts": [good]}, GHOSTS, S._words)
        self.assertEqual((out[0]["to"], out[0]["renders"][0]["state"], out[0]["diff"]["added"]), ({"kind": "ghost", "ghost": "designer"}, "after", 120))
        for bad in (work("w1", kind="gossip"), work("w1", by="nobody"), work("W1"), work("w1", thread="no thread"),
                    work("w1", links=[{"kind": "pr", "href": "http://x.example/1"}]), work("w1", links=[{"kind": "elsewhere", "href": "https://e.org"}]),
                    work("w1", renders=[{"key": "../etc/passwd"}]), work("w1", to={"kind": "ghost", "ghost": "nobody"}),
                    work("w1", diff={"files": 1}), {**work("w1"), "extra": 1}):
            self.assertIsNone(channelwork.check_work_posts({"schema": 1, "posts": [bad]}, GHOSTS, S._words), bad)
        self.assertIsNone(channelwork.check_work_posts({"schema": 1, "posts": [work(f"k{n}") for n in range(channelwork.MAX_POSTS + 1)]},
                                                       GHOSTS, S._words))

    def test_a_forge_link_is_only_for_its_audience(self):
        # The lab forge is reached from the lab only (business.yml `sessions.forge.readers`).
        forge = {"kind": "forge", "href": "https://forge.example.com/o-work/app/src/branch/agent/issue-7", "title": "agent/issue-7", "audience": "owners"}
        commit = {"kind": "commit", "href": "https://github.com/o/app/commit/" + "e" * 40, "title": "eeeeeee"}
        out = channelwork.check_work_posts({"schema": 1, "posts": [work("w1", links=[forge, commit])]}, GHOSTS, S._words)
        self.assertEqual(out[0]["links"][0]["audience"], "owners")
        self.assertIsNone(channelwork.check_work_posts({"schema": 1, "posts": [work("w1", links=[{**forge, "audience": "everyone"}])]}, GHOSTS, S._words))
        rows = [forge, commit, {**forge, "href": forge["href"] + "x", "audience": "members"}]
        shown = lambda role: channelwork.read_extra("acme", rows, {}, "step", "app#7", None, None, None, "p1", role)["links"]  # noqa: E731
        self.assertEqual(shown("owner"), [forge["href"], commit["href"], forge["href"] + "x"])
        self.assertEqual(shown("member"), [commit["href"], forge["href"] + "x"], "an owners' link never reaches a member")
        self.assertEqual(shown(None), [commit["href"]])

    def test_the_shape_of_edges(self):
        edges = {"schema": 1, "complete": ["github:42#7"], "edges": [
            {"anchor": "github:42#7", "kind": "waits_on", "to": {"kind": "ticket", "ref": "app#8", "anchor": "github:42#8"}, "source": "issue"}]}
        self.assertEqual(channelwork.check_edges(edges, S._words)["edges"][0]["to"]["ref"], "app#8")
        self.assertIsNone(channelwork.check_edges({**edges, "edges": [{**edges["edges"][0], "kind": "likes"}]}, S._words))
        self.assertIsNone(channelwork.check_edges({**edges, "edges": [{**edges["edges"][0], "source": "rumour"}]}, S._words))
        self.assertEqual(channelwork.check_ghost_edge({"kind": "waits_on", "to": {"kind": "ticket", "ref": "app#8"}, "why": "needs its API"},
                                                      S._words)["kind"], "waits_on")
        for bad in ({"kind": "part_of", "to": {"kind": "ticket", "ref": "app#8"}, "why": "x"},
                    {"kind": "waits_on", "to": {"kind": "page", "ref": "pg_x"}, "why": "x"},
                    {"kind": "waits_on", "to": {"kind": "ticket", "ref": "app#8"}},
                    {"kind": "waits_on", "to": {"kind": "ticket", "ref": "app#8", "anchor": "github:42#8"}, "why": "x"}):
            self.assertIsNone(channelwork.check_ghost_edge(bad, S._words), bad)


class HeldTest(unittest.TestCase):
    """What the hourly cap held, in the ticket's next post."""

    def test_each_held_post_is_a_line_with_its_links_and_nothing_is_cut_without_saying_so(self):
        link = {"kind": "commit", "href": "https://github.com/a/b/commit/1", "title": "1"}
        self.assertEqual(channelwork.with_held("Merged.", [], []), ("Merged.", [], 0))
        text, links, said = channelwork.with_held("Merged.", [link], [("Pushed\nabc.", [link, dict(link, href="https://github.com/a/b/commit/2")])])
        self.assertEqual(text, "Merged.\n\nBefore this:\n- Pushed abc.")
        self.assertEqual(([found["href"][-1] for found in links], said), (["1", "2"], 1))
        text, links, said = channelwork.with_held("Merged.", [], [("x" * 500, [dict(link, href=f"https://github.com/a/b/commit/{n}")]) for n in range(40)])
        self.assertLessEqual(len(text), channelwork.MAX_TEXT)
        self.assertEqual((text.count("\n- x"), int(text.rsplit("and ", 1)[1].split()[0])), (said, 40 - said), "every one is said, or waits and is counted")
        self.assertEqual(len(links), channelwork.MAX_LINKS)
        full = "y" * channelwork.MAX_TEXT
        self.assertEqual(channelwork.with_held(full, [], [("Pushed.", [])]), (full, [], 0))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class WorkPostsTest(T.DatabaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.bromigos = cls.config.tenants["bromigos"]
        now = S.datetime.now(S.timezone.utc)
        import tracker

        with cls.store.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, cls.bromigos.id)
            session_id = cls.store.ensure_session(conn, cls.bromigos, "tracker:plane:SBX", "tracker", "SBX", "tracker", now)
            for native, name in ((LINE, "Desktop app"), (ITEM_LINE, "Website")):
                record = {"module": native, "name": name}
                conn.execute("INSERT INTO tracker_entry (tenant_id, tracker, project, what, native_id, session_id, record, digest, pass, seq, updated_at) "
                             "VALUES (%s, 'plane', 'SBX', 'module', %s, %s, %s, %s, 'p1', 1, %s)",
                             (cls.bromigos.id, native, session_id, Jsonb(record), tracker.digest_of(record), now))
            record = {"item": ITEM, "modules": [ITEM_LINE], "title": "Site copy"}
            conn.execute("INSERT INTO tracker_entry (tenant_id, tracker, project, what, native_id, session_id, record, digest, pass, seq, updated_at) "
                         "VALUES (%s, 'plane', 'SBX', 'item', %s, %s, %s, %s, 'p1', 1, %s)",
                         (cls.bromigos.id, ITEM, session_id, Jsonb(record), tracker.digest_of(record), now))
        for n in (7, 8, 9):
            status, answer = cls.post(cls, [fleet_event(key=f"{n}/1", anchor=f"github:42#{n}",
                                                        session={"anchor": f"github:42#{n}", "kind": "fleet_task", "title": f"Ticket {n}",
                                                                 "display": f"bromigos-org/app#{n}", "url": f"https://github.com/bromigos-org/app/issues/{n}"}),
                                            fleet_event(type_="ghost.assigned", key=f"{n}/2", anchor=f"github:42#{n}",
                                                        payload={"repo": "app", "issue": n, "id": "builder", "roster": "public", "assigned_by": "rotation",
                                                                 "identity_version": "a" * 40})])
            assert status == 200 and all(r["status"] == "appended" for r in answer["receipts"]), answer
        # A render the run stored.
        status, answer = cls.post(cls, [fleet_event(type_="artifact.recorded", key="7/3", anchor="github:42#7", **{"class": "work"},
                                                    payload={"repo": "app", "issue": 7, "bucket": "agent-media", "key": "bromigos/555-1/after.png",
                                                             "name": "after.png", "kind": "render", "bytes": 1200, "sha256": "b" * 64, "state": "after"})])
        cls.render_ok = status == 200 and answer["receipts"][0]["status"] == "appended"

    def titled(self, *numbers):
        """Each ticket by its own title: every event carries one, and the other tests' events say the default."""
        for n in numbers:
            session = {"anchor": f"github:42#{n}", "kind": "fleet_task", "title": f"Ticket {n}", "display": f"bromigos-org/app#{n}",
                       "url": f"https://github.com/bromigos-org/app/issues/{n}"}
            answer = self.post([fleet_event(key=f"{n}/{9000 + sum(map(ord, self.id())) % 900}", anchor=f"github:42#{n}", session=session)])[1]
            self.assertEqual(answer["receipts"][0]["status"], "appended", answer)

    def relay(self, path, body):
        answer = self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "bromigos"},
                                    "192.0.2.5", json.dumps(body).encode())
        return answer[0], answer[1]

    def posts(self, *posts):
        return self.relay("/v1/work-posts", {"schema": 1, "posts": list(posts)})

    def grant(self, path, body, anchor="github:42#7", as_="ghost"):
        answer = self.writer.handle("POST", path, {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos",
                                                   "session-anchor": anchor, "session-run": "77.1", "session-as": as_}, "192.0.2.5",
                                    json.dumps(body).encode())
        return answer[0], answer[1]

    def read(self, query, sub=OWNER):
        answer = self.reader.handle("GET", f"/v1/t/bromigos/directions?{query}", {"authorization": f"Bearer {KEYS.token(sub=sub, scp=READ)}"},
                                    "192.0.2.4", b"")
        return answer[0], answer[1]

    def get(self, path, sub=OWNER):
        answer = self.reader.handle("GET", path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=READ)}"}, "192.0.2.4", b"")
        return answer[0], answer[1]

    def test_a_tickets_posts_go_to_its_line_in_one_thread_with_links_and_to(self):
        status, answer = self.posts(
            work("t7-started", kind="started", text="Starting on app#7: Fix the parser.", line=LINE, anchor="github:42#7",
                 ticket={"repo": "app", "issue": 7, "title": "Fix the parser", "url": "https://github.com/bromigos-org/app/issues/7"},
                 links=[{"kind": "ticket", "href": "https://github.com/bromigos-org/app/issues/7", "title": "app#7"}]),
            work("t7-review", kind="review", by="designer", text="@Builder · Max two findings: the empty case, the docs.", line=LINE,
                 to={"kind": "ghost", "ghost": "builder"}, anchor="github:42#7"),
            work("t7-pr", kind="pr", text="Opened PR #9.", line=LINE, anchor="github:42#7", pr={"number": 9, "url": "https://github.com/bromigos-org/app/pull/9"},
                 diff={"files": 6, "added": 120, "removed": 14}, renders=[{"key": "bromigos/555-1/after.png", "state": "after", "caption": "After"}]))
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["result"] for r in answer["results"]], ["posted"] * 3)
        self.assertEqual(self.posts(work("t7-started", kind="started", text="Other words this time.", line=LINE))[1]["results"][0]["result"],
                         "duplicate", "a key posts once, whatever its words")
        # The line the desktop shows the ticket's work under: its session's repository (brodec chat.rs `line_of`).
        status, read = self.read("line=repo:app", sub=MEMBER)
        self.assertEqual(status, 200, read)
        items = {i["work"]["kind"]: i for i in read["items"] if i.get("work") and i["work"]["thread"] == "app#7"}
        root = items["started"]
        self.assertIsNone(root["reply_to"])
        self.assertEqual(root["thread"], {"key": "app#7", "root": root["id"]})
        self.assertEqual((items["review"]["reply_to"], items["pr"]["reply_to"]), (root["id"], root["id"]), "one thread per ticket")
        self.assertEqual(items["review"]["author"], {"kind": "ghost", "name": S.ghost_name("designer")})
        self.assertEqual(items["review"]["to"], {"kind": "ghost", "name": S.ghost_name("builder")})
        self.assertEqual(root["links"], ["https://github.com/bromigos-org/app/issues/7"], "https links as strings, as a message has them")
        self.assertIn({"kind": "session", "href": f"/c/bromigos/s/{ids.session_id(self.bromigos.id, 'github:42#7')}", "title": "The work's thread"},
                      root["work"]["links"])
        self.assertIsInstance(root["work"]["session"]["short_id"], int)
        self.assertEqual(items["pr"]["work"]["diff_summary"], {"files": 6, "added": 120, "removed": 14})
        self.assertTrue(self.render_ok, "the run's render was recorded")
        render = items["pr"]["work"]["renders"][0]
        self.assertEqual((render["kind"], render["state"], render["caption"]), ("render", "after", "After"))
        self.assertEqual(render["url"], f"/v1/t/bromigos/renders/{render['artifact_id']}")
        self.assertEqual(self.get(f"/v1/t/bromigos/renders/{render['artifact_id']}", sub=VIEWER)[0], 404, "a viewer reads no render")
        posted = [e for e in self.store.events(self.bromigos, ids.session_id(self.bromigos.id, "line:repo:app"), 0, 500)["events"]
                  if e["type"] == "line.posted"]
        self.assertNotIn("findings", json.dumps(posted), "never the words in an event")

    def test_the_line_from_the_tracker_item_else_general(self):
        status, answer = self.posts(work("t8-started", kind="started", thread="app#8", item=ITEM, text="Starting on app#8."),
                                    work("t11-started", kind="started", thread="app#11", text="Starting on app#11.", line="no-such-line"))
        self.assertEqual(status, 200, answer)
        site = self.read(f"line={ITEM_LINE}")[1]
        self.assertEqual([i["work"]["thread"] for i in site["items"] if i.get("work")], ["app#8"])
        general = self.read("company=general")[1]
        self.assertIn("app#11", [i["work"]["thread"] for i in general["items"] if i.get("work")])
        # A later post of the same ticket with no line goes where its thread is.
        self.posts(work("t8-step", thread="app#8", text="Pushed abc1234."))
        site = self.read(f"line={ITEM_LINE}")[1]
        self.assertEqual(len([i for i in site["items"] if i.get("work")]), 2)

    def test_the_hourly_cap_keeps_a_channel_readable_and_milestones_still_go(self):
        steps = [work(f"cap-{n}", thread="app#10", text=f"Step {n}.", line=LINE) for n in range(channelwork.CAP_PER_HOUR + 2)]
        results = [r["result"] for r in self.posts(*steps)[1]["results"]]
        self.assertEqual(results.count("posted"), channelwork.CAP_PER_HOUR)
        self.assertEqual(results.count("capped"), 2)
        self.assertEqual(self.posts(work("cap-merged", kind="merged", thread="app#10", text="Merged.", line=LINE))[1]["results"][0]["result"], "posted")
        self.assertEqual(self.posts(work("cap-6", thread="app#10", text="Step 6 again.", line=LINE))[1]["results"][0]["result"], "duplicate",
                         "a held post is not posted again by itself")
        read = self.read(f"line={LINE}")[1]
        mine = [i for i in read["items"] if (i.get("work") or {}).get("thread") == "app#10"]
        self.assertEqual(len(mine), channelwork.CAP_PER_HOUR + 1)
        merged = next(i for i in mine if i["text"].startswith("Merged."))
        self.assertEqual(merged["text"], "Merged.\n\nBefore this:\n- Step 6.\n- Step 7.", "what was held is said in the next post, in one message")
        self.posts(work("cap-closed", kind="closed", thread="app#10", text="Closed.", line=LINE))
        read = self.read(f"line={LINE}")[1]
        self.assertEqual([i["text"] for i in read["items"] if i["text"].startswith("Closed.")], ["Closed."], "and only once")

    def test_a_ghosts_work_note_becomes_a_post_in_its_thread(self):
        self.posts(work("t9-plan", kind="plan", thread="app#9", text="My plan: handle the empty case.", line=LINE, anchor="github:42#9"))
        report = {"type": "ghost.report", "session": {"anchor": "github:42#9", "kind": "fleet_task"},
                  "occurred_at": S.iso(S.datetime.now(S.timezone.utc).replace(microsecond=0)), "actor": {"kind": "ghost", "id": "run-77.1"},
                  "source": {"adapter": "ghost", "key": "run/77.1/note-1"}, "class": "work", "payload": {"text": "The parser test passes now.", "run_id": 77}}
        status, answer = self.writer.handle("POST", "/v1/append", {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}",
                                                                    "session-tenant": "bromigos", "session-anchor": "github:42#9"}, "192.0.2.5",
                                            json.dumps({"schema": 1, "events": [report]}).encode())[:2]
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        read = self.read("line=repo:app")[1]
        notes = [i for i in read["items"] if (i.get("work") or {}).get("kind") == "note"]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["text"], "Work note: The parser test passes now.")
        self.assertEqual(notes[0]["author"]["name"], S.ghost_name("builder"))
        self.assertIsNotNone(notes[0]["reply_to"])

    def test_a_ghosts_message_to_another_ghosts_work_is_posted_in_that_thread(self):
        # The owner, 2026-12-16: the ghosts posted but never talked to each other where he reads.
        self.titled(7, 8)
        self.posts(work("t8-plan", kind="plan", thread="app#8", text="My plan: the copy.", line=LINE, anchor="github:42#8"))
        sender = {"party": ids.session_id(self.bromigos.id, "github:42#7"), "session_id": ids.session_id(self.bromigos.id, "github:42#7"),
                  "actor": {"kind": "ghost", "id": "builder"}, "kind": "ghost"}
        status, sent = self.store.send_message(self.bromigos, sender, "bromigos-org/app#8", {"key": "ask-1", "kind": "note", "text": "Does your copy keep the old link?",
                                                                               "reply_to": None, "refs": [], "expires_in": None})
        self.assertEqual(status, 200, sent)
        read = self.read("line=repo:app")[1]
        said = [i for i in read["items"] if (i.get("work") or {}).get("kind") == "message"]
        self.assertEqual(len(said), 1, read)
        self.assertEqual(said[0]["thread"]["key"], "app#8", "in the receiver's ticket thread")
        self.assertEqual(said[0]["author"]["name"], S.ghost_name("builder"))
        self.assertEqual(said[0]["text"], "Max, on Ticket 7, tells Max, on Ticket 8: Does your copy keep the old link?",
                         "the same ghost on both: each by its work's title, never a number")
        links = {l["title"]: l["href"] for l in said[0]["work"]["links"] if l["kind"] == "ticket"}
        self.assertEqual(links, {f"Ticket {n}": f"https://github.com/bromigos-org/app/issues/{n}" for n in (7, 8)}, "a link by the words it stands behind")
        self.assertIsNotNone(said[0]["reply_to"])
        again = self.store.send_message(self.bromigos, sender, "bromigos-org/app#8", {"key": "ask-1", "kind": "note", "text": "Does your copy keep the old link?",
                                                                         "reply_to": None, "refs": [], "expires_in": None})
        self.assertEqual(again[1]["status"], "duplicate")
        self.assertEqual(len([i for i in self.read("line=repo:app")[1]["items"] if (i.get("work") or {}).get("kind") == "message"]), 1, "posted once")

    def test_a_ghosts_question_to_work_no_ghost_is_on_is_seen_too(self):
        # 2026-12-17: two ghosts asked a ticket split into parts, which no ghost works on; the questions showed nowhere.
        self.titled(7)
        anchor = "github:42#13"
        status, answer = self.post([fleet_event(key="13/1", anchor=anchor, session={"anchor": anchor, "kind": "fleet_task", "title": "Ticket 13",
                                                                                    "display": "bromigos-org/app#13",
                                                                                    "url": "https://github.com/bromigos-org/app/issues/13"})])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        asker = ids.session_id(self.bromigos.id, "github:42#7")
        sender = {"party": asker, "session_id": asker, "actor": {"kind": "ghost", "id": "builder"}, "kind": "ghost"}
        status, sent = self.store.send_message(self.bromigos, sender, "bromigos-org/app#13", {"key": "ask-13", "kind": "ask", "text": "Which part owns the summary?",
                                                                                "reply_to": None, "refs": [], "expires_in": None})
        self.assertEqual(status, 200, sent)
        (said,) = [i for i in self.read("line=repo:app")[1]["items"] if i.get("work") and i["work"]["thread"] == "app#13"]
        self.assertEqual(said["work"]["kind"], "message")
        self.assertEqual(said["text"], "Which part owns the summary? (from Ticket 7; no ghost is on Ticket 13 now: VECTOR answers here)")
        self.assertEqual(said["author"]["name"], S.ghost_name("builder"))
        self.assertEqual(said["to"]["kind"], "vector", "no ghost is on it, so the lead has it")
        # A session no ghost is on never writes a post itself.
        self.assertIsNone(channelwork.session_author(self.store, self.bromigos, ids.session_id(self.bromigos.id, anchor)))

    def test_a_channel_message_that_names_a_ghost_reaches_its_work(self):
        status, given = self.store.give_direction(self.bromigos, OWNER, "owner",
                                                  {"key": "a1" * 16, "text": "Max, keep the old link working on app#9 please.",
                                                   "target": {"kind": "line", "ref": "repo:app"}, "to": "builder",
                                                   "links": ["https://github.com/bromigos-org/app/issues/9"]}, "desktop")
        self.assertEqual(status, 202, given)
        notes = self.store.ghost_inbox(self.bromigos, ids.session_id(self.bromigos.id, "github:42#9"), 0)["notes"]
        mine = [n for n in notes if given["direction_id"] in json.dumps(n)]
        self.assertEqual(len(mine), 1, notes)
        self.assertIn("channel_answer", json.dumps(mine[0]))
        self.assertIn("keep the old link working", json.dumps(mine[0]))
        status, named = self.store.give_direction(self.bromigos, OWNER, "owner",
                                                  {"key": "b2" * 16, "text": "On bromigos-org/app#8: is the copy final?",
                                                   "target": {"kind": "line", "ref": "repo:app"}, "to": "builder"}, "desktop")
        self.assertEqual(status, 202, named)
        notes = self.store.ghost_inbox(self.bromigos, ids.session_id(self.bromigos.id, "github:42#8"), 0)["notes"]
        self.assertEqual(len([n for n in notes if named["direction_id"] in json.dumps(n)]), 1, "the ticket the words name")

    def test_the_desktops_line_keys(self):
        """The desktop names a module's line `module:<id>` and a repository's
        `repo:<name>` (brodec chat.rs): the store reads both."""
        self.posts(work("keys-1", thread="app#12", text="On the module's line.", line=LINE))
        self.assertIn("On the module's line.", [i["text"] for i in self.read(f"line=module:{LINE}")[1]["items"]])
        self.assertEqual(self.read("line=repo:app")[0], 200)
        self.assertEqual(self.read("line=repo:../x")[0], 400)

    def test_a_consult_from_a_runs_grant_and_the_prs_diff(self):
        """The broker's consult post names only the run's session (`by:
        session`): the store finds its ghost and its ticket's thread. A post
        with its pull request carries that PR's diff size and the `pr.opened`
        event the desktop reads the diff by."""
        status, answer = self.posts({"key": "consult-1", "by": {"kind": "session"}, "kind": "consult", "anchor": "github:42#8",
                                     "text": "Asked the design judge's model (m): does it read? Answer: yes."})
        self.assertEqual(answer["results"][0]["result"], "posted", answer)
        read = self.read("line=repo:app")[1]
        (consult,) = [i for i in read["items"] if (i.get("work") or {}).get("kind") == "consult"]
        self.assertEqual((consult["author"]["name"], consult["thread"]["key"]), (S.ghost_name("builder"), "app#8"))
        self.assertEqual(self.posts({"key": "consult-2", "by": {"kind": "session"}, "kind": "consult", "anchor": "github:42#404",
                                     "text": "x"})[1]["results"][0]["result"], "no_session")
        self.assertEqual(self.posts({"key": "c3", "by": {"kind": "session"}, "kind": "consult", "text": "x"})[0], 400, "a session's post names it")
        opened = fleet_event(type_="pr.opened", key="pr/42/31/opened", anchor="github:42#8", source={"adapter": "gh-pr", "key": "pr/42/31/opened"},
                             payload={"repo": "app", "issue": 8, "pr": 31, "display": "bromigos-org/app#31",
                                      "diff_summary": {"totals": {"files": 6, "added": 120, "removed": 14}, "truncated": False, "files": []}})
        self.assertEqual(self.post([opened])[1]["receipts"][0]["status"], "appended")
        self.posts(work("t8-pr", kind="pr", thread="app#8", text="Opened PR #31.", anchor="github:42#8", pr={"number": 31}))
        read = self.read("line=repo:app")[1]
        (pr,) = [i for i in read["items"] if i["text"] == "Opened PR #31."]
        self.assertEqual({k: pr["work"]["diff_summary"][k] for k in ("files", "added", "removed")}, {"files": 6, "added": 120, "removed": 14})
        self.assertGreater(pr["work"]["diff_summary"]["seq"], 1)

    def test_only_the_relay_posts_work_and_viewers_read_nothing(self):
        self.assertEqual(self.grant("/v1/work-posts", {"schema": 1, "posts": [work("g1")]})[0], 403)
        self.assertEqual(self.posts({"key": "x"})[0], 400)
        self.assertEqual(self.read("company=general", sub=VIEWER)[0], 403)

    def test_edges_from_the_tick_and_a_ghost_on_the_card_and_the_graph(self):
        status, answer = self.relay("/v1/edges", {"schema": 1, "complete": ["github:42#7"], "edges": [
            {"anchor": "github:42#7", "kind": "waits_on", "to": {"kind": "ticket", "ref": "app#8", "anchor": "github:42#8", "title": "Ticket 8"},
             "why": "Waits on: app#8", "source": "issue"},
            {"anchor": "github:42#7", "kind": "origin", "to": {"kind": "call", "ref": "meeting/2026-12-02/L0042"}, "source": "call"},
            {"anchor": "github:42#404", "kind": "waits_on", "to": {"kind": "ticket", "ref": "app#8"}, "source": "issue"}]})
        self.assertEqual(status, 200, answer)
        self.assertEqual([r["result"] for r in answer["results"]], ["kept", "kept", "no_session"])
        # A ghost finds one more on its own card.
        status, added = self.grant("/v1/ghost/edge", {"kind": "waits_on", "to": {"kind": "ticket", "ref": "app#9"}, "why": "It needs the new parser API."})
        self.assertEqual((status, added["status"]), (200, "added"), added)
        status, mine = self.grant("/v1/ghost/edges", {})
        self.assertEqual({(e["kind"], e["to"]["ref"]) for e in mine["edges"]}, {("waits_on", "app#8"), ("origin", "meeting/2026-12-02/L0042"),
                                                                               ("waits_on", "app#9")})
        self.assertEqual(self.grant("/v1/ghost/edge", {"kind": "waits_on", "to": {"kind": "ticket", "ref": "app#9"}, "why": "x"}, as_="job")[0], 403)
        # The other end reads the inverse; a session row carries its edges.
        status, eight = self.get(f"/v1/t/bromigos/sessions/{ids.session_id(self.bromigos.id, 'github:42#8')}")
        self.assertEqual(status, 200, eight)
        self.assertEqual([e["kind"] for e in eight["edges"]], ["blocks"])
        self.assertTrue(eight["edges"][0]["to"]["title"] and eight["edges"][0]["to"]["short_id"], "the other card by its number and title")
        status, listed = self.get("/v1/t/bromigos/sessions?kind=fleet_task")
        seven = [r for r in listed["sessions"] if r["session_id"] == ids.session_id(self.bromigos.id, "github:42#7")][0]
        self.assertEqual(seven["edges"][0]["kind"], "waits_on")
        # The next pass no longer names the call: the tick's edge goes, the ghost's stays.
        self.relay("/v1/edges", {"schema": 1, "complete": ["github:42#7"], "edges": [
            {"anchor": "github:42#7", "kind": "waits_on", "to": {"kind": "ticket", "ref": "app#8", "anchor": "github:42#8"}, "source": "issue"}]})
        status, graph = self.get("/v1/t/bromigos/graph")
        self.assertEqual(status, 200, graph)
        self.assertEqual({(e["kind"], e["to"]["ref"]) for e in graph["edges"] if e["kind"] == "waits_on"}, {("waits_on", "app#8"), ("waits_on", "app#9")})
        nodes = {n["short_id"]: n for n in graph["nodes"]}
        self.assertTrue(all(n["title"] for n in nodes.values()))
        self.assertNotIn("github:42", json.dumps(graph), "never an anchor on screen")

    def test_a_ladder_hand_off_puts_a_new_ghost_on_the_card(self):
        """Decided 2026-12-02: another model family is another ghost. The
        session's ghost changes only by a hand-off; the card shows whom it was
        handed off from; the old ghost's posts stay its own."""
        self.posts(work("t9-before", kind="step", thread="app#9", text="Pushed abc1234.", line=LINE))
        handoff = fleet_event(type_="ghost.assigned", key="9/5", anchor="github:42#9",
                              payload={"repo": "app", "issue": 9, "id": "designer", "roster": "public", "assigned_by": "handoff",
                                       "identity_version": "a" * 40, "from": "builder"})
        self.assertEqual(self.post([handoff])[1]["receipts"][0]["status"], "appended")
        status, nine = self.get(f"/v1/t/bromigos/sessions/{ids.session_id(self.bromigos.id, 'github:42#9')}")
        self.assertEqual(nine["ghost"]["id"], "designer")
        self.assertIn(("handed_off_from", "ghost", "builder", S.ghost_name("builder")),
                      [(e["kind"], e["to"]["kind"], e["to"]["ref"], e["to"]["title"]) for e in nine["edges"]])
        again = fleet_event(type_="ghost.assigned", key="9/6", anchor="github:42#9",
                            payload={"repo": "app", "issue": 9, "id": "gatekeeper", "roster": "public", "assigned_by": "rotation", "identity_version": "a" * 40})
        self.assertEqual(self.post([again])[1]["receipts"][0]["status"], "kept", "only a hand-off changes the ghost")
        read = self.read(f"line={LINE}")[1]
        before = [i for i in read["items"] if (i.get("work") or {}).get("thread") == "app#9" and i["text"] == "Pushed abc1234."]
        self.assertEqual(before[0]["author"]["name"], S.ghost_name("builder"), "the old ghost's posts stay its own")

    def test_a_card_says_why_it_waits(self):
        held = {"class": "queued-slots", "words": "at the work-slot limit", "who": "system"}
        sid = ids.session_id(self.bromigos.id, "github:42#7")
        event = fleet_event(type_="state.changed", anchor="github:42#7", source={"adapter": "feed", "key": f"state/{sid}/{'a' * 64}"},
                            actor={"kind": "system", "id": "tick"},
                            payload={"repo": "app", "issue": 7, "lane": "waiting", "phrase": "Queued", "plain": "Queued: it starts as soon as a ghost is free.",
                                     "waiting_on": "free_slot", "held": held})
        status, answer = self.post([event])
        self.assertEqual(answer["receipts"][0]["status"], "appended", answer)
        status, seven = self.get(f"/v1/t/bromigos/sessions/{ids.session_id(self.bromigos.id, 'github:42#7')}")
        self.assertEqual(seven["snapshot"]["held"], held)
        # The question it asks (docs/sessions.md, "The question a card asks"), and its group in the list.
        self.assertEqual({k: seven["held"][k] for k in ("class", "who", "kind", "question", "recommendation", "expires_at", "known")},
                         {"class": "queued-slots", "who": "system", "kind": "report", "question": "When is a work slot free?",
                          "recommendation": "Nothing to do: it starts when a ghost is free", "expires_at": None, "known": True})
        listed = self.get("/v1/t/bromigos/sessions?lane=waiting")[1]
        self.assertIn((seven["held"]["group"], "report", 1, [seven["session_id"]]),
                      [(g["group"], g["kind"], g["count"], g["session_ids"]) for g in listed["held_groups"]])
        bad =fleet_event(type_="state.changed", anchor="github:42#7", source={"adapter": "feed", "key": f"state/{sid}/{'b' * 64}"},
                          actor={"kind": "system", "id": "tick"}, payload={"repo": "app", "issue": 7, "lane": "waiting", "held": {"class": "bored"}})
        self.assertEqual(self.post([bad])[1]["receipts"][0]["status"], "refused")


if __name__ == "__main__":
    unittest.main()
