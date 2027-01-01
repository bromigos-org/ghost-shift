"""A proposed company decision's two examples, replayed before it takes effect
(ticket 4230; docs/schedules.md, "Decision examples").

A pull request that adds a decision record names one merged change the
decision should flag and one it should pass (docs/decisions/README.md). The
Experiments job asks the gate on each twice, with the records in force and
with the proposed record added, and posts the four answers in one comment on
that pull request. An example that cannot be read or replayed makes the card
incomplete, never a pass.

    python3 -m unittest discover -s tests -p test_decision_trials.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import CONTROL, NOW, ORG, FakeGitHub

from agentlib import decisions, experiments, runtime
from agentlib.github import GitHubError

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import schedule as schedule_steps  # noqa: E402

HEAD = "e" * 40
PATH = "docs/decisions/20261223-120000-tests-must-assert.md"
RECORD = ("# 20261223-120000 — A change whose tests assert nothing is sent back\n"
          "Status: accepted (the coordinator, 2026-12-23)\n\n"
          "A test that only runs the code proves nothing.\n\n"
          f"Should flag: {ORG}/app#101\n\n"
          f"Should pass: {ORG}/app#202\n")
IN_FORCE = decisions.parse("20261201-000000-older.md", "# 20261201-000000 — An older decision\nStatus: accepted (the owner, 2026-12-01)\n\n"
                                                       "Something decided earlier.\n")


RECORDED = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "github-pulls-recorded.json"), encoding="utf-8"))
# The values GitHub documents for a file's `status` in "List pull requests
# files" (https://docs.github.com/rest/pulls/pulls#list-pull-requests-files,
# REST API 2022-11-28, read 2026-12-23).
FILE_STATUSES = ("added", "removed", "modified", "renamed", "copied", "changed", "unchanged")


class DecisionGitHub(FakeGitHub):
    """FakeGitHub with the pull request reads this job uses, refusing what
    GitHub refuses, checked against GitHub's own answers recorded in
    tests/fixtures/github-pulls-recorded.json (class StandIn): an unknown
    pull request is a 404 "Not Found" on both reads (agentlib/github.py
    `request` raises GitHubError for any status that is not 2xx); a pull
    request GitHub merged is `closed` with `merged_at` set and `merged`
    true, one closed unmerged has `merged_at` null, and an open one is never
    merged. A fixture GitHub could not answer (an open pull request with a
    `merged_at`, a state other than open or closed, a file status GitHub
    does not list, a file without a name) fails the test instead of being
    served. A file that is not at the ref reads as (None, None), as
    `file_text` turns GitHub's 404."""

    def pull(self, owner, name, number):
        self._maybe_fail("pull")
        if (name, number) not in self.pulls:
            raise GitHubError(404, "GET", f"repos/{owner}/{name}/pulls/{number}", RECORDED["not_found"]["message"])
        found = dict(self.pulls[(name, number)])
        if found.get("state") not in ("open", "closed") or (found.get("merged_at") and found["state"] != "closed"):
            raise AssertionError(f"GitHub never answers a pull request {found.get('state')!r} with merged_at {found.get('merged_at')!r}")
        return dict(found, merged=bool(found.get("merged_at")))

    def pull_files(self, owner, name, number, max_pages=40):
        self._maybe_fail("pull_files")
        if (name, number) not in self.pulls:
            raise GitHubError(404, "GET", f"repos/{owner}/{name}/pulls/{number}/files", RECORDED["not_found"]["message"])
        files = [dict(f) for f in self.files.get((name, number), [])]
        for entry in files:
            if not entry.get("filename") or entry.get("status") not in FILE_STATUSES:
                raise AssertionError(f"GitHub never lists a pull request file as {entry!r}")
        return files


def merged(gh, repo, number, title, files):
    """A merged pull request in the shape GitHub answered one (RECORDED["pull_merged"])."""
    gh.add_repo(repo) if repo not in gh.items else None
    gh.pulls[(repo, number)] = dict(RECORDED["pull_merged"], number=number, title=title, body="Fixes it.", head={"sha": "f" * 40})
    gh.files[(repo, number)] = [{"filename": f, "status": "modified", "patch": "@@ -1 +1 @@\n-a\n+b"} for f in files]


