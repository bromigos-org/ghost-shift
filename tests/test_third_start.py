"""After two equal ends in a row, a third start needs a change (docs/lead.md
"The hand-off ladder"; docs/how-it-works.md "Turned down twice" and "The check
before hand-in").

Counted from the hand-off notes of 24 to 27 December 2026: 270 starts followed
two equal ends. In 178 nothing had changed in between, and five were approved.
"""

import dataclasses
import os
import subprocess
import time
import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW, SHA

import test_act_and_work as aw  # noqa: E402
import test_ladder
import test_own_files
import work
from agentlib import continuation as C, github, handincheck, ladder, markers, planner

DOWN = "Agents wrote it, and the reviewer has turned it down 2 times.\n\nNeeds a person: do it by hand."


def no(number, n, run, at, writer="claude", found=1):
    """A reviewer's no in the ledger, the `n`th of `app#number`, naming whose work it was (verdict.py writes `writer=`)."""
    line = fx.ledger("app", number, f"{n + 1:040x}", "request_changes", "medium", reasons=tuple(f"[new] a.py:{k} is wrong." for k in range(1, found + 1)), run=run, at=at, engine="gate")
    first, rest = line["body"].split("\n", 1)
    return {**line, "body": first.removesuffix(" -->") + (f" writer={writer}" if writer else "") + " -->\n" + rest}


class TheLadder(test_ladder.Planned):
    """A ticket turned down twice on Claude's work changes before it is written again."""

    def stopped(self, number=12, stop=None, writers=("claude", "claude")):
        super().stopped(number, stop)
        if stop == DOWN:
            self.noes = getattr(self, "noes", []) + [no(number, n, fx.register(5000 + number * 2 + n, "work.yml", f"work app#{number} new a{n + 1}"), fx.ago(hours=8 - n), writer)
                                                     for n, writer in enumerate(writers)]
            self.gh.state_issue("Reviews", 2, self.noes)

    def lines(self, *moves):
        self.gh.state_issue("Unstick", 88, [test_ladder.line("app#12", move, fx.ago(hours=6 - n), klass="turned_down", **more) for n, (move, more) in enumerate(moves)])

    def test_first_it_goes_to_vector_and_nobody_writes(self):
        self.stopped(stop=DOWN)
        p = self.plan()
        self.assertEqual(self.moves(p), [])
        (entry,) = p["unstick_queue"]
        self.assertEqual((entry["card"], entry["class"], entry["moves"]), ("app#12", "turned_down", ["narrow", "drop"]))

    def test_also_after_a_rung_another_stop_took(self):
        self.stopped(stop=DOWN)
        self.lines(("again", {}))
        p = self.plan()
        self.assertEqual((self.moves(p), [e["card"] for e in p["unstick_queue"]]), ([], ["app#12"]))

    def test_after_vector_the_other_family_once(self):
        self.stopped(stop=DOWN)
        self.lines(("narrow", {"request": "d" * 32}))
        (move,) = self.moves(self.plan())
        self.assertEqual((move["move"], move["writer"]), ("writer", "gpt"))
        self.assertIn("GPT takes the branch", move["line"])
        self.assertIn("If it stops again, the lead decides", move["line"])

    def test_then_the_lead_decides(self):
        self.stopped(stop=DOWN)
        self.lines(("narrow", {"request": "d" * 32}), ("writer", {"writer": "gpt"}))
        with mock.patch.object(planner.trackeritems, "target", return_value=("plane", "BROMI")):
            (move,) = self.moves(self.plan())
        self.assertEqual(move["move"], "builder")

    def test_another_stop_or_another_writers_work_climbs_as_before(self):
        for more in ({}, {"stop": DOWN, "writers": ("gpt", "gpt")}, {"stop": DOWN, "writers": ("claude", "gpt")}, {"stop": DOWN, "writers": ("claude", "")}, {"stop": DOWN, "writers": ()}):
            self.setUp()
            self.noes = []
            self.stopped(**more)
            (move,) = self.moves(self.plan())
            self.assertEqual(move["move"], "again", more)

    def test_every_way_it_can_go(self):
        both, one = ["claude", "gpt"], ["claude"]
        for done, tried, may, handed, expected in ((0, one, both, False, "vector"), (1, one, both, False, "vector"), (2, both, both, True, "vector"), (3, one, both, False, "writer"),
                                                   (3, both, both, False, "builder"), (3, one, one, False, "builder"), (3, one, both, True, "builder"), (4, one, both, False, "builder")):
            self.assertEqual(ladder.next_rung(done, tried, may, True, handed)[0], expected, (done, tried, may, handed))
        for rung in ("vector", "writer"):
            self.assertIn("another model" if rung == "vector" else "GPT", ladder.words(rung, "x", "gpt", turned_down=True))

    def test_those_that_wait_for_vector_take_no_reading_place(self):
        """More tickets turned down than the ladder reads a tick, and one it can move."""
        for number in range(200, 215):
            self.stopped(number, stop=DOWN)
        self.stopped(12)
        self.assertEqual([m["card"] for m in self.moves(self.plan())], ["app#12"])


