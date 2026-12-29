"""Whose page a job on the lab's forge writes: the number its own issue says it had at GitHub (agentlib/ownissue.py), and who is believed.

Run: python3 -m unittest discover -s tests -p test_own_issue.py -v
"""

import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import schedule  # noqa: E402
import session_tick  # noqa: E402
from agentlib import homes, ownissue, planner, projects, runtime  # noqa: E402
from agentlib.forgeread import ForgeError  # noqa: E402
from agentlib.github import ACTIONS_BOT, GitHubError  # noqa: E402

CFG = SimpleNamespace(org="o", control_repo="agents", label=lambda name: "agent-state")
JOB = SimpleNamespace(id="overnight", name="Overnight", kind="digest", page=True, audience="owners")
OWN, KEY = 100431, "\n<!-- agent-write key=" + "a" * 64 + " by=schedule-file.yml#812 -->"


def issue(body, number=OWN, login=ACTIONS_BOT, title="Overnight"):
    return {"number": number, "title": title, "body": body, "state": "open", "user": {"login": login}, "labels": [{"name": "agent-state"}]}


class Client:
    def __init__(self, issues=(), edits=()):
        self.all, self.edits, self.made, self.asked = list(issues), edits, [], []

    def issues(self, owner, repo, labels=None, state="open", since=None):
        self.asked.append("issues")
        if isinstance(self.all, Exception):
            raise self.all
        return self.all

    state_list = lambda self, owner, repo, label: self.issues(owner, repo)  # noqa: E731
    labelled_issues_graphql = lambda self, *a, **k: []  # noqa: E731
    repo = lambda self, owner, repo: {"id": 7}  # noqa: E731

    def issue_edits(self, owner, repo, number):
        self.asked.append(("edits", number))
        if isinstance(self.edits, Exception):
            raise self.edits
        return list(self.edits.get(number, ()) if isinstance(self.edits, dict) else self.edits)

    def create_issue(self, owner, repo, title, body, labels):
        self.made.append(body)
        self.all.append(issue(body + KEY, title=title, number=OWN + len(self.made)))
        return self.all[-1]


class Case(unittest.TestCase):
    def place(self, place):
        for patch in (mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place}), mock.patch.object(schedule.ownrepo, "number", return_value=7)):
            patch.start()
            self.addCleanup(patch.stop)

    def three(self, gh):
        """The address as the job, the planner and the session run each work it out, and what they said."""
        plan = SimpleNamespace(gh=gh, cfg=CFG, org="o", control="agents")
        reader = SimpleNamespace(gh=gh, cfg=CFG, warnings=[], broker="", number_asked=True)
        with redirect_stdout(io.StringIO()) as log, mock.patch.object(session_tick, "own_number", return_value=7):
            found = [schedule.own_anchor(CFG, gh, JOB), planner._Planner.schedule_anchor(plan, JOB), session_tick.page_anchors(reader, [JOB]).get("overnight")]
        return found, log.getvalue() + "\n".join(reader.warnings)


class TheNumber(Case):
    def test_the_job_the_planner_and_the_session_run_say_the_same_address(self):
        self.place("forge")
        self.assertEqual(self.three(Client([issue(ownissue.text("overnight", 812) + KEY)]))[0], ["github:7#812"] * 3)
        self.assertEqual(self.three(Client([issue(ownissue.text("overnight", None) + KEY)]))[0], [f"github:7#{OWN}"] * 3, "one that never had an issue at GitHub")

    def test_a_wrong_or_foreign_number_gives_no_address_at_all(self):
        self.place("forge")
        good = ownissue.text("overnight", 812)
        for name, gh in {
            "another job's": Client([issue(ownissue.text("shift-notes", 812) + KEY)]),
            "a number of the forge's": Client([issue(ownissue.text("overnight", 100007) + KEY)]),
            "no number": Client([issue(good.replace("812", "0") + KEY)]),
            "a second line": Client([issue(good + "\n" + good.splitlines()[-1].replace("812", "813") + KEY)]),
            "words before it": Client([issue("x\n" + good + KEY)]),
            "other words of the same length": Client([issue(good.replace("This job", "That job") + KEY)]),
            "words after it": Client([issue(good + KEY + "\nx")]),
            "the line taken out": Client([issue(ownissue.BODY + KEY)]),
            "edited": Client([issue(good + KEY)], edits=[{"at": "2026-12-27T00:00:00Z", "editor": "someone"}]),
            "edited by the engine": Client([issue(good + KEY)], edits=[{"at": "2026-12-27T00:00:00Z", "editor": ACTIONS_BOT}]),
            "its edits unseen": Client([issue(good + KEY)], edits=ForgeError(0, "x", "who edited it could not be read")),
        }.items():
            with self.subTest(name):
                found, said = self.three(gh)
                self.assertEqual(found, [None] * 3)
                self.assertTrue(said.strip())

    def test_only_the_engine_s_own_issue_is_looked_at_and_never_a_comment(self):
        self.place("forge")
        for login in ("someone", "forgejo-actions@forge", "bromigos-ghosts[bot]"):
            with self.subTest(login), mock.patch.object(schedule, "own_issue_at_github", return_value=None):
                self.assertEqual(self.three(Client([issue(ownissue.text("overnight", 812) + KEY, login=login)]))[0], [None] * 3)
        with open(ownissue.__file__, encoding="utf-8") as handle:
            self.assertNotIn("comments(", handle.read())

    def test_at_github_and_for_a_doctor_nothing_changes(self):
        self.place("")
        gh = Client([issue(ownissue.text("overnight", 5), number=812)])
        self.assertEqual(self.three(gh)[0], ["github:7#812"] * 3, "words in an issue at GitHub say nothing")
        self.place("forge")
        doctor = SimpleNamespace(id="shift-doctor", name="Overnight", kind="doctor", page=False)
        self.assertEqual(schedule.own_anchor(CFG, Client([issue("its state")]), doctor), f"github:7#{OWN}")


