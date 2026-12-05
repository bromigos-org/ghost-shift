"""The owner's asks reach a ghost (the coordinator, 2026-12-02: "everything
he asks for goes to the ether"). Tick 46978212332's grooming looked at 400
items, read 100, promoted none, and left 26 that named no repository, 5
short of the ticket standard, 82 on someone's lane and 12 parents with open
sub-items. Each of those paths, on items shaped like the real ones:

  * the lead settles the repository itself from the words each project is
    known by (projects.yml `words`), and a sub-item takes its parent's;
  * an item short of the standard gets the structure added, its own words
    kept, and is promoted;
  * what the owner asked for goes first, in grooming and in starting;
  * the coordinator's lane, a day quiet, goes to the lead's reading with the
    coordinator's standing rules as its basis; a proposal that is not the
    founders' goes to the lead, lab and engine work included;
  * the owner's line: "Plane: N items; M promoted; waiting: ... (who)".
"""

import unittest
from datetime import timedelta
from unittest import mock

import fake_github as fx
from fake_github import NOW

from agentlib import groom, keepplan, ownerlane, planner, projects, ticketstyle

import test_groom as tg
import test_plane as tp

# The way the owner's asks are filed: his words, dated, no sections.
OWNER_SHORT = ("<p>The owner, 2026-12-02: this looks pretty sparse and bland. Where's our icons and our images and our GIFs maybe? "
               "Put the numbers first and a merge trend on the Overnight page.</p><p>Repository: app. Done when: the Overnight page shows "
               "the night's numbers first and a merge trend chart.</p>")
NO_REPO = tg.GOOD.replace("Repository: app. ", "").replace("The parser drops", "The phone's parser drops")


class Words(unittest.TestCase):
    def test_the_lead_settles_the_repository_from_the_projects_words(self):
        fields = groom.parse_text("Show a company's pages on the watch", "<p>The watch face should list the company's pages, like the phone does.</p>")
        workable = ["app", "infra", "site"]
        self.assertEqual(groom.guess_repo(fields, workable), ("", "no-repo"), "before: left for a person")
        words = {"app": ("phone", "watch", "watch face"), "infra": ("cluster", "node"), "site": ("website",)}
        self.assertEqual(groom.guess_repo(fields, workable, None, words), ("app", ""))
        tie = groom.parse_text("Mirror the website on the phone", "<p>The website and the phone show the same page.</p>")
        self.assertEqual(groom.guess_repo(tie, workable, None, {"app": ("phone",), "site": ("website",)})[1], "repo-ambiguous", "as many hits each: no winner, said as ambiguous")

    def test_projects_yml_words(self):
        registry = projects.parse("projects:\n  app:\n    status: active\n    about: The app.\n    visibility: private\n    healthy: [ci-green]\n    words: [Phone, watch face]\n")
        self.assertEqual(registry.projects[0].words, ("phone", "watch face"))
        with self.assertRaises(projects.ProjectsError):
            projects.parse("projects:\n  app:\n    status: active\n    about: The app.\n    visibility: private\n    healthy: [ci-green]\n    words: x\n")


class Structure(unittest.TestCase):
    def test_short_of_the_standard_gets_the_structure_and_keeps_its_words(self):
        fields = groom.parse_text("Make the Overnight page lead with numbers", OWNER_SHORT)
        self.assertTrue(ticketstyle.check({k: fields.get(k, "") for k in ("title", "what", "why", "if_accepted", "if_declined", "risk")}))
        made = groom.restructure(fields, "app")
        self.assertIsNotNone(made)
        self.assertEqual(ticketstyle.check({k: made["fields"].get(k, "") for k in ("title", "what", "why", "if_accepted", "if_declined", "risk")}), [])
        self.assertIn("this looks pretty sparse and bland", made["fields"]["what"], "the owner's words, as written")
        self.assertIn("what the owner asked for", made["fields"]["why"])
        self.assertIn("Structure added by the lead", made["body"])
        self.assertIsNone(groom.restructure(groom.parse_text("Fix it", "<p>Fix it.</p>")), "no words of its own to keep")

    def test_the_owner_asked(self):
        self.assertTrue(groom.owner_asked("The owner, 2026-12-02: make it faster."))
        self.assertTrue(groom.owner_asked("Who raised it: the owner, in the call."))
        self.assertFalse(groom.owner_asked("The owner's lane holds money matters only."))
        rows = [{"ref": "A-1", "created_at": "1"}, {"ref": "A-2", "created_at": "2", "owner_asked": True}]
        self.assertEqual([r["ref"] for r in sorted(rows, key=lambda r: groom.order_key(r, {}))], ["A-2", "A-1"])


class OwnersLine(unittest.TestCase):
    def test_the_real_ticks_counts_read_as_a_line_the_owner_can_read(self):
        counts = {"no-text": 110, "started": 100, "lane": 82, "system": 56, "no-repo": 26, "open-parts": 12, "style": 5, "depends": 6,
                  "repo-public": 3, "no-done": 2, "repo-ambiguous": 2}
        line = groom.plane_line(counts, 400, 0, {"the lead": 40, "the coordinator": 30, "the owner": 12})
        self.assertTrue(line.startswith("Plane: 400 open item(s); 0 promoted this tick; waiting: 110 not read yet (the next tick); 100 in progress (the ghosts)"), line)
        self.assertIn("82 on a lane (40 the lead's, 30 the coordinator's, 12 the owner's)", line)
        self.assertIn("26 no repository named (the lead)", line)
        self.assertIn("12 parents with open sub-items (their sub-items)", line)


