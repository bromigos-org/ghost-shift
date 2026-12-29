"""The planner releases the current protected-file stop on new main history."""

import unittest
from unittest import mock

import fake_github as fx

from agentlib import markers, planner
from agentlib.github import GitHub, GitHubError


BLOCKED = "agent-blocked"
PATH = "tests/test_theme.py"
OTHER = "tests/test_palette.py"
THIRD = "tests/test_fonts.py"
APPLIED = fx.ago(minutes=20)
STOP = "The agent says this cannot be done honestly as asked, and why:\n\n> agent-may-edit: "


class BlockGitHub(fx.FakeGitHub):
    # Use the real query construction in GitHub.path_changed_since. This
    # transport only serves the default-branch, path-and-time commits query.
    path_changed_since = GitHub.path_changed_since

    def __init__(self, opens=(PATH, OTHER)):
        super().__init__()
        self.add_repo("app")
        self.add_issue("app", 7, labels=("agent-ready", BLOCKED))
        self.items["app"][0]["body"] = "The theme.\n" + "".join(f"\nagent-may-edit: {path}" for path in opens)
        self.events["app", 7][-1] = fx.labeled(BLOCKED, fx.BOT, APPLIED)
        self.comment_map["app", 7] = [fx.comment(STOP + PATH, at=fx.ago(minutes=21))]
        self.trees = {"app": [PATH, OTHER, THIRD]}
        self.history = []
        self.history_error = False

    def request(self, method, route, params):
        if (method, route) != ("GET", f"repos/{fx.ORG}/app/commits"):
            raise GitHubError(404, method, route, "Not Found")
        if set(params) != {"path", "since", "per_page"} or params["per_page"] != "1" or not params["path"]:
            raise AssertionError(f"Unexpected commits query {params!r}")
        markers.parse_time(params["since"])
        if self.history_error:
            raise GitHubError(503, method, route, "Unavailable")
        # Model the List commits endpoint's path and since filters and default
        # branch when sha is omitted (GitHub.path_changed_since).
        return [{"sha": fx.SHA} for branch, path, at in self.history
                if branch == "main" and path == params["path"] and at >= params["since"]][:1]