def world(record=RECORD, cited=True):
    gh = DecisionGitHub()
    gh.add_repo(CONTROL)
    gh.pulls[(CONTROL, 77)] = {"number": 77, "state": "open", "merged_at": None, "title": "A decision", "body": "", "head": {"sha": HEAD}}
    gh.open_pull_list = [dict(gh.pulls[(CONTROL, 77)])]
    gh.files[(CONTROL, 77)] = [{"filename": PATH, "status": "added", "patch": "+..."}]
    gh.contents[(CONTROL, HEAD, PATH)] = record
    if cited:
        merged(gh, "app", 101, "Adds a test that only imports", ["src/app.py", "tests/test_app.py"])
        merged(gh, "app", 202, "Adds a test that checks the total", ["src/app.py", "tests/test_app.py"])
    return gh


def prepare(gh, **over):
    """The job's prepare step reads the Experiments ledger as it does (schedule.prepare) and passes its lines."""
    cfg = fx.cfg()
    ledger = experiments.lines(runtime.ledger_comments(gh, cfg, experiments.TITLE, NOW), fx.ACTIONS_BOT)
    return schedule_steps.decision_inputs(cfg, gh, ledger, local=[IN_FORCE], **over)


def gate(answers):
    """A stand-in for the gate: its verdict by (change, whether the proposed record is in the block)."""
    asked = []

    def ask(cfg, case, shown, records, key):
        with_it = "20261223-120000" in records
        asked.append((case["ref"], with_it))
        return answers.get((case["ref"], with_it), "unavailable")
    return ask, asked


AS_CITED = {(f"{ORG}/app#101", False): "approve", (f"{ORG}/app#101", True): "request_changes",
            (f"{ORG}/app#202", False): "approve", (f"{ORG}/app#202", True): "approve"}


class StandIn(unittest.TestCase):
    """The fake's rules, held to GitHub's answers recorded in
    tests/fixtures/github-pulls-recorded.json."""

    def test_the_fake_answers_as_github_answered(self):
        self.assertEqual((RECORDED["pull_merged"]["state"], RECORDED["pull_merged"]["merged"]), ("closed", True))
        self.assertTrue(RECORDED["pull_merged"]["merged_at"])
        self.assertEqual((RECORDED["pull_closed_unmerged"]["state"], RECORDED["pull_closed_unmerged"]["merged"],
                          RECORDED["pull_closed_unmerged"]["merged_at"]), ("closed", False, None))
        self.assertTrue({"filename", "status", "patch"} <= set(RECORDED["file_keys"]))
        self.assertTrue(all(f["status"] in FILE_STATUSES for f in RECORDED["pull_files_merged"]))
        gh = world()
        answered = gh.pull(ORG, "app", 101)
        self.assertEqual({k: answered[k] for k in ("state", "merged")}, {"state": "closed", "merged": True})
        self.assertEqual(gh.pull(ORG, CONTROL, 77)["merged"], False)
        for read in (gh.pull, gh.pull_files):
            with self.assertRaises(GitHubError) as caught:
                read(ORG, "app", 999)
            self.assertEqual((caught.exception.status, caught.exception.message), (RECORDED["not_found"]["status"], RECORDED["not_found"]["message"]))

    def test_the_fake_refuses_what_github_never_answers(self):
        gh = world()
        gh.pulls[(CONTROL, 77)]["merged_at"] = "2026-12-01T10:00:00Z"     # open and merged
        with self.assertRaises(AssertionError):
            gh.pull(ORG, CONTROL, 77)
        gh.pulls[("app", 101)]["state"] = "merged"                        # not a state GitHub has
        with self.assertRaises(AssertionError):
            gh.pull(ORG, "app", 101)
        gh.files[("app", 202)][0]["status"] = "edited"                     # not a file status GitHub lists
        with self.assertRaises(AssertionError):
            gh.pull_files(ORG, "app", 202)


