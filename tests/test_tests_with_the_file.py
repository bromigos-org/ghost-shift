"""The tests of a file VECTOR opens come with it (docs/security.md, "Grants the
tick makes"). From 22 to 26 December 2026, 34 openings on 26 tickets were for a
test, after another file was open already: 12 for a new test of the broker's that
the change itself wrote, 18 for an existing one that belongs to the file. No
network."""

import dataclasses
import json
import os
import subprocess
import tempfile
import unittest
from unittest import mock

import fake_github as fx
from fake_github import FakeGitHub, NOW

import act
import test_act_and_work as W
import test_patch_goes_on as tp
import work
from agentlib import controlpaths, feed, grants, readypatch, unstick, unstickplan
from test_needs_file import OPEN_WHY, opens

CONTROL = fx.CONTROL
ACTS, NEW, HERE = "broker/acts.py", "broker/tests/test_delete.py", "broker/tests/test_acts.py"
OPEN = [ACTS, grants.NEW_TEST]
BELL, MINE = "broker/bell.py", "broker/tests/test_bell.py"        # taken here as one that needs a line of its own, so a ticket is held for it


class ANewTestOfItsOwn(W.WorkBase):
    """What the change writes: a test of the broker module VECTOR opened, which main lacks."""

    def judged(self, path, opened=OPEN, text="import unittest\n", inputs=None, link=False):
        self.remote()
        for name, there in ((HERE, "import test_helpers_of_ours\nfrom test_other_things import one\n"), ("broker/tests/deep.py", 'load("test_by_name")\n'), (ACTS, "a = 1\n")):
            W.commit(self.seed, name, there)
        W.sh(self.seed, "push", "-q", self.bare, "main")
        dest, base, _ = self.clone()
        W.agent(dest, ACTS, "a = 2\n")
        W.agent(dest, path, text)
        self.dest = dest
        if link:
            os.remove(os.path.join(dest, path))
            os.symlink("test_acts.py", os.path.join(dest, path))
            W.sh(dest, "add", "-A", env=W.BASE_ENV)
            W.sh(dest, "commit", "-q", "--amend", "--no-edit", env=W.BASE_ENV)
        bundle = os.path.join(self.tmp.name, "b.bundle")
        W.sh(dest, "bundle", "create", "-q", bundle, f"{base}..agent/issue-7")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": W.REAL_PATH}), tempfile.TemporaryDirectory() as area:
            found = work.check_bundle(fx.gated_cfg(), dict(W.NEW, repo=CONTROL), self.url, "t", bundle, base, "main", area, "123", opened)
            with open(os.path.join(area, work.OPENED_FILE), "w", encoding="utf-8") as handle:
                json.dump({"opened": list(opened), "behaviour": False, "published": False, "default": "main"}, handle)
            self.carried = work.not_open(fx.gated_cfg(), dict(W.NEW, repo=CONTROL), area, dest, [], {}, "refs/remotes/origin/main")
        return found

    def test_it_opens_with_the_module_and_lands_as_any_file_there(self):
        found = self.judged(NEW)
        self.assertTrue(found["ok"], found["reason"])
        self.assertEqual((sorted(found["gated"]), found["closed"]), ([ACTS, NEW], []), "two reviews of two families, as before")
        self.assertEqual(self.carried, [], "and a start that carries it is not stopped for it")

    def test_nothing_else_opens(self):
        for path in ("broker/tests/conftest.py", "broker/tests/helper.py", "broker/tests/test_data.json", "broker/tests/deep/test_x.py", "broker/tests/test_X.py",
                     "broker/new_module.py", HERE, "broker/tests/test_helpers_of_ours.py", "broker/tests/test_other_things.py", "broker/tests/test_by_name.py",
                     "broker/tests/test_delete.sh"):
            with self.subTest(path=path):
                self.setUp()
                found = self.judged(path)
                self.assertEqual((found["ok"], self.carried), (False, [path]), found["reason"])

    def test_nothing_without_vectors_opening(self):
        self.assertFalse(self.judged(NEW, [ACTS])["ok"])
        self.assertEqual(self.carried, [NEW])

    def test_no_link_in_its_place(self):
        self.assertIn("symbolic link", self.judged(NEW, link=True)["reason"])

    def test_one_that_cannot_be_looked_for_is_shut(self):
        failed = subprocess.CompletedProcess([], 128, "", "")
        self.assertTrue(work.imported_in_broker(lambda *args: failed, ("main",), "test_delete"))
        self.assertFalse(grants.own_new_test(OPEN, NEW, lambda path: True, lambda name: False))
        with mock.patch.object(grants.controlpaths, "person_only", return_value="broker/tests/test_delete.py"):
            self.assertFalse(grants.own_new_test(OPEN, NEW, lambda path: False, lambda name: False), "a name on the owner's list")

    def test_what_brings_it(self):
        with_it = lambda *paths, repo=CONTROL, undo=(): grants.NEW_TEST in grants.with_new_test(paths, repo, CONTROL, undo)  # noqa: E731
        self.assertTrue(with_it(ACTS))
        self.assertTrue(with_it("scripts/work.py", "broker/broker.py"))
        for paths in ((), ("scripts/work.py",), (HERE,), ("broker/Dockerfile",)):
            self.assertFalse(with_it(*paths), paths)
        self.assertFalse(with_it(ACTS, repo="app"), "another repository's broker/ is its own")
        self.assertFalse(with_it(ACTS, undo={NEW}), "a person took back a test there")

    def test_the_task_has_it_from_vectors_grant_and_never_from_a_line(self):
        gh, issue = FakeGitHub(), dict(fx.issue(7, ("agent-ready",), title="Delete an act"), body=f"agent-may-edit: {ACTS}")
        gh.add_repo(CONTROL)
        gh.items[CONTROL] = [issue]
        inputs = dict(W.NEW, repo=CONTROL)
        for given, has in (([], False), (["broker/broker.py"], True)):
            with mock.patch.dict(os.environ, {"GRANTED": json.dumps(given)}):
                task = work.the_task(fx.gated_cfg(), gh, inputs, issue, vouched="")
                self.assertEqual(grants.NEW_TEST in task.opened, has, given)
        self.assertTrue(work.policies.path_ok(grants.NEW_TEST), "a task handed on whole keeps it (item_task_text)")
        said = work.opened_words(task.opened)
        self.assertIn("a new test file for the broker module", said)
        self.assertNotIn(grants.NEW_TEST, said)
        self.assertNotIn("a new test file", work.opened_words([ACTS]))

    def test_a_ready_patch_that_writes_it_is_handed_on(self):
        part = lambda path, new: {"path": path, "why": "w", "tests": "t", "diff": f"--- {'/dev/null' if new else f'a/{path}'}\n+++ b/{path}\n@@ -0,0 +1 @@\n+x\n"}  # noqa: E731
        entry = {"repo": CONTROL, "issue": 7, "at": NOW, "pr": 0, "patches": [part(NEW, True), part("broker/tests/test_old.py", False)]}
        for opened, has in ((OPEN, True), ([ACTS], False)):
            with mock.patch.object(readypatch, "entries", return_value=[entry]), mock.patch.object(work, "ledger_client", return_value=self.gh), \
                    mock.patch.object(work.runtime, "ledger_comments", return_value=[]):
                said = work.patch_context(fx.gated_cfg(), dict(W.NEW, repo=CONTROL), opened, False, {}, "t")
            self.assertEqual(f"File: {NEW}" in said, has)
            self.assertNotIn("File: broker/tests/test_old.py", said)


