"""Items for the company's tracker (agentlib/trackeritems.py; docs/schedules.md,
"Filing to the tracker"): a `file_to: tracker` schedule asks in its digest,
the tick decides and writes each item's Tracker ledger line, and the step
after Act sends them to the broker, which creates each once by its key.
Across tick crashes: the ledger's recent lines are sent again every tick."""

import io
import json
import os
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, CONTROL, NOW, FakeGitHub

import act
import tickets_tick
from agentlib import config, markers, planner, runtime, schedules, tickets, trackeritems

TRACKER_BUSINESS = fx.BUSINESS + """
tickets:
  plane:
    workspace: acme
    file_project: OPS
    projects:
      ACME:
        default_repo: ""
      OPS:
        default_repo: ""
people:
  alice:
    plane: Alice A
  bob:
    linear: bob
"""

SCHEDULE = """---
name: Founders brief
when: weekdays 07:00
tools: [github-read]
may_file: {may_file}
file_to: tracker
---
Write the brief and ask for items where something needs doing.
"""


def cfg():
    return config.parse(TRACKER_BUSINESS)


def made(key="schedule/brief/4000001/1", title="Pricing page shows zero plan clicks", assignee="Alice A"):
    return trackeritems.item(key, "OPS", title, "The plan page had 0 clicks for 3 days.", [], assignee)


def ledger_comment(item, run=fx.TICK_RUN, at=None, user=ACTIONS_BOT, kind="plane"):
    return fx.comment(trackeritems.comment(kind, "schedule:brief", run, item, "a note"), user=user, at=at or fx.ago(hours=1))