class Prepare(unittest.TestCase):
    def test_a_pull_request_adding_a_record_gets_both_examples_with_and_without_it(self):
        items, why = prepare(world())
        self.assertEqual(why, "")
        (item,) = items
        self.assertEqual((item["pr"], item["path"], item["version"]), (77, PATH, experiments.decision_version(PATH, RECORD)))
        self.assertEqual([e["ref"] for e in item["examples"]], [f"{ORG}/app#101", f"{ORG}/app#202"])
        for example in item["examples"]:
            self.assertEqual(example["unread"], "")
            self.assertIn("diff --git a/src/app.py", example["shown"]["diff"])
            self.assertIn("20261201-000000", example["without"])
            self.assertNotIn("20261223-120000", example["without"])
            self.assertIn("20261223-120000", example["with"])
            self.assertIn("20261201-000000", example["with"])
            self.assertTrue(example["applies"])

    def test_a_version_already_on_the_ledger_and_a_changed_file_are_skipped(self):
        gh = world()
        line = experiments.comment(CONTROL, 77, experiments.decision_version(PATH, RECORD), "kept", 1, {"kind": "decision"})
        gh.state_issue(experiments.TITLE, 9, [fx.comment(line, user=fx.ACTIONS_BOT)])
        self.assertEqual(prepare(gh)[0], [])
        edited = world()
        edited.files[(CONTROL, 77)][0]["status"] = "modified"
        self.assertEqual(prepare(edited)[0], [], "only a record the pull request adds is a proposed decision")

    def test_pull_requests_that_cannot_be_read_are_said_and_other_failures_raise(self):
        gh = world()
        gh.fail["open_pulls"] = GitHubError(0, "GET", "x", "not asked: this repository lives on the lab forge")
        items, why = prepare(gh)
        self.assertEqual(items, [])
        self.assertIn("could not be read", why)
        gh.fail["open_pulls"] = GitHubError(502, "GET", "x", "Bad Gateway")
        with self.assertRaises(GitHubError):
            prepare(gh)


def model(flags_title="A change whose tests assert nothing is sent back", flagged_change="Adds a test that only imports"):
    """A stand-in for the gate's model call only (review.ask_gate): it
    reads the prompt ask_gate_decisions built and answers in the verdict
    shape agentlib/verdict.py parses (fx.answer), covering the change's
    files. It sends a change back only when the prompt shows both the
    proposed record and the change that record is about; so the result
    depends on which DECISION RECORDS block and which change score_decision
    passed, not on how often it asked."""
    prompts_seen = []

    def ask_gate(cfg, text, key, *args, **kw):
        prompts_seen.append(text)
        reviewed = ["src/app.py", "tests/test_app.py"]
        if flags_title in text and flagged_change in text:
            return "ok", "", fx.answer("request_changes", reasons=["[new] The test only imports the module."], reviewed=reviewed)
        return "ok", "", fx.answer("approve", reasons=["[ok] Nothing to send back."], reviewed=reviewed)
    return ask_gate, prompts_seen


