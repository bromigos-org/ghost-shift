"""Recorded outputs open together (agentlib/outputs.py; docs/security.md, "Grants
the tick makes"). PC-Principal#96 was finished on 26 December 2026 and stopped
twice for the same eight golden files: an opening was one file, a ticket had
three, and its kept patch could hold four. No network."""

import dataclasses
import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, CONTROL, EPOCH, NOW, FakeGitHub

import act
import ghosts_mcp
import review
import test_act_and_work as W
import test_filed_tests as filed
import test_patch_goes_on as tp
import test_unstick as tu
import work
from agentlib import feed, grants, markers, outputs, planner, readypatch, unstick
from test_needs_file import lead_plan, opens

GOLDENS = [f"internal/characterization/testdata/{name}.golden" for name in (
    "ambient_session", "channel_activity_answer", "chat_thread", "conversation_failures", "conversation_in_guild", "conversation_server_lookup",
    "long_and_empty_replies", "mention_commands")]
MODE = "file mode"


def diff(path, added="+GET /channels/200", head=""):
    return f"{head}--- a/{path}\n+++ b/{path}\n@@ -3,3 +3,4 @@\n POST /typing\n{added}\n-GET /messages?limit=50\n+GET /messages?limit=50 (guarded)\n POST /messages\n"


def section(path, text=None):
    return f"## Ready patch for {path}\n\nWhy: the command asks Discord first.\nTests: go test ./internal/characterization\n\n```diff\n{text or diff(path)}```\n"


def patches(paths, repo="app", texts=None):
    return readypatch.checked("\n".join(section(p, (texts or {}).get(p)) for p in paths), repo, CONTROL)


class WhatOneIs(unittest.TestCase):
    def test_by_its_name(self):
        for path in (*GOLDENS, "tests/golden/a.json", "web/__snapshots__/a.test.tsx.snap", "src/Parser.approved.txt", "docs/a.approved.md", "cmd/testdata/in/page.html", "x.snap"):
            self.assertTrue(outputs.recorded(path, "app", CONTROL), path)
        for path in ("testdata/main.go", "testdata/run.sh", "golden/test_a.py", "__snapshots__/a.ts", "testdata/Makefile", "src/A.approved.cs", "testdata/package.json",
                     "testdata/jest.config.json", "testdata/CLAUDE.md", "golden/README.md", "testdata/notes.md", "tests/test_parser.py", "src/parser.json", ".github/workflows/x.golden", ".github/testdata/a.json",
                     "testdata/pyproject.toml", ".golden", "../testdata/a.json", "", "testdata"):
            self.assertFalse(outputs.recorded(path, "app", CONTROL), path)

    def test_never_an_engine_file(self):
        self.assertTrue(outputs.recorded("broker/testdata/a.json", "app", CONTROL))
        for path in ("broker/testdata/a.json", "mergequeue/testdata/a.json", ".forgejo/testdata/a.json"):
            self.assertFalse(outputs.recorded(path, CONTROL, CONTROL), path)

    def test_never_one_that_runs(self):
        for text in (diff("a", head=f"new {MODE} 100755\n"), diff("a", head="index 1234567..89abcde 100755\n"), "--- a/a\n+++ b/a\n@@ -1,2 +1,2 @@\n-#!/bin/sh\n+x\n y\n",
                     "--- /dev/null\n+++ b/a\n@@ -0,0 +1 @@\n+#!/bin/sh\n"):
            self.assertTrue(outputs.problem(text), text)
        for text in (diff("a"), "--- a/a\n+++ b/a\n@@ -12,2 +12,2 @@\n-#!/bin/sh\n+x\n y\n"):
            self.assertEqual(outputs.problem(text), "", text)


