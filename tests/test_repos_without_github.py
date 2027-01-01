"""The repositories a run covers when GitHub doesn't answer: those that live on the lab's forge (agentlib/homes.py `org_repos`).

Run: python3 -m unittest discover -s tests -p test_repos_without_github.py -v
"""

import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import homes, projects  # noqa: E402
from agentlib.forgeread import ForgeError  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402


class TheRepositories(unittest.TestCase):
    """Without GitHub's list a run goes on with what lives on the forge (homes.org_repos)."""

    def client(self, error, facts=None):
        row = lambda name, home: SimpleNamespace(name=name, home=home, status="active", github_id=0)  # noqa: E731
        rows = (row("agents", "forge"), row("site", "github"), row("tool", "forge"))
        registry = SimpleNamespace(projects=rows, get=lambda name: next((p for p in rows if p.name == name), None))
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

    def test_it_says_which_ones_are_missing_and_why(self):
        def facts(org, name):
            if name == "tool":
                raise ForgeError(0, name, "away")
            return {"name": name}
        gh = self.client(GitHubError(0, "GET", "/x", "away"), facts)
        self.assertEqual(gh.unlisted, {})
        self.ask(gh)
        self.assertEqual(sorted(gh.unlisted), ["site", "tool"])
        self.assertIn("lives at GitHub", gh.unlisted["site"])
        self.assertIn("away", gh.unlisted["tool"])
        gh._gh.org_repos.side_effect, gh._gh.org_repos.return_value = None, [{"name": "agents", "id": 7}]
        self.ask(gh)
        self.assertEqual(gh.unlisted, {}, "a full list clears it")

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

    def test_a_round_without_a_token_has_the_whole_list_or_none(self):
        """Its list is projects.yml's (`ByHome.alone`), and nothing is left out of it here."""
        gh = self.client(None)
        gh.alone = True
        self.assertRaises(GitHubError, self.ask, gh)            # `site` lives at GitHub
        self.assertEqual(gh.unlisted, {})
        gh._gh.org_repos.assert_not_called()

    def test_none_on_the_forge_is_still_an_error(self):
        def facts(org, name):
            raise ForgeError(0, name, "away")
        self.assertRaises(GitHubError, self.ask, self.client(GitHubError(0, "GET", "/x", "away"), facts))

    def test_github_s_list_is_the_list_while_it_answers(self):
        gh = self.client(None)
        gh._gh.org_repos.side_effect, gh._gh.org_repos.return_value = None, [{"name": "site", "id": 5}, {"name": "agents", "id": 7}]
        found, said = self.ask(gh)
        self.assertEqual((sorted(found), said), (["agents", "site"], ""))


if __name__ == "__main__":
    unittest.main()