class Replay(unittest.TestCase):
    def test_each_example_is_asked_without_and_with_the_decision(self):
        (item,) = prepare(world())[0]
        import review
        ask_gate, prompts_seen = model()
        with mock.patch.object(review, "ask_gate", ask_gate):
            scored = schedule_steps.score_decision(fx.cfg(), item, "k")
        self.assertEqual(len(prompts_seen), 4)
        self.assertEqual((scored["result"], scored["outcome"]), ("as cited", "kept"))
        self.assertEqual([(e["ref"], e["without"], e["with"]) for e in scored["numbers"]["examples"]],
                         [(f"{ORG}/app#101", "approve", "request_changes"), (f"{ORG}/app#202", "approve", "approve")])
        self.assertIn("| approve | request_changes | yes |", scored["card"])
        self.assertIn("| approve | approve | yes |", scored["card"])

    def test_the_blocks_swapped_turn_the_same_answers_into_not_as_cited(self):
        """Fails if score_decision asks with the wrong block for each side,
        or shows the gate the other example's change."""
        (item,) = prepare(world())[0]
        for example in item["examples"]:
            example["without"], example["with"] = example["with"], example["without"]
        import review
        with mock.patch.object(review, "ask_gate", model()[0]):
            scored = schedule_steps.score_decision(fx.cfg(), item, "k")
        self.assertEqual((scored["result"], scored["outcome"]), ("not as cited", "dropped"))
        self.assertEqual(scored["numbers"]["examples"][0]["without"], "request_changes")
        (item,) = prepare(world())[0]
        item["examples"][0]["shown"] = item["examples"][1]["shown"]     # the flag example shown as the pass one
        with mock.patch.object(review, "ask_gate", model()[0]):
            scored = schedule_steps.score_decision(fx.cfg(), item, "k")
        self.assertEqual(scored["result"], "not as cited")

    def test_not_as_cited_when_the_decision_does_not_flag_its_example(self):
        (item,) = prepare(world())[0]
        ask, _ = gate({**AS_CITED, (f"{ORG}/app#101", True): "approve"})
        scored = schedule_steps.score_decision(fx.cfg(), item, "k", ask=ask)
        self.assertEqual((scored["result"], scored["outcome"]), ("not as cited", "dropped"))
        self.assertIn("**Not as cited**", scored["card"])

    def test_the_gate_is_shown_the_proposed_record_only_with_it(self):
        (item,) = prepare(world())[0]
        prompts_seen = []

        def gateway(cfg, text, key, **kw):
            prompts_seen.append(text)
            return "unavailable", "the gateway did not answer", ""
        import review
        with mock.patch.object(review, "ask_gate", gateway):
            example = item["examples"][0]
            without = schedule_steps.ask_gate_decisions(fx.cfg(), example, example["shown"], example["without"], "k")
            with_it = schedule_steps.ask_gate_decisions(fx.cfg(), example, example["shown"], example["with"], "k")
        self.assertEqual((without, with_it), ("unavailable", "unavailable"))
        self.assertIn("DECISION RECORDS", prompts_seen[0])
        self.assertNotIn("A change whose tests assert nothing is sent back", prompts_seen[0])
        self.assertIn("A change whose tests assert nothing is sent back", prompts_seen[1])


class Incomplete(unittest.TestCase):
    def test_a_missing_unmerged_or_unreadable_example_is_never_a_pass(self):
        record = RECORD.replace(f"Should pass: {ORG}/app#202", "Should pass: <owner>/<repo>#<PR number>")
        (item,) = prepare(world(record))[0]
        ask, asked = gate(AS_CITED)
        scored = schedule_steps.score_decision(fx.cfg(), item, "k", ask=ask)
        self.assertEqual((scored["result"], scored["outcome"]), ("incomplete", "dropped"))
        self.assertIn("no `Should pass:` change is named", scored["card"])
        self.assertIn("| not named | should pass (approve) | not replayed | not replayed | unknown |", scored["card"])
        self.assertIn("An incomplete replay is not a pass", scored["card"])

        gh = world(cited=False)
        merged(gh, "app", 101, "t", ["src/app.py"])
        gh.pulls[("app", 101)]["merged_at"] = None          # closed without merging
        (item,) = prepare(gh)[0]
        self.assertEqual([e["unread"] for e in item["examples"]], ["not a merged pull request", "GitHub answered 404 (Not Found)"])
        scored = schedule_steps.score_decision(fx.cfg(), item, "k", ask=gate(AS_CITED)[0])
        self.assertEqual(scored["result"], "incomplete")
        self.assertIn(f"{ORG}/app#202 (should pass) could not be read", scored["why"])

    def test_an_example_of_another_owner_is_not_read(self):
        (item,) = prepare(world(RECORD.replace(f"Should flag: {ORG}/app#101", "Should flag: someone-else/app#101")))[0]
        self.assertEqual(item["examples"][0]["unread"], f"not one of {ORG}'s repositories")

    def test_a_gate_that_did_not_answer_makes_it_incomplete(self):
        (item,) = prepare(world())[0]
        answers = dict(AS_CITED)
        del answers[(f"{ORG}/app#202", False)]
        scored = schedule_steps.score_decision(fx.cfg(), item, "k", ask=gate(answers)[0])
        self.assertEqual((scored["result"], scored["outcome"]), ("incomplete", "dropped"))
        self.assertIn("got no verdict from the gate without the decision", scored["why"])
        self.assertIn("| unavailable | approve | unknown |", scored["card"])
        self.assertIsNone(schedule_steps.score_decision(fx.cfg(), item, "k", ask=lambda *_: "unavailable"), "a gate that is down has replayed nothing: asked again")


