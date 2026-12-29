"""The shift doctor's checks for the silent failures of 20-22 Dec 2026: every problem
fixed on 21-22 Dec was found by a person or a builder, not by the doctor. Each now files a ticket on
the coordinator's lane from the next hourly run, shown here on data replayed from those days:

  - the Reviews ledger was "not fetched from the store" on every tick from 20 Dec 16:47 UTC
    (`ledger_left_out`);
  - lab/running was red for 3 days on an evicted pod, and bromigOS main was red on its faces
    publish job from 20 Dec (`red_default`);
  - three repositories went 7 days with no release while 22 cards waited at "publish"
    (`release_stalled`, now on the coordinator's lane, in the control repository);
  - 210 of 322 work runs failed on 21 Dec (`work_failures`).

The records the collector reads are GitHub's own shapes: workflow runs (GET /repos/{o}/{r}/actions/runs:
`path`, `head_branch`, `event`, `status`, `conclusion`, `created_at`, `updated_at`, `html_url`), commit
statuses (GET /repos/{o}/{r}/commits/{sha}/statuses, newest first: `state` success|failure|error|pending,
`context`, `creator.login`, `created_at`), as tests/test_shipping.py and tests/test_doctor_release_stalled.py
use them, and the `Plan cost` ledger's lines as agentlib/plancost.py `ledger_line` writes them."""

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import fake_github  # noqa: F401 (puts scripts/ on the path)
import doctor as collector
from agentlib import doctor, doctorclose, plancost, schedules

# The doctor's hourly run at 21 Dec 2026, 18:20 UTC.
NOW = datetime(2026, 12, 21, 18, 20, tzinfo=timezone.utc)
BOT = "github-actions[bot]"
LAB_SHA = ["%040x" % (0xabc000 + i) for i in range(6)]


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def tick(at, reviews="github", why="not_fetched", run=1, runs="store", accounts="store", others=3):
    """A tick as the collector hands it over (`Collector.ledger_fetches`)."""
    reads = {"runs": {"from": runs, "why_code": ""}, "accounts": {"from": accounts, "why_code": ""}}
    if reviews:
        reads["reviews"] = {"from": reviews, "why_code": why if reviews == "github" else ""}
    store = sum(1 for r in reads.values() if r["from"] == "store") + others
    return {"run": run, "at": iso(at), "reads": reads, "store": store}


def every_tick_since(start, **kw):
    """The ticks every 10 minutes from `start` to NOW, newest first."""
    out, at, run = [], start, 1000
    while at <= NOW:
        out.append(tick(at, run=run, **kw))
        at, run = at + timedelta(minutes=10), run + 1
    return list(reversed(out))[: (doctor.LEDGER_FETCH_HOURS * 6)]


def checked(check, **data):
    return check({"taken_at": iso(NOW), "org": "example", "control_repo": "agents", "lab_repo": "lab-infra", **data})


class LedgerLeftOut(unittest.TestCase):
    def test_reviews_left_out_on_every_tick_since_20_dec_is_a_coordinator_ticket(self):
        found = checked(doctor.check_ledger_left_out, ledger_fetches=every_tick_since(datetime(2026, 12, 20, 16, 47, tzinfo=timezone.utc)))
        self.assertEqual([f.key for f in found], ["ledger_left_out:reviews"])
        one = found[0]
        self.assertEqual((one.check, one.action, one.repo, one.lane), ("ledger_left_out", "ticket", "agents", "coordinator"))
        self.assertEqual(one.facts, {"ledger": "reviews"})
        self.assertIn("not_fetched", one.evidence[0])
        self.assertIn("## Done when", one.ticket_body)

    def test_three_ticks_in_a_row_and_not_two(self):
        three = [tick(NOW - timedelta(minutes=10 * i), run=10 - i) for i in range(3)]
        self.assertEqual(len(checked(doctor.check_ledger_left_out, ledger_fetches=three)), 1)
        self.assertEqual(checked(doctor.check_ledger_left_out, ledger_fetches=three[:2]), [])

    def test_a_tick_from_the_store_between_ends_the_run(self):
        ticks = [tick(NOW), tick(NOW - timedelta(minutes=10)), tick(NOW - timedelta(minutes=20), reviews="store"), tick(NOW - timedelta(minutes=30))]
        self.assertEqual(checked(doctor.check_ledger_left_out, ledger_fetches=ticks), [])

    def test_a_tick_that_did_not_read_it_neither_counts_nor_breaks(self):
        ticks = [tick(NOW), tick(NOW - timedelta(minutes=10), reviews=""), tick(NOW - timedelta(minutes=20)), tick(NOW - timedelta(minutes=30))]
        self.assertEqual(len(checked(doctor.check_ledger_left_out, ledger_fetches=ticks)), 1)

    def test_a_store_that_gave_nothing_is_not_this_check(self):
        # Every ledger from GitHub: the store or the broker is down, which `core_services` reads.
        ticks = [tick(NOW - timedelta(minutes=10 * i), runs="github", accounts="github", others=0) for i in range(4)]
        self.assertEqual(checked(doctor.check_ledger_left_out, ledger_fetches=ticks), [])

    def test_another_fallback_is_not_left_out(self):
        ticks = [tick(NOW - timedelta(minutes=10 * i), why="stale_copy") for i in range(4)]
        self.assertEqual(checked(doctor.check_ledger_left_out, ledger_fetches=ticks), [])

    def test_unread_says_nothing(self):
        self.assertEqual(checked(doctor.check_ledger_left_out, ledger_fetches=None), [])


