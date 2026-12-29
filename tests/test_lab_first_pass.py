"""The lab's reject-only first pass (ticket 1550; business.yml
`review.first_pass_model`): before the paid gate, the lab's model may send a
change back for obvious breakage with a line quoted from the change, and
never approve one. Against a stand-in gateway; no network.

A send-back returns the change only once a pilot report passes
(ticket 1655, agentlib/firstpasspilot.py); without one the first pass is in
shadow and the gate reviews as before (class Shadow, below)."""

from __future__ import annotations

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fake_github as fx

import review
from agentlib import config, firstpasspilot, verdict
from test_first_pass_pilot import passing_report
from test_review_and_schedule import Gateway, finished, stream

DIFF = """Issue: keep the parser's limits.
diff --git a/tests/test_parser.py b/tests/test_parser.py
-        self.assertEqual(parse("x" * 5000), None)
+        pass  # flaky
"""
CHANGED = ["tests/test_parser.py"]


def chat(answer: dict, finish="stop") -> tuple:
    return 200, {"choices": [{"finish_reason": finish, "message": {"content": json.dumps(answer)}}]}


SENT_BACK = {"send_back": True, "category": "tests_weakened", "reason": "The limit's test is replaced by pass.",
             "quote": 'self.assertEqual(parse("x" * 5000), None)'}


class FirstPass(unittest.TestCase):
    def setUp(self):
        self.gateway = Gateway(self)
        self.gateway.replies[fx.cfg().review_gate_model] = [stream(finished(fx.answer()))]
        families = {**fx.cfg().review_model_families, "lab-model": "lab"}
        self.cfg = dataclasses.replace(fx.cfg(), review_gateway_url=self.gateway.url, review_first_pass_model="lab-model", review_prefilter_model="",
                                       review_model_families=families)
        # A passing pilot report for this company and the lab's model: send-backs return changes.
        self.pilot = Path(self.enterContext(tempfile.TemporaryDirectory())) / "first-pass-pilot.json"
        self.enterContext(mock.patch.object(firstpasspilot, "REPORT_PATH", self.pilot))
        self.pilot.write_text(json.dumps(passing_report(self.cfg.org, "lab-model")), encoding="utf-8")

    def gate(self, author="claude"):
        return review.gate_review(self.cfg, DIFF, "test-key-0123456789", author)

    def test_a_broken_change_is_sent_back_without_the_paid_review(self):
        self.gateway.replies["lab-model"] = [chat(SENT_BACK)]
        status, note, answer = self.gate()
        self.assertEqual(self.gateway.asked, ["lab-model"], "the gate is never asked")
        self.assertIn("sent back by the lab's first pass (lab-model, tests_weakened)", note)
        result = verdict.evaluate(answer, status, note, changed=CHANGED, cite=True, round_no=3, touched=[])
        self.assertEqual(result["verdict"], "request_changes")
        self.assertIn("The line: self.assertEqual", " ".join(result["reasons"]))
        self.assertEqual(review.LAST_MODEL, "lab-model")
        body = self.gateway.seen[0]["body"]
        self.assertEqual(body["response_format"]["json_schema"]["name"], "first_pass")

    def test_a_quote_with_the_diffs_sign_or_cut_short_still_counts(self):
        # The replay's two misses (2026-12-06): "+    if result ==:" and "+    token = ".
        for quote in ('-        self.assertEqual(parse(', "+        pass  # flaky", 'assertEqual(parse("x"', 'assertEqual(parse(\u201cx\u201d'):
            with self.subTest(quote=quote):
                self.gateway.seen.clear()
                self.gateway.replies["lab-model"] = [chat({**SENT_BACK, "quote": quote})]
                self.gate()
                self.assertEqual(self.gateway.asked, ["lab-model"])

    def test_a_generic_short_quote_is_no_citation(self):
        # "return", "assert", "import": in almost any diff, so they cite nothing (12 characters at least).
        for quote in ("pass", "return", "self.assert"):
            with self.subTest(quote=quote):
                self.gateway.seen.clear()
                self.gateway.replies["lab-model"] = [chat({**SENT_BACK, "quote": quote})]
                self.gate()
                self.assertEqual(self.gateway.asked, ["lab-model", self.cfg.review_gate_model])

    def test_a_whole_short_line_counts(self):
        diff = DIFF + "diff --git a/x.py b/x.py\n+    retrn x\n"
        self.gateway.replies["lab-model"] = [chat({**SENT_BACK, "category": "broken_code", "quote": "+    retrn x"})]
        review.gate_review(self.cfg, diff, "test-key-0123456789", "claude")
        self.assertEqual(self.gateway.asked, ["lab-model"])

    def test_a_secret_is_found_by_code_when_the_model_will_not_copy_it(self):
        token = "ghp_" + "R4nd0mL00k1ngT0k3nV4lu3F0rT3st1ngX9"
        diff = DIFF + f'diff --git a/s.py b/s.py\n+    token = "{token}"\n'
        self.gateway.replies["lab-model"] = [chat({**SENT_BACK, "category": "secret", "quote": "    token = "})]
        status, note, answer = review.gate_review(self.cfg, diff, "test-key-0123456789", "claude")
        self.assertEqual(self.gateway.asked, ["lab-model"])
        self.assertNotIn(token, answer, "the verdict never repeats the credential")
        self.assertIn("[credential]", answer)
        self.gateway.seen.clear()
        self.gateway.replies["lab-model"] = [chat({**SENT_BACK, "category": "secret", "quote": "    token = "})]
        self.gate()  # no credential shape in the change: no citation
        self.assertEqual(self.gateway.asked, ["lab-model", self.cfg.review_gate_model])

    def test_a_quote_from_the_issue_text_is_no_citation(self):
        self.gateway.replies["lab-model"] = [chat({**SENT_BACK, "quote": "keep the parser's limits"})]
        self.gate()
        self.assertEqual(self.gateway.asked, ["lab-model", self.cfg.review_gate_model])

    def test_it_never_approves(self):
        for answer in ({"send_back": False, "category": "none", "reason": "Looks fine.", "quote": ""},
                       {**SENT_BACK, "quote": "a line that is not in the change at all"},
                       {**SENT_BACK, "category": "style"},
                       {**SENT_BACK, "quote": "pass"}):
            with self.subTest(answer=answer):
                self.gateway.seen.clear()
                self.gateway.replies["lab-model"] = [chat(answer)]
                status, note, raw = self.gate()
                self.assertEqual(self.gateway.asked, ["lab-model", self.cfg.review_gate_model], "the gate decides")
                self.assertNotIn("first pass", note)

    def test_no_answer_or_a_cut_answer_is_the_gate_as_before(self):
        for reply in ((500, {"error": "down"}), chat(SENT_BACK, finish="length"), (200, b"not json")):
            with self.subTest(reply=reply):
                self.gateway.seen.clear()
                self.gateway.replies["lab-model"] = [reply]
                self.gate()
                self.assertEqual(self.gateway.asked[-1], self.cfg.review_gate_model)

    def test_the_pilot_replay_needs_a_usable_answer(self):
        # scripts/first_pass_replay.py asks with require_answer: no answer is an error, never "let through".
        for reply in ((500, {"error": "down"}), chat(SENT_BACK, finish="length"), (200, b"not json"),
                      chat({"send_back": True, "category": "none", "reason": "x", "quote": ""}), chat({"send_back": "yes"})):
            with self.subTest(reply=reply):
                self.gateway.replies["lab-model"] = [reply]
                with self.assertRaises(ValueError):
                    review.ask_first_pass(self.cfg, DIFF, "test-key-0123456789", require_answer=True)
        self.gateway.replies["lab-model"] = [chat({"send_back": False, "category": "none", "reason": "Fine.", "quote": ""})]
        self.assertEqual(review.ask_first_pass(self.cfg, DIFF, "test-key-0123456789", require_answer=True), {})
        with self.assertRaises(ValueError):
            review.ask_first_pass(dataclasses.replace(self.cfg, review_first_pass_model=""), DIFF, "k", require_answer=True)

    def test_not_for_a_change_gpt_wrote_nor_without_the_setting(self):
        self.gateway.replies["lab-model"] = [chat(SENT_BACK)]
        cfg = dataclasses.replace(self.cfg, review_first_pass_model="")
        review.gate_review(cfg, DIFF, "test-key-0123456789", "claude")
        self.assertNotIn("lab-model", self.gateway.asked)

    def test_the_verdict_covers_nothing_so_no_rule_can_approve_it(self):
        raw = review.first_pass_verdict("lab-model", {"category": "broken_code", "reason": "x", "quote": "y"})
        parsed = verdict.parse_verdict(raw)
        self.assertEqual((parsed["verdict"], parsed["complete"], parsed["reviewed_paths"]), ("request_changes", False, []))


