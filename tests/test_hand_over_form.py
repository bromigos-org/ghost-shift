"""A run's own hand-over is read before the run ends (docs/how-it-works.md,
"When the work belongs in another repository"; agentlib/otherrepo.py `faults`,
agentlib/continuation.py `fix_handover`, scripts/work.py `handover_check`).

In the two days to 2026-12-24 ghosts wrote 28 hand-overs. 15 were refused for
their form (a `size` in words, a long `learned`, a remark in a path, a long
title, one repository twice), 2 more by the ticket standard at the tick, and
no ghost was ever told: the tickets went back to the same repository.

No CLI and no network: a stand-in for the CLI call, and real git."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
from unittest import mock

import fake_github  # noqa: F401  (puts scripts/ on the path)
import work
from agentlib import continuation as C, otherrepo, policy as policies
from test_otherrepo import HERE, handed, part, pol


def faults(value) -> list:
    return otherrepo.faults(value if isinstance(value, str) else json.dumps(value), "app")


class Faults(unittest.TestCase):
    def test_a_hand_over_that_counts_has_none(self):
        for value in (handed(), handed(part(), HERE), ""):
            self.assertEqual(faults(value), [])

    def test_each_way_the_real_ones_were_refused_is_named_with_what_to_write(self):
        for value, words in ((part(size="large"), "one whole number"), (part(size="40 to 90 lines"), "one whole number"), (part(size="0"), "one whole number"),
                             (part(title="Send the due date with each task, and " + "more " * 10), "`title` is plain text of 8 to 70 characters (it has "),
                             (part(paths=["the list module"]), 'not a path: "the list module"'),
                             (part(paths=["server/list.py::test_due"]), 'not a path: "server/list.py::test_due"'),
                             (part(paths=[f"server/{n}.py" for n in range(policies.MAX_PATHS + 1)]), f"it has {policies.MAX_PATHS + 1}: name the files that matter most"),
                             (part(paths="server/a.py"), "it is not a list"),
                             (part(why="People ask, since `server/list.py` leaves it out of the answer."), '"Why it matters" has a path')):
            with self.subTest(words=words):
                (said,) = faults(handed(value))
                self.assertIn("part 1", said)
                self.assertIn(words, said)
        (said,) = faults(handed(part(), HERE, part()))
        self.assertIn("part 3 is another for `server`: make them one part", said)

    def test_all_of_them_at_once(self):
        found = faults(handed(part(size="large", title="Short"), {**HERE, "size": []}, learned="too short"))
        self.assertEqual(len(found), 4, found)
        self.assertEqual(len(faults({"learned": "short", "parts": []})), 2)

    def test_what_is_no_hand_over_at_all_is_said_too(self):
        for value, words in (("no", "it is not JSON"), ("[" * 9000, "it is not JSON"), ([], "exactly `learned` and `parts`"),
                             (handed(HERE), "where this run already is"), (" " * (otherrepo.MAX_FILE_BYTES + 1), "larger than")):
            (said,) = faults(value)
            self.assertIn(words, said)

    def test_what_the_rules_decide_is_never_in_it(self):
        """A file that always asks, or a matter only the owner decides, is the tick's to judge: nothing tells the ghost to word it away."""
        for value in (part(paths=[".github/workflows/release.yml"]), part("billing", title="Raise the price of the yearly plan")):
            self.assertEqual(faults(handed(value)), [])

    def test_the_recorded_reason_still_quotes_nothing_from_the_file(self):
        _made, why = otherrepo.parse_file(json.dumps(handed(part(paths=["a secret name"]))), "app")
        self.assertEqual(why, f"part 1's `paths` is a list of at most {policies.MAX_PATHS} different repository paths")

    def test_the_message_lists_them_and_asks_for_the_file_only(self):
        text = otherrepo.faults_message({"faults": [f"fault {n}" for n in range(otherrepo.MAX_FAULTS + 3)]})
        for words in (f"OUT/{otherrepo.FILE}", "- fault 0\n", "- and 3 more", "Change nothing else and commit nothing"):
            self.assertIn(words, text)

    def test_the_brief_says_what_the_file_is_held_to(self):
        text = otherrepo.brief("app", ["app", "server"])
        for words in ("one whole number", f"at most {policies.MAX_PATHS}", "No paths, commands or ids in `what` and `why`"):
            self.assertIn(words, text)


