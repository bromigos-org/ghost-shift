"""A run asks for a trial, waits and goes on with the scorecard
(agentlib/ghosttrials.py; docs/schedules.md, "A trial a ghost asks for"): the
finish job's request, the planner's start of the scoring and its un-parking,
and what the next attempt is told.

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta
import json
import os
from unittest import mock
import unittest

import fake_github as fx
from fake_github import ACTIONS_BOT, CONTROL, NOW, FakeGitHub
import test_ghost_trials as gt
import test_planner as tp
import test_rounds

from agentlib import config, ghosttrials, markers, planner, schedules, starts

work = test_rounds.work
KEY = ghosttrials.key(gt.MODEL)


def on(made):
    return dataclasses.replace(made, ghost_trials=True, review_trial_models=("new-model",))


class TheRun(test_rounds.Replay):
    CASE = "acme-admin-475"

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {"GITHUB_REF_NAME": "main"}))      # a run is on main; CI's own branch is another
        load = config.load
        patch = mock.patch.object(work.config, "load", lambda *a, **k: on(load(*a, **k)))
        patch.start()
        self.addCleanup(patch.stop)

    def asks(self, run, inputs, text):
        """One attempt that commits, writes trial.json and stops."""
        return test_rounds.ParkedRun.blocked_run(self, run, inputs, text, file=ghosttrials.FILE)

    def lines(self):
        return ghosttrials.lines([c for (name, _n), cs in self.control.comment_map.items() if name == CONTROL for c in cs], ACTIONS_BOT)

    def on_ticket(self):
        return [e[3] for e in self.gh.did("comment") if e[2] == 7]

    def test_it_is_written_down_and_the_run_parked_with_its_work(self):
        done, _archive, _ver, _prep = self.asks(621, self.first_inputs(), json.dumps(gt.MODEL))
        (line,) = self.lines()
        self.assertEqual((line["what"], line["key"], line["repo"], line["issue"], line["run"]), ("asked", KEY, "app", 7, 621))
        self.assertEqual((done.get("keep"), done.get("keep_name")), ("true", "parked-app-7-1"))
        self.job(621, "finish", self.first_inputs(), "kept", KEPT_ID="6211")
        (parked,) = test_rounds.ParkedRun.parked_lines(self)
        self.assertEqual((parked["question"], parked["why"], parked["run"]), (0, "trial", 621))
        said = "\n".join(self.on_ticket())
        self.assertIn("parked on the trial it asked for", said)
        for private in ("new-model", gt.MODEL["why"]):
            self.assertNotIn(private, said, "a ticket anyone may read gets none of the request's words")

    def test_the_next_attempt_is_given_the_scorecard_and_reviewed_in_full(self):
        inputs = self.first_inputs()
        _done, archive, _ver, _prep = self.asks(621, inputs, json.dumps(gt.MODEL))
        self.job(621, "finish", inputs, "kept", KEPT_ID="6211")
        (line,) = test_rounds.ParkedRun.parked_lines(self)
        ledger = work.runtime.state_issue(self.control, fx.cfg(), ghosttrials.TITLE, ghosttrials.BODY, when=NOW)
        self.control.comment("acme", CONTROL, ledger["number"], ghosttrials.scored_line(KEY, gt.SCORED, fx.schedule_run("experiments")))
        prior = work.prior_text([line["run"]], line["archive"], line["sha256"], line["head"], line["base"], line["contract"])
        self.case = json.loads(json.dumps(test_rounds.CASES[self.CASE]))
        self.round_no = 1
        self.one_run(721, dict(inputs, attempt=1, round=2, prior=prior, reason="parked"), archive)
        author = self.prompts["author"][-1]
        self.assertIn("**Trial: kept.**", author)
        self.assertIn("| only the new one | 2 |", author)
        self.assertIn(work.TRIED_WORDS.strip(), author)
        self.assertNotIn("`inbox` tool", author)
        self.assertIn("No reviewer has seen these commits", self.prompts["gate"][-1])

    def test_a_scorecard_no_scheduled_run_wrote_is_not_shown(self):
        control, cfg = self.control, on(fx.cfg())
        ledger = [fx.comment(ghosttrials.asked_line("app", 7, gt.MODEL, fx.work_run("app", 7)), user=ACTIONS_BOT, at=fx.ago(minutes=41))]
        run = ghosttrials.lines(ledger, ACTIONS_BOT)[0]["run"]
        with mock.patch.object(work.runtime, "ledger_comments", lambda *a, **k: ledger):
            for forger, shown in ((fx.register(5_100_003, "ci.yml"), False), (fx.schedule_run("experiments"), True)):
                ledger[1:] = [fx.comment(ghosttrials.scored_line(KEY, gt.SCORED, forger), user=ACTIONS_BOT, at=fx.ago(minutes=5))]
                self.assertEqual(bool(work.trial_result(control, cfg, {"visibility": "private", "private": True}, run, NOW)), shown)

    def published(self, run, what, words, state):
        """One whole run on a public repository whose ticket had a trial: the
        verify job's answer is `state`; returns the pull requests opened."""
        ledger = [fx.comment(ghosttrials.asked_line("app", 7, gt.MODEL, fx.work_run("app", 7)), user=ACTIONS_BOT, at=fx.ago(minutes=41))]
        next(r for r in self.gh.repos if r["name"] == "app").update(visibility="public", private=False)
        real = work.runtime.ledger_comments
        self.case = json.loads(json.dumps(test_rounds.CASES[self.CASE]))
        step = self.case["rounds"][0]
        (step["author"] if what == "message" else step["author"].setdefault("out", {}))[what] = words
        step["gate"] = {**step.get("gate", {})}
        step.update(verify=state, verify_reason="the name of a model it had tried" if state == "refused" else "")
        with mock.patch.object(work.runtime, "ledger_comments", lambda gh, cfg, title, *a, **k: ledger if title == ghosttrials.TITLE else real(gh, cfg, title, *a, **k)):
            self.one_run(run, dict(self.first_inputs(), runner=fx.cfg().public_runner), None)
        return [e for e in self.gh.log if e[0] == "create_pull"]

    def test_a_public_pull_request_text_that_names_the_model_is_refused(self):
        self.assertEqual(self.published(631, "pr-body.md", "Moves the review to new-model.", "refused"), [])

    def test_a_commit_message_that_names_it_is_refused(self):
        self.assertEqual(self.published(632, "message", "Move to new-model", "refused"), [])

    def test_a_text_that_says_only_that_it_was_kept_goes_to_review(self):
        self.published(633, "pr-body.md", "It was tried, and the change was kept.", "review")

    def test_one_that_cannot_be_run_is_said_and_the_next_attempt_goes_on(self):
        done, *_rest = self.asks(621, self.first_inputs(), json.dumps({**gt.MODEL, "model": "somebody/else"}))
        (refused,) = self.lines()
        self.assertEqual((refused["what"], refused["data"]["kind"], done.get("keep_name")), ("refused", "model", None))
        self.assertNotIn("somebody/else", json.dumps(refused["data"]), "never what the request said")
        self.assertIn("`model` is one the company already uses", "\n".join(self.on_ticket()))
        self.assertNotIn(("add_labels", "app", 7, ("agent-blocked",)), self.gh.log)

    def test_the_next_brief_says_what_was_wrong_and_from_the_second_shows_one_that_is_right(self):
        def brief(*texts, inputs={"repo": "app", "issue": 7}, asked=False):
            ledger = [fx.comment(ghosttrials.refused_line("app", 7, text, ghosttrials.parse(text, ("new-model",))[1], fx.work_run("app", 7)), user=ACTIONS_BOT, at=fx.ago(minutes=50 - n))
                      for n, text in enumerate(texts)]
            if asked:
                ledger.append(fx.comment(ghosttrials.asked_line("app", 7, gt.MODEL, fx.work_run("app", 7)), user=ACTIONS_BOT, at=fx.ago(minutes=5)))
            with mock.patch.object(work.runtime, "ledger_comments", lambda *a, **k: ledger):
                return work.trial_brief(self.control, on(fx.cfg()), inputs, NOW)
        few, no_json = json.dumps({**gt.MODEL, "cases": 2}), "not json"
        none, one, two = brief(), brief(few), brief(no_json, few)
        self.assertNotIn("couldn't be run", none)
        self.assertIn("`cases` is a whole number from 6 to 20", one)
        self.assertNotIn("```json", one)
        self.assertIn("Your last 2 requests", two)
        shown = two.split("```json\n")[1].split("\n```")[0]
        self.assertEqual(json.loads(shown)["kind"], "model")
        self.assertIsNotNone(ghosttrials.parse(shown, ghosttrials.models(on(fx.cfg())))[0], "the example itself is taken")
        prompt = brief(no_json, no_json).split("```json\n")[1].split("\n```")[0]
        self.assertIsNotNone(ghosttrials.parse(prompt, ())[0])
        self.assertNotIn("couldn't be run", brief(few, few, asked=True), "a good one since")
        self.assertNotIn("couldn't be run", brief(few, few, inputs={"repo": "app", "issue": 8}))

    def test_on_a_public_ticket_the_reason_is_only_in_the_brief(self):
        """The reason lists the company's models."""
        with mock.patch.object(work.ledgerwrite, "append") as written:
            said = work.ask_trial(self.control, on(fx.cfg()), {"repo": "app", "issue": 7}, json.dumps({**gt.MODEL, "model": "x"}), NOW, public=True)
        self.assertEqual((said["state"], "new-model" in said["words"]), ("refused", False))
        self.assertIn("new-model", written.call_args.args[3])
        with mock.patch.object(work.ledgerwrite, "append", side_effect=RuntimeError("not written")):
            self.assertEqual(work.ask_trial(self.control, on(fx.cfg()), {"repo": "app", "issue": 7}, json.dumps(gt.MODEL), NOW)["state"], "refused")

    def test_a_fourth_after_three_not_kept_is_the_leads(self):
        ledger = [e for n in (6, 7, 8) for e in (
            fx.comment(ghosttrials.asked_line("app", 7, {**gt.MODEL, "cases": n}, 1), user=ACTIONS_BOT, at=fx.ago(minutes=90 - n)),
            fx.comment(ghosttrials.scored_line(ghosttrials.key({**gt.MODEL, "cases": n}), {**gt.SCORED, "outcome": "dropped"}, 2), user=ACTIONS_BOT, at=fx.ago(minutes=80 - n)))]
        real = work.runtime.ledger_comments
        with mock.patch.object(work.runtime, "ledger_comments", lambda gh, cfg, title, *a, **k: ledger if title == ghosttrials.TITLE else real(gh, cfg, title, *a, **k)):
            done, *_rest = self.asks(621, self.first_inputs(), json.dumps({**gt.MODEL, "cases": 9}))
        self.assertEqual([line["what"] for line in self.lines()], ["lead"])
        self.assertIsNone(done.get("keep_name"), "it waits for nothing by itself")
        self.assertIn("VECTOR says whether another makes sense", "\n".join(self.on_ticket()))
        self.assertIn(("add_labels", "app", 7, ("agent-blocked",)), self.gh.log)


