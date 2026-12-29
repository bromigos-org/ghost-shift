"""The scheduled jobs' runs on the lab forge as the shift doctor reads them (scripts/agentlib/chainreads.py), and what its two checks make of them."""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from agentlib import brokerclient, chainreads, doctor  # noqa: E402
from agentlib.forgeread import ForgeError  # noqa: E402
import doctor as doctor_steps  # noqa: E402

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
JOB = "---\nname: Nightly\nwhen: daily 06:00\ntools: [tracker-read]\n---\nRead the tracker snapshot, and say what changed in it since the last run.\n"


def key(n: int) -> str:
    return f"st-{n:032x}"


def step(name, state="over", run=None, why=None):
    return {"step": name, "state": state, "try": 1, "run": run, "why": why, "since": None}


def chain(n, hours, *steps, name="schedule nightly", state="over", why=None, **more):
    at = NOW - timedelta(hours=hours)
    return {"start": key(n), "home": "acme/control", "kind": "schedule", "name": name, "state": state, "why": why, "created_at": doctor.iso(at),
            "over_at": None if state == "open" else doctor.iso(at + timedelta(minutes=9)), "steps": list(steps), "not_kept": None, "waiting_since": None, **more}


FILED = (step("prepare", run=70), step("model", run=71), step("file", run=72, why="run 72 asked 0"))


class Reading(unittest.TestCase):
    def read(self, *answers, hours=360):
        with mock.patch.object(brokerclient, "post", side_effect=list(answers)) as post:
            try:
                return chainreads.scheduled("http://broker", hours)
            finally:
                self.asked = [call.args[3] for call in post.call_args_list]
                self.bearers = {call.args[2] for call in post.call_args_list}

    def page(self, *chains, more=False):
        return 200, {"schema": 1, "chains": list(chains), "more": more}

    def test_page_by_page_with_the_steps_own_grant(self):
        runs, since = self.read(self.page(chain(3, 1, *FILED), chain(2, 2, *FILED), more=True), self.page(chain(1, 3, *FILED)))
        self.assertEqual(([r["chain"] for r in runs], since), ([key(3), key(2), key(1)], ""))
        self.assertEqual(self.asked, [{"schema": 1, "hours": 360, "kind": "schedule", "before": before} for before in (None, key(2))])
        self.assertEqual(self.bearers, {brokerclient.step_grant})

    def test_a_list_cut_short_says_since_when_it_was_read(self):
        with mock.patch.object(chainreads, "MAX_PAGES", 2):
            _runs, since = self.read(self.page(chain(3, 1, *FILED), more=True), self.page(chain(2, 30, *FILED), more=True))
        self.assertEqual(since, doctor.iso(NOW - timedelta(hours=30)))

    def test_a_list_that_moved_on_is_read_again_from_the_top_once(self):
        gone = (409, {"error": "unknown_start"})
        runs, _since = self.read(self.page(chain(3, 1, *FILED), more=True), gone, self.page(chain(4, 0, *FILED)))
        self.assertEqual([r["chain"] for r in runs], [key(4)], "nothing twice")
        with self.assertRaises(ForgeError):
            self.read(self.page(chain(3, 1, *FILED), more=True), gone, gone)

    def test_what_was_not_read_is_never_an_empty_list(self):
        for answer in ((503, {}), (403, {"error": "forbidden"}), (200, {}), (200, {"schema": 1, "chains": None, "more": False}), (200, {"schema": 1, "chains": []}),
                       self.page({**chain(1, 1, *FILED), "state": "asleep"}), self.page("x"), brokerclient.NoToken("no grant"), OSError("gone")):
            with self.subTest(answer=answer), self.assertRaises(ForgeError):
                self.read(answer)
        with self.assertRaises(ForgeError):
            chainreads.scheduled("", 1)

    def test_how_a_chain_ended(self):
        for made, ended, number in ((chain(1, 1, *FILED), ("completed", "success"), 72),
                                    # The model never answered, and what there was is filed all the same.
                                    (chain(1, 1, step("prepare", run=70), step("model", "failed"), step("file", run=73, why="run 73 asked 2 in forge issues 100431")), ("completed", "success"), 73),
                                    (chain(1, 1, step("prepare", run=70, why="run 70 asked 0")), ("completed", "skipped"), key(1)),
                                    (chain(1, 1, step("prepare", "started", run=70), state="open"), ("in_progress", None), key(1)),
                                    (chain(1, 1, step("prepare", run=70), step("file", "failed", run=75), state="failed", why="3 tries: the run ended: failure"), ("completed", "failure"), 75)):
            run = chainreads.as_run(made)
            with self.subTest(ended=ended):
                self.assertEqual(((run["status"], run["conclusion"]), run["id"], run["html_url"], run["chain"]), (ended, number, None, key(1)))
        self.assertEqual((run["failed"], run["why"]), ("file", "3 tries: the run ended: failure"))


