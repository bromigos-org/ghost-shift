"""The rewrite pass (docs/ticket-style.md, agentlib/ticketstyle.py
`rewrite`): a ticket below the standard gets one small call that writes its
person-facing fields from its own fields; only those are taken, and it is
marked. Where it runs: a schedule's model job, the author's work job, the
reviewer's findings. And the switch that refuses a ticket still below it.
No network.

    python3 -m unittest discover -s tests -v
"""

import dataclasses
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import fake_github as fx

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import schedule  # noqa: E402
import work  # noqa: E402
from agentlib import config, schedules, ticketshape, ticketstyle  # noqa: E402

RAW = {"title": "Make test_console wait on the app, not pilot.pause(<seconds>)", "why": "One of these tests failed at random last night and blocked a build.",
       "acceptance": "No test waits a fixed number of seconds.", "kind": "test", "repo": "app", "size": 120, "evidence": ["tests/test_console.py:40"]}
PERSON = {"title": "Stop the console's tests from failing at random",
          "what": "The console has automated tests that wait a fixed fraction of a second and hope the app is ready.",
          "why": "One of these tests failed at random last night and blocked a package build for over an hour.",
          "if_accepted": "A ghost rewrites those tests to wait until the app is ready, and runs them 50 times to prove it.",
          "if_declined": "Nothing breaks today. Builds keep failing at random now and then.",
          "risk": "Medium: about 120 lines in test files only. Low risk."}


def checked(entry):
    made, why, _notes = ticketshape.check(entry)
    assert made is not None, why
    return made


class Calls:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Rewrite(unittest.TestCase):
    def test_a_ticket_below_the_standard_gets_one_call_and_is_marked(self):
        call = Calls(json.dumps(PERSON))
        made, how = ticketstyle.rewrite(checked(RAW), call)
        self.assertEqual(len(call.prompts), 1)
        self.assertIn("the title has", call.prompts[0])
        self.assertEqual((made["title"], made["rewritten"], how), (PERSON["title"], True, "rewritten"))
        self.assertEqual((made["size"], made["acceptance"], made["evidence"]), (120, RAW["acceptance"], RAW["evidence"]), "the worker's fields as they were")
        doc = ticketstyle.document(made, "", "k/1")
        self.assertIn({"label": "Written for people by", "text": "the system's rewrite pass, from the raiser's own fields"}, doc["details"])

    def test_one_that_passes_gets_no_call(self):
        call = Calls("x")
        made, how = ticketstyle.rewrite(checked({**RAW, **PERSON}), call)
        self.assertEqual((call.prompts, how), ([], ""))
        self.assertNotIn("rewritten", made)

    def test_a_failed_call_or_an_answer_that_changes_the_work_leaves_it_as_it_was(self):
        entry = checked(RAW)
        for answer in (RuntimeError("down"), "not json", json.dumps({**PERSON, "title": "x"})):
            made, how = ticketstyle.rewrite(entry, Calls(answer))
            self.assertIs(made, entry, answer)
            self.assertTrue(how.startswith("not rewritten"), how)

    def test_a_reviewers_finding_has_no_repository_of_its_own(self):
        finding = {k: v for k, v in RAW.items() if k != "repo"}
        made, _why, _n = ticketshape.check(finding, "app")
        made.pop("repo")
        rewritten, how = ticketstyle.rewrite(made, Calls(json.dumps(PERSON)), repo="app")
        self.assertEqual(how, "rewritten")
        self.assertNotIn("repo", rewritten)


