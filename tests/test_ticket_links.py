"""A ticket's or pull request's address goes by its repository's home
(agentlib/ticketlinks.py), never by GITHUB_SERVER_URL: from the evening of 26
December the tick runs on the lab forge, where that variable is the forge's."""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from agentlib import projects, ticketlinks  # noqa: E402

FORGE = "https://forge.example"


def homes(**where):
    return projects.parse("projects:\n" + "".join(f"  {name}:\n    status: paused\n    about: \"A project of ours.\"\n    visibility: private\n    home: {home}\n"
                                                  for name, home in where.items()))


class Links(unittest.TestCase):
    def setUp(self):
        self.links = ticketlinks.Links("acme", homes(app="github", agents="forge"), FORGE)

    def test_github_numbers_are_githubs_wherever_the_job_runs(self):
        with mock.patch.dict(os.environ, {"GITHUB_SERVER_URL": FORGE}):
            self.assertEqual(self.links.url("app", 7), "https://github.com/acme/app/issues/7")
            self.assertEqual(self.links.url("app", 9, "pull"), "https://github.com/acme/app/pull/9")
            self.assertEqual(self.links.url("agents", 31), "https://github.com/acme/agents/issues/31", "a moved repository's number from before the move")
            self.assertEqual(self.links.of("app", 7), [{"title": "GitHub: app#7", "url": "https://github.com/acme/app/issues/7"}])

    def test_a_moved_repositorys_ticket_is_the_forges(self):
        with mock.patch.dict(os.environ, {"GITHUB_SERVER_URL": "https://github.com"}):
            self.assertEqual(self.links.url("agents", 100007), f"{FORGE}/acme/agents/issues/100007")
            self.assertEqual(self.links.url("agents", 100008, "pull"), f"{FORGE}/acme/agents/pulls/100008")
            self.assertEqual(self.links.of("agents", 100007), [{"title": "Lab forge: control#100007", "url": f"{FORGE}/acme/agents/issues/100007"}])

    def test_no_link_rather_than_a_wrong_one(self):
        self.assertIsNone(ticketlinks.Links("acme", homes(agents="forge"), "").url("agents", 100007), "the forge's address not known")
        self.assertIsNone(self.links.url("unlisted", 100007), "a repository whose home nobody can tell")
        self.assertIsNone(ticketlinks.Links("acme", None, FORGE).url("agents", 100007), "projects.yml unread")
        self.assertEqual(ticketlinks.Links("acme", None, FORGE).url("agents", 7), "https://github.com/acme/agents/issues/7")
        self.assertEqual(self.links.of("unlisted", 100007), [])
        for bad in (0, None, "x", -1):
            self.assertIsNone(self.links.url("app", bad))
        self.assertIsNone(self.links.url("../x", 7))
        self.assertEqual(ticketlinks.Links("acme", None, "http://plain.example").forge_web, "", "https only")

    def test_a_github_repository_with_that_many_issues_stays_githubs(self):
        self.assertEqual(self.links.url("app", 100011), "https://github.com/acme/app/issues/100011")

    def test_the_forges_address_comes_from_business_yml_else_the_variable(self):
        with mock.patch.object(projects, "load_homes", lambda path=None: homes(agents="forge")):
            self.assertEqual(ticketlinks.links_from_env("acme", "", "members", {"AGENT_FORGE_WEB": FORGE}).url("agents", 100001), f"{FORGE}/acme/agents/issues/100001")
            self.assertEqual(ticketlinks.links_from_env("acme", "https://other.example", "members", {"AGENT_FORGE_WEB": FORGE}).forge_web, "https://other.example")

    def test_the_forges_address_only_where_every_reader_may_have_it(self):
        with mock.patch.object(projects, "load_homes", lambda path=None: homes(agents="forge")):
            owners = ticketlinks.links_from_env("acme", FORGE, "owners", {})
            self.assertIsNone(owners.url("agents", 100001), "readers: owners (the default): no lab address on a shared surface")
            self.assertEqual(owners.of("agents", 100001), [])
            self.assertEqual(owners.url("app", 7), "https://github.com/acme/app/issues/7", "GitHub's links as before")


