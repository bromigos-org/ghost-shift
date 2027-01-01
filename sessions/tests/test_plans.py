"""Every subscription in one list (`GET /v1/plans`, the pages' `store.plans`),
docs/sessions.md, "Plans". The companies, accounts and runs here
are made up; the second part needs a Postgres (SESSIONS_TEST_DSN)."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import unittest
from datetime import timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(HERE)), "scripts"))
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import pages  # noqa: E402
import plans as P  # noqa: E402
import sources  # noqa: E402
from test_sessions import DSN  # noqa: E402
import test_stats  # noqa: E402
from test_stats import PT, REPO_A, REPO_N, Scene, StatsCase, catalog, iso  # noqa: E402


class Pure(unittest.TestCase):
    def test_the_plan_a_run_drew_on(self):
        self.assertEqual(P.plan_of_attempt({"writer": {"family": "claude", "plan": "claude-account-2"}}), "claude-account-2")
        self.assertEqual(P.plan_of_attempt({"writer": {"family": "gpt"}}), "chatgpt-plan")
        self.assertEqual(P.plan_of_attempt({"family": "gpt", "account": "1"}), "chatgpt-plan", "an older line: its family")
        self.assertEqual(P.plan_of_attempt({"writer": {"family": "lab"}}), "lab-model")
        self.assertEqual(P.plan_of_attempt({"account": "1"}), "claude-account-1", "an older line: Claude by its account")
        self.assertIsNone(P.plan_of_attempt({}), "no account named: no plan")
        self.assertEqual(P.plan_of_attempt({"writer": {"plan": "something-else"}, "account": "2"}), "claude-account-2", "an unknown code is not a plan")

    def test_the_plan_a_verdicts_model_is_on(self):
        self.assertEqual(P.plan_of_model("copilot-gpt-5.2", ["copilot-plan"]), "copilot-plan")
        self.assertIsNone(P.plan_of_model("copilot-gpt-5.2", ["copilot-a", "copilot-b"]), "two Copilot accounts: the line does not say which")
        self.assertEqual(P.plan_of_model("gpt-6.2-sol", ["copilot-plan"]), "chatgpt-plan")
        self.assertIsNone(P.plan_of_model("claude-opus", ["copilot-plan"]), "a Claude review names no account")
        self.assertEqual(P.plan_of_model("hive", ["copilot-plan"]), "lab-model")
        self.assertIsNone(P.plan_of_model("", ["copilot-plan"]))

    def test_the_week_s_readings_hour_by_hour(self):
        from datetime import datetime, timezone
        utc = timezone.utc
        now = datetime(2026, 12, 21, 21, 15, tzinfo=utc)
        reset = "2026-12-22T17:00:00Z"  # the window began on the 15th at 17:00
        pt = timezone(timedelta(hours=-8))
        history = [(datetime(2026, 12, 15, 16, 30, tzinfo=utc), 99),   # the window before: left out
                   (datetime(2026, 12, 21, 13, 0, tzinfo=pt), 96),     # 21:00 UTC, an hour shared with the next: earlier, so dropped
                   (datetime(2026, 12, 15, 17, 5, tzinfo=utc), 0),
                   (datetime(2026, 12, 18, 9, 10, tzinfo=utc), 50),
                   (datetime(2026, 12, 18, 9, 50, tzinfo=utc), 52),    # the same hour: the later one
                   (datetime(2026, 12, 21, 21, 0, tzinfo=utc), 97),
                   (datetime(2026, 12, 21, 22, 0, tzinfo=utc), 98)]    # after now: left out
        self.assertEqual(P.readings_of(history, reset, now), [
            {"at": "2026-12-15T17:05:00Z", "used_pct": 0}, {"at": "2026-12-18T09:50:00Z", "used_pct": 52},
            {"at": "2026-12-21T21:00:00Z", "used_pct": 97}])
        self.assertEqual(P.readings_of(history, None, now), [], "no reset time: no window to place them in")

    def test_the_page_source(self):
        self.assertIn("store.plans", pages.STORE_SOURCES)
        self.assertEqual(pages.source_audience("store.plans", []), "members")
        asked = []
        self.assertEqual(pages.store_answer("store.plans", {}, lambda route, params: asked.append(route) or {"plans": []}), {"plans": []})
        self.assertEqual(asked, ["plans"])

    def test_copilot_and_lab_readings_are_held_to_their_shape(self):
        key = "accounts/copilot/main/" + "a" * 64
        good = {"engine": "copilot", "account": "main", "state": "available", "as_of": "2026-12-02T10:00:00Z", "used": 6230, "limit": 20000}
        self.assertIsNone(sources.check_payload("account.usage", good, "accounts:copilot", key))
        self.assertEqual(sources.check_payload("account.usage", {**good, "used": -1}, "accounts:copilot", key), "usage_not_valid")
        lab = {"engine": "lab", "account": "models", "state": "available", "as_of": "2026-12-02T10:00:00Z", "load_pct": 101}
        self.assertEqual(sources.check_payload("account.usage", lab, "accounts:lab", "accounts/lab/models/" + "b" * 64), "usage_not_valid")
        self.assertEqual(sources.check_payload("account.usage", good, "accounts:claude", key), "usage_key_names_another_account")


def reading(slug_tenant, engine, account, at, **payload):
    body = {"engine": engine, "account": account, "state": "available", "as_of": iso(at), **payload}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    return {"type": "account.usage", "session": {"anchor": f"accounts:{engine}", "kind": "accounts", "title": "Model accounts"},
            "occurred_at": iso(at), "actor": {"kind": "planner", "id": "tick"}, "source": {"adapter": "accounts", "key": f"accounts/{engine}/{account}/{digest}"},
            "class": "index", "payload": body}


def start(scene, issue, at, plan, family="claude", kind="start", why=None, account=None):
    writer = {"family": family, "plan": plan, **({"why": why} if why else {})}
    run = 600000 + scene.n
    payload = {"mode": "new", "run_id": run, "number": 1, "kind": kind, "workflow": "work", "writer": writer, **({"account": account} if account else {})}
    return scene.event("attempt.started", issue, at, payload, attempt={"native": f"ghrun:{run}", "mode": "new"})


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class PlansTest(StatsCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = cls.now
        a, n = Scene(cls.example, REPO_A, "app"), Scene(cls.night, REPO_N, "site", org="night-org")
        test_stats.StatsTest._post(cls, [
            # an earlier reading of account 1 this week, for its pace
            reading(cls.example, "claude", "1", now - timedelta(hours=3), used_pct=28, resets_at=iso(now + timedelta(days=2))),
            reading(cls.example, "claude", "1", now - timedelta(hours=1), used_pct=30, resets_at=iso(now + timedelta(days=2)), five_hour_pct=42,
                    five_hour_resets_at=iso(now + timedelta(hours=2))),
            {**reading(cls.example, "claude", "2", now - timedelta(hours=1), used_pct=100), "payload": {
                "engine": "claude", "account": "2", "state": "resting", "until": iso(now + timedelta(hours=5)), "used_pct": 100, "as_of": iso(now - timedelta(hours=1))}},
            reading(cls.example, "copilot", "main", now - timedelta(hours=2), used=6230, limit=20000, resets_at="2027-01-01T00:00:00Z", label="the owner's"),
            reading(cls.example, "lab", "models", now - timedelta(minutes=5), load_pct=38),
            # Account 2 ran out: its run was handed over to account 1.
            start(a, 71, now - timedelta(days=3), "claude-account-2", account="2"),
            start(a, 71, now - timedelta(days=3) + timedelta(hours=1), "claude-account-1", kind="handover", account="1"),
            # Claude had no room: GPT wrote it.
            start(a, 72, now - timedelta(days=2, hours=1), "claude-account-2", account="2"),
            start(a, 72, now - timedelta(days=2), "chatgpt-plan", family="gpt", why="plan_room"),
            # Older than the week: not counted.
            start(a, 73, now - timedelta(days=9), "claude-account-1", account="1"),
            {**a.verdict(71, now - timedelta(days=2), "approve"), "payload": {**a.verdict(71, now, "approve")["payload"], "model": "copilot-gpt-5.2", "engine": "gate"}},
            {**a.verdict(72, now - timedelta(days=1), "approve"), "payload": {**a.verdict(72, now, "approve")["payload"], "model": "hive", "engine": "gate"}},
        ], "example-co")
        # A newer reading of account 1 from the other company's tick wins; its lab run counts there.
        test_stats.StatsTest._post(cls, [reading(cls.night, "claude", "1", now - timedelta(minutes=10), used_pct=31, resets_at=iso(now + timedelta(days=2))),
                              start(n, 61, now - timedelta(days=1), "lab-model", family="lab")], "night-block")
        test_stats.StatsTest._post(cls, [catalog("brief", "daily 07:05", PT, now - timedelta(hours=5),
                                      last={"at": iso(now - timedelta(hours=6)), "result": "filed", "words": "a new digest", "url": None, "digest_url": None,
                                            "tickets": 0, "wrote": "local"})], "example-co")

    def plans(self, query="companies=example-co,night-block"):
        status, answer = self.get(f"/v1/plans?{query}")
        self.assertEqual(status, 200, answer)
        return answer

    def test_every_plan_in_a_steady_order(self):
        answer = self.plans()
        self.assertEqual([p["id"] for p in answer["plans"]], ["claude-account-1", "claude-account-2", "chatgpt-plan", "copilot-main", "lab-model"])
        self.assertEqual([c["slug"] for c in answer["companies"]], ["example-co", "night-block"])
        self.assertEqual([p["family"] for p in answer["plans"]], ["claude", "claude", "gpt", "copilot", "lab"])

    def test_each_plan_in_its_own_measure(self):
        found = {p["id"]: p for p in self.plans()["plans"]}
        one = found["claude-account-1"]
        self.assertEqual((one["name"], one["state"]), ("Claude, account 1", "available"))
        self.assertEqual([(w["kind"], w["used_pct"]) for w in one["windows"]], [("week", 31)], "the newest reading, from the other company's tick")
        # both companies' readings of the same account, the last of each hour, oldest first: three hours ago in
        # this company, then the other company's newest (an hour ago, 30, shares its hour with it or not)
        week = [r["used_pct"] for r in one["windows"][0]["readings"]]
        self.assertEqual((week[0], week[-1]), (28, 31))
        self.assertIn(week, ([28, 30, 31], [28, 31]))
        two = found["claude-account-2"]
        self.assertEqual((two["state"], two["until"]), ("benched", iso(self.now + timedelta(hours=5))))
        gpt = found["chatgpt-plan"]
        self.assertEqual((gpt["state"], gpt["windows"]), ("unknown", []), "no reading: not read yet, never a zero")
        copilot = found["copilot-main"]
        self.assertEqual((copilot["name"], copilot["estimate"], copilot["free"]), ("Copilot, the owner's", True, False))
        self.assertEqual(copilot["windows"], [{"kind": "month", "unit": "credits", "used": 6230, "limit": 20000, "used_pct": 31, "resets_at": "2027-01-01T00:00:00Z"}])
        lab = found["lab-model"]
        self.assertEqual((lab["free"], lab["state"], lab["load_pct"]), (True, "available", 38))
        self.assertEqual(lab["windows"], [{"kind": "week", "unit": "runs", "used": 3}], "one run, one review, one scheduled run")

    def test_what_ran_on_each_this_week_and_what_fell_back_to_it(self):
        found = {p["id"]: p for p in self.plans()["plans"]}
        one = found["claude-account-1"]
        self.assertEqual(one["week"], {"writes": 1, "reviews": 0, "schedules": 0}, "the run nine days ago is not this week's")
        self.assertEqual(one["fallbacks"], [{"from": "Claude, account 2", "why": "handed over when its usage ran out", "count": 1}])
        self.assertEqual(len(one["by_day"]), 7)
        self.assertEqual(sum(d["used"] for d in one["by_day"]), 1)
        gpt = found["chatgpt-plan"]
        self.assertEqual(gpt["fallbacks"], [{"from": "Claude, account 2", "why": "the other plan had no room", "count": 1}])
        self.assertEqual(found["copilot-main"]["week"]["reviews"], 1)
        lab = found["lab-model"]
        self.assertEqual(lab["week"], {"writes": 1, "reviews": 1, "schedules": 1})
        self.assertEqual(sorted((c["company"], c["share_pct"]) for c in lab["by_company"]), [("example-co", 67), ("night-block", 33)])
        self.assertEqual({k["kind"] for k in lab["by_kind"]}, {"writing", "review", "schedules"})
        self.assertEqual(found["claude-account-2"]["week"]["writes"], 2)

    def test_one_company_reads_its_own_runs_and_the_page_source_is_the_same(self):
        mine = {p["id"]: p for p in self.plans("companies=night-block")["plans"]}
        self.assertEqual(mine["lab-model"]["week"], {"writes": 1, "reviews": 0, "schedules": 0})
        self.assertEqual(mine["copilot-plan"]["state"], "unknown", "no Copilot reading in this company: the plan is listed, not read")
        page = P.plans(self.pool, [(self.night, "member")], self.now)
        self.assertEqual([p["id"] for p in page["plans"]], [p for p in mine])

    def test_the_statistics_keep_only_the_accounts(self):
        status, answer = self.get("/v1/stats?companies=example-co")
        self.assertEqual(status, 200, answer)
        self.assertEqual({a["engine"] for a in answer["accounts"]["accounts"]}, {"claude"})


if __name__ == "__main__":
    unittest.main()