class TheKeptPatch(unittest.TestCase):
    def test_eight_beside_four_others_and_forty_at_most(self):
        found, problems = patches(GOLDENS)
        self.assertEqual(([p["path"] for p in found], problems), (GOLDENS, []))
        others = [f"tests/test_{n}.py" for n in range(5)]
        found, problems = patches([*others, *GOLDENS])
        self.assertEqual(([p["path"] for p in found], problems), ([*others[:4], *GOLDENS], ["more than 4 ready patches; the rest were left out"]))
        many = [f"testdata/{n}.golden" for n in range(42)]
        found, problems = patches(many)
        self.assertEqual((len(found), problems), (outputs.MOST, ["more than 40 recorded outputs; the rest were left out"]))

    def test_forty_fit_one_comment_and_one_ledger_line(self):
        long = "x" * 1400
        text = "\n".join(section(f"internal/characterization/testdata/{'n' * 60}{n}.golden").replace("the command asks Discord first.", long) for n in range(40))
        found, _problems = readypatch.checked(text, "app", CONTROL)
        self.assertEqual(len(found), 40)
        self.assertLess(len(readypatch.comment_text(found, "agent/issue-7", 0)) + readypatch.MAX_TOTAL_CHARS - sum(len(p["diff"]) for p in found), 65000)
        line = readypatch.request_comment("app", 7, 0, 1, "T", 1, "agent/issue-7", found)
        (entry,) = readypatch.entries([fx.comment(line, user=ACTIONS_BOT)], ACTIONS_BOT, CONTROL)
        self.assertEqual(entry["patches"], found)


class TheLine(unittest.TestCase):
    TASK = "a" * 32

    def line(self, listed=GOLDENS, **more):
        return grants.line("app", 7, EPOCH, listed[0], fx.TICK_RUN, "The guard asks first.", "lead", task=self.TASK, listed=listed, **more)

    def read(self, text):
        return grants.lines([fx.comment(text, user=ACTIONS_BOT, id=5)], ACTIONS_BOT)

    def test_it_names_each_file_and_is_one_opening(self):
        text = self.line()
        self.assertTrue(all(path in text for path in GOLDENS))
        found = self.read(text)
        self.assertEqual([g["path"] for g in found], GOLDENS)
        self.assertEqual(grants.count(found), 1)
        others = self.read(grants.line("app", 7, EPOCH, "tests/test_a.py", 1, "x", "lead", task=self.TASK)) + self.read(
            grants.line("app", 7, EPOCH, "tests/test_b.py", 1, "x", "lead", task=self.TASK)) + self.read(grants.line("app", 7, EPOCH, "tests/test_c.py", 1, "x", "lead", task=self.TASK))
        self.assertEqual(grants.opened(found + others, "app", 7, EPOCH, {GOLDENS[2]}), (*[p for p in GOLDENS if p != GOLDENS[2]], "tests/test_a.py", "tests/test_b.py"),
                         "one of three, and one a person took back is shut alone")

    def test_a_list_that_is_not_the_one_written_opens_nothing(self):
        text = self.line()
        for wrong in (text.replace("chat_thread", "chat_other"), text.replace("outputs=8:", "outputs=7:"), text.replace(" by=lead", ""), text.replace(f"\n{json.dumps(GOLDENS)}", ""),
                      text.replace(f" task={self.TASK}", ""), text.replace(f" path={GOLDENS[0]}", f" path={GOLDENS[1]}")):
            self.assertNotEqual(wrong, text)
            self.assertEqual(self.read(wrong), [], wrong[:200])
        for bad in ([GOLDENS[0]] * 2, [f"testdata/{n}.golden" for n in range(41)], ["a b"]):
            with self.assertRaises(ValueError):
                self.line(bad)
        with self.assertRaises(ValueError):
            grants.line("app", 7, EPOCH, GOLDENS[0], 1, "x", listed=GOLDENS)

    def test_only_the_recorded_outputs_of_it_are_opened(self):
        """Whatever a line of the list form names, code asks again what each file is."""
        found = self.read(self.line([GOLDENS[0], "tests/test_auth.py", "AGENTS.md"]))
        self.assertEqual([g["path"] for g in found if grants.may(g, "app", CONTROL)], [GOLDENS[0]])
        gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_repo(CONTROL)
        gh.state_issue("Grants", 9, [fx.comment(self.line([GOLDENS[0], "tests/test_auth.py"]), user=ACTIONS_BOT, at=fx.ago(minutes=20), id=1)])
        trusted = grants.trusted(gh, fx.cfg(), "app", 7, EPOCH, NOW, text=self.TASK, history=lambda: [])
        self.assertEqual([g["path"] for g in trusted], [GOLDENS[0]])
        gh.edited_nodes = ("IC_1",)
        self.assertEqual(grants.trusted(gh, fx.cfg(), "app", 7, EPOCH, NOW, text=self.TASK, history=lambda: []), [])

    def test_the_stores_copy_is_compared_file_by_file(self):
        on_github = dict(fx.comment(self.line(), user=ACTIONS_BOT, id=5), node_id="IC_5")
        copy = {k: v for k, v in on_github.items() if k != "node_id"}
        with mock.patch("agentlib.ledgerread.one_comment", return_value=on_github):
            self.assertEqual([g["path"] for g in grants.never_edited(FakeGitHub(), fx.cfg(), grants.lines([copy], ACTIONS_BOT))], GOLDENS)


