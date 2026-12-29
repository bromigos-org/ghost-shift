"""A review's verdict that the lab's session store refuses (docs/how-it-works.md, "A verdict the lab did not keep").

sandbox-work 100015, 2026-12-27: the stand-in check sent a change back, the store took no line of that name, and the ticket was
told "the reviewer could not give a verdict". What was found was lost."""

import ast
import json
import os
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
import test_rounds as rounds
import work
from agentlib import brokerclient, doctor, failcause, forgeverdict, infrahold, markers
from agentlib.github import ACTIONS_BOT

BODY = {"sha": "a" * 40, "engine": "standins", "verdict": "request_changes"}


def refusal(status=400, **answer) -> forgeverdict.NotKept:
    """What `forgeverdict.keep` raises for this answer."""
    with mock.patch.dict(os.environ, {"AGENT_BROKER_URL": "http://b.test:8080"}), mock.patch.object(brokerclient, "run_pass", lambda _name: "p"), \
            mock.patch.object(brokerclient, "post", lambda *_a, **_k: (status, answer)):
        try:
            forgeverdict.keep(BODY, "app", BODY["sha"])
        except forgeverdict.NotKept as error:
            return error
    raise AssertionError("it was kept")


class InARun(rounds.Replay):
    """Whole runs with real commits: the store refuses the names in `refused`."""

    CASE = "acme-admin-475"
    refused = ()

    def setUp(self):
        super().setUp()
        self.case = json.loads(json.dumps(self.case))
        self.said, self.finished, record = {}, {}, work.reviewing.record

        def store(control, cfg, result, repo, issue, sha, base, engine, *rest, **named):
            if engine in self.refused:
                raise refusal(error="bad_request")
            return record(control, cfg, result, repo, issue, sha, base, engine, *rest, **named)
        review = work.review

        def through_main():
            try:
                return review()
            except forgeverdict.NotKept:          # work.py `main`: the step fails, with what it said so far
                self.said = dict(self.outputs)
                return 0
        for patch in (mock.patch.object(work.reviewing, "record", store), mock.patch.object(work, "review", through_main)):
            patch.start()
            self.addCleanup(patch.stop)

    def job(self, run, name, inputs, step, **env):
        if (name, step) == ("review", "review"):
            self.said = {}
        if name == "finish" and self.said:
            env.update(REVIEW_RESULT="failure", REVIEW_STATE=self.said.get("state", ""), REVIEW_CAUSE=self.said.get("cause", ""), REVIEW_UNSAID=self.said.get("unsaid", ""),
                       REVIEW_STRIKES=self.said.get("strikes", ""))
        machine, outputs = super().job(run, name, inputs, step, **env)
        if (name, step) == ("finish", "finish"):
            self.finished = outputs
            if outputs.get("keep") == "true":
                super().job(run, name, inputs, "kept", KEPT_ID=env["AGENT_OUT_ID"])
        return machine, outputs

    def lines(self):
        return [c for (name, _n), cs in self.control.comment_map.items() if name == rounds.CONTROL for c in cs]

    def refunds(self):
        return [line for line in markers.run_entries(self.lines(), ACTIONS_BOT) if line["kind"] == "refund"]

    def told(self) -> str:
        return "\n".join(str(entry[3]) for entry in self.gh.did("comment") if entry[2] == 7)

    WHY = "It sorts the rows it just inserted and asserts that order."

    def standin_found(self):
        self.case["rounds"][0]["standins"] = {"hits": [{"kind": "tautology", "path": "test/comments-order.test.ts", "line": 3, "why": self.WHY}]}
        self.refused = ("standins",)
        return self.one_run(701, self.first_inputs())

    def test_a_refused_send_back_is_told_kept_and_counted(self):
        following, _archive, _verified = self.standin_found()
        self.assertEqual((following, self.published(), self.reviews()), (None, [], []))
        (kept,) = markers.kept_entries(self.lines(), ACTIONS_BOT)
        self.assertFalse(kept["pending_review"], "the same commits reviewed again would be refused again")
        self.assertEqual([state for state, _text in kept["findings"]], ["new"])
        self.assertIn(self.WHY, kept["findings"][0][1])
        told = self.told()
        self.assertNotIn("reviewer could not", told)
        self.assertIn("the lab did not keep the review's verdict (the verdict was not kept: the account broker answered 400 bad_request)", told)
        self.assertIn("this start does not count", told)
        self.assertIn(self.WHY, told)
        (refund,) = self.refunds()
        self.assertEqual(refund["infra"], "verdict_unkept")

    def test_the_next_writer_is_given_what_was_found(self):
        _following, archive, _verified = self.standin_found()
        (kept,) = markers.kept_entries(self.lines(), ACTIONS_BOT)
        self.refused = ()
        self.case["rounds"][1] = {"author": self.case["rounds"][1]["author"], "gate": self.case["rounds"][2]["gate"]}
        prior = work.prior_text([701], kept["archive"], kept["sha256"], kept["head"], kept["base"], kept["contract"])
        self.one_run(702, dict(self.first_inputs(), attempt=2, round=2, reason="resume", prior=prior), archive)
        self.assertEqual(len(self.prompts["author"]), 2, "a writer, not one more review")
        self.assertIn(self.WHY, self.prompts["author"][1])
        self.assertIn("Review the change in full, like a first review.", self.prompts["gate"][0], "no reviewer saw the first round: nothing here is a later review's follow-up")
        self.assertNotIn("Last round you asked for changes", self.prompts["gate"][0])
        self.assertEqual(len(self.published()), 1)

    def test_a_refused_approval_is_none_and_is_asked_for_again(self):
        self.case["rounds"][0]["gate"] = {"verdict": "approve", "risk": "low", "reasons": []}
        self.refused = ("gate",)
        self.one_run(701, self.first_inputs())
        self.assertEqual((self.published(), self.reviews()), ([], []))
        self.assertEqual(json.loads(self.said["unsaid"])["found"], [])
        (kept,) = markers.kept_entries(self.lines(), ACTIONS_BOT)
        self.assertTrue(kept["pending_review"])
        self.assertFalse(kept["pending_publish"])
        self.assertNotIn("reviewer could not", self.told())
        self.assertEqual(self.refunds()[0]["infra"], "verdict_unkept")


