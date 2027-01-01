"""Quick-ticket routing with an explicit lab route entry."""

from test_quick_lab_first import QUICK
from test_writer_lanes import Base, cfg


class QuickLabMapping(Base):
    # Exercise the real route decision in scripts/agentlib/labroute.py.
    lab_routes_open = False

    def test_a_matching_route_entry_sends_the_quick_ticket_to_the_lab(self):
        self.add(1, title="Fix a typo in the parser",
                 body="agent-may-edit: src/parser.py\n\n### Size and risk\n\nSmall: one line.")
        self.add(2, title="Fix a typo", body="agent-may-edit: README.md\n\n### Size and risk\n\nSmall: one line.")
        planner = self.planner_for(cfg(work_local_quick_first=QUICK))
        self.assertEqual(planner.route_of("app", 1), "quick.s")

        self.assertIn(planner.writer_for("app", 1)[0], ("claude", "gpt"))
        self.assertEqual(planner.route_rules[("app", 1)], "lab_unproven")

        planner.lab_routes = {"routes": {"quick.s": {"lab": [6, 3]}}}
        family, _account, waits = planner.writer_for("app", 1)
        self.assertEqual((family, waits, planner.choice_code), ("lab", "", "lane:quick"))
        self.assertEqual(planner.route_rules[("app", 1)], "lab_merges")

        self.assertEqual(planner.writer_for("app", 2)[0::2], ("lab", ""))
        self.assertEqual(planner.route_rules[("app", 2)], "lab_default")
