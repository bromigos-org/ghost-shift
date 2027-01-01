"""A behaviour change may update its own tests, reviewed apart.

A ticket whose own "Done when" names a behaviour change may edit the
existing tests that assert that behaviour. The verify job splits those
changes out, and a reviewer of another model family than the writer judges
only them; its refusal holds the change (agentlib/protected.py
`behaviour_change`, `behaviour_opens`; agentlib/task.py; scripts/work.py
`check_bundle`, `verify`, `gate`; agentlib/testreview.py).

The ticket's "Done when": a fixture ticket that renames a log line changes
its golden file and passes, and a fixture change that loosens an unrelated
assertion is refused by the test-part reviewer (`RenameALogLine`).

    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import dataclasses
import json
import os
from datetime import timedelta
from unittest import mock
import unittest

import fake_github as fx
from fake_github import NOW

import work
from agentlib import config, handoff, markers, protected, task as tasks, testreview, verdict
from test_act_and_work import BASE_ENV, ENV, NEW, WorkBase, agent, commit, run_gate_then_review, sh

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "behaviour")
TICKET_TITLE = "Rename the start log line"


def ticket() -> str:
    with open(os.path.join(FIXTURES, "rename-log-line.md"), encoding="utf-8") as handle:
        return handle.read()


class DoneWhen(unittest.TestCase):
    """Only a "Done when" that names a behaviour change counts; nothing else
    in a ticket, and nothing a reader does not see."""

    def test_the_fixture_ticket_names_a_behaviour_change(self):
        found = protected.behaviour_change(ticket())
        self.assertIn("reads `run started` instead of `run begun`", found)
        self.assertNotIn("reads oddly", found, "only the words of the Done when")

    def test_the_words_that_name_a_change(self):
        for text in ("Done when: the error now says \"try again\".", "Done when the button is renamed to Save.",
                     "Done when: `theme list` prints five themes instead of four.", "Done when: the flag no longer exists.",
                     "Done when the count changes from 4 to 5.", "Done when: the banner text goes from `Beta` to `New`.",
                     "## Done when\n\n- the log line becomes `run started`\n- tests pass", "**Done when:** the default is replaced by 30 seconds."):
            self.assertTrue(protected.behaviour_change(text), text)

    def test_what_names_no_change(self):
        for text in ("Fix the parser. The error now says nothing useful.", "Done when: parse('') returns [] and `make test` passes.",
                     "Done when: the page loads.", "Rename the log line. Done when tests pass.", "",
                     "Done when: tests pass.\n\nThe log line is renamed.",
                     "<!-- Done when: the log line is renamed -->", "<details>\n\nDone when: the log line is renamed\n\n</details>",
                     "```\nDone when: the log line is renamed\n```", "[note]: http://x \"Done when: the log line is renamed\""):
            self.assertEqual(protected.behaviour_change(text), "", text)

    def test_any_done_when_is_enough_for_the_judged_rule_and_only_one_a_reader_sees(self):
        for text in ("Done when: parse('') returns [] and `make test` passes.", "Fix it.\n\n**Done when** the page loads."):
            self.assertTrue(protected.done_when(text), text)
        for text in ("", "Fix the parser.", "<!-- Done when: it loads -->", "```\nDone when: it loads\n```", "Done when:"):
            self.assertEqual(protected.done_when(text), "", text)

    def test_a_done_when_is_cut_to_its_size(self):
        found = protected.behaviour_change("Done when: the line is renamed " + "and more " * 200)
        self.assertLessEqual(len(found), protected.MAX_DONE_WHEN_CHARS)


class Opens(unittest.TestCase):
    def test_only_existing_test_files_by_name_and_only_edited(self):
        for path in ("tests/test_log.py", "tests/golden/start.log", "src/parser_test.go", "test/a.spec.ts", "testdata/out.txt"):
            self.assertTrue(protected.behaviour_opens(path, "M"), path)
            self.assertFalse(protected.behaviour_opens(path, "D"), f"{path}: never deleted")
            self.assertFalse(protected.behaviour_opens(path, "A"), f"{path}: an added file is not an edit")
        for path in ("jest.config.js", "tests/conftest.py", "tests/__snapshots__/a.snap", "tests/package.json", "tests/Makefile", "tests/pyproject.toml",
                     "CLAUDE.md", "tests/CLAUDE.md", ".claude/settings.json", "src/parser.py", ".github/workflows/ci.yml"):
            self.assertFalse(protected.behaviour_opens(path, "M"), path)


class WhoseDoneWhenCounts(unittest.TestCase):
    """The same rule as `agent-may-edit:` lines: the body counts only when an
    allowed person opened the issue and only such people edited it."""

    TRIGGER = NOW - timedelta(hours=1)

    def setUp(self):
        self.gh = fx.FakeGitHub()
        self.gh.add_repo("app")

    def task(self, body, author="alice", editors=(), judged=False, tests=True, listed=("app",)):
        self.gh.items["app"] = [dict(fx.issue(7, ("agent-ready",), user=author, title=TICKET_TITLE), body=body)]
        self.gh.opt_comments[("app", 7)] = []
        self.gh.edits[("app", 7)] = [{"editor": editor, "at": fx.ago(hours=3)} for editor in editors]
        return tasks.read(self.gh, dataclasses.replace(fx.cfg(), existing_tests_judged=judged, owner_tests=dict.fromkeys(listed, {})), "app", self.gh.items["app"][0], self.TRIGGER, tests=tests)

    def test_a_members_ticket_counts_and_the_fingerprint_is_its_text(self):
        found = self.task(ticket())
        self.assertIn("instead of `run begun`", found.behaviour)
        self.assertEqual((found.opened, found.sources), ((), ()), "it opens no glob and adds no source")
        self.assertEqual(found.fingerprint, markers.task_hash(TICKET_TITLE, ticket()), "the body, already in the fingerprint, is what it comes from")

    def test_the_setting_is_off_unless_it_says_judged(self):
        for line, judged in (("", False), ("existing_tests: behaviour\n", False), ("existing_tests: judged\n", True)):
            self.assertIs(config.parse(fx.BUSINESS + "\n" + line).existing_tests_judged, judged, line)
        with self.assertRaisesRegex(config.ConfigError, "existing_tests"):
            config.parse(fx.BUSINESS + "\nexisting_tests: always\n")

    PLAIN = "Fix the parser.\n\nDone when: parse('') returns [] and `make test` passes."

    def test_judged_takes_any_done_when_of_a_member_and_of_no_one_else(self):
        self.assertEqual(self.task(self.PLAIN).behaviour, "", "the engine's own rule: no word that names a change")
        found = self.task(self.PLAIN, judged=True)
        self.assertIn("returns []", found.behaviour)
        self.assertEqual(found.fingerprint, self.task(self.PLAIN, judged=True, tests=False).fingerprint, "a run and its tick agree on the task")
        self.assertEqual(self.task(self.PLAIN, judged=True, tests=False).behaviour, "", "asked for only where it is used: it costs a read of who wrote the body")
        self.assertEqual(self.task("Fix the parser.", judged=True).behaviour, "")
        self.assertEqual(self.task(self.PLAIN, author="mallory", judged=True).behaviour, "")
        self.assertEqual(self.task(self.PLAIN, editors=("mallory",), judged=True).behaviour, "")

    def test_judged_counts_only_in_a_repository_whose_owners_tests_are_listed(self):
        self.assertEqual(self.task(self.PLAIN, judged=True, listed=("lab",)).behaviour, "")
        self.assertIn("instead of `run begun`", self.task(ticket(), judged=True, listed=()).behaviour, "the words that name a change open it as before")

    def test_anyone_elses_ticket_or_edit_counts_for_nothing(self):
        for author in ("mallory", "acme-agent[bot]", ""):
            self.assertEqual(self.task(ticket(), author=author).behaviour, "", author)
        self.assertEqual(self.task(ticket(), editors=("alice", "mallory")).behaviour, "")
        self.assertEqual(self.task("Done when: tests pass.").behaviour, "")


class Parse(unittest.TestCase):
    PATHS = ["tests/golden/start.log", "tests/test_log.py"]

    def test_an_approval_must_name_exactly_the_files_and_give_no_findings(self):
        good = json.dumps({"verdict": "approve", "checked": list(reversed(self.PATHS)), "findings": []})
        self.assertEqual(testreview.parse(good, self.PATHS), {"ok": True, "verdict": "approve", "findings": []})
        for answer in (json.dumps({"verdict": "approve", "checked": self.PATHS[:1], "findings": []}),
                       json.dumps({"verdict": "approve", "checked": self.PATHS + ["src/log.py"], "findings": []}),
                       json.dumps({"verdict": "approve", "findings": []}), "approve", "", "[]", '{"verdict": "fine"}'):
            self.assertFalse(testreview.parse(answer, self.PATHS)["ok"], answer)

    def test_an_approval_with_a_finding_is_a_refusal(self):
        answer = json.dumps({"verdict": "approve", "checked": self.PATHS, "findings": [{"path": "tests/test_log.py", "line": 5, "why": "Looser."}]})
        self.assertEqual(testreview.parse(answer, self.PATHS)["verdict"], "refuse")

    def test_a_refusal_stands_whatever_its_findings_hold(self):
        bad = [{"path": "src/log.py", "line": 1, "why": "not a judged file"}, {"path": "tests/test_log.py", "line": 0, "why": "no line"},
               {"path": "tests/test_log.py", "line": 2, "why": "token ghp_" + "a" * 36}, "not an object"]
        parsed = testreview.parse(json.dumps({"verdict": "refuse", "checked": [], "findings": bad}), self.PATHS)
        self.assertEqual((parsed["ok"], parsed["verdict"], parsed["findings"]), (True, "refuse", []))
        (reason,) = testreview.result(parsed["findings"])["reasons"]
        self.assertIn("refused the changes to existing test files", reason)

    def test_judge_holds_on_anything_but_an_approval(self):
        approve = json.dumps({"verdict": "approve", "checked": self.PATHS, "findings": []})
        self.assertEqual(testreview.judge(lambda text: ("ok", "", approve), "p", self.PATHS)[0], None)
        for answers in ([("not_configured", "no gate model of another family than the change's writer", "")], [("error", "the gateway could not be reached", "")],
                        [("ok", "", "no"), ("ok", "", "still no")]):
            asked = iter(answers)
            held, _said = testreview.judge(lambda text: next(asked), "p", self.PATHS)
            self.assertEqual(held["verdict"], "unavailable", answers)
        # Out of shape once, then a judgement: asked again once.
        asked = iter([("ok", "", "no"), ("ok", "", approve)])
        self.assertIsNone(testreview.judge(lambda text: next(asked), "p", self.PATHS)[0])

    def test_a_refusal_is_recorded_as_a_review_of_the_test_reviewer(self):
        result = testreview.result([{"path": "tests/test_log.py", "line": 5, "why": "An unrelated count was loosened."}])
        body = verdict.render_ledger_comment(result, "app", 7, "a" * 40, "gate", run=5)
        self.assertIn("Changes requested by the test reviewer", body)
        (entry,) = markers.ledger_entries([{"body": body, "user": {"login": "github-actions[bot]"}, "created_at": "2026-12-02T10:00:00Z"}],
                                          "github-actions[bot]")
        self.assertEqual((entry.verdict, entry.by, entry.error), ("request_changes", testreview.BY, ""))
        self.assertNotIn(testreview.BY, markers.PRE_GATE_ERRORS, "a model's judgement: it counts like any review")


def write(cwd, path, content):
    """The agent rewrites a file (`commit` appends)."""
    full = os.path.join(cwd, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w") as handle:
        handle.write(content)
    return agent(cwd, path, "")


COUNT_TEST = "def test_start():\n    assert golden() == START\n\n\ndef test_count():\n    assert len(lines()) == 3\n"


class RenameALogLine(WorkBase):
    """The ticket's own "Done when", end to end on a real repository: the
    checks, the verify job's split, the gate's job and the review job."""

    def setUp(self):
        super().setUp()
        self.remote()
        sh(self.seed, "checkout", "-q", "main")
        commit(self.seed, "src/log.py", 'START = "run begun"\n')
        commit(self.seed, "tests/golden/start.log", "run begun\n")
        commit(self.seed, "tests/test_log.py", COUNT_TEST)
        commit(self.seed, "jest.config.js", "module.exports = {};\n")
        commit(self.seed, "broker/tests/test_acts.py", "def test_acts():\n    assert True\n")
        sh(self.seed, "push", "-q", self.bare, "main")
        self.gh.items["app"][0].update(title=TICKET_TITLE, body=ticket())
        self.task = tasks.read(self.gh, fx.cfg(), "app", self.gh.items["app"][0], NOW - timedelta(hours=1))
        self.assertTrue(self.task.behaviour)

    def fresh(self):
        area = os.path.join(self.tmp.name, "agent-area")
        if os.path.exists(area):
            os.rename(area, os.path.join(self.tmp.name, f"area-{len(os.listdir(self.tmp.name))}"))
        return self.clone(cfg=fx.cfg(clone_depth=10))

    def changed(self, loosen=False):
        dest, base, _ = self.fresh()
        write(dest, "src/log.py", 'START = "run started"\n')
        write(dest, "tests/golden/start.log", "run started\n")
        if loosen:
            write(dest, "tests/test_log.py", COUNT_TEST.replace("== 3", ">= 1"))
        return dest, base

    def bundle(self, dest, base):
        path = os.path.join(self.tmp.name, f"b{len(os.listdir(self.tmp.name))}.bundle")
        sh(dest, "bundle", "create", path, f"{base}..agent/issue-7")
        return path

    def check(self, dest, base, behaviour=True, inputs=NEW, cfg=None):
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": ENV["PATH"]}):
            return work.check_bundle(cfg or fx.cfg(), inputs, self.url, "", self.bundle(dest, base), base, "main",
                                     os.path.join(self.tmp.name, f"pub{len(os.listdir(self.tmp.name))}"), "123", self.task.opened, behaviour=behaviour)

    def run_through(self, check, test_answer, gate_answer):
        """verify (with these checks), then the gate's job and the review
        job, with the models' answers given. Returns (the state, what the test
        reviewer was asked, whether the gate was asked)."""
        source = os.path.join(self.tmp.name, "result")
        os.makedirs(source, exist_ok=True)
        for name, text in {"branch.bundle": "bundle bytes", "pr-title.txt": "Rename the start log line",
                           "acceptance.md": "Affected: whoever reads the run log: the start line reads `run started`.",
                           "result.json": json.dumps({"bundle": True, "note": "", "uncommitted": False,
                                                      "run": {"outcome": "success", "turns": "9", "subtype": "success", "limited": False}})}.items():
            with open(os.path.join(source, name), "w") as handle:
                handle.write(text)
        os.makedirs(os.path.join(self.tmp.name, "out"), exist_ok=True)
        tar = os.path.join(self.tmp.name, "out", "agent-out.tar")
        handoff.pack(source, tar)
        self.env(PREPARE_STATUS="ready", BASE_SHA=check["head"], HANDOFF_TAR=tar, GITHUB_RUN_ID="77", RUN_URL="https://github.com/acme/control/actions/runs/77",
                 GH_TOKEN="a-github-token", IN_TASK_HASH=self.task.fingerprint)
        with mock.patch.object(work, "check_bundle", lambda *a, **k: dict(check)):
            self.assertEqual(work.verify(), 0)
        self.assertEqual(self.outputs["state"], "review")
        prompt_tar = os.path.join(self.tmp.name, "review-in.tar")
        self.env(PREPARE_STATUS="ready", GITHUB_RUN_ID="77", RUN_URL="https://github.com/acme/control/actions/runs/77", GH_TOKEN="a-github-token",
                 IN_TASK_HASH=self.task.fingerprint, VERIFIED_HEAD=check["head"], VERIFIED_BASE=check["base_tip"], REVIEW_GATEWAY_KEY="gateway-key-value",
                 PROMPT_TAR=prompt_tar, PROMPT_SHA256=self.outputs["prompt_sha256"], SECOND=self.outputs["second"])
        asked, gated = [], []

        def ask_gate(cfg, text, key, models=None, instructions="", schema=None):
            asked.append((text, instructions, schema, models))
            return test_answer

        def gate_review(cfg, text, key, family=None, addressed=()):
            gated.append(text)
            return gate_answer

        with mock.patch.object(work.reviewing, "ask_gate", ask_gate), mock.patch.object(work.reviewing, "gate_review", gate_review), \
                mock.patch.object(work.reviewing, "ask_standins", lambda *a: ""):
            run_gate_then_review(self)
        self.gate_prompts = gated
        return self.outputs["state"], asked, bool(gated)

    def approve_all(self, check):
        return ("ok", "", fx.answer("approve", "low", ["Renames the line as #7 asks."], reviewed=sorted(check["diff_paths"])))

    def test_the_rename_changes_its_golden_file_and_passes(self):
        dest, base = self.changed()
        check = self.check(dest, base)
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual((check["behaviour_tests"], check["tests"]), (["tests/golden/start.log"], []))
        self.assertIn("-run begun\n+run started", check["behaviour_diff"])
        self.assertNotIn("src/log.py", check["behaviour_diff"], "the test reviewer sees the test changes alone")
        self.assertNotIn("tests/golden/start.log", check["read_only"], "nor is it read-only to the gate")
        approve = ("ok", "", json.dumps({"verdict": "approve", "checked": ["tests/golden/start.log"], "findings": []}))
        state, asked, gated = self.run_through(check, approve, self.approve_all(check))
        self.assertEqual((state, gated), ("approved", True))
        self.assertIn("1 EXISTING test file(s) edited for what the ticket's \"Done when\" asks", self.gate_prompts[0],
                      "the gate is told, and still judges the whole change")
        ((text, instructions, schema, models),) = asked
        self.assertEqual((instructions, schema), (testreview.PROMPT, testreview.SCHEMA))
        self.assertTrue(models and all(verdict.other_family(m, "claude", fx.cfg().review_model_families) for m in models), models)
        self.assertTrue(models,
                        "a model of another family than the writer")
        for shown in ("-run begun", "+run started", "BEGIN DONE WHEN", "instead of `run begun`", "BEGIN ACCEPTANCE CONTRACT", "tests/golden/start.log"):
            self.assertIn(shown, text, shown)
        self.assertNotIn("run started\"", text, "no source change: src/log.py is not in it")

    def test_without_a_behaviour_change_the_golden_file_stays_read_only(self):
        dest, base = self.changed()
        refused = self.check(dest, base, behaviour=False)
        self.assertFalse(refused["ok"])
        self.assertIn("an existing test file", refused["reason"])

    def test_loosening_an_unrelated_assertion_is_refused_by_the_test_reviewer(self):
        dest, base = self.changed(loosen=True)
        check = self.check(dest, base)
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual(sorted(check["behaviour_tests"]), ["tests/golden/start.log", "tests/test_log.py"])
        refusal = ("ok", "", json.dumps({"verdict": "refuse", "checked": check["behaviour_tests"], "findings": [
            {"path": "tests/test_log.py", "line": 6, "why": "The count was 3 and is now at least 1; the ticket renames a line and changes no count."}]}))
        state, asked, gated = self.run_through(check, refusal, self.approve_all(check))
        self.assertEqual((state, gated), ("rejected", False), "the refusal holds the change; the gate is not asked")
        ((text, _instructions, _schema, _models),) = asked
        self.assertIn("-    assert len(lines()) == 3\n+    assert len(lines()) >= 1", text)
        (entry,) = [e for e in markers.ledger_entries([{"body": c[3], "user": {"login": work.ACTIONS_BOT}, "created_at": fx.ago(minutes=1)}
                                                       for c in self.control.did("comment")], work.ACTIONS_BOT) if e.sha == check["head"]]
        self.assertEqual((entry.verdict, entry.by), ("request_changes", testreview.BY))
        self.assertIn("`tests/test_log.py:6`", " ".join(entry.reasons))

    def test_a_test_reviewer_that_cannot_judge_holds_the_change(self):
        dest, base = self.changed()
        check = self.check(dest, base)
        for answer in (("not_configured", "no gate model of another family than the change's writer", ""), ("ok", "", "Looks fine.")):
            self.control.log.clear()
            state, _asked, gated = self.run_through(check, answer, self.approve_all(check))
            self.assertEqual((state, gated), ("unavailable", False), answer)

    def test_what_a_behaviour_change_never_opens(self):
        # A deletion, test configuration, and a gated test of the control repository.
        dest, base, _ = self.fresh()
        sh(dest, "rm", "-q", "tests/test_log.py", env=BASE_ENV)
        sh(dest, "commit", "-q", "-m", "drop the test", env=BASE_ENV)
        self.assertIn("an existing test file", self.check(dest, base)["reason"])
        dest, base, _ = self.fresh()
        write(dest, "jest.config.js", "module.exports = {bail: false};\n")
        self.assertIn("test configuration", self.check(dest, base)["reason"])
        control = dict(NEW, repo=fx.CONTROL)
        dest, base, _ = self.fresh()
        write(dest, "broker/tests/test_acts.py", "def test_acts():\n    assert 1\n")
        self.assertIn("only when its ticket names it", self.check(dest, base, inputs=control, cfg=fx.gated_cfg())["reason"])


if __name__ == "__main__":
    unittest.main()