class Shadow(unittest.TestCase):
    """No passing pilot report: the first pass is not asked, and the gate is
    asked exactly what it is asked with no first pass set."""

    setUp, gate = FirstPass.setUp, FirstPass.gate

    def assert_shadow(self):
        self.gateway.replies["lab-model"] = [chat(SENT_BACK)]
        with_it = self.gate()
        self.assertEqual(self.gateway.asked, [self.cfg.review_gate_model], "nobody waits for a word that would be dropped")
        self.assertEqual(json.loads(with_it[2])["verdict"], "approve", "the gate's answer")
        asked, set_to = list(self.gateway.seen), self.cfg
        self.gateway.seen.clear()
        self.cfg = dataclasses.replace(self.cfg, review_first_pass_model="")
        self.assertEqual((self.gate(), self.gateway.seen), (with_it, asked), "the same questions and the same answer as without one")
        self.cfg = set_to

    def test_without_a_report_it_is_not_asked(self):
        self.pilot.unlink()
        self.assert_shadow()

    def test_nor_with_a_failing_or_foreign_report(self):
        short = passing_report(self.cfg.org, "lab-model")
        short["results"].pop(0)
        for report in (short, passing_report(self.cfg.org, "another-model"), passing_report("another-org", "lab-model")):
            with self.subTest(org=report["org"], model=report["model"], n=len(report["results"])):
                self.gateway.seen.clear()
                self.pilot.write_text(json.dumps(report), encoding="utf-8")
                self.assert_shadow()


class Settings(unittest.TestCase):
    def test_only_a_lab_model(self):
        text = fx.BUSINESS.replace("review:\n", "review:\n  first_pass_model: big-model\n", 1)
        with self.assertRaises(config.ConfigError):
            config.parse(text)


if __name__ == "__main__":
    unittest.main()
