"""The overview across companies: the job catalog, the calendar, the crew and
the Command Center (docs/sessions.md, "Schedules and the calendar" and
"Command Center").

Like the other store tests: the first part needs only the store's
dependencies, the second a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import overview as O  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, OWNER, STRANGER, VIEWER, DatabaseCase, fleet_event  # noqa: E402

UTC = timezone.utc
PT = "America/Los_Angeles"


def iso(moment):
    return O.iso(moment)


def job(id_="mission-control", when="weekdays 07:00", at=None, result=None, key=None, occurred=None, **more) -> dict:
    """A catalog event, as the tick's session step sends it."""
    payload = {"id": id_, "title": more.pop("title", id_.replace("-", " ").title()), "when": when, "timezone": PT, "kind": more.pop("kind", "digest"),
               "ghost_role": more.pop("ghost_role", "analyst"), "ghost": more.pop("ghost", "gatekeeper"), "tools": more.pop("tools", ["github-read"]),
               "may_file": more.pop("may_file", 0), "auto_start": False, "visibility": "any", "model_tier": more.pop("model_tier", "subscription"),
               "enabled": more.pop("enabled", True), "next_run": more.pop("next_run", None),
               "last_run": ({"at": iso(at), "result": result, "words": more.pop("words", "digest only"), "url": "https://github.com/example-org/agents/actions/runs/1",
                             "digest_url": "https://github.com/example-org/agents/issues/80", "tickets": 0} if at else None)}
    payload.update(more)
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {"type": "schedule.changed", "session": {"anchor": f"schedule:{id_}", "kind": "schedule", "title": payload["title"]},
            "occurred_at": occurred or iso(datetime.now(UTC)), "actor": {"kind": "planner", "id": "tick"},
            "source": {"adapter": "catalog", "key": key or f"schedule/{id_}/{digest}"}, "class": "index", "payload": payload}


# ------------------------------------------------------------------ no database

class WhenTest(unittest.TestCase):
    def test_parse_and_cron(self):
        self.assertEqual(O.cron_of("weekdays 07:00"), "0 7 * * 1-5")
        self.assertEqual(O.cron_of("daily 06:30"), "30 6 * * *")
        self.assertEqual(O.cron_of("mon,wed 08:00"), "0 8 * * 1,3")
        self.assertEqual(O.cron_of("sun,sat 09:15"), "15 9 * * 0,6")
        self.assertEqual(O.cron_of("hourly :20"), "20 * * * *")
        self.assertEqual(O.cron_of("monthly 1 10:00"), "0 10 1 * *")
        for bad in ("someday 07:00", "mon 25:00", "hourly 20", "mon,mon 07:00", "monthly 29 10:00", "monthly 10:00", "", None):
            self.assertIsNone(O.parse_when(bad), bad)

    def test_occurrences_follow_the_local_clock(self):
        start, end = datetime(2026, 11, 30, 8, tzinfo=UTC), datetime(2026, 12, 7, 8, tzinfo=UTC)  # Mon 00:00 PT .. next Mon
        week = O.occurrences("weekdays 07:00", PT, start, end)
        self.assertEqual([m.strftime("%a %H:%M") for m in week], ["Mon 15:00", "Tue 15:00", "Wed 15:00", "Thu 15:00", "Fri 15:00"])
        self.assertEqual(len(O.occurrences("hourly :20", PT, start, end)), 7 * 24)
        month = O.occurrences("monthly 1 10:00", PT, start, datetime(2027, 2, 2, 8, tzinfo=UTC))
        self.assertEqual([iso(m) for m in month], ["2026-12-01T18:00:00Z", "2027-01-01T18:00:00Z", "2027-02-01T18:00:00Z"])
        # The spring change skips 02:30 on 2026-03-08: the run is right after the jump.
        spring = O.occurrences("daily 02:30", PT, datetime(2026, 3, 8, 0, tzinfo=UTC), datetime(2026, 3, 9, 0, tzinfo=UTC))
        self.assertEqual([iso(m) for m in spring], ["2026-03-08T10:30:00Z"])
        # The autumn change repeats 01:30 on 2026-11-01: one run, the first.
        autumn = O.occurrences("daily 01:30", PT, datetime(2026, 11, 1, 0, tzinfo=UTC), datetime(2026, 11, 2, 0, tzinfo=UTC))
        self.assertEqual([iso(m) for m in autumn], ["2026-11-01T08:30:00Z"])
        self.assertEqual(O.occurrences("weekdays 07:00", PT, end, start), [])


