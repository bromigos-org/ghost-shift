"""A scheduled job that starts when something happens (docs/schedules.md,
"Starting on an event"; agentlib/schedevents.py). The tick
decides from the engine's own sources; each event key starts one run; the
caps fold what is over them into the next run; nothing an outsider typed
starts work. Fixtures only: made-up jobs, repositories and items.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW

from agentlib import markers, planner, schedcatalog, schedevents, schedules

import act  # scripts/act.py

JOB = ("---\nname: Release notes\nwhen: daily 03:00\ntools: [github-read]\n{extra}---\n"
       "When a pull request labelled release-note merges, draft the release notes from it.\n")
MERGED = "on:\n  merged:\n    label: release-note\n    repos: [app]\n"
ALLOWED = frozenset({"alice", "acme-agent[bot]"})


def job(extra=MERGED):
    return schedules.parse("release-notes", JOB.format(extra=extra))


def pull(number, at, author="alice", label="release-note", fork=False):
    repo = {"full_name": "acme/app", "fork": False}
    return {"number": number, "merged_at": markers.iso(at), "user": {"login": author}, "labels": [{"name": label}],
            "head": {"repo": {"full_name": "someone/app" if fork else "acme/app", "fork": fork}}, "base": {"repo": repo}}


class TheFile(unittest.TestCase):
    def test_triggers_are_strict_and_never_widen_a_read(self):
        found = job(MERGED + "  tracker:\n    project: ENG\n    to: completed\n")
        self.assertEqual(found.on, {"merged": {"repos": ("app",), "label": "release-note"}, "tracker": {"project": "ENG", "to": "completed"}})
        self.assertEqual((found.max_per_hour, found.max_per_day), (2, 12))
        admin = ("---\nname: Funnel watch\nwhen: daily 03:00\ntools: [admin-read]\nadmin_reads: [funnel_health]\non:\n  admin:\n    read: funnel_health\n"
                 "---\nSay what moved in the funnel since the last change.\n")
        self.assertEqual(schedules.parse("funnel-watch", admin).on, {"admin": {"read": "funnel_health"}})
        with self.assertRaises(schedules.ScheduleError, msg="a read the job does not name"):
            schedules.parse("funnel-watch", admin.replace("read: funnel_health", "read: cost_guard"))
        for bad in ("on:\n  merged:\n    repos: [app]\n", "on:\n  comment:\n    repos: [app]\n", "on:\n  released:\n    repos: [../x]\n",
                    "on:\n  tracker:\n    project: eng\n    to: done\n", MERGED + "max_per_hour: 7\n", "max_per_hour: 2\n",
                    "on:\n  released:\n    repos: [a, b, c, d, e, f]\n"):
            with self.assertRaises(schedules.ScheduleError, msg=bad):
                job(bad)
        with self.assertRaises(schedules.ScheduleError, msg="never hourly"):
            schedules.parse("x", JOB.format(extra=MERGED).replace("daily 03:00", "hourly :20").replace("tools: [github-read]", "tools: [github-read]\nkind: doctor"))

    def test_the_card_says_how_often_it_is_checked(self):
        words = schedevents.words(job().on, 2, 12)
        self.assertIn("checked every 10 minutes", words)
        self.assertIn("at most 2 an hour", words)
        (event,) = schedcatalog.catalog_events("example", "example", [job()], None, None, "America/Los_Angeles", 3, NOW)
        self.assertEqual(event["payload"]["trigger"], {"kind": "event", "words": words})


class NothingFromOutside(unittest.TestCase):
    def test_a_merged_pull_request_counts_only_from_an_allowed_author_and_never_a_fork(self):
        since = NOW - timedelta(hours=2)
        pulls = {"app": [pull(1, NOW - timedelta(minutes=5)), pull(2, NOW - timedelta(minutes=5), author="stranger"),
                         pull(3, NOW - timedelta(minutes=5), fork=True), pull(4, NOW - timedelta(minutes=5), label="other"),
                         pull(5, NOW - timedelta(hours=3)), pull(6, NOW - timedelta(minutes=5), author="acme-agent[bot]")]}
        found = schedevents.merged(job().on["merged"], pulls, ALLOWED, since)
        self.assertEqual([e["key"] for e in found], ["merged/app#1", "merged/app#6"])

    def test_a_release_counts_only_from_an_allowed_author_and_never_a_draft(self):
        releases = {"app": [{"tag_name": "v1.2.0", "published_at": markers.iso(NOW), "author": {"login": "alice"}},
                            {"tag_name": "v1.3.0", "published_at": markers.iso(NOW), "author": {"login": "stranger"}},
                            {"tag_name": "v1.4.0", "published_at": markers.iso(NOW), "author": {"login": "alice"}, "draft": True}]}
        found = schedevents.released({"repos": ("app",)}, releases, ALLOWED, NOW - timedelta(hours=1))
        self.assertEqual([e["ref"] for e in found], ["app@v1.2.0"])

    def test_a_tracker_item_counts_as_a_work_item_never_an_intake_proposal(self):
        index = {"projects": [{"identifier": "ENG", "items": [
            {"ref": "ENG-1", "state": "Done", "group": "completed", "updated_at": markers.iso(NOW)},
            {"ref": "ENG-2", "state": "Done", "group": "completed", "updated_at": markers.iso(NOW)},
            {"ref": "ENG-3", "state": "In Progress", "group": "started", "updated_at": markers.iso(NOW)},
            {"ref": "ENG-4", "state": "Done", "group": "completed", "updated_at": markers.iso(NOW - timedelta(days=3))}],
            "intake": [{"ref": "ENG-2", "status": "declined"}]}]}
        found = schedevents.tracker({"project": "ENG", "to": "completed"}, index, NOW - timedelta(hours=1))
        self.assertEqual([e["key"] for e in found], ["tracker/ENG/ENG-1/done"])
        self.assertEqual(found[0]["ref"], "ENG-1 to completed", "the reference only, never a title")

    def test_an_admin_read_counts_when_its_hash_changed_and_its_first_hash_is_a_baseline(self):
        prints = {"funnel_health": "a" * 64}
        self.assertEqual(schedevents.admin({"read": "funnel_health"}, prints, None, NOW), [])
        self.assertEqual(schedevents.admin({"read": "funnel_health"}, prints, "a" * 16, NOW), [])
        (event,) = schedevents.admin({"read": "funnel_health"}, prints, "b" * 16, NOW)
        self.assertEqual((event["key"], event["ref"]), ("admin/funnel_health/" + "a" * 16, "funnel_health"))


class Storms(unittest.TestCase):
    def events(self, n):
        return [{"kind": "merged", "key": f"merged/app#{i}", "ref": f"app#{i}", "at": NOW - timedelta(minutes=n - i)} for i in range(n)]

    def test_the_caps_fold_the_rest_into_the_next_run(self):
        start, chosen, waiting, next_at = schedevents.decide(self.events(3), [], NOW, 2, 12)
        self.assertEqual((start, len(chosen), waiting, next_at), (True, 3, 0, None), "one run covers every event waiting")
        started = [NOW - timedelta(minutes=50), NOW - timedelta(minutes=10)]
        start, chosen, waiting, next_at = schedevents.decide(self.events(3), started, NOW, 2, 12)
        self.assertEqual((start, waiting, next_at), (False, 3, NOW + timedelta(minutes=10)))
        day = [NOW - timedelta(hours=h) for h in range(2, 14)]
        self.assertEqual(schedevents.decide(self.events(1), day, NOW, 2, 12)[:3], (False, [], 1))
        start, chosen, waiting, _next = schedevents.decide(self.events(schedevents.MAX_PER_RUN + 5), [], NOW, 2, 12)
        self.assertEqual((len(chosen), waiting), (schedevents.MAX_PER_RUN, 5))

    def test_a_ledger_line_round_trips_and_a_cancel_frees_its_keys(self):
        entry = {"keys": ["merged/app#1"], "started": True, "at": markers.iso(NOW), "refs": ["app#1"], "nonce": "0123456789abcdef"}
        comments = [fx.comment(schedevents.line("release-notes", 77, entry), user=fx.ACTIONS_BOT),
                    fx.comment(schedevents.line("release-notes", 78, dict(entry, keys=["merged/app#2"], nonce="fedcba9876543210")), user=fx.ACTIONS_BOT),
                    fx.comment(schedevents.cancel("release-notes", 78, "fedcba9876543210"), user=fx.ACTIONS_BOT),
                    fx.comment(schedevents.line("release-notes", 79, dict(entry, keys=["merged/app#3"])), user="mallory")]
        found = schedevents.lines(comments, fx.ACTIONS_BOT)
        self.assertEqual([l["keys"] for l in found], [["merged/app#1"]])
        self.assertEqual(schedevents.unpack(schedevents.pack([{"kind": "merged", "ref": "app#1", "key": "x"}])), [{"kind": "merged", "ref": "app#1"}])
        self.assertEqual(schedevents.unpack('[{"kind": "merged", "ref": "<script>"}]'), [])


class Tick(unittest.TestCase):
    def plan(self, gh, jobs):
        return planner.build_plan(fx.cfg(), gh, NOW, 2, jobs)

    def events_issue(self, gh, *entries):
        comments = [fx.comment(schedevents.line("release-notes", 4000 + n, dict(e, nonce=f"{n:016x}")), user=fx.ACTIONS_BOT) for n, e in enumerate(entries)]
        gh.state_issue(schedevents.TITLE, 91, comments)

    def test_first_a_baseline_then_one_start_per_event(self):
        gh = fx.FakeGitHub()
        gh.closed_pull_map["app"] = [pull(1, NOW - timedelta(minutes=5))]
        actions = self.plan(gh, [job()])["actions"]
        (baseline,) = [a for a in actions if a["type"] == "schedule_event_line"]
        self.assertTrue(baseline["entry"]["keys"][0].startswith("baseline/"))
        self.assertEqual([a for a in actions if a["type"] == "schedule" and not a.get("late")], [], "what happened before the trigger was set does not start it")
        # Seen before: a merge after the baseline starts one run, written down first.
        gh = fx.FakeGitHub()
        gh.closed_pull_map["app"] = [pull(1, NOW - timedelta(minutes=5)), pull(2, NOW - timedelta(minutes=4), author="stranger")]
        self.events_issue(gh, dict(baseline["entry"], at=markers.iso(NOW - timedelta(hours=1))))
        (start,) = [a for a in self.plan(gh, [job()])["actions"] if a["type"] == "schedule" and not a.get("late")]
        self.assertEqual(json.loads(start["events"]), [{"kind": "merged", "ref": "app#1"}])
        self.assertEqual(start["event_entry"]["keys"], ["merged/app#1"])
        # Once started on, never again.
        self.events_issue(gh, dict(baseline["entry"], at=markers.iso(NOW - timedelta(hours=1))),
                          dict(start["event_entry"], at=markers.iso(NOW - timedelta(minutes=2))))
        self.assertEqual([a for a in self.plan(gh, [job()])["actions"] if a["type"] == "schedule" and not a.get("late")], [])

    def test_over_the_cap_the_card_says_they_wait(self):
        gh = fx.FakeGitHub()
        gh.closed_pull_map["app"] = [pull(9, NOW - timedelta(minutes=3))]
        base = {"keys": [f"baseline/{schedevents.digest(job().on)}"], "started": False, "at": markers.iso(NOW - timedelta(hours=5))}
        earlier = [{"keys": [f"merged/app#{n}"], "started": True, "at": markers.iso(NOW - timedelta(minutes=10 * n))} for n in (1, 2)]
        self.events_issue(gh, base, *earlier)
        plan = self.plan(gh, [job()])
        self.assertEqual([a for a in plan["actions"] if a["type"] == "schedule" and not a.get("late")], [])
        (report,) = [s for s in plan["schedules"] if s["id"] == "release-notes"]
        self.assertTrue(report["events_note"].startswith("1 event(s) waiting; next start"), report)
        self.assertIn("at most 2 an hour", report["events_note"])

    def test_act_writes_the_events_down_before_it_starts_the_run_and_frees_them_if_it_cannot(self):
        control = fx.FakeGitHub()
        actor = act.Actor(fx.cfg(), fx.FakeGitHub(), control, "main")
        entry = {"keys": ["merged/app#1"], "started": True, "at": markers.iso(NOW), "refs": ["app#1"]}
        action = {"type": "schedule", "id": "release-notes", "why": "started on 1 event(s): app#1", "runner": "acme-lab", "account": 1,
                  "timeout_minutes": 60, "events": '[{"kind":"merged","ref":"app#1"}]', "event_entry": entry}
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [action]})
        kinds = [entry[0] for entry in control.log]
        self.assertLess(kinds.index("comment"), kinds.index("dispatch"), "written down before it is started")
        (dispatched,) = control.did("dispatch")
        self.assertEqual(dispatched[3]["events"], '[{"kind":"merged","ref":"app#1"}]')
        (line,) = [entry for entry in control.log if entry[0] == "comment"][:1]
        self.assertIn("merged/app#1", line[-1])
        # A run that could not be started frees its events for the next tick.
        from agentlib.github import GitHubError
        control = fx.FakeGitHub()
        control.fail["dispatch"] = GitHubError(422, "POST", "dispatches", "no")
        actor = act.Actor(fx.cfg(), fx.FakeGitHub(), control, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [action]})
        bodies = [entry[-1] for entry in control.log if entry[0] == "comment"]
        written = schedevents.lines([fx.comment(b, user=fx.ACTIONS_BOT) for b in bodies], fx.ACTIONS_BOT)
        self.assertEqual(written, [], "the cancel line frees the keys")


class Fetch(unittest.TestCase):
    """The tick's fetch step: the tracker index of the projects a job names,
    and each admin job's one read, asked with that job's audience."""

    def test_it_asks_for_what_the_jobs_name_and_keeps_hashes_only(self):
        import tempfile

        import tickets_tick
        tracker = schedules.parse("done-watch", JOB.format(extra="on:\n  tracker:\n    project: ENG\n    to: completed\n"))
        reads = schedules.parse("cost-watch", "---\nname: Cost watch\nwhen: daily 03:00\ntools: [admin-read]\nadmin_reads: [cost_guard]\n"
                                              "audience: owners\non:\n  admin:\n    read: cost_guard\n---\nSay what moved in the cost since it changed.\n")
        asked = []

        def call(broker, path, body, most):
            asked.append((path, json.loads(body)))
            if path == "/v1/plane/index":
                return 200, {"schema": 1, "projects": [{"identifier": "ENG", "items": [], "intake": []}]}
            return 200, {"schema": 1, "results": {"cost_guard": {"status": "ok", "fingerprint": "c" * 64}}}
        with tempfile.TemporaryDirectory() as directory, \
             mock.patch.object(tickets_tick, "_call", call), mock.patch.object(tickets_tick, "_choice_broker", lambda: "http://broker:8080"), \
             mock.patch.object(schedules, "load_all", lambda folder: [tracker, reads, job()]):
            said = tickets_tick.fetch_events(directory)
            with open(os.path.join(directory, tickets_tick.EVENTS_FILE)) as handle:
                data = json.load(handle)
        self.assertEqual(asked, [("/v1/plane/index", {"projects": ["ENG"]}),
                                 ("/v1/admin/fingerprint", {"schema": 1, "queries": ["cost_guard"], "audience": "owners"})])
        self.assertEqual(data["fingerprints"], {"cost-watch": {"cost_guard": "c" * 64}})
        self.assertIn("1 of 1 admin read(s)", said)


if __name__ == "__main__":
    unittest.main()
