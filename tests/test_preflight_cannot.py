"""Before a start: can it pass as written? (agentlib/preflight.py
`cannot_pass`, planner `preflight_cannot` and `base_red_hold`;
docs/how-it-works.md, "Cannot pass as written").

In the week to 9 Dec 2026, 238 of 655 runs that ended without a pull request
ended with the ghost saying the ticket cannot be done honestly as asked: a
file that is not there, another repository's command, a check that runs a
venv under /tmp. Those are held before a start and go to the lead to narrow
or close, never to a writer."""

import unittest

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import held, planner, preflight, unstick

TREE = ["src/parser.py", "tests/test_parser.py", "README.md", "pyproject.toml"]


def plan(gh, cfg=None):
    return planner.build_plan(cfg or fx.cfg(), gh, NOW, 2)


def actions(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


def waits(p, number):
    return [w for w in p["waiting"] if w.get("number") == number]


class TheChecks(unittest.TestCase):
    def exists(self, path):
        return path in TREE

    def test_a_ticket_whose_every_named_file_is_absent_is_caught(self):
        found = preflight.missing("Fix the crash in src/old_parser.py when the line is empty.", self.exists)
        self.assertEqual([f["path"] for f in found], ["src/old_parser.py"])
        self.assertIn("not on the default branch", found[0]["why"])

    def test_a_file_it_asks_to_make_is_new_not_missing(self):
        for text in ("Add src/lexer.py with a tokenizer.", "Create tests/test_lexer.py for the empty line.",
                     "Move the helpers into src/util/text.py.", "Rename src/parser.py to src/reader.py."):
            self.assertEqual(preflight.missing(text, self.exists), [], text)

    def test_any_named_file_that_exists_means_it_is_about_this_repository(self):
        self.assertEqual(preflight.missing("src/parser.py calls src/gone.py; fix the call.", self.exists), [])

    def test_an_unread_file_list_holds_nothing(self):
        self.assertEqual(preflight.missing("Fix src/old_parser.py.", lambda path: None), [])

    def test_addresses_and_stack_trace_paths_are_not_files_of_ours(self):
        self.assertEqual(preflight.missing("See docs.python.org/3/library/re.html and lib/site-packages/foo/bar.py.", self.exists), [])

    def test_a_path_shaped_like_another_repository_says_so(self):
        (found,) = preflight.missing("Fix lab-infra/helm/broker/values.yaml.", self.exists, others=("lab-infra",))
        self.assertIn("lab-infra, another repository", found["why"])

    def test_the_repository_line(self):
        self.assertEqual(preflight.wrong_repository("Repository: app", "app", ["app", "lab-infra"]), "")
        self.assertEqual(preflight.wrong_repository("Repository: example-org/app", "app", ["app"], "example-org"), "")
        self.assertIn("another repository", preflight.wrong_repository("Repository: `lab-infra`", "app", ["app", "lab-infra"]))
        self.assertIn("not a repository ghosts may work in", preflight.wrong_repository("Repository: secrets", "app", ["app"]))
        self.assertEqual(preflight.wrong_repository("The Repository: line is parsed by groom.", "app", ["app"]), "", "a line of its own only")

    def test_check_commands_are_read_from_the_done_when(self):
        text = "Fix the parser.\n\nDone when: `/tmp/venv/bin/python -m pytest tests` passes and `cargo test -p core` is green."
        self.assertEqual(preflight.check_commands(text), ["/tmp/venv/bin/python -m pytest tests", "cargo test -p core"])
        self.assertEqual(preflight.check_commands("Done when: `src/parser.py` reads an empty line."), [], "a path is not a command")

    def test_what_the_runner_cannot_run(self):
        self.assertIn("one machine only", preflight.unrunnable("/tmp/venv/bin/python -m pytest", TREE))
        self.assertIn("one machine only", preflight.unrunnable("cd ~/src/app && make test", TREE))
        self.assertIn("no Cargo.toml", preflight.unrunnable("cargo test -p core", TREE))
        self.assertIn("no pubspec.yaml", preflight.unrunnable("FLUTTER=1 flutter test", TREE))
        self.assertEqual(preflight.unrunnable("cargo test", TREE + ["crates/core/Cargo.toml"]), "", "the toolchain is this repository's")
        self.assertEqual(preflight.unrunnable("python3 -m unittest discover -s tests", TREE), "")
        self.assertEqual(preflight.unrunnable("mystery-tool --check", TREE), "", "an unknown program has the benefit of the doubt")

    def test_a_check_holds_only_when_none_can_run(self):
        both = "Done when: `cargo test` passes and `python3 -m unittest discover -s tests` passes."
        self.assertEqual([f for f in preflight.cannot_pass(both, "app", self.exists, TREE) if f["kind"] == "check"], [])
        alone = "Done when: `cargo test` passes."
        self.assertEqual([f["kind"] for f in preflight.cannot_pass(alone, "app", self.exists, TREE)], ["check"])

    def test_a_ticket_about_the_red_branch_is_its_fix(self):
        self.assertTrue(preflight.about_red("The lint check fails on main.", ["lint"]))
        self.assertTrue(preflight.about_red("Make CI green again.", ["tests"]))
        self.assertFalse(preflight.about_red("Add a dark theme to the settings page.", ["tests"]))

    def test_the_lead_may_only_narrow_or_close_it(self):
        self.assertIn("cannot_pass", unstick.CLASSES)
        self.assertEqual(unstick.allowed(0, True, "cannot_pass"), ("narrow", "drop"))
        self.assertEqual(held.who_of(held.classify(preflight.CANNOT_KIND, "")), "vector")
        self.assertEqual(held.who_of(held.classify(preflight.BASE_KIND, "")), "system")


class Planned(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.trees = {"app": TREE}

    def issue(self, number, body, title="Fix the parser", labels=("agent-ready",)):
        self.gh.add_issue("app", number, labels=labels)
        item = self.gh.items["app"][-1]
        item.update(title=title, body=body)
        return item

    def test_a_ticket_aimed_at_a_missing_file_is_not_started(self):
        self.issue(7, "The parser drops a line.\n\nFix the empty-line case in src/old_parser.py.")
        p = plan(self.gh)
        self.assertEqual(actions(p, "work"), [], "no run is spent")
        (wait,) = waits(p, 7)
        self.assertEqual(wait["kind"], preflight.CANNOT_KIND)
        self.assertIn("src/old_parser.py", wait["why"])
        (note,) = actions(p, "note")
        self.assertIn("as written, a ghost could not pass it", note["comment"])
        self.assertIn(preflight.OVERRIDE, note["comment"])
        # Said once.
        self.gh.comment_map[("app", 7)] = [fx.comment(note["comment"], user=fx.BOT)]
        self.assertEqual(actions(plan(self.gh), "note"), [])

    def test_a_check_only_the_writers_machine_has_is_not_started(self):
        self.issue(7, "Fix the parser.\n\nDone when: `/tmp/agent-venv/bin/python -m pytest tests/test_parser.py` passes.")
        p = plan(self.gh)
        self.assertEqual(actions(p, "work"), [])
        self.assertEqual(waits(p, 7)[0]["kind"], preflight.CANNOT_KIND)

    def test_a_ticket_that_can_pass_starts(self):
        self.issue(7, "Fix the empty-line case in src/parser.py.\n\nDone when: `python3 -m unittest discover -s tests` passes.")
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [7])

    def test_with_no_file_list_nothing_is_held(self):
        self.gh.trees = {}
        self.issue(7, "Fix the empty-line case in src/old_parser.py.")
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [7])

    def test_a_person_clears_a_wrong_hold_with_one_line(self):
        self.issue(7, "Fix the empty-line case in src/old_parser.py.")
        self.gh.comment_map[("app", 7)] = [fx.comment(preflight.OVERRIDE, user=fx.OWNER, at=fx.ago(minutes=1))]
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [7])

    def test_a_red_default_branch_holds_a_first_start_until_green(self):
        self.gh.checks[("app", "main")] = [fx.check("tests", conclusion="failure")]
        self.issue(7, "Fix the empty-line case in src/parser.py.")
        p = plan(self.gh)
        self.assertEqual(actions(p, "work"), [])
        (wait,) = waits(p, 7)
        self.assertEqual(wait["kind"], preflight.BASE_KIND)
        self.assertIn("tests", wait["why"])
        self.gh.checks[("app", "main")] = [fx.check("tests")]
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [7])

    def test_a_ticket_about_the_red_branch_starts_on_it(self):
        self.gh.checks[("app", "main")] = [fx.check("tests", conclusion="failure")]
        self.issue(7, "The tests check fails on main: fix the parser test in src/parser.py.", title="Make main green")
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [7])


if __name__ == "__main__":
    unittest.main()