class FileStep(unittest.TestCase):
    def scored(self, gh, answers=AS_CITED):
        (item,) = prepare(gh)[0]
        return schedule_steps.score_decision(fx.cfg(), item, "k", ask=gate(answers)[0])

    def test_one_ledger_line_then_one_comment_on_the_decisions_pull_request(self):
        gh = world()
        said = schedule_steps.file_decision_examples(fx.cfg(), gh, [self.scored(gh)], 4_000_001, NOW)
        self.assertEqual(said, ["Decision examples #77: as cited."])
        comments = [(e[2], e[3]) for e in gh.log if e[0] == "comment"]
        self.assertEqual(len(comments), 2)
        (ledger_at, line), (pr, card) = comments
        self.assertNotEqual(ledger_at, 77)
        self.assertIn(f"<!-- agent-experiment repo={CONTROL} issue=77 version={experiments.decision_version(PATH, RECORD)} outcome=kept", line)
        self.assertEqual(pr, 77)
        self.assertIn("Without the decision | With the decision", card)
        self.assertEqual(card.count(f"| {ORG}/app#"), 2)
        self.assertEqual([e for e in gh.log if e[0] == "close_issue"], [], "the decision's pull request is never closed")

    def test_a_changed_or_closed_pull_request_and_a_forged_record_are_refused(self):
        gh = world()
        scored = self.scored(gh)
        gh.contents[(CONTROL, HEAD, PATH)] = RECORD + "\nOne more line.\n"
        said = schedule_steps.file_decision_examples(fx.cfg(), gh, [scored], 1, NOW)
        self.assertTrue(said[0].startswith("::warning::") and "changed" in said[0], said)
        gh = world()
        gh.pulls[(CONTROL, 77)]["state"] = "closed"
        self.assertTrue(schedule_steps.file_decision_examples(fx.cfg(), gh, [scored], 1, NOW)[0].startswith("::warning::"))
        gh = world()
        forged = dict(scored, result="incomplete")             # an incomplete run claimed as kept
        self.assertTrue(schedule_steps.file_decision_examples(fx.cfg(), gh, [forged, dict(scored, repo="app")], 1, NOW)[0].startswith("::warning::"))
        self.assertEqual([e for e in gh.log if e[0] == "comment"], [])


class EndToEnd(unittest.TestCase):
    def test_prepared_replayed_and_filed_as_one_comment_with_four_results(self):
        gh = world()
        items, why = prepare(gh)
        with tempfile.TemporaryDirectory() as data:
            with open(os.path.join(data, experiments.FILE), "w", encoding="utf-8") as handle:
                json.dump({"schema": 1, "experiments": [], "measures": [], "decisions": items, "decisions_unread": why, "outcomes": []}, handle)
            ask, asked = gate(AS_CITED)
            with mock.patch.object(schedule_steps, "ask_gate_decisions", ask):
                result, answer = schedule_steps.run_experiments(fx.cfg(), data, "k", 30)
        self.assertTrue(result["ok"] and not result.get("skipped"), result)
        self.assertEqual(len(asked), 4)
        self.assertIn("## Decision examples", answer)
        record = json.loads(json.dumps(result["decisions"]))     # as the file job reads the model job's record
        said = schedule_steps.file_decision_examples(fx.cfg(), gh, record, 4_000_002, NOW)
        self.assertEqual(said, ["Decision examples #77: as cited."])
        (card,) = [e[3] for e in gh.log if e[0] == "comment" and e[2] == 77]
        self.assertIn(f"| {ORG}/app#101 | should flag (request_changes) | approve | request_changes | yes |", card)
        self.assertIn(f"| {ORG}/app#202 | should pass (approve) | approve | approve | yes |", card)


if __name__ == "__main__":
    unittest.main()
