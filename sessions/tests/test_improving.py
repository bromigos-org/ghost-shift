"""How we're improving: `GET /v1/improving` (docs/sessions.md, "How we're
improving").

The first part needs only the store's dependencies, the second a Postgres
(SESSIONS_TEST_DSN). The companies, repositories and tickets are made up."""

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
import sessions as S  # noqa: E402,F401  (first: it puts agentlib on the path)
import improving as I  # noqa: E402
import labweeks as L  # noqa: E402
import overview as O  # noqa: E402
import stats as X  # noqa: E402
from test_sessions import DSN  # noqa: E402
from test_stats import REPO_A, Scene, StatsCase  # noqa: E402

UTC = timezone.utc
HOUR, DAY = timedelta(hours=1), timedelta(days=1)


class WeeksTest(unittest.TestCase):
    def test_eight_whole_weeks_the_newest_ending_at_midnight(self):
        now = datetime(2026, 12, 18, 23, 30, tzinfo=UTC)          # 15:30 on the 18th in Los Angeles
        weeks = I.weeks_of(O.zone("America/Los_Angeles"), now)
        self.assertEqual(len(weeks), I.WEEKS)
        self.assertEqual(weeks[-1], (datetime(2026, 12, 11, 8, tzinfo=UTC), datetime(2026, 12, 18, 8, tzinfo=UTC)), "11-17 Dec, local days")
        self.assertTrue(all(a[1] == b[0] for a, b in zip(weeks, weeks[1:])), "back to back, oldest first")

    def test_a_week_across_the_clock_change_is_still_seven_local_days(self):
        weeks = I.weeks_of(O.zone("America/Los_Angeles"), datetime(2026, 11, 5, 20, tzinfo=UTC))
        lo, hi = weeks[-1]
        self.assertEqual((lo, hi), (datetime(2026, 10, 29, 7, tzinfo=UTC), datetime(2026, 11, 5, 8, tzinfo=UTC)), "169 hours: 1 November is 25 h long")

    def test_the_cache_slot_turns_every_quarter_hour(self):
        self.assertEqual(I.cache_slot(datetime(2026, 12, 18, 7, 59, tzinfo=UTC)), "2026-12-18T07:45")
        self.assertNotEqual(I.cache_slot(datetime(2026, 12, 18, 7, 59, tzinfo=UTC)), I.cache_slot(datetime(2026, 12, 18, 8, 0, tzinfo=UTC)))

    def test_the_step_at_a_moment_and_the_hours_each_step_held(self):
        t = datetime(2026, 12, 1, tzinfo=UTC)
        states = [(t, "review"), (t + 2 * HOUR, None), (t + 3 * HOUR, "publish")]
        self.assertIsNone(I.step_at(states, t - HOUR))
        self.assertEqual(I.step_at(states, t + HOUR), "review")
        self.assertEqual(I.step_at(states, t + 2 * HOUR), "review", "a state at the moment itself belongs to the next week")
        self.assertIsNone(I.step_at(states, t + 2 * HOUR + timedelta(seconds=1)), "a state that names no step is no step")
        lost = I.lost_between(states, t + HOUR, t + 10 * HOUR, t + 5 * HOUR)
        self.assertEqual((lost["review"], lost["publish"], lost["merge"]), (3600, 7200, 0), "the last state holds until now, never past it")

    def test_every_number_says_which_way_is_better(self):
        self.assertTrue(all(good in ("up", "down") for _l, _u, good, _b in I.METRICS.values()))
        self.assertEqual(I.METRICS["stuck"][2], "down")
        self.assertEqual(I.METRICS["live_share"][2], "up")
        self.assertEqual(set(I.STUCK_STEPS) | {"check"}, set(X.FLOW_MIDDLE))


