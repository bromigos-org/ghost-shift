"""The image tests on the lab forge (.forgejo/lab_images.py, which makes .forgejo/workflows/lab-images.yml):
the workflow is GitHub's steps and nothing older, it asks only for the candidate machines and never publishes, and its
first job runs every image test whenever it can't tell which ones a change needs."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
MAKER = ROOT / ".forgejo" / "lab_images.py"
if MAKER.exists():
    spec = importlib.util.spec_from_file_location("lab_images", MAKER)
    li = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(li)


@unittest.skipUnless(MAKER.exists(), "a business's copy without the lab forge's workflows")
class Workflow(unittest.TestCase):
    def setUp(self):
        self.text = li.OUT.read_text()
        self.jobs = dict(re.findall(r"(?ms)^  ([a-z-]+):\n(.*?)(?=^  [a-z-]+:\n|\Z)", self.text.partition("\njobs:\n")[2]))

    def test_it_is_githubs_steps_as_they_are_now(self):
        self.assertEqual(self.text, li.workflow(), "run: python3 .forgejo/lab_images.py write")

    def test_every_image_github_builds_for_a_change_is_tested_here(self):
        """A new image, or a new job with one, is added to JOBS or this fails."""
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            text = path.read_text()
            if not re.search(r"(?m)^  pull_request:", text):
                continue
            for job in re.findall(r"(?m)^  ([\w-]+):$", li.block(text, "jobs", 0)):
                body = li.block(li.block(text, "jobs", 0), job, 2)
                if "docker build" in body and job != "publish":
                    self.assertIn((path.stem, job), {(file, j) for _, file, wanted, _ in li.JOBS.values() for j in wanted})

    def test_every_step_is_there_word_for_word(self):
        left = {("unit", "Run the tests")}        # sessions.yml's: lab-candidate.yml runs them, with Postgres and Vault beside it
        for key, (_, file, wanted, _) in li.JOBS.items():
            for job in wanted:
                for title, step in li.steps(li.block(li.block(li.source(file), "jobs", 0), job, 2)):
                    if re.search(r"(?m)^        run: ", step) and not (key == "sessions" and (job, title) in left):
                        self.assertIn(step + "\n", self.jobs[key], f"{key}: {title}")

    def test_the_names_the_queue_reads(self):
        self.assertRegex(self.text, r"(?m)^name: Lab images$")
        names = [re.search(r"(?m)^    name: (.+)$", job)[1] for job in self.jobs.values()]
        self.assertEqual(names[0], "Which images this changes (lab)")
        self.assertEqual(len(names), len(set(names)))
        for name, job in zip(names, self.jobs.values()):
            name += "" if name == names[0] else " (lab)"
            self.assertIn(f'MARK: "reached-end / Lab images / {name}"', job)
            steps = re.findall(r"(?m)^      - (?:&\w+\n        )?name: (.+)$|^      - (\*checkout)$", job)
            self.assertEqual((steps[0][0], steps[-1][0]), ("Say that it started", "Say that it reached its end"), name)
            self.assertIn("name: Say that it reached its end\n        if: always()\n", job)

    def test_only_the_first_job_always_runs(self):
        """The others by an empty matrix, tried on a real Forgejo 15.0.13: no runner, no status. With an `if:` each takes a machine only to skip."""
        first, *others = self.jobs.items()
        self.assertEqual(first[0], "which")
        self.assertNotRegex(first[1], r"(?m)^    (if|needs):")
        for key, job in others:
            self.assertIn(f'    needs: which\n    strategy: {{matrix: {{where: "${{{{ fromJSON(needs.which.outputs.{key}) }}}}"}}}}\n', job)
            self.assertNotRegex(job, r"(?m)^    if:")
            self.assertIn(f"      {key}: ${{{{ steps.which.outputs.{key} }}}}\n", first[1])

    def test_only_a_candidate_starts_it_on_the_machines_made_for_it(self):
        self.assertEqual(li.block(self.text, "on", 0).split(), ["push:", "branches:", '["candidate/pr-*"]'])
        self.assertEqual(set(re.findall(r"(?m)^    runs-on: (.+)$", self.text)), {"lab-candidate-amd64", "lab-candidate-arm64"})
        self.assertEqual(len(re.findall(r"(?m)^    runs-on: ", self.text)), len(self.jobs))
        group = re.search(r"(?m)^  group: (\S+?)-\$", self.text)[1]
        for path in [*(ROOT / ".github/workflows").glob("*.yml"), *(ROOT / ".forgejo/workflows").glob("*.yml")]:
            if path != li.OUT:
                self.assertNotIn(f"group: {group}-$", path.read_text(), path.name)

    def test_it_publishes_nothing_and_asks_for_no_sign_in(self):
        for word in ("docker push", "docker login", "--push", "secrets.", "permissions:", "id-token", "packages:", "ghcr.io/${"):
            self.assertNotIn(word, self.text)

    def test_images_are_by_digest_and_no_action_is_used(self):
        for image in re.findall(r"(?m)^ +image: (.+)$", self.text):
            self.assertRegex(image, r"@sha256:[0-9a-f]{64}$")
        self.assertNotRegex(self.text, r"(?m)^\s+(- )?uses:")

    def test_a_plain_command_is_one_yaml_reads(self):
        for line in re.findall(r"(?m)^ +run: ([^|&*'\"\s].*)$", self.text):
            self.assertNotRegex(line, r":\s|\s#", "a `: ` ends a plain value: write it under `run: |`")

    def test_tests_that_run_in_node_have_it(self):
        """They skip without it, unseen. A test job's own container has none; an image's tests bring their own."""
        for key, (_, file, wanted, _) in li.JOBS.items():
            tests = [ROOT / m for m in re.findall(r"unittest discover -s ([\w/-]+)", self.jobs[key]) if "docker run" not in self.jobs[key].partition(f"-s {m}")[0].rpartition("- name:")[2]]
            needs = any(re.search(r"""which\(["']node["']\)|\[["']node["'],""", path.read_text()) for folder in tests for path in folder.glob("test_*.py"))
            self.assertEqual("/usr/local/bin/node" in self.jobs[key], needs or "docs/diagrams/render.sh" in self.jobs[key], key)
        self.assertRegex(li.NODE, r"@sha256:[0-9a-f]{64}$")

    def test_what_this_cant_copy_is_refused(self):
        real = li.source("lead")
        for change in (real.replace("actions/checkout@", "someone/build@"), real.replace("      - name: Build the image", "      - id: x\n        name: Build the image"),
                       re.sub(r"(  pull_request:\n(?:    types:.*\n)?    paths:\n)", r"\1      - '!x'\n", real)):
            self.assertNotEqual(change, real)
            with mock.patch.object(li, "source", lambda name: change), self.assertRaises(ValueError):
                li.taken("lead", {"test": None})
                li.paths("lead")


