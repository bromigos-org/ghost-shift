"""Which of the company's other repositories a run may read
(agentlib/companyreads.py; docs/security.md, "The company's other repositories")."""

import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

import account_ticket  # noqa: E402
from agentlib import companyreads  # noqa: E402
from agentlib.github import GitHubError  # noqa: E402

PRIVATE, PUBLIC = {"name": "app", "private": True, "visibility": "private"}, {"name": "app", "private": False, "visibility": "public"}


class GitHub:
    def __init__(self, author="ada", editors=(), comments=(), error=None, public=("site",)):
        self.trust = {"author": author, "editors": list(editors), "comments": [{"author": who, "editors": list(edited)} for who, edited in comments]}
        self.error, self.public = error, public

    def issue_trust(self, owner, repo, number):
        if self.error:
            raise self.error
        return self.trust

    def repo(self, owner, name):
        if name == "gone":
            raise GitHubError(404, "GET", "x", "gone")
        return {"name": name, "private": name not in self.public}


def allowed(gh=None, repo=PRIVATE, on=True, trial="", body="Do the thing.", labels=(), number=4):
    cfg = types.SimpleNamespace(company_reads=on, org="acme", is_trial=lambda name: name == trial, bot_login="acme-ghost[bot]", allowed_actors=("Ada", "bo"), trial_starters=("Cy",))
    return companyreads.allowed(cfg, gh or GitHub(), repo, {"number": number, "body": body, "labels": [{"name": name} for name in labels]})[0]


class Allowed(unittest.TestCase):
    def test_off_and_for_trial_repositories_alone(self):
        self.assertEqual([allowed(on=False), allowed(on="trial"), allowed(on="trial", trial="app")], ["", "", "company"])

    def test_a_run_on_the_labs_forge_is_promised_none(self):
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "forge"}):
            self.assertEqual([allowed(), allowed(repo=PUBLIC)], ["", ""])
        with mock.patch.dict(os.environ, {"AGENT_RUN_PLACE": "github"}):
            self.assertEqual(allowed(), "company")

    def test_a_public_repositorys_run_reads_public_ones(self):
        for repo in (PUBLIC, {"name": "app"}, {"name": "app", "private": True, "visibility": "public"}):
            self.assertEqual(allowed(repo=repo), "public")

    def test_the_companys_own_words_open_all(self):
        for gh in (GitHub(), GitHub("acme-ghost"), GitHub("acme-ghost[bot]", editors=["bo"]), GitHub(comments=[("bo", []), ("acme-ghost", ["acme-ghost"])])):
            self.assertEqual(allowed(gh), "company")
        self.assertEqual(allowed(body="x\n\nFor the system: key ghost/12/author/1\n", labels=["from:other#3", "from:app#2"]), "company")

    def test_an_outsiders_words_do_not(self):
        for gh in (GitHub("eve"), GitHub(editors=["eve"]), GitHub(comments=[("eve", [])]), GitHub(comments=[("bo", ["eve"])]), GitHub(""), GitHub("some-app[bot]"), GitHub(comments=[(None, [])])):
            self.assertEqual(allowed(gh), "public", gh.trust)
        for key in ("ghost/12/event/1", "ghost/12/call/3"):
            self.assertEqual(allowed(body=f"x\n\nFor the system: key {key}\n"), "public")
        self.assertEqual(allowed(labels=["from:site#3"]), "public")

    def test_a_trial_starters_words_are_ours_on_the_trial_repository_alone(self):
        for gh in (GitHub("cy"), GitHub(editors=["Cy"]), GitHub(comments=[("cy", [])])):
            self.assertEqual([allowed(gh, trial="app"), allowed(gh, on="trial", trial="app"), allowed(gh), allowed(gh, trial="other")], ["company", "company", "public", "public"])
        self.assertEqual(allowed(GitHub("cy", comments=[("eve", [])]), trial="app"), "public")
        self.assertEqual(allowed(GitHub("cy"), trial="app", labels=["from:site#3"]), "public")

    def test_what_cannot_be_read_does_not(self):
        self.assertEqual(allowed(GitHub(error=GitHubError(502, "POST", "graphql", "away"))), "public")
        self.assertEqual(allowed(labels=["from:gone#3"]), "public")
        self.assertEqual(allowed(number=0), "public")

    def test_the_brief_says_which(self):
        self.assertIn("private ones too", companyreads.PROMPTS["company"]("acme"))
        self.assertIn("https://github.com/acme/<name>", companyreads.PROMPTS["public"]("acme"))
        self.assertNotIn("private ones too", companyreads.PROMPTS["public"]("acme"))


class Ticket(unittest.TestCase):
    def test_the_word_goes_with_a_repository_alone(self):
        sent = []

        def post(_url, _path, _token, body, **_more):
            sent.append(body)
            return 200, {"ticket": "t" * 43, "expires_at": 1}

        keep, account_ticket.brokerclient.post = account_ticket.brokerclient.post, post
        self.addCleanup(setattr, account_ticket.brokerclient, "post", keep)
        account_ticket.ask_ticket("http://b:1", "token", "author", repository="acme/app", issue=4, reads="company")
        account_ticket.ask_ticket("http://b:1", "token", "author", reads="company")
        account_ticket.ask_ticket("http://b:1", "token", "author", repository="acme/app", issue=4)
        self.assertEqual([body.get("reads") for body in sent], ["company", None, None])


if __name__ == "__main__":
    unittest.main()
