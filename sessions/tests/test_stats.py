"""The dashboards' statistics: `GET /v1/stats` (docs/sessions.md,
"Statistics").

Like the other store tests: the first part needs only the store's
dependencies, the second a Postgres (SESSIONS_TEST_DSN). The companies,
repositories, people and tickets here are made up."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
from datetime import date, datetime, time, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import overview as O  # noqa: E402
import stats as X  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import sessionids as ids  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OUTSIDER, OWNER, VIEWER, DatabaseCase  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

UTC = timezone.utc
PT, BERLIN = "America/Los_Angeles", "Europe/Berlin"
HOUR = timedelta(hours=1)


def iso(moment):
    return O.iso(moment)


# ------------------------------------------------------------------ no database

class FleetShapeTest(unittest.TestCase):
    """The fleet row's shape from the readings (stats.fleet_of, fleet_block):
    a number the store has no reading for is null, never a zero."""

    NOW = datetime(2026, 12, 2, 20, 0, tzinfo=UTC)

    def test_one_company(self):
        at = self.NOW - timedelta(minutes=12)
        latest = (at, {"slots": {"in_use": 1, "capacity": 2}, "runners": [{"set": "lane", "label": "lab", "running": 1, "queued": 0}]})
        ticks = [(at, {"ok": True, "act": "success", "started": 1, "ready": 4}), (at - timedelta(minutes=10), {"ok": False})]
        row = X.fleet_of("example-co", self.NOW, ticks, latest)
        self.assertEqual((row["as_of"], row["age_s"], row["slots"]), (iso(at), 720, {"in_use": 1, "capacity": 2}))
        self.assertEqual(row["runners"], [{"set": "lane", "label": "lab", "running": 1, "queued": 0, "max": None, "max_as_of": None}])
        self.assertEqual([(t["ok"], t["started"], t["ready"]) for t in row["ticks"]], [(False, None, None), (True, 1, 4)], "oldest first")
        empty = X.fleet_of("quiet-co", self.NOW, [], None)
        self.assertEqual((empty["slots"], empty["runners"], empty["ticks"], empty["as_of"]), ({"in_use": None, "capacity": None}, [], [], None))

    def test_the_sum(self):
        at = self.NOW - timedelta(minutes=5)
        one = X.fleet_of("a-co", self.NOW, [(at, {"ok": True})], (at, {"slots": {"in_use": 2, "capacity": 2}, "runners": [
            {"set": "lane", "label": "lab", "running": 2, "queued": 0, "max": 3, "max_as_of": "2026-12-02T19:20:00Z"}]}))
        two = X.fleet_of("b-co", self.NOW, [], (at, {"slots": {"in_use": 0, "capacity": 4}, "runners": [
            {"set": "lane", "label": "lab", "running": 0, "queued": 1}, {"set": "amd64", "label": "lab-amd64", "running": 1, "queued": 0}]}))
        block = X.fleet_block([one, two, X.fleet_of("c-co", self.NOW, [], None)], self.NOW)
        self.assertEqual(block["slots"], {"in_use": 2, "capacity": 6})
        self.assertEqual([(r["label"], r["running"], r["queued"], r["max"], r["companies"]) for r in block["runners"]],
                         [("lab", 2, 1, 3, ["a-co", "b-co"]), ("lab-amd64", 1, 0, None, ["b-co"])])
        self.assertEqual(block["missing"], [{"company": "c-co", "reason": "no fleet reading received from its tick"}])
        self.assertEqual(block["since"], iso(self.NOW - X.FLEET_TICKS))
        self.assertTrue(block["nulls"]["max"])
        none = X.fleet_block([X.fleet_of("c-co", self.NOW, [], None)], self.NOW)
        self.assertEqual((none["state"], none["slots"], none["runners"], none["ticks"]), ("unavailable", {"in_use": None, "capacity": None}, [], []))
        self.assertTrue(none["reason"] and none["needs"])

    def test_the_payload_allowlist(self):
        payload = {"run_id": 7, "at": "2026-12-02T19:50:00Z", "ok": True, "act": "success", "started": 1, "ready": 2,
                   "slots": {"in_use": 1, "capacity": 2}, "runners": [{"set": "lane", "label": "lab", "running": 1, "queued": 0, "max": 3,
                                                                       "max_as_of": "2026-12-02T19:20:00Z"}]}
        self.assertEqual(S._payload("fleet.tick", payload), payload)
        slowed = dict(payload, self_starts="The system starts fewer tickets of its own for now.")
        self.assertEqual(S._payload("fleet.tick", slowed), slowed)
        self.assertIsNone(S.sources.check_fleet(payload, "wakes:engine", "wakes/tick/7/fleet"))
        self.assertEqual(S.sources.check_fleet(payload, "wakes:engine", "wakes/tick/8/fleet"), "fleet_key_names_another_tick")
        self.assertEqual(S.sources.check_fleet(payload, "accounts:claude", "wakes/tick/7/fleet"), "fleet_key_names_another_tick")
        self.assertEqual(S.sources.check_fleet(dict(payload, at=None), "wakes:engine", "wakes/tick/7/fleet"), "fleet_needs_at")
        self.assertEqual(S.sources.check_fleet(dict(payload, ready=-1, started=None), "wakes:engine", "wakes/tick/7/fleet"), "fleet_not_valid")
        with self.assertRaises(S.Invalid):
            S._payload("fleet.tick", dict(payload, words="anything"))
        self.assertIn("fleet.tick", S.PROFILES["relay"]["types"])
        self.assertEqual(S.sources.ADAPTERS["fleet.tick"], "wakes")


class DefinitionTest(unittest.TestCase):
    def test_what_a_state_waits_on(self):
        self.assertEqual(X.classify_wait({"lane": "working", "next_actor": "ghost"}), "ghost")
        self.assertEqual(X.classify_wait({"lane": "working", "next_actor": "reviewer", "phrase": "Reviewing"}), "review")
        self.assertEqual(X.classify_wait({"lane": "waiting", "next_actor": "reviewer", "waiting_on": "reviewer"}), "review")
        self.assertEqual(X.classify_wait({"lane": "waiting", "next_actor": "quota"}), "queue")
        self.assertEqual(X.classify_wait({"lane": "waiting", "waiting_on": "free_slot"}), "queue")
        self.assertEqual(X.classify_wait({"lane": "waiting", "waiting_on": "account_reset"}), "queue")
        self.assertEqual(X.classify_wait({"lane": "waiting", "phrase": "Queued · no free work slot"}), "queue")
        self.assertEqual(X.classify_wait({"lane": "needs_you", "next_actor": "owner"}), "person")
        self.assertEqual(X.classify_wait({"lane": "proposed"}), "person")
        self.assertEqual(X.classify_wait({"lane": "waiting", "waiting_on": "other"}), "ghost")
        self.assertEqual(X.classify_wait({}), "ghost")

    def test_verdicts_and_rounds(self):
        gate = {"reviewer": "gate"}
        self.assertTrue(X.passes({**gate, "verdict": "approve", "risk": "low"}))
        self.assertFalse(X.passes({**gate, "verdict": "approve", "risk": "medium"}))
        self.assertFalse(X.decisive({**gate, "verdict": "unavailable"}))
        self.assertFalse(X.decisive({"reviewer": "checks", "verdict": "request_changes"}))
        self.assertFalse(X.decisive({**gate, "verdict": "request_changes", "error": "checks"}))
        t = datetime(2026, 11, 20, tzinfo=UTC)
        verdicts = [(t, {**gate, "verdict": "unavailable", "sha": "a"}),
                    (t + HOUR, {**gate, "verdict": "request_changes", "risk": "low", "sha": "a"}),
                    (t + 2 * HOUR, {**gate, "verdict": "approve", "risk": "low", "sha": "b"}),
                    (t + 3 * HOUR, {"reviewer": "second", "verdict": "request_changes", "risk": "low", "sha": "b"}),
                    (t + 4 * HOUR, {**gate, "verdict": "approve", "risk": "low", "sha": "c"})]
        # The gate and the second reviewer on one commit are one round, which
        # fails if either asks for changes; `unavailable` is no round.
        self.assertEqual(X.rounds_of(verdicts), [(t + HOUR, False), (t + 2 * HOUR, False), (t + 4 * HOUR, True)])

    def test_percentiles_are_values_that_occurred(self):
        self.assertIsNone(X.percentile([], 0.5))
        self.assertEqual(X.percentile([7200, 10800], 0.5), 7200)
        self.assertEqual(X.percentile([7200, 10800], 0.9), 10800)
        self.assertEqual(X.percentile(list(range(1, 101)), 0.9), 90)
        self.assertEqual(X.percentile([5], 0.9), 5)

    def test_waits_between(self):
        t = datetime(2026, 11, 20, 10, tzinfo=UTC)
        states = [(t - HOUR, {"lane": "waiting", "waiting_on": "free_slot"}), (t + HOUR, {"lane": "working", "next_actor": "ghost"}),
                  (t + 2 * HOUR, {"lane": "working", "next_actor": "reviewer"}), (t + 3 * HOUR, {"lane": "needs_you"}),
                  (t + 9 * HOUR, {"lane": "done"})]
        got = X.waits_between(states, t, t + 5 * HOUR)
        # The state in force at the start counts from the start; states after the end do not count.
        self.assertEqual(got, {"queue": 3600, "ghost": 3600, "review": 3600, "person": 7200})
        self.assertIsNone(X.waits_between([], t, t + HOUR))
        self.assertIsNone(X.waits_between([(t + 2 * HOUR, {})], t, t + HOUR))
        # Before the first state the store holds, nothing says it waited.
        self.assertEqual(X.waits_between([(t + HOUR, {"lane": "needs_you"})], t, t + 2 * HOUR), {"queue": 0, "review": 0, "person": 3600, "ghost": 3600})

    def test_cache(self):
        clock = [0.0]
        cache = X.Cache(seconds=60, size=2, clock=lambda: clock[0])
        cache.put("a", 1)
        self.assertEqual(cache.get("a"), 1)
        clock[0] = 59.9
        self.assertEqual(cache.get("a"), 1)
        clock[0] = 60
        self.assertIsNone(cache.get("a"))
        cache.put("a", 1)
        cache.put("b", 2)
        cache.put("c", 3)
        self.assertIsNone(cache.get("a"))   # the oldest goes first
        self.assertEqual((cache.get("b"), cache.get("c")), (2, 3))


class WindowTest(unittest.TestCase):
    def test_local_days(self):
        now = datetime(2026, 11, 30, 18, tzinfo=UTC)   # Mon 10:00 PST
        w = X.Window(PT, now, 28, "day")
        self.assertEqual(iso(w.start), "2026-11-02T08:00:00Z")   # local midnight, 28 days before today
        keys = w.keys()
        self.assertEqual((len(keys), keys[0], keys[-1]), (29, date(2026, 11, 2), date(2026, 11, 30)))
        self.assertTrue(w.partial(date(2026, 11, 30)))
        self.assertFalse(w.partial(date(2026, 11, 29)))
        # 23:30 local is the next day in UTC: it stays on its local day.
        self.assertEqual(w.key_of(datetime(2026, 11, 29, 7, 30, tzinfo=UTC)), date(2026, 11, 28))
        self.assertEqual(w.key_of(datetime(2026, 11, 29, 8, 30, tzinfo=UTC)), date(2026, 11, 29))
        self.assertFalse(w.inside(w.start - timedelta(seconds=1)))
        self.assertTrue(w.inside(w.start))

    def test_across_the_autumn_change(self):
        # PDT ends on 2026-11-01: that day is 25 hours long, and midnight
        # after it is 08:00Z, not 07:00Z.
        now = datetime(2026, 11, 3, 18, tzinfo=UTC)
        w = X.Window(PT, now, 7, "day")
        self.assertEqual(iso(w.start), "2026-10-27T07:00:00Z")
        self.assertEqual(w.key_of(datetime(2026, 11, 2, 7, 30, tzinfo=UTC)), date(2026, 11, 1))   # 23:30 PST
        self.assertEqual(w.key_of(datetime(2026, 11, 2, 8, 0, tzinfo=UTC)), date(2026, 11, 2))
        self.assertEqual(w.key_of(datetime(2026, 11, 1, 7, 30, tzinfo=UTC)), date(2026, 11, 1))   # 00:30 PDT
        self.assertEqual(iso(w.midnight(date(2026, 11, 2))), "2026-11-02T08:00:00Z")

    def test_weeks_run_monday_to_sunday(self):
        now = datetime(2026, 11, 30, 18, tzinfo=UTC)   # a Monday
        self.assertFalse(X.Window(PT, now, 28, "week").partial(date(2026, 11, 2)))   # the first day is a Monday: a whole week
        w = X.Window(PT, now, 30, "week")   # from Saturday 2026-10-31
        keys = w.keys()
        self.assertEqual(keys[0], date(2026, 10, 26))  # the Monday of the first day's week
        self.assertEqual(keys[-1], date(2026, 11, 30))
        self.assertTrue(all(k.weekday() == 0 for k in keys))
        self.assertTrue(w.partial(keys[0]) and w.partial(keys[-1]))
        self.assertFalse(w.partial(date(2026, 11, 16)))
        # Sunday 23:30 local is Monday in UTC: it stays in its own week.
        self.assertEqual(w.key_of(datetime(2026, 11, 30, 7, 30, tzinfo=UTC)), date(2026, 11, 23))


class RouteShapeTest(unittest.TestCase):
    def test_stats_is_an_overview_read(self):
        self.assertIn(["stats"], S.OVERVIEW_ROUTES)
        self.assertEqual(S._route_method(["stats"]), "GET")
        cfg = T.config("/nonexistent")
        self.assertEqual(S._scope_of(cfg, "GET", ["stats"]), cfg.scope)   # lab:read, as every read


# ------------------------------------------------------------------ database

REPO_A, REPO_N = 42, 77


def stats_config(token_dir: str) -> S.Config:
    """Three made-up companies: the owner in all of them, a member and a
    viewer in the first, an outsider who is a member of the second only."""
    return S.parse_config(json.dumps({
        "tenants": {
            "example-co": {"name": "Example Co", "members": [{"sub": OWNER, "role": "owner"}, {"sub": MEMBER, "role": "member"},
                                                             {"sub": VIEWER, "role": "viewer"}]},
            "night-block": {"name": "Night Block", "members": [{"sub": OWNER, "role": "owner"}, {"sub": OUTSIDER, "role": "member"}]},
            "quiet-co": {"name": "Quiet Co", "members": [{"sub": OWNER, "role": "owner"}]},
        },
        "writers": {
            "broker": {"profile": "relay", "token_file": f"{token_dir}/writer_broker", "tenants": ["example-co", "night-block", "quiet-co"]},
            "broker-ghosts": {"profile": "ghost", "token_file": f"{token_dir}/writer_broker_ghosts", "tenants": ["example-co"]},
        },
        "readers": {
            "board": {"profile": "board", "token_file": f"{token_dir}/reader_board", "tenants": ["example-co"]},
            "bridge": {"profile": "bridge", "token_file": f"{token_dir}/reader_bridge", "tenants": ["example-co"], "subs": [OWNER]},
        },
        "ghost_ids": T.GHOST_IDS,
        "resolution_key_file": f"{token_dir}/resolution_key",
    }))


class Scene:
    """Builds events for one company's made-up repository."""

    def __init__(self, tenant: S.Tenant, repo_id: int, repo: str, org: str = "example-org"):
        self.tenant, self.repo_id, self.repo, self.org = tenant, repo_id, repo, org
        self.n = 0

    def key(self) -> str:
        self.n += 1
        return f"9{self.repo_id}/{self.n}"

    def anchor(self, issue: int) -> str:
        return f"github:{self.repo_id}#{issue}"

    def sid(self, issue: int) -> str:
        return ids.session_id(self.tenant.id, self.anchor(issue))

    def event(self, kind, issue, at, payload, adapter="gh-ledger", key=None, **more):
        return {"type": kind, "session": {"anchor": self.anchor(issue), "kind": "fleet_task", "title": f"Ticket {issue} of {self.repo}",
                                          "display": f"{self.org}/{self.repo}#{issue}"},
                "occurred_at": iso(at), "actor": {"kind": "planner", "id": "tick"}, "source": {"adapter": adapter, "key": key or self.key()},
                "class": "index", "payload": {"repo": self.repo, "repo_id": self.repo_id, "issue": issue, **payload}, **more}

    def start(self, issue, at, mode="new", run=None):
        run = run or (500000 + self.n)
        payload = {"mode": mode, "run_id": run, "number": 1}
        if mode == "review":
            payload.update(workflow="review", kind="review")
        return self.event("attempt.started", issue, at, payload, attempt={"native": f"ghrun:{run}", "mode": mode})

    def state(self, issue, at, lane, phrase, actor=None, origin=None, waiting_on=None):
        digest = hashlib.sha256(f"{issue}|{iso(at)}|{lane}|{phrase}".encode()).hexdigest()
        payload = {"lane": lane, "phrase": phrase, "next_actor": actor, "origin": origin, "waiting_on": waiting_on}
        event = self.event("state.changed", issue, at, {k: v for k, v in payload.items() if v is not None}, adapter="feed",
                           key=f"state/{self.sid(issue)}/{digest}")
        event["actor"] = {"kind": "system", "id": "tick"}
        return event

    def verdict(self, issue, at, verdict, risk="low", sha="a", reviewer="gate"):
        return self.event("review.verdict", issue, at, {"reviewer": reviewer, "verdict": verdict, "risk": risk, "sha": sha * 40})

    def pr(self, issue, at, number, word="merged"):
        return self.event(f"pr.{word}", issue, at, {"pr": number, "display": f"{self.org}/{self.repo}#{number}", "title": f"Change for {issue}"},
                          adapter="gh-pr", key=f"pr/{self.repo_id}/{number}/{word}")

    def ghost(self, issue, at, ghost_id):
        return self.event("ghost.assigned", issue, at, {"id": ghost_id, "assigned_by": "rotation"})

    def ref(self, issue, at, ref):
        event = self.event("ref.added", issue, at, {})
        event["payload"] = {"provider": "plane", "native_kind": "ref", "native_id": ref, "display": ref, "confidence": "exact"}
        return event