class Tidy(unittest.TestCase):
    """What is clear and only written another way counts, with nobody asked."""

    def made(self, value, **kw):
        made, why = otherrepo.parse_file(json.dumps(value), "app", **kw)
        self.assertEqual(why, "")
        return made

    def test_a_size_in_text_becomes_the_size(self):
        for said, size in (("40", 40), ("~40", 40), ("about 40 lines", 40), ("40 changed lines.", 40), ("1,200", 1200), (40.0, 40), ("small", 100), ("Medium", 400)):
            with self.subTest(said):
                self.assertEqual(self.made(handed(part(size=said)))["parts"][0]["size"], size)
        for unclear in ("large", "a few", "40-90", "-5", "4 or 5 lines", True, None, 40.5, ["40"]):
            self.assertEqual(len(faults(handed(part(size=unclear)))), 1, unclear)

    def test_a_remark_or_line_numbers_behind_a_path_come_off_it_and_the_path_stays_exact(self):
        given = ["server/list.py:40-52", "server/new_file.py (new)", "`server/a.py`", "server/b.py - the due date", "server/c.py \u2014 reads it", "server/list.py", "web/**", "server/d.py:4, 9", "desktop/", "desktop/**"]
        self.assertEqual(self.made(handed(part(paths=given)))["parts"][0]["paths"],
                         ["server/list.py", "server/new_file.py", "server/a.py", "server/b.py", "server/c.py", "web/**", "server/d.py", "desktop/**"])
        for unclear in ("server/list.py and server/a.py", "../x (up)", "/etc/", "server/a.py, server/b.py", ""):
            self.assertEqual(len(faults(handed(part(paths=[unclear])))), 1, unclear)

    def test_a_file_that_always_asks_still_asks_with_a_remark_behind_it(self):
        """What a part may do is judged on the bare path, so a remark can't hide it: that part waits for the lead's yes."""
        for said, path in ((".github/workflows/release.yml (add a step)", ".github/workflows/release.yml"), (".github/", ".github/**")):
            made = self.made(handed(part(paths=[said])))
            self.assertEqual(made["parts"][0]["paths"], [path])
            outcome, _rule, parts, _why = otherrepo.judge({"repo": "app", "issue": 12, **made}, title="T", kind="fix", depth=0, split=pol().split,
                                                          included={"app", "server"}, max_lines=1000, policy=pol(), asks=policies.reserved_glob)
            self.assertEqual((outcome, otherrepo.asks_first(parts[0], "app", (), policies.reserved_glob)), ("split", path))

    def test_findings_over_the_limit_are_cut_with_a_line_that_says_so(self):
        whole = "It starts here. " + "x" * 1400 + " end"
        for at, words in (("", "more characters]"), ("app#12", "more characters; all of it is in the comment on app#12]")):
            cut = self.made(handed(learned=whole), whole_at=at)["learned"]
            self.assertIn(len(cut), range(otherrepo.MAX_LEARNED - 5, otherrepo.MAX_LEARNED + 1))
            kept, note = cut.split(" [cut here: ")
            self.assertTrue(whole.startswith(kept) and note.endswith(words), note)
            self.assertEqual(len(kept) + int(note.split()[0]), len(whole), "the number left out is the number said")
        self.assertEqual(self.made(handed())["learned"], handed()["learned"])

    def test_the_repository_and_everything_else_stay_as_written(self):
        for value in (part("server (the API)"), part(title="x" * 71), part(what="short"), part(extra=1)):
            self.assertEqual(len(faults(handed(value))), 1)