class ProtectedBlockLapse(unittest.TestCase):
    def plan(self, gh):
        return planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [])

    def release(self, plan):
        return [a for a in plan["actions"] if a["type"] == "lapse_block"]

    def test_a_file_still_shut_to_the_ticket_keeps_its_block(self):
        """2026-12-24, control#6034: main changed the two files, nothing opened them, and the next run stopped on them again."""
        gh = BlockGitHub(opens=())
        gh.history.append(("main", PATH, fx.ago(minutes=10)))
        plan = self.plan(gh)
        self.assertEqual(self.release(plan), [])
        self.assertEqual([w["kind"] for w in plan["waiting"] if w["number"] == 7], ["blocked"])
        # One of two is not enough, and a workflow file is opened by no line.
        gh = BlockGitHub()
        gh.comment_map["app", 7][0]["body"] += f"\n> agent-may-edit: {THIRD}"
        gh.history += [("main", path, fx.ago(minutes=10)) for path in (PATH, THIRD)]
        self.assertEqual(self.release(self.plan(gh)), [])
        flow = ".github/workflows/ci.yml"
        gh = BlockGitHub(opens=(flow,))
        gh.trees["app"].append(flow)
        gh.comment_map["app", 7][0]["body"] = STOP + flow
        gh.history.append(("main", flow, fx.ago(minutes=10)))
        self.assertEqual(self.release(self.plan(gh)), [])

    def test_a_file_the_done_when_opens_releases_the_block(self):
        """The planner's one judgement of what is open (`still_shut`): a "Done when" that names a change opens an existing test."""
        gh = BlockGitHub(opens=())
        gh.items["app"][0]["body"] = "The theme.\n\nDone when: the theme test expects the new name instead of the old one."
        gh.history.append(("main", PATH, fx.ago(minutes=10)))
        self.assertEqual(len(self.release(self.plan(gh))), 1)

    def test_a_grant_that_holds_releases_the_block_and_what_cannot_be_read_does_not(self):
        gh = BlockGitHub(opens=())
        gh.history.append(("main", PATH, fx.ago(minutes=10)))
        with mock.patch.object(planner._Planner, "permissions", return_value=({PATH}, {}, {})):
            self.assertEqual(len(self.release(self.plan(gh))), 1)
        with mock.patch.object(planner._Planner, "permissions", return_value=({OTHER}, {}, {})):
            self.assertEqual(self.release(self.plan(gh)), [])
        with mock.patch.object(planner._Planner, "still_shut", return_value=None):
            self.assertEqual(self.release(self.plan(gh)), [])

    def test_a_block_that_stays_is_offered_to_vector_with_the_file_to_open(self):
        import test_triage as tt
        policy = tt.policy(lead=True, extra="unstick:\n  enabled: true\n")
        for opens in ((), (PATH,)):                 # shut and changed on main; open to it, and main never changed
            with self.subTest(opens=opens):
                gh = BlockGitHub(opens=opens)
                if not opens:
                    gh.history.append(("main", PATH, fx.ago(minutes=10)))
                plan = planner.build_plan(fx.cfg(), gh, fx.NOW, 2, [], ghost_policy={"policy": policy, "autostart": True},
                                          lead={"policy": policy, "requests": [], "autostart": True})
                self.assertEqual(self.release(plan), [])
                (card,) = plan["unstick_queue"]
                self.assertEqual((card["card"], card["class"], card["open_path"]), ("app#7", "needs_file", PATH))
                self.assertIn("open", card["moves"])

    def test_a_main_change_to_the_named_file_releases_the_block(self):
        gh = BlockGitHub()
        self.assertEqual(self.release(self.plan(gh)), [])
        gh.history.append(("main", PATH, fx.ago(minutes=10)))
        (release,) = self.release(self.plan(gh))
        self.assertEqual((release["repo"], release["number"], release["blocked_at"]), ("app", 7, APPLIED))
        self.assertIn(PATH, release["comment"])

    def test_unrelated_old_or_unreadable_history_leaves_the_ticket_blocked(self):
        gh = BlockGitHub()
        cases = [
            ([("main", OTHER, fx.ago(minutes=10))], False),
            ([("topic", PATH, fx.ago(minutes=10))], False),
            ([("main", PATH, APPLIED)], False),
            ([("main", PATH, fx.ago(minutes=10))], True),
        ]
        for history, gh.history_error in cases:
            with self.subTest(history=history, unavailable=gh.history_error):
                gh.history = history
                plan = self.plan(gh)
                self.assertEqual(self.release(plan), [])
                self.assertEqual([w["kind"] for w in plan["waiting"] if w["number"] == 7], ["blocked"])

    def test_every_file_named_in_the_stop_must_change(self):
        gh = BlockGitHub()
        gh.comment_map["app", 7][0]["body"] += f"\n> agent-may-edit: {OTHER}"
        gh.history.append(("main", PATH, fx.ago(minutes=10)))
        self.assertEqual(self.release(self.plan(gh)), [])
        gh.history.append(("main", OTHER, fx.ago(minutes=10)))
        self.assertEqual(len(self.release(self.plan(gh))), 1)

    def test_a_stop_from_a_previous_block_does_not_release_a_new_block(self):
        gh = BlockGitHub()
        removed = fx.labeled(BLOCKED, fx.BOT, fx.ago(minutes=25))
        removed["event"] = "unlabeled"
        gh.events["app", 7].insert(1, removed)
        gh.comment_map["app", 7][0]["created_at"] = fx.ago(minutes=30)
        gh.history.append(("main", PATH, fx.ago(minutes=10)))
        self.assertEqual(self.release(self.plan(gh)), [])

    def test_a_persons_block_is_left_in_place(self):
        gh = BlockGitHub()
        gh.events["app", 7][-1] = fx.labeled(BLOCKED, fx.OWNER, APPLIED)
        gh.history.append(("main", PATH, fx.ago(minutes=10)))
        self.assertEqual(self.release(self.plan(gh)), [])

    def test_deleting_the_protected_file_is_a_change(self):
        gh = BlockGitHub(opens=())                  # a new test file is open to every run
        gh.trees["app"].remove(PATH)
        gh.history.append(("main", PATH, fx.ago(minutes=10)))
        self.assertEqual(len(self.release(self.plan(gh))), 1)