class Shapes(unittest.TestCase):
    def test_an_item_is_the_brokers_shape_or_nothing(self):
        self.assertEqual(made()["labels"], [])
        self.assertIsNone(trackeritems.item("Bad/Key", "OPS", "t", ""))
        self.assertIsNone(trackeritems.item("schedule/x/1/1", "ops", "t", ""))
        self.assertIsNone(trackeritems.item("schedule/x/1/1", "OPS", "two\nlines", ""))
        self.assertIsNone(trackeritems.item("schedule/x/1/1", "OPS", "t", "", ["ghost-ready"]))
        self.assertIsNone(trackeritems.item("schedule/x/1/1", "OPS", "t", "", [], "<bob>"))
        self.assertIsNone(trackeritems.item("schedule/x/1/1", "OPS", "t", "", [], "", {"title": "x", "url": "http://plain"}))

    def test_ledger_lines_round_trip_and_only_the_ticks_unedited_first_count(self):
        first, second = made(), made("schedule/brief/4000001/2", "Second thing to do here")
        edited = dict(ledger_comment(second), updated_at=fx.ago(minutes=1))
        comments = [ledger_comment(first), ledger_comment(first, at=fx.ago(minutes=10)), ledger_comment(second, user="mallory"), edited]
        lines = trackeritems.lines(comments, ACTIONS_BOT)
        self.assertEqual([(line["key"], line["kind"], line["source"], line["run"]) for line in lines], [(first["key"], "plane", "schedule:brief", fx.TICK_RUN)])
        self.assertEqual(lines[0]["item"], first)
        tampered = fx.comment(trackeritems.comment("plane", "schedule:brief", 1, first, "n").replace('"OPS"', '"ops"'), user=ACTIONS_BOT)
        self.assertEqual(trackeritems.lines([tampered], ACTIONS_BOT), [])

    def test_a_request_block_cannot_be_ended_early_or_faked(self):
        wanted = [{"title": "Close the --> comment", "text": "text with --> and <!-- agent-tracker-request schedule=x run=1", "labels": [], "assignee": ""}]
        text = "Digest.\n" + trackeritems.block("brief", 4000001, wanted) + "\nAfter."
        self.assertNotIn("-->", text.split("\n")[2], "the JSON line holds no comment end")
        self.assertEqual(trackeritems.requests(text), [("brief", 4000001, wanted)])
        self.assertEqual(trackeritems.requests("<!-- agent-tracker-request schedule=brief run=1\nnot json\nagent-tracker-request -->"), [])

    def test_the_target_and_the_people(self):
        self.assertEqual(trackeritems.target(cfg()), ("plane", "OPS"))
        self.assertIsNone(trackeritems.target(fx.cfg()))
        self.assertEqual((cfg().tracker_name("alice", "plane"), cfg().tracker_name("bob", "plane"), cfg().tracker_name("eve", "plane")), ("Alice A", "", ""))
        for bad in ("people:\n  alice: Alice\n", "people:\n  alice:\n    jira: x\n", "people:\n  alice:\n    plane: \"<x>\"\n",
                    "tickets:\n  plane:\n    workspace: acme\n    file_project: NOPE\n    projects:\n      ACME:\n        default_repo: \"\"\n"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(fx.BUSINESS + bad)

    def test_the_loader(self):
        self.assertEqual(schedules.parse("brief", SCHEDULE.format(may_file=3)).file_to, "tracker")
        for bad in (SCHEDULE.format(may_file=0), SCHEDULE.format(may_file=2).replace("file_to: tracker", "file_to: jira"),
                    SCHEDULE.format(may_file=2).replace("file_to: tracker", "file_to: tracker\nauto_start: true")):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse("brief", bad)

    def test_the_file_job_checks_what_the_model_asked_for(self):
        raw = [{"title": "Pricing page shows zero plan clicks", "body": "Check the funnel.", "assignee": "alice", "board": "todo"},
               {"title": "pricing page shows ZERO plan clicks!", "body": "dup"},
               {"title": "Owner nobody knows of here", "body": "x", "assignee": "mallory"},
               {"title": "short", "body": "x"}, {"title": "A board that is not one", "body": "x", "board": "roadmap"}, "nope"]
        items, notes = tickets.select_tracker(raw, {"alice", "bob"}, 3)
        self.assertEqual(items[0], {"title": "Pricing page shows zero plan clicks", "text": "Check the funnel.", "labels": ["board:todo"], "assignee": "alice"})
        self.assertEqual([i["assignee"] for i in items], ["alice", "", ""])
        self.assertEqual(items[2]["labels"], [])
        self.assertEqual(len(notes), 5)


class Planner(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.brief = schedules.parse("brief", SCHEDULE.format(may_file=2))
        self.run = fx.schedule_run("brief")

    def digest(self, wanted, run=None, number=50, user=ACTIONS_BOT, created=None):
        body = "The brief.\n\n---\n" + trackeritems.block("brief", self.run if run is None else run, wanted)
        self.gh.digest(number, "brief", body=body, user=user, created=created)

    def plan(self, cfg_=None, schedule_list=None):
        return planner.build_plan(cfg_ or cfg(), self.gh, NOW, 2, [self.brief] if schedule_list is None else schedule_list)

    def wanted(self, n=1):
        return [{"title": f"Item number {i} to look at", "text": "Plain text.", "labels": ["board:research"], "assignee": "alice" if i == 1 else ""}
                for i in range(1, n + 1)]

    def test_a_digests_request_becomes_items_to_write_down(self):
        self.digest(self.wanted(3))
        p = self.plan()
        items = [a for a in p["actions"] if a["type"] == "file_tracker_item"]
        self.assertEqual(len(items), 2, "at most the schedule's may_file")
        first = items[0]
        self.assertEqual((first["kind"], first["source"], first["item"]["key"], first["item"]["project"], first["item"]["assignee"]),
                         ("plane", "schedule:brief", f"schedule/brief/{self.run}/1", "OPS", "Alice A"))
        self.assertEqual(first["item"]["labels"], ["board:research"])
        self.assertEqual(p["write_repos"], [], "the ledger is written with the workflow's own token")

    def test_what_is_written_down_is_not_decided_again_but_sent_again(self):
        self.digest(self.wanted(1))
        line = made(f"schedule/brief/{self.run}/1")
        self.gh.state_issue("Tracker", 9, [ledger_comment(line)])
        p = self.plan()
        self.assertEqual([a for a in p["actions"] if a["type"] == "file_tracker_item"], [])
        self.assertEqual(p["tracker_resend"], [{"kind": "plane", "item": line}])

    def test_old_lines_and_lines_of_runs_that_do_not_check_out_are_not_sent(self):
        old, foreign = made("schedule/brief/1/1"), made("schedule/brief/1/2")
        stranger = fx.register(9_999_001, "tick.yml", "tick", branch="feature")
        self.gh.state_issue("Tracker", 9, [ledger_comment(old, at=fx.ago(hours=trackeritems.RESEND_HOURS + 1)), ledger_comment(foreign, run=stranger)])
        self.assertEqual(self.plan()["tracker_resend"], [])

    def test_a_request_that_names_another_run_or_a_schedule_that_does_not_file_there_is_ignored(self):
        other = fx.schedule_run("someone-else")
        self.digest(self.wanted(1), run=other)
        p = self.plan()
        self.assertEqual([a for a in p["actions"] if a["type"] == "file_tracker_item"], [])
        self.assertTrue(any("not a run of `brief`" in note for note in p["tracker_notes"]))
        # A job that leaves `file_to` out files to the tracker too when business.yml names one
        # (agentlib/schedroute.py: never a GitHub issue); a job the tick does not know files nothing.
        self.digest(self.wanted(1), run=self.run, number=51)
        plain = schedules.parse("brief", SCHEDULE.format(may_file=2).replace("file_to: tracker\n", ""))
        self.assertTrue([a for a in self.plan(schedule_list=[plain])["actions"] if a["type"] == "file_tracker_item"])
        p = self.plan(schedule_list=[])
        self.assertTrue(any("does not file to the tracker" in note for note in p["tracker_notes"]))

    def test_a_digest_someone_else_opened_counts_for_nothing(self):
        self.digest(self.wanted(1), user="mallory")
        self.assertEqual([a for a in self.plan()["actions"] if a["type"] == "file_tracker_item"], [])

    def test_at_most_ten_new_items_a_tick(self):
        many = schedules.parse("brief", SCHEDULE.format(may_file=10))
        for number in range(3):
            self.digest(self.wanted(5), number=60 + number, created=fx.ago(hours=3 - number))
        # Three digests of the same run each asking for five: keys repeat, so five in all.
        p = self.plan(schedule_list=[many])
        self.assertEqual(len([a for a in p["actions"] if a["type"] == "file_tracker_item"]), 5)

    def test_a_wrap_ups_items_are_keyed_by_the_call_and_line_so_a_rerun_files_nothing_twice(self):
        """agentlib/wrapup.py: a meeting item's identity is its key, for a
        `kind: wrapup` schedule only; another schedule's is the run's."""
        wrap = schedules.parse("brief", SCHEDULE.format(may_file=3).replace("tools: [", "kind: wrapup\ntools: [meeting-read, "))
        meeting = [dict(w, identity=f"meeting/2026-11-29/L01{n}5", labels=["meeting:2026-11-29"]) for n, w in enumerate(self.wanted(2))]
        self.digest(meeting)
        keys = [a["item"]["key"] for a in self.plan(schedule_list=[wrap])["actions"] if a["type"] == "file_tracker_item"]
        self.assertEqual(keys, ["meeting/2026-11-29/L0105", "meeting/2026-11-29/L0115"])
        # A later run of the same call: the first is already written down.
        self.gh.state_issue("Tracker", 9, [ledger_comment(made("meeting/2026-11-29/L0105"))])
        self.digest(meeting, run=fx.schedule_run("brief"), number=51)
        keys = [a["item"]["key"] for a in self.plan(schedule_list=[wrap])["actions"] if a["type"] == "file_tracker_item"]
        self.assertEqual(keys, ["meeting/2026-11-29/L0115"])
        # A digest schedule's identity counts for nothing.
        keys = [a["item"]["key"] for a in self.plan()["actions"] if a["type"] == "file_tracker_item"]
        self.assertTrue(keys and all(k.startswith("schedule/brief/") for k in keys), keys)

    def test_a_wrap_ups_repeat_is_a_comment_on_the_item_by_its_number_never_a_new_item(self):
        """agentlib/wrapup.py `repeats`: an ask already filed by hand becomes
        "Also raised in the <date> call" on that item, keyed by the call, the
        line and the item; only from a wrap-up's own run."""
        wrap = schedules.parse("brief", SCHEDULE.format(may_file=3).replace("tools: [", "kind: wrapup\ntools: [meeting-read, "))
        wanted = [{"ref": "ACME-41", "text": 'Also raised in the 2026-12-07 call: "large uploads keep failing" (line 120 of its record).',
                   "identity": "meeting/2026-12-07/L0120"},
                  {"ref": "bad ref", "text": "x", "identity": "meeting/2026-12-07/L0121"}]
        body = "The wrap-up.\n\n---\n" + trackeritems.comment_block("brief", self.run, wanted)
        self.gh.digest(50, "brief", body=body)
        p = self.plan(schedule_list=[wrap])
        self.assertEqual([a for a in p["actions"] if a["type"] == "file_tracker_item"], [], "nothing new is filed")
        [update] = p["plane_updates"]
        self.assertEqual((update["item"], update["project"], update["key"]), ("ref:ACME-41", "ACME", "repeat/2026-12-07/L0120/ACME-41"))
        self.assertTrue(update["text"].startswith("Also raised in the 2026-12-07 call:"))
        # The same request again (a later tick, another digest of the run): the same key, which the broker writes once.
        self.gh.digest(51, "brief", body=body)
        self.assertEqual([u["key"] for u in self.plan(schedule_list=[wrap])["plane_updates"]], ["repeat/2026-12-07/L0120/ACME-41"])
        # A digest schedule, or a run of another schedule, asks for nothing.
        self.assertEqual(self.plan()["plane_updates"], [])
        self.assertTrue(any("not a wrap-up filing to the tracker" in note for note in self.plan()["tracker_notes"]))

    def test_a_security_jobs_items_are_keyed_by_their_finding_so_each_is_filed_once(self):
        """docs/security-ghost.md: a security finding's identity is its key,
        for a `kind: security` schedule only; its stub issue (owners only)
        keeps the request block, which is all the tick reads."""
        text = SCHEDULE.format(may_file=3).replace("tools: [github-read]", "kind: security\nscan: nightly\ntools: [github-read]\nmodel: local\n"
                                                                           "no_public: true\naudience: owners")
        guard = schedules.parse("brief", text)
        found = [dict(w, identity=f"security/{n:016x}", labels=["needs-owner"] if n == 0 else []) for n, w in enumerate(self.wanted(2))]
        from agentlib import ownersdigest
        footer = ["For the tracker (plane OPS), created by the system's next tick:", "- Item number 1 to look at",
                  trackeritems.block("brief", self.run, found), "Schedule `brief` (weekdays 07:00), model hive."]
        self.gh.digest(50, "brief", body=ownersdigest.stub("brief", footer, requests=True))
        keys = [a["item"]["key"] for a in self.plan(schedule_list=[guard])["actions"] if a["type"] == "file_tracker_item"]
        self.assertEqual(keys, ["security/0000000000000000", "security/0000000000000001"])
        # Any later run that finds them again: written down already, filed no second time.
        self.gh.state_issue("Tracker", 9, [ledger_comment(made("security/0000000000000000")), ledger_comment(made("security/0000000000000001"))])
        self.gh.digest(51, "brief", body=ownersdigest.stub("brief", [trackeritems.block("brief", fx.schedule_run("brief"), found)], requests=True))
        self.assertEqual([a for a in self.plan(schedule_list=[guard])["actions"] if a["type"] == "file_tracker_item"], [])
        # Another kind of job's security identity counts for nothing.
        self.gh.digest(52, "brief", body="x\n" + trackeritems.block("brief", fx.schedule_run("brief"), found))
        keys = [a["item"]["key"] for a in self.plan()["actions"] if a["type"] == "file_tracker_item"]
        self.assertTrue(keys and all(k.startswith("schedule/brief/") for k in keys), keys)

    def test_without_a_tracker_nothing(self):
        self.digest(self.wanted(1))
        p = self.plan(cfg_=fx.cfg())
        self.assertEqual(([a for a in p["actions"] if a["type"] == "file_tracker_item"], p["tracker_resend"]), ([], []))


class Acting(unittest.TestCase):
    def test_the_line_first_then_the_item_for_the_next_step(self):
        control = FakeGitHub()
        actor = act.Actor(cfg(), None, control, "main")
        item = made()
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [{"type": "file_tracker_item", "kind": "plane", "source": "schedule:brief", "item": item, "why": "asked", "repo": CONTROL}]})
        self.assertEqual(actor.failed, 0, actor.results)
        [issue] = [i for i in control.control_issues if i["title"].startswith("Tracker ")]
        kinds = [entry[0] for entry in control.log]
        self.assertEqual(kinds, ["create_issue", "comment"], "the ledger issue, then the line")
        body = control.log[-1][3]
        line = trackeritems.lines([fx.comment(body, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual(line[0]["item"], item)
        self.assertEqual(actor.tracker_creates, [{"kind": "plane", "item": item}])


class Broker:
    def __init__(self, status=200):
        self.status, self.bodies = status, []

    def __call__(self, broker, path, body, max_bytes):
        sent = json.loads(body)
        self.bodies.append((path, sent))
        results = [{"key": i["key"], "result": "created" if n % 2 == 0 else "present", "why": "ok", "ref": f"OPS-{n + 1}", "url": None, "assignee": "ok"}
                   for n, i in enumerate(sent["items"])]
        return self.status, {"schema": 1, "results": results}


class CreateStep(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def step(self, plan, created, broker):
        with open(os.path.join(self.tmp.name, "plan.json"), "w") as handle:
            json.dump(plan, handle)
        with open(os.path.join(self.tmp.name, "tracker-create.json"), "w") as handle:
            json.dump({"items": created}, handle)
        env = {"AGENT_BROKER_URL": "http://broker:8080", "GITHUB_REPOSITORY": "acme/control"}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(tickets_tick.config, "load", cfg), mock.patch.object(tickets_tick, "_call", broker), \
             mock.patch("sys.stdout", out):
            tickets_tick.main(["create", os.path.join(self.tmp.name, "plan.json"), self.tmp.name])
        try:
            with open(os.path.join(self.tmp.name, "tracker-results.json")) as handle:
                results = json.load(handle)["results"]
        except FileNotFoundError:
            results = None
        return out.getvalue(), results

    def test_acts_and_the_ledgers_recent_items_each_once_ten_at_a_time(self):
        mine = [{"kind": "plane", "item": made(f"schedule/brief/1/{n}")} for n in range(1, 8)]
        again = [{"kind": "plane", "item": made(f"schedule/brief/1/{n}")} for n in range(5, 14)]
        broker = Broker()
        printed, results = self.step({"tracker_resend": again}, mine, broker)
        self.assertEqual([path for path, _ in broker.bodies], ["/v1/plane/create", "/v1/plane/create"])
        self.assertEqual([len(sent["items"]) for _, sent in broker.bodies], [10, 3])
        self.assertEqual([i["key"] for _, sent in broker.bodies for i in sent["items"]], [f"schedule/brief/1/{n}" for n in range(1, 14)])
        self.assertEqual(len(results), 13)
        self.assertEqual(results[0], {"kind": "plane", "key": "schedule/brief/1/1", "result": "created", "why": "ok", "ref": "OPS-1", "url": None, "assignee": "ok", "id": None})
        self.assertIn("created", printed)

    def test_a_refusal_is_a_warning_never_a_failure(self):
        printed, results = self.step({"tracker_resend": []}, [{"kind": "plane", "item": made()}], Broker(status=403))
        self.assertIn("::warning::", printed)
        self.assertEqual(results, [])

    def test_nothing_to_send_sends_nothing(self):
        broker = Broker()
        printed, _ = self.step({}, [], broker)
        self.assertEqual(broker.bodies, [])
        self.assertIn("No item", printed)


if __name__ == "__main__":
    unittest.main()
