"""The workspace kept every turn and given to the next attempt
(scripts/agentlib/workspacekeep.py): real git, the broker a fake."""

import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import workspacekeep  # noqa: E402

GIT_ENV = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "HOME": "/tmp",
           "GIT_AUTHOR_DATE": "2026-12-12T10:00:00Z", "GIT_COMMITTER_DATE": "2026-12-12T10:00:00Z"}
WORKFLOW = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".github", "workflows", "work.yml")


def sh(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, capture_output=True, text=True, check=True).stdout.strip()


def write(cwd, path, text):
    full = os.path.join(cwd, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as handle:
        handle.write(text)


def read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


class Broker:
    """The broker's workspace route for one ticket: what was put, given back."""

    def __init__(self):
        self.kept, self.calls = {}, []

    def __call__(self, grant, method, name, body=None):
        self.calls.append((method, name))
        if method == "PUT":
            self.kept[name] = body
            return 200, b"{}"
        return (200, self.kept[name]) if name in self.kept else (404, b"")


class Workspace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.origin = os.path.join(self.tmp.name, "origin")
        os.makedirs(self.origin)
        sh(self.origin, "init", "-q", "-b", "main")
        sh(self.origin, "config", "user.name", "bot")
        sh(self.origin, "config", "user.email", "bot@example.com")
        write(self.origin, ".gitignore", "*.log\nnode_modules/\nlocal.cfg\n")
        write(self.origin, "src/app.py", "print(1)\n")
        sh(self.origin, "add", "-A")
        sh(self.origin, "commit", "-q", "-m", "start")
        self.main = sh(self.origin, "rev-parse", "HEAD")
        self.grant = os.path.join(self.tmp.name, "grant.json")
        with open(self.grant, "w", encoding="utf-8") as handle:
            json.dump({"grant": "A" * 43, "url": "http://broker.example:8084", "expires_at": 1}, handle)
        self.broker = Broker()
        patcher = mock.patch.object(workspacekeep, "_call", self.broker)
        patcher.start()
        self.addCleanup(patcher.stop)

    def clone(self, name):
        dest = os.path.join(self.tmp.name, name)
        subprocess.run(["git", "clone", "-q", self.origin, dest], env=GIT_ENV, check=True, capture_output=True)
        sh(dest, "config", "user.name", "bot")
        sh(dest, "config", "user.email", "bot@example.com")
        sh(dest, "checkout", "-q", "-b", "agent/issue-7")
        return dest

    def first_attempt(self):
        work = self.clone("one")
        write(work, "src/app.py", "print(2)\n")
        sh(work, "commit", "-qam", "half of it")
        write(work, "src/new.py", "x = 1\n")      # untracked
        write(work, "src/app.py", "print(3)\n")   # changed, uncommitted
        write(work, ".env", "TOKEN=abc\n")         # never kept
        write(work, "debug.log", "kept as ignored\n")
        write(work, "node_modules/x/index.js", "never kept\n")
        return work

    def test_a_checkpoint_keeps_commits_and_uncommitted_work_and_touches_nothing(self):
        work = self.first_attempt()
        status = sh(work, "status", "--porcelain")
        head = sh(work, "rev-parse", "HEAD")
        found = workspacekeep.checkpoint(work, self.main, self.grant, "41", "1")
        self.assertEqual(found["why"], "")
        self.assertEqual(found["kept"], ["workspace.bundle", "workspace.json"])
        self.assertEqual((sh(work, "status", "--porcelain"), sh(work, "rev-parse", "HEAD")), (status, head), "tree, index and branch untouched")
        self.assertEqual(sh(work, "for-each-ref", "refs/workspace/"), "")
        record = json.loads(self.broker.kept["workspace.json"])
        self.assertEqual((record["base"], record["parent"], record["run"], record["final"]), (self.main, head, "41", False))
        files = sh(work, "show", "--name-only", "--format=", record["head"]).split()
        self.assertEqual(sorted(files), ["src/app.py", "src/new.py"], "the WIP commit: never .env, never an ignored file")
        self.assertEqual(sh(work, "show", f"{record['head']}:src/app.py"), "print(3)")
        final = workspacekeep.checkpoint(work, self.main, self.grant, "41", "1", final=True, notes="Left: the tests.")
        self.assertEqual(final["kept"], ["workspace.bundle", "ignored.tar", "notes.md", "workspace.json"])
        with tarfile.open(fileobj=io.BytesIO(self.broker.kept["ignored.tar"])) as tar:
            self.assertEqual(tar.getnames(), ["debug.log"], "no build output, no secret")

    def test_the_next_attempt_from_main_brings_the_work_in(self):
        work = self.first_attempt()
        workspacekeep.checkpoint(work, self.main, self.grant, "41", "1", final=True)
        write(self.origin, "README.md", "main moved on\n")
        sh(self.origin, "add", "-A")
        sh(self.origin, "commit", "-q", "-m", "main moved")
        nxt = self.clone("two")
        found = workspacekeep.restore(nxt, self.grant, "refs/remotes/origin/main")
        self.assertTrue(found["restored"], found)
        self.assertEqual((found["files"], sh(nxt, "status", "--porcelain")), (1, ""))
        self.assertEqual(read(os.path.join(nxt, "src", "app.py")), "print(3)\n")
        self.assertTrue(os.path.isfile(os.path.join(nxt, "src", "new.py")))
        self.assertTrue(os.path.isfile(os.path.join(nxt, "README.md")))
        self.assertFalse(os.path.exists(os.path.join(nxt, ".env")))
        self.assertEqual(sh(nxt, "log", "-1", "--format=%s"), workspacekeep.MERGE_SUBJECT, "a merge, never a rebase")
        again = workspacekeep.restore(nxt, self.grant, "refs/remotes/origin/main")
        self.assertEqual((again["restored"], again["why"]), (False, "this attempt has that work already"))

    def test_a_merge_it_makes_is_recorded_with_its_parents(self):
        """2026-12-25, control#5368: seven runs were refused for commits that do not descend from where they started, and
        nobody could tell whether the keeper's own merge was one of them. It says now, from its own record."""
        work = self.first_attempt()
        workspacekeep.checkpoint(work, self.main, self.grant, "41", "1", final=True)
        write(self.origin, "README.md", "main moved on\n")
        sh(self.origin, "add", "-A")
        sh(self.origin, "commit", "-q", "-m", "main moved")
        nxt = self.clone("two")
        start = sh(nxt, "rev-parse", "HEAD")
        found = workspacekeep.restore(nxt, self.grant, "refs/remotes/origin/main")
        (merge,) = found["merges"]
        self.assertEqual((merge["commit"], merge["parents"][0], len(merge["parents"]), merge["from"]), (sh(nxt, "rev-parse", "HEAD"), start, 2, "kept"))

    def test_a_fast_forward_records_no_merge(self):
        work = self.first_attempt()
        workspacekeep.checkpoint(work, self.main, self.grant, "41", "1", final=True)
        found = workspacekeep.restore(self.clone("two"), self.grant, "refs/remotes/origin/main")
        self.assertTrue(found["restored"], found)
        self.assertEqual(found["merges"], [])

    def test_an_attempt_from_newer_work_of_the_ticket_keeps_it(self):
        work = self.first_attempt()
        workspacekeep.checkpoint(work, self.main, self.grant, "41", "1")
        sh(work, "add", "src/new.py", "src/app.py")
        sh(work, "commit", "-qm", "WIP pushed when it stopped")
        sh(work, "push", "-q", self.origin, "agent/issue-7")
        nxt = os.path.join(self.tmp.name, "three")
        subprocess.run(["git", "clone", "-q", "-b", "agent/issue-7", self.origin, nxt], env=GIT_ENV, check=True, capture_output=True)
        found = workspacekeep.restore(nxt, self.grant, "refs/remotes/origin/main")
        self.assertEqual((found["restored"], found["why"]), (False, "this attempt starts from newer work"))

    def test_nothing_kept_nothing_brought_and_no_grant_no_call(self):
        nxt = self.clone("four")
        self.assertEqual(workspacekeep.restore(nxt, self.grant, "refs/remotes/origin/main")["why"], "no kept workspace")
        self.assertEqual(workspacekeep.checkpoint(nxt, self.main, self.grant, "1", "1")["why"], "nothing new since the attempt started")
        calls = len(self.broker.calls)
        self.assertEqual(workspacekeep.checkpoint(nxt, self.main, os.path.join(self.tmp.name, "none.json"), "1", "1")["why"], "no media grant")
        self.assertEqual(len(self.broker.calls), calls)

    def test_kept_ignored_files_never_overwrite_or_escape(self):
        nxt = self.clone("five")
        write(nxt, "local.cfg", "mine\n")
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w") as tar:
            for name, text in (("local.cfg", b"theirs"), ("../escape.log", b"x"), ("debug.log", b"ok"), ("src/app.py", b"tracked"), ("id_rsa", b"k")):
                info = tarfile.TarInfo(name)
                info.size = len(text)
                tar.addfile(info, io.BytesIO(text))
        self.assertEqual(workspacekeep._untar(nxt, buffer.getvalue()), 1)
        self.assertEqual(read(os.path.join(nxt, "local.cfg")), "mine\n")
        self.assertEqual(read(os.path.join(nxt, "debug.log")), "ok")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "escape.log")))
        self.assertEqual(read(os.path.join(nxt, "src", "app.py")), "print(1)\n")

    def test_the_hook_keeps_it_at_most_every_few_minutes(self):
        stamp = os.path.join(self.tmp.name, "stamp")
        self.assertTrue(workspacekeep.due(stamp, 1000.0))
        os.utime(stamp, (1000.0, 1000.0))
        self.assertFalse(workspacekeep.due(stamp, 1000.0 + workspacekeep.CHECKPOINT_SECONDS - 1))
        self.assertTrue(workspacekeep.due(stamp, 1000.0 + workspacekeep.CHECKPOINT_SECONDS))
        for path in (".env", "a/.env.local", "id_ed25519", "x/.ssh/config", "deploy/kubeconfig", "secrets.yaml"):
            self.assertTrue(workspacekeep.secret_path(path), path)
        self.assertFalse(workspacekeep.secret_path("src/env.py"))

    def test_a_stopping_pod_keeps_it_once_more_from_the_runs_arguments(self):
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
        import workspace_hook
        work = self.first_attempt()
        stamp = os.path.join(self.tmp.name, "stamp")
        args = [work, self.main, self.grant, "41", "1", stamp]
        saved = os.path.join(self.tmp.name, "workspace-hook.json")
        with open(saved, "w", encoding="utf-8") as handle:
            json.dump(args, handle)
        with mock.patch.object(sys, "stdin", io.StringIO("{}")):
            workspace_hook.main(["hook", *args])
            self.assertIn("workspace.bundle", self.broker.kept)
            self.broker.kept.clear()
            workspace_hook.main(["hook", *args])
            self.assertEqual(self.broker.kept, {}, "not again within the few minutes")
            workspace_hook.main(["hook", "--final", saved])
            self.assertIn("ignored.tar", self.broker.kept, "the stopping pod's: now, with the ignored files")
            self.assertEqual(workspace_hook.main(["hook", "--final", os.path.join(self.tmp.name, "none.json")]), 0)

            with mock.patch.object(workspace_hook.workspacekeep, "checkpoint", side_effect=OSError("disk full")), \
                    mock.patch.object(workspace_hook.forgework, "to_end", return_value=True), mock.patch.object(workspace_hook.forgework, "end") as end:
                self.assertEqual(workspace_hook.main(["hook", "--final", saved]), 0)
                end.assert_called_once_with(self.grant)

    def test_the_runs_hook_command_takes_numbers_as_its_inputs_have_them(self):
        # 2026-12-12: the run id (an int from runtime.run_id) crashed shlex.quote in every run's job.
        import shlex
        import work
        work_dir = self.first_attempt()
        area = os.path.join(self.tmp.name, "area")
        hook = os.path.join(area, "control", "scripts", "workspace_hook.py")
        os.makedirs(os.path.dirname(hook))
        write(os.path.dirname(hook), "workspace_hook.py", "")
        runner_temp = os.path.join(self.tmp.name, "runner")
        os.makedirs(os.path.join(runner_temp, "agent-media"))
        with open(self.grant, encoding="utf-8") as src, open(os.path.join(runner_temp, "agent-media", "grant.json"), "w", encoding="utf-8") as dst:
            dst.write(src.read())
        inputs = {"attempt": 2, "issue": 7, "round": 1, "mode": "new"}
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": runner_temp, "BASE_SHA": self.main, "GITHUB_RUN_ID": "49039625024"}):
            command = work.workspace_hook(area, work_dir, inputs)
        parts = shlex.split(command)
        self.assertEqual(parts[1:], [hook, work_dir, self.main, os.path.join(runner_temp, "agent-media", "grant.json"),
                                     "49039625024", "2", os.path.join(runner_temp, "agent-media", "workspace-stamp")])
        with open(os.path.join(runner_temp, "agent-media", "workspace-hook.json"), encoding="utf-8") as handle:
            saved = json.load(handle)
        self.assertTrue(all(isinstance(part, str) for part in saved), "--final takes only strings")
        self.assertEqual(saved, parts[2:])
        with mock.patch.dict(os.environ, {"RUNNER_TEMP": runner_temp, "BASE_SHA": self.main, "GITHUB_RUN_ID": ""}):
            self.assertEqual(shlex.split(work.workspace_hook(area, work_dir, inputs))[5], "0", "no run id")

    def test_the_job_keeps_it_last_even_when_cancelled(self):
        with open(WORKFLOW, encoding="utf-8") as handle:
            text = handle.read()
        step = text.split("- name: Keep the workspace for the next attempt", 1)[1].split("- name:", 1)[0]
        self.assertIn("if: always()", step)
        self.assertIn("work.py\" keep-workspace", step)
        self.assertNotIn("secrets.", step, "no secret in this step")
        self.assertLess(text.index("work.py\" collect"), text.index("work.py\" keep-workspace"))


if __name__ == "__main__":
    unittest.main()
