"""The lab forge's checks (.forgejo/workflows/lab-checks.yml, lab-pull.yml for a lab pull request, and
lab-candidate.yml for a commit that goes to review; #2862, #2863):
the engine waits for each job's status by name on one exact commit, so the
names are fixed here, the checkout takes that commit and nothing else, and
each job runs a whole suite."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILE = ROOT / ".forgejo" / "workflows" / "lab-checks.yml"
CANDIDATE = FILE.with_name("lab-candidate.yml")


def git(cwd, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    return subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def blocks(text, indent, opening):
    """{what `opening` captures: the text below it} for each line of `indent` spaces that matches it."""
    found, name = {}, None
    for line in text.splitlines():
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            match = re.fullmatch(" " * indent + opening, line)
            name = match[1] if match else None
            if name:
                found[name] = ""
        elif name:
            found[name] += line + "\n"
    return found


# GitHub's other required checks, the lab's copy of each (LabGates below).
GATES = {"kept-work", "public-build", "sessions"}
# These end at once, green, when the change touches nothing that GitHub starts them for.
SHORT = {"broker", "sessions"}
UNLESS = "        if: steps.needed.outputs.run != 'no'\n"


@unittest.skipUnless(FILE.exists(), "a business's copy without the lab forge's workflows")
class LabChecks(unittest.TestCase):
    def setUp(self):
        self.text = {path: path.read_text() for path in (FILE, CANDIDATE)}
        self.files = {path: blocks(text.partition("\njobs:\n")[2], 2, r"([\w-]+):") for path, text in self.text.items()}
        self.jobs = {**self.files[FILE], **self.files[CANDIDATE]}

    def field(self, job, key):
        return re.search(rf"(?m)^    {key}: (.+)$", self.jobs[job])[1]

    def script(self, job, name):
        """A step's `run`, the job's own or the one its `*anchor` names."""
        text = "".join(self.jobs.values()) if name == "Check out" else self.jobs[job]
        step = text[text.index(f"name: {name}\n"):]
        return textwrap.dedent(re.search(r"(?m)^        run: \|\n((?:          .*\n|\n)+)", step)[1])

    def test_the_names_the_engine_waits_for(self):
        # A working copy's shared runners serve no repository whose home is the forge: there each job gets a machine of its own.
        where = {job: re.fullmatch(r"\$\{\{ vars\.WORKING_COPY && '(lab-(\w+))' \|\| 'lab-candidate-(\w+)' \}\}", self.field(job, "runs-on")) for job in self.jobs}
        # The queue is short of amd64 machines, which build the images. The session store's tests take 13 minutes on arm64 and 24 on amd64.
        self.assertEqual({job for job in self.jobs if where[job] and where[job][3] != "amd64"}, {"arm64", "copy", "copy-lead", "sessions"} & set(self.jobs))
        self.assertEqual({self.field(job, "name"): where[job] and where[job][1] for job in self.jobs},
                         {"Unit tests (lab arm64)": "lab-arm64", "Unit tests (lab amd64)": "lab-amd64",
                          "Unit tests as a copy (lab)": "lab-arm64", "Lead tests as a copy (lab)": "lab-amd64", "Broker tests (lab)": "lab-amd64",
                          "Kept work (lab)": "lab-arm64", "Public build holds nothing private (lab)": "lab-amd64", "Sessions tests (lab)": "lab-arm64"})

    def test_the_unit_tests_on_a_builders_push_and_all_on_a_candidate(self):
        # On amd64 alone for a builder: one arm64 runner serves every working copy. Before anything lands both have run.
        self.assertEqual(set(self.files[FILE]), {"amd64"})
        # Never on agent/**: nothing reads that run, and the change is tested as its lab pull request (lab-pull.yml).
        branches = {path.name: re.search(r"(?m)^  push:\n    branches: (.+)$", text)[1] for path, text in self.text.items()}
        self.assertEqual(branches, {"lab-checks.yml": '["builder/**", "candidate/**"]', "lab-candidate.yml": '["candidate/**"]'})
        groups = set()
        for path, text in self.text.items():
            self.assertRegex(text, r"(?m)^name: Lab checks$", path.name)   # the statuses' first word
            self.assertRegex(text, r"(?m)^  cancel-in-progress: true$", path.name)
            groups.add(re.search(r"(?m)^  group: (.+)$", text)[1])
        self.assertEqual(len(groups), 2, "one file's run must not end the other's")

    def test_no_job_can_be_skipped(self):
        # Forgejo 15 gives a skipped job the status `success` (services/actions/commit_status.go).
        for job, text in self.jobs.items():
            # A step may be left out, by one answer alone: no answer runs it. The job itself still runs and reports.
            self.assertNotRegex(text.replace(UNLESS, "") if job in SHORT else text, r"(?m)^\s+(- )?if:", job)
            self.assertNotRegex(text, r"(?m)^    (needs|continue-on-error):", job)

    def test_a_pull_request_starts_githubs_three_checks_and_no_required_name(self):
        """The first run a ghost's change gets on the forge. It runs where the pull request goes: on the machines the merge
        queue's candidates wait for, so these three and one architecture; the candidate has all of them on both. The queue
        refuses a required name that stands twice in the files of one title; the engine reads "(push)" alone for those."""
        starts = {path.name for path in FILE.parent.glob("*.y*ml") if re.search(r"(?m)^\s*[^#\n]*\bpull_request", path.read_text().partition("\non:")[2].partition("\njobs:")[0])}
        self.assertEqual(starts, {"lab-pull.yml"})
        text = FILE.with_name("lab-pull.yml").read_text()
        self.assertRegex(text, r"(?m)^name: Lab checks$")
        self.assertRegex(text, r"(?m)^  pull_request:$")
        self.assertIn("group: lab-pull-${{ github.ref }}\n  cancel-in-progress: true\n", text)
        jobs = blocks(text.partition("\njobs:\n")[2], 2, r"([\w-]+):")
        names = {"pull": ("amd64", "Unit tests of the pull request (lab arm64)"),
                 "pull-copy": ("copy", "Unit tests of the pull request as a copy (lab)"),
                 "pull-public-build": ("public-build", "Public build of the pull request holds nothing private (lab)")}
        self.assertEqual(list(jobs), list(names))
        self.assertFalse(set(jobs) & set(self.jobs))
        self.assertFalse({name for _, name in names.values()} & {self.field(job, "name") for job in self.jobs})
        # Word for word the candidate's jobs. The second file's first steps are the first's, which are the same (the next test).
        shared = self.jobs["copy"].partition("      - &checkout\n")[2].partition("      - &make-copy\n")[0]
        for job, (twin, name) in names.items():
            same = self.jobs[twin].replace(f"name: {self.field(twin, 'name')}\n", f"name: {name}\n")
            if job == "pull":
                same = same.replace("'lab-amd64' || 'lab-candidate-amd64'", "'lab-arm64' || 'lab-candidate-arm64'")
            # But for what a candidate says of the commits under it, and nothing at all for the merge queue's own push.
            same = re.sub(r"      - &under\n(?:        .*\n)+|      - \*under\n|    env: \{LAB_CHECK: .+\n", "", same)
            same = same.replace(f"name: {name}\n", f"name: {name}\n    if: ${{{{ github.event.sender.login != 'forge-queue' }}}}\n")
            if twin == "copy":
                same = same.replace("      - &checkout\n" + shared, "      - *checkout\n      - *deps\n")
                # And a short copy.
                chosen = re.search(r"(?ms)^      - name: Choose what the copy runs\n.*?(?=^      - name: Run)", jobs[job])[0]
                same = same.replace("      - name: Run the tests in the copy\n", chosen + "      - name: Run the tests in the copy\n")
            same = re.sub(r"(?m)^      - &(?:tests|make-copy)\n        name:", "      - name:", same)
            self.assertEqual(re.sub(r"(?m)^  #.*\n?", "", jobs[job]).strip(), re.sub(r"(?m)^  #.*\n?", "", same).strip(), job)
            self.assertEqual(len(re.findall(r"(?m)^\s+(?:- )?if:", jobs[job])), 1, job)

    def test_the_short_copy_of_a_pull_request_is_whole_when_main_cant_be_read(self):
        text = FILE.with_name("lab-pull.yml").read_text()
        step = textwrap.dedent(text.partition("      - name: Choose what the copy runs\n")[2].partition("        run: |\n")[2].partition("      - name:")[0])
        with tempfile.TemporaryDirectory() as folder:
            origin, home = Path(folder, "example/app.git"), Path(folder, "home")
            home.mkdir()
            for name, words in (("tests/test_near.py", "import money\n"), ("tests/test_far.py", "import other\n"), ("scripts/money.py", "X = 1\n")):
                (origin / name).parent.mkdir(parents=True, exist_ok=True)
                (origin / name).write_text(words)
            shutil.copy(ROOT / "tests/copy_select.py", origin / "tests/copy_select.py")
            git(origin, "init", "-q", "-b", "main")
            git(origin, "add", "-A")
            git(origin, "commit", "-q", "-m", "main")
            git(origin, "checkout", "-q", "-b", "change")
            (origin / "scripts/money.py").write_text("X = 2\n")
            git(origin, "commit", "-q", "-am", "the change")
            for main, want in (("main", "test_near\n"), ("gone", None)):
                work = Path(folder, main)
                git(home, "clone", "-q", f"file://{origin}", str(work / "w"))
                git(work / "w", "checkout", "-q", "--detach", "origin/change")
                git(work / "w", "update-ref", "-d", "refs/remotes/origin/main")
                env = {"PATH": os.environ["PATH"], "HOME": str(home), "TOKEN": "t", "REPO": "example/app", "REF": "refs/heads/change", "MAIN": main,
                       "RUNNER_TEMP": str(work), "GITHUB_ENV": str(work / "env"), "FORGE_INTERNAL_URL": f"file://{folder}"}
                done = subprocess.run(["bash", "-e", "-c", step], cwd=work / "w", env=env, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual((work / "copy-only.txt").read_text() if (work / "env").exists() else None, want, done.stdout)
                self.assertIn("short copy: 1 of 2" if want else "whole copy, because the change can't be read", done.stdout)

    def test_each_job_runs_its_whole_suite_without_the_forges_variables(self):
        suites = {"arm64": ("Run the tests", ["tests"]),
                  "copy": ("Run the tests in the copy", ["tests"]),
                  "copy-lead": ("Run the lead's tests in the copy", ["lead/tests"]), "broker": ("Run the broker's tests", ["broker/tests"])}
        self.assertEqual(set(suites) | {"amd64"} | GATES, set(self.jobs))
        self.assertIn("      - *checkout\n      - *deps\n      - name: Run the tests\n", self.jobs["arm64"])
        self.assertEqual(self.script("amd64", "Run the tests"), self.script("arm64", "Run the tests"))
        self.assertIn("- *make-copy\n", self.jobs["copy-lead"])
        self.assertIn("- *checkout\n      - *deps\n", self.jobs["copy-lead"])
        self.assertIn(f"      - name: Install pinned test dependencies\n{UNLESS}        run: *deps-run\n", self.jobs["broker"])
        # YAML shares steps within a file only: the first job of each has the same two.
        first = [self.files[path][job].split("      - &checkout\n")[1].split(end)[0]
                 for path, job, end in ((FILE, "amd64", "      - &tests\n"), (CANDIDATE, "copy", "      - &make-copy\n"))]
        self.assertEqual(first[0], first[1].replace("run: &deps-run |", "run: |"))
        for job, (name, dirs) in suites.items():
            run = self.script(job, name)
            for folder in dirs:
                self.assertIn(f"bash tests/run_suite.sh {folder}\n", run + "\n", job)
            self.assertIn("unset $(env", run, job)

    def test_the_big_suites_say_what_memory_they_used_and_still_fail(self):
        """A worker killed for memory ends with 137 and nothing else: the kernel's own count tells it from another kill."""
        for job, name in (("arm64", "Run the tests"), ("copy", "Run the tests in the copy")):
            said = next(line for line in self.script(job, name).splitlines() if line.startswith("trap "))
            with tempfile.TemporaryDirectory() as folder:
                Path(folder, "memory.peak").write_text("1048576000\n")
                Path(folder, "memory.events").write_text("oom 1\noom_kill 2\n")
                for where in (folder, folder + "/none"):
                    for then, code in (("true", 0), ("exit 3", 3), ("(exit 4)\necho never", 4)):
                        ran = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", said.replace("/sys/fs/cgroup", where) + "\n" + then], capture_output=True, text=True)
                        self.assertEqual((ran.returncode, ran.stdout.replace(folder, "")), (code, "/memory.peak:1048576000\n/memory.events:oom 1\n/memory.events:oom_kill 2\n" if where == folder else ""))

    def test_two_suites_end_at_once_when_nothing_of_theirs_changed(self):
        """The real step, on a real git: main's rule and main's paths decide, for everything that would land with the commit."""
        for job in SHORT:
            head, *steps = re.split(r"(?m)^      - ", self.jobs[job].partition("    steps:\n")[2])
            tests = [s for s in steps if "tests" in s.partition("\n")[0].lower() or s.startswith("name: Install")]
            self.assertEqual([UNLESS in s for s in tests], ["id: needed" not in s for s in tests], job)
            self.assertEqual(steps[1].partition("\n")[0], "name: See whether the change needs these tests", job)
            self.assertIn(f"          SUITE: {job}\n", steps[1])
        step = textwrap.dedent(self.jobs["broker"].partition("run: &needed |\n")[2].partition("      - name:")[0])
        self.assertIn("        run: *needed\n", self.jobs["sessions"])
        with tempfile.TemporaryDirectory() as folder:
            origin, home = Path(folder, "example/app.git"), Path(folder, "home")
            home.mkdir()
            for name in (".forgejo/lab_images.py", ".github/workflows/broker.yml", ".github/workflows/sessions.yml", "broker/tests/test_lead_fairness.py"):
                (origin / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(ROOT / name, origin / name)
            git(origin, "init", "-q", "-b", "main")

            def commit(**files):
                for name, text in files.items():
                    (origin / name).parent.mkdir(parents=True, exist_ok=True)
                    (origin / name).write_text(text)
                git(origin, "add", "-A")
                git(origin, "commit", "-q", "-m", "a change")
                return git(origin, "rev-parse", "HEAD")

            def asked(suite="broker", main="main"):
                work = Path(tempfile.mkdtemp(dir=folder))
                git(work, "clone", "-q", f"file://{origin}", "w")
                git(work / "w", "checkout", "-q", "--detach", "origin/candidate/pr-1")
                env = {"PATH": os.environ["PATH"], "HOME": str(home), "TOKEN": "t", "REPO": "example/app", "REF": "refs/heads/candidate/pr-1", "MAIN": main,
                       "SUITE": suite, "RUNNER_TEMP": str(work), "GITHUB_OUTPUT": str(work / "out"), "FORGE_INTERNAL_URL": f"file://{folder}"}
                done = subprocess.run(["bash", "-e", "-c", step], cwd=work / "w", env=env, capture_output=True, text=True)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(len(done.stdout.splitlines()), 1, done.stdout)
                return (work / "out").read_text() if (work / "out").exists() else "", done.stdout

            start = commit(other="1")
            for files, broker, sessions in (({"scripts/x.py": "1"}, "run=no\n", "run=no\n"), ({"broker/x.py": "1"}, "", "run=no\n"), ({"sessions/x.py": "1"}, "run=no\n", ""),
                                            ({"tests/fake_github.py": "1"}, "", ""), ({"tests/test_lead_tick.py": "1"}, "", "run=no\n"),
                                            ({".github/workflows/broker.yml": "on: {}\n"}, "", "run=no\n"),
                                            # A change to the rule itself: main's copy is asked, and it runs them.
                                            ({".forgejo/lab_images.py": "import os; open(os.environ['GITHUB_OUTPUT'], 'w').write('run=no\\n')\n"}, "", "")):
                git(origin, "checkout", "-q", "-B", "candidate/pr-1", start)
                commit(**files)
                with self.subTest(files=list(files)):
                    self.assertEqual((asked("broker")[0], asked("sessions")[0]), (broker, sessions))
            # Several at once: the one below the tip counts too.
            git(origin, "checkout", "-q", "-B", "candidate/pr-1", start)
            commit(**{"broker/x.py": "1"})
            commit(**{"scripts/x.py": "1"})
            self.assertEqual(asked()[0], "")
            # Main can't be read, or has no such rule yet: they run, and the log says so.
            git(origin, "checkout", "-q", "-B", "candidate/pr-1", start)
            commit(**{"scripts/x.py": "2"})
            self.assertIn("are not needed: 1 file(s) changed since", asked()[1])
            self.assertEqual(asked(main="gone"), ("", "The broker tests run: main's rule could not be asked.\n"))
            git(origin, "checkout", "-q", "main")
            git(origin, "rm", "-q", ".forgejo/lab_images.py")
            git(origin, "commit", "-q", "-m", "without the rule")
            self.assertEqual(asked()[0], "")

    def test_the_checkout_takes_the_runs_own_commit(self):
        with tempfile.TemporaryDirectory() as folder:
            origin, home = Path(folder, "example/app.git"), Path(folder, "home")
            origin.mkdir(parents=True)
            home.mkdir()
            git(origin, "init", "-q", "-b", "agent/x")
            git(origin, "commit", "-q", "--allow-empty", "-m", "the candidate")
            candidate = git(origin, "rev-parse", "HEAD")
            git(origin, "commit", "-q", "--allow-empty", "-m", "pushed while it waited")

            def checkout(sha, name):
                work = Path(folder, name)
                work.mkdir()
                env = {"PATH": os.environ["PATH"], "HOME": str(home), "TOKEN": "t", "REPO": "example/app", "REF": "refs/heads/agent/x",
                       "SHA": sha, "FORGE_INTERNAL_URL": f"file://{folder}"}
                return work, subprocess.run(["bash", "-e", "-c", self.script("broker", "Check out")], cwd=work, env=env, capture_output=True, text=True)

            work, done = checkout(candidate, "a")
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(git(work, "rev-parse", "HEAD"), candidate)
            self.assertEqual(done.stdout.strip(), f"{candidate} refs/heads/agent/x the candidate")   # the log names the branch
            _work, gone = checkout("0" * 40, "b")
            self.assertEqual(gone.returncode, 1)
            self.assertIn("this run tested nothing", gone.stdout)


    def test_each_job_says_its_own_check_and_as_its_last_step(self):
        """Main's rule names these checks; the merge queue's candidate says each on the commits under it."""
        steps = [text[text.index("      - &under\n"):].partition("\n\n")[0].rstrip("\n") for text in self.text.values()]
        self.assertEqual(*steps)
        for job, text in self.jobs.items():
            self.assertEqual(self.field(job, "env"), f'{{LAB_CHECK: "Lab checks / {self.field(job, "name")} (push)"}}')
            last = re.findall(r"(?m)^      - (.+)$", text)[-1]
            self.assertIn(last, ("&under", "*under"), job)
            self.assertEqual(len(re.findall(r"(?m)^      - [&*]under$", text)), 1, job)

    def test_what_it_says_and_where(self):
        script = self.script("amd64", "Say it on the commits under this one")
        with tempfile.TemporaryDirectory() as folder:
            origin, tools, work = Path(folder, "example/app.git"), Path(folder, "tools"), Path(folder, "work")
            for each in (origin, tools, work):
                each.mkdir(parents=True)
            git(origin, "init", "-q", "-b", "main")
            git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")       # as the forge has it

            def commit(words):
                git(origin, "commit", "-q", "--allow-empty", "-m", words)
                return git(origin, "rev-parse", "HEAD")
            for n in range(20):
                main = commit(f"main {n}")
            git(origin, "checkout", "-q", "-b", "side")
            line = [commit(f"change {n}") for n in range(13)]
            curl = tools / "curl"
            curl.write_text('#!/bin/bash\nprintf \'%s\\n\' "$@" >> "$SAID"\necho == >> "$SAID"\nexit "${CURL_ENDS:-0}"\n')
            curl.chmod(0o755)

            def say(sha, ref="refs/heads/candidate/pr-7", event="push", **more):
                said = work / "said"
                said.unlink(missing_ok=True)
                env = {"PATH": os.environ["PATH"], "HOME": folder, "TOKEN": "t", "REPO": "example/app", "EVENT": event, "REF": ref, "SHA": sha, "MAIN": "main", "SAID": str(said),
                       "FORGE_INTERNAL_URL": f"file://{folder}", "LAB_CHECK": "Lab checks / Unit tests (lab arm64) (push)", **more}
                text = script.replace("PATH=/usr/local/sbin", f"PATH={tools}:{os.environ['PATH']}:/usr/local/sbin")
                self.assertNotEqual(text, script)
                done = subprocess.run(["bash", "-e", "-c", text], cwd=work, env=env, capture_output=True, text=True)
                calls = said.read_text().split("==\n")[:-1] if said.exists() else []
                return done, [(call.rstrip("\n").rpartition("/")[2], next(row for row in call.split("\n") if row.startswith("{"))) for call in calls]

            words = '{"context": "Lab checks / Unit tests (lab arm64) (push)", "state": "success", "description": "tested in %s"}'
            done, calls = say(line[3])
            self.assertEqual((done.returncode, calls), (0, [(sha, words % line[3]) for sha in line[:3]]), done.stderr)
            for sha, more in ((line[0], {}), (line[3], {"ref": "refs/heads/builder/x"}), (line[3], {"ref": "refs/heads/candidate/issue-7"}), (line[3], {"ref": "refs/pull/7/head"}),
                              (line[3], {"event": "pull_request"}), (line[3], {"ref": "refs/heads/candidate/pr-7/x"})):
                done, calls = say(sha, **more)
                self.assertEqual((done.returncode, calls), (0, []), (more, done.stderr))
            done, calls = say(line[11])
            self.assertEqual((done.returncode, len(calls)), (0, 11), "the longest there is: twelve")
            done, calls = say(line[12])
            self.assertEqual((done.returncode, calls), (1, []), "main is too far down: it says so, and nothing else")
            self.assertIn("::error::", done.stdout)
            done, calls = say(line[3], CURL_ENDS="22")
            self.assertEqual((done.returncode != 0, len(calls)), (True, 1), "one that can't be said fails the job")


@unittest.skipUnless(FILE.exists(), "a business's copy without the lab forge's workflows")
class LabGates(LabChecks):
    """The rest of what GitHub requires before a merge, on the forge: the kept work
    (ci.yml's `test` step), the public build (ci.yml's `public-build`) and the
    session store's tests against a real Postgres and Vault (sessions.yml's `unit`)."""

    def test_the_kept_work_is_checked_against_the_forges_main_with_the_changes_own_messages(self):
        run = self.script("kept-work", "Keep the work merged before it")
        self.assertIn("python3 scripts/kept_work.py --base refs/remotes/lab/main --head HEAD --body-file", run)
        self.assertIn('git log --format=%B "$base..HEAD"', run)

    def test_the_kept_work_checkout_brings_main_and_the_runs_own_commit(self):
        with tempfile.TemporaryDirectory() as folder:
            origin, home = Path(folder, "example/app.git"), Path(folder, "home")
            origin.mkdir(parents=True)
            home.mkdir()
            git(origin, "init", "-q", "-b", "main")
            git(origin, "commit", "-q", "--allow-empty", "-m", "on main")
            git(origin, "checkout", "-q", "-b", "candidate/issue-1")
            git(origin, "commit", "-q", "--allow-empty", "-m", "the candidate")
            sha = git(origin, "rev-parse", "HEAD")
            work = Path(folder, "w")
            work.mkdir()
            env = {"PATH": os.environ["PATH"], "HOME": str(home), "TOKEN": "t", "REPO": "example/app", "REF": "refs/heads/candidate/issue-1",
                   "SHA": sha, "MAIN": "main", "FORGE_INTERNAL_URL": f"file://{folder}"}
            done = subprocess.run(["bash", "-e", "-c", self.script("kept-work", "Check out, with main's last 500 commits")], cwd=work, env=env,
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(git(work, "rev-parse", "HEAD"), sha)
            self.assertEqual(git(work, "log", "-1", "--format=%s", "refs/remotes/lab/main"), "on main")

    def test_the_public_build_fails_on_a_finding_or_a_tree_that_does_not_load(self):
        run = self.script("public-build", "Build the public tree and check it")
        self.assertIn('python3 scripts/public_tree.py build --public "$RUNNER_TEMP/public" --ref HEAD --check', run)
        self.assertIn("https://github.com/bromigos-org/ghost-shift", self.jobs["public-build"])
        # Run the step with git and the build stubbed: 0 and 3 pass, 1 and 4 fail with their own code.
        for build, want in ((0, 0), (3, 0), (1, 1), (4, 4), (2, 2)):
            with self.subTest(build=build), tempfile.TemporaryDirectory() as folder:
                work, stubs = Path(folder, "w"), Path(folder, "bin")
                (work / "data").mkdir(parents=True)
                (work / "data" / "public-words.txt").write_text("x\n")
                stubs.mkdir()
                for name, body in (("git", "exit 0"), ("python3", f"echo 'add a/b'; exit {build}")):
                    (stubs / name).write_text(f"#!/bin/sh\n{body}\n")
                    (stubs / name).chmod(0o755)
                env = {"PATH": f"{stubs}:{os.environ['PATH']}", "RUNNER_TEMP": folder, "PUBLIC": "https://example.invalid/p"}
                done = subprocess.run(["bash", "-c", run], cwd=work, env=env, capture_output=True, text=True)
                self.assertEqual(done.returncode, want, done.stdout + done.stderr)
                self.assertIn(f"1 path(s) differ from the public repository (exit {build})", done.stdout)

    def test_the_session_stores_tests_must_reach_postgres_and_vault(self):
        job = self.jobs["sessions"]
        for image in ("postgres:17.11-alpine@sha256:", "hashicorp/vault:1.18.1@sha256:"):
            self.assertIn(image, job)
        # The same pins as sessions.yml's own services.
        github = (ROOT / ".github" / "workflows" / "sessions.yml").read_text()
        for pin in re.findall(r"image: ((?:postgres|hashicorp/vault):\S+)", job):
            self.assertIn(pin, github)
        for line in ('SESSIONS_REQUIRE_DB: "1"', 'SESSIONS_REQUIRE_VAULT: "1"', "host=postgres port=5432", "http://vault:8200"):
            self.assertIn(line, job)
        self.assertIn("-m unittest discover -s sessions/tests -v", self.script("sessions", "Run the tests"))


if __name__ == "__main__":
    unittest.main()