class TwoNoesWhileTheFindingsShrink(unittest.TestCase):
    """lab-infra#2419, control#6473 and 32 more: the second no had fewer findings, and the count began again."""

    def planned(self, *noes, pr=False, reset=None, writer="claude"):
        self.gh = fx.FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7)
        entries = [no(7, n, fx.register(6000 + n, "work.yml", f"work app#7 new a{n + 1}", created=fx.ago(minutes=50 - 10 * n)), fx.ago(minutes=45 - 10 * n), writer, found)
                   for n, found in enumerate(noes)]
        self.gh.state_issue("Reviews", 2, entries)
        self.gh.run_ledger(*[fx.started("app", 7, mode="fix" if pr and n else "new", at=fx.ago(minutes=50 - 10 * n)) for n in range(len(noes))])
        if pr:
            head = f"{len(noes):040x}"
            self.gh.branch_pulls[("app", "agent/issue-7")] = [self.gh.add_pull("app", 12, 7, sha=head)]
            self.gh.checks[("app", head)] = [fx.check()]
        with mock.patch.object(planner._Planner, "unstick_reset_at", return_value=reset):
            return planner.build_plan(dataclasses.replace(fx.cfg(max_findings_rounds=20, max_no_progress_rounds=20), fix_rounds_while_findings_shrink=True), self.gh, NOW, 2, ())

    def kinds(self, p):
        return [a["type"] for a in p["actions"] if a["type"] in ("work", "stuck")]

    def test_a_third_run_does_not_start(self):
        for pr in (False, True):
            for noes in ((5, 1), (3, 2), (4, 4)):
                p = self.planned(*noes, pr=pr)
                self.assertEqual(self.kinds(p), ["stuck"], (noes, pr))
                (stop,) = [a for a in p["actions"] if a["type"] == "stuck"]
                self.assertEqual(planner.unstick_mod.classify(stop["comment"]), "turned_down")

    def test_another_writers_goes_on_while_they_shrink(self):
        for pr in (False, True):
            for writer in ("gpt", "lab", ""):
                self.assertEqual(self.kinds(self.planned(5, 1, pr=pr, writer=writer)), ["work"], (pr, writer))
            self.assertEqual(self.kinds(self.planned(4, 4, pr=pr, writer="gpt")), ["stuck"], pr)

    def test_a_second_does(self):
        for pr in (False, True):
            self.assertEqual(self.kinds(self.planned(5, pr=pr)), ["work"], pr)

    def test_after_the_leads_move_the_noes_since_count(self):
        """On a pull request: two before the move and one after it, then two after it, the second with fewer findings."""
        self.assertEqual(self.kinds(self.planned(5, 4, 3, pr=True, reset=NOW - timedelta(minutes=30))), ["work"])
        self.assertEqual(self.kinds(self.planned(5, 4, 1, pr=True, reset=NOW - timedelta(minutes=40))), ["stuck"])


    def test_a_look_waits_as_the_next_run_would(self):
        self.planned(5, 1, pr=True)
        cfg = dataclasses.replace(fx.cfg(max_findings_rounds=20, max_no_progress_rounds=20), fix_rounds_while_findings_shrink=True)
        planned = planner._Planner(cfg, self.gh, NOW, 2, ())
        planned.load_ledgers()
        planned.open_issues = {"app": {7: fx.issue(7, (), title="A")}}
        planned.pull_facts = {}
        for card in ({"repo": "app", "issue": 7, "pr": 12, "class": "turned_down"}, {"repo": "app", "issue": 7, "pr": 0, "class": "turned_down"}):
            with mock.patch.object(self.gh, "pulls_for_branch", return_value=[]):
                self.assertTrue(planned.look_held(card, (0, 20)))


