"""The system's own proposals the lead accepted (decided 2026-12-02):
from 27 Nov to 2 Dec the system's improvement jobs started nothing, because an
accept "changed nothing but the label" and grooming skipped the system's own
proposals. Now an accepted proposal that passes the ticket standard is promoted
like any item, with no person's hand-over, within `groom.system_per_day`, its
origin on the item; never a founder's matter or the engine's own guards."""

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT

from agentlib import groom, triage

import test_groom as tg

KEY = "schedule/retro/1001/1"
SYSTEM = tg.GROOM + "  system_per_day: 1\n"


def accepted(key=KEY, decision="accept", at=None):
    return fx.comment(triage.comment(key, decision, "c" * 32, fx.TICK_RUN, "Small and clear."), user=ACTIONS_BOT, at=at or fx.ago(hours=1))


class Promoted(tg.Planned):
    def setUp(self):
        super().setUp()
        self.gh.state_issue("Triage", 95, [accepted()])

    def test_an_accepted_proposal_is_promoted_with_no_hand_over_and_says_who_proposed_it(self):
        p = self.plan(tg.row(system=True, key=KEY), policy=tg.pol(SYSTEM))
        (action,) = self.filed(p)
        self.assertEqual((action["how"], action["origin"]), ("lead", "the retro"))
        self.assertIn("was proposed by the retro, accepted by VECTOR", action["why"])

    def test_declined_or_unknown_it_waits_as_before(self):
        self.assertEqual(self.filed(self.plan(tg.row(system=True, key="schedule/retro/1001/2"), policy=tg.pol(SYSTEM))), [], "not accepted")
        self.gh.state_issue("Triage", 96, [accepted("schedule/retro/1001/3", decision="decline")])
        self.assertEqual(self.filed(self.plan(tg.row(system=True, key="schedule/retro/1001/3"), policy=tg.pol(SYSTEM))), [], "declined")

    def test_founders_matters_and_the_engines_guards_are_refused(self):
        for words in ("A ghost raises the review cap to twelve and fixes the parser", "A ghost edits policy.yml and fixes the parser",
                      "A ghost changes what customers pay and fixes the parser", "A ghost moves the sign-in page and fixes the parser"):
            html = tg.GOOD.replace("A ghost fixes the parser", words)
            self.assertEqual(self.filed(self.plan(tg.row(system=True, key=KEY, description_html=html), policy=tg.pol(SYSTEM))), [], words)
        self.assertEqual(groom.system_guard("Fix the parser", "A ghost fixes the parser."), "")
        self.assertIn("guards", groom.system_guard("Lower the broker's caps", "The account broker gets a new per_day."))

    def test_the_guard_reads_what_the_item_asks_not_how_it_was_filed(self):
        """2026-12-11: 552 held items, sampled. A real founders' matter or a
        change to the guards still holds; a word in the item's "Done when",
        its provenance or its technical sense does not."""
        held = {
            "Rotate the gcp-api-key credential found in the site": "## What this is\nA credential matched the scan.",
            "Announce new public releases in the Discord server": "## What this is\nA post for each release.",
            "Set the launch policy for faces and voices": "## What this is\nStylise only, or keep likenesses.\n## Why it is yours\nBiometric laws make it a legal policy.",
            "Back up the reviewer and scheduled jobs with the Copilot plan": "## What this is\nA second plan behind the gate.",
            "Abuse controls for labs: default-deny egress": "## What this is\nA trust ladder.",
            "Lower the broker's caps": "The account broker gets a new per_day.",
            "Move the sign-in page": "## What this is\nThe page moves.",
        }
        for title, text in held.items():
            self.assertNotEqual(groom.system_guard(title, text), "", title)
        released = {
            'Friction: The reviewer found "Diff matches issue requirements exactly" (in 4 wordings)':
                "## What this is\nFor the lead\n## Why\nThe reviewer gave the same finding 4 times on 3 tickets.",
            "Publish the standalone ghost installer": "## What this is\nThe Ghost Shift checkout has no publishing path, but it can build one.",
            "Verify local socket permissions": "## What this is\nThis checkout no longer contains the plugin-host contract rig.",
            "Record a secret-scan result on each open dependency update": "## What this is\nOne line per update.",
            "Write each ghost action to its log before it runs": "## What this is\nEvery call is written to its run's log in the lab first.",
            "Revoke an enrolled phone from the CLI": "Revoking is one command.\n\nDone when: the revoked phone's credentials no longer grant access.",
            "Restart a stuck ticket from its tracker item": ("One button restarts it.\n\nRe-filed by VECTOR from control#1 (\"Restart\"), which was dropped after it "
                                                             "stopped: it names a closed path (code that handles a credential)."),
            "Have the design judge look at a ghost's page": "## What this is\nThe reviewer sees the judge's verdict beside the page.",
            "Link each meeting to its pages": "## What this is\nThe agenda before, what came out after.\n## Details for whoever does the work\nNo spend, secrets or IAM.",
        }
        for title, text in released.items():
            self.assertEqual(groom.system_guard(title, text), "", title)

    def test_a_word_that_only_names_a_guard_or_a_sign_in_holds_nothing(self):
        """ticket 5222. The guard reads what a ticket would change: on 2026-12-22, 24 of 188 in the lead's queue were held by such a word, and 18 of them
        changed no guard and no sign-in."""
        for title, text in {
            "ghost's watchers survive a restart": "ticket 3181 keeps a host running from login; this keeps its watchers.",
            "Reroute work at plan limits": "Others rest the exhausted login until its known reset and move the work to the next plan straight away.",
            "Pass the new sub-paths": "If our egress proxy doesn't pass them through, every run fails.",
            "Count shell places from the lab": "Its planner keeps counting from the numbers in its business.yml.",
            "Runner images move their pin": "Its tags can be read from the registry with no login.",
            "Put items into the current week": "Grooming can only put an existing item into the current cycle through the broker's update route.",
            "Show a ticket's stop": "The reviewer judges whether a change is whole.\nNot in scope: a new sign-in or a change to the review cap.",
        }.items():
            self.assertEqual(groom.system_guard(title, text), "", title)
        for named in ("scripts/agentlib/controlpaths.py", "broker/broker.py, scripts/agentlib/controlpaths.py"):
            card = f"control#7 needs {named} changed, and no ghost may change it. A builder does it."
            self.assertEqual(groom.system_guard("Builder: Show the live count", groom.handoff_ask(card)), "", named)
        # A long name that the sentence doesn't end as expected is read once, never tried in every way it could be cut.
        card = f"control#7 needs {'a' * 5000} moved"
        self.assertEqual(groom.handoff_ask(card), card)

    def test_a_change_to_a_guard_or_a_sign_in_still_holds_with_its_reason(self):
        for title, text, why in (
            ("Let a ghost write a store migration under a number reserved for it", "The checks accept that one file.", "do more by itself"),
            ("Runs with no issue number can't push their work", "Such a run gets its own two branches.", "do more by itself"),
            ("Pass the new sub-paths", "Every run fails.\n\nDone when: the egress allow-list covers it.", "guards"),
            ("Quieter nights", "The review cap is raised to twelve.", "guards"),
            ("Quieter nights", "controlpaths.py no longer lists the broker's folder.", "guards"),
            ("Quieter nights", "It turns off the kill switch at night.", "guards"),
            ("Quieter nights", "A new sign-in for the watch.", "sign-in"),
            ("ghost login should open the browser by itself", "It opens the device page.", "sign-in"),
            ("Quieter nights", "It changes what customers pay.", "customers pay"),
        ):
            self.assertIn(why, groom.system_guard(title, text), (title, text))
        card = "control#7 needs broker/broker.py changed, and no ghost may change it. A builder does it. Why: it raises the review cap."
        self.assertIn("guards", groom.system_guard("Builder: Fix it", groom.handoff_ask(card)))

    def test_no_days_allowance_of_our_own(self):
        """2026-12-09, the owner: never cap our own systems. `system_per_day`
        is retired: every accepted proposal goes, with or without it."""
        self.gh.state_issue("Triage", 97, [accepted("schedule/retro/1001/2")])
        p = self.plan(tg.row(21, system=True, key=KEY), tg.row(22, system=True, key="schedule/retro/1001/2"), policy=tg.pol(SYSTEM))
        self.assertEqual(len(self.filed(p)), 2)
        self.assertFalse(any("groom.system_per_day" in w for w in p["warnings"]))
        self.assertEqual(len(self.filed(self.plan(tg.row(23, system=True, key=KEY)))), 1, "with no system_per_day too")

    def test_the_bots_label_counts_on_a_proposal_the_lead_accepted(self):
        from agentlib import planner
        body = "A proposal.\n\nFor the system: key schedule/retro/1001/1"
        issue = {"number": 40, "user": {"login": self.cfg.bot_login}, "body": body, "labels": []}
        p = planner._Planner.__new__(planner._Planner)
        p.cfg, p.open_issues, p.triage_lines, p.docs = self.cfg, {"app": {40: issue}}, [], {}
        p.lead_line_ok = lambda line: True
        self.assertFalse(p.lead_accepted("app", 40))
        p.triage_lines = [{"key": "schedule/retro/1001/1", "decision": "accept"}]
        self.assertTrue(p.lead_accepted("app", 40))
        p.open_issues = {"app": {40: dict(issue, user={"login": "someone"})}}
        self.assertFalse(p.lead_accepted("app", 40), "only an issue the bot opened")