class InTheScheduleJob(unittest.TestCase):
    JOB = "---\nname: Docs\nwhen: sat 07:00\ntools: [github-read]\nmay_file: 3\nfile_to: tracker\nshape: ticket\n---\nCompare the merged changes with the docs of each product.\n"

    def test_the_block_comes_back_rewritten_and_said(self):
        good = {**RAW, **PERSON, "title": "Fix the parser crash on empty input"}
        answer = "# Digest\n\nWords.\n\n```json\n" + json.dumps([RAW, good]) + "\n```\n"
        call = Calls(json.dumps(PERSON))
        out, notes = schedule.rewrite_proposals(answer, call, schedules.parse("docs", self.JOB))
        self.assertEqual(len(call.prompts), 1, "only the one below the standard")
        digest, raw, _ = schedule.tickets.split_answer(out)
        self.assertEqual(digest, "# Digest\n\nWords.")
        self.assertEqual([r["title"] for r in raw], [PERSON["title"], good["title"]])
        self.assertIs(raw[0]["rewritten"], True)
        self.assertEqual(notes, [f"\"{RAW['title'][:60]}\": rewritten"])

    def test_another_shape_or_no_block_is_left_alone(self):
        call = Calls("x")
        for job, answer in ((self.JOB.replace("shape: ticket\n", ""), "```json\n" + json.dumps([RAW]) + "\n```"), (self.JOB, "# Digest only")):
            self.assertEqual(schedule.rewrite_proposals(answer, call, schedules.parse("docs", job)), (answer, []))
        self.assertEqual(call.prompts, [])

    def test_the_gateway_call(self):
        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False
        bodies = []

        def opener(request, timeout=0):
            bodies.append(json.loads(request.data))
            return Response(json.dumps({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}).encode())
        cfg = dataclasses.replace(fx.cfg(), schedule_structure_model="frontier-model", review_gateway_url="http://gateway.example:4000")
        self.assertEqual(schedule.gateway_call(cfg, "gateway-key-value-123", opener)("prompt"), "ok")
        self.assertEqual((bodies[0]["model"], "tools" in bodies[0], bodies[0]["temperature"]), ("frontier-model", False, 0))
        self.assertIsNone(schedule.gateway_call(dataclasses.replace(cfg, schedule_structure_model=""), "k"))


class InTheWorkJob(unittest.TestCase):
    def test_the_authors_file_is_rewritten_in_place(self):
        with tempfile.TemporaryDirectory() as out:
            path = os.path.join(out, "tickets.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump([RAW], handle)
            lines = work.rewrite_author_tickets(out, Calls(json.dumps(PERSON)))
            self.assertEqual(lines, [f"\"{RAW['title'][:60]}\": rewritten"])
            with open(path, encoding="utf-8") as handle:
                (entry,) = json.load(handle)
            self.assertEqual((entry["title"], entry["rewritten"], entry["acceptance"]), (PERSON["title"], True, RAW["acceptance"]))
            self.assertEqual(work.rewrite_author_tickets(out, Calls("unused")), [], "now it passes: nothing more")
            self.assertEqual(work.rewrite_author_tickets(os.path.join(out, "none"), Calls("x")), [])

    def test_the_reviewers_findings(self):
        cfg = dataclasses.replace(fx.cfg(), schedule_structure_model="frontier-model", review_gateway_url="http://gateway.example:4000")
        finding = {k: v for k, v in RAW.items() if k != "repo"}
        with mock.patch.object(ticketstyle, "gateway_call", return_value=Calls(json.dumps(PERSON))):
            result = work.rewrite_findings(cfg, {"verdict": "approve", "out_of_scope": [finding]}, "key-value", "app")
        (out,) = result["out_of_scope"]
        self.assertEqual((out["title"], out["rewritten"], "repo" in out, result["verdict"]), (PERSON["title"], True, False, "approve"))
        same = {"verdict": "approve", "out_of_scope": [finding]}
        self.assertIs(work.rewrite_findings(dataclasses.replace(cfg, schedule_structure_model=""), same, "k", "app"), same)


class Enforce(unittest.TestCase):
    def test_the_setting(self):
        self.assertFalse(config.parse(fx.BUSINESS).ticket_style_enforce)
        self.assertTrue(config.parse(fx.BUSINESS + "ticket_style:\n  enforce: true\n").ticket_style_enforce)
        for bad in ("ticket_style:\n  enforce: yes please\n", "ticket_style:\n  other: true\n", "ticket_style: true\n"):
            with self.assertRaises(config.ConfigError):
                config.parse(fx.BUSINESS + bad)

    def test_a_schedules_item_below_the_standard_is_dropped_when_enforced(self):
        job = schedules.parse("docs", InTheScheduleJob.JOB)
        cfg = dataclasses.replace(fx.cfg(), ticket_style_enforce=True)
        with mock.patch.dict(os.environ, {"TRACKER_SNAPSHOT": ""}):
            items, notes, _ = schedule.shaped_tracker_items([RAW, {**RAW, **PERSON, "title": "Fix the parser crash on empty input"}], job, cfg)
            self.assertEqual([i["title"] for i in items], ["Fix the parser crash on empty input"])
            self.assertTrue(any("below the ticket standard" in n for n in notes))
            items, _, _ = schedule.shaped_tracker_items([RAW], job, fx.cfg())
            self.assertEqual(len(items), 1, "not enforced: filed as it is")



if __name__ == "__main__":
    unittest.main()
