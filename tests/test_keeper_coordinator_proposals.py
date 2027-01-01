"""A GitHub proposal on the coordinator's lane reaches VECTOR's reading once
it passes the `issue:proposal` timeout (control#6953).

Traced on 2026-12-27: an open `agent-filed` issue labelled `for:coordinator`,
whether a job filed it there or the keeper's own rule moved it off the lead's
lane (keepplan `keep_off_lead_lane`), was read by nothing. The keeper skipped
every lane but the owner's (keepplan `keep_cards`). Its "a day quiet on the
coordinator's lane goes to the lead" path covers tracker items only
(`coordinator_cards`). The lead's triage lists only its fresh proposals
(planner `triage_queue`). So it stayed a proposal for good, against
statetable.py `issue:proposal` (VECTOR's, 14 days). Now, past that timeout
since it was filed, it is queued for VECTOR's reading with the coordinator's standing
rules as its basis, and VECTOR's answer is held to the usual checks.

The planner is the real one, on test_keeper.py's fake GitHub and Keeper
ledger. No FLOW_ line or timeout moves: the 14 days are read from the table.
"""

import unittest

import fake_github as fx

from agentlib import keepplan, statetable
import test_keeper as tk

TIMEOUT_DAYS = statetable.ISSUE["proposal"].hours / 24


class CoordinatorProposals(unittest.TestCase):
    # test_keeper.py's planner set-up, without running its own tests a second time here.
    setUp, card, keeper_ledger, plan, kept = tk.Planned.setUp, tk.Planned.card, tk.Planned.keeper_ledger, tk.Planned.plan, tk.Planned.kept

    def queued(self, p):
        return [(e["card"], e["lane"], "basis" in e) for e in p["keeper_queue"]]

    def test_the_timeout_is_the_tables(self):
        self.assertEqual(statetable.ISSUE["proposal"], statetable.State("vector", 14 * 24, "expire", statetable.ISSUE["proposal"].exit))

    def test_a_coordinator_proposal_past_its_timeout_reaches_vectors_reading(self):
        self.card(labels=("agent-filed", "for:coordinator"), created=fx.ago(days=TIMEOUT_DAYS + 3), updated=fx.ago(days=TIMEOUT_DAYS + 1))
        self.assertEqual(self.queued(self.plan()), [("app#12", "coordinator", True)])

    def test_one_the_systems_sync_touched_today_still_reaches_vectors_reading(self):
        """The real case: open for:coordinator proposals in agents (#5822,
        #6474, #6498) were all touched by the same sync at 02:54 on
        2026-12-27. A change time never ages; the timeout runs from filing."""
        self.card(labels=("agent-filed", "for:coordinator"), created=fx.ago(days=TIMEOUT_DAYS + 3), updated=fx.ago(hours=2))
        self.assertEqual(self.queued(self.plan()), [("app#12", "coordinator", True)])

    def test_one_within_its_timeout_waits(self):
        self.card(labels=("agent-filed", "for:coordinator"), created=fx.ago(days=TIMEOUT_DAYS - 1), updated=fx.ago(days=TIMEOUT_DAYS - 1))
        self.assertEqual(self.plan()["keeper_queue"], [])

    def test_one_whose_filing_time_cannot_be_read_waits(self):
        self.card(labels=("agent-filed", "for:coordinator"), updated=fx.ago(days=TIMEOUT_DAYS + 1))
        self.gh.items["app"][-1]["created_at"] = None
        self.assertEqual(self.plan()["keeper_queue"], [])

    def test_one_the_rule_moved_off_the_leads_lane_is_read_too(self):
        """The sibling: the keeper's own move (verdict `agent`, lane
        `coordinator`, by rule) put it there; that move hands nothing on."""
        self.card(labels=("agent-filed", "for:coordinator"), created=fx.ago(days=TIMEOUT_DAYS + 3), updated=fx.ago(days=TIMEOUT_DAYS + 1))
        self.keeper_ledger(tk.line(verdict="agent", by="rule", lane="coordinator", at=fx.ago(days=TIMEOUT_DAYS + 1),
                                   text="the lead decides only ghosts' proposals in its triage feed, and this issue is not one"))
        self.assertEqual(self.queued(self.plan()), [("app#12", "coordinator", True)])

    def test_vectors_yes_hands_it_on_once(self):
        self.card(labels=("agent-filed", "for:coordinator"), created=fx.ago(days=TIMEOUT_DAYS + 3), updated=fx.ago(days=TIMEOUT_DAYS + 1))
        (entry,) = self.plan()["keeper_queue"]
        answer = dict(tk.request(verdict="agent", lane="coordinator", body="An engineer can do it on the standing rules."), key=entry["key"])
        (action,) = self.kept(self.plan([answer]))
        self.assertEqual((action["card"]["card"], action["verdict"], action["by"], action["lane"]), ("app#12", "agent", "lead", "queue"))
        self.keeper_ledger(tk.line(verdict="agent", by="lead", lane="queue", text=action["line"]))
        self.assertEqual(self.plan()["keeper_queue"], [], "handed on: not read again")

    def test_vectors_done_closes_it_with_its_evidence(self):
        self.card(labels=("agent-filed", "for:coordinator"), created=fx.ago(days=TIMEOUT_DAYS + 3), updated=fx.ago(days=TIMEOUT_DAYS + 1))
        self.gh.pulls[("site", 40)] = dict(fx.pull(40, 3, "site"), merged_at=fx.ago(hours=3))
        (entry,) = self.plan()["keeper_queue"]
        answer = dict(tk.request(verdict="done", evidence="site#40", body="Shipped in site#40."), key=entry["key"])
        (action,) = self.kept(self.plan([answer]))
        self.assertEqual((action["verdict"], action["evidence"]), ("done", "site#40"))

    def test_it_is_never_put_on_the_owners_list(self):
        self.card(labels=("agent-filed", "for:coordinator"), created=fx.ago(days=TIMEOUT_DAYS + 3), updated=fx.ago(days=TIMEOUT_DAYS + 1))
        self.assertEqual(self.plan()["owner_list"]["count"], 0)

    def test_the_basis_is_the_coordinators_standing_rules(self):
        self.card(labels=("agent-filed", "for:coordinator"), created=fx.ago(days=TIMEOUT_DAYS + 3), updated=fx.ago(days=TIMEOUT_DAYS + 1))
        (entry,) = self.plan()["keeper_queue"]
        self.assertEqual(entry["basis"], keepplan.COORDINATOR_BASIS)


if __name__ == "__main__":
    unittest.main()