def catalog(job_id, when, tz, occurred, last=None, **more):
    payload = {"id": job_id, "title": more.pop("title", job_id.replace("-", " ").title()), "when": when, "timezone": tz, "kind": more.pop("kind", "digest"),
               "ghost": "gatekeeper", "tools": ["github-read"], "may_file": 0, "auto_start": False, "visibility": "any", "model_tier": "local", "enabled": True,
               "last_run": last, **more}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {"type": "schedule.changed", "session": {"anchor": f"schedule:{job_id}", "kind": "schedule", "title": payload["title"]},
            "occurred_at": iso(occurred), "actor": {"kind": "planner", "id": "tick"}, "source": {"adapter": "catalog", "key": f"schedule/{job_id}/{digest}"},
            "class": "index", "payload": payload}


def tracked(kind, payload, occurred, project="EXA"):
    payload = {"tracker": "plane", "project": project, **payload, "pass": "pass-1"}
    record = {k: v for k, v in payload.items() if k != "pass"}
    digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()
    what = kind.split(".", 1)[1]
    key = f"tracker/plane/{project}/synced/{digest}" if what == "synced" else f"tracker/plane/{project}/{what}/{payload[what]}/{digest}"
    return {"type": kind, "session": {"anchor": f"tracker:plane/{project}", "kind": "tracker", "title": f"Tracker {project}"},
            "occurred_at": iso(occurred), "actor": {"kind": "planner", "id": "tick"}, "source": {"adapter": "tracker", "key": key}, "class": "index",
            "payload": payload}


