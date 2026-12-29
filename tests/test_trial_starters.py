"""A trial repository's own starter (business.yml `scope.trial_starters`): an account besides the people whose start label counts on a
trial repository, and only on a ticket that also carries a `trial:` label.
Nowhere else, never the bot. Made-up fixtures only."""

from __future__ import annotations

import dataclasses
import unittest

import fake_github as fx
from fake_github import NOW, FakeGitHub

from agentlib import config, planner

STARTER = "builders-account"


def cfg(starters=(STARTER,)):
    return dataclasses.replace(fx.cfg(), trial_repos=("sandbox-work",), trial_starters=tuple(starters))


class Settings(unittest.TestCase):
    def parse(self, scope: str):
        return config.parse(fx.BUSINESS.replace("scope:\n  include_public: true\n", "scope:\n  include_public: true\n" + scope))

    def test_read_and_refused(self):
        self.assertEqual(self.parse("  trial_repos: [sandbox-work]\n  trial_starters: [builders-account]\n").trial_starters, (STARTER,))
        self.assertEqual(fx.cfg().trial_starters, (), "nobody unless a business names one")
        for scope in ("  trial_starters: [builders-account]\n",                                   # no trial repository
                      "  trial_repos: [sandbox-work]\n  trial_starters: [\"not a login!\"]\n",
                      "  trial_repos: [sandbox-work]\n  trial_starters: [a, b, c, d, e, f]\n"):
            with self.subTest(scope=scope), self.assertRaises(config.ConfigError):
                self.parse(scope)


class Starts(unittest.TestCase):
    def setUp(self):
        self.gh = FakeGitHub()
        for name in ("sandbox-work", "app"):
            self.gh.add_repo(name)

    def works(self, c=None):
        return sorted((a["repo"], a["issue"]) for a in planner.build_plan(c or cfg(), self.gh, NOW, 2)["actions"] if a["type"] == "work")

    def test_a_trial_ticket_it_labelled_starts(self):
        self.gh.add_issue("sandbox-work", 7, labels=("agent-ready", "model:claude", "trial:copilot-vs-claude"), actor=STARTER, user=STARTER)
        self.assertEqual(self.works(), [("sandbox-work", 7)])
        self.assertEqual(self.works(cfg(starters=())), [], "without the setting its label starts nothing")

    def test_nowhere_else_and_never_without_a_trial_label(self):
        self.gh.add_issue("sandbox-work", 8, labels=("agent-ready", "model:claude"), actor=STARTER, user=STARTER)
        self.gh.add_issue("app", 9, labels=("agent-ready", "trial:copilot-vs-claude"), actor=STARTER, user=STARTER)
        p = planner.build_plan(cfg(), self.gh, NOW, 2)
        self.assertEqual([a for a in p["actions"] if a["type"] == "work"], [])
        # A trial repository's waits are kept apart (`trial_waiting`).
        kinds = {w["number"]: w["kind"] for w in (*p["waiting"], *p.get("trial_waiting", [])) if w["number"] in (8, 9)}
        self.assertEqual(kinds, {8: "untrusted", 9: "untrusted"})

    def test_an_empty_trial_name_is_no_trial_label(self):
        self.gh.add_issue("sandbox-work", 11, labels=("agent-ready", "model:claude", "trial:"), actor=STARTER, user=STARTER)
        self.assertEqual(self.works(), [])

    def test_only_its_first_start_a_ticket_that_ran_is_a_persons_to_start_again(self):
        """The security review of control#4503: the starter's label taken off and put back after a run (or a stop) starts nothing."""
        # Its history, whatever the Runs ledger still holds: it ran (working), stopped (stuck) and was labelled again.
        self.gh.add_issue("sandbox-work", 12, labels=("agent-ready", "model:claude", "trial:copilot-vs-claude"), actor=STARTER, user=STARTER)
        for history in ((fx.labeled("agent-working", fx.BOT, fx.ago(days=90)),),
                        (fx.labeled("agent-stuck", fx.BOT, fx.ago(days=90)),),
                        (fx.labeled("agent-ready", STARTER, fx.ago(days=95)),)):
            with self.subTest(history=history[0]["label"]["name"]):
                self.gh.events[("sandbox-work", 12)] = [*history, *[fx.labeled(l, STARTER, None) for l in
                                                                    ("agent-ready", "model:claude", "trial:copilot-vs-claude")]]
                self.assertEqual(self.works(), [])
        self.gh.items["sandbox-work"] = []
        self.gh.add_issue("sandbox-work", 12, labels=("agent-ready", "model:claude", "trial:copilot-vs-claude"))
        self.assertEqual(self.works(), [("sandbox-work", 12)], "a person starts it again")

    def test_a_person_still_starts_any_trial_ticket(self):
        self.gh.add_issue("sandbox-work", 10, labels=("agent-ready", "model:claude"))
        self.assertEqual(self.works(), [("sandbox-work", 10)])


if __name__ == "__main__":
    unittest.main()