class TheTestsItHas(tp.Goes):
    """One question names the existing tests of the file, and one answer opens those VECTOR picks."""
    FILES = {MINE: "import bell\nbell.one()\n", "broker/tests/test_bell_undo.py": "", "broker/tests/test_verbs.py": "from broker import bell\n# digest\n",
             "broker/tests/test_facts.py": "import facts\nbell = 1\n", "broker/tests/test_owners.py": "import bell\n",
             "broker/tests/test_outward_yes.py": "import bell\n", "tests/test_digest.py": "import bell\n", BELL: "", "docs/a.md": ""}

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        for path, text in self.FILES.items():
            os.makedirs(os.path.dirname(os.path.join(self.folder.name, path)), exist_ok=True)
            with open(os.path.join(self.folder.name, path), "w", encoding="utf-8") as handle:
                handle.write(text)
        real, listed = tp.cfg, {"control": {"broker/tests/test_owners.py": ("A.test_b",)}}
        self.listed = listed
        for patch in (mock.patch.object(controlpaths, "OWN_LINE", (*controlpaths.OWN_LINE, BELL)),
                      mock.patch.object(unstickplan.config_mod, "repo_root", return_value=self.folder.name),
                      mock.patch.object(FakeGitHub, "tree_paths", lambda gh, owner, repo, branch="main": sorted(self.FILES)),
                      mock.patch.object(tp, "cfg", lambda text: dataclasses.replace(real(text), owner_tests=self.listed))):
            patch.start()
            self.addCleanup(patch.stop)

    def offered(self, **more):
        self.tick(left=(more.pop("left", BELL),), **more)
        return [test["path"] for test in self.p["unstick_queue"][0].get("tests") or ()]

    def test_the_question_names_them_with_why(self):
        mine = [MINE, "broker/tests/test_bell_undo.py", "broker/tests/test_verbs.py"]
        self.assertEqual(sorted(self.offered()), [*mine, "tests/test_digest.py"], "not one that only has the word, not one on the owner's list or a person lands")
        real = tp.lead_plan

        def with_done_when(gh, *args, **more):
            next(i for i in gh.items["control"] if i["number"] == 7)["body"] = "The digest counts wrong.\n\nDone when: the digest no longer counts a file twice."
            return real(gh, *args, **more)
        with mock.patch.object(tp, "lead_plan", with_done_when):
            self.assertEqual(sorted(self.offered()), mine, "nor one its \"Done when\" opens already")
        f = feed._Feed.__new__(feed._Feed)
        f.now, f.plan = NOW, self.p
        (entry,) = f.for_unstick()
        self.assertEqual(set(self.p["unstick_queue"][0]) - set(entry), set(), "a field of the queue the lead never gets")
        self.assertEqual({test["path"]: test["why"] for test in entry["tests"]},
                         {MINE: "named after the file; imports it", "broker/tests/test_verbs.py": "imports it", "broker/tests/test_bell_undo.py": "named after the file"})

    def test_at_most_ten_and_none_where_there_is_no_list_or_no_room(self):
        with mock.patch.object(unstickplan, "TESTS_SHOWN", 1):
            self.assertEqual(self.offered(), [MINE])
        self.assertEqual(unstickplan.TESTS_SHOWN, 10)
        self.assertEqual(self.offered(granted=("scripts/act.py", "scripts/work.py")), [], "three files a ticket, as before")
        self.assertEqual(self.offered(left="scripts/agentlib/task.py"), [])
        self.listed = {}
        self.assertEqual(self.offered(), [], "a list that can't be read")

    def test_one_a_person_took_back_is_not_named(self):
        for line in (MINE, "broker/tests/test_b*"):
            with mock.patch.object(unstickplan.tasks, "taken_back", return_value={line}):
                self.assertNotIn(MINE, self.offered())

    def test_one_answer_opens_the_file_and_those_it_picks(self):
        self.offered()
        card = self.p["unstick_queue"][0]
        self.tick(left=(BELL,), requests=[opens(card, files=["broker/tests/test_verbs.py", "broker/tests/test_owners.py", MINE])])
        (move,) = [a for a in self.p["actions"] if a["type"] == "unstick"]
        self.assertEqual((move["fields"]["open_path"], move["fields"]["files"]), (BELL, ["broker/tests/test_verbs.py", MINE]))
        self.assertIn("the lead's open names broker/tests/test_owners.py, which it may not open with it", " ".join(self.p["warnings"]))
        item = next(i for i in self.gh.items["control"] if i["number"] == 7)

        def carried_out(**changes):
            write, control = FakeGitHub(), FakeGitHub()
            write.add_repo("control")
            write.issue = lambda owner, name, number: dict(item)
            with mock.patch.object(act.runtime, "now", return_value=NOW), mock.patch.dict("os.environ", {"GITHUB_RUN_ID": str(fx.TICK_RUN)}):
                act.Actor(tp.cfg(tp.BUSINESS), write, control, "main").run({"actions": [{**move, "fields": {**move["fields"], **changes}}]})
            return [text for text in (str(call[-1]) for call in control.did("comment")) if "agent-grant " in text or "agent-unstick " in text]
        lines = carried_out()
        self.assertEqual([next(p for p in ("agent-unstick", BELL, MINE, "broker/tests/test_verbs.py") if p in text) for text in lines],
                         [BELL, "broker/tests/test_verbs.py", MINE, "agent-unstick"], "the file first, each on a line of its own, then the move")
        self.assertTrue(all(f"epoch={fx.EPOCH}" in text and "by=lead" in text for text in lines[:3]), lines)
        self.assertIn(f"VECTOR opened {BELL} and `broker/tests/test_verbs.py` and `{MINE}` for this ticket", move["line"])
        self.assertEqual(carried_out(files=["broker/tests/test_outward_yes.py"]), [], "one a person lands: asked again at the write, and nothing is opened")

    def test_three_files_a_ticket_stay_three(self):
        three = [MINE, "broker/tests/test_bell_undo.py", "broker/tests/test_verbs.py"]
        for granted, kept in (((), three[:2]), (("scripts/act.py",), three[:1])):
            self.offered(granted=granted)
            self.tick(left=(BELL,), granted=granted, requests=[opens(self.p["unstick_queue"][0], files=three)])
            (move,) = [a for a in self.p["actions"] if a["type"] == "unstick"]
            self.assertEqual(move["fields"]["files"], kept, "those before it count, and the file itself")
            self.assertIn(f"the lead's open names {three[len(kept)]}, which it may not open with it", " ".join(self.p["warnings"]))

    def test_an_answer_without_a_word_on_them_is_as_before(self):
        self.offered()
        self.tick(left=(BELL,), requests=[opens(self.p["unstick_queue"][0])])
        (move,) = [a for a in self.p["actions"] if a["type"] == "unstick"]
        self.assertNotIn("files", move["fields"])
        self.assertIn(f"VECTOR opened {BELL} for this ticket: {OPEN_WHY} It starts with that file open;", move["line"])
        self.offered()
        for bad in ("x", ["a b"], [MINE] * 4):
            self.tick(left=(BELL,), requests=[opens(self.p["unstick_queue"][0], files=bad)])
            self.assertEqual([a for a in self.p["actions"] if a["type"] == "unstick"], [], bad)

    def test_the_order(self):
        texts = {f"tests/test_{name}.py": f"import queue\n{more}" for name, more in (("a", ""), ("b", "retry_after = 1\n"), ("queue", ""), ("late", ""), ("retry", ""))}
        found = [path for path, _why in unstickplan.belonging("queue", {**texts, "tests/test_other.py": "queue = 1\n"}, "The retry_after of tests/test_late.py is wrong.")]
        self.assertEqual(found, [f"tests/test_{name}.py" for name in ("late", "queue", "retry", "b", "a")], "named by the ticket, named after the file, then by its words")
        for line, counts in (("from agentlib import a, queue", True), ("from agentlib.queue import x", True), ("import queue as q", True), ("from agentlib import queue_two", False),
                             ("x = 1  # import queue", False), ("import a  # not queue", False)):
            self.assertEqual(bool(unstickplan.belonging("queue", {"tests/test_x.py": line + "\n"})), counts, line)


for name in [n for n in dir(tp.Goes) if n.startswith("test_")]:        # its helpers only: its own tests run where they are
    setattr(TheTestsItHas, name, None)


if __name__ == "__main__":
    unittest.main()