def tracker_item(native, ref, occurred, group="unstarted", labels=None, cycle=None, modules=None, intake=None):
    return tracked("tracker.item", {"item": native, "ref": ref, "title": f"Item {ref}", "state": "Todo", "group": group, "priority": "medium",
                                    "assignees": [], "labels": labels or [], "cycle": cycle, "modules": modules or [], "intake": intake,
                                    "url": f"https://tracker.example/exa/browse/{ref}/"}, occurred)


def local(tz: str, day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=ZoneInfo(tz)).astimezone(UTC)


class StatsCase(DatabaseCase):
    @classmethod
    def setUpClass(cls):
        original = T.config
        T.config = stats_config
        try:
            super().setUpClass()
        finally:
            T.config = original
        cls.now = datetime.now(UTC).replace(microsecond=0)
        cls.example, cls.night, cls.quiet = (cls.config.tenants[s] for s in ("example-co", "night-block", "quiet-co"))

    def setUp(self):
        self.reader.stats_cache.clear()
        self.service.stats_cache.clear()

    def receipts(self, events, tenant):
        out = []
        for n in range(0, len(events), 100):
            status, answer = self.post(events[n:n + 100], tenant=tenant)
            self.assertEqual(status, 200, answer)
            for receipt in answer["receipts"]:
                self.assertIn(receipt["status"], ("appended", "unchanged"), receipt)
            out.extend(answer["receipts"])
        return out

    def svc(self, path):
        answer = self.service.handle("GET", path, {"authorization": f"Bearer {self.tokens['reader_board']}"}, "192.0.2.3")
        return answer[0], answer[1]


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class EmptyStoreTest(StatsCase):
    def test_an_empty_store(self):
        status, answer = self.get("/v1/stats")
        self.assertEqual(status, 200, answer)
        self.assertEqual([c["slug"] for c in answer["companies"]], ["example-co", "night-block", "quiet-co"])
        self.assertEqual(answer["window"]["days"], 28)
        self.assertEqual(answer["window"]["timezone"], "UTC")
        self.assertEqual({w["timezone_source"] for w in answer["window"]["by_company"].values()}, {"default"})
        self.assertIsNone(answer["window"]["by_company"]["example-co"]["history_from"])
        series = answer["landed"]["series"]
        self.assertEqual(len(series), 3 * 29)
        self.assertTrue(all(b["count"] == 0 and b["items"] == [] for b in series))
        self.assertEqual(answer["landed"]["merged"]["count"], 0)
        self.assertEqual(answer["landed"]["merge_rate"], {"merged": 0, "finished": 0, "rate": None, "basis": answer["landed"]["merge_rate"]["basis"]})
        self.assertEqual(answer["landed"]["shipped"]["state"], "unavailable")
        self.assertEqual((answer["cycle_time"]["count"], answer["cycle_time"]["p50_s"], answer["cycle_time"]["p90_s"]), (0, None, None))
        self.assertEqual((answer["review"]["first_pass"]["reviewed"], answer["review"]["first_pass"]["rate"]), (0, None))
        self.assertEqual(answer["review"]["rounds_after_first"], [])
        self.assertEqual((answer["review"]["stuck"]["started"]["count"], answer["review"]["stuck"]["rate"]), (0, None))
        self.assertEqual(answer["origin"]["started"], 0)
        self.assertEqual(answer["schedules"]["jobs"], [])
        self.assertEqual(answer["schedules"]["last_run_ok"]["rate"], None)
        for block in ("projects", "roadmap", "accounts"):
            self.assertEqual(answer[block]["state"], "unavailable", block)
            self.assertTrue(answer[block]["reason"], block)
        self.assertEqual(answer["accounts"]["accounts"], [])
        self.assertEqual(answer["landed"]["shipped"]["series"][0]["count"], 0)
        self.assertEqual(answer["waiting_on_you"]["count"], 0)
        self.assertIsNone(answer["waiting_on_you"]["oldest"])

    def test_bad_queries(self):
        for query in ("days=6", "days=91", "days=x", "bucket=month", "extra=1", "days=28&days=7", "companies=a%20b"):
            self.assertEqual(self.get(f"/v1/stats?{query}")[0], 400, query)
        self.assertEqual(self.get("/v1/stats?days=7&bucket=week")[0], 200)
        self.assertEqual(self.get("/v1/stats?days=90")[0], 200)

    def test_sign_in_and_scope(self):
        self.assertEqual(self.reader.handle("GET", "/v1/stats", {}, "192.0.2.2")[0], 401)
        # A token without lab:read does not sign in to the people's port at all.
        self.assertEqual(self.get("/v1/stats", token=KEYS.token(scp=("openid",)))[0], 401)
        self.assertEqual(self.reader.handle("POST", "/v1/stats", {"authorization": f"Bearer {KEYS.token()}"}, "192.0.2.2", b"{}")[0], 405)
        # A service token is not a person's, and a person's is not a service's.
        self.assertEqual(self.reader.handle("GET", "/v1/stats", {"authorization": f"Bearer {self.tokens['reader_board']}"}, "192.0.2.2")[0], 401)
        self.assertEqual(self.service.handle("GET", "/v1/svc/stats", {"authorization": f"Bearer {KEYS.token()}"}, "192.0.2.3")[0], 401)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class StatsTest(StatsCase):
    """One store with three companies' worth of made-up history."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = cls.now
        cls.t0 = t0 = now - timedelta(days=3)
        a = cls.a = Scene(cls.example, REPO_A, "app")
        today_pt = now.astimezone(ZoneInfo(PT)).date()
        cls.today_pt = today_pt

        # The tracker's index (its time zone is the company's): a cycle whose
        # numbers changed twice, a module, items behind them, a proposal.
        cyc, mod = "c4", "m1"
        tracker_events = [
            tracked("tracker.cycle", {"cycle": cyc, "name": "Cycle 4", "start": (today_pt - timedelta(days=3)).isoformat(),
                                      "end": (today_pt + timedelta(days=4)).isoformat(), "total": 10, "done": 0}, local(PT, today_pt - timedelta(days=3), 12)),
            tracked("tracker.module", {"module": mod, "name": "Settings", "status": "in-progress", "target": (today_pt + timedelta(days=20)).isoformat(),
                                       "total": 20, "done": 5}, local(PT, today_pt - timedelta(days=3), 12)),
            tracker_item("i5", "EXA-5", local(PT, today_pt - timedelta(days=3), 12), group="completed", labels=["agent-filed"], cycle=cyc),
            tracker_item("i6", "EXA-6", local(PT, today_pt - timedelta(days=3), 12), group="started", cycle=cyc),
            tracker_item("i7", "EXA-7", local(PT, today_pt - timedelta(days=3), 12), modules=["Settings"]),
            tracker_item("i9", "EXA-9", now - timedelta(days=2), intake="pending"),
            tracked("tracker.cycle", {"cycle": cyc, "name": "Cycle 4", "start": (today_pt - timedelta(days=3)).isoformat(),
                                      "end": (today_pt + timedelta(days=4)).isoformat(), "total": 12, "done": 3}, local(PT, today_pt - timedelta(days=1), 12)),
            tracked("tracker.synced", {"complete": False, "items": 4, "cycles": 1, "modules": 1, "timezone": PT}, now - HOUR),
        ]
        cls.receipts_of = {}
        events = [
            # A: reviewed twice (changes asked, then approved), two hours with the review model, merged.
            a.start(11, t0 - HOUR, mode="review"),
            a.ghost(11, t0, "builder"),
            a.start(11, t0),
            a.state(11, t0, "working", "Writing", "ghost", origin="owner"),
            a.state(11, t0 + HOUR, "working", "Reviewing", "reviewer", origin="owner"),
            a.verdict(11, t0 + 2 * HOUR, "request_changes", sha="a"),
            a.state(11, t0 + 2 * HOUR, "working", "Writing · fix round 2 of 2", "ghost", origin="owner"),
            a.state(11, t0 + 3 * HOUR, "working", "Reviewing again", "reviewer", origin="owner"),
            a.verdict(11, t0 + 4 * HOUR, "approve", sha="b"),
            a.state(11, t0 + 4 * HOUR, "working", "Publishing", "ghost", origin="owner"),
            a.pr(11, t0 + 5 * HOUR, 101),
            # B: a job's ticket, approved the first time by both seats, merged.
            a.start(12, t0 + timedelta(days=1)),
            a.state(12, t0 + timedelta(days=1), "working", "Writing", "ghost", origin="schedule"),
            a.verdict(12, t0 + timedelta(days=1, hours=1), "approve", sha="c"),
            a.verdict(12, t0 + timedelta(days=1, hours=1, minutes=10), "approve", sha="c", reviewer="second"),
            a.pr(12, t0 + timedelta(days=1, hours=2), 102),
            # C: the review model did not answer (no round), then stuck.
            a.start(13, t0 + timedelta(days=1, hours=3)),
            a.state(13, t0 + timedelta(days=1, hours=3), "working", "Writing", "ghost", origin="owner"),
            a.verdict(13, t0 + timedelta(days=1, hours=3, minutes=30), "unavailable", sha="d"),
            a.state(13, t0 + timedelta(days=1, hours=4), "needs_you", "Stuck · reviewed twice", "owner", origin="owner"),
            # D: a ghost's proposal from the tracker, approved with risk medium (not a pass).
            a.start(14, t0 + timedelta(days=2)),
            a.state(14, t0 + timedelta(days=2), "working", "Writing", "ghost", origin="plane"),
            a.ref(14, t0 + timedelta(days=2), "EXA-5"),
            a.verdict(14, t0 + timedelta(days=2, hours=1), "approve", risk="medium", sha="e"),
            # E: a person's tracker item, closed without a merge.
            a.start(15, t0 + timedelta(days=2)),
            a.state(15, t0 + timedelta(days=2), "working", "Writing", "ghost", origin="plane"),
            a.ref(15, t0 + timedelta(days=2), "EXA-6"),
            a.pr(15, t0 + timedelta(days=2, hours=1), 105, word="closed"),
            # F: from the tracker, but no item to say who wrote it.
            a.start(16, t0 + timedelta(days=2)),
            a.state(16, t0 + timedelta(days=2), "working", "Writing", "ghost", origin="plane"),
            # G: before the window.
            a.start(17, now - timedelta(days=40)),
            a.pr(17, now - timedelta(days=39), 107),
            # H: merged with no work start the store knows of.
            a.pr(18, t0 + timedelta(days=2, hours=2), 108),
            # I: stuck, but triage made it the coordinator's.
            a.start(19, t0 + timedelta(days=2)),
            a.state(19, t0 + timedelta(days=2, hours=1), "needs_you", "Stuck · the coordinator's", "owner", origin="owner"),
        ]
        cls.receipts_of["example"] = cls._post(cls, tracker_events + events, "example-co")
        # The triage builder's `owner_level` on the snapshot (as the tick will send it).
        import psycopg
        from psycopg.types.json import Jsonb
        with psycopg.connect(cls.conninfo, autocommit=True) as conn:
            snap = conn.execute("SELECT snapshot FROM session WHERE tenant_id = %s AND id = %s", (cls.example.id, a.sid(19))).fetchone()[0]
            conn.execute("UPDATE session SET snapshot = %s WHERE tenant_id = %s AND id = %s", (Jsonb({**snap, "owner_level": False}), cls.example.id,
                                                                                               a.sid(19)))
        # A request a ghost asks on C (the owner may answer it).
        headers = {"authorization": f"Bearer {cls.tokens['writer_broker_ghosts']}", "session-tenant": "example-co", "session-anchor": a.anchor(13)}
        body = {"category": "direction", "question": "Which parser should we keep?", "scope": "pick one of two parsers",
                "options": [{"id": "old", "label": "Keep the old one", "effect": "keep it", "kind": "choose"},
                            {"id": "none", "label": "Neither", "effect": "drop both", "kind": "decline"}],
                "recommendation": None, "expires_at": iso(now + timedelta(days=2)), "continue": True}
        ask = {"type": "request.opened", "session": {"anchor": a.anchor(13), "kind": "fleet_task"}, "occurred_at": iso(now),
               "actor": {"kind": "ghost", "id": "builder"}, "source": {"adapter": "ghost", "key": "run/555.1/q1"}, "class": "work", "payload": body}
        status, answer, *_ = cls.writer.handle("POST", "/v1/append", headers, "192.0.2.3", json.dumps({"schema": 1, "events": [ask]}).encode())
        assert status == 200 and answer["receipts"][0]["status"] == "appended", answer

        # The job catalog: a weekday job that ran on time, late, failed, and missed the rest;
        # and the project keeper, with its readings (it has not run yet).
        when = "weekdays 07:00"
        registered = now - timedelta(days=12)
        times = O.occurrences(when, PT, registered + HOUR, now - 4 * HOUR)
        cls.job_times = times
        runs = [(times[0] + timedelta(minutes=7), "filed"), (times[1] + timedelta(minutes=45), "filed"), (times[2] + timedelta(minutes=8), "failed"),
                (times[3] + timedelta(minutes=5), "filed")]
        jobs = [catalog("morning-brief", when, PT, registered)]
        for at, result in runs:
            jobs.append(catalog("morning-brief", when, PT, at + timedelta(minutes=10),
                                last={"at": iso(at), "result": result, "words": "digest only", "url": None, "digest_url": None, "tickets": 0}))
        jobs.append(catalog("project-keeper", "daily 05:40", PT, now - timedelta(days=1), kind="doctor",
                            projects=[{"project": "app", "status": "ok", "overall": "healthy", "ci": "green", "open_bugs": 3, "days_since_release": 4,
                                       "docs_gaps": 2, "checked_at": iso(now - 2 * HOUR)}]))
        cls._post(cls, jobs, "example-co")

        # Night Block: no tracker; its jobs say Berlin. Merges just either side of local midnight.
        n = cls.n = Scene(cls.night, REPO_N, "site", org="night-org")
        today_b = now.astimezone(ZoneInfo(BERLIN)).date()
        monday = today_b - timedelta(days=today_b.weekday() + 7)
        cls.night_marks = {
            "late": local(BERLIN, today_b - timedelta(days=2), 23, 30), "early": local(BERLIN, today_b - timedelta(days=1), 0, 30),
            "sunday": local(BERLIN, monday - timedelta(days=1), 23, 30), "monday": local(BERLIN, monday, 0, 30),
        }
        cls.night_days = {"late": today_b - timedelta(days=2), "early": today_b - timedelta(days=1), "sunday": monday - timedelta(days=7),
                          "monday": monday}
        night = [catalog("night-recap", "fri 18:00", BERLIN, now - timedelta(days=1))]
        for number, (name, at) in enumerate(sorted(cls.night_marks.items()), start=201):
            night.append(n.pr(number, at, number))
        cls._post(cls, night, "night-block")

        # Quiet Co: work started, nothing merged.
        q = cls.q = Scene(cls.quiet, 88, "tool", org="quiet-org")
        cls._post(cls, [q.start(1, now - timedelta(days=1)), q.state(1, now - timedelta(days=1), "working", "Writing", "ghost", origin="owner")],
                  "quiet-co")

    @staticmethod
    def _post(cls, events, tenant):
        out = []
        for n in range(0, len(events), 100):
            headers = {"authorization": f"Bearer {cls.tokens['writer_broker']}", "session-tenant": tenant}
            status, answer, *_ = cls.writer.handle("POST", "/v1/append", headers, "192.0.2.1", json.dumps({"schema": 1, "events": events[n:n + 100]}).encode())
            assert status == 200, answer
            for receipt in answer["receipts"]:
                assert receipt["status"] in ("appended",), receipt
            out.extend(answer["receipts"])
        return out

    def stats(self, query="", token=None):
        status, answer = self.get(f"/v1/stats{'?' + query if query else ''}", token=token)
        self.assertEqual(status, 200, answer)
        return answer

    def ids_of(self, block) -> set:
        return {i["session_id"] for i in block["items"]}

    def short(self, issue, scene=None) -> str:
        return (scene or self.a).sid(issue)

    # -- what landed ---------------------------------------------------------

    def test_landed_is_merges_in_the_window(self):
        answer = self.stats("companies=example-co")
        landed = answer["landed"]
        self.assertEqual(landed["merged"]["count"], 3)
        self.assertEqual(self.ids_of(landed["merged"]), {self.short(11), self.short(12), self.short(18)})
        self.assertNotIn(self.short(17), json.dumps(answer))   # merged before the window
        self.assertEqual(landed["closed"]["count"], 1)
        self.assertEqual(self.ids_of(landed["closed"]), {self.short(15)})
        self.assertEqual({k: landed["merge_rate"][k] for k in ("merged", "finished", "rate")}, {"merged": 3, "finished": 4, "rate": 0.75})
        # Kept apart: merged is not shipped, and the store cannot say shipped.
        self.assertEqual(landed["shipped"]["state"], "unavailable")
        self.assertTrue(landed["shipped"]["reason"])
        self.assertEqual(sum(b["count"] for b in landed["series"]), 3)
        self.assertEqual(len(landed["series"]), 29)
        by_ghost = {g["ghost"]: g["count"] for g in landed["by_ghost"]}
        self.assertEqual(by_ghost, {"builder": 1, None: 2})
        self.assertEqual([(p["project"], p["count"]) for p in landed["by_project"]], [("example-org/app", 3)])
        item = next(i for i in landed["merged"]["items"] if i["session_id"] == self.short(11))
        self.assertEqual((item["company"], item["kind"], item["pr"], item["open"]), ("example-co", "session", "example-org/app#101",
                                                                                     f"/c/example-co/s/{self.short(11)}"))
        self.assertTrue(item["short_id"].startswith("GS-"))

    def test_buckets_follow_the_companys_local_day_and_week(self):
        answer = self.stats("companies=night-block")
        window = answer["window"]["by_company"]["night-block"]
        self.assertEqual((window["timezone"], window["timezone_source"]), (BERLIN, "schedules"))
        days = {b["at"]: self.ids_of(b) for b in answer["landed"]["series"] if b["count"]}
        for name in ("late", "early"):
            self.assertIn(self.n.sid(200 + 1 + sorted(self.night_marks).index(name)), days[self.night_days[name].isoformat()], name)
        weeks = {b["at"]: self.ids_of(b) for b in self.stats("companies=night-block&bucket=week")["landed"]["series"] if b["count"]}
        for name in ("sunday", "monday"):
            self.assertIn(self.n.sid(200 + 1 + sorted(self.night_marks).index(name)), weeks[self.night_days[name].isoformat()], name)
        self.assertNotEqual(self.night_days["sunday"], self.night_days["monday"])

    # -- cycle time ------------------------------------------------------------

    def test_cycle_time_leaves_out_waits_that_are_not_the_ghosts(self):
        cycle = self.stats("companies=example-co")["cycle_time"]
        self.assertEqual(cycle["count"], 2)
        rows = {c["session_id"]: c for c in cycle["items"]}
        a, b = rows[self.short(11)], rows[self.short(12)]
        # From the first work start (not the earlier review's) to the merge: 5 hours,
        # 2 of them with the review model.
        self.assertEqual(a["started_at"], iso(self.t0))
        self.assertEqual((a["elapsed_s"], a["active_s"]), (5 * 3600, 3 * 3600))
        self.assertEqual(a["waits"], {"queue_s": 0, "review_s": 2 * 3600, "person_s": 0})
        self.assertEqual((b["elapsed_s"], b["active_s"]), (2 * 3600, 2 * 3600))
        self.assertEqual((cycle["p50_s"], cycle["p90_s"]), (2 * 3600, 3 * 3600))
        self.assertEqual((cycle["elapsed_p50_s"], cycle["elapsed_p90_s"]), (2 * 3600, 5 * 3600))
        self.assertEqual(cycle["waits_total"]["review_s"], 2 * 3600)
        # Merged with no start the store knows: not timed, but said.
        self.assertEqual(self.ids_of(cycle["no_start"]), {self.short(18)})
        self.assertEqual(cycle["by_company"][0]["count"], 2)

    # -- review ----------------------------------------------------------------

    def test_first_pass_and_rounds(self):
        review = self.stats("companies=example-co")["review"]
        first = review["first_pass"]
        self.assertEqual(self.ids_of(first["passed"]), {self.short(12)})
        self.assertEqual(self.ids_of(first["failed"]), {self.short(11), self.short(14)})   # changes asked; approved with risk medium
        self.assertEqual((first["reviewed"], first["rate"]), (3, 0.333))
        self.assertNotIn(self.short(13), json.dumps(first))   # only `unavailable`: no round
        rounds = {r["rounds"]: self.ids_of(r) for r in review["rounds_after_first"]}
        self.assertEqual(rounds, {0: {self.short(12)}, 1: {self.short(11)}})

    def test_stuck_over_work_started(self):
        stuck = self.stats("companies=example-co")["review"]["stuck"]
        started = {self.short(i) for i in (11, 12, 13, 14, 15, 16, 19)}
        self.assertEqual(self.ids_of(stuck["started"]), started)
        self.assertEqual(self.ids_of(stuck["stuck"]), {self.short(13), self.short(19)})
        self.assertEqual(stuck["rate"], round(2 / 7, 3))

    def test_origin(self):
        origin = self.stats("companies=example-co")["origin"]
        self.assertEqual(self.ids_of(origin["person_started"]), {self.short(11), self.short(13), self.short(15), self.short(19)})
        self.assertEqual(self.ids_of(origin["self_started"]), {self.short(12), self.short(14)})
        self.assertEqual(self.ids_of(origin["unknown"]), {self.short(16)})
        self.assertEqual(origin["started"], 7)
        for block in ("person_started", "self_started", "unknown"):
            self.assertTrue(origin[block]["basis"])

    # -- schedules, projects, roadmap, accounts --------------------------------

    def test_schedules_agree_with_the_calendar(self):
        answer = self.stats("companies=example-co")
        jobs = {j["id"]: j for j in answer["schedules"]["jobs"]}
        brief = jobs["morning-brief"]
        self.assertEqual((brief["runs"], brief["filed"], brief["failed"]["count"], brief["late"]["count"]), (4, 3, 1, 1))
        self.assertEqual(brief["late"]["runs"][0]["late_s"], 45 * 60)
        self.assertEqual(brief["last"]["result"], "filed")
        start = O.parse_time(answer["window"]["by_company"]["example-co"]["from"])
        cal = O.calendar(self.pool, [(self.example, "owner")], start, datetime.now(UTC), datetime.now(UTC), kinds=("ran",))["items"]
        missed = [i for i in cal if i["schedule_id"] == "morning-brief" and i["state"] == "missed"]
        self.assertEqual(brief["missed"]["count"], len(missed))
        self.assertEqual(brief["missed"]["at"], sorted(i["at"] for i in missed))
        self.assertGreaterEqual(brief["missed"]["count"], 1)
        self.assertEqual(brief["items"][0]["session_id"], ids.session_id(self.example.id, "schedule:morning-brief"))
        self.assertEqual(answer["schedules"]["never_run"], [{"company": "example-co", "id": "project-keeper"}])
        self.assertEqual({k: answer["schedules"]["last_run_ok"][k] for k in ("ok", "of")}, {"ok": 1, "of": 1})

    def test_projects_from_the_keeper(self):
        answer = self.stats()
        projects = answer["projects"]
        self.assertEqual(projects["state"], "ok")
        self.assertEqual(len(projects["projects"]), 1)
        app = projects["projects"][0]
        self.assertEqual((app["company"], app["project"], app["ci"], app["open_bugs"], app["days_since_release"], app["docs_gaps"]),
                         ("example-co", "app", "green", 3, 4, 2))
        self.assertIsNone(app["unreleased_commits"])   # not reported: null, never a guess
        self.assertEqual(app["source"], "Project Keeper")
        self.assertEqual({m["company"] for m in projects["missing"]}, {"night-block", "quiet-co"})

    def test_roadmap_burnup_from_the_trackers_history(self):
        roadmap = self.stats("companies=example-co")["roadmap"]
        self.assertEqual(roadmap["state"], "ok")
        cycle = roadmap["cycles"][0]
        self.assertEqual((cycle["name"], cycle["total"], cycle["done"]), ("Cycle 4", 12, 3))
        today = self.today_pt
        burn = {b["at"]: (b["done"], b["total"]) for b in cycle["burnup"]}
        self.assertEqual(burn[(today - timedelta(days=3)).isoformat()], (0, 10))
        self.assertEqual(burn[(today - timedelta(days=2)).isoformat()], (0, 10))
        self.assertEqual(burn[(today - timedelta(days=1)).isoformat()], (3, 12))
        self.assertEqual(burn[today.isoformat()], (3, 12))
        self.assertEqual({i["ref"] for i in cycle["items"]["items"]}, {"EXA-5", "EXA-6"})
        self.assertEqual(cycle["items_done"], 1)
        module = roadmap["modules"][0]
        self.assertEqual((module["name"], module["total"], module["done"], [i["ref"] for i in module["items"]["items"]]), ("Settings", 20, 5, ["EXA-7"]))

    def test_accounts_say_what_they_need(self):
        accounts = self.stats()["accounts"]
        self.assertEqual(accounts["state"], "unavailable")
        self.assertTrue(accounts["reason"])
        self.assertEqual(accounts["waiting_for_reset"]["count"], 0)

    # -- what waits on the owner ------------------------------------------------

    def test_waiting_on_you_is_the_command_centers_needs_you(self):
        answer = self.stats("companies=example-co")
        waiting = answer["waiting_on_you"]
        status, command = self.get("/v1/command?companies=example-co")
        self.assertEqual(status, 200)
        commanded = {(n["kind"], n.get("session_id"), n.get("short_id")) for n in command["needs_you"]}
        mine = {(w["kind"], w["session_id"], w["short_id"]) for w in waiting["items"]}
        coordinator = ("stuck", self.short(19))
        # Triage's `owner_level: false` never counts as the owner's (the
        # Command Center drops it too once it reads the field).
        self.assertNotIn(coordinator, {(k, s) for k, s, _x in mine})
        listed = coordinator in {(k, s) for k, s, _x in commanded}
        self.assertEqual(waiting["count"], command["counts"]["needs_you"] - (1 if listed else 0))
        self.assertEqual(mine, {c for c in commanded if (c[0], c[1]) != coordinator})
        kinds = waiting["by_kind"]
        self.assertEqual(kinds, {"intake": 1, "request": 1, "stuck": 1})
        stuck = next(w for w in waiting["items"] if w["kind"] == "stuck")
        self.assertEqual(stuck["since"], iso(self.t0 + timedelta(days=1, hours=4)))
        request = next(w for w in waiting["items"] if w["kind"] == "request")
        self.assertEqual(request["request_short_id"], "Q-1")
        self.assertLessEqual(request["waited_s"], 600)
        intake = next(w for w in waiting["items"] if w["kind"] == "intake")
        self.assertEqual(intake["since"], iso(self.now - timedelta(days=2)))
        # The oldest wait is the true oldest of all of them.
        self.assertEqual(waiting["oldest"]["kind"], "intake")
        self.assertEqual(waiting["oldest"]["waited_s"], max(w["waited_s"] for w in waiting["items"]))

    def test_totals_agree_with_the_command_center(self):
        answer = self.stats("companies=example-co&days=7")
        status, command = self.get("/v1/command?companies=example-co&days=7&done_limit=100")
        merged = {d["session_id"] for d in command["done"] if d["kind"] == "merged"}
        closed = {d["session_id"] for d in command["done"] if d["kind"] == "closed"}
        self.assertEqual(self.ids_of(answer["landed"]["merged"]), merged)
        self.assertEqual(self.ids_of(answer["landed"]["closed"]), closed)

    # -- people and companies ----------------------------------------------------

    def test_a_person_sees_only_their_companies(self):
        answer = self.stats(token=KEYS.token(sub=OUTSIDER))
        self.assertEqual([c["slug"] for c in answer["companies"]], ["night-block"])
        text = json.dumps(answer)
        self.assertNotIn("example-co", text)
        self.assertNotIn(self.example.id, text)
        self.assertEqual(answer["landed"]["merged"]["count"], 4)
        # Asking for another's company is the same as asking for none (no oracle).
        other = self.stats("companies=example-co", token=KEYS.token(sub=OUTSIDER))
        self.assertEqual((other["companies"], other["landed"]["merged"]["count"]), ([], 0))
        # A viewer reads (lab:read) and has nothing to answer.
        viewer = self.stats("companies=example-co", token=KEYS.token(sub=VIEWER))
        self.assertEqual(viewer["landed"]["merged"]["count"], 3)
        self.assertNotIn("request", viewer["waiting_on_you"]["by_kind"])

    def test_row_level_security_holds_under_the_code(self):
        # Even asked for another company's rows by id, a read set to one
        # company sees none of the other's.
        with self.pool.connection() as conn, conn.transaction():
            O.as_tenant(conn, self.night.id)
            part = X._one(conn, self.example, "owner", OWNER, datetime.now(UTC), 28, "day", [])
        self.assertEqual(part["landed"]["merged"]["count"], 0)
        self.assertEqual((part["cycle"], part["started"], part["schedules"], part["waiting"]), ([], [], [], []))
        self.assertIsNone(part["history_from"])

    def test_a_business_with_no_merges(self):
        answer = self.stats("companies=quiet-co")
        self.assertEqual(answer["landed"]["merged"]["count"], 0)
        self.assertTrue(all(b["count"] == 0 for b in answer["landed"]["series"]))
        self.assertEqual((answer["cycle_time"]["count"], answer["cycle_time"]["p50_s"]), (0, None))
        self.assertEqual((answer["review"]["stuck"]["started"]["count"], answer["review"]["stuck"]["stuck"]["count"], answer["review"]["stuck"]["rate"]),
                         (1, 0, 0.0))
        self.assertEqual(answer["review"]["first_pass"]["rate"], None)
        self.assertEqual(answer["window"]["by_company"]["quiet-co"]["timezone_source"], "default")
        self.assertEqual(answer["projects"]["state"], "unavailable")
        self.assertEqual(answer["roadmap"]["state"], "unavailable")

    def test_the_service_port(self):
        status, answer = self.svc("/v1/svc/stats")
        self.assertEqual(status, 200, answer)
        self.assertEqual([c["slug"] for c in answer["companies"]], ["example-co"])
        status, command = self.svc("/v1/svc/command")
        # No person: nothing to answer, the rest as the Command Center has it.
        self.assertNotIn("request", answer["waiting_on_you"]["by_kind"])
        listed = any(n["kind"] == "stuck" and n.get("session_id") == self.short(19) for n in command["needs_you"])
        self.assertEqual(answer["waiting_on_you"]["count"], command["counts"]["needs_you"] - (1 if listed else 0))
        self.assertEqual(self.svc("/v1/svc/stats?bucket=month")[0], 400)

    def test_cached_for_a_minute(self):
        first = self.stats("companies=quiet-co")
        q = self.q
        self._post(self, [q.pr(2, datetime.now(UTC) - HOUR, 302)], "quiet-co")
        again = self.stats("companies=quiet-co")
        self.assertIs(again, first)
        self.assertEqual(again["landed"]["merged"]["count"], 0)
        # Another person, another window, another company set: not the same answer.
        self.assertIsNot(self.stats("companies=quiet-co&days=7"), first)
        self.reader.stats_cache.clear()
        self.assertEqual(self.stats("companies=quiet-co")["landed"]["merged"]["count"], 1)

    def test_every_item_opens_without_another_read(self):
        # The desktop's contract: each item is {company, session_id, short_id,
        # title} (a tracker item's session_id is null and its ref is its
        # short_id), for every list in the answer.
        answer = self.stats()
        seen = []

        def walk(value):
            if isinstance(value, dict):
                for key, inner in value.items():
                    if key == "items" and isinstance(inner, list):
                        seen.extend(inner)
                    walk(inner)
            elif isinstance(value, list):
                for inner in value:
                    walk(inner)

        walk(answer)
        self.assertGreater(len(seen), 20)
        for item in seen:
            self.assertTrue({"company", "session_id", "short_id", "title"} <= set(item), item)
            self.assertTrue(item["title"], item)
            self.assertIn(item["company"], ("example-co", "night-block", "quiet-co"))
            if item.get("kind") != "tracker":
                self.assertTrue(item["session_id"].startswith("ses_"), item)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class OldNeedsTest(StatsCase):
    """Work that needs a person stays listed however long ago it last
    changed: a stuck session gets no event while it stays stuck. Only what
    is going on now keeps the 14-day window."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = cls.now
        a = cls.a = Scene(cls.example, REPO_A, "app")
        events = [
            a.start(31, now - timedelta(days=31)),
            a.state(31, now - timedelta(days=30), "needs_you", "Stuck · reviewed twice", "owner", origin="owner"),
            a.state(32, now - timedelta(days=40), "proposed", "Proposed by the lead", "owner", origin="lead"),
            a.start(33, now - timedelta(days=31)),
            a.state(33, now - timedelta(days=30), "working", "Writing", "ghost", origin="owner"),
            a.start(34, now - timedelta(days=1)),
            a.state(34, now - timedelta(days=1), "needs_you", "Stuck · the checks failed", "owner", origin="owner"),
        ]
        StatsTest._post(cls, events, "example-co")

    def needs(self, answer) -> dict:
        return {n.get("session_id"): n for n in answer["needs_you"]}

    def test_the_command_center_keeps_old_needs(self):
        status, answer = self.get("/v1/command?companies=example-co")
        self.assertEqual(status, 200)
        needs = self.needs(answer)
        self.assertEqual(needs[self.a.sid(31)]["kind"], "stuck")
        self.assertEqual(needs[self.a.sid(32)]["kind"], "proposal")
        self.assertIn(self.a.sid(34), needs)
        self.assertEqual(answer["counts"]["needs_you"], 3)
        # What is going on now keeps its window: a working session silent for 30 days is not "now".
        self.assertNotIn(self.a.sid(33), {n["session_id"] for n in answer["now"]})

    def test_the_counts_view_and_the_service_port(self):
        status, counts = self.get("/v1/command?view=counts&companies=example-co")
        self.assertEqual((status, counts["by_company"]["example-co"]["needs_you"]), (200, 3))
        # The Lab board's and the BRODEC bridge's read (the phone's room).
        status, answer = self.svc("/v1/svc/command")
        self.assertEqual(status, 200)
        self.assertTrue({self.a.sid(31), self.a.sid(32), self.a.sid(34)} <= set(self.needs(answer)))
        # Their session list, by lane, has no window either.
        status, page = self.svc("/v1/t/example-co/sessions?lane=needs_you")
        self.assertEqual(status, 200)
        self.assertTrue({self.a.sid(31), self.a.sid(34)} <= {s["session_id"] for s in page["sessions"]})

    def test_stats_waiting_on_you_oldest_first(self):
        status, answer = self.get("/v1/stats?companies=example-co")
        self.assertEqual(status, 200)
        waiting = answer["waiting_on_you"]
        self.assertEqual(waiting["count"], 3)
        self.assertEqual([w["session_id"] for w in waiting["items"]], [self.a.sid(32), self.a.sid(31), self.a.sid(34)])
        self.assertEqual(waiting["oldest"]["session_id"], self.a.sid(32))
        self.assertEqual(waiting["items"][1]["since"], iso(self.now - timedelta(days=30)))
        self.assertGreaterEqual(waiting["items"][1]["waited_s"], 30 * 86400)
        status, service = self.svc("/v1/svc/stats")
        self.assertEqual(service["waiting_on_you"]["count"], 3)


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class SourcesTest(StatsCase):
    """The accounts' usage and the projects' releases, as the tick sends them
    (agentlib/storesources.py), and what the statistics make of them."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from agentlib import storesources
        cls.S = storesources
        now = cls.now
        a, n = cls.a, cls.n = Scene(cls.example, REPO_A, "app"), Scene(cls.night, REPO_N, "site", org="night-org")
        StatsTest._post(cls, [a.start(51, now - timedelta(days=3)), a.pr(51, now - timedelta(days=2), 501),
                              a.start(52, now - timedelta(days=2)), a.pr(52, now - timedelta(hours=20), 502)], "example-co")
        StatsTest._post(cls, [n.pr(61, now - timedelta(days=1), 601)], "night-block")
        cls.release_at = now - timedelta(hours=30)
        cls.shipped = [{"repo": "app", "repo_id": REPO_A, "kind": "release", "id": "v2.0.0", "name": "Release v2.0.0",
                        "url": "https://github.com/example-org/app/releases/tag/v2.0.0", "at": iso(cls.release_at), "previous": "v1.9.0",
                        "prerelease": False, "where": "the app", "complete": True, "commits": 4, "prs": [501, 77]}]

    def feed(self, used=0.184, state="available", until=None, split=None):
        return {"generated_at": iso(datetime.now(UTC).replace(microsecond=0)), "accounts": [
            {"number": 1, "state": "available", "until": None, "utilization": used, "window": "seven_day",
             "resets_at": iso(self.now + timedelta(days=3)), "as_of": iso(self.now - timedelta(hours=2)), **(split or {})},
            {"number": 2, "state": state, "until": until, "utilization": None, "window": None, "resets_at": None, "as_of": None}]}

    def statuses(self, events, tenant="example-co"):
        status, answer = self.post(events, tenant=tenant)
        self.assertEqual(status, 200, answer)
        return [r["status"] if r["status"] != "refused" else r["reason"] for r in answer["receipts"]]

    def test_both_windows_with_how_old_each_reading_is(self):
        # Account 1's week reading is two hours old (the feed's as_of); its five-hour one twenty minutes.
        five = {"five_hour": {"utilization": 0.47, "resets_at": iso(self.now + timedelta(hours=3)), "as_of": iso(self.now - timedelta(minutes=20))}}
        events = self.S.account_events(self.quiet.slug, self.feed(used=0.52, split=five))
        self.assertEqual((events[0]["payload"]["five_hour_pct"], events[0]["payload"]["five_hour_as_of"]), (47, iso(self.now - timedelta(minutes=20))))
        self.assertEqual(self.statuses(events, tenant="quiet-co")[0], "appended")
        self.reader.stats_cache.clear()
        one = self.stats("companies=quiet-co")["accounts"]["accounts"][0]
        self.assertEqual((one["week"]["used_pct"], one["five_hour"]["used_pct"]), (52, 47))
        self.assertGreaterEqual(one["week"]["age_s"], 2 * 3600)
        self.assertLess(one["five_hour"]["age_s"], 2 * 3600)
        two = self.stats("companies=quiet-co")["accounts"]["accounts"][1]
        self.assertIsNone(two["five_hour"], "no run reported its five-hour window")

    def test_how_each_week_splits_between_scheduled_jobs_and_coding(self):
        events = self.S.account_events(self.night.slug, self.feed(used=0.41, split={"scheduled": 0.062, "coding": 0.348}))
        self.assertEqual(events[0]["payload"]["scheduled_pct"], 6)
        self.assertEqual(self.statuses(events, tenant="night-block")[0], "appended")
        self.reader.stats_cache.clear()
        one = self.stats("companies=night-block")["accounts"]["accounts"][0]
        self.assertEqual((one["used_pct"], one["scheduled_pct"], one["coding_pct"]), (41, 6, 35))

    def test_account_readings_are_written_when_they_change(self):
        until = iso(self.now + timedelta(hours=4))
        events = self.S.account_events(self.example.slug, self.feed(state="resting", until=until))
        self.assertEqual(self.statuses(events), ["appended", "appended"])
        # The tick sends them every tick: the same readings again are not
        # written, though the feed's own time has moved on.
        later = dict(self.feed(state="resting", until=until), generated_at=iso(datetime.now(UTC).replace(microsecond=0) + timedelta(minutes=5)))
        self.assertEqual(self.statuses(self.S.account_events(self.example.slug, later)), ["unchanged", "unchanged"])
        answer = self.stats("companies=example-co")
        accounts = answer["accounts"]
        self.assertEqual(accounts["state"], "ok")
        one, two = accounts["accounts"]
        self.assertEqual((one["label"], one["state"], one["used_pct"], one["window"], one["benched_until"], one["as_of"]),
                         ("account 1", "available", 18, "seven_day", None, iso(self.now - timedelta(hours=2))))
        self.assertEqual((two["state"], two["benched_until"], two["used_pct"]), ("resting", until, None))
        self.assertEqual(one["items"][0]["session_id"], ids.session_id(self.example.id, "accounts:claude"))
        self.assertEqual(accounts["missing"], [])   # only the company asked for
        self.assertEqual({m["company"] for m in self.stats()["accounts"]["missing"]}, {"night-block", "quiet-co"})
        # A new reading is written and is the latest; the index session is not listed as work.
        self.assertEqual(self.statuses(self.S.account_events(self.example.slug, self.feed(used=0.61, state="resting", until=until))),
                         ["appended", "unchanged"])
        self.reader.stats_cache.clear()
        self.assertEqual(self.stats("companies=example-co")["accounts"]["accounts"][0]["used_pct"], 61)
        status, page = self.get("/v1/t/example-co/sessions")
        self.assertNotIn(ids.session_id(self.example.id, "accounts:claude"), {s["session_id"] for s in page["sessions"]})

    def test_what_may_write_them(self):
        good = self.S.account_events(self.example.slug, self.feed())[0]
        wrong_adapter = json.loads(json.dumps(good))
        wrong_adapter["source"]["adapter"] = "catalog"
        other_account = json.loads(json.dumps(good))
        other_account["payload"]["account"] = "3"
        no_time = json.loads(json.dumps(good))
        del no_time["payload"]["as_of"]
        no_time["source"]["key"] = good["source"]["key"][:-1] + "0"
        wrong_kind = json.loads(json.dumps(good))
        wrong_kind["session"]["kind"] = "schedule"
        self.assertEqual(self.statuses([wrong_adapter, other_account, no_time, wrong_kind]),
                         ["source_not_for_this_writer", "usage_payload_names_another_account", "usage_needs_as_of", "session_kind_does_not_match_anchor"])
        release = self.S.release_events(self.example.slug, self.shipped)[0]
        on_another = json.loads(json.dumps(release))
        on_another["session"]["anchor"] = f"release:{REPO_N}"
        on_another["session"]["id"] = ids.session_id(self.example.id, f"release:{REPO_N}")
        self.assertEqual(self.statuses([on_another]), ["release_key_names_another_project"])
        # Only the relay writes them: never a ghost's grant or the lead.
        headers = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "example-co", "session-anchor": "accounts:claude"}
        status, answer, *_ = self.writer.handle("POST", "/v1/append", headers, "192.0.2.3", json.dumps({"schema": 1, "events": [good]}).encode())
        self.assertTrue(status != 200 or answer["receipts"][0]["status"] == "refused", (status, answer))

    def test_the_fleet_row_from_the_ticks_readings(self):
        # What the tick dispatched and the slots in use come from its
        # execution step (agentlib/dispatchstatus.py, #1454), not the plan's guess.
        plan = {"ready_held": {"ready": 5, "started": 2}, "execution": {"ready_started": 2, "slots_in_use": 2},
                "fleet": {"slots": {"in_use": 2, "capacity": 3}, "runners": [{"set": "lane", "label": "example-lab", "running": 2, "queued": 1}]}}
        sizes = {"runner_sizes": {"as_of": iso(self.now - timedelta(minutes=40)), "sets": {"example-lab": 4}}}
        earlier, later = self.now - timedelta(minutes=50), self.now - timedelta(minutes=10)
        events = (self.S.failed_tick_events(self.example.slug, {"id": 9101, "conclusion": "failure", "run_started_at": iso(earlier)})
                  + self.S.fleet_events(self.example.slug, 9102, later, plan, "success", sizes)
                  + self.S.fleet_events(self.example.slug, 9001, self.now - timedelta(hours=3), plan, "success", None))
        self.assertEqual(self.statuses(events), ["appended", "appended", "appended"])
        self.assertEqual(self.statuses(events[1:2]), ["duplicate"], "each tick once")
        # The same tick again with a size the doctor read later: the key's next form, and the read takes the newest.
        again = self.S.fleet_events(self.example.slug, 9102, later, plan, "success", {"runner_sizes": dict(sizes["runner_sizes"], sets={"example-lab": 5})})
        self.assertEqual(self.statuses(again), ["appended"])
        night = self.S.fleet_events(self.night.slug, 9201, later, dict(plan, execution={"ready_started": 2, "slots_in_use": 1},
                                                                       fleet={"slots": {"in_use": 1, "capacity": 2}, "runners": [
            {"set": "lane", "label": "example-lab", "running": 0, "queued": 2}]}), "skipped", None)
        self.assertEqual(self.statuses(night, tenant="night-block"), ["appended"])
        fleet = self.stats()["fleet"]
        self.assertEqual(fleet["state"], "ok")
        mine = next(r for r in fleet["by_company"] if r["company"] == "example-co")
        self.assertEqual(mine["slots"], {"in_use": 2, "capacity": 3})
        self.assertEqual(mine["runners"], [{"set": "lane", "label": "example-lab", "running": 2, "queued": 1, "max": 5,
                                            "max_as_of": sizes["runner_sizes"]["as_of"]}])
        self.assertEqual(mine["as_of"], iso(later))
        self.assertGreaterEqual(mine["age_s"], 600)
        self.assertEqual([(t["at"], t["ok"], t["started"], t["ready"]) for t in mine["ticks"]],
                         [(iso(earlier), False, None, None), (iso(later), True, 2, 5)], "the last two hours, each tick once, oldest first")
        self.assertEqual(fleet["slots"], {"in_use": 3, "capacity": 5}, "summed over the companies that sent them")
        self.assertEqual(fleet["runners"], [{"set": "lane", "label": "example-lab", "running": 2, "queued": 3, "max": 5,
                                             "max_as_of": sizes["runner_sizes"]["as_of"], "companies": ["example-co", "night-block"]}])
        self.assertEqual(len(fleet["ticks"]), 3)
        self.assertEqual(fleet["missing"], [{"company": "quiet-co", "reason": "no fleet reading received from its tick"}])
        quiet = next(r for r in fleet["by_company"] if r["company"] == "quiet-co")
        self.assertEqual((quiet["slots"], quiet["runners"], quiet["ticks"], quiet["age_s"]), ({"in_use": None, "capacity": None}, [], [], None))
        self.assertEqual(self.stats("companies=quiet-co")["fleet"]["state"], "unavailable")
        status, page = self.get("/v1/t/example-co/sessions")
        self.assertNotIn(ids.session_id(self.example.id, "wakes:engine"), {s["session_id"] for s in page["sessions"]})

    def test_what_may_write_a_fleet_reading(self):
        good = self.S.fleet_events(self.example.slug, 9301, self.now, {"ready_held": {"ready": 1, "started": 0}}, "success", None)[0]
        other_tick = json.loads(json.dumps(good))
        other_tick["payload"]["run_id"] = 9302
        more_started = json.loads(json.dumps(good))
        more_started["payload"].update(started=3)
        more_started["source"]["key"] = "wakes/tick/9303/fleet"
        more_started["payload"]["run_id"] = 9303
        half_slots = json.loads(json.dumps(good))
        half_slots["payload"].update(run_id=9304, slots={"in_use": 1})
        half_slots["source"]["key"] = "wakes/tick/9304/fleet"
        odd_set = json.loads(json.dumps(good))
        odd_set["payload"].update(run_id=9305, runners=[{"set": "shell", "label": "x", "running": 1, "queued": 0}])
        odd_set["source"]["key"] = "wakes/tick/9305/fleet"
        self.assertEqual(self.statuses([other_tick, more_started, half_slots, odd_set]),
                         ["fleet_key_names_another_tick", "fleet_not_valid", "fleet_not_valid", "payload.runners[].set_not_known"])

    def test_shipped_is_kept_apart_from_merged(self):
        events = self.S.release_events(self.example.slug, self.shipped)
        self.assertEqual(self.statuses(events), ["appended"])
        self.assertEqual(self.statuses(events), ["duplicate"])    # each release once
        answer = self.stats()
        landed = answer["landed"]
        self.assertEqual(landed["merged"]["count"], 3)
        shipped = landed["shipped"]
        self.assertEqual(shipped["state"], "ok")
        self.assertEqual(self.ids_of(shipped["shipped"]), {self.a.sid(51)})
        item = shipped["shipped"]["items"][0]
        self.assertEqual((item["release"], item["via"], item["shipped_at"], item["where"], item["prerelease"]),
                         ("v2.0.0", "release", iso(self.release_at), "the app", False))
        self.assertEqual(self.ids_of(shipped["waiting"]), {self.a.sid(52)})          # merged after the release: not out yet
        self.assertEqual(self.ids_of(shipped["not_tracked"]), {self.n.sid(61)})      # no release source for that project
        self.assertEqual({k: shipped["rate"][k] for k in ("shipped", "of", "rate")}, {"shipped": 1, "of": 2, "rate": 0.5})
        zone = answer["window"]["by_company"]["example-co"]["timezone"]
        day = X.Window(zone, datetime.now(UTC), 28, "day").key_of(self.release_at).isoformat()
        bucket = next(b for b in shipped["series"] if b["company"] == "example-co" and b["at"] == day)
        self.assertEqual(self.ids_of(bucket), {self.a.sid(51)})
        status, page = self.get("/v1/t/example-co/sessions")
        self.assertNotIn(ids.session_id(self.example.id, f"release:{REPO_A}"), {s["session_id"] for s in page["sessions"]})

    def stats(self, query=""):
        self.reader.stats_cache.clear()
        status, answer = self.get(f"/v1/stats{'?' + query if query else ''}")
        self.assertEqual(status, 200, answer)
        return answer

    def ids_of(self, block) -> set:
        return {i["session_id"] for i in block["items"]}


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ScheduleCadenceTest(StatsCase):
    """Several runs a day, and what each run came to, as the Dashboard shows it."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = cls.now
        when = "daily 07:05,13:05"
        registered = now - timedelta(days=5)
        runs = [(now - timedelta(days=4), "filed", "a new digest", 0), (now - timedelta(days=3, hours=6), "nothing", "checked, nothing new", 0),
                (now - timedelta(days=3), "filed", "a digest that repeats the last one", 0), (now - timedelta(days=2), "filed", "filed a digest and 2 tickets", 2),
                (now - timedelta(days=1), "filed", "digest only", 0)]
        events = [catalog("brief", when, PT, registered, model="gpt-6.2-sol", model_tier="frontier")]
        # Which model wrote each filed run (docs/schedules.md, "Claude, in order"); a skip ran none.
        wrote = iter(["claude", "gateway", "claude", None])
        for at, result, words, tickets in runs:
            last = {"at": iso(at), "result": result, "words": words, "url": None, "digest_url": None, "tickets": tickets}
            by = next(wrote) if result == "filed" else None
            if by:
                last["wrote"] = by
            events.append(catalog("brief", when, PT, at + timedelta(minutes=10), model="gpt-6.2-sol", model_tier="frontier", last=last))
        StatsTest._post(cls, events, "example-co")

    def test_runs_a_day_found_skipped_and_model(self):
        status, answer = self.get("/v1/stats?companies=example-co")
        self.assertEqual(status, 200)
        brief = next(j for j in answer["schedules"]["jobs"] if j["id"] == "brief")
        self.assertEqual(brief["planned_per_day"], 2.0)
        self.assertEqual(brief["found"], {"found": 2, "repeat": 1, "skipped": 1, "unknown": 1, "of": 5, "rate": 0.5, "skipped_rate": 0.2})
        self.assertEqual((brief["model"], brief["model_tier"]), ("gpt-6.2-sol", "frontier"))
        self.assertGreater(brief["runs_per_day"], 0.9)
        self.assertLess(brief["runs_per_day"], 1.1)
        totals = answer["schedules"]["totals"]
        self.assertEqual((totals["found"], totals["skipped"], totals["of"], totals["planned_per_day"]), (2, 1, 5, 2.0))
        # Which model wrote each run of the last week: the one from before the mark is not counted.
        wrote = brief["wrote"]
        self.assertEqual((wrote["of"], wrote["counts"]), (3, {"claude": 2, "gateway": 1, "local": 0}))
        self.assertEqual([r["by"] for r in wrote["runs"]], ["claude", "gateway", "claude"], "newest first")
        self.assertAlmostEqual(wrote["share"]["claude"], 2 / 3, places=2)
        self.assertEqual(totals["wrote"], {"claude": 2, "gateway": 1, "local": 0})

    def test_the_store_reads_several_times_a_day(self):
        self.assertEqual(O.cron_of("daily 07:05,13:05"), "5 7,13 * * *")
        self.assertEqual(O.cron_of("daily 07:05,13:10"), "5 7 * * *; 10 13 * * *")
        self.assertIsNone(O.parse_when("daily 07:05,07:35"), "at least an hour apart")
        day = datetime(2026, 12, 1, 8, tzinfo=UTC)
        self.assertEqual(len(O.occurrences("daily 07:05,13:05", PT, day, day + timedelta(days=1))), 2)
        status, schedules_answer = self.get("/v1/schedules?companies=example-co")
        self.assertEqual(next(s for s in schedules_answer["schedules"] if s["id"] == "brief")["cron"], "5 7,13 * * *")


