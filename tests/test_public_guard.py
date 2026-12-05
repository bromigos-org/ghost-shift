"""Self-started work in public repositories (docs/lead.md, "Public
repositories"; docs/security.md, "What may reach a public repository"):
`start_alone.public_repos` in policy.yml, the business's private terms
(business.yml `public_guard`, agentlib/publicguard.py) on everything that
goes up there, only our own system's filing, and a public-safe issue. No
network."""

import dataclasses
import os
import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, CONTROL, NOW, FakeGitHub

import act
from agentlib import config, ghosttickets, planner, policy as policies, publicguard
from test_ghost_tickets import POLICY, items, proposal, request_line
from test_schedule_filed import LISTED, docs_fix, schedule_line

# Addresses built here, so no address is written in the repository.
LAN, LAN10 = ".".join(["192", "168", "1", "20"]), ".".join(["10", "0", "0", "1"])
PUBLIC = LISTED.replace("  exclude_repos: [held]\n", "  exclude_repos: [held]\n  public_repos: true\n")


def guarded(**over):
    return dataclasses.replace(fx.cfg(**over), public_terms=("lantern", "ghost shift", "lab.example"), public_patterns=(r"\bvault\s+kv\s+get\b",))


class Guard(unittest.TestCase):
    def test_terms_patterns_addresses_and_private_references(self):
        cfg = guarded()
        for text, expected in (("Runs on lantern now", "terms[0]"), ("the Ghost-Shift crew", "terms[1]"), ("GhostShift", "terms[1]"),
                               ("see api.lab.example", "terms[2]"), ("vault kv" + " get x", "patterns[0]"), ("on " + LAN, "private network"),
                               (LAN10, "private network"), ("as in control#12", "private repository"), ("acme/control", "private repository")):
            self.assertIn(expected, publicguard.find(cfg, text, private_repos=(CONTROL,)), text)
        for text in ("lanterns of a poem", "version " + LAN10 + ".2", "a shift of ghosts", "control flow", "acme/control-panel", ""):
            self.assertEqual(publicguard.find(cfg, text, private_repos=(CONTROL,)), "", text)

    def test_a_hit_never_says_the_word(self):
        self.assertNotIn("lantern", publicguard.find(guarded(), "lantern"))

    def test_business_yml_holds_them_strictly(self):
        base = fx.BUSINESS
        self.assertEqual(config.parse(base + "public_guard:\n  terms: [secret-lab]\n").public_terms, ("secret-lab",))
        self.assertEqual(config.parse(base + "public_guard:\n  sites: [Bromigos.org]\n").public_sites, ("bromigos.org",))
        self.assertEqual(config.parse(base).public_sites, ())
        for bad in ("public_guard:\n  sites: [a b]\n", "public_guard:\n  sites: x\n", "public_guard:\n  words: [x]\n", "public_guard:\n  terms: [x]\n", "public_guard:\n  patterns: ['(']\n", "public_guard: yes\n"):
            with self.assertRaises(config.ConfigError, msg=bad):
                config.parse(base + bad)


class Policy(unittest.TestCase):
    def request(self, provenance, kind="docs"):
        return {"request_id": "a" * 32, "business": "acme", "kind": kind, "repo": "site", "title": "Document the bar settings page",
                "body": "Why.", "paths": ["docs/bar.md"], "size": 20, "source": {"intake_id": "b" * 32, "provenance": provenance, "quote": "Why."},
                "agreement": "agreed", "decided_at": "2026-11-29T00:00:00Z"}

    def counters(self):
        return policies.Counters(autostart=True, today=NOW.date(), repo_in_scope=True, repo_has_checks=True, repo_private=False)

    def test_off_by_default_and_only_for_what_our_system_filed(self):
        self.assertFalse(policies.parse(POLICY).public_starts)
        on = policies.parse(PUBLIC)
        self.assertTrue(on.public_starts)
        cfg = fx.cfg()
        self.assertEqual(policies.check(self.request("schedule_filed"), cfg, policies.parse(LISTED), self.counters()), ("propose", "public.off"))
        self.assertEqual(policies.check(self.request("schedule_filed"), cfg, on, self.counters()), ("start", "start_alone.docs"))
        self.assertEqual(policies.check(self.request("ghost_filed", kind="follow-up"), cfg, on, self.counters()), ("propose", "public.kind"),
                         "only start_alone kinds; not a ghost's small follow-up")
        self.assertEqual(policies.check(self.request("owner_verified"), cfg, on, self.counters()), ("never", "repo-public"),
                         "the lead's tickets never go to a public repository")
        held = dict(self.request("schedule_filed"), repo="held")
        self.assertEqual(policies.check(held, cfg, on, self.counters())[0], "propose", "an excluded repository stays excluded")


