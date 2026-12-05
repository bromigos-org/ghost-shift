"""Before a start: are the rules certain to refuse this? (agentlib/preflight.py;
docs/how-it-works.md, "Before a start: the rules' pre-flight"). On 1 Dec 2026
our own checks were the largest stopper per ticket: 25 of 56 unmerged
Bromigos tickets, each refused only after a model had run, often several
times. The eight colour themes (bromigOS#310 to #319) all stopped on one test
that counts the shipped worlds; the replay below costs one run, not eight."""

import unittest

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import planner, preflight

CONTROL = fx.CONTROL
THEME_BLOCK = ("The agent says this cannot be done honestly as asked, and why:\n\n> # Blocked: a twelfth theme fails a test this run may "
               "not edit\n>\n> Any new folder under `themes/` with a `colors.toml` fails one existing test:\n>\n> - "
               "`desktop/tests/test_ghostui.py:59`, in `TokensTest.test_every_world_reads`.\n>\n> CI runs it: "
               "`.github/workflows/desktop-tests.yml:39` runs the tests in `desktop/`.\n>\n> ## What a person must decide\n>\n> "
               "Add this line to the issue:\n>\n>     agent-may-edit: desktop/tests/test_ghostui.py\n>\n> Other tests list the themes by "
               "name (`tests/test_parser.py:41`). They don't fail with a new theme.")
TREE = ["desktop/tests/test_ghostui.py", "tests/test_parser.py", "src/parser.py", "AGENTS.md", "pytest.ini", ".github/workflows/ci.yml"]


def plan(gh, cfg=None):
    return planner.build_plan(cfg or fx.cfg(), gh, NOW, 2)


def actions(p, kind):
    return [a for a in p["actions"] if a["type"] == kind]


def waits(p, number):
    return [w for w in p["waiting"] if w.get("number") == number]


