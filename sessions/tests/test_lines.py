"""A line of work has members (docs/sessions.md, "Lines of
work"): an owner sets the lead, the lead adds and removes, the steward keeps
it current with why and Undo, an owners-only line is an owner's. The
database tests need a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import json
from psycopg.types.json import Jsonb  # noqa: E402
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import test_sessions as T  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, OWNER, VIEWER  # noqa: E402

READ = ("openid", "lab:read")
SEND = ("openid", "lab:read", "ghosts:send")
ANSWER = ("openid", "lab:read", "ghosts:send", "ghosts:answer")


class _Lines(T.DatabaseCase):
    def send(self, method, path, body=None, sub=OWNER, scp=ANSWER):
        answer = self.reader.handle(method, path, {"authorization": f"Bearer {KEYS.token(sub=sub, scp=scp)}"}, "192.0.2.4",
                                    json.dumps(body).encode() if body is not None else b"")
        return answer[0], answer[1]

    def steward(self, body):
        answer = self.writer.handle("POST", "/v1/lines/change", {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}",
                                                                 "session-tenant": "bromigos"}, "192.0.2.5", json.dumps(body).encode())
        return answer[0], answer[1]

    def ref(self, sub):
        return S.person_ref(self.config.tenants["bromigos"].id, sub)


class MatchTest(unittest.TestCase):
    def test_an_assignee_is_one_person_or_ghost_when_a_rule_decides_and_none_or_several_when_not(self):
        import lines

        by_name = {"nick": {"sub-n"}, "sam": {"sub-s1", "sub-s2"}}
        record = {"assignees": [{"kind": "person", "name": "Nick"}, {"kind": "person", "name": "Sam"}, {"kind": "person", "name": "Ada"},
                                {"kind": "ghost", "ghost": "kestrel"}, {"kind": "ghost", "ghost": "stranger"}, {"kind": "bot", "name": "ci"}]}
        found = [(w.get("name") or w.get("ghost"), sorted(subs)) for w, subs in lines.assignees_of(record, by_name, {"kestrel"})]
        self.assertEqual(found, [("Nick", ["sub-n"]), ("Sam", ["sub-s1", "sub-s2"]), ("Ada", []), ("kestrel", ["ghost:kestrel"])])


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class LinesTest(_Lines):

    def test_an_owner_sets_the_lead_the_lead_adds_and_removes_and_undo(self):
        line = "/v1/t/bromigos/lines/Billing"
        self.assertEqual(self.send("POST", f"{line}/lead", {"schema": 1, "person_id": self.ref(MEMBER)}, sub=MEMBER)[0], 403, "an owner sets the lead")
        self.assertEqual(self.send("POST", f"{line}/lead", {"schema": 1, "person_id": self.ref(MEMBER)}, scp=SEND)[0], 403, "an interactive sign-in")
        status, led = self.send("POST", f"{line}/lead", {"schema": 1, "person_id": self.ref(MEMBER)})
        self.assertEqual((status, led["role"]), (200, "lead"), led)
        # The lead adds and removes; a viewer cannot.
        status, added = self.send("POST", f"{line}/members", {"schema": 1, "person_id": self.ref(OWNER), "action": "add"}, sub=MEMBER, scp=SEND)
        self.assertEqual(status, 200, added)
        self.assertEqual(self.send("POST", f"{line}/members", {"schema": 1, "person_id": self.ref(OWNER), "action": "add"}, sub=MEMBER, scp=SEND)[0], 409)
        self.assertEqual(self.send("POST", f"{line}/members", {"schema": 1, "person_id": self.ref(VIEWER), "action": "add"}, sub=VIEWER, scp=SEND)[0], 403)
        self.assertEqual(self.send("POST", f"{line}/members", {"schema": 1, "person_id": "prs_" + "0" * 26, "action": "add"}, sub=MEMBER, scp=SEND)[0], 400)
        listed = self.send("GET", "/v1/t/bromigos/lines", sub=VIEWER, scp=READ)[1]["lines"]
        billing = next(x for x in listed if x["line"] == "Billing")
        self.assertEqual([p["role"] for p in billing["people"]], ["lead", "member"], "the lead first")
        self.assertNotIn(MEMBER, json.dumps(listed), "never an account id")
        # Undo: the inverse change, linked; then it cannot be undone again.
        status, undone = self.send("POST", f"{line}/changes/{added['change_id']}/undo", {"schema": 1}, sub=MEMBER, scp=SEND)
        self.assertEqual((status, undone["action"]), (200, "left"), undone)
        self.assertEqual(self.send("POST", f"{line}/changes/{added['change_id']}/undo", {"schema": 1}, sub=MEMBER, scp=SEND)[0], 409)
        history = self.send("GET", f"{line}", sub=MEMBER, scp=READ)[1]["history"]
        self.assertEqual(history[0]["undoes"], added["change_id"])
        self.assertEqual(self.send("GET", "/v1/t/bromigos/lines/Billing", sub=OUTSIDER, scp=READ)[0], 404, "never across companies")

    def test_the_steward_keeps_a_line_current_with_why_never_its_lead_nor_an_owners_line(self):
        self.send("POST", "/v1/t/bromigos/lines/Growth/lead", {"schema": 1, "person_id": self.ref(OWNER)})
        status, added = self.steward({"line": "Growth", "person": self.ref(MEMBER), "action": "add", "why": "has had three Growth tickets this week",
                                      "rule": "given-work"})
        self.assertEqual(status, 200, added)
        self.assertEqual(self.steward({"line": "Growth", "person": self.ref(MEMBER), "action": "add", "why": "", "rule": "given-work"})[0], 400,
                         "the steward says why")
        self.assertEqual(self.steward({"line": "Growth", "person": self.ref(OWNER), "action": "remove", "why": "no work", "rule": "no-work"})[1]["error"]["message"],
                         "the steward never removes a line's lead")
        history = self.send("GET", "/v1/t/bromigos/lines/Growth", scp=READ)[1]["history"]
        self.assertEqual((history[0]["by"], history[0]["why"], history[0]["rule"]), ({"kind": "steward"}, "has had three Growth tickets this week", "given-work"))
        # A person undoes the steward's change from the line's history.
        self.assertEqual(self.send("POST", f"/v1/t/bromigos/lines/Growth/changes/{added['change_id']}/undo", {"schema": 1})[0], 200)
        # An owners-only line: an owner's alone; the steward never adds to it, and members never see it.
        self.send("POST", "/v1/t/bromigos/lines/Board/lead", {"schema": 1, "person_id": self.ref(OWNER)})
        self.assertEqual(self.send("POST", "/v1/t/bromigos/lines/Board/audience", {"schema": 1, "audience": "owners"})[0], 200)
        self.assertEqual(self.steward({"line": "Board", "person": self.ref(MEMBER), "action": "add", "why": "x", "rule": "given-work"})[0], 403)
        self.assertNotIn("Board", [x["line"] for x in self.send("GET", "/v1/t/bromigos/lines", sub=MEMBER, scp=READ)[1]["lines"]])
        self.assertEqual(self.send("GET", "/v1/t/bromigos/lines/Board", sub=MEMBER, scp=READ)[0], 404)
        events = [e for e in self.store.events(self.config.tenants["bromigos"], S.ids.session_id(self.config.tenants["bromigos"].id, "lines:lab"), 0, 500)["events"]
                  if e["type"] == "line.member"]
        self.assertIn("steward", [e["payload"]["by_kind"] for e in events])
        self.assertNotIn(MEMBER, json.dumps([e["payload"] for e in events]))


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class StewardTest(_Lines):
    def test_the_stewards_view_has_each_lines_people_with_since_and_flags(self):
        self.send("POST", "/v1/t/bromigos/lines/Ops/lead", {"schema": 1, "person_id": self.ref(OWNER)})
        answer = self.writer.handle("GET", "/v1/lines", {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}", "session-tenant": "bromigos"},
                                    "192.0.2.5", b"")
        self.assertEqual(answer[0], 200, answer[1])
        ops = next(x for x in answer[1]["lines"] if x["line"] == "Ops")
        self.assertEqual((ops["people"][0]["role"], ops["people"][0]["flagged_at"]), ("lead", None))
        self.assertIn("since", ops["people"][0])
        self.assertIn("unmatched", answer[1])

    def test_ghosts_join_a_line_and_no_work_is_flagged_told_and_removed_only_after_the_notice(self):
        self.send("POST", "/v1/t/bromigos/lines/Media/lead", {"schema": 1, "person_id": self.ref(OWNER)})
        ghost = sorted(self.config.ghost_ids)[0]
        status, joined = self.steward({"line": "Media", "person": ghost, "action": "add", "why": "took a Media ticket", "rule": "given-work"})
        self.assertEqual(status, 200, joined)
        people = self.send("GET", "/v1/t/bromigos/lines/Media", scp=READ)[1]["people"]
        self.assertIn({"person_id": f"ghost:{ghost}", "name": ghost, "kind": "ghost", "role": "member", "me": False}, people)
        self.steward({"line": "Media", "person": self.ref(MEMBER), "action": "add", "why": "assigned a Media ticket", "rule": "given-work"})
        # Removing for no work needs a flag first, told to them and the lead, and the notice days to pass.
        no_work = {"line": "Media", "person": self.ref(MEMBER), "action": "remove", "why": "no work on Media in 60 days", "rule": "no-work"}
        self.assertEqual(self.steward(no_work)[0], 409)
        status, flagged = self.steward({**no_work, "action": "flag"})
        self.assertEqual(status, 200, flagged)
        with self.store.pool.connection() as conn:
            told = [r[0] for r in conn.execute("SELECT sub FROM notice WHERE collapse_key = %s", (f"line-flag:Media:{MEMBER}",)).fetchall()]
        self.assertEqual(sorted(told), sorted([MEMBER, OWNER]), "the person and the line's lead are told")
        self.assertEqual(self.steward(no_work)[0], 409, "not before the notice days have passed")
        with self.store.pool.connection() as conn:
            conn.execute("UPDATE line_member SET flagged_at = now() - interval '8 days' WHERE line = 'Media' AND sub = %s", (MEMBER,))
        status, removed = self.steward(no_work)
        self.assertEqual(status, 200, removed)
        self.assertEqual(self.send("GET", "/v1/t/bromigos/lines/Media", scp=READ)[1]["history"][0]["rule"], "no-work")
        # The lead is never flagged.
        self.assertEqual(self.steward({**no_work, "person": self.ref(OWNER), "action": "flag"})[0], 403)


PIN = "f6fcbb4b-089b-4ac6-9117-922cb0b7cc35"   # a module's id in the tracker, as the tracker sends it


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class OneModuleOneLineTest(_Lines):
    """One module is exactly one line: its key is the module's id, however
    the line was first written (its id, or its name in any case)."""

    def module(self, native, name, project="SBX"):
        import tracker

        tenant = self.config.tenants["bromigos"]
        now = S.datetime.now(S.timezone.utc)
        record = {"module": native, "name": name}
        with self.store.pool.connection() as conn, conn.transaction():
            session_id = self.store.ensure_session(conn, tenant, f"tracker:plane:{project}", "tracker", project, "tracker", now)
            conn.execute("INSERT INTO tracker_entry (tenant_id, tracker, project, what, native_id, session_id, record, digest, pass, seq, updated_at) "
                         "VALUES (%s, 'plane', %s, 'module', %s, %s, %s, %s, 'p1', 1, %s) ON CONFLICT DO NOTHING",
                         (tenant.id, project, native, session_id, Jsonb(record), tracker.digest_of(record), now))

    def steward_view(self):
        answer = self.writer.handle("GET", "/v1/lines", {"authorization": f"Bearer {self.tokens['writer_lead_bromigos']}", "session-tenant": "bromigos"},
                                    "192.0.2.5", b"")
        self.assertEqual(answer[0], 200, answer[1])
        return answer[1]

    def test_a_hand_set_lead_and_a_steward_added_member_land_on_one_line(self):
        self.module(PIN, "Pin check")
        # A person names the module; the steward, from the tracker's items, keys it by id.
        status, led = self.send("POST", "/v1/t/bromigos/lines/Pin%20check/lead", {"schema": 1, "person_id": self.ref(MEMBER)})
        self.assertEqual((status, led["line"], led["name"]), (200, PIN, "Pin check"), led)
        status, added = self.steward({"line": PIN, "person": self.ref(OWNER), "action": "add", "why": "has open work on Pin check", "rule": "given-work"})
        self.assertEqual((status, added["line"]), (200, PIN), added)
        mine = [x for x in self.send("GET", "/v1/t/bromigos/lines", scp=READ)[1]["lines"] if PIN in (x["line"], x["name"]) or x["name"] == "Pin check"]
        self.assertEqual(len(mine), 1, mine)
        self.assertEqual((mine[0]["line"], mine[0]["name"], [p["role"] for p in mine[0]["people"]]), (PIN, "Pin check", ["lead", "member"]))
        # Either form reads the one line; so does the steward's view.
        for written in ("Pin%20check", "pin%20CHECK", PIN, PIN.upper()):
            status, one = self.send("GET", f"/v1/t/bromigos/lines/{written}", scp=READ)
            self.assertEqual((status, one["line"], len(one["history"])), (200, PIN, 2), written)
        view = [x for x in self.steward_view()["lines"] if x["line"] == PIN or x.get("name") == "Pin check"]
        self.assertEqual([(x["line"], x["name"], len(x["people"])) for x in view], [(PIN, "Pin check", 2)])
        # A page shared with the line by its name reaches its people.
        import pages

        with self.store.pool.connection() as conn:
            self.assertEqual(pages.line_people(conn, self.config.tenants["bromigos"], "Pin check"), {MEMBER, OWNER})

    def test_two_modules_with_one_name_are_named_by_id(self):
        self.module("0a1b2c3d-0000-4000-8000-000000000001", "Twice", "AAA")
        self.module("0a1b2c3d-0000-4000-8000-000000000002", "Twice", "BBB")
        status, refused = self.send("POST", "/v1/t/bromigos/lines/Twice/lead", {"schema": 1, "person_id": self.ref(MEMBER)})
        self.assertEqual(status, 409, refused)
        status, led = self.send("POST", "/v1/t/bromigos/lines/0a1b2c3d-0000-4000-8000-000000000002/lead", {"schema": 1, "person_id": self.ref(MEMBER)})
        self.assertEqual((status, led["name"]), (200, "Twice"), led)

    def test_a_line_already_written_by_name_folds_into_its_modules_line(self):
        """What a store before this change left: a person's line under the
        module's name, the steward's under its id. Folded on the next read,
        history and people together, no schema change."""
        import lines

        fold_id = "9c0ffee0-1111-4222-8333-444455556666"
        tenant = self.config.tenants["bromigos"]
        ghost = sorted(self.config.ghost_ids)[0]
        # Both lines, as the old store wrote them: no module in the tracker yet, so no key was resolved.
        self.send("POST", "/v1/t/bromigos/lines/Fold%20me/lead", {"schema": 1, "person_id": self.ref(OWNER)})
        self.send("POST", "/v1/t/bromigos/lines/Fold%20me/members", {"schema": 1, "person_id": self.ref(VIEWER), "action": "add"})
        self.send("POST", "/v1/t/bromigos/lines/Fold%20me/audience", {"schema": 1, "audience": "owners"})
        self.send("POST", f"/v1/t/bromigos/lines/{fold_id}/lead", {"schema": 1, "person_id": self.ref(MEMBER)})   # set later: it stays lead
        for who in (self.ref(VIEWER), ghost):
            self.assertEqual(self.steward({"line": fold_id, "person": who, "action": "add", "why": "has open work", "rule": "given-work"})[0], 200)
        with self.store.pool.connection() as conn:
            conn.execute("UPDATE line_member SET flagged_at = now(), flag_rule = 'no-work' WHERE tenant_id = %s AND line = 'Fold me' AND sub = %s",
                         (tenant.id, VIEWER))
            before = conn.execute("SELECT count(*) FROM line_change WHERE tenant_id = %s AND line IN ('Fold me', %s)", (tenant.id, fold_id)).fetchone()[0]
        # The tracker's sync brings the module: the next read folds.
        self.module(fold_id, "Fold me")
        listed = [x for x in self.send("GET", "/v1/t/bromigos/lines", scp=READ)[1]["lines"] if x["name"] == "Fold me" or x["line"] in ("Fold me", fold_id)]
        self.assertEqual([(x["line"], x["audience"]) for x in listed], [(fold_id, "owners")], "one line, the stricter audience")
        people = {p["person_id"]: p["role"] for p in listed[0]["people"]}
        self.assertEqual(people, {self.ref(MEMBER): "lead", self.ref(OWNER): "member", self.ref(VIEWER): "member", f"ghost:{ghost}": "member"},
                         "the lead set last stays lead; each person once")
        one = self.send("GET", f"/v1/t/bromigos/lines/{fold_id}", scp=READ)[1]
        self.assertEqual((len(one["history"]), one["flagged"]), (before, []), "all the history; flagged only if flagged on both")
        # The viewer joined both lines: the later join changed nothing on the one line, and says so.
        joins = sorted((h["at"], h["repeat"]) for h in one["history"] if h["action"] == "joined" and h["person"]["person_id"] == self.ref(VIEWER))
        self.assertEqual([r for _at, r in joins].count(True), 1, joins)
        self.assertEqual(sum(h["repeat"] for h in one["history"]), 1, "nothing else is a repeat")
        with self.store.pool.connection() as conn, conn.transaction():
            self.assertEqual(lines.fold(conn, tenant.id), [], "nothing left to fold")
            left = conn.execute("SELECT count(*) FROM line_policy WHERE tenant_id = %s AND line = 'Fold me'", (tenant.id,)).fetchone()[0]
        self.assertEqual(left, 0)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class GoalsOnLinesTest(_Lines):
    """The company's goals beside its lines (docs/sessions.md, "Goals"): the
    tick's latest `goals.synced`, each objective with its words, so a channel
    can stand for a goal; [] before any."""

    def synced(self, key, objectives, at="2026-12-02T18:00:00Z"):
        event = {"type": "goals.synced", "session": {"anchor": "goals:company", "kind": "goals", "title": "Goals"},
                 "occurred_at": at, "actor": {"kind": "planner", "id": "tick"}, "source": {"adapter": "goals", "key": key},
                 "class": "index", "payload": {"quarter": "2026-Q4", "status": "draft", "objectives": objectives}}
        status, answer = self.post([event])
        self.assertEqual(status, 200, answer)
        return answer["receipts"][0]

    def goal_rows(self):
        with self.store.pool.connection() as conn:
            return conn.execute("SELECT count(*) FROM event WHERE type = 'goals.synced' AND source_key LIKE 'goals/%%/20261204%%'").fetchone()[0]

    def test_with_every_tick_the_store_keeps_the_newest_goals_without_a_conflict(self):
        """The tick sends goals.md every tick, keyed by its words and the day,
        each at its own time (2026-12-03, exampleco: the second tick's same words
        were refused as `same_key_other_content`)."""
        first = [{"id": "O3", "north_star": "G1", "text": "Every tick sends the goals.", "check": "Daily."}]
        second = [{"id": "O3", "north_star": "G1", "text": "Every tick sends the goals, changed.", "check": "Daily."}]
        a, b = "goals/" + "c" * 24 + "/20261204", "goals/" + "d" * 24 + "/20261204"
        self.assertEqual(self.synced(a, first, "2026-12-04T07:10:00Z")["status"], "appended")
        # The same words at a later tick: unchanged, no new row, and the same tick resent the same.
        for at in ("2026-12-04T07:23:34Z", "2026-12-04T07:35:15Z", "2026-12-04T07:10:00Z"):
            receipt = self.synced(a, first, at)
            self.assertEqual(receipt["status"], "unchanged", receipt)
        self.assertEqual(self.goal_rows(), 1, "no new row every tick")
        # Changed later the same day: a new key and the newest words read.
        self.assertEqual(self.synced(b, second, "2026-12-04T09:00:00Z")["status"], "appended")
        self.assertEqual(self.synced(b, second, "2026-12-04T09:15:00Z")["status"], "unchanged")
        read = self.send("GET", "/v1/t/bromigos/lines", sub=MEMBER, scp=("openid", "lab:read"))[1]
        self.assertEqual([g["text"] for g in read["goals"]], ["Every tick sends the goals, changed."])
        # Changed back to the morning's words, under the morning's key: the newest again, not a conflict.
        receipt = self.synced(a, first, "2026-12-04T11:00:00Z")
        self.assertEqual(receipt["status"], "appended", receipt)
        read = self.send("GET", "/v1/t/bromigos/lines", sub=MEMBER, scp=("openid", "lab:read"))[1]
        self.assertEqual([g["text"] for g in read["goals"]], ["Every tick sends the goals."])
        self.assertEqual(self.synced(a, first, "2026-12-04T11:15:00Z")["status"], "unchanged")
        self.assertEqual(self.goal_rows(), 3)

    def test_the_lines_read_carries_the_goals(self):
        status, read = self.send("GET", "/v1/t/bromigos/lines", sub=MEMBER, scp=("openid", "lab:read"))
        self.assertEqual((status, read["goals"]), (200, []), "none before the tick sends them")
        self.synced("goals/" + "a" * 24 + "/20261202",
                    [{"id": "O1", "north_star": "G1", "text": "The engine runs and improves itself.", "check": "Most merges started on their own."},
                     {"id": "O2", "north_star": "G2", "text": "The Command Center is the landing view.", "check": "Every surface opens on it."}])
        read = self.send("GET", "/v1/t/bromigos/lines", sub=MEMBER, scp=("openid", "lab:read"))[1]
        self.assertEqual([(g["id"], g["text"]) for g in read["goals"]],
                         [("O1", "The engine runs and improves itself."), ("O2", "The Command Center is the landing view.")])
        self.assertEqual(read["goals"][0]["check"], "Most merges started on their own.")
        # A newer file is the one the read gives.
        self.synced("goals/" + "b" * 24 + "/20261203", [{"id": "O1", "north_star": "G1", "text": "The engine improves itself.", "check": "Weekly."}])
        read = self.send("GET", "/v1/t/bromigos/lines", sub=MEMBER, scp=("openid", "lab:read"))[1]
        self.assertEqual([(g["id"], g["text"]) for g in read["goals"]], [("O1", "The engine improves itself.")])