def run(path, conclusion, created, name=None, event="push", branch="main", run_id=1):
    return {"id": run_id, "name": name or path.rsplit("/", 1)[-1], "path": path, "head_branch": branch, "event": event, "status": "completed",
            "conclusion": conclusion, "created_at": iso(created), "updated_at": iso(created + timedelta(minutes=12)),
            "html_url": f"https://github.com/example/bromigOS/actions/runs/{run_id}"}


class RedDefault(unittest.TestCase):
    def red(self, **more):
        return {"repo": "bromigOS", "branch": "main", "workflow": ".github/workflows/faces.yml", "name": "Publish faces", "since": "2026-12-20T09:12:00Z",
                "runs": 14, "url": "https://github.com/example/bromigOS/actions/runs/77", "at_least": True, "run_id": 77, "failed_at": "2026-12-21T17:00:00Z",
                "again": False, "moved": False, "broken": True, "jobs": ["`publish`, step `Push`"], **more}

    def found(self, *red, **more):
        return checked(doctor.check_red_default, red_default=list(red), lab_red=[], **more)

    def test_bromigos_main_red_on_the_faces_publish_job_since_20_dec(self):
        found = self.found(self.red())
        self.assertEqual([f.key for f in found], ["red_default:bromigOS:.github/workflows/faces.yml"])
        one = found[0]
        self.assertEqual((one.check, one.action, one.repo, one.file_in, one.lane, one.severity), ("red_default", "pr", "agents", "bromigOS", "", "block"))
        self.assertIn("at least 33.1 h", one.evidence[0])
        self.assertIn("Failed: `publish`, step `Push`", one.ticket_body)
        self.assertEqual(one.facts, {"repo": "bromigOS", "workflow": ".github/workflows/faces.yml"})
        self.assertEqual(doctorclose.ci_workflow_file(one.ticket_body), "", "nobody knows yet that the repair is in the workflow's file, which no ghost may write")
        self.assertNotIn(".github/", one.ticket_body)

    def test_one_failure_is_run_again_before_it_costs_a_ghost(self):
        def since(hours):
            return iso(NOW - timedelta(hours=hours))
        for what, entry, action in (
                ("an hour or less: nothing yet", dict(runs=1, since=since(1)), None),
                ("then its failed jobs run again", dict(runs=1, since=since(1.5)), "rerun"),
                ("it failed again, but two hours are not over", dict(runs=1, since=since(1.5), again=True), None),
                ("it failed again", dict(runs=1, since=since(3), again=True), "pr"),
                ("a second push failed as well", dict(runs=2, since=since(3)), "pr"),
                ("nothing could run it again", dict(runs=1, since=since(6)), "pr"),
                ("the lab forge runs none again", dict(runs=1, since=since(3), moved=True), "pr"),
                ("its machine died", dict(runs=3, since=since(3), broken=False), "rerun"),
                ("its machine died again", dict(runs=3, since=since(30), broken=False, again=True), "none"),
                ("no machine for two days", dict(runs=3, since=since(49), broken=False, again=True), "pr"),
                ("its jobs were not read", dict(runs=3, since=since(30), broken=None), "none"),
                ("nor for two days", dict(runs=3, since=since(49), broken=None), "pr")):
            with self.subTest(what):
                found = self.found(self.red(**entry))
                self.assertEqual([f.action for f in found], [action] if action else [])
                if action == "rerun":
                    self.assertEqual((found[0].rerun, found[0].ticket_body), ({"repo": "bromigOS", "run_id": 77}, ""))
        many = self.found(*(self.red(workflow=f".github/workflows/{n}.yml", runs=1, since=since(1.5), run_id=n + 1) for n in range(doctor.MAX_RERUNS + 2)))
        self.assertEqual(len(many), doctor.MAX_RERUNS, "the others in the next run")

    def test_one_red_workflow_one_ticket(self):
        """agents' public-sync and bromigOS's packages were each a ticket of `unpublished` and one of `red_default`."""
        path = ".github/workflows/faces.yml"
        late = {"repo": "bromigOS", "workflow": "Publish faces", "path": path, "branch": "main", "run_id": 77, "head_sha": "a" * 40, "conclusion": "failure",
                "updated_at": "2026-12-21T17:10:00Z", "url": "https://github.com/example/bromigOS/actions/runs/77"}
        self.assertEqual([(f.key, f.action) for f in checked(doctor.check_unpublished, unpublished=[late], red_default=[self.red()])], [(f"publish-red:bromigOS:{path}", "none")])
        self.assertEqual([(f.key, f.action) for f in checked(doctor.check_unpublished, unpublished=[late], red_default=[])], [(f"unpublished:bromigOS:{path}", "ticket")])
        self.assertEqual([f.action for f in checked(doctor.check_unpublished, unpublished=[late], red_default=None)], ["ticket"], "red_default was not read: this one files")

    def test_its_ticket_stays_until_a_run_passes(self):
        """A workflow that runs once a week is out of the window after a day, and one tried again is in no list for an hour."""
        key = "red_default:bromigOS:.github/workflows/faces.yml"
        for action in ("pr", "rerun"):
            held = {"check": "red_default", "action": action, "ticket": "tracker:finding/0123456789abcdef/20261221", "last_seen": iso(NOW - timedelta(hours=3))}
            for green, passes in (([], 0), ([key], 1)):
                with self.subTest(action=action, green=green):
                    state = {"findings": {}}
                    doctor.track_clearing({"findings": {key: held}}, state, [], {"red_default"}, NOW, {"default_green": green})
                    self.assertEqual(state["clearing"][key]["passes"], passes)

    def test_lab_running_red_on_an_evicted_pod_for_three_days(self):
        lab = [{"context": "lab/running/brodec-vector", "state": "failure", "description": "vector: 0 of 1 ready: pod evicted (The node was low on resource: memory)",
                "sha": LAB_SHA[0], "since": "2026-12-18T17:40:00Z", "at_least": False}]
        found = checked(doctor.check_red_default, red_default=[], lab_red=lab)
        self.assertEqual([f.key for f in found], ["lab_red:lab/running/brodec-vector"])
        self.assertEqual((found[0].repo, found[0].file_in, found[0].lane, found[0].action), ("agents", "lab-infra", "", "ticket"))
        self.assertTrue(doctor.needs_lab(found[0]), "whoever works on it reads the lab")
        self.assertFalse(doctor.public_safe(found[0]))
        self.assertTrue(doctor.public_safe(self.found(self.red())[0]))
        self.assertIn("evicted", found[0].evidence[0])
        self.assertIn("72.7 h", found[0].evidence[0])

    def test_two_hours_or_less_is_no_ticket(self):
        red = [{"repo": "bromigOS", "workflow": ".github/workflows/faces.yml", "since": iso(NOW - timedelta(hours=2)), "runs": 2}]
        lab = [{"context": "lab/running", "state": "error", "sha": LAB_SHA[0], "since": iso(NOW - timedelta(minutes=90))}]
        self.assertEqual(checked(doctor.check_red_default, red_default=red, lab_red=lab), [])