class FinishedWorkNoReviewerReached(unittest.TestCase):
    """lab-infra#2078: started 16 times in 32 hours, each run without the same tool."""

    KEPT, TIP = "e" * 64, "d" * 40

    def planned(self, mode, runs, said=(), moved=None):
        self.gh = fx.FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_issue("app", 7)
        if mode == "fix":
            pull = self.gh.add_pull("app", 12, 7, sha=self.TIP)
            self.gh.branch_pulls[("app", "agent/issue-7")] = [pull]
            self.gh.checks[("app", self.TIP)] = [fx.check()]
        entries = [fx.ledger("app", 7, self.TIP, "request_changes", "high", engine="gate")]
        for n in range(runs):
            run = fx.register(810 + n, "work.yml", f"work app#7 {mode} a1")
            entries.append(fx.comment(markers.kept_marker("app", 7, 1 + n, run, run * 10, self.KEPT, SHA, self.TIP, "none" if mode == "fix" else "c" * 64, [run], False, pending_review=True),
                                      user=ACTIONS_BOT, at=fx.ago(minutes=46 + runs - n)))
            if n in said:
                entries.append(fx.ledger("app", 7, SHA, "unavailable", "unknown", run=run, at=fx.ago(minutes=46 + runs - n)))
        self.gh.state_issue("Reviews", 2, entries)
        with mock.patch.object(planner._Planner, "unread_ruled_at", return_value=moved):
            return planner.build_plan(fx.cfg(review_tries=3, review_retry_minutes=15), self.gh, NOW, 2, ())

    def work(self, p):
        return [a["reason"] for a in p["actions"] if a["type"] == "work"]

    def test_six_runs_that_brought_it_to_nobody_are_the_last(self):
        for mode in ("fix", "new"):
            self.assertEqual(self.work(self.planned(mode, 5)), ["resume"], mode)
            p = self.planned(mode, 6)
            self.assertEqual(self.work(p), [], mode)
            (stop,) = [a for a in p["actions"] if a["type"] == "stuck"]
            self.assertEqual(planner.unstick_mod.classify(stop["comment"]), "unreviewed")
            self.assertIn(SHA[:12], stop["comment"])

    def test_a_reviewer_that_said_not_now_is_waited_for(self):
        for mode in ("fix", "new"):
            self.assertEqual(self.work(self.planned(mode, 6, said=(1, 4))), ["resume"], mode)

    def test_vectors_ruling_starts_the_count_again(self):
        self.assertEqual(self.work(self.planned("fix", 6, moved=NOW - timedelta(minutes=49))), ["resume"])


class TheClaim(test_own_files.Case):
    """control#7143, #7144, #7084 and brodec#1628: an "already done" note that named a file of another repository."""

    def lines(self, path):
        text = {"broker/tests/test_acts.py": "a = 1\n", "docs/a.md": "one\ntwo\nthree\n"}.get(path)
        return None if text is None else len(text.split("\n"))

    def told(self, text):
        self.write("done-already.md", text)
        return handincheck.claim(self.out, work.done_refs, self.lines)

    def test_a_file_of_another_repository(self):
        found = self.told("The store does it: `docs/a.md:1-2`. The app too: `packages/account/src/sync.mjs:14`.")
        self.assertEqual((found["kind"], found["paths"], found["past"]), ("claim", ["packages/account/src/sync.mjs"], []))
        said = handincheck.purpose_message(found)
        self.assertIn("`packages/account/src/sync.mjs`: no such file on this repository's default branch", said)
        self.assertIn("OUT/blocked.md", said)

    def test_lines_past_the_end_and_no_lines_at_all(self):
        self.assertEqual(self.told("It is there: docs/a.md:90.")["past"], ["docs/a.md"])
        self.assertIn("it names no lines", handincheck.purpose_message(self.told("It is there.")))

    def test_a_right_claim_or_none_says_nothing(self):
        self.assertIsNone(handincheck.claim(self.out, work.done_refs, self.lines))
        self.assertIsNone(self.told("It is there: docs/a.md:2-3 and broker/tests/test_acts.py:1."))

    def test_the_session_goes_on_once_though_it_stopped_on_purpose(self):
        self.write("done-already.md", "It is there: packages/a.mjs:14.")
        texts = []

        def call(text, resume="", timeout_s=None):
            texts.append(text)
            return {"ok": True, "turns": 3, "session_id": "id", "subtype": "success"}
        keep = (C.Todos(), self.out, time.time() + 3600, lambda: False, None, None, lambda: None, lambda: handincheck.claim(self.out, work.done_refs, self.lines))
        with mock.patch.multiple(work, restore_session=lambda *_: ("", "first_round"), save_session=lambda *_: "yes", contract_precheck=lambda *_a, **_k: None):
            result, _writer = work.session_writer({"round": 1}, "claude", call, "prompt", self.repo, "t", keep=keep)
        self.assertEqual(len(texts), 2)
        self.assertIn("`packages/a.mjs`: no such file", texts[1])
        self.assertEqual((result["continuation"]["claim"], result["continuation"]["claim_turns"]), ("resumed", 3))

    def test_files_handed_over_keep_their_own_words(self):
        self.hand_over((), (test_own_files.PLANNER,), False)
        found = self.found()
        self.assertEqual(handincheck.purpose_message(found), handincheck.own_files_message(found))