class SessionsForOwners(unittest.TestCase):
    """A surface that knows who reads (the sessions, the Command Center's channels): a moved repository's
    ticket gets its lab forge link with its audience, which the store shows to the forge's readers alone."""

    def ctx(self, readers):
        from agentlib import sessions
        ctx = sessions.Context("acme", "acme", "agents", "https://forge.example", {"agents": 5, "app": 6})
        ctx.forge_readers = readers
        ctx.links = ticketlinks.Links("acme", homes(app="github", agents="forge"), FORGE if readers == "members" else "")
        ctx.forge_links = ticketlinks.Links("acme", homes(app="github", agents="forge"), FORGE)
        return ctx

    def test_an_owner_gets_the_forge_link_and_nobody_else_sees_it(self):
        ctx = self.ctx("owners")
        self.assertIsNone(ctx.issue_url("agents", 100007), "no lab address in a link every reader sees")
        self.assertEqual(ctx.forge_link("agents", 100007), {"kind": "ticket", "href": f"{FORGE}/acme/agents/issues/100007",
                                                            "title": "Ticket control#100007 on the lab forge", "audience": "owners"})
        self.assertEqual(ctx.forge_link("agents", 100008, "pull")["href"], f"{FORGE}/acme/agents/pulls/100008")
        self.assertIsNone(ctx.forge_link("app", 7), "GitHub's: the plain link")
        self.assertEqual(ctx.issue_url("app", 7), "https://github.com/acme/app/issues/7")

    def test_with_members_the_plain_link_carries_it(self):
        ctx = self.ctx("members")
        self.assertEqual(ctx.issue_url("agents", 100007), f"{FORGE}/acme/agents/issues/100007")
        self.assertIsNone(ctx.forge_link("agents", 100007))


class PileLinks(unittest.TestCase):
    def test_a_finding_whose_address_is_not_known_is_filed_without_a_link(self):
        from agentlib import trackeritems
        made = trackeritems.item("finding/x", "P", "T", "Text.", link=None)
        self.assertIsNotNone(made, "no link: still filed")


class NoServerUrlForLinks(unittest.TestCase):
    def test_the_link_builders_never_read_the_runners_server(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for path in ("scripts/agentlib/planner.py", "scripts/agentlib/stallplan.py", "scripts/agentlib/ticketlinks.py"):
            with open(os.path.join(root, path), encoding="utf-8") as handle:
                code = "\n".join(line for line in handle.read().splitlines() if not line.lstrip().startswith("#") and "never GITHUB_SERVER_URL" not in line)
            self.assertNotIn('env("GITHUB_SERVER_URL")', code, path)


class ForgeWebInEveryTick(unittest.TestCase):
    """Every step that plans or builds the feed gets the lab forge's web address, on GitHub and on the
    forge alike: without it a moved repository's tickets have no links (ticketlinks.Links)."""

    def steps(self, text):
        import re
        return re.split(r"\n\s*- name: ", text)

    def test_the_plan_and_the_feed_steps_get_agent_forge_web(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        seen = 0
        for folder in (".github/workflows", ".forgejo/workflows"):
            where = os.path.join(root, folder)
            for name in sorted(os.listdir(where)) if os.path.isdir(where) else []:
                if not name.endswith((".yml", ".yaml")):
                    continue
                with open(os.path.join(where, name), encoding="utf-8") as handle:
                    text = handle.read()
                for step in self.steps(text):
                    if "scripts/plan.py --out" in step or "scripts/status.py --update" in step:
                        seen += 1
                        self.assertIn("AGENT_FORGE_WEB: ${{ vars.AGENT_FORGE_WEB }}", step, f"{folder}/{name}: {step.splitlines()[0]}")
        self.assertGreaterEqual(seen, 2, "the tick's Plan and status steps")


if __name__ == "__main__":
    unittest.main()