class LabTest(unittest.TestCase):
    END = datetime(2026, 12, 18, 8, tzinfo=UTC)
    START = END - timedelta(days=7)

    def reader(self, answers, line_company="example-co", orgs=None):
        asked = []
        orgs = orgs or {"example-org": "example-co", "night-org": "night-block"}

        def fetch(query, at):
            asked.append((query, at))
            if answers is None:
                raise OSError("down")
            for name, (q, _label) in L.queries(list(orgs), (self.END - self.START).total_seconds(),
                                               {c: [o for o, k in orgs.items() if k == c] for c in set(orgs.values())}).items():
                if q == query:
                    return answers.get(name, [])
            raise AssertionError(query)
        return L.Reader("http://prometheus.example:9090", orgs, line_company, fetch=fetch), asked

    ANSWERS = {"ci_wait_p50_s@example-co": [{"metric": {}, "value": [0, "12.4"]}], "ci_wait_p50_s@night-block": [{"metric": {}, "value": [0, "3"]}],
               "ci_wait_p90_s@example-co": [{"metric": {}, "value": [0, "79.6"]}],
               "ci_wait_p50_s_all": [{"metric": {}, "value": [0, "10"]}], "ci_wait_p90_s_all": [{"metric": {}, "value": [0, "NaN"]}],
               "ci_waited_s": [{"metric": {"organization": "example-org"}, "value": [0, "7200"]}],
               "ci_jobs": [{"metric": {"organization": "example-org"}, "value": [0, "590.2"]}],
               "line_merged": [{"metric": {"repo": "agents"}, "value": [0, "128.0"]}, {"metric": {"repo": "lab-infra"}, "value": [0, "172"]}]}

    def test_a_company_week_from_its_own_organization(self):
        reader, asked = self.reader(self.ANSWERS)
        week = reader.company_week("example-co", self.START, self.END, self.END)
        self.assertEqual(week, {"ci_jobs": 590, "ci_wait_p50_s": 12, "ci_wait_p90_s": 80, "ci_waited_h": 2.0,
                                "lines": {"agents": 128, "lab-infra": 172}, "line_merged": 300})
        night = reader.company_week("night-block", self.START, self.END, self.END)
        self.assertEqual((night["ci_jobs"], night["ci_wait_p50_s"], night["ci_waited_h"], night["lines"]), (None, None, None, None),
                         "no series read for it: null, never a zero")
        self.assertIsNone(reader.all_week(self.START, self.END, self.END)["ci_wait_p90_s"], "NaN is no number")
        self.assertTrue(all(at == self.END for _q, at in asked))
        self.assertTrue(all("[604800s]" in q for q, _at in asked), "the window's own length")
        n = len(asked)
        reader.company_week("example-co", self.START, self.END, self.END + timedelta(days=3))
        self.assertEqual(len(asked), n, "a finished week, once read, is kept")

    def test_a_company_of_two_organizations_counts_their_jobs_together(self):
        orgs = {"example-org": "example-co", "example-labs": "example-co"}
        answers = {**self.ANSWERS, "ci_jobs": [{"metric": {"organization": "example-org"}, "value": [0, "10"]},
                                               {"metric": {"organization": "example-labs"}, "value": [0, "5"]}]}
        reader, asked = self.reader(answers, orgs=orgs)
        week = reader.company_week("example-co", self.START, self.END, self.END)
        self.assertEqual((week["ci_jobs"], week["ci_wait_p90_s"]), (15, 80))
        self.assertTrue(any('organization=~"example-labs|example-org"' in q and "sum by (le)" in q for q, _at in asked))

    def test_nothing_merged_or_no_history_is_null(self):
        reader, _asked = self.reader({**self.ANSWERS, "line_merged": [], "ci_jobs": [], "ci_waited_s": []})
        week = reader.company_week("example-co", self.START, self.END, self.END)
        self.assertEqual((week["lines"], week["line_merged"], week["ci_jobs"], week["ci_wait_p90_s"], week["ci_waited_h"]), (None, None, None, None, None))

    def test_a_week_across_the_clock_change_asks_for_its_own_length(self):
        self.assertIn("[608400s]", L.queries(["a"], 169 * 3600)["ci_jobs"][0])

    def test_a_lab_that_does_not_answer_is_no_reading_and_is_asked_again_later(self):
        reader, asked = self.reader(None)
        self.assertIsNone(reader.company_week("example-co", self.START, self.END, self.END))
        reader.company_week("example-co", self.START, self.END, self.END + timedelta(minutes=5))
        self.assertEqual(len(asked), 1, "not asked again within the hour")
        reader.company_week("example-co", self.START, self.END, self.END + timedelta(hours=2))
        self.assertEqual(len(asked), 2)

    def test_the_configuration(self):
        self.assertEqual(L.check_config({"url": "http://prometheus.example:9090", "orgs": {"example-org": "example-co"}}),
                         {"url": "http://prometheus.example:9090", "orgs": {"example-org": "example-co"}, "line_company": None})
        for bad in ({"url": "file:///etc/passwd", "orgs": {}}, {"url": "http://p:9090", "orgs": {"a b": "x"}}, {"url": "http://p:9090", "orgs": {}, "more": 1}):
            with self.assertRaises(ValueError):
                L.check_config(bad)


