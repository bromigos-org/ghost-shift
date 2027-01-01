"""Each specialist's own writers (business.yml `writers.specialists`): the
first of its families with room writes, on the model and effort its entry
names; a ticket's labels, lore, a fix round, a second try and the quick lane
come first; the Builder keeps the lanes and the share."""

from __future__ import annotations

import dataclasses
import os
import unittest

import fake_github as fx

from agentlib import config, ghosts, planner, writerpick, routingwatch

GOOD = {"security": {"families": ["gpt", "claude"], "claude": "opus@xhigh", "gpt": "gpt-6.2-sol@high"},
        "writer": {"families": ["claude", "gpt"], "claude": "sonnet@medium"}}


def table(raw=GOOD):
    return config.parse_specialists(raw, "opus", "gpt-6.2-sol", ("gpt-6.1-sol",), True)


def cfg(**changes):
    base = dataclasses.replace(fx.cfg(), agent_model="opus", work_gpt_model="gpt-6.2-sol", work_gpt_merge="after_review",
                               writers_weights={"claude": 1, "gpt": 0}, writers_specialists=table())
    return dataclasses.replace(base, **changes)


class Table(unittest.TestCase):
    def test_it_reads_families_models_and_efforts(self):
        entry = table()["security"]
        self.assertEqual((entry.families, entry.models, entry.efforts),
                         (("gpt", "claude"), {"claude": "opus", "gpt": "gpt-6.2-sol"}, {"claude": "xhigh", "gpt": "high"}))
        self.assertEqual(table(None), {})

    def test_it_refuses_what_the_workflow_would_refuse(self):
        for entry in ({"families": []}, {"families": ["lab"]}, {"families": ["claude", "claude"]}, {"claude": "opus@high"},
                      {"families": ["claude"], "claude": "fable@high"}, {"families": ["claude"], "claude": "opus@extreme"},
                      {"families": ["gpt"], "gpt": "gpt-9@high"}, {"families": ["gpt"], "gpt": "gpt-6.2-sol@max"},
                      {"families": ["claude"], "gpt": "gpt-6.2-sol@high"}, {"families": ["claude"], "words": ["x"]}):
            with self.subTest(entry=entry), self.assertRaises(config.ConfigError):
                table({"security": entry})
        with self.assertRaises(config.ConfigError):
            config.parse_specialists({"security": {"families": ["gpt"]}}, "opus", "", (), True)


class Pick(unittest.TestCase):
    def test_the_specialists_model_unless_the_ticket_names_one(self):
        entry = table()["security"]
        self.assertEqual(writerpick.pick_rule(cfg(), "claude", [], entry), ({"model": "opus", "effort": "xhigh"}, "specialist"))
        self.assertEqual(writerpick.pick_rule(cfg(), "gpt", [], entry), ({"model": "gpt-6.2-sol", "effort": "high"}, "specialist"))
        self.assertEqual(writerpick.pick_rule(cfg(), "claude", ["model:haiku"], entry), ({"model": "haiku"}, "ticket_model"))
        self.assertEqual(writerpick.pick_rule(cfg(), "claude", ["effort:low"], entry), ({"effort": "low"}, "ticket_effort"))
        self.assertEqual(writerpick.pick_rule(cfg(), "gpt", [], table()["writer"]), ({}, "default"), "no model named for GPT: the business's")
        self.assertEqual(writerpick.pick_rule(cfg(), "claude", [], None), ({}, "default"))


class Planner(unittest.TestCase):
    def start(self, title: str, *labels, accounts=2, **changes):
        gh = fx.FakeGitHub()
        gh.add_repo("app")
        gh.add_issue("app", 7, labels=("agent-ready", *labels))
        gh.items["app"][-1]["title"] = title
        plan = planner.build_plan(cfg(**changes), gh, fx.NOW, accounts, [], ghosts=ghosts.load())
        return next((a for a in plan["actions"] if a["type"] == "work"), None)

    def test_a_security_ticket_goes_to_its_specialists_first_family(self):
        start = self.start("Rotate the leaked credentials in the vault")
        self.assertEqual((start["family"], start["writer_model"], start["effort"], start["why_code"], start["pick_rule"]),
                         ("gpt", "gpt-6.2-sol", "high", "lane:security", "specialist"))

    def test_with_no_entry_the_ticket_is_written_as_before(self):
        for title, changes in (("Rotate the leaked credentials in the vault", {"writers_specialists": {}}), ("Fix the parser's empty line", {})):
            with self.subTest(title=title):
                start = self.start(title, **changes)
                self.assertEqual((start["family"], start.get("writer_model"), start["pick_rule"]), ("claude", None, "default"))

    def test_a_label_on_the_ticket_wins(self):
        start = self.start("Rotate the leaked credentials in the vault", "model:claude")
        self.assertEqual((start["family"], start["why_code"]), ("claude", "label"))

    def test_the_next_family_writes_when_the_first_has_no_room(self):
        start = self.start("Write the manual page for sign-in", accounts=0)
        self.assertEqual((start["family"], start.get("writer_model")), ("gpt", None))


