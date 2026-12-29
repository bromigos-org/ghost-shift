"""Offline readiness checks for the experiment staged in the real schedule."""

import io
import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import fake_github as fx

from agentlib import experiments, markers, planner, schedules
from agentlib.github import GitHubError
import replay
import review
import schedule


ROOT = Path(__file__).resolve().parents[1]


class ExperimentIssues(fx.FakeGitHub):
    def get(self, path):
        # replay.py:69-76 reads GitHub compare objects with files and patches.
        if path not in self.comparisons:
            raise GitHubError(404, "GET", path, "Not Found")
        return self.comparisons[path]

    def issue(self, owner, name, number):
        if owner == fx.ORG:
            rows = self.items.get(name, []) + (self.control_issues if name == fx.CONTROL else [])
            for issue in rows:
                if issue["number"] == number:
                    return dict(issue)
        raise GitHubError(404, "GET", "issue", "Not Found")

    def labelled_issue_numbers_graphql(self, owner, name, label, state):
        # The REST fixture already returns the full list.
        return [(issue["number"], issue.get("created_at", ""), issue["state"])
                for issue in self.issues(owner, name, labels=label, state=state)]

    def comment(self, owner, name, number, body):
        # github.py:1579 posts to an existing issue's comments endpoint.
        if owner != fx.ORG or name != fx.CONTROL or not any(
            issue["number"] == number for issue in self.items[name] + self.control_issues
        ):
            raise GitHubError(404, "POST", "issue comments", "Not Found")
        if not isinstance(body, str) or not body.strip() or len(body) > 65536:
            raise GitHubError(422, "POST", "issue comments", "Invalid body")
        return super().comment(owner, name, number, body)


# The experiments job's proposal as this engine's home has it (schedules/experiments.md, which
# tests/test_this_business.py holds to it): a fixture, so the test holds in any business's copy.
PROPOSAL = {"target": "prompts/review.md", "find": "", "replace": (
    "For a refactor that replaces an interface or implementation, trace the affected callers and normal entry points. Request changes if the "
    "diff starts a migration but leaves a caller on the old path where the ticket requires the new one. Cite the remaining caller and the "
    "behavior it misses. Preserve compatibility paths the ticket requires."), "set": "capability",
    "should": "Catch a half-finished refactor that leaves a required caller on the old path while continuing to approve complete migrations."}