FILL = tg.GROOM + "  fill: true\n"


class Filled(tg.Planned):
    """2026-12-09: 0 of 1,244 promoted for 15 hours while writers stood free,
    and 528 of the system's own proposals waited for an accept line. With
    `groom.fill`, while fewer tickets can start than there are free work
    slots, the lead promotes them by itself, under every check."""

    def test_free_writers_take_the_systems_own_proposal_with_no_accept_line(self):
        p = self.plan(tg.row(system=True, key="schedule/retro/1001/9"), policy=tg.pol(FILL))
        (action,) = self.filed(p)
        self.assertEqual((action["how"], action["origin"]), ("lead", "the retro"))
        self.assertIn("promoted from the backlog by the lead while writers stood free", action["why"])

    def test_off_or_with_the_switch_off_it_waits_as_before(self):
        self.assertEqual(self.filed(self.plan(tg.row(system=True, key="schedule/retro/1001/9"))), [], "groom.fill off")
        self.assertEqual(self.filed(self.plan(tg.row(system=True, key="schedule/retro/1001/9"), policy=tg.pol(FILL), autostart=False)), [])

    def test_founders_matters_and_the_engines_guards_still_wait(self):
        for words in ("A ghost raises the review cap to twelve and fixes the parser", "A ghost changes what customers pay and fixes the parser",
                      "A ghost moves the sign-in page and fixes the parser"):
            html = tg.GOOD.replace("A ghost fixes the parser", words)
            self.assertEqual(self.filed(self.plan(tg.row(system=True, key="schedule/retro/1001/9", description_html=html), policy=tg.pol(FILL))),
                             [], words)

    def test_at_most_the_free_places_and_no_words_of_the_goals_move_one_up(self):
        """Until 2026-12-17 the one that shared words with goals.md went first (agentlib/workorder.py)."""
        from agentlib import planner
        rows = [tg.row(20 + n, system=True, key=f"schedule/retro/1001/{n}", name=f"Tidy item {n} of the parser") for n in range(1, 4)]
        rows.append(tg.row(30, system=True, key="schedule/retro/1001/30", name="The roadmap planner files its own tickets from the parser"))
        with mock.patch.object(planner._Planner, "goal_words", lambda _self: ("roadmap", "planner", "tickets")):
            with mock.patch.object(planner._Planner, "unstarted_mirrors", lambda _self, _latest: self.cfg.limit("max_parallel_work") - 1):
                p = self.plan(*rows, policy=tg.pol(FILL))
        filed = self.filed(p)
        self.assertEqual(len(filed), 1, "one free place: one promoted")
        self.assertEqual(filed[0]["item"]["ref"], "ACME-21", "the oldest, whatever its words")

    def test_vectors_refiled_tickets_fill_free_writers_and_builders_handoffs_never(self):
        """2026-12-11: 458 of the 485 proposals left as "the system's own" were
        VECTOR's re-filed narrower tickets (`unstick/<repo>/<n>`), kept out
        of the fill with the builders' handoffs: 16 of 18 slots free, 0 promoted."""
        refile = tg.row(21, system=True, key="unstick/app/8", name="Show note sending as unavailable")
        follow = tg.row(22, system=True, key="unstick/app/9/follow2", name="Flag missing labels when saving")
        p = self.plan(refile, follow, policy=tg.pol(FILL))
        self.assertEqual(sorted(a["item"]["ref"] for a in self.filed(p)), ["ACME-21", "ACME-22"])
        for handoff in (tg.row(23, system=True, key="builder/app/7", name="Builder: Fix the workflow"),
                        tg.row(24, system=True, key="unstick/app/10", name="Builder: Fix the workflow"),
                        tg.row(25, system=True, key="builder/app/11/follow", name="Not titled as one")):
            with self.subTest(key=handoff["key"]):
                self.assertEqual(self.filed(self.plan(handoff, policy=tg.pol(FILL))), [])
        self.assertTrue(groom.builder_handoff({"key": "unstick/app/10/follow", "name": "Builder: x"}))
        self.assertFalse(groom.builder_handoff({"key": "unstick/app/10/follow", "name": "x"}))
        self.assertFalse(groom.builder_handoff({"key": "ghost/app/1", "name": "Builder: x"}))

    def test_what_a_closed_ticket_left_over_keeps_its_title_until_the_lead_reads_it_again(self):
        """2026-12-27: 35 such tickets had the lead's yes and were held by a file's name in their title alone. The rest they
        name may have landed since, so the title said in words starts none that was filed before then."""
        text = tg.GOOD.replace("<p>", "<p>Left over from app#9, and it closed as done.</p><p>", 1)
        left = tg.row(21, system=True, key="unstick/app/9/follow", name="Keep a file's last line in src/parser.py", description_html=text)
        self.assertEqual(self.filed(self.plan(left, policy=tg.pol(FILL))), [])
        with mock.patch.object(groom, "READ_AGAIN_BEFORE", groom.moment(left["created_at"])):
            (action,) = self.filed(self.plan(left, policy=tg.pol(FILL)))
            self.assertEqual(action["item"]["ref"], "ACME-21", "one filed later goes on")
        (action,) = self.filed(self.plan(dict(left, key="ghost/app/9/1"), policy=tg.pol(FILL)))
        self.assertIn("Keep a file's last line in the parser code", action["title"])

    def test_which_items_the_lead_reads_again_first(self):
        left, day = "Left over from app#9, and it closed as done.", groom.READ_AGAIN_BEFORE
        for key, plain, days, again in (("unstick/app/9/follow", left, 1, True), ("unstick/app/9/follow", "Of its own.", 1, False), ("unstick/app/9/follow", left, 0, False),
                                        (None, "A person's ask.", 8, True), ("", "A person's ask.", 6, False), ("finding/ab12/20261211", "Still found.", 20, False)):
            with self.subTest(key=key, days=days):
                self.assertEqual(groom.read_again_first({"key": key, "created_at": (day - timedelta(days=days)).isoformat()}, plain), again)

    def test_goal_rank_counts_goal_words(self):
        vocab = groom.goal_vocabulary(["The roadmap planner files its own tickets."])
        self.assertLess(groom.goal_rank({"title": "Roadmap planner retries"}, vocab), groom.goal_rank({"title": "Tidy a comment"}, vocab))
        self.assertEqual(groom.goal_rank({"title": "anything"}, ()), 0)


# Only its own tests: the inherited ones run in test_groom.py.
for _name in [n for n in dir(tg.Planned) if n.startswith("test_")]:
    for _class in (Promoted, Filled):
        if _name not in vars(_class):
            setattr(_class, _name, None)


if __name__ == "__main__":
    unittest.main()