class TheJob(aw.WorkRun):
    """The run job asks for the claim, by the default branch as the prepare job made it, and writes down what came of it."""

    def test_it_reads_the_default_branch_and_records_it(self):
        repo, found = os.path.join(self.tmp.name, "agent-area", "repo"), []
        here = subprocess.run(["git", "ls-tree", "-r", "--name-only", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.split()[0]
        main = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

        def writer(*_args, keep=None, **_more):
            for text in (f"It is there: {here}:1.", f"It is there: {here}:99999.", "It is there: other/place.mjs:3."):
                with open(os.path.join(keep[1], "done-already.md"), "w", encoding="utf-8") as handle:
                    handle.write(text)
                found.append(keep[-1]())
            return ({**self.result, "continuation": {"continued": 0, "continue_stopped": "stopped_on_purpose", "continue_turns": 0, "claim": "resumed", "claim_turns": 2}},
                    {"state": "cold", "why": "first_round", "saved": "no"})
        with mock.patch.object(work, "session_writer", writer):
            _code, report = self.run_step(BASE_SHA=main)
        self.assertEqual(found, [None, {"kind": "claim", "paths": [], "past": [here]}, {"kind": "claim", "paths": ["other/place.mjs"], "past": []}])
        self.assertEqual((report["claim"], report["claim_turns"]), ("resumed", 2))


class ALargeFile(unittest.TestCase):
    """The planner, the broker and the session store are over a megabyte: GitHub answers with their size and no text."""

    def client(self, size, blob=None):
        asked = []

        class Client(github.GitHub):
            def __init__(self):
                pass

            def get(self, path, **query):
                asked.append(path)
                if "/git/blobs/" in path:
                    return blob
                return {"type": "file", "encoding": "none", "content": "", "size": size, "sha": SHA}
        return Client(), asked

    def test_its_text_comes_from_its_blob(self):
        gh, asked = self.client(1_423_980, {"encoding": "base64", "content": "YSA9IDEK\n", "sha": SHA})
        self.assertEqual(work.cited_text(gh, "o", "r", "scripts/a.py", "main"), "a = 1\n")
        self.assertEqual(asked[-1], f"repos/o/r/git/blobs/{SHA}")

    def test_one_far_too_large_or_a_blob_with_no_text_is_still_refused(self):
        for size, blob in ((50_000_000, {"encoding": "base64", "content": "YQ=="}), (1_423_980, {"encoding": "none"}), (1_423_980, None)):
            gh, asked = self.client(size, blob)
            with self.assertRaises(github.GitHubError):
                work.cited_text(gh, "o", "r", "scripts/a.py", "main")
            self.assertEqual(any("/git/blobs/" in path for path in asked), size < 10_000_000)

    def test_another_error_is_not_asked_again(self):
        gh = mock.Mock()
        gh.file_text.side_effect = github.GitHubError(502, "GET", "x", "away")
        with self.assertRaises(github.GitHubError):
            work.cited_text(gh, "o", "r", "scripts/a.py", "main")
        gh.file_bytes.assert_not_called()
        gh.file_text.side_effect, gh.file_text.return_value = None, (None, None)
        self.assertIsNone(work.cited_text(gh, "o", "r", "scripts/a.py", "main"))


class TheVerifyStep(aw.Stages):
    """control#7070 and #7084: a claim that cites the planner or the session store reaches its reviewer."""

    def test_a_large_file_is_shown_to_the_reviewer(self):
        read = fx.FakeGitHub.file_text

        def file_text(gh, owner, name, path, ref):
            if path == "docs/large.md":
                raise github.GitHubError(0, "GET", path, "not a file")
            return read(gh, owner, name, path, ref)
        self.gh.binaries = {("app", "main", "docs/large.md"): b"# Large\n\nThe tracker view shows due dates.\n"}
        self.handoff(bundle=False, **{"done-already.md": "It is there: `docs/large.md:3`."})
        with mock.patch.object(fx.FakeGitHub, "file_text", file_text):
            self.assertEqual(self.verify(), "review")
        self.assertIn(" The tracker view shows due dates.", self.prompt())


# Another module's class run here for its fixtures: its own tests stay there.
for _base, _mine in ((test_ladder.Planned, TheLadder), (test_own_files.Case, TheClaim), (aw.WorkRun, TheJob), (aw.Stages, TheVerifyStep)):
    for _name in [n for n in dir(_base) if n.startswith("test_") and n not in vars(_mine)]:
        setattr(_mine, _name, None)
del _base, _mine

if __name__ == "__main__":
    unittest.main()