class Lanes(unittest.TestCase):
    def test_a_proposal_that_is_not_the_founders_goes_to_the_lead_lab_work_too(self):
        card = {"title": "Raise the cluster's memory limits", "text": "", "kind": "", "labels": ["lab"], "lane_now": "proposed", "source": "github"}
        self.assertEqual(ownerlane.decide(card, (), True)["lane"], "lead")
        money = dict(card, text="Why you: it is a purchase only you can make.")
        self.assertEqual(ownerlane.decide(money, (), True)["lane"], "owner")

    def test_the_coordinators_lane_a_day_quiet_goes_to_the_leads_reading(self):
        self.assertEqual(keepplan.COORDINATOR_QUIET, timedelta(hours=24))
        self.assertIn("docs/decisions", keepplan.COORDINATOR_BASIS)


class Planned(tp.Base):
    """Planner.groom on rows shaped like the tick's."""

    plan = tg.Planned.plan

    def setUp(self):
        super().setUp()
        self.gh.add_repo("infra")

    def test_an_item_short_of_the_standard_is_restructured_and_promoted(self):
        p = self.plan(tg.row(21, name="Make the Overnight page lead with numbers", description_html=OWNER_SHORT))
        (action,) = self.filed(p)
        self.assertEqual(action["item"]["ref"], "ACME-21")
        self.assertIn("### Why it matters", action["body"])
        self.assertIn("this looks pretty sparse and bland", action["body"])
        self.assertIn("Plane item: ", action["body"], "the system's footer names the item, so the tick follows it")
        self.assertTrue(any(line.startswith("Structure added by the lead") for line in p["groom_report"]))

    def test_the_repository_from_the_projects_words(self):
        registry = projects.parse("projects:\n  app:\n    status: active\n    about: The app.\n    visibility: private\n    healthy: [ci-green]\n    words: [phone, parser]\n")
        with mock.patch.object(projects, "load", return_value=registry):
            p = self.plan(tg.row(21, description_html=NO_REPO))
        (action,) = self.filed(p)
        self.assertEqual(action["repo"], "app")

    def test_a_sub_item_takes_its_parents_repository(self):
        parent = tg.row(20, name="The parser, all of it", labels=["repo:app"])
        part = tg.row(21, parent=20, description_html=NO_REPO)
        p = self.plan(parent, part)
        self.assertEqual([(a["item"]["ref"], a["repo"]) for a in self.filed(p)], [("ACME-21", "app")], "the part is promoted; the parent waits for it")

    def test_what_the_owner_asked_goes_first(self):
        system_like = tg.row(21, created_at=fx.ago(days=30))
        owners = tg.row(22, name="Make the Overnight page lead with numbers", created_at=fx.ago(days=1), description_html=OWNER_SHORT)
        p = self.plan(system_like, owners, policy=tg.pol(tg.GROOM.replace("per_tick: 2", "per_tick: 1")))
        self.assertEqual([a["item"]["ref"] for a in self.filed(p)], ["ACME-22"], "the owner's ask before an older item")

    def test_a_ready_item_that_names_no_repository_is_settled_and_the_take_line_says_what_became_of_each(self):
        """Tick 46982303859: 25 ready items, none filed, and nothing said why per item."""
        registry = projects.parse("projects:\n  app:\n    status: active\n    about: The app.\n    visibility: private\n    healthy: [ci-green]\n"
                                  "    words: [parser, phone]\n")
        no_repo = tp.item(7, labels=["ghost-ready"], description_html="<p>The phone's parser crashes on empty input.</p>")
        with mock.patch.object(projects, "load", return_value=registry):
            p = self.plan(items=[no_repo, tp.item(8, labels=["ghost-ready", "repo:site"])])
        self.assertEqual([(a["item"]["ref"], a["repo"]) for a in self.filed(p)], [("ACME-7", "app")])
        self.assertIn("repo/app", [u["key"] for u in p["plane_updates"]])
        held = p["ready_held"]["line"]
        self.assertIn("Plane ready items:", held)
        self.assertIn("1 filed", held)
        self.assertIn("1 repository settled by the lead", held)
        self.assertIn("1 refused: repo-public", held)

    def test_the_owners_line_is_on_the_ready_line(self):
        p = self.plan(tg.row(21), tg.row(22, labels=["for:coordinator"]))
        self.assertIn("Plane: 2 open item(s); 1 promoted this tick; waiting: 1 on a lane (1 the coordinator's)", p["ready_held"]["line"])
        self.assertEqual(p["ready_held"]["plane"], "Plane: 2 open item(s); 1 promoted this tick; waiting: 1 on a lane (1 the coordinator's). "
                                                   "Plane ready items: 1 filed.")

    def test_the_watchdog_counts_the_owners_asks_that_wait_and_why(self):
        """The watchdog's `grooming` condition counts what the owner asked for, not the whole backlog."""
        owners_on_a_lane = tg.row(22, name="Make the Overnight page lead with numbers", labels=["for:coordinator"], description_html=OWNER_SHORT)
        p = self.plan(tg.row(21), owners_on_a_lane)
        self.assertEqual((p["watch"]["backlog"], p["watch"]["asked"]), (2, 1))
        self.assertEqual(p["watch"]["askwhy"], {"lane": 1}, "only the owner's ask's reason, not the other item's")
        self.assertEqual(self.plan(tg.row(21))["watch"]["asked"], 0, "nothing the owner asked for: nothing for the watchdog's grooming")


if __name__ == "__main__":
    unittest.main()
