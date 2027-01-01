"""Scout ideas as scored experiments (agentlib/experiments.py):
an idea that changes how the reviewer judges comes with its change and the
replay set it should improve; the experiments job replays the real cases
with and without it and keeps it only when it scores better; the ticket
gets the numbers, a dropped one is closed, and the planner starts an
experiment only once the ledger says kept.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta
from datetime import time as clock
from unittest import mock
from zoneinfo import ZoneInfo

import fake_github as fx
from fake_github import ACTIONS_BOT, CONTROL, NOW, FakeGitHub

from agentlib import experiments, markers, planner, schedules, ticketstyle

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import replay  # noqa: E402
import schedule as schedule_steps  # noqa: E402

RULE = {"target": "prompts/review.md", "find": "", "replace": "Send back a change whose tests only assert that the code runs.",
        "set": "capability", "should": "catch changes whose tests prove nothing"}
TODAY = "You review a change.\n\nApprove only what the ticket asks for.\n"


def body(experiment=RULE, before="### What\nA reviewer rule from a scout.\n\n"):
    return before + "## Experiment\n\n```json\n" + json.dumps(experiment) + "\n```\n"


def case(n, set_):
    return {"id": f"app#{n}", "repo": "app", "issue": n, "pr": 100 + n, "set": set_, "merged_sha": "a" * 40, "base": "b" * 40,
            "first_sha": "c" * 40, "first_base": "d" * 40, "second": "", "merged_at": "2026-11-20"}


CASES = [case(1, "capability"), case(2, "capability"), case(3, "regression"), case(4, "regression")]

# The experiments job as schedules/experiments.md has it, built here so a
# copy of the tests without the schedules folder runs them too.
JOB_TEXT = ("---\nname: Experiments\nwhen: daily 09:20,15:20\nskip_unchanged: true\ntools: [github-read]\nkind: experiments\n"
            "may_file: 0\nmodel: gateway\n---\nCode replays the cases; no model writes.\n")
JOB_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "schedules", "experiments.md")


class TheShape(unittest.TestCase):
    def test_parsed_fenced_or_not_and_from_a_tickets_document(self):
        self.assertEqual(experiments.parse(body()), RULE)
        self.assertEqual(experiments.parse("Experiment\n" + json.dumps(RULE)), RULE, "a tracker may drop the fence")
        document = {"sections": [{"heading": "What it is", "text": "A rule."}, experiments.section(RULE)], "details": []}
        self.assertEqual(experiments.parse(ticketstyle.plain(document)), RULE)

    def test_anything_else_is_not_an_experiment(self):
        for wrong in (dict(RULE, target="prompts/work-new.md"), dict(RULE, set="some"), dict(RULE, replace=""), {**RULE, "extra": 1},
                      dict(RULE, find="x", replace="x"), dict(RULE, should="")):
            self.assertIsNone(experiments.parse(body(wrong)), wrong)
        self.assertIsNone(experiments.parse("No experiment here."))

    def test_the_change_is_applied_or_said_not_to_fit(self):
        self.assertTrue(experiments.apply(TODAY, RULE).endswith("Send back a change whose tests only assert that the code runs.\n"))
        swap = dict(RULE, find="Approve only what the ticket asks for.", replace="Approve only what the ticket asks for, and nothing more.")
        self.assertIn("and nothing more", experiments.apply(TODAY, swap))
        self.assertIsNone(experiments.apply(TODAY, dict(swap, find="Not in the rubric.")))
        self.assertNotEqual(experiments.fingerprint(RULE), experiments.fingerprint(swap), "a changed experiment is scored again")

    def test_its_set_first(self):
        picked = experiments.pick(CASES, "capability", 4)
        self.assertEqual([c["id"] for c in picked], ["app#1", "app#2", "app#3", "app#4"])
        self.assertEqual([c["id"] for c in experiments.pick(CASES, "regression", 4)], ["app#3", "app#4", "app#1", "app#2"])


class TheDecision(unittest.TestCase):
    TODAYS = {"app#1": "approve", "app#2": "approve", "app#3": "approve", "app#4": "approve"}

    def test_kept_when_it_gets_more_of_its_set_right_and_breaks_nothing(self):
        outcome, why = experiments.decide(CASES, self.TODAYS, dict(self.TODAYS, **{"app#1": "request_changes"}), "capability")
        self.assertEqual(outcome, "kept", why)

    def test_dropped_when_it_breaks_good_changes_or_helps_nothing(self):
        broke = dict(self.TODAYS, **{"app#1": "request_changes", "app#3": "request_changes"})
        self.assertEqual(experiments.decide(CASES, self.TODAYS, broke, "capability")[0], "dropped")
        self.assertEqual(experiments.decide(CASES, self.TODAYS, dict(self.TODAYS), "capability")[0], "dropped")
        self.assertIn("no case of its set", experiments.decide(CASES[2:], self.TODAYS, self.TODAYS, "capability")[1])


class TheLedger(unittest.TestCase):
    def test_a_line_round_trips_the_first_counts_and_an_edit_does_not(self):
        version = experiments.fingerprint(RULE)
        line = experiments.comment(CONTROL, 40, version, "kept", 4_000_001, {"set": "capability"})
        later = experiments.comment(CONTROL, 40, version, "dropped", 4_000_002, {})
        found = experiments.lines([fx.comment(line, user=ACTIONS_BOT, at=fx.ago(minutes=20)), fx.comment(later, user=ACTIONS_BOT, at=fx.ago(minutes=5))],
                                  ACTIONS_BOT)
        self.assertEqual([(l["issue"], l["outcome"]) for l in found], [(40, "kept")])
        self.assertEqual(experiments.kept_for(found, CONTROL, 40, version), "kept")
        self.assertEqual(experiments.kept_for(found, CONTROL, 40, "f" * 16), "")
        edited = dict(fx.comment(line, user=ACTIONS_BOT, at=fx.ago(minutes=20)), updated_at=fx.ago(minutes=1))
        self.assertEqual(experiments.lines([edited, fx.comment(line, user="mallory")], ACTIONS_BOT), [])


class TheScoring(unittest.TestCase):
    def item(self, experiment=RULE):
        return {"repo": CONTROL, "issue": 40, "version": experiments.fingerprint(experiment), "experiment": experiment, "today": TODAY,
                "candidate": experiments.apply(TODAY, experiment), "cases": [dict(c, shown={"title": "t", "body": "b", "diff": "d", "changed": []})
                                                                            for c in CASES]}

    def test_each_case_is_asked_with_and_without_the_change(self):
        asked = []

        def ask(cfg, case_, shown, template, key):
            asked.append((case_["id"], "Send back" in template))
            return "request_changes" if "Send back" in template and case_["set"] == "capability" else "approve"
        scored = replay.score_experiment(fx.cfg(), self.item(), "key", ask=ask)
        self.assertEqual(scored["outcome"], "kept", scored["why"])
        self.assertEqual(len(asked), 8)
        self.assertIn("| app#1 | capability | request_changes | approve | request_changes |", scored["card"])
        self.assertEqual(scored["numbers"]["change"]["right"], 4)
        four = scored["numbers"]["four"]
        self.assertEqual(sorted(four), ["both", "change", "neither", "today"])
        self.assertEqual((sum(four.values()), four["both"] + four["change"], four["both"] + four["today"]),
                         (scored["numbers"]["cases"], scored["numbers"]["change"]["right"], scored["numbers"]["today"]["right"]))
        self.assertFalse([c["id"] for c in CASES if c["id"] in json.dumps(scored["numbers"])], "the line names no case")

    def test_a_change_that_does_not_fit_todays_rubric_is_dropped_unasked(self):
        moved = dict(RULE, find="A sentence no longer there.")
        scored = replay.score_experiment(fx.cfg(), self.item(moved), "key", ask=lambda *a: self.fail("asked"))
        self.assertEqual(scored["outcome"], "dropped")


class TheJob(unittest.TestCase):
    def test_the_job_is_held_to_its_kind(self):
        job = schedules.parse("experiments", JOB_TEXT)
        self.assertEqual((job.kind, job.model, job.may_file), ("experiments", "gateway", 0))
        text = "---\nname: X\nwhen: daily 09:00\ntools: [github-read, web]\nkind: experiments\nmodel: gateway\n---\nScore.\n"
        with self.assertRaises(schedules.ScheduleError):
            schedules.parse("x", text)

    @unittest.skipUnless(os.path.isfile(JOB_FILE), "a copy of the tests without schedules/")
    def test_the_job_file_is_that_job(self):
        with open(JOB_FILE, encoding="utf-8") as handle:
            job = schedules.parse("experiments", handle.read())
        self.assertEqual((job.kind, job.model, job.may_file, job.skip_unchanged), ("experiments", "gateway", 0, True))

    def test_a_scouts_proposal_carries_its_experiment_into_the_item(self):
        proposal = {"title": "Send back changes whose tests prove nothing", "why": "A scout read that reviewers miss empty tests; " * 2,
                    "acceptance": "The replay suite scores it.", "kind": "feature", "repo": "agents", "size": 20,
                    "evidence": ["https://example.com/post"], "what": "A reviewer rule that sends back changes whose tests prove nothing.",
                    "if_accepted": "The reviewer catches empty tests before a merge.", "if_declined": "The reviewer keeps missing empty tests.",
                    "risk": "Low: one rubric paragraph.", "experiment": RULE}
        job = schedules.parse("ideas", "---\nname: Ideas\nwhen: daily 06:40\ntools: [web]\nmay_file: 3\nfile_to: tracker\nshape: ticket\n---\n" + "What to read and propose. " * 10 + "\n")
        items, notes, _ = schedule_steps.shaped_tracker_items([proposal], job, fx.cfg())
        (item,) = items
        self.assertEqual(experiments.parse(item["text"]), RULE)
        items, notes, _ = schedule_steps.shaped_tracker_items([dict(proposal, experiment={"target": "x"})], job, fx.cfg())
        self.assertNotIn("Experiment", items[0]["text"])
        self.assertTrue(any("its experiment was not of the shape" in n for n in notes))


class TheTime(unittest.TestCase):
    """2026-12-26 and 27: GitHub stopped this job at its 30 minutes five times in a row, and each run's answers were lost with it."""

    def left(self, asks):
        """`more`, for this many questions."""
        budget = iter([True] * asks)
        return lambda: next(budget, False)

    def test_a_run_goes_on_where_the_last_one_ended(self):
        """An experiment of 16 questions that never fits one run would be begun again twice a day for ever."""
        item, asked = TheScoring.item(TheScoring()), []

        def ask(cfg, case_, shown, template, key):
            asked.append((case_["id"], template == TODAY))
            return "approve" if template == TODAY and case_["id"] == "app#1" else "request_changes" if case_["set"] == "capability" else "approve"
        first = replay.score_experiment(fx.cfg(), item, "key", ask=ask, more=self.left(3))
        self.assertEqual((first["outcome"], len(first["numbers"]["answers"]), len(asked)), ("part", 3, 6))
        line = {"user": {"login": ACTIONS_BOT}, "created_at": markers.iso(NOW), "body": experiments.comment(CONTROL, 40, item["version"], "part", 7, first["numbers"])}
        self.assertEqual(experiments.lines([line], ACTIONS_BOT), [], "it is not scored: the planner still holds it")
        kept = experiments.parts([line], ACTIONS_BOT)
        issue = {"number": 40, "body": body(), "state": "open"}
        shown = {"title": "t", "body": "b", "diff": "d", "changed": []}
        with mock.patch.object(replay, "read_cases", return_value=[case(9, "capability"), *CASES]), mock.patch.object(replay, "materials", return_value=shown):
            (again,) = replay.experiment_inputs(fx.cfg(), None, None, NOW, [issue], [], TODAY, parts=kept)
            (other,) = replay.experiment_inputs(fx.cfg(), None, None, NOW, [issue], [], TODAY + "A new rule.\n", parts=kept)
        self.assertEqual([c["id"] for c in again["cases"]], [c["id"] for c in CASES], "the cases it began with, not a newer one")
        self.assertEqual((other["had"], other["cases"][0]["id"]), ({}, "app#9"), "answers given with another rubric count for nothing")
        asked.clear()
        whole = replay.score_experiment(fx.cfg(), again, "key", ask=ask, more=self.left(1))
        self.assertEqual(asked, [("app#4", True), ("app#4", False)])
        once = replay.score_experiment(fx.cfg(), item, "key", ask=ask)
        self.assertEqual((whole["outcome"], whole["numbers"], whole["card"]), (once["outcome"], once["numbers"], once["card"]))

    def test_a_measure_goes_on_too(self):
        item = {"repo": CONTROL, "issue": 5, "version": "a" * 16, "measure": {"measure": "standins", "findings": 4, "approved": 1}, "cases": [
            *({**c, "id": f"{c['id']}@{'b' * 12}", "set": "findings", "shown": {}} for c in CASES), {**case(5, "approved"), "shown": {}}]}
        ask = lambda _cfg, c, *_: [{"kind": "standin"}] if c["set"] == "findings" else []  # noqa: E731
        first = replay.score_measure(fx.cfg(), item, "key", ask=ask, more=self.left(3))
        self.assertEqual((first["kind"], first["outcome"], len(first["numbers"]["answers"])), ("measure", "part", 3))
        self.assertTrue(experiments.part_ok(first["numbers"]))
        with mock.patch.object(replay.measures, "scorecard", return_value="card"):
            done = replay.score_measure(fx.cfg(), {**item, "had": first["numbers"]["answers"]}, "key", ask=ask, more=self.left(2))
        self.assertEqual((done["outcome"], done["numbers"]["caught"]), ("kept", 4))

    def test_answers_of_another_shape_are_not_written(self):
        good = {"rubric": "a" * 16, "cases": ["app#1"], "answers": {"app#1": ["approve", "request_changes"]}}
        self.assertTrue(experiments.part_ok(good))
        self.assertTrue(experiments.part_ok({**good, "silent": {"app#2": 3}}))
        for bad in ({}, {**good, "rubric": "x"}, {**good, "cases": ["app#1 -->"]}, {**good, "answers": {"app#1": ["approve"]}}, {**good, "answers": {"app#1": ["approve", "unavailable"]}},
                    {**good, "answers": {"app#1": "a\nb"}}, {**good, "silent": {"app#1": 0}}, {**good, "silent": {"app#1": "many"}}, {**good, "silent": ["app#1"]}, {**good, "answers": {"@all#1": ["approve", "approve"]}}):
            self.assertFalse(experiments.part_ok(bad), bad)
            with self.assertRaises(ValueError):
                experiments.comment(CONTROL, 40, "a" * 16, "part", 7, bad)

    def test_the_lab_is_asked_for_a_case_s_notes_once_and_never_for_its_first_pass(self):
        """2026-12-27: before each of 16 questions the first pass ran out its seven minutes, in shadow."""
        import review
        cfg = dataclasses.replace(fx.cfg(), review_first_pass_model="lab-first", review_prefilter_model="lab-small")
        seen = []
        answer = json.dumps({"verdict": "approve", "risk": "low", "reasons": ["ok"], "reviewed_paths": [], "omitted_paths": [], "complete": True, "limitations": []})
        with mock.patch.object(review, "ask_first_pass", side_effect=AssertionError("asked for nothing")), \
                mock.patch.object(review, "ask_prefilter", side_effect=lambda *_: seen.append("notes") or "Look at line 3."), \
                mock.patch.object(review, "ask_gate", side_effect=lambda _cfg, text, *_a, **_k: seen.append("Look at line 3." in text) or ("ok", "", answer)):
            whole = {**TheScoring.item(TheScoring()), "today": TODAY + "{{BUSINESS}} {{ORG}} {{REPO}}", "candidate": "Changed. {{BUSINESS}} {{ORG}} {{REPO}}"}
            replay.score_experiment(cfg, {**whole, "cases": whole["cases"][:2]}, "key")
        self.assertEqual(seen, ["notes", True, True] * 2)

    def test_the_gate_of_a_replay_is_the_gate_of_a_review(self):
        """replay.gate_alone asks what review.gate_review asks after its notes, word for word, the second question too."""
        import re
        import review
        cfg = dataclasses.replace(fx.cfg(), review_prefilter_model="lab-small")
        good = json.dumps({"verdict": "approve", "risk": "low", "reasons": ["ok"], "reviewed_paths": [], "omitted_paths": [], "complete": True, "limitations": []})
        for answers in ([("ok", "", good)], [("ok", "", "no verdict"), ("ok", "again", good)], [("ok", "", "no verdict"), ("ok", "", "none")], [("error", "down", "")]):
            told = []
            for way in (lambda: review.gate_review(cfg, "The change.", "key"), lambda: replay.gate_alone(cfg, "The change.", {}, "key")):
                asked, left = [], list(answers)

                def gate(_cfg, text, _key, models=None, **_more):
                    asked.append((re.sub(r"[0-9a-f]{8,}", "TAG", text), models))
                    review.LAST_MODEL = "gpt-6.3-astra"
                    return left.pop(0)
                with mock.patch.object(review, "ask_prefilter", return_value="Look at line 3."), mock.patch.object(review, "ask_gate", gate):
                    status, _note, said = way()
                told.append((asked, status, said))
            self.assertEqual(told[0], told[1])
            self.assertEqual(len(told[1][0]), len(answers))

    def silent_on(self, *ids, only=None):
        """A gate that gives no verdict on these cases (on every case, with none named)."""
        def ask(cfg, case_, shown, template, key):
            self.asked.append(case_["id"])
            if (not ids or case_["id"] in ids) and (only is None or (template == TODAY) == (only == "today")):
                return "unavailable"
            return "approve" if template == TODAY and case_["id"] == "app#1" else "request_changes" if case_["set"] == "capability" else "approve"
        self.asked = []
        return ask

    def test_no_verdict_is_no_judgment(self):
        """2026-12-27: with every plan at its limit an experiment was dropped, and its ticket closed, though nobody had judged it."""
        item = TheScoring.item(TheScoring())
        down = replay.score_experiment(fx.cfg(), item, "key", ask=self.silent_on())
        self.assertEqual((down["outcome"], down["numbers"]["answers"], down["numbers"].get("silent"), down["same"]), ("part", {}, None, True))
        self.assertIn("no verdict came for 4 of its 4 cases, so it is not judged", down["card"])
        self.assertEqual(self.asked, ["app#1", "app#2", "app#3", "app#4"], "the other question of a case would be for nothing")
        for only in ("today", "change"):
            some = replay.score_experiment(fx.cfg(), item, "key", ask=self.silent_on("app#2", only=only))
            self.assertEqual((some["outcome"], sorted(some["numbers"]["answers"]), some["numbers"]["silent"]), ("part", ["app#1", "app#3", "app#4"], {"app#2": 1}))
            self.assertNotIn("same", some)
            self.assertNotIn("unavailable", json.dumps(some["numbers"]), "no verdict is never kept as an answer")
            self.assertTrue(experiments.part_ok(some["numbers"]))
        again = {**item, "had": some["numbers"]["answers"], "silent": some["numbers"]["silent"]}
        judged = replay.score_experiment(fx.cfg(), again, "key", ask=self.silent_on("none"))
        self.assertEqual((judged["outcome"], self.asked, judged["numbers"]["cases"]), ("kept", ["app#2", "app#2"], 4), "asked again, and only that one")

    def test_a_case_the_gate_never_answers_holds_an_experiment_three_runs(self):
        item = TheScoring.item(TheScoring())
        first = replay.score_experiment(fx.cfg(), item, "key", ask=self.silent_on("app#2"))
        item = {**item, "had": first["numbers"]["answers"]}
        quiet = replay.score_experiment(fx.cfg(), {**item, "silent": {"app#2": 2}}, "key", ask=self.silent_on())
        self.assertEqual((quiet["outcome"], quiet["numbers"]["silent"], quiet["same"]), ("part", {"app#2": 2}, True), "a gate that is down counts against no case")
        done = replay.score_experiment(fx.cfg(), {**item, "silent": {"app#2": 2}}, "key", ask=self.silent_on(), heard=True)
        self.assertEqual((done["outcome"], done["numbers"]["cases"]), ("kept", 3))
        whole = {**TheScoring.item(TheScoring()), "silent": {c["id"]: 9 for c in CASES if c["set"] == "capability"}}
        never = replay.score_experiment(fx.cfg(), whole, "key", ask=self.silent_on(*whole["silent"]))
        self.assertEqual(never["outcome"], "part", "with no verdict on what it is for, it is not judged however long it takes")

    def test_one_the_gate_is_silent_on_lets_the_others_go_first(self):
        version = experiments.fingerprint(RULE)
        parts = {(7, version): {"rubric": experiments.rubric_id(TODAY), "cases": ["app#1"], "answers": {}, "silent": {"app#1": 1}}}
        issues = [{"number": n, "body": body(), "state": "open"} for n in (7, 8, 9)]
        with mock.patch.object(replay, "read_cases", return_value=CASES), mock.patch.object(replay, "materials", return_value={}):
            self.assertEqual([i["issue"] for i in replay.experiment_inputs(fx.cfg(), None, None, NOW, issues, [], TODAY, parts=parts)], [8, 9])
            (one,) = replay.experiment_inputs(fx.cfg(), None, None, NOW, issues[:1], [], TODAY, parts=parts)
        self.assertEqual(one["silent"], {"app#1": 1})

    def test_a_run_whose_gate_is_down_writes_nothing_and_says_so(self):
        with mock.patch.object(replay, "ask_gate", side_effect=AssertionError):
            result, answer, asked, _said = self.run_job(1, 75, issues=(1,), says="unavailable")
        self.assertEqual((result["experiments"], len(asked)), ([], 8))
        self.assertIn("experiment #1 (no verdict came for 8 of its 8 cases, so it is not judged", answer)
        self.assertEqual((bool(result.get("skipped")), len(result["late"])), (False, 1))

    def test_ahead_of_the_plans_pace_it_runs_once_a_day_and_in_the_reserve_it_waits(self):
        job = types.SimpleNamespace(times=(clock(9, 20), clock(15, 20)))
        tz = ZoneInfo("America/Los_Angeles")
        morning, late, midday = (datetime(2026, 12, 28, h, m, tzinfo=tz) for h, m in ((9, 25), (15, 10), (15, 25)))
        for flag, runs in (("", (True, True, True)), ("plan_ahead", (True, True, False)), ("no_room+plan_ahead", (True, True, False)), ("no_room+plan_reserve", (False, False, False))):
            with self.subTest(flag=flag), mock.patch.dict(os.environ, {"SCHEDULE_FALLBACK": flag}):
                self.assertEqual(tuple(not schedule_steps.experiments_wait(job, now, tz) for now in (morning, late, midday)), runs)

    def test_a_run_that_waits_asks_nothing_and_says_so_after_two_days(self):
        why = schedule_steps.PLAN_FLAGS["plan_reserve"]
        result, answer, asked, said = self.run_job(1, 75, prepared={"waits": why, "since": ""})
        self.assertEqual((result["ok"], result["skipped"], result["experiments"], answer, asked, result["quiet"]), (True, True, [], "", [], why))
        self.assertIn(f"Nothing is asked this run: {why}", said)
        result, answer, asked, _said = self.run_job(1, 75, prepared={"waits": why, "since": "2026-12-25"})
        self.assertEqual((result["ok"], result.get("skipped"), asked), (True, None, []), "a digest, not a quiet run")
        self.assertIn(f"**Nothing has been scored since 2026-12-25:** {why}.", answer)

    def test_how_long_it_has_waited_is_read_from_the_planted_defects(self):
        def lines(hours):
            return [{"at": NOW - timedelta(hours=h)} for h in hours]
        for hours, since in (((), ""), ((90, 47), ""), ((90, 49), f"{NOW - timedelta(hours=49):%Y-%m-%d}")):
            with self.subTest(hours=hours), mock.patch.object(schedule_steps.defects, "lines", return_value=lines(hours)):
                self.assertEqual(schedule_steps.waited_since([], NOW), since)

    def test_a_case_with_nothing_to_compare_takes_no_place(self):
        """2026-12-27: most merged cases named no base, so an experiment of eight places was decided on two."""
        found = [case(1, "regression"), {**case(2, "regression"), "base": ""}, {**case(3, "capability"), "first_sha": ""}, case(4, "capability")]
        with mock.patch.object(replay.runtime, "ledger_comments", return_value=[]), mock.patch.object(replay.replaycases, "cases", return_value=found):
            self.assertEqual([c["id"] for c in replay.read_cases(fx.cfg(), None, NOW, 14)], ["app#1", "app#4"])

    def test_what_is_asked_one_by_one_keeps_what_it_has(self):
        rows = replay.score_outcomes(fx.cfg(), [{**case(n, "outcome"), "shown": {}} for n in (1, 2, 3)], "k", ask=lambda *_: "approve", template="t", more=self.left(2))
        self.assertEqual((rows["cases"], rows["missed"], rows["unavailable"]), (2, ["app#1", "app#2"], []))

    def run_job(self, seconds_each, minutes, issues=(1, 2), model="gpt-6.3-astra", says="approve", prepared=None):
        import review
        clock, asked = {"now": 1000.0}, []

        def ask(cfg, case_, shown, template, key):
            clock["now"] += seconds_each
            asked.append(clock["now"])
            review.ASKED.append({"model": model})
            return says
        items = [{**TheScoring.item(TheScoring()), "issue": n, "cases": [{**case(k, "capability"), "shown": {}} for k in range(1, 9)]} for n in issues]
        with tempfile.TemporaryDirectory() as area, mock.patch.object(replay.score_experiment, "__defaults__", (ask, replay._always, False)), \
                mock.patch.object(schedule_steps.time, "monotonic", lambda: clock["now"]), contextlib.redirect_stdout(io.StringIO()) as said:
            with open(os.path.join(area, experiments.FILE), "w", encoding="utf-8") as handle:
                json.dump({"schema": 1, "experiments": items, "measures": [], **(prepared or {})}, handle)
            result, answer = schedule_steps.run_experiments(fx.cfg(), area, "k", minutes)
        return result, answer, asked, said.getvalue()

    def test_it_begins_none_it_has_no_time_for_and_says_what_waits(self):
        result, answer, asked, _said = self.run_job(300, 75)
        self.assertEqual([(row["issue"], row["outcome"], len(row["numbers"]["answers"])) for row in result["experiments"]], [(1, "part", 5), (2, "part", 0)])
        self.assertIn("Not finished this run:** experiment #1 (5 of its 8 cases have their answers", answer)
        self.assertLess(asked[-1] - 1000, 75 * 60, "the last answer comes before the job's limit")
        self.assertEqual((result["ok"], bool(result.get("skipped")), len(result["late"])), (True, False, 2), "no quiet run, and the next one is not skipped as unchanged")

    def test_a_run_sends_the_chatgpt_plan_no_more_than_its_share(self):
        result, _answer, asked, said = self.run_job(10, 75)
        self.assertEqual(len(asked), schedule_steps.GPT_PER_RUN)
        self.assertEqual([(row["outcome"], len(row["numbers"].get("answers") or {})) for row in result["experiments"]], [("dropped", 0), ("part", 2)])
        self.assertIn("this run: 20 (at most about 20)", said)
        for other in ("hive", "copilot-gpt-6.2-sol"):
            self.assertEqual(len(self.run_job(10, 75, model=other)[2]), 32, "another plan's questions are not counted")

    def test_the_job_ends_by_the_limit_it_was_started_with(self):
        for given, minutes in (("180", 180), ("", 30), ("x", 30)):
            with mock.patch.dict(os.environ, {"IN_TIMEOUT_MINUTES": given}):
                self.assertEqual(schedule_steps.minutes_given(mock.Mock(limit=lambda _key: 30)), minutes)

    def test_a_job_s_own_minutes(self):
        cfg = mock.Mock(limit=lambda _key: 30)
        self.assertEqual(schedules.minutes_of(cfg, schedules.parse("experiments", JOB_TEXT)), 30)
        self.assertEqual(schedules.minutes_of(cfg, schedules.parse("experiments", JOB_TEXT.replace("may_file: 0\n", "may_file: 0\nminutes: 180\n"))), 180)
        for wrong in ("20", "241", "true", "'60'"):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse("experiments", JOB_TEXT.replace("may_file: 0\n", f"may_file: 0\nminutes: {wrong}\n"))


