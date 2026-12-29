"""No work is lost (agentlib/stoppedwork.py): a stopped attempt commits what
it left, pushes its commits to the ticket's branch, says so in its handoff
and the ticket's thread, and the next attempt carries on from the branch
with every check over the whole change."""

import json
import os
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fake_github as fx  # noqa: E402
import work  # noqa: E402
from agentlib import doctor, failcause, handoffnote, stoppedwork, workposts  # noqa: E402
from agentlib.github import ACTIONS_BOT  # noqa: E402
import test_act_and_work as taw  # noqa: E402
from test_act_and_work import GIT_ENV, NEW, REAL_PATH, WorkBase, agent, commit, sh  # noqa: E402


def take_out(*args):
    """work.take_out with the default branch run() hands it (prepare's, `told_default`)."""
    return work.take_out(*args, "refs/remotes/origin/main")


class Rules(unittest.TestCase):
    def test_leftovers_are_committed_when_the_run_did_not_finish_or_made_no_commit(self):
        finished = {"outcome": "success", "subtype": "success", "limited": False}
        self.assertFalse(stoppedwork.leftovers_due(finished, 2, "new"), "a finished run's commits go to the reviewer as they are")
        self.assertTrue(stoppedwork.leftovers_due(finished, 0, "new"), "no commit at all: the leftovers are the work")
        for cut in ({"outcome": "failure", "subtype": "error_max_turns"}, {"outcome": "success", "limited": True}, {"outcome": "stopped"},
                    {"outcome": "success", "subtype": "timeout"}, {}):
            self.assertTrue(stoppedwork.leftovers_due(cut, 3, "new"), cut)
            self.assertTrue(stoppedwork.leftovers_due(cut, 3, "fix"), cut)
        self.assertFalse(stoppedwork.leftovers_due(finished, 0, "fix"), "a finished fix run's strays never join its pull request's review")

    def test_secret_shaped_paths_are_never_taken(self):
        for path in (".env", "app/.env.local", "config/credentials.json", "deploy/key.pem", "home/.ssh/id_ed25519", ".npmrc", "k8s/kubeconfig",
                     "gcp/service-account-prod.json", "secrets.yaml", ".docker/config.json"):
            self.assertTrue(stoppedwork.secret_path(path), path)
        for path in ("src/env.py", "docs/credentials.md", "src/keyboard.py", "README.md", "tests/test_secrets_scan.py"):
            self.assertFalse(stoppedwork.secret_path(path), path)

    def test_stopped_work_goes_to_one_private_ref_per_attempt(self):
        self.assertEqual(stoppedwork.ref_for("Bromigos Inc", "app", 7, 2), "refs/ghost/bromigos-inc/app/issue-7/2")
        self.assertTrue(handoffnote.REF_RE.match(stoppedwork.ref_for("acme", "my.repo", 12, 1)))
        for bad in (("acme", "a/b", 7, 1), ("acme", "app", 7, 1000)):
            with self.assertRaises(ValueError):
                stoppedwork.ref_for(*bad)
        self.assertEqual([stoppedwork.a2a_state(c) for c in ("blocked", "signin", "stopped", "quota")],
                         ["input-required", "auth-required", "canceled", "failed"])

    def test_why_it_stopped_in_its_classes(self):
        self.assertEqual(stoppedwork.cause("x", {}, limited=True), "quota")
        self.assertEqual(stoppedwork.cause("Claude hit the 150-turn limit", {"subtype": "error_max_turns"}), "cap")
        self.assertEqual(stoppedwork.cause("the reviewer did not approve", {}, "review", "rejected"), "review")
        self.assertEqual(stoppedwork.cause("the agent's commits were not published: x", {}, "refused"), "checks")
        self.assertEqual(stoppedwork.cause("x", {}, infra_cause="tool_missing"), "tool")
        self.assertEqual(stoppedwork.cause("the runner got a 401 from OAuth", {}), "signin")
        self.assertEqual(stoppedwork.cause("No active workflow observed", {}), "lost")
        self.assertEqual(stoppedwork.cause("x", {}, blocked=True), "blocked")
        self.assertEqual(stoppedwork.cause("x", {}, stopped=True), "stopped")
        self.assertEqual(stoppedwork.cause("x", {}), "other")
        self.assertIn("lab's model", stoppedwork.next_words("quota"))
        self.assertIn("GPT", stoppedwork.next_words("review", "claude"))
        self.assertIn("VECTOR", stoppedwork.next_words("blocked"))


