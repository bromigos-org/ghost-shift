"""The shift doctor's `tick_gaps` check (docs/shift-doctor.md):
gaps of more than 15 minutes between the tick runs' starts in the last day,
and who started the ticks again."""

import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from fake_github import NOW  # noqa: F401  (sets up the import path)

import doctor as doctor_steps
from agentlib import doctor, schedules

TAKEN = datetime(2026, 12, 3, 4, 0, tzinfo=timezone.utc)
BOT = {"by": "github-actions[bot]", "by_type": "Bot"}


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def at(hour, minute):
    return iso(datetime(2026, 12, 3, hour, minute, tzinfo=timezone.utc))


def run(number, created, event="workflow_dispatch", **by):
    return {"id": number, "created_at": created, "event": event, "url": f"https://github.com/acme/agents/actions/runs/{number}", **(by or BOT)}


def every_ten(start_hour, start_minute, count, first=100):
    start = datetime(2026, 12, 3, start_hour, start_minute, tzinfo=timezone.utc)
    return [run(first + n, iso(start + timedelta(minutes=10 * n))) for n in range(count)]


def check(ticks, beats=(), taken=TAKEN):
    return doctor.check_tick_gaps({"org": "acme", "control_repo": "agents", "taken_at": iso(taken),
                                   "tick_runs": {"tick": list(ticks), "heartbeat": list(beats)}})


class TickGaps(unittest.TestCase):
    def test_ticks_every_ten_minutes_say_nothing(self):
        self.assertEqual(check(every_ten(3, 0, 6) + [run(9, at(3, 55))]), [])

    def test_the_night_of_bromi_1209(self):
        """The chain broke at 00:26; events started a tick at 03:12; a
        person dispatched the heartbeat at 03:32, whose beat started one at 03:35."""
        ticks = [run(1, at(0, 3)), run(2, at(0, 13)), run(3, at(3, 12)), run(4, at(3, 35)), run(5, at(3, 45)), run(6, at(3, 55))]
        beats = [run(50, at(0, 13)), run(51, at(3, 32), by="pat", by_type="User")]
        first, second = check(ticks, beats)
        (event,) = [f for f in (first, second) if f.facts["to"] == at(3, 12)]
        (person,) = [f for f in (first, second) if f.facts["to"] == at(3, 35)]
        self.assertEqual((event.key, event.check, event.action, event.repo), ("tick_gaps:2026-12-03T00:13:00Z", "tick_gaps", "none", ""))
        self.assertEqual(event.facts, {"from": at(0, 13), "to": at(3, 12), "minutes": 179, "restarted_by": "event", "actor": None})
        self.assertEqual(event.severity, "info")
        self.assertIn("from 2026-12-03T00:13:00Z to 2026-12-03T03:12:00Z (179 min)", event.summary)
        self.assertIn("a review or work run that ended", event.summary)
        self.assertEqual(person.facts, {"from": at(3, 12), "to": at(3, 35), "minutes": 23, "restarted_by": "person", "actor": "pat"})
        self.assertEqual(person.severity, "slow", "nothing automatic brought it back")
        self.assertIn("a person (`pat`) started them again ([the heartbeat run](https://github.com/acme/agents/actions/runs/51))", person.summary)
        self.assertNotIn("@", person.summary, "no mention of a person")

    def test_the_keeper_restarted_it(self):
        ticks = [run(1, at(1, 0)), run(2, at(1, 40))]
        beats = [run(60, at(1, 38), by="bromigos-tick-keeper[bot]", by_type="Bot")]
        (gap,) = check(ticks, beats, taken=datetime(2026, 12, 3, 1, 45, tzinfo=timezone.utc))
        self.assertEqual((gap.facts["restarted_by"], gap.facts["actor"], gap.facts["minutes"], gap.severity),
                         ("keeper", "bromigos-tick-keeper[bot]", 40, "info"))
        self.assertIn("the tick keeper", gap.summary)

    def test_schedules_and_the_chain(self):
        taken = datetime(2026, 12, 3, 0, 50, tzinfo=timezone.utc)
        (hourly,) = check([run(1, at(0, 0)), run(2, at(0, 45))], [run(70, at(0, 43), event="schedule", by="someone", by_type="User")], taken=taken)
        self.assertEqual((hourly.facts["restarted_by"], hourly.facts["actor"]), ("schedule", None))
        (chain,) = check([run(1, at(0, 0)), run(2, at(0, 45))], [run(71, at(0, 44))], taken=taken)
        self.assertEqual(chain.facts["restarted_by"], "chain")
        (cron,) = check([run(1, at(0, 0)), run(2, at(0, 47), event="schedule")], taken=taken)
        self.assertEqual(cron.facts["restarted_by"], "tick_schedule")
        (direct,) = check([run(1, at(0, 0)), run(2, at(0, 47), by="someone", by_type="User")], taken=taken)
        self.assertEqual((direct.facts["restarted_by"], direct.facts["actor"]), ("person", "someone"))

    def test_a_heartbeat_before_the_gap_does_not_count(self):
        ticks = [run(1, at(1, 0)), run(2, at(1, 30))]
        beats = [run(80, at(0, 59), by="someone", by_type="User")]
        (gap,) = check(ticks, beats, taken=datetime(2026, 12, 3, 1, 35, tzinfo=timezone.utc))
        self.assertEqual(gap.facts["restarted_by"], "event")

    def test_an_open_gap(self):
        (gap,) = check([run(1, at(3, 0)), run(2, at(3, 10))])
        self.assertEqual(gap.facts, {"from": at(3, 10), "to": None, "minutes": 50, "restarted_by": None, "actor": None})
        self.assertEqual(gap.severity, "slow")
        self.assertIn("still open", gap.summary)

    def test_exactly_fifteen_minutes_and_older_than_a_day(self):
        self.assertEqual(check([run(1, at(3, 30)), run(2, at(3, 45)), run(3, at(3, 55))]), [])
        old = iso(TAKEN - timedelta(hours=30))
        self.assertEqual(check([run(1, old)] + every_ten(3, 0, 6) + [run(9, at(3, 55))]), [], "a run older than a day is not read")

    def test_the_same_gap_is_the_same_finding_until_it_closes(self):
        (open_,) = check([run(1, at(3, 10))])
        (closed,) = check([run(1, at(3, 10)), run(2, at(3, 50))], taken=datetime(2026, 12, 3, 3, 55, tzinfo=timezone.utc))
        self.assertEqual(open_.key, closed.key)
        self.assertNotEqual(open_.fingerprint, closed.fingerprint)

    def test_nothing_to_read_is_no_finding(self):
        self.assertEqual(doctor.check_tick_gaps({"control_repo": "agents", "taken_at": iso(TAKEN)}), [])
        self.assertEqual(doctor.check_tick_gaps({"control_repo": "agents", "taken_at": iso(TAKEN), "tick_runs": {}}), [])
        self.assertEqual(check([]), [])

    def test_it_is_a_check_a_schedule_may_list(self):
        self.assertIn("tick_gaps", schedules.DOCTOR_CHECKS)
        self.assertIn(("tick_gaps", doctor.check_tick_gaps), doctor.CHECKS)