class TheFileStep(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo(CONTROL)
        self.gh.add_issue(CONTROL, 40)
        self.gh.items[CONTROL][0]["body"] = body()
        self.version = experiments.fingerprint(RULE)

    def record(self, outcome, **over):
        return {"repo": CONTROL, "issue": 40, "version": self.version, "outcome": outcome, "why": "w", "numbers": {"set": "capability"},
                "card": "### Experiment control#40: " + outcome, **over}

    def comments(self):
        return [(e[2], e[3]) for e in self.gh.log if e[0] == "comment"]

    def closed(self):
        return [(e[1], e[2], e[3]) for e in self.gh.log if e[0] == "close_issue"]

    def test_kept_is_a_line_and_a_scorecard(self):
        said = schedule_steps.file_experiments(fx.cfg(), self.gh, [self.record("kept")], 4_000_001, NOW)
        self.assertEqual(said, ["Experiment #40: kept."])
        (line, card) = self.comments()
        self.assertIn("<!-- agent-experiment repo=control issue=40 version=" + self.version + " outcome=kept run=4000001 -->", line[1])
        self.assertNotEqual(line[0], 40, "the line goes in the Experiments ledger")
        self.assertEqual(card[0], 40)
        self.assertIn("Kept: the planner starts it", card[1])
        self.assertEqual(self.closed(), [])

    def test_an_unfinished_one_is_a_line_alone(self):
        numbers = {"rubric": "a" * 16, "cases": ["app#1"], "answers": {"app#1": ["approve", "approve"]}}
        (said,) = schedule_steps.file_experiments(fx.cfg(), self.gh, [self.record("part", numbers=numbers)], 4_000_001, NOW)
        self.assertIn("not finished; its 1 answered case(s) are kept", said)
        ((number, line),) = self.comments()
        self.assertNotEqual(number, 40, "nothing on the ticket, which stays open")
        self.assertIn(" outcome=part run=4000001 -->", line)
        self.assertEqual(self.closed(), [])

    def test_dropped_is_closed_and_a_record_for_another_version_is_refused(self):
        schedule_steps.file_experiments(fx.cfg(), self.gh, [self.record("dropped")], 4_000_001, NOW)
        self.assertEqual(self.closed(), [(CONTROL, 40, "not_planned")])
        self.setUp()
        said = schedule_steps.file_experiments(fx.cfg(), self.gh, [self.record("kept", version="f" * 16), self.record("kept", repo="app")],
                                               4_000_001, NOW)
        self.assertTrue(all(line.startswith("::warning::") for line in said), said)
        self.assertEqual(self.comments(), [])


class ThePlanner(unittest.TestCase):
    JOB = None

    def setUp(self):
        self.job = schedules.parse("experiments", JOB_TEXT)
        self.gh = FakeGitHub()
        self.gh.add_repo(CONTROL)
        self.gh.add_issue(CONTROL, 40)
        self.gh.items[CONTROL][0]["body"] = body()

    def plan(self):
        return planner.build_plan(fx.gated_cfg(), self.gh, NOW, 2, [self.job])

    def test_an_experiment_waits_until_the_replay_suite_kept_it(self):
        p = self.plan()
        self.assertEqual([a for a in p["actions"] if a["type"] == "work" and a.get("repo") == CONTROL], [])
        (wait,) = [w for w in p["waiting"] if w["repo"] == CONTROL and w["number"] == 40]
        self.assertEqual(wait["kind"], "experiment")
        run = fx.schedule_run("experiments")
        line = experiments.comment(CONTROL, 40, experiments.fingerprint(RULE), "kept", run, {})
        self.gh.state_issue("Experiments", 12, [fx.comment(line, user=ACTIONS_BOT, at=fx.ago(minutes=20))])
        p = self.plan()
        self.assertEqual([w for w in p["waiting"] if w["repo"] == CONTROL and w["kind"] == "experiment"], [])
        self.assertEqual([(a["repo"], a["issue"]) for a in p["actions"] if a["type"] == "work"], [(CONTROL, 40)])

    def test_a_line_from_a_run_that_is_not_ours_counts_for_nothing(self):
        line = experiments.comment(CONTROL, 40, experiments.fingerprint(RULE), "kept", 99_999_999, {})
        self.gh.state_issue("Experiments", 12, [fx.comment(line, user=ACTIONS_BOT, at=fx.ago(minutes=20))])
        (wait,) = [w for w in self.plan()["waiting"] if w["repo"] == CONTROL and w["number"] == 40]
        self.assertEqual(wait["kind"], "experiment")


if __name__ == "__main__":
    unittest.main()


MEASURE = {"measure": "standins", "findings": 4, "approved": 2, "should": "flag at least half of the recorded stand-in findings and no approved change"}


def measure_body(found=MEASURE):
    return "### What\nThe stand-in check, measured.\n\n## Measure\n\n```json\n" + json.dumps(found) + "\n```\n"


def review(n, verdict, risk="medium", reasons=(), engine="gate", by=""):
    from agentlib import markers
    return markers.ReviewEntry("app", n, f"{n:040x}", verdict, risk, reasons=list(reasons), at=markers.parse_time(f"2026-12-01T{n:02d}:00:00Z"),
                               base="b" * 40, run=100 + n, engine=engine, by=by)


class Measures(unittest.TestCase):
    """ticket 600: the stand-in check (agentlib/standins.py) scored by the
    experiments job on the gate's recorded stand-in findings and its
    approvals (agentlib/measures.py)."""

    def test_the_block(self):
        from agentlib import measures
        self.assertEqual(measures.parse(measure_body()), MEASURE)
        for bad in ({**MEASURE, "findings": 65}, {**MEASURE, "approved": 0}, {**MEASURE, "measure": "other"}, {**MEASURE, "findings": True},
                    {k: v for k, v in MEASURE.items() if k != "should"}, {**MEASURE, "extra": 1}):
            self.assertIsNone(measures.parse(measure_body(bad)), bad)
        self.assertIsNone(measures.parse(body()), "an experiment is not a measure")
        self.assertIsNone(experiments.parse(measure_body()), "a measure is not an experiment")
        self.assertNotEqual(measures.fingerprint(MEASURE), measures.fingerprint({**MEASURE, "findings": 5}))

    def test_the_cases_are_the_gates_own_verdicts(self):
        from agentlib import measures
        standin = "[new] Stand-in more generous than the real thing: `tests/fake.py:3` accepts any route."
        entries = [review(1, "request_changes", reasons=[standin]), review(2, "request_changes", reasons=["[new] Something else."]),
                   review(3, "approve", "low"), review(4, "approve", "medium"), review(5, "approve", "low", by="citation_rule"),
                   review(6, "request_changes", reasons=[standin], engine="standins"), review(7, "request_changes", reasons=[standin]),
                   review(8, "approve", "low"), review(9, "approve", "low")]
        flagged, clean = measures.standin_cases(entries, 4, 2)
        self.assertEqual([c["issue"] for c in flagged], [7, 1], "newest first; never a check before the gate")
        self.assertEqual([c["issue"] for c in clean], [9, 8], "low risk, by the gate's own word, at most two")
        self.assertEqual(flagged[0]["commit"], f"{7:040x}")

    def test_passed_on_half_the_findings_and_no_approved_change(self):
        from agentlib import measures

        def results(caught, false):
            out = {f"f{n}": {"set": "findings", "flagged": n < caught} for n in range(4)}
            out.update({f"a{n}": {"set": "approved", "flagged": n < false} for n in range(2)})
            return out

        self.assertEqual(measures.decide(MEASURE, results(2, 0))[0], "kept")
        self.assertEqual(measures.decide(MEASURE, results(1, 0))[0], "dropped")
        self.assertEqual(measures.decide(MEASURE, results(4, 1))[0], "dropped")
        outcome, why, numbers = measures.decide(MEASURE, {"f": {"set": "findings", "flagged": True}})
        self.assertEqual(outcome, "dropped")
        self.assertIn("too few cases", why)
        self.assertEqual((numbers["caught"], numbers["false_hits"]), (1, 0))

    def test_the_replay_asks_the_check_on_each_case(self):
        cases = [{"id": f"app#{n}", "set": "findings" if n < 4 else "approved", "repo": "app", "issue": n, "shown": {"changed": ["tests/t.py"]}}
                 for n in range(6)]
        item = {"repo": CONTROL, "issue": 41, "version": "a" * 16, "measure": MEASURE, "cases": cases}
        hit = {"kind": "standin", "path": "tests/t.py", "line": 1, "why": "w", "real": "none"}
        answers = {0: [hit], 1: [hit], 2: [{**hit, "kind": "weakened"}], 3: None, 4: [], 5: []}
        scored = replay.score_measure(fx.cfg(), item, "key", ask=lambda cfg, case, shown, key: answers[case["issue"]], workers=2)
        self.assertEqual((scored["outcome"], scored["numbers"]["silent"], len(scored["numbers"]["answers"])), ("part", {"app#3": 1}, 5), "one is asked again")
        self.assertEqual(replay.score_measure(fx.cfg(), item, "key", ask=lambda *_: None)["same"], True, "a model that answers nothing says nothing of a case")
        scored = replay.score_measure(fx.cfg(), {**item, "silent": {"app#3": 2}}, "key", ask=lambda cfg, case, shown, key: answers[case["issue"]], workers=2)
        self.assertEqual((scored["kind"], scored["outcome"]), ("measure", "kept"))
        self.assertEqual(scored["numbers"]["findings"], 3, "a case the model did not answer is left out")
        self.assertEqual((scored["numbers"]["caught"], scored["numbers"]["false_hits"]), (2, 0), "a weakened test is not a stand-in")
        self.assertIn("Measure control#41: passed", scored["card"])

    def test_filed_as_a_line_and_a_scorecard_and_never_closed(self):
        from agentlib import measures
        gh = FakeGitHub()
        gh.add_repo(CONTROL)
        gh.add_issue(CONTROL, 41)
        gh.items[CONTROL][0]["body"] = measure_body()
        record = {"kind": "measure", "repo": CONTROL, "issue": 41, "version": measures.fingerprint(MEASURE), "outcome": "dropped", "why": "w",
                  "numbers": {"caught": 1}, "card": "### Measure control#41: not passed"}
        said = schedule_steps.file_experiments(fx.cfg(), gh, [record], 4_000_001, NOW)
        self.assertEqual(said, ["Experiment #41: dropped."])
        self.assertEqual([e for e in gh.log if e[0] == "close_issue"], [], "a measure's ticket stays open for a person")
        card = [e[3] for e in gh.log if e[0] == "comment" and e[2] == 41]
        self.assertIn("Measured: the numbers above are the result", card[0])
        self.assertIn("outcome=dropped", [e[3] for e in gh.log if e[0] == "comment" and e[2] != 41][0])


class MeasureInputs(unittest.TestCase):
    def test_a_measure_ticket_gets_its_cases_once_per_version(self):
        from unittest import mock

        from agentlib import markers, measures, verdict
        standin = "[new] Stand-in more generous than the real thing: `tests/fake.py:3` accepts any route."
        lines = [{"body": verdict.render_ledger_comment({"verdict": "request_changes", "risk": "medium", "error": "", "reasons": [standin]},
                                                        "app", 1, f"{1:040x}", "gate", run=101, base="b" * 40),
                  "user": {"login": ACTIONS_BOT}, "created_at": "2026-12-01T01:00:00Z"},
                 {"body": verdict.render_ledger_comment({"verdict": "approve", "risk": "low", "error": "", "reasons": ["fine"]},
                                                        "app", 2, f"{2:040x}", "gate", run=102, base="b" * 40),
                  "user": {"login": ACTIONS_BOT}, "created_at": "2026-12-01T02:00:00Z"}]
        shown = {"title": "t", "body": "b", "diff": "x" * 70_000, "changed": ["tests/fake.py"]}
        issue = {"number": 41, "body": measure_body(), "state": "open"}
        asked = []
        with mock.patch.object(replay.runtime, "ledger_comments", lambda *a, **k: lines), \
                mock.patch.object(replay, "materials", lambda gh, org, case: asked.append(replaycases_expected(case)) or shown):
            (item,) = replay.measure_inputs(fx.cfg(), None, None, NOW, [issue], [])
        self.assertEqual([c["set"] for c in item["cases"]], ["findings", "approved"])
        self.assertEqual(asked, [("b" * 40, f"{1:040x}"), ("b" * 40, f"{2:040x}")], "each case's own base and commit")
        self.assertEqual(len(item["cases"][0]["shown"]["diff"]), replay.MEASURE_DIFF_CHARS)
        ledger = [{"repo": CONTROL, "issue": 41, "version": measures.fingerprint(MEASURE), "outcome": "dropped"}]
        with mock.patch.object(replay.runtime, "ledger_comments", lambda *a, **k: lines):
            self.assertEqual(replay.measure_inputs(fx.cfg(), None, None, NOW, [issue], ledger), [], "a scored version is not measured again")
        del markers


def replaycases_expected(case):
    from agentlib import replaycases
    base, commit, _ = replaycases.expected(case)
    return base, commit