class TheRules(unittest.TestCase):
    def test_what_is_protected_and_whether_a_line_opens_it(self):
        cases = {
            ".github/workflows/ci.yml": False, "tests/test_parser.py": True, "pytest.ini": True, "AGENTS.md": True,
        }
        for path, openable in cases.items():
            why, can = preflight.guarded(path, "app", CONTROL)
            self.assertTrue(why, path)
            self.assertEqual(can, openable, path)
        self.assertEqual(preflight.guarded("src/parser.py", "app", CONTROL), ("", False))
        self.assertEqual(preflight.guarded("broker/broker.py", CONTROL, CONTROL)[1], False, "closed: no line opens it")
        self.assertEqual(preflight.guarded("scripts/agentlib/planner.py", CONTROL, CONTROL)[1], True, "gated: the ticket's line opens it")
        self.assertEqual(preflight.guarded("scripts/agentlib/planner.py", "app", CONTROL), ("", False), "only in the control repository")

    def test_a_named_file_that_does_not_exist_yet_is_new_and_free(self):
        exists = lambda path: path in TREE  # noqa: E731
        text = "Extend tests/test_parser.py and add tests/test_new.py for the empty file."
        self.assertEqual([b["path"] for b in preflight.named(text, "app", CONTROL, exists)], ["tests/test_parser.py"])
        self.assertEqual(preflight.named(text, "app", CONTROL, exists, opened=("tests/test_parser.py",)), [], "a counted line opens it")

    def test_the_work_runs_refusals_name_their_files(self):
        reasons = ["it changes an existing test file (new test files are fine): desktop/tests/test_ghostui.py. That is read-only unless the issue has "
                   "a line `agent-may-edit: <that path>`",
                   "it changes workflow files (.github/workflows/ci.yml), which agents may not touch",
                   "it changes broker/broker.py, which decides what a ghost may do or reach (`broker/**`): closed to ghosts",
                   "it changes scripts/agentlib/planner.py (`scripts/agentlib/planner.py`), code that decides what a ghost may do, which a run may "
                   "change only when its ticket names it"]
        self.assertEqual(preflight.refused_paths(reasons), ["desktop/tests/test_ghostui.py", ".github/workflows/ci.yml", "broker/broker.py",
                                                            "scripts/agentlib/planner.py"])

    def test_tickets_of_one_kind_share_a_shape(self):
        shapes = {preflight.shape(f"Add a {name} colour theme to bromigOS") for name in
                  ("Catppuccin", "Gruvbox", "Nord", "Tokyo Night", "Rosé Pine", "Everforest", "Kanagawa", "Dracula")}
        self.assertEqual(shapes, {"add a * colour theme to bromigos"})
        self.assertNotEqual(preflight.shape("Recolour foot from the active world"), preflight.shape("Add a Nord colour theme to bromigOS"))
        self.assertTrue(preflight.is_stop(THEME_BLOCK))
        self.assertFalse(preflight.is_stop("Agent run (new work) for #7: started …, result: pull request #9"))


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

    def test_a_ticket_that_names_a_protected_file_is_not_started(self):
        # Test configuration needs a line; a test file a trusted body names by path is opened by naming it.
        self.issue(7, "The parser drops a line.\n\nRaise the timeout in pytest.ini.")
        p = plan(self.gh)
        self.assertEqual(actions(p, "work"), [], "no run is spent")
        (wait,) = waits(p, 7)
        self.assertEqual(wait["kind"], preflight.WAIT_KIND)
        self.assertIn("pytest.ini", wait["why"])
        (note,) = actions(p, "note")
        self.assertIn("Two ways on", note["comment"])
        self.assertIn("agent-may-edit: <that path>", note["comment"])
        # Said once: the next tick finds its own comment and says nothing more.
        self.gh.comment_map[("app", 7)] = [fx.comment(note["comment"], user=fx.BOT)]
        self.assertEqual(actions(plan(self.gh), "note"), [])

    def test_a_counted_line_lets_it_start(self):
        self.issue(7, "Raise the timeout in pytest.ini.\n\nagent-may-edit: pytest.ini")
        self.assertEqual(len(actions(plan(self.gh), "work")), 1)
        self.gh.items["app"].clear()
        self.issue(8, "Change the expected value in tests/test_parser.py.")  # an existing test a person's ticket names by path: opened
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [8])

    def test_a_workflow_is_never_opened(self):
        self.issue(7, "Add a step to .github/workflows/ci.yml.\n\nagent-may-edit: .github/workflows/ci.yml")
        p = plan(self.gh)
        self.assertEqual(actions(p, "work"), [])
        self.assertIn("No line opens this file", actions(p, "note")[0]["comment"])

    def test_after_a_check_refusal_there_is_no_second_start(self):
        self.issue(7, "Fix the parser.", labels=("agent-ready",))
        self.gh.run_ledger(fx.started("app", 7))
        self.gh.state_issue("Reviews", 2, [fx.ledger("app", 7, fx.SHA, "request_changes", "high", error="checks", reasons=(
            "it changes an existing test file (new test files are fine): tests/test_parser.py. That is read-only unless the issue has a line "
            "`agent-may-edit: <that path>`",))])
        p = plan(self.gh)
        self.assertEqual(actions(p, "work"), [], "not starts two to four of the same thing")
        self.assertEqual(waits(p, 7)[0]["kind"], preflight.WAIT_KIND)
        self.assertIn("A run was refused by the checks", actions(p, "note")[0]["comment"])

    def themes(self, blocked=(310,)):
        """Eight colour themes; those in `blocked` stopped on the world-count test (30 minutes ago)."""
        names = ("Catppuccin", "Gruvbox", "Nord", "Tokyo Night", "Rosé Pine", "Everforest", "Kanagawa", "Dracula")
        for n, name in enumerate(names, start=310):
            stopped = n in blocked
            self.issue(n, f"A bromigOS colour theme in the {name} palette.", title=f"Add a {name} colour theme to bromigOS",
                       labels=("agent-ready", "agent-blocked") if stopped else ("agent-ready",))
            if stopped:
                self.gh.comment_map[("app", n)] = [fx.comment(THEME_BLOCK, user=fx.BOT)]

    def started(self, p):
        return sorted(a["issue"] for a in actions(p, "work"))

    def test_the_hold_lapses_when_the_file_changed_on_the_default_branch_since(self):
        """The case of 1 Dec: bromigOS#326 changed the test after the themes
        stopped on it. Six still blocked, two released: the released ones
        start, and so would the six once their label comes off."""
        self.themes(blocked=(311, 312, 313, 314, 315, 316))
        self.gh.changed_paths = {"app": ["desktop/tests/test_ghostui.py"]}
        p = plan(self.gh, fx.cfg(max_new_work_per_tick=8, max_parallel_work=8))
        self.assertEqual(self.started(p), [310, 317])
        self.assertEqual([w for w in p["waiting"] if w.get("kind") == preflight.WAIT_KIND], [])
        # Without the change they are held: the same set-up is otherwise a hold.
        self.gh.changed_paths = {}
        p = plan(self.gh, fx.cfg(max_new_work_per_tick=8, max_parallel_work=8))
        self.assertEqual(self.started(p), [])
        self.assertIn("lapses by itself when a commit on the default branch changes that file", actions(p, "note")[0]["comment"])
        # With the change, taking the label off the six starts all eight.
        self.gh.changed_paths = {"app": ["desktop/tests/test_ghostui.py"]}
        for item in self.gh.items["app"]:
            if any(label["name"] == "agent-blocked" for label in item["labels"]):
                # As GitHub lists it: taking a label off is an event too.
                self.gh.events[("app", item["number"])].append(dict(fx.labeled("agent-blocked", fx.OWNER, fx.ago(minutes=1)), event="unlabeled"))
            item["labels"] = [label for label in item["labels"] if label["name"] != "agent-blocked"]
        self.assertEqual(self.started(plan(self.gh, fx.cfg(max_new_work_per_tick=8, max_parallel_work=8))), list(range(310, 318)))

    def test_the_hold_lapses_when_a_ticket_of_the_same_kind_was_done_since(self):
        self.themes(blocked=(311, 312, 313, 314, 315, 316))
        self.gh.closed_issue_map = {"app": [{"number": 309, "title": "Add a Solarized colour theme to bromigOS", "reason": "completed",
                                             "closed_at": fx.ago(minutes=10), "labels": []}]}
        self.assertEqual(self.started(plan(self.gh, fx.cfg(max_new_work_per_tick=8, max_parallel_work=8))), [310, 317])

    def test_one_closed_as_not_planned_or_done_before_the_stop_does_not_end_it(self):
        self.themes(blocked=(311, 312, 313, 314, 315, 316))
        self.gh.closed_issue_map = {"app": [
            {"number": 308, "title": "Add a Solarized colour theme to bromigOS", "reason": "not_planned", "closed_at": fx.ago(minutes=10), "labels": []},
            {"number": 307, "title": "Add a Monokai colour theme to bromigOS", "reason": "completed", "closed_at": fx.ago(hours=5), "labels": []}]}
        self.assertEqual(self.started(plan(self.gh, fx.cfg(max_new_work_per_tick=8, max_parallel_work=8))), [])

    def test_a_person_clears_a_wrong_hold_with_one_line(self):
        self.themes(blocked=(311,))
        self.gh.comment_map[("app", 310)] = [fx.comment("The world test is fine now.\n\nagent-preflight: start", user=fx.OWNER, at=fx.ago(minutes=5))]
        self.assertIn(310, self.started(plan(self.gh, fx.cfg(max_new_work_per_tick=8, max_parallel_work=8))))
        # The line counts from a person on the allowed list only.
        self.gh.comment_map[("app", 310)] = [fx.comment("agent-preflight: start", user="mallory", at=fx.ago(minutes=5))]
        self.assertNotIn(310, self.started(plan(self.gh, fx.cfg(max_new_work_per_tick=8, max_parallel_work=8))))

    def test_a_person_clears_a_too_large_hold_with_the_same_line(self):
        self.too_large()
        self.gh.comment_map[("app", 7)].append(fx.comment("agent-preflight: start", user=fx.OWNER, at=fx.ago(minutes=5)))
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [7])

    def test_the_eight_themes_cost_one_run_not_eight(self):
        """Replay of bromigOS#310 to #319: the first theme ran and stopped on
        the world-count test; the other seven are held before any run."""
        names = ("Catppuccin", "Gruvbox", "Nord", "Tokyo Night", "Rosé Pine", "Everforest", "Kanagawa", "Dracula")
        self.issue(310, "A bromigOS colour theme in the Catppuccin palette.", title=f"Add a {names[0]} colour theme to bromigOS",
                   labels=("agent-ready", "agent-blocked"))
        self.gh.comment_map[("app", 310)] = [fx.comment(THEME_BLOCK, user=fx.BOT)]
        for n, name in enumerate(names[1:], start=311):
            self.issue(n, f"A bromigOS colour theme in the {name} palette.", title=f"Add a {name} colour theme to bromigOS")
        p = plan(self.gh, fx.cfg(max_new_work_per_tick=8, max_parallel_work=8))
        self.assertEqual(actions(p, "work"), [], "none of the seven is started")
        held = [w for w in p["waiting"] if w.get("kind") == preflight.WAIT_KIND]
        self.assertEqual(sorted(w["number"] for w in held), list(range(311, 318)))
        self.assertTrue(all("#310, a ticket of the same kind" in w["why"] for w in held))
        self.assertTrue(all("desktop/tests/test_ghostui.py" in a["comment"] for a in actions(p, "note")))

    def too_large(self, number=7, at=None):
        record = ("Agent run (new work) for #7: too large: split the task (1,276 changed lines; the limit is 1000)\n\n"
                  "**Lines per file**, largest first (the limit is 1000 changed lines):\n\n| Lines | File |\n| ---: | --- |\n| 900 | `src/big.py` |\n"
                  "| 376 | `src/parser.py` |\n\nWritten by run 5.")
        self.issue(number, "Rewrite the parser.")
        self.gh.run_ledger(fx.started("app", number, epoch="20261120T000000Z"))
        self.gh.comment_map[("app", number)] = [fx.comment(record, user=fx.BOT, at=at or fx.ago(hours=3))]

    def test_a_ticket_relabelled_unchanged_after_a_too_large_run_is_not_started(self):
        self.too_large()
        p = plan(self.gh)
        self.assertEqual(actions(p, "work"), [])
        (wait,) = waits(p, 7)
        self.assertEqual(wait["kind"], "needs-split")
        self.assertIn("1,276 changed lines against a limit of 1000", wait["why"])
        (note,) = actions(p, "note")
        self.assertIn("| 900 | `src/big.py` |", note["comment"], "the per-file table goes with it")
        self.assertNotIn("Written by run", note["comment"])

    def test_after_its_text_is_narrowed_it_starts(self):
        self.too_large()
        self.gh.edits[("app", 7)] = [{"editor": fx.OWNER, "at": fx.ago(hours=2)}]
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [7])

    def test_an_allowed_persons_decision_after_the_record_is_the_change(self):
        # Relabelled with its text unchanged, but an allowed person decided how to narrow it since.
        self.too_large()
        self.gh.comment_map[("app", 7)].append(fx.comment("Coordinator's decision (1 Dec 2026): only the parser's tokenizer in this ticket.",
                                                          user=fx.OWNER, at=fx.ago(hours=2)))
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [7])
        # Anyone else's comment, or one from before the record, changes nothing.
        for who, when in (("mallory", fx.ago(hours=2)), (fx.OWNER, fx.ago(hours=4))):
            self.setUp()
            self.too_large()
            self.gh.comment_map[("app", 7)].insert(0, fx.comment("Only the tokenizer.", user=who, at=when))
            self.assertEqual(actions(plan(self.gh), "work"), [], (who, when))

    def test_a_sibling_holds_only_on_the_file_it_was_stopped_by(self):
        """Replay of 2 Dec 2026: #311's handoff also named the workflow that
        runs the test and other tests that do not fail. Once the one real
        obstacle changed on the default branch, nothing it merely mentioned
        may hold a sibling."""
        self.assertEqual([b["path"] for b in preflight.stopped_on(THEME_BLOCK, "app", CONTROL, lambda path: path in TREE)],
                         ["desktop/tests/test_ghostui.py"])
        self.themes(blocked=(311, 312, 313, 314, 315, 316))
        self.gh.changed_paths = {"app": ["desktop/tests/test_ghostui.py"]}
        p = plan(self.gh, fx.cfg(max_new_work_per_tick=8, max_parallel_work=8))
        self.assertEqual(self.started(p), [310, 317])
        self.assertEqual(actions(p, "note"), [], "no hold, no comment")

    def test_another_kind_of_ticket_in_the_same_repository_still_starts(self):
        self.issue(310, "A theme.", title="Add a Catppuccin colour theme to bromigOS", labels=("agent-ready", "agent-blocked"))
        self.gh.comment_map[("app", 310)] = [fx.comment(THEME_BLOCK, user=fx.BOT)]
        self.issue(7, "Fix the parser on empty input.", title="Stop the parser from dropping a file's last line")
        self.assertEqual([a["issue"] for a in actions(plan(self.gh), "work")], [7])


if __name__ == "__main__":
    unittest.main()
