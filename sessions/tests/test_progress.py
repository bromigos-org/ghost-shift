"""Larger pieces of work for the desktop's Progress: `GET /v1/progress` and
`GET /v1/t/{tenant}/progress/{piece}` (docs/sessions.md, "Progress").

Like the other store tests: the first part needs only the store's
dependencies, the second a Postgres (SESSIONS_TEST_DSN). The companies,
repositories, people and tickets here are made up."""

from __future__ import annotations

import http.client
import json
import os
import sys
import threading
import unittest
from datetime import timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import progress as P  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER  # noqa: E402
import test_stats  # noqa: E402
from test_stats import REPO_A, Scene, StatsCase, tracked, tracker_item  # noqa: E402

UTC = timezone.utc
PIECE = "module:EXA:m1"


class WordsTest(unittest.TestCase):
    def test_a_highlight_has_no_ticket_ids(self):
        self.assertEqual(P._words("Mail: filters for one sender, never a forward"), "Mail: filters for one sender, never a forward")
        self.assertEqual(P._words("Fix EXA-12 crash on start"), "Fix crash on start")
        self.assertIsNone(P._words("(EXA-3)"))
        self.assertEqual(len(P._words("word " * 60)), P.MAX_TEXT)

    def test_merged_by_day_counts_each_local_day(self):
        from datetime import datetime
        # 03:00 UTC on the 20th is still the 19th in Los Angeles: today is the local day
        now = datetime(2026, 12, 20, 3, 0, tzinfo=UTC)
        times = [datetime(2026, 12, 19, 9, 0, tzinfo=UTC), datetime(2026, 12, 19, 7, 59, tzinfo=UTC),
                 datetime(2026, 12, 6, 12, 0, tzinfo=UTC), datetime(2026, 12, 6, 7, 0, tzinfo=UTC), datetime(2026, 11, 1, tzinfo=UTC)]
        days = P.merged_by_day(times, now, "America/Los_Angeles")
        self.assertEqual(len(days), P.BURNUP_DAYS)
        self.assertEqual(days[-1], {"day": "2026-12-19", "merged": 1})
        # 07:59 UTC is still the 18th in Los Angeles
        self.assertEqual(days[-2], {"day": "2026-12-18", "merged": 1})
        # the 6th at 07:00 UTC was the 5th there, before the window
        self.assertEqual(days[0], {"day": "2026-12-06", "merged": 1})
        self.assertEqual(sum(d["merged"] for d in days), 3)
        self.assertEqual(P.merged_by_day(times, now, "UTC")[-1], {"day": "2026-12-20", "merged": 0})

    def test_piece_ids_are_url_safe(self):
        for good in ("module:EXA:m1", "module:EXA:4f2a-11", "project:app", "project:brodec.desktop"):
            self.assertTrue(P.PIECE_RE.fullmatch(good), good)
        for bad in ("module:exa:m1", "project:../x", "mod_menu", "project:", "module:EXA:a/b"):
            self.assertFalse(P.PIECE_RE.fullmatch(bad), bad)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ProgressTest(StatsCase):
    """example-co: a module "Settings" with three tickets, two worked on (one
    merged, reviewed twice and released), and merged work outside it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = cls.now
        a = cls.a = Scene(cls.example, REPO_A, "app")
        t0 = cls.t0 = now - timedelta(days=5)
        events = [
            tracked("tracker.module", {"module": "m1", "name": "Settings", "status": "in-progress", "target": (now + timedelta(days=20)).date().isoformat(),
                                       "total": 3, "done": 1}, t0),
            tracker_item("i7", "EXA-7", t0, group="completed", modules=["Settings"], labels=["O2"]),
            tracker_item("i8", "EXA-8", t0, group="started", modules=["Settings"]),
            tracker_item("i10", "EXA-10", t0, modules=["Settings"]),
            tracked("tracker.module", {"module": "m2", "name": "Later", "status": "planned", "total": 1, "done": 0}, t0),
            tracker_item("i11", "EXA-11", t0, modules=["Later"]),
            {"type": "goals.synced", "session": {"anchor": "goals:company", "kind": "goals", "title": "Goals"}, "occurred_at": S.iso(t0),
             "actor": {"kind": "planner", "id": "tick"}, "source": {"adapter": "goals", "key": "goals/" + "a" * 24 + "/20261202"}, "class": "index",
             "payload": {"quarter": "2026-Q4", "status": "draft", "objectives": [{"id": "O2", "north_star": "G2", "text": "Settings people can find", "check": "They find it."}]}},
            # EXA-7: started, reviewed twice (asked for a change, then approved), merged, released.
            a.ref(7, t0, "EXA-7"), a.ghost(7, t0, "builder"),
            dict(a.start(7, t0 + timedelta(hours=1)), attempt={"native": "ghrun:7001", "mode": "new", "engine": "claude", "model": "claude-opus-5-5",
                                                                 "account": "account 1", "started_at": S.iso(t0 + timedelta(hours=1))}),
            a.pr(7, t0 + timedelta(hours=2), 41, "opened"),
            dict(a.verdict(7, t0 + timedelta(hours=3), "request_changes", sha="a"), payload={**a.verdict(7, t0, "x")["payload"], "verdict": "request_changes",
                                                                                            "risk": "medium", "sha": "a" * 40, "model": "gpt-6.2-sol"}),
            dict(a.verdict(7, t0 + timedelta(hours=5), "approve", sha="b"), payload={**a.verdict(7, t0, "x")["payload"], "verdict": "approve", "risk": "low",
                                                                                    "sha": "b" * 40, "model": "gpt-6.2-sol"}),
            a.pr(7, t0 + timedelta(hours=6), 41, "merged"),
            # EXA-8: started, its pull request open.
            a.ref(8, t0, "EXA-8"), a.ghost(8, t0, "designer"), a.start(8, t0 + timedelta(days=1)), a.pr(8, t0 + timedelta(days=2), 42, "opened"),
            # Its one verdict names no model.
            dict(a.verdict(8, t0 + timedelta(days=2, hours=1), "request_changes", sha="c"), payload={
                k: v for k, v in {**a.verdict(8, t0, "x")["payload"], "verdict": "request_changes", "sha": "c" * 40}.items() if k not in ("model", "engine")}),
            # Merged work no module holds.
            a.start(20, t0 + timedelta(days=1)), a.pr(20, t0 + timedelta(days=1, hours=4), 43, "merged"),
        ]
        events[13]["payload"]["title"] = "Settings save on their own (EXA-7)"
        test_stats.StatsTest._post(cls, events, "example-co")
        release = {"type": "release.published", "session": {"anchor": f"release:{REPO_A}", "kind": "release", "title": "Releases of app"},
                   "occurred_at": S.iso(t0 + timedelta(days=1)), "actor": {"kind": "planner", "id": "tick"},
                   "source": {"adapter": "release", "key": f"release/{REPO_A}/release/v1.4"}, "class": "index",
                   "payload": {"repo": "app", "repo_id": REPO_A, "kind": "release", "id": "v1.4", "name": "App 1.4", "at": S.iso(t0 + timedelta(days=1)),
                               "prs": [{"pr": 41}]}}
        test_stats.StatsTest._post(cls, [release], "example-co")

    def test_the_roll_up(self):
        status, answer = self.get("/v1/progress")
        self.assertEqual(status, 200, answer)
        pieces = {p["id"]: p for p in answer["pieces"] if p["company"] == "example-co"}
        settings = pieces[PIECE]
        self.assertEqual((settings["kind"], settings["name"], settings["band"]), ("module", "Settings", "in_progress"))
        self.assertEqual(settings["progress"], {"done": 1, "total": 3, "basis": "tickets"})
        self.assertEqual(settings["counts"], {"tickets": 3, "open": 2, "merged": 1})
        self.assertEqual(settings["objective"], "Settings people can find")
        self.assertEqual([h["text"] for h in settings["highlights"]], ["Settings save on their own"])
        self.assertEqual(settings["highlights"][0]["prs"], [41])
        self.assertTrue(settings["status_words"].startswith("1 of 3 done"))
        self.assertEqual(settings["next"], {"text": "Item"}, "the started ticket first, its words without the ticket id")
        self.assertEqual([s["release"] for s in settings["shipped"]], ["v1.4"])
        # its one merge, on its day of the burn-up
        self.assertEqual(len(settings["merged_by_day"]), P.BURNUP_DAYS)
        self.assertEqual(sum(d["merged"] for d in settings["merged_by_day"]), 1)
        later = pieces["module:EXA:m2"]
        self.assertEqual((later["band"], later["progress"]["done"], later["counts"]["merged"]), ("coming", 0, 0))
        other = pieces["project:app"]
        self.assertEqual((other["band"], other["counts"]["merged"], other["progress"]["basis"]), ("shipped", 1, "merges"))
        self.assertEqual([p["band"] for p in answer["pieces"]], sorted((p["band"] for p in answer["pieces"]), key=P.BAND_ORDER.get))
        for p in answer["pieces"]:
            self.assertRegex(p["id"], P.PIECE_RE)
        self.assertEqual(self.get("/v1/progress?companies=night-block")[1]["pieces"], [])

    def test_a_piece_s_page(self):
        status, answer = self.get(f"/v1/t/example-co/progress/{PIECE}")
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["piece"]["id"], PIECE)
        tickets = {t["short_id"]: t for t in answer["tickets"]}
        self.assertEqual(set(tickets), {"EXA-7", "EXA-8", "EXA-10"})
        self.assertEqual((tickets["EXA-7"]["lane"], tickets["EXA-7"]["ghost"]), ("done", "builder"))
        self.assertEqual(tickets["EXA-8"]["ghost"], "designer")
        self.assertIsNone(tickets["EXA-10"]["session_id"])
        changes = {c["pr"]: c for c in answer["changes"]}
        self.assertEqual(set(changes), {41, 42})
        merged = changes[41]
        self.assertEqual(merged["ticket"], "EXA-7")
        self.assertEqual(merged["author"], {"ghost": "builder", "engine": "claude", "model": "claude-opus-5-5", "account": "account 1"})
        self.assertEqual([(r["verdict"], r["model"], r["round"]) for r in merged["reviews"]], [("request_changes", "gpt-6.2-sol", 1), ("approve", "gpt-6.2-sol", 2)])
        self.assertIsNotNone(merged["merged_at"])
        self.assertIsNone(changes[42]["merged_at"], "still in review")
        self.assertEqual([(r["verdict"], r["model"]) for r in changes[42]["reviews"]], [("request_changes", None)],
                         "a verdict that names no model: the reviewer's model is unknown, never guessed and never another one's")
        kinds = [e["kind"] for e in answer["timeline"]]
        self.assertIn("started", kinds)
        self.assertIn("merge", kinds)
        self.assertEqual(kinds.count("review"), 3)
        self.assertEqual([e["at"] for e in answer["timeline"]], sorted(e["at"] for e in answer["timeline"]))

    def test_who_may_read(self):
        self.assertEqual(self.get(f"/v1/t/example-co/progress/{PIECE}", token=KEYS.token(sub=MEMBER))[0], 200)
        self.assertEqual(self.get(f"/v1/t/example-co/progress/{PIECE}", token=KEYS.token(sub=VIEWER))[0], 404, "owners and members only")
        self.assertEqual(self.get("/v1/progress", token=KEYS.token(sub=VIEWER))[1]["pieces"], [], "a viewer gets no pieces")
        self.assertEqual(self.get("/v1/t/example-co/progress/module:EXA:nope")[0], 404)
        self.assertEqual(self.get("/v1/t/example-co/progress/not-a-piece")[0], 404)
        self.assertEqual(self.get("/v1/progress?days=3")[0], 400)
        self.assertEqual(self.get("/v1/progress?extra=1")[0], 400)
        self.assertEqual(self.svc("/v1/svc/progress")[0], 404, "a person's read only")


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class HighlightsTest(ProgressTest):
    """The highlights schedule's route (`/v1/ghost/progress`, a scheduled
    job's grant through the broker): the pieces that moved, its words kept,
    checked again, and read first by the roll-up."""

    test_the_roll_up = test_a_piece_s_page = test_who_may_read = None

    def job(self, body, as_="job"):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "example-co",
                   "session-anchor": self.a.anchor(20), "session-run": "7100001.1", "session-as": as_}
        answer = self.writer.handle("POST", "/v1/ghost/progress", headers, "192.0.2.1", json.dumps(body).encode())
        return answer[0], answer[1]

    def test_moved_then_written_then_read_first(self):
        status, moved = self.job({})
        self.assertEqual(status, 200, moved)
        listed = {p["id"]: p for p in moved["pieces"]}
        self.assertEqual(set(listed), {PIECE, "project:app"}, "only pieces with merges; the planned module has none")
        self.assertEqual([(c["pr"], c["ticket"], c["release"]) for c in listed[PIECE]["changes"]], [(41, "EXA-7", "v1.4")])
        good = {"id": PIECE, "as_of": listed[PIECE]["as_of"], "highlights": [{"text": "Settings now save themselves", "prs": [41]}],
                "next": "Bring the old settings over"}
        bad = [{"id": "project:app", "as_of": listed["project:app"]["as_of"], "highlights": [{"text": "Faster start", "prs": [41]}]},
               {"id": "module:EXA:m2", "as_of": listed[PIECE]["as_of"], "highlights": [{"text": "Fixed EXA-11", "prs": [41]}]},
               {"id": "module:EXA:zz", "as_of": listed[PIECE]["as_of"], "highlights": [{"text": "Nothing", "prs": [41]}]}]
        status, said = self.job({"pieces": [good] + bad})
        self.assertEqual(status, 200, said)
        self.assertEqual(said["saved"], [PIECE])
        self.assertEqual([r["id"] for r in said["refused"]], ["project:app", "module:EXA:m2", "module:EXA:zz"])
        self.assertIn("not merged into this piece", said["refused"][0]["why"])
        self.reader.stats_cache.clear()
        settings = next(p for p in self.get("/v1/progress")[1]["pieces"] if p["id"] == PIECE)
        self.assertEqual(settings["highlights"], [{"text": "Settings now save themselves", "as_of": good["as_of"], "by": "job", "prs": [41]}])
        self.assertEqual(settings["next"], {"text": "Bring the old settings over", "by": "job"})
        other = next(p for p in self.get("/v1/progress")[1]["pieces"] if p["id"] == "project:app")
        self.assertEqual(other["highlights"][0]["by"], "merge", "no words yet: the titles")
        self.assertEqual([p["id"] for p in self.job({})[1]["pieces"]], ["project:app"], "written and not moved since")

    def test_only_a_scheduled_job(self):
        self.assertEqual(self.job({}, as_="ghost")[0], 403)
        self.assertEqual(self.job({"pieces": []})[0], 400)
        self.assertEqual(self.job({"pieces": [{"id": PIECE}], "extra": 1})[0], 400)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class HighlightAudienceTest(ProgressTest):
    """Owner-written prose has no member audience provenance, even with visible citations."""

    test_the_roll_up = test_a_piece_s_page = test_who_may_read = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        at = cls.now - timedelta(hours=1)
        public = Scene(cls.example, 88, "visible")
        events = [tracker_item("i99", "EXA-99", at, group="completed", modules=["Settings"]),
                  cls.a.ref(99, at, "EXA-99"), cls.a.pr(99, at, 99), cls.a.pr(100, at, 100),
                  tracked("tracker.module", {"module": "m3", "name": "Upcoming", "status": "in-progress"}, at),
                  tracker_item("i110", "EXA-110", at, group="started", modules=["Upcoming"]),
                  cls.a.ref(110, at, "EXA-110"), cls.a.pr(110, at, 110), public.pr(120, at, 120)]
        test_stats.StatsTest._post(cls, events, "example-co")
        with cls.pool.connection() as conn, conn.transaction():
            conn.execute("UPDATE session SET audience = 'owners' WHERE tenant_id = %s AND id = ANY(%s)",
                         (cls.example.id, [cls.a.sid(i) for i in (99, 100, 110)]))
        moved = {p["id"]: p for p in P.moved(cls.pool, cls.example, cls.now)["pieces"]}
        entries = [{"id": key, "as_of": moved[key]["as_of"],
                    "highlights": [{"text": "Confidential savings forecast", "prs": prs}],
                    "next": "Confidential acquisition next"}
                   for key, prs in ((PIECE, [41, 99]), ("project:app", [43, 100]), ("module:EXA:m3", [110]), ("project:visible", [120]))]
        # A visible citation alone cannot prove the prose came only from visible work.
        entries[0]["highlights"].append({"text": "Confidential terms attached to a visible citation", "prs": [41]})
        status, answer = P.save_highlights(cls.pool, cls.example, {"pieces": entries}, "test-schedule", cls.now)
        assert status == 200 and len(answer["saved"]) == 4, answer

    def test_owner_prose_and_member_fallback_over_http(self):
        server = S.Server(("127.0.0.1", 0), self.reader, **S.READER_LIMITS)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        expected = {PIECE: [41], "project:app": [43], "module:EXA:m3": [], "project:visible": [120]}
        for who in (OWNER, MEMBER, OWNER):
            for path in ("/v1/progress", *(f"/v1/t/example-co/progress/{key}" for key in expected)):
                with self.subTest(who=who, path=path):
                    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
                    try:
                        connection.request("GET", path, headers={"Authorization": f"Bearer {KEYS.token(sub=who)}"})
                        response = connection.getresponse()
                        raw = response.read()
                        self.assertEqual(response.status, 200, raw)
                    finally:
                        connection.close()
                    answer = json.loads(raw)
                    cards = answer.get("pieces", [answer.get("piece")])
                    cards = [card for card in cards if card["id"] in expected]
                    self.assertEqual({card["id"] for card in cards}, set(expected) if path == "/v1/progress" else {path.rsplit("/", 1)[1]})
                    if who == OWNER:
                        for card in cards:
                            self.assertEqual(card["highlights"][0]["text"], "Confidential savings forecast")
                            self.assertEqual(card["next"], {"text": "Confidential acquisition next", "by": "job"})
                    else:
                        self.assertNotIn(b"Confidential", raw)
                        for card in cards:
                            self.assertEqual([pr for h in card["highlights"] for pr in h["prs"]], expected[card["id"]])
                            wanted = {41: "Settings save on their own", 43: "Change for 20", 120: "Change for 120"}
                            self.assertEqual([h["text"] for h in card["highlights"]], [wanted[pr] for pr in expected[card["id"]]])
                            self.assertTrue(all(h["by"] == "merge" for h in card["highlights"]))
                            self.assertEqual(card["next"], {"text": "Item"} if card["kind"] == "module" else None)
                        if "changes" in answer:
                            expected_changes = {41, 42} if cards[0]["id"] == PIECE else set(expected[cards[0]["id"]])
                            self.assertEqual({c["pr"] for c in answer["changes"]}, expected_changes)


if __name__ == "__main__":
    unittest.main()