class Leftovers(WorkBase):
    """collect: what the model left uncommitted becomes a WIP commit."""

    def setUp(self):
        super().setUp()
        self.remote()
        self.dest, self.base, _ = self.clone()
        os.makedirs(os.path.join(self.tmp.name, "agent-out"))

    def collect(self, report):
        with open(os.path.join(self.tmp.name, "agent-run.json"), "w") as handle:
            json.dump(report, handle)
        self.env(BASE_SHA=self.base, HANDOFF_TAR=os.path.join(self.tmp.name, "agent-out.tar"))
        self.assertEqual(work.collect(), 0)
        return work.take_handoff(fx.cfg(), os.path.join(self.tmp.name, "taken"))[:2]

    def write(self, path, text="x\n"):
        full = os.path.join(self.dest, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as handle:
            handle.write(text)

    def test_a_run_cut_off_commits_its_leftovers_without_secret_files(self):
        agent(self.dest, "src/started.py")
        self.write("src/half.py")
        self.write(".env", "TOKEN=abc\n")
        self.write("deploy/server.pem", "-----\n")
        taken, run = self.collect({"outcome": "failure", "subtype": "error_max_turns", "turns": "150"})
        self.assertIn("branch.bundle", taken)
        self.assertEqual((run["wip"], run["uncommitted"]), (1, True), "the secret files stay behind, uncommitted")
        files = sh(self.dest, "show", "--name-only", "--format=", "HEAD").split()
        self.assertEqual(files, ["src/half.py"])
        message = sh(self.dest, "log", "-1", "--format=%B")
        self.assertTrue(message.startswith(stoppedwork.WIP_SUBJECT))
        self.assertNotIn("[skip ci]", message.lower())
        self.assertEqual(sh(self.dest, "log", "-1", "--format=%ae"), "123+acme-agent[bot]@users.noreply.github.com", "the clone's own bot identity")

    def test_a_run_with_no_commit_hands_its_leftovers_on(self):
        self.write("src/only.py")
        taken, run = self.collect({"outcome": "success", "subtype": "success", "turns": "9"})
        self.assertIn("branch.bundle", taken)
        self.assertEqual((run["wip"], run["uncommitted"], run["note"]), (1, False, ""))

    def test_a_finished_run_with_commits_hands_on_only_its_commits(self):
        head = agent(self.dest, "src/new.py")
        self.write("scratch.txt")
        _taken, run = self.collect({"outcome": "success", "subtype": "success", "turns": "9"})
        self.assertNotIn("wip", run)
        self.assertTrue(run["uncommitted"])
        self.assertEqual(sh(self.dest, "rev-parse", "HEAD"), head)


class PushStopped(WorkBase):
    """push_stopped, against a real repository."""

    def setUp(self):
        super().setUp()
        self.remote()
        self.main = self.remote_sha("main")
        self.n = 0

    def bundle(self, dest, base):
        self.n += 1
        path = os.path.join(self.tmp.name, f"s{self.n}.bundle")
        sh(dest, "bundle", "create", path, f"{base}..agent/issue-7")
        return path

    def push(self, dest, base, inputs=NEW, public=False):
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
            return work.push_stopped(fx.cfg(), inputs, self.url, "", self.bundle(dest, base), base, "main", os.path.join(self.tmp.name, f"w{self.n}"), "123",
                                     public=public)

    def fresh(self, **kwargs):
        area = os.path.join(self.tmp.name, "agent-area")
        if os.path.exists(area):
            os.rename(area, os.path.join(self.tmp.name, f"area{self.n}-{len(os.listdir(self.tmp.name))}"))
        self.n += 1
        return self.clone(**kwargs)

    def fresh_carry(self, carry):
        return self.fresh(carry=carry)

    REF = "refs/ghost/acme/app/issue-7/1"

    def refs(self):
        return subprocess.run(["git", "--git-dir", self.bare, "for-each-ref", "--format=%(refname)"], capture_output=True, text=True, env=GIT_ENV).stdout.split()

    def test_work_whose_start_is_further_back_than_the_check_first_fetches_is_kept(self):
        """The same cut-off history as the publish check's (test_act_and_work.py, control#5372): a stopped attempt's work was lost by it."""
        _dest, start, _ = self.fresh(cfg=fx.cfg())
        for n in range(9):
            commit(self.seed, f"src/later{n}.py", f"later = {n}\n")
        sh(self.seed, "push", "-q", self.bare, "main")
        dest, _tip, _ = self.fresh(cfg=fx.cfg())
        agent(dest, "src/half.py")
        with mock.patch.object(fx, "cfg", lambda real=fx.cfg: real(clone_depth=3)):
            out = self.push(dest, start)
        self.assertEqual((out["pushed"], out["commits"]), (True, 1), out)

    def test_a_key_an_earlier_commit_added_is_pushed_nowhere(self):
        dest, base, _ = self.fresh()
        agent(dest, "docs/setup.md", "key = ghp" + "_" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5\n")
        sh(dest, "rm", "-q", "docs/setup.md")
        agent(dest, "docs/ok.md", "Nothing here.\n")
        out = self.push(dest, base)
        self.assertFalse(out["pushed"])
        self.assertIn("one of the change's commits adds a credential-shaped string", out["why"])
        self.assertEqual(self.refs(), ["refs/heads/main"])

    def test_stopped_commits_go_to_the_tickets_private_ref_never_a_branch(self):
        dest, base, _ = self.fresh()
        head = agent(dest, "src/half.py")
        out = self.push(dest, base)
        self.assertEqual(out, {"pushed": True, "ref": self.REF, "head": head, "commits": 1, "why": ""})
        self.assertEqual(self.remote_sha(self.REF), head)
        self.assertEqual(sorted(self.refs()), sorted(["refs/heads/main", self.REF]), "no branch: no workflow starts, no pull request opens")
        self.assertEqual(self.remote_sha("main"), self.main)
        self.assertEqual(self.push(dest, base)["pushed"], True, "the same attempt again is a fast-forward of its own ref")

    def test_the_next_attempt_carries_on_from_the_ref_and_its_checks_cover_the_carried_commits(self):
        dest, base, _ = self.fresh()
        carried = agent(dest, "tests/test_main.py")  # an existing test file is read-only; this one is new, so allowed
        self.assertTrue(self.push(dest, base)["pushed"])
        _gone, _, earlier = self.fresh_carry({"ref": self.REF, "head": "f" * 40})
        self.assertFalse(earlier, "a ref that moved is not taken")
        dest2, base2, earlier = self.fresh_carry({"ref": self.REF, "head": carried})
        self.assertTrue(earlier)
        self.assertEqual((base2, sh(dest2, "rev-parse", "HEAD")), (self.main, carried))
        head = agent(dest2, "src/rest.py")
        path = os.path.join(self.tmp.name, "next.bundle")
        sh(dest2, "bundle", "create", path, f"{base2}..agent/issue-7")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
            check = work.check_bundle(fx.cfg(), NEW, self.url, "", path, base2, "main", os.path.join(self.tmp.name, "pub"), "123")
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual((check["head"], check["commits"]), (head, 2), "the carried commit is checked as the attempt's own")
        self.assertIn("tests/test_main.py", check["paths"])
        self.assertEqual(work.push_checked(check, NEW, self.url, ""), "", "a fast-forward of the stopped work")

    @unittest.skipUnless(work.git_version() >= work.ATTR_SOURCE_GIT, "the repair needs git 2.42 (GIT_ATTR_SOURCE); runs in CI")
    def test_carried_work_on_a_file_not_open_is_taken_out_and_then_published(self):
        """control#4190 and #4370 (2026-12-20 to 22): carried work that changed a file the ticket does not open
        started no model, again and again. `take_out` puts the file back; the publish check then takes the rest,
        and still refuses the model's own change to that file."""
        commit(self.seed, "tests/test_old.py", "def test_old():\n    assert True\n")
        sh(self.seed, "push", "-q", self.bare, "main")
        dest, base, _ = self.fresh()
        agent(dest, "tests/test_old.py", "    assert 1\n")
        agent(dest, "src/half.py")

        def check(name):
            path = os.path.join(self.tmp.name, f"{name}.bundle")
            sh(dest, "bundle", "create", path, f"{base}..agent/issue-7")
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
                return work.check_bundle(fx.cfg(), NEW, self.url, "", path, base, "main", os.path.join(self.tmp.name, f"pub-{name}"), "123")

        carried = check("carried")
        self.assertFalse(carried["ok"], "as carried on: refused")
        self.assertIn("test_old.py", carried["reason"])
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
            self.assertTrue(take_out(NEW, dest, ["tests/test_old.py"]))
        taken = check("taken")
        self.assertTrue(taken["ok"], taken["reason"])
        self.assertEqual((sorted(taken["paths"]), taken["commits"]), (["src/half.py"], 3), "the rest of the work goes on; the file is the default branch's")
        agent(dest, "tests/test_old.py", "    assert 2\n")
        again = check("again")
        self.assertFalse(again["ok"], "the model's own change to it is refused as before")
        self.assertIn("test_old.py", again["reason"])

    def test_work_handed_on_at_the_lab_forge_is_the_next_attempts_own(self):
        # ticket 2764 (2026-12-15): with F2 on, a stopped attempt's work went to
        # the lab forge, not to its private ref. The next attempt started from
        # main (which had moved), the agent's job merged the forge's branch in,
        # and publish refused every one: "the branch brings in commits that do
        # not descend from the commit the run started from" (70 of 89).
        dest, base, _ = self.fresh()
        handed = agent(dest, "src/half.py")          # the work the forge holds (agent/issue-7)
        on_forge = os.path.join(self.tmp.name, "forge.bundle")
        sh(dest, "bundle", "create", on_forge, f"{base}..agent/issue-7")
        commit(self.seed, "src/elsewhere.py", "print('main moved')\n")
        sh(self.seed, "push", "-q", self.bare, "main")
        moved = self.remote_sha("main")
        forge = {"forge": "agent/issue-7", "head": handed, "start": base}

        def attempt(carry):
            dest2, base2, _earlier = self.fresh_carry(carry)
            # The agent's job brings the forge's branch in (workspacekeep.restore: a merge, never a rebase).
            sh(dest2, "fetch", "-q", on_forge, "refs/heads/agent/issue-7:refs/workspace/forge", env=taw.BASE_ENV)
            sh(dest2, "merge", "-q", "--no-ff", "--no-edit", "refs/workspace/forge", env=taw.BASE_ENV)
            head = agent(dest2, "src/rest.py")
            path = os.path.join(self.tmp.name, f"forge{self.n}.bundle")
            sh(dest2, "bundle", "create", path, f"{base2}..agent/issue-7")
            with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
                return base2, head, work.check_bundle(fx.cfg(), NEW, self.url, "", path, base2, "main", os.path.join(self.tmp.name, f"pub{self.n}"), "123")

        # Without the note's start, the attempt counts from main's tip; publish then counts from where the forge's
        # work left main (until 2026-12-15 it refused that commit: "do not descend").
        base2, _head, check = attempt({"ref": self.REF, "head": ""})
        self.assertEqual(base2, moved)
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual(check["counted_from"], base)
        # Now: it counts from where the forge's work started, and the handed-on commit is its own.
        base3, head, check = attempt(forge)
        self.assertEqual(base3, base)
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual(check["head"], head)
        self.assertIn("src/half.py", check["paths"])
        # A start that is not on the default branch is never taken (another branch's history).
        sh(self.seed, "checkout", "-q", "-b", "side", env=taw.BASE_ENV)
        side = commit(self.seed, "src/side.py", "x = 1\n")
        sh(self.seed, "push", "-q", self.bare, "side")
        sh(self.seed, "checkout", "-q", "main", env=taw.BASE_ENV)
        base4, _earlier4 = self.fresh_carry({"forge": "agent/issue-7", "head": handed, "start": side})[1:]
        self.assertEqual(base4, moved)

    def test_carried_work_that_merged_an_older_attempts_line_in_passes_the_commit_check(self):
        # control#3153 and #3154 on 2026-12-15: with the forge off,
        # a refused attempt's work (main's tip plus the lab forge's older line,
        # merged in) went to its private ref. The next attempt counted from the
        # first-parent line's root, the forge line's commits "do not descend"
        # from it, and it was refused again.
        dest, base, _ = self.fresh()
        older = agent(dest, "src/half.py")               # the forge's line, from `base`
        on_forge = os.path.join(self.tmp.name, "older.bundle")
        sh(dest, "bundle", "create", on_forge, f"{base}..agent/issue-7")
        commit(self.seed, "src/elsewhere.py", "print('main moved')\n")
        sh(self.seed, "push", "-q", self.bare, "main")
        moved = self.remote_sha("main")
        dest2, base2, _ = self.fresh()                    # an attempt from main's tip
        self.assertEqual(base2, moved)
        agent(dest2, "src/mine.py")
        sh(dest2, "fetch", "-q", on_forge, "refs/heads/agent/issue-7:refs/workspace/forge", env=taw.BASE_ENV)
        sh(dest2, "merge", "-q", "--no-ff", "--no-edit", "refs/workspace/forge", env=taw.BASE_ENV)
        merged = sh(dest2, "rev-parse", "HEAD")
        self.assertTrue(self.push(dest2, base2)["pushed"], "its work goes to the private ref")
        dest3, base3, earlier = self.fresh_carry({"ref": self.REF, "head": merged})
        self.assertTrue(earlier)
        self.assertEqual(base3, base, "the oldest place the work left main, the forge line's")
        self.assertNotIn(older, [base3])
        head = agent(dest3, "src/rest.py")
        path = os.path.join(self.tmp.name, "two-lines.bundle")
        sh(dest3, "bundle", "create", path, f"{base3}..agent/issue-7")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
            check = work.check_bundle(fx.cfg(), NEW, self.url, "", path, base3, "main", os.path.join(self.tmp.name, "pub-two"), "123")
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual(check["head"], head)
        self.assertTrue({"src/half.py", "src/mine.py", "src/rest.py"} <= set(check["paths"]))

    def test_a_forge_handoff_with_two_lines_counts_from_the_oldest_start(self):
        # The canary's first two (control#3153, #3154, 2026-12-15): work on the forge whose lines left main at two
        # places. Its note lists both (`starts`, the bundle's prerequisites), and the next attempt counts from the older.
        dest, base, _ = self.fresh()
        agent(dest, "src/half.py")
        older = os.path.join(self.tmp.name, "line.bundle")
        sh(dest, "bundle", "create", older, f"{base}..agent/issue-7")
        commit(self.seed, "src/elsewhere.py", "print('main moved')\n")
        sh(self.seed, "push", "-q", self.bare, "main")
        moved = self.remote_sha("main")
        dest2, base2, _ = self.fresh()
        agent(dest2, "src/mine.py")
        sh(dest2, "fetch", "-q", older, "refs/heads/agent/issue-7:refs/workspace/forge", env=taw.BASE_ENV)
        sh(dest2, "merge", "-q", "--no-ff", "--no-edit", "refs/workspace/forge", env=taw.BASE_ENV)
        handed = sh(dest2, "rev-parse", "HEAD")
        on_forge = os.path.join(self.tmp.name, "two-lines-forge.bundle")
        sh(dest2, "bundle", "create", on_forge, f"{base2}..agent/issue-7")
        self.assertEqual(sorted(work.bundle_prerequisites(on_forge)), sorted([base, moved]))
        self.assertEqual(work.bundle_prerequisites(os.path.join(self.tmp.name, "nothing")), [])
        carry = {"forge": "agent/issue-7", "head": handed, "start": base2, "starts": sorted([base, moved])}
        dest3, base3, _ = self.fresh_carry(carry)
        self.assertEqual(base3, base, "the older of the two")
        sh(dest3, "fetch", "-q", on_forge, "refs/heads/agent/issue-7:refs/workspace/forge", env=taw.BASE_ENV)
        sh(dest3, "merge", "-q", "--no-ff", "--no-edit", "refs/workspace/forge", env=taw.BASE_ENV)
        head = agent(dest3, "src/rest.py")
        path = os.path.join(self.tmp.name, "after-two.bundle")
        sh(dest3, "bundle", "create", path, f"{base3}..agent/issue-7")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
            check = work.check_bundle(fx.cfg(), NEW, self.url, "", path, base3, "main", os.path.join(self.tmp.name, "pub-after-two"), "123")
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual(check["head"], head)
        # Its size and paths are its own, not main's since the older start (control#2779: "39315 changed lines").
        self.assertNotIn("src/elsewhere.py", check["paths"])
        self.assertEqual(sorted(check["paths"]), ["src/half.py", "src/mine.py", "src/rest.py"])
        # The note keeps them, held to their shape.
        from datetime import datetime as _dt
        note = handoffnote.note("g", "e", "w", 1, _dt(2026, 12, 15, tzinfo=timezone.utc), None, "none", forge="agent/issue-7",
                                head=handed, start=base2, starts=[base, moved, "x"])
        self.assertNotIn("starts", note)
        note = handoffnote.note("g", "e", "w", 1, _dt(2026, 12, 15, tzinfo=timezone.utc), None, "none", forge="agent/issue-7",
                                head=handed, start=base2, starts=[moved, base])
        self.assertEqual(handoffnote._valid(json.loads(json.dumps(note)))["starts"], sorted([base, moved]))

    def test_a_line_that_left_main_after_the_start_still_descends_from_it(self):
        # lab-infra#924 on 2026-12-15: the work's lines left main at the start and at a later commit of
        # main that is not its tip. Publish counted the second line as "not descending" (ancestry-path does not walk
        # through main's commits), every attempt, though every one of its commits descends from the start.
        dest, base, _ = self.fresh()
        agent(dest, "src/first.py")                                   # line 1, from `base`
        first = os.path.join(self.tmp.name, "first-line.bundle")
        sh(dest, "bundle", "create", first, f"{base}..agent/issue-7")
        commit(self.seed, "src/middle.py", "print('main moved once')\n")
        sh(self.seed, "push", "-q", self.bare, "main")
        dest2, middle, _ = self.fresh()                               # line 2, from the later commit
        agent(dest2, "src/second.py")
        sh(dest2, "fetch", "-q", first, "refs/heads/agent/issue-7:refs/workspace/first", env=taw.BASE_ENV)
        sh(dest2, "merge", "-q", "--no-ff", "--no-edit", "refs/workspace/first", env=taw.BASE_ENV)
        merged = sh(dest2, "rev-parse", "HEAD")
        self.assertTrue(self.push(dest2, middle)["pushed"])
        commit(self.seed, "src/later.py", "print('main moved again')\n")  # main's tip is past the second line's start
        sh(self.seed, "push", "-q", self.bare, "main")
        dest3, base3, earlier = self.fresh_carry({"ref": self.REF, "head": merged})
        self.assertTrue(earlier)
        self.assertEqual(base3, base)
        head = agent(dest3, "src/third.py")
        path = os.path.join(self.tmp.name, "two-starts.bundle")
        sh(dest3, "bundle", "create", path, f"{base3}..agent/issue-7")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
            check = work.check_bundle(fx.cfg(), NEW, self.url, "", path, base3, "main", os.path.join(self.tmp.name, "pub-two-starts"), "123")
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual(check["head"], head)
        self.assertEqual(sorted(check["paths"]), ["src/first.py", "src/second.py", "src/third.py"])

    def test_a_kept_workspace_from_an_older_start_is_the_attempts_own(self):
        # control#3256, #3317, #3322 and #3326 on 2026-12-15: the attempt started from main's tip, the agent's job
        # brought in the last attempt's kept workspace (built on an older main), and publish refused its commits.
        dest, base, _ = self.fresh()
        agent(dest, "src/kept.py")
        kept = os.path.join(self.tmp.name, "kept.bundle")
        sh(dest, "bundle", "create", kept, f"{base}..agent/issue-7")
        commit(self.seed, "src/elsewhere.py", "print('main moved')\n")
        sh(self.seed, "push", "-q", self.bare, "main")
        dest2, base2, _ = self.fresh()
        self.assertNotEqual(base2, base)
        sh(dest2, "fetch", "-q", kept, "refs/heads/agent/issue-7:refs/workspace/restored", env=taw.BASE_ENV)
        sh(dest2, "merge", "-q", "--no-ff", "--no-edit", "refs/workspace/restored", env=taw.BASE_ENV)
        head = agent(dest2, "src/more.py")
        path = os.path.join(self.tmp.name, "kept-then.bundle")
        sh(dest2, "bundle", "create", path, f"{base2}..agent/issue-7")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
            check = work.check_bundle(fx.cfg(), NEW, self.url, "", path, base2, "main", os.path.join(self.tmp.name, "pub-kept"), "123")
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual((check["head"], check["counted_from"]), (head, base))
        self.assertEqual(sorted(check["paths"]), ["src/kept.py", "src/more.py"])

    def test_carried_work_that_merged_the_default_branch_in_still_passes_the_commit_check(self):
        # brodec#839 on 2026-12-13: the handed-on tip merged main in, the next
        # attempt counted from the merged commit, and the work's first commit
        # "does not descend" from it: every later attempt was refused.
        dest, base, _ = self.fresh()
        first = agent(dest, "src/half.py")
        self.assertTrue(self.push(dest, base)["pushed"])
        newer = commit(self.seed, "src/elsewhere.py", "print('main moved')\n")
        sh(self.seed, "push", "-q", self.bare, "main")
        dest2, base2, earlier = self.fresh_carry({"ref": self.REF, "head": first})
        self.assertTrue(earlier)
        self.assertEqual(base2, base, "no merge yet: where the work left main")
        sh(dest2, "merge", "-q", "--no-edit", "origin/main", env=taw.BASE_ENV)
        merged = sh(dest2, "rev-parse", "HEAD")
        self.assertTrue(self.push(dest2, base2)["pushed"])
        dest3, base3, earlier = self.fresh_carry({"ref": self.REF, "head": merged})
        self.assertTrue(earlier)
        self.assertEqual(base3, base, "the run counts from where the first commit left main, not from the merged commit")
        self.assertNotEqual(base3, newer)
        head = agent(dest3, "src/rest.py")
        path = os.path.join(self.tmp.name, "merged.bundle")
        sh(dest3, "bundle", "create", path, f"{base3}..agent/issue-7")
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": self.tmp.name, "PATH": REAL_PATH}):
            check = work.check_bundle(fx.cfg(), NEW, self.url, "", path, base3, "main", os.path.join(self.tmp.name, "pub3"), "123")
        self.assertTrue(check["ok"], check["reason"])
        self.assertEqual((check["head"], check["commits"]), (head, 3), "the first commit, the merge and the new one; main's own commit is not the attempt's")

    def test_carried_work_with_no_merge_counts_from_the_merge_base_as_before(self):
        dest, base, _ = self.fresh()
        head = agent(dest, "src/half.py")
        self.assertTrue(self.push(dest, base)["pushed"])
        commit(self.seed, "src/elsewhere.py", "print('main moved')\n")
        sh(self.seed, "push", "-q", self.bare, "main")
        _dest2, base2, earlier = self.fresh_carry({"ref": self.REF, "head": head})
        self.assertEqual((earlier, base2), (True, base))

    def test_a_run_handed_to_another_account_finds_its_own_attempts_ref_without_a_note(self):
        dest, base, _ = self.fresh()
        head = agent(dest, "src/half.py")
        self.assertTrue(self.push(dest, base)["pushed"])
        started = lambda: work.read_text(os.path.join(self.tmp.name, "agent-area", work.STARTED_FROM_FILE))  # noqa: E731
        dest2, base2, earlier = self.fresh_carry({"ref": self.REF, "head": ""})
        self.assertEqual((earlier, base2, sh(dest2, "rev-parse", "HEAD"), started()), (True, self.main, head, "handed-on"))
        _dest3, _base3, earlier = self.fresh_carry({"ref": "refs/ghost/acme/app/issue-7/2", "head": ""})
        self.assertEqual((earlier, started()), (False, "default"), "no such ref: from the default branch, quietly")

    def test_what_may_not_reach_github_is_not_pushed(self):
        token = "ghp_" + "Ab12" * 9
        for path, content, needle in (
            ("src/conf.py", f"TOKEN = '{token}'\n", "credential"),
            (".github/workflows/new.yml", "on: push\n", "workflow files"),
        ):
            dest, base, _ = self.fresh()
            agent(dest, path, content)
            out = self.push(dest, base)
            self.assertFalse(out["pushed"], path)
            self.assertIn(needle, out["why"], path)
            self.assertEqual(self.remote_sha(self.REF), "", path)
        dest, base, _ = self.fresh()
        commit(dest, "src/someone.py")  # not the bot's identity
        self.assertIn("bot identity", self.push(dest, base)["why"])

    def test_never_a_force_and_never_a_fix_runs_pull_request(self):
        dest, base, _ = self.fresh()
        agent(dest, "src/half.py")
        self.assertIn("only a new attempt", self.push(dest, base, inputs=dict(NEW, mode="fix", pr=12))["why"])
        sh(self.seed, "checkout", "-q", "-b", "other")
        commit(self.seed, "src/other.py")
        sh(self.seed, "push", "-q", self.bare, f"other:{self.REF}")  # other work at the ref
        other = self.remote_sha(self.REF)
        out = self.push(dest, base)
        self.assertIn("holds other work; nothing is ever forced", out["why"])
        self.assertEqual(self.remote_sha(self.REF), other)


class Finish(taw.Stages):
    """finish: who pushes stopped work, and what its handoff says."""

    def test_a_refused_attempt_pushes_its_work_and_hands_it_on(self):
        self.stopped_result = {"pushed": True, "ref": "refs/ghost/acme/app/issue-7/1", "head": "d" * 40, "commits": 2, "why": ""}
        self.handoff(**{"pr-title.txt": "x", "acceptance.md": "## Done when\nparse('') returns [] and tests/test_parser.py passes.\n"})
        self.finish(VERIFY_STATE="refused", VERIFY_REASON="the precheck machine lacks flutter", REVIEW_RESULT="skipped", REVIEW_STATE="")
        self.assertEqual(self.stopped_pushes, [("agent/issue-7", fx.SHA2, "main")])
        ((_, note),) = self.notes()
        self.assertEqual((note["ref"], note["head"], note["stop"], note["state"]), ("refs/ghost/acme/app/issue-7/1", "d" * 40, "tool", "failed"))
        self.assertEqual(note["done_when"], "Done when", "the contract's first line")
        self.assertNotIn("started_from", note, "the clone said nothing here")
        self.assertIn("2 commit(s) pushed to refs/ghost/acme/app/issue-7/1 at dddddddddddd, not reviewed", note["work"])
        self.assertIn("Its work is at refs/ghost/acme/app/issue-7/1 (dddddddddddd), not reviewed yet: your branch starts from it", handoffnote.render(note))
        (record,) = self.comments_on(7)
        self.assertIn("Its work is at `refs/ghost/acme/app/issue-7/1` (dddddddddddd, not reviewed yet)", record)
        self.assertEqual(self.pushes, [], "nothing was published as approved")

    def test_an_approved_push_or_a_fix_round_pushes_no_stopped_work(self):
        self.handoff(**{"pr-title.txt": "x"})
        self.finish()
        self.assertEqual(self.stopped_pushes, [])
        ((_, note),) = self.notes()
        self.assertNotIn("stop", note)

    def test_a_usage_limit_pushes_before_the_next_account_starts(self):
        self.stopped_result = {"pushed": True, "ref": "refs/ghost/acme/app/issue-7/1", "head": "d" * 40, "commits": 1, "why": ""}
        self.handoff(run={"limited": True, "outcome": "failure"})
        self.finish(VERIFY_STATE="limited", REVIEW_STATE="")
        self.assertEqual(len(self.stopped_pushes), 1)
        self.assertEqual(len(self.control.did("dispatch")), 1, "the next account's run")
        ((_, note),) = self.notes()
        self.assertEqual(note["stop"], "quota")


# Only this class's own tests: the stage tests it builds on run in their own module.
for _name in dir(taw.Stages):
    if _name.startswith("test_") and _name not in Finish.__dict__:
        setattr(Finish, _name, None)


class Shown(unittest.TestCase):
    def test_the_hand_on_parts_round_trip_through_the_ledger_and_odd_values_are_dropped(self):
        when = fx.NOW
        found = handoffnote.note("app#7: x", "ended", "work", 9, when, None, "none", ref="refs/ghost/acme/app/issue-7/1", head="e" * 40, stop="cap",
                                 next_words="The same writer, carrying on.", state="failed", done_when="parse('') returns []",
                                 resume_after="2026-12-12T18:00:00Z", started_from="handed-on", attempt=2)
        line = handoffnote.comment("app", 7, "f" * 32, found)
        (entry,) = handoffnote.entries([{"body": line, "user": {"login": ACTIONS_BOT}, "created_at": "2026-12-12T00:00:00Z"}], ACTIONS_BOT)
        self.assertEqual({k: entry["note"].get(k) for k in ("ref", "head", "stop", "next", "state", "done_when", "resume_after", "started_from", "attempt")},
                         {"ref": "refs/ghost/acme/app/issue-7/1", "head": "e" * 40, "stop": "cap", "next": "The same writer, carrying on.",
                          "state": "failed", "done_when": "parse('') returns []", "resume_after": "2026-12-12T18:00:00Z", "started_from": "handed-on",
                          "attempt": 2})
        odd = handoffnote.note("app#7: x", "e", "w", 9, when, None, "none", ref="refs/heads/main", head="nope", stop="whatever", state="done",
                               resume_after="soon", started_from="scratch", attempt=True)
        self.assertFalse({"ref", "head", "stop", "state", "resume_after", "started_from", "attempt"} & set(odd))

    def test_the_stopping_ghost_hands_off_in_the_tickets_thread(self):
        class Ctx:
            plane, titles = {}, {}

            def anchor(self, repo, issue):
                return f"{repo}#{issue}"

            def issue_url(self, repo, issue):
                return f"https://github.com/acme/{repo}/issues/{issue}"

        at = (fx.NOW - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        plan = {"handoff_notes": [{"repo": "app", "issue": 7, "run": 9, "at": at, "ref": "refs/ghost/acme/app/issue-7/1", "head": "e" * 40, "stop": "quota",
                                   "next": "Another plan.", "resume_after": "2026-12-12T18:00:00Z"},
                                  {"repo": "app", "issue": 8, "run": 10, "at": at, "stop": "blocked", "work": "none"}]}
        posts = workposts.posts_of(Ctx(), [], plan, None, {}, fx.NOW)
        self.assertEqual([p["kind"] for p in posts], ["handoff", "handoff"])
        self.assertEqual(posts[0]["text"], "Handing off app#7: stopped (out of plan room); my work is at `refs/ghost/acme/app/issue-7/1` (eeeeeee), "
                                           "not reviewed yet; the next attempt starts from it. Left: Another plan. The plan has room again from "
                                           "2026-12-12T18:00:00Z.")
        self.assertEqual(posts[1]["to"], {"kind": "vector"}, "a question goes to the lead, in the thread")
        self.assertEqual(posts[1]["text"], "Handing off app#8: stopped (I have a question); I left no commits.")


class StoreRecord(unittest.TestCase):
    """How an attempt ended, in the session store (agentlib/sessions.py
    `handoff_events`): the store's own schema takes it."""

    def test_a_handoff_note_is_the_attempts_end_with_its_hand_on(self):
        from agentlib import sessions as sessions_mod
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sessions"))
        if "sessions" not in sys.modules:
            sys.modules.pop("keeping", None)      # the lead has a module of that name too, loaded first when its tests run in this process
        import sessions as store
        ctx = sessions_mod.Context("acme", "acme", "agents", "https://github.com", {"app": 101})
        when = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
        found = handoffnote.note("app#7: x", "ended", "2 commit(s) pushed", 9, when, None, "none", ref="refs/ghost/acme/app/issue-7/1",
                                 head="e" * 40, stop="quota", state="failed", next_words="Another plan.", done_when="parse('') returns []",
                                 resume_after="2026-12-12T18:00:00Z", started_from="default", attempt=1)
        comment = {"id": 55, "issue_url": "https://api.github.com/repos/acme/agents/issues/3", "html_url": "https://github.com/acme/agents/issues/3#c55"}
        (event,) = sessions_mod.handoff_events(ctx, [({"repo": "app", "issue": 7, "run": 9, "created_at": "2026-12-12T10:00:00Z", "note": found}, comment)])
        self.assertEqual((event["type"], event["attempt"], event["source"]["key"]), ("attempt.finished", {"native": "ghrun:9"}, "3/55"))
        payload = event["payload"]
        self.assertEqual((payload["outcome"], payload["stop_source"], payload["stop_reason"]), ("quota", "rule", handoffnote.STOP_WORDS["quota"]))
        self.assertEqual(payload["handoff"], {"state": "failed", "ref": "refs/ghost/acme/app/issue-7/1", "head": "e" * 40, "next": "Another plan.",
                                              "done_when": "parse('') returns []", "resume_after": "2026-12-12T18:00:00Z", "started_from": "default",
                                              "attempt": 1})
        self.assertEqual(store._payload("attempt.finished", payload)["handoff"]["state"], "failed", "the store's schema takes it")
        for stop, ended, reason in (("lost", f"no pull request ({failcause.CAUSES['plans_spent']}, so nothing was pushed)", failcause.CAUSES["plans_spent"]),
                                    ("quota", f"no pull request ({failcause.CAUSES['github_allowance']} before it decided)", failcause.CAUSES["github_allowance"]),
                                    ("lost", "no pull request (the run failed)", handoffnote.STOP_WORDS["lost"]),
                                    ("checks", f"refused: the test says {failcause.CAUSES['plans_spent']}", handoffnote.STOP_WORDS["checks"])):
            note = handoffnote.note("app#7: x", ended, "none", 9, when, None, "none", stop=stop)
            (told,) = sessions_mod.handoff_events(ctx, [({"repo": "app", "issue": 7, "run": 9, "created_at": "2026-12-12T10:00:00Z", "note": note}, comment)])
            self.assertEqual((told["payload"]["outcome"], told["payload"]["stop_reason"]), (stop, reason))
        published = handoffnote.note("app#7: x", "ended", "pushed", 10, when, None, "none", pushed=True)
        (event,) = sessions_mod.handoff_events(ctx, [({"repo": "app", "issue": 7, "run": 10, "created_at": "2026-12-12T11:00:00Z", "note": published},
                                                      dict(comment, id=56))])
        self.assertEqual(event["payload"]["outcome"], "published")
        self.assertNotIn("handoff", event["payload"])
        self.assertNotIn("stop_source", event["payload"])


class CarriedOn(unittest.TestCase):
    """The measure (shift doctor `carried_on`): repeat attempts that carried
    on from the last one's work, against those that started over."""

    REF = "refs/ghost/acme/app/issue-7/1"

    def entry(self, issue, run, **note):
        return {"repo": "app", "issue": issue, "task": "t", "run": run, "created_at": f"2026-12-12T0{run}:00:00Z", "note": note}

    def test_repeat_attempts_are_counted_by_where_they_started(self):
        found = stoppedwork.carried_counts([
            self.entry(7, 1, attempt=1, started_from="default", ref=self.REF),
            self.entry(7, 2, attempt=2, started_from="handed-on"),
            self.entry(8, 3, attempt=1, started_from="default", ref="refs/ghost/acme/app/issue-8/1"),
            self.entry(8, 4, attempt=2, started_from="default"),
            self.entry(9, 5, attempt=2, started_from="branch"),
            self.entry(9, 6, attempt=3, started_from="default"),
            self.entry(9, 7, started_from="default"),
        ])
        self.assertEqual(found["counts"], {"handed-on": 1, "branch": 1, "default": 2, "fix": 0, "round": 0}, "first attempts and unnumbered notes are not repeats")
        self.assertEqual(found["lost"], [{"repo": "app", "issue": 8, "run": 4, "ref": "refs/ghost/acme/app/issue-8/1"}])

    def test_the_doctor_says_the_counts_and_files_when_handed_on_work_is_not_taken(self):
        self.assertEqual(doctor.check_carried_on({}), [])
        quiet = doctor.check_carried_on({"control_repo": "agents", "carried_on": {"counts": {"handed-on": 9, "branch": 1, "default": 0}, "lost": []}})
        self.assertEqual([(f.key, f.severity, f.action) for f in quiet], [("carried_on:counts", "info", "none")])
        self.assertIn("10 repeat attempt(s) carried on", quiet[0].summary)
        lost = [{"repo": "app", "issue": 8, "run": 4, "ref": "refs/ghost/acme/app/issue-8/1"}]
        found = doctor.check_carried_on({"control_repo": "agents", "carried_on": {"counts": {"handed-on": 3, "default": 2}, "lost": lost}})
        self.assertEqual([(f.key, f.action) for f in found], [("carried_on:counts", "none"), ("carried_on:lost", "ticket")])
        self.assertEqual(found[1].lane, "lead")
        self.assertIn("app#8: run 4 started over; refs/ghost/acme/app/issue-8/1 held the work", found[1].ticket_body)


if __name__ == "__main__":
    unittest.main()