class TheFirstRun(Case):
    def github(self, answer):
        there = Client(answer if not isinstance(answer, Exception) else [])
        there.all = answer
        patch = mock.patch.object(runtime, "github_from_env", lambda variable, leftovers=False: there if leftovers else self.fail("another client"))
        patch.start()
        self.addCleanup(patch.stop)

    def test_it_goes_on_with_the_page_of_the_issue_at_github_and_the_next_one_too(self):
        self.place("forge")
        self.github([issue("theirs", number=5, login="someone"), issue("x", number=700, title="Another"), issue("own", number=812)])
        gh = Client()
        self.assertEqual(schedule.own_anchor(CFG, gh, JOB), "github:7#812")
        schedule.open_own_issue(gh, CFG, JOB)
        self.assertEqual(gh.made, [ownissue.text("overnight", 812)])
        self.assertEqual(self.three(gh)[0], ["github:7#812"] * 3)
        schedule.open_own_issue(gh, CFG, JOB)
        self.assertEqual(len(gh.made), 1)

    def test_without_github_no_issue_is_opened_and_no_page_begins_again(self):
        self.place("forge")
        self.github(GitHubError(0, "GET", "/x", "network error"))
        gh = Client()
        self.assertIsNone(schedule.own_anchor(CFG, gh, JOB))
        with redirect_stdout(io.StringIO()) as log:
            schedule.open_own_issue(gh, CFG, JOB)
        self.assertEqual(gh.made, [])
        self.assertIn("was not opened", log.getvalue())

    def test_the_way_out_after_an_edit_is_a_new_title(self):
        self.place("forge")
        self.github([issue("own", number=812)])
        mine = issue(ownissue.text("overnight", 700) + KEY)
        gh = Client([mine], edits={OWN: [{"at": "2026-12-27T00:00:00Z", "editor": "someone"}]})
        found, said = self.three(gh)
        self.assertEqual(found, [None] * 3)
        self.assertEqual(said.count("Rename that issue"), 3, "the job, the planner and the session run say what to do")
        mine["title"] = "Overnight (edited)"
        self.assertEqual(schedule.own_anchor(CFG, gh, JOB), "github:7#812", "the page goes on in that very run")
        schedule.open_own_issue(gh, CFG, JOB)
        self.assertEqual(gh.made, [ownissue.text("overnight", 812)])
        self.assertEqual(self.three(gh)[0], ["github:7#812"] * 3)

    def test_one_that_only_lost_its_label_gets_no_second_and_the_log_says_what_to_do(self):
        self.place("forge")
        self.github([issue("own", number=812)])
        gh = Client()
        gh.lives_on_forge, gh.lost_record = lambda repo: True, lambda owner, repo, title: OWN
        with redirect_stdout(io.StringIO()) as log, mock.patch.object(runtime.brokerclient, "on_forge", return_value=True):
            schedule.open_own_issue(gh, CFG, JOB)
        self.assertEqual(gh.made, [])
        self.assertIn("the issue is renamed so that a new one is made", log.getvalue())

    def test_at_github_the_issue_is_opened_as_ever(self):
        self.place("")
        gh = Client()
        schedule.open_own_issue(gh, CFG, JOB)
        self.assertEqual(gh.made, [ownissue.BODY])


class TheRepositories(unittest.TestCase):
    """Without GitHub's list a job goes on with what lives on the forge (homes.org_repos)."""

    def client(self, error, facts=None):
        row = lambda name, home: SimpleNamespace(name=name, home=home)  # noqa: E731
        registry = SimpleNamespace(projects=(row("agents", "forge"), row("site", "github"), row("tool", "forge")), get=lambda name: None)
        gh = homes.ByHome(mock.Mock(**{"org_repos.side_effect": error}), None, registry, "o")
        for patch in (mock.patch.object(projects, "home", lambda reg, name: next(p.home for p in reg.projects if p.name == name)),
                      mock.patch.object(gh, "_facts", facts or (lambda org, name: {"name": name, "archived": False, "private": True}))):
            patch.start()
            self.addCleanup(patch.stop)
        return gh

    def ask(self, gh, place="forge"):
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": place}), redirect_stdout(io.StringIO()) as log:
            return [r["name"] for r in homes.org_repos(gh, "o")], log.getvalue()

    def test_those_on_the_forge_and_the_log_says_so(self):
        for status in (0, 502, 503):
            found, said = self.ask(self.client(GitHubError(status, "GET", "/x", "away")))
            self.assertEqual(found, ["agents", "tool"])
            self.assertIn("GitHub gave no list of the repositories", said)

    def test_one_the_forge_doesn_t_describe_is_left_out(self):
        def facts(org, name):
            if name == "tool":
                raise ForgeError(0, name, "away")
            return {"name": name}
        self.assertEqual(self.ask(self.client(GitHubError(0, "GET", "/x", "away"), facts))[0], ["agents"])

    def test_a_refusal_and_a_run_at_github_are_errors_as_before(self):
        for status, place in ((401, "forge"), (403, "forge"), (404, "forge"), (503, "")):
            with self.subTest(status=status, place=place):
                self.assertRaises(GitHubError, self.ask, self.client(GitHubError(status, "GET", "/x", "no")), place)


if __name__ == "__main__":
    unittest.main()