class ThePlanner(unittest.TestCase):
    parked = tp.ParkedRuns.parked
    SHA256, CONTRACT = tp.ParkedRuns.SHA256, tp.ParkedRuns.CONTRACT

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(CONTROL)
        self.run = fx.work_run("app", 7)
        self.lead: dict = {}
        self.job = schedules.parse("experiments", __import__("test_experiments").JOB_TEXT.replace("when: daily 09:20,15:20", "when: daily 23:50"))
        self.epoch = (NOW - timedelta(hours=1)).strftime("%Y%m%dT%H%M%SZ")

    now = NOW

    def plan(self, *trials, made=None, runs=()):
        self.gh.add_issue("app", 7, labels=("agent-ready", "agent-blocked"), labeled_at=fx.ago(hours=1))
        self.gh.events[("app", 7)].append(fx.labeled("agent-blocked", tp.BOT, fx.ago(minutes=39)))
        self.gh.run_ledger(fx.started("app", 7, epoch=self.epoch, at=fx.ago(minutes=55)), self.parked(epoch=self.epoch, question=0, why="trial"), *runs)
        self.gh.state_issue(ghosttrials.TITLE, 13, list(trials))
        return planner.build_plan(made or on(fx.cfg()), self.gh, self.now, 2, [self.job], **self.lead)

    def started(self, p):
        """The job's starts for a trial; the stand-in fleet also catches up on a missed time."""
        return [a for a in tp.actions(p, "schedule") if "ghosts asked for" in a["why"]]

    def asked(self, run=None, repo="app"):
        return fx.comment(ghosttrials.asked_line(repo, 7, gt.MODEL, run or self.run), user=ACTIONS_BOT, at=fx.ago(minutes=41))

    def scored(self, run=None):
        return fx.comment(ghosttrials.scored_line(KEY, gt.SCORED, run or fx.schedule_run("experiments")), user=ACTIONS_BOT, at=fx.ago(minutes=5))

    def test_the_scoring_job_starts_for_it_at_once(self):
        p = self.plan(self.asked())
        (start,) = self.started(p)
        self.assertEqual((start["id"], "wait to be scored" in start["why"]), ("experiments", True))
        self.assertIn("waits for a trial it asked for", tp.waiting(p, number=7)[0]["why"])
        self.assertEqual(tp.actions(p, "unpark"), [])

    def test_a_job_that_ran_for_it_and_wrote_nothing_is_not_started_again_at_once(self):
        for minutes, times in ((20, 0), (45, 1)):
            self.setUp()
            start = fx.comment(starts.stamped(starts.schedule_start_marker("experiments", 1, 9), "schedule", "a" * 32, {"schedule": "experiments"}, "x"),
                               user=ACTIONS_BOT, at=fx.ago(minutes=minutes))
            self.assertEqual(len(self.started(self.plan(self.asked(), runs=(start,)))), times)

    def test_it_costs_no_call_while_it_waits_and_one_for_a_scorecard(self):
        """The tick is short of GitHub's calls: two of ledger lines by runs it doesn't know, and one call."""
        def asks(*trials, listed=()):
            self.setUp()
            seen = []
            real_one, real_list = self.gh.workflow_run, self.gh.workflow_runs
            self.gh.runs = [*self.gh.runs, *listed]
            self.gh.workflow_run = lambda o, n, run: seen.append(run) or real_one(o, n, run)
            self.gh.workflow_runs = lambda o, n, workflow=None, created=None: (seen.append(workflow) if workflow else None) or real_list(o, n, workflow, created)
            p = self.plan(*trials)
            return [run for run in seen if run not in (self.run, None) and run not in before], tp.actions(p, "unpark"), self.started(p)
        before = set()
        before = set(asks()[0])         # what this plan asks with no trial at all
        others = [fx.comment(ghosttrials.asked_line("app", n, {**gt.MODEL, "cases": n}, fx.work_run("app", n)), user=ACTIONS_BOT, at=fx.ago(minutes=50)) for n in (8, 9, 10)]
        seen, unparked, started = asks(self.asked(), *others)
        self.assertEqual((seen, unparked, len(started)), ([], [], 1))
        run = fx.schedule_run("experiments")
        seen, unparked, _ = asks(self.asked(), *others, self.scored(run))
        self.assertEqual((seen, len(unparked)), ([run], 1))
        fake, real = 5_100_003, fx.schedule_run("experiments")
        cards = (fx.comment(ghosttrials.scored_line(KEY, gt.SCORED, fake), user=ACTIONS_BOT, at=fx.ago(minutes=9)), self.scored(real))
        for minute, run, times in ((0, fake, 0), (1, real, 1)):
            with mock.patch.object(ThePlanner, "now", NOW + timedelta(minutes=minute)):
                seen, unparked, _ = asks(self.asked(), *cards)
            self.assertEqual((seen, len(unparked)), ([run], times), "one call a tick, and not always for the same card")

    def test_the_scorecard_carries_the_ticket_on(self):
        p = self.plan(self.asked(), self.scored())
        (unpark,) = tp.actions(p, "unpark")
        self.assertEqual((unpark["run"], unpark["question"], unpark["refund"]), (self.run, 0, True))
        self.assertEqual(self.started(p), [])

    def test_a_scorecard_by_anything_but_the_scheduled_job_counts_for_nothing(self):
        for run in (fx.register(5_100_001, "ci.yml"), 5_100_002, self.run):
            self.setUp()
            self.assertEqual(tp.actions(self.plan(self.asked(), self.scored(run)), "unpark"), [])

    def test_a_wait_for_the_plan_is_said_and_starts_nothing(self):
        waits = fx.comment(ghosttrials.waits_line(KEY, NOW + timedelta(hours=5), "gate-model's plan has less than a tenth left", fx.schedule_run("experiments")),
                           user=ACTIONS_BOT, at=fx.ago(minutes=5))
        p = self.plan(self.asked(), waits)
        self.assertEqual(self.started(p) + tp.actions(p, "unpark"), [])
        self.assertIn("less than a tenth left", tp.waiting(p, number=7)[0]["why"])

    def test_one_nobody_scored_for_a_day_goes_to_vector(self):
        import test_triage as tt
        policy = tt.policy(lead=True, extra="unstick:\n  enabled: true\n")
        self.lead = {"ghost_policy": {"policy": policy, "autostart": True}, "lead": {"policy": policy}}
        self.assertIn("carries on by itself", tp.waiting(self.plan(self.asked()), number=7)[0]["why"], "a trial just asked for waits")
        self.setUp()
        self.lead = {"ghost_policy": {"policy": policy, "autostart": True}, "lead": {"policy": policy}}
        with mock.patch.object(planner._Planner, "TRIAL_LATE_HOURS", 0):
            p = self.plan(self.asked())
        self.assertIn("VECTOR moves it on", tp.waiting(p, number=7)[0]["why"])
        self.assertEqual([e["class"] for e in p["unstick_queue"] if e["card"] == "app#7"], ["blocked"])

    def test_a_parked_run_whose_request_is_not_there_is_blocked_like_any_other(self):
        for trials in ((), (self.asked(repo="other"),)):
            self.setUp()
            p = self.plan(*trials)
            self.assertNotIn("carries on by itself", tp.waiting(p, number=7)[0]["why"])
            self.assertEqual(tp.actions(p, "unpark"), [])

    def test_off_it_reads_and_starts_nothing(self):
        p = self.plan(self.asked(), self.scored(), made=fx.cfg())
        self.assertEqual(self.started(p) + tp.actions(p, "unpark"), [])