class FixHandover(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        with open(os.path.join(self.dir.name, otherrepo.FILE), "w") as handle:
            handle.write("{}")
        self.now, self.first = 1000.0, {"ok": True, "turns": 10, "session_id": "s1", "subtype": "success", "tokens": {"input": 100}}
        self.calls = []

    def go(self, left, first=None, **kw):
        """`left`: the faults found at each reading, the last one again and again."""
        left = list(left)

        def check():
            found = left.pop(0) if len(left) > 1 else left[0]
            return {"faults": found} if found else None

        def call(text, resume, timeout):
            self.calls.append((text, resume))
            return {"ok": True, "turns": 2, "session_id": f"s{len(self.calls) + 1}", "subtype": "success", "tokens": {"input": 7}}
        return C.fix_handover(call, first or self.first, self.dir.name, self.now + 3600, check, otherrepo.faults_message, clock=lambda: self.now, **kw)

    def test_a_good_file_ends_the_run_as_it_was(self):
        self.assertEqual((self.go([[]]), self.calls), ((self.first, {"handover": "ok"}), []))

    def test_a_bad_one_goes_back_to_the_same_session_though_it_stopped_on_purpose(self):
        result, record = self.go([["`size` is wrong"], []])
        ((text, resume),) = self.calls
        self.assertIn("- `size` is wrong", text)
        self.assertEqual((resume, record), ("s1", {"handover": "ok", "handover_fixes": 1, "handover_turns": 2}))
        self.assertEqual((result["turns"], result["session_id"], result["tokens"]), (12, "s2", {"input": 107}))

    def test_at_most_twice(self):
        _result, record = self.go([["`size` is wrong"]])
        self.assertEqual([resume for _text, resume in self.calls], ["s1", "s2"])
        self.assertEqual(record, {"handover": "refused:cap", "handover_fixes": 2, "handover_turns": 4})

    def test_not_when_the_run_did_not_end_on_its_own_or_has_no_time(self):
        for change, why in (({"limited": True}, "limited"), ({"subtype": "timeout"}, "timeout"), ({"session_id": ""}, "no_session")):
            self.assertEqual(self.go([["wrong"]], dict(self.first, **change))[1], {"handover": f"refused:{why}"})
        self.assertEqual(self.go([["wrong"]], stopped=lambda: True)[1], {"handover": "refused:stopped"})
        _result, record = C.fix_handover(None, self.first, self.dir.name, self.now + 100, lambda: {"faults": ["wrong"]}, None, clock=lambda: self.now)
        self.assertEqual((record, self.calls), ({"handover": "refused:no_time"}, []))

    def test_a_check_that_breaks_never_fails_the_run(self):
        def broken():
            raise OSError("disk")
        self.assertEqual(C.fix_handover(None, self.first, self.dir.name, 9e9, broken, None), (self.first, {"handover": "error:OSError"}))


class TheWorkJob(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.repo, self.out = os.path.join(self.dir.name, "repo"), os.path.join(self.dir.name, "out")
        os.makedirs(self.repo)
        os.makedirs(self.out)
        self.git("init", "-q")
        self.base = self.commit("first")
        for patch in (mock.patch.dict(os.environ, {"BASE_SHA": self.base}), mock.patch.object(work, "restore_session", lambda *a: ("", "first_round")),
                      mock.patch.object(work, "save_session", lambda *a: "yes"), mock.patch.object(work, "contract_precheck", lambda *a: None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.inputs = {"round": 1, "mode": "new", "repo": "app", "issue": 12}

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, name):
        self.git("commit", "-q", "--allow-empty", "-m", name)
        return self.git("rev-parse", "HEAD")

    def write(self, value):
        with open(os.path.join(self.out, otherrepo.FILE), "w", encoding="utf-8") as handle:
            handle.write(json.dumps(value))

    def check(self, **over):
        return work.handover_check({**self.inputs, **over}, self.repo, self.out)

    def test_only_a_run_whose_hand_over_the_finish_job_would_read(self):
        self.assertIsNone(self.check(), "no file")
        self.write(handed(part(size="large")))
        self.assertEqual(len(self.check()["faults"]), 1)
        self.assertIsNone(self.check(mode="fix"))
        self.assertIsNone(self.check(issue=0, subject="ticket 7"))
        self.commit("its work")
        self.assertIsNone(self.check(), "a run with commits is judged on them")

    def test_the_writer_corrects_its_file_before_the_run_ends(self):
        for harness in ("claude", "codex"):
            self.write(handed(part(size="large")))
            texts = []

            def call(text, resume="", timeout_s=None):
                texts.append((text, resume))
                if resume:
                    self.write(handed())
                return {"ok": True, "turns": 3, "session_id": f"id{len(texts)}", "subtype": "success"}
            result, _writer = work.session_writer(self.inputs, harness, call, "prompt", self.repo, "t", keep=(
                C.Todos(), self.out, time.time() + 3600, lambda: False, None, self.check))
            self.assertEqual([resume for _text, resume in texts], ["", "id1"], harness)
            self.assertEqual({k: v for k, v in result["continuation"].items() if k.startswith("handover")},
                             {"handover": "ok", "handover_fixes": 1, "handover_turns": 3})
            self.assertEqual(otherrepo.parse_file(work.read_text(os.path.join(self.out, otherrepo.FILE)), "app"), (handed(), ""), "the finish job takes it")

    def test_a_run_with_no_hand_over_has_no_word_of_it(self):
        result, _writer = work.session_writer(self.inputs, "claude", lambda text, **kw: {"ok": True, "turns": 3, "session_id": "id1", "subtype": "success"},
                                              "prompt", self.repo, "t", keep=(C.Todos(), self.out, time.time() + 3600, lambda: False, None, self.check))
        self.assertNotIn("handover", result["continuation"])


if __name__ == "__main__":
    unittest.main()
