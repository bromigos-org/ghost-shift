"""A change more than one family wrote is judged by a third company's model
when one can (scripts/review.py `third_company_first`, `wrote_for`).

2026-12-22: of the 27 gate verdicts of one day on changes both Claude and GPT
had written, 25 were GPT's, because Claude had written last."""

from __future__ import annotations

import json
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW

import test_act_and_work as A
import test_claude_wait as W
import work
from agentlib import ledgerstore, markers, responses, runtime, verdict
from test_ledger_read import document
from agentlib import geminiapi
import review
import review_chain

DAILY, NEON, CARBON, GPT = W.DAILY, W.NEON, "gemini-4-carbon", "gpt-6.2-sol"
BOTH = ("claude", "gpt")
LINE = "Claude and GPT wrote this change. No model of another company gave this review: it is by GPT, not by the last writer (Claude)."


def runs(*lines):
    """The store's part of the Runs ledger: (family, kind) in order, for app#7 unless `issue` says another."""
    made = []
    for n, (family, kind, *issue) in enumerate(lines):
        body = markers.run_marker(kind, "app", issue[0] if issue else 7, fx.EPOCH, "new", 1, run=fx.TICK_RUN, family="" if family == "claude" else family,
                                  **({"round_": 2} if kind == "round" else {}))
        made.append({**fx.comment(body, user=fx.ACTIONS_BOT, at=markers.iso(NOW - timedelta(hours=3) + timedelta(minutes=n))), "id": 9001 + n,
                     "issue_url": "https://api.github.com/repos/acme/control/issues/3"})
    return document(made, 9000 + len(made))


class Order(unittest.TestCase):
    def test_gemini_judges_what_claude_and_gpt_wrote_and_gpt_only_after_it(self):
        self.assertEqual(review.gate_models(W.cfg(), "claude"), (GPT, NEON, CARBON), "one writer: as before")
        self.assertEqual(review.gate_models(W.cfg(), "claude", wrote=BOTH), (DAILY, CARBON, GPT, NEON))

    def test_only_routes_with_a_budget_of_their_own_move_to_the_front(self):
        """The Copilot plan's Gemini with no budget a day would cost the month's allowance: it keeps its place."""
        found = review.gate_models(W.cfg(), "claude", wrote=BOTH)
        self.assertGreater(found.index(NEON), found.index(GPT))
        self.assertTrue(geminiapi.is_paid(CARBON))
        self.assertEqual(review.gate_models(W.cfg(review_gpt_gate_daily=""), "claude", wrote=BOTH), (NEON, CARBON, GPT), "no such route: the list's own")

    def test_what_gpt_wrote_last_gets_no_bill_and_no_new_model(self):
        for high in (False, True):
            self.assertEqual(review.gate_models(W.cfg(), "gpt", high, BOTH), review.gate_models(W.cfg(), "gpt", high))

    def test_the_labs_model_never_moves_ahead_and_the_last_writer_never_judges(self):
        with_lab = W.cfg(review_gate_fallback_models=("hive", NEON, CARBON))
        self.assertEqual(review.gate_models(with_lab, "claude", wrote=BOTH), (DAILY, CARBON, GPT, "hive", NEON))
        for last, wrote in (("claude", BOTH), ("gpt", BOTH), ("lab", ("gpt", "lab")), ("claude", ("claude", "gpt", "lab"))):
            found = review.gate_models(with_lab, last, wrote=wrote)
            self.assertTrue(found)
            self.assertNotIn(last, [verdict.model_family(m, with_lab.review_model_families) for m in found], (last, wrote))

    def test_a_model_of_no_known_family_never_moves_ahead(self):
        found = review.gate_models(W.cfg(review_gpt_gate_daily="mystery-model"), "claude", wrote=BOTH)
        self.assertNotIn("mystery-model", found)

    def test_anything_but_two_known_writers_changes_nothing(self):
        for wrote in ((), None, ("gpt",), ("claude", "claude"), ("claude", "nobody"), "claude,gpt", {"claude": 1}, [["claude"], 3]):
            self.assertEqual(review.gate_models(W.cfg(), "claude", wrote=wrote), (GPT, NEON, CARBON), wrote)