class ReleaseStalledLane(unittest.TestCase):
    def test_seven_days_without_a_release_is_on_the_coordinators_lane_in_the_control_repository(self):
        item = {"repo": "bromigOS", "tag": "v0.1.10-rc1", "published_at": "2026-12-14T22:41:00Z", "prerelease": True, "waiting": 20,
                "status": "No candidate, Monday: the release PR #730 is still open.", "status_url": "https://github.com/example/bromigOS/issues/9",
                "workflow_state": "active", "last_run_at": "2026-12-21T15:00:00Z", "release_pulls": []}
        found = checked(doctor.check_release_stalled, release_schedule=[item])
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0].repo, found[0].lane, found[0].kind), ("agents", "coordinator", "ops"))
        self.assertEqual(found[0].facts, {"repo": "bromigOS", "tag": "v0.1.10-rc1"})
        self.assertIn("bromigOS", found[0].ticket_body)
        self.assertIn("release_stalled", doctor.CONTROL_REPO_CHECKS)


def work(run_id, conclusion, ended):
    return {"run": run_id, "repo": "brodec", "issue": 600 + run_id % 7, "conclusion": conclusion, "ended": iso(ended)}


class WorkFailures(unittest.TestCase):
    def test_21_dec_share_is_a_coordinator_ticket(self):
        # 210 of 322 failed over the day; an hour of it: 9 of 14 failed, one cancelled.
        runs = [work(i, "failure" if i < 9 else "success", NOW - timedelta(minutes=4 * i)) for i in range(14)] + [work(99, "cancelled", NOW)]
        found = checked(doctor.check_work_failures, work_runs_ended=runs)
        self.assertEqual(len(found), 1)
        one = found[0]
        self.assertEqual((one.key, one.action, one.repo, one.lane), ("work_failures", "ticket", "agents", "coordinator"))
        self.assertIn("9 of the 14", one.evidence[0])
        self.assertEqual(one.facts, {"day": "2026-12-21"}, "one ticket a day")

    def test_thirty_percent_or_fewer_runs_is_none(self):
        runs = [work(i, "failure" if i < 3 else "success", NOW) for i in range(10)]
        self.assertEqual(checked(doctor.check_work_failures, work_runs_ended=runs), [])
        runs = [work(i, "failure" if i < 4 else "success", NOW) for i in range(10)]
        self.assertEqual(len(checked(doctor.check_work_failures, work_runs_ended=runs)), 1)
        self.assertEqual(checked(doctor.check_work_failures, work_runs_ended=[work(i, "failure", NOW) for i in range(9)]), [], "fewer than 10")