class WhatItUsed(unittest.TestCase):
    def ledger(self):
        def line(text, minutes):
            return fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=minutes))
        return ghosttrials.lines([
            line(ghosttrials.scored_line(KEY, gt.SCORED, 1), 60 * 24 * 9),
            line(ghosttrials.asked_line("app", 7, gt.MODEL, 2), 90), line(ghosttrials.scored_line(KEY, gt.SCORED, 3), 60),
            line(ghosttrials.asked_line("app", 8, {**gt.MODEL, "cases": 8}, 4, lead=True), 30)], ACTIONS_BOT)

    def test_the_weeks_calls_and_tokens_are_summed(self):
        used = ghosttrials.used(self.ledger(), NOW)
        self.assertEqual((used["asked"], used["scored"], used["kept"], used["lead"], used["calls"]), (1, 1, 1, 1, gt.SCORED["calls"]))
        self.assertEqual(used["tokens"]["input"], gt.SCORED["tokens"].get("input", 0))
        self.assertEqual(used["tickets"], [("app#7", 1)])

    def test_the_retro_shows_them(self):
        said = "\n".join(ghosttrials.render_used(ghosttrials.used(self.ledger(), NOW)))
        self.assertIn("1 asked, 1 scored (1 kept), 1 sent to the lead", said)
        self.assertIn(f"{gt.SCORED['calls']} model calls", said)
        self.assertEqual(ghosttrials.render_used(ghosttrials.used([], NOW)), [])

    def test_a_public_ticket_is_told_to_keep_the_numbers_out_of_its_pull_request(self):
        self.assertIn("anyone can read it", ghosttrials.resumed(gt.MODEL, gt.SCORED, public=True))
        self.assertIn("Give its numbers", ghosttrials.resumed(gt.MODEL, gt.SCORED))


