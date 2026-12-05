"""Proposals to a business's admin system (scripts/agentlib/adminrequests.py;
docs/admin.md "Proposing"): the model only suggests in a fenced block, the
file job checks the shape and the job's cap and writes a request block, the
tick decides each once by its key from a digest of a real run, Act writes
the ledger line and hands it to the step that sends it.

    python3 -m unittest discover -s tests -v
"""

import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))

import act  # noqa: E402
import fake_github as fx  # noqa: E402
from agentlib import adminrequests, config, planner, schedules  # noqa: E402

JOB = "---\nname: Funnel\nwhen: mon 09:00\ntools: [admin-read]\nmay_propose: 2\n---\nThe week's funnel numbers, and a rule where comments ask.\n"
RULE = {"name": "Pricing", "keywords": ["price", "how much"], "dmText": "Our plans: {link}", "platform": "instagram"}


class Proposals(unittest.TestCase):
    def test_the_key_and_its_limits(self):
        self.assertEqual(schedules.parse("funnel", JOB).may_propose, 2)
        for bad in (JOB.replace("may_propose: 2", "may_propose: 4"), JOB.replace("tools: [admin-read]", "tools: [github-read]")):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse("funnel", bad)

    def test_the_model_only_suggests_and_the_file_job_checks(self):
        answer = ("The digest.\n\n```admin-proposals\n" + json.dumps([{"arguments": RULE, "why": "people ask the price"},
                                                                       {"arguments": {"name": "x <!-- y -->"}, "why": "bad"},
                                                                       {"arguments": RULE, "why": "second"}, {"arguments": RULE, "why": "third"}]) + "\n```\n")
        text, proposals, notes = adminrequests.extract(answer, 2)
        self.assertEqual(text, "The digest.")
        self.assertEqual([p["why"] for p in proposals], ["people ask the price", "second"])
        self.assertEqual(len(notes), 2)
        self.assertEqual(adminrequests.extract("no block", 2), ("no block", [], []))

    def test_the_tick_decides_each_once_from_a_real_run(self):
        gh = fx.FakeGitHub()
        job = schedules.parse("funnel", JOB)
        run = fx.schedule_run("funnel")
        body = "The digest.\n\n---\n" + adminrequests.block("funnel", run, [{"arguments": RULE, "why": "people ask the price"}])
        gh.digest(70, "funnel", body=body)
        p = planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [job])
        (action,) = [a for a in p["actions"] if a["type"] == "propose_admin"]
        self.assertEqual((action["key"], action["proposal"]["arguments"]), (f"schedule/funnel/{run}/1", RULE))
        # Act writes the line first, then hands the proposal on.
        control = fx.FakeGitHub()
        actor = act.Actor(fx.cfg(), gh, control, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
            actor.run({"actions": [action]})
        self.assertEqual(actor.failed, 0, actor.results)
        self.assertEqual(actor.tracker_creates, [{"kind": "admin", "item": {"key": f"schedule/funnel/{run}/1", "arguments": RULE}}])
        comments = [fx.comment(entry[3], user=fx.ACTIONS_BOT) for entry in control.did("comment")]
        (line,) = adminrequests.lines(comments, fx.ACTIONS_BOT)
        self.assertEqual(line["key"], f"schedule/funnel/{run}/1")
        # Written down: the next tick does not decide it again.
        gh.state_issue(adminrequests.TITLE, 80, comments)
        p = planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [job])
        self.assertEqual([a for a in p["actions"] if a["type"] == "propose_admin"], [])

    def test_a_request_from_another_run_is_ignored(self):
        gh = fx.FakeGitHub()
        gh.digest(70, "funnel", body=adminrequests.block("funnel", 999999, [{"arguments": RULE, "why": "x"}]))
        p = planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [schedules.parse("funnel", JOB)])
        self.assertEqual([a for a in p["actions"] if a["type"] == "propose_admin"], [])


if __name__ == "__main__":
    unittest.main()