class FixWordsTest(unittest.TestCase):
    def test_better_and_worse_go_by_which_way_is_good(self):
        self.assertEqual(I.moved(300, 239, "down"), "better")
        self.assertEqual(I.moved(300, 239, "up"), "worse")
        self.assertEqual(I.moved(100, 103, "down"), "flat")
        self.assertEqual(I.moved(0, 2, "down"), "worse")
        self.assertIsNone(I.moved(100, None, "up"))

    def test_the_mark(self):
        body = 'Why ...\n<!-- improving {"metric": "hours.publish", "before": 412.5, "week_to": "2026-12-18T08:00:00Z"} -->'
        self.assertEqual(I.fix_of(body)["metric"], "hours.publish")
        self.assertIsNone(I.fix_of('<!-- improving {"metric": "anything", "before": 1} -->'), "only a number the card has")
        self.assertIsNone(I.fix_of('<!-- improving {"metric": "stuck", "before": true} -->'))
        self.assertIsNone(I.fix_of('<!-- improving {"metric": [], "before": 1} -->'), "an odd mark is no mark, never an error")
        self.assertIsNone(I.fix_of('<!-- improving {"metric": "stuck", "before": -1} -->'))
        self.assertIsNone(I.fix_of('<!-- improving {"metric": "stuck", "before": ' + "9" * 310 + '} -->'), "too large to compare")
        self.assertIsNone(I.fix_of("no mark"))


class FakeLab:
    orgs = {"example-org": "example-co", "night-org": "night-block"}
    line_company = "example-co"

    def __init__(self, end):
        self.end = end

    def company_week(self, slug, start, end, now):
        if end != self.end:
            return {"ci_jobs": None, "ci_wait_p50_s": None, "ci_wait_p90_s": None, "ci_waited_h": None, "lines": None, "line_merged": None}
        lines = {"agents": 7} if slug == "example-co" else None
        return {"ci_jobs": 40, "ci_wait_p50_s": 20, "ci_wait_p90_s": 90, "ci_waited_h": 1.5, "lines": lines, "line_merged": 7 if lines else None}

    def all_week(self, start, end, now):
        return None if end != self.end else {"ci_jobs": 80, "ci_wait_p50_s": 21, "ci_wait_p90_s": 95, "ci_waited_h": 3.0}


def usage(account, used, at):
    reading = {"engine": "claude", "account": account, "label": f"Claude {account}", "state": "available", "used_pct": used, "window": "seven_day",
               "resets_at": O.iso(at + 3 * DAY), "as_of": O.iso(at)}
    sha = hashlib.sha256(json.dumps(reading, sort_keys=True).encode()).hexdigest()
    return {"type": "account.usage", "session": {"anchor": "accounts:claude", "kind": "accounts", "title": "Accounts"},
            "occurred_at": O.iso(at), "actor": {"kind": "planner", "id": "tick"},
            "source": {"adapter": "accounts", "key": f"accounts/claude/{account}/{sha}"}, "class": "index", "payload": reading}


def stepped(scene, issue, at, step):
    event = scene.state(issue, at, "done" if step in ("live", "publish", "merge") else "working", f"At {step}")
    event["payload"]["flow_step"] = step
    return event