class TheCollector(unittest.TestCase):
    def test_it_reads_the_last_days_tick_and_heartbeat_runs(self):
        gh = mock.Mock()
        asked = []

        def paginate(path, params=None, key=None, max_pages=50):
            asked.append((path, dict(params or {}), key, max_pages))
            return [{"id": 7, "created_at": "2026-12-03T03:32:31Z", "event": "workflow_dispatch", "html_url": "u", "name": "x",
                     "triggering_actor": {"login": "someone", "type": "User", "email": "hidden"}, "actor": {"login": "other", "type": "User"}}]
        gh.paginate.side_effect = paginate
        found = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="agents").tick_runs()
        self.assertEqual([a[0] for a in asked], ["repos/acme/agents/actions/workflows/tick.yml/runs", "repos/acme/agents/actions/workflows/heartbeat.yml/runs"])
        self.assertEqual(asked[0][1], {"created": ">=2026-12-02T04:00:00Z"})
        self.assertEqual((asked[0][2], asked[0][3]), ("workflow_runs", doctor_steps.MAX_TICK_RUN_PAGES))
        self.assertEqual(found["tick"], [{"id": 7, "created_at": "2026-12-03T03:32:31Z", "event": "workflow_dispatch", "url": "u", "by": "someone", "by_type": "User",
                                          "status": None, "conclusion": None, "updated_at": None}])
        self.assertIsNone(found["heartbeat_failed"], "no finished beat failed: nothing more is read")

    def test_a_list_that_cannot_be_read_leaves_the_check_out(self):
        gh = mock.Mock()
        gh.paginate.side_effect = doctor_steps.GitHubError(403, "GET", "x", "rate limited")
        collector = doctor_steps.Collector(gh, "acme", [], TAKEN, control_repo="agents")
        self.assertEqual(collector.tick_runs(), {})
        self.assertTrue(any("tick runs" in line for line in collector.problems))
        self.assertEqual(doctor_steps.Collector(mock.Mock(), "acme", [], TAKEN).tick_runs(), {})


if __name__ == "__main__":
    unittest.main()
