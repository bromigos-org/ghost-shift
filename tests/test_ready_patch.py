"""A ghost hands a person the part of a change it may not make, as a ready
patch (control#1241, ticket 1263; agentlib/readypatch.py; docs/how-it-works.md,
"A ready patch for a part a ghost may not change").

The run writes `ready-patch.md`; the trusted jobs check it (a path the run
may not change, a well-formed diff of that one file, no credential shapes,
nothing hidden, within the limits) and post it on the issue and in the
Reviews ledger; the tick puts it on the builder's hand-off item in fixed
sections. Nothing applies it."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest

import fake_github as fx
from fake_github import ACTIONS_BOT, FakeGitHub

from agentlib import config, controlpaths, planner, readypatch, trackeritems

CONTROL = "agents"
TRACKER_BUSINESS = fx.BUSINESS + """
tickets:
  plane:
    workspace: acme
    file_project: OPS
    projects:
      OPS:
        default_repo: ""
"""
CLOSED = "scripts/agentlib/controlpaths.py"
WORKFLOW = ".github/workflows/ci.yml"
DIFF = (f"--- a/{CLOSED}\n+++ b/{CLOSED}\n@@ -1,3 +1,4 @@\n one\n+two\n three\n four\n")


def section(path=CLOSED, diff=DIFF, why="The new module must be on the closed list.", tests="tests/test_control_paths.py", fence="```"):
    return f"## Ready patch for {path}\n\nWhy: {why}\nTests: {tests}\n\n{fence}diff\n{diff}{fence}\n"


def checked(text, repo=CONTROL, **kwargs):
    return readypatch.checked(text, repo, CONTROL, **kwargs)


class TheFile(unittest.TestCase):
    def test_a_closed_file_is_handed_over_with_why_and_tests(self):
        (patch,), problems = checked("The rest is in the pull request.\n\n" + section())
        self.assertEqual(problems, [])
        self.assertEqual((patch["path"], patch["diff"], patch["lines"]), (CLOSED, DIFF, 7))
        self.assertIn("a closed engine file", patch["protected"])
        self.assertEqual(patch["why"], "The new module must be on the closed list.")
        self.assertEqual(patch["tests"], "tests/test_control_paths.py")

    def test_what_may_be_handed_over(self):
        self.assertIn("workflow", readypatch.guarded(WORKFLOW, "app", CONTROL))
        self.assertIn("instructs", readypatch.guarded("AGENTS.md", "app", CONTROL))
        self.assertIn("gated", readypatch.guarded("scripts/work.py", CONTROL, CONTROL))
        self.assertIn("existing test", readypatch.guarded("tests/test_parser.py", "app", CONTROL))
        self.assertEqual(readypatch.guarded("scripts/work.py", "app", CONTROL), "", "gated only in the control repository")
        self.assertEqual(readypatch.guarded("src/parser.py", "app", CONTROL), "")

    def test_a_file_the_run_may_change_is_committed_not_handed_over(self):
        diff = DIFF.replace(CLOSED, "src/parser.py")
        patches, problems = checked(section(path="src/parser.py", diff=diff), repo="app")
        self.assertEqual(patches, [])
        self.assertIn("commit it with the rest", problems[0])

    def test_a_patch_that_is_not_one_diff_of_its_own_file_is_refused(self):
        cases = {
            "another file": DIFF.replace(f"+++ b/{CLOSED}", "+++ b/scripts/agentlib/other.py"),
            "counts": DIFF.replace("@@ -1,3 +1,4 @@", "@@ -1,5 +1,4 @@"),
            "two files": DIFF + f"--- a/{WORKFLOW}\n+++ b/{WORKFLOW}\n@@ -1 +1 @@\n-a\n+b\n",
            "no hunk": f"--- a/{CLOSED}\n+++ b/{CLOSED}\n",
            "prose": "Change line two to say two.\n",
            "binary": f"diff --git a/{CLOSED} b/{CLOSED}\nGIT binary patch\nliteral 3\n",
            "symlink": f"diff --git a/{CLOSED} b/{CLOSED}\nnew file mode 120000\n--- /dev/null\n+++ b/{CLOSED}\n@@ -0,0 +1 @@\n+x\n",
        }
        for name, diff in cases.items():
            with self.subTest(name):
                patches, problems = checked(section(diff=diff))
                self.assertEqual(patches, [])
                self.assertEqual(len(problems), 1, problems)

    def test_a_new_file_and_a_blank_context_line_are_well_formed(self):
        new = f"--- /dev/null\n+++ b/{CLOSED}\n@@ -0,0 +1,2 @@\n+one\n+two\n"
        self.assertEqual(len(checked(section(diff=new))[0]), 1)
        blank = f"--- a/{CLOSED}\n+++ b/{CLOSED}\n@@ -1,3 +1,4 @@\n one\n\n+two\n three\n"
        self.assertEqual(len(checked(section(diff=blank))[0]), 1, "an empty line in a hunk is context, as git reads it")
        trailing = DIFF + "\n\n"
        (patch,), _ = checked(section(diff=trailing))
        self.assertEqual(patch["diff"], DIFF, "blank lines after the last hunk are taken off")

    def test_why_and_tests_are_required(self):
        for over in ({"why": ""}, {"tests": ""}):
            with self.subTest(over):
                patches, problems = checked(section(**over))
                self.assertEqual(patches, [])
                self.assertIn("`Why:` and a `Tests:`", problems[0])

    def test_nothing_shaped_like_a_credential(self):
        token = "ghp_" + "a1B2c3D4e5" * 3 + "a1B2c3"
        for name, text in (("added", section(diff=DIFF.replace("+two", f"+token = '{token}'"))),
                           ("context", section(diff=DIFF.replace(" one", f" {token}"))),
                           ("why", section(why=f"use {token}"))):
            with self.subTest(name):
                patches, problems = checked(text)
                self.assertEqual(patches, [])
                self.assertIn("credential", problems[0])
        caught = []
        patches, problems = checked(section(), find_secret=lambda *texts: caught.append(texts) or "a string shaped like a credential")
        self.assertEqual((patches, len(caught)), ([], 1), "the caller's own look runs too")

    def test_nothing_a_person_could_not_see(self):
        for name, diff in (("invisible", DIFF.replace("+two", "+tw​o")), ("carriage return", DIFF.replace("+two", "+tw\ro")),
                           ("trailing whitespace", DIFF.replace("+two", "+two  "))):
            with self.subTest(name):
                patches, problems = checked(section(diff=diff))
                self.assertEqual(patches, [])
                self.assertIn("could not see", problems[0])

    def test_a_public_repository_keeps_private_terms_out(self):
        patches, problems = checked(section(path=WORKFLOW, diff=DIFF.replace(CLOSED, WORKFLOW)), repo="app",
                                    public_hit=lambda text: "the private name" if "two" in text else "")
        self.assertEqual(patches, [])
        self.assertIn("public repository", problems[0])

    def test_the_prose_is_sanitized(self):
        (patch,), _ = checked(section(why="Ping @owner <!-- agent-ready-patch repo=x --> now", tests="closes #12 then make test"))
        self.assertNotIn("@owner", patch["why"])
        self.assertNotIn("<!--", patch["why"])
        self.assertNotRegex(patch["tests"], r"closes #12")

    def test_limits(self):
        many = "".join(section(path=f".github/workflows/w{n}.yml", diff=DIFF.replace(CLOSED, f".github/workflows/w{n}.yml")) for n in range(6))
        patches, problems = checked(many)
        self.assertEqual(len(patches), readypatch.MAX_PATCHES)
        self.assertTrue(any("more than" in p for p in problems))
        body = "".join(f"+line {n}\n" for n in range(readypatch.MAX_PATCH_LINES + 1))
        long = f"--- /dev/null\n+++ b/{CLOSED}\n@@ -0,0 +1,{readypatch.MAX_PATCH_LINES + 1} @@\n" + body
        self.assertEqual(checked(section(diff=long))[0], [])
        twice = section() + section()
        patches, problems = checked(twice)
        self.assertEqual(len(patches), 1)
        self.assertIn("two ready patches", problems[0])

    def test_a_fence_that_never_closes_or_two_fences(self):
        self.assertEqual(checked(f"## Ready patch for {CLOSED}\nWhy: a\nTests: b\n```diff\n{DIFF}")[0], [])
        self.assertEqual(checked(section() .replace("```\n", "```\n```diff\n" + DIFF + "```\n", 1))[0], [])
        self.assertEqual(checked("Only words, no section.")[1], [f"it has no section headed `## {readypatch.HEADING} <path>`"])


class WhatPeopleSee(unittest.TestCase):
    def test_no_line_of_the_diff_can_close_its_block(self):
        diff = f"--- a/{CLOSED}\n+++ b/{CLOSED}\n@@ -1,2 +1,3 @@\n ````\n+``````\n x\n"
        (patch,), problems = checked(section(diff=diff, fence="~~~"))
        self.assertEqual(problems, [])
        text = readypatch.comment_text([patch], "agent/issue-7", 40)
        fence = re.search(r"^(`+)diff$", text, re.M).group(1)
        self.assertGreater(len(fence), 6)
        self.assertIn(f"### Ready patch for `{CLOSED}`", text)
        self.assertIn("agent-gated-path", text)
        self.assertIn("never applies it", text)

    def test_the_posted_patch_applies_with_git(self):
        if not shutil.which("git") or not shutil.which("diff"):
            self.skipTest("git and diff are needed")
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            path = os.path.join(repo, *CLOSED.split("/"))
            os.makedirs(os.path.dirname(path))
            with open(path, "w") as handle:
                handle.write("one\nthree\nfour\n\nfive\n")
            git = ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
            subprocess.run(["git", "init", "-q", repo], check=True)
            subprocess.run(git + ["add", "."], check=True)
            subprocess.run(git + ["commit", "-qm", "base"], check=True)
            copy = os.path.join(tmp, "ready-copy")
            with open(copy, "w") as handle:
                handle.write("one\ntwo\nthree\nfour\n\nfive\nsix\n")
            made = subprocess.run(["diff", "-u", "--label", f"a/{CLOSED}", "--label", f"b/{CLOSED}", path, copy], capture_output=True, text=True)
            (patch,), problems = checked(section(diff=made.stdout))
            self.assertEqual(problems, [])
            text = readypatch.comment_text([patch], "agent/issue-7", 0)
            block = re.search(r"^(`{3,})diff\n(.*?)\n\1$", text, re.M | re.S).group(2) + "\n"
            with open(os.path.join(tmp, "ready.patch"), "w") as handle:
                handle.write(block)
            applied = subprocess.run(git + ["apply", os.path.join(tmp, "ready.patch")], capture_output=True, text=True)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            with open(path) as handle:
                self.assertEqual(handle.read(), "one\ntwo\nthree\nfour\n\nfive\nsix\n")

    def test_the_receipt_and_the_gate_name_it_never_the_diff(self):
        (patch,), _ = checked(section())
        self.assertIn(f"`{CLOSED}` (7 lines)", readypatch.receipt_part([patch]))
        self.assertNotIn("+two", readypatch.receipt_part([patch]))
        self.assertIn(f"`{CLOSED}`", readypatch.reviewer_fact([patch]))


class TheLedgerLine(unittest.TestCase):
    def line(self, patches=None, user=ACTIONS_BOT, at=None, **over):
        patches = patches if patches is not None else checked(section())[0]
        args = dict(repo=CONTROL, issue=1241, pr=1300, run=fx.work_run(CONTROL, 1241), title="A ghost hands a person a patch", comment=55,
                    branch="agent/issue-1241", patches=patches)
        args.update(over)
        return fx.comment(readypatch.request_comment(**args), user=user, at=at or fx.ago(minutes=20))

    def test_it_round_trips_and_nothing_in_it_ends_the_comment(self):
        diff = DIFF.replace("+two", "+two --> <!-- x --> `@bob`")
        (patch,), problems = checked(section(diff=diff))
        self.assertEqual(problems, [])
        line = self.line([patch])
        self.assertEqual(line["body"].count("-->"), 1)
        self.assertNotIn("@bob", line["body"])
        (entry,) = readypatch.entries([line, self.line(user="mallory")], ACTIONS_BOT, CONTROL)
        self.assertEqual((entry["repo"], entry["issue"], entry["pr"], entry["comment"], entry["branch"]), (CONTROL, 1241, 1300, 55, "agent/issue-1241"))
        self.assertEqual(entry["patches"][0]["diff"], diff)

    def test_a_line_out_of_shape_counts_for_nothing(self):
        line = self.line()
        token = "ghp_" + "a1B2c3D4e5" * 3 + "a1B2c3"
        tampered = dict(line, body=line["body"].replace("+two", f"+{token}"))
        self.assertEqual(readypatch.entries([tampered], ACTIONS_BOT, CONTROL), [])
        opened = dict(line, body=line["body"].replace(CLOSED, "src/open.py"))
        self.assertEqual(readypatch.entries([opened], ACTIONS_BOT, CONTROL), [], "a path a run may change is never a ready patch")
        with self.assertRaises(ValueError):
            readypatch.request_comment(CONTROL, 1, 0, 1, "", 0, "", [])

    def test_the_builders_item_has_the_fixed_sections(self):
        (entry,) = readypatch.entries([self.line()], ACTIONS_BOT, CONTROL)
        text = readypatch.item_text(entry, "acme", 4000)
        for needed in (f"Ready patch for {CLOSED}", "Protected: a closed engine file", "Why: The new module", "Tests it expects: tests/test_control_paths.py",
                       DIFF.rstrip("\n"), "agent/issue-1241", f"{CONTROL}#1300", "https://github.com/acme/agents/issues/1241#issuecomment-55",
                       "land this part, then the work continues"):
            self.assertIn(needed, text)
        room = len(text) - 10
        short = readypatch.item_text(entry, "acme", room)
        self.assertNotIn("+two", short)
        self.assertIn("too long for this item", short)
        self.assertLessEqual(len(short), room)


class TheTick(unittest.TestCase):
    """The planner puts the patch on the builder's hand-off item."""

    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo(fx.CONTROL)
        self.gh.trees = {"app": ["src/parser.py", WORKFLOW]}
        self.cfg = config.parse(TRACKER_BUSINESS)
        self.patch = checked(section(path=WORKFLOW, diff=DIFF.replace(CLOSED, WORKFLOW)), repo="app")[0]
        self.assertEqual(len(self.patch), 1)

    def ready_line(self, issue=7, pr=40, at=None, run=None):
        run = fx.work_run("app", issue) if run is None else run
        return fx.comment(readypatch.request_comment("app", issue, pr, run, "Run the lint step", 91, f"agent/issue-{issue}", self.patch),
                          user=ACTIONS_BOT, at=at or fx.ago(minutes=20))

    def plan(self, reviews=(), tracker=()):
        self.gh.state_issue("Reviews", 4, list(reviews))
        if tracker:
            self.gh.state_issue("Tracker", 8, list(tracker))
        return planner.build_plan(self.cfg, self.gh, fx.NOW, 2, ())

    def filed(self, p):
        return [a["item"] for a in p["actions"] if a["type"] == "file_tracker_item"]

    def test_a_run_that_published_the_rest_gets_a_builders_item_with_the_patch(self):
        self.gh.add_issue("app", 7, labels=())
        p = self.plan([self.ready_line()])
        (item,) = self.filed(p)
        self.assertEqual(item["key"], "builder/app/7")
        self.assertEqual(item["labels"], ["for:coordinator", "repo:app"])
        self.assertIn(f"Ready patch for {WORKFLOW}", item["text"])
        self.assertIn("+two", item["text"])
        self.assertIn("pull request app#40", item["text"])
        self.assertEqual([a for a in p["actions"] if a["type"] == "for_builder"], [], "its pull request carries the rest: the ticket stays where it is")

    def test_a_line_no_work_run_of_that_ticket_wrote_counts_for_nothing(self):
        for run in (fx.TICK_RUN, fx.work_run("app", 8), 99_999_999):
            with self.subTest(run=run):
                self.assertEqual(self.filed(self.plan([self.ready_line(run=run)])), [])
        old = self.ready_line(at=fx.ago(days=planner.READY_PATCH_DAYS + 1))
        self.assertEqual(self.filed(self.plan([old])), [])

    def test_an_item_filed_before_the_patch_gets_it_as_a_comment_once(self):
        made = trackeritems.item("builder/app/7", "OPS", "Builder: Run the lint step", "app#7 needs .github/workflows/ci.yml changed.",
                                 ["for:coordinator", "repo:app"])
        tracked = fx.comment(trackeritems.comment("plane", "coordinator:builder", fx.TICK_RUN, made, "n"), user=ACTIONS_BOT, at=fx.ago(hours=3))
        p = self.plan([self.ready_line()], [tracked])
        self.assertEqual(self.filed(p), [], "never a second item")
        (update,) = [u for u in p["plane_updates"] if u["key"].startswith("readypatch/")]
        self.assertEqual(update["item"], "key:builder/app/7")
        self.assertIn(f"Ready patch for {WORKFLOW}", update["text"])
        self.assertLessEqual(len(update["text"]), 4000)
        # Filed after the patch was written: the patch is in its text already.
        later = fx.comment(trackeritems.comment("plane", "coordinator:builder", fx.TICK_RUN, made, "n"), user=ACTIONS_BOT, at=fx.ago(minutes=5))
        p = self.plan([self.ready_line()], [later])
        self.assertEqual([u for u in p["plane_updates"] if u["key"].startswith("readypatch/")], [])

    def test_a_ticket_sent_to_a_builder_carries_the_patch_in_its_item(self):
        """The run stopped for that part alone (blocked, naming the file):
        the ticket goes to a builder as before, and its item has the patch."""
        self.gh.add_issue("app", 12)
        self.gh.items["app"][-1].update(title="Run the lint step", body="Run the lint step on every pull request.")
        self.gh.items["app"][-1]["labels"].append({"name": "agent-blocked"})
        from agentlib import unstick
        self.gh.comment_map[("app", 12)] = [fx.comment(
            unstick.BLOCKED_WORDS + ", and why:\n\n> It needs .github/workflows/ci.yml changed.\n\nagent-may-edit: .github/workflows/ci.yml",
            user=fx.BOT, at=fx.ago(hours=1))]
        import test_unstick as tu
        policy = tu.pol()
        self.gh.state_issue("Reviews", 4, [self.ready_line(issue=12, pr=0)])
        p = planner.build_plan(self.cfg, self.gh, fx.NOW, 2, (), ghost_policy={"policy": policy, "autostart": True},
                               lead={"requests": [], "policy": policy, "autostart": True})
        (builder,) = [a for a in p["actions"] if a["type"] == "for_builder"]
        self.assertEqual(builder["number"], 12)
        (item,) = self.filed(p)
        self.assertEqual(item["key"], "builder/app/12")
        self.assertIn(f"Ready patch for {WORKFLOW}", item["text"])
        self.assertIn("Land it on the default branch", item["text"])
        self.assertLessEqual(len(item["text"]), trackeritems.MAX_TEXT_CHARS)


class Wiring(unittest.TestCase):
    def test_the_run_keeps_the_file_and_ghosts_never_change_the_checks(self):
        import work
        self.assertEqual(work.OUT_FILES[readypatch.FILE], readypatch.MAX_FILE_BYTES)
        self.assertIn(readypatch.FILE, work.ROUND_CARRY)
        self.assertTrue(controlpaths.control_closed("scripts/agentlib/readypatch.py"))

    def test_every_writer_is_told_how(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("work-new.md", "work-new.gpt.md", "work-fix.md"):
            with open(os.path.join(root, "prompts", name)) as handle:
                text = handle.read()
            with self.subTest(name):
                self.assertIn("`OUT/ready-patch.md`", text)
                self.assertIn("## Ready patch for <path>", text)
                self.assertIn("never change", text)


if __name__ == "__main__":
    unittest.main()