class CatalogCheckTest(unittest.TestCase):
    def setUp(self):
        self.tenant = S.Tenant("bromigos", ids.tenant_id("bromigos"), (), dict(S.DEFAULT_RETENTION))
        self.relay = S.Writer("broker", "relay", "/w", ("bromigos",))

    def test_accepted_and_refused(self):
        event = S.check_event(job(), self.tenant, self.relay)
        self.assertEqual((event.kind, event.anchor), ("schedule", "schedule:mission-control"))

        def refused(change):
            raw = job()
            change(raw)
            with self.assertRaises(S.Invalid) as caught:
                S.check_event(raw, self.tenant, self.relay)
            return caught.exception.reason

        # Only the catalog adapter writes catalog events, and it writes nothing else.
        self.assertEqual(refused(lambda r: r["source"].update(adapter="gh-ledger", key="11/22")), "catalog_events_need_the_catalog_adapter")
        self.assertEqual(refused(lambda r: r.update(type="ghost.assigned", payload={"id": "gatekeeper", "assigned_by": "role"})),
                         "catalog_events_need_the_catalog_adapter")
        self.assertEqual(refused(lambda r: r["session"].update(anchor="github:42#7", kind="fleet_task")), "catalog_events_need_the_catalog_adapter")
        self.assertEqual(refused(lambda r: r["session"].update(kind="fleet_task")), "session_kind_does_not_match_anchor")
        # A prompt, or anything else not in the allowlist, never enters.
        self.assertTrue(refused(lambda r: r["payload"].update(prompt="Read every issue")).startswith("payload_key_not_allowed"))
        self.assertTrue(refused(lambda r: r["payload"].update(tools=["github-read", "shell"])))
        # Neither a lead nor a ghost writes the catalog.
        with self.assertRaises(S.Invalid):
            S.check_event(job(), self.tenant, S.Writer("lead", "lead", "/l", ("bromigos",)))
        with self.assertRaises(S.Invalid):
            S.check_event(job(), self.tenant, S.Writer("ghosts", "ghost", "/g", ("bromigos",)))

    def test_payload_rules(self):
        ghosts = frozenset({"gatekeeper"})
        raw = job()
        self.assertIsNone(O.check_payload("schedule.changed", raw["payload"], raw["session"]["anchor"], raw["source"]["key"], ghosts))
        self.assertEqual(O.check_payload("schedule.changed", {**raw["payload"], "id": "other"}, "schedule:mission-control", raw["source"]["key"], ghosts),
                         "catalog_id_is_not_the_anchors")
        self.assertEqual(O.check_payload("schedule.changed", raw["payload"], "schedule:mission-control", "schedule/other/" + "0" * 64, ghosts),
                         "catalog_key_names_another_job")
        self.assertEqual(O.check_payload("schedule.changed", {**raw["payload"], "ghost": "nobody"}, "schedule:mission-control", raw["source"]["key"], ghosts),
                         "unknown_ghost")
        self.assertEqual(O.check_payload("schedule.changed", {**raw["payload"], "when": "sometimes"}, "schedule:mission-control", raw["source"]["key"],
                                         ghosts), "schedule_needs_title_and_when")
        self.assertEqual(O.check_payload("schedule.removed", {"id": "mission-control"}, "schedule:mission-control", "schedule/mission-control/removed",
                                         ghosts), None)

    def test_page_session_is_an_owners_page_jobs_issue_only(self):
        """An owners-only job's page session (docs/pages.md, "A job's own page"): an issue's anchor, from an
        owners-only job that keeps a page, else refused; kept on its definition only then."""
        ghosts = frozenset({"gatekeeper"})
        raw = job("money-week", audience="owners", page=True, page_session="github:42#9101")
        args = (raw["session"]["anchor"], raw["source"]["key"], ghosts)
        self.assertIsNone(O.check_payload("schedule.changed", raw["payload"], *args))
        self.assertEqual(S.check_event(raw, self.tenant, self.relay).payload["page_session"], "github:42#9101")
        for change, why in (({"audience": "members"}, "a members' job"), ({"audience": None}, "no audience"), ({"page": None}, "no page"),
                            ({"page_session": "schedule:money-week"}, "not an issue"), ({"page_session": "github:0#1"}, "not a number"),
                            ({"page_session": "github:42#9101 "}, "not the whole anchor"), ({"page_session": "lead:" + "a" * 32}, "not an issue")):
            with self.subTest(why=why):
                self.assertEqual(O.check_payload("schedule.changed", {**raw["payload"], **change}, *args), "schedule_page_session_not_valid")
        self.assertEqual(O.definition_of(raw["payload"])["page_session"], "github:42#9101")
        self.assertNotIn("page_session", O.definition_of({**raw["payload"], "audience": "members"}))
        self.assertNotIn("page_session", O.definition_of(job("money-week", audience="owners", page=True)["payload"]))
        self.assertTrue(O.PAGE_SESSION_RE.fullmatch("github:42#9101"))
        with self.assertRaises(S.Invalid):
            S.check_event(job("money-week", audience="owners", page=True, page_session="github:" + "4" * 40 + "#1"), self.tenant, self.relay)

    def test_company_name_and_colour(self):
        cfg = S.parse_config(json.dumps({"tenants": {"bromigos": {"name": "Bromigos"}, "example-co": {}, "third": {"color": 5}}, "writers": {}}))
        self.assertEqual([(t.slug, t.name, t.color) for t in cfg.tenants.values()],
                         [("bromigos", "Bromigos", 0), ("example-co", "example-co", 1), ("third", "third", 5)])
        for bad in ({"color": 8}, {"color": True}, {"name": "<b>x</b>"}, {"name": ""}):
            with self.assertRaises(S.ConfigError):
                S.parse_config(json.dumps({"tenants": {"bromigos": bad}, "writers": {}}))


