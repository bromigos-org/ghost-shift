"""A model trial (agentlib/trial.py, scripts/schedule.py `run_trial`,
docs/schedules.md "A model trial"). Fixtures only."""

from __future__ import annotations

import dataclasses
import json
import os
import tarfile
import unittest
from unittest import mock

import fake_github as fx
import test_review_and_schedule as T
from fake_github import NOW

from agentlib import markers, schedules, trial

import schedule  # scripts/schedule.py

JOB = """---
name: Mission Control
when: daily 07:05,13:05
tools: [github-read]
model: frontier
skip_unchanged: true
---
Write the owner's brief from the files, every claim sourced.
"""


class Helpers(unittest.TestCase):
    def test_models(self):
        self.assertEqual(trial.parse_models("local, gateway,frontier"), ["local", "gateway", "frontier"])
        for bad in ("", "local,local", "local,opus", "gateway,,"):
            if bad == "gateway,,":
                self.assertEqual(trial.parse_models(bad), ["gateway"])
                continue
            with self.assertRaises(ValueError, msg=bad):
                trial.parse_models(bad)

    def test_the_order_is_nobodys(self):
        seen = {tuple(trial.shuffle(["local", "gateway", "frontier"]).values()) for _ in range(200)}
        self.assertGreater(len(seen), 3)
        self.assertEqual(set(trial.shuffle(["local", "gateway", "frontier"])), {"A", "B", "C"})

    def test_the_judges_never_see_which_model(self):
        prompt = trial.judge_prompt("ci-doctor", "Finds failing CI.", "Find failing CI.", {"A": "app is red", "B": "all green", "C": "x"})
        for word in ("hive", "gpt", "claude", "local", "frontier", "gateway"):
            self.assertNotIn(word, prompt.lower().replace("ci-doctor", ""), word)
        self.assertIn("names each repository whose CI is really failing", prompt)
        self.assertIn("## Answer B", prompt)

    def test_scores_and_the_tally(self):
        text = 'Thinking…\n```json\n{"A": {"found": 5, "correct": 4, "invented": 5, "act": 4, "note": "good"}, ' \
               '"B": {"found": 2, "correct": 2, "invented": 1, "act": 1}, "C": {"found": 3, "correct": 3, "invented": 4, "act": 3}}\n```'
        gpt = trial.parse_scores(text, ["A", "B", "C"])
        self.assertEqual((gpt["A"]["found"], gpt["B"]["invented"], gpt["A"]["note"]), (5.0, 1.0, "good"))
        self.assertIsNone(trial.parse_scores('{"A": {"found": 9}}', ["A"]), "out of range")
        self.assertIsNone(trial.parse_scores("no json", ["A"]))
        local = {label: {c: 3.0 for c in trial.CRITERIA} for label in "ABC"}
        key = {"A": "gateway", "B": "local", "C": "frontier"}
        tally = trial.tally(key, {"gpt-6.2-sol": gpt, "hive": local}, {"local": "hive", "gateway": "gpt-6.2-sol", "frontier": "opus"})
        self.assertEqual(tally["by_model"]["gateway"]["mean"]["found"], 4.0)
        self.assertEqual(tally["by_model"]["local"]["label"], "B")
        self.assertIn({"model": "local", "criterion": "invented", "gpt-6.2-sol": 1.0, "hive": 3.0}, tally["disagree"])
        # The GPT judge scored the GPT answer 1.5 higher than the lab's judge did; the lab's judge its own 1.5 higher too.
        self.assertEqual(tally["self_favour"], {"gpt-6.2-sol": 1.5, "hive": 1.5})
        self.assertEqual(trial.blind("As Claude (Anthropic) and GPT-6.2-sol said, hive is fine."), "As [model] ([model]) and [model] said, [model] is fine.")
        self.assertEqual(set(trial.RUBRICS), {"mission-control", "founders-brief", "roadmap-planner", "ci-doctor", "ui-review", "docs-keeper",
                                              "stale-triage", "tool-coverage"})


