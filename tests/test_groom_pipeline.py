"""A project worked in order (business.yml `pipeline`), and grooming for a
company on Linear (ticket 468; docs/lead.md, "A project worked in order")."""

import unittest
from unittest import mock

import fake_github as fx
from fake_github import NOW

from agentlib import config, groom, planner

import test_groom as tg
import test_linear as tl
import test_plane as tp

PIPELINE = tp.PLANE.replace('      ACME:\n        default_repo: ""\n', '      ACME:\n        default_repo: ""\n        pipeline: true\n')


class Config(unittest.TestCase):
    def test_a_project_may_be_worked_in_order(self):
        plane = tp.cfg(PIPELINE).plane
        self.assertEqual((plane.project("ACME").pipeline, plane.project("OPS").pipeline), (True, False))
        self.assertFalse(tp.cfg().plane.project("ACME").pipeline, "off unless said")
        linear = tl.cfg(tl.LINEAR.replace("      ENG:\n", "      ENG:\n        pipeline: true\n", 1)).linear
        self.assertTrue(linear.project("ENG").pipeline, "a Linear team too")
        with self.assertRaisesRegex(config.ConfigError, "pipeline` must be true or false"):
            tp.cfg(PIPELINE.replace("pipeline: true", "pipeline: yes please"))

    def test_the_head_is_the_lowest_open_number_of_backlog_and_ready_items(self):
        projects = [{"identifier": "ACME", "backlog": [{"sequence_id": 23}, {"sequence_id": 22}], "items": [{"sequence_id": 30}]},
                    {"identifier": "OPS", "backlog": [{"sequence_id": 2}]}]
        self.assertEqual(groom.pipeline_heads(projects, {"ACME"}), {"ACME": 22})
        projects[0]["items"].append({"sequence_id": 9})
        self.assertEqual(groom.pipeline_heads(projects, {"ACME"}), {"ACME": 9}, "a ready item open before them holds them too")
        self.assertEqual(groom.pipeline_heads(projects, set()), {})


class Pipeline(tp.Base):
    plan, note = tg.Planned.plan, tg.Planned.note

    def setUp(self):
        super().setUp()
        self.cfg = tp.cfg(PIPELINE)

    def test_only_the_first_open_item_is_promoted_and_the_next_when_it_closes(self):
        p = self.plan(tg.row(21), tg.row(22), tg.row(23))
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-21"], "per_tick 2, but the project is worked in order")
        self.assertIn("2 waits for an earlier item of its project", self.note(p))
        (act,) = self.filed(p)
        self.assertIn("as the next in ACME's order", act["note"] if "note" in act else str(act))
        self.assertIn("Projects worked in order: ACME next is ACME-21 (promoted this tick); 2 item(s) wait behind an earlier one.", p["groom_report"])
        # ACME-21 merged and closed: the broker lists it no more, and ACME-22 is next.
        p = self.plan(tg.row(22), tg.row(23))
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-22"])

    def test_an_open_ready_item_earlier_in_the_order_holds_the_rest(self):
        ready = tp.item(20, sequence_id=20, state={"name": "In Progress", "group": "started"})
        p = self.plan(tg.row(21), tg.row(22), items=(ready,))
        self.assertEqual([a["item"]["ref"] for a in self.filed(p) if a["item"]["ref"] != "ACME-20"], [])
        self.assertIn("2 waits for an earlier item of its project", self.note(p))

    def test_a_next_item_not_decision_ready_is_proposed_on_its_card_and_the_rest_wait(self):
        short = tg.GOOD.replace(" Done when: a test reads a file without a final newline and gets every line.", "")
        p = self.plan(tg.row(21, description_html=short.replace("Repository: app.", "")), tg.row(22))
        self.assertEqual(self.filed(p), [], "ACME-22 waits behind ACME-21")
        self.assertEqual([e["ref"] for e in p["groom_parts"]], ["ACME-21"], "the lead names its repository: nothing for a person")
        p = self.plan(tg.row(21, description_html=short), tg.row(22))
        self.assertEqual(self.filed(p), [], "ACME-22 waits behind ACME-21")
        (card,) = [u for u in p["plane_updates"] if u["key"].startswith("pipeline/")]
        self.assertEqual(card["item"], tp.uid(21))
        self.assertIn("Next in ACME's order (a project worked in order), and not decision-ready yet. What holds it:", card["text"])
        self.assertIn("The rest of ACME waits behind it", card["text"])

    def test_a_project_not_worked_in_order_promotes_as_before(self):
        self.cfg = tp.cfg()
        p = self.plan(tg.row(21), tg.row(22), tg.row(23))
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-21", "ACME-22"])
        self.assertFalse(any(line.startswith("Projects worked in order") for line in p["groom_report"]))


MARKDOWN = ("## What this is\n\nThe parser drops the last line of a file that has no newline at the end.\n\n"
            "## Why it matters\n\nPeople upload such files every day, and their last line goes missing without a word.\n\n"
            "## If you accept\n\nA ghost fixes the parser and adds a test with such a file.\n\n"
            "## If you decline\n\nFiles without a final newline keep losing their last line.\n\n"
            "## Size and risk\n\nSmall: about 30 lines. Low risk.\n\n"
            "## Details for whoever does the work\n\nRepository: app. Kind: fix. Done when: a test reads a file without a final newline "
            "and gets every line.\n")


def linear_row(n, **over):
    out = tg.row(n, **over)
    out.pop("description_html")
    out.setdefault("description", MARKDOWN)
    return out


class Linear(tl.Base):
    def plan(self, *rows, groomed=True, cfg_=None):
        doc = tl.document()
        doc["projects"][0]["backlog"] = list(rows)
        if groomed:
            doc["groom"] = True
        with mock.patch.object(planner._Planner, "groom_pulls", lambda _p, identifiers, state="merged": {}):
            return planner.build_plan(cfg_ or self.cfg, self.gh, NOW, 2, (), tickets={"linear": doc},
                                      ghost_policy={"policy": tg.pol(), "autostart": True})

    def test_a_linear_company_is_groomed_with_the_same_rules_and_caps(self):
        p = self.plan(linear_row(21), linear_row(22), linear_row(23))
        filed = self.filed(p)
        self.assertEqual([a["item"]["ref"] for a in filed], ["ENG-21", "ENG-22"], "per_tick 2, the same caps")
        self.assertEqual(filed[0]["repo"], "app")
        self.assertIn("promoted from the backlog by the lead", filed[0]["note"] if "note" in filed[0] else str(filed[0]))

    def test_a_linear_team_worked_in_order(self):
        cfg_ = tl.cfg(tl.LINEAR.replace("      ENG:\n", "      ENG:\n        pipeline: true\n", 1))
        p = self.plan(linear_row(21), linear_row(22), cfg_=cfg_)
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ENG-21"])

    def test_until_the_broker_lists_a_linear_backlog_grooming_says_so(self):
        p = self.plan(linear_row(21), groomed=False)
        self.assertEqual(self.filed(p), [])
        self.assertIn("Grooming did not run this tick: the account broker's Linear answer does not list the backlog yet (`groom`).", p["groom_report"])


if __name__ == "__main__":
    unittest.main()