PROMPT = {"kind": "prompt", "target": "prompts/review.md", "find": "", "replace": "Send back a change whose new test would pass without the change itself.",
          "set": "capability", "cases": 12, "why": "missed tests"}


class WhatAPublicRepositoryMayNotLearn(unittest.TestCase):
    def ledger(self, request, scored=gt.SCORED):
        out = [fx.comment(ghosttrials.asked_line("app", 7, request, 2), user=ACTIONS_BOT, at=fx.ago(minutes=90))]
        if scored:
            out.append(fx.comment(ghosttrials.scored_line(ghosttrials.key(request), scored, 3), user=ACTIONS_BOT, at=fx.ago(minutes=60)))
        return ghosttrials.lines(out, ACTIONS_BOT)

    def test_a_models_name_however_it_is_written(self):
        ledger = self.ledger({**gt.MODEL, "model": "lab/new-model"}, None)
        for text in ("Moves to new-model.", "tried lab/new-model", "New Model does better", "use `NEW_MODEL`", "newmodel"):
            self.assertEqual(ghosttrials.tells(ledger, "app", 7, text), "the name of a model it had tried", text)
        for text in ("A new data model for the list.", "renewed models", "", "The change was tried and kept."):
            self.assertEqual(ghosttrials.tells(ledger, "app", 7, text), "", text)

    def test_a_prompts_name_and_its_text(self):
        ledger = self.ledger(PROMPT, None)
        self.assertEqual(ghosttrials.tells(ledger, "app", 7, "Follows review.md."), "the name of a prompt it had tried")
        for text in ("It now says: send back a change whose new test would pass", "SEND BACK, a change\nwhose new test"):
            self.assertEqual(ghosttrials.tells(ledger, "app", 7, text), "the text of a prompt it had tried", text)
        self.assertEqual(ghosttrials.tells(ledger, "app", 7, "Adds a new test that would fail without the change."), "")

    def test_its_numbers_in_figures_words_and_percent(self):
        ledger = self.ledger(gt.MODEL)
        four = gt.SCORED["counts"]
        both = four["both"]
        answered = sum(four.values())
        for text in (f"The trial was right on {both} of {answered}.", "The scorecard shows nine to seven.", f"It got {both} cases right, today's fewer",
                     f"| both | {both} |", f"Better: {round(100 * (both + four['change']) / answered)}% correct", f"It took {gt.SCORED['calls']} model calls",
                     f"{gt.SCORED['tokens']['input']:,} tokens in"):
            self.assertEqual(ghosttrials.tells(ledger, "app", 7, text), "the numbers of a trial", text)
        for text in ("One trial was run, and the change was kept.", "Fixes #12 and raises the timeout to 30 seconds.", "Python 3.12 and v2.4.0 both work",
                     "Handles 9999 cases"):
            self.assertEqual(ghosttrials.tells(ledger, "app", 7, text), "", text)

    def test_only_this_tickets_trials(self):
        ledger = self.ledger(gt.MODEL)
        self.assertEqual(ghosttrials.tells(ledger, "app", 8, "new-model"), "")
        self.assertEqual(ghosttrials.tells(ledger, "other", 7, "new-model"), "")

    def test_a_private_repository_and_trials_off_look_for_nothing_and_a_ledger_away_refuses(self):
        inputs, asked = {"repo": "app", "issue": 7}, self.ledger(gt.MODEL)
        public, private = {"name": "app", "visibility": "public"}, {"name": "app", "visibility": "private", "private": True}
        with mock.patch.object(work.runtime, "ledger_comments", lambda *a, **k: [fx.comment(ghosttrials.asked_line("app", 7, gt.MODEL, 2), user=ACTIONS_BOT, at=fx.ago(minutes=9))]):
            self.assertTrue(asked and work.trial_teller(None, on(fx.cfg()), inputs, public)("new-model"))
            self.assertEqual(work.trial_teller(None, on(fx.cfg()), inputs, private)("new-model"), "")
            self.assertEqual(work.trial_teller(None, fx.cfg(), inputs, public)("new-model"), "")

        def away(*a, **k):
            raise work.GitHubError(503, "GET", "x", "away")
        with mock.patch.object(work.runtime, "ledger_comments", away):
            self.assertIn("can't be read", work.trial_teller(None, on(fx.cfg()), inputs, public)("Anything"))


class TheLine(unittest.TestCase):
    def test_a_parked_line_waits_for_a_question_or_a_trial_never_both(self):
        def line(question, why):
            return markers.parked_marker("app", 7, fx.EPOCH, 1, 621, question, 9001, "e" * 64, "a" * 40, "b" * 40, "none", [621], why=why)
        self.assertIn(" q=trial ", line(0, "trial"))
        self.assertIn(" q=Q-4 ", line(4, ""))
        for question, why in ((0, ""), (4, "trial"), (0, "escalate")):
            with self.assertRaises(ValueError):
                line(question, why)
        forged = line(4, "escalate").replace("q=Q-4", "q=trial")
        self.assertEqual(markers.parked_entries([fx.comment(forged, user=ACTIONS_BOT)], ACTIONS_BOT), [])


if __name__ == "__main__":
    unittest.main()
