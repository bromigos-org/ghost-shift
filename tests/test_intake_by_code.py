"""Intake proposals accepted by code (docs/lead.md, "Intake proposals
accepted by code"; decided 2026-12-11): a proposal a company member filed in
the app that passes every grooming check, VECTOR accepts out of the intake by
code, with a note a founder undoes in one click; at most the work slots free
this tick and `limits.intake_accept_per_day` in any 24 hours. An outsider's
proposal, or one that fails a check, stays with the founders."""

import unittest
from unittest import mock

import fake_github as fx
from fake_github import ACTIONS_BOT, NOW

from agentlib import config, keeper, planner

import test_groom as tg
import test_plane as tp

KEEP = tg.GROOM + "\nkeep:\n  enabled: true\n"
OTHER = tg.GOOD.replace("<h3>If you accept</h3><p>A ghost fixes the parser", "<h3>If you accept</h3><p>A ghost fixes the uploader")


def cfg(per_day=40, slots=None):
    text = fx.BUSINESS.replace("limits:\n", f"limits:\n  intake_accept_per_day: {per_day}\n")
    if slots is not None:
        text = text.replace("limits:\n", f"limits:\n  max_parallel_work: {slots}\n")
    return config.parse(text + tp.PLANE)


def proposal(n, html=tg.GOOD, by_member=True, labels=("repo:app",), name="Stop the parser from dropping a file's last line"):
    return {"id": tp.uid(n), "ref": f"ACME-{n}", "name": name, "labels": list(labels), "group": "backlog", "intake": True, "by_member": by_member,
            "created_at": fx.ago(days=1), "updated_at": fx.ago(hours=5), "assignees": [], "description_html": html}


def accepted_line(card, at=None, id=1):
    return fx.comment(keeper.comment(card, "agent", "intake", "", "queue", "", fx.TICK_RUN, "a company member's proposal"), user=ACTIONS_BOT,
                      at=at or fx.ago(hours=2), id=id)


class ByCode(tp.Base):
    def setUp(self):
        super().setUp()
        self.cfg = cfg()

    def plan(self, *rows, doc=None, policy=None, autostart=True):
        with mock.patch.object(planner._Planner, "groom_pulls", lambda _planner, identifiers, state="merged": {"ACME": []}):
            return planner.build_plan(self.cfg, self.gh, NOW, 2, (), plane=doc if doc is not None else tg.document(*rows),
                                      ghost_policy={"policy": policy or tg.pol(KEEP), "autostart": autostart})

    def doc(self, *cards, rows=()):
        # A backlog with an item that is not ready: grooming runs (an empty one stops it).
        doc = tg.document(*(rows or [tg.row(90, name="Think about the parser", description_html="<p>Some day.</p>")]))
        doc["keep"] = True
        doc["projects"][0]["keep"] = {"cards": list(cards), "closed": []}
        return doc

    def accepted(self, p):
        return {a["card"]["card"]: a for a in p["actions"] if a["type"] == "keep" and a["by"] == "intake"}

    def test_a_members_ready_proposal_is_accepted_with_its_note_and_undo(self):
        p = self.plan(doc=self.doc(proposal(31)), policy=tg.pol(KEEP))
        (action,) = self.accepted(p).values()
        self.assertEqual((action["verdict"], action["lane"], action["card"]["intake"]), ("agent", "queue", True))
        self.assertTrue(any("Intake accepted by code: 1 (ACME-31)" in line for line in p["groom_report"]), p["groom_report"])
        words = keeper.intake_words(action["line"])
        self.assertTrue(words.startswith("VECTOR accepted (by code): "))
        self.assertIn("move this item to Cancelled", words)

    def test_outsiders_and_failed_checks_stay_with_the_founders(self):
        cases = [(proposal(41, by_member=False), ""),                                         # a guest, a form or a mail: not even counted
                 (proposal(42, html=tg.GOOD.replace("A ghost fixes the parser", "A ghost changes what customers pay")), "a founders' matter"),
                 (proposal(43, labels=(), html=tg.GOOD.replace("Repository: app. ", "")), "its repository is not settled"),
                 (proposal(44, html=tg.GOOD.replace(" Done when: a test reads a file without a final newline and gets every line.", "")),
                  "does not say when it is done"),
                 (proposal(45, labels=("repo:site",)), "its repository is public"),                 # the public way: a founder's
                 (proposal(46, html=None), "not read whole")]
        for card, why in cases:
            p = self.plan(doc=self.doc(card))
            self.assertEqual(self.accepted(p), {}, card["ref"])
            report = [line for line in p["groom_report"] if line.startswith("Intake accepted by code")]
            if why:
                self.assertIn(f"left with the founders: 1 {why}", report[0], card["ref"])
            else:
                self.assertEqual(report, [], "an outsider's proposal is the founders' alone")

    def test_capped_by_the_free_slots_and_the_day(self):
        cards = [proposal(50 + n, name=f"Stop the parser from dropping line {n}") for n in range(4)]
        free = self.plan(doc=self.doc(*cards), policy=tg.pol(KEEP))
        self.assertEqual(len(self.accepted(free)), self.cfg.limit("max_parallel_work"), "at most the free slots")
        self.cfg = cfg(per_day=2)
        self.gh.state_issue("Keeper", 77, [accepted_line("ACME-60")])
        self.assertEqual(len(self.accepted(self.plan(doc=self.doc(*cards), policy=tg.pol(KEEP)))), 1, "one of the day's two is used")
        self.cfg = cfg(per_day=0)
        self.assertEqual(self.accepted(self.plan(doc=self.doc(*cards), policy=tg.pol(KEEP))), {}, "0: a founder accepts each")

    def test_nothing_with_the_switch_off(self):
        self.assertEqual(self.accepted(self.plan(doc=self.doc(proposal(31)), policy=tg.pol(KEEP), autostart=False)), {})

    def test_its_keeper_line_is_the_accept_grooming_reads(self):
        """Out of the intake, a ghost's proposal waits for an accept: the
        Keeper line is it, so grooming promotes it like any accepted one."""
        self.gh.state_issue("Keeper", 77, [accepted_line("ACME-21")])
        p = self.plan(tg.row(21, system=True, key="ghost/app/5"), policy=tg.pol(KEEP))
        self.assertEqual(len(self.filed(p)), 1)
        waits = self.plan(tg.row(22, system=True, key="ghost/app/6"), policy=tg.pol(KEEP))
        self.assertEqual(self.filed(waits), [], "no accept, no promotion")


class Limits(unittest.TestCase):
    def test_the_lead_parts_limits_are_settings(self):
        found = cfg()
        self.assertEqual((found.limit("lead_parts_asked"), found.limit("lead_parts_per_pass"), found.limit("lead_parts_per_tick")), (10, 3, 5))
        self.assertEqual(config.LIMIT_DEFAULTS["intake_accept_per_day"], 0)
        with self.assertRaises(config.ConfigError):
            config.parse(fx.BUSINESS.replace("limits:\n", "limits:\n  intake_accept_per_day: 500\n"))


if __name__ == "__main__":
    unittest.main()
