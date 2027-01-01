"""The scheduled jobs' model comparison, run by the system itself
(agentlib/comparison.py, the planner's `handle_comparison`, scripts/schedule.py
`trial_comparison` and `file_trial`; docs/schedules.md, "The model
comparison"). Fixtures only."""

from __future__ import annotations

import dataclasses
import io
import json
import os
import tarfile
import tempfile
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
import test_review_and_schedule as T
from fake_github import NOW, FakeGitHub

from agentlib import comparison, labroute, markers, pagefile, planner, policy, schedules
from agentlib.github import ACTIONS_BOT

import act  # scripts/act.py
import plan as plan_script  # scripts/plan.py
import schedule  # scripts/schedule.py


# Not due at NOW (12:00 in Los Angeles): only the comparison starts anything.
JOB = "---\nname: {name}\nwhen: daily 13:30\ntools: [github-read]\nmodel: {model}\n---\nReport on the repositories in scope, bluntly, with every claim sourced.\n"

POLICY_TEXT = """lead:
  enabled: false
  owner: example-owner
  review_by: "2027-02-27"
schedule_claude:
  ceiling_pct: 90
  run_cost_tenths: 20
  pace_hours: 24
  max_age_hours: 6
  five_hour_ceiling_pct: 90
  five_hour_cost_tenths: 50
schedule_order:
  local_at_once: 2
  at_once: 3
  starts_per_tick: 2
model_comparison:
  enabled: true
  every_days: 14
  timeout_minutes: 120
"""


def job(schedule_id, model="frontier"):
    return schedules.parse(schedule_id, JOB.format(name=schedule_id.replace("-", " ").title(), model=model))


def cfg(**over):
    return dataclasses.replace(fx.cfg(), **{"schedule_model": "local", "schedule_local_model": "hive", "schedule_gateway_model": "big-model", **over})


def trial_line(job_id, model, label, score, at, run=7_000_001, ok=True, seconds=60.0, tokens=1000):
    return fx.comment(comparison.result_line(job_id, model, label, run, ok, score, seconds, tokens), user=ACTIONS_BOT, at=markers.iso(at))


def gpt_spent():
    """The ChatGPT plan's limit, reported by a work run on GPT (account 0)."""
    run = fx.work_run("app", 7)
    return fx.comment(markers.account_line(0, NOW - timedelta(minutes=30), "work app#7", run, until=NOW + timedelta(hours=5)), user=ACTIONS_BOT)