@unittest.skipUnless(MAKER.exists(), "a business's copy without the lab forge's workflows")
class Which(unittest.TestCase):
    TABLE = {"a": ["a/**", "one.txt"], "b": ["b/**"]}

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        who = {f"GIT_{x}_{y}": v for x in ("AUTHOR", "COMMITTER") for y, v in (("NAME", "t"), ("EMAIL", "t@example.com"))}
        patch = mock.patch.dict(os.environ, {**env, **who, "GIT_CONFIG_GLOBAL": os.devnull}, clear=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.git("init", "-q", "-b", "work", ".")
        self.main = self.commit("start", **{"a/x": "1", "b/x": "1", "other": "1"})
        self.git("update-ref", "refs/lab/main", self.main)

    def git(self, *args):
        return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, message, **files):
        for name, text in files.items():
            Path(name).parent.mkdir(parents=True, exist_ok=True)
            Path(name).write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)
        return self.git("rev-parse", "HEAD")

    def needs(self):
        return [key for key, runs in li.needed(self.TABLE)[0].items() if runs]

    def test_what_a_change_touches_and_nothing_else(self):
        for files, runs in (({"other": "2"}, []), ({"a/deep/y": "1"}, ["a"]), ({"one.txt": "1"}, ["a"]), ({"b/x": "2", "a/x": "2"}, ["a", "b"]), ({"ab/x": "1", "b.txt": "1"}, []), ({"a/ü \"q\"\n": "1"}, ["a"])):
            self.git("reset", "-q", "--hard", self.main)
            self.commit("change", **files)
            self.assertEqual(self.needs(), runs, files)

    def test_a_file_that_goes_or_moves_away_counts(self):
        self.git("mv", "a/x", "c")
        self.commit("move")
        self.assertEqual(self.needs(), ["a"])

    def test_several_changes_tested_together_count_whole(self):
        """The queue tests the last of a group alone, and all of them land with it."""
        first = self.commit("first", **{"a/x": "2"})
        self.commit("second", **{"b/x": "2"})
        self.commit("third", other="2")
        self.assertEqual(self.needs(), ["a", "b"])
        self.git("update-ref", "refs/lab/main", first)             # the first has landed
        self.assertEqual(self.needs(), ["b"])

    def test_what_main_gained_since_is_not_the_changes(self):
        self.commit("change", other="2")
        change = self.git("rev-parse", "HEAD")
        self.git("checkout", "-q", "--detach", self.main)
        self.git("update-ref", "refs/lab/main", self.commit("main goes on", **{"a/x": "2"}))
        self.git("checkout", "-q", "--detach", change)
        self.assertEqual(self.needs(), [])

    def test_all_of_them_when_it_cant_tell(self):
        self.commit("these tests", **{".forgejo/workflows/lab-images.yml": "x"})
        self.assertEqual(self.needs(), ["a", "b"])
        self.git("checkout", "-q", "--orphan", "alone")
        self.commit("no commit in common with main")
        self.assertEqual(self.needs(), ["a", "b"])
        self.git("checkout", "-q", "-f", self.main)
        self.assertEqual(self.needs(), ["a", "b"])                 # main itself: nothing to go by
        with mock.patch.object(li, "git", lambda *a: None):
            self.assertEqual(self.needs(), ["a", "b"])
        real = li.git
        self.git("checkout", "-q", "-f", self.main)
        self.commit("change", other="3")
        self.assertEqual(self.needs(), [])
        with mock.patch.object(li, "git", lambda *a: None if a[0] == "diff" else real(*a)):
            self.assertEqual(self.needs(), ["a", "b"])

    def test_its_answer_is_the_jobs_outputs(self):
        self.commit("change", **{"b/x": "2"})
        with mock.patch.dict(os.environ, {"PATHS": json.dumps(self.TABLE), "GITHUB_OUTPUT": "out"}), mock.patch("builtins.print"):
            self.assertEqual(li.main(["which"]), 0)
        self.assertEqual(Path("out").read_text(), 'a=[]\nb=["lab"]\n')