class TheDoctor(unittest.TestCase):
    """From the chains to the two checks' findings."""

    def look(self, chains, now=NOW, seen=None, digests=(), cut=""):
        class Records:
            def paginate(self, path, params=None, **_more):
                if not path.endswith("/issues"):
                    raise AssertionError(f"asked: {path}")
                return list(digests)

        def there(hours):
            self.assertEqual(hours, 360)
            if chains is None:
                raise ForgeError(503, "/v1/chain/show", "away")
            return [chainreads.as_run(c) for c in chains], cut
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge"}):
            with open(os.path.join(folder, "nightly.md"), "w", encoding="utf-8") as handle:
                handle.write(JOB)
            collector = doctor_steps.Collector(Records(), "acme", [], now, control_repo="control", schedules_dir=folder, schedules_seen=seen, forge_schedules=("nightly",), chains=there)
            collector.scheduled_workflows = lambda: []
            health = collector.schedule_health()
        self.collector = collector
        github = {"org": "acme", "control_repo": "control", "taken_at": doctor.iso(now), "schedule_health": health}
        return doctor.check_silent_schedules(github), doctor.check_failing_schedules(github)

    KNOWN = {"nightly": "2026-11-01T00:00:00Z", "forge:nightly": "2026-12-25T00:00:00Z"}

    def digest(self, hours, number=5):
        return {"number": number, "created_at": doctor.iso(NOW - timedelta(hours=hours) + timedelta(minutes=8)), "title": "Nightly: a day", "html_url": "https://forge.example/5",
                "user": {"login": "github-actions[bot]"}, "body": "x"}

    def test_a_job_that_runs_and_files_is_fine(self):
        self.assertEqual(self.look([chain(1, 6, *FILED)], seen=self.KNOWN, digests=[self.digest(6)]), ([], []))

    def test_one_that_never_came_is_silent_and_one_without_a_digest_is_said_by_its_chain(self):
        (found,), failing = self.look([], seen=self.KNOWN)
        self.assertEqual((found.key, found.facts["problems"], failing), ("silent_schedules:nightly", ["no_run"], []))
        (found,), _ = self.look([chain(1, 6, *FILED)], seen=self.KNOWN, digests=[self.digest(30)])
        self.assertEqual(found.facts["problems"], ["success_without_digest"])
        self.assertIn(f"succeeded (`{key(1)}`)", found.ticket_body)
        self.assertNotIn("None", found.ticket_body)
        self.assertEqual(self.look([chain(1, 6, step("prepare", run=70))], seen=self.KNOWN, digests=[self.digest(30)])[0], [], "its first step found nothing to do")

    def test_after_the_switch_its_clock_starts_on_the_forge(self):
        """Its runs at GitHub are in no list the forge has: a daily job is not silent an hour after the switch."""
        seen = {"nightly": "2026-11-01T00:00:00Z"}
        self.assertEqual(self.look([], seen=seen)[0], [])
        seen = self.collector.schedules_seen
        self.assertEqual((seen["nightly"], seen["forge:nightly"]), ("2026-11-01T00:00:00Z", doctor.iso(NOW)))
        for hours, silent in ((47, 0), (49, 1)):
            self.assertEqual(len(self.look([], now=NOW + timedelta(hours=hours), seen=seen)[0]), silent, hours)

    def test_chains_that_could_not_be_read_say_nothing_and_close_nothing(self):
        self.assertEqual(self.look(None, seen=self.KNOWN), ([], []))
        self.assertIn("scheduled runs on the lab's forge: 503", " ".join(self.collector.problems))
        self.assertLessEqual({"silent_schedules", "failing_schedules"}, self.collector.unread_checks)
        self.assertEqual(self.collector.schedules_seen["forge:nightly"], self.KNOWN["forge:nightly"])

    def test_only_what_was_read_is_judged(self):
        self.assertEqual(self.look([], seen=self.KNOWN, digests=[self.digest(6)], cut=doctor.iso(NOW - timedelta(hours=20)))[0], [])

    def test_a_failed_one_is_a_ticket_with_the_chains_own_reason(self):
        failed = chain(2, 6, step("prepare", run=70), step("file", "failed", run=75), state="failed", why="3 tries: the run ended: failure")
        _silent, (found,) = self.look([failed, chain(1, 30, *FILED)], seen=self.KNOWN)
        self.assertEqual((found.key, found.facts["cause"]), ("failing_schedules:nightly", "N tries: the run ended: failure"))
        self.assertIn(key(2), found.ticket_body)
        self.assertNotIn("artifacts", found.ticket_body)
        self.assertEqual(self.look([chain(3, 1, *FILED), failed], seen=self.KNOWN, digests=[self.digest(1)])[1], [], "it runs again")


if __name__ == "__main__":
    unittest.main()