class Writers(unittest.TestCase):
    def wrote(self, part, writer="claude", issue=7, subject=""):
        with mock.patch.object(runtime, "STORE_LEDGERS", {"runs": part} if part else {}), mock.patch.object(runtime, "now", lambda: NOW):
            return review.wrote_for(fx.cfg(), "app", issue, subject, writer)

    def test_the_runs_own_lines_name_the_writers(self):
        self.assertEqual(self.wrote(runs(("gpt", "start"), ("claude", "round"))), ["claude", "gpt"])
        self.assertEqual(self.wrote(runs(("gpt", "start")), "claude"), ["claude", "gpt"], "this run's own line may not be in the store yet")
        self.assertEqual(self.wrote(runs(("claude", "start"), ("claude", "round"))), [])
        self.assertEqual(self.wrote(runs(("gpt", "start", 8), ("claude", "start"))), [], "another ticket's")
        self.assertEqual(self.wrote(runs(("gpt", "start")), issue=0), [], "a builder's change has no ticket")

    def test_with_no_lines_from_the_lab_it_is_as_before_and_github_is_not_asked(self):
        self.assertEqual(self.wrote(None), [])
        old = runs(("gpt", "start"))
        old["complete"]["at"] = markers.iso(NOW - timedelta(days=9))
        self.assertEqual(self.wrote(old), [], "a copy too old to read")

    def test_a_reviews_fetch_step_reads_its_own_runs_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            def left(run):
                with open(os.path.join(folder, "ledgers.json"), "w") as handle:
                    json.dump({"schema": 2, "run": run, "job": "ledgers", "ledgers": {"runs": runs(("gpt", "start"))}}, handle)
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": folder, "GITHUB_RUN_ID": "77"}), mock.patch.object(runtime, "now", lambda: NOW), \
                    mock.patch.object(runtime, "STORE_LEDGERS", None):
                left(77)
                self.assertEqual(review.wrote_for(fx.cfg(), "app", 7, "", "claude"), ["claude", "gpt"])
                left(78)
                self.assertEqual(review.wrote_for(fx.cfg(), "app", 7, "", "claude"), [], "another run's file")
                left(77)
                with mock.patch.object(runtime, "STORE_LEDGERS", {}):
                    self.assertEqual(review.wrote_for(fx.cfg(), "app", 7, "", "claude"), [], "a step that refused its file reads none")