class Intake(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        self.gh.add_repo("app")
        self.gh.add_repo("site", public=True)
        for name in ("app", "site"):
            self.gh.checks[(name, fx.TIP)] = [fx.check()]
            self.gh.commits[(name, "main")] = {"sha": fx.TIP}

    def plan(self, policy_text=PUBLIC, cfg_=None):
        return planner.build_plan(cfg_ or guarded(), self.gh, NOW, 2, (), ghost_policy={"policy": policies.parse(policy_text), "autostart": True})

    def filed(self, p):
        return [a for a in p["actions"] if a["type"] == "file_ghost_ticket"]

    def test_a_schedules_docs_fix_for_a_public_repository_starts_by_itself(self):
        self.gh.state_issue("Reviews", 4, [schedule_line([docs_fix(repo="site", evidence=["site#3", "control#12"])])])
        (found,) = self.filed(self.plan())
        self.assertEqual((found["outcome"], found["rule"], found["where"], found["public"]), ("start", "start_alone.docs", "github", True))
        self.assertEqual(found["item"]["evidence"], ["site#3"], "evidence that points into a private repository stays out")

    def test_a_docs_fix_holding_a_private_term_is_refused(self):
        self.gh.state_issue("Reviews", 4, [schedule_line([docs_fix(repo="site", why="The page says the runner is lantern; it moved.")])])
        (found,) = self.filed(self.plan())
        self.assertEqual((found["outcome"], found["rule"]), ("never", "repo-public (public.private-term)"),
                         "without a tracker nothing is filed where anyone can read it")
        self.gh.state_issue("Reviews", 4, [schedule_line([docs_fix(repo="site", acceptance="Mentions " + LAN10 + " nowhere.")])])
        self.assertEqual(self.filed(self.plan())[0]["rule"], "repo-public (public.private-term)")

    def test_switched_off_a_public_repository_gets_nothing_as_before(self):
        self.gh.state_issue("Reviews", 4, [schedule_line([docs_fix(repo="site")])])
        self.assertEqual((self.filed(self.plan(LISTED))[0]["outcome"], self.filed(self.plan(LISTED))[0]["rule"]), ("never", "repo-public"))

    def test_a_ghosts_ticket_from_an_issue_an_outsider_opened_never_starts_there(self):
        self.gh.add_issue("app", 7, user="mallory")
        self.gh.state_issue("Reviews", 4, [request_line(items(proposal("Parser docs miss the empty case", kind="docs", paths=["docs/parser.md"],
                                                                         **{"repo": "site"})))])
        (found,) = self.filed(self.plan())
        self.assertEqual(found["rule"], "repo-public (public.outsider-origin)")
        self.gh.items["app"] = []
        self.gh.add_issue("app", 7, user=fx.OWNER)
        self.assertEqual(self.filed(self.plan())[0]["outcome"], "start", "the same from work our own people opened")


class Acting(unittest.TestCase):
    def setUp(self):
        self.gh, self.control = FakeGitHub(), FakeGitHub()

    def action(self, entry, outcome="start"):
        return {"type": "file_ghost_ticket", "key": "ghost/4000001/schedule/1", "repo": "site", "issue": 0, "item": entry, "outcome": outcome,
                "rule": "start_alone.docs", "origin": {"repo": CONTROL, "issue": 88, "pr": 0, "run": 4000001}, "depth": 1,
                "who": {"source": "schedule", "schedule": "docs-keeper", "ghost": "", "callsign": "", "role": "", "session": "ses_x"},
                "where": "github", "max_changed_lines": 400, "why": "a scheduled job proposed it", "public": True}

    def act(self, *actions, cfg_=None):
        actor = act.Actor(cfg_ or guarded(), self.gh, self.control, "main")
        with mock.patch.dict(os.environ, {"GITHUB_RUN_ID": str(fx.TICK_RUN), "LEAD_AUTOSTART": "true"}):
            actor.run({"actions": list(actions)})
        return actor

    def test_the_issue_in_a_public_repository_says_nothing_private(self):
        actor = self.act(self.action(items(docs_fix(repo="site"))[0]))
        self.assertEqual(actor.failed, 0, actor.results)
        ((_, repo, _title, body, labels, _),) = [entry for entry in self.gh.log if entry[0] == "create_issue"]
        self.assertEqual((repo, labels), ("site", ("agent-filed",)), "no from: label, which would name the control repository")
        self.assertIn('### Who raised it\n\nThe scheduled job "docs-keeper", one of this project\'s own automated jobs.', body)
        self.assertIn("For the system: key ghost/4000001/schedule/1", body)
        self.assertTrue(ghosttickets.has_key({"body": body}, "ghost/4000001/schedule/1"))
        for private in ("ses_x", f"{CONTROL}#88", "actions/runs"):
            self.assertNotIn(private, body)
        self.assertEqual(tuple(self.gh.did("add_labels")[0][3]), ("agent-ready",))

    def test_a_private_term_or_a_proposal_files_nothing_there(self):
        self.act(self.action(dict(items(docs_fix(repo="site"))[0], why="Moved off lantern last week; the page still says so.")),
                 dict(self.action(items(docs_fix("Another docs page is out of date", repo="site"))[0], outcome="propose"), key="ghost/4000001/schedule/2"))
        self.assertEqual([entry for entry in self.gh.log if entry[0] == "create_issue"], [])
        comments = [fx.comment(entry[3], user=ACTIONS_BOT) for entry in self.control.did("comment")]
        self.assertEqual(sorted(line["rule"] for line in ghosttickets.lines(comments, ACTIONS_BOT)), ["public.private-term", "repo-public"])


if __name__ == "__main__":
    unittest.main()
