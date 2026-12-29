"""A trial a ghost asks for (agentlib/ghosttrials.py; docs/schedules.md, "A
trial a ghost asks for"): what may be asked, how the experiments job scores
it, and that the ghost learns four counts and never a case.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

from datetime import timedelta
import json
import os
import sys
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, CONTROL, NOW, FakeGitHub

from agentlib import config, ghosttrials

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import replay  # noqa: E402
import schedule as schedule_steps  # noqa: E402

PROMPT = {"kind": "prompt", "target": "prompts/review.md", "find": "", "replace": "Cite the test.", "set": "capability", "cases": 6, "why": "It misses untested fixes."}
MODEL = {"kind": "model", "model": "new-model", "against": "gate", "set": "all", "cases": 6, "why": "Is it better?"}
ALLOWED = ("gate-model", "new-model")
TODAY = "You review a change.\n"


def case(n, set_="capability"):
    # A capability case's right answer is to send it back, a regression case's to approve it (replaycases.expected).
    return {"id": f"app#{n}", "repo": "app", "issue": n, "pr": 100 + n, "set": set_, "merged_sha": "a" * 40, "base": "b" * 40, "first_sha": "c" * 40,
            "first_base": "d" * 40, "second": "", "merged_at": "2026-11-20", "shown": {"title": "t", "body": "b", "diff": "d", "changed": ["x.py"]}}


CASES = [case(1), case(2), case(3), case(4), case(5, "regression"), case(6, "regression")]
RIGHT = {c["id"]: "request_changes" if c["set"] == "capability" else "approve" for c in CASES}
SCORED = {"counts": {"both": 3, "today": 0, "change": 2, "neither": 1}, "outcome": "kept", "asked": 6, "calls": 12, "tokens": {"input": 9000, "output": 700, "cached": 4000}}


def cfg(**changes):
    made = fx.cfg()
    for name, value in {"ghost_trials": True, "review_gate_model": "gate-model", "review_trial_models": ("new-model",), **changes}.items():
        object.__setattr__(made, name, value)
    return made


def said(line, minutes, user=ACTIONS_BOT):
    return fx.comment(line, user=user, at=fx.ago(minutes=minutes))


class TheRequest(unittest.TestCase):
    def test_both_kinds_are_read_whole(self):
        for request in (PROMPT, MODEL):
            self.assertEqual(ghosttrials.parse(json.dumps(request), ALLOWED), (request, ""))

    def test_anything_else_is_refused_in_words(self):
        for wrong, word in (({**MODEL, "model": "another-company/model"}, "already uses"), ({**PROMPT, "target": "prompts/work-new.md"}, "cases of its own"),
                            ({**PROMPT, "expected": {"app#1": "approve"}}, "exactly the keys"), ({**MODEL, "cases": 1}, "from 6 to 20"),
                            ({**MODEL, "cases": True}, "from 6 to 20"), ({**MODEL, "against": "me"}, "one of gate, second"), ({**PROMPT, "replace": " "}, "isn't empty"),
                            ({**PROMPT, "set": "mine"}, "one of"), ({**MODEL, "why": ""}, "`why`"), ([MODEL], "one object"), ({**MODEL, "kind": "run"}, "`kind`")):
            with self.subTest(wrong):
                request, why = ghosttrials.parse(json.dumps(wrong), ALLOWED)
                self.assertIsNone(request)
                self.assertIn(word, why)
        self.assertEqual(ghosttrials.parse("{", ALLOWED)[0], None)

    def test_the_models_are_the_companys_own(self):
        self.assertIn("new-model", ghosttrials.models(cfg()))
        self.assertNotIn("", ghosttrials.models(cfg()))

    def test_the_same_question_has_the_same_key_whatever_its_reason(self):
        self.assertEqual(ghosttrials.key(MODEL), ghosttrials.key({**MODEL, "why": "Other words."}))
        for other in ({**MODEL, "cases": 7}, {**MODEL, "against": "second"}, PROMPT):
            self.assertNotEqual(ghosttrials.key(MODEL), ghosttrials.key(other))

    def test_off_until_the_company_says_so_and_on_the_trial_repositories_first(self):
        self.assertFalse(fx.cfg().ghost_trials)
        made = cfg(ghost_trials="trial", trial_repos=("sandbox",))
        self.assertEqual([ghosttrials.enabled(made, "sandbox"), ghosttrials.enabled(made, "app"), ghosttrials.enabled(cfg(), "app"), ghosttrials.enabled(fx.cfg(), "app")],
                         [True, False, True, False])


class TheLedger(unittest.TestCase):
    def read(self, *entries):
        return ghosttrials.lines(list(entries), ACTIONS_BOT)

    def asked(self, request, minutes, run=1, issue=7, lead=False):
        return said(ghosttrials.asked_line("app", issue, request, run, lead), minutes)

    def scored(self, request, minutes, data=SCORED):
        return said(ghosttrials.scored_line(ghosttrials.key(request), data, 2), minutes)

    def test_a_request_waits_for_its_scorecard_and_is_asked_once(self):
        ledger = self.read(self.asked(MODEL, 60), self.asked(MODEL, 50, run=3, issue=8), self.asked(PROMPT, 40))
        self.assertEqual([line["issue"] for line in ghosttrials.due(ledger, NOW)], [7, 7], "two questions, each once, oldest first")
        ledger = self.read(self.asked(MODEL, 60), self.asked(MODEL, 50, run=3, issue=8), self.scored(MODEL, 30))
        self.assertEqual(ghosttrials.due(ledger, NOW), [])
        for run in (1, 3):
            line = ghosttrials.asked_by(ledger, run)
            self.assertEqual(ghosttrials.scored(ledger, line["key"], line["at"])["data"], SCORED, "one scorecard answers both")

    def test_a_scorecard_of_the_last_seven_days_answers_and_an_older_one_does_not(self):
        week = 7 * 24 * 60
        fresh = self.read(self.scored(MODEL, week - 60), self.asked(MODEL, 5))
        self.assertEqual(ghosttrials.due(fresh, NOW), [])
        old = self.read(self.scored(MODEL, week + 60), self.asked(MODEL, 5))
        self.assertEqual(len(ghosttrials.due(old, NOW)), 1)

    def test_one_that_waits_for_a_plan_is_asked_again_after_it(self):
        waits = said(ghosttrials.waits_line(ghosttrials.key(MODEL), NOW + timedelta(hours=1), "gate-model's plan has less than a tenth left", 2), 10)
        ledger = self.read(self.asked(MODEL, 60), waits)
        self.assertEqual(ghosttrials.due(ledger, NOW), [])
        self.assertIn("tenth", ghosttrials.waits(ledger, ghosttrials.key(MODEL), NOW)["why"])
        self.assertEqual(len(ghosttrials.due(ledger, NOW + timedelta(hours=2))), 1)

    def test_three_not_kept_go_to_the_lead_and_a_moved_ticket_may_ask_again(self):
        dropped = {**SCORED, "outcome": "dropped"}
        asks = [{**MODEL, "cases": n} for n in (6, 7, 8)]
        entries = [e for n, a in enumerate(asks) for e in (self.asked(a, 100 - 10 * n, run=n + 1), self.scored(a, 95 - 10 * n, dropped))]
        self.assertTrue(ghosttrials.to_lead(self.read(*entries), "app", 7))
        self.assertFalse(ghosttrials.to_lead(self.read(*entries), "app", 8), "another ticket's")
        self.assertFalse(ghosttrials.to_lead(self.read(*entries[:4]), "app", 7), "two")
        kept = entries[:5] + [self.scored(asks[2], 75)]
        self.assertFalse(ghosttrials.to_lead(self.read(*kept), "app", 7), "the last was kept")
        moved = entries + [self.asked({**MODEL, "cases": 9}, 20, run=9, lead=True)]
        self.assertFalse(ghosttrials.to_lead(self.read(*moved), "app", 7))
        self.assertEqual(ghosttrials.due(self.read(*moved), NOW), [], "what went to the lead asks no model")

    def test_a_line_that_was_not_written_by_the_system_or_was_changed_is_none(self):
        line = ghosttrials.asked_line("app", 7, MODEL, 1)
        self.assertEqual(self.read(said(line, 5, user="somebody")), [])
        self.assertEqual(self.read(said(line.replace("new-model", "gate-model"), 5)), [], "its key says what was asked")
        with self.assertRaises(ValueError):
            ghosttrials.scored_line("a" * 16, {**SCORED, "wrong": ["app#1"]}, 2)

    def test_what_a_scored_record_may_say(self):
        self.assertIsNotNone(ghosttrials.record(SCORED))
        for bad in ({"outcome": "better"}, {"counts": {**SCORED["counts"], "app#1": 1}}, {"asked": 5}, {"asked": 21}, {"calls": -1}, {"tokens": {"words": 1}},
                    {"counts": {"both": 5, "today": 1, "change": 0, "neither": 0}}, {"counts": {"both": 0, "today": 0, "change": 0, "neither": 0}}):
            self.assertIsNone(ghosttrials.record({**SCORED, **bad}), bad)


class Scoring(unittest.TestCase):
    def score(self, request, answers, cases=CASES, **more):
        """`answers`: (case, side model, rubric) -> (verdict, tokens, plan's reset)."""
        self.asked = []

        def ask(_cfg, item, side, _key):
            self.asked.append((item["id"], *side))
            return answers(item, *side)
        return replay.score_trial(cfg(), {"key": ghosttrials.key(request), "request": request, "today": TODAY, "cases": cases}, "k",
                                  more.pop("seconds", 600), ask=ask, now=NOW, **more)

    def test_a_better_prompt_is_kept_and_only_counts_come_out(self):
        def answers(item, model, rubric):
            right = RIGHT[item["id"]] if rubric != TODAY or item["set"] == "regression" or item["issue"] == 1 else "approve"
            return right, {"input": 100, "output": 5, "odd": 1}, None
        got = self.score(PROMPT, answers)
        self.assertEqual(got["scored"], {"counts": {"both": 3, "today": 0, "change": 3, "neither": 0}, "outcome": "kept", "asked": 6, "calls": 12,
                                         "tokens": {"input": 1200, "output": 60}})
        self.assertIsNotNone(ghosttrials.record(got["scored"]))
        self.assertEqual({model for _case, model, _rubric in self.asked}, {"gate-model"}, "both sides on one model")
        self.assertIn("Cite the test.", self.asked[1][2])
        for words in (ghosttrials.card(PROMPT, got["scored"]), json.dumps(got)):
            for item in CASES:
                self.assertNotIn(item["id"], words)

    def test_a_model_is_asked_alone_beside_the_seat(self):
        got = self.score(MODEL, lambda item, model, rubric: ("approve", {}, None))
        self.assertEqual(got["scored"]["outcome"], "dropped", "no better is not kept")
        self.assertEqual([entry[1:] for entry in self.asked[:2]], [("gate-model", TODAY), ("new-model", TODAY)])

    def test_a_plan_that_is_nearly_used_up_makes_it_wait_after_one_call(self):
        resets = int((NOW + timedelta(days=2)).timestamp())
        got = self.score(MODEL, lambda *a: ("approve", {}, resets))
        self.assertEqual((len(self.asked), got["waits"]), (1, ghosttrials.markers.iso(NOW + timedelta(days=2))))
        self.assertIn("less than a tenth", got["why"])

    def test_once_begun_it_is_finished(self):
        resets, seen = int((NOW + timedelta(days=2)).timestamp()), []

        def answers(item, *_side):
            seen.append(item)
            return RIGHT[item["id"]], {}, resets if len(seen) > 3 else None
        self.assertEqual(self.score(MODEL, answers)["scored"]["calls"], 12)

    def test_a_model_that_answers_nobody_is_tried_again_and_scores_nothing(self):
        got = self.score(MODEL, lambda item, model, rubric: ("unavailable" if model == "new-model" else "approve", {}, None))
        self.assertIn("only 0 of 6", got["why"])

    def test_no_case_is_begun_after_its_time(self):
        ticks = iter(range(0, 10_000, 100))
        got = self.score(MODEL, lambda item, *_: (RIGHT[item["id"]], {}, None), cases=CASES + [case(7), case(8)], seconds=650, clock=lambda: next(ticks))
        self.assertEqual((got["scored"]["asked"], got["scored"]["calls"]), (6, 12))
        self.assertIn("on 6 past reviews", ghosttrials.card(MODEL, got["scored"]))

    def test_a_change_that_no_longer_fits_waits_and_asks_nobody(self):
        got = self.score({**PROMPT, "find": "Not there.", "replace": "x"}, None)
        self.assertEqual((self.asked, "waits" in got), ([], True))

    def test_the_real_question_is_asked_of_one_model_with_the_changed_rubric_alone(self):
        import review as reviewing
        from unittest import mock
        prompts_seen = []

        def gate(_cfg, text, _key, models, **_more):
            prompts_seen.append((text, models))
            reviewing.LAST_TOKENS.update(input=10)
            reviewing.LAST_PLAN[:] = [{"window": "seven_day", "utilization": 0.95, "resets_at": 1_800_000_000, "status": "allowed_warning"}]
            return "ok", "", json.dumps({"verdict": "approve", "reasons": ["Fine."], "risk": "low", "reviewed_paths": ["x.py"], "omitted_paths": [], "complete": True, "limitations": []})
        with mock.patch.object(reviewing, "ask_gate", gate):
            verdict, tokens, until = replay.ask_side(cfg(), CASES[0], ("gate-model", replay.prompts.load_template("review.md") + "THE CHANGED RUBRIC\n"), "k")
        reviewing.LAST_PLAN[:] = []
        self.assertEqual((verdict, tokens, until), ("approve", {"input": 10}, 1_800_000_000))
        ((text, models),) = prompts_seen
        self.assertEqual(models, ("gate-model",))
        self.assertIn("THE CHANGED RUBRIC", text)
        self.assertNotIn("THE CHANGED RUBRIC", replay.prompts.load_template("review.md"), "today's rubric is back")


class Filed(unittest.TestCase):
    """The file step, which trusts nothing the model's job says."""

    def setUp(self):
        # The step runs on main, and a line counts when its run did too. CI's own branch is another: the pull request's, or the merge line's.
        self.enterContext(mock.patch.dict(os.environ, {"GITHUB_REF_NAME": "main"}))
        self.gh = FakeGitHub()
        self.gh.add_repo(CONTROL)
        self.work = fx.work_run("app", 7)
        self.gh.state_issue(ghosttrials.TITLE, 12, [said(ghosttrials.asked_line("app", 7, MODEL, self.work), 20)])

    def file(self, *records, made=None):
        self.gh.log.clear()
        out = schedule_steps.file_trials(made or cfg(), self.gh, list(records), 4_000_001, NOW)
        return out, [entry[3] for entry in self.gh.log if entry[0] == "comment"]

    def test_a_scorecard_is_written_for_a_request_that_waits(self):
        out, wrote = self.file({"key": ghosttrials.key(MODEL), "scored": SCORED})
        self.assertEqual(out, [f"Trial {ghosttrials.key(MODEL)}: kept."])
        self.assertIn("agent-trial what=scored", wrote[0])

    def test_nothing_else_is(self):
        for bad in ({"key": "f" * 16, "scored": SCORED}, {"key": ghosttrials.key(MODEL), "scored": {**SCORED, "wrong": ["app#1"]}}, {"key": ghosttrials.key(MODEL)}, "x",
                    {"key": ghosttrials.key(MODEL), "waits": "soon", "why": "w"}):
            out, wrote = self.file(bad)
            self.assertEqual(wrote, [], bad)
            self.assertIn("::warning::", out[0])
        self.assertEqual(self.file({"key": ghosttrials.key(MODEL), "scored": SCORED}, made=fx.cfg())[1], [], "off")

    def test_a_wait_is_never_for_longer_than_a_plans_week(self):
        _out, wrote = self.file({"key": ghosttrials.key(MODEL), "waits": "2030-01-01T00:00:00Z", "why": "w"})
        until = json.loads(wrote[0].splitlines()[2])["until"]
        self.assertEqual(until, ghosttrials.markers.iso(NOW + timedelta(days=8)))

    def test_a_request_from_another_workflow_or_branch_waits_for_nothing(self):
        for run in (fx.register(5_000_001, "ci.yml"), fx.register(5_000_002, "work.yml", branch="agent/issue-7"), fx.schedule_run("experiments"), 5_000_003):
            gh_lines = [said(ghosttrials.asked_line("app", 7, MODEL, run), 20)]
            self.gh.state_issue(ghosttrials.TITLE, 12, gh_lines)
            self.assertEqual(schedule_steps.trusted_trials(cfg(), self.gh, NOW), [])

    def test_the_step_on_another_branch_trusts_no_request(self):
        self.assertEqual(len(schedule_steps.trusted_trials(cfg(), self.gh, NOW)), 1)
        with mock.patch.dict(os.environ, {"GITHUB_REF_NAME": "agent/issue-7"}):
            self.assertEqual(schedule_steps.trusted_trials(cfg(), self.gh, NOW), [])


class TheSwitch(unittest.TestCase):
    def test_true_false_or_trial(self):
        text = fx.BUSINESS + "scope:\n  trial_repos: [sandbox]\n" if "scope:\n" not in fx.BUSINESS else fx.BUSINESS.replace("scope:\n", "scope:\n  trial_repos: [sandbox]\n", 1)
        self.assertFalse(config.parse(text).ghost_trials)
        for word, value in (("true", True), ("trial", "trial")):
            self.assertEqual(config.parse(text.replace("scope:\n", f"scope:\n  ghost_trials: {word}\n", 1)).ghost_trials, value)
        with self.assertRaises(config.ConfigError):
            config.parse(text.replace("scope:\n", "scope:\n  ghost_trials: soon\n", 1))


if __name__ == "__main__":
    unittest.main()