@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class ImprovingTest(StatsCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        midnight = cls.midnight = datetime.combine(cls.now.date(), datetime.min.time(), tzinfo=UTC)
        a = cls.a = Scene(cls.example, REPO_A, "app")
        last, this = midnight - 10 * DAY, midnight - 3 * DAY
        events = [
            # 1: the week before: started, review 23 h, publish 24 h, live; merged.
            a.start(1, last), stepped(a, 1, last + HOUR, "review"), stepped(a, 1, last + DAY, "publish"), a.pr(1, last + DAY, 101),
            stepped(a, 1, last + 2 * DAY, "live"),
            # 2: this week: review 1 h, then waits at the merge to the week's end.
            a.start(2, this), stepped(a, 2, this + HOUR, "review"), stepped(a, 2, this + 2 * HOUR, "merge"),
            # 3: this week: live a day after it started; merged.
            a.start(3, this), a.pr(3, this + DAY, 103), stepped(a, 3, this + DAY, "live"),
            # 4: a review run is no start.
            a.start(4, this, mode="review"),
            usage("1", 40, last + DAY), usage("1", 70, this + DAY),
            # 5: waits at the pin since long before the eight weeks: it still waits.
            a.start(5, midnight - 80 * DAY), stepped(a, 5, midnight - 79 * DAY, "pin"),
            # 6: moves from review to live at exactly this week's start: the week before ends with it in review.
            a.start(6, midnight - 9 * DAY), stepped(a, 6, midnight - 8 * DAY, "review"), stepped(a, 6, midnight - 7 * DAY, "live"),
            # 8: work the improvement check filed, merged in the week before: its number before, and in the week after.
            a.pr(8, midnight - 12 * DAY, 108),
            # Account 2's last reading this week carried no usage.
            usage("2", 30, last + DAY), usage("2", None, this + DAY),
        ]
        headers = {"authorization": f"Bearer {cls.tokens['writer_broker']}", "session-tenant": "example-co"}
        status, answer, *_ = cls.writer.handle("POST", "/v1/append", headers, "192.0.2.1", json.dumps({"schema": 1, "events": events}).encode())
        assert status == 200 and all(r["status"] == "appended" for r in answer["receipts"]), answer
        mark = '<!-- improving {"metric": "stuck_hours", "before": 300.0, "week_to": "' + O.iso(midnight - 14 * DAY) + '"} -->'
        with cls.pool.connection() as conn, conn.transaction():
            O.as_tenant(conn, cls.example.id)
            conn.execute("INSERT INTO ticket_text (tenant_id, session_id, run_id, title, body, sha256, created_at) VALUES (%s, %s, 1, %s, %s, %s, %s)",
                         (cls.example.id, a.sid(8), "Publish waits", "Why: the publish holds merged work.\n\n" + mark, "0" * 64, midnight - 13 * DAY))
        # Night Block: nothing but a state written today, after the newest week's midnight.
        n = Scene(cls.night, 77, "night")
        today = midnight + (cls.now - midnight) / 2
        headers = {"authorization": f"Bearer {cls.tokens['writer_broker']}", "session-tenant": "night-block"}
        status, answer, *_ = cls.writer.handle("POST", "/v1/append", headers, "192.0.2.1",
                                               json.dumps({"schema": 1, "events": [n.start(1, today), stepped(n, 1, today, "review")]}).encode())
        assert status == 200 and all(r["status"] == "appended" for r in answer["receipts"]), answer

    def test_week_against_week(self):
        status, answer = self.get("/v1/improving?companies=example-co,quiet-co")
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["state"], "ok")
        m = answer["metrics"]
        mine = {k: v["by_company"]["example-co"] for k, v in m.items()}
        self.assertEqual(mine["started"][-2:], [2, 2])
        self.assertEqual(mine["merged"][-2:], [2, 1])
        self.assertEqual(mine["live"][-2:], [2, 1])
        self.assertEqual(mine["live_share"][-2:], [1.0, 0.5])
        self.assertEqual(mine["start_to_live_p50_s"][-2:], [2 * 86400, 86400], "6 went live this week, two days after it started")
        self.assertEqual(sorted(answer["stuck_by_step"]["by_company"]["example-co"][-2].items()),
                         [("merge", 0), ("pin", 1), ("publish", 0), ("review", 1), ("roll", 0)])
        self.assertEqual(mine["stuck"][-2:], [2, 2], "the pin since long ago, and 6 still in review at the boundary; then 2 and the pin")
        self.assertEqual(mine["stuck_hours"][-2:], [47.0 + 24 + 168, 71.0 + 168])
        self.assertEqual(mine["started"][-8], 0, "the store held the company then: a real zero")
        self.assertEqual(m["started"]["all"][-2:], [2, 2], "a company with no history adds nothing")
        self.assertTrue(all(v is None for v in m["started"]["by_company"]["quiet-co"]))
        self.assertEqual(answer["stuck_by_step"]["by_company"]["example-co"][-1]["merge"], 1)
        self.assertEqual(answer["hours_by_step"]["all"][-2]["publish"], 24.0)
        weeks = answer["weeks"]["by_company"]["example-co"]
        self.assertEqual(weeks[-1]["to"], O.iso(self.midnight))
        one, two = answer["subscriptions"]["accounts"]
        self.assertEqual((one["label"], one["weeks"][-2:], one["week"]["used_pct"]), ("Claude 1", [40, 70], 70))
        self.assertEqual((two["label"], two["weeks"][-2:], two["week"]["used_pct"]), ("Claude 2", [30, None], None), "no usage read is null")
        for key, metric in m.items():
            self.assertTrue(metric["basis"] and metric["label"] and metric["good"] in ("up", "down"), key)

    def test_nothing_held_says_so(self):
        status, answer = self.get("/v1/improving?companies=quiet-co")
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["state"], answer["subscriptions"]["state"]), ("unavailable", "unavailable"))
        self.assertTrue(answer["reason"])

    def test_a_fix_and_what_it_moved(self):
        status, answer = self.get("/v1/improving?companies=example-co")
        (fix,) = answer["fixes"]["items"]
        self.assertEqual((fix["title"], fix["metric"], fix["before"], fix["after"], fix["moved"], fix["good"]),
                         ("Ticket 8 of app", "stuck_hours", 300.0, 71.0 + 168, "better", "down"))
        self.assertEqual((fix["after_from"], fix["after_to"]), (O.iso(self.midnight - 11 * DAY), O.iso(self.midnight - 4 * DAY)),
                         "the seven local days from the first midnight after its merge: fixed, whatever day it is read")
        # 239 = 1's 47 hours, 6's 24 in review and 5's whole week at the pin, in that window.
        self.assertNotIn("ses_", json.dumps({k: v for k, v in fix.items() if k not in ("session_id", "open")}), "names, not ids")

    def test_the_lab_numbers_beside_the_store_ones(self):
        answer = I.improving(self.pool, [(self.example, "owner"), (self.night, "owner")], self.now, FakeLab(self.midnight))
        m = answer["metrics"]
        self.assertEqual(m["ci_wait_p90_s"]["by_company"]["example-co"][-2:], [None, 90])
        self.assertEqual(m["ci_wait_p90_s"]["all"][-1], 95, "both companies here: every organization's jobs together")
        self.assertEqual(m["ci_waited_h"]["all"][-1], 3.0, "hours add up")
        one = I.improving(self.pool, [(self.night, "owner")], self.now, FakeLab(self.midnight))
        self.assertEqual(one["metrics"]["ci_wait_p90_s"]["all"][-1], 90, "one company: its own")
        self.assertEqual(one["lines_by_repo"]["all"], [None] * 8, "the merge line is another company's: nothing of it")
        self.assertIsNone(one["metrics"]["line_merged"]["all"][-1])
        self.assertEqual(m["line_merged"]["by_company"]["example-co"][-1], 7)
        self.assertIsNone(m["line_merged"]["by_company"]["night-block"][-1], "the merge line is not Night Block's")
        self.assertEqual(answer["lines_by_repo"]["all"][-1], {"agents": 7})
        self.assertEqual(answer["lab"]["state"], "ok")
        without = I.improving(self.pool, [(self.example, "owner")], self.now)
        self.assertEqual((without["lab"]["state"], without["metrics"]["ci_wait_p90_s"]["all"][-1]), ("unavailable", None))
        self.assertTrue(without["lab"]["reason"])

    def test_the_relay_reads_one_company_for_the_weekly_check(self):
        headers = {"authorization": f"Bearer {self.tokens['writer_broker']}", "session-tenant": "example-co"}
        status, answer, *_ = self.writer.handle("POST", "/v1/improving/read", headers, "192.0.2.1", b"{}")
        self.assertEqual(status, 200, answer)
        self.assertEqual([c["slug"] for c in answer["companies"]], ["example-co"])
        self.assertEqual(answer["metrics"]["started"]["all"][-1], 2)
        self.assertEqual(self.writer.handle("POST", "/v1/improving/read", headers, "192.0.2.1", b'{"more": 1}')[0], 400)
        ghosts = {"authorization": f"Bearer {self.tokens['writer_broker_ghosts']}", "session-tenant": "example-co"}
        self.assertNotEqual(self.writer.handle("POST", "/v1/improving/read", ghosts, "192.0.2.1", b"{}")[0], 200, "the relay's alone")

    def test_work_only_today_is_in_no_week(self):
        status, answer = self.get("/v1/improving?companies=night-block")
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["state"], "unavailable", "today is in none of the weeks")
        self.assertTrue(all(v is None for v in answer["metrics"]["started"]["all"]))

    def test_the_service_port_reads_it_too(self):
        status, answer = self.svc("/v1/svc/improving?companies=example-co")
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["metrics"]["started"]["by_company"]["example-co"][-1], 2)


if __name__ == "__main__":
    unittest.main()