with open(fake_github.os.path.join(fake_github.os.path.dirname(fake_github.os.path.abspath(__file__)), "..", "docs", "shift-doctor.md"), encoding="utf-8") as _file:
    DOCS = _file.read()


# A job in three parts, and one that is whole.
PART, WHOLE = "Engine / Engine — integration tests (Tuwunel)", "macOS / Unit tests (Node 22, 24) and installer on macOS"


class OnItsSchedule(unittest.TestCase):
    """Two workflows as they stood at the end of December 2026 (their runs and the jobs of them that matter, from GitHub's own lists).

    brodec's `CI` runs its engine on the schedule and on a change to it. The schedule failed three nights running, in two tests of one job
    cut in three, while every push to main passed without that job. ghost's `macOS` runs the same job on both. A commit
    broke it on the evening of 24 December, the schedule failed on that commit, and the next push repaired it."""
    CI, MAC = ".github/workflows/ci.yml", ".github/workflows/macos.yml"
    BRODEC = [("schedule", 51123865188, "2026-12-22T17:31:22Z", "success", {}), ("schedule", 51391493191, "2026-12-23T17:13:40Z", "failure", {f"{PART} 2/3": 0, f"{PART} 1/3": 1, "CI ok": 0}),
              ("schedule", 51632269372, "2026-12-24T17:14:09Z", "failure", {f"{PART} 1/3": 0, f"{PART} 2/3": 1, "Engine / Engine — fmt, clippy": 0, "CI ok": 0}),
              ("push", 51818380368, "2026-12-25T16:59:39Z", "success", {"Engine": None, "CI ok": 1}), ("schedule", 51820124745, "2026-12-25T17:13:27Z", "failure", {f"{PART} 1/3": 0, f"{PART} 2/3": 1, "CI ok": 0}),
              *(("push", number, at, "success", {"Engine": None, "CI ok": 1}) for number, at in (
                  (51826078073, "2026-12-25T18:02:27Z"), (51833476795, "2026-12-25T19:03:16Z"), (51833715577, "2026-12-25T19:05:13Z"), (51844596947, "2026-12-25T20:36:55Z"),
                  (51846154894, "2026-12-25T20:50:21Z"), (51847461404, "2026-12-25T21:01:46Z"), (51873461408, "2026-12-26T00:51:11Z"), (51878554476, "2026-12-26T01:37:31Z")))]
    GHOST = [("schedule", 51391649038, "2026-12-23T17:14:24Z", "success", {}), ("schedule", 51632399123, "2026-12-24T17:14:58Z", "cancelled", {}), ("push", 51669944108, "2026-12-24T21:27:03Z", "success", {WHOLE: 1}),
             ("push", 51686779862, "2026-12-24T23:31:25Z", "failure", {WHOLE: 0}), ("schedule", 51820185592, "2026-12-25T17:13:56Z", "failure", {WHOLE: 0}),
             *(("push", number, at, "success", {WHOLE: 1}) for number, at in ((51853990997, "2026-12-25T21:58:02Z"), (51856147123, "2026-12-25T22:16:24Z"), (51857876893, "2026-12-25T22:31:37Z"),
                                                                             (51858918832, "2026-12-25T22:40:47Z"), (51860945189, "2026-12-25T22:59:09Z"), (51863351652, "2026-12-25T23:20:05Z")))]

    def asked(self, path, history, at, first_on_schedule=True, state="active", file="on:\n  push:\n  schedule:\n    - cron: '17 10 * * *'\n"):
        """What the collector and the check say at `at`, with a client that answers as GitHub does (GET .../actions/workflows/{id}/runs, .../runs/{id}/jobs)."""
        now = doctor.parse_time(at)
        runs = [{**run(path, end, doctor.parse_time(made), event=event, run_id=number), "workflow_id": 7} for event, number, made, end, _jobs in history if made <= at]
        ends = {None: "skipped", 0: "failure", 1: "success"}
        jobs = {number: [{"name": name, "conclusion": ends[ok], "steps": [{"name": "Run it", "conclusion": ends[ok]}]} for name, ok in names.items()]
                for _event, number, _made, _end, names in history}
        self.calls = []

        def get(url, **query):
            self.calls.append((url, query.get("event")))
            if not url.endswith("/runs"):
                return {"state": state}
            found = [r for r in runs if r["event"] == query["event"] and r["conclusion"] == query.get("status", r["conclusion"]) and r["created_at"] >= query.get("created", ">=")[2:]]
            return {"workflow_runs": sorted(found, key=lambda r: r["created_at"], reverse=True)[:query["per_page"]]}

        def run_jobs(repo, one, what="", max_pages=2):
            self.calls.append(f"jobs of {one['id']}")
            return jobs[one["id"]]
        client = SimpleNamespace(get=get, file_text=lambda org, name, path, ref: (file, ""))
        failed = [r for r in runs if r["event"] == "schedule" and r["conclusion"] == "failure"]
        snap = SimpleNamespace(repos=[{"name": "app", "default_branch": "main"}], org="example", now=now, gh=client, timed={}, timed_failures={"app": {7: failed[-1]}} if failed else {},
                               window_runs=lambda name: [r for r in runs if doctor.parse_time(r["created_at"]) >= now - timedelta(hours=24)], there=lambda repo, client=None: False,
                               at_copy=lambda repo, one=None: False, side=lambda repo, one=None: client, attempt=lambda what, fetch, default=None: fetch(), run_jobs=run_jobs)
        for name in ("red_jobs", "failed_names", "mended", "scheduled_runs"):
            setattr(snap, name, getattr(collector.Collector, name).__get__(snap))
        red = collector.Collector.red_default(snap)
        return doctor.check_red_default({"taken_at": at, "control_repo": "agents", "red_default": red}), snap.default_green

    def test_brodecs_nightly_engine_run_red_while_every_push_passes(self):
        (one,), green = self.asked(self.CI, self.BRODEC, "2026-12-26T02:20:00Z")
        self.assertEqual((one.key, one.action, one.file_in), (f"red_default:app:{self.CI}:schedule", "pr", "app"))
        self.assertEqual(one.ticket_title, "Make app's default branch green again: ci.yml fails on its schedule")
        self.assertIn("on its schedule since 2026-12-23T17:25:40Z, 56.9 h (3 runs); [the newest, run 51820124745]", one.evidence[0])
        self.assertIn("8 push(es) passed since and are no repair", " ".join(one.evidence))
        self.assertEqual(green, [f"red_default:app:{self.CI}"], "its pushes pass, which closes no ticket of the schedule's")

    def test_a_push_that_ran_what_failed_and_passed_is_the_repair(self):
        # The job cut in three: a push with the whole of it, each part green.
        good = {f"{PART} {n}/3": 1 for n in (1, 2, 3)}
        once = [r for r in self.BRODEC if r[1] not in (51391493191, 51632269372)]
        def later(jobs): return ("push", 9, "2026-12-26T02:00:00Z", "success", jobs)      # noqa: E704
        at = "2026-12-26T02:20:00Z"
        self.assertEqual(self.asked(self.CI, [*once, later({**good, "CI ok": 1})], at)[0], [])
        self.assertIn(f"red_default:app:{self.CI}:schedule", self.asked(self.CI, [*once, later({**good, "CI ok": 1})], at)[1])
        self.assertEqual(len(self.asked(self.CI, [*once, later({**good, f"{PART} 2/3": 0, "CI ok": 1})], at)[0]), 1, "a test moves between the parts: one of them red is no repair")

    def test_a_job_that_fails_only_on_the_schedule_is_no_pushs_to_repair(self):
        between = ("push", 8, "2026-12-24T20:00:00Z", "success", {WHOLE: 1})
        twice = [("schedule", 7, "2026-12-23T17:00:00Z", "failure", {WHOLE: 0}), between, ("schedule", 9, "2026-12-24T22:00:00Z", "failure", {WHOLE: 0}),
                 ("push", 10, "2026-12-25T01:00:00Z", "success", {WHOLE: 1})]
        (one,), _green = self.asked(self.MAC, twice, "2026-12-25T02:00:00Z")
        self.assertEqual(one.facts, {"repo": "app", "workflow": self.MAC, "timed": True})
        self.assertEqual(self.asked(self.MAC, [r for r in twice if r is not between], "2026-12-25T02:00:00Z")[0], [], "nothing shows that it differs: repaired")

    def test_ghosts_mac_run_red_on_both_is_one_ticket_until_the_push_that_repaired_it(self):
        for at in ("2026-12-25T18:50:00Z", "2026-12-25T21:20:00Z"):
            (one,), _green = self.asked(self.MAC, self.GHOST, at)
            self.assertEqual((one.key, one.action), (f"red_default:app:{self.MAC}", "pr"), "the push failed first, and tells it")
        found, green = self.asked(self.MAC, self.GHOST, "2026-12-25T22:20:00Z")
        self.assertEqual((found, sorted(green)), ([], [f"red_default:app:{self.MAC}", f"red_default:app:{self.MAC}:schedule"]))

    def test_a_schedule_that_is_gone_or_off_counts_no_more(self):
        for more in ({"state": "disabled_manually"}, {"file": "on:\n  push:\n"}):
            self.assertEqual(self.asked(self.CI, self.BRODEC, "2026-12-26T02:20:00Z", **more)[0], [])

    def test_what_it_asks_for(self):
        self.asked(self.CI, self.BRODEC[:1], "2026-12-23T02:20:00Z")
        self.assertEqual(self.calls, [], "nothing failed on a schedule")
        self.asked(self.CI, [*self.BRODEC[:3], ("schedule", 5, "2026-12-25T17:13:27Z", "success", {})], "2026-12-26T02:20:00Z")
        self.assertEqual(len(self.calls), 1, "its newest scheduled run passed")
        self.asked(self.CI, self.BRODEC, "2026-12-26T02:20:00Z")
        self.assertEqual(len(set(self.calls)), 3 + 1 + 1 + 8, "its schedule, its state, a pass by hand; its pushes; the jobs of the red run and of 8 pushes")


