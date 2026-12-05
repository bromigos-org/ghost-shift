"""Scout ideas as scored experiments (agentlib/experiments.py):
an idea that changes how the reviewer judges comes with its change and the
replay set it should improve; the experiments job replays the real cases
with and without it and keeps it only when it scores better; the ticket
gets the numbers, a dropped one is closed, and the planner starts an
experiment only once the ledger says kept.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import os
import sys
import unittest

import fake_github as fx
from fake_github import ACTIONS_BOT, CONTROL, NOW, FakeGitHub

from agentlib import experiments, planner, schedules, ticketstyle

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
    """EXAMPLE-600: the stand-in check (agentlib/standins.py) scored by the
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