class OneAnswer(unittest.TestCase):
    """The ticket as it stood: stopped, its report naming the eight files, its kept patch changing them."""

    def tick(self, requests=(), paths=GOLDENS, texts=None, granted=(), taken=(), listed=None, narrowed=False, owners=None):
        gh = self.gh = FakeGitHub()
        gh.add_repo("app")
        gh.add_repo(CONTROL)
        gh.trees = {"app": [*GOLDENS, "tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "main.go"]}
        gh.add_issue("app", 7, labels=("agent-ready", "agent-blocked"))
        gh.items["app"][-1].update(title="Guard private threads", body="The command checks access before it reads history.", user={"login": "mallory"})
        said = "\n".join(f"> agent-may-edit: {path}" for path in paths)
        gh.comment_map[("app", 7)] = [fx.comment(f"The agent says this cannot be done honestly as asked, and why:\n\n> Needs fixture access.\n>\n{said}", user=fx.BOT, at=fx.ago(minutes=20))]
        gh.opt_comments[("app", 7)] = [fx.opt_comment(f"agent-may-not-edit: {path}") for path in taken]
        gh.run_ledger(fx.started("app", 7))
        found, problems = patches(paths, texts=texts)
        self.assertEqual(problems, [])
        if found:
            gh.state_issue("Reviews", 2, [fx.comment(readypatch.request_comment("app", 7, 0, fx.work_run("app", 7), "T", 91, "agent/issue-7", found), user=ACTIONS_BOT, at=fx.ago(minutes=30))])
        task = markers.task_hash("Guard private threads", "The command checks access before it reads history.")
        lines = [grants.line("app", 7, EPOCH, path, fx.TICK_RUN, "x", "lead", task=task) for path in granted]
        lines += [grants.line("app", 7, EPOCH, listed[0], fx.TICK_RUN, "x", "lead", task=task, listed=listed)] if listed else []
        gh.state_issue("Grants", 81, [fx.comment(text, user=ACTIONS_BOT, at=fx.ago(minutes=12), id=700 + n) for n, text in enumerate(lines)])
        cfg = fx.cfg()
        self.p = lead_plan(gh, requests, cfg=dataclasses.replace(cfg, owner_tests={**cfg.owner_tests, "app": owners}) if owners else None)
        return next((c for c in self.p["unstick_queue"] if c["card"] == "app#7"), {})

    def test_the_question_names_the_eight_with_what_changes_in_each(self):
        card = self.tick()
        self.assertEqual((card["class"], card["open_path"]), ("needs_file", GOLDENS[0]))
        self.assertIn("open", card["moves"])
        self.assertEqual([row["path"] for row in card["outputs"]], GOLDENS)
        self.assertEqual(card["outputs"][1], {"path": GOLDENS[1], "added": 2, "removed": 1,
                                              "lines": ["+GET /channels/200", "-GET /messages?limit=50", "+GET /messages?limit=50 (guarded)"]})
        f = feed._Feed.__new__(feed._Feed)
        f.now, f.plan = NOW, self.p
        entry = next(e for e in f.for_unstick() if e["card"] == "app#7")
        self.assertEqual((entry["outputs"], entry["open_outputs"]), (card["outputs"], card["open_outputs"]))

    def test_one_answer_opens_the_list(self):
        card = self.tick()
        self.tick([opens(card, open_outputs=card["open_outputs"])])
        (move,) = [a for a in self.p["actions"] if a["type"] == "unstick"]
        self.assertEqual((move["fields"]["open_path"], move["fields"]["outputs"]), (GOLDENS[0], GOLDENS))
        self.assertIn("opened the 8 recorded output(s) its kept patch changes", move["line"])
        item = self.gh.items["app"][-1]

        def carried_out(taken=(), **changes):
            write, control = FakeGitHub(), FakeGitHub()
            write.add_repo("app")
            write.issue = lambda owner, name, number: dict(item)
            write.opt_comments[("app", 7)] = [fx.opt_comment(t) for t in taken]
            with mock.patch.object(act.runtime, "now", return_value=NOW), mock.patch.dict("os.environ", {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
                act.Actor(fx.cfg(), write, control, "main").run({"actions": [{**move, "fields": {**move["fields"], **changes}}]})
            return [str(call[-1]) for call in control.did("comment")], [str(call[-1]) for call in write.did("comment")]
        ledgers, said = carried_out()
        self.assertEqual(["agent-grant " in ledgers[0], "agent-unstick " in ledgers[1], len(ledgers)], [True, True, 2], "one line for the list, then the move")
        self.assertEqual([g["path"] for g in grants.lines([fx.comment(ledgers[0], user=ACTIONS_BOT)], ACTIONS_BOT)], GOLDENS)
        self.assertEqual([m["outputs"] for m in unstick.lines([fx.comment(ledgers[1], user=ACTIONS_BOT)], ACTIONS_BOT)], [GOLDENS], "for the later reviews")
        self.assertTrue(all(path in said[0] for path in GOLDENS))
        for refused in ({"outputs": [*GOLDENS, "tests/test_a.py"]}, {"taken": [f"agent-may-not-edit: {GOLDENS[3]}"]}):
            self.assertEqual(carried_out(**refused), ([], []), "asked again at the write, and nothing is opened")

    def test_the_next_run_starts_with_the_eight_open(self):
        self.tick(listed=GOLDENS)
        self.assertNotIn("needs_file", [c["class"] for c in self.p["unstick_queue"]])
        permitted = grants.openings(grants.lines(self.gh.comment_map[(CONTROL, 81)], ACTIONS_BOT), "app", 7, EPOCH, set())
        self.assertEqual(permitted, [GOLDENS])
        with mock.patch.dict(os.environ, {"GRANTED": json.dumps(permitted)}):
            task = work.the_task(fx.cfg(), self.gh, {"repo": "app", "issue": "7", "epoch": EPOCH}, self.gh.items["app"][-1], vouched="")
        self.assertEqual(set(GOLDENS) - set(task.opened), set())

    def test_another_change_than_the_one_read_opens_nothing(self):
        card = self.tick()
        self.tick([opens(card, open_outputs=card["open_outputs"])], texts={GOLDENS[4]: diff(GOLDENS[4], "+GET /guilds/1/members")})
        self.assertEqual([a for a in self.p["actions"] if a["type"] == "unstick"], [])

    def test_a_lead_that_never_saw_the_list_opens_the_one_file(self):
        self.tick([opens(self.tick())])
        (move,) = [a for a in self.p["actions"] if a["type"] == "unstick"]
        self.assertNotIn("outputs", move["fields"])
        self.assertIn(f"VECTOR opened {GOLDENS[0]} for this ticket", move["line"])

    def test_what_is_left_out_of_the_list(self):
        rows = lambda **more: [row["path"] for row in self.tick(**more).get("outputs") or ()]  # noqa: E731
        self.assertEqual(rows(taken=[GOLDENS[3]]), [p for p in GOLDENS if p != GOLDENS[3]])
        self.assertEqual(rows(owners={GOLDENS[2]: ("a",)}), [p for p in GOLDENS if p != GOLDENS[2]])
        self.assertEqual(rows(texts={GOLDENS[5]: diff(GOLDENS[5], head="index 1234567..89abcde 100755\n")}), [p for p in GOLDENS if p != GOLDENS[5]])
        self.assertEqual(rows(paths=[*GOLDENS, "tests/test_a.py"]), GOLDENS, "a test is asked for by itself")
        self.assertEqual(rows(granted=["tests/test_a.py", "tests/test_b.py"]), GOLDENS, "it is the third opening")
        self.assertEqual(rows(granted=["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]), [], "no fourth")

    def test_kept_over_the_systems_own_restart_it_is_one_line_again(self):
        old = grants.lines([fx.comment(TheLine().line(), user=ACTIONS_BOT, at=fx.ago(minutes=50), id=3)], ACTIONS_BOT)
        with mock.patch.object(grants, "since_line", return_value=""):
            again, _ended = grants.carry([dict(g, epoch="20261127T100000Z") for g in old], [{"move": "again", "where": "issue", "at": markers.parse_time(fx.ago(minutes=31)), "request": "r"}],
                                         [dict(fx.labeled("agent-ready", actor=fx.BOT, at=fx.ago(minutes=30)))],
                                         markers.parse_time(fx.ago(minutes=30)).strftime("%Y%m%dT%H%M%SZ"), "", NOW, fx.BOT, "agent-ready", {GOLDENS[1]})
        self.assertEqual(list(again), [p for p in GOLDENS if p != GOLDENS[1]])


class BesideAPullRequest(tp.Goes):
    """A run that published the rest: one question for the list, and none of them is a person's for being the fourth."""

    def test_one_question_for_all(self):
        with mock.patch.object(tp, "patches", lambda *paths: patches(paths, repo="control")[0]):
            self.tick(left=GOLDENS)
            (card,) = self.p["unstick_queue"]
            self.assertEqual(([row["path"] for row in card["outputs"]], self.kinds()), (GOLDENS, []))
            self.assertNotIn("opened after this one", card["stop"])
            self.tick(left=[*GOLDENS, tp.SHUT, tp.SHUT2, tp.SHUT3])
            self.assertEqual(self.p["unstick_queue"], [], "four openings: a person's, as before")
            self.tick(left=[f"testdata/{n}.golden" for n in range(40)])
            self.assertEqual(len(self.p["unstick_queue"][0]["outputs"]), 40)


class TheRun(W.WorkBase):
    def judged(self, path, mode=False):
        self.remote()
        W.commit(self.seed, GOLDENS[0], "GET /messages\n")
        W.sh(self.seed, "push", "-q", self.bare, "main")
        dest, base, _ = self.clone()
        W.agent(dest, path, "GET /channels/200\nGET /messages\n")
        if mode:
            os.chmod(os.path.join(dest, path), 0o755)
            W.sh(dest, "add", "-A", env=W.BASE_ENV)
            W.sh(dest, "commit", "-q", "--amend", "--no-edit", env=W.BASE_ENV)
        bundle = os.path.join(self.tmp.name, "b.bundle")
        W.sh(dest, "bundle", "create", "-q", bundle, f"{base}..agent/issue-7")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": W.REAL_PATH}), tempfile.TemporaryDirectory() as area:
            return work.check_bundle(fx.cfg(), W.NEW, self.url, "t", bundle, base, "main", area, "123", GOLDENS)

    def test_its_text_may_change_and_its_mode_may_not(self):
        self.assertTrue(self.judged(GOLDENS[0])["ok"])
        self.setUp()
        self.assertIn("a recorded output: its text may change, its mode may not", self.judged(GOLDENS[0], mode=True)["reason"])

    def test_what_a_job_is_handed_is_held_to_the_same(self):
        inputs = {"repo": "app", "issue": "7", "epoch": EPOCH}
        for given, holds in (([GOLDENS], True), ([GOLDENS, "tests/test_a.py"], True), ([[*GOLDENS, "tests/test_a.py"]], False), ([[]], False), ([[GOLDENS]], False), ([[1]], False),
                             ([[f"testdata/{n}.golden" for n in range(41)]], False)):
            with self.subTest(given=given), mock.patch.dict(os.environ, {"GRANTED": json.dumps(given)}):
                self.assertEqual(work.granted_for(fx.cfg(), inputs), given if holds else [])


class TheReviewer(W.Stages):
    def test_it_is_told_which_and_what_to_say_of_each(self):
        self.check.update(tests=GOLDENS[:2], paths=[*GOLDENS[:2], "src/a.go"])
        self.handoff(**{"pr-title.txt": "x"})
        real = work.the_task
        with mock.patch.object(work, "the_task", lambda *a, **k: dataclasses.replace(real(*a, **k), opened=tuple(GOLDENS))):
            self.assertEqual(self.verify(GRANTED=json.dumps([GOLDENS])), "review")
        facts, names, _prompt = self.facts_and_names()
        self.assertIn("2 changed file(s) are recorded outputs, opened for this ticket as one list with VECTOR's yes. Say in your summary, for each of them", facts)
        self.assertNotIn("golden", facts, "a file's name is the author's text")
        for path in GOLDENS[:2]:
            self.assertIn(f"{outputs.NAMED}: {path}", names)
        self.assertNotIn(GOLDENS[2], names, "one it did not change")

    def test_the_published_text_names_them(self):
        self.check.update(tests=GOLDENS[:2], paths=[*GOLDENS[:2], "src/a.go"])
        self.handoff(**{"pr-title.txt": "Guard private threads", "pr-body.md": "It asks first."})
        real = work.the_task
        with mock.patch.object(work, "the_task", lambda *a, **k: dataclasses.replace(real(*a, **k), opened=tuple(GOLDENS))):
            self.finish(GRANTED=json.dumps([GOLDENS]))
        ((_, _, _, body, _, _),) = self.gh.did("create_pull")
        self.assertIn(outputs.receipt_part(GOLDENS[:2]), body)
        self.assertNotIn(GOLDENS[2], body)


for _mine, _theirs in ((BesideAPullRequest, tp.Goes), (TheReviewer, W.Stages)):
    for _name in [n for n in dir(_theirs) if n.startswith("test_")]:
        setattr(_mine, _name, None)          # those run in their own files
del _mine, _theirs              # a class the module names is one its tests are looked for in


class ALaterReview(unittest.TestCase):
    """Of the published change: the default branch moved, or somebody pushed. It reads VECTOR's own move on the ticket."""

    def prompt(self, move="open", listed=GOLDENS, changed=(GOLDENS[1], GOLDENS[4], "src/a.go"), run=fx.TICK_RUN, issue=7, **over):
        case = filed.stage(filed.review_cases.Review, self)
        case.gh.diffs[("app", W.SHA)] = "diff --git a/p.go b/p.go\n+x\n"
        case.gh.files[("app", 12)] = [{"filename": path, "status": "modified"} for path in changed]
        case.env(IN_REPO="app", IN_PR="12", IN_SHA=W.SHA, IN_ACCOUNT="1", IN_EPOCH=EPOCH, CONTROL_TOKEN="t")
        line = unstick.comment(("app", issue), "needs_file", move, False, "issue", 0, "d" * 32, run, {"why": "The guard asks first.", "outputs": listed}, None)
        case.control.add_repo(CONTROL)
        case.control.state_issue("Unstick", 44, [dict(fx.comment(line, user=ACTIONS_BOT, at=fx.ago(minutes=12), id=900), **over)])
        with mock.patch.object(review, "GitHub", lambda *_a, **_k: case.control):
            self.assertEqual(review.fetch(), 0)
        return case.get("agent-review", "prompt.md")

    def test_it_is_told_which_as_the_first_one_was(self):
        prompt = self.prompt()
        self.assertIn("- " + outputs.FACT.format(n=2), prompt)
        for path in GOLDENS:
            (self.assertIn if path in (GOLDENS[1], GOLDENS[4]) else self.assertNotIn)(f"{outputs.NAMED}: {path}", prompt)

    def test_nothing_is_said_where_nothing_was_opened(self):
        for over in ({"changed": ["src/a.go"]}, {"move": "rule", "created_at": fx.ago(minutes=70), "updated_at": fx.ago(minutes=70)}, {"listed": []}, {"listed": GOLDENS[2:4]}, {"issue": 8}, {"run": 1},
                     {"updated_at": fx.ago(minutes=2)}, {"user": {"login": "mallory"}}):
            with self.subTest(over):
                self.assertNotIn("recorded output", self.prompt(**over))


class AnAnswerInsideARun(unittest.TestCase):
    """Q-542: "Open the 8 goldens for -update" was answered "open", and nothing was opened."""

    def test_the_offer_is_refused_with_the_way_that_works(self):
        ask = {"expires_in": 86400, "question": "Which guard?", "options": [
            {"id": "open", "kind": "choose", "label": "Open the 8 goldens for -update", "effect": "Goldens regenerated."},
            {"id": "failopen", "kind": "alternative", "label": "Cache-based check", "effect": "Goldens untouched, a fail-open guard; golden files stay."}]}
        said = ghosts_mcp.ask_problem(ask)
        self.assertIn("option 1 offers to open a file", said)
        self.assertIn("OUT/ready-patch.md", said)
        self.assertEqual(ghosts_mcp.ask_problem({**ask, "options": [dict(ask["options"][1], id="a"), dict(ask["options"][1], id="b")]}), "")

    def test_every_answer_says_it_opened_nothing(self):
        page = (200, {"resolutions": [{"request_id": "req_x", "state": "answered", "choice": "open", "option_kind": "choose", "resolution": {"role": "lead"}}], "next": 1})
        with mock.patch.object(ghosts_mcp, "with_retries", return_value=page), mock.patch.object(ghosts_mcp, "heard"):
            said = ghosts_mcp.wait_for_answer({}, {"category": "direction"}, {"short_id": "Q-542", "request_id": "req_x", "lead": "heard"}, clock=lambda: 0.0)
        self.assertEqual(said["answer"]["choice"], "open")
        self.assertIn("It opened no file, whatever it says", said["note"])


if __name__ == "__main__":
    unittest.main()