class Registered(unittest.TestCase):
    def test_listed_wherever_checks_are(self):
        for name in ("ledger_left_out", "red_default", "work_failures"):
            self.assertIn(name, dict(doctor.CHECKS))
            self.assertIn(name, schedules.DOCTOR_CHECKS)
            self.assertIn(name, doctor.CONTROL_REPO_CHECKS)
            self.assertIn(f"`{name}`", DOCS)

    def test_unread_data_is_no_answer(self):
        ran = doctor.checks_that_ran({"taken_at": iso(NOW)}, None, [])
        for name in ("ledger_left_out", "red_default", "work_failures"):
            self.assertNotIn(name, ran)


class Collecting(unittest.TestCase):
    def plan_line(self, at, reviews, run):
        cost = plancost.snapshot("ok", 30.0, 100, 10, 5.0, {}, run=run, at=at)
        cost = plancost.with_ledgers(cost, {"runs": {"source": "store", "lines": 10}, "accounts": {"source": "store", "lines": 3},
                                            "reviews": {"source": reviews, "lines": 900, **({"why_code": "not_fetched", "why": "x"} if reviews == "github" else {})},
                                            "tracker": {"source": "store", "lines": 4}})
        return {"user": {"login": BOT}, "body": plancost.ledger_line(cost)}

    def test_ledger_fetches_from_the_plan_cost_lines(self):
        comments = [self.plan_line(NOW - timedelta(minutes=10 * i), "github" if i < 3 else "store", 50 - i) for i in range(5)]
        comments.append(self.plan_line(NOW - timedelta(hours=9), "github", 1))       # older than the window
        snap = SimpleNamespace(control_repo="agents", now=NOW, attempt=lambda what, fetch, default=None: fetch(),
                               ledger=lambda title, since, months=2: comments if title == plancost.PLAN_COST_TITLE else [])
        ticks = collector.Collector.ledger_fetches(snap)
        self.assertEqual([t["run"] for t in ticks], [50, 49, 48, 47, 46], "newest first, the window only")
        self.assertEqual(ticks[0]["reads"]["reviews"], {"from": "github", "why_code": "not_fetched"})
        self.assertEqual(ticks[0]["store"], 3, "runs, accounts and one other ledger")
        self.assertEqual(len(doctor.check_ledger_left_out({"taken_at": iso(NOW), "control_repo": "agents", "ledger_fetches": ticks})), 1)

    def test_red_default_from_the_window_runs(self):
        start = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc)
        faces = ".github/workflows/faces.yml"
        runs = [run(faces, "success", start - timedelta(hours=3), run_id=1),
                *[run(faces, "failure", start + timedelta(hours=2 * i), run_id=10 + i) for i in range(5)],
                run(faces, "cancelled", NOW - timedelta(minutes=30), run_id=30),
                run(".github/workflows/ci.yml", "failure", start, run_id=40), run(".github/workflows/ci.yml", "success", start + timedelta(hours=1), run_id=41),
                run(".github/workflows/nightly.yml", "failure", start, event="schedule", run_id=50),
                run(".github/workflows/pr.yml", "failure", start, branch="fix-x", run_id=60),
                run(".github/workflows/work.yml", "failure", start, event="workflow_dispatch", run_id=70)]
        snap = self.snap(runs)
        red = {r["workflow"]: r for r in collector.Collector.red_default(snap)}
        self.assertEqual(snap.default_green, ["red_default:bromigOS:.github/workflows/ci.yml"])
        self.assertEqual(sorted(red), [faces, ".github/workflows/nightly.yml"])
        self.assertEqual((red[faces]["since"], red[faces]["runs"], red[faces]["at_least"]), ("2026-12-20T09:12:00Z", 5, False))
        self.assertEqual(red[faces]["url"], "https://github.com/example/bromigOS/actions/runs/14")
        self.assertTrue(red[".github/workflows/nightly.yml"]["at_least"], "nothing before it in the window")
        found = doctor.check_red_default({"taken_at": iso(NOW), "control_repo": "agents", "red_default": list(red.values()), "lab_red": []})
        self.assertEqual([f.action for f in found], ["pr", "pr"], "one failure that stood for over a day was run again or cannot be")

    def snap(self, runs, timed=(), jobs=(), moved=False):
        """The collector as far as `red_default` needs it. Jobs in GitHub's shape (GET /repos/{o}/{r}/actions/runs/{id}/jobs)."""
        snap = SimpleNamespace(repos=[{"name": "bromigOS", "default_branch": "main"}], now=NOW, timed={"bromigOS": list(timed)}, window_runs=lambda name: list(runs),
                               there=lambda repo, client=None: moved, side=lambda repo, run=None: None, at_copy=lambda repo, run=None: False, scheduled_runs=lambda name, default: ([], set()), mended=lambda *a: (False, 0),
                               run_jobs=lambda repo, run, what="", max_pages=2: list(jobs) or [{"name": "publish", "conclusion": "failure", "steps": [
                                   {"name": "Set up job", "conclusion": "success"}, {"name": "Push", "conclusion": "failure"}]}])
        for name in ("red_jobs", "failed_names"):
            setattr(snap, name, getattr(collector.Collector, name).__get__(snap))
        return snap

    def test_whether_the_code_failed_it_or_its_machine(self):
        failed = run(".github/workflows/ci.yml", "failure", NOW - timedelta(hours=4))
        lost = {"name": "build (macOS)", "conclusion": "failure", "steps": []}                       # "The job was not acquired by Runner of type hosted"
        died = {"name": "test", "conclusion": "cancelled", "steps": [{"name": "Test", "conclusion": "cancelled"}]}
        broke = {"name": "lint", "conclusion": "failure", "steps": [{"name": "Lint", "conclusion": "failure"}]}
        good = {"name": "docs", "conclusion": "success", "steps": []}
        for jobs, moved, broken, said in (([lost, good], False, False, ["`build (macOS)`: none of its steps failed, so its machine did"]),
                                          ([died, lost], False, False, ["`test`: none of its steps failed, so its machine did", "`build (macOS)`: none of its steps failed, so its machine did"]),
                                          ([lost, broke], False, True, ["`lint`, step `Lint`"]), ([lost], True, True, ["`build (macOS)`"]), ([good], False, None, [])):
            with self.subTest(jobs=[job["name"] for job in jobs], moved=moved):
                (red,) = collector.Collector.red_default(self.snap([failed], jobs=jobs, moved=moved))
                self.assertEqual((red["broken"], red["jobs"], red["moved"]), (broken, said, moved))
        young = run(".github/workflows/ci.yml", "failure", NOW - timedelta(minutes=30))
        (red,) = collector.Collector.red_default(self.snap([young]))
        self.assertEqual((red["broken"], red["jobs"]), (None, []), "its jobs are not asked for yet")

    def test_a_run_started_again_and_a_run_by_hand(self):
        path, start = ".github/workflows/iso.yml", NOW - timedelta(hours=5)
        twice = {**run(path, "failure", start, run_id=2), "run_attempt": 2, "updated_at": iso(NOW - timedelta(minutes=20))}
        (red,) = collector.Collector.red_default(self.snap([twice]))
        self.assertEqual((red["since"], red["again"]), (iso(start), True), "red since it first ran, not since it was tried again")
        snap = self.snap([{**twice, "status": "in_progress", "conclusion": None}, run(path, "success", start - timedelta(hours=3), run_id=1)])
        self.assertEqual((collector.Collector.red_default(snap), snap.default_green), ([], []), "neither red nor green while it is tried again")
        by_hand = run(path, "success", start + timedelta(hours=1), event="workflow_dispatch", run_id=3)
        self.assertEqual(collector.Collector.red_default(self.snap([twice, by_hand])), [])
        nightly = run(path, "failure", start, event="schedule", run_id=4)
        self.assertEqual(collector.Collector.red_default(self.snap([nightly, by_hand])), [], "nor on the schedule")

    def test_a_weekly_publish_stays_red_until_its_next_run(self):
        weekly = run(".github/workflows/iso.yml", "failure", NOW - timedelta(days=3), event="schedule", run_id=5)
        (red,) = collector.Collector.red_default(self.snap([], timed=[weekly]))
        self.assertEqual((red["run_id"], red["failed_at"], red["timed"]), (5, weekly["created_at"], True))

    def test_lab_red_from_the_lab_commit_statuses(self):
        def status(context, state, at, login=BOT):
            return {"context": context, "state": state, "description": f"{context}: {state}", "creator": {"login": login}, "created_at": at}
        statuses = {
            LAB_SHA[0]: [status("lab/running/brodec-vector", "failure", "2026-12-21T18:00:00Z"), status("lab/running/app-api", "success", "2026-12-21T17:59:00Z"),
                         status("lab/running/forged", "failure", "2026-12-18T00:00:00Z", login="mallory"), status("validate", "failure", "2026-12-18T00:00:00Z")],
            LAB_SHA[1]: [status("lab/running/brodec-vector", "pending", "2026-12-20T12:00:00Z"), status("lab/running/brodec-vector", "error", "2026-12-19T12:00:00Z")],
            LAB_SHA[2]: [status("lab/running/brodec-vector", "failure", "2026-12-18T17:40:00Z"), status("lab/running/app-api", "failure", "2026-12-18T10:00:00Z")],
            LAB_SHA[3]: [status("lab/running/brodec-vector", "success", "2026-12-18T09:00:00Z")],
            LAB_SHA[4]: [status("lab/running/brodec-vector", "failure", "2026-12-17T09:00:00Z")],
        }
        asked = []

        def get(path, **query):                       # GET /repos/{o}/{r}/commits, GitHub's list of a branch's commits
            asked.append((path, query))
            if path != "repos/example/lab-infra/commits":
                raise AssertionError(path)
            return [{"sha": sha} for sha in LAB_SHA[:5]]

        def paginate(path, params=None, key=None, max_pages=50):  # GET /repos/{o}/{r}/commits/{sha}/statuses, newest first
            asked.append((path, max_pages))
            return statuses.get(path.split("/")[-2], [])
        snap = SimpleNamespace(lab_repo="lab-infra", org="example", now=NOW, gh=SimpleNamespace(get=get, paginate=paginate), there=lambda repo: False,
                               repos=[{"name": "lab-infra", "default_branch": "master"}], attempt=lambda what, fetch, default=None: fetch())
        red = collector.Collector.lab_red(snap)
        self.assertEqual(asked[0], ("repos/example/lab-infra/commits", {"sha": "master", "since": "2026-12-17T18:20:00Z", "per_page": collector.LAB_RED_COMMITS}))
        self.assertEqual(asked[1], (f"repos/example/lab-infra/commits/{LAB_SHA[0]}/statuses", 1))
        self.assertEqual([(r["context"], r["since"], r["at_least"], r["sha"]) for r in red],
                         [("lab/running/brodec-vector", "2026-12-18T17:40:00Z", False, LAB_SHA[0])],
                         "red since the oldest red word after its last success; a green one, another job's and a forged one are not")
        # On the lab forge, its client's own reads (agentlib/forgeread.py `commits_since`, forgechecks.py `commit_statuses`).
        forge = SimpleNamespace(commits_since=lambda org, repo, since, most: [{"sha": sha} for sha in LAB_SHA[:5]],
                                commit_statuses=lambda org, repo, sha: statuses.get(sha, []))
        there = SimpleNamespace(**{**vars(snap), "gh": forge, "there": lambda repo: True})
        self.assertEqual(collector.Collector.lab_red(there), red)
        # There a job's own token may write any name, so only the account broker's word counts, whatever login it reads as.
        for by_engine, count in ((True, 1), (False, 0)):
            word = {**status("lab/running/brodec-vector", "failure", "2026-12-21T18:00:00Z"), "by_engine": by_engine}
            forge.commit_statuses = lambda org, repo, sha, word=word: [word] if sha == LAB_SHA[0] else []
            self.assertEqual(len(collector.Collector.lab_red(there)), count, by_engine)
        found = doctor.check_red_default({"taken_at": iso(NOW), "control_repo": "agents", "lab_repo": "lab-infra", "red_default": [], "lab_red": red})
        self.assertEqual([f.key for f in found], ["lab_red:lab/running/brodec-vector"])

    def test_work_runs_ended_in_the_last_hour(self):
        def wrun(run_id, title, conclusion, ended, status="completed"):
            return {"id": run_id, "display_title": title, "status": status, "conclusion": conclusion, "updated_at": iso(ended)}
        runs = [wrun(1, "work brodec#601 new a1", "failure", NOW - timedelta(minutes=5)), wrun(2, "work control#5 fix a2", "success", NOW - timedelta(minutes=59)),
                wrun(3, "work brodec#602 new a1", "failure", NOW - timedelta(minutes=61)), wrun(4, "review control#5 " + "a" * 40, "failure", NOW),
                wrun(5, "work brodec#603 new a3", None, NOW, status="in_progress")]
        snap = SimpleNamespace(control_repo="agents", now=NOW, window_runs=lambda name: runs if name == "agents" else [])
        self.assertEqual(collector.Collector.work_runs_ended(snap),
                         [{"run": 1, "repo": "brodec", "issue": 601, "conclusion": "failure", "ended": iso(NOW - timedelta(minutes=5))},
                          {"run": 2, "repo": "agents", "issue": 5, "conclusion": "success", "ended": iso(NOW - timedelta(minutes=59))}])


if __name__ == "__main__":
    unittest.main()