class RealWork(unittest.TestCase):
    """The weekly check compares each specialist's real tickets by the family that wrote them."""

    def rows(self, gpt_merged, claude_merged, count=12, rounds=0, table=None):
        from datetime import timedelta
        runs, merged = [], []
        for family, done, base in (("gpt", gpt_merged, 100), ("claude", claude_merged, 200)):
            for n in range(count):
                line = {"repo": "app", "issue": base + n, "at": fx.NOW - timedelta(days=9), "ghost": {"id": "designer", "assigned_by": "registry"}, "family": family}
                runs += [{**line, "kind": "start"}] + [{**line, "kind": "round"}] * (rounds if family == "gpt" else 0)
                merged += [{"repo": "app", "issue": base + n, "at": fx.NOW}] if n < done else []
        young = {"repo": "app", "issue": 900, "at": fx.NOW - timedelta(hours=5), "ghost": {"id": "designer"}, "family": "gpt", "kind": "start"}
        other = {"repo": "app", "issue": 901, "at": fx.NOW - timedelta(days=9), "ghost": {"id": "builder"}, "family": "gpt", "kind": "start"}
        return routingwatch.specialists([*runs, young, other], merged, [], {"designer": "gpt"} if table is None else table, fx.NOW)

    def test_it_counts_settled_tickets_of_specialists_only(self):
        (row,) = self.rows(6, 6)
        self.assertEqual((row["ghost"], row["first"], row["families"]["gpt"]["tickets"], row["families"]["claude"]["merged"]), ("designer", "gpt", 12, 6))
        self.assertEqual(routingwatch.worse_specialists([row]), [])
        self.assertIn("designer (first choice gpt): claude 12 ticket(s), 50% merged", routingwatch.specialist_lines([row])[0])

    def test_a_first_choice_that_does_worse_is_named_with_its_setting(self):
        for rows in (self.rows(3, 8), self.rows(6, 6, rounds=1)):
            (found,) = routingwatch.worse_specialists(rows)
            self.assertEqual((found["kind"], found["fix"]), ("specialist", "business.yml `writers.specialists.designer.families`"))
        self.assertEqual(routingwatch.worse_specialists(self.rows(1, 8, count=11)), [], "too few to say")

    def test_one_with_no_entry_is_watched_so_it_can_earn_one(self):
        """Ops, Researcher and Analyst wait for numbers of our own (2026-12-17)."""
        (row,) = self.rows(3, 8, table={})
        self.assertEqual(row["first"], "")
        self.assertIn("designer (no writers of its own): claude 12", routingwatch.specialist_lines([row])[0])
        (found,) = routingwatch.worse_specialists([row])
        self.assertIn("do better by claude than by gpt", found["said"])
        self.assertEqual(routingwatch.worse_specialists(self.rows(5, 6, table={})), [])


class Effort(unittest.TestCase):
    """What more effort takes of the ChatGPT plan: costed at double, a guess until this reads it."""
    PRICES = {"gpt-6.2-sol": [50, 2.5, 250]}

    def found(self, own, before, runs=20):
        from datetime import timedelta
        starts, spent = [], []
        for pick, output, base, days in (("specialist", own, 100, 2), ("default", before, 200, 9)):
            for n in range(runs):
                at = fx.NOW - timedelta(days=days)
                starts.append({"kind": "start", "repo": "app", "issue": base + n, "at": at, "ghost": {"id": "tester"}, "family": "gpt", "pick": pick, "model": "gpt-6.2-sol"})
                spent.append({"family": "gpt", "repo": "app", "issue": base + n, "at": at + timedelta(hours=1), "tokens": {"input": 100_000, "cache_read": 60_000, "output": output}})
        at = fx.NOW - timedelta(days=1)
        starts.append({"kind": "start", "repo": "app", "issue": 900, "at": at, "ghost": {"id": "builder"}, "family": "gpt", "pick": "default"})
        spent += [{"family": "gpt", "repo": "app", "issue": 900, "at": at + timedelta(hours=1), "tokens": {"output": 9_000_000}},
                  {"family": "claude", "repo": "app", "issue": 100, "at": at, "tokens": {"output": 9_000_000}}]
        return routingwatch.effort_use(starts, spent, self.PRICES, {"tester": "gpt"})

    def test_each_ghost_is_compared_with_itself_in_the_plans_credits(self):
        found = self.found(own=25_400, before=8_200)
        self.assertEqual(found["before"], {"runs": 20, "credits": 84.0}, "40,000 fresh, 60,000 cached and 8,200 written: 4.2 a run")
        self.assertEqual((found["own"]["runs"], found["times"]), (20, 2.02))
        (said,) = routingwatch.costly_effort(found)
        self.assertEqual(said["kind"], "effort")
        self.assertIn("2.02 times the ChatGPT credits", said["said"])

    def test_within_the_guess_or_too_few_is_only_a_line(self):
        for found in (self.found(own=10_000, before=8_200), self.found(own=90_000, before=8_200, runs=19)):
            self.assertEqual(routingwatch.costly_effort(found), [])
        self.assertIn("too few to judge yet", routingwatch.effort_lines(found)[0])
        self.assertIsNone(routingwatch.effort_use([], [], self.PRICES, {"tester": "gpt"}))
        self.assertEqual(routingwatch.effort_lines(None), [])


if __name__ == "__main__":
    unittest.main()