@unittest.skipUnless(MAKER.exists(), "a business's copy without the lab forge's workflows")
class Suites(unittest.TestCase):
    """The broker's and the session store's tests of lab-candidate.yml: when they end at once."""

    def test_githubs_own_paths_decide(self):
        """One source: each file's two lists are the same, and every path in them exists, so none is a name long gone."""
        for name in ("broker", "sessions"):
            self.assertEqual(li.paths(name), li.paths(name, "push"), name)
            self.assertIn(f".github/workflows/{name}.yml", li.paths(name))
            self.assertTrue(li.touched([f"{name}/tests/test_x.py"], li.paths(name)), name)
            for path in li.paths(name):
                self.assertTrue((ROOT / path.removesuffix("/**")).exists(), f"{name}: {path}")

    def test_what_the_suites_share(self):
        for name in ("tests/run_suite.py", "tests/run_suite.sh", "tests/fake_github.py", "tests/fixtures/x.json", "scripts/test-requirements.txt", "tests/test_lent.py"):
            self.assertTrue(li.shared(name, {"tests/test_lent.py"}), name)
        for name in ("tests/test_other.py", "scripts/plan.py", "docs/tests/x.md"):
            self.assertFalse(li.shared(name, {"tests/test_lent.py"}), name)
        for name in li.HELPERS:
            self.assertTrue((ROOT / name).exists(), name)
        # What they really import from there today.
        for name, lent in (("broker", "tests/test_lead_tick.py"), ("sessions", "broker/tests/test_broker.py")):
            found = li.borrowed(ROOT / name / "tests")
            self.assertIn(lent, found)
            self.assertTrue((ROOT / lent).exists(), lent)
            for module in {path.rpartition("/")[2] for path in found}:
                self.assertTrue(any((ROOT / path).exists() for path in found if path.endswith("/" + module)), f"{name}: {module}")


if __name__ == "__main__":
    unittest.main()