class Record(unittest.TestCase):
    def test_one_line_when_a_writer_of_part_of_it_judged_it(self):
        result = verdict.judged_by_writer(verdict.evaluate(fx.answer(), changed=fx.CHANGED), GPT, BOTH, "claude")
        for text in (verdict.render_ledger_comment(result, "app", 7, fx.SHA, "gate"), verdict.render_pr_comment(result, fx.SHA, "gate")):
            self.assertEqual(text.count(LINE), 1)
        self.assertEqual(len(markers.ledger_entries([fx.comment(verdict.render_ledger_comment(result, "app", 7, fx.SHA, "gate"), user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)), 1)

    def test_none_for_a_third_company_one_writer_or_no_verdict(self):
        good = verdict.evaluate(fx.answer(), changed=fx.CHANGED)
        for result in (verdict.judged_by_writer(good, NEON, BOTH, "claude"), verdict.judged_by_writer(good, GPT, ("claude",), "claude"),
                       verdict.judged_by_writer(verdict.evaluate("", "error", "x"), GPT, BOTH, "claude")):
            self.assertEqual(verdict.by_a_writer_line(result), "")

    def test_what_another_job_wrote_there_is_never_shown(self):
        for said in ("text", {"wrote": ["claude", "gpt"], "judge": "@someone", "last": "claude"}, {"wrote": "claude", "judge": "gpt", "last": "claude"},
                     {"wrote": ["claude", "gpt"], "judge": "gpt", "last": "<b>"}):
            self.assertEqual(verdict.by_a_writer_line({"judged_by_writer": said}), "", said)


class InTheWorkRun(A.Stages):
    """Verify, the gate and the record, as work.yml runs them."""

    def test_the_gate_asks_gemini_first_and_the_record_says_when_gpt_had_to(self):
        for served, said in ((DAILY, 0), (GPT, 1)):
            with self.subTest(served=served):
                self.control.log.clear()
                self.handoff(**{"pr-title.txt": "x"})
                with mock.patch.object(runtime, "STORE_LEDGERS", {"runs": runs(("gpt", "start"), ("claude", "round"))}), \
                        mock.patch.object(runtime, "now", lambda: NOW):
                    self.assertEqual(self.verify(), "review")
                asked = []

                def ask_gate(cfg, text, key, models=None, **more):
                    asked.append(models)
                    work.reviewing.LAST_MODEL = served
                    return "ok", "", fx.answer()

                tar = os.path.join(self.tmp.name, "review-in.tar")
                self.common(VERIFIED_HEAD=fx.SHA, VERIFIED_BASE=fx.TIP, REVIEW_GATEWAY_KEY="gateway-key-value", PROMPT_TAR=tar,
                            PROMPT_SHA256=self.outputs["prompt_sha256"], SECOND="false")
                with mock.patch.object(work.reviewing, "ask_gate", ask_gate), mock.patch.object(work.reviewing, "ask_prefilter", lambda *a: ""), \
                        mock.patch.object(work.reviewing, "ask_standins", lambda *a: ""), mock.patch.object(work.config, "load", lambda path=None: W.cfg()):
                    A.run_gate_then_review(self)
                self.assertEqual(asked, [(DAILY, CARBON, GPT, NEON)])
                self.assertEqual(sum(LINE in entry[3] for entry in self.control.did("comment")), said)


class InTheReview(W.TheStandIn):
    """The review of a pull request, fetch to report."""

    def test_the_gate_asks_gemini_first_and_the_record_says_when_gpt_had_to(self):
        os.environ["IN_AUTHOR_FAMILY"] = "claude"
        for broken, model, said in ((), DAILY, 0), ((DAILY, CARBON), GPT, 1):
            with self.subTest(model=model):
                self.control.log.clear()
                with mock.patch.object(review, "wrote_for", lambda *a: list(BOTH)):
                    review.fetch()
                self.assertEqual(json.loads(self.get("agent-review", "meta.json"))["wrote"], list(BOTH))
                real = review.ask_gate_model

                def ask(cfg, name, *args, **more):
                    return ("unavailable", "HTTP 429", "") if name in broken else real(cfg, name, *args, **more)

                with mock.patch.object(review, "ask_gate_model", ask):
                    self.review(wrote=list(BOTH))
                self.assertEqual(self.ledger_entries()[-1].model, model)
                self.assertEqual(sum(LINE in entry[3] for entry in self.control.did("comment")), said)


class AfterAnotherTestSpentGpt(InTheReview):
    """The same, with GPT's plan marked spent by a test before it in the same process: a review's test has its own list."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        spent = responses.SpentRoutes()
        spent.mark(GPT, 3600)
        patcher = mock.patch.object(review, "SPENT", spent)
        patcher.start()
        cls.addClassCleanup(patcher.stop)

    test_gpt_is_asked_all_the_same = InTheReview.test_the_gate_asks_gemini_first_and_the_record_says_when_gpt_had_to


class OnTheForge(unittest.TestCase):
    def test_home_takes_the_same_models_for_the_gates_word(self):
        words = {"gate-answer.json": json.dumps({"status": "ok", "note": "", "model": DAILY, "answer": fx.answer()}).encode()}
        meta = {"skip": "", "oversize": False, "issue": 7, "base": "b" * 40, "changed": fx.CHANGED, "second": False}
        for more, word in (({}, "unavailable"), ({"wrote": list(BOTH)}, "approve")):
            found = review_chain.settle(W.cfg(), {"author_family": "claude", "account": 0}, {**meta, **more}, words, None)
            self.assertEqual(found["result"]["verdict"], word, more)


def load_tests(loader, _tests, _pattern):
    """Only this file's own tests, not the ones its two bases bring."""
    suite = unittest.TestSuite()
    for case in (Order, Writers, Record, InTheWorkRun, InTheReview, AfterAnotherTestSpentGpt, OnTheForge):
        suite.addTests(case(name) for name in loader.getTestCaseNames(case) if name in vars(case))
    return suite


if __name__ == "__main__":
    unittest.main()