def stepped(scene: Scene, issue, at, lane, phrase, step):
    """A state that says where the card stands between worked on and fully done."""
    event = scene.state(issue, at, lane, phrase)
    event["payload"]["flow_step"] = step       # the key stays the feed's shape (state/<session>/<digest>): each state here has its own time
    return event


class FlowDefinitionTest(unittest.TestCase):
    def test_a_state_may_say_its_step_and_a_new_step_is_a_new_state(self):
        self.assertEqual(S.PAYLOADS["state.changed"]["flow_step"], ("one", S.FLOW_STEPS))
        self.assertEqual(S.FLOW_STEPS, ("review", "merge", "pin", "roll", "publish", "check", "live"))
        self.assertTrue(S._same_state({"lane": "done"}, {"lane": "done"}), "a store from before it: unchanged")
        self.assertFalse(S._same_state({"lane": "done", "flow_step": "publish"}, {"lane": "done", "flow_step": "live"}))
        self.assertEqual(X.FLOW_MIDDLE, S.FLOW_STEPS[:-1])


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class FlowTest(StatsCase):
    """Worked on -> fully done, and the stuck middle by step."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = cls.now
        a = cls.a = Scene(cls.example, REPO_A, "app")
        t0 = now - timedelta(days=2)
        events = [
            # 31: started, merged, live: fully done.
            a.start(31, t0), stepped(a, 31, t0 + HOUR, "done", "Merged", "live"), a.pr(31, t0 + HOUR, 131),
            # 32: started, merged, waits for the publish.
            a.start(32, t0), stepped(a, 32, t0 + HOUR, "done", "Merged", "publish"), a.pr(32, t0 + HOUR, 132),
            # 33: started, in review.
            a.start(33, t0 + timedelta(days=1)), stepped(a, 33, t0 + timedelta(days=1, hours=1), "working", "Reviewing", "review"),
            # 34: started, being written: no step.
            a.start(34, t0 + timedelta(days=1)), a.state(34, t0 + timedelta(days=1), "working", "Writing"),
            # 35: a review run is no start.
            a.start(35, t0, mode="review"),
            # 36: was live, then a later state says the check failed.
            a.start(36, t0), stepped(a, 36, t0 + HOUR, "done", "Merged", "live"), stepped(a, 36, t0 + 2 * HOUR, "done", "Merged", "check"),
            # 37: in review, sent to the merge line, back in review: it waits in review since it came back.
            a.start(37, t0), stepped(a, 37, t0 + HOUR, "working", "Reviewing", "review"), stepped(a, 37, t0 + 2 * HOUR, "working", "Merging", "merge"),
            stepped(a, 37, t0 + 3 * HOUR, "working", "Reviewing again", "review"),
            # 38: waits for the publish since half an hour in; a later state at the same step changes nothing.
            a.start(38, t0), stepped(a, 38, t0 + HOUR / 2, "done", "Merged", "publish"), stepped(a, 38, t0 + 4 * HOUR, "done", "Still to publish", "publish"),
        ]
        for receipt in StatsTest._post(cls, events, "example-co"):
            assert receipt["status"] == "appended", receipt

    def test_worked_on_and_fully_done(self):
        self.reader.stats_cache.clear()
        status, answer = self.get("/v1/stats?companies=example-co")
        self.assertEqual(status, 200, answer)
        flow = answer["flow"]
        self.assertEqual(flow["state"], "ok")
        sid = self.a.sid
        self.assertEqual({i["session_id"] for i in flow["worked_on"]["items"]}, {sid(n) for n in (31, 32, 33, 34, 36, 37, 38)})
        self.assertEqual({i["session_id"] for i in flow["fully_done"]["items"]}, {sid(31)}, "36's latest state is the check")
        self.assertEqual((flow["rate"]["fully_done"], flow["rate"]["worked_on"]), (1, 7))
        self.assertEqual({i["session_id"] for i in flow["middle"]["publish"]["items"]}, {sid(32), sid(38)})
        self.assertEqual({i["session_id"] for i in flow["middle"]["review"]["items"]}, {sid(33), sid(37)})
        self.assertEqual({i["session_id"] for i in flow["middle"]["check"]["items"]}, {sid(36)})
        self.assertEqual(flow["middle"]["pin"]["count"], 0)
        # since when each waits at its step: 38 at the publish since its first state there (its later
        # one at the same step changes nothing), before 32; 36 at the check since its second state (it
        # was live before); 37 in review since it came back from the merge line, before 33
        t0 = self.now - timedelta(days=2)
        self.assertEqual((flow["oldest"]["publish"]["item"]["session_id"], flow["oldest"]["publish"]["since"]), (sid(38), iso(t0 + HOUR / 2)))
        self.assertEqual((flow["oldest"]["check"]["item"]["session_id"], flow["oldest"]["check"]["since"]), (sid(36), iso(t0 + 2 * HOUR)))
        self.assertEqual((flow["oldest"]["review"]["item"]["session_id"], flow["oldest"]["review"]["since"]), (sid(37), iso(t0 + 3 * HOUR)))
        self.assertNotIn("_at", flow["oldest"]["review"])
        self.assertNotIn("pin", flow["oldest"], "nothing waits there: no oldest, never a zero")
        days = [b for b in flow["series"] if b["company"] == "example-co" and b["worked_on"]["count"]]
        self.assertEqual(sum(b["worked_on"]["count"] for b in days), 7)
        self.assertEqual(sum(b["fully_done"]["count"] for b in days), 1)

    def test_a_company_that_sent_no_step_says_so(self):
        self.reader.stats_cache.clear()
        status, answer = self.get("/v1/stats?companies=night-block")
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["flow"]["state"], "unavailable")
        self.assertTrue(answer["flow"]["reason"])