class Run(T.Base):
    module = schedule

    def setUp(self):
        super().setUp()
        self.env(IN_SCHEDULE="mission-control", IN_ACCOUNT="2", TRIAL="local,gateway,frontier")
        cfg = dataclasses.replace(fx.cfg(), schedule_model="local", schedule_local_model="hive", schedule_gateway_model="big-model")
        for patcher in (mock.patch.object(schedule.schedules, "load_one", lambda directory, schedule_id: schedules.parse(schedule_id, JOB)),
                        mock.patch.object(schedule.config, "load", lambda path=None: cfg)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.put("schedule-area", "prompt.md", "Write the owner's brief.")
        self.put(os.path.join("schedule-area", "data"), "app.json", {"repo": "app", "open": [12]})

    def test_each_model_then_two_blind_judges_and_nothing_filed(self):
        asked = []

        def fake_local(prompt_text, data_dir, **kwargs):
            asked.append(kwargs["model"])
            if prompt_text.startswith("You judge answers"):
                self.assertNotIn("hive", prompt_text.split("## The job's instructions")[1])
                return {"ok": True, "text": "```json\n" + json.dumps({l: {"found": 4, "correct": 4, "invented": 5, "act": 4} for l in "ABC"}) + "\n```"}
            return {"ok": True, "text": f"# Brief by {kwargs['model']}\n\nAll green.", "turns": 1, "limited": False, "error": "", "usage": None,
                    "resets_at": None}

        def fake_claude(binary, prompt, **kwargs):
            asked.append("claude")
            return {"ok": True, "text": "# Brief by claude\n\nAll green.", "turns": 2, "limited": False, "error": "",
                    "usage": {"window": "seven_day", "utilization": 0.4, "resets_at": 1796000000, "status": "allowed"}, "resets_at": None}

        env = {"SCHEDULE_GATEWAY_KEY": "gateway-key-value-123", "CLAUDE_CODE_OAUTH_TOKEN": "claude-token-value-456",
               "QUIET_PREVIOUS": "0" * 16, "QUIET_WRITTEN_AT": markers.iso(NOW)}
        with mock.patch.dict(os.environ, env), mock.patch.object(schedule.localmodel, "run", fake_local), \
             mock.patch.object(schedule.claude_cli, "ensure_cli", lambda v, sha, dest: "/cli/claude"), \
             mock.patch.object(schedule.claude_cli, "run_print", fake_claude):
            self.assertEqual(schedule.run(), 0)
        # Each model once (no skip, whatever the last fingerprint), then the two judges.
        self.assertEqual(asked, ["hive", "big-model", "claude", "big-model", "hive"])
        with tarfile.open(os.path.join(self.tmp.name, "schedule-out.tar")) as tar:
            names = set(tar.getnames())
            result = json.load(tar.extractfile([n for n in names if n.endswith("trial.json")][0]))
        self.assertTrue({"trial.json", "answer-local.md", "answer-gateway.md", "answer-frontier.md"} <= {os.path.basename(n) for n in names})
        self.assertEqual(set(result["key"].values()), {"local", "gateway", "frontier"})
        self.assertEqual(result["tally"]["judged_by"], ["big-model", "hive"])
        self.assertEqual(result["models"]["gateway"]["name"], "big-model")
        self.assertTrue(all(m["seconds"] >= 0 for m in result["models"].values()))
        # The file job: no digest, no ticket; the Claude account's usage line only.
        self.put("schedule-file", "tickets.json", {"digest": "", "tickets": [], "notes": [], "result": result["models"]["frontier"] | {
            "usage": {"window": "seven_day", "utilization": 0.4, "resets_at": 1796000000, "status": "allowed"}}, "trial": True})
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": "9"}):
            self.assertEqual(schedule.file(), 0)
        # Only the Accounts state issue, for the usage line; no digest, no ticket.
        made = self.control.did("create_issue")
        self.assertTrue(all("Accounts" in str(call) for call in made), made)
        said = " ".join(str(call) for call in self.control.did("comment"))
        self.assertIn("account 2 usage window=seven_day", said)
        self.assertNotIn("Brief by", said)
        self.assertEqual(self.control.did("delete_run_artifacts"), [], "kept a day for the person who started it")


if __name__ == "__main__":
    unittest.main()
