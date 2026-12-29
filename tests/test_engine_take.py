"""scripts/engine.py: which files are the engine's, taking a newer engine into a business's
control repository, and the marker that says which engine it carries. Made-up trees in a
temporary directory; the one git checkout is made here. No network."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import engine  # noqa: E402

SHA = "a" * 40
NOW = datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def read(root, rel):
    with open(os.path.join(root, rel), encoding="utf-8") as handle:
        return handle.read()


class Ran:
    """subprocess.run, stood in for: each command's answer by its script's name."""

    def __init__(self, codes=None):
        self.codes, self.calls = codes or {}, []

    def __call__(self, argv, cwd=None, **kw):
        self.calls.append((argv[1:], cwd))
        name = argv[1] + (" --write" if "--write" in argv else "")
        return subprocess.CompletedProcess(argv, self.codes.get(name, 0), "", "said why\n" if self.codes.get(name) else "")


class Take(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="engine-take-")
        self.src, self.dst = os.path.join(self.tmp.name, "engine"), os.path.join(self.tmp.name, "control")
        # the engine, as fetched
        for rel, text in (("scripts/plan.py", "new plan"), ("scripts/agentlib/new.py", "new"), ("tests/test_x.py", "x2"),
                          (".github/workflows/tick.yml", "tick2"), ("docs/decisions/README.md", "how"),
                          ("docs/decisions/2026-engine-own.md", "the engine's business's decision"),
                          ("tests/test_this_business.py", "the engine's own business's values"), ("business.yml", "engine's own"),
                          ("THIRD_PARTY_NOTICES.md", "notices"), ("ghosts/cast.json", "{}"),
                          ("ghosts/legacy-callsigns.json", "{}")):
            write(self.src, rel, text)
        # a business's control repository, a little behind
        for rel, text in (("business.yml", "theirs"), ("policy.yml", "theirs"), ("schedules/morning.md", "theirs"),
                          ("projects.yml", "theirs"), ("scripts/plan.py", "old plan"), ("scripts/gone.py", "removed upstream"),
                          ("tests/test_x.py", "x1"), (".github/workflows/tick.yml", "tick1"),
                          ("docs/decisions/2026-their-own.md", "their decision"), ("tests/test_this_business.py", "their values"),
                          ("ghosts.yml", "their roster")):
            write(self.dst, rel, text)

    def tearDown(self):
        self.tmp.cleanup()

    def test_takes_the_engine_and_leaves_the_business_alone(self):
        ran = Ran()
        code, report = engine.take(self.src, self.dst, SHA, now=NOW, engine="example-org/engine", run=ran)
        self.assertEqual(code, 0, report)
        self.assertEqual(read(self.dst, "scripts/plan.py"), "new plan")
        self.assertEqual(read(self.dst, "scripts/agentlib/new.py"), "new")
        self.assertEqual(read(self.dst, ".github/workflows/tick.yml"), "tick2")
        self.assertFalse(os.path.exists(os.path.join(self.dst, "scripts/gone.py")), "a file the engine removed goes")
        for rel, text in (("business.yml", "theirs"), ("policy.yml", "theirs"), ("schedules/morning.md", "theirs"), ("projects.yml", "theirs"),
                          ("docs/decisions/2026-their-own.md", "their decision"), ("tests/test_this_business.py", "their values"),
                          ("ghosts.yml", "their roster")):
            self.assertEqual(read(self.dst, rel), text, rel)
        self.assertFalse(os.path.exists(os.path.join(self.dst, "docs/decisions/2026-engine-own.md")), "another business's decision")
        self.assertEqual(read(self.dst, "docs/decisions/README.md"), "how")
        self.assertIn("scripts/gone.py", report["remove"])
        self.assertIn("scripts/agentlib/new.py", report["add"])
        self.assertIn("scripts/plan.py", report["change"])
        mark = json.loads(read(self.dst, ".engine.json"))
        self.assertEqual(mark, {"schema": 1, "commit": SHA, "engine": "example-org/engine", "taken_at": "2026-11-30T18:00:00Z"})
        # the form first, then the checks, all in the control repository
        self.assertEqual([c[0][0] for c in ran.calls], ["scripts/account_source.py", "scripts/plan.py", "scripts/account_source.py"])
        self.assertIn("--write", ran.calls[0][0])
        self.assertTrue(all(cwd == self.dst for _, cwd in ran.calls))

    def test_the_old_harness_copy_goes_and_the_ghost_pin_comes(self):
        """ghost moved to its own repository (bromigos-org/ghost): the engine has
        no harness/ now, so a take removes a business's old copy, and brings
        ghost.lock.json, the commit work.yml checks out into harness/."""
        write(self.dst, "harness/bin/ghost.mjs", "the old copy")
        write(self.src, "ghost.lock.json", '{"repository": "bromigos-org/ghost", "commit": "' + "a" * 40 + '"}')
        code, report = engine.take(self.src, self.dst, SHA, now=NOW, engine="example-org/engine", run=Ran())
        self.assertEqual(code, 0, report)
        self.assertFalse(os.path.exists(os.path.join(self.dst, "harness/bin/ghost.mjs")))
        self.assertIn("harness/bin/ghost.mjs", report["remove"])
        self.assertIn("ghost.lock.json", report["add"])

    def test_a_business_lists_its_own_files_inside_engine_folders(self):
        """`.engine-business` (the sandbox's proofs): never copied, changed or
        removed, and listed as kept; it can never shield an engine file."""
        write(self.dst, ".github/workflows/proof.yml", "the business's own workflow")
        write(self.dst, "scripts/proof.py", "the business's own script")
        write(self.dst, ".engine-business", "# ours\n.github/workflows/proof.yml\nscripts/proof.py\nscripts/plan.py\n../etc/passwd\nnotes/x.md\n")
        code, report = engine.take(self.src, self.dst, SHA, now=NOW, run=Ran())
        self.assertEqual(code, 0, report)
        self.assertEqual(read(self.dst, ".github/workflows/proof.yml"), "the business's own workflow")
        self.assertEqual(read(self.dst, "scripts/proof.py"), "the business's own script")
        self.assertEqual(read(self.dst, "scripts/plan.py"), "new plan", "an engine file listed there is still taken")
        self.assertIn(".github/workflows/proof.yml", report["kept"])
        self.assertIn("scripts/proof.py", report["kept"])
        self.assertNotIn("scripts/proof.py", report["remove"])
        self.assertEqual(sorted(r.split(":")[0] for r in report["refused"]), ["../etc/passwd", "notes/x.md", "scripts/plan.py"])
        self.assertIn("scripts/gone.py", report["remove"], "an unlisted file still goes")

    def test_a_source_that_is_a_copy_gives_the_engine_alone(self):
        """A copy's own suite takes from the copy it runs in
        (tests/test_engine_take_templates.py): the files that copy lists in
        its `.engine-business` are its business's, so they are not taken, and
        a business that has none of them gets none (the sandbox's proofs once
        came along and failed the account-source check)."""
        write(self.src, ".github/workflows/proof.yml", "the copy's own workflow")
        write(self.src, "scripts/proof.py", "the copy's own script")
        write(self.src, ".engine-business", "# the copy's own\n.github/workflows/proof.yml\nscripts/proof.py\n")
        write(self.dst, "scripts/proof.py", "this business's own script, unlisted")
        code, report = engine.take(self.src, self.dst, SHA, now=NOW, run=Ran())
        self.assertEqual(code, 0, report)
        self.assertFalse(os.path.exists(os.path.join(self.dst, ".github/workflows/proof.yml")))
        self.assertNotIn(".github/workflows/proof.yml", report["add"])
        self.assertIn("scripts/proof.py", report["remove"], "not the engine's, and this business does not list it")
        self.assertEqual(read(self.dst, "scripts/plan.py"), "new plan", "the engine's files still come")
        self.assertNotIn("scripts/proof.py", engine.engine_files(self.src, engine.source_own(self.src)))

    def test_the_businesss_own_workflows_are_not_held_to_the_engines_forms(self):
        """account_source and the workflow tests read the engine's workflows
        only: a workflow the business lists is its own responsibility."""
        import account_source
        write(self.dst, ".github/workflows/tick.yml", "engine")
        write(self.dst, ".github/workflows/proof.yml", "the business's own")
        write(self.dst, ".engine-business", ".github/workflows/proof.yml\nscripts/proof.py\n")
        self.assertEqual([os.path.basename(p) for p in account_source.workflow_files(self.dst)], ["tick.yml"])
        os.remove(os.path.join(self.dst, ".engine-business"))
        self.assertEqual([os.path.basename(p) for p in account_source.workflow_files(self.dst)], ["proof.yml", "tick.yml"])
        self.assertFalse(os.path.exists(os.path.join(engine.__file__, "..", "..", ".engine-business")), "the engine itself lists none")

    def test_the_summary_says_the_engines_own_builds_do_not_run_in_a_copy(self):
        code, report = engine.take(self.src, self.dst, SHA, check=True, now=NOW, run=Ran())
        self.assertIn("These workflows are the engine's own and do not run in a copy", engine.render(report))
        import test_workflows
        self.assertEqual(engine.ENGINE_BUILDS, test_workflows.Workflows.ENGINE_BUILDS)

    def test_every_file_a_take_removes_is_said_loudly(self):
        code, report = engine.take(self.src, self.dst, SHA, check=True, now=NOW, run=Ran())
        said = engine.render(report)
        self.assertIn("::warning::would remove scripts/gone.py: the engine does not have it. If it is this business's own, list it in .engine-business", said)

    def test_check_changes_nothing(self):
        before = {rel: read(self.dst, rel) for rel in ("scripts/plan.py", "scripts/gone.py")}
        code, report = engine.take(self.src, self.dst, SHA, check=True, now=NOW, run=Ran())
        self.assertEqual(code, 0)
        self.assertTrue(report["check"])
        self.assertEqual({rel: read(self.dst, rel) for rel in before}, before)
        self.assertFalse(os.path.exists(os.path.join(self.dst, ".engine.json")))
        self.assertIn("would take", engine.render(report))

    def test_a_failed_check_is_exit_one_and_says_why(self):
        code, report = engine.take(self.src, self.dst, SHA, now=NOW, run=Ran({"scripts/plan.py": 1}))
        self.assertEqual(code, 1)
        self.assertIn("FAIL plan --check", engine.render(report))

    def test_twice_is_nothing_to_take(self):
        engine.take(self.src, self.dst, SHA, now=NOW, run=Ran())
        code, report = engine.take(self.src, self.dst, SHA, check=True, now=NOW, run=Ran())
        self.assertEqual((code, report["add"], report["change"], report["remove"], report["was"]), (0, [], [], [], SHA))

    def test_refusals(self):
        self.assertEqual(engine.take(self.src, self.dst, "main", run=Ran())[0], 2)
        self.assertEqual(engine.take(self.src, self.src + "-nothing", SHA, run=Ran())[0], 2)
        self.assertEqual(engine.take(self.dst, self.dst, SHA, run=Ran())[0], 2)

    def test_a_checkout_must_be_the_commit_it_says_and_clean(self):
        git = lambda *a: subprocess.run(["git", *a], cwd=self.src, capture_output=True, text=True, check=True).stdout.strip()  # noqa: E731
        git("init", "-q")
        git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "add", "-A")
        git("-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "engine")
        head = git("rev-parse", "HEAD")
        code, report = engine.take(self.src, self.dst, SHA, check=True, run=Ran())
        self.assertEqual(code, 3)
        self.assertIn("not " + SHA, report["error"])
        write(self.src, "scripts/plan.py", "edited, not committed")
        code, report = engine.take(self.src, self.dst, head, check=True, run=Ran())
        self.assertEqual(code, 3)
        self.assertIn("not committed", report["error"])
        git("checkout", "-q", "--", "scripts/plan.py")
        self.assertEqual(engine.take(self.src, self.dst, head, check=True, run=Ran())[0], 0)

    def test_this_engine_names_its_own_files(self):
        files = engine.engine_files(ROOT)
        self.assertIn("scripts/engine.py", files)
        self.assertIn("docs/decisions/README.md", files)
        self.assertNotIn("tests/test_this_business.py", files)
        self.assertFalse([f for f in files if f.startswith(("schedules/", "docs/decisions/2"))])
        for top in ("business.yml", "policy.yml", "projects.yml"):
            self.assertNotIn(top, files)


if __name__ == "__main__":
    unittest.main()