class Planner(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.policy = policy.parse(POLICY_TEXT)
        # Both Claude accounts have room.
        self.accounts = [fx.usage(1, 0.10), fx.usage(2, 0.10)]

    def plan(self, jobs, config=None, runs=(), ledger=(), pol=None):
        self.gh.state_issue("Accounts", 1, list(self.accounts))
        if ledger:
            self.gh.state_issue("Runs", 3, list(ledger))
        self.gh.runs = list(runs)
        return planner.build_plan(config or cfg(), self.gh, NOW, 2, jobs, ghost_policy={"policy": pol or self.policy})

    def trials(self, p):
        return [a for a in p["actions"] if a["type"] == "schedule" and a.get("trial")]

    def test_one_trial_a_tick_on_every_model_with_room_the_job_never_compared_first(self):
        p = self.plan([job("stale-triage"), job("docs-keeper"), job("brief")])
        (started,) = self.trials(p)
        self.assertEqual(started["id"], "docs-keeper", "never compared, first by id; `brief` has no rubric")
        self.assertEqual(started["trial"], "local,gateway,frontier")
        self.assertIn(started["account"], (1, 2), "Claude's account by the schedules' order")
        self.assertEqual(started["timeout_minutes"], 120)
        self.assertIn("started a trial of `docs-keeper`", p["model_comparison"])
        self.assertIn("model comparison", plan_script.render_summary(p).lower())

    def test_never_beside_another_trial(self):
        p = self.plan([job("stale-triage")], runs=[fx.run("schedule docs-keeper (trial)")])
        self.assertEqual(self.trials(p), [])
        self.assertIn("a trial is in progress", p["model_comparison"])

    def test_the_lab_only_when_it_is_idle(self):
        lab_job = job("night-lab", model="local")
        p = self.plan([job("stale-triage"), lab_job], runs=[fx.run("schedule night-lab")])
        self.assertEqual(self.trials(p), [])
        self.assertIn("the lab is not idle (1 scheduled run(s) on the lab's model)", p["model_comparison"])
        # The same run finished: the lab is idle and the trial starts.
        p = self.plan([job("stale-triage"), lab_job], runs=[fx.run("schedule night-lab", status="completed")])
        self.assertEqual([a["id"] for a in self.trials(p)], ["stale-triage"])

    def test_a_spent_gpt_plan_is_left_out(self):
        self.accounts.append(gpt_spent())
        p = self.plan([job("stale-triage")])
        (started,) = self.trials(p)
        self.assertEqual(started["trial"], "local,frontier")

    def test_claude_without_room_is_left_out_and_the_lab_alone_waits(self):
        # Both accounts busy with coding: one more run would bench them.
        self.accounts = [fx.usage(1, 0.95), fx.usage(2, 0.95)]
        p = self.plan([job("stale-triage")])
        (started,) = self.trials(p)
        self.assertEqual(started["trial"], "local,gateway", "Claude by the spent-plan rules; GPT has room")
        # GPT spent too: only the lab has room, and a trial compares two at least.
        self.accounts.append(gpt_spent())
        p = self.plan([job("stale-triage")])
        self.assertEqual(self.trials(p), [])
        self.assertIn("only the lab's model has room", p["model_comparison"])

    def test_claude_kept_for_writing_is_not_an_arm(self):
        p = self.plan([job("stale-triage")], config=cfg(writers_schedules_on_claude=False))
        (started,) = self.trials(p)
        self.assertEqual(started["trial"], "local,gateway")

    def test_the_job_compared_longest_ago_next_and_none_within_every_days(self):
        ledger = [trial_line("stale-triage", "local", "A", 3.5, NOW - timedelta(days=20)),
                  trial_line("docs-keeper", "local", "A", 3.5, NOW - timedelta(days=2))]
        p = self.plan([job("stale-triage"), job("docs-keeper")], ledger=ledger)
        self.assertEqual([a["id"] for a in self.trials(p)], ["stale-triage"])
        # Two scored trials each: none again within 14 days.
        ledger = [trial_line(name, "local", "A", 3.5, NOW - timedelta(days=days), run=run)
                  for name, days, run in (("stale-triage", 9, 7_000_001), ("stale-triage", 3, 7_000_002),
                                          ("docs-keeper", 8, 7_000_003), ("docs-keeper", 2, 7_000_004))]
        p = self.plan([job("stale-triage"), job("docs-keeper")], ledger=ledger)
        self.assertEqual(self.trials(p), [])
        self.assertIn("every job was compared in the last 14 days", p["model_comparison"])

    def test_a_job_with_one_trial_is_compared_again_after_a_day(self):
        """The route table needs two scored trials a job (2026-12-12:
        agent-summary and docs-keeper had one each, and would have waited
        two weeks for the second)."""
        ledger = [trial_line("stale-triage", "local", "A", 3.5, NOW - timedelta(days=9), run=7_000_001),
                  trial_line("stale-triage", "local", "A", 3.5, NOW - timedelta(days=5), run=7_000_002),
                  trial_line("docs-keeper", "local", "A", 3.25, NOW - timedelta(days=2), run=7_000_003)]
        p = self.plan([job("stale-triage"), job("docs-keeper")], ledger=ledger)
        self.assertEqual([a["id"] for a in self.trials(p)], ["docs-keeper"])
        # Within the day: it waits, and says from when.
        ledger[-1] = trial_line("docs-keeper", "local", "A", 3.25, NOW - timedelta(hours=6), run=7_000_003)
        p = self.plan([job("stale-triage"), job("docs-keeper")], ledger=ledger)
        self.assertEqual(self.trials(p), [])
        self.assertIn("the next, `docs-keeper`", p["model_comparison"])
        # A trial with no score (it failed) does not count towards the two.
        ledger[-1] = trial_line("docs-keeper", "local", "A", None, NOW - timedelta(days=2), run=7_000_003, ok=False)
        p = self.plan([job("stale-triage"), job("docs-keeper")], ledger=ledger)
        self.assertEqual([a["id"] for a in self.trials(p)], ["docs-keeper"])

    def test_off_unless_the_business_switches_it_on(self):
        off = policy.parse(POLICY_TEXT.replace("  enabled: true\n  every_days", "  enabled: false\n  every_days"))
        self.assertIsNone(off.model_comparison)
        p = self.plan([job("stale-triage")], pol=off)
        self.assertEqual(self.trials(p), [])
        self.assertEqual(p["model_comparison"], "")
        # No lab model: nothing to compare against.
        p = self.plan([job("stale-triage")], config=cfg(schedule_local_model=""))
        self.assertEqual(self.trials(p), [])

    def test_the_trial_lines_feed_the_route_table(self):
        day = NOW - timedelta(days=3)
        ledger = [trial_line("stale-triage", "local", "A", 4.0, day), trial_line("stale-triage", "frontier", "B", 4.25, day),
                  trial_line("stale-triage", "local", "C", 3.75, day + timedelta(days=1), run=7_000_002),
                  trial_line("stale-triage", "frontier", "A", 4.25, day + timedelta(days=1), run=7_000_002)]
        p = self.plan([job("stale-triage")], config=cfg(work_local_model="hive"), ledger=ledger)
        jobs = p["lab_route"]["jobs"]
        self.assertEqual(jobs["stale-triage"]["lab"]["trials"], 2)
        self.assertEqual(jobs["stale-triage"]["lab"]["mean"], 3.88)
        self.assertIn("the lab does stale-triage as well as a paid model", p["lab_route"]["line"])


class Lines(unittest.TestCase):
    RECORD = {"schema": 1, "job": "stale-triage", "key": {"A": "gateway", "B": "local", "C": "frontier"},
              "models": {"local": {"ok": True, "seconds": 120.4, "usage": {"prompt_tokens": 900, "completion_tokens": 100}},
                         "gateway": {"ok": True, "seconds": 30.0, "usage": {"input_tokens": 500, "output_tokens": 50}},
                         "frontier": {"ok": False, "seconds": 12.0, "usage": None}},
              "tally": {"by_model": {"local": {"overall": 3.5}, "gateway": {"overall": 4.25}, "frontier": {"overall": None}}}}
    ANSWERS = {"local": "# Brief\nAll green, says Qwen3.", "gateway": "GPT-5 thinks two issues went quiet.", "frontier": "Claude here: nothing."}

    def test_one_line_per_model_that_the_ledger_reads_back(self):
        lines, briefs = comparison.from_trial("stale-triage", 9, self.RECORD, self.ANSWERS)
        read = comparison.results([fx.comment(line, user=ACTIONS_BOT) for line in lines], ACTIONS_BOT)
        self.assertEqual({(r["model"], r["family"], r["label"], r["score"], r["tokens"], r["ok"]) for r in read},
                         {("gateway", "gpt", "A", 4.25, 550, True), ("local", "lab", "B", 3.5, 1000, True), ("frontier", "claude", "C", None, 0, False)})
        # Another author's line is not ours.
        self.assertEqual(comparison.results([fx.comment(lines[0], user="someone")], ACTIONS_BOT), [])

    def test_the_answers_are_blind_and_apart_from_the_key(self):
        _lines, briefs = comparison.from_trial("stale-triage", 9, self.RECORD, self.ANSWERS)
        for name in ("Qwen3", "GPT-5", "Claude", "gateway", "frontier", "local"):
            self.assertNotIn(name, briefs.split("\n", 1)[1], name)
        (read,) = comparison.briefs([fx.comment(briefs, user=ACTIONS_BOT)], ACTIONS_BOT)
        self.assertEqual(sorted(read["answers"]), ["A", "B", "C"])
        self.assertIn("two issues went quiet", read["answers"]["A"])

    def test_an_untrusted_record_of_the_wrong_shape_records_nothing(self):
        for bad in ({**self.RECORD, "job": "other"}, {**self.RECORD, "key": {"A": "local", "B": "local"}}, {**self.RECORD, "key": {"D": "local"}}):
            with self.assertRaises(ValueError):
                comparison.from_trial("stale-triage", 9, bad, self.ANSWERS)
        lines, _ = comparison.from_trial("stale-triage", 9, {**self.RECORD, "tally": {"by_model": {"local": {"overall": 99}}}}, self.ANSWERS)
        self.assertTrue(all("score=-" in line for line in lines), "a score outside 1 to 5 is not taken")

    def test_the_verdict(self):
        lab = {"lab": {"scored": 2, "mean": 4.0}, "claude": {"scored": 2, "mean": 4.3}}
        self.assertEqual(comparison.verdict(lab)[0], "lab")
        self.assertEqual(comparison.verdict({**lab, "gpt": {"scored": 3, "mean": 4.9}})[0], "paid")
        self.assertEqual(comparison.verdict({"lab": {"scored": 1, "mean": 5}, "claude": {"scored": 2, "mean": 4}})[0], "unknown")
        table = labroute.learn([], [], NOW)
        self.assertNotIn("jobs", table, "the route table without trials is as before")


# A business's page file for the comparison job, as pages/model-comparison.json
# would say it: its note and the three parts code fills. A fixture, so the
# engine's tests hold in a business that keeps no such page (a copy, the
# public template); this business's own page is checked in test_this_business.
PAGE = {"schema": 1, "title": "Model comparison", "widgets": [
    {"id": "note", "kind": "note", "title": "What stands out"},
    {"id": "table", "kind": "note", "title": "Each job's trials", "options": {"fill": "model_comparison.table"}},
    {"id": "briefs", "kind": "note", "title": "The latest answers, blind", "options": {"fill": "model_comparison.briefs"}},
    {"id": "jobs", "kind": "checklist", "title": "Where each job stands", "options": {"fill": "model_comparison.jobs"}},
]}


class Page(unittest.TestCase):
    def test_the_page_file_and_its_parts(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, pagefile.PAGES_DIR))
            with open(os.path.join(root, pagefile.PAGES_DIR, "model-comparison.json"), "w", encoding="utf-8") as handle:
                json.dump(PAGE, handle)
            page = pagefile.load(root, "model-comparison")
        self.assertEqual(pagefile.fills(page), ["model_comparison.briefs", "model_comparison.jobs", "model_comparison.table"])
        day = NOW - timedelta(days=2)
        lines = comparison.results([trial_line("stale-triage", "local", "B", 3.5, day), trial_line("stale-triage", "gateway", "A", 4.25, day)],
                                   ACTIONS_BOT)
        _l, briefs = comparison.from_trial("stale-triage", 9, Lines.RECORD, Lines.ANSWERS)
        shown = comparison.briefs([fx.comment(briefs, user=ACTIONS_BOT, at=markers.iso(day))], ACTIONS_BOT)
        jobs = [job("stale-triage"), job("docs-keeper")]
        data = comparison.page_data(lines, shown, jobs, NOW, 30, 14)
        self.assertEqual(data["next"], "docs-keeper")
        with mock.patch("builtins.open", mock.mock_open(read_data=json.dumps(data))), mock.patch.object(comparison.os.path, "exists", lambda p: True):
            filled = comparison.fills("/data")
        self.assertIn("| lab | 1 | 3.5 |", filled["model_comparison.table"])
        self.assertIn("| gpt | 1 | 4.25 |", filled["model_comparison.table"])
        self.assertIn("*Answer A*", filled["model_comparison.briefs"])
        self.assertNotIn("gateway", filled["model_comparison.briefs"], "the key is never beside the answers")
        self.assertEqual([i["who"] for i in filled["model_comparison.jobs"]["items"]][:2], ["compared 2026-11-25", "next"])
        body = pagefile.save_body(page, "model-comparison", "One job compared.", "k", "why", filled)
        parts = {w["id"]: w for w in body["widgets"]}
        self.assertIn("stale-triage", parts["table"]["options"]["text"])
        self.assertEqual(len(parts["jobs"]["options"]["items"]), 2)

    def test_the_jobs_a_trial_can_run_and_the_policy(self):
        # Fixtures: a job with a rubric, one without, one switched off, one
        # for the owners only, one on the lab only, and the comparison's own.
        jobs = [job("stale-triage"), job("docs-keeper"), job("weekly-recap"), job("model-comparison"),
                schedules.parse("mission-control", JOB.format(name="Mission Control", model="frontier").replace("---\nname", "---\nenabled: false\nname")),
                schedules.parse("ci-doctor", JOB.format(name="CI Doctor", model="frontier").replace("---\nname", "---\naudience: owners\nname")),
                schedules.parse("founders-brief", JOB.format(name="Founders Brief", model="local").replace("---\nname", "---\nlab_only: true\nname"))]
        self.assertEqual([s.id for s in comparison.eligible(jobs)], ["stale-triage", "docs-keeper"])
        held = policy.parse(POLICY_TEXT)
        self.assertEqual(dict(held.model_comparison), {"every_days": 14, "timeout_minutes": 120})
        with self.assertRaises(policy.PolicyError):
            policy.parse(POLICY_TEXT.replace("every_days: 14", "every_days: 14\n  per_day: 3"))


