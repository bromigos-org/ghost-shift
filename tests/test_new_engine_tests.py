"""A new test file in one of the engine's gated folders is the change's own, in every place that asks (docs/security.md,
"The control repository's own code"). On 2026-12-26 the check before publishing took control#6692's new broker test and the
check at the start of its next round took the same file out again: "the ticket does not open it (any more)". Its last run
could only leave it as a ready patch, and so did control#5397's. No network."""

import json
import os
import tempfile
import unittest
from unittest import mock

import fake_github as fx
import test_act_and_work as W
import test_patch_goes_on as tp
import work
from agentlib import readypatch
from fake_github import NOW, FakeGitHub

CONTROL = fx.CONTROL
KLING, CYCLES = "broker/tests/test_kling_offline.py", "broker/tests/test_backlog_cycle_backfill.py"
HERE, LATER = "broker/tests/test_acts.py", "broker/tests/test_came_later.py"      # on main all along; on main since the work left it
YES = "broker/tests/test_outward_yes.py"                                            # a name on the list of who may approve


class ANewOne(W.WorkBase):
    def judged(self, path, engine=(), text="import unittest\n", opened=()):
        """(did the publish check take it, what the start of the next round says is not open)."""
        self.remote()
        W.commit(self.seed, HERE, "import unittest\nX = 1\n")
        W.sh(self.seed, "push", "-q", self.bare, "main")
        dest, base, _ = self.clone()
        W.agent(dest, path, text)
        W.commit(self.seed, LATER, "import unittest\nY = 1\n")
        W.sh(self.seed, "push", "-q", self.bare, "main")
        W.sh(dest, "fetch", "-q", self.url, "+refs/heads/main:refs/remotes/origin/main", env=W.BASE_ENV)
        bundle = os.path.join(self.tmp.name, "b.bundle")
        W.sh(dest, "bundle", "create", "-q", bundle, f"{base}..agent/issue-7")
        inputs, engine = dict(W.NEW, repo=CONTROL), None if engine is None else list(engine)
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": W.REAL_PATH}), tempfile.TemporaryDirectory() as area:
            found = work.check_bundle(fx.gated_cfg(), inputs, self.url, "t", bundle, base, "main", area, "123", opened, engine=engine)
            with open(os.path.join(area, work.OPENED_FILE), "w", encoding="utf-8") as handle:
                json.dump({"opened": list(opened), "behaviour": False, "published": False, "default": "main", **({} if engine is None else {"engine": engine})}, handle)
            self.gated = found["gated"]
            return found["ok"], work.not_open(fx.gated_cfg(), inputs, area, dest, [], {}, "refs/remotes/origin/main")

    def test_both_checks_take_it(self):
        for path in (KLING, CYCLES, "broker/planusage.py", "broker/dmarc.py"):      # and a closed file no person merges, new or not
            with self.subTest(path=path):
                self.setUp()
                self.assertEqual((self.judged(path), self.gated), ((True, []), [path]), "and it lands on two reviews, as before")

    def test_what_stays_shut(self):
        for what, path, engine in (("a name on the list of who may approve", YES, ()), ("one main gained since the work left it", LATER, ()),
                                   ("a test main has", HERE, ()), ("a file a person merges", "broker/outwardyes.py", ()),
                                   ("a closed file in an outsider's ticket", "broker/planusage.py", None), ("one a person closed", "broker/dmarc.py", ("broker/*",)),
                                   ("one that needs a line of its own", "broker/broker.py", ()),
                                   ("an outsider's ticket", KLING, None), ("one a person closed", KLING, ("broker/tests/*",))):
            with self.subTest(what):
                self.setUp()
                self.assertEqual(self.judged(path, engine), (False, [path]))

    def test_the_file_an_earlier_run_wrote_is_handed_on(self):
        part = lambda path, new: {"path": path, "why": "w", "tests": "t", "diff": f"--- {'/dev/null' if new else f'a/{path}'}\n+++ b/{path}\n@@ -0,0 +1 @@\n+x\n"}  # noqa: E731
        entry = {"repo": CONTROL, "issue": 7, "at": NOW, "pr": 0, "patches": [part(KLING, True), part(HERE, False), part(YES, True)]}
        for engine, has in (([], True), (None, False), (["broker/tests/*"], False)):
            with self.subTest(engine=engine), mock.patch.object(readypatch, "entries", return_value=[entry]), \
                    mock.patch.object(work, "ledger_client", return_value=self.gh), mock.patch.object(work.runtime, "ledger_comments", return_value=[]):
                said = work.patch_context(fx.gated_cfg(), dict(W.NEW, repo=CONTROL), ["docs/a.md"], False, {}, "t", engine=engine)
                self.assertEqual([f"File: {path}" in said for path in (KLING, HERE, YES)], [has, False, False])


class TheTickKnowsIt(tp.Goes):
    def ask(self, path, tree):
        with mock.patch.object(FakeGitHub, "tree_paths", lambda gh, owner, repo, branch="main": tree):
            self.tick(left=(path,))
        return [card["open_path"] for card in self.p["unstick_queue"]], self.kinds()

    def test_nobody_is_asked_to_open_a_new_one(self):
        self.assertEqual(self.ask(KLING, ["docs/a.md", HERE]), ([], ["work"]))

    def test_vector_is_still_asked_for_the_others(self):
        for what, path, tree in (("main has it", HERE, ["docs/a.md", HERE]), ("main's files could not be read", KLING, [])):
            with self.subTest(what):
                self.assertEqual(self.ask(path, tree), ([path], []))


# Only this file's own tests of the class above: its parent's run in test_patch_goes_on.
for _name in [n for n in dir(tp.Goes) if n.startswith("test_")]:
    setattr(TheTickKnowsIt, _name, None)


if __name__ == "__main__":
    unittest.main()