# ------------------------------------------------------------------ database

_BASE_CONFIG = T.config


def overview_config(token_dir: str) -> S.Config:
    """The tests' configuration, with the owner in a second company too, so
    one person's overview covers two walled companies."""
    cfg = _config_source(token_dir)
    cfg["tenants"]["bromigos"]["name"] = "Bromigos"
    cfg["tenants"]["example-co"]["members"].append({"sub": OWNER, "role": "owner"})
    cfg["tenants"]["example-co"]["name"] = "Example Co"
    return S.parse_config(json.dumps(cfg))


def _config_source(token_dir: str) -> dict:
    """test_sessions.config's JSON, before it is parsed."""
    captured = {}
    original = S.parse_config
    try:
        S.parse_config = lambda text: captured.setdefault("data", json.loads(text))
        _BASE_CONFIG(token_dir)
    finally:
        S.parse_config = original
    return captured["data"]



class HeldCountsTest(unittest.TestCase):
    def test_every_card_is_counted_not_only_the_ones_shown(self):
        """2026-12-16: `others` showed 50 cards, so the flow read 17 of the builders'
        while 113 waited; the counts are over the whole lists."""
        builders = [{"company": "acme", "mover": "builder", "waits_for": "A builder takes it"} for _ in range(80)]
        lead = [{"company": "acme", "mover": "vector", "waits_for": "Lead decides"} for _ in range(40)]
        counts = O.held_counts({"others": lead + builders, "now": [{"company": "acme", "mover": "ghost", "plain": "Checks running"}, "not a card"]})
        self.assertEqual(counts, [
            {"company": "acme", "section": "others", "mover": "builder", "waits_for": "A builder takes it", "count": 80},
            {"company": "acme", "section": "others", "mover": "vector", "waits_for": "Lead decides", "count": 40},
            {"company": "acme", "section": "now", "mover": "ghost", "waits_for": "Checks running", "count": 1}])
        self.assertEqual(O.held_counts({"gone": []}), [])

    def test_the_longest_wait_of_each_count(self):
        cards = [{"company": "acme", "mover": "vector", "waits_for": "Lead decides", "at": "2026-12-20T10:00:00Z"},
                 {"company": "acme", "mover": "vector", "waits_for": "Lead decides", "at": "2026-12-18T09:00:00Z"},
                 # a working card's own since comes before its last change
                 {"company": "acme", "mover": "ghost", "waits_for": "A ghost is on it", "since": "2026-12-21T08:00:00Z",
                  "at": "2026-12-21T12:00:00Z"}]
        counts = O.held_counts({"others": cards[:2], "now": cards[2:]})
        self.assertEqual([(h["mover"], h["count"], h["oldest"]) for h in counts],
                         [("vector", 2, "2026-12-18T09:00:00Z"), ("ghost", 1, "2026-12-21T08:00:00Z")])


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class OverviewTest(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = overview_config
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.now = datetime.now(UTC).replace(microsecond=0)
        cls.bromigos, cls.example = cls.config.tenants["bromigos"], cls.config.tenants["example-co"]

    def svc(self, path):
        answer = self.service.handle("GET", path, {"authorization": f"Bearer {self.tokens['reader_board']}"}, "192.0.2.3")
        return answer[0], answer[1]

    def receipts(self, events, tenant="bromigos"):
        status, answer = self.post(events, tenant=tenant)
        self.assertEqual(status, 200, answer)
        return answer["receipts"]

    # -- the catalog ---------------------------------------------------------

    def test_catalog_lifecycle(self):
        first = job("weekly-recap", "fri 16:00", occurred="2026-11-27T10:00:00Z")
        receipt = self.receipts([first])[0]
        self.assertEqual(receipt["status"], "appended", receipt)
        session_id = ids.session_id(self.bromigos.id, "schedule:weekly-recap")
        self.assertEqual(receipt["session_id"], session_id)
        # The same record again, at another time: nothing written.
        again = job("weekly-recap", "fri 16:00", occurred="2026-11-27T10:10:00Z")
        self.assertEqual(self.receipts([again])[0]["status"], "unchanged")
        # The same batch resent: a duplicate of what was first taken.
        self.assertEqual(self.receipts([first])[0]["status"], "unchanged")
        changed = job("weekly-recap", "fri 17:00", occurred="2026-11-27T10:20:00Z")
        self.assertEqual(self.receipts([changed])[0]["status"], "appended")
        # Back to the first time: a new event, keyed after the one before.
        back = job("weekly-recap", "fri 16:00", occurred="2026-11-27T10:30:00Z")
        receipt = self.receipts([back])[0]
        self.assertEqual(receipt["status"], "appended", receipt)
        removed = {**first, "type": "schedule.removed", "payload": {"id": "weekly-recap"},
                   "source": {"adapter": "catalog", "key": "schedule/weekly-recap/removed"}, "occurred_at": "2026-11-27T10:40:00Z"}
        self.assertEqual(self.receipts([removed])[0]["status"], "appended")
        self.assertEqual(self.receipts([{**removed, "occurred_at": "2026-11-27T10:50:00Z"}])[0]["status"], "unchanged")
        status, page = self.get(f"/v1/t/bromigos/sessions/{session_id}/events")
        self.assertEqual([e["type"] for e in page["events"]],
                         ["session.opened", "schedule.registered", "schedule.changed", "schedule.changed", "schedule.removed"])
        self.assertNotIn("prompt", json.dumps(page))
        status, detail = self.get(f"/v1/t/bromigos/sessions/{session_id}")
        self.assertEqual((detail["kind"], detail["ghost"]["id"]), ("schedule", "gatekeeper"))
        status, answer = self.get("/v1/schedules?include_removed=true")
        row = next(s for s in answer["schedules"] if s["id"] == "weekly-recap")
        self.assertIsNotNone(row["removed_at"])
        self.assertNotIn("weekly-recap", [s["id"] for s in self.get("/v1/schedules")[1]["schedules"]])
        # Registered again after removal.
        self.assertEqual(self.receipts([job("weekly-recap", "fri 16:00", occurred="2026-11-27T11:00:00Z")])[0]["status"], "appended")
        status, page = self.get(f"/v1/t/bromigos/sessions/{session_id}/events")
        self.assertEqual(page["events"][-1]["type"], "schedule.registered")

    def test_catalog_refusals(self):
        receipts = self.receipts([job("refused-one", ghost="nobody"), job("refused-two", when="now and then"),
                                  {**job("refused-three"), "payload": {**job("refused-three")["payload"], "id": "other"}}])
        self.assertEqual([r.get("reason") for r in receipts], ["unknown_ghost", "schedule_needs_title_and_when", "catalog_id_is_not_the_anchors"])

    def test_rows_stay_in_their_company(self):
        self.receipts([job("walled-job")], tenant="example-co")
        with self.pool.connection() as conn, conn.transaction():
            S.as_tenant(conn, self.bromigos.id)
            self.assertEqual(conn.execute("SELECT count(*) FROM schedule WHERE id = 'walled-job'").fetchone()[0], 0)
            conn.execute("SELECT set_config('app.tenant', '', true)")
            self.assertEqual(conn.execute("SELECT count(*) FROM schedule").fetchone()[0], 0)
            self.assertEqual(conn.execute("SELECT count(*) FROM schedule_run").fetchone()[0], 0)
        # The owner of both sees it, labelled with its company; a member of
        # one company only never does, even by asking for it.
        mine = self.get("/v1/schedules")[1]
        self.assertIn(("example-co", "walled-job"), [(s["company"], s["id"]) for s in mine["schedules"]])
        self.assertEqual([c["slug"] for c in mine["companies"]], ["bromigos", "example-co"])
        member = self.get("/v1/schedules?companies=example-co,bromigos", token=KEYS.token(sub=MEMBER))[1]
        self.assertEqual([c["slug"] for c in member["companies"]], ["bromigos"])
        self.assertNotIn("walled-job", [s["id"] for s in member["schedules"]])
        outsider = self.get("/v1/schedules?companies=bromigos", token=KEYS.token(sub=OUTSIDER))[1]
        self.assertEqual((outsider["companies"], outsider["schedules"]), ([], []))
        self.assertEqual(self.get("/v1/schedules", token=KEYS.token(sub=STRANGER))[1]["schedules"], [])
        # The board reads its configured company only.
        status, board = self.svc("/v1/svc/schedules")
        self.assertEqual((status, [c["slug"] for c in board["companies"]]), (200, ["bromigos"]))
        self.assertNotIn("walled-job", [s["id"] for s in board["schedules"]])

    def test_routes_ask_for_a_token_and_good_queries(self):
        self.assertEqual(self.reader.handle("GET", "/v1/command", {}, "x")[0], 401)
        self.assertEqual(self.get("/v1/command", token=KEYS.token(scp=("openid", "ghosts:answer")))[0], 403)
        self.assertEqual(self.reader.handle("POST", "/v1/calendar", {}, "x")[0], 405)
        self.assertEqual(self.get("/v1/calendar")[0], 400)
        self.assertEqual(self.get("/v1/calendar?from=2026-11-01T00:00:00Z&to=2027-02-01T00:00:00Z")[0], 400)
        self.assertEqual(self.get("/v1/crew?days=99")[0], 400)
        self.assertEqual(self.get("/v1/command?companies=Bad!")[0], 400)
        self.assertEqual(self.get("/v1/command?what=1")[0], 400)
        self.assertEqual(self.service.handle("GET", "/v1/svc/command", {}, "x")[0], 401)
        self.assertEqual(self.reader.handle("GET", "/v1/command", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "x")[0], 401)

    # -- calendar, crew, Command Center ----------------------------------------

    def test_calendar(self):
        now = self.now
        start = now - timedelta(days=2)
        ran_at = now - timedelta(hours=30)
        self.receipts([job("cal-daily", "daily 06:00", at=ran_at, result="filed", occurred=iso(now - timedelta(hours=29))),
                       job("cal-hourly", "hourly :20", kind="doctor", tools=["github-read", "lab-read"], occurred=iso(now)),
                       job("cal-paused", "daily 09:00", enabled=False, occurred=iso(now))])
        status, answer = self.get(f"/v1/calendar?from={iso(start)}&to={iso(now + timedelta(days=3))}")
        self.assertEqual(status, 200, answer)
        items = answer["items"]
        self.assertEqual(items, sorted(items, key=lambda i: (i["at"], i["company"], i.get("schedule_id") or "", i["kind"])))
        daily_runs = [i for i in items if i.get("schedule_id") == "cal-daily" and i["kind"] == "run"]
        self.assertTrue(3 <= len(daily_runs) <= 4, daily_runs)
        self.assertTrue(all(i["state"] == "planned" and i["at"] >= iso(now) for i in daily_runs))
        self.assertIn(("ran", "filed"), [(i["kind"], i["state"]) for i in items if i.get("schedule_id") == "cal-daily"])
        hourly = [i for i in items if i.get("schedule_id") == "cal-hourly" and i["kind"] == "run"]
        self.assertTrue(3 <= len(hourly) <= 5 and all(i["every"] == "hourly :20" and i["count"] >= 1 for i in hourly), hourly)
        self.assertEqual({i["state"] for i in items if i.get("schedule_id") == "cal-paused" and i["kind"] == "run"}, {"paused"})
        for item in items:
            self.assertIn(item["company"], ("bromigos", "example-co"))
            self.assertNotIn("prompt", item)

    def test_command_center(self):
        now = self.now
        # A ghost asks the owner something.
        import test_requests as R
        anchor = "github:42#9100"
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "bromigos", "session-anchor": anchor}
        status, answer, *_ = self.writer.handle("POST", "/v1/append", headers, "192.0.2.1",
                                                json.dumps({"schema": 1, "events": [R.ask(key="cc1", anchor=anchor, expires_in=3 * 3600)]}).encode())
        self.assertEqual(status, 200, answer)
        # Work that is stuck, work going on now, a merged change, a failed job.
        stuck = fleet_event("state.changed", key=f"state/{ids.session_id(self.bromigos.id, 'github:42#9101')}/{'1' * 64}", anchor="github:42#9101",
                            payload={"lane": "needs_you", "phrase": "Stuck · fix rounds used up", "next_actor": "owner"})
        stuck["source"]["adapter"] = "feed"
        working_id = ids.session_id(self.example.id, "github:43#9102")
        working = fleet_event("state.changed", key=f"state/{working_id}/{'2' * 64}", anchor="github:43#9102",
                              payload={"lane": "working", "phrase": "Checks running", "next_actor": "ghost"})
        working["source"]["adapter"] = "feed"
        # Recent: "now" is open work changed in the last 14 days, and the
        # helper's fixed date (2026-11-28) fell out of it on 2026-12-12.
        working["occurred_at"] = iso(now - timedelta(hours=1))
        merged = fleet_event("pr.merged", key="pr/42/9103/merged", anchor="github:42#9103",
                             payload={"repo": "app", "pr": 9103, "title": "Parser: empty input", "url": "https://github.com/example-org/app/pull/9103"})
        merged["source"]["adapter"] = "gh-pr"
        merged["occurred_at"] = iso(now - timedelta(hours=2))
        # Stuck too, but triage made it the coordinator's (docs/lead.md).
        theirs = fleet_event("state.changed", key=f"state/{ids.session_id(self.bromigos.id, 'github:42#9104')}/{'3' * 64}", anchor="github:42#9104",
                             payload={"lane": "needs_you", "phrase": "Stuck · reviewed twice", "next_actor": "owner", "owner_level": False})
        theirs["source"]["adapter"] = "feed"
        # Stopped, and VECTOR's: the feed's own lane for it (decided 2026-12-03), with no next actor of the store's set.
        vectors = fleet_event("state.changed", key=f"state/{ids.session_id(self.bromigos.id, 'github:42#9105')}/{'4' * 64}", anchor="github:42#9105",
                              payload={"lane": "lead", "phrase": "Blocked · a question", "owner_level": False, "triage_lane": "lead",
                                       "plain": "VECTOR is sorting this out."})
        vectors["source"]["adapter"] = "feed"
        self.receipts([stuck, theirs, vectors, merged, job("cc-watch", "wed 08:00", at=now - timedelta(hours=4), result="failed", words="failed",
                                                  occurred=iso(now - timedelta(hours=3)))])
        self.receipts([working, job("cc-brief", "weekdays 11:00", at=now - timedelta(hours=1), result="filed", ghost="designer",
                                    occurred=iso(now - timedelta(minutes=50)))], tenant="example-co")
        status, cc = self.get("/v1/command")
        self.assertEqual(status, 200, cc)
        self.assertEqual([c["slug"] for c in cc["companies"]], ["bromigos", "example-co"])
        kinds = [(n["company"], n["kind"]) for n in cc["needs_you"]]
        self.assertIn(("bromigos", "request"), kinds)
        self.assertIn(("bromigos", "stuck"), kinds)
        self.assertIn(("bromigos", "failed_run"), kinds)
        theirs_id = ids.session_id(self.bromigos.id, "github:42#9104")
        self.assertNotIn(theirs_id, [n.get("session_id") for n in cc["needs_you"]], "the coordinator's, not the owner's")
        self.assertIn((theirs_id, "coordinator"), [(o["session_id"], o["for"]) for o in cc["others"]])
        self.assertEqual(cc["counts"]["others"], len(cc["others"]))
        self.assertEqual(sum(h["count"] for h in cc["held_counts"] if h["section"] == "others"), cc["counts"]["others"])
        self.assertIn({"company": "bromigos", "section": "others", "mover": "vector", "waits_for": "VECTOR is sorting this out", "count": 1},
                      [{k: v for k, v in h.items() if k != "oldest"} for h in cc["held_counts"]])
        self.assertTrue(all(h.get("oldest") for h in cc["held_counts"] if h["section"] == "others"), "every held card has a time")
        vectors_id = ids.session_id(self.bromigos.id, "github:42#9105")
        self.assertNotIn(vectors_id, [n.get("session_id") for n in cc["needs_you"]], "the lead's lane is never Needs you")
        self.assertNotIn(vectors_id, [n.get("session_id") for n in cc["now"]])
        (lead_card,) = [o for o in cc["others"] if o.get("session_id") == vectors_id]
        self.assertEqual((lead_card["kind"], lead_card["for"], lead_card["waits_for"], lead_card["mover"]),
                         ("stuck", "lead", "VECTOR is sorting this out", "vector"))
        status, detail = self.get(f"/v1/t/bromigos/sessions/{vectors_id}")
        self.assertEqual((detail["snapshot"]["lane"], detail.get("waits_for")), ("lead", "VECTOR is sorting this out"))
        status, detail = self.get(f"/v1/t/bromigos/sessions/{theirs_id}")
        self.assertIs(detail["snapshot"]["owner_level"], False)
        request = next(n for n in cc["needs_you"] if n["kind"] == "request")
        self.assertEqual(request["urgency"], 3)                       # expires within a day
        self.assertTrue(request["request"]["options"] and request["request"]["eligible_me"])
        self.assertEqual([n["urgency"] for n in cc["needs_you"]], sorted([n["urgency"] for n in cc["needs_you"]], reverse=True))
        self.assertIn(("example-co", working_id), [(n["company"], n["session_id"]) for n in cc["now"]])
        done = [(d["company"], d["kind"], d.get("schedule_id")) for d in cc["done"]]
        self.assertIn(("bromigos", "merged", None), done)
        self.assertIn(("example-co", "digest", "cc-brief"), done)
        self.assertIn(("bromigos", "failed", "cc-watch"), done)
        self.assertTrue(all(i["at"] >= iso(now - timedelta(seconds=5)) for i in cc["upcoming"]))
        self.assertIn("bromigos", cc["sources"])
        # The bar and Peek's half-minute poll: counts, each company's, the top item, no lists.
        status, counts = self.get("/v1/command?view=counts")
        self.assertEqual(status, 200)
        self.assertEqual(set(counts), {"schema", "generated_at", "companies", "counts", "by_company", "top", "sources", "ticket_lists"})
        self.assertEqual(counts["counts"]["needs_you"], cc["counts"]["needs_you"])
        self.assertEqual(sum(c["needs_you"] for c in counts["by_company"].values()), min(cc["counts"]["needs_you"], 50))
        self.assertGreaterEqual(counts["by_company"]["bromigos"]["urgent"], 1)
        self.assertEqual((counts["top"]["kind"], counts["top"]["urgency"]), (cc["needs_you"][0]["kind"], cc["needs_you"][0]["urgency"]))
        self.assertNotIn("request", counts["top"])
        self.assertEqual(self.get("/v1/command?view=everything")[0], 400)
        self.assertEqual(self.svc("/v1/svc/command?view=counts")[0], 200)
        # Read it: it leaves Done on every device.
        item = next(d for d in cc["done"] if d["kind"] == "merged")
        status, _ = self.reader.handle("PUT", f"/v1/t/bromigos/sessions/{item['session_id']}/seen",
                                       {"authorization": f"Bearer {KEYS.token(scp=('openid', 'lab:read', 'ghosts:answer'))}"}, "192.0.2.2",
                                       json.dumps({"seq": item["seq"]}).encode())[:2]
        self.assertEqual(status, 200)
        self.assertNotIn(item["session_id"], [d["session_id"] for d in self.get("/v1/command")[1]["done"]])
        # A viewer reads, and has nothing to answer; a member of one company sees that company only.
        viewer = self.get("/v1/command", token=KEYS.token(sub=VIEWER))[1]
        self.assertFalse([n for n in viewer["needs_you"] if n["kind"] == "request"])
        self.assertEqual({n["company"] for n in self.get("/v1/command", token=KEYS.token(sub=MEMBER))[1]["needs_you"]}, {"bromigos"})
        # The board: its company, no read place, nothing to answer.
        status, board = self.svc("/v1/svc/command")
        self.assertEqual(status, 200)
        self.assertEqual({c["slug"] for c in board["companies"]}, {"bromigos"})
        self.assertFalse([n for n in board["needs_you"] if n["kind"] == "request"])
        self.assertTrue(all(d["seen_seq"] is None for d in board["done"]))

    def test_crew(self):
        now = self.now
        anchor = "github:42#9200"
        start = fleet_event("ghost.assigned", key="3001/1/ghost", anchor=anchor, payload={"repo": "app", "issue": 9200, "id": "builder",
                                                                                        "assigned_by": "role", "roster": "public"})
        start["occurred_at"] = iso(now - timedelta(days=1))
        attempt = fleet_event("attempt.started", key="3001/1", anchor=anchor, attempt={"native": "ghrun:9200", "mode": "new"})
        attempt["occurred_at"] = iso(now - timedelta(days=1))
        merged = fleet_event("pr.merged", key="pr/42/9200/merged", anchor=anchor, payload={"repo": "app", "pr": 9200})
        merged["source"]["adapter"] = "gh-pr"
        merged["occurred_at"] = iso(now - timedelta(hours=20))
        self.receipts([start, attempt, merged, job("crew-job", "daily 06:00", at=now - timedelta(hours=5), result="filed", ghost="reviewer",
                                                   ghost_role="scout", model_tier="local", occurred=iso(now - timedelta(hours=4)))])
        status, answer = self.get("/v1/crew?companies=bromigos")
        self.assertEqual(status, 200, answer)
        fandroid = next(c for c in answer["crew"] if c["ghost"] == "builder")
        self.assertEqual((fandroid["company"], fandroid["roles"], fandroid["cost_tier"]), ("bromigos", ["coder"], "subscription"))
        self.assertGreaterEqual(fandroid["week"]["merged"], 1)
        self.assertGreaterEqual(fandroid["week"]["attempts"], 1)
        self.assertEqual(fandroid["success_rate"], 1.0)
        scout = next(c for c in answer["crew"] if c["ghost"] == "reviewer")
        self.assertIn("crew-job", scout["schedules"])
        self.assertIn("scout", scout["roles"])
        self.assertEqual((scout["week"]["runs"], scout["success_basis"]), (1, "1 of 1 runs filed, last 30 days"))
        self.assertEqual({c["company"] for c in answer["crew"]}, {"bromigos"})


if __name__ == "__main__":
    unittest.main()