class Dispatch(unittest.TestCase):
    def test_the_trial_is_an_input_and_in_the_fingerprint(self):
        control = fx.FakeGitHub()
        actor = act.Actor(fx.cfg(), None, control, "main")
        actor.run({"actions": [{"type": "schedule", "id": "stale-triage", "runner": "acme-lab", "account": 1, "timeout_minutes": 120,
                                "trial": "local,gateway,frontier", "why": "model comparison"}]})
        (dispatch,) = control.did("dispatch")
        self.assertEqual(dispatch[3]["trial"], "local,gateway,frontier")


class FileJob(T.Base):
    module = schedule

    def setUp(self):
        super().setUp()
        self.env(IN_SCHEDULE="stale-triage", IN_ACCOUNT="2", TRIAL="local,gateway,frontier")
        config = cfg()
        job_text = JOB.format(name="Stale Triage", model="frontier")
        for patcher in (mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, job_text)),
                        mock.patch.object(schedule.config, "load", lambda path=None: config)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def hand_over(self, record):
        path = os.path.join(self.tmp.name, "schedule-out.tar")
        with tarfile.open(path, "w") as tar:
            files = {"trial.json": json.dumps(record), "run.json": json.dumps({"ok": True}), "answer.md": "",
                     **{f"answer-{model}.md": text for model, text in Lines.ANSWERS.items()}}
            for name, text in files.items():
                data = text.encode()
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return path

    def test_the_file_job_writes_the_lines_and_the_blind_answers(self):
        tar = self.hand_over({**Lines.RECORD, "job": "stale-triage"})
        with mock.patch.dict(os.environ, {"HANDOFF_TAR": tar, "MODEL_RESULT": "success", "GITHUB_RUN_ID": "9"}):
            found = schedule.trial_comparison(schedules.parse("stale-triage", JOB.format(name="Stale Triage", model="frontier")))
        self.assertEqual(len(found["lines"]), 3)
        self.put("schedule-file", "tickets.json", {"digest": "", "tickets": [], "notes": [], "result": {"ok": True}, "trial": True,
                                                   "comparison": found})
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "9"}):
            self.assertEqual(schedule.file(), 0)
        said = [call[3] for call in self.control.did("comment")]
        self.assertEqual(len([s for s in said if s.startswith("<!-- agent-model-trial job=stale-triage")]), 3)
        (blind,) = [s for s in said if s.startswith("<!-- agent-model-trial-briefs")]
        self.assertNotIn("Qwen3", blind)
        titles = {str(call) for call in self.control.did("create_issue")}
        self.assertTrue(any("Runs " in t for t in titles) and any("Model trials " in t for t in titles), titles)

    def test_a_trial_without_a_tally_records_nothing(self):
        with mock.patch.dict(os.environ, {"HANDOFF_TAR": "/nowhere.tar", "MODEL_RESULT": "success", "GITHUB_RUN_ID": "9"}):
            self.assertEqual(schedule.trial_comparison(schedules.parse("stale-triage", JOB.format(name="Stale Triage", model="frontier"))), {})


if __name__ == "__main__":
    unittest.main()
