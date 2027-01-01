"""The Schedules screen's reads: `GET /v1/schedules/board`, `GET
/v1/schedules/runs` and `GET /v1/t/{t}/schedules/{id}` (docs/sessions.md,
"The Schedules screen"), and the words a job's `when` is said in
(scripts/agentlib/whenwords.py).

Like the other store tests: the first part needs only the store's
dependencies, the second a Postgres (SESSIONS_TEST_DSN). The companies and
jobs here are made up."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))
import sessions as S  # noqa: E402  (first: it puts agentlib on the path)
import overview as O  # noqa: E402
import schedboard as B  # noqa: E402
import test_sessions as T  # noqa: E402
from agentlib import whenwords as W  # noqa: E402
from test_sessions import DSN, KEYS, MEMBER, OWNER, VIEWER  # noqa: E402
from test_stats import StatsCase, catalog, local  # noqa: E402

UTC = timezone.utc
PT, BERLIN = "America/Los_Angeles", "Europe/Berlin"
HOUR = timedelta(hours=1)


def iso(moment):
    return O.iso(moment)


# ------------------------------------------------------------------ no database

class WhenWordsTest(unittest.TestCase):
    NOW = datetime(2026, 11, 30, 18, tzinfo=UTC)   # Mon 10:00 PST

    def test_the_files_grammar_both_ways(self):
        for text in ("daily 06:35,10:35,14:35,18:35", "weekdays 07:05", "weekends 09:00", "mon,wed,fri 08:20", "monthly 1 09:00", "hourly :20",
                     "tue,fri 15:10"):
            self.assertEqual(W.to_file(W.parse_file(text)), text)
        # Days in week order, and the groups by name.
        self.assertEqual(W.to_file(W.parse_file("fri,mon 08:20")), "mon,fri 08:20")
        self.assertEqual(W.to_file(W.parse_file("mon,tue,wed,thu,fri 07:00")), "weekdays 07:00")
        for bad in ("", "daily", "daily 6:35", "daily 10:35,06:35", "daily 06:35,07:00", "monthly 29 09:00", "hourly 20", "funday 09:00",
                    "daily " + ",".join(f"{h:02d}:05" for h in range(0, 18, 2)), None, 7):
            self.assertIsNone(W.parse_file(bad), bad)

    def test_a_sentence_never_cron(self):
        self.assertEqual(W.words("daily 06:35,10:35,14:35,18:35", PT), "Every day at 6:35 AM, 10:35 AM, 2:35 PM and 6:35 PM")
        self.assertEqual(W.words("mon,wed,fri 08:20", PT), "Mon, Wed and Fri at 8:20 AM")
        self.assertEqual(W.words("mon,thu 08:45", PT), "Mon and Thu at 8:45 AM")
        self.assertEqual(W.words("weekdays 07:05,12:05,17:05", PT), "Every weekday at 7:05 AM, 12:05 PM and 5:05 PM")
        self.assertEqual(W.words("weekends 00:10", PT), "Saturdays and Sundays at 12:10 AM")
        self.assertEqual(W.words("tue 09:00", PT), "Every Tuesday at 9:00 AM")
        self.assertEqual(W.words("mon,tue,wed,thu,fri,sat 09:00", PT), "Every day but Sunday at 9:00 AM")
        self.assertEqual(W.words("hourly :20", PT), "Every hour at :20")
        self.assertEqual(W.words("monthly 2 09:00", PT), "On the 2nd of every month at 9:00 AM")
        self.assertIsNone(W.words("nonsense", PT))

    def test_on_the_viewers_clock(self):
        # 07:05 in Los Angeles is 16:05 in Berlin, the same day.
        self.assertEqual(W.words("weekdays 07:05", PT, BERLIN, self.NOW), "Every weekday at 4:05 PM")
        # 18:35 in Los Angeles is 03:35 the next day in Berlin: Mon becomes Tue.
        self.assertEqual(W.words("mon,thu 18:35", PT, BERLIN, self.NOW), "Tue and Fri at 3:35 AM")
        # Times that land on different days there: the job's own clock, named.
        self.assertEqual(W.words("mon 08:00,18:35", PT, BERLIN, self.NOW), f"Every Monday at 8:00 AM and 6:35 PM ({PT} time)")
        self.assertEqual(W.words("weekdays 07:05", PT, PT, self.NOW), "Every weekday at 7:05 AM")

    def test_next_runs_across_the_daylight_change(self):
        now = datetime(2026, 3, 7, 12, tzinfo=UTC)   # Sat 04:00 PST, the night before the spring change
        got = W.next_runs("daily 02:30", PT, now, 3)
        # Sun 02:30 does not exist in Los Angeles: it comes right after the jump (03:30 PDT, 10:30 UTC).
        self.assertEqual([iso(t) for t in got], ["2026-03-08T10:30:00Z", "2026-03-09T09:30:00Z", "2026-03-10T09:30:00Z"])
        self.assertEqual(len(W.next_runs("hourly :20", PT, now, 5)), 5)
        self.assertEqual(iso(W.next_runs("monthly 1 09:00", PT, now, 1)[0]), "2026-04-01T16:00:00Z")
        # The same occurrences as the store's calendar.
        start, end = datetime(2026, 10, 30, tzinfo=UTC), datetime(2026, 11, 4, tzinfo=UTC)
        for when in ("daily 01:30,06:35", "mon,wed,fri 08:20", "hourly :20", "monthly 1 09:00"):
            self.assertEqual(W.occurrences(when, PT, start, end), O.occurrences(when, PT, start, end), when)

    def test_structured_and_back(self):
        for text in ("daily 06:35,10:35", "weekdays 07:05", "mon,wed 08:20", "monthly 3 09:00", "hourly :20"):
            self.assertEqual(W.to_file(W.from_structured(W.structured(W.parse_file(text)))), text)
        self.assertEqual(W.to_file(W.from_structured({"days": ["fri", "mon"], "times": ["17:05", "07:05", "07:05"]})), "mon,fri 07:05,17:05")
        for bad in ({}, {"days": "daily"}, {"days": "someday", "times": ["07:00"]}, {"days": "daily", "times": ["7:00"]},
                    {"days": {"monthly": 30}, "times": ["09:00"]}, {"days": {"monthly": 2}, "times": ["09:00", "12:00"]}, {"hourly": 60},
                    {"days": [], "times": ["07:00"]}):
            with self.assertRaises(W.Invalid):
                W.from_structured(bad)

    def test_what_the_engine_refuses_in_plain_words(self):
        self.assertEqual(W.problems(W.parse_file("hourly :20")), ["Only a doctor runs every hour."])
        self.assertEqual(W.problems(W.parse_file("hourly :20"), doctor=True), [])
        close = W.from_structured({"days": "daily", "times": ["07:00", "07:30"]})
        self.assertEqual(W.problems(close), ["Times must be at least an hour apart."])
        self.assertEqual(W.runs_per_week("weekdays 07:05,12:05"), 10.0)
        self.assertEqual(W.runs_per_week("hourly :20"), 168.0)
        self.assertEqual(W.clock_minutes("daily 06:35,10:35"), {395, 635})


class WordsTest(unittest.TestCase):
    def test_outcomes_from_the_engines_words(self):
        self.assertEqual(B.outcome_of("filed", "filed a digest and 2 tickets", 2), "found")
        self.assertEqual(B.outcome_of("filed", "a new digest", None), "found")
        self.assertEqual(B.outcome_of("filed", "a digest that repeats the last one", None), "nothing")
        self.assertEqual(B.outcome_of("nothing", "checked, nothing new", None), "skipped")
        self.assertEqual(B.outcome_of("filed", "digest filed", None), "ran")
        self.assertEqual(B.outcome_of("failed", "failed", None), "failed")
        self.assertEqual(B.outcome_of("running", "running", None), "running")

    def test_where_and_what_it_costs(self):
        self.assertEqual(B.model_of({"model_tier": "local", "model": "hive"})["cost_words"], "Free")
        self.assertEqual(B.model_of({"model_tier": "frontier", "model": "gpt-6.2-sol"})["label"], "gpt-6.2-sol")
        self.assertEqual(B.model_of({"model_tier": "frontier"})["path"], "gateway")
        self.assertEqual(B.model_of({})["path"], "frontier")
        self.assertTrue(B.model_of({})["paid"])

    def test_groups(self):
        self.assertEqual(B.category_of({"kind": "doctor"}, "shift-doctor"), "doctor")
        self.assertEqual(B.category_of({}, "media-keeper"), "keeper")
        self.assertEqual(B.category_of({}, "competitor-watch"), "watcher")
        self.assertEqual(B.category_of({}, "mission-control"), "brief")
        self.assertEqual(B.category_of({"category": "watcher"}, "mission-control"), "watcher")

    def test_time_zones(self):
        self.assertEqual(B.check_tz("America/Los_Angeles"), "America/Los_Angeles")
        self.assertEqual(B.check_tz("UTC"), "UTC")
        for bad in ("Mars/Olympus", "../etc", "", "America/Los_Angeles/x/y", None):
            self.assertIsNone(B.check_tz(bad))

    def test_routes(self):
        self.assertIn(["schedules", "board"], S.OVERVIEW_ROUTES)
        self.assertEqual(S._route_method(["schedules", "runs"]), "GET")
        self.assertEqual(S._route_method(["t", "example-co", "schedules", "ci-doctor"]), "GET")


# ------------------------------------------------------------------ database

@unittest.skipUnless(DSN, "SESSIONS_TEST_DSN is not set")
class BoardTest(StatsCase):
    """Example Co (Los Angeles): a brief three times a day that found
    something, missed a slot while the tick ran (held for an account), and
    one while the tick was off; a watcher that failed last; a keeper that
    has said nothing new for days; a paused job; an automation. Night Block
    (a member of it is an outsider here): one job."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = cls.now
        cls.today = now.astimezone(B.whenwords.zone(PT)).date()
        day = cls.today - timedelta(days=2)
        cls.day = day
        reg = now - timedelta(days=20)
        t1, t2, t3 = local(PT, day, 6, 35), local(PT, day, 10, 35), local(PT, day, 14, 35)
        events = [catalog("brief", "daily 06:35,10:35,14:35", PT, reg, title="Mission Control", purpose="Your brief: what moved and what waits")]
        # Day -2: 06:35 found something; 10:35 held (no account), never ran; 14:35 the tick was off.
        events.append(catalog("brief", "daily 06:35,10:35,14:35", PT, t1 + timedelta(minutes=3), title="Mission Control",
                              purpose="Your brief: what moved and what waits",
                              last={"at": iso(t1 + timedelta(minutes=2)), "result": "filed", "words": "filed a digest and 2 tickets", "tickets": 2,
                                    "url": "https://github.example/run/1", "model": "hive", "duration_s": 600}))
        events.append(catalog("brief", "daily 06:35,10:35,14:35", PT, t2 + timedelta(minutes=20), title="Mission Control",
                              purpose="Your brief: what moved and what waits", note="due, but every Claude account is resting",
                              last={"at": iso(t1 + timedelta(minutes=2)), "result": "filed", "words": "filed a digest and 2 tickets", "tickets": 2,
                                    "url": "https://github.example/run/1", "model": "hive", "duration_s": 600}))
        cls.slots = (t1, t2, t3)
        # A watcher whose last run failed; a keeper that skipped, repeated and skipped for days.
        events.append(catalog("competitor-watch", "mon,wed,fri 08:20", PT, reg))
        last_fail = now - timedelta(hours=30)
        events.append(catalog("competitor-watch", "mon,wed,fri 08:20", PT, last_fail + timedelta(minutes=1),
                              last={"at": iso(last_fail), "result": "failed", "words": "failed", "failed_step": "model",
                                    "reason": "Failed at \u201cRun the model\u201d in Model: the model stopped at the run's token limit."}))
        # Its time is a few minutes ago, so today's run is still in its window
        # whenever the test runs.
        clock = (now - timedelta(minutes=5)).astimezone(B.whenwords.zone(PT))
        keeper_when = f"daily {clock.hour:02d}:{clock.minute:02d}"
        events.append(catalog("media-keeper", keeper_when, PT, local(PT, clock.date() - timedelta(days=6), clock.hour, clock.minute) - HOUR))
        for n in range(6, 0, -1):
            at = local(PT, clock.date() - timedelta(days=n), clock.hour, clock.minute) + timedelta(minutes=1)
            words, result = ("checked, nothing new", "nothing") if n % 2 else ("a digest that repeats the last one", "filed")
            events.append(catalog("media-keeper", keeper_when, PT, at + timedelta(minutes=1), last={"at": iso(at), "result": result, "words": words}))
        events.append(catalog("paused-job", "weekdays 07:05", PT, reg, enabled=False))
        events.append(catalog("trigger-dms", None, PT, reg, kind="automation", title="Trigger-word DMs", purpose="Sends the DM when a comment names the word",
                              trigger={"kind": "comment", "words": "A comment with a trigger word"}, state="on", fired_24h=37,
                              last_fired=iso(now - HOUR)))
        status, answer = cls.post_class(events, "example-co")
        assert status == 200, answer
        refused = [r for r in answer["receipts"] if r["status"] not in ("appended", "unchanged")]
        assert not refused, refused
        status, answer = cls.post_class([catalog("night-job", "weekdays 07:05", PT, reg)], "night-block")
        assert status == 200, answer
        # The tick was heard every hour of the last three weeks but the
        # afternoon of day -2 (14:00 to 18:00 PT).
        off = {local(PT, day, h).replace(minute=0) for h in range(14, 18)}
        hour, hours = (now - timedelta(days=21)).replace(minute=0, second=0, microsecond=0), []
        while hour <= now:
            if hour not in off:
                hours.append(hour)
            hour += HOUR
        conn = cls.connect()
        try:
            with conn.transaction():
                for tenant in (cls.example,):
                    for h in hours:
                        conn.execute("INSERT INTO tick_heard (tenant_id, hour) VALUES (%s, %s) ON CONFLICT DO NOTHING", (tenant.id, h))
        finally:
            conn.close()

    @classmethod
    def post_class(cls, events, tenant):
        import json
        headers = {"authorization": f"Bearer {cls.tokens['writer_broker']}", "session-tenant": tenant}
        status, answer, *_ = cls.writer.handle("POST", "/v1/append", headers, "192.0.2.1", json.dumps({"schema": 1, "events": events}).encode())
        return status, answer

    def board(self, query="?tz=America/Los_Angeles", token=None):
        status, answer = self.get("/v1/schedules/board" + query, token=token)
        self.assertEqual(status, 200, answer)
        return answer

    def job(self, answer, job_id):
        return next(j for j in answer["jobs"] if j["id"] == job_id)

    def test_every_job_and_automation_once_the_most_urgent_first(self):
        answer = self.board()
        ids = [(j["company"], j["id"]) for j in answer["jobs"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual({j["id"] for j in answer["jobs"]}, {"brief", "competitor-watch", "media-keeper", "paused-job", "night-job"})
        self.assertEqual([a["id"] for a in answer["automations"]], ["trigger-dms"])
        states = [j["state"] for j in answer["jobs"]]
        self.assertEqual(states, sorted(states, key=B.STATES.index))
        self.assertEqual(answer["summary"]["jobs"], 5)
        self.assertEqual(answer["summary"]["automations"], 1)
        self.assertEqual(answer["summary"]["by_company"], {"example-co": 5, "night-block": 1})

    def test_a_row(self):
        brief = self.job(self.board(), "brief")
        self.assertEqual(brief["purpose"], "Your brief: what moved and what waits")
        self.assertEqual(brief["when"]["words"], "Every day at 6:35 AM, 10:35 AM and 2:35 PM")
        self.assertEqual(brief["when"]["structured"], {"days": "daily", "times": ["06:35", "10:35", "14:35"]})
        self.assertEqual(len(brief["next"]), 5)
        self.assertTrue(all(a < b for a, b in zip(brief["next"], brief["next"][1:])))
        self.assertEqual(brief["where"]["label"], "Lab model")
        self.assertEqual(brief["cost"]["words"], "Free")
        self.assertEqual(brief["reads"], ["GitHub"])
        self.assertTrue(brief["can_change"])
        self.assertLessEqual(len(brief["strip"]), B.STRIP)
        self.assertNotIn("cron", brief["when"])

    def test_what_each_run_came_to_and_why_one_is_missing(self):
        brief = self.job(self.board(), "brief")
        t1, t2, t3 = self.slots
        by_at = {r["at"]: r for r in brief["strip"]}
        ran = by_at[iso(t1 + timedelta(minutes=2))]
        self.assertEqual((ran["outcome"], ran["started_by"], ran["scheduled_for"]), ("found", "clock", iso(t1)))
        self.assertEqual(ran["summary"], "Found something: filed 2 tickets")
        self.assertEqual((ran["model"], ran["duration_s"]), ("hive", 600))
        held = by_at[iso(t2)]
        self.assertEqual((held["outcome"], held["missed_reason"]), ("missed", "no_account"))
        self.assertEqual(held["summary"], "No account was free in its window")
        off = by_at[iso(t3)]
        self.assertEqual((off["outcome"], off["missed_reason"]), ("missed", "system_off"))
        self.assertEqual(off["summary"], "The system was off: no tick ran in its 3-hour window")
        # Every slot since then went by with no run and the tick running: never started.
        later = [r for r in brief["strip"] if r["at"] > iso(t3)]
        self.assertTrue(later and all(r["missed_reason"] == "not_started" for r in later))
        self.assertEqual(later[-1]["summary"], "No run in its 3-hour window: the tick never started it")
        self.assertIn(brief["state"], ("silent", "missed"))
        self.assertTrue(brief["needs_a_look"])

    def test_states(self):
        answer = self.board()
        watch = self.job(answer, "competitor-watch")
        self.assertEqual(watch["state"], "failing")
        failed = [r for r in watch["strip"] if r["outcome"] == "failed"]
        self.assertEqual(failed[-1]["summary"], "Failed in the model step")
        # Why, the engine's one line (scripts/agentlib/runreason.py), on the run and on the job's record.
        why = "Failed at \u201cRun the model\u201d in Model: the model stopped at the run's token limit."
        self.assertEqual(failed[-1].get("reason"), why)
        status, listed = self.get("/v1/schedules")
        self.assertEqual(status, 200, listed)
        self.assertEqual(next(s for s in listed["schedules"] if s["id"] == "competitor-watch")["last_run"]["reason"], why)
        keeper = self.job(answer, "media-keeper")
        self.assertEqual(keeper["state"], "gone_quiet")
        self.assertRegex(keeper["state_words"], r"^Ran [0-9]+×, nothing new for [0-9]+ days$")
        self.assertEqual({r["outcome"] for r in keeper["strip"]}, {"skipped", "nothing"})
        paused = self.job(answer, "paused-job")
        self.assertEqual((paused["state"], paused["next"], paused["ask"]["choices"][0]["kind"]), ("paused", [], "resume_job"))
        self.assertEqual(answer["summary"]["need_a_look"]["count"], sum(1 for j in answer["jobs"] if j["needs_a_look"]))

    def test_an_automation(self):
        dms = self.board()["automations"][0]
        self.assertEqual(dms["trigger"], {"kind": "comment", "words": "A comment with a trigger word"})
        self.assertEqual((dms["state"], dms["fired_24h"]), ("on", 37))

    def test_the_viewers_clock(self):
        brief = self.job(self.board("?tz=Europe/Berlin"), "brief")
        self.assertEqual(brief["when"]["words"], "Every day at 3:35 PM, 7:35 PM and 11:35 PM")
        self.assertEqual(self.get("/v1/schedules/board?tz=Nowhere/Land")[0], 400)

    def test_wake_clocks_and_outcomes(self):
        wake = self.board()["wake"]
        self.assertTrue(set(wake["outcomes"]) >= {"found", "nothing", "skipped", "failed", "missed", "to_come"})
        parts = {c["part"] for c in wake["clocks"]}
        self.assertIn("hourly", parts)
        self.assertTrue(parts <= {p[0] for p in B.PARTS} | {"hourly"})

    def test_the_day_line(self):
        start = local(PT, self.day, 0)
        status, answer = self.get(f"/v1/schedules/runs?from={iso(start)}&to={iso(start + timedelta(days=1))}&tz={PT}")
        self.assertEqual(status, 200, answer)
        lane = next(l for l in answer["lanes"] if l["id"] == "brief")
        self.assertEqual([r["outcome"] for r in lane["runs"]], ["found", "missed", "missed"])
        self.assertEqual(lane["words"], "expected 3, ran 1")
        self.assertEqual(lane["days"], [{"date": self.day.isoformat(), "expected": 3, "ran": 1, "missed": 2, "to_come": 0}])
        # Planned runs to come today, hollow.
        today = local(PT, self.today, 0)
        status, answer = self.get(f"/v1/schedules/runs?from={iso(today)}&to={iso(today + timedelta(days=1))}")
        lane = next(l for l in answer["lanes"] if l["id"] == "brief")
        self.assertTrue(all(r["outcome"] in ("planned", "missed") for r in lane["runs"]))
        self.assertEqual(self.get(f"/v1/schedules/runs?from={iso(today)}&to={iso(today + timedelta(days=15))}")[0], 400)
        self.assertEqual(self.get("/v1/schedules/runs")[0], 400)

    def test_one_jobs_page(self):
        status, answer = self.get(f"/v1/t/example-co/schedules/brief?tz={PT}")
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer["job"]["id"], "brief")
        self.assertLessEqual(len(answer["job"]["runs"]), 30)
        self.assertEqual(answer["job"]["runs"], sorted(answer["job"]["runs"], key=lambda r: r["at"], reverse=True))
        self.assertIsInstance(answer["job"]["changes"], list)
        self.assertIsInstance(answer["job"]["file_changes"], list)
        self.assertEqual(self.get("/v1/t/example-co/schedules/no-such-job")[0], 404)
        self.assertEqual(self.get("/v1/t/example-co/schedules/Bad_Id")[0], 400)
        status, answer = self.get("/v1/t/example-co/schedules/trigger-dms")
        self.assertEqual(answer["automation"]["id"], "trigger-dms")

    def test_who_sees_what(self):
        # A member and a viewer read; only an owner may change.
        member = self.board(token=KEYS.token(sub=MEMBER))
        self.assertEqual({j["company"] for j in member["jobs"]}, {"example-co"})
        self.assertFalse(any(j["can_change"] for j in member["jobs"]))
        viewer = self.board(token=KEYS.token(sub=VIEWER))
        self.assertFalse(any(j["can_change"] for j in viewer["jobs"]))
        # Narrowed to one company; another's is simply absent.
        self.assertEqual({j["company"] for j in self.board("?companies=night-block")["jobs"]}, {"night-block"})
        self.assertEqual(self.get("/v1/t/night-block/schedules/night-job", token=KEYS.token(sub=MEMBER))[0], 404)

    def test_the_service_port(self):
        status, answer = self.svc("/v1/svc/schedules/board")
        self.assertEqual(status, 200, answer)
        self.assertEqual({j["company"] for j in answer["jobs"]}, {"example-co"})
        self.assertFalse(any(j["can_change"] for j in answer["jobs"]))
        status, _ = self.svc("/v1/t/example-co/schedules/brief")
        self.assertEqual(status, 200)

    def test_the_catalog_takes_the_new_keys_and_refuses_others(self):
        reg = self.now - timedelta(days=1)
        status, answer = self.post([catalog("odd-job", "daily 08:05", PT, reg, colour="red")], tenant="example-co")
        self.assertEqual(answer["receipts"][0]["status"], "refused")
        status, answer = self.post([catalog("odd-auto", "daily 08:05", PT, reg, kind="automation", trigger={"kind": "x", "words": "y"})],
                                   tenant="example-co")
        self.assertEqual(answer["receipts"][0]["reason"], "automation_needs_title_and_trigger")
        # The calendar and the statistics leave an automation out.
        status, stats = self.get("/v1/stats?companies=example-co")
        self.assertNotIn("trigger-dms", {j["id"] for j in stats["schedules"]["jobs"]} if "jobs" in stats["schedules"] else set())


if __name__ == "__main__":
    unittest.main()