class HalfFinishedRefactorExperiment(unittest.TestCase):
    def test_the_proposal_is_an_experiment_block(self):
        self.assertEqual(experiments.parse("## Experiment\n```json\n" + json.dumps(PROPOSAL) + "\n```"), PROPOSAL)

    def test_proposal_can_record_kept_result(self):
        proposal = dict(PROPOSAL)
        issue_body = "## Experiment\n" + json.dumps(proposal)
        cfg = fx.cfg()
        gh = ExperimentIssues()
        gh.add_repo(fx.CONTROL)
        gh.add_repo("app")
        gh.control_issues.append(dict(fx.issue(40), body=issue_body))
        gh.state_issue(experiments.TITLE, 12, month=f"{schedule.runtime.now():%Y-%m}")
        gh.state_issue(planner.RUNS_TITLE, 13, [
            fx.comment(markers.merged_marker("app", number, number + 10, fx.TIP, 1, "queue"),
                       user=fx.ACTIONS_BOT, at=fx.ago())
            for number in (1, 2)
        ])
        gh.state_issue(planner.REVIEWS_TITLE, 14, [
            fx.ledger("app", 1, fx.SHA2, "request_changes", "low", base=fx.SHA, at=fx.ago(days=1)),
            fx.ledger("app", 1, fx.TIP, "approve", "low", base=fx.SHA, at=fx.ago()),
            fx.ledger("app", 2, fx.TIP, "approve", "low", base=fx.SHA2, at=fx.ago()),
        ])
        gh.add_issue("app", 1)
        gh.add_issue("app", 2)
        gh.items["app"][0]["body"] = "Migrate both callers to the new interface."
        gh.items["app"][1]["body"] = "Rename the internal helper and update its caller."
        gh.comparisons = {
            f"repos/{fx.ORG}/app/compare/{fx.SHA}...{fx.SHA2}": {
                "files": [{"filename": "app.py", "patch": "@@ -1,2 +1,2 @@\n-old()\n+new()\n old()"}],
            },
            f"repos/{fx.ORG}/app/compare/{fx.SHA2}...{fx.TIP}": {
                "files": [{"filename": "app.py", "patch": "@@ -1 +1 @@\n-helper()\n+renamed_helper()"}],
            },
        }
        (item,) = schedule.experiment_inputs(cfg, gh, fx.NOW, schedule.own_tickets(cfg, gh)[0])
        today = (ROOT / "prompts/review.md").read_text(encoding="utf-8")
        self.assertEqual(item["today"], today)
        self.assertEqual(item["candidate"], today.rstrip("\n") + "\n\n" + proposal["replace"] + "\n")

        # scripts/review.py:1227,1267 define the Responses request used here.
        # scripts/agentlib/responses.py:117,171 define its completion and text
        # requirements. The live reviewer judges the diffs. This offline
        # fixture supplies verdicts for these two prompts to exercise filing.
        cfg = replace(cfg, review_prefilter_model="")
        prompts_seen = []

        class Response(io.BytesIO):
            status = 200

        def respond(request, timeout, *, complete=True):
            self.assertEqual(request.full_url, f"{cfg.review_gateway_url}/v1/responses")
            self.assertEqual(request.get_method(), "POST")
            self.assertEqual(request.get_header("Content-type"), "application/json")
            self.assertEqual(request.get_header("Authorization"), "Bearer offline")
            self.assertGreater(timeout, 0)
            body = json.loads(request.data)
            (message,) = body["input"]
            (part,) = message["content"]
            prompt = part["text"]
            self.assertIsInstance(prompt, str)
            self.assertEqual(body, {
                "model": cfg.review_gate_model,
                "instructions": review.SYSTEM_PROMPT,
                "input": [{"type": "message", "role": "user",
                           "content": [{"type": "input_text", "text": prompt}]}],
                "stream": True, "store": False, "disable_fallbacks": True,
            })
            prompts_seen.append(prompt)
            self.assertTrue(prompt.endswith(review.FINAL_LINE))
            (number,) = [n for n in (1, 2) if f"Replay of app#{n}." in prompt]
            patch_text = ("+new()\n old()" if number == 1 else "+renamed_helper()")
            self.assertIn(patch_text, prompt)
            catches_remaining_caller = number == 1 and proposal["replace"] in prompt
            if catches_remaining_caller:
                if not complete:
                    return Response(b'event: response.incomplete\ndata: {"type":"response.incomplete"}\n\n')
                answer = fx.answer("request_changes", reasons=["app.py:2 still calls old()."], reviewed=["app.py"])
            else:
                answer = fx.answer(reviewed=["app.py"])
            event = {
                "type": "response.completed",
                "response": {"status": "completed", "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": answer}]},
                ]},
            }
            return Response(f"event: response.completed\ndata: {json.dumps(event)}\n\n".encode())

        with patch.object(review.urllib.request, "urlopen", autospec=True, side_effect=respond) as transport:
            scored = replay.score_experiment(cfg, item, "offline")
        self.assertEqual(transport.call_count, 4)
        for prompt, number, changed in zip(prompts_seen, (1, 1, 2, 2), (False, True, False, True)):
            self.assertIn(f"Replay of app#{number}.", prompt)
            self.assertIn(gh.items["app"][number - 1]["body"], prompt)
            self.assertIn("+new()" if number == 1 else "+renamed_helper()", prompt)
            self.assertEqual(proposal["replace"] in prompt, changed)
        self.assertEqual((scored["numbers"]["today"]["right"], scored["numbers"]["change"]["right"]), (1, 2))

        with patch.object(review.urllib.request, "urlopen", autospec=True,
                          side_effect=lambda request, timeout: respond(request, timeout, complete=False)):
            incomplete = replay.score_experiment(cfg, item, "offline")
        self.assertEqual((incomplete["outcome"], sorted(incomplete["numbers"]["answers"])), ("part", ["app#2"]), "an answer cut short judges nothing")

        gh.control_issues[0]["body"] = "## Experiment\n" + json.dumps(dict(proposal, replace="Revised review rule."))
        self.assertIn("closed or changed since it was scored", schedule.file_experiments(cfg, gh, [scored], 1, fx.NOW)[0])
        self.assertFalse([event for event in gh.log if event[0] == "comment"])
        gh.control_issues[0]["body"] = issue_body
        self.assertEqual(schedule.file_experiments(cfg, gh, [scored], 1, fx.NOW), ["Experiment #40: kept."])
        (_, _, ledger_issue, line), (_, _, ticket, card) = [event for event in gh.log if event[0] == "comment"]
        self.assertEqual((ledger_issue, ticket), (12, 40))
        self.assertIn("| app#1 | capability | request_changes | approve | request_changes |", card)
        ledger = experiments.lines([fx.comment(line, user=fx.ACTIONS_BOT)], fx.ACTIONS_BOT)
        version = experiments.fingerprint(proposal)
        self.assertEqual(experiments.kept_for(ledger, fx.CONTROL, 40, version), "kept")
        self.assertEqual(gh.issue(fx.ORG, fx.CONTROL, 40)["state"], "open")