class Words(unittest.TestCase):
    def test_every_verdict_a_work_run_records_says_so_when_it_is_not_kept(self):
        with open(work.__file__, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        calls = {node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call) and ast.unparse(node.func) == "reviewing.record"}
        held = {inner.lineno for node in ast.walk(tree) if isinstance(node, ast.With) and any(ast.unparse(item.context_expr).startswith("told_if_unkept(") for item in node.items)
                for inner in ast.walk(node) if isinstance(inner, ast.Call) and ast.unparse(inner.func) == "reviewing.record"}
        self.assertTrue(calls)
        self.assertEqual(calls - held, set(), "a recording that would end as a silent reviewer")

    def test_no_other_error_is_taken_for_it(self):
        said = {}
        with mock.patch.object(work.runtime, "set_output", said.__setitem__), self.assertRaises(ValueError), work.told_if_unkept({}):
            raise ValueError("something else")
        self.assertEqual(said, {})

    def test_what_a_job_says_is_held_to_its_shape(self):
        said = work.unsaid(refusal(503), {"verdict": "request_changes", "reasons": ["[new] a\nb"] * 20})
        self.assertEqual((said["answer"], len(said["found"]), said["found"][0]), ("the verdict was not kept: the account broker answered 503", 12, "[new] a b"))
        self.assertEqual(work.read_unsaid(json.dumps(said)), said)
        for text in ("", "x", "[]", "{}", '{"answer": 1, "found": []}', '{"answer": "a", "found": "b"}'):
            self.assertEqual(work.read_unsaid(text), {}, text)
        self.assertEqual(work.read_unsaid('{"answer": "a", "found": ["b", 3, " "]}'), {"answer": "a", "found": ["b"]})

    def test_the_waiting_work_s_comment_says_who_answered_what(self):
        said = work.pending_words({"pending_cause": "verdict_unkept", "unkept": "the account broker answered 503"})
        self.assertEqual(said, "The lab did not keep the review's verdict (the account broker answered 503).")
        self.assertIn("verdict_unkept", failcause.CAUSES)


class SeenByTheDoctor(unittest.TestCase):
    def refund(self, minutes, issue=3, infra="verdict_unkept"):
        return {"kind": "refund", "repo": "app", "issue": issue, "infra": infra, "at": fx.NOW - timedelta(minutes=minutes)}

    def test_one_is_enough_and_no_start_waits(self):
        lines = [self.refund(50), self.refund(40), self.refund(30, issue=4), self.refund(60 * 25), self.refund(5, infra="network")]
        self.assertEqual(infrahold.holds(lines, [], fx.NOW), [])
        (row,) = infrahold.unkept(lines, fx.NOW)
        self.assertEqual((row["path"], row["failures"], row["items"]), ("repo:app", 3, {("app", 3), ("app", 4)}))
        self.assertEqual(infrahold.unkept([self.refund(5, infra="network")], fx.NOW), [])

    def test_the_doctor_files_one_ticket(self):
        hold = {"cause": "verdict_unkept", "path": "repo:app", "failures": 1, "first": "2026-12-27T23:52:00Z", "until": "2026-12-28T23:52:00Z", "tool": "",
                "fix": infrahold.FIXES["verdict_unkept"], "waiting": 1}
        (found,) = doctor.check_infra_holds({"infra_holds": [hold, dict(hold, path="repo:site")], "control_repo": "control", "taken_at": "2026-12-28T00:10:00Z"})
        self.assertEqual((found.action, found.repo, found.lane), ("ticket", "control", "lead"))
        self.assertIn("2 run(s)", found.summary)
        self.assertNotIn("New starts", found.summary + found.ticket_body)
        self.assertIn("sessions/verdicts.py", found.ticket_body)


if __name__ == "__main__":
    unittest.main()
